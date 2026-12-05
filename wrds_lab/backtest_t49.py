"""T49: T44 SSO-trend core + TLT while OUT when TLT's 12-month return beats T-bills (monthly), + band + rsi2, vs T44.

Pre-registration: TradingVault/Research/2026-11-12-t49-prereg.md
Usage: python3 backtest_t49.py research | check | sealed (ONCE, only after a research pass)
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t44 as t44  # noqa: E402

WIN, CHECK, t30, b56 = t44.WIN, t44.CHECK, t44.t30, t44.b56
OUT = os.path.join(os.path.dirname(t44.OUT), "t49")
os.makedirs(OUT, exist_ok=True)


def bond_core(days_all, RET, ff, cost):
    """(pnl, util, info) of the SSO-trend core with the TLT leg while OUT."""
    sp, su, _ = t44.sso_core(days_all, RET, ff, cost)
    pos = su.shift(1).fillna(1.0)                              # SSO held during day d (util = pos.shift(-1))
    em = b56.etf_permnos()
    tlt = RET[em["TLT"]].astype(float)
    mt = (1 + tlt).rolling(252).apply(np.prod, raw=True) - 1
    mb = (1 + ff.astype(float)).rolling(252).apply(np.prod, raw=True) - 1
    month_end = pd.Series(days_all, index=days_all).groupby([days_all.year, days_all.month]).transform("max") == days_all
    sig = pd.Series(np.where(mt > mb, 1.0, 0.0), index=days_all).where(mt.notna() & mb.notna())
    sig = sig.where(month_end).ffill().fillna(0.0)             # last month-end's choice
    bond = ((pos == 0) & (sig.shift(2).fillna(0.0) == 1)).astype(float)
    bsw = bond.diff().abs().fillna(0.0)
    pnl = sp + bond * tlt.fillna(0.0) - bsw * 2 * cost
    util = (pos + bond).shift(-1).fillna(pos.iloc[-1] + bond.iloc[-1])
    return pnl, util, {"bond": bond, "pos": pos, "tlt": tlt}


def check():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= pd.Timestamp(t44.START)) & (days_all <= pd.Timestamp(t44.END))]
    em = b56.etf_permnos()
    t = RET[em["TLT"]]
    print("window days", len(days), "| TLT returns in window", int(t.reindex(days).notna().sum()),
          "| TLT first date in panel", t.first_valid_index().date())
    t44.check()


def run():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= pd.Timestamp(t44.START)) & (days_all <= pd.Timestamp(t44.END))]
    rspy = RET[t30.SPY].reindex(days).fillna(0.0)
    rf = ff.reindex(days).fillna(0.0)
    res = {"window": f"{days[0]:%Y-%m-%d}..{days[-1]:%Y-%m-%d}", "days": int(len(days))}
    for tag, cm, rate, r2col, ccost in (("base", 1.0, t30.RATE, "r1", 0.0005), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010)):
        band = t30.band_daily(cm).reindex(days).fillna(0.0)
        bp, bu, info = bond_core(days_all, RET, ff, ccost)
        sp, su, _ = t44.sso_core(days_all, RET, ff, ccost)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, days, C, ff, 3, 1000.0),
              "CORE_B": (bp.reindex(days).fillna(0.0), bu.reindex(days).fillna(0.0)),
              "CORE_S": (sp.reindex(days).fillna(0.0), su.reindex(days).fillna(0.0))}
        runs = {"T49": (0, 1, {"CORE_B": 1.0, "R2": 1.0}), "T44": (0, 1, {"CORE_S": 1.0, "R2": 1.0}),
                "T30b": (1, 1, {"R2": 1.0}), "T49_core_alone_info": (0, 0, {"CORE_B": 1.0}),
                "T44_core_alone_info": (0, 0, {"CORE_S": 1.0}), "SPY_alone": (1, 0, {})}
        res[tag] = {k: t30.account(days, rspy, rf, band, sl, c, w12, ws, rate) for k, (c, w12, ws) in runs.items()}
        if tag == "base":
            b = info["bond"].reindex(days)
            out_days = (info["pos"].reindex(days) == 0)
            tl = info["tlt"].reindex(days).fillna(0.0)
            res["bond_info"] = {"share_days_out": float(out_days.mean()), "share_days_in_tlt": float(b.mean()),
                                "share_of_out_days_in_tlt": float(b[out_days].mean()) if out_days.any() else None,
                                "tlt_leg_return_on_tlt_days": float((1 + tl[b == 1]).prod() - 1),
                                "tbill_on_same_days": float((1 + rf[b == 1]).prod() - 1),
                                "tlt_switches": int(b.diff().abs().sum()),
                                "by_year_tlt_days": {int(y): int(g.sum()) for y, g in b.groupby(b.index.year)}}
    b, s = res["base"], res["stress_2x"]
    chk = {"1_more_dollars_than_T44": bool(b["T49"]["dollars"] > b["T44"]["dollars"]),
           "2_stress_more_dollars_than_T44": bool(s["T49"]["dollars"] > s["T44"]["dollars"]),
           "3_worst_drop_within_5pts_of_T44": bool(b["T49"]["worst_drop"] >= b["T44"]["worst_drop"] - 0.05)}
    if WIN == "sealed":
        chk = {k: v for k, v in chk.items() if not k.startswith("2_")}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t49_{WIN}.json"), "w"), indent=1, default=str)
    for w in ("base", "stress_2x"):
        for k, v in res[w].items():
            print(w, k, "final", round(v["final"]), "cagr %.2f%%" % (100 * v["cagr"]), "worst %.1f%%" % (100 * v["worst_drop"]))
    print(json.dumps(res.get("bond_info"), default=str))
    print(chk, "PASS" if res["pass"] else "FAIL")


if __name__ == "__main__":
    if CHECK:
        check()
        raise SystemExit
    if WIN == "sealed":
        rp = os.path.join(OUT, "t49_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")):
            raise SystemExit("sealed runs only after a research pass")
        if os.path.exists(os.path.join(OUT, "t49_sealed.json")):
            raise SystemExit("sealed already run once")
    run()
