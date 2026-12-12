# Unusual Options Activity Scanner

Separate Railway-ready repo for a read-only Schwab unusual options activity scanner.

For local Python setup, a bounded mock run, and validation commands, see
[Local setup on macOS](docs/LOCAL_SETUP.md).

Planned signal-quality improvements are tracked in
[Signal quality requirements](docs/SIGNAL_REQUIREMENTS.md).

[User guide](docs/USER_GUIDE.md): how to read the cards and reports, one requirement at a time.

[Architecture and detailed design](docs/ARCHITECTURE.md).

Every alert sent to Discord is logged to `$DATA_DIR/alert_log.jsonl`, and the scanner
records the underlying price and option mark at +15 minutes, +30 minutes, +1h, the close, +1 day and +5 days. The 15- and 30-minute prices are only kept if read within 5 minutes of their time.
See hit rates by severity, ticker group, DTE and side with:

```bash
uv run --no-project --env-file .env -- .venv/bin/python -m app.outcome_report
```

At 16:30 ET each trading day the scanner posts a **Signal Scorecard** to the main Discord
channel. Each signal (the first alert per contract that day) is scored as one contract bought
at the ask when alerted and sold at the **highest price the option reached after the alert**, up
to the close: win rate, average and median return, P&L per contract and per $1,000 stake, broken
down by severity, channel and side, with the best and worst signals. The peak is the highest traded
price in Schwab's 1-minute candles starting after the alert minute (or the closing mark if higher),
fetched just before the scorecard posts. Selling at the top is a best case no one can time exactly,
so the close and 1-hour results are shown alongside. Backfill a day's peaks with
`python -m app.peak_prices YYYY-MM-DD`. Print any day's scorecard with:

```bash
uv run --no-project --env-file .env -- .venv/bin/python -m app.performance_report 2026-12-11
```

Right after the scorecard, a full PDF report is written to `data/live/reports/daily_report_YYYY-MM-DD.pdf`
and uploaded to the same channel (`UOA_PDF_REPORT_ENABLED`). It has the overview, charts (return
distribution, P&L by channel, return by alert hour), breakdowns by severity, channel, side, trade side,
days to expiry, premium size, alert hour and ticker, the best and worst 10, and every measured signal.
Rebuild any day's PDF with:

```bash
python -m app.pdf_report 2026-12-11
```

Settings: `UOA_SCORECARD_ENABLED` (default `true`), `UOA_SCORECARD_HOUR` / `UOA_SCORECARD_MINUTE`
(default 16:30; keep it after 16:20 so the close prices are in).

Production command:

```bash
python -m app.main
```

This is not the old stock scanner and does not import it at runtime. Schwab auth/token logic was copied and refactored from the existing Trading Scanner folder into `app/schwab.py`.

## What It Does

- Watches `CORE_UNIVERSE | UOA_IN_PLAY`
- Loads near-term Schwab option chains
- Scans 0DTE through 60DTE with stricter requirements for noisy ETFs and longer-dated flow
- Focuses strikes near spot, with exceptional-volume escape hatch
- Detects unusual volume, Vol/OI, large estimated premium, and 5-minute acceleration
- Scans SPXW contracts through Schwab's `$SPX` chain. SPXW uses the existing SPY/QQQ index-flow thresholds and appears as a separate root in alerts and reports. SPX standard-expiration contracts are excluded. SPXW alerts show an approximate contract price from a fresh bid/ask midpoint; a trade reported within five minutes is shown separately, or used as a fallback when the quote is stale. Times and bid/ask are included when available. This is price context, not a confirmed buyer fill.
- Lets 30DTE-60DTE whale flow through when premium/Vol-OI is meaningful
- Combines nearby strikes on one ticker and side that qualify in the same scan into one multi-strike cluster card (`UOA_CLUSTER_MIN_CONTRACTS`, `UOA_CLUSTER_MAX_STRIKE_GAP_PCT`, expiries within 14 days). Clusters mixing bought and sold legs are not combined. Labelled (est.): a chain snapshot can't see true exchange sweeps
- Holds back likely spread and roll legs: a bought leg and a sold leg on the same ticker and call/put, with 5-minute volume within `UOA_SPREAD_MAX_VOLUME_DIFF` (default 10%), on the same expiry or the same strike a few weeks apart. They are logged as filtered (`spread`), not posted
- Optionally holds back ratio spreads and butterflies too: opposite legs on one expiry where one traded twice the other's size. Off until counted on tape (`UOA_RATIO_SPREADS_ENABLED=true`, logged as `ratio_spread`). Count it first with `python -m app.replay DAY --set UOA_RATIO_SPREADS_ENABLED=true --compare`
- Compares each ticker's call and put volume with its own normal (`data/live/ticker_volume_history.json`, last 20 complete days, scaled for time of day). At `UOA_REL_VOLUME_MIN` (3x) or more it adds a scoring point and the card shows "3.4× normal". Needs 5 complete days of history before it starts
- Tracks each contract's implied volatility over the same 5-minute window as volume. A rise of `UOA_IV_RISE_MIN` (2) points or more during a volume burst adds a scoring point; the card context shows the change ("IV +3.1"). 0DTE contracts are skipped because their IV swings from expiry mechanics alone
- Tags cards when the company reports earnings on or before the contract's expiry ("📅 earnings in 3d (after close)"). The next `UOA_EARNINGS_HORIZON_DAYS` (45) of Nasdaq's public earnings calendar are loaded once a day on a background thread and cached in `data/live/earnings_calendar.json`. Tags don't change the score yet; the outcome report groups by `earnings_before_expiry` so that can be decided from results
- Adds a context line to each card: distance from spot, delta, the underlying's move today, trade side and volume vs normal
- Posts a ticker card when a ticker's put/call volume ratio today is `UOA_PUT_CALL_MIN_Z` (2) or more standard deviations from its last 20 complete days ("🔴 NVDA PUT/CALL SHIFT · PUT-HEAVY"), at most once per direction per day. Uses the whole-chain volumes stored for volume vs normal; needs 10 complete days, both sides at `UOA_PUT_CALL_MIN_VOLUME` (2,000) contracts, and starts at 10:00 ET
- Shows the contract's bid, ask and spread on each card ("💵 Bid $2.00 / Ask $2.10 · spread 5%"); cluster cards show their lead strike's quote. SPX cards keep their SPXW price context line, which already shows a fresh quote
- Checks open interest each weekday at 09:00 ET (`UOA_OI_CHECK_*`): alerts whose contract's OI rose by at least half the volume seen at alert time are marked `opened: true` in the alert log, and a follow-up card lists them. Contracts that expired before the check are recorded as `opened: null`
- Posts each contract once per trading day, in one channel: later scans of the same contract are skipped however much it grows, and a multi-strike cluster is posted only when it has a strike not yet posted that day
- EXTREME needs confirmation beyond size (`UOA_EXTREME_MIN_CONFIRMATIONS`, default 2 of: bought at ask, ticker volume above normal, IV rising, extreme vol/OI); otherwise the card is HIGH
- Optionally ignores vol/OI on 0DTE (`UOA_0DTE_IGNORE_VOL_OI=true`, off by default): a 0DTE contract's open interest is yesterday's, so same-day churn inflates the ratio. Score, the EXTREME path and the confirmation skip it; cards still show it. Test it first with `python -m app.replay DAY --set UOA_0DTE_IGNORE_VOL_OI=true --compare`
- Posts at most `UOA_DAILY_CARD_BUDGET` cards a trading day (default 60; 0 = off). WATCH/UNUSUAL may use the first half, HIGH the first 80%, EXTREME all of it; alerts held back are logged as filtered (`over_budget`). The scorecard shows the day's card count and EXTREME share against the goals
- Warms up on the first snapshot, ranks candidates, and sends at most three distinct tickers per cycle
- Compresses grouped strikes into one summary and applies a 15-minute ticker-wide cooldown
- Sends a persistent top-calls/top-puts Discord report at 4:05 PM Eastern
- Sends one Discord webhook embed destination
- Supports mock mode for weekends/off-market testing

## Required Railway Variables

```text
SCHWAB_CLIENT_ID=
SCHWAB_CLIENT_SECRET=
SCHWAB_REFRESH_TOKEN=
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

For initial authorization without Telegram, follow
[`docs/RAILWAY_SETUP.md`](docs/RAILWAY_SETUP.md). The scanner accepts the full
Schwab redirect URL through a temporary `SCHWAB_AUTH_CALLBACK_URL` variable.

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
