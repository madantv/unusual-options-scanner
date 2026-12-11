"""R9: implied volatility change over the 5-minute window."""
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.card_context import context_line
from app.config import Thresholds
from app.models import OptionContract, OptionSide, OptionSnapshot
from app.outcomes import alert_record
from app.rules import evaluate_contract
from app.schwab import implied_vol
from app.state import RollingState

NOW = datetime(2026, 12, 11, 11, 0, tzinfo=ZoneInfo("America/New_York"))


def snap(iv=48.0, at=NOW, volume=2500, dte=3):
    contract = OptionContract("NVDA", "NVDA  261214C00130000", date(2026, 12, 14), 130.0, OptionSide.CALL, dte)
    return OptionSnapshot(contract, volume, 700, 2.05, 128.0, at, bid=2.0, ask=2.1, implied_vol=iv)


class ParseTests(unittest.TestCase):
    def test_placeholders_are_dropped(self):
        self.assertEqual(implied_vol(48.27), 48.27)
        for raw in (-999.0, 0, "NaN", None, 5000):
            with self.subTest(raw=raw):
                self.assertIsNone(implied_vol(raw))


class WindowTests(unittest.TestCase):
    def test_change_over_the_same_window_as_volume(self):
        rolling = RollingState()
        for minutes, iv, volume in ((-6, 45.0, 1000), (-5, 46.0, 1200), (-1, 47.5, 2000)):
            rolling.record(snap(iv, NOW + timedelta(minutes=minutes), volume))
        current = snap(49.1, NOW, 2500)
        rolling.record(current)
        self.assertAlmostEqual(rolling.iv_change(current), 3.1)  # against the 5-minute-old reading
        self.assertEqual(rolling.volume_delta(current), 1300)

    def test_no_reading_without_history_or_iv(self):
        rolling = RollingState()
        first = snap()
        rolling.record(first)
        self.assertIsNone(rolling.iv_change(first))
        rolling.record(snap(None, NOW + timedelta(minutes=5)))
        self.assertIsNone(rolling.iv_change(snap(None, NOW + timedelta(minutes=5))))


class ScoringTests(unittest.TestCase):
    def evaluate(self, iv_change, delta=2141, dte=3, **thresholds):
        return evaluate_contract(snap(dte=dte), delta, Thresholds(min_score=1, **thresholds), iv_change=iv_change)

    def test_iv_rise_with_volume_burst_adds_a_point(self):
        self.assertIn("IV up 3.1 pts with a 5m volume burst", self.evaluate(3.1).reasons)

    def test_small_rise_or_no_burst_adds_nothing(self):
        self.assertFalse(any("IV up" in r for r in self.evaluate(1.9).reasons))
        quiet = self.evaluate(3.1, delta=200)  # under the 5-minute burst threshold
        self.assertFalse(any("IV up" in r for r in (quiet.reasons if quiet else [])))

    def test_0dte_is_ignored(self):
        alert = self.evaluate(6.0, dte=0)
        self.assertIsNone(alert.iv_change)
        self.assertFalse(any("IV up" in r for r in alert.reasons))

    def test_threshold_is_a_setting(self):
        self.assertFalse(any("IV up" in r for r in self.evaluate(3.1, iv_rise_min=4.0).reasons))


class OutputTests(unittest.TestCase):
    def test_card_and_log_show_it(self):
        alert = evaluate_contract(snap(), 2141, Thresholds(min_score=1), iv_change=3.1)
        self.assertIn("IV +3.1", context_line(alert))
        record = alert_record(alert, "main", NOW)
        self.assertEqual((record["implied_vol"], record["iv_change"]), (48.0, 3.1))

    def test_falling_iv_shows_with_its_sign(self):
        alert = evaluate_contract(snap(), 2141, Thresholds(min_score=1), iv_change=-1.4)
        self.assertIn("IV -1.4", context_line(alert))


if __name__ == "__main__":
    unittest.main()
