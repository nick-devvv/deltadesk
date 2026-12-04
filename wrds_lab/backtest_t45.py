"""T45: "Golden One-Day" long SPY strangle on real Alpaca option bars (T45a 1DTE at 15:55 the day before, T45b 0DTE at 09:45).

Pre-registration: TradingVault/Research/2026-11-12-t45-prereg.md (with Amendment A).
Usage: python3 backtest_t45.py test        # expiries 2024-02-01..2025-12-31, run once
       python3 backtest_t45.py holdout     # 2026, once, only for a variant that passed the test window
Costs MODELED: half-spread h = max(2% of the option price, $0.005) per side; stress 2h.
"""
import glob
import json
import os
import sys

import numpy as np
import pandas as pd

MODE = sys.argv[1] if len(sys.argv) > 1 else ""
if MODE not in ("test", "holdout"):
    raise SystemExit(__doc__)
D = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data")  # trading/data
OUT = os.path.join(D, "t45")
RES = os.path.join(OUT, "results")
os.makedirs(RES, exist_ok=True)
WIN = {"test": ("2024-02-01", "2025-12-31"), "holdout": ("2026-01-02", "2026-11-10")}[MODE]
ENTRY = {"a": 955, "b": 585}
RAND = {"a": (931, 954), "b": (586, 930)}
TP, NRAND, NBOOT, SEED = 1.5, 200, 10000, 45
M0, M1 = 570, 959  # 09:30 .. 15:59


def hs(p, mult):
    return mult * np.maximum(0.02 * p, 0.005)


def load():
    s = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(os.path.join(D, "t40", "spy_202[4-9].parquet")))])
    s["ts"] = pd.to_datetime(s["ts"])
    s["day"], s["m"] = s["ts"].dt.date, s["ts"].dt.hour * 60 + s["ts"].dt.minute
    spy = {d: g.set_index("m")["c"].reindex(range(M0, M1 + 1)).ffill(limit=5) for d, g in s.groupby("day")}
    days = sorted(spy)
    prev = {days[i]: days[i - 1] for i in range(1, len(days))}
    o = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(os.path.join(OUT, "opt_*.parquet")))], ignore_index=True)
    o["exp"] = pd.to_datetime("20" + o["symbol"].str[3:9], format="%Y%m%d").dt.date
    o["day"], o["m"] = o["ts"].dt.date, o["ts"].dt.hour * 60 + o["ts"].dt.minute
    o = o[(o["m"] >= M0) & (o["m"] <= M1)]
    lo, hi = pd.Timestamp(WIN[0]).date(), pd.Timestamp(WIN[1]).date()
    book = {}
    for ex, g in o[(o["exp"] >= lo) & (o["exp"] <= hi)].groupby("exp"):
        book[ex] = {d: gg.pivot_table(index="m", columns="symbol", values="c", aggfunc="last").reindex(range(M0, M1 + 1))
                    for d, gg in g.groupby("day")}
    exps = [d for d in days if lo <= d <= hi and d in prev]
    return spy, prev, book, exps


def legs(px):
    """px: Series symbol -> price at the entry minute. Returns calls, puts as Series strike -> price."""
    px = px.dropna()
    k = px.index.str[10:].astype(int) / 1000
    cp = px.index.str[9]
    c = pd.Series(px.values[cp == "C"], index=k[cp == "C"]).sort_index()
    p = pd.Series(px.values[cp == "P"], index=k[cp == "P"]).sort_index()
    return c, p


def trade(ex, var, em, spy, prev, book, mult=1.0, tp=TP, hold=False):
    eday = prev[ex] if var == "a" else ex
    if ex not in book or ex not in book[ex] or eday not in book[ex] or eday not in spy:
        return None, "no_bars"
    S = spy[eday].get(em, np.nan)
    if not np.isfinite(S):
        return None, "no_spy"
    E = book[ex][eday].ffill(limit=5)
    c, p = legs(E.loc[em])
    both = c.index.intersection(p.index)
    if not len(both):
        return None, "no_atm"
    atm = min(both, key=lambda k: (abs(k - S), k))
    EM = c[atm] + hs(c[atm], mult) + p[atm] + hs(p[atm], mult)
    cs, ps = c[c.index >= S + EM], p[p.index <= S - EM]
    if not len(cs) or not len(ps):
        return None, "no_wing"
    kc, kp = cs.index[0], ps.index[-1]
    pc, pp = cs.iloc[0], ps.iloc[-1]
    debit = pc + hs(pc, mult) + pp + hs(pp, mult)
    X = book[ex][ex]
    sc = f"SPY{ex:%y%m%d}C{int(round(kc * 1000)):08d}"
    sp = f"SPY{ex:%y%m%d}P{int(round(kp * 1000)):08d}"
    xc = X[sc] if sc in X else pd.Series(np.nan, index=X.index)
    xp = X[sp] if sp in X else pd.Series(np.nan, index=X.index)
    spx = spy[ex]
    if hold:
        s_end = spx.dropna().iloc[-1]
        val = max(s_end - kc, 0) + max(kp - s_end, 0)
        return dict(ex=str(ex), ret=val / debit - 1, pnl=val - debit, debit=debit, tp=False, kc=kc, kp=kp, S=S, EM=EM), "ok"
    start = 571 if var == "a" else em + 1
    fc, fp = xc.ffill(), xp.ffill()
    mins = np.arange(start, 955)
    vc, vp = fc.loc[mins].values, fp.loc[mins].values
    val = np.maximum(vc - hs(vc, mult), 0) + np.maximum(vp - hs(vp, mult), 0)
    hit = np.where(np.isfinite(val) & (val >= tp * debit))[0]
    if len(hit):
        proceeds, tph = val[hit[0]], True
    else:
        s955 = spx.get(955, np.nan)
        if not np.isfinite(s955):
            s955 = spx.loc[:955].dropna().iloc[-1]
        a = xc.get(955, np.nan) if np.isfinite(xc.get(955, np.nan)) else max(s955 - kc, 0)
        b = xp.get(955, np.nan) if np.isfinite(xp.get(955, np.nan)) else max(kp - s955, 0)
        proceeds, tph = max(a - hs(a, mult), 0) + max(b - hs(b, mult), 0), False
    return dict(ex=str(ex), ret=proceeds / debit - 1, pnl=proceeds - debit, debit=debit, tp=tph, kc=kc, kp=kp, S=S, EM=EM), "ok"


def run_set(var, em_fn, spy, prev, book, exps, **kw):
    rows, skip = [], {}
    for ex in exps:
        r, why = trade(ex, var, em_fn(ex), spy, prev, book, **kw)
        if r is None:
            skip[why] = skip.get(why, 0) + 1
        else:
            rows.append(r)
    return pd.DataFrame(rows), skip


def stats(t, rng):
    r = t["ret"].values
    w, l = r[r > 0], r[r <= 0]
    cum = (t["pnl"] * 100).cumsum()
    boot = np.array([rng.choice(r, len(r)).mean() for _ in range(NBOOT)])
    yrs = t["ex"].str[:4]
    return dict(n=int(len(r)), win_rate=float((r > 0).mean()), tp_rate=float(t["tp"].mean()),
                avg_win=float(w.mean()) if len(w) else None, avg_loss=float(l.mean()) if len(l) else None,
                expectancy=float(r.mean()), usd_per_strangle=float(t["pnl"].mean() * 100),
                profit_factor=float(t.loc[t.pnl > 0, "pnl"].sum() / -t.loc[t.pnl <= 0, "pnl"].sum()) if (t.pnl <= 0).any() else None,
                max_dd_usd=float((cum - cum.cummax()).min()), ci95=[float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))],
                by_year={y: float(g.mean()) for y, g in t.groupby(yrs)["ret"]},
                median_debit_usd=float(t["debit"].median() * 100), share_debit_le_45=float((t["debit"] * 100 <= 45).mean()),
                usd_per_year_1_strangle=float(t["pnl"].sum() * 100 / (len(t) / 252)))


def main():
    rng = np.random.default_rng(SEED)
    spy, prev, book, exps = load()
    res = {"mode": MODE, "window": WIN, "expiries": len(exps)}
    prior = json.load(open(os.path.join(RES, "t45_test.json"))) if MODE == "holdout" else None
    for var in ("a", "b"):
        if MODE == "holdout" and not prior[var]["pass"]:
            res[var] = {"skipped": "did not pass the test window"}
            continue
        base, skip = run_set(var, lambda ex: ENTRY[var], spy, prev, book, exps)
        st = stats(base, rng)
        st2 = stats(run_set(var, lambda ex: ENTRY[var], spy, prev, book, exps, mult=2.0)[0], rng)
        tp2 = run_set(var, lambda ex: ENTRY[var], spy, prev, book, exps, tp=2.0)[0]
        hold = run_set(var, lambda ex: ENTRY[var], spy, prev, book, exps, hold=True)[0]
        out = {"skipped": skip, "base": st, "stress_2x_expectancy": st2["expectancy"],
               "info_tp100_expectancy": float(tp2["ret"].mean()), "info_hold_to_expiry_expectancy": float(hold["ret"].mean())}
        if MODE == "test":
            lo, hi = RAND[var]
            rnd = [run_set(var, lambda ex: int(rng.integers(lo, hi + 1)), spy, prev, book, exps)[0]["ret"].mean()
                   for _ in range(NRAND)]
            out["random"] = {"p50": float(np.percentile(rnd, 50)), "p90": float(np.percentile(rnd, 90)),
                             "window_minutes": [lo, hi]}
            by = st["by_year"]
            chk = {"1_expectancy_gt0_ci_above0": st["expectancy"] > 0 and st["ci95"][0] > 0,
                   "2_stress_gt0": st2["expectancy"] > 0,
                   "3_2024_and_2025_gt0": by.get("2024", -1) > 0 and by.get("2025", -1) > 0,
                   "4_beats_random_p90": st["expectancy"] > out["random"]["p90"]}
        else:
            chk = {"1_expectancy_gt0": st["expectancy"] > 0, "2_stress_gt0": st2["expectancy"] > 0}
        out["checks"], out["pass"] = chk, all(chk.values())
        base.to_csv(os.path.join(RES, f"t45{var}_{MODE}_trades.csv"), index=False)
        res[var] = out
    json.dump(res, open(os.path.join(RES, f"t45_{MODE}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if MODE == "holdout" and not os.path.exists(os.path.join(RES, "t45_test.json")):
        raise SystemExit("holdout runs only after the test window")
    main()
