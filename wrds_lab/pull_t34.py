"""Pull OptionMetrics data for the T3/T4 pre-registered tests (research window 1996-2021 only).

Pre-registration: TradingVault/Research/2026-11-09-t34-spreads-prereg.md
Sealed 2022-2025 is NOT downloaded here.

Run yourself in Terminal (uses your saved ~/.pgpass login):
    python3 ~/trading/deltadesk/wrds_lab/pull_t34.py
Output: ~/trading/data/t34/*.parquet. Safe to re-run: finished years are skipped.
Filters (to keep the download small): expiry <= 50 days away; puts with strike
80%-102% of the close; calls only within 3 days of expiry, strike 98%-115%.
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t34")
os.makedirs(OUT, exist_ok=True)
TICKERS = ["SPX", "SPY", "QQQ", "QQQQ", "IWM", "VIX"]


def log(msg):
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
tables = set(db.list_tables(library="optionm"))

p = os.path.join(OUT, "secids.parquet")
if not os.path.exists(p):
    sec = db.raw_sql("select distinct secid, ticker, effect_date, issuer from optionm.secnmd where ticker in (%s)"
                     % ",".join(f"'{t}'" for t in TICKERS), date_cols=["effect_date"])
    sec.to_parquet(p, index=False)
sec = pd.read_parquet(p)
log("secids found:\n" + sec.sort_values(["ticker", "effect_date"]).to_string())
# keep the main listing per ticker (SPX index, ETFs); QQQQ is QQQ's old ticker
main = {"SPX": 108105, "SPY": 109820, "QQQ": 107899, "IWM": 102434}
found = set(sec["secid"].astype(int))
secids = sorted({s for s in main.values() if s in found} | set(sec[sec["ticker"] == "VIX"]["secid"].astype(int)))
missing = [k for k, v in main.items() if v not in found]
if missing:
    log(f"WARNING: expected secids missing for {missing}; using all secids for those tickers")
    secids = sorted(set(secids) | set(sec[sec["ticker"].isin(missing + (['QQQQ'] if 'QQQ' in missing else []))]["secid"].astype(int)))
log(f"using secids {secids}")
ids = ",".join(map(str, secids))

# underlying prices (secprd may be one table or split by year)
p = os.path.join(OUT, "secprd.parquet")
if not os.path.exists(p):
    parts = []
    if "secprd" in tables:
        parts.append(db.raw_sql(f"select secid, date, close, return, cfadj from optionm.secprd "
                                f"where secid in ({ids}) and date between '1996-01-01' and '2021-12-31'",
                                date_cols=["date"]))
    else:
        for y in range(1996, 2022):
            t = f"secprd{y}"
            if t in tables:
                parts.append(db.raw_sql(f"select secid, date, close, return, cfadj from optionm.{t} "
                                        f"where secid in ({ids})", date_cols=["date"]))
    pd.concat(parts, ignore_index=True).to_parquet(p, index=False)
    log("secprd saved")

opt_cols = set(db.describe_table(library="optionm", table="opprcd2010")["name"].str.lower())
extra = [c for c in ("root", "am_settlement", "expiry_indicator", "contract_size", "ss_flag") if c in opt_cols]
cols = ("o.secid, o.date, o.exdate, o.cp_flag, o.strike_price, o.best_bid, o.best_offer, o.volume, "
        "o.open_interest, o.impl_volatility, o.delta, o.optionid" + "".join(f", o.{c}" for c in extra))

for y in range(1996, 2022):
    out = os.path.join(OUT, f"opt_{y}.parquet")
    if os.path.exists(out):
        continue
    t = f"opprcd{y}"
    if t not in tables:
        continue
    sp = "secprd" if "secprd" in tables else f"secprd{y}"
    sql = f"""
        select {cols}
        from optionm.{t} o
        join optionm.{sp} s on s.secid = o.secid and s.date = o.date
        where o.secid in ({ids}) and o.exdate - o.date <= 50
          and ((o.cp_flag = 'P' and o.strike_price between s.close * 800 and s.close * 1020)
            or (o.cp_flag = 'C' and o.exdate - o.date <= 3 and o.strike_price between s.close * 980 and s.close * 1150))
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
log("DONE. Tell Claude the T3/T4 pull finished.")
