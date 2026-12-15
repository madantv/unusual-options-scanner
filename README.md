# Unusual Options Activity Scanner

A read-only scanner for unusual options activity. It reads Schwab option chains every minute
during market hours, scores each contract, posts the strongest flow to Discord channels, and then
measures how every card did so the settings can be tuned from results. It runs on a Mac terminal
or on Railway.

Cards are market data, not trade recommendations.

## Documentation

| Doc | For |
|---|---|
| [User guide](docs/USER_GUIDE.md) | Reading the cards and reports, one requirement at a time |
| [Signal quality requirements](docs/SIGNAL_REQUIREMENTS.md) | Every requirement (R1–R24), its status and the numbers behind it |
| [Architecture and detailed design](docs/ARCHITECTURE.md) | How the code is built: components, scan pipeline, data, state |
| [Local setup on macOS](docs/LOCAL_SETUP.md) | Python setup, a bounded mock run and validation commands |
| [Railway setup](docs/RAILWAY_SETUP.md) | Hosting and first Schwab authorization |

Production command:

```bash
python -m app.main
```

This is not the old stock scanner and does not import it at runtime. Schwab auth/token logic was
copied and refactored from the existing Trading Scanner folder into `app/schwab.py`.

## What It Does

Status as of PR #34. R1–R16, R20.1 and R24 (a Goldbach level tag) are live; R19 and R21 are built but off until measured;
R17, R18, R20.2–R20.4 and R23 (a local signal dashboard) are proposed. See the [requirements](docs/SIGNAL_REQUIREMENTS.md).

### Scanning

- Watches `UOA_CORE_UNIVERSE` plus `UOA_IN_PLAY`, with stricter thresholds for index and mega ETFs
  (`UOA_INDEX_*`, `UOA_MEGA_ETF_*`)
- Loads Schwab option chains 0DTE through `UOA_MAX_DTE` (60) days, strikes within
  `UOA_STRIKE_RANGE_PCT` (10%) of spot, with an exceptional-volume escape hatch
- Scans SPXW contracts through Schwab's `$SPX` chain, using the SPY/QQQ thresholds; standard SPX
  expirations are excluded and delayed SPX data is rejected. SPXW cards show an approximate price
  from a fresh bid/ask midpoint, or a trade from the last five minutes when the quote is stale. This
  is price context, not a confirmed fill
- Warms up on the first snapshot, then compares each scan with the last five minutes of volume

### Scoring and severity

- Scores volume, vol/OI (2×, 4×, 7×), estimated premium (`UOA_PREMIUM_*` tiers: large, major,
  whale, extreme whale), 5-minute acceleration and long-dated size. `UOA_MIN_SCORE` (3) points to
  alert. Severity is WATCH, UNUSUAL, HIGH or EXTREME
- **Trade side (R2):** classifies the last print against the quote as bought at ask, leans bought,
  leans sold or sold at bid ("(est.)"; unknown when the print is over 5 minutes old). Bought adds a
  point, sold takes one away. `UOA_REQUIRE_AGGRESSOR=true` stops unbought flow from being a whale
  or EXTREME
- **Long-dated whales (R3):** 21–60 DTE with at least $1M premium and vol/OI of at least
  `UOA_LONG_DTE_WHALE_MIN_VOL_OI` (1.0), or zero open interest. At most `UOA_MAX_WHALES_PER_CYCLE`
  (3) a scan
- **Volume vs its own normal (R6):** each ticker's call and put volume against its last 20 complete
  days, scaled for time of day (`data/live/ticker_volume_history.json`). At `UOA_REL_VOLUME_MIN`
  (3×) it adds a point and the card shows "3.4× normal". Needs 5 complete days of history
- **IV change (R9):** a rise of `UOA_IV_RISE_MIN` (2) points during a 5-minute volume burst adds a
  point ("IV +3.1"). Skipped on 0DTE, whose IV swings from expiry mechanics alone
- **EXTREME needs confirmation (R14):** `UOA_EXTREME_MIN_CONFIRMATIONS` (2) of bought at ask,
  ticker volume above normal, IV rising and vol/OI of 7× or more; otherwise the card is HIGH
- **0DTE vol/OI (R21, off):** `UOA_0DTE_IGNORE_VOL_OI=true` stops 0DTE contracts scoring on vol/OI,
  because their open interest is yesterday's and same-day churn inflates the ratio. Cards still show
  it. Test with `python -m app.replay DAY --set UOA_0DTE_IGNORE_VOL_OI=true --compare`

### Filters (logged as filtered, not posted)

- **Stock-like (R12):** time value under `UOA_MIN_EXTRINSIC_SHARE` (10%) of the mark
- **Wide spread (R12):** bid/ask wider than `UOA_MAX_SPREAD_PCT` (40%) of the midpoint and more than
  $0.10
- **Spread and roll legs (R12.5):** a bought and a sold leg on one ticker and call/put, 5-minute
  volume within `UOA_SPREAD_MAX_VOLUME_DIFF` (10%), on the same expiry or the same strike a few
  weeks apart (`spread`)
- **Ratio spreads and butterflies (R19, off):** opposite legs on one expiry where one traded twice
  the other's size (`UOA_RATIO_SPREADS_ENABLED=true`, logged as `ratio_spread`). Count it first with
  `python -m app.replay DAY --set UOA_RATIO_SPREADS_ENABLED=true --compare`
- Missing data never filters a contract. Filtered signals over the card floor are scored like sent
  ones, so the scorecard shows whether a filter is hurting

### Cards

- Card floor: more than $150K estimated premium (`UOA_MIN_CARD_PREMIUM` can raise it)
- **Clusters (R5):** nearby strikes on one ticker and side that qualify in the same scan become one
  "multi-strike cluster (est.)" card (`UOA_CLUSTER_MIN_CONTRACTS` 3, `UOA_CLUSTER_MAX_STRIKE_GAP_PCT`
  2.5%, expiries within 14 days). Groups mixing bought and sold legs aren't combined
- **Quote line:** "💵 Bid $2.00 / Ask $2.10 · spread 5%" (a cluster shows its lead strike's quote;
  SPX cards keep their SPXW price line)
- **Context line (R7):** distance from spot, delta, IV change, the underlying's move today, trade
  side, volume vs normal and earnings, each left out when its data is missing
- **Earnings tags (R10):** "📅 earnings in 3d (after close)" when earnings fall on or before expiry,
  from Nasdaq's public calendar (next `UOA_EARNINGS_HORIZON_DAYS`, 45), loaded once a day on a
  background thread and cached in `data/live/earnings_calendar.json`. Tags don't score yet (R17)
- thinkorswim symbols on every card

### Posting

- **One channel per alert (R13):** whales, then 0DTE, then earnings, then index, then the main feed
  (see Discord Channels below)
- **Once a day per contract (R13):** later scans of the same contract are skipped however much it
  grows; a cluster is posted again only when it adds a strike not yet posted that day
- At most three distinct tickers per scan, with a 15-minute ticker cooldown
  (`UOA_SYMBOL_COOLDOWN_SECONDS`)
- **Daily card budget (R14):** at most `UOA_DAILY_CARD_BUDGET` (60; 0 = off) cards a trading day.
  WATCH/UNUSUAL may use the first half, HIGH the first 80%, EXTREME all of it; the rest are logged
  as `over_budget`
- **Put/call shift (R11):** a ticker card in #sentiment when today's put/call ratio is
  `UOA_PUT_CALL_MIN_Z` (2) or more standard deviations from its last 20 days ("🔴 NVDA PUT/CALL
  SHIFT · PUT-HEAVY"). Needs 10 days of history and `UOA_PUT_CALL_MIN_VOLUME` (2,000) contracts a
  side; from 10:00 ET, once per ticker and direction a day
- **Scanner status:** startup, scan failures (once an hour per error type) and recovery in
  #scanner-status

### Follow-ups, reports and learning

| When (ET) | What | Settings |
|---|---|---|
| 09:00 weekdays | **Open interest check (R8):** contracts whose OI rose by at least half the alert-time volume are marked `opened: true` and listed in #follow-ups | `UOA_OI_CHECK_*` |
| 16:05 | Daily flow report: top call and put volume, long-dated $1M+ activity | `UOA_DAILY_REPORT_*` |
| 16:30 | Signal scorecard and PDF report (below) | `UOA_SCORECARD_*`, `UOA_PDF_REPORT_ENABLED` |
| Fri 16:45 | Weekly calibration card (below) | `UOA_CALIBRATION_*` |

**Outcome tracking (R1, R20.1).** Every alert sent to Discord is logged to
`$DATA_DIR/alert_log.jsonl`, and the scanner records the underlying price and option mark at +15
minutes, +30 minutes, +1h, the close, +1 day and +5 days. The 15- and 30-minute prices are only kept
if read within 5 minutes of their time. See hit rates by severity, ticker group, DTE and side with:

```bash
uv run --no-project --env-file .env -- .venv/bin/python -m app.outcome_report
```

**Signal scorecard.** At 16:30 ET each trading day the scanner posts a scorecard to #daily-recap.
Each signal (the first alert per contract that day) is scored as one contract bought at the ask when
alerted and sold at the **highest price the option reached after the alert**, up to the close: win
rate, average and median return, P&L per contract and per $1,000 stake, broken down by severity,
channel, side and trade side, with the best and worst signals, plus the day's card count and EXTREME
share against the goals (20–60 cards, EXTREME under 10%). The peak is the highest traded price in
Schwab's 1-minute candles after the alert minute (or the closing mark if higher), fetched just
before the scorecard posts. Selling at the top is a best case no one can time exactly, so the close
and 1-hour results are shown alongside. Backfill a day's peaks with
`python -m app.peak_prices YYYY-MM-DD`. Print any day's scorecard with:

```bash
uv run --no-project --env-file .env -- .venv/bin/python -m app.performance_report 2026-12-11
```

**PDF report.** Right after the scorecard, a full PDF is written to
`data/live/reports/daily_report_YYYY-MM-DD.pdf` and uploaded to the same channel. It has the
overview, charts (return distribution, P&L by channel, return by alert hour), breakdowns by
severity, channel, side, trade side, days to expiry, premium size, alert hour and ticker, the best
and worst 10, and every measured signal. Rebuild any day's PDF with:

```bash
python -m app.pdf_report 2026-12-11
```

Scorecard settings: `UOA_SCORECARD_ENABLED` (default `true`), `UOA_SCORECARD_HOUR` /
`UOA_SCORECARD_MINUTE` (default 16:30; keep it after 16:20 so the close prices are in).

**Scan tape and replay (R15)** and the **weekly calibration card (R16)** have their own sections
below.

## Schwab Authentication

The scanner reads its Schwab access token from the shared
[helix-schwab-auth](https://github.com/madantv/helix-schwab-auth) broker that serves all the
trading tools. It holds no Schwab keys, never refreshes a token and never runs OAuth itself, so it
can't break the refresh chain the other apps share. One-time setup, on the machine that runs the
broker:

```bash
schwab-auth register-app unusual-options-scanner --read-only --credentials ~/.schwab-shared/apps/unusual-options-scanner.json
```

Then set `HELIX_AUTH_CREDENTIALS_FILE` to that file in `.env`. If scans fail with "Schwab token
unavailable", check `schwab-auth broker-check --credentials ~/.schwab-shared/apps/unusual-options-scanner.json`
and, when it says authorization needs attention, run `schwab-auth broker-login`. The broker listens on
loopback only, so live mode runs on the same machine as the broker, not on Railway.

## Required Variables

```text
HELIX_AUTH_CREDENTIALS_FILE=~/.schwab-shared/apps/unusual-options-scanner.json
DISCORD_UNUSUAL_OPTIONS_WEBHOOK=
SCANNER_MODE=live
SCANNER_TIMEZONE=America/New_York
DATA_DIR=/app/data
LOG_LEVEL=INFO
```

## Discord Channels

Every webhook except the main one is optional. A post whose channel has no webhook goes to the main
feed, except scanner status, which is skipped. Each alert is posted to exactly one channel; the first
matching row wins.

| Channel | Variable | What goes there |
|---|---|---|
| #whales | `DISCORD_WHALES_WEBHOOK` | Long-dated whale trades |
| #0dte | `DISCORD_0DTE_WEBHOOK` | Same-day expiry contracts |
| #earnings-flow | `DISCORD_EARNINGS_FLOW_WEBHOOK` | Alerts tagged 📅 (earnings on or before expiry) |
| #index-flow | `DISCORD_INDEX_FLOW_WEBHOOK` | Indexes and index/sector ETFs (`UOA_INDEX_FLOW_SYMBOLS` overrides the list) |
| #unusual-options | `DISCORD_UNUSUAL_OPTIONS_WEBHOOK` | Everything else (required) |
| #sentiment | `DISCORD_SENTIMENT_WEBHOOK` | Put/call ratio shift cards |
| #daily-recap | `DISCORD_DAILY_RECAP_WEBHOOK` | 16:05 ET flow report, 16:30 ET scorecard and PDF, Friday 16:45 ET weekly calibration |
| #follow-ups | `DISCORD_FOLLOWUPS_WEBHOOK` | 09:00 ET open interest check |
| #scanner-status | `DISCORD_SCANNER_STATUS_WEBHOOK` | Startup, scan errors (once an hour per error type) and recovery |

## Replay a Day

Each scan records the contracts that moved to `data/<mode>/tape/YYYY-MM-DD.jsonl.gz` (`UOA_TAPE_ENABLED`, kept `UOA_TAPE_KEEP_DAYS` days, default 30). Replay a day through the live rules, with nothing posted:

```bash
python -m app.replay 2026-12-15
python -m app.replay 2026-12-15 --set UOA_DAILY_CARD_BUDGET=40 --set UOA_EXTREME_MIN_CONFIRMATIONS=3 --compare
```

It prints cards, EXTREME share, cards by severity and channel, what was held back and why, and close P&L for contracts the live alert log has prices for. `--compare` shows current settings next to the overrides. Run it with the scanner's environment (for example `uv run --no-project --env-file .env -- .venv/bin/python -m app.replay 2026-12-15`) so `DATA_DIR` points at the live tape and alert log. Replay can't go below the tape's recording floor and has no earnings tags or put/call cards.

## Weekly Calibration Card

Fridays at 16:45 ET (`UOA_CALIBRATION_HOUR`, `UOA_CALIBRATION_MINUTE`) a card in #daily-recap covers the week: cards a day and EXTREME share against the goals, close results by severity, trade side, channel and filter reason, and suggested values for `UOA_DAILY_CARD_BUDGET`, `UOA_EXTREME_MIN_CONFIRMATIONS` and `UOA_SPREAD_MAX_VOLUME_DIFF` from replaying the week's tapes one setting at a time. It never changes settings, and gives no suggestions with fewer than 3 days of tape. Preview any week without posting:

```bash
uv run --no-project --env-file .env -- .venv/bin/python -m app.calibration 2026-12-18
```

## Mock Mode

```bash
SCANNER_MODE=mock UOA_MOCK_CYCLES=5 UOA_POLL_SECONDS=1 python -m app.main
```

If `DISCORD_UNUSUAL_OPTIONS_WEBHOOK` is blank, mock alerts are logged and not sent.

## Tune Tickers

Permanent universe:

```text
UOA_CORE_UNIVERSE=SPY,QQQ,IWM,TSLA,NVDA,...
```

Temporary in-play names:

```text
UOA_IN_PLAY=CRWD,SMCI
```

## Tests

```bash
python -m unittest discover -s tests
```

## Pre-Market Brief Service

The 8:45 AM ET pre-market brief and the 9:55 AM ET opening-market watch run as
separate Railway cron services. They use OpenAI web search to generate fresh
reports and post the finished Markdown to Discord. They do not use Schwab.

Configure the service directly in Railway with:

```text
Premarket start command: python -m app.premarket --report premarket
Premarket cron schedule: 45 12,13 * * 1-5
Opening start command: python -m app.premarket --report opening
Opening cron schedule: 55 13,14 * * 1-5
Restart policy for both: Never
```

Set these service variables:

```text
OPENAI_API_KEY=
DISCORD_PREMARKET_WEBHOOK=
PREMARKET_TIMEZONE=America/New_York
```

Each service runs at both possible UTC equivalents of its Eastern target, and
the application's timezone guard allows only the correct run to publish. To test a
deployment manually, override the start command temporarily or run:

```bash
python -m app.premarket --force
```

## Schwab Limitation

V1 uses Schwab REST option-chain data. It does not reconstruct exchange sweeps and does not scan the entire US options universe. If Schwab streaming `LEVELONE_OPTIONS` or option screener access is added later, it can replace the data adapter without rewriting the scanner rules.
