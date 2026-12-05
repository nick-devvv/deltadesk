"""T41: SPY 1-minute bars (Alpaca SIP, raw), PRE-MARKET 04:00 + regular session, 2016-01-01 .. yesterday -> ~/trading/data/t41/spy_ext_YYYY.parquet

Pre-registration: TradingVault/Research/2026-11-11-t41-prereg.md
Run in your own Terminal (needs ~/trading/alpaca.env, the second paper account's keys; market data only):
    python3 ~/trading/deltadesk/wrds_lab/pull_t41.py
About 3 minutes. Resumable: finished years are kept.
"""
import datetime as dt
import os
import sys
import time
from zoneinfo import ZoneInfo

import pandas as pd
import requests

ET = ZoneInfo("America/New_York")
URL = "https://data.alpaca.markets/v2/stocks/bars"
OUT = os.path.expanduser("~/trading/data/t41")
os.makedirs(OUT, exist_ok=True)


def keys():
    env = os.path.expanduser("~/trading/alpaca.env")
    if not os.path.exists(env):
        raise SystemExit("Missing ~/trading/alpaca.env. Tell Claude.")
    kv = dict(line.strip().split("=", 1) for line in open(env) if "=" in line and not line.strip().startswith("#"))
    return {"APCA-API-KEY-ID": kv["APCA_API_KEY_ID"].strip().strip('"'),
            "APCA-API-SECRET-KEY": kv["APCA_API_SECRET_KEY"].strip().strip('"')}


def month(s, h, y, m):
    a = dt.datetime(y, m, 1, tzinfo=dt.timezone.utc)
    b = dt.datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=dt.timezone.utc)
    prm = {"symbols": "SPY", "timeframe": "1Min", "start": a.isoformat().replace("+00:00", "Z"),
           "end": min(b, dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=20)).isoformat().replace("+00:00", "Z"),
           "limit": 10000, "adjustment": "raw", "feed": "sip", "sort": "asc"}
    rows, tok, tries = [], None, 0
    while True:
        if tok:
            prm["page_token"] = tok
        try:
            r = s.get(URL, headers=h, params=prm, timeout=60)
        except Exception as exc:  # noqa: BLE001
            tries += 1
            if tries > 6:
                raise SystemExit(f"Network kept failing ({type(exc).__name__}). Re-run the same command later.")
            time.sleep(10 * tries)
            continue
        if r.status_code == 200:
            js = r.json()
            for x in (js.get("bars") or {}).get("SPY", []):
                rows.append((x["t"], x["o"], x["h"], x["l"], x["c"], x["v"]))
            tok = js.get("next_page_token")
            if not tok:
                break
            time.sleep(0.35)
            continue
        if r.status_code in (401, 403):
            raise SystemExit(f"Alpaca refused the keys ({r.status_code}). Check ~/trading/alpaca.env; tell Claude.")
        if r.status_code == 429 or r.status_code >= 500:
            tries += 1
            if tries > 8:
                raise SystemExit(f"Alpaca kept failing ({r.status_code}). Re-run the same command later.")
            time.sleep(15 * tries)
            continue
        raise SystemExit(f"Unexpected Alpaca reply {r.status_code}: {r.text[:300]}. Tell Claude this line.")
    if not rows:
        return pd.DataFrame(columns=["ts", "o", "h", "l", "c", "v"])
    d = pd.DataFrame(rows, columns=["ts", "o", "h", "l", "c", "v"])
    d["ts"] = pd.to_datetime(d["ts"], utc=True).dt.tz_convert(ET).dt.tz_localize(None)
    t = d["ts"].dt.hour * 60 + d["ts"].dt.minute
    return d[(t >= 240) & (t < 960)]


def main():
    h, s = keys(), requests.Session()
    today = dt.date.today()
    for y in range(2016, today.year + 1):
        f = os.path.join(OUT, f"spy_ext_{y}.parquet")
        if y < today.year and os.path.exists(f):
            print(f"{y}: already done", flush=True)
            continue
        parts = []
        for m in range(1, 13):
            if dt.date(y, m, 1) > today:
                break
            parts.append(month(s, h, y, m))
        d = pd.concat(parts, ignore_index=True).drop_duplicates("ts").sort_values("ts")
        d.to_parquet(f, index=False)
        print(f"{y}: {len(d):,} bars, {d['ts'].dt.date.nunique()} days", flush=True)
    print("DONE. Tell Claude the T41 SPY pre-market pull finished.", flush=True)


if __name__ == "__main__":
    main()
