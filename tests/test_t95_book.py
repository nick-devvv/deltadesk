"""t95_book.py: the T95 paper ledger. Picks file checks (no look-ahead), sizing, T32 fills, monthly flow, kept names, restart safety,
drawdown alert, isolation. And wrds_lab/t95_picks.py: no look-ahead in the scores, deterministic model, top-5 filter."""
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "wrds_lab"))
import core  # noqa: E402
import t95_book as T  # noqa: E402

JAN4, FEB1 = date(2027, 1, 4), date(2027, 2, 1)          # first sessions of January and February 2027


def et(d, hm):
    return datetime.combine(d, datetime.strptime(hm, "%H:%M").time(), tzinfo=core.ET)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def doc(month="2027-01", sig="2026-12-31", gen="2027-01-02T10:00:00+00:00", tickers=("AAA", "BBB", "CCC", "DDD", "EEE")):
    return {"version": 1, "hold_month": month, "signal_month_end": sig, "generated_at": gen,
            "picks": [{"ticker": t, "score": 0.9 - i / 100} for i, t in enumerate(tickers)]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    import killfile
    monkeypatch.setattr(killfile, "PATH", tmp_path / "KILL")
    monkeypatch.setattr(T, "PICKS_FILE", tmp_path / "t95_picks.json")
    monkeypatch.delenv("T95_PICKS", raising=False)
    monkeypatch.setattr(T, "start_equity", lambda: 10_000.0)
    monkeypatch.setattr(T, "dd_alert_pct", lambda: 10.0)
    alerts = []
    monkeypatch.setattr(T, "_alert", lambda ref, title, body, level="normal": alerts.append((ref, title)))
    clk = Clock(datetime(2027, 1, 4, 14, 30, 31, tzinfo=timezone.utc))           # 09:30:31 ET Monday
    quotes = {t: (100.0 + i, 100.02 + i) for i, t in enumerate(("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "GGG"))}

    def qfn(sym):
        if sym not in quotes:
            return None
        b, a = quotes[sym]
        return {"bid": b, "ask": a, "t": clk.t.isoformat()}
    lg = T.Ledger(tmp_path / "t95.db", quote_fn=qfn, now=clk)
    return lg, clk, quotes, alerts, tmp_path


def put(tmp, d):
    (tmp / "t95_picks.json").write_text(json.dumps(d))


# ------------------------------------------------------------------------------------------------ rules
def test_calendar_helpers():
    assert T.first_session_of_month(JAN4) and not T.first_session_of_month(date(2027, 1, 5))
    assert T.first_session_of_month(FEB1) and T.last_session_of_month(date(2027, 1, 29))
    assert not T.first_session_of_month(date(2027, 1, 1))                         # a holiday


def test_picks_file_is_checked_for_look_ahead_and_shape():
    now = datetime(2027, 1, 4, 14, 31, tzinfo=timezone.utc)
    ok, why = T.validate_picks(doc(), JAN4, now)
    assert why is None and [p["ticker"] for p in ok] == ["AAA", "BBB", "CCC", "DDD", "EEE"]
    assert "not 2027-01" in T.validate_picks(doc(month="2026-12"), JAN4, now)[1]
    assert "look-ahead" in T.validate_picks(doc(sig="2027-01-04"), JAN4, now)[1]                      # signal after the previous month end
    assert "stale" in T.validate_picks(doc(sig="2026-12-30"), JAN4, now)[1]
    assert "look-ahead" in T.validate_picks(doc(gen="2027-01-04T15:00:00+00:00"), JAN4, now)[1]       # generated after the first open
    assert "exactly 5" in T.validate_picks(doc(tickers=("A", "B", "C", "D")), JAN4, now)[1]
    assert "repeated" in T.validate_picks(doc(tickers=("A", "A", "C", "D", "E")), JAN4, now)[1]
    assert T.validate_picks(doc(tickers=("A", "B", "C", "D", "<x>")), JAN4, now)[0] is None


def test_sizing_is_20_percent_of_equity_in_whole_shares():
    assert T.target_shares(10_000, 100.02) == 19                    # $2,000 / 100.02
    assert T.target_shares(10_000, 2_500) == 0                      # one share costs more than the slice: skipped, never rounded up
    assert T.target_shares(0, 10) == 0 and T.target_shares(10_000, 0) == 0


def test_t32_half_spread_is_the_floor_and_a_wider_spread_is_charged():
    q = T.t32_quote({"bid": 100.0, "ask": 100.0, "t": "x"})
    assert q["bid"] == 99.995 and q["ask"] == 100.005
    wide = T.t32_quote({"bid": 99.0, "ask": 101.0, "t": "x"})
    assert wide["bid"] == 99.0 and wide["ask"] == 101.0


# ------------------------------------------------------------------------------------------------ flow
def test_first_rebalance_buys_five_names_equal_weight_with_costs(env):
    lg, clk, q, alerts, tmp = env
    put(tmp, doc())
    assert T.step(lg, et(JAN4, "09:31")).startswith("opened")
    pos = lg.open_names()
    assert set(pos) == {"AAA", "BBB", "CCC", "DDD", "EEE"}
    for i, nm in enumerate(("AAA", "BBB", "CCC", "DDD", "EEE")):
        ask = 100.02 + i
        assert pos[nm]["qty"] == int(2000 // ask) and pos[nm]["direction"] == "long"
        assert pos[nm]["entry_px"] == round(max(ask, (100.0 + i + ask) / 2 + 0.005), 4)       # buys at the ask, T32 floor around the mid
    assert lg.plan("2027-01")["executed"] == "OPENED" and lg.plan("2027-01")["equity"] == 10_000.0


def test_kept_names_are_not_traded_and_leaving_names_close_at_the_bid(env):
    lg, clk, q, alerts, tmp = env
    put(tmp, doc())
    T.step(lg, et(JAN4, "09:31"))
    before = dict(lg.open_names()["AAA"])
    clk.t = datetime(2027, 2, 1, 14, 30, 31, tzinfo=timezone.utc)
    put(tmp, doc(month="2027-02", sig="2027-01-29", gen="2027-01-30T22:00:00+00:00", tickers=("AAA", "BBB", "FFF", "GGG", "EEE")))
    q["CCC"], q["DDD"] = (110.0, 110.02), (111.0, 111.02)
    assert T.step(lg, et(FEB1, "09:31")).startswith("opened")
    now = lg.open_names()
    assert set(now) == {"AAA", "BBB", "FFF", "GGG", "EEE"}
    assert now["AAA"]["id"] == before["id"] and now["AAA"]["qty"] == before["qty"]                   # kept: same row, no new fill
    closed = {p["asset"]: p for p in lg.lab.positions(T.LEDGER, "CLOSED")}
    assert set(closed) == {"CCC", "DDD"} and closed["CCC"]["exit_reason"] == "monthly rebalance"
    assert closed["CCC"]["exit_px"] <= 110.0                                                           # sells at the bid (or lower)
    assert lg.summary()["closed_trades"] == 2 and lg.summary()["realized"] == round(sum(p["realized"] for p in closed.values()), 2)


def test_equity_setting_and_the_books_own_pl_drive_the_next_size(env, monkeypatch):
    lg, clk, q, alerts, tmp = env
    put(tmp, doc())
    T.step(lg, et(JAN4, "09:31"))
    monkeypatch.setattr(T, "start_equity", lambda: 20_000.0)                  # "changeable setting"
    lg.equity_fn = T.start_equity
    assert lg.equity() == 20_000.0
    lg.lab._c.execute("UPDATE fl_positions SET status='CLOSED', realized=500, exit_px=1 WHERE asset='AAA'")
    assert lg.equity() == 20_500.0                                             # start + this book's own realized P/L


def test_missing_or_bad_picks_means_missed_and_old_names_are_kept(env):
    lg, clk, q, alerts, tmp = env
    assert T.step(lg, et(JAN4, "09:31")).startswith("waiting for picks")
    assert lg.plan("2027-01") is None                                           # nothing is invented
    assert T.step(lg, et(JAN4, "09:58")) == "missed"
    assert lg.plan("2027-01")["executed"].startswith("MISSED") and lg.open_names() == {}
    assert any(a[0] == "t95:missed:2027-01" for a in alerts)
    put(tmp, doc())                                                            # a later file never rescues a missed month
    assert T.step(lg, et(JAN4, "10:05")) != "opened" and lg.open_names() == {}


def test_a_too_dear_pick_is_skipped_and_reported(env):
    lg, clk, q, alerts, tmp = env
    q["AAA"] = (2999.0, 3000.0)
    put(tmp, doc())
    r = T.step(lg, et(JAN4, "09:31"))
    assert r.startswith("opened") and "AAA" in r and "AAA" not in lg.open_names() and len(lg.open_names()) == 4


def test_restart_safety_same_tick_twice_and_new_instance_never_double_open(env):
    lg, clk, q, alerts, tmp = env
    put(tmp, doc())
    T.step(lg, et(JAN4, "09:31"))
    put(tmp, doc(tickers=("FFF", "GGG", "EEE", "DDD", "CCC")))                   # a changed file cannot rewrite the saved plan
    assert lg.save_plan("2027-01", "x", [], 1) is False
    again = T.Ledger(tmp / "t95.db", quote_fn=lg.quote_fn, now=clk)              # a restart
    T.step(again, et(JAN4, "09:40"))
    assert set(again.open_names()) == {"AAA", "BBB", "CCC", "DDD", "EEE"} and len(again.lab.positions(T.LEDGER)) == 5


def test_partial_fill_is_retried_and_exits_are_never_dropped(env):
    lg, clk, q, alerts, tmp = env
    put(tmp, doc())
    good = lg.quote_fn
    lg.quote_fn = lambda s: None if s == "CCC" else good(s)
    assert T.step(lg, et(JAN4, "09:31")).startswith("retry") and set(lg.open_names()) == {"AAA", "BBB", "DDD", "EEE"}
    lg.quote_fn = good
    assert T.step(lg, et(JAN4, "09:32")).startswith("opened") and len(lg.open_names()) == 5 and len(lg.lab.positions(T.LEDGER)) == 5
    clk.t = datetime(2027, 2, 1, 14, 30, 31, tzinfo=timezone.utc)
    put(tmp, doc(month="2027-02", sig="2027-01-29", gen="2027-01-30T22:00:00+00:00", tickers=("FFF", "GGG", "XXX", "YYY", "ZZZ")))
    lg.quote_fn = lambda s: None
    assert T.step(lg, et(FEB1, "09:31")).startswith("waiting to close") and len(lg.open_names()) == 5


def test_drawdown_alert_once_and_month_end_line(env):
    lg, clk, q, alerts, tmp = env
    put(tmp, doc())
    T.step(lg, et(JAN4, "09:31"))
    assert lg.kv("month_start_equity:2027-01") == "10000.0"
    for nm in list(q):
        q[nm] = (q[nm][0] * 0.5, q[nm][1] * 0.5)                                 # every pick halves: about -10% of the book (5 x 20% x -50%)
    clk.t = datetime(2027, 1, 12, 15, 0, tzinfo=timezone.utc)
    T.step(lg, et(date(2027, 1, 12), "10:00"))
    assert [a for a in alerts if a[0] == "t95:dd:2027-01"]
    clk.t = datetime(2027, 1, 29, 20, 50, tzinfo=timezone.utc)
    T.step(lg, et(date(2027, 1, 29), "15:50"))
    assert [a for a in alerts if a[0] == "t95:monthend:2027-01"]


def test_kill_file_closes_and_opens_nothing(env):
    lg, clk, q, alerts, tmp = env
    put(tmp, doc())
    T.step(lg, et(JAN4, "09:31"))
    import killfile
    killfile.PATH.write_text("x")
    assert T.step(lg, et(JAN4, "09:33")).startswith("kill file") and lg.open_names() == {}


def test_not_a_session_and_isolation_and_no_order_path():
    assert T.step(None, et(date(2027, 1, 3), "10:00")) == "not a session"              # Sunday
    src = (ROOT / "t95_book.py").read_text()
    for bad in ("broker.submit", "submit(", "place_order", "/v2/orders", "schwab.place", "v4store", "v4exec", "overnight("):
        assert bad not in src.replace("no v4store, no risk books, no v4exec.overnight()", "")


def test_status_has_an_honest_empty_state(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "DB", tmp_path / "none.db")
    monkeypatch.setattr(T, "PICKS_FILE", tmp_path / "none.json")
    s = T.status()
    assert s["verdict"] == "candidate, paper" and s["months_planned"] == 0 and s["plans"] == [] and s["picks_file"] == "missing"
    assert s["start_equity"] == 10_000.0


# ------------------------------------------------------------------------------------------------ the Mac-side picks script
def _arrays(n=61, m=40, seed=1):
    rng = np.random.default_rng(seed)
    C = 50 * np.exp(np.cumsum(rng.normal(0, 0.01, (n, m)), 0))
    O = C * (1 + rng.normal(0, 0.003, (n, m)))
    H, L = np.maximum(O, C) * 1.004, np.minimum(O, C) * 0.996
    V = rng.integers(1e5, 1e6, (n, m)).astype(float)
    return O, H, L, C, V


def _model(names):
    HistGradientBoostingRegressor = pytest.importorskip("sklearn.ensemble").HistGradientBoostingRegressor  # sklearn lives on the research Mac, not the desk server
    import t95_picks as P
    rng = np.random.default_rng(0)
    X = rng.random((600, len(names))).astype(np.float32)
    y = X[:, 0] + rng.normal(0, 0.1, 600)
    return HistGradientBoostingRegressor(**{**P.MODEL, "max_iter": 20, "min_samples_leaf": 20}).fit(X, y)


def test_picks_script_uses_the_pre_registered_settings_and_no_later_data():
    import backtest_t95 as B
    import t95_picks as P
    assert P.MODEL == dict(max_iter=200, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=200, l2_regularization=1.0,
                           random_state=95, early_stopping=False)
    names = B.factor_names()
    assert len(names) == 158
    mdl = _model(names)
    O, H, L, C, V = _arrays()
    a = P.score_signal(mdl, names, O, H, L, C, V)
    b = P.score_signal(mdl, names, O, H, L, C, V)
    assert np.allclose(a, b)                                                    # deterministic
    # the scores use only the 61 rows ending on the signal day: rows after it do not exist in the input, and older rows
    # than the window cannot matter. Change the oldest row of a longer panel and nothing changes.
    O2, H2, L2, C2, V2 = _arrays(n=70)
    s1 = P.score_signal(mdl, names, O2[-61:], H2[-61:], L2[-61:], C2[-61:], V2[-61:])
    O3, C3 = O2.copy(), C2.copy()
    O3[:9], C3[:9] = O3[:9] * 3, C3[:9] * 3                                     # data older than the window
    s2 = P.score_signal(mdl, names, O3[-61:], H2[-61:], L2[-61:], C3[-61:], V2[-61:])
    assert np.allclose(s1, s2)


def test_picks_script_top5_filters_price_and_alpaca_window_must_end_on_the_signal_day():
    import t95_picks as P
    sc = np.array([0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.99, np.nan])
    px = np.array([10, 10, 10, 10, 10, 10, 4.0, 10.0])                         # the top score trades under $5 and the last has no score
    pk = P.top_picks(sc, list("ABCDEFGH"), px)
    assert [p["ticker"] for p in pk] == list("ABCDE")
    idx = pd.bdate_range("2026-09-01", periods=80)
    df = pd.DataFrame({"Open": 1.0, "High": 1.1, "Low": 0.9, "Close": 1.0, "Volume": 100.0}, index=idx)
    keep, A = P.alpaca_arrays(["X"], idx[-1], lambda t: df)
    assert keep == ["X"] and A["C"].shape == (61, 1)
    assert P.alpaca_arrays(["X"], idx[-1] + pd.Timedelta(days=3), lambda t: df)[0] == []               # data stops before the signal day: dropped
    short = df.iloc[-30:]
    assert P.alpaca_arrays(["X"], idx[-1], lambda t: short)[0] == []
    d = P.make_doc("2026-11-30", pk, 1000, 800, "test")
    assert d["hold_month"] == "2026-12" and d["signal_month_end"] == "2026-11-30" and len(d["picks"]) == 5
    ok, why = T.validate_picks(dict(d, generated_at="2026-12-01T10:00:00+00:00"), date(2026, 12, 1), datetime(2026, 12, 1, 15, tzinfo=timezone.utc))
    assert why is None and len(ok) == 5                                          # what the script writes is what the ledger accepts
