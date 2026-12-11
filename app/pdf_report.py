"""Comprehensive end-of-day PDF report: the scorecard's numbers in full, with charts, every
breakdown and the complete signal list. Generated after the close with the Discord scorecard.

Profit is measured exactly as in performance_report (1 contract bought at the ask, sold at the
highest price after the alert), so the PDF and the Discord card always agree.

Usage: python -m app.pdf_report [YYYY-MM-DD] [output.pdf]
"""
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .outcome_report import dte_bucket
from .outcomes import AlertLog
from .performance_report import PEAK, STAKE_PER_SIGNAL, money, signal_result, signals_for_day, summarize

TOP_N = 10
# Every time in the report is US Eastern, the market's clock, and labelled "ET".
ET = ZoneInfo("America/New_York")
TOP_TICKERS = 15
GREEN, RED, GREY = colors.HexColor("#1E8449"), colors.HexColor("#C0392B"), colors.HexColor("#5D6D7E")
HEADER_BG = colors.HexColor("#2C3E50")
# Return-distribution buckets, in percent: (label, low exclusive, high inclusive).
RETURN_BUCKETS = (("-100 to -75", -101, -75), ("-75 to -50", -75, -50), ("-50 to -25", -50, -25),
                  ("-25 to 0", -25, 0), ("0 to 25", 0, 25), ("25 to 50", 25, 50),
                  ("50 to 100", 50, 100), ("100+", 100, float("inf")))
LOSING_BUCKETS = 4
# Estimated premium buckets, in dollars, largest first: (label, minimum).
PREMIUM_BUCKETS = (("$5M+", 5_000_000), ("$2M-5M", 2_000_000), ("$750K-2M", 750_000),
                   ("$250K-750K", 250_000), ("under $250K", 0))
STYLES = getSampleStyleSheet()


def premium_bucket(premium: float | None) -> str:
    return next(name for name, low in PREMIUM_BUCKETS if (premium or 0) >= low)


def measured(records: list[dict], day: date, filtered: bool = False) -> list[dict]:
    """Peak results for the day's first-per-contract signals, with the close and 1h prices and the
    fields the PDF groups by."""
    rows = []
    for record in signals_for_day(records, day, filtered):
        result = signal_result(record, PEAK)
        if result is None:
            continue
        hour, close = signal_result(record, "1h"), signal_result(record, "close")
        sent = datetime.fromisoformat(record["sent_at"]).astimezone(ET)
        peak_at = result["peak_at"]
        rows.append({**result, "ticker": record["ticker"], "time": f"{sent:%H:%M}", "hour": f"{sent:%H}:00",
                     "dte_bucket": dte_bucket(record["dte"]), "premium": premium_bucket(record.get("estimated_premium")),
                     "exit_1h": hour["exit"] if hour else None, "exit_close": close["exit"] if close else None,
                     "close_pct": close["return_pct"] if close else None,
                     "peak_time": f"{datetime.fromisoformat(peak_at).astimezone(ET):%H:%M}" if peak_at else "close"})
    return rows


def pct(value: float) -> str:
    return f"{value:+.0f}%"


def styled_table(data: list[list], col_widths=None, signed_cols=(), text_cols=1) -> Table:
    """Header row on a dark background; the first `text_cols` columns left-aligned, the rest right;
    values in `signed_cols` coloured green or red by sign."""
    table = Table(data, colWidths=col_widths, repeatRows=1)
    style = [("BACKGROUND", (0, 0), (-1, 0), HEADER_BG), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
             ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8),
             ("ALIGN", (text_cols, 0), (-1, -1), "RIGHT"), ("GRID", (0, 0), (-1, -1), 0.25, colors.lightgrey),
             ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F6F7")])]
    for row, values in enumerate(data[1:], start=1):
        for col in signed_cols:
            text = str(values[col])
            if text[:1] in "+-" and any(ch in "123456789" for ch in text):
                style.append(("TEXTCOLOR", (col, row), (col, row), GREEN if text[0] == "+" else RED))
    table.setStyle(TableStyle(style))
    return table


def group_table(rows: list[dict], key: str, title: str, limit: int | None = None) -> list:
    """One row per group value; with `limit`, the most active groups first."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row[key], []).append(row)
    order = (lambda item: (-len(item[1]), item[0])) if limit else (lambda item: item[0])
    data = [[title, "Signals", "Win %", "Avg", "Median", "P&L at peak (1 contract)"]]
    for name, items in sorted(groups.items(), key=order)[:limit]:
        stats = summarize(items)
        data.append([name, stats["n"], f"{stats['win_rate'] * 100:.0f}%", pct(stats["avg_pct"]),
                     pct(stats["median_pct"]), money(stats["pnl_contracts"])])
    heading = f"By {title[:1].lower()}{title[1:]}" + (f" (top {limit} by signals)" if limit else "")
    return [KeepTogether([Paragraph(heading, STYLES["Heading3"]),
                          styled_table(data, [1.8 * inch] + [1.1 * inch] * 5, signed_cols=(3, 4, 5))]),
            Spacer(1, 8)]


def bar_chart(title: str, labels: list[str], values: list[float], width=3.25 * inch, height=2.5 * inch) -> Drawing:
    """Bars coloured green for non-negative values and red for negative ones."""
    drawing = Drawing(width, height)
    chart = VerticalBarChart()
    chart.x, chart.y, chart.width, chart.height = 45, 35, width - 65, height - 65
    chart.data = [values]
    chart.categoryAxis.categoryNames = labels
    chart.categoryAxis.labels.fontSize = 6
    chart.categoryAxis.labelAxisMode = "low"  # labels below the plot, clear of negative bars
    chart.categoryAxis.labels.angle = 30 if len(labels) > 5 else 0
    chart.categoryAxis.labels.dy = -6
    chart.valueAxis.labels.fontSize = 7
    for index, value in enumerate(values):
        chart.bars[(0, index)].fillColor = GREEN if value >= 0 else RED
    drawing.add(chart)
    drawing.add(String(width / 2, height - 14, title, textAnchor="middle", fontSize=9, fontName="Helvetica-Bold"))
    return drawing


def charts(rows: list[dict]) -> Table:
    counts = [sum(1 for r in rows if low < r["return_pct"] <= high) for _, low, high in RETURN_BUCKETS]
    distribution = bar_chart("Signals by return at peak (%)", [b[0] for b in RETURN_BUCKETS], counts)
    for index in range(LOSING_BUCKETS):
        distribution.contents[0].bars[(0, index)].fillColor = RED
    channels = sorted({r["route"] for r in rows})
    pnl = [summarize([r for r in rows if r["route"] == c])["pnl_contracts"] for c in channels]
    hours = sorted({r["hour"] for r in rows})
    hourly = [summarize([r for r in rows if r["hour"] == h])["avg_pct"] for h in hours]
    return Table([[distribution, bar_chart("P&L at peak by channel ($, 1 contract)", channels, pnl),
                   bar_chart("Average peak return by alert hour, ET (%)", hours, hourly)]])


def overview(rows: list[dict], hour_stats: dict, close_stats: dict, filtered: list[dict], total: int) -> list:
    stats = summarize(rows)
    if not stats["n"]:
        return [Paragraph(f"{total} signals sent; none could be measured (no price after the alert).",
                          STYLES["Normal"])]
    data = [["Metric", "Value"],
            ["Signals sent / measured", f"{total} / {stats['n']}"],
            ["Win rate at peak", f"{stats['win_rate'] * 100:.0f}% ({stats['wins']} of {stats['n']})"],
            ["Average / median return at peak", f"{pct(stats['avg_pct'])} / {pct(stats['median_pct'])}"],
            ["P&L at peak, 1 contract each", money(stats["pnl_contracts"])],
            [f"P&L at peak, ${STAKE_PER_SIGNAL:,} per signal", money(stats["pnl_stake"])]]
    if close_stats["n"]:
        data.append(["Held to the close instead: win / avg / P&L",
                     f"{close_stats['win_rate'] * 100:.0f}% / {pct(close_stats['avg_pct'])} / "
                     f"{money(close_stats['pnl_contracts'])}"])
    if hour_stats["n"]:
        data.append(["1 hour after alert: win / avg",
                     f"{hour_stats['win_rate'] * 100:.0f}% / {pct(hour_stats['avg_pct'])}"])
    if filtered:
        f_stats = summarize(filtered)
        data.append([f"Filtered out, not sent ({f_stats['n']})",
                     f"win {f_stats['win_rate'] * 100:.0f}% / avg {pct(f_stats['avg_pct'])}"])
    return [styled_table(data, [3 * inch, 3 * inch], signed_cols=(1,))]


SIGNAL_HEADER = ["Time (ET)", "Contract", "Channel", "Severity", "Trade side", "Entry", "1h", "Close", "Peak",
                 "Peak at (ET)", "Return", "P&L"]
SIGNAL_WIDTHS = ([0.6 * inch, 1.7 * inch, 0.65 * inch, 0.75 * inch, 0.8 * inch] + [0.6 * inch] * 4
                 + [0.8 * inch] + [0.75 * inch] * 2)


def signal_table(rows: list[dict]) -> Table:
    def price(value):
        return "-" if value is None else f"${value:.2f}"

    data = [SIGNAL_HEADER] + [
        [r["time"], r["label"], r["route"], r["severity"], r["trade_side"], price(r["entry"]), price(r["exit_1h"]),
         price(r["exit_close"]), price(r["exit"]), r["peak_time"], pct(r["return_pct"]), money(r["pnl_contract"])]
        for r in rows]
    return styled_table(data, SIGNAL_WIDTHS, signed_cols=(10, 11), text_cols=5)


GROUPINGS = (("severity", "Severity", None), ("route", "Channel", None), ("side", "Side", None),
             ("trade_side", "Trade side (est.)", None), ("dte_bucket", "Days to expiry", None),
             ("premium", "Estimated premium", None), ("hour", "Alert hour (ET)", None), ("ticker", "Ticker", TOP_TICKERS))
METHOD = ("Method: entry is the option ask at alert time (mark if no ask); exit is the highest price the option "
          "reached after the alert, up to the close: the highest traded price in 1-minute candles starting after "
          "the alert minute, or the closing mark if higher. Selling at the peak is a best case no one can time "
          "exactly; the close and 1h prices are shown for comparison. Only the first alert per contract per day "
          "counts. No fees or slippage. Hypothetical results from market data, not trading advice.")


def story(records: list[dict], day: date) -> list:
    signals = signals_for_day(records, day)
    rows = measured(records, day)
    hour_rows = [r for r in (signal_result(s, "1h") for s in signals) if r]
    close_rows = [r for r in (signal_result(s, "close") for s in signals) if r]
    ranked = sorted(rows, key=lambda r: r["return_pct"], reverse=True)
    parts = [Paragraph(f"Unusual Options Scanner · Daily Report · {day:%A, %b %d, %Y}", STYLES["Title"]),
             Paragraph(f"Generated {datetime.now(ET):%Y-%m-%d %H:%M} ET. All times are US Eastern (ET). Each signal is scored as 1 contract bought at "
                       "the ask when alerted and sold at the highest price after the alert (best case).",
                       STYLES["Normal"]),
             Spacer(1, 10), *overview(rows, summarize(hour_rows), summarize(close_rows),
                                      measured(records, day, filtered=True), len(signals))]
    if not rows:
        return parts
    parts += [Spacer(1, 10), charts(rows), PageBreak()]
    for key, title, limit in GROUPINGS:
        parts += group_table(rows, key, title, limit)
    return parts + [PageBreak(), Paragraph(f"Best {TOP_N}", STYLES["Heading2"]), signal_table(ranked[:TOP_N]),
                     Paragraph(f"Worst {TOP_N}", STYLES["Heading2"]), signal_table(ranked[::-1][:TOP_N]),
                     PageBreak(), Paragraph(f"All measured signals ({len(rows)})", STYLES["Heading2"]),
                     signal_table(sorted(rows, key=lambda r: r["time"])), Spacer(1, 12),
                     Paragraph(METHOD, STYLES["Italic"])]


def footer(canvas, doc) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(GREY)
    canvas.drawRightString(doc.pagesize[0] - 0.5 * inch, 0.35 * inch, f"Page {doc.page}")
    canvas.restoreState()


def write_report(records: list[dict], day: date, path: str) -> str:
    """Write the day's PDF to `path` (creating its directory) and return the path."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    doc = SimpleDocTemplate(path, pagesize=landscape(letter), leftMargin=0.5 * inch, rightMargin=0.5 * inch,
                            topMargin=0.5 * inch, bottomMargin=0.5 * inch, title=f"Daily options report {day}")
    doc.build(story(records, day), onFirstPage=footer, onLaterPages=footer)
    return path


def report_path(data_dir: str, day: date) -> str:
    return os.path.join(data_dir, "reports", f"daily_report_{day.isoformat()}.pdf")


def main() -> None:
    day = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date.today()
    data_dir = os.getenv("DATA_DIR", "data/live")
    out = sys.argv[2] if len(sys.argv) > 2 else report_path(data_dir, day)
    print(write_report(AlertLog(os.path.join(data_dir, "alert_log.jsonl")).load(), day, out))


if __name__ == "__main__":
    main()
