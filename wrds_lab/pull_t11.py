"""Pull SPY NBBO snapshots for T11 (intraday momentum), 2003-09-10 .. 2021-12-31, from WRDS TAQ millisecond.

Pre-registration: TradingVault/Research/2026-11-10-t9-t11-prereg.md (approved by Nick 2026-11-10).
Per trading day: the last valid SPY NBBO (bid > 0, ask > bid) at or before 10:00:00, 15:30:00 and 15:59:59 ET.
Source tables: taqm_YYYY.complete_nbbo_YYYYMMDD (one table per day).

Run yourself in Terminal (keeps the Mac awake; about 1-3 hours; safe to stop and re-run, it resumes):
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t11.py
Output: ~/trading/data/t11/nbbo_YYYY.parquet (a few KB per year).
"""
import datetime as dt
import os
import re
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t11")
os.makedirs(OUT, exist_ok=True)
YEARS = range(2003, 2022)
TARGETS = {"t1000": "10:00:00", "t1530": "15:30:00", "t1559": "15:59:59"}
WINDOWS = (("09:59:00", "10:00:00"), ("15:29:00", "15:30:00"), ("15:58:59", "15:59:59"))


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])

# one-time column check (names differ across TAQ vintages)
probe = db.describe_table("taqm_2015", "complete_nbbo_20150102")
cols = set(probe["name"].str.lower())
BID = "best_bid" if "best_bid" in cols else "bid"
ASK = "best_ask" if "best_ask" in cols else "ask"
log(f"complete_nbbo columns: using {BID}/{ASK}, time_m, sym_root, sym_suffix")
for need in ("time_m", "sym_root", BID, ASK):
    if need not in cols:
        raise SystemExit(f"column {need} not found in complete_nbbo; tell Claude: {sorted(cols)}")
has_suffix = "sym_suffix" in cols


def snap(rows, target):
    t = pd.Timestamp(f"2000-01-01 {target}").time()
    r = rows[(rows["time_m"] <= t) & (rows["bid"] > 0) & (rows["ask"] > rows["bid"])]
    if not len(r):
        return None, None, None
    x = r.iloc[-1]
    return float(x["bid"]), float(x["ask"]), str(x["time_m"])


for y in YEARS:
    out = os.path.join(OUT, f"nbbo_{y}.parquet")
    part = os.path.join(OUT, f"partial_{y}.parquet")
    if os.path.exists(out):
        continue
    lib = f"taqm_{y}"
    try:
        tabs = db.list_tables(library=lib)
    except Exception as exc:  # noqa: BLE001
        log(f"{lib}: cannot list tables ({type(exc).__name__}); skipped")
        continue
    days = sorted(t for t in tabs if re.fullmatch(r"complete_nbbo_\d{8}", t))
    have = pd.read_parquet(part) if os.path.exists(part) else pd.DataFrame()
    done = set(have["date"].astype(str)) if len(have) else set()
    rows_out = have.to_dict("records") if len(have) else []
    log(f"{y}: {len(days)} days, {len(done)} already done")
    t0 = time.time()
    for k, tab in enumerate(days):
        d = tab[-8:]
        day = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        if day in done:
            continue
        win = " or ".join(f"(time_m >= '{a}' and time_m <= '{b}')" for a, b in WINDOWS)
        suf = " and (sym_suffix is null or sym_suffix = '')" if has_suffix else ""
        sql = (f"select time_m, {BID} as bid, {ASK} as ask from {lib}.{tab} "
               f"where sym_root = 'SPY'{suf} and ({win}) order by time_m")
        tq = time.time()
        for attempt in range(3):
            try:
                q = db.raw_sql(sql)
                break
            except Exception as exc:  # noqa: BLE001
                log(f"retry {tab}: {type(exc).__name__}")
                time.sleep(5)
                if attempt == 2:
                    q = None
        rec = {"date": day}
        if q is not None and len(q):
            q["time_m"] = pd.to_datetime(q["time_m"].astype(str), format="mixed").dt.time
            for name, target in TARGETS.items():
                b, a, ts = snap(q, target)
                rec.update({f"{name}_bid": b, f"{name}_ask": a, f"{name}_t": ts})
        rows_out.append(rec)
        if len(rows_out) <= 3:
            log(f"{day}: {time.time() - tq:.1f}s, 10:00 bid/ask {rec.get('t1000_bid')}/{rec.get('t1000_ask')}")
        if len(rows_out) % 25 == 0:
            pd.DataFrame(rows_out).to_parquet(part, index=False)
        if (k + 1) % 50 == 0:
            el = time.time() - t0
            log(f"{y}: {k + 1}/{len(days)} days ({el / max(1, k + 1 - len(done)):.1f}s/day)")
    pd.DataFrame(rows_out).to_parquet(out, index=False)
    log(f"{y}: saved {len(rows_out)} days")
db.close()
log("DONE. Tell Claude the T11 pull finished.")
