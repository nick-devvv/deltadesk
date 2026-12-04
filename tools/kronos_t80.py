#!/usr/bin/env python3
"""tools/kronos_t80.py - T80: an offline, pre-registered test of Kronos-mini on QQQ 5-minute bars it never saw.

Pre-registration: TradingVault Research/2026-12-04-t80-prereg.md (written before any run). Research only: never trades.
Runs on Chart's computer (chart-box), NOT the desk server: Kronos needs CPU and memory the 2 GB server doesn't have.

  python3 tools/kronos_t80.py forecast --from 2026-01-02 --to 2026-11-30     # slow (hours), resumable
  python3 tools/kronos_t80.py score                                           # prints the verdict JSON

Inputs: QQQ 1-minute bars pulled by tools/pull_alpaca.py (data/alpaca/stocks/QQQ). Kronos as kronos_shadow.py sets it up
(~/Kronos at 67b630e, NeoQuasar/Kronos-mini + Kronos-Tokenizer-2k, 8 samples, CPU), through kronos_shadow.load_predictor.

Rules (frozen):
  * 5-minute regular-hours bars built from the 1-minute bars. A forecast at each completed 5-minute bar from 09:50 to
    15:40 ET, from the last 400 bars (several sessions), for the close 1, 2 and 3 bars ahead (5/10/15 minutes).
  * Baselines: no-change (last close) and momentum (last close + h/5 x the last bar's change).
  * Trade test (15 minutes): when |forecast - last close| / last close >= 2 bp, take QQQ shares in the forecast's
    direction at the next 1-minute bar's open and exit at the close of the 1-minute bar 15 minutes later.
    Costs per side: half-spread $0.005/share + 0.15 bp of notional (T32 model); 2x check doubles both.
  * Pass (all four): (1) 15-min direction hit rate > 50% and its 95% day-bootstrap CI above 50%; (2) 15-min MAE below
    BOTH baselines, with the 95% day-bootstrap CI of MAE(kronos)/MAE(no-change) below 1; (3) trade test mean net > 0,
    95% day-bootstrap CI above 0, and above the 90th percentile of 1,000 random-direction versions; (4) mean net > 0 in
    at least 2 of 3 periods (Jan-Apr, May-Aug, Sep-Nov 2026).
"""
import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tools"))

OUT = HERE / "data" / "t80"
FCST = OUT / "forecasts.csv"
LOOKBACK, HORIZONS, MIN_BP = 400, (1, 2, 3), 2.0
HS, FEE = 0.005, 0.15e-4
FIRST, LAST = "09:50", "15:40"


def bars5(m1):
    """Regular-hours 5-minute OHLCV bars, labeled by their start time (09:30 ... 15:55)."""
    m = m1[(m1["ts"].dt.strftime("%H:%M") >= "09:30") & (m1["ts"].dt.strftime("%H:%M") < "16:00")].set_index("ts")
    agg = m.groupby(m.index.date).apply(lambda d: d.resample("5min").agg(
        {"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"}).dropna())
    return agg.reset_index(level=0, drop=True)


def forecast(a, b, predict=None):
    import pull_alpaca
    m1 = pull_alpaca.load_stock("QQQ", a - timedelta(days=14), b)
    if m1 is None or m1.empty:
        raise SystemExit("no QQQ bars: run tools/pull_alpaca.py stocks --symbols QQQ first")
    b5 = bars5(m1)
    if predict is None:
        import kronos_shadow
        predict = kronos_shadow.load_predictor()
    OUT.mkdir(parents=True, exist_ok=True)
    done = set(pd.read_csv(FCST)["bar_ts"]) if FCST.exists() else set()
    idx = b5.index
    with open(FCST, "a") as f:
        if not done:
            f.write("bar_ts,base,last_chg,pred1,pred2,pred3\n")
        for i, t in enumerate(idx):
            end = (t + timedelta(minutes=5)).strftime("%H:%M")   # t is the bar START; it completes 5 minutes later
            if not (a <= t.date() <= b) or not (FIRST <= end <= LAST) or i < LOOKBACK or str(t) in done:
                continue
            x = b5.iloc[i - LOOKBACK + 1:i + 1]
            xd = x.rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})[["open", "high", "low", "close", "volume"]]
            xt = pd.Series(x.index.tz_localize(None))
            yt = pd.Series([x.index[-1].tz_localize(None) + timedelta(minutes=5 * k) for k in HORIZONS])
            p = predict(xd.reset_index(drop=True), xt, yt, len(HORIZONS))
            f.write(f"{t},{x['c'].iloc[-1]},{x['c'].iloc[-1] - x['c'].iloc[-2]},{p[0]},{p[1]},{p[2]}\n")
            f.flush()


def _boot(vals_by_day, stat, n=2000, seed=80):
    rng = np.random.default_rng(seed)
    days = list(vals_by_day)
    out = []
    for _ in range(n):
        pick = [vals_by_day[days[j]] for j in rng.integers(0, len(days), len(days))]
        out.append(stat(pick))
    return np.percentile(out, [2.5, 97.5])


def score(fc, m1, seed=80):
    """fc: forecasts frame (bar_ts, base, last_chg, pred1..3); m1: QQQ 1-minute bars. Returns the result dict."""
    fc = fc.copy()
    fc["bar_ts"] = pd.to_datetime(fc["bar_ts"], utc=True).dt.tz_convert("America/New_York")
    c1 = m1.set_index("ts")
    o1 = c1["o"]
    close1 = c1["c"]
    rows = []
    for r in fc.itertuples():
        t_end = r.bar_ts + timedelta(minutes=5)              # forecast made at the bar's completion
        act = {}
        for k in HORIZONS:                                   # actual close of the 5-min bar k ahead = 1-min close at t_end+5k-1
            ts = t_end + timedelta(minutes=5 * k - 1)
            act[k] = close1.get(ts, np.nan)
        ent_ts, ex_ts = t_end, t_end + timedelta(minutes=14)
        rows.append(dict(day=r.bar_ts.date(), base=r.base, chg=r.last_chg, p3=r.pred3, a3=act[3],
                         ent=o1.get(ent_ts, np.nan), ex=close1.get(ex_ts, np.nan)))
    d = pd.DataFrame(rows).dropna()
    d["mom3"] = d.base + 3 * d.chg
    d["dir_ok"] = np.sign(d.p3 - d.base) == np.sign(d.a3 - d.base)
    d = d[(d.a3 != d.base) & (d.p3 != d.base)]
    byday = {k: g for k, g in d.groupby("day")}
    hit = d.dir_ok.mean()
    hit_ci = _boot({k: g.dir_ok.values for k, g in byday.items()}, lambda p: np.concatenate(p).mean())
    mae_k, mae_0, mae_m = (abs(d.p3 - d.a3)).mean(), (abs(d.base - d.a3)).mean(), (abs(d.mom3 - d.a3)).mean()
    ratio_ci = _boot({k: (abs(g.p3 - g.a3).values, abs(g.base - g.a3).values) for k, g in byday.items()},
                     lambda p: np.concatenate([x[0] for x in p]).mean() / np.concatenate([x[1] for x in p]).mean())
    tr = d[abs(d.p3 - d.base) / d.base * 1e4 >= MIN_BP].copy()
    side = np.sign(tr.p3 - tr.base)
    gross = side * (tr.ex - tr.ent) / tr.ent
    cost = 2 * (HS / tr.ent + FEE)
    tr["net"], tr["net2"] = gross - cost, gross - 2 * cost
    tbd = {k: g.net.values for k, g in tr.groupby("day")}
    net_ci = _boot(tbd, lambda p: np.concatenate(p).mean()) if len(tbd) else [np.nan, np.nan]
    rng = np.random.default_rng(seed)
    raw = ((tr.ex - tr.ent) / tr.ent).values
    rand = [np.mean(rng.choice([-1, 1], len(raw)) * raw - cost.values) for _ in range(1000)] if len(raw) else [0]
    per = {"Jan-Apr": (1, 4), "May-Aug": (5, 8), "Sep-Nov": (9, 11)}
    mon = pd.to_datetime(tr.day).dt.month
    sub = {k: float(tr.net[(mon >= a) & (mon <= b)].mean() * 1e4) if ((mon >= a) & (mon <= b)).any() else None
           for k, (a, b) in per.items()}
    res = dict(forecasts=len(d), days=len(byday), hit_rate=hit, hit_ci=list(hit_ci), mae_kronos=mae_k, mae_nochange=mae_0,
               mae_momentum=mae_m, mae_ratio_ci=list(ratio_ci), trades=len(tr), net_bp=float(tr.net.mean() * 1e4) if len(tr) else None,
               net_ci_bp=[x * 1e4 for x in net_ci], net2x_bp=float(tr.net2.mean() * 1e4) if len(tr) else None,
               random_p90_bp=float(np.percentile(rand, 90) * 1e4), sub_bp=sub)
    checks = [hit > 0.5 and hit_ci[0] > 0.5,
              mae_k < mae_0 and mae_k < mae_m and ratio_ci[1] < 1,
              bool(len(tr)) and res["net_bp"] > 0 and net_ci[0] > 0 and res["net_bp"] > res["random_p90_bp"],
              sum(1 for v in sub.values() if v is not None and v > 0) >= 2]
    res["checks"], res["pass"] = checks, all(checks)
    return res


def main():
    ap = argparse.ArgumentParser(description="T80: offline Kronos-mini test on unseen QQQ 5-minute bars (research only)")
    ap.add_argument("what", choices=["forecast", "score"])
    ap.add_argument("--from", dest="a", default="2026-01-02")
    ap.add_argument("--to", dest="b", default="2026-11-30")
    a = ap.parse_args()
    d0, d1 = date.fromisoformat(a.a), date.fromisoformat(a.b)
    if a.what == "forecast":
        forecast(d0, d1)
    else:
        import pull_alpaca
        res = score(pd.read_csv(FCST), pull_alpaca.load_stock("QQQ", d0, d1 + timedelta(days=1)))
        (OUT / "t80_result.json").write_text(json.dumps(res, indent=1, default=float))
        print(json.dumps(res, indent=1, default=float))


if __name__ == "__main__":
    main()
