"""Pull data for T90 (front-running 60/40 rebalancers, SPY vs IEF): CRSP daily open, close, total return.

Pre-registration: TradingVault/Research/2026-12-04-t90-prereg.md
Run on the Mac (WRDS_USER, or the user name is read from ~/.pgpass and never printed):
    python3 wrds_lab/pull_t90.py                       # research: 2002-07..2021-12
    T90_WINDOW=sealed python3 wrds_lab/pull_t90.py     # ONLY after a research pass (CRSP v2, 2021-06..2025-12)
Output: ~/trading/data/t90[/sealed]/dsf.parquet. Safe to re-run.
"""
import os

BASE = os.path.expanduser("~/trading/data/t90")
WIN = os.environ.get("T90_WINDOW", "research")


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


def main():
    if WIN == "sealed":
        if not os.path.exists(os.path.join(BASE, "research_pass.flag")):
            raise SystemExit("sealed data is pulled only after a research pass")
        out, d0, d1 = os.path.join(BASE, "sealed"), "2021-06-01", "2025-12-31"
    else:
        out, d0, d1 = BASE, "2002-07-01", "2021-12-31"
    os.makedirs(out, exist_ok=True)
    db = connect()
    names = db.raw_sql(f"select distinct permno, ticker from crsp.stocknames where ticker in ('SPY', 'IEF') and shrcd = 73 "
                       f"and nameenddt >= '{d0}'")
    perms = ",".join(str(int(p)) for p in names["permno"])
    if WIN == "sealed":
        q = f"""select permno, dlycaldt as date, dlyopen as openprc, dlyprc as prc, dlyret as ret from crsp.dsf_v2
                where permno in ({perms}) and dlycaldt between '{d0}' and '{d1}'"""
    else:
        q = f"""select permno, date, openprc, prc, ret from crsp.dsf
                where permno in ({perms}) and date between '{d0}' and '{d1}'"""
    dsf = db.raw_sql(q, date_cols=["date"]).merge(names, on="permno")
    dsf.to_parquet(os.path.join(out, "dsf.parquet"), index=False)
    print(dsf.groupby("ticker")["date"].agg(["min", "max", "count"]).to_string())
    db.close()


if __name__ == "__main__":
    main()
