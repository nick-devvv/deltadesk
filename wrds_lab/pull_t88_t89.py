"""Pull data for T88 (FOMC-cycle even weeks, SPY) and T89 (Treasury month-end, IEF + TLT): CRSP daily + FF risk-free.

Pre-registrations: TradingVault/Research/2026-12-04-t88-prereg.md and 2026-12-04-t89-prereg.md.
Run on the Mac (WRDS_USER, or the user name is read from ~/.pgpass and never printed):
    python3 wrds_lab/pull_t88_t89.py                          # research: 1994-06..2021-12
    T88_WINDOW=sealed python3 wrds_lab/pull_t88_t89.py        # ONLY after a T88 research pass (CRSP v2, 2021-10..2025-12)
    T89_WINDOW=sealed python3 wrds_lab/pull_t88_t89.py        # ONLY after a T89 research pass
Output: ~/trading/data/t88_t89[/sealed_t88|/sealed_t89]/{dsf,rf}.parquet. Safe to re-run.
"""
import os

BASE = os.path.expanduser("~/trading/data/t88_t89")
TICKERS = ("SPY", "IEF", "TLT")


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
    sealed = [t for t in ("t88", "t89") if os.environ.get(f"{t.upper()}_WINDOW") == "sealed"]
    if sealed:
        t = sealed[0]
        if not os.path.exists(os.path.join(os.path.expanduser(f"~/trading/data/{t}"), "research_pass.flag")):
            raise SystemExit(f"sealed data for {t} is pulled only after its research pass")
        out, d0, d1 = os.path.join(BASE, f"sealed_{t}"), "2021-10-01", "2025-12-31"
    else:
        out, d0, d1 = BASE, "1994-06-01", "2021-12-31"
    os.makedirs(out, exist_ok=True)
    db = connect()
    tick = ",".join(f"'{t}'" for t in TICKERS)
    names = db.raw_sql(f"select distinct permno, ticker from crsp.stocknames where ticker in ({tick}) and shrcd = 73 "
                       f"and nameenddt >= '{d0}'")
    perms = ",".join(str(int(p)) for p in names["permno"])
    if sealed:
        q = f"""select permno, dlycaldt as date, dlyprc as prc, dlyret as ret from crsp.dsf_v2
                where permno in ({perms}) and dlycaldt between '{d0}' and '{d1}'"""
    else:
        q = f"select permno, date, prc, ret from crsp.dsf where permno in ({perms}) and date between '{d0}' and '{d1}'"
    dsf = db.raw_sql(q, date_cols=["date"]).merge(names, on="permno")
    dsf.to_parquet(os.path.join(out, "dsf.parquet"), index=False)
    rf = db.raw_sql(f"select date, rf from ff.factors_daily where date between '{d0}' and '{d1}'", date_cols=["date"])
    rf.to_parquet(os.path.join(out, "rf.parquet"), index=False)
    print(dsf.groupby("ticker")["date"].agg(["min", "max", "count"]).to_string(), "\nrf", rf["date"].min(), rf["date"].max(), len(rf))
    db.close()


if __name__ == "__main__":
    main()
