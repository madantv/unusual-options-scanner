"""Catalyst tags (R10): flag alerts whose contract expires after the company's next earnings.

The earnings calendar comes from Nasdaq's public calendar (no API key), one request per weekday
for the next `horizon_days`, refreshed once a day and cached in data/<mode>/earnings_calendar.json:
    {"fetched": "2026-12-11", "events": {"ORCL": {"date": "2026-12-14", "time": "after"}}}
Days that fail to load keep the events cached for them, so a flaky request never drops a known date.
"""
import json
import logging
import os
import time
from datetime import date, timedelta

LOG = logging.getLogger(__name__)

NASDAQ_URL = "https://api.nasdaq.com/api/calendar/earnings"
REQUEST_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
REQUEST_PAUSE_SECONDS = 0.3
# Nasdaq's "time" values, shortened for the card.
TIMES = {"time-pre-market": "before open", "time-after-hours": "after close"}


def nasdaq_earnings(day: date) -> dict[str, str]:
    """Symbol -> report time ("before open", "after close" or "") for one day. Raises on failure."""
    import requests

    resp = requests.get(NASDAQ_URL, params={"date": day.isoformat()}, headers=REQUEST_HEADERS, timeout=15)
    resp.raise_for_status()
    rows = ((resp.json() or {}).get("data") or {}).get("rows") or []
    return {row["symbol"].upper(): TIMES.get(row.get("time", ""), "") for row in rows if row.get("symbol")}


def weekdays(start: date, count: int) -> list[date]:
    return [start + timedelta(days=offset) for offset in range(count) if (start + timedelta(days=offset)).weekday() < 5]


class EarningsCalendar:
    def __init__(self, path: str, universe: list[str], horizon_days: int = 45, fetch_day=nasdaq_earnings):
        self.path = path
        self.universe = {symbol.upper() for symbol in universe}
        self.horizon_days = horizon_days
        self.fetch_day = fetch_day
        self.fetched, self.events = "", {}
        self.load()

    def load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path) as f:
                data = json.load(f)
            self.fetched, self.events = data.get("fetched", ""), data.get("events", {})
        except (OSError, json.JSONDecodeError, AttributeError) as exc:
            LOG.warning("earnings calendar unreadable, will refetch: %s", exc)

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = f"{self.path}.tmp"
        with open(tmp, "w") as f:
            json.dump({"fetched": self.fetched, "events": self.events}, f)
        os.replace(tmp, self.path)

    def is_stale(self, today: date) -> bool:
        return self.fetched != today.isoformat()

    def refresh(self, today: date) -> int:
        """Reload the next `horizon_days` of earnings for the universe. Returns days that failed."""
        found, failed = {}, set()
        for day in weekdays(today, self.horizon_days):
            try:
                reports = self.fetch_day(day)
            except Exception as exc:
                LOG.warning("earnings calendar fetch failed for %s: %s", day, exc)
                failed.add(day.isoformat())
                continue
            for symbol, when in reports.items():
                if symbol in self.universe and symbol not in found:
                    found[symbol] = {"date": day.isoformat(), "time": when}
            time.sleep(REQUEST_PAUSE_SECONDS)
        kept = {s: e for s, e in self.events.items() if e["date"] in failed and s not in found}
        # One assignment each, so the scan loop reading on another thread sees old or new, never partial.
        self.events = {**kept, **found}
        self.fetched = today.isoformat()
        self.save()
        LOG.info("earnings calendar refreshed: %d symbols, %d failed days", len(self.events), len(failed))
        return len(failed)

    def next_earnings(self, symbol: str, today: date) -> tuple[date, str] | None:
        event = self.events.get(symbol.upper())
        if not event:
            return None
        day = date.fromisoformat(event["date"])
        return (day, event.get("time", "")) if day >= today else None


def catalyst_tag(calendar: EarningsCalendar | None, symbol: str, expiration: date, today: date) -> str | None:
    """'📅 earnings in 3d (after close)' when the next earnings fall on or before expiry."""
    upcoming = calendar.next_earnings(symbol, today) if calendar else None
    if upcoming is None or upcoming[0] > expiration:
        return None
    day, when = upcoming
    days = (day - today).days
    timing = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days}d"
    return f"📅 earnings {timing}" + (f" ({when})" if when else "")
