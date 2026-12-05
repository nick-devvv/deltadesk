"""T35: SPY last 30 minutes conditioned on dealer gamma (Baltussen et al. 2021; davidalmeida90 rule).

Pre-registration: TradingVault/Research/2026-11-11-t35-t37-prereg.md
Usage: python3 backtest_t35.py research | sealed (ONCE, only for a variant that passed research) | info2026
T35a: follow sign(09:30->15:30 move) when the prior close's GEX < 0, else no trade.
T35b: follow when GEX < 0, fade when GEX >= 0.
Fills: first quote after 15:30:01 (buy ask / sell bid), exit at the 15:59:59 quote (cross the spread).
"""
import json
import os
import sys

import numpy as np
import pandas as pd

MODE = sys.argv[1] if len(sys.argv) > 1 else ""
sys.argv = [sys.argv[0]]
import backtest_t12 as b12  # noqa: E402  (for the half-day list)

BASE = next(os.path.expanduser(c) for c in ("~/mnt/trading/data", "~/trading/data") if os.path.isdir(os.path.expanduser(c)))
OUT = os.path.join(BASE, "t35")
WINS = {"research": ("2011-05-02", "2021-12-31", "t12"), "sealed": ("2022-01-01", "2025-12-31", "t12_sealed"),
        "info2026": ("2026-01-01", "2026-12-31", "t12_fresh")}
SUBS = {"research": [(2011, 2014), (2015, 2018), (2019, 2021)], "sealed": [(2022, 2023), (2024, 2025)], "info2026": []}
NRAND, E0 = 200, 3000.0


def load(win):
    a, b, sub = WINS[win]
    d = os.path.join(BASE, sub)
    q = pd.concat([pd.read_parquet(os.path.join(d, f)) for f in sorted(os.listdir(d)) if f.startswith("day_")], ignore_index=True)
    q["date"] = pd.to_datetime(q["date"])
    q = q[(q["date"] >= a) & (q["date"] <= b) & ~q["date"].dt.strftime("%Y-%m-%d").isin(b12.EARLY)].sort_values("date")
    g = pd.read_csv(os.path.join(OUT, "DIX.csv"))
    g.columns = [c.strip().lower() for c in g.columns]
    g["date"] = pd.to_datetime(g["date"])
    g = g.sort_values("date")[["date", "gex"]].dropna()
    q = pd.merge_asof(q, g.rename(columns={"date": "gdate"}), left_on="date", right_on="gdate",
                      allow_exact_matches=False, direction="backward")
    q = q[q["gdate"].notna() & ((q["date"] - q["gdate"]).dt.days <= 5)]
    cols = ["open_bid", "open_ask", "pre_11_bid", "pre_11_ask", "post_11_bid", "post_11_ask", "close_bid", "close_ask"]
    good = q[cols].notna().all(axis=1)
    for p in ("open", "pre_11", "post_11", "close"):
        good &= q[f"{p}_ask"] > q[f"{p}_bid"]
    q = q[good].copy()
    q["m"] = ((q["pre_11_bid"] + q["pre_11_ask"]) / 2) / ((q["open_bid"] + q["open_ask"]) / 2) - 1
    return q.reset_index(drop=True)


def ret(q, side, cm=1.0):
    """Net return of going `side` (+1 long, -1 short) from the 15:30 fill to the close; cm=2 adds a half-spread a side."""
    eb, ea, xb, xa = q["post_11_bid"], q["post_11_ask"], q["close_bid"], q["close_ask"]
    he, hx = (ea - eb) / 2 * (cm - 1), (xa - xb) / 2 * (cm - 1)
    long_r = (xb - hx) / (ea + he) - 1
    short_r = 1 - (xa + hx) / (eb - he)
    return np.where(side > 0, long_r, short_r)


def evaluate(q, side, mode, name):
    t = q[side != 0].copy()
    s = side[side != 0]
    x = ret(t, s) * 1e4
    x2 = ret(t, s, 2.0) * 1e4
    rng = np.random.default_rng(350)
    bs = np.array([x[rng.integers(0, len(x), len(x))].mean() for _ in range(2000)])
    r35 = np.random.default_rng(35)
    rnd = np.array([ret(t, np.where(r35.random(len(t)) < 0.5, 1, -1)).mean() * 1e4 for _ in range(NRAND)])
    days = pd.DatetimeIndex(q["date"])
    daily = pd.Series(0.0, index=days)
    daily.loc[pd.DatetimeIndex(t["date"])] = x / 1e4
    eq = E0 * (1 + daily).cumprod()
    yrs = len(days) / 252
    res = {"trades": int(len(t)), "long": int((s > 0).sum()), "short": int((s < 0).sum()),
           "win_rate": float((x > 0).mean()), "mean_net_bp": float(x.mean()), "median_net_bp": float(np.median(x)),
           "mean_gross_mid_bp": float(((((t["close_bid"] + t["close_ask"]) / 2) / ((t["post_11_bid"] + t["post_11_ask"]) / 2) - 1) * s).mean() * 1e4),
           "ci95_net_bp": [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))], "mean_net_2x_bp": float(x2.mean()),
           "random_dir_p90_bp": float(np.percentile(rnd, 90)), "random_dir_median_bp": float(np.median(rnd)),
           "account_3k_1x": {"final": float(eq.iloc[-1]), "cagr": float((eq.iloc[-1] / E0) ** (1 / yrs) - 1),
                             "dollars_per_year_cagr_x_3k": float(((eq.iloc[-1] / E0) ** (1 / yrs) - 1) * E0),
                             "worst_drop": float((eq / eq.cummax() - 1).min())},
           "by_year_net_bp": {int(y): float(v) for y, v in pd.Series(x, index=pd.DatetimeIndex(t["date"])).groupby(lambda i: i.year).mean().items()},
           "by_year_trades": {int(y): int(v) for y, v in pd.Series(x, index=pd.DatetimeIndex(t["date"])).groupby(lambda i: i.year).size().items()}}
    try:
        band = pd.read_parquet(os.path.join(BASE, "t30", f"t12a_{'research' if mode == 'research' else 'sealed'}_1.0.parquet"))["r"]
        band.index = pd.DatetimeIndex(band.index)
        j = daily.index.intersection(band.index)
        res["corr_daily_with_band"] = float(np.corrcoef(daily.loc[j], band.loc[j])[0, 1])
    except Exception:  # noqa: BLE001
        pass
    yy = pd.DatetimeIndex(t["date"]).year
    subs = {f"{y0}-{y1}": float(x[(yy >= y0) & (yy <= y1)].mean()) for y0, y1 in SUBS[mode] if ((yy >= y0) & (yy <= y1)).any()}
    res["subperiods_net_bp"] = subs
    if mode == "research":
        pos = sum(v > 0 for v in subs.values())
        res["checks"] = {"1_mean_pos_ci95_excl_0": bool(x.mean() > 0 and res["ci95_net_bp"][0] > 0),
                         "2_beats_random_dir_p90": bool(x.mean() > res["random_dir_p90_bp"]),
                         "3_pos_at_2x_costs": bool(x2.mean() > 0), "4_subperiods_2_of_3": bool(pos >= 2)}
        res["pass"] = all(res["checks"].values())
    elif mode == "sealed":
        res["sealed_pass"] = bool(x.mean() > 0 and x.mean() > res["random_dir_median_bp"])
    return res


def main(mode):
    os.makedirs(OUT, exist_ok=True)
    prev = json.load(open(os.path.join(OUT, "t35_research.json"))) if os.path.exists(os.path.join(OUT, "t35_research.json")) else {}
    q = load(mode)
    sg = np.sign(q["m"].to_numpy())
    neg = (q["gex"] < 0).to_numpy()
    out = {"window": f"{q['date'].iloc[0]:%Y-%m-%d}..{q['date'].iloc[-1]:%Y-%m-%d}", "sessions": int(len(q)),
           "gex_negative_sessions": int(neg.sum())}
    for name, side in (("T35a", np.where(neg, sg, 0)), ("T35b", np.where(neg, sg, -sg))):
        if mode == "sealed" and not prev.get(name, {}).get("pass"):
            out[name] = {"skipped": "did not pass research: no sealed run (prereg)"}
            continue
        out[name] = evaluate(q, side.astype(int), mode, name)
    json.dump(out, open(os.path.join(OUT, f"t35_{mode}.json"), "w"), indent=1, default=str)
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    if MODE not in WINS:
        raise SystemExit(__doc__)
    main(MODE)
