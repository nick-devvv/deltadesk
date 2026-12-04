"""One combined WRDS pull for the remaining scrape tests (T53+): sector/industry, currency, commodity, bond,
international, leveraged and volatility ETFs (CRSP daily incl. high/low), the CBOE VIX index and Fama-French factors.

Pre-registrations: TradingVault/Research/2026-11-12-test-plan-t51plus.md (each test registers its own rules first).
Run yourself in Terminal (a few minutes):
    python3 ~/trading/deltadesk/wrds_lab/pull_t51.py      # -> ~/trading/data/t51/
Resumable: parts already saved are skipped. Writes only to its own folder.
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t51")
START, END = "1995-01-01", "2025-12-31"
os.makedirs(OUT, exist_ok=True)
TICKERS = {
    "sector_spdr": ["XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY", "XLRE", "XLC"],
    "industry_spdr": ["KBE", "KRE", "KIE", "XBI", "XHB", "XME", "XOP", "XRT", "XSD", "XPH", "XES", "XAR", "XTL", "XSW",
                      "XHE", "XHS", "XTN", "XITK", "XNTK", "XWEB"],
    "industry_other": ["IYR", "IYT", "IBB", "IGV", "SOXX", "ITA", "ITB", "IHI", "IYZ", "SMH", "OIH", "GDX", "VNQ"],
    "currency": ["FXE", "FXY", "FXB", "FXA", "FXC", "FXF", "UUP", "UDN"],
    "commodity": ["DBC", "GSG", "USO", "UNG", "DBA", "DBB", "SLV", "GLD", "CPER", "PPLT", "DBE", "DBP"],
    "bond": ["AGG", "IEF", "TLT", "ZROZ", "SHY", "TIP", "LQD", "HYG", "BIL", "EDV"],
    "international": ["EFA", "EEM", "VGK", "EWJ", "EWZ", "FXI"],
    "leveraged": ["TQQQ", "UPRO", "QLD", "SSO", "SPXL"],
    "volatility": ["VXX", "VXXB", "VIXY", "VXZ", "SVXY", "UVXY", "VIXM", "XIV"],
    "reference": ["SPY", "QQQ", "IWM", "DIA"],
}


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


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
crsp_tables = set(db.list_tables(library="crsp"))
alltix = sorted({t for v in TICKERS.values() for t in v})
grp = {t: g for g, v in TICKERS.items() for t in v}

f = os.path.join(OUT, "etf_names.parquet")
if not os.path.exists(f):
    tl = ",".join(f"'{t}'" for t in alltix)
    nm = q(db, f"select permno, ticker, comnam, shrcd, exchcd, namedt, nameenddt from crsp.stocknames where ticker in ({tl})",
           ["namedt", "nameenddt"])
    nm = nm[nm["nameenddt"] >= pd.Timestamp("1993-01-01")]
    nm["group"] = nm["ticker"].map(grp)
    save(nm, "etf_names.parquet")
nm = pd.read_parquet(f)
keep = nm[(nm["shrcd"].isin([73, 74])) | (nm["group"] == "volatility")]
permnos = sorted(set(keep["permno"].astype(int)))
log(f"{len(permnos)} permnos for {keep['ticker'].nunique()} of {len(alltix)} tickers; missing: "
    + ", ".join(sorted(set(alltix) - set(keep["ticker"]))))
ids = ",".join(map(str, permnos))

f = os.path.join(OUT, "dsf.parquet")
if not os.path.exists(f):
    old = q(db, f"select permno, date, openprc, prc, askhi, bidlo, ret, cfacpr, vol from crsp.dsf "
                f"where permno in ({ids}) and date between '{START}' and '{END}'", ["date"])
    log(f"old dsf rows {len(old):,}, last {old['date'].max()}")
    parts = [old]
    if "dsf_v2" in crsp_tables and old["date"].max() < pd.Timestamp(END) - pd.Timedelta(days=10):
        last = old["date"].max()
        try:
            v2 = q(db, f"select permno, dlycaldt as date, dlyopen as openprc, dlyprc as prc, dlyhigh as askhi, dlylow as bidlo, "
                       f"dlyret as ret, dlycumfacpr as cfacpr, dlyvol as vol from crsp.dsf_v2 "
                       f"where permno in ({ids}) and dlycaldt > '{last:%Y-%m-%d}' and dlycaldt <= '{END}'", ["date"])
        except Exception as exc:  # noqa: BLE001  (fallback without high/low)
            log(f"dsf_v2 with high/low failed ({type(exc).__name__}); retrying without")
            v2 = q(db, f"select permno, dlycaldt as date, dlyopen as openprc, dlyprc as prc, dlyret as ret, "
                       f"dlycumfacpr as cfacpr, dlyvol as vol from crsp.dsf_v2 "
                       f"where permno in ({ids}) and dlycaldt > '{last:%Y-%m-%d}' and dlycaldt <= '{END}'", ["date"])
        log(f"dsf_v2 rows {len(v2):,}, last {v2['date'].max()}")
        parts.append(v2)
    save(pd.concat(parts, ignore_index=True), "dsf.parquet")

f = os.path.join(OUT, "vix.parquet")
if not os.path.exists(f):
    try:
        v = q(db, f"select * from cboe.cboe where date between '{START}' and '{END}'", ["date"])
        save(v, "vix.parquet")
    except Exception as exc:  # noqa: BLE001
        log(f"CBOE VIX not available ({type(exc).__name__}: {str(exc)[:120]}). Tell Claude; the VIX tests will use ETNs only.")

f = os.path.join(OUT, "ff_daily.parquet")
if not os.path.exists(f):
    try:
        save(q(db, f"select * from ff.factors_daily where date between '{START}' and '{END}'", ["date"]), "ff_daily.parquet")
    except Exception as exc:  # noqa: BLE001
        log(f"Fama-French daily not available ({type(exc).__name__}). Tell Claude.")
db.close()
log("DONE. Tell Claude the T51 pull finished.")
