"""R4: premium tiers come from the alert's ticker-group thresholds (UOA_PREMIUM_*), not hardcoded values."""
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.config import Settings, Thresholds, premium_tier_rank
from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity
from app.rules import evaluate_contract
from app.state import AlertDeduper

NOW = datetime(2026, 12, 11, 10, 30, tzinfo=ZoneInfo("America/New_York"))
MEGA_ETF = Thresholds(premium_large=500_000, premium_major=1_500_000, premium_whale=3_000_000,
                      premium_extreme_whale=5_000_000)


def alert(tier, premium=0, symbol="SPY"):
    contract = OptionContract(symbol, f"{symbol}  261211C00600000", date(2026, 12, 11), 600.0, OptionSide.CALL, 0)
    snap = OptionSnapshot(contract, 5000, 1000, 2.0, 600.0, NOW)
    return Alert("contract", Severity.HIGH, symbol, snap, [], 0, premium, premium_tier=tier)


class TierTests(unittest.TestCase):
    def test_default_tiers(self):
        t = Thresholds()
        cases = [(99_999, "none"), (100_000, "large"), (500_000, "major"), (1_000_000, "whale"), (2_000_000, "extreme")]
        for premium, tier in cases:
            with self.subTest(premium=premium):
                self.assertEqual(t.premium_tier(premium), tier)

    def test_mega_etf_tiers_are_higher(self):
        self.assertEqual(Thresholds().premium_tier(1_200_000), "whale")
        self.assertEqual(MEGA_ETF.premium_tier(1_200_000), "large")

    def test_settings_pick_the_group_tiers(self):
        settings = Settings(symbol_overrides={"SPY": MEGA_ETF})
        self.assertEqual(settings.thresholds_for("SPY").premium_tier(2_000_000), "major")
        self.assertEqual(settings.thresholds_for("NVDA").premium_tier(2_000_000), "extreme")

    def test_out_of_order_tiers_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "premium tiers must increase"):
            Thresholds(premium_major=50_000)

    def test_evaluate_contract_sets_tier_from_thresholds(self):
        contract = OptionContract("SPY", "SPY   261211C00600000", date(2026, 12, 11), 600.0, OptionSide.CALL, 0)
        snap = OptionSnapshot(contract, 8000, 1000, 2.0, 600.0, NOW, bid=1.95, ask=2.05)
        # premium is priced on the 5-minute volume: 4,000 x $2.00 x 100 = $800K
        self.assertEqual(evaluate_contract(snap, 4000, Thresholds()).premium_tier, "major")
        self.assertEqual(evaluate_contract(snap, 4000, MEGA_ETF).premium_tier, "large")

    def test_unknown_tier_ranks_lowest(self):
        self.assertEqual(premium_tier_rank("gigantic"), 0)
        self.assertLess(premium_tier_rank("large"), premium_tier_rank("extreme"))


class EscalationTests(unittest.TestCase):
    def deduper_after(self, first):
        self.tmp = tempfile.TemporaryDirectory()
        deduper = AlertDeduper(os.path.join(self.tmp.name, "state.json"))
        deduper.mark_contract(first)
        return deduper

    def tearDown(self):
        self.tmp.cleanup()

    def test_moving_up_a_tier_re_alerts(self):
        deduper = self.deduper_after(alert("large", 600_000))
        self.assertTrue(deduper.should_send_contract(alert("major", 1_600_000), 300))

    def test_same_or_lower_tier_does_not(self):
        deduper = self.deduper_after(alert("major", 1_600_000))
        self.assertFalse(deduper.should_send_contract(alert("major", 1_700_000), 300))
        self.assertFalse(deduper.should_send_contract(alert("large", 900_000), 300))

    def test_spy_at_1_2m_does_not_re_alert_as_a_whale(self):
        # Before R4 the hardcoded 1M cutoff called this a "whale" and re-sent it; SPY's own tiers say "large".
        first = alert(MEGA_ETF.premium_tier(600_000), 600_000)
        deduper = self.deduper_after(first)
        self.assertFalse(deduper.should_send_contract(alert(MEGA_ETF.premium_tier(1_200_000), 1_200_000), 300))

    def test_state_saved_with_tier_survives_reload(self):
        deduper = self.deduper_after(alert("whale", 3_100_000))
        reloaded = AlertDeduper(deduper.path)
        self.assertEqual(reloaded.contracts["SPY  261211C00600000"].premium_tier, "whale")


if __name__ == "__main__":
    unittest.main()
