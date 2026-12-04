"""Pull I/B/E/S earnings dates for T21's ONE sealed run (2022-2025), plus 2021 for the trailing 365-day cutoff.

Pre-registration: TradingVault/Research/2026-11-11-t21-t22-prereg.md (approved 2026-11-11). T21 passed its research
window on 2026-11-11, so the prereg allows this pull.
Run yourself in Terminal (about a minute):
    python3 ~/trading/deltadesk/wrds_lab/pull_t21_sealed.py      # -> ~/trading/data/t21_sealed/event_dates.parquet
Same rules as pull_i01.py: reaction day = the announcement day if before 16:00 ET (or time missing), else the next
session. Dates only, no prices. Prints events per year so a gap (e.g. a 2025 link problem) is visible.
"""
import datetime as dt
import os

import pandas as pd
import wrds

DATA = os.path.expanduser("~/trading/data")
OUT = os.path.join(DATA, "t21_sealed")
os.makedirs(OUT, exist_ok=True)


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


ids = set()
for sub in ("t56", "t6_sealed"):
    p = os.path.join(DATA, sub, "sp500.parquet")
    if os.path.exists(p):
        ids |= set(pd.read_parquet(p)["permno"].astype(int))
cal = pd.read_parquet(os.path.join(DATA, "t6_sealed", "index.parquet"))["date"]
days = pd.DatetimeIndex(sorted(pd.to_datetime(cal).unique()))

db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
tabs = set(db.list_tables(library="ibes"))
act = "actu_epsus" if "actu_epsus" in tabs else "act_epsus"
c = set(db.describe_table(library="ibes", table=act)["name"].str.lower())
measure = "and a.measure = 'EPS'" if "measure" in c else ""
usfirm = "and a.usfirm = 1" if "usfirm" in c else ""
sql = f"""
    select distinct a.ticker, a.anndats, a.anntims, l.permno
    from ibes.{act} a
    join wrdsapps_link_crsp_ibes.ibcrsphist l
      on a.ticker = l.ticker and a.anndats between l.sdate and l.edate and l.score <= 2
    where a.pdicity = 'QTR' {measure} {usfirm}
      and a.anndats between '2021-01-01' and '2025-12-31'
      and l.permno in ({",".join(map(str, sorted(ids)))})
"""
log(f"events from ibes.{act}")
ev = db.raw_sql(sql, date_cols=["anndats"])
db.close()
ev = ev.dropna(subset=["permno"]).sort_values(["permno", "anndats"]).drop_duplicates(["permno", "anndats"])
rows = []
for r in ev.itertuples(index=False):
    ann = pd.Timestamp(r.anndats)
    t = str(r.anntims or "")[:5]
    after_close = len(t) == 5 and t >= "16:00"
    i = days.searchsorted(ann)
    if i >= len(days):
        continue
    if after_close and days[i] == ann:
        i += 1
    if i >= len(days):
        continue
    rows.append((int(r.permno), ann, r.anntims, after_close, days[i]))
out = pd.DataFrame(rows, columns=["permno", "anndats", "anntims", "after_close", "react"])
out.to_parquet(os.path.join(OUT, "event_dates.parquet"), index=False)
log(f"{len(out):,} events; per year: {out['anndats'].dt.year.value_counts().sort_index().to_dict()}")
log("DONE. Tell Claude the T21 sealed pull finished.")
