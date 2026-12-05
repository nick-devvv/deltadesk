"""Pull data for T95 (cross-sectional ML stock book, Alpha158-style factors): CRSP month-end universe + daily OHLCV.

Pre-registration: TradingVault/Research/2026-12-04-t95-prereg.md
Research: 1991-09 .. 2021-12 (legacy CRSP). Sealed (T95_WINDOW=sealed, only after research_pass.flag): CRSP v2,
2021-09 .. 2025-12 (written after the research pass; same universe and fields).
Universe: each month-end, common stocks (share code 10, 11), close >= $5, the 1,000 largest by price x shares.
Daily: open, high (askhi), low (bidlo), close, volume, return, price/share adjustment factors, for every permno that
is ever in the universe, from 1991-09 (60-day factor lookback before the first 1992 month-end).
Run on the Mac with the system python that has the wrds package (WRDS_USER, or read from ~/.pgpass; never printed):
    /usr/bin/python3 wrds_lab/pull_t95.py
Output (outside git): ~/trading/data/t95/{universe.parquet, dsf.parquet}. Safe to re-run (skips finished parts).
"""
import os

import pandas as pd

BASE = os.path.expanduser("~/trading/data/t95")
WIN = os.environ.get("T95_WINDOW", "research")
TOP, MIN_PX = 1000, 5.0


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
    if WIN != "research" and not os.path.exists(os.path.join(BASE, "research_pass.flag")):
        raise SystemExit("sealed data is pulled only after a research pass")
    if WIN != "research":
        return sealed()
    os.makedirs(BASE, exist_ok=True)
    db = connect()
    up = os.path.join(BASE, "universe.parquet")
    if not os.path.exists(up):
        m = db.raw_sql("""select a.permno, a.date, abs(a.prc) as p, a.shrout from crsp.msf a
                          join crsp.msenames b on a.permno = b.permno
                           and a.date between b.namedt and coalesce(b.nameendt, '2099-12-31')
                          where b.shrcd in (10, 11) and a.date between '1991-12-01' and '2021-12-31'
                            and a.prc is not null and a.shrout is not null""", date_cols=["date"])
        m = m.drop_duplicates(["permno", "date"])
        m = m[m["p"] >= MIN_PX].copy()
        m["mcap"] = m["p"] * m["shrout"]
        m["rk"] = m.groupby("date")["mcap"].rank(ascending=False, method="first")
        m = m[m["rk"] <= TOP]
        m.to_parquet(up, index=False)
        print(f"universe: {m['date'].nunique()} month-ends, {m['permno'].nunique()} permnos", flush=True)
    uni = pd.read_parquet(up)
    perms = sorted(uni["permno"].astype(int).unique())
    parts = []
    for k in range(0, len(perms), 400):
        pp = os.path.join(BASE, f"dsf_part{k // 400:03d}.parquet")
        if not os.path.exists(pp):
            ids = ",".join(str(p) for p in perms[k:k + 400])
            d = db.raw_sql(f"""select permno, date, openprc, askhi, bidlo, prc, vol, ret, cfacpr, cfacshr from crsp.dsf
                               where permno in ({ids}) and date between '1991-09-01' and '2021-12-31'""", date_cols=["date"])
            d.to_parquet(pp + ".tmp", index=False)
            os.replace(pp + ".tmp", pp)
            print(f"daily part {k // 400}: {len(d)} rows", flush=True)
        parts.append(pp)
    dsf = pd.concat([pd.read_parquet(p) for p in parts], ignore_index=True)
    dsf.to_parquet(os.path.join(BASE, "dsf.parquet"), index=False)
    print(f"dsf: {len(dsf)} rows, {dsf['date'].min()} .. {dsf['date'].max()}", flush=True)
    db.close()


def sealed():
    """Sealed window, CRSP v2 only (2021-09 .. 2025-12), so one adjustment basis covers each 61-day factor window."""
    out = os.path.join(BASE, "sealed")
    os.makedirs(out, exist_ok=True)
    db = connect()
    # crsp.stocknames (the share-code source) ends 2024-12-31: after a permno's last name record, its last share code
    # carries forward. Permnos first listed after 2024 have no share code there and are left out (disclosed).
    up = os.path.join(out, "universe2.parquet")
    if not os.path.exists(up):
        m = db.raw_sql("""select m.permno, m.mthcaldt as date, abs(m.mthprc) as p, m.mthcap as mcap from crsp.msf_v2 m
                          join crsp.stocknames s on s.permno = m.permno
                           and m.mthcaldt >= s.namedt
                           and (m.mthcaldt <= s.nameenddt
                                or s.nameenddt = (select max(x.nameenddt) from crsp.stocknames x where x.permno = s.permno))
                          where s.shrcd in (10, 11) and m.mthcaldt between '2021-12-01' and '2025-12-31'
                            and m.mthprc is not null and m.mthcap > 0""", date_cols=["date"])
        m = m.drop_duplicates(["permno", "date"])
        m = m[m["p"] >= MIN_PX].copy()
        m["rk"] = m.groupby("date")["mcap"].rank(ascending=False, method="first")
        m = m[m["rk"] <= TOP]
        m.to_parquet(up, index=False)
        print(f"sealed universe: {m['date'].nunique()} month-ends, {m['permno'].nunique()} permnos", flush=True)
    uni = pd.read_parquet(up)
    perms = sorted(uni["permno"].astype(int).unique())
    parts = []
    for k in range(0, len(perms), 400):
        pp = os.path.join(out, f"dsf2_part{k // 400:03d}.parquet")
        if not os.path.exists(pp):
            ids = ",".join(str(p) for p in perms[k:k + 400])
            d = db.raw_sql(f"""select permno, dlycaldt as date, dlyopen as openprc, dlyhigh as askhi, dlylow as bidlo,
                               dlyprc as prc, dlyvol as vol, dlyret as ret, dlycumfacpr as cfacpr, dlycumfacshr as cfacshr
                               from crsp.dsf_v2 where permno in ({ids}) and dlycaldt between '2021-09-01' and '2025-12-31'""",
                           date_cols=["date"])
            d.to_parquet(pp + ".tmp", index=False)
            os.replace(pp + ".tmp", pp)
        parts.append(pp)
    dsf = pd.concat([pd.read_parquet(p) for p in parts], ignore_index=True)
    dsf.to_parquet(os.path.join(out, "dsf2.parquet"), index=False)
    print(f"sealed dsf: {len(dsf)} rows, {dsf['date'].min()} .. {dsf['date'].max()}", flush=True)
    db.close()


if __name__ == "__main__":
    main()
