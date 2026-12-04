"""T17a: the T12a noise band (SPY shares, long/short) traded only on likely trend days.

Pre-registration: TradingVault/Research/2026-11-11-t17-prereg.md. Nothing here may be changed after the first run.
Score (all inputs known before the 10:00 check; the desk ledger `noise_trend` conditions, frozen 2026-10-31):
  (a) today's VIX open > median of the prior 20 VIX daily closes (Cboe, WRDS cboe.cboe; ledger uses VIX at the check)
  (b) SPY 09:30-10:00 volume (TAQ trades, v_0) >= 1.5 x its average over the prior 14 valid sessions
  (c) |mid before 10:00 / open mid - 1| > its average over the prior 14 valid sessions
  (d) FOMC decision day, CPI release day or jobs-report day
  Trade day = at least 2 of the KNOWN conditions true (a missing input never counts as true).
Trades = backtest_t12.simulate (T12a rules, fills and costs, unchanged), kept only on trade days.
Usage:
    python3 backtest_t17.py                  # research 2003-09-10 .. 2021-12-31
    T17_SEALED=1 python3 backtest_t17.py     # sealed 2022-2025, once, only after a research pass
    python3 backtest_t17.py selftest         # no-look-ahead check of the score on synthetic data (no real data read)
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SEALED = os.environ.get("T17_SEALED") == "1"
if SEALED:
    os.environ["T12_SEALED"] = "1"
LOOKBACK, VOL_MULT, VIX_DAYS, MIN_SCORE = 14, 1.5, 20, 2
NRAND = 200
COND = ["a_vix", "b_volume", "c_move", "d_macro"]


def day_score(q, vix, events):
    """One row per loaded day: each condition (True/False/NaN = unknown), the score and the trade flag.
    q: T12 day frame (sorted, early closes removed). Uses only today's pre-10:00 inputs and prior days."""
    need = ["open_bid", "open_ask", "pre_0_bid", "pre_0_ask"]
    opn = ((q["open_bid"] + q["open_ask"]) / 2).to_numpy()
    p10 = ((q["pre_0_bid"] + q["pre_0_ask"]) / 2).to_numpy()
    r0 = p10 / opn - 1
    v0 = q["v_0"].to_numpy(dtype=float) if "v_0" in q else np.full(len(q), np.nan)
    ok = q[need].notna().all(axis=1).to_numpy() & np.isfinite(r0) & np.isfinite(v0) & (v0 > 0)
    b = np.full(len(q), np.nan)
    c = np.full(len(q), np.nan)
    hist = []
    for i in range(len(q)):
        prior = hist[-LOOKBACK:]
        if ok[i] and len(prior) >= LOOKBACK:
            b[i] = float(v0[i] >= VOL_MULT * v0[prior].mean())
            c[i] = float(abs(r0[i]) > np.abs(r0[prior]).mean())
        if ok[i]:
            hist.append(i)
    vx = vix.dropna(subset=["vix_close"]).groupby("date").agg(                 # WRDS has a few duplicated dates:
        vix_open=("vix_open", lambda s: s.iloc[0] if s.nunique() <= 1 else np.nan),   # conflicting opens -> unknown
        vix_close=("vix_close", "first")).sort_index()
    med = vx["vix_close"].shift(1).rolling(VIX_DAYS, min_periods=VIX_DAYS).median()
    vo = vx["vix_open"].where(vx["vix_open"] > 0)
    d = pd.DatetimeIndex(q["date"])
    a_open, a_med = vo.reindex(d).to_numpy(), med.reindex(d).to_numpy()
    a = np.where(np.isfinite(a_open) & np.isfinite(a_med), (a_open > a_med).astype(float), np.nan)
    dd = np.array([float(x in events) for x in d.normalize()])
    out = pd.DataFrame({"a_vix": a, "b_volume": b, "c_move": c, "d_macro": dd}, index=d)
    out["known"] = out[COND].notna().sum(axis=1)
    out["score"] = out[COND].fillna(0).sum(axis=1)
    out["trade_day"] = out["score"] >= MIN_SCORE
    return out


def boot_ci(x, months, rng, n=2000):
    g = pd.DataFrame({"x": x, "m": months}).groupby("m")["x"].agg(["sum", "count"])
    idx = rng.integers(0, len(g), size=(n, len(g)))
    bm = g["sum"].to_numpy()[idx].sum(1) / g["count"].to_numpy()[idx].sum(1)
    return [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]


def rand_p90(d, n, rng):
    v = d.to_numpy()
    sims = [v[rng.choice(len(v), size=n, replace=False)].mean() for _ in range(NRAND)]
    return float(np.percentile(sims, 90)), float(np.median(sims))


def stats(d_keep, tr_keep, d2_keep, rng, subs):
    months = pd.DatetimeIndex(d_keep.index).to_period("M").astype(str).to_numpy()
    yrs = pd.DatetimeIndex(d_keep.index).year
    ci = boot_ci(d_keep.to_numpy(), months, rng)
    sp, pos = {}, 0
    for y0, y1 in subs:
        m = (yrs >= y0) & (yrs <= y1)
        v = float(d_keep[m].mean()) if m.any() else None
        sp[f"{y0}-{y1}"] = {"days": int(m.sum()), "mean_bp": None if v is None else v * 1e4}
        pos += int(v is not None and v > 0)
    r = tr_keep["r"].to_numpy() if len(tr_keep) else np.array([0.0])
    eq = (1 + d_keep).cumprod()
    best5 = d_keep.sort_values(ascending=False).index[:5]
    return {"days": int(len(d_keep)), "days_with_trade": int((d_keep != 0).sum()), "trades": int(len(tr_keep)),
            "days_per_year": float(len(d_keep) / max(1, len(set(yrs)))),
            "win_rate": float((r > 0).mean()), "avg_win_bp": float(r[r > 0].mean() * 1e4) if (r > 0).any() else None,
            "avg_loss_bp": float(r[r <= 0].mean() * 1e4) if (r <= 0).any() else None,
            "pf": float(r[r > 0].sum() / -r[r < 0].sum()) if (r < 0).any() else None,
            "mean_day_bp": float(d_keep.mean() * 1e4), "mean_day_bp_2x": float(d2_keep.mean() * 1e4),
            "ci90_bp": [v * 1e4 for v in ci], "subperiods": sp, "subperiods_pos": pos,
            "max_dd_compounded": float((eq / eq.cummax() - 1).min()),
            "usd_per_year_on_3k": float(d_keep.sum() * 3000 / max(1e-9, len(pd.DatetimeIndex(d_keep.index).year.unique()))),
            "mean_day_bp_without_best5": float(d_keep.drop(best5).mean() * 1e4),
            "best5_days": [str(x.date()) for x in best5],
            "by_year_bp_per_day": {int(y): float(v * 1e4) for y, v in d_keep.groupby(yrs).mean().items()}}


def main():
    import backtest_t12 as b12
    import backtest_t56 as b56
    root = os.path.dirname(b56.D)
    d17 = os.path.join(root, "t17_sealed" if SEALED else "t17")
    res_dir = os.path.join(d17, "results")
    os.makedirs(res_dir, exist_ok=True)
    vix = pd.read_parquet(os.path.join(d17, "vix.parquet"))
    vix["date"] = pd.to_datetime(vix["date"])
    mac = pd.read_csv(os.path.join(root, "t17", "macro_dates.csv"), parse_dates=["date"])
    fomc = pd.read_csv(os.path.join(root, "t78", "fomc_scheduled.csv"), parse_dates=["decision_date"])["decision_date"]
    events = set(pd.DatetimeIndex(mac["date"]).normalize()) | set(pd.DatetimeIndex(fomc).normalize())

    q = b12.load()
    sc = day_score(q, vix, events)
    tr, d, _ = b12.simulate(q, True, 1.0)
    tr2, d2, _ = b12.simulate(q, True, 2.0)
    d.index, d2.index = pd.DatetimeIndex(d.index), pd.DatetimeIndex(d2.index)
    sc = sc.reindex(d.index)                                    # pool = days with a defined band (as T12)
    keep = sc["trade_day"].fillna(False).to_numpy().astype(bool)
    kd = d.index[keep]
    tr["date"] = pd.to_datetime(tr["date"])
    rng = np.random.default_rng(17)
    res = {"test": "T17a", "window": "sealed 2022-2025" if SEALED else "research 2003-09-10..2021-12-31",
           "pool_days": int(len(d)), "trade_days": int(keep.sum()), "share_kept": float(keep.mean()),
           "score_known_counts": {int(k): int(v) for k, v in sc["known"].value_counts().sort_index().items()},
           "condition_true_share": {c: float(np.nanmean(sc[c])) for c in COND},
           "condition_unknown_days": {c: int(sc[c].isna().sum()) for c in COND}}
    res["T17a"] = stats(d[keep], tr[tr["date"].isin(kd)], d2[keep], rng, b12.SUBS)
    res["T12a_unfiltered_same_window"] = stats(d, tr, d2, rng, b12.SUBS)
    p90, pmed = rand_p90(d, int(keep.sum()), rng)
    res["T17a"]["random_days_p90_bp"], res["T17a"]["random_days_median_bp"] = p90 * 1e4, pmed * 1e4
    m = res["T17a"]
    if SEALED:
        res["sealed_check"] = {"mean_pos": bool(m["mean_day_bp"] > 0),
                               "beats_unfiltered": bool(m["mean_day_bp"] > res["T12a_unfiltered_same_window"]["mean_day_bp"]),
                               "PASS": bool(m["mean_day_bp"] > 0 and m["mean_day_bp"] > res["T12a_unfiltered_same_window"]["mean_day_bp"])}
    else:
        res["checks"] = {"1_mean_pos_ci_excl_0": bool(m["mean_day_bp"] > 0 and m["ci90_bp"][0] > 0),
                         "2_beats_random_days_p90": bool(m["mean_day_bp"] > m["random_days_p90_bp"]),
                         "3_pos_3_of_4_subperiods": bool(m["subperiods_pos"] >= 3), "subperiods_pos": f"{m['subperiods_pos']}/{len(b12.SUBS)}",
                         "4_pos_at_2x_cost": bool(m["mean_day_bp_2x"] > 0)}
        res["checks"]["PASS"] = all(v for k, v in res["checks"].items() if k[0].isdigit())
    info = {}                                                   # each condition alone (information only)
    for c in COND:
        k = (sc[c] == 1).to_numpy()
        if k.sum() >= 20:
            p, _ = rand_p90(d, int(k.sum()), rng)
            info[c] = {"days": int(k.sum()), "mean_day_bp": float(d[k].mean() * 1e4), "random_p90_bp": p * 1e4}
    res["info_conditions_alone"] = info
    # big-trend-day hit rate (information): |close/open - 1| in the top 10% of the prior 250 days (label uses the close)
    opn = ((q["open_bid"] + q["open_ask"]) / 2).to_numpy()
    cls = ((q["close_bid"] + q["close_ask"]) / 2).to_numpy()
    mv = pd.Series(np.abs(cls / opn - 1), index=pd.DatetimeIndex(q["date"]))
    thr = mv.shift(1).rolling(250, min_periods=100).quantile(0.9)
    big = (mv > thr).where(thr.notna()).reindex(d.index)
    okb = big.notna().to_numpy()
    bg = big.fillna(False).to_numpy().astype(bool)
    res["info_big_trend_days"] = {"base_rate": float(bg[okb].mean()), "big_days": int(bg[okb].sum()),
                                  "precision_share_of_filter_days_big": float(bg[okb & keep].mean()) if (okb & keep).any() else None,
                                  "recall_share_of_big_days_caught": float(keep[okb & bg].mean()) if (okb & bg).any() else None,
                                  "noise_band_bp_on_big_days_caught": float(d[okb & bg & keep].mean() * 1e4) if (okb & bg & keep).any() else None,
                                  "noise_band_bp_on_big_days_missed": float(d[okb & bg & ~keep].mean() * 1e4) if (okb & bg & ~keep).any() else None}
    try:                                                        # desk view (information): blend with T6 R2
        days, C, O, RET, dl, ff, RAWO = b56.panels()
        _, r6 = b56.t6_portfolio("R2", days, C, O, ff)
        ex6 = r6 - ff.reindex(r6.index).fillna(0)
        dk = pd.Series(np.where(keep, d.to_numpy(), 0.0), index=d.index)
        res["desk"] = {}
        for name, s in (("T17a", dk), ("T12a", d)):
            x = pd.DataFrame({"t6": ex6, "x": s}).dropna()
            w = 1 / x.std()
            bl = (x * w).sum(axis=1) / w.sum()
            res["desk"][name] = {"sharpe_all_days": float(s.mean() / s.std() * np.sqrt(252)), "corr_t6r2": float(x.corr().iloc[0, 1]),
                                 "blend_with_t6r2_sharpe": float(bl.mean() / bl.std() * np.sqrt(252))}
    except Exception as exc:  # noqa: BLE001
        res["desk"] = f"{type(exc).__name__}: {exc}"
    sc.assign(pnl=d, pnl_2x=d2, big=big).to_parquet(os.path.join(res_dir, "t17a_days.parquet"))
    with open(os.path.join(res_dir, "t17_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda o: o.item() if hasattr(o, "item") else str(o))
    print(json.dumps(res, indent=1, default=lambda o: o.item() if hasattr(o, "item") else str(o)))


def selftest():
    """Changing later days must not change earlier scores (no look-ahead). Synthetic data only."""
    rng = np.random.default_rng(0)
    n = 80
    dates = pd.bdate_range("2010-01-04", periods=n)
    o = 100 + rng.normal(0, 1, n).cumsum()
    q = pd.DataFrame({"date": dates, "open_bid": o - 0.01, "open_ask": o + 0.01,
                      "pre_0_bid": o * (1 + rng.normal(0, 0.003, n)) - 0.01, "pre_0_ask": o * (1 + rng.normal(0, 0.003, n)) + 0.01,
                      "v_0": rng.integers(1_000_000, 3_000_000, n).astype(float)})
    vix = pd.DataFrame({"date": dates, "vix_open": 15 + rng.normal(0, 2, n), "vix_close": 15 + rng.normal(0, 2, n)})
    vix = pd.concat([vix, vix.iloc[[40]].assign(vix_open=99.0)], ignore_index=True)     # a duplicated date, conflicting open
    ev = {dates[30], dates[50]}
    s1 = day_score(q, vix, ev)
    q2, vix2 = q.copy(), vix.copy()
    q2.loc[60:, ["pre_0_bid", "pre_0_ask", "v_0"]] *= 3
    vix2.loc[60:, ["vix_open", "vix_close"]] *= 3
    s2 = day_score(q2, vix2, ev)
    same = s1.iloc[:60].fillna(-1).equals(s2.iloc[:60].fillna(-1))
    assert same, "look-ahead: earlier scores changed"
    assert s1.iloc[:LOOKBACK][["b_volume", "c_move"]].isna().all().all(), "needs 14 prior sessions"
    assert s1.loc[dates[30], "d_macro"] == 1 and s1.loc[dates[31], "d_macro"] == 0
    assert np.isnan(s1.loc[dates[40], "a_vix"]), "conflicting duplicate VIX open must be unknown"
    assert (s1["trade_day"] == (s1[COND].fillna(0).sum(axis=1) >= 2)).all()
    print("selftest ok: no look-ahead, 14-session warm-up, event days, >= 2 of known")


if __name__ == "__main__":
    selftest() if (len(sys.argv) > 1 and sys.argv[1] == "selftest") else main()
