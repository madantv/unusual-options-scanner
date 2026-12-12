"""R14: EXTREME needs confirmation, and a daily card budget keeps the card count near the goal."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from app.card_budget import CardBudget, budget_allows
from app.config import Settings, Thresholds
from app.models import OptionContract, OptionSide, OptionSnapshot, Severity
from app.rules import evaluate_contract

NOW = datetime(2026, 12, 14, 10, 30, tzinfo=ZoneInfo("America/New_York"))
WEEKLY = date(2026, 12, 18)


def snap(last=None, volume=20000, oi=1000, mark=3.0, strike=600.0, expiry=WEEKLY, symbol="META", ts=NOW):
    contract = OptionContract(symbol, f"{symbol}  {expiry:%y%m%d}C{int(strike * 1000):08d}", expiry, strike,
                              OptionSide.CALL, (expiry - ts.date()).days)
    return OptionSnapshot(contract, volume, oi, mark, 600.0, ts, bid=2.95, ask=3.05,
                          last_trade_time=None if last is None else ts, last_trade_price=last)


BIG = 20000  # 5-minute volume: $6M estimated premium at a $3 mark, above every EXTREME floor


class ConfirmationTests(unittest.TestCase):
    def test_size_alone_is_held_at_high(self):
        alert = evaluate_contract(snap(oi=50_000), BIG, Thresholds())    # no side, low vol/OI
        self.assertEqual(alert.severity, Severity.HIGH)
        self.assertTrue(any("EXTREME needs 2 confirmations" in reason for reason in alert.reasons))

    def test_one_confirmation_is_not_enough(self):
        alert = evaluate_contract(snap(last=3.05, oi=50_000), BIG, Thresholds())   # bought at ask only
        self.assertEqual(alert.severity, Severity.HIGH)

    def test_two_confirmations_keep_extreme(self):
        bought_new = evaluate_contract(snap(last=3.05, oi=1000), BIG, Thresholds())   # at ask + vol/OI 20x
        self.assertEqual(bought_new.severity, Severity.EXTREME)
        busy_ticker = evaluate_contract(snap(oi=1000), BIG, Thresholds(), rel_volume=4.0)
        self.assertEqual(busy_ticker.severity, Severity.EXTREME)

    def test_iv_rise_counts_except_on_0dte(self):
        weekly = evaluate_contract(snap(oi=1000), BIG, Thresholds(), iv_change=3.0)
        self.assertEqual(weekly.severity, Severity.EXTREME)
        today = evaluate_contract(snap(oi=1000, expiry=NOW.date()), BIG, Thresholds(), iv_change=3.0)
        self.assertEqual(today.severity, Severity.HIGH)

    def test_setting_changes_the_bar(self):
        alert = evaluate_contract(snap(oi=50_000), BIG, Thresholds(extreme_min_confirmations=0))
        self.assertEqual(alert.severity, Severity.EXTREME)

    def test_lower_severities_are_unchanged(self):
        small = evaluate_contract(snap(volume=3000, oi=1000), 1500, Thresholds(min_score=2))
        self.assertIn(small.severity, (Severity.WATCH, Severity.UNUSUAL, Severity.HIGH))
        self.assertFalse(any("confirmations" in reason for reason in small.reasons))

    def test_setting_from_env(self):
        from unittest.mock import patch
        from app.config import load_settings
        self.assertEqual(load_settings().thresholds.extreme_min_confirmations, 2)
        self.assertEqual(load_settings().daily_card_budget, 60)
        with patch.dict("os.environ", {"UOA_EXTREME_MIN_CONFIRMATIONS": "3", "UOA_DAILY_CARD_BUDGET": "0"}):
            settings = load_settings()
            self.assertEqual(settings.thresholds.extreme_min_confirmations, 3)
            self.assertEqual(settings.thresholds_for("SPY").extreme_min_confirmations, 3)
            self.assertEqual(settings.daily_card_budget, 0)


class ZeroDteVolOiTests(unittest.TestCase):
    """R21: on 0DTE, yesterday's open interest makes vol/OI measure churn, not new positions."""
    ON = Thresholds(zero_dte_ignore_vol_oi=True)

    def today(self, **kwargs):
        return snap(expiry=NOW.date(), **kwargs)

    def test_off_by_default(self):
        self.assertFalse(Thresholds().zero_dte_ignore_vol_oi)
        alert = evaluate_contract(self.today(last=3.05, oi=1000), BIG, Thresholds())  # at ask + vol/OI 20x
        self.assertEqual(alert.severity, Severity.EXTREME)

    def test_vol_oi_is_not_a_confirmation_on_0dte(self):
        alert = evaluate_contract(self.today(last=3.05, oi=1000), BIG, self.ON)
        self.assertEqual(alert.severity, Severity.HIGH)
        self.assertTrue(any("had 1: bought at ask" in reason for reason in alert.reasons))

    def test_vol_oi_adds_no_score_on_0dte(self):
        low, high = self.today(oi=50_000), self.today(oi=1000)
        self.assertEqual(evaluate_contract(low, BIG, self.ON).reasons, evaluate_contract(high, BIG, self.ON).reasons)
        self.assertTrue(any("volume/open-interest" in r for r in evaluate_contract(high, BIG, Thresholds()).reasons))

    def test_other_confirmations_still_count_on_0dte(self):
        alert = evaluate_contract(self.today(last=3.05, oi=1000), BIG, self.ON, rel_volume=4.0)
        self.assertEqual(alert.severity, Severity.EXTREME)

    def test_other_expiries_are_unchanged(self):
        weekly = evaluate_contract(snap(last=3.05, oi=1000), BIG, self.ON)
        self.assertEqual(weekly.severity, Severity.EXTREME)

    def test_card_still_shows_the_ratio(self):
        alert = evaluate_contract(self.today(last=3.05, oi=1000), BIG, self.ON)
        self.assertEqual(alert.snapshot.vol_oi, 20.0)

    def test_setting_from_env_reaches_every_group(self):
        from unittest.mock import patch
        from app.config import load_settings
        with patch.dict("os.environ", {"UOA_0DTE_IGNORE_VOL_OI": "true"}):
            settings = load_settings()
        self.assertTrue(settings.thresholds.zero_dte_ignore_vol_oi)
        self.assertTrue(settings.thresholds_for("SPY").zero_dte_ignore_vol_oi)
        self.assertTrue(settings.thresholds_for("QQQ").zero_dte_ignore_vol_oi)


class BudgetRuleTests(unittest.TestCase):
    def test_weaker_alerts_give_way_first(self):
        # budget 60: WATCH/UNUSUAL use the first 30, HIGH the first 48, EXTREME all 60
        self.assertTrue(budget_allows(Severity.UNUSUAL, 29, 60))
        self.assertFalse(budget_allows(Severity.UNUSUAL, 30, 60))
        self.assertFalse(budget_allows(Severity.WATCH, 30, 60))
        self.assertTrue(budget_allows(Severity.HIGH, 47, 60))
        self.assertFalse(budget_allows(Severity.HIGH, 48, 60))
        self.assertTrue(budget_allows(Severity.EXTREME, 59, 60))
        self.assertFalse(budget_allows(Severity.EXTREME, 60, 60))

    def test_zero_budget_is_off(self):
        self.assertTrue(budget_allows(Severity.WATCH, 10_000, 0))


class CardBudgetStateTests(unittest.TestCase):
    def test_count_survives_restart_and_resets_next_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "card_budget.json")
            budget = CardBudget(path)
            budget.spend(NOW, 3)
            self.assertEqual(CardBudget(path).used(NOW), 3)
            self.assertEqual(CardBudget(path).used(NOW + timedelta(days=1)), 0)

    def test_unreadable_file_starts_at_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "card_budget.json")
            with open(path, "w") as f:
                f.write("not json")
            self.assertEqual(CardBudget(path).used(NOW), 0)


class ScannerBudgetTests(unittest.TestCase):
    def make_scanner(self, snapshots, budget, used=0):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.settings = Settings(core_universe={"AAA", "BBB", "CCC"}, daily_card_budget=budget)
        scanner.data = Mock(option_snapshots=Mock(return_value=snapshots))
        scanner.rolling = Mock(has_history=Mock(return_value=True), volume_delta=Mock(return_value=BIG),
                               iv_change=Mock(return_value=None))
        scanner.daily_report = Mock()
        scanner.deduper = Mock(should_send_contract=Mock(return_value=True), should_send_ticker=Mock(return_value=True))
        scanner.discord = Mock(send_group=Mock(return_value=True))
        scanner.notifiers = {"main": scanner.discord}
        scanner.alert_log = Mock()
        scanner.filtered_logged = set()
        scanner.card_budget = Mock(used=Mock(return_value=used))
        return scanner

    def sent(self, scanner):
        return [alert.snapshot.contract.symbol for call in scanner.discord.send_group.call_args_list
                for alert in call.args[0]]

    def test_strongest_alerts_spend_the_last_of_the_budget(self):
        extreme = snap(last=3.05, oi=1000, symbol="AAA")    # confirmed EXTREME
        high = snap(oi=50_000, symbol="BBB")                # size only: HIGH
        scanner = self.make_scanner([high, extreme], budget=60, used=55)
        scanner.run_once()
        self.assertEqual(self.sent(scanner), ["AAA"])
        scanner.card_budget.spend.assert_called_once()
        self.assertEqual(scanner.card_budget.spend.call_args.args[1], 1)
        records = [r for call in scanner.alert_log.append.call_args_list for r in call.args[0]]
        held = [r for r in records if r["route"] == "filtered"]
        self.assertEqual([(r["ticker"], r["filter_reason"]) for r in held], [("BBB", "over_budget")])
        held_back = [call.args[0] for call in scanner.deduper.mark_contract.call_args_list]
        self.assertEqual([a.snapshot.contract.symbol for a in held_back], ["AAA"])   # BBB not marked sent

    def test_nothing_goes_out_once_spent(self):
        scanner = self.make_scanner([snap(last=3.05, oi=1000, symbol="AAA")], budget=60, used=60)
        scanner.run_once()
        scanner.discord.send_group.assert_not_called()

    def test_budget_off_sends_everything(self):
        scanner = self.make_scanner([snap(last=3.05, oi=1000, symbol="AAA"), snap(oi=50_000, symbol="BBB")],
                                    budget=0, used=10_000)
        scanner.run_once()
        self.assertEqual(sorted(self.sent(scanner)), ["AAA", "BBB"])


if __name__ == "__main__":
    unittest.main()
