"""R8: next-day open interest confirmation of alerted flow."""
import os
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity
from app.oi_confirmation import OpenInterestCheck, oi_result, payload, pending
from app.outcomes import AlertLog, alert_record
from app.schwab import quote_open_interest

ET = ZoneInfo("America/New_York")
YESTERDAY = datetime(2026, 12, 10, 11, 0, tzinfo=ET)
MORNING = datetime(2026, 12, 11, 9, 0, tzinfo=ET)


def record(symbol="NVDA  261218C00195000", sent=YESTERDAY, expiration="2026-12-18", volume=8000, oi=1000,
           route="main", **extra):
    return {"id": f"{symbol}@{sent.isoformat()}", "sent_at": sent.isoformat(), "route": route, "ticker": "NVDA",
            "option_symbol": symbol, "side": "CALL", "strike": 195.0, "expiration": expiration,
            "volume": volume, "open_interest": oi, **extra}


class SelectionTests(unittest.TestCase):
    def test_pending_is_earlier_days_with_baseline_and_unchecked(self):
        records = [
            record(),
            record(sent=MORNING.replace(hour=8)),                       # today: OI hasn't updated yet
            record(sent=datetime(2026, 12, 1, 11, tzinfo=ET)),          # too old
            record(oi_check={"checked_at": "x"}),                       # already done
            {k: v for k, v in record().items() if k != "open_interest"},  # logged before R8
        ]
        self.assertEqual(pending(records, MORNING), [records[0]])

    def test_opening_needs_oi_to_rise_by_half_the_volume(self):
        self.assertTrue(oi_result(record(), 5000, MORNING)["opened"])    # +4,000 of 8,000
        self.assertFalse(oi_result(record(), 4999, MORNING)["opened"])
        check = oi_result(record(), 7200, MORNING)["oi_check"]
        self.assertEqual((check["oi_before"], check["oi_after"], check["oi_change"]), (1000, 7200, 6200))


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = AlertLog(os.path.join(self.tmp.name, "alert_log.jsonl"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_results_are_saved_and_expired_or_unquoted_handled(self):
        opened = record()
        expired = record(symbol="NVDA  261210C00190000", expiration="2026-12-10")
        unquoted = record(symbol="NVDA  261218C00200000")
        today = record(sent=MORNING.replace(hour=8, minute=30))
        self.log.append([opened, expired, unquoted, today])
        quote = Mock(return_value={opened["option_symbol"]: 7200})
        checked = OpenInterestCheck(self.log, quote).run(MORNING)

        quote.assert_called_once_with(["NVDA  261218C00195000", "NVDA  261218C00200000"])
        self.assertEqual([r["option_symbol"] for r in checked], [opened["option_symbol"]])
        saved = {r["option_symbol"] + r["sent_at"]: r for r in self.log.load()}
        self.assertTrue(saved[opened["option_symbol"] + opened["sent_at"]]["opened"])
        self.assertIsNone(saved[expired["option_symbol"] + expired["sent_at"]]["opened"])
        self.assertEqual(saved[expired["option_symbol"] + expired["sent_at"]]["oi_check"]["reason"], "expired")
        self.assertNotIn("oi_check", saved[unquoted["option_symbol"] + unquoted["sent_at"]])  # retried next day
        self.assertNotIn("oi_check", saved[today["option_symbol"] + today["sent_at"]])

    def test_nothing_pending_makes_no_request(self):
        quote = Mock()
        self.assertEqual(OpenInterestCheck(self.log, quote).run(MORNING), [])
        quote.assert_not_called()


class PayloadTests(unittest.TestCase):
    def checked(self, **kwargs):
        base = record(**kwargs)
        return {**base, **oi_result(base, kwargs.get("after", 7200), MORNING)}

    def test_card_lists_opened_contracts_and_counts(self):
        card = payload([self.checked(), self.checked(symbol="NVDA  261218C00200000", oi=1000)
                        | {"opened": False}])
        embed = card["embeds"][0]
        self.assertIn("1 of 2 signals look like new positions", embed["description"])
        self.assertIn("**NVDA 195C 12/18**: OI +6,200 vs 8,000 traded → opening", embed["description"])
        self.assertIn("Dec 10", embed["title"])

    def test_filtered_signals_are_not_posted_and_repeats_count_once(self):
        first = self.checked()
        repeat = {**first, "sent_at": YESTERDAY.replace(hour=12).isoformat()}
        self.assertIsNone(payload([self.checked(route="filtered")]))
        self.assertIn("1 of 1 signals", payload([first, repeat])["embeds"][0]["description"])


class FieldTests(unittest.TestCase):
    def test_alert_record_keeps_volume_and_open_interest(self):
        contract = OptionContract("NVDA", "NVDA  261218C00195000", date(2026, 12, 18), 195.0, OptionSide.CALL, 7)
        snap = OptionSnapshot(contract, 8000, 1000, 2.0, 190.0, YESTERDAY)
        rec = alert_record(Alert("contract", Severity.HIGH, "x", snap, [], 500, 200_000), "main", YESTERDAY)
        self.assertEqual((rec["volume"], rec["open_interest"]), (8000, 1000))

    def test_quote_extracts_open_interest(self):
        data = {"NVDA  261218C00195000": {"quote": {"openInterest": 7200.0}}}
        self.assertEqual(quote_open_interest(data, "NVDA  261218C00195000"), 7200)
        self.assertIsNone(quote_open_interest(data, "missing"))


class ScannerTests(unittest.TestCase):
    def make_scanner(self, send_ok=True):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.open_interest = Mock(run=Mock(return_value=[PayloadTests().checked()]))
        scanner.oi_schedule = Mock()
        scanner.discord = Mock(send_payload=Mock(return_value=send_ok))
        scanner.notifiers = {"main": scanner.discord}
        scanner.pending_oi_card = None
        return scanner

    def test_posts_and_marks_done(self):
        scanner = self.make_scanner()
        scanner.check_open_interest(MORNING)
        scanner.discord.send_payload.assert_called_once()
        scanner.oi_schedule.mark_sent.assert_called_once_with(MORNING)

    def test_failed_post_is_retried_without_checking_again(self):
        scanner = self.make_scanner(send_ok=False)
        scanner.check_open_interest(MORNING)
        scanner.oi_schedule.mark_sent.assert_not_called()
        scanner.discord.send_payload.return_value = True
        scanner.check_open_interest(MORNING)
        self.assertEqual(scanner.open_interest.run.call_count, 1)
        scanner.oi_schedule.mark_sent.assert_called_once()

    def test_nothing_to_report_still_marks_done(self):
        scanner = self.make_scanner()
        scanner.open_interest.run.return_value = []
        scanner.check_open_interest(MORNING)
        scanner.discord.send_payload.assert_not_called()
        scanner.oi_schedule.mark_sent.assert_called_once()


if __name__ == "__main__":
    unittest.main()
