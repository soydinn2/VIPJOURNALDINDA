"""Model DCT: bias HTF (IRL/ERL) -> POI -> sweep -> CISD -> entry. Berbasis aturan, hanya candle yang sudah close.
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

def bias_of(rows):
    """Peristiwa terakhir menentukan arah: sweep ERL (balik), FVG direspon, atau FVG ditembus (iFVG)."""
    events = []
    highs, lows = swings(rows, "h"), swings(rows, "l")
    for i in range(3, len(rows)):
        c = rows[i]
        for j, p in highs[-40:]:
            if j + 2 < i and max(x["h"] for x in rows[j + 1:i]) <= p < c["h"]:
                events.append((i, -1, "sweep buyside, menuju IRL bawah") if c["c"] < p else (i, 1, "break high, delivery buyside"))
        for j, p in lows[-40:]:
            if j + 2 < i and min(x["l"] for x in rows[j + 1:i]) >= p > c["l"]:
                events.append((i, 1, "sweep sellside, menuju IRL atas") if c["c"] > p else (i, -1, "break low, delivery sellside"))
        for k in range(max(2, i - 30), i):
            a, b = rows[k - 2], rows[k]
            if a["l"] > b["h"]:  # FVG bearish
                if b["h"] < c["h"] and c["h"] >= b["h"] and c["c"] < b["h"]: events.append((i, -1, "FVG bearish direspon, IRL ke ERL"))
                elif c["c"] > a["l"] >= rows[i - 1]["c"]: events.append((i, 1, "iFVG bullish"))
            if a["h"] < b["l"]:  # FVG bullish
                if c["l"] <= b["l"] and c["c"] > b["l"]: events.append((i, 1, "FVG bullish direspon, IRL ke ERL"))
                elif c["c"] < a["h"] <= rows[i - 1]["c"]: events.append((i, -1, "iFVG bearish"))
    if not events: return 0, "belum ada arah jelas"
    _, d, why = max(events, key=lambda e: e[0])
    return d, why

def poi(htf, day_open, day_high):
    """Manipulasi naik dulu (OHLC): sentuh open 18:00 atau FVG bearish HTF."""
    for k in range(len(htf) - 1, max(1, len(htf) - 30), -1):
        a, b = htf[k - 2], htf[k]
        if a["l"] > b["h"] and day_high >= b["h"] and all(x["c"] <= a["l"] for x in htf[k + 1:]):
            return "FVG " + "HTF"
    return "Open 18:00" if day_open is not None and day_high >= day_open else ""

def consolidation(rows, high):
    """MMXM: original consolidation = 8 candle sempit terakhir, jauh di bawah high SMR."""
    atr = sum(c["h"] - c["l"] for c in rows[-100:]) / min(100, len(rows))
    for i in range(len(rows) - 8, -1, -1):
        w = rows[i:i + 8]
        top, bot = max(c["h"] for c in w), min(c["l"] for c in w)
        if top - bot <= 3 * atr and high - top >= 3 * atr:
            return bot
    return None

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

def analyze(base, cfg, now_ms):
    """base = candle timeframe entry. Hasil: (signal atau None, status untuk layar)."""
    bt, st, ct, et = CHAINS.get(cfg["chain"], CHAINS["H4"])
    base = [c for c in base if c["t"] + et * 60000 <= now_ms]
    if len(base) < 500: return None, "data belum cukup"
    htf = group(base, bt)[:-1]
    d, why = bias_of(htf)
    forced = {"bullish": 1, "bearish": -1}.get(cfg["bias"])
    if forced: d, why = forced, "bias diatur manual"
    if not d: return None, why
    side = "SELL" if d < 0 else "BUY"
    head = f"{NAME[bt]} {'bearish (OHLC)' if d < 0 else 'bullish (OLHC)'}: {why}"
    rows = base if d < 0 else flip(base)
    htf = htf if d < 0 else flip(htf)
    last = datetime.fromtimestamp(rows[-1]["t"] / 1000, NY)
    start = last.replace(hour=18, minute=0, second=0, microsecond=0)
    if start > last: start -= timedelta(days=1)
    today = [c for c in rows if c["t"] >= start.timestamp() * 1000]
    where = poi(htf, today[0]["o"], max(c["h"] for c in today)) if today else ""
    prev = [c["h"] for c in rows if (start - timedelta(days=1)).timestamp() * 1000 <= c["t"] < start.timestamp() * 1000]
    if today and prev and max(c["h"] for c in today) > max(prev): where = "ERL (" + ("PDH" if d < 0 else "PDL") + ")"
    elif where.startswith("FVG"): where = f"IRL (FVG {NAME[bt]})"
    if not where: return None, head + " · menunggu harga ke open 18:00 / FVG " + NAME[bt]
    setup = group(rows, st)
    if swept(setup, 6) is None: return None, head + f" · POI {where}, menunggu sweep {NAME[st]}"
    mid = group(rows, ct)[-60:]
    i = swept(mid, 16)
    if i is None: return None, head + f" · menunggu sweep {NAME[ct]}"
    if cisd(mid[max(0, i - 12):]) is None: return None, head + f" · menunggu CISD {NAME[ct]}"
    since = [c for c in rows if c["t"] >= mid[i]["t"]]
    seg = [c for c in rows if c["t"] >= mid[max(0, i - 4)]["t"]]
    k = cisd(seg)
    if k is None or k < len(seg) - 2: return None, head + f" · menunggu CISD baru di {NAME[et]}"
    entry = rows[-1]["c"]
    atr = sum(c["h"] - c["l"] for c in rows[-20:]) / 20
    stop = max(c["h"] for c in since) + atr * 0.2
    risk, rr = stop - entry, float(cfg["rr"])
    targets = [p for _, p in swings(htf, "l") if p < entry] + [min(c["l"] for c in rows[-1500:])]
    if risk <= atr * 0.3: return None, head + " · SL terlalu sempit, lewati"
    if entry - min(targets) < rr * risk: return None, head + f" · liquidity tidak cukup untuk RR 1:{rr:g}"
    origin = consolidation(setup, stop)
    if cfg.get("mmxm", "wajib") == "wajib" and (origin is None or entry - origin < rr * risk):
        return None, head + " · MMXM: original consolidation belum cukup jauh"
    phase = ("MMSM" if d < 0 else "MMBM") + (f" ke consolidation {abs(origin):g}" if origin is not None else "")
    px = lambda v: round(abs(v), 5)
    return {"side": side, "entry": px(entry), "sl": px(stop), "tp1": px(entry - rr * risk), "tf": et,
            "reason": "Sweep + CISD", "key": rows[-1]["t"],
            "note": f"{NAME[bt]}>{NAME[st]}>{NAME[ct]}>{NAME[et]} · {head} · Key level {where} · {phase}"}, head + f" · SIGNAL {side}"

def in_killzone(cfg, now_ms):
    hour = datetime.fromtimestamp(now_ms / 1000, NY).hour
    try:
        return any(a <= hour < b for a, b in (map(int, x.split("-")) for x in str(cfg["kz"]).split(",")))
    except ValueError:
        return False

def make_signal(found, symbol, cfg):
    now = datetime.now(WIB); ms = int(time.time() * 1000)
    pip = .01 if symbol.endswith("JPY") else .1 if symbol.startswith("XAU") else .0001 if len(symbol) == 6 and symbol.isalpha() else 1
    return {**found, "id": "sg_" + uuid.uuid4().hex[:12], "symbol": symbol, "status": "RUN", "watch": True, "market": True, "auto": True,
            "placedAt": ms, "filledAt": ms, "date": now.strftime("%Y-%m-%d"), "time": now.strftime("%H:%M"), "session": "",
            "tp2": 0, "tp3": 0, "risk": float(cfg.get("risk") or 0), "pip": pip, "accountId": "dct_auto", "news": ["No News"], "before": "", "after": ""}
