"""INFORMATION ONLY: year-by-year $ on $3k for the passed setups (same engine as backtest_t30.account, with the path kept)."""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import info_combo_all as ic  # noqa: E402
t46, t44, t30, b56 = ic.t46, ic.t44, ic.t30, ic.b56


def path(days, rspy, rf, band, sl, c, w12, ws, rate):
    E, u_prev, prev, out = t30.E0, {k: 0.0 for k in ws}, None, []
    for d in days:
        pnl = 0.0
        if prev is not None:
            cash = E * (1 - c) - sum(w * E * u_prev[k] for k, w in ws.items())
            pnl += cash * rf.get(d, 0.0) if cash >= 0 else -(-cash * rate * (d - prev).days / 360)
        pnl += c * E * rspy.get(d, 0.0) + w12 * E * band.get(d, 0.0) + sum(w * E * sl[k][0].get(d, 0.0) for k, w in ws.items())
        E += pnl
        u_prev = {k: sl[k][1].get(d, 0.0) for k in ws}
        prev = d
        out.append(E)
    return pd.Series(out, index=days)


days_all, C, O, RET, dl, ff, RAWO = b56.panels()
days = days_all[(days_all >= pd.Timestamp(t46.START)) & (days_all <= pd.Timestamp(t46.END))]
rspy, rf = RET[t30.SPY].reindex(days).fillna(0.0), ff.reindex(days).fillna(0.0)
band = t30.band_daily(1.0).reindex(days).fillna(0.0)
qp, qu, _, _ = t46.qld_core(days_all, C, RET, ff, 0.0005)
sp, su, _ = t44.sso_core(days_all, RET, ff, 0.0005)
sl = {"R2": t30.sleeve("R2", "r1", 0.0, days, C, ff, 3, 1000.0), "S": (sp.reindex(days).fillna(0.0), su.reindex(days).fillna(0.0)),
      "Q": (qp.reindex(days).fillna(0.0), qu.reindex(days).fillna(0.0))}
runs = {"SPY held": (1, 0, {}), "T30b SPY core (core_spy)": (1, 1, {"R2": 1.0}), "T44 SSO core": (0, 1, {"S": 1.0, "R2": 1.0}),
        "T47 SSO+QLD core (core_trend)": (0, 1, {"S": 0.5, "Q": 0.5, "R2": 1.0}), "All 3 cores split": (1 / 3, 1, {"S": 0.5, "Q": 1 / 6, "R2": 1.0})}
for k, (c, w12, ws) in runs.items():
    e = path(days, rspy, rf, band, sl, c, w12, ws, t30.RATE)
    last = e.groupby(e.index.year).last()
    yr = last / last.shift(1).fillna(t30.E0) - 1
    print(f"{k:32s}", "  ".join(f"{y}: {100*v:+5.1f}%" for y, v in yr.items()), f"| $3k -> ${e.iloc[-1]:,.0f}")
