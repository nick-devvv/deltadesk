"""T67: 0DTE SPY 0.30-delta $1 credit spread, first-hour direction + 10-EMA/RSI pullback, 25% take-profit. PAPER RESEARCH ONLY.
Pre-registration: TradingVault/Research/2026-11-12-t67-prereg.md.  Usage: test"""
import glob
import json
import math
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
MODE = sys.argv[1] if len(sys.argv) > 1 else ""
sys.argv = [sys.argv[0], "test"]
import backtest_t45 as t45  # noqa: E402

OUT = os.path.join(t45.D, "t67")
os.makedirs(OUT, exist_ok=True)
SIG0, SIG1, LASTX, NRAND, NBOOT = 630, 840, 955, 200, 10000
YEAR_MIN = 390 * 252


def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs(S, K, T, sig, call):
    if sig <= 0 or T <= 0:
        return max(S - K, 0) if call else max(K - S, 0)
    d1 = (math.log(S / K) + 0.5 * sig * sig * T) / (sig * math.sqrt(T))
    d2 = d1 - sig * math.sqrt(T)
    return S * ncdf(d1) - K * ncdf(d2) if call else K * ncdf(-d2) - S * ncdf(-d1)


def delta(S, K, T, price, call):
    intr = max(S - K, 0) if call else max(K - S, 0)
    if not (price > intr + 1e-4):
        return None
    lo, hi = 1e-3, 5.0
    if bs(S, K, T, hi, call) < price:
        return None
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        if bs(S, K, T, mid, call) < price:
            lo = mid
        else:
            hi = mid
    sig = 0.5 * (lo + hi)
    d1 = (math.log(S / K) + 0.5 * sig * sig * T) / (sig * math.sqrt(T))
    return ncdf(d1) if call else ncdf(d1) - 1


def opens():
    s = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(os.path.join(t45.D, "t40", "spy_202[4-9].parquet")))])
    s["ts"] = pd.to_datetime(s["ts"])
    s = s[(s["ts"].dt.hour == 9) & (s["ts"].dt.minute == 30)]
    return dict(zip(s["ts"].dt.date, s["o"].astype(float)))


def signal(S, op):
    """S: Series minute->close (09:30..15:59). Returns (side, entry minute) or (0, None)."""
    if not np.isfinite(S.get(629, np.nan)) or op is None:
        return 0, None
    side = 1 if S[629] > op else (-1 if S[629] < op else 0)
    if not side:
        return 0, None
    c = S.ffill()
    ema = c.ewm(span=10, adjust=False).mean()
    d = c.diff()
    up, dn = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean(), (-d).clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    pulled = False
    for m in range(SIG0, SIG1 + 1):
        if not np.isfinite(c[m]):
            continue
        if side > 0:
            if c[m] < ema[m]:
                pulled = True
            elif pulled and c[m] > ema[m] and rsi[m] > 50:
                return side, m + 1
        else:
            if c[m] > ema[m]:
                pulled = True
            elif pulled and c[m] < ema[m] and rsi[m] < 50:
                return side, m + 1
    return 0, None


def trade(ex, side, em, spy, book, mult=1.0):
    if ex not in book or ex not in book[ex]:
        return None, "no_bars"
    X = book[ex][ex].ffill(limit=5)
    S = spy[ex].get(em, np.nan)
    if not np.isfinite(S) or em not in X.index:
        return None, "no_spy"
    c, p = t45.legs(X.loc[em])
    T = (960 - em) / YEAR_MIN
    legs, call = (c[c.index > S], True) if side < 0 else (p[p.index < S], False)
    best = None
    for K, px in legs.items():
        dl = delta(S, K, T, px, call)
        if dl is None:
            continue
        if best is None or abs(abs(dl) - 0.30) < abs(abs(best[2]) - 0.30):
            best = (K, px, dl)
    if best is None:
        return None, "no_delta"
    ks, ps, dl = best
    kl = ks + 1 if call else ks - 1
    if kl not in legs.index:
        return None, "no_long_leg"
    pl = legs[kl]
    credit = (ps - t45.hs(ps, mult)) - (pl + t45.hs(pl, mult))
    if credit < 0.05:
        return None, "credit_lt_5c"
    fmt = lambda K: f"SPY{ex:%y%m%d}{'C' if call else 'P'}{int(round(K * 1000)):08d}"  # noqa: E731
    xs = X[fmt(ks)] if fmt(ks) in X else pd.Series(np.nan, index=X.index)
    xl = X[fmt(kl)] if fmt(kl) in X else pd.Series(np.nan, index=X.index)
    mins = np.arange(em + 1, LASTX + 1)
    vs, vl = xs.reindex(mins).values, xl.reindex(mins).values
    cost = (vs + t45.hs(vs, mult)) - np.maximum(vl - t45.hs(vl, mult), 0)
    hit = np.where(np.isfinite(cost) & (cost <= 0.75 * credit))[0]
    if len(hit):
        pnl, tp = credit - cost[hit[0]], True
    else:
        send = spy[ex].dropna().iloc[-1]
        val = min(1.0, max(send - ks, 0)) if call else min(1.0, max(ks - send, 0))
        pnl, tp = credit - val, False
    return dict(ex=str(ex), side=side, em=em, ks=ks, delta=dl, credit=credit, pnl=pnl, r=pnl / (1 - credit), tp=tp), "ok"


def main():
    rng = np.random.default_rng(67)
    spy, prev, book, exps = t45.load()
    op = opens()
    sig = {ex: signal(spy[ex], op.get(ex)) for ex in exps if ex in spy}
    rows, skip, rows2 = [], {}, []
    for ex, (side, em) in sig.items():
        if not side:
            skip["no_signal"] = skip.get("no_signal", 0) + 1
            continue
        r, why = trade(ex, side, em, spy, book)
        if r is None:
            skip[why] = skip.get(why, 0) + 1
            continue
        rows.append(r)
        r2, _ = trade(ex, side, em, spy, book, mult=2.0)
        if r2 is not None:
            rows2.append(r2["r"])
    tr = pd.DataFrame(rows)
    R = tr["r"].to_numpy()
    bt = np.array([R[rng.integers(0, len(R), len(R))].mean() for _ in range(NBOOT)])
    rnd = []
    for _ in range(NRAND):
        rr = []
        for ex, em in zip(tr["ex"], tr["em"]):
            exd = pd.Timestamp(ex).date()
            x, _ = trade(exd, 1 if rng.random() < 0.5 else -1, em, spy, book)
            if x is not None:
                rr.append(x["r"])
        rnd.append(np.mean(rr))
    yr = tr["ex"].str[:4]
    w, lo_ = tr[tr.pnl > 0], tr[tr.pnl <= 0]
    res = {"window": t45.WIN, "days": len(sig), "trades": int(len(tr)), "skipped": skip, "win_rate": float((tr.pnl > 0).mean()),
           "tp_rate": float(tr.tp.mean()), "avg_credit": float(tr.credit.mean()), "avg_delta": float(tr.delta.abs().mean()),
           "avg_win_usd": float(100 * w.pnl.mean()), "avg_loss_usd": float(100 * lo_.pnl.mean()), "worst_trade_usd": float(100 * tr.pnl.min()),
           "expectancy_pct_maxloss": float(R.mean()), "ci95": [float(np.percentile(bt, 2.5)), float(np.percentile(bt, 97.5))],
           "expectancy_2x": float(np.mean(rows2)), "by_year": {y: float(tr.r[yr == y].mean()) for y in sorted(set(yr))},
           "random_p50": float(np.percentile(rnd, 50)), "random_p90": float(np.percentile(rnd, 90)),
           "usd_per_year_one_spread": float(100 * tr.pnl.sum() / (len(sig) / 252)),
           "puts_r": float(tr.r[tr.side > 0].mean()), "calls_r": float(tr.r[tr.side < 0].mean())}
    by = res["by_year"]
    chk = {"1_ci_above0": res["ci95"][0] > 0, "2_2x_gt0": res["expectancy_2x"] > 0, "3_2024_and_2025_gt0": by.get("2024", -1) > 0 and by.get("2025", -1) > 0,
           "4_above_random_p90": res["expectancy_pct_maxloss"] > res["random_p90"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    tr.to_csv(os.path.join(OUT, "t67_test_trades.csv"), index=False)
    json.dump(res, open(os.path.join(OUT, "t67_test.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if MODE != "test":
        raise SystemExit("test only; holdout after a pass")
    main()
