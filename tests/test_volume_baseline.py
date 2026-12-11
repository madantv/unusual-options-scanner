"""R6: each ticker's option volume against its own normal."""
import json
import os
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from app.config import Settings, Thresholds
from app.discord import DiscordNotifier
from app.models import OptionContract, OptionSide, OptionSnapshot
from app.outcomes import alert_record
from app.rules import evaluate_contract
from app.volume_baseline import HISTORY_DAYS, VolumeBaseline, session_fraction

ET = ZoneInfo("America/New_York")
TODAY = date(2026, 12, 11)
KEY = "NVDA:CALL"


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ET)


def baseline_with_days(path, volumes, as_of=(15, 55)):
    """History of complete days ending yesterday, oldest first."""
    baseline = VolumeBaseline(path)
    for offset, volume in enumerate(reversed(volumes), start=1):
        baseline.record({KEY: volume}, at(TODAY - timedelta(days=offset), *as_of))
    return baseline


class SessionFractionTests(unittest.TestCase):
    def test_curve_runs_from_zero_to_one_and_never_falls(self):
        self.assertEqual(session_fraction(time(9, 0)), 0.0)
        self.assertEqual(session_fraction(time(16, 0)), 1.0)
        self.assertEqual(session_fraction(time(17, 0)), 1.0)
        minutes = [time(9 + (30 + m) // 60, (30 + m) % 60) for m in range(0, 391, 5)]
        shares = [session_fraction(t) for t in minutes]
        self.assertEqual(shares, sorted(shares))

    def test_morning_is_heavier_than_linear(self):
        self.assertGreater(session_fraction(time(10, 30)), 60 / 390)


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "history.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_ratio_against_normal_scaled_for_time_of_day(self):
        baseline = baseline_with_days(self.path, [100_000] * 5)
        now = at(TODAY, 12, 30)  # 53% of a normal day traded by now
        self.assertAlmostEqual(baseline.rel_volume(KEY, 159_000, now), 3.0)

    def test_needs_five_complete_days(self):
        baseline = baseline_with_days(self.path, [100_000] * 4)
        self.assertIsNone(baseline.rel_volume(KEY, 300_000, at(TODAY, 12, 30)))

    def test_no_ratio_before_ten(self):
        baseline = baseline_with_days(self.path, [100_000] * 5)
        self.assertIsNone(baseline.rel_volume(KEY, 300_000, at(TODAY, 9, 50)))

    def test_partial_days_are_left_out_of_the_average(self):
        baseline = baseline_with_days(self.path, [100_000] * 5)
        baseline.record({KEY: 10_000}, at(TODAY - timedelta(days=6), 11, 0))  # scanner stopped at 11:00
        self.assertEqual(baseline.normal_daily_volume(KEY, TODAY.isoformat()), 100_000)

    def test_today_is_not_part_of_its_own_normal(self):
        baseline = baseline_with_days(self.path, [100_000] * 5)
        baseline.record({KEY: 900_000}, at(TODAY, 15, 55))
        self.assertEqual(baseline.normal_daily_volume(KEY, TODAY.isoformat()), 100_000)

    def test_keeps_the_days_max_and_ignores_missing_or_zero(self):
        baseline = VolumeBaseline(self.path)
        baseline.record({KEY: 50_000}, at(TODAY, 11))
        baseline.record({KEY: 0, "AMD:PUT": 10}, at(TODAY, 11, 5))
        baseline.record({"AMD:PUT": 20}, at(TODAY, 11, 10))  # NVDA chain failed this scan
        self.assertEqual(baseline.history[KEY][TODAY.isoformat()]["volume"], 50_000)
        self.assertEqual(baseline.history["AMD:PUT"][TODAY.isoformat()]["volume"], 20)

    def test_history_is_pruned(self):
        baseline = baseline_with_days(self.path, [100_000] * 30)
        self.assertEqual(len(baseline.history[KEY]), HISTORY_DAYS + 1)

    def test_save_and_reload_and_bad_file(self):
        baseline = baseline_with_days(self.path, [100_000] * 5)
        baseline.save()
        self.assertEqual(VolumeBaseline(self.path).history, baseline.history)
        with open(self.path, "w") as f:
            f.write("{not json")
        with self.assertLogs("app.volume_baseline", "WARNING"):
            self.assertEqual(VolumeBaseline(self.path).history, {})


def snap():
    contract = OptionContract("NVDA", "NVDA  261211C00195000", TODAY, 195.0, OptionSide.CALL, 0)
    return OptionSnapshot(contract, 2500, 700, 2.05, 193.86, at(TODAY, 12, 30), bid=2.0, ask=2.1)


class ScoringAndOutputTests(unittest.TestCase):
    def test_three_times_normal_adds_a_point(self):
        busy = evaluate_contract(snap(), 2141, Thresholds(min_score=1), rel_volume=3.4)
        normal = evaluate_contract(snap(), 2141, Thresholds(min_score=1), rel_volume=2.9)
        self.assertIn("NVDA call volume 3.4x its normal", busy.reasons)
        self.assertFalse(any("its normal" in reason for reason in normal.reasons))

    def test_threshold_is_a_setting(self):
        alert = evaluate_contract(snap(), 2141, Thresholds(min_score=1, rel_volume_min=5.0), rel_volume=3.4)
        self.assertFalse(any("its normal" in reason for reason in alert.reasons))

    def test_cards_show_and_log_records_it(self):
        alert = evaluate_contract(snap(), 2141, Thresholds(min_score=1), rel_volume=3.4)
        notifier = DiscordNotifier("")
        self.assertIn("3.4× normal", notifier.group_payload([alert])["embeds"][0]["description"])
        fields = {f["name"]: f["value"] for f in notifier.payload(alert)["embeds"][0]["fields"]}
        self.assertEqual(fields["Vs Normal"], "3.4× normal")
        self.assertEqual(alert_record(alert, "main", at(TODAY, 12, 30))["rel_volume"], 3.4)

    def test_unknown_ratio_is_not_shown(self):
        alert = evaluate_contract(snap(), 2141, Thresholds(min_score=1))
        self.assertNotIn("normal", DiscordNotifier("").group_payload([alert])["embeds"][0]["description"])


class ChainTotalTests(unittest.TestCase):
    def test_totals_cover_the_whole_chain_before_the_near_spot_filter(self):
        from app.schwab import SchwabClient
        client = SchwabClient.__new__(SchwabClient)
        client.chain_volumes = {}
        far = OptionContract("NVDA", "NVDA  261211C00400000", TODAY, 400.0, OptionSide.CALL, 0)
        near = snap()
        client.record_chain_volumes([near, OptionSnapshot(far, 900, 10, 0.01, 193.86, near.timestamp)])
        self.assertEqual(client.chain_volumes, {"NVDA:CALL": 3400})


class ScannerTests(unittest.TestCase):
    def test_scanner_records_totals_and_passes_ratios(self):
        from app.scanner import Scanner
        with tempfile.TemporaryDirectory() as tmp:
            scanner = Scanner.__new__(Scanner)
            scanner.settings = Settings()
            scanner.data = Mock(chain_volumes={KEY: 159_000})
            scanner.volume_baseline = baseline_with_days(os.path.join(tmp, "h.json"), [100_000] * 5)
            ratios = scanner.relative_volumes(at(TODAY, 12, 30))
            self.assertAlmostEqual(ratios[KEY], 3.0)
            with open(os.path.join(tmp, "h.json")) as f:
                self.assertEqual(json.load(f)[KEY][TODAY.isoformat()]["volume"], 159_000)

    def test_sources_without_totals_give_no_ratios(self):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.data = Mock()  # mock mode: no chain_volumes dict
        self.assertEqual(scanner.relative_volumes(at(TODAY, 12, 30)), {})


if __name__ == "__main__":
    unittest.main()
