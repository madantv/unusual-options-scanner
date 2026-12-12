"""End-of-day PDF report: content, file output, Discord upload and scheduling."""
import os
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from app.discord import DiscordNotifier
from app.pdf_report import measured, money, premium_bucket, report_path, story, write_report

ET = ZoneInfo("America/New_York")
DAY = date(2026, 12, 11)


def record(symbol="NVDA  261218C00195000", hour=10, ask=2.0, close=3.0, one_hour=2.5, route="main", **extra):
    sent = datetime(2026, 12, 11, hour, 5, tzinfo=ET)
    base = {"id": f"{symbol}@{sent.isoformat()}", "sent_at": sent.isoformat(), "route": route, "ticker": "NVDA",
            "option_symbol": symbol, "side": "CALL", "strike": 195.0, "dte": 7, "severity": "HIGH",
            "trade_side": "BUY", "estimated_premium": 800_000, "option_ask": ask, "option_mark": ask,
            "outcomes": {"close": {"option": close}, "1h": {"option": one_hour}},
            "peak": {"option": max(close, one_hour), "at": sent.replace(hour=hour + 1).isoformat(), "source": "trades"}}
    return {**base, **extra}


def text_of(parts) -> str:
    """All paragraph and table text in a story, for content checks."""
    out = []
    for part in parts:
        if hasattr(part, "getPlainText"):
            out.append(part.getPlainText())
        for row in getattr(part, "_cellvalues", []):
            out.extend(str(cell) for cell in row)
        out.append(text_of(getattr(part, "_content", [])))
    return " ".join(out)


class ContentTests(unittest.TestCase):
    def test_rows_carry_grouping_fields(self):
        row = measured([record()], DAY)[0]
        self.assertEqual((row["time"], row["hour"], row["dte_bucket"], row["premium"], row["exit_1h"]),
                         ("10:05", "10:00", "1-7", "$750K-2M", 2.5))
        self.assertEqual((row["exit"], row["exit_close"], row["peak_time"]), (3.0, 3.0, "11:05"))
        self.assertAlmostEqual(row["return_pct"], 50.0)

    def test_times_are_shown_in_eastern_even_when_logged_in_utc(self):
        utc = record()
        utc["sent_at"] = datetime(2026, 12, 11, 15, 5, tzinfo=ZoneInfo("UTC")).isoformat()  # 10:05 ET
        utc["peak"]["at"] = datetime(2026, 12, 11, 16, 5, tzinfo=ZoneInfo("UTC")).isoformat()  # 11:05 ET
        row = measured([utc], DAY)[0]
        self.assertEqual((row["time"], row["hour"], row["peak_time"]), ("10:05", "10:00", "11:05"))

    def test_buckets_and_money(self):
        self.assertEqual([premium_bucket(p) for p in (6e6, 2e6, 300_000, 10, None)],
                         ["$5M+", "$2M-5M", "$250K-750K", "under $250K", "under $250K"])
        self.assertEqual((money(-1234.4), money(50)), ("-$1,234", "+$50"))

    def test_story_has_overview_breakdowns_and_signal_list(self):
        records = [record(), record("SPY  261211P00600000", hour=14, ask=4.0, close=0.5, route="0dte"),
                   record("QQQ  261218C00500000", route="filtered")]
        text = text_of(story(records, DAY))
        for expected in ("Signals sent / measured", "2 / 2", "Filtered out, not sent (1)", "By channel",
                         "By ticker (top 15 by signals)", "Best 10", "All measured signals (2)", "+$100",
                         "Win rate at peak", "Held to the close instead", "Time (ET)", "Peak at (ET)",
                         "By alert hour (ET)", "All times are US Eastern (ET)"):
            self.assertIn(expected, text)

    def test_day_without_measurable_signals_still_writes(self):
        no_price = {k: v for k, v in record(outcomes={}).items() if k != "peak"}
        self.assertIn("none could be measured", text_of(story([no_price], DAY)))


class FileTests(unittest.TestCase):
    def test_writes_a_pdf_under_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_report([record()], DAY, report_path(tmp, DAY))
            self.assertTrue(path.endswith(os.path.join("reports", "daily_report_2026-12-11.pdf")))
            with open(path, "rb") as f:
                self.assertEqual(f.read(5), b"%PDF-")


class UploadTests(unittest.TestCase):
    def test_send_file_posts_multipart(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f, patch("requests.post") as post:
            f.write(b"%PDF-1.4")
            f.flush()
            self.assertTrue(DiscordNotifier("https://example.invalid/hook").send_file(f.name, "report", "pdf"))
            self.assertEqual(post.call_args.kwargs["files"]["files[0]"][2], "application/pdf")
            self.assertIn("payload_json", post.call_args.kwargs["data"])

    def test_no_webhook_skips(self):
        self.assertFalse(DiscordNotifier("").send_file("missing.pdf", "x", "pdf"))


class SchedulingTests(unittest.TestCase):
    def make_scanner(self, tmp, enabled=True, send_ok=True):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.settings = Mock(pdf_report_enabled=enabled, data_dir=tmp)
        scanner.alert_log = Mock(load=Mock(return_value=[record()]))
        scanner.scorecard = Mock()
        scanner.discord = Mock(send_payload=Mock(return_value=send_ok), send_file=Mock(return_value=True))
        scanner.notifiers = {"main": scanner.discord}
        return scanner

    def test_pdf_follows_the_scorecard(self):
        with tempfile.TemporaryDirectory() as tmp:
            scanner = self.make_scanner(tmp)
            scanner.send_scorecard(datetime(2026, 12, 11, 16, 30, tzinfo=ET))
            self.assertTrue(os.path.exists(scanner.discord.send_file.call_args.args[0]))
            scanner.scorecard.mark_sent.assert_called_once()

    def test_disabled_or_failed_scorecard_sends_no_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            for scanner in (self.make_scanner(tmp, enabled=False), self.make_scanner(tmp, send_ok=False)):
                scanner.send_scorecard(datetime(2026, 12, 11, 16, 30, tzinfo=ET))
                scanner.discord.send_file.assert_not_called()

    def test_pdf_failure_does_not_undo_the_scorecard(self):
        with tempfile.TemporaryDirectory() as tmp, patch("app.scanner.write_report", side_effect=OSError("disk")):
            scanner = self.make_scanner(tmp)
            scanner.send_scorecard(datetime(2026, 12, 11, 16, 30, tzinfo=ET))
            scanner.scorecard.mark_sent.assert_called_once()
            scanner.discord.send_file.assert_not_called()


if __name__ == "__main__":
    unittest.main()
