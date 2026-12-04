"""T81: I06 VIX-curve gate for buying premium. Research window 2009-09-18..2021-12-31.

Pre-registration: TradingVault/Research/2026-12-04-t81-prereg.md (rules fixed before the pull; nothing here is tuned).
Run:  python3 ~/trading/deltadesk/wrds_lab/backtest_t81.py
Needs ~/trading/data/t81/ (pull_t81.py), ~/trading/data/t51/vix.parquet and vix3m.csv.
"""
import glob
import json
import os

import numpy as np
import pandas as pd

D = os.path.expanduser("~/trading/data")
START, END = pd.Timestamp("2009-09-18"), pd.Timestamp("2021-12-31")
HOLD, DTE_LO, DTE_HI, DTE_TGT = 5, 21, 45, 30
MAX_SPREAD, MIN_OI = 0.20, 100
rng = np.random.default_rng(81)

opt = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(f"{D}/t81/opt_*.parquet"))], ignore_index=True)
sp = pd.read_parquet(f"{D}/t81/secprd.parquet")
sp["date"] = pd.to_datetime(sp["date"])
close = sp.drop_duplicates("date").set_index("date")["close"].sort_index()
opt["K"] = opt["strike_price"].astype(float) / 1000.0
opt["dte"] = (opt["exdate"] - opt["date"]).dt.days
opt = opt[(opt["best_bid"].notna()) & (opt["best_offer"].notna())]
by_day = {d: g for d, g in opt.groupby("date")}

vix = pd.read_parquet(f"{D}/t51/vix.parquet")
vix["date"] = pd.to_datetime(vix["date"])
vix = vix.set_index("date")["vix"].astype(float)
v3 = pd.read_csv(f"{D}/t51/vix3m.csv")
v3["date"] = pd.to_datetime(v3["DATE"], format="%m/%d/%Y")
v3 = v3.set_index("date")["CLOSE"].astype(float)
ratio = (vix / v3).dropna()

days = [d for d in close.index if START <= d <= END]
pos = {d: i for i, d in enumerate(close.index)}
rows, drops = [], {"no_ratio": 0, "no_contract": 0, "illiquid": 0, "no_exit": 0}
for d in days:
    i = pos[d]
    if i + HOLD >= len(close.index):
        continue
    x = close.index[i + HOLD]
    if x > END or d not in ratio.index or d not in by_day:
        drops["no_ratio"] += d not in ratio.index
        continue
    g = by_day[d]
    g = g[(g["dte"] >= DTE_LO) & (g["dte"] <= DTE_HI)]
    if g.empty:
        drops["no_contract"] += 1
        continue
    ex = g.loc[(g["dte"] - DTE_TGT).abs().sort_values(kind="stable").index[0], "exdate"]
    gg = g[g["exdate"] == ex]
    ks = np.sort(gg["K"].unique())
    k = ks[np.argmin(np.abs(ks - close[d]))]  # nearest; argmin takes the first = lower strike on ties
    c = gg[(gg["K"] == k) & (gg["cp_flag"] == "C")]
    p = gg[(gg["K"] == k) & (gg["cp_flag"] == "P")]
    if c.empty or p.empty:
        drops["no_contract"] += 1
        continue
    c, p = c.iloc[0], p.iloc[0]
    ok = True
    for leg in (c, p):
        mid = (leg.best_bid + leg.best_offer) / 2
        if not (leg.best_bid > 0 and leg.best_offer > leg.best_bid and (leg.best_offer - leg.best_bid) / mid <= MAX_SPREAD
                and leg.open_interest >= MIN_OI):
            ok = False
    if not ok:
        drops["illiquid"] += 1
        continue
    gx = by_day.get(x)
    cx = px = None
    if gx is not None:
        m = gx[(gx["exdate"] == ex) & (gx["K"] == k)]
        cx = m[m["cp_flag"] == "C"]
        px = m[m["cp_flag"] == "P"]
    if gx is None or cx.empty or px.empty or not (cx.iloc[0].best_bid > 0 and px.iloc[0].best_bid > 0):
        drops["no_exit"] += 1
        continue
    cx, px = cx.iloc[0], px.iloc[0]

    def ret(legs_in, legs_out, mult):
        # mult 1: ask-in / bid-out.  mult 2: ask + half spread in, bid - half spread out (floored at 0).
        sell = sum(max(l.best_bid - (mult - 1) * (l.best_offer - l.best_bid) / 2, 0) for l in legs_out)
        buy = sum(l.best_offer + (mult - 1) * (l.best_offer - l.best_bid) / 2 for l in legs_in)
        return (sell - buy) / buy

    rows.append(dict(date=d, month=d.strftime("%Y-%m"), ratio=float(ratio[d]), gate=bool(ratio[d] >= 1.0),
                     s1=ret([c, p], [cx, px], 1), s2=ret([c, p], [cx, px], 2),
                     c1=ret([c], [cx], 1), c2=ret([c], [cx], 2)))
T = pd.DataFrame(rows)
n_all = len(T)


def boot_mean(df, col, nb=10000):
    g = df.groupby("month")[col].agg(["sum", "count"])
    s, n = g["sum"].to_numpy(), g["count"].to_numpy()
    idx = rng.integers(0, len(g), size=(nb, len(g)))
    m = s[idx].sum(1) / n[idx].sum(1)
    return float(np.percentile(m, 2.5)), float(np.percentile(m, 97.5))


def stats(df, col):
    r = df[col].to_numpy()
    if len(r) == 0:
        return {}
    w, l = r[r > 0], r[r <= 0]
    eq = np.cumsum(r) / HOLD  # equal sleeves: each daily trade uses 1/5 of equity
    return dict(n=len(r), months=int(df["month"].nunique()), win=float((r > 0).mean()), avg_win=float(w.mean()) if len(w) else 0.0,
                avg_loss=float(l.mean()) if len(l) else 0.0, mean=float(r.mean()),
                pf=float(w.sum() / -l.sum()) if l.sum() < 0 else float("inf"),
                maxdd=float((eq - np.maximum.accumulate(eq)).min()), ci=boot_mean(df, col))


on, off = T[T.gate], T[~T.gate]
res = dict(valid_days=n_all, drops=drops, share_on=len(on) / n_all)
for name, df in (("on", on), ("off", off), ("all", T)):
    for col in ("s1", "s2", "c1", "c2"):
        res[f"{name}_{col}"] = stats(df, col)

# random same-size subsets (primary straddle, base cost)
rand = np.array([T["s1"].sample(len(on), random_state=int(rng.integers(1e9))).mean() for _ in range(1000)])
res["random_p50"], res["random_p90"] = float(np.percentile(rand, 50)), float(np.percentile(rand, 90))
res["random_p90_call"] = float(np.percentile([T["c1"].sample(len(on), random_state=int(rng.integers(1e9))).mean() for _ in range(1000)], 90))

# gate-on minus gate-off, month bootstrap
months = sorted(T["month"].unique())
gm = T.groupby(["month", "gate"])["s1"].agg(["sum", "count"]).unstack(fill_value=0)
so, no_, sf, nf = (gm[("sum", True)].to_numpy(), gm[("count", True)].to_numpy(), gm[("sum", False)].to_numpy(), gm[("count", False)].to_numpy())
idx = rng.integers(0, len(months), size=(10000, len(months)))
diff = (so[idx].sum(1) / np.maximum(no_[idx].sum(1), 1)) - (sf[idx].sum(1) / np.maximum(nf[idx].sum(1), 1))
res["diff_on_minus_off"] = dict(mean=float(on["s1"].mean() - off["s1"].mean()), ci=[float(np.percentile(diff, 2.5)), float(np.percentile(diff, 97.5))])

# sub-periods (gate-on, primary)
subs = {"2009-09..2013": (START, pd.Timestamp("2013-12-31")), "2014..2017": (pd.Timestamp("2014-01-01"), pd.Timestamp("2017-12-31")),
        "2018..2021": (pd.Timestamp("2018-01-01"), END)}
res["subperiods_on_s1"] = {k: dict(n=int(((on.date >= a) & (on.date <= b)).sum()),
                                    mean=float(on[(on.date >= a) & (on.date <= b)]["s1"].mean())) for k, (a, b) in subs.items()}
res["on_days_by_year"] = on.groupby(on.date.dt.year).size().to_dict()

checks = dict(c1=bool(res["on_s1"]["mean"] > 0 and res["on_s1"]["ci"][0] > 0), c2=bool(res["on_s1"]["mean"] > res["random_p90"]),
              c3=bool(res["on_s2"]["mean"] > 0),
              c4=bool(sum(v["mean"] > 0 for v in res["subperiods_on_s1"].values() if v["n"] > 0) >= 2))
res["checks"] = checks
res["inconclusive"] = bool(len(on) < 40 or on["month"].nunique() < 12)
res["verdict"] = "INCONCLUSIVE" if res["inconclusive"] else ("PASS" if all(checks.values()) else "FAIL")
os.makedirs(f"{D}/t81", exist_ok=True)
json.dump(res, open(f"{D}/t81/t81_research.json", "w"), indent=1, default=str)
T.to_parquet(f"{D}/t81/t81_trades.parquet", index=False)
print(json.dumps(res, indent=1, default=str))
