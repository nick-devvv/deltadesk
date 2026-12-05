"""T46: QLD (2x Nasdaq-100) 200-day trend core with T44's rule, + band + rsi2, vs T44 and T30b (T30 engine).

Pre-registration: TradingVault/Research/2026-11-12-t46-prereg.md
Usage: python3 backtest_t46.py research | check | sealed (ONCE, only after a research pass)
  check: coverage of the sealed inputs only (dates and counts, no returns or results)
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t44 as t44  # noqa: E402  (parses argv the same way; gives t30, b56 and the SSO core)

WIN, CHECK, t30, b56 = t44.WIN, t44.CHECK, t44.t30, t44.b56
DATA = os.path.dirname(t44.OUT)
OUT = os.path.join(DATA, "t46")
os.makedirs(OUT, exist_ok=True)
START, END = t44.START, t44.END


def qld_inputs(days_all, C, RET):
    em = b56.etf_permnos()
    q = em["QQQ"]
    f = os.path.join(OUT, "qld.parquet")
    a = pd.read_parquet(f)
    a["date"] = pd.to_datetime(a["date"])
    real = a.set_index("date")["ret"].astype(float).reindex(days_all)
    return real, C[q].astype(float), RET[q].astype(float).fillna(0.0)


def qld_core(days_all, C, RET, ff, cost):
    """T44's rule on QQQ: in above 1.04 x SMA200, out below 0.97 x; decided at close t, held from close t+1."""
    real, px, qret = qld_inputs(days_all, C, RET)
    synth = 2 * qret - ff - 0.0095 / 252
    lev = real.where(real.notna(), synth)
    sma = px.rolling(200).mean()
    st, inv = [], True
    for p, m in zip(px.to_numpy(), sma.to_numpy()):
        if np.isnan(m) or np.isnan(p):
            st.append(1 if inv else 0)
            continue
        if inv and p < 0.97 * m:
            inv = False
        elif not inv and p > 1.04 * m:
            inv = True
        st.append(1 if inv else 0)
    st = pd.Series(st, index=days_all)
    pos = st.shift(2).fillna(1)
    sw = pos.diff().abs().fillna(0)
    pnl = pos * lev - sw * 2 * cost
    util = pos.shift(-1).fillna(pos.iloc[-1])
    return pnl, util, real.notna(), qret


def check():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= pd.Timestamp(START)) & (days_all <= pd.Timestamp(END))]
    real, px, _ = qld_inputs(days_all, C, RET)
    sma = px.rolling(200).mean()
    print("panel days", len(days_all), days_all[0].date(), days_all[-1].date(), "| window days", len(days))
    print("QLD real days in window", int(real.reindex(days).notna().sum()), "of", len(days))
    print("QQQ price missing on panel days", int(px.isna().sum()), "| SMA200 first day", sma.first_valid_index().date(),
          "| SMA200 missing in window", int(sma.reindex(days).isna().sum()))


def run():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= pd.Timestamp(START)) & (days_all <= pd.Timestamp(END))]
    rspy = RET[t30.SPY].reindex(days).fillna(0.0)
    rf = ff.reindex(days).fillna(0.0)
    res = {"window": f"{days[0]:%Y-%m-%d}..{days[-1]:%Y-%m-%d}", "days": int(len(days))}
    for tag, cm, rate, r2col, ccost in (("base", 1.0, t30.RATE, "r1", 0.0005), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010)):
        band = t30.band_daily(cm).reindex(days).fillna(0.0)
        qp, qu, real, qret = qld_core(days_all, C, RET, ff, ccost)
        sp, su, _ = t44.sso_core(days_all, RET, ff, ccost)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, days, C, ff, 3, 1000.0),
              "CORE_Q": (qp.reindex(days).fillna(0.0), qu.reindex(days).fillna(0.0)),
              "CORE_S": (sp.reindex(days).fillna(0.0), su.reindex(days).fillna(0.0)),
              "QQQ": (qret.reindex(days).fillna(0.0), pd.Series(1.0, index=days))}
        runs = {"T46": (0, 1, {"CORE_Q": 1.0, "R2": 1.0}), "T44": (0, 1, {"CORE_S": 1.0, "R2": 1.0}),
                "T30b": (1, 1, {"R2": 1.0}), "QLD_trend_alone_info": (0, 0, {"CORE_Q": 1.0}),
                "QQQ_alone_info": (0, 0, {"QQQ": 1.0}), "mix_50_50_info": (0, 1, {"CORE_S": 0.5, "CORE_Q": 0.5, "R2": 1.0}),
                "SPY_alone": (1, 0, {})}
        res[tag] = {k: t30.account(days, rspy, rf, band, sl, c, w12, ws, rate) for k, (c, w12, ws) in runs.items()}
        if tag == "base":
            u = qu.reindex(days)
            res["core_info"] = {"share_of_days_in_qld": float(u.mean()), "switches": int(u.diff().abs().sum()),
                                "real_qld_share": float(real.reindex(days).mean())}
    b, s = res["base"], res["stress_2x"]
    chk = {"1_more_dollars_than_T44": bool(b["T46"]["dollars"] > b["T44"]["dollars"]),
           "2_stress_more_dollars_than_T44": bool(s["T46"]["dollars"] > s["T44"]["dollars"]),
           "3_worst_drop_within_5pts_of_T44": bool(b["T46"]["worst_drop"] >= b["T44"]["worst_drop"] - 0.05)}
    if WIN == "sealed":
        chk = {k: v for k, v in chk.items() if not k.startswith("2_")}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t46_{WIN}.json"), "w"), indent=1, default=str)
    show = {w: {k: {"final": round(v["final"]), "cagr": round(v["cagr"], 4), "worst_drop": round(v["worst_drop"], 3),
                    "margin_paid": round(v["margin_interest_paid"]), "lowest_eq_to_gross": v["lowest_equity_to_gross"]}
                for k, v in res[w].items()} for w in ("base", "stress_2x")}
    print(json.dumps({"window": res["window"], **show, "core_info": res.get("core_info"), "checks": chk, "pass": res["pass"]},
                     indent=1, default=str))


if __name__ == "__main__":
    if not os.path.exists(os.path.join(OUT, "qld.parquet")):
        raise SystemExit("run pull_t46.py first")
    if CHECK:
        check()
        raise SystemExit
    if WIN == "sealed":
        rp = os.path.join(OUT, "t46_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")):
            raise SystemExit("sealed runs only after a research pass")
    run()
