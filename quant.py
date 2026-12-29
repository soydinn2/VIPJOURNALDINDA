"""
DCT Quantitative Analytics Engine
Institutional-grade performance & risk calculation suite connected to main.py:
- Expectancy, Profit Factor, Win Rate, Recovery Factor
- Sharpe, Sortino & Calmar Ratios
- Peak-to-Trough Drawdown (Absolute, %, and R-Multiple)
- Daily Consistency Score & Win/Loss Streak Analysis
- Daily OHLC Candlestick Equity Builder
- Monthly & Instrument Attribution
"""

import math
from collections import defaultdict
from typing import Any, Dict, List


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        n = float(val)
        return n if math.isfinite(n) else default
    except (TypeError, ValueError):
        return default


def analyze_portfolio(
    trades: List[Dict[str, Any]],
    start_capital: float = 0.0,
    risk_pct: float = 1.0,
) -> Dict[str, Any]:
    ordered = sorted(
        trades or [],
        key=lambda t: f"{t.get('date', '')} {t.get('time', '00:00')}",
    )

    total = len(ordered)
    if total == 0:
        return {
            "total": 0,
            "wins": 0,
            "losses": 0,
            "breakeven": 0,
            "win_rate": 0.0,
            "profit_factor": 0.0,
            "expectancy_r": 0.0,
            "net_r": 0.0,
            "net_pnl": 0.0,
            "ending_balance": round(start_capital, 2),
            "return_pct": 0.0,
            "max_drawdown_r": 0.0,
            "max_drawdown_abs": 0.0,
            "max_drawdown_pct": 0.0,
            "recovery_factor": 0.0,
            "consistency_score": 0.0,
            "sharpe_ratio": 0.0,
            "sortino_ratio": 0.0,
            "calmar_ratio": 0.0,
            "max_win_streak": 0,
            "max_loss_streak": 0,
            "risk_of_ruin_pct": 0.0,
            "daily_candles": [],
            "monthly_attribution": [],
            "pair_attribution": [],
        }

    wins = [t for t in ordered if str(t.get("outcome", "")).upper() == "WIN"]
    losses = [t for t in ordered if str(t.get("outcome", "")).upper() == "LOSS"]
    bes = [t for t in ordered if str(t.get("outcome", "")).upper() == "BE"]

    r_series = [_safe_float(t.get("rrVal"), 0.0) for t in ordered]
    pnl_series = [
        _safe_float(t.get("pnl"), 0.0) - _safe_float(t.get("fee"), 0.0)
        for t in ordered
    ]

    net_r = sum(r_series)
    net_pnl = sum(pnl_series)
    gross_win_r = sum(x for x in r_series if x > 0)
    gross_loss_r = abs(sum(x for x in r_series if x < 0))
    gross_win_pnl = sum(x for x in pnl_series if x > 0)
    gross_loss_pnl = abs(sum(x for x in pnl_series if x < 0))

    decided = len(wins) + len(losses)
    win_rate = (len(wins) / decided * 100.0) if decided > 0 else 0.0
    if gross_loss_pnl > 0:
        profit_factor = gross_win_pnl / gross_loss_pnl
    elif gross_loss_r > 0:
        profit_factor = gross_win_r / gross_loss_r
    else:
        profit_factor = round(gross_win_r, 2) if gross_win_r > 0 else 0.0

    expectancy_r = net_r / total
    # Tanpa nominal PnL atau tanpa modal awal, persentase hanya bermakna dalam R
    use_r_mode = not any(pnl_series) or start_capital <= 0

    # Win / Loss Streak Tracker
    cur_w = cur_l = max_w = max_l = 0
    for t in ordered:
        o = str(t.get("outcome", "")).upper()
        if o == "WIN":
            cur_w += 1
            cur_l = 0
            max_w = max(max_w, cur_w)
        elif o == "LOSS":
            cur_l += 1
            cur_w = 0
            max_l = max(max_l, cur_l)
        else:
            cur_w = cur_l = 0

    # Daily OHLC Candles & Drawdown Analytics
    daily_map: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"pnl": 0.0, "r": 0.0, "count": 0, "wins": 0, "losses": 0, "moves": []}
    )
    monthly_map: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"pnl": 0.0, "r": 0.0, "count": 0, "wins": 0, "losses": 0}
    )
    pair_map: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"pnl": 0.0, "r": 0.0, "count": 0, "wins": 0, "losses": 0}
    )

    for t, pnl_val, r_val in zip(ordered, pnl_series, r_series):
        d = str(t.get("date") or "2026-01-01")
        mo = d[:7]
        pr = str(t.get("pair") or "UNKNOWN").upper()
        is_w = str(t.get("outcome", "")).upper() == "WIN"
        is_l = str(t.get("outcome", "")).upper() == "LOSS"

        daily_map[d]["pnl"] += pnl_val
        daily_map[d]["r"] += r_val
        daily_map[d]["count"] += 1
        if is_w:
            daily_map[d]["wins"] += 1
        if is_l:
            daily_map[d]["losses"] += 1

        daily_map[d]["moves"].append((pnl_val, r_val))

        monthly_map[mo]["pnl"] += pnl_val
        monthly_map[mo]["r"] += r_val
        monthly_map[mo]["count"] += 1
        if is_w:
            monthly_map[mo]["wins"] += 1
        if is_l:
            monthly_map[mo]["losses"] += 1

        pair_map[pr]["pnl"] += pnl_val
        pair_map[pr]["r"] += r_val
        pair_map[pr]["count"] += 1
        if is_w:
            pair_map[pr]["wins"] += 1
        if is_l:
            pair_map[pr]["losses"] += 1

    curve_in_r = not any(pnl_series)
    eq = 0.0 if curve_in_r else start_capital
    peak = eq
    eq_r = peak_r = 0.0
    max_dd_abs = max_dd_pct = max_dd_r = 0.0
    candles: List[Dict[str, Any]] = []
    daily_returns: List[float] = []

    for d in sorted(daily_map.keys()):
        day = daily_map[d]
        delta = day["r"] if curve_in_r else day["pnl"]
        op = eq
        cl = op + delta
        # high/low asli dari urutan trade dalam hari itu
        path = [op]
        for pnl_val, r_val in day["moves"]:
            path.append(path[-1] + (r_val if curve_in_r else pnl_val))
        hi, lo = max(path), min(path)
        eq = cl
        for value in path[1:]:
            peak = max(peak, value)
            max_dd_abs = max(max_dd_abs, peak - value)
            if peak > 0 and not curve_in_r:
                max_dd_pct = max(max_dd_pct, (peak - value) / peak * 100.0)

        for _, r_val in day["moves"]:
            eq_r += r_val
            peak_r = max(peak_r, eq_r)
            max_dd_r = max(max_dd_r, peak_r - eq_r)

        daily_returns.append(day["r"] if use_r_mode else ((day["pnl"] / op * 100.0) if op > 0 else 0.0))
        candles.append(
            {
                "date": d,
                "open": round(op, 4),
                "high": round(hi, 4),
                "low": round(lo, 4),
                "close": round(cl, 4),
                "pnl": round(day["pnl"], 2),
                "r": round(day["r"], 2),
                "count": day["count"],
                "wins": day["wins"],
                "losses": day["losses"],
            }
        )

    # Risk-Adjusted Ratios (Daily Series)
    n_days = len(daily_returns)
    mean_ret = sum(daily_returns) / n_days if n_days else 0.0
    variance = (
        sum((x - mean_ret) ** 2 for x in daily_returns) / max(1, n_days - 1)
        if n_days > 1
        else 0.0
    )
    std_ret = math.sqrt(variance)
    downside = [min(0.0, x) for x in daily_returns]
    down_std = math.sqrt(sum(x * x for x in downside) / max(1, len(downside)))
    sharpe = (mean_ret / std_ret) * math.sqrt(252) if std_ret > 1e-9 else 0.0
    sortino = (mean_ret / down_std) * math.sqrt(252) if down_std > 1e-9 else 0.0
    ret_pct = (net_pnl / start_capital * 100.0) if start_capital > 0 else 0.0
    if use_r_mode:
        # perkiraan risiko tetap: 1R = risk_pct % dari modal
        ret_pct = net_r * risk_pct
        max_dd_pct = min(100.0, max_dd_r * risk_pct)
    calmar = (ret_pct / max_dd_pct) if max_dd_pct > 1e-6 else 0.0
    recovery = (
        (net_r / max_dd_r)
        if curve_in_r and max_dd_r > 1e-6
        else (net_pnl / max_dd_abs if max_dd_abs > 1e-6 else 0.0)
    )

    pos_days = [
        (day["r"] if curve_in_r else day["pnl"])
        for day in daily_map.values()
        if (day["r"] if curve_in_r else day["pnl"]) > 0
    ]
    total_pos = sum(pos_days)
    best_day = max(pos_days) if pos_days else 0.0
    consistency = (
        max(0.0, min(100.0, (1.0 - best_day / total_pos) * 100.0))
        if total_pos > 0
        else (100.0 if pos_days else 0.0)
    )

    # Approximate Risk of Ruin (simplified edge formula)
    edge = max(-0.99, min(0.99, expectancy_r / 2.0))
    capital_units = max(1.0, 100.0 / max(risk_pct, 0.1))
    ror = 0.0 if edge >= 0.5 else (((1 - edge) / (1 + edge)) ** min(capital_units, 50)) * 100.0

    return {
        "total": total,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": len(bes),
        "win_rate": round(win_rate, 2),
        "profit_factor": round(profit_factor, 2),
        "expectancy_r": round(expectancy_r, 3),
        "net_r": round(net_r, 2),
        "net_pnl": round(net_pnl, 2),
        "ending_balance": round(start_capital + net_pnl, 2),
        "return_pct": round(ret_pct, 2),
        "max_drawdown_r": round(max_dd_r, 2),
        "max_drawdown_abs": round(max_dd_abs, 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
        "recovery_factor": round(recovery, 2),
        "consistency_score": round(consistency, 2),
        "sharpe_ratio": round(sharpe, 2),
        "sortino_ratio": round(sortino, 2),
        "calmar_ratio": round(calmar, 2),
        "max_win_streak": max_w,
        "max_loss_streak": max_l,
        "risk_of_ruin_pct": round(min(100.0, max(0.0, ror)), 2),
        "daily_candles": candles,
        "monthly_attribution": [
            {
                "month": k,
                "count": v["count"],
                "win_rate": round(v["wins"] / (v["wins"] + v["losses"]) * 100.0, 1) if v["wins"] + v["losses"] else 0.0,
                "r": round(v["r"], 2),
                "pnl": round(v["pnl"], 2),
            }
            for k, v in sorted(monthly_map.items())
        ],
        "pair_attribution": [
            {
                "pair": k,
                "count": v["count"],
                "win_rate": round(v["wins"] / (v["wins"] + v["losses"]) * 100.0, 1) if v["wins"] + v["losses"] else 0.0,
                "r": round(v["r"], 2),
                "pnl": round(v["pnl"], 2),
            }
            for k, v in sorted(pair_map.items(), key=lambda kv: kv[1]["count"], reverse=True)
        ],
    }
