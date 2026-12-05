"""T10: option-implied direction (IV spread) on S&P 500 members, shares, monthly. Research window 1997-2021.

Pre-registration (approved 2026-11-10): TradingVault/Research/2026-11-10-t9-t11-prereg.md (incl. the implementation
details fixed before any T10 data was opened).
  Signal  at each month-end close m: IV spread = 30-day call IV (delta +50) - 30-day put IV (delta -50), OptionMetrics
          vsurfd; secid -> permno via opcrsphist (score 1, dated on m); universe = S&P 500 members on m with both IVs
          and a CRSP close on m.
  T10a    top 30 by IV spread, equal weight.   T10b  same, among names with close > SMA(200) on m.
  Timing  enter at the next trading day's open, exit at the open of the first trading day after the next month-end
          (last month: that month-end's close). Total return in between (CRSP ret), adjusted open/close at the ends,
          delisting return if delisted during the hold.
  Costs   20 bp x |weight change| per side (50 bp for check 4). Benchmark: equal weight of the same universe, same
          timing, no cost. Sharpe on monthly excess returns over T-bills, x sqrt(12).
  Checks  1. Sharpe > benchmark and the 90% bootstrap CI (12-month blocks) of the difference excludes 0.
          2. Beats the benchmark's Sharpe in >= 4 of 5 sub-periods.  3. Beats the 90th percentile of 200 random 30-stock
          books (same universe each month, same cost).  4. Still beats the benchmark at 50 bp.
Data: ~/trading/data/t10 (vsurf_YYYY, opcrsp, sp500) + ~/trading/data/t56 (CRSP daily for every S&P 500 member).
Usage: python3 backtest_t10.py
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
D10 = D56.replace("/t56", "/t10")
R10 = os.path.join(D10, "results")
os.makedirs(R10, exist_ok=True)
START, END = pd.Timestamp("1997-01-01"), pd.Timestamp("2021-12-31")
SUBS = b56.SUBS
N_PICK, N_RAND = 30, 200


def load_ivs():
    parts = []
    for y in range(1996, 2022):
        p = os.path.join(D10, f"vsurf_{y}.parquet")
        if os.path.exists(p):
            parts.append(b56.f64(pd.read_parquet(p)))
    v = pd.concat(parts, ignore_index=True)
    v["secid"] = v["secid"].astype(int)
    v["delta"] = v["delta"].astype(int)
    c = v[(v["delta"] == 50) & (v["cp_flag"] == "C")][["secid", "date", "impl_volatility"]].rename(columns={"impl_volatility": "ivc"})
    p = v[(v["delta"] == -50) & (v["cp_flag"] == "P")][["secid", "date", "impl_volatility"]].rename(columns={"impl_volatility": "ivp"})
    x = c.merge(p, on=["secid", "date"]).dropna()
    x["ivs"] = x["ivc"] - x["ivp"]
    x["date"] = pd.to_datetime(x["date"])
    return x


def link(x):
    lk = b56.f64(pd.read_parquet(os.path.join(D10, "opcrsp.parquet")))
    lk = lk[lk["score"] == 1]
    lk["secid"], lk["permno"] = lk["secid"].astype(int), lk["permno"].astype(int)
    lk["edate"] = pd.to_datetime(lk["edate"]).fillna(pd.Timestamp("2099-12-31"))
    lk["sdate"] = pd.to_datetime(lk["sdate"])
    m = x.merge(lk[["secid", "permno", "sdate", "edate"]], on="secid")
    m = m[(m["date"] >= m["sdate"]) & (m["date"] <= m["edate"])]
    return m.drop_duplicates(["date", "permno"])[["date", "permno", "ivs"]]


def sharpe(r, rf):
    ex = np.asarray(r) - np.asarray(rf)
    return float(ex.mean() / ex.std(ddof=1) * np.sqrt(12)) if len(ex) > 2 and ex.std() > 0 else float("nan")


def block_ci(a, b, rf, block=12, n=2000, seed=5):
    a, b, rf = map(np.asarray, (a, b, rf))
    T = len(a)
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(T / block))
    out = []
    for _ in range(n):
        st = rng.integers(0, T - block + 1, size=nb)
        ix = np.concatenate([np.arange(s, s + block) for s in st])[:T]
        out.append(sharpe(a[ix], rf[ix]) - sharpe(b[ix], rf[ix]))
    return [float(np.percentile(out, 5)), float(np.percentile(out, 95))]


def main():
    days, C, O, RET, dl, ff, RAWO = b56.panels()
    perm_col = {p: i for i, p in enumerate(C.columns)}
    Cv, Ov = C.to_numpy(), O.to_numpy()
    CL = np.cumsum(np.log1p(np.nan_to_num(RET.to_numpy(), nan=0.0)), axis=0)
    SMA = C.rolling(200).mean().to_numpy()
    rfv = ff.to_numpy()
    dlmap = {int(r.permno): (pd.Timestamp(r.dlstdt), float(r.dlret)) for r in dl.itertuples()}
    sp = b56.f64(pd.read_parquet(os.path.join(D10, "sp500.parquet")))
    sp["permno"] = sp["permno"].astype(int)
    ivs = link(load_ivs())
    me = pd.Series(days, index=days).groupby([days.year, days.month]).max().to_numpy()
    me = pd.DatetimeIndex(me)
    rows, stats = [], {"no_open_entry": 0, "dropped_no_close": 0}
    picks = {"T10a": [], "T10b": []}
    for k in range(len(me) - 1):
        m, m2 = me[k], me[k + 1]
        if m < pd.Timestamp("1996-12-01") or m2 > END:
            continue
        im, im2 = days.get_loc(m), days.get_loc(m2)
        ie = im + 1
        ix = im2 + 1 if im2 + 1 < len(days) else None
        mem = sp[(sp["start"] <= m) & (sp["ending"] >= m)]["permno"]
        u = ivs[(ivs["date"] == m) & ivs["permno"].isin(set(mem))]
        u = u[u["permno"].isin(perm_col)]
        rets, keep = [], []
        for p, s in zip(u["permno"].to_numpy(), u["ivs"].to_numpy()):
            c = perm_col[p]
            if np.isnan(Cv[im, c]) or np.isnan(Cv[ie, c]):
                stats["dropped_no_close"] += 1
                continue
            if np.isnan(Ov[ie, c]) or Ov[ie, c] <= 0:
                first = 1.0
                stats["no_open_entry"] += 1
            else:
                first = Cv[ie, c] / Ov[ie, c]
            last = im2 if ix is None else ix - 1
            mid = np.exp(CL[last, c] - CL[ie, c])
            ov = 1.0
            if ix is not None and not np.isnan(Ov[ix, c]) and not np.isnan(Cv[ix - 1, c]) and Cv[ix - 1, c] > 0:
                ov = Ov[ix, c] / Cv[ix - 1, c]
            dlf = 1.0
            if p in dlmap:
                dd, dr = dlmap[p]
                hi = days[ix] if ix is not None else m2
                if days[ie] < dd <= hi:
                    dlf = 1.0 + dr
                    ov = 1.0
            rets.append(first * mid * ov * dlf - 1.0)
            keep.append((p, s, Cv[im, c] > SMA[im, c] if not np.isnan(SMA[im, c]) else False))
        if len(keep) < N_PICK + 10:
            continue
        r = np.array(rets)
        kp = pd.DataFrame(keep, columns=["permno", "ivs", "trend"])
        kp["r"] = r
        a = kp.nlargest(N_PICK, "ivs")
        bset = kp[kp["trend"]].nlargest(N_PICK, "ivs")
        end_i = (ix - 1) if ix is not None else im2
        rf = float(np.prod(1 + rfv[ie:end_i + 1]) - 1)
        rows.append({"m": m, "rf": rf, "bench": float(kp["r"].mean()), "n_univ": len(kp),
                     "T10a": float(a["r"].mean()), "T10b": float(bset["r"].mean()) if len(bset) else np.nan,
                     "n_b": len(bset)})
        picks["T10a"].append(set(a["permno"]))
        picks["T10b"].append(set(bset["permno"]))
        stats.setdefault("univ", []).append(kp[["permno", "r"]].to_numpy())
    df = pd.DataFrame(rows).set_index("m")
    univ = stats.pop("univ")

    def turnover(sets):
        out, prev = [], set()
        for s in sets:
            n = max(1, len(s))
            if not prev:
                out.append(1.0)
            else:
                w_old = {p: 1 / len(prev) for p in prev}
                w_new = {p: 1 / n for p in s}
                out.append(sum(abs(w_new.get(p, 0) - w_old.get(p, 0)) for p in set(w_new) | set(w_old)))
            prev = s
        return np.array(out)

    res = {"months": len(df), "stats": stats, "universe_avg": float(df["n_univ"].mean())}
    bench_sh = sharpe(df["bench"], df["rf"])
    res["benchmark"] = {"sharpe": bench_sh, "mean_month": float(df["bench"].mean())}
    rng = np.random.default_rng(11)
    rand_sh = []
    for _ in range(N_RAND):
        sets, rr = [], []
        for arr in univ:
            ix_ = rng.choice(len(arr), size=N_PICK, replace=False)
            sets.append(set(arr[ix_, 0].astype(int)))
            rr.append(arr[ix_, 1].mean())
        rr = np.array(rr) - 0.002 * turnover(sets)
        rand_sh.append(sharpe(rr, df["rf"]))
    res["random_p90"] = float(np.nanpercentile(rand_sh, 90))
    for name in ("T10a", "T10b"):
        to = turnover(picks[name])
        g = df[name].fillna(0.0)
        r20, r50 = g - 0.002 * to, g - 0.005 * to
        sh20, sh50 = sharpe(r20, df["rf"]), sharpe(r50, df["rf"])
        ci = block_ci(r20.to_numpy(), df["bench"].to_numpy(), df["rf"].to_numpy())
        subs, won = {}, 0
        for y0, y1 in SUBS:
            mk = (df.index.year >= y0) & (df.index.year <= y1)
            a_, b_ = sharpe(r20[mk], df["rf"][mk]), sharpe(df["bench"][mk], df["rf"][mk])
            subs[f"{y0}-{y1}"] = {"strategy": a_, "bench": b_}
            won += int(a_ > b_)
        eq = (1 + r20).cumprod()
        res[name] = {"sharpe_20bp": sh20, "sharpe_50bp": sh50, "mean_month_20bp": float(r20.mean()),
                     "cagr": float(eq.iloc[-1] ** (12 / len(eq)) - 1), "max_dd": float((eq / eq.cummax() - 1).min()),
                     "avg_turnover": float(to.mean()), "sharpe_diff_ci90": ci, "subperiods": subs,
                     "checks": {"1_sharpe_gt_bench_ci_excl_0": sh20 > bench_sh and ci[0] > 0,
                                "2_beats_bench_4_of_5": won >= 4, "subperiods_won": f"{won}/5",
                                "3_beats_random_p90": sh20 > res["random_p90"],
                                "4_beats_bench_at_50bp": sh50 > bench_sh}}
        if name == "T10b":
            res[name]["avg_names"] = float(df["n_b"].mean())
        df[f"{name}_net"] = r20
    # information: correlation with the T6 R2 ETF portfolio (monthly) and an equal-risk blend
    try:
        _, r6 = b56.t6_portfolio("R2", days, C, O, ff)
        r6m = (1 + r6).groupby([r6.index.year, r6.index.month]).prod() - 1
        idx = [(d.year, d.month + 1) if d.month < 12 else (d.year + 1, 1) for d in df.index]
        hold = pd.Series([r6m.get(i, np.nan) for i in idx], index=df.index)
        res["corr_with_t6r2"] = {n: float(np.corrcoef(df[f"{n}_net"][hold.notna()], hold.dropna())[0, 1]) for n in ("T10a", "T10b")}
        for n in ("T10a", "T10b"):
            x = pd.DataFrame({"a": df[f"{n}_net"] - df["rf"], "b": hold - df["rf"]}).dropna()
            w = 1 / x.std()
            bl = (x * w).sum(axis=1) / w.sum()
            res.setdefault("blend_equal_risk_sharpe", {})[f"T6R2+{n}"] = float(bl.mean() / bl.std() * np.sqrt(12))
        res["t6r2_monthly_sharpe"] = sharpe(hold.dropna(), df["rf"][hold.notna()])
    except Exception as exc:  # noqa: BLE001
        res["corr_with_t6r2"] = f"{type(exc).__name__}: {exc}"
    df.to_parquet(os.path.join(R10, "t10_monthly.parquet"))
    with open(os.path.join(R10, "t10_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda o: o.item() if hasattr(o, 'item') else str(o))
    print(json.dumps(res, indent=1, default=lambda o: o.item() if hasattr(o, 'item') else str(o))[:6000])


if __name__ == "__main__":
    main()
