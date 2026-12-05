"""T58 9Sig (TQQQ vs AGG, quarterly) and T59 Vote-of-K (QLD or ZROZ, monthly) vs the T44 SSO-trend core alone.
Pre-registration: TradingVault/Research/2026-11-12-t56-t59-prereg.md. Usage: research | sealed (once each, after a pass)"""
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
OUT = os.path.join(DATA, "t58")
os.makedirs(OUT, exist_ok=True)
FEE = 0.0005
W58 = {"research": ("2000-01-03", "2021-12-31"), "sealed": ("2022-01-03", "2025-12-31")}[WIN]
W59 = {"research": ("2003-09-10", "2021-12-31"), "sealed": ("2022-01-03", "2025-12-31")}[WIN]


def etf_rets(tickers):
    nm = pd.read_parquet(os.path.join(DATA, "t51", "etf_names.parquet"))
    nm = nm[nm["shrcd"].isin([73, 74]) & nm["ticker"].isin(tickers)]
    pick = nm.sort_values("namedt").groupby("ticker")["permno"].last().astype(int)
    d = pd.read_parquet(os.path.join(DATA, "t51", "dsf.parquet"))
    d["permno"] = d["permno"].astype(int)
    out = {}
    for t, p in pick.items():
        out[t] = d[d["permno"] == p].set_index("date")["ret"].astype(float)
    return out


def summ(r):
    eq = (1 + r).cumprod()
    yrs = len(r) / 252
    return {"final_on_3k": round(3000 * float(eq.iloc[-1]), 2), "cagr": round(float(eq.iloc[-1] ** (1 / yrs) - 1), 4),
            "worst_drop": round(float((eq / eq.cummax() - 1).min()), 4)}


def core44(days_all, RET, ff, days):
    sp, su, _ = t44.sso_core(days_all, RET, ff, 0.0005)
    return (sp + (1 - su.shift(1).fillna(1)) * ff).reindex(days).fillna(0.0)


def nine_sig(days, tq, agg, fee):
    bT, bA = 0.65 * 3000, 0.35 * 3000
    last = bT
    q_end = pd.Series(days, index=days).groupby([days.year, days.quarter]).transform("max") == days
    trade_day = pd.Series(q_end.values, index=days).shift(1).fillna(False).values      # session after quarter-end
    eq, trades = [], 0
    for i, d in enumerate(days):
        bT *= 1 + tq.get(d, 0.0)
        bA *= 1 + agg.get(d, 0.0)
        if trade_day[i] and i > 0:
            tgt = last * 1.09
            diff = bT - tgt
            if diff > 0:
                bT -= diff
                bA += diff * (1 - fee)
            elif diff < 0:
                x = min(-diff, bA)
                bA -= x
                bT += x * (1 - fee)
            last = bT
            trades += 1
        eq.append(bT + bA)
    eq = pd.Series(eq, index=days)
    return eq.pct_change().fillna(eq.iloc[0] / 3000 - 1), trades


def vote_k(days_all, C, RET, ff, qld, zroz, days, fee, tier1=False):
    q = C[b56.etf_permnos()["QQQ"]].astype(float)
    qr = RET[b56.etf_permnos()["QQQ"]].astype(float)
    if tier1:
        on = q > q.rolling(200).mean()
    else:
        a = q > 1.05 * q.rolling(250).mean()
        b = q > 1.05 * q.rolling(100).mean()
        c = qr.rolling(21).std() * np.sqrt(252) < 0.40
        ar = qr.rolling(30).apply(lambda x: np.corrcoef(x[1:], x[:-1])[0, 1] * np.std(x[1:]) / np.std(x[:-1]) if np.std(x[:-1]) > 0 else 0.0, raw=True)
        d = ar > 0
        on = (a.astype(int) + b.astype(int) + c.astype(int) + d.astype(int)) >= 2
    me = pd.Series(days_all, index=days_all).groupby([days_all.year, days_all.month]).transform("max") == days_all
    st = on.where(me).ffill().fillna(True).astype(float)
    pos = st.shift(2).fillna(1.0)                    # decided at month-end close t, held from close t+1
    sw = pos.diff().abs().fillna(0.0)
    r = pos * qld.reindex(days_all).fillna(0.0) + (1 - pos) * zroz.reindex(days_all).fillna(0.0) - sw * 2 * fee
    return r.reindex(days).fillna(0.0), int(sw.reindex(days).sum())


def main():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    e = etf_rets(["TQQQ", "AGG", "QLD", "ZROZ", "TLT"])
    qret = RET[b56.etf_permnos()["QQQ"]].astype(float).fillna(0.0)
    res = {}
    # T58
    days = days_all[(days_all >= pd.Timestamp(W58[0])) & (days_all <= pd.Timestamp(W58[1]))]
    tq_real = e["TQQQ"].reindex(days_all)
    synth = 3 * qret - 2 * ff - 0.0095 / 252
    tq = tq_real.where(tq_real.notna(), synth)
    tq_s = tq_real.where(tq_real.notna(), synth - 0.013 / 252)
    agg = e["AGG"].reindex(days_all)
    agg = agg.where(agg.notna(), ff)
    r58, n58 = nine_sig(days, tq.reindex(days).to_dict(), agg.reindex(days).to_dict(), FEE)
    r58s, _ = nine_sig(days, tq_s.reindex(days).to_dict(), agg.reindex(days).to_dict(), 2 * FEE)
    c44 = core44(days_all, RET, ff, days)
    spy = RET[t30.SPY].reindex(days).fillna(0.0)
    sub = (days >= "2000-01-01") & (days <= "2009-12-31")
    res["T58"] = {"window": f"{days[0].date()}..{days[-1].date()}", "nine_sig": summ(r58), "nine_sig_stress": summ(r58s),
                  "T44_core_alone": summ(c44), "SPY": summ(spy), "rebalances": n58,
                  "real_tqqq_share": float(tq_real.reindex(days).notna().mean())}
    if sub.any():
        res["T58"]["nine_sig_2000_2009"] = summ(r58[sub])
        res["T58"]["T44_core_2000_2009"] = summ(c44[sub])
    a, b = res["T58"]["nine_sig"], res["T58"]["T44_core_alone"]
    chk = {"1_more_dollars_than_T44_core": a["final_on_3k"] > b["final_on_3k"], "2_drop_within_5pts": a["worst_drop"] >= b["worst_drop"] - 0.05}
    if WIN == "research":
        chk["3_2000_2009_cagr_gt0"] = res["T58"]["nine_sig_2000_2009"]["cagr"] > 0
    res["T58"]["checks"], res["T58"]["pass"] = chk, all(chk.values())
    # T59
    days = days_all[(days_all >= pd.Timestamp(W59[0])) & (days_all <= pd.Timestamp(W59[1]))]
    ql = e["QLD"].reindex(days_all)
    ql = ql.where(ql.notna(), 2 * qret - ff - 0.0095 / 252)
    zr = e["ZROZ"].reindex(days_all)
    tl = e["TLT"].reindex(days_all)
    zmod = 1.6 * tl - 0.6 * ff
    zr_full = zr.where(zr.notna(), zmod)
    r59, n59 = vote_k(days_all, C, RET, ff, ql, zr_full, days, FEE)
    r59s, _ = vote_k(days_all, C, RET, ff, ql, zr_full, days, 2 * FEE)
    r59t, n59t = vote_k(days_all, C, RET, ff, ql, zr_full, days, FEE, tier1=True)
    c44 = core44(days_all, RET, ff, days)
    res["T59"] = {"window": f"{days[0].date()}..{days[-1].date()}", "vote_k": summ(r59), "vote_k_2x_costs": summ(r59s),
                  "tier1_info": summ(r59t), "T44_core_alone": summ(c44), "SPY": summ(RET[t30.SPY].reindex(days).fillna(0.0)),
                  "switches": n59, "tier1_switches": n59t, "real_zroz_share": float(zr.reindex(days).notna().mean()),
                  "by_year": {int(y): round(float((1 + g).prod() - 1), 4) for y, g in r59.groupby(r59.index.year)}}
    a, b = res["T59"]["vote_k"], res["T59"]["T44_core_alone"]
    chk = {"1_more_dollars_than_T44_core": a["final_on_3k"] > b["final_on_3k"], "2_drop_within_5pts": a["worst_drop"] >= b["worst_drop"] - 0.05}
    if WIN == "research":
        chk["3_2x_costs_more_dollars"] = res["T59"]["vote_k_2x_costs"]["final_on_3k"] > b["final_on_3k"]
    res["T59"]["checks"], res["T59"]["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t58_t59_{WIN}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN == "sealed":
        rp = os.path.join(OUT, "t58_t59_research.json")
        r = json.load(open(rp)) if os.path.exists(rp) else {}
        if not (r.get("T58", {}).get("pass") or r.get("T59", {}).get("pass")) or os.path.exists(os.path.join(OUT, "t58_t59_sealed.json")):
            raise SystemExit("sealed runs once, only after a research pass")
    main()
