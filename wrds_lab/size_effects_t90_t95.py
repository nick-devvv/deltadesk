"""Size effects at $5k, $25k and $100k for the two paper candidates, T90 and T95. INFO ONLY: never a pass/fail gate.

Standing rule (captain, 2026-12-05): verdicts are judged on account-size-independent numbers; each result gets an info
line on size effects: whole-share granularity, capacity and market impact, fee rounding. Verdicts are not re-scored.
- T90 (SPY vs IEF, per $1 a leg = the account): rebuilds the sealed position path with backtest_t90's own functions,
  rounds each day's target to whole shares at the open, and compares the traded dollars with each ETF's 20-day
  average dollar volume (CRSP v2 dlyvol, pulled once to ~/trading/data/size_effects/t90_vol.parquet).
- T95 (top 5 stocks, 1/5 of the account each): uses the saved monthly picks; whole shares at the entry open; the
  position vs the stock's 20-day average dollar volume before the month; MODELED impact = daily volatility x
  sqrt(position / ADV20) (square-root rule, coefficient 1), one way.
Usage: T90_WINDOW=sealed /usr/bin/python3 wrds_lab/size_effects_t90_t95.py   -> ~/trading/data/size_effects/size_effects.json
"""
import json
import os
import sys

import numpy as np
import pandas as pd

os.environ.setdefault("T90_WINDOW", "sealed")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_t90 as t90  # noqa: E402

OUT = os.path.expanduser("~/trading/data/size_effects")
SIZES = (5_000, 25_000, 100_000)


def t90_weights():
    d = pd.read_parquet(os.path.join(t90.SRC, "dsf.parquet")).drop_duplicates(["ticker", "date"])
    piv = {c: d.pivot(index="date", columns="ticker", values=c).astype(float)[["SPY", "IEF"]] for c in ("openprc", "prc", "ret")}
    ok = piv["ret"].notna().all(1) & piv["openprc"].notna().all(1)
    days = piv["ret"].index[ok]
    R, O = piv["ret"].loc[days].values, piv["openprc"].loc[days].abs().values
    rs, rb = R[:, 0], R[:, 1]
    mon = days.to_period("M")
    last_day = np.append(mon[1:] != mon[:-1], True)
    first_day = np.insert(mon[1:] != mon[:-1], 0, False)
    pos_from_end = pd.Series(0, index=days).groupby(mon).cumcount(ascending=False).values
    thr = t90.threshold_signal(rs, rb)
    cal = t90.calendar_signal(rs, rb, last_day)
    cal_mod = np.where(pos_from_end < t90.WEEK4, np.sign(-cal), 0.0)
    lag4 = np.concatenate([np.zeros(4), cal[:-4]])
    cal_mod = np.where(first_day, np.sign(lag4), cal_mod)
    W = 0.5 * (-thr / t90.SCALE + cal_mod)
    Wp = np.concatenate([[0.0], W[:-1]])             # traded at open t (decided at close t-1)
    win = (days >= t90.H0) & (days <= t90.H1)
    return days[win], Wp[win], O[win]


def t90_volume(days):
    p = os.path.join(OUT, "t90_vol.parquet")
    if not os.path.exists(p):
        import sqlalchemy as sa                      # direct connection; credentials from ~/.pgpass, never printed
        for line in open(os.path.expanduser("~/.pgpass")):
            h, port, dbn, u, pw = line.strip().split(":", 4)
            if "wrds" in h:
                break
        eng = sa.create_engine(f"postgresql://{h}:{port}/{dbn}",
                               connect_args={"user": u, "password": pw, "sslmode": "require", "connect_timeout": 30})
        with eng.connect() as c:
            names = pd.read_sql(sa.text("select distinct permno, ticker from crsp.stocknames where ticker in ('SPY', 'IEF') "
                                        "and shrcd = 73 and nameenddt >= '2021-06-01'"), c)
            perms = ",".join(str(int(x)) for x in names["permno"])
            v = pd.read_sql(sa.text(f"select permno, dlycaldt as date, dlyvol as vol, dlyprc as prc from crsp.dsf_v2 "
                                    f"where permno in ({perms}) and dlycaldt between '2021-10-01' and '2025-12-31'"), c)
        v["date"] = pd.to_datetime(v["date"])
        v.merge(names, on="permno").to_parquet(p, index=False)
    v = pd.read_parquet(p)
    v["dv"] = v["vol"].astype(float) * v["prc"].abs().astype(float)
    adv = v.pivot_table(index="date", columns="ticker", values="dv").sort_index().rolling(20).mean().shift(1)
    return adv.reindex(days)[["SPY", "IEF"]].to_numpy()


def t90_effects():
    days, Wp, O = t90_weights()
    adv = t90_volume(days)
    out = {"window": f"{days.min().date()}..{days.max().date()}", "spy_open_median": float(np.median(O[:, 0])),
           "ief_open_median": float(np.median(O[:, 1]))}
    for A in SIZES:
        tgt = np.abs(Wp)[:, None] * A
        sh = np.round(tgt / O)
        err = np.abs(sh * O - tgt).sum(1) / A                       # both legs, as a share of the account
        live = np.abs(Wp) > 0.05
        trade = np.abs(np.diff(np.vstack([np.zeros((1, 2)), sh * O]), axis=0))
        part = trade / adv
        out[f"${A:,}"] = {"avg_rounding_error_pct_of_account": float(err[live].mean() * 100),
                          "days_spy_leg_rounds_to_0_shares_pct": float(((sh[:, 0] == 0) & live).sum() / live.sum() * 100),
                          "max_daily_trade_pct_of_adv20": float(np.nanmax(part) * 100),
                          "median_daily_trade_pct_of_adv20": float(np.nanmedian(part[part > 0]) * 100)}
    return out


def t95_effects():
    res = {}
    for win, src in (("research", "dsf.parquet"), ("sealed", os.path.join("sealed", "dsf2.parquet"))):
        M = pd.read_parquet(os.path.expanduser(f"~/trading/data/t95/t95_{win}_months.parquet"))
        d = pd.read_parquet(os.path.expanduser(f"~/trading/data/t95/{src}"), columns=["permno", "date", "openprc", "prc", "vol", "ret"])
        d["date"] = pd.to_datetime(d["date"])
        d["dv"] = d["prc"].abs() * d["vol"]
        picks = [(pd.Period(m, "M"), p) for m, ps in zip(M["month"], M["permnos"]) for p in ps]
        g = {p: x.set_index("date").sort_index() for p, x in d[d["permno"].isin({p for _, p in picks})].groupby("permno")}
        rows = []
        for m, p in picks:
            x = g.get(p)
            if x is None:
                continue
            start = m.start_time
            before = x[x.index < start].tail(20)
            after = x[x.index >= start]
            if len(before) < 10 or not len(after):
                continue
            px = abs(after["openprc"].iloc[0]) if pd.notna(after["openprc"].iloc[0]) else abs(after["prc"].iloc[0])
            rows.append({"px": px, "adv": before["dv"].mean(), "vol": before["ret"].std()})
        r = pd.DataFrame(rows)
        w = {"picks": int(len(r)), "median_entry_price": float(r["px"].median()), "median_adv20_usd": float(r["adv"].median())}
        for A in SIZES:
            pos = A / 5
            sh = np.floor(pos / r["px"])
            part = pos / r["adv"]
            imp = r["vol"] * np.sqrt(part)
            w[f"${A:,}"] = {"position_per_name": pos, "picks_priced_above_position_pct": float((sh == 0).mean() * 100),
                            "avg_cash_left_by_whole_shares_pct": float(((pos - sh * r["px"]) / pos).mean() * 100),
                            "median_position_pct_of_adv20": float(part.median() * 100),
                            "p95_position_pct_of_adv20": float(part.quantile(0.95) * 100),
                            "modeled_impact_one_way_median_bp": float(imp.median() * 1e4),
                            "modeled_impact_one_way_p95_bp": float(imp.quantile(0.95) * 1e4)}
        res[win] = w
    return res


def main():
    os.makedirs(OUT, exist_ok=True)
    res = {"note": "INFO ONLY, not a gate. BACKTEST positions; impact is MODELED.", "T90": t90_effects(), "T95": t95_effects()}
    json.dump(res, open(os.path.join(OUT, "size_effects.json"), "w"), indent=1)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
