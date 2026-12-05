"""The 4 paper rules on a real $3,000 account: daily dollar P/L of each rule at the desk's own sizing, worst days.

Reads saved backtest outputs only (no WRDS connection, no new data):
  nbs_spy_ls   T12a daily return series (data/t30/t12a_{research,sealed}_1.0.parquet), x $3,000 notional
  etf10_rsi2   T6 R2 trades (data/t56|t6_sealed/results/t6_R2.parquet), 3 slots x $1,000, daily marks from CRSP
  pead_t21_tp  T23a trades (data/t56|t6_sealed/results/t6_T23A.parquet), 5 slots x min($600, $45 / (3 x sigma20))
  core_sso     T44 core: SSO (real where CRSP/pull_t44 has it, else 2 x SPY - T-bill - 0.89%/yr) while the S&P 500 is in
               its 200-day band uptrend (in above 1.04 x SMA200, out below 0.97 x), 1.0 x $3,000 (no compounding)
Sizes are held at the desk's fixed dollars (no compounding) so a day's loss reads in today's dollars.
Labels: BACKTEST (research 1997/2003-2021 and sealed 2022-2025 data, both already opened for these rules).

Usage: python3 acct3k_step1.py   -> data/acct3k/step1.json (and a printed summary)
"""
import json
import os

import numpy as np
import pandas as pd

DATA = os.path.expanduser(os.environ.get("DESK_DATA", "~/trading/data"))
OUT = os.path.join(DATA, "acct3k")
ACCT = 3000.0
ETF_SLOTS, ETF_USD = 3, 1000.0
PEAD_SLOTS, PEAD_USD, PEAD_RISK = 5, 600.0, 45.0
SPY = 84398


def f64(df):
    for c in df.columns:
        if str(df[c].dtype) in ("Float64", "Int64"):
            df[c] = df[c].astype("float64")
    return df


def load_dsf():
    parts = []
    for sub, lo, hi in (("t56", "1995-01-01", "2020-12-31"), ("t6_sealed", "2021-01-01", "2025-12-31")):
        d = f64(pd.read_parquet(os.path.join(DATA, sub, "dsf.parquet")))
        d = d[(d["date"] >= lo) & (d["date"] <= hi)]
        parts.append(d)
    d = pd.concat(parts)
    d["permno"] = d["permno"].astype(int)
    d = d.drop_duplicates(["permno", "date"])
    d["P"] = d["prc"].abs()
    d["OP"] = d["openprc"].abs()
    return d


def panels(dsf, permnos):
    d = dsf[dsf["permno"].isin(permnos)]
    days = pd.DatetimeIndex(sorted(dsf["date"].unique()))
    piv = {c: d.pivot(index="date", columns="permno", values=c).reindex(days) for c in ("P", "OP", "ret", "cfacpr")}
    return days, piv


def slot_filter(tr, slots, free_next_day):
    """Take trades in (entry, permno) order with at most `slots` open; a slot frees on the exit day (exit at the open:
    free_next_day False) or the day after (exit at the close: True). One position per permno."""
    tr = tr.sort_values(["entry", "permno"]).reset_index(drop=True)
    held, keep = [], []
    for r in tr.itertuples():
        held = [(p, x) for p, x in held if (x >= r.entry if free_next_day else x > r.entry)]
        if len(held) >= slots or any(p == r.permno for p, _ in held):
            continue
        held.append((r.permno, r.exit))
        keep.append(r.Index)
    return tr.loc[keep]


def daily_usd(tr, piv, days, notional, exit_at_open):
    """Daily dollar P/L of a book of long positions (fixed entry notional, marked close to close).
    Entry day: close / open - 1. Exit at the open: open / previous close - 1; exit at the close: the day's return."""
    pnl = pd.Series(0.0, index=days)
    P, OP, R, F = piv["P"], piv["OP"], piv["ret"], piv["cfacpr"]
    pos = {d: i for i, d in enumerate(days)}
    for r, usd in zip(tr.itertuples(), notional):
        i, j = pos.get(pd.Timestamp(r.entry)), pos.get(pd.Timestamp(r.exit))
        if i is None or j is None or j < i:
            continue
        val = usd
        p = r.permno
        for k in range(i, j + 1):
            d = days[k]
            if k == i:
                o, c = OP.at[d, p], P.at[d, p]
                g = c / o - 1 if (o and c and not np.isnan(o) and not np.isnan(c)) else 0.0
                if k == j and exit_at_open:
                    g = 0.0
            elif k == j and exit_at_open:
                o, pc = OP.at[d, p], P.at[days[k - 1], p]
                adj = F.at[d, p] / F.at[days[k - 1], p] if F.at[days[k - 1], p] else 1.0
                g = o / (pc * adj) - 1 if (o and pc and not np.isnan(o) and not np.isnan(pc)) else 0.0
            else:
                g = R.at[d, p]
                g = 0.0 if np.isnan(g) else g
            pnl.iloc[k] += val * g
            val *= 1 + g
    return pnl


def sigma20(R, permno, entry, days):
    i = days.get_loc(pd.Timestamp(entry))
    x = R[permno].iloc[max(0, i - 20):i].dropna()
    return float(x.std()) if len(x) >= 10 else np.nan


def core_sso(dsf, days):
    spy = dsf[dsf["permno"] == SPY].set_index("date").reindex(days)
    r = spy["ret"].fillna(0.0)
    px = spy["P"] / spy["cfacpr"]   # split-adjusted price, as the desk's Schwab bars
    ff = pd.concat([f64(pd.read_parquet(os.path.join(DATA, s, "ff.parquet"))) for s in ("t56", "t6_sealed")])
    rf = ff.drop_duplicates("date").set_index("date")["rf"].reindex(days).fillna(0.0)
    synth = 2 * r - rf - 0.0089 / 252
    real = pd.read_parquet(os.path.join(DATA, "t44", "sealed_in", "sso.parquet"))
    real["date"] = pd.to_datetime(real["date"])
    real = real.set_index("date")["ret"].astype(float).reindex(days)
    sso = real.where(real.notna(), synth)
    sma = px.rolling(200).mean()
    st, inv = [], True
    for p, m in zip(px.to_numpy(), sma.to_numpy()):
        if not np.isnan(m):
            if inv and p < 0.97 * m:
                inv = False
            elif not inv and p > 1.04 * m:
                inv = True
        st.append(1 if inv else 0)
    pos = pd.Series(st, index=days).shift(2).fillna(1)   # state at close t-1, traded near close t, held over t+1
    return pos * sso * ACCT, pos, r, sso


def worst(s, label, n=5):
    s = s[s != 0]
    w = s.nsmallest(n)
    return {"label": label, "days_with_pnl": int(len(s)), "worst_day_usd": round(float(w.iloc[0]), 2),
            "worst_day": str(w.index[0].date()), "worst_5": {str(k.date()): round(float(v), 2) for k, v in w.items()},
            "p1_usd": round(float(s.quantile(0.01)), 2), "p5_usd": round(float(s.quantile(0.05)), 2),
            "avg_usd_per_day": round(float(s.mean()), 3)}


def main():
    os.makedirs(OUT, exist_ok=True)
    res = {"account_usd": ACCT, "label": "BACKTEST, fixed desk sizes, no compounding"}
    nbs = pd.concat([pd.read_parquet(os.path.join(DATA, "t30", f"t12a_{w}_1.0.parquet"))["r"] for w in ("research", "sealed")])
    nbs.index = pd.to_datetime(nbs.index)
    nbs_usd = nbs * ACCT
    res["nbs_spy_ls"] = worst(nbs_usd, "T12a daily return x $3,000, 2003-09..2025")

    dsf = load_dsf()
    etf = pd.concat([pd.read_parquet(os.path.join(DATA, s, "results", "t6_R2.parquet")) for s in ("t56", "t6_sealed")])
    pead = pd.concat([pd.read_parquet(os.path.join(DATA, s, "results", "t6_T23A.parquet")) for s in ("t56", "t6_sealed")])
    for t in (etf, pead):
        t["entry"], t["exit"] = pd.to_datetime(t["entry"]), pd.to_datetime(t["exit"])
        t["permno"] = t["permno"].astype(int)
    days, piv = panels(dsf, set(etf["permno"]) | set(pead["permno"]) | {SPY})

    etf_k = slot_filter(etf, ETF_SLOTS, free_next_day=False)
    etf_usd = daily_usd(etf_k, piv, days, [ETF_USD] * len(etf_k), exit_at_open=True)
    res["etf10_rsi2"] = worst(etf_usd, "T6 R2 trades, 3 x $1,000, 1997..2025")
    res["etf10_rsi2"]["trades_taken"] = int(len(etf_k))
    res["etf10_rsi2"]["max_open_usd"] = ETF_SLOTS * ETF_USD

    pead_k = slot_filter(pead, PEAD_SLOTS, free_next_day=True)
    sig = [sigma20(piv["ret"], r.permno, r.entry, days) for r in pead_k.itertuples()]
    usd = [min(PEAD_USD, PEAD_RISK / (3 * s)) if s and not np.isnan(s) else PEAD_USD for s in sig]
    pead_usd = daily_usd(pead_k, piv, days, usd, exit_at_open=False)
    res["pead_t21_tp"] = worst(pead_usd, "T23a trades, 5 slots x min($600, $45 / 3 sigma20), 1997..2025")
    res["pead_t21_tp"].update({"trades_taken": int(len(pead_k)), "avg_slot_usd": round(float(np.mean(usd)), 2),
                               "share_of_slots_cut_by_risk_cap": round(float(np.mean([u < PEAD_USD for u in usd])), 3)})

    core_usd, pos, rspy, sso = core_sso(dsf, days)
    core_usd = core_usd[core_usd.index >= "1997-01-02"]
    res["core_sso"] = worst(core_usd, "SSO x $3,000 while in the 200-day band uptrend, 1997..2025 (synthetic before 2021)")
    res["core_sso"]["share_of_days_in"] = round(float(pos[pos.index >= "1997-01-02"].mean()), 3)
    out_days = (pos == 0)
    res["core_sso"]["spy_worst_day_while_out"] = {str(k.date()): round(float(v), 4) for k, v in rspy[out_days].nsmallest(3).items()}
    res["core_sso"]["stress_spy_minus_20pct_usd"] = round(ACCT * 2 * -0.20, 2)

    both = pd.concat({"nbs": nbs_usd, "etf": etf_usd, "pead": pead_usd, "core": core_usd}, axis=1).fillna(0.0)
    both = both[both.index >= "2003-09-24"]
    t44 = both["nbs"] + both["etf"] + both["core"]
    allr = both.sum(axis=1)
    res["t44_account_core_nbs_etf"] = worst(t44, "core_sso + nbs_spy_ls + etf10_rsi2 on one $3,000 account, 2003-09..2025")
    res["all_four_one_account"] = worst(allr, "all 4 rules at their desk sizes on one $3,000 account, 2003-09..2025")
    res["all_four_one_account"]["corr_daily"] = {k: {kk: round(float(vv), 2) for kk, vv in v.items()}
                                                 for k, v in both.corr().to_dict().items()}
    json.dump(res, open(os.path.join(OUT, "step1.json"), "w"), indent=1)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
