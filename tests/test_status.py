"""Scanner-status notices and the fixed channels for reports and ticker cards."""
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from app.channels import FOLLOWUPS, MAIN, RECAP, SENTIMENT, STATUS, build_notifiers
from app.status import StatusReporter, clean

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("America/New_York"))


def reporter():
    notifier = Mock(send_payload=Mock(return_value=True))
    return StatusReporter(notifier), notifier


class StatusReporterTests(unittest.TestCase):
    def test_no_status_webhook_posts_nothing(self):
        status = StatusReporter(None)
        status.started("live", 250, ["main"], NOW)
        status.scan_failed(RuntimeError("boom"), NOW)  # no error raised, nothing to send

    def test_started_lists_channels(self):
        status, notifier = reporter()
        status.started("live", 250, ["whales", "main"], NOW)
        embed = notifier.send_payload.call_args.args[0]["embeds"][0]
        self.assertEqual(embed["title"], "🟢 Scanner started")
        self.assertIn("250 tickers · channels: main, whales", embed["description"])

    def test_same_error_posts_once_an_hour_then_recovery_once(self):
        status, notifier = reporter()
        status.scan_failed(RuntimeError("Schwab auth required"), NOW)
        status.scan_failed(RuntimeError("Schwab auth required"), NOW + timedelta(minutes=30))
        self.assertEqual(notifier.send_payload.call_count, 1)
        status.scan_failed(RuntimeError("still down"), NOW + timedelta(minutes=61))
        self.assertEqual(notifier.send_payload.call_count, 2)
        status.scan_ok(NOW + timedelta(minutes=62))
        status.scan_ok(NOW + timedelta(minutes=63))
        titles = [c.args[0]["embeds"][0]["title"] for c in notifier.send_payload.call_args_list]
        self.assertEqual(titles, ["🔴 Scan failed · RuntimeError"] * 2 + ["✅ Scans recovered"])

    def test_links_are_removed_and_text_is_capped(self):
        text = clean("Schwab auth required. Authorize at: https://api.schwabapi.com/v1/oauth/authorize?client_id=abc")
        self.assertNotIn("http", text)
        self.assertNotIn("client_id", text)
        self.assertEqual(len(clean("x" * 1000)), 300)


class ScanLoopTests(unittest.TestCase):
    def make_scanner(self, fails):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.settings = Mock(timezone="America/New_York")
        scanner.run_once = Mock(side_effect=RuntimeError("Schwab down") if fails else None)
        scanner.status = Mock()
        return scanner

    def test_a_failed_scan_is_reported_and_does_not_stop_the_loop(self):
        scanner = self.make_scanner(fails=True)
        with self.assertLogs("app.scanner", level="ERROR"):
            scanner.scan_and_report()
        scanner.status.scan_failed.assert_called_once()
        scanner.status.scan_ok.assert_not_called()

    def test_a_good_scan_reports_ok(self):
        scanner = self.make_scanner(fails=False)
        scanner.scan_and_report()
        scanner.status.scan_ok.assert_called_once()


class ReportChannelTests(unittest.TestCase):
    def make_scanner(self, routes):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.discord = Mock(name="main")
        scanner.notifiers = {MAIN: scanner.discord, **{route: Mock(name=route) for route in routes}}
        return scanner

    def test_build_notifiers_skips_empty_routes_and_has_no_status_by_default(self):
        notifiers = build_notifiers("https://example.invalid/m", {RECAP: "https://example.invalid/r", SENTIMENT: ""})
        self.assertEqual(set(notifiers), {MAIN, RECAP})
        self.assertNotIn(STATUS, notifiers)  # StatusReporter then gets None and stays silent

    def test_reports_use_their_channel_or_fall_back_to_main(self):
        scanner = self.make_scanner([RECAP, FOLLOWUPS])
        self.assertIs(scanner.notifier(RECAP), scanner.notifiers[RECAP])
        self.assertIs(scanner.notifier(FOLLOWUPS), scanner.notifiers[FOLLOWUPS])
        self.assertIs(scanner.notifier(SENTIMENT), scanner.discord)

    def test_scorecard_goes_to_recap(self):
        scanner = self.make_scanner([RECAP])
        scanner.notifiers[RECAP].send_payload.return_value = True
        scanner.alert_log = Mock(load=Mock(return_value=[]))
        scanner.scorecard = Mock()
        scanner.fill_peaks = Mock()
        scanner.send_pdf_report = Mock()
        with patch("app.scanner.signals_for_day", return_value=[{}]), \
                patch("app.scanner.scorecard_payload", return_value={"embeds": []}):
            scanner.send_scorecard(NOW.replace(hour=16, minute=31))
        scanner.notifiers[RECAP].send_payload.assert_called_once()
        scanner.discord.send_payload.assert_not_called()


if __name__ == "__main__":
    unittest.main()
