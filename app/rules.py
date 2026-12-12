from .config import Thresholds
from .filters import filter_reason
from .metrics import estimated_premium
from .models import Alert, OptionSide, OptionSnapshot, Severity, TradeSide
from .trade_side import BUYER_SIDES, classify_trade_side


def evaluate_contract(snapshot: OptionSnapshot, volume_delta_5m: int, thresholds: Thresholds,
                      rel_volume: float | None = None, iv_change: float | None = None) -> Alert | None:
    min_volume = thresholds.min_volume_0dte if snapshot.contract.dte == 0 else thresholds.min_volume
    min_delta = thresholds.min_5m_volume_increase_0dte if snapshot.contract.dte == 0 else thresholds.min_5m_volume_increase
    premium = estimated_premium(snapshot, volume_delta_5m)
    ratio = scored_vol_oi(snapshot, thresholds)
    trade_side = classify_trade_side(snapshot)
    # With UOA_REQUIRE_AGGRESSOR, flow not seen bought can't be a whale or EXTREME.
    capped = thresholds.require_aggressor and trade_side not in BUYER_SIDES
    long_dated_whale = is_long_dated_whale(snapshot, premium, ratio, thresholds) and not capped
    long_dte = snapshot.contract.dte > 7
    score = 0
    reasons = []

    # Require meaningful new activity; cumulative daily volume and low-OI ratios
    # alone should not resurrect an old contract.
    if volume_delta_5m <= 0:
        return None
    if volume_delta_5m < max(min_delta // 4, 1) and not long_dated_whale:
        return None
    if premium < thresholds.min_estimated_premium:
        return None

    if snapshot.volume >= min_volume:
        score += 1
        reasons.append("volume above threshold")
    if ratio is not None and ratio >= thresholds.vol_oi_unusual:
        score += 1
        reasons.append("volume exceeds open interest")
    if ratio is not None and ratio >= thresholds.vol_oi_very_unusual:
        score += 1
        reasons.append("very unusual volume/open-interest ratio")
    if ratio is not None and ratio >= thresholds.vol_oi_extreme:
        score += 1
        reasons.append("extreme volume/open-interest ratio")
    if premium >= thresholds.premium_large:
        score += 1
        reasons.append("large estimated premium activity")
    if premium >= thresholds.premium_major:
        score += 1
        reasons.append("major estimated premium activity")
    if premium >= thresholds.premium_whale:
        score += 1
        reasons.append("whale-size estimated premium activity")
    if volume_delta_5m >= min_delta:
        score += 1
        reasons.append("5m contract volume accelerating")
    if snapshot.contract.dte == 0:
        reasons.append("0DTE activity")
    if long_dte and premium >= thresholds.long_dte_min_premium:
        score += 2
        reasons.append("longer-dated high-premium flow")
    if long_dte and ratio is not None and ratio >= thresholds.long_dte_min_vol_oi and snapshot.volume >= thresholds.long_dte_min_volume:
        score += 1
        reasons.append("longer-dated volume exceeds open interest")
    if snapshot.open_interest == 0 and snapshot.volume >= min_volume * 2:
        score += 1
        reasons.append("high volume on zero reported open interest")
    if rel_volume is not None and rel_volume >= thresholds.rel_volume_min:
        score += 1
        reasons.append(f"{snapshot.contract.symbol} {snapshot.contract.side.value.lower()} volume {rel_volume:.1f}x its normal")
    # 0DTE IV swings several points in minutes from expiry mechanics alone, so R9 skips it.
    if snapshot.contract.dte == 0:
        iv_change = None
    iv_burst = iv_change is not None and iv_change >= thresholds.iv_rise_min and volume_delta_5m >= min_delta
    if iv_burst:
        score += 1
        reasons.append(f"IV up {iv_change:.1f} pts with a 5m volume burst")
    if trade_side == TradeSide.BUY:
        score += 1
        reasons.append("last print at or above the ask")
    elif trade_side == TradeSide.SELL:
        score -= 1
        reasons.append("last print at or below the bid")

    if long_dte and not (has_long_dte_signal(snapshot, premium, ratio, thresholds) or long_dated_whale):
        return None
    if score < thresholds.min_score and not long_dated_whale:
        return None

    side_word = "CALL" if snapshot.contract.side == OptionSide.CALL else "PUT"
    title = f"Unusual {side_word} activity - {snapshot.contract.symbol}"
    severity = severity_for(score, premium, ratio, thresholds)
    if long_dated_whale and severity in (Severity.WATCH, Severity.UNUSUAL):
        severity = Severity.HIGH
    if capped and severity == Severity.EXTREME:
        severity = Severity.HIGH
    if severity == Severity.EXTREME:
        confirmed = confirmations(trade_side, rel_volume, iv_burst, ratio, thresholds)
        if len(confirmed) < thresholds.extreme_min_confirmations:
            severity = Severity.HIGH
            reasons.append(f"EXTREME needs {thresholds.extreme_min_confirmations} confirmations, had "
                           f"{len(confirmed)}{': ' + ', '.join(confirmed) if confirmed else ''}")
    return Alert("contract", severity, title, snapshot, reasons, volume_delta_5m, premium,
                 long_dated_whale=long_dated_whale, trade_side=trade_side,
                 filter_reason=filter_reason(snapshot, thresholds),
                 premium_tier=thresholds.premium_tier(premium), rel_volume=rel_volume, iv_change=iv_change)


def scored_vol_oi(snapshot: OptionSnapshot, thresholds: Thresholds) -> float | None:
    """The vol/OI ratio used for scoring. With R21 on, 0DTE gets none: its open interest is
    yesterday's count, so same-day trading in and out inflates the ratio. Cards still show it."""
    if thresholds.zero_dte_ignore_vol_oi and snapshot.contract.dte == 0:
        return None
    return snapshot.vol_oi


def is_long_dated_whale(snapshot: OptionSnapshot, premium: float, ratio: float | None, thresholds: Thresholds) -> bool:
    """Big long-dated premium that is also unusual for the contract. Zero open interest (ratio None)
    counts as unusual: all of that volume is new positioning."""
    return (
        thresholds.long_dte_whale_min_days <= snapshot.contract.dte <= thresholds.long_dte_whale_max_days
        and premium >= thresholds.long_dte_whale_min_premium
        and (ratio is None or ratio >= thresholds.long_dte_whale_min_vol_oi)
    )


def has_long_dte_signal(snapshot: OptionSnapshot, premium: float, ratio: float | None, thresholds: Thresholds) -> bool:
    if premium >= thresholds.long_dte_min_premium:
        return True
    return (
        premium >= thresholds.premium_major
        and snapshot.volume >= thresholds.long_dte_min_volume
        and ratio is not None
        and ratio >= thresholds.long_dte_min_vol_oi
    )


def confirmations(trade_side: TradeSide, rel_volume: float | None, iv_burst: bool, ratio: float | None,
                  thresholds: Thresholds) -> list[str]:
    """R14.1: evidence beyond size that EXTREME flow is a real one-way bet. iv_burst is already False
    on 0DTE, where expiry mechanics alone move IV."""
    checks = [
        ("bought at ask", trade_side == TradeSide.BUY),
        ("ticker volume above normal", rel_volume is not None and rel_volume >= thresholds.rel_volume_min),
        ("IV rising", iv_burst),
        ("new positions (vol/OI)", ratio is not None and ratio >= thresholds.vol_oi_extreme),
    ]
    return [name for name, passed in checks if passed]


def severity_for(score: int, premium: float, ratio: float | None, thresholds: Thresholds) -> Severity:
    if premium >= thresholds.premium_extreme_whale or (ratio is not None and ratio >= thresholds.vol_oi_extreme and score >= 5):
        return Severity.EXTREME
    if premium >= thresholds.premium_whale or score >= 6:
        return Severity.HIGH
    if score >= 4 or premium >= thresholds.premium_major:
        return Severity.UNUSUAL
    return Severity.WATCH
