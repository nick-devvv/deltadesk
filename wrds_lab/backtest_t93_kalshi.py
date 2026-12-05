"""T93: maker favorite on Kalshi weather brackets (KXHIGH*), evening-before and morning-of entries, trade-through fills.

Pre-registration: TradingVault/Research/2026-12-04-t93-prereg.md (fixed before any KXHIGH data was pulled).
Entry times: 20:00 New York the day before the event date in the ticker, and 08:00 New York on that date. y = last YES
trade at or before entry: bid YES at y if 0.50..0.95, else NO at 1-y if 0.50..0.95. Fill only on a later trade before
close that prints that side's price strictly below P. Hold to settlement. Events split 70/30 by their latest close.
Both entry times must pass. Usage: python3 wrds_lab/backtest_t93_kalshi.py   (T93_WINDOW=sealed once, after a pass)
"""
import json
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kalshi_data as kd  # noqa: E402

WIN = os.environ.get("T93_WINDOW", "research")
OUT = os.path.expanduser("~/trading/data/t93")
LO, HI, N_RAND, SEED, TRIALS = 0.50, 0.95, 1000, 93, 124   # trial 121; Bonferroni uses the running count at scoring (124)
NY = "America/New_York"


def event_date(event_ticker):
    try:
        return pd.to_datetime(event_ticker.split("-")[1], format="%y%b%d")
    except (IndexError, ValueError):
        return None


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(OUT, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    os.makedirs(OUT, exist_ok=True)
    fees = kd.fee_bearing()
    ms = kd.series_markets(lambda s: s.startswith("KXHIGH"))
    ms = ms[(ms["market_type"] == "binary") & ms["result"].isin(["yes", "no"])]
    ev_close = ms.groupby("event_ticker")["close_time"].max().sort_values()
    cut = int(np.floor(0.7 * len(ev_close)))
    keep = set(ev_close.index[:cut] if WIN == "research" else ev_close.index[cut:])
    ms = ms[ms["event_ticker"].isin(keep)]
    rng = np.random.default_rng(SEED)
    rows = {"evening": [], "morning": []}
    bids = {"evening": 0, "morning": 0}
    for m in ms.itertuples():
        d = event_date(m.event_ticker)
        if d is None:
            continue
        tp = kd.tape(m.src_series, m.ticker)
        if tp is None:
            continue
        ts, y, n = tp
        entries = {"evening": (d - pd.Timedelta(days=1) + pd.Timedelta(hours=20)).tz_localize(NY).tz_convert("UTC"),
                   "morning": (d + pd.Timedelta(hours=8)).tz_localize(NY).tz_convert("UTC")}
        fee_on = fees.get(m.src_series, False)
        for name, te in entries.items():
            before = np.flatnonzero(ts <= te)
            if not len(before):
                continue
            yy = float(y[before[-1]])
            if LO <= yy <= HI:
                side, P, px = "yes", yy, y
            elif LO <= 1 - yy <= HI:
                side, P, px = "no", round(1 - yy, 4), n
            else:
                continue
            bids[name] += 1
            later = np.flatnonzero((ts > te) & (ts < m.close_time))
            through = later[px[later] < P - 1e-9]
            touch = later[px[later] <= P + 1e-9]
            won = m.result == side
            k = rng.integers(0, len(px), size=N_RAND)
            rows[name].append({"ticker": m.ticker, "event_ticker": m.event_ticker, "series": m.src_series, "side": side,
                               "close_time": m.close_time, "price": P, "won": won, "filled": bool(len(through)),
                               "touch": bool(len(touch)), "r": kd.maker_ret(P, won, fee_on),
                               "r2": kd.maker_ret(P, won, fee_on, 2.0),
                               "rand": [kd.maker_ret(float(px[j]), won, fee_on) for j in k if 0 < px[j] < 1] or [np.nan]})
    res = {"window": WIN, "events": int(len(keep)), "settled_binary_markets": int(len(ms))}
    for name, rr in rows.items():
        allb = pd.DataFrame(rr)
        fb = allb[allb["filled"]].copy()
        rnd = np.array([np.nanmean([r[j % len(r)] for r in fb["rand"]]) for j in range(N_RAND)])
        s = {"bids": bids[name], "fill_rate": float(allb["filled"].mean()), **kd.summarize(fb, rnd, WIN, TRIALS, SEED)}
        s["info_yes_vs_no"] = {k: {"n": int(len(g)), "mean": float(g["r"].mean())} for k, g in fb.groupby("side")}
        s["info_by_city_top"] = {k: {"n": int(len(g)), "mean": float(g["r"].mean())}
                                 for k, g in sorted(fb.groupby("series"), key=lambda x: -len(x[1]))[:12]}
        fb["band"] = pd.cut(fb["price"], [0.499, 0.7, 0.85, 0.95], labels=["0.50-0.70", "0.70-0.85", "0.85-0.95"])
        s["info_by_price"] = {str(k): {"n": int(len(g)), "mean": float(g["r"].mean())} for k, g in fb.groupby("band", observed=True)}
        tb = allb[allb["touch"]]
        s["info_touch_fill"] = {"n": int(len(tb)), "mean": float(tb["r"].mean())}
        res[name] = s
        fb.drop(columns=["rand"]).to_parquet(os.path.join(OUT, f"t93_{WIN}_{name}_bets.parquet"), index=False)
    res["pass"] = bool(res["evening"]["pass"] and res["morning"]["pass"])
    json.dump(res, open(os.path.join(OUT, f"t93_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(OUT, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
