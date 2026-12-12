import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.config import Thresholds
from app.discord import DiscordNotifier
from app.models import OptionContract, OptionSide, OptionSnapshot, Severity, TradeSide
from app.outcomes import alert_record
from app.rules import evaluate_contract
from app.trade_side import classify_trade_side, side_label

NOW = datetime(2026, 12, 11, 10, 30, tzinfo=ZoneInfo("America/New_York"))


def snap(last=2.10, bid=2.00, ask=2.10, age_seconds=30, volume=2500, oi=700, mark=2.05, dte=0):
    contract = OptionContract("NVDA", "NVDA  261211C00195000", date(2026, 12, 11), 195.0, OptionSide.CALL, dte)
    traded_at = None if age_seconds is None else NOW - timedelta(seconds=age_seconds)
    return OptionSnapshot(contract, volume, oi, mark, 193.86, NOW, bid=bid, ask=ask,
                          last_trade_time=traded_at, last_trade_price=last)


class ClassifyTests(unittest.TestCase):
    def test_prints_relative_to_the_quote(self):
        cases = [
            (2.10, TradeSide.BUY), (2.15, TradeSide.BUY),
            (2.00, TradeSide.SELL), (1.95, TradeSide.SELL),
            (2.08, TradeSide.LEAN_BUY), (2.02, TradeSide.LEAN_SELL),
            (2.05, TradeSide.UNKNOWN),
        ]
        for last, expected in cases:
            with self.subTest(last=last):
                self.assertEqual(classify_trade_side(snap(last=last)), expected)

    def test_missing_or_bad_data_is_unknown(self):
        for kwargs in ({"last": None}, {"bid": None}, {"ask": None}, {"age_seconds": None},
                       {"bid": 0}, {"bid": 2.2, "ask": 2.1}, {"last": 0}):
            with self.subTest(**kwargs):
                self.assertEqual(classify_trade_side(snap(**kwargs)), TradeSide.UNKNOWN)

    def test_stale_print_is_unknown(self):
        self.assertEqual(classify_trade_side(snap(age_seconds=301)), TradeSide.UNKNOWN)
        self.assertEqual(classify_trade_side(snap(age_seconds=300)), TradeSide.BUY)

    def test_labels_say_estimate(self):
        self.assertEqual(side_label(TradeSide.BUY), "🟢 bought at ask (est.)")
        self.assertEqual(side_label(TradeSide.SELL), "🔴 sold at bid (est.)")
        self.assertEqual(side_label(TradeSide.UNKNOWN), "")


class ScoringTests(unittest.TestCase):
    def evaluate(self, last, **thresholds):
        return evaluate_contract(snap(last=last), 2141, Thresholds(**thresholds))

    def test_buy_adds_and_sell_subtracts_a_point(self):
        bought = self.evaluate(2.10, min_score=1)
        sold = self.evaluate(2.00, min_score=1)
        neutral = self.evaluate(2.05, min_score=1)
        self.assertEqual(bought.trade_side, TradeSide.BUY)
        self.assertIn("last print at or above the ask", bought.reasons)
        self.assertIn("last print at or below the bid", sold.reasons)
        self.assertNotIn("last print at or above the ask", neutral.reasons)

    def test_sell_can_drop_a_borderline_signal(self):
        # volume + vol/OI + 5m acceleration + large premium = 4 points; a sell print takes one away
        self.assertIsNotNone(self.evaluate(2.05, min_score=4))
        self.assertIsNone(self.evaluate(2.00, min_score=4))

    def test_require_aggressor_blocks_unbought_whales_and_extreme(self):
        whale_snap = dict(volume=50_000, oi=40_000, mark=20.0, dte=45, bid=19.9, ask=20.1)
        sold = evaluate_contract(snap(last=19.9, **whale_snap), 50_000, Thresholds(require_aggressor=True))
        # bought at the ask plus ticker volume 4x normal: the two confirmations EXTREME needs (R14.1)
        bought = evaluate_contract(snap(last=20.1, **whale_snap), 50_000, Thresholds(require_aggressor=True), rel_volume=4.0)
        self.assertFalse(sold.long_dated_whale)
        self.assertNotEqual(sold.severity, Severity.EXTREME)
        self.assertTrue(bought.long_dated_whale)
        self.assertEqual(bought.severity, Severity.EXTREME)

    def test_aggressor_rule_is_off_by_default(self):
        whale_snap = dict(volume=50_000, oi=40_000, mark=20.0, dte=45, bid=19.9, ask=20.1)
        sold = evaluate_contract(snap(last=19.9, **whale_snap), 50_000, Thresholds())
        self.assertTrue(sold.long_dated_whale)


class OutputTests(unittest.TestCase):
    def test_cards_show_side_and_log_records_it(self):
        alert = evaluate_contract(snap(last=2.10), 2141, Thresholds(min_score=1))
        notifier = DiscordNotifier("")
        self.assertIn("bought at ask (est.)", notifier.group_payload([alert])["embeds"][0]["description"])
        fields = {f["name"]: f["value"] for f in notifier.payload(alert)["embeds"][0]["fields"]}
        self.assertIn("🟢 bought at ask (est.)", fields["Context"])
        self.assertEqual(alert_record(alert, "main", NOW)["trade_side"], "BUY")

    def test_unknown_side_is_not_shown(self):
        alert = evaluate_contract(snap(last=None), 2141, Thresholds(min_score=1))
        notifier = DiscordNotifier("")
        self.assertNotIn("(est.)", notifier.group_payload([alert])["embeds"][0]["description"])
        fields = {f["name"]: f["value"] for f in notifier.payload(alert)["embeds"][0]["fields"]}
        self.assertNotIn("(est.)", fields.get("Context", ""))


if __name__ == "__main__":
    unittest.main()
