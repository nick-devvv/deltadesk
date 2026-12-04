"""T15: earnings announcement premium, S&P 500 shares. T15a long only; T15b long the stock, short the same dollars of SPY.

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t14-t16-prereg.md
  Predicted date = the same fiscal quarter's announcement one year earlier + 364 days (nearest trading day).
  Entry = the close 5 trading days before the predicted date (skipped if the reaction day is on/before the entry day).
  Exit = the close of the reaction day (I01 'react'), or entry + 10 trading days if no announcement by then.
  Universe = S&P 500 members on the entry day. Total returns (CRSP ret), delisting returns. 10 bp per side per leg.
Data: ~/trading/data/i01 (I/B/E/S events + reaction days), ~/trading/data/t56 (CRSP S&P 500 daily, membership, T-bills).
Usage: python3 backtest_t15.py
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("T56_DATA", "t56")
import backtest_t56 as b56  # noqa: E402

D56 = b56.D
DI = D56.replace("/t56", "/i01")
R = D56.replace("/t56", "/t15") + "/results"
os.makedirs(R, exist_ok=True)
START, END = b56.EVAL_START, b56.EVAL_END
SUBS = b56.SUBS
COST, LEAD, MAXHOLD, SPY = 0.001, 5, 10, 84398


def build(days, C, RET, dl):
    ev = pd.read_parquet(os.path.join(DI, "events.parquet"))
    rx = pd.read_parquet(os.path.join(DI, "event_dates.parquet"))[["permno", "anndats", "react"]]
    ev = ev.dropna(subset=["permno", "pends", "anndats"]).copy()
    ev["permno"] = ev["permno"].astype(int)
    ev = ev.merge(rx.assign(permno=rx["permno"].astype(int)), on=["permno", "anndats"], how="left").drop_duplicates(["permno", "anndats"])
    sp0 = pd.read_parquet(os.path.join(D56, "sp500.parquet"))
    ev = ev[ev["permno"].isin(set(sp0["permno"].astype(int)))]          # only firms ever in the S&P 500 (memory)
    ev["pends"] = pd.to_datetime(ev["pends"])
    ev = ev.sort_values(["permno", "pends"])
    # prior-year same fiscal quarter: the event whose period end is closest to 365 days earlier (within 350-380 days)
    prev = ev[["permno", "pends", "anndats"]].rename(columns={"pends": "p_pends", "anndats": "p_ann"}).sort_values("p_pends")
    ev["target"] = ev["pends"] - pd.Timedelta(days=365)
    m = pd.merge_asof(ev.sort_values("target"), prev, left_on="target", right_on="p_pends", by="permno",
                      direction="nearest", tolerance=pd.Timedelta(days=15)).dropna(subset=["p_pends"])
    lag = (m["pends"] - m["p_pends"]).dt.days
    m = m[(lag >= 350) & (lag <= 380)].drop_duplicates(["permno", "anndats"])
    m["pred"] = m["p_ann"] + pd.Timedelta(days=364)
    pos_pred = np.clip(days.searchsorted(m["pred"].to_numpy()), 0, len(days) - 1)   # nearest trading day on/after
    m["i_pred"] = pos_pred
    m["i_entry"] = m["i_pred"] - LEAD
    m["i_react"] = days.searchsorted(pd.to_datetime(m["react"]).fillna(m["anndats"]).to_numpy())
    m = m[(m["i_entry"] >= 0) & (m["i_react"] > m["i_entry"])]
    m["i_exit"] = np.minimum(m["i_react"], m["i_entry"] + MAXHOLD)
    m = m[m["i_exit"] < len(days)]
    m["entry"] = days[m["i_entry"].to_numpy()]
    m["exit"] = days[m["i_exit"].to_numpy()]
    m = m[(m["entry"] >= START) & (m["entry"] <= END) & (m["exit"] <= END)]
    # S&P 500 membership on the entry day
    sp = b56.f64(pd.read_parquet(os.path.join(D56, "sp500.parquet")))
    sp["permno"] = sp["permno"].astype(int)
    mm = m.merge(sp, on="permno")
    mm = mm[(mm["entry"] >= mm["start"]) & (mm["entry"] <= mm["ending"])].drop_duplicates(["permno", "anndats"])
    mm = mm[mm["permno"].isin(C.columns)]
    return mm[["permno", "ticker", "anndats", "react", "pred", "entry", "exit", "i_entry", "i_exit", "i_react"]].reset_index(drop=True)


def main():
    days, C, O, RET, dl, ff, RAWO = b56.panels()
    tr = build(days, C, RET, dl)
    col = {p: i for i, p in enumerate(C.columns)}
    Rv = np.nan_to_num(RET.to_numpy(), nan=0.0)
    CL = np.vstack([np.zeros((1, Rv.shape[1])), np.cumsum(np.log1p(Rv), axis=0)])   # CL[i] = log growth through day i-1
    Cv = C.to_numpy()
    spc = col[SPY] if SPY in col else None
    dlmap = {int(r.permno): (pd.Timestamp(r.dlstdt), float(r.dlret)) for r in dl.itertuples()}

    def grow(c, i0, i1):                       # total return from the close of day i0 to the close of day i1
        return np.exp(CL[i1 + 1, c] - CL[i0 + 1, c]) - 1

    rets, spy_r, keep = [], [], []
    for k, t in enumerate(tr.itertuples()):
        c = col[t.permno]
        if np.isnan(Cv[t.i_entry, c]):
            continue
        g = grow(c, t.i_entry, t.i_exit)
        if t.permno in dlmap and t.entry < dlmap[t.permno][0] <= t.exit:
            g = (1 + g) * (1 + dlmap[t.permno][1]) - 1
        rets.append(g)
        spy_r.append(grow(spc, t.i_entry, t.i_exit) if spc is not None else np.nan)
        keep.append(k)
    tr = tr.iloc[keep].reset_index(drop=True)
    tr["gross"], tr["spy"] = rets, spy_r
    tr["hold"] = tr["i_exit"] - tr["i_entry"]
    variants = {"T15a_long": (tr["gross"] - 2 * COST, tr["gross"] - 4 * COST),
                "T15b_hedged": (tr["gross"] - tr["spy"] - 4 * COST, tr["gross"] - tr["spy"] - 8 * COST)}
    # random-entry baseline: same stock and hold, random S&P-member days outside +-10 trading days of its announcements
    sp = b56.f64(pd.read_parquet(os.path.join(D56, "sp500.parquet")))
    sp["permno"] = sp["permno"].astype(int)
    ann_idx = tr.groupby("permno")["i_exit"].apply(lambda s: set(np.concatenate([np.arange(i - 10, i + 11) for i in s])))
    win = np.where((days >= START) & (days <= END))[0]
    elig = {}
    for p in tr["permno"].unique():
        mem = np.zeros(len(days), dtype=bool)
        for r_ in sp[sp["permno"] == p].itertuples():
            mem |= (days >= r_.start) & (days <= r_.ending)
        ok = mem[win] & ~np.isnan(Cv[win, col[p]])
        cand = win[ok]
        bad = ann_idx.get(p, set())
        elig[p] = np.array([i for i in cand if i not in bad and i + MAXHOLD < len(days)])
    rng = np.random.default_rng(15)
    groups = {p: g["hold"].to_numpy() for p, g in tr.groupby("permno")}
    rand = {"T15a_long": [], "T15b_hedged": []}
    for _ in range(200):
        ga, gb = [], []
        for p, h in groups.items():
            e = elig[p]
            if not len(e):
                continue
            i0 = e[rng.integers(0, len(e), size=len(h))]
            c = col[p]
            g = np.exp(CL[i0 + h + 1, c] - CL[i0 + 1, c]) - 1
            gs = np.exp(CL[i0 + h + 1, spc] - CL[i0 + 1, spc]) - 1
            ga.append(g - 2 * COST)
            gb.append(g - gs - 4 * COST)
        rand["T15a_long"].append(float(np.nanmean(np.concatenate(ga))))
        rand["T15b_hedged"].append(float(np.nanmean(np.concatenate(gb))))
    res = {"trades": int(len(tr)), "window": f"{tr['entry'].min().date()}..{tr['exit'].max().date()}",
           "avg_hold_days": float(tr["hold"].mean()), "share_time_stop": float((tr["i_exit"] < tr["i_react"]).mean())}
    wk = tr["entry"].dt.to_period("W").astype(str)
    yrs = tr["entry"].dt.year
    for name, (x1, x2) in variants.items():
        g = pd.DataFrame({"x": x1.to_numpy(), "w": wk}).groupby("w")["x"].agg(["sum", "count"])
        idx = np.random.default_rng(2).integers(0, len(g), size=(2000, len(g)))
        bm = g["sum"].to_numpy()[idx].sum(1) / g["count"].to_numpy()[idx].sum(1)
        ci = [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]
        subs, pos = {}, 0
        for y0, y1 in SUBS:
            m = (yrs >= y0) & (yrs <= y1)
            v = float(x1[m].mean())
            subs[f"{y0}-{y1}"] = round(v * 100, 3)
            pos += int(v > 0)
        x = x1.to_numpy()
        p90 = float(np.percentile(rand[name], 90))
        res[name] = {"mean_pct_1x": float(x.mean() * 100), "mean_pct_2x": float(x2.mean() * 100), "ci90_pct": [v * 100 for v in ci],
                     "win_rate": float((x > 0).mean()), "avg_win_pct": float(x[x > 0].mean() * 100), "avg_loss_pct": float(x[x <= 0].mean() * 100),
                     "pf": float(x[x > 0].sum() / -x[x < 0].sum()), "subperiods_pct": subs, "random_p90_pct": p90 * 100,
                     "random_median_pct": float(np.median(rand[name]) * 100),
                     "by_year_pct": {int(y): round(float(v) * 100, 3) for y, v in x1.groupby(yrs).mean().items()},
                     "checks": {"1_mean_pos_ci_excl_0": bool(x.mean() > 0 and ci[0] > 0), "2_pos_4_of_5": bool(pos >= 4),
                                "subperiods_pos": f"{pos}/5", "3_beats_random_p90": bool(x.mean() > p90),
                                "4_pos_at_2x_cost": bool(x2.mean() > 0)}}
    tr.assign(r_a=variants["T15a_long"][0], r_b=variants["T15b_hedged"][0]).to_parquet(os.path.join(R, "t15_trades.parquet"), index=False)
    try:                                       # portfolio view (information): $3k, $600 positions, max 5 open, T-bills on cash
        pv = tr.assign(entry_px=[Cv[i, col[p]] for i, p in zip(tr["i_entry"], tr["permno"])], r1=variants["T15a_long"][0])
        pv[["permno", "entry", "exit", "entry_px", "r1"]].to_parquet(os.path.join(b56.R_DIR, "t6_T15A.parquet"), index=False)
        port, r15 = b56.t6_portfolio("T15A", days, C, O, ff, slots=5, alloc=600.0)
        res["portfolio_5x600_long"] = port
        _, r6 = b56.t6_portfolio("R2", days, C, O, ff)
        x = pd.DataFrame({"t6": r6 - ff.reindex(r6.index).fillna(0), "t15a": r15 - ff.reindex(r15.index).fillna(0)}).dropna()
        w = 1 / x.std()
        b = (x * w).sum(axis=1) / w.sum()
        res["desk_info"] = {"corr_t6r2": float(x.corr().iloc[0, 1]), "t6_alone": float(x["t6"].mean() / x["t6"].std() * np.sqrt(252)),
                            "blend_t6_t15a": float(b.mean() / b.std() * np.sqrt(252))}
    except Exception as e:  # noqa: BLE001
        res["portfolio_error"] = f"{type(e).__name__}: {e}"
    with open(os.path.join(R, "t15_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
