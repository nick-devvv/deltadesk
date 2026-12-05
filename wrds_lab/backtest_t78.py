"""T7 turn-of-month and T8 pre-FOMC (daily) backtests on SPY, research window 1997-2021.

Pre-registration (approved 2026-11-10): TradingVault/Research/2026-11-10-t78-prereg.md
FOMC scheduled dates: ~/trading/data/t78/fomc_scheduled.csv (scraped from federalreserve.gov
fomchistorical pages by github.com/mustafa-waqar98/pre-FOMC-drift; spot-checked vs Wikipedia).

Usage: python3 backtest_t78.py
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

for cand in ("~/mnt/trading/data/t78", "~/trading/data/t78"):
    D = os.path.expanduser(cand)
    if os.path.isdir(D):
        break
os.makedirs(os.path.join(D, "results"), exist_ok=True)
START, END = pd.Timestamp("1997-01-02"), pd.Timestamp("2021-12-31")
SUBS = b56.SUBS
COST = 0.0005  # per side


def windows_tom(days):
    s = pd.Series(days, index=days)
    out = []
    months = s.groupby([days.year, days.month])
    keys = list(months.groups.keys())
    for k, nk in zip(keys[:-1], keys[1:]):
        cur, nxt = months.get_group(k).index, months.get_group(nk).index
        if len(cur) < 2 or len(nxt) < 3:
            continue
        buy, sell = cur[-2], nxt[2]
        out.append((buy, sell))
    return out


def windows_fomc(days):
    f = pd.read_csv(os.path.join(D, "fomc_scheduled.csv"), parse_dates=["decision_date"])["decision_date"]
    out = []
    for d in f:
        if d not in days:
            continue
        i = days.get_loc(d)
        if i > 0:
            out.append((days[i - 1], d))
    return out


def trades(win, days, r):
    rows = []
    for buy, sell in win:
        if buy < START - pd.Timedelta(days=7) or sell > END or buy < START:
            continue
        i, j = days.get_loc(buy), days.get_loc(sell)
        gross = float(np.prod(1 + r.iloc[i + 1:j + 1].to_numpy()) - 1)
        rows.append({"buy": buy, "sell": sell, "n": j - i, "gross": gross})
    t = pd.DataFrame(rows)
    t["r1"] = t["gross"] - 2 * COST
    t["r2"] = t["gross"] - 4 * COST
    return t


def stats(t, r, days, n_rand=1000, seed=3):
    x = t["r2"].to_numpy()
    yrs = t["buy"].dt.year
    g = t.groupby(yrs)["r2"].agg(["sum", "count"])
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[idx].sum(1) / g["count"].to_numpy()[idx].sum(1)
    subs = {}
    for y0, y1 in SUBS:
        s = t[(yrs >= y0) & (yrs <= y1)]["r2"]
        subs[f"{y0}-{y1}"] = {"trades": int(len(s)), "mean": float(s.mean())}
    # random windows: same count, same lengths, random start days in the window
    ev = np.where((days >= START) & (days <= END))[0]
    rv = r.to_numpy()
    cum = np.concatenate([[0.0], np.cumsum(np.log1p(np.nan_to_num(rv)))])
    lens = t["n"].to_numpy()
    rand = []
    for _ in range(n_rand):
        st = rng.choice(ev[:-10], size=len(lens))
        g_ = np.exp(cum[st + lens + 1] - cum[st + 1]) - 1
        rand.append(float((g_ - 4 * COST).mean()))
    p = x
    return {"trades": int(len(x)), "win_rate": float((x > 0).mean()), "mean_2x": float(x.mean()),
            "mean_1x": float(t["r1"].mean()), "avg_win": float(x[x > 0].mean()), "avg_loss": float(x[x <= 0].mean()),
            "pf": float(p[p > 0].sum() / -p[p < 0].sum()), "ci90": [float(np.percentile(bm, 5)), float(np.percentile(bm, 95))],
            "subperiods": subs, "random_p90": float(np.percentile(rand, 90)), "random_median": float(np.median(rand)),
            "mean_without_top5": float(np.sort(x)[:-5].mean()),
            "by_year": {int(y): float(v) for y, v in t.groupby(yrs)["r2"].mean().items()}}


def sleeve(t, days, r, rf):
    """Daily returns: SPY while held, T-bills otherwise, 1x costs on buy and sell days."""
    held = np.zeros(len(days), dtype=bool)
    cost = np.zeros(len(days))
    for row in t.itertuples():
        i, j = days.get_loc(row.buy), days.get_loc(row.sell)
        held[i + 1:j + 1] = True
        cost[i + 1] += COST
        cost[j] += COST
    out = np.where(held, r.to_numpy(), rf.to_numpy()) - cost
    s = pd.Series(out, index=days)
    return s[(s.index >= START) & (s.index <= END)]


def sharpe(x, rf):
    ex = x - rf.reindex(x.index).fillna(0)
    return float(ex.mean() / ex.std() * np.sqrt(252))


def main():
    days, C, O, RET, dl, ff, RAWO = b56.panels()
    r = RET[84398].fillna(0.0)
    res = {}
    sl = {}
    for name, win in (("T7", windows_tom(days)), ("T8", windows_fomc(days))):
        t = trades(win, days, r)
        st = stats(t, r, days)
        subs = [v for v in st["subperiods"].values() if v["trades"] > 0]
        pos = sum(1 for v in subs if v["mean"] > 0)
        st["checks"] = {"1_mean_pos_ci_excl_0_2x": st["mean_2x"] > 0 and st["ci90"][0] > 0,
                        "2_pos_4_of_5": pos >= 4, "subperiods_pos": f"{pos}/{len(subs)}",
                        "3_beats_random_p90": st["mean_2x"] > st["random_p90"],
                        "4_pos_without_top5": st["mean_without_top5"] > 0}
        sl[name] = sleeve(t, days, r, ff)
        st["sleeve_sharpe"] = sharpe(sl[name], ff)
        st["sleeve_cagr"] = float((1 + sl[name]).prod() ** (252 / len(sl[name])) - 1)
        res[name] = st
    # T6 R2 portfolio daily returns (research window)
    _, r6 = b56.t6_portfolio("R2", days, C, O, ff)
    r6 = r6[(r6.index >= START) & (r6.index <= END)]
    sl["T6R2"] = r6
    spy = r[(r.index >= START) & (r.index <= END)]
    res["T6R2_sharpe"] = sharpe(r6, ff)
    res["spy_sharpe"] = sharpe(spy, ff)
    ex = {k: (v - ff.reindex(v.index).fillna(0)) for k, v in sl.items()}
    res["corr"] = pd.DataFrame(ex).corr().round(3).to_dict()

    def blend(keys):
        df = pd.DataFrame({k: ex[k] for k in keys}).dropna()
        w = 1 / df.std()
        b = (df * w).sum(axis=1) / w.sum()
        return float(b.mean() / b.std() * np.sqrt(252))
    res["blend_equal_risk_sharpe"] = {"T6R2+T7": blend(["T6R2", "T7"]), "T6R2+T8": blend(["T6R2", "T8"]),
                                      "T6R2+T7+T8": blend(["T6R2", "T7", "T8"])}
    with open(os.path.join(D, "results", "t78_summary.json"), "w") as fh:
        json.dump(res, fh, indent=1, default=str)
    for k in ("T7", "T8"):
        s = res[k]
        print(f"== {k}: n={s['trades']} win={s['win_rate']:.3f} mean2x={s['mean_2x']*100:.3f}% (1x {s['mean_1x']*100:.3f}%) "
              f"PF={s['pf']:.2f} CI={[round(v*100, 3) for v in s['ci90']]} rand_p90={s['random_p90']*100:.3f}% "
              f"w/o top5={s['mean_without_top5']*100:.3f}% sleeve Sharpe={s['sleeve_sharpe']:.2f} CAGR={s['sleeve_cagr']*100:.2f}%")
        print("   subs", {a: (b['trades'], round(b['mean'] * 100, 3)) for a, b in s['subperiods'].items()})
        print("   checks", s["checks"])
    print("T6R2 sharpe", round(res["T6R2_sharpe"], 3), "SPY", round(res["spy_sharpe"], 3))
    print("corr", res["corr"])
    print("blends", res["blend_equal_risk_sharpe"])


if __name__ == "__main__":
    main()
