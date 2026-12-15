# User Guide

How to read and use what the scanner posts in the Helix Options Terminal Discord server, one
requirement at a time. It is written for the people reading the channels and the person tuning
the scanner. For how the code is built, see [Architecture](ARCHITECTURE.md); for why each
requirement exists and the numbers behind it, see [Signal quality requirements](SIGNAL_REQUIREMENTS.md).

Updated 2026-12-12 (through PR #33).

Every card is market data, not a trade recommendation. Bought/sold labels are estimates from the
last print against the quote, and "cluster" cards are inferred from a chain snapshot, not seen
on the exchange tape.

## Contents

1. [Quick start](#1-quick-start)
2. [Your trading day with the scanner](#2-your-trading-day-with-the-scanner)
3. [Reading an alert card](#3-reading-an-alert-card)
4. [Severity: WATCH, UNUSUAL, HIGH, EXTREME](#4-severity-watch-unusual-high-extreme)
5. [Requirements, one by one](#5-requirements-one-by-one)
6. [Changing a setting safely](#6-changing-a-setting-safely)
7. [Command-line tools](#7-command-line-tools)
8. [Settings reference](#8-settings-reference)
9. [FAQ and troubleshooting](#9-faq-and-troubleshooting)

---

## 1. Quick start

- **Want the highest-conviction flow?** Watch #whales and EXTREME cards (blue). EXTREME needs at
  least two independent confirmations, not just size ([R14](#r14-severity-that-means-something-and-a-daily-card-budget)).
- **Trading 0DTE?** Read #0dte, but know that on Dec 11 the median 0DTE card was −70% by the
  close after a +43% median peak. Treat 0DTE cards as short-lived ([R20](#r20-0dte-cards-fade-by-the-close)).
- **Want to know if yesterday's flow was real?** The 09:00 ET card in #follow-ups lists the
  contracts whose open interest rose, which means new positions were opened ([R8](#r8-next-day-open-interest-confirmation)).
- **Want to know how the scanner is doing?** The 16:30 ET scorecard in #daily-recap scores every
  card of the day, and the Friday 16:45 ET calibration card scores the week ([R1](#r1-alert-outcome-tracking), [R16](#r16-weekly-calibration-card)).
- **Something looks broken?** Check #scanner-status ([R13](#r13-channel-layout-and-no-duplicate-posts)).

## 2. Your trading day with the scanner

All times are Eastern.

| Time | What happens | Channel |
|---|---|---|
| 09:00 | Open interest check on the previous session's cards | #follow-ups |
| 09:30–16:00 | Scans every 60 seconds; alert cards as flow qualifies | #whales, #0dte, #earnings-flow, #index-flow, #unusual-options |
| From 10:00 | Put/call ratio shift cards, at most once per ticker and direction a day | #sentiment |
| 16:05 | Daily options flow report: top call and put volume, long-dated $1M+ activity | #daily-recap |
| 16:30 | Signal scorecard and the PDF report | #daily-recap |
| Fri 16:45 | Weekly calibration card | #daily-recap |
| Any time | Scanner started, scan failed (once an hour per error type), scans recovered | #scanner-status |

## 3. Reading an alert card

A single-contract card looks like this (values are illustrative):

```text
Unusual CALL activity - NVDA                      ← title
Green Calls | HIGH                                ← side and severity

Contract      NVDA 12/19 150C | 7DTE
Volume / OI   4,210 / 1,050        Vol/OI  4.01x
Underlying    $146.20              Estimated Activity  $612,000
Bid / Ask     💵 Bid $2.00 / Ask $2.10 · spread 5%
Context       2.6% OTM · Δ +0.32 · IV +3.1 · NVDA -1.8% today · 🟢 bought at ask (est.) · 3.4× normal · 📅 earnings in 3d (after close)
ToS Symbol    .NVDA261219C150
Market data alert only. Not a trade recommendation.
```

| Part | Meaning |
|---|---|
| Colour | Green = calls, red = puts, blue = EXTREME (either side) |
| DTE | Days to expiry. 0DTE expires today |
| Volume / OI | Today's volume against open interest. OI is last night's count, so it doesn't include today's opening trades |
| Vol/OI | Volume divided by open interest. Above 2× is unusual, 4× very unusual, 7× extreme |
| Estimated Activity | New volume in the last 5 minutes × the mark × 100: an estimate of the money that just traded |
| Bid / Ask | The quote and its width. A wide spread means the "price" is soft |
| Context | See the table below. Any part with missing data is left out |
| ToS Symbol | Paste into thinkorswim to pull up the contract |

The context line, part by part:

| Piece | Example | Meaning | Req |
|---|---|---|---|
| Moneyness | `2.6% OTM`, `ATM` | Strike distance from spot; within 0.1% reads ATM | R7 |
| Delta | `Δ +0.32` | Rough chance of finishing in the money, and share-equivalent exposure | R7 |
| IV change | `IV +3.1` | Implied volatility points over the last 5 minutes (not shown on 0DTE) | R9 |
| Underlying move | `NVDA -1.8% today` | Stock move since yesterday's close | R7 |
| Trade side | `🟢 bought at ask (est.)` | Where the last print hit the quote | R2 |
| Volume vs normal | `3.4× normal` | This ticker's same-side volume against its own 20-day normal for this time of day | R6 |
| Earnings | `📅 earnings in 3d (after close)` | Earnings on or before this contract's expiry | R10 |

Other card types:

- **Cluster card** (`🧩 3-strike cluster (est.) · 145C-155C · 7 DTE`): several nearby strikes on
  one ticker and side qualified in the same scan. Volume, OI and premium are combined; the quote
  shown is the lead (largest) strike's ([R5](#r5-sweep-and-cluster-detection)).
- **LONG-DATED** in the header: a long-dated whale ([R3](#r3-long-dated-whales-need-unusualness)).
- **SPX cards** show an "SPXW price context" line instead of Bid / Ask: a nearby quote or print,
  not an identified fill.
- **Multi-ticker card** (`Unusual Options · NVDA, AMD`): several alerts from one scan in one
  embed, each as a short block with 🔥 marking EXTREME.

## 4. Severity: WATCH, UNUSUAL, HIGH, EXTREME

Each contract gets points; the points and the premium set the severity. A contract needs at
least 3 points (`UOA_MIN_SCORE`) to alert at all, and a card needs more than $150K of estimated
activity to be posted.

**Points (stock defaults; index ETFs and SPX use their own group thresholds):**

| Points | When |
|---|---|
| +1 | Volume ≥ 500 (≥ 350 on 0DTE) |
| +1 / +1 / +1 | Vol/OI ≥ 2×, ≥ 4×, ≥ 7× (cumulative) |
| +1 / +1 / +1 | Estimated activity ≥ $100K, ≥ $500K, ≥ $1M (cumulative) |
| +1 | 5-minute volume jump ≥ 600 (≥ 350 on 0DTE) |
| +2 | More than 7 DTE with ≥ $1M premium |
| +1 | More than 7 DTE, vol/OI ≥ 2× and volume ≥ 250 |
| +1 | Volume ≥ 2× the minimum on zero open interest |
| +1 | Ticker volume ≥ 3× its normal ([R6](#r6-volume-against-its-own-normal)) |
| +1 | IV up ≥ 2 points during a volume burst ([R9](#r9-implied-volatility-change)) |
| +1 / −1 | Last print at the ask / at the bid ([R2](#r2-trade-side-bought-vs-sold)) |

**Severity:**

| Severity | Rule | How to read it |
|---|---|---|
| EXTREME | ≥ $2M premium, or vol/OI ≥ 7× with ≥ 5 points, **and** at least 2 confirmations | The strongest the scanner gets. Still a fraction of these fail |
| HIGH | ≥ $1M premium or ≥ 6 points, or an EXTREME that lacked confirmations | Big and notable |
| UNUSUAL | ≥ 4 points or ≥ $500K premium | Worth a look |
| WATCH | Everything else that qualified | Context, not a call to action |

The EXTREME confirmations are: bought at the ask; ticker volume ≥ 3× normal; IV rising during the
burst; vol/OI ≥ 7× (the last one is skipped on 0DTE when [R21](#r21-voloi-isnt-new-positions-on-0dte) is on).

---

## 5. Requirements, one by one

Each section says what the requirement does for you, what you see, what to do with it, its
settings, and its status. Status is one of: **Live**, **Built, off** (works, switched off until
measured), **Proposed** (not built), or **Resolved** (no change needed).

### R1: Alert outcome tracking

**Status:** Live.

**What it does for you:** every posted card is recorded and later scored, so you can tell which
kinds of cards actually work instead of guessing.

**What you see:**
- The 16:30 ET **Signal Scorecard** in #daily-recap: the day's card count, results at the
  option's peak, at the close and after 1 hour, P&L for one contract each and for $1,000 per
  signal, breakdowns by severity, channel, call/put and trade side, and the 3 best and 3 worst.
- A **PDF report** of the same day, posted alongside.
- "Filtered out (not sent)" lines, which score the signals the filters held back. If filtered
  signals do better than sent ones, a filter is hurting you.

**How to use it:**
- Trust the **close** line more than the **peak** line. Peak is the best price seen after the
  alert, which no one reliably captures.
- Compare groups, not single cards: "EXTREME at close" against "HIGH at close", or "bought" against
  "sold".
- "Not measured (no quote)" counts cards the scanner couldn't price later.

**Settings:** none. Data lives in `data/live/alert_log.jsonl`.

### R2: Trade side (bought vs sold)

**Status:** Live.

**What it does for you:** tells you whether the flow most likely **bought** (paid the ask) or
**sold** (hit the bid). Buying a call and selling a call are opposite bets.

**What you see:** in the context line:

| Label | Meaning |
|---|---|
| 🟢 bought at ask (est.) | Last print at or above the ask. +1 point; counts as an EXTREME confirmation |
| 🟢 leans bought (est.) | Last print above the midpoint |
| 🔴 leans sold (est.) | Last print below the midpoint |
| 🔴 sold at bid (est.) | Last print at or below the bid. −1 point |
| *(nothing)* | Unknown: no print, or the last print is more than 5 minutes old |

**How to use it:** a big **sold** call is often premium selling (bearish or neutral), not a bullish
bet. "(est.)" matters: it is one print against one quote, not the whole order.

**Settings:** `UOA_REQUIRE_AGGRESSOR` (default `false`). When `true`, flow not seen bought can't be
a whale or EXTREME.

### R3: Long-dated whales need unusualness

**Status:** Live.

**What it does for you:** surfaces big money placed weeks out, which is more likely to be
positioning than a day trade, without spamming you with every large trade in a liquid name.

**What you see:** cards marked **LONG-DATED** in #whales. A whale is 21–60 DTE, at least $1M of
estimated activity, and vol/OI ≥ 1.0 (or zero open interest, meaning it's all new). Whales are at
least HIGH.

**How to use it:** check the next morning's open interest check (R8); a whale that opened new
positions is the strongest version of this signal.

**Settings:** `UOA_LONG_DTE_WHALE_MIN_VOL_OI` (1.0), `UOA_MAX_WHALES_PER_CYCLE` (3 per scan,
largest premium first).

### R4: Consistent premium tiers

**Status:** Live.

**What it does for you:** "large / major / whale / extreme" mean the same thing everywhere, and
SPX/SPY/QQQ use their own bigger tiers, so an index whale isn't the same as a stock whale.

**What you see:** nothing new on cards; it keeps scoring and reports consistent.

**Settings:** the `UOA_PREMIUM_*` values and their mega-ETF versions. Tiers that don't increase
stop the scanner at startup with a clear error.

### R5: Sweep and cluster detection

**Status:** Live.

**What it does for you:** one card instead of five when someone buys a strip of nearby strikes.

**What you see:** a `🧩 N-strike cluster (est.)` card with the strike range and combined volume,
OI and premium. Clusters need 3+ qualifying strikes on one ticker and side, strikes within 2.5% of
each other, and expiries within 14 days. A group that mixes bought and sold legs isn't combined:
that is a spread, not a one-way bet.

**How to use it:** a cluster is a stronger directional statement than one strike. The Bid / Ask
line is the lead strike's. "(est.)": the scanner can't see real exchange sweeps.

**Settings:** `UOA_CLUSTER_MIN_CONTRACTS` (3), `UOA_CLUSTER_MAX_STRIKE_GAP_PCT` (0.025).

### R6: Volume against its own normal

**Status:** Live (needs 5 complete days of history; history started Dec 11, so it works from
about Dec 18).

**What it does for you:** 5,000 contracts is a lot for one stock and nothing for another. This
compares each ticker with itself.

**What you see:** `3.4× normal` on the context line, when this ticker's call (or put) volume is
that multiple of its 20-day average for this time of day. At 3× or more it adds a point and
counts as an EXTREME confirmation.

**Settings:** `UOA_REL_VOLUME_MIN` (3.0).

### R7: Card context line

**Status:** Live.

**What it does for you:** the facts you'd otherwise look up, on the card: where the strike sits,
delta, how the stock is moving, trade side, volume vs normal and earnings. See [section 3](#3-reading-an-alert-card).

**Settings:** none.

### R8: Next-day open interest confirmation

**Status:** Live.

**What it does for you:** answers "was that flow opening new positions, or just closing/churning?"
Open interest only updates overnight, so this is the earliest honest answer.

**What you see:** at 09:00 ET in #follow-ups, a card titled **Open interest check · signals from
…** that says "N of M signals look like new positions" and lists each contract that opened:
`🟢 NVDA 12/19 150C: OI +2,300 vs 4,210 traded → opening`. A contract opens when its OI rose by at
least half the volume seen at alert time.

**How to use it:** a contract that opened is a real position someone is holding. A big card whose
OI didn't rise was likely day trading or closing. Contracts that expired before the check are
recorded, not posted.

**Settings:** `UOA_OI_CHECK_ENABLED` (true), `UOA_OI_CHECK_HOUR` (9), `UOA_OI_CHECK_MINUTE` (0).

### R9: Implied volatility change

**Status:** Live.

**What it does for you:** buyers who pay up push IV higher. IV rising together with a volume burst
is a sign of urgent buying.

**What you see:** `IV +3.1` on the context line (the change over 5 minutes, in volatility points).
A rise of 2+ points during a volume burst adds a point and counts as an EXTREME confirmation.
Not shown on 0DTE, whose IV swings from expiry mechanics alone.

**Settings:** `UOA_IV_RISE_MIN` (2.0).

### R10: Catalyst tags

**Status:** Live (tags only; scoring decided by R17).

**What it does for you:** tells you when a contract will be alive through an earnings report,
which changes how to read it.

**What you see:** `📅 earnings in 3d (after close)` (or `today`, `tomorrow`) on the context line,
and those cards go to #earnings-flow. The calendar comes from Nasdaq's public earnings calendar,
loaded once a day.

**How to use it:** flow ahead of earnings can be informed positioning or a plain volatility bet;
the tag doesn't add points until R17 measures whether tagged flow does better.

**Settings:** `UOA_EARNINGS_ENABLED` (true), `UOA_EARNINGS_HORIZON_DAYS` (45).

### R11: Put/call ratio shift

**Status:** Live (needs 10 complete days of history).

**What it does for you:** a ticker-level read on sentiment, separate from individual contracts.

**What you see:** in #sentiment, a card such as `🔴 NVDA PUT/CALL SHIFT · PUT-HEAVY` with calls
and puts today and the time. Posted when today's put/call ratio is 2 or more standard deviations
from the ticker's last 20 days, both sides have at least 2,000 contracts, from 10:00 ET, at most
once per ticker and direction a day.

**How to use it:** use it as background for the contract cards on the same ticker. A put-heavy
shift plus bought puts is a consistent story; a put-heavy shift plus sold puts is not.

**Settings:** `UOA_PUT_CALL_ENABLED` (true), `UOA_PUT_CALL_MIN_Z` (2.0),
`UOA_PUT_CALL_MIN_VOLUME` (2000).

### R12: False-signal filters

**Status:** Live.

**What it does for you:** removes cards that look big but aren't directional bets.

**What it holds back (not posted, but logged and scored as "filtered"):**

| Filter | Why |
|---|---|
| Stock-like: time value under 10% of the price | Deep in-the-money options that trade like stock, often for dividend or financing reasons |
| Wide spread: bid/ask wider than 40% of the midpoint and more than $0.10 | The "price" and premium estimate can't be trusted |
| Spread leg (R12.5): a bought leg and a sold leg on one ticker and call/put, 5-minute volume within 10% of each other, on the same expiry or the same strike a few weeks apart | Two legs of one spread or roll, not two bets |

Missing data never filters a contract.

**How to use it:** watch the scorecard's "Filtered out" line. It shows whether held-back signals
did better than sent ones.

**Settings:** `UOA_MIN_EXTRINSIC_SHARE` (0.10), `UOA_MAX_SPREAD_PCT` (0.40),
`UOA_SPREAD_MAX_VOLUME_DIFF` (0.10).

### R13: Channel layout and no duplicate posts

**Status:** Live.

**What it does for you:** each alert appears once, in the channel that fits it, so you can mute
what you don't trade.

**Where alerts go (first match wins):**

1. #whales: long-dated whales
2. #0dte: contracts expiring today
3. #earnings-flow: cards tagged 📅
4. #index-flow: indexes and index/sector ETFs
5. #unusual-options: everything else

Ticker cards and reports have fixed channels: #sentiment (put/call shifts), #daily-recap (16:05
report, 16:30 scorecard and PDF, Friday calibration), #follow-ups (09:00 OI check),
#scanner-status (health).

**No repeats:** a contract is posted at most once per trading day, in one channel, however much it
keeps trading. A cluster is posted again only when it adds a strike not yet posted that day. Per
scan, at most three tickers are posted, with a 15-minute cooldown per ticker.

**Settings:** one `DISCORD_*_WEBHOOK` per channel. Only `DISCORD_UNUSUAL_OPTIONS_WEBHOOK` is
required; a channel without a webhook falls back to it, except #scanner-status, which is skipped.
`UOA_INDEX_FLOW_SYMBOLS` overrides the index list.

### R14: Severity that means something, and a daily card budget

**Status:** Live.

**What it does for you:** fewer, better cards. On Dec 11 the scanner sent 275 contracts and 52%
were EXTREME; the goals are 20–60 cards a day and EXTREME under 10%.

**What you see:**
- EXTREME only with 2+ confirmations ([section 4](#4-severity-watch-unusual-high-extreme)); an
  unconfirmed one shows as HIGH.
- At most 60 cards a trading day across all channels. WATCH and UNUSUAL may use the first half of
  the budget, HIGH the first 80%, EXTREME all of it, so late-day EXTREME flow still gets through.
  Held-back alerts are logged as filtered (`over_budget`).
- The scorecard's first line: `Cards: 48 (goal 20–60) · EXTREME 8% (goal under 10%)`.

**How to use it:** if the afternoon is quiet on a busy tape, the budget may be spent; the scorecard
shows it.

**Settings:** `UOA_EXTREME_MIN_CONFIRMATIONS` (2), `UOA_DAILY_CARD_BUDGET` (60; 0 turns it off).

### R15: Scan tape and replay

**Status:** Live.

**What it does for you:** every scan is recorded, so any setting change can be tested on real past
days before it goes live. Nothing is posted to Discord during a replay.

**How to use it:**

```bash
python -m app.replay 2026-12-11
python -m app.replay 2026-12-11 --set UOA_DAILY_CARD_BUDGET=40 --compare
```

`--compare` runs the day twice, with current settings and with your `--set` values, and prints
cards per severity, channel and route, the cards each run sent that the other didn't, and how the
held-back legs did at the close.

**Settings:** `UOA_TAPE_ENABLED` (true), `UOA_TAPE_KEEP_DAYS` (30). Tapes are in
`data/live/tape/`.

### R16: Weekly calibration card

**Status:** Live. First card Friday, Dec 18.

**What it does for you:** a weekly report card with suggested setting changes, tested on the
week's tape. It never changes a setting itself.

**What you see:** Fridays at 16:45 ET in #daily-recap, **Weekly Calibration · Dec 14 – Dec 18**
with: a per-day line; results at the close by severity, trade side and channel; held-back signals
by reason; and **Suggestions (replayed, not applied)** for the card budget (40/60/80), EXTREME
confirmations (1/2/3) and spread volume match (0.05/0.10/0.20). The current value wins ties.

**How to use it:** treat a suggestion as a lead, then check it yourself with `--compare` (R15)
before changing anything. It makes no suggestion with fewer than 3 days of tape, and a value
needs 50 measured signals to be suggested.

**Settings:** `UOA_CALIBRATION_ENABLED` (true), `UOA_CALIBRATION_HOUR` (16),
`UOA_CALIBRATION_MINUTE` (45). Preview any Friday with `python -m app.calibration 2026-12-18`.

### R17: Decide earnings scoring

**Status:** Proposed. Needs 10 trading days of tags (from Dec 14).

**What it will do:** compare close results for cards with and without the 📅 tag. If tagged flow
clearly does better, earnings before expiry becomes an EXTREME confirmation. Nothing changes for
you until then.

### R18: What to do with sold flow

**Status:** Proposed. Needs 10 trading days of outcomes.

**What it will do:** measure how sold flow (🔴 labels) does against bought flow, then choose: keep
it as today, label it "sold, likely premium selling", or move it to its own channel. Until then,
read 🔴 cards with R2's caveat.

### R19: Unequal-size multi-leg orders

**Status:** Built, off. Being counted on week-1 tape.

**What it will do for you:** hold back the legs of ratio spreads and butterflies: opposite legs on
one expiry where one traded twice the other's size. They are logged as `ratio_spread`.

**Settings:** `UOA_RATIO_SPREADS_ENABLED` (false). It is turned on only if the held-back legs did
no better at the close than the cards that stayed. Test with
`python -m app.replay DAY --set UOA_RATIO_SPREADS_ENABLED=true --compare`.

### R20: 0DTE cards fade by the close

**Status:** R20.1 live; R20.2–R20.4 proposed.

**What it does for you now:** on Dec 11, 0DTE cards peaked at a +43% median, were −22% after an
hour and −70% at the close (cards with 1+ DTE closed at −4%). If you act on a 0DTE card, plan the
exit; holding to the close has been the worst choice.

**What you see:** from Dec 14 the alert log records 15- and 30-minute prices, so the scorecard and
calibration card can show how fast 0DTE fades. Later steps may score 0DTE at 30 minutes, add the
measured fade to 0DTE cards, and test a late-day cutoff.

**Settings:** none yet.

### R21: Vol/OI isn't "new positions" on 0DTE

**Status:** Built, off. Being replayed on week-1 tape.

**What it will do for you:** a 0DTE contract's open interest is yesterday's count, so heavy
same-day trading in and out inflates vol/OI without anyone holding a new position. When on, 0DTE
contracts get no points from vol/OI and can't use it as an EXTREME confirmation. Cards still show
the ratio. Expect fewer 0DTE EXTREME cards.

**Settings:** `UOA_0DTE_IGNORE_VOL_OI` (false). Test with
`python -m app.replay DAY --set UOA_0DTE_IGNORE_VOL_OI=true --compare`.

### R22: Repeat posts

**Status:** Resolved by R13 (PR #22); no change.

Repeat posts of the same contract were the worst group on Dec 11 (median −66% at the close), and
R13's once-a-day rule already blocks them. Repeats whose severity went up did about as well as
first posts, not better, so they aren't let through. Reopened only if 10 trading days show
escalations clearly beating first posts.

### R23: Local signal dashboard

**Status:** Proposed. Planned after the Dec 18 reports.

**What it will do for you:** a page on your Mac, rebuilt after each scorecard, with every card of
the day and its results side by side: search and filter by ticker, severity, channel, DTE and
trade side, see whether OI opened, and chart results by group and the 0DTE fade from 15 minutes
to the close. Read-only, offline, nothing hosted.

### R24: Goldbach level distance

**Status:** Live. A tag to measure, not a signal: it never changes severity or filters a card.

**What you see:** the Context line ends with the nearest Goldbach level to the stock's price, e.g.
`📐 Goldbach RB 3% $493.29 (+1.34%) · PO3 243`. Read it as: the dealing range is 243 wide, the
nearest level is the rejection block at 3% of the range ($493.29), and spot is 1.34% above it.
The range is the largest power of 3 within 10% of the price, so $6000 uses 243, $600 uses 27 and
$180 uses 9. Stocks under $3 get no tag. Level names: RB rejection block (3/97), OB order block
(11/89), FVG fair value gap (17/83), LV liquidity void (29/71), BR breaker (41/59), MB mitigation
block (47/53), EQ equilibrium (50), Low/High the range edges.

**In the log:** every card records `goldbach_level`, `goldbach_distance_pct` and `goldbach_range`,
so after a few weeks the outcome reports can show whether cards near a level do any better.

---

## 6. Changing a setting safely

1. Find the setting in [section 8](#8-settings-reference).
2. Replay at least a few days with the new value:
   `python -m app.replay DAY --set NAME=VALUE --compare`.
3. If it helps, put `NAME=VALUE` in `.env`.
4. Restart the scanner. Settings are read at startup.
5. Watch the next scorecards and the Friday calibration card. Change one setting at a time, so
   you know which change did what.

## 7. Command-line tools

Run from the project folder.

| Command | What it does |
|---|---|
| `python -m app.main` | Runs the scanner |
| `python -m app.replay DAY [--set NAME=VALUE ...] [--compare]` | Replays a taped day; posts nothing |
| `python -m app.calibration [FRIDAY]` | Prints that week's calibration card |
| `python -m app.performance_report [DAY]` | Prints a day's scorecard |
| `python -m app.pdf_report [DAY] [OUT]` | Builds a day's PDF report |
| `python -m app.outcome_report [ALERT_LOG]` | Hit rate and median move by group |
| `SCANNER_MODE=mock UOA_MOCK_CYCLES=2 python -m app.main` | Off-hours test run on mock data |

## 8. Settings reference

| Setting | Default | Req | Effect |
|---|---|---|---|
| `UOA_MIN_SCORE` | `3` | Scoring | Points needed to alert |
| `UOA_REQUIRE_AGGRESSOR` | `false` | R2 | Only bought flow can be whale or EXTREME |
| `UOA_LONG_DTE_WHALE_MIN_VOL_OI` | `1.0` | R3 | Vol/OI a long-dated whale needs |
| `UOA_MAX_WHALES_PER_CYCLE` | `3` | R3 | Whale cards per scan |
| `UOA_CLUSTER_MIN_CONTRACTS` | `3` | R5 | Strikes needed for a cluster |
| `UOA_CLUSTER_MAX_STRIKE_GAP_PCT` | `0.025` | R5 | Max gap between clustered strikes |
| `UOA_REL_VOLUME_MIN` | `3.0` | R6 | "× normal" that earns a point |
| `UOA_OI_CHECK_ENABLED` / `_HOUR` / `_MINUTE` | `true` / `9` / `0` | R8 | Morning OI check |
| `UOA_IV_RISE_MIN` | `2.0` | R9 | IV points that earn a point |
| `UOA_EARNINGS_ENABLED` / `_HORIZON_DAYS` | `true` / `45` | R10 | Earnings tags |
| `UOA_PUT_CALL_ENABLED` / `_MIN_Z` / `_MIN_VOLUME` | `true` / `2.0` / `2000` | R11 | Put/call shift cards |
| `UOA_MIN_EXTRINSIC_SHARE` | `0.10` | R12 | Stock-like filter |
| `UOA_MAX_SPREAD_PCT` | `0.40` | R12 | Wide-spread filter |
| `UOA_SPREAD_MAX_VOLUME_DIFF` | `0.10` | R12.5 | Spread-leg size match |
| `DISCORD_*_WEBHOOK`, `UOA_INDEX_FLOW_SYMBOLS` | see README | R13 | Channels |
| `UOA_EXTREME_MIN_CONFIRMATIONS` | `2` | R14 | Confirmations EXTREME needs |
| `UOA_DAILY_CARD_BUDGET` | `60` | R14 | Cards a day; 0 = off |
| `UOA_TAPE_ENABLED` / `UOA_TAPE_KEEP_DAYS` | `true` / `30` | R15 | Scan tape |
| `UOA_CALIBRATION_ENABLED` / `_HOUR` / `_MINUTE` | `true` / `16` / `45` | R16 | Friday card |
| `UOA_RATIO_SPREADS_ENABLED` | `false` | R19 | Hold back ratio legs |
| `UOA_0DTE_IGNORE_VOL_OI` | `false` | R21 | Ignore vol/OI on 0DTE |
| `UOA_CORE_UNIVERSE`, `UOA_IN_PLAY` | see README | Universe | Tickers scanned |

## 9. FAQ and troubleshooting

**Why didn't a big trade I saw elsewhere get a card?** Most likely one of: it was under the $150K
card floor or 3 points; a filter held it back (R12); the contract was already posted today (R13);
the ticker was in its 15-minute cooldown; the day's budget was spent (R14); or it's outside the
scanned strikes (within 10% of spot, up to 60 DTE). Filtered ones still appear in the scorecard's
"Filtered out" line.

**Why is a huge trade only HIGH?** EXTREME needs two confirmations (R14). The context line shows
which ones it had.

**Why is there no "× normal" on cards?** R6 needs 5 complete days of history; it starts working
around Dec 18.

**A card says bought, but the stock fell. Was it wrong?** The label says where the last print hit
the quote, not who was right. Use the scorecard and the OI check to judge groups of cards.

**Nothing has posted for a while.** Check #scanner-status: a 🔴 Scan failed notice names the error
and a ✅ Scans recovered notice follows when it clears. Outside 09:30–16:00 ET nothing posts
except the scheduled reports.

**#scanner-status says "Schwab token unavailable".** The scanner reads its token from the shared
helix-schwab-auth broker and never signs in or refreshes on its own. Run
`schwab-auth broker-check --credentials ~/.schwab-shared/apps/unusual-options-scanner.json`. If it
says authorization needs attention, run `schwab-auth broker-login` and finish the Schwab sign-in;
the next scan picks up the new token without a restart. Never run `schwab-auth bootstrap` while the
broker is running.

**Can I get a card I missed?** Every card is in `data/live/alert_log.jsonl`, and the day's PDF in
#daily-recap has a table of the day's measured signals.
