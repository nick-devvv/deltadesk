"""T60 pull: daily high/low for every S&P 500 member (1995-2025) plus each stock's pre-1995 all-time high.

Pre-registration: TradingVault/Research/2026-11-12-t60-prereg.md (written before this pull).
Run yourself in Terminal (about 5-10 minutes):
    python3 ~/trading/deltadesk/wrds_lab/pull_t60.py      # -> ~/trading/data/t60/
Resumable: parts already saved are skipped. Reads the S&P 500 member lists already in ~/trading/data. Writes only to its own folder.
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

DATA = os.path.expanduser("~/trading/data")
OUT = os.path.join(DATA, "t60")
os.makedirs(OUT, exist_ok=True)
BLOCKS = [("1995-01-01", "1999-12-31"), ("2000-01-01", "2004-12-31"), ("2005-01-01", "2009-12-31"),
          ("2010-01-01", "2014-12-31"), ("2015-01-01", "2019-12-31"), ("2020-01-01", "2024-12-31")]
END = "2025-12-31"


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


def q(db, sql, dates=None):  # no percent signs in SQL: the driver reads them as placeholders
    for attempt in range(3):
        try:
            return db.raw_sql(sql, date_cols=dates or [])
        except Exception as exc:  # noqa: BLE001
            log(f"retry ({type(exc).__name__}): {str(exc)[:160]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("query failed 3 times; re-run the script (finished parts are kept)")


def save(df, name):
    df.to_parquet(os.path.join(OUT, name), index=False)
    log(f"saved {name}: {len(df):,} rows")


permnos = set()
for sub in ("t56", "t6_sealed"):
    permnos |= set(pd.read_parquet(os.path.join(DATA, sub, "sp500.parquet"))["permno"].astype(int))
ids = ",".join(map(str, sorted(permnos)))
log(f"{len(permnos)} S&P 500 permnos")

db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])

f = os.path.join(OUT, "ath_pre1995.parquet")
if not os.path.exists(f):
    sql = ("select permno, min(date) as first_date, max(date) as last_date, greatest(max(lc), 0) as maxlc, "
           "max(case when rn = 1 then lc end) as lastlc from ("
           "select permno, date, sum(ln(1 + ret)) over (partition by permno order by date) as lc, "
           "row_number() over (partition by permno order by date desc) as rn "
           f"from crsp.dsf where permno in ({ids}) and date < '1995-01-01' and ret > -1) x group by permno")
    save(q(db, sql, ["first_date", "last_date"]), "ath_pre1995.parquet")

last = None
for a, b in BLOCKS:
    f = os.path.join(OUT, f"hl_{a[:4]}.parquet")
    if not os.path.exists(f):
        d = q(db, f"select permno, date, prc, askhi, bidlo, ret, cfacpr from crsp.dsf "
                  f"where permno in ({ids}) and date between '{a}' and '{b}'", ["date"])
        d["src"] = "dsf"
        save(d, f"hl_{a[:4]}.parquet")
    last = pd.read_parquet(f, columns=["date"])["date"].max()

f = os.path.join(OUT, "hl_v2.parquet")
if not os.path.exists(f) and last < pd.Timestamp(END) - pd.Timedelta(days=10):
    d = q(db, f"select permno, dlycaldt as date, dlyprc as prc, dlyhigh as askhi, dlylow as bidlo, dlyret as ret, "
              f"dlycumfacpr as cfacpr from crsp.dsf_v2 "
              f"where permno in ({ids}) and dlycaldt > '{last:%Y-%m-%d}' and dlycaldt <= '{END}'", ["date"])
    d["src"] = "v2"
    save(d, "hl_v2.parquet")
db.close()
log("DONE. Tell Claude the T60 pull finished.")
