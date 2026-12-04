"""Pull data for T84 (A4 merger arbitrage on cash tender offers, SC TO-T). Research window by default.

Pre-registration: TradingVault/Research/2026-12-04-t84-prereg.md
Run on the Mac (WRDS_USER, or the user name is read from ~/.pgpass and never printed):
    python3 wrds_lab/pull_t84.py                     # research: filings 2002-2021, CRSP 2002-11..2022-09
    T84_WINDOW=sealed python3 wrds_lab/pull_t84.py   # ONLY after a research pass: filings 2021-2025
Output: ~/trading/data/t84[/sealed]/{filings,link,names,mcap,dsf_YYYY,delist}.parquet. Safe to re-run.
"""
import datetime as dt
import os

import pandas as pd

WIN = os.environ.get("T84_WINDOW", "research")
BASE = os.path.expanduser("~/trading/data/t84")
OUT = BASE if WIN == "research" else os.path.join(BASE, "sealed")
os.makedirs(OUT, exist_ok=True)
if WIN == "research":
    F0, F1, D0, D1 = "2002-01-01", "2021-12-31", "2002-11-01", "2022-09-30"
elif WIN == "sealed":
    if not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed data is pulled only after a research pass")
    F0, F1, D0, D1 = "2021-01-01", "2025-12-31", "2021-01-01", "2025-12-31"
else:
    raise SystemExit("T84_WINDOW must be research or sealed")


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
    fl = save("filings", lambda: db.raw_sql(f"""
        select f.accession, f.filing_date, f.acceptance, r.cik
        from wrds_sec_search.filing f
        join wrds_sec_search.registrant r on r.accession = f.accession
        where f.form = 'SC TO-T' and r.role = 'SUBJECT COMPANY' and f.filing_date between '{F0}' and '{F1}'""",
        date_cols=["filing_date", "acceptance"]))
    save("company", lambda: db.raw_sql("select gvkey, cik from comp.company where cik is not null"))
    link = save("link", lambda: db.raw_sql("""select gvkey, lpermno, linkdt, linkenddt, linktype, linkprim
        from crsp.ccmxpf_lnkhist where linktype in ('LC', 'LU') and linkprim in ('P', 'C')""", date_cols=["linkdt", "linkenddt"]))
    save("names", lambda: db.raw_sql("select permno, namedt, nameenddt, shrcd from crsp.stocknames", date_cols=["namedt", "nameenddt"]))
    if WIN == "research":
        mq = f"""select m.permno, m.date, abs(m.prc) * m.shrout as mv from crsp.msf m
        join (select distinct permno from crsp.stocknames where shrcd in (10, 11)) s on s.permno = m.permno
        where m.date between '{D0}' and '{D1}' and m.prc is not null and m.shrout > 0"""
    else:   # Amendment A: CRSP v2 for the sealed window (legacy files stop at 2024-12-31)
        mq = f"""select m.permno, m.mthcaldt as date, m.mthcap as mv from crsp.msf_v2 m
        join (select distinct permno from crsp.stocknames where shrcd in (10, 11)) s on s.permno = m.permno
        where m.mthcaldt between '{D0}' and '{D1}' and m.mthcap > 0"""
    mc = save("mcap", lambda: db.raw_sql(mq, date_cols=["date"]))
    mc["rank"] = mc.groupby("date")["mv"].rank(ascending=False)
    ciks = set(fl["cik"].astype(str).str.lstrip("0"))
    comp = pd.read_parquet(os.path.join(OUT, "company.parquet"))
    gv = set(comp.loc[comp["cik"].astype(str).str.lstrip("0").isin(ciks), "gvkey"])
    tgt = set(link.loc[link["gvkey"].isin(gv), "lpermno"].dropna().astype(int))
    keep = sorted(tgt | set(mc.loc[mc["rank"] <= 1000, "permno"].astype(int)))
    log(f"targets (linked permnos): {len(tgt):,}; permnos pulled: {len(keep):,}")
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
    if WIN == "research":
        dq = f"""select permno, dlstdt, dlret, dlstcd from crsp.dsedelist
        where dlstdt between '{D0}' and '{D1}' and permno in ({plist})"""
    else:
        dq = f"""select permno, delistingdt as dlstdt, delret as dlret, delreasontype as dlstcd from crsp.stkdelists
        where delistingdt between '{D0}' and '{D1}' and permno in ({plist})"""
    save("delist", lambda: db.raw_sql(dq, date_cols=["dlstdt"]))
    db.close()
    log("done")


if __name__ == "__main__":
    main()
