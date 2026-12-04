"""T86 (B1): Kalshi favorite-longshot bias. Buy the favorite as a taker, hold to settlement, real taker fee.

Pre-registration: TradingVault/Research/2026-12-04-t86-prereg.md (+ Amendment A), fixed before any trade was pulled.
Input: ~/trading/data/t86 from pull_t86_kalshi.py (public API, no login). Paper research only: no account, no orders.
Usage: python3 wrds_lab/backtest_t86_kalshi.py                 research (first 70% of sampled markets by close time)
       T86_WINDOW=sealed python3 wrds_lab/backtest_t86_kalshi.py   ONCE, only after a research pass (last 30%)
Interpretations fixed before results: the side bought is taker_outcome_side at that side's price; block trades
(off-book, not hittable) are skipped; the 70/30 cut is over all kept sampled markets by close time.
"""
import json
import math
import os
from math import erf, sqrt

import numpy as np
import pandas as pd

WIN = os.environ.get("T86_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t86")
LO, HI, STAKE, FEE_RATE = 0.85, 0.98, 100.0, 0.07
M_LO, M_HI = 0.02, 0.15                     # info only: maker side of longshot taker buys
N_RAND, N_BOOT, SEED, TRIALS = 1000, 10_000, 86, 114


def fee_per_contract(p, n, mult=1.0):
    fee = math.ceil(round(FEE_RATE * n * p * (1 - p) * 100, 6)) / 100.0
    return mult * fee / n


def bet_return(p, won, mult=1.0, taker=True):
    n = max(1, math.floor(STAKE / p))
    f = fee_per_contract(p, n, mult) if taker else 0.0
    return ((1.0 if won else 0.0) - p - f) / (p + f)


def tape(ticker):
    tp = os.path.join(BASE, "trades", f"{ticker.replace('/', '_')}.json")
    if not os.path.exists(tp):
        return []
    out = []
    for t in json.load(open(tp)):
        if t.get("is_block_trade"):
            continue
        side = t.get("taker_outcome_side") or t.get("taker_side")
        if side not in ("yes", "no"):
            continue
        px = float(t["yes_price_dollars"] if side == "yes" else t["no_price_dollars"])
        out.append((t["created_time"], side, px))
    out.sort()
    return out


def load():
    rows = [json.loads(x) for x in open(os.path.join(BASE, "markets.jsonl"))]
    ms = pd.DataFrame([r for r in rows if not r.get("_empty")]).drop_duplicates("ticker")
    ms["close_time"] = pd.to_datetime(ms["close_time"], utc=True, format="ISO8601")
    ms = ms.sort_values(["close_time", "ticker"]).reset_index(drop=True)
    cut = int(math.floor(0.7 * len(ms)))
    ms["split"] = np.where(np.arange(len(ms)) < cut, "research", "sealed")
    return ms, rows


def cluster_boot(df, col, lv, seed=SEED):
    g = df.groupby("event_ticker")[col].agg(["sum", "count"])
    s, c = g["sum"].values, g["count"].values
    idx = np.random.default_rng(seed).integers(0, len(g), size=(N_BOOT, len(g)))
    m = s[idx].sum(1) / c[idx].sum(1)
    a = (1 - lv) / 2
    return float(np.quantile(m, a)), float(np.quantile(m, 1 - a)), float(m.std())


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    ms, raw = load()
    part = ms[ms["split"] == WIN]
    rng = np.random.default_rng(SEED)
    bets, maker, rand_pool = [], [], []
    for m in part.itertuples():
        tr = tape(m.ticker)
        if not tr:
            continue
        hit = next((t for t in tr if LO <= t[2] <= HI), None)
        mk = next((t for t in tr if M_LO <= t[2] <= M_HI), None)
        if mk is not None:
            side = "no" if mk[1] == "yes" else "yes"
            maker.append({"ticker": m.ticker, "event_ticker": m.event_ticker, "r": bet_return(1 - mk[2], m.result == side, taker=False)})
        if hit is None:
            continue
        won = m.result == hit[1]
        bets.append({"ticker": m.ticker, "event_ticker": m.event_ticker, "close_time": m.close_time, "entry_time": hit[0],
                     "side": hit[1], "price": hit[2], "won": won, "r": bet_return(hit[2], won), "r2": bet_return(hit[2], won, 2.0),
                     "series": m.event_ticker.split("-")[0]})
        pr = np.array([t[2] for t in tr if 0 < t[2] < 1])
        sd = np.array([t[1] for t in tr if 0 < t[2] < 1])
        k = rng.integers(0, len(pr), size=N_RAND)
        rand_pool.append([bet_return(pr[j], m.result == sd[j]) for j in k])
    b = pd.DataFrame(bets).sort_values("close_time").reset_index(drop=True)
    rnd = np.array(rand_pool).mean(0)
    v = b["r"].values
    mean = float(v.mean())
    lo, hi, sdv = cluster_boot(b, "r", 0.95)
    lo90, hi90, _ = cluster_boot(b, "r", 0.90)
    tt = mean / sdv
    p = 2 * (1 - 0.5 * (1 + erf(abs(tt) / sqrt(2))))
    thirds = [float(x.mean()) for x in np.array_split(v, 3)]
    w, l = v[v > 0], v[v <= 0]
    b["bucket"] = pd.cut(b["price"], [0.849, 0.90, 0.95, 0.98], labels=["0.85-0.90", "0.90-0.95", "0.95-0.98"])
    mk = pd.DataFrame(maker)
    res = {"window": WIN, "sampled_markets": int(len(part)), "bets": int(len(b)), "events": int(b["event_ticker"].nunique()),
           "first_close": str(b["close_time"].min()), "last_close": str(b["close_time"].max()),
           "win_rate": float(b["won"].mean()), "avg_price": float(b["price"].mean()),
           "avg_win": float(w.mean()), "avg_loss": float(l.mean()) if len(l) else None,
           "profit_factor": float(w.sum() / -l.sum()) if len(l) else None,
           "mean_ret": mean, "mean_ret_2x": float(b["r2"].mean()), "ci95": [lo, hi], "ci90": [lo90, hi90], "t": tt, "p": p,
           "bonferroni_p": min(1.0, p * TRIALS), "hlz_t3": bool(tt >= 3),
           "random_p50": float(np.quantile(rnd, 0.5)), "random_p90": float(np.quantile(rnd, 0.9)), "thirds": thirds,
           "info_by_bucket": {str(k): {"n": int(len(g)), "mean": float(g["r"].mean()), "win": float(g["won"].mean()),
                                       "avg_price": float(g["price"].mean())} for k, g in b.groupby("bucket", observed=True)},
           "info_top_series": {k: {"n": int(len(g)), "mean": float(g["r"].mean())}
                               for k, g in sorted(b.groupby("series"), key=lambda x: -len(x[1]))[:10]},
           "info_maker_longshot": {"n": int(len(mk)), "mean": float(mk["r"].mean()) if len(mk) else None},
           "info_by_year": {str(k): {"n": int(len(g)), "mean": float(g["r"].mean())} for k, g in b.groupby(b["close_time"].dt.year)},
           "info_dollars_per_100_bet": mean * 100,
           "tapes_missing_404": len(json.load(open(os.path.join(BASE, "missing.json")))) if os.path.exists(os.path.join(BASE, "missing.json")) else 0,
           "windows_drawn": len({r["_window"] for r in raw}), "markets_lost_not_settled_binary": int(sum(
               r.get("_lost", 0) for r in {r["_window"]: r for r in raw}.values()))}
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_ret_2x"] > 0, "4_two_of_three_thirds": sum(x > 0 for x in thirds) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_ret_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    b.to_parquet(os.path.join(BASE, f"t86_{WIN}_bets.parquet"), index=False)
    json.dump(res, open(os.path.join(BASE, f"t86_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(BASE, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
