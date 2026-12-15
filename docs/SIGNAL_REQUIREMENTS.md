# Signal Quality Requirements

Status: living document · R1–R16, R20.1 and R24 done, R19 and R21 built (off), R22 resolved, R17–R18, R20.2–R20.4 and R23 proposed · Started 2026-12-10 · Updated 2026-12-14 ·
Owner: scanner

How this document is kept: every new requirement gets a section here before its code is written,
marked *(proposed)*. It is marked *(done: …)* in the same change that ships it, with notes on
what was measured and what was left out. New settings go in the table in section 4.

## 1. Background

On 2026-12-10 the scanner sent 557 contract cards between 08:00 and 12:00 local, about 2 a minute.
Of 795 qualifying contracts, 60% were EXTREME and 477 were estimated at $1M or more. Long-dated
(21–60 DTE) "whales" passed the $1M cutoff 249 times, and whales skip the cooldowns and the
per-cycle limit.

The `.env` thresholds were tightened the same day (backup: `data/live/env-backup-2026-12-10`).
`.env` alone can't fix the root cause, which is that the premium estimate

```
estimated_premium = mark × volume_delta_5m × 100
```

counts contracts traded. It can't tell who traded, which side they were on, or whether the trade
opened a position. The requirements below add those dimensions.

## 2. Goals

- G1: Fewer, more meaningful alerts. Target 20–60 cards a day across all channels.
- G2: Severity labels that mean something. EXTREME should be under 10% of cards.
- G3: Every card carries enough context to judge it without opening a chart.
- G4: Thresholds tuned from measured outcomes, not guesses.

Non-goals: trade execution, buy/sell recommendations, paid data feeds such as OPRA tick data.

## 3. Requirements

Priorities: **P0** = do first, biggest reliability gain; **P1** = next; **P2** = nice to have.

### R1 (P0): Alert outcome tracking

Every other requirement needs evidence, so this one comes first.

- R1.1 Persist each sent alert to `data/live/alert_log.jsonl`: alert id, time, OSI symbol, ticker,
  side, strike, expiry, DTE, severity, score, estimated premium, vol/OI, underlying price, route
  (main or 0dte).
- R1.2 A daily job fills in the underlying's price at +1h, close, +1 day and +5 days, plus the
  option mark at the same points.
- R1.3 A report (CLI or Discord) shows hit rate and median move, grouped by severity, ticker group
  (single / index / mega ETF), DTE bucket and side. "Hit" means the underlying moved in the
  direction the side implies (calls up, puts down).
- R1.4 Bought/sold inference (R2) is recorded once it exists, so its value can be measured.

Acceptance: after 10 trading days the report can answer "is EXTREME more predictive than MAJOR?"

### R2 (P0): Trade side inference (bought vs sold)

- R2.1 For each snapshot, classify the latest trade from `last_trade_price` against `bid`/`ask`
  (already parsed in `app/schwab.py`):
  - at or above ask → `BUY`
  - at or below bid → `SELL`
  - above the midpoint → `LEAN_BUY`; below → `LEAN_SELL`
  - missing or stale quote → `UNKNOWN`
- R2.2 A trade is stale when `last_trade_time` is more than 5 minutes old (the volume-delta
  window the alert is based on); then the side is `UNKNOWN`. *(Done; a print exactly at the
  midpoint is also `UNKNOWN`.)*
- R2.3 Cards show the side ("🟢 at ask" / "🔴 at bid").
- R2.4 New setting `UOA_REQUIRE_AGGRESSOR` (default off). When on, only `BUY` / `LEAN_BUY` flow
  can reach WHALE or EXTREME.
- R2.5 Scoring: `BUY` adds 1 point; `SELL` subtracts 1.
- *(R2 done: `app/trade_side.py`. The side is logged per alert and broken down in the outcome
  report and the daily scorecard, which covers R1.4.)*

Limitation: chain snapshots show only the last print, not every trade in the 5-minute window.
The side is an estimate and must be labelled as one.

### R3 (P0): Long-dated whales need unusualness

- R3.1 A long-dated whale must also have vol/OI ≥ `UOA_LONG_DTE_WHALE_MIN_VOL_OI` (default 1.0).
  Zero open interest counts as unusual. Big flow that fails the floor is scored by the regular
  rules instead. *(Done.)*
- R3.2 At most `UOA_MAX_WHALES_PER_CYCLE` (default 3) whale cards per cycle, highest premium first.
  Whales over the cap aren't marked sent, so they can return in a later cycle. *(Done.)*
- R3.3 Whales follow the once-per-day contract rule (R13). They skip the ticker cooldown, on
  purpose, so different contracts on one ticker can all alert.

Evidence: 79 of 97 long-dated contracts at $5M+ on 2026-12-10 had vol/OI ≥ 1.

### R12 (P0): False-signal filters *(done: `app/filters.py`)*

Flow that only looks unusual because of how premium is estimated is held back from Discord:

- R12.1 **Stock-like:** time value under `UOA_MIN_EXTRINSIC_SHARE` (default 10%) of the mark. Deep
  in-the-money contracts are mostly intrinsic value, so mark x volume inflates their "premium".
  Judged by time-value share, not delta, so near-the-money 0DTE contracts still pass.
- R12.2 **Wide spread:** bid/ask wider than `UOA_MAX_SPREAD_PCT` (default 40%) of the midpoint and
  more than $0.10. Kept loose on purpose.
- R12.3 Missing data never filters.
- R12.4 Filtered card-sized signals are logged once per contract per day with route `filtered`
  and a `filter_reason`, so the outcome report and scorecard can show whether they really did
  worse than what was sent.
- R12.5 **Spread leg:** an alert is held back (`spread`) when the same scan has an opposite leg on
  the same ticker and call/put: one bought and the other sold (R2), 5-minute volume within
  `UOA_SPREAD_MAX_VOLUME_DIFF` (default 10%), and either the same expiry (a vertical) or the same
  strike on an expiry up to 14 days away (a roll or calendar). *(Done: `mark_spread_legs`.)*
  - The other leg is looked for among every contract that traded in the scan, since the short
    leg rarely qualifies on its own. Long-dated whales are checked too: rolls are common there.
  - Never on volume alone: legs that were both bought are a sweep or cluster (R5), and an
    unknown side never filters (R12.3).
  - Bought calls with sold puts (a risk reversal) are kept: both legs bet on a rise.
  - Not covered: butterflies and ratio spreads, whose legs trade in unequal sizes, and spreads
    whose legs printed in different scans. A tight tolerance matters on dense 0DTE ladders
    (SPX, SPY), where unrelated strikes can trade similar size by chance.

Replaying 2026-12-10's 795 contracts with closing quotes flagged 330 as stock-like and 10 as wide
spread. That's an upper bound: closing prices after a big down day push more contracts in the
money than at alert time.

### R4 (P1): Make premium tiers consistent

- R4.1 `Alert.premium_tier()` in `app/models.py` hardcodes 100K / 500K / 1M / 2M, which
  `app/state.py` uses for re-alert escalation. Read the tiers from `Settings` instead so they
  match the `UOA_PREMIUM_*` values in `.env`.

Small fix; can ship alongside R3.

*(Done. Each alert's tier comes from its ticker group's thresholds, so SPX/SPY/QQQ use the
`UOA_MEGA_ETF_PREMIUM_*` tiers. Re-alerts happen only when a contract moves up a tier.
Tiers that don't increase (large <= major <= whale <= extreme whale) stop the scanner at startup
with a clear error.)*

### R5 (P1): Sweep and cluster detection

- R5.1 Group same-ticker, same-side snapshots in one cycle whose strikes fall within
  `UOA_CLUSTER_MAX_STRIKE_GAP_PCT` and whose expiries are within 14 days of each other.
- R5.2 When a group has ≥ `UOA_CLUSTER_MIN_CONTRACTS` contracts, send one "sweep" card with total
  premium and the strike range, instead of separate contract cards.
- R5.3 Reuse `ticker_level_alerts` / `clusters` in `app/aggregation.py`, which exist and are
  tested but are not called by the scanner. Both settings above are already defined.
- *(Done: `cluster_alerts` in `app/aggregation.py`.)* Notes:
  - Only alerts that qualified this scan are clustered, never raw snapshots, which would chain
    dense strike ladders (SPX, liquid single stocks) into one group on every scan.
  - Expiries must be within 14 days of the group's earliest expiry.
  - A group with both bought and sold legs (R2) is a spread or butterfly, so it isn't combined.
    Legs matched in size are held back by R12.5; the rest are sent as single contracts.
    Long-dated whales never join a cluster.
  - The card floor applies to the cluster's combined premium; the cluster is gated by the ticker
    cooldown and needs at least one member not yet posted that day (R13). Sending it marks every
    member as sent.
  - Cards say "multi-strike cluster (est.)", since a snapshot can't see true exchange sweeps.
  - The alert log records `cluster_size` and `cluster_strikes`. Scorecard P&L for a cluster is the
    lead (largest-premium) contract's only.
  - Counting the whole of 2026-12-11 (an upper bound; one scan sees far fewer), 30 of 100
    ticker/side groups had 3+ nearby strikes on one expiry, including SPX, SPY and QQQ.

### R6 (P1): Volume against its own normal

- R6.1 Store each ticker's total daily option volume (calls and puts separately) for the last 20
  trading days.
- R6.2 Add a `rel_volume` factor: today's volume so far ÷ the 20-day average, scaled for time of day.
- R6.3 `rel_volume ≥ 3` adds 1 point; show it on the card ("3.4× normal").

This separates "busy for NVDA" from "busy for anyone".

*(Done: `app/volume_baseline.py`.)* Notes:
- Totals are summed over the whole fetched chain (40 strikes around the money, out to
  `UOA_MAX_DTE`) before the near-spot filter, whose strike band moves with the stock. The baseline
  means "volume in the scanned chain", measured the same way every day.
- Each day keeps its highest total; failed fetches and zeros never overwrite it.
- Only complete days (last seen at 15:50 ET or later) count toward the 20-day average, so
  restarts and partial days don't drag it down. Today is never part of its own normal.
- Time-of-day scaling uses an assumed cumulative intraday curve (`CUMULATIVE_SESSION_VOLUME`,
  heavier at the open and close), not linear. No ratio before 10:00 ET.
- Cold start: no ratio until 5 complete days exist. Schwab has no history of past option volume
  to backfill from.
- `rel_volume` is logged with each alert; clusters take their lead contract's value.

### R7 (P1): Card context line

Each card gets one line:

- distance from spot to strike (`+4.2% OTM`)
- delta (already parsed)
- underlying's move today (`AAPL −1.8%`)
- trade side (R2) and relative volume (R6), when available

*(Done: `app/card_context.py`.)* Example: `4.2% OTM · Δ +0.32 · AAPL -1.8% today · 🟢 bought at ask (est.) · 3.4× normal`.
The day's move uses the chain's previous close (`underlying.close`) against the spot shown on the
card. Parts with missing data are left out. Trade side and relative volume moved from the detail
line into this line, and on single cards a "Context" field replaces the separate Trade Side and
Vs Normal fields. For a cluster the line describes its lead contract.

### R8 (P2): Next-day open interest confirmation

- R8.1 At 09:00 local, fetch OI for every contract alerted the previous session.
- R8.2 Post a follow-up when OI rose by ≥ 50% of the alerted volume:
  "NVDA 195C: OI +6,200 → opening".
- R8.3 Record the result in the alert log (R1) as `opened: true/false`.

Can't be real-time, but it is the strongest after-the-fact confirmation available.

*(Done: `app/oi_confirmation.py`.)* Notes:
- Runs once each weekday at or after 09:00 ET (`UOA_OI_CHECK_*`), for unchecked alerts from
  earlier days within 5 days, so Monday covers Friday.
- "Alerted volume" is the contract's day volume when the alert was logged; the alert log now
  records `volume` and `open_interest` for this. Alerts logged before R8 lack them and are skipped.
- Contracts that expired before the check (most 0DTE) get `opened: null` with reason "expired".
  Contracts missing from the quote are retried the next day.
- Filtered signals are checked and recorded but not posted. The outcome report groups by `opened`.
- Results are saved before posting; a failed post is retried without checking again.

### R9 (P2): Implied volatility change

- R9.1 Parse `volatility` from the Schwab chain into `OptionSnapshot`. It isn't stored today.
- R9.2 Track the change in IV across the 5-minute window.
- R9.3 An IV rise of ≥ 2 points together with a volume burst adds 1 point and shows on the card
  ("IV +3.1").

*(Done.)* Notes:
- `volatility` from the chain is stored as `OptionSnapshot.implied_vol`; Schwab's placeholders
  (-999, NaN, 0, ≥ 1000) become None.
- The change uses the same window snapshot as the 5-minute volume delta. IV isn't persisted, so
  there's no reading for the first window after a restart.
- "Volume burst" means the 5-minute delta reached the contract's acceleration threshold.
- 0DTE is excluded: its IV moves several points in minutes without any flow.
- The card shows the change whenever it's known (rises and falls); the log records `implied_vol`
  and `iv_change`. Threshold: `UOA_IV_RISE_MIN` (2.0).

### R10 (P2): Catalyst tags

- R10.1 Load an earnings calendar once a day (source to be chosen; free options exist).
- R10.2 Tag cards when earnings fall before expiry: "📅 earnings in 3d".
- R10.3 Optionally score flow ahead of a known catalyst higher; decide after R1 data.

*(R10.1 and R10.2 done: `app/catalysts.py`.)* Notes:
- Source: Nasdaq's public earnings calendar (no key), one request per weekday for the next 45 days,
  refreshed once a day on a background thread (~2 minutes) and cached. Days that fail keep their
  cached events.
- The tag shows when the next earnings date is on or before expiry, including the report time when
  known ("before open" / "after close"). ETFs and indexes have no earnings, so they're never tagged.
- R10.3 is deferred: the alert log records `catalyst` and the outcome report groups by
  `earnings_before_expiry`, so the scoring decision can use real results.

### R11 (P2): Put/call ratio shift

- R11.1 Per ticker, compare the session put/call volume ratio with its 20-day average (needs R6
  storage).
- R11.2 Post a ticker-level card when the ratio moves ≥ 2 standard deviations.

*(Done: `app/put_call.py`.)* Notes:
- Uses the R6 history (whole-chain call and put volume per complete day). The z-score is on the log
  of the ratio, since put/call ratios are skewed; the spread has a floor of 0.1 so a ticker with very
  steady history can't turn a small change into a large score.
- Needs 10 complete days (uses up to 20), both sides at 2,000+ contracts today, and starts at 10:00 ET.
- One card per ticker and direction (put-heavy / call-heavy) per day, saved across restarts; posts
  to the main channel. Settings: `UOA_PUT_CALL_ENABLED`, `UOA_PUT_CALL_MIN_Z`, `UOA_PUT_CALL_MIN_VOLUME`.

### R13: Channel layout and no duplicate posts

- R13.1 Each alert goes to exactly one channel, first match wins: whales, 0DTE, earnings before
  expiry (R10 tag), index/ETF flow, then the main feed (`app/channels.py`).
- R13.2 Ticker cards and reports have fixed channels: put/call shifts to sentiment; the flow
  report, scorecard and PDF to daily recap; the open interest check to follow-ups.
- R13.3 A channel without a webhook falls back to the main feed. Scanner status (startup, scan
  errors once an hour per error type, recovery) is skipped instead, and a failed scan no longer
  stops the scanner.
- R13.4 A contract is posted once per trading day, whatever channel it went to, even if its
  volume, premium tier or severity grows. This replaces the 5-minute contract cooldown
  (`UOA_CONTRACT_COOLDOWN_SECONDS`, removed). A cluster needs a strike not yet posted that day.

Evidence: on 2026-12-11, 73 contracts were posted more than once (151 repeat posts of 426),
e.g. the SPY 710C 0DTE nine times.

*(Done.)*

### R14 (P0): Severity that means something, and a daily card budget *(done: `rules.confirmations`, `app/card_budget.py`)*

On 2026-12-11 the scanner sent 275 distinct contracts (G1: 20–60) and 52% were EXTREME (G2: under
10%). EXTREME came from size alone: $5M+ estimated premium, or an extreme vol/OI with a high score.

- R14.1 **EXTREME needs confirmation.** A contract alert that would be EXTREME stays EXTREME only
  with at least `UOA_EXTREME_MIN_CONFIRMATIONS` (default 2) of:
  - bought at or above the ask (R2 `BUY`)
  - ticker-side volume at least `UOA_REL_VOLUME_MIN` times its normal (R6)
  - an IV rise with a 5-minute volume burst (R9; never on 0DTE)
  - vol/OI at or above the extreme ratio (new positions, not churn)
  Otherwise it is HIGH, and the card says which confirmations were missing. Clusters of 5+
  strikes stay EXTREME (R5): the cluster is itself the confirmation.
- R14.2 **Daily card budget.** At most `UOA_DAILY_CARD_BUDGET` (default 60; 0 turns it off) alerts
  are posted per trading day across all channels. Weaker alerts give way first as it fills:
  WATCH and UNUSUAL may use the first half, HIGH the first 80%, and EXTREME the whole budget.
  Each cycle spends it strongest first. The count survives restarts.
- R14.3 Alerts held back by the budget are logged once per contract per day as filtered with
  reason `over_budget` (R12.4), so the scorecard shows what the budget cost. They aren't marked
  sent.
- R14.4 The scorecard shows the day's card count and EXTREME share against G1 and G2.

Replaying 2026-12-11 with the confirmations recorded that day (trade side and vol/OI; relative
volume and IV change weren't logged yet): 12 of 143 EXTREME alerts keep the label, 4% of cards.

### R15 (P0): Scan tape and replay *(done: `app/tape.py`, `app/replay.py`)*

The alert log keeps only what was sent, so no rule change could be tested on past days: R12.5 had
no replay at all, and R14's covered two of its four confirmations. R15 records what each scan saw
and replays a day under any settings, for G4.

- R15.1 **Tape.** Each scan appends the contracts that moved to `data/<mode>/tape/YYYY-MM-DD.jsonl.gz`:
  the snapshot, its 5-minute volume increase, IV change and the ticker side's relative volume, all
  already in memory (no extra Schwab requests). A contract is taped when its 5-minute increase is
  at least half the evaluation cutoff or its estimated premium reaches the minimum, so spread
  partners and long-dated whales are kept. `UOA_TAPE_ENABLED` (default on); files older than
  `UOA_TAPE_KEEP_DAYS` (default 30) are deleted. The scan log line reports `taped=`.
- R15.2 **Replay.** `python -m app.replay YYYY-MM-DD [--set NAME=VALUE ...]` runs the live
  `Scanner.run_once` over each taped scan, with the scan's own clock, nothing posted and nothing
  written to live state. It prints cards, EXTREME share, cards by severity and channel, filtered
  signals by reason, and peak P&L for contracts the live alert log has prices for.
- R15.3 **Compare.** `--compare` runs the day twice, with current settings and with the `--set`
  overrides, and prints the two side by side.
- Limits: replay can't go below the tape's recording floor, has no earnings tags (R10) or put/call
  cards (R11), and P&L covers only contracts that were also sent live.

### R16 (P1): Weekly calibration card *(done: `app/calibration.py`)*

G4 asks for thresholds tuned from outcomes. R1 records them and R15 can replay any day, but
nothing turns the two into a recommendation.

- R16.1 Fridays at `UOA_CALIBRATION_HOUR`:`UOA_CALIBRATION_MINUTE` ET (default 16:45, after the
  close prices are in), post one card to #daily-recap covering Monday–Friday: cards a day and
  EXTREME share against G1/G2, and close results by severity, trade side, channel and filter reason.
- R16.2 Replay the week's tapes (R15) with one setting changed at a time:
  `UOA_DAILY_CARD_BUDGET` 40 / 60 / 80, `UOA_EXTREME_MIN_CONFIRMATIONS` 1 / 2 / 3 and
  `UOA_SPREAD_MAX_VOLUME_DIFF` 0.05 / 0.10 / 0.20, plus the current values. For each setting, show
  the value that meets G1 (20–60 cards a day on average) and G2 (EXTREME under 10%) with the best
  close win rate, then the best average return, next to the current one.
- R16.3 Suggestions only: the card never changes settings. Score at the close, not the peak,
  which flatters every group. Replays run on a background thread so scans and posts never wait.
- R16.4 No suggestions with fewer than 3 days of tape, and a value needs 50 measured signals to be
  suggested. The card says which applies.
- Preview any week without posting: `python -m app.calibration [YYYY-MM-DD]` (the week's Friday;
  default the latest one). `UOA_CALIBRATION_ENABLED` turns the card off.
- Limit: close prices come from the live alert log, so a replayed value that sends contracts the
  live scanner didn't can't score them. The card shows measured vs sent for each value.

### R17 (P1): Decide earnings scoring (R10.3) *(proposed)*

- R17.1 After 10 trading days with tags, compare close results for alerts with and without
  `catalyst`, by severity.
- R17.2 If tagged flow does clearly better, count earnings before expiry as an R14.1 confirmation.
  If it does worse or the same, leave scoring alone and keep the tag as context. Check with replay.
- R17.3 Record the decision and the numbers behind it here.

### R18 (P2): What to do with sold flow *(proposed)*

Open question since R2. Flow sold at the bid is often premium selling, not a bet the contract rises.

- R18.1 Measure close results for `SELL`/`LEAN_SELL` against bought flow over 10 trading days.
- R18.2 Then choose one: keep it as today; label it "sold, likely premium selling" and never
  EXTREME; give it its own channel; or drop it. Replay the choice before shipping it.

### R19 (P2): Unequal-size multi-leg orders *(built, off until counted: `app/filters.py`)*

R12.5 matches legs of the same size, so butterflies (1:2:1) and ratio spreads (1:2) still post
their legs as one-way flow.

- R19.1 With `UOA_RATIO_SPREADS_ENABLED=true`, also hold back a leg when another leg of the same
  ticker, call/put and expiry, at a different strike and on the opposite side, traded twice its
  size (or half), within `UOA_SPREAD_MAX_VOLUME_DIFF`. A butterfly is two such pairs sharing the
  doubled body, so pairwise matching catches it without a three-leg search. Rolls stay 1:1 only.
- R19.2 These legs get their own filter reason, `ratio_spread`, so replay and the R16 card count
  them apart from R12.5's `spread`. Off by default: count it first with
  `python -m app.replay DAY --set UOA_RATIO_SPREADS_ENABLED=true --compare` on a week of tape,
  since dense 0DTE ladders make chance 1:2 matches more likely than chance 1:1 ones.
- R19.3 Turn it on if the held-back legs did no better at the close than the cards that stayed.
  `--compare` prints both: "At close" for the cards sent and "Held back at close" per reason,
  priced from the live log (with R19 off live, those legs were sent, so they have close prices).

### R20 (P1): 0DTE cards fade by the close *(proposed)*

Dec 11, one day: the 130 0DTE signals had a median **peak** of +43% (83% rose after the alert),
but a median of −22% after 1 hour and **−70% at the close**. Signals with 1+ days left: +7% peak,
−4% close. The gap holds at every severity (0DTE EXTREME: +44% peak, −76% close), so it's about
0DTE, not the label. The scorecard's peak flatters 0DTE most, and the close is the wrong yardstick
for a contract that expires that day.

- R20.1 *(done: `app/outcomes.py`)* Record 15-minute and 30-minute outcomes as well as 1 hour
  and the close, kept only if read within 5 minutes of their time (Dec 11 fills ran at most
  ~4 minutes late). 44 of 126 0DTE
  signals peaked within 15 minutes, 57 within 30, 72 within an hour.
- R20.2 Score 0DTE at a short horizon (30 minutes unless week-1 data says otherwise) in the
  scorecard and the R16 card, with the close shown beside it.
- R20.3 Put the measured fade on 0DTE cards ("0DTE: median −70% by the close on Dec 11"), updated
  from the alert log, so a reader knows these are short holds.
- R20.4 Measure a late-day cutoff: 0DTE posted after 15:00 ET had a −83% close median, but only 9
  signals. Decide after 10 trading days.

### R21 (P1): Vol/OI isn't "new positions" on 0DTE *(built, off until replayed: `app/rules.py`)*

R14.1 counts vol/OI ≥ `UOA_VOL_OI_EXTREME` as a confirmation that volume is new positions. On
Dec 11 it pointed the wrong way on 0DTE: vol/OI 3+ had close medians of −79% (10+, n=62) and −89%
(3–10, n=45), against +11% under 3 (n=23). With 1+ days left, the bands were within a few points
of each other (−7%, −10%, −3%). The likely reason: a 0DTE contract's open interest is yesterday's
count, and same-day trading in and out inflates vol/OI, so it measures churn, not new positions.

- R21.1 With `UOA_0DTE_IGNORE_VOL_OI=true`, 0DTE contracts get no score points from vol/OI, can't
  reach EXTREME through the vol/OI path, and don't count "new positions (vol/OI)" as an R14.1
  confirmation. Cards still show the ratio. Other expiries are unchanged.
- R21.2 Off by default. Check it with
  `python -m app.replay DAY --set UOA_0DTE_IGNORE_VOL_OI=true --compare` on week-1 tape: 0DTE
  EXTREME share, cards a day, and close (and R20 short-horizon) results.
- Expect a large effect at first: 0DTE skips the IV confirmation (R9), and `rel_volume` has no
  baseline until about Dec 18, so with this on a 0DTE card can only reach EXTREME on premium size
  with "bought at ask" plus one more confirmation. On Dec 11, 87 of 89 0DTE EXTREME signals had
  vol/OI of 7 or more, and 11 were bought at the ask, so until the volume baseline works this
  setting leaves 0DTE with almost no EXTREME cards.

### R22 (P2): Repeat posts *(resolved by PR #22, no change)*

On Dec 11, 151 of 426 posts (35%) repeated a contract already posted that day, 121 of them in
#0dte. Those came before PR #22 (merged after that day's close), which posts each contract at most
once a day. Scored from each post's own entry price:

| Dec 11 posts | n | Close win | Close median |
|---|---|---|---|
| First post of a contract | 275 | 33% | −12% |
| Repeat, severity up (new high for the contract) | 24 | 38% | −10% |
| Repeat, same or lower severity | 127 | 20% | −66% |

- R22.1 Non-escalating repeats were the worst group of the day, and PR #22 already blocks them.
- R22.2 Escalated repeats did about as well as first posts, not better, so letting them through
  would add cards without adding edge. Once a day stays.
- R22.3 Reopen only if 10 trading days of outcomes show escalations clearly beating first posts.
  Escalations aren't logged since PR #22 (they're never sent), so that would first need them
  logged as filtered.

### R23 (P2): Local signal dashboard *(proposed)*

Discord is good at the live alert and poor at looking back. A card's results live in the 16:30
scorecard and the PDF, apart from the card itself, and nothing answers "every NVDA put this week
that opened new positions" or "how fast does 0DTE fade". Everything needed is already on disk
(`alert_log.jsonl`, the tapes, the replay output), so this is a reader of existing files, not a
new system.

- R23.1 A static, read-only HTML page built from `alert_log.jsonl`: one row per card (sent and
  filtered) with time, contract, severity, channel, trade side, premium, the 15m / 30m / 1h /
  close / 1d / 5d results, peak, and the R8 `opened` result. Search and filter by ticker,
  severity, channel, DTE bucket, trade side, route and date; sort by any column.
- R23.2 Charts from the same rows: results at the close by severity, channel, DTE and trade side;
  sent against filtered; cards a day and EXTREME share against G1 and G2; the 0DTE fade curve
  (median return at 15m, 30m, 1h and close), the view R20 needs.
- R23.3 A replay view: the latest `--compare` results (R15) and the week's calibration
  suggestions (R16), so R19/R21-style decisions are read side by side.
- R23.4 Rebuilt automatically after the 16:30 scorecard and on demand with
  `python -m app.dashboard [DAY]`, written to `data/live/reports/dashboard.html`. A failed build
  logs a warning and never affects scanning or posting.
- R23.5 Reuse the existing calculations (`performance_report`, `outcome_report`, `pdf_report`)
  so the page and the scorecard can't disagree. No server, no login, no database, no network
  calls when building.

Out of scope: a hosted or shared web app (it would mean syncing data off the Mac, auth and
uptime, and Schwab's API terms need checking before market data is shown to others), live
updates during the session (Discord does that), and changing settings from the page.

Build after the Dec 18 reports, so the first version shows a full week and the charts are chosen
from what week 1 actually shows. Done when the page opens offline, its numbers match that day's
scorecard, and the scan loop is unaffected by a failed build.

### R24 (P2): Goldbach level distance *(done: `app/goldbach.py`)*

Some traders mark Goldbach levels (Hopiplaka's "Demystifying ICT"): a Power-of-Three price range
(3, 9, 27, 81, 243, …) cut at the prime pairs that sum to 100. There is no independent evidence
they matter, so this is a tag to measure, not a filter or a severity input.

- R24.1 For each card, find the underlying's dealing range: a power-of-3 size, with the range low
  at the multiple of that size just under spot. The size is the largest power of 3 within 10% of
  spot (`$6000 -> 243`, `$600 -> 27`, `$180 -> 9`), at least 3; spots under $3 get no tag.
- R24.2 Levels at 0, 3 (RB), 11 (OB), 17 (FVG), 29 (LV), 41 (BR), 47 (MB), 50 (EQ) and their
  mirrors 53, 59, 71, 83, 89, 97, 100, as a percentage of the range from its low.
- R24.3 The card's context line ends with the nearest level and spot's signed distance from it,
  e.g. `📐 Goldbach RB 3% $493.29 (+1.34%) · PO3 243`. A cluster uses its lead contract's spot.
- R24.4 The alert log records `goldbach_level`, `goldbach_distance_pct` and `goldbach_range` for
  every card, sent or filtered, so the outcome reports can check whether cards near a level do
  better.

Out of scope: Goldbach time, nested Main/Lower/Lowest ranges, and using the levels to score or
filter alerts until the outcome data shows they help.

## 4. Settings summary

| Setting | Req | Default |
|---|---|---|
| `UOA_REQUIRE_AGGRESSOR` | R2.4 | `false` |
| `UOA_LONG_DTE_WHALE_MIN_VOL_OI` | R3.1 | `1.0` |
| `UOA_MAX_WHALES_PER_CYCLE` | R3.2 | `3` |
| `UOA_CLUSTER_MAX_STRIKE_GAP_PCT` | R5.1 | `0.025` |
| `UOA_CLUSTER_MIN_CONTRACTS` | R5.2 | `3` |
| `UOA_REL_VOLUME_MIN` | R6.3 | `3.0` |
| `UOA_OI_CHECK_ENABLED`, `UOA_OI_CHECK_HOUR`, `UOA_OI_CHECK_MINUTE` | R8 | `true`, `9`, `0` |
| `UOA_IV_RISE_MIN` | R9.3 | `2.0` |
| `UOA_EARNINGS_ENABLED`, `UOA_EARNINGS_HORIZON_DAYS` | R10.1 | `true`, `45` |
| `UOA_PUT_CALL_ENABLED`, `UOA_PUT_CALL_MIN_Z`, `UOA_PUT_CALL_MIN_VOLUME` | R11 | `true`, `2.0`, `2000` |
| `UOA_MIN_EXTRINSIC_SHARE` | R12.1 | `0.10` |
| `UOA_MAX_SPREAD_PCT` | R12.2 | `0.40` |
| `UOA_SPREAD_MAX_VOLUME_DIFF` | R12.5 | `0.10` |
| `DISCORD_*_WEBHOOK`, `UOA_INDEX_FLOW_SYMBOLS` | R13 | see README |
| `UOA_EXTREME_MIN_CONFIRMATIONS` | R14.1 | `2` |
| `UOA_DAILY_CARD_BUDGET` | R14.2 | `60` |
| `UOA_TAPE_ENABLED` | R15.1 | `true` |
| `UOA_TAPE_KEEP_DAYS` | R15.1 | `30` |
| `UOA_CALIBRATION_ENABLED`, `UOA_CALIBRATION_HOUR`, `UOA_CALIBRATION_MINUTE` | R16.1 | `true`, `16`, `45` |
| `UOA_RATIO_SPREADS_ENABLED` | R19.1 | `false` |
| `UOA_0DTE_IGNORE_VOL_OI` | R21.1 | `false` |

New settings go in `app/config.py`, `.env.example` and the README, in the same change.

## 5. Constraints

- Schwab market data allows about 120 requests a minute; `RequestPacer` spaces requests 0.5 s
  apart. R8 and R10 add requests and must run outside market hours or reuse chain data.
- No extra paid data feeds.
- Every requirement ships with unit tests and keeps the existing suite green.

## 6. Build order

Shipped, in order (PRs #5–#31): R1, R3, R2, R12, R4, R5, R6, R7, R8, R9, R10, R11, R13, R12.5, R14, R15, R16, R19 (off), R20.1, R21 (off).

Next:
1. Let R14 and R15 run a week, then check the tape size (`taped=` per scan) and the cards a day.
2. Read the first R16 calibration card (Friday, Dec 18) before changing any setting.
3. R17 and R18, which need 10 trading days of outcomes.
4. Count R19 on a week of tape (`--set UOA_RATIO_SPREADS_ENABLED=true --compare`), then decide whether to turn it on.
5. R20.1 is recording 15- and 30-minute outcomes from Dec 14; days before that have none.
6. Replay week 1 with `--set UOA_0DTE_IGNORE_VOL_OI=true` (R21.2) and decide; R20.2–R20.4
   after 10 trading days.
7. R23 (local dashboard) after the Dec 18 reports, so it opens on a full week.

Note: the ticker volume baseline (`rel_volume`) needs 5 complete days of history and started on
Dec 11, so R14.1's "ticker volume above normal" confirmation first works around Dec 18. Until
then EXTREME needs two of the other three confirmations, and replays of week 1 reflect that.

## 7. Open questions

- Should SELL-side flow be dropped or shown in a separate channel? Proposed as R18.
- ~~Which earnings calendar source (R10)?~~ Nasdaq's public calendar (R10 notes).
- ~~Should the follow-up posts (R8) go to the same channel as the original alert?~~ No: they go to
  #follow-ups (R13).
- Should the signals get a web app? A local, read-only dashboard first (R23); a hosted one only if
  others need it, and after checking Schwab's API terms on showing market data to others.
