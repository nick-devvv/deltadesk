"""T71: T70's noon lottery ticket only on chosen days. Prereg: TradingVault/Research/2026-11-13-t71-prereg.md (trials 98-99).
T71a: only when the T12a noise band is in a position at the 12:00 check; buy its direction.
T71b: only when (call+put price at 12:00) / (09:30-11:59 SPY range) is in the bottom third of the prior 60 days.
Usage: python3 backtest_t71.py test
"""
import sys, os, json
import numpy as np, pandas as pd
MODE = sys.argv[1] if len(sys.argv) > 1 else ""
if MODE != "test": raise SystemExit(__doc__)
import backtest_t70 as t70   # reads sys.argv[1] == "test"
D = t70.D

def main():
    rng = np.random.default_rng(71)
    R = t70.run(); S = t70.spy_bars()
    for t in R:
        b = S[t["day"]]; mb = b[(b.index >= 570) & (b.index <= 719)]
        t["rng"] = float(mb["h"].max() - mb["l"].min()); t["prem"] = t["C"]["e"] + t["P"]["e"]
        for s in ("C", "P"): t[s]["r"] = t[s]["val"] / t[s]["cost"] - 1
        t["ra"] = (t["C"]["val"] + t["P"]["val"]) / (t["C"]["cost"] + t["P"]["cost"]) - 1
    days = {t["day"]: t for t in R}
    # T71a: band position at 12:00 check (k=4)
    tr = pd.read_parquet(os.path.join(D, "t12_sealed", "results", "T12a_long_short_trades.parquet")); tr["date"] = pd.to_datetime(tr["date"]).dt.date
    pos = {r.date: int(r.dir) for r in tr.itertuples() if r.k_in <= 4 < r.k_out}
    A = [(days[d], s) for d, s in pos.items() if d in days]
    ra = np.array([(t["C"] if s > 0 else t["P"])["r"] for t, s in A])
    # info: exit at the band's own exit if before 15:00 is not reconstructable from T70 rows (needs per-minute option prices) -> skipped, noted
    # T71b: cheap-options filter
    seq = sorted(R, key=lambda t: t["day"]); ratio = np.array([t["prem"] / t["rng"] if t["rng"] > 0 else np.nan for t in seq])
    B = []
    for i in range(60, len(seq)):
        past = ratio[i - 60:i]; past = past[~np.isnan(past)]
        if len(past) >= 40 and not np.isnan(ratio[i]) and ratio[i] <= np.percentile(past, 100 / 3): B.append(seq[i])
    rb = np.array([t["ra"] for t in B])
    allside = [(t, s) for t in R for s in (1,)]
    def rand_p90(n, kind):
        out = []
        for _ in range(2000):
            idx = rng.integers(0, len(R), n)
            if kind == "a": out.append(np.mean([(R[i]["C"] if rng.random() < .5 else R[i]["P"])["r"] for i in idx]))
            else: out.append(np.mean([R[i]["ra"] for i in idx]))
        return float(np.percentile(out, 90))
    res = {}
    for key, name, r, kind in (("a", "T71a noon ticket only when the noise band is in a trade, its direction", ra, "a"),
                               ("b", "T71b noon strangle only when options are cheap vs the morning's range", rb, "b")):
        o = t70.stats(r, name, rng); o["rand_p90"] = rand_p90(len(r), kind)
        o["pass"] = o["n"] >= 60 and o["mean"] > 0 and o["ci"][0] > 0 and o["mean"] > o["rand_p90"]
        print(f" random-days p90 {o['rand_p90']:+.1%}  ->  {'PASS' if o['pass'] else 'FAIL'}"); res[key] = o
    print("\nINFO T71a by side:", {s: (int((np.array([x for _, x in A]) == s).sum()), round(float(ra[np.array([x for _, x in A]) == s].mean()), 3)) for s in (1, -1)})
    print("INFO T71a by year:", {y: round(float(ra[np.array([t['day'].year for t, _ in A]) == y].mean()), 3) for y in (2024, 2025)})
    fomc = set(json.load(open(os.path.join(D, "t41", "fomc_days.json"))))
    F = [t["ra"] for t in R if t["day"].isoformat() in fomc]
    print(f"INFO FOMC days only (strangle): n={len(F)} mean {np.mean(F):+.1%} median {np.median(F):+.1%}" if F else "INFO no FOMC days")
    json.dump(res, open(os.path.join(D, "t70", "t71_test.json"), "w"), indent=1, default=str)

if __name__ == "__main__":
    main()
