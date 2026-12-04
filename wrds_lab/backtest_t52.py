"""T52: 52-week-high momentum on S&P 500 stocks (George & Hwang 2004): top 10 by close / 252-session high at each
month-end, equal weight, held next open to the open after the next month-end. Pre-registration:
TradingVault/Research/2026-11-12-t51-t52-prereg.md. Usage: research | sealed (once, after a research pass)"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t30 as b30  # noqa: E402

WIN, b56 = b30.WIN, b30.b56
OUT = os.path.join(os.path.dirname(b30.OUT), "t52")
os.makedirs(OUT, exist_ok=True)
A, B = {"research": ("1996-12-31", "2021-12-31"), "sealed": ("2021-12-31", "2025-12-31")}[WIN]
TOP, FEE, NRAND, NBOOT = 10, 0.0005, 200, 10000
SPY = 84398


def prep():
    days, C, O, RET, dl, ff, RAWO = b56.panels()
    sp = pd.read_parquet(os.path.join(b56.D, "sp500.parquet"))
    sp["permno"] = sp["permno"].astype(int)
    names = sorted(set(sp["permno"]) & set(C.columns))
    T, N = len(days), len(names)
    mem = np.zeros((T, N), dtype=bool)
    col = {p: j for j, p in enumerate(names)}
    dv = days.values
    for r in sp.itertuples():
        if r.permno in col:
            mem[:, col[r.permno]] |= (dv >= np.datetime64(r.start)) & (dv <= np.datetime64(r.ending))
    c = C[names].to_numpy(float)
    hi = C[names].rolling(252, min_periods=252).max().to_numpy()
    score = np.where(np.isfinite(hi) & (hi > 0), c / hi, np.nan)
    valid = np.isfinite(c)
    lastv = np.array([np.flatnonzero(valid[:, k])[-1] if valid[:, k].any() else -1 for k in range(N)])
    dlr = {int(r.permno): float(r.dlret) for r in dl.itertuples() if r.dlret == r.dlret}
    return {"days": days, "c": c, "o": O[names].to_numpy(float), "ret": RET[names].to_numpy(float), "mem": mem,
            "score": score, "lastv": lastv, "dlret": np.array([dlr.get(p, 0.0) for p in names]),
            "spy_c": C[SPY].reindex(days).to_numpy(float), "spy_o": O[SPY].reindex(days).to_numpy(float),
            "spy_r": RET[SPY].reindex(days).to_numpy(float)}


def hold_ret(P, k, e, x):
    """Return of stock k bought at day e's open, sold at day x's open (x may be past the data: sold at the last close)."""
    c, o, r = P["c"][:, k], P["o"][:, k], P["ret"][:, k]
    T = len(c)
    if not (np.isfinite(o[e]) and np.isfinite(c[e]) and o[e] > 0):
        return 0.0
    g = c[e] / o[e]
    last = min(x - 1, T - 1)
    lv = P["lastv"][k]
    for d in range(e + 1, last + 1):
        if d > lv:
            g *= 1 + P["dlret"][k]
            return g - 1
        if np.isfinite(r[d]):
            g *= 1 + r[d]
    if x < T and x - 1 <= lv and np.isfinite(o[x]) and np.isfinite(c[x - 1]) and c[x - 1] > 0:
        g *= o[x] / c[x - 1]
    return g - 1


def spy_ret(P, e, x):
    c, o, r = P["spy_c"], P["spy_o"], P["spy_r"]
    T = len(c)
    g = c[e] / o[e]
    for d in range(e + 1, min(x - 1, T - 1) + 1):
        g *= 1 + (r[d] if np.isfinite(r[d]) else 0.0)
    if x < T:
        g *= o[x] / c[x - 1]
    return g - 1


def months(P):
    d = pd.Series(P["days"])
    me = d.groupby([d.dt.year, d.dt.month]).transform("max") == d
    idx = np.flatnonzero(me.values & (d >= pd.Timestamp(A)).values & (d <= pd.Timestamp(B)).values)
    out = []
    for i, t in enumerate(idx):
        e = t + 1
        if e >= len(P["days"]):
            break
        x = idx[i + 1] + 1 if i + 1 < len(idx) else len(P["days"])
        if P["days"][min(x, len(P["days"])) - 1] > pd.Timestamp(B) + pd.Timedelta(days=40):
            break
        out.append((t, e, x))
    return out


def book(P, M, pick, fee):
    rets, prev, turn = [], set(), []
    for t, e, x in M:
        names = pick(t)
        if not names:
            rets.append(0.0)
            continue
        f = 1.0 if not prev else len(set(names) - prev) / TOP
        cost = fee * (1.0 if not prev else 2 * f)
        rets.append(float(np.mean([hold_ret(P, k, e, x) for k in names])) - cost)
        turn.append(f)
        prev = set(names)
    return np.array(rets), float(np.mean(turn)) if turn else 0.0


def eligible(P, t):
    return np.flatnonzero(P["mem"][t] & np.isfinite(P["score"][t]) & np.isfinite(P["c"][t]))


def top(P, t):
    el = eligible(P, t)
    s = P["score"][t, el]
    return list(el[np.argsort(-s, kind="stable")[:TOP]])


def summary(r, m):
    eq = np.cumprod(1 + r)
    yrs = len(r) / 12
    return {"cagr": float(eq[-1] ** (1 / yrs) - 1), "worst_drop": float((eq / np.maximum.accumulate(eq) - 1).min()),
            "final_on_3k": float(3000 * eq[-1]), "months": int(len(r))}


def main():
    rng = np.random.default_rng(52)
    P = prep()
    M = months(P)
    spy = np.array([spy_ret(P, e, x) for t, e, x in M])
    r, turn = book(P, M, lambda t: top(P, t), FEE)
    r2, _ = book(P, M, lambda t: top(P, t), 2 * FEE)
    diff = r - spy
    boot = np.array([rng.choice(diff, len(diff)).mean() for _ in range(NBOOT)])
    rnd = []
    for _ in range(NRAND):
        rr, _ = book(P, M, lambda t: list(rng.choice(eligible(P, t), TOP, replace=False)), FEE)
        rnd.append(summary(rr, M)["cagr"])
    dts = [P["days"][t] for t, e, x in M]
    res = {"window": f"{dts[0].date()}..{dts[-1].date()} signals", "book": summary(r, M), "book_2x_costs": summary(r2, M),
           "spy": summary(spy, M), "turnover_per_month": turn, "monthly_win_vs_spy": float((diff > 0).mean()),
           "mean_monthly_excess": float(diff.mean()), "excess_ci95": [float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))],
           "random_cagr_p50": float(np.percentile(rnd, 50)), "random_cagr_p90": float(np.percentile(rnd, 90))}
    if WIN == "research":
        sub = {"1997-2003": (1997, 2003), "2004-2012": (2004, 2012), "2013-2021": (2013, 2021)}
        res["excess_by_sub_period"] = {k: float(diff[[a <= d.year <= b for d in dts]].mean()) for k, (a, b) in sub.items()}
        chk = {"1_cagr_gt_spy": res["book"]["cagr"] > res["spy"]["cagr"],
               "2_excess_ci_above0": res["excess_ci95"][0] > 0,
               "3_cagr_gt_spy_2x_costs": res["book_2x_costs"]["cagr"] > res["spy"]["cagr"],
               "4_above_random_p90": res["book"]["cagr"] > res["random_cagr_p90"]}
    else:
        chk = {"1_cagr_gt_spy": res["book"]["cagr"] > res["spy"]["cagr"], "2_mean_excess_gt0": res["mean_monthly_excess"] > 0}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t52_{WIN}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN == "sealed":
        rp = os.path.join(OUT, "t52_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")) or os.path.exists(os.path.join(OUT, "t52_sealed.json")):
            raise SystemExit("sealed runs once, only after a research pass")
    main()
