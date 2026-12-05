"""T62: fast-alpha execution overlay (Concretum QuanTip 2026) on the T12a noise band, SPY 1-minute bars.
Pre-registration: TradingVault/Research/2026-11-12-t62-prereg.md.  Usage: research"""
import json
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.normpath(os.path.join(HERE, "..", "..", "data"))
OUT = os.path.join(DATA, "t62")
os.makedirs(OUT, exist_ok=True)
WIN = sys.argv[1] if len(sys.argv) > 1 else ""
YEARS = {"research": range(2016, 2022), "sealed": range(2022, 2026)}.get(WIN, range(0))
CHK = [30 + 30 * k for k in range(12)]           # minute index of 10:00 ... 15:30 (09:30 = 0)
HALF, COMM, LAST_ENTRY, NRAND, NBOOT = 0.005, 0.0035, 385, 100, 2000
SUBS = {"research": {"2016-17": (2016, 2017), "2018-19": (2018, 2019), "2020-21": (2020, 2021)}}
SPY = 84398


def early_days():
    src = open(os.path.join(HERE, "backtest_t12.py")).read()
    a = src.index("EARLY = {")
    return eval(src[a + 8:src.index("}", a) + 1])  # noqa: S307 (own file, a set literal of dates)


def load():
    bars = pd.concat([pd.read_parquet(os.path.join(DATA, "t40", f"spy_{y}.parquet")) for y in YEARS], ignore_index=True)
    bars["ts"] = pd.to_datetime(bars["ts"])
    bars["d"] = bars["ts"].dt.normalize()
    bars["m"] = (bars["ts"].dt.hour * 60 + bars["ts"].dt.minute) - 570
    bars = bars[(bars["m"] >= 0) & (bars["m"] < 390)]
    early = early_days()
    sub = "t56" if WIN == "research" else "t6_sealed"
    dsf = pd.read_parquet(os.path.join(DATA, sub, "dsf.parquet"), columns=["permno", "date", "prc", "ret"])
    s = dsf[dsf["permno"].astype(int) == SPY].drop_duplicates("date").set_index("date").sort_index()
    p, r = s["prc"].astype(float).abs(), s["ret"].astype(float)
    div = (p.shift(1) * (1 + r) - p).where(lambda x: (x > 0.01) & (x < 10.0), 0.0)
    pc = (p.shift(1) - div)
    days = []
    for d, g in bars.groupby("d"):
        if d.strftime("%Y-%m-%d") in early or d not in pc.index or not np.isfinite(pc.loc[d]):
            continue
        g = g.drop_duplicates("m").set_index("m").reindex(range(390))
        if g["c"].notna().sum() < 370 or np.isnan(g.at[0, "o"]):
            continue
        c = g["c"].ffill().to_numpy(float)
        o = g["o"].fillna(g["c"].shift(1)).ffill().to_numpy(float)
        tp = ((g["h"] + g["l"] + g["c"]) / 3).fillna(0).to_numpy(float)
        v = g["v"].fillna(0).to_numpy(float)
        cv = np.cumsum(v)
        vwap = np.cumsum(tp * v) / np.where(cv > 0, cv, np.nan)
        days.append({"d": d, "o": o, "c": c, "open": o[0], "pc": float(pc.loc[d]), "vwap": vwap})
    return days


def trade_ret(side, px_in, px_out, cm):
    h, c = HALF * cm, COMM * cm
    if side > 0:
        b, s_ = px_in + h, px_out - h
        return (s_ - b - 2 * c) / b
    s_, b = px_in - h, px_out + h
    return (s_ - b - 2 * c) / s_


def wait_fill(D, start, side_needed, nwait=None):
    """First finished 5-min bar from minute `start` whose return has sign side_needed (-1 down, +1 up); or after nwait bars.
    Returns (fill_minute, bars_waited) or (None, None) if it runs past the day."""
    c, j, prev = D["c"], 0, D["c"][start - 1]
    while start + 5 * j + 5 <= 389:
        end = start + 5 * j + 4
        r = c[end] - prev
        if (nwait is None and np.sign(r) == side_needed) or (nwait is not None and j + 1 >= nwait):
            return end + 1, j + 1
        prev, j = c[end], j + 1
    return None, None


def day_run(D, s, mode, cm, rng=None, pools=None):
    """mode: base | overlay | random. Returns (daily return, list of entry waits, list of exit waits)."""
    o, c, vw = D["o"], D["c"], D["vwap"]
    up = max(D["open"], D["pc"]) * (1 + s)
    lo = min(D["open"], D["pc"]) * (1 - s)
    pos, px_in, total = 0, None, 0.0
    w_in, w_out = [], []
    pend_in, pend_out = None, None            # (side, fill_minute) / fill_minute
    t = 0

    def nw(pool):
        return int(rng.choice(pool)) if mode == "random" else None

    def sched(start, side_needed, pool):
        return wait_fill(D, start, side_needed, nw(pool))

    for k, m in enumerate(CHK):
        # fills that happened between the previous check and this one
        if pend_out is not None and pend_out <= m:
            total += trade_ret(pos, px_in, o[pend_out], cm)
            pos, pend_out = 0, None
        if pend_in is not None and pend_in[1] <= m:
            pos, px_in, pend_in = pend_in[0], o[pend_in[1]], None
        p = c[m - 1]
        if mode == "base":
            if (pos > 0 and p < max(up[k], vw[m - 1])) or (pos < 0 and p > min(lo[k], vw[m - 1])):
                total += trade_ret(pos, px_in, o[m], cm)
                pos = 0
            if pos == 0:
                if p > up[k]:
                    pos, px_in = 1, o[m]
                elif p < lo[k]:
                    pos, px_in = -1, o[m]
            continue
        if pend_out is None and pos != 0 and ((pos > 0 and p < max(up[k], vw[m - 1])) or (pos < 0 and p > min(lo[k], vw[m - 1]))):
            f, wn = sched(m, 1 if pos > 0 else -1, pools and pools[1])
            if f is None:
                pend_out = 389                     # exits at the close
            else:
                pend_out = f
                w_out.append(wn)
            continue
        if pos == 0 and pend_out is None:
            want = 1 if p > up[k] else (-1 if p < lo[k] else 0)
            if pend_in is not None and pend_in[0] != want:
                pend_in = None                     # signal gone (or flipped): cancel
            if pend_in is None and want != 0:
                f, wn = sched(m, -want, pools and pools[0])
                if f is not None and f <= LAST_ENTRY:
                    pend_in = (want, f)
                    w_in.append(wn)
    # after the last check
    if pend_in is not None and pend_out is None and pos == 0 and pend_in[1] <= LAST_ENTRY:
        pos, px_in, pend_in = pend_in[0], o[pend_in[1]], None
    if pos != 0:
        out_px = o[pend_out] if (pend_out is not None and pend_out < 389) else c[389]
        total += trade_ret(pos, px_in, out_px, cm)
    return total, w_in, w_out


def run(days, mode, cm, rng=None, pools=None):
    mv = np.array([[abs(D["c"][m - 1] / D["open"] - 1) for m in CHK] for D in days])
    out, wi, wo = np.full(len(days), np.nan), [], []
    for i in range(14, len(days)):
        s = mv[i - 14:i].mean(axis=0)
        r, a, b = day_run(days[i], s, mode, cm, rng, pools)
        out[i] = r
        wi += a
        wo += b
    idx = pd.DatetimeIndex([D["d"] for D in days])
    return pd.Series(out, idx).dropna(), wi, wo


def boot(diff, rng):
    g = diff.groupby(diff.index.to_period("M")).agg(["sum", "count"]).to_numpy()
    b = np.array([g[ix, 0].sum() / g[ix, 1].sum() for ix in (rng.integers(0, len(g), len(g)) for _ in range(NBOOT))])
    return [float(np.percentile(b, 2.5)), float(np.percentile(b, 97.5))]


def main():
    t0 = time.time()
    rng = np.random.default_rng(62)
    days = load()
    base, _, _ = run(days, "base", 1.0)
    ov, wi, wo = run(days, "overlay", 1.0)
    base2, _, _ = run(days, "base", 2.0)
    ov2, _, _ = run(days, "overlay", 2.0)
    diff, diff2 = ov - base, ov2 - base2
    rnd = []
    for _ in range(NRAND):
        rr, _, _ = run(days, "random", 1.0, rng, (np.array(wi), np.array(wo)))
        rnd.append(float((rr - base).mean()))
        if time.time() - t0 > 160:
            break
    bp = lambda x: float(x * 1e4)  # noqa: E731
    sub = {k: bp(diff[(diff.index.year >= a) & (diff.index.year <= b)].mean()) for k, (a, b) in SUBS[WIN].items()}
    yr = lambda x: float(x.mean() * 252 * 3000)  # noqa: E731
    res = {"window": f"{base.index[0].date()}..{base.index[-1].date()}", "days": int(len(base)),
           "base_bp_day": bp(base.mean()), "overlay_bp_day": bp(ov.mean()), "diff_bp_day": bp(diff.mean()),
           "diff_ci95_bp": [bp(x) for x in boot(diff, rng)], "base_2x_bp": bp(base2.mean()), "overlay_2x_bp": bp(ov2.mean()),
           "diff_2x_bp": bp(diff2.mean()), "diff_by_sub_period_bp": sub,
           "random_wait_runs": len(rnd), "random_diff_p50_bp": bp(np.percentile(rnd, 50)), "random_diff_p90_bp": bp(np.percentile(rnd, 90)),
           "entry_wait_bars_median": float(np.median(wi)) if wi else None, "exit_wait_bars_median": float(np.median(wo)) if wo else None,
           "base_usd_per_year_on_3k_1x": yr(base), "overlay_usd_per_year_on_3k_1x": yr(ov),
           "sharpe_base": float(base.mean() / base.std() * np.sqrt(252)), "sharpe_overlay": float(ov.mean() / ov.std() * np.sqrt(252))}
    chk = {"1_diff_ci_above0": res["diff_ci95_bp"][0] > 0, "2_diff_2x_gt0": res["diff_2x_bp"] > 0,
           "3_pos_2_of_3_subperiods": sum(v > 0 for v in sub.values()) >= 2,
           "4_above_random_wait_p90": res["diff_bp_day"] > res["random_diff_p90_bp"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    try:
        t12 = pd.read_parquet(os.path.join(DATA, "t12", "results", "t12a_daily.parquet"))
        res["info_t12a_taq_bp_same_days"] = None if t12 is None else bp(t12.iloc[:, 0].reindex(base.index).mean())
    except Exception:  # noqa: BLE001
        res["info_t12a_taq_bp_same_days"] = "not found"
    json.dump(res, open(os.path.join(OUT, f"t62_{WIN}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))
    print(f"{time.time() - t0:.0f}s")


if __name__ == "__main__":
    if WIN != "research":
        raise SystemExit("research only for now; sealed after a research pass")
    main()
