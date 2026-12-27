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
) -> dict:
    tests = []
    for multiple in (1.0, 2.0, 3.0):
        if state == "CONFIRMED":
            tests.append({
                "stop_buffer_multiple": multiple,
                "outcome": (outcomes or {}).get(multiple, "STOP_BEFORE_TP1"),
            })
    return {
        "side": "LONG",
        "event_time_ms": event_ms,
        "final_state": state,
        "micro_break_attempts": attempts,
        "reclaim_count": reclaims,
        "confirmation_time_ms": event_ms + 15 * 60_000 if state == "CONFIRMED" else None,
        "prior_range_location": {
            "4h": {"directional_edge_20pct": True},
            "24h": {"directional_edge_20pct": False},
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
        _episode(4_000_000, "INVALIDATED", 3, 2),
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
    assert selected_rows[0]["prior_4h_directional_edge"] == "edge"
    assert selected_rows[0]["prior_24h_directional_edge"] == "not_edge"
    assert selected_rows[0]["event_to_confirmation_minutes"] == 15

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
