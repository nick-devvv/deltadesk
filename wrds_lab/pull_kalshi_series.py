"""Pull the full public trade history (no login, no key) of every market in chosen Kalshi series, for T92 and T93.

Pre-registrations: TradingVault/Research/2026-12-04-t92-prereg.md (mention markets), 2026-12-04-t93-prereg.md (weather).
Series: tickers starting with KXHIGH, and tickers containing MENTION, from the public /series list.
Markets: /historical/markets (settled before the archive cutoff) and /markets?status=settled (after it).
Trades: /historical/trades per market; markets listed live also get /markets/trades, merged by trade_id.
Output (outside git): ~/trading/data/kalshi/{series.json, markets/<SERIES>.json, trades/<SERIES>/<TICKER>.json.gz}.
Resumable; never deletes; stops cleanly if free disk would drop under 25 GB. Throttled to about 15 requests a second with backoff on 429.
Usage: python3 wrds_lab/pull_kalshi_series.py [KXHIGH|MENTION]
"""
import gzip
import json
import os
import shutil
import signal
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.elections.kalshi.com/trade-api/v2"
OUT = os.path.expanduser("~/trading/data/kalshi")
PAUSE = 0.065
MIN_FREE_GB = 25.5          # Nick: keep at least 25 GB free on the Mac; stop (resumable) before crossing it
_last = [0.0]
REQ_TIMEOUT, HARD_DEADLINE = 30, 90      # socket timeout per connect/read; wall-clock cap per request
socket.setdefaulttimeout(REQ_TIMEOUT)


class Deadline(Exception):
    pass


def _alarm(signum, frame):
    raise Deadline(f"request exceeded {HARD_DEADLINE}s")


signal.signal(signal.SIGALRM, _alarm)


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def get(path, params):
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    for k in range(8):
        wait = PAUSE - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            signal.alarm(HARD_DEADLINE)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "research-script"})
                return json.load(urllib.request.urlopen(req, timeout=REQ_TIMEOUT))
            finally:
                signal.alarm(0)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code == 400:
                raise RuntimeError(f"{path} bad request: {exc.read()[:200]!r}") from exc
            back = min(60, 2 ** k) if exc.code == 429 else 2 ** k
            log(f"retry {k + 1}/8 {path} HTTP {exc.code}, waiting {back}s")
            time.sleep(back)
        except Exception as exc:  # noqa: BLE001  (timeouts, Deadline, connection resets)
            log(f"retry {k + 1}/8 {path} {type(exc).__name__}: {str(exc)[:80]}, waiting {2 ** k}s")
            time.sleep(2 ** k)
    raise RuntimeError(f"{path} failed after retries")


def paged(path, params, key):
    out, cur = [], None
    while True:
        p = dict(params, limit=1000)
        if cur:
            p["cursor"] = cur
        d = get(path, p)
        if not d:
            break
        out += d.get(key, [])
        cur = d.get("cursor")
        if not cur or not d.get(key):
            break
    return out


def series_list():
    sp = os.path.join(OUT, "series.json")
    if not os.path.exists(sp):
        json.dump(get("/series", {}), open(sp, "w"))
    return json.load(open(sp))["series"]


def markets(series):
    mp = os.path.join(OUT, "markets", f"{series}.json")
    if os.path.exists(mp):
        return json.load(open(mp))
    hist = paged("/historical/markets", {"series_ticker": series}, "markets")
    live = paged("/markets", {"series_ticker": series, "status": "settled"}, "markets")
    seen, rows = set(), []
    for src, ms in (("historical", hist), ("live", live)):
        for m in ms:
            if m["ticker"] not in seen and not m.get("mve_collection_ticker"):
                seen.add(m["ticker"])
                m["_src"] = src
                rows.append(m)
    json.dump(rows, open(mp, "w"))
    return rows


class LowDisk(SystemExit):
    pass


def check_disk():
    free = shutil.disk_usage(os.path.expanduser("~")).free / 1e9
    if free < MIN_FREE_GB:
        raise LowDisk(f"STOPPED: free disk {free:.1f} GB is under {MIN_FREE_GB} GB; pull paused, resumable")


def trades(series, m):
    check_disk()
    d = os.path.join(OUT, "trades", series)
    tp = os.path.join(d, f"{m['ticker'].replace('/', '_')}.json.gz")
    if os.path.exists(tp):
        return
    os.makedirs(d, exist_ok=True)
    tr = paged("/historical/trades", {"ticker": m["ticker"]}, "trades")
    if m["_src"] == "live":
        tr += paged("/markets/trades", {"ticker": m["ticker"]}, "trades")
    uniq = {t["trade_id"]: t for t in tr}
    with gzip.open(tp + ".tmp", "wt") as f:
        json.dump(sorted(uniq.values(), key=lambda t: t["created_time"]), f)
    os.replace(tp + ".tmp", tp)


def main():
    which = sys.argv[1] if len(sys.argv) > 1 else "ALL"
    os.makedirs(os.path.join(OUT, "markets"), exist_ok=True)
    ser = series_list()
    pick = [s["ticker"] for s in ser if (which in ("ALL", "KXHIGH") and s["ticker"].startswith("KXHIGH"))
            or (which in ("ALL", "MENTION") and "MENTION" in s["ticker"])]
    print(f"{len(pick)} series", flush=True)
    for k, s in enumerate(sorted(pick)):
        ms = [m for m in markets(s) if m.get("market_type") == "binary" and m.get("result") in ("yes", "no")]
        for j, m in enumerate(ms):
            trades(s, m)
            if j and j % 100 == 0:
                log(f"    {s}: {j}/{len(ms)} markets")
        log(f"[{k + 1}/{len(pick)}] {s}: {len(ms)} settled markets")
    print("done", flush=True)


if __name__ == "__main__":
    main()
