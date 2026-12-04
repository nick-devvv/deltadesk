"""T32: QQQ 5-minute opening-range breakout (Zarattini & Aziz 2023), shares, intraday, 1-minute Alpaca SIP bars.

Pre-registration + Amendment 1 (costs): TradingVault/Research/2026-11-11-t32-t33-prereg.md
Usage: python3 backtest_t32.py research | sealed (ONCE, only after a research pass) | info2026
"""
import json
import os
import sys

import numpy as np
import pandas as pd

MODE = sys.argv[1] if len(sys.argv) > 1 else ""
D = next((os.path.expanduser(c) for c in ("~/mnt/trading/data/t32", "~/trading/data/t32")
          if os.path.isdir(os.path.expanduser(c))), os.path.expanduser("~/trading/data/t32"))
DATA = os.path.dirname(D)
R_DIR = os.path.join(D, "results")
WINS = {"research": ("2016-01-01", "2021-12-31"), "sealed": ("2022-01-01", "2025-12-31"), "info2026": ("2026-01-01", "2099-12-31")}
SUBS = {"research": [(2016, 2017), (2018, 2019), (2020, 2021)], "sealed": [(2022, 2023), (2024, 2025)], "info2026": []}
ENTRY_HALF = {2016: 0.005, 2017: 0.005, 2018: 0.005, 2019: 0.0075}      # Amendment 1; 2020 onward 0.0125
EXIT_HALF, STOP_SLIP, FEE = 0.005, 0.01, 0.3e-4
E0, RISK, TGT_R, NRAND = 3000.0, 0.01, 10.0, 200


def entry_half(y):
    return ENTRY_HALF.get(y, 0.0125)


def load(a, b):
    parts = [pd.read_parquet(os.path.join(D, f"qqq_{y}.parquet")) for y in range(int(a[:4]), min(int(b[:4]), 2100) + 1)
             if os.path.exists(os.path.join(D, f"qqq_{y}.parquet"))]
    d = pd.concat(parts, ignore_index=True)
    d["ts"] = pd.to_datetime(d["ts"])
    d = d[(d["ts"] >= a) & (d["ts"] < pd.Timestamp(b) + pd.Timedelta(days=1))].sort_values("ts")
    return d.drop_duplicates("ts")


def side_outcome(side, entry, stop, o, h, l, i5, end, t_px):
    if side * (entry - stop) <= 0:
        return None
    rr = abs(entry - stop)
    tgt = entry + side * TGT_R * rr
    hh, ll, oo = h[i5:end], l[i5:end], o[i5:end]
    hs = (ll <= stop) if side == 1 else (hh >= stop)
    ht = (hh >= tgt) if side == 1 else (ll <= tgt)
    js = int(np.argmax(hs)) if hs.any() else None
    jt = int(np.argmax(ht)) if ht.any() else None
    both = False
    if js is not None and (jt is None or js <= jt):
        px = min(stop, oo[js]) if side == 1 else max(stop, oo[js])
        kind, both = "stop", (jt is not None and jt == js)
    elif jt is not None:
        px, kind = tgt, "target"
    else:
        px, kind = t_px, "time"
    return {"R": rr, "gross": side * (px - entry), "kind": kind, "both": both}


def day_outcome(ts, o, h, l, c):
    m = ts.hour * 60 + ts.minute
    idx = {int(mm): i for i, mm in enumerate(m)}
    if any(k not in idx for k in range(570, 576)):
        return None
    i0, i4, i5 = idx[570], idx[574], idx[575]
    O, C = o[i0], c[i4]
    H, L = h[i0:i4 + 1].max(), l[i0:i4 + 1].min()
    entry = o[i5]
    if 955 in idx:
        end, t_px = idx[955], o[idx[955]]
    else:
        before = np.where(m < 955)[0]
        end, t_px = int(before[-1]) + 1, c[before[-1]]
    oc = int(round(C * 100)) - int(round(O * 100))
    return {"dir": 0 if oc == 0 else (1 if oc > 0 else -1), "entry": entry,
            1: side_outcome(1, entry, L, o, h, l, i5, end, t_px), -1: side_outcome(-1, entry, H, o, h, l, i5, end, t_px)}


def outcomes(bars):
    out = {}
    ts = pd.DatetimeIndex(bars["ts"])
    o, h, l, c = (bars[k].to_numpy(float) for k in ("o", "h", "l", "c"))
    dates = ts.normalize()
    cut = np.r_[0, np.flatnonzero(dates[1:] != dates[:-1]) + 1, len(ts)]
    for a, b in zip(cut[:-1], cut[1:]):
        r = day_outcome(ts[a:b], o[a:b], h[a:b], l[a:b], c[a:b])
        if r is not None:
            out[dates[a]] = r
    return out


def net(x, entry, year, cm):
    cost = cm * (entry_half(year) + EXIT_HALF + (STOP_SLIP if x["kind"] == "stop" else 0.0) + FEE * entry)
    return x["gross"] - cost


def simulate(oc, all_days, cm=1.0):
    E, rows, eq = E0, [], []
    for d in all_days:
        r = oc.get(d)
        pnl = 0.0
        if r is not None and r["dir"] != 0 and r[r["dir"]] is not None:
            x, entry = r[r["dir"]], r["entry"]
            lev = 4.0 if E >= 2000 else 1.0
            sh_risk, sh_cap = RISK * E / x["R"], lev * E / entry
            sh = int(np.floor(min(sh_risk, sh_cap)))
            n = net(x, entry, d.year, cm)
            if sh > 0:
                pnl = sh * n
                rows.append({"date": d, "dir": r["dir"], "entry": entry, "R": x["R"], "kind": x["kind"], "both": x["both"],
                             "gross_R": x["gross"] / x["R"], "net_R": n / x["R"], "shares": sh, "pnl": pnl,
                             "lev": sh * entry / E, "cap_bound": sh_cap < sh_risk, "equity_open": E})
        E += pnl
        eq.append((d, E))
    return pd.DataFrame(rows), pd.Series(dict(eq))


def random_means(oc, days, rng, cm=1.0):
    res = []
    for _ in range(NRAND):
        v = []
        for d in days:
            s = 1 if rng.random() < 0.5 else -1
            x = oc[d][s]
            if x is not None:
                v.append(net(x, oc[d]["entry"], d.year, cm) / x["R"])
        res.append(np.mean(v))
    return np.array(res)


def daily_series(name, win):
    try:
        if name == "spy":
            if win == "info2026":
                d = pd.read_parquet(os.path.join(DATA, "t12_fresh", "spy_daily.parquet"))
            else:
                d = pd.read_parquet(os.path.join(DATA, "t56" if win == "research" else "t6_sealed", "dsf.parquet"),
                                    columns=["permno", "date", "ret"])
                d = d[d["permno"].astype(int) == 84398]
            s = d.assign(date=pd.to_datetime(d["date"])).set_index("date")["ret"].astype(float)
        else:
            s = pd.read_parquet(os.path.join(DATA, "t30", f"t12a_{win}_1.0.parquet"))["r"]
            s.index = pd.DatetimeIndex(s.index)
        return s[~s.index.duplicated(keep="last")]
    except Exception:
        return None


def run(mode):
    os.makedirs(R_DIR, exist_ok=True)
    if mode == "sealed":
        prev = os.path.join(R_DIR, "t32_research.json")
        if not (os.path.exists(prev) and json.load(open(prev)).get("pass")):
            raise SystemExit("T32 did not pass research: no sealed run (prereg).")
    a, b = WINS[mode]
    bars = load(a, b)
    oc = outcomes(bars)
    all_days = sorted(pd.DatetimeIndex(bars["ts"]).normalize().unique())
    tr, eq = simulate(oc, all_days, 1.0)
    tr2, eq2 = simulate(oc, all_days, 2.0)
    x = tr["net_R"].to_numpy()
    yrs = len(all_days) / 252
    rng = np.random.default_rng(320)
    bs = np.array([x[rng.integers(0, len(x), len(x))].mean() for _ in range(2000)])
    rnd = random_means(oc, list(tr["date"]), np.random.default_rng(32))
    wins, losses = tr[tr["pnl"] > 0], tr[tr["pnl"] <= 0]
    dret = eq.pct_change().fillna(eq.iloc[0] / E0 - 1)
    res = {"window": f"{all_days[0]:%Y-%m-%d}..{all_days[-1]:%Y-%m-%d}", "sessions": len(all_days),
           "sessions_with_first_candle": len(oc), "doji_days": int(sum(1 for r in oc.values() if r["dir"] == 0)),
           "trades": int(len(tr)), "long": int((tr["dir"] == 1).sum()), "short": int((tr["dir"] == -1).sum()),
           "win_rate": float((tr["net_R"] > 0).mean()), "avg_win_R": float(tr.loc[tr["net_R"] > 0, "net_R"].mean()),
           "avg_loss_R": float(tr.loc[tr["net_R"] <= 0, "net_R"].mean()),
           "mean_gross_R": float(tr["gross_R"].mean()), "mean_net_R": float(x.mean()),
           "mean_cost_R": float((tr["gross_R"] - tr["net_R"]).mean()), "median_R_size_usd": float(tr["R"].median()),
           "ci95_net_R": [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))],
           "mean_net_R_2x_cost": float(tr2["net_R"].mean()),
           "random_dir_p90": float(np.percentile(rnd, 90)), "random_dir_median": float(np.median(rnd)),
           "exits": tr["kind"].value_counts().to_dict(), "stop_and_target_same_bar": int(tr["both"].sum()),
           "profit_factor_usd": float(wins["pnl"].sum() / -losses["pnl"].sum()) if len(losses) else None,
           "avg_leverage": float(tr["lev"].mean()), "cap_bound_share": float(tr["cap_bound"].mean()),
           "account_3k": {"final": float(eq.iloc[-1]), "dollars": float(eq.iloc[-1] - E0),
                          "cagr": float((eq.iloc[-1] / E0) ** (1 / yrs) - 1),
                          "dollars_per_year_cagr_x_3k": float(((eq.iloc[-1] / E0) ** (1 / yrs) - 1) * E0),
                          "worst_drop": float((eq / eq.cummax() - 1).min()),
                          "final_2x_cost": float(eq2.iloc[-1])},
           "by_year_net_R": {int(y): float(g["net_R"].mean()) for y, g in tr.groupby(tr["date"].dt.year)},
           "by_year_trades": {int(y): int(len(g)) for y, g in tr.groupby(tr["date"].dt.year)}}
    for nm in ("spy", "band"):
        s = daily_series(nm, mode)
        if s is not None:
            j = dret.index.intersection(s.index)
            res[f"corr_daily_with_{nm}"] = float(np.corrcoef(dret.loc[j], s.loc[j])[0, 1]) if len(j) > 60 else None
    yy = tr["date"].dt.year
    subs = {f"{y0}-{y1}": float(tr.loc[(yy >= y0) & (yy <= y1), "net_R"].mean()) for y0, y1 in SUBS[mode]}
    res["subperiods_net_R"] = subs
    if mode == "research":
        pos = sum(v > 0 for v in subs.values())
        res["checks"] = {"1_mean_pos_ci95_excl_0": bool(x.mean() > 0 and res["ci95_net_R"][0] > 0),
                         "2_beats_random_dir_p90": bool(x.mean() > res["random_dir_p90"]),
                         "3_pos_at_2x_costs": bool(res["mean_net_R_2x_cost"] > 0),
                         "4_subperiods_2_of_3": bool(pos >= 2)}
        res["pass"] = all(res["checks"].values())
    elif mode == "sealed":
        res["sealed_pass"] = bool(x.mean() > 0 and x.mean() > res["random_dir_median"] and eq.iloc[-1] > E0)
    tr.to_parquet(os.path.join(R_DIR, f"t32_{mode}_trades.parquet"), index=False)
    json.dump(res, open(os.path.join(R_DIR, f"t32_{mode}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if MODE not in WINS:
        raise SystemExit(__doc__)
    run(MODE)
