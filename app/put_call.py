"""Put/call ratio shift (R11): flag a ticker whose put/call volume ratio today is far from its normal.

History is the per-day call and put volume the R6 baseline already stores. The comparison uses the
log of the ratio, because put/call ratios are skewed (0.5 and 2.0 are equally far from 1.0), and
measures today's ratio in standard deviations from the ticker's recent complete days.

Today's ratio is intraday and the history is full days. Calls and puts follow the same shape through
the session, so their ratio is comparable at any time after EARLIEST_RATIO_TIME.

A ticker gets at most one card per direction per day; the sent set is saved so a restart doesn't
repeat a card:  {"date": "2026-12-11", "sent": ["NVDA:put-heavy"]}
"""
import json
import logging
import math
import os
from dataclasses import dataclass
from datetime import datetime, time
from statistics import mean, pstdev

from .volume_baseline import COMPLETE_DAY_AS_OF, EARLIEST_RATIO_TIME, HISTORY_DAYS, VolumeBaseline, baseline_key

LOG = logging.getLogger(__name__)

MIN_HISTORY_DAYS = 10
# Floor on the spread of daily log ratios, so a ticker with unusually steady history can't turn a
# small change into a huge z-score. 0.1 in log terms is about a 10% change in the ratio.
MIN_LOG_STDEV = 0.1
PUT_HEAVY, CALL_HEAVY = "put-heavy", "call-heavy"


@dataclass(frozen=True)
class PutCallShift:
    symbol: str
    calls: int
    puts: int
    ratio: float
    normal_ratio: float  # geometric mean of the history's daily ratios
    z_score: float
    history_days: int

    @property
    def direction(self) -> str:
        return PUT_HEAVY if self.z_score > 0 else CALL_HEAVY


def complete_volume(entry: dict | None) -> int | None:
    if not entry or time.fromisoformat(entry["as_of"]) < COMPLETE_DAY_AS_OF:
        return None
    return entry["volume"]


def daily_log_ratios(baseline: VolumeBaseline, symbol: str, today: str) -> list[float]:
    """log(put/call) for the most recent complete days with both sides traded, oldest first."""
    calls = baseline.history.get(baseline_key(symbol, "CALL"), {})
    puts = baseline.history.get(baseline_key(symbol, "PUT"), {})
    ratios = []
    for day in sorted(set(calls) & set(puts)):
        call_volume, put_volume = complete_volume(calls[day]), complete_volume(puts[day])
        if day < today and call_volume and put_volume:
            ratios.append(math.log(put_volume / call_volume))
    return ratios[-HISTORY_DAYS:]


def put_call_shift(baseline: VolumeBaseline, symbol: str, calls: int | None, puts: int | None, now: datetime,
                   min_volume: int) -> PutCallShift | None:
    """Today's put/call ratio against the ticker's history, or None while there's too little history,
    too little volume on either side, or too little of the session gone."""
    if now.time() < EARLIEST_RATIO_TIME or not calls or not puts or min(calls, puts) < min_volume:
        return None
    history = daily_log_ratios(baseline, symbol, now.date().isoformat())
    if len(history) < MIN_HISTORY_DAYS:
        return None
    centre, spread = mean(history), max(pstdev(history), MIN_LOG_STDEV)
    return PutCallShift(symbol, calls, puts, puts / calls, math.exp(centre),
                        (math.log(puts / calls) - centre) / spread, len(history))


class ShiftAlerts:
    """Which ticker/direction pairs already got a card today."""

    def __init__(self, path: str):
        self.path = path
        self.date, self.sent = "", set()
        if os.path.exists(path):
            try:
                with open(path) as f:
                    data = json.load(f)
                self.date, self.sent = data.get("date", ""), set(data.get("sent", []))
            except (OSError, json.JSONDecodeError, AttributeError) as exc:
                LOG.warning("put/call state unreadable, starting fresh: %s", exc)

    def is_new(self, shift: PutCallShift, today: str) -> bool:
        return self.date != today or f"{shift.symbol}:{shift.direction}" not in self.sent

    def mark(self, shift: PutCallShift, today: str) -> None:
        sent = self.sent if self.date == today else set()
        self.date, self.sent = today, sent | {f"{shift.symbol}:{shift.direction}"}
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w") as f:
            json.dump({"date": self.date, "sent": sorted(self.sent)}, f)


def payload(shift: PutCallShift, now: datetime) -> dict:
    heavy_puts = shift.direction == PUT_HEAVY
    return {
        "username": "Unusual Options Scanner",
        "embeds": [{
            "title": f"{'🔴' if heavy_puts else '🟢'} {shift.symbol} PUT/CALL SHIFT · {shift.direction.upper()}",
            "description": (f"Put/call volume ratio **{shift.ratio:.2f}** vs a normal **{shift.normal_ratio:.2f}** "
                            f"({shift.z_score:+.1f}σ over {shift.history_days} days)"),
            "color": 0xE74C3C if heavy_puts else 0x2ECC71,
            "fields": [
                {"name": "Calls today", "value": f"{shift.calls:,}", "inline": True},
                {"name": "Puts today", "value": f"{shift.puts:,}", "inline": True},
                {"name": "As of", "value": f"{now:%H:%M} ET", "inline": True},
            ],
            "footer": {"text": "Whole-chain volume, not trade direction. Market data only. Not a trade recommendation."},
        }],
    }
