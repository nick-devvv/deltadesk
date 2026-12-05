"""T22 same-calendar-month seasonality (Heston & Sadka 2008) on S&P 500 shares, long only, monthly.

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t21-t22-prereg.md
Usage: python3 backtest_t22.py           (research: holding months 2000-01..2021-12) -> ~/trading/data/t22/results/
       T22_SEALED=1 python3 backtest_t22.py   ONLY after a research pass, once: 2022-01..2025-12

Details fixed BEFORE results (implementation of the prereg):
- Monthly return = product of (1 + CRSP daily ret) in the calendar month, times (1 + dlret) if delisted in it;
  defined only with >= 15 daily returns in the month (a delisting month counts if it has any).
- Eligible at month-end t: S&P 500 member on t's last trading day, monthly returns defined in the target calendar
  month of each of the past 5 years (t+1-12k, k=1..5). Signal = their mean.
- Portfolio = top 10% by signal (ceil), equal weight, held from t's close to the next month-end close; a stock with no
  return in the holding month earns 0. Benchmark = all eligible, equal weight.
- Costs: 10 bp x sum |new weight - drifted weight| at each rebalance (2x = 20 bp). Check 4 compares the strategy at
  2x with the benchmark at 1x.
- CI: 2,000 bootstraps of months, 12-month circular blocks, 90%. Random: 200 sets, each month the same number of
  stocks drawn from the eligible list, same costs, seed 22.
- Daily series (for the desk blend, info): the month's weights drift with daily returns.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

SEALED = os.environ.get("T22_SEALED") == "1"
os.environ.setdefault("T56_DATA", "t56")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_t56 as b56  # noqa: E402

DATA = os.path.dirname(b56.D)
R = os.path.join(DATA, "t22", "results")
os.makedirs(R, exist_ok=True)
H0, H1 = ("2022-01", "2025-12") if SEALED else ("2000-01", "2021-12")
SUBS = [("2000-01", "2004-12"), ("2005-01", "2009-12"), ("2010-01", "2015-12"), ("2016-01", "2021-12")]
COST = 0.001


def load():
    dirs = ["t56", "t6_sealed"] if SEALED else ["t56"]
    fr, sp, dl, ix, ffs = [], [], [], [], []
    for d in dirs:
        p = os.path.join(DATA, d)
        x = b56.f64(pd.read_parquet(os.path.join(p, "dsf.parquet"), columns=["permno", "date", "ret", "cfacpr", "prc", "openprc", "vol"]))
        fr.append(x)
        sp.append(pd.read_parquet(os.path.join(p, "sp500.parquet")))
        dl.append(b56.f64(pd.read_parquet(os.path.join(p, "delist.parquet"))))
        ix.append(pd.read_parquet(os.path.join(p, "index.parquet"))[["date"]])
        ffs.append(b56.f64(pd.read_parquet(os.path.join(p, "ff.parquet"))))
    dsf = pd.concat(fr); dsf["permno"] = dsf["permno"].astype(int)
    dsf = dsf.drop_duplicates(["permno", "date"], keep="last")
    days = pd.DatetimeIndex(sorted(pd.concat(ix)["date"].unique()))
    RET = dsf.pivot(index="date", columns="permno", values="ret").reindex(days)
    spl = pd.concat(sp).drop_duplicates(); spl["permno"] = spl["permno"].astype(int)
    dlx = pd.concat(dl).dropna(subset=["dlret"]).drop_duplicates("permno", keep="last")
    ff = pd.concat(ffs).drop_duplicates("date", keep="last").set_index("date")["rf"].reindex(days).fillna(0.0)
    return days, RET, spl, dlx, ff


def monthly(days, RET, dlx):
    per = days.to_period("M")
    g = (1 + RET).groupby(per)
    n = RET.notna().groupby(per).sum()
    M = g.prod(min_count=1) - 1
    M = M.where(n >= 15)
    for r in dlx.itertuples():
        p = int(r.permno)
        if p not in M.columns:
            continue
        m = pd.Timestamp(r.dlstdt).to_period("M")
        if m in M.index:
            base = M.at[m, p]
            raw = (g.prod(min_count=1) - 1).at[m, p] if n.at[m, p] > 0 else 0.0
            raw = 0.0 if raw != raw else raw
            M.at[m, p] = (1 + raw) * (1 + float(r.dlret)) - 1
    return M


def run_port(M, weights, cost):
    """weights: {month_t (Period): Series of target weights for month t+1}. Returns monthly returns indexed by t+1."""
    out, prev = {}, None
    for t in sorted(weights):
        h = t + 1
        if h not in M.index:
            continue
        w = weights[t]
        to = w.abs().sum() if prev is None else w.sub(prev, fill_value=0).abs().sum()
        r = M.loc[h, w.index].fillna(0.0)
        gross = float((w * r).sum())
        out[h] = gross - cost * to
        drift = w * (1 + r)
        prev = drift / drift.sum() if drift.sum() > 0 else drift
    return pd.Series(out)


def main():
    days, RET, spl, dlx, ff = load()
    M = monthly(days, RET, dlx)
    per = days.to_period("M")
    last_day = pd.Series(days, index=days).groupby(per).max()
    months = [m for m in M.index if pd.Period(H0, "M") <= m + 1 <= pd.Period(H1, "M")]
    W, WB, elig_lists = {}, {}, {}
    for t in months:
        d = last_day[t]
        mem = spl[(spl["start"] <= d) & (spl["ending"] >= d)]["permno"].to_numpy()
        mem = [p for p in mem if p in M.columns]
        lags = [t + 1 - 12 * k for k in range(1, 6)]
        if any(l not in M.index for l in lags):
            continue
        hist = M.loc[lags, mem]
        ok = hist.notna().all()
        s = hist.loc[:, ok].mean()
        if len(s) < 50:
            continue
        n = int(np.ceil(0.1 * len(s)))
        top = s.sort_values(ascending=False, kind="stable").index[:n]
        W[t] = pd.Series(1.0 / n, index=top)
        WB[t] = pd.Series(1.0 / len(s), index=s.index)
        elig_lists[t] = s.index.to_numpy()
    rs, rs2 = run_port(M, W, COST), run_port(M, W, 2 * COST)
    rb = run_port(M, WB, COST)
    ex, ex2 = (rs - rb).dropna(), (rs2 - rb).dropna()
    rng = np.random.default_rng(22)
    x = ex.to_numpy(); N, L = len(x), 12
    bs = []
    for _ in range(2000):
        s0 = rng.integers(0, N, size=int(np.ceil(N / L)))
        ii = (s0[:, None] + np.arange(L)[None, :]).ravel()[:N] % N
        bs.append(x[ii].mean())
    ci = [float(np.percentile(bs, 5)), float(np.percentile(bs, 95))]
    res = {"test": "T22", "window": f"{'sealed' if SEALED else 'research'} {ex.index[0]}..{ex.index[-1]}", "months": len(ex),
           "avg_eligible": float(np.mean([len(v) for v in elig_lists.values()])), "avg_holdings": float(np.mean([len(v) for v in W.values()])),
           "mean_monthly_excess_pct_1x": float(ex.mean() * 100), "mean_monthly_excess_pct_2x": float(ex2.mean() * 100),
           "ci90_pct": [v * 100 for v in ci], "strategy_mean_monthly_pct": float(rs.mean() * 100), "benchmark_mean_monthly_pct": float(rb.mean() * 100),
           "excess_by_year_pct": {int(y): round(float(v) * 100, 3) for y, v in ex.groupby(ex.index.year).sum().items()}}
    rf_m = ff.groupby(per).sum()
    for nm, r in (("strategy", rs), ("benchmark", rb)):
        e = r - rf_m.reindex(r.index).fillna(0)
        eq = (1 + r).cumprod()
        res[f"{nm}_info"] = {"sharpe": float(e.mean() / e.std() * np.sqrt(12)), "cagr": float(eq.iloc[-1] ** (12 / len(r)) - 1),
                             "max_dd": float((eq / eq.cummax() - 1).min())}
    if SEALED:
        res["sealed_pass_excess_pos"] = bool(ex.mean() > 0)
    else:
        subs, won = {}, 0
        for a, b in SUBS:
            m = (ex.index >= pd.Period(a, "M")) & (ex.index <= pd.Period(b, "M"))
            v = float(ex[m].mean()); subs[f"{a}..{b}"] = round(v * 100, 3); won += int(v > 0)
        rand = []
        for _ in range(200):
            WR = {t: pd.Series(1.0 / len(W[t]), index=rng.choice(elig_lists[t], size=len(W[t]), replace=False)) for t in W}
            rand.append(float((run_port(M, WR, COST) - rb).dropna().mean()))
        p90 = float(np.percentile(rand, 90))
        res.update({"subperiods_excess_pct": subs, "random_p90_pct": p90 * 100, "random_median_pct": float(np.median(rand) * 100)})
        res["checks"] = {"1_excess_pos_ci_excl_0": bool(ex.mean() > 0 and ci[0] > 0), "2_beats_bench_3_of_4": bool(won >= 3),
                         "subperiods_won": f"{won}/4", "3_beats_random_p90": bool(ex.mean() > p90),
                         "4_beats_bench_at_2x": bool(ex2.mean() > 0)}
        res["pass"] = all(v for k, v in res["checks"].items() if k != "subperiods_won")
        # $3k view: top 10 only
        W10 = {t: pd.Series(0.1, index=W[t].index[:10]) for t in W}
        r10 = run_port(M, W10, COST)
        res["info_3k_top10"] = {"mean_monthly_pct": float(r10.mean() * 100), "excess_vs_bench_pct": float((r10 - rb).dropna().mean() * 100),
                                "dollars_per_year": float(3000 * ((1 + r10).prod() ** (12 / len(r10)) - 1))}
    pd.DataFrame({"strategy": rs, "benchmark": rb, "strategy_2x": rs2}).to_parquet(os.path.join(R, f"t22{'_sealed' if SEALED else ''}_monthly.parquet"))
    with open(os.path.join(R, f"t22{'_sealed' if SEALED else ''}_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
