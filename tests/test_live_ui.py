"""The Live page and Review section (mockup v4, approved 2026-12-04) are in index.html, nothing old was removed, and the new
panels carry no MACD/EMA (desk verdicts come only from tested rules). Static checks on the page source."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HTML = (ROOT / "index.html").read_text()
OLD_VIEWS = ["rules", "today", "trade", "news", "scan", "markets", "paper", "journal", "review", "research", "learning"]


def block(start, end):
    a = HTML.index(start)
    return HTML[a:HTML.index(end, a)]


def test_every_old_page_is_still_reachable_and_unused_ones_sit_under_more():
    nav = block('<nav aria-label="Views">', "</nav>")
    for v in OLD_VIEWS + ["live", "home", "kalshi"]:
        assert f'data-v="{v}"' in nav, v
        assert f'id="v-{v}"' in HTML, v
    primary, more = nav.split('<details class="navmore"')
    for v in ("home", "live", "rules", "review", "research", "kalshi", "journal"):
        assert f'data-v="{v}"' in primary
    for v in ("today", "trade", "news", "markets", "scan", "learning", "paper"):
        assert f'data-v="{v}"' in more, v
    assert re.search(r"const VIEWS = \[[^\]]*\"live\"", HTML) and 'v = VIEWS.includes(v) ? v : "home"' in HTML


def test_live_page_has_every_v4_panel():
    live = block('<section class="view" id="v-live"', "</section>")
    for needle in ("lvWl", "lvScan", "lvRules", "lvTape", "lvChart", "lvLadder", "lvPl", "lvPlan", "lvEq", "lvPos", "lvNews", "lvAlerts", "lvChatForm", "lvToday"):
        assert f'id="{needle}"' in live, needle
    assert "Time &amp; sales" in live and "Options ladder" in live and "Intraday P/L" in live
    ladder_js = block("function renderLadder", "function renderPl")
    assert "Strike" in ladder_js and ladder_js.index("r.call") < ladder_js.index("r.strike") < ladder_js.index("r.put")    # calls | strike | puts on one row


def test_no_macd_or_ema_in_the_live_page_review_section_or_their_code():
    live_html = block('<section class="view" id="v-live"', "</section>")
    review_html = block('<div class="rv2" id="rv2">', "</div>\n    </section>") if '<div class="rv2" id="rv2">' in HTML else ""
    js = block("/* ---------- Live page (mockup v4)", "/* ---------- rules ---------- */")
    js = "\n".join(l for l in js.splitlines() if "const BAD" not in l)               # the filter itself names the words it blocks
    for name, text in (("live html", live_html), ("review html", review_html), ("live+review js", js)):
        assert not re.search(r"macd|\bema\b|ema ?\d", text, re.I), name


def test_live_chart_drops_the_indicator_series_and_chat_filters_untested_indicators():
    assert "plain:true" in HTML and "o.plain" in HTML and "e9 = e21 = hist = mac = sig = NOOP" in HTML
    assert "o.plain ? \"\" : `<span class=\"e9\">EMA 9" in HTML                       # legend: no EMA text on the Live chart
    assert re.search(r"const BAD = /\\b\(MACD\|EMA", HTML) and "BAD.test(txt)" in HTML    # chat: untested-indicator answers are not shown
    assert "bands:() => Live.bandData()" in HTML                                      # the noise band comes from the traded rule's data


def test_review_section_extends_the_old_page_without_removing_it():
    rv = block('<section class="view page" id="v-review"', "</section>")
    for needle in ('id="rvReal"', 'id="rvPaper"', 'id="rvLessons"', 'id="rv2Score"', 'id="rv2Journal"', 'id="rv2Labels"'):
        assert needle in rv, needle
    assert "review:() => { loadReview(); Review2.load(); }" in HTML


def test_new_endpoints_are_read_only_routes_in_v4api():
    src = (ROOT / "v4api.py").read_text()
    for p in ("/api/v4/live", "/api/v4/ladder", "/api/v4/tape", "/api/v4/review"):
        assert f'path == "{p}"' in src
    assert '"/api/v4/review/note"' in src
    for f in ("live_view.py", "review_labels.py"):
        s = (ROOT / f).read_text()
        for bad in ("place_order", "/v2/orders", "submit(", "schwab.place"):
            assert bad not in s, (f, bad)
