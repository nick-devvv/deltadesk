"""Chart delay fixes (2026-12-04): the fallback bars come from Alpaca IEX (real time) before Yahoo, and the chart badge
says WHY Schwab isn't connected. No network: Alpaca, Yahoo and Schwab are faked."""
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import broker  # noqa: E402
import chartfeed  # noqa: E402
import marketdata  # noqa: E402


def _rows(n=3):
    return {"bars": [{"t": f"2026-12-04T15:{30 + i}:00Z", "o": 600 + i, "h": 601 + i, "l": 599 + i, "c": 600.5 + i, "v": 1000 + i}
                     for i in range(n)]}


def test_broker_bars_1m_frame_in_et_and_data_host_only(monkeypatch):
    calls = []
    monkeypatch.setattr(broker, "_req", lambda m, base, path, **k: calls.append((m, base, path)) or (_rows(), None))
    df, err = broker.bars_1m("spy")
    assert err is None and list(df.columns) == ["Open", "High", "Low", "Close", "Volume"] and len(df) == 3
    assert str(df.index.tz) == "America/New_York" and df.index[0].strftime("%H:%M") == "10:30"   # 15:30Z = 10:30 ET
    assert calls[0][1] == broker.DATA and "/v2/stocks/SPY/bars?" in calls[0][2] and "feed=iex" in calls[0][2]


def test_broker_bars_1m_error_and_empty(monkeypatch):
    monkeypatch.setattr(broker, "_req", lambda *a, **k: (None, "HTTP 403: forbidden"))
    assert broker.bars_1m("SPY") == (None, "HTTP 403: forbidden")
    monkeypatch.setattr(broker, "_req", lambda *a, **k: ({"bars": []}, None))
    assert broker.bars_1m("SPY")[0] is None


def test_fallback_prefers_alpaca_then_yahoo(monkeypatch):
    good = pd.DataFrame({"Open": [1.0], "High": [2.0], "Low": [0.5], "Close": [1.5], "Volume": [10.0]},
                        index=pd.DatetimeIndex([pd.Timestamp("2026-12-04 10:30", tz="America/New_York")]))
    monkeypatch.setattr(broker, "configured", lambda: True)
    monkeypatch.setattr(broker, "bars_1m", lambda t, days=5: (good, None))
    assert marketdata.Fallback().bars_1m("SPY") is good
    # Alpaca down -> Yahoo path is used (faked here)
    import chartdata
    yahoo = good.tz_convert("UTC")
    monkeypatch.setattr(broker, "bars_1m", lambda t, days=5: (None, "HTTP 500"))
    monkeypatch.setattr(chartdata, "_dl", lambda *a, **k: yahoo)
    out = marketdata.Fallback().bars_1m("SPY")
    assert out is not None and str(out.index.tz) == "America/New_York"
    # no Alpaca keys at all -> Yahoo only
    monkeypatch.setattr(broker, "configured", lambda: False)
    monkeypatch.setattr(broker, "bars_1m", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not call Alpaca")))
    assert marketdata.Fallback().bars_1m("SPY") is not None


def test_feed_status_names_the_schwab_problem(monkeypatch):
    import schwab
    monkeypatch.setattr(marketdata, "provider", lambda: marketdata.Fallback())
    monkeypatch.setattr(marketdata, "status", lambda: {"schwab": {}, "mode": "offline"})
    monkeypatch.setattr(schwab, "status", lambda verify=True: {"state": "expired", "why": "Schwab's 7-day login ran out",
                                                               "action": "press Reconnect Schwab and log in again"})
    out = chartfeed.feed_status("SPY", {}, None, "OPEN", 5)
    assert out["state"] == "delayed" and out["schwab_state"] == "expired"
    assert "7-day login ran out" in out["why"] and "Reconnect Schwab" in out["why"] and ". ." not in out["why"]
    monkeypatch.setattr(schwab, "status", lambda verify=True: {"state": "disconnected", "why": "no login", "action": None})
    assert "disconnected" in chartfeed.feed_status("SPY", {}, None, "OPEN", 5)["why"]
