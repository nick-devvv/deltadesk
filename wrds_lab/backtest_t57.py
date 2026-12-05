"""T57: residual momentum on S&P 500 stocks (Blitz, Huij & Martens 2011), top 10 monthly, T52's engine.
Pre-registration: TradingVault/Research/2026-11-12-t56-t59-prereg.md. Usage: research"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t52 as m  # noqa: E402

OUT = os.path.join(os.path.dirname(m.OUT), "t57")
os.makedirs(OUT, exist_ok=True)


def scores(P):
    days = pd.DatetimeIndex(P["days"])
    R = pd.DataFrame(P["ret"], index=days)
    key = days.to_period("M")
    mret = (1 + R.fillna(0.0)).groupby(key).prod() - 1
    have = R.notna().groupby(key).sum()
    mret = mret.astype(float)
    mret[have < 15] = np.nan                                         # a month needs at least 15 sessions
    ff = pd.read_parquet(os.path.join(os.path.dirname(m.OUT), "t51", "ff_daily.parquet")).groupby("date")[["mktrf", "smb", "hml", "rf"]].last().astype(float)
    ff = ff.reindex(days).fillna(0.0)
    mf = (1 + ff).groupby(key).prod() - 1
    ex = mret.sub(mf["rf"], axis=0)
    X = np.column_stack([np.ones(len(mf)), mf[["mktrf", "smb", "hml"]].to_numpy()])
    months = list(mret.index)
    out = {}
    for i in range(35, len(months)):
        Y = ex.iloc[i - 35:i + 1].to_numpy()
        ok = np.isfinite(Y).all(axis=0)
        if not ok.any():
            continue
        Xw = X[i - 35:i + 1]
        B = np.linalg.lstsq(Xw, Y[:, ok], rcond=None)[0]
        E = Y[:, ok] - Xw @ B
        f = E[-12:-1]
        sd = f.std(axis=0, ddof=1)
        sc = np.full(Y.shape[1], np.nan)
        sc[ok] = np.where(sd > 0, f.sum(axis=0) / np.where(sd > 0, sd, 1), np.nan)
        out[months[i]] = sc
    return out


def main():
    rng = np.random.default_rng(57)
    P = m.prep()
    S = scores(P)
    M = [x for x in m.months(P) if P["days"][x[0]] >= pd.Timestamp("1998-12-31")]
    def top(t):
        sc = S.get(pd.Timestamp(P["days"][t]).to_period("M"))
        if sc is None:
            return []
        el = np.flatnonzero(P["mem"][t] & np.isfinite(sc) & np.isfinite(P["c"][t]))
        return list(el[np.argsort(-sc[el], kind="stable")[:m.TOP]])
    def elig(t):
        sc = S.get(pd.Timestamp(P["days"][t]).to_period("M"))
        return np.flatnonzero(P["mem"][t] & np.isfinite(sc) & np.isfinite(P["c"][t])) if sc is not None else np.array([], int)
    spy = np.array([m.spy_ret(P, e, x) for t, e, x in M])
    r, turn = m.book(P, M, top, m.FEE)
    r2, _ = m.book(P, M, top, 2 * m.FEE)
    diff = r - spy
    boot = np.array([rng.choice(diff, len(diff)).mean() for _ in range(m.NBOOT)])
    rnd = [m.summary(m.book(P, M, lambda t: list(rng.choice(elig(t), m.TOP, replace=False)) if len(elig(t)) >= m.TOP else [], m.FEE)[0], M)["cagr"]
           for _ in range(m.NRAND)]
    dts = [P["days"][t] for t, e, x in M]
    sub = {"1999-2005": (1999, 2005), "2006-2013": (2006, 2013), "2014-2021": (2014, 2021)}
    res = {"window": f"{dts[0].date()}..{dts[-1].date()} signals", "book": m.summary(r, M), "book_2x_costs": m.summary(r2, M),
           "spy": m.summary(spy, M), "turnover_per_month": turn, "monthly_win_vs_spy": float((diff > 0).mean()),
           "mean_monthly_excess": float(diff.mean()), "excess_ci95": [float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))],
           "random_cagr_p50": float(np.percentile(rnd, 50)), "random_cagr_p90": float(np.percentile(rnd, 90)),
           "excess_by_sub_period": {k: float(diff[[a <= d.year <= b for d in dts]].mean()) for k, (a, b) in sub.items()}}
    chk = {"1_cagr_gt_spy": res["book"]["cagr"] > res["spy"]["cagr"], "2_excess_ci_above0": res["excess_ci95"][0] > 0,
           "3_cagr_gt_spy_2x_costs": res["book_2x_costs"]["cagr"] > res["spy"]["cagr"],
           "4_above_random_p90": res["book"]["cagr"] > res["random_cagr_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, "t57_research.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if m.WIN != "research":
        raise SystemExit("T57 sealed needs t56 + t6_sealed history joined; written only after a research pass")
    main()
