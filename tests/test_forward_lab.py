"""forward_lab.py: fills from quote snapshots, no look-ahead, idempotent opens, restart safety, cost models, CSV."""
import csv
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import forward_lab as FL  # noqa: E402

T0 = datetime(2026, 12, 7, 15, 0, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def q(bid, ask, at):
    return {"bid": bid, "ask": ask, "t": at.isoformat()}


@pytest.fixture
def lab(tmp_path):
    clk = Clock(T0)
    lb = FL.Lab(tmp_path / "fl.db", now=clk)
    lb.clk = clk
    return lb


def test_fills_at_ask_buy_and_bid_sell_with_costs(lab):
    sig = T0 - timedelta(seconds=5)
    pid, why = lab.open("A1", "L", "SPY", "long", 10, q(99.9, 100.0, T0 - timedelta(seconds=2)), sig)
    assert why is None
    p = lab.positions()[0]
    assert p["entry_px"] == 100.0 and p["entry_fee"] == FL.fee("shares", 100.0, 10)
    lab.clk.t = T0 + timedelta(minutes=5)
    r, why = lab.close("A1", q(101.0, 101.1, lab.clk.t - timedelta(seconds=1)))
    assert why is None and r == round((101.0 - 100.0) * 10 - p["entry_fee"] - FL.fee("shares", 101.0, 10), 4)


def test_short_sells_at_bid_covers_at_ask(lab):
    lab.open("S1", "L", "SPY", "short", 5, q(100.0, 100.2, T0 - timedelta(seconds=1)), T0 - timedelta(seconds=3), cost_model="flat_bps", cost_arg=0)
    lab.clk.t = T0 + timedelta(minutes=1)
    r, _ = lab.close("S1", q(98.8, 99.0, lab.clk.t))
    assert r == round((100.0 - 99.0) * 5, 4)


def test_no_look_ahead_guards(lab):
    sig = T0
    assert lab.open("X", "L", "A", "long", 1, q(1, 1.1, T0 - timedelta(seconds=1)), sig)[1].startswith("quote was taken before the signal")
    assert "future" in lab.open("X", "L", "A", "long", 1, q(1, 1.1, T0 + timedelta(seconds=9)), sig)[1]
    lab.clk.t = T0 + timedelta(seconds=60)
    assert "older than" in lab.open("X", "L", "A", "long", 1, q(1, 1.1, T0 + timedelta(seconds=1)), sig)[1]
    assert lab.positions() == []                                   # nothing was filled by any refusal
    assert "bad quote" in lab.open("X", "L", "A", "long", 1, q(1.2, 1.1, lab.clk.t), sig)[1]


def test_cannot_close_with_a_quote_older_than_the_entry(lab):
    lab.open("C", "L", "A", "long", 1, q(9, 10, T0), T0)
    lab.clk.t = T0 + timedelta(seconds=5)
    assert lab.close("C", q(9, 10, T0 - timedelta(seconds=1)))[1] is not None


def test_idempotent_open_and_single_close(lab):
    assert lab.open("D", "L", "A", "long", 1, q(9, 10, T0), T0)[1] is None
    assert "never opens twice" in lab.open("D", "L", "A", "long", 1, q(9, 10, T0), T0)[1]
    lab.clk.t = T0 + timedelta(seconds=30)
    assert lab.close("D", q(11, 12, lab.clk.t))[1] is None
    assert lab.close("D", q(11, 12, lab.clk.t))[1] == "not open"
    assert len(lab.positions()) == 1


def test_restart_keeps_open_position_and_summary(tmp_path):
    clk = Clock(T0)
    a = FL.Lab(tmp_path / "r.db", now=clk)
    a.open("R", "L", "A", "long", 2, q(9, 10, T0), T0)
    b = FL.Lab(tmp_path / "r.db", now=Clock(T0 + timedelta(minutes=2)))        # a new process on the same file
    assert [p["status"] for p in b.positions()] == ["OPEN"]
    assert "never opens twice" in b.open("R", "L", "A", "long", 2, q(9, 10, T0 + timedelta(minutes=2)), T0)[1]
    r, why = b.close("R", q(12, 13, T0 + timedelta(minutes=2)))
    assert why is None and b.summary()["closed"] == 1 and b.summary()["label"].startswith("PAPER")


def test_kalshi_fee_formula_and_binary_settlement(lab):
    assert FL.fee("kalshi_taker", 0.5, 10) == 0.18                      # 0.07 x 10 x 0.25 = 0.175 -> rounds up to 0.18
    assert FL.fee("kalshi_taker", 0.95, 100) == 0.34                    # 0.07 x 100 x 0.0475 = 0.3325 -> 0.34
    assert FL.fee("kalshi_maker", 0.5, 100) == 0.44                     # 0.0175 x 100 x 0.25 = 0.4375 -> 0.44
    assert FL.fee("crypto", 100.0, 1) == 0.25
    pid, _ = lab.open("K1", "kalshi", "FED-DEC", "long", 100, q(0.93, 0.95, T0), T0, cost_model="kalshi_taker", kind="binary")
    r, _ = lab.settle("K1", True)
    assert r == round((1.0 - 0.95) * 100 - 0.34, 4)
    lab.open("K2", "kalshi", "X", "long", 10, q(0.28, 0.30, T0), T0, cost_model="kalshi_taker", kind="binary")
    r2, _ = lab.settle("K2", False)
    assert r2 == round(-0.30 * 10 - FL.fee("kalshi_taker", 0.30, 10), 4)
    assert "buy the NO side" in lab.open("K3", "kalshi", "X", "short", 1, q(0.2, 0.3, T0), T0, kind="binary")[1]
    assert lab.settle("K1", True)[1] == "not an open binary position"


def test_csv_export_and_ledger_filter(lab, tmp_path):
    lab.open("E1", "alpha", "A", "long", 1, q(9, 10, T0), T0)
    lab.open("E2", "beta", "B", "long", 1, q(9, 10, T0), T0)
    n = lab.export_csv(tmp_path / "o.csv", ledger="alpha")
    rows = list(csv.DictReader(open(tmp_path / "o.csv")))
    assert n == 1 and rows[0]["id"] == "E1" and "realized" in rows[0]


def test_module_has_no_network_or_broker_imports():
    src = (ROOT / "forward_lab.py").read_text()
    for bad in ("import requests", "urllib", "import broker", "import schwab", "socket"):
        assert bad not in src
