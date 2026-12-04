"""T61 scoring, research window (pre-registration: TradingVault/Research/2026-11-12-t61-prereg.md).
Run after: backtest_t61.py build.  Usage: python3 backtest_t61_eval.py research"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t44 as t44  # noqa: E402
import backtest_t61 as m  # noqa: E402
WIN, t30, b56 = t44.WIN, t44.t30, t44.b56
ALPACA = None  # filled from Alpaca's published coin list when reporting (information only)


def stats(r, rf):
    eq = (1 + r).cumprod()
    ex = r - rf
    return {"cagr": float(eq.iloc[-1] ** (365 / len(r)) - 1), "worst_drop": float((eq / eq.cummax() - 1).min()),
            "sharpe": float(ex.mean() / ex.std() * np.sqrt(365)), "vol": float(r.std() * np.sqrt(365)), "final_on_3k": float(3000 * eq.iloc[-1])}


def alpha(y, x):
    b = np.cov(x, y, ddof=0)[0, 1] / x.var()
    return float((y.mean() - b * x.mean()) * 365), float(b)


def boot_alpha(y, x, rng):
    g = pd.DataFrame({"x": x, "y": y, "xx": x * x, "xy": x * y, "n": 1.0}).groupby(x.index.to_period("M")).sum().to_numpy()
    out = np.empty(m.NBOOT)
    for i in range(m.NBOOT):
        sx, sy, sxx, sxy, k = g[rng.integers(0, len(g), len(g))].sum(axis=0)
        b = (sxy - sx * sy / k) / (sxx - sx * sx / k)
        out[i] = (sy - b * sx) / k * 365
    return [float(np.percentile(out, 2.5)), float(np.percentile(out, 97.5))]


def to_sessions(r, u, sessions):
    """Calendar-day crypto returns compounded into stock sessions (weekends go into Monday)."""
    g = (1 + r).cumprod()
    gs = g.reindex(sessions, method="ffill")
    pnl = gs / gs.shift(1) - 1
    return pnl.fillna(0.0), u.reindex(sessions, method="ffill").fillna(0.0)


def main():
    rng = np.random.default_rng(61)
    z = np.load(os.path.join(m.D61, "weights.npz"), allow_pickle=False)
    days, syms, W, CH, R = pd.DatetimeIndex(z["days"]), list(z["syms"]), z["W"], z["CH"], z["R"]
    ff = pd.read_parquet(os.path.join(os.path.dirname(m.D61), "t51", "ff_daily.parquet")).groupby("date")["rf"].last().astype(float)
    rf = ff.reindex(days, method="ffill").fillna(0.0) * 252 / 365
    out = {}
    for tag, fee in (("base", m.FEE), ("x2", m.FEE2)):
        r, u, H = m.simulate(W, CH, R, fee)
        out[tag] = (pd.Series(r, days), pd.Series(u, days), H)
    lo, hi = days.get_indexer([m.RES[0]])[0], days.get_indexer([m.RES[1]])[0] + 1
    win = days[lo:hi]
    full = lambda r, u: r + (1 - u.shift(1).fillna(0.0)) * rf  # noqa: E731
    fb, f2 = full(*out["base"][:2])[win], full(*out["x2"][:2])[win]
    btc = pd.Series(R[:, syms.index("BTCUSDT")], days)[win]
    rfw = rf[win]
    y, x = fb - rfw, btc - rfw
    a, beta = alpha(y, x)
    a2, _ = alpha(f2 - rfw, x)
    sub = {k: alpha(y[(win >= pd.Timestamp(s)) & (win <= pd.Timestamp(e))], x[(win >= pd.Timestamp(s)) & (win <= pd.Timestamp(e))])[0]
           for k, (s, e) in m.SUBS.items()}
    H = out["base"][2]
    rsh = []
    for _ in range(m.NRAND):
        rr, uu = m.shifted(H, R, m.FEE, rng, lo, hi)
        rr, uu = pd.Series(rr, days), pd.Series(uu, days)
        rsh.append(stats(full(rr, uu)[win], rfw)["sharpe"])
    ub = out["base"][1][win]
    held = pd.DataFrame(H[lo:hi], index=win, columns=syms)
    top = held.mean().sort_values(ascending=False).head(12)
    res = {"window": f"{win[0].date()}..{win[-1].date()}", "book": stats(fb, rfw), "book_2x_costs": stats(f2, rfw), "btc": stats(btc, rfw),
           "alpha_per_year": a, "beta": beta, "alpha_ci95": boot_alpha(y, x, rng), "alpha_2x_costs": a2, "alpha_by_sub_period": sub,
           "avg_exposure": float(ub.mean()), "max_exposure": float(ub.max()), "coins_ever_held": int((held > 0).any().sum()),
           "avg_coins_held": float((held > 0).sum(axis=1).mean()), "top_coins_avg_weight": {k: float(v) for k, v in top.items()},
           "random_sharpe_p50": float(np.percentile(rsh, 50)), "random_sharpe_p90": float(np.percentile(rsh, 90)),
           "years": {str(yr): float((1 + fb[win.year == yr]).prod() - 1) for yr in sorted(set(win.year))}}
    days_p, C, O, RET, dl, ff_p, RAWO = b56.panels()
    dd = days_p[(days_p >= m.RES[0]) & (days_p <= pd.Timestamp("2021-12-31"))]
    rspy, rfs = RET[t30.SPY].reindex(dd).fillna(0.0), ff_p.reindex(dd).fillna(0.0)
    acc = {}
    for tag, cm, rate, r2col, ccost, key in (("base", 1.0, t30.RATE, "r1", 0.0005, "base"), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010, "x2")):
        band = t30.band_daily(cm).reindex(dd).fillna(0.0)
        sp, su, _ = t44.sso_core(days_p, RET, ff_p, ccost)
        cp, cu = to_sessions(out[key][0], out[key][1], dd)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, dd, C, ff_p, 3, 1000.0), "S": (sp.reindex(dd).fillna(0.0), su.reindex(dd).fillna(0.0)), "X": (cp, cu)}
        runs = {"mix": (0, 1, {"S": 0.75, "X": 0.25, "R2": 1.0}), "T44": (0, 1, {"S": 1.0, "R2": 1.0})}
        acc[tag] = {k: t30.account(dd, rspy, rfs, band, sl, c, w12, ws_, rate) for k, (c, w12, ws_) in runs.items()}
    A_, S_ = acc["base"], acc["stress_2x"]
    res["account_window"] = f"{dd[0].date()}..{dd[-1].date()}"
    res["account"] = {w: {k: {q: v[q] for q in ("final", "cagr", "worst_drop")} for k, v in acc[w].items()} for w in acc}
    res["corr_book_spy_sessions"] = float(np.corrcoef(to_sessions(out["base"][0], out["base"][1], dd)[0], rspy)[0, 1])
    chk = {"1_sharpe_gt_btc": res["book"]["sharpe"] > res["btc"]["sharpe"], "2_alpha_ci_above0": res["alpha_ci95"][0] > 0,
           "3_alpha_2x_costs_gt0": a2 > 0, "4_sharpe_gt_random_p90": res["book"]["sharpe"] > res["random_sharpe_p90"],
           "5_alpha_pos_2_of_3_subperiods": sum(v > 0 for v in sub.values()) >= 2,
           "6_mix_more_dollars_than_T44": bool(A_["mix"]["dollars"] > A_["T44"]["dollars"]),
           "7_stress_more_dollars": bool(S_["mix"]["dollars"] > S_["T44"]["dollars"]),
           "8_worst_drop_within_5pts": bool(A_["mix"]["worst_drop"] >= A_["T44"]["worst_drop"] - 0.05)}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(m.D61, "t61_research.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN != "research":
        raise SystemExit("research only; sealed is written after a research pass")
    main()
