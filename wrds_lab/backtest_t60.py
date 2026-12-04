"""T60: stock trend following (Zarattini, Pagani & Wilcox 2025), S&P 500 point-in-time version.
Pre-registration: TradingVault/Research/2026-11-12-t60-prereg.md (written before the data was pulled).
Steps (each fits one call):  prep | book | rand A B | research
"""
import json
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.normpath(os.path.join(HERE, "..", "..", "data"))
D56, D60 = os.path.join(DATA, "t56"), os.path.join(DATA, "t60")
SIG_START, SIG_END = pd.Timestamp("1997-01-02"), pd.Timestamp("2021-12-31")
FEE, VOL_TGT, FLOOR, ATR_N, MULT, NRAND, NBOOT = 0.0005, 0.30, 33, 42, 10, 100, 2000
SPY = 84398
CACHE = os.path.join(D60, "cache_research.npz")


# ----------------------------------------------------------------------------------------- data
def prep():
    t0 = time.time()
    days = pd.DatetimeIndex(sorted(pd.read_parquet(os.path.join(D56, "index.parquet"))["date"].unique()))
    days = days[days <= SIG_END]
    sp = pd.read_parquet(os.path.join(D56, "sp500.parquet"))
    sp["permno"] = sp["permno"].astype(int)
    dsf = pd.read_parquet(os.path.join(D56, "dsf.parquet"), columns=["permno", "date", "openprc", "prc", "ret", "cfacpr", "vol"])
    dsf["permno"] = dsf["permno"].astype(int)
    dsf = dsf[dsf["permno"].isin(set(sp["permno"]))].drop_duplicates(["permno", "date"])
    hl = pd.concat([pd.read_parquet(os.path.join(D60, f"hl_{y}.parquet"), columns=["permno", "date", "askhi", "bidlo"])
                    for y in (1995, 2000, 2005, 2010, 2015, 2020)], ignore_index=True)
    hl["permno"] = hl["permno"].astype(int)
    dsf = dsf.merge(hl.drop_duplicates(["permno", "date"]), on=["permno", "date"], how="left")
    names = sorted(set(dsf["permno"]))
    for c in ("openprc", "prc", "ret", "cfacpr", "vol", "askhi", "bidlo"):
        dsf[c] = pd.to_numeric(dsf[c], errors="coerce").astype("float64")

    def pv(col):
        return dsf.pivot(index="date", columns="permno", values=col).reindex(index=days, columns=names)
    rawc, rawo, ret, cf, vol = pv("prc").abs(), pv("openprc").abs(), pv("ret"), pv("cfacpr"), pv("vol")
    hi, lo = pv("askhi").abs(), pv("bidlo").abs()
    rawc, rawo = rawc.where(rawc > 0), rawo.where(rawo > 0)
    cf = cf.where(cf > 0)
    A = rawc / cf                                                     # split-adjusted close
    cp = A.shift(1) * cf                                              # yesterday's close in today's share units
    H = np.fmax(hi.where(hi > 0), rawc)
    L = np.fmin(lo.where(lo > 0), rawc)
    tr = np.fmax(H, cp) - np.fmin(L, cp)
    q = tr / rawc
    atrr = (q * A).rolling(ATR_N, min_periods=ATR_N).mean() / A       # ATR42 / close, split-consistent
    sig = ret.rolling(ATR_N, min_periods=ATR_N).std() * np.sqrt(252)
    dv = (rawc * vol.fillna(0.0)).rolling(ATR_N, min_periods=ATR_N).mean()
    have = rawc.notna()
    tri = (1 + ret.where(have).fillna(0.0)).cumprod().where(have)     # total-return index, 1994-12-30 = 1
    pre = pd.read_parquet(os.path.join(D60, "ath_pre1995.parquet"))
    pre["permno"] = pre["permno"].astype(int)
    pre = pre[pd.to_datetime(pre["last_date"]) >= pd.Timestamp("1994-12-23")]
    init = pd.Series(np.exp(pre["maxlc"].astype(float) - pre["lastlc"].astype(float)).values, index=pre["permno"]).reindex(names)
    ath_prev = tri.cummax().shift(1).ffill()
    ath_prev = np.fmax(ath_prev, pd.DataFrame(np.tile(init.to_numpy(), (len(days), 1)), index=days, columns=names))
    mem = np.zeros((len(days), len(names)), bool)
    col = {p: j for j, p in enumerate(names)}
    dv_ = days.values
    for r in sp.itertuples():
        if r.permno in col:
            mem[:, col[r.permno]] |= (dv_ >= np.datetime64(r.start)) & (dv_ <= np.datetime64(r.ending))
    elig = (mem & (rawc > 10).to_numpy() & (dv > 1e6).to_numpy() & np.isfinite(atrr.to_numpy()) & (atrr < 1).to_numpy()
            & np.isfinite(sig.to_numpy()) & (sig > 0).to_numpy() & np.isfinite(tri.to_numpy()))
    entry = elig & (tri.to_numpy() >= ath_prev.to_numpy())
    valid = have.to_numpy()
    lastv = np.array([np.flatnonzero(valid[:, k])[-1] if valid[:, k].any() else -1 for k in range(len(names))])
    dl = pd.read_parquet(os.path.join(D56, "delist.parquet"))
    dl = {int(r.permno): float(r.dlret) for r in dl.itertuples() if pd.notna(r.dlret)}
    fm = np.r_[True, days.month[1:] != days.month[:-1]]
    f32 = lambda x: np.asarray(x, dtype=np.float32)  # noqa: E731
    np.savez(CACHE, days=days.values.astype("datetime64[ns]"), names=np.array(names), rawo=f32(rawo), rawc=f32(rawc),
             ret=f32(ret), tri=f32(tri), atrr=f32(atrr), sig=f32(sig), elig=elig, entry=entry, lastv=lastv,
             dlret=np.array([dl.get(p, 0.0) for p in names]), first_month=fm)
    print(f"prep {len(days)} days x {len(names)} stocks; entry signals {int(entry.sum()):,}; {time.time() - t0:.0f}s")


def load():
    z = np.load(CACHE, allow_pickle=False)
    return {k: z[k] for k in z.files}


# --------------------------------------------------------------------------------------- engine
def run(M, fee=FEE, seed=None, sched=None):
    """Daily book. Returns (r, util, n_new, trades). r: daily return with 0 on cash; util: exposure held into the next day."""
    days = pd.DatetimeIndex(M["days"])
    rawo, rawc, ret, tri = M["rawo"], M["rawc"], M["ret"], M["tri"]
    atrr, sig, elig, entry = M["atrr"], M["sig"], M["elig"], M["entry"]
    lastv, dlret, fm = M["lastv"], M["dlret"], M["first_month"]
    T, N = rawc.shape
    tlast = T - 1
    s0 = int(np.searchsorted(days.values, SIG_START.to_datetime64()))
    rng = np.random.default_rng(seed) if seed is not None else None
    held = np.zeros(N, bool)
    val, g = np.zeros(N), np.ones(N)
    hi, stop = np.zeros(N), np.full(N, np.nan)
    pin, pout = {}, set()
    cash, E_prev = 1.0, 1.0
    r, util, n_new = np.zeros(T), np.zeros(T), np.zeros(T, int)
    trades = []
    entry_day = np.full(N, -1)

    def target(ks, i):
        n = max(FLOOR, len(ks))
        w = VOL_TGT / sig[i, ks].astype(float) / n
        return w / max(1.0, w.sum())

    for i in range(s0, T):
        if i > s0:
            ro, rc, rt = rawo[i], rawc[i], ret[i]
            hk = np.flatnonzero(held)
            if len(hk):
                ok = np.isfinite(ro[hk]) & np.isfinite(rc[hk]) & np.isfinite(rt[hk])
                gon = np.where(ok, (1 + rt[hk].astype(float)) * ro[hk] / np.where(ok, rc[hk], 1.0), 1.0)
                val[hk] *= gon
                g[hk] *= gon
            for k in list(pout):                                        # exits at the open
                if np.isfinite(ro[k]) and np.isfinite(rc[k]):
                    cash += val[k] * (1 - fee)
                    trades.append((k, entry_day[k], i, g[k] * (1 - fee) / (1 + fee) - 1))
                    val[k], held[k], g[k] = 0.0, False, 1.0
                    pout.discard(k)
            Eo = cash + val.sum()
            fill = [k for k in pin if np.isfinite(ro[k]) and np.isfinite(rc[k])]
            if fm[i]:                                                   # monthly reset to target weights
                keep = [k for k in np.flatnonzero(held) if np.isfinite(ro[k]) and np.isfinite(rc[k]) and np.isfinite(sig[i - 1, k])]
                ks = keep + fill
                if ks:
                    w = target(np.array(ks), i - 1)
                    for k, wk in zip(ks, w):
                        amt = wk * Eo
                        d = amt - val[k]
                        cash -= d + abs(d) * fee
                        val[k] = amt
            else:
                if fill:
                    wn = np.array([pin[k] for k in fill])
                    room = max(0.0, 1.0 - val.sum() / Eo)
                    wn = wn * min(1.0, room / wn.sum()) if wn.sum() > 0 else wn
                    for k, wk in zip(fill, wn):
                        amt = wk * Eo
                        cash -= amt * (1 + fee)
                        val[k] = amt
            for k in fill:
                held[k], g[k], entry_day[k] = True, 1.0, i
                del pin[k]
            hk = np.flatnonzero(held)
            if len(hk):                                                 # open -> close
                ok = np.isfinite(ro[hk]) & np.isfinite(rc[hk])
                okr = ~ok & np.isfinite(rt[hk])
                gin = np.where(ok, rc[hk] / np.where(ok, ro[hk], 1.0), np.where(okr, 1 + rt[hk].astype(float), 1.0))
                val[hk] *= gin
                g[hk] *= gin
            for k in np.flatnonzero(held & (lastv == i) & (lastv < tlast)):   # delisted
                val[k] *= 1 + dlret[k]
                g[k] *= 1 + dlret[k]
                cash += val[k]
                trades.append((k, entry_day[k], i, g[k] / (1 + fee) - 1))
                val[k], held[k], g[k] = 0.0, False, 1.0
                pout.discard(k)
            for k in [k for k in pin if lastv[k] <= i]:
                del pin[k]
        E = cash + val.sum()
        r[i] = E / E_prev - 1
        E_prev = E
        util[i] = val.sum() / E if E > 0 else 0.0
        # ---- close: stops, exits, entries (decided on finished data, filled next open)
        hk = np.flatnonzero(held)
        if len(hk):
            t = tri[i, hk].astype(float)
            hi[hk] = np.fmax(hi[hk], t)
            a = atrr[i, hk].astype(float)
            ns = np.where(np.isfinite(a) & (a < 1), hi[hk] * (1 - np.where(np.isfinite(a), a, 0)) ** MULT, np.nan)
            stop[hk] = np.fmax(stop[hk], ns)
            for k in hk[np.isfinite(t) & (t < stop[hk])]:
                pout.add(k)
        if i == tlast:
            break
        busy = held.copy()
        if pin:
            busy[list(pin)] = True
        if rng is None:
            cand = np.flatnonzero(entry[i] & ~busy)
        else:
            pool = np.flatnonzero(elig[i] & ~busy)
            n = min(int(sched[i]), len(pool))
            cand = rng.choice(pool, n, replace=False) if n else np.array([], int)
        n_new[i] = len(cand)
        if len(cand):
            nafter = int(held.sum()) - len(pout) + len(pin) + len(cand)
            w = VOL_TGT / sig[i, cand].astype(float) / max(FLOOR, nafter)
            w = w / max(1.0, w.sum())
            for k, wk in zip(cand, w):
                pin[k] = float(wk)
                hi[k] = float(tri[i, k])
                stop[k] = hi[k] * (1 - float(atrr[i, k])) ** MULT
    return r, util, n_new, trades


def book():
    t0 = time.time()
    M = load()
    out = {}
    for tag, fee in (("base", FEE), ("x2", 2 * FEE)):
        r, u, n, tr = run(M, fee)
        out[f"r_{tag}"], out[f"u_{tag}"] = r, u
        if tag == "base":
            out["n_new"] = n
            pd.DataFrame(tr, columns=["k", "entry_i", "exit_i", "ret"]).to_parquet(os.path.join(D60, "trades_research.parquet"), index=False)
    pd.DataFrame(out, index=pd.DatetimeIndex(M["days"])).to_parquet(os.path.join(D60, "book_research.parquet"))
    print(f"book done in {time.time() - t0:.0f}s")


def rand(a, b):
    t0 = time.time()
    M = load()
    sched = pd.read_parquet(os.path.join(D60, "book_research.parquet"))["n_new"].to_numpy()
    for s in range(a, b):
        f = os.path.join(D60, f"rand_{s:03d}.parquet")
        if os.path.exists(f):
            continue
        r, u, _, _ = run(M, FEE, seed=6000 + s, sched=sched)
        pd.DataFrame({"r": r, "u": u}, index=pd.DatetimeIndex(M["days"])).to_parquet(f)
        if time.time() - t0 > 150:
            print(f"stopped after seed {s} (time)")
            break
    print(f"rand {a}..{b} in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    if step == "prep":
        prep()
    elif step == "book":
        book()
    elif step == "rand":
        rand(int(sys.argv[2]), int(sys.argv[3]))
    else:
        raise SystemExit("steps: prep | book | rand A B | research (research is in backtest_t60_eval.py)")
