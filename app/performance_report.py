"""End-of-day signal scorecard: profit per signal as if 1 contract were bought at each alert.

Measure (per signal, first alert per contract per day):
  entry = option ask at alert time (what a buyer pays), falling back to the mark
  exit  = option mark at the horizon (close by default; 1h shown alongside)
  return % = (exit - entry) / entry;  P&L $ = (exit - entry) x 100 per contract
No fees or slippage beyond paying the ask. Hypothetical, not trading advice.

Usage: python -m app.performance_report [YYYY-MM-DD]
"""
import json
import os
import sys
from datetime import date, datetime, time
from statistics import median

from .models import format_strike
from .outcomes import FILTERED_ROUTE, MISSED, AlertLog

CONTRACT_MULTIPLIER = 100
STAKE_PER_SIGNAL = 1_000  # dollars, for the "equal stake" P&L line
TOP_N = 3


def entry_price(record: dict) -> float | None:
    price = record.get("option_ask") or record.get("option_mark")
    return price if price and price > 0 else None


def exit_price(record: dict, horizon: str) -> float | None:
    outcome = record.get("outcomes", {}).get(horizon)
    if not outcome or outcome == MISSED:
        return None
    return outcome.get("option")


def label(record: dict) -> str:
    side = "C" if record["side"] == "CALL" else "P"
    return f"{record['ticker']} {format_strike(record['strike'])}{side} {record['dte']}DTE"


def signal_result(record: dict, horizon: str = "close") -> dict | None:
    entry, exit_ = entry_price(record), exit_price(record, horizon)
    if entry is None or exit_ is None:
        return None
    return {
        "label": label(record),
        "severity": record["severity"],
        "route": record.get("route", "main"),
        "side": record["side"],
        "trade_side": record.get("trade_side", "UNKNOWN"),
        "entry": entry,
        "exit": exit_,
        "return_pct": (exit_ - entry) / entry * 100,
        "pnl_contract": (exit_ - entry) * CONTRACT_MULTIPLIER,
    }



def signals_for_day(records: list[dict], day: date, filtered: bool = False) -> list[dict]:
    """First alert per contract on `day`; later repeats of the same contract aren't new signals.
    Sent signals by default; filtered=True returns the ones the false-signal filters held back."""
    seen, signals = set(), []
    for record in sorted(records, key=lambda r: r["sent_at"]):
        if (record.get("route") == FILTERED_ROUTE) != filtered:
            continue
        if datetime.fromisoformat(record["sent_at"]).date() != day or record["option_symbol"] in seen:
            continue
        seen.add(record["option_symbol"])
        signals.append(record)
    return signals


def summarize(results: list[dict]) -> dict:
    if not results:
        return {"n": 0}
    returns = [r["return_pct"] for r in results]
    wins = sum(1 for value in returns if value > 0)
    return {
        "n": len(results),
        "wins": wins,
        "win_rate": wins / len(results),
        "avg_pct": sum(returns) / len(returns),
        "median_pct": median(returns),
        "pnl_contracts": sum(r["pnl_contract"] for r in results),
        "pnl_stake": sum(STAKE_PER_SIGNAL * value / 100 for value in returns),
    }


def summary_line(stats: dict) -> str:
    if not stats["n"]:
        return "no measurable signals"
    return (f"{stats['n']} signals · win {stats['win_rate'] * 100:.0f}% · "
            f"avg {stats['avg_pct']:+.0f}% · median {stats['median_pct']:+.0f}%")


def breakdown(results: list[dict], key: str) -> str:
    groups: dict[str, list[dict]] = {}
    for result in results:
        groups.setdefault(result[key], []).append(result)
    return "\n".join(f"**{name}** {summary_line(summarize(items))}" for name, items in sorted(groups.items())) or "n/a"


def result_lines(results: list[dict]) -> str:
    return "\n".join(
        f"{r['label']} · ${r['entry']:.2f} → ${r['exit']:.2f} · {r['return_pct']:+.0f}% ({r['pnl_contract']:+,.0f})"
        for r in results
    ) or "n/a"


def scorecard(records: list[dict], day: date) -> dict:
    signals = signals_for_day(records, day)
    close = [r for r in (signal_result(s, "close") for s in signals) if r]
    hour = [r for r in (signal_result(s, "1h") for s in signals) if r]
    ranked = sorted(close, key=lambda r: r["return_pct"], reverse=True)
    filtered = [r for r in (signal_result(s, "close") for s in signals_for_day(records, day, filtered=True)) if r]
    return {"signals": len(signals), "close": close, "hour": hour, "filtered": filtered,
            "best": ranked[:TOP_N], "worst": ranked[::-1][:TOP_N]}


def payload(records: list[dict], day: date) -> dict:
    card = scorecard(records, day)
    close_stats, hour_stats = summarize(card["close"]), summarize(card["hour"])
    overview = f"At close: {summary_line(close_stats)}\nAfter 1h: {summary_line(hour_stats)}"
    if close_stats["n"]:
        overview += (f"\nP&L, 1 contract each: ${close_stats['pnl_contracts']:+,.0f}"
                     f"\nP&L, ${STAKE_PER_SIGNAL:,} per signal: ${close_stats['pnl_stake']:+,.0f}")
    if card["filtered"]:
        overview += f"\nFiltered out (not sent), at close: {summary_line(summarize(card['filtered']))}"
    unmeasured = card["signals"] - close_stats["n"]
    if unmeasured:
        overview += f"\nNot measured (no quote): {unmeasured}"
    fields = [{"name": "Overview", "value": overview, "inline": False}]
    if card["close"]:
        fields += [
            {"name": "By severity", "value": breakdown(card["close"], "severity"), "inline": False},
            {"name": "By channel", "value": breakdown(card["close"], "route"), "inline": False},
            {"name": "By side", "value": breakdown(card["close"], "side"), "inline": False},
            {"name": "By trade side (est.)", "value": breakdown(card["close"], "trade_side"), "inline": False},
            {"name": "Best", "value": result_lines(card["best"]), "inline": False},
            {"name": "Worst", "value": result_lines(card["worst"]), "inline": False},
        ]
    return {
        "username": "Unusual Options Scanner",
        "embeds": [{
            "title": f"Signal Scorecard - {day:%b %d, %Y}",
            "description": f"{card['signals']} signals sent today, scored as 1 contract bought at the ask when alerted.",
            "color": 0x9B59B6,
            "fields": fields,
            "footer": {"text": "Exit = option mark at close. No fees. Hypothetical results, not trading advice."},
        }],
    }


class ScorecardSchedule:
    """Remembers the last day the scorecard was sent, so it posts once per trading day."""

    def __init__(self, path: str, report_time: time):
        self.path = path
        self.report_time = report_time

    def sent_date(self) -> str:
        if not os.path.exists(self.path):
            return ""
        try:
            with open(self.path) as f:
                return json.load(f).get("sent_date", "")
        except (OSError, json.JSONDecodeError):
            return ""

    def is_due(self, now: datetime) -> bool:
        return now.weekday() < 5 and now.time() >= self.report_time and self.sent_date() != now.date().isoformat()

    def mark_sent(self, now: datetime) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w") as f:
            json.dump({"sent_date": now.date().isoformat()}, f)


def main() -> None:
    day = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date.today()
    path = os.path.join(os.getenv("DATA_DIR", "data/live"), "alert_log.jsonl")
    embed = payload(AlertLog(path).load(), day)["embeds"][0]
    print(embed["title"], "\n", embed["description"], sep="")
    for field in embed["fields"]:
        print(f"\n{field['name']}\n{field['value']}")


if __name__ == "__main__":
    main()
