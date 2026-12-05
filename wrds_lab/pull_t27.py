"""Pull data for T27 (the noise band at the paper's size) on UNSEEN 2026 days.

Pre-registration: TradingVault/Research/2026-11-11-t27-t29-prereg.md (run only after Nick approves it).
Run yourself in Terminal (keeps the Mac awake; resumable; roughly 10-20 minutes):
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t27.py
1. SPY daily close and total return from 2025-10-01 to date -> ~/trading/data/t12_fresh/spy_daily.parquet
   (CRSP dsf_v2 if it covers 2026, else Compustat comp.secd; the file says which in column 'source').
2. SPY TAQ snapshots for 2026 (the same pull as T12) -> ~/trading/data/t12_fresh/day_2026.parquet
"""
import datetime as dt
import os
import runpy
import sys
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t12_fresh")
os.makedirs(OUT, exist_ok=True)
START = "2025-10-01"


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


def q(db, sql, dates=None):
    for attempt in range(3):
        try:
            return db.raw_sql(sql, date_cols=dates or [])
        except Exception as exc:  # noqa: BLE001
            log(f"retry ({type(exc).__name__}): {str(exc)[:120]}")
            time.sleep(5 * (attempt + 1))
    return None


path = os.path.join(OUT, "spy_daily.parquet")
if not os.path.exists(path):
    db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
    df = None
    crsp = set(db.list_tables(library="crsp"))
    if "dsf_v2" in crsp:
        v2 = q(db, f"select permno, dlycaldt as date, dlyprc as prc, dlyret as ret from crsp.dsf_v2 "
                   f"where permno = 84398 and dlycaldt >= '{START}' order by dlycaldt", ["date"])
        if v2 is not None and len(v2):
            log(f"CRSP dsf_v2 SPY: {len(v2)} days, last {v2['date'].max():%Y-%m-%d}")
            if v2["date"].max() >= pd.Timestamp("2026-06-30"):
                df = v2.assign(source="crsp.dsf_v2")
    if df is None:
        log("CRSP does not cover 2026 yet; using Compustat comp.secd")
        cs = q(db, f"select datadate as date, prccd, ajexdi, trfd from comp.secd where tic = 'SPY' "
                   f"and datadate >= '{START}' order by datadate", ["date"])
        if cs is None or cs.empty:
            raise SystemExit("No 2026 SPY daily data in CRSP or Compustat: tell Claude this line")
        cs = cs.drop_duplicates("date").sort_values("date")
        tr = cs["prccd"] / cs["ajexdi"] * cs["trfd"].fillna(1.0)
        df = pd.DataFrame({"permno": 84398, "date": cs["date"], "prc": cs["prccd"], "ret": tr.pct_change(),
                           "source": "comp.secd"})
        log(f"Compustat SPY: {len(df)} days, last {df['date'].max():%Y-%m-%d}")
    df.to_parquet(path, index=False)
    db.close()
else:
    log("spy_daily.parquet already saved")

log("Now the 2026 TAQ snapshots (same pull as T12)...")
sys.argv = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "pull_t12.py"), "fresh"]
runpy.run_path(sys.argv[0], run_name="__main__")
log("DONE. Tell Claude the T27 pull finished.")
