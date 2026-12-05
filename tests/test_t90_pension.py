"""t90_pension.py: the T90 paper ledger. Signal math, no look-ahead, whole-share sizing, session flow, restart safety."""
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import core  # noqa: E402
import t90_pension as T  # noqa: E402


def nxt(d):
    x = d + timedelta(days=1)
    while x.weekday() >= 5:
        x += timedelta(days=1)
    return x


def sessions(n, start=date(2024, 1, 2)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def series(n=400, seed=2):
    rng = np.random.default_rng(seed)
    return rng.normal(0.0004, 0.01, n), rng.normal(0.0001, 0.004, n)


def W(rs, rb, days):
    last, first, pos = T.calendar_flags(days, nxt)
    return T.weights(rs, rb, last, first, pos)


def test_no_look_ahead_future_returns_do_not_change_earlier_weights():
    rs, rb = series()
    days = sessions(400)
    a = W(rs, rb, days)
    rs2, rb2 = rs.copy(), rb.copy()
    rs2[300:], rb2[300:] = rs2[300:] * -7 + 0.05, rb2[300:] * 5
    b = W(rs2, rb2, days)
    assert np.allclose(a[:300], b[:300])


def test_calendar_flags_come_from_the_calendar_not_future_prices():
    days = sessions(60)                                   # data ends mid-month
    last, first, pos = T.calendar_flags(days[:45], nxt)
    last2, first2, pos2 = T.calendar_flags(days, nxt)
    assert (last == last2[:45]).all() and (pos == pos2[:45]).all() and (first == first2[:45]).all()
    feb = [d for d in sessions(80) if (d.year, d.month) <= (2024, 2)]               # Jan 2 .. Feb 29 2024 (leap year)
    last, _, pos = T.calendar_flags(feb, nxt)
    assert feb[-1] == date(2024, 2, 29) and last[-1] and pos[-1] == 0
    last2, _, pos2 = T.calendar_flags(feb[:-2], nxt)                                  # data stops 2 sessions before month end
    assert pos2[-1] == 2 and not last2[-1]


def test_sign_logic_stock_outperformance_means_short_spy():
    n = 120
    rs, rb = np.full(n, 0.004), np.zeros(n)               # stocks run up: stock weight drifts above 60%
    w = W(rs, rb, sessions(n))
    assert w[20] < 0                                      # rebalancers must sell stocks: we short SPY / long IEF
    flat = W(np.zeros(n), np.zeros(n), sessions(n))
    assert np.allclose(flat, 0.0)


def test_legs_whole_shares_flat_cap_and_margin():
    g = T.legs_for(0.5, 680.0, 96.0)                      # $1,500 a leg
    assert not g["flat"] and g["legs"][0] == {"sym": "SPY", "direction": "long", "qty": 2} and g["legs"][1] == {"sym": "IEF", "direction": "short", "qty": 16}
    s = T.legs_for(-0.5, 680.0, 96.0)
    assert s["legs"][0]["direction"] == "short" and s["legs"][1]["direction"] == "long"
    assert T.legs_for(0.05, 680.0, 96.0)["flat"] is True  # SPY would round to 0 shares
    big = T.legs_for(3.0, 680.0, 96.0)                    # capped at 1.0 x $3,000
    gross = sum(l["qty"] * p for l, p in zip(big["legs"], (680.0, 96.0)))
    assert big["capped"] and gross <= 2 * T.BASE_USD * 1.02   # 2.0x equity, the Reg T limit
    assert all(isinstance(l["qty"], int) for l in big["legs"])


# ------------------------------------------------------------------------------------------------ ledger flow
class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path, monkeypatch):
    import killfile
    monkeypatch.setattr(killfile, "PATH", tmp_path / "KILL")
    clk = Clock(datetime(2026, 12, 8, 14, 30, 31, tzinfo=timezone.utc))      # 09:30:31 ET Tuesday
    quotes = {"SPY": (680.0, 680.1), "IEF": (96.0, 96.02)}

    def qfn(sym):
        b, a = quotes[sym]
        return {"bid": b, "ask": a, "t": clk.t.isoformat()}
    lg = T.Ledger(tmp_path / "t90.db", quote_fn=qfn, now=clk)
    plans = {}
    monkeypatch.setattr(T, "make_plan", lambda ledger: "stub")
    return lg, clk, quotes, plans, tmp_path


def et(d, hm):
    return datetime.combine(d, datetime.strptime(hm, "%H:%M").time(), tzinfo=core.ET)


def test_full_session_flow_opens_then_rebalances_and_counts_pair_sessions(env):
    lg, clk, q, _, _ = env
    lg.save_plan({"day": "2026-12-07", "w": 0.5, "px_spy": 680.0, "px_ief": 96.0})
    assert T.step(lg, et(date(2026, 12, 8), "09:31")) == "opened"
    legs = lg.open_legs()
    assert {(p["asset"], p["direction"], p["qty"]) for p in legs} == {("SPY", "long", 2), ("IEF", "short", 16)}
    assert next(p for p in legs if p["asset"] == "SPY")["entry_px"] == 680.1                 # long buys at the ask
    assert next(p for p in legs if p["asset"] == "IEF")["entry_px"] == 96.0                  # short sells at the bid
    # next session: new plan, old legs close at the open, new legs open
    clk.t = datetime(2026, 12, 9, 14, 30, 31, tzinfo=timezone.utc)
    q["SPY"], q["IEF"] = (684.0, 684.1), (95.5, 95.52)
    lg.save_plan({"day": "2026-12-08", "w": -0.4, "px_spy": 684.0, "px_ief": 95.5})
    assert T.step(lg, et(date(2026, 12, 9), "09:31")) == "opened"
    s = lg.summary()
    assert s["pair_sessions"] == 1 and s["needed"] == 40
    spy_pl = (684.0 - 680.1) * 2 - FEE(680.1, 2) - FEE(684.0, 2)
    ief_pl = (96.0 - 95.52) * 16 - FEE(96.0, 16) - FEE(95.52, 16)
    assert abs(s["net"] - round(spy_pl + ief_pl, 2)) < 0.02
    assert {(p["asset"], p["direction"]) for p in lg.open_legs()} == {("SPY", "short"), ("IEF", "long")}


def FEE(px, qty):
    return qty * px * 0.15 / 10000


def test_restart_safety_same_tick_twice_and_new_instance_never_double_open(env):
    lg, clk, q, _, tmp = env
    lg.save_plan({"day": "2026-12-07", "w": 0.5, "px_spy": 680.0, "px_ief": 96.0})
    assert T.step(lg, et(date(2026, 12, 8), "09:31")) == "opened"
    assert lg.save_plan({"day": "2026-12-07", "w": 9.0, "px_spy": 1.0, "px_ief": 1.0}) is False   # a plan is never rewritten
    again = T.Ledger(tmp / "t90.db", quote_fn=lg.quote_fn, now=clk)                               # a restart
    assert T.step(again, et(date(2026, 12, 8), "09:40")) == "nothing to do"
    assert len(again.open_legs()) == 2 and len(again.lab.positions(T.LEDGER)) == 2


def test_missed_late_flat_stale_and_kill_file(env, monkeypatch):
    lg, clk, q, _, tmp = env
    lg.save_plan({"day": "2026-12-07", "w": 0.5, "px_spy": 680.0, "px_ief": 96.0})
    assert T.step(lg, et(date(2026, 12, 8), "09:58")) == "missed"                  # no entry after 09:55
    assert lg.open_legs() == [] and lg.summary()["missed"] == 1
    # flat plan
    lg.save_plan({"day": "2026-12-08", "w": 0.01, "px_spy": 680.0, "px_ief": 96.0})
    clk.t = datetime(2026, 12, 9, 14, 30, 31, tzinfo=timezone.utc)
    assert T.step(lg, et(date(2026, 12, 9), "09:31")) == "flat" and lg.summary()["flat_days"] == 1
    # stale plan (signal two sessions back) is never traded
    lg.save_plan({"day": "2026-12-08b", "w": 0.5, "px_spy": 680.0, "px_ief": 96.0})
    lg.lab._c.execute("UPDATE t90_plan SET day='2026-12-04' WHERE day='2026-12-08b'")
    clk.t = datetime(2026, 12, 10, 14, 30, 31, tzinfo=timezone.utc)
    assert T.step(lg, et(date(2026, 12, 10), "09:31")) == "stale plan skipped" and lg.open_legs() == []
    # kill file closes open legs and opens nothing
    lg.save_plan({"day": "2026-12-09", "w": 0.5, "px_spy": 680.0, "px_ief": 96.0})
    assert T.step(lg, et(date(2026, 12, 10), "09:32")) == "opened"
    import killfile
    killfile.PATH.write_text("x")
    assert T.step(lg, et(date(2026, 12, 10), "09:33")).startswith("kill file") and lg.open_legs() == []


def test_old_legs_stay_open_until_a_quote_exists_never_dropped(env):
    lg, clk, q, _, _ = env
    lg.save_plan({"day": "2026-12-07", "w": 0.5, "px_spy": 680.0, "px_ief": 96.0})
    T.step(lg, et(date(2026, 12, 8), "09:31"))
    clk.t = datetime(2026, 12, 9, 14, 30, 31, tzinfo=timezone.utc)
    lg.save_plan({"day": "2026-12-08", "w": 0.5, "px_spy": 680.0, "px_ief": 96.0})
    good = lg.quote_fn
    lg.quote_fn = lambda sym: None
    assert T.step(lg, et(date(2026, 12, 9), "09:31")).startswith("waiting to close") and len(lg.open_legs()) == 2
    lg.quote_fn = good
    assert T.step(lg, et(date(2026, 12, 9), "09:32")) == "opened" and lg.summary()["pair_sessions"] == 1


def test_not_a_session_and_module_has_no_order_path():
    assert T.step(None, et(date(2026, 12, 6), "10:00")) == "not a session"          # Sunday
    src = (ROOT / "t90_pension.py").read_text()
    for bad in ("broker.submit", "submit(", "place_order", "/v2/orders", "schwab.place"):
        assert bad not in src
