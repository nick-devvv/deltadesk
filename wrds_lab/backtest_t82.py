"""T82 (A1): insider cluster buys in large/mid caps, buy the open after the filing date, hold 21 sessions.

Pre-registration: TradingVault/Research/2026-12-04-t82-prereg.md (rules fixed before any price was pulled).
Usage: python3 backtest_t82.py            research, entries 2003-01-02..2021-12-31 -> ~/trading/data/t82/t82_research.json
       T82_WINDOW=sealed python3 backtest_t82.py   ONCE, only after a research pass (2022-2025)
Interpretation fixed before results: an insider's purchases are summed per (stock, insider, trade date, filing date)
before the $10,000 floor; a stock with no open on the entry day or no close on the exit day (and no delisting return)
is dropped and counted.
"""
import glob
import json
import os
import sys

import numpy as np
import pandas as pd

WIN = os.environ.get("T82_WINDOW", "research")
BASE = os.path.expanduser(os.environ.get("T82_DATA", "~/trading/data/t82"))
D = BASE if WIN == "research" else os.path.join(BASE, "sealed")
START, END = {"research": ("2003-01-02", "2021-12-31"), "sealed": ("2022-01-03", "2025-12-31")}[WIN]
SUBS = {"research": [("2003", "2008"), ("2009", "2014"), ("2015", "2021")],
        "sealed": [("2022", "2023"), ("2024", "2025")]}[WIN]
HOLD, LOOK, MIN_USD, TOPN, MIN_PX = 21, 20, 10_000.0, 1000, 5.0
HALF_SPREAD, FEE_BP = 0.005, 0.15e-4
N_RAND, N_BOOT, SEED = 1000, 10_000, 82
TRIALS = 110
SPY = 84398


def side_cost(px, mult=1.0):
    return mult * (HALF_SPREAD / px + FEE_BP)


def load():
    dsf = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(os.path.join(D, "dsf_*.parquet")))])
    for c in ("openprc", "prc", "ret", "cfacpr"):
        dsf[c] = pd.to_numeric(dsf[c], errors="coerce").astype(float)
    dsf["permno"] = dsf["permno"].astype(int)
    dsf = dsf.drop_duplicates(["permno", "date"])
    days = pd.DatetimeIndex(sorted(dsf.loc[dsf["permno"] == SPY, "date"].unique()))
    piv = {c: dsf.pivot(index="date", columns="permno", values=c).reindex(days) for c in ("openprc", "prc", "ret")}
    O, C, R = piv["openprc"].abs(), piv["prc"].abs(), piv["ret"]
    buys = pd.read_parquet(os.path.join(D, "buys.parquet"))
    names = pd.read_parquet(os.path.join(D, "names.parquet"))
    mc = pd.read_parquet(os.path.join(D, "mcap.parquet"))
    dl = pd.read_parquet(os.path.join(D, "delist.parquet"))
    return days, O, C, R, buys, names, mc, dl


def map_permno(buys, names):
    b = buys.copy()
    b["ncusip"] = b["cusip6"].str.upper() + b["cusip2"].str.upper()
    n = names.dropna(subset=["ncusip"]).copy()
    n["permno"] = n["permno"].astype(int)
    m = b.merge(n[["ncusip", "permno", "namedt", "nameenddt"]], on="ncusip", how="inner")
    m = m[(m["trandate"] >= m["namedt"]) & (m["trandate"] <= m["nameenddt"])]
    m["usd"] = m["shares"].astype(float) * m["tprice"].astype(float)
    g = m.groupby(["permno", "personid", "trandate", "secdate"], as_index=False)["usd"].sum()
    return g[g["usd"] >= MIN_USD]


def universe(mc, days):
    """{month_end_date: set(permnos in top 1,000)} and a lookup from a day to the previous month end."""
    mc = mc.copy()
    mc["permno"] = mc["permno"].astype(int)
    mc["rank"] = mc.groupby("date")["mv"].rank(ascending=False, method="first")
    top = {d: set(g.loc[g["rank"] <= TOPN, "permno"]) for d, g in mc.groupby("date")}
    me = np.array(sorted(top))
    return top, me


def prev_month_end(me, day):
    m = pd.Timestamp(day).to_period("M").to_timestamp() - pd.Timedelta(days=1)   # last calendar day of prior month
    i = np.searchsorted(me, np.datetime64(m), side="right") - 1
    return me[i] if i >= 0 else None


def events(g, days, top, me, C):
    di = days.values
    g = g.copy()
    g["i_f"] = np.searchsorted(di, g["secdate"].values, side="right") - 1        # last session <= filing date
    g["i_t"] = np.searchsorted(di, g["trandate"].values, side="left")            # first session >= trade date
    out = []
    for p, x in g.groupby("permno"):
        x = x.sort_values("secdate")
        last_exit = -1
        for f, i_f in x.groupby("secdate")["i_f"].first().items():
            e = i_f + 1
            if i_f < 0 or e + HOLD - 1 >= len(days) or e <= last_exit:
                continue
            w = x[(x["secdate"] <= f) & (x["i_t"] >= i_f - (LOOK - 1)) & (x["i_t"] <= i_f)]
            if w["personid"].nunique() < 2:
                continue
            last_exit = e + HOLD - 1
            out.append({"permno": int(p), "f": f, "i_f": int(i_f), "e": int(e), "x": int(e + HOLD - 1),
                        "usd": float(w["usd"].sum()), "n_ins": int(w["personid"].nunique())})
    ev = pd.DataFrame(out)
    ev["entry"] = days[ev["e"].values]
    ev = ev[(ev["entry"] >= START) & (ev["entry"] <= END)].copy()
    keep = []
    for r in ev.itertuples():
        m = prev_month_end(me, r.f)
        c = C.iat[r.i_f, C.columns.get_loc(r.permno)] if r.permno in C.columns else np.nan
        keep.append(m is not None and r.permno in top[m] and c >= MIN_PX)
    return ev[np.array(keep, dtype=bool)].reset_index(drop=True)


def trade_returns(perm, e, x, O, C, cum, dlmap, days):
    """Gross return from the open of session e to the close of session x (dividends in via CRSP ret)."""
    j = O.columns.get_indexer(perm)
    o = O.values[e, j]
    c_e = C.values[e, j]
    g = c_e / o * np.exp(cum[x + 1, j] - cum[e + 1, j]) - 1
    c_x = C.values[x, j]
    px_out = c_x.copy()
    bad = np.isnan(o) | np.isnan(c_e)
    for k in np.where(np.isnan(c_x) & ~bad)[0]:
        p = perm[k]
        if p in dlmap and days[e] <= dlmap[p][0] <= days[x]:
            col = C.iloc[e:x + 1, j[k]]
            last = col.last_valid_index()
            if last is not None:
                li = days.get_loc(last)
                g[k] = c_e[k] / o[k] * np.exp(cum[li + 1, j[k]] - cum[e + 1, j[k]]) * (1 + dlmap[p][1]) - 1
                px_out[k] = col.loc[last]
                continue
        bad[k] = True
    return g, o, px_out, bad


def boot_ci(v, groups, n=N_BOOT, lv=0.95, seed=SEED):
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({"v": v, "g": groups})
    s = df.groupby("g")["v"].agg(["sum", "count"])
    S, Nn = s["sum"].values, s["count"].values
    idx = rng.integers(0, len(S), size=(n, len(S)))
    m = S[idx].sum(1) / Nn[idx].sum(1)
    a = (1 - lv) / 2
    return float(np.quantile(m, a)), float(np.quantile(m, 1 - a)), float(m.std())


def stats(net):
    w, l = net[net > 0], net[net <= 0]
    return {"n": int(len(net)), "win_rate": float((net > 0).mean()), "avg_win": float(w.mean()) if len(w) else None,
            "avg_loss": float(l.mean()) if len(l) else None, "mean_net": float(net.mean()),
            "profit_factor": float(w.sum() / -l.sum()) if l.sum() < 0 else None}


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    days, O, C, R, buys, names, mc, dl = load()
    dl = dl.dropna(subset=["dlret"])
    dlmap = {int(r.permno): (pd.Timestamp(r.dlstdt), float(r.dlret)) for r in dl.itertuples()}
    g = map_permno(buys, names)
    top, me = universe(mc, days)
    ev = events(g, days, top, me, C)
    ev = ev[ev["permno"].isin(O.columns)].reset_index(drop=True)
    cum = np.vstack([np.zeros(R.shape[1]), np.cumsum(np.log1p(np.nan_to_num(R.values, nan=0.0)), axis=0)])
    G, PIN, POUT, BAD = [], [], [], []
    for r in ev.itertuples():
        a, b, c, d = trade_returns(np.array([r.permno]), r.e, r.x, O, C, cum, dlmap, days)
        G.append(a[0]); PIN.append(b[0]); POUT.append(c[0]); BAD.append(d[0])
    ev["gross"], ev["px_in"], ev["px_out"], ev["bad"] = G, PIN, POUT, BAD
    dropped = int(ev["bad"].sum())
    ev = ev[~ev["bad"]].reset_index(drop=True)
    ev["net"] = ev["gross"] - side_cost(ev["px_in"]) - side_cost(ev["px_out"])
    ev["net2"] = ev["gross"] - side_cost(ev["px_in"], 2) - side_cost(ev["px_out"], 2)
    ev["net10"] = ev["gross"] - 2 * 10e-4
    ev["spy"] = [trade_returns(np.array([SPY]), r.e, r.x, O, C, cum, dlmap, days)[0][0] for r in ev.itertuples()]
    ev["month"] = ev["entry"].dt.to_period("M").astype(str)

    # random control: same filing day, random top-1,000 stock with price >= $5, same entry/exit sessions
    rng = np.random.default_rng(SEED)
    cols = {p: k for k, p in enumerate(O.columns)}
    rand = np.zeros((N_RAND, len(ev)))
    for k, r in enumerate(ev.itertuples()):
        m = prev_month_end(me, r.f)
        pool = np.array([cols[p] for p in top[m] if p in cols])
        o, ce, cx, cf = O.values[r.e, pool], C.values[r.e, pool], C.values[r.x, pool], C.values[r.i_f, pool]
        ok = ~np.isnan(o) & ~np.isnan(ce) & ~np.isnan(cx) & (cf >= MIN_PX) & (o > 0)
        pool, o, ce, cx = pool[ok], o[ok], ce[ok], cx[ok]
        gr = ce / o * np.exp(cum[r.x + 1, pool] - cum[r.e + 1, pool]) - 1
        nt = gr - side_cost(o) - side_cost(cx)
        rand[:, k] = nt[rng.integers(0, len(nt), size=N_RAND)]
    rmeans = rand.mean(1)

    lo, hi, sd = boot_ci(ev["net"].values, ev["month"].values)
    lo90, hi90, _ = boot_ci(ev["net"].values, ev["month"].values, lv=0.90)
    mean = float(ev["net"].mean())
    t = mean / sd if sd > 0 else None
    from math import erf, sqrt
    p_two = 2 * (1 - 0.5 * (1 + erf(abs(t) / sqrt(2)))) if t is not None else None
    subs = {f"{a}-{b}": float(ev.loc[(ev["entry"] >= f"{a}-01-01") & (ev["entry"] <= f"{b}-12-31"), "net"].mean()) for a, b in SUBS}
    res = {"window": WIN, "entries": f"{START}..{END}", "events": int(len(ev)), "dropped_no_price": dropped,
           "insider_rows_after_filters": int(len(g)), "months_with_events": int(ev["month"].nunique()),
           "stats": stats(ev["net"].values), "mean_gross": float(ev["gross"].mean()), "mean_net_2x": float(ev["net2"].mean()),
           "mean_net_10bp_info": float(ev["net10"].mean()), "mean_spy_same_days": float(ev["spy"].mean()),
           "mean_market_adjusted_net": float((ev["net"] - ev["spy"]).mean()),
           "ci95_month": [lo, hi], "ci90_month": [lo90, hi90], "t_month_cluster": t, "p_two_sided": p_two,
           "bonferroni_p": min(1.0, p_two * TRIALS) if p_two is not None else None, "hlz_t3": bool(t is not None and t >= 3.0),
           "random_p50": float(np.quantile(rmeans, 0.5)), "random_p90": float(np.quantile(rmeans, 0.9)),
           "subperiods": subs, "avg_cost_per_side_bp": float(side_cost(ev["px_in"]).mean() * 1e4),
           "n_insiders_median": float(ev["n_ins"].median())}
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_net_2x"] > 0, "4_two_of_three_subs": sum(v > 0 for v in subs.values()) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_net_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())

    # $3k view (info): 5 slots x $600, filing order, larger dollar value first on ties; slot frees after the exit close
    ev2 = ev.sort_values(["e", "usd"], ascending=[True, False])
    held, pnl = [], []
    for r in ev2.itertuples():
        held = [x for x in held if x >= r.e]
        if len(held) >= 5:
            continue
        held.append(r.x)
        pnl.append((days[r.x], 600.0 * r.net))
    pl = pd.Series([v for _, v in pnl], index=[d for d, _ in pnl]).sort_index().cumsum()
    yrs = (pd.Timestamp(END) - pd.Timestamp(START)).days / 365.25
    eq = 3000 + pl
    res["view_3k"] = {"trades": len(pnl), "usd_per_year": float(pl.iloc[-1] / yrs), "worst_drop_usd": float((eq - eq.cummax()).min()),
                      "worst_drop_pct_of_peak": float(((eq - eq.cummax()) / eq.cummax()).min())}
    os.makedirs(BASE, exist_ok=True)
    ev.to_parquet(os.path.join(BASE, f"t82_{WIN}_events.parquet"), index=False)
    json.dump(res, open(os.path.join(BASE, f"t82_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(BASE, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    sys.exit(main())
