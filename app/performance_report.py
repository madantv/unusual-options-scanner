"""End-of-day signal scorecard: profit per signal as if 1 contract were bought at each alert.

Measure (per signal, first alert per contract per day):
  entry = option ask at alert time (what a buyer pays), falling back to the mark
  exit  = the highest option price after the alert, up to the close (see peak_prices); the
          close mark and the 1h mark are shown alongside for comparison
  return % = (exit - entry) / entry;  P&L $ = (exit - entry) x 100 per contract
Selling at the peak is a best case no one can time exactly. No fees or slippage beyond paying
the ask. Hypothetical, not trading advice.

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
PEAK = "peak"
# Goals from docs/SIGNAL_REQUIREMENTS.md: G1 cards a day, G2 EXTREME share.
CARD_GOAL = (20, 60)
EXTREME_GOAL_PCT = 10


def entry_price(record: dict) -> float | None:
    price = record.get("option_ask") or record.get("option_mark")
    return price if price and price > 0 else None


def exit_price(record: dict, horizon: str) -> float | None:
    """Option price at a horizon ("1h", "close", ...) or "peak", the highest after the alert."""
    if horizon == PEAK:
        return (record.get("peak") or {}).get("option")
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
        "peak_at": (record.get("peak") or {}).get("at") if horizon == PEAK else None,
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


def money(value: float) -> str:
    return f"-${abs(value):,.0f}" if value < 0 else f"+${value:,.0f}"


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


def card_mix(signals: list[dict]) -> str:
    """R14.4: the day's card count and EXTREME share against goals G1 and G2."""
    extreme = sum(1 for s in signals if s.get("severity") == "EXTREME")
    share = extreme / len(signals) * 100 if signals else 0
    return (f"Cards: {len(signals)} (goal {CARD_GOAL[0]}–{CARD_GOAL[1]}) · "
            f"EXTREME {share:.0f}% (goal under {EXTREME_GOAL_PCT}%)")


def results(signals: list[dict], horizon: str) -> list[dict]:
    return [r for r in (signal_result(s, horizon) for s in signals) if r]


def scorecard(records: list[dict], day: date) -> dict:
    """Signals scored at their peak price; close and 1h results alongside for comparison."""
    signals = signals_for_day(records, day)
    peak = results(signals, PEAK)
    ranked = sorted(peak, key=lambda r: r["return_pct"], reverse=True)
    return {"signals": len(signals), "mix": card_mix(signals), "peak": peak, "close": results(signals, "close"), "hour": results(signals, "1h"),
            "filtered": results(signals_for_day(records, day, filtered=True), PEAK),
            "best": ranked[:TOP_N], "worst": ranked[::-1][:TOP_N]}


def payload(records: list[dict], day: date) -> dict:
    card = scorecard(records, day)
    peak_stats = summarize(card["peak"])
    overview = (f"{card['mix']}\nAt peak: {summary_line(peak_stats)}\nAt close: {summary_line(summarize(card['close']))}"
                f"\nAfter 1h: {summary_line(summarize(card['hour']))}")
    if peak_stats["n"]:
        overview += (f"\nP&L at peak, 1 contract each: {money(peak_stats['pnl_contracts'])}"
                     f"\nP&L at peak, ${STAKE_PER_SIGNAL:,} per signal: {money(peak_stats['pnl_stake'])}")
    if card["filtered"]:
        overview += f"\nFiltered out (not sent), at peak: {summary_line(summarize(card['filtered']))}"
    unmeasured = card["signals"] - peak_stats["n"]
    if unmeasured:
        overview += f"\nNot measured (no quote): {unmeasured}"
    fields = [{"name": "Overview", "value": overview, "inline": False}]
    if card["peak"]:
        fields += [
            {"name": "By severity", "value": breakdown(card["peak"], "severity"), "inline": False},
            {"name": "By channel", "value": breakdown(card["peak"], "route"), "inline": False},
            {"name": "By side", "value": breakdown(card["peak"], "side"), "inline": False},
            {"name": "By trade side (est.)", "value": breakdown(card["peak"], "trade_side"), "inline": False},
            {"name": "Best", "value": result_lines(card["best"]), "inline": False},
            {"name": "Worst", "value": result_lines(card["worst"]), "inline": False},
        ]
    return {
        "username": "Unusual Options Scanner",
        "embeds": [{
            "title": f"Signal Scorecard - {day:%b %d, %Y}",
            "description": (f"{card['signals']} signals sent today, scored as 1 contract bought at the ask when "
                            "alerted and sold at the highest price after the alert."),
            "color": 0x9B59B6,
            "fields": fields,
            "footer": {"text": "Exit = highest option price after the alert (best case, in hindsight). No fees. "
                               "Hypothetical results, not trading advice."},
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
