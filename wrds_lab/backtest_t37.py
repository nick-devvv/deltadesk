"""T37: buy SPY/QQQ/IWM/DIA at the close after a down day while above the 200-day average, sell at the next open.

Pre-registration: TradingVault/Research/2026-11-11-t35-t37-prereg.md
Usage: python3 backtest_t37.py research | sealed (ONCE, only after a research pass)
"""
import json
import os
import sys

import numpy as np
import pandas as pd

WIN = sys.argv[1] if len(sys.argv) > 1 else ""
if WIN == "sealed":
    os.environ.update({"T56_DATA": "t6_sealed"})
import backtest_t56 as b56  # noqa: E402

OUT = os.path.join(os.path.dirname(b56.D), "t37")
os.makedirs(OUT, exist_ok=True)
WINS = {"research": ("1997-01-02", "2021-12-31"), "sealed": ("2022-01-03", "2025-12-31")}
SUBS = {"research": [(1997, 2001), (2002, 2006), (2007, 2011), (2012, 2016), (2017, 2021)], "sealed": [(2022, 2023), (2024, 2025)]}
COST, E0, NRAND = 0.0002, 3000.0, 200
ETFS = ["SPY", "QQQ", "IWM", "DIA"]


def nights():
    days, C, O, RET, dl, ff, RAWO = b56.panels()
    em = b56.etf_permnos()
    rows = []
    for t in ETFS:
        p = em[t]
        c, o, r = C[p], O[p], RET[p]
        sma = c.rolling(200, min_periods=200).mean()
        div = (c * (1 + r.shift(-1)) - c.shift(-1)).clip(lower=0)
        div = div.where(div <= 0.05 * c, 0.0)
        on = (o.shift(-1) + div) / c - 1
        df = pd.DataFrame({"etf": t, "date": days, "c": c.values, "up": (c > sma).values, "down": (c < c.shift(1)).values,
                           "on": on.values, "next": pd.Series(days).shift(-1).values,
                           "oc": (c / o - 1).values})
        rows.append(df)
    d = pd.concat(rows, ignore_index=True)
    d = d[np.isfinite(d["c"])]
    return d, ff


def run(win):
    if win == "sealed":
        prev = os.path.join(os.path.dirname(OUT).replace("t6_sealed", "t56"), "t37", "t37_research.json")
        if not (os.path.exists(prev) and json.load(open(prev)).get("pass")):
            raise SystemExit("T37 did not pass research: no sealed run (prereg).")
    a, b = WINS[win]
    d, ff = nights()
    d = d[(d["date"] >= a) & (d["date"] <= b)]
    ok = d["on"].notna() & np.isfinite(d["on"])
    up = d[ok & d["up"]]
    tr = up[up["down"]].copy()
    tr["net"] = tr["on"] - 2 * COST
    tr["net2"] = tr["on"] - 4 * COST
    x = tr["net"].to_numpy()
    g = tr.groupby("date")["net"].agg(["sum", "count"])
    k = np.random.default_rng(370).integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[k].sum(1) / g["count"].to_numpy()[k].sum(1)
    rng = np.random.default_rng(37)
    pools = {e: up.loc[up["etf"] == e, "on"].to_numpy() - 2 * COST for e in ETFS}
    cnt = tr["etf"].value_counts().to_dict()
    rnd = np.array([np.mean(np.concatenate([rng.choice(pools[e], size=n, replace=True) for e, n in cnt.items()]))
                    for _ in range(NRAND)])
    # $3k account: equal split among that night's signals; cash earns T-bills otherwise
    days = pd.DatetimeIndex(sorted(d["date"].unique()))
    night = tr.groupby("date")["net"].mean()
    E, eq = E0, []
    for t in days:
        E *= 1 + (night[t] if t in night.index else ff.get(t, 0.0))
        eq.append(E)
    eq = pd.Series(eq, index=days)
    yrs = len(days) / 252
    spy = d[(d["etf"] == "SPY")].set_index("date")["c"]
    spy_cagr = None
    res = {"window": f"{a}..{b}", "trades": int(len(tr)), "by_etf": {e: int(n) for e, n in cnt.items()},
           "nights_with_a_trade": int(len(night)), "share_of_sessions": float(len(night) / len(days)),
           "win_rate": float((x > 0).mean()), "avg_win_pct": float(x[x > 0].mean() * 100), "avg_loss_pct": float(x[x <= 0].mean() * 100),
           "mean_gross_bp": float(tr["on"].mean() * 1e4), "mean_net_bp": float(x.mean() * 1e4),
           "ci95_net_bp": [float(np.percentile(bm, 2.5) * 1e4), float(np.percentile(bm, 97.5) * 1e4)],
           "mean_net_2x_bp": float(tr["net2"].mean() * 1e4),
           "random_uptrend_nights_p90_bp": float(np.percentile(rnd, 90) * 1e4), "random_median_bp": float(np.median(rnd) * 1e4),
           "by_etf_net_bp": {e: float(g_["net"].mean() * 1e4) for e, g_ in tr.groupby("etf")},
           "account_3k": {"final": float(eq.iloc[-1]), "cagr": float((eq.iloc[-1] / E0) ** (1 / yrs) - 1),
                          "dollars_per_year_cagr_x_3k": float(((eq.iloc[-1] / E0) ** (1 / yrs) - 1) * E0),
                          "worst_drop": float((eq / eq.cummax() - 1).min())},
           "info_all_uptrend_nights_net_bp": {e: float(pools[e].mean() * 1e4) for e in ETFS},
           "info_all_nights_net_bp": {e: float((d.loc[ok & (d["etf"] == e), "on"] - 2 * COST).mean() * 1e4) for e in ETFS},
           "info_monday_open_to_close_net_bp": {e: float((d.loc[(d["etf"] == e) & (pd.DatetimeIndex(d["date"]).dayofweek == 0), "oc"] - 2 * COST).mean() * 1e4) for e in ("SPY", "QQQ")}}
    yy = pd.DatetimeIndex(tr["date"]).year
    res["subperiods_net_bp"] = {f"{y0}-{y1}": float(tr.loc[(yy >= y0) & (yy <= y1), "net"].mean() * 1e4) for y0, y1 in SUBS[win]}
    if win == "research":
        pos = sum(v > 0 for v in res["subperiods_net_bp"].values())
        res["checks"] = {"1_mean_pos_ci95_excl_0": bool(x.mean() > 0 and res["ci95_net_bp"][0] > 0),
                         "2_beats_random_p90": bool(x.mean() * 1e4 > res["random_uptrend_nights_p90_bp"]),
                         "3_pos_at_2x_costs": bool(res["mean_net_2x_bp"] > 0), "4_subperiods_3_of_5": bool(pos >= 3),
                         "subperiods_pos": f"{pos}/5"}
        res["pass"] = all(v for kk, v in res["checks"].items() if kk != "subperiods_pos")
    else:
        res["sealed_pass"] = bool(x.mean() > 0 and x.mean() * 1e4 > res["random_median_bp"])
    json.dump(res, open(os.path.join(OUT, f"t37_{win}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN not in WINS:
        raise SystemExit(__doc__)
    run(WIN)
