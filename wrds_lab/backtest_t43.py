"""T43: gradient-boosting model over a day trader's chart inputs, SPY, 30-minute holds, walk-forward.

Pre-registration: TradingVault/Research/2026-11-11-t42-t43-prereg.md
Usage: python3 backtest_t43.py research | sealed (ONCE, only after a research pass) | info2026
"""
import ast
import json
import os
import re
import sys

import numpy as np
import pandas as pd

MODE = sys.argv[1] if len(sys.argv) > 1 else ""
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = next(os.path.expanduser(c) for c in ("~/mnt/trading/data", "~/trading/data") if os.path.isdir(os.path.expanduser(c)))
D, OUT = os.path.join(DATA, "t41"), os.path.join(DATA, "t43")
HALF = {2016: (.0053, .0050), 2017: (.0053, .0051), 2018: (.0064, .0058), 2019: (.0063, .0055), 2020: (.0084, .0065),
        2021: (.0073, .0057), 2022: (.0117, .0078), 2023: (.0103, .0055), 2024: (.0145, .0073), 2025: (.0235, .0084),
        2026: (.0172, .0086)}
FEE_RT, E0, NRAND, HOLD = 0.3e-4, 3000.0, 200, 30
EARLY = ast.literal_eval(re.search(r"EARLY = (\{.*?\})", open(os.path.join(HERE, "backtest_t12.py")).read(), re.S).group(1))
FOMC = set(json.load(open(os.path.join(D, "fomc_days.json"))))
FOLDS = {"research": [2018, 2019, 2020, 2021], "sealed": [2022, 2023, 2024, 2025], "info2026": [2026]}


def load():
    parts = [pd.read_parquet(os.path.join(D, f"spy_ext_{y}.parquet")) for y in range(2016, 2027)
             if os.path.exists(os.path.join(D, f"spy_ext_{y}.parquet"))]
    d = pd.concat(parts, ignore_index=True)
    d["ts"] = pd.to_datetime(d["ts"])
    d = d.drop_duplicates("ts").sort_values("ts")
    d["m"] = d["ts"].dt.hour * 60 + d["ts"].dt.minute
    d = d[(d["m"] >= 240) & (d["m"] <= 959)]
    d["day"] = d["ts"].dt.strftime("%Y-%m-%d")
    return d[~d["day"].isin(EARLY)].reset_index(drop=True)


def ema(x, n):
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def features(d):
    reg = d[d["m"] >= 570].copy()
    reg["k5"] = (reg["m"] - 570) // 5
    reg["pv"] = (reg["h"] + reg["l"] + reg["c"]) / 3 * reg["v"]
    reg["cpv"] = reg.groupby("day")["pv"].cumsum()
    reg["cv"] = reg.groupby("day")["v"].cumsum()
    b5 = reg.groupby(["day", "k5"], sort=True).agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"),
                                                   v=("v", "sum"), cpv=("cpv", "last"), cv=("cv", "last")).reset_index()
    c5 = b5["c"].to_numpy()
    macd = ema(c5, 12) - ema(c5, 26)
    hist = macd - ema(macd, 9)
    b5["macd_hist"] = hist / c5
    b5["macd_chg"] = np.r_[np.nan, np.diff(hist)] / c5
    b5["ema_spread"] = (ema(c5, 8) - ema(c5, 21)) / c5
    b5["vs_sma200"] = c5 / pd.Series(c5).rolling(200).mean().to_numpy() - 1
    b5["vol_ratio"] = b5["v"] / b5["v"].rolling(20).mean().shift(1)
    b5["vs_vwap"] = c5 / (b5["cpv"] / b5["cv"]) - 1
    rng = (b5["h"] - b5["l"]).replace(0, np.nan)
    body = b5["c"] - b5["o"]
    b5["body"] = body / rng
    b5["upper"] = (b5["h"] - b5[["o", "c"]].max(axis=1)) / rng
    b5["lower"] = (b5[["o", "c"]].min(axis=1) - b5["l"]) / rng
    po, pc = b5["o"].shift(1), b5["c"].shift(1)
    b5["engulf"] = np.where((pc < po) & (b5["c"] > b5["o"]) & (b5["c"] >= po) & (b5["o"] <= pc), 1,
                            np.where((pc > po) & (b5["c"] < b5["o"]) & (b5["c"] <= po) & (b5["o"] >= pc), -1, 0))
    ab = body.abs()
    b5["hammer"] = np.where(((b5["lower"] * rng) >= 2 * ab) & ((b5["upper"] * rng) <= ab), 1,
                            np.where(((b5["upper"] * rng) >= 2 * ab) & ((b5["lower"] * rng) <= ab), -1, 0))
    # hourly trend: close vs SMA20 of completed hourly closes
    reg["k60"] = (reg["m"] - 570) // 60
    hr = reg.groupby(["day", "k60"], sort=True)["c"].last().reset_index()
    hr["sma20"] = hr["c"].rolling(20).mean()
    hr_first = hr.reset_index().groupby("day")["index"].first().to_dict()
    # daily
    dd = reg.groupby("day").agg(open=("o", "first"), high=("h", "max"), low=("l", "min"), close=("c", "last"))
    dd["prev_close"] = dd["close"].shift(1)
    dd["prev_high"], dd["prev_low"] = dd["high"].shift(1), dd["low"].shift(1)
    dd["daily_trend"] = dd["prev_close"] / dd["close"].rolling(20).mean().shift(1) - 1
    pre = d[d["m"] < 570].groupby("day").agg(pmh=("h", "max"), pml=("l", "min"), npre=("h", "size"))
    orr = reg[reg["m"] <= 584].groupby("day").agg(orh=("h", "max"), orl=("l", "min"))
    rows = []
    allg = {k: g for k, g in d.groupby("day")}
    hrc, hrs = hr["c"].to_numpy(), hr["sma20"].to_numpy()
    for day, g5 in b5.groupby("day"):
        if day in FOMC or day not in dd.index or pd.isna(dd.at[day, "prev_close"]):
            continue
        g = allg[day]
        ma, ca, oa = g["m"].to_numpy(), g["c"].to_numpy(float), g["o"].to_numpy(float)
        rm = ma >= 570
        mreg, oreg, creg = ma[rm], oa[rm], ca[rm]
        lr = np.r_[np.nan, np.diff(np.log(creg))]
        orh, orl = (orr.at[day, "orh"], orr.at[day, "orl"]) if day in orr.index else (np.nan, np.nan)
        pmh, pml = (pre.at[day, "pmh"], pre.at[day, "pml"]) if day in pre.index and pre.at[day, "npre"] >= 10 else (np.nan, np.nan)
        y = int(day[:4])
        for r in g5.itertuples():
            if not (3 <= r.k5 <= 65):
                continue
            te = 570 + 5 * r.k5 + 4                    # last minute of the 5-min bar
            em = te + 1
            ie = np.searchsorted(mreg, em)
            if ie >= len(mreg):
                continue
            xm = min(mreg[ie] + HOLD, 955)
            ix = np.searchsorted(mreg, xm)
            if ix >= len(mreg) or ix <= ie:
                continue
            c = r.c
            jt = np.searchsorted(ma, te, side="right") - 1
            rets = {}
            for n in (5, 15, 30, 60):
                jb = np.searchsorted(ma, te - n, side="right") - 1
                rets[f"ret{n}"] = ca[jt] / ca[jb] - 1 if jb >= 0 else np.nan
            jr = np.searchsorted(mreg, te, side="right")
            rv = np.nanstd(lr[max(1, jr - 30):jr]) if jr > 5 else np.nan
            done_h = (5 * (r.k5 + 1)) // 60
            hi = hr_first[day] + done_h - 1
            hv = hrs[hi] if hi >= 0 else np.nan
            rows.append({"day": day, "year": y, "k5": r.k5, "entry_min": int(mreg[ie]), "entry": oreg[ie], "exit": oreg[ix],
                         **rets, "vs_vwap": r.vs_vwap, "macd_hist": r.macd_hist, "macd_chg": r.macd_chg,
                         "ema_spread": r.ema_spread, "vs_sma200": r.vs_sma200,
                         "hourly_trend": (c / hv - 1) if hv == hv else np.nan, "daily_trend": dd.at[day, "daily_trend"],
                         "gap": dd.at[day, "open"] / dd.at[day, "prev_close"] - 1,
                         "or_pos": (c - orl) / (orh - orl) if orh > orl else np.nan,
                         "or_break": 1 if c > orh else (-1 if c < orl else 0),
                         "d_pmh": c / pmh - 1, "d_pml": c / pml - 1, "d_pdh": c / dd.at[day, "prev_high"] - 1,
                         "d_pdl": c / dd.at[day, "prev_low"] - 1, "body": r.body, "upper": r.upper, "lower": r.lower,
                         "engulf": r.engulf, "hammer": r.hammer, "vol_ratio": r.vol_ratio, "rvol30": rv,
                         "tod": te - 570, "weekday": pd.Timestamp(day).weekday()})
    f = pd.DataFrame(rows)
    f["r"] = f["exit"] / f["entry"] - 1
    f["label"] = (f["r"] > 0).astype(int)
    return f


FEATS = ["ret5", "ret15", "ret30", "ret60", "vs_vwap", "macd_hist", "macd_chg", "ema_spread", "vs_sma200", "hourly_trend",
         "daily_trend", "gap", "or_pos", "or_break", "d_pmh", "d_pml", "d_pdh", "d_pdl", "body", "upper", "lower", "engulf",
         "hammer", "vol_ratio", "rvol30", "tod", "weekday"]


def trade(f, p):
    """One position at a time; p = P(up) per decision row (same order as f, sorted by day/k5)."""
    out, free_day, free_min = [], None, -1
    for i, r in enumerate(f.itertuples()):
        if r.day == free_day and r.entry_min < free_min:
            continue
        side = 1 if p[i] >= 0.55 else (-1 if p[i] <= 0.45 else 0)
        if not side:
            continue
        eh, xh = HALF[r.year]
        e_half = eh if r.entry_min < 630 else xh
        cost = (e_half + xh) / r.entry + FEE_RT
        out.append({"day": r.day, "year": r.year, "entry_min": r.entry_min, "side": side, "r": r.r,
                    "net": side * r.r - cost, "net2": side * r.r - 2 * cost, "cost": cost, "p": p[i]})
        free_day, free_min = r.day, min(r.entry_min + HOLD, 955)
    return pd.DataFrame(out)


def main():
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.metrics import roc_auc_score
    from sklearn.inspection import permutation_importance
    f = pd.read_parquet(os.path.join(OUT, "features.parquet")).sort_values(["day", "k5"]).reset_index(drop=True)
    trades, aucs, model = [], {}, None
    for Y in FOLDS[MODE]:
        tr_ = f[f["year"] < Y]
        te_ = f[f["year"] == Y].reset_index(drop=True)
        model = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, max_leaf_nodes=15, l2_regularization=1.0,
                                               random_state=43)
        model.fit(tr_[FEATS], tr_["label"])
        p = model.predict_proba(te_[FEATS])[:, 1]
        aucs[Y] = float(roc_auc_score(te_["label"], p))
        trades.append(trade(te_, p))
        last_te, last_p = te_, p
    t = pd.concat(trades, ignore_index=True)
    os.makedirs(OUT, exist_ok=True)
    t.to_parquet(os.path.join(OUT, f"t43_{MODE}_trades.parquet"), index=False)
    x = t["net"].to_numpy() * 1e4
    g = t.groupby("day")["net"].agg(["sum", "count"])
    kk = np.random.default_rng(430).integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[kk].sum(1) / g["count"].to_numpy()[kk].sum(1) * 1e4
    rng = np.random.default_rng(43)
    rnd = np.array([(np.where(rng.random(len(t)) < 0.5, 1, -1) * t["r"] - t["cost"]).mean() * 1e4 for _ in range(NRAND)])
    daily = t.groupby("day")["net"].sum()
    eq = (1 + daily).cumprod()
    ndays = f[f["year"].isin(FOLDS[MODE])]["day"].nunique()
    cagr = eq.iloc[-1] ** (252 / ndays) - 1
    by_year = {int(k): float(v * 1e4) for k, v in t.groupby("year")["net"].mean().items()}
    imp = permutation_importance(model, last_te[FEATS], last_te["label"], scoring="roc_auc", n_repeats=3, random_state=43)
    top = sorted(zip(FEATS, imp.importances_mean), key=lambda z: -z[1])[:8]
    res = {"mode": MODE, "folds": FOLDS[MODE], "decision_rows": int(f["year"].isin(FOLDS[MODE]).sum()), "trades": int(len(t)),
           "trades_per_day": float(len(t) / ndays), "long_share": float((t["side"] == 1).mean()),
           "hit_rate": float((t["side"] * t["r"] > 0).mean()), "auc_by_year": aucs,
           "gross_bp": float((t["side"] * t["r"]).mean() * 1e4), "cost_bp": float(t["cost"].mean() * 1e4),
           "mean_net_bp": float(x.mean()), "ci95_net_bp": [float(np.percentile(bm, 2.5)), float(np.percentile(bm, 97.5))],
           "mean_net_2x_bp": float(t["net2"].mean() * 1e4), "random_dir_p90_bp": float(np.percentile(rnd, 90)),
           "random_dir_median_bp": float(np.median(rnd)), "by_year_net_bp": by_year,
           "account_1x_info": {"cagr": float(cagr), "usd_per_year_cagr_x_3k": float(cagr * E0),
                               "worst_drop": float((eq / eq.cummax() - 1).min())},
           "top_features_last_fold": [(a, round(float(b), 4)) for a, b in top]}
    bp = os.path.join(DATA, "t30", "t12a_research_1.0.parquet")
    if MODE == "research" and os.path.exists(bp):
        band = pd.read_parquet(bp)["r"]
        s = daily.copy(); s.index = pd.to_datetime(s.index)
        j = pd.concat([s.reindex(band.index), band], axis=1)
        j = j[(j.index >= "2018-01-01")].fillna(0.0)
        res["corr_daily_with_T12a_info"] = float(j.corr().iloc[0, 1])
    if MODE == "research":
        res["checks"] = {"1_mean_pos_ci_excl_0": bool(x.mean() > 0 and res["ci95_net_bp"][0] > 0),
                         "2_above_random_p90": bool(x.mean() > res["random_dir_p90_bp"]),
                         "3_pos_at_2x_costs": bool(res["mean_net_2x_bp"] > 0),
                         "4_years_3_of_4": bool(sum(v > 0 for v in by_year.values()) >= 3)}
        res["pass"] = all(res["checks"].values())
    json.dump(res, open(os.path.join(OUT, f"t43_{MODE}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if MODE not in FOLDS:
        raise SystemExit(__doc__)
    if MODE == "sealed":
        rp = os.path.join(OUT, "t43_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")):
            raise SystemExit("sealed runs only after a research pass")
    main()
