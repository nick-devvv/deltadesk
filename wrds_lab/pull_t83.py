"""Pull OptionMetrics puts for T83 (A3 cash-secured put writing on SPY, QQQ, IWM). Research window only by default.

Pre-registration: TradingVault/Research/2026-12-04-t83-prereg.md
Run on the Mac (WRDS_USER, or the user name is read from ~/.pgpass and never printed):
    python3 wrds_lab/pull_t83.py                       # research 2005-2021
    T83_WINDOW=sealed python3 wrds_lab/pull_t83.py     # ONLY after a research pass: 2022-2025
Output: ~/trading/data/t83[/sealed]/{secprd,put_YYYY}.parquet. Safe to re-run.
Filter: puts, 14-50 calendar days to expiry, strike 80-105% of that day's close.
"""
import datetime as dt
import os
import time

import pandas as pd

WIN = os.environ.get("T83_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t83")
OUT = BASE if WIN == "research" else os.path.join(BASE, "sealed")
os.makedirs(OUT, exist_ok=True)
SECIDS = {"SPY": 109820, "QQQ": 107899, "IWM": 106445}
if WIN == "research":
    Y0, Y1, P0, P1 = 2005, 2021, "2004-12-01", "2022-01-31"
elif WIN == "sealed":
    if not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed data is pulled only after a research pass")
    Y0, Y1, P0, P1 = 2022, 2025, "2021-12-01", "2025-12-31"
else:
    raise SystemExit("T83_WINDOW must be research or sealed")


def log(msg):
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def connect():
    import wrds
    user = os.environ.get("WRDS_USER")
    if not user:
        for line in open(os.path.expanduser("~/.pgpass")):
            parts = line.strip().split(":")
            if len(parts) >= 5 and "wrds" in parts[0]:
                user = parts[3]
                break
    return wrds.Connection(wrds_username=user, verbose=False)


def main():
    db = connect()
    ids = ",".join(str(v) for v in SECIDS.values())
    p = os.path.join(OUT, "secprd.parquet")
    if not os.path.exists(p):
        sp = db.raw_sql(f"select secid, date, close, return, cfadj from optionm.secprd where secid in ({ids}) "
                        f"and date between '{P0}' and '{P1}'", date_cols=["date"])
        sp.to_parquet(p, index=False)
        log(f"secprd: {len(sp):,} rows")
    for y in range(Y0, Y1 + 1):
        out = os.path.join(OUT, f"put_{y}.parquet")
        if os.path.exists(out):
            continue
        sql = f"""
            select o.secid, o.date, o.exdate, o.strike_price, o.best_bid, o.best_offer, o.open_interest, o.delta, o.optionid
            from optionm.opprcd{y} o
            join optionm.secprd s on s.secid = o.secid and s.date = o.date
            where o.secid in ({ids}) and o.cp_flag = 'P'
              and o.exdate - o.date between 14 and 50
              and o.strike_price between s.close * 800 and s.close * 1050"""
        for attempt in range(3):
            try:
                df = db.raw_sql(sql, date_cols=["date", "exdate"])
                break
            except Exception as exc:  # noqa: BLE001
                log(f"retry {y}: {type(exc).__name__}")
                time.sleep(10)
                if attempt == 2:
                    raise
        df.to_parquet(out, index=False)
        log(f"put_{y}: {len(df):,} rows")
    db.close()
    log("done")


if __name__ == "__main__":
    main()
