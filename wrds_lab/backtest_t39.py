"""T39: VWAP trend on QQQ (Zarattini & Aziz 2023), shares, intraday, 1-minute Alpaca SIP bars.

Pre-registration: TradingVault/Research/2026-11-11-t39-prereg.md (written before any T39 number).
Usage: python3 backtest_t39.py research | sealed (ONCE, only after a research pass) | info2026
Implementation notes fixed before results:
- Bars 09:30..15:59 only; half days (backtest_t12.EARLY, parsed from its source) excluded.
- pos_j = the target from the previous bar's close (signal bars 09:31..15:53), 0 from the first bar at/after 15:55
  (FLAT); gross P&L = sum pos_j x (open_{j+1} - open_j) / P0, P0 = the open of the day's first fill.
- Fill cost per share traded: half-spread by fill time (before 10:00: the year's open value; else $0.005) + 0.15 bp
  of price; |dpos| shares traded at each change (a flip is 2).
- Random sets: each segment (constant nonzero position between fills) gets a random side; gross only.
"""
import ast
import json
import os
import re
import sys

import numpy as np
import pandas as pd

MODE = sys.argv[1] if len(sys.argv) > 1 else ""
HERE = os.path.dirname(os.path.abspath(__file__))
D = next(os.path.expanduser(c) for c in ("~/mnt/trading/data/t32", "~/trading/data/t32") if os.path.isdir(os.path.expanduser(c)))
DATA = os.path.dirname(D)
OUT = os.path.join(DATA, "t39")
WINS = {"research": ("2016-01-01", "2021-12-31"), "sealed": ("2022-01-01", "2025-12-31"), "info2026": ("2026-01-01", "2099-12-31")}
SUBS = {"research": [(2016, 2017), (2018, 2019), (2020, 2021)], "sealed": [(2022, 2023), (2024, 2025)], "info2026": []}
OPEN_HALF = {2016: 0.005, 2017: 0.005, 2018: 0.005, 2019: 0.0075}     # T32 Amendment 1; 2020 onward 0.0125
MID_HALF, FEE_SIDE, E0, NRAND = 0.005, 0.15e-4, 3000.0, 200
EARLY = ast.literal_eval(re.search(r"EARLY = (\{.*?\})", open(os.path.join(HERE, "backtest_t12.py")).read(), re.S).group(1))


def load(a, b):
    ys = range(int(a[:4]), min(int(b[:4]), 2100) + 1)
    parts = [pd.read_parquet(os.path.join(D, f"qqq_{y}.parquet")) for y in ys if os.path.exists(os.path.join(D, f"qqq_{y}.parquet"))]
    d = pd.concat(parts, ignore_index=True)
    d["ts"] = pd.to_datetime(d["ts"])
    d = d[(d["ts"] >= a) & (d["ts"] < pd.Timestamp(b) + pd.Timedelta(days=1))].drop_duplicates("ts").sort_values("ts")
    hm = d["ts"].dt.hour * 60 + d["ts"].dt.minute
    d = d[(hm >= 570) & (hm <= 959)]
    return d[~d["ts"].dt.strftime("%Y-%m-%d").isin(EARLY)].reset_index(drop=True)


def day_run(m, y, o, h, l, c, v, flat_min=955, last_sig=953):
    typ = (h + l + c) / 3
    vw = np.cumsum(typ * v) / np.maximum(np.cumsum(v), 1e-9)
    tg = np.where(c > vw, 1.0, np.where(c < vw, -1.0, np.nan))
    tg[(m < 571) | (m > last_sig)] = np.nan
    tg = pd.Series(tg).ffill().fillna(0.0).to_numpy()
    pos = np.r_[0.0, tg[:-1]]                                 # held from bar j's open
    fl = np.flatnonzero(m >= flat_min)
    k = int(fl[0]) if len(fl) else len(o) - 1                  # flatten at this bar's open
    pos[k:] = 0.0
    pos = pos[:k + 1]
    first = np.flatnonzero(pos != 0)
    if not len(first):
        return None
    P0 = o[first[0]]
    dpos = np.abs(np.diff(np.r_[0.0, pos]))
    seg_pnl = pos[:k] * (o[1:k + 1] - o[:k])
    gross = seg_pnl.sum() / P0
    half = np.where(m[:k + 1] < 600, OPEN_HALF.get(y, 0.0125), MID_HALF)
    cost = (dpos * (half + FEE_SIDE * o[:k + 1])).sum() / P0
    # segments: runs of constant nonzero position
    seg_id = np.cumsum(np.r_[1, (np.diff(pos[:k]) != 0).astype(int)]) if k > 0 else np.array([], int)
    segs = []
    if k > 0:
        s = pd.DataFrame({"id": seg_id, "pos": pos[:k], "d": o[1:k + 1] - o[:k]})
        g = s.groupby("id").agg(pos=("pos", "first"), d=("d", "sum"))
        segs = (g.loc[g["pos"] != 0, "d"] / P0).to_list()
    return {"gross": gross, "cost": cost, "fills": int((dpos > 0).sum()), "segs": segs}


def run_window(a, b, flat_min=955, last_sig=953):
    d = load(a, b)
    rows, segs = [], []
    for day, g in d.groupby(d["ts"].dt.normalize()):
        r = day_run((g["ts"].dt.hour * 60 + g["ts"].dt.minute).to_numpy(), day.year, *(g[k].to_numpy(float) for k in ("o", "h", "l", "c", "v")),
                    flat_min=flat_min, last_sig=last_sig)
        if r is None:
            rows.append({"day": day, "gross": 0.0, "cost": 0.0, "fills": 0})
            continue
        rows.append({"day": day, "gross": r["gross"], "cost": r["cost"], "fills": r["fills"]})
        segs += [(day, x) for x in r["segs"]]
    t = pd.DataFrame(rows).set_index("day")
    t["net"], t["net2x"] = t["gross"] - t["cost"], t["gross"] - 2 * t["cost"]
    return t, pd.DataFrame(segs, columns=["day", "d"])


def acct(r):
    eq = (1 + r).cumprod()
    yrs = len(r) / 252
    cagr = eq.iloc[-1] ** (1 / yrs) - 1
    return {"cagr": float(cagr), "usd_per_year_cagr_x_3k": float(cagr * E0), "worst_drop": float((eq / eq.cummax() - 1).min()),
            "sharpe": float(r.mean() / r.std() * np.sqrt(252)) if r.std() > 0 else None}


def main():
    a, b = WINS[MODE]
    os.makedirs(OUT, exist_ok=True)
    t, sg = run_window(a, b)
    t.to_parquet(os.path.join(OUT, f"t39_{MODE}_days.parquet"))
    n = t["net"].to_numpy()
    bs = np.random.default_rng(390).integers(0, len(n), size=(2000, len(n)))
    bm = n[bs].mean(1)
    # random directions per segment (gross)
    days = sg["day"].to_numpy()
    di = pd.factorize(days)[0]
    rng = np.random.default_rng(39)
    nd = len(t)
    rnd = np.array([np.bincount(di, weights=sg["d"].to_numpy() * rng.choice([-1.0, 1.0], len(sg)), minlength=di.max() + 1).sum() / nd
                    for _ in range(NRAND)])
    yr = t.index.year
    subs = {f"{y0}-{y1}": float(t.loc[(yr >= y0) & (yr <= y1), "net"].mean() * 1e4) for y0, y1 in SUBS[MODE]}
    res = {"mode": MODE, "window": f"{t.index[0]:%Y-%m-%d}..{t.index[-1]:%Y-%m-%d}", "days": int(len(t)),
           "fills_per_day": float(t["fills"].mean()), "segments": int(len(sg)),
           "gross_bp_day": float(t["gross"].mean() * 1e4), "cost_bp_day": float(t["cost"].mean() * 1e4),
           "net_bp_day": float(n.mean() * 1e4), "ci95_net_bp_day": [float(np.percentile(bm, 2.5) * 1e4), float(np.percentile(bm, 97.5) * 1e4)],
           "net_2x_bp_day": float(t["net2x"].mean() * 1e4),
           "random_dir_gross_p90_bp": float(np.percentile(rnd, 90) * 1e4), "random_dir_gross_median_bp": float(np.median(rnd) * 1e4),
           "day_win_rate_net": float((n > 0).mean()), "subperiods_net_bp_day": subs,
           "by_year_net_bp_day": {int(y): float(v * 1e4) for y, v in t["net"].groupby(yr).mean().items()},
           "by_year_gross_bp_day": {int(y): float(v * 1e4) for y, v in t["gross"].groupby(yr).mean().items()},
           "account_1x_info": acct(t["net"]), "account_1x_2xcost_info": acct(t["net2x"])}
    band_p = os.path.join(DATA, "t30", "t12a_research_1.0.parquet" if MODE == "research" else "t12a_sealed_1.0.parquet")
    if os.path.exists(band_p) and MODE != "info2026":
        band = pd.read_parquet(band_p)["r"]
        j = pd.concat([t["net"], band], axis=1, join="inner").dropna()
        res["corr_with_T12a_band_info"] = float(j.corr().iloc[0, 1])
    t2, _ = run_window(a, b, flat_min=959, last_sig=957)
    res["flat_1559_info_net_bp_day"] = float(t2["net"].mean() * 1e4)
    if MODE == "research":
        res["checks"] = {"1_mean_pos_ci_excl_0": bool(n.mean() > 0 and res["ci95_net_bp_day"][0] > 0),
                         "2_gross_above_random_p90": bool(res["gross_bp_day"] > res["random_dir_gross_p90_bp"]),
                         "3_pos_at_2x_costs": bool(res["net_2x_bp_day"] > 0),
                         "4_subperiods_2_of_3": bool(sum(v > 0 for v in subs.values()) >= 2)}
        res["pass"] = all(res["checks"].values())
    elif MODE == "sealed":
        res["checks"] = {"sealed_mean_pos": bool(n.mean() > 0),
                         "sealed_gross_above_random_median": bool(res["gross_bp_day"] > res["random_dir_gross_median_bp"])}
        res["pass"] = all(res["checks"].values())
    json.dump(res, open(os.path.join(OUT, f"t39_{MODE}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if MODE not in WINS:
        raise SystemExit(__doc__)
    if MODE == "sealed":
        rp = os.path.join(OUT, "t39_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")):
            raise SystemExit("sealed runs only after a research pass")
    main()
