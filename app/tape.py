"""Scan tape (R15.1): what each scan saw, so a day can be replayed under other settings.

One gzip-compressed JSON line per contract that moved, in data/<mode>/tape/YYYY-MM-DD.jsonl.gz.
Every value is already in memory during the scan, so taping adds no Schwab requests.
"""
import gzip
import json
import logging
import os
from datetime import date, datetime, timedelta

from .config import Thresholds
from .metrics import estimated_premium
from .models import OptionContract, OptionSide, OptionSnapshot

LOG = logging.getLogger(__name__)

# Keep contracts with at least this share of the evaluation cutoff (a quarter of the 5-minute
# minimum), so a spread's cheaper leg is on tape to be matched (R12.5).
TAPE_DELTA_SHARE = 0.5

SNAPSHOT_FIELDS = ("volume", "open_interest", "mark", "underlying_price", "bid", "ask", "delta", "gamma",
                   "last_trade_price", "underlying_prev_close", "implied_vol")
TIME_FIELDS = ("timestamp", "quote_time", "last_trade_time")


def worth_taping(snapshot: OptionSnapshot, volume_delta: int, thresholds: Thresholds) -> bool:
    """Whether evaluate_contract or the spread matcher could use this contract: it moved at least
    half the evaluation cutoff, or its estimated premium reaches the minimum (long-dated whales
    can qualify on few contracts)."""
    if volume_delta <= 0:
        return False
    min_delta = (thresholds.min_5m_volume_increase_0dte if snapshot.contract.dte == 0
                 else thresholds.min_5m_volume_increase)
    cutoff = max(min_delta // 4, 1)
    return (volume_delta >= cutoff * TAPE_DELTA_SHARE
            or estimated_premium(snapshot, volume_delta) >= thresholds.min_estimated_premium)


def to_row(scan_at: datetime, snapshot: OptionSnapshot, volume_delta: int, iv_change: float | None,
           rel_volume: float | None) -> dict:
    contract = snapshot.contract
    row = {"scan_at": scan_at.isoformat(), "option_symbol": contract.option_symbol, "symbol": contract.symbol,
           "expiration": contract.expiration.isoformat(), "strike": contract.strike, "side": contract.side.value,
           "dte": contract.dte}
    row.update({name: getattr(snapshot, name) for name in SNAPSHOT_FIELDS})
    row.update({name: iso(getattr(snapshot, name)) for name in TIME_FIELDS})
    row.update({"volume_delta_5m": volume_delta, "iv_change": iv_change, "rel_volume": rel_volume})
    return row


def from_row(row: dict) -> tuple[OptionSnapshot, int, float | None, float | None, datetime]:
    """(snapshot, 5-minute volume increase, IV change, relative volume, scan time)."""
    contract = OptionContract(row["symbol"], row["option_symbol"], date.fromisoformat(row["expiration"]),
                              float(row["strike"]), OptionSide(row["side"]), int(row["dte"]))
    values = {name: row.get(name) for name in SNAPSHOT_FIELDS}
    times = {name: parse_time(row.get(name)) for name in TIME_FIELDS}
    snapshot = OptionSnapshot(contract, **values, **times)
    return (snapshot, int(row["volume_delta_5m"]), row.get("iv_change"), row.get("rel_volume"),
            datetime.fromisoformat(row["scan_at"]))


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def tape_path(directory: str, day: date) -> str:
    return os.path.join(directory, f"{day.isoformat()}.jsonl.gz")


def read_tape(directory: str, day: date) -> list[dict]:
    path = tape_path(directory, day)
    if not os.path.exists(path):
        return []
    with gzip.open(path, "rt") as f:
        return [json.loads(line) for line in f if line.strip()]


class TapeWriter:
    def __init__(self, directory: str, keep_days: int):
        self.directory = directory
        self.keep_days = keep_days
        self.pruned_for: date | None = None

    def write(self, scan_at: datetime, rows: list[dict]) -> None:
        """Append one scan's rows to its day's file. Appending adds a gzip member, which readers
        see as one continuous file."""
        if self.pruned_for != scan_at.date():
            self.prune(scan_at.date())
        if not rows:
            return
        os.makedirs(self.directory, exist_ok=True)
        with gzip.open(tape_path(self.directory, scan_at.date()), "at") as f:
            f.writelines(json.dumps(row, separators=(",", ":")) + "\n" for row in rows)

    def prune(self, today: date) -> None:
        """Delete day files older than keep_days, once a day."""
        self.pruned_for = today
        if not os.path.isdir(self.directory):
            return
        oldest = today - timedelta(days=self.keep_days)
        for name in os.listdir(self.directory):
            try:
                day = date.fromisoformat(name.split(".", 1)[0])
            except ValueError:
                continue
            if day < oldest:
                os.remove(os.path.join(self.directory, name))
                LOG.info("deleted old scan tape %s", name)
