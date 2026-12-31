import asyncio
"""Pekerja otomatis: cek harga, BE/TP/SL, catat ke DCT Automatic, kirim Telegram. Dipanggil cron tiap menit."""
import html, hmac, io, os, re, time
from datetime import datetime, timedelta, timezone
import httpx
from fastapi import APIRouter, Header, HTTPException
import model

WIB = timezone(timedelta(hours=7))
CRYPTO = re.compile(r"^((BTC|ETH|SOL|BNB|XRP|DOGE|ADA)USDT?|\w+USDT)$")
num = lambda v: float(v or 0)

METAL = ("XAU", "XAG")
CCY = "USD EUR GBP JPY CHF AUD NZD CAD SGD HKD CNH IDR MXN ZAR TRY SEK NOK".split()
YAHOO = {"NAS100": "NQ=F", "US100": "NQ=F", "US30": "YM=F", "SPX500": "ES=F", "US500": "ES=F", "US2000": "RTY=F",
         "GER40": "^GDAXI", "UK100": "^FTSE", "JP225": "^N225", "HK50": "^HSI", "USOIL": "CL=F", "UKOIL": "BZ=F", "NATGAS": "NG=F", "DXY": "DX-Y.NYB"}
_CACHE = {}
FEED = None  # fungsi database, diisi saat build_worker

async def from_exness(symbol, start, step):
    """Candle dari jembatan MT5. Kosong kalau jembatan mati, supaya pindah ke sumber lain."""
    if not FEED: return []
    at = await FEED("GET", f"dct_feed_at/{symbol}") or 0
    if time.time() * 1000 - at > 120000: return []
    data = await FEED("GET", f"dct_feed/{symbol}/{step}", params={"orderBy": '"$key"', "startAt": f'"{start}"'}) or {}
    return [{"t": int(t), "o": v[0], "h": v[1], "l": v[2], "c": v[3]} for t, v in sorted(data.items())]

async def from_binance(client, symbol, start, step, key):
    coin, out = symbol if symbol.endswith("USDT") else symbol + "T", []
    for _ in range(27):
        r = await client.get("https://data-api.binance.vision/api/v3/klines", params={"symbol": coin, "interval": f"{step}m", "startTime": start, "limit": 1000})
        r.raise_for_status()
        rows = r.json()
        out += [{"t": x[0], "o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4])} for x in rows]
        if len(rows) < 1000: break
        start = rows[-1][0] + 1
    return out

async def from_twelve(client, symbol, start, step, key):
    if not key or len(symbol) != 6: return []
    r = await client.get("https://api.twelvedata.com/time_series", params={
        "symbol": f"{symbol[:3]}/{symbol[3:]}", "interval": f"{step}min", "outputsize": 5000, "timezone": "UTC", "order": "desc",
        "start_date": datetime.fromtimestamp(start / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), "apikey": key})
    return [{"t": int(datetime.fromisoformat(v["datetime"]).replace(tzinfo=timezone.utc).timestamp() * 1000),
             "o": float(v["open"]), "h": float(v["high"]), "l": float(v["low"]), "c": float(v["close"])} for v in r.json().get("values", [])][::-1]

async def from_yahoo(client, symbol, start, step, key):
    if symbol[:3] in METAL: return []  # futures emas beda jauh dari spot: jangan dipakai
    name = YAHOO.get(symbol) or (symbol + "=X" if len(symbol) == 6 and symbol[:3] in CCY and symbol[3:] in CCY else symbol)
    floor = int(time.time()) - (6 if step == 1 else 58) * 86400
    r = await client.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{name}", headers={"User-Agent": "Mozilla/5.0"},
                         params={"interval": f"{step}m", "period1": max(start // 1000, floor), "period2": int(time.time()) + 60})
    r.raise_for_status()
    d = r.json()["chart"]["result"][0]
    q = d["indicators"]["quote"][0]
    return [{"t": t * 1000, "o": o, "h": h, "l": l, "c": c}
            for t, o, h, l, c in zip(d.get("timestamp", []), q["open"], q["high"], q["low"], q["close"]) if None not in (o, h, l, c)]

async def candles(client, symbol, since, key, force=0):
    days = (time.time() * 1000 - since) / 864e5
    step = force or (1 if days < 3 else 5 if days < 15 else 15)
    start = int(since - since % (step * 60000))
    try:
        rows = await from_exness(symbol, start, step)
    except Exception:
        rows = []
    if rows: return rows
    mark = (symbol, step, start)
    if mark in _CACHE and time.time() - _CACHE[mark][0] < 40: return _CACHE[mark][1]
    sources = [from_binance] if CRYPTO.match(symbol) else [from_twelve] if symbol[:3] in METAL else [from_yahoo, from_twelve]
    failure = None
    for source in sources:
        for _ in range(2):  # ulangi sekali kalau jaringan gagal
            try:
                rows = await source(client, symbol, start, step, key)
            except Exception as e:
                failure = e
                continue
            if rows:
                if len(_CACHE) > 60: _CACHE.clear()
                _CACHE[mark] = (time.time(), rows)
                return rows
            break
    if failure: raise failure
    return []

def evaluate(s, rows):  # sama dengan logika di aplikasi: BE baru aktif setelah 1R
    d = 1 if s["side"] == "BUY" else -1
    entry, sl = num(s["entry"]), num(s["sl"])
    risk = abs(entry - sl)
    tps = [num(s.get(k)) for k in ("tp1", "tp2", "tp3") if num(s.get(k)) > 0]
    filled = bool(s.get("market")); fill_t = s.get("filledAt") or 0
    hit, be = 0, False
    for c in rows:
        best, worst = (c["h"], c["l"]) if d > 0 else (c["l"], c["h"])
        if not filled:
            if c["l"] > entry or c["h"] < entry: continue
            filled, fill_t = True, c["t"]
            if (worst - sl) * d <= 0: return "SL", c["t"], fill_t
            continue
        stop = entry if hit or be else sl
        if (worst - stop) * d <= 0: return (f"TP{hit}" if hit else "BE" if be else "SL"), c["t"], fill_t
        while hit < len(tps) and (best - tps[hit]) * d >= 0: hit += 1
        if hit and hit == len(tps): return f"TP{hit}", c["t"], fill_t
        if (best - entry) * d >= risk: be = True
    return "RUN", 0, fill_t

def picture(s, rows, title):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None  # tanpa pillow: kirim teks saja
    step = max(1, len(rows) // 60)
    bars = [rows[i:i + step] for i in range(0, len(rows), step)][-60:]
    lv = [("ENTRY", num(s["entry"]), "#4ea1ff"), ("SL", num(s["sl"]), "#ff6b81"), ("TP", num(s.get("tp1")), "#2fd39a")]
    lv = [x for x in lv if x[1] > 0]
    prices = [c[k] for b in bars for c in b for k in ("h", "l")] + [x[1] for x in lv]
    hi, lo = max(prices), min(prices)
    y = lambda p: 70 + (hi - p) / ((hi - lo) or 1) * 620
    img = Image.new("RGB", (1200, 720), "#111114"); g = ImageDraw.Draw(img)
    g.text((24, 24), title, fill="#ffffff")
    for i, b in enumerate(bars):
        o, c, h, l = b[0]["o"], b[-1]["c"], max(x["h"] for x in b), min(x["l"] for x in b)
        x, col = 30 + i * 16, "#2fd39a" if c >= o else "#ff6b81"
        g.line((x, y(h), x, y(l)), fill=col, width=2)
        g.rectangle((x - 5, y(max(o, c)), x + 5, y(min(o, c)) + 1), fill=col)
    for name, p, col in lv:
        g.line((20, y(p), 1040, y(p)), fill=col, width=2)
        g.text((1050, y(p) - 6), f"{name} {p:g}", fill=col)
    out = io.BytesIO(); img.save(out, "PNG")
    return out.getvalue()

async def telegram(client, s, stage, png):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat: return False
    head = {"ENTRY": "⚡ POSITION OPEN", "BEP": "🔒 SL PINDAH KE ENTRY", "SL": "🛑 STOP LOSS", "BE": "⚖️ BREAKEVEN"}.get(stage, "🎯 TAKE PROFIT")
    text = (f"<b>DCT TERMINAL · {head}</b>\n{'🟢' if s['side'] == 'BUY' else '🔴'} <b>{s['side']} {s['symbol']}</b>\n\n"
            f"Entry <code>{s['entry']}</code>\nSL <code>{s['sl']}</code>\nTP <code>{s.get('tp1') or '-'}</code>"
            + ("\n\n" + html.escape(str(s.get("note", ""))[:700], quote=False) if s.get("auto") and stage == "ENTRY" else ""))
    if stage in ("SL", "BE", "TP1", "TP2", "TP3"):
        exit_ = num({"SL": s["sl"], "BE": s["entry"]}.get(stage) or s.get(stage.lower()))
        r = (exit_ - num(s["entry"])) * (1 if s["side"] == "BUY" else -1) / abs(num(s["entry"]) - num(s["sl"]))
        text += f"\n\n<b>Hasil: {r:+.2f}R</b>"
    api = f"https://api.telegram.org/bot{token}"
    if png:
        res = await client.post(f"{api}/sendPhoto", data={"chat_id": chat, "caption": text, "parse_mode": "HTML"}, files={"photo": ("s.png", png, "image/png")})
    else:
        res = await client.post(f"{api}/sendMessage", json={"chat_id": chat, "text": text, "parse_mode": "HTML"})
    return res.status_code == 200

def journal(ws, s):
    exit_ = num({"SL": s["sl"], "BE": s["entry"]}.get(s["status"]) or s.get(s["status"].lower()))
    r = round((exit_ - num(s["entry"])) * (1 if s["side"] == "BUY" else -1) / abs(num(s["entry"]) - num(s["sl"])), 2)
    accounts = ws.setdefault("accounts", [])
    if not any(a.get("id") == "dct_auto" for a in accounts):
        accounts.append({**(accounts[0] if accounts else {}), "id": "dct_auto", "name": "DCT Automatic", "type": "SIGNAL AUTO", "startCap": 0, "locked": False})
    tid = "sigtr_" + s["id"]
    trades = ws.setdefault("trades", [])
    if tid in (ws.get("deleted") or {}) or any(t.get("id") == tid for t in trades): return
    crypto = bool(CRYPTO.match(s["symbol"]))
    trades.insert(0, {"id": tid, "signalId": s["id"], "accountId": "dct_auto", "pair": s["symbol"], "date": s.get("date"), "time": s.get("time") or "00:00",
        "side": "LONG" if s["side"] == "BUY" else "SHORT", "session": s.get("session") or "", "outcome": "WIN" if r > 0 else "LOSS" if r < 0 else "BE",
        "style": "Day Trade", "rrVal": r, "rrText": f"{r:+}R", "pnl": round(r * num(s.get("risk")), 2), "pnlAuto": False, "fee": 0,
        "marketClass": "Crypto" if crypto else "Forex / CFD / Futures", "region": "", "entry": str(s["entry"]), "sl": str(s["sl"]), "tp": str(s.get("tp1") or ""),
        "news": s.get("news") or ["No News"], "psych": [], "setup": [], "notes": f"[Otomatis dari signal: {s['status']}] {s.get('reason') or ''}".strip(),
        "beforeUrl": s.get("before") or s.get("autoBefore") or "", "afterUrl": s.get("after") or "", "updatedAt": int(time.time() * 1000)})

async def scan(client, rtdb, encode, decode, path, key):
    """Cari signal baru dengan model. Simpan dulu, baru kirim Telegram."""
    ws = decode(await rtdb("GET", path) or {})
    cfg = {**model.DEFAULT, **((ws.get("prefs") or {}).get("model") or {})}
    now = int(time.time() * 1000)
    beat = f"{path.rsplit('/', 1)[0]}/heartbeat"
    bar = now // 300000
    if not cfg["on"]: return []
    text = str(cfg["pairs"]).upper()
    pairs = model.ALL_PAIRS if text.strip() == "ALL" else [x.strip() for x in text.split(",") if x.strip()][:30]
    done = await rtdb("GET", f"{beat}/done") or {}
    size = int(os.environ.get("SCAN_BATCH", "16"))  # turunkan jika kuota data habis
    batch = [p for p in pairs if done.get(p) != bar][:size]
    if not batch: return []
    await rtdb("PATCH", f"{beat}/done", json={p: bar for p in batch})
    status, found, errors = dict(ws.get("modelStatus") or {}), [], []
    gate = asyncio.Semaphore(6)

    async def history(symbol, step):
        rows = await candles(client, symbol, now - (25 if step == 5 else 70) * 86400000, key, step)
        return rows if rows and now - rows[-1]["t"] <= 3 * step * 60000 else None

    async def one(symbol):
        if not model.in_killzone(cfg, now):
            status[symbol] = f"di luar killzone ({cfg['kz']} New York)"; return
        mine = [s for s in ws.get("signals") or [] if s.get("symbol") == symbol and s.get("auto")]
        if any(s.get("status") == "RUN" for s in mine):
            status[symbol] = "ada posisi berjalan"; return
        if sum(now - (s.get("placedAt") or 0) < 20 * 3600000 for s in mine) >= int(cfg["max"]):
            status[symbol] = "batas signal harian tercapai"; return
        try:
            async with gate:
                step = model.CHAINS.get(cfg["chain"], model.CHAINS["H4"])[3]
                rows = await history(symbol, step)
                if not rows: status[symbol] = "market tutup / data tidak tersedia"; return
                far = await history(symbol, 15) if str(cfg.get("dtf")) == "1440" and step == 5 else None
                sig, status[symbol] = model.analyze(rows, cfg, now, far)
                if not sig or any(s.get("key") == sig["key"] or (s.get("sweepAt"), s.get("entryNo")) == (sig["sweepAt"], sig["entryNo"]) for s in mine): return
                partner, other = model.PARTNER.get(symbol), None
                if partner:
                    try: other = await history(partner, sig["tf"])
                    except Exception: pass
                try: long = await history(symbol, 15)
                except Exception: long = None
                found.append((model.make_signal(model.confirm(sig, rows, other, long, now), symbol, cfg), rows))
        except Exception as e:
            errors.append(f"{symbol}: {type(e).__name__}")
            await rtdb("DELETE", f"{beat}/done/{symbol}")  # coba lagi menit berikutnya

    await asyncio.gather(*(one(p) for p in batch))
    if found or status != (ws.get("modelStatus") or {}):
        fresh = decode(await rtdb("GET", path) or {})
        patch = {"modelStatus": status, "updatedAt": int(time.time() * 1000)}
        if found: patch["signals"] = [s for s, _ in found] + (fresh.get("signals") or [])
        await rtdb("PATCH", path, json=encode(patch))
    for s, rows in found:
        if await telegram(client, s, "ENTRY", picture(s, rows[-60:], f"{s['side']} {s['symbol']} M{s['tf']}")):
            prefs = decode(await rtdb("GET", f"{path}/prefs") or {})
            prefs["tgSent"] = {**(prefs.get("tgSent") or {}), f"{s['id']}:ENTRY": 1}
            await rtdb("PATCH", path, json=encode({"prefs": prefs, "updatedAt": int(time.time() * 1000)}))
    return errors

def build_worker(rtdb, encode, decode, check_owner) -> APIRouter:
    global FEED
    FEED = rtdb
    router = APIRouter()

    @router.post("/api/feed")
    async def feed(body: dict, authorization: str = Header("")):
        secret = os.environ.get("CRON_SECRET", "")
        if not secret or not hmac.compare_digest(authorization.encode(), f"Bearer {secret}".encode()):
            raise HTTPException(401, "CRON_SECRET salah")
        symbol, step, rows = str(body.get("symbol", "")), body.get("step"), body.get("rows")
        if not re.match(r"^[A-Z0-9]{2,12}$", symbol) or step not in (1, 5, 15) or not isinstance(rows, dict) or len(rows) > 9000 \
                or not all(k.isdigit() and len(k) == 13 for k in rows):
            raise HTTPException(400, "Data salah")
        if rows: await rtdb("PATCH", f"dct_feed/{symbol}/{step}", json=rows)
        await rtdb("PATCH", "dct_feed_at", json={symbol: int(time.time() * 1000)})
        return {"ok": True}

    def owner_key():
        return re.sub(r"[^a-z0-9]", "_", os.environ.get("SIGNAL_OWNER_EMAIL", "").lower().strip())[:120]

    def only_owner(user, authorization):
        check_owner(user, authorization)
        if user != owner_key(): raise HTTPException(403, "Hanya akun pemilik")

    @router.get("/api/prices")
    async def prices(user: str, symbol: str, interval: int, start: int, authorization: str = Header("")):
        only_owner(user, authorization)
        key = os.environ.get("TWELVEDATA_KEY", "")
        if not key: raise HTTPException(503, "TWELVEDATA_KEY belum diisi di server")
        if interval not in (1, 5, 15) or not re.match(r"^[A-Z0-9]{2,12}$", symbol): raise HTTPException(400, "Permintaan salah")
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                return await candles(client, symbol, max(start, int(time.time() * 1000) - 90 * 86400000), key, interval)
        except Exception:
            raise HTTPException(502, "Harga tidak tersedia")

    @router.get("/api/cron/status")
    async def status(user: str, authorization: str = Header("")):
        only_owner(user, authorization)
        marks = await rtdb("GET", "dct_feed_at") or {}
        return {"at": await rtdb("GET", f"dct_accounts/{user}/heartbeat/at") or 0,
                "feed": [k for k, v in marks.items() if time.time() * 1000 - v < 120000]}

    @router.get("/api/cron")
    async def cron(authorization: str = Header("")):
        clean = lambda v: v.strip().strip("\"'").strip()
        secret = clean(os.environ.get("CRON_SECRET", ""))
        if secret.lower().startswith("bearer "): secret = clean(secret[7:])
        given = clean(authorization[7:]) if authorization.lower().startswith("bearer ") else ""
        if not secret: raise HTTPException(401, "CRON_SECRET tidak terbaca server: cek nama, centang Production, lalu redeploy")
        if not given: raise HTTPException(401, "Header Authorization tidak sampai atau tidak diawali Bearer")
        if not hmac.compare_digest(given.encode(), secret.encode()):
            raise HTTPException(401, "CRON_SECRET beda dengan header: samakan lalu redeploy")
        owner = re.sub(r"[^a-z0-9]", "_", os.environ.get("SIGNAL_OWNER_EMAIL", "").lower().strip())[:120]
        if not owner: raise HTTPException(503, "SIGNAL_OWNER_EMAIL belum diisi")
        path = f"dct_accounts/{owner}/workspace"
        await rtdb("PATCH", f"dct_accounts/{owner}/heartbeat", json={"at": int(time.time() * 1000)})
        async with httpx.AsyncClient(timeout=20) as client:
            first = decode(await rtdb("GET", f"{path}/prefs") or {})
            scan_key = os.environ.get("TWELVEDATA_KEY") or first.get("priceKey") or first.get("tdKey") or ""
            scan_errors = await scan(client, rtdb, encode, decode, path, scan_key)
        ws = decode(await rtdb("GET", path) or {})
        version, prefs = ws.get("updatedAt"), ws.get("prefs") or {}
        key = os.environ.get("TWELVEDATA_KEY") or prefs.get("priceKey") or prefs.get("tdKey") or ""
        sent, changed, errors, cache = prefs.get("tgSent") or {}, False, scan_errors, {}
        async with httpx.AsyncClient(timeout=15) as client:
            for s in ws.get("signals") or []:
                if s.get("status") != "RUN" or num(s.get("entry")) <= 0 or num(s.get("sl")) <= 0 or num(s["entry"]) == num(s["sl"]): continue
                # hemat kuota Twelve Data: forex/emas dicek tiap 5 menit
                if s["symbol"][:3] in METAL and int(time.time() // 60) % 5: continue
                try:
                    since = s.get("placedAt") or int(datetime.fromisoformat(f"{s['date']}T{s.get('time') or '00:00'}").replace(tzinfo=WIB).timestamp() * 1000)
                    if (s["symbol"], since) not in cache:
                        cache[(s["symbol"], since)] = await candles(client, s["symbol"], since, key)
                    rows = [c for c in cache[(s["symbol"], since)] if c["t"] >= since - (0 if s.get("market") else 60000)]
                    if not rows: continue
                    status, at, filled = evaluate(s, rows)
                    if filled and not s.get("filledAt"): s["filledAt"], s["placedAt"], changed = filled, since, True
                    stages = ["ENTRY"] if s.get("filledAt") else []
                    d = 1 if s["side"] == "BUY" else -1
                    if status == "RUN" and filled and any(((c["h"] if d > 0 else c["l"]) - num(s["entry"])) * d >= abs(num(s["entry"]) - num(s["sl"])) for c in rows if c["t"] > filled):
                        stages.append("BEP")
                    if status != "RUN":
                        s.update(status=status, autoDone=True, logged=status, watch=True, closeTime=datetime.fromtimestamp(at / 1000, WIB).strftime("%H:%M"))
                        journal(ws, s); changed = True; stages = [status]
                    for stage in stages:
                        mark = f"{s['id']}:{stage}"
                        if not sent.get(mark) and await telegram(client, s, stage, picture(s, rows, f"{s['side']} {s['symbol']} {stage}")):
                            sent[mark], changed = 1, True
                except Exception as e:  # satu signal gagal tidak menghentikan yang lain; jangan bocorkan URL berisi key
                    errors.append(f"{s.get('symbol')}: {type(e).__name__}")
        if changed:
            # aplikasi menyimpan saat pekerja berjalan: ulangi di menit berikutnya
            if await rtdb("GET", f"{path}/updatedAt") != version:
                return {"skipped": "data berubah", "errors": errors}
            ws["prefs"] = {**prefs, "tgSent": sent}
            patch = {k: ws.get(k) for k in ("signals", "trades", "accounts", "prefs")}
            patch["updatedAt"] = int(time.time() * 1000)
            await rtdb("PATCH", path, json=encode(patch))
        return {"ok": True, "changed": changed, "errors": errors}

    return router
