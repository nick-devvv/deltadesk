"""news_feed.py: the desk's own Alpaca news feed. No network: Alpaca is faked."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import news_feed as NF  # noqa: E402

W = {"AAPL", "NVDA", "GLD"}


def row(h, syms=(), at="2026-12-04T15:01:02Z", **k):
    return {"headline": h, "symbols": list(syms), "created_at": at, "source": "benzinga", "url": "https://x.test/a", **k}


def test_classify_macro_index_watch_low():
    assert NF.classify("Fed holds rates steady, Powell says cuts possible", [], W) == "high"
    assert NF.classify("Futures slip before the CPI report", ["AAPL"], W) == "high"
    assert NF.classify("Some headline", ["QQQ"], W) == "high"
    assert NF.classify("Apple unveils new chip", ["AAPL"], W) == "medium"
    assert NF.classify("Small biotech wins trial", ["XYZQ"], W) == "low"
    assert NF.classify("Feed company expands", [], W) == "low"          # word boundary: "Feed" is not "Fed"


def test_to_item_shape_and_et_time():
    it = NF.to_item(row("Nvidia beats estimates", ["NVDA", "AMD"], summary="  Revenue  up\n 40% "), W)
    assert it["impact"] == "medium" and it["tickers"] == "NVDA AMD" and it["direction"] == "unclear"
    assert it["time"] == "10:01"                          # 15:01 UTC = 10:01 ET in December
    assert it["source"] == "Benzinga via Alpaca" and it["why"] == "Revenue up 40%"


def test_poll_adds_tracks_since_and_errors(monkeypatch):
    NF._state.update(since=None, added=0, polls=0, last_error=None)
    monkeypatch.setattr(NF, "watched", lambda: W)
    got, seen = [], []

    def fake_fetch(since):
        seen.append(since)
        return [row("Old story here", ["AAPL"], at="2026-12-04T14:00:00Z"), row("Newer story here", [], at="2026-12-04T14:05:00Z")], None

    def fake_add(items):
        got.extend(items)
        return [i["headline"] for i in items]

    assert NF.poll(fake_fetch, fake_add) == 2
    assert NF._state["since"] == "2026-12-04T14:05:00Z" and seen == [None]
    NF.poll(fake_fetch, fake_add)
    assert seen[-1] == "2026-12-04T14:05:00Z"            # the next poll asks only for newer headlines
    assert NF.poll(lambda s: ([], "HTTP 403: forbidden"), fake_add) == 0
    assert NF._state["last_error"].startswith("HTTP 403") and NF._state["since"] == "2026-12-04T14:05:00Z"


def test_poll_batches_of_20(monkeypatch):
    NF._state.update(since=None)
    monkeypatch.setattr(NF, "watched", lambda: W)
    calls = []
    NF.poll(lambda s: ([row(f"Story number {i} today", at=f"2026-12-04T14:{i:02d}:00Z") for i in range(45)], None),
            lambda items: calls.append(len(items)) or [])
    assert calls == [20, 20, 5]


def test_start_off_without_keys_and_with_switch(monkeypatch):
    import broker
    NF._state.update(thread=None)
    monkeypatch.setenv("NEWSFEED_OFF", "1")
    assert NF.start() is False
    monkeypatch.delenv("NEWSFEED_OFF")
    monkeypatch.setattr(broker, "configured", lambda: False)
    assert NF.start() is False and NF.status()["running"] is False


def test_fetch_uses_data_host_only(monkeypatch):
    import broker
    calls = []
    monkeypatch.setattr(broker, "configured", lambda: True)
    monkeypatch.setattr(broker, "_req", lambda m, base, path, **k: calls.append((m, base, path)) or ({"news": [row("A b c d e"), row("F g h i j")]}, None))
    rows, err = NF.fetch("2026-12-04T14:00:00Z")
    assert err is None and [r["headline"] for r in rows] == ["F g h i j", "A b c d e"]   # oldest first
    assert calls[0][0] == "GET" and calls[0][1] == broker.DATA and "/v1beta1/news?" in calls[0][2] and "start=2026-12-04" in calls[0][2]
