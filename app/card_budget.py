"""Daily card budget (R14.2): at most UOA_DAILY_CARD_BUDGET alerts a trading day, across all channels.

Weaker alerts give way first as the budget fills, so a busy morning can't use up the day's cards on
UNUSUAL flow and leave nothing for an EXTREME one in the afternoon. The count is saved, so a
restart doesn't hand out a fresh budget.
"""
import json
import logging
import os
from datetime import datetime

from .models import Severity

LOG = logging.getLogger(__name__)

# filter_reason for alerts held back because the budget is spent (logged like R12 filtered signals).
OVER_BUDGET = "over_budget"

# Share of the day's budget each severity may draw on.
BUDGET_SHARE = {
    Severity.WATCH: 0.5,
    Severity.UNUSUAL: 0.5,
    Severity.HIGH: 0.8,
    Severity.EXTREME: 1.0,
}


def budget_allows(severity: Severity, used: int, budget: int) -> bool:
    """Whether one more card of `severity` fits after `used` cards today. A budget of 0 is off."""
    if budget <= 0:
        return True
    return used < budget * BUDGET_SHARE[severity]


class CardBudget:
    """Cards posted today, saved as {"date": "YYYY-MM-DD", "used": int}."""

    def __init__(self, path: str):
        self.path = path
        self.date, self.count = "", 0
        self.load()

    def load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path) as f:
                raw = json.load(f)
            self.date, self.count = str(raw["date"]), int(raw["used"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            LOG.warning("card budget state unreadable, starting at 0: %s", exc)
            self.date, self.count = "", 0

    def used(self, now: datetime) -> int:
        return self.count if self.date == now.date().isoformat() else 0

    def spend(self, now: datetime, cards: int) -> None:
        self.date, self.count = now.date().isoformat(), self.used(now) + cards
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "w") as f:
                json.dump({"date": self.date, "used": self.count}, f)
        except OSError as exc:
            LOG.warning("could not save card budget: %s", exc)
