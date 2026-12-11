import os
import unittest
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app.config import load_settings
from app.discord import DiscordNotifier
from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity
from app.scanner import alert_route, route_alerts

TS = datetime(2026, 9, 11, 10, 7, tzinfo=ZoneInfo("America/New_York"))


def alert(symbol, dte, whale=False):
    contract = OptionContract(symbol, f"{symbol}260911C00100000", date(2026, 9, 11), 100.0, OptionSide.CALL, dte)
    snap = OptionSnapshot(contract, 2000, 500, 2.0, 99.0, TS)
    return Alert("contract", Severity.HIGH, symbol, snap, [], 0, 400_000, long_dated_whale=whale)


class AlertRoutingTests(unittest.TestCase):
    def setUp(self):
        self.main = DiscordNotifier("https://example.invalid/main")
        self.zero = DiscordNotifier("https://example.invalid/0dte")
        self.whales = DiscordNotifier("https://example.invalid/whales")
        self.all = {"main": self.main, "0dte": self.zero, "whales": self.whales}

    def test_each_alert_goes_to_its_channel(self):
        spy0, nvda5, msft45 = alert("SPY", 0), alert("NVDA", 5), alert("MSFT", 45, whale=True)
        routes = route_alerts([spy0, nvda5, msft45], self.all)
        self.assertEqual(sorted(routes, key=lambda r: r[0]), [
            ("0dte", self.zero, [spy0]),
            ("main", self.main, [nvda5]),
            ("whales", self.whales, [msft45]),
        ])

    def test_unconfigured_channels_fall_back_to_main(self):
        alerts = [alert("SPY", 0), alert("NVDA", 5), alert("MSFT", 45, whale=True)]
        self.assertEqual(route_alerts(alerts, {"main": self.main}), [("main", self.main, alerts)])

    def test_whale_rule_wins_over_dte(self):
        self.assertEqual(alert_route(alert("SPY", 0, whale=True)), "whales")
        self.assertEqual(alert_route(alert("SPY", 0)), "0dte")
        self.assertEqual(alert_route(alert("SPY", 45)), "main")

    def test_empty_input_has_no_routes(self):
        self.assertEqual(route_alerts([], self.all), [])

    def test_settings_read_channel_webhooks(self):
        env = {"DISCORD_0DTE_WEBHOOK": "https://example.invalid/0dte", "DISCORD_WHALES_WEBHOOK": " https://example.invalid/whales "}
        with patch.dict(os.environ, env):
            settings = load_settings()
        self.assertEqual(settings.discord_0dte_webhook, "https://example.invalid/0dte")
        self.assertEqual(settings.discord_whales_webhook, "https://example.invalid/whales")

    def test_channel_webhooks_default_to_empty(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DISCORD_0DTE_WEBHOOK", None)
            os.environ.pop("DISCORD_WHALES_WEBHOOK", None)
            settings = load_settings()
        self.assertEqual((settings.discord_0dte_webhook, settings.discord_whales_webhook), ("", ""))


if __name__ == "__main__":
    unittest.main()
