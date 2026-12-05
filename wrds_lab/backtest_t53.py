"""T53: Zarattini & Antonacci (2024) industry trend following on 31 SPDR sector/industry ETFs (T53a) and in the T44 account
(T53b). Pre-registration: TradingVault/Research/2026-11-12-t53-prereg.md. Usage: research | sealed (once, after passes)"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t44 as t44  # noqa: E402

WIN, t30, b56 = t44.WIN, t44.t30, t44.b56
DATA = os.path.dirname(t44.OUT)
SRC = os.path.join(DATA, "t51")
OUT = os.path.join(DATA, "t53")
os.makedirs(OUT, exist_ok=True)
UNIV = ["XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY", "XLRE", "XLC", "KBE", "KRE", "KIE", "XBI", "XHB", "XME",
        "XOP", "XRT", "XSD", "XPH", "XES", "XAR", "XTL", "XSW", "XHE", "XHS", "XTN", "XITK", "XNTK", "XWEB"]
A = {"research": ("1999-01-04", "2021-12-31"), "sealed": ("2022-01-03", "2025-12-31")}[WIN]
K, TV, CAP, FEE, MARGIN = 2.0, 0.015, 2.0, 0.0005, 0.065


def load():
    nm = pd.read_parquet(os.path.join(SRC, "etf_names.parquet"))
    nm = nm[nm["shrcd"].isin([73, 74]) & nm["ticker"].isin(UNIV)]
    pick = nm.sort_values("namedt").groupby("ticker")["permno"].last().astype(int)
    d = pd.read_parquet(os.path.join(SRC, "dsf.parquet"))
    d["permno"] = d["permno"].astype(int)
    ret = d[d["permno"].isin(pick.values)].pivot_table(index="date", columns="permno", values="ret", aggfunc="last").astype(float)
    ret.columns = [pick.index[list(pick.values).index(c)] for c in ret.columns]
    spy = d[d["permno"] == 84398].set_index("date")["ret"].astype(float)
    ff = pd.read_parquet(os.path.join(SRC, "ff_daily.parquet")).set_index("date")["rf"].astype(float)
    days = spy.index.sort_values()
    return ret.reindex(days), spy.reindex(days), ff.reindex(days).fillna(0.0), days


def book(ret, ff, fee=FEE, margin=MARGIN):
    """Daily book return (incl. T-bills / margin), sleeve pnl excl. T-bills/margin, held weights."""
    days = ret.index
    T, J = ret.shape
    r = ret.to_numpy(float)
    P = np.cumprod(1 + np.nan_to_num(r), axis=0)
    P[np.isnan(r)] = np.nan
    Pd = pd.DataFrame(P, index=days)
    absd = Pd.diff().abs()
    def ema(n): return Pd.ewm(span=n, adjust=False, min_periods=n).mean()
    ku = ema(20) + 1.4 * K * absd.rolling(20).mean()
    kd = ema(40) - 1.4 * K * absd.rolling(40).mean()
    ub = np.fmin(ku.to_numpy(), Pd.rolling(20).max().to_numpy())
    lb = np.fmax(kd.to_numpy(), Pd.rolling(40).min().to_numpy())
    sig14 = pd.DataFrame(r, index=days).rolling(14).std().to_numpy()
    age = (~np.isnan(r)).cumsum(axis=0)
    elig = age >= 40
    held = np.zeros(J, bool)
    stop = np.full(J, np.nan)
    W = np.zeros((T, J))
    for t in range(1, T):
        n = int(elig[t].sum())
        for j in range(J):
            if not elig[t, j] or np.isnan(P[t, j]):
                held[j] = False
                continue
            if held[j]:
                if P[t, j] <= stop[j]:
                    held[j] = False
                elif np.isfinite(lb[t, j]):
                    stop[j] = max(stop[j], lb[t, j])
            elif np.isfinite(ub[t - 1, j]) and P[t, j] >= ub[t - 1, j]:
                held[j] = True
                stop[j] = lb[t, j] if np.isfinite(lb[t, j]) else -np.inf
        if n:
            w = np.where(held & np.isfinite(sig14[t]) & (sig14[t] > 0), (TV / n) / np.where(sig14[t] > 0, sig14[t], 1), 0.0)
            tot = w.sum()
            W[t] = w * (CAP / tot) if tot > CAP else w
    Wd = pd.DataFrame(W, index=days, columns=ret.columns)
    H = Wd.shift(2).fillna(0.0)                                   # decided at close t, held from close t+1
    trade = Wd.diff().abs().sum(axis=1).shift(2).fillna(0.0)
    pnl = (H * ret.fillna(0.0)).sum(axis=1) - fee * trade
    expo = H.sum(axis=1)
    full = pnl + (1 - expo).clip(lower=0) * ff - (expo - 1).clip(lower=0) * margin / 252
    util = expo.shift(-1).fillna(expo.iloc[-1])
    return full, pnl, util, H


def stats(r, rf):
    eq = (1 + r).cumprod()
    yrs = len(r) / 252
    ex = r - rf
    return {"cagr": float(eq.iloc[-1] ** (1 / yrs) - 1), "worst_drop": float((eq / eq.cummax() - 1).min()),
            "sharpe": float(ex.mean() / ex.std() * np.sqrt(252)) if ex.std() > 0 else None, "final_on_3k": float(3000 * eq.iloc[-1])}


def main():
    ret, spy, ff, days_all = load()
    win = (days_all >= pd.Timestamp(A[0])) & (days_all <= pd.Timestamp(A[1]))
    full, pnl, util, H = book(ret, ff)
    full2, _, _, _ = book(ret, ff, fee=2 * FEE)
    fullb, _, _, _ = book(ret, ff, margin=0.0)
    d = days_all[win]
    res = {"window": f"{d[0].date()}..{d[-1].date()}", "T53a": stats(full[win], ff[win]), "T53a_2x_costs": stats(full2[win], ff[win]),
           "T53a_financed_at_tbills_info": stats((fullb + 0)[win], ff[win]), "SPY": stats(spy[win].fillna(0.0), ff[win])}
    ex = H[win].sum(axis=1)
    res["exposure"] = {"mean": float(ex.mean()), "p90": float(ex.quantile(0.9)), "share_days_over_100pct": float((ex > 1).mean())}
    res["corr_with_spy"] = float(full[win].corr(spy[win]))
    res["beta_to_spy"] = float(full[win].cov(spy[win]) / spy[win].var())
    res["by_year"] = {int(y): float((1 + g).prod() - 1) for y, g in full[win].groupby(full[win].index.year)}
    res["spy_by_year"] = {int(y): float((1 + g).prod() - 1) for y, g in spy[win].fillna(0).groupby(spy[win].index.year)}
    a, s = res["T53a"], res["SPY"]
    if WIN == "research":
        chk = {"1_cagr_gt_spy": a["cagr"] > s["cagr"], "2_drop_shallower_than_spy": a["worst_drop"] > s["worst_drop"],
               "3_sharpe_gt_spy": a["sharpe"] > s["sharpe"], "4_cagr_gt_spy_2x_costs": res["T53a_2x_costs"]["cagr"] > s["cagr"]}
    else:
        chk = {"1_cagr_gt_spy": a["cagr"] > s["cagr"], "3_sharpe_gt_spy": a["sharpe"] > s["sharpe"]}
    res["T53a_checks"], res["T53a_pass"] = chk, all(chk.values())
    # T53b: in the T44 account (T30 engine), on the T44 window
    days_p, C, O, RET, dl, ff_p, RAWO = b56.panels()
    dd = days_p[(days_p >= pd.Timestamp(t44.START)) & (days_p <= pd.Timestamp(t44.END))]
    rspy, rf = RET[t30.SPY].reindex(dd).fillna(0.0), ff_p.reindex(dd).fillna(0.0)
    out = {}
    for tag, cm, rate, r2col, ccost, fee in (("base", 1.0, t30.RATE, "r1", 0.0005, FEE), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010, 2 * FEE)):
        _, ip, iu, _ = book(ret, ff, fee=fee)
        band = t30.band_daily(cm).reindex(dd).fillna(0.0)
        sp, su, _ = t44.sso_core(days_p, RET, ff_p, ccost)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, dd, C, ff_p, 3, 1000.0), "S": (sp.reindex(dd).fillna(0.0), su.reindex(dd).fillna(0.0)),
              "I": (ip.reindex(dd).fillna(0.0), iu.reindex(dd).fillna(0.0))}
        runs = {"T53b": (0, 1, {"S": 0.5, "I": 0.5, "R2": 1.0}), "T44": (0, 1, {"S": 1.0, "R2": 1.0})}
        out[tag] = {k: t30.account(dd, rspy, rf, band, sl, c, w12, ws, rate) for k, (c, w12, ws) in runs.items()}
    b, st = out["base"], out["stress_2x"]
    res["T53b"] = {w: {k: {x: v[x] for x in ("final", "cagr", "worst_drop", "margin_interest_paid")} for k, v in out[w].items()} for w in out}
    chk_b = {"1_more_dollars_than_T44": b["T53b"]["dollars"] > b["T44"]["dollars"],
             "2_stress_more_dollars": st["T53b"]["dollars"] > st["T44"]["dollars"],
             "3_worst_drop_within_5pts": b["T53b"]["worst_drop"] >= b["T44"]["worst_drop"] - 0.05}
    if WIN == "sealed":
        chk_b = {k: v for k, v in chk_b.items() if not k.startswith("2_")}
    res["T53b_checks"], res["T53b_pass"] = chk_b, all(chk_b.values())
    res["T53b_corr_core_vs_book_info"] = float(sp.reindex(dd).corr(ip.reindex(dd)))
    json.dump(res, open(os.path.join(OUT, f"t53_{WIN}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN == "sealed":
        rp = os.path.join(OUT, "t53_research.json")
        r = json.load(open(rp)) if os.path.exists(rp) else {}
        if not (r.get("T53a_pass") and r.get("T53b_pass")) or os.path.exists(os.path.join(OUT, "t53_sealed.json")):
            raise SystemExit("sealed runs once, only after T53a and T53b pass research")
    main()
