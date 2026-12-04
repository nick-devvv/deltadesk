"""T23a: T21 post-earnings drift + take-profit (TP at entry x (1 + sigma20 x sqrt(20)) on closes, else day 20).

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t23-prereg.md
Usage: python3 backtest_t23a.py                 (research: entries 1997-2021)
       T23_SEALED=1 python3 backtest_t23a.py    ONLY after a research pass, once (2022-2025)

The signal code is copied from backtest_t21.py unchanged (T21's trades are rebuilt in the same run as the baseline
and must reproduce T21's numbers). Details fixed BEFORE results:
- sigma20 = std (ddof 1) of the stock's CRSP daily returns over the 20 sessions ending at the signal day (>= 15
  returns, else the trade keeps T21's exit: no TP).
- TP check on every close from the entry day to day 20 where the stock has a close; the first close with
  (C/O on the entry day) x total return to that close >= 1 + sigma20 x sqrt(20) is the exit at that close.
- Delisting: if CRSP's delisting date falls inside the (shortened) hold, (1 + dlret) applies, as in T21.
- Random baseline: T21's (same stocks, random S&P-member days away from earnings, seed 21) with the same TP rule and
  20-day cap, close to close, sigma20 at the random entry close.
- Portfolio: backtest_t56.t6_portfolio, 5 x $600, a sale credits at the next day's open; dollars/yr = $3,000 x CAGR.
"""
import json
import os
import sys
from collections import deque

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SEALED = os.environ.get("T23_SEALED") == "1"
if SEALED:
    os.environ["T56_DATA"] = "t6_sealed"
    os.environ["T56_START"] = "2022-01-03"
    os.environ["T56_END"] = "2025-12-31"
else:
    os.environ.setdefault("T56_DATA", "t56")
import backtest_t56 as b56  # noqa: E402

D56 = b56.D
DATA = os.path.dirname(D56)
DI = os.path.join(DATA, "t21_sealed" if SEALED else "i01")
R = os.path.join(DATA, "t23", "results")
TAG = "t23a_sealed" if SEALED else "t23a"
os.makedirs(R, exist_ok=True)
START, END, SUBS = b56.EVAL_START, b56.EVAL_END, b56.SUBS
COST, HOLD, SPY, PCT, MINN = 0.001, 20, 84398, 90, 200
K_TP = np.sqrt(20.0)


def build():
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
    RS = RET.rolling(20, min_periods=15).std().to_numpy()
    return dict(days=days, C=C, O=O, ff=ff, col=col, Cv=Cv, Ov=Ov, CL=CL, grow=grow, spc=spc, sp=sp, mm=mm, sig=sig,
                c2=c2, ie=ie, ix=ix, o=o, dlm=dlm, RS=RS, base_gross=g, skipped=skipped)


def tp_exit(Cv, CL, c, i_first, i_last, entry_mult, target):
    """First close index j in [i_first, i_last] with entry_mult x growth(i_first -> j) >= target, else i_last.
    Returns (j, value at j)."""
    base = CL[i_first + 1, c]
    for j in range(i_first, i_last + 1):
        if not np.isfinite(Cv[j, c]):
            continue
        v = entry_mult * np.exp(CL[j + 1, c] - base)
        if v >= target or j == i_last:
            return j, v
    return i_last, entry_mult * np.exp(CL[i_last + 1, c] - base)


def stats(x1, x2, entry, rand):
    wk = entry.dt.to_period("W").astype(str).to_numpy()
    gg = pd.DataFrame({"x": x1, "w": wk}).groupby("w")["x"].agg(["sum", "count"])
    idx = np.random.default_rng(210).integers(0, len(gg), size=(2000, len(gg)))
    bm = gg["sum"].to_numpy()[idx].sum(1) / gg["count"].to_numpy()[idx].sum(1)
    ci = [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]
    yrs = entry.dt.year.to_numpy()
    subs, pos = {}, 0
    for y0, y1 in SUBS:
        m = (yrs >= y0) & (yrs <= y1)
        if not m.any():
            continue
        v = float(x1[m].mean()); subs[f"{y0}-{y1}"] = round(v * 100, 3); pos += int(v > 0)
    return {"trades": int(len(x1)), "mean_pct_1x": float(x1.mean() * 100), "mean_pct_2x": float(x2.mean() * 100),
            "ci90_pct": [v * 100 for v in ci], "win_rate": float((x1 > 0).mean()),
            "avg_win_pct": float(x1[x1 > 0].mean() * 100), "avg_loss_pct": float(x1[x1 <= 0].mean() * 100),
            "pf": float(x1[x1 > 0].sum() / -x1[x1 < 0].sum()), "subperiods_pct": subs, "subperiods_pos": f"{pos}/{len(subs)}",
            "random_p90_pct": float(np.percentile(rand, 90) * 100), "random_median_pct": float(np.median(rand) * 100),
            "by_year_pct": {int(y): round(float(v) * 100, 3) for y, v in pd.Series(x1).groupby(yrs).mean().items()},
            "_ci": ci, "_pos": pos, "_p90": float(np.percentile(rand, 90)), "_med": float(np.median(rand))}


def main():
    B = build()
    days, Cv, Ov, CL, col, spc, sig, RS = B["days"], B["Cv"], B["Ov"], B["CL"], B["col"], B["spc"], B["sig"], B["RS"]
    c2, ie, ix, o, dlm = B["c2"], B["ie"], B["ix"], B["o"], B["dlm"]
    i_s = ie - 1
    sgm = RS[i_s, c2]
    em = Cv[ie, c2] / o
    jx, gtp, hit = [], [], []
    for k in range(len(sig)):
        if not np.isfinite(sgm[k]):
            j, v = ix[k], em[k] * np.exp(CL[ix[k] + 1, c2[k]] - CL[ie[k] + 1, c2[k]])
            jx.append(j); gtp.append(v - 1); hit.append(False)
            continue
        j, v = tp_exit(Cv, CL, c2[k], ie[k], ix[k], em[k], 1 + sgm[k] * K_TP)
        jx.append(j); gtp.append(v - 1); hit.append(j < ix[k] or v >= 1 + sgm[k] * K_TP)
    jx, gtp, hit = np.array(jx), np.array(gtp), np.array(hit)
    exit_tp = days[jx]
    deli = np.array([p in dlm and e < dlm[p][0] <= x for p, e, x in zip(sig["permno"], sig["entry"], exit_tp)])
    dlr = np.array([dlm[p][1] if d else 0.0 for p, d in zip(sig["permno"], deli)])
    gtp = (1 + gtp) * (1 + dlr) - 1
    base = B["base_gross"]
    xb1, xb2 = base - 2 * COST, base - 4 * COST
    xt1, xt2 = gtp - 2 * COST, gtp - 4 * COST
    # random baselines (T21's, plus the same TP rule), seed 21 as T21
    sp, mm = B["sp"], B["mm"]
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
    rand_b, rand_t = [], []
    steps = np.arange(1, HOLD + 2)
    for _ in range(200):
        pb, pt = [], []
        for p, n in cnt.items():
            e = elig[p]
            if not len(e):
                continue
            c = col[p]
            i0 = e[rng.integers(0, len(e), size=n)]
            path = np.exp(CL[i0[:, None] + 1 + steps[None, :], c] - CL[i0 + 1, c][:, None])     # closes i0+1 .. i0+21
            pb.append(path[:, -1] - 1 - 2 * COST)
            tgt = 1 + RS[i0, c] * K_TP
            ok = np.isfinite(Cv[i0[:, None] + steps[None, :], c])
            h = (path >= tgt[:, None]) & ok & np.isfinite(tgt)[:, None]
            first = np.where(h.any(1), h.argmax(1), HOLD)
            pt.append(path[np.arange(n), first] - 1 - 2 * COST)
        rand_b.append(float(np.nanmean(np.concatenate(pb))))
        rand_t.append(float(np.nanmean(np.concatenate(pt))))
    sb = stats(xb1, xb2, sig["entry"], rand_b)
    st = stats(xt1, xt2, sig["entry"], rand_t)
    held = (jx - ie + 1)
    st.update({"tp_hit_share": float(hit.mean()), "avg_sessions_held": float(held.mean()),
               "avg_target_pct": float(np.nanmean(sgm * K_TP) * 100)})
    # $3k portfolios (5 x $600), same code for both
    ff, C, O = B["ff"], B["C"], B["O"]
    port = {}
    for row, x, xexit in (("T21B", xb1, ix), ("T23A", xt1, jx)):
        pv = pd.DataFrame({"permno": sig["permno"].to_numpy(), "entry": sig["entry"].to_numpy(),
                           "exit": days[np.minimum(xexit + 1, len(days) - 1)], "entry_px": o, "r1": x}).sort_values(["entry", "permno"])
        pv.to_parquet(os.path.join(b56.R_DIR, f"t6_{row}.parquet"), index=False)
        pr, _ = b56.t6_portfolio(row, days, C, O, ff, slots=5, alloc=600.0)
        pr["dollars_per_year"] = 3000 * pr["cagr"]
        port[row] = pr
    res = {"test": "T23a sealed" if SEALED else "T23a", "window": f"{sig['entry'].min().date()}..{sig['exit_day'].max().date()}",
           "T21_baseline_same_run": {k: v for k, v in sb.items() if not k.startswith("_")},
           "T23a_take_profit": {k: v for k, v in st.items() if not k.startswith("_")},
           "portfolio_5x600": port}
    more_money = port["T23A"]["dollars_per_year"] > port["T21B"]["dollars_per_year"]
    if SEALED:
        res["sealed_pass"] = bool(xt1.mean() > 0 and xt1.mean() > st["_med"] and more_money)
    else:
        res["checks"] = {"1_mean_pos_ci_excl_0": bool(xt1.mean() > 0 and st["_ci"][0] > 0), "2_pos_4_of_5": bool(st["_pos"] >= 4),
                         "3_beats_random_p90": bool(xt1.mean() > st["_p90"]), "4_pos_at_2x_cost": bool(xt2.mean() > 0),
                         "5_more_dollars_than_T21": bool(more_money)}
        res["pass"] = all(res["checks"].values())
    with open(os.path.join(R, f"{TAG}_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
