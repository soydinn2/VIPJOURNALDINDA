import asyncio
"""Pekerja otomatis: cek harga, BE/TP/SL, catat ke DCT Automatic, kirim Telegram. Dipanggil cron tiap menit."""
import html, hmac, io, os, re, time
from datetime import datetime, timedelta, timezone
import httpx
from fastapi import APIRouter, Header, HTTPException, Body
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
    if rows and (len(rows) >= 600 or days < 3 or not (key or CRYPTO.match(symbol))): return rows
    feed = rows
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
    if feed: return feed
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

BG, GRID, TEXT, MUTE = "#111114", "#26262c", "#e8e8ee", "#8b8b96"
UP, DOWN, BLUE, VIOLET, GOLD = "#2ecf96", "#fb7185", "#60a5fa", "#a78bfa", "#fbbf24"

def font(size):
    from PIL import ImageFont
    try: return ImageFont.load_default(size=size)
    except TypeError: return ImageFont.load_default()

def panel(d, box, rows, tag, sub, lines, zones=(), mark=None):
    x0, y0, x1, y1 = box
    d.rectangle(box, outline=GRID, width=2)
    d.rectangle((x0 + 12, y0 + 10, x0 + 110, y0 + 40), fill=VIOLET)
    d.text((x0 + 22, y0 + 14), tag, font=font(20), fill=BG)
    d.text((x0 + 124, y0 + 14), sub, font=font(20), fill=MUTE)
    d.line((x0, y0 + 50, x1, y0 + 50), fill=GRID, width=2)
    top, bot, right = y0 + 70, y1 - 46, x1 - 118
    vals = [v for c in rows for v in (c["h"], c["l"])] + [v for v, _, _ in lines]
    hi, lo = max(vals), min(vals)
    pad = (hi - lo) * 0.06 or 1
    hi, lo = hi + pad, lo - pad
    y = lambda v: top + (hi - v) / (hi - lo) * (bot - top)
    for k in range(6):
        v = lo + (hi - lo) * k / 5
        d.line((x0 + 4, y(v), right, y(v)), fill=GRID)
        d.text((right + 10, y(v) - 9), f"{v:.6g}", font=font(17), fill=MUTE)
    step = (right - x0 - 20) / (len(rows) + 8)
    xs = [x0 + 14 + step * n for n in range(len(rows))]
    for a, b, color in zones:
        d.rectangle((xs[-1], y(max(a, b)), right, y(min(a, b))), fill=color)
    for x, c in zip(xs, rows):
        color = UP if c["c"] >= c["o"] else DOWN
        d.line((x, y(c["h"]), x, y(c["l"])), fill=color, width=2)
        a, b = sorted((y(c["o"]), y(c["c"])))
        d.rectangle((x - step * 0.33, a, x + step * 0.33, max(b, a + 2)), fill=color)
    used = []
    for value, label, color in sorted(lines, key=lambda l: -l[0]):
        yy = y(value)
        if label.startswith("CISD"):
            for px_ in range(int(x0) + 6, int(right), 22): d.line((px_, yy, px_ + 13, yy), fill=color, width=2)
        else:
            d.line((x0 + 6, yy, right, yy), fill=color, width=2)
        d.text((x0 + (150 if label.startswith("CISD") else 14), yy - 22), label, font=font(17), fill=color)
        ly = max([yy] + [u + 28 for u in used if abs(yy - u) < 28])  # label harga tidak bertumpuk
        used.append(ly)
        d.rectangle((right + 2, ly - 13, x1 - 4, ly + 13), fill=color)
        d.text((right + 10, ly - 10), f"{value:.6g}", font=font(18), fill=BG)
    if mark:
        n, buy, label = mark
        x, yy = xs[n], y(rows[n]["l" if buy else "h"]) + (16 if buy else -16)
        d.ellipse((x - 6, yy - 6, x + 6, yy + 6), fill=GOLD)
        d.text((x, yy + (20 if buy else -20)), label, font=font(18), fill=GOLD, anchor="mm")
    for n in range(0, len(rows), max(1, len(rows) // 4)):
        d.text((xs[n], bot + 14), datetime.fromtimestamp(rows[n]["t"] / 1000, WIB).strftime("%H:%M"), font=font(17), fill=MUTE)

def picture(s, rows, title):
    if not rows: return None
    from PIL import Image, ImageDraw
    buy = s["side"] == "BUY"
    entry, sl, tp = num(s["entry"]), num(s["sl"]), num(s.get("tp1"))
    tf = int(s.get("tf") or 5)
    mid = int(s.get("htf") or {1: 15, 5: 60, 15: 240}.get(tf, 1440))
    top = 60 if mid <= 15 else 240 if mid <= 60 else 1440
    name = lambda m: "D1" if m >= 1440 else f"H{m // 60}" if m >= 60 else f"M{m}"
    img = Image.new("RGB", (1200, 1700), BG)
    d = ImageDraw.Draw(img)
    d.text((20, 14), f"{s['side']}  {s['symbol']}  ·  DCT", font=font(30), fill=UP if buy else DOWN)
    rr = abs(tp - entry) / abs(entry - sl) if tp and entry != sl else 0
    d.text((20, 54), f"E {entry:g}   SL {sl:g}   TP {tp:g}   RR 1:{rr:.1f}   {s.get('time', '')} WIB", font=font(22), fill=TEXT)
    trade = [(entry, "ENTRY", BLUE), (sl, "SL", DOWN)] + ([(tp, "TP", UP)] if tp else [])
    sweep = [(num(s["sweep"]), "SWEEP LIQUIDITY", GOLD)] if s.get("sweep") else []
    panel(d, (20, 96, 1180, 560), model.group(rows, top)[-50:], f"HTF {name(top)}", "NARRATIVE / DRAW ON LIQUIDITY", sweep)
    panel(d, (20, 576, 1180, 1100), model.group(rows, mid)[-55:], f"MTF {name(mid)}", "SWEEP LIQUIDITY", sweep)
    cisd = [(num(s["cisd"]), "CISD TRIGGER", VIOLET)] if s.get("cisd") else []
    zones = [(entry, sl, "#33191f")] + ([(entry, tp, "#132b22")] if tp else [])
    panel(d, (20, 1116, 1180, 1680), model.group(rows, tf)[-55:], f"LTF {name(tf)}", "CISD + ENTRY", trade + cisd, zones)
    out = io.BytesIO(); img.save(out, "PNG")
    return out.getvalue()

async def telegram(client, s, stage, png):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat: return False
    head = {"ENTRY": "⚡ POSITION OPEN", "BEP": "🔒 SL PINDAH KE ENTRY", "SL": "🛑 STOP LOSS", "BE": "⚖️ BREAKEVEN"}.get(stage, "🎯 TAKE PROFIT")
    entry, sl, tp = num(s["entry"]), num(s["sl"]), num(s.get("tp1"))
    rr = f"1 : {abs(tp - entry) / abs(entry - sl):.1f}" if tp and entry != sl else "-"
    text = (f"{'🟢' if s['side'] == 'BUY' else '🔴'} <b>{s['side']} · {s['symbol']}</b>" + (f" (#{s['no']:02d})" if s.get("no") else "")
            + f"\n<b>DCT</b> (M{s.get('htf', '-')} → M{s.get('tf', '-')}) · {head}\n\n"
            f"Entry  <code>{s['entry']}</code>\nStop Loss  <code>{s['sl']}</code>\nTake Profit  <code>{s.get('tp1') or '-'}</code>\nRisk : Reward  <code>{rr}</code>")
    if s.get("auto") and stage == "ENTRY":
        until = datetime.fromtimestamp((s["placedAt"] / 1000) + s.get("tf", 5) * 60, WIB).strftime("%H:%M")
        text += f"\nValid s/d  <code>{until} WIB</code>\nSinyal hari ini  <code>{s.get('cycle', '1')}</code>\n\n" + html.escape(str(s.get("note", ""))[:700], quote=False)
    text += "\n\n<i>Bukan nasihat keuangan. Kelola risiko.</i>"
    if stage in ("SL", "BE", "TP1", "TP2", "TP3"):
        exit_ = num({"SL": s["sl"], "BE": s["entry"]}.get(stage) or s.get(stage.lower()))
        r = (exit_ - num(s["entry"])) * (1 if s["side"] == "BUY" else -1) / abs(num(s["entry"]) - num(s["sl"]))
        text += f"\n\n<b>Hasil: {r:+.2f}R</b>"
    text = re.sub(r"\b(ILA( [23]\.0)?|Arkein|Fiway\w*)\b", "DCT", text).replace("DCT + DCT", "DCT")
    if s.get("lang") == "EN":
        for a, b in (("SL PINDAH KE ENTRY", "SL MOVED TO ENTRY"), ("Valid s/d", "Valid until"), ("Sinyal hari ini", "Signals today"), ("Hasil:", "Result:"), ("Bukan nasihat keuangan. Kelola risiko.", "Not financial advice. Manage your risk.")):
            text = text.replace(a, b)
    api = f"https://api.telegram.org/bot{token}"
    if png:
        res = await client.post(f"{api}/sendPhoto", data={"chat_id": chat, "caption": text, "parse_mode": "HTML"}, files={"photo": ("s.png", png, "image/png")})
    if not png or res.status_code != 200:  # foto ditolak: kirim teksnya saja
        res = await client.post(f"{api}/sendMessage", json={"chat_id": chat, "text": text, "parse_mode": "HTML"})
    return res.status_code == 200

def journal(ws, s):
    exit_ = num({"SL": s["sl"], "BE": s["entry"]}.get(s["status"]) or s.get(s["status"].lower()))
    r = round((exit_ - num(s["entry"])) * (1 if s["side"] == "BUY" else -1) / abs(num(s["entry"]) - num(s["sl"])), 2)
    accounts = ws.setdefault("accounts", [])
    mine = [a for a in (ws.get("prefs") or {}).get("sigAccounts") or [] if a.get("id") in (s.get("accts") or [])]
    for a in mine:
        if not any(x.get("id") == f"sig_{a['id']}" for x in accounts):
            accounts.append({**(accounts[0] if accounts else {}), "id": f"sig_{a['id']}", "name": a["name"], "type": f"SIGNAL {a['type']}", "startCap": a["capital"], "locked": False})
    if not any(a.get("id") == "dct_auto" for a in accounts):
        accounts.append({**(accounts[0] if accounts else {}), "id": "dct_auto", "name": "DCT Automatic", "type": "SIGNAL AUTO", "startCap": 0, "locked": False})
    tid = "sigtr_" + s["id"]
    trades = ws.setdefault("trades", [])
    if tid in (ws.get("deleted") or {}) or any(t.get("id") == tid for t in trades): return
    crypto = bool(CRYPTO.match(s["symbol"]))
    entry_log = ({"id": tid, "signalId": s["id"], "accountId": "dct_auto", "pair": s["symbol"], "date": s.get("date"), "time": s.get("time") or "00:00",
        "side": "LONG" if s["side"] == "BUY" else "SHORT", "session": s.get("session") or "", "outcome": "WIN" if r > 0 else "LOSS" if r < 0 else "BE",
        "style": "Day Trade", "rrVal": r, "rrText": f"{r:+}R", "pnl": round(r * num(s.get("risk")), 2), "pnlAuto": False, "fee": 0,
        "marketClass": "Crypto" if crypto else "Forex / CFD / Futures", "region": "", "entry": str(s["entry"]), "sl": str(s["sl"]), "tp": str(s.get("tp1") or ""),
        "news": s.get("news") or ["No News"], "psych": [], "setup": [], "notes": f"[Otomatis dari signal: {s['status']}] {s.get('reason') or ''}".strip(),
        "beforeUrl": s.get("before") or s.get("autoBefore") or "", "afterUrl": s.get("after") or "", "updatedAt": int(time.time() * 1000)})
    entry_log["setup"] = [s.get("reason")] if s.get("reason") else []
    tf, mid = int(s.get("tf") or 5), int(s.get("htf") or {1: 15, 5: 60, 15: 240}.get(int(s.get("tf") or 5), 1440))
    name = lambda m: "D1" if m >= 1440 else f"H{m // 60}" if m >= 60 else f"M{m}"
    frames = f"HTF {name(60 if mid <= 15 else 240 if mid <= 60 else 1440)} · MTF {name(mid)} · LTF {name(tf)}"
    if tf == 1: entry_log["style"] = "Scalping"
    entry_log["notes"] = f"[Otomatis dari signal: {s['status']}] {frames}\n{s.get('reason') or ''}\n{s.get('note') or ''}".strip()
    for i, a in enumerate(mine or [None]):
        row = dict(entry_log)
        if a: row.update(id=tid + (f"_{a['id']}" if i else ""), accountId=f"sig_{a['id']}", pnl=round(r * num(a["capital"]) * num(a["riskPct"]) / 100, 2))
        trades.insert(0, row)

async def scan(client, rtdb, encode, decode, path, key, only=None):
    """Cari signal baru dengan model. Simpan dulu, baru kirim Telegram."""
    ws = decode(await rtdb("GET", path) or {})
    cfg = {**model.DEFAULT, **((ws.get("prefs") or {}).get("model") or {})}
    now = int(time.time() * 1000)
    beat = f"{path.rsplit('/', 1)[0]}/heartbeat"
    period = model.CHAINS.get(cfg["chain"], model.CHAINS["H4"])[3] * 60000
    scalp = cfg.get("scalp") != "off"
    if scalp: period = 60000
    bar = now // period
    if not cfg["on"]: return []
    text = str(cfg["pairs"]).upper()
    pairs = model.ALL_PAIRS if text.strip() == "ALL" else [x.strip() for x in text.split(",") if x.strip()][:30]
    accounts = [a for a in (ws.get("prefs") or {}).get("sigAccounts") or [] if a.get("type") != "BACKTEST"]
    wants = lambda a, sym: a.get("pairs") == "ALL" or sym in str(a.get("pairs", "")).split(",")
    if accounts:  # pair yang discan = gabungan pilihan semua akun LIVE/DEMO
        chosen = [x for a in accounts for x in (model.ALL_PAIRS if a.get("pairs") == "ALL" else str(a.get("pairs", "")).split(",")) if x]
        pairs = list(dict.fromkeys(chosen))[:30]
    done = await rtdb("GET", f"{beat}/done") or {}
    size = int(os.environ.get("SCAN_BATCH", "16"))  # turunkan jika kuota data habis
    if only: pairs = [p for p in pairs if p == only]
    batch = [p for p in pairs if done.get(p) != bar][:size]
    if not batch: return []
    await rtdb("PATCH", f"{beat}/done", json={p: bar for p in batch})
    status, errors = dict(ws.get("modelStatus") or {}), []
    gate, lock = asyncio.Semaphore(6), asyncio.Lock()

    async def history(symbol, step):
        rows = await candles(client, symbol, now - {1: 5, 5: 25}.get(step, 70) * 86400000, key, step)
        return rows if rows and now - rows[-1]["t"] <= 3 * step * 60000 else None

    async def one(symbol):
        if not model.in_killzone(cfg, now):
            status[symbol] = f"di luar killzone ({cfg['kz']} New York)"; return
        mine = [s for s in ws.get("signals") or [] if s.get("symbol") == symbol and s.get("auto")]
        if any(s.get("status") == "RUN" for s in mine):
            status[symbol] = "ada posisi berjalan"; return
        full = lambda m1: sum(now - (s.get("placedAt") or 0) < 20 * 3600000 and (s.get("tf") == 1) == m1 for s in mine) >= int(cfg["max"])
        try:
            async with gate:
                step = model.CHAINS.get(cfg["chain"], model.CHAINS["H4"])[3]
                rows = await history(symbol, step)
                if not rows: status[symbol] = "market tutup / data tidak tersedia"; return
                far = await history(symbol, 15) if str(cfg.get("dtf")) == "1440" and step == 5 else None
                seen = {(s.get("sweepAt"), s.get("entryNo")) for s in mine}
                sig, status[symbol] = model.analyze(rows, {**cfg, "_seen": seen, "symbol": symbol}, now, far)
                if rows[-1]["t"] < bar * period:  # candle yang baru close belum final: cek lagi
                    await rtdb("DELETE", f"{beat}/done/{symbol}")
                if sig and full(sig["tf"] == 1):
                    sig, status[symbol] = None, "batas signal harian tercapai"
                if not sig and scalp and not full(True):
                    fast = await history(symbol, 1)
                    if fast:
                        sig, note = model.brain(model.analyze_cycle(fast, cfg, now, 1), fast, {**cfg, "symbol": symbol}, now)
                        if not model.unused(sig, {"_seen": seen}):
                            sig, more = model.brain(model.analyze_silver(fast, cfg, now, 1), fast, cfg, now)
                            note += " | " + more
                        status[symbol] += " | " + note
                        if not model.unused(sig, {"_seen": seen}): sig = None
                        if sig: rows = fast
                if not sig or any(s.get("key") == sig["key"] or (s.get("sweepAt"), s.get("entryNo")) == (sig["sweepAt"], sig["entryNo"]) for s in mine): return
                async def optional(sym, step):
                    try: return await history(sym, step) if sym else None
                    except Exception: return None
                other, long = await asyncio.gather(optional(model.PARTNER.get(symbol), sig["tf"]), optional(symbol, 15))
                new = model.make_signal(model.confirm(sig, rows, other, long, now), symbol, cfg)
                new["accts"] = [a["id"] for a in accounts if wants(a, symbol)]
                if cfg.get("grade") in ("A", "B") and new["grade"] > cfg["grade"]:
                    status[symbol] = f"setup grade {new['grade']} di bawah filter {cfg['grade']}"; return
                async with lock:  # simpan lalu langsung kirim, tanpa menunggu pair lain
                    fresh = decode(await rtdb("GET", path) or {})
                    old = fresh.get("signals") or []
                    if any(x.get("symbol") == symbol and x.get("auto") and (x.get("status") == "RUN" or (x.get("sweepAt"), x.get("entryNo")) == (new["sweepAt"], new["entryNo"])) for x in old):
                        return
                    today = [x for x in old if x.get("auto") and x.get("date") == new["date"]]
                    new["no"] = len(today) + 1
                    new["cycle"] = f"{sum(x.get('symbol') == symbol for x in today) + 1}/{int(cfg['max'])}"
                    await rtdb("PATCH", path, json=encode({"signals": [new] + old, "updatedAt": int(time.time() * 1000)}))
                try: png = picture(new, rows, "")
                except Exception: png = None  # gambar gagal tidak boleh menahan notifikasi
                if await telegram(client, {**new, "lang": cfg.get("lang")}, "ENTRY", png):
                    async with lock:
                        prefs = decode(await rtdb("GET", f"{path}/prefs") or {})
                        prefs["tgSent"] = {**(prefs.get("tgSent") or {}), f"{new['id']}:ENTRY": 1}
                        await rtdb("PATCH", path, json=encode({"prefs": prefs, "updatedAt": int(time.time() * 1000)}))
        except Exception as e:
            errors.append(f"{symbol}: {type(e).__name__}")
            await rtdb("DELETE", f"{beat}/done/{symbol}")  # coba lagi menit berikutnya

    await asyncio.gather(*(one(p) for p in batch))
    if status != (ws.get("modelStatus") or {}):
        await rtdb("PATCH", path, json=encode({"modelStatus": status, "updatedAt": int(time.time() * 1000)}))
    return errors

_MONITOR = asyncio.Lock()

async def monitor(rtdb, encode, decode, path, scan_errors=(), only=None):
    """Cek posisi berjalan (BE/SL/TP) dan kirim notifikasinya."""
    async with _MONITOR:
        ws = decode(await rtdb("GET", path) or {})
        version, prefs = ws.get("updatedAt"), ws.get("prefs") or {}
        key = os.environ.get("TWELVEDATA_KEY") or prefs.get("priceKey") or prefs.get("tdKey") or ""
        sent, changed, errors, cache = prefs.get("tgSent") or {}, False, list(scan_errors), {}
        live = await rtdb("GET", "dct_feed_at") or {}
        async with httpx.AsyncClient(timeout=15) as client:
            for s in ws.get("signals") or []:
                if s.get("status") != "RUN" or num(s.get("entry")) <= 0 or num(s.get("sl")) <= 0 or num(s["entry"]) == num(s["sl"]): continue
                # hemat kuota Twelve Data: forex/emas dicek tiap 5 menit
                fresh_feed = time.time() * 1000 - (live.get(s["symbol"]) or 0) < 120000
                if only and s["symbol"] != only: continue
                if s["symbol"][:3] in METAL and not fresh_feed and int(s.get("tf") or 5) != 1 and int(time.time() // 60) % 5: continue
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
                        if sent.get(mark): continue
                        try:
                            step = 1 if int(s.get("tf") or 5) == 1 else 5
                            history = await candles(client, s["symbol"], since - (2 if step == 1 else 10) * 86400000, key, step)
                            png = picture(s, history, "")
                        except Exception:
                            png = None
                        if await telegram(client, s, stage, png):
                            sent[mark], changed = 1, True
                            # catat sekarang juga: tanpa ini notifikasi terkirim dua kali bila data berubah
                            saved = decode(await rtdb("GET", f"{path}/prefs") or {})
                            saved["tgSent"] = {**(saved.get("tgSent") or {}), mark: 1}
                            await rtdb("PATCH", path, json=encode({"prefs": saved}))
                except Exception as e:  # satu signal gagal tidak menghentikan yang lain; jangan bocorkan URL berisi key
                    errors.append(f"{s.get('symbol')}: {type(e).__name__}")
        if changed:
            # aplikasi menyimpan saat pekerja berjalan: ulangi di menit berikutnya
            if await rtdb("GET", f"{path}/updatedAt") != version:
                return {"skipped": "data berubah", "errors": errors}
            ws["prefs"] = {**decode(await rtdb("GET", f"{path}/prefs") or {}), "tgSent": sent}
            patch = {k: ws.get(k) for k in ("signals", "trades", "accounts", "prefs")}
            patch["updatedAt"] = int(time.time() * 1000)
            await rtdb("PATCH", path, json=encode(patch))
        return {"ok": True, "changed": changed, "errors": errors}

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
        if rows and owner_key():
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    path = f"dct_accounts/{owner_key()}/workspace"
                    await scan(client, rtdb, encode, decode, path, os.environ.get("TWELVEDATA_KEY", ""), only=symbol)
                await monitor(rtdb, encode, decode, path, only=symbol)
            except Exception as e:
                print("scan feed:", type(e).__name__)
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

    @router.post("/api/sigbacktest")
    async def signal_backtest(body: dict = Body(...), authorization: str = Header("")):
        """Backtest bertahap (maks 8 detik per panggilan); hasilnya disimpan aplikasi ke jurnal akun BACKTEST."""
        user, symbol, mode = str(body.get("user")), str(body.get("symbol")), str(body.get("model"))
        only_owner(user, authorization)
        if not re.match(r"^[A-Z0-9]{2,12}$", symbol) or mode not in ("direction", "ila", "sb", "cycle", "c2c3"):
            raise HTTPException(400, "Permintaan salah")
        ws = decode(await rtdb("GET", f"dct_accounts/{user}/workspace") or {})
        prefs = ws.get("prefs") or {}
        cfg = {**model.DEFAULT, **(prefs.get("model") or {}), "symbol": symbol, "mode": mode, "chain": "H4"}
        now = int(time.time() * 1000)
        days = min(max(int(body.get("days") or 5), 1), 12)
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                rows = await candles(client, symbol, now - (days + 9) * 86400000, os.environ.get("TWELVEDATA_KEY") or prefs.get("priceKey") or prefs.get("tdKey") or "", 5)
        except Exception:
            raise HTTPException(502, "Harga tidak tersedia")
        start = int(body.get("cursor") or now - days * 86400000)
        i = next((n for n, c in enumerate(rows) if c["t"] >= start), len(rows))
        i = max(i, 600)
        if len(rows) <= 600: raise HTTPException(422, "Riwayat candle kurang untuk backtest")
        pos, seen, trades = body.get("open"), {tuple(x) for x in body.get("seen") or []}, []
        clock = time.monotonic()
        while i < len(rows) and time.monotonic() - clock < 8:
            c = rows[i]
            if pos:
                d = 1 if pos["side"] == "BUY" else -1
                stopped = c["l"] <= pos["sl"] if d > 0 else c["h"] >= pos["sl"]
                won = c["h"] >= pos["tp1"] if d > 0 else c["l"] <= pos["tp1"]
                if stopped or won:  # SL dianggap kena dulu
                    r = -1 if stopped else round(abs(pos["tp1"] - pos["entry"]) / abs(pos["entry"] - pos["sl"]), 2)
                    trades.append({**pos, "r": r}); pos = None
            else:
                sig, _ = model.analyze(rows[max(0, i - 1499):i + 1], {**cfg, "_seen": seen}, c["t"] + 300000)
                if sig:
                    seen.add((sig["sweepAt"], sig["entryNo"]))
                    pos = {"side": sig["side"], "entry": sig["entry"], "sl": sig["sl"], "tp1": sig["tp1"], "t": c["t"] + 300000,
                           "reason": sig["reason"], "note": sig["note"][:900]}
            i += 1
        done = i >= len(rows)
        return {"trades": trades, "done": done, "cursor": None if done else rows[i]["t"], "open": pos, "seen": sorted(seen)}

    @router.get("/api/narrative")
    async def live_narrative(user: str, symbol: str, authorization: str = Header("")):
        only_owner(user, authorization)
        if not re.match(r"^[A-Z0-9]{2,12}$", symbol): raise HTTPException(400, "Permintaan salah")
        ws = decode(await rtdb("GET", f"dct_accounts/{user}/workspace") or {})
        prefs = ws.get("prefs") or {}
        cfg = {**model.DEFAULT, **(prefs.get("model") or {}), "symbol": symbol}
        now = int(time.time() * 1000)
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                key = os.environ.get("TWELVEDATA_KEY") or prefs.get("priceKey") or prefs.get("tdKey") or ""
                rows = await candles(client, symbol, now - 25 * 86400000, key, 5)
                pair = []
                if model.PARTNER.get(symbol):
                    try: pair = await candles(client, model.PARTNER[symbol], now - 5 * 86400000, key, 5)
                    except Exception: pair = []
        except Exception:
            raise HTTPException(502, "Harga tidak tersedia")
        data = model.narrative(rows, cfg, now, pair)
        if rows: data["stale"] = now - rows[-1]["t"] > 15 * 60000
        return data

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
        return await monitor(rtdb, encode, decode, path, scan_errors)

    return router
