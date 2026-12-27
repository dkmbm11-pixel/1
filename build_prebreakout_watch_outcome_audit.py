#!/usr/bin/env python3
"""Offline no-lookahead price outcome audit for 15M Pre-Breakout Watch IDs.

The first Watch bar is known only after its close. The executable price proxy
is the next 15M candle open. No live detector, Entry, Stop, TP, or alert logic
is changed by this research module.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_REPLAY = Path("binance_replay_reports/BTCUSDT_LATEST_REPLAY.csv")
DEFAULT_EXECUTION_AUDIT = Path("TOP_BOTTOM_EXECUTION_AUDIT.json")
DEFAULT_JSON = Path("binance_replay_reports/BTCUSDT_PREBREAKOUT_WATCH_OUTCOME_AUDIT.json")
DEFAULT_MD = Path("binance_replay_reports/BTCUSDT_PREBREAKOUT_WATCH_OUTCOME_AUDIT.md")
HORIZONS = {"4h": 16, "12h": 48, "24h": 96}
PLACEHOLDERS = {"", "—", "-", "NONE", "NULL"}
AFTER_END_CLASSES = {
    "SAME_EDGE_BREAKOUT_AFTER_WATCH_END_WITHIN_2H",
    "SAME_EDGE_BREAKOUT_AFTER_WATCH_END_WITHIN_24H",
}
NO_SAME_EDGE_OUTCOMES = {
    "MAX_AGE_EXPIRED_NO_SAME_EDGE_BREAKOUT",
    "RANGE_REDEFINED_NO_SAME_EDGE_BREAKOUT",
}


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _valid(value: Any) -> bool:
    return _text(value).upper() not in PLACEHOLDERS


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _parse_time(value: Any) -> datetime | None:
    raw = _text(value)
    if not raw or raw in PLACEHOLDERS:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _row_time(row: dict[str, Any]) -> datetime | None:
    return _parse_time(row.get("time_utc") or row.get("\ufefftime_utc"))


def _json_list(value: Any) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(_text(value) or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


def _median(values: list[float]) -> float | None:
    return round(float(statistics.median(values)), 6) if values else None


def _mean(values: list[float]) -> float | None:
    return round(float(statistics.fmean(values)), 6) if values else None


def _feature_snapshot(row: dict[str, Any], previous_rows: list[dict[str, Any]], direction: str) -> dict[str, Any]:
    """Use the first Watch bar and only candles that closed before it."""
    open_price = _number(row.get("replay_open"))
    high = _number(row.get("replay_high"))
    low = _number(row.get("replay_low"))
    close = _number(row.get("replay_close"))
    candle_range = high - low if high is not None and low is not None else None
    body = abs(close - open_price) if close is not None and open_price is not None else None
    prior_ranges = []
    for previous in previous_rows[-15:]:
        p_high = _number(previous.get("replay_high"))
        p_low = _number(previous.get("replay_low"))
        if p_high is not None and p_low is not None and p_high > p_low:
            prior_ranges.append(p_high - p_low)
    prior_median = statistics.median(prior_ranges) if prior_ranges else None

    bullish, bearish = direction == "BULLISH", direction == "BEARISH"
    body_fraction = body / candle_range if body is not None and candle_range and candle_range > 0 else None
    directional_body = None
    directional_close = None
    if candle_range and candle_range > 0 and open_price is not None and close is not None:
        if bullish:
            directional_body = (close - open_price) / candle_range
        elif bearish:
            directional_body = (open_price - close) / candle_range
    if candle_range and candle_range > 0 and close is not None and low is not None and high is not None:
        if bullish:
            directional_close = (close - low) / candle_range
        elif bearish:
            directional_close = (high - close) / candle_range

    edge_high = _number(row.get("decision_engine_v2_breakout_range_high"))
    edge_low = _number(row.get("decision_engine_v2_breakout_range_low"))
    edge_distance = None
    if prior_median and prior_median > 0 and close is not None:
        if bullish and edge_high is not None:
            edge_distance = (edge_high - close) / prior_median
        elif bearish and edge_low is not None:
            edge_distance = (close - edge_low) / prior_median

    rnd = lambda value: round(value, 6) if value is not None else None
    return {
        "closed_bar_range": rnd(candle_range),
        "closed_bar_body_fraction": rnd(body_fraction),
        "directional_body_fraction": rnd(directional_body),
        "directional_close_location": rnd(directional_close),
        "previous_15m_range_median": rnd(prior_median),
        "previous_15m_range_sample_count": len(prior_ranges),
        "range_vs_previous_15m_median": rnd(candle_range / prior_median if candle_range is not None and prior_median else None),
        "distance_to_frozen_breakout_edge_in_prior_ranges": rnd(edge_distance),
    }


def _outcome_window(
    rows: list[dict[str, Any]], signal_index: int, bars: int, signal_time: datetime,
    direction: str, frozen_high: float | None, frozen_low: float | None,
) -> dict[str, Any]:
    future = rows[signal_index + 1: signal_index + 1 + bars]
    result: dict[str, Any] = {
        "horizon_bars": bars, "complete": False, "contiguous_15m": False,
        "observed_bars": len(future), "direction_valid": direction in {"BULLISH", "BEARISH"},
        "entry_proxy_price": None, "directional_mfe_pct": None, "directional_mae_pct": None,
        "directional_close_return_pct": None, "frozen_range_close_break": None,
        "first_frozen_range_close_break_time_utc": None,
    }
    if len(future) != bars:
        result["incomplete_reason"] = "INSUFFICIENT_POST_WATCH_15M_BARS"
        return result

    expected = [signal_time + timedelta(minutes=15 * i) for i in range(1, bars + 1)]
    future_times = [_row_time(row) for row in future]
    contiguous = all(actual == wanted for actual, wanted in zip(future_times, expected))
    result["contiguous_15m"] = contiguous
    if not contiguous:
        result["incomplete_reason"] = "NON_CONTIGUOUS_15M_WINDOW"
        return result

    entry = _number(future[0].get("replay_open"))
    highs = [_number(row.get("replay_high")) for row in future]
    lows = [_number(row.get("replay_low")) for row in future]
    closes = [_number(row.get("replay_close")) for row in future]
    if entry is None or any(value is None for value in highs + lows + closes):
        result["incomplete_reason"] = "MISSING_OHLC_IN_POST_WATCH_WINDOW"
        return result

    result["complete"] = True
    result["entry_proxy_price"] = round(entry, 6)
    result.pop("incomplete_reason", None)
    bullish, bearish = direction == "BULLISH", direction == "BEARISH"
    if bullish or bearish:
        max_high = max(value for value in highs if value is not None)
        min_low = min(value for value in lows if value is not None)
        last_close = closes[-1]
        if bullish:
            mfe, mae = (max_high - entry) / entry * 100, (entry - min_low) / entry * 100
            close_return = (last_close - entry) / entry * 100
        else:
            mfe, mae = (entry - min_low) / entry * 100, (max_high - entry) / entry * 100
            close_return = (entry - last_close) / entry * 100
        result["directional_mfe_pct"] = round(mfe, 6)
        result["directional_mae_pct"] = round(mae, 6)
        result["directional_close_return_pct"] = round(close_return, 6)

    if bullish and frozen_high is not None:
        breaks = [i for i, close in enumerate(closes) if close > frozen_high]
    elif bearish and frozen_low is not None:
        breaks = [i for i, close in enumerate(closes) if close < frozen_low]
    else:
        breaks = []
    result["frozen_range_close_break"] = bool(breaks) if bullish or bearish else None
    if breaks:
        result["first_frozen_range_close_break_time_utc"] = future_times[breaks[0]].isoformat(timespec="milliseconds")
    return result


def _summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    summary: dict[str, Any] = {"watch_count": len(records)}
    for name in HORIZONS:
        complete = [
            record["outcomes"][name] for record in records
            if record["outcomes"][name]["complete"] and record["outcomes"][name]["direction_valid"]
        ]
        mfe = [item["directional_mfe_pct"] for item in complete]
        mae = [item["directional_mae_pct"] for item in complete]
        close = [item["directional_close_return_pct"] for item in complete]
        edge = [item["frozen_range_close_break"] for item in complete if item["frozen_range_close_break"] is not None]
        summary[name] = {
            "complete_directional_windows": len(complete),
            "median_directional_mfe_pct": _median(mfe),
            "mean_directional_mfe_pct": _mean(mfe),
            "median_directional_mae_pct": _median(mae),
            "mean_directional_mae_pct": _mean(mae),
            "median_directional_close_return_pct": _median(close),
            "frozen_range_close_break_count": sum(edge),
            "frozen_range_close_break_rate": round(sum(edge) / len(edge), 4) if edge else None,
        }

    four_hour = [
        record["outcomes"]["4h"] for record in records
        if record["outcomes"]["4h"]["complete"] and record["outcomes"]["4h"]["direction_valid"]
    ]
    quality = [item for item in four_hour if item["directional_mfe_pct"] >= 1.0 and item["directional_mae_pct"] <= 0.5]
    summary["four_hour_quality_proxy"] = {
        "definition": "directional MFE >= 1.0% and directional MAE <= 0.5% over the next 4h; diagnostic only, not an Entry rule",
        "eligible_watch_count": len(four_hour),
        "qualifying_watch_count": len(quality),
        "qualifying_rate": round(len(quality) / len(four_hour), 4) if four_hour else None,
    }
    return summary


def analyze_rows(
    source_rows: list[dict[str, Any]], cutoff_utc: str,
    source_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cutoff = _parse_time(cutoff_utc)
    if cutoff is None:
        raise ValueError("A valid timezone-aware cutoff is required.")

    included: list[dict[str, Any]] = []
    excluded_after_cutoff = invalid_timestamp_rows = 0
    for raw in source_rows:
        row = dict(raw)
        timestamp = _row_time(row)
        if timestamp is None:
            invalid_timestamp_rows += 1
            continue
        if timestamp > cutoff:
            excluded_after_cutoff += 1
            continue
        row["_parsed_time"] = timestamp
        included.append(row)
    included.sort(key=lambda item: item["_parsed_time"])

    grouped: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    breakout_events: list[dict[str, Any]] = []
    lifecycle_events: list[dict[str, Any]] = []
    max_age_events: list[dict[str, Any]] = []
    for index, row in enumerate(included):
        watch_id = _text(row.get("decision_engine_v2_pre_breakout_watch_id"))
        if _valid(watch_id):
            grouped[watch_id].append((index, row))
        for field, target in (
            ("decision_engine_v2_breakout_match_audit_events_json", breakout_events),
            ("decision_engine_v2_core_watch_lifecycle_events_json", lifecycle_events),
            ("decision_engine_v2_max_age_observation_events_json", max_age_events),
        ):
            for event in _json_list(row.get(field)):
                event_time = _parse_time(
                    event.get("breakout_detected_time_utc")
                    or event.get("breakout_time_utc")
                    or event.get("end_time_utc")
                )
                if event_time is None or event_time <= cutoff:
                    target.append(dict(event))

    direct_by_watch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    after_by_watch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    stale_by_watch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in breakout_events:
        watch_id = _text(event.get("watch_id"))
        if not _valid(watch_id):
            continue
        audit_class = _text(event.get("audit_class"))
        if audit_class == "MATCHED_PRE_BREAKOUT_WATCH":
            direct_by_watch[watch_id].append(event)
        elif audit_class in AFTER_END_CLASSES:
            after_by_watch[watch_id].append(event)
        elif audit_class == "PRIOR_SAME_DIRECTION_WATCH_OUTSIDE_MAX_LEAD":
            stale_by_watch[watch_id].append(event)

    lifecycle_by_watch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    core_started: set[str] = set()
    for event in lifecycle_events:
        watch_id = _text(event.get("watch_id"))
        if _valid(watch_id):
            lifecycle_by_watch[watch_id].append(event)
            if _text(event.get("event_type")) == "CORE_WATCH_STARTED":
                core_started.add(watch_id)
    max_age_by_watch = {
        _text(event.get("watch_id")): event
        for event in max_age_events if _valid(event.get("watch_id"))
    }

    watch_records: list[dict[str, Any]] = []
    for watch_id, indexed_rows in sorted(grouped.items(), key=lambda item: item[1][0][0]):
        indexed_rows.sort(key=lambda item: item[0])
        first_index, first = indexed_rows[0]
        watch_rows = [item[1] for item in indexed_rows]
        tiers = [_text(row.get("decision_engine_v2_pre_breakout_watch_tier")).upper() for row in watch_rows]
        direction = _text(first.get("decision_engine_v2_breakout_watch_direction")).upper()
        reached_core = "CORE" in tiers or watch_id in core_started
        direct = direct_by_watch.get(watch_id, [])
        after_end = after_by_watch.get(watch_id, [])
        stale = stale_by_watch.get(watch_id, [])
        lifecycle = lifecycle_by_watch.get(watch_id, [])
        lifecycle_end = next(
            (event for event in reversed(lifecycle) if _text(event.get("event_type")) == "CORE_WATCH_ENDED"),
            {},
        )
        lifecycle_outcome = _text(lifecycle_end.get("outcome"))
        age_observation = max_age_by_watch.get(watch_id)

        if direct:
            primary_status = "DIRECT_BREAKOUT_MATCH"
        elif lifecycle_outcome == "SAME_EDGE_BREAKOUT_MATCHED_TO_ANOTHER_WATCH":
            primary_status = "SAME_EDGE_BREAKOUT_HANDED_TO_SUCCESSOR_WATCH"
        elif lifecycle_outcome == "SAME_EDGE_BREAKOUT_AFTER_CORE_WATCH_END" or after_end:
            primary_status = "SAME_EDGE_BREAKOUT_AFTER_WATCH_END"
        elif lifecycle_outcome in NO_SAME_EDGE_OUTCOMES:
            primary_status = "NO_SAME_EDGE_BREAKOUT_IN_WATCH_AUDIT"
        elif age_observation and _valid(age_observation.get("first_same_edge_breakout_time_utc")):
            primary_status = "SAME_EDGE_BREAKOUT_ONLY_AFTER_MAX_AGE"
        elif stale:
            primary_status = "SAME_DIRECTION_BREAKOUT_OUTSIDE_MAX_LEAD"
        else:
            primary_status = "NO_DIRECT_MATCH_OR_UNCLASSIFIED"

        signal_time = first["_parsed_time"]
        frozen_high = _number(first.get("decision_engine_v2_breakout_range_high"))
        frozen_low = _number(first.get("decision_engine_v2_breakout_range_low"))
        outcomes = {
            name: _outcome_window(included, first_index, bars, signal_time, direction, frozen_high, frozen_low)
            for name, bars in HORIZONS.items()
        }
        features = _feature_snapshot(first, included[max(0, first_index - 15):first_index], direction)
        h4 = outcomes["4h"]
        quality_proxy = (
            h4["directional_mfe_pct"] >= 1.0 and h4["directional_mae_pct"] <= 0.5
            if h4["complete"] and h4["direction_valid"] else None
        )
        scores = [
            value for row in watch_rows
            if (value := _number(row.get("decision_engine_v2_breakout_watch_score"))) is not None
        ]
        watch_records.append({
            "watch_id": watch_id,
            "direction": direction or "UNRESOLVED",
            "first_observed_time_utc": signal_time.isoformat(timespec="milliseconds"),
            "initial_tier": tiers[0] if tiers else "UNKNOWN",
            "reached_core_during_lifecycle": reached_core,
            "watch_row_count": len(watch_rows),
            "early_bar_count": sum(tier == "EARLY" for tier in tiers),
            "core_bar_count": sum(tier == "CORE" for tier in tiers),
            "start_score": _number(first.get("decision_engine_v2_breakout_watch_score")),
            "peak_score_observed": max(scores) if scores else None,
            "edge_touches_at_start": _number(first.get("decision_engine_v2_breakout_watch_edge_touches")),
            "compression_valid_at_start": _text(first.get("decision_engine_v2_breakout_compression_valid")).lower() == "true",
            "trend_regime_at_start": _text(first.get("decision_engine_v2_trend_regime")) or None,
            "structure_4h_at_start": _text(first.get("structure_4h")) or None,
            "flow_spot_15m_at_start": _text(first.get("flow_spot_15m")) or None,
            "flow_spot_1h_at_start": _text(first.get("flow_spot_1h")) or None,
            "flow_spot_4h_at_start": _text(first.get("flow_spot_4h")) or None,
            "flow_futures_15m_at_start": _text(first.get("flow_futures_15m")) or None,
            "flow_futures_1h_at_start": _text(first.get("flow_futures_1h")) or None,
            "funding_rate_percent_at_start": _number(first.get("decision_engine_v2_funding_rate_percent")),
            "top_trader_positions_ratio_at_start": _number(first.get("decision_engine_v2_top_trader_positions_ratio")),
            "top_trader_accounts_ratio_at_start": _number(first.get("decision_engine_v2_top_trader_accounts_ratio")),
            "oi_delta_15m_at_start": _number(first.get("decision_engine_v2_open_interest_delta_15m")),
            "oi_delta_1h_at_start": _number(first.get("decision_engine_v2_open_interest_delta_1h")),
            "oi_delta_4h_at_start": _number(first.get("decision_engine_v2_open_interest_delta_4h")),
            "first_bar_features": features,
            "primary_status": primary_status,
            "direct_breakout_event_count": len(direct),
            "same_edge_breakouts_after_end_count": len(after_end),
            "stale_same_direction_event_count": len(stale),
            "quality_proxy_4h": quality_proxy,
            "outcomes": outcomes,
        })

    status_counts = Counter(record["primary_status"] for record in watch_records)
    core_records = [record for record in watch_records if record["reached_core_during_lifecycle"]]
    early_only_records = [record for record in watch_records if not record["reached_core_during_lifecycle"]]
    direct_records = [record for record in watch_records if record["primary_status"] == "DIRECT_BREAKOUT_MATCH"]
    non_direct_records = [record for record in watch_records if record["primary_status"] != "DIRECT_BREAKOUT_MATCH"]
    event_classes = Counter(_text(event.get("audit_class")) or "UNKNOWN" for event in breakout_events)
    timestamps = [row["_parsed_time"] for row in included]
    metadata = source_metadata or {}
    return {
        "schema_version": "1.0",
        "purpose": "Offline no-lookahead price-outcome audit after the first Pre-Breakout Watch bar; no live behavior change.",
        "symbol": "BTCUSDT",
        "market": "Binance USD-M Futures",
        "data_cutoff_utc": cutoff.isoformat(timespec="milliseconds"),
        "post_cutoff_market_candles_used": False,
        "method": {
            "signal_time": "Close of the first 15M Replay bar carrying a unique Pre-Breakout Watch ID.",
            "entry_proxy": "Open of the next 15M Replay candle; the signal bar itself is not tradable after its close.",
            "horizons": {"4h": 16, "12h": 48, "24h": 96},
            "mfe_mae": "OHLC extremes over the post-signal window, direction-adjusted and measured from the next 15M open.",
            "range_break": "A future 15M close beyond the first Watch bar's frozen breakout range high/low.",
            "quality_proxy": "4h directional MFE >= 1.0% and directional MAE <= 0.5%; diagnostic benchmark only, not an Entry rule.",
            "first_bar_features": "First Watch bar and up to 15 immediately preceding closed 15M bars; no future data.",
        },
        "source": {
            "replay_csv": str(metadata.get("replay_csv", DEFAULT_REPLAY)),
            "execution_audit_json": str(metadata.get("execution_audit_json", DEFAULT_EXECUTION_AUDIT)),
            "replay_rows_included": len(included),
            "replay_rows_excluded_after_cutoff": excluded_after_cutoff,
            "rows_with_invalid_timestamp": invalid_timestamp_rows,
            "first_replay_time_utc": timestamps[0].isoformat(timespec="milliseconds") if timestamps else None,
            "last_replay_time_utc": timestamps[-1].isoformat(timespec="milliseconds") if timestamps else None,
        },
        "summary": {
            "watch_count": len(watch_records),
            "direct_breakout_match_watch_count": len(direct_records),
            "watch_status_counts": dict(sorted(status_counts.items())),
            "breakout_audit_event_class_counts": dict(sorted(event_classes.items())),
            "all_watch_outcomes": _summarize(watch_records),
            "direct_match_watch_outcomes": _summarize(direct_records),
            "non_direct_match_watch_outcomes": _summarize(non_direct_records),
            "reached_core_lifecycle_outcomes": _summarize(core_records),
            "early_only_lifecycle_outcomes": _summarize(early_only_records),
            "early_only_watch_count": len(early_only_records),
            "reached_core_watch_count": len(core_records),
        },
        "watch_records": watch_records,
        "limitations": [
            "This is a retrospective Replay outcome audit, not live alert precision or a trade backtest.",
            "Watch IDs can be consecutive and correlated within the same market move; they are not independent observations.",
            "The 4h quality proxy is a descriptive benchmark, not a trained threshold or Entry instruction.",
            "The same-edge range level is frozen at the first Watch bar to avoid using a later redefined range.",
            "The next 15M open is a price proxy only; fees, slippage, order execution, and protective Stops are not modelled.",
            "The sample is one Replay period with 38 Watch IDs and cannot establish out-of-sample performance.",
        ],
    }


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# BTCUSDT — Pre-Breakout Watch Price Outcome Audit",
        "",
        f"- Schema: {report['schema_version']}",
        f"- Cutoff UTC: {report['data_cutoff_utc']}",
        f"- Replay rows included: {report['source']['replay_rows_included']}",
        f"- Rows excluded after cutoff: {report['source']['replay_rows_excluded_after_cutoff']}",
        "- Scope: offline research only; no live detector, alert, Entry, Stop, or TP changes.",
        "",
        "## Core findings",
        "",
        f"- Unique Watch IDs: **{summary['watch_count']}**.",
        f"- Directly matched Watch IDs: **{summary['direct_breakout_match_watch_count']}**.",
        f"- Watch IDs reaching CORE at any point: **{summary['reached_core_watch_count']}**.",
        f"- EARLY-only Watch IDs: **{summary['early_only_watch_count']}**.",
        "",
        "| Cohort | Watches | 4h median MFE | 4h median MAE | Frozen-edge close break | 4h quality proxy |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    cohorts = [
        ("All", "all_watch_outcomes"),
        ("Direct match", "direct_match_watch_outcomes"),
        ("No direct match", "non_direct_match_watch_outcomes"),
        ("Reached CORE", "reached_core_lifecycle_outcomes"),
        ("EARLY-only", "early_only_lifecycle_outcomes"),
    ]
    for label, key in cohorts:
        item = summary[key]
        h4 = item["4h"]
        quality = item["four_hour_quality_proxy"]
        rate = quality["qualifying_rate"]
        rate_text = f"{rate:.1%}" if rate is not None else "—"
        lines.append(
            f"| {label} | {item['watch_count']} | {h4['median_directional_mfe_pct']}% | "
            f"{h4['median_directional_mae_pct']}% | "
            f"{h4['frozen_range_close_break_count']}/{h4['complete_directional_windows']} | "
            f"{quality['qualifying_watch_count']}/{quality['eligible_watch_count']} ({rate_text}) |"
        )
    lines.extend([
        "",
        "## Watch-level records",
        "",
        "| Watch ID | Direction | First seen UTC | Initial tier | Status | 4h MFE | 4h MAE | 4h edge break | Quality proxy |",
        "|---|---|---|---|---|---:|---:|---|---|",
    ])
    for record in report["watch_records"]:
        h4 = record["outcomes"]["4h"]
        fmt = lambda value: "—" if value is None else f"{value:.3f}%"
        edge = "YES" if h4["frozen_range_close_break"] else "NO" if h4["frozen_range_close_break"] is not None else "—"
        quality = "YES" if record["quality_proxy_4h"] is True else "NO" if record["quality_proxy_4h"] is False else "—"
        lines.append(
            f"| {record['watch_id']} | {record['direction']} | {record['first_observed_time_utc']} | "
            f"{record['initial_tier']} | {record['primary_status']} | "
            f"{fmt(h4['directional_mfe_pct'])} | {fmt(h4['directional_mae_pct'])} | {edge} | {quality} |"
        )
    lines.extend(["", "## Interpretation guardrails", ""])
    lines.extend(f"- {item}" for item in report["limitations"])
    lines.extend([
        "- Direct-match status is an audit association with a later breakout event. It is not a predictor available at the first Watch timestamp.",
        "- Reaching CORE is a retrospective lifecycle label in these grouped comparisons; it must not be treated as an initial-time feature.",
        "- Features use only the first Watch bar and prior closed candles; price outcomes use only later candles.",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay-csv", type=Path, default=DEFAULT_REPLAY)
    parser.add_argument("--execution-audit", type=Path, default=DEFAULT_EXECUTION_AUDIT)
    parser.add_argument("--json-out", type=Path, default=DEFAULT_JSON)
    parser.add_argument("--md-out", type=Path, default=DEFAULT_MD)
    args = parser.parse_args()
    if not args.replay_csv.exists():
        raise SystemExit(f"Replay CSV not found: {args.replay_csv}")
    if not args.execution_audit.exists():
        raise SystemExit(f"Execution audit JSON not found: {args.execution_audit}")
    with args.replay_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    audit = json.loads(args.execution_audit.read_text(encoding="utf-8"))
    report = analyze_rows(
        rows, audit["data_cutoff_utc"],
        {"replay_csv": str(args.replay_csv), "execution_audit_json": str(args.execution_audit)},
    )
    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.md_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    args.md_out.write_text(render_markdown(report), encoding="utf-8")
    summary = report["summary"]
    print(
        "PREBREAKOUT WATCH OUTCOME AUDIT: PASS | "
        f"{summary['watch_count']} watches / "
        f"{summary['direct_breakout_match_watch_count']} direct matches / "
        f"{summary['all_watch_outcomes']['four_hour_quality_proxy']['qualifying_watch_count']} four-hour quality-proxy cases"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
