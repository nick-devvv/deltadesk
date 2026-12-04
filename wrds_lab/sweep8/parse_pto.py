"""Parse PrimeTimeOpt SPY plans (call/put triggers, stops, first targets). Rules fixed in the T68 prereg."""
import json, re, csv, datetime as dt, zoneinfo
ET = zoneinfo.ZoneInfo("America/New_York")
NUM = r"(\d{3,4}(?:\.\d{1,2})?)"
T = sorted((json.loads(l) for l in open("tweets/primetimeopt.jsonl")), key=lambda t: t["ts"])
rows, skipped = [], []
for t in T:
    x = t["text"]
    if not (re.search(r"trigger", x, re.I) and re.search(r"(stop|\bSL\b|target|\bT1\b)", x, re.I)):
        continue
    if re.search(r"\$?(QQQ|SPX)\b", x) and not re.search(r"\$?SPY", x):
        skipped.append((t["id"], "not SPY")); continue
    ct = re.search(r"call\s*trigger\s*[:\-]?\s*(?:reclaim|above|over)?\s*\$?" + NUM, x, re.I)
    pt = re.search(r"put\s*trigger\s*[:\-]?\s*(?:breakdown below|below|under|break(?:down)?)?\s*\$?" + NUM, x, re.I)
    sc = sp = None
    m = re.search(r"(?:stop\s*loss|stop|\bSL\b)[^\n\d]{0,25}\n?\s*C\s*[-:]\s*" + NUM + r"\s*\n?\s*P\s*[-:]\s*" + NUM, x, re.I)
    if m:
        sc, sp = float(m.group(1)), float(m.group(2))
    else:
        m = re.search(r"(?:stop\s*loss|stop|\bSL\b)[^\n\d]{0,30}" + NUM, x, re.I)
        if m:
            sc = sp = float(m.group(1))
    def first_target(side):
        blk = re.search(side + r"[^\n]*\n?(?:[^\n]*\n){0,1}\s*T1\s*[:.]?\s*" + NUM, x, re.I)
        return float(blk.group(1)) if blk else None
    tc, tp = first_target(r"call"), first_target(r"put")
    when = dt.datetime.fromtimestamp(t["ts"], ET)
    if not (ct or pt) or sc is None:
        skipped.append((t["id"], "no trigger or stop")); continue
    rows.append({"id": t["id"], "posted_et": when.strftime("%Y-%m-%d %H:%M"), "ct": ct and float(ct.group(1)), "pt": pt and float(pt.group(1)),
                 "stop_c": sc, "stop_p": sp, "t1_c": tc, "t1_p": tp, "text": x[:300].replace("\n", " / ")})
with open("pto_plans.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
print("parsed plans:", len(rows), "| skipped:", len(skipped), {r for _, r in skipped})
import collections
print("with call trigger", sum(r["ct"] is not None for r in rows), "put trigger", sum(r["pt"] is not None for r in rows),
      "call T1", sum(r["t1_c"] is not None for r in rows), "put T1", sum(r["t1_p"] is not None for r in rows))
print("posted hour ET:", sorted(collections.Counter(int(r["posted_et"][11:13]) for r in rows).items()))
for r in rows[:2] + rows[-2:]:
    print({k: r[k] for k in ("posted_et", "ct", "pt", "stop_c", "stop_p", "t1_c", "t1_p")})
