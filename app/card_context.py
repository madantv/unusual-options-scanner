"""Card context line (R7): one line of where the contract sits and how the flow looks.

e.g. "4.2% OTM · Δ +0.32 · IV +3.1 · AAPL -1.8% today · 🟢 bought at ask (est.) · 3.4× normal"
Each part is left out when its data is missing. For a cluster the line describes its lead contract.
"""
from . import goldbach
from .models import Alert, OptionSide, OptionSnapshot, format_strike
from .trade_side import side_label

# Strikes within 0.1% of spot read as at the money.
ATM_BAND = 0.001


def moneyness(snapshot: OptionSnapshot) -> str | None:
    spot = snapshot.underlying_price
    if not spot:
        return None
    distance = (snapshot.contract.strike - spot) / spot
    if abs(distance) < ATM_BAND:
        return "ATM"
    out_of_the_money = distance > 0 if snapshot.contract.side == OptionSide.CALL else distance < 0
    return f"{abs(distance) * 100:.1f}% {'OTM' if out_of_the_money else 'ITM'}"


def delta_text(snapshot: OptionSnapshot) -> str | None:
    return None if snapshot.delta is None else f"Δ {snapshot.delta:+.2f}"


def underlying_move(snapshot: OptionSnapshot) -> str | None:
    spot, close = snapshot.underlying_price, snapshot.underlying_prev_close
    if not spot or not close:
        return None
    return f"{snapshot.contract.symbol} {(spot - close) / close * 100:+.1f}% today"


def rel_volume_label(rel_volume: float) -> str:
    """e.g. '3.4× normal': the ticker's same-side volume against its own normal by this time of day."""
    return f"{rel_volume:.1f}× normal"


def quote_line(alert: Alert) -> str | None:
    """'💵 Bid $2.00 / Ask $2.10 · spread 5%' for the alert's contract (a cluster's lead strike).
    None for SPX, whose SPXW price context already shows a fresh quote, or when either side is missing."""
    snapshot = alert.snapshot
    contract = snapshot.contract
    bid, ask = snapshot.bid, snapshot.ask
    if contract.symbol == "SPX" or bid is None or ask is None or bid < 0 or ask <= 0 or ask < bid:
        return None
    midpoint = (bid + ask) / 2
    lead = f"lead {format_strike(contract.strike)}{'C' if contract.side == OptionSide.CALL else 'P'}: " if alert.members else ""
    return f"💵 {lead}Bid ${bid:.2f} / Ask ${ask:.2f} · spread {(ask - bid) / midpoint * 100:.0f}%"


def context_line(alert: Alert) -> str:
    snapshot = alert.snapshot
    parts = [
        moneyness(snapshot),
        delta_text(snapshot),
        None if alert.iv_change is None else f"IV {alert.iv_change:+.1f}",
        underlying_move(snapshot),
        side_label(alert.trade_side) or None,
        None if alert.rel_volume is None else rel_volume_label(alert.rel_volume),
        alert.catalyst,
        goldbach_text(snapshot),
    ]
    return " · ".join(part for part in parts if part)


def goldbach_text(snapshot: OptionSnapshot) -> str | None:
    """R24: the nearest Goldbach level, or None when no dealing range applies to this spot."""
    pos = goldbach.for_snapshot(snapshot)
    return None if pos is None else goldbach.label(pos)
