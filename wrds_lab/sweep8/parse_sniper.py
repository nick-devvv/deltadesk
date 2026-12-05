"""Parse SPXSniper daily SPX 0DTE plans (call/put triggers, stops, prior close). Rules fixed in the T68 prereg."""
import json, re, csv, datetime as dt, zoneinfo, collections
ET = zoneinfo.ZoneInfo("America/New_York")
rows = {}
for f in ["tweets/realspxsniper.jsonl", "tweets/search_realspxsniper.jsonl"]:
    for l in open(f):
        t = json.loads(l); rows[t["id"]] = t
T = sorted(rows.values(), key=lambda t: t["ts"])
N = r"\b(\d,?\d{3}(?:\.\d+)?)\b(?!\s*(?:-?min|%))"
num = lambda s: float(s.replace(",", ""))
byday = collections.defaultdict(list)
for t in T:
    w = dt.datetime.fromtimestamp(t["ts"], ET)
    if w.weekday() < 5 and dt.time(4, 0) <= w.time() <= dt.time(9, 35) and re.search(r"trigger", t["text"], re.I) \
       and not t["text"].startswith("RT @") and re.search(r"stop", t["text"], re.I):
        byday[w.date()].append((w, t))
BEAR = re.compile(r"(?m)^\W*(BEARISH|IF SPX GOES DOWN|If SPX Goes Down|Downside|PUT SETUP|Put Trigger|Bearish|DOWNSIDE PLAN)", re.I)
def section(txt, which):
    b = BEAR.search(txt)
    return (txt[:b.start()] if b else txt) if which == "c" else (txt[b.start():] if b else "")
def trig_stop(sec):
    m = re.search(r"trigger.{0,60}?" + N, sec, re.I | re.S) or re.search(r"(?:above|below|loses|lose)\s+" + N, sec, re.I)
    if not m: return None, None
    s = re.search(r"stop.{0,90}?" + N, sec[m.end():], re.I | re.S)
    return num(m.group(1)), (num(s.group(1)) if s else None)
out, bad = [], collections.Counter()
for d, lst in sorted(byday.items()):
    txt = "\n".join(t["text"] for _, t in lst)
    ct, cs = trig_stop(section(txt, "c")); pt, ps = trig_stop(section(txt, "p"))
    pc = re.search(r"(?:Yesterday.s Close|Prior Close|prior close|yesterday.s (?:\d+ )?close(?: of)?|Friday.s close|Friday Close|Friday close|gapped (?:up|down) from|[Gg]app?(?:ed)? down from|gap(?:ped)? up from)\s*:?\s*" + N, txt, re.I)
    spot = re.search(r"(?:Spot|SPX is (?:trading )?(?:near|around|at)|SPX at|SPX SPOT|SPX spot)\s*:?\s*" + N, txt, re.I)
    rec = {"date": d.isoformat(), "posted_et": lst[0][0].strftime("%H:%M"), "ct": ct, "cs": cs, "pt": pt, "ps": ps,
           "prior_close": pc and num(pc.group(1)), "spot": spot and num(spot.group(1)), "ids": ";".join(t["id"] for _, t in lst)}
    okc = None not in (ct, cs) and cs <= ct and 5000 < ct < 9000
    okp = None not in (pt, ps) and ps >= pt and 5000 < pt < 9000
    ok = (okc or okp) and not (okc and okp and ct < pt)
    if not okc: rec["ct"] = rec["cs"] = None
    if not okp: rec["pt"] = rec["ps"] = None
    if not ok: bad[str((ct, cs, pt, ps) if ct else "no call")] += 1; rec["valid"] = 0
    else: rec["valid"] = 1
    out.append(rec)
with open("sniper_plans.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(out[0].keys())); w.writeheader(); w.writerows(out)
v = [r for r in out if r["valid"]]
print("days with plan text:", len(out), "valid:", len(v), "range", out[0]["date"], out[-1]["date"])
print("invalid:", [(r["date"], r["ct"], r["cs"], r["pt"], r["ps"]) for r in out if not r["valid"]])
print("with prior close:", sum(r["prior_close"] is not None for r in v), "with spot:", sum(r["spot"] is not None for r in v))
for r in v[:3] + v[-3:]: print({k: r[k] for k in ("date", "posted_et", "ct", "cs", "pt", "ps", "prior_close", "spot")})
