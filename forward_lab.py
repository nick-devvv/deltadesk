"""forward_lab.py - one generic PAPER ledger for forward tests of new ideas (master brief item 6, 2026-12-04).

Meant for the Tier B ideas (Kalshi favorite-longshot, crypto listings, news reaction, AI-analyst calls, shares). It
places no orders anywhere and talks to no broker: it only RECORDS simulated fills, in its own SQLite file
(journal/forward_lab.db, never git, never the desk's desk.db), and exports CSV. Every number is PAPER (simulated fills).

Rules the code enforces:
  * Fills come ONLY from a quote snapshot {bid, ask, t} passed in by the caller. Buy at the ask, sell at the bid, then
    the asset's cost model on top. Nothing is priced from a later bar.
  * No look-ahead: the quote must be taken at or after the signal time, must not be dated in the future, and must be no
    older than max_age_s when it is used. Anything else is refused with a reason, never filled.
  * Restart safe and idempotent: a position id is inserted once (a retry or restart can't open it twice); a close
    re-reads the row inside the transaction (can't close twice); an open position is still there after a restart.
  * Cost models (per side): "shares" = $0.005/share half-spread already in the quote + 0.15 bp (T32); "crypto" = 0.25%
    of notional (Alpaca crypto fee); "kalshi_taker" = ceil(7% x C x P x (1-P)) to the cent; "kalshi_maker" = 1.75% of
    the same product; "flat_bps" = a caller-given bps. Binary contracts (kind "binary") settle at 1.00 or 0.00.
"""
import csv
import math
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DB_DEFAULT = HERE / "journal" / "forward_lab.db"
MAX_AGE_S = 15.0
_lock = threading.RLock()

SCHEMA = """CREATE TABLE IF NOT EXISTS fl_positions(id TEXT PRIMARY KEY, ledger TEXT, asset TEXT, kind TEXT, direction TEXT,
  qty REAL, cost_model TEXT, cost_arg REAL, signal_t TEXT, entry_t TEXT, quote_t TEXT, entry_px REAL, entry_fee REAL,
  exit_t TEXT, exit_quote_t TEXT, exit_px REAL, exit_fee REAL, exit_reason TEXT, status TEXT, realized REAL, note TEXT)"""
COLS = ["id", "ledger", "asset", "kind", "direction", "qty", "cost_model", "signal_t", "entry_t", "quote_t", "entry_px",
        "entry_fee", "exit_t", "exit_quote_t", "exit_px", "exit_fee", "exit_reason", "status", "realized", "note"]


def _t(s):
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def fee(model, px, qty, arg=None):
    """One side's fee in dollars for qty units at price px."""
    if model == "shares":
        return round(qty * px * 0.15 / 10000, 4)
    if model == "crypto":
        return round(qty * px * 0.0025, 4)
    if model == "kalshi_taker":
        return math.ceil(round(0.07 * qty * px * (1 - px) * 100, 6)) / 100
    if model == "kalshi_maker":
        return math.ceil(round(0.0175 * qty * px * (1 - px) * 100, 6)) / 100
    if model == "flat_bps":
        return round(qty * px * float(arg or 0) / 10000, 4)
    raise ValueError(f"unknown cost model {model}")


class Lab:
    def __init__(self, path=None, now=None, max_age_s=MAX_AGE_S):
        self.path = Path(path) if path else DB_DEFAULT
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.max_age_s = max_age_s
        self._c = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._c.row_factory = sqlite3.Row
        self._c.execute(SCHEMA)

    def _check_quote(self, q, signal_t):
        """Returns (quote_dt, None) or (None, why)."""
        try:
            qt = _t(q["t"])
            bid, ask = float(q["bid"]), float(q["ask"])
        except (KeyError, TypeError, ValueError):
            return None, "quote needs bid, ask and t"
        if not (0 < bid <= ask):
            return None, "bad quote (need 0 < bid <= ask)"
        now = self.now()
        if qt > now:
            return None, "quote is dated in the future"
        if (now - qt).total_seconds() > self.max_age_s:
            return None, f"quote is older than {self.max_age_s:g}s"
        if signal_t is not None and qt < _t(signal_t):
            return None, "quote was taken before the signal (look-ahead guard)"
        return qt, None

    def open(self, pid, ledger, asset, direction, qty, quote, signal_t, cost_model="shares", cost_arg=None, kind="spot", note=""):
        """Open a paper position at the quote. direction 'long' buys at the ask; 'short' sells at the bid.
        Returns (id, None) or (None, why)."""
        if direction not in ("long", "short") or qty <= 0:
            return None, "direction must be long/short and qty > 0"
        if kind == "binary" and direction == "short":
            return None, "binary contracts: buy the NO side instead of shorting"
        qt, why = self._check_quote(quote, signal_t)
        if why:
            return None, why
        px = float(quote["ask"] if direction == "long" else quote["bid"])
        if kind == "binary" and not (0 < px < 1):
            return None, "binary price must be between 0 and 1"
        f = fee(cost_model, px, qty, cost_arg)
        with _lock:
            if self._c.execute("SELECT id FROM fl_positions WHERE id=?", (pid,)).fetchone():
                return None, f"already opened as {pid} (a retry never opens twice)"
            self._c.execute("INSERT INTO fl_positions(id,ledger,asset,kind,direction,qty,cost_model,cost_arg,signal_t,entry_t,"
                            "quote_t,entry_px,entry_fee,status,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (pid, ledger, asset, kind, direction, qty, cost_model, cost_arg, str(signal_t), self.now().isoformat(),
                             qt.isoformat(), px, f, "OPEN", note))
        return pid, None

    def _finish(self, p, px, quote_dt, reason, exit_fee):
        sign = 1 if p["direction"] == "long" else -1
        realized = round(sign * (px - p["entry_px"]) * p["qty"] - p["entry_fee"] - exit_fee, 4)
        self._c.execute("UPDATE fl_positions SET status='CLOSED', exit_t=?, exit_quote_t=?, exit_px=?, exit_fee=?, exit_reason=?, "
                        "realized=? WHERE id=? AND status='OPEN'", (self.now().isoformat(), quote_dt, px, exit_fee, reason, realized, p["id"]))
        return realized

    def close(self, pid, quote, reason="exit"):
        """Close at the quote (long sells at the bid, short buys at the ask). Returns (realized, None) or (None, why)."""
        with _lock:
            p = self._c.execute("SELECT * FROM fl_positions WHERE id=?", (pid,)).fetchone()
            if not p or p["status"] != "OPEN":
                return None, "not open"
            qt, why = self._check_quote(quote, p["entry_t"])
            if why:
                return None, why
            px = float(quote["bid"] if p["direction"] == "long" else quote["ask"])
            return self._finish(p, px, qt.isoformat(), reason, fee(p["cost_model"], px, p["qty"], p["cost_arg"])), None

    def settle(self, pid, outcome_yes, reason="settled"):
        """Binary contract settles at 1.00 (yes) or 0.00 (no). No exit fee (Kalshi charges none at settlement)."""
        with _lock:
            p = self._c.execute("SELECT * FROM fl_positions WHERE id=?", (pid,)).fetchone()
            if not p or p["status"] != "OPEN" or p["kind"] != "binary":
                return None, "not an open binary position"
            return self._finish(p, 1.0 if outcome_yes else 0.0, None, reason, 0.0), None

    def positions(self, ledger=None, status=None):
        sql, a = "SELECT * FROM fl_positions WHERE 1=1", []
        for col, v in (("ledger", ledger), ("status", status)):
            if v is not None:
                sql += f" AND {col}=?"
                a.append(v)
        return [dict(r) for r in self._c.execute(sql + " ORDER BY entry_t", a)]

    def summary(self, ledger=None):
        cl = [p for p in self.positions(ledger, "CLOSED")]
        pl = [p["realized"] for p in cl]
        wins = [x for x in pl if x > 0]
        losses = [x for x in pl if x <= 0]
        return {"label": "PAPER (simulated fills)", "closed": len(cl), "open": len(self.positions(ledger, "OPEN")),
                "net": round(sum(pl), 2), "win_rate": round(100 * len(wins) / len(pl), 1) if pl else None,
                "expectancy": round(sum(pl) / len(pl), 4) if pl else None,
                "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None}

    def export_csv(self, path, ledger=None):
        rows = self.positions(ledger)
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        return len(rows)
