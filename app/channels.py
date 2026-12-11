"""Which Discord channel each post goes to.

Live alerts take exactly one route, the first that matches:
    whales -> 0dte -> earnings -> index -> main
Ticker cards and reports have fixed routes: put/call shifts -> sentiment, the daily flow report,
scorecard and PDF -> recap, the morning open interest check -> followups, scanner health -> status.

A route without a webhook falls back to main, except status, which is never posted to main.
Webhook URLs come from ROUTE_WEBHOOK_ENV in config (DISCORD_UNUSUAL_OPTIONS_WEBHOOK is main).
"""
from .discord import DiscordNotifier

MAIN, WHALES, ZERO_DTE, EARNINGS, INDEX = "main", "whales", "0dte", "earnings", "index"
SENTIMENT, RECAP, FOLLOWUPS, STATUS = "sentiment", "recap", "followups", "status"


def alert_route(alert, index_symbols=frozenset()) -> str:
    if alert.long_dated_whale:
        return WHALES
    if alert.snapshot.contract.dte == 0:
        return ZERO_DTE
    if alert.catalyst:
        return EARNINGS
    if alert.snapshot.contract.symbol in index_symbols:
        return INDEX
    return MAIN


def build_notifiers(main_webhook: str, route_webhooks: dict[str, str]) -> dict[str, DiscordNotifier]:
    """main plus one notifier per configured route."""
    return {MAIN: DiscordNotifier(main_webhook),
            **{route: DiscordNotifier(url) for route, url in route_webhooks.items() if url and route != MAIN}}


def route_alerts(alerts, notifiers: dict[str, DiscordNotifier], index_symbols=frozenset()):
    """Group alerts into [(route, notifier, alerts)], each alert once; unconfigured routes use main."""
    grouped: dict[str, list] = {}
    for alert in alerts:
        route = alert_route(alert, index_symbols)
        if route not in notifiers:
            route = MAIN
        grouped.setdefault(route, []).append(alert)
    return [(route, notifiers[route], routed) for route, routed in grouped.items()]
