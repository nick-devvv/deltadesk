"""T84 (A4): merger arbitrage on cash tender offers (SC TO-T). Buy the target at the first open after the filing's
acceptance time; exit at delisting (last close x (1 + delisting return)) or at the close of session 126.

Pre-registration: TradingVault/Research/2026-12-04-t84-prereg.md (rules fixed before any price was pulled).
Usage: python3 backtest_t84.py            research, entries 2003-2021 -> ~/trading/data/t84/t84_research.json
       T84_WINDOW=sealed python3 backtest_t84.py   ONCE, only after a research pass
Fixed before results: EDGAR acceptance times are US Eastern; a missing delisting return counts as 0 (counted).
"""
import glob
import json
import os
from math import erf, sqrt

import numpy as np
import pandas as pd

WIN = os.environ.get("T84_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t84")
D = BASE if WIN == "research" else os.path.join(BASE, "sealed")
START, END = {"research": ("2003-01-01", "2021-12-31"), "sealed": ("2022-01-01", "2025-12-31")}[WIN]
SUBS = {"research": [("2003", "2008"), ("2009", "2014"), ("2015", "2021")], "sealed": [("2022", "2023"), ("2024", "2025")]}[WIN]
MAXHOLD, MIN_PX, TOPN = 126, 5.0, 1000
HALF_SPREAD, FEE_BP = 0.005, 0.15e-4
N_RAND, N_BOOT, SEED, TRIALS = 1000, 10_000, 84, 112


def side_cost(px, mult=1.0):
    return mult * (HALF_SPREAD / px + FEE_BP)


def load():
    dsf = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(os.path.join(D, "dsf_*.parquet")))])
    for c in ("openprc", "prc", "ret"):
        dsf[c] = pd.to_numeric(dsf[c], errors="coerce").astype(float)
    dsf["permno"] = dsf["permno"].astype(int)
    dsf = dsf.drop_duplicates(["permno", "date"])
    days = pd.DatetimeIndex(sorted(dsf["date"].unique()))
    O = dsf.pivot(index="date", columns="permno", values="openprc").reindex(days).abs()
    C = dsf.pivot(index="date", columns="permno", values="prc").reindex(days).abs()
    R = dsf.pivot(index="date", columns="permno", values="ret").reindex(days)
    return days, O, C, R


def link_events(days):
    fl = pd.read_parquet(os.path.join(D, "filings.parquet"))
    comp = pd.read_parquet(os.path.join(D, "company.parquet"))
    link = pd.read_parquet(os.path.join(D, "link.parquet"))
    names = pd.read_parquet(os.path.join(D, "names.parquet"))
    fl["cik"] = fl["cik"].astype(str).str.lstrip("0")
    comp["cik"] = comp["cik"].astype(str).str.lstrip("0")
    m = fl.merge(comp, on="cik").merge(link, on="gvkey")
    m["linkenddt"] = m["linkenddt"].fillna(pd.Timestamp("2099-12-31"))
    m = m[(m["filing_date"] >= m["linkdt"]) & (m["filing_date"] <= m["linkenddt"])].copy()
    m["permno"] = m["lpermno"].astype(int)
    m = m.sort_values(["permno", "acceptance", "linkprim"], ascending=[True, True, False]).drop_duplicates(["accession", "permno"])
    names["permno"] = names["permno"].astype(int)
    if WIN == "sealed":   # Amendment A: a stocknames record ending 2024-12-31 is still open
        names.loc[names["nameenddt"] >= "2024-12-31", "nameenddt"] = pd.Timestamp("2099-12-31")
    nm = m.merge(names, on="permno")
    nm = nm[(nm["filing_date"] >= nm["namedt"]) & (nm["filing_date"] <= nm["nameenddt"]) & nm["shrcd"].isin([10, 11])]
    m = nm.drop_duplicates(["accession", "permno"])
    # entry session: accepted before 09:30 on a session -> that open, else the next session
    acc = pd.to_datetime(m["acceptance"])
    dday = acc.dt.normalize()
    i_same = np.searchsorted(days.values, dday.values, side="left")
    same = (i_same < len(days)) & (days.values[np.minimum(i_same, len(days) - 1)] == dday.values) & \
           ((acc.dt.hour * 60 + acc.dt.minute) < 9 * 60 + 30).values
    m["e"] = np.where(same, i_same, np.searchsorted(days.values, dday.values, side="right"))
    m = m.sort_values(["permno", "e"])
    out, last = [], {}
    for r in m.itertuples():
        if r.e >= len(days):
            continue
        if r.permno in last and (days[r.e] - last[r.permno]).days < 365:
            continue
        last[r.permno] = days[r.e]
        out.append({"permno": r.permno, "accession": r.accession, "acceptance": r.acceptance, "e": int(r.e), "entry": days[r.e]})
    ev = pd.DataFrame(out)
    return ev[(ev["entry"] >= START) & (ev["entry"] <= END)].reset_index(drop=True), len(fl), len(m)


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    days, O, C, R = load()
    ev, n_fil, n_link = link_events(days)
    dl = pd.read_parquet(os.path.join(D, "delist.parquet"))
    dl["permno"] = dl["permno"].astype(int)
    dl = dl.sort_values("dlstdt").drop_duplicates("permno", keep="last").set_index("permno")
    cum = np.vstack([np.zeros(R.shape[1]), np.cumsum(np.log1p(np.nan_to_num(R.values, nan=0.0)), axis=0)])
    col = {p: k for k, p in enumerate(C.columns)}
    rows, drop = [], {"no_price": 0, "below_5": 0, "no_dlret": 0}
    for r in ev.itertuples():
        if r.permno not in col:
            drop["no_price"] += 1
            continue
        j, e = col[r.permno], r.e
        o, ce = O.iat[e, j], C.iat[e, j]
        pc = C.iat[e - 1, j] if e > 0 else np.nan
        if np.isnan(o) or np.isnan(ce) or o <= 0:
            drop["no_price"] += 1
            continue
        if not (pc >= MIN_PX):
            drop["below_5"] += 1
            continue
        xmax = min(e + MAXHOLD - 1, len(days) - 1)
        done, dlret, x = False, 0.0, xmax
        if r.permno in dl.index:
            dd = dl.loc[r.permno]
            if days[e] < dd["dlstdt"] <= days[xmax] + pd.Timedelta(days=5):
                seg = C.iloc[e:xmax + 1, j]
                lv = seg[seg.index < dd["dlstdt"]].last_valid_index()
                if lv is not None:
                    x = days.get_loc(lv)
                    done = True
                    if pd.isna(dd["dlret"]):
                        drop["no_dlret"] += 1
                    else:
                        dlret = float(dd["dlret"])
        if not done and np.isnan(C.iat[x, j]):
            lv = C.iloc[e:x + 1, j].last_valid_index()
            x = days.get_loc(lv)
        g = ce / o * np.exp(cum[x + 1, j] - cum[e + 1, j]) * (1 + dlret) - 1
        px_out = C.iat[x, j] * (1 + dlret)
        rows.append({"permno": r.permno, "entry": r.entry, "e": e, "x": x, "held": x - e + 1, "completed": done,
                     "px_in": o, "px_out": px_out, "gross": g})
    tr = pd.DataFrame(rows)
    tr["net"] = tr["gross"] - side_cost(tr["px_in"]) - side_cost(tr["px_out"])
    tr["net2"] = tr["gross"] - side_cost(tr["px_in"], 2) - side_cost(tr["px_out"], 2)
    tr["net25"] = tr["gross"] - 2 * 25e-4
    tr["month"] = tr["entry"].dt.to_period("M").astype(str)

    mc = pd.read_parquet(os.path.join(D, "mcap.parquet"))
    mc["permno"] = mc["permno"].astype(int)
    mc["rank"] = mc.groupby("date")["mv"].rank(ascending=False, method="first")
    top = {d: np.array([col[p] for p in g.loc[g["rank"] <= TOPN, "permno"] if p in col]) for d, g in mc.groupby("date")}
    me = np.array(sorted(top))
    rng = np.random.default_rng(SEED)
    rand = np.zeros((N_RAND, len(tr)))
    for k, r in enumerate(tr.itertuples()):
        mend = me[np.searchsorted(me, np.datetime64(r.entry.to_period("M").to_timestamp() - pd.Timedelta(days=1)), side="right") - 1]
        pool = top[mend]
        o, ce, cx, pc = O.values[r.e, pool], C.values[r.e, pool], C.values[r.x, pool], C.values[r.e - 1, pool]
        ok = ~np.isnan(o) & ~np.isnan(ce) & ~np.isnan(cx) & (pc >= MIN_PX) & (o > 0)
        pool, o, ce, cx = pool[ok], o[ok], ce[ok], cx[ok]
        gr = ce / o * np.exp(cum[r.x + 1, pool] - cum[r.e + 1, pool]) - 1
        nt = gr - side_cost(o) - side_cost(cx)
        rand[:, k] = nt[rng.integers(0, len(nt), size=N_RAND)]
    rmeans = rand.mean(1)

    def boot(v, g, lv):
        s = pd.DataFrame({"v": v, "g": g}).groupby("g")["v"].agg(["sum", "count"])
        S, Nn = s["sum"].values, s["count"].values
        idx = np.random.default_rng(SEED).integers(0, len(S), size=(N_BOOT, len(S)))
        m = S[idx].sum(1) / Nn[idx].sum(1)
        return float(np.quantile(m, (1 - lv) / 2)), float(np.quantile(m, 1 - (1 - lv) / 2)), float(m.std())

    lo, hi, sd = boot(tr["net"].values, tr["month"].values, 0.95)
    lo90, hi90, _ = boot(tr["net"].values, tr["month"].values, 0.90)
    mean = float(tr["net"].mean())
    t = mean / sd
    p = 2 * (1 - 0.5 * (1 + erf(abs(t) / sqrt(2))))
    w, l = tr.loc[tr["net"] > 0, "net"], tr.loc[tr["net"] <= 0, "net"]
    brk = tr[~tr["completed"]]
    subs = {f"{a}-{b}": float(tr.loc[(tr["entry"] >= f"{a}-01-01") & (tr["entry"] <= f"{b}-12-31"), "net"].mean()) for a, b in SUBS}
    res = {"window": WIN, "entries": f"{START}..{END}", "sc_to_t_filings": n_fil, "linked_filings": n_link,
           "events": int(len(ev)), "trades": int(len(tr)), "dropped": drop, "months": int(tr["month"].nunique()),
           "win_rate": float((tr["net"] > 0).mean()), "avg_win": float(w.mean()), "avg_loss": float(l.mean()),
           "profit_factor": float(w.sum() / -l.sum()), "mean_net": mean, "median_net": float(tr["net"].median()),
           "mean_net_2x": float(tr["net2"].mean()), "mean_net_25bp_info": float(tr["net25"].mean()),
           "ci95_month": [lo, hi], "ci90_month": [lo90, hi90], "t": t, "p": p, "bonferroni_p": min(1.0, p * TRIALS),
           "hlz_t3": bool(t >= 3), "random_p50": float(np.quantile(rmeans, 0.5)), "random_p90": float(np.quantile(rmeans, 0.9)),
           "subperiods": subs, "held_median_sessions": float(tr["held"].median()), "completed_share": float(tr["completed"].mean()),
           "completed_mean": float(tr.loc[tr["completed"], "net"].mean()),
           "breaks": {"n": int(len(brk)), "mean": float(brk["net"].mean()) if len(brk) else None,
                      "worst": float(brk["net"].min()) if len(brk) else None},
           "worst_trade": float(tr["net"].min()),
           "annualized_mean_info": float(((1 + tr["net"]) ** (252 / tr["held"]) - 1).clip(upper=10).median())}
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": mean > 0 and lo > 0, "2_beats_random_p90": mean > res["random_p90"],
               "3_pos_at_2x": res["mean_net_2x"] > 0, "4_two_of_three_subs": sum(v > 0 for v in subs.values()) >= 2}
    else:
        chk = {"s1_pos_1x_2x": mean > 0 and res["mean_net_2x"] > 0, "s2_ci90_excl_0": lo90 > 0,
               "s3_beats_random_p90": mean > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    held, pnl = [], []
    for r in tr.sort_values("e").itertuples():
        held = [x for x in held if x >= r.e]
        if len(held) >= 5:
            continue
        held.append(r.x)
        pnl.append((days[r.x], 600.0 * r.net))
    pl = pd.Series([v for _, v in pnl], index=[d for d, _ in pnl]).sort_index().cumsum()
    eq = 3000 + pl
    yrs = (pd.Timestamp(END) - pd.Timestamp(START)).days / 365.25
    res["view_3k"] = {"trades": len(pnl), "usd_per_year": float(pl.iloc[-1] / yrs), "worst_drop_usd": float((eq - eq.cummax()).min())}
    tr.to_parquet(os.path.join(BASE, f"t84_{WIN}_trades.parquet"), index=False)
    json.dump(res, open(os.path.join(BASE, f"t84_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(BASE, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
