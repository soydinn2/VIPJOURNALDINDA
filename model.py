"""Direction Model: H4 FVG -> H1 sweep -> M15 iFVG+CISD -> M5 stop hunt+CISD. Berbasis aturan, hanya candle yang sudah close.
Logika ditulis untuk SELL; BUY = harga dicerminkan (dikali -1)."""
import time, uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY, WIB = ZoneInfo("America/New_York"), timezone(timedelta(hours=7))
ALL_PAIRS = ("XAUUSD BTCUSDT ETHUSDT EURUSD GBPUSD USDJPY AUDUSD NZDUSD USDCAD USDCHF EURJPY GBPJPY NAS100 US30 SPX500 USOIL").split()
CHAINS = {"H4": (240, 60, 15, 5), "D1": (1440, 240, 60, 15)}
NAME = {1440: "D1", 240: "H4", 60: "H1", 15: "M15", 5: "M5"}
DEFAULT = {"on": False, "pairs": "XAUUSD", "chain": "H4", "bias": "auto", "rr": 2, "max": 2, "risk": 0, "kz": "0-24", "mmxm": "wajib"}

def group(rows, tf):
    """Gabungkan candle. Jangkar 17:00 New York (H4 = 17, 21, 01, 05, 09, 13)."""
    out = []
    for c in rows:
        d = datetime.fromtimestamp(c["t"] / 1000, NY) + timedelta(hours=7)  # 17:00 NY jadi 00:00
        key = (d.date(), (d.hour * 60 + d.minute) // tf)
        if out and out[-1]["k"] == key:
            g = out[-1]; g["h"] = max(g["h"], c["h"]); g["l"] = min(g["l"], c["l"]); g["c"] = c["c"]
        else:
            out.append({**c, "k": key})
    return out

flip = lambda rows: [{**c, "o": -c["o"], "h": -c["l"], "l": -c["h"], "c": -c["c"]} for c in rows]

def swings(rows, key, n=2):
    best = max if key == "h" else min
    return [(i, rows[i][key]) for i in range(n, len(rows) - n) if rows[i][key] == best(x[key] for x in rows[i - n:i + n + 1])]

def fvgs(rows, i):
    """FVG berumur maks 40 candle sebelum i: (bullish?, bawah, atas, index)."""
    for k in range(max(2, i - 40), i):
        a, b = rows[k - 2], rows[k]
        if a["h"] < b["l"]: yield True, a["h"], b["l"], k
        if a["l"] > b["h"]: yield False, b["h"], a["l"], k

def direction_liquidity(rows):
    """Arkein/ILA: harga bergerak dari liquidity ke liquidity. Hasil: (arah, asal -> target)."""
    if len(rows) < 8: return 0, "candle arah kurang"
    event = None
    highs, lows = swings(rows, "h"), swings(rows, "l")
    for i in range(3, len(rows)):
        c = rows[i]
        for j, p in highs:
            if j + 2 < i and c["h"] > p and max(x["h"] for x in rows[j + 1:i]) <= p:
                event = (-1, "ERL") if c["c"] < p else (1, "break")
        for j, p in lows:
            if j + 2 < i and c["l"] < p and min(x["l"] for x in rows[j + 1:i]) >= p:
                event = (1, "ERL") if c["c"] > p else (-1, "break")
        for bull, lo, hi, k in fvgs(rows, i):
            old = rows[k + 1:i]
            if bull and c["l"] <= hi and all(x["l"] > hi for x in old):  # sentuhan pertama saja
                event = (1, "IRL") if c["c"] > lo else (-1, "break")
            if not bull and c["h"] >= lo and all(x["h"] < lo for x in old):
                event = (-1, "IRL") if c["c"] < hi else (1, "break")
    if not event: return 0, "belum ada arah jelas"
    d, src = event
    price, key = rows[-1]["c"], "h" if d > 0 else "l"
    open_ = [p for j, p in swings(rows, key) if (p - price) * d > 0 and all((x[key] - p) * d <= 0 for x in rows[j + 1:])]
    targets = [(abs(p - price), ("SWH " if d > 0 else "SWL ") + f"{p:g}") for p in open_]
    if src == "ERL":  # ERL boleh menuju IRL
        for bull, lo, hi, k in fvgs(rows, len(rows)):
            edge = lo if d > 0 else hi
            if bull != (d > 0) and (edge - price) * d > 0 and all((x[key] - edge) * d < 0 for x in rows[k + 1:]):
                targets.append((abs(edge - price), f"FVG {edge:g}"))
    goal = min(targets)[1] if targets else "liquidity baru"
    return d, f"{'sweep/break' if src == 'break' else src} → {goal}"

def swept(rows, look):
    """Sweep: menembus swing high lama tetapi close kembali di bawahnya. Hasil: index candle sweep terbaru."""
    hs = swings(rows, "h")
    for i in range(len(rows) - 1, max(2, len(rows) - look) - 1, -1):
        for j, p in reversed(hs):
            if j + 2 < i and rows[i]["h"] > p > rows[i]["c"] and max(x["h"] for x in rows[j + 1:i]) <= p:
                if all(x["c"] <= rows[i]["h"] for x in rows[i + 1:]):
                    return i
    return None

def cisd(rows):
    """Close di bawah open candle pertama dari rangkaian naik menuju high. Hasil: index candle pemicu."""
    top = max(range(len(rows)), key=lambda i: rows[i]["h"])
    i = top
    while i > 0 and rows[i]["c"] < rows[i]["o"]: i -= 1
    while i > 0 and rows[i - 1]["c"] > rows[i - 1]["o"]: i -= 1
    level = rows[i]["o"]
    return next((k for k in range(top, len(rows)) if rows[k]["c"] < level), None)

def at_fvg(c, start, today_high):
    """Harga hari ini menyentuh FVG bearish lama (IRL) yang belum ditembus close."""
    for k in range(len(c) - 1, max(1, len(c) - 60), -1):
        a, b = c[k - 2], c[k]
        if b["t"] < start and a["l"] > b["h"] and today_high >= b["h"] and all(x["c"] <= a["l"] for x in c[k + 1:]) and all(x["h"] < b["h"] for x in c[k + 1:] if x["t"] < start):
            return True
    return False

def cisd_level(rows):
    top = max(range(len(rows)), key=lambda i: rows[i]["h"])
    i = top
    while i > 0 and rows[i]["c"] < rows[i]["o"]: i -= 1
    while i > 0 and rows[i - 1]["c"] > rows[i - 1]["o"]: i -= 1
    return rows[i]["o"]

def analyze(base, cfg, now_ms, long=None):
    """Direction Model: H4 > H1 > M15 > M5. base = candle M5. Logika SELL; BUY dicerminkan."""
    bt, st, ct, et = CHAINS.get(cfg["chain"], CHAINS["H4"])
    dtf = int(cfg.get("dtf") or 0) if str(cfg.get("dtf")).isdigit() else bt
    base = [c for c in base if c["t"] + et * 60000 <= now_ms]
    if len(base) < 500: return None, "data belum cukup"
    src = [c for c in long if c["t"] + 900000 <= now_ms] if long and dtf == 1440 else base
    d, why = direction_liquidity(group(src, dtf)[:-1])
    forced = {"bullish": 1, "bearish": -1}.get(cfg["bias"])
    if forced: d, why = forced, "bias diatur manual"
    if not d: return None, "1/7 " + why
    side = "SELL" if d < 0 else "BUY"
    rows = base if d < 0 else flip(base)
    head = f"{NAME[dtf]} {'bearish (OHLC)' if d < 0 else 'bullish (OLHC)'}: {why}"
    wait = lambda n, text: (None, f"{side} {n}/7 menunggu {text}")
    last = datetime.fromtimestamp(rows[-1]["t"] / 1000, NY)
    day = last.replace(hour=18, minute=0, second=0, microsecond=0)
    if day > last: day -= timedelta(days=1)
    if bt == 1440: day -= timedelta(days=(day.weekday() - 6) % 7)
    start = day.timestamp() * 1000
    two = (day + timedelta(days=1)).replace(hour=2).timestamp() * 1000
    today = [c for c in rows if c["t"] >= start]
    london = [c for c in today if c["t"] >= two]
    if not london: return wait(2, "candle 02:00 New York (London)")
    high = max(c["h"] for c in today)
    if high <= today[0]["o"] or not at_fvg(group(rows, bt), start, high):
        return wait(3, "manipulasi dari daily open 18:00 ke FVG " + NAME[bt])
    h1 = group(rows, st)
    if not at_fvg(h1, start, high) or swept(h1, sum(c["t"] >= start for c in h1)) is None:
        return wait(4, f"FVG + sweep {NAME[st]}")
    m15 = group(rows, ct)
    i = swept(m15, sum(c["t"] >= start for c in m15))
    if i is None: return wait(5, "sweep " + NAME[ct])
    inverted = any(m15[k - 2]["h"] < m15[k]["l"] and any(x["c"] < m15[k - 2]["h"] for x in m15[k + 1:])
                   for k in range(max(2, i - 16), min(len(m15), i + 2)))
    part = m15[max(0, i - 12):]
    j = cisd(part)
    if not inverted or j is None: return wait(5, "inversion FVG + CISD " + NAME[ct])
    ready = part[j]["t"] + ct * 60000
    def build(peak, no, steps, leg):
        entry = rows[-1]["c"]
        atr = sum(c["h"] - c["l"] for c in rows[-20:]) / 20
        stop = peak + atr * 0.2
        risk, rr = stop - entry, float(cfg["rr"])
        old = m15[-300:]
        lows = [p for n, p in swings(old, "l") if p < entry and min(x["l"] for x in old[n + 1:]) >= p]
        if not lows: return None, f"{side} · tidak ada liquidity target"
        target = max(lows)  # liquidity terdekat (LRLR)
        if risk <= 0 or entry - target < rr * risk: return None, f"{side} · liquidity terdekat kurang dari RR 1:{rr:g}, lewati"
        px = lambda v: round(abs(v), 5)
        return {"side": side, "entry": px(entry), "sl": px(stop), "tp1": px(target), "tf": et, "sweepAt": m15[i]["t"], "entryNo": no, "sweep": px(m15[i]["h"]), "cisd": px(cisd_level(leg)), "htf": ct,
                "reason": f"Entry {no}: Direction Model + ILA", "key": rows[-1]["t"],
                "note": f"Entry {no} · {head}\n✅ Open 18:00 → FVG {NAME[bt]}\n✅ FVG + sweep {NAME[st]}\n✅ Sweep + iFVG + CISD {NAME[ct]}\n{steps}"}, f"SIGNAL {side} Entry {no}"
    # Entry 2 (ILA): retrace ke FVG M15 hasil expansion, lalu CISD M5 kedua
    for n in range(len(m15) - 1, i + 1, -1):
        a, b = m15[n - 2], m15[n]
        if b["t"] < ready or a["l"] <= b["h"] or any(x["c"] > a["l"] for x in m15[n + 1:]): continue
        back = [x for x in rows if x["t"] >= b["t"] + ct * 60000]
        touch = next((q for q, x in enumerate(back) if x["h"] >= b["h"]), None)
        if touch is None: continue
        leg = back[max(0, touch - 12):]
        k = cisd(leg)
        if k is not None and k >= len(leg) - 2:
            if max(x["h"] for x in back[touch:]) < m15[i]["h"]:
                return build(max(x["h"] for x in back[touch:]), 2, "✅ Retrace FVG M15\n✅ CISD M5 kedua", leg)
    seg = [c for c in rows if c["t"] >= m15[i]["t"]]
    first = next((n for n, c in enumerate(seg) if c["t"] >= ready), None)
    if first is None: return wait(6, "retrace M5")
    top = max(range(first, len(seg)), key=lambda n: seg[n]["h"])
    peak = seg[top]["h"]
    hunted = any(n < top and peak > p for n, p in swings(seg, "h"))
    if not hunted or peak < london[0]["o"] or peak >= m15[i]["h"]:
        return wait(6, "stop hunt M5 + open 02:00 diambil")
    leg = seg[max(first, top - 12):]
    k = cisd(leg)
    if k is None or k < len(leg) - 2: return wait(7, "CISD M5 close")
    return build(peak, 1, "✅ Stop hunt + open 02:00\n✅ CISD M5", leg)

def in_killzone(cfg, now_ms):
    hour = datetime.fromtimestamp(now_ms / 1000, NY).hour
    try:
        return any(a <= hour < b for a, b in (map(int, x.split("-")) for x in str(cfg["kz"]).split(",")))
    except ValueError:
        return False

PARTNER = {"XAUUSD": "XAGUSD", "EURUSD": "GBPUSD", "GBPUSD": "EURUSD", "AUDUSD": "NZDUSD", "NZDUSD": "AUDUSD",
           "NAS100": "SPX500", "SPX500": "NAS100", "US30": "SPX500", "BTCUSDT": "ETHUSDT", "ETHUSDT": "BTCUSDT"}

def analyze_all(base5, base15, cfg, now_ms):
    """chain ALL: cek D1 dulu (lebih kuat), lalu H4."""
    notes = []
    for chain, base in (("D1", base15), ("H4", base5)):
        sig, status = analyze(base, {**cfg, "chain": chain}, now_ms)
        if sig: return sig, status
        notes.append(f"{chain}: {status}")
    return None, " | ".join(notes)

def consolidation(rows, high):
    """MMXM: original consolidation = 8 candle sempit, jauh di bawah high."""
    atr = sum(c["h"] - c["l"] for c in rows[-100:]) / min(100, len(rows))
    for i in range(len(rows) - 8, -1, -1):
        w = rows[i:i + 8]
        top, bot = max(c["h"] for c in w), min(c["l"] for c in w)
        if top - bot <= 3 * atr and high - top >= 3 * atr:
            return bot
    return None

def confirm(sig, rows, other, long, now_ms):
    """Konfluensi ILA 3.0 + Arkein. Hanya memberi grade, tidak memblokir signal."""
    sell = sig["side"] == "SELL"
    norm = lambda r: [c for c in (r if sell else flip(r)) if c["t"] + sig["tf"] * 60000 <= now_ms]
    a, t = norm(rows), sig["sweepAt"]
    smt = None
    if other:
        b = norm(other)
        span = 240 * 60000
        old = [c["h"] for c in b if t - 6 * span <= c["t"] < t - span]
        new = [c["h"] for c in b if c["t"] >= t - span]
        if old and new: smt = max(new) <= max(old)
    d1 = direction_liquidity(group(long, 1440)[:-1])[0] if long else 0
    origin = consolidation(group(a, 60), abs(sig["sl"]) if sell else -sig["sl"])
    hour = datetime.fromtimestamp(now_ms / 1000, NY).hour
    checks = [("Daily direction searah", d1 == (-1 if sell else 1)),
              ("SSMT divergence", smt is True),
              ("Silver Bullet", hour in (3, 10, 14)),
              ("MMXM original consolidation", origin is not None)]
    score = sum(ok for _, ok in checks)
    grade = "A" if score >= 3 else "B" if score == 2 else "C"
    note = f"Grade {grade} ({score}/4)\n" + "\n".join(f"{'✅' if ok else '▫️'} {name}" for name, ok in checks)
    if smt is None: note += " · SSMT tidak bisa dicek"
    seg = a[-300:]
    top = max((i for i, c in enumerate(seg) if c["t"] >= t), key=lambda i: seg[i]["h"], default=None)
    if top is not None:
        lows = [p for i, p in swings(seg, "l") if i < top]
        if lows and seg[top]["h"] > lows[-1]:
            p1, p0 = seg[top]["h"], lows[-1]
            lv = lambda n: round(abs(p0 - n * (p1 - p0)), 5)
            note += f" · StDev -2 {lv(2):g}, -2.5 {lv(2.5):g}, -4 {lv(4):g}"
    return {**sig, "grade": grade, "note": f"{note} · Daily Q{(hour - 18) % 24 // 6 + 1}\n{sig['note']}"}

def make_signal(found, symbol, cfg):
    now = datetime.now(WIB); ms = int(time.time() * 1000)
    pip = .01 if symbol.endswith("JPY") else .1 if symbol.startswith("XAU") else .0001 if len(symbol) == 6 and symbol.isalpha() else 1
    return {**found, "id": "sg_" + uuid.uuid4().hex[:12], "symbol": symbol, "status": "RUN", "watch": True, "market": True, "auto": True,
            "placedAt": ms, "filledAt": ms, "date": now.strftime("%Y-%m-%d"), "time": now.strftime("%H:%M"), "session": "",
            "tp2": 0, "tp3": 0, "risk": float(cfg.get("risk") or 0), "pip": pip, "accountId": "dct_auto", "news": ["No News"], "before": "", "after": ""}
