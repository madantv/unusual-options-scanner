# Architecture and Detailed Design

How the unusual-options scanner is built: what runs, what it talks to, how one scan turns option
chains into Discord cards, what it stores, and how outcomes feed back into tuning.
Requirements (what and why) live in [SIGNAL_REQUIREMENTS.md](SIGNAL_REQUIREMENTS.md); this
document is the how. Updated 2026-12-12 (through PR #32).

Contents:
1. [System context](#1-system-context)
2. [Components](#2-components)
3. [Runtime: the main loop and its schedule](#3-runtime-the-main-loop-and-its-schedule)
4. [One scan, step by step](#4-one-scan-step-by-step)
5. [Scoring and severity](#5-scoring-and-severity)
6. [Filters, selection and delivery](#6-filters-selection-and-delivery)
7. [Outcomes and the feedback loop](#7-outcomes-and-the-feedback-loop)
8. [Data model](#8-data-model)
9. [Persistent state](#9-persistent-state)
10. [External integrations](#10-external-integrations)
11. [Configuration](#11-configuration)
12. [Failure handling](#12-failure-handling)
13. [Deployment and operation](#13-deployment-and-operation)
14. [Testing](#14-testing)
15. [Design decisions](#15-design-decisions)

---

## 1. System context

The scanner is a single long-running Python worker. It reads market data from Schwab (read-only,
no trading), posts to Discord through webhooks, and keeps all of its state in local JSON/JSONL
files. A separate, optional worker writes AI pre-market briefs.

```mermaid
flowchart LR
    subgraph ext[External services]
        SCH[(Schwab Market Data API<br/>chains · quotes · price history)]
        NAS[(Nasdaq earnings calendar)]
        OAI[(OpenAI Responses API)]
    end

    subgraph host[Host: Mac]
        SCAN[Scanner worker<br/>python -m app.main]
        PRE[Pre-market worker<br/>python -m app.premarket_worker]
        AUTH[helix-schwab-auth broker<br/>shared token owner, loopback :8793]
        FS[(data/&lt;mode&gt;/<br/>JSON · JSONL · tape · PDFs)]
    end

    subgraph discord[Discord: Helix Options Terminal]
        CH1[#unusual-options · #whales · #0dte<br/>#earnings · #index-flow]
        CH2[#sentiment · #follow-ups<br/>#daily-recap · #scanner-status]
    end

    OP([Operator: schwab-auth broker-login]) -- OAuth consent when needed --> AUTH
    AUTH -- short-lived access token --> SCAN
    SCAN -- REST, paced 0.5s --> SCH
    SCAN -- daily refresh --> NAS
    SCAN <--> FS
    SCAN -- webhooks --> CH1
    SCAN -- webhooks --> CH2
    PRE -- prompt --> OAI
    PRE -- webhook --> CH1
    TOOLS([CLI tools: replay · calibration ·<br/>outcome_report · pdf_report]) <--> FS
```

| Boundary | Direction | Notes |
|---|---|---|
| Schwab Market Data API | read | Access token from the shared helix-schwab-auth broker (the scanner never refreshes); one pacer keeps requests at least 0.5 s apart; 429s retried with `Retry-After` |
| Discord | write | One webhook per channel; alerts, reports, files. Unconfigured channels fall back to #unusual-options |
| Nasdaq earnings calendar | read | Public calendar, refreshed once a day on a background thread (R10) |
| OpenAI | read/write | Pre-market worker only; not part of the scan path |
| Local files | read/write | All state; nothing is shared between hosts |

---

## 2. Components

Grouped by layer. Every box is one module in `app/`.

```mermaid
flowchart TB
    subgraph entry[Entry points]
        main[main.py]
        replay[replay.py]
        calib[calibration.py]
        oreport[outcome_report.py]
        pdf[pdf_report.py]
        prew[premarket_worker.py]
    end

    subgraph core[Orchestration]
        scanner[scanner.py<br/>Scanner: loop · run_once · schedules]
        config[config.py<br/>Settings · Thresholds · groups]
    end

    subgraph data[Market data]
        schwab[schwab.py<br/>SchwabClient]
        mock[mock.py<br/>MockData]
        rate[rate_limit.py]
        hours[market_hours.py]
    end

    subgraph signal[Signal engine]
        rules[rules.py<br/>evaluate_contract · severity · confirmations]
        side[trade_side.py]
        filters[filters.py<br/>stock-like · wide spread · spread legs]
        agg[aggregation.py<br/>clusters]
        vb[volume_baseline.py<br/>rel_volume]
        cat[catalysts.py<br/>earnings tags]
        pc[put_call.py]
        state[state.py<br/>RollingState · AlertDeduper]
        budget[card_budget.py]
    end

    subgraph out[Delivery]
        channels[channels.py<br/>routing]
        discord[discord.py<br/>cards · payloads · files]
        ctx[card_context.py]
        pricing[pricing.py]
        status[status.py]
        daily[daily_report.py]
    end

    subgraph learn[Outcomes and learning]
        outcomes[outcomes.py<br/>AlertLog · OutcomeTracker]
        peaks[peak_prices.py]
        perf[performance_report.py<br/>scorecard]
        oi[oi_confirmation.py]
        tape[tape.py]
    end

    main --> scanner
    scanner --> config & schwab & mock & rules & filters & agg & vb & cat & pc & state & budget
    scanner --> channels & status & daily & outcomes & peaks & perf & oi & tape & calib & pdf
    schwab --> rate
    rules --> side & filters
    channels --> discord
    discord --> ctx & pricing
    replay --> scanner & tape
    calib --> replay & perf
    oreport --> outcomes
    pdf --> perf
```

| Module | Responsibility | Key types / functions |
|---|---|---|
| `scanner.py` | Main loop, one scan (`run_once`), every timed job, wiring | `Scanner`, `select_alerts`, `alert_rank` |
| `config.py` | All settings from env vars; per-ticker-group thresholds | `Settings`, `Thresholds`, `load_settings`, `thresholds_for` |
| `schwab.py` | Chains, quotes, marks, open interest, candles; access token via helix-schwab-auth | `SchwabClient` |
| `mock.py` | Synthetic chains for `SCANNER_MODE=mock` | `MockData` |
| `rate_limit.py` | Minimum gap between requests; retry delay | `RequestPacer`, `retry_after_seconds` |
| `rules.py` | Score a contract, pick severity, require EXTREME confirmations | `evaluate_contract`, `severity_for`, `confirmations` |
| `trade_side.py` | Bought at ask / sold at bid from last print vs quote (R2) | `classify_trade_side` |
| `filters.py` | Stock-like, wide-spread, spread/roll and ratio-spread legs (R12, R12.5, R19) | `filter_reason`, `mark_spread_legs` |
| `aggregation.py` | Multi-strike clusters (R5) | `cluster_alerts` |
| `volume_baseline.py` | Ticker volume vs its own normal by time of day (R6) | `VolumeBaseline` |
| `catalysts.py` | Earnings before expiry (R10) | `EarningsCalendar`, `catalyst_tag` |
| `put_call.py` | Put/call ratio shifts (R11) | `put_call_shift`, `ShiftAlerts` |
| `state.py` | 5-minute volume and IV deltas; once-a-day and cooldown dedupe | `RollingState`, `AlertDeduper` |
| `card_budget.py` | Daily card cap by severity (R14.2) | `CardBudget`, `budget_allows` |
| `channels.py` | Which channel each alert goes to | `alert_route`, `route_alerts` |
| `discord.py` | Embeds, payloads and file uploads to webhooks | `DiscordNotifier` |
| `card_context.py`, `pricing.py` | Card context line (R7); SPXW price context | |
| `status.py` | Startup, scan failure and recovery notices | `StatusReporter` |
| `daily_report.py` | 16:05 ET flow report | `DailyOptionsReport` |
| `outcomes.py` | Alert log and outcome prices at 15m/30m/1h/close/1d/5d (R1, R20.1) | `AlertLog`, `OutcomeTracker` |
| `peak_prices.py` | Highest option price after each alert | `PeakFiller` |
| `performance_report.py` | 16:30 ET scorecard; schedule helper | `payload`, `ScorecardSchedule` |
| `pdf_report.py` | Full end-of-day PDF | `write_report` |
| `oi_confirmation.py` | Next-morning open interest check (R8) | `OpenInterestCheck` |
| `tape.py` | Records what each scan saw (R15.1) | `TapeWriter`, `to_row`, `read_tape` |
| `replay.py` | Re-runs a taped day under any settings (R15.2) | `replay_day`, `with_live_prices` |
| `calibration.py` | Friday calibration card (R16) | `payload`, `suggestions` |
| `premarket*.py` | AI pre-market and opening briefs | `PremarketWorker` |

---

## 3. Runtime: the main loop and its schedule

`Scanner.run()` is a single loop. Each pass runs the jobs that are due, then scans if the market
is open, then sleeps `UOA_POLL_SECONDS` (60). Timed jobs remember the last day they ran in small
state files, so a restart never posts twice.

```mermaid
flowchart TD
    start([Scanner started<br/>post to #scanner-status]) --> loop
    loop[Loop pass, now in ET] --> d1{16:05 flow report due?}
    d1 -- yes --> r1[Post daily flow report<br/>#daily-recap]
    d1 -- no --> d2
    r1 --> d2{Earnings calendar stale?}
    d2 -- yes --> r2[Refresh on background thread]
    d2 -- no --> d3
    r2 --> d3[Fill due outcome prices<br/>15m · 30m · 1h · close · 1d · 5d]
    d3 --> d4{16:30 scorecard due?}
    d4 -- yes --> r4[Fill peaks · post scorecard · upload PDF]
    d4 -- no --> d5
    r4 --> d5{09:00 OI check due?}
    d5 -- yes --> r5[Next-day open interest card<br/>#follow-ups]
    d5 -- no --> d6
    r5 --> d6{Friday 16:45 calibration due?}
    d6 -- yes --> r6[Replay the week on a background thread<br/>post calibration card]
    d6 -- no --> mk
    r6 --> mk{Market open?}
    mk -- no --> sleep5[Sleep up to 5 min] --> loop
    mk -- yes --> scan[scan_and_report → run_once]
    scan --> sleep[Sleep 60 s] --> loop
```

| Time (ET) | Job | Channel | State file |
|---|---|---|---|
| Every pass | Outcome prices for due horizons | — | `alert_log.jsonl` |
| 09:00 weekdays | Open interest confirmation (R8) | #follow-ups | `oi_check_state.json` |
| 09:30–16:00 | Scan every ~60 s | alert channels, #sentiment | many (§9) |
| 16:05 | Daily flow report | #daily-recap | `daily_options_report.json` |
| 16:30 | Scorecard + PDF (peaks filled first) | #daily-recap | `scorecard_state.json` |
| Fri 16:45 | Weekly calibration (R16) | #daily-recap | `calibration_state.json` |
| Daily | Earnings calendar refresh | — | `earnings_calendar.json` |

Background threads are used only for slow, non-urgent work (earnings refresh, weekly replays), so
scans are never delayed. Each guards against starting twice.

---

## 4. One scan, step by step

`run_once()` is the heart of the system. It turns ~40,000 contracts into a handful of cards.

```mermaid
flowchart TD
    A[Fetch option chains for the universe<br/>SchwabClient.option_snapshots] --> B[Relative volume per ticker:side<br/>R6]
    B --> C[Put/call shift check<br/>R11 → #sentiment]
    C --> D{For each contract}
    D --> E[RollingState: record snapshot,<br/>5-minute volume delta, IV change]
    E --> F{Worth taping?}
    F -- yes --> G[Add tape row]
    F --> H[evaluate_contract<br/>score · severity · confirmations]
    G --> H
    H -- no alert --> D
    H -- filter_reason set<br/>stock-like / wide spread --> I[Log as filtered]
    H -- alert --> J[Add earnings tag]
    J --> D
    D -- done --> K[Write tape · save rolling state]
    K --> L[Hold back spread / roll /<br/>ratio-spread legs · R12.5, R19]
    L --> M[Record for daily report]
    M --> N[Cluster nearby strikes · R5]
    N --> O[Card premium floor + once-a-day<br/>contract dedupe]
    O --> P[Ticker:side cooldown<br/>whales exempt]
    P --> Q[select_alerts<br/>whales first, strongest per direction]
    Q --> R[Daily card budget · R14.2<br/>over budget → filtered]
    R --> S[Route to channels]
    S --> T[Send cards, 3 per post]
    T --> U[Spend budget · log sent ·<br/>mark dedupe]
```

Every alert that is dropped for a *reason* (stock-like, wide spread, spread leg, ratio spread,
over budget) is written to the alert log with `route: "filtered"` and its `filter_reason`, so the
reports can show whether the filters removed losers or winners. Alerts dropped for being too
small or already sent are not logged.

---

## 5. Scoring and severity

`rules.evaluate_contract(snapshot, volume_delta_5m, thresholds, rel_volume, iv_change)` returns an
`Alert` or `None`.

**Inputs per contract:** volume, open interest, mark, bid/ask, last print, Greeks, IV, DTE; the
5-minute volume delta; the ticker's relative volume; the 5-minute IV change.

**Estimated premium** = mark × 5-minute volume delta × 100.

**Score** (points add up; `UOA_MIN_SCORE` to alert):

| Signal | Points |
|---|---|
| vol/OI ≥ unusual / very unusual / extreme (2, 4, 7) | +1 each (skipped on 0DTE when R21 is on) |
| premium ≥ large / major / whale | +1 each |
| 5-minute volume above the group's minimum | +1 |
| longer-dated high premium; longer-dated volume over OI | +2; +1 |
| zero open interest with heavy volume | +1 |
| ticker volume ≥ 3× its normal (R6) | +1 |
| IV up ≥ 2 pts with a volume burst, not 0DTE (R9) | +1 |
| last print at/above ask / at/below bid (R2) | +1 / −1 |

**Severity:** EXTREME if premium ≥ the group's extreme-whale floor, or vol/OI ≥ 7 with score ≥ 5;
HIGH at score ≥ 6 or whale premium; UNUSUAL at score ≥ 4 or major premium; else WATCH.
Then three caps apply in order:

```mermaid
flowchart LR
    s[severity_for] --> w{Long-dated whale<br/>and below HIGH?} -- yes --> h1[HIGH]
    w -- no --> c{UOA_REQUIRE_AGGRESSOR<br/>and not bought?}
    h1 --> c
    c -- yes, was EXTREME --> h2[HIGH]
    c -- no --> x{EXTREME?}
    h2 --> done
    x -- yes --> k{Confirmations ≥ 2?<br/>R14.1}
    k -- no --> h3[HIGH + reason]
    k -- yes --> e[EXTREME]
    x -- no --> done([final severity])
    h3 --> done
    e --> done
```

The four R14.1 confirmations: bought at ask; ticker volume above normal; IV rising (not 0DTE);
vol/OI ≥ 7 (not 0DTE when R21 is on).

**Ticker groups.** `Settings.thresholds_for(symbol)` returns one of three `Thresholds` sets:
single stocks, index ETFs (higher volume floors, min score 4), mega ETFs such as SPY/QQQ (higher
again, min score 5, larger premium tiers). Groups are derived from the base with `replace`, so a
new threshold reaches every group unless a group overrides it.

---

## 6. Filters, selection and delivery

**Filters** (`filters.py`), each a logged `filter_reason`:

| Reason | Rule | Req |
|---|---|---|
| `stock_like` | Deep in the money, extrinsic value under 10%: premium is mostly stock | R12 |
| `wide_spread` | Bid/ask spread over 40% of mid and over $0.10 | R12 |
| `spread` | Opposite leg, same ticker and call/put, sizes within 10%, same expiry or same strike ≤14 days apart | R12.5 |
| `ratio_spread` | Opposite leg on one expiry, one size twice the other (off by default) | R19 |
| `over_budget` | Daily card budget used up for this severity | R14.2 |

**Selection** (`select_alerts`): whales first (largest premium, at most
`UOA_MAX_WHALES_PER_CYCLE`), then the strongest alert per ticker:side by `alert_rank`
(severity, cluster over single, 5-minute volume, premium, vol/OI).

**Budget** (`card_budget.py`): `UOA_DAILY_CARD_BUDGET` cards a day (60). WATCH and UNUSUAL may use
the first 50%, HIGH 80%, EXTREME all of it, so late strong flow still has room.

**Routing** (`channels.py`), first match wins:

```mermaid
flowchart LR
    a[Alert] --> w{Long-dated whale?} -- yes --> W[#whales]
    w -- no --> z{0DTE?} -- yes --> Z[#0dte]
    z -- no --> e{Earnings before expiry?} -- yes --> E[#earnings]
    e -- no --> i{Index symbol?} -- yes --> I[#index-flow]
    i -- no --> M[#unusual-options]
```

**Cards** (`discord.py`): up to 3 alerts per post. Each card shows severity, contract, premium
tier, 5-minute volume, vol/OI, trade side, bid/ask/spread (R13), the context line (R7), the
earnings tag (R10) and the reasons. A route without a webhook falls back to the main channel.

---

## 7. Outcomes and the feedback loop

The scanner measures itself, and the measurements drive the next round of tuning.

```mermaid
flowchart LR
    sent[Cards sent +<br/>filtered alerts] --> log[(alert_log.jsonl)]
    scan[Every scan] --> tape[(tape/YYYY-MM-DD.jsonl.gz)]
    log --> oc[OutcomeTracker<br/>15m · 30m · 1h · close · 1d · 5d]
    oc --> log
    log --> pk[PeakFiller<br/>price history]
    pk --> log
    log --> sc[16:30 scorecard + PDF]
    log --> oi[09:00 OI confirmation]
    log --> or[outcome_report CLI]
    tape --> rp[replay CLI<br/>any settings]
    log --> rp
    rp --> cal[Friday calibration card<br/>suggested settings]
    sc --> human([Owner decides settings<br/>and requirements])
    cal --> human
    or --> human
    human -- env vars / code --> sent
```

- **Outcome prices.** For each logged alert, `OutcomeTracker.update` fills each horizon once it's
  due, with one batched quote request for underlyings and one for option marks. A reading is
  kept only if taken within 5 minutes of its time (15m, 30m) or 20 minutes (longer horizons),
  else the horizon is marked `missed`.
- **Peak.** The highest option price after the alert, from minute candles, filled before the
  scorecard. The scorecard reports both peak (best case) and close (realistic).
- **Tape and replay.** The tape holds every contract that moved enough to matter, with the delta,
  IV change and relative volume the scan used. `replay_day` builds a `Scanner` with stand-ins for
  data and Discord, sets its clock to each taped scan, and calls the real `run_once`. Replay
  therefore can't drift from live logic. Prices for replayed contracts come from the live log.
- **Calibration.** On Fridays, the week's tapes are replayed with one setting changed at a time
  (card budget, EXTREME confirmations, spread tolerance). The card suggests the value that meets
  both goals (20–60 cards a day, EXTREME under 10%) with the best close win rate. It never
  changes settings.

---

## 8. Data model

```mermaid
classDiagram
    class OptionContract {
        symbol: str
        option_symbol: str (OSI)
        expiration: date
        strike: float
        side: OptionSide
        dte: int
    }
    class OptionSnapshot {
        contract: OptionContract
        volume: int
        open_interest: int
        mark: float
        underlying_price: float
        timestamp: datetime
        bid, ask: float
        last_trade_price, last_trade_time
        delta, gamma, implied_vol
        vol_oi() float
    }
    class Alert {
        alert_type: contract | ticker
        severity: Severity
        snapshot: OptionSnapshot
        reasons: list~str~
        volume_delta_5m: int
        estimated_premium: float
        trade_side: TradeSide
        filter_reason: str
        long_dated_whale: bool
        members: list~Alert~ (cluster)
        rel_volume, iv_change
        catalyst: str
    }
    class Severity {
        WATCH
        UNUSUAL
        HIGH
        EXTREME
    }
    class TradeSide {
        BUY
        LEAN_BUY
        LEAN_SELL
        SELL
        UNKNOWN
    }
    OptionSnapshot --> OptionContract
    Alert --> OptionSnapshot
    Alert --> Severity
    Alert --> TradeSide
    Alert --> "0..*" Alert : members
```

All model objects are frozen dataclasses. Code that changes an alert makes a copy with
`dataclasses.replace` (for example, setting `filter_reason` or downgrading severity), so nothing
upstream sees a mutated alert.

**Alert log record** (`alert_log.jsonl`, one JSON object per line): `id`, `sent_at`, `route`
(channel or `filtered`), `filter_reason`, ticker/strike/side/expiration/dte, `severity`,
`trade_side`, `estimated_premium`, volume, open interest, `vol_oi`, `rel_volume`, IV and IV
change, `catalyst`, cluster info, underlying price, option bid/ask/mark at alert time, and
`outcomes` (`{horizon: {at, underlying, option} | "missed"}`), plus `peak` once filled.

**Tape row** (gzip JSONL per day): scan time, the snapshot fields needed to rebuild an
`OptionSnapshot`, the 5-minute delta, IV change and relative volume.

---

## 9. Persistent state

Everything lives in `DATA_DIR` (`data/live` in production, git-ignored). The alert log, Schwab
tokens, earnings calendar and volume baseline save through a temp file and `os.replace`, so a
crash leaves the old or the new file, never half of one. The smaller per-day files (dedupe state,
card budget, job schedules) are written in place; an unreadable one is treated as empty, which at
worst allows a repeat post or a re-run job that day.

| File | Owner | Holds | Lifetime |
|---|---|---|---|
| `option_volume_baseline.json` | `RollingState` | Recent snapshots per contract for 5-minute deltas | ~15 min window |
| `alert_state.json` | `AlertDeduper` | Last post per contract and per ticker:side | per day / cooldown |
| `card_budget.json` | `CardBudget` | Cards used today | per day |
| `ticker_volume_history.json` | `VolumeBaseline` | Ticker:side volume by time of day | needs 5 days |
| `alert_log.jsonl` | `AlertLog` | Every sent and filtered alert with outcomes | permanent |
| `tape/YYYY-MM-DD.jsonl.gz` | `TapeWriter` | What each scan saw | `UOA_TAPE_KEEP_DAYS` (30) |
| `earnings_calendar.json` | `EarningsCalendar` | Next earnings date per ticker | refreshed daily |
| `put_call_state.json` | `ShiftAlerts` | Put/call shifts already posted | per day |
| `daily_options_report.json` | `DailyOptionsReport` | Day's flow for the 16:05 report | per day |
| `*_state.json` (scorecard, oi_check, calibration) | `ScorecardSchedule` | Last date each job ran | per day |
| `reports/*.pdf` | `pdf_report` | Daily PDF reports | permanent |

---

## 10. External integrations

**Schwab.** `SchwabClient.get` sends every request through one `RequestPacer` (default 0.5 s
apart). The access token comes from the shared helix-schwab-auth broker through
`HelixReaderClient` (credentials in `HELIX_AUTH_CREDENTIALS_FILE`), read fresh for each request. A 401
retries once with a freshly read token, then fails with a `broker-login` hint; a 429 waits for
`Retry-After` and retries. The scanner holds no Schwab keys and never calls the OAuth token
endpoint, so it can't rotate the refresh token out from under the other trading tools.
Chains are fetched per symbol after one batched quote for spot prices, and are trimmed to strikes within `UOA_STRIKE_RANGE_PCT` (10%) of spot
and `UOA_MAX_DTE` (60) days. SPX is fetched as `$SPX` and limited to SPXW weeklies; delayed SPX
data is rejected.

**Schwab authorization.** One `schwab-auth broker` process owns the Schwab developer app for every
trading tool: it runs OAuth, refreshes tokens and serves short-lived access tokens on loopback. The
scanner is a registered read-only app (`schwab-auth register-app unusual-options-scanner
--read-only`). When the broker needs consent, the operator runs `schwab-auth broker-login`; the
scanner picks up the new token on its next request with no restart.

**Discord.** `DiscordNotifier` posts embeds (`send_group`, `send_payload`) and files
(`send_file`). Webhook URLs come only from env vars and are never logged.

**Nasdaq.** Public earnings calendar, fetched day by day up to `UOA_EARNINGS_HORIZON_DAYS` (45)
ahead, on a background thread.

**OpenAI** (pre-market worker only). Builds a brief from `prompts/premarket_brief.md` and
`prompts/opening_watch.md`, splits it to Discord's message limit and posts it.

---

## 11. Configuration

`config.load_settings()` reads every setting from environment variables once at startup, so a
change needs a restart. `.env.example` lists them all; the requirements doc's settings table maps
each to its requirement.

```mermaid
flowchart LR
    env[(.env / Railway variables)] --> ls[load_settings]
    ls --> S[Settings<br/>mode · universe · channels ·<br/>budget · schedules · features]
    ls --> T[Thresholds base]
    T -- replace --> TE[Index ETF thresholds]
    TE -- replace --> TM[Mega ETF thresholds]
    S --> tf[thresholds_for symbol]
    T & TE & TM --> tf
```

Feature switches that are off by default until measured: `UOA_RATIO_SPREADS_ENABLED` (R19),
`UOA_0DTE_IGNORE_VOL_OI` (R21), `UOA_REQUIRE_AGGRESSOR`. Replay's `--set NAME=VALUE` patches the
environment and reloads settings, so any setting can be tested on tape without a restart.

---

## 12. Failure handling

| Failure | Handling |
|---|---|
| A scan raises | Logged; a notice goes to #scanner-status; the loop continues. A recovery notice follows the next good scan |
| Schwab 401 | One token refresh (under the file lock, skipped if another process already refreshed) and retry |
| Schwab 429 | Wait for `Retry-After`, retry |
| One option symbol fails a quote | Underlying and option quotes are separate requests, so the other still fills |
| Outcome price unavailable | Retried while the horizon's window is open, then marked `missed` |
| Discord post fails | That card's dedupe and budget aren't updated, so it can go out on a later scan |
| Scorecard, PDF, OI check, calibration fail | Logged; the scorecard is independent of the PDF; failed jobs retry on the next pass |
| Unreadable alert log line | Skipped with a warning |
| Tape write fails (disk) | Logged; the scan continues |

---

## 13. Deployment and operation

```mermaid
flowchart LR
    subgraph local[Mac]
        broker[schwab-auth broker<br/>launchd, loopback :8793]
        term[Terminal tab<br/>uv run --env-file .env<br/>python -m app.main]
    end
    broker -- access token --> term
    term --> data1[(data/live)]
```

- **Run live:** `uv run --no-project --env-file .env -- .venv/bin/python -m app.main`
- **Mock:** `SCANNER_MODE=mock UOA_MOCK_CYCLES=2 DATA_DIR=<tmp> python -m app.main` (no network)
- **Tools:** `python -m app.replay DAY [--set NAME=VALUE] [--compare]`,
  `python -m app.calibration [FRIDAY]`, `python -m app.outcome_report`,
  `python -m app.pdf_report DAY`
- **Restart** after changing settings or code (settings are read at startup). Timed jobs are
  idempotent per day, so restarts never double-post.
- Setup guides: [LOCAL_SETUP.md](LOCAL_SETUP.md), [RAILWAY_SETUP.md](RAILWAY_SETUP.md).

Dependencies are deliberately small: `requests`, `reportlab` and `helix-schwab-auth` (the shared
token reader, pinned to a reviewed commit), plus the standard library. Live mode must run on the
broker's machine, since the broker listens on loopback only; Railway now hosts only the pre-market
cron services.

---

## 14. Testing

`python -m unittest discover -s tests` runs ~350 tests in under a second, with no network.

- **Unit:** each rule, filter, schedule and report on hand-built snapshots and records.
- **Scanner:** `Scanner.__new__` with mocked data, notifiers and state to test `run_once` paths
  (routing, budget, spread hold-back, tape).
- **End to end:** replay runs the real `run_once` over synthetic tapes; mock mode runs the whole
  loop. `test_schwab_token` checks the shared-token path with a mocked reader, including that no
  request ever reaches the OAuth token endpoint.

---

## 15. Design decisions

| Decision | Why | Trade-off |
|---|---|---|
| One process, one loop | Simple to run and reason about; scans are I/O-bound and paced anyway | Slow jobs need background threads |
| Files, not a database | No infrastructure; easy to inspect and back up | One host only; the alert log is rewritten whole on each outcome update |
| Frozen dataclasses, copy on change | No hidden side effects between scan stages | A little more allocation |
| Log filtered alerts with a reason | Every filter can be judged by outcomes | Larger alert log |
| Replay drives the real `run_once` | Replay can never drift from live logic | Replay needs stand-ins and an injectable clock |
| Score at the close, not just the peak | The peak flatters everything, 0DTE most | Close understates short holds; R20 adds 15m/30m |
| New features ship off, then get measured | Dec 11 showed rules that look right can point the wrong way | Slower to turn things on |
| Daily card budget by severity | Keeps the channel readable; strong late flow still gets through | Some good alerts are held back |
| Settings via env vars only | One mechanism for local, Railway and replay | Changes need a restart |
