"""T11: SPY intraday momentum (Gao, Han, Li & Zhou 2018), TAQ NBBO, 2003-09-10 .. 2021-12-31.

Pre-registration (approved 2026-11-10): TradingVault/Research/2026-11-10-t9-t11-prereg.md
  Signal  sign of SPY's return from the prior close (CRSP close) to the 10:00:00 NBBO midpoint.
  Trade   long (positive) or short (negative) at the 15:30:00 midpoint, exit at the 15:59:59 midpoint.
          Long-only variant reported too (information).
  Costs   per side: 1 bp + half the quoted spread at that moment (2x costs = double both).
  Days    early-close days (13:00) skipped; days missing a snapshot skipped (counted).
  Checks  1. mean per day after costs > 0 and the 90% bootstrap CI (resampling months) excludes 0.
          2. positive in >= 3 of 4 sub-periods (2003-06, 2007-11, 2012-16, 2017-21).
          3. beats the 90th percentile of 1,000 random-sign versions (same days, same costs).
          4. still positive at 2x costs.
Data: ~/trading/data/t11/nbbo_YYYY.parquet + ~/trading/data/t56 (CRSP SPY daily, permno 84398).
Usage: python3 backtest_t11.py
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["T56_DATA"] = "t56"
import backtest_t56 as b56  # noqa: E402

D56 = b56.D
D11 = D56.replace("/t56", "/" + os.environ.get("T11_DIR", "t11"))   # t11_v2 = rebuilt from the corrected T12 snapshots
R11 = os.path.join(D11, "results")
os.makedirs(R11, exist_ok=True)
SPY = 84398
SUBS = [(2003, 2006), (2007, 2011), (2012, 2016), (2017, 2021)]
EARLY = {"2003-07-03", "2003-11-28", "2003-12-24", "2003-12-26", "2004-11-26", "2005-11-25", "2006-07-03", "2006-11-24",
         "2007-07-03", "2007-11-23", "2007-12-24", "2008-07-03", "2008-11-28", "2008-12-24", "2009-11-27", "2009-12-24",
         "2010-11-26", "2011-11-25", "2012-07-03", "2012-11-23", "2012-12-24", "2013-07-03", "2013-11-29", "2013-12-24",
         "2014-07-03", "2014-11-28", "2014-12-24", "2015-11-27", "2015-12-24", "2016-11-25", "2017-07-03", "2017-11-24",
         "2018-07-03", "2018-11-23", "2018-12-24", "2019-07-03", "2019-11-29", "2019-12-24", "2020-11-27", "2020-12-24",
         "2021-11-26"}


def load():
    parts = [pd.read_parquet(os.path.join(D11, f)) for f in sorted(os.listdir(D11)) if f.startswith("nbbo_") and f.endswith(".parquet")]
    q = pd.concat(parts, ignore_index=True)
    q["date"] = pd.to_datetime(q["date"])
    dsf = b56.f64(pd.read_parquet(os.path.join(D56, "dsf.parquet"), columns=["permno", "date", "prc"]))
    s = dsf[dsf["permno"].astype(int) == SPY].drop_duplicates("date").set_index("date")["prc"].abs().sort_index()
    prev = s.shift(1)
    q["prev_close"] = q["date"].map(prev)
    return q


def stats(x, months, rng, n=2000):
    g = pd.DataFrame({"x": x, "m": months}).groupby("m")["x"].agg(["sum", "count"])
    idx = rng.integers(0, len(g), size=(n, len(g)))
    bm = g["sum"].to_numpy()[idx].sum(1) / g["count"].to_numpy()[idx].sum(1)
    return [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]


def main():
    q = load()
    n0 = len(q)
    q = q[~q["date"].dt.strftime("%Y-%m-%d").isin(EARLY)]
    n_early = n0 - len(q)
    need = ["t1000_bid", "t1000_ask", "t1530_bid", "t1530_ask", "t1559_bid", "t1559_ask", "prev_close"]
    ok = q[need].notna().all(axis=1)
    n_missing = int((~ok).sum())
    q = q[ok].copy()
    mid = {k: (q[f"{k}_bid"] + q[f"{k}_ask"]) / 2 for k in ("t1000", "t1530", "t1559")}
    half = {k: (q[f"{k}_ask"] - q[f"{k}_bid"]) / 2 / mid[k] for k in ("t1530", "t1559")}
    sig = np.sign(mid["t1000"] / q["prev_close"] - 1).to_numpy()
    gross = (mid["t1559"] / mid["t1530"] - 1).to_numpy()
    cost1 = (0.0001 + half["t1530"] + 0.0001 + half["t1559"]).to_numpy()
    keep = sig != 0
    sig, gross, cost1 = sig[keep], gross[keep], cost1[keep]
    dates = q["date"][keep].reset_index(drop=True)
    months = dates.dt.to_period("M").astype(str).to_numpy()
    years = dates.dt.year.to_numpy()
    rng = np.random.default_rng(23)
    res = {"days": int(len(sig)), "skipped_early_close": int(n_early), "skipped_missing_snapshot": n_missing,
           "median_half_spread_bp": float(np.median(cost1 - 0.0002) / 2 * 1e4)}
    for name, mask in (("long_short", np.ones(len(sig), dtype=bool)), ("long_only", sig > 0)):
        r1 = (sig * gross - cost1)[mask]
        r2 = (sig * gross - 2 * cost1)[mask]
        ci = stats(r1, months[mask], rng)
        subs, pos = {}, 0
        for y0, y1 in SUBS:
            mk = (years[mask] >= y0) & (years[mask] <= y1)
            v = float(r1[mk].mean()) if mk.any() else None
            subs[f"{y0}-{y1}"] = {"days": int(mk.sum()), "mean": v}
            pos += int(v is not None and v > 0)
        rand = []
        g_m, c_m = gross[mask], cost1[mask]
        for _ in range(1000):
            s_ = rng.choice([-1.0, 1.0], size=len(g_m))
            rand.append(float((s_ * g_m - c_m).mean()))
        res[name] = {"days": int(mask.sum()), "win_rate": float((r1 > 0).mean()), "mean_1x": float(r1.mean()),
                     "mean_2x": float(r2.mean()), "avg_win": float(r1[r1 > 0].mean()), "avg_loss": float(r1[r1 <= 0].mean()),
                     "pf": float(r1[r1 > 0].sum() / -r1[r1 < 0].sum()), "ci90": ci, "subperiods": subs,
                     "random_p90": float(np.percentile(rand, 90)),
                     "gross_mean": float((sig * gross)[mask].mean()),
                     "sharpe_daily_ann": float(r1.mean() / r1.std() * np.sqrt(252)),
                     "checks": {"1_mean_pos_ci_excl_0": r1.mean() > 0 and ci[0] > 0, "2_pos_3_of_4": pos >= 3,
                                "subperiods_pos": f"{pos}/4", "3_beats_random_p90": r1.mean() > np.percentile(rand, 90),
                                "4_pos_at_2x_cost": r2.mean() > 0}}
    out = pd.DataFrame({"date": dates, "sig": sig, "gross": gross, "cost1": cost1})
    out.to_parquet(os.path.join(R11, "t11_days.parquet"), index=False)
    with open(os.path.join(R11, "t11_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda o: o.item() if hasattr(o, 'item') else str(o))
    print(json.dumps(res, indent=1, default=lambda o: o.item() if hasattr(o, 'item') else str(o)))


if __name__ == "__main__":
    main()
