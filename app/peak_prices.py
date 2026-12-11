"""Peak option price after each alert, for the scorecard's P&L.

For every signal of the day, the highest price the option reached after the alert, up to that
day's close: the highest traded price in Schwab's 1-minute candles that start after the alert
minute, or the closing mark if that was higher (or if nothing traded). Saved on the alert-log
record as:
    "peak": {"option": 47.5, "at": "2026-12-11T15:42:00-05:00", "source": "trades" | "close mark"}

Candles start after the alert's own minute, so a price from earlier in that minute is never counted.
This is a best-case exit: it assumes selling at the day's top, which no one can time exactly.

Usage: python -m app.peak_prices [YYYY-MM-DD]   (backfill a day's peaks)
"""
import logging
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .outcomes import AlertLog
from .performance_report import exit_price

LOG = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")
SECONDS_PER_MINUTE = 60


def first_full_minute_after(sent_at: datetime) -> float:
    """Epoch seconds of the first candle that starts after the alert's minute."""
    stamp = sent_at.timestamp()
    return stamp - stamp % SECONDS_PER_MINUTE + SECONDS_PER_MINUTE


def peak_after(candles: list[dict], sent_at: datetime) -> tuple[float, datetime] | None:
    """Highest candle high after the alert minute, on the alert's day, with the candle's start time."""
    start, day = first_full_minute_after(sent_at), sent_at.astimezone(ET).date()
    best = None
    for candle in candles:
        stamp = candle.get("datetime", 0) / 1000
        high = candle.get("high") or 0
        if stamp < start or high <= 0 or datetime.fromtimestamp(stamp, ET).date() != day:
            continue
        if best is None or high > best[0]:
            best = (high, datetime.fromtimestamp(stamp, ET))
    return best


def peak_of(record: dict, candles: list[dict]) -> dict | None:
    """The record's peak: traded high after the alert or the closing mark, whichever is higher."""
    traded = peak_after(candles, datetime.fromisoformat(record["sent_at"]))
    close = exit_price(record, "close")
    options = []
    if traded:
        options.append({"option": traded[0], "at": traded[1].isoformat(), "source": "trades"})
    if close:
        options.append({"option": close, "at": None, "source": "close mark"})
    return max(options, key=lambda peak: peak["option"]) if options else None


class PeakFiller:
    def __init__(self, log: AlertLog, fetch_candles):
        """`fetch_candles(option_symbol, day)` returns that day's 1-minute candles."""
        self.log = log
        self.fetch_candles = fetch_candles

    def fill(self, day: date) -> int:
        """Add `peak` to the day's records that lack one: one candle request per contract.
        Returns records filled. A contract whose request fails is left for the next run."""
        records = self.log.load()
        todo = [r for r in records
                if "peak" not in r and datetime.fromisoformat(r["sent_at"]).astimezone(ET).date() == day]
        candles: dict[str, list[dict]] = {}
        for symbol in sorted({r["option_symbol"] for r in todo}):
            try:
                candles[symbol] = self.fetch_candles(symbol, day)
            except Exception as exc:
                LOG.warning("peak price history failed for %s: %s", symbol, exc)
        peaks = {}
        for record in todo:
            if record["option_symbol"] in candles:
                peak = peak_of(record, candles[record["option_symbol"]])
                if peak:
                    peaks[record["id"]] = peak
        if peaks:
            self.log.rewrite([{**r, "peak": peaks[r["id"]]} if r["id"] in peaks else r for r in records])
        LOG.info("peak prices filled: %d of %d signals for %s", len(peaks), len(todo), day)
        return len(peaks)


def main() -> None:
    from .config import load_settings
    from .schwab import SchwabClient

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    day = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date.today()
    settings = load_settings()
    log = AlertLog(os.path.join(settings.data_dir, "alert_log.jsonl"))
    print(PeakFiller(log, SchwabClient(settings).option_candles).fill(day), "signals filled")


if __name__ == "__main__":
    main()
