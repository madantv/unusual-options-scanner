"""Goldbach level distance (R24): where spot sits in its Power-of-Three dealing range.

A dealing range is a power-of-3 wide (3, 9, 27, 81, 243, ...) with its low at the multiple of that
width just under spot. Levels sit at the prime pairs that sum to 100 (3+97, 11+89, 17+83, 29+71,
41+59, 47+53) plus the edges and the midpoint, named as in Hopiplaka's "Demystifying ICT".
This is a tag to measure against outcomes, not a signal: nothing here scores or filters alerts.
"""
import math
from dataclasses import dataclass
from typing import Optional

from .models import OptionSnapshot

# (percent of the range from its low, name). The upper half mirrors the lower half.
GOLDBACH_LEVELS: tuple[tuple[int, str], ...] = (
    (0, "Low"), (3, "RB"), (11, "OB"), (17, "FVG"), (29, "LV"), (41, "BR"), (47, "MB"), (50, "EQ"),
    (53, "MB"), (59, "BR"), (71, "LV"), (83, "FVG"), (89, "OB"), (97, "RB"), (100, "High"),
)
# The range is the largest power of 3 that fits within this share of spot.
RANGE_FRACTION = 0.10
# The smallest power-of-3 range; spots under it get no tag.
MIN_RANGE_SIZE = 3


@dataclass(frozen=True)
class GoldbachLevel:
    percent: int
    name: str
    price: float


@dataclass(frozen=True)
class GoldbachPosition:
    range_size: int
    range_low: float
    level: GoldbachLevel
    distance_pct: float  # (spot - level) / spot * 100: positive when spot is above the level


def dealing_range_size(spot: float) -> Optional[int]:
    """The power-of-3 width of the dealing range for this spot, or None below the smallest range.

    The largest power of 3 within RANGE_FRACTION of spot (never under MIN_RANGE_SIZE), so a range is
    roughly 3-10% of price: about a few days' move, e.g. $6000 -> 243, $600 -> 27, $180 -> 9.
    Counted up in integers rather than with log() so exact powers (2430 -> 243) don't round down.
    """
    if spot < MIN_RANGE_SIZE:
        return None
    target = spot * RANGE_FRACTION
    size = MIN_RANGE_SIZE
    while size * 3 <= target:
        size *= 3
    return size


def range_low(spot: float, size: int) -> float:
    return math.floor(spot / size) * size


def levels(low: float, size: int) -> tuple[GoldbachLevel, ...]:
    return tuple(GoldbachLevel(percent, name, low + size * percent / 100) for percent, name in GOLDBACH_LEVELS)


def nearest_level(spot: float, size: int) -> GoldbachPosition:
    low = range_low(spot, size)
    nearest = min(levels(low, size), key=lambda level: abs(spot - level.price))
    return GoldbachPosition(size, low, nearest, (spot - nearest.price) / spot * 100)


def position(spot: Optional[float], size: Optional[int]) -> Optional[GoldbachPosition]:
    if not spot or spot <= 0 or not size or size <= 0:
        return None
    return nearest_level(spot, size)


def for_snapshot(snapshot: OptionSnapshot) -> Optional[GoldbachPosition]:
    spot = snapshot.underlying_price
    if not spot or spot <= 0:
        return None
    return position(spot, dealing_range_size(spot))


def label(pos: GoldbachPosition) -> str:
    """e.g. '📐 Goldbach RB 3% $493.29 (+1.34%) · PO3 243'."""
    level = pos.level
    return f"📐 Goldbach {level.name} {level.percent}% ${level.price:,.2f} ({pos.distance_pct:+.2f}%) · PO3 {pos.range_size}"


def log_fields(snapshot: OptionSnapshot) -> dict:
    """The R24.4 alert-log fields; all None when there is no range for this spot."""
    pos = for_snapshot(snapshot)
    if pos is None:
        return {"goldbach_level": None, "goldbach_distance_pct": None, "goldbach_range": None}
    return {"goldbach_level": f"{pos.level.name} {pos.level.percent}",
            "goldbach_distance_pct": pos.distance_pct,
            "goldbach_range": pos.range_size}
