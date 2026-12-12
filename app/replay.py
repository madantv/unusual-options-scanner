"""Replay a taped day under any settings (R15.2, R15.3).

    python -m app.replay 2026-12-15
    python -m app.replay 2026-12-15 --set UOA_DAILY_CARD_BUDGET=40 --compare

Each taped scan goes through the live Scanner.run_once, with the scan's own clock, so replay can't
drift from what the scanner really does. Nothing is posted and nothing is written to live state:
dedupe and budget state live in a temporary folder. Results are scored at the close using the
live alert log's close prices, which don't depend on when a signal was sent.
"""
import argparse
import logging
import os
import sys
import tempfile
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, datetime
from unittest.mock import patch

from .channels import EARNINGS, INDEX, MAIN, WHALES, ZERO_DTE
from .config import Settings, load_settings
from .outcomes import FILTERED_ROUTE, AlertLog
from .performance_report import card_mix, signal_result, summarize, summary_line
from .state import AlertDeduper
from .card_budget import CardBudget
from .tape import from_row, read_tape
from .volume_baseline import baseline_key

ALERT_ROUTES = (MAIN, WHALES, ZERO_DTE, EARNINGS, INDEX)
SEVERITIES = ("EXTREME", "HIGH", "UNUSUAL", "WATCH")


class TapedScan:
    """One taped scan, standing in for the Schwab client and the rolling volume state."""

    def __init__(self, rows: list[dict]):
        self.snapshots, self.deltas, self.iv, self.rel = [], {}, {}, {}
        for row in rows:
            snapshot, delta, iv_change, rel_volume, _ = from_row(row)
            symbol = snapshot.contract.option_symbol
            self.snapshots.append(snapshot)
            self.deltas[symbol], self.iv[symbol] = delta, iv_change
            if rel_volume is not None:
                self.rel[baseline_key(snapshot.contract.symbol, snapshot.contract.side.value)] = rel_volume

    def option_snapshots(self, _universe):
        return self.snapshots

    def has_history(self, _snapshot) -> bool:
        return True

    def record(self, _snapshot) -> None:
        pass

    def save(self) -> None:
        pass

    def volume_delta(self, snapshot, _seconds) -> int:
        return self.deltas[snapshot.contract.option_symbol]

    def iv_change(self, snapshot, _seconds):
        return self.iv[snapshot.contract.option_symbol]


class Recorder:
    """Every channel's stand-in: accepts every post, sends nothing."""

    def send_group(self, _alerts) -> bool:
        return True


class NoDailyReport:
    def record(self, _alert) -> None:
        pass


def scans(rows: list[dict]) -> list[tuple[datetime, list[dict]]]:
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["scan_at"]].append(row)
    return [(datetime.fromisoformat(at), grouped[at]) for at in sorted(grouped)]


def replay_day(rows: list[dict], settings: Settings) -> list[dict]:
    """Alert-log records (sent and filtered) that `settings` would have produced from the tape."""
    from .scanner import Scanner

    records: list[dict] = []
    with tempfile.TemporaryDirectory() as state_dir:
        scanner = Scanner.__new__(Scanner)
        scanner.settings = replace(settings, data_dir=state_dir, put_call_enabled=False, tape_enabled=False)
        scanner.notifiers = {route: Recorder() for route in ALERT_ROUTES}
        scanner.discord = scanner.notifiers[MAIN]
        scanner.deduper = AlertDeduper(os.path.join(state_dir, "alert_state.json"))
        scanner.card_budget = CardBudget(os.path.join(state_dir, "card_budget.json"))
        scanner.alert_log = AlertLog(os.path.join(state_dir, "alert_log.jsonl"))
        scanner.daily_report = NoDailyReport()
        scanner.filtered_logged = set()
        scanner.tape = None
        scanner.earnings = None
        for scan_at, scan_rows in scans(rows):
            taped = TapedScan(scan_rows)
            scanner.data = scanner.rolling = taped
            scanner.now = lambda at=scan_at: at
            scanner.relative_volumes = lambda _now, rel=taped.rel: rel
            scanner.run_once()
        records = scanner.alert_log.load()
    return records


def with_live_prices(records: list[dict], live: list[dict]) -> list[dict]:
    """Copies of `records` with the live log's close prices for the same contract and day."""
    closes = {}
    for record in live:
        close = (record.get("outcomes") or {}).get("close")
        if isinstance(close, dict):
            closes[(record["option_symbol"], record["sent_at"][:10])] = close
    priced = []
    for record in records:
        close = closes.get((record["option_symbol"], record["sent_at"][:10]))
        priced.append({**record, "outcomes": {"close": close}} if close else record)
    return priced


def summary(records: list[dict], label: str) -> str:
    sent = first_per_contract(r for r in records if r["route"] != FILTERED_ROUTE)
    held = first_per_contract(r for r in records if r["route"] == FILTERED_ROUTE)
    severities = Counter(r["severity"] for r in sent)
    routes = Counter(r["route"] for r in sent)
    reasons = Counter(r.get("filter_reason") or "unknown" for r in held)
    scored = [result for result in (signal_result(r, "close") for r in sent) if result]
    lines = [
        f"== {label} ==",
        card_mix(sent),
        "By severity: " + (" · ".join(f"{s} {severities[s]}" for s in SEVERITIES if severities[s]) or "none"),
        "By channel: " + (" · ".join(f"{route} {n}" for route, n in routes.most_common()) or "none"),
        "Held back: " + (" · ".join(f"{reason} {n}" for reason, n in reasons.most_common()) or "none"),
        f"At close (measured {len(scored)} of {len(sent)}): {summary_line(summarize(scored))}",
        "Held back at close: " + held_back_closes(held),
    ]
    return "\n".join(lines)


def held_back_closes(held: list[dict]) -> str:
    """Close results per filter reason, so a setting's held-back legs can be compared with the
    cards that stayed (R19.3). Prices come from the live log, where those legs were usually sent."""
    by_reason: dict[str, list[dict]] = {}
    for record in held:
        result = signal_result(record, "close")
        if result:
            by_reason.setdefault(record.get("filter_reason") or "unknown", []).append(result)
    return " | ".join(f"{reason} {summary_line(summarize(results))}"
                      for reason, results in sorted(by_reason.items(), key=lambda item: -len(item[1]))
                      ) or "none measured"


def first_per_contract(records) -> list[dict]:
    seen, first = set(), []
    for record in sorted(records, key=lambda r: r["sent_at"]):
        if record["option_symbol"] not in seen:
            seen.add(record["option_symbol"])
            first.append(record)
    return first


def compare_text(rows: list[dict], live: list[dict], base: Settings, variant: Settings,
                 overrides: dict[str, str]) -> str:
    label = ", ".join(f"{name}={value}" for name, value in overrides.items()) or "variant"
    return "\n\n".join([summary(with_live_prices(replay_day(rows, base), live), "current"),
                        summary(with_live_prices(replay_day(rows, variant), live), label)])


def parse_overrides(pairs: list[str]) -> dict[str, str]:
    overrides = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        if not sep or not name.strip():
            raise ValueError(f"--set expects NAME=VALUE, got {pair!r}")
        overrides[name.strip()] = value.strip()
    return overrides


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay a taped day under current or changed settings.")
    parser.add_argument("day", type=date.fromisoformat, help="trading day, YYYY-MM-DD")
    parser.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="override a UOA_* setting")
    parser.add_argument("--compare", action="store_true", help="print current settings next to the overrides")
    args = parser.parse_args(argv)
    try:
        overrides = parse_overrides(args.set)
    except ValueError as exc:
        print(exc)
        return 2
    logging.basicConfig(level=logging.WARNING)
    base = load_settings()
    rows = read_tape(os.path.join(base.data_dir, "tape"), args.day)
    if not rows:
        print(f"no tape for {args.day} in {os.path.join(base.data_dir, 'tape')}")
        return 1
    with patch.dict(os.environ, overrides):
        variant = load_settings()
    live = AlertLog(os.path.join(base.data_dir, "alert_log.jsonl")).load()
    if args.compare:
        print(compare_text(rows, live, base, variant, overrides))
    else:
        label = ", ".join(f"{k}={v}" for k, v in overrides.items()) or "current"
        print(summary(with_live_prices(replay_day(rows, variant), live), label))
    return 0


if __name__ == "__main__":
    sys.exit(main())
