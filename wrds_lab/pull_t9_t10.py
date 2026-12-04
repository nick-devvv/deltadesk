"""Pull WRDS data for T9 (rsi2 on 20 more ETFs) and T10 (IV spread), research window only.

Pre-registration: TradingVault/Research/2026-11-10-t9-t11-prereg.md (run only after Nick approves).
Run yourself in Terminal:
    python3 ~/trading/deltadesk/wrds_lab/pull_t9_t10.py
Output: ~/trading/data/t9/ and ~/trading/data/t10/. Safe to re-run.
T10 share prices reuse ~/trading/data/t56/dsf.parquet (every S&P 500 member 1995-2021, pulled for T6 R1).
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

START, END = "1995-01-01", "2021-12-31"
ETFS = ["XLK", "XLI", "XLY", "XLP", "XLU", "XLB", "SMH", "IEF", "VNQ", "SLV", "EFA", "EWZ", "FXI",
        "HYG", "LQD", "XBI", "KRE", "GDX", "XOP", "IYR"]
T9 = os.path.expanduser("~/trading/data/t9")
T10 = os.path.expanduser("~/trading/data/t10")
os.makedirs(T9, exist_ok=True)
os.makedirs(T10, exist_ok=True)


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])

# ------------------------------------------------------------------ T9
p = os.path.join(T9, "dsf.parquet")
if not os.path.exists(p):
    names = db.raw_sql("select permno, ticker, comnam, shrcd, namedt, nameenddt from crsp.stocknames where ticker in (%s)"
                       % ",".join(f"'{t}'" for t in ETFS), date_cols=["namedt", "nameenddt"])
    names = names[names["shrcd"].isin([73, 74])]
    names.to_parquet(os.path.join(T9, "etf_names.parquet"), index=False)
    ids = ",".join(map(str, sorted(set(names["permno"].astype(int)))))
    log("T9 ETF permnos:\n" + names.drop_duplicates(["permno", "ticker"]).to_string())
    db.raw_sql(f"select permno, date, openprc, prc, ret, cfacpr, vol from crsp.dsf where permno in ({ids}) "
               f"and date between '{START}' and '{END}'", date_cols=["date"]).to_parquet(p, index=False)
    db.raw_sql(f"select permno, dlstdt, dlret from crsp.dsedelist where permno in ({ids})",
               date_cols=["dlstdt"]).to_parquet(os.path.join(T9, "delist.parquet"), index=False)
    log("T9 done")

# ------------------------------------------------------------------ T10
link_p = os.path.join(T10, "opcrsp.parquet")
if not os.path.exists(link_p):
    db.raw_sql("select secid, permno, sdate, edate, score from wrdsapps_link_crsp_optionm.opcrsphist where score = 1",
               date_cols=["sdate", "edate"]).to_parquet(link_p, index=False)
    db.raw_sql(f"select permno, start, ending from crsp.dsp500list where ending >= '{START}' and start <= '{END}'",
               date_cols=["start", "ending"]).to_parquet(os.path.join(T10, "sp500.parquet"), index=False)
    db.raw_sql(f"select date from crsp.dsi where date between '{START}' and '{END}'",
               date_cols=["date"]).to_parquet(os.path.join(T10, "calendar.parquet"), index=False)
cal = pd.read_parquet(os.path.join(T10, "calendar.parquet"))["date"]
month_ends = cal.groupby([cal.dt.year, cal.dt.month]).max()
tables = set(db.list_tables(library="optionm"))
for y in range(1996, 2022):
    out = os.path.join(T10, f"vsurf_{y}.parquet")
    if os.path.exists(out):
        continue
    t = f"vsurfd{y}"
    if t not in tables:
        log(f"missing {t}")
        continue
    ds = ",".join(f"'{d:%Y-%m-%d}'" for d in month_ends if d.year == y)
    for attempt in range(3):
        try:
            df = db.raw_sql(f"select secid, date, days, delta, impl_volatility, cp_flag from optionm.{t} "
                            f"where days = 30 and delta in (50, -50) and date in ({ds})", date_cols=["date"])
            break
        except Exception as exc:  # noqa: BLE001
            log(f"retry {t}: {type(exc).__name__}")
            time.sleep(5)
            if attempt == 2:
                raise
    df.to_parquet(out, index=False)
    log(f"{t}: {len(df):,} rows")
db.close()
log("DONE. Tell Claude the T9/T10 pull finished.")
