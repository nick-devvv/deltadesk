"""Write the T24/T25 option requests (signal + random entries) for pull_t24_t26.py.

Pre-registration: TradingVault/Research/2026-11-11-t24-t26-prereg.md. Runs in the device shell, no WRDS.
Output: ~/trading/data/t24/requests.parquet with one row per entry:
  req_id, test (T24 | T25), kind (sig | rand), trade (index of the signal trade), permno, entry, exit_max, hold,
  min_dte, target_delta. exit_max = the last day whose quote can be needed (T24: entry + 20 sessions; T25: T6's exit day).
Random entries: 5 per signal trade. T24: T21's rule (S&P-member days of the same stock, outside +-10 sessions of its
reaction days, research window), seed 24. T25: any research-window day of the same ETF with a CRSP close, seed 25.
"""
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault("T56_DATA", "t56")
import backtest_t56 as b56  # noqa: E402

DATA = os.path.dirname(b56.D)
OUT = os.path.join(DATA, "t24")
os.makedirs(OUT, exist_ok=True)
N_RAND, HOLD = 5, 20


def main():
    days = pd.DatetimeIndex(sorted(pd.read_parquet(os.path.join(b56.D, "index.parquet"))["date"].unique()))
    start, end = b56.EVAL_START, b56.EVAL_END
    wi = np.where((days >= start) & (days <= end))[0]
    rows = []
    # ---------------- T24 (T21 trades)
    t21 = pd.read_parquet(os.path.join(DATA, "t21", "results", "t21_trades.parquet"))
    for k, r in t21.reset_index(drop=True).iterrows():
        rows.append(("T24", "sig", k, int(r.permno), days[int(r.i_e)], days[int(r.i_e) + HOLD], HOLD, 40, 0.60))
    sp = b56.f64(pd.read_parquet(os.path.join(b56.D, "sp500.parquet")))
    sp["permno"] = sp["permno"].astype(int)
    ev = pd.read_parquet(os.path.join(DATA, "i01", "event_dates.parquet"))[["permno", "react"]].dropna()
    ev["permno"] = ev["permno"].astype(int)
    ev["i_r"] = days.searchsorted(pd.to_datetime(ev["react"]).to_numpy())
    react_idx = ev.groupby("permno")["i_r"].apply(lambda s: set(np.concatenate([np.arange(i - 10, i + 11) for i in s])))
    dsf = pd.read_parquet(os.path.join(b56.D, "dsf.parquet"), columns=["permno", "date", "prc"])
    dsf["permno"] = dsf["permno"].astype(int)
    have = dsf.dropna(subset=["prc"]).groupby("permno")["date"].apply(lambda s: set(days.searchsorted(pd.to_datetime(s).to_numpy())))
    rng = np.random.default_rng(24)
    for k, r in t21.reset_index(drop=True).iterrows():
        p = int(r.permno)
        mem = np.zeros(len(days), bool)
        for m in sp[sp["permno"] == p].itertuples():
            mem |= (days >= m.start) & (days <= m.ending)
        bad, ok = react_idx.get(p, set()), have.get(p, set())
        cand = [i for i in wi if mem[i] and i in ok and i not in bad and i + HOLD < len(days) and days[i + HOLD] <= end]
        if cand:
            for i0 in rng.choice(cand, size=min(N_RAND, len(cand)), replace=False):
                rows.append(("T24", "rand", k, p, days[i0], days[i0 + HOLD], HOLD, 40, 0.60))
    # ---------------- T25 (T6 R2 trades)
    t6 = pd.read_parquet(os.path.join(b56.R_DIR, "t6_R2.parquet")).reset_index(drop=True)
    rng = np.random.default_rng(25)
    for k, r in t6.iterrows():
        p = int(r.permno)
        ie, ix = days.searchsorted(pd.Timestamp(r.entry)), days.searchsorted(pd.Timestamp(r.exit))
        h = int(ix - ie)
        rows.append(("T25", "sig", k, p, days[ie], days[ix], h, 20, 0.70))
        ok = have.get(p, set())
        cand = [i for i in wi if i in ok and i + h < len(days) and days[i + h] <= end]
        for i0 in rng.choice(cand, size=min(N_RAND, len(cand)), replace=False):
            rows.append(("T25", "rand", k, p, days[i0], days[i0 + h], h, 20, 0.70))
    req = pd.DataFrame(rows, columns=["test", "kind", "trade", "permno", "entry", "exit_max", "hold", "min_dte", "target_delta"])
    req.insert(0, "req_id", np.arange(len(req)))
    req.to_parquet(os.path.join(OUT, "requests.parquet"), index=False)
    print(req.groupby(["test", "kind"]).size().to_string())
    print("entry range", req["entry"].min().date(), req["entry"].max().date(), "| exit_max <=", req["exit_max"].max().date())


if __name__ == "__main__":
    main()
