"""Pull data for T87 (B2 Coinbase new listings) from Coinbase Exchange's public API (no login, no key).

Pre-registration: TradingVault/Research/2026-12-04-t87-prereg.md (rules fixed before any listing price was pulled).
For every product: its first daily candle (launch day). For each kept coin: hourly candles for the first 3 days after
launch (X-USD and every product that opened on the coin's first day), daily X-USD candles for launch .. launch + 400 days, and BTC-USD daily
and hourly over the same spans. Output: ~/trading/data/t87/{products.json,first.json,hourly/,daily/}. Resumable.
Usage: python3 wrds_lab/pull_t87_coinbase.py
"""
import datetime as dt
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.exchange.coinbase.com"
OUT = os.path.expanduser("~/trading/data/t87")
START = dt.datetime(2015, 1, 1, tzinfo=dt.timezone.utc)
END = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)
EXCLUDE = {"BTC", "ETH", "LTC", "USDT", "USDC", "DAI", "BUSD", "PAX", "GUSD", "PYUSD", "EURC", "UST", "TUSD", "USDS",
           "FDUSD", "WBTC", "CBBTC", "CBETH", "WETH", "LSETH", "MSOL", "STETH"}


def get(path, params=None):
    url = f"{API}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
    for k in range(6):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "research-script"})
            out = json.load(urllib.request.urlopen(req, timeout=60))
            time.sleep(0.12)
            return out
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 404):
                return []
            time.sleep(2 ** k)
        except Exception:  # noqa: BLE001
            time.sleep(2 ** k)
    raise RuntimeError(f"{path} failed")


def candles(pid, gran, a, b):
    """All candles [time, low, high, open, close, volume] from a to b, oldest first."""
    rows, step = {}, dt.timedelta(seconds=gran * 300)
    t = a
    while t < b:
        u = min(t + step, b)
        for r in get(f"/products/{pid}/candles", {"granularity": gran, "start": t.isoformat(), "end": u.isoformat()}) or []:
            rows[r[0]] = r
        t = u
    return [rows[k] for k in sorted(rows)]


def first_day(pid):
    t = START
    step = dt.timedelta(days=300)
    while t < END:
        r = get(f"/products/{pid}/candles", {"granularity": 86400, "start": t.isoformat(), "end": (t + step).isoformat()})
        if r:
            return min(x[0] for x in r)
        t += step
    return None


def main():
    os.makedirs(os.path.join(OUT, "hourly"), exist_ok=True)
    os.makedirs(os.path.join(OUT, "daily"), exist_ok=True)
    pp = os.path.join(OUT, "products.json")
    if not os.path.exists(pp):
        json.dump(get("/products"), open(pp, "w"))
    prods = json.load(open(pp))
    fp = os.path.join(OUT, "first.json")
    first = json.load(open(fp)) if os.path.exists(fp) else {}
    bases = {p["base_currency"] for p in prods if p["quote_currency"] == "USD" and not p.get("fx_stablecoin")} - EXCLUDE
    for p in prods:
        if p["base_currency"] in bases | {"BTC"} and p["id"] not in first:
            first[p["id"]] = first_day(p["id"])
            json.dump(first, open(fp, "w"))
    print(f"first days: {len(first)} products, {len(bases)} coins", flush=True)
    jobs, same_day = [("BTC-USD", None)], {}
    for b in sorted(bases):
        own = [p["id"] for p in prods if p["base_currency"] == b and first.get(p["id"])]
        if f"{b}-USD" not in own:
            continue
        jobs.append((f"{b}-USD", min(own, key=lambda x: first[x])))
        same_day[f"{b}-USD"] = [x for x in own if first[x] == first[jobs[-1][1]]]
    for usd, earliest in jobs:
        if usd == "BTC-USD":
            continue
        d0 = dt.datetime.fromtimestamp(first[earliest], dt.timezone.utc)
        for pid in {usd, *same_day[usd]}:
            hp = os.path.join(OUT, "hourly", f"{pid}.json")
            if not os.path.exists(hp):
                json.dump(candles(pid, 3600, d0 - dt.timedelta(days=1), d0 + dt.timedelta(days=3)), open(hp, "w"))
        dp = os.path.join(OUT, "daily", f"{usd}.json")
        if not os.path.exists(dp):
            json.dump(candles(usd, 86400, d0, min(END, d0 + dt.timedelta(days=400))), open(dp, "w"))
        print(f"{usd} launch {d0:%Y-%m-%d} earliest {earliest}", flush=True)
    btc_d = os.path.join(OUT, "daily", "BTC-USD.json")
    if not os.path.exists(btc_d):
        json.dump(candles("BTC-USD", 86400, START, END), open(btc_d, "w"))
    btc_h = os.path.join(OUT, "hourly", "BTC-USD.json")
    if not os.path.exists(btc_h):
        spans = sorted({dt.datetime.fromtimestamp(first[e], dt.timezone.utc).date() for u, e in jobs if e})
        rows = {}
        for d in spans:
            a = dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc) - dt.timedelta(days=1)
            for r in candles("BTC-USD", 3600, a, a + dt.timedelta(days=4)):
                rows[r[0]] = r
        json.dump([rows[k] for k in sorted(rows)], open(btc_h, "w"))
    print("done", flush=True)


if __name__ == "__main__":
    main()
