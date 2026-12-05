"""T94 A5 data: public weather history from the Iowa Environmental Mesonet (IEM), no login, no key.

Pre-registration: TradingVault/Research/2026-12-04-t94-prereg.md (addendum A5).
- Hourly routine ASOS observations (air temperature, F) at each Kalshi KXHIGH settlement station.
- GFS MOS text bulletins per run (00, 06, 12, 18 UTC) with the daytime max forecast (n_x) per station.
Window 2021-07-01 .. 2026-07-01 (covers T93's research events). One request per station per year per source, about
8 seconds apart (IEM asks automated clients to go slowly); waits 60 s and retries on "Too many requests".
Output (outside git): ~/trading/data/t94/iem/{asos,mos}_<STATION>_<YEAR>.csv. Resumable; atomic writes; never deletes;
stops cleanly before free disk drops under 25 GB.
Usage: python3 wrds_lab/pull_t94_iem.py
"""
import os
import shutil
import sys
import time
import urllib.parse
import urllib.request

OUT = os.path.expanduser("~/trading/data/t94/iem")
IEM = "https://mesonet.agron.iastate.edu/cgi-bin/request"
GAP, MIN_FREE_GB, TIMEOUT = 8.0, 25.5, 120
# NWS climate-report code in the market rules (CLIxxx) -> station "K" + last 3 letters (ASOS id = last 3 letters)
CLI = ["AUS", "MDW", "DEN", "LAX", "MIA", "NYC", "PHL", "ATL", "BOS", "DFW", "DCA", "EWR", "HOU", "LAS", "MSP",
       "MSY", "OKC", "PHX", "SAN", "SAT", "SDF", "SEA", "SFO", "TTN"]
YEARS = range(2021, 2027)
_last = [0.0]


def fetch(url):
    for k in range(6):
        wait = GAP - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "research-script"})
            body = urllib.request.urlopen(req, timeout=TIMEOUT).read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            print(f"{time.strftime('%H:%M:%S')} retry {k + 1}/6 {type(exc).__name__}: {str(exc)[:80]}", flush=True)
            time.sleep(30 * (k + 1))
            continue
        if body.startswith("Too many requests"):
            print(f"{time.strftime('%H:%M:%S')} retry {k + 1}/6 IEM asked to slow down, waiting 60s", flush=True)
            time.sleep(60)
            continue
        return body
    raise RuntimeError(f"failed after retries: {url}")


def save(path, url):
    if os.path.exists(path):
        return
    if shutil.disk_usage(os.path.expanduser("~")).free / 1e9 < MIN_FREE_GB:
        raise SystemExit("STOPPED: free disk under 25.5 GB; pull paused, resumable")
    body = fetch(url)
    with open(path + ".tmp", "w") as f:
        f.write(body)
    os.replace(path + ".tmp", path)
    print(f"{time.strftime('%H:%M:%S')} {os.path.basename(path)} {body.count(chr(10))} lines", flush=True)


def main():
    os.makedirs(OUT, exist_ok=True)
    for st in CLI:
        for y in YEARS:
            lo, hi = (f"{y}-07-01" if y == 2021 else f"{y}-01-01"), (f"{y}-07-01" if y == 2026 else f"{y + 1}-01-01")
            mos = {"station": f"K{st}", "model": "GFS", "sts": f"{lo}T00:00Z", "ets": f"{hi}T00:00Z", "format": "csv"}
            save(os.path.join(OUT, f"mos_K{st}_{y}.csv"), f"{IEM}/mos.py?{urllib.parse.urlencode(mos)}")
            y1, m1, d1 = lo.split("-")
            y2, m2, d2 = hi.split("-")
            asos = {"station": st, "data": "tmpf", "year1": y1, "month1": int(m1), "day1": int(d1), "year2": y2,
                    "month2": int(m2), "day2": int(d2), "tz": "Etc/UTC", "format": "onlycomma", "latlon": "no",
                    "missing": "M", "report_type": 3}
            save(os.path.join(OUT, f"asos_K{st}_{y}.csv"), f"{IEM}/asos.py?{urllib.parse.urlencode(asos)}")
    print("done", flush=True)


if __name__ == "__main__":
    sys.exit(main())
