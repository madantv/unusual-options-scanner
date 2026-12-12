import os
import tempfile
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from app import outcome_report
from app.config import ticker_group
from app.models import Alert, OptionContract, OptionSide, OptionSnapshot, Severity
from app.outcomes import (
    MISSED,
    AlertLog,
    OutcomeTracker,
    alert_record,
    HORIZONS,
    due_horizons,
    horizon_targets,
    quote_symbol,
)

NY = ZoneInfo("America/New_York")
SENT = datetime(2026, 12, 10, 10, 30, tzinfo=NY)  # Thursday
OSI = "NVDA  261218C00195000"


def make_alert(symbol="NVDA", side=OptionSide.CALL, dte=8, underlying=190.0):
    contract = OptionContract(symbol, OSI, date(2026, 12, 18), 195.0, side, dte)
    snap = OptionSnapshot(contract, 4000, 1000, 2.5, underlying, SENT)
    return Alert("contract", Severity.HIGH, symbol, snap, [], 1200, 300_000)


def record(**outcomes):
    base = alert_record(make_alert(), "main", SENT)
    return {**base, "outcomes": outcomes}


class AlertRecordTests(unittest.TestCase):
    def test_record_captures_alert_fields(self):
        rec = alert_record(make_alert(), "0dte", SENT)
        self.assertEqual(rec["ticker"], "NVDA")
        self.assertEqual(rec["route"], "0dte")
        self.assertEqual(rec["side"], "CALL")
        self.assertEqual(rec["group"], "single")
        self.assertEqual(rec["underlying_price"], 190.0)
        self.assertEqual(rec["vol_oi"], 4.0)
        self.assertEqual(rec["outcomes"], {})

    def test_ticker_groups(self):
        self.assertEqual(ticker_group("spy"), "mega_etf")
        self.assertEqual(ticker_group("IWM"), "index_etf")
        self.assertEqual(ticker_group("AAPL"), "single")

    def test_index_tickers_quote_with_dollar_prefix(self):
        self.assertEqual(quote_symbol("SPX"), "$SPX")
        self.assertEqual(quote_symbol("NVDA"), "NVDA")


class HorizonTests(unittest.TestCase):
    def test_targets_skip_weekends(self):
        targets = horizon_targets(SENT)
        self.assertEqual(targets["1h"], SENT + timedelta(hours=1))
        self.assertEqual(targets["close"], SENT.replace(hour=16, minute=0))
        self.assertEqual(targets["1d"].date(), date(2026, 12, 11))  # Friday
        self.assertEqual(targets["5d"].date(), date(2026, 12, 17))  # next Thursday

    def test_one_hour_is_capped_at_close(self):
        late = SENT.replace(hour=15, minute=40)
        self.assertEqual(horizon_targets(late)["1h"], late.replace(hour=16, minute=0))

    def test_due_within_window_and_missed_after(self):
        filled_short = record(**{"15m": {"underlying": 190.0}, "30m": {"underlying": 190.0}})
        self.assertEqual(due_horizons(filled_short, SENT + timedelta(minutes=50)), ([], []))
        self.assertEqual(due_horizons(filled_short, SENT + timedelta(hours=1, minutes=5)), (["1h"], []))
        self.assertEqual(due_horizons(filled_short, SENT + timedelta(hours=2)), ([], ["1h"]))

    def test_short_horizons_target_15_and_30_minutes(self):
        # R20.1: 0DTE signals mostly peak within the hour, so record earlier prices too
        targets = horizon_targets(SENT)
        self.assertEqual(targets["15m"], SENT + timedelta(minutes=15))
        self.assertEqual(targets["30m"], SENT + timedelta(minutes=30))
        late = SENT.replace(hour=15, minute=50)
        self.assertEqual(horizon_targets(late)["15m"], late.replace(hour=16, minute=0))
        self.assertEqual(horizon_targets(late)["30m"], late.replace(hour=16, minute=0))

    def test_short_horizons_have_a_tight_fill_window(self):
        # a 15-minute price read 20 minutes late would really be a 35-minute price
        self.assertEqual(due_horizons(record(), SENT + timedelta(minutes=19)), (["15m"], []))
        self.assertEqual(due_horizons(record(), SENT + timedelta(minutes=21)), ([], ["15m"]))
        self.assertEqual(due_horizons(record(), SENT + timedelta(minutes=34)), (["30m"], ["15m"]))
        self.assertEqual(due_horizons(record(), SENT + timedelta(minutes=36)), ([], ["15m", "30m"]))

    def test_horizons_are_in_time_order(self):
        targets = horizon_targets(SENT)
        self.assertEqual(list(HORIZONS), sorted(HORIZONS, key=lambda h: targets[h]))

    def test_filled_horizons_are_not_due_again(self):
        rec = record(**{"1h": {"underlying": 191.0}})
        due, missed = due_horizons(rec, SENT + timedelta(hours=1, minutes=5))
        self.assertNotIn("1h", due + missed)


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = AlertLog(os.path.join(self.tmp.name, "alert_log.jsonl"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_and_load_round_trip(self):
        self.log.append([record(), record()])
        self.assertEqual(len(self.log.load()), 2)

    def test_unreadable_lines_are_skipped(self):
        self.log.append([record()])
        with open(self.log.path, "a") as f:
            f.write("{not json\n")
        self.assertEqual(len(self.log.load()), 1)

    def test_update_fills_due_horizon_with_one_batched_quote(self):
        self.log.append([record()])
        quotes, marks = Mock(return_value={"NVDA": 192.0}), Mock(return_value={OSI: 3.1})
        filled = OutcomeTracker(self.log, quotes, marks).update(SENT + timedelta(hours=1, minutes=1))
        self.assertEqual(filled, 1)
        quotes.assert_called_once_with(["NVDA"])
        marks.assert_called_once_with([OSI])
        outcome = self.log.load()[0]["outcomes"]["1h"]
        self.assertEqual((outcome["underlying"], outcome["option"]), (192.0, 3.1))

    def test_missing_quote_retries_then_marks_missed(self):
        self.log.append([record()])
        tracker = OutcomeTracker(self.log, Mock(return_value={}), Mock(return_value={}))
        self.assertEqual(tracker.update(SENT + timedelta(hours=1, minutes=1)), 0)
        self.assertNotIn("1h", self.log.load()[0]["outcomes"])
        tracker.update(SENT + timedelta(hours=2))
        self.assertEqual(self.log.load()[0]["outcomes"]["1h"], MISSED)

    def test_nothing_due_makes_no_request(self):
        self.log.append([record()])
        quotes = Mock()
        OutcomeTracker(self.log, quotes, quotes).update(SENT + timedelta(minutes=10))
        quotes.assert_not_called()

    def test_quote_failure_leaves_log_unchanged(self):
        self.log.append([record()])
        tracker = OutcomeTracker(self.log, Mock(side_effect=RuntimeError("429")), Mock())
        self.assertEqual(tracker.update(SENT + timedelta(hours=1, minutes=1)), 0)
        self.assertEqual(self.log.load()[0]["outcomes"], {})

    def test_expired_option_is_not_quoted_but_underlying_still_fills(self):
        self.log.append([{**record(), "expiration": "2026-12-10", "dte": 0}])
        quotes, marks = Mock(return_value={"NVDA": 200.0}), Mock()
        next_day_check = datetime(2026, 12, 11, 16, 5, tzinfo=NY)  # 1d horizon, a day after expiry
        OutcomeTracker(self.log, quotes, marks).update(next_day_check)
        marks.assert_not_called()
        self.assertEqual(self.log.load()[0]["outcomes"]["1d"]["underlying"], 200.0)

    def test_option_mark_failure_still_records_underlying(self):
        self.log.append([record()])
        marks = Mock(side_effect=RuntimeError("bad option symbol"))
        tracker = OutcomeTracker(self.log, Mock(return_value={"NVDA": 192.0}), marks)
        self.assertEqual(tracker.update(SENT + timedelta(hours=1, minutes=1)), 1)
        outcome = self.log.load()[0]["outcomes"]["1h"]
        self.assertEqual((outcome["underlying"], outcome["option"]), (192.0, None))


def fake_hit(side, move, horizon):
    if abs(move) < 0.25:
        return None
    return move > 0 if side == "CALL" else move < 0


class ReportTests(unittest.TestCase):
    def test_summarize_counts_hits_and_signed_median(self):
        call_up = {**record(close={"underlying": 192.0}), "side": "CALL"}     # +1.05%
        call_flat = {**record(close={"underlying": 190.1}), "side": "CALL"}   # +0.05%
        put_up = {**record(close={"underlying": 193.8}), "side": "PUT"}       # +2.0%
        unfilled = record()
        with patch.object(outcome_report, "is_hit", fake_hit):
            rows = outcome_report.summarize([call_up, call_flat, put_up, unfilled], "close", "side")
        by_side = {row["key"]: row for row in rows}
        self.assertEqual((by_side["CALL"]["n"], by_side["CALL"]["hits"], by_side["CALL"]["hit_rate"]), (2, 1, 1.0))
        self.assertEqual((by_side["PUT"]["misses"], by_side["PUT"]["hit_rate"]), (1, 0.0))
        self.assertAlmostEqual(by_side["PUT"]["median_move"], -2.0)

    def test_is_hit_follows_side_outside_dead_zone(self):
        self.assertTrue(outcome_report.is_hit("CALL", 0.6, "close"))
        self.assertFalse(outcome_report.is_hit("CALL", -0.6, "close"))
        self.assertTrue(outcome_report.is_hit("PUT", -0.6, "close"))
        self.assertFalse(outcome_report.is_hit("PUT", 0.6, "close"))

    def test_report_covers_short_horizons(self):
        text = outcome_report.report([record(**{"15m": {"underlying": 191.0}, "30m": {"underlying": 189.0}})])
        self.assertIn("[15m] by severity", text)
        self.assertIn("[30m] by severity", text)
        self.assertIsNone(outcome_report.is_hit("CALL", 0.04, "15m"))
        self.assertTrue(outcome_report.is_hit("CALL", 0.06, "15m"))

    def test_is_hit_dead_zone_widens_with_horizon(self):
        self.assertIsNone(outcome_report.is_hit("CALL", 0.1, "1h"))
        self.assertTrue(outcome_report.is_hit("CALL", 0.2, "1h"))
        self.assertIsNone(outcome_report.is_hit("CALL", 0.8, "5d"))
        self.assertTrue(outcome_report.is_hit("CALL", 1.2, "5d"))

    def test_report_runs_end_to_end(self):
        text = outcome_report.report([record(close={"underlying": 192.0}), record(close=MISSED)])
        self.assertIn("[close] by severity", text)
        self.assertIn("100%", text)

    def test_dte_buckets(self):
        self.assertEqual([outcome_report.dte_bucket(d) for d in (0, 5, 14, 45)], ["0DTE", "1-7", "8-20", "21+"])

    def test_missed_outcomes_are_ignored(self):
        self.assertIsNone(outcome_report.horizon_move(record(close=MISSED), "close"))


if __name__ == "__main__":
    unittest.main()
