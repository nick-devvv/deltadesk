"""T14: overnight drift on SPY - buy at the official close (MOC), sell at the next official open (MOO).

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t14-t16-prereg.md
Usage: python3 backtest_t14.py            (research 1997-2021, CRSP from ~/trading/data/t56)
       T14_SEALED=1 python3 backtest_t14.py   (sealed 2022-2025 once, CRSP from t6_sealed)
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SEALED = os.environ.get("T14_SEALED") == "1"
os.environ["T56_DATA"] = "t6_sealed" if SEALED else "t56"
os.environ["T56_START"], os.environ["T56_END"] = ("2022-01-03", "2025-12-31") if SEALED else ("1997-01-02", "2021-12-31")
import backtest_t56 as b56  # noqa: E402

SPY = 84398
START, END = b56.EVAL_START, b56.EVAL_END
SUBS = [(2022, 2025)] if SEALED else b56.SUBS
SLIP, COMM = 0.00005, 0.0035
R = os.path.join(os.path.dirname(b56.D), "t14_sealed" if SEALED else "t14", "results")
os.makedirs(R, exist_ok=True)


def sharpe(x):
    return float(x.mean() / x.std() * np.sqrt(252))


def block_ci(a, b, n=2000, block=252, seed=7):
    a, b = np.asarray(a), np.asarray(b)
    T = len(a)
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(T / block))
    out = []
    for _ in range(n):
        st = rng.integers(0, T - block + 1, size=nb)
        ix = np.concatenate([np.arange(s, s + block) for s in st])[:T]
        out.append(a[ix].mean() / a[ix].std() * np.sqrt(252) - b[ix].mean() / b[ix].std() * np.sqrt(252))
    return [float(np.percentile(out, 5)), float(np.percentile(out, 95))]


def main():
    days, C, O, RET, dl, ff, RAWO = b56.panels()
    dsf = b56.f64(pd.read_parquet(os.path.join(b56.D, "dsf.parquet"), columns=["permno", "date", "openprc", "prc", "ret"]))
    s = dsf[dsf["permno"].astype(int) == SPY].drop_duplicates("date").set_index("date").sort_index()
    s = s.reindex(days)
    c, o, r = s["prc"].abs(), s["openprc"].abs(), s["ret"]
    div = (c.shift(1) * (1 + r) - c).where(lambda x: (x > 0.01) & (x < 10.0), 0.0)
    night = (o + div) / c.shift(1) - 1                                   # close(t-1) -> open(t), dividend included
    day_ = c / o - 1                                                     # open(t) -> close(t) (information)
    cost1 = 2 * SLIP + COMM / c.shift(1) + COMM / o
    win = (days >= START) & (days <= END)
    n1 = (night - cost1)[win].dropna()
    n2 = (night - 2 * cost1)[win].dropna()
    rf = ff.reindex(n1.index).fillna(0.0)
    spy = r.reindex(n1.index).fillna(0.0)
    ex_s, ex_b = n1 - rf, spy - rf                                       # strategy and buy-and-hold, excess over cash
    months = n1.index.to_period("M").astype(str)
    g = pd.DataFrame({"x": n1.to_numpy(), "m": months}).groupby("m")["x"].agg(["sum", "count"])
    rng = np.random.default_rng(3)
    idx = rng.integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[idx].sum(1) / g["count"].to_numpy()[idx].sum(1)
    ci = [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]
    subs, pos = {}, 0
    for y0, y1 in SUBS:
        m = (n1.index.year >= y0) & (n1.index.year <= y1)
        subs[f"{y0}-{y1}"] = float(n1[m].mean() * 1e4)
        pos += int(n1[m].mean() > 0)
    dci = block_ci(ex_s.to_numpy(), ex_b.to_numpy())
    eq = (1 + n1).cumprod()
    eqb = (1 + spy).cumprod()
    res = {"window": f"{n1.index[0].date()}..{n1.index[-1].date()}", "nights": int(len(n1)),
           "mean_bp_1x": float(n1.mean() * 1e4), "mean_bp_2x": float(n2.mean() * 1e4), "ci90_bp": [v * 1e4 for v in ci],
           "gross_bp": float(night[win].mean() * 1e4), "cost_bp": float(cost1[win].mean() * 1e4),
           "win_rate": float((n1 > 0).mean()), "subperiods_bp": subs,
           "sharpe": sharpe(ex_s), "spy_sharpe": sharpe(ex_b), "sharpe_diff_ci90": dci,
           "intraday_sharpe_info": sharpe((day_[win].dropna() - ff.reindex(day_[win].dropna().index).fillna(0))),
           "cagr": float(eq.iloc[-1] ** (252 / len(eq)) - 1), "spy_cagr": float(eqb.iloc[-1] ** (252 / len(eqb)) - 1),
           "max_dd": float((eq / eq.cummax() - 1).min()), "spy_max_dd": float((eqb / eqb.cummax() - 1).min()),
           "by_year_bp": {int(y): float(v * 1e4) for y, v in n1.groupby(n1.index.year).mean().items()}}
    res["checks"] = {"1_mean_pos_ci_excl_0": bool(n1.mean() > 0 and ci[0] > 0), "2_pos_4_of_5": bool(pos >= 4),
                     "subperiods_pos": f"{pos}/{len(SUBS)}", "3_sharpe_beats_spy_ci_excl_0": bool(res["sharpe"] > res["spy_sharpe"] and dci[0] > 0),
                     "4_pos_at_2x_cost": bool(n2.mean() > 0)}
    try:                                                                 # desk view (information)
        _, r6 = b56.t6_portfolio("R2", days, C, O, ff)
        x = pd.DataFrame({"t6": r6 - ff.reindex(r6.index).fillna(0), "t14": ex_s}).dropna()
        res["corr_t6r2"] = float(x.corr().iloc[0, 1])

        def blend(df):
            w = 1 / df.std()
            b = (df * w).sum(axis=1) / w.sum()
            return float(b.mean() / b.std() * np.sqrt(252))
        res["blend_t6_t14"] = blend(x)
        res["t6_alone_same_days"] = sharpe(x["t6"])
    except Exception as e:  # noqa: BLE001
        res["desk_error"] = f"{type(e).__name__}: {e}"
    pd.DataFrame({"night_1x": n1, "night_2x": n2, "spy": spy, "rf": rf}).to_parquet(os.path.join(R, "t14_daily.parquet"))
    with open(os.path.join(R, "t14_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
