"""T45: SPY option 1-minute bars around each expiry, for the 1DTE and 0DTE strangle test -> ~/trading/data/t45/opt_YYYYMM.parquet

For every expiry day t from 2024-02-01 to the last day in data/t40: calls and puts expiring day t at every $1 strike
within the prior trading day's SPY close +/- $12, 1-minute bars from day t-1 15:30 ET to day t 16:00 ET.
Pre-registration: TradingVault/Research/2026-11-12-t45-prereg.md
Run in your own Terminal (uses ~/trading/alpaca.env, the second paper account's keys; market data only):
    python3 ~/trading/deltadesk/wrds_lab/pull_t45.py
About 30-60 minutes. Resumable: finished months are kept; re-run the same command if it stops.
"""
import datetime as dt
import os
import sys
from zoneinfo import ZoneInfo

import pandas as pd
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pull_t40 import keys  # noqa: E402  (same key file and checks)
from pull_t42 import ET, get, occ  # noqa: E402  (same API wrapper and OCC symbols)

SRC = os.path.expanduser("~/trading/data/t40")
OUT = os.path.expanduser("~/trading/data/t45")
WIDTH = 12
os.makedirs(OUT, exist_ok=True)


def expiry_bars(s, h, day, prev_day, ref):
    k0 = int(round(ref))
    syms = [occ(day, cp, k) for k in range(k0 - WIDTH, k0 + WIDTH + 1) for cp in ("C", "P")]
    a = dt.datetime(prev_day.year, prev_day.month, prev_day.day, 15, 30, tzinfo=ET)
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
    close = spy.groupby(spy["ts"].dt.date)["c"].last()
    days = list(close.index)
    pairs = [(days[i], days[i - 1], float(close.iloc[i - 1])) for i in range(1, len(days)) if days[i] >= dt.date(2024, 2, 1)]
    months = sorted({(d.year, d.month) for d, _, _ in pairs})
    this_month = (dt.date.today().year, dt.date.today().month)
    for y, mo in months:
        f = os.path.join(OUT, f"opt_{y}{mo:02d}.parquet")
        if os.path.exists(f) and (y, mo) != this_month:
            print(f"{y}-{mo:02d}: already done", flush=True)
            continue
        parts = [expiry_bars(s, h, d, p, ref) for d, p, ref in pairs if (d.year, d.month) == (y, mo)]
        out = pd.concat(parts, ignore_index=True)
        out.to_parquet(f, index=False)
        print(f"{y}-{mo:02d}: {len(out):,} bars, {out['symbol'].nunique() if len(out) else 0} contracts", flush=True)
    print("DONE. Tell Claude the T45 option pull finished.", flush=True)


if __name__ == "__main__":
    main()
