"""rule_report.py - a QuantStats-style report for one rule, from its PAPER fills (2026-12-04, master brief item 5).

Pure functions, no I/O, no network. Input: closed trades [{date 'YYYY-MM-DD', realized $}] in close order, and the
capital the rule is sized on. Output: monthly returns, drawdown, Sharpe and friends. Every number is PAPER (simulated
fills). Returns are simple (P/L divided by the starting capital), not compounded, because the rules are sized on a
fixed dollar base.

Sharpe: mean / stdev of DAILY returns (days with no trade count as 0) x sqrt(252), with the risk-free rate taken as 0.
It is None until there are 10 trading days in the window, because a Sharpe from a handful of days means nothing.
"""
import math
from datetime import date, timedelta

MIN_DAYS_FOR_SHARPE = 10
CAPITAL_DEFAULT = 3000.0


def _bdays(a, b):
    """Weekdays from a to b inclusive (holidays count as zero-return days; the error is small and conservative)."""
    d, out = a, []
    while d <= b:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def build(trades, capital=CAPITAL_DEFAULT, start=None, end=None):
    cap = float(capital or CAPITAL_DEFAULT)
    rows = [(str(t["date"])[:10], float(t.get("realized") or 0.0)) for t in trades if t.get("date")]
    out = {"capital": cap, "trades": len(rows), "label": "PAPER (simulated fills)", "months": [], "sharpe": None,
           "days": 0, "max_dd_usd": 0.0, "max_dd_pct": 0.0, "cur_dd_usd": 0.0, "total_return_pct": 0.0,
           "best_day": None, "worst_day": None, "dd_curve": []}
    if not rows:
        return out
    by_day = {}
    for d, pl in rows:
        by_day[d] = by_day.get(d, 0.0) + pl
    first = date.fromisoformat(start) if start else date.fromisoformat(min(by_day))
    last = date.fromisoformat(end) if end else date.fromisoformat(max(by_day))
    days = _bdays(first, max(last, date.fromisoformat(max(by_day))))
    for d in by_day:                                           # a weekend-dated fill still counts
        if date.fromisoformat(d) not in days:
            days.append(date.fromisoformat(d))
    days.sort()
    daily = [by_day.get(d.isoformat(), 0.0) for d in days]
    rets = [x / cap for x in daily]
    out["days"] = len(days)
    if len(rets) >= MIN_DAYS_FOR_SHARPE:
        m = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))
        out["sharpe"] = round(m / sd * math.sqrt(252), 2) if sd > 0 else None
    cum, peak, dd_max, curve = 0.0, 0.0, 0.0, []
    for x in daily:
        cum += x
        peak = max(peak, cum)
        dd = peak - cum
        dd_max = max(dd_max, dd)
        curve.append(round(-dd, 2))
    out.update(max_dd_usd=round(dd_max, 2), max_dd_pct=round(100 * dd_max / cap, 2), cur_dd_usd=round(peak - cum, 2),
               total_return_pct=round(100 * cum / cap, 2), dd_curve=curve)
    mon = {}
    for d, x in zip(days, daily):
        mon[d.strftime("%Y-%m")] = mon.get(d.strftime("%Y-%m"), 0.0) + x
    out["months"] = [{"month": k, "pl": round(v, 2), "ret_pct": round(100 * v / cap, 2)} for k, v in sorted(mon.items())]
    bi, wi = max(range(len(daily)), key=daily.__getitem__), min(range(len(daily)), key=daily.__getitem__)
    out["best_day"] = {"date": days[bi].isoformat(), "pl": round(daily[bi], 2)}
    out["worst_day"] = {"date": days[wi].isoformat(), "pl": round(daily[wi], 2)}
    return out
