"""T20 equal-risk 9-ETF mix as a third desk sleeve (next to T6 R2 + T12a).

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t20-prereg.md

Usage:
    python3 backtest_t20.py              # research 2003-09-10..2021-12-31 (in-sample) -> t56/results/t20_summary.json
    T20_SEALED=1 python3 backtest_t20.py # ONLY after a research pass, once: 2022-01-03..2025-12-31

Details fixed BEFORE results (implementation of the prereg):
- T20 = backtest_t18's benchmark (signals()/simulate() unchanged, benchmark targets, 5 bp/side; 2x = 10 bp).
- ETF data: research t56 + t9. Sealed: t56 + t9 + t6_sealed + t9_sealed joined (the pre-2022 rows only supply the
  12-month eligibility and 63-day volatility history for the first sealed signal on 2021-12-31).
- Base desk: T6 R2 (t6_portfolio, daily return incl. T-bills on idle cash, minus T-bills = excess) and T12a
  (backtest_t12.simulate long/short at 1x; intraday P/L treated as excess). T20 excess = return - T-bills.
- Blend = sum(w_k x_k) / sum(w_k), w_k = 1 / full-window std of sleeve k's daily excess (fixed weights).
- Check 1 CI: 1,000 bootstraps of common days, 252-day circular blocks, weights held fixed, seed 20.
- Check 3: 200 Dirichlet(1,...,1) fixed-weight mixes of the 9 ETFs (renormalized over eligible ETFs each month), same
  fills and costs; each gets its own 1/std blend weight; seed 20.
- Information: $1k per sleeve on $3k (T12a idle cash earns T-bills), vs the 50/50 base; overlap with T6 R2 trades.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

SEALED = os.environ.get("T20_SEALED") == "1"
if SEALED:
    os.environ["T12_SEALED"] = "1"
    os.environ["T56_DATA"] = "t6_sealed"
    os.environ.setdefault("T56_START", "2022-01-03")
    os.environ.setdefault("T56_END", "2025-12-31")
else:
    os.environ["T56_DATA"] = "t56"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_t12 as b12  # noqa: E402
import backtest_t56 as b56  # noqa: E402
import backtest_t18 as b18  # noqa: E402

DATA = os.path.dirname(b56.D)
R_DIR = os.path.join(DATA, "t56", "results")
START = pd.Timestamp("2022-01-03" if SEALED else "2003-09-10")
END = pd.Timestamp("2025-12-31" if SEALED else "2021-12-31")
b18.EVAL_END = END
SUBS = [("2003-09-10", "2007-12-31"), ("2008-01-01", "2011-12-31"), ("2012-01-01", "2016-12-31"), ("2017-01-01", "2021-12-31")]
ETF5 = {"SPY": 84398, "IWM": 88222, "EEM": 89730, "GLD": 90448, "TLT": 89468}


def load_etfs():
    dirs = ["t56", "t9"] + (["t6_sealed", "t9_sealed"] if SEALED else [])
    frames, names, idx, ffs = [], [], [], []
    for d in dirs:
        p = os.path.join(DATA, d)
        x = b56.f64(pd.read_parquet(os.path.join(p, "dsf.parquet")))
        x["permno"] = x["permno"].astype(int)
        frames.append(x[x["permno"].isin(b18.TICK.values())])
        names.append(pd.read_parquet(os.path.join(p, "etf_names.parquet")))
        if os.path.exists(os.path.join(p, "index.parquet")):
            idx.append(pd.read_parquet(os.path.join(p, "index.parquet"))[["date"]])
            ffs.append(b56.f64(pd.read_parquet(os.path.join(p, "ff.parquet"))))
    nm = pd.concat(names)
    for t, pno in b18.TICK.items():
        assert t in set(nm[nm["permno"].astype(int) == pno]["ticker"]), f"{t} permno {pno} not found"
    dsf = pd.concat(frames).drop_duplicates(["permno", "date"], keep="last")
    dsf = b56.fix_v2_junction(dsf)
    days = pd.DatetimeIndex(sorted(pd.concat(idx)["date"].unique()))
    f = dsf["cfacpr"].where(dsf["cfacpr"] > 0)
    dsf["C"], dsf["O"] = dsf["prc"].abs() / f, dsf["openprc"].abs() / f
    piv = lambda c: dsf.pivot(index="date", columns="permno", values=c).reindex(days)[list(b18.TICK.values())]  # noqa: E731
    C, O, RET = piv("C"), piv("O"), piv("ret")
    C.columns = O.columns = RET.columns = b18.NAMES
    ff = pd.concat(ffs).drop_duplicates("date", keep="last").set_index("date")["rf"].reindex(days).fillna(0.0)
    return days, C, O, RET, ff


def sh(x):
    return float(x.mean() / x.std() * np.sqrt(252))


def blend(df, w):
    return (df[list(w.index)] * w).sum(axis=1) / w.sum()


def main():
    days, C, O, RET, ff = load_etfs()
    sig = b18.signals(days, C, RET, ff)
    mes = [t for t in sorted(sig) if t >= max(t for t in sig if t < START)]
    tgt = {t: sig[t]["w"] for t in mes}
    r20, to20 = b18.simulate(days, C, O, RET, ff, tgt, 0.0005)
    r20x2, _ = b18.simulate(days, C, O, RET, ff, tgt, 0.0010)
    spy, _ = b18.simulate(days, C, O, RET, ff, {t: pd.Series({"SPY": 1.0}) for t in mes}, 0.0005)
    sixty, _ = b18.simulate(days, C, O, RET, ff, {t: pd.Series({"SPY": 0.6, "IEF": 0.4}) for t in mes}, 0.0005)
    d6, C6, O6, _, _, ff6, _ = b56.panels()
    _, r6 = b56.t6_portfolio("R2", d6, C6, O6, ff6)
    _, d12, _ = b12.simulate(b12.load(), True, 1.0)
    d12.index = pd.DatetimeIndex(d12.index)
    X = pd.DataFrame({"t6": r6 - ff.reindex(r6.index), "t12a": d12, "t20": r20 - ff.reindex(r20.index),
                      "t20x2": r20x2 - ff.reindex(r20x2.index), "spy": spy - ff.reindex(spy.index)})
    X = X[(X.index >= START) & (X.index <= END)].dropna()
    w = 1 / X[["t6", "t12a", "t20"]].std()
    base = blend(X, w[["t6", "t12a"]])
    three = blend(X, w)
    s_base, s_three = sh(base), sh(three)
    w2 = w.copy(); w2.index = ["t6", "t12a", "t20x2"]; w2["t20x2"] = 1 / X["t20x2"].std()
    s_three2 = sh(blend(X, w2))
    res = {"test": "T20", "window": f"{'sealed' if SEALED else 'research (in-sample)'} {X.index[0]:%Y-%m-%d}..{X.index[-1]:%Y-%m-%d}",
           "days": len(X), "blend_weights_relative": (w / w.sum()).round(3).to_dict(),
           "base_desk_sharpe": s_base, "three_sleeve_sharpe": s_three, "three_sleeve_sharpe_t20_2x": s_three2,
           "gain": s_three - s_base}
    ev = lambda r: r[(r.index >= START) & (r.index <= END)]  # noqa: E731
    res["t20_info"] = {**b18.metrics(ev(r20), ff), "turnover_per_yr": to20}
    res["spy_info"] = b18.metrics(ev(spy), ff)
    res["sixty_forty_info"] = b18.metrics(ev(sixty), ff)
    res["corr"] = X[["t6", "t12a", "t20", "spy"]].corr().round(3).to_dict()
    eqb, eq3 = (1 + base).cumprod(), (1 + three).cumprod()
    res["blend_max_dd_info"] = {"base": float((eqb / eqb.cummax() - 1).min()), "three": float((eq3 / eq3.cummax() - 1).min())}
    # $3k view: total returns, T12a idle cash earns T-bills
    tot = pd.DataFrame({"t6": r6, "t12a": d12 + ff.reindex(d12.index), "t20": r20}).reindex(X.index)
    yrs = len(X) / 252
    for name, cols in (("base_50_50", ["t6", "t12a"]), ("thirds", ["t6", "t12a", "t20"])):
        r = tot[cols].mean(axis=1); eq = (1 + r).cumprod()
        res.setdefault("info_3k", {})[name] = {"dollars_per_year": float(3000 * (eq.iloc[-1] ** (1 / yrs) - 1)),
                                               "worst_drop": float((eq / eq.cummax() - 1).min()), "sharpe": sh(r - ff.reindex(r.index))}
    tr6 = pd.read_parquet(os.path.join(b56.R_DIR, "t6_R2.parquet"))
    tr6 = tr6[(pd.to_datetime(tr6["entry"]) >= START) & (pd.to_datetime(tr6["entry"]) <= END)]
    res["info_overlap_t6r2"] = {"t6r2_trades": int(len(tr6)), "share_in_SPY_IWM_EEM_GLD_TLT": float(tr6["permno"].astype(int).isin(ETF5.values()).mean()),
                                "t20_avg_weight_in_those_5": float(np.mean([tgt[t][list(ETF5)].sum() for t in mes]))}
    if SEALED:
        res["sealed_pass_three_ge_base"] = bool(s_three >= s_base)
        res["by_year_sharpe"] = {int(y): {"base": sh(base[base.index.year == y]), "three": sh(three[three.index.year == y])}
                                 for y in sorted(set(X.index.year))}
    else:
        rng = np.random.default_rng(20)
        a, b = three.to_numpy(), base.to_numpy()
        N, L, diffs = len(a), 252, []
        for _ in range(1000):
            s0 = rng.integers(0, N, size=int(np.ceil(N / L)))
            ix = (s0[:, None] + np.arange(L)[None, :]).ravel()[:N] % N
            diffs.append(a[ix].mean() / a[ix].std() * np.sqrt(252) - b[ix].mean() / b[ix].std() * np.sqrt(252))
        ci = [float(np.percentile(diffs, 5)), float(np.percentile(diffs, 95))]
        subs, won = {}, 0
        for s0_, s1_ in SUBS:
            m = (X.index >= pd.Timestamp(s0_)) & (X.index <= pd.Timestamp(s1_))
            v3, vb = sh(three[m]), sh(base[m])
            subs[f"{s0_[:7]}..{s1_[:4]}"] = {"three": round(v3, 3), "base": round(vb, 3)}
            won += int(v3 > vb)
        rand = []
        for _ in range(200):
            dw = pd.Series(rng.dirichlet(np.ones(len(b18.NAMES))), index=b18.NAMES)
            rt = {}
            for t in mes:
                e = sig[t]["elig"].astype(float)
                v = dw * e
                rt[t] = v / v.sum() if v.sum() > 0 else v
            rr, _ = b18.simulate(days, C, O, RET, ff, rt, 0.0005)
            xr = (rr - ff.reindex(rr.index)).reindex(X.index)
            Xr = X[["t6", "t12a"]].assign(t20=xr)
            wr = w.copy(); wr["t20"] = 1 / xr.std()
            rand.append(sh(blend(Xr, wr)))
        p90 = float(np.percentile(rand, 90))
        res.update({"gain_ci90": ci, "subperiods": subs, "random_p90": p90, "random_median": float(np.median(rand))})
        res["checks"] = {"1_gain_ci_excl_0": bool(s_three > s_base and ci[0] > 0), "2_beats_base_3_of_4": bool(won >= 3),
                         "subperiods_won": f"{won}/4", "3_beats_random_p90": bool(s_three > p90),
                         "4_beats_base_at_2x": bool(s_three2 > s_base)}
        res["pass"] = all(v for k, v in res["checks"].items() if k != "subperiods_won")
    fn = "t20_sealed_summary.json" if SEALED else "t20_summary.json"
    with open(os.path.join(R_DIR, fn), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
