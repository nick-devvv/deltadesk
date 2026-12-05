"""Mockup v5 panels (home_view.py): read only, honest empty states when the Mac-only files are missing, real rows when present."""
import re

import pytest

import home_view as H

LEDGER = """# Variants tried
| # | Date | Book | Variant | Trades | Exp after costs | PF 95% CI | Verdict |
|---|---|---|---|---|---|---|---|
| 198 | 2026-12-04 | SPY/IEF daily | T90 front-running 60/40 rebalancers | research 2002-2021 | - | - | PREREG 2026-12-04 ([[Research/2026-12-04-t90-prereg]]); trials = 118 |
| 199 | 2026-12-04 | SPY/IEF daily | T90 result | research | +0.015%/day | 1.2 | research PASS 4/4; **sealed PASS 3/3: CANDIDATE FOR PAPER** ([[Research/2026-12-04-t90-result]]); trials = 118 |
| 201 | 2026-12-04 | Kalshi | T91 Kalshi favorites as MAKER, result | 2,630 bets | -4.4%/bet | 0.7 | **FAIL** 2026-12-04; trials = 119 |
| 203 | 2026-12-04 | Kalshi | T92 maker NO on mention markets | research | - | - | PREREG; trials = 120 |
not a table row
"""


def test_parse_ledger_keeps_the_ledgers_own_words_and_trial_numbers():
    rows = H.parse_ledger(LEDGER)
    assert [r["row"] for r in rows] == [198, 199, 201, 203]
    assert [r["word"] for r in rows] == ["PRE-REGISTERED", "CANDIDATE", "FAIL", "PRE-REGISTERED"]
    assert [r["trials"] for r in rows] == [118, 118, 119, 120]
    assert "[[" not in rows[0]["verdict"] and "**" not in rows[1]["verdict"]
    assert rows[2]["result"] == "-4.4%/bet"


def test_research_tests_empty_state_when_the_ledger_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("DESK_LEDGER_MD", str(tmp_path / "nope.md"))
    j = H.research_tests()
    assert j["available"] is False and j["rows"] == [] and "Mac" in j["why"]


def test_research_tests_and_kalshi_status_from_a_ledger_file(monkeypatch, tmp_path):
    f = tmp_path / "l.md"
    f.write_text(LEDGER)
    monkeypatch.setenv("DESK_LEDGER_MD", str(f))
    j = H.research_tests()
    assert j["available"] and j["trials"] == 120 and j["counts"]["FAIL"] == 1
    t = {x["test"]: x for x in H.kalshi_tests(j["rows"])}
    assert set(t) == {"T91", "T92"} and t["T91"]["word"] == "FAIL" and t["T92"]["word"] == "PRE-REGISTERED"


def test_crew_reads_the_last_line_of_each_status_file_and_skips_hidden_files(monkeypatch, tmp_path):
    (tmp_path / "desk.status").write_text("working [at=1]: first\ndone [at=2]: PR 35 merged\n")
    (tmp_path / ".startup-network.status").write_text("report=1\n")
    monkeypatch.setenv("DESK_CREW_DIR", str(tmp_path))
    j = H.crew()
    assert [w["worker"] for w in j["workers"]] == ["desk"]
    assert j["workers"][0]["state"] == "done" and j["workers"][0]["text"] == "PR 35 merged" and j["workers"][0]["at"] == 2


def test_crew_and_kalshi_empty_states(monkeypatch, tmp_path):
    monkeypatch.setenv("DESK_CREW_DIR", str(tmp_path / "none"))
    monkeypatch.setenv("DESK_KALSHI_DIR", str(tmp_path / "none"))
    assert H.crew()["available"] is False and H.kalshi()["available"] is False and H.kalshi()["fills"] == []


def test_kalshi_reads_fills_summary_and_log(monkeypatch, tmp_path):
    (tmp_path / "fills").mkdir()
    (tmp_path / "fills" / "2026-12-04.csv").write_text(
        "ts_et,strategy,ticker,side,price,count,close_et,mark_5m,mark_1h,result\n"
        '"2026-12-04 18:35:08",weather,KXHIGHTBOS-26DEC05-B64.5,no,0.94,2.0,"2026-12-06 01:00:00",0.915,0.915,\n')
    (tmp_path / "summary.csv").write_text("day_et,fills,contracts,settled,settled_pnl,equity_end\n2026-12-04,1,2.0,0,0.0,24.92\n")
    (tmp_path / "paper.log").write_text("17:17:03 INFO REST NO KXHIGHTSEA-26DEC05-B46.5 x1 @ 0.770 [weather] Seattle\n17:20:00 INFO cycle 1\n")
    monkeypatch.setenv("DESK_KALSHI_DIR", str(tmp_path))
    k = H.kalshi()
    assert k["available"] and k["fills"][0]["ticker"].startswith("KXHIGHTBOS") and k["summary"]["equity_end"] == "24.92"
    assert k["orders"][0]["market"] == "KXHIGHTSEA-26DEC05-B46.5" and k["orders"][0]["price"] == 0.77


def test_m1_reads_the_verdict_and_table(monkeypatch, tmp_path):
    f = tmp_path / "m1.md"
    f.write_text("**Verdict: M1 does not help.** x\n\n| etf10_rsi2 (T6 R2) | First run | Corrected |\n|---|---|---|\n| Trades | 1,535 | 1,761 |\n"
                 "| Check 1 | no | no |\n\nPlain read: the CI includes 0.\n")
    monkeypatch.setenv("DESK_M1_VERDICT", str(f))
    j = H.m1()
    assert j["available"] and j["verdict"].startswith("M1 does not help") and j["table"][0] == {"measure": "Trades", "first": "1,535", "corrected": "1,761"}
    assert j["plain"] == "the CI includes 0."


def test_m1_empty_state(monkeypatch, tmp_path):
    monkeypatch.setenv("DESK_M1_VERDICT", str(tmp_path / "none.md"))
    j = H.m1()
    assert j["available"] is False and "Mac" in j["why"]


def test_home_has_no_write_or_order_paths():
    src = open(H.__file__).read()
    assert not re.search(r"broker|place_order|\.write_text|open\([^)]*[\"']w", src.replace("never talks to a broker", ""))


def test_home_endpoint_returns_every_section(monkeypatch, tmp_path):
    for k in ("DESK_LEDGER_MD", "DESK_M1_VERDICT", "DESK_CREW_DIR", "DESK_KALSHI_DIR"):
        monkeypatch.setenv(k, str(tmp_path / "none"))
    import store
    monkeypatch.setattr(store, "DB", tmp_path / "d.db")
    monkeypatch.setattr(store, "_conn", None)
    import v4api
    j = v4api.get("/api/v4/home", {})
    assert {"books", "positions", "alerts", "kalshi", "crew", "label"} <= set(j)
    assert j["crew"]["available"] is False and j["kalshi"]["available"] is False
    assert v4api.get("/api/v4/research-tests", {})["available"] is False
    assert v4api.get("/api/v4/kalshi", {})["tests"] == []
    assert v4api.get("/api/v4/m1", {})["available"] is False
