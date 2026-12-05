"""T88: FOMC-cycle even weeks in SPY (Cieslak, Morse & Vissing-Jorgensen 2019). SPY on weeks 0/2/4/6, T-bills otherwise.

Pre-registration: TradingVault/Research/2026-12-04-t88-prereg.md (rules fixed before any return was computed).
Usage: python3 wrds_lab/backtest_t88.py                    research 1995-2021 -> ~/trading/data/t88/t88_research.json
       T88_WINDOW=sealed python3 wrds_lab/backtest_t88.py   ONCE, only after a research pass
Cycle time in trading days from the latest scheduled statement day (day 0): week 0 = -1..+3, week 2 = +9..+13,
week 4 = +19..+23, week 6 = +29..+33; the day before the next day 0 is always week 0.
"""
import json
import os
from math import erf, sqrt

import numpy as np
import pandas as pd

WIN = os.environ.get("T88_WINDOW", "research")
OUT = os.path.expanduser("~/trading/data/t88")
SRC = os.path.expanduser("~/trading/data/t88_t89" + ("" if WIN == "research" else "/sealed_t88"))
FOMC = os.path.expanduser("~/trading/data/t78/fomc_scheduled.csv")
H0, H1 = {"research": ("1995-01-01", "2021-12-31"), "sealed": ("2022-01-01", "2025-12-31")}[WIN]
SUBS = {"research": [("1995", "2003"), ("2004", "2012"), ("2013", "2021")], "sealed": [("2022", "2023"), ("2024", "2025")]}[WIN]
EVEN_K = set(range(0, 4)) | set(range(9, 14)) | set(range(19, 24)) | set(range(29, 34))
HALF_SPREAD, FEE_BP = 0.005, 0.15e-4
N_RAND, N_BOOT, SEED, TRIALS, BLOCK = 1000, 10_000, 88, 116, 5


def even_mask(days, fomc):
    pos = np.searchsorted(days.values, fomc.values)
    zero = sorted({int(p) for p, f in zip(pos, fomc) if p < len(days) and days[p] == f})
    zero = np.array(zero)
    i = np.arange(len(days))
    last = np.searchsorted(zero, i, side="right") - 1
    nxt = np.searchsorted(zero, i, side="right")
    k = np.where(last >= 0, i - zero[np.clip(last, 0, None)], -999)
    to_next = np.where(nxt < len(zero), zero[np.clip(nxt, None, len(zero) - 1)] - i, 999)
    even = np.isin(k, list(EVEN_K)) | (to_next == 1)
    return even & (last >= 0), last


def boot(v, groups, lv):
    g = pd.DataFrame({"v": v, "g": groups}).groupby("g")["v"].agg(["sum", "count"])
    s, c = g["sum"].values, g["count"].values
    idx = np.random.default_rng(SEED).integers(0, len(g), size=(N_BOOT, len(g)))
    m = s[idx].sum(1) / c[idx].sum(1)
    a = (1 - lv) / 2
    return float(np.quantile(m, a)), float(np.quantile(m, 1 - a)), float(m.std())


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(OUT, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    os.makedirs(OUT, exist_ok=True)
    d = pd.read_parquet(os.path.join(SRC, "dsf.parquet"))
    d = d[d["ticker"] == "SPY"].sort_values("date").drop_duplicates("date").set_index("date")
    rf = pd.read_parquet(os.path.join(SRC, "rf.parquet")).set_index("date")["rf"].astype(float)
    days = pd.DatetimeIndex(d.index)
    fomc = pd.to_datetime(pd.read_csv(FOMC)["decision_date"])
    even, cyc = even_mask(days, fomc)
    ret = d["ret"].astype(float).values
    px = d["prc"].astype(float).abs().values
    ex = ret - rf.reindex(days).fillna(0.0).values
    cost = HALF_SPREAD / px + FEE_BP
    c_in = np.zeros(len(days))
    c_out = np.zeros(len(days))
    for i in range(1, len(days)):
        if even[i] and not even[i - 1]:
            c_in[i] = cost[i - 1]
        if even[i] and (i + 1 == len(days) or not even[i + 1]):
            c_out[i] = cost[i]
    win = (days >= H0) & (days <= H1)
    on = win & even
    net, net2 = ex - c_in - c_out, ex - 2 * (c_in + c_out)
    v = net[on]
    mean = float(v.mean())
    lo, hi, sd = boot(v, cyc[on], 0.95)
    lo90, hi90, _ = boot(v, cyc[on], 0.90)
    tt = mean / sd
    p = 2 * (1 - 0.5 * (1 + erf(abs(tt) / sqrt(2))))
    load = float((c_in + c_out)[on].mean())
    wi = np.flatnonzero(win)
    rng = np.random.default_rng(SEED)
    nb = int(np.ceil(on.sum() / BLOCK))
    starts = rng.integers(0, len(wi) - BLOCK, size=(N_RAND, nb))
    rnd = np.array([ex[wi[(s[:, None] + np.arange(BLOCK)).ravel()]].mean() for s in starts]) - load
    dd = days[on]
    subs = {f"{a}-{b}": float(v[(dd >= f"{a}-01-01") & (dd <= f"{b}-12-31")].mean()) for a, b in SUBS}
    odd = win & ~even
    book = np.where(even, net + rf.reindex(days).fillna(0.0).values, rf.reindex(days).fillna(0.0).values)[win]
    eq = np.cumprod(1 + book)
    spy_eq = np.cumprod(1 + ret[win])
    yrs = win.sum() / 252
    res = {"window": WIN, "days": int(win.sum()), "in_market_days": int(on.sum()), "share_in": float(on.sum() / win.sum()),
           "switches_per_year": float((c_in[win] > 0).sum() / yrs), "mean_day_net_excess": mean,
           "mean_day_2x": float(net2[on].mean()), "mean_day_gross_excess": float(ex[on].mean()), "cost_per_day": load,
           "ci95": [lo, hi], "ci90": [lo90, hi90], "t": tt, "p": p, "bonferroni_p": min(1.0, p * TRIALS), "hlz_t3": bool(tt >= 3),
           "random_p50": float(np.quantile(rnd, 0.5)), "random_p90": float(np.quantile(rnd, 0.9)), "subperiods": subs,
           "info_odd_mean_gross_excess": float(ex[odd].mean()), "info_even_minus_odd_gross": float(ex[on].mean() - ex[odd].mean()),
           "info_win_rate_days": float((v > 0).mean()), "info_cagr_book": float(eq[-1] ** (1 / yrs) - 1),
           "info_cagr_spy": float(spy_eq[-1] ** (1 / yrs) - 1), "info_maxdd_book": float((eq / np.maximum.accumulate(eq) - 1).min()),
           "info_maxdd_spy": float((spy_eq / np.maximum.accumulate(spy_eq) - 1).min())}
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_day_2x"] > 0, "4_two_of_three_subs": sum(x > 0 for x in subs.values()) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_day_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t88_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(OUT, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
