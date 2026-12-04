"""T31: crypto trend (BTC-USD, ETH-USD above their 20-day SMA, else cash), daily, 0.30% per switch.

Pre-registration: TradingVault/Research/2026-11-11-t31-prereg.md
Usage: python3 backtest_t31.py research          (both coins, research checks)
       python3 backtest_t31.py sealed            (2022-2025, ONCE, only for a coin that passed research)
       python3 backtest_t31.py info2026          (2026 to the latest day, information)
Implementation details fixed before results:
- Position for day t (close t-1 -> close t) = 1 if close(t-1) > SMA20(t-1) (20 closes up to t-1), else 0. The SMA uses
  the full history before the window (warm-up), so the first window day can already be invested.
- A switch at close t-1 is charged 0.30% (2x: 0.60%) in day t's return. Cash earns 0.
- Random timing: the window's in-runs and out-runs, each shuffled, interleaved from the same starting state (same
  number of switches and days invested), 200 sets, seed 31.
- CI: 2,000 bootstraps of ISO weeks, seed 310. CAGR on 365 days a year (crypto trades every day).
- Sleeve (information): at each entry, weight = min(1, 0.015 / (3 x sigma20)) of the account (sigma20 = std of the last
  20 daily returns up to the entry close), held for the run; costs on the weight; the rest in cash at 0.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

MODE = sys.argv[1] if len(sys.argv) > 1 else ""
D = next((os.path.expanduser(c) for c in ("~/mnt/trading/data/t31", "~/trading/data/t31")
          if os.path.isdir(os.path.expanduser(c))), os.path.expanduser("~/trading/data/t31"))
R = os.path.join(D, "results")
COST, SMA, NRAND = 0.003, 20, 200
COINS = ("BTC-USD", "ETH-USD")
WINS = {"research": {"BTC-USD": ("2016-01-01", "2021-12-31"), "ETH-USD": ("2016-07-01", "2021-12-31")},
        "sealed": {"BTC-USD": ("2022-01-01", "2025-12-31"), "ETH-USD": ("2022-01-01", "2025-12-31")},
        "info2026": {"BTC-USD": ("2026-01-01", "2099-12-31"), "ETH-USD": ("2026-01-01", "2099-12-31")}}
SUBS = [(2016, 2017), (2018, 2019), (2020, 2021)]


def load(prod):
    df = pd.read_csv(os.path.join(D, f"{prod}.csv"), parse_dates=["date"]).drop_duplicates("date").set_index("date").sort_index()
    return df["close"].astype(float)


def series(c, cost):
    sma = c.rolling(SMA, min_periods=SMA).mean()
    sig = (c > sma).astype(float).where(sma.notna(), 0.0)
    pos = sig.shift(1).fillna(0.0)
    r = c.pct_change().fillna(0.0)
    sw = pos.diff().abs().fillna(pos)
    return pos, r, sw, pos * r - sw * cost


def runs(pos):
    v = pos.to_numpy()
    out, start = [], 0
    for i in range(1, len(v) + 1):
        if i == len(v) or v[i] != v[start]:
            out.append((int(v[start]), i - start))
            start = i
    return out


def random_means(pos, r, cost, rng, n=NRAND):
    rl = runs(pos)
    first = rl[0][0]
    ins = np.array([L for v, L in rl if v == 1])
    outs = np.array([L for v, L in rl if v == 0])
    rv = r.to_numpy()
    res = []
    for _ in range(n):
        a, b = rng.permutation(ins), rng.permutation(outs)
        seq, ia, ib, cur = [], 0, 0, first
        while ia < len(a) or ib < len(b):
            if cur == 1 and ia < len(a):
                seq += [1.0] * int(a[ia]); ia += 1
            elif cur == 0 and ib < len(b):
                seq += [0.0] * int(b[ib]); ib += 1
            cur = 1 - cur
        p = np.array(seq[:len(rv)])
        sw = np.abs(np.diff(np.r_[pos.iloc[0], p]))
        sw[0] = 0.0                                        # the window's first day keeps the strategy's own state
        res.append(float(np.mean(p * rv - sw * cost)))
    return np.array(res)


def ci90(x, idx, seed=310):
    wk = pd.DatetimeIndex(idx).strftime("%G-%V")
    g = pd.DataFrame({"x": np.asarray(x), "w": wk}).groupby("w")["x"].agg(["sum", "count"])
    k = np.random.default_rng(seed).integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[k].sum(1) / g["count"].to_numpy()[k].sum(1)
    return [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]


def perf(daily):
    eq = (1 + daily).cumprod()
    yrs = len(daily) / 365.0
    return {"cagr": float(eq.iloc[-1] ** (1 / yrs) - 1) if yrs > 0 else None, "total": float(eq.iloc[-1] - 1),
            "worst_drop": float((eq / eq.cummax() - 1).min())}


def sleeve(c, a, b):
    r = c.pct_change().fillna(0.0)
    sma = c.rolling(SMA, min_periods=SMA).mean()
    sig = (c > sma).astype(float).where(sma.notna(), 0.0).to_numpy()
    sd = r.rolling(20, min_periods=20).std().to_numpy()
    w = np.zeros(len(c))
    cur = 0.0
    for i in range(1, len(c)):
        if sig[i - 1] == 1 and cur == 0 and np.isfinite(sd[i - 1]) and sd[i - 1] > 0:
            cur = min(1.0, 0.015 / (3 * sd[i - 1]))
        elif sig[i - 1] == 0:
            cur = 0.0
        w[i] = cur
    w = pd.Series(w, index=c.index)
    sw = w.diff().abs().fillna(w)
    net = (w * r - sw * COST)[a:b]
    p = perf(net)
    p.update(avg_weight_when_in=float(w[a:b][w[a:b] > 0].mean()) if (w[a:b] > 0).any() else 0.0,
             dollars_year1_on_3k=round(p["cagr"] * 3000, 1) if p["cagr"] is not None else None)
    return p


def spy_daily():
    for sub in ("t56", "t6_sealed"):
        for base in ("~/mnt/trading/data", "~/trading/data"):
            f = os.path.expanduser(f"{base}/{sub}/dsf.parquet")
            if os.path.exists(f):
                d = pd.read_parquet(f, columns=["permno", "date", "ret"])
                yield d[d["permno"].astype(int) == 84398].set_index("date")["ret"].astype(float)
                break


def run_window(mode):
    os.makedirs(R, exist_ok=True)
    prev = json.load(open(os.path.join(R, "t31_research.json"))) if os.path.exists(os.path.join(R, "t31_research.json")) else {}
    try:
        spy = pd.concat(list(spy_daily())).sort_index()
        spy = spy[~spy.index.duplicated(keep="last")]
    except Exception:
        spy = None
    out = {}
    for prod in COINS:
        a, b = WINS[mode][prod]
        if mode == "sealed" and not prev.get(prod, {}).get("pass"):
            out[prod] = {"skipped": "did not pass research: no sealed run (prereg)"}
            continue
        c = load(prod)
        pos, r, sw, net = series(c, COST)
        _, _, _, net2 = series(c, 2 * COST)
        m = slice(a, b)
        x, x2, p, rr = net[m], net2[m], pos[m], r[m]
        if len(x) < 30:
            out[prod] = {"skipped": f"only {len(x)} days in {a}..{b}"}
            continue
        rnd = random_means(p, rr, COST, np.random.default_rng(31))
        yrs = len(x) / 365.0
        res = {"window": f"{x.index[0]:%Y-%m-%d}..{x.index[-1]:%Y-%m-%d}", "days": int(len(x)),
               "mean_daily_net_pct": float(x.mean() * 100), "ci90_pct": [v * 100 for v in ci90(x, x.index)],
               "mean_daily_net_2x_pct": float(x2.mean() * 100),
               "random_p90_pct": float(np.percentile(rnd, 90) * 100), "random_median_pct": float(np.median(rnd) * 100),
               "days_invested_share": float(p.mean()), "switches_per_year": float(sw[m].sum() / yrs),
               "strategy": perf(x), "buy_and_hold": perf(rr), "sleeve_1p5pct_rule": sleeve(c, a, b)}
        if spy is not None:
            j = x.index.intersection(spy.index)
            res["corr_with_spy_daily"] = float(np.corrcoef(x.loc[j], spy.loc[j])[0, 1]) if len(j) > 30 else None
        if mode == "research":
            yy = x.index.year
            subs = {f"{y0}-{y1}": float(x[(yy >= y0) & (yy <= y1)].mean() * 100) for y0, y1 in SUBS if ((yy >= y0) & (yy <= y1)).any()}
            pos_n = sum(v > 0 for v in subs.values())
            res["subperiods_pct"] = subs
            res["checks"] = {"1_mean_pos_ci_excl_0": bool(x.mean() > 0 and res["ci90_pct"][0] > 0),
                             "2_beats_random_p90": bool(x.mean() * 100 > res["random_p90_pct"]),
                             "3_pos_at_2x_cost": bool(x2.mean() > 0), "4_subperiods_2_of_3": bool(pos_n >= 2),
                             "subperiods_pos": f"{pos_n}/{len(subs)}"}
            res["pass"] = all(v for k, v in res["checks"].items() if k != "subperiods_pos")
        elif mode == "sealed":
            res["sealed_pass"] = bool(x.mean() > 0 and x.mean() * 100 > res["random_median_pct"])
        out[prod] = res
    json.dump(out, open(os.path.join(R, f"t31_{mode}.json"), "w"), indent=1, default=str)
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    if MODE not in WINS:
        raise SystemExit(__doc__)
    run_window(MODE)
