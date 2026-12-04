"""T51: Halloween gate on the T44 SSO trend core (SSO only for returns dated Nov-Apr), + band + rsi2, vs T44.
Pre-registration: TradingVault/Research/2026-11-12-t51-t52-prereg.md. Usage: research | sealed (once, after a pass)"""
import json
import os
import sys

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t44 as t44  # noqa: E402

WIN, t30, b56 = t44.WIN, t44.t30, t44.b56
OUT = os.path.join(os.path.dirname(t44.OUT), "t51")
os.makedirs(OUT, exist_ok=True)


def gated_core(days_all, RET, ff, cost):
    sp, su, _ = t44.sso_core(days_all, RET, ff, cost)
    pos = su.shift(1).fillna(1.0)
    em = b56.etf_permnos()
    spy = RET[em.get("SPY", 84398)].fillna(0.0)
    synth = 2 * spy - ff - 0.0089 / 252
    sso_real, _ = t44.inputs(days_all, RET, em)
    sso = sso_real.where(sso_real.notna(), synth)
    season = pd.Series(days_all.month.isin([11, 12, 1, 2, 3, 4]).astype(float), index=days_all)
    g = pos * season
    sw = g.diff().abs().fillna(0.0)
    pnl = g * sso - sw * 2 * cost
    util = g.shift(-1).fillna(g.iloc[-1])
    return pnl, util


def run():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= pd.Timestamp(t44.START)) & (days_all <= pd.Timestamp(t44.END))]
    rspy = RET[t30.SPY].reindex(days).fillna(0.0)
    rf = ff.reindex(days).fillna(0.0)
    res = {"window": f"{days[0]:%Y-%m-%d}..{days[-1]:%Y-%m-%d}"}
    for tag, cm, rate, r2col, ccost in (("base", 1.0, t30.RATE, "r1", 0.0005), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010)):
        band = t30.band_daily(cm).reindex(days).fillna(0.0)
        gp, gu = gated_core(days_all, RET, ff, ccost)
        sp, su, _ = t44.sso_core(days_all, RET, ff, ccost)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, days, C, ff, 3, 1000.0),
              "G": (gp.reindex(days).fillna(0.0), gu.reindex(days).fillna(0.0)),
              "S": (sp.reindex(days).fillna(0.0), su.reindex(days).fillna(0.0))}
        runs = {"T51": (0, 1, {"G": 1.0, "R2": 1.0}), "T44": (0, 1, {"S": 1.0, "R2": 1.0}), "T30b": (1, 1, {"R2": 1.0}),
                "T51_core_alone_info": (0, 0, {"G": 1.0}), "T44_core_alone_info": (0, 0, {"S": 1.0})}
        res[tag] = {k: t30.account(days, rspy, rf, band, sl, c, w12, ws, rate) for k, (c, w12, ws) in runs.items()}
    b, s = res["base"], res["stress_2x"]
    chk = {"1_more_dollars_than_T44": bool(b["T51"]["dollars"] > b["T44"]["dollars"]),
           "2_stress_more_dollars_than_T44": bool(s["T51"]["dollars"] > s["T44"]["dollars"]),
           "3_worst_drop_within_5pts_of_T44": bool(b["T51"]["worst_drop"] >= b["T44"]["worst_drop"] - 0.05)}
    if WIN == "sealed":
        chk = {k: v for k, v in chk.items() if not k.startswith("2_")}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t51_{WIN}.json"), "w"), indent=1, default=str)
    for w in ("base", "stress_2x"):
        for k, v in res[w].items():
            print(w, k, "final", round(v["final"]), "cagr %.2f%%" % (100 * v["cagr"]), "worst %.1f%%" % (100 * v["worst_drop"]))
    print(chk, "PASS" if res["pass"] else "FAIL")


if __name__ == "__main__":
    if WIN == "sealed":
        rp = os.path.join(OUT, "t51_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")) or os.path.exists(os.path.join(OUT, "t51_sealed.json")):
            raise SystemExit("sealed runs once, only after a research pass")
    run()
