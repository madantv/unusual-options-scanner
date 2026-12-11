import re
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Optional

# OSI option symbol: root (up to 6 chars, space-padded by Schwab), YYMMDD, C/P, strike x1000 in 8 digits.
OSI_SYMBOL = re.compile(r"^([A-Z0-9.]{1,6})\s*\d{6}[CP]\d{8}$")


def format_strike(value: float) -> str:
    return str(int(value)) if value == int(value) else f"{value:g}"


class OptionSide(str, Enum):
    CALL = "CALL"
    PUT = "PUT"


class TradeSide(str, Enum):
    BUY = "BUY"
    LEAN_BUY = "LEAN_BUY"
    LEAN_SELL = "LEAN_SELL"
    SELL = "SELL"
    UNKNOWN = "UNKNOWN"


class Severity(str, Enum):
    WATCH = "WATCH"
    UNUSUAL = "UNUSUAL"
    HIGH = "HIGH"
    EXTREME = "EXTREME"


@dataclass(frozen=True)
class OptionContract:
    symbol: str
    option_symbol: str
    expiration: date
    strike: float
    side: OptionSide
    dte: int

    @property
    def display(self) -> str:
        strike = int(self.strike) if self.strike == int(self.strike) else self.strike
        root = self.option_symbol.split()[0] if self.symbol == "SPX" and self.option_symbol else self.symbol
        if root not in {"SPX", "SPXW"}:
            root = self.symbol
        return f"{root} {strike}{'C' if self.side == OptionSide.CALL else 'P'}"

    @property
    def thinkorswim_symbol(self) -> str:
        """thinkorswim option symbol, e.g. .NVDA260911C195 or .SPXW260911P5800."""
        match = OSI_SYMBOL.match(self.option_symbol or "")
        root = match.group(1) if match else self.symbol
        side = "C" if self.side == OptionSide.CALL else "P"
        return f".{root}{self.expiration:%y%m%d}{side}{format_strike(self.strike)}"


@dataclass
class OptionSnapshot:
    contract: OptionContract
    volume: int
    open_interest: int
    mark: float
    underlying_price: Optional[float]
    timestamp: datetime
    bid: Optional[float] = None
    ask: Optional[float] = None
    delta: Optional[float] = None
    gamma: Optional[float] = None
    quote_time: Optional[datetime] = None
    last_trade_time: Optional[datetime] = None
    last_trade_price: Optional[float] = None
    underlying_prev_close: Optional[float] = None  # previous session's close, for the day's move (R7)
    implied_vol: Optional[float] = None  # Schwab's implied volatility in percentage points, e.g. 48.3 (R9)

    @property
    def vol_oi(self) -> Optional[float]:
        if self.open_interest <= 0:
            return None
        return self.volume / self.open_interest


@dataclass
class Alert:
    alert_type: str
    severity: Severity
    title: str
    snapshot: OptionSnapshot
    reasons: list[str]
    volume_delta_5m: int = 0
    estimated_premium: float = 0
    grouped_contracts: list[OptionSnapshot] = field(default_factory=list)
    long_dated_whale: bool = False
    trade_side: TradeSide = TradeSide.UNKNOWN
    filter_reason: str = ""  # set when the flow looks like a false signal; such alerts are logged, never sent
    premium_tier: str = "none"  # from the ticker group's UOA_PREMIUM_* thresholds; set by evaluate_contract
    members: list["Alert"] = field(default_factory=list)  # contract alerts combined into a cluster (R5)
    rel_volume: float | None = None  # ticker-side volume vs its own normal by this time of day (R6)
    iv_change: float | None = None  # change in implied volatility over the 5-minute window, in points (R9)
    catalyst: str | None = None  # e.g. "📅 earnings in 3d (after close)" when earnings fall before expiry (R10)

    def vol_oi_tier(self) -> str:
        ratio = self.snapshot.vol_oi
        if ratio is None:
            return "none"
        if ratio >= 7:
            return "extreme"
        if ratio >= 4:
            return "very_unusual"
        if ratio >= 2:
            return "unusual"
        return "normal"
