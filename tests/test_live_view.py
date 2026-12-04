"""live_view.py: the Live page's data. Real numbers only; honest empties; no MACD/EMA; no order path."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import live_view as L  # noqa: E402

PREP = {"prev_close_adj": 600.0, "sigma": {c: 0.001 * (i + 1) for i, c in enumerate(L.CHECKS)}}


def test_band_points_use_the_traded_rule_formula():
    import nb_shares
    pts, why = L.band_points(PREP, 601.0, "2026-12-08")
    assert why is None and len(pts) == 12 and pts[0]["check"] == "10:00"
    up, lo = nb_shares.band(PREP["sigma"]["10:00"], 601.0, 600.0)
    assert pts[0]["upper"] == round(up, 4) and pts[0]["lower"] == round(lo, 4)      # same as nb_shares.band
    assert all(p["lower"] < p["upper"] for p in pts)
    assert pts[0]["t"].startswith("2026-12-08T10:00")


def test_band_points_empty_states_are_honest():
    p0, w0 = L.band_points(None, 601.0, "2026-12-08")
    assert p0 is None and "not ready" in w0
    pts, why = L.band_points(PREP, None, "2026-12-08")
    assert pts is None and "09:30 open" in why


def test_triggers_only_where_the_rule_acted():
    decs = [{"id": "nbs_spy_ls:2026-12-08:10:00", "ts": "2026-12-08T10:00:20", "kind": "check", "decision": "BUY",
             "data": {"actions": ["buy"], "price": 601.5, "upper": 601.2, "lower": 598.9}},
            {"id": "nbs_spy_ls:2026-12-08:10:30", "ts": "2026-12-08T10:30:20", "kind": "check", "decision": "NO SIGNAL", "data": {"actions": []}}]
    pos = [{"entry_t": "2026-12-08T10:00:40", "entry_px": 601.6, "side": "long", "qty": 4, "exit_t": None, "exit_px": None}]
    trig, fills = L.triggers(decs, pos)
    assert len(trig) == 1 and trig[0]["check"] == "10:00" and trig[0]["price"] == 601.5
    assert fills[0]["px"] == 601.6


def test_ladder_joins_calls_and_puts_on_one_row():
    calls = [{"strike": 600, "bid": 2.3, "ask": 2.35}, {"strike": 601, "bid": 1.7, "ask": 1.78}]
    puts = [{"strike": 600, "bid": 1.4, "ask": 1.5}, {"strike": 602, "bid": 2.4, "ask": 2.5}]
    rows = L.merge_ladder(calls, puts, 600.4)
    assert [r["strike"] for r in rows] == [600, 601, 602]
    assert rows[0]["call"]["ask"] == 2.35 and rows[0]["put"]["bid"] == 1.4 and rows[0]["atm"]
    assert rows[1]["put"] is None and rows[2]["call"] is None
    assert L.merge_ladder([], [], 600) == []


def test_empty_tape_states(monkeypatch):
    import broker
    monkeypatch.setattr(broker, "configured", lambda: False)
    t = L.tape("SPY")
    assert t["rows"] == [] and "keys" in t["why"]
    monkeypatch.setattr(broker, "configured", lambda: True)
    monkeypatch.setattr(broker, "recent_trades", lambda s, n: (None, "market closed"))
    assert L.tape("SPY")["rows"] == [] and "market closed" in L.tape("SPY")["why"]


def test_tick_rule_exact():
    newest_first = [{"t": 4, "p": 10.2, "s": 1}, {"t": 3, "p": 10.2, "s": 1}, {"t": 2, "p": 10.0, "s": 1}, {"t": 1, "p": 10.1, "s": 1}]
    out = L.classify_ticks(newest_first)
    assert [r["dir"] for r in out] == ["up", "up", "down", "flat"]          # oldest has nothing before it; 10.1->10.0 down; ->10.2 up; same stays up


def test_pl_curve_steps_and_open_marks():
    pos = [{"status": "CLOSED", "exit_t": "2026-12-08T10:10:00", "realized": 5.0},
           {"status": "CLOSED", "exit_t": "2026-12-08T11:00:00", "realized": -2.0},
           {"status": "CLOSED", "exit_t": "2026-12-07T11:00:00", "realized": 99.0},          # another day: ignored
           {"status": "OPEN", "plan": {"mtm": 1.5}}]
    c = L.pl_curve(pos, "2026-12-08", "2026-12-08T11:30:00")
    assert [p["pl"] for p in c["points"]] == [5.0, 3.0, 4.5] and c["realized"] == 3.0 and c["open"] == 1.5 and c["total"] == 4.5
    e = L.pl_curve([], "2026-12-08", "2026-12-08T11:30:00")
    assert e["points"] == [] and e["total"] is None                             # nothing fake


def test_equity_is_a_3k_account_over_the_rules_only():
    assert L.equity({"ledgers": [{"ledger": "other", "net": 5}]}) is None and L.equity({}) is None
    t = {"start": "2026-11-13", "ledgers": [{"ledger": "nbs_spy_ls", "net": 50.0, "open_mark": 5.0, "today": 4.0},
                                              {"ledger": "etf10_rsi2", "net": -10.0, "open_mark": None, "today": 0.0},
                                              {"ledger": "retired_thing", "net": 9999.0, "open_mark": 9999.0, "today": 9999.0}]}
    e = L.equity(t)
    assert e["equity"] == 3045.0 and e["accounts"] == 2 and e["open_pl"] == 5.0 and e["today"] == 4.0   # retired ledgers never count
    assert L.equity(t, 5000.0)["equity"] == 5045.0


def test_no_indicators_or_order_path_in_live_module():
    src = (ROOT / "live_view.py").read_text().lower()
    for bad in ("ema9", "ema21", "macd(", "place_order", "/v2/orders", "submit("):
        assert bad not in src


def test_schedule_uses_the_rules_constants_and_todays_events(tmp_path, monkeypatch):
    import json
    import core
    import nb_shares
    f = tmp_path / "events.json"
    monkeypatch.setattr(core, "EVENTS_FILE", f)
    f.write_text(json.dumps({"date": "2026-12-08", "events": [{"time": "14:00", "name": "FOMC minutes"}]}))
    s = L.schedule("2026-12-08")
    assert s["first_check"] == nb_shares.CHECKS[0] == "10:00" and s["flat"] == nb_shares.FLAT and s["events"][0]["name"] == "FOMC minutes"
    assert L.schedule("2026-12-09")["events"] == []                      # another day's file is not today's events
    f.unlink()
    assert L.schedule("2026-12-08")["events"] == []
