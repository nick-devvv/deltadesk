"""T72 (trial 100) liquidity-sweep reversal and T73 (trial 101) rejection wick at a level, SPY 5-minute candles.
Pre-registered 2026-11-13 (claude/t72-t73-prereg.md, vault Research/2026-11-13-t72-t73-prereg) BEFORE any result.

Signals come from the live desk's own code: copilot.py VERSION 2026-11-13.copilot-1, copied unchanged next to this file
as copilot_t72.py (sha256 recorded in the prereg). levels(), resample(), detect(), plan(), checklist() are imported as is.

Data: SPY 1-minute extended bars data/t41/spy_ext_YYYY.parquet (04:00-15:59 ET, Alpaca), early-close days skipped.
Windows: research 2016-01-01..2021-12-31; sealed 2022-01-01..2025-12-31 (run only if research passes).
At each 5-minute candle close from 09:45 to 15:30 ET, only finished bars are used. T72 = detect() hits "sweep",
T73 = detect() hits "wick_reject" (5-minute timeframe only).
Entry: the next 1-minute bar's open, paying the entry half-spread HALF[y][0]. Stop = the hit's stop (fill at the stop
-/+ $0.01 slippage, less the exit half-spread); target = plan()["target"] (computed from the candle close, as live; fill
at the target less the exit half-spread); else the 15:55 close less the exit half-spread. Stop and target in the same
minute = stop. Skip when the entry is already through the stop or |entry - stop| < $0.05. One position at a time.
Fee 0.3 bp round trip. Metrics: n, win rate, avg win/loss, expectancy (bp of entry and R), profit factor, max drawdown
(cumulative R), session bootstrap 95% CI (10,000 resamples by day), matched random-side control (200 runs: same entry
times, side flipped at random, stop and target mirrored around the entry minute's open at the same distances).
PASS (research): n >= 150 AND mean bp > 0 AND CI low > 0 AND PF >= 1.10 AND mean > random-side p90 AND t >= 3.0.
Sealed (only after a research PASS): mean > 0 AND CI low > 0 AND PF >= 1.05.
Info (not pass/fail): by level group, by time window, by checklist score, by year, and the 15:55-hold variant.
Usage: python3 backtest_t72.py research|sealed YEAR   (signals and trades for one calendar year, saved)
       python3 backtest_t72.py research|sealed report (stats, controls and verdicts over the saved years)
Chunking by year changes nothing: every day is independent (one position at a time within the day; levels and the daily
EMA use earlier sessions, which load() always includes).
"""
import ast
import hashlib
import json
import os
import re
import sys
import types

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = next(os.path.expanduser(c) for c in ("~/mnt/trading/data", "~/trading/data") if os.path.isdir(os.path.expanduser(c)))
SRC, OUT = os.path.join(DATA, "t41"), os.path.join(DATA, "t72")
os.makedirs(OUT, exist_ok=True)
WINS = {"research": ("2016-01-01", "2021-12-31"), "sealed": ("2022-01-01", "2025-12-31")}
HALF = {2016: (.0053, .0050), 2017: (.0053, .0051), 2018: (.0064, .0058), 2019: (.0063, .0055), 2020: (.0084, .0065),
        2021: (.0073, .0057), 2022: (.0117, .0078), 2023: (.0103, .0055), 2024: (.0145, .0073), 2025: (.0235, .0084),
        2026: (.0172, .0086)}
STOP_SLIP, FEE_RT, MIN_RISK, NRAND, NBOOT = 0.01, 0.3e-4, 0.05, 200, 10000
EARLY = ast.literal_eval(re.search(r"EARLY = (\{.*?\})", open(os.path.join(HERE, "backtest_t12.py")).read(), re.S).group(1))
FOMC = set(json.load(open(os.path.join(SRC, "fomc_days.json")))) if os.path.exists(os.path.join(SRC, "fomc_days.json")) else set()
TESTS = {"T72": "sweep", "T73": "wick_reject"}
KEY = {"PDH", "PDL", "PMH", "PML", "OR5H", "OR5L", "OR15H", "OR15L", "PDC"}


def load_copilot():
    """Import copilot_t72.py (an unchanged copy of the desk's copilot.py) without the desk's runtime modules."""
    for m in ("core", "store", "v4common", "v4exec", "v4risk", "v4store"):
        sys.modules.setdefault(m, types.ModuleType(m))
    sys.path.insert(0, HERE)
    import copilot_t72 as cp
    sha = hashlib.sha256(open(os.path.join(HERE, "copilot_t72.py"), "rb").read()).hexdigest()
    return cp, sha


def load(a, b):
    ys = range(int(a[:4]) - 1, int(b[:4]) + 1)
    parts = [pd.read_parquet(os.path.join(SRC, f"spy_ext_{y}.parquet")) for y in ys if os.path.exists(os.path.join(SRC, f"spy_ext_{y}.parquet"))]
    d = pd.concat(parts, ignore_index=True)
    d["ts"] = pd.to_datetime(d["ts"])
    d = d[d["ts"] < pd.Timestamp(b) + pd.Timedelta(days=1)].drop_duplicates("ts").sort_values("ts")
    d["day"] = d["ts"].dt.strftime("%Y-%m-%d")
    d = d[~d["day"].isin(EARLY)]
    return d.set_index("ts")[["o", "h", "l", "c", "v", "day"]]


def simulate(side, stop, target, fut):
    """fut: (h, l, c) numpy arrays from the entry minute through 15:55. Returns (exit_px_gross, reason, exit index);
    stop and target touched in the same minute = stop."""
    h, l, c = fut
    long_ = side == "long"
    s = np.flatnonzero(l <= stop) if long_ else np.flatnonzero(h >= stop)
    g = np.flatnonzero(h >= target) if long_ else np.flatnonzero(l <= target)
    si = s[0] if len(s) else len(c)
    gi = g[0] if len(g) else len(c)
    if si < len(c) and si <= gi:
        return (stop - STOP_SLIP) if long_ else (stop + STOP_SLIP), "stop", int(si)
    if gi < len(c):
        return target, "target", int(gi)
    return float(c[-1]), "close", len(c) - 1


def trade_row(side, ts_sig, entry_open, stop, target, fut, y, extra):
    """fut = (h, l, c) arrays from the entry minute through 15:55."""
    he, hx = HALF.get(y, HALF[2026])
    long_ = side == "long"
    entry = entry_open + he if long_ else entry_open - he
    risk = abs(entry - stop)
    if risk < MIN_RISK or (long_ and entry <= stop) or (not long_ and entry >= stop):
        return None
    xg, why, xi = simulate(side, stop, target, fut)
    ex = xg - hx if long_ else xg + hx
    pnl = (ex - entry) if long_ else (entry - ex)
    bp = pnl / entry * 1e4 - FEE_RT * 1e4
    return dict(extra, t=ts_sig, side=side, entry=round(entry, 4), stop=stop, target=target, exit=round(ex, 4), why=why,
                bp=bp, r=(pnl - FEE_RT * entry) / risk, risk=risk, xi=xi)


def run(mode, year=None):
    cp, sha = load_copilot()
    a, b = WINS[mode]
    if year is not None:
        a, b = max(a, f"{year}-01-01"), min(b, f"{year}-12-31")
    d = load(a, b)
    days = sorted(dd for dd in d["day"].unique() if a <= dd <= b)
    by = {k: g for k, g in d.groupby("day")}
    allday = sorted(by)
    # daily bars (RTH) for the level map and the daily EMA(20) bias
    rows = []
    for dy in allday:
        r = by[dy].between_time("09:30", "15:59")
        if len(r):
            rows.append((pd.Timestamp(dy), r["o"].iloc[0], r["h"].max(), r["l"].min(), r["c"].iloc[-1], r["v"].sum()))
    daily = pd.DataFrame(rows, columns=["ts", "o", "h", "l", "c", "v"]).set_index("ts")
    out = {k: [] for k in TESTS}
    for dy in days:
        g = by[dy]
        day = pd.Timestamp(dy).date()
        rth = g.between_time("09:30", "15:59")
        if len(rth) < 380:
            continue
        y = day.year
        b5 = cp.resample(rth, 5, day)
        dprior = daily[daily.index.date < day]
        free = {k: None for k in TESTS}                  # one position at a time: next signal after the exit minute
        ev = {"fomc": dy in FOMC, "cpi": None, "jobs": None, "opex": cp.opex_day(day), "known": False, "notes": [],
              "news_window": False}
        for k in range(2, len(b5)):
            t0 = b5.index[k]
            end = t0 + pd.Timedelta(minutes=5)
            hm = end.strftime("%H:%M")
            if hm < "09:45" or hm > "15:30":
                continue
            bk = b5.iloc[:k + 1]
            m1 = g[g.index < end]
            lv = cp.levels(dprior, m1, m1.between_time("09:30", "15:59"), day)
            hits = [h for h in cp.detect(bk, lv) if h["pattern"] in TESTS.values()]
            if not hits:
                continue
            price = float(bk["c"].iloc[-1])
            rr = rth[rth.index >= end]
            rr = rr[rr.index <= pd.Timestamp(f"{dy} 15:55")]
            if len(rr) < 2:
                continue
            vw = cp.vwap(m1.between_time("09:30", "15:59"))
            ema = cp._ema20_daily(dprior, price, day)
            now = end.to_pydatetime()
            for test, pat in TESTS.items():
                h = next((x for x in hits if x["pattern"] == pat), None)
                if h is None or (free[test] is not None and end <= free[test]):
                    continue
                pl = cp.plan(h, price, lv)
                if pl is None:
                    continue
                chk = cp.checklist(h, bk, ema, price, vw, now, ev)
                lvl = (h.get("level") or {}).get("name", "")
                extra = {"day": dy, "year": y, "level": lvl, "level_group": "key" if lvl in KEY else ("vwap" if lvl == "VWAP" else
                         ("round" if lvl.startswith("$") else "swing")), "hm": hm, "score": sum(1 for v in chk.values() if v),
                         "fomc": dy in FOMC}
                fut = (rr["h"].to_numpy(), rr["l"].to_numpy(), rr["c"].to_numpy())
                tr = trade_row(h["side"], end, float(rr["o"].iloc[0]), h["stop"], pl["target"], fut, y, extra)
                if tr is None:
                    continue
                out[test].append(tr)
                free[test] = rr.index[tr["xi"]] + pd.Timedelta(minutes=1)      # the exit minute (one position at a time)
    return {k: pd.DataFrame(v) for k, v in out.items()}, sha, d, by


def stats(t):
    if not len(t):
        return {"n": 0}
    w, l = t[t.bp > 0], t[t.bp <= 0]
    pf = w.bp.sum() / -l.bp.sum() if len(l) and l.bp.sum() < 0 else float("inf")
    cum = t.r.cumsum()
    dd = float((cum - cum.cummax()).min())
    per = t.groupby("day").bp.sum()
    nday = len(per)
    rng = np.random.default_rng(72)
    cnt = t.groupby("day").size()
    boots = []
    days = per.index.to_numpy()
    for _ in range(NBOOT):
        s = rng.choice(len(days), len(days))
        boots.append(per.to_numpy()[s].sum() / cnt.to_numpy()[s].sum())
    lo, hi = np.percentile(boots, [2.5, 97.5])
    tstat = t.bp.mean() / (t.bp.std(ddof=1) / np.sqrt(len(t))) if len(t) > 1 else 0.0
    return {"n": int(len(t)), "days": int(nday), "win": round(100 * len(w) / len(t), 1), "avg_win_bp": round(w.bp.mean(), 2) if len(w) else None,
            "avg_loss_bp": round(l.bp.mean(), 2) if len(l) else None, "mean_bp": round(t.bp.mean(), 3), "mean_r": round(t.r.mean(), 3),
            "pf": round(pf, 3), "max_dd_r": round(dd, 2), "ci": [round(lo, 3), round(hi, 3)], "t": round(float(tstat), 2),
            "exits": t.why.value_counts().to_dict()}


def random_side(t, by):
    """Same entry minutes; side flipped at random; stop and target mirrored at the same distances from the signal close."""
    rng = np.random.default_rng(7272)
    means = []
    rows = t.to_dict("records")
    futs = {}
    for i, r in enumerate(rows):
        g = by[r["day"]]
        rr = g.between_time("09:30", "15:59")
        rr = rr[(rr.index >= r["t"]) & (rr.index <= pd.Timestamp(f"{r['day']} 15:55"))]
        futs[i] = (float(rr["o"].iloc[0]), (rr["h"].to_numpy(), rr["l"].to_numpy(), rr["c"].to_numpy()))
    for _ in range(NRAND):
        bps = []
        for i, r in enumerate(rows):
            flip = rng.random() < 0.5
            if not flip:
                bps.append(r["bp"])
                continue
            o, rr = futs[i]
            ref = o                                  # mirror around the entry open
            side = "short" if r["side"] == "long" else "long"
            stop = ref + (ref - r["stop"])
            tgt = ref + (ref - r["target"])
            tr = trade_row(side, r["t"], o, round(stop, 2), round(tgt, 2), rr, r["year"], {})
            bps.append(tr["bp"] if tr else r["bp"])
        means.append(float(np.mean(bps)))
    return {"p50": round(float(np.percentile(means, 50)), 3), "p90": round(float(np.percentile(means, 90)), 3)}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "research"
    arg = sys.argv[2] if len(sys.argv) > 2 else "report"
    a, b = WINS[mode]
    years = list(range(int(a[:4]), int(b[:4]) + 1))
    if arg != "report":
        res, sha, _, _ = run(mode, int(arg))
        for test, t in res.items():
            t.to_parquet(os.path.join(OUT, f"{test.lower()}_{mode}_{arg}.parquet"))
            print(test, arg, len(t), "trades", f"mean {t.bp.mean():.2f} bp" if len(t) else "")
        return
    missing = [y for y in years if not os.path.exists(os.path.join(OUT, f"t72_{mode}_{y}.parquet"))]
    if missing:
        sys.exit(f"run these years first: {missing}")
    _, sha = load_copilot()
    d = load(a, b)
    by = {k: g for k, g in d.groupby("day")}
    res = {test: pd.concat([pd.read_parquet(os.path.join(OUT, f"{test.lower()}_{mode}_{y}.parquet")) for y in years], ignore_index=True)
           for test in TESTS}
    rep = {"mode": mode, "copilot_sha256": sha, "trials": {"T72": 100, "T73": 101}}
    for test, t in res.items():
        t.to_parquet(os.path.join(OUT, f"{test.lower()}_{mode}_trades.parquet"))
        s = stats(t)
        if s["n"]:
            rnd = random_side(t, by)
            s["random_side"] = rnd
            if mode == "research":
                ok = (s["n"] >= 150 and s["mean_bp"] > 0 and s["ci"][0] > 0 and s["pf"] >= 1.10 and s["mean_bp"] > rnd["p90"]
                      and s["t"] >= 3.0)
            else:
                ok = s["mean_bp"] > 0 and s["ci"][0] > 0 and s["pf"] >= 1.05
            s["verdict"] = "PASS" if ok else "FAIL"
            info = {}
            for col in ("level_group", "year", "score", "fomc"):
                info[col] = {str(k): {"n": int(len(g)), "mean_bp": round(g.bp.mean(), 2), "win": round(100 * (g.bp > 0).mean(), 1)}
                             for k, g in t.groupby(col)}
            win = pd.cut(t.hm.map(lambda s: int(s[:2]) * 60 + int(s[3:])), [0, 690, 810, 2000], labels=["09:45-11:30", "11:30-13:30", "13:30-15:30"])
            info["window"] = {str(k): {"n": int(len(g)), "mean_bp": round(g.bp.mean(), 2)} for k, g in t.groupby(win, observed=True)}
            s["info"] = info
        else:
            s["verdict"] = "FAIL (no trades)"
        rep[test] = s
    txt = json.dumps(rep, indent=1, default=str)
    open(os.path.join(OUT, f"t72_t73_{mode}.json"), "w").write(txt)
    print(txt)


if __name__ == "__main__":
    main()
