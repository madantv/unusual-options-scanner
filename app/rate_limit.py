import threading
import time

MAX_RETRY_AFTER_SECONDS = 30.0


class RequestPacer:
    """Spaces calls at least `min_interval` seconds apart, across threads."""

    def __init__(self, min_interval: float, clock=time.monotonic, sleep=time.sleep):
        self.min_interval = max(0.0, min_interval)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            delay = self._next_allowed - now
            if delay > 0:
                self._sleep(delay)
                now += delay
            self._next_allowed = now + self.min_interval


def retry_after_seconds(retry_after_header: str | None, attempt: int) -> float:
    """Seconds to wait after a 429: the server's Retry-After if numeric, else exponential backoff."""
    try:
        seconds = float(retry_after_header) if retry_after_header else None
    except ValueError:
        seconds = None
    if seconds is None or seconds < 0:
        seconds = float(2 ** attempt)
    return min(seconds, MAX_RETRY_AFTER_SECONDS)
