"""Shared helpers for T92/T93: read the public Kalshi series/markets/trades saved by pull_kalshi_series.py, fees, stats."""
import gzip
import json
import math
import os
from math import erf, sqrt

import numpy as np
import pandas as pd

BASE = os.path.expanduser("~/trading/data/kalshi")
STAKE, MAKER_RATE, N_BOOT = 100.0, 0.0175, 10_000


def fee_bearing():
    rows = json.load(open(os.path.join(BASE, "series.json")))["series"]
    return {s["ticker"]: "maker" in (s.get("fee_type") or "") for s in rows}


def series_markets(pred):
    out = []
    for f in sorted(os.listdir(os.path.join(BASE, "markets"))):
        s = f[:-5]
        if pred(s):
            for m in json.load(open(os.path.join(BASE, "markets", f))):
                m["src_series"] = s
                out.append(m)
    ms = pd.DataFrame(out)
    for c in ("close_time", "open_time"):
        ms[c] = pd.to_datetime(ms[c], utc=True, format="ISO8601")
    return ms


def tape(series, ticker):
    """Trades in time order, block trades skipped: arrays of time (UTC ns), yes price, no price."""
    p = os.path.join(BASE, "trades", series, f"{ticker.replace('/', '_')}.json.gz")
    if not os.path.exists(p):
        return None
    with gzip.open(p, "rt") as f:
        tr = [t for t in json.load(f) if not t.get("is_block_trade")]
    if not tr:
        return None
    ts = pd.to_datetime([t["created_time"] for t in tr], utc=True, format="ISO8601")
    y = np.array([float(t["yes_price_dollars"]) for t in tr])
    n = np.array([float(t["no_price_dollars"]) for t in tr])
    o = np.argsort(ts.values, kind="stable")
    return ts[o], y[o], n[o]


def maker_ret(p, won, fee_on, mult=1.0):
    n = max(1, math.floor(STAKE / p))
    f = mult * math.ceil(round(MAKER_RATE * n * p * (1 - p) * 100, 6)) / 100.0 / n if fee_on else 0.0
    return ((1.0 if won else 0.0) - p - f) / (p + f)


def cluster_boot(v, groups, lv, seed):
    g = pd.DataFrame({"v": v, "g": groups}).groupby("g")["v"].agg(["sum", "count"])
    s, c = g["sum"].values, g["count"].values
    idx = np.random.default_rng(seed).integers(0, len(g), size=(N_BOOT, len(g)))
    m = s[idx].sum(1) / c[idx].sum(1)
    a = (1 - lv) / 2
    return float(np.quantile(m, a)), float(np.quantile(m, 1 - a)), float(m.std())


def summarize(b, rnd, window, trials, seed):
    """Standard result block + the 4 research checks or the 3 sealed checks."""
    b = b.sort_values("close_time").reset_index(drop=True)
    v = b["r"].values
    mean = float(v.mean())
    lo, hi, sd = cluster_boot(v, b["event_ticker"].values, 0.95, seed)
    lo90, hi90, _ = cluster_boot(v, b["event_ticker"].values, 0.90, seed)
    tt = mean / sd if sd > 0 else 0.0
    p = 2 * (1 - 0.5 * (1 + erf(abs(tt) / sqrt(2))))
    thirds = [float(x.mean()) for x in np.array_split(v, 3)]
    w, l = v[v > 0], v[v <= 0]
    res = {"bets": int(len(b)), "events": int(b["event_ticker"].nunique()), "first_close": str(b["close_time"].min()),
           "last_close": str(b["close_time"].max()), "win_rate": float(b["won"].mean()), "avg_price": float(b["price"].mean()),
           "avg_win": float(w.mean()) if len(w) else None, "avg_loss": float(l.mean()) if len(l) else None,
           "profit_factor": float(w.sum() / -l.sum()) if len(l) and l.sum() < 0 else None,
           "mean_ret": mean, "mean_ret_2x": float(b["r2"].mean()), "ci95": [lo, hi], "ci90": [lo90, hi90], "t": tt, "p": p,
           "bonferroni_p": min(1.0, p * trials), "hlz_t3": bool(tt >= 3), "random_p50": float(np.quantile(rnd, 0.5)),
           "random_p90": float(np.quantile(rnd, 0.9)), "thirds": thirds, "dollars_per_100_bet": mean * 100}
    if window == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_ret_2x"] > 0, "4_two_of_three_thirds": sum(x > 0 for x in thirds) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_ret_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    return res
