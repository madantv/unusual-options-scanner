"""Hit-rate report over the alert log (R1.3).

Usage: python -m app.outcome_report [path/to/alert_log.jsonl]
Defaults to $DATA_DIR/alert_log.jsonl, falling back to data/live/alert_log.jsonl.
"""
import os
import sys
from collections import defaultdict
from statistics import median

from .outcomes import FILTERED_ROUTE, HORIZONS, MISSED, AlertLog

GROUPINGS = ("severity", "group", "dte_bucket", "side", "trade_side", "opened", "earnings_before_expiry")
# Moves smaller than this (in %) are noise for that horizon and count as neither hit nor miss.
# Wider for longer horizons, since prices drift further by chance over more time.
DEAD_ZONE_PCT = {"15m": 0.05, "30m": 0.10, "1h": 0.15, "close": 0.25, "1d": 0.5, "5d": 1.0}


def dte_bucket(dte: int) -> str:
    if dte == 0:
        return "0DTE"
    if dte <= 7:
        return "1-7"
    if dte <= 20:
        return "8-20"
    return "21+"


def move_pct(entry: float, later: float) -> float:
    return (later - entry) / entry * 100


def is_hit(side: str, move: float, horizon: str) -> bool | None:
    """Did the underlying move the way the alert's side implies?

    side: "CALL" or "PUT". move: underlying % change from alert to horizon (e.g. 0.8 = +0.8%).
    Return True (hit), False (miss) or None (inside the horizon's dead zone: too small to count).
    """
    if abs(move) < DEAD_ZONE_PCT[horizon]:
        return None
    directional = move if side == "CALL" else -move
    return directional > 0


def horizon_move(record: dict, horizon: str) -> float | None:
    outcome = record.get("outcomes", {}).get(horizon)
    entry = record.get("underlying_price")
    if not outcome or outcome == MISSED or not entry:
        return None
    return move_pct(entry, outcome["underlying"])


def group_key(record: dict, grouping: str) -> str:
    if grouping == "dte_bucket":
        return dte_bucket(record["dte"])
    if grouping == "earnings_before_expiry":
        return "?" if "catalyst" not in record else str(record["catalyst"] is not None)
    return str(record.get(grouping, "?"))


def summarize(records: list[dict], horizon: str, grouping: str) -> list[dict]:
    """One row per group value: alerts measured, hits, misses, hit rate, median signed move."""
    buckets: dict[str, list[tuple[float, bool | None]]] = defaultdict(list)
    for record in records:
        move = horizon_move(record, horizon)
        if move is None:
            continue
        signed = move if record["side"] == "CALL" else -move
        buckets[group_key(record, grouping)].append((signed, is_hit(record["side"], move, horizon)))
    rows = []
    for key, results in sorted(buckets.items()):
        hits = sum(1 for _, hit in results if hit is True)
        misses = sum(1 for _, hit in results if hit is False)
        decided = hits + misses
        rows.append({
            "key": key,
            "n": len(results),
            "hits": hits,
            "misses": misses,
            "hit_rate": hits / decided if decided else None,
            "median_move": median(signed for signed, _ in results),
        })
    return rows


def format_rows(title: str, rows: list[dict]) -> str:
    lines = [title, f"  {'group':<12}{'n':>5}{'hit%':>8}{'median move':>14}"]
    for row in rows:
        rate = "-" if row["hit_rate"] is None else f"{row['hit_rate'] * 100:.0f}%"
        lines.append(f"  {row['key']:<12}{row['n']:>5}{rate:>8}{row['median_move']:>+13.2f}%")
    return "\n".join(lines)


def report(records: list[dict]) -> str:
    """Sent alerts by each grouping; then every logged alert by route, so 'filtered' (held back by
    the false-signal filters) can be compared with what was sent."""
    sent = [record for record in records if record.get("route") != FILTERED_ROUTE]
    sections = [f"{len(sent)} alerts sent, {len(records) - len(sent)} filtered. "
                "Median move is signed toward the alert's side."]
    for horizon in HORIZONS:
        for grouping in GROUPINGS:
            rows = summarize(sent, horizon, grouping)
            if rows:
                sections.append(format_rows(f"[{horizon}] by {grouping}", rows))
        rows = summarize(records, horizon, "route")
        if rows:
            sections.append(format_rows(f"[{horizon}] by route (incl. filtered)", rows))
    return "\n\n".join(sections)


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.getenv("DATA_DIR", "data/live"), "alert_log.jsonl")
    print(report(AlertLog(path).load()))


if __name__ == "__main__":
    main()
