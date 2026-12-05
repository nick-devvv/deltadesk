"""broker.py - Alpaca PAPER only + market data. Refuses anything that is not the paper endpoint.

Safety: exact endpoint allowlist, paper key prefix, AND the account number must be a paper account (PA...).
No Robinhood code exists anywhere in this project.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

PAPER = "https://paper-api.alpaca.markets"
DATA = "https://data.alpaca.markets"
ALLOWED = {PAPER, DATA}
_acct_ok = {"checked": 0, "ok": False, "why": "not checked"}


def _keys():
    return os.environ.get("ALPACA_KEY", ""), os.environ.get("ALPACA_SECRET", "")


def configured():
    k, s = _keys()
    return bool(k and s)


def _req(method, base, path, body=None, timeout=12):
    if base not in ALLOWED:
        raise RuntimeError("REFUSED: non-paper endpoint")
    k, s = _keys()
    if not k or not s:
        return None, "Alpaca keys not set"
    if not k.startswith("PK"):
        return None, "REFUSED: not a paper key"
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"APCA-API-KEY-ID": k, "APCA-API-SECRET-KEY": s,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
            return (json.loads(raw) if raw else {}), None
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}: {e.read().decode()[:200]}"
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def paper_account_ok(force=False):
    """Verify this really is a paper account before any order. Cached 10 minutes."""
    if not force and time.time() - _acct_ok["checked"] < 600:
        return _acct_ok["ok"], _acct_ok["why"]
    a, err = _req("GET", PAPER, "/v2/account")
    ok = bool(a) and str(a.get("account_number", "")).startswith("PA")
    _acct_ok.update(checked=time.time(), ok=ok,
                    why="paper account verified" if ok else (err or "account is not a paper (PA...) account"))
    return ok, _acct_ok["why"]


# ---------------- market data ----------------
def stock_last(ticker):
    j, err = _req("GET", DATA, f"/v2/stocks/{ticker}/trades/latest?feed=iex")
    t = (j or {}).get("trade") or {}
    return ({"price": t.get("p"), "ts": t.get("t"), "feed": "IEX (one exchange)"} if t.get("p") else None), err


def snapshots(tickers):
    """Last trade + today's and yesterday's daily bars for many tickers in ONE call (IEX, free with paper keys)."""
    syms = ",".join(tickers)
    j, err = _req("GET", DATA, f"/v2/stocks/snapshots?symbols={urllib.parse.quote(syms)}&feed=iex")
    if not j:
        return {}, err or "no snapshot data"
    out = {}
    for t, v in j.items():
        if not isinstance(v, dict):
            continue
        last = (v.get("latestTrade") or {}).get("p") or (v.get("dailyBar") or {}).get("c")
        prev = (v.get("prevDailyBar") or {}).get("c")
        out[t] = {"last": last, "prev": prev, "ts": (v.get("latestTrade") or {}).get("t")}
    return out, None


def bars_multi(tickers, start_iso, timeframe="15Min"):
    """Intraday bars for many tickers in one call: {ticker: [close, ...]} (IEX)."""
    q = urllib.parse.urlencode({"symbols": ",".join(tickers), "timeframe": timeframe, "start": start_iso,
                                "feed": "iex", "limit": 10000})
    j, err = _req("GET", DATA, f"/v2/stocks/bars?{q}")
    if not j:
        return {}, err
    return {t: [b["c"] for b in bs] for t, bs in (j.get("bars") or {}).items()}, None


def daily_bars(ticker, start="2016-01-01"):
    """Daily bars, split and dividend adjusted (adjustment=all), consolidated (sip: free for data older than 15 minutes).
    Returns (frame indexed by date with Open/High/Low/Close/Volume, error). Used by t90_pension.py after the close and wrds_lab/t95_picks.py."""
    import pandas as pd
    q = urllib.parse.urlencode({"timeframe": "1Day", "start": start, "adjustment": "all", "feed": "sip", "limit": 10000, "sort": "asc"})
    j, err = _req("GET", DATA, f"/v2/stocks/{urllib.parse.quote(ticker.upper())}/bars?{q}")
    rows = (j or {}).get("bars") or []
    if not rows:
        return None, err or "no bars"
    idx = pd.DatetimeIndex(pd.to_datetime([b["t"] for b in rows], utc=True).tz_convert("America/New_York").tz_localize(None).normalize())
    return pd.DataFrame({"Open": [b["o"] for b in rows], "Close": [b["c"] for b in rows], "High": [b["h"] for b in rows],
                         "Low": [b["l"] for b in rows], "Volume": [b.get("v", 0) for b in rows]}, index=idx), None


def quote_latest(ticker):
    """Latest NBBO-ish quote from Alpaca IEX (one exchange, free): {bid, ask, t} or None."""
    j, err = _req("GET", DATA, f"/v2/stocks/{urllib.parse.quote(ticker.upper())}/quotes/latest?feed=iex")
    qt = (j or {}).get("quote") or {}
    if not qt.get("bp") or not qt.get("ap"):
        return None
    return {"bid": float(qt["bp"]), "ask": float(qt["ap"]), "t": qt.get("t"), "src": "Alpaca IEX (one exchange)"}


def recent_trades(ticker, n=24):
    """Most recent prints, newest first: ([{t, p, s}], err). Alpaca IEX is ONE exchange, free with paper keys."""
    import datetime as dt
    start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=4)).strftime("%Y-%m-%dT00:00:00Z")
    q = urllib.parse.urlencode({"start": start, "limit": int(n), "feed": "iex", "sort": "desc"})
    j, err = _req("GET", DATA, f"/v2/stocks/{urllib.parse.quote(ticker.upper())}/trades?{q}")
    rows = [{"t": x.get("t"), "p": float(x["p"]), "s": int(x.get("s") or 0)} for x in ((j or {}).get("trades") or []) if x.get("p")]
    return (rows, None) if rows else (None, err or "no prints")


def option_quote(symbol):
    j, err = _req("GET", DATA, f"/v1beta1/options/quotes/latest?symbols={symbol}&feed=indicative")
    qd = ((j or {}).get("quotes") or {}).get(symbol)
    if not qd:
        return None, err or "no quote"
    return {"bid": float(qd.get("bp") or 0), "ask": float(qd.get("ap") or 0), "ts": qd.get("t"),
            "feed": "indicative"}, None


def chain(ticker, side, expiry, through=None):
    """Snapshots for one side: [{symbol, strike, exp, bid, ask, ts, delta, iv, last, prev, volume}] (delta may be None).
    expiry alone = that day only; with through = every expiry from expiry to through (for "nearest expiry")."""
    typ = "call" if side.upper().startswith("C") else "put"
    out, token = [], None
    when = f"&expiration_date_gte={expiry}&expiration_date_lte={through}" if through else f"&expiration_date={expiry}"
    for _ in range(5):
        path = (f"/v1beta1/options/snapshots/{ticker}?feed=indicative&type={typ}{when}&limit=1000"
                + (f"&page_token={urllib.parse.quote(token)}" if token else ""))
        j, err = _req("GET", DATA, path)
        if not j:
            return out, err
        for sym, s in (j.get("snapshots") or {}).items():
            qd, g = s.get("latestQuote") or {}, s.get("greeks") or {}
            lt, db, pb = s.get("latestTrade") or {}, s.get("dailyBar") or {}, s.get("prevDailyBar") or {}
            out.append({"symbol": sym, "strike": int(sym[-8:]) / 1000, "bid": float(qd.get("bp") or 0),
                        "ask": float(qd.get("ap") or 0), "ts": qd.get("t"),
                        "exp": f"20{sym[-15:-13]}-{sym[-13:-11]}-{sym[-11:-9]}",
                        "delta": g.get("delta"), "iv": s.get("impliedVolatility"),
                        "last": lt.get("p"), "prev": pb.get("c"), "volume": db.get("v")})
        token = j.get("next_page_token")
        if not token:
            break
    return out, None


# ---------------- paper orders ----------------
def submit(symbol, qty, side, client_id):
    """DISABLED (v3.3). Paper trades are simulated inside the desk (paper.py); no order of any kind is sent to any
    broker, paper or real. Kept as a stub so old imports fail safe instead of reaching an order endpoint."""
    return None, "REFUSED: the desk sends no orders to any broker; paper fills are simulated internally"


def order_by_client(client_id):
    return _req("GET", PAPER, f"/v2/orders:by_client_order_id?client_order_id={urllib.parse.quote(client_id)}")


def open_positions():
    return _req("GET", PAPER, "/v2/positions")
