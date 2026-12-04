"""T42: T12a noise-band signals in real 0DTE SPY options (Alpaca option 1-min bars), 2024-02..data end.

Pre-registration: TradingVault/Research/2026-11-11-t42-t43-prereg.md
Usage: python3 backtest_t42.py run
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
DATA = next(os.path.expanduser(c) for c in ("~/mnt/trading/data", "~/trading/data") if os.path.isdir(os.path.expanduser(c)))
OPT, OUT = os.path.join(DATA, "t42"), os.path.join(DATA, "t42", "results")
HALF_PCT, TICK_HALF, FEE, LINE, NRAND = 0.02, 0.005, 0.65, 0.80, 200


def half(px, mult):
    return mult * max(TICK_HALF, HALF_PCT * px)


def occ(day, cp, strike):
    return f"SPY{pd.Timestamp(day):%y%m%d}{cp}{int(round(strike * 1000)):08d}"


def option_trade(bars, entry_min, exit_min, mult=1.0, line=True):
    """bars: one contract's 1-min bars that day (columns m, o, h, l, c). Returns (net return on premium, $ per contract,
    hit_line) or None when there's no usable entry."""
    b = bars[(bars["m"] >= entry_min) & (bars["m"] <= entry_min + 3)]
    if not len(b):
        return None
    raw = float(b["o"].iloc[0])
    if raw < 0.10:
        return None
    m0 = int(b["m"].iloc[0])
    fill = raw + half(raw, mult)
    path = bars[(bars["m"] >= m0) & (bars["m"] < exit_min)]
    hit = False
    out_raw = None
    if line:
        for r in path.itertuples():
            if r.l <= LINE * fill:
                out_raw, hit = min(LINE * fill, r.o if r.m > m0 else LINE * fill), True
                break
    if out_raw is None:
        at = bars[bars["m"] == exit_min]
        if len(at):
            out_raw = float(at["o"].iloc[0])
        else:
            before = bars[bars["m"] < exit_min]
            out_raw = float(before["c"].iloc[-1]) if len(before) else raw
    xfill = max(0.0, out_raw - half(out_raw, mult))
    usd = (xfill - fill) * 100 - 2 * FEE
    return usd / (fill * 100), usd, hit


def signals():
    tr = pd.read_parquet(os.path.join(DATA, "t12_sealed", "results", "T12a_long_short_trades.parquet"))
    tr["date"] = pd.to_datetime(tr["date"])
    old = tr[tr["date"] >= "2024-02-01"]
    import backtest_t27 as b27
    import backtest_t12 as b12
    t12s, t12f = os.path.join(DATA, "t12_sealed"), os.path.join(DATA, "t12_fresh")
    files = lambda d: sorted(os.path.join(d, f) for f in os.listdir(d) if f.startswith("day_") and f.endswith(".parquet"))  # noqa: E731
    q = b27.load(files(t12s)[-1:] + files(t12f), [os.path.join(DATA, "t6_sealed", "dsf.parquet"), os.path.join(t12f, "spy_daily.parquet")])
    new, _, _ = b12.simulate(q, long_short=True)
    new["date"] = pd.to_datetime(new["date"])
    chk25 = new[new["date"].dt.year == 2025]
    ref25 = tr[tr["date"].dt.year == 2025]
    same = len(chk25) == len(ref25[ref25["date"].isin(chk25["date"].unique())])
    new = new[new["date"] >= "2026-01-01"]
    return pd.concat([old, new], ignore_index=True)[["date", "dir", "k_in", "k_out", "r"]], same


def main():
    sig, same = signals()
    sig = sig[sig["k_in"] <= 10].copy()                     # desk: 0DTE entries no later than 15:15 (checks <= 15:00)
    sig["entry_min"] = 600 + 30 * sig["k_in"]
    sig["exit_min"] = np.where(sig["k_out"] >= 12, 925, 600 + 30 * sig["k_out"])
    spy = pd.concat([pd.read_parquet(os.path.join(DATA, "t40", f"spy_{y}.parquet")) for y in (2024, 2025, 2026)])
    spy["ts"] = pd.to_datetime(spy["ts"])
    spy_open = {(t.strftime("%Y-%m-%d"), t.hour * 60 + t.minute): o for t, o in zip(spy["ts"], spy["o"])}
    rows, months = [], sorted({(d.year, d.month) for d in sig["date"]})
    for y, mo in months:
        f = os.path.join(OPT, f"opt_{y}{mo:02d}.parquet")
        if not os.path.exists(f):
            continue
        ob = pd.read_parquet(f)
        ob["ts"] = pd.to_datetime(ob["ts"])
        ob["m"] = ob["ts"].dt.hour * 60 + ob["ts"].dt.minute
        byc = {k: g.sort_values("m") for k, g in ob.groupby("symbol")}
        for s in sig[(sig["date"].dt.year == y) & (sig["date"].dt.month == mo)].itertuples():
            day = s.date.strftime("%Y-%m-%d")
            px = spy_open.get((day, int(s.entry_min)))
            if px is None:
                continue
            k = round(px)
            own, other = ("C", "P") if s.dir > 0 else ("P", "C")
            res = {}
            for lab, cp in (("own", own), ("other", other)):
                bars = byc.get(occ(s.date, cp, k))
                if bars is None:
                    res = None
                    break
                res[lab] = (option_trade(bars, s.entry_min, s.exit_min), option_trade(bars, s.entry_min, s.exit_min, 2.0),
                            option_trade(bars, s.entry_min, s.exit_min, 1.0, line=False))
            if not res or res["own"][0] is None or res["other"][0] is None:
                continue
            rows.append({"day": day, "year": s.date.year, "dir": s.dir, "entry_min": s.entry_min, "exit_min": s.exit_min,
                         "net": res["own"][0][0], "usd": res["own"][0][1], "hit_line": res["own"][0][2],
                         "net2": res["own"][1][0] if res["own"][1] else np.nan,
                         "net_noline": res["own"][2][0] if res["own"][2] else np.nan,
                         "other": res["other"][0][0], "shares_r": s.r})
    t = pd.DataFrame(rows)
    os.makedirs(OUT, exist_ok=True)
    t.to_parquet(os.path.join(OUT, "t42_trades.parquet"), index=False)
    x = t["net"].to_numpy()
    g = t.groupby("day")["net"].agg(["sum", "count"])
    kk = np.random.default_rng(420).integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[kk].sum(1) / g["count"].to_numpy()[kk].sum(1)
    rng = np.random.default_rng(42)
    rnd = np.array([np.where(rng.random(len(t)) < 0.5, t["net"], t["other"]).mean() for _ in range(NRAND)])
    by_year = {int(k): float(v) for k, v in t.groupby("year")["net"].mean().items()}
    yrs = t["day"].nunique() / 252
    res = {"signals_used": int(len(t)), "signals_total": int(len(sig)), "t27_loader_matches_2025": bool(same),
           "win_rate": float((x > 0).mean()), "mean_net_pct": float(x.mean() * 100),
           "ci95_net_pct": [float(np.percentile(bm, 2.5) * 100), float(np.percentile(bm, 97.5) * 100)],
           "mean_net_2x_pct": float(t["net2"].mean() * 100), "random_type_p90_pct": float(np.percentile(rnd, 90) * 100),
           "random_type_median_pct": float(np.median(rnd) * 100), "line_hit_share": float(t["hit_line"].mean()),
           "no_line_info_pct": float(t["net_noline"].mean() * 100), "by_year_net_pct": {k: v * 100 for k, v in by_year.items()},
           "usd_per_year_1_contract_info": float(t["usd"].sum() / yrs),
           "shares_same_trades_info": {"mean_r_bp": float(t["shares_r"].mean() * 1e4), "usd_per_year_on_3k": float(t["shares_r"].sum() * 3000 / yrs)},
           "by_entry_time_info": {int(k): [int(len(v)), float(v.mean() * 100)] for k, v in t.groupby("entry_min")["net"]}}
    res["checks"] = {"1_mean_pos_ci_excl_0": bool(x.mean() > 0 and res["ci95_net_pct"][0] > 0),
                     "2_above_random_type_p90": bool(x.mean() * 100 > res["random_type_p90_pct"]),
                     "3_pos_at_2x_spread": bool(res["mean_net_2x_pct"] > 0),
                     "4_years_2_of_3": bool(sum(v > 0 for v in by_year.values()) >= 2)}
    res["pass"] = all(res["checks"].values())
    json.dump(res, open(os.path.join(OUT, "t42.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if (sys.argv[1] if len(sys.argv) > 1 else "") != "run":
        raise SystemExit(__doc__)
    main()
