"""T60 scoring: book checks 1-5 and the account checks 6-8 (pre-registration: TradingVault/Research/2026-11-12-t60-prereg.md).
Run after: backtest_t60.py prep, book, and rand 0 100.  Usage: python3 backtest_t60_eval.py research"""
import glob
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t44 as t44  # noqa: E402
import backtest_t60 as m  # noqa: E402
WIN, t30, b56 = t44.WIN, t44.t30, t44.b56
SUB = {"1997-2005": (1997, 2005), "2006-2013": (2006, 2013), "2014-2021": (2014, 2021)}


def full(r, u, rf):
    return r + (1 - u.shift(1).fillna(0.0)) * rf                       # idle book cash earns T-bills


def stats(r, rf):
    eq = (1 + r).cumprod()
    ex = r - rf
    return {"cagr": float(eq.iloc[-1] ** (252 / len(r)) - 1), "worst_drop": float((eq / eq.cummax() - 1).min()),
            "sharpe": float(ex.mean() / ex.std() * np.sqrt(252)), "final_on_3k": float(3000 * eq.iloc[-1]),
            "vol": float(r.std() * np.sqrt(252))}


def alpha(y, x):
    b = np.cov(x, y, ddof=0)[0, 1] / x.var()
    return float((y.mean() - b * x.mean()) * 252), float(b)


def boot_alpha(y, x, rng, n=m.NBOOT):
    g = pd.DataFrame({"x": x, "y": y, "xx": x * x, "xy": x * y, "n": 1.0}).groupby(x.index.to_period("M")).sum().to_numpy()
    out = np.empty(n)
    for i in range(n):
        s = g[rng.integers(0, len(g), len(g))].sum(axis=0)
        sx, sy, sxx, sxy, k = s
        b = (sxy - sx * sy / k) / (sxx - sx * sx / k)
        out[i] = (sy - b * sx) / k * 252
    return [float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))]


def main():
    rng = np.random.default_rng(60)
    days_p, C, O, RET, dl, ff_p, RAWO = b56.panels()
    dd = days_p[(days_p >= m.SIG_START) & (days_p <= m.SIG_END)]
    rf = ff_p.reindex(dd).fillna(0.0)
    rspy = RET[m.SPY].reindex(dd).fillna(0.0)
    B = pd.read_parquet(os.path.join(m.D60, "book_research.parquet"))
    rb, ub = B["r_base"].reindex(dd).fillna(0.0), B["u_base"].reindex(dd).fillna(0.0)
    r2, u2 = B["r_x2"].reindex(dd).fillna(0.0), B["u_x2"].reindex(dd).fillna(0.0)
    fb, f2 = full(rb, ub, rf), full(r2, u2, rf)
    rfiles = sorted(glob.glob(os.path.join(m.D60, "rand_*.parquet")))
    if len(rfiles) < m.NRAND:
        raise SystemExit(f"only {len(rfiles)} of {m.NRAND} random books; run: backtest_t60.py rand 0 100")
    rsh = []
    for f in rfiles[:m.NRAND]:
        R = pd.read_parquet(f)
        rsh.append(stats(full(R["r"].reindex(dd).fillna(0.0), R["u"].reindex(dd).fillna(0.0), rf), rf)["sharpe"])
    y, x = fb - rf, rspy - rf
    a, beta = alpha(y, x)
    a2, _ = alpha(f2 - rf, x)
    sub = {k: alpha(y[(dd.year >= lo) & (dd.year <= hi)], x[(dd.year >= lo) & (dd.year <= hi)])[0] for k, (lo, hi) in SUB.items()}
    tr = pd.read_parquet(os.path.join(m.D60, "trades_research.parquet"))
    tr = tr[tr["exit_i"] >= 0]
    srt = np.sort(tr["ret"].to_numpy())[::-1]
    pos_sum = srt[srt > 0].sum()
    res = {"window": f"{dd[0].date()}..{dd[-1].date()}", "book": stats(fb, rf), "book_2x_costs": stats(f2, rf), "spy": stats(rspy, rf),
           "alpha_per_year": a, "beta": beta, "alpha_ci95": boot_alpha(y, x, rng), "alpha_2x_costs": a2, "alpha_by_sub_period": sub,
           "avg_exposure": float(ub.mean()), "corr_spy": float(np.corrcoef(fb, rspy)[0, 1]),
           "random_sharpe_p50": float(np.percentile(rsh, 50)), "random_sharpe_p90": float(np.percentile(rsh, 90)),
           "trades": int(len(tr)), "win_rate": float((tr["ret"] > 0).mean()), "avg_win": float(tr.loc[tr["ret"] > 0, "ret"].mean()),
           "avg_loss": float(tr.loc[tr["ret"] <= 0, "ret"].mean()), "avg_trade": float(tr["ret"].mean()),
           "avg_days_held": float((tr["exit_i"] - tr["entry_i"]).mean()),
           "share_of_gross_gains_from_top_7pct_trades": float(srt[:max(1, int(0.07 * len(srt)))].clip(min=0).sum() / pos_sum) if pos_sum > 0 else None,
           "years": {str(yr): float((1 + fb[dd.year == yr]).prod() - 1) for yr in sorted(set(dd.year))}}
    acc = {}
    for tag, cm, rate, r2col, ccost, (pr, pu) in (("base", 1.0, t30.RATE, "r1", 0.0005, (rb, ub)), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010, (r2, u2))):
        band = t30.band_daily(cm).reindex(dd).fillna(0.0)
        sp, su, _ = t44.sso_core(days_p, RET, ff_p, ccost)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, dd, C, ff_p, 3, 1000.0), "S": (sp.reindex(dd).fillna(0.0), su.reindex(dd).fillna(0.0)),
              "TF": (pr, pu)}
        runs = {"mix": (0, 1, {"S": 0.75, "TF": 0.25, "R2": 1.0}), "T44": (0, 1, {"S": 1.0, "R2": 1.0})}
        acc[tag] = {k: t30.account(dd, rspy, rf, band, sl, c, w12, ws_, rate) for k, (c, w12, ws_) in runs.items()}
    A_, S_ = acc["base"], acc["stress_2x"]
    res["account"] = {w: {k: {z: v[z] for z in ("final", "cagr", "worst_drop")} for k, v in acc[w].items()} for w in acc}
    chk = {"1_sharpe_gt_spy": res["book"]["sharpe"] > res["spy"]["sharpe"], "2_alpha_ci_above0": res["alpha_ci95"][0] > 0,
           "3_alpha_2x_costs_gt0": a2 > 0, "4_sharpe_gt_random_p90": res["book"]["sharpe"] > res["random_sharpe_p90"],
           "5_alpha_pos_2_of_3_subperiods": sum(v > 0 for v in sub.values()) >= 2,
           "6_mix_more_dollars_than_T44": bool(A_["mix"]["dollars"] > A_["T44"]["dollars"]),
           "7_stress_more_dollars": bool(S_["mix"]["dollars"] > S_["T44"]["dollars"]),
           "8_worst_drop_within_5pts": bool(A_["mix"]["worst_drop"] >= A_["T44"]["worst_drop"] - 0.05)}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(m.D60, "t60_research.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN != "research":
        raise SystemExit("research only; sealed is written after a research pass")
    main()
