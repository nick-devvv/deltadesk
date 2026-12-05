"""T48: dot-com stress test of the paper trend cores (T47 core 2000-01..2003-09; T44 core 1996..2003-09), vs SPY.

Pre-registration: TradingVault/Research/2026-11-12-t48-prereg.md
Usage: python3 backtest_t48.py research     (t56 data set; the windows are fixed below)
"""
import json
import os
import sys

import numpy as np
import pandas as pd

sys.argv = [sys.argv[0], "research"]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t46 as t46  # noqa: E402

t44, t30, b56 = t46.t44, t46.t30, t46.b56
OUT = os.path.join(t46.DATA, "t48")
os.makedirs(OUT, exist_ok=True)
W1 = ("2000-01-03", "2003-09-09")
W2 = ("1996-01-02", "2003-09-09")
EXTRA = 0.0085 / 252


def series(days, rf, legs):
    """Core-only daily return: sum of w x sleeve pnl + T-bill on the uninvested share (as the T30 engine, c=0, no margin)."""
    r, prev = [], {k: 0.0 for k in legs}
    for d in days:
        cash = 1.0 - sum(w * prev[k] for k, (w, p, u) in legs.items())
        r.append(cash * rf.get(d, 0.0) + sum(w * p.get(d, 0.0) for k, (w, p, u) in legs.items()))
        prev = {k: u.get(d, 0.0) for k, (w, p, u) in legs.items()}
    return pd.Series(r, index=days)


def summarize(r):
    eq = (1 + r).cumprod()
    dd = eq / eq.cummax() - 1
    tr = dd.idxmin()
    pk = eq.loc[:tr].idxmax()
    yrs = len(r) / 252
    return {"final_on_3k": round(3000 * float(eq.iloc[-1]), 2), "cagr": round(float(eq.iloc[-1] ** (1 / yrs) - 1), 4),
            "worst_drop": round(float(dd.min()), 4), "worst_from": str(pk.date()), "worst_to": str(tr.date()),
            "by_year": {int(y): round(float((1 + g).prod() - 1), 4) for y, g in r.groupby(r.index.year)}}


def main():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    res = {}
    for stress in (False, True):
        sp, su, sreal = t44.sso_core(days_all, RET, ff, 0.0005)
        qp, qu, qreal, qret = t46.qld_core(days_all, C, RET, ff, 0.0005)
        if stress:
            sp = sp - EXTRA * su.shift(1).fillna(1) * (~sreal)
            qp = qp - EXTRA * qu.shift(1).fillna(1) * (~qreal)
        tag = "stress_synthetic_minus_0.85pct" if stress else "base"
        res[tag] = {}
        for wname, (a, b) in (("W1_2000_2003", W1), ("W2_1996_2003", W2)):
            days = days_all[(days_all >= pd.Timestamp(a)) & (days_all <= pd.Timestamp(b))]
            rf = ff.reindex(days).fillna(0.0)
            spy = RET[t30.SPY].reindex(days).fillna(0.0)
            S = (sp.reindex(days).fillna(0.0), su.reindex(days).fillna(0.0))
            Q = (qp.reindex(days).fillna(0.0), qu.reindex(days).fillna(0.0))
            out = {"days": int(len(days)), "window": f"{days[0].date()}..{days[-1].date()}",
                   "SPY_hold": summarize(spy), "T44_core": summarize(series(days, rf, {"S": (1.0, *S)}))}
            if wname.startswith("W1"):
                out["T47_core"] = summarize(series(days, rf, {"S": (0.5, *S), "Q": (0.5, *Q)}))
                out["QLD_trend_core_info"] = summarize(series(days, rf, {"Q": (1.0, *Q)}))
                out["QQQ_hold_info"] = summarize(qret.reindex(days).fillna(0.0))
                q_in = qu.reindex(days)
                out["qld_switches"] = [(str(i.date()), int(v)) for i, v in q_in[q_in.diff().fillna(0) != 0].items()]
            s_in = su.reindex(days)
            out["sso_switches"] = [(str(i.date()), int(v)) for i, v in s_in[s_in.diff().fillna(0) != 0].items()]
            if not stress:
                try:
                    band0 = pd.Series(0.0, index=days)
                    sl = {"R2": t30.sleeve("R2", "r1", 0.0, days, C, ff, 3, 1000.0),
                          "CORE_S": (S[0], S[1]), "CORE_Q": (Q[0], Q[1])}
                    acc = {"T44_plus_rsi2": (0, 0, {"CORE_S": 1.0, "R2": 1.0}), "SPY_plus_rsi2": (1, 0, {"R2": 1.0})}
                    if wname.startswith("W1"):
                        acc["T47_plus_rsi2"] = (0, 0, {"CORE_S": 0.5, "CORE_Q": 0.5, "R2": 1.0})
                    out["accounts_info"] = {k: {x: (round(v[x], 4) if isinstance(v[x], float) else v[x])
                                                for x in ("final", "cagr", "worst_drop", "margin_interest_paid")}
                                            for k, (c, w12, ws) in acc.items()
                                            for v in [t30.account(days, spy, rf, band0, sl, c, w12, ws, t30.RATE)]}
                except Exception as e:
                    out["accounts_info"] = {"error": f"{type(e).__name__}: {e}"[:200]}
            res[tag][wname] = out
    b = res["base"]
    w1, w2 = b["W1_2000_2003"], b["W2_1996_2003"]
    chk = {"1_W1_T47_worst_drop_not_deeper_than_SPY": w1["T47_core"]["worst_drop"] >= w1["SPY_hold"]["worst_drop"],
           "2_W1_T47_final_ge_SPY": w1["T47_core"]["final_on_3k"] >= w1["SPY_hold"]["final_on_3k"],
           "3_W2_T44_drop_and_final_vs_SPY": (w2["T44_core"]["worst_drop"] >= w2["SPY_hold"]["worst_drop"]
                                              and w2["T44_core"]["final_on_3k"] >= w2["SPY_hold"]["final_on_3k"])}
    res["checks"] = chk
    json.dump(res, open(os.path.join(OUT, "t48.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
