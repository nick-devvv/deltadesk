"""T85 (A5): analyst estimate-revision momentum (REV6), top 10 of the 500 largest US stocks, monthly, open-to-open.

Pre-registration: TradingVault/Research/2026-12-04-t85-prereg.md (rules fixed before any data was pulled).
Usage: python3 backtest_t85.py            research, holding months 1995-01..2021-12 -> ~/trading/data/t85/t85_research.json
       T85_WINDOW=sealed python3 backtest_t85.py   ONCE, only after a research pass
Interpretation fixed before results: a REV6 term is valid when both monthly snapshots exist and share a fiscal year end;
a roll-over term (different fiscal year end) adds 0 and is not valid; at least 4 of 6 valid terms are needed. The monthly
snapshot is the last I/B/E/S statpers in the calendar month. Costs are charged on names that enter or leave (1/10 each);
drift re-weighting of kept names is not charged (T32 costs are a few bp). A stock with no price on the next rebalance
open is closed at its last close.
"""
import glob
import json
import os
from math import erf, sqrt

import numpy as np
import pandas as pd

WIN = os.environ.get("T85_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t85")
D = BASE if WIN == "research" else os.path.join(BASE, "sealed")
H0, H1 = {"research": ("1995-01", "2021-12"), "sealed": ("2022-01", "2025-12")}[WIN]
SUBS = {"research": [("1995", "2003"), ("2004", "2012"), ("2013", "2021")], "sealed": [("2022", "2023"), ("2024", "2025")]}[WIN]
TOPN, NPICK, MIN_PX, MIN_TERMS = 500, 10, 5.0, 4
HALF_SPREAD, FEE_BP = 0.005, 0.15e-4
N_RAND, N_BOOT, SEED, TRIALS = 1000, 10_000, 85, 113


def side_cost(px, mult=1.0):
    return mult * (HALF_SPREAD / px + FEE_BP)


def signals():
    ib = pd.read_parquet(os.path.join(D, "ibes.parquet"))
    lk = pd.read_parquet(os.path.join(D, "link.parquet"))
    lk = lk.dropna(subset=["permno"])
    lk["permno"] = lk["permno"].astype(int)
    m = ib.merge(lk, on="ticker")
    m = m[(m["statpers"] >= m["sdate"]) & (m["statpers"] <= m["edate"])]
    m = m.sort_values(["ticker", "statpers", "score"]).drop_duplicates(["ticker", "statpers"])
    m["ym"] = m["statpers"].dt.to_period("M")
    m = m.sort_values("statpers").drop_duplicates(["permno", "ym"], keep="last")
    mc = pd.read_parquet(os.path.join(D, "mcap.parquet"))
    mc["permno"] = mc["permno"].astype(int)
    mc["ym"] = mc["date"].dt.to_period("M")
    mc["prc"] = mc["prc"].astype(float).abs()
    mc["adj"] = mc["prc"] / mc["cfacpr"].astype(float).replace(0, np.nan)
    F = m.pivot(index="ym", columns="permno", values="meanest").astype(float)
    FY = m.pivot(index="ym", columns="permno", values="fpedats")
    P = mc.pivot(index="ym", columns="permno", values="adj")
    idx = pd.period_range(min(F.index.min(), P.index.min()), max(F.index.max(), P.index.max()), freq="M")
    cols = sorted(set(F.columns) | set(P.columns))
    F, FY, P = F.reindex(index=idx, columns=cols), FY.reindex(index=idx, columns=cols), P.reindex(index=idx, columns=cols)
    term = (F - F.shift(1)) / P.shift(1)
    same = FY.eq(FY.shift(1)) & FY.notna()
    valid = same & term.notna()
    term = term.where(valid, 0.0)
    rev6 = term.rolling(6, min_periods=6).sum()
    nvalid = valid.astype(int).rolling(6, min_periods=6).sum()
    rev6 = rev6.where(nvalid >= MIN_TERMS)
    mc["rank"] = mc.groupby("ym")["mv"].rank(ascending=False, method="first")
    uni = mc[(mc["rank"] <= TOPN) & (mc["prc"] >= MIN_PX)]
    universe = {ym: np.array(sorted(g["permno"])) for ym, g in uni.groupby("ym")}
    return rev6, universe


def daily():
    dsf = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(os.path.join(D, "dsf_*.parquet")))])
    for c in ("openprc", "prc", "ret", "cfacpr"):
        dsf[c] = pd.to_numeric(dsf[c], errors="coerce").astype(float)
    dsf["permno"] = dsf["permno"].astype(int)
    dsf = dsf.drop_duplicates(["permno", "date"])
    days = pd.DatetimeIndex(sorted(dsf["date"].unique()))
    O = dsf.pivot(index="date", columns="permno", values="openprc").reindex(days).abs()
    C = dsf.pivot(index="date", columns="permno", values="prc").reindex(days).abs()
    C = C.where(C > 0)
    O = O.where(O > 0)
    R = dsf.pivot(index="date", columns="permno", values="ret").reindex(days)
    CF = dsf.pivot(index="date", columns="permno", values="cfacpr").reindex(days)
    return days, O, C, R, CF


def month_returns(perms, i1, i2, O, C, R, CF, cum, col):
    """Open of session i1 to open of session i2 (exclusive holding through i2 - 1's close, then the i2 open)."""
    j = np.array([col[p] for p in perms])
    o1, c1 = O.values[i1, j], C.values[i1, j]
    g = c1 / o1 * np.exp(cum[i2, j] - cum[i1 + 1, j])
    o2, cprev = O.values[i2, j], C.values[i2 - 1, j]
    f2, fprev = CF.values[i2, j], CF.values[i2 - 1, j]
    gap = o2 * fprev / (cprev * f2)
    g = np.where(np.isnan(gap) | (gap <= 0), g, g * gap) - 1
    px_out = np.where(np.isnan(o2), cprev, o2)
    return g, o1, px_out


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    rev6, universe = signals()
    days, O, C, R, CF = daily()
    cum = np.vstack([np.zeros(R.shape[1]), np.cumsum(np.log1p(np.nan_to_num(R.values, nan=0.0)), axis=0)])
    col = {p: k for k, p in enumerate(O.columns)}
    first = pd.Series(days, index=days).groupby(days.to_period("M")).first()
    months = pd.period_range(H0, H1, freq="M")
    rng = np.random.default_rng(SEED)
    rows, prev, rand = [], set(), []
    for hm in months:
        t = hm - 1                                  # signal month-end
        if t not in universe or hm not in first.index or (hm + 1) not in first.index:
            continue
        i1, i2 = days.get_loc(first[hm]), days.get_loc(first[hm + 1])
        uni = [p for p in universe[t] if p in col and not np.isnan(O.values[i1, col[p]]) and not np.isnan(C.values[i1, col[p]])]
        s = rev6.loc[t, [p for p in uni if p in rev6.columns]].dropna() if t in rev6.index else pd.Series(dtype=float)
        if len(s) < NPICK:
            continue
        pick = s.sort_index().sort_values(ascending=False, kind="mergesort").index[:NPICK].tolist()
        g, pin, pout = month_returns(pick, i1, i2, O, C, R, CF, cum, col)
        new, kept = [p for p in pick if p not in prev], [p for p in pick if p in prev]
        cin = np.array([side_cost(pin[k]) for k, p in enumerate(pick) if p in new])
        # names leaving at this open were charged when they left: approximate with this month's entry price list
        gross = float(np.mean(g))
        c1 = (cin.sum() + len([p for p in prev if p not in pick]) * (HALF_SPREAD / np.nanmedian(pin) + FEE_BP)) / NPICK
        rows.append({"month": str(hm), "gross": gross, "cost": c1, "net": gross - c1, "net2": gross - 2 * c1,
                     "turnover": len(new) / NPICK, "uni_ew": None, "n_signal": int(len(s))})
        ug, uin, uout = month_returns(uni, i1, i2, O, C, R, CF, cum, col)
        unet = ug - side_cost(uin) - side_cost(uout)
        ok = ~np.isnan(unet)
        ug, unet = ug[ok], unet[ok]
        rows[-1]["uni_ew"] = float(np.mean(ug))
        rand.append(unet[rng.integers(0, len(unet), size=(N_RAND, NPICK))].mean(1))
        prev = set(pick)
    tr = pd.DataFrame(rows)
    rand = np.array(rand).T
    rmeans = rand.mean(1)
    v = tr["net"].values
    bi = np.random.default_rng(SEED).integers(0, len(v), size=(N_BOOT, len(v)))
    bm = v[bi].mean(1)
    lo, hi, lo90, hi90, sd = (float(np.quantile(bm, 0.025)), float(np.quantile(bm, 0.975)), float(np.quantile(bm, 0.05)),
                              float(np.quantile(bm, 0.95)), float(bm.std()))
    mean = float(v.mean())
    tt = mean / sd
    p = 2 * (1 - 0.5 * (1 + erf(abs(tt) / sqrt(2))))
    w, l = v[v > 0], v[v <= 0]
    eq = (1 + tr["net"]).cumprod()
    subs = {f"{a}-{b}": float(tr.loc[(tr["month"] >= f"{a}-01") & (tr["month"] <= f"{b}-12"), "net"].mean()) for a, b in SUBS}
    res = {"window": WIN, "months": int(len(tr)), "mean_month_net": mean, "mean_month_gross": float(tr["gross"].mean()),
           "mean_month_2x": float(tr["net2"].mean()), "mean_cost": float(tr["cost"].mean()), "turnover": float(tr["turnover"].mean()),
           "win_rate_months": float((v > 0).mean()), "avg_win": float(w.mean()), "avg_loss": float(l.mean()),
           "profit_factor": float(w.sum() / -l.sum()), "ci95": [lo, hi], "ci90": [lo90, hi90], "t": tt, "p": p,
           "bonferroni_p": min(1.0, p * TRIALS), "hlz_t3": bool(tt >= 3), "random_p50": float(np.quantile(rmeans, 0.5)),
           "random_p90": float(np.quantile(rmeans, 0.9)), "universe_ew_gross": float(tr["uni_ew"].mean()),
           "minus_universe": float((tr["net"] - tr["uni_ew"]).mean()), "subperiods": subs,
           "max_drawdown": float((eq / eq.cummax() - 1).min()), "cagr": float(eq.iloc[-1] ** (12 / len(tr)) - 1),
           "median_names_with_signal": float(tr["n_signal"].median())}
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_month_2x"] > 0, "4_two_of_three_subs": sum(x > 0 for x in subs.values()) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_month_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    tr.to_parquet(os.path.join(BASE, f"t85_{WIN}_months.parquet"), index=False)
    json.dump(res, open(os.path.join(BASE, f"t85_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(BASE, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
