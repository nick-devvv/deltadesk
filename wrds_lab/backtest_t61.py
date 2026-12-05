"""T61: crypto trend rotation (Zarattini, Pagani & Barbon 2025), Binance spot USDT pairs, top 20 by volume.
Pre-registration: TradingVault/Research/2026-11-12-t61-prereg.md (written before the data was downloaded).
Steps: book (builds weights + returns) | research (checks 1-8; needs T44/T30 pieces)."""
import json
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.normpath(os.path.join(HERE, "..", "..", "data"))
D61 = os.path.join(DATA, "t61")
LOOKS = (5, 10, 20, 30, 60, 90, 150, 250, 360)
VOL_TGT, CAP, SLOTS, VOL_N, THRESH = 0.25, 1.0, 20, 90, 0.20
FEE, FEE2 = 0.0025, 0.0050
RES = (pd.Timestamp("2018-09-01"), pd.Timestamp("2023-12-31"))
SEALED = (pd.Timestamp("2024-01-01"), pd.Timestamp("2026-10-31"))
SUBS = {"2018-09..2020-06": ("2018-09-01", "2020-06-30"), "2020-07..2022-03": ("2020-07-01", "2022-03-31"),
        "2022-04..2023-12": ("2022-04-01", "2023-12-31")}
NRAND, NBOOT = 100, 2000
STABLE = {"USDC", "BUSD", "TUSD", "PAX", "USDP", "DAI", "FDUSD", "USDS", "USDSB", "SUSD", "UST", "USTC", "EUR", "GBP", "AUD",
          "TRY", "BRL", "RUB", "NGN", "BIDR", "IDRT", "UAH", "ZAR", "BKRW", "AEUR", "EURI", "XUSD", "USD1", "RLUSD", "PYUSD",
          "USDE", "BFUSD", "GUSD", "USDD", "TUSDB", "JPY", "MXN", "ARS", "COP", "PLN", "RON", "CZK", "VAI", "BVND", "IDR"}
WRAPPED = {"WBTC", "WBETH", "BETH", "BTCB", "WETH", "BNSOL"}


def clean_symbols(syms):
    bases = {s[:-4] for s in syms}
    keep = []
    for s in syms:
        b = s[:-4]
        if b in STABLE or b in WRAPPED or b in ("BULL", "BEAR"):
            continue
        if (b.endswith("UP") and b[:-2] in bases) or (b.endswith("DOWN") and b[:-4] in bases):
            continue
        if (b.endswith("BULL") or b.endswith("BEAR")) and b[:-4] in bases | {""}:
            continue
        keep.append(s)
    return keep


def panels():
    d = pd.read_parquet(os.path.join(D61, "binance_1d.parquet"))
    d = d[d["symbol"].isin(clean_symbols(sorted(d["symbol"].unique())))]
    d = d[(d["close"] > 0) & d["date"].notna()].drop_duplicates(["symbol", "date"])
    days = pd.date_range(d["date"].min(), min(d["date"].max(), SEALED[1]), freq="D")
    C = d.pivot(index="date", columns="symbol", values="close").reindex(days)
    QV = d.pivot(index="date", columns="symbol", values="quote_volume").reindex(days)
    return days, C, QV


def universe(days, C, QV):
    """In[t, k]: coin k is in the top-20 universe on day t (set at each month end, removals mid-month)."""
    first = C.apply(lambda s: s.first_valid_index())
    med30 = QV.rolling(30, min_periods=20).median()
    absr = (C / C.shift(1) - 1).abs().rolling(30, min_periods=20).median()
    ym = days.to_period("M")
    month_med = QV.groupby(ym).median()
    inu = np.zeros(C.shape, bool)
    me = [i for i in range(len(days) - 1) if days[i].month != days[i + 1].month]
    for j, i in enumerate(me):
        t = days[i]
        ok = (first <= t - pd.Timedelta(days=365)) & (med30.iloc[i] >= 2e6) & C.iloc[i].notna()
        rank = month_med.loc[ym[i]][ok].sort_values(ascending=False)
        top = [C.columns.get_loc(s) for s in rank.index[:SLOTS]]
        end = me[j + 1] if j + 1 < len(me) else len(days) - 1
        alive = np.ones(len(top), bool)
        for t2 in range(i + 1, end + 1):
            for a, k in enumerate(top):
                if not alive[a]:
                    continue
                if not (med30.iat[t2, k] >= 1e6) or not (absr.iat[t2, k] >= 0.005) or np.isnan(C.iat[t2, k]):
                    alive[a] = False
                else:
                    inu[t2, k] = True
    return inu


def model_states(c):
    """Positions (T x 9) for one coin's closes c (np array with NaN before listing / after delisting)."""
    T = len(c)
    s = pd.Series(c)
    out = np.zeros((T, len(LOOKS)), bool)
    for j, n in enumerate(LOOKS):
        up = s.rolling(n, min_periods=n).max().to_numpy()
        mid = 0.5 * (up + s.rolling(n, min_periods=n).min().to_numpy())
        pos, stop = False, np.nan
        for t in range(T):
            if not np.isfinite(c[t]):
                pos, stop = False, np.nan
                continue
            if pos:
                if np.isfinite(mid[t - 1]):
                    stop = max(stop, mid[t - 1]) if np.isfinite(stop) else mid[t - 1]
                if c[t] <= stop:
                    pos = False
            elif np.isfinite(up[t]) and c[t] >= up[t]:
                pos, stop = True, mid[t]
            out[t, j] = pos
        # a position never opens before n closes exist (up is NaN then)
    return out


def build():
    t0 = time.time()
    days, C, QV = panels()
    R = (C / C.shift(1) - 1)
    vol = R.rolling(VOL_N, min_periods=VOL_N).std() * np.sqrt(365)
    inu = universe(days, C, QV)
    cols = [k for k in range(C.shape[1]) if inu[:, k].any()]
    T = len(days)
    W = np.zeros((T, C.shape[1]))
    CH = np.zeros((T, C.shape[1]), bool)                               # any model changed state today
    for k in cols:
        P = model_states(C.iloc[:, k].to_numpy(float))
        v = vol.iloc[:, k].to_numpy(float)
        wm = np.where(np.isfinite(v) & (v > 0), np.minimum(VOL_TGT / np.where(v > 0, v, 1), CAP), 0.0)
        W[:, k] = (P * wm[:, None]).mean(axis=1) * inu[:, k] / SLOTS
        CH[1:, k] = (P[1:] != P[:-1]).any(axis=1) | (inu[1:, k] != inu[:-1, k])
    last = C.apply(lambda s: s.last_valid_index())
    for k in cols:                                                      # delisted: out at its last close
        lv = days.get_loc(last.iloc[k])
        if lv < T - 1:
            W[lv:, k], CH[lv, k] = 0.0, True
    np.savez(os.path.join(D61, "weights.npz"), W=W, CH=CH, R=np.nan_to_num(R.to_numpy(float)), days=days.values,
             syms=np.array([str(c) for c in C.columns], dtype=str), inu=inu)
    print(f"build: {T} days x {C.shape[1]} coins ({len(cols)} ever in the top 20) in {time.time() - t0:.0f}s")


def simulate(W, CH, R, fee):
    """Held weights with the 20% threshold; returns (r, util, H). Weights decided at close t earn day t+1."""
    T, N = W.shape
    h = np.zeros(N)
    r, util, H = np.zeros(T), np.zeros(T), np.zeros((T, N))
    for t in range(T):
        if t > 0:
            g = h * R[t]
            gross = g.sum()
            h = (h + g) / (1 + gross) if 1 + gross > 0 else h * 0
            r[t] = gross
        tgt = W[t]
        far = np.where(tgt > 0, np.abs(h - tgt) > THRESH * tgt, h > 0)
        trade = CH[t] | far
        new = np.where(trade, tgt, h)
        cost = fee * np.abs(new - h).sum()
        r[t] = (1 + r[t]) * (1 - cost) - 1
        h = new
        H[t] = h
        util[t] = h.sum()
    return r, util, H


def shifted(H, R, fee, rng, lo, hi):
    """Random-timing book: each coin's held-weight series in [lo, hi) circularly shifted inside its own trading days."""
    Hs = np.zeros_like(H)
    for k in range(H.shape[1]):
        w = H[lo:hi, k]
        if not w.any():
            continue
        valid = np.flatnonzero(R[lo:hi, k] != 0) if (R[lo:hi, k] != 0).any() else np.arange(hi - lo)
        a, b = valid[0], valid[-1] + 1
        seg = w[a:b]
        Hs[lo + a:lo + b, k] = np.roll(seg, rng.integers(0, len(seg)))
    r = np.zeros(H.shape[0])
    r[1:] = (Hs[:-1] * R[1:]).sum(axis=1)
    r[1:] -= fee * np.abs(np.diff(Hs, axis=0)).sum(axis=1)
    return r, Hs.sum(axis=1)


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    if step == "build":
        build()
    else:
        raise SystemExit("steps: build | research (backtest_t61_eval.py)")
