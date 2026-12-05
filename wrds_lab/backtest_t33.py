"""T33: T30b with a volatility-targeted SPY core (Moreira & Muir 2017; Harvey et al. 2018).

Pre-registration: TradingVault/Research/2026-11-11-t32-t33-prereg.md
Usage: python3 backtest_t33.py research | sealed | info2026
Core weight: target = min(1.5, 0.15 / sigma21) (sigma21 = std of SPY's last 21 daily returns x sqrt 252, known at the
close); cap = 2.0 - rsi2 invested fraction; held weight moves only if |target - held| > 0.10 or held > cap; new = min(target,
cap), held through the next day; 1 bp of traded notional (2 bp stress). Everything else = backtest_t30.account (T30b).
"""
import json
import os
import sys

import numpy as np
import pandas as pd

MODE = sys.argv[1] if len(sys.argv) > 1 else ""
if MODE == "info2026":
    T30_OUT = None
else:
    sys.argv = [sys.argv[0], MODE]
    import backtest_t30 as b30  # noqa: E402  (sets the window's data folders from argv)
    T30_OUT = b30.OUT
CAP, TGT, BAND = 1.5, 0.15, 0.10


def vol_weights_input(r_all):
    return r_all.rolling(21, min_periods=21).std() * np.sqrt(252)


def account33(days, rspy, rf, band, sl, sig, w12, ws, rate, cost_bp, E0=3000.0):
    E, peak, worst, wday = E0, E0, 0.0, 0.0
    u_prev = {k: 0.0 for k in ws}
    first = sig.get(days[0], np.nan)
    c = min(CAP, TGT / first) if first == first and first > 0 else 1.0
    paid, debit_days, min_ratio, prev, traded, wsum, n_reb = 0.0, 0, np.inf, None, 0.0, 0.0, 0
    for d in days:
        pnl = 0.0
        if prev is not None:
            cash = E * (1 - c) - sum(w * E * u_prev[k] for k, w in ws.items())
            if cash >= 0:
                pnl += cash * rf.get(d, 0.0)
            else:
                cost = -cash * rate * (d - prev).days / 360
                pnl -= cost
                paid += cost
                debit_days += 1
        pnl += c * E * rspy.get(d, 0.0) + w12 * E * band.get(d, 0.0)
        pnl += sum(w * E * sl[k][0].get(d, 0.0) for k, w in ws.items())
        E += pnl
        u_prev = {k: sl[k][1].get(d, 0.0) for k in ws}
        s = sig.get(d, np.nan)
        target = min(CAP, TGT / s) if s == s and s > 0 else c
        cap = 2.0 - sum(w * u_prev[k] for k, w in ws.items())
        if abs(target - c) > BAND or c > cap:
            new = max(0.0, min(target, cap))
            tc = abs(new - c) * E * cost_bp
            E -= tc
            pnl -= tc
            traded += abs(new - c)
            n_reb += 1
            c = new
        wday = min(wday, pnl)
        peak = max(peak, E)
        worst = min(worst, E / peak - 1)
        gross = c * E + sum(w * E * u_prev[k] for k, w in ws.items())
        if gross > 0:
            min_ratio = min(min_ratio, E / gross)
        wsum += c
        prev = d
    yrs = len(days) / 252
    return {"final": E, "dollars": E - E0, "dollars_per_year": (E - E0) / yrs, "cagr": (E / E0) ** (1 / yrs) - 1,
            "worst_drop": worst, "worst_day_usd": wday, "margin_interest_paid": paid, "days_with_debit": debit_days,
            "lowest_equity_to_gross": None if not np.isfinite(min_ratio) else min_ratio,
            "avg_core_weight": wsum / len(days), "rebalances": n_reb, "core_turnover_x": traded}


def window():
    b56 = b30.b56
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= b56.EVAL_START) & (days_all <= b56.EVAL_END)]
    r_all = RET[b30.SPY].reindex(days_all).fillna(0.0)
    sig = vol_weights_input(r_all)
    rspy = r_all.reindex(days)
    rf = ff.reindex(days).fillna(0.0)
    res = {"window": f"{days[0]:%Y-%m-%d}..{days[-1]:%Y-%m-%d}", "days": int(len(days))}
    for tag, cm, rate, r2col, cbp in (("base", 1.0, b30.RATE, "r1", 1e-4), ("stress_2x", 2.0, 2 * b30.RATE, "r2", 2e-4)):
        band = b30.band_daily(cm).reindex(days).fillna(0.0)
        sl = {"R2": b30.sleeve("R2", r2col, 0.0, days, C, ff, 3, 1000.0)}
        res[tag] = {"T30b": b30.account(days, rspy, rf, band, sl, 1, 1, {"R2": 1.0}, rate),
                    "T33": account33(days, rspy, rf, band, sl, sig, 1, {"R2": 1.0}, rate, cbp),
                    "SPY_alone": b30.account(days, rspy, rf, band, sl, 1, 0, {}, rate)}
    b, s = res["base"], res["stress_2x"]
    if MODE == "research":
        res["checks"] = {"1_more_dollars_than_T30b": bool(b["T33"]["dollars"] > b["T30b"]["dollars"]),
                         "2_worst_drop_not_deeper": bool(b["T33"]["worst_drop"] >= b["T30b"]["worst_drop"]),
                         "3_stress_more_dollars": bool(s["T33"]["dollars"] > s["T30b"]["dollars"])}
        res["pass"] = all(res["checks"].values())
    else:
        prev = json.load(open(os.path.join(T30_OUT, "t33_research.json")))
        if not prev.get("pass"):
            raise SystemExit("T33 did not pass research: no sealed run (prereg).")
        res["sealed_pass"] = bool(b["T33"]["dollars"] > b["T30b"]["dollars"] and
                                  b["T33"]["worst_drop"] >= b["T30b"]["worst_drop"] - 0.05)
    json.dump(res, open(os.path.join(T30_OUT, f"t33_{MODE}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


def info2026():
    """Information: core alone, vol-targeted vs 1x, 2026 to date (no band, no rsi2, no T-bill interest; 6.5% on debit)."""
    base = next(os.path.expanduser(c) for c in ("~/mnt/trading/data", "~/trading/data") if os.path.isdir(os.path.expanduser(c)))
    d = pd.read_parquet(os.path.join(base, "t12_fresh", "spy_daily.parquet"))
    r = d.assign(date=pd.to_datetime(d["date"])).set_index("date")["ret"].astype(float).sort_index()
    sig = vol_weights_input(r)
    days = r.index[r.index >= "2026-01-01"]
    out = {}
    for name, vol in (("plain_1x", False), ("vol_target", True)):
        E, peak, worst, prev = 3000.0, 3000.0, 0.0, None
        s0 = sig.get(days[0] - pd.Timedelta(days=1), np.nan)
        c = (min(CAP, TGT / sig[sig.index < days[0]].iloc[-1]) if vol else 1.0)
        for day in days:
            if prev is not None and c > 1:
                E -= (c - 1) * E * 0.065 * (day - prev).days / 360
            E += c * E * r[day]
            if vol:
                t = min(CAP, TGT / sig[day])
                if abs(t - c) > BAND:
                    E -= abs(t - c) * E * 1e-4
                    c = t
            peak = max(peak, E); worst = min(worst, E / peak - 1); prev = day
        out[name] = {"total": E / 3000 - 1, "worst_drop": worst}
    out["window"] = f"{days[0]:%Y-%m-%d}..{days[-1]:%Y-%m-%d}"
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    if MODE in ("research", "sealed"):
        window()
    elif MODE == "info2026":
        info2026()
    else:
        raise SystemExit(__doc__)
