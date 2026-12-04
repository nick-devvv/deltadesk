"""T66: 5-min opening range + 1-min fair value gap breakout, 2R (sweep 5: Jesse Rogers). SPY shares.
Pre-registration: TradingVault/Research/2026-11-12-t66-prereg.md.  Usage: research"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
MODE = sys.argv[1] if len(sys.argv) > 1 else ""
sys.argv = [sys.argv[0], "research"]
import backtest_t41 as t41  # noqa: E402

OUT = os.path.join(t41.DATA, "t66")
os.makedirs(OUT, exist_ok=True)
B3_FIRST, B3_LAST, FLAT, NRAND, NBOOT, MIN_RISK = 7, 90, 385, 200, 5000, 0.10   # minute index from 09:30 (09:37..11:00), flat at 15:55


def days_data(mode):
    a, b = t41.WINS[mode]
    d = t41.load(a, b)
    out = []
    for dy, g in d.groupby("day"):
        if not (a <= dy <= b):
            continue
        r = g[(g["m"] >= 570) & (g["m"] < 960)].set_index("m").reindex(range(570, 960))
        if r["c"].notna().sum() < 370 or np.isnan(r["o"].iloc[0]):
            continue
        c = r["c"].ffill().to_numpy(float)
        o = r["o"].fillna(r["c"].shift(1)).ffill().to_numpy(float)
        h = r["h"].fillna(r["c"]).ffill().to_numpy(float)
        l = r["l"].fillna(r["c"]).ffill().to_numpy(float)
        out.append({"day": dy, "o": o, "h": h, "l": l, "c": c})
    return out


def setup(D):
    o, h, l, c = D["o"], D["h"], D["l"], D["c"]
    orh, orl = h[:5].max(), l[:5].min()
    for i3 in range(B3_FIRST, B3_LAST + 1):          # i3 = index of b3 (b1 = i3-2, b2 = i3-1)
        i1, i2 = i3 - 2, i3 - 1
        if c[i2] > orh and l[i3] > h[i1]:
            side, stop = 1, l[i2] - 0.01
        elif c[i2] < orl and h[i3] < l[i1]:
            side, stop = -1, h[i2] + 0.01
        else:
            continue
        e = i3 + 1
        entry = o[e]
        risk = side * (entry - stop)
        if risk < MIN_RISK:
            continue
        return e, side, entry, risk
    return None


def walk(D, e, side, entry, risk, cm):
    h, l, o = D["h"], D["l"], D["o"]
    stop, tgt = entry - side * risk, entry + side * 2 * risk
    y = int(D["day"][:4])
    eh, xh = t41.HALF.get(y, t41.HALF[max(t41.HALF)])
    px, bystop = o[FLAT], False
    for j in range(e, FLAT):
        if (side > 0 and l[j] <= stop) or (side < 0 and h[j] >= stop):
            px = stop if j == e else (min(stop, o[j]) if side > 0 else max(stop, o[j]))
            bystop = True
            break
        if (side > 0 and h[j] >= tgt) or (side < 0 and l[j] <= tgt):
            px = tgt
            break
    cost = cm * (eh + xh + (t41.STOP_SLIP if bystop else 0.0) + t41.FEE_RT * entry)
    return (side * (px - entry) - cost) / risk, (side * (px - entry) - cost) / entry


def main():
    rng = np.random.default_rng(66)
    days = days_data(MODE)
    rows = []
    for D in days:
        s = setup(D)
        if s is None:
            continue
        e, side, entry, risk = s
        R1, p1 = walk(D, e, side, entry, risk, 1.0)
        R2, _ = walk(D, e, side, entry, risk, 2.0)
        rows.append((D["day"], side, R1, R2, p1, risk / entry))
    tr = pd.DataFrame(rows, columns=["day", "side", "R", "R2", "pct", "risk_pct"])
    by_day = {D["day"]: D for D in days}
    rnd = []
    for _ in range(NRAND):
        rr = []
        for dy, sd in zip(tr["day"], tr["side"]):
            D = by_day[dy]
            e, side, entry, risk = setup(D)
            s2 = 1 if rng.random() < 0.5 else -1
            rr.append(walk(D, e, s2, entry, risk, 1.0)[0])
        rnd.append(np.mean(rr))
    R = tr["R"].to_numpy()
    g = tr.groupby("day")["R"].agg(["sum", "count"]).to_numpy()
    bt = np.array([g[ix, 0].sum() / g[ix, 1].sum() for ix in (rng.integers(0, len(g), len(g)) for _ in range(NBOOT))])
    yrs = tr["day"].str[:4].astype(int)
    sub = {f"{a}-{b}": float(R[(yrs >= a) & (yrs <= b)].mean()) for a, b in t41.SUBS[MODE]}
    w, lo_ = R[R > 0], R[R <= 0]
    lev = np.minimum(0.01 / tr["risk_pct"].to_numpy(), 4.0)              # 1% of equity at risk, up to 4x intraday
    daily = pd.Series(lev * tr["pct"].to_numpy(), index=tr["day"]).groupby(level=0).sum().reindex([D["day"] for D in days]).fillna(0)
    eq = (1 + daily).cumprod()
    res = {"window": f"{days[0]['day']}..{days[-1]['day']}", "days": len(days), "trades": int(len(R)), "win_rate": float((R > 0).mean()),
           "avg_win_R": float(w.mean()), "avg_loss_R": float(lo_.mean()), "expectancy_R": float(R.mean()),
           "ci95_R": [float(np.percentile(bt, 2.5)), float(np.percentile(bt, 97.5))], "expectancy_2x_R": float(tr["R2"].mean()),
           "profit_factor": float(w.sum() / -lo_.sum()), "by_sub_period_R": sub, "random_p50_R": float(np.percentile(rnd, 50)),
           "random_p90_R": float(np.percentile(rnd, 90)), "long_R": float(tr.loc[tr.side > 0, "R"].mean()), "short_R": float(tr.loc[tr.side < 0, "R"].mean()),
           "median_risk_pct": float(tr["risk_pct"].median()), "usd_per_year_on_3k": float((eq.iloc[-1] ** (252 / len(daily)) - 1) * 3000),
           "worst_drop": float((eq / eq.cummax() - 1).min())}
    chk = {"1_ci_above0": res["ci95_R"][0] > 0, "2_2x_gt0": res["expectancy_2x_R"] > 0, "3_pos_2_of_3": sum(v > 0 for v in sub.values()) >= 2,
           "4_above_random_p90": res["expectancy_R"] > res["random_p90_R"]}
    res["checks"], res["pass"] = chk, all(chk.values())
    json.dump(res, open(os.path.join(OUT, f"t66_{MODE}.json"), "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    if MODE != "research":
        raise SystemExit("research only; sealed after a research pass")
    main()
