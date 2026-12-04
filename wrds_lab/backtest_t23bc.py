"""T23b / T23c: the T12 noise band on SPY shares (T12a long/short, T12b long only) + take-profit.

Pre-registration (approved 2026-11-11): TradingVault/Research/2026-11-11-t23-prereg.md
Usage: python3 backtest_t23bc.py                 (research 2003-09-10..2021-12-31)
       T12_SEALED=1 python3 backtest_t23bc.py    ONLY after a research pass, once (2022-2025)
TP: a long exits at the first half-hour check whose price (the check's NBBO mid, as T12) is >= entry fill x (1 + sd14),
a short at <= entry fill x (1 - sd14); sd14 = T12's prior-14-day std of SPY daily returns. Filled like any T12 exit.
No new entry that day after a take-profit. The parents are run in the same process with backtest_t12.simulate and
summarized with backtest_t12.summary (the same checks).
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest_t12 as b12  # noqa: E402
from backtest_t12 import NCHK, COMM, SEALED  # noqa: E402,F401

R = os.path.join(os.path.dirname(b12.D12), "t23", "results")
os.makedirs(R, exist_ok=True)


def simulate_tp(q, long_short=True, cost_mult=1.0):
    """T12 simulate with T23's take-profit: exit at the first check at or beyond entry fill x (1 +/- sd14);
    no new entry that day after a take-profit. Everything else is backtest_t12.simulate, copied unchanged."""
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
    sd14 = q["sd14"].to_numpy()
    tp_exits = 0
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
        done = False
        sd = sd14[i]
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
            if pos > 0 and np.isfinite(sd) and p >= ent[0] * (1 + sd):
                close_trade(k, fill(k, +1), fill(k, -1)); done = True; tp_exits += 1
            elif pos < 0 and np.isfinite(sd) and p <= ent[1] * (1 - sd):
                close_trade(k, fill(k, +1), fill(k, -1)); done = True; tp_exits += 1
            elif pos > 0 and p < max(up[k], vwap[i, k]):
                close_trade(k, fill(k, +1), fill(k, -1))
            elif pos < 0 and p > min(lo[k], vwap[i, k]):
                close_trade(k, fill(k, +1), fill(k, -1))
            if pos == 0 and not done:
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
    return pd.DataFrame(trades), pd.Series(daily[used], index=q["date"][used].to_numpy()), skipped, tp_exits




def main():
    q = b12.load()
    res = {"test": "T23b/T23c" + (" sealed" if SEALED else ""), "window": "sealed 2022-2025" if SEALED else "research 2003-09-10..2021-12-31"}
    for name, parent, ls in (("T23b_long_short_tp", "T12a_long_short", True), ("T23c_long_only_tp", "T12b_long_only", False)):
        rng = np.random.default_rng(29)
        trp, dp, _ = b12.simulate(q, ls, 1.0)
        _, dp2, _ = b12.simulate(q, ls, 2.0)
        par = b12.summary(trp, dp, dp2, q, rng)
        rng = np.random.default_rng(29)
        tr, d, skipped, ntp = simulate_tp(q, ls, 1.0)
        _, d2, _, _ = simulate_tp(q, ls, 2.0)
        s = b12.summary(tr, d, d2, q, rng)
        s["tp_exits"] = int(ntp)
        s["tp_share_of_trades"] = float(ntp / max(len(tr), 1))
        s["avg_target_pct"] = float(q["sd14"].mean() * 100)
        more = bool(d.mean() > dp.mean())
        res[parent + "_same_run"] = {k: par[k] for k in ("trades", "mean_day_bp", "mean_day_bp_2x", "ci90_bp", "sharpe", "max_dd", "win_rate", "avg_win_bp", "avg_loss_bp", "pf", "by_year_bp")}
        res[name] = s
        res[name]["dollars_per_year_on_3k_info"] = {"tp": float(d.mean() * 252 * 3000), "parent": float(dp.mean() * 252 * 3000)}
        if SEALED:
            res[name]["sealed_pass"] = bool(d.mean() > 0 and more)
        else:
            s["checks"]["5_more_per_day_than_parent"] = more
            res[name]["pass"] = all(v for k, v in s["checks"].items() if k != "subperiods_pos")
    fn = "t23bc_sealed_summary.json" if SEALED else "t23bc_summary.json"
    with open(os.path.join(R, fn), "w") as fh:
        json.dump(res, fh, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v))
    print(json.dumps(res, indent=1, default=lambda v: v.item() if hasattr(v, "item") else str(v)))


if __name__ == "__main__":
    main()
