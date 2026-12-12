"""R16: the weekly calibration card."""
import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, time, timedelta
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from app import calibration
from app.config import Settings, Thresholds

ET = ZoneInfo("America/New_York")
FRIDAY = date(2026, 12, 18)
MONDAY = date(2026, 12, 14)


def rec(day=MONDAY, symbol="AAA", severity="HIGH", close=3.3, ask=3.0, route="main", trade_side="BUY",
        filter_reason="", minute=0):
    return {"sent_at": datetime.combine(day, time(10, minute), ET).isoformat(), "ticker": symbol, "strike": 600.0,
            "side": "CALL", "dte": 4, "option_symbol": f"{symbol}{day:%d}{minute}", "severity": severity,
            "route": route, "trade_side": trade_side, "filter_reason": filter_reason, "option_ask": ask,
            "option_mark": ask, "outcomes": {"close": {"underlying": 600.0, "option": close}}}


class WeekTests(unittest.TestCase):
    def test_week_runs_monday_to_friday(self):
        self.assertEqual(calibration.week_days(FRIDAY), [MONDAY, date(2026, 12, 15), date(2026, 12, 16),
                                                         date(2026, 12, 17), FRIDAY])

    def test_latest_friday(self):
        self.assertEqual(calibration.latest_friday(date(2026, 12, 20)), FRIDAY)    # Sunday
        self.assertEqual(calibration.latest_friday(FRIDAY), FRIDAY)
        self.assertEqual(calibration.latest_friday(date(2026, 12, 17)), date(2026, 12, 11))

    def test_week_summary_lines(self):
        records = [rec(severity="EXTREME", close=3.6), rec(symbol="BBB", close=2.7, trade_side="SELL", minute=1),
                   rec(day=date(2026, 12, 15), symbol="CCC", route="0dte", minute=2),
                   rec(symbol="DDD", route="filtered", filter_reason="spread", close=2.4, minute=3)]
        summary = calibration.week_summary(records, calibration.week_days(FRIDAY))
        self.assertIn("Mon Dec 14: 2 cards · EXTREME 50%", summary["days"])
        self.assertIn("Tue Dec 15: 1 cards · EXTREME 0%", summary["days"])
        self.assertIn("Week: 1.5 cards a day (goal 20–60) · EXTREME 33% (goal under 10%)", summary["days"])
        self.assertIn("**EXTREME** 1 signals · win 100%", summary["severity"])
        self.assertIn("**SELL** 1 signals · win 0%", summary["trade_side"])
        self.assertIn("**0dte** 1 signals", summary["route"])
        self.assertIn("**spread** 1 signals · win 0%", summary["held_back"])

    def test_days_without_cards_are_skipped(self):
        summary = calibration.week_summary([rec()], calibration.week_days(FRIDAY))
        self.assertNotIn("Wed", summary["days"])


def fake_replay(cards_by_value):
    """A replay stand-in: each setting value yields N EXTREME-free cards a day, all winners."""
    def replay(rows, settings):
        n = cards_by_value(settings)
        day = rows[0]["day"]
        return [rec(day=day, symbol=f"S{i}", minute=i % 60) | {"option_symbol": f"S{i}{day}"} for i in range(n)]
    return replay


def live_prices(records, _live):
    return records


class SuggestionTests(unittest.TestCase):
    def tapes(self, days=3):
        return {day: [{"day": day}] for day in calibration.week_days(FRIDAY)[:days]}

    def test_too_few_tape_days_means_no_suggestions(self):
        text = calibration.suggestions(self.tapes(days=2), [], Settings(), replay_fn=fake_replay(lambda s: 30),
                                       price_fn=live_prices)
        self.assertIn("Only 2 days of tape", text)

    def test_picks_the_value_that_meets_the_goals(self):
        # budget 40 -> 40 cards, 60 -> 70 (too many), 80 -> 80 (too many)
        cards = lambda s: {40: 40, 60: 70, 80: 80}.get(s.daily_card_budget, 70)
        text = calibration.suggestions(self.tapes(), [], Settings(), replay_fn=fake_replay(cards), price_fn=live_prices)
        self.assertIn("UOA_DAILY_CARD_BUDGET: try 40 (now 60)", text)
        self.assertIn("40 cards/day", text)

    def test_keeps_current_when_it_is_best(self):
        cards = lambda s: 30 if s.daily_card_budget == 60 else 90
        text = calibration.suggestions(self.tapes(), [], Settings(), replay_fn=fake_replay(cards), price_fn=live_prices)
        self.assertIn("UOA_DAILY_CARD_BUDGET: keep 60", text)

    def test_says_when_no_value_meets_both_goals(self):
        text = calibration.suggestions(self.tapes(), [], Settings(), replay_fn=fake_replay(lambda s: 90),
                                       price_fn=live_prices)
        self.assertIn("UOA_DAILY_CARD_BUDGET: no value met both goals", text)

    def test_too_few_measured_signals_is_not_suggested(self):
        # budget 40 meets both goals (20 cards a day) but only 5 a day have close prices: 15 < 50
        cards = lambda s: 20 if s.daily_card_budget == 40 else 90

        def few_prices(records, _live):
            return [r if int(r["ticker"][1:]) < 5 else {**r, "outcomes": {}} for r in records]
        text = calibration.suggestions(self.tapes(), [], Settings(), replay_fn=fake_replay(cards), price_fn=few_prices)
        self.assertNotIn("try 40", text)
        self.assertIn("fewer than 50 measured", text)

    def test_each_setting_is_varied_alone(self):
        seen = []

        def replay(rows, settings):
            seen.append((settings.daily_card_budget, settings.thresholds.extreme_min_confirmations,
                         settings.spread_max_volume_diff))
            return []
        calibration.suggestions(self.tapes(), [], Settings(), replay_fn=replay, price_fn=live_prices)
        variants = set(seen)
        self.assertIn((60, 2, 0.10), variants)
        self.assertIn((40, 2, 0.10), variants)
        self.assertIn((60, 3, 0.10), variants)
        self.assertIn((60, 2, 0.20), variants)
        self.assertNotIn((40, 3, 0.10), variants)
        self.assertEqual(len(seen), 7 * 3)      # current + 6 alternatives, for each of 3 days

    def test_each_days_tape_is_read_once(self):
        from app.tape import TapeWriter, to_row
        from tests.test_tape_replay import SCAN_1, snap
        with tempfile.TemporaryDirectory() as tmp:
            for offset in range(3):          # Mon, Tue, Wed taped; Thu and Fri not
                at = SCAN_1 + timedelta(days=offset)
                TapeWriter(tmp, keep_days=30).write(at, [to_row(at, snap(ts=at), 20000, None, None)])
            tapes = calibration.week_tapes(tmp, FRIDAY)
            self.assertEqual(sorted(tapes), calibration.week_days(FRIDAY)[:3])
            with patch("app.calibration.read_tape", wraps=calibration.read_tape) as read:
                calibration.suggestions(tapes, [], Settings(), replay_fn=lambda rows, s: [], price_fn=live_prices)
            self.assertEqual(read.call_count, 3)

    def test_variant_changes_only_its_setting(self):
        base = Settings(daily_card_budget=55, thresholds=Thresholds(extreme_min_confirmations=2))
        variant = calibration.with_setting(base, "UOA_EXTREME_MIN_CONFIRMATIONS", "3")
        self.assertEqual(variant.thresholds.extreme_min_confirmations, 3)
        self.assertEqual(variant.daily_card_budget, 55)
        spy = calibration.with_setting(Settings(), "UOA_EXTREME_MIN_CONFIRMATIONS", "3")
        self.assertTrue(all(t.extreme_min_confirmations == 3 for t in spy.symbol_overrides.values()))


class PayloadTests(unittest.TestCase):
    def test_payload_has_week_breakdowns_and_suggestions(self):
        payload = calibration.payload([rec()], {}, FRIDAY, Settings(), replay_fn=fake_replay(lambda s: 30),
                                      price_fn=live_prices)
        embed = payload["embeds"][0]
        self.assertIn("Dec 14 – Dec 18", embed["title"])
        names = [field["name"] for field in embed["fields"]]
        self.assertEqual(names[0], "Week")
        self.assertIn("Suggestions (replayed, not applied)", names)
        self.assertTrue(all(len(field["value"]) <= 1024 for field in embed["fields"]))
        self.assertIn("never changes settings", embed["footer"]["text"])


class ScannerScheduleTests(unittest.TestCase):
    def make_scanner(self, tmp):
        from app.scanner import Scanner
        from app.performance_report import ScorecardSchedule
        scanner = Scanner.__new__(Scanner)
        scanner.settings = Settings(data_dir=tmp)
        scanner.calibration_schedule = ScorecardSchedule(os.path.join(tmp, "calibration_state.json"), time(16, 45))
        scanner.calibration_thread = None
        scanner.alert_log = Mock(load=Mock(return_value=[rec()]))
        scanner.notifiers = {"recap": Mock(send_payload=Mock(return_value=True))}
        scanner.discord = Mock()
        return scanner

    def test_due_only_on_friday_after_the_set_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            scanner = self.make_scanner(tmp)
            self.assertFalse(scanner.calibration_due(datetime(2026, 12, 18, 16, 30, tzinfo=ET)))
            self.assertTrue(scanner.calibration_due(datetime(2026, 12, 18, 16, 50, tzinfo=ET)))
            self.assertFalse(scanner.calibration_due(datetime(2026, 12, 17, 16, 50, tzinfo=ET)))   # Thursday

    def test_posts_to_recap_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            scanner = self.make_scanner(tmp)
            now = datetime(2026, 12, 18, 16, 50, tzinfo=ET)
            with patch("app.scanner.calibration_payload", return_value={"embeds": []}) as build:
                scanner.send_calibration(now)
            scanner.notifiers["recap"].send_payload.assert_called_once()
            build.assert_called_once()
            self.assertFalse(scanner.calibration_due(now))

    def test_failure_is_logged_and_retried_next_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            scanner = self.make_scanner(tmp)
            now = datetime(2026, 12, 18, 16, 50, tzinfo=ET)
            with patch("app.scanner.calibration_payload", side_effect=OSError("disk")):
                scanner.send_calibration(now)
            self.assertTrue(scanner.calibration_due(now))


class CliTests(unittest.TestCase):
    def test_preview_prints_without_posting(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"DATA_DIR": tmp}):
            out = io.StringIO()
            with redirect_stdout(out):
                code = calibration.main(["2026-12-18"])
        self.assertEqual(code, 0)
        self.assertIn("Weekly Calibration", out.getvalue())
        self.assertIn("Only 0 days of tape", out.getvalue())


if __name__ == "__main__":
    unittest.main()
