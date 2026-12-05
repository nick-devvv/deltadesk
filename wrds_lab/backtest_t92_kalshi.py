"""T92: maker NO on Kalshi mention markets, trade-through fills, hold to settlement.

Pre-registration: TradingVault/Research/2026-12-04-t92-prereg.md (fixed before any mention data was pulled).
Event clock: T_ev = the earliest close time among all of the event's markets. Entry: the first trade in
[T_ev - 30h, T_ev - 24h] sets a NO bid at its NO price P (0.20..0.85). Fill only on a later trade before T_ev - 2h that
prints the NO price strictly below P. Maker fee only on fee-bearing series. Split: filled bets by close time, 70/30.
Usage: python3 wrds_lab/backtest_t92_kalshi.py                    research
       T92_WINDOW=sealed python3 wrds_lab/backtest_t92_kalshi.py   ONCE, only after a research pass
"""
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kalshi_data as kd  # noqa: E402

WIN = os.environ.get("T92_WINDOW", "research")
OUT = os.path.expanduser("~/trading/data/t92")
LO, HI, N_RAND, SEED, TRIALS = 0.20, 0.85, 1000, 92, 120
H = pd.Timedelta(hours=1)


def family(series):
    s = series.upper()
    if "EARNINGS" in s:
        return "earnings calls"
    if "TRUMP" in s:
        return "trump"
    if any(k in s for k in ("NFL", "NBA", "MLB", "NHL", "NCAA", "SPORT", "GAME", "WNBA", "MLS", "UFC", "F1", "GOLF")):
        return "sports broadcasts"
    return "other"


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(OUT, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    os.makedirs(OUT, exist_ok=True)
    fees = kd.fee_bearing()
    ms = kd.series_markets(lambda s: "MENTION" in s)
    tev = ms.groupby("event_ticker")["close_time"].min()
    ms = ms[(ms["market_type"] == "binary") & ms["result"].isin(["yes", "no"])]
    rng = np.random.default_rng(SEED)
    bets, placed = [], 0
    for m in ms.itertuples():
        tp = kd.tape(m.src_series, m.ticker)
        if tp is None:
            continue
        ts, y, n = tp
        te = tev[m.event_ticker]
        inwin = np.flatnonzero((ts >= te - 30 * H) & (ts <= te - 24 * H))
        if not len(inwin):
            continue
        i = inwin[0]
        P = round(float(n[i]), 4)
        if not (LO <= P <= HI):
            continue
        placed += 1
        later = np.arange(i + 1, len(ts))
        later = later[ts[later] < te - 2 * H]
        through = later[n[later] < P - 1e-9]
        touch = later[n[later] <= P + 1e-9]
        fee_on = fees.get(m.src_series, False)
        won = m.result == "no"
        k = rng.integers(0, len(n), size=N_RAND)
        row = {"ticker": m.ticker, "event_ticker": m.event_ticker, "series": m.src_series, "family": family(m.src_series),
               "close_time": m.close_time, "price": P, "won": won, "filled": bool(len(through)), "touch": bool(len(touch)),
               "r": kd.maker_ret(P, won, fee_on), "r2": kd.maker_ret(P, won, fee_on, 2.0),
               "rand": [kd.maker_ret(float(n[j]), won, fee_on) for j in k if 0 < n[j] < 1] or [np.nan]}
        bets.append(row)
    allb = pd.DataFrame(bets)
    fb = allb[allb["filled"]].sort_values("close_time").reset_index(drop=True)
    cut = int(np.floor(0.7 * len(fb)))
    part = fb.iloc[:cut] if WIN == "research" else fb.iloc[cut:]
    rnd = np.array([np.nanmean([r[j % len(r)] for r in part["rand"]]) for j in range(N_RAND)])
    res = {"window": WIN, "settled_binary_markets": int(len(ms)), "bids_placed": placed, "filled_all_windows": int(len(fb)),
           "fill_rate": float(allb["filled"].mean()), **kd.summarize(part, rnd, WIN, TRIALS, SEED)}
    res["info_by_family"] = {k: {"n": int(len(g)), "mean": float(g["r"].mean()), "win": float(g["won"].mean())}
                             for k, g in part.groupby("family")}
    part = part.assign(band=pd.cut(part["price"], [0.199, 0.4, 0.6, 0.85], labels=["0.20-0.40", "0.40-0.60", "0.60-0.85"]))
    res["info_by_price"] = {str(k): {"n": int(len(g)), "mean": float(g["r"].mean())} for k, g in part.groupby("band", observed=True)}
    tb = allb[allb["touch"]].sort_values("close_time")
    tcut = int(np.floor(0.7 * len(tb)))
    tpart = tb.iloc[:tcut] if WIN == "research" else tb.iloc[tcut:]
    res["info_touch_fill"] = {"n": int(len(tpart)), "mean": float(tpart["r"].mean())}
    res["info_fee_bearing_bets"] = int(sum(kd.fee_bearing().get(s, False) for s in part["series"]))
    part.drop(columns=["rand"]).to_parquet(os.path.join(OUT, f"t92_{WIN}_bets.parquet"), index=False)
    json.dump(res, open(os.path.join(OUT, f"t92_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(OUT, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
