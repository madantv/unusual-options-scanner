import unittest
from datetime import date, datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from app import outcome_report, performance_report
from app.config import Settings, Thresholds
from app.filters import STOCK_LIKE, WIDE_SPREAD, extrinsic_share, filter_reason, spread_pct
from app.models import OptionContract, OptionSide, OptionSnapshot
from app.rules import evaluate_contract

NOW = datetime(2026, 12, 11, 10, 30, tzinfo=ZoneInfo("America/New_York"))


def snap(strike=600.0, side=OptionSide.CALL, mark=3.0, spot=600.0, bid=None, ask=None, dte=0,
         volume=5000, oi=1000, symbol="META"):
    expiry = date(2026, 12, 11)
    contract = OptionContract(symbol, f"{symbol}  261211{side.value[0]}{int(strike * 1000):08d}", expiry, strike, side, dte)
    bid = mark - 0.05 if bid is None else bid
    ask = mark + 0.05 if ask is None else ask
    return OptionSnapshot(contract, volume, oi, mark, spot, NOW, bid=bid, ask=ask)


class StockLikeTests(unittest.TestCase):
    def test_extrinsic_share(self):
        self.assertEqual(extrinsic_share(snap(strike=610, mark=2.0)), 1.0)              # out of the money
        self.assertAlmostEqual(extrinsic_share(snap(strike=590, mark=12.5)), 0.2)      # $10 intrinsic of $12.50
        self.assertAlmostEqual(extrinsic_share(snap(strike=620, side=OptionSide.PUT, mark=20.4)), 0.4 / 20.4)

    def test_deep_itm_is_stock_like(self):
        self.assertEqual(filter_reason(snap(strike=540, mark=60.5), Thresholds()), STOCK_LIKE)

    def test_near_the_money_0dte_with_high_delta_passes(self):
        # $2 in the money on a $600 stock expiring today: delta ~0.9, but a third of the price is time value
        self.assertEqual(filter_reason(snap(strike=598, mark=3.0), Thresholds()), "")
        self.assertEqual(filter_reason(snap(strike=590, mark=10.2), Thresholds()), STOCK_LIKE)

    def test_missing_spot_or_mark_never_filters(self):
        self.assertEqual(filter_reason(snap(strike=540, mark=60.5, spot=None), Thresholds()), "")
        self.assertIsNone(extrinsic_share(snap(mark=0)))

    def test_threshold_is_a_setting(self):
        deep = snap(strike=590, mark=10.2)
        self.assertEqual(filter_reason(deep, Thresholds(min_extrinsic_share=0.0)), "")


class WideSpreadTests(unittest.TestCase):
    def test_spread_pct(self):
        self.assertAlmostEqual(spread_pct(snap(strike=610, bid=1.0, ask=1.5)), 0.4)
        self.assertIsNone(spread_pct(snap(strike=610, bid=0, ask=0.5)))

    def test_wide_spread_is_filtered(self):
        self.assertEqual(filter_reason(snap(strike=610, mark=1.5, bid=1.0, ask=2.0), Thresholds()), WIDE_SPREAD)

    def test_cheap_options_with_small_dollar_spread_pass(self):
        # 67% wide, but only $0.05: normal for a $0.07 contract
        self.assertEqual(filter_reason(snap(strike=640, mark=0.07, bid=0.05, ask=0.10), Thresholds()), "")

    def test_no_two_sided_quote_never_filters(self):
        self.assertEqual(filter_reason(snap(strike=610, mark=1.5, bid=0, ask=2.0), Thresholds()), "")


class RuleIntegrationTests(unittest.TestCase):
    def test_evaluate_contract_tags_filtered_flow(self):
        deep = evaluate_contract(snap(strike=540, mark=60.5, volume=5000, oi=500), 3000, Thresholds())
        clean = evaluate_contract(snap(strike=605, mark=2.5, volume=5000, oi=500), 3000, Thresholds())
        self.assertEqual(deep.filter_reason, STOCK_LIKE)
        self.assertEqual(clean.filter_reason, "")


class ScannerTests(unittest.TestCase):
    def make_scanner(self, snapshots):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.settings = Settings(core_universe={"META"})
        scanner.data = Mock(option_snapshots=Mock(return_value=snapshots))
        scanner.rolling = Mock(has_history=Mock(return_value=True), volume_delta=Mock(return_value=3000), iv_change=Mock(return_value=None))
        scanner.daily_report = Mock()
        scanner.deduper = Mock(should_send_contract=Mock(return_value=True), should_send_ticker=Mock(return_value=True))
        scanner.discord = Mock(send_group=Mock(return_value=True))
        scanner.notifiers = {"main": scanner.discord}
        scanner.alert_log = Mock()
        scanner.filtered_logged = set()
        return scanner

    def test_filtered_flow_is_logged_once_and_never_sent(self):
        scanner = self.make_scanner([snap(strike=540, mark=60.5, volume=5000, oi=500)])
        scanner.run_once()
        scanner.run_once()
        scanner.discord.send_group.assert_not_called()
        scanner.daily_report.record.assert_not_called()
        records = [r for call in scanner.alert_log.append.call_args_list for r in call.args[0]]
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0]["route"], records[0]["filter_reason"]), ("filtered", STOCK_LIKE))


def record(route, close, option_symbol, ask=2.0):
    return {"sent_at": "2026-12-11T10:30:00-05:00", "ticker": "META", "strike": 600.0, "side": "CALL", "dte": 0,
            "option_symbol": option_symbol, "severity": "HIGH", "route": route, "option_ask": ask, "option_mark": ask,
            "underlying_price": 600.0, "outcomes": {"close": {"underlying": 606.0, "option": close}},
            "peak": {"option": close, "at": None, "source": "close mark"}}


class ReportTests(unittest.TestCase):
    def test_scorecard_keeps_filtered_out_of_headline_but_shows_them(self):
        records = [record("main", 3.0, "A"), record("filtered", 1.0, "B")]
        self.assertEqual([r["option_symbol"] for r in performance_report.signals_for_day(records, date(2026, 12, 11))], ["A"])
        overview = performance_report.payload(records, date(2026, 12, 11))["embeds"][0]["fields"][0]["value"]
        self.assertIn("At close: 1 signals · win 100%", overview)
        self.assertIn("Filtered out (not sent), at peak: 1 signals · win 0%", overview)

    def test_outcome_report_compares_routes(self):
        text = outcome_report.report([record("main", 3.0, "A"), record("filtered", 1.0, "B")])
        self.assertIn("1 alerts sent, 1 filtered", text)
        self.assertIn("[close] by route (incl. filtered)", text)
        self.assertIn("filtered", text.split("by route (incl. filtered)")[1])


if __name__ == "__main__":
    unittest.main()
