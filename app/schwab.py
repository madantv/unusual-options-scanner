import logging
import math
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from helix_schwab_auth import HelixReaderClient, SchwabAuthError
from helix_schwab_auth.broker import BrokerError

from .config import Settings
from .models import OptionContract, OptionSide, OptionSnapshot
from .rate_limit import RequestPacer, retry_after_seconds
from .volume_baseline import baseline_key

# IV readings at or above this (percentage points) are placeholders, not real values.
MAX_IMPLIED_VOL = 1000
LOG = logging.getLogger(__name__)
BASE_URL = "https://api.schwabapi.com/marketdata/v1"
# Schwab market data allows about 120 requests per minute; 0.5s spacing stays at that ceiling.
MIN_REQUEST_INTERVAL = float(os.getenv("SCHWAB_MIN_REQUEST_INTERVAL", "0.5") or 0.5)
MAX_RATE_LIMIT_RETRIES = 3
QUOTE_BATCH_SIZE = 200
# Read a fresh token on every request so a 401 retry sees the broker's newest one (~2 loopback calls/s).
TOKEN_CACHE_SECONDS = 0
AUTH_HELP = ("Schwab token unavailable from the shared helix-schwab-auth broker. Check `schwab-auth broker-check "
             "--credentials $HELIX_AUTH_CREDENTIALS_FILE`; if it needs attention, run `schwab-auth broker-login`")
TOKEN_ERRORS = (SchwabAuthError, BrokerError, OSError, ValueError)


class SchwabClient:
    """Minimal read-only Schwab market-data client. Tokens come from the shared helix-schwab-auth
    owner; this client never refreshes or exchanges OAuth codes itself."""

    def __init__(self, settings: Settings, token_reader=None):
        self.settings = settings
        # ticker:side -> volume over the whole fetched chain in the latest option_snapshots call (R6)
        self.chain_volumes: dict[str, int] = {}
        self.pacer = RequestPacer(MIN_REQUEST_INTERVAL)
        self._token_reader = token_reader

    def option_snapshots(self, symbols: list[str]) -> list[OptionSnapshot]:
        prices = self.quote_prices([symbol for symbol in symbols if symbol != "SPX"])
        out: list[OptionSnapshot] = []
        self.chain_volumes = {}
        for symbol in symbols:
            try:
                out.extend(self.option_snapshots_for_symbol(symbol, prices.get(symbol)))
            except Exception as exc:
                LOG.warning("Schwab chain failed for %s: %s", symbol, exc)
        return out

    def option_snapshots_for_symbol(self, symbol: str, underlying: float | None = None) -> list[OptionSnapshot]:
        api_symbol = "$SPX" if symbol == "SPX" else symbol
        if symbol == "SPX":
            underlying = None
        elif underlying is None:
            underlying = self.quote_price(api_symbol)
        if symbol != "SPX" and not underlying:
            return []
        now = datetime.now(ZoneInfo(self.settings.timezone))
        params = {
            "symbol": api_symbol,
            "contractType": "ALL",
            "strategy": "SINGLE",
            "includeUnderlyingQuote": "true",
            "strikeCount": 40,
            "fromDate": now.date().isoformat(),
            "toDate": (now.date() + timedelta(days=self.settings.max_dte)).isoformat(),
        }
        data = self.get("/chains", params)
        if symbol == "SPX" and data.get("isDelayed") is True:
            return []
        chain_underlying = extract_underlying_price(data) or underlying
        if not chain_underlying and symbol == "SPX":
            chain_underlying = self.quote_price(api_symbol)
        if not chain_underlying:
            return []
        snaps = []
        prev_close = num((data.get("underlying") or {}).get("close"))
        for side, key in ((OptionSide.CALL, "callExpDateMap"), (OptionSide.PUT, "putExpDateMap")):
            snaps.extend(self._parse_side(symbol, data.get(key, {}), side, chain_underlying, now, prev_close))
        self.record_chain_volumes(snaps)
        return self._filter_near_spot(snaps, chain_underlying)

    def record_chain_volumes(self, snaps: list[OptionSnapshot]) -> None:
        """Total volume per ticker root and side over the whole fetched chain, before the near-spot
        filter (whose strike band moves with the stock), for the R6 volume baseline."""
        for snap in snaps:
            key = baseline_key(snap.contract.symbol, snap.contract.side.value)
            self.chain_volumes[key] = self.chain_volumes.get(key, 0) + snap.volume

    def quote_price(self, symbol: str) -> float | None:
        return quote_last_price(self.get("/quotes", {"symbols": symbol}), symbol)

    def quote_marks(self, symbols: list[str]) -> dict[str, float]:
        """Mark (bid/ask midpoint) prices, for options whose last trade may be hours old."""
        return self.quote_prices(symbols, quote_mark)

    def option_candles(self, option_symbol: str, day) -> list[dict]:
        """1-minute candles for one option on `day` (Eastern), oldest first."""
        from datetime import datetime, time as clock
        from zoneinfo import ZoneInfo

        eastern = ZoneInfo("America/New_York")
        start = datetime.combine(day, clock(0, 0), eastern)
        end = datetime.combine(day, clock(23, 59), eastern)
        data = self.get("/pricehistory", {"symbol": option_symbol, "periodType": "day", "frequencyType": "minute",
                                          "frequency": 1, "startDate": int(start.timestamp() * 1000),
                                          "endDate": int(end.timestamp() * 1000)})
        return data.get("candles", [])

    def quote_open_interest(self, symbols: list[str]) -> dict[str, int]:
        """Current open interest for option symbols (R8)."""
        return self.quote_prices(symbols, quote_open_interest)

    def quote_prices(self, symbols: list[str], extract=None) -> dict[str, float]:
        """One /quotes request per batch instead of one per symbol; failed batches fall back per symbol."""
        extract = extract or quote_last_price
        prices: dict[str, float] = {}
        for start in range(0, len(symbols), QUOTE_BATCH_SIZE):
            batch = symbols[start:start + QUOTE_BATCH_SIZE]
            try:
                data = self.get("/quotes", {"symbols": ",".join(batch)})
            except Exception as exc:
                LOG.warning("Schwab batch quote failed for %d symbols: %s", len(batch), exc)
                continue
            for symbol in batch:
                price = extract(data, symbol)
                if price:
                    prices[symbol] = price
        return prices

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        retried_unauthorized = False
        rate_limit_retries = 0
        while True:
            self.pacer.wait()
            access_token = self.access_token()
            resp = requests.get(
                f"{BASE_URL}{endpoint}",
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                params=params or {},
                timeout=15,
            )
            if resp.status_code == 401:
                if retried_unauthorized:
                    raise RuntimeError(f"Schwab rejected the shared token for {endpoint}. {AUTH_HELP}")
                # The owner may have rotated the token mid-request; retry once with a fresh read.
                retried_unauthorized = True
                continue
            if resp.status_code == 429 and rate_limit_retries < MAX_RATE_LIMIT_RETRIES:
                rate_limit_retries += 1
                delay = retry_after_seconds(resp.headers.get("Retry-After"), rate_limit_retries)
                LOG.info("Schwab rate limited %s; retry %d in %.1fs", endpoint, rate_limit_retries, delay)
                time.sleep(delay)
                continue
            resp.raise_for_status()
            return resp.json()

    def access_token(self) -> str:
        try:
            return self.token_reader().access_token()
        except TOKEN_ERRORS as exc:
            raise RuntimeError(f"{AUTH_HELP} ({type(exc).__name__}: {exc})") from exc

    def token_reader(self) -> HelixReaderClient:
        """Created on first use, so tests and offline tools can build a client without broker credentials.
        Reads HELIX_AUTH_CREDENTIALS_FILE (broker mode) or falls back to the shared tokens.db."""
        if self._token_reader is None:
            self._token_reader = HelixReaderClient(snapshot_ttl_sec=TOKEN_CACHE_SECONDS)
        return self._token_reader

    def _parse_side(self, symbol: str, exp_map: dict, side: OptionSide, underlying: float, now: datetime,
                    prev_close: float | None = None) -> list[OptionSnapshot]:
        out = []
        for exp_key, strikes in exp_map.items():
            expiration = parse_expiration(exp_key)
            if not expiration:
                continue
            dte = max((expiration - now.date()).days, 0)
            for strike_text, contracts in strikes.items():
                strike = num(strike_text)
                if strike is None:
                    continue
                for raw in contracts:
                    if symbol == "SPX" and str(raw.get("symbol", "")).split()[0:1] != ["SPXW"]:
                        continue
                    bid = num(raw.get("bid"))
                    ask = num(raw.get("ask"))
                    mark = num(raw.get("mark")) or midpoint(bid, ask) or num(raw.get("last")) or 0
                    contract = OptionContract(
                        symbol=symbol,
                        option_symbol=raw.get("symbol") or f"{symbol}_{expiration}_{strike}_{side.value}",
                        expiration=expiration,
                        strike=strike,
                        side=side,
                        dte=dte,
                    )
                    out.append(OptionSnapshot(
                        contract=contract,
                        volume=int(raw.get("totalVolume") or raw.get("volume") or 0),
                        open_interest=int(raw.get("openInterest") or 0),
                        mark=mark,
                        underlying_price=underlying,
                        timestamp=now,
                        bid=bid,
                        ask=ask,
                        delta=num(raw.get("delta")),
                        gamma=num(raw.get("gamma")),
                        quote_time=option_time(raw.get("quoteTimeInLong"), self.settings.timezone),
                        last_trade_time=option_time(raw.get("tradeTimeInLong"), self.settings.timezone),
                        last_trade_price=num(raw.get("last")),
                        underlying_prev_close=prev_close,
                        implied_vol=implied_vol(raw.get("volatility")),
                    ))
        return out

    def _filter_near_spot(self, snapshots: list[OptionSnapshot], underlying: float) -> list[OptionSnapshot]:
        lower = underlying * (1 - self.settings.strike_range_pct)
        upper = underlying * (1 + self.settings.strike_range_pct)
        kept = []
        for snap in snapshots:
            if snap.contract.dte > self.settings.max_dte:
                continue
            thresholds = self.settings.thresholds_for(snap.contract.symbol)
            premium = max(snap.mark or 0, 0) * snap.volume * 100
            exceptional = snap.volume >= thresholds.min_volume * 4
            whale_flow = premium >= thresholds.long_dte_min_premium
            long_dated_whale = (
                thresholds.long_dte_whale_min_days <= snap.contract.dte <= thresholds.long_dte_whale_max_days
                and premium >= thresholds.long_dte_whale_min_premium
            )
            if lower <= snap.contract.strike <= upper or exceptional or whale_flow or long_dated_whale:
                kept.append(snap)
        return kept


def quote_last_price(data: dict, symbol: str) -> float | None:
    quote = data.get(symbol, {}).get("quote", {})
    return num(quote.get("lastPrice") or quote.get("mark") or quote.get("closePrice"))


def implied_vol(value) -> float | None:
    """Schwab reports IV in percentage points and uses -999 or NaN when it can't compute one."""
    iv = num(value)
    if iv is None or not math.isfinite(iv) or iv <= 0 or iv >= MAX_IMPLIED_VOL:
        return None
    return iv


def quote_open_interest(data: dict, symbol: str) -> int | None:
    value = num(data.get(symbol, {}).get("quote", {}).get("openInterest"))
    return None if value is None else int(value)


def quote_mark(data: dict, symbol: str) -> float | None:
    quote = data.get(symbol, {}).get("quote", {})
    return num(quote.get("mark")) or midpoint(num(quote.get("bidPrice")), num(quote.get("askPrice"))) or num(quote.get("lastPrice"))


def parse_expiration(exp_key: str):
    try:
        return datetime.strptime(exp_key.split(":")[0], "%Y-%m-%d").date()
    except Exception:
        return None


def num(value) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def option_time(value, timezone: str) -> datetime | None:
    try:
        if value is None or float(value) <= 0:
            return None
        return datetime.fromtimestamp(float(value) / 1000, ZoneInfo(timezone))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def midpoint(bid: float | None, ask: float | None) -> float | None:
    if bid is None or ask is None or bid <= 0 or ask <= 0:
        return None
    return (bid + ask) / 2


def extract_underlying_price(data: dict) -> float | None:
    for key in ("underlyingPrice", "lastPrice"):
        value = num(data.get(key))
        if value:
            return value
    underlying = data.get("underlying") or {}
    for key in ("last", "lastPrice", "mark", "close"):
        value = num(underlying.get(key))
        if value:
            return value
    return None
