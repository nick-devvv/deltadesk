"""T40: SPY 15-min opening range + 5-min close outside + 1-min break-and-retest (Jdub Trades), 2R, shares, intraday.

Pre-registration: TradingVault/Research/2026-11-11-t40-prereg.md (written before the SPY bars were downloaded).
Usage: python3 backtest_t40.py research | sealed (ONCE, only after a research pass) | info2026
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
DATA = next(os.path.expanduser(c) for c in ("~/mnt/trading/data", "~/trading/data") if os.path.isdir(os.path.expanduser(c)))
D, OUT = os.path.join(DATA, "t40"), os.path.join(DATA, "t40", "results")
WINS = {"research": ("2016-01-01", "2021-12-31"), "sealed": ("2022-01-01", "2025-12-31"), "info2026": ("2026-01-01", "2099-12-31")}
SUBS = {"research": [(2016, 2017), (2018, 2019), (2020, 2021)], "sealed": [(2022, 2023), (2024, 2025)], "info2026": []}
HALF = {2016: (.0053, .0050), 2017: (.0053, .0051), 2018: (.0064, .0058), 2019: (.0063, .0055), 2020: (.0084, .0065),
        2021: (.0073, .0057), 2022: (.0117, .0078), 2023: (.0103, .0055), 2024: (.0145, .0073), 2025: (.0235, .0084),
        2026: (.0172, .0086)}
STOP_SLIP, FEE_RT, E0, RISK, LEV, NRAND = 0.01, 0.3e-4, 3000.0, 0.01, 4.0, 200
EARLY = ast.literal_eval(re.search(r"EARLY = (\{.*?\})", open(os.path.join(HERE, "backtest_t12.py")).read(), re.S).group(1))


def load(a, b):
    ys = range(int(a[:4]), min(int(b[:4]), 2100) + 1)
    parts = [pd.read_parquet(os.path.join(D, f"spy_{y}.parquet")) for y in ys if os.path.exists(os.path.join(D, f"spy_{y}.parquet"))]
    d = pd.concat(parts, ignore_index=True)
    d["ts"] = pd.to_datetime(d["ts"])
    d = d[(d["ts"] >= a) & (d["ts"] < pd.Timestamp(b) + pd.Timedelta(days=1))].drop_duplicates("ts").sort_values("ts")
    mm = d["ts"].dt.hour * 60 + d["ts"].dt.minute
    d = d[(mm >= 570) & (mm <= 959)]
    return d[~d["ts"].dt.strftime("%Y-%m-%d").isin(EARLY)].reset_index(drop=True)


def setup(m, o, h, l, c):
    """Returns (side, entry_index, stop) or None."""
    orb = m <= 584
    if not orb.any() or orb.all():
        return None
    orh, orl = h[orb].max(), l[orb].min()
    side, start = 0, None
    for k in range(21):                                   # 5-min bars starting 09:45 .. 11:25
        a0 = 585 + 5 * k
        idx = np.flatnonzero((m >= a0) & (m <= a0 + 4))
        if not len(idx):
            continue
        cl = c[idx[-1]]
        if cl > orh or cl < orl:
            side, start = (1 if cl > orh else -1), idx[-1] + 1
            break
    if not side:
        return None
    ret = trig = None
    for j in range(start, len(m)):
        if m[j] > 689:
            break
        if side == 1:
            if c[j] < orl:
                return None
            if ret is None and l[j] <= orh:
                ret = j
            if ret is not None and c[j] > orh:
                trig = j
                break
        else:
            if c[j] > orh:
                return None
            if ret is None and h[j] >= orl:
                ret = j
            if ret is not None and c[j] < orl:
                trig = j
                break
    if trig is None or trig + 1 >= len(m) or m[trig + 1] > 690:
        return None
    e = trig + 1
    stop = (l[ret:trig + 1].min() - 0.01) if side == 1 else (h[ret:trig + 1].max() + 0.01)
    if side * (o[e] - stop) <= 0:
        return None
    return side, e, stop


def outcome(side, e, stop, m, o, h, l, c, y, cm=1.0):
    entry = o[e]
    R = abs(entry - stop)
    tgt = entry + side * 2 * R
    fl = np.flatnonzero(m >= 955)
    k = int(fl[0]) if len(fl) else len(m)
    px, kind = None, "time"
    for j in range(e, k):
        hs = (l[j] <= stop) if side == 1 else (h[j] >= stop)
        ht = (h[j] >= tgt) if side == 1 else (l[j] <= tgt)
        if hs:
            px = stop if j == e else (min(stop, o[j]) if side == 1 else max(stop, o[j]))
            kind = "stop"
            break
        if ht:
            px, kind = tgt, "target"
            break
    if px is None:
        px = o[k] if k < len(m) else c[-1]
    eh, xh = HALF.get(y, HALF[max(HALF)])
    cost = cm * (eh + xh + (STOP_SLIP if kind == "stop" else 0.0) + FEE_RT * entry)
    gross = side * (px - entry)
    touch = bool((l[e] <= stop) if side == 1 else (h[e] >= stop))
    return {"entry": entry, "R": R, "gross": gross, "cost": cost, "net_R": (gross - cost) / R, "kind": kind, "touch": touch}


def run(mode):
    a, b = WINS[mode]
    d = load(a, b)
    rows = []
    for day, g in d.groupby(d["ts"].dt.normalize()):
        m = (g["ts"].dt.hour * 60 + g["ts"].dt.minute).to_numpy()
        o, h, l, c = (g[x].to_numpy(float) for x in "ohlc")
        s = setup(m, o, h, l, c)
        if s is None:
            continue
        side, e, stop = s
        dist = abs(o[e] - stop)
        r1 = outcome(side, e, stop, m, o, h, l, c, day.year)
        r2 = outcome(side, e, stop, m, o, h, l, c, day.year, 2.0)
        up = outcome(1, e, o[e] - dist, m, o, h, l, c, day.year)
        dn = outcome(-1, e, o[e] + dist, m, o, h, l, c, day.year)
        rows.append({"day": day, "side": side, "entry": r1["entry"], "R": r1["R"], "net_R": r1["net_R"], "net_R_2x": r2["net_R"],
                     "gross_R": r1["gross"] / r1["R"], "cost_R": r1["cost"] / r1["R"], "kind": r1["kind"], "touch": r1["touch"],
                     "rand_up": up["net_R"], "rand_dn": dn["net_R"], "pnl_ps": r1["gross"] - r1["cost"]})
    return pd.DataFrame(rows), d["ts"].dt.normalize().nunique(), sorted(d["ts"].dt.normalize().unique())


def main():
    os.makedirs(OUT, exist_ok=True)
    tr, ndays, days = run(MODE)
    tr.to_parquet(os.path.join(OUT, f"t40_{MODE}_trades.parquet"), index=False)
    x = tr["net_R"].to_numpy()
    bm = x[np.random.default_rng(400).integers(0, len(x), size=(2000, len(x)))].mean(1)
    rng = np.random.default_rng(40)
    U, Dn = tr["rand_up"].to_numpy(), tr["rand_dn"].to_numpy()
    rnd = np.array([np.where(rng.random(len(tr)) < 0.5, U, Dn).mean() for _ in range(NRAND)])
    # $3k account, 1% risk, <= 4x notional, compounding by day
    E, eq, dr = E0, [], {}
    for t in tr.itertuples():
        sh = min(RISK * E / t.R, LEV * E / t.entry)
        p = sh * t.pnl_ps
        dr[t.day] = p / E
        E += p
        eq.append(E)
    eq = pd.Series([E0] + eq)
    yrs = ndays / 252
    cagr = (E / E0) ** (1 / yrs) - 1
    yr = tr["day"].dt.year
    subs = {f"{y0}-{y1}": float(tr.loc[(yr >= y0) & (yr <= y1), "net_R"].mean()) for y0, y1 in SUBS[MODE]}
    res = {"mode": MODE, "days_in_data": int(ndays), "trades": int(len(tr)), "trade_days_share": float(len(tr) / ndays),
           "long_share": float((tr["side"] == 1).mean()), "win_rate": float((x > 0).mean()),
           "avg_win_R": float(x[x > 0].mean()), "avg_loss_R": float(x[x <= 0].mean()),
           "mean_gross_R": float(tr["gross_R"].mean()), "mean_cost_R": float(tr["cost_R"].mean()),
           "mean_net_R": float(x.mean()), "ci95_net_R": [float(np.percentile(bm, 2.5)), float(np.percentile(bm, 97.5))],
           "mean_net_R_2x": float(tr["net_R_2x"].mean()),
           "random_dir_p90_R": float(np.percentile(rnd, 90)), "random_dir_median_R": float(np.median(rnd)),
           "profit_factor": float(x[x > 0].sum() / -x[x <= 0].sum()),
           "exits": tr["kind"].value_counts().to_dict(), "entry_minute_stop_touch_share": float(tr["touch"].mean()),
           "median_stop_distance_usd": float(tr["R"].median()),
           "subperiods_net_R": subs, "by_year_net_R": {int(k): float(v) for k, v in tr.groupby(yr)["net_R"].mean().items()},
           "by_year_trades": {int(k): int(v) for k, v in tr.groupby(yr).size().items()},
           "account_3k_info": {"final": float(E), "cagr": float(cagr), "usd_per_year_cagr_x_3k": float(cagr * E0),
                               "worst_drop_at_trades": float((eq / eq.cummax() - 1).min())}}
    bp = os.path.join(DATA, "t30", {"research": "t12a_research_1.0.parquet", "sealed": "t12a_sealed_1.0.parquet"}.get(MODE, "x"))
    if os.path.exists(bp):
        band = pd.read_parquet(bp)["r"]
        s = pd.Series(dr).reindex(pd.DatetimeIndex(days)).fillna(0.0)
        j = pd.concat([s, band], axis=1, join="inner")
        res["corr_daily_with_T12a_info"] = float(j.corr().iloc[0, 1])
    if MODE == "research":
        res["checks"] = {"1_mean_pos_ci_excl_0": bool(x.mean() > 0 and res["ci95_net_R"][0] > 0),
                         "2_above_random_p90": bool(x.mean() > res["random_dir_p90_R"]),
                         "3_pos_at_2x_costs": bool(res["mean_net_R_2x"] > 0),
                         "4_subperiods_2_of_3": bool(sum(v > 0 for v in subs.values()) >= 2)}
        res["pass"] = all(res["checks"].values())
    elif MODE == "sealed":
        res["checks"] = {"sealed_mean_pos": bool(x.mean() > 0), "sealed_above_random_median": bool(x.mean() > res["random_dir_median_R"])}
        res["pass"] = all(res["checks"].values())
    json.dump(res, open(os.path.join(OUT, f"t40_{MODE}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if MODE not in WINS:
        raise SystemExit(__doc__)
    if MODE == "sealed":
        rp = os.path.join(OUT, "t40_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")):
            raise SystemExit("sealed runs only after a research pass")
    main()
