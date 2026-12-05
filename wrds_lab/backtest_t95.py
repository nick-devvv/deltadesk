"""T95: cross-sectional ML stock book on CRSP with Alpha158-style factors, top 5 of the 1,000 largest, monthly.

Pre-registration: TradingVault/Research/2026-12-04-t95-prereg.md (written before any data was pulled; Nick approved
the plan as written). Factors are rebuilt here from the published Alpha158 formula list (Qlib, MIT license, cited); no
Qlib code is copied and the qlib package is not used. Model: scikit-learn HistGradientBoostingRegressor (BSD).
- Universe: each month-end, share codes 10/11, close >= $5, the 1,000 largest (pull_t95.py).
- 158 factors on the month's last trading day from split-adjusted daily open/high/low/close/volume (VWAP = (H+L+C)/3,
  CRSP has none), each ranked 0-1 across that month's universe.
- Label: return from the next month's first open to the following month's first open (daily total returns in between),
  ranked 0-1 across stocks. A name with no exit open is closed at its last close. The last research month (Dec 2021)
  exits at the 2021-12-31 close so no 2022 (sealed) price is used.
- Model fixed: max_iter 200, learning_rate 0.05, max_leaf_nodes 31, min_samples_leaf 200, l2 1.0, random_state 95,
  early_stopping off (so all 200 rounds run, as pre-registered). Retrained each January on feature months
  1992-01 .. November of the prior year (label known before the test year starts).
- Book: top 5 scores, equal weight ($600 each at $3k), first open of the month to the next month's first open; T32
  costs ($0.005/share half-spread + 0.15 bp per side) on names entering and leaving. Random control: 5 random names
  from the same universe, entering and leaving each month, 1,000 draws.
Trial number = running count when scored (131); Bonferroni x 131.
Usage: python3 wrds_lab/backtest_t95.py      (research; the sealed run needs research_pass.flag and the sealed pull)
"""
import json
import math
import os
import sys

import numpy as np
import pandas as pd

WIN = os.environ.get("T95_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t95")
TRIALS, SEED, N_RAND, N_BOOT, TOPN = 131, 95, 1000, 10_000, 5
HALF_SPREAD, BP = 0.005, 0.15e-4
WINDOWS = (5, 10, 20, 30, 60)
LOOK = 61                       # rows needed: today + 60 back (ROC60 = close 60 days ago)
E = 1e-12
PERIODS = (("1997-2003", 1997, 2003), ("2004-2012", 2004, 2012), ("2013-2021", 2013, 2021))
SEALED_YEARS = (("2022", 2022, 2022), ("2023", 2023, 2023), ("2024", 2024, 2024), ("2025", 2025, 2025))
V2_ADJ = os.environ.get("T95_V2_ADJ", "div")   # set from the split check before the sealed run
FIRST_TEST_YEAR, LAST_TEST_YEAR = 1997, 2021


def _corr(a, b):
    """Column-wise Pearson correlation of (w, N) arrays; NaN if any value missing or zero variance."""
    am, bm = a - a.mean(0), b - b.mean(0)
    den = np.sqrt((am ** 2).sum(0) * (bm ** 2).sum(0))
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 0, (am * bm).sum(0) / den, np.nan)


def factor_names():
    k = ["KMID", "KLEN", "KMID2", "KUP", "KUP2", "KLOW", "KLOW2", "KSFT", "KSFT2", "OPEN0", "HIGH0", "LOW0", "VWAP0"]
    ops = ["ROC", "MA", "STD", "BETA", "RSQR", "RESI", "MAX", "MIN", "QTLU", "QTLD", "RANK", "RSV", "IMAX", "IMIN",
           "IMXD", "CORR", "CORD", "CNTP", "CNTN", "CNTD", "SUMP", "SUMN", "SUMD", "VMA", "VSTD", "WVMA", "VSUMP",
           "VSUMN", "VSUMD"]
    return k + [f"{o}{d}" for o in ops for d in WINDOWS]


def factors(O, H, L, C, V):
    """Alpha158-style factors for N stocks from (61, N) arrays whose LAST row is the scoring day. Uses no later data."""
    o, h, l, c, v = O[-1], H[-1], L[-1], C[-1], V[-1]
    with np.errstate(invalid="ignore", divide="ignore"):
        F = {"KMID": (c - o) / o, "KLEN": (h - l) / o, "KMID2": (c - o) / (h - l + E),
             "KUP": (h - np.maximum(o, c)) / o, "KUP2": (h - np.maximum(o, c)) / (h - l + E),
             "KLOW": (np.minimum(o, c) - l) / o, "KLOW2": (np.minimum(o, c) - l) / (h - l + E),
             "KSFT": (2 * c - h - l) / o, "KSFT2": (2 * c - h - l) / (h - l + E),
             "OPEN0": o / c, "HIGH0": h / c, "LOW0": l / c, "VWAP0": ((h + l + c) / 3) / c}
        dC = C[1:] - C[:-1]
        r1 = C[1:] / C[:-1]
        dV = V[1:] - V[:-1]
        lv = np.log(V + 1)
        vr = np.log(V[1:] / V[:-1] + 1)
        wv = np.abs(r1 - 1) * V[1:]
        for d in WINDOWS:
            Cw, Hw, Lw, Vw = C[-d:], H[-d:], L[-d:], V[-d:]
            t = np.arange(d, dtype=float)[:, None]
            tm = t - t.mean()
            slope = (tm * (Cw - Cw.mean(0))).sum(0) / (tm ** 2).sum()
            icpt = Cw.mean(0) - slope * t.mean()
            hi, lo = np.max(Hw, 0), np.min(Lw, 0)
            dc, dv = dC[-d:], dV[-d:]
            F[f"ROC{d}"] = C[-1 - d] / c
            F[f"MA{d}"] = Cw.mean(0) / c
            F[f"STD{d}"] = Cw.std(0, ddof=1) / c
            F[f"BETA{d}"] = slope / c
            F[f"RSQR{d}"] = _corr(np.broadcast_to(t, Cw.shape), Cw) ** 2
            F[f"RESI{d}"] = (c - (icpt + slope * (d - 1))) / c
            F[f"MAX{d}"] = hi / c
            F[f"MIN{d}"] = lo / c
            F[f"QTLU{d}"] = np.quantile(Cw, 0.8, axis=0) / c
            F[f"QTLD{d}"] = np.quantile(Cw, 0.2, axis=0) / c
            F[f"RANK{d}"] = ((Cw < c).sum(0) + ((Cw == c).sum(0) + 1) / 2) / d
            F[f"RSV{d}"] = (c - lo) / (hi - lo + E)
            imax = np.where(np.isnan(Hw).any(0), np.nan, np.argmax(np.nan_to_num(Hw, nan=-np.inf), 0) + 1.0)
            imin = np.where(np.isnan(Lw).any(0), np.nan, np.argmin(np.nan_to_num(Lw, nan=np.inf), 0) + 1.0)
            F[f"IMAX{d}"], F[f"IMIN{d}"], F[f"IMXD{d}"] = imax / d, imin / d, (imax - imin) / d
            F[f"CORR{d}"] = _corr(Cw, lv[-d:])
            F[f"CORD{d}"] = _corr(r1[-d:], vr[-d:])
            F[f"CNTP{d}"] = (dc > 0).mean(0)
            F[f"CNTN{d}"] = (dc < 0).mean(0)
            F[f"CNTD{d}"] = F[f"CNTP{d}"] - F[f"CNTN{d}"]
            ab = np.abs(dc).sum(0) + E
            F[f"SUMP{d}"] = np.maximum(dc, 0).sum(0) / ab
            F[f"SUMN{d}"] = np.maximum(-dc, 0).sum(0) / ab
            F[f"SUMD{d}"] = F[f"SUMP{d}"] - F[f"SUMN{d}"]
            F[f"VMA{d}"] = Vw.mean(0) / (v + E)
            F[f"VSTD{d}"] = Vw.std(0, ddof=1) / (v + E)
            F[f"WVMA{d}"] = wv[-d:].std(0, ddof=1) / (wv[-d:].mean(0) + E)
            avb = np.abs(dv).sum(0) + E
            F[f"VSUMP{d}"] = np.maximum(dv, 0).sum(0) / avb
            F[f"VSUMN{d}"] = np.maximum(-dv, 0).sum(0) / avb
            F[f"VSUMD{d}"] = F[f"VSUMP{d}"] - F[f"VSUMN{d}"]
    return F


def panels(dsf, adj="div"):
    """adj: "div" = legacy CRSP (price / cfacpr); "mul" = CRSP v2 if its cumulative factor multiplies (checked on a split)."""
    d = dsf.copy()
    d["date"] = pd.to_datetime(d["date"])
    f = d["cfacpr"].where(d["cfacpr"] > 0)
    fs = d["cfacshr"].where(d["cfacshr"] > 0)
    if adj == "mul":
        f, fs = 1.0 / f, 1.0 / fs
    d["O"] = d["openprc"].abs() / f
    d["H"] = d["askhi"].abs() / f
    d["L"] = d["bidlo"].abs() / f
    d["C"] = d["prc"].abs() / f
    d["V"] = d["vol"] * fs
    d["RO"], d["RC"] = d["openprc"].abs(), d["prc"].abs()
    d.loc[d["prc"].isna() | (d["prc"] == 0), ["C", "RC"]] = np.nan
    days = pd.DatetimeIndex(sorted(d["date"].unique()))
    perms = np.array(sorted(d["permno"].astype(int).unique()))
    P = {}
    for k in ("O", "H", "L", "C", "V", "ret", "RO", "RC"):
        P[k] = d.pivot_table(index="date", columns="permno", values=k, aggfunc="last").reindex(index=days, columns=perms).to_numpy(float)
    bad = (P["H"] < P["L"]) | np.isnan(P["H"]) | np.isnan(P["L"])
    P["H"] = np.where(bad, np.fmax(P["C"], P["O"]), P["H"])          # no high/low printed: fall back to open/close
    P["L"] = np.where(bad, np.fmin(P["C"], P["O"]), P["L"])
    return days, perms, P


def hold_return(P, cols, t1, t2, last):
    """Gross return per column from the open of day t1 to the open of day t2 (or the last close), plus raw prices."""
    O, C, R = P["O"][:, cols], P["C"][:, cols], P["ret"][:, cols]
    entry_open = O[t1]
    first = np.where(np.isnan(entry_open), 1.0, C[t1] / entry_open)
    mid = np.nanprod(np.where(np.isnan(R[t1 + 1:t2]), 0.0, R[t1 + 1:t2]) + 1.0, axis=0) if t2 > t1 + 1 else np.ones(len(cols))
    if t2 <= last:
        lastc = C[t2 - 1]
        exit_open = O[t2]
        tail = np.where(np.isnan(exit_open) | np.isnan(lastc), 1.0, exit_open / lastc)
        raw_exit = np.where(np.isnan(P["RO"][t2, cols]), P["RC"][t2 - 1, cols], P["RO"][t2, cols])
    else:
        tail = np.ones(len(cols))
        raw_exit = P["RC"][last, cols]
    g = first * mid * tail - 1.0
    raw_entry = np.where(np.isnan(P["RO"][t1, cols]), P["RC"][t1, cols], P["RO"][t1, cols])
    # a name that stopped trading: the last valid close is its exit (mid treats missing returns as 0)
    return g, raw_entry, raw_exit


def side_cost(px, mult=1.0):
    with np.errstate(invalid="ignore", divide="ignore"):
        return mult * (HALF_SPREAD / px + BP)


def build(days, perms, P, uni):
    """Rows per (month-end, permno in universe): ranked factors, ranked label, gross return, raw prices."""
    pos = {p: i for i, p in enumerate(perms)}
    dix = {d: i for i, d in enumerate(days)}
    months = sorted(uni["date"].unique())
    last = len(days) - 1
    names = factor_names()
    out = []
    for k, me in enumerate(months):
        me = pd.Timestamp(me)
        if me not in dix:
            continue
        i = dix[me]
        if i + 1 > last or i + 1 < LOOK:
            continue
        cols = np.array([pos[p] for p in uni.loc[uni["date"] == me, "permno"].astype(int) if p in pos])
        sl = slice(i - LOOK + 1, i + 1)
        F = factors(P["O"][sl, cols], P["H"][sl, cols], P["L"][sl, cols], P["C"][sl, cols], P["V"][sl, cols])
        nxt = pd.Timestamp(months[k + 1]) if k + 1 < len(months) else None
        t2 = dix[nxt] + 1 if nxt is not None and nxt in dix else last + 1
        g, re_, rx = hold_return(P, cols, i + 1, t2, last)
        df = pd.DataFrame({n: F[n] for n in names})
        df = df.rank(pct=True)                        # each factor ranked 0-1 across this month's universe
        df["permno"], df["me"], df["gross"], df["raw_entry"], df["raw_exit"] = perms[cols], me, g, re_, rx
        df["tradable"] = ~np.isnan(P["RO"][i + 1, cols]) | ~np.isnan(P["RC"][i + 1, cols])
        df["label"] = pd.Series(g).rank(pct=True).to_numpy()
        out.append(df)
    return pd.concat(out, ignore_index=True), names


def boot_ci(v, lv, seed):
    idx = np.random.default_rng(seed).integers(0, len(v), size=(N_BOOT, len(v)))
    m = v[idx].mean(1)
    a = (1 - lv) / 2
    return float(np.quantile(m, a)), float(np.quantile(m, 1 - a))


def main():
    if WIN != "research" and not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    from sklearn.ensemble import HistGradientBoostingRegressor
    uni = pd.read_parquet(os.path.join(BASE, "universe.parquet"))
    uni["date"] = pd.to_datetime(uni["date"])
    days, perms, P = panels(pd.read_parquet(os.path.join(BASE, "dsf.parquet")))
    X, names = build(days, perms, P, uni)
    del P
    years = range(FIRST_TEST_YEAR, LAST_TEST_YEAR + 1)
    X["sealed_rows"] = False
    if WIN == "sealed":
        # research rows (legacy CRSP) are training data only, up to the 2021-11 month-end; sealed rows from CRSP v2
        X = X[X["me"] <= pd.Timestamp("2021-11-30")]
        su = pd.read_parquet(os.path.join(BASE, "sealed", "universe2.parquet"))
        su["date"] = pd.to_datetime(su["date"])
        sd, sp, SP = panels(pd.read_parquet(os.path.join(BASE, "sealed", "dsf2.parquet")), adj=V2_ADJ)
        XS, _ = build(sd, sp, SP, su)
        del SP
        XS = XS[XS["me"] >= pd.Timestamp("2021-12-01")]
        XS["sealed_rows"] = True
        X = pd.concat([X, XS], ignore_index=True)
        years = range(2022, 2026)
    X["hold_year"] = (X["me"] + pd.offsets.MonthBegin(1)).dt.year
    X["hold_month"] = (X["me"] + pd.offsets.MonthBegin(1)).dt.to_period("M")
    X["score"] = np.nan
    for y in years:
        tr = X[(X["me"] >= pd.Timestamp("1992-01-01")) & (X["me"] <= pd.Timestamp(f"{y - 1}-11-30")) & X["label"].notna()]
        te = (X["hold_year"] == y) & (X["sealed_rows"] == (WIN == "sealed"))
        mdl = HistGradientBoostingRegressor(max_iter=200, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=200,
                                            l2_regularization=1.0, random_state=SEED, early_stopping=False)
        mdl.fit(tr[names].to_numpy(np.float32), tr["label"].to_numpy())
        X.loc[te, "score"] = mdl.predict(X.loc[te, names].to_numpy(np.float32))
        print(f"{y}: trained on {len(tr)} rows, scored {int(te.sum())}", flush=True)
    T = X[X["score"].notna() & X["tradable"]].copy()
    months = sorted(T["hold_month"].unique())
    rng = np.random.default_rng(SEED)
    book, prev, rows, rnd, ic, ew, top20, top20_prev = {}, set(), [], np.zeros((N_RAND, len(months))), [], [], [], set()
    picks = {m: T[T["hold_month"] == m].nlargest(TOPN, "score") for m in months}
    picks20 = {m: T[T["hold_month"] == m].nlargest(20, "score") for m in months}
    for j, m in enumerate(months):
        g = T[T["hold_month"] == m]
        nxt = set(picks[months[j + 1]]["permno"]) if j + 1 < len(months) else set()
        nxt20 = set(picks20[months[j + 1]]["permno"]) if j + 1 < len(months) else set()

        def net(pk, before, after, mult):
            enter = ~pk["permno"].isin(before)
            leave = ~pk["permno"].isin(after)
            c = side_cost(pk["raw_entry"].to_numpy(), mult) * enter + side_cost(pk["raw_exit"].to_numpy(), mult) * leave
            return float((pk["gross"].to_numpy() - np.nan_to_num(c)).mean()), int(enter.sum())

        pk = picks[m]
        r1, n_new = net(pk, prev, nxt, 1.0)
        r2, _ = net(pk, prev, nxt, 2.0)
        r20, _ = net(picks20[m], top20_prev, nxt20, 1.0)
        rows.append({"month": str(m), "net": r1, "net_2x": r2, "gross": float(pk["gross"].mean()), "new_names": n_new,
                     "ew_universe": float(g["gross"].mean()), "top20_net": r20,
                     "picks_over_600": int((pk["raw_entry"] > 600).sum()), "permnos": list(map(int, pk["permno"]))})
        ic.append(float(pd.Series(g["score"].to_numpy()).corr(pd.Series(g["gross"].to_numpy()), method="spearman")))
        gg, ce, cx = g["gross"].to_numpy(), np.nan_to_num(side_cost(g["raw_entry"].to_numpy())), np.nan_to_num(side_cost(g["raw_exit"].to_numpy()))
        k = np.array([rng.choice(len(g), size=TOPN, replace=False) for _ in range(N_RAND)])
        rnd[:, j] = (gg[k] - ce[k] - cx[k]).mean(1)
        prev, top20_prev = set(pk["permno"]), set(picks20[m]["permno"])
    M = pd.DataFrame(rows)
    v = M["net"].to_numpy()
    mean = float(v.mean())
    sd = float(v.std(ddof=1))
    tt = mean / (sd / math.sqrt(len(v)))
    p = float(2 * (1 - 0.5 * (1 + math.erf(abs(tt) / math.sqrt(2)))))
    lo, hi = boot_ci(v, 0.95, SEED)
    lo90, hi90 = boot_ci(v, 0.90, SEED)
    rmeans = rnd.mean(1)
    yr = pd.PeriodIndex(M["month"], freq="M").year
    sub = {n: float(M.loc[(yr >= a) & (yr <= b), "net"].mean()) for n, a, b in (PERIODS if WIN == "research" else SEALED_YEARS)}
    cum = np.cumprod(1 + v)
    res = {"window": WIN, "months": int(len(M)), "first_month": M["month"].iloc[0], "last_month": M["month"].iloc[-1],
           "mean_monthly_net": mean, "mean_monthly_net_2x": float(M["net_2x"].mean()), "mean_monthly_gross": float(M["gross"].mean()),
           "ci95": [lo, hi], "ci90": [lo90, hi90], "t": tt, "p": p, "bonferroni_p": min(1.0, p * TRIALS), "hlz_t3": bool(tt >= 3),
           "sharpe_annual": float(mean / sd * math.sqrt(12)), "random_p50": float(np.quantile(rmeans, 0.5)),
           "random_p90": float(np.quantile(rmeans, 0.9)), "sub_periods": sub,
           "info_top5_minus_ew_universe": float((M["net"] - M["ew_universe"]).mean()),
           "info_ew_universe_mean": float(M["ew_universe"].mean()),
           "info_ic_mean": float(np.nanmean(ic)), "info_ic_t": float(np.nanmean(ic) / (np.nanstd(ic, ddof=1) / math.sqrt(np.sum(~np.isnan(ic))))),
           "info_turnover_names_per_month": float(M["new_names"].mean()),
           "info_max_drawdown": float((cum / np.maximum.accumulate(cum) - 1).min()),
           "info_months_with_a_pick_over_600_per_share": int((M["picks_over_600"] > 0).sum()),
           "info_top20_mean_net": float(M["top20_net"].mean()), "trials_bonferroni": TRIALS}
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_monthly_net_2x"] > 0, "4_two_of_three_periods": sum(x > 0 for x in sub.values()) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_monthly_net_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    M.to_parquet(os.path.join(BASE, f"t95_{WIN}_months.parquet"), index=False)
    json.dump(res, open(os.path.join(BASE, f"t95_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(BASE, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    sys.exit(main())
