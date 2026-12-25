#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a compact static chart for the user's selected BTCUSDT Replay entries.

The chart is intentionally restricted to the selected historical setups. It is
visualization-only: no Decision Engine, candidate, Entry, Stop or TP authority
is changed. Entry points are estimated OHLC fill proxies, not exchange fills.
"""
from __future__ import annotations

import csv
import io
import json
import math
import sys
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent
REPORT_JSON = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.json"
REPORT_CSV = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.csv"
OUTPUT_SVG = ROOT / "binance_replay_reports" / "BTCUSDT_SELECTED_ENTRY_CHART.svg"
SCHEMA = "SELECTED_ENTRY_CHART_1.0"
FOUR_HOURS_MS = 4 * 60 * 60 * 1000
FIFTEEN_MINUTES_MS = 15 * 60 * 1000
EIGHT_HOURS_MS = 8 * 60 * 60 * 1000

# One representative setup per probable episode, except the pre-03-Dec group
# intentionally retains its distinct clean TP1/TP2-winning episodes.
SELECTED = (
    {
        "setup_id": "REVERSAL:LONG:1796477399999",
        "group": "LONG · 05 DEC 2026 UTC",
        "selection_reason": "Earliest/lower Entry of the two candidates in one probable reversal episode; outcome remains unresolved within the 8H observation horizon.",
        "expected_side": "LONG",
        "date_policy": "2026-12-05",
    },
    {
        "setup_id": "REVERSAL:SHORT:1796813999999",
        "group": "SHORT · 09 DEC 2026 UTC",
        "selection_reason": "Reversal candidate selected over the same-day Trend candidate; preserve the observed Stop-before-TP1 outcome visibly.",
        "expected_side": "SHORT",
        "date_policy": "2026-12-09",
    },
    {
        "setup_id": "REVERSAL:SHORT:1796934599999",
        "group": "SHORT · 10 DEC 2026 UTC",
        "selection_reason": "Best of the repeated Early candidates in the same reversal episode: TP2 reached and higher candidate-time R/R than the earlier duplicate.",
        "expected_side": "SHORT",
        "date_policy": "2026-12-10",
    },
    {
        "setup_id": "REVERSAL:SHORT:1795768199999",
        "group": "SHORT · BEFORE 03 DEC 2026 UTC · 27 NOV",
        "selection_reason": "TP2-winning candidate from the 27-Nov probable episode; higher R/R than the later repeated TP2 candidate in the same episode.",
        "expected_side": "SHORT",
        "date_policy": "BEFORE_2026-12-03",
    },
    {
        "setup_id": "REVERSAL:SHORT:1796011199999",
        "group": "SHORT · BEFORE 03 DEC 2026 UTC · 30 NOV 04:14",
        "selection_reason": "Clean TP1 winner with the highest candidate-time R/R among the 30-Nov 04:00 probable-episode candidates.",
        "expected_side": "SHORT",
        "date_policy": "BEFORE_2026-12-03",
    },
    {
        "setup_id": "REVERSAL:SHORT:1796043599999",
        "group": "SHORT · BEFORE 03 DEC 2026 UTC · 30 NOV 13:44",
        "selection_reason": "Separate probable episode with a clean TP1 outcome; retained as a distinct setup, not merged into the earlier 30-Nov episode.",
        "expected_side": "SHORT",
        "date_policy": "BEFORE_2026-12-03",
    },
    {
        "setup_id": "REVERSAL:LONG:1797445799999",
        "group": "LONG · 16 DEC 2026 UTC",
        "selection_reason": "TP2-winning candidate from the 16-Dec probable episode.",
        "expected_side": "LONG",
        "date_policy": "2026-12-16",
    },
)


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _timestamp_ms(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return int(value)
        except (ValueError, OverflowError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def _fmt_price(value):
    number = _number(value)
    return "—" if number is None else f"{number:,.2f}"


def _find_selected_cases(cases):
    by_id = {}
    for case in cases:
        if not isinstance(case, dict):
            continue
        setup_id = str(case.get("setup_id") or "").strip()
        if setup_id:
            if setup_id in by_id:
                raise ValueError(f"Duplicate setup_id in Replay execution cases: {setup_id}")
            by_id[setup_id] = case

    selected = []
    for spec in SELECTED:
        case = by_id.get(spec["setup_id"])
        if case is None:
            raise ValueError(f"Selected setup is missing from latest Replay report: {spec['setup_id']}")
        if str(case.get("side") or "").upper() != spec["expected_side"]:
            raise ValueError(f"Selected setup side mismatch: {spec['setup_id']}")
        candidate_time = str(case.get("candidate_time_utc") or "")
        if spec["date_policy"] == "BEFORE_2026-12-03":
            if not candidate_time or candidate_time >= "2026-12-03T00:00:00":
                raise ValueError(f"Pre-cutoff setup does not precede 2026-12-03 UTC: {spec['setup_id']}")
        elif not candidate_time.startswith(spec["date_policy"]):
            raise ValueError(f"Selected setup UTC date mismatch: {spec['setup_id']}")
        selected.append({**spec, "case": case})
    return selected


def _outcome_label(case):
    outcome = str(case.get("outcome") or "").upper()
    if outcome == "TP2_REACHED_AFTER_TP1":
        return "TP2 REACHED"
    if outcome in {
        "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END",
        "TP1_REACHED_TP2_UNRESOLVED_DATA_GAP",
    }:
        return "TP1 REACHED · TP2 NOT REACHED"
    if outcome == "TP1_THEN_STOP_BEFORE_TP2":
        return "TP1 THEN STOP"
    if outcome == "STOP_BEFORE_TP1":
        return "STOP BEFORE TP1"
    if outcome.startswith("ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL"):
        return "UNRESOLVED · NO TP/SL IN 8H"
    if outcome.startswith("ENTRY_ZONE_TOUCHED_ESTIMATED_OPEN_AT_REPLAY_END"):
        return "OPEN AT REPLAY END"
    if "AMBIGUOUS" in outcome:
        return "AMBIGUOUS OHLC"
    return outcome or "OUTCOME UNKNOWN"


def _aggregate_4h_candles(csv_text):
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    required = {"close_time_ms", "replay_open", "replay_high", "replay_low", "replay_close"}
    if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
        raise ValueError("Replay CSV is missing required 15M OHLC columns.")
    candle_map = {}
    invalid_rows = 0
    for row in reader:
        close_ms = _timestamp_ms(row.get("close_time_ms"))
        if close_ms is None:
            close_ms = _timestamp_ms(row.get("time_utc"))
        prices = [_number(row.get(key)) for key in ("replay_open", "replay_high", "replay_low", "replay_close")]
        if close_ms is None or any(value is None for value in prices):
            invalid_rows += 1
            continue
        opened, high, low, closed = prices
        if min(opened, high, low, closed) <= 0 or high < max(opened, closed, low) or low > min(opened, closed, high):
            invalid_rows += 1
            continue
        open_ms = close_ms - FIFTEEN_MINUTES_MS + 1
        bucket_ms = (open_ms // FOUR_HOURS_MS) * FOUR_HOURS_MS
        candle = candle_map.get(bucket_ms)
        if candle is None:
            candle_map[bucket_ms] = {
                "time_ms": bucket_ms,
                "first_open_ms": open_ms,
                "last_close_ms": close_ms,
                "open": opened,
                "high": high,
                "low": low,
                "close": closed,
            }
        else:
            candle["high"] = max(candle["high"], high)
            candle["low"] = min(candle["low"], low)
            if open_ms < candle["first_open_ms"]:
                candle["first_open_ms"] = open_ms
                candle["open"] = opened
            if close_ms >= candle["last_close_ms"]:
                candle["last_close_ms"] = close_ms
                candle["close"] = closed
    if invalid_rows:
        raise ValueError(f"Replay CSV contains {invalid_rows} invalid OHLC rows; refusing partial selected chart.")
    return sorted(candle_map.values(), key=lambda item: item["time_ms"])


def _trade_times(case):
    entry_ms = _timestamp_ms(case.get("entry_time_ms") or case.get("entry_time_utc"))
    if entry_ms is None:
        raise ValueError(f"Missing estimated Entry timestamp for {case.get('setup_id')}")
    outcome = str(case.get("outcome") or "").upper()
    first_event = str(case.get("price_path_first_event") or "").upper()
    first_event_ms = _timestamp_ms(
        case.get("price_path_first_event_time_ms")
        or case.get("price_path_first_event_time_utc")
    )
    outcome_ms = _timestamp_ms(case.get("outcome_time_ms") or case.get("outcome_time_utc"))
    tp1_ms = first_event_ms if first_event == "TP1" else None
    stop_ms = first_event_ms if first_event == "STOP" else None
    tp2_ms = outcome_ms if outcome == "TP2_REACHED_AFTER_TP1" else None
    if tp2_ms is not None and tp1_ms is None:
        tp1_ms = first_event_ms or outcome_ms
    return entry_ms, tp1_ms, tp2_ms, stop_ms


def _selected_audit(selected, total_case_count, candle_count):
    rows = []
    for item in selected:
        case = item["case"]
        rows.append({
            "setup_id": item["setup_id"],
            "group": item["group"],
            "candidate_time_utc": case.get("candidate_time_utc"),
            "side": case.get("side"),
            "source": case.get("source"),
            "outcome": case.get("outcome"),
            "outcome_label": _outcome_label(case),
            "estimated_entry_price": case.get("estimated_fill_price"),
            "entry_zone": [case.get("entry_min"), case.get("entry_max")],
            "stop_loss": case.get("stop_loss"),
            "take_profit_1": case.get("take_profit_1"),
            "take_profit_2": case.get("take_profit_2"),
            "verified_fill": bool(case.get("verified_fill")),
            "selection_reason": item["selection_reason"],
        })
    return {
        "version": SCHEMA,
        "status": "READY",
        "diagnostic_only": True,
        "visualization_only": True,
        "source": "PERSISTED_REPLAY_JSON_EXECUTION_CASES_AND_FULL_15M_REPLAY_CSV",
        "unit_of_selection": "ONE_SELECTED_SETUP_PER_PROBABLE_EPISODE, EXCEPT DISTINCT PRE_CUTOFF TP1/TP2 EPISODES",
        "selected_entry_count": len(selected),
        "source_execution_case_count": total_case_count,
        "excluded_unselected_case_count": max(0, total_case_count - len(selected)),
        "candle_timeframe": "4H",
        "candle_count_in_source": candle_count,
        "verified_fill_count": sum(1 for item in selected if item["case"].get("verified_fill") is True),
        "entry_price_policy": "PERSISTED estimated_fill_price CONSERVATIVE OHLC PROXY; never described as verified exchange fill",
        "outcome_policy": "Historical closed-1M OHLC outcomes are shown as TP2, TP1-only, Stop-before-TP1 or unresolved. Planned TP/SL levels remain visible even when not reached.",
        "date_scope_policy": "Only the seven explicit setup IDs in SELECTED are plotted. No other Replay setup or calendar-day candle window is included.",
        "selected_cases": rows,
        "scope_note": (
            "This chart is a curated historical review view, not a live signal or proof of executable fills. "
            "A blue Entry marker is an estimated conservative OHLC fill proxy. Green/orange TP markers indicate "
            "recorded closed-1M OHLC touches; red Stop markers indicate the recorded Stop-first path. "
            "Dashed TP/SL levels are planned levels when no touch marker is present. Verified exchange fills: 0."
        ),
    }


def build_svg(selected, candles):
    if not selected:
        raise ValueError("No selected setups to plot.")
    width = 1800
    row_height = 238
    top = 112
    bottom = 90
    height = top + row_height * len(selected) + bottom
    plot_left, plot_right = 105.0, 1225.0
    plot_width = plot_right - plot_left
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" aria-labelledby="chartTitle chartDesc">',
        '<title id="chartTitle">BTCUSDT · selected historical Entry setups only</title>',
        '<desc id="chartDesc">Filtered 4H candlestick panels showing only the seven selected setups, their estimated Entry, planned Stop and TP levels, and recorded outcomes.</desc>',
        '<rect width="100%" height="100%" fill="#0b1728"/>',
        '<text x="105" y="42" fill="#f1f5f9" font-family="Segoe UI,Arial,sans-serif" font-size="27" font-weight="700">BTCUSDT Replay · Selected Entry Setups Only</text>',
        f'<text x="105" y="69" fill="#9fb0c5" font-family="Segoe UI,Arial,sans-serif" font-size="14">{len(selected)} selected entries · 4H candles · UTC · other setup dates excluded</text>',
        '<line x1="105" y1="88" x2="1755" y2="88" stroke="#293b53" stroke-width="1"/>',
    ]

    for index, item in enumerate(selected):
        case = item["case"]
        row_top = top + index * row_height
        row_bottom = row_top + row_height - 12
        entry_ms, tp1_ms, tp2_ms, stop_ms = _trade_times(case)
        entry_price = _number(case.get("estimated_fill_price"))
        entry_min = _number(case.get("entry_min"))
        entry_max = _number(case.get("entry_max"))
        stop_price = _number(case.get("stop_loss"))
        tp1_price = _number(case.get("take_profit_1"))
        tp2_price = _number(case.get("take_profit_2"))
        if any(value is None or value <= 0 for value in (entry_price, stop_price, tp1_price, tp2_price)):
            raise ValueError(f"Selected setup has missing Entry/SL/TP prices: {item['setup_id']}")
        if entry_min is None:
            entry_min = entry_price
        if entry_max is None:
            entry_max = entry_price

        event_times = [value for value in (tp1_ms, tp2_ms, stop_ms) if value is not None]
        window_start = entry_ms - 8 * 60 * 60 * 1000
        window_end = max([entry_ms + EIGHT_HOURS_MS] + event_times) + 2 * 60 * 60 * 1000
        panel_candles = [
            candle for candle in candles
            if candle["time_ms"] < window_end
            and candle["time_ms"] + FOUR_HOURS_MS > window_start
        ]
        if not panel_candles:
            raise ValueError(f"No 4H candle context for selected setup: {item['setup_id']}")

        prices = [
            value for candle in panel_candles for value in (candle["high"], candle["low"])
        ] + [entry_price, entry_min, entry_max, stop_price, tp1_price, tp2_price]
        min_price, max_price = min(prices), max(prices)
        pad = max((max_price - min_price) * 0.08, max_price * 0.0008)
        min_price -= pad
        max_price += pad
        plot_top = row_top + 48
        plot_bottom = row_top + 178
        plot_height = plot_bottom - plot_top
        span_ms = max(1, window_end - window_start)

        def x_pos(timestamp):
            return plot_left + (float(timestamp) - window_start) / span_ms * plot_width

        def y_pos(price):
            return plot_top + (max_price - float(price)) / (max_price - min_price) * plot_height

        svg.append(
            f'<rect x="24" y="{row_top:.1f}" width="1732" height="{row_bottom-row_top:.1f}" rx="9" fill="#101f33" stroke="#263b55" stroke-width="1"/>'
        )
        time_label = str(case.get("candidate_time_utc") or "").replace("T", " ").replace("+00:00", " UTC")[:23]
        status = _outcome_label(case)
        status_color = "#fb923c" if status == "TP2 REACHED" else "#34d399" if status.startswith("TP1 REACHED") else "#f87171" if status == "STOP BEFORE TP1" else "#fbbf24"
        title = f'{item["group"]} · {time_label} · {case.get("source")}'
        svg.append(
            f'<text x="52" y="{row_top+24}" fill="#e2e8f0" font-family="Segoe UI,Arial,sans-serif" font-size="16" font-weight="700">{escape(title)}</text>'
        )
        svg.append(
            f'<text x="1265" y="{row_top+24}" fill="{status_color}" font-family="Segoe UI,Arial,sans-serif" font-size="14" font-weight="700">{escape(status)}</text>'
        )

        # Price grid, independently scaled for this setup.
        for tick in range(4):
            y = plot_top + plot_height * tick / 3
            price = max_price - (max_price - min_price) * tick / 3
            svg.append(
                f'<line x1="{plot_left:.2f}" y1="{y:.2f}" x2="{plot_right:.2f}" y2="{y:.2f}" stroke="#293b53" stroke-width="0.8"/>'
            )
            svg.append(
                f'<text x="42" y="{y+4:.2f}" fill="#8fa4bd" font-family="Segoe UI,Arial,sans-serif" font-size="11">{price:,.0f}</text>'
            )

        step = plot_width / max(1, len(panel_candles))
        body_width = max(5.0, min(20.0, step * 0.58))
        for candle in panel_candles:
            x = x_pos(candle["time_ms"] + 2 * 60 * 60 * 1000)
            y_high, y_low = y_pos(candle["high"]), y_pos(candle["low"])
            y_open, y_close = y_pos(candle["open"]), y_pos(candle["close"])
            color = "#22c55e" if candle["close"] >= candle["open"] else "#ef4444"
            svg.append(
                f'<line x1="{x:.2f}" y1="{y_high:.2f}" x2="{x:.2f}" y2="{y_low:.2f}" stroke="{color}" stroke-width="1.5"/>'
            )
            svg.append(
                f'<rect x="{x-body_width/2:.2f}" y="{min(y_open,y_close):.2f}" width="{body_width:.2f}" height="{max(1.2,abs(y_open-y_close)):.2f}" fill="{color}" opacity="0.88"/>'
            )

        # Estimated Entry zone and planned price levels.
        zone_y1, zone_y2 = y_pos(entry_min), y_pos(entry_max)
        svg.append(
            f'<rect x="{plot_left:.2f}" y="{min(zone_y1,zone_y2):.2f}" width="{plot_width:.2f}" height="{max(1.0,abs(zone_y1-zone_y2)):.2f}" fill="#60a5fa" opacity="0.11"/>'
        )
        levels = [
            ("ENTRY", entry_price, "#60a5fa", "5 0"),
            ("SL", stop_price, "#f87171", "6 4"),
            ("TP1", tp1_price, "#34d399", "6 4"),
            ("TP2", tp2_price, "#fb923c", "6 4"),
        ]
        for label, price, color, dash in levels:
            y = y_pos(price)
            svg.append(
                f'<line x1="{plot_left:.2f}" y1="{y:.2f}" x2="{plot_right:.2f}" y2="{y:.2f}" stroke="{color}" stroke-width="1.4" stroke-dasharray="{dash}" opacity="0.9"/>'
            )

        # Entry triangle.
        entry_x, entry_y = x_pos(entry_ms), y_pos(entry_price)
        if str(case.get("side")).upper() == "LONG":
            points = f"{entry_x:.2f},{entry_y-8:.2f} {entry_x-7:.2f},{entry_y+6:.2f} {entry_x+7:.2f},{entry_y+6:.2f}"
        else:
            points = f"{entry_x-7:.2f},{entry_y-6:.2f} {entry_x+7:.2f},{entry_y-6:.2f} {entry_x:.2f},{entry_y+8:.2f}"
        svg.append(
            f'<polygon points="{points}" fill="#60a5fa" stroke="#dbeafe" stroke-width="0.8"><title>{escape(item["setup_id"])} · estimated Entry {_fmt_price(entry_price)}</title></polygon>'
        )

        # Mark only historical touches confirmed by the saved 1M outcome path.
        if tp1_ms is not None:
            x, y = x_pos(tp1_ms), y_pos(tp1_price)
            svg.append(
                f'<circle cx="{x:.2f}" cy="{y:.2f}" r="6" fill="#34d399" stroke="#d1fae5" stroke-width="1"><title>TP1 recorded touch</title></circle>'
            )
        if tp2_ms is not None:
            x, y = x_pos(tp2_ms), y_pos(tp2_price)
            svg.append(
                f'<rect x="{x-6:.2f}" y="{y-6:.2f}" width="12" height="12" fill="#fb923c" stroke="#ffedd5" stroke-width="1"><title>TP2 recorded touch</title></rect>'
            )
        if stop_ms is not None:
            x, y = x_pos(stop_ms), y_pos(stop_price)
            svg.append(
                f'<path d="M{x-6:.2f},{y-6:.2f} L{x+6:.2f},{y+6:.2f} M{x+6:.2f},{y-6:.2f} L{x-6:.2f},{y+6:.2f}" stroke="#f87171" stroke-width="3"><title>Stop recorded before TP1</title></path>'
            )

        # Right-hand price card.
        info = [
            ("ENTRY est.", f'{_fmt_price(entry_price)}  [{_fmt_price(entry_min)}–{_fmt_price(entry_max)}]', "#60a5fa"),
            ("SL", _fmt_price(stop_price), "#f87171"),
            ("TP1", _fmt_price(tp1_price) + ("  ✓" if tp1_ms is not None else "  planned"), "#34d399"),
            ("TP2", _fmt_price(tp2_price) + ("  ✓" if tp2_ms is not None else "  planned"), "#fb923c"),
        ]
        for j, (label, value, color) in enumerate(info):
            y = row_top + 58 + j * 25
            svg.append(
                f'<text x="1265" y="{y}" fill="#9fb0c5" font-family="Segoe UI,Arial,sans-serif" font-size="11">{escape(label)}</text>'
            )
            svg.append(
                f'<text x="1360" y="{y}" fill="{color}" font-family="Segoe UI,Arial,sans-serif" font-size="12" font-weight="700">{escape(value)}</text>'
            )

        # UTC labels for the isolated window; no candles from unselected dates are drawn.
        for tick in range(5):
            timestamp = window_start + span_ms * tick / 4
            x = x_pos(timestamp)
            label = datetime.fromtimestamp(timestamp / 1000.0, tz=timezone.utc).strftime("%d %b %H:%M")
            svg.append(
                f'<text x="{x-26:.2f}" y="{row_top+197}" fill="#8fa4bd" font-family="Segoe UI,Arial,sans-serif" font-size="10">{escape(label)}</text>'
            )

    legend_y = height - 45
    legend_items = [
        ("#60a5fa", "triangle", "Estimated Entry"),
        ("#f87171", "line", "Stop"),
        ("#34d399", "circle", "TP1 touched"),
        ("#fb923c", "square", "TP2 touched"),
        ("#8fa4bd", "candle", "4H candles"),
    ]
    x = 105
    for color, shape, label in legend_items:
        if shape == "triangle":
            svg.append(f'<polygon points="{x},{legend_y-7} {x-6},{legend_y+5} {x+6},{legend_y+5}" fill="{color}"/>')
        elif shape == "line":
            svg.append(f'<line x1="{x-7}" y1="{legend_y}" x2="{x+7}" y2="{legend_y}" stroke="{color}" stroke-width="2"/>')
        elif shape == "circle":
            svg.append(f'<circle cx="{x}" cy="{legend_y}" r="5" fill="{color}"/>')
        elif shape == "square":
            svg.append(f'<rect x="{x-5}" y="{legend_y-5}" width="10" height="10" fill="{color}"/>')
        else:
            svg.append(f'<line x1="{x}" y1="{legend_y-7}" x2="{x}" y2="{legend_y+7}" stroke="{color}" stroke-width="2"/>')
            svg.append(f'<rect x="{x-3}" y="{legend_y-3}" width="6" height="6" fill="{color}"/>')
        svg.append(
            f'<text x="{x+15}" y="{legend_y+4}" fill="#e2e8f0" font-family="Segoe UI,Arial,sans-serif" font-size="12">{escape(label)}</text>'
        )
        x += 300

    note = (
        "Only the seven selected setup IDs are shown; all other setups and date windows are excluded. "
        "Entry is the estimated conservative OHLC fill proxy, not a verified exchange fill. "
        "TP1/TP2/Stop markers are recorded closed-1M OHLC outcomes; unmarked TP/SL lines are planned levels. "
        "No live-entry instruction. Verified exchange fills: 0."
    )
    svg.append(
        f'<text x="105" y="{height-17}" fill="#9fb0c5" font-family="Segoe UI,Arial,sans-serif" font-size="11">{escape(note)}</text>'
    )
    svg.append("</svg>")
    text = "".join(svg)
    ET.fromstring(text)
    return text


def _self_test():
    ids = [item["setup_id"] for item in SELECTED]
    assert len(ids) == len(set(ids)) == 7
    assert sum(1 for item in SELECTED if item["date_policy"] == "BEFORE_2026-12-03") == 3
    assert _outcome_label({"outcome": "TP2_REACHED_AFTER_TP1"}) == "TP2 REACHED"
    assert _outcome_label({"outcome": "STOP_BEFORE_TP1"}) == "STOP BEFORE TP1"
    assert _outcome_label({"outcome": "ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL_WITHIN_HORIZON"}) == "UNRESOLVED · NO TP/SL IN 8H"
    sample = '<svg xmlns="http://www.w3.org/2000/svg"><text>test</text></svg>'
    assert ET.fromstring(sample).tag.endswith("svg")
    print("Selected Entry chart self-test: PASS")


def main():
    if "--self-test" in sys.argv:
        _self_test()
        return
    if not REPORT_JSON.exists() or not REPORT_CSV.exists():
        raise FileNotFoundError("Latest Replay JSON/CSV is missing.")
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    cases = execution.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("Replay execution cases must be a list.")
    selected = _find_selected_cases(cases)
    csv_text = REPORT_CSV.read_text(encoding="utf-8")
    candles = _aggregate_4h_candles(csv_text)
    svg_text = build_svg(selected, candles)
    OUTPUT_SVG.write_text(svg_text, encoding="utf-8", newline="\n")

    audit = _selected_audit(selected, len(cases), len(candles))
    audits = report.setdefault("research_audits", {})
    audits["selected_entry_chart_audit"] = audit
    REPORT_JSON.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(
        f"Selected Entry chart: {len(selected)} setups; "
        f"{audit['verified_fill_count']} verified fills; SVG={OUTPUT_SVG.name}"
    )


if __name__ == "__main__":
    main()
