import base64
import fcntl
import json
import logging
import math
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import requests

from .config import Settings
from .models import OptionContract, OptionSide, OptionSnapshot
from .oauth import callback_code
from .rate_limit import RequestPacer, retry_after_seconds
from .volume_baseline import baseline_key

# IV readings at or above this (percentage points) are placeholders, not real values.
MAX_IMPLIED_VOL = 1000
LOG = logging.getLogger(__name__)
AUTH_URL = "https://api.schwabapi.com/v1/oauth/authorize"
TOKEN_URL = "https://api.schwabapi.com/v1/oauth/token"
BASE_URL = "https://api.schwabapi.com/marketdata/v1"
REDIRECT_URI = os.getenv("SCHWAB_REDIRECT_URI", "https://127.0.0.1")
# Schwab market data allows about 120 requests per minute; 0.5s spacing stays at that ceiling.
MIN_REQUEST_INTERVAL = float(os.getenv("SCHWAB_MIN_REQUEST_INTERVAL", "0.5") or 0.5)
MAX_RATE_LIMIT_RETRIES = 3
QUOTE_BATCH_SIZE = 200


class SchwabClient:
    """Minimal read-only Schwab client, refactored from the existing Trading Scanner auth flow."""

    def __init__(self, settings: Settings):
        self.settings = settings
        # ticker:side -> volume over the whole fetched chain in the latest option_snapshots call (R6)
        self.chain_volumes: dict[str, int] = {}
        self.client_id = os.getenv("SCHWAB_CLIENT_ID", "")
        self.client_secret = os.getenv("SCHWAB_CLIENT_SECRET", "")
        self.seed_refresh_token = os.getenv("SCHWAB_REFRESH_TOKEN", "")
        self.seed_access_token = os.getenv("SCHWAB_ACCESS_TOKEN", "")
        self.auth_callback_url = os.getenv("SCHWAB_AUTH_CALLBACK_URL", "")
        self._thread_token_lock = threading.RLock()
        self.pacer = RequestPacer(MIN_REQUEST_INTERVAL)
        os.makedirs(settings.data_dir, exist_ok=True)
        self.token_file = os.path.join(settings.data_dir, "schwab_tokens.json")
        if self.auth_callback_url and not os.path.exists(self.token_file):
            try:
                self.exchange_callback_url(self.auth_callback_url)
            except Exception as exc:
                LOG.warning("Temporary Schwab callback variable failed: %s", exc)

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
        refreshed = False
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
            if resp.status_code == 401 and not refreshed:
                refreshed = True
                self.refresh_after_unauthorized(access_token)
                continue
            if resp.status_code == 429 and rate_limit_retries < MAX_RATE_LIMIT_RETRIES:
                rate_limit_retries += 1
                delay = retry_after_seconds(resp.headers.get("Retry-After"), rate_limit_retries)
                LOG.info("Schwab rate limited %s; retry %d in %.1fs", endpoint, rate_limit_retries, delay)
                time.sleep(delay)
                continue
            resp.raise_for_status()
            return resp.json()

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token()}", "Accept": "application/json"}

    def access_token(self) -> str:
        tokens = self.load_tokens()
        if not tokens:
            raise RuntimeError(f"Schwab auth required. Authorize at: {self.authorization_url()}")
        if expired(tokens):
            with self.token_lock():
                tokens = self.load_tokens()
                if expired(tokens):
                    tokens = self.refresh_tokens(tokens)
        token = tokens.get("access_token")
        if not token:
            raise RuntimeError(f"Schwab auth required. Authorize at: {self.authorization_url()}")
        return token

    def authorization_url(self) -> str:
        query = urlencode({
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": REDIRECT_URI,
            "scope": "readonly",
        })
        return f"{AUTH_URL}?{query}"

    def load_tokens(self) -> dict:
        if os.path.exists(self.token_file):
            with open(self.token_file, "r") as f:
                return json.load(f)
        if self.seed_refresh_token:
            return {
                "refresh_token": self.seed_refresh_token,
                "access_token": self.seed_access_token,
                "expires_in": int(os.getenv("SCHWAB_EXPIRES_IN", "0") or 0),
                "saved_at": float(os.getenv("SCHWAB_TOKEN_SAVED_AT", "0") or 0),
            }
        return {}

    def save_tokens(self, tokens: dict) -> None:
        tokens["saved_at"] = time.time()
        os.makedirs(os.path.dirname(self.token_file), exist_ok=True)
        temporary = f"{self.token_file}.{os.getpid()}.tmp"
        with open(temporary, "w") as f:
            json.dump(tokens, f, indent=2)
        os.replace(temporary, self.token_file)

    def refresh_after_unauthorized(self, failed_access_token: str) -> None:
        with self.token_lock():
            tokens = self.load_tokens()
            if tokens.get("access_token") == failed_access_token:
                self.refresh_tokens(tokens)

    @contextmanager
    def token_lock(self):
        with self._thread_token_lock:
            with open(f"{self.token_file}.lock", "a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def refresh_tokens(self, tokens: dict) -> dict:
        if not self.client_id or not self.client_secret:
            raise RuntimeError("SCHWAB_CLIENT_ID and SCHWAB_CLIENT_SECRET are required")
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        resp = requests.post(
            TOKEN_URL,
            headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
            data={"grant_type": "refresh_token", "refresh_token": tokens.get("refresh_token", "")},
            timeout=15,
        )
        if resp.status_code in (400, 401, 403):
            raise RuntimeError("Schwab refresh token is expired or invalid; generate a fresh refresh token")
        resp.raise_for_status()
        new_tokens = resp.json()
        if "refresh_token" not in new_tokens:
            new_tokens["refresh_token"] = tokens.get("refresh_token")
        self.save_tokens(new_tokens)
        return new_tokens

    def exchange_callback_url(self, callback_url: str) -> dict:
        if not self.client_id or not self.client_secret:
            raise RuntimeError("SCHWAB_CLIENT_ID and SCHWAB_CLIENT_SECRET are required")
        code = callback_code(callback_url)
        if not code:
            raise RuntimeError("SCHWAB_AUTH_CALLBACK_URL does not contain a Schwab authorization code")
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        resp = requests.post(
            TOKEN_URL,
            headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
            data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI},
            timeout=15,
        )
        if resp.status_code in (400, 401, 403):
            detail = oauth_error_detail(resp)
            raise RuntimeError(f"Schwab authorization exchange rejected ({resp.status_code}): {detail}")
        resp.raise_for_status()
        tokens = resp.json()
        self.save_tokens(tokens)
        LOG.info("Schwab authorization completed; remove SCHWAB_AUTH_CALLBACK_URL from Railway")
        return tokens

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


def expired(tokens: dict) -> bool:
    return time.time() > tokens.get("saved_at", 0) + tokens.get("expires_in", 1800) - 300


def oauth_error_detail(response) -> str:
    try:
        payload = response.json()
        return str(payload.get("error_description") or payload.get("error") or "authorization rejected")[:300]
    except (TypeError, ValueError):
        return "authorization rejected"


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
