"""t90_pension.py - T90 "front-running 60/40 pension rebalancers", long/short SPY vs IEF: PAPER ledger (2026-12-04).

REGISTERED before any result: TradingVault/Research/2026-12-04-t90-prereg.md. Result: research 2002-09..2021 PASS 4/4,
sealed 2022-2025 PASS 3/3 ([[Research/2026-12-04-t90-result]], BACKTEST). Weak pass: t about 2, Bonferroni p 1.0 at 118
trials. Nick said YES to a 40-trade PAPER forward test (2026-12-04). Not promoted. NEVER real money: no order path here.

Source: Harvey, Mazzoleni & Melone, "The Unintended Consequences of Rebalancing", NBER w33554 (2025), Section 4 + App. B.

Rule (frozen; any change ships as a new ledger version and the forward count restarts)
  Signals at day t's close, from daily SPY and IEF returns (dividend-adjusted closes):
    simulate 60/40 portfolios whose stock weight drifts w' = w(1+Rs) / (w(1+Rs) + (1-w)(1+Rb)).
    Threshold_d resets to 60% when |w - 60%| >= d (d = 0, 0.1% ... 2.5%, 26 values; signal = average of w - 60%).
    Calendar resets on the month's last session. Position weight W_t = 0.5 x (-Threshold_t / 1.5% + modified Calendar_t),
    modified Calendar = sign(-Cal_t) in the last 5 sessions of a month, sign(Cal_{t-4}) on the first session of a month, else 0.
  W_t > 0: long SPY, short IEF. W_t < 0: short SPY, long IEF. Same dollars on each leg = |W_t| x BASE.
  Fill: the position set at close t is entered at the NEXT session's open and held to the following open (the backtest's
  timing). One "trade" = one session's pair (both legs, open to next open). 40 pair-sessions = the forward test.
Sizing for a $3,000 account (BASE_USD): each leg is |W| x $3,000, capped at 1.0 x $3,000 (the backtest's largest was about
  0.83). WHOLE SHARES only (a short can't be fractional): shares = round(notional / price). If either leg rounds to 0 the
  session is FLAT (no trade, counted as a flat day). SPY is about $680 a share, so |W| under about 0.11 means flat and the
  sizes are coarse: 1 SPY share is about $680 of the $3k. Gross exposure is 2 x |W| x $3,000, up to $6,000 at the cap
  (2.0x equity, the Reg T limit), so it NEEDS A MARGIN ACCOUNT that allows shorting. Nick's real account is long options
  only: this strategy cannot run there. Borrow fees are not charged (both are general collateral: a stated limit).
Fills: simulated by forward_lab.py at a quote snapshot (buy at the ask, sell at the bid, 0.15 bp), the first fresh quote at or
  after 09:30:00 ET + the desk latency. Quotes: Schwab via marketdata when connected, else Alpaca IEX (labeled). An entry
  with no fresh quote by 09:55 is MISSED (the old legs still close at the next valid quote; exits are never dropped).
Known deviations from the backtest: Alpaca adjusted daily closes (SIP) instead of CRSP total returns; the simulation starts
  at START_DAY and needs WARMUP_DAYS sessions before the first trade (the threshold portfolios forget their start within
  months); whole-share sizing; quotes, not the official open.
Isolation: its own SQLite file (journal/t90_pension.db, never git), its own thread, no v4store, no risk books, no
  v4exec.overnight(). Stops for the KILL file (killfile.py) and the config/v4.json switch "t90_pension" (missing = off).
"""
import json
import math
import threading
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

import core
import forward_lab as FL

LEDGER, VERSION = "t90_pension", "2026-12-04.t90-1"
TARGET, SCALE, WEEK4 = 0.60, 0.015, 5
DELTAS = np.round(np.arange(0, 0.02501, 0.001), 4)
BASE_USD, W_CAP = 3000.0, 1.0
START_DAY, WARMUP_DAYS = "2016-01-01", 252
PLAN_FROM, OPEN, FILL_UNTIL, CLOSE_BY = "16:10", "09:30", "09:55", "15:55"
NEEDED = 40
LABEL = "PAPER (simulated fills); rule = T90, BACKTEST research 2002-2021 pass + sealed 2022-2025 pass (weak, t about 2)"
DB = FL.HERE / "journal" / "t90_pension.db"
_state = {"thread": None, "stop": False, "last_error": None, "last_step": None}
_lock = threading.RLock()


# ------------------------------------------------------------------------------------------------ pure signal
def drift(w, rs, rb):
    a, b = w * (1 + rs), (1 - w) * (1 + rb)
    return a / (a + b)


def threshold_signal(rs, rb):
    out = np.zeros((len(DELTAS), len(rs)))
    for k, d in enumerate(DELTAS):
        w = TARGET
        for t in range(len(rs)):
            w = drift(w, rs[t], rb[t])
            out[k, t] = w - TARGET
            if abs(w - TARGET) >= d:
                w = TARGET
    return out.mean(0)


def calendar_signal(rs, rb, last_day):
    out, w = np.zeros(len(rs)), TARGET
    for t in range(len(rs)):
        w = drift(w, rs[t], rb[t])
        out[t] = w - TARGET
        if last_day[t]:
            w = TARGET
    return out


def calendar_flags(days, next_session):
    """(last_day, first_day, pos_from_end) for each date in `days`. The month-end is known from the exchange CALENDAR
    (next_session), never from future prices: the sessions after the last date are generated, not read."""
    days = [d if not hasattr(d, "date") else d.date() for d in days]
    ext = list(days)
    while ext and next_session(ext[-1]).month == ext[-1].month:
        ext.append(next_session(ext[-1]))
    mon = [(d.year, d.month) for d in ext]
    pos, n = [], len(ext)
    for i in range(n):
        j = i
        while j + 1 < n and mon[j + 1] == mon[i]:
            j += 1
        pos.append(j - i)                                       # 0 = the month's last session
    pos = np.array(pos[:len(days)])
    first = np.array([i > 0 and mon[i] != mon[i - 1] for i in range(len(days))])
    return pos == 0, first, pos


def weights(rs, rb, last_day, first_day, pos_from_end):
    """W_t for every day, from data up to and including day t only (changing later returns cannot change W_t)."""
    thr = threshold_signal(rs, rb)
    cal = calendar_signal(rs, rb, last_day)
    cal_mod = np.where(pos_from_end < WEEK4, np.sign(-cal), 0.0)
    lag4 = np.concatenate([np.zeros(4), cal[:-4]])
    cal_mod = np.where(first_day, np.sign(lag4), cal_mod)
    return 0.5 * (-thr / SCALE + cal_mod)


def legs_for(w, px_spy, px_ief, base=BASE_USD):
    """Whole-share pair for weight w. Returns {"flat": bool, "why": str, "legs": [{sym, direction, qty}], "w_used": float}."""
    wu = float(max(-W_CAP, min(W_CAP, w)))
    notional = abs(wu) * base
    qs, qi = int(round(notional / px_spy)), int(round(notional / px_ief))
    if wu == 0 or qs < 1 or qi < 1:
        return {"flat": True, "why": f"|W|={abs(w):.3f}: a leg rounds to 0 shares (SPY {notional / px_spy:.2f}, IEF {notional / px_ief:.2f})",
                "legs": [], "w_used": wu}
    long_spy = wu > 0
    return {"flat": False, "why": "", "w_used": wu, "capped": abs(w) > W_CAP,
            "legs": [{"sym": "SPY", "direction": "long" if long_spy else "short", "qty": qs},
                     {"sym": "IEF", "direction": "short" if long_spy else "long", "qty": qi}]}


def plan_from_daily(spy, ief, next_session):
    """spy / ief: frames indexed by session date with a Close column (adjusted). Returns the plan for the LAST date."""
    j = spy[["Close"]].join(ief[["Close"]], lsuffix="_s", rsuffix="_b", how="inner").dropna()
    if len(j) < WARMUP_DAYS + 5:
        return {"ok": False, "why": f"only {len(j)} sessions of history, need {WARMUP_DAYS + 5}"}
    rs, rb = j.Close_s.pct_change().fillna(0).to_numpy(), j.Close_b.pct_change().fillna(0).to_numpy()
    last, first, pos = calendar_flags(list(j.index), next_session)
    w = weights(rs, rb, last, first, pos)
    return {"ok": True, "day": j.index[-1].date().isoformat(), "w": float(w[-1]), "px_spy": float(j.Close_s.iloc[-1]),
            "px_ief": float(j.Close_b.iloc[-1]), "sessions": len(j)}


# ------------------------------------------------------------------------------------------------ ledger
class Ledger:
    """Plans, executions and the summary on top of forward_lab. `quote_fn(sym) -> {bid, ask, t}` and `now` are injectable."""

    def __init__(self, path=None, quote_fn=None, now=None):
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.lab = FL.Lab(path or DB, now=self.now)
        self.quote_fn = quote_fn
        self.lab._c.execute("CREATE TABLE IF NOT EXISTS t90_plan(day TEXT PRIMARY KEY, w REAL, px_spy REAL, px_ief REAL, legs TEXT, "
                            "flat INTEGER, why TEXT, made TEXT, executed TEXT)")

    def save_plan(self, p):
        """Idempotent: one plan per signal day; a restart can't change it."""
        d = legs_for(p["w"], p["px_spy"], p["px_ief"])
        with _lock:
            if self.lab._c.execute("SELECT day FROM t90_plan WHERE day=?", (p["day"],)).fetchone():
                return False
            self.lab._c.execute("INSERT INTO t90_plan VALUES(?,?,?,?,?,?,?,?,NULL)", (p["day"], p["w"], p["px_spy"], p["px_ief"],
                                json.dumps(d["legs"]), int(d["flat"]), d["why"], self.now().isoformat()))
        return True

    def pending(self):
        r = self.lab._c.execute("SELECT * FROM t90_plan WHERE executed IS NULL ORDER BY day LIMIT 1").fetchone()
        return dict(r) if r else None

    def open_legs(self):
        return self.lab.positions(LEDGER, "OPEN")

    def close_all(self, reason="rebalance"):
        """Close every open leg at a fresh quote. Returns (closed, still_open_reasons). Exits are never dropped: a leg with no
        quote now stays open and is retried on the next tick."""
        closed, wait = 0, []
        for p in self.open_legs():
            q = self.quote_fn(p["asset"])
            r, why = self.lab.close(p["id"], q, reason) if q else (None, "no quote")
            if why:
                wait.append(f"{p['asset']}: {why}")
            else:
                closed += 1
        return closed, wait

    def open_plan(self, plan, signal_t):
        """Open the legs of `plan` (signal_t = open time + latency). Returns (opened, missed_reasons)."""
        legs, opened, missed = json.loads(plan["legs"]), 0, []
        for lg in legs:
            q = self.quote_fn(lg["sym"])
            pid, why = (None, "no quote") if not q else self.lab.open(
                f"{LEDGER}:{plan['day']}:{lg['sym']}", LEDGER, lg["sym"], lg["direction"], lg["qty"], q, signal_t,
                cost_model="shares", note=f"w={plan['w']:.4f} signal {plan['day']}")
            if pid or (why and "never opens twice" in why):
                opened += 1
            else:
                missed.append(f"{lg['sym']}: {why}")
        return opened, missed

    def mark_executed(self, day, status):
        self.lab._c.execute("UPDATE t90_plan SET executed=? WHERE day=? AND executed IS NULL", (status, day))

    def summary(self):
        """Pair-sessions: both legs closed. PAPER numbers only."""
        cl = self.lab.positions(LEDGER, "CLOSED")
        by = {}
        for p in cl:
            by.setdefault(p["id"].split(":")[1], []).append(p["realized"])
        pairs = [sum(v) for v in by.values() if len(v) == 2]
        plans = [dict(r) for r in self.lab._c.execute("SELECT day, flat, executed FROM t90_plan")]
        wins = [x for x in pairs if x > 0]
        return {"label": LABEL, "version": VERSION, "pair_sessions": len(pairs), "needed": NEEDED,
                "net": round(sum(pairs), 2), "win_rate": round(100 * len(wins) / len(pairs), 1) if pairs else None,
                "expectancy": round(sum(pairs) / len(pairs), 3) if pairs else None,
                "flat_days": sum(1 for p in plans if p["flat"]), "plans": len(plans),
                "missed": sum(1 for p in plans if (p["executed"] or "").startswith("MISSED")),
                "open_legs": [{"sym": p["asset"], "dir": p["direction"], "qty": p["qty"], "entry": p["entry_px"]} for p in self.open_legs()]}


# ------------------------------------------------------------------------------------------------ live wiring
def enabled():
    import retire
    return bool(retire.cfg().get("t90_pension", False)) and not retire.is_retired(LEDGER)


def _utc_iso(ts):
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


def _next_session(d):
    from core_spy import next_session
    return next_session(d)


def make_plan(ledger):
    """After the close: daily bars -> plan for today (idempotent)."""
    import broker
    spy, e1 = broker.daily_bars("SPY", START_DAY)
    ief, e2 = broker.daily_bars("IEF", START_DAY)
    if spy is None or ief is None:
        return f"no daily bars ({e1 or e2})"
    p = plan_from_daily(spy, ief, _next_session)
    if not p["ok"]:
        return p["why"]
    if p["day"] != core.now_et().date().isoformat():
        return f"daily bars end {p['day']}, not today yet"
    return "planned" if ledger.save_plan(p) else "already planned"


def step(ledger, now_et=None):
    """One scheduler tick (safe to call any number of times; every action is idempotent)."""
    import killfile
    from core_spy import prev_session
    t = now_et or core.now_et()
    hm, today = t.strftime("%H:%M"), t.date()
    if not core_is_session(today):
        return "not a session"
    killed = killfile.PATH.exists()
    if killed:                                              # the KILL file: close what's open, plan and open nothing
        if ledger.open_legs():
            closed, wait = ledger.close_all("kill file")
            return "kill file: " + ("waiting to close: " + "; ".join(wait) if wait else "closed")
        return "kill file present"
    if hm >= PLAN_FROM:
        _state["last_step"] = make_plan(ledger)
    if not (OPEN <= hm < CLOSE_BY):
        return "idle"
    pend = ledger.pending()
    if not pend or pend["day"] >= today.isoformat():
        return "nothing to do"
    closed, wait = ledger.close_all("rebalance")            # old legs first; exits are never dropped
    if wait:
        return "waiting to close: " + "; ".join(wait)
    if pend["day"] != prev_session(today).isoformat():      # the desk missed a whole session: never trade a stale plan
        ledger.mark_executed(pend["day"], "MISSED: stale plan (not last session's signal)")
        return "stale plan skipped"
    if hm > FILL_UNTIL:
        ledger.mark_executed(pend["day"], "MISSED: no fill by " + FILL_UNTIL)
        return "missed"
    sig = datetime.combine(today, datetime.strptime(OPEN, "%H:%M").time(), tzinfo=core.ET) + timedelta(seconds=_latency())
    if json.loads(pend["legs"]) == []:
        ledger.mark_executed(pend["day"], "FLAT")
        return "flat"
    opened, missed = ledger.open_plan(pend, sig.astimezone(timezone.utc))
    if not missed:
        ledger.mark_executed(pend["day"], "OPENED")
        return "opened"
    return "retry: " + "; ".join(missed)


def core_is_session(d):
    from core_spy import is_session
    return is_session(d)


def _latency():
    try:
        import v4common as C
        return C.latency_s()
    except Exception:
        return 1.0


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
    th = threading.Thread(target=_run, daemon=True, name="t90_pension")
    _state["thread"] = th
    th.start()
    return True


def status():
    th = _state["thread"]
    return {"version": VERSION, "running": bool(th and th.is_alive()), "last_step": _state["last_step"], "last_error": _state["last_error"],
            "label": LABEL, **(Ledger(quote_fn=_quote).summary() if DB.exists() else {})}
