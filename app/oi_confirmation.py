"""Next-day open interest confirmation (R8): did the flow we alerted on open new positions?

Open interest is published once a day, so the morning after an alert its change shows how much of
the day's volume was new positions rather than traders closing or day-trading. If OI rose by at
least half the volume seen at alert time, the alert is marked `opened: true`.

Each alert-log record gets `opened` (true / false, or null when the contract expired before it
could be checked) and `oi_check` with the numbers behind it.
"""
import logging
from datetime import datetime, timedelta

from .outcomes import FILTERED_ROUTE, AlertLog

LOG = logging.getLogger(__name__)

OPENING_SHARE = 0.5
# Unchecked alerts older than this are left alone (covers weekends and holidays).
LOOKBACK = timedelta(days=5)


def contract_label(record: dict) -> str:
    side = "C" if record["side"] == "CALL" else "P"
    expiry = datetime.fromisoformat(record["expiration"])
    return f"{record['ticker']} {record['strike']:g}{side} {expiry:%m/%d}"


def pending(records: list[dict], now: datetime) -> list[dict]:
    """Alerts from earlier days, within the lookback, that have the alert-time OI and volume needed
    and haven't been checked yet."""
    out = []
    for record in records:
        sent = datetime.fromisoformat(record["sent_at"])
        if "oi_check" in record or "open_interest" not in record or "volume" not in record:
            continue
        if sent.date() < now.date() and now - sent <= LOOKBACK:
            out.append(record)
    return out


def oi_result(record: dict, oi_after: int, now: datetime) -> dict:
    change = oi_after - record["open_interest"]
    return {
        "opened": change >= OPENING_SHARE * record["volume"],
        "oi_check": {"checked_at": now.isoformat(), "oi_before": record["open_interest"],
                     "oi_after": oi_after, "oi_change": change},
    }


class OpenInterestCheck:
    def __init__(self, log: AlertLog, quote_open_interest):
        self.log = log
        self.quote_open_interest = quote_open_interest

    def run(self, now: datetime) -> list[dict]:
        """Check every pending alert with one batched quote request and save the results. Returns the
        records that got a true/false answer. Contracts missing from the quote are retried next day."""
        records = self.log.load()
        todo = pending(records, now)
        if not todo:
            return []
        today = now.date().isoformat()
        live = sorted({r["option_symbol"] for r in todo if r["expiration"] >= today})
        open_interest = self.quote_open_interest(live) if live else {}
        results = {}
        for record in todo:
            if record["expiration"] < today:
                results[record["id"]] = {"opened": None, "oi_check": {"checked_at": now.isoformat(), "reason": "expired"}}
            elif record["option_symbol"] in open_interest:
                results[record["id"]] = oi_result(record, open_interest[record["option_symbol"]], now)
        if results:
            self.log.rewrite([{**record, **results.get(record["id"], {})} for record in records])
        return [{**record, **results[record["id"]]} for record in todo
                if record["id"] in results and results[record["id"]]["opened"] is not None]


def payload(checked: list[dict]) -> dict | None:
    """Discord follow-up for sent alerts (filtered ones are recorded, not posted); one line per
    contract that opened. None when there's nothing sent to report on."""
    seen, sent = set(), []
    for record in sorted(checked, key=lambda r: r["sent_at"]):
        if record.get("route") == FILTERED_ROUTE or record["option_symbol"] in seen:
            continue
        seen.add(record["option_symbol"])
        sent.append(record)
    if not sent:
        return None
    opened = [r for r in sent if r["opened"]]
    lines = [f"{len(opened)} of {len(sent)} signals look like new positions "
             f"(open interest rose by at least {OPENING_SHARE:.0%} of the volume at alert time)."]
    for record in sorted(opened, key=lambda r: r["oi_check"]["oi_change"], reverse=True):
        check = record["oi_check"]
        lines.append(f"🟢 **{contract_label(record)}**: OI {check['oi_change']:+,} vs {record['volume']:,} traded → opening")
    days = sorted({datetime.fromisoformat(r["sent_at"]).date() for r in sent})
    return {
        "username": "Unusual Options Scanner",
        "embeds": [{
            "title": f"Open interest check · signals from {', '.join(f'{d:%b %d}' for d in days)}",
            "description": "\n".join(lines),
            "color": 0x3498DB,
            "footer": {"text": "Open interest updates once a day. Market data only. Not a trade recommendation."},
        }],
    }
