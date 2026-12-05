"""Home, Research tests, Kalshi and Learning (M1) panels (mockup v5, approved by Nick 2026-12-05). READ ONLY: this module never
places an order, never writes a file, and never talks to a broker or to Kalshi.

Code computes, AI explains: every number comes from the desk's own tables, or from files that exist only on Nick's Mac (the
research vault, the crew status files, the Kalshi paper bot's folder). Those files are read when they are there. On the desk
server they are not, and each panel then says so in plain words (an honest empty state) instead of inventing rows.

Paths (all optional; a missing path means an empty state):
  DESK_LEDGER_MD    the research ledger, default ~/trading/TradingVault/Ledger/variants-tried.md
  DESK_M1_VERDICT   default ~/trading/TradingVault/Research/2026-12-04-m1-verdict.md
  DESK_CREW_DIR     firstmate task status files, default ~/firstmate/state  (one <worker>.status per worker)
  DESK_KALSHI_DIR   the audited Kalshi paper bot's folder, default ~/trading/data/ext_neel
"""
from __future__ import annotations

import csv
import os
import re
from pathlib import Path

import core
import store

HOME = Path(os.path.expanduser("~"))


def _p(env, default):
    return Path(os.path.expanduser(os.environ.get(env) or default))


def ledger_path():
    return _p("DESK_LEDGER_MD", "~/trading/TradingVault/Ledger/variants-tried.md")


def m1_path():
    return _p("DESK_M1_VERDICT", "~/trading/TradingVault/Research/2026-12-04-m1-verdict.md")


def crew_dir():
    return _p("DESK_CREW_DIR", "~/firstmate/state")


def kalshi_dir():
    return _p("DESK_KALSHI_DIR", "~/trading/data/ext_neel")


def _clean(s):
    """Plain text from a markdown cell: no bold marks, no wiki links."""
    s = re.sub(r"\[\[([^\]|]+)(\|[^\]]+)?\]\]", lambda m: m.group(1).split("/")[-1], s or "")
    return s.replace("**", "").replace("`", "").strip()


# ------------------------------------------------------------------------------------------------ research ledger
def _verdict_word(text):
    t = (text or "").upper()
    if "CANDIDATE FOR PAPER" in t:
        return "CANDIDATE"
    if "PREREG" in t and "FAIL" not in t and "PASS" not in t:
        return "PRE-REGISTERED"
    if "CANCELLED" in t:
        return "CANCELLED"
    if "FAIL" in t:
        return "FAIL"
    if "PASS" in t:
        return "PASS"
    return "NOTE"


def parse_ledger(text):
    """Rows of the markdown table `| # | Date | Book | Variant | Trades | Exp after costs | PF 95% CI | Verdict |`. Rows that do
    not have 8 cells, and the header and rule lines, are skipped. Nothing is invented: every field is the ledger's own text."""
    rows = []
    for line in (text or "").splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 8 or not cells[0].isdigit():
            continue
        n, date, book, variant, trades, exp, pf, verdict = cells[:8]
        m = re.search(r"trials?\s*=\s*(\d+)", verdict)
        rows.append({"row": int(n), "date": date, "book": _clean(book), "test": _clean(variant), "window": _clean(trades),
                     "result": _clean(exp), "pf": _clean(pf), "verdict": _clean(verdict), "word": _verdict_word(verdict),
                     "trials": int(m.group(1)) if m else None})
    return rows


def research_tests():
    p = ledger_path()
    if not p.exists():
        return {"available": False, "why": "The research ledger (variants-tried.md) lives on Nick's Mac, not on this server.", "rows": []}
    try:
        rows = parse_ledger(p.read_text(encoding="utf-8", errors="replace"))
    except OSError as e:
        return {"available": False, "why": f"Could not read the ledger: {type(e).__name__}", "rows": []}
    counts = {}
    for r in rows:
        counts[r["word"]] = counts.get(r["word"], 0) + 1
    latest = max((r["trials"] for r in rows if r["trials"]), default=None)
    return {"available": True, "source": "Ledger/variants-tried.md (rows exactly as written)", "rows": rows, "counts": counts,
            "trials": latest}


# ------------------------------------------------------------------------------------------------ crew status
def crew():
    d = crew_dir()
    if not d.is_dir():
        return {"available": False, "why": "The crew status files live on Nick's Mac (firstmate), not on this server.", "workers": []}
    out = []
    for f in sorted(d.glob("*.status")):
        if f.name.startswith("."):
            continue
        try:
            lines = [x for x in f.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
        except OSError:
            continue
        if not lines:
            continue
        m = re.match(r"^(\w[\w-]*)\s*(\[[^\]]*\])*\s*:\s*(.*)$", lines[-1])
        at = re.search(r"at=(\d+)", lines[-1])
        out.append({"worker": f.stem, "state": m.group(1) if m else "?", "text": (m.group(3) if m else lines[-1])[:300],
                    "at": int(at.group(1)) if at else None})
    return {"available": True, "source": f"{d.name}/<worker>.status, last line of each file", "workers": out}


# ------------------------------------------------------------------------------------------------ Kalshi paper bot
def _csv(path):
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def kalshi():
    d = kalshi_dir()
    if not d.is_dir():
        return {"available": False, "why": "The Kalshi paper bot's folder lives on Nick's Mac, not on this server. The desk places no Kalshi orders.",
                "fills": [], "summary": None, "orders": []}
    fills = []
    for f in sorted((d / "fills").glob("*.csv")):
        fills += _csv(f)
    settled = []
    for f in sorted((d / "settled").glob("*.csv")):
        settled += _csv(f)
    summ = _csv(d / "summary.csv")
    orders = []
    log = d / "paper.log"
    if log.exists():
        try:
            for ln in log.read_text(encoding="utf-8", errors="replace").splitlines()[-4000:]:
                m = re.match(r"^(\d\d:\d\d):\d\d INFO REST (YES|NO) (\S+) x(\d+) @ ([\d.]+)\s*(.*)$", ln)
                if m:
                    orders.append({"time": m.group(1), "side": m.group(2), "market": m.group(3), "qty": int(m.group(4)),
                                   "price": float(m.group(5)), "note": m.group(6)[:120]})
        except OSError:
            pass
    return {"available": True, "source": "Kalshi paper bot folder (fills/, settled/, summary.csv, paper.log); the desk only reads it",
            "fills": fills[-40:], "settled": settled[-40:], "summary": summ[-1] if summ else None, "orders": orders[-12:][::-1]}


def kalshi_tests(rows):
    """T86, T91, T92, T93, T94 status, taken from the ledger rows (latest row per test wins; a plain note never replaces a PREREG, PASS or FAIL row)."""
    out = {}
    for r in rows:
        m = re.match(r"^(T(?:86|91|92|93|94))\b", r["test"])
        if m and not (r["word"] == "NOTE" and m.group(1) in out and out[m.group(1)]["word"] != "NOTE"):     # a later note never hides a verdict
            out[m.group(1)] = {"test": m.group(1), "what": r["test"][:140], "word": r["word"], "verdict": r["verdict"][:200],
                               "trials": r["trials"], "row": r["row"]}
    return [out[k] for k in sorted(out)]


# ------------------------------------------------------------------------------------------------ M1 (learning layer)
def m1():
    p = m1_path()
    out = {"available": False, "labeled_forward": None, "label_why": None}
    try:                                                    # count only: never runs the labeler
        rows = store.q("SELECT COUNT(DISTINCT trade_id) AS n FROM review_labels")
        out["labeled_forward"] = int(rows[0]["n"]) if rows else 0
    except Exception as e:                                  # the Review table may not exist yet
        out["label_why"] = f"{type(e).__name__}"
    if not p.exists():
        out["why"] = "The M1 verdict note lives in the research vault on Nick's Mac, not on this server."
        return out
    txt = p.read_text(encoding="utf-8", errors="replace")
    verdict = re.search(r"\*\*Verdict:\s*(.+?)\*\*", txt)
    rows, in_t = [], False
    for ln in txt.splitlines():
        if ln.startswith("| etf10_rsi2"):
            in_t = True
            continue
        if in_t and ln.startswith("|"):
            c = [_clean(x) for x in ln.strip().strip("|").split("|")]
            if len(c) >= 3 and not set(c[0]) <= set("-: "):
                rows.append({"measure": c[0], "first": c[1], "corrected": c[2]})
        elif in_t and rows:
            break
    plain = re.search(r"Plain read:\s*(.+)", txt)
    out.update({"available": True, "source": "Research/2026-12-04-m1-verdict.md", "verdict": _clean(verdict.group(1)) if verdict else None,
                "table": rows, "plain": _clean(plain.group(1)) if plain else None})
    return out


# ------------------------------------------------------------------------------------------------ home
def _open_positions():
    import v4api
    import v4store as S
    out = []
    for p in S.positions(status="OPEN"):
        v = v4api.view(p)
        pl = p.get("plan") or {}
        kind = {"shares": "stock", "spread": "option spread"}.get(p.get("kind"), "option")
        out.append({"ledger": p["ledger"], "kind": kind, "ticker": p["ticker"], "desc": v.get("desc"), "entry": p.get("entry_px"),
                    "mark": pl.get("mtm"), "next": v.get("next")})
    return out


def home():
    import live_view
    import v4report
    out = {"day": core.now_et().date().isoformat(), "label": "PAPER (simulated fills). Each book is its own account; they are never added into one fake total."}
    try:
        tr = v4report.tracking()
        out["books"] = [{"ledger": r["ledger"], "label": r["label"], "book": r["book"], "today": r["today"], "net": r["net"],
                         "trades": r["trades"], "open": r["open"], "open_mark": r["open_mark"]} for r in tr["ledgers"]
                        if r["ledger"] in live_view.RULE_LEDGERS]            # the 4 rules and the noise reference; retired ledgers stay on Today
        out["since"] = tr["start"]
    except Exception as e:
        out["books"], out["books_why"] = [], f"{type(e).__name__}"
    try:
        out["positions"] = _open_positions()
    except Exception as e:
        out["positions"], out["positions_why"] = [], f"{type(e).__name__}"
    try:
        evs = store.q("SELECT ts, ledger, text FROM events WHERE kind='alert' AND ts >= ? ORDER BY seq DESC LIMIT 30", (out["day"],))
        out["alerts"] = [{"ts": e["ts"], "ledger": e["ledger"], "text": e["text"]} for e in evs]
    except Exception as e:
        out["alerts"], out["alerts_why"] = [], f"{type(e).__name__}"
    try:
        import t90_pension
        out["t90"] = t90_pension.status()
    except Exception:
        out["t90"] = None
    k = kalshi()
    out["kalshi"] = {"available": k["available"], "why": k.get("why"), "fills": k["fills"][-10:], "summary": k["summary"]}
    out["crew"] = crew()
    return out
