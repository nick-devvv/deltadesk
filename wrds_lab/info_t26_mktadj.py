"""Information only (not a pass check): T26 sealed trades vs SPY over the same windows, as T21's caveat line.
Reads t26_sealed_trades.parquet; SPY = CRSP permno 84398, same entry-open -> exit-close math as backtest_t21."""
import json, os, sys
import numpy as np, pandas as pd
os.environ["T56_DATA"] = "t6_sealed"; os.environ["T56_START"] = "2022-01-03"; os.environ["T56_END"] = "2025-12-31"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_t56 as b56
days, C, O, RET, dl, ff, RAWO = b56.panels()
col = {p: i for i, p in enumerate(C.columns)}
Cv, Ov = C.to_numpy(), O.to_numpy()
Rv = np.nan_to_num(RET.to_numpy(), nan=0.0)
CL = np.vstack([np.zeros((1, Rv.shape[1])), np.cumsum(np.log1p(Rv), axis=0)])
spc = col[84398]
t = pd.read_parquet(os.path.join(os.path.dirname(b56.D), "t26", "results", "t26_sealed_trades.parquet"))
ie, ix = t["i_e"].to_numpy(), t["i_x"].to_numpy()
gs = (Cv[ie, spc] / Ov[ie, spc]) * np.exp(CL[ix + 1, spc] - CL[ie + 1, spc]) - 1
adj = t["r1"].to_numpy() - gs
yrs = pd.to_datetime(t["entry"]).dt.year.to_numpy()
out = {"trades": int(len(t)), "mean_pct": float(t["r1"].mean() * 100), "spy_same_windows_pct": float(gs.mean() * 100),
       "market_adjusted_mean_pct": float(adj.mean() * 100),
       "market_adjusted_by_year_pct": {int(y): round(float(v) * 100, 3) for y, v in pd.Series(adj).groupby(yrs).mean().items()}}
print(json.dumps(out, indent=1))
