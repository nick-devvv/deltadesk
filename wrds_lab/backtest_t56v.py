"""T56: VIX ETN dual signal (Zarattini, Aziz & Mele 2025, strategy 4 as replicated): eVRP + VIX/VIX3M term structure,
VIX-sized, VIXY long / SVXY short-vol. Pre-registration: TradingVault/Research/2026-11-12-t56-t59-prereg.md.
Usage: research | sealed (once, after a pass). Output: data/t56v/."""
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
OUT = os.path.join(DATA, "t56v")
os.makedirs(OUT, exist_ok=True)
A = {"research": ("2011-10-04", "2021-12-31"), "sealed": ("2022-01-03", "2025-12-31")}[WIN]
FEE, VIXY, SVXY, SPY = 0.0005, 12531, 13029, 84398


def load():
    d = pd.read_parquet(os.path.join(DATA, "t51", "dsf.parquet"))
    d["permno"] = d["permno"].astype(int)
    r = {p: d[d["permno"] == p].groupby("date")["ret"].last().astype(float) for p in (VIXY, SVXY, SPY)}
    days = r[SPY].index.sort_values()
    v = pd.read_parquet(os.path.join(DATA, "t51", "vix.parquet")).groupby("date")["vix"].last().astype(float).reindex(days)
    v3 = pd.read_csv(os.path.join(DATA, "t51", "vix3m.csv"))
    v3["DATE"] = pd.to_datetime(v3["DATE"], format="%m/%d/%Y")
    v3 = v3.groupby("DATE")["CLOSE"].last().astype(float).reindex(days)
    ff = pd.read_parquet(os.path.join(DATA, "t51", "ff_daily.parquet")).groupby("date")["rf"].last().astype(float).reindex(days).fillna(0.0)
    return days, r[VIXY].reindex(days), r[SVXY].reindex(days), r[SPY].reindex(days), v, v3, ff


def book(days, rv, rs, spy, vix, vix3m, ff, fee=FEE):
    erv = 100 * np.sqrt(252) * spy.rolling(10).std()
    evrp = vix - erv
    contango = vix < vix3m
    tgt = pd.Series(0.0, index=days)
    tgt[(evrp > 0) & contango] = -vix / 100
    tgt[(evrp < 0) & contango] = -0.5 * vix / 100
    tgt[(evrp < 0) & ~contango & vix3m.notna()] = vix / 100
    tgt[evrp.isna() | vix.isna() | vix3m.isna()] = np.nan
    held, dec = 0.0, []
    for x in tgt.to_numpy():
        if np.isfinite(x) and (np.sign(x) != np.sign(held) or abs(x - held) > 0.02):
            held = x
        dec.append(held)
    E = pd.Series(dec, index=days).shift(2).fillna(0.0)        # decided at close t, held from close t+1
    beta = pd.Series(np.where(days >= pd.Timestamp("2018-02-28"), 0.5, 1.0), index=days)
    wv = E.clip(lower=0.0)
    ws = (-E).clip(lower=0.0) / beta
    tot = wv + ws
    scale = np.where(tot > 1.0, 1.0 / tot.replace(0, 1), 1.0)
    wv, ws = wv * scale, ws * scale
    trade = (wv.diff().abs() + ws.diff().abs()).fillna(0.0)
    pnl = wv * rv.fillna(0.0) + ws * rs.fillna(0.0) - fee * trade
    full = pnl + (1 - wv - ws) * ff
    util = (wv + ws).shift(-1).fillna(0.0)
    return full, pnl, util, E, wv, ws


def stats(r, rf):
    eq = (1 + r).cumprod()
    ex = r - rf
    return {"cagr": float(eq.iloc[-1] ** (252 / len(r)) - 1), "worst_drop": float((eq / eq.cummax() - 1).min()),
            "sharpe": float(ex.mean() / ex.std() * np.sqrt(252)), "final_on_3k": float(3000 * eq.iloc[-1])}


def main():
    days, rv, rs, spy, vix, vix3m, ff = load()
    win = (days >= pd.Timestamp(A[0])) & (days <= pd.Timestamp(A[1]))
    full, pnl, util, E, wv, ws = book(days, rv, rs, spy, vix, vix3m, ff)
    full2 = book(days, rv, rs, spy, vix, vix3m, ff, fee=2 * FEE)[0]
    bills = ff[win]
    res = {"window": f"{days[win][0].date()}..{days[win][-1].date()}", "book": stats(full[win], bills), "book_2x": stats(full2[win], bills),
           "tbills_cagr": float((1 + bills).prod() ** (252 / len(bills)) - 1), "spy": stats(spy[win].fillna(0.0), bills),
           "corr_spy": float(full[win].corr(spy[win])), "share_short_vol": float((E[win] < 0).mean()),
           "share_long_vol": float((E[win] > 0).mean()), "share_flat": float((E[win] == 0).mean()),
           "vix3m_missing_in_window": int(vix3m[win].isna().sum()),
           "by_year": {int(y): round(float((1 + g).prod() - 1), 4) for y, g in full[win].groupby(full[win].index.year)}}
    for nm_, (a, b) in {"feb2018": ("2018-01-26", "2018-03-30"), "mar2020": ("2020-02-14", "2020-04-30")}.items():
        m = (days >= pd.Timestamp(a)) & (days <= pd.Timestamp(b)) & win
        if m.any():
            res[f"stress_{nm_}"] = {"book_return": float((1 + full[m]).prod() - 1), "spy_return": float((1 + spy[m].fillna(0)).prod() - 1)}
    b = res["book"]
    chk = {"1_cagr_gt_tbills": b["cagr"] > res["tbills_cagr"], "2_sharpe_ge_0.30": b["sharpe"] >= 0.30,
           "3_corr_spy_le_0.50": res["corr_spy"] <= 0.50, "4_2x_costs_cagr_gt_tbills": res["book_2x"]["cagr"] > res["tbills_cagr"]}
    if WIN == "sealed":
        chk = {k: v for k, v in chk.items() if k[0] in "12"}
    res["book_checks"], res["book_pass"] = chk, all(chk.values())
    days_p, C, O, RET, dl, ff_p, RAWO = b56.panels()
    dd = days_p[(days_p >= pd.Timestamp(A[0])) & (days_p <= pd.Timestamp(A[1]))]
    rspy, rf = RET[t30.SPY].reindex(dd).fillna(0.0), ff_p.reindex(dd).fillna(0.0)
    acc = {}
    for tag, cm, rate, r2col, ccost, fee in (("base", 1.0, t30.RATE, "r1", 0.0005, FEE), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010, 2 * FEE)):
        _, ip, iu, _, _, _ = book(days, rv, rs, spy, vix, vix3m, ff, fee=fee)
        band = t30.band_daily(cm).reindex(dd).fillna(0.0)
        sp, su, _ = t44.sso_core(days_p, RET, ff_p, ccost)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, dd, C, ff_p, 3, 1000.0), "S": (sp.reindex(dd).fillna(0.0), su.reindex(dd).fillna(0.0)),
              "V": (ip.reindex(dd).fillna(0.0), iu.reindex(dd).fillna(0.0))}
        runs = {"mix": (0, 1, {"S": 0.75, "V": 0.25, "R2": 1.0}), "T44": (0, 1, {"S": 1.0, "R2": 1.0})}
        acc[tag] = {k: t30.account(dd, rspy, rf, band, sl, c, w12, ws_, rate) for k, (c, w12, ws_) in runs.items()}
    a, st = acc["base"], acc["stress_2x"]
    res["account"] = {w: {k: {x: v[x] for x in ("final", "cagr", "worst_drop")} for k, v in acc[w].items()} for w in acc}
    chk_b = {"1_more_dollars_than_T44": bool(a["mix"]["dollars"] > a["T44"]["dollars"]),
             "2_stress_more_dollars": bool(st["mix"]["dollars"] > st["T44"]["dollars"]),
             "3_worst_drop_within_5pts": bool(a["mix"]["worst_drop"] >= a["T44"]["worst_drop"] - 0.05)}
    if WIN == "sealed":
        chk_b = {k: v for k, v in chk_b.items() if not k.startswith("2_")}
    res["account_checks"], res["account_pass"] = chk_b, all(chk_b.values())
    json.dump(res, open(os.path.join(OUT, f"t56_{WIN}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN == "sealed":
        rp = os.path.join(OUT, "t56_research.json")
        r = json.load(open(rp)) if os.path.exists(rp) else {}
        if not r.get("book_pass") or os.path.exists(os.path.join(OUT, "t56_sealed.json")):
            raise SystemExit("sealed runs once, only after the book passes research (account numbers are information)")
    main()
