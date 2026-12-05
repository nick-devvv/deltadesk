"""2026-12-05: the shared Schwab budget. The chart gets its own priority and is served ahead of chains, scanner quotes and research;
waiting time is measured; chains are polled less often; a streamed chart ticker is not polled by REST."""
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import schwab  # noqa: E402


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(schwab, "_calls", [])
    monkeypatch.setattr(schwab, "RATE_PER_MIN", 10)
    monkeypatch.setattr(schwab, "STATS", {"calls": 0, "waited_s": 0.0, "http_errors": 0})
    monkeypatch.setattr(schwab, "PRIORITY_STATS", {"risk": 0, "chart": 0, "normal": 0, "research": 0, "research_waits": 0})
    monkeypatch.setattr(schwab, "WAITED_BY_PRIORITY", {k: 0.0 for k in schwab.PRIORITY_ORDER})
    monkeypatch.setattr(schwab, "_waiting", {k: 0 for k in schwab.PRIORITY_ORDER})


def test_chart_sits_between_risk_and_normal():
    assert schwab.PRIORITY_ORDER == ("risk", "chart", "normal", "research")
    assert schwab.PRIORITY_SHARE["risk"] >= schwab.PRIORITY_SHARE["chart"] > schwab.PRIORITY_SHARE["normal"] > schwab.PRIORITY_SHARE["research"]
    with schwab.priority("chart"):
        assert schwab.current_priority() == "chart"
    assert schwab.current_priority() == "normal"


def test_chart_keeps_budget_when_normal_has_used_its_share(fresh, monkeypatch):
    monkeypatch.setattr(schwab, "RATE_PER_MIN", 100)
    monkeypatch.setattr(schwab.time, "sleep", lambda s: (_ for _ in ()).throw(TimeoutError()))
    for _ in range(90):
        schwab._throttle()                                  # normal: 90% of 100
    with pytest.raises(TimeoutError):
        schwab._throttle()                                  # the 91st normal call would wait
    with schwab.priority("chart"):
        schwab._throttle()                                  # the chart still gets a slot at once (95%)
    assert len(schwab._calls) == 91 and schwab.PRIORITY_STATS["chart"] == 1


def test_a_waiting_chart_call_is_served_before_a_waiting_normal_one(fresh, monkeypatch):
    """Both wait for the same freed slot; the chart call must win even though the normal call started waiting first."""
    now = [1000.0]
    monkeypatch.setattr(schwab.time, "time", lambda: now[0])
    schwab._calls.extend([now[0] - 59.0] * 10)               # budget full, the oldest calls age out in about 1 s
    order = []
    gate = threading.Event()

    real_sleep = time.sleep

    def sleeper(s):                                          # a fake clock: every sleep advances time, so waiters re-check
        gate.wait(0.5)
        now[0] += 0.4
        real_sleep(0.01)
    monkeypatch.setattr(schwab.time, "sleep", sleeper)

    def call(level):
        with schwab.priority(level):
            schwab._throttle()
            order.append(level)
    t1 = threading.Thread(target=call, args=("normal",))
    t1.start()
    deadline = time.time() + 5
    while schwab._waiting["normal"] < 1 and time.time() < deadline:
        time.sleep(0.01)
    t2 = threading.Thread(target=call, args=("chart",))
    t2.start()
    while schwab._waiting["chart"] < 1 and time.time() < deadline:
        time.sleep(0.01)
    gate.set()
    t1.join(10), t2.join(10)
    assert order == ["chart", "normal"], order
    assert schwab._waiting == {k: 0 for k in schwab.PRIORITY_ORDER}


def test_waiting_time_is_measured_not_estimated(fresh, monkeypatch):
    """Old code added the whole computed wait on every 5 s nap, so a 30 s wait was reported as up to 6x longer."""
    now = [1000.0]
    monkeypatch.setattr(schwab.time, "time", lambda: now[0])
    monkeypatch.setattr(schwab.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    schwab._calls.extend([now[0] - 30.0] * 10)               # the first slot frees in 30 s
    schwab._throttle()
    waited = schwab.STATS["waited_s"]
    assert 30 <= waited < 36, waited
    assert schwab.WAITED_BY_PRIORITY["normal"] == waited
    assert schwab.budget_stats()["waited_by_priority_s"]["normal"] == round(waited, 1)


def test_calls_are_counted_by_endpoint_and_level(fresh, monkeypatch):
    monkeypatch.setattr(schwab, "_access", lambda: "tok")

    class R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"{}"
    monkeypatch.setattr(schwab, "_urlopen", lambda req, timeout=0: R())
    monkeypatch.setattr(schwab, "_record", lambda *a, **k: None)
    with schwab.priority("chart"):
        schwab._get("/marketdata/v1/pricehistory", {"symbol": "SPY"})
    with schwab.priority("research"):
        schwab._get("/marketdata/v1/chains", {"symbol": "SPY"})
    schwab._get("/marketdata/v1/quotes", {"symbols": "SPY"})
    b = schwab.budget_stats()["by_endpoint"]
    assert b == {"pricehistory": {"chart": 1}, "chains": {"research": 1}, "quotes": {"normal": 1}}


def test_chart_build_runs_at_chart_priority(monkeypatch):
    import chartfeed
    import engine
    seen = []
    monkeypatch.setattr(engine, "snapshot", lambda t: (seen.append(schwab.current_priority()), {"m1": None, "meta": {"error": "x"}})[1])
    monkeypatch.setattr(chartfeed.marketdata, "executable", lambda: False)
    chartfeed.build("SPY")
    assert seen == ["chart"] and schwab.current_priority() == "normal"


def test_ladder_cache_is_longer_and_chain_logger_runs_every_two_minutes(monkeypatch):
    import chain_logger
    import engine
    assert engine.LADDER_CACHE_S == 30 and chain_logger.LOG_EVERY_MIN == 2
    import core
    monkeypatch.setattr(chain_logger.marketdata, "executable", lambda: True)
    monkeypatch.setattr(chain_logger, "_rows_in", lambda d: 0)
    monkeypatch.setattr(chain_logger, "dir_mb", lambda: 0)
    odd = core.now_et().replace(year=2026, month=11, day=4, hour=10, minute=1, second=5)          # a Wednesday, odd minute
    assert chain_logger.step(odd) == 0 and chain_logger._state["last_minute"] != odd.strftime("%Y-%m-%d %H:%M")


def test_streamed_ticker_is_not_polled_by_rest_more_than_every_two_minutes(monkeypatch):
    import marketdata
    import pandas as pd
    import schwab_stream
    assert marketdata.STREAM_QUIET_REST_S == 120
    monkeypatch.setattr(marketdata, "_provider", None)
    monkeypatch.setitem(schwab_stream._state, "subscribed_eq", {"ZZZ"})

    class P:
        streaming = True
    marketdata._bars.pop("ZZZ", None)
    marketdata._rest_at["ZZZ"] = time.time() - 60
    assert marketdata._needs_rest("ZZZ", P()) is False        # carried, quiet, checked 60 s ago: no REST call
