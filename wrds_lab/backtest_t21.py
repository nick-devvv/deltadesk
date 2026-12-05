"""T21 post-earnings drift on S&P 500 shares (long only, 20 trading days).

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t21-t22-prereg.md
Usage: python3 backtest_t21.py           (research: entries 1997-2021) -> ~/trading/data/t21/results/t21_summary.json
       T21_SEALED=1 python3 backtest_t21.py   ONLY after a research pass, once: entries 2022-01-03..2025-12-31
       (events from ~/trading/data/t21_sealed/event_dates.parquet; 2021 events feed the trailing cutoff only)

Details fixed BEFORE results (implementation of the prereg):
- Events: i01 event_dates (permno, anndats, react). i_r = index of the reaction day. S&P 500 member on the reaction day.
- EAR = total return close(i_r-2)->close(i_r+1) minus SPY's (CRSP ret; missing returns count as 0, both prices needed).
- Cutoff = 90th percentile (numpy linear) of EARs with signal dates in [s - 365 days, s), at least 200 of them.
- Entry at the open of i_r+2 (adjusted open = openprc / cfacpr); exit at the close of entry + 20 trading days.
  Return = C/O on the entry day x total return to the exit close; a delisting inside the hold applies (1 + dlret).
  Missing entry open = trade skipped (counted). Costs 10 bp per side (2x = 20 bp).
- Random: 200 sets, seed 21: for each trade, same stock and holding length (close to close), a random day when the
  stock was an S&P member, outside +-10 trading days of any of its reaction days.
- CI: 2,000 bootstraps of weeks (by entry week), 90%.
- Portfolio (info): $600 positions, max 5 open, first come by entry date then permno, idle cash in T-bills
  (backtest_t56.t6_portfolio with row "T21"; a sale credits at the next day's open).
"""
import json
import os
import sys
from collections import deque

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SEALED = os.environ.get("T21_SEALED") == "1"
if SEALED:
    os.environ["T12_SEALED"] = "1"
    os.environ["T56_DATA"] = "t6_sealed"
    os.environ["T56_START"] = "2022-01-03"
    os.environ["T56_END"] = "2025-12-31"
else:
    os.environ.setdefault("T56_DATA", "t56")
import backtest_t56 as b56  # noqa: E402

D56 = b56.D
DATA = os.path.dirname(D56)
DI = os.path.join(DATA, "t21_sealed" if SEALED else "i01")
R = os.path.join(DATA, "t21", "results")
TAG = "t21_sealed" if SEALED else "t21"
os.makedirs(R, exist_ok=True)
START, END, SUBS = b56.EVAL_START, b56.EVAL_END, b56.SUBS
COST, HOLD, SPY, PCT, MINN = 0.001, 20, 84398, 90, 200


def main():
    days, C, O, RET, dl, ff, RAWO = b56.panels()
    col = {p: i for i, p in enumerate(C.columns)}
    Cv, Ov = C.to_numpy(), O.to_numpy()
    Rv = np.nan_to_num(RET.to_numpy(), nan=0.0)
    CL = np.vstack([np.zeros((1, Rv.shape[1])), np.cumsum(np.log1p(Rv), axis=0)])
    grow = lambda c, i0, i1: np.exp(CL[i1 + 1, c] - CL[i0 + 1, c]) - 1  # noqa: E731  close i0 -> close i1
    spc = col[SPY]
    sp = b56.f64(pd.read_parquet(os.path.join(D56, "sp500.parquet")))
    sp["permno"] = sp["permno"].astype(int)
    ev = pd.read_parquet(os.path.join(DI, "event_dates.parquet"))[["permno", "anndats", "react"]].dropna()
    ev["permno"] = ev["permno"].astype(int)
    ev = ev[ev["permno"].isin(col)].drop_duplicates(["permno", "react"])
    ev["react"] = pd.to_datetime(ev["react"])
    ev["i_r"] = days.searchsorted(ev["react"].to_numpy())
    ev = ev[(ev["i_r"] >= 2) & (ev["i_r"] + 2 + HOLD < len(days))]
    ev = ev[days[ev["i_r"].to_numpy()] == ev["react"].to_numpy()]          # reaction day must be a trading day
    mm = ev.merge(sp, on="permno")
    mm = mm[(mm["react"] >= mm["start"]) & (mm["react"] <= mm["ending"])].drop_duplicates(["permno", "react"])
    cols = mm["permno"].map(col).to_numpy(); ir = mm["i_r"].to_numpy()
    okp = np.isfinite(Cv[ir - 2, cols]) & np.isfinite(Cv[ir + 1, cols])
    mm, cols, ir = mm[okp].copy(), cols[okp], ir[okp]
    mm["ear"] = grow(cols, ir - 2, ir + 1) - grow(spc, ir - 2, ir + 1)
    mm["i_s"] = ir + 1
    mm["sdate"] = days[mm["i_s"].to_numpy()]
    mm = mm.sort_values(["sdate", "permno"]).reset_index(drop=True)
    # trailing cutoff
    win, cut = deque(), []
    vals = mm["ear"].to_numpy(); sd = mm["sdate"].to_numpy()
    j0 = 0
    buf = []
    for k in range(len(mm)):
        while j0 < k and sd[j0] < sd[k] - np.timedelta64(365, "D"):
            j0 += 1
        prior = vals[j0:k][sd[j0:k] < sd[k]]
        cut.append(np.percentile(prior, PCT) if len(prior) >= MINN else np.nan)
    mm["cutoff"] = cut
    sig = mm[np.isfinite(mm["cutoff"]) & (mm["ear"] >= mm["cutoff"])].copy()
    sig["i_e"] = sig["i_s"] + 1
    sig["i_x"] = sig["i_e"] + HOLD
    sig["entry"] = days[sig["i_e"].to_numpy()]
    sig["exit_day"] = days[sig["i_x"].to_numpy()]
    sig = sig[(sig["entry"] >= START) & (sig["entry"] <= END) & (sig["exit_day"] <= END)]
    c2, ie, ix = sig["permno"].map(col).to_numpy(), sig["i_e"].to_numpy(), sig["i_x"].to_numpy()
    o = Ov[ie, c2]
    skipped = int((~np.isfinite(o)).sum())
    keep = np.isfinite(o) & np.isfinite(Cv[ie, c2])
    sig, c2, ie, ix, o = sig[keep].copy(), c2[keep], ie[keep], ix[keep], o[keep]
    g = (Cv[ie, c2] / o) * (1 + grow(c2, ie, ix)) - 1
    dlm = {int(r.permno): (pd.Timestamp(r.dlstdt), float(r.dlret)) for r in dl.itertuples()}
    deli = np.array([p in dlm and e < dlm[p][0] <= x for p, e, x in zip(sig["permno"], sig["entry"], sig["exit_day"])])
    dlr = np.array([dlm[p][1] if d else 0.0 for p, d in zip(sig["permno"], deli)])
    g = (1 + g) * (1 + dlr) - 1
    gs = (Cv[ie, spc] / Ov[ie, spc]) * (1 + grow(spc, ie, ix)) - 1
    sig["gross"], sig["spy"], sig["delisted"] = g, gs, deli
    x1, x2 = g - 2 * COST, g - 4 * COST
    # random baseline
    react_idx = mm.groupby("permno")["i_r"].apply(lambda s: set(np.concatenate([np.arange(i - 10, i + 11) for i in s])))
    wi = np.where((days >= START) & (days <= END))[0]
    rng = np.random.default_rng(21)
    elig = {}
    for p in sig["permno"].unique():
        mem = np.zeros(len(days), bool)
        for r_ in sp[sp["permno"] == p].itertuples():
            mem |= (days >= r_.start) & (days <= r_.ending)
        cand = wi[mem[wi] & np.isfinite(Cv[wi, col[p]])]
        bad = react_idx.get(p, set())
        elig[p] = np.array([i for i in cand if i not in bad and i + HOLD + 1 < len(days)], dtype=int)
    cnt = sig.groupby("permno").size()
    rand = []
    for _ in range(200):
        parts = []
        for p, n in cnt.items():
            e = elig[p]
            if not len(e):
                continue
            i0 = e[rng.integers(0, len(e), size=n)]
            parts.append(grow(col[p], i0, i0 + HOLD + 1) - 2 * COST)
        rand.append(float(np.nanmean(np.concatenate(parts))))
    wk = sig["entry"].dt.to_period("W").astype(str).to_numpy()
    gg = pd.DataFrame({"x": x1, "w": wk}).groupby("w")["x"].agg(["sum", "count"])
    idx = np.random.default_rng(210).integers(0, len(gg), size=(2000, len(gg)))
    bm = gg["sum"].to_numpy()[idx].sum(1) / gg["count"].to_numpy()[idx].sum(1)
    ci = [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]
    yrs = sig["entry"].dt.year.to_numpy()
    subs, pos = {}, 0
    for y0, y1 in SUBS:
        v = float(x1[(yrs >= y0) & (yrs <= y1)].mean()); subs[f"{y0}-{y1}"] = round(v * 100, 3); pos += int(v > 0)
    p90 = float(np.percentile(rand, 90))
    adj = x1 - gs
    res = {"test": "T21 sealed" if SEALED else "T21", "window": f"{sig['entry'].min().date()}..{sig['exit_day'].max().date()}",
           "events_with_ear": int(len(mm)), "signals": int(len(sig)), "skipped_no_open": skipped,
           "delisted_trades": int(deli.sum()),
           "mean_pct_1x": float(x1.mean() * 100), "mean_pct_2x": float(x2.mean() * 100), "ci90_pct": [v * 100 for v in ci],
           "win_rate": float((x1 > 0).mean()), "avg_win_pct": float(x1[x1 > 0].mean() * 100), "avg_loss_pct": float(x1[x1 <= 0].mean() * 100),
           "pf": float(x1[x1 > 0].sum() / -x1[x1 < 0].sum()), "mean_without_top10_pct": float(np.sort(x1)[:-10].mean() * 100),
           "market_adjusted_mean_pct": float(adj.mean() * 100), "spy_same_windows_pct": float(gs.mean() * 100),
           "random_p90_pct": p90 * 100, "random_median_pct": float(np.median(rand) * 100), "subperiods_pct": subs,
           "by_year_pct": {int(y): round(float(v) * 100, 3) for y, v in pd.Series(x1).groupby(yrs).mean().items()},
           "checks": {"1_mean_pos_ci_excl_0": bool(x1.mean() > 0 and ci[0] > 0), "2_pos_4_of_5": bool(pos >= 4),
                      "subperiods_pos": f"{pos}/5", "3_beats_random_p90": bool(x1.mean() > p90),
                      "4_pos_at_2x_cost": bool(x2.mean() > 0)}}
    res["pass"] = all(v for k, v in res["checks"].items() if k != "subperiods_pos")
    if SEALED:
        res.pop("checks"); res.pop("pass"); res.pop("subperiods_pct")
        res["sealed_pass"] = bool(x1.mean() > 0 and x1.mean() > np.median(rand))
    try:   # portfolio + desk view (information)
        ex_day = days[np.minimum(ix + 1, len(days) - 1)]
        pv = pd.DataFrame({"permno": sig["permno"].to_numpy(), "entry": sig["entry"].to_numpy(), "exit": ex_day,
                           "entry_px": o, "r1": x1}).sort_values(["entry", "permno"])
        pv.to_parquet(os.path.join(b56.R_DIR, "t6_T21.parquet"), index=False)
        port, r21 = b56.t6_portfolio("T21", days, C, O, ff, slots=5, alloc=600.0)
        res["portfolio_5x600"] = port
        import backtest_t12 as b12
        _, r6 = b56.t6_portfolio("R2", days, C, O, ff)
        _, d12, _ = b12.simulate(b12.load(), True, 1.0)
        d12.index = pd.DatetimeIndex(d12.index)
        X = pd.DataFrame({"t6": r6 - ff.reindex(r6.index).fillna(0), "t12a": d12,
                          "t21": r21 - ff.reindex(r21.index).fillna(0)}).dropna()
        def bl(cs):
            w = 1 / X[cs].std(); b = (X[cs] * w).sum(axis=1) / w.sum()
            return float(b.mean() / b.std() * np.sqrt(252))
        res["desk_info"] = {"days": len(X), "corr": X.corr().round(3).to_dict(), "blend_t6_t12a": bl(["t6", "t12a"]),
                            "blend_t6_t12a_t21": bl(["t6", "t12a", "t21"])}
    except Exception as e:  # noqa: BLE001
        res["desk_info"] = f"{type(e).__name__}: {e}"
    sig.assign(r1=x1).to_parquet(os.path.join(R, f"{TAG}_trades.parquet"), index=False)
    with open(os.path.join(R, f"{TAG}_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
