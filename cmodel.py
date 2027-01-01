"""Direction Model: H4 FVG -> H1 sweep -> M15 iFVG+CISD -> M5 stop hunt+CISD. Berbasis aturan, hanya candle yang sudah close.
Logika ditulis untuk SELL; BUY = harga dicerminkan (dikali -1)."""
import time, uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY, WIB = ZoneInfo("America/New_York"), timezone(timedelta(hours=7))
ALL_PAIRS = ("XAUUSD BTCUSDT ETHUSDT EURUSD GBPUSD USDJPY AUDUSD NZDUSD USDCAD USDCHF EURJPY GBPJPY NAS100 US30 SPX500 USOIL").split()
CHAINS = {"H4": (240, 60, 15, 5), "D1": (1440, 240, 60, 15)}
NAME = {1440: "D1", 240: "H4", 60: "H1", 15: "M15", 5: "M5"}
DEFAULT = {"on": False, "pairs": "XAUUSD", "chain": "H4", "bias": "auto", "rr": 2, "max": 2, "risk": 0, "kz": "0-24", "mmxm": "wajib", "mode": "both", "scalp": "on", "lang": "ID", "grade": "all", "filter": "searah"}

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

def order_blocks(rows):
    """OB bearish (Imaginary Liquidity): swing high disweep, lalu close menembus open rangkaian candle naik.
    Hasil: (level, index aktif, ekstrem pembatal). Bullish = pakai flip(rows)."""
    out = []
    for j, p in swings(rows, "h", 1):
        i = next((n for n in range(j + 2, len(rows)) if rows[n]["h"] > p), None)
        if i is None: continue
        k = i
        while k > j and rows[k]["c"] <= rows[k]["o"]: k -= 1
        while k - 1 > j and rows[k - 1]["c"] > rows[k - 1]["o"]: k -= 1
        level, top = rows[k]["o"], rows[i]["h"]
        for m in range(i, min(i + 6, len(rows))):
            top = max(top, rows[m]["h"])
            if rows[m]["c"] < level:
                out.append((level, m + 1, top)); break
    return out

def direction_liquidity(rows, live=False):
    """DCT: liquidity ke liquidity. ERL = swing 3 candle, IRL = FVG. Hasil: (arah, asal -> target).
    live=True: candle terakhir belum close, hanya boleh menandai sentuhan FVG."""
    if len(rows) < 8: return 0, "candle arah kurang"
    erl, irl, event = [], [], None
    blocks = [[1, -lv, born, -ext, False] for lv, born, ext in order_blocks(flip(rows))] + \
             [[-1, lv, born, ext, False] for lv, born, ext in order_blocks(rows)]
    atr = sum(c["h"] - c["l"] for c in rows[-50:]) / len(rows[-50:])   # erl: (sisi, harga) · irl: [sisi, bawah, atas, sudah_disentuh]
    for i in range(2, len(rows)):
        c, forming = rows[i], live and i == len(rows) - 1
        found = []                   # (prioritas, arah, asal): displacement > sweep ERL > reaksi IRL
        for z in irl[:]:
            d, lo, hi, used = z
            touch = c["l"] <= hi if d > 0 else c["h"] >= lo
            through = c["c"] < lo if d > 0 else c["c"] > hi
            if through:              # FVG ditembus body: invalid, ikuti displacement (iFVG)
                irl.remove(z)
                if not forming: found.append((3, -d, "iFVG"))
            elif touch and not used:  # sekali pakai
                z[3] = True
                found.append((1, d, "IRL"))
        for lvl in erl[:]:
            side, p = lvl            # side 1 = swing high, -1 = swing low
            if not forming and (c["h"] > p if side > 0 else c["l"] < p):
                erl.remove(lvl)
                body = c["c"] > p if side > 0 else c["c"] < p
                found.append((3, side, "MSS") if body else (2, -side, "ERL"))
        # OB = pondasi cadangan: dipakai hanya bila tidak ada FVG yang masih valid di zona itu
        for ob in blocks:
            d, level, born, ext, used = ob
            if used or i < born or not (c["l"] <= level if d > 0 else c["h"] >= level): continue
            ob[4] = True                                             # sekali pakai
            if (c["c"] < ext if d > 0 else c["c"] > ext): continue   # tembus ekstrem: gugur
            zlo, zhi = sorted((level, ext))
            if not any(z[0] == d and not z[3] and z[1] <= zhi + atr and z[2] >= zlo - atr for z in irl):
                found.append((0.5, d, "OB"))
        if found: event = max(found)
        if forming: break
        a, m = rows[i - 2], rows[i - 1]   # level baru dikonfirmasi setelah candle i close
        if a["h"] < c["l"]: irl.append([1, a["h"], c["l"], False])
        if a["l"] > c["h"]: irl.append([-1, c["h"], a["l"], False])
        if m["h"] > a["h"] and m["h"] > c["h"]: erl.append((1, m["h"]))
        if m["l"] < a["l"] and m["l"] < c["l"]: erl.append((-1, m["l"]))
    if not event: return 0, "belum ada arah jelas"
    _, d, src = event
    price = rows[-1]["c"]
    targets = [(abs(p - price), ("SWH " if d > 0 else "SWL ") + f"{p:g}") for side, p in erl if side == d and (p - price) * d > 0]
    # Modul DCT Direction: FVG lawan yang BELUM terisi adalah magnet sebelum buyside/sellside; yang sudah terisi dibuang
    for side, lo, hi, used in irl:
        edge = lo if d > 0 else hi
        if side == -d and not used and (edge - price) * d > 0:
            targets.append((abs(edge - price), f"FVG {edge:g}"))
    if src == "ERL" and not any(t.startswith("FVG") for _, t in targets):
        targets += [(abs(ob[1] - price), f"OB {ob[1]:g}") for ob in blocks
                    if ob[0] == -d and not ob[4] and ob[2] < len(rows) and (ob[1] - price) * d > 0]
    goal = min(targets)[1] if targets else "liquidity baru"
    side = ("SWL", "SWH") if d > 0 else ("SWH", "SWL")
    origin = {"ERL": side[0], "IRL": "IRL", "OB": "OB", "iFVG": "imbalance", "MSS": "liquidity"}[src]
    dest = "IRL" if goal.startswith(("FVG", "OB")) else side[1]
    return d, f"{origin}>{dest} → {goal}"

def swept(rows, look, n=1):
    """Sweep swing high 3 candle, close kembali di bawahnya. Hasil: index sweep TERTINGGI (ekstrem manipulasi)."""
    hs, found = swings(rows, "h", n), []
    for i in range(max(2, len(rows) - look), len(rows)):
        if all(x["c"] <= rows[i]["h"] for x in rows[i + 1:]) and any(
                j + n < i and rows[i]["h"] > p > rows[i]["c"] and max(x["h"] for x in rows[j + 1:i]) <= p for j, p in hs):
            found.append(i)
    return max(found, key=lambda i: rows[i]["h"], default=None)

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

def analyze_direction(base, cfg, now_ms, long=None):
    """Direction Model: H4 > H1 > M15 > M5. base = candle M5. Logika SELL; BUY dicerminkan."""
    bt, st, ct, et = CHAINS.get(cfg["chain"], CHAINS["H4"])
    dtf = int(cfg.get("dtf") or 0) if str(cfg.get("dtf")).isdigit() else bt
    base = [c for c in base if c["t"] + et * 60000 <= now_ms]
    if len(base) < 500: return None, "data belum cukup"
    src = [c for c in long if c["t"] + 900000 <= now_ms] if long and dtf == 1440 else base
    d, why = direction_liquidity(group(src, dtf), live=True)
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
        lows = [p for n, p in swings(old, "l") if p <= entry - float(cfg["rr"]) * (peak + atr * 0.2 - entry) and min(x["l"] for x in old[n + 1:]) >= p]
        if not lows: return None, f"{side} · tidak ada liquidity dengan RR 1:{float(cfg['rr']):g}"
        target = max(lows)  # liquidity terdekat (LRLR)
        if risk <= 0: return None, f"{side} · harga sudah lewat SL"
        px = lambda v: round(abs(v), 5)
        return {"side": side, "entry": px(entry), "sl": px(stop), "tp1": px(target), "tf": et, "sweepAt": m15[i]["t"], "entryNo": no, "sweep": px(m15[i]["h"]), "cisd": px(cisd_level(leg)), "htf": ct,
                "reason": f"Entry {no}: DCT Direction", "key": rows[-1]["t"],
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

def first_touch(rows, level, since):
    """Waktu sentuhan PERTAMA sebuah level (dari bawah) setelah level itu terbentuk. Level sekali pakai."""
    price, born, strict = level
    hit = next((c for c in rows if c["t"] >= born and (c["h"] > price if strict else c["h"] >= price)), None)
    return hit["t"] if hit and hit["t"] >= since else None

def levels(rows, tf):
    """ERL (swing high 3 candle) dan IRL (FVG bearish) dari candle yang sudah close: (harga, lahir, strict)."""
    ms = tf * 60000
    erl = [(p, rows[i + 1]["t"] + ms, True) for i, p in swings(rows, "h", 1)]
    irl = [(rows[k]["h"], rows[k]["t"] + ms, False) for k in range(2, len(rows)) if rows[k - 2]["l"] > rows[k]["h"]]
    return erl, irl

def analyze_ila(base, cfg, now_ms, long=None):
    """DCT: HTF key level -> MTF ERL -> CISD LTF (Entry 1) -> MTF FVG -> CISD kedua (Entry 2).
    H4 chain = H4 > H1 > M5, D1 chain = D1 > H4 > M15. Logika SELL; BUY dicerminkan."""
    bt, mt, _, lt = CHAINS.get(cfg["chain"], CHAINS["H4"])
    base = [c for c in base if c["t"] + lt * 60000 <= now_ms]
    if len(base) < 500: return None, "data belum cukup"
    src = [c for c in long if c["t"] + 900000 <= now_ms] if long and bt == 1440 else base
    d, why = direction_liquidity(group(src, bt), live=True)
    forced = {"bullish": 1, "bearish": -1}.get(cfg["bias"])
    if forced: d, why = forced, "bias diatur manual"
    if not d: return None, "1/5 " + why
    side = "SELL" if d < 0 else "BUY"
    rows, high_tf = (base, src) if d < 0 else (flip(base), flip(src))
    wait = lambda n, text: (None, f"{side} {n}/5 menunggu {text}")
    last = datetime.fromtimestamp(rows[-1]["t"] / 1000, NY)
    day = last.replace(hour=18, minute=0, second=0, microsecond=0)
    if day > last: day -= timedelta(days=1)
    if bt == 1440: day -= timedelta(days=(day.weekday() - 6) % 7)
    start = day.timestamp() * 1000
    q1_end = start + (24 if bt == 1440 else 6) * 3600000   # harian: 18:00-00:00 NY, mingguan: sesi Senin
    today = [c for c in rows if c["t"] >= start]
    closed = lambda r, tf: [c for c in group(r, tf) if c["t"] + tf * 60000 <= now_ms]
    htf, mtf = closed(high_tf, bt), closed(rows, mt)
    herl, hirl = levels(htf, bt)
    def ob_levels(bars, tf):   # hanya OB yang tidak tertutup FVG valid
        done_at = lambda i: bars[i - 1]["t"] + tf * 60000
        fvg = [lv for lv in levels(bars, tf)[1] if not any(c["c"] > lv[0] for c in bars if c["t"] >= lv[1])]
        span = sum(c["h"] - c["l"] for c in bars[-50:]) / max(1, len(bars[-50:]))
        return [(lv, done_at(born), False) for lv, born, ext in order_blocks(bars)
                if born <= len(bars) and not any(c["c"] > ext for c in bars[born - 1:])
                and not any(lv - span <= f[0] <= ext + span and first_touch(rows, f, start) is None for f in fvg)]
    hirl = hirl + ob_levels(htf, bt)
    reached = min((t for lv in herl + hirl if (t := first_touch(rows, lv, start))), default=None)
    merl, mirl = levels(mtf, mt)
    touches = []
    for kind, lvs in (("ERL", merl), ("IRL", mirl)):
        for lv in lvs:
            t = first_touch(rows, lv, start)
            if t is None: continue
            after_htf = reached is not None and t >= reached
            q1 = t < q1_end and not after_htf
            if q1 or (kind == "ERL" and after_htf):
                touches.append((t, kind, lv[0], q1))
    if not touches: return wait(2, f"{NAME[bt]} key level lalu sweep ERL {NAME[mt]} (Q1 boleh langsung ERL/FVG {NAME[mt]})")

    def fresh_cisd(from_i):
        """CISD LTF sesudah puncak sejak from_i. Hasil: (leg, index CISD, puncak) atau None."""
        top = max(range(from_i, len(rows)), key=lambda i: rows[i]["h"])
        leg = rows[max(0, top - 12):]
        k = cisd(leg)
        return None if k is None else (leg, k, rows[top]["h"])

    t, kind, level, q1 = min(touches)
    i = next(n for n, c in enumerate(rows) if c["t"] >= t)
    one = fresh_cisd(i)
    if not one: return wait(3, f"CISD {NAME[lt]} setelah {kind} {NAME[mt]}")
    leg, k, peak = one
    if peak <= today[0]["o"]: return wait(3, "harga melewati open (OHLC/OLHC belum terbentuk)")
    done = leg[k]["t"] + lt * 60000

    def build(data, peak, no, level, touched, kind):
        leg, k, _ = data
        if k < len(leg) - 2: return None
        entry, rr = rows[-1]["c"], float(cfg["rr"])
        stop = peak + sum(c["h"] - c["l"] for c in rows[-20:]) / 20 * 0.2
        risk = stop - entry
        if risk <= 0: return None
        old = htf[-300:]
        goals = [p for n, p in swings(old, "l", 1) if min(x["l"] for x in rows if x["t"] >= old[n]["t"]) >= p]
        if kind == "ERL":  # dari ERL boleh ke IRL; dari IRL wajib ke ERL
            goals += [old[n]["l"] for n in range(2, len(old)) if old[n - 2]["h"] < old[n]["l"]
                      and min((x["l"] for x in rows if x["t"] >= old[n]["t"] + bt * 60000), default=old[n]["l"]) >= old[n]["l"]]
        goals = [p for p in goals if entry - p >= rr * risk]
        if not goals: return None
        px = lambda v: round(abs(v), 5)
        mode = "Q1 · " if q1 else ""
        bucket = next((c["t"] for c in reversed(group(rows, mt)) if c["t"] <= touched), touched)
        return {"side": side, "entry": px(entry), "sl": px(stop), "tp1": px(max(goals)), "tf": lt, "sweepAt": bucket,
                "entryNo": no, "sweep": px(level), "cisd": px(cisd_level(leg)), "htf": mt, "reason": f"Entry {no}: DCT Sequence",
                "key": rows[-1]["t"], "note": f"Entry {no} · DCT · {mode}{NAME[bt]} {why}\n✅ {kind} {NAME[mt]}\n✅ CISD {NAME[lt]}"}

    # Entry 2: retrace ke FVG MTF hasil expansion sesudah Entry 1, lalu CISD kedua
    for price, born, strict in reversed(mirl):
        if born <= done: continue
        top = next(mtf[n - 2]["l"] for n in range(2, len(mtf)) if mtf[n]["t"] + mt * 60000 == born)
        if any(c["c"] > top for c in mtf if c["t"] >= born): continue   # ditembus body: gugur
        touched = first_touch(rows, (price, born, strict), start)
        if touched is None: continue
        j = next(n for n, c in enumerate(rows) if c["t"] >= touched)
        two = fresh_cisd(j)
        if two and two[2] < peak and (sig := build(two, two[2], 2, price, touched, kind)):
            return sig, f"SIGNAL {side} Entry 2"
    for price, born, strict in reversed(ob_levels(mtf, mt)):   # Entry 2 cadangan dari OB
        touched = first_touch(rows, (price, born, strict), start) if born > done else None
        if touched is None: continue
        two = fresh_cisd(next(n for n, c in enumerate(rows) if c["t"] >= touched))
        if two and two[2] < peak and (sig := build(two, two[2], 2, price, touched, kind)):
            return {**sig, "note": sig["note"] + "\n✅ Pondasi OB (FVG tidak valid)"}, f"SIGNAL {side} Entry 2 OB"
    sig = build(one, peak, 1, level, t, kind)
    if sig: return sig, f"SIGNAL {side} Entry 1"
    if k < len(leg) - 2: return wait(4, f"retrace ke FVG {NAME[mt]} + CISD {NAME[lt]} kedua (Entry 1 sudah lewat)")
    return None, f"{side} · tidak ada target {NAME[bt]} dengan RR 1:{float(cfg['rr']):g}"

def analyze_cycle(base, cfg, now_ms, tf=5):
    """Gaya ILA signal: sweep ERL (H1 / M15) -> CISD LTF (M5 / M1) searah narrative, TP = RR tetap."""
    mt, bt = (15, 60) if tf == 1 else (60, 240)
    name = f"{NAME.get(mt, 'M15')}→M{tf}"
    base = [c for c in base if c["t"] + tf * 60000 <= now_ms]
    if len(base) < 500: return None, f"{name}: data belum cukup"
    narrative = {"bullish": 1, "bearish": -1}.get(cfg["bias"]) or direction_liquidity(group(base, bt), live=True)[0]
    status = f"{name}: menunggu sweep {NAME.get(mt, 'M15')}"
    for d in ([narrative] if narrative else [-1, 1]):
        side, rows = ("SELL", base) if d < 0 else ("BUY", flip(base))
        mtf, live = [c for c in group(rows, mt) if c["t"] + mt * 60000 <= now_ms], group(rows, mt)
        since = live[-2]["t"]
        hits = [(t, lv[0]) for lv in levels(mtf, mt)[0] if (t := first_touch(rows, lv, since))]
        if not hits: continue
        t, level = max(hits, key=lambda h: h[1])
        i = next(n for n, c in enumerate(rows) if c["t"] >= t)
        top = max(range(i, len(rows)), key=lambda n: rows[n]["h"])
        leg = rows[max(0, top - 12):]
        k, entry = cisd(leg), rows[-1]["c"]
        status = f"{name}: {side} menunggu CISD M{tf}"
        if k is None or k < len(leg) - 2 or entry >= level: continue
        stop = max(c["h"] for c in leg[max(0, k - 3):]) + sum(c["h"] - c["l"] for c in rows[-20:]) / 20 * 0.2
        risk, rr = stop - entry, float(cfg["rr"])
        if risk <= 0: continue
        px = lambda v: round(abs(v), 5)
        return {"side": side, "entry": px(entry), "sl": px(stop), "tp1": px(entry - rr * risk), "tf": tf, "htf": mt,
                "sweepAt": next(c["t"] for c in reversed(live) if c["t"] <= t), "entryNo": 4 if tf == 1 else 3,
                "sweep": px(level), "cisd": px(cisd_level(leg)), "key": rows[-1]["t"] + tf,
                "reason": f"Sweep {NAME.get(mt, 'M15')} + CISD M{tf}",
                "note": f"{'Scalping' if tf == 1 else 'Cycle'} {name}\n✅ Sweep liquidity {NAME.get(mt, 'M15')}\n✅ CISD M{tf}\n{'✅' if narrative else '▫️'} Narrative {NAME[bt]}"}, f"SIGNAL {side} {name}"
    return None, status

def analyze_silver(base, cfg, now_ms, tf=5):
    """DCT Silver Bullet (03, 10, 14 New York): sweep M15 -> FVG LTF -> retrace, searah narrative H1."""
    name = f"Silver Bullet M{tf}"
    base = [c for c in base if c["t"] + tf * 60000 <= now_ms]
    if len(base) < 500: return None, f"{name}: data belum cukup"
    at = datetime.fromtimestamp(base[-1]["t"] / 1000, NY)
    if at.hour not in (3, 10, 14): return None, f"{name}: di luar jam 03/10/14 New York"
    d = {"bullish": 1, "bearish": -1}.get(cfg["bias"]) or direction_liquidity(group(base, 60), live=True)[0]
    if not d: return None, f"{name}: narrative H1 belum jelas"
    side, rows = ("SELL", base) if d < 0 else ("BUY", flip(base))
    start = at.replace(minute=0, second=0, microsecond=0).timestamp() * 1000
    mtf = [c for c in group(rows, 15) if c["t"] + 900000 <= now_ms]
    hits = [lv[0] for lv in levels(mtf, 15)[0] if first_touch(rows, lv, start - 3600000)]
    if not hits: return None, f"{name}: {side} menunggu sweep M15"
    recent = [i for i, c in enumerate(rows) if c["t"] >= start - 3600000]
    top = max(recent, key=lambda i: rows[i]["h"])
    for k in range(len(rows) - 2, top + 1, -1):
        low, high = rows[k]["h"], rows[k - 2]["l"]
        # FVG sesudah puncak, ini sentuhan pertama, belum ditembus
        if high > low and rows[-1]["h"] >= low and rows[-1]["c"] < high and all(c["h"] < low for c in rows[k + 1:-1]):
            entry, rr = rows[-1]["c"], float(cfg["rr"])
            stop = rows[top]["h"] + sum(c["h"] - c["l"] for c in rows[-20:]) / 20 * 0.2
            risk = stop - entry
            if risk <= 0: break
            px = lambda v: round(abs(v), 5)
            return {"side": side, "entry": px(entry), "sl": px(stop), "tp1": px(entry - rr * risk), "tf": tf, "htf": 15,
                    "sweepAt": next(c["t"] for c in reversed(group(rows, 15)) if c["t"] <= rows[top]["t"]),
                    "entryNo": 8 if tf == 1 else 7, "sweep": px(max(hits)), "cisd": px(low), "key": rows[-1]["t"] + tf + 1,
                    "reason": f"Silver Bullet: Sweep M15 + FVG M{tf}",
                    "note": f"{name}\n✅ Sweep liquidity M15\n✅ Retrace FVG M{tf}\n✅ Narrative H1"}, f"SIGNAL {side} {name}"
    return None, f"{name}: {side} menunggu retrace FVG M{tf}"

def analyze_c2c3(base, cfg, now_ms):
    """Imaginary Liquidity 2.1: wick sweep = reversal (C3), body tembus = continuation. Entry ala OHLC/OLHC + CISD M5."""
    base = [c for c in base if c["t"] + 300000 <= now_ms]
    if len(base) < 500: return None, "C2/C3: data belum cukup"
    notes = []
    for tf in (240, 60):
        name = NAME[tf]
        bars = group(base, tf)
        if base[-1]["t"] + 300000 >= bars[-1]["t"] + tf * 60000: bars.append(None)  # candle baru belum mulai
        if bars[-1] is None or len(bars) < 3: notes.append(f"{name}: menunggu candle baru"); continue
        c1, c2, now = bars[-3], bars[-2], bars[-1]
        up, down = c2["h"] > c1["h"], c2["l"] < c1["l"]
        if up == down: notes.append(f"{name}: C2 tidak jelas"); continue
        body = c2["c"] > c1["h"] if up else c2["c"] < c1["l"]
        d = (1 if up else -1) * (1 if body else -1)
        forced = {"bullish": 1, "bearish": -1}.get(cfg["bias"])
        htf = direction_liquidity(group(base, 1440 if tf == 240 else 240), live=True)[0]
        if (forced and forced != d) or (not forced and htf and htf != d):
            notes.append(f"{name}: C2 lawan narrative"); continue
        side, rows = ("SELL", base) if d < 0 else ("BUY", flip(base))
        inside = [c for c in rows if c["t"] >= now["t"]]
        notes.append(f"{name}: {side} menunggu manipulasi + CISD M5")
        if not inside: continue
        peak, opening, entry = max(c["h"] for c in inside), inside[0]["o"], rows[-1]["c"]
        if peak <= opening or entry >= peak: continue  # harus manipulasi dulu melewati open
        top = max(range(len(rows) - len(inside), len(rows)), key=lambda i: rows[i]["h"])
        leg = rows[max(0, top - 12):]
        k = cisd(leg)
        if k is None or k < len(leg) - 2: continue
        stop = peak + sum(c["h"] - c["l"] for c in rows[-20:]) / 20 * 0.2
        risk, rr = stop - entry, float(cfg["rr"])
        if risk <= 0: continue
        px = lambda v: round(abs(v), 5)
        kind = "continuation (body)" if body else "reversal (wick sweep)"
        level = (c1["h"] if up else c1["l"])
        return {"side": side, "entry": px(entry), "sl": px(stop), "tp1": px(entry - rr * risk), "tf": 5, "htf": tf,
                "sweepAt": c2["t"], "entryNo": 5 if tf == 240 else 6, "sweep": px(level), "cisd": px(cisd_level(leg)),
                "key": rows[-1]["t"] + tf, "reason": f"C3 {name} {kind} + CISD M5",
                "note": f"C2/C3 {name} · {kind}\n✅ Manipulasi melewati open\n✅ CISD M5\n{'✅' if htf == d else '▫️'} Narrative HTF"}, f"SIGNAL {side} C3 {name}"
    return None, "C2/C3 " + ", ".join(notes)

FRAMES = ((1440, "D1", 3), (240, "H4", 3), (60, "H1", 2), (15, "M15", 1), (5, "M5", 0))  # (menit, nama, bobot)

def read_frame(bars, tf, now_ms):
    """Satu timeframe: arah liquidity (ERL/IRL), candle C2/C3, fase IPDA, posisi terhadap open."""
    done = [c for c in bars if c["t"] + tf * 60000 <= now_ms]
    if len(done) < 10: return None
    d, why = direction_liquidity(bars, live=bars[-1] is not done[-1])
    c1, c2 = done[-2], done[-1]
    up, down = c2["h"] > c1["h"], c2["l"] < c1["l"]
    candle = "-"
    if up != down:
        body = c2["c"] > c1["h"] if up else c2["c"] < c1["l"]
        candle = ("lanjut " if body else "reversal ") + ("naik" if up == body else "turun")
    atr = sum(c["h"] - c["l"] for c in done[-50:]) / len(done[-50:])
    box = done[-8:]
    phase = ("expansion" if abs(c2["c"] - c2["o"]) > 1.3 * atr
             else "konsolidasi" if max(c["h"] for c in box) - min(c["l"] for c in box) <= 3 * atr
             else "retracement" if (c2["c"] - c2["o"]) * d < 0 else "delivery")
    return {"d": d, "why": why, "candle": candle, "phase": phase, "open": 1 if bars[-1]["c"] > bars[-1]["o"] else -1}

def market_map(base, now_ms, long=None):
    """Bedah top-down. Hasil: (peta per timeframe, skor berbobot -9..+9)."""
    base = [c for c in base if c["t"] <= now_ms]
    frames, score = {}, 0
    for tf, name, weight in FRAMES:
        f = read_frame(group(long if long and tf >= 240 else base, tf), tf, now_ms)
        if f: frames[name] = f; score += f["d"] * weight
    return frames, score

def data_ok(base, sig=None):
    """Tolak candle beku (market tutup / feed satu harga) dan SL yang lebih kecil dari noise."""
    last = base[-40:]
    ranges = [c["h"] - c["l"] for c in last]
    atr = sum(ranges) / len(ranges)
    if sum(r <= atr * 0.05 for r in ranges) > len(last) * 0.25 or atr <= 0: return False
    return not sig or abs(sig["entry"] - sig["sl"]) >= atr * 1.2

def time_profile(base, symbol=""):
    """Profiling H4: 01/05/09 (forex) atau 02/06/10 (index). Reversal di satu jendela -> jendela berikutnya expansion."""
    first = 2 if symbol in ("NAS100", "US30", "SPX500", "GER40") else 1
    size = 4 * 3600000
    key = lambda t: int((datetime.fromtimestamp(t / 1000, NY).replace(tzinfo=timezone.utc).timestamp() * 1000 - first * 3600000) // size)
    bars = []
    for c in base[-1200:]:
        k = key(c["t"])
        if bars and bars[-1]["k"] == k:
            bars[-1].update(h=max(bars[-1]["h"], c["h"]), l=min(bars[-1]["l"], c["l"]), c=c["c"])
        else: bars.append({**c, "k": k})
    if len(bars) < 3: return 0, "profil waktu belum cukup"
    c1, c2, now = bars[-3], bars[-2], bars[-1]
    hour = lambda b: f"{(b['k'] * 4 + first) % 24:02d}:00"
    up, down = c2["h"] > c1["h"], c2["l"] < c1["l"]
    if up != down and (c2["c"] < c1["h"] if up else c2["c"] > c1["l"]):
        d = -1 if up else 1
        return d, f"{hour(c2)} reversal → {hour(now)} ekspektasi {'reversal' if hour(c2) in ('09:00', '10:00') else 'expansion'} {'naik' if d > 0 else 'turun'}"
    return 0, f"{hour(c2)} bukan reversal · {hour(now)} tunggu swing H1"

def brain(result, base, cfg, now_ms, long=None):
    """Tempelkan peta multi timeframe ke hasil model; mode "searah" menolak signal yang melawan narrative."""
    sig, status = result
    if len(base) < 500:
        return (None, "data belum cukup untuk narrative") if sig and cfg.get("filter") == "searah" else (sig, status)
    frames, score = market_map(base, now_ms, long)
    mark = {1: "▲", -1: "▼", 0: "•"}
    line = "MTF " + " ".join(f"{n}{mark[f['d']]}" for n, f in frames.items()) + f" · skor {score:+d}"
    if not sig:
        return None, f"{status}\n{line}" if data_ok(base) else "data harga tidak bergerak (market tutup / feed beku)"
    if not data_ok(base, sig): return None, "ditolak: harga hampir tidak bergerak atau SL di bawah noise"
    d = 1 if sig["side"] == "BUY" else -1
    if cfg.get("filter") == "searah" and score * d <= 0:
        return None, f"{sig['side']} ditolak: melawan narrative\n{line}"
    block, gate = dol_gate(sig, frames, base, now_ms, cfg.get("symbol", ""))
    if cfg.get("filter") == "searah" and block:
        return None, f"{sig['side']} ditolak: {block}\n{line}"
    detail = "\n".join(f"{n}: {f['why']} · C {f['candle']} · {f['phase']}" for n, f in frames.items() if n in ("D1", "H4", "H1"))
    pd, profile = time_profile(base, cfg.get("symbol", ""))
    return {**sig, "mtfScore": score, "note": f"{line}\n{detail}\n{'✅' if pd == d else '▫️'} {profile}\n{gate}\n{sig['note']}"}, status

def dol_gate(sig, frames, base, now_ms, cfg_symbol=""):
    """Narrative DCT: H1 (pengarah candle H4) + H4 (pengarah candle D1), C2/C3, waktu, dan ruang ke draw on liquidity."""
    d = 1 if sig["side"] == "BUY" else -1
    get = lambda n, k, v: frames[n][k] if n in frames else v
    d1, h4, h1, m15 = (get(n, "d", 0) for n in ("D1", "H4", "H1", "M15"))
    risk = abs(abs(sig["entry"]) - abs(sig["sl"]))
    bars = group([c for c in base if c["t"] <= now_ms], 240)
    rows = bars if d > 0 else flip(bars)
    entry = d * abs(sig["entry"])
    free = [p for i, p in swings(rows, "h", 1) if max(c["h"] for c in rows[i + 1:]) <= p and p > entry]
    room = (min(free) - entry) / risk if free and risk else None
    ny = datetime.fromtimestamp(now_ms / 1000, NY)
    midnight = ny.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
    opened = next((c["o"] for c in base if c["t"] >= midnight), None)
    want = "naik" if d > 0 else "turun"
    # previous day / week high-low (materi Arkein): liquidity yang sudah selesai terbentuk
    today = (ny + timedelta(hours=7)).date()
    days = {}
    for c in base:
        if c["t"] <= now_ms:
            key = (datetime.fromtimestamp(c["t"] / 1000, NY) + timedelta(hours=7)).date()
            days[key] = max(days.get(key, -1e18), c["h"] if d > 0 else -c["l"])
    week = today.isocalendar()[:2]
    for past in ([v for k, v in sorted(days.items()) if k < today][-1:],
                 [v for k, v in days.items() if k.isocalendar()[:2] < week and (today - k).days < 14]):
        if past and max(past) > entry: free.append(max(past))
    room = (min(free) - entry) / risk if free and risk else None
    price = base[-1]["c"] if base[-1]["t"] <= now_ms else [c for c in base if c["t"] <= now_ms][-1]["c"]
    drift = (price - abs(sig["entry"])) * d / risk if risk else 0
    in_time = cfg_symbol.endswith("USDT") or ny.hour in (1, 2, 3, 4, 7, 8, 9, 10, 13, 14)
    checks = [("H1 searah", h1 == d), ("H4 searah", h4 == d), ("M15 searah", m15 == d),
              (f"Candle H4/H1 C2 reversal atau C3 lanjut {want}", any(get(n, "candle", "").endswith(want) for n in ("H4", "H1"))),
              ("Sisi benar dari true open 00:00 NY (OLHC/OHLC)", opened is not None and (abs(sig["entry"]) - opened) * d < 0),
              ("Ruang ke liquidity H4/PDH/PWH minimal 1R", room is None or room >= 1),
              ("Waktu London/NY", in_time), ("Harga belum lari dari entry", -0.8 < drift <= 0.3)]
    day_key = lambda t: (datetime.fromtimestamp(t / 1000, NY) + timedelta(hours=7)).date()   # hari dagang mulai 17:00 NY
    today = day_key(now_ms)
    for label, key in (("PDH/PDL", lambda t: day_key(t)), ("PWH/PWL", lambda t: day_key(t).isocalendar()[:2])):
        cur = today if label == "PDH/PDL" else today.isocalendar()[:2]
        past = [c for c in base if c["t"] <= now_ms and key(c["t"]) < cur]
        if not past: continue
        last = max(key(c["t"]) for c in past)
        prev = [c for c in past if key(c["t"]) == last]
        level = max(c["h"] for c in prev) if d > 0 else min(c["l"] for c in prev)
        side = label.split("/")[0 if d > 0 else 1]
        checks.append((f"Draw on liquidity {side} {level:g} belum diambil", (level - abs(sig["entry"])) * d > 0
                       and not any((c["h"] >= level if d > 0 else c["l"] <= level) for c in base if c["t"] <= now_ms and key(c["t"]) == cur)))
    confirmed, side_ok = checks[3][1], checks[4][1]
    block = next((why for bad, why in (
        (not -0.8 < drift <= 0.3, "signal basi: harga sudah jauh dari entry"), (not in_time, "di luar waktu London/NY"),
        (h1 != d, "H1 tidak searah"), (d in (-h4, -d1), "H4/D1 melawan arah"), (m15 != d, "M15 belum searah"),
        (not confirmed, "belum ada candle C2/C3 konfirmasi"), (not side_ok, "entry di sisi salah dari true open"),
        (room is not None and room < 1, "liquidity target terlalu dekat (<1R)")) if bad), None)
    text = f"Narrative {sum(ok for _, ok in checks)}/{len(checks)}" + (f" · DOL {room:.1f}R" if room is not None else "")
    return block, text + "\n" + "\n".join(f"{'✅' if ok else '▫️'} {n}" for n, ok in checks)

def narrative(base, cfg, now_ms):
    """Narrative live: draw on liquidity HTF -> profil harian (OHLC/OLHC) -> tahap tiap framework."""
    base = [c for c in base if c["t"] <= now_ms]
    if len(base) < 500: return {"error": "data belum cukup"}
    frames, score = market_map(base, now_ms)
    price = base[-1]["c"]
    last = datetime.fromtimestamp(base[-1]["t"] / 1000, NY)
    day = last.replace(hour=18, minute=0, second=0, microsecond=0)
    if day > last: day -= timedelta(days=1)
    today = [c for c in base if c["t"] >= day.timestamp() * 1000]
    opening = today[0]["o"]
    t_high = max(today, key=lambda c: c["h"])["t"]
    t_low = min(today, key=lambda c: c["l"])["t"]
    profile = ("OHLC (bearish): high dulu, sekarang di bawah open" if t_high < t_low and price < opening
               else "OLHC (bullish): low dulu, sekarang di atas open" if t_low < t_high and price > opening
               else "belum terbentuk: tunggu manipulasi")
    near = {}
    bars = group(base, 60)
    for key, rows, sign in (("atas", bars, 1), ("bawah", flip(bars), -1)):
        free = [p for i, p in swings(rows, "h", 1) if max(c["h"] for c in rows[i + 1:]) <= p and p > sign * price]
        near[key] = round(abs(min(free)), 5) if free else None
    one = {**cfg, "filter": "info", "chain": cfg.get("chain") if cfg.get("chain") in CHAINS else "H4"}
    stages = [analyze_direction(base, one, now_ms)[1], analyze_ila(base, one, now_ms)[1],
              analyze_cycle(base, one, now_ms)[1], analyze_silver(base, one, now_ms)[1], analyze_c2c3(base, one, now_ms)[1]]
    # Alur narrative modul: alignment -> draw on liquidity -> profil -> protected swing -> target
    en = cfg.get("lang") == "EN"
    say = lambda i, e: e if en else i
    # aksi hanya jika H4 (candle harian) dan H1 (candle H4) searah dan didukung skor keseluruhan
    h4, h1 = (frames[n]["d"] if n in frames else 0 for n in ("H4", "H1"))
    d = h4 if h4 == h1 and h4 * score > 0 else 0
    why = lambda n: frames[n]["why"] if n in frames else "-"
    shape = lambda n: "-" if n not in frames or not frames[n]["d"] else "OLHC" if frames[n]["d"] > 0 else "OHLC"
    story = [say(f"Candle D1 diarahkan H4: {why('H4')} → harapkan {shape('H4')}", f"D1 candle follows H4: {why('H4')} → expect {shape('H4')}"),
             say(f"Candle H4 diarahkan H1: {why('H1')} → harapkan {shape('H1')}", f"H4 candle follows H1: {why('H1')} → expect {shape('H1')}"),
             time_profile(base, cfg.get("symbol", ""))[1]]
    if not d:
        story.append(say("Timeframe belum sejalan: tunggu, jangan dipaksa", "Timeframes not aligned: wait"))
    else:
        guard = min(c["l"] for c in today) if d > 0 else max(c["h"] for c in today)
        goal = near["atas" if d > 0 else "bawah"]
        swept_side = (price > opening and min(c["l"] for c in today) < opening) if d > 0 else (price < opening and max(c["h"] for c in today) > opening)
        story.append(say(f"{'Manipulasi sudah melewati open, cari CISD' if swept_side else 'Tunggu manipulasi ' + ('di bawah' if d > 0 else 'di atas') + ' open'} untuk {'BUY' if d > 0 else 'SELL'}",
                         f"{'Manipulation past the open is done, look for CISD' if swept_side else 'Wait for manipulation ' + ('below' if d > 0 else 'above') + ' the open'} to {'BUY' if d > 0 else 'SELL'}"))
        story.append(say(f"Batal jika tembus {guard:g} (ekstrem hari ini)", f"Invalid beyond {guard:g} (today's extreme)"))
        if goal: story.append(say(f"Draw on liquidity terdekat: {goal:g}", f"Nearest draw on liquidity: {goal:g}"))
    return {"story": story, "price": price, "at": base[-1]["t"], "score": score, "open": opening, "profile": profile,
            "quarter": (last.hour - 18) % 24 // 6 + 1, "liquidity": near,
            "bias": "BULLISH" if score >= 3 else "BEARISH" if score <= -3 else "NETRAL",
            "frames": [{"tf": n, **f} for n, f in frames.items()], "stages": stages}

def unused(sig, cfg):
    return sig and (sig["sweepAt"], sig["entryNo"]) not in cfg.get("_seen", ())

LABEL = {"direction": "DCT Direction", "ila": "DCT Sequence", "sb": "DCT Silver Bullet", "cycle": "DCT Cycle", "c2c3": "DCT C2/C3"}

def analyze(base, cfg, now_ms, long=None):
    """Jalankan model berurutan. Signal lama atau yang ditolak narrative tidak menutupi model berikutnya."""
    mode = cfg.get("mode") or "both"
    run = {"direction": lambda: analyze_direction(base, cfg, now_ms, long), "ila": lambda: analyze_ila(base, cfg, now_ms, long),
           "sb": lambda: analyze_silver(base, cfg, now_ms), "cycle": lambda: analyze_cycle(base, cfg, now_ms),
           "c2c3": lambda: analyze_c2c3(base, cfg, now_ms)}
    notes, found = [], []
    for name in ([mode] if mode in run else list(run)):
        sig, status = run[name]()
        if sig and not unused(sig, cfg): sig, status = None, "signal sudah terkirim, menunggu setup baru"
        if sig:
            sig, status = brain((sig, status), base, cfg, now_ms, long)
            if sig: found.append((LABEL[name], sig, status)); continue
            status = status.split("\n")[0]
        notes.append(f"{LABEL[name]}: {status}")
    if not found: return brain((None, " | ".join(notes)), base, cfg, now_ms, long)
    # gabungan: dua arah berlawanan -> ikut skor multi timeframe, seimbang -> tunggu
    if len({s["side"] for _, s, _ in found}) > 1:
        score = found[0][1]["mtfScore"]
        if not score: return None, "framework saling berlawanan dan MTF seimbang: tunggu"
        found = [f for f in found if (f[1]["side"] == "BUY") == (score > 0)]
    _, sig, status = found[0]
    names = " + ".join(n for n, _, _ in found)
    return {**sig, "confluence": len(found), "note": f"Konfluensi {len(found)}: {names}\n{sig['note']}"}, status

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
    """Konfluensi DCT. Hanya memberi grade, tidak memblokir signal."""
    sell = sig["side"] == "SELL"
    norm = lambda r: [c for c in (r if sell else flip(r)) if c["t"] + sig["tf"] * 60000 <= now_ms]
    a, t = norm(rows), sig["sweepAt"]
    smt = psp = seq = None
    if other:
        b = norm(other)
        frame = sig.get("htf") or 60
        mine, peer = group(a, frame), {c["t"]: c for c in group(b, frame)}
        i = next((n for n, c in enumerate(mine) if c["t"] >= t), None)
        if i and mine[i]["t"] in peer and mine[i - 1]["t"] in peer:
            x0, x1, y0, y1 = mine[i - 1], mine[i], peer[mine[i - 1]["t"]], peer[mine[i]["t"]]
            psp = (x1["c"] >= x1["o"]) != (y1["c"] >= y1["o"])
            seq = (x1["h"] > x0["h"]) != (y1["h"] > y0["h"])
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
              ("MMXM original consolidation", origin is not None),
              ("Premium/discount", bool(a) and (sig["entry"] if sell else -sig["entry"]) > (max(c["h"] for c in a[-300:]) + min(c["l"] for c in a[-300:])) / 2)]
    hourly = group(a, 60)
    lows = [p for i, p in swings(hourly, "l", 1) if min(c["l"] for c in hourly[i + 1:]) >= p]
    entry = sig["entry"] if sell else -sig["entry"]
    # failure swing low: low utama belum tersentuh, disusul higher low -> jadi magnet target
    failure = next((lo for n, lo in enumerate(lows) if lo < entry and any(h > lo for h in lows[n + 1:])), None)
    checks += [("CIC 2 stage (SMT/PSP/Sequence)", sum(v is True for v in (smt, psp, seq)) >= 2),
               ("PSP beda warna C2", psp is True), ("Sequence antar candle", seq is True),
               ("Target failure swing", failure is not None)]
    score = sum(ok for _, ok in checks)
    grade = "A" if score >= 6 else "B" if score >= 4 else "C"
    note = f"Grade {grade} ({score}/{len(checks)})\n" + "\n".join(f"{'✅' if ok else '▫️'} {name}" for name, ok in checks)
    if smt is None: note += " · SSMT tidak bisa dicek"
    if failure is not None: note += f" · Failure swing {abs(failure):g}"
    note += f" · Protected swing {sig['sl']:g}"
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
