"""T30: SPY core + the desk's tested strategies on margin (portfolio arithmetic on already-tested streams).

Pre-registration: TradingVault/Research/2026-11-11-t30-prereg.md
Usage: python3 backtest_t30.py research   (2003-09-10..2021-12-31) -> ~/trading/data/t30/t30_research.json
       python3 backtest_t30.py sealed     (2022-01-03..2025-12-31) -> t30_sealed.json
       python3 backtest_t30.py report     (the three checks, both windows; T30a 2026 information)
"""
import json
import os
import subprocess
import sys

import numpy as np
import pandas as pd

WIN = sys.argv[1] if len(sys.argv) > 1 else ""
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
if WIN == "sealed":
    os.environ.update({"T56_DATA": "t6_sealed", "T56_START": "2022-01-03", "T56_END": "2025-12-31"})
elif WIN == "research":
    os.environ.update({"T56_DATA": "t56", "T56_START": "2003-09-10", "T56_END": "2021-12-31"})
else:
    os.environ.setdefault("T56_DATA", "t56")
import backtest_t56 as b56  # noqa: E402

D = b56.D
OUT = os.path.join(os.path.dirname(D), "t30")
os.makedirs(OUT, exist_ok=True)
SPY, E0, RATE = 84398, 3000.0, 0.065


def band_daily(cost_mult):
    """T12a daily returns at 1x (long/short), computed by backtest_t12 in a subprocess (its own data folders)."""
    p = os.path.join(OUT, f"t12a_{WIN}_{cost_mult}.parquet")
    if not os.path.exists(p):
        env = {**os.environ, "T56_DATA": "t6_sealed" if WIN == "sealed" else "t56"}
        env.pop("T56_START", None); env.pop("T56_END", None)
        if WIN == "sealed":
            env["T12_SEALED"] = "1"
        code = (f"import backtest_t12 as b; q = b.load(); tr, d, _ = b.simulate(q, True, {cost_mult}); "
                f"d.rename('r').to_frame().to_parquet({p!r})")
        subprocess.run([sys.executable, "-c", code], cwd=HERE, check=True, env=env)
    s = pd.read_parquet(p)["r"]
    s.index = pd.DatetimeIndex(s.index)
    return s


def sleeve(row, rcol, extra, days, C, ff, slots, alloc):
    """t6_portfolio rules, recording each day's P&L excluding T-bill interest (per $ of sleeve equity) and the
    invested fraction at the close."""
    tr = pd.read_parquet(os.path.join(b56.R_DIR, f"t6_{row}.parquet")).sort_values(["entry", "permno"])
    tr["r"] = tr[rcol] - extra
    by_entry = {d: g for d, g in tr.groupby("entry")}
    open_pos, cash, eq_prev = [], slots * alloc, slots * alloc
    xs, us = [], []
    for d in days:
        keep = []
        for pos in open_pos:
            if pos["exit"] == d:
                cash += pos["units"] * (1 + pos["r"]) * pos["entry_px"]
            else:
                keep.append(pos)
        open_pos = keep
        intr = cash * ff.get(d, 0.0)
        cash += intr
        for _, t in by_entry.get(d, pd.DataFrame()).iterrows():
            if len(open_pos) < slots and cash >= alloc * 0.5:
                amt = min(alloc, cash)
                open_pos.append({"exit": t["exit"], "units": amt / t["entry_px"], "entry_px": t["entry_px"], "r": t["r"],
                                 "permno": t["permno"]})
                cash -= amt
        mv = 0.0
        for pos in open_pos:
            px = C.at[d, pos["permno"]]
            mv += pos["units"] * (px if px == px else pos["entry_px"])
        eq = cash + mv
        xs.append((eq - eq_prev - intr) / eq_prev)
        us.append(mv / eq if eq > 0 else 0.0)
        eq_prev = eq
    return pd.Series(xs, index=days), pd.Series(us, index=days)


def account(days, rspy, rf, band, sl, c, w12, ws, rate):
    E, peak, worst, wday = E0, E0, 0.0, 0.0
    u_prev = {k: 0.0 for k in ws}
    paid, debit_days, min_ratio, prev = 0.0, 0, np.inf, None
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
        wday = min(wday, pnl)
        peak = max(peak, E)
        worst = min(worst, E / peak - 1)
        u_prev = {k: sl[k][1].get(d, 0.0) for k in ws}
        gross = c * E + sum(w * E * u_prev[k] for k, w in ws.items())
        if gross > 0:
            min_ratio = min(min_ratio, E / gross)
        prev = d
    yrs = len(days) / 252
    return {"final": E, "dollars": E - E0, "dollars_per_year": (E - E0) / yrs, "cagr": (E / E0) ** (1 / yrs) - 1,
            "worst_drop": worst, "worst_day_usd": wday, "margin_interest_paid": paid, "days_with_debit": debit_days,
            "lowest_equity_to_gross": None if not np.isfinite(min_ratio) else min_ratio}


def window():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= b56.EVAL_START) & (days_all <= b56.EVAL_END)]
    rspy = RET[SPY].reindex(days).fillna(0.0)
    rf = ff.reindex(days).fillna(0.0)
    res = {"window": f"{days[0]:%Y-%m-%d}..{days[-1]:%Y-%m-%d}", "days": int(len(days))}
    for tag, cm, rate, r2col, x23 in (("base", 1.0, RATE, "r1", 0.0), ("stress_2x", 2.0, 2 * RATE, "r2", 0.002)):
        band = band_daily(cm).reindex(days).fillna(0.0)
        sl = {"R2": sleeve("R2", r2col, 0.0, days, C, ff, 3, 1000.0), "T23A": sleeve("T23A", "r1", x23, days, C, ff, 5, 600.0)}
        runs = {"SPY_alone": (1, 0, {}), "T30a": (1, 1, {}), "T30b": (1, 1, {"R2": 1.0}),
                "T30c": (1, 1, {"R2": 0.5, "T23A": 0.5}),
                "desk_50_50_info": (0, 0.5, {"R2": 0.5}), "desk_2x_info": (0, 1, {"R2": 1.0})}
        res[tag] = {k: account(days, rspy, rf, band, sl, c, w12, ws, rate) for k, (c, w12, ws) in runs.items()}
    return res


def report():
    r = {w: json.load(open(os.path.join(OUT, f"t30_{w}.json"))) for w in ("research", "sealed")}
    out = {"checks": {}}
    for v in ("T30a", "T30b", "T30c"):
        ch = {}
        for w in ("research", "sealed"):
            b, s = r[w]["base"], r[w]["stress_2x"]
            ch[f"1_more_dollars_than_SPY_{w}"] = bool(b[v]["dollars"] > b["SPY_alone"]["dollars"])
            ch[f"2_worst_drop_within_5pts_{w}"] = bool(b[v]["worst_drop"] >= b["SPY_alone"]["worst_drop"] - 0.05)
            ch[f"3_stress_more_than_SPY_{w}"] = bool(s[v]["dollars"] > s["SPY_alone"]["dollars"])
        ch["pass"] = all(ch.values())
        out["checks"][v] = ch
    passers = [v for v in ("T30a", "T30b", "T30c") if out["checks"][v]["pass"]]
    parts = {"T30a": 2, "T30b": 3, "T30c": 4}
    out["recommended"] = (sorted(passers, key=lambda v: (-round(r["sealed"]["base"][v]["dollars"], 2), parts[v]))[0]
                          if passers else None)
    out["table"] = {w: {k: {m: (round(v[m], 4) if isinstance(v[m], float) else v[m]) for m in
                            ("dollars_per_year", "cagr", "worst_drop", "worst_day_usd", "margin_interest_paid", "lowest_equity_to_gross")}
                        for k, v in r[w]["base"].items()} for w in ("research", "sealed")}
    print(json.dumps(out, indent=1, default=str))
    json.dump(out, open(os.path.join(OUT, "t30_report.json"), "w"), indent=1, default=str)


if __name__ == "__main__":
    if WIN in ("research", "sealed"):
        res = window()
        json.dump(res, open(os.path.join(OUT, f"t30_{WIN}.json"), "w"), indent=1, default=str)
        print(json.dumps({k: (v if k in ("window", "days") else {m: round(x["dollars_per_year"], 1) for m, x in v.items()})
                          for k, v in res.items()}, indent=1))
    elif WIN == "report":
        report()
    else:
        raise SystemExit(__doc__)
