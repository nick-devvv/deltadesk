"""Pull WRDS data for the T2 pre-registered test (research window 1997-2021 only).

Pre-registration: TradingVault/Research/2026-11-09-t2-factor-prereg.md
Downloads data through 2021-12-31 only (with 1995-96 history for the 200-day
average and YoY growth). The sealed 2022-2025 window is NOT downloaded here.

Run yourself in Terminal (uses your saved ~/.pgpass login):
    python3 ~/trading/deltadesk/wrds_lab/pull_t2.py
Output: ~/trading/data/t2/*.parquet. Safe to re-run: finished parts are skipped.
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t2")
START, END = "1995-01-01", "2021-12-31"
os.makedirs(OUT, exist_ok=True)


def log(msg):
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def save(name, fn):
    p = os.path.join(OUT, name)
    if os.path.exists(p):
        return pd.read_parquet(p)
    df = fn()
    df.to_parquet(p, index=False)
    log(f"{name}: {len(df):,} rows")
    return df


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])

sp = save("sp500.parquet", lambda: db.raw_sql(
    f"select permno, start, ending from crsp.dsp500list where ending >= '{START}' and start <= '{END}'",
    date_cols=["start", "ending"]))
permnos = sorted(set(sp["permno"].astype(int)) | {84398})  # + SPY

save("index.parquet", lambda: db.raw_sql(
    f"select date, vwretd, sprtrn, spindx from crsp.dsi where date between '{START}' and '{END}'",
    date_cols=["date"]))
save("ff.parquet", lambda: db.raw_sql(
    f"select date, rf from ff.factors_daily where date between '{START}' and '{END}'",
    date_cols=["date"]))
save("delist.parquet", lambda: db.raw_sql(
    "select permno, dlstdt, dlret from crsp.dsedelist where permno in (%s)" % ",".join(map(str, permnos)),
    date_cols=["dlstdt"]))
save("names.parquet", lambda: db.raw_sql(
    "select permno, namedt, nameenddt, ticker, comnam, shrcd, exchcd from crsp.stocknames where permno in (%s)"
    % ",".join(map(str, permnos)), date_cols=["namedt", "nameenddt"]))


def pull_dsf():
    parts = []
    for i in range(0, len(permnos), 200):
        ch = ",".join(map(str, permnos[i:i + 200]))
        for attempt in range(3):
            try:
                parts.append(db.raw_sql(
                    f"select permno, date, ret, prc, vol, shrout from crsp.dsf "
                    f"where permno in ({ch}) and date between '{START}' and '{END}'", date_cols=["date"]))
                break
            except Exception as exc:  # noqa: BLE001
                log(f"retry dsf {i}: {type(exc).__name__}")
                time.sleep(5)
                if attempt == 2:
                    raise
        log(f"dsf {min(i + 200, len(permnos))}/{len(permnos)} permnos")
    return pd.concat(parts, ignore_index=True)


save("dsf.parquet", pull_dsf)

link = save("ccmlink.parquet", lambda: db.raw_sql(
    "select gvkey, lpermno as permno, linkdt, linkenddt, linktype, linkprim from crsp.ccmxpf_lnkhist "
    "where linktype in ('LU','LC') and linkprim in ('P','C') and lpermno in (%s)" % ",".join(map(str, permnos)),
    date_cols=["linkdt", "linkenddt"]))
gvkeys = sorted(set(link["gvkey"].astype(str)))
gv = ",".join(f"'{g}'" for g in gvkeys)

save("company.parquet", lambda: db.raw_sql(
    f"select gvkey, conm, gsector, gind, loc from comp.company where gvkey in ({gv})"))
save("fundq.parquet", lambda: db.raw_sql(
    f"""select gvkey, datadate, rdq, fyearq, fqtr, revtq, cogsq, atq, intanq, oancfy, capxy,
               actq, lctq, req, oiadpq, ltq, cshoq, prccq
        from comp.fundq
        where gvkey in ({gv}) and indfmt = 'INDL' and datafmt = 'STD' and popsrc = 'D' and consol = 'C'
          and datadate between '1993-01-01' and '{END}'
          and (rdq is null or rdq <= '{END}')""", date_cols=["datadate", "rdq"]))

db.close()
log("DONE. Tell Claude the T2 pull finished.")
