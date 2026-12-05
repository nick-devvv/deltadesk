"""Pull Cboe VIX and VIX3M (VXV) daily closes for T16 (VIX term-structure filter on SPY).

Pre-registration: TradingVault/Research/2026-11-11-t14-t16-prereg.md (approved by Nick 2026-11-11).
Run yourself in Terminal (seconds):
    python3 ~/trading/deltadesk/wrds_lab/pull_t16.py            # research 2007-12-01 .. 2021-12-31 -> ~/trading/data/t16
    python3 ~/trading/deltadesk/wrds_lab/pull_t16.py sealed     # ONLY after a research pass: 2021-06 .. 2025-12-31
If WRDS has no VIX3M/VXV column, it stops and says so (the prereg says T16 is then not run).
"""
import datetime as dt
import os
import sys

import wrds

SEALED = len(sys.argv) > 1 and sys.argv[1] == "sealed"
OUT = os.path.expanduser("~/trading/data/t16_sealed" if SEALED else "~/trading/data/t16")
START, END = ("2021-06-01", "2025-12-31") if SEALED else ("2007-12-01", "2021-12-31")
os.makedirs(OUT, exist_ok=True)


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
cols = [c.lower() for c in db.describe_table("cboe", "cboe")["name"]]
log(f"cboe.cboe columns: {', '.join(cols)}")
v3 = next((c for c in ("vix3m", "vxv", "vix3mo") if c in cols), None)
if "vix" not in cols or v3 is None:
    raise SystemExit("WRDS cboe.cboe has no VIX3M/VXV column: per the prereg, T16 is not run. Tell Claude.")
df = db.raw_sql(f"select date, vix, {v3} as vix3m from cboe.cboe where date between '{START}' and '{END}' order by date",
                date_cols=["date"])
df.to_parquet(os.path.join(OUT, "vix.parquet"), index=False)
log(f"{len(df)} rows, {df['date'].min():%Y-%m-%d} .. {df['date'].max():%Y-%m-%d}; VIX3M from column '{v3}'; "
    f"missing VIX3M rows: {int(df['vix3m'].isna().sum())}")
db.close()
log("DONE. Tell Claude the T16 pull finished.")
