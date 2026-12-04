"""T91: Kalshi favorites as a MAKER. Our resting bid fills on the first taker sell at 0.85-0.98; hold to settlement.

Pre-registration: TradingVault/Research/2026-12-04-t91-prereg.md. Reuses T86's cached sample and tapes (same 70/30 split).
Fills ignore queue position (optimistic). Maker fee 0.0175*C*P*(1-P), rounded up to the cent, only on series whose
current fee_type in Kalshi's public /series list includes maker fees (saved to ~/trading/data/t91/series_raw.json).
Usage: python3 wrds_lab/backtest_t91_kalshi.py                    research (first 70%)
       T91_WINDOW=sealed python3 wrds_lab/backtest_t91_kalshi.py   ONCE, only after a research pass
"""
import json
import math
import os
import sys
from math import erf, sqrt

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_t86_kalshi as t86  # noqa: E402  (same data loader, tape reader, split and cluster bootstrap)

WIN = os.environ.get("T91_WINDOW", "research")
OUT = os.path.expanduser("~/trading/data/t91")
LO, HI, STAKE, MAKER_RATE = 0.85, 0.98, 100.0, 0.0175
N_RAND, SEED, TRIALS = 1000, 91, 119
CATS = {"Sports": "sports", "Crypto": "crypto", "Economics": "economics", "Climate and Weather": "weather",
        "Financials": "financials"}


def series_info():
    rows = json.load(open(os.path.join(OUT, "series_raw.json")))["series"]
    return {s["ticker"]: ("maker" in (s.get("fee_type") or ""), CATS.get(s.get("category"), "other")) for s in rows}


def ret(p, won, fee_on, mult=1.0):
    n = max(1, math.floor(STAKE / p))
    f = mult * math.ceil(round(MAKER_RATE * n * p * (1 - p) * 100, 6)) / 100.0 / n if fee_on else 0.0
    return ((1.0 if won else 0.0) - p - f) / (p + f)


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(OUT, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    ser = series_info()
    ms, _ = t86.load()
    part = ms[ms["split"] == WIN]
    rng = np.random.default_rng(SEED)
    bets, pool = [], []
    for m in part.itertuples():
        tr = t86.tape(m.ticker)              # (time, taker side, taker-side price); maker holds the other side at 1 - price
        if not tr:
            continue
        mk = [(t[0], "no" if t[1] == "yes" else "yes", round(1 - t[2], 6)) for t in tr]
        hit = next((t for t in mk if LO <= t[2] <= HI), None)
        if hit is None:
            continue
        sr = m.event_ticker.split("-")[0]
        fee_on, cat = ser.get(sr, (False, "unknown"))
        won = m.result == hit[1]
        bets.append({"ticker": m.ticker, "event_ticker": m.event_ticker, "close_time": m.close_time, "series": sr,
                     "category": cat, "fee_on": fee_on, "price": hit[2], "won": won,
                     "r": ret(hit[2], won, fee_on), "r2": ret(hit[2], won, fee_on, 2.0)})
        ok = [t for t in mk if 0 < t[2] < 1]
        k = rng.integers(0, len(ok), size=N_RAND)
        pool.append([ret(ok[j][2], m.result == ok[j][1], fee_on) for j in k])
    b = pd.DataFrame(bets).sort_values("close_time").reset_index(drop=True)
    rnd = np.array(pool).mean(0)
    v = b["r"].values
    mean = float(v.mean())
    lo, hi, sd = t86.cluster_boot(b, "r", 0.95)
    lo90, hi90, _ = t86.cluster_boot(b, "r", 0.90)
    tt = mean / sd
    p = 2 * (1 - 0.5 * (1 + erf(abs(tt) / sqrt(2))))
    thirds = [float(x.mean()) for x in np.array_split(v, 3)]
    w, l = v[v > 0], v[v <= 0]
    res = {"window": WIN, "sampled_markets": int(len(part)), "bets": int(len(b)), "events": int(b["event_ticker"].nunique()),
           "fee_bearing_bets": int(b["fee_on"].sum()), "win_rate": float(b["won"].mean()), "avg_price": float(b["price"].mean()),
           "avg_win": float(w.mean()), "avg_loss": float(l.mean()), "profit_factor": float(w.sum() / -l.sum()),
           "mean_ret": mean, "mean_ret_2x": float(b["r2"].mean()), "ci95": [lo, hi], "ci90": [lo90, hi90], "t": tt, "p": p,
           "bonferroni_p": min(1.0, p * TRIALS), "hlz_t3": bool(tt >= 3), "random_p50": float(np.quantile(rnd, 0.5)),
           "random_p90": float(np.quantile(rnd, 0.9)), "thirds": thirds,
           "by_category": {k: {"n": int(len(g)), "mean": float(g["r"].mean()), "win": float(g["won"].mean()),
                               "avg_price": float(g["price"].mean()), "fee_bearing": int(g["fee_on"].sum())}
                           for k, g in b.groupby("category")},
           "by_year": {str(k): {"n": int(len(g)), "mean": float(g["r"].mean())} for k, g in b.groupby(b["close_time"].dt.year)},
           "dollars_per_100_bet": mean * 100}
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_ret_2x"] > 0, "4_two_of_three_thirds": sum(x > 0 for x in thirds) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_ret_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    b.to_parquet(os.path.join(OUT, f"t91_{WIN}_bets.parquet"), index=False)
    json.dump(res, open(os.path.join(OUT, f"t91_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(OUT, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
