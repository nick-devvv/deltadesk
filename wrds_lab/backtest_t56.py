"""T5/T6 backtests (research window 1997-2021).

Pre-registration (approved 2026-11-09): TradingVault/Research/2026-11-09-t56-prereg.md

Usage:
    python3 backtest_t56.py t6 R1 | t6 R2      # trades -> results/t6_R?.parquet
    python3 backtest_t56.py t6rand R1 50        # adds 50 random-entry sims (to 200)
    python3 backtest_t56.py t5                  # V1, V2 -> results/t5.json
    python3 backtest_t56.py report

Details fixed BEFORE results:
- Adjusted prices = CRSP price / cfacpr; open = openprc / cfacpr. Signal = close-based SMA/RSI.
- A trade whose entry or exit open is missing is skipped (counted). A delisting during a trade
  exits at the last close times (1 + dlret).
- Portfolio view: 3 slots of $1k; same-day signals taken in permno order; cash earns T-bills.
- T5 switches at the next close (decided at close t, new position from close t+1);
  each switch pays 5 bp to sell + 5 bp to buy.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

SUB = os.environ.get("T56_DATA", "t56")  # "t6_sealed" for the one-time sealed run
for cand in (f"~/mnt/trading/data/{SUB}", f"~/trading/data/{SUB}"):
    D = os.path.expanduser(cand)
    if os.path.isdir(D):
        break
R_DIR = os.path.join(D, "results")
os.makedirs(R_DIR, exist_ok=True)
EVAL_START = pd.Timestamp(os.environ.get("T56_START", "1997-01-02"))
EVAL_END = pd.Timestamp(os.environ.get("T56_END", "2021-12-31"))
SUBS = [(1997, 2001), (2002, 2006), (2007, 2011), (2012, 2016), (2017, 2021)]
ETF_LIST = ["SPY", "QQQ", "IWM", "DIA", "XLF", "XLE", "XLV", "EEM", "GLD", "TLT"]


def f64(df):
    for c in df.columns:
        if str(df[c].dtype) in ("Float64", "Int64"):
            df[c] = df[c].astype("float64")
    return df


def etf_permnos():
    n = f64(pd.read_parquet(os.path.join(D, "etf_names.parquet")))
    n["ticker"] = n["ticker"].replace({"QQQQ": "QQQ"})
    n = n[n["shrcd"].isin([73, 74])]
    out = {}
    for t in ETF_LIST + ["SSO"]:
        p = n[n["ticker"] == t]["permno"].astype(int).value_counts()
        if len(p):
            out[t] = int(p.index[0])
    return out


def fix_v2_junction(dsf, junction="2025-01-01"):
    """CRSP's old dsf (to 2024-12-31) and dsf_v2 (2025) anchor their cumulative price factors at different dates, so a
    split inside 2025 shows up as a fake jump at the junction (e.g. XLE 2025-01-02: cfacpr 1 -> 2, price unchanged).
    Rescale each permno's pre-junction factors by cf(first v2 day) / cf(last old day). Fixed 2026-11-10; a no-op for
    data without 2025 rows."""
    j = pd.Timestamp(junction)
    dsf = dsf.sort_values(["permno", "date"]).copy()
    for p, g in dsf.groupby("permno"):
        a, b = g[g["date"] < j], g[g["date"] >= j]
        if not len(a) or not len(b):
            continue
        ca, cb = a["cfacpr"].iloc[-1], b["cfacpr"].iloc[0]
        if ca and cb and ca == ca and cb == cb and abs(cb / ca - 1) > 1e-9:
            dsf.loc[a.index, "cfacpr"] = a["cfacpr"] * (cb / ca)
    return dsf


def panels():
    dsf = f64(pd.read_parquet(os.path.join(D, "dsf.parquet")))
    dsf["permno"] = dsf["permno"].astype(int)
    dsf = dsf.drop_duplicates(["permno", "date"])
    dsf = fix_v2_junction(dsf)
    days = pd.DatetimeIndex(sorted(pd.read_parquet(os.path.join(D, "index.parquet"))["date"].unique()))
    f = dsf["cfacpr"].where(dsf["cfacpr"] > 0)
    dsf["C"] = dsf["prc"].abs() / f
    dsf["O"] = dsf["openprc"].abs() / f
    C = dsf.pivot(index="date", columns="permno", values="C").reindex(days)
    O = dsf.pivot(index="date", columns="permno", values="O").reindex(days)
    RET = dsf.pivot(index="date", columns="permno", values="ret").reindex(days)
    dsf["RO"] = dsf["openprc"].abs()
    RAWO = dsf.pivot(index="date", columns="permno", values="RO").reindex(days)
    dl = f64(pd.read_parquet(os.path.join(D, "delist.parquet"))).dropna(subset=["dlret"])
    dl["permno"] = dl["permno"].astype(int)
    ff = f64(pd.read_parquet(os.path.join(D, "ff.parquet"))).set_index("date")["rf"].reindex(days).fillna(0.0)
    return days, C, O, RET, dl, ff, RAWO


def rsi2(c):
    d = c.diff()
    up, dn = d.clip(lower=0), (-d).clip(lower=0)
    rs = up.ewm(alpha=0.5, adjust=False).mean() / dn.ewm(alpha=0.5, adjust=False).mean()
    return 100 - 100 / (1 + rs)


# ----------------------------------------------------------------------- T6
def t6(row):
    days, C, O, RET, dl, ff, RAWO = panels()
    if row == "R1":
        sp = pd.read_parquet(os.path.join(D, "sp500.parquet"))
        sp["permno"] = sp["permno"].astype(int)
        names = sorted(set(sp["permno"]) & set(C.columns))
    else:
        em = etf_permnos()
        names = [em[t] for t in ETF_LIST if t in em]
        sp = None
    dlmap = {(int(r.permno)): (r.dlstdt, r.dlret) for r in dl.itertuples()}
    trades, skipped = [], 0
    T = len(days)
    for p in names:
        c, o = C[p], O[p]
        if c.notna().sum() < 250:
            continue
        sma200, sma5, r2 = c.rolling(200).mean(), c.rolling(5).mean(), rsi2(c)
        sig = ((c > sma200) & (c < sma5) & (r2 < 10)).to_numpy()
        above5 = (c > sma5).to_numpy()
        if sp is not None:
            mem = np.zeros(T, dtype=bool)
            for r in sp[sp["permno"] == p].itertuples():
                mem |= (days >= r.start) & (days <= r.ending)
            sig &= mem
        cv, ov, rawo = c.to_numpy(), o.to_numpy(), RAWO[p].to_numpy()
        last_valid = np.where(~np.isnan(cv))[0]
        lastc = last_valid[-1] if len(last_valid) else -1
        i = 0
        while i < T - 2:
            if not sig[i] or days[i] < EVAL_START - pd.Timedelta(days=3) or days[i] > EVAL_END:
                i += 1
                continue
            e = i + 1
            if np.isnan(ov[e]):
                skipped += 1
                i += 1
                continue
            j = e
            while j < T - 1 and not above5[j] and j < lastc:
                j += 1
            x = j + 1
            dl_hit = p in dlmap and lastc < T - 1 and x > lastc
            if dl_hit:
                d_dt, d_ret = dlmap[p]
                ret = cv[lastc] / ov[e] * (1 + d_ret) - 1
                x = lastc
            elif x >= T or np.isnan(ov[x]):
                skipped += 1
                i = j + 1
                continue
            else:
                ret = ov[x] / ov[e] - 1
            trades.append({"permno": p, "signal": days[i], "entry": days[e], "exit": days[min(x, T - 1)],
                           "hold": int(x - e), "ret": ret, "entry_px": ov[e], "raw_open": rawo[e],
                           "delisted": bool(dl_hit)})
            i = max(x, i + 1)
    df = pd.DataFrame(trades)
    df = df[(df["entry"] >= EVAL_START) & (df["entry"] <= EVAL_END)]
    if row == "R1":
        df["cost1"] = 0.001
    else:
        df["cost1"] = 0.02 / df["raw_open"]  # $0.01/share per side at the actual (unadjusted) price
    df["r1"] = df["ret"] - df["cost1"]
    df["r2"] = df["ret"] - 2 * df["cost1"]
    df.to_parquet(os.path.join(R_DIR, f"t6_{row}.parquet"), index=False)
    print(row, "trades", len(df), "skipped", skipped, flush=True)


def t6rand(row, n_new, target=200):
    rp = os.path.join(R_DIR, f"t6_random_{row}.json")
    done = json.load(open(rp))["means"] if os.path.exists(rp) else []
    if len(done) >= target:
        print("already", len(done))
        return
    days, C, O, RET, dl, ff, RAWO = panels()
    tr = pd.read_parquet(os.path.join(R_DIR, f"t6_{row}.parquet"))
    T = len(days)
    elig = {}
    sp = pd.read_parquet(os.path.join(D, "sp500.parquet")) if row == "R1" else None
    for p in tr["permno"].unique():
        c = C[p]
        ok = (c > c.rolling(200).mean()).to_numpy() & (days >= EVAL_START) & (days <= EVAL_END)
        if sp is not None:
            mem = np.zeros(T, dtype=bool)
            for r in sp[sp["permno"] == p].itertuples():
                mem |= (days >= r.start) & (days <= r.ending)
            ok &= mem
        elig[p] = np.where(ok)[0]
    Ov = {p: O[p].to_numpy() for p in elig}
    rng = np.random.default_rng(17 + len(done))
    perm = tr["permno"].to_numpy()
    hold = tr["hold"].clip(lower=1).to_numpy()
    cost2 = 2 * tr["cost1"].to_numpy()
    for k in range(min(n_new, target - len(done))):
        rs = []
        for p, h, c2 in zip(perm, hold, cost2):
            ix = elig[p]
            if len(ix) == 0:
                continue
            for _ in range(10):
                i = ix[rng.integers(0, len(ix))]
                e, x = i + 1, i + 1 + h
                if x < T and not np.isnan(Ov[p][e]) and not np.isnan(Ov[p][x]):
                    rs.append(Ov[p][x] / Ov[p][e] - 1 - c2)
                    break
        done.append(float(np.mean(rs)))
        with open(rp, "w") as fh:
            json.dump({"sims": len(done), "means": done}, fh)
    print("sims done", len(done), flush=True)


def t6_portfolio(row, days, C, O, ff, slots=3, alloc=1000.0):
    tr = pd.read_parquet(os.path.join(R_DIR, f"t6_{row}.parquet")).sort_values(["entry", "permno"])
    by_entry = {d: g for d, g in tr.groupby("entry")}
    open_pos, cash = [], slots * alloc
    eq = []
    Cv = C
    for d in days[(days >= EVAL_START) & (days <= EVAL_END)]:
        # exits at today's open
        keep = []
        for pos in open_pos:
            if pos["exit"] == d:
                cash += pos["units"] * (1 + pos["r1"]) * pos["entry_px"]
            else:
                keep.append(pos)
        open_pos = keep
        cash *= 1 + ff.get(d, 0.0)
        for _, t in by_entry.get(d, pd.DataFrame()).iterrows():
            if len(open_pos) < slots and cash >= alloc * 0.5:
                amt = min(alloc, cash)
                open_pos.append({"exit": t["exit"], "units": amt / t["entry_px"], "entry_px": t["entry_px"],
                                 "r1": t["r1"], "permno": t["permno"]})
                cash -= amt
        mv = 0.0
        for pos in open_pos:
            px = Cv.at[d, pos["permno"]]
            mv += pos["units"] * (px if px == px else pos["entry_px"])
        eq.append(cash + mv)
    s = pd.Series(eq, index=days[(days >= EVAL_START) & (days <= EVAL_END)])
    r = s.pct_change().dropna()
    ex = r - ff.reindex(r.index).fillna(0)
    dd = (s / s.cummax() - 1).min()
    yrs = len(r) / 252
    return {"cagr": float((s.iloc[-1] / s.iloc[0]) ** (1 / yrs) - 1), "sharpe": float(ex.mean() / ex.std() * np.sqrt(252)),
            "max_dd": float(dd), "worst_day_usd": float((s.diff()).min()), "final_usd": float(s.iloc[-1])}, r


def t6_stats(df, col="r2"):
    r = df[col].to_numpy()
    wk = df["entry"].dt.to_period("W")
    g = df.groupby(wk)[col].agg(["sum", "count"])
    rng = np.random.default_rng(1)
    idx = rng.integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[idx].sum(1) / g["count"].to_numpy()[idx].sum(1)
    top10 = np.sort(r)[:-10]
    subs = {}
    for y0, y1 in SUBS:
        s = df[(df["entry"].dt.year >= y0) & (df["entry"].dt.year <= y1)][col]
        subs[f"{y0}-{y1}"] = {"trades": int(len(s)), "mean": float(s.mean()) if len(s) else None}
    gains, losses = r[r > 0].sum(), -r[r < 0].sum()
    return {"trades": int(len(r)), "win_rate": float((r > 0).mean()), "mean": float(r.mean()),
            "avg_win": float(r[r > 0].mean()), "avg_loss": float(r[r <= 0].mean()),
            "pf": float(gains / losses), "ci90": [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))],
            "mean_without_top10": float(top10.mean()), "subperiods": subs,
            "delisted_trades": int(df.get("delisted", pd.Series(False)).sum()),
            "by_year": {int(y): float(v) for y, v in df.groupby(df["entry"].dt.year)[col].mean().items()}}


# ----------------------------------------------------------------------- T5
def t5():
    days, C, O, RET, dl, ff, RAWO = panels()
    idx = pd.read_parquet(os.path.join(D, "index.parquet")).set_index("date").reindex(days)
    em = etf_permnos()
    spy = RET[em.get("SPY", 84398)].fillna(0.0)
    synth = 2 * spy - ff - 0.0089 / 252
    sso_real = RET[em["SSO"]] if "SSO" in em else pd.Series(np.nan, index=days)
    sso = sso_real.where(sso_real.notna(), synth)
    both = sso_real.notna() & (days >= EVAL_START) & (days <= EVAL_END)
    te = float((sso_real[both] - synth[both]).std() * np.sqrt(252))
    ann_diff = float(((1 + sso_real[both]).prod() ** (252 / both.sum())) - ((1 + synth[both]).prod() ** (252 / both.sum())))
    cash = ff - 0.0014 / 252
    px = idx["spindx"]
    sma = px.rolling(200).mean()

    def state(lo, hi):
        st, inv = [], True
        for p, m in zip(px.to_numpy(), sma.to_numpy()):
            if np.isnan(m):
                st.append(1)
                continue
            if inv and p < lo * m:
                inv = False
            elif not inv and p > hi * m:
                inv = True
            st.append(1 if inv else 0)
        return pd.Series(st, index=days)

    def run(st, cost):
        pos = st.shift(2).fillna(1)  # decided at close t, held from close t+1 -> earns day t+2 onward
        sw = pos.diff().abs().fillna(0)
        r = np.where(pos == 1, sso, cash) - sw * 2 * cost
        return pd.Series(r, index=days)

    def met(r):
        r = r[(r.index >= EVAL_START) & (r.index <= EVAL_END)]
        ex = r - ff.reindex(r.index)
        eq = (1 + r).cumprod()
        dd = eq / eq.cummax() - 1
        return {"cagr": float(eq.iloc[-1] ** (252 / len(r)) - 1), "vol": float(r.std() * np.sqrt(252)),
                "sharpe": float(ex.mean() / ex.std() * np.sqrt(252)), "max_dd": float(dd.min()),
                "worst_day": float(r.min()), "daily_vol": float(r.std()),
                "by_year": {int(y): float((1 + g).prod() - 1) for y, g in r.groupby(r.index.year)}}, r

    def sh(r):
        ex = r - ff.reindex(r.index)
        return float(ex.mean() / ex.std() * np.sqrt(252))

    out = {"synthetic_vs_real_sso": {"tracking_error_ann": te, "annual_return_diff": ann_diff}}
    m_spy, r_spy = met(spy)
    out["spy"] = m_spy
    for v, (lo, hi) in (("V1", (1.0, 1.0)), ("V2", (0.97, 1.04))):
        st = state(lo, hi)
        m, r = met(run(st, 0.0005))
        m2, _ = met(run(st, 0.0010))
        n_sw = int(st[(days >= EVAL_START) & (days <= EVAL_END)].diff().abs().sum())
        rng = np.random.default_rng(23)
        a, b = r.to_numpy(), r_spy.reindex(r.index).to_numpy()
        rfx = ff.reindex(r.index).to_numpy()
        n, L = len(a), 252
        diffs = []
        for _ in range(1000):
            s0 = rng.integers(0, n, size=int(np.ceil(n / L)))
            ix = (s0[:, None] + np.arange(L)[None, :]).ravel()[:n] % n
            ea, eb = a[ix] - rfx[ix], b[ix] - rfx[ix]
            diffs.append(ea.mean() / ea.std() * np.sqrt(252) - eb.mean() / eb.std() * np.sqrt(252))
        rand = []
        ev = days[(days >= EVAL_START) & (days <= EVAL_END)]
        for _ in range(200):
            cut = np.sort(rng.choice(np.arange(len(ev)), size=n_sw, replace=False))
            stv = np.ones(len(days), dtype=int)
            flag, last = 1, 0
            base = days.get_loc(ev[0])
            for c in cut:
                stv[base + last: base + c] = flag
                flag, last = 1 - flag, c
            stv[base + last:] = flag
            rand.append(met(run(pd.Series(stv, index=days), 0.0005))[0]["sharpe"])
        subs = {}
        for y0, y1 in SUBS:
            mk = (r.index.year >= y0) & (r.index.year <= y1)
            subs[f"{y0}-{y1}"] = {"strategy": sh(r[mk]), "spy": sh(r_spy.reindex(r.index)[mk])}
        size = 0.015 / (3 * m["daily_vol"])
        out[v] = {"metrics_5bp": m, "metrics_10bp": m2, "switches": n_sw,
                  "sharpe_diff_ci90": [float(np.percentile(diffs, 5)), float(np.percentile(diffs, 95))],
                  "random_p90": float(np.percentile(rand, 90)), "random_median": float(np.median(rand)),
                  "subperiods": subs, "risk_sleeve_fraction": float(min(size, 1.0))}
    with open(os.path.join(R_DIR, "t5.json"), "w") as fh:
        json.dump(out, fh, indent=1)
    print("t5 done")


def report():
    days, C, O, RET, dl, ff, RAWO = panels()
    res = {}
    for row in ("R1", "R2"):
        p = os.path.join(R_DIR, f"t6_{row}.parquet")
        if not os.path.exists(p):
            continue
        df = pd.read_parquet(p)
        s2, s1 = t6_stats(df, "r2"), t6_stats(df, "r1")
        port, _ = t6_portfolio(row, days, C, O, ff)
        rp = os.path.join(R_DIR, f"t6_random_{row}.json")
        rnd = json.load(open(rp))["means"] if os.path.exists(rp) else []
        subs = [v for v in s2["subperiods"].values() if v["trades"] > 0]
        pos = sum(1 for v in subs if v["mean"] > 0)
        res[row] = {"cost_2x": s2, "cost_1x": s1, "portfolio_3x1k": port,
                    "random_p90": float(np.percentile(rnd, 90)) if rnd else None, "random_sims": len(rnd),
                    "checks": {"1_mean_pos_ci_excl_0_at_2x": s2["mean"] > 0 and s2["ci90"][0] > 0,
                               "2_pos_4_of_5_subperiods": pos >= 4, "subperiods_pos": f"{pos}/{len(subs)}",
                               "3_beats_random_p90": bool(rnd) and s2["mean"] > np.percentile(rnd, 90),
                               "4_pos_without_top10": s2["mean_without_top10"] > 0}}
    p5 = os.path.join(R_DIR, "t5.json")
    if os.path.exists(p5):
        t = json.load(open(p5))
        for v in ("V1", "V2"):
            x = t[v]
            spy_sh = t["spy"]["sharpe"]
            subs_pos = sum(1 for s in x["subperiods"].values() if s["strategy"] > s["spy"])
            x["checks"] = {"1_sharpe_gt_spy_ci_excl_0": x["metrics_5bp"]["sharpe"] > spy_sh and x["sharpe_diff_ci90"][0] > 0,
                           "2_beats_spy_4_of_5": subs_pos >= 4, "subperiods_won": f"{subs_pos}/5",
                           "3_beats_random_p90": x["metrics_5bp"]["sharpe"] > x["random_p90"],
                           "4_beats_spy_at_2x_cost": x["metrics_10bp"]["sharpe"] > spy_sh}
        res["T5"] = t
    with open(os.path.join(R_DIR, "t56_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=str)
    print(json.dumps(res, indent=1, default=str)[:6000])


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "t6":
        t6(sys.argv[2])
    elif cmd == "t6rand":
        t6rand(sys.argv[2], int(sys.argv[3]))
    elif cmd == "t5":
        t5()
    else:
        report()
