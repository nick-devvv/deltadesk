"""T42: SPY 0DTE option 1-minute bars (Alpaca, historical since Feb 2024) -> ~/trading/data/t42/opt_YYYYMM.parquet

For every trading day from 2024-02-01 to yesterday: the same-day-expiry calls and puts at every $1 strike from
(day's low - 2) to (day's high + 2), using the day's SPY 1-minute bars from data/t40 (run pull_t40.py first).
Pre-registration: TradingVault/Research/2026-11-11-t42-t43-prereg.md
Run in your own Terminal (needs ~/trading/alpaca.env, the second paper account's keys; market data only):
    python3 ~/trading/deltadesk/wrds_lab/pull_t42.py
About 10-15 minutes. Resumable: finished months are kept.
"""
import datetime as dt
import math
import os
import sys
import time
from zoneinfo import ZoneInfo

import pandas as pd
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pull_t40 import keys  # noqa: E402  (same key file and checks)

ET = ZoneInfo("America/New_York")
URL = "https://data.alpaca.markets/v1beta1/options/bars"
SRC = os.path.expanduser("~/trading/data/t40")
OUT = os.path.expanduser("~/trading/data/t42")
os.makedirs(OUT, exist_ok=True)


def occ(day, cp, strike):
    return f"SPY{day:%y%m%d}{cp}{int(round(strike * 1000)):08d}"


def get(s, h, prm):
    tries = 0
    while True:
        try:
            r = s.get(URL, headers=h, params=prm, timeout=60)
        except Exception as exc:  # noqa: BLE001
            tries += 1
            if tries > 6:
                raise SystemExit(f"Network kept failing ({type(exc).__name__}). Re-run the same command later.")
            time.sleep(10 * tries)
            continue
        if r.status_code == 200:
            time.sleep(0.35)
            return r.json()
        if r.status_code in (401, 403):
            raise SystemExit(f"Alpaca refused the keys ({r.status_code}): {r.text[:200]}. Tell Claude this line.")
        if r.status_code == 429 or r.status_code >= 500:
            tries += 1
            if tries > 8:
                raise SystemExit(f"Alpaca kept failing ({r.status_code}). Re-run the same command later.")
            time.sleep(15 * tries)
            continue
        raise SystemExit(f"Unexpected Alpaca reply {r.status_code}: {r.text[:300]}. Tell Claude this line.")


def day_bars(s, h, day, lo, hi):
    strikes = range(math.floor(lo) - 2, math.ceil(hi) + 3)
    syms = [occ(day, cp, k) for k in strikes for cp in ("C", "P")]
    a = dt.datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)
    b = dt.datetime(day.year, day.month, day.day, 16, 0, tzinfo=ET)
    rows = []
    for i in range(0, len(syms), 50):
        prm = {"symbols": ",".join(syms[i:i + 50]), "timeframe": "1Min", "start": a.isoformat(), "end": b.isoformat(),
               "limit": 10000, "sort": "asc"}
        while True:
            js = get(s, h, prm)
            for sym, bars in (js.get("bars") or {}).items():
                for x in bars:
                    rows.append((sym, x["t"], x["o"], x["h"], x["l"], x["c"], x["v"]))
            tok = js.get("next_page_token")
            if not tok:
                break
            prm["page_token"] = tok
    d = pd.DataFrame(rows, columns=["symbol", "ts", "o", "h", "l", "c", "v"])
    if len(d):
        d["ts"] = pd.to_datetime(d["ts"], utc=True).dt.tz_convert(ET).dt.tz_localize(None)
    return d


def main():
    h, s = keys(), requests.Session()
    spy = pd.concat([pd.read_parquet(os.path.join(SRC, f"spy_{y}.parquet")) for y in range(2024, dt.date.today().year + 1)
                     if os.path.exists(os.path.join(SRC, f"spy_{y}.parquet"))])
    spy["ts"] = pd.to_datetime(spy["ts"])
    spy = spy[spy["ts"] >= "2024-02-01"]
    rng = spy.groupby(spy["ts"].dt.date).agg(lo=("l", "min"), hi=("h", "max"))
    months = sorted({(d.year, d.month) for d in rng.index})
    this_month = (dt.date.today().year, dt.date.today().month)
    for y, mo in months:
        f = os.path.join(OUT, f"opt_{y}{mo:02d}.parquet")
        if os.path.exists(f) and (y, mo) != this_month:
            print(f"{y}-{mo:02d}: already done", flush=True)
            continue
        parts = [day_bars(s, h, d, r.lo, r.hi) for d, r in rng.iterrows() if (d.year, d.month) == (y, mo)]
        out = pd.concat(parts, ignore_index=True)
        out.to_parquet(f, index=False)
        print(f"{y}-{mo:02d}: {len(out):,} bars, {out['symbol'].nunique() if len(out) else 0} contracts", flush=True)
    print("DONE. Tell Claude the T42 option pull finished.", flush=True)


if __name__ == "__main__":
    main()
