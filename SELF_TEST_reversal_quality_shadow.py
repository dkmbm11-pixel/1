#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synthetic regression tests for analyze_reversal_quality_shadow.py."""
from __future__ import annotations

import tempfile
from pathlib import Path

from analyze_reversal_quality_shadow import (
    _calendar_block_bootstrap_interval,
    _calendar_block_bootstrap_median_interval,
    _daily_cluster_bootstrap_median,
    _daily_cluster_bootstrap_rate,
    _entry_price_timing_detail,
    _paired_rate_difference_bootstrap,
    _selected_setup_group_summary,
    build_reversal_quality_report,
)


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
                "entry_time_ms": event_ms + 15 * 60_000 + 1,
                "entry_price": 101.0,
                "risk_price": 15.0,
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
                "risk_price": 5.0,
                "median_prior_1m_range": 10.0,
                "outcome": (early_outcomes or {}).get(
                    multiple,
                    (outcomes or {}).get(multiple, "STOP_BEFORE_TP1"),
                ),
            })
    first_trigger_context = None
    if first_trigger_ms is not None:
        strength = 0.75 if attempts == 3 else 0.4 if attempts == 2 else 0.15
        first_trigger_context = {
            "signal_close_time_ms": first_trigger_ms,
            "entry_not_before_time_ms": first_trigger_ms + 1,
            "trigger_candle": {"open": 100.0, "high": 103.0, "low": 99.0, "close": 102.0, "range": 4.0},
            "original_candidate_edge": 100.0,
            "event_extreme": 94.0,
            "event_to_first_trigger_minutes": 1.0,
            "favourable_edge_break_distance": 2.0,
            "favourable_distance_from_sweep_extreme": 8.0,
            "directional_body_fraction_of_trigger_range": 0.5,
            "favourable_close_location": 0.75,
            "prior_15_closed_1m_bar_count": 15,
            "prior_15_closed_1m_contiguous": True,
            "prior_15_closed_1m_first_close_time_ms": first_trigger_ms - 15 * 60_000,
            "prior_15_closed_1m_last_close_time_ms": first_trigger_ms - 60_000,
            "prior_15_closed_1m_median_range": 10.0,
            "edge_break_strength_in_prior_15x1m_median_ranges": strength,
            "trigger_range_in_prior_15x1m_median_ranges": 0.4,
            "distance_from_sweep_extreme_in_prior_15x1m_median_ranges": 1.5,
            "feature_availability": "complete_15_bar_baseline",
            "no_future_data_used": True,
        }
    return {
        "side": "LONG",
        "event_time_ms": event_ms,
        "final_state": state,
        "micro_break_attempts": attempts,
        "reclaim_count": reclaims,
        "first_trigger_time_ms": first_trigger_ms,
        "first_trigger_context": first_trigger_context,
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
        "first_trigger_context_version": "1.0",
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

    clustered = report["event_day_clustered_uncertainty"]
    assert clustered["status"] == "available"
    assert clustered["cluster_unit"] == "UTC event date derived from event_time_ms"
    assert clustered["first_trigger_cohort"]["episode_count"] == 4
    assert clustered["first_trigger_cohort"]["event_day_coverage"]["event_day_cluster_count"] == 1
    assert clustered["first_trigger_cohort"]["metrics"]["confirmation_rate"]["event_day_cluster_count"] == 1
    assert clustered["first_trigger_cohort"]["metrics"]["tp2_reached_rate_2x"]["status"] == "insufficient_event_day_clusters"
    assert clustered["first_trigger_cohort"]["metrics"]["tp2_reached_rate_2x"]["cluster_bootstrap_95"] is None
    assert clustered["confirmed_entry_cohort"]["episode_count"] == 3

    paired_clustered = clustered["paired_entry_timing_comparison"]
    assert paired_clustered["status"] == "available"
    assert paired_clustered["matched_episode_count"] == 3
    assert paired_clustered["metrics"]["tp2_reached_2x"]["early_success_count"] == 2
    assert paired_clustered["metrics"]["tp2_reached_2x"]["confirmed_success_count"] == 2
    assert paired_clustered["metrics"]["tp2_reached_2x"]["early_minus_confirmed_difference"] == 0
    assert paired_clustered["metrics"]["tp2_reached_2x"]["bootstrap_intervals_by_block_length_days"]["1"]["status"] == "insufficient_event_day_clusters"
    assert paired_clustered["metrics"]["tp2_reached_2x"]["bootstrap_intervals_by_block_length_days"]["3"]["status"] == "insufficient_calendar_span"
    assert clustered["first_trigger_cohort"]["metrics"]["tp2_reached_rate_2x"]["calendar_block_bootstrap_95"]["3d"]["status"] == "insufficient_calendar_span"

    price_advantage = clustered["paired_entry_price_advantage"]
    assert price_advantage["status"] == "available"
    assert price_advantage["matched_episode_count"] == 3
    assert price_advantage["overall"]["early_price_more_favourable_count"] == 3
    assert price_advantage["overall"]["early_price_advantage_usdt"]["median"] == 1.0
    assert price_advantage["overall"]["early_price_advantage_in_early_r"]["median"] == 0.2
    assert price_advantage["overall"]["early_price_advantage_in_early_prior_15_1m_median_ranges"]["median"] == 0.1
    assert price_advantage["overall"]["early_price_advantage_in_early_r"]["bootstrap_intervals_by_block_length_days"]["1"]["status"] == "insufficient_event_day_clusters"
    assert price_advantage["overall"]["early_price_advantage_in_early_r"]["bootstrap_intervals_by_block_length_days"]["3"]["status"] == "insufficient_calendar_span"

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

    trigger_quality = report["first_trigger_quality_diagnostics"]
    assert trigger_quality["status"] == "available"
    assert trigger_quality["triggered_episode_count"] == 4
    assert trigger_quality["context_captured_count"] == 4
    assert trigger_quality["complete_prior_15_bar_baseline_count"] == 4
    break_strength = trigger_quality["by_feature"]["edge_break_strength_prior_15x1m_median_ranges"]["groups"]
    assert break_strength.get("le_0_25", {}).get("triggered_episode_count") == 2, break_strength
    assert break_strength["le_0_25"]["confirmed_count"] == 2
    assert break_strength["0_25_to_0_5"]["confirmed_count"] == 1
    assert break_strength["0_5_to_1"]["invalidated_count"] == 1
    assert break_strength["0_5_to_1"]["early_entry_outcomes_by_stop_buffer"]["2x"]["tp2_reached_count"] == 1
    assert sum(x["triggered_episode_count"] for x in trigger_quality["by_side_and_edge_break_strength"]) == 4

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
    setup_group_summary = report["selected_setup_group_summary"]
    assert setup_group_summary["setup_group_count"] == 1
    assert setup_group_summary["episode_count"] == 1
    assert setup_group_summary["setup_groups"][0]["setup_id"] == "LONG_TEST"
    assert setup_group_summary["setup_groups"][0]["episode_count"] == 1
    assert setup_group_summary["groups_with_positive_median_early_price_advantage"] == 1
    assert selected_rows[0]["micro_break_attempts"] == 1
    assert selected_rows[0]["execution_outcomes"]["2x"] == "TP2_REACHED_AFTER_TP1"
    assert selected_rows[0]["early_trigger_execution_outcomes"]["2x"] == "TP2_REACHED_AFTER_TP1"
    assert selected_rows[0]["entry_timing_price_advantage_2x"]["early_price_advantage_in_trade_direction_usdt"] == 1.0
    assert selected_rows[0]["entry_timing_price_advantage_2x"]["advantage_in_early_r"] == 0.2
    assert selected_rows[0]["first_trigger_context"]["signal_close_time_ms"] == 2_060_000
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

    # A declared context version must fail closed when a triggered episode lacks its snapshot.
    missing_context_audit = dict(audit)
    missing_context_audit["episodes"] = [dict(item) for item in episodes]
    missing_context_audit["episodes"][1]["first_trigger_context"] = None
    try:
        build_reversal_quality_report(missing_context_audit)
    except ValueError as exc:
        assert "Missing first-trigger context" in str(exc)
    else:
        raise AssertionError("missing first-trigger context was accepted")

    # Prior baseline may not include the trigger bar or any later candle.
    future_baseline_audit = dict(audit)
    future_baseline_audit["episodes"] = [dict(item) for item in episodes]
    future_baseline_audit["episodes"][1]["first_trigger_context"] = dict(
        episodes[1]["first_trigger_context"]
    )
    future_baseline_audit["episodes"][1]["first_trigger_context"]["prior_15_closed_1m_last_close_time_ms"] = (
        episodes[1]["first_trigger_time_ms"]
    )
    try:
        build_reversal_quality_report(future_baseline_audit)
    except ValueError as exc:
        assert "reaches the trigger candle" in str(exc)
    else:
        raise AssertionError("future/trigger candle was accepted in the prior baseline")

    # Older Early audits remain useful but do not fabricate missing candle context.
    legacy_context_audit = dict(audit)
    legacy_context_audit.pop("first_trigger_context_version")
    legacy_context_report = build_reversal_quality_report(legacy_context_audit)
    assert legacy_context_report["first_trigger_quality_diagnostics"]["status"] == "awaiting_local_replay_refresh"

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


    # Resampling is deterministic and keeps all same-date observations together.
    clustered_sample = [
        (1_000, True),
        (2_000, False),
        (86_401_000, True),
        (86_402_000, False),
        (172_801_000, True),
        (172_802_000, True),
    ]
    clustered_rate = _daily_cluster_bootstrap_rate(clustered_sample)
    repeated_clustered_rate = _daily_cluster_bootstrap_rate(clustered_sample)
    assert clustered_rate == repeated_clustered_rate
    assert clustered_rate["episode_count"] == 6
    assert clustered_rate["success_count"] == 4
    assert clustered_rate["rate"] == 0.666667
    assert clustered_rate["event_day_cluster_count"] == 3
    assert clustered_rate["days_with_multiple_episodes"] == 3
    assert clustered_rate["max_episodes_per_day"] == 2
    assert clustered_rate["status"] == "available"
    assert clustered_rate["cluster_bootstrap_95"]["lower_95"] <= clustered_rate["rate"]
    assert clustered_rate["cluster_bootstrap_95"]["upper_95"] >= clustered_rate["rate"]

    one_day = _daily_cluster_bootstrap_rate([(1_000, True), (2_000, False)])
    assert one_day["status"] == "insufficient_event_day_clusters"
    assert one_day["event_day_cluster_count"] == 1
    assert one_day["cluster_bootstrap_95"] is None

    # Multi-day moving blocks are deterministic and retain consecutive day samples.
    day_values = [
        [True, False],
        [True, True],
        [False, False],
        [True, False],
        [True, True],
        [False, True],
        [False, False],
        [True, True],
        [False, True],
        [True, False],
    ]
    block_ci = _calendar_block_bootstrap_interval(
        day_values, 3, seed_offset=31
    )
    assert block_ci == _calendar_block_bootstrap_interval(
        day_values, 3, seed_offset=31
    )
    assert block_ci["status"] == "available"
    assert block_ci["calendar_day_count"] == 10
    assert block_ci["expected_block_length_days"] == 3
    assert block_ci["bootstrap_replicates"] == 4000
    assert block_ci["cluster_bootstrap_95"]["lower_95"] <= block_ci["cluster_bootstrap_95"]["upper_95"]

    insufficient_blocks = _calendar_block_bootstrap_interval(
        day_values[:3], 3, seed_offset=31
    )
    assert insufficient_blocks["status"] == "insufficient_calendar_span"
    assert insufficient_blocks["cluster_bootstrap_95"] is None

    # Paired Early-minus-Confirmed block bootstrap uses the same event episodes.
    from datetime import datetime, timezone
    paired_observations = []
    base_ms = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    for day_index, (early_ok, confirmed_ok) in enumerate([
        (True, False), (False, False), (True, True), (False, True),
        (True, True), (False, False), (True, False), (False, True),
        (True, True), (False, False),
    ]):
        paired_observations.append((
            base_ms + day_index * 86_400_000,
            early_ok,
            confirmed_ok,
        ))
    paired_ci = _paired_rate_difference_bootstrap(
        paired_observations, 3, seed_offset=218
    )
    assert paired_ci == _paired_rate_difference_bootstrap(
        paired_observations, 3, seed_offset=218
    )
    assert paired_ci["status"] == "available"
    assert paired_ci["event_day_cluster_count"] == 10
    assert paired_ci["calendar_day_count"] == 10
    assert paired_ci["bootstrap_replicates"] == 4000
    assert paired_ci["early_minus_confirmed_difference_ci_95"]["lower_95"] <= paired_ci["early_minus_confirmed_difference_ci_95"]["upper_95"]

    # Median price-advantage bootstraps are deterministic and preserve event-day clusters.
    median_observations = [
        (base_ms + day_index * 86_400_000, float(day_index - 4))
        for day_index in range(10)
    ]
    daily_median_ci = _daily_cluster_bootstrap_median(
        median_observations, seed_offset=401
    )
    assert daily_median_ci == _daily_cluster_bootstrap_median(
        median_observations, seed_offset=401
    )
    assert daily_median_ci["status"] == "available"
    assert daily_median_ci["event_day_cluster_count"] == 10
    assert daily_median_ci["bootstrap_replicates"] == 4000
    block_median_ci = _calendar_block_bootstrap_median_interval(
        median_observations, 3, seed_offset=403
    )
    assert block_median_ci == _calendar_block_bootstrap_median_interval(
        median_observations, 3, seed_offset=403
    )
    assert block_median_ci["status"] == "available"
    assert block_median_ci["calendar_day_count"] == 10
    assert block_median_ci["bootstrap_replicates"] == 4000
    assert block_median_ci["median_ci_95"]["lower_95"] <= block_median_ci["median_ci_95"]["upper_95"]

    # Price advantage sign follows trade direction for LONG and SHORT.
    long_price = _entry_price_timing_detail(episodes[1])
    assert long_price["early_price_advantage_in_trade_direction_usdt"] == 1.0
    short_episode = _episode(6_000_000, "CONFIRMED", 1, 0)
    short_episode["side"] = "SHORT"
    for test in short_episode["execution_tests"]:
        test["entry_price"] = 99.0
    short_price = _entry_price_timing_detail(short_episode)
    assert short_price["early_price_advantage_in_trade_direction_usdt"] == 1.0

    # Two episodes from one selected setup are summarized as one setup group.
    grouped_rows = [
        {
            "setup_id": "LONG_2026-12-16",
            "side": "LONG",
            "event_time_ms": 1000,
            "event_time_utc": "2026-12-16T16:44:59.999000Z",
            "entry_timing_price_advantage_2x": {
                "status": "available",
                "early_price_advantage_in_trade_direction_usdt": 2.0,
                "advantage_in_early_r": 0.2,
            },
            "early_trigger_execution_outcomes": {"2x": "TP2_REACHED_AFTER_TP1"},
            "execution_outcomes": {"2x": "TP2_REACHED_AFTER_TP1"},
        },
        {
            "setup_id": "LONG_2026-12-16",
            "side": "LONG",
            "event_time_ms": 2000,
            "event_time_utc": "2026-12-16T18:29:59.999000Z",
            "entry_timing_price_advantage_2x": {
                "status": "available",
                "early_price_advantage_in_trade_direction_usdt": 6.0,
                "advantage_in_early_r": 0.4,
            },
            "early_trigger_execution_outcomes": {"2x": "TP2_REACHED_AFTER_TP1"},
            "execution_outcomes": {"2x": "TP2_REACHED_AFTER_TP1"},
        },
        {
            "setup_id": "SHORT_2026-11-27",
            "side": "SHORT",
            "event_time_ms": 3000,
            "event_time_utc": "2026-11-27T08:29:59.999000Z",
            "entry_timing_price_advantage_2x": {
                "status": "available",
                "early_price_advantage_in_trade_direction_usdt": -3.0,
                "advantage_in_early_r": -0.1,
            },
            "early_trigger_execution_outcomes": {"2x": "STOP_BEFORE_TP1"},
            "execution_outcomes": {"2x": "TP2_REACHED_AFTER_TP1"},
        },
    ]
    selected_grouped = _selected_setup_group_summary(grouped_rows)
    assert selected_grouped["setup_group_count"] == 2
    assert selected_grouped["episode_count"] == 3
    assert selected_grouped["groups_with_positive_median_early_price_advantage"] == 1
    assert selected_grouped["groups_with_negative_median_early_price_advantage"] == 1
    long16_group = next(
        row for row in selected_grouped["setup_groups"]
        if row["setup_id"] == "LONG_2026-12-16"
    )
    assert long16_group["episode_count"] == 2
    assert long16_group["entry_price_advantage_2x"]["median_early_price_advantage_usdt"] == 4.0
    assert long16_group["entry_price_advantage_2x"]["median_early_price_advantage_in_early_r"] == 0.3
    assert long16_group["execution_outcomes_2x"]["early_tp2_episode_count"] == 2
    assert long16_group["execution_outcomes_2x"]["episode_count"] == 2

    print("reversal_quality_diagnostics_synthetic_tests: PASS")


if __name__ == "__main__":
    run()
