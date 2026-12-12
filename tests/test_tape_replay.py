"""R15: record what each scan saw, then replay a day under any settings."""
import gzip
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from app import replay
from app.config import Settings, Thresholds
from app.models import OptionContract, OptionSide, OptionSnapshot
from app.tape import TapeWriter, from_row, read_tape, tape_path, to_row, worth_taping

ET = ZoneInfo("America/New_York")
SCAN_1 = datetime(2026, 12, 14, 10, 0, tzinfo=ET)
SCAN_2 = SCAN_1 + timedelta(minutes=1)
WEEKLY = date(2026, 12, 18)
BIG = 20000  # $6M at a $3 mark


def snap(symbol="AAA", last=None, oi=1000, volume=20000, mark=3.0, ts=SCAN_1, strike=600.0):
    contract = OptionContract(symbol, f"{symbol}  {WEEKLY:%y%m%d}C{int(strike * 1000):08d}", WEEKLY, strike,
                              OptionSide.CALL, (WEEKLY - ts.date()).days)
    return OptionSnapshot(contract, volume, oi, mark, 600.0, ts, bid=2.95, ask=3.05, delta=0.5, gamma=0.01,
                          quote_time=ts, last_trade_time=None if last is None else ts, last_trade_price=last,
                          underlying_prev_close=590.0, implied_vol=40.0)


def day_rows():
    """Two scans: a confirmed EXTREME (AAA, bought at ask with vol/OI 20x) and a size-only HIGH (BBB),
    both trading again a minute later."""
    rows = []
    for scan_at in (SCAN_1, SCAN_2):
        rows.append(to_row(scan_at, snap("AAA", last=3.05, ts=scan_at), BIG, None, None))
        rows.append(to_row(scan_at, snap("BBB", oi=50_000, ts=scan_at), BIG, None, None))
    return rows


class TapeTests(unittest.TestCase):
    def test_what_gets_taped(self):
        t = Thresholds()
        self.assertTrue(worth_taping(snap(), BIG, t))
        self.assertFalse(worth_taping(snap(mark=0.05), 10, t))                 # tiny and cheap
        self.assertTrue(worth_taping(snap(mark=300.0), 40, t))                 # few contracts, big premium
        self.assertFalse(worth_taping(snap(), 0, t))
        half_cutoff = max(t.min_5m_volume_increase // 4, 1) // 2
        self.assertTrue(worth_taping(snap(mark=0.05), half_cutoff, t))         # a spread's cheap leg

    def test_row_round_trip(self):
        original = snap(last=3.05)
        snapshot, delta, iv, rel, scan_at = from_row(json.loads(json.dumps(to_row(SCAN_1, original, BIG, 1.5, 3.2))))
        self.assertEqual(snapshot, original)
        self.assertEqual((delta, iv, rel, scan_at), (BIG, 1.5, 3.2, SCAN_1))

    def test_writes_append_and_old_days_are_pruned(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = tape_path(tmp, SCAN_1.date() - timedelta(days=31))
            kept = tape_path(tmp, SCAN_1.date() - timedelta(days=5))
            for path in (old, kept):
                with gzip.open(path, "wt") as f:
                    f.write("{}\n")
            writer = TapeWriter(tmp, keep_days=30)
            rows = day_rows()
            writer.write(SCAN_1, rows[:2])
            writer.write(SCAN_2, rows[2:])
            self.assertEqual(len(read_tape(tmp, SCAN_1.date())), 4)
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(kept))

    def test_missing_day_reads_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(read_tape(tmp, SCAN_1.date()), [])


class ScannerTapeTests(unittest.TestCase):
    def test_each_scan_tapes_what_moved(self):
        from app.scanner import Scanner
        with tempfile.TemporaryDirectory() as tmp:
            scanner = Scanner.__new__(Scanner)
            scanner.settings = Settings(core_universe={"AAA"})
            scanner.data = Mock(option_snapshots=Mock(return_value=[snap("AAA"), snap("AAA", strike=650, mark=0.05)]))
            deltas = {600.0: BIG, 650.0: 1}
            scanner.rolling = Mock(has_history=Mock(return_value=True),
                                   volume_delta=Mock(side_effect=lambda s, _: deltas[s.contract.strike]),
                                   iv_change=Mock(return_value=0.5))
            scanner.daily_report = Mock()
            scanner.deduper = Mock(should_send_contract=Mock(return_value=True), should_send_ticker=Mock(return_value=True))
            scanner.discord = Mock(send_group=Mock(return_value=True))
            scanner.notifiers = {"main": scanner.discord}
            scanner.alert_log = Mock()
            scanner.filtered_logged = set()
            scanner.card_budget = Mock(used=Mock(return_value=0))
            scanner.tape = TapeWriter(tmp, keep_days=30)
            scanner.now = lambda: SCAN_1
            scanner.run_once()
            rows = read_tape(tmp, SCAN_1.date())
            self.assertEqual([(r["strike"], r["volume_delta_5m"], r["iv_change"]) for r in rows], [(600.0, BIG, 0.5)])


class ReplayTests(unittest.TestCase):
    def test_replay_runs_the_live_rules_scan_by_scan(self):
        records = replay.replay_day(day_rows(), Settings())
        sent = [r for r in records if r["route"] != "filtered"]
        self.assertEqual(sorted(r["ticker"] for r in sent), ["AAA", "BBB"])     # once each: the second scan is a repeat
        self.assertEqual({r["ticker"]: r["severity"] for r in sent}, {"AAA": "EXTREME", "BBB": "HIGH"})
        self.assertTrue(all(r["sent_at"] == SCAN_1.isoformat() for r in sent))  # the scan's own clock

    def test_settings_change_the_outcome(self):
        records = replay.replay_day(day_rows(), Settings(daily_card_budget=1))
        sent = [r["ticker"] for r in records if r["route"] != "filtered"]
        held = [(r["ticker"], r["filter_reason"]) for r in records if r["route"] == "filtered"]
        self.assertEqual(sent, ["AAA"])
        self.assertEqual(held, [("BBB", "over_budget")])

    def test_replay_never_touches_live_state(self):
        with tempfile.TemporaryDirectory() as live:
            replay.replay_day(day_rows(), Settings(data_dir=live))
            self.assertEqual(os.listdir(live), [])

    def test_summary_scores_at_the_close_from_the_live_log(self):
        records = replay.replay_day(day_rows(), Settings())
        live = [{"option_symbol": records[0]["option_symbol"], "sent_at": SCAN_1.isoformat(),
                 "outcomes": {"close": {"underlying": 610.0, "option": 4.575}}}]
        text = replay.summary(replay.with_live_prices(records, live), "current")
        self.assertIn("Cards: 2", text)
        self.assertIn("EXTREME 50%", text)
        self.assertIn("HIGH 1", text)
        self.assertIn("measured 1 of 2", text)

    def test_held_back_legs_are_scored_at_the_close_by_reason(self):
        # R19.3 compares the legs a setting would hold back with the cards that stay
        def held(symbol, reason, ask, close):
            return {"sent_at": SCAN_1.isoformat(), "ticker": "AAA", "strike": 600.0, "side": "CALL", "dte": 4,
                    "option_symbol": symbol, "severity": "HIGH", "route": "filtered", "filter_reason": reason,
                    "option_ask": ask, "outcomes": {"close": {"underlying": 600.0, "option": close}}}
        records = [held("A1", "ratio_spread", 2.0, 1.0), held("A2", "ratio_spread", 2.0, 3.0),
                   held("A2", "ratio_spread", 2.0, 3.0), held("B1", "spread", 2.0, 2.2)]
        text = replay.summary(records, "variant")
        self.assertIn("Held back: ratio_spread 2 · spread 1", text)
        self.assertIn("Held back at close: ratio_spread 2 signals · win 50% · avg +0%", text)
        self.assertIn("spread 1 signals · win 100% · avg +10%", text)

    def test_no_held_back_close_line_without_prices(self):
        text = replay.summary([], "current")
        self.assertIn("Held back at close: none measured", text)

    def test_compare_prints_both_runs(self):
        text = replay.compare_text(day_rows(), [], Settings(), Settings(daily_card_budget=1), {"UOA_DAILY_CARD_BUDGET": "1"})
        self.assertIn("current", text)
        self.assertIn("UOA_DAILY_CARD_BUDGET=1", text)
        self.assertIn("Cards: 2", text)
        self.assertIn("Cards: 1", text)
        self.assertIn("over_budget 1", text)


class ReplayCliTests(unittest.TestCase):
    def run_cli(self, args, data_dir):
        out = io.StringIO()
        with patch.dict("os.environ", {"DATA_DIR": data_dir}), redirect_stdout(out):
            code = replay.main(args)
        return code, out.getvalue()

    def test_missing_tape_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = self.run_cli(["2026-12-14"], tmp)
        self.assertEqual(code, 1)
        self.assertIn("no tape", out)

    def test_set_and_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            TapeWriter(os.path.join(tmp, "tape"), keep_days=30).write(SCAN_1, day_rows())
            code, out = self.run_cli(["2026-12-14", "--set", "UOA_DAILY_CARD_BUDGET=1", "--compare"], tmp)
        self.assertEqual(code, 0)
        self.assertIn("Cards: 2", out)
        self.assertIn("Cards: 1", out)

    def test_bad_set_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out = self.run_cli(["2026-12-14", "--set", "NOEQUALS"], tmp)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
