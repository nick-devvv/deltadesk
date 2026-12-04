# DeltaDesk v4 report

Release `2026-11-02.v4`. Built 2026-10-31 for the forward paper month that starts **Mon 2026-11-02 09:30 ET**.

**What v4 is.** The desk now paper-trades a new lineup, each strategy in its own ledger, grouped in four books. Everything opens and closes in the same session. Nothing in v4 can place a real order: `broker.py` is untouched and paper-only, Schwab `/trader` paths are still refused, and the only new network code reads market data (`schwab.chain_all`, `/marketdata/v1/chains`; `tools/pull_alpaca.py`, `data.alpaca.markets` only).

Status words:
- **TESTED**: code plus automated tests, run here with fake market data.
- **NOT LIVE-VERIFIED**: it hasn't run through a real session on Chart's computer yet. That is true of every v4 ledger until Monday.

## 1. What changed, stage by stage

| Stage | What | Where | Status |
|---|---|---|---|
| 0 | Baseline recorded (227 passed, 1 skipped; frozen-file hashes). Day-trading scope written into the strategy plan. | `docs/manifests/BASELINE_v3.5_pre_v4.json`, `docs/STRATEGY_PLAN.md` | done |
| 1 | Retired (no new entries; code, history and open-trade management kept): `paper`, `research`, `exit31`, `gated`, `orbx_*`, `news_mom`, `inplay`, `board`, `earn_post`, `earn_pre`, all `lab_*`, `spec_*`. Kronos needs a config flag (off). The lab engine, matched-random scorer and router stay. | `retire.py`, `config/v4.json`, guards in `paper.py`, `lab.py`, `scanner.py`, `autopilot.py`, `news_momentum.py`, `orb_retest.py`, `engine.py`, `server.py` | TESTED |
| 1b | **`old` kept active** (Nick's change request): a legacy forward test, not from a published source, opening trades exactly as before. | `config/v4.json`, `tests/test_v4_old_regression.py` | TESTED |
| 2 | Index ledgers `noise_v2`, `noise_trend`; paper credit spreads `orb_credit`, `ic_20d` (SPY, QQQ; XSP when Schwab lists it). | `noise_variants.py`, `noise_v2.py`, `noise_trend.py`, `v4spreads.py`, `orb_credit.py`, `ic_20d.py`, `v4index.py` | TESTED |
| 3 | Stock ledgers in shares `sip_orb5`, `sip_orb5_x`, `sip_orb15`, `earn_day`, each with an options shadow `<name>_opt`. | `sip_orb.py`, `config/qualifying_options.json` | TESTED |
| 4 | `news_drift` event logger (no trading). | `news_drift.py`, `GET /api/v4/news_drift` | TESTED |
| 5 | Option-chain logger every 60 s. | `chain_logger.py`, `schwab.chain_all`, `data/chains/` (gitignored) | TESTED |
| 6 | Shared v4 risk layer and the v4 kill switch. | `v4risk.py`, `POST /api/v4/kill` | TESTED |
| 7 | Research page rebuilt around the v4 lineup; retired ledgers in a collapsed archive. | `v4report.py`, `v4api.py`, `index.html` | TESTED (script parses; rendered in a headless browser with demo data) |
| 8 | Read-only Alpaca history loader. | `tools/pull_alpaca.py` | TESTED with fakes; NOT run against Alpaca |

The v4 ledgers live in their own tables (`v4_positions`, `v4_fills`, `v4_decisions`) in the same `journal/desk.db`. So no v3 loop (the engine's position manager, the lab) can ever pick up or misroute a v4 position. The Paper page's kill switch reaches v4 positions only through the v4 risk layer's own kill.

## 2. The lineup

All rules were frozen before any result. Each module's docstring holds the exact rules, and `docs/research/STRATEGY_REGISTRY.md` has the pre-registration table. Pass/fail is `docs/STRATEGY_PLAN.md` section 5.

**Index book** (SPY, QQQ; 1 contract):
- `noise`: the reference ledger. It is unchanged, and a regression test proves it (section 4).
- `noise_v2`: `noise`'s entries. It exits only at a half-hour close through max/min(band, VWAP). A −50% disaster stop on the bid replaces the 20% premium line. All out 15:25.
- `noise_trend`: `noise`'s entries and exits, taken only when at least 2 of the KNOWN trend-day conditions are true:
  - VIX above its 20-day median (Schwab `$VIX`);
  - 09:30–10:00 volume at least 1.5× its 14-day average;
  - |09:30–10:00 return| above its 14-day average;
  - an FOMC, CPI or jobs day.

  An unknown condition never counts either way. The score is recorded at every check.
- `old`: the frozen 2026-10-28.3 rules, a legacy forward test (not from a published source) until **2026-11-16, when Nick retired it** ("why is the old rules even being traded"). History stays in the retired archive.
- Fills use the noise ledger's own execution model, so `noise_v2` and `noise_trend` differ from `noise` only in their rule. Each fill also needs a quote dated after the check (retried for 5 minutes).

**Premium book** (SPY, QQQ, plus XSP when listed; 1 spread):
- `orb_credit`: the 09:30–10:30 range, skipped when under 0.2% of the open.
  - The first finished 1-minute close beyond the range, finishing by 12:00, triggers a $2 credit spread on the other side, with the short strike at or beyond the opposite edge.
  - Exit 15:25. No stop.
- `ic_20d`: at 10:00, sells the strikes nearest 20 delta with $2 wings. It closes when the close debit reaches 2× the credit (checked on live quotes every engine tick); otherwise it exits at 15:25. It skips FOMC days.
- Pricing comes only from fresh quotes:
  - open credit = short legs at the bid − long legs at the ask;
  - close debit = short legs at the ask − long legs at the bid;
  - $0.65 per contract per side.

  Every leg must be quoted after the signal. Max loss is recorded at entry.

**Stocks book** (shares, $100 risk per trade, options shadow beside each):
- `sip_orb5`: the published rules.
  - Universe: price > $5, 14-day average volume ≥ 1M, ATR14 > $0.50.
  - RV = opening 5-minute volume ÷ its 14-session average; the top 20 with RV ≥ 1.
  - Trade the first candle's direction (doji = no trade) with a stop-entry at its high or low.
  - Stop = 10% of ATR14 from the fill. Entries until 15:15 (the desk's last entry). Flat at 15:55 (12:55 on early-close days).
- `sip_orb5_x`: RV ≥ 5×, ATR ≥ $2, entry on a finished 1-minute close at the next quote, results bucketed by stop size in cents.
- `sip_orb15`: the 15-minute candle.
- Share fills: buy at the ask + $0.01, sell at the bid − $0.01. A stop-entry never fills better than its level, and a stop touched between quotes fills at min(stop, bid) − $0.01.
- Options shadow: names on `config/qualifying_options.json` only, ITM |delta| 0.6–0.8, 0–7 DTE, spread ≤ 10% of mid, never through a known earnings date. Bought at the ask and sold at the bid when the share trade exits, $0.65/contract/side. When no contract qualifies, the reason is recorded.

**Catalyst book:**
- `earn_day`: `sip_orb5_x` on the first session after an SEC 8-K Item 2.02 release (or a confirmed date and timing).
- `news_drift`: the event study. It records every verified catalyst: its time, the 5-minute RV after it, the first post-news bar's direction, the half spread at entry, and the +15/30/60/120-minute moves after the close. It never trades.

**Risk layer** (`v4risk.py`, hard-coded in code, not config):
- one open position per symbol per ledger;
- open-position caps: desk 50, per book (index 4 / premium 6 / stocks 40 / catalyst 8), 4 per symbol;
- a same-direction cap per book;
- a per-book daily paper loss limit (realized + open marks: index $600, premium $800, stocks $2,000, catalyst $800) that stops new entries only;
- an FOMC blackout for `orb_credit` and `ic_20d`;
- the v4 kill switch (`POST /api/v4/kill`, also a button on the Research page), which closes every v4 paper position and turns v4 entries off.
- The Paper page's **Pause** and **Kill switch** (and the "pause paper" / "kill switch" chat commands) now cover the v4 ledgers too. "Resume paper" turns v4 entries back on. The Main paper card is labeled retired.

Exits are never blocked by any of these. The options shadows are exempt from the caps, so the shares-vs-options comparison stays unbiased, but the kill switch closes them too. Every block is recorded with its reason. The limits are circuit breakers, sized to rarely bind on a normal day, because each ledger is its own experiment.

## 3. Tests and file hashes

- **Tests: 328 passed, 1 skipped** (`python3 -m pytest -q tests/`, pandas 3.0.5). The baseline was 227 passed, 1 skipped. The skip is the optional TA-Lib parity check.
- New suites:
  - `test_v4_noise_regression.py` and `test_v4_old_regression.py` (golden days generated from the pre-v4 code);
  - `test_v4_retire.py`, `test_v4_index.py`, `test_v4_stocks.py`, `test_v4_news.py`, `test_v4_chains.py`, `test_v4_risk.py`, `test_v4_report.py`, `test_v4_alpaca.py`.
- Each strategy has tests for its rules and edge cases, no look-ahead (future bars rewritten, earlier decisions identical), and restart safety (a restart never enters twice).
- How the legacy suites run: they run with retirement switched off (`tests/conftest.py`), to prove the retired code still works. The v4 suites run with the production `config/v4.json`.

Frozen files, unchanged from the baseline (sha256):

| File | sha256 |
|---|---|
| `strategy.py` | `15de7de7938d37a7e722f6f099fc286485fdad9a8db81ff0e42aac70807a0fae` |
| `exits.py` | `d1f191b73d46ca8f34466a85c1db9f51ed23280a6e961d126af835c98916c42f` |
| `optionmath.py` | `6d7a6c8c3d80a652b7f6f87f008a5a5c313ff20b906bf4837d382d9947d8bede` |
| `noiseband.py` | `e55a190e090ae15955fb9f9672b0e5423f44b4e7e2e9f2d2b31d6db352743c8f` |
| `config/policy.json` | `4cf8b1b9631e47258a603fb36681c4f2190e3a6a1972e3cd4e34baceb2e8784c` |

## 4. Noise and `old` stay byte-identical

- Each regression test replays a fixture day through `engine.tick()` once per minute, with the production config (retirements on, v4 ledgers running).
- It compares every check, fill, exit, order and idea with a golden file generated from the v3.5 code before any v4 change:
  - `tests/fixtures/noise_golden_v35.json`: 4 noise trades (calls, then a NOISE STOP at 11:30; puts, then ALL OUT 15:25);
  - `tests/fixtures/old_golden_v35.json`: 4 old-rules trades.
- Both pass.

## 5. Tested here vs not live-verified

Tested here with fakes: every rule, fill, exit, cap, restart path and API above.

Not live-verified (first real check is Monday):
- whether Schwab returns chains for `$XSP` and `$SPX`, and 1-minute bars for `$XSP`/`$SPX`. If the XSP chain is missing, the desk logs "not available" once a day and skips XSP; bars fall back to `$SPX/10`;
- the `$VIX` quote and its daily history (if missing, the VIX condition stays unknown);
- the one-request chain fetch (`contractType=ALL` with the underlying price): parsed from the documented response shape, tested against a fake;
- the rate budget under real load. The v4 stock worker uses at most 25 bar requests a minute plus batched quotes. The chain logger runs in the research class (≤70% of the budget, waits first). Two v3 call-heavy paths were cut: the retired in-play pulls (about 20 calls/min) and the `old` shadow's per-tick SPY/QQQ chains (about 48 calls/min; now fetched only when its scan reads them, same decisions, proven by its golden day). Entry retries re-quote their chosen contracts instead of re-fetching chains;
- the stocks-in-play ranking at 09:35:20 (about 60 one-minute requests, roughly a minute) and the movers endpoint for `$COMPX`;
- `tools/pull_alpaca.py` against the real Alpaca API (the cloud workspace can't reach it).

## 6. Known limits

- **CLAUDE.md Scope** was updated in the release commit (Nick asked for day trading in general on 2026-10-31). The text:
  > **Scope: day trading in general.** Everything opens and closes the same session. Core: 0DTE SPY/QQQ options. Any liquid US stock or ETF may be day-traded in shares, or in options of any expiry that are opened and closed the same session. No futures. Nothing held overnight.

  The same scope is already in `docs/STRATEGY_PLAN.md`. The v4 code stays inside CLAUDE.md's current scope.
- **Universe.** The stock ledgers use the scanner's 125 names plus Schwab's top movers, not every US stock as in the paper. Exact RV is measured on the top 60 by volume so far (pre-market volume included) plus any earnings names. Names without 14 sessions of opening-volume history are skipped and counted.
- **Qualifying-options list.** It is the Q3 2026 list from the plan. The current quarter is Q4 2026: verify the list against Cboe/Nasdaq/MIAX and replace `config/qualifying_options.json`. Penny-program names are not listed.
- **FOMC fallback.** The 2026 FOMC dates in `config/v4.json` come from the Fed's calendar as I know it: verify them. Without `config/events.json` for the day (written by the 9 AM routine), CPI and jobs days are unknown. No FOMC day falls in Nov 2–Dec 2.
- **Shares.** Short sales ignore borrow and the short-sale rule. Size is $100 of risk, with notional capped at $50,000. Stops act on quotes polled every 5 s plus finished-bar touches.
- **Spreads.** SPY/QQQ are American-style; assignment risk isn't modeled (exit 15:25). XSP's opening range comes from `$XSP` bars, or from `$SPX/10` (labeled).
- **Desk down at the close.** If the desk is down at the close, a v4 share position is closed at the next valid quote, labeled OVERNIGHT. An expired option is marked VOID (excluded from results, listed for review).
- **Risk blocks are final.** A signal blocked by the risk layer is not retried later, so a binding cap removes that trade from the ledger's sample. The page shows the count per ledger ("risk blocks"). `noise` and `old` keep their own v3 rules and are outside the v4 caps.
- **Matched random entries.** For share trades they are scored after 16:10 on one yardstick: next-bar-open entry, the same stop distance and flat time, $0.02/share. There are no random controls for the option and spread ledgers yet.
- **Chain log size.** About 130k rows a day (15 MB raw, about 3 MB gzipped). Caps: 400k rows a day, 4 GB folder. When a cap is hit, logging stops for the day and says so.
- **Header layout.** At 1440 px, the header's "Open Legend" link still overflows when the session label is long. This predates v4; the Research page itself fits from 390 px up, with tables scrolling inside their cards.

## 7. Files

- **New:**
  - code: `retire.py`, `v4common.py`, `v4store.py`, `v4exec.py`, `v4risk.py`, `v4index.py`, `v4spreads.py`, `noise_variants.py`, `noise_v2.py`, `noise_trend.py`, `orb_credit.py`, `ic_20d.py`, `sip_orb.py`, `news_drift.py`, `chain_logger.py`, `v4report.py`, `v4api.py`, `tools/pull_alpaca.py`;
  - config: `config/v4.json`, `config/qualifying_options.json`;
  - tests: `tests/test_v4_*.py`, `tests/fixtures/*_golden_v35.json`;
  - docs: `docs/V4_REPORT.md`, `docs/manifests/BASELINE_v3.5_pre_v4.json`.
- **Changed:**
  - `engine.py`: v4 hooks; retired-ledger guards; the kill switch covers v4.
  - `paper.py`, `policy_old.py` (an inactive guard), `lab.py`, `scanner.py`, `autopilot.py`, `news_momentum.py`, `orb_retest.py`: retirement guards. The scanner also drops its per-name pulls while in-play is retired.
  - `server.py`: `/api/v4*` routed to `v4api.py`; the v4 workers start with the desk; Kronos needs the config flag.
  - `schwab.py` (`chain_all`, market data only), `marketdata.py`, `health.py` (worker heartbeats), `commands.py` (resume covers v4), `release.py` (`2026-11-02.v4`).
  - `index.html` (Research page, Paper-page labels), `tests/conftest.py`, `.gitignore` (`data/`).
  - docs: `docs/STRATEGY_PLAN.md`, `docs/research/STRATEGY_REGISTRY.md`.
- **Not changed:** the frozen files above, `broker.py`, `CLAUDE.md`.

**Alpaca history (Chart's computer, after the close).** These are read-only. Each pull resumes where it stopped, so a cut-off run can simply be repeated:

```
cd ~/desk && python3 tools/pull_alpaca.py stocks --symbols SPY,QQQ --from 2016-01-01 --to 2026-10-30
python3 tools/pull_alpaca.py gaps --symbols SPY,QQQ --from 2016-01-01 --to 2026-10-30
python3 tools/pull_alpaca.py options --underlying SPY,QQQ --from 2024-02-01 --to 2026-10-30 --trades
```

## 8. Update the desk (after 4:15 PM ET, or this weekend)

Message for Chart:

```
Update the desk: run ~/desk/deploy/update.sh and show me the whole output.
```

`update.sh` runs the full test suite on the new version in a separate folder first and refuses to switch if anything fails. It backs up `journal/desk.db`, restarts, and checks `/healthz`. Files that live only on Chart's computer are never touched.

## 9. Monday checklist (Chart runs these on its computer; the token stays in the variable and is never printed)

```
K=$(cat ~/desk/DESK_TOKEN.txt); B=http://127.0.0.1:8765      # if the token lives elsewhere (e.g. the DESK_TOKEN variable), use that
curl -s $B/readyz
curl -s "$B/api/health?k=$K" | python3 -m json.tool | grep -A3 -E '"(engine|v4stocks|chains)"'
curl -s "$B/api/v4/risk?k=$K" | python3 -m json.tool | head -30          # v4_enabled true, limits, FOMC flag
curl -s "$B/api/v4/decisions?k=$K&kind=data" | python3 -m json.tool | head -20  # 08:30+: stock baselines; 10:00+: XSP available or not
curl -s "$B/api/v4/decisions?k=$K&kind=rank" | python3 -m json.tool | head -40  # after 09:36: sip_orb5 / sip_orb5_x / earn_day ranking
curl -s "$B/api/v4/decisions?k=$K&ledger=noise_trend" | python3 -m json.tool | head -40   # after 10:00: the trend score
curl -s "$B/api/v4/decisions?k=$K&ledger=ic_20d" | python3 -m json.tool | head    # after 10:00: ORDER or the reason
curl -s "$B/api/v4/positions?k=$K&status=OPEN" | python3 -m json.tool | head -60
curl -s "$B/api/v4/chains?k=$K" | python3 -m json.tool                  # rows_today rising every minute
ls -la ~/desk/data/chains/
curl -s "$B/api/v4?k=$K" | python3 -m json.tool | head -80               # after the close: the lineup with today's trades
```

What to send Nick:
- whether each line above shows the expected state;
- every `last_error` from `/api/health`, and `index_engine.last_error` / `stocks_worker.last_error` from `/api/v4`;
- whether `$XSP` was available (the `kind=data` line) and whether the VIX condition was known (in the `noise_trend` checks: `filter.inputs.vix`).

Every number is a paper result (simulated fills on live quotes), not real money.

## 10. Sprint paper ledgers: update on Chart (added 2026-11-02)

**What's new.** Three PAPER (simulated fills) ledgers in a new `sprint` book. Each one is a forward test of an in-sample sprint backtest. None is promoted.
- `fb_or` = setups_v2-012: failed-break calls at the opening-range lows.
- `otm_put` = otm_v1-011: far out-of-the-money 10:30 puts on calm up days.
- `otm_bounce` = otm_v1-042: far out-of-the-money 11:00 calls on stressed down days. **WATCH-ONLY** (44 backtest trades from one episode).
- `otm_h` (added later on 2026-11-02, `sprint_paper` paper2) = rule H: otm_v1-040 taken only when `f_rvol` >= 1.06 (busy days). Out-of-sample tested, locked-period exam not run, not promoted. Sprint book caps 6 -> 8.

Rules, backtest numbers, the parity method and the deviations (SPY + QQQ only, Schwab quotes, VIXY from Schwab) are in `docs/STRATEGY_PLAN.md` section 7.
- Code: `sprint_paper.py`, wired through `v4index.py`, `v4risk.py` (an isolated `sprint` book), `v4report.py`, `v4api.py` (`GET /api/v4/sprint`), `index.html`, `config/v4.json` (`sprint_paper` switches) and `release.py`.
- Tests: `tests/test_sprint_paper.py`.
- Unchanged: the frozen files (`strategy.py`, `exits.py`, `optionmath.py`, `config/policy.json`), every Chart-only file, and every existing ledger. The sprint book is isolated, so its positions never count toward another ledger's caps.
- The ledgers reuse the `sprint/` package, which is tracked in git, so `update.sh` brings it along.

**Update.** Once the branch `desk/sprint-paper` is merged into `main`, Nick sends Chart this after 4:15 PM ET:

```
Update the desk: run ~/desk/deploy/update.sh and show me the whole output.
```

**First-session checks** (Chart, after the close; the token stays in the variable):

```
K=$(cat ~/desk/DESK_TOKEN.txt); B=http://127.0.0.1:8765
curl -s "$B/api/v4/sprint?k=$K" | python3 -m json.tool | head -80          # 4 ledgers, enabled, rules (run ids), no last_error
curl -s "$B/api/v4/decisions?k=$K&ledger=otm_put" | python3 -m json.tool | head -40    # 10:30: ORDER or FILTERED with the reason
curl -s "$B/api/v4/decisions?k=$K&ledger=otm_bounce" | python3 -m json.tool | head -40 # 11:00: same
curl -s "$B/api/v4/decisions?k=$K&ledger=otm_h" | python3 -m json.tool | head -40      # 11:00: ORDER, or FILTERED with f_rvol
curl -s "$B/api/v4/decisions?k=$K&ledger=fb_or" | python3 -m json.tool | head -40      # each failed break, and the DAY summary
curl -s "$B/api/v4/positions?k=$K&ledger=fb_or" | python3 -m json.tool | head -40
```

What to send Nick:
- whether VIXY was known: check the `otm_*` decisions for reasons like "no VIXY bars" or "VIXY percentile unknown";
- every `last_error`;
- the count of ORDER, MISSED and SKIP decisions.

Every number is PAPER (simulated fills), not real money.

## 11. Fresh-start view (added 2026-10-31)

Nick asked for a clean way to judge the strategies without one ever-growing total. The Research page now opens with **Fresh start**: each active strategy scored as its own paper account from a start date. The default is **Monday, Nov 2 2026, $10,000 per strategy**. It shows trades, P/L, % return, account now, today's P/L, max drawdown, profit factor and open trades, plus an "All strategies" total.
- Settings: `config/v4.json` `"tracking": {"start": "2026-11-02", "account_usd": 10000}`. Changing them changes only the view, never the trades or the journal.
- API: `GET /api/v4/tracking?start=YYYY-MM-DD&account=N` for a one-off view.
- Every number is PAPER (simulated fills on live quotes), closed trades only. Under 30 trades is not evidence.
- The desk sends no orders to Alpaca. Its paper trades live in the desk's own journal, so resetting the Alpaca paper account changes nothing here (and Alpaca's reset makes new API keys).

## 12. UI refresh (added 2026-11-01)

Nick asked for a clean page that still shows everything from before. Only `index.html` changed (plus a new test file and these notes). No API change, no new script or library, and no order button: the page still sends no orders anywhere.

**What moved where**
- **New landing page: Today** (first link, and what opens when the link has no `#page`). From the top:
  1. **Alerts**, only when something needs a look: engine errors or stale ticks, Schwab login, delayed prices, v4 kill switch or blocked entries, a book at 50% or 100% of its daily paper loss limit, sprint rule errors, risk blocks, decision errors, health reasons, and any panel that failed to load.
  2. **Eight tiles**: desk P/L today and since the fresh start (PAPER), open positions (strategies, yours, v3), v4 decisions today, errors and blocks, engine and data health, your P/L today (LIVE, as you logged it), and the session.
  3. **Session checklist**, worked out from the desk's own data: live data, engine ticking, v4 entries allowed, loss limits, no errors, 0DTE options flat by 15:25, everything flat by 15:55, trades reviewed, end-of-day journal. Only the items that need doing stay in view.
  4. **Fresh start** per book, with the full per-strategy table one tap away.
  5. **Books and ledgers**: one compact card per ledger (P/L since the fresh start, trades, win rate, per trade, today, profit factor, max drawdown, open). Tap **Details** for average win and loss, the 95% range, vs random, SPY vs QQQ, the options shadow and, for the four sprint ledgers (fb_or, otm_put, otm_bounce, otm_h), the source backtest run with its own label (BACKTEST in-sample or out-of-sample, MODELED spread). Each book shows its daily loss limit as a bar, and its **Full table** (the old Research table) sits under it.
  6. **Open positions** (yours, v4 paper, v3 table) and the SPY/QQQ plan line; **Decisions today** with counts and the latest 60; **Switches and risk** (the v4 kill switch, the paper switch, each sprint ledger's switch, FOMC, retired ledgers, the hard-coded limits); **Health** (engine, data, readiness, Chart, background workers); **News drift**; the **retired ledgers archive**, still collapsed.
- **The Research page is now part of Today.** Old `#lab` links open Today at the books.
- **Paper** is now called **v3 Paper** (the retired v3 main ledger, its pause and kill switch).
- Every section says what its numbers are: **PAPER** (simulated fills), **BACKTEST**, **MODELED** or **LIVE** (your own trades).
- **Light and dark mode** follow the phone; the sun/moon button switches and remembers it on that device. The charts and the globe switch too.
- **Numbers**: one format everywhere (+$1,234.56, −$12.30, +0.11%), with the sign always in the text, so colour is never the only signal.
- Phone layout checked at 360 and 390 px with no sideways scroll; desktop at 1280 px.

**Ideas taken from OpenTraderWorld** (G-OTW/OpenTraderWorld, FSL-1.1-MIT; ideas only, no code): its session checklists inspired the computed Session checklist, and the daily-loss warning is built from the v4 risk layer's own numbers. Intended-vs-filled price gaps were left out: paper fills are simulated from the quote, so the gap would only restate the cost model.

**Tests**: `tests/test_v4_ui_page.py` checks every endpoint, panel id, label and switch from before, no order control, no new external script, light/dark tokens and number signs. Where Playwright is installed, it also renders Today at 360 px in light and dark against a small fake desk. Elsewhere that one test is skipped.

**Update the desk**: the usual line, nothing else.
```
Update the desk: run ~/desk/deploy/update.sh and show me the whole output.
```

## 13. ETF swing ledger: update on Chart (added 2026-11-10)

**What's new.** One PAPER (simulated fills) ledger, `etf10_rsi2`, in a new isolated `swing` book. It buys ETF shares at the open after an RSI(2) pullback signal and **holds overnight** until the open after a close above the 5-day average (rules and evidence: `docs/STRATEGY_PLAN.md` section 8). Nick approved the overnight hold on 2026-11-10. Not promoted.
- Code: `etf10_rsi2.py` (its own worker thread `v4swing`, started by `server.py`), `v4risk.py` risk4 (the `swing` book and the multi-day daily stop), `v4report.py` (the swing book row with the backtest numbers), `v4api.py` (`GET /api/v4/swing`), `index.html`, `health.py`, `release.py` (release `2026-11-10.v4-swing`), `config/v4.json` (`etf10_rsi2` switch, on).
- Tests: `tests/test_etf10_rsi2.py` (rules, RSI parity with the backtest, fills at the open, slots, no look-ahead, restart, risk isolation, the daily stop across sessions, kill switch, switch, no overnight sweep). The book lists in `tests/test_v4_report.py` and `tests/test_sprint_paper.py` now include `swing`.
- Unchanged: the frozen files (`strategy.py`, `exits.py`, `optionmath.py`, `config/policy.json`), every Chart-only file, every existing ledger's rules. The `swing` book is isolated: its positions never count toward another ledger's caps, and other books' positions never count toward it. No day ledger's overnight sweep can touch it (each sweep only reads its own ledgers).

**Update.** Once the pull request is merged into `main`, Nick sends Chart this after 4:15 PM ET:

```
Update the desk: run ~/desk/deploy/update.sh and show me the whole output.
```

**First-session checks** (Chart, after 09:45 ET on the next trading day; the token stays in the variable):

```
K=$(cat ~/desk/DESK_TOKEN.txt); B=http://127.0.0.1:8765
curl -s "$B/api/v4/swing?k=$K" | python3 -m json.tool | head -80                          # plan: asof = previous session, entries, exits, no last_error
curl -s "$B/api/v4/decisions?k=$K&ledger=etf10_rsi2" | python3 -m json.tool | head -60     # 10 checks (SIGNAL / NO SIGNAL / HOLDING) and any ORDER / MISSED
curl -s "$B/api/v4/positions?k=$K&ledger=etf10_rsi2" | python3 -m json.tool | head -40
```

What to send Nick: the plan's `asof` date (must be the previous session), every `last_error`, and each ORDER / MISSED / NO SLOT / BLOCKED-RISK with its reason. Every number is PAPER (simulated fills), not real money.

## 14. SPY noise band shares ledgers: update on Chart (added 2026-11-10)

**What's new.** Two PAPER (simulated fills) intraday ledgers, `nbs_spy_ls` and `nbs_spy_long`, in a new isolated `trend` book. They are the forward test of T12 (`docs/STRATEGY_PLAN.md` section 9).
- **Code:**
  - `nb_shares.py`: own worker thread `v4trend`, started by `server.py`.
  - `scanner.py`: `m1` and `dividend` fetchers.
  - `schwab.py`: `dividend()`, market data only.
  - `v4risk.py` risk5, `v4report.py`, `v4api.py` (`GET /api/v4/trend`), `index.html`, `health.py`.
  - `release.py`: release `2026-11-11.v4-trend`.
  - `config/v4.json`: the `nb_shares` switch, on.
- **Tests:** `tests/test_nb_shares.py`. The book lists in three existing tests now include `trend`.
- **Unchanged:** `noiseband.py` and the `noise` ledger, the frozen files, every Chart-only file, every existing ledger's rules.

**Update.** Once the pull request is merged, after 4:15 PM ET: "Update the desk: run ~/desk/deploy/update.sh and show me the whole output."

**First-session checks** (Chart, after 10:05 ET):

```
K=$(cat ~/desk/DESK_TOKEN.txt); B=http://127.0.0.1:8765
curl -s "$B/api/v4/trend?k=$K" | python3 -m json.tool | head -60                           # prep: sessions 14, prior close, checks_done incl. 10:00, no last_error
curl -s "$B/api/v4/decisions?k=$K&ledger=nbs_spy_ls" | python3 -m json.tool | head -40     # one decision per check: price, band, VWAP
```

What to send Nick: `prep.sessions`, `prep.prev_close_adj`, `checks_done`, any `last_error`, and each ORDER / MISSED / NO DATA with its reason. Every number is PAPER (simulated fills), not real money.

## 15. Post-earnings drift ledger: update on Chart (added 2026-11-11)

**What's new.** Two PAPER (simulated fills) multi-day ledgers, `pead_t21` and its take-profit twin `pead_t21_tp` (T23a), in a new isolated `pead` book (5 slots each). It is the forward test of T21 (`docs/STRATEGY_PLAN.md` section 10): S&P 500 shares bought after a top-10% earnings reaction and sold at the close 20 sessions later.
- **Code:**
  - `pead_t21.py`: own worker thread `v4pead`, started by `server.py`. Market data only (Schwab daily bars and quotes) plus SEC EDGAR's public submissions API.
  - `config/sp500.json`: the S&P 500 list with SEC CIKs (snapshot 2026-11-05).
  - `v4risk.py` risk6 (the `pead` book, isolated and multi-day), `v4report.py`, `v4api.py` (`GET /api/v4/pead`), `index.html`, `health.py`.
  - `release.py`: release `2026-11-11.v4-pead`.
  - `config/v4.json`: the `pead_t21` and `pead_t21_tp` switches, on.
- **Tests:** `tests/test_pead_t21.py`. The book lists in four existing tests now include `pead`.
- **Unchanged:** every existing ledger's rules, the frozen files, every Chart-only file.
- **SEC access:** EDGAR asks for a User-Agent naming the app and a contact. The desk sends `SEC_USER_AGENT` if set (already used by the catalysts feed). `GET /api/health` shows `sec_user_agent_set`.

**Update.** Once the pull request is merged, after 4:15 PM ET: "Update the desk: run ~/desk/deploy/update.sh and show me the whole output."

**First morning.** From 05:00 ET the ledger refreshes 503 companies' EDGAR filings (about 5 minutes), then computes a year of earnings reactions from Schwab daily bars (about 5-10 minutes). The plan is made from 08:00 once both are done. If they aren't done by 09:30, it plans with what it has and says so.

**First-session checks** (Chart, after 09:45 ET):

```
K=$(cat ~/desk/DESK_TOKEN.txt); B=http://127.0.0.1:8765
curl -s "$B/api/v4/pead?k=$K" | python3 -m json.tool | head -80                            # data: edgar_fresh_today 503, ears_usable >= 200, edgar_time_zone; plan: asof, cutoff, n_window, entries; no last_error
curl -s "$B/api/v4/decisions?k=$K&ledger=pead_t21" | python3 -m json.tool | head -60       # one check per event (EAR vs cutoff), entries, exits
```

What to send Nick: `data` (all five numbers), the plan's `asof` (must be the previous session), `cutoff` and `n_window`, every `last_error`, and each ORDER / MISSED / NO SLOT / NO CUTOFF / BLOCKED-RISK with its reason (both ledgers; `curl -s "$B/api/v4/decisions?k=$K&ledger=pead_t21_tp"` for the twin, including its daily TAKE PROFIT / HOLD checks). Every number is PAPER (simulated fills), not real money.

## 16. SPY core ledger: update on Chart (added 2026-11-11)

**What's new.** One PAPER (simulated fills) ledger, `core_spy`, in a new isolated `core` book: the T30b SPY core (`docs/STRATEGY_PLAN.md` section 11). It holds SPY sized to the T30b account (core + `nbs_spy_ls` + `etf10_rsi2`, minus 6.5% margin interest), rebalances on the first session of each month if more than 5% off, and never sells otherwise.
- **Code:**
  - `core_spy.py`: own worker thread `v4core`, started by `server.py`. Market data only (Schwab quotes for SPY).
  - `v4risk.py` risk7 (the `core` book: isolated, multi-day, 1 position, no daily stop), `v4report.py` (core row + `core_account` in the overview), `v4api.py` (`GET /api/v4/core`), `index.html`, `health.py`.
  - `release.py`: release `2026-11-11.v4-core`.
  - `config/v4.json`: the `core_spy` switch, on.
  - `CLAUDE.md`: the core exception under Scope (paper only).
- **Tests:** `tests/test_core_spy.py`. The book lists in four existing tests now include `core`.
- **Unchanged:** every existing ledger's rules, the frozen files, every Chart-only file.

**Update.** Once the pull request is merged, after 4:15 PM ET: "Update the desk: run ~/desk/deploy/update.sh and show me the whole output."

**First session.** At the first open after the update the core buys about $3,000 of SPY; that day is START for the account view. Margin interest is recorded after each close (the first nights: about $1,000-3,000 of debit when the swing book holds positions, so cents to about 50 cents a night).

**First-session checks** (Chart, after 09:45 ET):

```
K=$(cat ~/desk/DESK_TOKEN.txt); B=http://127.0.0.1:8765
curl -s "$B/api/v4/core?k=$K" | python3 -m json.tool | head -60       # open: one core_spy position; account: start = today, equity about 3000, target, overnight_gross; no last_error
curl -s "$B/api/v4/decisions?k=$K&ledger=core_spy" | python3 -m json.tool | head -20   # ORDER at the open (or MISSED with the reason)
```

What to send Nick: the ORDER (fill and size) or the reason it didn't fill, the account view (equity, target, overnight gross, margin warning), and any `last_error`. Every number is PAPER (simulated fills), not real money.

## 17. Post-earnings drift data prep fix: update on Chart (added 2026-11-12)

**What went wrong.** On the first live morning (2026-11-11) `pead_t21` made its plan with no cutoff: `ears_stored` 2, `ears_seeded` false, `edgar_fresh_today` 144/503. Data work ran only from 05:00 ET until the plan, refreshed 8 tickers per step, and seeding waited for all 503 to be fresh. The refresh was cut off at the plan and started again the next day, so seeding would never have started. No trades were affected (none were due), and no rule changed.
- **Code (`pead_t21.py` only):**
  - Data work also runs after the close (from 16:30 ET) and from midnight (was 05:00) until the plan is made.
  - Each step does one EDGAR batch (25 tickers, was 8) and one seeding batch (20 tickers, was 10). Seeding no longer waits for the refresh to finish; it uses the filings already stored.
  - `/api/v4/pead` shows `data.edgar_time_zone` from the morning plan after a restart (it was null until the next refresh).
  - `release.py`: release `2026-11-12.v4-core-pead-prep`.
- **Unchanged:** the T21 and T23a rules (entry, cutoff, exit, size), every other ledger, the frozen files, every Chart-only file. SEC requests stay under 10 a second.
- **Tests:** three new tests in `tests/test_pead_t21.py` (seeding starts before the refresh is complete; evening and overnight work; time zone after a restart).

**Update.** Once the pull request is merged, after 4:15 PM ET: "Update the desk: run ~/desk/deploy/update.sh and show me the whole output."

**Checks** (Chart, the evening of the update, about 30 minutes after it, and again after 08:00 ET the next session):

```
K=$(cat ~/desk/DESK_TOKEN.txt); B=http://127.0.0.1:8765
curl -s "$B/api/v4/pead?k=$K" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({"data": d.get("data"), "last_error": d.get("last_error"), "cutoff": (d.get("plan") or {}).get("cutoff"), "n_window": (d.get("plan") or {}).get("n_window"), "entries": (d.get("plan") or {}).get("entries")}, indent=2))'
```

Evening: `edgar_fresh_today` 503/503 and `ears_stored` climbing past 200 (a full year of S&P 500 reports is about 2,000). Next morning: `ears_usable` 200 or more, a numeric `cutoff`, `n_window` 200 or more, `edgar_time_zone` "UTC", no `last_error`. Every number is PAPER (simulated fills), not real money.

## 18. Trend core ledger: update on Chart (added 2026-11-12)

**What's new.** One PAPER (simulated fills) ledger, `core_trend`, in a new isolated `tcore` book: the T47 trend core (`docs/STRATEGY_PLAN.md` section 12). Half SSO while SPY is in its 200-day uptrend, half QLD while QQQ is, sized to the T47 account (trend core + `nbs_spy_ls` + `etf10_rsi2`, minus 6.5% margin interest). It trades only near the close (from 10 to 2 minutes before), the session after a finished daily close changes a trend state, plus a monthly rebalance. `core_spy` is unchanged and keeps running.
- **Code:**
  - `core_trend.py`: own worker thread `v4tcore`, started by `server.py`. Market data only (Schwab daily bars for SPY and QQQ, quotes for SSO and QLD).
  - `v4risk.py` risk8 (the `tcore` book: isolated, multi-day, 2 positions, no daily stop), `v4report.py` (tcore row + `trend_core_account` in the overview), `v4api.py` (`GET /api/v4/tcore`), `index.html`, `health.py`.
  - `release.py`: release `2026-11-12.v4-core-trend`.
  - `config/v4.json`: the `core_trend` switch, on.
  - `CLAUDE.md`: the trend core under the core exception (paper only).
- **Tests:** `tests/test_core_trend.py` (18). The book lists in four existing tests now include `tcore`.
- **Unchanged:** every existing ledger's rules (including `core_spy`), the frozen files, every Chart-only file.

**Update.** Once the pull request is merged, after 4:15 PM ET: "Update the desk: run ~/desk/deploy/update.sh and show me the whole output."

**First session.** Nothing happens at the open. From 08:00 the ledger reads yesterday's finished daily bars for SPY and QQQ and stores today's trend states. At about 15:50 ET it buys about $1,500 of SSO and $1,500 of QLD if both states are IN (SPY was IN on 2026-11-11 in Claude's data; QQQ is read live). That day is START for the T47 account view. Margin interest is recorded after each close.

**First-session checks** (Chart, after 15:55 ET):

```
K=$(cat ~/desk/DESK_TOKEN.txt); B=http://127.0.0.1:8765
curl -s "$B/api/v4/tcore?k=$K" | python3 -m json.tool | head -70        # signals: S and Q state, close, sma200, asof = yesterday; open: SSO/QLD positions; account: start, equity about 3000, targets; no last_error
curl -s "$B/api/v4/decisions?k=$K&ledger=core_trend" | python3 -m json.tool | head -30   # per half: ORDER near the close (or OUT / MISSED / NO DATA with the reason)
```

What to send Nick: each half's state and decision (fill and size, or the reason), the account view (equity, targets, overnight gross, maintenance need, margin warning), and any `last_error`. Every number is PAPER (simulated fills), not real money.

## 19. The 4 rules only, the 4 Rules tab, noise band alerts, expired options VOID (added 2026-11-17)

**What's new.**
- **Only the 4 rules trade on paper** (Nick: "Stop them"): `nbs_spy_ls`, `etf10_rsi2`, `pead_t21_tp`, `core_sso`, plus the reference `noise`. 17 other v4 ledgers are on the `retired` list (`docs/STRATEGY_PLAN.md` section 0). `v4store.open_position` now refuses any retired ledger, one guard for all of them. Their own switches are unchanged. Open trades close by their own rules; `core_spy` and `core_trend` sell their open positions at the next valid quote (a buy-and-hold has no exit rule).
- **The 4 Rules tab** is the first tab and the landing page: one card per rule, built like the v3 paper page (P/L including open marks, paper trades out of 40, win rate, per trade, open and recent trades, a P/L line, and the sealed backtest line from each module's own constants), plus the noise band card with its T42 evidence and VOID trades. `four_rules.py`, `GET /api/v4/rules`. More > "Rules" is renamed "Research".
- **Phone alerts:** `phone_alert_kinds` = `band` + `mytrades`. `band_alerts.py` sends one alert when the `noise` ledger opens a paper trade (fill, stop, all out by 15:25, the T42 line) and one when it closes it (exit, reason, P/L). Today's trades only, never twice. The co-pilot keeps running on the desk feed and its report card.
- **Expired options stuck OPEN become VOID** (`expiry_void.py`): checked every tick in the market and every 10 minutes outside it. VOID is excluded from every result; the note gives the modeled value at that day's close for reference. `store.pos_save` treats VOID like CLOSED, so a stale copy can't reopen it.
- **Code:** `four_rules.py`, `band_alerts.py`, `expiry_void.py` (new); `retire.py` retire3, `v4store.py`, `engine.py`, `store.py`, `alerts.py`, `core_spy.py`, `core_trend.py` (stop only, rules unchanged), `v4api.py`, `index.html`, `release.py` (`2026-11-17.v4-four-rules`), `config/v4.json`, `CLAUDE.md`.
- **Tests:** `tests/test_v4_four_rules.py` (11) and a 4 Rules browser test in `tests/test_v4_ui_page.py`. Existing tests updated for the new phone kinds, the landing page and the stopped list.
- **Unchanged:** `noiseband.py`, `policy_old.py`, the frozen files, every Chart-only file, every rule of the 4 rules.

**Update.** Once the pull request is merged, after 4:15 PM ET: "Update the desk: run ~/desk/deploy/update.sh on the server and show me the whole output."

**Checks after the update** (Chart):

```
K=$(cat ~/desk/DESK_TOKEN.txt); B=http://127.0.0.1:8765
sleep 60; cd ~/desk && sqlite3 -header journal/desk.db "SELECT date,ledger,ticker,contract,status FROM positions WHERE status IN ('OPEN','VOID') ORDER BY opened DESC LIMIT 8;"   # the 5 expired contracts: VOID, none OPEN
curl -s "$B/api/v4/rules?k=$K" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["since"], d["total_net"], d["total_trades"]); [print(r["n"], r["ledger"], r["trades"], r["net"], r["open_pl"], r["trading"]) for r in d["rules"]]; print("noise", d["noise"]["trades"], len(d["noise"]["void"]))'
curl -s "$B/api/alerts?k=$K" | python3 -c 'import json,sys; print(json.load(sys.stdin)["phone_kinds"])'   # ['band', 'mytrades']
```

What to send Nick: the VOID rows, the four rules' trades and P/L, and the phone kinds. Every number is PAPER (simulated fills), not real money.

## 20. The desk's own news feed (added 2026-12-04)

**Why.** Nick, 2026-12-04: "the news tab isnt updating". The News page only showed headlines that Chart's 20-minute news routine POSTed to `http://127.0.0.1:8765/api/news`. That address is the desk on Chart's own computer, which stopped running a desk at the server move (2026-11-13), so the routine's posts most likely go nowhere. The page also only reloaded when a news alert arrived.

**What's new.**
- `news_feed.py` (`newsfeed-1`): pulls headlines every 60 s (weekdays 04:00-20:00 ET; every 10 min otherwise) from Alpaca's news API (Benzinga), with the desk's paper key through `broker._req` (data host only). Impact is labeled in code: **high** = macro words (Fed, CPI, payrolls, tariffs ...) or SPY/QQQ/IWM/DIA tagged; **medium** = a watched ticker (mega caps, the 4 rules' ETFs, the watchlist); **low** = the rest (under "All"). Stored through `alerts.add_news` (same de-duplication); high/medium raise a desk alert. Phone alerts unchanged (`news` is not in `phone_alert_kinds`). Never trades. `NEWSFEED_OFF=1` turns it off.
- `GET /api/news/status`: running, last poll, last error, headlines added.
- News page: reloads every 30 s while open (every 2 min elsewhere, for the bottom tape) and shows "Live feed: ..., checked HH:MM" or the error.
- **Chart's routines** (news scan, X scan, morning, review) still point at `127.0.0.1:8765`. They need the server's address (Tailscale `nicks-desk`), or to run their `curl` over SSH on the server. Nick asks Chart to fix them; the desk's own feed works either way.
- **Tests:** `tests/test_news_feed.py` (6, no network); `tests/test_v4_ui_page.py` endpoint inventory adds `api/news/status`. Full suite 683 passed, 1 skipped.

**Update.** After 4:15 PM ET: "Update the desk: run ~/desk/deploy/update.sh on the server and show me the whole output."

**Checks after the update** (Chart):

```
K=$(cat ~/desk/DESK_TOKEN.txt); B=http://127.0.0.1:8765
sleep 90; curl -s "$B/api/news/status?k=$K"            # running true, last_ok set, last_error null, added > 0
curl -s "$B/api/news?limit=5&k=$K" | python3 -c 'import json,sys; [print(r["at"], r["impact"], r["headline"][:80]) for r in json.load(sys.stdin)]'
curl -s "$B/api/chart?t=SPY&tf=1&k=$K" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("status"))'   # chart feed: live (stream) or polling (REST)?
curl -s "$B/api/schwab/status?k=$K" | head -c 600
```

What to send Nick: the news status line, the 5 newest headlines, and the chart feed state (that tells whether the chart delay is the Schwab stream falling back to REST).

