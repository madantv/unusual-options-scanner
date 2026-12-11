"""R10: earnings catalyst tags."""
import json
import os
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from app.card_context import context_line
from app.catalysts import EarningsCalendar, catalyst_tag, weekdays
from app.config import Thresholds
from app.models import OptionContract, OptionSide, OptionSnapshot
from app.outcome_report import group_key
from app.outcomes import alert_record
from app.rules import evaluate_contract

TODAY = date(2026, 12, 11)  # a Friday
NOW = datetime(2026, 12, 11, 11, 0, tzinfo=ZoneInfo("America/New_York"))


def calendar(tmp, events=None, fetch=None, universe=("ORCL", "NVDA")):
    path = os.path.join(tmp, "earnings_calendar.json")
    if events is not None:
        with open(path, "w") as f:
            json.dump({"fetched": "2026-12-10", "events": events}, f)
    return EarningsCalendar(path, list(universe), horizon_days=7, fetch_day=fetch or Mock(return_value={}))


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patcher = patch("app.catalysts.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_weekdays_skip_weekends(self):
        self.assertEqual([d.isoformat() for d in weekdays(TODAY, 4)], ["2026-12-11", "2026-12-14"])

    def test_keeps_universe_symbols_and_first_date(self):
        reports = {date(2026, 12, 14): {"ORCL": "after close", "KMTS": "after close"},
                   date(2026, 12, 16): {"ORCL": "", "NVDA": "before open"}}
        cal = calendar(self.tmp.name, fetch=lambda day: reports.get(day, {}))
        self.assertEqual(cal.refresh(TODAY), 0)
        self.assertEqual(cal.events, {"ORCL": {"date": "2026-12-14", "time": "after close"},
                                      "NVDA": {"date": "2026-12-16", "time": "before open"}})
        self.assertFalse(cal.is_stale(TODAY))
        self.assertEqual(calendar(self.tmp.name).events["ORCL"]["date"], "2026-12-14")  # saved

    def test_failed_days_keep_their_cached_events(self):
        def fetch(day):
            if day == date(2026, 12, 15):
                raise OSError("timeout")
            return {}
        cal = calendar(self.tmp.name, events={"NVDA": {"date": "2026-12-15", "time": ""},
                                              "ORCL": {"date": "2026-12-14", "time": ""}}, fetch=fetch)
        self.assertEqual(cal.refresh(TODAY), 1)
        self.assertEqual(set(cal.events), {"NVDA"})  # ORCL's day loaded fine and no longer lists it

    def test_unreadable_cache_is_ignored(self):
        path = os.path.join(self.tmp.name, "earnings_calendar.json")
        with open(path, "w") as f:
            f.write("{not json")
        self.assertTrue(EarningsCalendar(path, ["ORCL"]).is_stale(TODAY))


class TagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cal = calendar(self.tmp.name, events={"ORCL": {"date": "2026-12-14", "time": "after close"},
                                                   "NVDA": {"date": "2026-12-11", "time": ""},
                                                   "AMD": {"date": "2026-12-01", "time": ""}})

    def tearDown(self):
        self.tmp.cleanup()

    def test_tags_earnings_on_or_before_expiry(self):
        self.assertEqual(catalyst_tag(self.cal, "ORCL", date(2026, 12, 18), TODAY), "📅 earnings in 3d (after close)")
        self.assertEqual(catalyst_tag(self.cal, "ORCL", date(2026, 12, 14), TODAY), "📅 earnings in 3d (after close)")
        self.assertEqual(catalyst_tag(self.cal, "NVDA", date(2026, 12, 18), TODAY), "📅 earnings today")
        self.assertEqual(catalyst_tag(self.cal, "ORCL", date(2026, 12, 18), date(2026, 12, 13)),
                         "📅 earnings tomorrow (after close)")

    def test_no_tag_after_expiry_past_or_unknown(self):
        self.assertIsNone(catalyst_tag(self.cal, "ORCL", date(2026, 12, 11), TODAY))  # expires first
        self.assertIsNone(catalyst_tag(self.cal, "AMD", date(2026, 12, 18), TODAY))   # already reported
        self.assertIsNone(catalyst_tag(self.cal, "TSLA", date(2026, 12, 18), TODAY))
        self.assertIsNone(catalyst_tag(None, "ORCL", date(2026, 12, 18), TODAY))


def alert(symbol="ORCL", expiry=date(2026, 12, 18)):
    contract = OptionContract(symbol, f"{symbol}  261218C00200000", expiry, 200.0, OptionSide.CALL, 7)
    snap = OptionSnapshot(contract, 2500, 700, 2.05, 198.0, NOW, bid=2.0, ask=2.1)
    return evaluate_contract(snap, 2141, Thresholds(min_score=1))


class ScannerTests(unittest.TestCase):
    def test_alert_copy_carries_the_tag_to_card_and_log(self):
        from app.scanner import Scanner
        with tempfile.TemporaryDirectory() as tmp:
            scanner = Scanner.__new__(Scanner)
            scanner.earnings = calendar(tmp, events={"ORCL": {"date": "2026-12-14", "time": "after close"}})
            original = alert()
            tagged = scanner.with_catalyst(original)
        self.assertIsNone(original.catalyst)  # not mutated
        self.assertIn("📅 earnings in 3d (after close)", context_line(tagged))
        record = alert_record(tagged, "main", NOW)
        self.assertEqual(record["catalyst"], "📅 earnings in 3d (after close)")
        self.assertEqual(group_key(record, "earnings_before_expiry"), "True")
        self.assertEqual(group_key({"catalyst": None}, "earnings_before_expiry"), "False")
        self.assertEqual(group_key({}, "earnings_before_expiry"), "?")

    def test_refresh_runs_once_in_the_background(self):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.earnings = Mock()
        scanner.earnings_thread = None
        scanner.refresh_earnings(NOW)
        first = scanner.earnings_thread
        first.join(timeout=5)
        scanner.earnings.refresh.assert_called_once_with(TODAY)
        scanner.earnings_thread = Mock(is_alive=Mock(return_value=True))
        scanner.refresh_earnings(NOW)  # already running: no second refresh
        self.assertEqual(scanner.earnings.refresh.call_count, 1)

    def test_untagged_alert_is_returned_unchanged(self):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.earnings = None
        original = alert()
        self.assertIs(scanner.with_catalyst(original), original)


if __name__ == "__main__":
    unittest.main()
