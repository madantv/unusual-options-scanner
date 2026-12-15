"""R24: Goldbach level distance on cards and in the alert log."""
import unittest
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import goldbach
from app.card_context import context_line
from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity
from app.outcomes import alert_record

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=ZoneInfo("America/New_York"))


def snap(spot=500.0):
    contract = OptionContract("AAPL", "AAPL  261218C00510000", date(2026, 12, 18), 510.0, OptionSide.CALL, 4)
    return OptionSnapshot(contract, 5000, 500, 2.0, spot, NOW)


def alert(spot=500.0):
    return Alert("contract", Severity.HIGH, "x", snap(spot), [], 500, 200_000)


class LevelTests(unittest.TestCase):
    def test_levels_are_the_prime_pairs_that_sum_to_100_mirrored(self):
        percents = [level.percent for level in goldbach.levels(0.0, 100)]
        self.assertEqual(percents, [0, 3, 11, 17, 29, 41, 47, 50, 53, 59, 71, 83, 89, 97, 100])
        names = {level.percent: level.name for level in goldbach.levels(0.0, 100)}
        self.assertEqual((names[3], names[97], names[11], names[50]), ("RB", "RB", "OB", "EQ"))

    def test_range_low_is_the_multiple_of_the_size_just_under_spot(self):
        self.assertEqual(goldbach.range_low(500.0, 243), 486.0)
        self.assertEqual(goldbach.range_low(486.0, 243), 486.0)
        self.assertEqual(goldbach.range_low(80.0, 81), 0.0)

    def test_nearest_level_and_signed_distance(self):
        position = goldbach.nearest_level(500.0, 243)
        self.assertEqual((position.level.name, position.level.percent), ("RB", 3))
        self.assertAlmostEqual(position.level.price, 493.29)
        self.assertAlmostEqual(position.distance_pct, 1.342, places=3)
        below = goldbach.nearest_level(510.0, 243)  # OB 11% is 512.73, just above spot
        self.assertEqual(below.level.name, "OB")
        self.assertLess(below.distance_pct, 0)

    def test_range_size_is_the_largest_power_of_3_within_a_tenth_of_spot(self):
        cases = {6000.0: 243, 5800.0: 243, 2430.0: 243, 2429.0: 81, 600.0: 27, 180.0: 9, 100.0: 9,
                 45.0: 3, 25.0: 3, 3.0: 3}
        for spot, size in cases.items():
            self.assertEqual(goldbach.dealing_range_size(spot), size, spot)

    def test_no_range_below_the_smallest_size(self):
        for spot in (2.99, 1.5, 0.5):
            self.assertIsNone(goldbach.dealing_range_size(spot))

    def test_real_spot_gets_a_tag_on_the_card(self):
        self.assertIn("📐 Goldbach", context_line(alert(spot=600.0)))

    def test_bad_inputs_give_no_position(self):
        for spot, size in ((None, 243), (0.0, 243), (-5.0, 243), (500.0, 0), (500.0, None)):
            self.assertIsNone(goldbach.position(spot, size))


class CardAndLogTests(unittest.TestCase):
    def test_label_format(self):
        self.assertEqual(goldbach.label(goldbach.nearest_level(500.0, 243)), "📐 Goldbach RB 3% $493.29 (+1.34%) · PO3 243")

    def test_context_line_ends_with_the_tag_when_a_size_is_known(self):
        with patch("app.goldbach.dealing_range_size", return_value=243):
            self.assertTrue(context_line(alert()).endswith("📐 Goldbach RB 3% $493.29 (+1.34%) · PO3 243"))

    def test_tag_is_left_out_without_a_size_or_spot(self):
        with patch("app.goldbach.dealing_range_size", return_value=None):
            self.assertNotIn("Goldbach", context_line(alert()))
        with patch("app.goldbach.dealing_range_size", return_value=243):
            self.assertNotIn("Goldbach", context_line(alert(spot=None)))

    def test_alert_log_records_the_level(self):
        with patch("app.goldbach.dealing_range_size", return_value=243):
            record = alert_record(alert(), "test", NOW)
        self.assertEqual((record["goldbach_level"], record["goldbach_range"]), ("RB 3", 243))
        self.assertAlmostEqual(record["goldbach_distance_pct"], 1.342, places=3)

    def test_alert_log_has_empty_fields_without_a_size(self):
        with patch("app.goldbach.dealing_range_size", return_value=None):
            record = alert_record(alert(), "test", NOW)
        self.assertEqual((record["goldbach_level"], record["goldbach_distance_pct"], record["goldbach_range"]),
                         (None, None, None))


if __name__ == "__main__":
    unittest.main()
