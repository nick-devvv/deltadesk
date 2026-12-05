"""Pull daily crypto candles for T31 (crypto trend) from Coinbase Exchange's free public API (no key, no account).

Pre-registration: TradingVault/Research/2026-11-11-t31-prereg.md
Run yourself in Terminal (about a minute):
    python3 ~/trading/deltadesk/wrds_lab/pull_t31.py
Writes ~/trading/data/t31/BTC-USD.csv and ETH-USD.csv (date, open, high, low, close, volume; UTC days), full days only.
"""
import csv
import datetime as dt
import json
import os
import time
import urllib.request

OUT = os.path.expanduser("~/trading/data/t31")
os.makedirs(OUT, exist_ok=True)
URL = "https://api.exchange.coinbase.com/products/{p}/candles?granularity=86400&start={a}&end={b}"
FIRST = {"BTC-USD": dt.date(2015, 7, 20), "ETH-USD": dt.date(2016, 5, 18)}


def get(url):
    for k in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "deltadesk-research/1.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode())
        except Exception as e:  # noqa: BLE001
            print(f"  retry {k + 1}: {type(e).__name__}: {str(e)[:100]}", flush=True)
            time.sleep(2 * (k + 1))
    raise SystemExit("Coinbase did not answer after 5 tries. Run the command again in a few minutes.")


today = dt.datetime.now(dt.timezone.utc).date()
for prod, first in FIRST.items():
    rows, a = {}, first
    while a < today:
        b = min(a + dt.timedelta(days=290), today)
        data = get(URL.format(p=prod, a=f"{a}T00:00:00Z", b=f"{b}T00:00:00Z"))
        if isinstance(data, dict):
            raise SystemExit(f"Coinbase error for {prod}: {data}. Tell Claude this line.")
        for t, lo, hi, op, cl, vol in data:
            d = dt.datetime.fromtimestamp(t, dt.timezone.utc).date()
            if d < today:                                   # full UTC days only
                rows[d] = (d.isoformat(), op, hi, lo, cl, vol)
        a = b
        time.sleep(0.35)                                    # well under the public rate limit
    path = os.path.join(OUT, f"{prod}.csv")
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "open", "high", "low", "close", "volume"])
        for d in sorted(rows):
            w.writerow(rows[d])
    ds = sorted(rows)
    gaps = sum(1 for x, y in zip(ds, ds[1:]) if (y - x).days > 1)
    print(f"{prod}: {len(rows):,} days, {ds[0]} .. {ds[-1]}, gaps {gaps}", flush=True)
print("DONE. Tell Claude the T31 pull finished.", flush=True)
