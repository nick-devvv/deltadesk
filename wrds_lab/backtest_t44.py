"""T44: SSO 200-day trend core (T5 V2) + band + rsi2 in the T30b account, vs T30b.

Pre-registration: TradingVault/Research/2026-11-11-t44-prereg.md
Usage: python3 backtest_t44.py research | check | sealed (ONCE, only after a research pass)
  check: coverage of the sealed inputs only (dates and counts, no returns or results)
Sealed inputs (Amendment A): t6_sealed has no SSO and no S&P level, so pull_t44.py puts real SSO returns and the
S&P 500 level for 2021-2025 in data/t44/sealed_in/. Rules unchanged.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

WIN = sys.argv[1] if len(sys.argv) > 1 else ""
if WIN not in ("research", "sealed", "check"):
    raise SystemExit(__doc__)
CHECK = WIN == "check"
if CHECK:
    WIN = sys.argv[1] = "sealed"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t30 as t30  # noqa: E402

b56 = t30.b56
OUT = os.path.join(os.path.dirname(t30.OUT), "t44")
os.makedirs(OUT, exist_ok=True)
START = {"research": "2003-09-10", "sealed": "2022-01-03"}[WIN]
END = {"research": "2021-12-31", "sealed": "2025-12-31"}[WIN]


def inputs(days_all, RET, em):
    """Real SSO daily return and the S&P 500 level on days_all."""
    if WIN == "sealed":
        si = os.path.join(OUT, "sealed_in")
        a = pd.read_parquet(os.path.join(si, "sso.parquet"))
        b = pd.read_parquet(os.path.join(si, "spx.parquet"))
        a["date"], b["date"] = pd.to_datetime(a["date"]), pd.to_datetime(b["date"])
        return (a.set_index("date")["ret"].astype(float).reindex(days_all),
                b.set_index("date")["spindx"].astype(float).reindex(days_all))
    idx = pd.read_parquet(os.path.join(b56.D, "index.parquet")).set_index("date").reindex(days_all)
    return (RET[em["SSO"]] if "SSO" in em else pd.Series(np.nan, index=days_all)), idx["spindx"]


def check():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= pd.Timestamp(START)) & (days_all <= pd.Timestamp(END))]
    sso_real, px = inputs(days_all, RET, b56.etf_permnos())
    sma = px.rolling(200).mean()
    si = os.path.join(OUT, "sealed_in")
    print("panel days", len(days_all), days_all[0].date(), days_all[-1].date(), "| window days", len(days), days[0].date(), days[-1].date())
    print("SSO real days in window", int(sso_real.reindex(days).notna().sum()), "of", len(days))
    print("S&P level missing on panel days", int(px.isna().sum()), "| SMA200 first day", sma.first_valid_index().date(),
          "| SMA200 missing in window", int(sma.reindex(days).isna().sum()))
    b = pd.read_parquet(os.path.join(si, "spx.parquet"))
    print("S&P sources", b["src"].value_counts().to_dict())
    ov = os.path.join(si, "spx_overlap.parquet")
    if os.path.exists(ov):
        o = pd.read_parquet(ov)
        print("CRSP vs Compustat overlap days", len(o), "largest gap", float((o["spindx_crsp"] / o["spindx_comp"] - 1).abs().max()) if len(o) else None)


def sso_core(days_all, RET, ff, cost):
    """T5 V2 exactly: state on the S&P index vs SMA200 with 0.97/1.04 band, decided at close t, held from close t+1."""
    em = b56.etf_permnos()
    spy = RET[em.get("SPY", 84398)].fillna(0.0)
    synth = 2 * spy - ff - 0.0089 / 252
    sso_real, px = inputs(days_all, RET, em)
    sso = sso_real.where(sso_real.notna(), synth)
    sma = px.rolling(200).mean()
    st, inv = [], True
    for p, m in zip(px.to_numpy(), sma.to_numpy()):
        if np.isnan(m):
            st.append(1)
            continue
        if inv and p < 0.97 * m:
            inv = False
        elif not inv and p > 1.04 * m:
            inv = True
        st.append(1 if inv else 0)
    st = pd.Series(st, index=days_all)
    pos = st.shift(2).fillna(1)
    sw = pos.diff().abs().fillna(0)
    pnl = pos * sso - sw * 2 * cost
    util = pos.shift(-1).fillna(pos.iloc[-1])
    return pnl, util, sso_real.notna()


def run():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= pd.Timestamp(START)) & (days_all <= pd.Timestamp(END))]
    rspy = RET[t30.SPY].reindex(days).fillna(0.0)
    rf = ff.reindex(days).fillna(0.0)
    res = {"window": f"{days[0]:%Y-%m-%d}..{days[-1]:%Y-%m-%d}", "days": int(len(days))}
    for tag, cm, rate, r2col, ccost in (("base", 1.0, t30.RATE, "r1", 0.0005), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010)):
        band = t30.band_daily(cm).reindex(days).fillna(0.0)
        cp, cu, real = sso_core(days_all, RET, ff, ccost)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, days, C, ff, 3, 1000.0),
              "CORE": (cp.reindex(days).fillna(0.0), cu.reindex(days).fillna(0.0))}
        runs = {"T30b": (1, 1, {"R2": 1.0}), "T44": (0, 1, {"CORE": 1.0, "R2": 1.0}),
                "T44_no_rsi2_info": (0, 1, {"CORE": 1.0}), "SSO_trend_alone_info": (0, 0, {"CORE": 1.0}),
                "SPY_alone": (1, 0, {})}
        res[tag] = {k: t30.account(days, rspy, rf, band, sl, c, w12, ws, rate) for k, (c, w12, ws) in runs.items()}
        if tag == "base":
            res["core_info"] = {"share_of_days_in_sso": float(cu.reindex(days).mean()),
                                "switches": int(cu.reindex(days).diff().abs().sum()),
                                "real_sso_share": float(real.reindex(days).mean())}
    b, s = res["base"], res["stress_2x"]
    chk = {"1_more_dollars_than_T30b": bool(b["T44"]["dollars"] > b["T30b"]["dollars"]),
           "2_stress_more_dollars_than_T30b": bool(s["T44"]["dollars"] > s["T30b"]["dollars"]),
           "3_worst_drop_within_5pts_of_T30b": bool(b["T44"]["worst_drop"] >= b["T30b"]["worst_drop"] - 0.05)}
    if WIN == "sealed":
        chk = {k: v for k, v in chk.items() if not k.startswith("2_")}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t44_{WIN}.json"), "w"), indent=1, default=str)
    show = {w: {k: {"cagr": round(v["cagr"], 4), "usd_per_year_cagr_x_3k": round(v["cagr"] * 3000), "worst_drop": round(v["worst_drop"], 3),
                    "margin_paid": round(v["margin_interest_paid"]), "lowest_eq_to_gross": v["lowest_equity_to_gross"]}
                for k, v in res[w].items()} for w in ("base", "stress_2x")}
    print(json.dumps({"window": res["window"], **show, "core_info": res.get("core_info"), "checks": chk, "pass": res["pass"]},
                     indent=1, default=str))


if __name__ == "__main__":
    if CHECK:
        check()
        raise SystemExit
    if WIN == "sealed":
        rp = os.path.join(OUT, "t44_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")):
            raise SystemExit("sealed runs only after a research pass")
    run()
