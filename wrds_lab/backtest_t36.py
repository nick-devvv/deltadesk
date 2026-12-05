"""T36: deltaforge ML30 signal on shares, S&P 500 members under $150, Alpaca 30-minute bars, research 2016-2021.

Pre-registration: TradingVault/Research/2026-11-11-t35-t37-prereg.md
Usage: python3 backtest_t36.py research
Implementation notes fixed before results:
- Bars: regular-session 30-min bars (09:30..15:30 starts), split-adjusted; SMAs continuous across days.
- Eligible bar i (also the random-entry pool): member that day, prior CRSP raw close < $150, 8 bars of history,
  a next bar exists, entry (next open) > stop (8-bar low), and target (entry + 3R) >= 1.05 x entry.
- Time exit: close of the last bar of the 5th trading day (the stock's own bar dates) after the entry day.
- Strategy trades never overlap within a stock; random entries are independent draws (same count per stock-year).
- Market-adjusted = trade return - SPY (close of the exit bar / open of the entry bar - 1, by timestamp).
"""
import glob
import json
import os
import sys

import numpy as np
import pandas as pd

MODE = sys.argv[1] if len(sys.argv) > 1 else ""
BASE = next(os.path.expanduser(c) for c in ("~/mnt/trading/data", "~/trading/data") if os.path.isdir(os.path.expanduser(c)))
BARS = os.path.join(BASE, "t36", "bars")
OUT = os.path.join(BASE, "t36", "results")
FEE, NRAND, A, B = 0.0005, 200, pd.Timestamp("2016-01-04"), pd.Timestamp("2021-12-31")
SUBS = [(2016, 2017), (2018, 2019), (2020, 2021)]


def crsp():
    sp = pd.read_parquet(os.path.join(BASE, "t56", "sp500.parquet"))
    sp["permno"] = sp["permno"].astype(int)
    d = pd.read_parquet(os.path.join(BASE, "t28", "dsf.parquet"), columns=["permno", "date", "prc"])
    d["permno"] = d["permno"].astype(int)
    d["prc"] = d["prc"].astype("float64").abs()
    d["date"] = pd.to_datetime(d["date"])
    return sp, {p: g.set_index("date")["prc"].sort_index() for p, g in d.groupby("permno")}


def outcomes(o, h, l, c, day, idx, cm=1.0):
    """For bar indices idx (signal bars): entry at o[idx+1]; returns net return, R-multiple, exit index, exit kind."""
    n = len(o)
    e = idx + 1
    entry = o[e]
    stop = np.array([l[max(0, i - 7):i + 1].min() for i in idx])
    R = entry - stop
    tgt = entry + 3 * R
    last = np.searchsorted(day, day[e] + 5, side="right") - 1
    last = np.minimum(last, n - 1)
    exit_px = np.full(len(idx), np.nan)
    exit_i = np.full(len(idx), -1)
    kind = np.zeros(len(idx), dtype=int)          # 1 stop, 2 target, 3 time
    open_ = np.ones(len(idx), dtype=bool)
    maxk = int((last - e).max()) + 1 if len(idx) else 0
    for k in range(maxk):
        j = e + k
        act = open_ & (j <= last)
        if not act.any():
            break
        jj = np.where(act, j, 0)
        hs = act & (l[jj] <= stop)
        ht = act & ~hs & (h[jj] >= tgt)
        exit_px[hs] = np.minimum(stop[hs], o[jj][hs]) if k > 0 else stop[hs]
        exit_px[ht] = tgt[ht]
        kind[hs], kind[ht] = 1, 2
        exit_i[hs | ht] = j[hs | ht] if np.ndim(j) else jj[hs | ht]
        open_ &= ~(hs | ht)
        end = act & open_ & (j == last)
        exit_px[end] = c[jj][end]
        kind[end], exit_i[end] = 3, jj[end]
        open_ &= ~end
    r = exit_px / entry - 1 - 2 * FEE * cm
    return r, (exit_px - entry) / R - 2 * FEE * cm * entry / R, exit_i, kind, entry


def collect(part=0, nparts=1):
    """Per-stock trades and random-entry pools for files[part::nparts] (chunks only split the work; rules unchanged)."""
    sp, px = crsp()
    spy = pd.read_parquet(os.path.join(BARS, "SPY.parquet"))
    spy["ts"] = pd.to_datetime(spy["ts"])
    spy_o, spy_c = spy.set_index("ts")["o"], spy.set_index("ts")["c"]
    files = [f for f in glob.glob(os.path.join(BARS, "*.parquet")) if not f.endswith("SPY.parquet")]
    trades, pool = [], []
    for f in sorted(files)[part::nparts]:
        p = int(os.path.basename(f)[:-8])
        d = pd.read_parquet(f)
        if len(d) < 100:
            continue
        d["ts"] = pd.to_datetime(d["ts"])
        d = d.sort_values("ts").drop_duplicates("ts").reset_index(drop=True)
        o, h, l, c = (d[k].to_numpy(float) for k in ("o", "h", "l", "c"))
        dates = d["ts"].dt.normalize()
        day = pd.factorize(dates)[0]
        s21 = pd.Series(c).rolling(21).mean().to_numpy()
        s55 = pd.Series(c).rolling(55).mean().to_numpy()
        mem = np.zeros(len(d), dtype=bool)
        for r in sp[sp["permno"] == p].itertuples():
            mem |= ((dates >= pd.Timestamp(r.start)) & (dates <= pd.Timestamp(r.ending))).to_numpy()
        pr = px.get(p)
        if pr is None:
            continue
        prev_close = pd.Series(pr.reindex(pr.index.union(dates.unique())).ffill().shift(1).reindex(dates).to_numpy())
        ok = mem & (prev_close.to_numpy() < 150) & (np.arange(len(d)) >= 7) & (np.arange(len(d)) < len(d) - 1)
        ok &= ((dates >= A) & (dates <= B)).to_numpy()
        i_all = np.flatnonzero(ok)
        if not len(i_all):
            continue
        entry = o[i_all + 1]
        stop = np.array([l[i - 7:i + 1].min() for i in i_all])
        filt = (entry > stop) & (entry + 3 * (entry - stop) >= 1.05 * entry)
        cand = i_all[filt]
        if not len(cand):
            continue
        r1, R1, xi, kd, en = outcomes(o, h, l, c, day, cand)
        r2, _, _, _, _ = outcomes(o, h, l, c, day, cand, 2.0)
        yr = dates.dt.year.to_numpy()[cand]
        sig = (c[cand] > s55[cand]) & (c[cand - 1] <= s55[cand - 1]) & (c[cand] > s21[cand]) & (c[cand] > o[cand])
        pool.append(pd.DataFrame({"permno": p, "year": yr, "r": r1}))
        busy = -1
        for k in np.flatnonzero(sig):
            i = cand[k]
            if i + 1 <= busy or xi[k] < 0:
                continue
            busy = xi[k]
            ets, xts = d["ts"].iat[i + 1], d["ts"].iat[xi[k]]
            mk = spy_c.get(xts, np.nan) / spy_o.get(ets, np.nan) - 1
            trades.append({"permno": p, "symbol": d["symbol"].iat[i], "entry_ts": ets, "exit_ts": xts, "entry": en[k],
                           "r": r1[k], "r2x": r2[k], "R_mult": R1[k], "kind": int(kd[k]), "mkt": mk, "year": int(yr[k]),
                           "hold_days": int(day[xi[k]] - day[i + 1])})
    return pd.DataFrame(trades), (pd.concat(pool, ignore_index=True) if pool else pd.DataFrame(columns=["permno", "year", "r"]))


def run(tr=None, pool=None):
    os.makedirs(OUT, exist_ok=True)
    if tr is None:
        tr, pool = collect()
    tr = tr.sort_values(["entry_ts", "permno"], kind="mergesort").reset_index(drop=True)
    pool = pool.reset_index(drop=True)
    tr.to_parquet(os.path.join(OUT, "t36_research_trades.parquet"), index=False)
    x = tr["r"].to_numpy()
    g = tr.groupby(tr["entry_ts"].dt.normalize())["r"].agg(["sum", "count"])
    kk = np.random.default_rng(360).integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[kk].sum(1) / g["count"].to_numpy()[kk].sum(1)
    need = tr.groupby(["permno", "year"]).size()
    pg = {k: v["r"].to_numpy() for k, v in pool.groupby(["permno", "year"])}
    rng = np.random.default_rng(36)
    rnd = np.array([np.mean(np.concatenate([rng.choice(pg[k], size=n, replace=True) for k, n in need.items() if k in pg]))
                    for _ in range(NRAND)])
    ma = (tr["r"] - tr["mkt"]).dropna()
    # 3 slots x equity/3, compounding at exits (information)
    E, free, eqs, opn = 3000.0, 3, [], []
    for t in tr.itertuples():
        opn.sort(key=lambda z: z[0])
        while opn and opn[0][0] <= t.entry_ts:
            _, amt, rr = opn.pop(0); E += amt * rr; free += 1; eqs.append(E)
        if free > 0:
            opn.append((t.exit_ts, E / 3, t.r)); free -= 1
    for _, amt, rr in sorted(opn, key=lambda z: z[0]):
        E += amt * rr; eqs.append(E)
    eqs = pd.Series(eqs)
    yrs = (B - A).days / 365.25
    res = {"window": "2016-01-04..2021-12-31", "stocks": int(tr["permno"].nunique()), "trades": int(len(tr)),
           "win_rate": float((x > 0).mean()), "avg_win_pct": float(x[x > 0].mean() * 100), "avg_loss_pct": float(x[x <= 0].mean() * 100),
           "mean_net_pct": float(x.mean() * 100), "mean_R": float(tr["R_mult"].mean()),
           "ci95_net_pct": [float(np.percentile(bm, 2.5) * 100), float(np.percentile(bm, 97.5) * 100)],
           "market_adjusted_mean_pct": float(ma.mean() * 100), "mean_net_2x_pct": float(tr["r2x"].mean() * 100),
           "random_p90_pct": float(np.percentile(rnd, 90) * 100), "random_median_pct": float(np.median(rnd) * 100),
           "exits": {"stop": int((tr["kind"] == 1).sum()), "target": int((tr["kind"] == 2).sum()), "time": int((tr["kind"] == 3).sum())},
           "avg_hold_days": float(tr["hold_days"].mean()),
           "profit_factor": float(x[x > 0].sum() / -x[x <= 0].sum()),
           "account_3slots_info": {"final": float(E), "cagr": float((E / 3000) ** (1 / yrs) - 1),
                                   "dollars_per_year_cagr_x_3k": float(((E / 3000) ** (1 / yrs) - 1) * 3000),
                                   "worst_drop_at_exits": float((eqs / eqs.cummax() - 1).min())},
           "by_year_net_pct": {int(y): float(v * 100) for y, v in tr.groupby("year")["r"].mean().items()},
           "by_year_trades": {int(y): int(v) for y, v in tr.groupby("year").size().items()}}
    subs = {f"{y0}-{y1}": float(tr.loc[(tr["year"] >= y0) & (tr["year"] <= y1), "r"].mean() * 100) for y0, y1 in SUBS}
    res["subperiods_net_pct"] = subs
    pos = sum(v > 0 for v in subs.values())
    res["checks"] = {"1_ci95_excl_0_and_mkt_adj_pos": bool(x.mean() > 0 and res["ci95_net_pct"][0] > 0 and ma.mean() > 0),
                     "2_beats_random_p90": bool(x.mean() * 100 > res["random_p90_pct"]),
                     "3_pos_at_2x_costs": bool(tr["r2x"].mean() > 0), "4_subperiods_2_of_3": bool(pos >= 2)}
    res["pass"] = all(res["checks"].values())
    json.dump(res, open(os.path.join(OUT, "t36_research.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    CH = os.path.join(OUT, "chunks")
    if MODE == "research":
        run()
    elif MODE == "chunk":                       # python3 backtest_t36.py chunk K N  (work split for the 180 s shell limit)
        k, n = int(sys.argv[2]), int(sys.argv[3])
        os.makedirs(CH, exist_ok=True)
        t, p = collect(k, n)
        t.to_parquet(os.path.join(CH, f"tr_{k}_of_{n}.parquet"), index=False)
        p.to_parquet(os.path.join(CH, f"pool_{k}_of_{n}.parquet"), index=False)
        print("chunk", k, n, len(t), len(p))
    elif MODE == "merge":                       # python3 backtest_t36.py merge N
        n = int(sys.argv[2])
        tr = pd.concat([pd.read_parquet(os.path.join(CH, f"tr_{k}_of_{n}.parquet")) for k in range(n)], ignore_index=True)
        pool = pd.concat([pd.read_parquet(os.path.join(CH, f"pool_{k}_of_{n}.parquet")) for k in range(n)], ignore_index=True)
        run(tr, pool)
    else:
        raise SystemExit(__doc__)
