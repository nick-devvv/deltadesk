"""Pull the T86 sample from Kalshi's public API (no login, no key): settled binary non-combo markets + all their trades.

Pre-registration: TradingVault/Research/2026-12-04-t86-prereg.md (sample design fixed before any trade was pulled).
Sample (seed 86, Amendment A): each week 2021-07-05..2026-09-28, one random 5-minute window; the tickers traded in it
on the global historical tape (combos excluded); up to 40 drawn; then each market's metadata and full trade tape.
Usage: python3 wrds_lab/pull_t86_kalshi.py   -> ~/trading/data/t86/{markets.jsonl,trades/<ticker>.json}. Resumable.
"""
import datetime as dt
import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.elections.kalshi.com/trade-api/v2"
OUT = os.path.expanduser("~/trading/data/t86")
SEED, PER_WINDOW = 86, 40
W0, W1 = dt.datetime(2021, 7, 5, tzinfo=dt.timezone.utc), dt.datetime(2026, 9, 28, tzinfo=dt.timezone.utc)


def get(path, params):
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    for k in range(6):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "research-script"})
            return json.load(urllib.request.urlopen(req, timeout=60))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise RuntimeError(f"{path} not found") from exc
            time.sleep(2 ** k)
            if k == 5:
                raise RuntimeError(f"{path} failed: {exc}") from exc
        except Exception as exc:  # noqa: BLE001
            time.sleep(2 ** k)
            if k == 5:
                raise RuntimeError(f"{path} failed: {exc}") from exc
    return None


def windows():
    rng = random.Random(SEED)
    w, out = W0, []
    while w <= W1:
        start = w + dt.timedelta(seconds=rng.randrange(7 * 24 * 3600 - 300))
        out.append((start, start + dt.timedelta(minutes=5)))
        w += dt.timedelta(days=7)
    return out


def pull_tape(ticker):
    """Full trade tape of one market. A 404 from the archive is recorded in missing.json and the market has no bet."""
    tp = os.path.join(OUT, "trades", f"{ticker.replace('/', '_')}.json")
    if os.path.exists(tp):
        return
    tr, cur = [], None
    try:
        while True:
            p = {"limit": 1000, "ticker": ticker}
            if cur:
                p["cursor"] = cur
            d = get("/historical/trades", p)
            tr += d.get("trades", [])
            cur = d.get("cursor")
            if not cur or not d.get("trades"):
                break
    except RuntimeError as exc:
        if "not found" not in str(exc):
            raise
        mp = os.path.join(OUT, "missing.json")
        miss = json.load(open(mp)) if os.path.exists(mp) else []
        json.dump(sorted(set(miss) | {ticker}), open(mp, "w"))
        tr = []
    json.dump(tr, open(tp, "w"))


def main():
    os.makedirs(os.path.join(OUT, "trades"), exist_ok=True)
    mpath = os.path.join(OUT, "markets.jsonl")
    done = set()
    if os.path.exists(mpath):
        for line in open(mpath):
            r = json.loads(line)
            done.add(r["_window"])
            if not r.get("_empty"):
                pull_tape(r["ticker"])
    for a, b in windows():
        key = a.isoformat()
        pick_rng = random.Random(f"{SEED}-{key}")
        if key in done:
            continue
        tick, cur = set(), None
        while True:
            p = {"limit": 1000, "min_ts": int(a.timestamp()), "max_ts": int(b.timestamp())}
            if cur:
                p["cursor"] = cur
            d = get("/historical/trades", p)
            tick |= {t["ticker"] for t in d.get("trades", []) if not t["ticker"].startswith("KXMVE")}
            cur = d.get("cursor")
            if not cur or not d.get("trades"):
                break
        frame = sorted(tick)
        drawn = pick_rng.sample(frame, min(PER_WINDOW, len(frame)))
        pick, lost = [], 0
        for tk in drawn:
            try:
                m = get(f"/historical/markets/{urllib.parse.quote(tk)}", {})["market"]
            except RuntimeError:
                lost += 1
                continue
            if m.get("market_type") == "binary" and m.get("result") in ("yes", "no") and not m.get("mve_collection_ticker"):
                pick.append(m)
            else:
                lost += 1
        ms = frame
        with open(mpath, "a") as f:
            if not pick:
                f.write(json.dumps({"_window": key, "_empty": True, "_listed": len(ms), "_lost": lost}) + "\n")
            for m in pick:
                keep = {k: m.get(k) for k in ("ticker", "event_ticker", "open_time", "close_time", "result", "title")}
                keep.update({"_window": key, "_listed": len(ms), "_lost": lost})
                f.write(json.dumps(keep) + "\n")
        for m in pick:
            pull_tape(m["ticker"])
        print(f"{key[:16]} listed {len(ms):>6} drawn {len(pick)}", flush=True)
    print("done", flush=True)


if __name__ == "__main__":
    main()
