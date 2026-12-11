import os
import unittest
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app.config import load_settings
from app.discord import DiscordNotifier
from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity
from app.scanner import route_by_dte

TS = datetime(2026, 9, 11, 10, 7, tzinfo=ZoneInfo("America/New_York"))


def alert(symbol, dte):
    contract = OptionContract(symbol, f"{symbol}260911C00100000", date(2026, 9, 11), 100.0, OptionSide.CALL, dte)
    return Alert("contract", Severity.HIGH, symbol, OptionSnapshot(contract, 2000, 500, 2.0, 99.0, TS), [], 0, 400_000)


class ZeroDteRoutingTests(unittest.TestCase):
    def setUp(self):
        self.main = DiscordNotifier("https://example.invalid/main")
        self.zero = DiscordNotifier("https://example.invalid/0dte")

    def test_zero_dte_alerts_go_to_their_own_channel(self):
        spy0, nvda5, qqq0 = alert("SPY", 0), alert("NVDA", 5), alert("QQQ", 0)
        routes = route_by_dte([spy0, nvda5, qqq0], self.main, self.zero)
        self.assertEqual(routes, [(self.main, [nvda5]), (self.zero, [spy0, qqq0])])

    def test_everything_stays_in_main_channel_without_zero_dte_webhook(self):
        alerts = [alert("SPY", 0), alert("NVDA", 5)]
        self.assertEqual(route_by_dte(alerts, self.main, None), [(self.main, alerts)])

    def test_empty_routes_are_dropped(self):
        nvda5 = alert("NVDA", 5)
        self.assertEqual(route_by_dte([nvda5], self.main, self.zero), [(self.main, [nvda5])])
        self.assertEqual(route_by_dte([], self.main, self.zero), [])

    def test_settings_read_zero_dte_webhook(self):
        with patch.dict(os.environ, {"DISCORD_0DTE_WEBHOOK": "https://example.invalid/0dte"}):
            self.assertEqual(load_settings().discord_0dte_webhook, "https://example.invalid/0dte")

    def test_settings_default_to_no_zero_dte_webhook(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DISCORD_0DTE_WEBHOOK", None)
            self.assertEqual(load_settings().discord_0dte_webhook, "")


if __name__ == "__main__":
    unittest.main()
