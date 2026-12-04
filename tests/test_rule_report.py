"""rule_report.py: monthly returns, drawdown and Sharpe from paper fills. Pure math, no network."""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import rule_report as RR  # noqa: E402


def T(d, pl):
    return {"date": d, "realized": pl}


def test_empty_is_safe():
    r = RR.build([])
    assert r["trades"] == 0 and r["months"] == [] and r["sharpe"] is None and r["label"].startswith("PAPER")


def test_months_drawdown_best_worst():
    tr = [T("2026-11-16", 30), T("2026-11-17", -60), T("2026-11-18", 20), T("2026-12-01", 90), T("2026-12-01", -30)]
    r = RR.build(tr, capital=3000)
    assert [(m["month"], m["pl"]) for m in r["months"]] == [("2026-11", -10.0), ("2026-12", 60.0)]
    assert r["months"][1]["ret_pct"] == 2.0
    assert r["max_dd_usd"] == 60.0 and r["max_dd_pct"] == 2.0         # peak +30, then -30: 60 below peak
    assert r["cur_dd_usd"] == 0.0 and r["total_return_pct"] == 1.67
    assert r["best_day"] == {"date": "2026-12-01", "pl": 60.0} and r["worst_day"] == {"date": "2026-11-17", "pl": -60.0}


def test_sharpe_needs_ten_days_and_matches_formula():
    import datetime as dt
    few = RR.build([T("2026-11-16", 10), T("2026-11-17", 20)])
    assert few["sharpe"] is None and few["days"] == 2
    cal = [dt.date(2026, 11, 2) + dt.timedelta(days=i) for i in range(12)]
    cal = [d for d in cal if d.weekday() < 5][:10]                 # 10 weekdays, Mon 2 Nov .. Fri 13 Nov
    pls = [10, -5, 8, 12, -3, 7, 9, -2, 6, 11]
    r = RR.build([T(d.isoformat(), p) for d, p in zip(cal, pls)], capital=3000)
    rets = [p / 3000 for p in pls]
    m = sum(rets) / len(rets)
    sd = math.sqrt(sum((x - m) ** 2 for x in rets) / (len(rets) - 1))
    assert r["days"] == 10 and r["sharpe"] == round(m / sd * math.sqrt(252), 2)


def test_no_look_ahead_future_trades_do_not_change_past_months():
    base = [T("2026-11-16", 30), T("2026-11-17", -60)]
    a = RR.build(base)
    b = RR.build(base + [T("2026-12-03", 500)])
    assert a["months"][0] == b["months"][0]


def test_four_rules_cards_carry_a_report(monkeypatch):
    import four_rules
    import v4report
    monkeypatch.setattr(v4report, "_v4_trades", lambda led, start, ticker=None: [T("2026-11-16", 12.5)])
    monkeypatch.setattr(four_rules.S, "positions", lambda **k: [])
    monkeypatch.setattr(four_rules.retire, "is_retired", lambda led: False)
    card = four_rules._v4_card(four_rules.RULES[0], "2026-11-13")
    assert card["report"]["trades"] == 1 and card["report"]["months"][0]["pl"] == 12.5
