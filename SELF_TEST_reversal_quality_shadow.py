#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synthetic regression tests for analyze_reversal_quality_shadow.py."""
from __future__ import annotations

import tempfile
from pathlib import Path

from analyze_reversal_quality_shadow import build_reversal_quality_report


def _episode(
    event_ms: int,
    state: str,
    attempts: int,
    reclaims: int,
    outcomes: dict[float, str] | None = None,
    early_outcomes: dict[float, str] | None = None,
) -> dict:
    tests = []
    for multiple in (1.0, 2.0, 3.0):
        if state == "CONFIRMED":
            tests.append({
                "stop_buffer_multiple": multiple,
                "median_prior_1m_range": 10.0,
                "outcome": (outcomes or {}).get(multiple, "STOP_BEFORE_TP1"),
            })
    early_tests = []
    first_trigger_ms = event_ms + 60_000 if attempts > 0 else None
    if first_trigger_ms is not None:
        for multiple in (1.0, 2.0, 3.0):
            early_tests.append({
                "stop_buffer_multiple": multiple,
                "signal_close_time_ms": first_trigger_ms,
                "entry_time_ms": first_trigger_ms + 1,
                "entry_price": 100.0,
                "outcome": (early_outcomes or {}).get(
                    multiple,
                    (outcomes or {}).get(multiple, "STOP_BEFORE_TP1"),
                ),
            })
    return {
        "side": "LONG",
        "event_time_ms": event_ms,
        "final_state": state,
        "micro_break_attempts": attempts,
        "reclaim_count": reclaims,
        "first_trigger_time_ms": first_trigger_ms,
        "early_trigger_execution_tests": early_tests,
        "event_extreme": 94.0,
        "candidate_edge_1m": 100.0,
        "confirmation_close": 102.0 if state == "CONFIRMED" else None,
        "confirmation_time_ms": event_ms + 15 * 60_000 if state == "CONFIRMED" else None,
        "prior_range_location": {
            "4h": {"prior_high": 110.0, "prior_low": 90.0, "directional_edge_20pct": True},
            "24h": {"prior_high": 120.0, "prior_low": 80.0, "directional_edge_20pct": False},
        },
        "execution_tests": tests,
    }


def run() -> None:
    cutoff = 10_000_000
    episodes = [
        _episode(1_000_000, "INVALIDATED", 0, 0),
        _episode(2_000_000, "CONFIRMED", 1, 0, {
            1.0: "TP2_REACHED_AFTER_TP1",
            2.0: "TP2_REACHED_AFTER_TP1",
            3.0: "STOP_BEFORE_TP1",
        }),
        _episode(3_000_000, "CONFIRMED", 2, 1, {
            1.0: "STOP_BEFORE_TP1",
            2.0: "TP1_THEN_STOP_BEFORE_TP2",
            3.0: "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        }),
        _episode(4_000_000, "INVALIDATED", 3, 2, early_outcomes={
            1.0: "TP2_REACHED_AFTER_TP1",
            2.0: "TP2_REACHED_AFTER_TP1",
            3.0: "TP2_REACHED_AFTER_TP1",
        }),
        _episode(5_000_000, "CONFIRMED", 4, 3, {
            1.0: "TP2_REACHED_AFTER_TP1",
            2.0: "TP2_REACHED_AFTER_TP1",
            3.0: "TP2_REACHED_AFTER_TP1",
        }),
    ]
    audit = {
        "symbol": "BTCUSDT",
        "market": "USD-M FUTURES",
        "data_cutoff_ms": cutoff,
        "data_cutoff_utc": "1970-01-01T02:46:40Z",
        "post_cutoff_market_candles_used": False,
        "early_entry_benchmark_version": "1.0",
        "episodes": episodes,
    }
    selected = {
        "selected_setup_count": 1,
        "selected_setups": [{
            "setup_id": "LONG_TEST",
            "side": "LONG",
            "episodes": [{
                "event_time_ms": 2_000_000,
                "event_time_utc": "1970-01-01T00:33:20Z",
                "episode_index": 1,
                "episode_role": "primary_reference_match",
            }],
        }],
    }

    report = build_reversal_quality_report(audit, selected)
    assert report["data_integrity"]["episode_count"] == 5
    assert report["data_integrity"]["confirmed_episode_count"] == 3
    assert report["data_integrity"]["selected_episode_count"] == 1

    timing = report["entry_timing_comparison"]
    assert timing["status"] == "available"
    assert timing["trigger_bearing_episode_count"] == 4
    assert timing["early_simulated_episode_count"] == 4
    assert timing["paired_confirmed_timing_comparison"]["matched_confirmed_episode_count"] == 3
    assert timing["paired_confirmed_timing_comparison"]["first_trigger_to_confirmation_delay_minutes"]["median"] == 14
    invalidated_early = timing["early_entry_outcomes_by_terminal_state"]["INVALIDATED"]
    assert invalidated_early["episode_count"] == 1
    assert invalidated_early["outcomes_by_stop_buffer"]["2x"]["tp2_reached_count"] == 1
    paired_2x = timing["paired_confirmed_timing_comparison"]["by_stop_buffer"]["2x"]
    assert paired_2x["tp2_pairing"]["both_success"] == 2
    assert paired_2x["tp2_pairing"]["neither_success"] == 1
    assert paired_2x["matched_episode_count"] == 3

    attempts = report["candidate_confirmation_by_micro_break_attempts"]
    assert attempts["0"]["episode_count"] == 1
    assert attempts["0"]["confirmed_count"] == 0
    assert attempts["1"]["confirmed_count"] == 1
    assert attempts["2"]["confirmation_rate"] == 1.0
    assert attempts["3+"]["invalidated_count"] == 1
    assert attempts["1"]["post_entry_outcomes"]["2x"]["tp2_reached_count"] == 1
    assert attempts["2"]["post_entry_outcomes"]["2x"]["tp1_reached_count"] == 1
    assert attempts["3+"]["post_entry_outcomes"]["2x"]["tp2_reached_count"] == 1

    reclaim = report["candidate_confirmation_by_reclaim_count"]
    assert reclaim["0"]["episode_count"] == 2
    assert reclaim["1"]["confirmed_count"] == 1
    assert reclaim["2+"]["episode_count"] == 2

    by_delay = report["post_entry_outcomes_by_dimension"]["event_to_confirmation"]
    assert by_delay["le_15m"]["episode_count"] == 3
    assert by_delay["le_15m"]["post_entry_outcomes"]["2x"]["sample_count"] == 3
    assert report["post_entry_outcomes_by_dimension"]["prior_4h_directional_edge"]["edge"]["episode_count"] == 3
    assert report["post_entry_outcomes_by_dimension"]["prior_24h_directional_edge"]["not_edge"]["episode_count"] == 3

    selected_rows = report["selected_episode_cross_check"]
    assert len(selected_rows) == 1
    assert selected_rows[0]["setup_id"] == "LONG_TEST"
    assert selected_rows[0]["micro_break_attempts"] == 1
    assert selected_rows[0]["execution_outcomes"]["2x"] == "TP2_REACHED_AFTER_TP1"
    assert selected_rows[0]["early_trigger_execution_outcomes"]["2x"] == "TP2_REACHED_AFTER_TP1"
    assert selected_rows[0]["first_trigger_to_confirmation_minutes"] == 14
    assert selected_rows[0]["prior_4h_directional_edge"] == "edge"
    assert selected_rows[0]["prior_24h_directional_edge"] == "not_edge"
    assert selected_rows[0]["event_to_confirmation_minutes"] == 15
    assert selected_rows[0]["prior_4h_range_position_from_directional_edge"] == 0.2
    assert selected_rows[0]["prior_24h_range_position_from_directional_edge"] == 0.35
    assert selected_rows[0]["confirmation_overshoot_vs_original_1m_edge_range_units"] == 0.2
    assert selected_rows[0]["major_move_quality_profile"] == {
        "period": "early_window_before_2026-12-11",
        "prior_24h_range_position_bucket": "20_to_40pct",
        "confirmation_overshoot_bucket": "0_to_0_5_range",
    }

    major = report["major_move_quality_interaction"]
    assert major["conditioned_on"] == "final_state_CONFIRMED_only"
    assert major["coverage"]["confirmed_episode_count"] == 3
    assert major["coverage"]["episodes_with_both_features"] == 3
    assert sum(row["confirmed_episode_count"] for row in major["overall"]) == 3
    assert sum(
        row["confirmed_episode_count"]
        for rows in major["by_period"].values()
        for row in rows
    ) == 3
    matching = next(
        row for row in major["overall"]
        if row["side"] == "LONG"
        and row["prior_24h_range_position_bucket"] == "20_to_40pct"
        and row["confirmation_overshoot_bucket"] == "0_to_0_5_range"
    )
    assert matching["confirmed_episode_count"] == 3
    assert matching["post_entry_outcomes_by_stop_buffer"]["2x"]["tp2_reached_count"] == 2
    assert matching["post_entry_outcomes_by_stop_buffer"]["2x"]["tp2_reached_wilson_95"] is not None
    assert major["by_period"]["later_window_from_2026-12-11"] == []

    range_diag = report["directional_range_position_by_side"]
    assert range_diag["4h"]["LONG"]["10_to_20pct"]["episode_count"] == 5
    assert range_diag["24h"]["LONG"]["20_to_40pct"]["episode_count"] == 5
    assert range_diag["4h"]["LONG"]["10_to_20pct"]["confirmation_rate_wilson_95"]["lower_95"] > 0
    overshoot = report["confirmed_initial_edge_overshoot_by_side"]["LONG"]
    assert overshoot["0_to_0_5_range"]["episode_count"] == 3
    assert overshoot["0_to_0_5_range"]["post_entry_outcomes"]["2x"]["tp2_reached_wilson_95"]["upper_95"] <= 1
    stability = report["chronological_stability"]
    assert stability["split_utc"] == "2026-12-11T00:00:00Z"
    assert stability["periods"][0]["episode_count"] == 5
    assert stability["periods"][1]["episode_count"] == 0
    assert stability["periods"][0]["by_micro_break_attempts"]["1"]["episode_count"] == 1

    joint = report["joint_feature_diagnostics"]
    assert sum(x["episode_count"] for x in joint["prior_24h_edge_x_micro_break_attempts"]) == 5
    edge_attempt = next(
        x for x in joint["prior_24h_edge_x_micro_break_attempts"]
        if x["prior_24h_directional_edge"] == "not_edge" and x["micro_break_attempts"] == "1"
    )
    assert edge_attempt["confirmed_count"] == 1
    assert edge_attempt["post_entry_outcomes"]["2x"]["tp2_reached_count"] == 1
    assert sum(x["episode_count"] for x in joint["side_x_micro_break_attempts"]) == 5
    delay_rows = joint["micro_break_attempts_x_confirmation_delay"]
    assert sum(x["episode_count"] for x in delay_rows) == 3
    assert all(x["confirmed_count"] == x["episode_count"] for x in delay_rows)

    # An audit that claims Early benchmark availability must simulate every trigger-bearing episode.
    broken_audit = dict(audit)
    broken_audit["episodes"] = [dict(item) for item in episodes]
    broken_audit["episodes"][1]["early_trigger_execution_tests"] = []
    try:
        build_reversal_quality_report(broken_audit)
    except ValueError as exc:
        assert "Early Entry benchmark missing" in str(exc)
    else:
        raise AssertionError("missing Early Entry simulation was accepted")

    # Old confirmation-only reports remain readable but do not fabricate Early outcomes.
    legacy_audit = dict(audit)
    legacy_audit.pop("early_entry_benchmark_version")
    legacy_report = build_reversal_quality_report(legacy_audit)
    assert legacy_report["entry_timing_comparison"]["status"] == "awaiting_local_replay_refresh"

    # Future-dated events and selected references absent from Broad Audit must fail closed.
    future_audit = dict(audit)
    future_audit["episodes"] = episodes + [_episode(cutoff + 1, "INVALIDATED", 0, 0)]
    try:
        build_reversal_quality_report(future_audit)
    except ValueError as exc:
        assert "hard data cutoff" in str(exc)
    else:
        raise AssertionError("post-cutoff episode was accepted")

    missing_selected = {
        "selected_setups": [{
            "setup_id": "MISSING",
            "side": "SHORT",
            "episodes": [{"event_time_ms": 9_000_000}],
        }],
    }
    try:
        build_reversal_quality_report(audit, missing_selected)
    except ValueError as exc:
        assert "absent from Broad Audit" in str(exc)
    else:
        raise AssertionError("selected episode absent from Broad Audit was accepted")

    print("reversal_quality_diagnostics_synthetic_tests: PASS")


if __name__ == "__main__":
    run()
