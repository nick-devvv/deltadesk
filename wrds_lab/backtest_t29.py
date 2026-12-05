"""T29: T21's earnings drift on mid/small caps (CRSP market-value ranks 501-1,500), long only, 20 trading days.

Pre-registration: TradingVault/Research/2026-11-11-t27-t29-prereg.md (T29 section + T29 amendment: fallback universe).
Usage: python3 backtest_t29.py      (research: entries 1997-2021) -> ~/trading/data/t29b/results/t29_summary.json
Sealed 2022-2025 only after a research pass (needs its own pull).

Details fixed BEFORE results (implementation of the prereg; everything not listed is T21's code):
- Universe: on the reaction day r, the stock's CRSP market-value rank at the month-end before r's month is 501-1,500.
- Events: t29b/events.parquet (I/B/E/S quarterly EPS dates, reaction day as T21).
- EAR, cutoff (trailing 365 days, 90th pct, >= 200, within this universe), entry open i_r+2, exit close +20, delistings:
  as T21.
- Costs per side (S = CRSP closing quoted spread (ask - bid) / mid): entry = max(10 bp, S on the day before entry);
  exit = max(10 bp, S/2 on the exit day). S missing, <= 0 or > 20%: 50 bp for that side. 2x = double.
- Random: T21's rule in this universe (same stocks, random member days outside +-10 sessions of any reaction day,
  close to close over HOLD + 1 sessions), 200 sets, seed 29; costs: entry side from S on the start day, exit side S/2.
- CI: 2,000 weekly bootstraps, 90% (seed 290 for the mean, 291 for the market-adjusted mean).
- Check 5: market-adjusted mean (minus SPY over the same entry-open -> exit-close window) > 0, CI excluding 0.
- Memory-lean loader (numpy arrays, float32 prices) because the panel is 6,800 days x 5,600 stocks.
"""
import json
import os
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["T56_DATA"] = "t29b"
import backtest_t56 as b56  # noqa: E402

D = b56.D
DATA = os.path.dirname(D)
R = os.path.join(D, "results")
os.makedirs(R, exist_ok=True)
START, END, SUBS = b56.EVAL_START, b56.EVAL_END, b56.SUBS
FLOOR, BAD, MAXS, HOLD, SPY, PCT, MINN = 0.001, 0.005, 0.20, 20, 84398, 90, 200


def load():
    """Column by column, freeing as it goes (6,800 days x 5,600 stocks)."""
    days = pd.DatetimeIndex(sorted(pd.read_parquet(os.path.join(D, "index.parquet"))["date"].unique()))
    f = os.path.join(D, "dsf.parquet")
    key = pq.read_table(f, columns=["permno", "date"])
    perm = key["permno"].to_numpy()
    perms = np.unique(perm)
    ri = days.get_indexer(pd.DatetimeIndex(key["date"].to_pandas())).astype(np.int32)
    ci = np.searchsorted(perms, perm).astype(np.int32)
    del key, perm
    ok = ri >= 0
    ri, ci = ri[ok], ci[ok]

    def col(name):
        v = pq.read_table(f, columns=[name])[name].to_pandas().to_numpy(dtype="float64", na_value=np.nan)
        return v[ok]

    def arr(v, dtype="float32", fill=np.nan):
        a = np.full((len(days), len(perms)), fill, dtype=dtype)
        a[ri, ci] = v
        return a
    cf = col("cfacpr")
    cf[~(cf > 0)] = np.nan
    C = arr(np.abs(col("prc")) / cf)
    O = arr(np.abs(col("openprc")) / cf)
    del cf
    bid = col("bid")
    ask = col("ask")
    with np.errstate(invalid="ignore", divide="ignore"):
        sp = (ask - bid) / ((ask + bid) / 2)
        sp[~(np.isfinite(sp) & (sp > 0) & (sp <= MAXS) & (bid > 0))] = np.nan
    del bid, ask
    S = arr(sp)
    del sp
    r = np.nan_to_num(col("ret"), nan=0.0)
    L = arr(np.log1p(r).astype("float32"), fill=0.0)
    del r
    CL = np.empty((len(days) + 1, len(perms)), dtype="float64")
    CL[0] = 0.0
    np.cumsum(L, axis=0, dtype="float64", out=CL[1:])
    del L
    dl = b56.f64(pd.read_parquet(os.path.join(D, "delist.parquet"))).dropna(subset=["dlret"])
    dl["permno"] = dl["permno"].astype(int)
    ff = b56.f64(pd.read_parquet(os.path.join(D, "ff.parquet"))).set_index("date")["rf"].reindex(days).fillna(0.0)
    return days, perms, C, O, S, CL, dl, ff


def prev_month_end(d):
    return (pd.DatetimeIndex(d).to_period("M") - 1).to_timestamp("M")


def side_cost(s, half):
    v = s / 2 if half else s
    return np.where(np.isfinite(v), np.maximum(FLOOR, v), BAD)


def main():
    days, perms, C, O, S, CL, dl, ff = load()
    col = {int(p): i for i, p in enumerate(perms)}
    grow = lambda c, i0, i1: np.exp(CL[i1 + 1, c] - CL[i0 + 1, c]) - 1  # noqa: E731  close i0 -> close i1
    spc = col[SPY]
    rk = pd.read_parquet(os.path.join(D, "ranks.parquet"))
    rk["permno"] = rk["permno"].astype(int)
    rk["month"] = pd.to_datetime(rk["month"])
    ev = pd.read_parquet(os.path.join(D, "events.parquet"))[["permno", "anndats", "react"]].dropna()
    ev["permno"] = ev["permno"].astype(int)
    ev = ev[ev["permno"].isin(col)].drop_duplicates(["permno", "react"])
    ev["react"] = pd.to_datetime(ev["react"])
    ev["i_r"] = days.searchsorted(ev["react"].to_numpy())
    ev = ev[(ev["i_r"] >= 2) & (ev["i_r"] + 2 + HOLD < len(days))]
    ev = ev[days[ev["i_r"].to_numpy()] == ev["react"].to_numpy()]
    ev["pm"] = prev_month_end(ev["react"])
    mm = ev.merge(rk[["permno", "month", "rank"]], left_on=["permno", "pm"], right_on=["permno", "month"], how="inner")
    mm = mm.drop_duplicates(["permno", "react"])
    cols, ir = mm["permno"].map(col).to_numpy(), mm["i_r"].to_numpy()
    okp = np.isfinite(C[ir - 2, cols]) & np.isfinite(C[ir + 1, cols])
    mm, cols, ir = mm[okp].copy(), cols[okp], ir[okp]
    mm["ear"] = grow(cols, ir - 2, ir + 1) - grow(spc, ir - 2, ir + 1)
    mm["i_s"] = ir + 1
    mm["sdate"] = days[mm["i_s"].to_numpy()]
    mm = mm.sort_values(["sdate", "permno"]).reset_index(drop=True)
    vals, sd = mm["ear"].to_numpy(), mm["sdate"].to_numpy()
    cut, j0 = [], 0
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
    o = O[ie, c2].astype("float64")
    skipped = int((~np.isfinite(o)).sum())
    keep = np.isfinite(o) & np.isfinite(C[ie, c2])
    sig, c2, ie, ix, o = sig[keep].copy(), c2[keep], ie[keep], ix[keep], o[keep]
    g = (C[ie, c2] / o) * (1 + grow(c2, ie, ix)) - 1
    dlm = {int(r.permno): (pd.Timestamp(r.dlstdt), float(r.dlret)) for r in dl.itertuples()}
    deli = np.array([p in dlm and e < dlm[p][0] <= x for p, e, x in zip(sig["permno"], sig["entry"], sig["exit_day"])])
    dlr = np.array([dlm[p][1] if d else 0.0 for p, d in zip(sig["permno"], deli)])
    g = (1 + g) * (1 + dlr) - 1
    cin, cout = side_cost(S[ie - 1, c2].astype("float64"), False), side_cost(S[ix, c2].astype("float64"), True)
    cost = cin + cout
    x1, x2 = g - cost, g - 2 * cost
    gs = (C[ie, spc] / O[ie, spc]) * (1 + grow(spc, ie, ix)) - 1
    adj = x1 - gs
    # random baseline (T21's rule, this universe, same cost model)
    react_idx = mm.groupby("permno")["i_r"].apply(lambda s: set(np.concatenate([np.arange(i - 10, i + 11) for i in s])))
    wi = np.where((days >= START) & (days <= END))[0]
    pm_day = prev_month_end(days[wi])
    members = rk.groupby("permno")["month"].apply(set)
    rng = np.random.default_rng(29)
    elig = {}
    for p in sig["permno"].unique():
        ms = members.get(p, set())
        mem = np.array([m in ms for m in pm_day])
        cand = wi[mem & np.isfinite(C[wi, col[p]])]
        bad = react_idx.get(p, set())
        elig[p] = np.array([i for i in cand if i not in bad and i + HOLD + 2 < len(days)], dtype=int)
    cnt = sig.groupby("permno").size()
    ps = [p for p in cnt.index if len(elig[p])]
    ns = np.array([cnt[p] for p in ps])
    lens = np.array([len(elig[p]) for p in ps])
    flat = np.concatenate([elig[p] for p in ps])
    starts = np.concatenate([[0], np.cumsum(lens)[:-1]])
    r_start, r_len = np.repeat(starts, ns), np.repeat(lens, ns)
    r_col = np.repeat(np.array([col[p] for p in ps]), ns)
    rand = []
    for _ in range(200):
        i0 = flat[r_start + (rng.random(len(r_start)) * r_len).astype(int)]
        rc = side_cost(S[i0, r_col].astype("float64"), False) + side_cost(S[i0 + HOLD + 1, r_col].astype("float64"), True)
        rand.append(float(np.nanmean(grow(r_col, i0, i0 + HOLD + 1) - rc)))
    wk = sig["entry"].dt.to_period("W").astype(str).to_numpy()

    def ci90(x, seed):
        gg = pd.DataFrame({"x": x, "w": wk}).groupby("w")["x"].agg(["sum", "count"])
        idx = np.random.default_rng(seed).integers(0, len(gg), size=(2000, len(gg)))
        bm = gg["sum"].to_numpy()[idx].sum(1) / gg["count"].to_numpy()[idx].sum(1)
        return [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]
    ci, ci_adj = ci90(x1, 290), ci90(adj, 291)
    yrs = sig["entry"].dt.year.to_numpy()
    subs, pos = {}, 0
    for y0, y1 in SUBS:
        v = float(x1[(yrs >= y0) & (yrs <= y1)].mean()); subs[f"{y0}-{y1}"] = round(v * 100, 3); pos += int(v > 0)
    p90 = float(np.percentile(rand, 90))
    rkb = sig["rank"].to_numpy()
    res = {"test": "T29 research", "universe": "CRSP market-value ranks 501-1,500 (fallback, see amendment)",
           "window": f"{sig['entry'].min().date()}..{sig['exit_day'].max().date()}",
           "events_in_universe_with_ear": int(len(mm)), "signals": int(len(sig)), "skipped_no_open": skipped,
           "delisted_trades": int(deli.sum()),
           "mean_pct_1x": float(x1.mean() * 100), "mean_pct_2x": float(x2.mean() * 100), "gross_pct": float(g.mean() * 100),
           "avg_cost_round_trip_pct": float(cost.mean() * 100), "share_sides_at_50bp_default": float(((cin == BAD).mean() + (cout == BAD).mean()) / 2),
           "ci90_pct": [v * 100 for v in ci],
           "win_rate": float((x1 > 0).mean()), "avg_win_pct": float(x1[x1 > 0].mean() * 100), "avg_loss_pct": float(x1[x1 <= 0].mean() * 100),
           "pf": float(x1[x1 > 0].sum() / -x1[x1 < 0].sum()), "mean_without_top10_pct": float(np.sort(x1)[:-10].mean() * 100),
           "spy_same_windows_pct": float(gs.mean() * 100), "market_adjusted_mean_pct": float(adj.mean() * 100),
           "market_adjusted_ci90_pct": [v * 100 for v in ci_adj],
           "random_p90_pct": p90 * 100, "random_median_pct": float(np.median(rand) * 100), "subperiods_pct": subs,
           "by_year_pct": {int(y): round(float(v) * 100, 3) for y, v in pd.Series(x1).groupby(yrs).mean().items()},
           "info_by_rank": {"501-1000": float(x1[rkb <= 1000].mean() * 100), "1001-1500": float(x1[rkb > 1000].mean() * 100)},
           "checks": {"1_mean_pos_ci_excl_0": bool(x1.mean() > 0 and ci[0] > 0), "2_pos_4_of_5": bool(pos >= 4),
                      "subperiods_pos": f"{pos}/5", "3_beats_random_p90": bool(x1.mean() > p90),
                      "4_pos_at_2x_cost": bool(x2.mean() > 0),
                      "5_market_adjusted_pos_ci_excl_0": bool(adj.mean() > 0 and ci_adj[0] > 0)}}
    res["pass"] = all(v for k, v in res["checks"].items() if k != "subperiods_pos")
    try:   # overlap with T21 (S&P 500) trades, information
        t21 = pd.read_parquet(os.path.join(DATA, "t21", "results", "t21_trades.parquet"))
        k21 = set(zip(t21["permno"].astype(int), pd.to_datetime(t21["react"])))
        res["info_overlap_with_t21"] = float(np.mean([(int(p), r) in k21 for p, r in zip(sig["permno"], sig["react"])]))
    except Exception as e:  # noqa: BLE001
        res["info_overlap_with_t21"] = f"{type(e).__name__}: {e}"
    try:   # $3k portfolio (5 x $600) and SPY, information
        ex_day = days[np.minimum(ix + 1, len(days) - 1)]
        pv = pd.DataFrame({"permno": sig["permno"].to_numpy(), "entry": sig["entry"].to_numpy(), "exit": ex_day,
                           "entry_px": o, "r1": x1}).sort_values(["entry", "permno"])
        pv.to_parquet(os.path.join(b56.R_DIR, "t6_T29.parquet"), index=False)
        tp = sorted(set(pv["permno"].astype(int)))
        Cdf = pd.DataFrame(C[:, [col[p] for p in tp]].astype("float64"), index=days, columns=tp)
        port, _ = b56.t6_portfolio("T29", days, Cdf, None, ff, slots=5, alloc=600.0)
        yrs_n = ((days >= START) & (days <= END)).sum() / 252
        port["dollars_per_year"] = float((port["final_usd"] - 3000) / yrs_n)
        res["portfolio_5x600"] = port
        i0, i1 = np.where(days >= START)[0][0], np.where(days <= END)[0][-1]
        spy_tr = float(np.exp(CL[i1 + 1, spc] - CL[i0, spc]) - 1)
        res["spy_buy_hold_info"] = {"total_return": spy_tr, "dollars_per_year_on_3k": spy_tr * 3000 / yrs_n}
    except Exception as e:  # noqa: BLE001
        res["portfolio_5x600"] = f"{type(e).__name__}: {e}"
    sig.assign(r1=x1, adj=adj, cost=cost).to_parquet(os.path.join(R, "t29_trades.parquet"), index=False)
    with open(os.path.join(R, "t29_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
