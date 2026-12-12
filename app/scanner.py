import logging
import os
import threading
import time
from dataclasses import replace
from datetime import datetime, time as clock_time
from zoneinfo import ZoneInfo

from .aggregation import cluster_alerts
from .calibration import payload as calibration_payload, week_tapes
from .card_budget import OVER_BUDGET, CardBudget, budget_allows
from .filters import mark_spread_legs
from .catalysts import EarningsCalendar, catalyst_tag
from .channels import FOLLOWUPS, RECAP, SENTIMENT, STATUS, build_notifiers, route_alerts
from .config import Settings
from .daily_report import DailyOptionsReport
from .discord import DiscordNotifier
from .market_hours import is_market_open
from .mock import MockData
from .oi_confirmation import OpenInterestCheck, payload as oi_payload
from .outcomes import FILTERED_ROUTE, AlertLog, OutcomeTracker, alert_record
from .pdf_report import report_path, write_report
from .peak_prices import PeakFiller
from .performance_report import ScorecardSchedule, payload as scorecard_payload, signals_for_day
from .put_call import ShiftAlerts, payload as put_call_payload, put_call_shift
from .rules import evaluate_contract
from .status import StatusReporter
from .tape import TapeWriter, to_row, worth_taping
from .state import AlertDeduper, RollingState, severity_rank
from .volume_baseline import VolumeBaseline, baseline_key

LOG = logging.getLogger(__name__)

ALERTS_PER_CARD = 3


class Scanner:
    def __init__(self, settings: Settings):
        self.settings = settings
        if settings.mode == "mock":
            self.data = MockData(settings)
        else:
            from .auth_server import start_auth_server
            from .schwab import SchwabClient

            self.data = SchwabClient(settings)
            start_auth_server(self.data)
        self.notifiers = build_notifiers(settings.discord_webhook, settings.route_webhooks)
        self.discord = self.notifiers["main"]
        self.status = StatusReporter(self.notifiers.get(STATUS))
        self.rolling = RollingState(os.path.join(settings.data_dir, "option_volume_baseline.json"))
        self.deduper = AlertDeduper(os.path.join(settings.data_dir, "alert_state.json"))
        self.card_budget = CardBudget(os.path.join(settings.data_dir, "card_budget.json"))
        self.tape = TapeWriter(os.path.join(settings.data_dir, "tape"), settings.tape_keep_days) if settings.tape_enabled else None
        self.daily_report = DailyOptionsReport(
            os.path.join(settings.data_dir, "daily_options_report.json"),
            settings.daily_report_top_count,
            clock_time(settings.daily_report_hour, settings.daily_report_minute),
        )
        self.alert_log = AlertLog(os.path.join(settings.data_dir, "alert_log.jsonl"))
        self.earnings = (EarningsCalendar(os.path.join(settings.data_dir, "earnings_calendar.json"),
                                          settings.active_universe, settings.earnings_horizon_days)
                         if settings.mode != "mock" and settings.earnings_enabled else None)
        self.earnings_thread = None
        self.put_call_alerts = ShiftAlerts(os.path.join(settings.data_dir, "put_call_state.json"))
        self.volume_baseline = VolumeBaseline(os.path.join(settings.data_dir, "ticker_volume_history.json"))
        self.filtered_logged: set[tuple[str, object]] = set()
        self.outcomes = OutcomeTracker(self.alert_log, self.data.quote_prices, self.data.quote_marks) if settings.mode != "mock" else None
        self.open_interest = OpenInterestCheck(self.alert_log, self.data.quote_open_interest) if settings.mode != "mock" else None
        self.pending_oi_card = None
        self.scorecard = ScorecardSchedule(
            os.path.join(settings.data_dir, "scorecard_state.json"),
            clock_time(settings.scorecard_hour, settings.scorecard_minute),
        )
        self.oi_schedule = ScorecardSchedule(
            os.path.join(settings.data_dir, "oi_check_state.json"),
            clock_time(settings.oi_check_hour, settings.oi_check_minute),
        )
        self.calibration_schedule = ScorecardSchedule(
            os.path.join(settings.data_dir, "calibration_state.json"),
            clock_time(settings.calibration_hour, settings.calibration_minute),
        )
        self.calibration_thread = None

    def notifier(self, route: str) -> DiscordNotifier:
        """The channel for a route, or the main channel when that route has no webhook."""
        return self.notifiers.get(route, self.discord)

    def run(self) -> None:
        LOG.info("scanner started mode=%s universe=%s", self.settings.mode, ",".join(self.settings.active_universe))
        self.status.started(self.settings.mode, len(self.settings.active_universe), list(self.notifiers),
                            datetime.now(ZoneInfo(self.settings.timezone)))
        cycle = 0
        while True:
            cycle += 1
            now = datetime.now(ZoneInfo(self.settings.timezone))
            if self.settings.mode != "mock" and self.settings.daily_report_enabled and self.daily_report.is_due(now):
                if self.notifier(RECAP).send_payload(self.daily_report.payload(now), "daily options flow report"):
                    self.daily_report.mark_sent(now)
            if self.earnings is not None and self.earnings.is_stale(now.date()):
                self.refresh_earnings(now)
            if self.outcomes is not None:
                self.update_outcomes(now)
                if self.settings.scorecard_enabled and self.scorecard.is_due(now):
                    self.send_scorecard(now)
                if self.settings.oi_check_enabled and self.oi_schedule.is_due(now):
                    self.check_open_interest(now)
                if self.calibration_due(now):
                    self.start_calibration(now)
            if self.settings.mode != "mock" and not is_market_open(self.settings.timezone):
                LOG.info("market closed; sleeping")
                time.sleep(min(self.settings.poll_seconds, 300))
                continue
            self.scan_and_report()
            if self.settings.mode == "mock" and self.settings.mock_cycles and cycle >= self.settings.mock_cycles:
                LOG.info("mock cycle limit reached")
                return
            time.sleep(1 if self.settings.mode == "mock" else self.settings.poll_seconds)

    def scan_and_report(self) -> None:
        """One scan; a failure is logged and posted to #scanner-status, and the loop carries on."""
        now = datetime.now(ZoneInfo(self.settings.timezone))
        try:
            self.run_once()
        except Exception as exc:
            LOG.exception("scan failed")
            self.status.scan_failed(exc, now)
            return
        self.status.scan_ok(now)

    def now(self) -> datetime:
        """The scan clock; replay (R15.2) sets it to each taped scan's time."""
        return datetime.now(ZoneInfo(self.settings.timezone))

    def run_once(self) -> None:
        candidates, qualified, moves, tape_rows = [], [], [], []
        snapshots = self.data.option_snapshots(self.settings.active_universe)
        now = self.now()
        rel_volumes = self.relative_volumes(now)
        self.check_put_call_shifts(now)
        for snap in snapshots:
            has_history = self.rolling.has_history(snap)
            self.rolling.record(snap)
            if not has_history:
                continue
            delta = self.rolling.volume_delta(snap, 300)
            moves.append((snap, delta))
            rel_volume = rel_volumes.get(baseline_key(snap.contract.symbol, snap.contract.side.value))
            thresholds = self.settings.thresholds_for(snap.contract.symbol)
            iv_change = self.rolling.iv_change(snap, 300)
            if worth_taping(snap, delta, thresholds):
                tape_rows.append(to_row(now, snap, delta, iv_change, rel_volume))
            alert = evaluate_contract(snap, delta, thresholds, rel_volume, iv_change)
            if not alert:
                continue
            if alert.filter_reason:
                self.log_filtered(alert)
                continue
            qualified.append(self.with_catalyst(alert))
        if snapshots:
            self.rolling.save()
        self.write_tape(now, tape_rows)
        qualified = self.hold_back_spreads(qualified, moves)
        for alert in qualified:
            self.daily_report.record(alert)
        clustered, singles = cluster_alerts(qualified, self.settings)
        card_floor = max(150_000, self.settings.min_card_premium)
        # A cluster is judged on its combined premium and gated only by the ticker cooldown below,
        # so members already sent on their own don't shrink it.
        # Each contract is posted once per day, in one channel. A cluster needs at least one strike
        # that hasn't been posted today, so the same cluster isn't re-posted as it keeps trading.
        candidates.extend(alert for alert in clustered if alert.estimated_premium > card_floor
                          and any(self.deduper.should_send_contract(member) for member in alert.members))
        candidates.extend(alert for alert in singles if alert.estimated_premium > card_floor
                          and self.deduper.should_send_contract(alert))
        now_ts = now.timestamp()
        eligible = [
            alert for alert in candidates
            if alert.long_dated_whale or self.deduper.should_send_ticker(
                ticker_dedupe_key(alert),
                now_ts,
                ticker_cooldown(alert, self.settings),
            )
        ]
        selected = self.within_budget(select_alerts(eligible, self.settings.max_whales_per_cycle), now)
        eligible_directions = {ticker_dedupe_key(alert) for alert in eligible if not alert.long_dated_whale}
        selected_directions = {ticker_dedupe_key(alert) for alert in selected if not alert.long_dated_whale}
        sent_at = now
        for route, notifier, routed in route_alerts(selected, self.notifiers, self.settings.index_flow_symbols):
            for offset in range(0, len(routed), ALERTS_PER_CARD):
                group = routed[offset:offset + ALERTS_PER_CARD]
                if notifier.send_group(group):
                    self.card_budget.spend(now, len(group))
                    self.log_sent(group, route, sent_at)
                    for alert in group:
                        self.deduper.mark_ticker(ticker_dedupe_key(alert), now_ts)
                        if alert.alert_type == "contract":
                            self.deduper.mark_contract(alert)
                        for member in alert.members:
                            self.deduper.mark_contract(member)
        LOG.info(
            "scan complete option_snapshots=%s taped=%s qualified=%s eligible=%s eligible_directions=%s selected=%s omitted_directions=%s",
            len(snapshots),
            len(tape_rows),
            len(candidates),
            len(eligible),
            len(eligible_directions),
            len(selected),
            ",".join(sorted(eligible_directions - selected_directions)) or "none",
        )

    def relative_volumes(self, now: datetime) -> dict[str, float]:
        """Record this scan's per-ticker chain volumes and return each ticker:side's volume against its
        normal (R6). Data sources without chain totals (mock mode) give no ratios."""
        totals = getattr(self.data, "chain_volumes", None)
        if not isinstance(totals, dict) or not totals:
            return {}
        self.volume_baseline.record(totals, now)
        try:
            self.volume_baseline.save()
        except OSError as exc:
            LOG.warning("could not write volume history: %s", exc)
        ratios = {key: self.volume_baseline.rel_volume(key, volume, now) for key, volume in totals.items()}
        return {key: ratio for key, ratio in ratios.items() if ratio is not None}

    def check_put_call_shifts(self, now: datetime) -> None:
        """Post a ticker card when its put/call ratio is ≥ UOA_PUT_CALL_MIN_Z standard deviations from
        normal (R11), once per ticker and direction per day. Uses the chain totals R6 already records."""
        totals = getattr(self.data, "chain_volumes", None)
        if not self.settings.put_call_enabled or not isinstance(totals, dict):
            return
        today = now.date().isoformat()
        for symbol in sorted({key.split(":")[0] for key in totals}):
            shift = put_call_shift(self.volume_baseline, symbol, totals.get(f"{symbol}:CALL"),
                                   totals.get(f"{symbol}:PUT"), now, self.settings.put_call_min_volume)
            if shift is None or abs(shift.z_score) < self.settings.put_call_min_z:
                continue
            if not self.put_call_alerts.is_new(shift, today):
                continue
            if self.notifier(SENTIMENT).send_payload(put_call_payload(shift, now), f"put/call shift: {symbol}"):
                try:
                    self.put_call_alerts.mark(shift, today)
                except OSError as exc:
                    LOG.warning("could not save put/call state: %s", exc)

    def write_tape(self, now: datetime, rows: list[dict]) -> None:
        """Best effort: a tape failure never stops a scan (R15.1)."""
        tape = getattr(self, "tape", None)
        if tape is None:
            return
        try:
            tape.write(now, rows)
        except OSError as exc:
            LOG.warning("could not write scan tape: %s", exc)

    def within_budget(self, alerts, now: datetime):
        """Alerts that fit today's card budget (R14.2), strongest first. The rest are logged as
        filtered (over_budget) and not marked sent."""
        budget, used = self.settings.daily_card_budget, self.card_budget.used(now)
        kept = []
        for alert in sorted(alerts, key=alert_rank, reverse=True):
            if budget_allows(alert.severity, used + len(kept), budget):
                kept.append(alert)
            else:
                self.log_filtered(replace(alert, filter_reason=OVER_BUDGET))
        return kept

    def hold_back_spreads(self, alerts, moves):
        """Drop alerts that look like one leg of a spread or roll (R12.5), or of a ratio spread or
        butterfly when turned on (R19), and log them as filtered."""
        kept = []
        for alert in mark_spread_legs(alerts, moves, self.settings.spread_max_volume_diff,
                                      self.settings.ratio_spreads_enabled):
            if alert.filter_reason:
                self.log_filtered(alert)
            else:
                kept.append(alert)
        return kept

    def log_filtered(self, alert) -> None:
        """Record a filtered card-sized signal once per contract per day, so outcome tracking can show
        whether the filters remove signals that really were worse."""
        if alert.estimated_premium <= max(150_000, self.settings.min_card_premium):
            return
        key = (alert.snapshot.contract.option_symbol, alert.snapshot.timestamp.date())
        if key in self.filtered_logged:
            return
        self.filtered_logged.add(key)
        LOG.info("filtered %s: %s", alert.snapshot.contract.option_symbol, alert.filter_reason)
        self.log_sent([alert], FILTERED_ROUTE, alert.snapshot.timestamp)

    def log_sent(self, alerts, route: str, sent_at: datetime) -> None:
        try:
            self.alert_log.append([alert_record(alert, route, sent_at) for alert in alerts])
        except OSError as exc:
            LOG.warning("could not write alert log: %s", exc)

    def send_scorecard(self, now: datetime) -> None:
        """Post today's signal scorecard once; days with no signals are marked done without a post.
        Peak prices are filled first (one price-history request per contract), since P&L uses them."""
        try:
            self.fill_peaks(now)
            records = self.alert_log.load()
            if not signals_for_day(records, now.date()):
                self.scorecard.mark_sent(now)
                return
            if self.notifier(RECAP).send_payload(scorecard_payload(records, now.date()), "signal scorecard"):
                self.scorecard.mark_sent(now)
                self.send_pdf_report(records, now)
        except Exception as exc:
            LOG.warning("signal scorecard failed: %s", exc)

    def refresh_earnings(self, now: datetime) -> None:
        """Once a day, on a background thread: ~30 slow requests shouldn't hold up scanning. Alerts
        keep using the cached dates until the refresh swaps in the new ones."""
        if self.earnings_thread is not None and self.earnings_thread.is_alive():
            return

        def refresh() -> None:
            try:
                self.earnings.refresh(now.date())
            except Exception as exc:
                LOG.warning("earnings calendar refresh failed: %s", exc)

        self.earnings_thread = threading.Thread(target=refresh, name="earnings-refresh", daemon=True)
        self.earnings_thread.start()

    def with_catalyst(self, alert):
        """A copy of the alert tagged with earnings that fall on or before its expiry (R10)."""
        contract = alert.snapshot.contract
        tag = catalyst_tag(getattr(self, "earnings", None), contract.symbol, contract.expiration,
                           alert.snapshot.timestamp.date())
        return replace(alert, catalyst=tag) if tag else alert

    def fill_peaks(self, now: datetime) -> None:
        """Best effort: signals without a peak are simply left out of the P&L."""
        try:
            PeakFiller(self.alert_log, self.data.option_candles).fill(now.date())
        except Exception as exc:
            LOG.warning("peak price fill failed: %s", exc)

    def send_pdf_report(self, records: list[dict], now: datetime) -> None:
        """Write the day's full PDF report to data/<mode>/reports/ and upload it after the scorecard.
        A failure here never blocks the scorecard; the PDF can be rebuilt with `python -m app.pdf_report`."""
        if not self.settings.pdf_report_enabled:
            return
        try:
            path = write_report(records, now.date(), report_path(self.settings.data_dir, now.date()))
            LOG.info("daily PDF report written: %s", path)
            self.notifier(RECAP).send_file(path, f"📄 Full daily report for {now:%b %d, %Y}", "daily PDF report")
        except Exception as exc:
            LOG.warning("daily PDF report failed: %s", exc)

    def calibration_due(self, now: datetime) -> bool:
        """Fridays after UOA_CALIBRATION_HOUR:MINUTE, once (R16.1)."""
        return self.settings.calibration_enabled and now.weekday() == 4 and self.calibration_schedule.is_due(now)

    def start_calibration(self, now: datetime) -> None:
        """Replaying a week takes a while, so it runs on a background thread (R16.3)."""
        if self.calibration_thread is not None and self.calibration_thread.is_alive():
            return
        self.calibration_thread = threading.Thread(target=self.send_calibration, args=(now,),
                                                   name="weekly-calibration", daemon=True)
        self.calibration_thread.start()

    def send_calibration(self, now: datetime) -> None:
        """Build and post the weekly calibration card; on failure it's retried on the next loop."""
        try:
            records = self.alert_log.load()
            tapes = week_tapes(os.path.join(self.settings.data_dir, "tape"), now.date())
            card = calibration_payload(records, tapes, now.date(), self.settings)
            if self.notifier(RECAP).send_payload(card, "weekly calibration"):
                self.calibration_schedule.mark_sent(now)
        except Exception as exc:
            LOG.warning("weekly calibration failed: %s", exc)

    def check_open_interest(self, now: datetime) -> None:
        """Once each weekday morning: record whether earlier alerts opened new positions and post a
        follow-up. Results are saved before posting, so a failed post keeps its card and retries it
        on the next loop instead of checking again."""
        try:
            if self.pending_oi_card is None:
                self.pending_oi_card = oi_payload(self.open_interest.run(now))
            if self.pending_oi_card is None or self.notifier(FOLLOWUPS).send_payload(self.pending_oi_card, "open interest check"):
                self.pending_oi_card = None
                self.oi_schedule.mark_sent(now)
        except Exception as exc:
            LOG.warning("open interest check failed: %s", exc)

    def update_outcomes(self, now: datetime) -> None:
        try:
            self.outcomes.update(now)
        except Exception as exc:
            LOG.warning("alert outcome update failed: %s", exc)


def strongest_distinct_tickers(alerts):
    ranked = sorted(alerts, key=alert_rank, reverse=True)
    selected = []
    seen = set()
    for alert in ranked:
        direction = ticker_dedupe_key(alert)
        if direction in seen:
            continue
        seen.add(direction)
        selected.append(alert)
    return selected


def select_alerts(alerts, max_whales: int | None = None):
    """Whales first (largest premium, capped at `max_whales`), then the strongest regular alert per direction.
    Whales over the cap are skipped this cycle; they are not marked sent, so they can return later."""
    whales = sorted(
        (alert for alert in alerts if alert.long_dated_whale),
        key=lambda alert: (alert.estimated_premium, alert_rank(alert)),
        reverse=True,
    )[:max_whales]
    selected = list(whales)
    whale_symbols = {alert.snapshot.contract.symbol for alert in whales}
    regular = [alert for alert in alerts if not alert.long_dated_whale and alert.snapshot.contract.symbol not in whale_symbols]
    selected.extend(strongest_distinct_tickers(regular))
    return selected


def alert_rank(alert):
    return (
        severity_rank(alert.severity.value),
        1 if alert.alert_type == "ticker" else 0,
        alert.volume_delta_5m,
        alert.estimated_premium,
        alert.snapshot.vol_oi or 0,
    )


def ticker_dedupe_key(alert) -> str:
    return f"{alert.snapshot.contract.symbol}:{alert.snapshot.contract.side.value}"


def ticker_cooldown(alert, settings: Settings) -> int:
    return settings.symbol_cooldown_seconds
