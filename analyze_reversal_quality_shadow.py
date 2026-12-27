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


def _outcome_metrics(episodes: list[dict[str, Any]], multiple: float) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    missing_execution = 0

    for episode in episodes:
        tests = episode.get("execution_tests") or []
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
        "tp2_reached_count": tp2_count,
        "tp2_reached_rate": _rate(tp2_count, sample_count),
        "stop_before_tp1_count": stop_count,
        "stop_before_tp1_rate": _rate(stop_count, sample_count),
        "neither_tp1_nor_stop_count": no_barrier_count,
        "truncated_outcome_count": truncated_count,
        "outcome_counts": dict(sorted(counts.items())),
    }


def _execution_by_buffer(episodes: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        f"{multiple:g}x": _outcome_metrics(episodes, multiple)
        for multiple in STOP_BUFFERS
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

    selected_rows = _selected_episode_rows(selected_report, indexed)
    state_counts = Counter(
        str(item.get("final_state") or "MISSING").upper() for item in episodes
    )

    return {
        "schema_version": "1.0",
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
            "rates_denominator": "Episodes with an execution result at the relevant stop buffer",
        },
        "candidate_confirmation_by_micro_break_attempts": attempt_diagnostics,
        "candidate_confirmation_by_reclaim_count": reclaim_diagnostics,
        "post_entry_outcomes_by_dimension": dimensions,
        "joint_feature_diagnostics": joint_diagnostics,
        "selected_episode_cross_check": selected_rows,
        "interpretation_limits": [
            "This report groups existing audit outcomes; it does not recalculate signals or change Entry, Stop, TP1, or TP2.",
            "Confirmation rate and post-Entry TP outcomes answer different questions and must not be conflated.",
            "Stop-buffer variants reuse the same episode and are sensitivity tests, not independent trades.",
            "Episodes can belong to the same broader market move; episode counts are not an independent-trade sample.",
            "The report is descriptive and does not establish statistical significance, expectancy, or a deployable filter.",
            "No candles after data_cutoff_ms are accepted by this diagnostic builder.",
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
