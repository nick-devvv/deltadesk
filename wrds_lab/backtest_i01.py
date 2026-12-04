"""I01 backtest: pre-earnings ATM straddle when event vol is cheap.

Pre-registration (approved 2026-11-09): TradingVault/Research/2026-11-09-i01-prereg.md
Research window only: announcements 1996-2021. Sealed 2022-2025 not touched.

Usage:
    python3 backtest_i01.py build 1996 2000     # build trades for entry years
    python3 backtest_i01.py report               # stats + vault write-up

Rules implemented (from the prereg; ambiguities resolved here BEFORE any result):
- Reaction session: announcement day if before 16:00 ET or time missing; next session if >= 16:00.
- Exit: close of the session before the reaction session (never hold the print).
- A: enter at the close of the last session on/before announcement date - 14 calendar days.
- B: enter at the close 5 sessions before the reaction session; first post-announcement expiry
  must have 4-10 calendar DTE at entry, else no trade.
- Straddle: first expiry on/after the reaction session; strike closest to the CRSP close
  (ties -> lower strike) where both call and put exist. Duplicate series at the same
  strike/expiry/type: keep the one with the most open interest, then volume.
- Cheap filter: straddle mid / close <= 0.90 x mean |reaction-day return| over the stock's
  last 4 announcements (>= 2 non-missing), using only earlier announcements.
- Liquidity: both bids > 0 and straddle spread <= 10% of straddle mid. Stock close >= $10.
- Primary fills: buy at ask, sell at bid, $0.65/contract/side. Also reported: alpha = 0.5
  (pay half the half-spread: 0.75*ask + 0.25*bid in, 0.75*bid + 0.25*ask out).
- Trades whose exit quote is missing are dropped and counted (reported).
"""
import glob
import json
import os
import sys

import numpy as np
import pandas as pd

for cand in ("~/mnt/trading/data/i01", "~/trading/data/i01"):
    D = os.path.expanduser(cand)
    if os.path.isdir(D):
        break
R = os.path.join(D, "results")
os.makedirs(R, exist_ok=True)
FEE = 0.65
SUBS = [(1996, 2000), (2001, 2005), (2006, 2010), (2011, 2015), (2016, 2021)]


def f64(df):
    for c in df.columns:
        if str(df[c].dtype) in ("Float64", "Int64"):
            df[c] = df[c].astype("float64")
    return df


def base_events():
    ev = f64(pd.read_parquet(os.path.join(D, "event_dates.parquet")))
    crsp = f64(pd.read_parquet(os.path.join(D, "crsp.parquet")))
    crsp["close"] = crsp["prc"].abs()
    crsp = crsp.drop_duplicates(["permno", "date"])
    ev = ev.merge(crsp[["permno", "date", "ret"]].rename(columns={"date": "react"}),
                  on=["permno", "react"], how="left")
    ev["absmove"] = ev["ret"].abs()
    ev = ev.sort_values(["permno", "anndats"])
    ev["past_avg"] = (ev.groupby("permno")["absmove"]
                      .transform(lambda s: s.shift(1).rolling(4, min_periods=2).mean()))
    ev = ev[(ev["anndats"] >= "1996-01-01") & (ev["anndats"] <= "2021-12-31")]
    ev = ev[ev["secid"].notna() & ev["past_avg"].notna()].copy()
    ev["eid"] = np.arange(len(ev))
    return ev, crsp[["permno", "date", "close"]]


def load_opts(year):
    p = os.path.join(D, f"options_{year}.parquet")
    if not os.path.exists(p):
        return pd.DataFrame()
    o = f64(pd.read_parquet(p))
    o["cp_flag"] = o["cp_flag"].astype(str)
    return o


def build(y0, y1):
    ev, px = base_events()
    for variant, col in (("A", "entry_a"), ("B", "entry_b")):
        t = ev[["eid", "permno", "secid", "anndats", "react", "exit", col, "past_avg"]].rename(columns={col: "entry"})
        t = t.merge(px.rename(columns={"date": "entry"}), on=["permno", "entry"], how="left")
        t = t[(t["close"] >= 10) & (t["entry"] < t["exit"])]
        for year in range(y0, y1 + 1):
            out = os.path.join(R, f"trades_{variant}_{year}.parquet")
            ty = t[t["entry"].dt.year == year]
            if ty.empty:
                continue
            oe = load_opts(year)
            if oe.empty:
                continue
            c = ty.merge(oe, left_on=["secid", "entry"], right_on=["secid", "date"], how="inner")
            c = c[c["exdate"] >= c["react"]]
            first = c.groupby("eid")["exdate"].transform("min")
            c = c[c["exdate"] == first].copy()
            c["dte"] = (c["exdate"] - c["entry"]).dt.days
            if variant == "B":
                c = c[(c["dte"] >= 4) & (c["dte"] <= 10)]
            c["oi"] = c["open_interest"].fillna(0)
            c["vol"] = c["volume"].fillna(0)
            c = (c.sort_values(["eid", "strike_price", "cp_flag", "oi", "vol"],
                               ascending=[True, True, True, False, False])
                  .drop_duplicates(["eid", "strike_price", "cp_flag"]))
            keep = ["eid", "strike_price", "best_bid", "best_offer", "optionid", "impl_volatility"]
            calls = c[c["cp_flag"] == "C"][keep + ["close", "exdate", "dte"]]
            puts = c[c["cp_flag"] == "P"][keep]
            s = calls.merge(puts, on=["eid", "strike_price"], suffixes=("_c", "_p"))
            s["dist"] = (s["strike_price"] / 1000 - s["close"]).abs()
            s = s.sort_values(["eid", "dist", "strike_price"]).drop_duplicates("eid")
            s = s.merge(ty[["eid", "permno", "secid", "anndats", "react", "exit", "entry", "past_avg"]], on="eid")
            bc, ac, bp, ap = s["best_bid_c"], s["best_offer_c"], s["best_bid_p"], s["best_offer_p"]
            s["mid"] = (bc + ac + bp + ap) / 2
            s["spread_pct"] = (ac + ap - bc - bp) / s["mid"]
            s["liquid"] = (bc > 0) & (bp > 0) & (ac >= bc) & (ap >= bp) & (s["spread_pct"] <= 0.10)
            s["implied"] = s["mid"] / s["close"]
            s["cheap"] = s["implied"] <= 0.90 * s["past_avg"]
            # exit quotes (same option ids on the exit date; exit may fall in next year)
            ox = pd.concat([load_opts(year), load_opts(year + 1)], ignore_index=True)
            ox = ox[["optionid", "date", "best_bid", "best_offer"]].drop_duplicates(["optionid", "date"])
            for leg in ("c", "p"):
                s = s.merge(ox.rename(columns={"optionid": f"optionid_{leg}", "date": "exit",
                                               "best_bid": f"xbid_{leg}", "best_offer": f"xask_{leg}"}),
                            on=[f"optionid_{leg}", "exit"], how="left")
            s["exit_missing"] = s["xbid_c"].isna() | s["xbid_p"].isna()
            s["cost_ask"] = (ac + ap) * 100 + 2 * FEE
            s["proc_bid"] = (s["xbid_c"] + s["xbid_p"]) * 100 - 2 * FEE
            s["cost_half"] = (0.75 * (ac + ap) + 0.25 * (bc + bp)) * 100 + 2 * FEE
            s["proc_half"] = (0.75 * (s["xbid_c"] + s["xbid_p"]) + 0.25 * (s["xask_c"] + s["xask_p"])) * 100 - 2 * FEE
            s["pnl"] = s["proc_bid"] - s["cost_ask"]
            s["ret"] = s["pnl"] / s["cost_ask"]
            s["pnl_half"] = s["proc_half"] - s["cost_half"]
            s["ret_half"] = s["pnl_half"] / s["cost_half"]
            s["variant"] = variant
            s.to_parquet(out, index=False)
            print(f"{variant} {year}: {len(s)} straddles, {int((s['liquid'] & s['cheap']).sum())} pass filters", flush=True)


def stats(df, retcol="ret", pnlcol="pnl", seed=7, boots=2000):
    df = df.dropna(subset=[retcol])
    n = len(df)
    if n == 0:
        return {"trades": 0}
    r = df[retcol].to_numpy()
    p = df[pnlcol].to_numpy()
    wk = df["entry"].dt.to_period("W")
    g = df.groupby(wk)[retcol].agg(["sum", "count"])
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(g), size=(boots, len(g)))
    sums, cnts = g["sum"].to_numpy(), g["count"].to_numpy()
    bm = sums[idx].sum(1) / cnts[idx].sum(1)
    daily = df.groupby("exit")[retcol].sum().sort_index()
    eq = daily.cumsum()
    dd = float((eq - eq.cummax()).min())
    top5 = daily.nlargest(5).index
    rest = df[~df["exit"].isin(top5)][retcol]
    gains, losses = p[p > 0].sum(), -p[p < 0].sum()
    return {
        "trades": int(n), "win_rate": float((r > 0).mean()),
        "avg_win_pct": float(r[r > 0].mean()) if (r > 0).any() else None,
        "avg_loss_pct": float(r[r <= 0].mean()) if (r <= 0).any() else None,
        "exp_pct": float(r.mean()), "median_pct": float(np.median(r)),
        "exp_usd": float(p.mean()), "median_debit_usd": float(df["cost_ask"].median()),
        "pf": float(gains / losses) if losses > 0 else None,
        "ci90_exp_pct": [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))],
        "max_dd_trade_units": dd,
        "exp_pct_without_top5_days": float(rest.mean()) if len(rest) else None,
    }


def report():
    files = sorted(glob.glob(os.path.join(R, "trades_*.parquet")))
    t = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    out = {}
    for v in ("A", "B"):
        tv = t[t["variant"] == v]
        elig = tv[tv["liquid"] & tv["cheap"]]
        miss = int(elig["exit_missing"].sum())
        tr = elig[~elig["exit_missing"]]
        res = {"exit_missing_dropped": miss,
               "primary_ask_bid": stats(tr),
               "alpha_0_5": stats(tr, "ret_half", "pnl_half"),
               "info_all_liquid_no_cheap_filter": stats(tv[tv["liquid"] & ~tv["exit_missing"]]),
               "by_subperiod": {}, "by_year": {}}
        for a, b in SUBS:
            sub = tr[(tr["anndats"].dt.year >= a) & (tr["anndats"].dt.year <= b)]
            res["by_subperiod"][f"{a}-{b}"] = {"trades": int(len(sub)),
                                              "exp_pct": float(sub["ret"].mean()) if len(sub) else None}
        for y, sub in tr.groupby(tr["anndats"].dt.year):
            res["by_year"][int(y)] = {"trades": int(len(sub)), "exp_pct": float(sub["ret"].mean())}
        p = res["primary_ask_bid"]
        pos_subs = sum(1 for s in res["by_subperiod"].values() if s["exp_pct"] is not None and s["exp_pct"] > 0)
        res["pass_checks"] = {
            "1_exp_pos_and_ci_excludes_0": bool(p.get("trades", 0) > 0 and p["exp_pct"] > 0 and p["ci90_exp_pct"][0] > 0),
            "2_pos_in_4_of_5_subperiods": bool(pos_subs >= 4), "positive_subperiods": pos_subs,
            "3_beats_random_date_baseline": "PENDING (needs baseline data pull)",
            "4_survives_top5_days_removed": bool(p.get("exp_pct_without_top5_days") is not None and p["exp_pct_without_top5_days"] > 0),
        }
        out[v] = res
    with open(os.path.join(R, "i01_summary.json"), "w") as fh:
        json.dump(out, fh, indent=1, default=str)
    print(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    if sys.argv[1] == "build":
        build(int(sys.argv[2]), int(sys.argv[3]))
    else:
        report()
