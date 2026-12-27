#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build descriptive, no-lookahead diagnostics for the BTC top/bottom audit.

This script does not recalculate signals or simulate trades. It only groups the
existing, cutoff-bounded TOP_BOTTOM_EXECUTION_AUDIT.json outcomes so candidate
confirmation quality can be reviewed separately from post-Entry performance.
"""
from __future__ import annotations

import argparse
import json
import math
import random
from datetime import datetime, timezone, timedelta
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


TP1_OUTCOMES = {
    "TP2_REACHED_AFTER_TP1",
    "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
    "TP1_REACHED_TP2_UNREACHED_HORIZON_TRUNCATED",
    "TP1_THEN_STOP_BEFORE_TP2",
}
TP2_OUTCOMES = {"TP2_REACHED_AFTER_TP1"}
STOP_BEFORE_TP1_OUTCOMES = {"STOP_BEFORE_TP1"}
NO_BARRIER_OUTCOMES = {
    "NO_TP1_OR_STOP_WITHIN_HORIZON",
    "NO_TP1_OR_STOP_HORIZON_TRUNCATED",
}
STOP_BUFFERS = (1.0, 2.0, 3.0)


def _count_bucket(value: Any, *, upper: int) -> str:
    if value is None:
        return "missing"
    try:
        number = int(value)
    except (TypeError, ValueError):
        return "missing"
    if number < 0:
        return "missing"
    if number >= upper:
        return f"{upper}+"
    return str(number)


def _attempt_bucket(episode: dict[str, Any]) -> str:
    return _count_bucket(episode.get("micro_break_attempts"), upper=3)


def _reclaim_bucket(episode: dict[str, Any]) -> str:
    return _count_bucket(episode.get("reclaim_count"), upper=2)


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 6)


def _wilson_interval(successes: int, total: int) -> dict[str, float] | None:
    """95% Wilson score interval; useful for showing small-sample uncertainty."""
    if total <= 0:
        return None
    z = 1.959963984540054
    p = successes / total
    z2 = z * z
    denominator = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denominator
    margin = (
        z * math.sqrt((p * (1.0 - p) / total) + (z2 / (4.0 * total * total)))
        / denominator
    )
    return {
        "lower_95": round(max(0.0, center - margin), 6),
        "upper_95": round(min(1.0, center + margin), 6),
    }


def _outcome_metrics(
    episodes: list[dict[str, Any]],
    multiple: float,
    tests_field: str = "execution_tests",
) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    missing_execution = 0

    for episode in episodes:
        tests = episode.get(tests_field) or []
        test = next(
            (item for item in tests
             if abs(float(item.get("stop_buffer_multiple", -999)) - multiple) <= 1e-9),
            None,
        )
        if test is None:
            missing_execution += 1
            continue
        counts[str(test.get("outcome") or "MISSING_OUTCOME")] += 1

    sample_count = sum(counts.values())
    tp1_count = sum(counts[name] for name in TP1_OUTCOMES)
    tp2_count = sum(counts[name] for name in TP2_OUTCOMES)
    stop_count = sum(counts[name] for name in STOP_BEFORE_TP1_OUTCOMES)
    no_barrier_count = sum(counts[name] for name in NO_BARRIER_OUTCOMES)
    truncated_count = sum(
        count for outcome, count in counts.items() if "TRUNCATED" in outcome
    )

    return {
        "sample_count": sample_count,
        "missing_execution_count": missing_execution,
        "tp1_reached_count": tp1_count,
        "tp1_reached_rate": _rate(tp1_count, sample_count),
        "tp1_reached_wilson_95": _wilson_interval(tp1_count, sample_count),
        "tp2_reached_count": tp2_count,
        "tp2_reached_rate": _rate(tp2_count, sample_count),
        "tp2_reached_wilson_95": _wilson_interval(tp2_count, sample_count),
        "stop_before_tp1_count": stop_count,
        "stop_before_tp1_rate": _rate(stop_count, sample_count),
        "stop_before_tp1_wilson_95": _wilson_interval(stop_count, sample_count),
        "neither_tp1_nor_stop_count": no_barrier_count,
        "truncated_outcome_count": truncated_count,
        "outcome_counts": dict(sorted(counts.items())),
    }


def _execution_by_buffer(
    episodes: list[dict[str, Any]],
    tests_field: str = "execution_tests",
) -> dict[str, Any]:
    return {
        f"{multiple:g}x": _outcome_metrics(episodes, multiple, tests_field)
        for multiple in STOP_BUFFERS
    }


def _find_execution_test(
    episode: dict[str, Any],
    tests_field: str,
    multiple: float,
) -> dict[str, Any] | None:
    return next(
        (
            item for item in (episode.get(tests_field) or [])
            if abs(float(item.get("stop_buffer_multiple", -999)) - multiple) <= 1e-9
        ),
        None,
    )


def _paired_flag_counts(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
    *,
    success_outcomes: set[str],
) -> dict[str, Any]:
    both = early_only = confirmation_only = neither = 0
    early_success = confirmation_success = 0
    for early, confirmed in pairs:
        early_ok = str(early.get("outcome")) in success_outcomes
        confirmed_ok = str(confirmed.get("outcome")) in success_outcomes
        early_success += int(early_ok)
        confirmation_success += int(confirmed_ok)
        if early_ok and confirmed_ok:
            both += 1
        elif early_ok:
            early_only += 1
        elif confirmed_ok:
            confirmation_only += 1
        else:
            neither += 1
    return {
        "matched_pair_count": len(pairs),
        "early_success_count": early_success,
        "confirmation_success_count": confirmation_success,
        "both_success": both,
        "early_only_success": early_only,
        "confirmation_only_success": confirmation_only,
        "neither_success": neither,
    }


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return round(ordered[middle], 6)
    return round((ordered[middle - 1] + ordered[middle]) / 2.0, 6)


def _entry_timing_comparison(
    episodes: list[dict[str, Any]],
    benchmark_version: str | None,
) -> dict[str, Any]:
    trigger_bearing = [
        item for item in episodes if item.get("first_trigger_time_ms") is not None
    ]
    if benchmark_version != "1.0":
        existing_early = sum(bool(item.get("early_trigger_execution_tests")) for item in episodes)
        return {
            "status": "awaiting_local_replay_refresh",
            "benchmark_version": None,
            "trigger_bearing_episode_count": len(trigger_bearing),
            "early_simulated_episode_count": existing_early,
            "missing_early_simulation_count": max(0, len(trigger_bearing) - existing_early),
            "message": "The uploaded Broad Audit predates Early Entry simulation. Update the local app, rerun RUN_TOP_BOTTOM_EXECUTION_AUDIT_LOCAL.bat, then upload the refreshed TOP_BOTTOM_EXECUTION_AUDIT.json.",
            "method": "No Early Entry outcomes are inferred from the existing confirmation-only results.",
        }

    early_triggered = []
    for episode in trigger_bearing:
        tests = episode.get("early_trigger_execution_tests") or []
        if not tests:
            raise ValueError(
                f"Early Entry benchmark missing for triggered episode: "
                f"{(episode.get('side'), episode.get('event_time_ms'))}"
            )
        for test in tests:
            if int(test.get("signal_close_time_ms", -1)) != int(episode["first_trigger_time_ms"]):
                raise ValueError("Early Entry signal timestamp does not match first_trigger_time_ms")
            if int(test.get("entry_time_ms", -1)) != int(episode["first_trigger_time_ms"]) + 1:
                raise ValueError("Early Entry must use the next 1M open after the first trigger close")
        early_triggered.append(episode)

    state_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    side_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for episode in early_triggered:
        state_groups[str(episode.get("final_state") or "MISSING").upper()].append(episode)
        side_groups[str(episode.get("side") or "MISSING").upper()].append(episode)

    early_by_state = {
        state: {
            "episode_count": len(group),
            "outcomes_by_stop_buffer": _execution_by_buffer(
                group, "early_trigger_execution_tests"
            ),
        }
        for state, group in sorted(state_groups.items())
    }
    early_by_side = {
        side: {
            "episode_count": len(group),
            "outcomes_by_stop_buffer": _execution_by_buffer(
                group, "early_trigger_execution_tests"
            ),
        }
        for side, group in sorted(side_groups.items())
    }

    paired_confirmed = [
        item for item in early_triggered
        if str(item.get("final_state") or "").upper() == "CONFIRMED"
        and item.get("confirmation_time_ms") is not None
        and item.get("execution_tests")
    ]
    delays = [
        (int(item["confirmation_time_ms"]) - int(item["first_trigger_time_ms"])) / 60_000
        for item in paired_confirmed
    ]
    if any(value < 0 for value in delays):
        raise ValueError("15M confirmation precedes first 1M micro-break trigger")

    paired_by_buffer = {}
    for multiple in STOP_BUFFERS:
        key = f"{multiple:g}x"
        pairs = []
        slippage = []
        for episode in paired_confirmed:
            early_test = _find_execution_test(episode, "early_trigger_execution_tests", multiple)
            confirmed_test = _find_execution_test(episode, "execution_tests", multiple)
            if early_test is None or confirmed_test is None:
                continue
            pairs.append((early_test, confirmed_test))
            if early_test.get("entry_price") is not None and confirmed_test.get("entry_price") is not None:
                direction = 1.0 if str(episode.get("side")).upper() == "LONG" else -1.0
                # Positive = waiting for confirmation made the entry price worse in the trade direction.
                slippage.append(
                    (float(confirmed_test["entry_price"]) - float(early_test["entry_price"]))
                    * direction
                )
        paired_by_buffer[key] = {
            "matched_episode_count": len(pairs),
            "early_entry_outcomes": _outcome_metrics(
                [
                    {"early_trigger_execution_tests": [early]}
                    for early, _ in pairs
                ],
                multiple,
                "early_trigger_execution_tests",
            ),
            "confirmation_entry_outcomes": _outcome_metrics(
                [{"execution_tests": [confirmed]} for _, confirmed in pairs],
                multiple,
            ),
            "tp1_pairing": _paired_flag_counts(pairs, success_outcomes=TP1_OUTCOMES),
            "tp2_pairing": _paired_flag_counts(pairs, success_outcomes=TP2_OUTCOMES),
            "stop_before_tp1_count": {
                "early_entry": sum(
                    str(early.get("outcome")) in STOP_BEFORE_TP1_OUTCOMES
                    for early, _ in pairs
                ),
                "confirmation_entry": sum(
                    str(confirmed.get("outcome")) in STOP_BEFORE_TP1_OUTCOMES
                    for _, confirmed in pairs
                ),
            },
            "confirmation_entry_adverse_price_drift_in_trade_direction": {
                "matched_price_count": len(slippage),
                "median": _median(slippage),
                "positive_means_waiting_worsened_entry": True,
            },
        }

    return {
        "status": "available",
        "benchmark_version": benchmark_version,
        "trigger_bearing_episode_count": len(trigger_bearing),
        "early_simulated_episode_count": len(early_triggered),
        "missing_early_simulation_count": len(trigger_bearing) - len(early_triggered),
        "early_entry_policy": "next exact 1M open after the first ever closed 1M micro-break trigger",
        "confirmation_entry_policy": "next exact 1M open after the closed 15M acceptance",
        "same_method": "Both variants use the frozen event extreme, the selected multiple of prior-15-closed-1M-bar median range for Stop buffer, TP1=1R, TP2=2R, the same horizon from their own Entry, conservative Stop-first OHLC ambiguity, and the same hard data cutoff. Stop and TP prices are recalculated from each variant's Entry and prior 15-bar median.",
        "early_entry_outcomes_by_terminal_state": early_by_state,
        "early_entry_outcomes_by_side": early_by_side,
        "paired_confirmed_timing_comparison": {
            "conditioning": "Episodes that later reached CONFIRMED and therefore have both an Early and a confirmation Entry benchmark; this is conditional timing analysis, not an unconditional Early signal success rate.",
            "matched_confirmed_episode_count": len(paired_confirmed),
            "first_trigger_to_confirmation_delay_minutes": {
                "count": len(delays),
                "min": min(delays) if delays else None,
                "median": _median(delays),
                "max": max(delays) if delays else None,
            },
            "by_stop_buffer": paired_by_buffer,
        },
        "interpretation_limits": [
            "Early outcomes for INVALIDATED episodes are shown separately and must not be dropped from evaluation of the Early signal.",
            "The paired comparison is conditional on eventual CONFIRMED state and cannot be used alone to assess Early entry quality.",
            "The two variants recalculate their own median-range Stop and 1R/2R levels; they test entry-timing policies, not identical absolute price barriers.",
            "Each entry receives its own configured forward horizon, both capped by the same audit data cutoff.",
            "No future information is used to select an Early Entry; the signal is the first closed 1M micro-break and Entry is the following 1M open.",
        ],
    }


def _state_group(episodes: list[dict[str, Any]]) -> dict[str, Any]:
    states = Counter(str(item.get("final_state") or "MISSING").upper() for item in episodes)
    confirmed = states.get("CONFIRMED", 0)
    return {
        "episode_count": len(episodes),
        "confirmed_count": confirmed,
        "invalidated_count": states.get("INVALIDATED", 0),
        "other_state_counts": {
            key: value for key, value in sorted(states.items())
            if key not in {"CONFIRMED", "INVALIDATED"}
        },
        "confirmation_rate": _rate(confirmed, len(episodes)),
        "confirmation_rate_wilson_95": _wilson_interval(confirmed, len(episodes)),
    }


def _group_episodes(
    episodes: list[dict[str, Any]],
    bucket_fn,
    *,
    confirmed_only: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for episode in episodes:
        if confirmed_only and str(episode.get("final_state") or "").upper() != "CONFIRMED":
            continue
        groups[bucket_fn(episode)].append(episode)
    return dict(groups)


def _joint_group_diagnostics(
    episodes: list[dict[str, Any]],
    first_dimension: str,
    first_bucket_fn,
    second_dimension: str,
    second_bucket_fn,
    *,
    confirmed_only: bool = False,
) -> list[dict[str, Any]]:
    """Cross-tab two pre-entry features; keep state quality separate from trade outcomes."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for episode in episodes:
        if confirmed_only and str(episode.get("final_state") or "").upper() != "CONFIRMED":
            continue
        key = (str(first_bucket_fn(episode)), str(second_bucket_fn(episode)))
        groups[key].append(episode)

    rows = []
    for (first_bucket, second_bucket), group in sorted(groups.items()):
        confirmed_group = [
            item for item in group
            if str(item.get("final_state") or "").upper() == "CONFIRMED"
        ]
        rows.append({
            first_dimension: first_bucket,
            second_dimension: second_bucket,
            **_state_group(group),
            "post_entry_outcomes": _execution_by_buffer(confirmed_group),
        })
    return rows


def _event_to_confirmation_bucket(episode: dict[str, Any]) -> str:
    event_ms = episode.get("event_time_ms")
    confirmation_ms = episode.get("confirmation_time_ms")
    if event_ms is None or confirmation_ms is None:
        return "missing"
    delta = int(confirmation_ms) - int(event_ms)
    if delta < 0:
        raise ValueError("Confirmation timestamp precedes event timestamp")
    minutes = delta / 60_000
    if minutes <= 15:
        return "le_15m"
    if minutes <= 30:
        return "16_to_30m"
    return "gt_30m"


def _edge_bucket(episode: dict[str, Any], timeframe: str) -> str:
    location = episode.get("prior_range_location") or {}
    frame = location.get(timeframe) or {}
    value = frame.get("directional_edge_20pct")
    if value is True:
        return "edge"
    if value is False:
        return "not_edge"
    return "missing"


def _directional_range_position_fraction(
    episode: dict[str, Any],
    timeframe: str,
) -> float | None:
    """Position of the event extreme measured inward from the prior directional edge.

    LONG: (event low - prior low) / prior range.
    SHORT: (prior high - event high) / prior range.
    Negative values mean the event extreme pushed beyond the prior range edge.
    """
    frame = (episode.get("prior_range_location") or {}).get(timeframe) or {}
    try:
        low = float(frame["prior_low"])
        high = float(frame["prior_high"])
        extreme = float(episode["event_extreme"])
    except (KeyError, TypeError, ValueError):
        return None
    span = high - low
    if span <= 0:
        return None
    side = str(episode.get("side") or "").upper()
    if side == "LONG":
        return (extreme - low) / span
    if side == "SHORT":
        return (high - extreme) / span
    return None


def _range_position_bucket(episode: dict[str, Any], timeframe: str) -> str:
    value = _directional_range_position_fraction(episode, timeframe)
    if value is None:
        return "missing"
    if value <= 0:
        return "at_or_beyond_prior_edge"
    if value <= 0.10:
        return "0_to_10pct"
    if value <= 0.20:
        return "10_to_20pct"
    if value <= 0.40:
        return "20_to_40pct"
    return "over_40pct"


def _initial_edge_overshoot_range_units(episode: dict[str, Any]) -> float | None:
    """Confirmation close beyond the original event 1M edge, normalized by prior 15x1M median range.

    This is measured at the closed 15M confirmation, before the simulated Entry.
    On re-armed episodes it remains relative to the original event edge by design.
    """
    test = next(
        (
            item for item in (episode.get("execution_tests") or [])
            if abs(float(item.get("stop_buffer_multiple", -999)) - 2.0) <= 1e-9
        ),
        None,
    )
    try:
        median_range = float(test["median_prior_1m_range"])
        edge = float(episode["candidate_edge_1m"])
        close = float(episode["confirmation_close"])
    except (TypeError, KeyError, ValueError):
        return None
    if median_range <= 0:
        return None
    side = str(episode.get("side") or "").upper()
    favorable_distance = close - edge if side == "LONG" else edge - close
    return favorable_distance / median_range


def _initial_edge_overshoot_bucket(episode: dict[str, Any]) -> str:
    value = _initial_edge_overshoot_range_units(episode)
    if value is None:
        return "missing"
    if value <= 0:
        return "at_or_inside_original_edge"
    if value <= 0.5:
        return "0_to_0_5_range"
    if value <= 1.0:
        return "0_5_to_1_range"
    if value <= 2.0:
        return "1_to_2_range"
    return "over_2_ranges"


def _single_dimension_diagnostics(
    episodes: list[dict[str, Any]],
    bucket_fn,
) -> dict[str, Any]:
    groups = _group_episodes(episodes, bucket_fn)
    rows = {}
    for bucket, group in sorted(groups.items()):
        confirmed = [
            item for item in group
            if str(item.get("final_state") or "").upper() == "CONFIRMED"
        ]
        rows[bucket] = {
            **_state_group(group),
            "post_entry_outcomes": _execution_by_buffer(confirmed),
        }
    return rows


def _fixed_calendar_period(episode: dict[str, Any]) -> str:
    split_ms = int(datetime(2026, 12, 11, tzinfo=timezone.utc).timestamp() * 1000)
    return (
        "early_window_before_2026-12-11"
        if int(episode["event_time_ms"]) < split_ms
        else "later_window_from_2026-12-11"
    )


def _major_move_quality_interaction(
    confirmed_episodes: list[dict[str, Any]],
) -> dict[str, Any]:
    """Cross-tab 24H sweep location with confirmation strength after confirmation only."""
    def build_rows(items: list[dict[str, Any]], include_period: bool) -> list[dict[str, Any]]:
        groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
        for episode in items:
            key = (
                str(episode.get("side") or "missing").upper(),
                _range_position_bucket(episode, "24h"),
                _initial_edge_overshoot_bucket(episode),
            )
            if include_period:
                key = (_fixed_calendar_period(episode),) + key
            groups[key].append(episode)

        rows = []
        for key, group in sorted(groups.items()):
            if include_period:
                period, side, position_bucket, strength_bucket = key
            else:
                side, position_bucket, strength_bucket = key
                period = None
            row = {
                "side": side,
                "prior_24h_range_position_bucket": position_bucket,
                "confirmation_overshoot_bucket": strength_bucket,
                "confirmed_episode_count": len(group),
                "post_entry_outcomes_by_stop_buffer": _execution_by_buffer(group),
            }
            if period is not None:
                row["period"] = period
            rows.append(row)
        return rows

    missing_position = sum(
        _directional_range_position_fraction(item, "24h") is None
        for item in confirmed_episodes
    )
    missing_strength = sum(
        _initial_edge_overshoot_range_units(item) is None
        for item in confirmed_episodes
    )
    period_names = (
        "early_window_before_2026-12-11",
        "later_window_from_2026-12-11",
    )
    period_rows = {
        period: build_rows(
            [item for item in confirmed_episodes if _fixed_calendar_period(item) == period],
            True,
        )
        for period in period_names
    }
    return {
        "conditioned_on": "final_state_CONFIRMED_only",
        "timing": "both features are measurable no later than the closed 15M confirmation candle; simulated Entry occurs at the next 1M open",
        "location_definition": "directional event-extreme position from the prior 24H closed-candle range edge",
        "confirmation_strength_definition": "signed favorable distance from the original event 1M candidate edge to the closed 15M confirmation close, divided by the median range of the preceding 15 closed 1M candles",
        "coverage": {
            "confirmed_episode_count": len(confirmed_episodes),
            "missing_24h_location_count": missing_position,
            "missing_confirmation_strength_count": missing_strength,
            "episodes_with_both_features": sum(
                1 for item in confirmed_episodes
                if _directional_range_position_fraction(item, "24h") is not None
                and _initial_edge_overshoot_range_units(item) is not None
            ),
        },
        "overall": build_rows(confirmed_episodes, False),
        "by_period": period_rows,
        "interpretation_limits": [
            "This is conditional on CONFIRMED and does not measure how often an unconfirmed candidate would have passed a signal gate.",
            "Small cells are descriptive only; inspect sample_count and Wilson intervals before interpreting a rate.",
            "No threshold, weight, or score is fitted from this same historical cohort.",
            "Episodes may belong to one broader campaign and stop-buffer variants are sensitivity tests, not independent trades.",
            "The confirmation-strength measure refers to the original event edge even if a later micro-break was re-armed.",
        ],
    }


def _chronological_stability(episodes: list[dict[str, Any]]) -> dict[str, Any]:
    """Fixed calendar split to expose regime instability; it does not train a filter."""
    split = datetime(2026, 12, 11, tzinfo=timezone.utc)
    split_ms = int(split.timestamp() * 1000)
    periods = (
        ("early_window_before_2026-12-11", [x for x in episodes if int(x["event_time_ms"]) < split_ms]),
        ("later_window_from_2026-12-11", [x for x in episodes if int(x["event_time_ms"]) >= split_ms]),
    )
    result = []
    for label, group in periods:
        ordered_times = [int(x["event_time_ms"]) for x in group]
        result.append({
            "period": label,
            "episode_count": len(group),
            "first_event_utc": (
                datetime.fromtimestamp(min(ordered_times) / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
                if ordered_times else None
            ),
            "last_event_utc": (
                datetime.fromtimestamp(max(ordered_times) / 1000, timezone.utc).isoformat().replace("+00:00", "Z")
                if ordered_times else None
            ),
            "overall": _state_group(group),
            "by_micro_break_attempts": _single_dimension_diagnostics(group, _attempt_bucket),
            "by_prior_24h_directional_edge": _single_dimension_diagnostics(
                group, lambda item: _edge_bucket(item, "24h")
            ),
        })
    return {
        "split_utc": "2026-12-11T00:00:00Z",
        "purpose": "fixed chronological stability check only; no fitting or threshold selection",
        "periods": result,
    }


def _trigger_quality_bucket(value: Any, feature: str) -> str:
    if value is None:
        return "missing"
    number = float(value)
    if feature == "edge_break_strength":
        if number <= 0.25:
            return "le_0_25"
        if number <= 0.5:
            return "0_25_to_0_5"
        if number <= 1.0:
            return "0_5_to_1"
        return "over_1"
    if feature == "trigger_range":
        if number <= 1.0:
            return "le_1"
        if number <= 2.0:
            return "1_to_2"
        return "over_2"
    if feature == "directional_body":
        if number < 0:
            return "negative"
        if number <= 0.25:
            return "0_to_0_25"
        if number <= 0.6:
            return "0_25_to_0_6"
        return "over_0_6"
    if feature == "favourable_close_location":
        if number < 0.4:
            return "under_0_4"
        if number <= 0.7:
            return "0_4_to_0_7"
        return "over_0_7"
    if feature == "event_to_trigger":
        if number <= 1.0:
            return "le_1m"
        if number <= 5.0:
            return "1_to_5m"
        if number <= 15.0:
            return "5_to_15m"
        return "over_15m"
    if feature == "distance_from_sweep":
        if number <= 1.0:
            return "le_1"
        if number <= 2.0:
            return "1_to_2"
        if number <= 4.0:
            return "2_to_4"
        return "over_4"
    return "missing"


def _first_trigger_group_metrics(group: list[dict[str, Any]]) -> dict[str, Any]:
    states = Counter(
        str(item.get("final_state") or "MISSING").upper()
        for item in group
    )
    confirmed = states.get("CONFIRMED", 0)
    invalidated = states.get("INVALIDATED", 0)
    return {
        "triggered_episode_count": len(group),
        "confirmed_count": confirmed,
        "invalidated_count": invalidated,
        "other_final_state_counts": {
            state: count for state, count in sorted(states.items())
            if state not in {"CONFIRMED", "INVALIDATED"}
        },
        "confirmation_rate": _rate(confirmed, len(group)),
        "confirmation_rate_wilson_95": _wilson_interval(confirmed, len(group)),
        "early_entry_outcomes_by_stop_buffer": _execution_by_buffer(
            group, "early_trigger_execution_tests"
        ),
    }


def _first_trigger_quality_diagnostics(
    episodes: list[dict[str, Any]],
    context_version: str | None,
    data_cutoff_ms: int,
) -> dict[str, Any]:
    triggered = [
        item for item in episodes if item.get("first_trigger_time_ms") is not None
    ]
    if context_version != "1.0":
        return {
            "status": "awaiting_local_replay_refresh",
            "context_version": None,
            "triggered_episode_count": len(triggered),
            "context_captured_count": sum(
                item.get("first_trigger_context") is not None for item in triggered
            ),
            "message": "The uploaded Broad Audit contains Early Entry simulations but predates first-trigger candle context. Update the local app and rerun RUN_TOP_BOTTOM_EXECUTION_AUDIT_LOCAL.bat.",
            "method": "No first-trigger candle features are inferred from later transitions or final-state counters.",
        }

    for episode in triggered:
        context = episode.get("first_trigger_context")
        key = (episode.get("side"), episode.get("event_time_ms"))
        if not isinstance(context, dict):
            raise ValueError(f"Missing first-trigger context for triggered episode: {key}")
        trigger_ms = int(episode["first_trigger_time_ms"])
        if int(context.get("signal_close_time_ms", -1)) != trigger_ms:
            raise ValueError(f"First-trigger context timestamp mismatch: {key}")
        if int(context.get("entry_not_before_time_ms", -1)) != trigger_ms + 1:
            raise ValueError(f"First-trigger context Entry boundary mismatch: {key}")
        if context.get("no_future_data_used") is not True:
            raise ValueError(f"First-trigger context missing no-future-data assertion: {key}")
        prior_last = context.get("prior_15_closed_1m_last_close_time_ms")
        if prior_last is not None and int(prior_last) >= trigger_ms:
            raise ValueError(f"Prior 1M baseline reaches the trigger candle or later: {key}")
        if trigger_ms > data_cutoff_ms:
            raise ValueError(f"First trigger is after the hard data cutoff: {key}")
        if int(context.get("prior_15_closed_1m_bar_count", 0)) > 15:
            raise ValueError(f"First-trigger baseline contains more than 15 bars: {key}")
        if context.get("prior_15_closed_1m_contiguous") is True:
            if int(context.get("prior_15_closed_1m_bar_count", 0)) != 15:
                raise ValueError(f"Contiguous prior baseline does not contain 15 bars: {key}")
            if context.get("prior_15_closed_1m_median_range") is None:
                raise ValueError(f"Contiguous prior baseline is missing its median range: {key}")

    dimensions = {
        "edge_break_strength_prior_15x1m_median_ranges": (
            "edge_break_strength",
            "edge_break_strength_in_prior_15x1m_median_ranges",
        ),
        "trigger_range_prior_15x1m_median_ranges": (
            "trigger_range",
            "trigger_range_in_prior_15x1m_median_ranges",
        ),
        "directional_body_fraction": (
            "directional_body",
            "directional_body_fraction_of_trigger_range",
        ),
        "favourable_close_location": (
            "favourable_close_location",
            "favourable_close_location",
        ),
        "event_to_first_trigger_minutes": (
            "event_to_trigger",
            "event_to_first_trigger_minutes",
        ),
        "distance_from_sweep_extreme_prior_15x1m_median_ranges": (
            "distance_from_sweep",
            "distance_from_sweep_extreme_in_prior_15x1m_median_ranges",
        ),
    }
    output_dimensions = {}
    for name, (feature, context_key) in dimensions.items():
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for episode in triggered:
            context = episode["first_trigger_context"]
            groups[_trigger_quality_bucket(context.get(context_key), feature)].append(episode)
        output_dimensions[name] = {
            "feature_source": context_key,
            "groups": {
                bucket: _first_trigger_group_metrics(group)
                for bucket, group in sorted(groups.items())
            },
            "group_episode_total": sum(len(group) for group in groups.values()),
        }

    joint_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for episode in triggered:
        context = episode["first_trigger_context"]
        side = str(episode.get("side") or "MISSING").upper()
        strength = _trigger_quality_bucket(
            context.get("edge_break_strength_in_prior_15x1m_median_ranges"),
            "edge_break_strength",
        )
        joint_groups[(side, strength)].append(episode)
    by_side_and_break_strength = [
        {
            "side": side,
            "edge_break_strength_bucket": strength,
            **_first_trigger_group_metrics(group),
        }
        for (side, strength), group in sorted(joint_groups.items())
    ]

    periods: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for episode in triggered:
        periods[_fixed_calendar_period(episode)].append(episode)

    return {
        "status": "available",
        "context_version": context_version,
        "triggered_episode_count": len(triggered),
        "context_captured_count": len(triggered),
        "complete_prior_15_bar_baseline_count": sum(
            item["first_trigger_context"].get("feature_availability") == "complete_15_bar_baseline"
            for item in triggered
        ),
        "incomplete_prior_15_bar_baseline_count": sum(
            item["first_trigger_context"].get("feature_availability") != "complete_15_bar_baseline"
            for item in triggered
        ),
        "feature_policy": "All context is frozen at the first closed 1M micro-break; prior-range normalization uses only the 15 contiguous closed 1M bars immediately before that candle. The Entry begins at the next 1M open.",
        "by_feature": output_dimensions,
        "by_side_and_edge_break_strength": by_side_and_break_strength,
        "by_chronological_period": {
            period: _first_trigger_group_metrics(group)
            for period, group in sorted(periods.items())
        },
        "interpretation_limits": [
            "Confirmed/Invalidated states are future labels, not Early Entry inputs.",
            "Reclaim counts, later micro-break attempts, 15M confirmation details and final reasons are not used as first-trigger features.",
            "The report is descriptive, feature buckets are not learned thresholds, and no live filter or detector setting is changed.",
            "Small cells and episodes from the same broader market campaign are not independent validation samples.",
        ],
    }



CLUSTER_BOOTSTRAP_REPLICATES = 4000
CLUSTER_BOOTSTRAP_SEED = 20261227


def _utc_event_day(event_time_ms: int) -> str:
    return datetime.fromtimestamp(
        int(event_time_ms) / 1000, timezone.utc
    ).date().isoformat()


def _daily_cluster_bootstrap_rate(
    observations: list[tuple[int, bool]],
) -> dict[str, Any]:
    """Episode-weighted rate with UTC event dates resampled as intact clusters."""
    clusters: dict[str, list[bool]] = defaultdict(list)
    for event_time_ms, success in observations:
        clusters[_utc_event_day(event_time_ms)].append(bool(success))

    day_values = [clusters[day] for day in sorted(clusters)]
    day_count = len(day_values)
    episode_count = sum(len(day) for day in day_values)
    success_count = sum(sum(day) for day in day_values)
    cluster_sizes = [len(day) for day in day_values]
    ci = None
    status = "no_observations" if episode_count == 0 else "insufficient_event_day_clusters"

    if day_count >= 2:
        rng = random.Random(CLUSTER_BOOTSTRAP_SEED)
        bootstrap_rates: list[float] = []
        for _ in range(CLUSTER_BOOTSTRAP_REPLICATES):
            sampled_successes = 0
            sampled_episodes = 0
            for _ in range(day_count):
                sampled_day = day_values[rng.randrange(day_count)]
                sampled_episodes += len(sampled_day)
                sampled_successes += sum(sampled_day)
            if sampled_episodes:
                bootstrap_rates.append(sampled_successes / sampled_episodes)

        bootstrap_rates.sort()

        def percentile(probability: float) -> float:
            position = (len(bootstrap_rates) - 1) * probability
            lower_index = int(math.floor(position))
            upper_index = int(math.ceil(position))
            weight = position - lower_index
            return (
                bootstrap_rates[lower_index] * (1.0 - weight)
                + bootstrap_rates[upper_index] * weight
            )

        if bootstrap_rates:
            ci = {
                "lower_95": round(max(0.0, percentile(0.025)), 6),
                "upper_95": round(min(1.0, percentile(0.975)), 6),
            }
            status = "available"

    return {
        "status": status,
        "episode_count": episode_count,
        "success_count": success_count,
        "rate": _rate(success_count, episode_count),
        "event_day_cluster_count": day_count,
        "days_with_multiple_episodes": sum(size > 1 for size in cluster_sizes),
        "max_episodes_per_day": max(cluster_sizes, default=0),
        "median_episodes_per_day": _median([float(size) for size in cluster_sizes]),
        "ci_method": "95% percentile cluster bootstrap; sample UTC event dates with replacement and retain every eligible episode from each sampled date",
        "cluster_bootstrap_95": ci,
        "bootstrap_replicates": CLUSTER_BOOTSTRAP_REPLICATES if day_count >= 2 else 0,
        "bootstrap_seed": CLUSTER_BOOTSTRAP_SEED,
        "calendar_block_bootstrap_95": {
            "3d": _calendar_block_bootstrap_interval(
                _calendar_day_groups_from_observations(observations),
                3,
                seed_offset=31,
            ),
            "7d": _calendar_block_bootstrap_interval(
                _calendar_day_groups_from_observations(observations),
                7,
                seed_offset=71,
            ),
        },
    }


def _clustered_metric_for_episodes(
    episodes: list[dict[str, Any]],
    value_getter: Any,
) -> dict[str, Any]:
    observations: list[tuple[int, bool]] = []
    for episode in episodes:
        value = value_getter(episode)
        if value is None:
            continue
        observations.append((int(episode["event_time_ms"]), bool(value)))
    result = _daily_cluster_bootstrap_rate(observations)
    result["cohort_episode_count"] = len(episodes)
    result["excluded_episode_count"] = len(episodes) - len(observations)
    return result


def _clustered_execution_flag(
    episode: dict[str, Any],
    tests_field: str,
    successful_outcomes: set[str],
) -> bool | None:
    test = _find_execution_test(episode, tests_field, 2.0)
    if test is None or test.get("outcome") is None:
        return None
    return str(test["outcome"]) in successful_outcomes


def _event_day_coverage(episodes: list[dict[str, Any]]) -> dict[str, Any]:
    day_counts = Counter(
        _utc_event_day(int(episode["event_time_ms"]))
        for episode in episodes
    )
    sizes = list(day_counts.values())
    return {
        "event_day_cluster_count": len(day_counts),
        "days_with_multiple_episodes": sum(size > 1 for size in sizes),
        "max_episodes_per_day": max(sizes, default=0),
        "median_episodes_per_day": _median([float(size) for size in sizes]),
    }


def _clustered_cohort_summary(
    episodes: list[dict[str, Any]],
    *,
    tests_field: str,
    include_confirmation_rate: bool,
) -> dict[str, Any]:
    def metrics_for(group: list[dict[str, Any]]) -> dict[str, Any]:
        metrics: dict[str, Any] = {}
        if include_confirmation_rate:
            metrics["confirmation_rate"] = _clustered_metric_for_episodes(
                group,
                lambda item: (
                    True if str(item.get("final_state") or "").upper() == "CONFIRMED"
                    else False if str(item.get("final_state") or "").upper() == "INVALIDATED"
                    else None
                ),
            )
        metrics["tp2_reached_rate_2x"] = _clustered_metric_for_episodes(
            group,
            lambda item: _clustered_execution_flag(item, tests_field, TP2_OUTCOMES),
        )
        metrics["stop_before_tp1_rate_2x"] = _clustered_metric_for_episodes(
            group,
            lambda item: _clustered_execution_flag(
                item, tests_field, STOP_BEFORE_TP1_OUTCOMES
            ),
        )
        return metrics

    side_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for episode in episodes:
        side_groups[str(episode.get("side") or "MISSING").upper()].append(episode)

    return {
        "episode_count": len(episodes),
        "event_day_coverage": _event_day_coverage(episodes),
        "metrics": metrics_for(episodes),
        "by_side": {
            side: {
                "episode_count": len(group),
                "event_day_coverage": _event_day_coverage(group),
                "metrics": metrics_for(group),
            }
            for side, group in sorted(side_groups.items())
        },
    }


def _event_day_clustered_uncertainty(
    episodes: list[dict[str, Any]],
) -> dict[str, Any]:
    triggered = [
        item for item in episodes if item.get("first_trigger_time_ms") is not None
    ]
    confirmed = [
        item for item in episodes
        if str(item.get("final_state") or "").upper() == "CONFIRMED"
    ]
    return {
        "status": "available" if episodes else "no_episodes",
        "cluster_unit": "UTC event date derived from event_time_ms",
        "method": "Episode-weighted point estimates with a 95% percentile cluster bootstrap. Each resample draws the same number of UTC event dates with replacement and keeps all eligible episodes from each selected date together.",
        "bootstrap_replicates": CLUSTER_BOOTSTRAP_REPLICATES,
        "bootstrap_seed": CLUSTER_BOOTSTRAP_SEED,
        "first_trigger_cohort": _clustered_cohort_summary(
            triggered,
            tests_field="early_trigger_execution_tests",
            include_confirmation_rate=True,
        ),
        "confirmed_entry_cohort": _clustered_cohort_summary(
            confirmed,
            tests_field="execution_tests",
            include_confirmation_rate=False,
        ),
        "paired_entry_timing_comparison": _paired_entry_timing_block_bootstrap(confirmed),
        "paired_entry_price_advantage": _paired_entry_price_advantage_diagnostics(confirmed),
        "interpretation_limits": [
            "UTC event date is a practical dependence check, not a guarantee that episodes on different dates are independent or that every episode on one date belongs to one campaign.",
            "Intervals are descriptive uncertainty ranges; this is not a significance test or out-of-sample validation.",
            "The early cohort includes every recorded first-trigger episode, including those later INVALIDATED; confirmation is a future outcome label, not an Early Entry input.",
            "Execution rates use the 2x stop-buffer benchmark only; 1x and 3x sensitivities remain in the existing outcome tables.",
            "Paired entry-price advantage is a conditional next-open price comparison on eventual CONFIRMED episodes; it excludes fees, spread, slippage, and execution constraints.",
        ],
    }





def _calendar_block_bootstrap_interval(
    day_values: list[list[bool]],
    block_length_days: int,
    *,
    seed_offset: int = 0,
) -> dict[str, Any]:
    """Moving-block bootstrap across consecutive calendar days, preserving day clusters."""
    day_count = len(day_values)
    if day_count <= block_length_days:
        return {
            "status": "insufficient_calendar_span",
            "calendar_day_count": day_count,
            "expected_block_length_days": block_length_days,
            "cluster_bootstrap_95": None,
            "bootstrap_replicates": 0,
        }

    rng = random.Random(CLUSTER_BOOTSTRAP_SEED + seed_offset)
    bootstrap_rates: list[float] = []
    block_count = math.ceil(day_count / block_length_days)
    for _ in range(CLUSTER_BOOTSTRAP_REPLICATES):
        sampled_day_indices: list[int] = []
        for _ in range(block_count):
            start = rng.randrange(0, day_count - block_length_days + 1)
            sampled_day_indices.extend(
                range(start, start + block_length_days)
            )
        sampled_day_indices = sampled_day_indices[:day_count]
        sample = [
            outcome
            for day_index in sampled_day_indices
            for outcome in day_values[day_index]
        ]
        if sample:
            bootstrap_rates.append(sum(sample) / len(sample))

    bootstrap_rates.sort()

    def percentile(probability: float) -> float:
        position = (len(bootstrap_rates) - 1) * probability
        lower_index = int(math.floor(position))
        upper_index = int(math.ceil(position))
        weight = position - lower_index
        return (
            bootstrap_rates[lower_index] * (1.0 - weight)
            + bootstrap_rates[upper_index] * weight
        )

    ci = None
    if bootstrap_rates:
        ci = {
            "lower_95": round(max(0.0, percentile(0.025)), 6),
            "upper_95": round(min(1.0, percentile(0.975)), 6),
        }
    return {
        "status": "available" if ci is not None else "no_bootstrap_samples",
        "calendar_day_count": day_count,
        "expected_block_length_days": block_length_days,
        "cluster_bootstrap_95": ci,
        "bootstrap_replicates": len(bootstrap_rates),
        "bootstrap_seed": CLUSTER_BOOTSTRAP_SEED + seed_offset,
        "method": "Non-circular moving-block bootstrap over consecutive UTC calendar days; keep all eligible episode outcomes from each sampled day together.",
    }


def _calendar_day_groups_from_observations(
    observations: list[tuple[int, bool]],
) -> list[list[bool]]:
    by_day: dict[str, list[bool]] = defaultdict(list)
    for event_time_ms, outcome in observations:
        by_day[_utc_event_day(event_time_ms)].append(bool(outcome))
    if not by_day:
        return []
    first = datetime.fromisoformat(min(by_day)).date()
    last = datetime.fromisoformat(max(by_day)).date()
    day_values: list[list[bool]] = []
    current = first
    while current <= last:
        day_values.append(by_day.get(current.isoformat(), []))
        current += timedelta(days=1)
    return day_values


def _paired_rate_difference_bootstrap(
    observations: list[tuple[int, bool, bool]],
    block_length_days: int,
    *,
    seed_offset: int,
) -> dict[str, Any]:
    """Bootstrap Early-minus-Confirmed success-rate difference on matched episodes."""
    by_day: dict[str, list[tuple[bool, bool]]] = defaultdict(list)
    for event_time_ms, early_success, confirmed_success in observations:
        by_day[_utc_event_day(event_time_ms)].append(
            (bool(early_success), bool(confirmed_success))
        )
    day_keys = sorted(by_day)
    event_day_cluster_count = len(day_keys)
    if not day_keys:
        return {
            "status": "no_observations",
            "event_day_cluster_count": 0,
            "calendar_day_count": 0,
            "expected_block_length_days": block_length_days,
            "early_minus_confirmed_difference_ci_95": None,
            "bootstrap_replicates": 0,
        }
    first_day = datetime.fromisoformat(day_keys[0]).date()
    last_day = datetime.fromisoformat(day_keys[-1]).date()
    calendar_day_count = (last_day - first_day).days + 1
    if calendar_day_count <= block_length_days:
        return {
            "status": "insufficient_calendar_span",
            "event_day_cluster_count": event_day_cluster_count,
            "calendar_day_count": calendar_day_count,
            "expected_block_length_days": block_length_days,
            "early_minus_confirmed_difference_ci_95": None,
            "bootstrap_replicates": 0,
        }

    by_day_indices = {
        (datetime.fromisoformat(day).date() - first_day).days: values
        for day, values in by_day.items()
    }
    rng = random.Random(CLUSTER_BOOTSTRAP_SEED + seed_offset)
    day_values = [
        by_day_indices.get(day_index, [])
        for day_index in range(calendar_day_count)
    ]
    block_count = math.ceil(calendar_day_count / block_length_days)
    differences: list[float] = []
    for _ in range(CLUSTER_BOOTSTRAP_REPLICATES):
        sampled_indices: list[int] = []
        for _ in range(block_count):
            start = rng.randrange(0, calendar_day_count - block_length_days + 1)
            sampled_indices.extend(range(start, start + block_length_days))
        sampled_indices = sampled_indices[:calendar_day_count]
        sample = [
            pair
            for day_index in sampled_indices
            for pair in day_values[day_index]
        ]
        if sample:
            early_rate = sum(pair[0] for pair in sample) / len(sample)
            confirmed_rate = sum(pair[1] for pair in sample) / len(sample)
            differences.append(early_rate - confirmed_rate)

    differences.sort()

    def percentile(probability: float) -> float:
        position = (len(differences) - 1) * probability
        lower_index = int(math.floor(position))
        upper_index = int(math.ceil(position))
        weight = position - lower_index
        return (
            differences[lower_index] * (1.0 - weight)
            + differences[upper_index] * weight
        )

    interval = None
    if differences:
        interval = {
            "lower_95": round(percentile(0.025), 6),
            "upper_95": round(percentile(0.975), 6),
        }
    return {
        "status": "available" if interval is not None else "no_bootstrap_samples",
        "event_day_cluster_count": event_day_cluster_count,
        "calendar_day_count": calendar_day_count,
        "expected_block_length_days": block_length_days,
        "early_minus_confirmed_difference_ci_95": interval,
        "bootstrap_replicates": len(differences),
        "bootstrap_seed": CLUSTER_BOOTSTRAP_SEED + seed_offset,
        "method": "Matched-episode non-circular moving-block bootstrap over consecutive UTC event days; the same sampled episode clusters contribute to both entry variants.",
    }


def _numeric_quantile(values: list[float], probability: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    position = (len(ordered) - 1) * probability
    lower_index = int(math.floor(position))
    upper_index = int(math.ceil(position))
    weight = position - lower_index
    return ordered[lower_index] + (ordered[upper_index] - ordered[lower_index]) * weight


def _daily_cluster_bootstrap_median(
    observations: list[tuple[int, float]],
    *,
    seed_offset: int,
) -> dict[str, Any]:
    """Median interval from resampling UTC event dates as intact episode clusters."""
    by_day: dict[str, list[float]] = defaultdict(list)
    for event_time_ms, value in observations:
        by_day[_utc_event_day(event_time_ms)].append(float(value))
    day_keys = sorted(by_day)
    day_count = len(day_keys)
    if day_count < 2:
        return {
            "status": "insufficient_event_day_clusters" if day_count else "no_observations",
            "event_day_cluster_count": day_count,
            "median_ci_95": None,
            "bootstrap_replicates": 0,
        }

    day_values = [by_day[day] for day in day_keys]
    rng = random.Random(CLUSTER_BOOTSTRAP_SEED + seed_offset)
    bootstrap_medians: list[float] = []
    for _ in range(CLUSTER_BOOTSTRAP_REPLICATES):
        sample = [
            value
            for _ in range(day_count)
            for value in day_values[rng.randrange(day_count)]
        ]
        if sample:
            median = _median(sample)
            if median is not None:
                bootstrap_medians.append(float(median))

    interval = None
    if bootstrap_medians:
        interval = {
            "lower_95": round(_numeric_quantile(bootstrap_medians, 0.025), 6),
            "upper_95": round(_numeric_quantile(bootstrap_medians, 0.975), 6),
        }
    return {
        "status": "available" if interval is not None else "no_bootstrap_samples",
        "event_day_cluster_count": day_count,
        "median_ci_95": interval,
        "bootstrap_replicates": len(bootstrap_medians),
        "bootstrap_seed": CLUSTER_BOOTSTRAP_SEED + seed_offset,
        "method": "Resample UTC event dates with replacement and retain all eligible episode values from each selected date.",
    }


def _calendar_block_bootstrap_median_interval(
    observations: list[tuple[int, float]],
    block_length_days: int,
    *,
    seed_offset: int,
) -> dict[str, Any]:
    """Median interval from non-circular moving blocks of consecutive UTC calendar days."""
    by_day: dict[str, list[float]] = defaultdict(list)
    for event_time_ms, value in observations:
        by_day[_utc_event_day(event_time_ms)].append(float(value))
    if not by_day:
        return {
            "status": "no_observations",
            "calendar_day_count": 0,
            "expected_block_length_days": block_length_days,
            "median_ci_95": None,
            "bootstrap_replicates": 0,
        }

    first = datetime.fromisoformat(min(by_day)).date()
    last = datetime.fromisoformat(max(by_day)).date()
    calendar_day_count = (last - first).days + 1
    if calendar_day_count <= block_length_days:
        return {
            "status": "insufficient_calendar_span",
            "calendar_day_count": calendar_day_count,
            "expected_block_length_days": block_length_days,
            "median_ci_95": None,
            "bootstrap_replicates": 0,
        }

    day_values: list[list[float]] = []
    current = first
    while current <= last:
        day_values.append(by_day.get(current.isoformat(), []))
        current += timedelta(days=1)

    rng = random.Random(CLUSTER_BOOTSTRAP_SEED + seed_offset)
    block_count = math.ceil(calendar_day_count / block_length_days)
    bootstrap_medians: list[float] = []
    for _ in range(CLUSTER_BOOTSTRAP_REPLICATES):
        sampled_indices: list[int] = []
        for _ in range(block_count):
            start = rng.randrange(0, calendar_day_count - block_length_days + 1)
            sampled_indices.extend(range(start, start + block_length_days))
        sampled_indices = sampled_indices[:calendar_day_count]
        sample = [
            value
            for day_index in sampled_indices
            for value in day_values[day_index]
        ]
        if sample:
            median = _median(sample)
            if median is not None:
                bootstrap_medians.append(float(median))

    interval = None
    if bootstrap_medians:
        interval = {
            "lower_95": round(_numeric_quantile(bootstrap_medians, 0.025), 6),
            "upper_95": round(_numeric_quantile(bootstrap_medians, 0.975), 6),
        }
    return {
        "status": "available" if interval is not None else "no_bootstrap_samples",
        "calendar_day_count": calendar_day_count,
        "expected_block_length_days": block_length_days,
        "median_ci_95": interval,
        "bootstrap_replicates": len(bootstrap_medians),
        "bootstrap_seed": CLUSTER_BOOTSTRAP_SEED + seed_offset,
        "method": "Non-circular moving-block bootstrap over consecutive UTC calendar days; all eligible episode values from sampled days remain together.",
    }


def _entry_price_timing_detail(episode: dict[str, Any]) -> dict[str, Any] | None:
    """Signed Early-versus-Confirmed 2x entry-price comparison for one episode."""
    early = _find_execution_test(episode, "early_trigger_execution_tests", 2.0)
    confirmed = _find_execution_test(episode, "execution_tests", 2.0)
    if early is None or confirmed is None:
        return None
    early_price = early.get("entry_price")
    confirmed_price = confirmed.get("entry_price")
    if early_price is None or confirmed_price is None:
        return {
            "status": "unavailable_missing_entry_price",
            "positive_means_early_entry_more_favourable": True,
        }
    early_entry_ms = early.get("entry_time_ms")
    confirmed_entry_ms = confirmed.get("entry_time_ms")
    if early_entry_ms is not None and confirmed_entry_ms is not None:
        if int(early_entry_ms) >= int(confirmed_entry_ms):
            raise ValueError("Early Entry must precede the Confirmed Entry for price comparison")
    side = str(episode.get("side") or "").upper()
    if side not in {"LONG", "SHORT"}:
        return {
            "status": "unavailable_missing_or_invalid_side",
            "positive_means_early_entry_more_favourable": True,
        }
    direction = 1.0 if side == "LONG" else -1.0
    advantage = (float(confirmed_price) - float(early_price)) * direction
    if abs(advantage) < 1e-6:
        advantage = 0.0
    early_risk = early.get("risk_price")
    early_median_range = early.get("median_prior_1m_range")
    normalized_r = (
        advantage / float(early_risk)
        if early_risk is not None and float(early_risk) > 0 else None
    )
    normalized_range = (
        advantage / float(early_median_range)
        if early_median_range is not None and float(early_median_range) > 0 else None
    )
    return {
        "status": "available",
        "stop_buffer_multiple": 2.0,
        "early_entry_price": round(float(early_price), 8),
        "confirmed_entry_price": round(float(confirmed_price), 8),
        "early_price_advantage_in_trade_direction_usdt": round(advantage, 8),
        "advantage_in_early_r": round(normalized_r, 8) if normalized_r is not None else None,
        "advantage_in_early_prior_15_1m_median_ranges": round(normalized_range, 8) if normalized_range is not None else None,
        "positive_means_early_entry_more_favourable": True,
    }


def _paired_entry_price_advantage_diagnostics(
    confirmed_episodes: list[dict[str, Any]],
) -> dict[str, Any]:
    observations: list[dict[str, Any]] = []
    missing_comparison_count = 0
    for episode in confirmed_episodes:
        detail = _entry_price_timing_detail(episode)
        if detail is None or detail.get("status") != "available":
            missing_comparison_count += 1
            continue
        if (
            detail.get("advantage_in_early_r") is None
            or detail.get("advantage_in_early_prior_15_1m_median_ranges") is None
        ):
            missing_comparison_count += 1
            continue
        observations.append({
            "event_time_ms": int(episode["event_time_ms"]),
            "side": str(episode.get("side") or "").upper(),
            "advantage_usdt": float(detail["early_price_advantage_in_trade_direction_usdt"]),
            "advantage_early_r": float(detail["advantage_in_early_r"]),
            "advantage_early_range": float(detail["advantage_in_early_prior_15_1m_median_ranges"]),
        })

    def summarize(rows: list[dict[str, Any]], *, include_intervals: bool) -> dict[str, Any]:
        raw = [row["advantage_usdt"] for row in rows]
        risk = [row["advantage_early_r"] for row in rows]
        normalized_range = [row["advantage_early_range"] for row in rows]
        result: dict[str, Any] = {
            "matched_episode_count": len(rows),
            "early_price_more_favourable_count": sum(value > 0 for value in raw),
            "confirmed_price_more_favourable_count": sum(value < 0 for value in raw),
            "equal_entry_price_count": sum(value == 0 for value in raw),
            "early_price_advantage_usdt": {
                "median": _median(raw),
                "p25": _numeric_quantile(raw, 0.25),
                "p75": _numeric_quantile(raw, 0.75),
                "positive_means_early_entry_more_favourable": True,
            },
            "early_price_advantage_in_early_r": {
                "median": _median(risk),
                "p25": _numeric_quantile(risk, 0.25),
                "p75": _numeric_quantile(risk, 0.75),
            },
            "early_price_advantage_in_early_prior_15_1m_median_ranges": {
                "median": _median(normalized_range),
                "p25": _numeric_quantile(normalized_range, 0.25),
                "p75": _numeric_quantile(normalized_range, 0.75),
            },
        }
        if include_intervals:
            risk_observations = [
                (row["event_time_ms"], row["advantage_early_r"]) for row in rows
            ]
            range_observations = [
                (row["event_time_ms"], row["advantage_early_range"]) for row in rows
            ]
            result["early_price_advantage_in_early_r"]["bootstrap_intervals_by_block_length_days"] = {
                "1": _daily_cluster_bootstrap_median(
                    risk_observations, seed_offset=301
                ),
                "3": _calendar_block_bootstrap_median_interval(
                    risk_observations, 3, seed_offset=303
                ),
                "7": _calendar_block_bootstrap_median_interval(
                    risk_observations, 7, seed_offset=307
                ),
            }
            result["early_price_advantage_in_early_prior_15_1m_median_ranges"]["bootstrap_intervals_by_block_length_days"] = {
                "1": _daily_cluster_bootstrap_median(
                    range_observations, seed_offset=311
                ),
                "3": _calendar_block_bootstrap_median_interval(
                    range_observations, 3, seed_offset=313
                ),
                "7": _calendar_block_bootstrap_median_interval(
                    range_observations, 7, seed_offset=317
                ),
            }
        return result

    by_side = {
        side: summarize(
            [row for row in observations if row["side"] == side],
            include_intervals=False,
        )
        for side in ("LONG", "SHORT")
    }
    return {
        "status": "available" if observations else "no_matched_price_comparisons",
        "conditioned_on": "the same episodes that eventually reached CONFIRMED; not an unconditional Early-entry signal quality estimate",
        "stop_buffer_multiple": 2.0,
        "matched_episode_count": len(observations),
        "expected_confirmed_episode_count": len(confirmed_episodes),
        "missing_price_or_early_normalizer_count": missing_comparison_count,
        "positive_means_early_entry_more_favourable": True,
        "method": "For each matched episode, (Confirmed next-1M-open price minus Early next-1M-open price) multiplied by trade direction. Normalize by that episode's Early risk_price and Early prior-15-bar median 1M range. Bootstrap medians by intact UTC event days and 3/7-day moving calendar blocks.",
        "overall": summarize(observations, include_intervals=True),
        "by_side": by_side,
        "interpretation_limits": [
            "This compares simulated next-open prices only; it is not realized slippage, net execution quality, or PnL.",
            "Early and Confirmed each keep their own prior-15-bar median range, Stop, TP1, TP2, and forward horizon; normalized price advantage is not a same-price-level outcome comparison.",
            "The cohort is conditional on eventual CONFIRMED status and excludes invalidated Early candidates.",
            "Intervals are descriptive sensitivity ranges, not significance tests or out-of-sample evidence.",
        ],
    }


def _paired_entry_timing_block_bootstrap(
    episodes: list[dict[str, Any]],
) -> dict[str, Any]:
    observations: list[tuple[int, dict[str, bool]]] = []
    for episode in episodes:
        early = _find_execution_test(episode, "early_trigger_execution_tests", 2.0)
        confirmed = _find_execution_test(episode, "execution_tests", 2.0)
        if early is None or confirmed is None:
            continue
        early_outcome = str(early.get("outcome") or "")
        confirmed_outcome = str(confirmed.get("outcome") or "")
        if not early_outcome or not confirmed_outcome:
            continue
        observations.append((
            int(episode["event_time_ms"]),
            {
                "early_tp2": early_outcome in TP2_OUTCOMES,
                "confirmed_tp2": confirmed_outcome in TP2_OUTCOMES,
                "early_stop": early_outcome in STOP_BEFORE_TP1_OUTCOMES,
                "confirmed_stop": confirmed_outcome in STOP_BEFORE_TP1_OUTCOMES,
            },
        ))

    day_coverage = _event_day_coverage([
        {"event_time_ms": event_time_ms} for event_time_ms, _ in observations
    ])
    metric_specs = {
        "tp2_reached_2x": ("early_tp2", "confirmed_tp2"),
        "stop_before_tp1_2x": ("early_stop", "confirmed_stop"),
    }
    metrics: dict[str, Any] = {}
    for metric_index, (name, (early_key, confirmed_key)) in enumerate(metric_specs.items()):
        matched = [
            (event_time_ms, flags[early_key], flags[confirmed_key])
            for event_time_ms, flags in observations
        ]
        n = len(matched)
        early_count = sum(row[1] for row in matched)
        confirmed_count = sum(row[2] for row in matched)
        both = sum(row[1] and row[2] for row in matched)
        early_only = sum(row[1] and not row[2] for row in matched)
        confirmed_only = sum(not row[1] and row[2] for row in matched)
        neither = sum(not row[1] and not row[2] for row in matched)

        intervals = {}
        for block_length in (1, 3, 7):
            if block_length == 1:
                # Day-cluster resampling; retain the existing event-day bootstrap definition.
                grouped: dict[str, list[tuple[bool, bool]]] = defaultdict(list)
                for event_time_ms, early_ok, confirmed_ok in matched:
                    grouped[_utc_event_day(event_time_ms)].append((early_ok, confirmed_ok))
                days = [grouped[day] for day in sorted(grouped)]
                day_count = len(days)
                if day_count < 2:
                    result = {
                        "status": "insufficient_event_day_clusters",
                        "event_day_cluster_count": day_count,
                        "early_minus_confirmed_difference_ci_95": None,
                        "bootstrap_replicates": 0,
                    }
                else:
                    rng = random.Random(CLUSTER_BOOTSTRAP_SEED + 101 + metric_index)
                    deltas: list[float] = []
                    for _ in range(CLUSTER_BOOTSTRAP_REPLICATES):
                        sample = [
                            pair
                            for _ in range(day_count)
                            for pair in days[rng.randrange(day_count)]
                        ]
                        early_rate = sum(pair[0] for pair in sample) / len(sample)
                        confirmed_rate = sum(pair[1] for pair in sample) / len(sample)
                        deltas.append(early_rate - confirmed_rate)
                    deltas.sort()

                    def percentile(probability: float) -> float:
                        position = (len(deltas) - 1) * probability
                        lower_index = int(math.floor(position))
                        upper_index = int(math.ceil(position))
                        weight = position - lower_index
                        return (
                            deltas[lower_index] * (1.0 - weight)
                            + deltas[upper_index] * weight
                        )

                    result = {
                        "status": "available",
                        "event_day_cluster_count": day_count,
                        "early_minus_confirmed_difference_ci_95": {
                            "lower_95": round(percentile(0.025), 6),
                            "upper_95": round(percentile(0.975), 6),
                        },
                        "bootstrap_replicates": len(deltas),
                        "bootstrap_seed": CLUSTER_BOOTSTRAP_SEED + 101 + metric_index,
                        "method": "Resample UTC event days with replacement; keep matched Early/Confirmed outcomes paired within each sampled day.",
                    }
            else:
                result = _paired_rate_difference_bootstrap(
                    matched,
                    block_length,
                    seed_offset=201 + metric_index * 17 + block_length,
                )
            result["block_length_days"] = block_length
            intervals[str(block_length)] = result

        metrics[name] = {
            "matched_episode_count": n,
            "early_success_count": early_count,
            "early_success_rate": _rate(early_count, n),
            "confirmed_success_count": confirmed_count,
            "confirmed_success_rate": _rate(confirmed_count, n),
            "early_minus_confirmed_difference": _rate(early_count, n) - _rate(confirmed_count, n) if n else None,
            "paired_outcome_counts": {
                "both_success": both,
                "early_only_success": early_only,
                "confirmed_only_success": confirmed_only,
                "neither_success": neither,
            },
            "bootstrap_intervals_by_block_length_days": intervals,
        }

    return {
        "status": "available" if observations else "no_matched_executions",
        "conditioned_on": "same episodes that eventually reached CONFIRMED; not an unconditional Early-entry signal comparison",
        "stop_buffer_multiple": 2.0,
        "matched_episode_count": len(observations),
        "event_day_coverage": day_coverage,
        "metrics": metrics,
        "interpretation_limits": [
            "Early and Confirmed variants are paired on the same event episodes but use their own next-1M-open Entry, forward horizon, and recalculated fixed-R barriers; they are not evaluated at identical absolute price levels.",
            "The matched cohort is conditioned on eventual CONFIRMED status and cannot estimate the unconditional quality of all Early candidates.",
            "Block lengths of 1, 3, and 7 calendar days are sensitivity checks; they do not identify true multi-day market campaigns.",
            "Confidence intervals are descriptive and do not establish statistical significance or out-of-sample superiority.",
        ],
    }



def _selected_episode_rows(
    selected_report: dict[str, Any] | None,
    broad_by_key: dict[tuple[str, int], dict[str, Any]],
) -> list[dict[str, Any]]:
    if selected_report is None:
        return []

    rows = []
    seen: set[tuple[str, int]] = set()
    for setup in selected_report.get("selected_setups") or []:
        setup_id = str(setup.get("setup_id") or "")
        side = str(setup.get("side") or "").upper()
        episodes = setup.get("episodes") or ([setup["episode"]] if setup.get("episode") else [])
        for selected in episodes:
            event_ms_raw = selected.get("event_time_ms")
            if event_ms_raw is None:
                raise ValueError(f"Selected episode has no event_time_ms: {setup_id}")
            key = (side, int(event_ms_raw))
            if key in seen:
                raise ValueError(f"Duplicate selected episode key: {key}")
            seen.add(key)
            broad = broad_by_key.get(key)
            if broad is None:
                raise ValueError(f"Selected episode is absent from Broad Audit: {key}")
            if str(broad.get("final_state") or "").upper() != "CONFIRMED":
                raise ValueError(f"Selected episode is not CONFIRMED in Broad Audit: {key}")

            rows.append({
                "setup_id": setup_id,
                "side": side,
                "event_time_utc": selected.get("event_time_utc"),
                "event_time_ms": int(event_ms_raw),
                "episode_index": selected.get("episode_index"),
                "episode_role": selected.get("episode_role"),
                "micro_break_attempts": broad.get("micro_break_attempts"),
                "reclaim_count": broad.get("reclaim_count"),
                "first_trigger_time_ms": broad.get("first_trigger_time_ms"),
                "trigger_time_ms": broad.get("trigger_time_ms"),
                "confirmation_time_ms": broad.get("confirmation_time_ms"),
                "event_to_confirmation_minutes": (
                    (int(broad["confirmation_time_ms"]) - int(broad["event_time_ms"])) / 60_000
                    if broad.get("confirmation_time_ms") is not None else None
                ),
                "prior_4h_directional_edge": _edge_bucket(broad, "4h"),
                "prior_24h_directional_edge": _edge_bucket(broad, "24h"),
                "prior_4h_range_position_from_directional_edge": _directional_range_position_fraction(broad, "4h"),
                "prior_24h_range_position_from_directional_edge": _directional_range_position_fraction(broad, "24h"),
                "confirmation_overshoot_vs_original_1m_edge_range_units": _initial_edge_overshoot_range_units(broad),
                "first_trigger_context": broad.get("first_trigger_context"),
                "entry_timing_price_advantage_2x": _entry_price_timing_detail(broad),
                "early_trigger_execution_outcomes": {
                    f"{multiple:g}x": next(
                        (
                            item.get("outcome")
                            for item in (broad.get("early_trigger_execution_tests") or [])
                            if abs(float(item.get("stop_buffer_multiple", -999)) - multiple) <= 1e-9
                        ),
                        None,
                    )
                    for multiple in STOP_BUFFERS
                },
                "first_trigger_to_confirmation_minutes": (
                    (int(broad["confirmation_time_ms"]) - int(broad["first_trigger_time_ms"])) / 60_000
                    if broad.get("confirmation_time_ms") is not None
                    and broad.get("first_trigger_time_ms") is not None else None
                ),
                "major_move_quality_profile": {
                    "period": _fixed_calendar_period(broad),
                    "prior_24h_range_position_bucket": _range_position_bucket(broad, "24h"),
                    "confirmation_overshoot_bucket": _initial_edge_overshoot_bucket(broad),
                },
                "execution_outcomes": {
                    f"{multiple:g}x": next(
                        (
                            item.get("outcome")
                            for item in (broad.get("execution_tests") or [])
                            if abs(float(item.get("stop_buffer_multiple", -999)) - multiple) <= 1e-9
                        ),
                        None,
                    )
                    for multiple in STOP_BUFFERS
                },
            })
    return rows


def _selected_setup_group_summary(selected_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize selected episodes by setup group so repeated episodes are not counted as separate setups."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in selected_rows:
        setup_id = str(row.get("setup_id") or "").strip()
        if not setup_id:
            raise ValueError("Selected episode row has no setup_id for group summary")
        grouped[setup_id].append(row)

    setup_groups: list[dict[str, Any]] = []
    for setup_id, rows in sorted(
        grouped.items(),
        key=lambda item: min(int(row["event_time_ms"]) for row in item[1]),
    ):
        sides = {str(row.get("side") or "").upper() for row in rows}
        if len(sides) != 1:
            raise ValueError(f"Selected setup group mixes trade directions: {setup_id}")
        price_rows = [
            row.get("entry_timing_price_advantage_2x") or {}
            for row in rows
        ]
        price_rows = [row for row in price_rows if row.get("status") == "available"]
        advantages = [
            float(row["early_price_advantage_in_trade_direction_usdt"])
            for row in price_rows
            if row.get("early_price_advantage_in_trade_direction_usdt") is not None
        ]
        advantages_r = [
            float(row["advantage_in_early_r"])
            for row in price_rows
            if row.get("advantage_in_early_r") is not None
        ]
        early_tp2 = sum(
            row.get("early_trigger_execution_outcomes", {}).get("2x") == "TP2_REACHED_AFTER_TP1"
            for row in rows
        )
        confirmed_tp2 = sum(
            row.get("execution_outcomes", {}).get("2x") == "TP2_REACHED_AFTER_TP1"
            for row in rows
        )
        setup_groups.append({
            "setup_id": setup_id,
            "side": next(iter(sides)),
            "episode_count": len(rows),
            "event_times_utc": [
                row.get("event_time_utc")
                for row in sorted(rows, key=lambda item: int(item["event_time_ms"]))
            ],
            "entry_price_advantage_2x": {
                "matched_episode_count": len(advantages),
                "early_price_more_favourable_episode_count": sum(value > 0 for value in advantages),
                "confirmed_price_more_favourable_episode_count": sum(value < 0 for value in advantages),
                "equal_entry_price_episode_count": sum(value == 0 for value in advantages),
                "median_early_price_advantage_usdt": _median(advantages),
                "median_early_price_advantage_in_early_r": _median(advantages_r),
            },
            "execution_outcomes_2x": {
                "early_tp2_episode_count": early_tp2,
                "confirmed_tp2_episode_count": confirmed_tp2,
                "episode_count": len(rows),
            },
        })

    group_usdt = [
        row["entry_price_advantage_2x"]["median_early_price_advantage_usdt"]
        for row in setup_groups
        if row["entry_price_advantage_2x"]["median_early_price_advantage_usdt"] is not None
    ]
    group_r = [
        row["entry_price_advantage_2x"]["median_early_price_advantage_in_early_r"]
        for row in setup_groups
        if row["entry_price_advantage_2x"]["median_early_price_advantage_in_early_r"] is not None
    ]
    positive_groups = sum(value > 0 for value in group_usdt)
    negative_groups = sum(value < 0 for value in group_usdt)
    return {
        "status": "available" if setup_groups else "no_selected_setup_groups",
        "setup_group_count": len(setup_groups),
        "episode_count": len(selected_rows),
        "groups_with_positive_median_early_price_advantage": positive_groups,
        "groups_with_negative_median_early_price_advantage": negative_groups,
        "groups_with_zero_median_early_price_advantage": sum(value == 0 for value in group_usdt),
        "unweighted_median_of_setup_group_medians_usdt": _median(group_usdt),
        "unweighted_median_of_setup_group_medians_in_early_r": _median(group_r),
        "setup_groups": setup_groups,
        "interpretation_limits": [
            "Repeated episodes remain separate episode rows but are grouped under one selected setup_id for setup-level summaries; for example, the two LONG 2026-12-16 episodes count as one setup group.",
            "Group medians are unweighted across setup groups; this prevents a group with multiple episodes from receiving extra weight in the setup-level centre.",
            "Only five selected setup groups are available; no confidence interval or deployable performance claim is calculated from this selected subset.",
            "TP2 counts remain episode outcome counts within each group and are not independent-trade counts.",
        ],
    }


def build_reversal_quality_report(
    audit: dict[str, Any],
    selected_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    episodes = audit.get("episodes")
    if not isinstance(episodes, list):
        raise ValueError("Broad Execution Audit must contain an episodes array")

    cutoff_ms = audit.get("data_cutoff_ms")
    if cutoff_ms is None:
        raise ValueError("Broad Execution Audit must declare data_cutoff_ms")
    cutoff_ms = int(cutoff_ms)
    if audit.get("post_cutoff_market_candles_used") is not False:
        raise ValueError("Audit does not confirm that post-cutoff candles were excluded")

    indexed: dict[tuple[str, int], dict[str, Any]] = {}
    for episode in episodes:
        side = str(episode.get("side") or "").upper()
        event_ms = int(episode.get("event_time_ms"))
        if event_ms > cutoff_ms:
            raise ValueError(f"Episode is after the hard data cutoff: {(side, event_ms)}")
        key = (side, event_ms)
        if key in indexed:
            raise ValueError(f"Duplicate Broad Audit episode key: {key}")
        indexed[key] = episode

    confirmed = [
        item for item in episodes
        if str(item.get("final_state") or "").upper() == "CONFIRMED"
    ]

    benchmark_version = audit.get("early_entry_benchmark_version")
    entry_timing_comparison = _entry_timing_comparison(episodes, benchmark_version)
    first_trigger_context_version = audit.get("first_trigger_context_version")
    first_trigger_quality = _first_trigger_quality_diagnostics(
        episodes, first_trigger_context_version, cutoff_ms
    )
    event_day_clustered_uncertainty = _event_day_clustered_uncertainty(episodes)
    if benchmark_version == "1.0":
        expected_triggered = sum(item.get("first_trigger_time_ms") is not None for item in episodes)
        if entry_timing_comparison["early_simulated_episode_count"] != expected_triggered:
            raise ValueError("Early Entry simulation coverage does not match all first-trigger episodes")

    attempt_groups = _group_episodes(episodes, _attempt_bucket)
    attempt_diagnostics = {}
    for bucket, group in sorted(
        attempt_groups.items(),
        key=lambda item: (item[0] == "missing", int(item[0].rstrip("+")) if item[0] != "missing" else 999),
    ):
        confirmed_group = [
            item for item in group
            if str(item.get("final_state") or "").upper() == "CONFIRMED"
        ]
        attempt_diagnostics[bucket] = {
            **_state_group(group),
            "post_entry_outcomes": _execution_by_buffer(confirmed_group),
        }

    reclaim_groups = _group_episodes(episodes, _reclaim_bucket)
    reclaim_diagnostics = {}
    for bucket, group in sorted(
        reclaim_groups.items(),
        key=lambda item: (item[0] == "missing", int(item[0].rstrip("+")) if item[0] != "missing" else 999),
    ):
        confirmed_group = [
            item for item in group
            if str(item.get("final_state") or "").upper() == "CONFIRMED"
        ]
        reclaim_diagnostics[bucket] = {
            **_state_group(group),
            "post_entry_outcomes": _execution_by_buffer(confirmed_group),
        }

    dimensions: dict[str, Any] = {}
    confirmed_dimensions = {
        "event_to_confirmation": _group_episodes(
            confirmed, _event_to_confirmation_bucket
        ),
        "side": _group_episodes(
            confirmed, lambda item: str(item.get("side") or "missing").upper()
        ),
        "prior_4h_directional_edge": _group_episodes(
            confirmed, lambda item: _edge_bucket(item, "4h")
        ),
        "prior_24h_directional_edge": _group_episodes(
            confirmed, lambda item: _edge_bucket(item, "24h")
        ),
    }
    for dimension, groups in confirmed_dimensions.items():
        dimensions[dimension] = {
            bucket: {
                "episode_count": len(group),
                "post_entry_outcomes": _execution_by_buffer(group),
            }
            for bucket, group in sorted(groups.items())
        }

    joint_diagnostics = {
        "prior_4h_edge_x_micro_break_attempts": _joint_group_diagnostics(
            episodes, "prior_4h_directional_edge", lambda item: _edge_bucket(item, "4h"),
            "micro_break_attempts", _attempt_bucket,
        ),
        "prior_24h_edge_x_micro_break_attempts": _joint_group_diagnostics(
            episodes, "prior_24h_directional_edge", lambda item: _edge_bucket(item, "24h"),
            "micro_break_attempts", _attempt_bucket,
        ),
        "prior_24h_edge_x_reclaim_count": _joint_group_diagnostics(
            episodes, "prior_24h_directional_edge", lambda item: _edge_bucket(item, "24h"),
            "reclaim_count", _reclaim_bucket,
        ),
        "side_x_micro_break_attempts": _joint_group_diagnostics(
            episodes, "side", lambda item: str(item.get("side") or "missing").upper(),
            "micro_break_attempts", _attempt_bucket,
        ),
        "micro_break_attempts_x_confirmation_delay": _joint_group_diagnostics(
            confirmed, "micro_break_attempts", _attempt_bucket,
            "event_to_confirmation", _event_to_confirmation_bucket,
            confirmed_only=True,
        ),
        "prior_24h_edge_x_confirmation_delay": _joint_group_diagnostics(
            confirmed, "prior_24h_directional_edge", lambda item: _edge_bucket(item, "24h"),
            "event_to_confirmation", _event_to_confirmation_bucket,
            confirmed_only=True,
        ),
    }

    directional_range_position_diagnostics = {
        timeframe: {
            side: _single_dimension_diagnostics(
                [item for item in episodes if str(item.get("side") or "").upper() == side],
                lambda item, tf=timeframe: _range_position_bucket(item, tf),
            )
            for side in ("LONG", "SHORT")
        }
        for timeframe in ("4h", "24h")
    }
    initial_edge_overshoot_diagnostics = {
        side: _single_dimension_diagnostics(
            [item for item in confirmed if str(item.get("side") or "").upper() == side],
            _initial_edge_overshoot_bucket,
        )
        for side in ("LONG", "SHORT")
    }
    chronological_stability = _chronological_stability(episodes)

    selected_rows = _selected_episode_rows(selected_report, indexed)
    selected_setup_group_summary = _selected_setup_group_summary(selected_rows)
    state_counts = Counter(
        str(item.get("final_state") or "MISSING").upper() for item in episodes
    )

    return {
        "schema_version": "1.9",
        "report_type": "BTCUSDT_REVERSAL_QUALITY_DIAGNOSTICS",
        "method": "descriptive_grouping_of_existing_replay_audit_only",
        "data_integrity": {
            "symbol": audit.get("symbol"),
            "market": audit.get("market"),
            "data_cutoff_ms": cutoff_ms,
            "data_cutoff_utc": audit.get("data_cutoff_utc"),
            "post_cutoff_market_candles_used": False,
            "episode_count": len(episodes),
            "final_state_counts": dict(sorted(state_counts.items())),
            "confirmed_episode_count": len(confirmed),
            "early_entry_benchmark_version": benchmark_version,
            "first_trigger_context_version": first_trigger_context_version,
            "first_trigger_context_captured_count": first_trigger_quality["context_captured_count"],
            "trigger_bearing_episode_count": entry_timing_comparison["trigger_bearing_episode_count"],
            "selected_episode_count": len(selected_rows),
            "selected_setup_count": (
                selected_report.get("selected_setup_count")
                if selected_report is not None else None
            ),
        },
        "definitions": {
            "micro_break_attempt_buckets": {
                "0": "No micro-break attempt",
                "1": "Exactly one micro-break attempt",
                "2": "Exactly two micro-break attempts",
                "3+": "Three or more micro-break attempts",
            },
            "reclaim_buckets": {
                "0": "No reclaim",
                "1": "One reclaim",
                "2+": "Two or more reclaims",
            },
            "tp1_reached": sorted(TP1_OUTCOMES),
            "tp2_reached": sorted(TP2_OUTCOMES),
            "stop_before_tp1": sorted(STOP_BEFORE_TP1_OUTCOMES),
            "confirmation_delay": {
                "le_15m": "15 minutes or less",
                "16_to_30m": "More than 15 and up to 30 minutes",
                "gt_30m": "More than 30 minutes",
            },
            "directional_range_position": {
                "formula": "LONG=(event_extreme-prior_low)/(prior_high-prior_low); SHORT=(prior_high-event_extreme)/(prior_high-prior_low)",
                "buckets": ["at_or_beyond_prior_edge", "0_to_10pct", "10_to_20pct", "20_to_40pct", "over_40pct", "missing"],
                "source": "4h/24h fully closed candles strictly before the event",
            },
            "confirmation_overshoot_vs_original_1m_edge": {
                "formula": "signed favorable distance from original event candidate_edge_1m to closed 15M confirmation_close / median range of prior 15x1M candles",
                "buckets": ["at_or_inside_original_edge", "0_to_0_5_range", "0_5_to_1_range", "1_to_2_range", "over_2_ranges", "missing"],
                "source": "confirmation close and 15 preceding 1M candles, all before next-1M-open Entry",
                "rearmed_episode_note": "Always measured relative to the original event edge; it is not a reconstruction of the later re-armed micro-edge",
            },
            "chronological_stability_split": "2026-12-11T00:00:00Z fixed split; descriptive only, no model fitting",
            "confidence_intervals": "95% Wilson score intervals for binomial confirmation and execution rates",
            "rates_denominator": "Episodes with an execution result at the relevant stop buffer",
        },
        "candidate_confirmation_by_micro_break_attempts": attempt_diagnostics,
        "candidate_confirmation_by_reclaim_count": reclaim_diagnostics,
        "post_entry_outcomes_by_dimension": dimensions,
        "joint_feature_diagnostics": joint_diagnostics,
        "directional_range_position_by_side": directional_range_position_diagnostics,
        "confirmed_initial_edge_overshoot_by_side": initial_edge_overshoot_diagnostics,
        "major_move_quality_interaction": _major_move_quality_interaction(confirmed),
        "entry_timing_comparison": entry_timing_comparison,
        "first_trigger_quality_diagnostics": first_trigger_quality,
        "event_day_clustered_uncertainty": event_day_clustered_uncertainty,
        "chronological_stability": chronological_stability,
        "selected_episode_cross_check": selected_rows,
        "selected_setup_group_summary": selected_setup_group_summary,
        "interpretation_limits": [
            "This report groups existing audit outcomes; it does not recalculate signals or change Entry, Stop, TP1, or TP2.",
            "Confirmation rate and post-Entry TP outcomes answer different questions and must not be conflated.",
            "Stop-buffer variants reuse the same episode and are sensitivity tests, not independent trades.",
            "Episodes can belong to the same broader market move; episode counts are not an independent-trade sample.",
            "The report is descriptive and does not establish statistical significance, expectancy, or a deployable filter.",
            "No candles after data_cutoff_ms are accepted by this diagnostic builder.",
            "Directional range-position bins are continuous location descriptors, not evidence of a universal edge threshold.",
            "Confirmation overshoot is computed at the closed confirmation candle before Entry; it is not an independent predictor from the confirmation process.",
            "The Dec 11 chronological split checks descriptive stability only and is not a statistically powered out-of-sample test.",
            "Early-versus-15M-confirmation entry results use separate forward horizons and recalculated risk/target levels under the same formula; they do not compare identical absolute Stop/TP prices.",
            "If entry_timing_comparison.status is awaiting_local_replay_refresh, no Early Entry outcomes have been generated from the old confirmation-only audit.",
            "First-trigger quality groups use only the first closed 1M trigger candle and the 15 preceding closed 1M candles; later reclaim/attempt/confirmation details are excluded from feature inputs.",
            "If first_trigger_quality_diagnostics.status is awaiting_local_replay_refresh, no candle-shape or normalized first-trigger statistics are inferred from the older audit.",
            "Event-day cluster-bootstrap intervals resample UTC event dates as intact clusters; they do not prove independence across dates or identify true campaign boundaries.",
            "Three- and seven-day moving-block bootstrap intervals preserve consecutive UTC date blocks as sensitivity checks; they are not true market-campaign identifiers.",
            "Paired Early-versus-Confirmed clustered intervals use only the same episodes that eventually CONFIRMED and remain conditional timing comparisons.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="TOP_BOTTOM_EXECUTION_AUDIT.json")
    parser.add_argument("--selected-report", default="BTCUSDT_SELECTED_SETUP_AUDIT.json")
    parser.add_argument("--output", default="BTCUSDT_REVERSAL_QUALITY_DIAGNOSTICS.json")
    args = parser.parse_args()

    audit = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))
    selected_path = Path(args.selected_report)
    selected = (
        json.loads(selected_path.read_text(encoding="utf-8-sig"))
        if selected_path.exists() else None
    )
    report = build_reversal_quality_report(audit, selected)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    state = report["data_integrity"]["final_state_counts"]
    print(
        "reversal_quality_diagnostics: PASS "
        f"({report['data_integrity']['episode_count']} episodes / "
        f"{report['data_integrity']['confirmed_episode_count']} confirmed / "
        f"{report['data_integrity']['selected_episode_count']} selected; "
        f"cutoff={report['data_integrity']['data_cutoff_utc']}; "
        f"states={dict(state)})"
    )
    print(f"output: {output}")


if __name__ == "__main__":
    main()
