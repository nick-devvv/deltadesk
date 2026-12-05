"""T28: stocks in play, 5-minute opening-range breakout, in shares (Zarattini, Barbon & Aziz 2024 published rules).

Pre-registration: TradingVault/Research/2026-11-11-t27-t29-prereg.md (T28 section). Research window 2016-2021.
Usage:
    python3 backtest_t28.py shortcut   # commission only (half-spread 0). If mean R <= 0, T28 fails here (prereg).
                                       # Also writes results/t28_fill_minutes.parquet (the TAQ quote requests).
    python3 backtest_t28.py full       # with TAQ half-spreads (needs pull_t28_taq.py) -> all research checks
Rules as implemented (fixed before results):
- Trades from selection.parquet (top 20 by RV >= 1 and 60 random eligible stocks a day) with a direction (doji: none).
- Entry: first 1-minute bar from 09:35 (m = 5) to 15:15 (m = 345; 12:30 on early-close days) whose high >= candle
  high (long) / low <= candle low (short). Fill = max(level, bar open) + half (long); min(level, bar open) - half.
- Stop = fill -/+ 0.1 x ATR14. Hit when a bar at or after the entry bar reaches it. In the entry bar itself the
  fill is the stop -/+ half (we can't see the order inside the bar: conservative); later bars: min(stop, open) - half
  (long), max(stop, open) + half (short).
- Otherwise exit at the open of the first bar at or after 15:55 (m = 385; 12:55 = m 205 on early-close days), or the
  last bar's close before it if there is none. Early-close day = no bar after m 300 for any stock that day.
- Costs: half-spread (0 in the shortcut; TAQ NBBO in full mode) + $0.0035/share/side. R = P&L per share / (0.1 ATR).
- Random baseline: 200 sets of 20 per day drawn from the 60 random stocks (seed 281); set mean = mean R of its trades.
- CI: 2,000 weekly-block bootstraps (seed 280), 90%. Sub-periods 2016-17, 2018-19, 2020-21.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

MODE = sys.argv[1] if len(sys.argv) > 1 else ""
D = next(os.path.expanduser(c) for c in ("~/mnt/trading/data/t28", "~/trading/data/t28") if os.path.isdir(os.path.expanduser(c)))
AD, R = os.path.join(D, "alpaca"), os.path.join(D, "results")
os.makedirs(R, exist_ok=True)
COMM, STOP_ATR = 0.0035, 0.10
SUBS = [(2016, 2017), (2018, 2019), (2020, 2021)]
# INFORMATION ONLY (not the pre-registered rule): how the entry minute is treated when 1-minute bars cannot show order.
#   conservative (prereg default): the entry bar can stop the trade if its low/high reaches the stop
#   close: the entry bar stops it only if the bar CLOSES beyond the stop;  ignore: stop checks start the next minute
ENTRY_BAR = os.environ.get("T28_ENTRY_BAR", "conservative")


def month_trades(bars, sel, half=None, cost_mult=1.0):
    """Trades for one month. half: function(df with symbol/date/m) -> half-spread array; None = 0."""
    k = ["date", "permno"]
    b = bars.merge(sel[k + ["dir", "lvl", "atr"]], on=k, how="inner").sort_values(k + ["m"]).reset_index(drop=True)
    if b.empty:
        return pd.DataFrame()
    mx = b.groupby("date")["m"].max()
    early = b["date"].map(mx < 300)
    b["last_in"] = np.where(early, 180, 345)
    b["m_exit"] = np.where(early, 205, 385)
    trig = (b["m"] >= 5) & (b["m"] <= b["last_in"]) & (((b["dir"] == 1) & (b["h"] >= b["lvl"])) |
                                                      ((b["dir"] == -1) & (b["l"] <= b["lvl"])))
    ent = b[trig].groupby(k, as_index=False).first()[k + ["m", "o", "lvl", "dir", "atr", "symbol", "m_exit", "l", "h"]]
    ent = ent.rename(columns={"m": "m_in", "o": "o_in", "l": "l_in", "h": "h_in"})
    hs_in = half(ent.assign(m=ent["m_in"])) * cost_mult if half else np.zeros(len(ent))
    ent["hs_in"] = hs_in
    ent["fill"] = np.where(ent["dir"] > 0, np.maximum(ent["lvl"], ent["o_in"]) + hs_in, np.minimum(ent["lvl"], ent["o_in"]) - hs_in)
    ent["sd"] = STOP_ATR * ent["atr"]
    ent["stop"] = ent["fill"] - ent["dir"] * ent["sd"]
    x = b.merge(ent[k + ["m_in", "stop"]], on=k)
    x = x[(x["m"] >= x["m_in"]) & (x["m"] < x["m_exit"])]
    if ENTRY_BAR == "ignore":
        x = x[x["m"] > x["m_in"]]
    lo = np.where((ENTRY_BAR == "close") & (x["m"] == x["m_in"]), x["c"], x["l"])
    hi = np.where((ENTRY_BAR == "close") & (x["m"] == x["m_in"]), x["c"], x["h"])
    hit = ((x["dir"] > 0) & (lo <= x["stop"])) | ((x["dir"] < 0) & (hi >= x["stop"]))
    st = x[hit].groupby(k, as_index=False).first()[k + ["m", "o"]].rename(columns={"m": "m_stop", "o": "o_stop"})
    ex = b[b["m"] >= b["m_exit"]].groupby(k, as_index=False).first()[k + ["m", "o"]].rename(columns={"m": "m_x", "o": "px_x"})
    lastb = b[b["m"] < b["m_exit"]].groupby(k, as_index=False).last()[k + ["m", "c"]].rename(columns={"m": "m_last", "c": "c_last"})
    t = ent.merge(st, on=k, how="left").merge(ex, on=k, how="left").merge(lastb, on=k, how="left")
    stopped = t["m_stop"].notna()
    # exit minute and raw price
    t["m_out"] = np.where(stopped, t["m_stop"], np.where(t["m_x"].notna(), t["m_x"], t["m_last"]))
    hs_out = half(t.assign(m=t["m_out"])) * cost_mult if half else np.zeros(len(t))
    same = stopped & (t["m_stop"] == t["m_in"])
    d = t["dir"].to_numpy()
    stop_px = np.where(same, t["stop"], np.where(d > 0, np.minimum(t["stop"], t["o_stop"]), np.maximum(t["stop"], t["o_stop"])))
    reg_px = np.where(t["m_x"].notna(), t["px_x"], t["c_last"])
    raw_out = np.where(stopped, stop_px, reg_px)
    t["exit"] = raw_out - d * hs_out
    t["stopped"] = stopped
    t["pnl_sh"] = d * (t["exit"] - t["fill"]) - 2 * COMM * cost_mult
    t["R"] = t["pnl_sh"] / t["sd"]
    t["ret"] = t["pnl_sh"] / t["fill"]
    t["hs_out"] = hs_out
    return t[k + ["symbol", "dir", "m_in", "m_out", "fill", "exit", "stop", "sd", "stopped", "pnl_sh", "R", "ret", "hs_in", "hs_out"]]


def all_trades(half=None, cost_mult=1.0):
    sel = pd.read_parquet(os.path.join(D, "selection.parquet"))
    sel = sel[sel["dir"] != 0].copy()
    sel["permno"] = sel["permno"].astype(int)
    sel["lvl"] = np.where(sel["dir"] > 0, sel["h"], sel["l"]).astype("float64")
    out = []
    for f in sorted(os.listdir(AD)):
        if not f.startswith("bars_"):
            continue
        bars = pd.read_parquet(os.path.join(AD, f))
        bars = bars.dropna(subset=["permno"])
        bars["permno"] = bars["permno"].astype(int)
        for c in ("o", "h", "l", "c"):
            bars[c] = bars[c].astype("float64")
        out.append(month_trades(bars, sel, half, cost_mult))
    t = pd.concat(out, ignore_index=True)
    return t.merge(sel[["date", "permno", "group", "rank", "rv", "atr", "c"]].rename(columns={"c": "c5"}), on=["date", "permno"])


def ci90(x, dates, seed=280):
    wk = pd.DatetimeIndex(dates).to_period("W").astype(str).to_numpy()
    g = pd.DataFrame({"x": x, "w": wk}).groupby("w")["x"].agg(["sum", "count"])
    idx = np.random.default_rng(seed).integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[idx].sum(1) / g["count"].to_numpy()[idx].sum(1)
    return [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]


def random_sets(t, n_sets=200, seed=281):
    """200 random sets of 20 a day from the 60 random stocks; set mean = mean R of the set's trades."""
    sel = pd.read_parquet(os.path.join(D, "selection.parquet"))
    rnd = sel[sel["group"] == "rand"][["date", "permno", "dir"]].copy()
    rnd["permno"] = rnd["permno"].astype(int)
    rr = t[t["group"] == "rand"].set_index(["date", "permno"])["R"]
    rnd["R"] = rr.reindex(pd.MultiIndex.from_frame(rnd[["date", "permno"]])).to_numpy()   # NaN = no trade (doji/no trigger)
    rng = np.random.default_rng(seed)
    sums, cnts = np.zeros(n_sets), np.zeros(n_sets)
    for _, g in rnd.groupby("date"):
        v = g["R"].to_numpy()
        n = len(v)
        pick = np.argsort(rng.random((n_sets, n)), axis=1)[:, :min(20, n)]
        w = v[pick]
        sums += np.nansum(w, axis=1)
        cnts += np.isfinite(w).sum(axis=1)
    return sums / cnts


def summarize(t):
    top = t[t["group"] == "top"]
    x = top["R"].to_numpy()
    yrs = top["date"].dt.year.to_numpy()
    subs, pos = {}, 0
    for y0, y1 in SUBS:
        v = float(x[(yrs >= y0) & (yrs <= y1)].mean())
        subs[f"{y0}-{y1}"] = round(v, 4)
        pos += int(v > 0)
    out = {"trades": int(len(top)), "days": int(top["date"].nunique()), "mean_R": float(x.mean()), "ci90_R": ci90(x, top["date"]),
           "mean_ret_pct": float(top["ret"].mean() * 100), "win_rate": float((x > 0).mean()), "avg_win_R": float(x[x > 0].mean()),
           "avg_loss_R": float(x[x <= 0].mean()), "pf": float(x[x > 0].sum() / -x[x < 0].sum()), "share_stopped": float(top["stopped"].mean()),
           "long_mean_R": float(top[top["dir"] > 0]["R"].mean()), "short_mean_R": float(top[top["dir"] < 0]["R"].mean()),
           "subperiods_R": subs, "subperiods_pos": f"{pos}/3", "by_year_R": {int(k): round(float(v), 4) for k, v in top.groupby(yrs)["R"].mean().items()},
           "by_rv_R": {str(k): round(float(v), 4) for k, v in top.groupby(pd.cut(top["rv"], [1, 2, 5, 10, 30, 1e9]), observed=True)["R"].mean().items()},
           "by_stop_cents_R": {str(k): round(float(v), 4) for k, v in top.groupby(pd.cut(top["sd"], [0, 0.05, 0.10, 0.20, 0.50, 1e9]), observed=True)["R"].mean().items()},
           "stop_cents_median": float(top["sd"].median()), "random_trades_mean_R": float(t[t["group"] == "rand"]["R"].mean())}
    return out, pos


def main():
    if MODE == "bounds":
        out = {}
        for rule in ("conservative", "close", "ignore"):
            global ENTRY_BAR
            ENTRY_BAR = rule
            o, _ = summarize(all_trades(None))
            out[rule] = {k: o[k] for k in ("trades", "mean_R", "ci90_R", "mean_ret_pct", "win_rate", "share_stopped", "subperiods_R", "random_trades_mean_R")}
        out["note"] = "INFORMATION: commission only; only the entry-minute stop rule differs; the prereg rule is conservative"
    elif MODE == "shortcut":
        t = all_trades(None)
        out, pos = summarize(t)
        out["test"] = "T28 shortcut (commission only, half-spread 0)"
        out["shortcut_pass_mean_R_gt_0"] = bool(out["mean_R"] > 0)
        t.to_parquet(os.path.join(R, "t28_trades_shortcut.parquet"), index=False)
        req = pd.concat([t[["date", "symbol", "m_in"]].rename(columns={"m_in": "m"}),
                         t[["date", "symbol", "m_out"]].rename(columns={"m_out": "m"})]).drop_duplicates()
        req.to_parquet(os.path.join(R, "t28_fill_minutes.parquet"), index=False)
        out["quote_requests"] = int(len(req))
    else:
        raise SystemExit(__doc__)
    print(json.dumps(out, indent=1, default=str))
    json.dump(out, open(os.path.join(R, f"t28_{MODE}.json"), "w"), indent=1, default=str)


if __name__ == "__main__":
    main()
