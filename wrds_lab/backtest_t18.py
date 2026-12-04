"""T18 cross-asset ETF trend, long only, monthly (research window 2003-08..2021-12).

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t18-t19-prereg.md

Usage:
    python3 backtest_t18.py              # research -> ~/trading/data/t56/results/t18_summary.json
    T18_SEALED=1 python3 backtest_t18.py # ONLY after a research pass, once: 2022-01-03..2025-12-31

Details fixed BEFORE results (implementation of the prereg):
- 9 ETFs by CRSP permno (tickers checked against stocknames at load). Total return = CRSP ret (dividends in).
- Month-end = last trading day of the month. Signal and 63-day volatility use closes up to and including it.
- Eligible: the ETF has a close at the month-end 12 months earlier. Research starts at the first month-end where
  IEF, TLT and LQD are all eligible (2003-07-31), so holdings start 2003-08-01.
- Equal-risk slot w_i = (1/vol_i) / sum over eligible (1/vol_j). T18a holds w_i if 12m TR - 12m T-bill > 0;
  T18b holds w_i * (share of the 1/3/12m tests > 0). The rest sits in T-bills (CRSP/FF daily rf).
- Fills at the next trading day's open: the night before the open is earned with the old weights, the rest of the
  day with the new ones. Cost = 5 bp (2x: 10 bp) x sum |new - drifted| over ETFs. A missing open = no overnight move.
- Benchmark: the same slots always held (w_i), same fills and costs. Check 4 compares the strategy at 2x costs with
  the benchmark at 1x costs (the stricter reading).
- Random: each ETF's own on-values (over its eligible months) circularly shifted by an independent random offset;
  200 sets, seed 18; Sharpe at 1x costs.
- Sharpe = annualized mean daily excess over T-bills / std. CI: 1,000 bootstraps, 252-day circular blocks.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

SEALED = os.environ.get("T18_SEALED") == "1"
os.environ.setdefault("T56_DATA", "t6_sealed" if SEALED else "t56")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_t56 as b56  # noqa: E402

DATA = os.path.dirname(b56.D)
DIRS = ["t6_sealed", "t9_sealed"] if SEALED else ["t56", "t9"]
R_DIR = b56.R_DIR
TICK = {"SPY": 84398, "IWM": 88222, "EFA": 89129, "EEM": 89730, "IEF": 89469, "TLT": 89468, "LQD": 89467,
        "GLD": 90448, "IYR": 88294}
NAMES = list(TICK)
EVAL_END = pd.Timestamp("2025-12-31" if SEALED else "2021-12-31")
SEALED_START = pd.Timestamp("2022-01-03")
SUBS = [("2003-08", "2007"), ("2008", "2011"), ("2012", "2016"), ("2017", "2021")]
COST = 0.0005


def load():
    frames, names = [], []
    for d in DIRS:
        p = os.path.join(DATA, d)
        x = b56.f64(pd.read_parquet(os.path.join(p, "dsf.parquet")))
        x["permno"] = x["permno"].astype(int)
        frames.append(x[x["permno"].isin(TICK.values())])
        names.append(pd.read_parquet(os.path.join(p, "etf_names.parquet")))
    nm = pd.concat(names)
    for t, p in TICK.items():
        assert t in set(nm[nm["permno"].astype(int) == p]["ticker"]), f"{t} permno {p} not found"
    dsf = pd.concat(frames).drop_duplicates(["permno", "date"])
    dsf = b56.fix_v2_junction(dsf)
    days = pd.DatetimeIndex(sorted(pd.read_parquet(os.path.join(DATA, DIRS[0], "index.parquet"))["date"].unique()))
    f = dsf["cfacpr"].where(dsf["cfacpr"] > 0)
    dsf["C"], dsf["O"] = dsf["prc"].abs() / f, dsf["openprc"].abs() / f
    piv = lambda c: dsf.pivot(index="date", columns="permno", values=c).reindex(days)[list(TICK.values())]  # noqa: E731
    C, O, RET = piv("C"), piv("O"), piv("ret")
    C.columns = O.columns = RET.columns = NAMES
    ff = b56.f64(pd.read_parquet(os.path.join(DATA, DIRS[0], "ff.parquet"))).set_index("date")["rf"].reindex(days).fillna(0.0)
    return days, C, O, RET, ff


def signals(days, C, RET, ff):
    """Per month-end: eligibility, slot weights, 1/3/12m excess-return tests (closes up to that day only)."""
    s = pd.Series(days, index=days)
    me = pd.DatetimeIndex(s.groupby(days.to_period("M")).max().values)
    me = me[me <= EVAL_END]
    tr = (1 + RET.fillna(0)).cumprod().where(C.notna())  # NaN before an ETF exists
    rfi = (1 + ff).cumprod()
    vol = RET.rolling(63, min_periods=63).std()
    out = {}
    for k in range(12, len(me)):
        t = me[k]
        elig = tr.loc[me[k - 12]].notna() & tr.loc[t].notna() & vol.loc[t].notna()
        tests = {}
        for L in (1, 3, 12):
            p = me[k - L]
            tests[L] = (tr.loc[t] / tr.loc[p] - 1) - (rfi.loc[t] / rfi.loc[p] - 1) > 0
        inv = (1 / vol.loc[t]).where(elig, 0.0)
        w = inv / inv.sum() if inv.sum() > 0 else inv
        out[t] = {"elig": elig, "w": w.fillna(0.0), "a": tests[12].astype(float),
                  "b": (tests[1].astype(float) + tests[3].astype(float) + tests[12].astype(float)) / 3}
    return out


def simulate(days, C, O, RET, ff, targets, cost):
    """targets: {month_end: weight vector (Series over NAMES)}, applied at the next day's open. Returns daily returns
    from the first fill day, plus annual turnover."""
    ix = {d: i for i, d in enumerate(days)}
    reb = {}
    for t, w in targets.items():
        i = ix[t] + 1
        if i < len(days):
            reb[i] = w.reindex(NAMES).fillna(0.0).to_numpy()
    first = min(reb)
    Cv, Ov, Rv, rf = C.to_numpy(), O.to_numpy(), np.nan_to_num(RET.to_numpy()), ff.to_numpy()
    on = np.where(np.isfinite(Ov[1:]) & np.isfinite(Cv[:-1]), Ov[1:] / Cv[:-1] - 1, 0.0)
    on = np.vstack([np.zeros(len(NAMES)), np.nan_to_num(on)])
    w, cash = np.zeros(len(NAMES)), 1.0
    out, turn = [], 0.0
    last = ix[min(EVAL_END, days[-1])]
    for i in range(first, last + 1):
        if i in reb:
            g1v = w * (1 + on[i])
            g1 = g1v.sum() + cash
            wd = g1v / g1
            tw = reb[i]
            to = np.abs(tw - wd).sum()
            turn += to
            idr = (1 + Rv[i]) / (1 + on[i]) - 1
            g2v = tw * (1 + idr)
            tc = 1 - tw.sum()
            g2 = g2v.sum() + tc * (1 + rf[i])
            out.append(g1 * (1 - cost * to) * g2 - 1)
            w, cash = g2v / g2, tc * (1 + rf[i]) / g2
        else:
            gv = w * (1 + Rv[i])
            g = gv.sum() + cash * (1 + rf[i])
            out.append(g - 1)
            w, cash = gv / g, cash * (1 + rf[i]) / g
    r = pd.Series(out, index=days[first:last + 1])
    return r, turn / (len(r) / 252)


def sharpe(r, ff):
    ex = r - ff.reindex(r.index)
    return float(ex.mean() / ex.std() * np.sqrt(252))


def metrics(r, ff):
    eq = (1 + r).cumprod()
    return {"sharpe": sharpe(r, ff), "cagr": float(eq.iloc[-1] ** (252 / len(r)) - 1), "vol": float(r.std() * np.sqrt(252)),
            "max_dd": float((eq / eq.cummax() - 1).min()),
            "by_year": {int(y): round(float((1 + g).prod() - 1), 4) for y, g in r.groupby(r.index.year)}}


def boot_diff(a, b, ff, rng, n=1000, L=252):
    rfx = ff.reindex(a.index).to_numpy()
    a, b = a.to_numpy() - rfx, b.reindex(a.index).to_numpy() - rfx
    N, out = len(a), []
    for _ in range(n):
        s0 = rng.integers(0, N, size=int(np.ceil(N / L)))
        ix = (s0[:, None] + np.arange(L)[None, :]).ravel()[:N] % N
        out.append(a[ix].mean() / a[ix].std() * np.sqrt(252) - b[ix].mean() / b[ix].std() * np.sqrt(252))
    return [float(np.percentile(out, 5)), float(np.percentile(out, 95))]


def main():
    days, C, O, RET, ff = load()
    sig = signals(days, C, RET, ff)
    mes = sorted(sig)
    if SEALED:
        start_me = max(t for t in mes if t < SEALED_START)
    else:
        start_me = next(t for t in mes if all(sig[t]["elig"][n] for n in ("IEF", "TLT", "LQD")))
    mes = [t for t in mes if t >= start_me]
    bench_t = {t: sig[t]["w"] for t in mes}
    rb, to_b = simulate(days, C, O, RET, ff, bench_t, COST)
    rb2, _ = simulate(days, C, O, RET, ff, bench_t, 2 * COST)
    spy, _ = simulate(days, C, O, RET, ff, {t: pd.Series({"SPY": 1.0}) for t in mes}, COST)
    sixty, _ = simulate(days, C, O, RET, ff, {t: pd.Series({"SPY": 0.6, "IEF": 0.4}) for t in mes}, COST)
    sb = sharpe(rb, ff)
    rng = np.random.default_rng(18)
    res = {"test": "T18", "window": f"{'sealed' if SEALED else 'research'} {rb.index[0]:%Y-%m-%d}..{rb.index[-1]:%Y-%m-%d}",
           "first_signal_month_end": f"{start_me:%Y-%m-%d}", "days": len(rb),
           "benchmark": {**metrics(rb, ff), "turnover_per_yr": to_b, "sharpe_2x": sharpe(rb2, ff)},
           "spy_info": metrics(spy, ff), "sixty_forty_info": metrics(sixty, ff)}
    series = {}
    for name, key in (("T18a", "a"), ("T18b", "b")):
        tgt = {t: sig[t]["w"] * sig[t][key] for t in mes}
        r1, to = simulate(days, C, O, RET, ff, tgt, COST)
        r2, _ = simulate(days, C, O, RET, ff, tgt, 2 * COST)
        series[name] = r1
        m1 = metrics(r1, ff)
        invested = float(np.mean([tgt[t].sum() for t in mes]))
        ci = boot_diff(r1, rb, ff, rng)
        subs, won = {}, 0
        for a, b in SUBS:
            mk = (r1.index >= pd.Timestamp(a)) & (r1.index <= pd.Timestamp(f"{b}-12-31"))
            s_, b_ = sharpe(r1[mk], ff), sharpe(rb[mk], ff)
            subs[f"{a}..{b}"] = {"strategy": round(s_, 3), "benchmark": round(b_, 3)}
            won += int(s_ > b_)
        # random: shift each ETF's own on-values over its eligible months
        onv = pd.DataFrame({t: sig[t][key] for t in mes}).T
        elv = pd.DataFrame({t: sig[t]["elig"] for t in mes}).T
        rand = []
        if not SEALED:
            for _ in range(200):
                sh = onv.copy()
                for n in NAMES:
                    m = elv[n].to_numpy().astype(bool)
                    v = onv[n].to_numpy()[m]
                    if len(v) > 1:
                        col = sh[n].to_numpy().copy()
                        col[m] = np.roll(v, int(rng.integers(1, len(v))))
                        sh[n] = col
                rt, _ = simulate(days, C, O, RET, ff, {t: sig[t]["w"] * sh.loc[t] for t in mes}, COST)
                rand.append(sharpe(rt, ff))
        p90 = float(np.percentile(rand, 90)) if rand else None
        s1, s2 = m1["sharpe"], sharpe(r2, ff)
        res[name] = {"metrics_1x": m1, "sharpe_2x": s2, "turnover_per_yr": to, "avg_share_invested": invested,
                     "sharpe_diff_vs_benchmark": s1 - sb, "sharpe_diff_ci90": ci, "subperiods": subs,
                     "random_p90": p90, "random_median": float(np.median(rand)) if rand else None}
        if SEALED:
            res[name]["sealed_check_sharpe_ge_benchmark"] = bool(s1 >= sb)
        else:
            res[name]["checks"] = {"1_sharpe_gt_bench_ci_excl_0": bool(s1 > sb and ci[0] > 0),
                                   "2_beats_bench_3_of_4": bool(won >= 3), "subperiods_won": f"{won}/4",
                                   "3_beats_random_p90": bool(s1 > p90), "4_beats_bench_at_2x": bool(s2 > sb)}
            res[name]["pass"] = all(v for k, v in res[name]["checks"].items() if k != "subperiods_won")
    if not SEALED:   # desk view (information): equal-risk blend with T6 R2 and T12a, on common days
        try:
            import backtest_t12 as b12
            d6, C6, O6, _, _, ff6, _ = b56.panels()
            _, r6 = b56.t6_portfolio("R2", d6, C6, O6, ff6)
            _, d12, _ = b12.simulate(b12.load(), True, 1.0)
            d12.index = pd.DatetimeIndex(d12.index)
            base = pd.DataFrame({"t6": r6 - ff.reindex(r6.index).fillna(0), "t12a": d12})
            desk = {}
            for name, r in series.items():
                x = pd.concat([base, (r - ff.reindex(r.index)).rename("t18")], axis=1).dropna()
                def bl(cols):
                    w = 1 / x[cols].std()
                    b = (x[cols] * w).sum(axis=1) / w.sum()
                    return float(b.mean() / b.std() * np.sqrt(252))
                desk[name] = {"days": len(x), "corr": x.corr().round(3).to_dict(),
                              "blend_t6_t12a": bl(["t6", "t12a"]), "blend_t6_t12a_t18": bl(["t6", "t12a", "t18"])}
            res["desk_info"] = desk
        except Exception as e:  # noqa: BLE001
            res["desk_info"] = f"{type(e).__name__}: {e}"
    fn = "t18_sealed_summary.json" if SEALED else "t18_summary.json"
    pd.DataFrame({"benchmark": rb, **series}).to_parquet(os.path.join(R_DIR, fn.replace("summary.json", "daily.parquet")))
    with open(os.path.join(R_DIR, fn), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
