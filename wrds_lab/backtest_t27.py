"""T27: the noise band (T12a, SPY long/short) at the paper's size, under the desk's risk rules.

Pre-registration: TradingVault/Research/2026-11-11-t27-t29-prereg.md (+ "T27 implementation notes", fixed before
any 2026 data). Signals, fills and costs are T12a's (backtest_t12.py); only the size and the desk rules change.
Usage:
    python3 backtest_t27.py validate     # code check: L = 1, rules off, must reproduce T12a 2022-2025 (< 0.01 bp/day)
    python3 backtest_t27.py insample     # information: full T27 rules on 2003-2021 and 2022-2025 (IN-SAMPLE)
    python3 backtest_t27.py fresh        # THE TEST, once: 2026 (needs pull_t27.py)
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("T56_DATA", "t56")
import backtest_t56 as b56  # noqa: E402

DATA = os.path.dirname(b56.D)
NCHK, COMM, SPY = 12, 0.0035, 84398
EARLY = None                       # filled from backtest_t12 (same list) in load()
CAP_DAY, CAP_BET, DD_HALF, DD_STOP, PAUSE, BLOCK = 0.03, 0.03, 0.08, 0.15, 20, 20


def daily_spy(sources):
    parts = []
    for src in sources:
        d = b56.f64(pd.read_parquet(src))
        d = d[d["permno"].astype(int) == SPY][["date", "prc", "ret"]] if "permno" in d else d[["date", "prc", "ret"]]
        parts.append(d)
    s = pd.concat(parts).drop_duplicates("date", keep="last").set_index("date").sort_index()
    p, r = s["prc"].abs(), s["ret"]
    div = (p.shift(1) * (1 + r) - p).where(lambda x: (x > 0.01) & (x < 10.0), 0.0)
    return p.shift(1) - div, r.rolling(14).std().shift(1)


def load(day_files, daily_sources):
    import backtest_t12 as b12
    q = pd.concat([pd.read_parquet(f) for f in day_files], ignore_index=True)
    q["date"] = pd.to_datetime(q["date"])
    q = q[~q["date"].dt.strftime("%Y-%m-%d").isin(b12.EARLY)].drop_duplicates("date").sort_values("date").reset_index(drop=True)
    late = np.nansum(np.stack([q.get(f"v_{b}", pd.Series(np.nan, index=q.index)).fillna(0) for b in range(8, 13)], 1), 1)
    q = q[late > 0].reset_index(drop=True)                     # any session with no trades after 13:30 (early close)
    pc, sd = daily_spy(daily_sources)
    q["prev_close"] = q["date"].map(pc)
    q["sd14"] = q["date"].map(sd)
    return q


def run(q, start, end, lev=True, rules=True, e0=3000.0, cost_mult=1.0):
    """Dollar simulation. lev=False -> L = 1. rules=False -> no daily stop, one-bet cap or throttle.
    Returns daily table (date, equity_open, pnl, ret, L, mult) and trades."""
    pre = np.stack([(q[f"pre_{k}_bid"] + q[f"pre_{k}_ask"]) / 2 for k in range(NCHK)], axis=1)
    opn = ((q["open_bid"] + q["open_ask"]) / 2).to_numpy()
    move = np.abs(pre / opn[:, None] - 1)
    pv = np.stack([q.get(f"pv_{b}", pd.Series(np.nan, index=q.index)).fillna(0) for b in range(13)], axis=1)
    vv = np.stack([q.get(f"v_{b}", pd.Series(np.nan, index=q.index)).fillna(0) for b in range(13)], axis=1)
    cv = np.cumsum(vv, axis=1)[:, :NCHK]
    vwap = np.cumsum(pv, axis=1)[:, :NCHK] / np.where(cv > 0, cv, np.nan)
    need = ["open_bid", "open_ask", "close_bid", "close_ask", "prev_close"] + [f"{s}_{k}_{x}" for s in ("pre", "post")
                                                                              for k in range(NCHK) for x in ("bid", "ask")]
    valid = q[need].notna().all(axis=1).to_numpy() & np.isfinite(vwap).all(axis=1)
    E, peak, state, cnt, blk_pnl = e0, e0, "full", 0, 0.0
    hist, days, trades = [], [], []
    for i in range(len(q)):
        if not valid[i]:
            continue
        prior = hist[-14:]
        hist.append(i)
        if len(prior) < 10:
            continue
        date = q.at[i, "date"]
        if date < start or date > end:
            continue
        sd = q.at[i, "sd14"]
        L = min(4.0, 0.02 / sd) if (lev and np.isfinite(sd) and sd > 0) else 1.0
        mult = {"full": 1.0, "half": 0.5, "paused": 0.0}[state] if rules else 1.0
        sig = move[prior].mean(axis=0)
        o, pc = opn[i], q.at[i, "prev_close"]
        up, lo = max(o, pc) * (1 + sig), min(o, pc) * (1 - sig)
        row = q.iloc[i]
        e_day, real, blocked = E, 0.0, False
        pos, sh, ent = 0, 0.0, None

        def fill(k, side):
            b, a = row[f"post_{k}_bid"], row[f"post_{k}_ask"]
            half = (a - b) / 2
            return (a + (cost_mult - 1) * half) if side > 0 else (b - (cost_mult - 1) * half)

        def close(k, buy, sell):
            nonlocal pos, real
            c = 2 * COMM * cost_mult
            pnl = sh * ((sell - ent[0] - c) if pos > 0 else (ent[1] - buy - c))
            real += pnl
            trades.append({"date": date, "dir": pos, "k_in": ent[2], "k_out": k, "shares": sh, "pnl": pnl,
                           "notional": sh * (ent[0] if pos > 0 else ent[1]), "L": L, "mult": mult})
            pos = 0

        for k in range(NCHK):
            p = pre[i, k]
            if pos > 0 and p < max(up[k], vwap[i, k]):
                close(k, fill(k, +1), fill(k, -1))
            elif pos < 0 and p > min(lo[k], vwap[i, k]):
                close(k, fill(k, +1), fill(k, -1))
            if rules and not blocked:
                opn_pnl = 0.0 if pos == 0 else sh * ((p - ent[0]) if pos > 0 else (ent[1] - p))
                if real + opn_pnl <= -CAP_DAY * e_day:
                    blocked = True
            if pos == 0 and not blocked and mult > 0:
                d = 1 if p > up[k] else (-1 if p < lo[k] else 0)
                if d:
                    eb, es = fill(k, +1), fill(k, -1)
                    px = eb if d > 0 else es
                    shares = L * mult * e_day / px
                    if rules:
                        stop = max(up[k], vwap[i, k]) if d > 0 else min(lo[k], vwap[i, k])
                        risk = abs(px - stop)
                        if risk > 0 and shares * risk > CAP_BET * e_day:
                            shares = CAP_BET * e_day / risk
                    pos, sh, ent = d, shares, (eb, es, k)
        if pos != 0:
            b, a = row["close_bid"], row["close_ask"]
            half = (a - b) / 2
            close(NCHK, a + (cost_mult - 1) * half, b - (cost_mult - 1) * half)
        E = e_day + real
        days.append({"date": date, "equity_open": e_day, "pnl": real, "ret": real / e_day, "L": L, "mult": mult,
                     "blocked": blocked, "state": state})
        if rules:                                   # throttle, end of day (prereg rule c + implementation notes)
            if state == "paused":
                cnt += 1
                if cnt >= PAUSE:
                    state, cnt, blk_pnl, peak = "half", 0, 0.0, E
            else:
                peak = max(peak, E)
                dd = E / peak - 1
                if state == "half":
                    cnt += 1
                    blk_pnl += real
                if dd <= -DD_STOP:
                    state, cnt = "paused", 0
                elif state == "full" and dd <= -DD_HALF:
                    state, cnt, blk_pnl = "half", 0, 0.0
                elif state == "half":
                    if E >= peak:
                        state = "full"
                    elif cnt >= BLOCK:
                        state, cnt, blk_pnl = ("full", 0, 0.0) if blk_pnl > 0 else ("half", 0, 0.0)
    return pd.DataFrame(days), pd.DataFrame(trades)


def stats(d, e0=3000.0):
    if d.empty:
        return {}
    eq = e0 + d["pnl"].cumsum()
    yrs = len(d) / 252
    return {"days": int(len(d)), "dollars": float(eq.iloc[-1] - e0), "dollars_per_year": float((eq.iloc[-1] - e0) / yrs),
            "cagr": float((eq.iloc[-1] / e0) ** (1 / yrs) - 1), "worst_drop": float((eq / eq.cummax().clip(lower=e0) - 1).min()),
            "mean_bp_day": float(d["ret"].mean() * 1e4), "avg_L": float(d["L"].mean()),
            "days_blocked": int(d["blocked"].sum()), "days_half": int((d["mult"] == 0.5).sum()),
            "days_paused": int((d["mult"] == 0).sum())}


def main(mode):
    import backtest_t12 as b12  # noqa: F401  (EARLY list)
    t12, t12s, t12f = (os.path.join(DATA, x) for x in ("t12", "t12_sealed", "t12_fresh"))
    files = lambda d: sorted(os.path.join(d, f) for f in os.listdir(d) if f.startswith("day_") and f.endswith(".parquet"))  # noqa: E731
    if mode == "validate":
        q = load(files(t12s), [os.path.join(DATA, "t6_sealed", "dsf.parquet")])
        d, _ = run(q, pd.Timestamp("2022-01-01"), pd.Timestamp("2025-12-31"), lev=False, rules=False)
        import subprocess
        tmp = os.path.join(DATA, "t12_sealed", "results", "t12a_daily_ref.parquet")
        code = ("import backtest_t12 as b; q = b.load(); tr, d, _ = b.simulate(q, long_short=True); "
                f"d.rename('r').to_frame().to_parquet({tmp!r})")
        subprocess.run([sys.executable, "-c", code], cwd=HERE, check=True,
                       env={**os.environ, "T12_SEALED": "1", "T56_DATA": "t6_sealed"})
        dref = pd.read_parquet(tmp)["r"]
        ref = pd.Series(dref.to_numpy(), index=pd.DatetimeIndex(dref.index))
        mine = d.set_index("date")["ret"]
        j = ref.index.intersection(mine.index)
        diff = float((ref.reindex(j) - mine.reindex(j)).abs().max() * 1e4)
        out = {"days_ref": int(len(ref)), "days_mine": int(len(mine)), "days_common": int(len(j)), "max_diff_bp": diff,
               "pass": bool(diff < 0.01 and len(j) == len(ref))}
    elif mode == "insample":
        out = {}
        for name, fl, src, a, b in (("2003-2021", files(t12), [os.path.join(DATA, "t56", "dsf.parquet")], "2003-01-01", "2021-12-31"),
                                    ("2022-2025", files(t12s), [os.path.join(DATA, "t6_sealed", "dsf.parquet")], "2022-01-01", "2025-12-31")):
            q = load(fl, src)
            res = {}
            for lab, lev, rules in (("T12a_1x_raw", False, False), ("T12a_1x_rules", False, True),
                                    ("T27_paper_size_raw", True, False), ("T27", True, True)):
                d, _ = run(q, pd.Timestamp(a), pd.Timestamp(b), lev=lev, rules=rules)
                res[lab] = stats(d)
            out[name + " (IN-SAMPLE: the leverage line was seen in T12's report)"] = res
    elif mode == "fresh":
        q = load(files(t12s)[-1:] + files(t12f), [os.path.join(DATA, "t6_sealed", "dsf.parquet"),
                                                   os.path.join(t12f, "spy_daily.parquet")])
        a, b = pd.Timestamp("2026-01-01"), pd.Timestamp("2026-12-31")
        dT, tT = run(q, a, b, lev=True, rules=True)
        dP, _ = run(q, a, b, lev=False, rules=True)
        dR, tR = run(q, a, b, lev=False, rules=False)
        rng = np.random.default_rng(27)
        x = dR["ret"].to_numpy()
        wk = pd.DatetimeIndex(dR["date"]).to_period("W").astype(str).to_numpy()
        g = pd.DataFrame({"x": x, "w": wk}).groupby("w")["x"].agg(["sum", "count"])
        idx = rng.integers(0, len(g), size=(2000, len(g)))
        bm = g["sum"].to_numpy()[idx].sum(1) / g["count"].to_numpy()[idx].sum(1)
        src = pd.read_parquet(os.path.join(t12f, "spy_daily.parquet"))["source"].iloc[0]
        sT, sP = stats(dT), stats(dP)
        out = {"test": "T27 fresh (run once)", "window": f"{dT['date'].min():%Y-%m-%d}..{dT['date'].max():%Y-%m-%d}",
               "daily_source": src, "T27": sT, "T12a_1x_same_rules": sP, "T12a_1x_raw_info": stats(dR),
               "T12a_2026_mean_bp_day_ci90": [float(np.percentile(bm, 5) * 1e4), float(np.percentile(bm, 95) * 1e4)],
               "T27_trades": int(len(tT)),
               "check_1_more_dollars": bool(sT["dollars"] > sP["dollars"]),
               "check_2_worst_drop_within_15pct": bool(sT["worst_drop"] > -0.15)}
        out["pass"] = out["check_1_more_dollars"] and out["check_2_worst_drop_within_15pct"]
        dT.to_parquet(os.path.join(t12f, "t27_daily.parquet"), index=False)
    else:
        raise SystemExit(__doc__)
    print(json.dumps(out, indent=1, default=str))
    rd = os.path.join(DATA, "t12_fresh" if mode == "fresh" else "t12_sealed", "results")
    os.makedirs(rd, exist_ok=True)
    json.dump(out, open(os.path.join(rd, f"t27_{mode}.json"), "w"), indent=1, default=str)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
