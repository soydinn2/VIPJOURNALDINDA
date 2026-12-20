"""
quant.py — D Capital Traders Institutional Quantitative Analytics Engine

Pure, stateless analytics module (zero mock data, handles empty lists and
NO_ENTRY skipped trades cleanly). Used by main.py to serve server-side
performance metrics, equity/drawdown curves, session/setup breakdowns,
psychology impact stats, position sizing, and risk-of-ruin estimates.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional


DAY_ORDER = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _safe_float(value: Any, default: float = 0.0) -> float:
    """Safely convert arbitrary input into a finite float."""
    try:
        num = float(value)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def _is_executed(trade: Dict[str, Any]) -> bool:
    """Return True if the trade was actually executed (excludes NO_ENTRY)."""
    return str(trade.get("outcome") or "").upper() != "NO_ENTRY"


def _is_win(trade: Dict[str, Any]) -> bool:
    """Determine if an executed trade counts as a winning execution."""
    outcome = str(trade.get("outcome") or "").upper()
    pnl = _safe_float(trade.get("pnl"))
    return outcome == "WIN" or (outcome not in ("LOSS", "BE", "NO_ENTRY") and pnl > 0)


def _is_loss(trade: Dict[str, Any]) -> bool:
    """Determine if an executed trade counts as a losing execution."""
    outcome = str(trade.get("outcome") or "").upper()
    pnl = _safe_float(trade.get("pnl"))
    return outcome == "LOSS" or (outcome not in ("WIN", "BE", "NO_ENTRY") and pnl < 0)


def _compute_streaks(executed_trades: List[Dict[str, Any]]) -> Dict[str, int]:
    """Compute maximum consecutive wins and losses chronologically."""
    ordered = sorted(
        executed_trades,
        key=lambda t: f"{t.get('date', '')} {t.get('time', '')}",
    )
    max_win = max_loss = cur_win = cur_loss = 0
    for tr in ordered:
        if _is_win(tr):
            cur_win += 1
            cur_loss = 0
            max_win = max(max_win, cur_win)
        elif _is_loss(tr):
            cur_loss += 1
            cur_win = 0
            max_loss = max(max_loss, cur_loss)
        else:
            cur_win = 0
            cur_loss = 0
    return {"max_win_streak": max_win, "max_loss_streak": max_loss}


def compute_daily_series(
    trades: List[Dict[str, Any]],
    starting_capital: float = 0.0,
) -> List[Dict[str, Any]]:
    """Build chronological daily P&L, cumulative equity, and drawdown % curve."""
    executed = [t for t in trades if _is_executed(t)]
    buckets: Dict[str, Dict[str, Any]] = {}

    for tr in executed:
        date_str = str(tr.get("date") or "").strip()
        if not date_str:
            continue
        item = buckets.setdefault(
            date_str,
            {"date": date_str, "pnl": 0.0, "rr": 0.0, "count": 0, "wins": 0, "losses": 0},
        )
        item["pnl"] += _safe_float(tr.get("pnl"))
        item["rr"] += _safe_float(tr.get("rr"))
        item["count"] += 1
        if _is_win(tr):
            item["wins"] += 1
        elif _is_loss(tr):
            item["losses"] += 1

    equity = _safe_float(starting_capital)
    peak = max(equity, 0.0)
    series: List[Dict[str, Any]] = []

    for date_str in sorted(buckets.keys()):
        day = buckets[date_str]
        equity += day["pnl"]
        if equity > peak:
            peak = equity
        dd_abs = max(0.0, peak - equity)
        dd_pct = (dd_abs / peak * 100.0) if peak > 0 else 0.0
        series.append(
            {
                "date": date_str,
                "pnl": round(day["pnl"], 2),
                "rr": round(day["rr"], 4),
                "count": day["count"],
                "wins": day["wins"],
                "losses": day["losses"],
                "equity": round(equity, 2),
                "drawdown": round(-dd_abs, 2),
                "drawdown_pct": round(-dd_pct, 2),
            }
        )
    return series


def compute_core_metrics(
    trades: List[Dict[str, Any]],
    starting_capital: float = 0.0,
) -> Dict[str, Any]:
    """Compute core institutional trading performance statistics."""
    start_cap = _safe_float(starting_capital)
    executed = [t for t in trades if _is_executed(t)]
    wins = [t for t in executed if _is_win(t)]
    losses = [t for t in executed if _is_loss(t)]
    bes = [t for t in executed if not _is_win(t) and not _is_loss(t)]

    gross_win = sum(max(0.0, _safe_float(t.get("pnl"))) for t in wins)
    gross_loss = sum(abs(min(0.0, _safe_float(t.get("pnl")))) for t in losses)
    net_pnl = sum(_safe_float(t.get("pnl")) for t in executed)
    net_r = sum(_safe_float(t.get("rr")) for t in executed)
    fees = sum(_safe_float(t.get("fee")) for t in executed)

    count = len(executed)
    win_rate = (len(wins) / count * 100.0) if count else 0.0
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (9.99 if gross_win > 0 else 0.0)
    expectancy_money = (net_pnl / count) if count else 0.0
    expectancy_r = (net_r / count) if count else 0.0
    avg_win = (gross_win / len(wins)) if wins else 0.0
    avg_loss = (gross_loss / len(losses)) if losses else 0.0
    payoff_ratio = (avg_win / avg_loss) if avg_loss > 0 else 0.0

    # R-multiple Sharpe & Sortino proxies (per trade, risk-free = 0)
    r_values = [_safe_float(t.get("rr")) for t in executed]
    if len(r_values) >= 2:
        mean_r = sum(r_values) / len(r_values)
        var_r = sum((r - mean_r) ** 2 for r in r_values) / (len(r_values) - 1)
        std_r = math.sqrt(var_r)
        sharpe_r = (mean_r / std_r) * math.sqrt(len(r_values)) if std_r > 0 else 0.0

        downside = [min(0.0, r) ** 2 for r in r_values]
        down_dev = math.sqrt(sum(downside) / len(r_values))
        sortino_r = (mean_r / down_dev) * math.sqrt(len(r_values)) if down_dev > 0 else 0.0
    else:
        sharpe_r = 0.0
        sortino_r = 0.0

    series = compute_daily_series(trades, start_cap)
    max_dd = max((abs(d["drawdown"]) for d in series), default=0.0)
    max_dd_pct = max((abs(d["drawdown_pct"]) for d in series), default=0.0)
    recovery_factor = (net_pnl / max_dd) if max_dd > 0 else 0.0

    positive_days = [d["pnl"] for d in series if d["pnl"] > 0]
    best_day = max(positive_days, default=0.0)
    sum_pos_days = sum(positive_days)
    consistency_pct = max(0.0, (1.0 - (best_day / sum_pos_days)) * 100.0) if sum_pos_days > 0 else 0.0

    streaks = _compute_streaks(executed)

    return {
        "starting_capital": round(start_cap, 2),
        "current_equity": round(start_cap + net_pnl, 2),
        "return_pct": round((net_pnl / start_cap * 100.0) if start_cap > 0 else 0.0, 2),
        "total_logged": len(trades),
        "executed_count": count,
        "skipped_count": len(trades) - count,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": len(bes),
        "gross_win": round(gross_win, 2),
        "gross_loss": round(gross_loss, 2),
        "total_fees": round(fees, 2),
        "net_pnl": round(net_pnl, 2),
        "net_r": round(net_r, 4),
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": round(profit_factor, 2),
        "expectancy_money": round(expectancy_money, 2),
        "expectancy_r": round(expectancy_r, 4),
        "avg_win": round(avg_win, 2),
        "avg_loss": round(avg_loss, 2),
        "payoff_ratio": round(payoff_ratio, 2),
        "max_drawdown": round(max_dd, 2),
        "max_drawdown_pct": round(max_dd_pct, 2),
        "recovery_factor": round(recovery_factor, 2),
        "consistency_pct": round(consistency_pct, 2),
        "sharpe_r": round(sharpe_r, 2),
        "sortino_r": round(sortino_r, 2),
        **streaks,
    }


def _aggregate_groups(
    executed: List[Dict[str, Any]],
    key_extractor,
) -> List[Dict[str, Any]]:
    """Aggregate P&L, R-multiples, win rate, and trade counts by dynamic keys."""
    groups: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"pnl": 0.0, "rr": 0.0, "count": 0, "wins": 0, "losses": 0}
    )
    for tr in executed:
        for key in key_extractor(tr):
            label = str(key or "").strip()
            if not label:
                continue
            g = groups[label]
            g["pnl"] += _safe_float(tr.get("pnl"))
            g["rr"] += _safe_float(tr.get("rr"))
            g["count"] += 1
            if _is_win(tr):
                g["wins"] += 1
            elif _is_loss(tr):
                g["losses"] += 1

    output: List[Dict[str, Any]] = []
    for name, vals in groups.items():
        wr = (vals["wins"] / vals["count"] * 100.0) if vals["count"] else 0.0
        output.append(
            {
                "name": name,
                "count": vals["count"],
                "wins": vals["wins"],
                "losses": vals["losses"],
                "win_rate_pct": round(wr, 2),
                "net_pnl": round(vals["pnl"], 2),
                "net_r": round(vals["rr"], 4),
            }
        )
    return output


def compute_breakdowns(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute instrument, setup, session, day-of-week, grade, and emotion tables."""
    executed = [t for t in trades if _is_executed(t)]

    instruments = sorted(
        _aggregate_groups(executed, lambda t: [t.get("pair") or "UNKNOWN"]),
        key=lambda r: abs(r["net_pnl"]),
        reverse=True,
    )

    setups_all = _aggregate_groups(
        executed,
        lambda t: t.get("setups") if isinstance(t.get("setups"), list) and t.get("setups") else ["Discretionary"],
    )
    setups_top = sorted(setups_all, key=lambda r: r["net_pnl"], reverse=True)
    setups_worst = sorted(setups_all, key=lambda r: r["net_pnl"])

    sessions = sorted(
        _aggregate_groups(executed, lambda t: [t.get("session") or "NY AM"]),
        key=lambda r: r["net_pnl"],
        reverse=True,
    )

    def _day_name(tr: Dict[str, Any]) -> List[str]:
        raw_date = str(tr.get("date") or "")
        try:
            dt = datetime.strptime(raw_date, "%Y-%m-%d")
            return [dt.strftime("%a")]
        except ValueError:
            return []

    days = sorted(
        _aggregate_groups(executed, _day_name),
        key=lambda r: DAY_ORDER.index(r["name"]) if r["name"] in DAY_ORDER else 99,
    )

    grades = sorted(
        _aggregate_groups(executed, lambda t: [f"Grade {t.get('grade') or 'A'}"]),
        key=lambda r: r["net_pnl"],
        reverse=True,
    )

    emotions = sorted(
        _aggregate_groups(
            executed,
            lambda t: t.get("emotions") if isinstance(t.get("emotions"), list) else [],
        ),
        key=lambda r: r["net_pnl"],
        reverse=True,
    )

    return {
        "instruments": instruments,
        "setups_top": setups_top,
        "setups_worst": setups_worst,
        "sessions": sessions,
        "days": days,
        "grades": grades,
        "emotions": emotions,
    }


def compute_psychology_summary(
    day_reviews: Dict[str, Dict[str, Any]],
    trades: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Summarize daily discipline scores, rule adherence, and emotion impact."""
    reviews = list(day_reviews.values()) if isinstance(day_reviews, dict) else []
    avg_discipline = (
        sum(_safe_float(r.get("discipline")) for r in reviews) / len(reviews)
        if reviews
        else 0.0
    )
    adhered = sum(
        1
        for r in reviews
        if str(r.get("adherence") or "").startswith(("100%", "Mostly"))
    )
    adherence_pct = (adhered / len(reviews) * 100.0) if reviews else 0.0
    breakdowns = compute_breakdowns(trades)
    return {
        "review_count": len(reviews),
        "avg_discipline": round(avg_discipline, 2),
        "adherence_pct": round(adherence_pct, 2),
        "grade_impact": breakdowns["grades"],
        "emotion_impact": breakdowns["emotions"],
    }


def compute_position_size(
    account_balance: float,
    risk_pct: float,
    stop_distance: float,
    value_per_unit: float = 1.0,
) -> Dict[str, float]:
    """Calculate institutional position sizing given balance, risk %, and SL distance."""
    balance = max(0.0, _safe_float(account_balance))
    risk_percent = max(0.0, _safe_float(risk_pct))
    stop = abs(_safe_float(stop_distance))
    unit_val = max(1e-9, _safe_float(value_per_unit, 1.0))

    risk_amount = balance * (risk_percent / 100.0)
    units = (risk_amount / (stop * unit_val)) if stop > 0 else 0.0
    return {
        "risk_amount": round(risk_amount, 2),
        "stop_distance": round(stop, 5),
        "position_units": round(units, 4),
    }


def compute_monte_carlo_risk(
    trades: List[Dict[str, Any]],
    starting_capital: float,
    max_drawdown_limit_pct: float = 10.0,
    simulations: int = 500,
    horizon_trades: Optional[int] = None,
    seed: int = 42,
) -> Dict[str, Any]:
    """
    Deterministic Monte Carlo bootstrap resampling of executed trade P&L
    to estimate drawdown breach probability (prop-firm DD guard).
    """
    pnls = [_safe_float(t.get("pnl")) for t in trades if _is_executed(t)]
    start_cap = max(0.0, _safe_float(starting_capital))
    if not pnls or start_cap <= 0:
        return {
            "simulations": 0,
            "breach_probability_pct": 0.0,
            "median_ending_equity": round(start_cap, 2),
            "p05_ending_equity": round(start_cap, 2),
            "p95_ending_equity": round(start_cap, 2),
        }

    rng = random.Random(seed)
    steps = horizon_trades if horizon_trades and horizon_trades > 0 else len(pnls)
    breaches = 0
    end_equities: List[float] = []

    for _ in range(max(1, min(simulations, 2000))):
        eq = start_cap
        peak = start_cap
        breached = False
        for _ in range(steps):
            eq += rng.choice(pnls)
            if eq > peak:
                peak = eq
            dd_pct = ((peak - eq) / peak * 100.0) if peak > 0 else 0.0
            if dd_pct >= max_drawdown_limit_pct:
                breached = True
        if breached:
            breaches += 1
        end_equities.append(eq)

    end_equities.sort()
    n = len(end_equities)
    return {
        "simulations": n,
        "horizon_trades": steps,
        "max_dd_limit_pct": max_drawdown_limit_pct,
        "breach_probability_pct": round((breaches / n) * 100.0, 2),
        "median_ending_equity": round(end_equities[n // 2], 2),
        "p05_ending_equity": round(end_equities[int(n * 0.05)], 2),
        "p95_ending_equity": round(end_equities[min(n - 1, int(n * 0.95))], 2),
    }


def build_full_analytics_report(
    trades: List[Dict[str, Any]],
    accounts: List[Dict[str, Any]],
    day_reviews: Dict[str, Dict[str, Any]],
    account_id: str = "ALL",
    market_class: str = "ALL",
) -> Dict[str, Any]:
    """Assemble a complete analytics payload ready for JSON API responses."""
    filtered = [
        tr
        for tr in trades
        if (account_id == "ALL" or tr.get("accountId") == account_id)
        and (
            market_class == "ALL"
            or (tr.get("marketClass") or "Forex / CFD / Futures") == market_class
        )
    ]
    if account_id == "ALL":
        start_cap = sum(_safe_float(a.get("startingBalance")) for a in accounts)
    else:
        matched = next((a for a in accounts if a.get("id") == account_id), None)
        start_cap = _safe_float(matched.get("startingBalance")) if matched else 0.0

    return {
        "metrics": compute_core_metrics(filtered, start_cap),
        "daily_series": compute_daily_series(filtered, start_cap),
        "breakdowns": compute_breakdowns(filtered),
        "psychology": compute_psychology_summary(day_reviews, filtered),
        "monte_carlo": compute_monte_carlo_risk(filtered, start_cap),
    }
