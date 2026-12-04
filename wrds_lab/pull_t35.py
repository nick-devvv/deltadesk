"""T35: SqueezeMetrics' free DIX/GEX history -> ~/trading/data/t35/DIX.csv (no keys).
Pre-registration: TradingVault/Research/2026-11-11-t35-t37-prereg.md.  Run: python3 ~/trading/deltadesk/wrds_lab/pull_t35.py
"""
import os
import urllib.request

OUT = os.path.expanduser("~/trading/data/t35")
os.makedirs(OUT, exist_ok=True)
URL = "https://squeezemetrics.com/monitor/static/DIX.csv"
try:
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0 (deltadesk-research)"})
    data = urllib.request.urlopen(req, timeout=60).read()
except Exception as exc:  # noqa: BLE001
    raise SystemExit(f"Could not download the GEX file ({type(exc).__name__}: {exc}). Tell Claude this line.")
open(os.path.join(OUT, "DIX.csv"), "wb").write(data)
lines = data.decode("utf-8", "replace").strip().splitlines()
print(f"GEX file: {len(lines) - 1:,} rows, first {lines[1][:10] if len(lines) > 1 else '?'}, last {lines[-1][:10]}", flush=True)
print("T35 part done.", flush=True)
