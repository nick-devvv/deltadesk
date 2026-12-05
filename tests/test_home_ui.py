"""Mockup v5 pages in a real headless browser against a small fake desk: Home, Kalshi, the Research tests box and the Learning M1 box
render real rows, show honest empty states, never sideways-scroll on a phone, and add no order control."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

LEDGER = """| # | Date | Book | Variant | Trades | Exp after costs | PF 95% CI | Verdict |
|---|---|---|---|---|---|---|---|
| 199 | 2026-12-04 | SPY/IEF daily | T90 front-running 60/40 rebalancers, result | research 2002-2021 | +0.015%/day | 1.2 | research PASS 4/4; **sealed PASS 3/3: CANDIDATE FOR PAPER**; trials = 118 |
| 201 | 2026-12-04 | Kalshi | T91 Kalshi favorites as MAKER, result | 2,630 bets | -4.4%/bet | 0.7 | **FAIL** 2026-12-04; trials = 119 |
| 203 | 2026-12-04 | Kalshi | T92 maker NO on mention markets | research | - | - | PREREG; trials = 120 |
"""


def _serve(routes, want_empty):
    import test_v4_ui_page as U
    base_routes = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            p = urlparse(self.path).path
            if p in ("/", "/index.html"):
                return self._send(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
            if p == "/vendor/lwc.js":
                return self._send(200, (ROOT / "vendor" / "lightweight-charts-5.2.1.js").read_bytes(), "application/javascript")
            if p in routes:
                return self._send(200, json.dumps(routes[p]).encode(), "application/json")
            return self._send(404, b'{"error": "not in the fake desk"}', "application/json")

        def do_POST(self):
            return self._send(200, b"{}", "application/json")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _routes(tmp_path, monkeypatch, with_files):
    import home_view
    import store
    import test_v4_ui_page as U
    monkeypatch.setattr(store, "DB", tmp_path / "d.db")
    monkeypatch.setattr(store, "_conn", None)
    if with_files:
        (tmp_path / "l.md").write_text(LEDGER)
        (tmp_path / "crew").mkdir()
        (tmp_path / "crew" / "desk.status").write_text("working [at=1]: building v5\n")
        (tmp_path / "k" / "fills").mkdir(parents=True)
        (tmp_path / "k" / "fills" / "d.csv").write_text("ts_et,strategy,ticker,side,price,count,close_et,mark_5m,mark_1h,result\n"
                                                        '"2026-12-04 18:35:08",weather,KXHIGHTBOS-26DEC05-B64.5,no,0.94,2.0,"2026-12-06 01:00:00",0.915,,\n')
        (tmp_path / "m1.md").write_text("**Verdict: M1 does not help.** x\n\n| etf10_rsi2 (T6) | First | Corrected |\n|---|---|---|\n| Trades | 1,535 | 1,761 |\n\nPlain read: CI includes 0.\n")
        for k, v in (("DESK_LEDGER_MD", "l.md"), ("DESK_CREW_DIR", "crew"), ("DESK_KALSHI_DIR", "k"), ("DESK_M1_VERDICT", "m1.md")):
            monkeypatch.setenv(k, str(tmp_path / v))
    else:
        for k in ("DESK_LEDGER_MD", "DESK_CREW_DIR", "DESK_KALSHI_DIR", "DESK_M1_VERDICT"):
            monkeypatch.setenv(k, str(tmp_path / "none"))
    import v4api
    routes = json.loads(json.dumps(U._fake_world(tmp_path), default=str))
    for path in ("home", "research-tests", "kalshi", "m1", "t95"):
        routes[f"/api/v4/{path}"] = json.loads(json.dumps(v4api.get(f"/api/v4/{path}", {}), default=str))
    return routes


@pytest.mark.parametrize("with_files", [True, False])
def test_v5_pages_render_real_rows_or_honest_empty_states(tmp_path, monkeypatch, with_files):
    sync = pytest.importorskip("playwright.sync_api")
    routes = _routes(tmp_path, monkeypatch, with_files)
    srv = _serve(routes, not with_files)
    base = f"http://127.0.0.1:{srv.server_address[1]}/"
    errors = []
    try:
        with sync.sync_playwright() as p:
            try:
                br = p.chromium.launch()
            except Exception as e:
                pytest.skip(f"no headless browser: {type(e).__name__}")
            ctx = br.new_context(viewport={"width": 360, "height": 780})
            ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base) else r.abort())
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(base)                                                      # Home is the landing page
            assert pg.locator("#v-home").is_visible() and not pg.locator("#v-live").is_visible()
            pg.wait_for_function("() => !document.querySelector('#hmCrew').innerText.includes('Loading')", timeout=15000)
            crew, kal = pg.inner_text("#hmCrew"), pg.inner_text("#hmKalshi")
            if with_files:
                assert "building v5" in crew and "KXHIGHTBOS-26DEC05-B64.5" in kal
            else:
                assert "not on this server" in crew and "not on this server" in kal
            pg.goto(base + "#kalshi")
            pg.wait_for_function("() => !document.querySelector('#kaTests').innerText.includes('Loading')", timeout=15000)
            kt = pg.inner_text("#kaTests")
            assert ("T92" in kt and "PRE-REGISTERED" in kt) if with_files else "not on this machine" in kt
            pg.goto(base + "#research")
            pg.wait_for_function("() => !document.querySelector('#rtBody').innerText.includes('Loading')", timeout=15000)
            rt = pg.inner_text("#rtBody")
            if with_files:
                assert "CANDIDATE" in rt and "FAIL" in rt and "-4.4%/bet" in rt
                pg.click("#rtFilter button[data-w='FAIL']")
                assert "CANDIDATE FOR PAPER" not in pg.inner_text("#rtBody") and "T91" in pg.inner_text("#rtBody")
            else:
                assert "not on this server" in rt
            pg.wait_for_function("() => !document.querySelector('#t95Body').innerText.includes('Loading')", timeout=15000)
            t95 = pg.inner_text("#t95Body")
            assert "Candidate, paper" in t95 and "No rebalance yet" in t95 and "switched off" in t95          # honest empty state until the first rebalance
            assert "CANDIDATE, PAPER" in pg.inner_text("#t95Box")
            pg.goto(base + "#learning")
            pg.wait_for_function("() => !document.querySelector('#m1Body').innerText.includes('Loading')", timeout=15000)
            m1 = pg.inner_text("#m1Body")
            assert ("M1 does not help" in m1 and "1,761" in m1) if with_files else "not on this server" in m1
            assert "Labeled forward paper trades" in m1
            for v in ("home", "kalshi", "research", "learning"):
                pg.goto(base + "#" + v)
                pg.wait_for_timeout(600)
                assert pg.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 0, v
                assert not pg.locator(f"#v-{v} button:has-text('Buy'), #v-{v} button:has-text('Sell'), #v-{v} button:has-text('Order')").count(), v
            ctx.close()
            br.close()
    finally:
        srv.shutdown()
    assert not errors, errors
