"""T36: Alpaca 30-minute bars (SIP, split-adjusted, regular session) for every S&P 500 member, 2016-2021, plus SPY.
Pre-registration: TradingVault/Research/2026-11-11-t35-t37-prereg.md
Needs ~/trading/alpaca.env (the second paper account's keys; market data only). Resumable: finished stocks are kept.
Run:  caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t36.py        (12 stocks at a time; prints progress)
Symbols: CRSP ticker for each membership x name spell (t56/sp500.parquet x t28/names.parquet), queried with asof;
a class letter is added (BRK.B style) when two share classes used the same ticker.
"""
import datetime as dt
import json
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from zoneinfo import ZoneInfo

import pandas as pd
import requests

BASE = next((os.path.expanduser(c) for c in ("~/trading/data", "~/mnt/trading/data") if os.path.isdir(os.path.expanduser(c))))
OUT = os.path.join(BASE, "t36", "bars")
os.makedirs(OUT, exist_ok=True)
ET = ZoneInfo("America/New_York")
URL = "https://data.alpaca.markets/v2/stocks/bars"
A, B = pd.Timestamp("2016-01-04"), pd.Timestamp("2021-12-31")
MAXPM = 180
DOTTED = {"BRK", "BF"}   # the only S&P 500 names Alpaca lists with a class suffix (BRK.B, BF.B)


def keys():
    env = os.path.expanduser("~/trading/alpaca.env")
    kv = dict(line.strip().split("=", 1) for line in open(env) if "=" in line and not line.strip().startswith("#"))
    return {"APCA-API-KEY-ID": kv["APCA_API_KEY_ID"].strip().strip('"'),
            "APCA-API-SECRET-KEY": kv["APCA_API_SECRET_KEY"].strip().strip('"')}


def segments():
    sp = pd.read_parquet(os.path.join(BASE, "t56", "sp500.parquet"))
    sp["permno"] = sp["permno"].astype(int)
    nm = pd.read_parquet(os.path.join(BASE, "t28", "names.parquet"))
    nm["permno"] = nm["permno"].astype(int)
    nm = nm[nm["ticker"].notna()]
    nm["namedt"], nm["nameenddt"] = pd.to_datetime(nm["namedt"]), pd.to_datetime(nm["nameenddt"])
    shared = set()
    for t, g in nm.groupby("ticker"):
        if g["permno"].nunique() > 1:
            for i, r in g.iterrows():
                o = g[(g["permno"] != r["permno"]) & (g["namedt"] <= r["nameenddt"]) & (g["nameenddt"] >= r["namedt"])]
                if len(o):
                    shared.add(i)
    seg = []
    for r in sp.itertuples():
        a, b = max(A, pd.Timestamp(r.start)), min(B, pd.Timestamp(r.ending))
        if a > b:
            continue
        for i, n in nm[nm["permno"] == r.permno].iterrows():
            a2, b2 = max(a, n["namedt"]), min(b, n["nameenddt"])
            if a2 > b2:
                continue
            cls = "" if pd.isna(n["shrcls"]) else str(n["shrcls"]).strip()
            sym = f"{n['ticker']}.{cls}" if (i in shared and str(n["ticker"]) in DOTTED and cls == "B") else str(n["ticker"])
            seg.append((int(r.permno), sym, a2.date(), b2.date()))
    return seg


class Client:
    def __init__(self):
        self.h, self.t, self.n, self.lock, self.local, self.secs = keys(), deque(), 0, threading.Lock(), threading.local(), 0.0

    def session(self):
        if not hasattr(self.local, "s"):
            self.local.s = requests.Session()
        return self.local.s

    def wait(self):
        while True:
            with self.lock:
                now = time.time()
                while self.t and now - self.t[0] >= 60:
                    self.t.popleft()
                if len(self.t) < MAXPM:
                    self.t.append(now)
                    return
            time.sleep(0.2)

    def bars(self, sym, a, b):
        prm = {"symbols": sym, "timeframe": "30Min", "start": dt.datetime.combine(a, dt.time(0, 0), ET).isoformat(),
               "end": dt.datetime.combine(b, dt.time(23, 59), ET).isoformat(), "limit": 10000, "adjustment": "split",
               "feed": "sip", "asof": b.isoformat(), "sort": "asc"}
        rows, tok, tries = [], None, 0
        while True:
            if tok:
                prm["page_token"] = tok
            self.wait()
            t1 = time.time()
            try:
                r = self.session().get(URL, headers=self.h, params=prm, timeout=60)
            except Exception:  # noqa: BLE001
                tries += 1
                if tries > 6:
                    raise SystemExit("Network kept failing. Re-run the same command later (finished stocks are kept).")
                time.sleep(10 * tries)
                continue
            with self.lock:
                self.n += 1
                self.secs += time.time() - t1
            if r.status_code == 200:
                js = r.json()
                for x in (js.get("bars") or {}).get(sym, []):
                    rows.append((x["t"], x["o"], x["h"], x["l"], x["c"], x["v"]))
                tok = js.get("next_page_token")
                if not tok:
                    return rows
                continue
            if r.status_code in (401, 403):
                raise SystemExit(f"Alpaca refused the keys ({r.status_code}). Check ~/trading/alpaca.env; tell Claude.")
            if r.status_code == 429 or r.status_code >= 500:
                tries += 1
                if tries > 8:
                    raise SystemExit(f"Alpaca kept failing ({r.status_code}). Re-run the same command later.")
                time.sleep(15 * tries)
                continue
            if r.status_code in (400, 422):
                return None
            raise SystemExit(f"Unexpected Alpaca reply {r.status_code}: {r.text[:300]}. Tell Claude this line.")


def frame(rows):
    d = pd.DataFrame(rows, columns=["ts", "o", "h", "l", "c", "v"])
    d["ts"] = pd.to_datetime(d["ts"], utc=True).dt.tz_convert(ET).dt.tz_localize(None)
    m = d["ts"].dt.hour * 60 + d["ts"].dt.minute
    return d[(m >= 570) & (m <= 930)]


def main():
    seg = segments()
    c = Client()
    bad, cov = [], {}
    by = {}
    for p, sym, a, b in seg:
        by.setdefault(p, []).append((sym, a, b))
    todo = [p for p in by if not os.path.exists(os.path.join(OUT, f"{p}.parquet"))]
    print(f"{len(by)} stocks ({len(seg)} ticker spells); {len(by) - len(todo)} already done; {len(todo)} to go", flush=True)
    t0 = time.time()

    def one(p):
        parts, miss = [], []
        for sym, a, b in by[p]:
            rows = c.bars(sym, a, b)
            if rows is None:
                miss.append((p, sym, str(a), str(b)))
                continue
            if rows:
                f = frame(rows)
                f.insert(0, "symbol", sym)
                parts.append(f)
        d = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=["symbol", "ts", "o", "h", "l", "c", "v"])
        d.drop_duplicates("ts").sort_values("ts").to_parquet(os.path.join(OUT, f"{p}.parquet"), index=False)
        return p, len(d), miss

    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(one, p) for p in todo]
        for k, fu in enumerate(as_completed(futs), 1):
            p, nrow, miss = fu.result()
            cov[p] = int(nrow)
            bad.extend(miss)
            if k % 10 == 0 or k == len(todo):
                el = time.time() - t0
                print(f"{k}/{len(todo)} stocks, {c.n} requests (avg {c.secs / max(c.n, 1):.1f} s each), "
                      f"about {el / k * (len(todo) - k) / 60:.0f} min left", flush=True)
    if not os.path.exists(os.path.join(OUT, "SPY.parquet")):
        f = frame(c.bars("SPY", A.date(), B.date()))
        f.insert(0, "symbol", "SPY")
        f.to_parquet(os.path.join(OUT, "SPY.parquet"), index=False)
    json.dump({"bad_symbols": bad, "bars_per_stock": cov}, open(os.path.join(BASE, "t36", "coverage.json"), "w"))
    print(f"{len(bad)} ticker spells Alpaca did not know (kept in coverage.json).", flush=True)
    print("DONE. Tell Claude the T35/T36 pull finished.", flush=True)


if __name__ == "__main__":
    main()
