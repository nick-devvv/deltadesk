"""Pull the two inputs the T44 sealed run needs that t6_sealed never pulled (2021-2025):
  sso.parquet  date, ret          real SSO daily total return (CRSP dsf, then dsf_v2 where the old table ends)
  spx.parquet  date, spindx, src  S&P 500 level (CRSP dsi; Compustat idx_daily for any days after dsi ends)
  spx_overlap.parquet             CRSP vs Compustat on the days both have, to check they match

Pre-registration: TradingVault/Research/2026-11-11-t44-prereg.md (Amendment A: data only, no rule change).
Run yourself in Terminal (under a minute):
    python3 ~/trading/deltadesk/wrds_lab/pull_t44.py      # -> ~/trading/data/t44/sealed_in/
Writes only to its own folder; t6_sealed is not touched.
"""
import datetime as dt
import os
import time

import pandas as pd
import wrds

OUT = os.path.expanduser("~/trading/data/t44/sealed_in")
START, END = "2021-01-01", "2025-12-31"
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
    raise RuntimeError("query failed 3 times; re-run the script")


db = wrds.Connection(wrds_username=os.environ["WRDS_USER"])
crsp_tables = set(db.list_tables(library="crsp"))

nm = q(db, "select permno, ticker, shrcd, namedt, nameenddt from crsp.stocknames where ticker = 'SSO'")
nm = nm[nm["shrcd"].isin([73, 74])]
if nm.empty:
    raise SystemExit("SSO not found in crsp.stocknames. Tell Claude.")
p = int(nm["permno"].value_counts().index[0])
log(f"SSO permno {p}")

old = q(db, f"select date, ret from crsp.dsf where permno = {p} and date between '{START}' and '{END}'", ["date"])
log(f"SSO old dsf rows {len(old)}, last {old['date'].max() if len(old) else None}")
parts = [old]
if "dsf_v2" in crsp_tables and (old.empty or old["date"].max() < pd.Timestamp(END) - pd.Timedelta(days=10)):
    last = old["date"].max() if len(old) else pd.Timestamp(START)
    v2 = q(db, f"select dlycaldt as date, dlyret as ret from crsp.dsf_v2 where permno = {p} "
               f"and dlycaldt > '{last:%Y-%m-%d}' and dlycaldt <= '{END}'", ["date"])
    log(f"SSO dsf_v2 rows {len(v2)}, last {v2['date'].max() if len(v2) else None}")
    parts.append(v2)
sso = pd.concat(parts, ignore_index=True).drop_duplicates("date").sort_values("date")
sso.to_parquet(os.path.join(OUT, "sso.parquet"), index=False)

dsi = q(db, f"select date, spindx from crsp.dsi where date between '{START}' and '{END}'", ["date"])
dsi["src"] = "crsp_dsi"
log(f"CRSP dsi rows {len(dsi)}, last {dsi['date'].max() if len(dsi) else None}")
ix = q(db, "select gvkeyx, conm from comp.idx_index where position('S&P 500 Comp' in conm) > 0")  # no percent sign: the driver reads it as a placeholder
log("Compustat S&P 500 candidates: " + "; ".join(f"{a} {b}" for a, b in ix.values.tolist()))
g = "000003" if "000003" in set(ix["gvkeyx"]) else (ix["gvkeyx"].iloc[0] if len(ix) else None)
spx = dsi
if g:
    cp = q(db, f"select datadate as date, prccd as spindx from comp.idx_daily where gvkeyx = '{g}' "
               f"and datadate between '{START}' and '{END}'", ["date"])
    cp["src"] = "compustat_" + g
    log(f"Compustat {g} rows {len(cp)}, last {cp['date'].max() if len(cp) else None}")
    both = dsi.merge(cp, on="date", suffixes=("_crsp", "_comp"))
    both.to_parquet(os.path.join(OUT, "spx_overlap.parquet"), index=False)
    if len(both):
        log(f"overlap days {len(both)}, largest gap {float((both['spindx_crsp'] / both['spindx_comp'] - 1).abs().max()):.6f}")
    tail = cp[cp["date"] > (dsi["date"].max() if len(dsi) else pd.Timestamp("1900-01-01"))]
    spx = pd.concat([dsi, tail], ignore_index=True)
spx = spx.dropna(subset=["spindx"]).sort_values("date")
spx.to_parquet(os.path.join(OUT, "spx.parquet"), index=False)
db.close()
log(f"spx rows {len(spx)}, {spx['date'].min():%Y-%m-%d}..{spx['date'].max():%Y-%m-%d}; sources {spx['src'].value_counts().to_dict()}")
log("DONE. Tell Claude the T44 pull finished.")
