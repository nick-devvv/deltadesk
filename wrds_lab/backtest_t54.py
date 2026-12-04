"""T54 (currency ETFs) and T55 (commodity ETFs): T53's trend rules unchanged, as diversifiers, alone and in the T44 account.
Pre-registration: TradingVault/Research/2026-11-12-t54-t55-prereg.md. Usage: research | sealed (once, after passes)"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t53 as t53  # noqa: E402

WIN, t44, t30, b56 = t53.WIN, t53.t44, t53.t30, t53.b56
OUT = os.path.join(t53.DATA, "t54")
os.makedirs(OUT, exist_ok=True)
UNIVERSES = {"T54_currency": ["FXE", "FXY", "FXB", "FXA", "FXC", "FXF", "UUP", "UDN"],
             "T55_commodity": ["DBC", "GSG", "USO", "UNG", "DBA", "DBB", "SLV", "GLD", "CPER", "PPLT", "DBE", "DBP"]}
A = {"research": ("2005-01-03", "2021-12-31"), "sealed": ("2022-01-03", "2025-12-31")}[WIN]


def main():
    res = {"window": A}
    days_p, C, O, RET, dl, ff_p, RAWO = b56.panels()
    for name, univ in UNIVERSES.items():
        t53.UNIV = univ
        ret, spy, ff, days = t53.load()
        win = (days >= pd.Timestamp(A[0])) & (days <= pd.Timestamp(A[1]))
        full, pnl, util, H = t53.book(ret, ff)
        full2 = t53.book(ret, ff, fee=2 * t53.FEE)[0]
        bills = ff[win]
        r = {"book": t53.stats(full[win], bills), "book_2x": t53.stats(full2[win], bills),
             "tbills_cagr": float((1 + bills).prod() ** (252 / len(bills)) - 1),
             "corr_spy": float(full[win].corr(spy[win])), "exposure_mean": float(H[win].sum(axis=1).mean()),
             "etfs_with_data": {c: str(ret[c].first_valid_index().date()) if ret[c].notna().any() else None for c in ret.columns},
             "by_year": {int(y): round(float((1 + g).prod() - 1), 4) for y, g in full[win].groupby(full[win].index.year)}}
        b = r["book"]
        chk = {"1_cagr_gt_tbills": b["cagr"] > r["tbills_cagr"], "2_sharpe_ge_0.30": (b["sharpe"] or -9) >= 0.30,
               "3_corr_spy_le_0.30": r["corr_spy"] <= 0.30, "4_2x_costs_cagr_gt_tbills": r["book_2x"]["cagr"] > r["tbills_cagr"]}
        if WIN == "sealed":
            chk = {k: v for k, v in chk.items() if k[0] in "12"}
        r["book_checks"], r["book_pass"] = chk, all(chk.values())
        dd = days_p[(days_p >= pd.Timestamp(A[0])) & (days_p <= pd.Timestamp(A[1]))]
        rspy, rf = RET[t30.SPY].reindex(dd).fillna(0.0), ff_p.reindex(dd).fillna(0.0)
        acc = {}
        for tag, cm, rate, r2col, ccost, fee in (("base", 1.0, t30.RATE, "r1", 0.0005, t53.FEE), ("stress_2x", 2.0, 2 * t30.RATE, "r2", 0.0010, 2 * t53.FEE)):
            _, ip, iu, _ = t53.book(ret, ff, fee=fee)
            band = t30.band_daily(cm).reindex(dd).fillna(0.0)
            sp, su, _ = t44.sso_core(days_p, RET, ff_p, ccost)
            sl = {"R2": t30.sleeve("R2", r2col, 0.0, dd, C, ff_p, 3, 1000.0), "S": (sp.reindex(dd).fillna(0.0), su.reindex(dd).fillna(0.0)),
                  "I": (ip.reindex(dd).fillna(0.0), iu.reindex(dd).fillna(0.0))}
            runs = {"mix": (0, 1, {"S": 0.75, "I": 0.25, "R2": 1.0}), "T44": (0, 1, {"S": 1.0, "R2": 1.0})}
            acc[tag] = {k: t30.account(dd, rspy, rf, band, sl, c, w12, ws, rate) for k, (c, w12, ws) in runs.items()}
        a, st = acc["base"], acc["stress_2x"]
        r["account"] = {w: {k: {x: v[x] for x in ("final", "cagr", "worst_drop")} for k, v in acc[w].items()} for w in acc}
        chk_b = {"1_more_dollars_than_T44": bool(a["mix"]["dollars"] > a["T44"]["dollars"]),
                 "2_stress_more_dollars": bool(st["mix"]["dollars"] > st["T44"]["dollars"]),
                 "3_worst_drop_within_5pts": bool(a["mix"]["worst_drop"] >= a["T44"]["worst_drop"] - 0.05)}
        if WIN == "sealed":
            chk_b = {k: v for k, v in chk_b.items() if not k.startswith("2_")}
        r["account_checks"], r["account_pass"] = chk_b, all(chk_b.values())
        res[name] = r
    json.dump(res, open(os.path.join(OUT, f"t54_t55_{WIN}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if WIN == "sealed" and os.path.exists(os.path.join(OUT, "t54_t55_sealed.json")):
        raise SystemExit("sealed already run once")
    main()
