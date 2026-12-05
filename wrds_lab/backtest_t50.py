"""T50: buy SPY at the open on |gap| >= 2% days, sell at the close (StatOasis gap study). Pre-registration:
TradingVault/Research/2026-11-12-t50-prereg.md. Usage: python3 backtest_t50.py research | sealed (once, after a pass)"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t30 as t30  # noqa: E402  (argv research/sealed picks the data set)

WIN = t30.WIN
b56 = t30.b56
OUT = os.path.join(os.path.dirname(t30.OUT), "t50")
os.makedirs(OUT, exist_ok=True)
START, END = {"research": ("2003-09-10", "2021-12-31"), "sealed": ("2022-01-03", "2025-12-31")}[WIN]
COST, TH, NBOOT, NRAND = 0.0003, 0.02, 10000, 1000


def stats(r, rng):
    r = np.asarray(r, float)
    w, l = r[r > 0], r[r <= 0]
    boot = np.array([rng.choice(r, len(r)).mean() for _ in range(NBOOT)]) if len(r) else np.array([np.nan])
    eq = np.cumprod(1 + r) if len(r) else np.array([1.0])
    return {"n": int(len(r)), "win_rate": float((r > 0).mean()) if len(r) else None, "avg_win": float(w.mean()) if len(w) else None,
            "avg_loss": float(l.mean()) if len(l) else None, "expectancy": float(r.mean()) if len(r) else None,
            "profit_factor": float(w.sum() / -l.sum()) if len(l) and l.sum() < 0 else None,
            "max_dd": float((eq / np.maximum.accumulate(eq) - 1).min()),
            "ci95": [float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))]}


def main():
    rng = np.random.default_rng(50)
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    s = t30.SPY
    c, o = C[s].astype(float), O[s].astype(float)
    gap = o / c.shift(1) - 1
    oc = c / o - 1
    nxt = c.shift(-1) / o - 1
    five = c.shift(-4) / o - 1
    days = days_all[(days_all >= pd.Timestamp(START)) & (days_all <= pd.Timestamp(END))]
    g, r = gap.reindex(days), oc.reindex(days)
    sel = g.abs() >= TH
    t = r[sel].dropna()
    res = {"window": f"{days[0].date()}..{days[-1].date()}", "sessions": int(len(days)), "valid_gap_days": int(g.notna().sum())}
    res["base"] = stats(t - COST, rng)
    res["stress_2x"] = stats(t - 2 * COST, rng)
    res["by_year"] = {int(y): [int(len(x)), float((x - COST).mean())] for y, x in t.groupby(t.index.year)}
    res["gap_up"] = stats(r[sel & (g > 0)].dropna() - COST, rng)
    res["gap_down"] = stats(r[sel & (g < 0)].dropna() - COST, rng)
    allr = r.dropna()
    rnd = [allr.sample(len(t), random_state=int(rng.integers(1e9))).mean() - COST for _ in range(NRAND)]
    res["random"] = {"p50": float(np.percentile(rnd, 50)), "p90": float(np.percentile(rnd, 90)), "all_days_mean": float(allr.mean() - COST)}
    subs = {"2003-2009": ("2003-09-10", "2009-12-31"), "2010-2015": ("2010-01-01", "2015-12-31"), "2016-2021": ("2016-01-01", "2021-12-31")}
    res["sub_periods"] = {k: (int(len(x)), float((x - COST).mean()) if len(x) else None)
                          for k, (a, b) in subs.items() for x in [t[(t.index >= a) & (t.index <= b)]]} if WIN == "research" else None
    res["info"] = {"gap_ge_1pct": stats(r[g.abs() >= 0.01].dropna() - COST, rng),
                   "hold_to_next_close": stats(nxt.reindex(days)[sel].dropna() - COST, rng),
                   "hold_5_closes": stats(five.reindex(days)[sel].dropna() - COST, rng)}
    yrs = len(days) / 252
    res["usd_per_year_3k_1x"] = float((t - COST).sum() * 3000 / yrs)
    b = res["base"]
    if WIN == "research":
        chk = {"1_expectancy_gt0_ci_above0": b["expectancy"] > 0 and b["ci95"][0] > 0,
               "2_stress_gt0": res["stress_2x"]["expectancy"] > 0,
               "3_all_sub_periods_gt0": all(v[1] is not None and v[1] > 0 for v in res["sub_periods"].values()),
               "4_beats_random_p90": b["expectancy"] > res["random"]["p90"]}
    else:
        chk = {"1_expectancy_gt0": b["expectancy"] > 0, "2_stress_gt0": res["stress_2x"]["expectancy"] > 0}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t50_{WIN}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN == "sealed":
        rp = os.path.join(OUT, "t50_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")):
            raise SystemExit("sealed runs only after a research pass")
        if os.path.exists(os.path.join(OUT, "t50_sealed.json")):
            raise SystemExit("sealed already run once")
    main()
