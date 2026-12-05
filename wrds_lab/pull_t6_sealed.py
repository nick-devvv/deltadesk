"""Pull CRSP data for the ONE-TIME sealed-window run of T6 (2022-2025).

Pre-registration: TradingVault/Research/2026-11-09-t56-prereg.md (T6 R1 and R2 passed the
research window on 2026-11-09; the prereg says run the sealed window once, nothing changed).

Run yourself in Terminal:
    python3 ~/trading/deltadesk/wrds_lab/pull_t6_sealed.py
Output: ~/trading/data/t6_sealed/*.parquet  (2021 included only to warm up the 200-day average)
CRSP moved to a new daily format (dsf_v2); this script uses it where the old table ends.
"""
import datetime as dt
import os

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t6_sealed")
START, END = "2021-01-01", "2025-12-31"
ETFS = ["SPY", "QQQ", "IWM", "DIA", "XLF", "XLE", "XLV", "EEM", "GLD", "TLT"]
os.makedirs(OUT, exist_ok=True)


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
crsp_tables = set(db.list_tables(library="crsp"))
log("CRSP tables with v2: " + ", ".join(sorted(t for t in crsp_tables if "v2" in t and ("dsf" in t or "500" in t or "delist" in t or "names" in t))))

# S&P 500 membership (old table, then v2 if present)
sp = db.raw_sql(f"select permno, start, ending from crsp.dsp500list where ending >= '{START}'",
                date_cols=["start", "ending"])
if "dsp500list_v2" in crsp_tables:
    v2 = db.raw_sql(f"select permno, mbrstartdt as start, mbrenddt as ending from crsp.dsp500list_v2 "
                    f"where mbrenddt >= '{START}'", date_cols=["start", "ending"])
    sp = pd.concat([sp, v2]).drop_duplicates()
sp.to_parquet(os.path.join(OUT, "sp500.parquet"), index=False)
log(f"sp500 rows {len(sp)}, latest ending {sp['ending'].max()}")

etf = db.raw_sql("select permno, ticker, shrcd, namedt, nameenddt from crsp.stocknames where ticker in (%s)"
                 % ",".join(f"'{t}'" for t in ETFS), date_cols=["namedt", "nameenddt"])
etf.to_parquet(os.path.join(OUT, "etf_names.parquet"), index=False)
permnos = sorted(set(sp["permno"].astype(int)) | set(etf[etf["shrcd"].isin([73, 74])]["permno"].astype(int)))
ids = ",".join(map(str, permnos))

old = db.raw_sql(f"select permno, date, openprc, prc, ret, cfacpr, vol from crsp.dsf "
                 f"where permno in ({ids}) and date between '{START}' and '{END}'", date_cols=["date"])
log(f"old dsf rows {len(old)}, last date {old['date'].max()}")
parts = [old]
if "dsf_v2" in crsp_tables and (old.empty or old["date"].max() < pd.Timestamp(END) - pd.Timedelta(days=10)):
    last = old["date"].max() if len(old) else pd.Timestamp(START)
    v2 = db.raw_sql(f"select permno, dlycaldt as date, dlyopen as openprc, dlyprc as prc, dlyret as ret, "
                    f"dlycumfacpr as cfacpr, dlyvol as vol from crsp.dsf_v2 "
                    f"where permno in ({ids}) and dlycaldt > '{last:%Y-%m-%d}' and dlycaldt <= '{END}'",
                    date_cols=["date"])
    log(f"dsf_v2 rows {len(v2)}, last date {v2['date'].max() if len(v2) else None}")
    parts.append(v2)
pd.concat(parts, ignore_index=True).to_parquet(os.path.join(OUT, "dsf.parquet"), index=False)

dl = db.raw_sql(f"select permno, dlstdt, dlret from crsp.dsedelist where permno in ({ids}) and dlstdt >= '{START}'",
                date_cols=["dlstdt"])
dl.to_parquet(os.path.join(OUT, "delist.parquet"), index=False)
db.raw_sql(f"select date, rf from ff.factors_daily where date between '{START}' and '{END}'",
           date_cols=["date"]).to_parquet(os.path.join(OUT, "ff.parquet"), index=False)
cal = db.raw_sql(f"select distinct date from crsp.dsf where permno = 84398 and date between '{START}' and '{END}'",
                 date_cols=["date"])
if "dsf_v2" in crsp_tables:
    cal2 = db.raw_sql(f"select distinct dlycaldt as date from crsp.dsf_v2 where permno = 84398 "
                      f"and dlycaldt between '{START}' and '{END}'", date_cols=["date"])
    cal = pd.concat([cal, cal2]).drop_duplicates()
cal.to_parquet(os.path.join(OUT, "index.parquet"), index=False)
db.close()
log("DONE. Tell Claude the sealed pull finished.")
