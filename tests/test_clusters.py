"""R5: multi-strike clusters built from alerts that qualified in the same scan."""
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from app.aggregation import cluster_alerts, expiry_windows
from app.config import Settings
from app.discord import DiscordNotifier
from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity, TradeSide
from app.outcomes import alert_record
from app.state import AlertDeduper

NOW = datetime(2026, 12, 11, 10, 30, tzinfo=ZoneInfo("America/New_York"))
EXPIRY = date(2026, 12, 18)
SETTINGS = Settings(cluster_min_contracts=3, cluster_max_strike_gap_pct=0.025)


def contract_alert(strike, premium=100_000, side=OptionSide.CALL, trade_side=TradeSide.UNKNOWN, expiry=EXPIRY,
                   severity=Severity.HIGH, whale=False, symbol="NVDA", delta=500):
    contract = OptionContract(symbol, f"{symbol}  {expiry:%y%m%d}{side.value[0]}{int(strike * 1000):08d}",
                              expiry, strike, side, (expiry - NOW.date()).days)
    snap = OptionSnapshot(contract, 5000, 500, 2.0, 190.0, NOW)
    return Alert("contract", severity, symbol, snap, ["vol/OI 10x"], delta, premium,
                 long_dated_whale=whale, trade_side=trade_side)


class ClusterTests(unittest.TestCase):
    def test_nearby_strikes_become_one_cluster(self):
        members = [contract_alert(190, 100_000), contract_alert(192.5, 300_000, severity=Severity.EXTREME),
                   contract_alert(195, 50_000), contract_alert(240)]
        clustered, singles = cluster_alerts(members, SETTINGS)
        self.assertEqual(len(clustered), 1)
        cluster = clustered[0]
        self.assertEqual(cluster.alert_type, "ticker")
        self.assertEqual(cluster.estimated_premium, 450_000)
        self.assertEqual(cluster.volume_delta_5m, 1500)
        self.assertEqual(cluster.severity, Severity.EXTREME)       # at least the strongest member
        self.assertEqual(cluster.snapshot.contract.strike, 192.5)  # lead is the largest premium
        self.assertEqual(len(cluster.members), 3)
        self.assertIn("(est.)", cluster.reasons[0])
        self.assertEqual([a.snapshot.contract.strike for a in singles], [240])

    def test_too_few_strikes_stay_single(self):
        clustered, singles = cluster_alerts([contract_alert(190), contract_alert(192.5)], SETTINGS)
        self.assertEqual((len(clustered), len(singles)), (0, 2))

    def test_calls_and_puts_do_not_mix(self):
        mixed = [contract_alert(190), contract_alert(192.5, side=OptionSide.PUT), contract_alert(195)]
        self.assertEqual(cluster_alerts(mixed, SETTINGS)[0], [])

    def test_bought_and_sold_legs_are_a_spread_not_a_cluster(self):
        butterfly = [contract_alert(190, trade_side=TradeSide.BUY), contract_alert(192.5, trade_side=TradeSide.SELL),
                     contract_alert(195, trade_side=TradeSide.BUY)]
        clustered, singles = cluster_alerts(butterfly, SETTINGS)
        self.assertEqual(clustered, [])
        self.assertEqual(len(singles), 3)

    def test_trade_side_is_shared_side_and_unknowns_do_not_break_it(self):
        bought = [contract_alert(190, trade_side=TradeSide.BUY), contract_alert(192.5),
                  contract_alert(195, trade_side=TradeSide.BUY)]
        self.assertEqual(cluster_alerts(bought, SETTINGS)[0][0].trade_side, TradeSide.BUY)
        leaning = [contract_alert(190, trade_side=TradeSide.BUY), contract_alert(192.5, trade_side=TradeSide.LEAN_BUY),
                   contract_alert(195)]
        self.assertEqual(cluster_alerts(leaning, SETTINGS)[0][0].trade_side, TradeSide.LEAN_BUY)

    def test_expiry_window_is_measured_from_the_earliest_expiry(self):
        alerts = [contract_alert(190, expiry=EXPIRY + timedelta(days=d)) for d in (0, 10, 20)]
        windows = expiry_windows(alerts)
        self.assertEqual([len(w) for w in windows], [2, 1])  # day 20 is 20 days from the first, even if 10 from the second

    def test_long_dated_whales_never_join(self):
        members = [contract_alert(190), contract_alert(192.5, whale=True), contract_alert(195)]
        clustered, singles = cluster_alerts(members, SETTINGS)
        self.assertEqual(clustered, [])
        self.assertEqual(len(singles), 3)

    def test_five_strikes_is_extreme(self):
        members = [contract_alert(k) for k in (190, 192.5, 195, 197.5, 200)]
        self.assertEqual(cluster_alerts(members, SETTINGS)[0][0].severity, Severity.EXTREME)


class OutputTests(unittest.TestCase):
    def test_card_and_log_describe_the_cluster(self):
        cluster = cluster_alerts([contract_alert(k, trade_side=TradeSide.BUY) for k in (190, 192.5, 195)], SETTINGS)[0][0]
        text = DiscordNotifier("").group_payload([cluster])["embeds"][0]["description"]
        self.assertIn("3-strike cluster (est.)", text)
        self.assertIn("190C-195C", text)
        self.assertIn("Est. $300,000", text)
        self.assertIn("bought at ask (est.)", text)
        record = alert_record(cluster, "main", NOW)
        self.assertEqual((record["cluster_size"], record["cluster_strikes"]), (3, [190, 192.5, 195]))
        self.assertEqual(alert_record(contract_alert(190), "main", NOW)["cluster_size"], 0)


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def make_scanner(self, alerts):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.settings = Settings(core_universe={"NVDA"}, cluster_min_contracts=3)
        scanner.data = Mock(option_snapshots=Mock(return_value=[a.snapshot for a in alerts]))
        scanner.rolling = Mock(has_history=Mock(return_value=True), volume_delta=Mock(return_value=500), iv_change=Mock(return_value=None))
        scanner.daily_report = Mock()
        scanner.deduper = AlertDeduper(os.path.join(self.tmp.name, "state.json"))
        scanner.discord = Mock(send_group=Mock(return_value=True))
        scanner.notifiers = {"main": scanner.discord}
        scanner.card_budget = Mock(used=Mock(return_value=0))
        scanner.alert_log = Mock()
        scanner.filtered_logged = set()
        return scanner

    def test_flow_too_small_alone_is_sent_as_one_cluster(self):
        alerts = [contract_alert(k, premium=60_000) for k in (190, 192.5, 195)]  # each under the $150K card floor
        scanner = self.make_scanner(alerts)
        with patch("app.scanner.evaluate_contract", side_effect=alerts * 2):
            scanner.run_once()
            sent = scanner.discord.send_group.call_args.args[0]
            self.assertEqual([(a.alert_type, a.estimated_premium) for a in sent], [("ticker", 180_000)])
            self.assertEqual(scanner.daily_report.record.call_count, 3)  # members, not the cluster
            for alert in alerts:
                self.assertIn(alert.snapshot.contract.option_symbol, scanner.deduper.contracts)
            scanner.run_once()  # same cluster next scan: held by the ticker cooldown
        self.assertEqual(scanner.discord.send_group.call_count, 1)

    def test_cluster_is_not_reposted_after_the_ticker_cooldown(self):
        alerts = [contract_alert(k, premium=60_000) for k in (190, 192.5, 195)]
        scanner = self.make_scanner(alerts)
        with patch("app.scanner.evaluate_contract", side_effect=alerts * 2):
            scanner.run_once()
            scanner.deduper.tickers = {}  # ticker cooldown over; every strike was already posted today
            scanner.run_once()
        self.assertEqual(scanner.discord.send_group.call_count, 1)

    def test_cluster_with_a_new_strike_is_posted(self):
        first = [contract_alert(k, premium=60_000) for k in (190, 192.5, 195)]
        later = first + [contract_alert(197.5, premium=60_000)]
        scanner = self.make_scanner(first)
        with patch("app.scanner.evaluate_contract", side_effect=first + later):
            scanner.run_once()
            scanner.deduper.tickers = {}
            scanner.data.option_snapshots.return_value = [a.snapshot for a in later]
            scanner.run_once()
        self.assertEqual(scanner.discord.send_group.call_count, 2)


if __name__ == "__main__":
    unittest.main()
