"""Volume against its own normal (R6): is a ticker's option volume high for *that* ticker?

Each scan records every ticker's total option volume per side (summed over the whole fetched chain,
before the near-spot filter) as the day's running maximum. `rel_volume` compares today's volume so
far with the average complete day, scaled by how much of a normal day's volume has usually traded
by now.

File shape: {"NVDA:CALL": {"2026-12-11": {"volume": 123456, "as_of": "15:52:10"}}}
"""
import json
import logging
import os
from datetime import datetime, time

LOG = logging.getLogger(__name__)

# Assumed cumulative share of a day's option volume traded by each ET time. Volume is heaviest at
# the open and into the close, so linear scaling would overstate morning ratios.
CUMULATIVE_SESSION_VOLUME = (
    (time(9, 30), 0.0),
    (time(10, 30), 0.27),
    (time(11, 30), 0.42),
    (time(12, 30), 0.53),
    (time(13, 30), 0.63),
    (time(14, 30), 0.74),
    (time(15, 30), 0.86),
    (time(16, 0), 1.0),
)
EARLIEST_RATIO_TIME = time(10, 0)  # before this, too little has traded for a stable ratio
COMPLETE_DAY_AS_OF = time(15, 50)  # a day counts toward the average only if seen this late
HISTORY_DAYS = 20
MIN_HISTORY_DAYS = 5


def baseline_key(symbol: str, side: str) -> str:
    return f"{symbol}:{side}"


def seconds(t: time) -> int:
    return t.hour * 3600 + t.minute * 60 + t.second


def session_fraction(now: time) -> float:
    """Share of a normal day's option volume usually traded by `now` (0 before the open, 1 after)."""
    if now <= CUMULATIVE_SESSION_VOLUME[0][0]:
        return 0.0
    for (start, start_share), (end, end_share) in zip(CUMULATIVE_SESSION_VOLUME, CUMULATIVE_SESSION_VOLUME[1:]):
        if now <= end:
            progress = (seconds(now) - seconds(start)) / (seconds(end) - seconds(start))
            return start_share + progress * (end_share - start_share)
    return 1.0


class VolumeBaseline:
    def __init__(self, path: str):
        self.path = path
        self.history: dict[str, dict[str, dict]] = {}
        self.load()

    def load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path) as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError("expected a JSON object")
            self.history = raw
        except (OSError, ValueError) as exc:
            LOG.warning("volume history unreadable (%s); starting empty", exc)
            self.history = {}

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = f"{self.path}.tmp"
        with open(tmp, "w") as f:
            json.dump(self.history, f)
        os.replace(tmp, self.path)

    def record(self, totals: dict[str, int], now: datetime) -> None:
        """Keep each key's highest total today. Keys missing this scan (a failed chain fetch) or
        reporting zero are skipped, so they can't overwrite a real total."""
        day, as_of = now.date().isoformat(), now.time().replace(microsecond=0).isoformat()
        for key, volume in totals.items():
            if volume <= 0:
                continue
            days = self.history.setdefault(key, {})
            previous = days.get(day, {}).get("volume", 0)
            days[day] = {"volume": max(previous, volume), "as_of": as_of}
            for old in sorted(days)[:-(HISTORY_DAYS + 1)]:
                del days[old]

    def normal_daily_volume(self, key: str, today: str) -> float | None:
        complete = [
            entry["volume"] for day, entry in sorted(self.history.get(key, {}).items())
            if day < today and time.fromisoformat(entry["as_of"]) >= COMPLETE_DAY_AS_OF
        ][-HISTORY_DAYS:]
        if len(complete) < MIN_HISTORY_DAYS:
            return None
        return sum(complete) / len(complete)

    def rel_volume(self, key: str, volume_today: int | None, now: datetime) -> float | None:
        """Today's volume so far as a multiple of a normal day's volume by this time, or None while
        there's too little history or too little of the day has passed."""
        if not volume_today or now.time() < EARLIEST_RATIO_TIME:
            return None
        normal = self.normal_daily_volume(key, now.date().isoformat())
        expected = None if normal is None else normal * session_fraction(now.time())
        if not expected:
            return None
        return volume_today / expected
