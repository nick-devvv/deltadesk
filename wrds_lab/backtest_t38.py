"""T38: GLD 12-month trend as the T30b account's margin sleeve (in place of rsi2), vs T30b on the same days.

Pre-registration: TradingVault/Research/2026-11-11-t38-prereg.md (written before any T38 number).
Usage: python3 backtest_t38.py research   (2005-12-01..2021-12-31) -> ~/trading/data/t38/t38_research.json
       python3 backtest_t38.py sealed     (2022-01-03..2025-12-31; runs only after a research pass)
Implementation notes fixed before results:
- Month-end m = last trading day of a calendar month in the panel. r12 = compounded GLD ret over panel days after the
  calendar month-end 12 months earlier through m; needs GLD data on the first panel day after that date.
- ON/OFF takes effect at the close of the first panel day after m. Sleeve P&L per $: u(prev close) x ret - fee x |du|.
- Account, SPY core, band and R2 streams: backtest_t30 unchanged (account() rebalances every stream to w x equity).
"""
import json
import os
import sys

import numpy as np
import pandas as pd

WIN = sys.argv[1] if len(sys.argv) > 1 else ""
if WIN not in ("research", "sealed"):
    raise SystemExit(__doc__)
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t30 as t30  # noqa: E402  (sets the T56 data folder from argv[1])

b56 = t30.b56
GLD = 90448
START = {"research": "2005-12-01", "sealed": "2022-01-03"}[WIN]
END = {"research": "2021-12-31", "sealed": "2025-12-31"}[WIN]
OUT = os.path.join(os.path.dirname(t30.OUT), "t38")
os.makedirs(OUT, exist_ok=True)


def gold_trend(days_all, RET, ff, fee):
    r = RET[GLD].reindex(days_all)
    f = ff.reindex(days_all).fillna(0.0)
    dser = pd.Series(days_all, index=days_all)
    month_ends = dser.groupby([days_all.year, days_all.month]).max().to_list()
    switch = {}
    for m in month_ends:
        m12 = (m - pd.DateOffset(months=12)) + pd.offsets.MonthEnd(0)
        win = days_all[(days_all > m12) & (days_all <= m)]
        if len(win) == 0 or win[0] == days_all[0] and m12 < days_all[0] - pd.Timedelta(days=7):
            continue                                   # lookback starts before the panel
        if r.reindex(win).isna().any():
            continue                                   # GLD not trading over the whole lookback
        r12 = float(np.prod(1 + r.reindex(win).to_numpy()) - 1)
        f12 = float(np.prod(1 + f.reindex(win).to_numpy()) - 1)
        k = np.searchsorted(days_all, m, side="right")
        if k < len(days_all):
            switch[days_all[k]] = (1.0 if r12 > f12 else 0.0, m, r12, f12)
    u = pd.Series(np.nan, index=days_all)
    for d, (s, *_rest) in switch.items():
        u[d] = s
    u = u.ffill().fillna(0.0)
    held = u.shift(1).fillna(0.0)
    pnl = held * r.fillna(0.0) - fee * u.diff().abs().fillna(u.iloc[0])
    return pnl, u, switch


def run():
    days_all, C, O, RET, dl, ff, RAWO = b56.panels()
    days = days_all[(days_all >= pd.Timestamp(START)) & (days_all <= pd.Timestamp(END))]
    rspy = RET[t30.SPY].reindex(days).fillna(0.0)
    rf = ff.reindex(days).fillna(0.0)
    res = {"window": f"{days[0]:%Y-%m-%d}..{days[-1]:%Y-%m-%d}", "days": int(len(days))}
    for tag, cm, rate, r2col, fee in (("base", 1.0, t30.RATE, "r1", 0.0002), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0004)):
        band = t30.band_daily(cm).reindex(days).fillna(0.0)
        gp, gu, sw = gold_trend(days_all, RET, ff, fee)
        r_gld = RET[GLD].reindex(days).fillna(0.0)
        sl = {"R2": t30.sleeve("R2", r2col, 0.0, days, C, ff, 3, 1000.0),
              "GLD": (gp.reindex(days).fillna(0.0), gu.reindex(days).fillna(0.0)),
              "GLD_BH": (r_gld, pd.Series(1.0, index=days))}
        runs = {"T30b": (1, 1, {"R2": 1.0}), "T38": (1, 1, {"GLD": 1.0}),
                "T38_half_info": (1, 1, {"R2": 0.5, "GLD": 0.5}), "SPY_alone": (1, 0, {}),
                "gold_trend_alone_info": (0, 0, {"GLD": 1.0}), "GLD_buy_hold_info": (0, 0, {"GLD_BH": 1.0})}
        res[tag] = {k: t30.account(days, rspy, rf, band, sl, c, w12, ws, rate) for k, (c, w12, ws) in runs.items()}
        if tag == "base":
            on = gu.reindex(days)
            res["gold_info"] = {"share_of_days_on": float(on.mean()),
                                "switches": int((gu.reindex(days).diff().abs() > 0).sum()),
                                "corr_gold_sleeve_vs_spy": float(np.corrcoef(gp.reindex(days).fillna(0), rspy)[0, 1]),
                                "signals_in_window": {f"{v[1]:%Y-%m}": int(v[0]) for d, v in sw.items() if d in set(days)}}
    b, s = res["base"], res["stress_2x"]
    res["checks"] = {"1_more_dollars_than_T30b": bool(b["T38"]["dollars"] > b["T30b"]["dollars"]),
                     "2_stress_more_dollars_than_T30b": bool(s["T38"]["dollars"] > s["T30b"]["dollars"]),
                     "3_worst_drop_within_5pts_of_T30b": bool(b["T38"]["worst_drop"] >= b["T30b"]["worst_drop"] - 0.05)}
    if WIN == "sealed":
        res["checks"] = {"sealed_more_dollars_than_T30b": res["checks"]["1_more_dollars_than_T30b"],
                         "sealed_worst_drop_within_5pts": res["checks"]["3_worst_drop_within_5pts_of_T30b"]}
    res["pass"] = all(res["checks"].values())
    json.dump(res, open(os.path.join(OUT, f"t38_{WIN}.json"), "w"), indent=1, default=str)
    show = {k: (v if not isinstance(v, dict) or k in ("checks", "gold_info") else
                {m: {q: round(x[q], 4) for q in ("dollars_per_year", "cagr", "worst_drop", "margin_interest_paid")}
                 for m, x in v.items()}) for k, v in res.items()}
    show.get("gold_info", {}).pop("signals_in_window", None)
    print(json.dumps(show, indent=1, default=str))


if __name__ == "__main__":
    if WIN == "sealed":
        rp = os.path.join(OUT, "t38_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")):
            raise SystemExit("sealed runs only after a research pass")
    run()
