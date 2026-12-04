"""live_view.py - data for the Live page (mockup v4, approved by Nick 2026-12-04). READ ONLY: no order path.

Code computes, AI explains: every number on the Live page comes from here or from an existing desk endpoint. Where a source
has no data the field is None and the page shows an honest empty state (never made-up numbers).

  band_points   noise-band upper/lower at each half-hour check, from the nbs_spy_ls prep (kv nbs:prep:DAY) and today's open
  triggers      the checks where the nbs_spy_ls rule acted (from its v4 decisions), plus the real fill
  ladder        calls | strike | puts on one row, from engine.option_chain (the desk's own chain, Schwab when connected)
  tape          recent prints (Alpaca IEX, ONE exchange, labeled) with the tick rule for up/down (no bid/ask side is claimed)
  pl_curve      intraday paper P/L: steps at each close today plus the open marks now (no tick history is stored)
  equity        paper account equity = the strategy paper accounts (v4report.tracking) plus today's open marks
Not here on purpose: MACD, EMA or any indicator that is not part of a tested rule.
"""
from datetime import timedelta

import pandas as pd

import core
import store

VERSION = "2026-12-04.live-1"
RULE_LEDGER = "nbs_spy_ls"
CHECKS = [f"{10 + (30 * k) // 60:02d}:{(30 * k) % 60:02d}" for k in range(12)]      # same as nb_shares.CHECKS


# ------------------------------------------------------------------------------------------------ noise band
def band_points(prep, open_, day):
    """[{check, t, upper, lower, sigma}] for every check, or (None, why). upper = max(open, prior close) x (1+sigma),
    lower = min(open, prior close) x (1-sigma): the same formula as nb_shares.band (the traded rule)."""
    if not prep:
        return None, "the rule's prep for today is not ready yet (it needs 10 full sessions of history and the prior close)"
    if open_ is None:
        return None, "today's 09:30 open has not been recorded yet"
    pc = float(prep["prev_close_adj"])
    hi, lo = max(float(open_), pc), min(float(open_), pc)
    out = []
    for c in CHECKS:
        s = (prep.get("sigma") or {}).get(c)
        if s is None:
            continue
        out.append({"check": c, "t": pd.Timestamp(f"{day} {c}", tz=core.ET).isoformat(), "upper": round(hi * (1 + s), 4),
                    "lower": round(lo * (1 - s), 4), "sigma": round(float(s), 6)})
    return out, None


def triggers(decisions, positions):
    """Checks where the rule acted (a non-empty `actions`) and the real paper fills of the ledger today."""
    out = []
    for d in sorted(decisions, key=lambda x: x.get("ts") or ""):
        data = d.get("data") or {}
        if d.get("kind") == "check" and data.get("actions"):
            out.append({"t": d["ts"], "check": (d.get("id") or "")[-5:], "actions": data["actions"],
                        "price": data.get("price"), "upper": data.get("upper"), "lower": data.get("lower"), "decision": d.get("decision")})
    fills = [{"t": p.get("entry_t"), "px": p.get("entry_px"), "side": p.get("side"), "qty": p.get("qty"),
              "exit_t": p.get("exit_t"), "exit_px": p.get("exit_px")} for p in positions if p.get("entry_px")]
    return out, fills


# ------------------------------------------------------------------------------------------------ ladder
def merge_ladder(calls, puts, spot=None):
    """One row per strike: {strike, call: {...}|None, put: {...}|None, atm}. Rows are the engine's rows, unchanged."""
    by = {}
    for side, rows in (("call", calls or []), ("put", puts or [])):
        for r in rows:
            by.setdefault(float(r["strike"]), {"strike": float(r["strike"]), "call": None, "put": None})[side] = r
    rows = [by[k] for k in sorted(by)]
    atm = min(rows, key=lambda r: abs(r["strike"] - spot))["strike"] if rows and spot else None
    for r in rows:
        r["atm"] = r["strike"] == atm
    return rows


def ladder(ticker="SPY", exp=None, n=7):
    import engine
    c = engine.option_chain(ticker, "C", exp, n)
    p = engine.option_chain(ticker, "P", c.get("exp") or exp, n)
    err = c.get("error") or p.get("error")
    rows = merge_ladder(c.get("rows"), p.get("rows"), c.get("spot"))
    return {"ticker": ticker, "exp": c.get("exp"), "dte": c.get("dte"), "spot": c.get("spot"), "feed": c.get("feed"),
            "executable": c.get("executable"), "rows": rows, "error": None if rows else (err or "no option data"),
            "fetched": c.get("fetched")}


# ------------------------------------------------------------------------------------------------ time and sales
def classify_ticks(trades):
    """trades newest first: [{t, p, s}]. Adds `dir` by the tick rule (up / down / same as the print before it, in time order).
    This is NOT bid/ask side: the free feed has no quote at each print."""
    chron = list(reversed(trades))
    last_dir, prev = "flat", None
    out = []
    for x in chron:
        if prev is not None:
            last_dir = "up" if x["p"] > prev else "down" if x["p"] < prev else last_dir
        out.append(dict(x, dir=last_dir if prev is not None else "flat"))
        prev = x["p"]
    return list(reversed(out))


def tape(ticker="SPY", n=24):
    import broker
    if not broker.configured():
        return {"rows": [], "why": "Alpaca paper keys are not set on this machine", "source": None}
    rows, err = broker.recent_trades(ticker, n)
    if not rows:
        return {"rows": [], "why": err or "no prints returned (market closed or no data)", "source": "Alpaca IEX (one exchange)"}
    return {"rows": classify_ticks(rows), "why": None, "source": "Alpaca IEX (one exchange, not the whole tape)",
            "note": "up/down is the tick rule against the previous print, not bid or ask"}


# ------------------------------------------------------------------------------------------------ P/L curve and equity
def pl_curve(positions, day, now_iso=None):
    """Intraday paper P/L for `day` from v4 positions: a step at each close (realized) and the open marks now.
    Returns {"points": [{t, pl}], "realized", "open", "total"}; points is [] when nothing happened today."""
    pts, run = [], 0.0
    closed = sorted([p for p in positions if p.get("status") == "CLOSED" and str(p.get("exit_t") or "")[:10] == day],
                    key=lambda p: p["exit_t"])
    for p in closed:
        run += float(p.get("realized") or 0)
        pts.append({"t": p["exit_t"], "pl": round(run, 2)})
    marks = [float((p.get("plan") or {}).get("mtm")) for p in positions if p.get("status") == "OPEN" and (p.get("plan") or {}).get("mtm") is not None]
    open_pl = round(sum(marks), 2) if marks else None
    total = round(run + (open_pl or 0.0), 2)
    if open_pl is not None and now_iso:
        pts.append({"t": now_iso, "pl": total})
    return {"points": pts, "realized": round(run, 2), "open": open_pl, "total": total if (pts or open_pl is not None) else None}


START_USD = 3000.0                       # Nick's account size (CLAUDE.md: the desk sizes for a $3k account); config/v4.json "live_equity_start_usd" overrides
RULE_LEDGERS = ("nbs_spy_ls", "etf10_rsi2", "pead_t21_tp", "core_sso", "noise")


def equity(tracking, start_usd=START_USD, ledgers=RULE_LEDGERS):
    """Paper equity = the starting account + net P/L of the 4 rules and the noise reference since the tracking start + their open marks.
    One $3k paper account as if the rules shared it. None when none of those ledgers has a row."""
    rows = [r for r in ((tracking or {}).get("ledgers") or []) if r.get("ledger") in ledgers]
    if not rows:
        return None
    net = round(sum(float(r.get("net") or 0) for r in rows), 2)
    open_pl = round(sum(float(r.get("open_mark") or 0) for r in rows), 2)
    today = round(sum(float(r.get("today") or 0) for r in rows), 2)
    return {"equity": round(float(start_usd) + net + open_pl, 2), "start": float(start_usd), "net": net, "open_pl": open_pl, "today": today,
            "accounts": len(rows), "since": (tracking or {}).get("start"),
            "note": f"${start_usd:,.0f} paper account + net P/L of the 4 rules and the noise reference since {(tracking or {}).get('start')}, "
                    "plus open marks (simulated fills, never real money)"}


# ------------------------------------------------------------------------------------------------ schedule
def schedule(day):
    """Today's plan panel: the traded rule's own check times and flat time, and today's scheduled releases (config/events.json)."""
    import json
    import nb_shares
    try:
        ev = json.loads(core.EVENTS_FILE.read_text())
        evs = ev.get("events") or [] if ev.get("date") == day else []
    except (OSError, ValueError):
        evs = []
    return {"rule": RULE_LEDGER, "first_check": nb_shares.CHECKS[0], "last_check": nb_shares.CHECKS[-1], "flat": nb_shares.FLAT, "events": evs}


# ------------------------------------------------------------------------------------------------ the page payload
def build(day=None):
    import v4report
    import v4store as S
    day = day or core.now_et().date().isoformat()
    now_iso = core.now_et().isoformat(timespec="seconds")
    out = {"version": VERSION, "day": day, "now": now_iso, "label": "PAPER (simulated fills); chart bands are the traded rule's numbers"}
    prep, open_ = store.kv_get(f"nbs:prep:{day}"), store.kv_get(f"nbs:open:{day}")
    pts, why = band_points(prep, open_, day)
    decs = S.decisions(day=day, ledger=RULE_LEDGER, kind="check", limit=200)
    pos = S.positions(ledger=RULE_LEDGER, day=day)
    trig, fills = triggers(decs, pos)
    out["bands"] = {"points": pts or [], "why": why, "open": open_, "prev_close_adj": (prep or {}).get("prev_close_adj"),
                    "triggers": trig, "fills": fills}
    out["schedule"] = schedule(day)
    allp = S.positions(day=day)
    out["pl"] = pl_curve(allp, day, now_iso)
    try:
        import retire
        out["equity"] = equity(v4report.tracking(), float((retire.cfg() or {}).get("live_equity_start_usd") or START_USD))
    except Exception as e:
        out["equity"] = None
        out["equity_why"] = f"{type(e).__name__}"
    return out
