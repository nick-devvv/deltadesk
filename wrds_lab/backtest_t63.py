"""T63: GLD overnight (close -> next open) as a T44-account margin sleeve.
Pre-registration: TradingVault/Research/2026-11-12-t63-prereg.md.  Usage: research"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t44 as t44  # noqa: E402
WIN, t30, b56 = t44.WIN, t44.t30, t44.b56
OUT = os.path.join(os.path.dirname(t44.OUT), "t63")
os.makedirs(OUT, exist_ok=True)
A = ("2005-01-03", "2021-12-31")
FEE, NBOOT = 0.0001, 5000
SUBS = {"2005-2010": (2005, 2010), "2011-2016": (2011, 2016), "2017-2021": (2017, 2021)}


def boot(x, rng):
    g = x.groupby(x.index.to_period("M")).agg(["sum", "count"]).to_numpy()
    b = np.array([g[ix, 0].sum() / g[ix, 1].sum() for ix in (rng.integers(0, len(g), len(g)) for _ in range(NBOOT))])
    return [float(np.percentile(b, 2.5)), float(np.percentile(b, 97.5))]


def main():
    rng = np.random.default_rng(63)
    days_p, C, O, RET, dl, ff_p, RAWO = b56.panels()
    gld = b56.etf_permnos()["GLD"]
    dd = days_p[(days_p >= pd.Timestamp(A[0])) & (days_p <= pd.Timestamp(A[1]))]
    c, o = C[gld], O[gld]
    on = (o / c.shift(1) - 1).reindex(dd)
    day = (c / o - 1).reindex(dd)
    cc = RET[gld].reindex(dd)
    ok = on.notna()
    net, net2 = (on - 2 * FEE)[ok], (on - 4 * FEE)[ok]
    bp = lambda x: float(x * 1e4)  # noqa: E731
    sub = {k: bp(net[(net.index.year >= a) & (net.index.year <= b)].mean()) for k, (a, b) in SUBS.items()}
    eq = (1 + net).cumprod()
    res = {"window": f"{dd[0].date()}..{dd[-1].date()}", "nights": int(ok.sum()), "missing_open": int((~ok).sum()),
           "gross_bp_night": bp(on[ok].mean()), "net_bp_night": bp(net.mean()), "net_ci95_bp": [bp(x) for x in boot(net, rng)],
           "net_2x_bp": bp(net2.mean()), "daytime_bp": bp(day[ok].mean()), "close_to_close_bp": bp(cc[ok].mean()),
           "win_rate": float((net > 0).mean()), "by_sub_period_bp": sub,
           "sleeve_cagr": float(eq.iloc[-1] ** (252 / len(net)) - 1), "sleeve_worst_drop": float((eq / eq.cummax() - 1).min()),
           "gld_held_cagr": float((1 + cc[ok]).prod() ** (252 / ok.sum()) - 1),
           "corr_spy": float(np.corrcoef(net, RET[t30.SPY].reindex(net.index).fillna(0))[0, 1]),
           "years_bp": {str(y): bp(net[net.index.year == y].mean()) for y in sorted(set(net.index.year))}}
    rspy, rf = RET[t30.SPY].reindex(dd).fillna(0.0), ff_p.reindex(dd).fillna(0.0)
    acc = {}
    for tag, cm, rate, r2col, ccost, fee in (("base", 1.0, t30.RATE, "r1", 0.0005, FEE), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010, 2 * FEE)):
        band = t30.band_daily(cm).reindex(dd).fillna(0.0)
        sp, su, _ = t44.sso_core(days_p, RET, ff_p, ccost)
        g = (on - 2 * fee).fillna(0.0)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, dd, C, ff_p, 3, 1000.0), "S": (sp.reindex(dd).fillna(0.0), su.reindex(dd).fillna(0.0)),
              "G": (g, pd.Series(1.0, index=dd))}
        runs = {"mix": (0, 1, {"S": 1.0, "G": 1.0, "R2": 1.0}), "T44": (0, 1, {"S": 1.0, "R2": 1.0})}
        acc[tag] = {k: t30.account(dd, rspy, rf, band, sl, cx, w12, ws_, rate) for k, (cx, w12, ws_) in runs.items()}
    a, s = acc["base"], acc["stress_2x"]
    res["account"] = {w: {k: {z: v[z] for z in ("final", "cagr", "worst_drop", "margin_interest_paid")} for k, v in acc[w].items()} for w in acc}
    chk = {"1_ci_above0": res["net_ci95_bp"][0] > 0, "2_2x_gt0": res["net_2x_bp"] > 0, "3_all_subperiods_pos": all(v > 0 for v in sub.values()),
           "4_beats_daytime": res["net_bp_night"] > res["daytime_bp"],
           "5_more_dollars_than_T44": bool(a["mix"]["dollars"] > a["T44"]["dollars"]),
           "6_stress_more_dollars": bool(s["mix"]["dollars"] > s["T44"]["dollars"]),
           "7_worst_drop_within_5pts": bool(a["mix"]["worst_drop"] >= a["T44"]["worst_drop"] - 0.05)}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, "t63_research.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN != "research":
        raise SystemExit("research only; sealed after a research pass")
    main()
