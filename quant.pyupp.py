"""Trade performance analytics used by /api/quant/metrics. Standard library only."""
import math
from statistics import mean, stdev
from typing import Any, Dict, List


def _f(v: Any) -> float:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return 0.0
    return n if math.isfinite(n) else 0.0


def _ratio(a: float, b: float):
    return round(a / b, 4) if b else None  # None = undefined (JSON has no infinity)


def analyze_portfolio(trades: List[Dict[str, Any]], start_capital: float = 0.0, risk_pct: float = 1.0) -> Dict[str, Any]:
    rows = sorted((t for t in trades if isinstance(t, dict)),
                  key=lambda t: (str(t.get("date", "")), str(t.get("time", ""))))
    r_list, pnl_list = [], []
    for t in rows:
        outcome = str(t.get("outcome", "")).upper()
        r = 0.0 if outcome == "BE" else _f(t.get("rrVal"))
        if outcome == "LOSS":
            r = -abs(r or 1.0)
        pnl = _f(t.get("pnl")) - abs(_f(t.get("fee")))
        r_list.append(r)
        pnl_list.append(pnl)

    n = len(rows)
    # Use money if any trade has P&L; otherwise simulate from R with fixed % risk (compounding).
    use_money = any(_f(t.get("pnl")) for t in rows)
    start = _f(start_capital)
    equity = start
    curve, peak, max_dd, max_dd_pct = [], start, 0.0, 0.0
    for r, pnl in zip(r_list, pnl_list):
        if use_money:
            equity += pnl
        elif start > 0:
            equity += equity * _f(risk_pct) / 100 * r
        else:
            equity += r  # no capital given: curve is in R
        curve.append(round(equity, 2))
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
        if peak > 0:
            max_dd_pct = max(max_dd_pct, (peak - equity) / peak * 100)

    series = pnl_list if use_money else r_list
    wins = [x for x in series if x > 0]
    losses = [x for x in series if x < 0]
    win_streak = loss_streak = w = l = 0
    for x in series:
        w = w + 1 if x > 0 else 0
        l = l + 1 if x < 0 else 0
        win_streak, loss_streak = max(win_streak, w), max(loss_streak, l)

    sd = stdev(r_list) if n > 1 else 0.0
    downside = math.sqrt(sum(min(r, 0) ** 2 for r in r_list) / n) if n else 0.0
    avg_r = mean(r_list) if n else 0.0

    return {
        "total_trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": n - len(wins) - len(losses),
        "win_rate": round(len(wins) / (len(wins) + len(losses)) * 100, 2) if wins or losses else 0.0,
        "basis": "money" if use_money else "R",
        "net_pnl": round(sum(pnl_list), 2),
        "net_r": round(sum(r_list), 2),
        "expectancy_r": round(avg_r, 4),
        "profit_factor": _ratio(sum(wins), -sum(losses)),
        "avg_win": round(mean(wins), 4) if wins else 0.0,
        "avg_loss": round(mean(losses), 4) if losses else 0.0,
        "sharpe_per_trade": _ratio(avg_r, sd),
        "sortino_per_trade": _ratio(avg_r, downside),
        "max_drawdown": round(max_dd, 2),
        "max_drawdown_pct": round(max_dd_pct, 2) if start > 0 else None,
        "max_win_streak": win_streak,
        "max_loss_streak": loss_streak,
        "end_equity": round(equity, 2),
        "equity_curve": curve,
    }
