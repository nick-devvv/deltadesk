"""Pull data for T29 (T21's earnings drift on S&P MidCap 400 + SmallCap 600), RESEARCH window only (1995-2021).

Pre-registration: TradingVault/Research/2026-11-11-t27-t29-prereg.md (run only after Nick approves it).
Sealed 2022-2025 is NOT downloaded here.
Run yourself in Terminal (resumable; roughly 10-30 minutes):
    caffeinate -i python3 ~/trading/deltadesk/wrds_lab/pull_t29.py
Writes ~/trading/data/t29/:
  members.parquet   permno, start, ending, gvkeyx, idx ('400' / '600')  (Compustat idxcst_his + CCM links)
  dsf.parquet       CRSP daily for the members + SPY (openprc, prc, ret, cfacpr, vol, bid, ask)
  index.parquet, ff.parquet, delist.parquet   (trading days, T-bills, delistings)
  events.parquet    I/B/E/S quarterly EPS announcement dates for the members + reaction day
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t29")
START, END = "1995-01-01", "2021-12-31"
KNOWN = {"400": "024248", "600": "030824"}          # Compustat gvkeyx: S&P MidCap 400, S&P SmallCap 600
os.makedirs(OUT, exist_ok=True)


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

# 1. index members (Compustat), linked to CRSP permnos
if not os.path.exists(path("members.parquet")):
    try:
        ix = db.raw_sql("select gvkeyx, conm from comp.idx_index where position('400' in conm) > 0 "
                        "or position('600' in conm) > 0")
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(f"Compustat index tables not available ({type(exc).__name__}). Tell Claude this line: "
                         "T29 switches to its pre-registered fallback (CRSP market-cap ranks 501-1500).")
    pick = {}
    for k, code in KNOWN.items():
        hit = ix[ix["gvkeyx"] == code]
        word = "mid" if k == "400" else "small"
        if len(hit) and word in hit["conm"].iloc[0].lower():
            pick[k] = code
        else:
            m = ix[ix["conm"].str.lower().str.contains("s&p") & ix["conm"].str.lower().str.contains(word)
                   & ix["conm"].str.contains(k)]
            if len(m) != 1:
                raise SystemExit(f"Could not identify the S&P {k} index uniquely. Tell Claude:\n{ix.to_string()}")
            pick[k] = m["gvkeyx"].iloc[0]
    log("indexes: " + ", ".join(f"{k} = {v} ({ix[ix['gvkeyx'] == v]['conm'].iloc[0]})" for k, v in pick.items()))
    cst = q(db, 'select gvkey, iid, gvkeyx, "from" as fromdt, thru from comp.idxcst_his where gvkeyx in (%s)'
            % ",".join(f"'{v}'" for v in pick.values()), ["fromdt", "thru"])
    lnk = None
    for tab in ("crsp.ccmxpf_lnkhist", "crsp_a_ccm.ccmxpf_lnkhist"):
        try:
            lnk = db.raw_sql(f"select gvkey, liid, lpermno, linkdt, linkenddt from {tab} "
                             "where linktype in ('LU', 'LC') and linkprim in ('P', 'C') and lpermno is not null",
                             date_cols=["linkdt", "linkenddt"])
            break
        except Exception as exc:  # noqa: BLE001
            log(f"{tab}: {type(exc).__name__}")
    if lnk is None:
        raise SystemExit("CCM link table not available. Tell Claude this line.")
    far = pd.Timestamp("2099-12-31")
    m = cst.merge(lnk, left_on=["gvkey", "iid"], right_on=["gvkey", "liid"], how="inner")
    m["start"] = m[["fromdt", "linkdt"]].max(axis=1)
    m["ending"] = pd.concat([m["thru"].fillna(far), m["linkenddt"].fillna(far)], axis=1).min(axis=1)
    m = m[(m["start"] <= m["ending"]) & (m["ending"] >= START) & (m["start"] <= END)]
    inv = {v: k for k, v in pick.items()}
    mem = pd.DataFrame({"permno": m["lpermno"].astype(int), "start": m["start"], "ending": m["ending"],
                        "gvkeyx": m["gvkeyx"], "idx": m["gvkeyx"].map(inv)}).drop_duplicates()
    mem.to_parquet(path("members.parquet"), index=False)
    log(f"members: {len(mem):,} spells, {mem['permno'].nunique():,} permnos; unlinked constituent rows "
        f"{len(cst) - cst.merge(lnk, left_on=['gvkey', 'iid'], right_on=['gvkey', 'liid'])[['gvkey', 'iid', 'fromdt']].drop_duplicates().shape[0]:,}")
mem = pd.read_parquet(path("members.parquet"))
permnos = sorted(set(mem["permno"].astype(int)) | {84398})

# 2. calendar, T-bills, delistings
if not os.path.exists(path("index.parquet")):
    q(db, f"select date, vwretd, sprtrn from crsp.dsi where date between '{START}' and '{END}'", ["date"]).to_parquet(path("index.parquet"), index=False)
if not os.path.exists(path("ff.parquet")):
    q(db, f"select date, rf from ff.factors_daily where date between '{START}' and '{END}'", ["date"]).to_parquet(path("ff.parquet"), index=False)
if not os.path.exists(path("delist.parquet")):
    q(db, "select permno, dlstdt, dlret from crsp.dsedelist where permno in (%s)" % ",".join(map(str, permnos)),
      ["dlstdt"]).to_parquet(path("delist.parquet"), index=False)

# 3. CRSP daily (resumable in chunks)
if not os.path.exists(path("dsf.parquet")):
    os.makedirs(path("dsf_parts"), exist_ok=True)
    CH = 150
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

# 4. I/B/E/S announcement dates (same tables and reaction-day rule as T21/T26)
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
log("DONE. Tell Claude the T29 pull finished.")
