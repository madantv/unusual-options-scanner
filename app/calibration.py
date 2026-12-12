"""Weekly calibration card (R16): how the week went, and which setting values replay best.

Posted to #daily-recap on Fridays after the close. Suggestions come from replaying the week's tapes
(R15) with one setting changed at a time; the card never changes a setting itself. Everything is
scored at the close, since the peak flatters every group.

    python -m app.calibration [YYYY-MM-DD]   # preview a week (its Friday) without posting
"""
import argparse
import logging
import os
import sys
from dataclasses import replace
from datetime import date, timedelta

from .config import Settings, load_settings
from .outcomes import AlertLog
from .performance_report import (CARD_GOAL, EXTREME_GOAL_PCT, breakdown, signal_result, signals_for_day,
                                 summarize)
from .replay import first_per_contract, replay_day, with_live_prices
from .tape import read_tape, tape_path

MIN_TAPE_DAYS = 3
MIN_MEASURED = 50
FIELD_LIMIT = 1024  # Discord's limit for one embed field

# Values tried for each setting, one setting at a time (R16.2).
CANDIDATES = {
    "UOA_DAILY_CARD_BUDGET": ("40", "60", "80"),
    "UOA_EXTREME_MIN_CONFIRMATIONS": ("1", "2", "3"),
    "UOA_SPREAD_MAX_VOLUME_DIFF": ("0.05", "0.10", "0.20"),
}


def current_value(settings: Settings, name: str) -> str:
    if name == "UOA_DAILY_CARD_BUDGET":
        return str(settings.daily_card_budget)
    if name == "UOA_EXTREME_MIN_CONFIRMATIONS":
        return str(settings.thresholds.extreme_min_confirmations)
    return f"{settings.spread_max_volume_diff:.2f}"


def with_setting(settings: Settings, name: str, value: str) -> Settings:
    """A copy of `settings` with one candidate setting changed, in every ticker group."""
    if name == "UOA_DAILY_CARD_BUDGET":
        return replace(settings, daily_card_budget=int(value))
    if name == "UOA_EXTREME_MIN_CONFIRMATIONS":
        bar = int(value)
        return replace(settings, thresholds=replace(settings.thresholds, extreme_min_confirmations=bar),
                       symbol_overrides={symbol: replace(t, extreme_min_confirmations=bar)
                                         for symbol, t in settings.symbol_overrides.items()})
    if name == "UOA_SPREAD_MAX_VOLUME_DIFF":
        return replace(settings, spread_max_volume_diff=float(value))
    raise ValueError(f"not a calibration setting: {name}")


def week_days(friday: date) -> list[date]:
    monday = friday - timedelta(days=friday.weekday())
    return [monday + timedelta(days=offset) for offset in range(5)]


def latest_friday(today: date) -> date:
    return today - timedelta(days=(today.weekday() - 4) % 7)


def week_tapes(directory: str, friday: date) -> dict[date, object]:
    """The week's taped days, each loaded only when replayed: a busy day's tape is hundreds of
    thousands of rows, so the week is never held in memory at once."""
    return {day: (lambda day=day: read_tape(directory, day)) for day in week_days(friday)
            if os.path.exists(tape_path(directory, day))}


def rows_of(tape) -> list[dict]:
    return tape() if callable(tape) else tape


def closes(signals: list[dict]) -> list[dict]:
    return [result for result in (signal_result(s, "close") for s in signals) if result]


def mix(cards: int, extreme: int, days: int) -> str:
    share = extreme / cards * 100 if cards else 0
    return f"{cards / days:.0f} cards/day · EXTREME {share:.0f}%"


def week_summary(records: list[dict], days: list[date]) -> dict[str, str]:
    """R16.1: cards a day against the goals, then close results by severity, side, channel and filter."""
    lines, sent, held = [], [], []
    for day in days:
        signals = signals_for_day(records, day)
        held_back = signals_for_day(records, day, filtered=True)
        held += [{**r, "reason": s.get("filter_reason") or "unknown"}
                 for s in held_back for r in closes([s])]
        if not signals:
            continue
        sent += signals
        extreme = sum(1 for s in signals if s["severity"] == "EXTREME")
        lines.append(f"{day:%a %b %d}: {len(signals)} cards · EXTREME {extreme / len(signals) * 100:.0f}%")
    active = len(lines)
    if active:
        extreme = sum(1 for s in sent if s["severity"] == "EXTREME")
        lines.append(f"Week: {len(sent) / active:.1f} cards a day (goal {CARD_GOAL[0]}–{CARD_GOAL[1]}) · "
                     f"EXTREME {extreme / len(sent) * 100:.0f}% (goal under {EXTREME_GOAL_PCT}%)")
    results = closes(sent)
    return {"days": "\n".join(lines) or "No cards this week.",
            "severity": breakdown(results, "severity"),
            "trade_side": breakdown(results, "trade_side"),
            "route": breakdown(results, "route"),
            "held_back": breakdown(held, "reason")}


def replay_week(tapes: dict[date, object], live: list[dict], variants: dict[str, Settings],
                replay_fn, price_fn) -> dict[str, dict]:
    """Every variant replayed over the week, one day's tape in memory at a time."""
    totals = {key: {"cards": 0, "extreme": 0, "results": []} for key in variants}
    for tape in tapes.values():
        rows = rows_of(tape)
        for key, settings in variants.items():
            records = price_fn(replay_fn(rows, settings), live)
            sent = first_per_contract(r for r in records if r["route"] != "filtered")
            totals[key]["cards"] += len(sent)
            totals[key]["extreme"] += sum(1 for r in sent if r["severity"] == "EXTREME")
            totals[key]["results"] += closes(sent)
    return {key: scored(total, len(tapes)) for key, total in totals.items()}


def scored(total: dict, days: int) -> dict:
    cards, extreme = total["cards"], total["extreme"]
    share = extreme / cards * 100 if cards else 0
    return {"cards": cards, "extreme": extreme, "days": days, "stats": summarize(total["results"]),
            "meets": CARD_GOAL[0] <= cards / days <= CARD_GOAL[1] and share < EXTREME_GOAL_PCT}


def describe(result: dict) -> str:
    stats = result["stats"]
    outcome = (f"win {stats['win_rate'] * 100:.0f}% avg {stats['avg_pct']:+.0f}%" if stats["n"]
               else "no measured signals")
    return (f"{mix(result['cards'], result['extreme'], result['days'])} · {outcome} "
            f"({stats['n']} of {result['cards']} measured)")


def rank(result: dict) -> tuple:
    stats = result["stats"]
    return (stats.get("win_rate", 0), stats.get("avg_pct", 0))


def suggestion_line(name: str, now: str, results: dict[str, dict]) -> str:
    """Best value meeting both goals with enough measured signals; the current value wins ties."""
    thin = [value for value, r in results.items() if r["meets"] and r["stats"]["n"] < MIN_MEASURED]
    eligible = {value: r for value, r in results.items() if r["meets"] and r["stats"]["n"] >= MIN_MEASURED}
    note = f" ({', '.join(thin)}: fewer than {MIN_MEASURED} measured)" if thin else ""
    if not eligible:
        return f"{name}: no value met both goals; current {now}: {describe(results[now])}{note}"
    best = max(eligible, key=lambda value: (rank(eligible[value]), value == now))
    if best == now:
        return f"{name}: keep {now} · {describe(results[now])}{note}"
    return f"{name}: try {best} (now {now}) · {describe(results[best])} vs {describe(results[now])}{note}"


def suggestions(tapes: dict[date, object], live: list[dict], settings: Settings,
                replay_fn=replay_day, price_fn=with_live_prices) -> str:
    """R16.2–R16.4: replay one setting change at a time and say which value did best."""
    if len(tapes) < MIN_TAPE_DAYS:
        return f"Only {len(tapes)} days of tape (need {MIN_TAPE_DAYS}), so no suggestions this week."
    variants = {"current": settings}
    for name, values in CANDIDATES.items():
        now = current_value(settings, name)
        variants.update({f"{name}={value}": with_setting(settings, name, value) for value in values if value != now})
    scores = replay_week(tapes, live, variants, replay_fn, price_fn)
    lines = []
    for name, values in CANDIDATES.items():
        now = current_value(settings, name)
        results = {value: scores["current" if value == now else f"{name}={value}"]
                   for value in dict.fromkeys(values + (now,))}
        lines.append(suggestion_line(name, now, results))
    return "\n".join(lines)


def clip(text: str) -> str:
    return text if len(text) <= FIELD_LIMIT else text[:FIELD_LIMIT - 2] + " …"


def payload(records: list[dict], tapes: dict[date, list[dict]], friday: date, settings: Settings,
            replay_fn=replay_day, price_fn=with_live_prices) -> dict:
    days = week_days(friday)
    summary = week_summary(records, days)
    fields = [("Week", summary["days"]), ("At close, by severity", summary["severity"]),
              ("At close, by trade side", summary["trade_side"]), ("At close, by channel", summary["route"]),
              ("Held back, by reason (at close)", summary["held_back"]),
              ("Suggestions (replayed, not applied)",
               suggestions(tapes, records, settings, replay_fn, price_fn))]
    return {
        "username": "Unusual Options Scanner",
        "embeds": [{
            "title": f"Weekly Calibration · {days[0]:%b %d} – {days[-1]:%b %d}",
            "description": ("This week's signals scored at the close (1 contract bought at the ask when "
                            "alerted), and setting values replayed over the week's scan tapes."),
            "color": 0x9B59B6,
            "fields": [{"name": name, "value": clip(value), "inline": False} for name, value in fields],
            "footer": {"text": "Suggestions only: this card never changes settings. Replayed values can "
                               "only be scored on contracts the live scanner also sent. Not trading advice."},
        }],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Preview the weekly calibration card without posting.")
    parser.add_argument("friday", nargs="?", type=date.fromisoformat, help="the week's Friday, YYYY-MM-DD")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    settings = load_settings()
    friday = latest_friday(args.friday or date.today())
    records = AlertLog(os.path.join(settings.data_dir, "alert_log.jsonl")).load()
    tapes = week_tapes(os.path.join(settings.data_dir, "tape"), friday)
    embed = payload(records, tapes, friday, settings)["embeds"][0]
    print(embed["title"], "\n", embed["description"], sep="")
    for field in embed["fields"]:
        print(f"\n{field['name']}\n{field['value']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
