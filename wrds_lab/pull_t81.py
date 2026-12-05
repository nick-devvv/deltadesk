"""Pull OptionMetrics SPY options for T81 (I06 VIX-curve gate for buying premium). Research window only.

Pre-registration: TradingVault/Research/2026-12-04-t81-prereg.md
Sealed 2022-2025 is NOT downloaded here.

Run yourself in Terminal (uses your saved ~/.pgpass login):
    python3 ~/trading/deltadesk/wrds_lab/pull_t81.py
Output: ~/trading/data/t81/opt_YYYY.parquet and secprd.parquet. Safe to re-run: finished years are skipped.
Filter: SPY (secid 109820), 14-50 calendar days to expiry, strike 90-110% of that day's close.
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t81")
os.makedirs(OUT, exist_ok=True)
SECID = 109820
START, END = "2009-09-01", "2021-12-31"


def log(msg):
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
tables = set(db.list_tables(library="optionm"))

p = os.path.join(OUT, "secprd.parquet")
if not os.path.exists(p):
    if "secprd" in tables:
        sp = db.raw_sql(f"select secid, date, close, return, cfadj from optionm.secprd "
                        f"where secid = {SECID} and date between '{START}' and '{END}'", date_cols=["date"])
    else:
        sp = pd.concat([db.raw_sql(f"select secid, date, close, return, cfadj from optionm.secprd{y} "
                                   f"where secid = {SECID}", date_cols=["date"]) for y in range(2009, 2022)])
    sp.to_parquet(p, index=False)
    log(f"secprd saved: {len(sp):,} rows")

opt_cols = set(db.describe_table(library="optionm", table="opprcd2010")["name"].str.lower())
extra = [c for c in ("root", "am_settlement", "expiry_indicator", "contract_size", "ss_flag") if c in opt_cols]
cols = ("o.secid, o.date, o.exdate, o.cp_flag, o.strike_price, o.best_bid, o.best_offer, o.volume, "
        "o.open_interest, o.impl_volatility, o.delta, o.optionid" + "".join(f", o.{c}" for c in extra))

for y in range(2009, 2022):
    out = os.path.join(OUT, f"opt_{y}.parquet")
    if os.path.exists(out):
        continue
    t = f"opprcd{y}"
    if t not in tables:
        log(f"{t} missing, skipped")
        continue
    sp_t = "secprd" if "secprd" in tables else f"secprd{y}"
    lo = max(START, f"{y}-01-01")
    sql = f"""
        select {cols}
        from optionm.{t} o
        join optionm.{sp_t} s on s.secid = o.secid and s.date = o.date
        where o.secid = {SECID} and o.date between '{lo}' and '{min(END, f'{y}-12-31')}'
          and o.exdate - o.date between 14 and 50
          and o.strike_price between s.close * 900 and s.close * 1100
    """
    for attempt in range(3):
        try:
            df = db.raw_sql(sql, date_cols=["date", "exdate"])
            break
        except Exception as exc:  # noqa: BLE001
            log(f"retry {t}: {type(exc).__name__} {str(exc)[:120]}")
            time.sleep(10)
            if attempt == 2:
                raise
    df.to_parquet(out, index=False)
    log(f"{t}: {len(df):,} rows")

db.close()
log("DONE. Tell Claude the T81 pull finished.")
