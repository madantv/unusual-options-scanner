"""Alert outcome tracking (R1): log sent alerts, then record prices at fixed horizons."""
import json
import logging
import os
from datetime import datetime, time, timedelta

from . import goldbach
from .config import ticker_group
from .models import Alert

LOG = logging.getLogger(__name__)

MARKET_CLOSE = time(16, 0)
# Capture a horizon only this soon after its target time; later readings would not be that horizon's price.
MAX_FILL_LATENESS = timedelta(minutes=20)
# Short horizons get a tighter window: live fills ran at most ~4 minutes late (Dec 11).
SHORT_FILL_LATENESS = timedelta(minutes=5)
# 15m and 30m (R20.1): 0DTE signals mostly peak within the hour and fade by the close.
HORIZONS = ("15m", "30m", "1h", "close", "1d", "5d")
FILL_LATENESS = {"15m": SHORT_FILL_LATENESS, "30m": SHORT_FILL_LATENESS}
MISSED = "missed"
# Route recorded for signals the false-signal filters held back instead of sending.
FILTERED_ROUTE = "filtered"
# Schwab quotes cash indexes under a $ prefix.
INDEX_QUOTE_SYMBOLS = {"SPX": "$SPX", "NDX": "$NDX", "VIX": "$VIX", "XSP": "$XSP"}


def alert_record(alert: Alert, route: str, sent_at: datetime) -> dict:
    snap = alert.snapshot
    contract = snap.contract
    return {
        "id": f"{contract.option_symbol}@{sent_at.isoformat()}",
        "sent_at": sent_at.isoformat(),
        "route": route,
        "ticker": contract.symbol,
        "group": ticker_group(contract.symbol),
        "option_symbol": contract.option_symbol,
        "side": contract.side.value,
        "strike": contract.strike,
        "expiration": contract.expiration.isoformat(),
        "dte": contract.dte,
        "severity": alert.severity.value,
        "alert_type": alert.alert_type,
        "long_dated_whale": alert.long_dated_whale,
        "trade_side": alert.trade_side.value,
        "filter_reason": alert.filter_reason,
        "estimated_premium": alert.estimated_premium,
        "volume": snap.volume,
        "open_interest": snap.open_interest,
        "cluster_size": len(alert.members),
        "rel_volume": alert.rel_volume,
        "implied_vol": snap.implied_vol,
        "iv_change": alert.iv_change,
        "catalyst": alert.catalyst,
        "cluster_strikes": sorted(member.snapshot.contract.strike for member in alert.members),
        "volume_delta_5m": alert.volume_delta_5m,
        "vol_oi": snap.vol_oi,
        "underlying_price": snap.underlying_price,
        "option_mark": snap.mark,
        "option_bid": snap.bid,
        "option_ask": snap.ask,
        **goldbach.log_fields(snap),
        "outcomes": {},
    }


def add_weekdays(day: datetime, count: int) -> datetime:
    """Move forward `count` weekdays. Exchange holidays are not modelled."""
    current = day
    remaining = count
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def horizon_targets(sent_at: datetime) -> dict[str, datetime]:
    close = sent_at.replace(hour=MARKET_CLOSE.hour, minute=MARKET_CLOSE.minute, second=0, microsecond=0)
    return {
        "15m": min(sent_at + timedelta(minutes=15), close),
        "30m": min(sent_at + timedelta(minutes=30), close),
        "1h": min(sent_at + timedelta(hours=1), close),
        "close": close,
        "1d": add_weekdays(close, 1),
        "5d": add_weekdays(close, 5),
    }


def due_horizons(record: dict, now: datetime) -> tuple[list[str], list[str]]:
    """Return (horizons to fill now, horizons whose window has passed unfilled)."""
    targets = horizon_targets(datetime.fromisoformat(record["sent_at"]))
    filled = record.get("outcomes", {})
    due, missed = [], []
    for horizon in HORIZONS:
        if horizon in filled or now < targets[horizon]:
            continue
        if now - targets[horizon] <= FILL_LATENESS.get(horizon, MAX_FILL_LATENESS):
            due.append(horizon)
        else:
            missed.append(horizon)
    return due, missed


def quote_symbol(ticker: str) -> str:
    return INDEX_QUOTE_SYMBOLS.get(ticker, ticker)


class AlertLog:
    """Append-only JSONL of sent alerts; outcome updates rewrite the file atomically."""

    def __init__(self, path: str):
        self.path = path

    def append(self, records: list[dict]) -> None:
        if not records:
            return
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "a") as f:
            for record in records:
                f.write(json.dumps(record) + "\n")

    def load(self) -> list[dict]:
        if not os.path.exists(self.path):
            return []
        records = []
        with open(self.path) as f:
            for line_no, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    LOG.warning("skipping unreadable alert log line %d in %s", line_no, self.path)
        return records

    def rewrite(self, records: list[dict]) -> None:
        tmp = f"{self.path}.tmp"
        with open(tmp, "w") as f:
            for record in records:
                f.write(json.dumps(record) + "\n")
        os.replace(tmp, self.path)


def with_outcomes(record: dict, now: datetime, prices: dict[str, float], due: list[str], missed: list[str]) -> dict:
    """Return a copy of `record` with this check's horizons filled or marked missed."""
    outcomes = dict(record.get("outcomes", {}))
    underlying = prices.get(quote_symbol(record["ticker"]))
    option = prices.get(record["option_symbol"])
    for horizon in due:
        if underlying is None:
            continue  # retry next check while the window is still open
        outcomes[horizon] = {"at": now.isoformat(), "underlying": underlying, "option": option}
    for horizon in missed:
        outcomes[horizon] = MISSED
    return {**record, "outcomes": outcomes}


def option_quotable(record: dict, now: datetime) -> bool:
    """Expired contracts have no quote, so only ask for options on or before expiry."""
    return now.date().isoformat() <= record["expiration"]


class OutcomeTracker:
    """Underlying prices come from `quote_prices` (last trade); option prices from `quote_marks`,
    matching the mark recorded at alert time. Separate requests keep one bad option symbol from
    costing the underlying readings."""

    def __init__(self, log: AlertLog, quote_prices, quote_marks):
        self.log = log
        self.quote_prices = quote_prices
        self.quote_marks = quote_marks

    def update(self, now: datetime) -> int:
        """Fill every due horizon with one batched quote request. Returns horizons filled."""
        records = self.log.load()
        plans = [(record, *due_horizons(record, now)) for record in records]
        if not any(due or missed for _, due, missed in plans):
            return 0
        underlyings = sorted({quote_symbol(record["ticker"]) for record, due, _ in plans if due})
        options = sorted({record["option_symbol"] for record, due, _ in plans if due and option_quotable(record, now)})
        try:
            prices = self.quote_prices(underlyings) if underlyings else {}
        except Exception as exc:
            LOG.warning("outcome quote request failed for %d symbols: %s", len(underlyings), exc)
            return 0
        try:
            prices = {**prices, **(self.quote_marks(options) if options else {})}
        except Exception as exc:
            LOG.warning("outcome option mark request failed for %d symbols: %s", len(options), exc)
        symbols = underlyings + options
        updated = [with_outcomes(record, now, prices, due, missed) for record, due, missed in plans]
        self.log.rewrite(updated)
        filled = sum(
            1 for before, after in zip(records, updated)
            for horizon, value in after["outcomes"].items()
            if value != MISSED and horizon not in before.get("outcomes", {})
        )
        LOG.info("alert outcomes updated filled=%d symbols=%d", filled, len(symbols))
        return filled
