"""T2 backtest: 5-factor large-cap book + 200-day cash switch (research window 1997-2021).

Pre-registration (approved 2026-11-09): TradingVault/Research/2026-11-09-t2-factor-prereg.md

Usage:
    python3 backtest_t2.py signals           # build month-end selections (cached)
    python3 backtest_t2.py run A 20          # variant A at 20 bp -> results/t2_A_20.json
    python3 backtest_t2.py run B 20
    python3 backtest_t2.py random A 200      # random-book baseline (200 sims)
    python3 backtest_t2.py report            # write vault result note inputs

Implementation details fixed BEFORE results (pre-registration gaps):
- Delisting: CRSP dlret compounded on the delisting date; missing dlret = 0. After a
  delisting (or missing return) the position becomes cash in its sleeve, earning T-bills.
- Fundamentals usable once rdq < signal date (else datadate + 90 days < signal date), and
  only if datadate is within 365 days of the signal date. Latest quarter per company.
- Quarterly cash flow = year-to-date figure minus the prior quarter's year-to-date figure.
- Altman Z uses TTM revenue and TTM operating income (oiadpq), market cap from CRSP; a
  missing Z does not exclude a name.
- Revenue growth needs the year-ago quarter 340-390 days earlier.
- Sector demeaning uses the universe on that date; rank-to-normal uses (rank - 0.5)/n.
- Overlay index = SPY (CRSP permno 84398) total return. Decision at close t, trade at close t+1.
- Rebalance: signal at the month-end close, trade at the next session's close.
"""
import json
import os
import re
import sys
from statistics import NormalDist

import numpy as np
import pandas as pd

for cand in ("~/mnt/trading/data/t2", "~/trading/data/t2"):
    D = os.path.expanduser(cand)
    if os.path.isdir(D):
        break
R_DIR = os.path.join(D, "results")
os.makedirs(R_DIR, exist_ok=True)
EVAL_START, EVAL_END = pd.Timestamp("1997-01-02"), pd.Timestamp("2021-12-31")
SPY = 84398
N_HOLD = 30
SUBS = [(1997, 2001), (2002, 2006), (2007, 2011), (2012, 2016), (2017, 2021)]
_inv = np.vectorize(NormalDist().inv_cdf)


def f64(df):
    for c in df.columns:
        if str(df[c].dtype) in ("Float64", "Int64"):
            df[c] = df[c].astype("float64")
    return df


# ------------------------------------------------------------------ market data
def market():
    dsf = f64(pd.read_parquet(os.path.join(D, "dsf.parquet")))
    dl = f64(pd.read_parquet(os.path.join(D, "delist.parquet"))).dropna(subset=["dlret"])
    dl = dl.rename(columns={"dlstdt": "date"})
    dsf = dsf.merge(dl, on=["permno", "date"], how="outer")
    r = dsf["ret"]
    both = r.notna() & dsf["dlret"].notna()
    dsf["ret"] = np.where(both, (1 + r) * (1 + dsf["dlret"]) - 1, np.where(r.isna(), dsf["dlret"], r))
    dsf["permno"] = dsf["permno"].astype(int)
    idx = pd.read_parquet(os.path.join(D, "index.parquet"))
    days = pd.DatetimeIndex(sorted(idx["date"].unique()))
    ret = dsf.pivot_table(index="date", columns="permno", values="ret", aggfunc="first").reindex(days)
    prc = dsf.pivot_table(index="date", columns="permno", values="prc", aggfunc="first").reindex(days).abs()
    vol = dsf.pivot_table(index="date", columns="permno", values="vol", aggfunc="first").reindex(days)
    shr = dsf.pivot_table(index="date", columns="permno", values="shrout", aggfunc="first").reindex(days)
    adv = (prc * vol).rolling(60, min_periods=40).mean()
    mcap = prc * shr * 1000.0
    ff = f64(pd.read_parquet(os.path.join(D, "ff.parquet"))).set_index("date")["rf"].reindex(days).fillna(0.0)
    return days, ret, prc, adv, mcap, ff


def overlay_state(days, ret):
    """1 = invested, 0 = cash, decided at each close (trade happens next session)."""
    spy = (1 + ret[SPY].fillna(0.0)).cumprod()
    ma = spy.rolling(200, min_periods=200).mean()
    state, inv, streak = [], True, 0
    for px, m in zip(spy.to_numpy(), ma.to_numpy()):
        if np.isnan(m):
            state.append(1)
            continue
        if inv and px < m:
            inv, streak = False, 0
        elif not inv:
            streak = streak + 1 if px > m else 0
            if streak >= 5:
                inv = True
        state.append(1 if inv else 0)
    return pd.Series(state, index=days)


# ---------------------------------------------------------------- fundamentals
def fundamentals():
    q = f64(pd.read_parquet(os.path.join(D, "fundq.parquet")))
    q = q.sort_values(["gvkey", "datadate", "rdq"]).drop_duplicates(["gvkey", "datadate"], keep="last")
    q = q.sort_values(["gvkey", "fyearq", "fqtr"])
    for c in ("oancfy", "capxy"):
        prev = q.groupby(["gvkey", "fyearq"])[c].shift(1)
        q[c[:-1] + "_q"] = np.where(q["fqtr"] == 1, q[c], q[c] - prev)
    q["fcf_q"] = q["oancf_q"] - q["capx_q"]
    q = q.sort_values(["gvkey", "datadate"])
    g = q.groupby("gvkey")
    lag4 = g["revtq"].shift(4)
    lagd = g["datadate"].shift(4)
    gap = (q["datadate"] - lagd).dt.days
    q["revg"] = np.where((gap >= 340) & (gap <= 390) & (lag4 > 0), q["revtq"] / lag4 - 1, np.nan)
    q["gpa"] = (q["revtq"] - q["cogsq"]) / q["atq"]
    q["itt"] = np.where(q["intanq"] > 0, q["revtq"] / q["intanq"], np.nan)
    q["rev_ttm"] = g["revtq"].transform(lambda s: s.rolling(4, min_periods=4).sum())
    q["ebit_ttm"] = g["oiadpq"].transform(lambda s: s.rolling(4, min_periods=4).sum())
    q["avail"] = q["rdq"].where(q["rdq"].notna(), q["datadate"] + pd.Timedelta(days=90))
    keep = ["gvkey", "datadate", "avail", "gpa", "itt", "revg", "fcf_q", "actq", "lctq", "req",
            "ltq", "atq", "rev_ttm", "ebit_ttm"]
    return q[keep]


def signals():
    out = os.path.join(R_DIR, "selections.parquet")
    if os.path.exists(out):
        return pd.read_parquet(out)
    days, ret, prc, adv, mcap, ff = market()
    sp = pd.read_parquet(os.path.join(D, "sp500.parquet"))
    link = pd.read_parquet(os.path.join(D, "ccmlink.parquet"))
    link["linkenddt"] = link["linkenddt"].fillna(pd.Timestamp("2099-12-31"))
    link["prim"] = (link["linkprim"] != "P").astype(int)
    comp = pd.read_parquet(os.path.join(D, "company.parquet"))
    ptp = comp["conm"].str.upper().str.contains(r"\bL\.?P\.?\b|PARTNERS", regex=True, na=False)
    comp = comp.assign(excl=comp["gsector"].astype(str).isin(["40", "60"])
                       | comp["loc"].astype(str).isin(["CHN", "HKG"]) | ptp)
    fq = fundamentals()
    month_ends = pd.Series(days, index=days).groupby([days.year, days.month]).max()
    month_ends = month_ends[(month_ends >= "1996-09-01") & (month_ends <= EVAL_END)]
    rows = []
    for d in month_ends:
        mem = sp[(sp["start"] <= d) & (sp["ending"] >= d)]["permno"].astype(int).unique()
        mem = [p for p in mem if p in prc.columns]
        px, ad, mc = prc.loc[d, mem], adv.loc[d, mem], mcap.loc[d, mem]
        ok = (px >= 5) & (ad >= 1e6) & mc.notna()
        mem = list(ok[ok].index)
        lk = link[(link["linkdt"] <= d) & (link["linkenddt"] >= d) & link["permno"].isin(mem)]
        lk = lk.sort_values(["permno", "prim"]).drop_duplicates("permno")
        f = fq[(fq["avail"] < d) & (fq["datadate"] >= d - pd.Timedelta(days=365))]
        f = f.sort_values(["gvkey", "datadate"]).drop_duplicates("gvkey", keep="last")
        u = lk[["gvkey", "permno"]].merge(f, on="gvkey", how="left").merge(
            comp[["gvkey", "gsector", "excl"]], on="gvkey", how="left")
        u = u[~u["excl"].fillna(False).astype(bool)].copy()
        u["mcap"] = u["permno"].map(mc)
        mve = u["mcap"] / 1e6
        z = (1.2 * (u["actq"] - u["lctq"]) / u["atq"] + 1.4 * u["req"] / u["atq"]
             + 3.3 * u["ebit_ttm"] / u["atq"] + 0.6 * mve / u["ltq"] + 1.0 * u["rev_ttm"] / u["atq"])
        u = u[~(z < 1.81)].copy()
        if len(u) < N_HOLD:
            continue
        u["fcfy"] = u["fcf_q"] * 1e6 / u["mcap"]
        u["size"] = -u["mcap"]
        for c in ("itt", "revg"):
            u[c] = u[c] - u.groupby("gsector")[c].transform("mean")
        zs = []
        for c in ("gpa", "itt", "revg", "fcfy", "size"):
            s = u[c].replace([np.inf, -np.inf], np.nan)
            n = s.notna().sum()
            pct = s.rank(pct=True)
            adj = (pct - 0.5 / n).clip(1e-6, 1 - 1e-6)
            zs.append(pd.Series(np.where(s.notna(), _inv(adj.fillna(0.5)), np.nan), index=u.index))
        zdf = pd.concat(zs, axis=1)
        u["score"] = zdf.mean(axis=1).where(zdf.notna().sum(axis=1) >= 3)
        u = u.dropna(subset=["score"]).sort_values("score", ascending=False)
        top = u.head(N_HOLD)["permno"].tolist()
        rows.append({"date": d, "top": top, "universe": u["permno"].tolist()})
        print(d.date(), len(u), "eligible", flush=True)
    sel = pd.DataFrame(rows)
    sel.to_parquet(out, index=False)
    return sel


# ------------------------------------------------------------------- simulator
def simulate(variant, cost_bps, picks, days, retm, rf, overlay=True):
    """picks: dict month_end_date -> array (n_sims, 30) of permnos. Returns daily values (n_sims, T)."""
    cols = {p: i for i, p in enumerate(retm.columns)}
    R = retm.to_numpy(dtype="float64")
    rfa = rf.to_numpy()
    T = len(days)
    pos_day = {d: i for i, d in enumerate(days)}
    ov = overlay_state(days, retm).to_numpy() if overlay else np.ones(T, dtype=int)
    n_sims = next(iter(picks.values())).shape[0]
    nsl = 1 if variant == "A" else 3
    month_list = sorted(picks)
    # sleeve schedule: A = quarter-end months; B = sleeve k trades months with month % 3 == k
    sched = {}
    for d in month_list:
        if variant == "A":
            if d.month in (3, 6, 9, 12):
                sched.setdefault(pos_day[d] + 1, []).append((0, d))
        else:
            sched.setdefault(pos_day[d] + 1, []).append((d.month % 3, d))
    c = cost_bps / 1e4
    ids = np.full((n_sims, nsl, N_HOLD), -1, dtype=int)
    target = np.full((n_sims, nsl, N_HOLD), -1, dtype=int)
    pos = np.zeros((n_sims, nsl, N_HOLD))
    cash = np.zeros((n_sims, nsl))
    cash[:] = 1.0 / nsl
    invested = True
    started = np.zeros(nsl, dtype=bool)
    vals = np.zeros((n_sims, T))
    for t in range(T):
        if t > 0:
            r = np.where(ids >= 0, R[t][np.clip(ids, 0, None)], 0.0)
            dead = (ids >= 0) & np.isnan(r)
            if dead.any():
                cash += np.where(dead, pos, 0.0).sum(axis=2)
                pos = np.where(dead, 0.0, pos)
                ids = np.where(dead, -1, ids)
                r = np.where(dead, 0.0, r)
            pos *= 1 + np.nan_to_num(r)
            cash *= 1 + rfa[t]
        # overlay trade decided at close t-1
        if t > 0 and ov[t - 1] != ov[max(t - 2, 0)] and overlay:
            if ov[t - 1] == 0 and invested:
                tot = pos.sum(axis=2)
                cash += tot * (1 - c)
                pos[:] = 0
                ids[:] = -1
                invested = False
            elif ov[t - 1] == 1 and not invested:
                invested = True
                for k in range(nsl):
                    if started[k]:
                        v = cash[:, k] * (1 - c)
                        ids[:, k] = target[:, k]
                        pos[:, k] = (v / N_HOLD)[:, None]
                        cash[:, k] = 0
        for k, d in sched.get(t, []):
            new = picks[d]
            target[:, k] = new
            started[k] = True
            if not invested:
                continue
            v = pos[:, k].sum(axis=1) + cash[:, k]
            neww = (v / N_HOLD)
            turn = np.zeros(n_sims)
            for s in range(n_sims):
                old = dict(zip(ids[s, k], pos[s, k]))
                old.pop(-1, None)
                newset = set(new[s])
                tv = sum(abs(old.get(p, 0.0) - neww[s]) for p in newset)
                tv += sum(val for p, val in old.items() if p not in newset)
                tv += cash[s, k] if cash[s, k] > 0 else 0.0
                turn[s] = tv
            v = v - turn * c
            ids[:, k] = new
            pos[:, k] = (v / N_HOLD)[:, None]
            cash[:, k] = 0
        vals[:, t] = pos.sum(axis=(1, 2)) + cash.sum(axis=1)
    return vals


def picks_from(sel, cols, sims=None, seed=11):
    out = {}
    rng = np.random.default_rng(seed)
    for row in sel.itertuples(index=False):
        if sims is None:
            arr = np.array([[cols[p] for p in row.top]])
        else:
            uni = np.array([cols[p] for p in row.universe])
            arr = np.stack([rng.choice(uni, N_HOLD, replace=False) for _ in range(sims)])
        out[pd.Timestamp(row.date)] = arr
    return out


# --------------------------------------------------------------------- metrics
def metrics(v, days, rf, capital=3000.0):
    s = pd.Series(v, index=days)
    s = s[(s.index >= EVAL_START - pd.Timedelta(days=5)) & (s.index <= EVAL_END)]
    r = s.pct_change().dropna()
    r = r[r.index >= EVAL_START]
    ex = r - rf.reindex(r.index).fillna(0.0)
    eq = (1 + r).cumprod()
    dd = eq / eq.cummax() - 1
    yrs = len(r) / 252
    me = dd.groupby([dd.index.year, dd.index.month]).last()
    return {
        "cagr": float(eq.iloc[-1] ** (1 / yrs) - 1), "vol": float(r.std() * np.sqrt(252)),
        "sharpe": float(ex.mean() / ex.std() * np.sqrt(252)), "max_dd": float(dd.min()),
        "worst_day_usd_on_3k": float(r.min() * capital),
        "days_loss_over_100_on_3k": int((r * capital < -100).sum()),
        "months_dd_below_10pct": int((me < -0.10).sum()), "months": int(len(me)),
        "by_year": {int(y): float((1 + g).prod() - 1) for y, g in r.groupby(r.index.year)},
    }, r


def sharpe(r, rf):
    ex = r - rf.reindex(r.index).fillna(0.0)
    return float(ex.mean() / ex.std() * np.sqrt(252))


def run(variant, cost):
    days, retm, prc, adv, mcap, ff = market()
    sel = signals()
    cols = {p: i for i, p in enumerate(retm.columns)}
    res = {}
    for name, ovl in (("strategy", True), ("no_overlay", False)):
        vals = simulate(variant, cost, picks_from(sel, cols), days, retm, ff, overlay=ovl)[0]
        m, r = metrics(vals, days, ff)
        res[name] = m
        pd.Series(r).to_frame("ret").to_parquet(os.path.join(R_DIR, f"t2_{variant}_{cost}_{name}_daily.parquet"))
    spy_r = retm[SPY].fillna(0.0)
    m, rs = metrics((1 + spy_r).cumprod().to_numpy(), days, ff)
    res["spy"] = m
    rstrat = pd.read_parquet(os.path.join(R_DIR, f"t2_{variant}_{cost}_strategy_daily.parquet"))["ret"]
    rs = rs.reindex(rstrat.index)
    # paired circular block bootstrap of the Sharpe difference (252-day blocks)
    rng = np.random.default_rng(3)
    a, b = rstrat.to_numpy(), rs.to_numpy()
    rfx = ff.reindex(rstrat.index).fillna(0.0).to_numpy()
    n, L = len(a), 252
    diffs = []
    for _ in range(1000):
        starts = rng.integers(0, n, size=int(np.ceil(n / L)))
        ix = (starts[:, None] + np.arange(L)[None, :]).ravel()[:n] % n
        ea, eb = a[ix] - rfx[ix], b[ix] - rfx[ix]
        diffs.append(ea.mean() / ea.std() * np.sqrt(252) - eb.mean() / eb.std() * np.sqrt(252))
    res["sharpe_diff_ci90"] = [float(np.percentile(diffs, 5)), float(np.percentile(diffs, 95))]
    res["subperiods"] = {}
    for y0, y1 in SUBS:
        m1 = (rstrat.index.year >= y0) & (rstrat.index.year <= y1)
        res["subperiods"][f"{y0}-{y1}"] = {"strategy": sharpe(rstrat[m1], ff), "spy": sharpe(rs[m1], ff)}
    with open(os.path.join(R_DIR, f"t2_{variant}_{cost}.json"), "w") as fh:
        json.dump(res, fh, indent=1)
    print(json.dumps({k: res[k] for k in res if k != "by_year"}, indent=1, default=str)[:3000])


def random_books(variant, sims):
    days, retm, prc, adv, mcap, ff = market()
    sel = signals()
    cols = {p: i for i, p in enumerate(retm.columns)}
    vals = simulate(variant, 20, picks_from(sel, cols, sims=sims), days, retm, ff, overlay=True)
    sh = []
    for i in range(sims):
        m, _ = metrics(vals[i], days, ff)
        sh.append(m["sharpe"])
    out = {"sims": sims, "sharpes": sh, "p90": float(np.percentile(sh, 90)), "median": float(np.median(sh))}
    with open(os.path.join(R_DIR, f"t2_random_{variant}.json"), "w") as fh:
        json.dump(out, fh)
    print({k: v for k, v in out.items() if k != "sharpes"})


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "signals":
        signals()
    elif cmd == "run":
        run(sys.argv[2], int(sys.argv[3]))
    elif cmd == "random":
        random_books(sys.argv[2], int(sys.argv[3]))
