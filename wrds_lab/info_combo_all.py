"""INFORMATION ONLY (no new trial): how the passed strategies combine in one $3k account, T30 account engine.
Uses already-seen research (2003-09..2021) and sealed (2022-25) data. Usage: research | sealed"""
import json
import os
import sys

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t47 as t47  # noqa: E402
t46, t44, t30, b56, WIN = t47.t46, t47.t44, t47.t30, t47.b56, t47.WIN
OUT = os.path.join(t46.DATA, "combo")
os.makedirs(OUT, exist_ok=True)


def main():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= pd.Timestamp(t46.START)) & (days_all <= pd.Timestamp(t46.END))]
    rspy, rf = RET[t30.SPY].reindex(days).fillna(0.0), ff.reindex(days).fillna(0.0)
    res = {"window": f"{days[0]:%Y-%m-%d}..{days[-1]:%Y-%m-%d}"}
    for tag, cm, rate, r2col, ccost, x23 in (("base", 1.0, t30.RATE, "r1", 0.0005, 0.0), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010, 0.002)):
        band = t30.band_daily(cm).reindex(days).fillna(0.0)
        qp, qu, _, _ = t46.qld_core(days_all, C, RET, ff, ccost)
        sp, su, _ = t44.sso_core(days_all, RET, ff, ccost)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, days, C, ff, 3, 1000.0), "T23A": t30.sleeve("T23A", "r1", x23, days, C, ff, 5, 600.0),
              "S": (sp.reindex(days).fillna(0.0), su.reindex(days).fillna(0.0)), "Q": (qp.reindex(days).fillna(0.0), qu.reindex(days).fillna(0.0))}
        runs = {"SPY_alone": (1, 0, {}), "T30b": (1, 1, {"R2": 1.0}), "T44": (0, 1, {"S": 1.0, "R2": 1.0}),
                "T47": (0, 1, {"S": 0.5, "Q": 0.5, "R2": 1.0}),
                "three_cores_split": (1 / 3, 1, {"S": 0.5, "Q": 1 / 6, "R2": 1.0}),
                "three_cores_plus_earnings": (1 / 3, 1, {"S": 0.5, "Q": 1 / 6, "R2": 1.0, "T23A": 0.5}),
                "T44_plus_earnings": (0, 1, {"S": 1.0, "R2": 1.0, "T23A": 0.5})}
        res[tag] = {k: t30.account(days, rspy, rf, band, sl, c, w12, ws, rate) for k, (c, w12, ws) in runs.items()}
    json.dump(res, open(os.path.join(OUT, f"combo_{WIN}.json"), "w"), indent=1, default=str)
    for k, v in res["base"].items():
        s = res["stress_2x"][k]
        print(f"{k:28s} final {v['final']:>10,.0f}  cagr {100*v['cagr']:5.1f}%  $/yr~{3000*v['cagr']:5.0f}  worst {100*v['worst_drop']:6.1f}%  "
              f"margin ${v['margin_interest_paid']:>7,.0f}  lowest eq/gross {v['lowest_equity_to_gross'] or 0:.2f} | stress cagr {100*s['cagr']:5.1f}%")


if __name__ == "__main__":
    main()
