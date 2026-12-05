"""T64: VWAP retest entry + 8-EMA trailing exit on SPY shares (sweep 5: Malyarovich / PBInvesting).
Pre-registration: TradingVault/Research/2026-11-12-t64-prereg.md.  Usage: research"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
MODE = sys.argv[1] if len(sys.argv) > 1 else ""
sys.argv = [sys.argv[0], "research"]            # backtest_t41 reads argv at import; only its constants are used
import backtest_t41 as t41  # noqa: E402

OUT = os.path.join(t41.DATA, "t64")
os.makedirs(OUT, exist_ok=True)
K0, K1, KLAST, NRAND, NBOOT = 2, 65, 76, 100, 5000   # signal bars 09:45..15:00 ends; last exit check bar ends 15:55


def days_data(mode):
    a, b = t41.WINS[mode]
    d = t41.load(a, b)
    out = []
    closes = []
    for dy, g in d.groupby("day"):
        r = g[(g["m"] >= 570) & (g["m"] < 960)]
        if len(r) < 370:
            continue
        r = r.set_index("m").reindex(range(570, 960))
        c = r["c"].ffill().to_numpy(float)
        o = r["o"].fillna(r["c"].shift(1)).ffill().to_numpy(float)
        h = r["h"].fillna(r["c"]).ffill().to_numpy(float)
        l = r["l"].fillna(r["c"]).ffill().to_numpy(float)
        v = r["v"].fillna(0).to_numpy(float)
        tp = (h + l + c) / 3
        cv = np.cumsum(v)
        vw = np.cumsum(tp * v) / np.where(cv > 0, cv, np.nan)
        k = np.arange(78)
        end = 5 * k + 4
        bar = {"c": c[end], "h": np.array([h[5 * i:5 * i + 5].max() for i in k]), "l": np.array([l[5 * i:5 * i + 5].min() for i in k]),
               "vw": vw[end]}
        out.append({"day": dy, "o": o, "c1": c, "bar": bar, "e0": len(closes)})
        closes += list(bar["c"])
    ema = pd.Series(closes).ewm(span=8, adjust=False).mean().to_numpy()
    keep = []
    for D in out:
        D["ema"] = ema[D["e0"]:D["e0"] + 78]
        if a <= D["day"] <= b:
            keep.append(D)
    return keep


def exit_from(D, k, side):
    """Entry at the open after 5-min bar k; returns (exit bar index or None, exit minute index)."""
    B, E = D["bar"], D["ema"]
    armed = False
    for j in range(k + 1, KLAST + 1):
        cj, vj = B["c"][j], B["vw"][j]
        if (side > 0 and cj < vj) or (side < 0 and cj > vj):
            return j, 5 * (j + 1)
        if armed and ((side > 0 and cj < E[j]) or (side < 0 and cj > E[j])):
            return j, 5 * (j + 1)
        if (side > 0 and cj > E[j]) or (side < 0 and cj < E[j]):
            armed = True
    return KLAST, 5 * (KLAST + 1)                      # flat at the 15:55 bar's open


def ret(D, side, mi_in, mi_out, cm, y):
    eh, xh = t41.HALF.get(y, t41.HALF[max(t41.HALF)])
    pin, pout = D["o"][mi_in], D["o"][mi_out]
    net = side * (pout - pin) - cm * (eh + xh + t41.FEE_RT * pin)
    return net / pin


def real_day(D, cm):
    B = D["bar"]
    y = int(D["day"][:4])
    trades, k = [], K0
    while k <= K1:
        side = 0
        if B["c"][k - 1] > B["vw"][k - 1] and B["l"][k] <= B["vw"][k] < B["c"][k]:
            side = 1
        elif B["c"][k - 1] < B["vw"][k - 1] and B["h"][k] >= B["vw"][k] > B["c"][k]:
            side = -1
        if side:
            j, mo = exit_from(D, k, side)
            trades.append((side, k, j, ret(D, side, 5 * (k + 1), mo, cm, y)))
            k = j + 1
        else:
            k += 1
    return trades


def rand_day(D, n, rng):
    y = int(D["day"][:4])
    bars = np.sort(rng.choice(np.arange(K0, K1 + 1), n, replace=False)) if n else []
    out, busy = [], -1
    for k in bars:
        if k <= busy:
            continue
        side = 1 if rng.random() < 0.5 else -1
        j, mo = exit_from(D, k, side)
        out.append(ret(D, side, 5 * (k + 1), mo, 1.0, y))
        busy = j
    return out


def main():
    rng = np.random.default_rng(64)
    days = days_data(MODE)
    T, T2 = [], []
    for D in days:
        for s, k, j, r in real_day(D, 1.0):
            T.append((D["day"], s, k, j, r))
        for s, k, j, r in real_day(D, 2.0):
            T2.append(r)
    tr = pd.DataFrame(T, columns=["day", "side", "k", "j", "r"])
    nday = tr.groupby("day").size()
    r = tr["r"].to_numpy()
    g = tr.groupby("day")["r"].agg(["sum", "count"]).to_numpy()
    boot = np.array([g[ix, 0].sum() / g[ix, 1].sum() for ix in (rng.integers(0, len(g), len(g)) for _ in range(NBOOT))])
    rnd = []
    for _ in range(NRAND):
        rr = []
        for D in days:
            rr += rand_day(D, int(nday.get(D["day"], 0)), rng)
        rnd.append(np.mean(rr) if rr else 0.0)
    yrs = tr["day"].str[:4].astype(int)
    bp = lambda x: float(x * 1e4)  # noqa: E731
    sub = {f"{a}-{b}": bp(r[(yrs >= a) & (yrs <= b)].mean()) for a, b in t41.SUBS[MODE]}
    wins, losses = r[r > 0], r[r <= 0]
    daily = tr.groupby("day")["r"].sum().reindex([D["day"] for D in days]).fillna(0.0)
    res = {"window": f"{days[0]['day']}..{days[-1]['day']}", "days": len(days), "trades": int(len(r)), "trades_per_day": float(len(r) / len(days)),
           "win_rate": float((r > 0).mean()), "avg_win_bp": bp(wins.mean()), "avg_loss_bp": bp(losses.mean()),
           "expectancy_bp": bp(r.mean()), "ci95_bp": [bp(np.percentile(boot, 2.5)), bp(np.percentile(boot, 97.5))],
           "expectancy_2x_bp": bp(np.mean(T2)), "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) else None,
           "by_sub_period_bp": sub, "random_p50_bp": bp(np.percentile(rnd, 50)), "random_p90_bp": bp(np.percentile(rnd, 90)),
           "long_bp": bp(tr.loc[tr.side > 0, "r"].mean()), "short_bp": bp(tr.loc[tr.side < 0, "r"].mean()),
           "exit_by_close_share": float((tr["j"] == KLAST).mean()), "avg_bars_held": float((tr["j"] - tr["k"]).mean()),
           "usd_per_year_on_3k_1x": float(daily.mean() * 252 * 3000), "worst_drop_1x": float(((1 + daily).cumprod() / (1 + daily).cumprod().cummax() - 1).min())}
    chk = {"1_ci_above0": res["ci95_bp"][0] > 0, "2_2x_gt0": res["expectancy_2x_bp"] > 0,
           "3_pos_2_of_3_subperiods": sum(v > 0 for v in sub.values()) >= 2, "4_above_random_p90": res["expectancy_bp"] > res["random_p90_bp"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t64_{MODE}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if MODE != "research":
        raise SystemExit("research only; sealed after a research pass")
    main()
