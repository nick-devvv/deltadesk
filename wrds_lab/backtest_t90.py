"""T90: front-running 60/40 rebalancers (Harvey, Mazzoleni & Melone 2025), long/short SPY vs IEF, next-open fills.

Pre-registration: TradingVault/Research/2026-12-04-t90-prereg.md (rules from the paper's Section 4 and Appendix B).
Usage: python3 wrds_lab/backtest_t90.py                    research 2002-09..2021-12 -> ~/trading/data/t90/t90_research.json
       T90_WINDOW=sealed python3 wrds_lab/backtest_t90.py   ONCE, only after a research pass
Signals use day t's close. Main rule: the position W_t starts at day t+1's open; day t+1 earns W_{t-1} on the overnight
spread return and W_t on the open-to-close spread return. Overnight = total-return day / open-to-close (keeps dividends).
"""
import json
import os
from math import erf, sqrt

import numpy as np
import pandas as pd

WIN = os.environ.get("T90_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t90")
SRC = BASE if WIN == "research" else os.path.join(BASE, "sealed")
H0, H1 = {"research": ("2002-09-01", "2021-12-31"), "sealed": ("2022-01-01", "2025-12-31")}[WIN]
SUBS = {"research": [("2002", "2008"), ("2009", "2015"), ("2016", "2021")], "sealed": [("2022", "2023"), ("2024", "2025")]}[WIN]
TARGET, SCALE, DELTAS, WEEK4 = 0.60, 0.015, np.round(np.arange(0, 0.02501, 0.001), 4), 5
HALF_SPREAD, FEE_BP = 0.005, 0.15e-4
N_RAND, N_BOOT, SEED, TRIALS, MIN_SHIFT = 1000, 10_000, 90, 118, 63


def drift(w, rs, rb):
    a, b = w * (1 + rs), (1 - w) * (1 + rb)
    return a / (a + b)


def threshold_signal(rs, rb):
    out = np.zeros((len(DELTAS), len(rs)))
    for k, d in enumerate(DELTAS):
        w = TARGET
        for t in range(len(rs)):
            w = drift(w, rs[t], rb[t])
            out[k, t] = w - TARGET
            if abs(w - TARGET) >= d:
                w = TARGET
    return out.mean(0)


def calendar_signal(rs, rb, last_day):
    out, w = np.zeros(len(rs)), TARGET
    for t in range(len(rs)):
        w = drift(w, rs[t], rb[t])
        out[t] = w - TARGET
        if last_day[t]:
            w = TARGET
    return out


def pnl(W, ov, idr, cost, mult=1.0):
    """Day t P/L: the position set at close t-2 (traded at open t-1) earns the overnight into t; the one set at
    close t-1 (traded at open t) earns t's open-to-close; costs on the change traded at open t."""
    Wp = np.concatenate([[0.0], W[:-1]])            # position decided at close t-1, traded at open t
    Wpp = np.concatenate([[0.0], Wp[:-1]])          # position held overnight into day t
    return Wpp * ov + Wp * idr - mult * np.abs(Wp - Wpp) * cost


def boot(v, g, lv):
    df = pd.DataFrame({"v": v, "g": g}).groupby("g")["v"].agg(["sum", "count"])
    s, c = df["sum"].values, df["count"].values
    idx = np.random.default_rng(SEED).integers(0, len(df), size=(N_BOOT, len(df)))
    m = s[idx].sum(1) / c[idx].sum(1)
    a = (1 - lv) / 2
    return float(np.quantile(m, a)), float(np.quantile(m, 1 - a)), float(m.std())


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    d = pd.read_parquet(os.path.join(SRC, "dsf.parquet")).drop_duplicates(["ticker", "date"])
    piv = {c: d.pivot(index="date", columns="ticker", values=c).astype(float)[["SPY", "IEF"]] for c in ("openprc", "prc", "ret")}
    ok = piv["ret"].notna().all(1) & piv["openprc"].notna().all(1)
    days = piv["ret"].index[ok]
    R, O, C = piv["ret"].loc[days].values, piv["openprc"].loc[days].abs().values, piv["prc"].loc[days].abs().values
    rs, rb = R[:, 0], R[:, 1]
    mon = days.to_period("M")
    last_day = np.append(mon[1:] != mon[:-1], True)
    first_day = np.insert(mon[1:] != mon[:-1], 0, False)
    pos_from_end = pd.Series(0, index=days).groupby(mon).cumcount(ascending=False).values      # 0 = last trading day
    thr = threshold_signal(rs, rb)
    cal = calendar_signal(rs, rb, last_day)
    cal_mod = np.where(pos_from_end < WEEK4, np.sign(-cal), 0.0)
    lag4 = np.concatenate([np.zeros(4), cal[:-4]])
    cal_mod = np.where(first_day, np.sign(lag4), cal_mod)
    thr_mod = -thr / SCALE
    W = 0.5 * (thr_mod + cal_mod)
    idr = C / O - 1
    ov = (1 + R) / (1 + idr) - 1
    ovS, idS, dayS = ov[:, 0] - ov[:, 1], idr[:, 0] - idr[:, 1], rs - rb
    cost = (HALF_SPREAD / O + FEE_BP).sum(1)
    win = (days >= H0) & (days <= H1)
    p1, p2 = pnl(W, ovS, idS, cost), pnl(W, ovS, idS, cost, 2.0)
    v, g = p1[win], mon[win].astype(str)
    mean = float(v.mean())
    lo, hi, sd = boot(v, g, 0.95)
    lo90, hi90, _ = boot(v, g, 0.90)
    tt = mean / sd
    p = 2 * (1 - 0.5 * (1 + erf(abs(tt) / sqrt(2))))
    rng = np.random.default_rng(SEED)
    wi = np.flatnonzero(win)
    shifts = rng.integers(MIN_SHIFT, len(wi) - MIN_SHIFT, size=N_RAND)
    rnd = np.array([pnl(np.roll(W[wi], k), ovS[wi], idS[wi], cost[wi])[1:].mean() for k in shifts])
    dd = days[win]
    subs = {f"{a}-{b}": float(v[(dd >= f"{a}-01-01") & (dd <= f"{b}-12-31")].mean()) for a, b in SUBS}
    # info: paper timing (position at day t's close earns day t+1 close-to-close), halves, long-only form
    Wc = np.concatenate([[0.0], W[:-1]])
    paper = Wc * dayS - np.abs(np.diff(np.concatenate([[0.0], Wc]))) * (HALF_SPREAD / C + FEE_BP).sum(1)
    half_thr = pnl(0.5 * thr_mod, ovS, idS, cost)[win]
    half_cal = pnl(0.5 * cal_mod, ovS, idS, cost)[win]
    lo_on = (Wc >= 0)[win]
    lo_ret = np.where(lo_on, rs[win], 0.0) - np.abs(np.diff(np.concatenate([[1.0], lo_on.astype(float)]))) * (HALF_SPREAD / C[win, 0] + FEE_BP)
    yrs = win.sum() / 252
    eq_lo, eq_spy = np.cumprod(1 + lo_ret), np.cumprod(1 + rs[win])
    m89 = os.path.expanduser("~/trading/data/t89/t89_research_months.parquet")
    corr89 = None
    if WIN == "research" and os.path.exists(m89):
        t89 = pd.read_parquet(m89).set_index("month")["net"]
        mm = pd.Series(v, index=g).groupby(level=0).sum()
        both = pd.concat([mm, t89], axis=1, join="inner").dropna()
        corr89 = float(both.corr().iloc[0, 1])
    res = {"window": WIN, "days": int(win.sum()), "mean_day_net": mean, "mean_day_2x": float(p2[win].mean()),
           "mean_abs_W": float(np.abs(W[win]).mean()), "turnover_per_day": float(np.abs(np.diff(W[win])).mean()),
           "ann_return": mean * 252, "ann_vol": float(v.std() * sqrt(252)), "sharpe": float(mean / v.std() * sqrt(252)),
           "ci95": [lo, hi], "ci90": [lo90, hi90], "t": tt, "p": p, "bonferroni_p": min(1.0, p * TRIALS), "hlz_t3": bool(tt >= 3),
           "random_p50": float(np.quantile(rnd, 0.5)), "random_p90": float(np.quantile(rnd, 0.9)), "subperiods": subs,
           "win_rate_days": float((v > 0).mean()),
           "info_paper_timing_mean_day": float(paper[win].mean()), "info_paper_timing_sharpe": float(paper[win].mean() / paper[win].std() * sqrt(252)),
           "info_threshold_half_mean_day": float(half_thr.mean()), "info_calendar_half_mean_day": float(half_cal.mean()),
           "info_long_only_cagr": float(eq_lo[-1] ** (1 / yrs) - 1), "info_spy_cagr": float(eq_spy[-1] ** (1 / yrs) - 1),
           "info_long_only_share_in": float(lo_on.mean()), "info_corr_monthly_with_t89": corr89}
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_day_2x"] > 0, "4_two_of_three_subs": sum(x > 0 for x in subs.values()) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_day_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(BASE, f"t90_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(BASE, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
