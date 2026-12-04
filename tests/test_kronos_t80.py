"""tools/kronos_t80.py: the offline Kronos test's plumbing, with a fake model and synthetic QQQ bars (no network, no torch)."""
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import kronos_t80 as K  # noqa: E402


def synth(days=12, seed=1):
    rng = np.random.default_rng(seed)
    rows, px = [], 500.0
    d = date(2026, 3, 2)
    while len({r[0].date() for r in rows}) < days:
        if d.weekday() < 5:
            t = pd.Timestamp(f"{d} 09:30", tz="America/New_York")
            for _ in range(390):
                nxt = px * (1 + rng.normal(0, 4e-4))
                rows.append((t, px, max(px, nxt) + 0.01, min(px, nxt) - 0.01, nxt, 1000))
                px, t = nxt, t + timedelta(minutes=1)
        d += timedelta(days=1)
    return pd.DataFrame(rows, columns=["ts", "o", "h", "l", "c", "v"])


def test_bars5_regular_hours():
    b = K.bars5(synth(2))
    assert len(b) == 2 * 78 and b.index[0].strftime("%H:%M") == "09:30" and b.index[-1].strftime("%H:%M") == "15:55"


def test_forecast_window_lookback_and_no_lookahead(tmp_path, monkeypatch):
    m1 = synth(12)
    import pull_alpaca
    monkeypatch.setattr(pull_alpaca, "load_stock", lambda s, a, b: m1)
    monkeypatch.setattr(K, "OUT", tmp_path)
    monkeypatch.setattr(K, "FCST", tmp_path / "f.csv")
    seen = []

    def fake(x, xt, yt, n):
        seen.append((len(x), xt.iloc[-1], yt.iloc[0]))
        return [float(x["close"].iloc[-1])] * n
    days = sorted({t.date() for t in m1.ts})
    K.forecast(days[-1], days[-1], predict=fake)
    fc = pd.read_csv(tmp_path / "f.csv")
    t = pd.to_datetime(fc.bar_ts, utc=True).dt.tz_convert("America/New_York")
    assert (t + timedelta(minutes=5)).dt.strftime("%H:%M").min() == "09:50"
    assert (t + timedelta(minutes=5)).dt.strftime("%H:%M").max() == "15:40"
    assert all(n == K.LOOKBACK for n, _, _ in seen)
    assert all(y - x == timedelta(minutes=5) for _, x, y in seen)     # first target is the next bar: nothing from the future
    K.forecast(days[-1], days[-1], predict=lambda *a: (_ for _ in ()).throw(AssertionError("re-forecast")))   # resumable


def test_score_perfect_and_random_models():
    m1 = synth(12, seed=3)
    b5 = K.bars5(m1)
    rows = []
    for i in range(K.LOOKBACK, len(b5) - 3):
        t = b5.index[i]
        end = (t + timedelta(minutes=5)).strftime("%H:%M")
        if not ("09:50" <= end <= "15:40"):
            continue
        fut = b5["c"].iloc[i + 1:i + 4].tolist()
        rows.append(dict(bar_ts=str(t), base=b5["c"].iloc[i], last_chg=b5["c"].iloc[i] - b5["c"].iloc[i - 1],
                         pred1=fut[0], pred2=fut[1], pred3=fut[2]))
    good = K.score(pd.DataFrame(rows), m1)
    assert good["hit_rate"] > 0.95 and good["mae_kronos"] < good["mae_nochange"] and good["net_bp"] > good["random_p90_bp"]
    bad = pd.DataFrame(rows).assign(pred3=lambda f: f.base * (1 + np.random.default_rng(9).normal(0, 1e-3, len(f))))
    r = K.score(bad, m1)
    assert 0.35 < r["hit_rate"] < 0.65 and r["pass"] is False
