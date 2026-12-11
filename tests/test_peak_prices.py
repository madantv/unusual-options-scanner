"""Peak option price after each alert."""
import os
import tempfile
import unittest
from datetime import date, datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from app.outcomes import AlertLog
from app.peak_prices import PeakFiller, peak_after, peak_of

ET = ZoneInfo("America/New_York")
DAY = date(2026, 12, 11)
SENT = datetime(2026, 12, 11, 10, 5, 30, tzinfo=ET)


def candle(hour, minute, high, day=11):
    return {"datetime": int(datetime(2026, 12, day, hour, minute, tzinfo=ET).timestamp() * 1000), "high": high}


def record(symbol="SPXW  261211P07110000", close=3.0, sent=SENT):
    return {"id": f"{symbol}@{sent.isoformat()}", "sent_at": sent.isoformat(), "option_symbol": symbol,
            "outcomes": {"close": {"option": close}} if close is not None else {}}


class PeakAfterTests(unittest.TestCase):
    def test_counts_only_candles_after_the_alert_minute(self):
        candles = [candle(10, 4, 99.0), candle(10, 5, 50.0), candle(10, 6, 8.0), candle(14, 30, 12.5), candle(15, 0, 9.0)]
        high, at = peak_after(candles, SENT)
        self.assertEqual((high, f"{at:%H:%M}"), (12.5, "14:30"))  # 10:04 and the 10:05 candle are ignored

    def test_ignores_other_days_and_empty_candles(self):
        self.assertIsNone(peak_after([candle(10, 30, 0), candle(10, 30, 40.0, day=12)], SENT))


class PeakOfTests(unittest.TestCase):
    def test_traded_high_wins_when_higher_than_close(self):
        peak = peak_of(record(close=3.0), [candle(11, 0, 7.5)])
        self.assertEqual((peak["option"], peak["source"]), (7.5, "trades"))

    def test_close_mark_wins_when_higher_or_nothing_traded(self):
        self.assertEqual(peak_of(record(close=9.0), [candle(11, 0, 7.5)])["source"], "close mark")
        self.assertEqual(peak_of(record(close=2.0), [])["option"], 2.0)

    def test_no_prices_means_no_peak(self):
        self.assertIsNone(peak_of(record(close=None), []))


class FillerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = AlertLog(os.path.join(self.tmp.name, "alert_log.jsonl"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_fills_each_contract_once_and_keeps_failures_for_later(self):
        first, repeat = record(), record(sent=SENT.replace(hour=12))
        broken = record(symbol="NVDA  261218C00195000")
        other_day = record(symbol="AAPL  261218C00342500", sent=SENT.replace(day=10))
        self.log.append([first, repeat, broken, other_day])

        def fetch(symbol, day):
            if symbol.startswith("NVDA"):
                raise OSError("429")
            return [candle(11, 0, 6.0), candle(13, 0, 4.0)]
        fetch_mock = Mock(side_effect=fetch)

        self.assertEqual(PeakFiller(self.log, fetch_mock).fill(DAY), 2)
        self.assertEqual(fetch_mock.call_count, 2)  # SPXW once for both alerts, NVDA once
        saved = {r["id"]: r for r in self.log.load()}
        self.assertEqual(saved[first["id"]]["peak"]["option"], 6.0)
        self.assertEqual(saved[repeat["id"]]["peak"]["source"], "trades")  # 13:00 high of 4.0 beats close 3.0
        self.assertNotIn("peak", saved[broken["id"]])
        self.assertNotIn("peak", saved[other_day["id"]])

    def test_already_filled_records_are_skipped(self):
        self.log.append([{**record(), "peak": {"option": 1.0, "at": None, "source": "close mark"}}])
        fetch = Mock()
        self.assertEqual(PeakFiller(self.log, fetch).fill(DAY), 0)
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
