"""R7: one context line per card (moneyness, delta, the underlying's move, trade side, relative volume)."""
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.aggregation import cluster_alerts
from app.card_context import context_line, moneyness, quote_line, underlying_move
from app.config import Settings
from app.discord import DiscordNotifier
from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity, TradeSide

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=ZoneInfo("America/New_York"))


def snap(strike=210.0, side=OptionSide.CALL, spot=200.0, prev_close=203.66, delta=0.32, symbol="AAPL"):
    contract = OptionContract(symbol, f"{symbol}  261218{side.value[0]}{int(strike * 1000):08d}", date(2026, 12, 18),
                              strike, side, 7)
    return OptionSnapshot(contract, 5000, 500, 2.0, spot, NOW, delta=delta, underlying_prev_close=prev_close)


def alert(snapshot=None, trade_side=TradeSide.UNKNOWN, rel_volume=None):
    return Alert("contract", Severity.HIGH, "x", snapshot or snap(), [], 500, 200_000,
                 trade_side=trade_side, rel_volume=rel_volume)


class PartTests(unittest.TestCase):
    def test_moneyness_for_calls_and_puts(self):
        self.assertEqual(moneyness(snap(strike=210)), "5.0% OTM")
        self.assertEqual(moneyness(snap(strike=190)), "5.0% ITM")
        self.assertEqual(moneyness(snap(strike=190, side=OptionSide.PUT)), "5.0% OTM")
        self.assertEqual(moneyness(snap(strike=210, side=OptionSide.PUT)), "5.0% ITM")
        self.assertEqual(moneyness(snap(strike=200.1)), "ATM")
        self.assertIsNone(moneyness(snap(spot=None)))

    def test_underlying_move_is_against_the_previous_close(self):
        self.assertEqual(underlying_move(snap()), "AAPL -1.8% today")
        self.assertEqual(underlying_move(snap(prev_close=196.0)), "AAPL +2.0% today")
        self.assertIsNone(underlying_move(snap(prev_close=None)))


class LineTests(unittest.TestCase):
    def test_full_line_in_order(self):
        line = context_line(alert(trade_side=TradeSide.BUY, rel_volume=3.4))
        self.assertEqual(line, "5.0% OTM · Δ +0.32 · AAPL -1.8% today · 🟢 bought at ask (est.) · 3.4× normal · 📐 Goldbach FVG 17% $199.53 (+0.23%) · PO3 9")

    def test_missing_parts_are_left_out(self):
        self.assertEqual(context_line(alert(snap(delta=None, prev_close=None))), "5.0% OTM · 📐 Goldbach FVG 17% $199.53 (+0.23%) · PO3 9")
        self.assertEqual(context_line(alert(snap(spot=None, delta=None))), "")

    def test_group_card_and_single_card_show_it(self):
        notifier = DiscordNotifier("")
        a = alert(trade_side=TradeSide.SELL)
        text = notifier.group_payload([a])["embeds"][0]["description"]
        self.assertIn("5.0% OTM · Δ +0.32 · AAPL -1.8% today · 🔴 sold at bid (est.)", text)
        self.assertEqual(text.count("sold at bid"), 1)  # not repeated on the detail line
        fields = {f["name"]: f["value"] for f in notifier.payload(a)["embeds"][0]["fields"]}
        self.assertEqual(fields["Context"], context_line(a))

    def test_card_without_context_has_no_blank_line(self):
        text = DiscordNotifier("").group_payload([alert(snap(spot=None, delta=None))])["embeds"][0]["description"]
        self.assertNotIn("\n\n", text)

    def test_cluster_line_describes_its_lead(self):
        members = [alert(snap(strike=k)) for k in (205, 207.5, 210)]
        members[2] = Alert("contract", Severity.HIGH, "x", snap(strike=210), [], 500, 900_000)
        cluster = cluster_alerts(members, Settings(cluster_min_contracts=3))[0][0]
        self.assertTrue(context_line(cluster).startswith("5.0% OTM"))


class QuoteTests(unittest.TestCase):
    def quoted(self, bid, ask, symbol="AAPL", strike=210.0):
        base = snap(strike=strike, symbol=symbol)
        return OptionSnapshot(base.contract, 5000, 500, 2.05, 200.0, NOW, bid=bid, ask=ask, delta=0.32)

    def test_bid_ask_and_spread(self):
        self.assertEqual(quote_line(alert(self.quoted(2.0, 2.1))), "💵 Bid $2.00 / Ask $2.10 · spread 5%")

    def test_missing_crossed_or_spx_quotes_are_left_out(self):
        for bid, ask, symbol in ((None, 2.1, "AAPL"), (2.0, None, "AAPL"), (2.2, 2.1, "AAPL"), (0, 0, "AAPL"),
                                 (2.0, 2.1, "SPX")):
            with self.subTest(bid=bid, ask=ask, symbol=symbol):
                self.assertIsNone(quote_line(alert(self.quoted(bid, ask, symbol))))

    def test_shown_on_both_card_formats(self):
        a = alert(self.quoted(2.0, 2.1))
        notifier = DiscordNotifier("")
        self.assertIn("💵 Bid $2.00 / Ask $2.10", notifier.group_payload([a])["embeds"][0]["description"])
        fields = {f["name"]: f["value"] for f in notifier.payload(a)["embeds"][0]["fields"]}
        self.assertEqual(fields["Bid / Ask"], "💵 Bid $2.00 / Ask $2.10 · spread 5%")

    def test_cluster_names_its_lead_strike(self):
        members = [alert(self.quoted(2.0, 2.1, strike=k)) for k in (205, 207.5, 210)]
        members[2] = Alert("contract", Severity.HIGH, "x", self.quoted(3.0, 3.2, strike=210), [], 500, 900_000)
        cluster = cluster_alerts(members, Settings(cluster_min_contracts=3))[0][0]
        self.assertEqual(quote_line(cluster), "💵 lead 210C: Bid $3.00 / Ask $3.20 · spread 6%")


class ChainTests(unittest.TestCase):
    def test_previous_close_reaches_the_snapshot(self):
        from app.config import Settings as AppSettings
        from app.schwab import SchwabClient
        client = SchwabClient.__new__(SchwabClient)
        client.settings = AppSettings()
        exp_map = {"2026-12-18:7": {"210.0": [{"symbol": "AAPL  261218C00210000", "totalVolume": 10,
                                               "openInterest": 5, "mark": 2.0, "delta": 0.3}]}}
        snaps = client._parse_side("AAPL", exp_map, OptionSide.CALL, 200.0, NOW, prev_close=203.66)
        self.assertEqual(snaps[0].underlying_prev_close, 203.66)


if __name__ == "__main__":
    unittest.main()
