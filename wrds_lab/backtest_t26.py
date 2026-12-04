"""T26: earnings-surprise (SUE) drift on S&P 500 shares (long only, 20 sessions).

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t24-t26-prereg.md
Usage: python3 backtest_t26.py      (research: entries 1997-2021) -> ~/trading/data/t26/results/t26_summary.json
       T26_SEALED=1 python3 backtest_t26.py   ONLY after a research pass, once (2022-2025; needs pull_t26_sealed.py)

Details fixed BEFORE results (implementation of the prereg):
- Events: i01 events (ticker, anndats, pends, permno) + reaction days (event_dates), S&P 500 member on the reaction day.
- SUE = (I/B/E/S unadjusted actual - median of the last unadjusted consensus before the announcement) / CRSP |prc|
  (unadjusted) at the close 2 sessions before the reaction day. Needs numest >= 1 and a price > 0.
- Cutoff: 90th percentile (numpy linear) of SUEs with reaction days in [r - 365 days, r), at least 200.
- Entry: the open of the session after the reaction day (i_r + 1); exit: the close 20 sessions after entry.
  Return = C/O on the entry day x total return to the exit close; delisting as T21. Costs 10 bp per side (2x 20 bp).
- Random: T21's rule (same stocks, random S&P-member days outside +-10 sessions of reaction days, close to close over
  HOLD + 1 sessions), 200 sets, seed 26. CI: 2,000 weekly bootstraps, 90%.
- Information: overlap with T21's trades (same permno and reaction day), $3k portfolio (5 x $600), desk blend.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SEALED = os.environ.get("T26_SEALED") == "1"
if SEALED:
    os.environ["T56_DATA"] = "t6_sealed"
    os.environ["T56_START"] = "2022-01-03"
    os.environ["T56_END"] = "2025-12-31"
else:
    os.environ.setdefault("T56_DATA", "t56")
import backtest_t56 as b56  # noqa: E402

D56 = b56.D
DATA = os.path.dirname(D56)
DI, D26 = os.path.join(DATA, "i01"), os.path.join(DATA, "t26")
DS = os.path.join(DATA, "t26_sealed")
R = os.path.join(D26, "results")
TAG = "t26_sealed" if SEALED else "t26"
os.makedirs(R, exist_ok=True)
START, END, SUBS = b56.EVAL_START, b56.EVAL_END, b56.SUBS
COST, HOLD, PCT, MINN = 0.001, 20, 90, 200


def main():
    days, C, O, RET, dl, ff, RAWO = b56.panels()
    col = {p: i for i, p in enumerate(C.columns)}
    Cv, Ov = C.to_numpy(), O.to_numpy()
    Rv = np.nan_to_num(RET.to_numpy(), nan=0.0)
    CL = np.vstack([np.zeros((1, Rv.shape[1])), np.cumsum(np.log1p(Rv), axis=0)])
    grow = lambda c, i0, i1: np.exp(CL[i1 + 1, c] - CL[i0 + 1, c]) - 1  # noqa: E731
    dsf = pd.read_parquet(os.path.join(D56, "dsf.parquet"), columns=["permno", "date", "prc"])
    dsf["permno"] = dsf["permno"].astype(int)
    RAW = (dsf.drop_duplicates(["permno", "date"]).pivot(index="date", columns="permno", values="prc")
           .reindex(index=days, columns=C.columns).astype("float64").abs()).to_numpy()
    if SEALED:
        ev = pd.read_parquet(os.path.join(DS, "events.parquet")).dropna(subset=["permno", "ticker", "anndats", "pends"])
        ev["permno"] = ev["permno"].astype(int)
        con = pd.read_parquet(os.path.join(DS, "consensus.parquet"))
        for d in (ev, con):
            d["anndats"], d["pends"] = pd.to_datetime(d["anndats"]), pd.to_datetime(d["pends"])
        ev = ev.merge(con[["ticker", "anndats", "pends", "medest", "numest"]], on=["ticker", "anndats", "pends"], how="inner")
    else:
        ev = pd.read_parquet(os.path.join(DI, "events.parquet")).dropna(subset=["permno", "ticker", "anndats", "pends"])
        ev["permno"] = ev["permno"].astype(int)
        ev["anndats"], ev["pends"] = pd.to_datetime(ev["anndats"]), pd.to_datetime(ev["pends"])
        rx = pd.read_parquet(os.path.join(DI, "event_dates.parquet"))[["permno", "anndats", "react"]].dropna()
        rx["permno"] = rx["permno"].astype(int)
        rx["anndats"] = pd.to_datetime(rx["anndats"])
        ev = ev.merge(rx, on=["permno", "anndats"], how="inner")
        act = pd.read_parquet(os.path.join(D26, "ibes_actuals.parquet")).drop_duplicates(["ticker", "anndats", "pends"])
        con = pd.read_parquet(os.path.join(D26, "ibes_consensus.parquet"))
        for d in (act, con):
            d["anndats"], d["pends"] = pd.to_datetime(d["anndats"]), pd.to_datetime(d["pends"])
        ev = ev.merge(act[["ticker", "anndats", "pends", "value"]], on=["ticker", "anndats", "pends"], how="inner")
        ev = ev.merge(con[["ticker", "anndats", "pends", "medest", "numest"]], on=["ticker", "anndats", "pends"], how="inner")
    ev = ev[(ev["numest"] >= 1) & ev["value"].notna() & ev["medest"].notna() & ev["permno"].isin(col)]
    ev["react"] = pd.to_datetime(ev["react"])
    ev["i_r"] = days.searchsorted(ev["react"].to_numpy())
    ev = ev[(ev["i_r"] >= 2) & (ev["i_r"] + 2 + HOLD < len(days))]
    ev = ev[days[ev["i_r"].to_numpy()] == ev["react"].to_numpy()].drop_duplicates(["permno", "react"])
    sp = b56.f64(pd.read_parquet(os.path.join(D56, "sp500.parquet")))
    sp["permno"] = sp["permno"].astype(int)
    mm = ev.merge(sp, on="permno")
    mm = mm[(mm["react"] >= mm["start"]) & (mm["react"] <= mm["ending"])].drop_duplicates(["permno", "react"]).copy()
    cols = mm["permno"].map(col).to_numpy(); ir = mm["i_r"].to_numpy()
    px = RAW[ir - 2, cols]
    mm["sue"] = (mm["value"].to_numpy(float) - mm["medest"].to_numpy(float)) / px
    mm = mm[np.isfinite(mm["sue"]) & (px > 0)].sort_values(["react", "permno"]).reset_index(drop=True)
    vals, rd = mm["sue"].to_numpy(), mm["react"].to_numpy()
    cut, j0 = [], 0
    for k in range(len(mm)):
        while j0 < k and rd[j0] < rd[k] - np.timedelta64(365, "D"):
            j0 += 1
        prior = vals[j0:k][rd[j0:k] < rd[k]]
        cut.append(np.percentile(prior, PCT) if len(prior) >= MINN else np.nan)
    mm["cutoff"] = cut
    sig = mm[np.isfinite(mm["cutoff"]) & (mm["sue"] >= mm["cutoff"])].copy()
    sig["i_e"] = sig["i_r"] + 1
    sig["i_x"] = sig["i_e"] + HOLD
    sig["entry"], sig["exit_day"] = days[sig["i_e"].to_numpy()], days[sig["i_x"].to_numpy()]
    sig = sig[(sig["entry"] >= START) & (sig["entry"] <= END) & (sig["exit_day"] <= END)]
    c2, ie, ix = sig["permno"].map(col).to_numpy(), sig["i_e"].to_numpy(), sig["i_x"].to_numpy()
    o = Ov[ie, c2]
    keep = np.isfinite(o) & np.isfinite(Cv[ie, c2])
    skipped = int((~keep).sum())
    sig, c2, ie, ix, o = sig[keep].copy(), c2[keep], ie[keep], ix[keep], o[keep]
    g = (Cv[ie, c2] / o) * (1 + grow(c2, ie, ix)) - 1
    dlm = {int(r.permno): (pd.Timestamp(r.dlstdt), float(r.dlret)) for r in dl.itertuples()}
    deli = np.array([p in dlm and e < dlm[p][0] <= x for p, e, x in zip(sig["permno"], sig["entry"], sig["exit_day"])])
    g = (1 + g) * (1 + np.array([dlm[p][1] if d else 0.0 for p, d in zip(sig["permno"], deli)])) - 1
    x1, x2 = g - 2 * COST, g - 4 * COST
    react_idx = mm.groupby("permno")["i_r"].apply(lambda s: set(np.concatenate([np.arange(i - 10, i + 11) for i in s])))
    wi = np.where((days >= START) & (days <= END))[0]
    rng = np.random.default_rng(26)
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
            if len(e):
                i0 = e[rng.integers(0, len(e), size=n)]
                parts.append(grow(col[p], i0, i0 + HOLD + 1) - 2 * COST)
        rand.append(float(np.nanmean(np.concatenate(parts))))
    wk = sig["entry"].dt.to_period("W").astype(str).to_numpy()
    gg = pd.DataFrame({"x": x1, "w": wk}).groupby("w")["x"].agg(["sum", "count"])
    idx = np.random.default_rng(260).integers(0, len(gg), size=(2000, len(gg)))
    bm = gg["sum"].to_numpy()[idx].sum(1) / gg["count"].to_numpy()[idx].sum(1)
    ci = [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]
    yrs = sig["entry"].dt.year.to_numpy()
    subs, pos = {}, 0
    for y0, y1 in SUBS:
        v = float(x1[(yrs >= y0) & (yrs <= y1)].mean()); subs[f"{y0}-{y1}"] = round(v * 100, 3); pos += int(v > 0)
    p90 = float(np.percentile(rand, 90))
    t21 = pd.read_parquet(os.path.join(DATA, "t21", "results", "t21_sealed_trades.parquet" if SEALED else "t21_trades.parquet"))
    k21 = set(zip(t21["permno"].astype(int), pd.to_datetime(t21["react"])))
    overlap = float(np.mean([(int(p), pd.Timestamp(r)) in k21 for p, r in zip(sig["permno"], sig["react"])]))
    res = {"test": "T26 sealed" if SEALED else "T26", "window": f"{sig['entry'].min().date()}..{sig['exit_day'].max().date()}",
           "events_with_sue": int(len(mm)), "trades": int(len(sig)), "skipped_no_open": skipped, "delisted_trades": int(deli.sum()),
           "mean_pct_1x": float(x1.mean() * 100), "mean_pct_2x": float(x2.mean() * 100), "ci90_pct": [v * 100 for v in ci],
           "win_rate": float((x1 > 0).mean()), "avg_win_pct": float(x1[x1 > 0].mean() * 100), "avg_loss_pct": float(x1[x1 <= 0].mean() * 100),
           "pf": float(x1[x1 > 0].sum() / -x1[x1 < 0].sum()), "mean_without_top10_pct": float(np.sort(x1)[:-10].mean() * 100),
           "random_p90_pct": p90 * 100, "random_median_pct": float(np.median(rand) * 100), "subperiods_pct": subs,
           "by_year_pct": {int(y): round(float(v) * 100, 3) for y, v in pd.Series(x1).groupby(yrs).mean().items()},
           "info_overlap_with_t21_trades": overlap,
           "checks": {"1_mean_pos_ci_excl_0": bool(x1.mean() > 0 and ci[0] > 0), "2_pos_4_of_5": bool(pos >= 4),
                      "subperiods_pos": f"{pos}/5", "3_beats_random_p90": bool(x1.mean() > p90), "4_pos_at_2x_cost": bool(x2.mean() > 0)}}
    res["pass"] = all(v for k, v in res["checks"].items() if k != "subperiods_pos")
    if SEALED:
        res.pop("checks"); res.pop("pass"); res.pop("subperiods_pct")
        res["sealed_pass"] = bool(x1.mean() > 0 and x1.mean() > np.median(rand))
    try:
        pv = pd.DataFrame({"permno": sig["permno"].to_numpy(), "entry": sig["entry"].to_numpy(),
                           "exit": days[np.minimum(ix + 1, len(days) - 1)], "entry_px": o, "r1": x1}).sort_values(["entry", "permno"])
        pv.to_parquet(os.path.join(b56.R_DIR, "t6_T26.parquet"), index=False)
        port, _ = b56.t6_portfolio("T26", days, C, O, ff, slots=5, alloc=600.0)
        port["dollars_per_year"] = 3000 * port["cagr"]
        res["portfolio_5x600"] = port
    except Exception as e:  # noqa: BLE001
        res["portfolio_5x600"] = f"{type(e).__name__}: {e}"
    sig.assign(r1=x1).to_parquet(os.path.join(R, f"{TAG}_trades.parquet"), index=False)
    with open(os.path.join(R, f"{TAG}_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
