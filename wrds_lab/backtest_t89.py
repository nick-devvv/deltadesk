"""T89: Treasury month-end run-up (Hartley & Schwarz 2019). IEF + TLT equal weight, close of E-3 to close of E.

Pre-registration: TradingVault/Research/2026-12-04-t89-prereg.md (t = 3 from the paper, fixed before any return).
Usage: python3 wrds_lab/backtest_t89.py                    research 2002-08..2021-12 -> ~/trading/data/t89/t89_research.json
       T89_WINDOW=sealed python3 wrds_lab/backtest_t89.py   ONCE, only after a research pass
E = the month's last trading day. Random control: a 3-day hold inside the same month that ends at or before E-4.
"""
import json
import os
from math import erf, sqrt

import numpy as np
import pandas as pd

WIN = os.environ.get("T89_WINDOW", "research")
OUT = os.path.expanduser("~/trading/data/t89")
SRC = os.path.expanduser("~/trading/data/t88_t89" + ("" if WIN == "research" else "/sealed_t89"))
H0, H1 = {"research": ("2002-08", "2021-12"), "sealed": ("2022-01", "2025-12")}[WIN]
SUBS = {"research": [("2002", "2008"), ("2009", "2015"), ("2016", "2021")], "sealed": [("2022", "2023"), ("2024", "2025")]}[WIN]
ETFS, T = ("IEF", "TLT"), 3
HALF_SPREAD, FEE_BP = 0.005, 0.15e-4
N_RAND, N_BOOT, SEED, TRIALS = 1000, 10_000, 89, 117


def boot(v, lv):
    m = v[np.random.default_rng(SEED).integers(0, len(v), size=(N_BOOT, len(v)))].mean(1)
    a = (1 - lv) / 2
    return float(np.quantile(m, a)), float(np.quantile(m, 1 - a)), float(m.std())


def hold(lr, lrf, px, i0, i1, mult=1.0):
    """Excess return from the close of i0 to the close of i1 for each ETF column, net of costs."""
    g = np.exp(lr[i0 + 1:i1 + 1].sum(0)) - np.exp(lrf[i0 + 1:i1 + 1].sum())
    c = mult * (HALF_SPREAD / px[i0] + FEE_BP + HALF_SPREAD / px[i1] + FEE_BP)
    return g - c, g


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(OUT, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    os.makedirs(OUT, exist_ok=True)
    d = pd.read_parquet(os.path.join(SRC, "dsf.parquet"))
    d = d[d["ticker"].isin(ETFS)].drop_duplicates(["ticker", "date"])
    R = d.pivot(index="date", columns="ticker", values="ret").astype(float)[list(ETFS)].dropna()
    P = d.pivot(index="date", columns="ticker", values="prc").astype(float).abs()[list(ETFS)].reindex(R.index)
    rf = pd.read_parquet(os.path.join(SRC, "rf.parquet")).set_index("date")["rf"].astype(float).reindex(R.index).fillna(0.0)
    days = R.index
    lr, lrf, px = np.log1p(R.values), np.log1p(rf.values), P.values
    mon = days.to_period("M")
    rng = np.random.default_rng(SEED)
    rows, rnd, info_t = [], [], {t: [] for t in range(1, 6)}
    for m in pd.period_range(H0, H1, freq="M"):
        idx = np.flatnonzero(mon == m)
        if len(idx) < 10 or idx[0] == 0:
            continue
        e = idx[-1]
        n1, g1 = hold(lr, lrf, px, e - T, e)
        n2, _ = hold(lr, lrf, px, e - T, e, 2.0)
        rest = np.exp(lr[idx[0]:e - T + 1].sum(0)) - np.exp(lrf[idx[0]:e - T + 1].sum())
        rows.append({"month": str(m), "net": float(n1.mean()), "net2": float(n2.mean()), "gross": float(g1.mean()),
                     "ief": float(n1[0]), "tlt": float(n1[1]), "rest_gross": float(rest.mean())})
        ends = np.arange(idx[0] + T, e - T)              # random hold ends at or before E-4, entry inside the month
        pick = ends[rng.integers(0, len(ends), size=N_RAND)]
        rnd.append([hold(lr, lrf, px, j - T, j)[0].mean() for j in pick])
        for t in info_t:
            info_t[t].append(float(hold(lr, lrf, px, e - t, e)[0].mean()))
    tr = pd.DataFrame(rows)
    rmeans = np.array(rnd).mean(0)
    v = tr["net"].values
    mean = float(v.mean())
    lo, hi, sd = boot(v, 0.95)
    lo90, hi90, _ = boot(v, 0.90)
    tt = mean / sd
    p = 2 * (1 - 0.5 * (1 + erf(abs(tt) / sqrt(2))))
    subs = {f"{a}-{b}": float(tr.loc[(tr["month"] >= f"{a}-01") & (tr["month"] <= f"{b}-12"), "net"].mean()) for a, b in SUBS}
    w, l = v[v > 0], v[v <= 0]
    res = {"window": WIN, "months": int(len(tr)), "mean_month_net_excess": mean, "mean_month_2x": float(tr["net2"].mean()),
           "mean_month_gross_excess": float(tr["gross"].mean()), "ci95": [lo, hi], "ci90": [lo90, hi90], "t": tt, "p": p,
           "bonferroni_p": min(1.0, p * TRIALS), "hlz_t3": bool(tt >= 3), "random_p50": float(np.quantile(rmeans, 0.5)),
           "random_p90": float(np.quantile(rmeans, 0.9)), "subperiods": subs, "win_rate": float((v > 0).mean()),
           "avg_win": float(w.mean()), "avg_loss": float(l.mean()), "profit_factor": float(w.sum() / -l.sum()),
           "worst_month": float(v.min()), "worst_month_at": tr.loc[tr["net"].idxmin(), "month"],
           "info_ief": float(tr["ief"].mean()), "info_tlt": float(tr["tlt"].mean()),
           "info_rest_of_month_gross": float(tr["rest_gross"].mean()),
           "info_t1_to_t5": {t: float(np.mean(x)) for t, x in info_t.items()}}
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_month_2x"] > 0, "4_two_of_three_subs": sum(x > 0 for x in subs.values()) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_month_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    tr.to_parquet(os.path.join(OUT, f"t89_{WIN}_months.parquet"), index=False)
    json.dump(res, open(os.path.join(OUT, f"t89_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(OUT, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
