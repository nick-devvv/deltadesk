"""Pull data for T85 (A5 analyst estimate-revision momentum, REV6). Research window by default.

Pre-registration: TradingVault/Research/2026-12-04-t85-prereg.md
Run on the Mac (WRDS_USER, or the user name is read from ~/.pgpass and never printed):
    python3 wrds_lab/pull_t85.py                     # research: I/B/E/S 1994-2021, CRSP 1994-2022-02
    T85_WINDOW=sealed python3 wrds_lab/pull_t85.py   # ONLY after a research pass (2021-2025, CRSP v2)
Output: ~/trading/data/t85[/sealed]/{ibes,link,mcap,dsf_YYYY}.parquet. Safe to re-run.
"""
import datetime as dt
import os

import pandas as pd

WIN = os.environ.get("T85_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t85")
OUT = BASE if WIN == "research" else os.path.join(BASE, "sealed")
os.makedirs(OUT, exist_ok=True)
if WIN == "research":
    I0, I1, M0, M1, D0, D1 = "1994-01-01", "2021-12-31", "1994-01-01", "2021-12-31", "1994-12-01", "2022-02-28"
elif WIN == "sealed":
    if not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed data is pulled only after a research pass")
    I0, I1, M0, M1, D0, D1 = "2021-01-01", "2025-12-31", "2021-01-01", "2025-12-31", "2021-12-01", "2025-12-31"
else:
    raise SystemExit("T85_WINDOW must be research or sealed")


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
    save("ibes", lambda: db.raw_sql(f"""select ticker, statpers, fpedats, meanest, numest from ibes.statsum_epsus
        where measure = 'EPS' and fpi = '1' and usfirm = 1 and statpers between '{I0}' and '{I1}' and meanest is not null""",
        date_cols=["statpers", "fpedats"]))
    save("link", lambda: db.raw_sql("select ticker, permno, sdate, edate, score from wrdsapps.ibcrsphist", date_cols=["sdate", "edate"]))
    if WIN == "research":
        mq = f"""select m.permno, m.date, abs(m.prc) as prc, m.cfacpr, abs(m.prc) * m.shrout as mv from crsp.msf m
            join (select distinct permno from crsp.stocknames where shrcd in (10, 11)) s on s.permno = m.permno
            where m.date between '{M0}' and '{M1}' and m.prc is not null and m.shrout > 0"""
    else:
        mq = f"""select m.permno, m.mthcaldt as date, m.mthprc as prc, m.mthcumfacpr as cfacpr, m.mthcap as mv from crsp.msf_v2 m
            join (select distinct permno from crsp.stocknames where shrcd in (10, 11)) s on s.permno = m.permno
            where m.mthcaldt between '{M0}' and '{M1}' and m.mthcap > 0"""
    mc = save("mcap", lambda: db.raw_sql(mq, date_cols=["date"]))
    mc["rank"] = mc.groupby("date")["mv"].rank(ascending=False)
    keep = sorted(set(mc.loc[mc["rank"] <= 500, "permno"].astype(int)))
    log(f"permnos ever in the top 500: {len(keep):,}")
    plist = ",".join(str(p) for p in keep)
    for y in range(int(D0[:4]), int(D1[:4]) + 1):
        lo, hi = max(D0, f"{y}-01-01"), min(D1, f"{y}-12-31")
        if WIN == "research":
            q = f"""select permno, date, openprc, prc, ret, cfacpr from crsp.dsf
                    where date between '{lo}' and '{hi}' and permno in ({plist})"""
        else:
            q = f"""select permno, dlycaldt as date, dlyopen as openprc, dlyprc as prc, dlyret as ret, dlycumfacpr as cfacpr
                    from crsp.dsf_v2 where dlycaldt between '{lo}' and '{hi}' and permno in ({plist})"""
        save(f"dsf_{y}", lambda q=q: db.raw_sql(q, date_cols=["date"]))
    db.close()
    log("done")


if __name__ == "__main__":
    main()
