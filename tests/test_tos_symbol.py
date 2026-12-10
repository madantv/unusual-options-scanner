import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.discord import DiscordNotifier
from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity

TS = datetime(2026, 9, 11, 10, 7, tzinfo=ZoneInfo("America/New_York"))


def contract(symbol="NVDA", option_symbol="NVDA  260911C00195000", strike=195.0, side=OptionSide.CALL):
    return OptionContract(symbol, option_symbol, date(2026, 9, 11), strike, side, 0)


def alert_for(item, alert_type="contract", grouped=None):
    snap = OptionSnapshot(item, 2500, 700, 2.0, 193.86, TS)
    grouped_snaps = [OptionSnapshot(c, 1000, 300, 2.0, 193.86, TS) for c in grouped or []]
    return Alert(alert_type, Severity.HIGH, f"Unusual activity - {item.symbol}", snap, [], 0, 500_000, grouped_snaps)


class ThinkorswimSymbolTests(unittest.TestCase):
    def test_schwab_padded_call_symbol(self):
        self.assertEqual(contract().thinkorswim_symbol, ".NVDA260911C195")

    def test_unpadded_put_with_decimal_strike(self):
        item = contract("SPY", "SPY260911P00450500", 450.5, OptionSide.PUT)
        self.assertEqual(item.thinkorswim_symbol, ".SPY260911P450.5")

    def test_spx_uses_spxw_root_from_option_symbol(self):
        item = contract("SPX", "SPXW  260911C05800000", 5800, OptionSide.CALL)
        self.assertEqual(item.thinkorswim_symbol, ".SPXW260911C5800")

    def test_adjusted_root_is_kept(self):
        item = contract("NVDA", "NVDA1 260911C00195000")
        self.assertEqual(item.thinkorswim_symbol, ".NVDA1260911C195")

    def test_non_osi_symbol_falls_back_to_underlying(self):
        item = contract("AMD", "AMD_2026-09-11_160.0_CALL", 160.0)
        self.assertEqual(item.thinkorswim_symbol, ".AMD260911C160")

    def test_contract_payload_has_copyable_tos_field(self):
        fields = DiscordNotifier("").payload(alert_for(contract()))["embeds"][0]["fields"]
        tos = next(field for field in fields if field["name"] == "ToS Symbol")
        self.assertEqual(tos["value"], "`.NVDA260911C195`")

    def test_group_payload_includes_tos_symbol(self):
        description = DiscordNotifier("").group_payload([alert_for(contract())])["embeds"][0]["description"]
        self.assertIn("`.NVDA260911C195`", description)

    def test_ticker_alert_lists_each_grouped_contract(self):
        strikes = [190.0, 195.0, 200.0]
        grouped = [contract(option_symbol=f"NVDA  260911C00{int(s)}000", strike=s) for s in strikes]
        description = DiscordNotifier("").group_payload([alert_for(grouped[0], "ticker", grouped)])["embeds"][0]["description"]
        for strike in ("190", "195", "200"):
            self.assertIn(f"`.NVDA260911C{strike}`", description)


if __name__ == "__main__":
    unittest.main()
