"""Pull WRDS data for the I01 pre-registered test (research window only).

Pre-registration: TradingVault/Research/2026-11-09-i01-prereg.md (approved 2026-11-09).
This script downloads ONLY the research window (announcements 1996-2021,
plus 1995 history for the "last 4 moves" average). The sealed window
(2022-2025) is NOT downloaded here; a separate script pulls it once, after
the research verdict is written.

Run yourself in Terminal (uses your saved ~/.pgpass login):
    python3 -m pip install --user pyarrow
    python3 ~/trading/deltadesk/wrds_lab/pull_i01.py

Output: ~/trading/data/i01/*.parquet  (raw licensed data stays on your Mac).
Safe to re-run: finished pieces are skipped.
"""
import datetime as dt
import os
import sys
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/i01")
FIRST_ANN = "1995-01-01"   # history for the trailing-4 average
LAST_ANN = "2021-12-31"    # end of research window (sealed window starts 2022)
CHUNK = 1500               # rows per VALUES query

os.makedirs(OUT, exist_ok=True)


def path(name):
    return os.path.join(OUT, name)


def log(msg):
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def cols(db, lib, table):
    return set(db.describe_table(library=lib, table=table)["name"].str.lower())


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])  # uses ~/.pgpass, no password prompt

# ---------------------------------------------------------------- 1. events
if not os.path.exists(path("events.parquet")):
    ibes_tables = set(db.list_tables(library="ibes"))
    act = "actu_epsus" if "actu_epsus" in ibes_tables else "act_epsus"
    c = cols(db, "ibes", act)
    measure = "and a.measure = 'EPS'" if "measure" in c else ""
    usfirm = "and a.usfirm = 1" if "usfirm" in c else ""
    pends = "a.pends" if "pends" in c else ("a.fpedats" if "fpedats" in c else "null")
    log(f"events from ibes.{act}")
    sql = f"""
        select distinct a.ticker, a.anndats, a.anntims, {pends} as pends,
               l.permno, o.secid
        from ibes.{act} a
        join wrdsapps_link_crsp_ibes.ibcrsphist l
          on a.ticker = l.ticker and a.anndats between l.sdate and l.edate
         and l.score <= 2
        join crsp.stocknames s
          on l.permno = s.permno and a.anndats between s.namedt and s.nameenddt
         and s.shrcd in (10, 11)
        left join wrdsapps_link_crsp_optionm.opcrsphist o
          on l.permno = o.permno and a.anndats between o.sdate and o.edate
         and o.score = 1
        where a.pdicity = 'QTR' {measure} {usfirm}
          and a.anndats between '{FIRST_ANN}' and '{LAST_ANN}'
    """
    ev = db.raw_sql(sql, date_cols=["anndats", "pends"])
    ev = ev.sort_values(["permno", "anndats"]).drop_duplicates(["permno", "anndats"])
    ev.to_parquet(path("events.parquet"), index=False)
    log(f"events: {len(ev):,} rows, {ev['secid'].notna().sum():,} with an OptionMetrics id")
ev = pd.read_parquet(path("events.parquet"))

# ------------------------------------------------------------- 2. calendar
if not os.path.exists(path("calendar.parquet")):
    cal = db.raw_sql(
        "select date from crsp.dsi where date between '1994-10-01' and '2022-02-28' order by date",
        date_cols=["date"])
    cal.to_parquet(path("calendar.parquet"), index=False)
cal = pd.read_parquet(path("calendar.parquet"))["date"].sort_values().reset_index(drop=True)
days = pd.DatetimeIndex(cal)


def session_on_or_after(d):
    i = days.searchsorted(d, side="left")
    return days[i] if i < len(days) else pd.NaT


def shift(d, n):
    i = days.get_loc(d) + n
    return days[i] if 0 <= i < len(days) else pd.NaT


def session_on_or_before(d):
    i = days.searchsorted(d, side="right") - 1
    return days[i] if i >= 0 else pd.NaT


# ------------------------------------------------- 3. event dates (rules)
# Reaction session: same day if announced before 16:00 ET (or time missing),
# next session if announced at/after 16:00. Exit = last session before reaction.
# Entry A = last session on/before (announcement date - 14 calendar days).
# Entry B = 5 sessions before the reaction session.
if not os.path.exists(path("event_dates.parquet")):
    rows = []
    for r in ev.itertuples(index=False):
        ann = pd.Timestamp(r.anndats)
        t = str(r.anntims or "")[:5]
        after_close = len(t) == 5 and t >= "16:00"
        react = session_on_or_after(ann)
        if after_close and react == ann:
            react = shift(react, 1)
        if pd.isna(react):
            continue
        exit_d = shift(react, -1)
        entry_a = session_on_or_before(ann - pd.Timedelta(days=14))
        entry_b = shift(react, -5)
        rows.append((r.permno, r.secid, ann, r.anntims, after_close, react, exit_d, entry_a, entry_b))
    ed = pd.DataFrame(rows, columns=["permno", "secid", "anndats", "anntims", "after_close",
                                     "react", "exit", "entry_a", "entry_b"])
    ed.to_parquet(path("event_dates.parquet"), index=False)
    log(f"event dates: {len(ed):,}")
ed = pd.read_parquet(path("event_dates.parquet"))

# ------------------------------------------- 4. CRSP prices on needed days
if not os.path.exists(path("crsp.parquet")):
    need = pd.concat([
        ed[["permno", c]].rename(columns={c: "date"})
        for c in ["react", "exit", "entry_a", "entry_b"]
    ]).dropna().drop_duplicates()
    need = need.assign(prev=need["date"].map(lambda d: shift(d, -1)))
    need = pd.concat([need[["permno", "date"]],
                      need[["permno", "prev"]].rename(columns={"prev": "date"})]).dropna().drop_duplicates()
    log(f"CRSP rows to fetch: {len(need):,}")
    parts = []
    for i in range(0, len(need), CHUNK):
        ch = need.iloc[i:i + CHUNK]
        vals = ",".join(f"({int(p)}, DATE '{d:%Y-%m-%d}')" for p, d in zip(ch["permno"], ch["date"]))
        sql = f"""
            with v(permno, d) as (values {vals})
            select f.permno, f.date, f.prc, f.ret, f.vol, f.cfacpr
            from crsp.dsf f join v on f.permno = v.permno and f.date = v.d
        """
        for attempt in range(3):
            try:
                parts.append(db.raw_sql(sql, date_cols=["date"]))
                break
            except Exception as exc:  # noqa: BLE001
                log(f"retry CRSP chunk {i}: {type(exc).__name__}")
                time.sleep(5)
                if attempt == 2:
                    raise
        if (i // CHUNK) % 20 == 0:
            log(f"CRSP {i + len(ch):,}/{len(need):,}")
    crsp = pd.concat(parts, ignore_index=True)
    crsp.to_parquet(path("crsp.parquet"), index=False)
    log(f"CRSP: {len(crsp):,} rows")
crsp = pd.read_parquet(path("crsp.parquet"))

# ------------------------------------------------ 5. OptionMetrics options
px = crsp.assign(close=crsp["prc"].abs())[["permno", "date", "close"]]
ed2 = ed.dropna(subset=["secid"]).copy()
for c in ["entry_a", "entry_b", "exit"]:
    ed2 = ed2.merge(px.rename(columns={"date": c, "close": f"close_{c}"}),
                    on=["permno", c], how="left")
ed2["lo"] = ed2[["close_entry_a", "close_entry_b", "close_exit"]].min(axis=1) * 0.85 * 1000
ed2["hi"] = ed2[["close_entry_a", "close_entry_b", "close_exit"]].max(axis=1) * 1.15 * 1000
ed2 = ed2[(ed2[["close_entry_a", "close_entry_b"]].max(axis=1) >= 10) & ed2["lo"].notna()]

req = pd.concat([
    ed2[["secid", c, "lo", "hi", "react"]].rename(columns={c: "d"})
    for c in ["entry_a", "entry_b", "exit"]
]).dropna().drop_duplicates()
req["year"] = req["d"].dt.year
req = req[(req["year"] >= 1996) & (req["year"] <= 2021)]  # OptionMetrics starts 1996; 2022+ sealed
log(f"option requests: {len(req):,} (secid, date) pairs")

KEEP = ("secid, date, exdate, cp_flag, strike_price, best_bid, best_offer, volume, "
        "open_interest, impl_volatility, delta, optionid")
for year, grp in req.groupby("year"):
    out = path(f"options_{year}.parquet")
    if os.path.exists(out):
        continue
    table = f"opprcd{year}"
    parts = []
    for i in range(0, len(grp), CHUNK):
        ch = grp.iloc[i:i + CHUNK]
        vals = ",".join(
            f"({int(s)}, DATE '{d:%Y-%m-%d}', {lo:.0f}, {hi:.0f}, DATE '{rx:%Y-%m-%d}')"
            for s, d, lo, hi, rx in zip(ch["secid"], ch["d"], ch["lo"], ch["hi"], ch["react"]))
        sql = f"""
            with v(secid, d, lo, hi, rx) as (values {vals})
            select {', '.join('o.' + k.strip() for k in KEEP.split(','))}
            from optionm.{table} o join v on o.secid = v.secid and o.date = v.d
            where o.strike_price between v.lo and v.hi
              and o.exdate >= v.rx and o.exdate <= v.rx + 45
        """
        for attempt in range(3):
            try:
                parts.append(db.raw_sql(sql, date_cols=["date", "exdate"]))
                break
            except Exception as exc:  # noqa: BLE001
                log(f"retry {table} chunk {i}: {type(exc).__name__}")
                time.sleep(5)
                if attempt == 2:
                    raise
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    df.to_parquet(out, index=False)
    log(f"{table}: {len(df):,} option rows")

db.close()
log("DONE. Tell Claude the I01 pull finished.")
sys.exit(0)
