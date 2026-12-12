"""Scanner health notices for the #scanner-status channel: startup, scan errors and recovery.

Without a status webhook nothing is posted (notices never fall back to the alert feed). Each kind of
error is posted at most once per REPEAT_AFTER, so a Schwab outage that fails every scan produces one
message, then one "recovered" message when a scan succeeds again. URLs are stripped from error text
because Schwab's sign-in error embeds the authorization link.
"""
import logging
import re
from datetime import datetime, timedelta

LOG = logging.getLogger(__name__)

REPEAT_AFTER = timedelta(hours=1)
MAX_DETAIL = 300
URL = re.compile(r"https?://\S+")
GREEN, RED = 0x2ECC71, 0xE74C3C


def clean(detail: str) -> str:
    text = URL.sub("<link in terminal>", detail).strip() or "no details"
    return text if len(text) <= MAX_DETAIL else text[:MAX_DETAIL - 1] + "…"


def notice(title: str, detail: str, color: int, now: datetime) -> dict:
    return {
        "username": "Unusual Options Scanner",
        "embeds": [{"title": title, "description": detail, "color": color,
                    "footer": {"text": f"{now:%b %d %H:%M:%S} ET"}}],
    }


class StatusReporter:
    def __init__(self, notifier):
        self.notifier = notifier
        self.last_sent: dict[str, datetime] = {}  # error kind -> when it was last posted
        self.failing = False

    def send(self, payload: dict, label: str) -> bool:
        if self.notifier is None:
            return False
        return self.notifier.send_payload(payload, label)

    def started(self, mode: str, tickers: int, channels: list[str], now: datetime) -> None:
        detail = f"Mode {mode} · {tickers} tickers · channels: {', '.join(sorted(channels))}"
        self.send(notice("🟢 Scanner started", detail, GREEN, now), "status: started")

    def scan_failed(self, exc: Exception, now: datetime) -> None:
        self.failing = True
        kind = type(exc).__name__
        last = self.last_sent.get(kind)
        if last is not None and now - last < REPEAT_AFTER:
            return
        if self.send(notice(f"🔴 Scan failed · {kind}", clean(str(exc)), RED, now), "status: scan failed"):
            self.last_sent = {**self.last_sent, kind: now}

    def scan_ok(self, now: datetime) -> None:
        if not self.failing:
            return
        self.failing = False
        self.last_sent = {}
        self.send(notice("✅ Scans recovered", "The last scan completed normally.", GREEN, now), "status: recovered")
