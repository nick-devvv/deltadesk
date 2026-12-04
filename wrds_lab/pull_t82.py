"""Pull data for T82 (A1 insider cluster buys). Research window only unless T82_WINDOW=sealed.

Pre-registration: TradingVault/Research/2026-12-04-t82-prereg.md
Run on the Mac (uses the saved ~/.pgpass login; set WRDS_USER or it is read from ~/.pgpass, never printed):
    python3 wrds_lab/pull_t82.py            # research: purchases 2002-06..2021, CRSP 2002-11..2022-02
    T82_WINDOW=sealed python3 wrds_lab/pull_t82.py   # ONLY after a research pass: 2021-06..2025
Output: ~/trading/data/t82[/sealed]/{buys,names,mcap,dsf_YYYY,delist}.parquet. Safe to re-run (finished files skipped).
"""
import datetime as dt
import os

import pandas as pd

WIN = os.environ.get("T82_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t82")
OUT = BASE if WIN == "research" else os.path.join(BASE, "sealed")
os.makedirs(OUT, exist_ok=True)
if WIN == "research":
    BUY_FROM, BUY_TO, MC_FROM, MC_TO, D_FROM, D_TO = "2002-06-01", "2021-12-31", "2002-11-01", "2021-12-31", "2002-11-01", "2022-02-28"
elif WIN == "sealed":
    if not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed data is pulled only after a research pass")
    BUY_FROM, BUY_TO, MC_FROM, MC_TO, D_FROM, D_TO = "2021-11-01", "2025-12-31", "2021-11-01", "2025-12-31", "2021-11-01", "2025-12-31"
else:
    raise SystemExit("T82_WINDOW must be research or sealed")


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


def save(name, fn):
    p = os.path.join(OUT, f"{name}.parquet")
    if os.path.exists(p):
        log(f"{name}: exists, skipped")
        return pd.read_parquet(p)
    df = fn()
    df.to_parquet(p, index=False)
    log(f"{name}: {len(df):,} rows")
    return df


def main():
    db = connect()
    dsf_tab = "crsp.dsf"
    save("buys", lambda: db.raw_sql(f"""
        select personid, cusip6, cusip2, trandate, secdate, fdate, shares, tprice, cleanse, rolecode1
        from tr_insiders.table1
        where trancode = 'P' and acqdisp = 'A' and formtype = '4' and cleanse in ('R', 'H')
          and tprice > 0 and shares > 0 and trandate between '{BUY_FROM}' and '{BUY_TO}'""", date_cols=["trandate", "secdate", "fdate"]))
    save("names", lambda: db.raw_sql("""select permno, ncusip, namedt, nameenddt, shrcd, exchcd from crsp.stocknames
        where shrcd in (10, 11)""", date_cols=["namedt", "nameenddt"]))
    mc = save("mcap", lambda: db.raw_sql(f"""
        select m.permno, m.date, abs(m.prc) * m.shrout as mv from crsp.msf m
        join (select distinct permno from crsp.stocknames where shrcd in (10, 11)) s on s.permno = m.permno
        where m.date between '{MC_FROM}' and '{MC_TO}' and m.prc is not null and m.shrout > 0""", date_cols=["date"]))
    mc["rank"] = mc.groupby("date")["mv"].rank(ascending=False)
    keep = sorted(set(mc.loc[mc["rank"] <= 1000, "permno"].astype(int)) | {84398})
    log(f"permnos ever in the top 1,000: {len(keep):,}")
    plist = ",".join(str(p) for p in keep)
    for y in range(int(D_FROM[:4]), int(D_TO[:4]) + 1):
        lo, hi = max(D_FROM, f"{y}-01-01"), min(D_TO, f"{y}-12-31")
        tab = dsf_tab if y <= 2024 else "crsp.dsf_v2"
        if y <= 2024:
            q = f"""select permno, date, openprc, prc, ret, cfacpr from {tab}
                    where date between '{lo}' and '{hi}' and permno in ({plist})"""
        else:
            q = f"""select permno, dlycaldt as date, dlyopen as openprc, dlyprc as prc, dlyret as ret, dlycumfacpr as cfacpr
                    from {tab} where dlycaldt between '{lo}' and '{hi}' and permno in ({plist})"""
        save(f"dsf_{y}", lambda q=q: db.raw_sql(q, date_cols=["date"]))
    save("delist", lambda: db.raw_sql(f"""select permno, dlstdt, dlret from crsp.dsedelist
        where dlstdt between '{D_FROM}' and '{D_TO}' and permno in ({plist})""", date_cols=["dlstdt"]))
    db.close()
    log("done")


if __name__ == "__main__":
    main()
