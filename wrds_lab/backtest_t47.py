"""T47: 50/50 SSO-trend + QLD-trend core + band + rsi2 vs T44 and T30b (T30 engine).

Pre-registration: TradingVault/Research/2026-11-12-t47-prereg.md (research window SEEN via T46; sealed decides)
Usage: python3 backtest_t47.py research | check | sealed (ONCE)
"""
import json
import os
import sys

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t46 as t46  # noqa: E402

WIN, CHECK, t30, t44, b56 = t46.WIN, t46.CHECK, t46.t30, t46.t44, t46.b56
OUT = os.path.join(t46.DATA, "t47")
os.makedirs(OUT, exist_ok=True)


def run():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= pd.Timestamp(t46.START)) & (days_all <= pd.Timestamp(t46.END))]
    rspy = RET[t30.SPY].reindex(days).fillna(0.0)
    rf = ff.reindex(days).fillna(0.0)
    res = {"window": f"{days[0]:%Y-%m-%d}..{days[-1]:%Y-%m-%d}", "days": int(len(days)), "research_is_seen": True}
    for tag, cm, rate, r2col, ccost in (("base", 1.0, t30.RATE, "r1", 0.0005), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010)):
        band = t30.band_daily(cm).reindex(days).fillna(0.0)
        qp, qu, _, _ = t46.qld_core(days_all, C, RET, ff, ccost)
        sp, su, _ = t44.sso_core(days_all, RET, ff, ccost)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, days, C, ff, 3, 1000.0),
              "CORE_Q": (qp.reindex(days).fillna(0.0), qu.reindex(days).fillna(0.0)),
              "CORE_S": (sp.reindex(days).fillna(0.0), su.reindex(days).fillna(0.0))}
        runs = {"T47": (0, 1, {"CORE_S": 0.5, "CORE_Q": 0.5, "R2": 1.0}), "T44": (0, 1, {"CORE_S": 1.0, "R2": 1.0}),
                "T30b": (1, 1, {"R2": 1.0}), "T46_info": (0, 1, {"CORE_Q": 1.0, "R2": 1.0}), "SPY_alone": (1, 0, {})}
        res[tag] = {k: t30.account(days, rspy, rf, band, sl, c, w12, ws, rate) for k, (c, w12, ws) in runs.items()}
    b = res["base"]
    chk = {"1_more_dollars_than_T44": bool(b["T47"]["dollars"] > b["T44"]["dollars"]),
           "2_worst_drop_within_5pts_of_T44": bool(b["T47"]["worst_drop"] >= b["T44"]["worst_drop"] - 0.05)}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t47_{WIN}.json"), "w"), indent=1, default=str)
    for w in ("base", "stress_2x"):
        for k, v in res[w].items():
            print(w, k, "final", round(v["final"]), "cagr %.2f%%" % (100 * v["cagr"]), "worst %.1f%%" % (100 * v["worst_drop"]),
                  "margin", round(v["margin_interest_paid"]))
    print(chk, "PASS" if res["pass"] else "FAIL")


if __name__ == "__main__":
    if CHECK:
        t46.check()
        raise SystemExit
    if WIN == "sealed" and os.path.exists(os.path.join(OUT, "t47_sealed.json")):
        raise SystemExit("sealed already run once")
    run()
