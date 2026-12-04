"""T70: friend's "noon lotto into power hour" on SPY 0DTE options (SPX proxy; Alpaca has no SPX options).
Prereg: TradingVault/Research/2026-11-13-t70-prereg.md (trials 96-97). Rules fixed there; do not tune.
T70a: at 12:00 ET buy 1 call (first strike >= S*1.005) + 1 put (last strike <= S*0.995), S = SPY close 11:59; sell both at 15:00.
T70b: same strike rule, buy only the side of the 09:30->11:59 SPY move (call if up, put if down; skip if flat).
Prices: last option trade at/before the minute (entry within 5 min, exit within 30 min; none at exit = worthless 0).
Costs: T45 MODELED half-spread max(2% of price, $0.005) on entry and exit.
Usage: python3 backtest_t70.py test | holdout
"""
import sys, os, glob, json, datetime as dt
import numpy as np, pandas as pd
MODE = sys.argv[1] if len(sys.argv) > 1 else ""
if MODE not in ("test", "holdout"): raise SystemExit(__doc__)
D = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data")
OUT = os.path.join(D, "t70"); os.makedirs(OUT, exist_ok=True)
WIN = {"test": ("2024-02-01", "2025-12-31"), "holdout": ("2026-01-02", "2026-11-10")}[MODE]
E, X, XC, OTM = 720, 900, 959, 0.005          # 12:00, 15:00, 15:59 (info), 0.5% out of the money
hs = lambda p: np.maximum(0.02 * p, 0.005)

def spy_bars():
    s = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(os.path.join(D, "t40", "spy_202[4-9].parquet")))])
    s["ts"] = pd.to_datetime(s["ts"]); s["day"], s["m"] = s["ts"].dt.date, s["ts"].dt.hour * 60 + s["ts"].dt.minute
    return {d: g.set_index("m") for d, g in s.groupby("day")}

def last_px(ser, m, lim):
    w = ser.loc[max(m - lim, 0):m].dropna()
    return float(w.iloc[-1]) if len(w) else np.nan

def run():
    S = spy_bars(); lo, hi = pd.Timestamp(WIN[0]).date(), pd.Timestamp(WIN[1]).date(); rows = []
    for f in sorted(glob.glob(os.path.join(D, "t45", "opt_*.parquet"))):
        o = pd.read_parquet(f); o["ts"] = pd.to_datetime(o["ts"])
        o["exp"] = pd.to_datetime("20" + o["symbol"].str[3:9], format="%Y%m%d").dt.date
        o["day"], o["m"] = o["ts"].dt.date, o["ts"].dt.hour * 60 + o["ts"].dt.minute
        o = o[(o["exp"] == o["day"]) & (o["day"] >= lo) & (o["day"] <= hi) & (o["m"] >= 570) & (o["m"] <= 959)]
        for d, g in o.groupby("day"):
            if d not in S or 719 not in S[d].index or 570 not in S[d].index: continue
            sp = float(S[d].loc[719, "c"]); op = float(S[d].loc[570, "o"])
            pv = g.pivot_table(index="m", columns="symbol", values="c", aggfunc="last")
            k = pd.Series(pv.columns.str[10:].astype(int) / 1000, index=pv.columns); cp = pv.columns.str[9]
            calls = k[(cp == "C") & (k >= sp * (1 + OTM))].sort_values(); puts = k[(cp == "P") & (k <= sp * (1 - OTM))].sort_values()
            if not len(calls) or not len(puts): continue
            leg = {}
            for side, sym in (("C", calls.index[0]), ("P", puts.index[-1])):
                ser = pv[sym]; e = last_px(ser, E, 5)
                if not e > 0: leg = None; break
                x = last_px(ser, X, 30); x = 0.0 if np.isnan(x) else x
                xc = last_px(ser, XC, 30); xc = 0.0 if np.isnan(xc) else xc
                hit2 = bool(((ser.loc[E + 1:X] >= 2 * e)).any())
                leg[side] = dict(k=float(k[sym]), e=e, x=x, xc=xc, hit2=hit2,
                                 cost=e + float(hs(e)), val=max(x - float(hs(x)), 0.0) if x > 0 else 0.0,
                                 valc=max(xc - float(hs(xc)), 0.0) if xc > 0 else 0.0)
            if leg: rows.append(dict(day=d, spot=sp, move=np.sign(sp - op), C=leg["C"], P=leg["P"]))
        print(os.path.basename(f), len(rows), flush=True)
    return rows

def stats(r, name, rng, dirs=None):
    r = np.asarray(r); n = len(r); w, l = r[r > 0], r[r <= 0]
    bs = [r[rng.integers(0, n, n)].mean() for _ in range(10000)]; lo, hi = np.percentile(bs, [2.5, 97.5])
    out = dict(name=name, n=n, win=float((r > 0).mean()), avg_win=float(w.mean()) if len(w) else 0, avg_loss=float(l.mean()) if len(l) else 0,
               mean=float(r.mean()), median=float(np.median(r)), ci=[float(lo), float(hi)], p_ge_100=float((r >= 1).mean()), p_ge_300=float((r >= 3).mean()), best=float(r.max()))
    print(f"\n== {name} ==  days {n}\n win {out['win']:.1%}  avg win {out['avg_win']:+.0%}  avg loss {out['avg_loss']:+.0%}  median {out['median']:+.0%}  best {out['best']:+.0%}")
    print(f" EXPECTANCY {out['mean']:+.1%} of premium per day (CI95 {lo:+.1%}..{hi:+.1%})  | >=+100% on {out['p_ge_100']:.1%} of days, >=+300% on {out['p_ge_300']:.1%}")
    return out

if __name__ == "__main__":
    rng = np.random.default_rng(70); R = run(); res = {}
    a = [(t["C"]["val"] + t["P"]["val"]) / (t["C"]["cost"] + t["P"]["cost"]) - 1 for t in R]
    res["a"] = stats(a, "T70a noon strangle 0.5% OTM, sell 15:00 (MODELED spread)", rng)
    res["a"]["pass"] = res["a"]["n"] >= 200 and res["a"]["mean"] > 0 and res["a"]["ci"][0] > 0
    B = [t for t in R if t["move"] != 0]
    side = lambda t, s: t["C"] if s > 0 else t["P"]
    b = [side(t, t["move"])["val"] / side(t, t["move"])["cost"] - 1 for t in B]
    res["b"] = stats(b, "T70b noon, buy the morning's direction, sell 15:00", rng)
    rs = [np.mean([side(t, s)["val"] / side(t, s)["cost"] - 1 for t, s in zip(B, rng.choice([-1, 1], len(B)))]) for _ in range(2000)]
    res["b"]["rand_p90"] = float(np.percentile(rs, 90)); print(f" random-side p90 {res['b']['rand_p90']:+.1%}")
    res["b"]["pass"] = res["b"]["n"] >= 200 and res["b"]["mean"] > 0 and res["b"]["ci"][0] > 0 and res["b"]["mean"] > res["b"]["rand_p90"]
    # info only (not pass/fail): hold to 15:59, +100% take-profit, per-side, by year
    ic = [(t["C"]["valc"] + t["P"]["valc"]) / (t["C"]["cost"] + t["P"]["cost"]) - 1 for t in R]
    tp = [sum((2 * L["e"] - hs(2 * L["e"])) if L["hit2"] else L["val"] for L in (t["C"], t["P"])) / (t["C"]["cost"] + t["P"]["cost"]) - 1 for t in R]
    print(f"\nINFO a held to 15:59: {np.mean(ic):+.1%} | a with +100% take-profit per leg: {np.mean(tp):+.1%}")
    print(f"INFO calls alone {np.mean([t['C']['val']/t['C']['cost']-1 for t in R]):+.1%}, puts alone {np.mean([t['P']['val']/t['P']['cost']-1 for t in R]):+.1%}")
    print("INFO by year (a):", {y: round(float(np.mean([v for v, t in zip(a, R) if t['day'].year == y])), 3) for y in sorted({t['day'].year for t in R})})
    print("INFO avg premium paid per strangle $", round(float(np.mean([(t['C']['cost'] + t['P']['cost']) * 100 for t in R])), 2))
    print("\nVERDICT T70a:", "PASS" if res["a"]["pass"] else "FAIL", "| T70b:", "PASS" if res["b"]["pass"] else "FAIL")
    json.dump(res, open(os.path.join(OUT, f"t70_{MODE}.json"), "w"), indent=1, default=str)
