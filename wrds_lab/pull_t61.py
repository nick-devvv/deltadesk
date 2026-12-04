"""T61 pull: daily candles for every Binance spot USDT pair, delisted ones included, Aug 2017 - Oct 2026.

Source: data.binance.vision (Binance's free public data site; no account, no key). Pre-registration:
TradingVault/Research/2026-11-12-t61-prereg.md (written before this download).
Run yourself in Terminal (about 5-10 minutes):
    python3 ~/trading/deltadesk/wrds_lab/pull_t61.py      # -> ~/trading/data/t61/
Resumable: coins already saved are skipped. Writes only to its own folder. Only reads public files.
"""
import concurrent.futures as cf
import io
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

import pandas as pd

OUT = os.path.expanduser("~/trading/data/t61")
RAW = os.path.join(OUT, "raw")
os.makedirs(RAW, exist_ok=True)
LIST = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
FILES = "https://data.binance.vision/"
LAST_MONTH = "2026-10"
NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
COLS = ["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume", "trades", "tb_base", "tb_quote", "ignore"]


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def get(url):
    for attempt in range(5):
        try:
            safe_url = urllib.parse.quote(url, safe=":/?=&%")   # coin names can be non-English (e.g. Chinese)
            req = urllib.request.Request(safe_url, headers={"User-Agent": "deltadesk-research"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (403, 451):
                raise SystemExit(f"Blocked ({e.code}) at {url[:80]}. Tell Claude: Binance's data site is not reachable from here.")
            time.sleep(2 * (attempt + 1))
        except Exception:  # noqa: BLE001
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"failed 5 times: {url[:100]} (re-run; finished coins are kept)")


def listing(prefix):
    prefixes, keys, marker = [], [], ""
    while True:
        q = urllib.parse.urlencode({"delimiter": "/", "prefix": prefix, "marker": marker})
        root = ET.fromstring(get(f"{LIST}?{q}"))
        prefixes += [p.find(NS + "Prefix").text for p in root.findall(NS + "CommonPrefixes")]
        keys += [c.find(NS + "Key").text for c in root.findall(NS + "Contents")]
        if root.findtext(NS + "IsTruncated") != "true":
            return prefixes, keys
        marker = root.findtext(NS + "NextMarker") or (keys[-1] if keys else prefixes[-1])


def one(sym):
    try:
        return _one(sym)
    except Exception as exc:  # noqa: BLE001  (one bad coin must not stop the run; re-run retries it)
        log(f"skipped {sym} for now: {type(exc).__name__}: {str(exc)[:120]}")
        return sym, None


def _one(sym):
    f = os.path.join(RAW, f"{sym}.parquet")
    if os.path.exists(f):
        return sym, -1
    _, keys = listing(f"data/spot/monthly/klines/{sym}/1d/")
    zips = sorted(k for k in keys if k.endswith(".zip") and k[-11:-4] <= LAST_MONTH)
    parts = []
    for k in zips:
        b = get(FILES + k)
        if not b:
            continue
        with zipfile.ZipFile(io.BytesIO(b)) as z:
            d = pd.read_csv(z.open(z.namelist()[0]), header=None, names=COLS)
        d = d[pd.to_numeric(d["open_time"], errors="coerce").notna()]
        parts.append(d)
    if parts:
        d = pd.concat(parts, ignore_index=True)
        t = pd.to_numeric(d["open_time"]).astype("int64")
        t = t.where(t < 10**14, t // 1000)          # Binance spot files switched to microseconds in 2025
        out = pd.DataFrame({"date": pd.to_datetime(t, unit="ms").dt.normalize()})
        for c in ("open", "high", "low", "close", "volume", "quote_volume", "trades"):
            out[c] = pd.to_numeric(d[c], errors="coerce").to_numpy()
        out = out.drop_duplicates("date").sort_values("date")
    else:
        out = pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume", "quote_volume", "trades"])
    out.to_parquet(f, index=False)
    return sym, len(out)


log("listing Binance spot pairs ...")
prefixes, _ = listing("data/spot/monthly/klines/")
syms = sorted(p.rstrip("/").split("/")[-1] for p in prefixes)
syms = [s for s in syms if s.endswith("USDT")]
log(f"{len(syms)} USDT pairs (all of them, delisted included; the test filters stablecoins and leveraged tokens itself)")
done, failed = 0, []
with cf.ThreadPoolExecutor(12) as ex:
    for sym, n in ex.map(one, syms):
        done += 1
        if n is None:
            failed.append(sym)
        if done % 50 == 0 or done == len(syms):
            log(f"{done}/{len(syms)} pairs")
allp = []
for s in syms:
    if not os.path.exists(os.path.join(RAW, f"{s}.parquet")):
        continue
    d = pd.read_parquet(os.path.join(RAW, f"{s}.parquet"))
    if len(d):
        d.insert(0, "symbol", s)
        allp.append(d)
big = pd.concat(allp, ignore_index=True)
big.to_parquet(os.path.join(OUT, "binance_1d.parquet"), index=False)
log(f"saved binance_1d.parquet: {len(big):,} rows, {big['symbol'].nunique()} pairs, {big['date'].min():%Y-%m-%d}..{big['date'].max():%Y-%m-%d}")
if failed:
    log(f"{len(failed)} pairs could not be downloaded: {', '.join(failed[:20])}. Tell Claude (re-running retries them).")
log("DONE. Tell Claude the T61 pull finished.")
