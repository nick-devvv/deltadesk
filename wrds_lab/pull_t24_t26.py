"""Pull WRDS data for T24/T25 (calls on T21/T23a and T6 R2 signals) and T26 (SUE drift). Research window only.

Pre-registration: TradingVault/Research/2026-11-11-t24-t26-prereg.md (approved by Nick 2026-11-11).
Run yourself in Terminal (uses your saved ~/.pgpass; roughly 30-90 minutes; safe to re-run, finished parts are skipped):
    python3 ~/trading/deltadesk/wrds_lab/pull_t24_t26.py
Needs ~/trading/data/t24/requests.parquet (made by prep_t24_t26.py; already there).
Writes ~/trading/data/t24/: secids.parquet, chains_YYYY.parquet, picks.parquet, paths_YYYY.parquet, coverage.txt
       ~/trading/data/t26/: ibes_actuals.parquet, ibes_consensus.parquet
Contract pick (prereg): nearest expiry >= min_dte calendar days; among its calls with bid > 0 and a delta, delta closest
to the target (tie: lower strike). The liquidity filter is applied later in the backtest.
"""
import datetime as dt
import os
import sys
import time

import pandas as pd
import wrds

DATA = os.path.expanduser("~/trading/data")
O24, O26 = os.path.join(DATA, "t24"), os.path.join(DATA, "t26")
os.makedirs(O24, exist_ok=True)
os.makedirs(O26, exist_ok=True)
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
    raise RuntimeError("query failed 3 times; re-run the script (finished parts are kept)")


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
req = pd.read_parquet(os.path.join(O24, "requests.parquet"))
req["entry"] = pd.to_datetime(req["entry"])
req["exit_max"] = pd.to_datetime(req["exit_max"])
log(f"{len(req):,} option requests")

# ------------------------------------------------ 0. coverage (for the sealed window later)
cov = os.path.join(O24, "coverage.txt")
if not os.path.exists(cov):
    tabs = set(db.list_tables(library="optionm"))
    last = max(int(t[6:]) for t in tabs if t.startswith("opprcd") and t[6:].isdigit())
    mx = q(db, f"select max(date) as d from optionm.opprcd{last}")["d"].iloc[0]
    open(cov, "w").write(f"OptionMetrics opprcd tables up to {last}; last date {mx}\n")
log(open(cov).read().strip())

# ------------------------------------------------ 1. permno -> secid (OptionMetrics link, score 1)
sp = os.path.join(O24, "secids.parquet")
if not os.path.exists(sp):
    perms = sorted(req["permno"].unique())
    link = q(db, "select permno, secid, sdate, edate, score from wrdsapps_link_crsp_optionm.opcrsphist where permno in (%s)"
             % ",".join(map(str, perms)), ["sdate", "edate"])
    link.to_parquet(sp, index=False)
link = pd.read_parquet(sp)
link = link[link["score"] == 1]
m = req.merge(link, on="permno", how="left")
m = m[(m["entry"] >= m["sdate"]) & (m["entry"] <= m["edate"])].drop_duplicates("req_id")
req = req.merge(m[["req_id", "secid"]], on="req_id", how="left")
log(f"requests with an OptionMetrics secid: {req['secid'].notna().sum():,} of {len(req):,}")
rq = req.dropna(subset=["secid"]).copy()
rq["secid"] = rq["secid"].astype(int)

# ------------------------------------------------ 2. chains on entry days (calls, nearest eligible expiries)
pairs = rq[["secid", "entry", "min_dte"]].drop_duplicates()
pairs["year"] = pairs["entry"].dt.year
for year, grp in pairs.groupby("year"):
    out = os.path.join(O24, f"chains_{year}.parquet")
    if os.path.exists(out):
        continue
    parts = []
    for i in range(0, len(grp), CHUNK):
        ch = grp.iloc[i:i + CHUNK]
        vals = ",".join(f"({int(s)}, DATE '{d:%Y-%m-%d}', {int(n)})" for s, d, n in zip(ch["secid"], ch["entry"], ch["min_dte"]))
        parts.append(q(db, f"""
            with v(secid, d, n) as (values {vals})
            select o.secid, o.date, v.n as min_dte, o.exdate, o.strike_price, o.best_bid, o.best_offer, o.open_interest,
                   o.delta, o.impl_volatility, o.optionid
            from optionm.opprcd{year} o join v on o.secid = v.secid and o.date = v.d
            where o.cp_flag = 'C' and o.exdate >= v.d + v.n and o.exdate <= v.d + v.n + 70
              and o.best_bid > 0 and o.delta is not null and o.delta between 0.2 and 0.98
        """, ["date", "exdate"]))
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    df.to_parquet(out, index=False)
    log(f"chains {year}: {len(df):,} rows")

# ------------------------------------------------ 3. pick the contract (prereg rule)
pk = os.path.join(O24, "picks.parquet")
if not os.path.exists(pk):
    ch = pd.concat([pd.read_parquet(os.path.join(O24, f)) for f in sorted(os.listdir(O24)) if f.startswith("chains_")],
                   ignore_index=True)
    ch = ch.rename(columns={"date": "entry"})
    mm = rq.merge(ch, on=["secid", "entry", "min_dte"], how="inner")
    first = mm.groupby("req_id")["exdate"].transform("min")
    mm = mm[mm["exdate"] == first].copy()
    mm["dd"] = (mm["delta"] - mm["target_delta"]).abs()
    mm = mm.sort_values(["req_id", "dd", "strike_price"]).drop_duplicates("req_id")
    mm.to_parquet(pk, index=False)
    log(f"picked contracts: {len(mm):,} of {len(rq):,} requests")
picks = pd.read_parquet(pk)

# ------------------------------------------------ 4. the picked contract's quotes from entry to exit_max
pp = picks[["optionid", "entry", "exit_max"]].drop_duplicates()
spans = []
for y in range(int(pp["entry"].dt.year.min()), int(pp["exit_max"].dt.year.max()) + 1):
    s = pp[(pp["entry"].dt.year <= y) & (pp["exit_max"].dt.year >= y)].copy()
    s["year"] = y
    spans.append(s)
spans = pd.concat(spans, ignore_index=True)
for year, grp in spans.groupby("year"):
    out = os.path.join(O24, f"paths_{year}.parquet")
    if os.path.exists(out):
        continue
    parts = []
    for i in range(0, len(grp), CHUNK):
        ch = grp.iloc[i:i + CHUNK]
        vals = ",".join(f"({int(o)}, DATE '{a:%Y-%m-%d}', DATE '{b:%Y-%m-%d}')" for o, a, b in zip(ch["optionid"], ch["entry"], ch["exit_max"]))
        parts.append(q(db, f"""
            with v(oid, a, b) as (values {vals})
            select distinct o.optionid, o.date, o.best_bid, o.best_offer, o.open_interest, o.delta
            from optionm.opprcd{year} o join v on o.optionid = v.oid and o.date between v.a and v.b
        """, ["date"]))
    df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    df.to_parquet(out, index=False)
    log(f"paths {year}: {len(df):,} rows")

# ------------------------------------------------ 5. I/B/E/S actuals + consensus for T26 (research years)
ev = pd.read_parquet(os.path.join(DATA, "i01", "events.parquet")).dropna(subset=["permno", "ticker", "anndats", "pends"])
ev["permno"] = ev["permno"].astype(int)
spl = pd.read_parquet(os.path.join(DATA, "t56", "sp500.parquet"))
ev = ev[ev["permno"].isin(set(spl["permno"].astype(int)))]
ev["anndats"] = pd.to_datetime(ev["anndats"])
ev["pends"] = pd.to_datetime(ev["pends"])
ev = ev[(ev["anndats"] >= "1995-01-01") & (ev["anndats"] <= "2021-12-31")].drop_duplicates(["ticker", "anndats", "pends"])
tabs = set(db.list_tables(library="ibes"))
if "statsumu_epsus" in tabs and "actu_epsus" in tabs:
    act_t, sum_t, kind = "actu_epsus", "statsumu_epsus", "unadjusted"
else:
    act_t, sum_t, kind = "act_epsus", "statsum_epsus", "split-adjusted (unadjusted tables not found)"
log(f"I/B/E/S: {len(ev):,} S&P events; actuals ibes.{act_t}, consensus ibes.{sum_t} ({kind})")
ac = set(db.describe_table(library="ibes", table=act_t)["name"].str.lower())
sc = set(db.describe_table(library="ibes", table=sum_t)["name"].str.lower())
a_meas = "and a.measure = 'EPS'" if "measure" in ac else ""
s_meas = "and s.measure = 'EPS'" if "measure" in sc else ""
a_pend = "a.pends" if "pends" in ac else "a.fpedats"
out_a, out_s = os.path.join(O26, "ibes_actuals.parquet"), os.path.join(O26, "ibes_consensus.parquet")
if not os.path.exists(out_a):
    parts = []
    for i in range(0, len(ev), CHUNK):
        ch = ev.iloc[i:i + CHUNK]
        vals = ",".join(f"('{t}', DATE '{a:%Y-%m-%d}', DATE '{p:%Y-%m-%d}')" for t, a, p in zip(ch["ticker"].str.replace("'", "''"), ch["anndats"], ch["pends"]))
        parts.append(q(db, f"""
            with v(t, a, p) as (values {vals})
            select a.ticker, a.anndats, {a_pend} as pends, a.value
            from ibes.{act_t} a join v on a.ticker = v.t and a.anndats = v.a and {a_pend} = v.p
            where a.pdicity = 'QTR' {a_meas}
        """, ["anndats", "pends"]))
    pd.concat(parts, ignore_index=True).to_parquet(out_a, index=False)
    log(f"actuals: {len(pd.read_parquet(out_a)):,} rows")
if not os.path.exists(out_s):
    parts = []
    for i in range(0, len(ev), CHUNK):
        ch = ev.iloc[i:i + CHUNK]
        vals = ",".join(f"('{t}', DATE '{a:%Y-%m-%d}', DATE '{p:%Y-%m-%d}')" for t, a, p in zip(ch["ticker"].str.replace("'", "''"), ch["anndats"], ch["pends"]))
        parts.append(q(db, f"""
            with v(t, a, p) as (values {vals})
            select s.ticker, v.a as anndats, s.fpedats as pends, s.statpers, s.numest, s.medest, s.meanest
            from ibes.{sum_t} s join v on s.ticker = v.t and s.fpedats = v.p
            where s.fpi = '6' {s_meas} and s.statpers < v.a and s.statpers >= v.a - 120
        """, ["anndats", "pends", "statpers"]))
    df = pd.concat(parts, ignore_index=True)
    df = df.sort_values("statpers").drop_duplicates(["ticker", "anndats", "pends"], keep="last")
    df["kind"] = kind
    df.to_parquet(out_s, index=False)
    log(f"consensus: {len(df):,} rows")

db.close()
log("DONE. Tell Claude the T24-T26 pull finished.")
sys.exit(0)
