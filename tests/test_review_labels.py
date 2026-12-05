"""review_labels.py: loss sort priority, scorecard lights, append-only labels, restart safety, no look-ahead into features."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import review_labels as R  # noqa: E402
import store  # noqa: E402


def pos(i="nbs_spy_ls:SPY:1", realized=-5.0, **kw):
    d = {"id": i, "ledger": "nbs_spy_ls", "status": "CLOSED", "kind": "shares", "ticker": "SPY", "side": "long", "direction": "long",
         "qty": 4, "entry_px": 600.0, "signal_t": "2026-12-08T10:00:00-05:00", "entry_t": "2026-12-08T10:00:20-05:00",
         "quote_t": "2026-12-08T10:00:15-05:00", "exit_t": "2026-12-08T15:59:00-05:00", "exit_reason": "stop", "realized": realized,
         "fees": 0.1, "r_mult": -0.5, "version": "v1", "plan": {"stop": 598.0, "mtm": 3.0, "pending_exit": {"x": 1}, "sigma": 0.004}}
    d.update(kw)
    return d


RNG = {"nbs_spy_ls": {"features": {"sigma": [0.001, 0.01]}, "worst_trade_usd": 30.0, "mean_ret_lo": -0.001, "mean_ret_hi": 0.004}}


def test_win_flat_void_have_no_loss_class():
    assert R.label_trade(pos(realized=5.0), RNG)["loss_class"] is None and R.label_trade(pos(realized=5.0), RNG)["win"] == 1
    assert R.label_trade(pos(realized=0.0), RNG)["outcome"] == "FLAT"
    v = R.label_trade(pos(status="VOID"), RNG)
    assert v["outcome"] == "VOID" and v["win"] is None and v["ret"] is None


def test_loss_class_priority_and_needs_range():
    assert R.label_trade(pos(), RNG)["loss_class"] == "BAD_LUCK"
    late = R.label_trade(pos(entry_t="2026-12-08T10:05:00-05:00", quote_t="2026-12-08T10:04:55-05:00"), RNG)   # 300 s after the signal, fresh quote
    assert late["loss_class"] == "EXECUTION_ERROR" and late["exec_flags"] == ["LATE_FILL"]
    assert "STALE_QUOTE" in R.label_trade(pos(quote_t="2026-12-08T09:59:00-05:00"), RNG)["exec_flags"]
    off = R.label_trade(pos(exit_reason="closed by the overnight handler"), RNG)
    assert off["loss_class"] == "EXECUTION_ERROR" and "EXIT_OFF_RULE" in off["exec_flags"]
    outside = R.label_trade(pos(plan={"sigma": 0.05}), RNG)
    assert outside["loss_class"] == "OUTSIDE_TESTED_RANGE" and outside["range_flags"] == ["sigma"]
    assert R.label_trade(pos(realized=-40.0), RNG)["loss_class"] == "OUTSIDE_TESTED_RANGE"     # worse than the backtest's worst
    assert R.label_trade(pos(), {})["loss_class"] == "NEEDS_RANGE"                              # never guessed
    assert R.label_trade(pos(late=1, entry_t="2026-12-08T10:05:00-05:00"), {})["loss_class"] == "EXECUTION_ERROR"


def test_features_are_numbers_only_without_marks():
    f = R.features(pos())
    assert f == {"stop": 598.0, "sigma": 0.004}                                      # mtm / pending_exit (later data) left out


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "desk.db")
    monkeypatch.setattr(store, "_conn", None)
    monkeypatch.setitem(R._ready, "db", None)
    yield


def test_sync_is_idempotent_append_only_and_open_positions_wait(db):
    ps = [pos("a"), pos("b", realized=7.0), pos("c", status="OPEN", realized=0.0)]
    assert R.sync(ps, RNG) == 2 and R.sync(ps, RNG) == 0                              # restart safe
    assert {r["trade_id"] for r in R.latest_all()} == {"a", "b"}
    ps[0]["realized"] = 999.0                                                         # later edits of a position don't rewrite its label
    R.sync(ps, RNG)
    assert R.latest("a")["realized_usd"] == -5.0


def test_supersede_adds_a_row_never_edits(db):
    R.sync([pos("a")], RNG)
    first = R.latest("a")
    new = R.supersede("a", override_class="BAD_LUCK", note="checked: stop was hit by the gap")
    assert new["supersedes"] == first["row_id"] and new["row_id"] > first["row_id"] and new["override_class"] == "BAD_LUCK"
    assert len(store.q("SELECT * FROM review_labels WHERE trade_id='a'")) == 2
    assert [r["row_id"] for r in R.latest_all()] == [new["row_id"]]
    assert R.supersede("zzz") is None


def test_scorecard_lights_at_the_boundaries():
    def rows(n, mean):
        return [{"ledger": "nbs_spy_ls", "outcome": "WIN" if mean > 0 else "LOSS", "ret": mean} for _ in range(n)]
    assert R.scorecard_row("nbs_spy_ls", rows(19, 0.001), RNG)["light"] == "TOO EARLY"
    assert R.scorecard_row("nbs_spy_ls", rows(20, 0.001), RNG)["light"] == "INSIDE"
    assert R.scorecard_row("nbs_spy_ls", rows(20, 0.02), RNG)["light"] == "WATCH"
    assert R.scorecard_row("nbs_spy_ls", rows(20, 0.001), {})["light"] == "NO RANGE"
    e = R.scorecard_row("nbs_spy_ls", [], RNG)
    assert e["trades"] == 0 and e["win_rate"] is None and e["mean_ret"] is None
    void = [{"ledger": "nbs_spy_ls", "outcome": "VOID", "ret": None}] * 30
    assert R.scorecard_row("nbs_spy_ls", void, RNG)["trades"] == 0                    # VOID never counts


def test_view_runs_on_an_empty_desk(db):
    v = R.view()
    assert v["trades"] == 0 and v["journal"] == [] and len(v["scorecard"]) == 5 and all(s["light"] == "TOO EARLY" for s in v["scorecard"])


def test_annotate_validates_and_never_edits_the_code_row(db):
    R.sync([pos("a")], RNG)
    assert R.annotate("a", None, "NOT_A_CLASS")["error"].startswith("override_class")
    assert R.annotate("a", None, None)["error"] == "nothing to save"
    assert R.annotate("zzz", "hi", None)["error"] == "no label for that trade yet"
    r = R.annotate("a", "x" * 900, "EXECUTION_ERROR")
    assert r["override_class"] == "EXECUTION_ERROR" and len(r["note"]) == 500 and r["loss_class"] == "BAD_LUCK"   # the code's class stays
    old = store.q("SELECT override_class FROM review_labels WHERE trade_id='a' ORDER BY row_id")
    assert [x["override_class"] for x in old] == [None, "EXECUTION_ERROR"]


def test_export_csv_has_one_row_per_trade(db, tmp_path):
    R.sync([pos("a"), pos("b", realized=3.0)], RNG)
    R.annotate("a", "note", None)
    n = R.export_csv(tmp_path / "l.csv")
    lines = (tmp_path / "l.csv").read_text().strip().splitlines()
    assert n == 2 and len(lines) == 3 and lines[0].startswith("trade_id,")
