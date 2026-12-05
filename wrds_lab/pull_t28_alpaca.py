"""Pull Alpaca 1-minute bars (SIP) for T28 (stocks in play, 5-minute opening-range breakout).

Pre-registration: TradingVault/Research/2026-11-11-t27-t29-prereg.md (run only after Nick approves it).
Needs pull_t28_crsp.py first, and your Alpaca paper keys (market data only) in ~/trading/alpaca.env:
    APCA_API_KEY_ID=...
    APCA_API_SECRET_KEY=...
Run yourself in Terminal (resumable by month; roughly 2 hours):
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t28_alpaca.py            # research 2016-2021
    python3 ~/trading/deltadesk/wrds_lab/pull_t28_alpaca.py dry                      # counts only, no Alpaca calls
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t28_alpaca.py sealed     # ONLY after a research pass
Steps (rules fixed in the prereg):
  A. Universe per day from CRSP (known before the open): prior close > $4 (the $5 rule is applied to the first candle),
     14-session average volume >= 1,000,000 shares, 14-day Wilder ATR > $0.50 (split-adjusted to the day). For every
     candidate, the 09:30-09:34 bars of that day and its 14 prior sessions -> open5_YYYYMM.parquet.
  B. RV = today's 09:30-09:34 volume / average of the 14 prior sessions (all 14 needed). Top 20 with RV >= 1 and candle
     close > $5, plus 60 random other eligible stocks (seed 28 per day) -> selection.parquet.
  C. 09:35-15:55 bars for those (direction != doji) -> bars_YYYYMM.parquet.
Prices are raw (unadjusted), as traded that day. Symbols are CRSP tickers as of the day, queried with Alpaca's asof.
"""
import datetime as dt
import json
import os
import sys
import time
from collections import deque
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

MODE = sys.argv[1] if len(sys.argv) > 1 else "research"
SEALED, DRY = MODE == "sealed", MODE == "dry"
_SUB = "t28_sealed" if SEALED else "t28"
D = next((os.path.expanduser(c) for c in (f"~/mnt/trading/data/{_SUB}", f"~/trading/data/{_SUB}")
          if os.path.isdir(os.path.expanduser(c))), os.path.expanduser(f"~/trading/data/{_SUB}"))
EV0, EV1 = (("2022-01-03", "2025-12-31") if SEALED else ("2016-01-04", "2021-12-31"))
ALPACA_FIRST = pd.Timestamp("2016-01-04")
ET = ZoneInfo("America/New_York")
URL = "https://data.alpaca.markets/v2/stocks/bars"
BATCH, MAXPM = 200, 180
TOP, NRAND, LOOK = 20, 60, 14


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


# ------------------------------------------------------------------ universe (CRSP)
def _names_symbols(m):
    """CRSP ticker as of the day; a class letter is added (BRK.B style) when two share classes share a ticker."""
    nm = pd.read_parquet(os.path.join(D, "names.parquet"))
    nm["permno"] = nm["permno"].astype(int)
    x = m.merge(nm, on="permno")
    x = x[(x["namedt"] <= x["date"]) & (x["date"] <= x["nameenddt"]) & x["ticker"].notna()]
    x = x.drop_duplicates(["date", "permno"], keep="last")
    dup = x.duplicated(["date", "ticker"], keep=False) & x["shrcls"].notna() & (x["shrcls"].astype(str).str.len() > 0)
    x["symbol"] = np.where(dup, x["ticker"].astype(str) + "." + x["shrcls"].astype(str), x["ticker"].astype(str))
    return x


def trading_days():
    return pd.DatetimeIndex(sorted(pd.read_parquet(os.path.join(D, "dsf.parquet"), columns=["date"])["date"].unique()))


def universe():
    p = os.path.join(D, "candidates.parquet")
    if os.path.exists(p):
        return pd.read_parquet(p)
    dsf = pd.read_parquet(os.path.join(D, "dsf.parquet"))
    for c in dsf.columns:
        if str(dsf[c].dtype) in ("Float64", "Int64"):
            dsf[c] = dsf[c].astype("float64")
    dsf["permno"] = dsf["permno"].astype(int)
    dsf = dsf.drop_duplicates(["permno", "date"])
    days = trading_days()
    perms = np.array(sorted(dsf["permno"].unique()))
    ri, ci = days.get_indexer(dsf["date"]), np.searchsorted(perms, dsf["permno"].to_numpy())

    def piv(col):
        a = np.full((len(days), len(perms)), np.nan)
        a[ri, ci] = dsf[col].to_numpy(dtype="float64")
        return a
    P = np.abs(piv("prc"))
    H, L = np.abs(piv("askhi")), np.abs(piv("bidlo"))
    H, L = np.where(H > 0, H, P), np.where(L > 0, L, P)
    FP = pd.DataFrame(np.where(piv("cfacpr") > 0, piv("cfacpr"), np.nan)).ffill().to_numpy()
    FS = pd.DataFrame(np.where(piv("cfacshr") > 0, piv("cfacshr"), np.nan)).ffill().to_numpy()
    V = piv("vol")
    Pa, Ha, La, Va = P / FP, H / FP, L / FP, V * FS
    prev = np.vstack([np.full((1, len(perms)), np.nan), Pa[:-1]])
    TR = np.fmax(np.fmax(Ha - La, np.abs(Ha - prev)), np.abs(La - prev))
    ATR = pd.DataFrame(TR).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean().to_numpy()
    sh = lambda a: np.vstack([np.full((1, a.shape[1]), np.nan), a[:-1]])  # noqa: E731  yesterday's value
    atr_raw = sh(ATR) * FP                                        # through yesterday, in today's share basis
    vol14 = pd.DataFrame(sh(Va)).rolling(14, min_periods=14).mean().to_numpy() / FS
    pc_raw = sh(Pa) * FP
    with np.errstate(invalid="ignore"):
        ok = (pc_raw > 4) & (vol14 >= 1e6) & (atr_raw > 0.5)
    r, c = np.nonzero(ok)
    cand = pd.DataFrame({"date": days[r], "permno": perms[c], "atr": atr_raw[r, c], "vol14": vol14[r, c],
                         "prior_close": pc_raw[r, c]})
    m = _names_symbols(cand)[["date", "permno", "symbol", "atr", "vol14", "prior_close"]]
    m.to_parquet(p, index=False)
    return m


def tickers_by_day(cand):
    """Symbol for every (permno, day) needed: candidates' days plus their 14 prior sessions."""
    days = trading_days()
    c = cand[(cand["date"] >= EV0) & (cand["date"] <= EV1)]
    di = days.get_indexer(c["date"])
    perm = c["permno"].to_numpy()
    parts = []
    for k in range(LOOK + 1):
        ok = di - k >= 0
        parts.append(pd.DataFrame({"date": days[(di - k)[ok]], "permno": perm[ok]}))
    need = pd.concat(parts).drop_duplicates()
    need = need[need["date"] >= ALPACA_FIRST]
    return _names_symbols(need)[["date", "permno", "symbol"]].sort_values(["date", "symbol"])


# ------------------------------------------------------------------ Alpaca
class Alpaca:
    def __init__(self):
        import requests
        env = os.path.expanduser("~/trading/alpaca.env")
        if not os.path.exists(env):
            raise SystemExit("Missing ~/trading/alpaca.env (APCA_API_KEY_ID=..., APCA_API_SECRET_KEY=...). See the top of this file.")
        kv = dict(line.strip().split("=", 1) for line in open(env) if "=" in line and not line.strip().startswith("#"))
        self.h = {"APCA-API-KEY-ID": kv["APCA_API_KEY_ID"].strip().strip('"'),
                  "APCA-API-SECRET-KEY": kv["APCA_API_SECRET_KEY"].strip().strip('"')}
        self.s = requests.Session()
        self.t = deque()
        self.n = 0
        self.bad = set()

    def _wait(self):
        while len(self.t) >= MAXPM and time.time() - self.t[0] < 60:
            time.sleep(0.2)
            while self.t and time.time() - self.t[0] >= 60:
                self.t.popleft()
        self.t.append(time.time())

    def bars(self, symbols, day, t0, t1):
        """1-minute bars for symbols on day between t0 and t1 (inclusive minute starts, ET)."""
        out = []
        syms = [s for s in symbols if s not in self.bad]
        for i in range(0, len(syms), BATCH):
            out += self._batch(syms[i:i + BATCH], day, t0, t1)
        return out

    def _batch(self, syms, day, t0, t1):
        if not syms:
            return []
        a = dt.datetime.combine(day, t0, ET).isoformat()
        b = dt.datetime.combine(day, t1, ET).isoformat()
        prm = {"symbols": ",".join(syms), "timeframe": "1Min", "start": a, "end": b, "limit": 10000,
               "adjustment": "raw", "feed": "sip", "asof": day.isoformat(), "sort": "asc"}
        rows, tok, tries = [], None, 0
        while True:
            if tok:
                prm["page_token"] = tok
            self._wait()
            try:
                r = self.s.get(URL, headers=self.h, params=prm, timeout=60)
            except Exception as exc:  # noqa: BLE001
                tries += 1
                if tries > 5:
                    raise
                log(f"network retry ({type(exc).__name__})")
                time.sleep(10 * tries)
                continue
            self.n += 1
            if r.status_code == 200:
                js = r.json()
                for sym, bl in (js.get("bars") or {}).items():
                    for x in bl:
                        rows.append((sym, x["t"], x["o"], x["h"], x["l"], x["c"], x["v"]))
                tok = js.get("next_page_token")
                if not tok:
                    return rows
                continue
            if r.status_code in (401, 403):
                raise SystemExit(f"Alpaca refused the keys ({r.status_code}: {r.text[:200]}). Check ~/trading/alpaca.env.")
            if r.status_code == 429 or r.status_code >= 500:
                tries += 1
                if tries > 8:
                    raise SystemExit(f"Alpaca kept failing ({r.status_code}). Re-run later; finished months are kept.")
                time.sleep(15 * tries)
                continue
            if r.status_code in (400, 422) and len(syms) > 1:      # a bad symbol: split the batch to find it
                h = len(syms) // 2
                return rows + self._batch(syms[:h], day, t0, t1) + self._batch(syms[h:], day, t0, t1)
            if r.status_code in (400, 422):
                self.bad.add(syms[0])
                return rows
            raise SystemExit(f"Unexpected Alpaca reply {r.status_code}: {r.text[:300]}. Tell Claude this line.")


def frame(rows, sym2perm, day):
    if not rows:
        return pd.DataFrame(columns=["date", "permno", "symbol", "m", "o", "h", "l", "c", "v"])
    f = pd.DataFrame(rows, columns=["symbol", "t", "o", "h", "l", "c", "v"])
    ts = pd.to_datetime(f["t"], utc=True).dt.tz_convert(ET)
    f["m"] = ((ts.dt.hour * 60 + ts.dt.minute) - 570).astype("int16")      # minutes after 09:30
    f["date"] = pd.Timestamp(day)
    f["permno"] = f["symbol"].map(sym2perm)
    for c in ("o", "h", "l", "c"):
        f[c] = f[c].astype("float32")
    f["v"] = f["v"].astype("float64")
    return f[["date", "permno", "symbol", "m", "o", "h", "l", "c", "v"]]


def select(ev, OD):
    """B. relative volume and selection (prereg rules)."""
    o5 = pd.concat([pd.read_parquet(os.path.join(OD, f)) for f in sorted(os.listdir(OD)) if f.startswith("open5_")])
    o5 = o5[o5["m"].between(0, 4)].dropna(subset=["permno"])
    o5["permno"] = o5["permno"].astype(int)
    o5 = o5.sort_values(["date", "permno", "m"])
    g = o5.groupby(["date", "permno"])
    day5 = pd.DataFrame({"o": g["o"].first(), "h": g["h"].max(), "l": g["l"].min(), "c": g["c"].last(),
                         "v5": g["v"].sum()}).reset_index()
    alld = trading_days()
    pos = {d: i for i, d in enumerate(alld)}
    day5["i"] = day5["date"].map(pos)
    V = day5.pivot(index="i", columns="permno", values="v5")
    V = V.reindex(range(int(V.index.min()), int(V.index.max()) + 1))
    avg = V.shift(1).rolling(LOOK, min_periods=LOOK).mean()                  # all 14 prior sessions needed
    day5["avg14"] = avg.stack().reindex(pd.MultiIndex.from_frame(day5[["i", "permno"]])).to_numpy()
    c = ev.merge(day5, on=["date", "permno"], how="left")
    cov = c.assign(y=c["date"].dt.year).groupby("y").agg(cands=("permno", "size"), with_bars=("v5", lambda s: int(s.notna().sum())),
                                                         with_rv=("avg14", lambda s: int(s.notna().sum())))
    log("coverage by year:\n" + cov.to_string())
    cov.to_json(os.path.join(D, "coverage.json"))
    c = c[c["v5"].notna() & c["avg14"].notna() & (c["avg14"] > 0) & (c["c"] > 5)].copy()
    c["rv"] = c["v5"] / c["avg14"]
    c["dir"] = np.where(c["c"].round(2) > c["o"].round(2), 1, np.where(c["c"].round(2) < c["o"].round(2), -1, 0))
    out = []
    for day, gd in c.groupby("date"):
        gd = gd.sort_values(["rv", "permno"], ascending=[False, True])
        top = gd[gd["rv"] >= 1.0].head(TOP)
        rest = gd[~gd["permno"].isin(top["permno"])]
        rng = np.random.default_rng([28, int(day.strftime("%Y%m%d"))])
        rnd = rest.iloc[np.sort(rng.choice(len(rest), size=min(NRAND, len(rest)), replace=False))] if len(rest) else rest
        out += [top.assign(group="top", rank=np.arange(1, len(top) + 1)), rnd.assign(group="rand", rank=0)]
    sel = pd.concat(out, ignore_index=True)[["date", "permno", "symbol", "group", "rank", "rv", "o", "h", "l", "c",
                                             "dir", "atr", "vol14", "prior_close"]]
    log(f"B: selection {len(sel):,} rows ({(sel['group'] == 'top').sum():,} top, {(sel['group'] == 'rand').sum():,} random)")
    return sel


# ------------------------------------------------------------------ main
cand = universe()
need = tickers_by_day(cand)
ev = cand[(cand["date"] >= EV0) & (cand["date"] <= EV1)]
log(f"{MODE}: candidates {len(ev):,} stock-days on {ev['date'].nunique():,} days "
    f"(median {int(ev.groupby('date').size().median())} a day); opening-bar requests {len(need):,} stock-days")
if DRY:
    print(ev.groupby(ev["date"].dt.year).size().to_string())
    raise SystemExit(0)
api = Alpaca()
OD = os.path.join(D, "alpaca")
os.makedirs(OD, exist_ok=True)

# A. opening bars by month
need["ym"] = need["date"].dt.strftime("%Y%m")
for ym, g in need.groupby("ym"):
    fp = os.path.join(OD, f"open5_{ym}.parquet")
    if os.path.exists(fp):
        continue
    t0 = time.time()
    parts = []
    for day, gd in g.groupby("date"):
        s2p = dict(zip(gd["symbol"], gd["permno"]))
        parts.append(frame(api.bars(list(s2p), day.date(), dt.time(9, 30), dt.time(9, 34)), s2p, day))
    f = pd.concat(parts, ignore_index=True)
    f.to_parquet(fp, index=False)
    log(f"A {ym}: {g['date'].nunique()} days, {len(g):,} stock-days, {f[['date', 'permno']].drop_duplicates().shape[0]:,} "
        f"with bars, {time.time() - t0:.0f}s, requests so far {api.n:,}, bad symbols {len(api.bad)}")

# B. relative volume and selection
sp = os.path.join(D, "selection.parquet")
if not os.path.exists(sp):
    select(ev, OD).to_parquet(sp, index=False)
sel = pd.read_parquet(sp)

# C. full-day bars for the selection (doji days need none)
sel = sel[sel["dir"] != 0].copy()
sel["ym"] = sel["date"].dt.strftime("%Y%m")
for ym, g in sel.groupby("ym"):
    fp = os.path.join(OD, f"bars_{ym}.parquet")
    if os.path.exists(fp):
        continue
    t0 = time.time()
    parts = []
    for day, gd in g.groupby("date"):
        s2p = dict(zip(gd["symbol"], gd["permno"]))
        parts.append(frame(api.bars(list(s2p), day.date(), dt.time(9, 35), dt.time(15, 55)), s2p, day))
    f = pd.concat(parts, ignore_index=True)
    f.to_parquet(fp, index=False)
    log(f"C {ym}: {g['date'].nunique()} days, {len(f):,} bars, {time.time() - t0:.0f}s, requests so far {api.n:,}")
json.dump(sorted(api.bad), open(os.path.join(D, "bad_symbols.json"), "w"))
log("DONE. Tell Claude the T28 Alpaca pull finished.")
