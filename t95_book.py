"""t95_book.py - T95 "cross-sectional ML stock book" (Alpha158-style factors, top 5 of the 1,000 largest, monthly): PAPER ledger (2026-12-05).

REGISTERED before any result: TradingVault/Research/2026-12-04-t95-prereg.md. Result: research 1997-2021 PASS 4/4, sealed 2022-2025 PASS 3/3,
narrowly ([[Research/2026-12-04-t95-result]], BACKTEST, trial 131). A candidate, not promoted: Bonferroni fails (p 1.0 at 131 trials), the
sealed 90% CI clears zero by 0.02 points, the edge shrank over time, the research drawdown was -68%. Approved by the captain for a PAPER
forward test. NEVER real money: no order path here, no broker call except reading quotes.

Rule (frozen; any change ships as a new ledger version and the forward count restarts)
  Each month, on the last session of the PREVIOUS month, the model scores the 1,000 largest US common stocks (close >= $5) and the 5
  highest scores are the picks. They are bought at the first open of the month and held to the next month's first open, then replaced.
  Equal weight: each pick gets 20% of the book's equity. A name that is picked two months in a row is KEPT (no trade, no cost), as in
  the backtest, which charges costs only on names entering and leaving.
Where the picks come from (the desk cannot make them itself): the factors and the model need the 1,000-stock universe with daily bars
  and 30 years of training history. They are made on Nick's Mac by wrds_lab/t95_picks.py (same factor and model code as the backtest) and
  written to config/t95_picks.json. This module only READS that file. See the PR text for the exact steps.
  The file is checked before it is used: hold_month must be the current month; signal_month_end must be the last session of the
  previous month (not later: no look-ahead); generated_at must be before the first open of the month; exactly 5 distinct tickers.
  The first valid file seen for a month is saved as that month's plan and can never be changed by a later file or a restart.
Sizing: equity = start equity (config/v4.json "t95_start_equity_usd", default $10,000) + this book's own realized P/L. WHOLE shares:
  shares = floor(20% x equity / ask). A pick that costs more than that is skipped and reported (never rounded up). Leftover cash stays cash.
Fills (T32 cost model): forward_lab prices a buy at the ask and a sell at the bid; the quote is widened to at least $0.005 a share
  half-spread around the mid (T32), and forward_lab adds 0.15 bp. A wider live spread is charged as it is. Quotes: Schwab via marketdata
  when connected, else Alpaca IEX (labeled). An entry with no fresh quote by 09:55 is MISSED; exits are never dropped (retried to 15:55).
Missed month: no valid picks by 09:55 on the first session -> nothing is bought, the old names are KEPT (not sold blind) and the month is
  marked MISSED and alerted. The next month's picks replace them as usual.
Drawdown alert: once a month, when the book's equity is at least `t95_dd_alert_pct` (default 10%) below its equity at that month's first
  open, a desk alert is raised (desk feed only, not the phone). A month-end line (month P/L) is raised on the last session.
Isolation: its own SQLite file (journal/t95_book.db, never git), its own thread, no v4store, no risk books, no v4exec.overnight(), not
  counted in the 4 rules or any other book's P/L. Stops for the KILL file and the config/v4.json switch "t95_book" (missing = off).
"""
import json
import math
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone

import core
import forward_lab as FL

LEDGER, VERSION = "t95_book", "2026-12-05.t95-1"
TOPN, WEIGHT = 5, 0.20
DEFAULT_EQUITY, DEFAULT_DD_PCT = 10_000.0, 10.0
HALF_SPREAD = 0.005
OPEN, FILL_UNTIL, CLOSE_BY, MONTH_END_AT = "09:30", "09:55", "15:55", "15:45"
NEEDED_MONTHS = 6                                           # a first read after 6 forward months; 40 trades takes 8 months at 5 names
LABEL = "PAPER (simulated fills); rule = T95, BACKTEST research 1997-2021 pass + sealed 2022-2025 pass (narrow). Candidate, not promoted"
DB = FL.HERE / "journal" / "t95_book.db"
PICKS_FILE = FL.HERE / "config" / "t95_picks.json"
_state = {"thread": None, "stop": False, "last_error": None, "last_step": None}
_lock = threading.RLock()
TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,5}$")


def picks_path():
    return type(PICKS_FILE)(os.environ.get("T95_PICKS") or PICKS_FILE)


# ------------------------------------------------------------------------------------------------ pure rules
def first_session_of_month(d):
    from core_spy import is_session, prev_session
    return is_session(d) and prev_session(d).month != d.month


def last_session_of_month(d):
    from core_spy import is_session, next_session
    return is_session(d) and next_session(d).month != d.month


def validate_picks(doc, today, now_utc):
    """Returns (picks, None) or (None, why). `today` is the rebalance day (the first session of the month)."""
    from core_spy import prev_session
    if not isinstance(doc, dict):
        return None, "picks file is not a JSON object"
    if doc.get("hold_month") != today.strftime("%Y-%m"):
        return None, f"picks are for {doc.get('hold_month')}, not {today.strftime('%Y-%m')}"
    try:
        sig = date.fromisoformat(str(doc.get("signal_month_end"))[:10])
    except ValueError:
        return None, "signal_month_end is missing or not a date"
    want = prev_session(today)
    if sig > want:
        return None, f"signal {sig} is after the last session of the previous month ({want}): look-ahead"
    if sig < want:
        return None, f"signal {sig} is not the last session of the previous month ({want}): stale"
    try:
        gen = datetime.fromisoformat(str(doc.get("generated_at")).replace("Z", "+00:00"))
        if gen.tzinfo is None:
            gen = gen.replace(tzinfo=core.ET)
    except ValueError:
        return None, "generated_at is missing or not a time"
    first_open = datetime.combine(today, datetime.strptime(OPEN, "%H:%M").time(), tzinfo=core.ET)
    if gen > first_open.astimezone(timezone.utc) or gen > now_utc:
        return None, "picks were generated after the first open of the month: look-ahead"
    pk = doc.get("picks")
    if not isinstance(pk, list) or len(pk) != TOPN:
        return None, f"need exactly {TOPN} picks"
    out, seen = [], set()
    for x in pk:
        t = str((x or {}).get("ticker", "")).upper()
        if not TICKER.match(t) or t in seen:
            return None, f"bad or repeated ticker {t!r}"
        seen.add(t)
        out.append({"ticker": t, "score": (x or {}).get("score"), "permno": (x or {}).get("permno")})
    return out, None


def target_shares(equity, ask):
    """Whole shares for one pick: floor(20% x equity / ask). 0 when one share costs more than the slice."""
    if not ask or ask <= 0 or equity <= 0:
        return 0
    return int(math.floor(equity * WEIGHT / ask + 1e-9))


def t32_quote(q):
    """T32 half-spread ($0.005 a share) around the mid is the floor; a wider live quote is charged as it is."""
    mid = (float(q["bid"]) + float(q["ask"])) / 2
    return dict(q, bid=round(min(float(q["bid"]), mid - HALF_SPREAD), 4), ask=round(max(float(q["ask"]), mid + HALF_SPREAD), 4))


# ------------------------------------------------------------------------------------------------ ledger
class Ledger:
    """Monthly plans, executions and the summary on top of forward_lab. `quote_fn(sym) -> {bid, ask, t}` and `now` are injectable."""

    def __init__(self, path=None, quote_fn=None, now=None, equity_fn=None):
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.lab = FL.Lab(path or DB, now=self.now)
        self.quote_fn = quote_fn
        self.equity_fn = equity_fn or (lambda: start_equity())
        c = self.lab._c
        c.execute("CREATE TABLE IF NOT EXISTS t95_plan(month TEXT PRIMARY KEY, signal_me TEXT, picks TEXT, equity REAL, made TEXT, executed TEXT)")
        c.execute("CREATE TABLE IF NOT EXISTS t95_kv(k TEXT PRIMARY KEY, v TEXT)")

    # -- plans
    def save_plan(self, month, signal_me, picks, equity):
        """Idempotent: one plan per month; a later file or a restart can never change it."""
        with _lock:
            if self.lab._c.execute("SELECT month FROM t95_plan WHERE month=?", (month,)).fetchone():
                return False
            self.lab._c.execute("INSERT INTO t95_plan VALUES(?,?,?,?,?,NULL)",
                                (month, signal_me, json.dumps(picks), float(equity), self.now().isoformat()))
        return True

    def plan(self, month):
        r = self.lab._c.execute("SELECT * FROM t95_plan WHERE month=?", (month,)).fetchone()
        return dict(r) if r else None

    def mark(self, month, status):
        self.lab._c.execute("UPDATE t95_plan SET executed=? WHERE month=?", (status, month))

    def kv(self, k, v=None):
        if v is None:
            r = self.lab._c.execute("SELECT v FROM t95_kv WHERE k=?", (k,)).fetchone()
            return r["v"] if r else None
        self.lab._c.execute("INSERT OR REPLACE INTO t95_kv VALUES(?,?)", (k, str(v)))
        return v

    # -- positions
    def open_names(self):
        return {p["asset"]: p for p in self.lab.positions(LEDGER, "OPEN")}

    def realized(self):
        return round(sum(p["realized"] or 0 for p in self.lab.positions(LEDGER, "CLOSED")), 2)

    def equity(self, start=None):
        """Start equity + this book's realized P/L (closed names only). Marks of open names are added by the caller."""
        return round(float(start if start is not None else self.equity_fn()) + self.realized(), 2)

    def close_names(self, names, reason):
        """Close the named open positions at a fresh quote. Returns (closed, wait). A name with no quote now stays open and is retried."""
        closed, wait = 0, []
        for nm in names:
            p = self.open_names().get(nm)
            if not p:
                continue
            q = self.quote_fn(nm)
            r, why = (None, "no quote") if not q else self.lab.close(p["id"], t32_quote(q), reason)
            if why:
                wait.append(f"{nm}: {why}")
            else:
                closed += 1
        return closed, wait

    def open_names_for(self, plan, signal_t):
        """Buy the picks that are not already held. Returns (opened_or_held, missed_reasons, skipped_too_dear)."""
        month = plan["month"]
        held = self.open_names()
        got, missed, dear = 0, [], []
        eq = float(plan["equity"])
        for pk in json.loads(plan["picks"]):
            nm = pk["ticker"]
            if nm in held:
                got += 1
                continue
            q = self.quote_fn(nm)
            if not q:
                missed.append(f"{nm}: no quote")
                continue
            qty = target_shares(eq, float(q["ask"]))
            if qty < 1:
                dear.append(f"{nm}: one share costs more than {WEIGHT:.0%} of ${eq:,.0f}")
                continue
            pid, why = self.lab.open(f"{LEDGER}:{month}:{nm}", LEDGER, nm, "long", qty, t32_quote(q), signal_t, cost_model="shares",
                                     note=f"T95 pick for {month}, score {pk.get('score')}, equity ${eq:,.0f}")
            if pid or (why and "never opens twice" in why):
                got += 1
            else:
                missed.append(f"{nm}: {why}")
        return got, missed, dear

    # -- numbers for the page
    def mtm(self):
        """Open P/L at the last quote (bid for longs). None when a held name has no quote now."""
        tot = 0.0
        for nm, p in self.open_names().items():
            q = self.quote_fn(nm)
            if not q:
                return None
            tot += (float(q["bid"]) - p["entry_px"]) * p["qty"]
        return round(tot, 2)

    def summary(self):
        cl = self.lab.positions(LEDGER, "CLOSED")
        pl = [p["realized"] for p in cl]
        plans = [dict(r) for r in self.lab._c.execute("SELECT month, signal_me, picks, equity, executed FROM t95_plan ORDER BY month")]
        wins = [x for x in pl if x > 0]
        return {"label": LABEL, "version": VERSION, "start_equity": start_equity(), "realized": round(sum(pl), 2),
                "equity": round(start_equity() + sum(pl), 2), "closed_trades": len(cl), "win_rate": round(100 * len(wins) / len(pl), 1) if pl else None,
                "months_planned": len(plans), "months_executed": sum(1 for p in plans if (p["executed"] or "").startswith("OPENED")),
                "months_missed": sum(1 for p in plans if (p["executed"] or "").startswith("MISSED")), "needed_months": NEEDED_MONTHS,
                "plans": [{"month": p["month"], "signal_month_end": p["signal_me"], "equity": p["equity"], "executed": p["executed"],
                           "picks": [x["ticker"] for x in json.loads(p["picks"])]} for p in plans][-12:],
                "open": [{"ticker": p["asset"], "qty": p["qty"], "entry": p["entry_px"], "since": p["entry_t"]} for p in self.lab.positions(LEDGER, "OPEN")],
                "closed": [{"ticker": p["asset"], "qty": p["qty"], "entry": p["entry_px"], "exit": p["exit_px"], "net": p["realized"],
                            "exit_t": p["exit_t"], "reason": p["exit_reason"]} for p in cl][-30:]}


# ------------------------------------------------------------------------------------------------ settings and live wiring
def _cfg():
    try:
        import retire
        return retire.cfg()
    except Exception:
        return {}


def start_equity():
    try:
        v = float(_cfg().get("t95_start_equity_usd") or DEFAULT_EQUITY)
        return v if v > 0 else DEFAULT_EQUITY
    except (TypeError, ValueError):
        return DEFAULT_EQUITY


def dd_alert_pct():
    try:
        v = float(_cfg().get("t95_dd_alert_pct") or DEFAULT_DD_PCT)
        return v if v > 0 else DEFAULT_DD_PCT
    except (TypeError, ValueError):
        return DEFAULT_DD_PCT


def enabled():
    import retire
    return bool(_cfg().get("t95_book", False)) and not retire.is_retired(LEDGER)


def _utc_iso(ts):
    import pandas as pd
    t = pd.Timestamp(ts)
    return (t.tz_localize(core.ET) if t.tzinfo is None else t).tz_convert("UTC").isoformat()


def _quote(sym):
    """Schwab (marketdata) when it gives a two-sided quote with a timestamp, else Alpaca IEX (src labeled)."""
    try:
        import marketdata
        q = marketdata.quote(sym)
        if q and q.get("bid") and q.get("ask") and q.get("quote_time") and q.get("executable") is not False:
            return {"bid": float(q["bid"]), "ask": float(q["ask"]), "t": _utc_iso(q["quote_time"]), "src": "Schwab"}
    except Exception:
        pass
    import broker
    return broker.quote_latest(sym) if broker.configured() else None


def _alert(kind_ref, title, body, level="normal"):
    try:
        import alerts
        alerts.alert("t95", title, body, kind_ref, level)          # desk feed only: "t95" is not a phone alert kind
    except Exception:
        pass


def _latency():
    try:
        import v4common as C
        return C.latency_s()
    except Exception:
        return 1.0


def read_picks():
    try:
        return json.loads(picks_path().read_text()), None
    except FileNotFoundError:
        return None, "no picks file (config/t95_picks.json)"
    except (OSError, ValueError) as e:
        return None, f"picks file unreadable: {type(e).__name__}"


def step(ledger, now_et=None):
    """One scheduler tick (safe to call any number of times; every action is idempotent)."""
    import killfile
    from core_spy import is_session
    t = now_et or core.now_et()
    hm, today = t.strftime("%H:%M"), t.date()
    if not is_session(today):
        return "not a session"
    if killfile.PATH.exists():                                  # the KILL file: close what is open, plan and open nothing
        names = list(ledger.open_names())
        if names:
            _, wait = ledger.close_names(names, "kill file")
            return "kill file: " + ("waiting to close: " + "; ".join(wait) if wait else "closed")
        return "kill file present"
    month = today.strftime("%Y-%m")
    if first_session_of_month(today) and OPEN <= hm < CLOSE_BY:
        pl = ledger.plan(month)
        if pl is None and hm < FILL_UNTIL:
            doc, why = read_picks()
            pk, why2 = validate_picks(doc, today, t.astimezone(timezone.utc)) if doc is not None else (None, why)
            if pk:
                ledger.save_plan(month, str(doc["signal_month_end"])[:10], pk, ledger.equity())
                pl = ledger.plan(month)
            else:
                return f"waiting for picks: {why2}"
        if pl is None:
            if hm >= FILL_UNTIL:
                ledger.save_plan(month, "-", [], ledger.equity())
                ledger.mark(month, "MISSED: no valid picks by " + FILL_UNTIL + "; old names kept")
                _alert(f"t95:missed:{month}", "T95: no picks this month", f"No valid picks file for {month} by {FILL_UNTIL}. Nothing was bought; any old names are kept.", "high")
            return "missed" if hm >= FILL_UNTIL else "waiting"
        if pl["executed"] is None:
            picks = json.loads(pl["picks"])
            if not picks:
                return "missed (empty plan)"
            keep = {x["ticker"] for x in picks}
            _, wait = ledger.close_names([n for n in ledger.open_names() if n not in keep], "monthly rebalance")
            if wait:
                return "waiting to close: " + "; ".join(wait)
            if hm > FILL_UNTIL and not any(p["id"].startswith(f"{LEDGER}:{month}:") for p in ledger.lab.positions(LEDGER)):
                ledger.mark(month, "MISSED: no fill by " + FILL_UNTIL)
                _alert(f"t95:nofill:{month}", "T95: no fill", f"No fresh quotes by {FILL_UNTIL} for {month}; nothing bought.", "high")
                return "missed"
            sig = datetime.combine(today, datetime.strptime(OPEN, "%H:%M").time(), tzinfo=core.ET) + timedelta(seconds=_latency())
            got, missed, dear = ledger.open_names_for(pl, sig.astimezone(timezone.utc))
            if not missed:
                ledger.mark(month, "OPENED" + (f" ({len(dear)} too dear)" if dear else ""))
                ledger.kv(f"month_start_equity:{month}", ledger.equity())
                return "opened" + (": " + "; ".join(dear) if dear else "")
            if hm > FILL_UNTIL:
                ledger.mark(month, "MISSED: " + "; ".join(missed))
            return "retry: " + "; ".join(missed)
    # drawdown and month-end lines, once a month each
    base = ledger.kv(f"month_start_equity:{month}")
    if base and ledger.open_names() and OPEN <= hm < CLOSE_BY:
        m = ledger.mtm()
        if m is not None:
            eq = ledger.equity() + m
            dd = 100 * (eq / float(base) - 1)
            if dd <= -dd_alert_pct():
                _alert(f"t95:dd:{month}", "T95 paper book: drawdown",
                       f"The T95 paper book is {dd:.1f}% below its {month} start (equity ${eq:,.0f}). Simulated fills, not real money.", "high")
            if last_session_of_month(today) and hm >= MONTH_END_AT:
                _alert(f"t95:monthend:{month}", "T95 paper book: month end",
                       f"{month}: {dd:+.1f}% from the month's first open (equity ${eq:,.0f}, simulated fills).")
    return "idle"


def _run():
    lg = Ledger(quote_fn=_quote)
    while not _state["stop"]:
        try:
            if enabled():
                _state["last_step"] = step(lg)
        except Exception as e:                         # never let the ledger thread die
            _state["last_error"] = f"{type(e).__name__}: {e}"
        time.sleep(20)


def start():
    if _state["thread"] and _state["thread"].is_alive():
        return True
    if not enabled():
        return False
    _state["stop"] = False
    th = threading.Thread(target=_run, daemon=True, name="t95_book")
    _state["thread"] = th
    th.start()
    return True


def status():
    th = _state["thread"]
    base = {"version": VERSION, "running": bool(th and th.is_alive()), "enabled": False, "last_step": _state["last_step"],
            "last_error": _state["last_error"], "label": LABEL, "verdict": "candidate, paper", "start_equity": start_equity(),
            "months_planned": 0, "months_executed": 0, "months_missed": 0, "needed_months": NEEDED_MONTHS, "plans": [], "open": [], "closed": []}
    try:
        base["enabled"] = enabled()
    except Exception:
        pass
    if DB.exists():
        base.update(Ledger(quote_fn=_quote).summary())
    base["picks_file"] = "present" if picks_path().exists() else "missing"
    return base
