"""Pull CRSP SIC codes for T19b (pairs within the same Fama-French 12 industry).

Pre-registration: TradingVault/Research/2026-11-11-t18-t19-prereg.md (approved by Nick 2026-11-11).
Run yourself in Terminal (seconds):
    python3 ~/trading/deltadesk/wrds_lab/pull_t19.py      # -> ~/trading/data/t19/sic.parquet
Codes only (no prices or returns), for every S&P 500 permno in t56 and t6_sealed, 1995-2025.
"""
import datetime as dt
import os

import pandas as pd
import wrds

DATA = os.path.expanduser("~/trading/data")
OUT = os.path.join(DATA, "t19")
os.makedirs(OUT, exist_ok=True)


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


ids = set()
for sub in ("t56", "t6_sealed"):
    p = os.path.join(DATA, sub, "sp500.parquet")
    if os.path.exists(p):
        ids |= set(pd.read_parquet(p)["permno"].astype(int))
if not ids:
    raise SystemExit("No sp500.parquet found under ~/trading/data/t56 or t6_sealed. Tell Claude.")
log(f"{len(ids)} S&P 500 permnos")

db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
df = db.raw_sql("select permno, namedt, nameenddt, siccd, shrcd from crsp.stocknames where permno in (%s)"
                % ",".join(map(str, sorted(ids))), date_cols=["namedt", "nameenddt"])
db.close()
df.to_parquet(os.path.join(OUT, "sic.parquet"), index=False)
log(f"{len(df)} rows for {df['permno'].nunique()} permnos; missing SIC rows: {int(df['siccd'].isna().sum())}")
log("DONE. Tell Claude the T19 pull finished.")
