"""False-signal filters: flow that looks unusual only because of how premium is estimated.

estimated premium = mark x volume x 100, so two kinds of contract inflate it without saying much
about direction:
  stock-like   - deep in-the-money options whose price is almost all intrinsic value (stock
                 replacement, synthetics, dividend plays). Judged by time-value share, not delta,
                 so near-the-money 0DTE contracts with high delta still pass.
  wide spread  - the mark sits in a wide bid/ask gap, so the price behind the premium is unreliable.
Missing data never filters: a contract is only flagged on evidence.
"""
from .config import Thresholds
from .models import OptionSide, OptionSnapshot

# Spreads narrower than this are fine whatever their percentage (e.g. $0.05 x $0.10 on cheap options).
WIDE_SPREAD_MIN_DOLLARS = 0.10

STOCK_LIKE = "stock_like"
WIDE_SPREAD = "wide_spread"


def intrinsic_value(snapshot: OptionSnapshot) -> float | None:
    spot = snapshot.underlying_price
    if spot is None:
        return None
    strike = snapshot.contract.strike
    if snapshot.contract.side == OptionSide.CALL:
        return max(spot - strike, 0.0)
    return max(strike - spot, 0.0)


def extrinsic_share(snapshot: OptionSnapshot) -> float | None:
    """Share of the option's mark that is time value: 1.0 for out-of-the-money, near 0 for deep ITM."""
    intrinsic = intrinsic_value(snapshot)
    if intrinsic is None or snapshot.mark <= 0:
        return None
    return max(snapshot.mark - intrinsic, 0.0) / snapshot.mark


def spread_pct(snapshot: OptionSnapshot) -> float | None:
    bid, ask = snapshot.bid, snapshot.ask
    if bid is None or ask is None or bid <= 0 or ask < bid:
        return None
    return (ask - bid) / ((ask + bid) / 2)


def filter_reason(snapshot: OptionSnapshot, thresholds: Thresholds) -> str:
    """Why this contract's flow is likely a false signal, or "" when it isn't."""
    share = extrinsic_share(snapshot)
    if share is not None and share < thresholds.min_extrinsic_share:
        return STOCK_LIKE
    spread = spread_pct(snapshot)
    if spread is not None and spread > thresholds.max_spread_pct and snapshot.ask - snapshot.bid > WIDE_SPREAD_MIN_DOLLARS:
        return WIDE_SPREAD
    return ""
