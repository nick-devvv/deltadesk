"""review_labels.py - the Review section's data (mockup v4, approved 2026-12-04; spec: TradingVault Ops/2026-12-04-review-tab-spec.md).

Paper only, read only for the desk: it writes ONLY its own append-only table `review_labels` (one immutable row per closed trade,
corrections add a row with `supersedes`). Code computes every label; AI only explains. Nothing here places an order or changes a rule.

Loss sort, in priority order (wins and flat trades get no class):
  1 EXECUTION_ERROR       the desk did something other than the written rule (flags below)
  2 OUTSIDE_TESTED_RANGE  clean execution, but an entry feature sat outside config/tested_range.json for that ledger, or the loss
                          is worse than that ledger's backtest worst trade
  3 BAD_LUCK              clean, inside the range, loss within the backtest's normal loss
  NEEDS_RANGE             clean execution but config/tested_range.json has no entry for this ledger, so steps 2 and 3 cannot be
                          judged. Shown as "not sorted yet": never guessed.
Execution flags the desk can derive today: LATE_FILL (entry later than FILL_WINDOW_S after the signal), STALE_QUOTE (fill quote more than
QUOTE_MAX_AGE_S older than the fill), EXIT_OFF_RULE (closed by the overnight/leftover handler, kill switch or a pause). MISSED_ENTRY,
SLIPPAGE_HIGH and DATA_OUTAGE need data the desk does not store per trade yet: they are listed in `flags_not_derivable`, not faked.
Scorecard lights: TOO EARLY (under 20 live trades), INSIDE / WATCH / OUTSIDE only against a backtest range in tested_range.json
("mean_ret_lo", "mean_ret_hi"); without one the light is NO RANGE.
"""
import json
import math
from pathlib import Path

import pandas as pd

import store

VERSION = "2026-12-04.review-1"
LABEL_VERSION = 1
FILL_WINDOW_S, QUOTE_MAX_AGE_S, MIN_TRADES = 180, 20, 20
RANGE_FILE = Path(__file__).resolve().parent / "config" / "tested_range.json"
FLAGS_NOT_DERIVABLE = ["MISSED_ENTRY", "SLIPPAGE_HIGH", "DATA_OUTAGE"]
OFF_RULE_WORDS = ("overnight", "leftover", "kill", "pause", "void", "manual")
SKIP_FEATURES = {"mtm", "last_bid", "last_ask", "pending_exit", "mark", "marks"}
SCHEMA = ("""CREATE TABLE IF NOT EXISTS review_labels(row_id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id TEXT, label_version INTEGER,
   supersedes INTEGER, ledger TEXT, rule_version TEXT, ticker TEXT, direction TEXT, signal_t TEXT, entry_t TEXT, exit_t TEXT,
   outcome TEXT, win INTEGER, ret REAL, ret_2x REAL, realized_usd REAL, r_mult REAL, fees_usd REAL, slippage_bp REAL,
   exec_flags TEXT, loss_class TEXT, range_flags TEXT, features TEXT, override_class TEXT, note TEXT, reviewed_at TEXT, created TEXT)""",
          "CREATE INDEX IF NOT EXISTS rl_trade ON review_labels(trade_id)")
_ready = {"db": None}


def schema():
    db = str(store.DB)
    if _ready["db"] == db and store._conn is not None:
        return
    for s in SCHEMA:
        store.x(s)
    _ready["db"] = db


def tested_range(path=None):
    try:
        return json.loads(Path(path or RANGE_FILE).read_text())
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------------------------------------ pure labels
def _secs(a, b):
    try:
        return (pd.Timestamp(b) - pd.Timestamp(a)).total_seconds()
    except Exception:
        return None


def exec_flags(p):
    f = []
    gap = _secs(p.get("signal_t"), p.get("entry_t")) if p.get("signal_t") and p.get("entry_t") else None
    if gap is not None and gap > FILL_WINDOW_S:
        f.append("LATE_FILL")
    qa = _secs(p.get("quote_t"), p.get("entry_t")) if p.get("quote_t") and p.get("entry_t") else None
    if qa is not None and qa > QUOTE_MAX_AGE_S:
        f.append("STALE_QUOTE")
    why = str(p.get("exit_reason") or "").lower()
    if any(w in why for w in OFF_RULE_WORDS):
        f.append("EXIT_OFF_RULE")
    return f


def features(p):
    pl = p.get("plan") or {}
    return {k: v for k, v in pl.items() if k not in SKIP_FEATURES and isinstance(v, (int, float)) and not isinstance(v, bool)}


def basis(p):
    mult = 100.0 if p.get("kind") == "option" else 1.0
    b = abs(float(p.get("qty") or 0) * float(p.get("entry_px") or 0) * mult)
    return b or abs(float(p.get("risk_usd") or 0)) or None


def classify(p, flags, feats, rng):
    """(loss_class, range_flags) for a LOSS. rng = this ledger's entry in tested_range.json or None."""
    if flags:
        return "EXECUTION_ERROR", []
    if not rng:
        return "NEEDS_RANGE", []
    out = [k for k, (lo, hi) in (rng.get("features") or {}).items() if k in feats and not (lo <= feats[k] <= hi)]
    worst = rng.get("worst_trade_usd")
    realized = float(p.get("realized") or 0)
    if out or (worst is not None and realized < -abs(float(worst))):
        return "OUTSIDE_TESTED_RANGE", out
    return "BAD_LUCK", []


def label_trade(p, rng_all=None):
    """One label row (a dict, no row_id) for a CLOSED position. VOID positions get outcome VOID and are never used."""
    realized = float(p.get("realized") or 0)
    if p.get("status") == "VOID":
        outcome, win = "VOID", None
    else:
        outcome = "WIN" if realized > 0 else "LOSS" if realized < 0 else "FLAT"
        win = 1 if realized > 0 else 0
    b = basis(p)
    flags, feats = exec_flags(p), features(p)
    lc, rf = (None, [])
    if outcome == "LOSS":
        lc, rf = classify(p, flags, feats, (rng_all or {}).get(p.get("ledger")))
    fees = float(p.get("fees") or 0)
    return {"trade_id": p["id"], "label_version": LABEL_VERSION, "supersedes": None, "ledger": p.get("ledger"),
            "rule_version": p.get("version"), "ticker": p.get("ticker"), "direction": p.get("direction") or p.get("side"),
            "signal_t": p.get("signal_t"), "entry_t": p.get("entry_t"), "exit_t": p.get("exit_t"), "outcome": outcome, "win": win,
            "ret": round(realized / b, 6) if b and outcome != "VOID" else None,
            "ret_2x": round((realized - fees) / b, 6) if b and outcome != "VOID" else None,   # double costs: fees counted twice
            "realized_usd": round(realized, 2), "r_mult": p.get("r_mult"), "fees_usd": round(fees, 2), "slippage_bp": None,
            "exec_flags": flags, "loss_class": lc, "range_flags": rf, "features": feats}


# ------------------------------------------------------------------------------------------------ table
def sync(positions, rng_all=None):
    """Insert a label for every CLOSED/VOID position that has none (idempotent, append-only). Returns the number added."""
    schema()
    have = {r["trade_id"] for r in store.q("SELECT DISTINCT trade_id FROM review_labels")}
    n = 0
    for p in positions:
        if p.get("status") not in ("CLOSED", "VOID") or p["id"] in have:
            continue
        r = label_trade(p, rng_all)
        store.x("INSERT INTO review_labels(trade_id,label_version,supersedes,ledger,rule_version,ticker,direction,signal_t,entry_t,exit_t,"
                "outcome,win,ret,ret_2x,realized_usd,r_mult,fees_usd,slippage_bp,exec_flags,loss_class,range_flags,features,created) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))",
                (r["trade_id"], r["label_version"], None, r["ledger"], r["rule_version"], r["ticker"], r["direction"], r["signal_t"],
                 r["entry_t"], r["exit_t"], r["outcome"], r["win"], r["ret"], r["ret_2x"], r["realized_usd"], r["r_mult"], r["fees_usd"],
                 r["slippage_bp"], json.dumps(r["exec_flags"]), r["loss_class"], json.dumps(r["range_flags"]), json.dumps(r["features"])))
        n += 1
    return n


def supersede(trade_id, **changes):
    """A correction adds a new row that supersedes the latest one; the old row is never edited."""
    schema()
    cur = latest(trade_id)
    if not cur:
        return None
    new = dict(cur, **changes)
    store.x("INSERT INTO review_labels(trade_id,label_version,supersedes,ledger,rule_version,ticker,direction,signal_t,entry_t,exit_t,"
            "outcome,win,ret,ret_2x,realized_usd,r_mult,fees_usd,slippage_bp,exec_flags,loss_class,range_flags,features,override_class,note,"
            "reviewed_at,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'),datetime('now'))",
            (trade_id, LABEL_VERSION, cur["row_id"], new["ledger"], new["rule_version"], new["ticker"], new["direction"], new["signal_t"],
             new["entry_t"], new["exit_t"], new["outcome"], new["win"], new["ret"], new["ret_2x"], new["realized_usd"], new["r_mult"],
             new["fees_usd"], new["slippage_bp"], json.dumps(new["exec_flags"]), new["loss_class"], json.dumps(new["range_flags"]),
             json.dumps(new["features"]), new.get("override_class"), new.get("note")))
    return latest(trade_id)


CLASSES = ("BAD_LUCK", "EXECUTION_ERROR", "OUTSIDE_TESTED_RANGE")


def annotate(trade_id, note=None, override_class=None):
    """Nick's note and class override, stored beside the code's class (a new row that supersedes the latest). Returns the row or an error."""
    note = (str(note).strip()[:500] if note else None) or None
    if override_class in ("", None):
        override_class = None
    elif override_class not in CLASSES:
        return {"error": "override_class must be one of " + ", ".join(CLASSES)}
    if not note and not override_class:
        return {"error": "nothing to save"}
    row = supersede(trade_id, note=note, override_class=override_class)
    return row or {"error": "no label for that trade yet"}


def export_csv(path):
    """The newest label per trade as CSV (journal/review_labels.csv is git-ignored). Returns the row count."""
    import csv
    rows = latest_all()
    cols = ["trade_id", "label_version", "supersedes", "ledger", "rule_version", "ticker", "direction", "signal_t", "entry_t", "exit_t", "outcome",
            "win", "ret", "ret_2x", "realized_usd", "r_mult", "fees_usd", "slippage_bp", "exec_flags", "loss_class", "range_flags", "features",
            "override_class", "note", "reviewed_at"]
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([json.dumps(r[c]) if isinstance(r.get(c), (list, dict)) else r.get(c) for c in cols])
    return len(rows)


def _row(r):
    r = dict(r)
    for k in ("exec_flags", "range_flags", "features"):
        r[k] = json.loads(r[k] or ("{}" if k == "features" else "[]"))
    return r


def latest(trade_id):
    schema()
    rows = store.q("SELECT * FROM review_labels WHERE trade_id=? ORDER BY row_id DESC LIMIT 1", (trade_id,))
    return _row(rows[0]) if rows else None


def latest_all():
    """The newest row per trade_id (what M1 reads)."""
    schema()
    rows = store.q("SELECT * FROM review_labels WHERE row_id IN (SELECT MAX(row_id) FROM review_labels GROUP BY trade_id) ORDER BY exit_t DESC")
    return [_row(r) for r in rows]


# ------------------------------------------------------------------------------------------------ scorecard
def _max_dd(rets):
    peak = c = dd = 0.0
    for x in rets:
        c += x
        peak = max(peak, c)
        dd = max(dd, peak - c)
    return dd


def scorecard_row(ledger, rows, rng_all=None):
    """Live numbers from the label rows (VOID excluded) and the light. `ret` is per $ of notional."""
    use = [r for r in rows if r["ledger"] == ledger and r["outcome"] in ("WIN", "LOSS", "FLAT") and r["ret"] is not None]
    n = len(use)
    rets = [r["ret"] for r in use]
    wins, losses = [x for x in rets if x > 0], [x for x in rets if x < 0]
    mean = sum(rets) / n if n else None
    pf = (sum(wins) / -sum(losses)) if losses else (None if not wins else math.inf)
    rng = (rng_all or {}).get(ledger) or {}
    lo, hi = rng.get("mean_ret_lo"), rng.get("mean_ret_hi")
    if n < MIN_TRADES:
        light, why = "TOO EARLY", f"{n} of {MIN_TRADES} live trades: shown, not judged"
    elif lo is None or hi is None:
        light, why = "NO RANGE", "config/tested_range.json has no backtest range for this rule yet"
    elif lo <= mean <= hi:
        light, why = "INSIDE", "live mean is inside the backtest's 90% range"
    else:
        light, why = "WATCH", "live mean is outside the backtest's 90% range (one month: a flag, never an automatic stop)"
    return {"ledger": ledger, "trades": n, "win_rate": round(100 * len(wins) / n, 1) if n else None,
            "mean_ret": round(mean, 6) if mean is not None else None, "profit_factor": None if pf in (None, math.inf) else round(pf, 2),
            "max_drawdown_ret": round(_max_dd(rets), 6) if n else None, "light": light, "why": why,
            "backtest_range": [lo, hi] if lo is not None else None}


# ------------------------------------------------------------------------------------------------ page payload
def view(rules=("nbs_spy_ls", "etf10_rsi2", "pead_t21_tp", "core_sso", "noise"), limit=200):
    import v4store as S
    rng_all = tested_range()
    pos = S.positions()
    added = sync(pos, rng_all)
    rows = latest_all()
    by_id = {p["id"]: p for p in pos}
    journal = []
    for r in rows[:limit]:
        p = by_id.get(r["trade_id"]) or {}
        journal.append({"trade_id": r["trade_id"], "date": (r["exit_t"] or "")[:10], "ledger": r["ledger"], "ticker": r["ticker"],
                        "direction": r["direction"], "qty": p.get("qty"), "signal_t": r["signal_t"], "entry_px": p.get("entry_px"),
                        "exit_px": p.get("exit_px"), "exit_reason": p.get("exit_reason"), "net_usd": r["realized_usd"],
                        "r": r["r_mult"], "fees": r["fees_usd"], "outcome": r["outcome"], "loss_class": r["override_class"] or r["loss_class"],
                        "code_class": r["loss_class"], "exec_flags": r["exec_flags"], "range_flags": r["range_flags"],
                        "mfe": p.get("mfe"), "mae": p.get("mae"), "note": r.get("note"), "features": r["features"]})
    counts = {}
    for r in rows:
        if r["loss_class"]:
            counts[r["loss_class"]] = counts.get(r["loss_class"], 0) + 1
    return {"version": VERSION, "label": "PAPER (simulated fills); labels are computed by code", "added": added, "trades": len(rows),
            "journal": journal, "loss_counts": counts, "scorecard": [scorecard_row(l, rows, rng_all) for l in rules],
            "tested_range_loaded": bool(rng_all), "flags_not_derivable": FLAGS_NOT_DERIVABLE,
            "schema": ["trade_id", "label_version", "supersedes", "ledger", "rule_version", "ticker", "direction", "signal_t", "entry_t",
                       "exit_t", "outcome", "win", "ret", "ret_2x", "realized_usd", "r_mult", "fees_usd", "slippage_bp", "exec_flags",
                       "loss_class", "range_flags", "features", "override_class", "note", "reviewed_at"]}
