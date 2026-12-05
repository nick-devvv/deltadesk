"""T68: score posted plans of PrimeTimeOpt (SPY) and RealSPXSniper (SPX -> SPY) on SPY 1-min bars.
Prereg: project doc claude/t68-prereg.md (2026-11-12 21:31 UTC), trials 94-95. Rules are fixed there; do not tune.
Usage: python3 backtest_t68.py inspect | research
"""
import sys, os, csv, datetime as dt, zoneinfo
import numpy as np, pandas as pd
_a = sys.argv; sys.argv = [_a[0]]
import backtest_t41 as t41
sys.argv = _a
ET = zoneinfo.ZoneInfo("America/New_York")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(t41.DATA, "t68"); os.makedirs(OUT, exist_ok=True)

def bars():
    df = pd.read_parquet(os.path.join(t41.DATA, "t40", "spy_2026.parquet"))
    ts = pd.to_datetime(df["ts"])
    df["et"] = ts.dt.tz_localize(ET) if ts.dt.tz is None else ts.dt.tz_convert(ET)  # t40 ts are naive ET
    df = df[(df.et.dt.time >= dt.time(9, 30)) & (df.et.dt.time < dt.time(16, 0))].copy()
    df["d"] = df.et.dt.date
    df["m"] = (df.et.dt.hour - 9) * 60 + df.et.dt.minute - 30
    out = {}
    for d, g in df.groupby("d"):
        if d.isoformat() in t41.EARLY: continue  # half days: session ends 13:00
        a = np.full((390, 4), np.nan)
        a[g.m.values] = g[["o", "h", "l", "c"]].values
        a = pd.DataFrame(a).ffill().bfill().values  # fill rare missing minutes with last price
        out[d] = a
    return out

def half(y):
    eh, xh = t41.HALF.get(y, t41.HALF[max(t41.HALF)])
    return float(eh + xh)  # entry + exit half-spread, $ per share (T41)

def simulate(B, plans, use_t1):
    T = []
    for p in plans:
        d = p["date"]
        if d not in B: continue
        a = B[d]; o, h, l, c = a[:, 0], a[:, 1], a[:, 2], a[:, 3]
        pm = p["post_min"]; start = max(5, int(np.ceil(pm / 5.0)) * 5)   # minutes after 09:30 when a 5-min close may count
        ct, cs, pt, ps, t1c, t1p = p["ct"], p["cs"], p["pt"], p["ps"], p["t1c"], p["t1p"]
        pos = 0; used = {1: ct is None, -1: pt is None}; last_exit = -1
        for i in range(1, 390):
            if pos:
                ex = None
                if i % 5 == 0 and i - 1 >= ek:
                    stop = cs if pos == 1 else ps
                    if (pos == 1 and c[i - 1] < stop) or (pos == -1 and c[i - 1] > stop): ex = (o[i], "stop")
                if ex is None and i == 385: ex = (o[i], "time")
                if ex is None and use_t1:
                    tg = t1c if pos == 1 else t1p
                    if tg is not None and ((pos == 1 and h[i] >= tg) or (pos == -1 and l[i] <= tg)):
                        ex = ((max(tg, o[i]) if pos == 1 else min(tg, o[i])), "target")
                if ex:
                    T.append(dict(date=d, side=pos, ek=ek, xk=i, entry=ep, exit=ex[0], why=ex[1]))
                    pos = 0; last_exit = i
                    if ex[1] != "target": continue
                    continue
            if pos == 0 and i % 5 == 0 and i >= start and i <= 330 and i - 1 >= last_exit:
                for side, lvl in ((1, ct), (-1, pt)):
                    if used[side] or lvl is None: continue
                    if (side == 1 and c[i - 1] > lvl) or (side == -1 and c[i - 1] < lvl):
                        pos, ek, ep, used[side] = side, i, o[i], True
                        if use_t1:
                            tg = t1c if side == 1 else t1p
                            if tg is not None and ((side == 1 and h[i] >= tg) or (side == -1 and l[i] <= tg)):
                                T.append(dict(date=d, side=side, ek=i, xk=i, entry=ep, exit=(max(tg, o[i]) if side == 1 else min(tg, o[i])), why="target"))
                                pos = 0; last_exit = i
                        break
        if pos:
            T.append(dict(date=d, side=pos, ek=ek, xk=389, entry=ep, exit=c[389], why="eod")); pos = 0
    t = pd.DataFrame(T)
    if len(t):
        y = t.date.map(lambda d: d.year)
        cost = (y.map(half) + np.where(t.why == "stop", t41.STOP_SLIP, 0.0)) / t.entry * 1e4 + t41.FEE_RT * 1e4
        t["gross"] = t.side * (t.exit - t.entry) / t.entry * 1e4
        t["move"] = (t.exit - t.entry) / t.entry * 1e4
        t["cost"] = cost; t["net"] = t.gross - cost
    return t

def stats(t, name, rng):
    r = t.net.values; n = len(r)
    w, ls = r[r > 0], r[r <= 0]
    eq = np.cumsum(r); dd = (np.maximum.accumulate(np.r_[0, eq]) - np.r_[0, eq]).max()
    days = t.groupby("date").net.agg(["sum", "count"]).values
    bs = []
    for _ in range(10000):
        k = rng.integers(0, len(days), len(days)); s = days[k].sum(0); bs.append(s[0] / s[1])
    lo, hi = np.percentile(bs, [2.5, 97.5])
    rs = [np.mean(rng.choice([-1, 1], n) * t.move.values - t.cost.values) for _ in range(2000)]
    p90 = np.percentile(rs, 90)
    along = np.mean(t.move.values - t.cost.values)
    pf = w.sum() / -ls.sum() if ls.sum() < 0 else np.inf
    print(f"\n== {name} ==  trades {n} on {t.date.nunique()} days | longs {int((t.side==1).sum())} shorts {int((t.side==-1).sum())}")
    print(f"exits: {t.why.value_counts().to_dict()}")
    print(f"win {len(w)/n:.1%}  avg win {w.mean() if len(w) else 0:+.1f}bp  avg loss {ls.mean() if len(ls) else 0:+.1f}bp  (bp of SPY)")
    print(f"expectancy net {r.mean():+.2f}bp (gross {t.gross.mean():+.2f}, cost {t.cost.mean():.2f})  PF {pf:.2f}  maxDD {dd:.0f}bp")
    print(f"95% CI by day [{lo:+.2f}, {hi:+.2f}]  random-side p90 {p90:+.2f}  always-long {along:+.2f}")
    ok = n >= 30 and r.mean() > 0 and lo > 0 and r.mean() > p90
    print("PASS" if ok else "FAIL", "(n>=30, mean>0, CI low>0, > random p90)")
    return ok

def load_plans(B):
    sd = sorted(B)
    prev_close = {sd[i]: B[sd[i - 1]][389, 3] for i in range(1, len(sd))}
    f = lambda x: float(x) if x not in ("", None) else None
    pm = lambda s: (int(s[:2]) - 9) * 60 + int(s[3:5]) - 30
    A = []
    for r in csv.DictReader(open(os.path.join(HERE, "pto_plans.csv"))):
        d = dt.date.fromisoformat(r["posted_et"][:10])
        ct, cs, pt, sp = f(r["ct"]), f(r["stop_c"]), f(r["pt"]), f(r["stop_p"])
        t1c, t1p = f(r["t1_c"]), f(r["t1_p"])
        if ct is not None and not (cs is not None and cs < ct): ct = None
        if pt is not None and not (sp is not None and sp > pt): pt = None
        if t1c is not None and ct is not None and t1c <= ct: t1c = None
        if t1p is not None and pt is not None and t1p >= pt: t1p = None
        A.append(dict(date=d, post_min=pm(r["posted_et"][11:16]), ct=ct, cs=cs, pt=pt, ps=sp, t1c=t1c, t1p=t1p))
    S, K = [], {0: [], 1: []}
    rows = list(csv.DictReader(open(os.path.join(HERE, "sniper_plans.csv"))))
    exdiv = dt.date(2026, 9, 18)
    for r in rows:
        d = dt.date.fromisoformat(r["date"])
        if f(r["prior_close"]) and d in prev_close: K[int(d >= exdiv)].append(f(r["prior_close"]) / prev_close[d])
    k = {g: float(np.median(v)) for g, v in K.items() if v}
    print("Sniper SPX/SPY k:", {g: round(v, 4) for g, v in k.items()}, "n", {g: len(v) for g, v in K.items()},
          "spread", {g: round(np.ptp(v) / np.median(v) * 1e4, 1) for g, v in K.items() if v}, "bp")
    for r in rows:
        d = dt.date.fromisoformat(r["date"]); kk = k[int(d >= exdiv)]
        g = lambda x: f(r[x]) / kk if f(r[x]) else None
        S.append(dict(date=d, post_min=pm(r["posted_et"]), ct=g("ct"), cs=g("cs"), pt=g("pt"), ps=g("ps"), t1c=None, t1p=None))
    return A, S

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "research"
    if mode == "inspect":
        df = pd.read_parquet(os.path.join(t41.DATA, "t40", "spy_2026.parquet"))
        print(df.dtypes); print(df.head(3)); print(df.tail(2))
        print("HALF", t41.HALF, "STOP_SLIP", t41.STOP_SLIP, "FEE_RT", t41.FEE_RT); sys.exit()
    rng = np.random.default_rng(68)
    B = bars(); A, S = load_plans(B)
    print("bar days", len(B), min(B), "..", max(B))
    for name, plans, t1, fn in (("T68a PrimeTimeOpt (SPY)", A, True, "pto"), ("T68b RealSPXSniper (SPX->SPY)", S, False, "sniper")):
        t = simulate(B, plans, t1)
        print(f"\nplans {len(plans)}, plan days with bars {sum(p['date'] in B for p in plans)}")
        if len(t): t.to_csv(os.path.join(OUT, f"trades_{fn}.csv"), index=False); stats(t, name, rng)
