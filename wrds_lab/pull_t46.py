"""Pull real QLD (ProShares Ultra QQQ, 2x Nasdaq-100) daily returns, 2003-2025, for T46.
  qld.parquet  date, ret   (CRSP dsf, then dsf_v2 where the old table ends)

Pre-registration: TradingVault/Research/2026-11-12-t46-prereg.md
Run yourself in Terminal (under a minute):
    python3 ~/trading/deltadesk/wrds_lab/pull_t46.py      # -> ~/trading/data/t46/qld.parquet
Writes only to its own folder.
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t46")
START, END = "2003-01-01", "2025-12-31"
os.makedirs(OUT, exist_ok=True)


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


def q(db, sql, dates=None):  # no percent signs in SQL: the driver reads them as placeholders
    for attempt in range(3):
        try:
            return db.raw_sql(sql, date_cols=dates or [])
        except Exception as exc:  # noqa: BLE001
            log(f"retry ({type(exc).__name__}): {str(exc)[:160]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("query failed 3 times; re-run the script")


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
crsp_tables = set(db.list_tables(library="crsp"))
nm = q(db, "select permno, ticker, shrcd, namedt, nameenddt from crsp.stocknames where ticker = 'QLD'", ["namedt", "nameenddt"])
log("QLD name rows: " + "; ".join(" ".join(str(x)[:10] for x in row) for row in nm.values.tolist()))
nm = nm[nm["shrcd"].isin([73, 74])]
if nm.empty:
    raise SystemExit("QLD (shrcd 73/74) not found in crsp.stocknames. Tell Claude.")
p = int(nm.sort_values("namedt")["permno"].iloc[-1])
log(f"QLD permno {p}")
old = q(db, f"select date, ret from crsp.dsf where permno = {p} and date between '{START}' and '{END}'", ["date"])
log(f"old dsf rows {len(old)}, {old['date'].min() if len(old) else None}..{old['date'].max() if len(old) else None}")
parts = [old]
if "dsf_v2" in crsp_tables and (old.empty or old["date"].max() < pd.Timestamp(END) - pd.Timedelta(days=10)):
    last = old["date"].max() if len(old) else pd.Timestamp(START)
    v2 = q(db, f"select dlycaldt as date, dlyret as ret from crsp.dsf_v2 where permno = {p} "
               f"and dlycaldt > '{last:%Y-%m-%d}' and dlycaldt <= '{END}'", ["date"])
    log(f"dsf_v2 rows {len(v2)}, last {v2['date'].max() if len(v2) else None}")
    parts.append(v2)
db.close()
out = pd.concat(parts, ignore_index=True).drop_duplicates("date").sort_values("date")
out.to_parquet(os.path.join(OUT, "qld.parquet"), index=False)
log(f"qld rows {len(out)}, {out['date'].min():%Y-%m-%d}..{out['date'].max():%Y-%m-%d}, missing returns {int(out['ret'].isna().sum())}")
log("DONE. Tell Claude the T46 pull finished.")
