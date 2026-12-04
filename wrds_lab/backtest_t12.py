"""T12: the noise band (Zarattini, Aziz & Barbon 2024) on SPY shares, TAQ NBBO + trades, research 2003-09-10 .. 2021.

Pre-registration: TradingVault/Research/2026-11-10-t12-prereg.md. Rules, fills, costs and checks are in that note;
this file implements them without changes.
Usage:
    python3 backtest_t12.py                      # research window (~/trading/data/t12, CRSP from t56)
    T12_SEALED=1 python3 backtest_t12.py         # sealed 2022-2025, once, after a pass (t12_sealed, CRSP from t6_sealed)
    T12_SYMBOL=QQQ python3 backtest_t12.py       # T13: the same frozen rules on QQQ (~/trading/data/t13)
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SEALED = os.environ.get("T12_SEALED") == "1"
os.environ["T56_DATA"] = "t6_sealed" if SEALED else "t56"
if SEALED:
    os.environ.setdefault("T56_START", "2022-01-03")
    os.environ.setdefault("T56_END", "2025-12-31")
import backtest_t56 as b56  # noqa: E402

DC = b56.D                                              # CRSP folder (t56 or t6_sealed)
SYMBOL = os.environ.get("T12_SYMBOL", "SPY")            # T13: T12_SYMBOL=QQQ
TEST = {"SPY": "t12", "QQQ": "t13"}[SYMBOL]
D12 = os.path.join(os.path.dirname(DC), f"{TEST}_sealed" if SEALED else TEST)
R12 = os.path.join(D12, "results")
os.makedirs(R12, exist_ok=True)
SPY = 84398
NCHK = 12
COMM = 0.0035                                           # $ per share per side (the paper's commission)
SUBS = [(2022, 2025)] if SEALED else [(2003, 2006), (2007, 2011), (2012, 2016), (2017, 2021)]
EARLY = {"2003-07-03", "2003-11-28", "2003-12-24", "2003-12-26", "2004-11-26", "2005-11-25", "2006-07-03", "2006-11-24",
         "2007-07-03", "2007-11-23", "2007-12-24", "2008-07-03", "2008-11-28", "2008-12-24", "2009-11-27", "2009-12-24",
         "2010-11-26", "2011-11-25", "2012-07-03", "2012-11-23", "2012-12-24", "2013-07-03", "2013-11-29", "2013-12-24",
         "2014-07-03", "2014-11-28", "2014-12-24", "2015-11-27", "2015-12-24", "2016-11-25", "2017-07-03", "2017-11-24",
         "2018-07-03", "2018-11-23", "2018-12-24", "2019-07-03", "2019-11-29", "2019-12-24", "2020-11-27", "2020-12-24",
         "2021-11-26", "2022-11-25", "2023-07-03", "2023-11-24", "2024-07-03", "2024-11-29", "2024-12-24",
         "2025-07-03", "2025-11-28", "2025-12-24"}


def load():
    parts = [pd.read_parquet(os.path.join(D12, f)) for f in sorted(os.listdir(D12)) if f.startswith("day_") and f.endswith(".parquet")]
    q = pd.concat(parts, ignore_index=True)
    q["date"] = pd.to_datetime(q["date"])
    q = q[~q["date"].dt.strftime("%Y-%m-%d").isin(EARLY)].sort_values("date").reset_index(drop=True)
    dsf = b56.f64(pd.read_parquet(os.path.join(DC, "dsf.parquet"), columns=["permno", "date", "prc", "ret"]))
    pn = SPY
    if SYMBOL != "SPY":
        nm = b56.f64(pd.read_parquet(os.path.join(DC, "etf_names.parquet")))
        nm = nm[nm["shrcd"].isin([73, 74]) & nm["ticker"].isin([SYMBOL, SYMBOL + SYMBOL[-1]])]
        pn = int(nm["permno"].astype(int).value_counts().index[0])
    s = dsf[dsf["permno"].astype(int) == pn].drop_duplicates("date").set_index("date").sort_index()
    p, r = s["prc"].abs(), s["ret"]
    div = (p.shift(1) * (1 + r) - p).where(lambda x: (x > 0.01) & (x < 10.0), 0.0)
    q["prev_close"] = q["date"].map(p.shift(1) - div)
    q["sd14"] = q["date"].map(r.rolling(14).std().shift(1))
    return q


def simulate(q, long_short=True, cost_mult=1.0):
    """Trades and daily returns. Each trade stores both directions' returns for the random-direction baseline."""
    pre = np.stack([(q[f"pre_{k}_bid"] + q[f"pre_{k}_ask"]) / 2 for k in range(NCHK)], axis=1)
    opn = ((q["open_bid"] + q["open_ask"]) / 2).to_numpy()
    move = np.abs(pre / opn[:, None] - 1)
    pv = np.stack([q.get(f"pv_{b}", pd.Series(np.nan, index=q.index)).fillna(0) for b in range(13)], axis=1)
    vv = np.stack([q.get(f"v_{b}", pd.Series(np.nan, index=q.index)).fillna(0) for b in range(13)], axis=1)
    vwap = np.cumsum(pv, axis=1)[:, :NCHK] / np.where(np.cumsum(vv, axis=1)[:, :NCHK] > 0, np.cumsum(vv, axis=1)[:, :NCHK], np.nan)
    need = ["open_bid", "open_ask", "close_bid", "close_ask", "prev_close"] + [f"{s}_{k}_{x}" for s in ("pre", "post")
                                                                              for k in range(NCHK) for x in ("bid", "ask")]
    valid = q[need].notna().all(axis=1).to_numpy() & np.isfinite(vwap).all(axis=1)
    trades, daily = [], np.zeros(len(q))
    hist = []                                           # indices of prior valid days
    skipped = 0
    for i in range(len(q)):
        if not valid[i]:
            skipped += 1
            continue
        prior = hist[-14:]
        hist.append(i)
        if len(prior) < 10:
            continue
        sig = move[prior].mean(axis=0)
        o, pc = opn[i], q.at[i, "prev_close"]
        up, lo = max(o, pc) * (1 + sig), min(o, pc) * (1 - sig)
        pos, ent, ent_k = 0, None, None
        row = q.iloc[i]

        def fill(k, side):                              # side +1 buy at ask, -1 sell at bid (first quote >= check + 1 s)
            b, a = row[f"post_{k}_bid"], row[f"post_{k}_ask"]
            half = (a - b) / 2
            return (a + (cost_mult - 1) * half) if side > 0 else (b - (cost_mult - 1) * half)

        def close_trade(k_exit, px_exit_buy, px_exit_sell):
            nonlocal pos
            e_buy, e_sell = ent
            c = 2 * COMM * cost_mult
            r_long = (px_exit_sell - e_buy - c) / e_buy
            r_short = (e_sell - px_exit_buy - c) / e_sell
            trades.append({"i": i, "date": q.at[i, "date"], "dir": pos, "k_in": ent_k, "k_out": k_exit,
                           "r": r_long if pos > 0 else r_short, "r_long": r_long, "r_short": r_short})
            daily[i] += r_long if pos > 0 else r_short
            pos = 0

        for k in range(NCHK):
            p = pre[i, k]
            if pos > 0 and p < max(up[k], vwap[i, k]):
                close_trade(k, fill(k, +1), fill(k, -1))
            elif pos < 0 and p > min(lo[k], vwap[i, k]):
                close_trade(k, fill(k, +1), fill(k, -1))
            if pos == 0:
                if p > up[k]:
                    pos, ent, ent_k = 1, (fill(k, +1), fill(k, -1)), k
                elif long_short and p < lo[k]:
                    pos, ent, ent_k = -1, (fill(k, +1), fill(k, -1)), k
        if pos != 0:
            b, a = row["close_bid"], row["close_ask"]
            half = (a - b) / 2
            close_trade(NCHK, a + (cost_mult - 1) * half, b - (cost_mult - 1) * half)
    used = np.zeros(len(q), dtype=bool)
    used[hist[10:]] = True                              # days with a defined band (traded or not)
    return pd.DataFrame(trades), pd.Series(daily[used], index=q["date"][used].to_numpy()), skipped


def boot_ci(x, months, rng, n=2000):
    g = pd.DataFrame({"x": x, "m": months}).groupby("m")["x"].agg(["sum", "count"])
    idx = rng.integers(0, len(g), size=(n, len(g)))
    bm = g["sum"].to_numpy()[idx].sum(1) / g["count"].to_numpy()[idx].sum(1)
    return [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))]


def summary(tr, d, d2, q, rng):
    months = pd.DatetimeIndex(d.index).to_period("M").astype(str).to_numpy()
    yrs = pd.DatetimeIndex(d.index).year
    ci = boot_ci(d.to_numpy(), months, rng)
    subs, pos = {}, 0
    for y0, y1 in SUBS:
        m = (yrs >= y0) & (yrs <= y1)
        v = float(d[m].mean()) if m.any() else None
        subs[f"{y0}-{y1}"] = {"days": int(m.sum()), "mean_bp": None if v is None else v * 1e4}
        pos += int(v is not None and v > 0)
    rand = []
    if len(tr):
        day_ix = pd.Series(np.arange(len(d)), index=pd.DatetimeIndex(d.index))
        ti = day_ix.reindex(pd.DatetimeIndex(tr["date"])).to_numpy()
        rl, rs = tr["r_long"].to_numpy(), tr["r_short"].to_numpy()
        for _ in range(1000):
            pick = np.where(rng.random(len(tr)) < 0.5, rl, rs)
            rand.append(float(np.bincount(ti, weights=pick, minlength=len(d)).mean()))
    r = tr["r"].to_numpy() if len(tr) else np.array([0.0])
    eq = (1 + d).cumprod()
    lev = np.minimum(4.0, 0.02 / q.set_index("date")["sd14"].reindex(d.index).to_numpy())
    dv = pd.Series(d.to_numpy() * np.nan_to_num(lev, nan=1.0), index=d.index)
    eqv = (1 + dv).cumprod()
    out = {"days": int(len(d)), "trades": int(len(tr)), "days_with_trade": int((d != 0).sum()),
           "win_rate": float((r > 0).mean()), "avg_win_bp": float(r[r > 0].mean() * 1e4), "avg_loss_bp": float(r[r <= 0].mean() * 1e4),
           "pf": float(r[r > 0].sum() / -r[r < 0].sum()) if (r < 0).any() else None,
           "mean_day_bp": float(d.mean() * 1e4), "mean_day_bp_2x": float(d2.mean() * 1e4), "ci90_bp": [v * 1e4 for v in ci],
           "sharpe": float(d.mean() / d.std() * np.sqrt(252)), "cagr": float(eq.iloc[-1] ** (252 / len(eq)) - 1),
           "max_dd": float((eq / eq.cummax() - 1).min()), "subperiods": subs,
           "random_dir_p90_bp": float(np.percentile(rand, 90) * 1e4) if rand else None,
           "by_year_bp": {int(y): float(v * 1e4) for y, v in d.groupby(yrs).mean().items()},
           "vol_target_info": {"sharpe": float(dv.mean() / dv.std() * np.sqrt(252)), "cagr": float(eqv.iloc[-1] ** (252 / len(eqv)) - 1),
                               "max_dd": float((eqv / eqv.cummax() - 1).min()), "avg_leverage": float(np.nanmean(lev))}}
    out["checks"] = {"1_mean_pos_ci_excl_0": bool(d.mean() > 0 and ci[0] > 0),
                     "2_pos_3_of_4": bool(pos >= 3), "subperiods_pos": f"{pos}/{len(SUBS)}",
                     "3_beats_random_dir_p90": bool(rand and d.mean() > np.percentile(rand, 90)),
                     "4_pos_at_2x_cost": bool(d2.mean() > 0)}
    return out


def main():
    q = load()
    rng = np.random.default_rng(29)
    res = {"symbol": SYMBOL, "window": "sealed 2022-2025" if SEALED else "research 2003-09-10..2021-12-31", "loaded_days": int(len(q))}
    daily = {}
    for name, ls in (("T12a_long_short", True), ("T12b_long_only", False)):
        tr, d, skipped = simulate(q, ls, 1.0)
        _, d2, _ = simulate(q, ls, 2.0)
        res[name] = summary(tr, d, d2, q, rng)
        res[name]["skipped_days_missing_data"] = int(skipped)
        res[name]["exits_by_check"] = {int(k): int(v) for k, v in tr["k_out"].value_counts().sort_index().items()} if len(tr) else {}
        daily[name] = d
        tr.to_parquet(os.path.join(R12, f"{name}_trades.parquet"), index=False)
    try:                                                # desk view: blend with T6 R2's 3 x $1k ETF portfolio
        days, C, O, RET, dl, ff, RAWO = b56.panels()
        _, r6 = b56.t6_portfolio("R2", days, C, O, ff)
        ex6 = r6 - ff.reindex(r6.index).fillna(0)
        res["desk"] = {}
        for name, d in daily.items():
            x = pd.DataFrame({"t6": ex6, "t12": pd.Series(d.to_numpy(), index=pd.DatetimeIndex(d.index))}).dropna()
            w = 1 / x.std()
            bl = (x * w).sum(axis=1) / w.sum()
            res["desk"][name] = {"corr": float(x.corr().iloc[0, 1]), "t6r2_sharpe_same_days": float(x["t6"].mean() / x["t6"].std() * np.sqrt(252)),
                                 "blend_equal_risk_sharpe": float(bl.mean() / bl.std() * np.sqrt(252))}
    except Exception as exc:  # noqa: BLE001
        res["desk"] = f"{type(exc).__name__}: {exc}"
    with open(os.path.join(R12, "t12_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda o: o.item() if hasattr(o, "item") else str(o))
    print(json.dumps(res, indent=1, default=lambda o: o.item() if hasattr(o, "item") else str(o)))


if __name__ == "__main__":
    main()
