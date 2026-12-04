"""T19 pairs trading on S&P 500 stocks (Gatev, Goetzmann & Rouwenhorst 2006). Research: trading 1997-01..2021-12.

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t18-t19-prereg.md

Usage:
    python3 backtest_t19.py a              # T19a (all pairs)            -> ~/trading/data/t56/results/t19a_summary.json
    python3 backtest_t19.py b              # T19b (same FF12 industry; needs ~/trading/data/t19/sic.parquet)
    T19_SEALED=1 python3 backtest_t19.py a # ONLY after a research pass, once: trading 2022-01..2025-12

Details fixed BEFORE results (implementation of the prereg):
- Portfolios start on the first trading day of each month. Formation = the 12 calendar months before; trading = the
  next 6 calendar months, cut at the window end. Research: first formation 1996-01..12 (so early 1997 has fewer than
  6 live portfolios), last trading start 2021-12. The strategy's daily return = mean over live portfolios.
- Universe: S&P 500 member on the formation's first day (dsp500list) with ret and vol > 0 on every formation day.
- Index P = cumprod(1 + ret) over formation; SSD = sum (P_i - P_j)^2; 20 lowest; sigma = std(P_i - P_j) (ddof 0).
- Trading: Q reset to cumprod from the first trading day. Signal at close t; fill at close t+1 (one-day wait).
  Open if |Q_i - Q_j| > 2 sigma: $1 long the lower, $1 short the higher. Close when the sign of Q_i - Q_j differs
  from its sign at the open signal (or is 0). Reopen allowed. Everything closes at the last close of the period
  (pending orders dropped).
- A stock's first missing return while its pair is open = delisting: that day's leg return is CRSP dlret if a
  delisting is dated within 10 days (else 0), the pair closes that day and stays closed (dead) for the period.
- P/L per pair on $1 committed capital, marked daily: d(L - S), not compounded across the period. Costs: 10 bp x
  each leg's dollars at every open and close; borrow 0.5%/yr x short leg value per day while open. 2x doubles both
  (costs don't change the trades, so 2x is computed from the same run).
- Monthly return = sum of the strategy's daily returns in the month. CI: 2,000 bootstraps of months, 12-month
  circular blocks, 90%. Random: 200 sets of 20 random pairs per portfolio (T19b: random same-industry pairs), same
  rules and costs, seed 19; statistic = mean monthly return at 1x.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

SEALED = os.environ.get("T19_SEALED") == "1"
VAR = sys.argv[1] if len(sys.argv) > 1 else "a"
os.environ.setdefault("T56_DATA", "t56")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_t56 as b56  # noqa: E402

DATA = os.path.dirname(b56.D)
R_DIR = os.path.join(DATA, "t56", "results")
C1, BORROW = 0.0010, 0.005 / 252
NP, NRAND = 20, 200
if SEALED:
    T0, T1, F0 = pd.Timestamp("2022-01-01"), pd.Timestamp("2025-12-31"), pd.Timestamp("2021-01-01")
    SUBS = []
else:
    T0, T1, F0 = pd.Timestamp("1997-01-01"), pd.Timestamp("2021-12-31"), pd.Timestamp("1996-01-01")
    SUBS = [(1997, 2001), (2002, 2006), (2007, 2011), (2012, 2016), (2017, 2021)]

FF12 = [(1, [(100, 999), (2000, 2399), (2700, 2749), (2770, 2799), (3100, 3199), (3940, 3989)]),
        (2, [(2500, 2519), (2590, 2599), (3630, 3659), (3710, 3711), (3714, 3714), (3716, 3716), (3750, 3751),
             (3792, 3792), (3900, 3939), (3990, 3999)]),
        (3, [(2520, 2589), (2600, 2699), (2750, 2769), (3000, 3099), (3200, 3569), (3580, 3629), (3700, 3709),
             (3712, 3713), (3715, 3715), (3717, 3749), (3752, 3791), (3793, 3799), (3830, 3839), (3860, 3899)]),
        (4, [(1200, 1399), (2900, 2999)]), (5, [(2800, 2829), (2840, 2899)]),
        (6, [(3570, 3579), (3660, 3692), (3694, 3699), (3810, 3829), (7370, 7379)]),
        (7, [(4800, 4899)]), (8, [(4900, 4949)]), (9, [(5000, 5999), (7200, 7299), (7600, 7699)]),
        (10, [(2830, 2839), (3693, 3693), (3840, 3859), (8000, 8099)]), (11, [(6000, 6999)])]


def ff12(sic):
    if sic is None or sic != sic or sic <= 0:
        return 0  # unknown: no same-industry partner
    for k, rngs in FF12:
        if any(a <= sic <= b for a, b in rngs):
            return k
    return 12


def load():
    dirs = ["t56", "t6_sealed"] if SEALED else ["t56"]
    fr, sp, dl = [], [], []
    for d in dirs:
        p = os.path.join(DATA, d)
        x = b56.f64(pd.read_parquet(os.path.join(p, "dsf.parquet"), columns=["permno", "date", "ret", "vol"]))
        fr.append(x[x["date"] >= F0 - pd.Timedelta(days=5)])
        sp.append(pd.read_parquet(os.path.join(p, "sp500.parquet")))
        dl.append(b56.f64(pd.read_parquet(os.path.join(p, "delist.parquet"))))
    dsf = pd.concat(fr)
    dsf["permno"] = dsf["permno"].astype(int)
    dsf = dsf.drop_duplicates(["permno", "date"], keep="last")
    days = pd.DatetimeIndex(sorted(dsf.loc[dsf["permno"] == 84398, "date"].unique()))
    days = days[(days >= F0) & (days <= T1)]
    RET = dsf.pivot(index="date", columns="permno", values="ret").reindex(days)
    VOL = dsf.pivot(index="date", columns="permno", values="vol").reindex(days)
    spl = pd.concat(sp).drop_duplicates()
    spl["permno"] = spl["permno"].astype(int)
    dl = pd.concat(dl).dropna(subset=["dlret"]).drop_duplicates("permno", keep="last")
    dlm = {int(p): (pd.Timestamp(t), float(r)) for p, t, r in zip(dl["permno"], dl["dlstdt"], dl["dlret"])}
    return days, RET, VOL, spl, dlm


def industries():
    p = os.path.join(DATA, "t19", "sic.parquet")
    if not os.path.exists(p):
        raise SystemExit("T19b needs ~/trading/data/t19/sic.parquet: run pull_t19.py first.")
    s = pd.read_parquet(p)
    s["permno"] = s["permno"].astype(int)
    s["siccd"] = pd.to_numeric(s["siccd"], errors="coerce")
    return s


def run():
    days, RET, VOL, spl, dlm = load()
    sic = industries() if VAR == "b" else None
    cols = RET.columns.to_numpy()
    Rv, Vv = RET.to_numpy(), VOL.to_numpy()
    month_first = pd.Series(days, index=days).groupby(days.to_period("M")).min()
    starts = [d for d in month_first.values if pd.Timestamp(d) >= T0]
    ch = os.environ.get("T19_CHUNK")          # "i/n": run every n-th portfolio from i (the run is too long for one call)
    ci_, cn_ = (int(v) for v in ch.split("/")) if ch else (0, 1)
    starts = starts[ci_::cn_]
    rng = np.random.default_rng(19 + 1000 * ci_)
    nsets = 1 + NRAND
    daily_g = np.zeros((nsets, len(days)))   # summed over live portfolios
    daily_c = np.zeros((nsets, len(days)))
    live = np.zeros(len(days))
    trades, opened_any, n_pairs_total, port_info = [], 0, 0, []
    top5 = {"g": np.zeros(len(days)), "c": np.zeros(len(days)), "live": np.zeros(len(days))}
    for ts in starts:
        ts = pd.Timestamp(ts)
        fs = ts - pd.DateOffset(months=12)
        te_lim = min(ts + pd.DateOffset(months=6) - pd.Timedelta(days=1), T1)
        fi = np.where((days >= fs) & (days < ts))[0]
        ti = np.where((days >= ts) & (days <= te_lim))[0]
        if len(fi) < 200 or len(ti) == 0:
            continue
        mem = spl[(spl["start"] <= days[fi[0]]) & (spl["ending"] >= days[fi[0]])]["permno"].to_numpy()
        cmask = np.isin(cols, mem)
        cm = cmask & np.isfinite(Rv[fi]).all(0) & (np.nan_to_num(Vv[fi]) > 0).all(0)
        uc = np.where(cm)[0]
        P = np.cumprod(1 + Rv[np.ix_(fi, uc)], axis=0)
        n = len(uc)
        sq = (P ** 2).sum(0)
        ssd = sq[:, None] + sq[None, :] - 2 * P.T @ P
        iu, ju = np.triu_indices(n, 1)
        if VAR == "b":
            ss = sic[(sic["namedt"] <= days[fi[0]]) & (sic["nameenddt"] >= days[fi[0]])].drop_duplicates("permno", keep="last")
            ind = pd.Series(ss["siccd"].to_numpy(), index=ss["permno"].to_numpy()).reindex(cols[uc]).map(ff12).fillna(0).to_numpy()
            ok = (ind[iu] == ind[ju]) & (ind[iu] > 0)
            iu, ju = iu[ok], ju[ok]
        vals = ssd[iu, ju]
        best = np.argsort(vals, kind="stable")[:NP]
        sel = [best] + [rng.choice(len(iu), size=NP, replace=False) for _ in range(NRAND)]
        sel = np.concatenate(sel)
        A, B = iu[sel], ju[sel]
        sig = (P[:, A] - P[:, B]).std(0)
        ga, gb = uc[A], uc[B]
        T, K = len(ti), len(sel)
        ra, rb = Rv[np.ix_(ti, ga)], Rv[np.ix_(ti, gb)]
        Qa = np.cumprod(1 + np.nan_to_num(ra), 0)
        Qb = np.cumprod(1 + np.nan_to_num(rb), 0)
        isopen = np.zeros(K, bool); pend_o = np.zeros(K, bool); pend_c = np.zeros(K, bool); dead = np.zeros(K, bool)
        dirn = np.zeros(K); sg0 = np.zeros(K); L = np.zeros(K); S = np.zeros(K); t_open = np.zeros(K, int)
        ever = np.zeros(K, bool)
        g = np.zeros((T, K)); c = np.zeros((T, K))
        for k in range(T):
            day = days[ti[k]]
            # 1. mark open positions to today's close
            xa, xb = ra[k].copy(), rb[k].copy()
            miss = np.isnan(xa) | np.isnan(xb)
            for arr, gcol in ((xa, ga), (xb, gb)):
                for q in np.where(np.isnan(arr) & isopen)[0]:
                    d = dlm.get(int(cols[gcol[q]]))
                    arr[q] = d[1] if d and abs((d[0] - day).days) <= 10 else 0.0
            xa, xb = np.nan_to_num(xa), np.nan_to_num(xb)
            rl = np.where(dirn > 0, xa, xb)        # dirn>0: long A, short B
            rs = np.where(dirn > 0, xb, xa)
            Ln, Sn = L * (1 + rl), S * (1 + rs)
            g[k] = np.where(isopen, (Ln - L) - (Sn - S), 0.0)
            c[k] = np.where(isopen, BORROW * S, 0.0)
            L, S = np.where(isopen, Ln, L), np.where(isopen, Sn, S)
            # delisting closes the pair now
            kill = isopen & miss
            c[k] += np.where(kill, C1 * (L + S), 0.0)
            for q in np.where(kill[:NP])[0]:
                trades.append((True, k - t_open[q], L[q] - S[q] - 2 * C1 - C1 * (L[q] + S[q])))
            isopen &= ~kill
            dead |= miss   # a stock without a return can't be traded for the rest of the period
            # 2. fills at today's close
            last = k == T - 1
            cl = isopen & (pend_c | last)
            c[k] += np.where(cl, C1 * (L + S), 0.0)
            for q in np.where(cl[:NP])[0]:
                trades.append((True, k - t_open[q], L[q] - S[q] - 2 * C1 - C1 * (L[q] + S[q])))
            isopen &= ~cl
            op = pend_o & ~isopen & ~dead & (not last)
            isopen |= op; ever |= op
            L, S = np.where(op, 1.0, L), np.where(op, 1.0, S)
            c[k] += np.where(op, 2 * C1, 0.0)
            t_open = np.where(op, k, t_open)
            pend_o[:] = False; pend_c[:] = False
            # 3. signals at today's close (filled tomorrow)
            s = Qa[k] - Qb[k]
            sgn = np.sign(s)
            new = ~isopen & ~dead & (np.abs(s) > 2 * sig)
            pend_o |= new
            dirn = np.where(new, -sgn, dirn)       # A above B -> short A, long B (dirn=-1)
            sg0 = np.where(new, sgn, sg0)
            pend_c |= isopen & ((sgn != sg0) | (s == 0))
        opened_any += int(ever[:NP].sum()); n_pairs_total += NP
        gp = g.reshape(T, nsets, NP).mean(2).T     # per set, per pair-average
        cp = c.reshape(T, nsets, NP).mean(2).T
        daily_g[:, ti] += gp; daily_c[:, ti] += cp; live[ti] += 1
        if ts.month in (1, 7):                      # $3k view: top 5 pairs, one portfolio at a time
            top5["g"][ti] += g[:, :5].mean(1); top5["c"][ti] += c[:, :5].mean(1); top5["live"][ti] += 1
        port_info.append((str(ts.date()), n, int(len(iu))))
    return {"g": daily_g, "c": daily_c, "live": live, "trades": trades, "opened": opened_any, "npairs": n_pairs_total,
            "pinfo": port_info, "top5": top5, "days": days}


def combine(parts):
    x = parts[0]
    for y in parts[1:]:
        for k in ("g", "c", "live"):
            x[k] = x[k] + y[k]
        for k in ("g", "c", "live"):
            x["top5"][k] = x["top5"][k] + y["top5"][k]
        x["trades"] += y["trades"]; x["opened"] += y["opened"]; x["npairs"] += y["npairs"]; x["pinfo"] += y["pinfo"]
    days, live = x["days"], x["live"]
    ev = (days >= T0) & (days <= T1) & (live > 0)
    return (days[ev], x["g"][:, ev] / live[ev], x["c"][:, ev] / live[ev], x["trades"], x["opened"], x["npairs"],
            x["pinfo"], x["top5"], days)


def monthly(d, idx):
    return pd.Series(d, index=idx).groupby(idx.to_period("M")).sum()


def boot_ci(m, rng, n=2000, L=12):
    x = m.to_numpy(); N = len(x); out = []
    for _ in range(n):
        s0 = rng.integers(0, N, size=int(np.ceil(N / L)))
        ix = (s0[:, None] + np.arange(L)[None, :]).ravel()[:N] % N
        out.append(x[ix].mean())
    return [float(np.percentile(out, 5)), float(np.percentile(out, 95))]


def main():
    import pickle
    tag = f"t19{VAR}{'_sealed' if SEALED else ''}"
    if os.environ.get("T19_CHUNK"):
        i, nch = os.environ["T19_CHUNK"].split("/")
        with open(os.path.join(R_DIR, f"{tag}_chunk{i}of{nch}.pkl"), "wb") as fh:
            pickle.dump(run(), fh)
        print(f"chunk {i}/{nch} done"); return
    nch = int(os.environ.get("T19_NCHUNKS", "1"))
    if nch > 1:
        parts = []
        for i in range(nch):
            with open(os.path.join(R_DIR, f"{tag}_chunk{i}of{nch}.pkl"), "rb") as fh:
                parts.append(pickle.load(fh))
    else:
        parts = [run()]
    di, dg, dc, trades, opened, npairs, pinfo, top5, days = combine(parts)
    name = f"T19{VAR}"
    r1, r2 = dg[0] - dc[0], dg[0] - 2 * dc[0]
    m1, m2 = monthly(r1, di), monthly(r2, di)
    rand = [float(monthly(dg[s] - dc[s], di).mean()) for s in range(1, dg.shape[0])]
    rng = np.random.default_rng(190)
    ci = boot_ci(m1, rng)
    eq = m1.cumsum()
    tr = np.array([t[2] for t in trades]); hold = np.array([t[1] for t in trades])
    ff = b56.f64(pd.read_parquet(os.path.join(DATA, "t6_sealed" if SEALED else "t56", "ff.parquet"))).set_index("date")["rf"]
    rf_m = ff.reindex(di).fillna(0).groupby(di.to_period("M")).sum()
    res = {"test": name, "window": f"{'sealed' if SEALED else 'research'} {di[0]:%Y-%m-%d}..{di[-1]:%Y-%m-%d}",
           "months": len(m1), "portfolios": len(pinfo), "avg_universe": float(np.mean([p[1] for p in pinfo])),
           "avg_candidate_pairs": float(np.mean([p[2] for p in pinfo])),
           "mean_monthly_pct_1x": float(m1.mean() * 100), "mean_monthly_pct_2x": float(m2.mean() * 100),
           "mean_monthly_gross_pct": float(monthly(dg[0], di).mean() * 100), "ci90_pct": [v * 100 for v in ci],
           "annual_pct_1x": float(m1.mean() * 1200), "sharpe_monthly_1x": float(m1.mean() / m1.std() * np.sqrt(12)),
           "sharpe_with_tbills_info": float(((m1 + rf_m) - rf_m).mean() / m1.std() * np.sqrt(12)),
           "max_dd_pct_of_committed": float((eq - eq.cummax()).min() * 100),
           "by_year_pct": {int(y): round(float(v) * 100, 3) for y, v in m1.groupby(m1.index.year).sum().items()},
           "trades": int(len(tr)), "share_pairs_opened": opened / max(npairs, 1),
           "avg_days_held": float(hold.mean()) if len(hold) else None,
           "trade_win_rate": float((tr > 0).mean()) if len(tr) else None,
           "avg_win_pct": float(tr[tr > 0].mean() * 100) if (tr > 0).any() else None,
           "avg_loss_pct": float(tr[tr <= 0].mean() * 100) if (tr <= 0).any() else None,
           "trade_pf": float(tr[tr > 0].sum() / -tr[tr < 0].sum()) if (tr < 0).any() else None,
           "random_p90_pct": float(np.percentile(rand, 90) * 100), "random_median_pct": float(np.median(rand) * 100)}
    lv = top5["live"]; e5 = (days >= di[0]) & (days <= di[-1]) & (lv > 0)
    m5 = monthly((top5["g"][e5] - top5["c"][e5]) / lv[e5], days[e5])
    res["info_3k_top5"] = {"mean_monthly_pct": float(m5.mean() * 100), "dollars_per_year_on_1500_committed": float(m5.mean() * 12 * 1500),
                           "worst_month_pct": float(m5.min() * 100)}
    if SEALED:
        res["sealed_check_mean_pos"] = bool(m1.mean() > 0)
    else:
        subs, pos = {}, 0
        for y0, y1 in SUBS:
            v = float(m1[(m1.index.year >= y0) & (m1.index.year <= y1)].mean())
            subs[f"{y0}-{y1}"] = round(v * 100, 3); pos += int(v > 0)
        res["subperiods_pct"] = subs
        res["checks"] = {"1_mean_pos_ci_excl_0": bool(m1.mean() > 0 and ci[0] > 0), "2_pos_4_of_5": bool(pos >= 4),
                         "subperiods_pos": f"{pos}/5", "3_beats_random_p90": bool(m1.mean() > np.percentile(rand, 90)),
                         "4_pos_at_2x_cost": bool(m2.mean() > 0)}
        res["pass"] = all(v for k, v in res["checks"].items() if k != "subperiods_pos")
        try:   # desk view (information)
            import backtest_t12 as b12
            d6, C6, O6, R6, _, ff6, _ = b56.panels()
            _, r6 = b56.t6_portfolio("R2", d6, C6, O6, ff6)
            _, d12, _ = b12.simulate(b12.load(), True, 1.0)
            d12.index = pd.DatetimeIndex(d12.index)
            x = pd.DataFrame({"t6": r6 - ff6.reindex(r6.index).fillna(0), "t12a": d12, "t19": pd.Series(r1, index=di),
                              "spy": R6[84398] - ff6}).dropna()
            def bl(cs):
                w = 1 / x[cs].std(); b = (x[cs] * w).sum(axis=1) / w.sum()
                return float(b.mean() / b.std() * np.sqrt(252))
            res["desk_info"] = {"days": len(x), "corr": x.corr().round(3).to_dict(), "blend_t6_t12a": bl(["t6", "t12a"]),
                                "blend_t6_t12a_t19": bl(["t6", "t12a", "t19"])}
        except Exception as e:  # noqa: BLE001
            res["desk_info"] = f"{type(e).__name__}: {e}"
    fn = f"t19{VAR}{'_sealed' if SEALED else ''}"
    pd.DataFrame({"r1": r1, "r2": r2}, index=di).to_parquet(os.path.join(R_DIR, fn + "_daily.parquet"))
    with open(os.path.join(R_DIR, fn + "_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
