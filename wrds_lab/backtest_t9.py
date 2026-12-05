"""T9: rsi2 F1 (frozen, exactly as T6 R2) on 20 more ETFs, research window 1997-2021.

Pre-registration (approved 2026-11-10): TradingVault/Research/2026-11-10-t9-t11-prereg.md
Same code path as T6 R2 (backtest_t56.t6 / t6rand / t6_portfolio / t6_stats), with:
  - universe: the 20 T9 tickers; each = the CRSP ETF permno (shrcd 73/74) that held the ticker at its latest name date;
  - calendar and T-bills from ~/trading/data/t56 (index.parquet, ff.parquet);
  - results in ~/trading/data/t9/results.
Sealed window (once, after the research pass):
    T9_DATA=t9_sealed T9_CAL=t6_sealed T56_START=2022-01-03 T56_END=2025-12-31 python3 backtest_t9.py trades | report
Usage:
    python3 backtest_t9.py trades       # -> results/t6_R2.parquet (T9 trades)
    python3 backtest_t9.py rand 200     # random-entry sets
    python3 backtest_t9.py report       # 4 checks + portfolio + combined 30-ETF view (3 and 5 slots)
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["T56_DATA"] = os.environ.get("T9_DATA", "t9")          # sealed run: T9_DATA=t9_sealed
import backtest_t56 as b56  # noqa: E402

T9 = ["XLK", "XLI", "XLY", "XLP", "XLU", "XLB", "SMH", "IEF", "VNQ", "SLV", "EFA", "EWZ", "FXI",
      "HYG", "LQD", "XBI", "KRE", "GDX", "XOP", "IYR"]
D9 = b56.D
D56 = os.path.join(os.path.dirname(D9), os.environ.get("T9_CAL", "t56"))   # calendar, T-bills, T6 R2 trades (sealed: t6_sealed)
b56.ETF_LIST = T9


def etf_permnos():
    n = b56.f64(pd.read_parquet(os.path.join(D9, "etf_names.parquet")))
    n = n[n["shrcd"].isin([73, 74])]
    out = {}
    for t in T9:
        x = n[n["ticker"] == t].sort_values("nameenddt")
        if len(x):
            out[t] = int(x["permno"].iloc[-1])
    return out


def panels():
    dsf = b56.f64(pd.read_parquet(os.path.join(D9, "dsf.parquet")))
    dsf["permno"] = dsf["permno"].astype(int)
    dsf = b56.fix_v2_junction(dsf.drop_duplicates(["permno", "date"]))
    days = pd.DatetimeIndex(sorted(pd.read_parquet(os.path.join(D56, "index.parquet"))["date"].unique()))
    f = dsf["cfacpr"].where(dsf["cfacpr"] > 0)
    dsf["C"] = dsf["prc"].abs() / f
    dsf["O"] = dsf["openprc"].abs() / f
    dsf["RO"] = dsf["openprc"].abs()
    C = dsf.pivot(index="date", columns="permno", values="C").reindex(days)
    O = dsf.pivot(index="date", columns="permno", values="O").reindex(days)
    RET = dsf.pivot(index="date", columns="permno", values="ret").reindex(days)
    RAWO = dsf.pivot(index="date", columns="permno", values="RO").reindex(days)
    dl = b56.f64(pd.read_parquet(os.path.join(D9, "delist.parquet"))).dropna(subset=["dlret"])
    dl["permno"] = dl["permno"].astype(int)
    ff = b56.f64(pd.read_parquet(os.path.join(D56, "ff.parquet"))).set_index("date")["rf"].reindex(days).fillna(0.0)
    return days, C, O, RET, dl, ff, RAWO


b56.etf_permnos = etf_permnos
b56.panels = panels


def combined(days, C9, O9, ff):
    """Information only: T6 R2's 10 ETFs + T9's 20 in one portfolio of 3 or 5 x $1k slots (first come, permno order)."""
    a = pd.read_parquet(os.path.join(D56, "results", "t6_R2.parquet"))
    b = pd.read_parquet(os.path.join(b56.R_DIR, "t6_R2.parquet"))
    allt = pd.concat([a, b], ignore_index=True)
    allt.to_parquet(os.path.join(b56.R_DIR, "t6_ALL.parquet"), index=False)
    dsf = b56.f64(pd.read_parquet(os.path.join(D56, "dsf.parquet"), columns=["permno", "date", "prc", "openprc", "cfacpr"]))
    dsf["permno"] = dsf["permno"].astype(int)
    dsf = b56.fix_v2_junction(dsf[dsf["permno"].isin(set(a["permno"].astype(int)))].drop_duplicates(["permno", "date"]))
    f = dsf["cfacpr"].where(dsf["cfacpr"] > 0)
    dsf["C"] = dsf["prc"].abs() / f
    dsf["O"] = dsf["openprc"].abs() / f
    C10 = dsf.pivot(index="date", columns="permno", values="C").reindex(days)
    O10 = dsf.pivot(index="date", columns="permno", values="O").reindex(days)
    C = pd.concat([C10, C9.drop(columns=[c for c in C9.columns if c in C10.columns])], axis=1)
    O = pd.concat([O10, O9.drop(columns=[c for c in O9.columns if c in O10.columns])], axis=1)
    out = {}
    for k in (3, 5):
        port, r = b56.t6_portfolio("ALL", days, C, O, ff, slots=k)
        out[f"{k}_slots"] = port
    return out


def report():
    days, C, O, RET, dl, ff, RAWO = panels()
    df = pd.read_parquet(os.path.join(b56.R_DIR, "t6_R2.parquet"))
    s2, s1 = b56.t6_stats(df, "r2"), b56.t6_stats(df, "r1")
    port, r = b56.t6_portfolio("R2", days, C, O, ff)
    rp = os.path.join(b56.R_DIR, "t6_random_R2.json")
    rnd = json.load(open(rp))["means"] if os.path.exists(rp) else []
    subs = [v for v in s2["subperiods"].values() if v["trades"] > 0]
    pos = sum(1 for v in subs if v["mean"] > 0)
    em = etf_permnos()
    by_t = {t: {"trades": int((df["permno"] == p).sum()), "mean_2x": float(df[df["permno"] == p]["r2"].mean())
                if (df["permno"] == p).any() else None} for t, p in em.items()}
    res = {"universe": em, "cost_2x": s2, "cost_1x": s1, "portfolio_3x1k": port, "by_ticker": by_t,
           "random_p90": float(np.percentile(rnd, 90)) if rnd else None, "random_sims": len(rnd),
           "checks": {"1_mean_pos_ci_excl_0_at_2x": bool(s2["mean"] > 0 and s2["ci90"][0] > 0),
                      "2_pos_4_of_5_subperiods": pos >= 4, "subperiods_pos": f"{pos}/{len(subs)}",
                      "3_beats_random_p90": bool(rnd and s2["mean"] > np.percentile(rnd, 90)),
                      "4_pos_without_top10": bool(s2["mean_without_top10"] > 0)}}
    try:
        res["combined_30_etfs"] = combined(days, C, O, ff)
    except Exception as exc:  # noqa: BLE001
        res["combined_30_etfs"] = {"error": f"{type(exc).__name__}: {exc}"}
    with open(os.path.join(b56.R_DIR, "t9_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=str)
    print(json.dumps(res, indent=1, default=str)[:5000])


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "trades":
        b56.t6("R2")
    elif cmd == "rand":
        b56.t6rand("R2", int(sys.argv[2]))
    else:
        report()
