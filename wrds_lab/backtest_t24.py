"""T24a / T24b / T25: T21, T23a and T6 R2 signals traded in long calls (OptionMetrics end-of-day bid/offer).

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t24-t26-prereg.md
Usage: python3 backtest_t24.py      (research 1997-2021) -> ~/trading/data/t24/results/t24_summary.json

Details fixed BEFORE results (implementation of the prereg):
- Contracts: pull_t24_t26.py's picks (nearest expiry >= min_dte calendar days, delta closest to the target, bid > 0).
- Liquidity filter at entry: (offer - bid) / mid <= 10% and open interest >= 100; else no trade (counted).
- Entry = offer + $0.0065/share; exit = the contract's bid on the exit day - $0.0065. No quote or bid <= 0 that day:
  intrinsic max(0, CRSP |prc| - strike) (counted), no commission saving. 2x costs: half the entry spread worse and
  half the exit spread worse (0 for an intrinsic exit), commissions doubled.
- Exit days: T24a and T25 = the request's exit_max (T21: entry + 20 sessions; T6: its exit day; random: entry + hold).
  T24b signal trades: T23a's exit day (backtest_t23a.tp_exit on CRSP, from T21's entry open). T24b random entries:
  the first close after the entry close with C/C_entry >= 1 + sigma20 x sqrt(20) (sigma20 through the entry day),
  else entry + 20 sessions.
- Return = (exit - entry) / entry. CI: 2,000 bootstraps of entry weeks, 90%. Random: 200 resamples, one qualifying
  random entry per signal trade (trades with none are left out of that resample), seed 240.
- Share version (information): the same trades' stock, close to close over the same days, minus 2 x 10 bp.
"""
import glob
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("T56_DATA", "t56")
import backtest_t56 as b56  # noqa: E402
from backtest_t23a import tp_exit  # noqa: E402

DATA = os.path.dirname(b56.D)
D24 = os.path.join(DATA, "t24")
R = os.path.join(D24, "results")
os.makedirs(R, exist_ok=True)
COMM, SPREAD_MAX, OI_MIN, HOLD = 0.0065, 0.10, 100, 20
K_TP = np.sqrt(20.0)
SUBS = b56.SUBS


def main():
    days, C, O, RET, dl, ff, RAWO = b56.panels()
    col = {p: i for i, p in enumerate(C.columns)}
    Cv, Ov = C.to_numpy(), O.to_numpy()
    Rv = np.nan_to_num(RET.to_numpy(), nan=0.0)
    CL = np.vstack([np.zeros((1, Rv.shape[1])), np.cumsum(np.log1p(Rv), axis=0)])
    RS = RET.rolling(20, min_periods=15).std().to_numpy()
    dsf = pd.read_parquet(os.path.join(b56.D, "dsf.parquet"), columns=["permno", "date", "prc"])
    dsf["permno"] = dsf["permno"].astype(int)
    RAW = (dsf.drop_duplicates(["permno", "date"]).pivot(index="date", columns="permno", values="prc")
           .reindex(index=days, columns=C.columns).astype("float64").abs())        # same column order as C
    req = pd.read_parquet(os.path.join(D24, "requests.parquet"))
    pk = pd.read_parquet(os.path.join(D24, "picks.parquet"))
    paths = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(os.path.join(D24, "paths_*.parquet")))], ignore_index=True)
    paths = paths.drop_duplicates(["optionid", "date"]).set_index(["optionid", "date"])
    pk = pk.set_index("req_id")
    req["ie"] = days.searchsorted(pd.to_datetime(req["entry"]).to_numpy())
    req["ix"] = days.searchsorted(pd.to_datetime(req["exit_max"]).to_numpy())
    # T24b exit index
    t21 = pd.read_parquet(os.path.join(DATA, "t21", "results", "t21_trades.parquet")).reset_index(drop=True)
    ix_b = {}
    for k, r in t21.iterrows():
        c, ie, ix = col[int(r.permno)], int(r.i_e), int(r.i_x)
        sg = RS[ie - 1, c]
        if np.isfinite(sg):
            j, _ = tp_exit(Cv, CL, c, ie, ix, Cv[ie, c] / Ov[ie, c], 1 + sg * K_TP)
        else:
            j = ix
        ix_b[k] = j

    def rand_tp_exit(c, i0, i_last):
        sg = RS[i0, c]
        if not np.isfinite(sg):
            return i_last
        base = CL[i0 + 1, c]
        for j in range(i0 + 1, i_last + 1):
            if np.isfinite(Cv[j, c]) and np.exp(CL[j + 1, c] - base) >= 1 + sg * K_TP:
                return j
        return i_last

    def trade(rid, ix):
        """(r1, r2, prem, dollars, fallback, share_r) or a skip reason."""
        if rid not in pk.index:
            return "no contract"
        p = pk.loc[rid]
        b, o, oi = float(p.best_bid), float(p.best_offer), float(p.open_interest or 0)
        mid = (b + o) / 2
        if not (o > 0 and mid > 0 and (o - b) / mid <= SPREAD_MAX and oi >= OI_MIN):
            return "liquidity filter"
        e1 = o + COMM
        e2 = o + (o - b) / 2 + 2 * COMM
        d = days[ix]
        q = paths.loc[(p.optionid, d)] if (p.optionid, d) in paths.index else None
        K = float(p.strike_price) / 1000.0
        c = col.get(int(p.permno))
        if q is not None and float(q.best_bid) > 0:
            bb, oo = float(q.best_bid), float(q.best_offer)
            x1, x2, fb = bb - COMM, bb - max(oo - bb, 0) / 2 - 2 * COMM, False
        else:
            s = RAW.iat[ix, c] if c is not None else np.nan
            iv = max(0.0, float(s) - K) if np.isfinite(s) else 0.0
            x1, x2, fb = iv, iv, True
        ie = days.searchsorted(pd.Timestamp(p.entry))
        sh = np.exp(CL[ix + 1, c] - CL[ie + 1, c]) - 1 - 0.002 if c is not None else np.nan
        return ((x1 - e1) / e1, (x2 - e2) / e2, e1 * 100, (x1 - e1) * 100, fb, sh)

    res = {"window": "research 1997-2021", "coverage": {}}
    for name, test, mode in (("T24a_calls_t21", "T24", "a"), ("T24b_calls_t23a", "T24", "b"), ("T25_calls_t6r2", "T25", None)):
        rq = req[req["test"] == test]
        sig = rq[rq["kind"] == "sig"]
        rnd = rq[rq["kind"] == "rand"]
        rows, skips = [], {}
        for r in sig.itertuples():
            ix = ix_b[r.trade] if mode == "b" else r.ix
            t = trade(r.req_id, ix)
            if isinstance(t, str):
                skips[t] = skips.get(t, 0) + 1
                continue
            rows.append((r.trade, pd.Timestamp(r.entry), *t))
        S = pd.DataFrame(rows, columns=["trade", "entry", "r1", "r2", "prem", "usd", "fallback", "share_r"])
        rrows = []
        for r in rnd.itertuples():
            ix = rand_tp_exit(col[int(r.permno)], r.ie, r.ix) if mode == "b" else r.ix
            t = trade(r.req_id, ix)
            if not isinstance(t, str):
                rrows.append((r.trade, t[0]))
        Rn = pd.DataFrame(rrows, columns=["trade", "r1"])
        x1, x2 = S["r1"].to_numpy(), S["r2"].to_numpy()
        wk = S["entry"].dt.to_period("W").astype(str).to_numpy()
        gg = pd.DataFrame({"x": x1, "w": wk}).groupby("w")["x"].agg(["sum", "count"])
        idx = np.random.default_rng(241).integers(0, len(gg), size=(2000, len(gg)))
        bm = gg["sum"].to_numpy()[idx].sum(1) / gg["count"].to_numpy()[idx].sum(1)
        ci = [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]
        yrs = S["entry"].dt.year.to_numpy()
        subs, pos = {}, 0
        for y0, y1 in SUBS:
            m = (yrs >= y0) & (yrs <= y1)
            v = float(x1[m].mean()) if m.any() else float("nan")
            subs[f"{y0}-{y1}"] = {"trades": int(m.sum()), "mean_pct": round(v * 100, 2)}
            pos += int(v > 0)
        groups = {t: g["r1"].to_numpy() for t, g in Rn.groupby("trade")}
        keys = [t for t in S["trade"] if t in groups]
        rng = np.random.default_rng(240)
        rand = [float(np.mean([groups[t][rng.integers(0, len(groups[t]))] for t in keys])) for _ in range(200)]
        p90, med = float(np.percentile(rand, 90)), float(np.median(rand))
        win = x1 > 0
        out = {"signal_requests": int(len(sig)), "trades": int(len(S)), "skipped": skips,
               "exit_by_intrinsic_fallback": int(S["fallback"].sum()),
               "mean_pct_1x": float(x1.mean() * 100), "mean_pct_2x": float(x2.mean() * 100), "median_pct": float(np.median(x1) * 100),
               "ci90_pct": [v * 100 for v in ci], "win_rate": float(win.mean()),
               "avg_win_pct": float(x1[win].mean() * 100), "avg_loss_pct": float(x1[~win].mean() * 100),
               "pf": float(x1[win].sum() / -x1[~win].sum()), "subperiods": subs,
               "random_entries_used": int(len(Rn)), "random_p90_pct": p90 * 100, "random_median_pct": med * 100,
               "by_year_pct": {int(y): round(float(v) * 100, 2) for y, v in pd.Series(x1).groupby(yrs).mean().items()},
               "info_share_version_same_trades_pct": float(np.nanmean(S["share_r"]) * 100),
               "info_avg_premium_per_contract_usd": float(S["prem"].mean()),
               "info_median_premium_per_contract_usd": float(S["prem"].median()),
               "info_share_of_trades_premium_le_45": float((S["prem"] <= 45).mean()),
               "info_avg_dollars_per_trade_per_contract": float(S["usd"].mean()),
               "info_worst_trade_pct": float(x1.min() * 100), "info_share_lost_over_50pct": float((x1 < -0.5).mean())}
        out["checks"] = {"1_mean_pos_ci_excl_0": bool(x1.mean() > 0 and ci[0] > 0), "2_pos_4_of_5": bool(pos >= 4),
                         "subperiods_pos": f"{pos}/5", "3_beats_random_p90": bool(x1.mean() > p90),
                         "4_pos_at_2x_cost": bool(x2.mean() > 0)}
        out["pass"] = all(v for k, v in out["checks"].items() if k != "subperiods_pos")
        res[name] = out
        S.to_parquet(os.path.join(R, f"{name}_trades.parquet"), index=False)
    with open(os.path.join(R, "t24_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
