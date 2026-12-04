"""T65: crypto cross-sectional momentum, top 5 of T61's top-20 universe by 21-day return, weekly (Liu, Tsyvinski & Wu 2022).
Pre-registration: TradingVault/Research/2026-11-12-t65-prereg.md. Needs backtest_t61.py build first.  Usage: research"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t44 as t44  # noqa: E402
import backtest_t61 as m61  # noqa: E402
import backtest_t61_eval as e61  # noqa: E402
WIN, t30, b56 = t44.WIN, t44.t30, t44.b56
OUT = os.path.join(os.path.dirname(m61.D61), "t65")
os.makedirs(OUT, exist_ok=True)
TOP, LB, FEE, FEE2, NRAND, NBOOT = 5, 21, 0.0025, 0.0050, 100, 2000


def book(R, targets_fn, days, fee):
    """Weekly targets set at Sunday closes; drift in between. Returns daily r (0 on cash) and exposure."""
    T, N = R.shape
    h = np.zeros(N)
    r, u = np.zeros(T), np.zeros(T)
    for t in range(T):
        if t > 0:
            g = h * R[t]
            gross = g.sum()
            h = (h + g) / (1 + gross) if 1 + gross > 0 else h * 0
            r[t] = gross
        if days[t].weekday() == 6:
            new = targets_fn(t)
            cost = fee * np.abs(new - h).sum()
            r[t] = (1 + r[t]) * (1 - cost) - 1
            h = new
        u[t] = h.sum()
    return r, u


def main():
    rng = np.random.default_rng(65)
    z = np.load(os.path.join(m61.D61, "weights.npz"), allow_pickle=False)
    days, syms, R, inu = pd.DatetimeIndex(z["days"]), list(z["syms"]), z["R"], z["inu"]
    T, N = R.shape
    cum = np.cumsum(np.log1p(R), axis=0)
    have = np.zeros((T, N), bool)
    nz = (R != 0).cumsum(axis=0)
    have[LB:] = (nz[LB:] - nz[:-LB]) >= LB - 3                        # traded on (almost) every one of the last 21 days
    mom = np.full((T, N), -np.inf)
    mom[LB:] = cum[LB:] - cum[:-LB]
    last = np.array([np.flatnonzero(R[:, k] != 0)[-1] if (R[:, k] != 0).any() else -1 for k in range(N)])

    def elig(t):
        return np.flatnonzero(inu[t] & have[t] & (last > t))

    def top(t):
        e = elig(t)
        w = np.zeros(N)
        if len(e):
            pick = e[np.argsort(-mom[t, e], kind="stable")[:TOP]]
            w[pick] = 1.0 / TOP
        return w

    def ew(t):
        e = elig(t)
        w = np.zeros(N)
        if len(e):
            w[e] = 1.0 / len(e)
        return w

    def rnd(t):
        e = elig(t)
        w = np.zeros(N)
        if len(e):
            w[rng.choice(e, min(TOP, len(e)), replace=False)] = 1.0 / TOP
        return w

    ff = pd.read_parquet(os.path.join(os.path.dirname(m61.D61), "t51", "ff_daily.parquet")).groupby("date")["rf"].last().astype(float)
    rf = ff.reindex(days, method="ffill").fillna(0.0) * 252 / 365
    lo, hi = days.get_indexer([m61.RES[0]])[0], days.get_indexer([m61.RES[1]])[0] + 1
    win = days[lo:hi]
    full = lambda r, u: (pd.Series(r, days) + (1 - pd.Series(u, days).shift(1).fillna(0.0)) * rf)[win]  # noqa: E731
    rb, ub = book(R, top, days, FEE)
    r2, u2 = book(R, top, days, FEE2)
    re_, ue = book(R, ew, days, FEE)
    re2, ue2 = book(R, ew, days, FEE2)
    fb, f2, fe, fe2 = full(rb, ub), full(r2, u2), full(re_, ue), full(re2, ue2)
    wk = lambda x: (1 + x).groupby(x.index.to_period("W-SUN")).prod() - 1  # noqa: E731
    ex, ex2 = wk(fb) - wk(fe), wk(f2) - wk(fe2)
    g = pd.DataFrame({"s": ex, "n": 1.0}).groupby(ex.index.asfreq("M")).sum().to_numpy()
    bt = np.array([g[ix, 0].sum() / g[ix, 1].sum() for ix in (rng.integers(0, len(g), len(g)) for _ in range(NBOOT))])
    rc = []
    for _ in range(NRAND):
        rr, uu = book(R, rnd, days, FEE)
        rc.append(e61.stats(full(rr, uu), rf[win])["cagr"])
    sub = {}
    for k, (s, e) in m61.SUBS.items():
        msk = (ex.index.start_time >= pd.Timestamp(s)) & (ex.index.start_time <= pd.Timestamp(e))
        sub[k] = float(ex[msk].mean())
    res = {"window": f"{win[0].date()}..{win[-1].date()}", "book": e61.stats(fb, rf[win]), "book_50bp": e61.stats(f2, rf[win]),
           "ew_basket": e61.stats(fe, rf[win]), "btc": e61.stats(pd.Series(R[lo:hi, syms.index("BTCUSDT")], win), rf[win]),
           "mean_weekly_excess": float(ex.mean()), "excess_ci95": [float(np.percentile(bt, 2.5)), float(np.percentile(bt, 97.5))],
           "mean_weekly_excess_50bp": float(ex2.mean()), "excess_by_sub_period": sub,
           "random_cagr_p50": float(np.percentile(rc, 50)), "random_cagr_p90": float(np.percentile(rc, 90)),
           "avg_exposure": float(pd.Series(ub, days)[win].mean()), "weeks": int(len(ex)),
           "years": {str(y): float((1 + fb[win.year == y]).prod() - 1) for y in sorted(set(win.year))}}
    days_p, C, O, RET, dl, ff_p, RAWO = b56.panels()
    dd = days_p[(days_p >= m61.RES[0]) & (days_p <= pd.Timestamp("2021-12-31"))]
    rspy, rfs = RET[t30.SPY].reindex(dd).fillna(0.0), ff_p.reindex(dd).fillna(0.0)
    acc = {}
    for tag, cm, rate, r2col, ccost, (pr, pu) in (("base", 1.0, t30.RATE, "r1", 0.0005, (rb, ub)), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010, (r2, u2))):
        band = t30.band_daily(cm).reindex(dd).fillna(0.0)
        sp, su, _ = t44.sso_core(days_p, RET, ff_p, ccost)
        cp, cu = e61.to_sessions(pd.Series(pr, days), pd.Series(pu, days), dd)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, dd, C, ff_p, 3, 1000.0), "S": (sp.reindex(dd).fillna(0.0), su.reindex(dd).fillna(0.0)), "X": (cp, cu)}
        runs = {"mix": (0, 1, {"S": 0.75, "X": 0.25, "R2": 1.0}), "T44": (0, 1, {"S": 1.0, "R2": 1.0})}
        acc[tag] = {k: t30.account(dd, rspy, rfs, band, sl, c, w12, ws_, rate) for k, (c, w12, ws_) in runs.items()}
    A_, S_ = acc["base"], acc["stress_2x"]
    res["account"] = {w: {k: {q: v[q] for q in ("final", "cagr", "worst_drop")} for k, v in acc[w].items()} for w in acc}
    chk = {"1_excess_ci_above0": res["excess_ci95"][0] > 0, "2_excess_50bp_gt0": res["mean_weekly_excess_50bp"] > 0,
           "3_pos_2_of_3_subperiods": sum(v > 0 for v in sub.values()) >= 2, "4_cagr_gt_random_p90": res["book"]["cagr"] > res["random_cagr_p90"],
           "5_mix_more_dollars": bool(A_["mix"]["dollars"] > A_["T44"]["dollars"]), "6_stress_more_dollars": bool(S_["mix"]["dollars"] > S_["T44"]["dollars"]),
           "7_worst_drop_within_5pts": bool(A_["mix"]["worst_drop"] >= A_["T44"]["worst_drop"] - 0.05)}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, "t65_research.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN != "research":
        raise SystemExit("research only; sealed after a research pass")
    main()
