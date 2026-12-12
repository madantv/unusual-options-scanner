import unittest
from datetime import date, datetime
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from app import outcome_report, performance_report
from app.config import Settings, Thresholds
from app.filters import (RATIO_SPREAD, SPREAD, STOCK_LIKE, WIDE_SPREAD, extrinsic_share, filter_reason,
                         mark_spread_legs, spread_pct)
from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity, TradeSide
from app.trade_side import classify_trade_side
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
        scanner.card_budget = Mock(used=Mock(return_value=0))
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

    def test_spread_legs_are_logged_as_filtered_and_never_sent(self):
        scanner = self.make_scanner([leg(600, BOUGHT), leg(610, SOLD)])
        scanner.run_once()
        scanner.discord.send_group.assert_not_called()
        scanner.daily_report.record.assert_not_called()
        records = [r for call in scanner.alert_log.append.call_args_list for r in call.args[0]]
        self.assertTrue(records)
        self.assertEqual({(r["route"], r["filter_reason"]) for r in records}, {("filtered", SPREAD)})

    def test_one_way_flow_next_to_it_is_still_sent(self):
        scanner = self.make_scanner([leg(600, BOUGHT), leg(610, BOUGHT)])
        scanner.run_once()
        scanner.discord.send_group.assert_called()
        scanner.daily_report.record.assert_called()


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



WEEKLY = date(2026, 12, 18)
BOUGHT, SOLD, MIDPOINT = 3.10, 2.90, 3.00  # last print against a 2.90 x 3.10 quote
MAX_DIFF = 0.10


def leg(strike, last, expiry=WEEKLY, side=OptionSide.CALL, symbol="META"):
    contract = OptionContract(symbol, f"{symbol}  {expiry:%y%m%d}{side.value[0]}{int(strike * 1000):08d}",
                              expiry, strike, side, (expiry - NOW.date()).days)
    return OptionSnapshot(contract, 5000, 1000, 3.0, 600.0, NOW, bid=2.90, ask=3.10,
                          last_trade_time=NOW, last_trade_price=last)


def leg_alert(snapshot, delta=1000, whale=False):
    return Alert("contract", Severity.HIGH, snapshot.contract.symbol, snapshot, [], delta, snapshot.mark * delta * 100,
                 long_dated_whale=whale, trade_side=classify_trade_side(snapshot))


def held_back(alerts, moves, max_diff=MAX_DIFF):
    return [alert.snapshot.contract.strike for alert in mark_spread_legs(alerts, moves, max_diff)
            if alert.filter_reason == SPREAD]


class SpreadLegTests(unittest.TestCase):
    """R12.5: a bought leg and a sold leg of the same size in one scan are a spread, not direction."""

    def test_vertical_is_held_back_when_the_sold_leg_never_qualified(self):
        bought, sold = leg(600, BOUGHT), leg(610, SOLD)
        self.assertEqual(held_back([leg_alert(bought)], [(bought, 1000), (sold, 980)]), [600])

    def test_both_legs_held_back_when_both_qualified(self):
        bought, sold = leg(600, BOUGHT), leg(610, SOLD)
        self.assertEqual(held_back([leg_alert(bought), leg_alert(sold)], [(bought, 1000), (sold, 1000)]), [600, 610])

    def test_same_side_legs_are_a_sweep_not_a_spread(self):
        first, second = leg(600, BOUGHT), leg(605, BOUGHT)
        self.assertEqual(held_back([leg_alert(first)], [(first, 1000), (second, 1000)]), [])

    def test_unknown_side_never_filters(self):
        bought, unclear = leg(600, BOUGHT), leg(610, MIDPOINT)
        self.assertEqual(held_back([leg_alert(bought)], [(bought, 1000), (unclear, 1000)]), [])
        self.assertEqual(held_back([leg_alert(unclear)], [(unclear, 1000), (leg(610, SOLD), 1000)]), [])

    def test_sizes_must_match_within_the_setting(self):
        bought, sold = leg(600, BOUGHT), leg(610, SOLD)
        self.assertEqual(held_back([leg_alert(bought)], [(bought, 1000), (sold, 700)]), [])
        self.assertEqual(held_back([leg_alert(bought)], [(bought, 1000), (sold, 700)], max_diff=0.35), [600])

    def test_same_strike_roll_to_a_later_expiry_is_held_back(self):
        closing, opening = leg(600, SOLD), leg(600, BOUGHT, expiry=date(2026, 12, 24))
        self.assertEqual(held_back([leg_alert(opening)], [(closing, 1000), (opening, 1000)]), [600])

    def test_long_dated_whale_roll_is_held_back(self):
        closing, opening = leg(600, SOLD, expiry=date(2027, 1, 15)), leg(600, BOUGHT, expiry=date(2027, 1, 22))
        self.assertEqual(held_back([leg_alert(opening, whale=True)], [(closing, 1000), (opening, 1000)]), [600])

    def test_different_strike_and_expiry_is_not_matched(self):
        bought, sold = leg(600, BOUGHT), leg(610, SOLD, expiry=date(2026, 12, 24))
        self.assertEqual(held_back([leg_alert(bought)], [(bought, 1000), (sold, 1000)]), [])

    def test_risk_reversal_is_directional_and_kept(self):
        # bought calls and sold puts both bet on a rise, so they don't cancel out
        call, put = leg(610, BOUGHT), leg(590, SOLD, side=OptionSide.PUT)
        self.assertEqual(held_back([leg_alert(call)], [(call, 1000), (put, 1000)]), [])

    def test_other_tickers_never_match(self):
        bought, sold = leg(600, BOUGHT), leg(610, SOLD, symbol="AAPL")
        self.assertEqual(held_back([leg_alert(bought)], [(bought, 1000), (sold, 1000)]), [])

    def test_alerts_are_copied_not_changed(self):
        bought, sold = leg(600, BOUGHT), leg(610, SOLD)
        alert = leg_alert(bought)
        mark_spread_legs([alert], [(bought, 1000), (sold, 1000)], MAX_DIFF)
        self.assertEqual(alert.filter_reason, "")

    def test_setting_from_env(self):
        from app.config import load_settings
        self.assertEqual(load_settings().spread_max_volume_diff, 0.10)
        with patch.dict("os.environ", {"UOA_SPREAD_MAX_VOLUME_DIFF": "0.2"}):
            self.assertEqual(load_settings().spread_max_volume_diff, 0.2)


def reasons(alerts, moves, ratio=True, max_diff=MAX_DIFF):
    """Strike -> filter reason for each alert, with R19 ratio matching on or off."""
    return {alert.snapshot.contract.strike: alert.filter_reason
            for alert in mark_spread_legs(alerts, moves, max_diff, ratio_spreads=ratio)}


class RatioSpreadTests(unittest.TestCase):
    """R19: legs traded 1:2 on one expiry (ratio spreads, butterflies) are held back when turned on."""

    def test_off_by_default_keeps_a_ratio_leg(self):
        bought, sold = leg(600, BOUGHT), leg(610, SOLD)
        self.assertEqual(reasons([leg_alert(bought)], [(bought, 1000), (sold, 2000)], ratio=False), {600: ""})
        self.assertEqual(held_back([leg_alert(bought)], [(bought, 1000), (sold, 2000)]), [])

    def test_one_by_two_ratio_spread_is_held_back(self):
        bought, sold = leg(600, BOUGHT), leg(610, SOLD)
        self.assertEqual(reasons([leg_alert(bought)], [(bought, 1000), (sold, 2000)]), {600: RATIO_SPREAD})

    def test_doubled_leg_is_held_back_too(self):
        bought, sold = leg(600, BOUGHT, ), leg(610, SOLD)
        self.assertEqual(reasons([leg_alert(sold, delta=2000)], [(bought, 1000), (sold, 2000)]), {610: RATIO_SPREAD})

    def test_butterfly_holds_back_wings_and_body(self):
        low, body, high = leg(600, BOUGHT), leg(610, SOLD), leg(620, BOUGHT)
        moves = [(low, 1000), (body, 2000), (high, 1000)]
        alerts = [leg_alert(low), leg_alert(body, delta=2000), leg_alert(high)]
        self.assertEqual(reasons(alerts, moves), {600: RATIO_SPREAD, 610: RATIO_SPREAD, 620: RATIO_SPREAD})

    def test_ratio_must_be_two_within_the_setting(self):
        bought, sold = leg(600, BOUGHT), leg(610, SOLD)
        self.assertEqual(reasons([leg_alert(bought)], [(bought, 1000), (sold, 1850)]), {600: RATIO_SPREAD})
        self.assertEqual(reasons([leg_alert(bought)], [(bought, 1000), (sold, 1500)]), {600: ""})
        self.assertEqual(reasons([leg_alert(bought)], [(bought, 1000), (sold, 3000)]), {600: ""})

    def test_one_to_one_match_stays_a_plain_spread(self):
        bought, sold = leg(600, BOUGHT), leg(610, SOLD)
        self.assertEqual(reasons([leg_alert(bought)], [(bought, 1000), (sold, 1000)]), {600: SPREAD})

    def test_same_side_ladder_is_not_a_ratio_spread(self):
        first, second = leg(600, BOUGHT), leg(610, BOUGHT)
        self.assertEqual(reasons([leg_alert(first)], [(first, 1000), (second, 2000)]), {600: ""})

    def test_rolls_and_other_expiries_stay_one_to_one(self):
        closing, opening = leg(600, SOLD), leg(600, BOUGHT, expiry=date(2026, 12, 24))
        self.assertEqual(reasons([leg_alert(opening)], [(closing, 2000), (opening, 1000)]), {600: ""})
        other = leg(610, SOLD, expiry=date(2026, 12, 24))
        bought = leg(600, BOUGHT)
        self.assertEqual(reasons([leg_alert(bought)], [(bought, 1000), (other, 2000)]), {600: ""})

    def test_calls_against_puts_never_match(self):
        call, put = leg(610, BOUGHT), leg(590, SOLD, side=OptionSide.PUT)
        self.assertEqual(reasons([leg_alert(call)], [(call, 1000), (put, 2000)]), {610: ""})

    def test_setting_from_env(self):
        from app.config import load_settings
        self.assertFalse(load_settings().ratio_spreads_enabled)
        with patch.dict("os.environ", {"UOA_RATIO_SPREADS_ENABLED": "true"}):
            self.assertTrue(load_settings().ratio_spreads_enabled)

    def test_scanner_passes_the_setting_and_logs_ratio_legs(self):
        from app.scanner import Scanner
        from app.config import Settings
        bought, sold = leg(600, BOUGHT), leg(610, SOLD)
        scanner = Scanner.__new__(Scanner)
        scanner.log_filtered = Mock()
        for enabled, kept in ((False, 1), (True, 0)):
            scanner.settings = Settings(ratio_spreads_enabled=enabled)
            result = scanner.hold_back_spreads([leg_alert(bought)], [(bought, 1000), (sold, 2000)])
            self.assertEqual(len(result), kept)
        self.assertEqual(scanner.log_filtered.call_args.args[0].filter_reason, RATIO_SPREAD)


if __name__ == "__main__":
    unittest.main()
