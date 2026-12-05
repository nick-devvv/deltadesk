"""Download CBOE's free daily history of the 3-month VIX (VIX3M, formerly VXV) for T56 (the VIX ETN test).
Run yourself in Terminal (seconds):
    python3 ~/trading/deltadesk/wrds_lab/pull_t56.py      # -> ~/trading/data/t51/vix3m.csv
"""
import os
import urllib.request

URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv"
OUT = os.path.expanduser("~/trading/data/t51/vix3m.csv")
req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
with urllib.request.urlopen(req, timeout=60) as r:
    data = r.read()
open(OUT, "wb").write(data)
lines = data.decode("utf-8", "replace").strip().splitlines()
print(f"saved {OUT}: {len(lines) - 1} rows, first {lines[1][:40] if len(lines) > 1 else '?'}, last {lines[-1][:40]}")
print("DONE. Tell Claude the VIX3M download finished.")
