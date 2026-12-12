"""False-signal filters: flow that looks unusual only because of how premium is estimated.

estimated premium = mark x volume x 100, so two kinds of contract inflate it without saying much
about direction:
  stock-like   - deep in-the-money options whose price is almost all intrinsic value (stock
                 replacement, synthetics, dividend plays). Judged by time-value share, not delta,
                 so near-the-money 0DTE contracts with high delta still pass.
  wide spread  - the mark sits in a wide bid/ask gap, so the price behind the premium is unreliable.
  spread leg   - one leg of a multi-leg order (R12.5): a bought leg and a sold leg of the same size
                 in the same scan offset each other, so neither leg's premium is a directional bet.
Missing data never filters: a contract is only flagged on evidence.
"""
from collections import defaultdict
from dataclasses import replace
from datetime import timedelta

from .config import Thresholds
from .models import Alert, OptionSide, OptionSnapshot, TradeSide
from .trade_side import BUYER_SIDES, classify_trade_side

# Spreads narrower than this are fine whatever their percentage (e.g. $0.05 x $0.10 on cheap options).
WIDE_SPREAD_MIN_DOLLARS = 0.10

STOCK_LIKE = "stock_like"
WIDE_SPREAD = "wide_spread"
SPREAD = "spread"
RATIO_SPREAD = "ratio_spread"  # R19: 1:2 legs (ratio spreads, butterflies)

SELLER_SIDES = {TradeSide.SELL, TradeSide.LEAN_SELL}
# A same-strike roll or calendar moves to an expiry at most this far away.
MAX_ROLL_GAP = timedelta(days=14)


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


def mark_spread_legs(alerts: list[Alert], moves: list[tuple[OptionSnapshot, int]],
                     max_volume_diff: float, ratio_spreads: bool = False) -> list[Alert]:
    """Copies of `alerts`, with filter_reason SPREAD on each one that has a matching opposite leg
    among this scan's `moves` (every contract's snapshot and 5-minute volume increase). The
    other leg usually doesn't qualify on its own, so it's looked for in all moves, not just alerts.
    With `ratio_spreads` (R19), a leg traded 1:2 against another gets RATIO_SPREAD instead."""
    by_symbol = defaultdict(list)
    for snapshot, volume in moves:
        if volume > 0:
            by_symbol[snapshot.contract.symbol].append((snapshot, volume, classify_trade_side(snapshot)))
    marked = []
    for alert in alerts:
        legs = by_symbol.get(alert.snapshot.contract.symbol, [])
        leg = (alert.snapshot, alert.volume_delta_5m, alert.trade_side)
        if any(is_spread_pair(*leg, *other, max_volume_diff) for other in legs):
            alert = replace(alert, filter_reason=SPREAD)
        elif ratio_spreads and any(is_ratio_pair(*leg, *other, max_volume_diff) for other in legs):
            alert = replace(alert, filter_reason=RATIO_SPREAD)
        marked.append(alert)
    return marked


def opposite_legs(snapshot: OptionSnapshot, side: TradeSide, other: OptionSnapshot, other_side: TradeSide) -> bool:
    """Two different contracts of one ticker and call/put, one bought and the other sold.
    Bought calls with sold puts are left alone: both legs bet on a rise."""
    a, b = snapshot.contract, other.contract
    if a.option_symbol == b.option_symbol or a.symbol != b.symbol or a.side != b.side:
        return False
    return bool({side, other_side} & BUYER_SIDES and {side, other_side} & SELLER_SIDES)


def sizes_match(volume: int, other_volume: int, max_volume_diff: float) -> bool:
    smaller, larger = sorted((volume, other_volume))
    return larger > 0 and 1 - smaller / larger <= max_volume_diff


def is_spread_pair(snapshot: OptionSnapshot, volume: int, side: TradeSide, other: OptionSnapshot,
                   other_volume: int, other_side: TradeSide, max_volume_diff: float) -> bool:
    """Opposite legs with sizes within `max_volume_diff`, and either the same expiry (a vertical)
    or the same strike on a nearby expiry (a roll or calendar)."""
    if not opposite_legs(snapshot, side, other, other_side):
        return False
    a, b = snapshot.contract, other.contract
    vertical = a.expiration == b.expiration
    roll = a.strike == b.strike and abs(a.expiration - b.expiration) <= MAX_ROLL_GAP
    return (vertical or roll) and sizes_match(volume, other_volume, max_volume_diff)


def is_ratio_pair(snapshot: OptionSnapshot, volume: int, side: TradeSide, other: OptionSnapshot,
                  other_volume: int, other_side: TradeSide, max_volume_diff: float) -> bool:
    """R19: opposite legs on one expiry at different strikes, one traded twice the other's size.
    A butterfly (1:2:1) is two of these pairs sharing the doubled body."""
    if not opposite_legs(snapshot, side, other, other_side):
        return False
    a, b = snapshot.contract, other.contract
    if a.expiration != b.expiration or a.strike == b.strike:
        return False
    smaller, larger = sorted((volume, other_volume))
    return sizes_match(2 * smaller, larger, max_volume_diff)
