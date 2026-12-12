import os
import tempfile
import unittest
from datetime import date, datetime, time
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from app import performance_report as pr
from app.outcomes import MISSED

NY = ZoneInfo("America/New_York")
DAY = date(2026, 12, 11)


def rec(symbol="NVDA", strike=195.0, side="CALL", ask=2.0, mark=1.9, close=None, hour=None,
        severity="HIGH", route="main", sent="2026-12-11T10:30:00-05:00", option_symbol=None, peak="close"):
    """`peak` defaults to the close price, as when nothing traded higher after the alert."""
    if peak == "close":
        peak = close if close not in (None, MISSED) else None
    outcomes = {}
    if close is not None:
        outcomes["close"] = close if close == MISSED else {"underlying": 100.0, "option": close}
    if hour is not None:
        outcomes["1h"] = {"underlying": 100.0, "option": hour}
    return {
        "sent_at": sent, "ticker": symbol, "strike": strike, "side": side, "dte": 7,
        "option_symbol": option_symbol or f"{symbol}{strike}{side}", "severity": severity, "route": route,
        "option_ask": ask, "option_mark": mark, "outcomes": outcomes,
        **({"peak": {"option": peak, "at": None, "source": "close mark"}} if peak is not None else {}),
    }


class MeasureTests(unittest.TestCase):
    def test_return_uses_ask_entry_and_close_mark(self):
        result = pr.signal_result(rec(ask=2.0, close=3.0))
        self.assertEqual((result["entry"], result["exit"]), (2.0, 3.0))
        self.assertAlmostEqual(result["return_pct"], 50.0)
        self.assertAlmostEqual(result["pnl_contract"], 100.0)
        self.assertEqual(result["label"], "NVDA 195C 7DTE")

    def test_entry_falls_back_to_mark_without_ask(self):
        self.assertEqual(pr.signal_result(rec(ask=None, mark=1.5, close=3.0))["entry"], 1.5)

    def test_unmeasurable_signals_return_none(self):
        self.assertIsNone(pr.signal_result(rec(close=None)))
        self.assertIsNone(pr.signal_result(rec(close=MISSED)))
        self.assertIsNone(pr.signal_result(rec(ask=None, mark=0, close=1.0)))

    def test_only_first_alert_per_contract_counts(self):
        first = rec(sent="2026-12-11T10:00:00-05:00", close=3.0)
        repeat = rec(sent="2026-12-11T11:00:00-05:00", ask=2.8, close=3.0)
        other_day = rec(sent="2026-12-10T10:00:00-05:00", option_symbol="AMD")
        self.assertEqual(pr.signals_for_day([repeat, other_day, first], DAY), [first])

    def test_summary_stats(self):
        results = [pr.signal_result(r) for r in (rec(close=3.0), rec(close=1.0), rec(close=2.4))]
        stats = pr.summarize(results)  # +50%, -50%, +20%
        self.assertEqual((stats["n"], stats["wins"]), (3, 2))
        self.assertAlmostEqual(stats["avg_pct"], 20 / 3)
        self.assertAlmostEqual(stats["median_pct"], 20.0)
        self.assertAlmostEqual(stats["pnl_contracts"], 40.0)
        self.assertAlmostEqual(stats["pnl_stake"], 200.0)


class PayloadTests(unittest.TestCase):
    def test_payload_has_overview_breakdowns_and_extremes(self):
        records = [
            rec(option_symbol="A", close=3.0, hour=2.2, severity="EXTREME"),
            rec(option_symbol="B", side="PUT", close=1.0, route="0dte"),
            rec(option_symbol="C", close=None),
        ]
        embed = pr.payload(records, DAY)["embeds"][0]
        fields = {f["name"]: f["value"] for f in embed["fields"]}
        self.assertIn("3 signals sent", embed["description"])
        self.assertIn("At close: 2 signals · win 50%", fields["Overview"])
        self.assertIn("After 1h: 1 signals", fields["Overview"])
        self.assertIn("Not measured (no quote): 1", fields["Overview"])
        self.assertIn("**0dte**", fields["By channel"])
        self.assertTrue(fields["Best"].startswith("NVDA 195C"))
        self.assertIn("-50%", fields["Worst"].splitlines()[0])

    def test_pnl_uses_the_peak_and_close_is_shown_for_comparison(self):
        records = [rec(option_symbol="A", close=1.0, peak=5.0), rec(option_symbol="B", close=3.0, peak=3.0)]
        overview = {f["name"]: f["value"] for f in pr.payload(records, DAY)["embeds"][0]["fields"]}["Overview"]
        self.assertIn("At peak: 2 signals · win 100% · avg +100%", overview)
        self.assertIn("At close: 2 signals · win 50%", overview)
        self.assertIn("P&L at peak, 1 contract each: +$400", overview)
        self.assertEqual(pr.scorecard(records, DAY)["best"][0]["exit"], 5.0)

    def test_signal_without_peak_is_not_measured(self):
        card = pr.scorecard([rec(option_symbol="A", close=2.5, peak=None)], DAY)
        self.assertEqual((len(card["peak"]), len(card["close"])), (0, 1))

    def test_overview_shows_card_count_and_extreme_share_against_goals(self):
        records = [rec(option_symbol="A", close=3.0, severity="EXTREME"), rec(option_symbol="B", close=1.0),
                   rec(option_symbol="C", close=1.0), rec(option_symbol="D", close=1.0)]
        overview = pr.payload(records, date(2026, 12, 11))["embeds"][0]["fields"][0]["value"]
        self.assertTrue(overview.startswith("Cards: 4 (goal 20–60) · EXTREME 25% (goal under 10%)"))

    def test_payload_without_results_has_only_overview(self):
        embed = pr.payload([rec(close=None)], DAY)["embeds"][0]
        self.assertEqual([f["name"] for f in embed["fields"]], ["Overview"])


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.schedule = pr.ScorecardSchedule(os.path.join(self.tmp.name, "s.json"), time(16, 30))

    def tearDown(self):
        self.tmp.cleanup()

    def test_due_once_per_weekday_after_report_time(self):
        before = datetime(2026, 12, 11, 16, 0, tzinfo=NY)
        after = datetime(2026, 12, 11, 16, 31, tzinfo=NY)
        saturday = datetime(2026, 12, 12, 17, 0, tzinfo=NY)
        self.assertFalse(self.schedule.is_due(before))
        self.assertTrue(self.schedule.is_due(after))
        self.schedule.mark_sent(after)
        self.assertFalse(self.schedule.is_due(after))
        self.assertFalse(self.schedule.is_due(saturday))


class ScannerScorecardTests(unittest.TestCase):
    def make_scanner(self, records, sent=True):
        from app.scanner import Scanner
        scanner = Scanner.__new__(Scanner)
        scanner.alert_log = Mock(load=Mock(return_value=records))
        scanner.discord = Mock(send_payload=Mock(return_value=sent))
        scanner.notifiers = {"main": scanner.discord}
        scanner.scorecard = Mock()
        return scanner

    def test_sends_and_marks_sent(self):
        scanner = self.make_scanner([rec(close=3.0)])
        now = datetime(2026, 12, 11, 16, 31, tzinfo=NY)
        scanner.send_scorecard(now)
        scanner.discord.send_payload.assert_called_once()
        scanner.scorecard.mark_sent.assert_called_once_with(now)

    def test_no_signals_marks_sent_without_posting(self):
        scanner = self.make_scanner([])
        scanner.send_scorecard(datetime(2026, 12, 11, 16, 31, tzinfo=NY))
        scanner.discord.send_payload.assert_not_called()
        scanner.scorecard.mark_sent.assert_called_once()

    def test_failed_send_is_retried_later(self):
        scanner = self.make_scanner([rec(close=3.0)], sent=False)
        scanner.send_scorecard(datetime(2026, 12, 11, 16, 31, tzinfo=NY))
        scanner.scorecard.mark_sent.assert_not_called()


if __name__ == "__main__":
    unittest.main()
