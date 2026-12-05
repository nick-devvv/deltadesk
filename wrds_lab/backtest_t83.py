"""T83 (A3): cash-secured put writing on SPY, QQQ, IWM, monthly, ATM, sold at the bid, held to expiry.

Pre-registration: TradingVault/Research/2026-12-04-t83-prereg.md (rules fixed before any option price was pulled).
Usage: python3 backtest_t83.py            research 2005-2021 -> ~/trading/data/t83/t83_research.json
       T83_WINDOW=sealed python3 backtest_t83.py   ONCE, only after a research pass
Standard monthly expiry (fixed before results): the listed expiry within one day of the month's third Friday
(Saturday expiries before 2015 and Thursday expiries on Good Friday months included).
"""
import glob
import json
import os
from math import erf, sqrt

import numpy as np
import pandas as pd

WIN = os.environ.get("T83_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t83")
D = BASE if WIN == "research" else os.path.join(BASE, "sealed")
START, END = {"research": ("2005-01-01", "2021-12-31"), "sealed": ("2022-01-01", "2025-12-31")}[WIN]
SUBS = {"research": [("2005", "2010"), ("2011", "2016"), ("2017", "2021")], "sealed": [("2022", "2023"), ("2024", "2025")]}[WIN]
NAMES = {109820: "SPY", 107899: "QQQ", 106445: "IWM"}
COMM, SH_HALF, SH_FEE = 0.65, 0.005, 0.15e-4
N_RAND, N_BOOT, SEED, TRIALS = 1000, 10_000, 83, 111


def third_friday(y, m):
    d = pd.Timestamp(y, m, 15)
    return d + pd.Timedelta(days=(4 - d.weekday()) % 7)


def load():
    opt = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(os.path.join(D, "put_*.parquet")))])
    opt["K"] = opt["strike_price"].astype(float) / 1000.0
    for c in ("best_bid", "best_offer", "delta"):
        opt[c] = opt[c].astype(float)
    opt["secid"] = opt["secid"].astype(int)
    sp = pd.read_parquet(os.path.join(D, "secprd.parquet"))
    sp["secid"] = sp["secid"].astype(int)
    sp["close"] = sp["close"].astype(float)
    return opt, sp


def monthly_expiries(opt):
    ex = pd.DatetimeIndex(sorted(opt["exdate"].unique()))
    out = {}
    for d in ex:
        tf = third_friday(d.year, d.month)
        if abs((d - tf).days) <= 1:
            out.setdefault((d.year, d.month), d)
    return out


def build(opt, sp, mode):
    exps = monthly_expiries(opt)
    keys = sorted(exps)
    rows, skipped = [], 0
    for sid, name in NAMES.items():
        s = sp[sp["secid"] == sid].set_index("date")["close"].sort_index()
        o = opt[opt["secid"] == sid]
        byday = {d: g for d, g in o.groupby("date")}
        days = s.index
        for a, b in zip(keys[:-1], keys[1:]):
            e0, e1 = exps[a], exps[b]
            tf0 = third_friday(e0.year, e0.month)
            i = days.searchsorted(tf0, side="right")          # first session after the third Friday
            if i >= len(days):
                continue
            d0 = days[i]
            if not (pd.Timestamp(START) <= d0 <= pd.Timestamp(END)):
                continue
            j = days.searchsorted(e1, side="right") - 1         # last session on/before expiry
            if j <= i:
                continue
            S0, S1 = s.iloc[i], s.iloc[j]
            g = byday.get(d0)
            if g is None:
                skipped += 1
                continue
            g = g[(g["exdate"] == e1) & (g["best_bid"] > 0)]
            if mode == "atm":
                g = g[g["K"] <= S0]
                if g.empty:
                    skipped += 1
                    continue
                r = g.loc[g["K"].idxmax()]
            else:
                g = g.dropna(subset=["delta"])
                if g.empty:
                    skipped += 1
                    continue
                r = g.loc[(g["delta"] + 0.30).abs().idxmin()]
            K, bid, ask, dl = r["K"], r["best_bid"], r["best_offer"], abs(r["delta"]) if pd.notna(r["delta"]) else np.nan
            pay = max(K - S1, 0.0)

            def ret(mult):
                prem = bid - (mult - 1) * (ask - bid) / 2
                share_cost = mult * (SH_HALF + SH_FEE * S1) if pay > 0 else 0.0
                return (prem - pay - mult * COMM / 100.0 - share_cost) / K

            ctrl = (dl if not np.isnan(dl) else 0.5) * S0 / K * (S1 / S0 - 1)
            rows.append({"etf": name, "entry": d0, "expiry": e1, "S0": S0, "S1": S1, "K": K, "bid": bid, "ask": ask,
                         "delta": dl, "r": ret(1), "r2": ret(2), "ctrl": ctrl, "itm": pay > 0,
                         "prem_pct": bid / K, "days": int((e1 - d0).days)})
    return pd.DataFrame(rows), skipped


def boot(v, lv, n=N_BOOT, seed=SEED):
    rng = np.random.default_rng(seed)
    m = v[rng.integers(0, len(v), size=(n, len(v)))].mean(1)
    a = (1 - lv) / 2
    return float(np.quantile(m, a)), float(np.quantile(m, 1 - a)), float(m.std())


def summarize(tr):
    tr = tr.copy()
    tr["month"] = tr["entry"].dt.to_period("M")
    mb = tr.groupby("month").agg(r=("r", "mean"), r2=("r2", "mean"), ctrl=("ctrl", "mean"))
    v = mb["r"].values
    lo, hi, sd = boot(v, 0.95)
    lo90, hi90, _ = boot(v, 0.90)
    mean = float(v.mean())
    t = mean / sd if sd > 0 else None
    p = 2 * (1 - 0.5 * (1 + erf(abs(t) / sqrt(2)))) if t else None
    rng = np.random.default_rng(SEED)
    pick = rng.integers(0, 2, size=(N_RAND, len(mb)))
    rnd = np.where(pick == 1, mb["r"].values, mb["ctrl"].values).mean(1)
    subs = {f"{a}-{b}": float(mb.loc[(mb.index >= pd.Period(f"{a}-01", "M")) & (mb.index <= pd.Period(f"{b}-12", "M")), "r"].mean())
            for a, b in SUBS}
    w, l = tr.loc[tr["r"] > 0, "r"], tr.loc[tr["r"] <= 0, "r"]
    eq = (1 + mb["r"]).cumprod()
    return {"months": int(len(mb)), "trades": int(len(tr)), "win_rate": float((tr["r"] > 0).mean()),
            "avg_win": float(w.mean()), "avg_loss": float(l.mean()), "profit_factor": float(w.sum() / -l.sum()),
            "mean_month": mean, "mean_month_2x": float(mb["r2"].mean()), "mean_ctrl": float(mb["ctrl"].mean()),
            "ci95": [lo, hi], "ci90": [lo90, hi90], "t": t, "p": p, "bonferroni_p": min(1.0, p * TRIALS) if p else None,
            "hlz_t3": bool(t and t >= 3), "random_p50": float(np.quantile(rnd, 0.5)), "random_p90": float(np.quantile(rnd, 0.9)),
            "subperiods": subs, "worst_month": float(mb["r"].min()), "worst_month_at": str(mb["r"].idxmin()),
            "max_drawdown": float((eq / eq.cummax() - 1).min()), "itm_share": float(tr["itm"].mean()),
            "avg_premium_pct_of_strike": float(tr["prem_pct"].mean()),
            "per_etf": {k: {"n": int(len(g)), "mean": float(g["r"].mean())} for k, g in tr.groupby("etf")}}


def main():
    if WIN == "sealed" and not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed runs only after a research pass")
    opt, sp = load()
    atm, sk = build(opt, sp, "atm")
    d30, sk30 = build(opt, sp, "d30")
    res = {"window": WIN, "entries": f"{START}..{END}", "skipped_atm": sk, "primary_atm": summarize(atm),
           "info_delta30": summarize(d30)}
    a = res["primary_atm"]
    if WIN == "research":
        chk = {"1_mean_pos_ci_excl_0": a["mean_month"] > 0 and a["ci95"][0] > 0, "2_beats_random_p90": a["mean_month"] > a["random_p90"],
               "3_pos_at_2x": a["mean_month_2x"] > 0, "4_two_of_three_subs": sum(v > 0 for v in a["subperiods"].values()) >= 2}
    else:
        chk = {"s1_pos_1x_2x": a["mean_month"] > 0 and a["mean_month_2x"] > 0, "s2_ci90_excl_0": a["ci90"][0] > 0,
               "s3_beats_random_p90": a["mean_month"] > a["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    res["fit_3k_info"] = {k: {"last_close": float(sp[sp["secid"] == s]["close"].iloc[-1]),
                              "collateral_one_contract": float(100 * sp[sp["secid"] == s]["close"].iloc[-1])} for s, k in NAMES.items()}
    atm.to_parquet(os.path.join(BASE, f"t83_{WIN}_trades.parquet"), index=False)
    json.dump(res, open(os.path.join(BASE, f"t83_{WIN}.json"), "w"), indent=1, default=str)
    if WIN == "research" and res["pass"]:
        open(os.path.join(BASE, "research_pass.flag"), "w").write("research passed\n")
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
