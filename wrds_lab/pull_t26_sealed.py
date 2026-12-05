"""Pull I/B/E/S data for T26's ONE sealed run (2022-2025), plus 2021 for the trailing 365-day cutoff.

Pre-registration: TradingVault/Research/2026-11-11-t24-t26-prereg.md. T26 passed its research window on 2026-11-11.
Run yourself in Terminal (a minute or two):
    python3 ~/trading/deltadesk/wrds_lab/pull_t26_sealed.py
Writes ~/trading/data/t26_sealed/events.parquet (permno, ticker, anndats, anntims, pends, react, value) and
consensus.parquet (last unadjusted median estimate before each announcement). Same tables and rules as the research
pull: unadjusted actuals (ibes.actu_epsus) and summary (ibes.statsumu_epsus, fpi 6); reaction day = the announcement
day if before 16:00 ET (or time missing), else the next session. Dates and EPS only, no prices.
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

DATA = os.path.expanduser("~/trading/data")
OUT = os.path.join(DATA, "t26_sealed")
os.makedirs(OUT, exist_ok=True)
CHUNK = 1500


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


def q(db, sql, dates=None):
    for attempt in range(3):
        try:
            return db.raw_sql(sql, date_cols=dates or [])
        except Exception as exc:  # noqa: BLE001
            log(f"retry ({type(exc).__name__}): {str(exc)[:120]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("query failed 3 times; re-run the script")


ids = set()
for sub in ("t56", "t6_sealed"):
    p = os.path.join(DATA, sub, "sp500.parquet")
    if os.path.exists(p):
        ids |= set(pd.read_parquet(p)["permno"].astype(int))
days = pd.DatetimeIndex(sorted(pd.to_datetime(pd.read_parquet(os.path.join(DATA, "t6_sealed", "index.parquet"))["date"]).unique()))
db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
tabs = set(db.list_tables(library="ibes"))
act_t, sum_t = ("actu_epsus", "statsumu_epsus") if "statsumu_epsus" in tabs else ("act_epsus", "statsum_epsus")
ac = set(db.describe_table(library="ibes", table=act_t)["name"].str.lower())
a_meas = "and a.measure = 'EPS'" if "measure" in ac else ""
usfirm = "and a.usfirm = 1" if "usfirm" in ac else ""
a_pend = "a.pends" if "pends" in ac else "a.fpedats"
ev = q(db, f"""
    select distinct a.ticker, a.anndats, a.anntims, {a_pend} as pends, a.value, l.permno
    from ibes.{act_t} a
    join wrdsapps_link_crsp_ibes.ibcrsphist l
      on a.ticker = l.ticker and a.anndats between l.sdate and l.edate and l.score <= 2
    where a.pdicity = 'QTR' {a_meas} {usfirm}
      and a.anndats between '2021-01-01' and '2025-12-31'
      and l.permno in ({",".join(map(str, sorted(ids)))})
""", ["anndats", "pends"])
ev = ev.dropna(subset=["permno", "pends"]).sort_values(["permno", "anndats"]).drop_duplicates(["permno", "anndats"])
reacts = []
for r in ev.itertuples(index=False):
    ann = pd.Timestamp(r.anndats)
    t = str(r.anntims or "")[:5]
    i = days.searchsorted(ann)
    if i < len(days) and len(t) == 5 and t >= "16:00" and days[i] == ann:
        i += 1
    reacts.append(days[i] if i < len(days) else pd.NaT)
ev["react"] = reacts
ev = ev.dropna(subset=["react"])
ev.to_parquet(os.path.join(OUT, "events.parquet"), index=False)
log(f"events ({act_t}): {len(ev):,}; per year {ev['anndats'].dt.year.value_counts().sort_index().to_dict()}")
parts = []
for i in range(0, len(ev), CHUNK):
    ch = ev.iloc[i:i + CHUNK]
    vals = ",".join(f"('{t}', DATE '{a:%Y-%m-%d}', DATE '{p:%Y-%m-%d}')" for t, a, p in zip(ch["ticker"].str.replace("'", "''"), ch["anndats"], ch["pends"]))
    parts.append(q(db, f"""
        with v(t, a, p) as (values {vals})
        select s.ticker, v.a as anndats, s.fpedats as pends, s.statpers, s.numest, s.medest, s.meanest
        from ibes.{sum_t} s join v on s.ticker = v.t and s.fpedats = v.p
        where s.fpi = '6' and s.measure = 'EPS' and s.statpers < v.a and s.statpers >= v.a - 120
    """, ["anndats", "pends", "statpers"]))
con = pd.concat(parts, ignore_index=True).sort_values("statpers").drop_duplicates(["ticker", "anndats", "pends"], keep="last")
con.to_parquet(os.path.join(OUT, "consensus.parquet"), index=False)
log(f"consensus ({sum_t}): {len(con):,}")
db.close()
log("DONE. Tell Claude the T26 sealed pull finished.")
