"""Multi-strike clusters (R5): several nearby strikes on one ticker and side lighting up in the same scan.

A chain snapshot can't see how an order was routed, so this is not a true exchange sweep; cards say
"multi-strike cluster (est.)". Only alerts that already qualified this scan are clustered, never raw
snapshots, which would chain every liquid ticker's dense strikes into one group.
"""
from collections import defaultdict
from datetime import timedelta

from .config import Settings
from .models import Alert, OptionSnapshot, Severity, TradeSide
from .state import severity_rank
from .trade_side import BUYER_SIDES

MAX_EXPIRY_SPREAD = timedelta(days=14)
EXTREME_CLUSTER_SIZE = 5
SELLER_SIDES = {TradeSide.SELL, TradeSide.LEAN_SELL}


def cluster_alerts(alerts: list[Alert], settings: Settings) -> tuple[list[Alert], list[Alert]]:
    """Split qualified contract alerts into (cluster alerts, alerts left to send on their own).
    Long-dated whales never join a cluster; they have their own route and cap."""
    grouped = defaultdict(list)
    singles = []
    for alert in alerts:
        if alert.long_dated_whale or alert.alert_type != "contract":
            singles.append(alert)
        else:
            grouped[(alert.snapshot.contract.symbol, alert.snapshot.contract.side)].append(alert)

    clustered = []
    for members in grouped.values():
        for window in expiry_windows(members):
            for group in clusters(sorted(window, key=lambda a: a.snapshot.contract.strike),
                                  settings.cluster_max_strike_gap_pct):
                side = shared_trade_side(group)
                if len(group) >= settings.cluster_min_contracts and side is not None:
                    clustered.append(cluster_alert(group, side))
                else:
                    singles.extend(group)
    return clustered, singles


def expiry_windows(alerts: list[Alert]) -> list[list[Alert]]:
    """Groups whose expiries all fall within 14 days of the group's earliest expiry."""
    windows, current, start = [], [], None
    for alert in sorted(alerts, key=lambda a: a.snapshot.contract.expiration):
        expiry = alert.snapshot.contract.expiration
        if start is not None and expiry - start > MAX_EXPIRY_SPREAD:
            windows.append(current)
            current, start = [], None
        if start is None:
            start = expiry
        current.append(alert)
    if current:
        windows.append(current)
    return windows


def shared_trade_side(group: list[Alert]) -> TradeSide | None:
    """The side the members with a known side agree on (UNKNOWN if none is known), or None when
    some look bought and others sold: that's a spread or butterfly, not one-way flow.
    Legs of matching size never get here: R12.5 (filters.mark_spread_legs) holds them back first."""
    known = {alert.trade_side for alert in group if alert.trade_side != TradeSide.UNKNOWN}
    if known & BUYER_SIDES and known & SELLER_SIDES:
        return None
    if len(known) == 1:
        return known.pop()
    if known and known <= BUYER_SIDES:
        return TradeSide.LEAN_BUY
    if known and known <= SELLER_SIDES:
        return TradeSide.LEAN_SELL
    return TradeSide.UNKNOWN


def cluster_alert(group: list[Alert], side: TradeSide) -> Alert:
    """One card for the cluster. The lead (largest premium) supplies the snapshot, so routing, the
    ToS link and outcome tracking follow the lead contract; a cluster mixing 0DTE with weeklies goes
    wherever its lead goes."""
    lead = max(group, key=lambda a: a.estimated_premium)
    contract = lead.snapshot.contract
    strongest = max(group, key=lambda a: severity_rank(a.severity.value)).severity
    severity = Severity.EXTREME if len(group) >= EXTREME_CLUSTER_SIZE else strongest
    strikes = sorted(a.snapshot.contract.strike for a in group)
    expiries = {a.snapshot.contract.expiration for a in group}
    summary = (f"{len(group)} nearby strikes ({strikes[0]:g}-{strikes[-1]:g}) on {len(expiries)} "
               f"expir{'y' if len(expiries) == 1 else 'ies'} lit up in the same scan (est.)")
    return Alert(
        "ticker",
        severity,
        f"{contract.symbol} {contract.side.value} MULTI-STRIKE CLUSTER",
        lead.snapshot,
        [summary] + lead.reasons,
        sum(a.volume_delta_5m for a in group),
        sum(a.estimated_premium for a in group),
        [a.snapshot for a in group],
        trade_side=side,
        premium_tier=lead.premium_tier,
        members=list(group),
        rel_volume=lead.rel_volume,
        iv_change=lead.iv_change,
        catalyst=lead.catalyst,
    )


def clusters(items: list, max_gap_pct: float) -> list[list]:
    """Split strike-sorted items (snapshots or alerts) where neighbouring strikes are more than
    `max_gap_pct` apart."""
    out = []
    current = []
    last = None
    for item in items:
        strike = strike_of(item)
        if last is None or abs(strike - last) / max(last, 1) <= max_gap_pct:
            current.append(item)
        else:
            out.append(current)
            current = [item]
        last = strike
    if current:
        out.append(current)
    return out


def strike_of(item) -> float:
    snapshot: OptionSnapshot = item.snapshot if isinstance(item, Alert) else item
    return snapshot.contract.strike
