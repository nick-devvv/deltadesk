"""Pull data for T29 with its pre-registered FALLBACK universe (research window 1995-2021 only).

Why: Compustat's index-member history on WRDS holds almost only today's S&P 400/600 members (survivorship bias), so T29
uses the plan's fallback: CRSP common stocks ranked 501-1,500 by market value at the prior month-end.
Pre-registration: TradingVault/Research/2026-11-11-t27-t29-prereg.md (T29 amendment). Sealed 2022-2025 NOT downloaded.
Run yourself in Terminal (resumable; roughly 5-15 minutes; fine to run while the Alpaca pull runs):
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t29b.py
Writes ~/trading/data/t29b/: ranks.parquet (permno, month-end, rank 501-1500), dsf.parquet (+ SPY), index.parquet,
ff.parquet, delist.parquet, events.parquet (I/B/E/S quarterly EPS dates + reaction day).
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t29b")
START, END = "1995-01-01", "2021-12-31"
os.makedirs(os.path.join(OUT, "dsf_parts"), exist_ok=True)


def log(m):
    print(f"[{dt.datetime.now():%H:%M:%S}] {m}", flush=True)


def q(db, sql, dates=None):
    for attempt in range(3):
        try:
            return db.raw_sql(sql, date_cols=dates or [])
        except Exception as exc:  # noqa: BLE001
            log(f"retry ({type(exc).__name__}): {str(exc)[:160]}")
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("query failed 3 times; re-run the script (finished parts are kept)")


def path(n):
    return os.path.join(OUT, n)


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])

# 1. month-end market value ranks (common stocks, NYSE/AMEX/Nasdaq), Dec 1994 .. Nov 2021
if not os.path.exists(path("ranks.parquet")):
    parts = []
    for y in range(1994, 2022):
        a, b = (f"{y}-12-01", f"{y}-12-31") if y == 1994 else (f"{y}-01-01", f"{y}-12-31")
        parts.append(q(db, f"""
            select m.permno, m.date, abs(m.prc) * m.shrout as mcap
            from crsp.msf m join crsp.stocknames n
              on m.permno = n.permno and m.date between n.namedt and n.nameenddt
            where n.shrcd in (10, 11) and n.exchcd in (1, 2, 3) and m.date between '{a}' and '{b}'
              and m.prc is not null and m.shrout > 0
        """, ["date"]))
        log(f"msf {y}: {len(parts[-1]):,} rows")
    ms = pd.concat(parts, ignore_index=True).dropna().drop_duplicates(["permno", "date"])
    ms["month"] = ms["date"].dt.to_period("M").dt.to_timestamp("M")
    ms["rank"] = ms.groupby("month")["mcap"].rank(ascending=False, method="first")
    rk = ms[(ms["rank"] >= 501) & (ms["rank"] <= 1500)][["permno", "month", "rank", "mcap"]]
    rk.to_parquet(path("ranks.parquet"), index=False)
    log(f"ranks: {len(rk):,} rows, {rk['permno'].nunique():,} permnos; per month {int(rk.groupby('month').size().median())}")
rk = pd.read_parquet(path("ranks.parquet"))
permnos = sorted(set(rk["permno"].astype(int)) | {84398})

if not os.path.exists(path("index.parquet")):
    q(db, f"select date, vwretd, sprtrn from crsp.dsi where date between '{START}' and '{END}'", ["date"]).to_parquet(path("index.parquet"), index=False)
if not os.path.exists(path("ff.parquet")):
    q(db, f"select date, rf from ff.factors_daily where date between '{START}' and '{END}'", ["date"]).to_parquet(path("ff.parquet"), index=False)
if not os.path.exists(path("delist.parquet")):
    q(db, "select permno, dlstdt, dlret from crsp.dsedelist where permno in (%s)" % ",".join(map(str, permnos)),
      ["dlstdt"]).to_parquet(path("delist.parquet"), index=False)

# 2. CRSP daily with closing bid/ask (resumable)
if not os.path.exists(path("dsf.parquet")):
    CH = 200
    for i in range(0, len(permnos), CH):
        pp = path(f"dsf_parts/part_{i // CH:04d}.parquet")
        if os.path.exists(pp):
            continue
        ch = ",".join(map(str, permnos[i:i + CH]))
        q(db, f"select permno, date, openprc, prc, ret, cfacpr, vol, bid, ask, shrout from crsp.dsf "
              f"where permno in ({ch}) and date between '{START}' and '{END}'", ["date"]).to_parquet(pp, index=False)
        log(f"dsf {min(i + CH, len(permnos))}/{len(permnos)} permnos")
    parts = [pd.read_parquet(path(f"dsf_parts/{f}")) for f in sorted(os.listdir(path("dsf_parts")))]
    pd.concat(parts, ignore_index=True).to_parquet(path("dsf.parquet"), index=False)
    log(f"dsf: {sum(len(p) for p in parts):,} rows")

# 3. I/B/E/S announcement dates (same tables and reaction-day rule as T21)
if not os.path.exists(path("events.parquet")):
    days = pd.DatetimeIndex(sorted(pd.read_parquet(path("index.parquet"))["date"].unique()))
    tabs = set(db.list_tables(library="ibes"))
    act_t = "actu_epsus" if "actu_epsus" in tabs else "act_epsus"
    ac = set(db.describe_table(library="ibes", table=act_t)["name"].str.lower())
    a_meas = "and a.measure = 'EPS'" if "measure" in ac else ""
    usfirm = "and a.usfirm = 1" if "usfirm" in ac else ""
    a_pend = "a.pends" if "pends" in ac else "a.fpedats"
    parts = []
    stock = [p for p in permnos if p != 84398]
    for i in range(0, len(stock), 1000):
        ids = ",".join(map(str, stock[i:i + 1000]))
        parts.append(q(db, f"""
            select distinct a.ticker, a.anndats, a.anntims, {a_pend} as pends, l.permno
            from ibes.{act_t} a
            join wrdsapps_link_crsp_ibes.ibcrsphist l
              on a.ticker = l.ticker and a.anndats between l.sdate and l.edate and l.score <= 2
            where a.pdicity = 'QTR' {a_meas} {usfirm}
              and a.anndats between '{START}' and '{END}' and l.permno in ({ids})
        """, ["anndats", "pends"]))
        log(f"events {min(i + 1000, len(stock))}/{len(stock)} permnos")
    ev = pd.concat(parts, ignore_index=True).dropna(subset=["permno"])
    ev = ev.sort_values(["permno", "anndats"]).drop_duplicates(["permno", "anndats"])
    reacts = []
    for r in ev.itertuples(index=False):
        ann = pd.Timestamp(r.anndats)
        t = str(r.anntims or "")[:5]
        j = days.searchsorted(ann)
        if j < len(days) and len(t) == 5 and t >= "16:00" and days[j] == ann:
            j += 1
        reacts.append(days[j] if j < len(days) else pd.NaT)
    ev["react"] = reacts
    ev = ev.dropna(subset=["react"])
    ev.to_parquet(path("events.parquet"), index=False)
    log(f"events ({act_t}): {len(ev):,}; per year {ev['anndats'].dt.year.value_counts().sort_index().to_dict()}")
db.close()
log("DONE. Tell Claude the T29b pull finished.")
