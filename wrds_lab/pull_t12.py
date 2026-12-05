"""Pull SPY snapshots for T12 (the noise band on SPY shares) from WRDS TAQ millisecond.

Pre-registration: TradingVault/Research/2026-11-10-t12-prereg.md (run only after Nick approves).
Per trading day, from taqm_YYYY:
  complete_nbbo_YYYYMMDD: first valid quote at/after 09:30:00 (open); at each check 10:00 .. 15:30 the prevailing quote
    (last at/before the check, signal) and the first quote at/after check + 1 s (fill); the prevailing quote at 15:59:59
    (close exit). Snapshot times are saved (column *_s, seconds after midnight).
  ctm_YYYYMMDD: SPY regular trades (tr_corr 00): sum(price*size) and sum(size) per 30-minute bucket from 09:30 (VWAP).
Run yourself in Terminal (keeps the Mac awake; resumable):
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t12.py            # research 2003-2021 -> ~/trading/data/t12
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t12.py sealed     # ONLY after a research pass -> t12_sealed
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t12.py fresh      # T27: 2026 to date -> t12_fresh (pull_t27.py runs it)
    T12_SYMBOL=QQQ caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t12.py   # T13 (QQQ) -> ~/trading/data/t13
"""
import datetime as dt
import os
import re
import sys
import time

import pandas as pd
import wrds

SEALED = len(sys.argv) > 1 and sys.argv[1] == "sealed"
FRESH = len(sys.argv) > 1 and sys.argv[1] == "fresh"   # T27: unseen 2026 days (TradingVault 2026-11-11-t27-t29-prereg)
SYMBOL = os.environ.get("T12_SYMBOL", "SPY")          # T13: T12_SYMBOL=QQQ (QQQ traded as QQQQ 2004-12 .. 2011-03)
TEST = {"SPY": "t12", "QQQ": "t13"}[SYMBOL]
ROOTS = {"SPY": "('SPY')", "QQQ": "('QQQ', 'QQQQ')"}[SYMBOL]
OUT = os.path.expanduser(f"~/trading/data/{TEST}_sealed" if SEALED else f"~/trading/data/{TEST}_fresh" if FRESH
                         else f"~/trading/data/{TEST}")
YEARS = range(2022, 2026) if SEALED else range(2026, 2027) if FRESH else range(2003, 2022)
os.makedirs(OUT, exist_ok=True)
OPEN, CLOSE = 34200, 57599                      # 09:30:00 and 15:59:59, seconds after midnight
CHECKS = [36000 + 1800 * k for k in range(12)]  # 10:00, 10:30, ..., 15:30


def hms(s):
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
qc = set(db.describe_table("taqm_2015", "complete_nbbo_20150102")["name"].str.lower())
tc = set(db.describe_table("taqm_2015", "ctm_20150102")["name"].str.lower())
BID = "best_bid" if "best_bid" in qc else "bid"
ASK = "best_ask" if "best_ask" in qc else "ask"
for need, cols, tab in (("time_m", qc, "complete_nbbo"), ("sym_root", qc, "complete_nbbo"), (BID, qc, "complete_nbbo"),
                        ("price", tc, "ctm"), ("size", tc, "ctm"), ("time_m", tc, "ctm")):
    if need not in cols:
        raise SystemExit(f"column {need} not found in {tab}; tell Claude: {sorted(cols)}")
QSUF = " and (sym_suffix is null or sym_suffix = '')" if "sym_suffix" in qc else ""
TSUF = " and (sym_suffix is null or sym_suffix = '')" if "sym_suffix" in tc else ""
TCORR = " and tr_corr = '00'" if "tr_corr" in tc else ""
log(f"{SYMBOL} -> {OUT}; columns ok: nbbo {BID}/{ASK}; trades price/size{' + tr_corr' if TCORR else ''}")

# tags: open = first in [09:30:00, 09:31:00); pre_k = last in [check-60, check]; post_k = first in [check+1, check+60];
# close = last in [15:58:59, 15:59:59]. A tag whose 60-second window is empty (quiet minutes, mostly 2003-2007) is
# fetched again from a wider window (pre/close: back to the previous check; post/open: 5 minutes), so every snapshot is
# the prevailing quote at that moment. Snapshot times are saved (*_s, seconds after midnight).
# (v2 2026-11-10: v1 left those tags empty.)
cases = [f"when s >= {OPEN} and s < {OPEN + 60} then 'open'"]
wins = [f"(time_m >= '{hms(OPEN)}' and time_m < '{hms(OPEN + 60)}')"]
WIDE = {"open": (OPEN, OPEN + 300, 1), "close": (CHECKS[-1], CLOSE, -1)}
for k, c in enumerate(CHECKS):
    cases += [f"when s >= {c - 60} and s <= {c} then 'pre_{k}'", f"when s >= {c + 1} and s <= {c + 60} then 'post_{k}'"]
    wins.append(f"(time_m >= '{hms(c - 60)}' and time_m <= '{hms(c + 60)}')")
    WIDE[f"pre_{k}"] = ((CHECKS[k - 1] if k else OPEN), c, -1)
    WIDE[f"post_{k}"] = (c + 1, c + 300, 1)
cases.append(f"when s >= {CLOSE - 60} and s <= {CLOSE} then 'close'")
wins.append(f"(time_m >= '{hms(CLOSE - 60)}' and time_m <= '{hms(CLOSE)}')")
CASE = "case " + " ".join(cases) + " end"
WIN = " or ".join(wins)


def nbbo_sql(lib, tab):
    return (f"select tag, bid, ask, s from (select tag, bid, ask, s, row_number() over (partition by tag order by "
            f"case when left(tag, 3) = 'pre' or tag = 'close' then -s else s end) rn from (select {CASE} as tag, s, bid, ask from "
            f"(select extract(epoch from time_m) as s, {BID} as bid, {ASK} as ask from {lib}.{tab} where sym_root in {ROOTS}{QSUF} "
            f"and {BID} > 0 and {ASK} > {BID} and ({WIN})) q) l where tag is not null) z where rn = 1")


def wide_sql(lib, tab, tag):
    lo, hi, d = WIDE[tag]
    return (f"select bid, ask, s from (select extract(epoch from time_m) as s, {BID} as bid, {ASK} as ask from {lib}.{tab} "
            f"where sym_root in {ROOTS}{QSUF} and {BID} > 0 and {ASK} > {BID} and time_m >= '{hms(lo)}' and time_m <= '{hms(hi)}') x "
            f"order by s {'desc' if d < 0 else 'asc'} limit 1")


def trade_sql(lib, tab):
    return (f"select floor((extract(epoch from time_m) - {OPEN}) / 1800)::int as b, sum(price * size) as pv, sum(size) as v "
            f"from {lib}.{tab} where sym_root in {ROOTS}{TSUF}{TCORR} and price > 0 and size > 0 "
            f"and time_m >= '09:30:00' and time_m < '16:00:00' group by 1")


def run(sql):
    for attempt in range(3):
        try:
            return db.raw_sql(sql)
        except Exception as exc:  # noqa: BLE001
            log(f"retry: {type(exc).__name__}: {str(exc)[:120]}")
            if isinstance(exc, (TypeError, ValueError)):
                raise SystemExit("query error (not a network problem): tell Claude this line")
            time.sleep(5)
    return None


for y in YEARS:
    out = os.path.join(OUT, f"day_{y}.parquet")
    part = os.path.join(OUT, f"partial_{y}.parquet")
    if os.path.exists(out):
        chk = pd.read_parquet(out)
        if "pre_0_s" in chk and chk["open_bid"].notna().mean() > 0.95:
            continue                                    # complete year
        part = out                                      # an incomplete year (e.g. from the first, broken run): redo its gaps
    lib = f"taqm_{y}"
    try:
        tabs = set(db.list_tables(library=lib))
    except Exception as exc:  # noqa: BLE001
        log(f"{lib}: cannot list tables ({type(exc).__name__}); skipped")
        continue
    days = sorted(t[-8:] for t in tabs if re.fullmatch(r"complete_nbbo_\d{8}", t))
    have = pd.read_parquet(part) if os.path.exists(part) else pd.DataFrame()
    if len(have):                                   # keep only complete days (a failed quote query is fetched again)
        have = have[have.get("pre_0_s", pd.Series(index=have.index, dtype=float)).notna()
                    & have.get("v_0", pd.Series(index=have.index, dtype=float)).notna()]
    done = set(have["date"].astype(str)) if len(have) else set()
    rows = have.to_dict("records") if len(have) else []
    log(f"{y}: {len(days)} days, {len(done)} already done")
    t0, n_new = time.time(), 0
    for d in days:
        day = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        if day in done:
            continue
        tq = time.time()
        rec = {"date": day}
        q = run(nbbo_sql(lib, f"complete_nbbo_{d}"))
        if q is not None:
            for r in q.itertuples():
                rec[f"{r.tag}_bid"], rec[f"{r.tag}_ask"], rec[f"{r.tag}_s"] = float(r.bid), float(r.ask), float(r.s)
            for tag in WIDE:                            # empty 60-second window: take the prevailing quote from a wider one
                if f"{tag}_bid" not in rec:
                    w = run(wide_sql(lib, f"complete_nbbo_{d}", tag))
                    if w is not None and len(w):
                        rec[f"{tag}_bid"], rec[f"{tag}_ask"], rec[f"{tag}_s"] = float(w["bid"].iloc[0]), float(w["ask"].iloc[0]), float(w["s"].iloc[0])
                        rec["n_wide"] = rec.get("n_wide", 0) + 1
        if f"ctm_{d}" in tabs:
            tr = run(trade_sql(lib, f"ctm_{d}"))
            if tr is not None:
                for r in tr.itertuples():
                    if 0 <= int(r.b) <= 12:
                        rec[f"pv_{int(r.b)}"], rec[f"v_{int(r.b)}"] = float(r.pv), float(r.v)
        rows.append(rec)
        n_new += 1
        if n_new <= 3:
            log(f"{day}: {time.time() - tq:.1f}s, open {rec.get('open_bid')}/{rec.get('open_ask')}, "
                f"10:00 {rec.get('pre_0_bid')}/{rec.get('pre_0_ask')}, VWAP 09:30-10:00 "
                f"{rec['pv_0'] / rec['v_0']:.2f}" if rec.get("v_0") else f"{day}: {time.time() - tq:.1f}s, fields {len(rec)}")
        if n_new % 25 == 0:
            pd.DataFrame(rows).to_parquet(part, index=False)
        if n_new % 50 == 0:
            log(f"{y}: {len(done) + n_new}/{len(days)} days ({(time.time() - t0) / n_new:.1f}s/day)")
    pd.DataFrame(rows).to_parquet(out, index=False)
    log(f"{y}: saved {len(rows)} days")
db.close()
log("DONE. Tell Claude the T12 pull finished.")
