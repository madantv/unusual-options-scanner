import os
import unittest
from datetime import date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app.config import load_settings
from app.discord import DiscordNotifier
from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity
from app.channels import alert_route, route_alerts

TS = datetime(2026, 9, 11, 10, 7, tzinfo=ZoneInfo("America/New_York"))


def alert(symbol, dte, whale=False, catalyst=None):
    contract = OptionContract(symbol, f"{symbol}260911C00100000", date(2026, 9, 11), 100.0, OptionSide.CALL, dte)
    snap = OptionSnapshot(contract, 2000, 500, 2.0, 99.0, TS)
    return Alert("contract", Severity.HIGH, symbol, snap, [], 0, 400_000, long_dated_whale=whale, catalyst=catalyst)


EARNINGS = "📅 earnings in 3d (after close)"
INDEX = frozenset({"SPY", "QQQ", "XLF"})


class ChannelLayoutTests(unittest.TestCase):
    def test_every_route_has_a_webhook_setting(self):
        from app import channels
        from app.config import ROUTE_WEBHOOK_ENV
        routes = {channels.WHALES, channels.ZERO_DTE, channels.EARNINGS, channels.INDEX, channels.SENTIMENT,
                  channels.RECAP, channels.FOLLOWUPS, channels.STATUS}
        self.assertEqual(set(ROUTE_WEBHOOK_ENV), routes)

    def test_first_match_wins(self):
        cases = [
            (alert("SPY", 45, whale=True, catalyst=EARNINGS), "whales"),
            (alert("SPY", 0, catalyst=EARNINGS), "0dte"),
            (alert("NVDA", 5, catalyst=EARNINGS), "earnings"),
            (alert("XLF", 5), "index"),
            (alert("NVDA", 5), "main"),
        ]
        for item, route in cases:
            with self.subTest(route=route):
                self.assertEqual(alert_route(item, INDEX), route)

    def test_routes_without_a_webhook_fall_back_to_main(self):
        main, index = DiscordNotifier("https://example.invalid/m"), DiscordNotifier("https://example.invalid/i")
        earnings, spy = alert("NVDA", 5, catalyst=EARNINGS), alert("SPY", 5)
        routes = route_alerts([earnings, spy], {"main": main, "index": index}, INDEX)
        self.assertEqual(routes, [("main", main, [earnings]), ("index", index, [spy])])

    def test_webhooks_and_index_list_come_from_env(self):
        env = {"DISCORD_INDEX_FLOW_WEBHOOK": " https://example.invalid/i ", "DISCORD_SENTIMENT_WEBHOOK": "",
               "UOA_INDEX_FLOW_SYMBOLS": "spy, iwm"}
        with patch.dict(os.environ, env, clear=False):
            settings = load_settings()
        self.assertEqual(settings.route_webhooks.get("index"), "https://example.invalid/i")
        self.assertNotIn("sentiment", settings.route_webhooks)
        self.assertEqual(settings.index_flow_symbols, frozenset({"SPY", "IWM"}))

    def test_default_index_list_covers_indexes_and_sector_etfs(self):
        with patch.dict(os.environ, {"UOA_INDEX_FLOW_SYMBOLS": ""}, clear=False):
            symbols = load_settings().index_flow_symbols
        self.assertTrue({"SPX", "SPY", "QQQ", "IWM", "XLF", "TLT"} <= symbols)
        self.assertNotIn("NVDA", symbols)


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
        self.assertEqual(settings.route_webhooks["0dte"], "https://example.invalid/0dte")
        self.assertEqual(settings.route_webhooks["whales"], "https://example.invalid/whales")

    def test_channel_webhooks_default_to_empty(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DISCORD_0DTE_WEBHOOK", None)
            os.environ.pop("DISCORD_WHALES_WEBHOOK", None)
            settings = load_settings()
        self.assertNotIn("0dte", settings.route_webhooks)
        self.assertNotIn("whales", settings.route_webhooks)


if __name__ == "__main__":
    unittest.main()
