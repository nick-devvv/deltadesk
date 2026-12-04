"""T41: KayCapitals confluence system on SPY (levels + 5-min break + 1-min retest + confirmation candle), shares.

Pre-registration: TradingVault/Research/2026-11-11-t41-prereg.md (+ Amendment A: FOMC days).
Usage: python3 backtest_t41.py research | sealed (ONCE, only after a research pass) | info2026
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
D, OUT = os.path.join(DATA, "t41"), os.path.join(DATA, "t41", "results")
WINS = {"research": ("2016-01-01", "2021-12-31"), "sealed": ("2022-01-01", "2025-12-31"), "info2026": ("2026-01-01", "2099-12-31")}
SUBS = {"research": [(2016, 2017), (2018, 2019), (2020, 2021)], "sealed": [(2022, 2023), (2024, 2025)], "info2026": []}
HALF = {2016: (.0053, .0050), 2017: (.0053, .0051), 2018: (.0064, .0058), 2019: (.0063, .0055), 2020: (.0084, .0065),
        2021: (.0073, .0057), 2022: (.0117, .0078), 2023: (.0103, .0055), 2024: (.0145, .0073), 2025: (.0235, .0084),
        2026: (.0172, .0086)}
STOP_SLIP, FEE_RT, E0, RISK, LEV, NRAND = 0.01, 0.3e-4, 3000.0, 0.01, 4.0, 200
MERGE, TOL, MIN_STOP = 0.10, 0.02, 0.10
EARLY = ast.literal_eval(re.search(r"EARLY = (\{.*?\})", open(os.path.join(HERE, "backtest_t12.py")).read(), re.S).group(1))
FOMC = set(json.load(open(os.path.join(D, "fomc_days.json")))) if os.path.exists(os.path.join(D, "fomc_days.json")) else set()


def merge_levels(raw):
    """raw: list of (price, tag). Greedy clusters of consecutive sorted prices within MERGE; value = mean."""
    raw = sorted(raw)
    out, cur = [], []
    for p, t in raw:
        if cur and p - cur[-1][0] > MERGE:
            out.append((float(np.mean([x for x, _ in cur])), "+".join(sorted({y for _, y in cur}))))
            cur = []
        cur.append((p, t))
    if cur:
        out.append((float(np.mean([x for x, _ in cur])), "+".join(sorted({y for _, y in cur}))))
    return out


def swings(H, L):
    """Hourly swing levels: highest of 2 before and 2 after (lows mirrored)."""
    lv = []
    for i in range(2, len(H) - 2):
        if H[i] > max(H[i - 2], H[i - 1]) and H[i] >= max(H[i + 1], H[i + 2]):
            lv.append((H[i], "hourly"))
        if L[i] < min(L[i - 2], L[i - 1]) and L[i] <= min(L[i + 1], L[i + 2]):
            lv.append((L[i], "hourly"))
    return lv


def simulate(side, e, R, levels, m, o, h, l, y, cm=1.0):
    """Two half legs: T1 then stop to breakeven, T2; flat at the 12:00 bar's open. Returns net R (full position)."""
    entry = o[e]
    stop = entry - side * R
    lv = sorted(p for p, _ in levels)
    if side == 1:
        c1 = [p for p in lv if p >= entry + 0.5 * R]
        t1 = c1[0] if c1 else entry + R
        c2 = [p for p in lv if p >= t1 + 0.5 * R]
        t2 = c2[0] if c2 else t1 + R
    else:
        c1 = [p for p in lv[::-1] if p <= entry - 0.5 * R]
        t1 = c1[0] if c1 else entry - R
        c2 = [p for p in lv[::-1] if p <= t1 - 0.5 * R]
        t2 = c2[0] if c2 else t1 - R
    k = np.flatnonzero(m >= 720)
    k = int(k[0]) if len(k) else len(m) - 1
    legs = []            # (exit price, by stop?)
    open_legs, st, t1hit, jx = 2, stop, False, k
    for j in range(e, k):
        hit_stop = (l[j] <= st) if side == 1 else (h[j] >= st)
        if hit_stop:
            px = st if j == e else (min(st, o[j]) if side == 1 else max(st, o[j]))
            legs += [(px, True)] * open_legs
            open_legs, jx = 0, j
            break
        if not t1hit and ((h[j] >= t1) if side == 1 else (l[j] <= t1)):
            legs.append((t1, False)); open_legs -= 1; t1hit = True; st = entry
        if t1hit and open_legs and ((h[j] >= t2) if side == 1 else (l[j] <= t2)):
            legs.append((t2, False)); open_legs = 0
        if not open_legs:
            jx = j
            break
    legs += [(o[k], False)] * open_legs
    eh, xh = HALF.get(y, HALF[max(HALF)])
    net = 0.0
    for px, bystop in legs:
        cost = cm * (eh + xh + (STOP_SLIP if bystop else 0.0) + FEE_RT * entry)
        net += 0.5 * (side * (px - entry) - cost) / R
    return net, t1, t2, any(b for _, b in legs), jx


def day_trades(m, o, h, l, c, v, levels_pre, sma, ema, y):
    """Run the setup state machine for one day. sma/ema: arrays per 5-min bar of the day (aligned to 5-min index)."""
    reg = (m >= 570) & (m <= 959)
    orb = np.flatnonzero(reg & (m <= 584))
    if len(orb) < 5:
        return []
    raw = list(levels_pre) + [(h[orb].max(), "orh"), (l[orb].min(), "orl")]
    levels = merge_levels(raw)
    lvp = np.array([p for p, _ in levels])
    typ = (h + l + c) / 3
    cv = np.cumsum(np.where(reg, v, 0.0))
    vw = np.cumsum(np.where(reg, typ * v, 0.0)) / np.maximum(cv, 1e-9)
    g5 = np.where(reg, (m - 570) // 5, -1)
    last_of = {}
    for j in np.flatnonzero(reg):
        last_of[g5[j]] = j
    out, ntr, j_free = [], 0, 0
    for k5 in range(3, 17):                    # 5-min bars starting 09:45 .. 10:50
        if ntr >= 2 or k5 not in last_of or (k5 - 1) not in last_of:
            continue
        je = last_of[k5]
        if je < j_free:
            continue
        cl, pc = c[je], c[last_of[k5 - 1]]
        side, lev = 0, None
        up = lvp[(lvp > pc - 1e-9) & (lvp < cl)] if cl > pc else np.array([])
        dn = lvp[(lvp < pc + 1e-9) & (lvp > cl)] if cl < pc else np.array([])
        if len(up) and cl > vw[je] and cl > sma[k5]:
            side, lev = 1, float(up.max())
        elif len(dn) and cl < vw[je] and cl < sma[k5]:
            side, lev = -1, float(dn.min())
        if not side:
            continue
        r = None
        for j in range(je + 1, len(m)):
            if m[j] > 660:
                break
            if (l[j] <= lev + TOL) if side == 1 else (h[j] >= lev - TOL):
                r = j
                break
            if g5[j] in last_of and last_of[g5[j]] == j and ((c[j] < lev) if side == 1 else (c[j] > lev)):
                break
        if r is None or r + 2 >= len(m):
            j_free = (r or je) + 1
            continue
        cf = r + 1
        ok = (c[cf] > lev and c[cf] > o[cf]) if side == 1 else (c[cf] < lev and c[cf] < o[cf])
        e = r + 2
        if not ok or m[e] > 660:
            j_free = cf + 1
            continue
        entry = o[e]
        stop = min(l[r] - 0.01, entry - MIN_STOP) if side == 1 else max(h[r] + 0.01, entry + MIN_STOP)
        R = abs(entry - stop)
        if side * (entry - stop) <= 0:
            j_free = e
            continue
        net, t1, t2, stopped, jx = simulate(side, e, R, levels, m, o, h, l, y)
        net2, *_ = simulate(side, e, R, levels, m, o, h, l, y, 2.0)
        upR, *_ = simulate(1, e, R, levels, m, o, h, l, y)
        dnR, *_ = simulate(-1, e, R, levels, m, o, h, l, y)
        conf = sum(abs(x - lev) <= MERGE for x in (ema[k5], sma[k5], vw[je])) + int(
            sum(abs(p - lev) <= MERGE for p, _ in raw) > 1)
        tag = levels[int(np.argmin(np.abs(lvp - lev)))][1]
        touch = bool((l[e] <= stop) if side == 1 else (h[e] >= stop))
        out.append({"side": side, "entry": entry, "R": R, "net_R": net, "net_R_2x": net2, "rand_up": upR, "rand_dn": dnR,
                    "conf": conf, "tag": tag, "touch": touch, "entry_min": int(m[e]), "stopped": stopped})
        ntr += 1
        j_free = jx + 1                     # one position at a time: the next setup must close after the exit bar
    return out


def load(a, b):
    ys = range(int(a[:4]) - 1, min(int(b[:4]), 2100) + 1)
    parts = [pd.read_parquet(os.path.join(D, f"spy_ext_{y}.parquet")) for y in ys if os.path.exists(os.path.join(D, f"spy_ext_{y}.parquet"))]
    d = pd.concat(parts, ignore_index=True)
    d["ts"] = pd.to_datetime(d["ts"])
    d = d[d["ts"] < pd.Timestamp(b) + pd.Timedelta(days=1)].drop_duplicates("ts").sort_values("ts")
    d["m"] = d["ts"].dt.hour * 60 + d["ts"].dt.minute
    d = d[(d["m"] >= 240) & (d["m"] <= 959)]
    d["day"] = d["ts"].dt.strftime("%Y-%m-%d")
    return d[~d["day"].isin(EARLY)].reset_index(drop=True)


def run(mode):
    a, b = WINS[mode]
    d = load(a, b)
    days = sorted(d["day"].unique())
    per = {k: g for k, g in d.groupby("day")}
    # 5-min regular-session closes across all days (indicator continuity)
    closes, idx5 = [], {}
    hourly = []
    for dy in days:
        g = per[dy]
        r = g[g["m"] >= 570]
        grp = (r["m"].to_numpy() - 570) // 5
        cl5 = r.groupby(grp)["c"].last()
        idx5[dy] = (len(closes), cl5.index.to_numpy())
        closes += cl5.tolist()
        hg = (r["m"].to_numpy() - 570) // 60
        hh = r.groupby(hg).agg(H=("h", "max"), L=("l", "min"))
        hourly.append((hh["H"].to_numpy(), hh["L"].to_numpy(), r["h"].max(), r["l"].min()))
    cs = pd.Series(closes)
    SMA, EMA = cs.rolling(200).mean().to_numpy(), cs.ewm(span=8, adjust=False).mean().to_numpy()
    rows = []
    n_days = 0
    for i, dy in enumerate(days):
        if not (a <= dy <= b) or i < 5:
            continue
        n_days += 1
        if dy in FOMC:
            continue
        g = per[dy]
        m = g["m"].to_numpy(); o, h, l, c, v = (g[x].to_numpy(float) for x in ("o", "h", "l", "c", "v"))
        pre = m < 570
        lv = []
        if pre.sum() >= 10:
            lv += [(h[pre].max(), "pmh"), (l[pre].min(), "pml")]
        lv += [(hourly[i - 1][2], "pdh"), (hourly[i - 1][3], "pdl")]
        H = np.concatenate([hourly[k][0] for k in range(i - 5, i)]); L = np.concatenate([hourly[k][1] for k in range(i - 5, i)])
        lv += swings(H, L)
        start, keys = idx5[dy]
        sma = np.full(80, np.nan); ema = np.full(80, np.nan)
        for q, kk in enumerate(keys):
            if kk < 80:
                sma[kk], ema[kk] = SMA[start + q], EMA[start + q]
        if np.isnan(sma[2]):
            continue
        sma = pd.Series(sma).ffill().to_numpy(); ema = pd.Series(ema).ffill().to_numpy()
        for t in day_trades(m, o, h, l, c, v, lv, sma, ema, int(dy[:4])):
            t["day"] = dy
            rows.append(t)
    return pd.DataFrame(rows), n_days


def main():
    os.makedirs(OUT, exist_ok=True)
    tr, ndays = run(MODE)
    tr.to_parquet(os.path.join(OUT, f"t41_{MODE}_trades.parquet"), index=False)
    x = tr["net_R"].to_numpy()
    g = tr.groupby("day")["net_R"].agg(["sum", "count"])
    kk = np.random.default_rng(410).integers(0, len(g), size=(2000, len(g)))
    bm = g["sum"].to_numpy()[kk].sum(1) / g["count"].to_numpy()[kk].sum(1)
    rng = np.random.default_rng(41)
    U, Dn = tr["rand_up"].to_numpy(), tr["rand_dn"].to_numpy()
    rnd = np.array([np.where(rng.random(len(tr)) < 0.5, U, Dn).mean() for _ in range(NRAND)])
    E, eq, dr = E0, [E0], {}
    for t in tr.itertuples():
        sh = min(RISK * E / t.R, LEV * E / t.entry)
        p = sh * t.R * t.net_R
        dr[t.day] = dr.get(t.day, 0.0) + p / E
        E += p; eq.append(E)
    eq = pd.Series(eq)
    cagr = (E / E0) ** (252 / ndays) - 1
    yr = pd.to_datetime(tr["day"]).dt.year
    subs = {f"{y0}-{y1}": float(tr.loc[(yr >= y0) & (yr <= y1), "net_R"].mean()) for y0, y1 in SUBS[MODE]}
    res = {"mode": MODE, "days": int(ndays), "trades": int(len(tr)), "trades_per_day": float(len(tr) / ndays),
           "long_share": float((tr["side"] == 1).mean()), "win_rate": float((x > 0).mean()),
           "avg_win_R": float(x[x > 0].mean()), "avg_loss_R": float(x[x <= 0].mean()), "mean_net_R": float(x.mean()),
           "ci95_net_R": [float(np.percentile(bm, 2.5)), float(np.percentile(bm, 97.5))], "mean_net_R_2x": float(tr["net_R_2x"].mean()),
           "random_dir_p90_R": float(np.percentile(rnd, 90)), "random_dir_median_R": float(np.median(rnd)),
           "profit_factor": float(x[x > 0].sum() / -x[x <= 0].sum()), "stopped_share": float(tr["stopped"].mean()),
           "entry_minute_stop_touch_share": float(tr["touch"].mean()), "median_R_usd": float(tr["R"].median()),
           "subperiods_net_R": subs, "by_year_net_R": {int(k): float(v) for k, v in tr.groupby(yr)["net_R"].mean().items()},
           "by_confluence_info": {int(k): [int(len(v)), float(v.mean())] for k, v in tr.groupby("conf")["net_R"]},
           "by_side_info": {int(k): [int(len(v)), float(v.mean())] for k, v in tr.groupby("side")["net_R"]},
           "by_level_type_info": {k: [int(len(v)), float(v.mean())] for k, v in tr.groupby("tag")["net_R"] if len(v) >= 30},
           "account_3k_info": {"final": float(E), "cagr": float(cagr), "usd_per_year_cagr_x_3k": float(cagr * E0),
                               "worst_drop_at_trades": float((eq / eq.cummax() - 1).min())}}
    bp = os.path.join(DATA, "t30", {"research": "t12a_research_1.0.parquet", "sealed": "t12a_sealed_1.0.parquet"}.get(MODE, "x"))
    if os.path.exists(bp):
        band = pd.read_parquet(bp)["r"]
        s = pd.Series(dr); s.index = pd.to_datetime(s.index)
        j = pd.concat([s.reindex(band.index).fillna(0.0), band], axis=1).dropna()
        j = j[(j.index >= WINS[MODE][0]) & (j.index <= WINS[MODE][1])]
        res["corr_daily_with_T12a_info"] = float(j.corr().iloc[0, 1])
    if MODE == "research":
        res["checks"] = {"1_mean_pos_ci_excl_0": bool(x.mean() > 0 and res["ci95_net_R"][0] > 0),
                         "2_above_random_p90": bool(x.mean() > res["random_dir_p90_R"]),
                         "3_pos_at_2x_costs": bool(res["mean_net_R_2x"] > 0),
                         "4_subperiods_2_of_3": bool(sum(v > 0 for v in subs.values()) >= 2)}
        res["pass"] = all(res["checks"].values())
    elif MODE == "sealed":
        res["checks"] = {"sealed_mean_pos": bool(x.mean() > 0), "sealed_above_random_median": bool(x.mean() > res["random_dir_median_R"])}
        res["pass"] = all(res["checks"].values())
    json.dump(res, open(os.path.join(OUT, f"t41_{MODE}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if MODE not in WINS:
        raise SystemExit(__doc__)
    if MODE == "sealed":
        rp = os.path.join(OUT, "t41_research.json")
        if not (os.path.exists(rp) and json.load(open(rp)).get("pass")):
            raise SystemExit("sealed runs only after a research pass")
    main()
