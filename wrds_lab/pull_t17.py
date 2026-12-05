"""Pull Cboe VIX daily open and close for T17 (the noise band only on likely trend days).

Pre-registration: TradingVault/Research/2026-11-11-t17-prereg.md (needs Nick's approval before any backtest is run).
Run yourself in Terminal (seconds):
    python3 ~/trading/deltadesk/wrds_lab/pull_t17.py            # research 2003-06-01 .. 2021-12-31 -> ~/trading/data/t17
    python3 ~/trading/deltadesk/wrds_lab/pull_t17.py sealed     # ONLY after a research pass: 2021-11-01 .. 2025-12-31
Writes vix.parquet with columns date, vix_open, vix_close.
"""
import datetime as dt
import os
import sys

import wrds

SEALED = len(sys.argv) > 1 and sys.argv[1] == "sealed"
OUT = os.path.expanduser("~/trading/data/t17_sealed" if SEALED else "~/trading/data/t17")
START, END = ("2021-11-01", "2025-12-31") if SEALED else ("2003-06-01", "2021-12-31")
os.makedirs(OUT, exist_ok=True)


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
df = db.raw_sql(f"select date, vixo as vix_open, vix as vix_close from cboe.cboe "
                f"where date between '{START}' and '{END}' order by date", date_cols=["date"])
df.to_parquet(os.path.join(OUT, "vix.parquet"), index=False)
log(f"{len(df)} rows, {df['date'].min():%Y-%m-%d} .. {df['date'].max():%Y-%m-%d}; "
    f"missing open: {int(df['vix_open'].isna().sum())}, missing close: {int(df['vix_close'].isna().sum())}")
db.close()
log("DONE. Tell Claude the T17 pull finished.")
