"""T34: Clenow stock momentum with a market filter ("Stocks on the Move"), S&P 500, weekly.

Pre-registration: TradingVault/Research/2026-11-11-t34-prereg.md
Usage: python3 backtest_t34.py research            book (1x and 2x costs), checks 1, 3, 4, 5
       python3 backtest_t34.py rand research A B    random books A..B-1 (100 in all; resumable)
       python3 backtest_t34.py report research      adds check 2 and the verdict
       python3 backtest_t34.py sealed | rand sealed A B | report sealed   (ONCE, only after a research pass)
Implementation notes fixed before results:
- Signal day = first trading day of each ISO week with weekday >= Wednesday. Fills at the next open (missing open: that
  day's close). Order on a signal: sells, downsizes (rebalance weeks), new buys by score, then upsizes while cash lasts.
- Position values move with CRSP ret (dividends included); traded positions use open/close prices on the fill day.
- Random books: the score panel's columns are permuted across stocks (seeded), so a random score keeps the same
  week-to-week persistence as a real one; every other rule is identical.
"""
import json
import os
import sys

import numpy as np
import pandas as pd

ARGS = sys.argv[1:]
WIN = ARGS[1] if ARGS and ARGS[0] in ("rand", "report") else (ARGS[0] if ARGS else "")
sys.argv = [sys.argv[0], WIN]
import backtest_t30 as b30  # noqa: E402  (sets the data folder for the window)
b56 = b30.b56
OUT = os.path.join(b30.OUT, "t34")
os.makedirs(OUT, exist_ok=True)
SPY, E0, FEE = 84398, 3000.0, 0.0005
WINS = {"research": ("1997-01-02", "2021-12-31"), "sealed": ("2022-01-03", "2025-12-31")}
SUBS = [(1997, 2001), (2002, 2006), (2007, 2011), (2012, 2016), (2017, 2021)]


def prep():
    days, C, O, RET, dl, ff, RAWO = b56.panels()
    sp = pd.read_parquet(os.path.join(b56.D, "sp500.parquet"))
    sp["permno"] = sp["permno"].astype(int)
    names = sorted(set(sp["permno"]) & set(C.columns))
    C, O, RET = C[names], O[names], RET[names]
    T, N = C.shape
    mem = np.zeros((T, N), dtype=bool)
    col = {p: j for j, p in enumerate(names)}
    dv = days.values
    for r in sp.itertuples():
        if r.permno in col:
            mem[:, col[r.permno]] |= (dv >= np.datetime64(r.start)) & (dv <= np.datetime64(r.ending))
    c = C.to_numpy(float)
    y = np.log(c)
    valid = np.isfinite(y)
    yz = np.where(valid, y, 0.0)
    j = np.arange(T, dtype=float)[:, None]
    n = 90

    def wsum(a):
        cs = np.cumsum(a, axis=0)
        out = cs.copy()
        out[n:] = cs[n:] - cs[:-n]
        out[:n - 1] = np.nan
        return out

    cnt = wsum(valid.astype(float))
    sy, sjy, syy = wsum(yz), wsum(j * yz), wsum(yz * yz)
    s = j - (n - 1)
    sx, sxx = n * (n - 1) / 2, (n - 1) * n * (2 * n - 1) / 6
    Sxx = sxx - sx * sx / n
    Sxy = (sjy - s * sy) - sx * sy / n
    Syy = syy - sy * sy / n
    with np.errstate(invalid="ignore", divide="ignore"):
        b = Sxy / Sxx
        r2 = Sxy * Sxy / (Sxx * Syy)
        score = (np.exp(250 * b) - 1) * r2
    cnt100 = C.notna().rolling(100).sum().to_numpy()
    score[(cnt < n) | (cnt100 < 100)] = np.nan
    sma100 = C.rolling(100, min_periods=100).mean().to_numpy()
    gap = RET.abs().rolling(90, min_periods=1).max().to_numpy() > 0.15
    atr = C.diff().abs().rolling(20, min_periods=20).mean().to_numpy()
    idx = pd.read_parquet(os.path.join(b56.D, "index.parquet")).drop_duplicates("date").set_index("date")["spindx"]
    idx = idx.reindex(days).ffill()
    mkt_ok = (idx > idx.rolling(200, min_periods=200).mean()).to_numpy()
    filt = mem & np.isfinite(c) & (c > sma100) & ~gap & np.isfinite(atr) & (atr > 0)
    wk = pd.Series(days).dt.isocalendar()
    sig = np.zeros(T, dtype=bool)
    seen = set()
    for i, (yy, ww, wd) in enumerate(zip(wk["year"], wk["week"], wk["day"])):
        if wd >= 3 and (yy, ww) not in seen:
            sig[i] = True
            seen.add((yy, ww))
    lastv = np.array([np.flatnonzero(valid[:, k])[-1] if valid[:, k].any() else -1 for k in range(N)])
    dlr = {int(r.permno): float(r.dlret) for r in dl.itertuples()}
    dlret = np.array([dlr.get(p, 0.0) for p in names])
    return {"days": days, "names": names, "c": c, "o": O.to_numpy(float), "ret": RET.to_numpy(float), "mem": mem,
            "score": score, "filt": filt, "atr": atr, "mkt_ok": mkt_ok, "sig": sig, "lastv": lastv, "dlret": dlret,
            "rf": ff.reindex(days).fillna(0.0).to_numpy(), "spy": RET[SPY].reindex(days).to_numpy(float) if SPY in RET.columns
            else b56.panels()[3][SPY].reindex(days).to_numpy(float)}


def simulate(P, a, b, fee=FEE, perm=None, log=False):
    days, c, o, ret = P["days"], P["c"], P["o"], P["ret"]
    score = P["score"] if perm is None else P["score"][:, perm]
    T, N = c.shape
    i0 = int(np.searchsorted(days, np.datetime64(a)))
    i1 = int(np.searchsorted(days, np.datetime64(b), side="right"))
    V, cash = np.zeros(N), E0
    eq, pend, nsig, held_since, trades, traded = [], None, 0, {}, [], 0.0
    inv, nh, mincash = [], [], np.inf
    entry_val = {}
    for i in range(i0, i1):
        # 1) execute yesterday's orders at today's open
        moved = np.zeros(N, dtype=bool)
        if pend is not None:
            sells, resize, buys = pend
            oc = np.where(np.isfinite(o[i]) & (o[i] > 0), o[i], c[i])
            pc = c[i - 1]
            for k in sells:
                if V[k] <= 0:
                    continue
                val = V[k] * (oc[k] / pc[k] if np.isfinite(oc[k]) and np.isfinite(pc[k]) else 1.0)
                cash += val * (1 - fee); traded += val
                trades.append((held_since.pop(k, i), i, entry_val.pop(k, val), val))
                V[k] = 0.0; moved[k] = True
            for k, tgt_sh in resize + buys:
                if not (np.isfinite(oc[k]) and np.isfinite(pc[k])):
                    continue
                cur = V[k] * oc[k] / pc[k]
                want = tgt_sh * oc[k]
                d = want - cur
                if d > 0:
                    d = min(d, cash / (1 + fee))
                    if d <= 0:
                        continue
                    cash -= d * (1 + fee)
                else:
                    cash += -d * (1 - fee)
                traded += abs(d)
                if V[k] == 0:
                    held_since[k], entry_val[k] = i, cur + d
                else:
                    entry_val[k] = entry_val.get(k, cur) + max(d, 0) - (min(d, 0) / cur * entry_val.get(k, cur) if cur > 0 else 0)
                V[k] = cur + d
                moved[k] = True
            pend = None
            # traded positions: open -> close; others: full-day return
            f_open = np.where(moved & np.isfinite(c[i]) & np.isfinite(o[i]) & (o[i] > 0), c[i] / np.where(o[i] > 0, o[i], 1), 1.0)
            V[moved] *= f_open[moved]
        r = ret[i]
        keep = ~moved
        rr = np.where(np.isfinite(r), r, 0.0)
        V[keep] *= 1 + rr[keep]
        dead = (V > 0) & (P["lastv"] < i)
        for k in np.flatnonzero(dead):
            val = V[k] * (1 + P["dlret"][k])
            cash += val
            trades.append((held_since.pop(k, i), i, entry_val.pop(k, val), val))
            V[k] = 0.0
        cash *= 1 + P["rf"][i]
        E = cash + V.sum()
        eq.append(E)
        inv.append(V.sum() / E); nh.append(int((V > 0).sum())); mincash = min(mincash, cash)
        # 2) signal at today's close
        if P["sig"][i] and i + 1 < i1:
            nsig += 1
            sc = np.where(P["mem"][i], score[i], np.nan)
            ok = np.isfinite(sc)
            if ok.sum() == 0:
                continue
            cut = np.nanpercentile(sc[ok], 80)
            elig = P["filt"][i] & ok & (sc >= cut)
            held = V > 0
            sells = list(np.flatnonzero(held & ~elig))
            tgt_val = E * 0.001 * c[i] / P["atr"][i]
            cash_est = cash + V[sells].sum() if sells else cash
            resize_dn, resize_up = [], []
            if nsig % 2 == 0:
                for k in np.flatnonzero(held & elig):
                    tv = tgt_val[k]
                    if np.isfinite(tv) and tv > 0 and abs(tv - V[k]) / tv > 0.10:
                        (resize_dn if tv < V[k] else resize_up).append((k, tv / c[i, k]))
                        if tv < V[k]:
                            cash_est += V[k] - tv
            buys = []
            if P["mkt_ok"][i]:
                for k in np.flatnonzero(elig & ~held)[np.argsort(-sc[elig & ~held])]:
                    tv = tgt_val[k]
                    if not (np.isfinite(tv) and tv > 0) or cash_est < tv * (1 + fee):
                        break
                    buys.append((k, tv / c[i, k]))
                    cash_est -= tv * (1 + fee)
            ups = []
            for k, sh in sorted(resize_up, key=lambda x: -sc[x[0]]):
                need = sh * c[i, k] - V[k]
                if cash_est >= need * (1 + fee):
                    ups.append((k, sh)); cash_est -= need * (1 + fee)
            pend = (sells, resize_dn, buys + ups)
    eq = pd.Series(eq, index=days[i0:i1])
    out = {"eq": eq, "trades": trades, "turnover": traded, "invested": pd.Series(inv, index=eq.index),
           "holdings": pd.Series(nh, index=eq.index), "min_cash": mincash}
    return out


def stats(eq, spy_r, P, a):
    r = eq.pct_change()
    r.iloc[0] = eq.iloc[0] / E0 - 1
    yrs = len(r) / 252
    cagr = (eq.iloc[-1] / E0) ** (1 / yrs) - 1
    s_cagr = float(np.prod(1 + spy_r) ** (1 / yrs) - 1)
    return r, float(cagr), s_cagr


def main_book(win):
    a, b = WINS[win]
    P = prep()
    res = {"window": f"{a}..{b}"}
    i0 = int(np.searchsorted(P["days"], np.datetime64(a))); i1 = int(np.searchsorted(P["days"], np.datetime64(b), side="right"))
    spy_r = pd.Series(np.nan_to_num(P["spy"][i0:i1]), index=P["days"][i0:i1])
    runs = {}
    for tag, fee in (("base", FEE), ("cost_2x", 2 * FEE)):
        sim = simulate(P, a, b, fee)
        r, cagr, s_cagr = stats(sim["eq"], spy_r, P, a)
        runs[tag] = r
        tr = pd.DataFrame(sim["trades"], columns=["i_in", "i_out", "v_in", "v_out"])
        res[tag] = {"cagr": cagr, "spy_cagr": s_cagr, "final": float(sim["eq"].iloc[-1]),
                    "dollars_per_year_cagr_x_3k": cagr * E0,
                    "worst_drop": float((sim["eq"] / sim["eq"].cummax() - 1).min()),
                    "spy_worst_drop": float(((1 + spy_r).cumprod() / (1 + spy_r).cumprod().cummax() - 1).min()),
                    "positions_closed": int(len(tr)), "win_rate": float((tr["v_out"] > tr["v_in"]).mean()) if len(tr) else None,
                    "avg_hold_days": float((tr["i_out"] - tr["i_in"]).mean()) if len(tr) else None,
                    "turnover_per_year_x_equity": float(sim["turnover"] / sim["eq"].mean() / (len(r) / 252)),
                    "corr_with_spy": float(np.corrcoef(r, spy_r)[0, 1])}
    r = runs["base"]
    wk = pd.DatetimeIndex(r.index).strftime("%G-%V")
    g = pd.DataFrame({"x": r.to_numpy(), "w": wk}).groupby("w")["x"].agg(["sum", "count"])
    kk = np.random.default_rng(340).integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[kk].sum(1) / g["count"].to_numpy()[kk].sum(1)
    res["mean_daily_pct"] = float(r.mean() * 100)
    res["ci95_daily_pct"] = [float(np.percentile(bm, 2.5) * 100), float(np.percentile(bm, 97.5) * 100)]
    res["market_adjusted_daily_bp"] = float((r - spy_r).mean() * 1e4)
    if win == "research":
        yy = r.index.year
        subs = {}
        for y0, y1 in SUBS:
            m = (yy >= y0) & (yy <= y1)
            n_ = m.sum() / 252
            subs[f"{y0}-{y1}"] = {"book": float(np.prod(1 + r[m]) ** (1 / n_) - 1), "spy": float(np.prod(1 + spy_r[m]) ** (1 / n_) - 1)}
        res["subperiods_cagr"] = subs
    # check 5 / sealed money: T30b with the book as the core
    d30 = P["days"][(P["days"] >= (np.datetime64("2003-09-10") if win == "research" else np.datetime64(a))) &
                    (P["days"] <= np.datetime64(b))]
    days30, C, O, RET, dl, ff, RAWO = b56.panels()
    rf = ff.reindex(d30).fillna(0.0)
    acct = {}
    for tag, cm, rate, r2col in (("base", 1.0, b30.RATE, "r1"), ("stress_2x", 2.0, 2 * b30.RATE, "r2")):
        band = b30.band_daily(cm).reindex(d30).fillna(0.0)
        sl = {"R2": b30.sleeve("R2", r2col, 0.0, d30, C, ff, 3, 1000.0)}
        core_r = runs["base" if tag == "base" else "cost_2x"].reindex(d30).fillna(0.0)
        acct[tag] = {"T30b": b30.account(d30, spy_r.reindex(d30).fillna(0.0) if win == "research" else
                                          pd.Series(np.nan_to_num(P["spy"]), index=P["days"]).reindex(d30).fillna(0.0),
                                          rf, band, sl, 1, 1, {"R2": 1.0}, rate),
                     "T30b_book_core": b30.account(d30, core_r, rf, band, sl, 1, 1, {"R2": 1.0}, rate)}
    res["t30b_account"] = acct
    b_, s_ = res["base"], acct["base"]
    if win == "research":
        res["checks_partial"] = {
            "1_ci95_excl_0_and_mkt_adj_pos": bool(res["ci95_daily_pct"][0] > 0 and res["market_adjusted_daily_bp"] > 0),
            "3_beats_spy_at_2x_costs": bool(res["cost_2x"]["cagr"] > res["cost_2x"]["spy_cagr"]),
            "4_beats_spy_3_of_5_subperiods": bool(sum(v["book"] > v["spy"] for v in res["subperiods_cagr"].values()) >= 3),
            "5_t30b_more_dollars_drop_within_5": bool(s_["T30b_book_core"]["dollars"] > s_["T30b"]["dollars"] and
                                                       s_["T30b_book_core"]["worst_drop"] >= s_["T30b"]["worst_drop"] - 0.05)}
    else:
        res["sealed_partial"] = {"book_beats_spy": bool(b_["cagr"] > b_["spy_cagr"]),
                                 "mkt_adj_pos": bool(res["market_adjusted_daily_bp"] > 0),
                                 "t30b_more_dollars": bool(s_["T30b_book_core"]["dollars"] > s_["T30b"]["dollars"])}
    json.dump(res, open(os.path.join(OUT, f"t34_{win}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


def rand(win, A, B):
    a, b = WINS[win]
    P = prep()
    f = os.path.join(OUT, f"t34_rand_{win}.json")
    done = json.load(open(f)) if os.path.exists(f) else {}
    N = len(P["names"])
    for k in range(A, B):
        if str(k) in done:
            continue
        perm = np.random.default_rng(34 + 1000 * k).permutation(N)
        eq = simulate(P, a, b, FEE, perm)["eq"]
        done[str(k)] = float((eq.iloc[-1] / E0) ** (252 / len(eq)) - 1)
        json.dump(done, open(f, "w"))
    print(len(done), "random books done")


def report(win):
    res = json.load(open(os.path.join(OUT, f"t34_{win}.json")))
    rnd = np.array(list(json.load(open(os.path.join(OUT, f"t34_rand_{win}.json"))).values()))
    res["random_books"] = {"n": int(len(rnd)), "p90_cagr": float(np.percentile(rnd, 90)), "median_cagr": float(np.median(rnd))}
    if win == "research":
        ch = dict(res["checks_partial"])
        ch["2_beats_random_p90"] = bool(res["base"]["cagr"] > res["random_books"]["p90_cagr"])
        res["checks"] = ch
        res["pass"] = all(ch.values())
    else:
        res["sealed_pass"] = all(res["sealed_partial"].values())
    json.dump(res, open(os.path.join(OUT, f"t34_{win}_report.json"), "w"), indent=1, default=str)
    print(json.dumps({k: res[k] for k in ("random_books", "checks" if win == "research" else "sealed_partial",
                                           "pass" if win == "research" else "sealed_pass")}, indent=1))


if __name__ == "__main__":
    if ARGS[:1] == ["rand"]:
        if WIN == "sealed" and not json.load(open(os.path.join(OUT, "t34_research_report.json"))).get("pass"):
            raise SystemExit("T34 did not pass research: no sealed run.")
        rand(WIN, int(ARGS[2]), int(ARGS[3]))
    elif ARGS[:1] == ["report"]:
        report(WIN)
    elif WIN in WINS:
        if WIN == "sealed" and not json.load(open(os.path.join(OUT, "t34_research_report.json"))).get("pass"):
            raise SystemExit("T34 did not pass research: no sealed run.")
        main_book(WIN)
    else:
        raise SystemExit(__doc__)
