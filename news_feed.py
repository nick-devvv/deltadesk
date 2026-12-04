"""news_feed.py - the desk's own live news feed (Nick, 2026-12-04: "the news tab isnt updating").

Until now the News page only showed what Chart's 20-minute news routine POSTed to /api/news. That routine posts to
127.0.0.1:8765 on Chart's computer, which stopped running a desk at the server move (2026-11-13), so the page went quiet.
This module pulls headlines itself, every minute, from Alpaca's news API (Benzinga wire; the desk's paper key, market
data only, via broker._req, which refuses anything but the paper and data hosts). Chart's routine can still post too.

Each headline gets an impact label in code (no AI):
  high   - macro words (Fed, FOMC, CPI, payrolls, tariffs ...) or an index ETF (SPY, QQQ, IWM, DIA) is tagged
  medium - a ticker the desk watches is tagged (the 4 rules' ETFs, the watchlist, the mega caps)
  low    - everything else (shown under "All" only)
alerts.add_news() stores it, drops re-worded repeats, and raises a desk alert for high/medium (phone only if "news" is
in config/v4.json phone_alert_kinds, which it isn't today). It never trades.
Switch off with NEWSFEED_OFF=1.
"""
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import core

VERSION = "newsfeed-1"
EVERY_S = 60            # weekdays 04:00-20:00 ET
QUIET_S = 600           # nights and weekends
INDEX = {"SPY", "QQQ", "IWM", "DIA"}
MEGA = {"AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "GOOG", "META", "TSLA", "AVGO", "AMD", "NFLX", "PLTR", "MU"}
RULE_ETFS = {"SSO", "SGOV", "XLF", "XLE", "XLV", "EEM", "GLD", "TLT"}   # core_sso + etf10_rsi2 (index ETFs are in INDEX)
MACRO = re.compile(r"\b(fed|fomc|powell|warsh|rate (cut|hike)s?|interest rates?|cpi|pce|inflation|payrolls?|jobs report|"
                   r"unemployment|gdp|recession|tariffs?|treasur(y|ies)|yields?|ecb|boj|opec|shutdown|debt ceiling)\b", re.I)
_state = {"thread": None, "stop": False, "last_poll": None, "last_ok": None, "last_error": None, "added": 0,
          "since": None, "polls": 0}


def watched():
    """Tickers that make a headline 'medium': mega caps, the 4 rules' ETFs and the watchlist."""
    s = set(MEGA) | RULE_ETFS
    try:
        import watchlist
        s |= set(watchlist.tickers())
    except Exception:
        pass
    return s


def classify(headline, symbols, watch=None):
    syms = {str(x).upper() for x in (symbols or [])}
    if MACRO.search(headline or "") or syms & INDEX:
        return "high"
    if syms & (watch if watch is not None else watched()):
        return "medium"
    return "low"


def to_item(n, watch=None):
    """One Alpaca news row -> the dict alerts.add_news() takes."""
    syms = [str(x).upper() for x in (n.get("symbols") or [])]
    at = ""
    try:
        at = datetime.fromisoformat(str(n.get("created_at", "")).replace("Z", "+00:00")).astimezone(core.ET).strftime("%H:%M")
    except ValueError:
        pass
    src = str(n.get("source") or "alpaca").strip()
    return {"headline": str(n.get("headline", "")).strip(), "source": src.capitalize() + " via Alpaca", "url": n.get("url") or "",
            "tickers": " ".join(syms[:8]), "impact": classify(n.get("headline", ""), syms, watch), "direction": "unclear",
            "why": re.sub(r"\s+", " ", str(n.get("summary") or "")).strip()[:300], "time": at}


def fetch(since_iso=None, limit=50):
    """Newest headlines from Alpaca, oldest first. Returns (rows, error)."""
    import broker
    if not broker.configured():
        return [], "no Alpaca keys"
    qs = {"limit": str(limit), "sort": "desc", "include_content": "false", "exclude_contentless": "true"}
    if since_iso:
        qs["start"] = since_iso
    d, err = broker._req("GET", broker.DATA, "/v1beta1/news?" + urllib.parse.urlencode(qs))
    if err or not isinstance(d, dict):
        return [], err or "bad response"
    return list(reversed(d.get("news") or [])), None


def poll(fetcher=fetch, add=None):
    """One poll: fetch since the last seen headline, store, update status. Returns how many were added."""
    import alerts
    add = add or alerts.add_news
    _state["last_poll"] = core.now_et().isoformat(timespec="seconds")
    _state["polls"] += 1
    rows, err = fetcher(_state["since"])
    if err:
        _state["last_error"] = err
        return 0
    w = watched()
    items = [to_item(n, w) for n in rows if n.get("headline")]
    added = 0
    for i in range(0, len(items), 20):            # add_news takes at most 20 per call
        added += len(add(items[i:i + 20]) or [])
    if rows:
        newest = max(str(n.get("created_at", "")) for n in rows)
        if newest:
            _state["since"] = newest
    _state.update(last_ok=_state["last_poll"], last_error=None, added=_state["added"] + added)
    return added


def _interval(t=None):
    t = t or core.now_et()
    return EVERY_S if t.weekday() < 5 and 4 <= t.hour < 20 else QUIET_S


def _run():
    if not _state["since"]:                       # first start: the last 12 hours, so the page isn't empty
        _state["since"] = (datetime.now(timezone.utc) - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    while not _state["stop"]:
        try:
            poll()
        except Exception as e:                    # never let the feed die
            _state["last_error"] = f"{type(e).__name__}: {e}"
        time.sleep(_interval())


def start():
    if _state["thread"] and _state["thread"].is_alive():
        return True
    if os.environ.get("NEWSFEED_OFF"):
        return False
    import broker
    if not broker.configured():
        _state["last_error"] = "no Alpaca keys"
        return False
    _state["stop"] = False
    th = threading.Thread(target=_run, daemon=True, name="newsfeed")
    _state["thread"] = th
    th.start()
    return True


def status():
    th = _state["thread"]
    return {"version": VERSION, "running": bool(th and th.is_alive()), "source": "Alpaca news (Benzinga)",
            "every_s": _interval(), **{k: _state[k] for k in ("last_poll", "last_ok", "last_error", "added", "polls")}}
