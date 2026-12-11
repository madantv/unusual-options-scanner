"""R11: put/call ratio shift against each ticker's own history."""
import math
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from app.put_call import CALL_HEAVY, PUT_HEAVY, ShiftAlerts, daily_log_ratios, payload, put_call_shift
from app.volume_baseline import VolumeBaseline

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 28, 11, 0, tzinfo=ET)


def baseline_with(days: int, call=100_000, puts=(50_000, 60_000), symbol="NVDA", as_of="15:59:00"):
    """`days` complete past days with puts alternating between the two values (ratio 0.5 / 0.6)."""
    baseline = VolumeBaseline.__new__(VolumeBaseline)
    baseline.history = {f"{symbol}:CALL": {}, f"{symbol}:PUT": {}}
    for index in range(days):
        day = (date(2026, 12, 27) - timedelta(days=index)).isoformat()
        baseline.history[f"{symbol}:CALL"][day] = {"volume": call, "as_of": as_of}
        baseline.history[f"{symbol}:PUT"][day] = {"volume": puts[index % 2], "as_of": as_of}
    return baseline


class HistoryTests(unittest.TestCase):
    def test_uses_complete_days_before_today_only(self):
        baseline = baseline_with(12)
        baseline.history["NVDA:CALL"]["2026-12-28"] = {"volume": 1, "as_of": "15:59:00"}  # today
        baseline.history["NVDA:PUT"]["2026-12-28"] = {"volume": 9, "as_of": "15:59:00"}
        baseline.history["NVDA:CALL"]["2026-12-10"] = {"volume": 100, "as_of": "12:00:00"}  # partial day
        baseline.history["NVDA:PUT"]["2026-12-10"] = {"volume": 900, "as_of": "12:00:00"}
        ratios = daily_log_ratios(baseline, "NVDA", "2026-12-28")
        self.assertEqual(len(ratios), 12)
        self.assertAlmostEqual(math.exp(max(ratios)), 0.6)


class ShiftTests(unittest.TestCase):
    def test_put_heavy_day_scores_in_standard_deviations(self):
        shift = put_call_shift(baseline_with(12), "NVDA", 100_000, 150_000, NOW, 2_000)
        self.assertEqual((shift.direction, shift.history_days), (PUT_HEAVY, 12))
        self.assertAlmostEqual(shift.ratio, 1.5)
        self.assertAlmostEqual(shift.normal_ratio, math.sqrt(0.5 * 0.6))
        self.assertGreater(shift.z_score, 2)

    def test_call_heavy_is_negative(self):
        shift = put_call_shift(baseline_with(12), "NVDA", 300_000, 50_000, NOW, 2_000)
        self.assertEqual(shift.direction, CALL_HEAVY)
        self.assertLess(shift.z_score, -2)

    def test_stdev_floor_stops_tiny_changes_looking_huge(self):
        steady = baseline_with(12, puts=(50_000, 50_000))  # zero spread in history
        shift = put_call_shift(steady, "NVDA", 100_000, 52_000, NOW, 2_000)
        self.assertLess(abs(shift.z_score), 1)  # +4% on the ratio, measured against a 0.1 floor

    def test_needs_history_volume_and_time(self):
        cases = {"short history": (baseline_with(9), 100_000, 150_000, NOW),
                 "thin side": (baseline_with(12), 100_000, 1_500, NOW),
                 "before 10:00": (baseline_with(12), 100_000, 150_000, NOW.replace(hour=9, minute=45)),
                 "no puts": (baseline_with(12), 100_000, None, NOW)}
        for name, (baseline, calls, puts, now) in cases.items():
            with self.subTest(name):
                self.assertIsNone(put_call_shift(baseline, "NVDA", calls, puts, now, 2_000))


class StateTests(unittest.TestCase):
    def test_once_per_direction_per_day_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "put_call_state.json")
            shift = put_call_shift(baseline_with(12), "NVDA", 100_000, 150_000, NOW, 2_000)
            alerts = ShiftAlerts(path)
            self.assertTrue(alerts.is_new(shift, "2026-12-28"))
            alerts.mark(shift, "2026-12-28")
            self.assertFalse(ShiftAlerts(path).is_new(shift, "2026-12-28"))
            self.assertTrue(ShiftAlerts(path).is_new(shift, "2026-12-29"))
            flipped = put_call_shift(baseline_with(12), "NVDA", 300_000, 50_000, NOW, 2_000)
            self.assertTrue(ShiftAlerts(path).is_new(flipped, "2026-12-28"))

    def test_card_text(self):
        shift = put_call_shift(baseline_with(12), "NVDA", 100_000, 150_000, NOW, 2_000)
        embed = payload(shift, NOW)["embeds"][0]
        self.assertEqual(embed["title"], "🔴 NVDA PUT/CALL SHIFT · PUT-HEAVY")
        self.assertIn("ratio **1.50** vs a normal **0.55**", embed["description"])
        self.assertIn("over 12 days", embed["description"])


class ScannerTests(unittest.TestCase):
    def make_scanner(self, tmp, sent_ok=True, z=2.0):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.settings = Mock(put_call_enabled=True, put_call_min_z=z, put_call_min_volume=2_000)
        scanner.data = Mock(chain_volumes={"NVDA:CALL": 100_000, "NVDA:PUT": 150_000,
                                           "AAPL:CALL": 80_000, "AAPL:PUT": 40_000})
        scanner.volume_baseline = baseline_with(12)
        scanner.put_call_alerts = ShiftAlerts(os.path.join(tmp, "put_call_state.json"))
        scanner.discord = Mock(send_payload=Mock(return_value=sent_ok))
        scanner.notifiers = {"main": scanner.discord}
        return scanner

    def test_posts_once_for_a_shifted_ticker(self):
        with tempfile.TemporaryDirectory() as tmp:
            scanner = self.make_scanner(tmp)
            scanner.check_put_call_shifts(NOW)
            scanner.check_put_call_shifts(NOW)
            scanner.discord.send_payload.assert_called_once()  # NVDA once; AAPL has no history
            self.assertEqual(scanner.discord.send_payload.call_args.args[1], "put/call shift: NVDA")

    def test_failed_post_is_retried_next_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            scanner = self.make_scanner(tmp, sent_ok=False)
            scanner.check_put_call_shifts(NOW)
            scanner.check_put_call_shifts(NOW)
            self.assertEqual(scanner.discord.send_payload.call_count, 2)

    def test_threshold_and_switch_are_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            scanner = self.make_scanner(tmp, z=50.0)
            scanner.check_put_call_shifts(NOW)
            scanner.settings.put_call_enabled, scanner.settings.put_call_min_z = False, 1.0
            scanner.check_put_call_shifts(NOW)
            scanner.discord.send_payload.assert_not_called()


if __name__ == "__main__":
    unittest.main()
