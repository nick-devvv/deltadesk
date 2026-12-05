"""Pull CRSP data for T28 (stocks in play, 5-minute opening-range breakout): the survivorship-free universe.

Pre-registration: TradingVault/Research/2026-11-11-t27-t29-prereg.md (run only after Nick approves it).
Run yourself in Terminal (resumable; roughly 10-20 minutes):
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t28_crsp.py            # research: 2015-07 .. 2021
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t28_crsp.py sealed     # ONLY after a research pass
Writes ~/trading/data/t28[_sealed]/:
  names.parquet  permno, namedt, nameenddt, ticker, shrcls, shrcd, exchcd  (US common stocks, NYSE/AMEX/Nasdaq)
  dsf.parquet    permno, date, openprc, prc, askhi, bidlo, vol, cfacpr, cfacshr
"""
import datetime as dt
import os
import sys
import time

import pandas as pd
import wrds

SEALED = len(sys.argv) > 1 and sys.argv[1] == "sealed"
OUT = os.path.expanduser("~/trading/data/t28_sealed" if SEALED else "~/trading/data/t28")
START, END = ("2021-07-01", "2025-12-31") if SEALED else ("2015-07-01", "2021-12-31")
os.makedirs(os.path.join(OUT, "dsf_parts"), exist_ok=True)


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


def q(db, sql, dates=None):
    for attempt in range(3):
        try:
            return db.raw_sql(sql, date_cols=dates or [])
        except Exception as exc:  # noqa: BLE001
            log(f"retry ({type(exc).__name__}): {str(exc)[:160]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("query failed 3 times; re-run the script (finished parts are kept)")


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
np_ = os.path.join(OUT, "names.parquet")
if not os.path.exists(np_):
    names = q(db, f"select permno, namedt, nameenddt, ticker, shrcls, shrcd, exchcd from crsp.stocknames "
                  f"where nameenddt >= '{START}' and namedt <= '{END}' and shrcd in (10, 11) and exchcd in (1, 2, 3)",
              ["namedt", "nameenddt"])
    names.to_parquet(np_, index=False)
    log(f"names: {len(names):,} spells, {names['permno'].nunique():,} permnos")
names = pd.read_parquet(np_)
permnos = sorted(names["permno"].astype(int).unique())
crsp = set(db.list_tables(library="crsp"))
CH = 200
for i in range(0, len(permnos), CH):
    pp = os.path.join(OUT, "dsf_parts", f"part_{i // CH:04d}.parquet")
    if os.path.exists(pp):
        continue
    ids = ",".join(map(str, permnos[i:i + CH]))
    old = q(db, f"select permno, date, openprc, prc, askhi, bidlo, vol, cfacpr, cfacshr from crsp.dsf "
                f"where permno in ({ids}) and date between '{START}' and '{END}'", ["date"])
    if SEALED and "dsf_v2" in crsp:                       # the old table ends 2024-12-31
        last = old["date"].max() if len(old) else pd.Timestamp(START) - pd.Timedelta(days=1)
        v2 = q(db, f"select permno, dlycaldt as date, dlyopen as openprc, dlyprc as prc, dlyhigh as askhi, "
                   f"dlylow as bidlo, dlyvol as vol, dlycumfacpr as cfacpr, dlycumfacshr as cfacshr from crsp.dsf_v2 "
                   f"where permno in ({ids}) and dlycaldt > '{last:%Y-%m-%d}' and dlycaldt <= '{END}'", ["date"])
        old = pd.concat([old, v2], ignore_index=True)
    old.to_parquet(pp, index=False)
    log(f"dsf {min(i + CH, len(permnos))}/{len(permnos)} permnos ({len(old):,} rows)")
parts = [pd.read_parquet(os.path.join(OUT, "dsf_parts", f)) for f in sorted(os.listdir(os.path.join(OUT, "dsf_parts")))]
dsf = pd.concat(parts, ignore_index=True)
dsf.to_parquet(os.path.join(OUT, "dsf.parquet"), index=False)
log(f"dsf: {len(dsf):,} rows, {dsf['date'].min():%Y-%m-%d} .. {dsf['date'].max():%Y-%m-%d}")
db.close()
log("DONE. Tell Claude the T28 CRSP pull finished.")
