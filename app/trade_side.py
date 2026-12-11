"""Trade side inference (R2): was the latest print bought at the ask or sold at the bid?

A chain snapshot carries only the last trade, not every print in the 5-minute window, so the
result is an estimate and is labelled as one wherever it is shown.
"""
from .models import OptionSnapshot, TradeSide

# A print older than the 5-minute volume window says nothing about the flow being alerted on.
MAX_TRADE_AGE_SECONDS = 300

BUYER_SIDES = {TradeSide.BUY, TradeSide.LEAN_BUY}

LABELS = {
    TradeSide.BUY: "🟢 bought at ask",
    TradeSide.LEAN_BUY: "🟢 leans bought",
    TradeSide.LEAN_SELL: "🔴 leans sold",
    TradeSide.SELL: "🔴 sold at bid",
    TradeSide.UNKNOWN: "",
}


def classify_trade_side(snapshot: OptionSnapshot, max_age_seconds: int = MAX_TRADE_AGE_SECONDS) -> TradeSide:
    last, bid, ask, traded_at = snapshot.last_trade_price, snapshot.bid, snapshot.ask, snapshot.last_trade_time
    if last is None or bid is None or ask is None or traded_at is None:
        return TradeSide.UNKNOWN
    if bid <= 0 or ask <= 0 or ask < bid or last <= 0:
        return TradeSide.UNKNOWN
    if (snapshot.timestamp - traded_at).total_seconds() > max_age_seconds:
        return TradeSide.UNKNOWN
    if last >= ask:
        return TradeSide.BUY
    if last <= bid:
        return TradeSide.SELL
    mid = (bid + ask) / 2
    if last > mid:
        return TradeSide.LEAN_BUY
    if last < mid:
        return TradeSide.LEAN_SELL
    return TradeSide.UNKNOWN


def side_label(side: TradeSide) -> str:
    """Card text, e.g. '🟢 bought at ask (est.)'; empty when the side is unknown."""
    label = LABELS[side]
    return f"{label} (est.)" if label else ""
