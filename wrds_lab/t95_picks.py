"""T95 monthly picks for the paper ledger (t95_book.py). Runs on NICK'S MAC, not on the desk server. Writes config/t95_picks.json.

Same factor and model code as the backtest (wrds_lab/backtest_t95.py: factors(), panels(), build(), the fixed HistGradientBoosting
settings; Alpha158 formula list from Qlib, MIT, no Qlib code). Nothing here is tuned. Pre-registration:
TradingVault/Research/2026-12-04-t95-prereg.md. License note: scikit-learn (BSD), pandas, numpy; no AGPL code.

What it needs (the desk cannot get these on its own):
  1. The TRAINING data the backtest already pulled: ~/trading/data/t95/{universe.parquet, dsf.parquet} (CRSP legacy, to 2021-12) and
     ~/trading/data/t95/sealed/{universe2.parquet, dsf2.parquet} (CRSP v2, to 2025-12). The model for hold year Y is trained on months
     up to November of Y-1, exactly as the walk-forward did, so 2026 picks need nothing newer than 2025-11 for training.
  2. TODAY'S universe and the last 61 daily bars of each name, ending on the last session of the previous month (the signal day):
       --universe-csv  a CSV with columns ticker,mcap: the 1,000 largest US common stocks at that month end (any source; the
                       script drops closes under $5 and keeps the 1,000 largest by mcap).
       Daily bars come from Alpaca (split and dividend adjusted, same adjustment as the desk's other ledgers) using the paper keys in the
       ALPACA_KEY and ALPACA_SECRET environment variables (market data only). CRSP itself lags the month end by weeks, too late for a first-open entry.
Usage (signal on the last session of November, picks for December):
    /Users/nickdev/firstmate/data/desk/venv/bin/python wrds_lab/t95_picks.py --signal-date 2026-11-30 --universe-csv ~/trading/data/t95/universe_2026-11.csv
    then copy config/t95_picks.json to the desk (PR text says how). Run it the evening of the last session, before the next open.
"""
import argparse
import datetime as dt
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import backtest_t95 as B  # noqa: E402

BASE = B.BASE
MODEL = dict(max_iter=200, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=200, l2_regularization=1.0, random_state=B.SEED,
             early_stopping=False)


def load_training(base=BASE):
    """Ranked factors and labels for every historical month-end (legacy CRSP to 2021-11, CRSP v2 after), as the backtest builds them."""
    uni = pd.read_parquet(os.path.join(base, "universe.parquet"))
    uni["date"] = pd.to_datetime(uni["date"])
    days, perms, P = B.panels(pd.read_parquet(os.path.join(base, "dsf.parquet")))
    X, names = B.build(days, perms, P, uni)
    X = X[X["me"] <= pd.Timestamp("2021-11-30")]
    sp = os.path.join(base, "sealed", "universe2.parquet")
    if os.path.exists(sp):
        su = pd.read_parquet(sp)
        su["date"] = pd.to_datetime(su["date"])
        sd, sperm, SP = B.panels(pd.read_parquet(os.path.join(base, "sealed", "dsf2.parquet")), adj=B.V2_ADJ)
        XS, _ = B.build(sd, sperm, SP, su)
        X = pd.concat([X, XS[XS["me"] >= pd.Timestamp("2021-12-01")]], ignore_index=True)
    return X, names


def fit(X, names, hold_year):
    """The pre-registered model for hold year Y: months up to November of Y-1 with a known label. Deterministic."""
    from sklearn.ensemble import HistGradientBoostingRegressor
    tr = X[(X["me"] >= pd.Timestamp("1992-01-01")) & (X["me"] <= pd.Timestamp(f"{hold_year - 1}-11-30")) & X["label"].notna()]
    m = HistGradientBoostingRegressor(**MODEL)
    m.fit(tr[names].to_numpy(np.float32), tr["label"].to_numpy())
    return m, len(tr)


def score_signal(model, names, O, H, L, C, V):
    """Scores for N stocks from (61, N) arrays whose LAST row is the signal day. Uses nothing later than that row."""
    F = B.factors(O, H, L, C, V)
    df = pd.DataFrame({n: F[n] for n in names}).rank(pct=True)          # ranked 0-1 across today's universe, as in training
    return model.predict(df.to_numpy(np.float32))


def top_picks(scores, tickers, close, n=B.TOPN):
    ok = np.isfinite(scores) & np.isfinite(close) & (close >= 5.0)
    order = [i for i in np.argsort(-np.where(ok, scores, -np.inf)) if ok[i]][:n]
    return [{"ticker": tickers[i], "score": round(float(scores[i]), 6)} for i in order]


def alpaca_arrays(tickers, signal_date, fetch):
    """(61, N) arrays ending on signal_date for the tickers that have a full window; fetch(t) -> DataFrame Open/High/Low/Close/Volume or None."""
    cols, keep = {k: [] for k in "OHLCV"}, []
    for t in tickers:
        d = fetch(t)
        if d is None:
            continue
        d = d[d.index <= pd.Timestamp(signal_date)].tail(B.LOOK)
        if len(d) < B.LOOK or d.index[-1] != pd.Timestamp(signal_date) or d[["Open", "High", "Low", "Close"]].isna().any().any():
            continue
        for k, c in zip("OHLCV", ("Open", "High", "Low", "Close", "Volume")):
            cols[k].append(d[c].to_numpy(float))
        keep.append(t)
    return keep, {k: np.array(v).T for k, v in cols.items()}


def make_doc(signal_date, picks, n_train, universe_n, source):
    sig = pd.Timestamp(signal_date)
    return {"version": 1, "hold_month": (sig + pd.offsets.MonthBegin(1)).strftime("%Y-%m"), "signal_month_end": sig.strftime("%Y-%m-%d"),
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "picks": picks,
            "model": {"name": "HistGradientBoostingRegressor", **{k: v for k, v in MODEL.items()}, "trained_rows": n_train},
            "universe_names_scored": universe_n, "source": source,
            "note": "T95 pre-registered rule: top 5 by score, equal weight, first open of the month. BACKTEST edge, paper test only."}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--signal-date", required=True, help="the last session of the previous month, YYYY-MM-DD")
    ap.add_argument("--universe-csv", required=True, help="ticker,mcap for the largest US common stocks at that month end")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(HERE), "config", "t95_picks.json"))
    ap.add_argument("--base", default=BASE)
    a = ap.parse_args(argv)
    import broker
    if not broker.configured():
        raise SystemExit("set ALPACA_KEY and ALPACA_SECRET in the environment first (paper keys, market data only; never put them in a file in the repo)")
    u = pd.read_csv(a.universe_csv)
    u = u.sort_values("mcap", ascending=False).head(1000)
    start = (pd.Timestamp(a.signal_date) - pd.Timedelta(days=150)).strftime("%Y-%m-%d")
    cache = {}

    def fetch(t):
        if t not in cache:
            cache[t] = broker.daily_bars(t, start)[0]
        return cache[t]
    tickers, A = alpaca_arrays(list(u["ticker"].astype(str).str.upper()), a.signal_date, fetch)
    X, names = load_training(a.base)
    hold_year = int((pd.Timestamp(a.signal_date) + pd.offsets.MonthBegin(1)).year)
    model, n_train = fit(X, names, hold_year)
    sc = score_signal(model, names, A["O"], A["H"], A["L"], A["C"], A["V"])
    picks = top_picks(sc, tickers, A["C"][-1])
    doc = make_doc(a.signal_date, picks, n_train, len(tickers), "Alpaca adjusted daily bars (SIP) + universe CSV; model trained on CRSP months to Nov of the prior year")
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w") as f:
        json.dump(doc, f, indent=1)
    print(json.dumps({k: doc[k] for k in ("hold_month", "signal_month_end", "picks", "universe_names_scored")}, indent=1))


if __name__ == "__main__":
    sys.exit(main())
