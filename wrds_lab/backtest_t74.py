"""T74-T76 (trials 102-104): the indicator combinations from sweep 12 (43 YouTube transcripts + 75 Reddit posts, Monid,
2026-11-13), SPY 5-minute candles. Pre-registered in claude/t74-t76-prereg.md BEFORE any result.

T74 "MACD + VWAP + higher timeframe" (Nick's description; Reddit "10 SMA + MACD" post, 4.4k votes): long when the 5-min
    MACD(12,26,9) line crosses above its signal line on a finished candle AND the candle closes above session VWAP AND the
    last finished 1-hour candle closed above its 20-period EMA. Short = mirror. Stop: the lowest low (highest high) of the
    last 5 five-minute candles -/+ $0.01. Target 2R. News: no entries on FOMC days from 13:30 to 14:30 ET.
T75 "MACD below/above the zero line + 200 EMA" (TradingLab, 4.6M views, "86% win rate"): long when the MACD line crosses
    above its signal line while both are below zero AND the close is above the 5-min EMA(200). Short = mirror (cross down
    above zero, close below the EMA200). Stop: the EMA200 -/+ $0.01. Target 1.5R.
T76 "15-min ORB + Fibonacci 50-61.8% pullback + MACD" (Reddit, 1.5k votes): the first 5-min close outside the 09:30-09:45
    range sets the direction. After it, X = the most extreme price since the break (through the previous candle) and
    L0 = the session's opposite extreme. Entry candle: touches the 50% retracement of L0..X, closes beyond the 61.8% level,
    closes in the trade's direction, and the MACD histogram agrees (> 0 long, < 0 short). A close beyond the 78.6% level
    first cancels the day. Stop: the 78.6% level -/+ $0.01. Target: X, or 1R if X is closer. One trade a day.
All three: indicators on continuous regular-session 5-min candles (prior days included, so no warm-up gap); 1-hour candles
aligned to 09:30. Entries from candles ending 09:45-15:30 ET (T76 from 09:50). Fills, costs, exits, one position at a time,
metrics, random-side control and the pass bar are T72's (backtest_t72.py, imported unchanged): next 1-min open + half
spread, stop slippage $0.01, flat 15:55, fee 0.3 bp, PASS research = n >= 150, mean bp > 0, CI low > 0, PF >= 1.10,
mean > random-side p90, t >= 3.0 (104 trials); sealed 2022-2025 only after a pass.
Usage: python3 backtest_t74.py research|sealed YEAR | report
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t72 as B  # noqa: E402

OUT = os.path.join(B.DATA, "t74")
os.makedirs(OUT, exist_ok=True)
TESTS = ("T74", "T75", "T76")
TRIALS = {"T74": 102, "T75": 103, "T76": 104}


def ema(x, n):
    return pd.Series(x, dtype=float).ewm(span=n, adjust=False).mean().to_numpy()


def frames(d):
    """Continuous regular-session 5-min candles with indicators, and 1-hour candles. d: B.load() output (1-min, all days)."""
    r = d.between_time("09:30", "15:59").copy()
    r["tpv"] = (r["h"] + r["l"] + r["c"]) / 3 * r["v"]
    r["cum_tpv"] = r.groupby("day")["tpv"].cumsum()
    r["cum_v"] = r.groupby("day")["v"].cumsum()
    t0 = r.index.normalize() + pd.Timedelta(hours=9, minutes=30)
    k5 = ((r.index - t0).total_seconds() // 300).astype(int)
    r["k5"] = k5
    g = r.groupby(["day", "k5"])
    b = g.agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"), v=("v", "sum"), n=("c", "size"),
              ctpv=("cum_tpv", "last"), cv=("cum_v", "last"))
    b = b[b["n"] == 5].reset_index()
    b["start"] = pd.to_datetime(b["day"]) + pd.Timedelta(hours=9, minutes=30) + pd.to_timedelta(b["k5"] * 5, unit="min")
    b["end"] = b["start"] + pd.Timedelta(minutes=5)
    b["vwap"] = b["ctpv"] / b["cv"]
    c = b["c"].to_numpy()
    m = ema(c, 12) - ema(c, 26)
    s = ema(m, 9)
    b["macd"], b["sig"], b["hist"] = m, s, m - s
    b["ema200"] = ema(c, 200)
    # 1-hour candles aligned to 09:30 (the last one 15:30-15:59), EMA20 of their closes
    r["k60"] = ((r.index - t0).total_seconds() // 3600).astype(int)
    hh = r.groupby(["day", "k60"]).agg(c=("c", "last")).reset_index()
    hh["end"] = (pd.to_datetime(hh["day"]) + pd.Timedelta(hours=9, minutes=30) + pd.to_timedelta((hh["k60"] + 1) * 60, unit="min")
                 ).clip(upper=pd.to_datetime(hh["day"]) + pd.Timedelta(hours=16))
    hh["ema20"] = ema(hh["c"].to_numpy(), 20)
    hh = hh.sort_values("end")
    j = np.searchsorted(hh["end"].to_numpy(), b["end"].to_numpy(), side="right") - 1          # last finished hour
    b["h1_up"] = np.where(j >= 0, hh["c"].to_numpy()[np.maximum(j, 0)] > hh["ema20"].to_numpy()[np.maximum(j, 0)], False)
    b["h1_ok"] = j >= 0
    return b


def trade(test, side, b, k, stop, tgt_fn, by, extra):
    """Enter at the next 1-min open after candle k; tgt_fn(entry, stop) -> target. Returns (row or None, exit minute)."""
    dy = b.at[k, "day"]
    end = b.at[k, "end"]
    g = by[dy]
    rr = g[(g.index >= end) & (g.index <= pd.Timestamp(f"{dy} 15:55"))]
    if len(rr) < 2:
        return None, None
    y = int(dy[:4])
    he, _ = B.HALF.get(y, B.HALF[2026])
    o = float(rr["o"].iloc[0])
    entry = o + he if side == "long" else o - he
    tgt = round(tgt_fn(entry, stop), 2)
    fut = (rr["h"].to_numpy(), rr["l"].to_numpy(), rr["c"].to_numpy())
    tr = B.trade_row(side, end, o, round(stop, 2), tgt, fut, y, dict(extra, day=dy, year=y, hm=end.strftime("%H:%M"),
                                                                       fomc=dy in B.FOMC, test=test))
    if tr is None:
        return None, None
    return tr, rr.index[tr["xi"]] + pd.Timedelta(minutes=1)


def run(mode, year):
    a, b_ = B.WINS[mode]
    a, b_ = max(a, f"{year}-01-01"), min(b_, f"{year}-12-31")
    d = B.load(a, b_)                                # includes the year before (indicator history)
    by = {k: g for k, g in d.groupby("day")}
    b = frames(d)
    out = {t: [] for t in TESTS}
    for dy, idx in b.groupby("day").groups.items():
        if not (a <= dy <= b_):
            continue
        idx = list(idx)
        free = {t: None for t in TESTS}
        fomc = dy in B.FOMC
        g1 = by[dy].between_time("09:30", "09:44")
        orh, orl = float(g1["h"].max()), float(g1["l"].min())
        brk = None                                   # T76 state: (side, break position)
        t76_done = False
        for pos, k in enumerate(idx):
            if k < 1:
                continue
            end = b.at[k, "end"]
            hm = end.strftime("%H:%M")
            o_, h_, l_, c_ = (b.at[k, x] for x in ("o", "h", "l", "c"))
            last5 = idx[max(0, pos - 4):pos + 1]                 # the last 5 candles of today, this one included
            lo5, hi5 = float(b.loc[last5, "l"].min()), float(b.loc[last5, "h"].max())
            cross_up = b.at[k - 1, "macd"] <= b.at[k - 1, "sig"] and b.at[k, "macd"] > b.at[k, "sig"]
            cross_dn = b.at[k - 1, "macd"] >= b.at[k - 1, "sig"] and b.at[k, "macd"] < b.at[k, "sig"]
            in_win = "09:45" <= hm <= "15:30"
            # ---- T74
            if in_win and not (fomc and "13:30" <= hm <= "14:30") and b.at[k, "h1_ok"] and (free["T74"] is None or end >= free["T74"]):
                side = None
                if cross_up and c_ > b.at[k, "vwap"] and b.at[k, "h1_up"]:
                    side, stop = "long", lo5 - 0.01
                elif cross_dn and c_ < b.at[k, "vwap"] and not b.at[k, "h1_up"]:
                    side, stop = "short", hi5 + 0.01
                if side:
                    tr, fx = trade("T74", side, b, k, stop, lambda e, s: e + 2 * (e - s), by, {})
                    if tr:
                        out["T74"].append(tr)
                        free["T74"] = fx
            # ---- T75
            if in_win and (free["T75"] is None or end >= free["T75"]):
                e200 = b.at[k, "ema200"]
                side = None
                if cross_up and b.at[k, "macd"] < 0 and b.at[k, "sig"] < 0 and c_ > e200:
                    side, stop = "long", e200 - 0.01
                elif cross_dn and b.at[k, "macd"] > 0 and b.at[k, "sig"] > 0 and c_ < e200:
                    side, stop = "short", e200 + 0.01
                if side:
                    tr, fx = trade("T75", side, b, k, stop, lambda e, s: e + 1.5 * (e - s), by, {})
                    if tr:
                        out["T75"].append(tr)
                        free["T75"] = fx
            # ---- T76
            if t76_done or hm < "09:50" or hm > "15:30":
                continue
            if brk is None:
                if c_ > orh:
                    brk = ("long", pos)
                elif c_ < orl:
                    brk = ("short", pos)
                continue
            side, bp = brk
            prev = idx[bp:pos]                      # break candle through the previous candle
            day_so_far = idx[:pos]
            if side == "long":
                X = float(b.loc[prev, "h"].max())
                L0 = float(b.loc[day_so_far, "l"].min())
                rngx = X - L0
                f50, f618, f786 = X - 0.5 * rngx, X - 0.618 * rngx, X - 0.786 * rngx
                if c_ < f786:
                    t76_done = True
                    continue
                if l_ <= f50 and c_ > f618 and c_ > o_ and b.at[k, "hist"] > 0:
                    tr, _ = trade("T76", "long", b, k, f786 - 0.01, lambda e, s: max(X, e + (e - s)), by, {"X": X, "L0": L0})
                    if tr:
                        out["T76"].append(tr)
                    t76_done = True
            else:
                X = float(b.loc[prev, "l"].min())
                H0 = float(b.loc[day_so_far, "h"].max())
                rngx = H0 - X
                f50, f618, f786 = X + 0.5 * rngx, X + 0.618 * rngx, X + 0.786 * rngx
                if c_ > f786:
                    t76_done = True
                    continue
                if h_ >= f50 and c_ < f618 and c_ < o_ and b.at[k, "hist"] < 0:
                    tr, _ = trade("T76", "short", b, k, f786 + 0.01, lambda e, s: min(X, e - (s - e)), by, {"X": X, "H0": H0})
                    if tr:
                        out["T76"].append(tr)
                    t76_done = True
    return {t: pd.DataFrame(v) for t, v in out.items()}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "research"
    arg = sys.argv[2] if len(sys.argv) > 2 else "report"
    a, b_ = B.WINS[mode]
    years = list(range(int(a[:4]), int(b_[:4]) + 1))
    if arg != "report":
        res = run(mode, int(arg))
        for t, df in res.items():
            df.to_parquet(os.path.join(OUT, f"{t.lower()}_{mode}_{arg}.parquet"))
            print(t, arg, len(df), "trades", f"mean {df.bp.mean():.2f} bp" if len(df) else "")
        return
    d = B.load(a, b_)
    by = {k: g for k, g in d.groupby("day")}
    rep = {"mode": mode, "trials": TRIALS}
    for t in TESTS:
        parts = [os.path.join(OUT, f"{t.lower()}_{mode}_{y}.parquet") for y in years]
        missing = [p for p in parts if not os.path.exists(p)]
        if missing:
            sys.exit(f"run these first: {missing}")
        df = pd.concat([pd.read_parquet(p) for p in parts], ignore_index=True)
        s = B.stats(df)
        if s["n"]:
            rnd = B.random_side(df, by)
            s["random_side"] = rnd
            ok = (s["n"] >= 150 and s["mean_bp"] > 0 and s["ci"][0] > 0 and s["pf"] >= 1.10 and s["mean_bp"] > rnd["p90"]
                  and s["t"] >= 3.0) if mode == "research" else (s["mean_bp"] > 0 and s["ci"][0] > 0 and s["pf"] >= 1.05)
            s["verdict"] = "PASS" if ok else "FAIL"
            s["info"] = {col: {str(k): {"n": int(len(g)), "mean_bp": round(g.bp.mean(), 2), "win": round(100 * (g.bp > 0).mean(), 1)}
                               for k, g in df.groupby(col)} for col in ("year", "side", "fomc")}
        else:
            s["verdict"] = "FAIL (no trades)"
        rep[t] = s
    txt = json.dumps(rep, indent=1, default=str)
    open(os.path.join(OUT, f"t74_t76_{mode}.json"), "w").write(txt)
    print(txt)


if __name__ == "__main__":
    main()
