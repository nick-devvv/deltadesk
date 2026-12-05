"""T87 (B2): Coinbase new listings. Buy X-USD 1 hour after the coin's first Coinbase trade, hold 24 hours, 0.25%/side.

Pre-registration: TradingVault/Research/2026-12-04-t87-prereg.md (rules fixed before any listing price was pulled).
Input: ~/trading/data/t87 from pull_t87_coinbase.py (public candles). Candle rows: [time, low, high, open, close, volume].
Data cleaning: the candles API pads a request that starts before a product's first trade with a stub candle and flat
zero-volume filler; hourly candles dated before the product's first daily candle are dropped (amendment B).
Usage: python3 wrds_lab/backtest_t87_coinbase.py                  research launches 2016-2021
       T87_WINDOW=sealed python3 wrds_lab/backtest_t87_coinbase.py   ONCE, only after a research pass (2022-2025)
"""
import json
import os
from math import erf, sqrt

import numpy as np
import pandas as pd

WIN = os.environ.get("T87_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t87")
Y0, Y1 = {"research": (2016, 2021), "sealed": (2022, 2025)}[WIN]
COST, H, D = 0.0025, 3600, 86400
N_RAND, N_BOOT, SEED, TRIALS = 1000, 10_000, 87, 115
EXCLUDE = {"BTC", "ETH", "LTC", "USDT", "USDC", "DAI", "BUSD", "PAX", "GUSD", "PYUSD", "EURC", "UST", "TUSD", "USDS",
           "FDUSD", "WBTC", "CBBTC", "CBETH", "WETH", "LSETH", "MSOL", "STETH"}


def load(name, kind):
    p = os.path.join(BASE, kind, f"{name}.json")
    return sorted(json.load(open(p))) if os.path.exists(p) else []


def open_at_or_after(rows, t, limit):
    for r in rows:
        if t <= r[0] <= limit:
            return r
    return None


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
    prods = json.load(open(os.path.join(BASE, "products.json")))
    first = json.load(open(os.path.join(BASE, "first.json")))
    btc = {r[0]: r for r in load("BTC-USD", "hourly")}
    bases = {p["base_currency"] for p in prods if p["quote_currency"] == "USD" and not p.get("fx_stablecoin")} - EXCLUDE
    ev, ctrl, skipped = [], [], {"no_usd": 0, "usd_late": 0, "no_entry": 0}
    for b in sorted(bases):
        own = [p["id"] for p in prods if p["base_currency"] == b and first.get(p["id"])]
        usd = f"{b}-USD"
        if usd not in own:
            skipped["no_usd"] += 1
            continue
        d0 = min(first[x] for x in own)
        same = [x for x in own if first[x] == d0]
        hrs = [r for x in same for r in load(x, "hourly") if r[5] > 0 and r[0] >= first[x]]
        if not hrs:
            continue
        t0 = min(r[0] for r in hrs)
        if not (Y0 <= pd.Timestamp(t0, unit="s").year <= Y1):
            continue
        uh = [r for r in load(usd, "hourly") if r[5] > 0 and r[0] >= first[usd]]
        if not uh or uh[0][0] > t0 + 24 * H:
            skipped["usd_late"] += 1
            continue
        en = open_at_or_after(uh, t0 + H, t0 + 25 * H)
        if en is None:
            skipped["no_entry"] += 1
            continue
        te, pe = en[0], en[3]
        ex = open_at_or_after(uh, te + 24 * H, te + 48 * H)
        px = ex[3] if ex else [r for r in uh if r[0] < te + 24 * H][-1][4]
        gross = px / pe - 1
        b0, b1 = btc.get(te), btc.get(te + 24 * H)
        dl = [r for r in load(usd, "daily") if r[5] > 0]
        dmap = {r[0]: r for r in dl}
        day0 = te - te % D
        h7 = dmap.get(day0 + 7 * D)
        h30 = dmap.get(day0 + 30 * D)
        ev.append({"coin": b, "t0": pd.Timestamp(t0, unit="s"), "entry": pd.Timestamp(te, unit="s"), "gross": gross,
                   "net": gross - 2 * COST, "net2": gross - 4 * COST,
                   "btc": (b1[3] / b0[3] - 1) if b0 and b1 else np.nan,
                   "h7": (h7[3] / pe - 1 - 2 * COST) if h7 else np.nan, "h30": (h30[3] / pe - 1 - 2 * COST) if h30 else np.nan})
        days = [r[0] for r in dl if 30 * D <= r[0] - d0 <= 365 * D and r[0] + D in dmap]
        ctrl.append([dmap[t + D][3] / dmap[t][3] - 1 - 2 * COST for t in days])
    e = pd.DataFrame(ev).sort_values("t0").reset_index(drop=True)
    e["month"] = e["t0"].dt.to_period("M").astype(str)
    v = e["net"].values
    mean = float(v.mean())
    lo, hi, sd = boot(v, e["month"], 0.95)
    lo90, hi90, _ = boot(v, e["month"], 0.90)
    tt = mean / sd
    p = 2 * (1 - 0.5 * (1 + erf(abs(tt) / sqrt(2))))
    rng = np.random.default_rng(SEED)
    pools = [np.array(c) for c in ctrl if len(c)]
    rnd = np.array([np.mean([c[rng.integers(0, len(c))] for c in pools]) for _ in range(N_RAND)])
    thirds = [float(x.mean()) for x in np.array_split(v, 3)]
    w, l = v[v > 0], v[v <= 0]
    res = {"window": WIN, "events": int(len(e)), "skipped": skipped, "first": str(e["t0"].min()), "last": str(e["t0"].max()),
           "mean_net": mean, "median_net": float(np.median(v)), "mean_2x": float(e["net2"].mean()), "mean_gross": float(e["gross"].mean()),
           "ci95": [lo, hi], "ci90": [lo90, hi90], "t": tt, "p": p, "bonferroni_p": min(1.0, p * TRIALS), "hlz_t3": bool(tt >= 3),
           "random_p50": float(np.quantile(rnd, 0.5)), "random_p90": float(np.quantile(rnd, 0.9)), "control_coins": len(pools),
           "thirds": thirds, "win_rate": float((v > 0).mean()), "avg_win": float(w.mean()), "avg_loss": float(l.mean()),
           "profit_factor": float(w.sum() / -l.sum()), "worst": float(v.min()), "best": float(v.max()),
           "info_minus_btc": float((e["gross"] - e["btc"]).mean()), "info_7d": float(e["h7"].mean()), "info_30d": float(e["h30"].mean()),
           "info_by_year": {str(k): {"n": int(len(g)), "mean": float(g["net"].mean())} for k, g in e.groupby(e["t0"].dt.year)}}
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_2x"] > 0, "4_two_of_three_thirds": sum(x > 0 for x in thirds) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    e.to_parquet(os.path.join(BASE, f"t87_{WIN}_events.parquet"), index=False)
    json.dump(res, open(os.path.join(BASE, f"t87_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(BASE, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
