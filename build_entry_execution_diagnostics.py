#!/usr/bin/env python3
"""Build an entry-fill assumption audit from the persisted Binance Replay cases.

This is a renderer-side diagnostic. It does not rerun HistoricalReplayEngine,
change Decision Engine V2, or claim exchange fills.
"""
from __future__ import annotations

import argparse
import html
import json
import math
import statistics
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
REPORT_JSON = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.json"
REPORT_HTML = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY_CHART.html"
SCHEMA = "ENTRY_EXECUTION_DIAGNOSTICS_1.0"
PANEL_START = "<!-- ENTRY_EXECUTION_DIAGNOSTICS_PANEL_START -->"
PANEL_END = "<!-- ENTRY_EXECUTION_DIAGNOSTICS_PANEL_END -->"

TP1_OUTCOMES = {
    "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
    "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END",
    "TP1_REACHED_TP2_UNRESOLVED_DATA_GAP",
    "TP1_THEN_STOP_BEFORE_TP2",
    "TP2_REACHED_AFTER_TP1",
}
STOP_OUTCOME = "STOP_BEFORE_TP1"


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def _median(values: list[Any]) -> float | None:
    clean = [n for value in values if (n := _number(value)) is not None]
    return round(statistics.median(clean), 6) if clean else None


def _count(values: list[dict], field: str) -> dict[str, int]:
    result: dict[str, int] = {}
    for item in values:
        key = str(item.get(field) or "UNKNOWN")
        result[key] = result.get(key, 0) + 1
    return dict(sorted(result.items()))


def _outcome_group(cases: list[dict]) -> dict:
    stop = sum(c.get("outcome") == STOP_OUTCOME for c in cases)
    tp1 = sum(c.get("outcome") in TP1_OUTCOMES for c in cases)
    ambiguous = sum("AMBIGUOUS" in str(c.get("outcome") or "") for c in cases)
    unresolved = len(cases) - stop - tp1 - ambiguous
    resolved = stop + tp1
    return {
        "case_count": len(cases),
        "stop_before_tp1_count": stop,
        "tp1_reached_count": tp1,
        "unresolved_count": unresolved,
        "ambiguous_count": ambiguous,
        "resolved_directional_count": resolved,
        "stop_rate_pct_of_resolved": round(100.0 * stop / resolved, 2) if resolved else None,
        "tp1_rate_pct_of_resolved": round(100.0 * tp1 / resolved, 2) if resolved else None,
    }


def _adverse_fill_delta(case: dict) -> float | None:
    fill = _number(case.get("estimated_fill_price"))
    opened = _number(case.get("entry_touch_candle_open"))
    side = str(case.get("side") or "").upper()
    if fill is None or opened is None or opened <= 0 or side not in {"LONG", "SHORT"}:
        return None
    return fill - opened if side == "LONG" else opened - fill


def _risk_reward_at_entry(case: dict, entry: float | None) -> float | None:
    stop = _number(case.get("stop_loss"))
    target = _number(case.get("take_profit_1"))
    side = str(case.get("side") or "").upper()
    if entry is None or stop is None or target is None:
        return None
    risk = entry - stop if side == "LONG" else stop - entry
    reward = target - entry if side == "LONG" else entry - target
    if side not in {"LONG", "SHORT"} or risk <= 0 or reward <= 0:
        return None
    return reward / risk


def _value_counts(details: list[dict], field: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for detail in details:
        value = detail.get(field)
        key = "UNKNOWN" if value is None else str(value)
        counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items()))


def build_audit(report: dict) -> dict:
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    raw_cases = execution.get("cases") or []
    if not isinstance(raw_cases, list):
        raise ValueError("entry_decision_ohlc_execution_audit.cases must be a list")
    cases = [c for c in raw_cases if isinstance(c, dict)]
    touched = [c for c in cases if _number(c.get("estimated_fill_price")) is not None]
    open_inside = [c for c in touched if c.get("entry_open_inside_zone") is True]
    far = [c for c in touched if c.get("entry_far_edge_touched") is True]
    no_far = [c for c in touched if c.get("entry_far_edge_touched") is False]

    def cohort(items: list[dict]) -> dict:
        result = _outcome_group(items)
        deltas = [_adverse_fill_delta(c) for c in items]
        bps = [
            (delta / _number(c.get("entry_touch_candle_open")) * 10000.0)
            if delta is not None and (_number(c.get("entry_touch_candle_open")) or 0) > 0
            else None
            for c, delta in zip(items, deltas)
        ]
        estimated_rr = [_risk_reward_at_entry(c, _number(c.get("estimated_fill_price"))) for c in items]
        open_rr = [_risk_reward_at_entry(c, _number(c.get("entry_touch_candle_open"))) for c in items]
        paired_rr_delta = [
            open_value - estimated_value
            for estimated_value, open_value in zip(estimated_rr, open_rr)
            if estimated_value is not None and open_value is not None
        ]
        result["median_adverse_fill_vs_open_price"] = _median(deltas)
        result["median_adverse_fill_vs_open_bps"] = _median(bps)
        result["max_adverse_fill_vs_open_bps"] = round(max((v for v in bps if v is not None), default=0.0), 4) if any(v is not None for v in bps) else None
        result["valid_rr_sensitivity_pair_count"] = len(paired_rr_delta)
        result["median_rr1_at_estimated_fill"] = _median(estimated_rr)
        result["median_rr1_at_touch_candle_open_proxy"] = _median(open_rr)
        result["median_rr1_delta_open_proxy_minus_estimated_fill"] = _median(paired_rr_delta)
        return result

    by_edge = {
        "ALL_ENTRY_ZONE_TOUCHES": cohort(touched),
        "FAR_EDGE_TOUCHED": cohort(far),
        "FAR_EDGE_NOT_TOUCHED": cohort(no_far),
    }
    by_source_edge: dict[str, dict] = {}
    for source in sorted({str(c.get("source") or "UNKNOWN") for c in touched}):
        source_cases = [c for c in touched if str(c.get("source") or "UNKNOWN") == source]
        by_source_edge[source] = {
            "FAR_EDGE_TOUCHED": cohort([c for c in source_cases if c.get("entry_far_edge_touched") is True]),
            "FAR_EDGE_NOT_TOUCHED": cohort([c for c in source_cases if c.get("entry_far_edge_touched") is False]),
        }

    stops = [c for c in touched if c.get("outcome") == STOP_OUTCOME]
    diagnosis_groups: dict[str, list[dict]] = {}
    for case in stops:
        diagnosis = case.get("entry_failure_diagnosis") or {}
        label = str(diagnosis.get("diagnosis") or "UNCLASSIFIED")
        diagnosis_groups.setdefault(label, []).append(case)

    stop_diagnoses = {}
    for label, group in sorted(diagnosis_groups.items()):
        details = [c.get("entry_failure_diagnosis") or {} for c in group]
        stop_diagnoses[label] = {
            "case_count": len(group),
            "source_counts": _count(group, "source"),
            "far_edge_touched_count": sum(c.get("entry_far_edge_touched") is True for c in group),
            "far_edge_not_touched_count": sum(c.get("entry_far_edge_touched") is False for c in group),
            "median_mfe_before_stop_r": _median([d.get("mfe_before_stop_r") for d in details]),
            "median_mae_before_stop_r": _median([d.get("mae_before_stop_r") for d in details]),
            "median_tp1_distance_progress_before_stop_pct": _median([d.get("tp1_distance_progress_before_stop_pct") for d in details]),
            "tp1_reached_after_stop_count": sum(d.get("post_stop_tp1_reached") is True for d in details),
            "median_time_to_stop_minutes": _median([d.get("time_to_stop_minutes") for d in details]),
            "median_minutes_to_stop_level_reclaim": _median([d.get("post_stop_minutes_to_stop_level_reclaim") for d in details]),
            "median_minutes_to_entry_level_reclaim": _median([d.get("post_stop_minutes_to_entry_level_reclaim") for d in details]),
            "median_post_stop_mfe_r": _median([d.get("post_stop_mfe_r") for d in details]),
            "median_stop_wick_penetration_r": _median([d.get("stop_wick_penetration_r") for d in details]),
            "entry_timing_finding_counts": _value_counts(details, "entry_timing_finding"),
            "stop_distance_finding_counts": _value_counts(details, "stop_distance_finding"),
            "target_distance_finding_counts": _value_counts(details, "target_distance_finding"),
            "directional_failure_finding_counts": _value_counts(details, "directional_failure_finding"),
            "stop_close_reclaimed_level_count": sum(d.get("stop_close_reclaimed_level") is True for d in details),
            "post_stop_stop_level_reclaimed_count": sum(d.get("post_stop_stop_level_reclaimed") is True for d in details),
            "post_stop_entry_level_reclaimed_count": sum(d.get("post_stop_entry_level_reclaimed") is True for d in details),
        }

    source_breakdown = {}
    for source in sorted({str(c.get("source") or "UNKNOWN") for c in touched}):
        group = [c for c in touched if str(c.get("source") or "UNKNOWN") == source]
        source_breakdown[source] = _outcome_group(group)

    outcome_model = str(execution.get("model") or "UNKNOWN")
    audit = {
        "version": SCHEMA,
        "status": "READY" if touched else "UNAVAILABLE",
        "diagnostic_only": True,
        "shadow_only": True,
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "authority": "DECISION_ENGINE_V2_REMAINS_SOLE_ENTRY_SL_TP_AUTHORITY",
        "execution_model": outcome_model,
        "case_count": len(cases),
        "entry_zone_touched_count": len(touched),
        "entry_open_inside_zone_count": len(open_inside),
        "far_edge_touched_count": len(far),
        "far_edge_not_touched_count": len(no_far),
        "verified_fill_count": int(execution.get("verified_fill_count") or 0),
        "fill_reference_policy": {
            "long": "entry_max (less favourable / higher buy-side zone boundary)",
            "short": "entry_min (less favourable / lower sell-side zone boundary)",
            "observed_open_field": "entry_touch_candle_open",
            "adverse_delta_definition": "LONG: estimated_fill_price - touch_candle_open; SHORT: touch_candle_open - estimated_fill_price",
            "far_edge_definition": "LONG: 1M low <= entry_min; SHORT: 1M high >= entry_max",
            "far_edge_is_fill_confirmation": False,
            "note": "The saved estimated fill uses the less favourable zone boundary even when the 1M open is already inside the zone. Far-edge touch only records whether price later traversed to the opposite boundary; it does not prove an exchange fill.",
        },
        "outcomes_by_far_edge": by_edge,
        "outcomes_by_source": source_breakdown,
        "outcomes_by_source_and_far_edge": by_source_edge,
        "stop_case_count": len(stops),
        "stop_diagnosis_counts": {k: v["case_count"] for k, v in stop_diagnoses.items()},
        "stop_diagnosis_detail": stop_diagnoses,
        "stop_entry_timing_finding_counts": _value_counts(
            [c.get("entry_failure_diagnosis") or {} for c in stops], "entry_timing_finding"
        ),
        "stop_case_far_edge_counts": {
            "FAR_EDGE_TOUCHED": sum(c.get("entry_far_edge_touched") is True for c in stops),
            "FAR_EDGE_NOT_TOUCHED": sum(c.get("entry_far_edge_touched") is False for c in stops),
        },
        "outcome_count_semantics": {
            "stop_and_tp1_outcomes_use_fixed_plan_price_levels": True,
            "entry_fill_reference_changes_realized_r_and_pnl_not_the_saved_stop_or_tp1_touch_labels": True,
            "same_1m_candle_entry_stop_or_tp1_remains_ambiguous": True,
            "spread_slippage_fees_queue_position_partial_fills_and_exchange_fill_are_not_simulated": True,
        },
        "limitations": [
            "All outcome counts remain closed-1M OHLC touch proxies, not exchange fills.",
            "The fill-reference sensitivity measures the saved conservative boundary against the observed 1M open; it is not a reconstructed bid/ask fill.",
            "Changing the assumed entry price alone cannot change a STOP_BEFORE_TP1 label in this report because Stop and TP1 touch tests use the fixed plan levels; it changes R-multiples and any PnL estimate.",
            "No independent out-of-sample validation is represented by this single Replay window.",
        ],
        "scope_note": "Derived from persisted Decision Engine V2 execution cases only. No historical candles are replayed by this renderer-side audit, and no V2 Entry/SL/TP authority is changed.",
    }
    return audit



def _distribution(values: list[Any]) -> dict:
    clean = sorted(n for value in values if (n := _number(value)) is not None)
    if not clean:
        return {"count": 0, "p25": None, "median": None, "p75": None}
    def at(p: float) -> float:
        return round(clean[round((len(clean) - 1) * p)], 4)
    return {
        "count": len(clean),
        "p25": at(0.25),
        "median": at(0.50),
        "p75": at(0.75),
    }


def build_post_stop_recovery_profile(report: dict) -> dict:
    """Compare complete post-Stop paths without converting hindsight into an Entry gate."""
    execution = (report.get("summary") or {}).get("entry_decision_ohlc_execution_audit") or {}
    stop_cases = [
        c for c in (execution.get("cases") or [])
        if isinstance(c, dict) and c.get("outcome") == STOP_OUTCOME
    ]

    def diagnosis(case: dict) -> dict:
        value = case.get("entry_failure_diagnosis")
        return value if isinstance(value, dict) else {}

    recovered = [
        c for c in stop_cases
        if diagnosis(c).get("post_stop_tp1_reached") is True
    ]
    no_tp1 = [
        c for c in stop_cases
        if diagnosis(c).get("post_stop_tp1_reached") is False
        and "HORIZON_COMPLETE" in str(diagnosis(c).get("post_stop_path_state") or "")
    ]
    unknown = [c for c in stop_cases if c not in recovered and c not in no_tp1]

    def median_metrics(items: list[dict]) -> dict:
        fields = {
            "mfe_before_stop_r": "mfe_before_stop_r",
            "mae_before_stop_r": "mae_before_stop_r",
            "tp1_distance_progress_before_stop_pct": "tp1_distance_progress_before_stop_pct",
            "minutes_from_entry_to_stop": "time_to_stop_minutes",
            "planned_stop_distance_vs_pre_candidate_1m_median_range": "risk_to_median_1m_range_multiple",
            "stop_wick_penetration_r": "stop_wick_penetration_r",
            "terminal_close_move_before_stop_r": "terminal_close_move_r_before_stop",
        }
        result = {}
        for label, field in fields.items():
            result[label] = _distribution([diagnosis(c).get(field) for c in items])
        return result

    def count_outcomes(items: list[dict]) -> dict:
        return {
            "case_count": len(items),
            "recovered_tp1_after_stop_count": len([
                c for c in items if diagnosis(c).get("post_stop_tp1_reached") is True
            ]),
            "no_tp1_complete_8h_count": len([
                c for c in items
                if diagnosis(c).get("post_stop_tp1_reached") is False
                and "HORIZON_COMPLETE" in str(diagnosis(c).get("post_stop_path_state") or "")
            ]),
        }

    def factor_breakdown(field_path: tuple[str, ...], items: list[dict]) -> dict:
        groups: dict[str, list[dict]] = {}
        for case in items:
            value: Any = diagnosis(case).get("stop_structure_context") or {}
            for key in field_path:
                value = value.get(key) if isinstance(value, dict) else None
            label = str(value or "UNKNOWN")
            groups.setdefault(label, []).append(case)
        output = {}
        for label, group in sorted(groups.items()):
            yes = sum(diagnosis(c).get("post_stop_tp1_reached") is True for c in group)
            no = sum(
                diagnosis(c).get("post_stop_tp1_reached") is False
                and "HORIZON_COMPLETE" in str(diagnosis(c).get("post_stop_path_state") or "")
                for c in group
            )
            denominator = yes + no
            output[label] = {
                "case_count": len(group),
                "recovered_tp1_after_stop_count": yes,
                "no_tp1_complete_8h_count": no,
                "unknown_or_incomplete_count": len(group) - denominator,
                "recovery_rate_pct_of_complete_paths": round(100.0 * yes / denominator, 2) if denominator else None,
            }
        return output

    def wick_bucket(case: dict) -> str:
        value = _number(diagnosis(case).get("stop_wick_penetration_r"))
        if value is None:
            return "UNKNOWN"
        if value < 0.10:
            return "0_TO_0_10R"
        if value < 0.25:
            return "0_10_TO_0_25R"
        if value < 0.50:
            return "0_25_TO_0_50R"
        return "0_50R_OR_MORE"

    wick_groups: dict[str, list[dict]] = {}
    for case in stop_cases:
        wick_groups.setdefault(wick_bucket(case), []).append(case)
    wick_breakdown = {}
    for label, group in sorted(wick_groups.items()):
        yes = sum(diagnosis(c).get("post_stop_tp1_reached") is True for c in group)
        no = sum(
            diagnosis(c).get("post_stop_tp1_reached") is False
            and "HORIZON_COMPLETE" in str(diagnosis(c).get("post_stop_path_state") or "")
            for c in group
        )
        denominator = yes + no
        wick_breakdown[label] = {
            "case_count": len(group),
            "recovered_tp1_after_stop_count": yes,
            "no_tp1_complete_8h_count": no,
            "recovery_rate_pct_of_complete_paths": round(100.0 * yes / denominator, 2) if denominator else None,
        }

    entry_reclaimed = [
        c for c in stop_cases if diagnosis(c).get("post_stop_entry_level_reclaimed") is True
    ]
    entry_not_reclaimed = [
        c for c in stop_cases if diagnosis(c).get("post_stop_entry_level_reclaimed") is False
    ]

    def reclaim_group(items: list[dict]) -> dict:
        yes = sum(diagnosis(c).get("post_stop_tp1_reached") is True for c in items)
        no = sum(
            diagnosis(c).get("post_stop_tp1_reached") is False
            and "HORIZON_COMPLETE" in str(diagnosis(c).get("post_stop_path_state") or "")
            for c in items
        )
        complete = yes + no
        return {
            "case_count": len(items),
            "recovered_tp1_after_stop_count": yes,
            "no_tp1_complete_8h_count": no,
            "unknown_or_incomplete_count": len(items) - complete,
            "recovery_rate_pct": round(100.0 * yes / complete, 2) if complete else None,
            "median_minutes_to_first_entry_level_close_reclaim": _median([
                diagnosis(c).get("post_stop_minutes_to_entry_level_reclaim") for c in items
            ]),
        }

    reclaim_thresholds = {}
    for minutes in (5, 15, 30, 60, 120, 240, 480):
        cohort = [
            c for c in entry_reclaimed
            if (_number(diagnosis(c).get("post_stop_minutes_to_entry_level_reclaim")) is not None)
            and diagnosis(c).get("post_stop_minutes_to_entry_level_reclaim") <= minutes
        ]
        reclaim_thresholds[str(minutes)] = reclaim_group(cohort)

    recovered_reclaim_to_tp1 = []
    for case in recovered:
        d = diagnosis(case)
        reclaim_min = _number(d.get("post_stop_minutes_to_entry_level_reclaim"))
        tp1_min = _number(d.get("post_stop_minutes_to_tp1_from_stop"))
        if reclaim_min is not None and tp1_min is not None and tp1_min >= reclaim_min:
            recovered_reclaim_to_tp1.append(tp1_min - reclaim_min)

    # The legacy diagnosis is defined using the post-Stop TP1 outcome itself.
    # It is therefore a retrospective description, not an independent Stop-cause feature.
    legacy_semantics = {
        "STOP_TOO_TIGHT_OR_SWEEP": "Assigned whenever post_stop_tp1_reached is True.",
        "NEAR_TP1_THEN_STOP": "Assigned when TP1 progress before Stop is at least 75%, provided TP1 was not reached after Stop.",
        "PARTIAL_FAVORABLE_PROGRESS_THEN_STOP": "Assigned when TP1 progress before Stop is at least 25% and below 75%, provided TP1 was not reached after Stop.",
        "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE": "Assigned when TP1 progress before Stop is below 25%, provided TP1 was not reached after Stop.",
    }

    return {
        "version": "POST_STOP_RECOVERY_PROFILE_1.0",
        "status": "READY" if stop_cases else "UNAVAILABLE",
        "diagnostic_only": True,
        "shadow_only": True,
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "authority": "DECISION_ENGINE_V2_REMAINS_SOLE_ENTRY_SL_TP_AUTHORITY",
        "post_stop_horizon_minutes": 480,
        "stop_case_count": len(stop_cases),
        "complete_recovered_count": len(recovered),
        "complete_no_tp1_count": len(no_tp1),
        "unknown_or_incomplete_count": len(unknown),
        "overall_recovery_rate_pct_of_complete_paths": (
            round(100.0 * len(recovered) / (len(recovered) + len(no_tp1)), 2)
            if recovered or no_tp1 else None
        ),
        "pre_stop_metrics_by_outcome": {
            "RECOVERED_TP1_AFTER_STOP": median_metrics(recovered),
            "NO_TP1_COMPLETE_8H": median_metrics(no_tp1),
        },
        "as_of_stop_factor_breakdowns": {
            "15m_structure_state": factor_breakdown(("15m", "structure_state"), stop_cases),
            "1h_structure_state": factor_breakdown(("1h", "structure_state"), stop_cases),
            "15m_pattern": factor_breakdown(("15m", "pattern"), stop_cases),
            "1h_pattern": factor_breakdown(("1h", "pattern"), stop_cases),
            "15m_choch_state": factor_breakdown(("15m", "choch_state"), stop_cases),
            "1h_choch_state": factor_breakdown(("1h", "choch_state"), stop_cases),
            "stop_wick_penetration_bucket": wick_breakdown,
        },
        "post_stop_entry_level_reclaim_watch": {
            "meaning": "First closed 1M candle after Stop whose close passes Entry in the favourable direction; this is observed after the original Stop, never before it.",
            "entry_level_reclaimed": reclaim_group(entry_reclaimed),
            "entry_level_not_reclaimed": reclaim_group(entry_not_reclaimed),
            "cumulative_reclaim_age_minutes": reclaim_thresholds,
            "median_minutes_from_entry_reclaim_to_tp1_among_recovered": _median(recovered_reclaim_to_tp1),
            "recovery_implies_entry_level_reclaim": all(
                diagnosis(c).get("post_stop_entry_level_reclaimed") is True for c in recovered
            ) if recovered else None,
            "interpretation": "A move to TP1 necessarily passes the original Entry level first. Therefore 15/15 recovered cases reclaiming Entry is a path identity, not predictive evidence. Among all 45 reclaim cases, 15 later hit TP1 and 30 did not within 8H. Reclaim may define a post-Stop WATCH observation, but is not a standalone re-entry signal.",
        },
        "legacy_stop_diagnosis_semantics": {
            "labels": legacy_semantics,
            "critical_note": "STOP_TOO_TIGHT_OR_SWEEP is assigned using the future post_stop_tp1_reached outcome itself. It must not be interpreted as independently proven Stop placement or liquidity-sweep cause.",
        },
        "limitations": [
            "Only 15 recovered cases are available in this Replay window; factor comparisons are descriptive and have wide uncertainty.",
            "Stop-time structure/candle descriptors are available as-of Stop, but post-Stop recovery labels are retrospective outcomes.",
            "Cumulative reclaim-age groups overlap and are not independent samples.",
            "The original Entry-level reclaim is mechanically crossed before TP1 can be reached; it cannot by itself prove a valid re-entry.",
            "No fees, spread, slippage, verified fills, independent out-of-sample window, or V2 entry/stop changes are represented.",
        ],
        "scope_note": "Derived from persisted 1M OHLC post-Stop case diagnostics. No historical Replay is run here; original Decision Engine V2 Entry/SL/TP authority is unchanged.",
    }


def build_adaptive_selection_fairness_audit(report: dict) -> dict:
    """Recompute fixed-vs-adaptive rewards on one identical, fully known OOS setup cohort."""
    summary = (report or {}).get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    delayed = execution.get("delayed_entry_research") or {}
    hybrid = delayed.get("hybrid_entry_audit") or {}
    fixed_cases = hybrid.get("cases_by_setup") or {}
    adaptive_cases = hybrid.get("adaptive_cases_by_setup") or {}
    adaptive_summary = hybrid.get("adaptive_walk_forward") or {}
    methods = ("EARLY", "PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50")
    known_no_entry = {
        "INVALIDATED_BEFORE_CONFIRMATION",
        "INVALIDATED_BEFORE_PULLBACK_ENTRY",
        "TP1_REACHED_BEFORE_CONFIRMATION",
        "TP1_REACHED_BEFORE_PULLBACK_ENTRY",
        "NO_15M_CONFIRMATION_WITHIN_HORIZON",
        "NO_SHALLOW_PULLBACK_WITHIN_HORIZON",
        "EXTENDED_NO_VALID_PULLBACK_ENTRY_GEOMETRY",
    }

    def finite(value):
        if isinstance(value, bool) or value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) else None

    def delayed_result(item):
        if not isinstance(item, dict):
            return None, False
        price = finite(item.get("delayed_entry_price"))
        outcome = str(item.get("delayed_outcome") or "").strip().upper()
        outcome_class = str(item.get("delayed_outcome_class") or "").strip().upper()
        if price is not None:
            if outcome_class == "STOP":
                return -1.0, False
            if outcome_class == "TP1":
                rr = finite(item.get("delayed_risk_reward_1"))
                return (rr, False) if rr is not None and rr > 0 else (None, False)
            return None, False
        if outcome in known_no_entry:
            return 0.0, outcome.startswith("TP1_REACHED_BEFORE_")
        return None, False

    def early_result(item):
        if not isinstance(item, dict):
            return None
        if not item.get("early_entry_touch"):
            raw = str(item.get("early_outcome") or "").strip().upper()
            return 0.0 if raw in known_no_entry else None
        outcome_class = str(item.get("early_outcome_class") or "").strip().upper()
        if outcome_class == "STOP":
            return -1.0
        if outcome_class == "TP1":
            rr = finite(item.get("early_risk_reward_1"))
            return rr if rr is not None and rr > 0 else None
        return None

    matched = []
    eligible_count = 0
    missing_fixed_case_count = 0
    unresolved_excluded_count = 0
    not_eligible_count = 0
    for setup_id, adaptive in adaptive_cases.items():
        if not isinstance(adaptive, dict) or not adaptive.get("walk_forward_evaluation_eligible"):
            not_eligible_count += 1
            continue
        eligible_count += 1
        fixed = fixed_cases.get(setup_id)
        if not isinstance(fixed, dict):
            missing_fixed_case_count += 1
            unresolved_excluded_count += 1
            continue
        early_source = fixed.get("PULLBACK_25") or fixed.get("PULLBACK_38P2") or fixed.get("PULLBACK_50")
        rewards = {"EARLY": early_result(early_source)}
        missed = {"EARLY": False}
        for method in ("PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50"):
            rewards[method], missed[method] = delayed_result(fixed.get(method))
        adaptive_reward = finite(adaptive.get("selected_reward_r_proxy"))
        adaptive_known = bool(adaptive.get("selected_result_known")) and adaptive_reward is not None
        if any(rewards.get(method) is None for method in methods) or not adaptive_known:
            unresolved_excluded_count += 1
            continue
        rewards["ADAPTIVE"] = adaptive_reward
        missed["ADAPTIVE"] = bool(adaptive.get("selected_missed_tp1_before_entry"))
        matched.append({
            "setup_id": str(setup_id),
            "rewards": rewards,
            "missed": missed,
            "adaptive_trade_entered": bool(adaptive.get("selected_trade_entered")),
            "adaptive_outcome_class": str(adaptive.get("selected_outcome_class") or "").upper(),
        })

    def summarize(method):
        values = [float(item["rewards"][method]) for item in matched]
        if method == "ADAPTIVE":
            trades = sum(item["adaptive_trade_entered"] for item in matched)
            stops = sum(item["adaptive_outcome_class"] == "STOP" for item in matched)
            tp1 = sum(item["adaptive_outcome_class"] == "TP1" for item in matched)
        else:
            trades = sum(value != 0.0 for value in values)
            stops = sum(value == -1.0 for value in values)
            tp1 = sum(value > 0.0 for value in values)
        total = math.fsum(values)
        resolved = stops + tp1
        return {
            "candidate_count": len(matched),
            "trade_count": trades,
            "no_trade_count": len(matched) - trades,
            "stop_count": stops,
            "tp1_count": tp1,
            "missed_tp1_before_entry_count": sum(item["missed"].get(method, False) for item in matched),
            "resolved_trade_count": resolved,
            "stop_rate_pct_of_resolved_trades": round(stops / resolved * 100.0, 2) if resolved else None,
            "cumulative_reward_r_proxy": round(total, 4),
            "mean_reward_r_proxy_per_candidate": round(total / len(matched), 4) if matched else None,
            "mean_reward_r_proxy_per_trade": round(total / trades, 4) if trades else None,
        }

    original_benchmarks = adaptive_summary.get("fixed_method_benchmarks_same_out_of_sample_cohort") or {}
    original_counts = {
        method: (original_benchmarks.get(method) or {}).get("known_candidate_count")
        for method in methods
    }
    distinct_original_counts = {value for value in original_counts.values() if value is not None}
    sample_count = len(matched)
    return {
        "version": "ADAPTIVE_ENTRY_FAIR_COHORT_AUDIT_1.0",
        "status": "READY" if sample_count else "UNAVAILABLE_NO_MATCHED_COHORT",
        "method": "RECOMPUTED_FROM_PERSISTED_SAME_SETUP_EARLY_DELAYED_AND_ADAPTIVE_CASES",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "candidate_count": len(adaptive_cases),
        "walk_forward_decision_count": eligible_count,
        "warmup_or_ineligible_count": not_eligible_count,
        "missing_fixed_case_count": missing_fixed_case_count,
        "unresolved_excluded_count": unresolved_excluded_count,
        "matched_oos_candidate_count": sample_count,
        "matched_cohort_policy": (
            "Include only candidates with a walk-forward adaptive decision and a known result for "
            "Early, Pullback 25%, Pullback 38.2%, Pullback 50%, and the adaptive selected method. "
            "Resolved STOP=-1R, resolved TP1=the method's RR1, and explicitly known no-entry=0R. "
            "Unresolved, open, ambiguous, truncated and data-gap outcomes are excluded."
        ),
        "reward_proxy_policy": (
            "TP1-only diagnostic R proxy; no realized PnL, partial exits, TP2 management, fees, spread, "
            "slippage, queue position or verified exchange fills."
        ),
        "original_method_specific_known_candidate_counts": original_counts,
        "original_method_specific_denominators_differ": len(distinct_original_counts) > 1,
        "methods": {
            method: summarize(method)
            for method in (*methods, "ADAPTIVE")
        },
        "verified_fill_count": 0,
        "interpretation": (
            "This is an apples-to-apples retrospective diagnostic on the same OOS setup IDs. "
            "The adaptive selector itself remains chronological and uses prior outcomes only; this "
            "matched-cohort restriction is applied after decisions solely to compare observed results."
        ),
    }


def build_panel(audit: dict, recovery: dict, fairness: dict) -> str:
    edge = audit.get("outcomes_by_far_edge") or {}
    diagnosis = audit.get("stop_diagnosis_detail") or {}
    outcomes = recovery.get("pre_stop_metrics_by_outcome") or {}
    factors = recovery.get("as_of_stop_factor_breakdowns") or {}
    reclaim = recovery.get("post_stop_entry_level_reclaim_watch") or {}

    def cell(value: Any) -> str:
        if value is None:
            return "—"
        if isinstance(value, float):
            return f"{value:.2f}"
        return html.escape(str(value))

    fairness_methods = fairness.get("methods") or {}
    fairness_rows = []
    for method, label in (
        ("EARLY", "Early"),
        ("PULLBACK_25", "Pullback 25%"),
        ("PULLBACK_38P2", "Pullback 38.2%"),
        ("PULLBACK_50", "Pullback 50%"),
        ("ADAPTIVE", "Adaptive walk-forward"),
    ):
        item = fairness_methods.get(method) or {}
        fairness_rows.append(
            "<tr><td>" + label + "</td><td>" + cell(item.get("candidate_count"))
            + "</td><td>" + cell(item.get("trade_count"))
            + "</td><td>" + cell(item.get("no_trade_count"))
            + "</td><td>" + cell(item.get("stop_count"))
            + "</td><td>" + cell(item.get("tp1_count"))
            + "</td><td>" + cell(item.get("missed_tp1_before_entry_count"))
            + "</td><td>" + cell(item.get("cumulative_reward_r_proxy")) + "R</td><td>"
            + cell(item.get("mean_reward_r_proxy_per_candidate")) + "R</td><td>"
            + cell(item.get("stop_rate_pct_of_resolved_trades")) + "%</td></tr>"
        )

    rows = []
    for key, label in (
        ("ALL_ENTRY_ZONE_TOUCHES", "All Entry-zone touches"),
        ("FAR_EDGE_TOUCHED", "Far edge touched"),
        ("FAR_EDGE_NOT_TOUCHED", "Far edge not touched"),
    ):
        item = edge.get(key) or {}
        rows.append(
            "<tr><td>" + label + "</td><td>" + cell(item.get("case_count"))
            + "</td><td>" + cell(item.get("stop_before_tp1_count"))
            + "</td><td>" + cell(item.get("tp1_reached_count"))
            + "</td><td>" + cell(item.get("unresolved_count"))
            + "</td><td>" + cell(item.get("stop_rate_pct_of_resolved")) + "%</td><td>"
            + cell(item.get("median_adverse_fill_vs_open_bps")) + " bps</td><td>"
            + cell(item.get("median_rr1_at_estimated_fill")) + "R</td><td>"
            + cell(item.get("median_rr1_at_touch_candle_open_proxy")) + "R</td><td>"
            + cell(item.get("median_rr1_delta_open_proxy_minus_estimated_fill")) + "R</td></tr>"
        )
    diagnosis_rows = []
    mechanics_rows = []
    for key, item in diagnosis.items():
        diagnosis_rows.append(
            "<tr><td>" + html.escape(key.replace("_", " "))
            + "</td><td>" + cell(item.get("case_count"))
            + "</td><td>" + cell(item.get("far_edge_touched_count"))
            + "</td><td>" + cell(item.get("far_edge_not_touched_count"))
            + "</td><td>" + cell(item.get("median_mfe_before_stop_r"))
            + "</td><td>" + cell(item.get("median_tp1_distance_progress_before_stop_pct")) + "%</td><td>"
            + cell(item.get("tp1_reached_after_stop_count")) + "</td></tr>"
        )
        mechanics_rows.append(
            "<tr><td>" + html.escape(key.replace("_", " "))
            + "</td><td>" + cell(item.get("median_time_to_stop_minutes")) + "</td><td>"
            + cell(item.get("median_minutes_to_stop_level_reclaim")) + "</td><td>"
            + cell(item.get("median_minutes_to_entry_level_reclaim")) + "</td><td>"
            + cell(item.get("median_post_stop_mfe_r")) + "</td><td>"
            + cell(item.get("median_stop_wick_penetration_r")) + "</td><td>"
            + cell(item.get("post_stop_entry_level_reclaimed_count")) + "</td></tr>"
        )
    total_open = audit.get("entry_open_inside_zone_count", 0)
    total_touch = audit.get("entry_zone_touched_count", 0)
    far_count = audit.get("far_edge_touched_count", 0)
    nofar_count = audit.get("far_edge_not_touched_count", 0)

    def factor_rows(factor: dict) -> str:
        output = []
        for label, item in factor.items():
            output.append(
                "<tr><td>" + html.escape(str(label).replace("_", " "))
                + "</td><td>" + cell(item.get("case_count"))
                + "</td><td>" + cell(item.get("recovered_tp1_after_stop_count"))
                + "</td><td>" + cell(item.get("no_tp1_complete_8h_count"))
                + "</td><td>" + cell(item.get("recovery_rate_pct_of_complete_paths")) + "%</td></tr>"
            )
        return "".join(output)

    def metric_row(label: str, key: str) -> str:
        left = (outcomes.get("RECOVERED_TP1_AFTER_STOP") or {}).get(key) or {}
        right = (outcomes.get("NO_TP1_COMPLETE_8H") or {}).get(key) or {}
        return (
            "<tr><td>" + label + "</td><td>" + cell(left.get("median"))
            + "</td><td>" + cell(left.get("p25")) + "–" + cell(left.get("p75"))
            + "</td><td>" + cell(right.get("median"))
            + "</td><td>" + cell(right.get("p25")) + "–" + cell(right.get("p75")) + "</td></tr>"
        )

    reclaim_rows = []
    for key, label in (
        ("entry_level_reclaimed", "Entry-level close reclaim (all 8H)"),
        ("entry_level_not_reclaimed", "No Entry-level close reclaim"),
    ):
        item = reclaim.get(key) or {}
        reclaim_rows.append(
            "<tr><td>" + label + "</td><td>" + cell(item.get("case_count"))
            + "</td><td>" + cell(item.get("recovered_tp1_after_stop_count"))
            + "</td><td>" + cell(item.get("no_tp1_complete_8h_count"))
            + "</td><td>" + cell(item.get("recovery_rate_pct")) + "%</td>"
            + "<td>" + cell(item.get("median_minutes_to_first_entry_level_close_reclaim")) + "</td></tr>"
        )

    reclaim_age_rows = []
    for age, item in (reclaim.get("cumulative_reclaim_age_minutes") or {}).items():
        reclaim_age_rows.append(
            "<tr><td>≤" + html.escape(str(age)) + " min</td><td>" + cell(item.get("case_count"))
            + "</td><td>" + cell(item.get("recovered_tp1_after_stop_count"))
            + "</td><td>" + cell(item.get("no_tp1_complete_8h_count"))
            + "</td><td>" + cell(item.get("recovery_rate_pct")) + "%</td></tr>"
        )

    return "".join([
        PANEL_START,
        '<section class="panel" id="entryExecutionDiagnosticsPanel">',
        "<h2>Entry Fill Assumption × Stop Diagnosis · Diagnostic Only</h2>",
        "<p>Entry-zone touches: <b>" + cell(total_touch) + "</b> · 1M open inside zone: <b>"
        + cell(total_open) + "</b> · Far edge reached: <b>" + cell(far_count)
        + "</b> · Far edge not reached: <b>" + cell(nofar_count) + "</b> · Verified fills: <b>"
        + cell(audit.get("verified_fill_count")) + "</b></p>",
        "<p>The Replay assigns the less favourable boundary as its estimated fill "
        "(LONG entry_max, SHORT entry_min), even when the 1M open is inside the zone. "
        "Far-edge touch is a separate price-path observation, not proof of fill.</p>",
        '<div class="tablewrap"><table><thead><tr><th>Entry cohort</th><th>Cases</th><th>Stop</th><th>TP1 reached</th><th>Unresolved</th><th>Stop % of resolved</th><th>Median adverse price vs open</th><th>Median RR1 · saved fill</th><th>Median RR1 · open proxy</th><th>Median ΔRR1</th></tr></thead><tbody>',
        "".join(rows),
        "</tbody></table></div>",
        "<h3>Adaptive Entry fairness check · " + cell(fairness.get("matched_oos_candidate_count")) + " identical OOS setups</h3>",
        "<p>Matched cohort: " + cell(fairness.get("walk_forward_decision_count")) + " adaptive-eligible decisions, minus "
        + cell(fairness.get("unresolved_excluded_count")) + " setups with at least one unresolved method; "
        + cell(fairness.get("warmup_or_ineligible_count")) + " warm-up/ineligible cases are excluded. "
        + "Every row below uses the same setup IDs and the same STOP=-1R / TP1=RR1 / known no-entry=0R policy.</p>",
        '<div class="tablewrap"><table><thead><tr><th>Method</th><th>Same setups</th><th>Trades</th><th>No trade</th><th>Stop</th><th>TP1</th><th>TP1 missed</th><th>Cumulative R proxy</th><th>Mean R / setup</th><th>Stop % of resolved</th></tr></thead><tbody>',
        "".join(fairness_rows),
        "</tbody></table></div>",
        "<p>Original method-specific known counts: " + html.escape(str(fairness.get("original_method_specific_known_candidate_counts") or {}))
        + ". These denominators differ by method; the table above corrects that by restricting all methods to the identical matched cohort. "
        + "Diagnostic only: 0 verified fills and no Decision Engine V2 changes.</p>",
        "<h3>Legacy Stop labels · retrospective, not independent causes · " + cell(audit.get("stop_case_count")) + " cases</h3>",
        '<div class="tablewrap"><table><thead><tr><th>Diagnosis</th><th>Cases</th><th>Far edge touched</th><th>Not touched</th><th>Median MFE before Stop (R)</th><th>Median TP1 progress before Stop</th><th>TP1 after Stop</th></tr></thead><tbody>',
        "".join(diagnosis_rows),
        "</tbody></table></div>",
        "<h3>Stop mechanics · timing and reclaim evidence</h3>",
        '<div class="tablewrap"><table><thead><tr><th>Diagnosis</th><th>Median minutes to Stop</th><th>Median minutes to reclaim Stop</th><th>Median minutes to reclaim Entry</th><th>Median post-Stop MFE (R)</th><th>Median wick penetration (R)</th><th>Entry reclaimed after Stop</th></tr></thead><tbody>',
        "".join(mechanics_rows),
        "</tbody></table></div>",
        "<p>Entry timing findings across Stop cases: " + cell(audit.get("stop_entry_timing_finding_counts")) + ".</p>",
        "<p><b>Important:</b> The legacy label STOP_TOO_TIGHT_OR_SWEEP is assigned whenever TP1 is reached after Stop. "
        "It uses the future outcome and does not independently prove that the Stop was too tight or that liquidity was swept. "
        "The other legacy labels are assigned by TP1-progress thresholds before Stop.</p>",
        "<p><b>Entry assumption:</b> Fill-price assumptions can alter risk multiples and any PnL estimate, "
        "but cannot by themselves explain saved Stop/TP1 touch labels, which use fixed plan levels on later 1M candles. "
        "These remain OHLC proxies, not verified fills.</p>",
        "<h3>Post-Stop recovery comparison · " + cell(recovery.get("complete_recovered_count")) + " recovered vs "
        + cell(recovery.get("complete_no_tp1_count")) + " no TP1 in complete 8H paths</h3>",
        '<div class="tablewrap"><table><thead><tr><th>As-of-Stop / pre-Stop metric</th><th>Recovered · median</th><th>Recovered · P25–P75</th><th>No TP1 · median</th><th>No TP1 · P25–P75</th></tr></thead><tbody>',
        metric_row("MFE before Stop (R)", "mfe_before_stop_r"),
        metric_row("MAE before Stop (R)", "mae_before_stop_r"),
        metric_row("TP1 distance progress before Stop (%)", "tp1_distance_progress_before_stop_pct"),
        metric_row("Minutes from Entry to Stop", "minutes_from_entry_to_stop"),
        metric_row("Stop distance / pre-candidate 1M median range", "planned_stop_distance_vs_pre_candidate_1m_median_range"),
        metric_row("Stop wick penetration (R)", "stop_wick_penetration_r"),
        metric_row("Terminal close move before Stop (R)", "terminal_close_move_before_stop_r"),
        "</tbody></table></div>",
        "<h4>Structure state at Stop · 15M</h4>",
        '<div class="tablewrap"><table><thead><tr><th>15M structure</th><th>Cases</th><th>TP1 after Stop</th><th>No TP1</th><th>Recovery rate</th></tr></thead><tbody>',
        factor_rows(factors.get("15m_structure_state") or {}),
        "</tbody></table></div>",
        "<h4>Structure state at Stop · 1H</h4>",
        '<div class="tablewrap"><table><thead><tr><th>1H structure</th><th>Cases</th><th>TP1 after Stop</th><th>No TP1</th><th>Recovery rate</th></tr></thead><tbody>',
        factor_rows(factors.get("1h_structure_state") or {}),
        "</tbody></table></div>",
        "<h4>Stop wick penetration bucket</h4>",
        '<div class="tablewrap"><table><thead><tr><th>Penetration beyond planned Stop</th><th>Cases</th><th>TP1 after Stop</th><th>No TP1</th><th>Recovery rate</th></tr></thead><tbody>',
        factor_rows(factors.get("stop_wick_penetration_bucket") or {}),
        "</tbody></table></div>",
        "<h3>Post-Stop Entry-level reclaim · re-entry WATCH research only</h3>",
        "<p>A reclaim is the first closed 1M candle after Stop that closes back through the original Entry in the favourable direction.</p>",
        '<div class="tablewrap"><table><thead><tr><th>Post-Stop path</th><th>Cases</th><th>TP1 later</th><th>No TP1 in 8H</th><th>Recovery rate</th><th>Median reclaim delay (min)</th></tr></thead><tbody>',
        "".join(reclaim_rows),
        "</tbody></table></div>",
        '<div class="tablewrap"><table><thead><tr><th>First reclaim age after Stop</th><th>Cases reclaimed by then</th><th>TP1 later</th><th>No TP1</th><th>Recovery rate</th></tr></thead><tbody>',
        "".join(reclaim_age_rows),
        "</tbody></table></div>",
        "<p>Among " + cell(reclaim.get("entry_level_reclaimed", {}).get("case_count"))
        + " cases that reclaimed Entry, " + cell(reclaim.get("entry_level_reclaimed", {}).get("recovered_tp1_after_stop_count"))
        + " later reached TP1 within 8H. A TP1 path must cross the original Entry first, so reclaim is necessary path progression rather than independent predictive evidence. "
        + "It can support a post-Stop WATCH state only; it is not a standalone re-entry instruction.</p>",
        "<p>" + html.escape(str(recovery.get("scope_note") or "")) + "</p>",
        "<p>" + html.escape(str(audit.get("scope_note") or "")) + "</p>",
        "</section>",
        PANEL_END,
    ])


def enrich_html(path: Path, audit: dict, recovery: dict, fairness: dict) -> None:
    content = path.read_text(encoding="utf-8-sig")
    panel = build_panel(audit, recovery, fairness)
    start = content.find(PANEL_START)
    end = content.find(PANEL_END, start) if start >= 0 else -1
    if start >= 0 and end >= 0:
        end += len(PANEL_END)
        content = content[:start] + panel + content[end:]
    else:
        body_end = content.lower().rfind("</body>")
        if body_end < 0:
            raise ValueError("Replay HTML is missing </body>.")
        content = content[:body_end] + panel + content[body_end:]
    path.write_text(content, encoding="utf-8")


def run_self_test() -> None:
    sample = {
        "summary": {
            "entry_decision_ohlc_execution_audit": {
                "model": "CLOSED_1M_OHLC_TOUCH_PROXY_NOT_VERIFIED_ORDER_FILL",
                "verified_fill_count": 0,
                "cases": [
                    {
                        "source": "REVERSAL_EARLY", "side": "LONG",
                        "estimated_fill_price": 101.0, "entry_touch_candle_open": 100.5,
                        "stop_loss": 95.0, "take_profit_1": 110.0,
                        "entry_open_inside_zone": True, "entry_far_edge_touched": False,
                        "outcome": STOP_OUTCOME,
                        "entry_failure_diagnosis": {"diagnosis": "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE",
                            "mfe_before_stop_r": 0.1, "mae_before_stop_r": 0.8,
                            "tp1_distance_progress_before_stop_pct": 5,
                            "time_to_stop_minutes": 12,
                            "post_stop_minutes_to_stop_level_reclaim": 1,
                            "post_stop_minutes_to_entry_level_reclaim": 3,
                            "post_stop_mfe_r": 0.2,
                            "stop_wick_penetration_r": 0.05,
                            "entry_timing_finding": "NO_INTERVENING_CLOSED_MINUTES",
                            "stop_distance_finding": "3_TO_10X_MEDIAN_1M_RANGE",
                            "target_distance_finding": "TP1_NOT_REACHED_WITH_COMPLETE_HORIZON",
                            "directional_failure_finding": "DIRECTIONAL_FAILURE_CANDIDATE",
                            "stop_close_reclaimed_level": True,
                            "post_stop_stop_level_reclaimed": True,
                            "post_stop_tp1_reached": False,
                            "post_stop_path_state": "HORIZON_COMPLETE_TP1_NOT_REACHED_AFTER_STOP",
                            "post_stop_entry_level_reclaimed": False,
                            "stop_structure_context": {
                                "15m": {"structure_state": "BEARISH_SEQUENCE", "pattern": "NO_RANGE_BREAK", "choch_state": "NO_CHOCH_CLOSE_BREAK"},
                                "1h": {"structure_state": "BEARISH_SEQUENCE", "pattern": "NO_RANGE_BREAK", "choch_state": "NO_CHOCH_CLOSE_BREAK"},
                            }},
                    },
                    {
                        "source": "BREAKOUT_EARLY", "side": "LONG",
                        "estimated_fill_price": 101.0, "entry_touch_candle_open": 100.5,
                        "stop_loss": 95.0, "take_profit_1": 110.0,
                        "entry_open_inside_zone": True, "entry_far_edge_touched": False,
                        "outcome": STOP_OUTCOME,
                        "entry_failure_diagnosis": {
                            "diagnosis": "STOP_TOO_TIGHT_OR_SWEEP",
                            "mfe_before_stop_r": 0.2, "mae_before_stop_r": 0.9,
                            "tp1_distance_progress_before_stop_pct": 10,
                            "post_stop_tp1_reached": True,
                            "post_stop_path_state": "TP1_REACHED_AFTER_STOP",
                            "post_stop_entry_level_reclaimed": True,
                            "post_stop_minutes_to_entry_level_reclaim": 6,
                            "post_stop_minutes_to_tp1_from_stop": 80,
                            "stop_structure_context": {
                                "15m": {"structure_state": "MIXED_SEQUENCE", "pattern": "NO_RANGE_BREAK", "choch_state": "NO_CHOCH_CLOSE_BREAK"},
                                "1h": {"structure_state": "MIXED_SEQUENCE", "pattern": "NO_RANGE_BREAK", "choch_state": "NO_CHOCH_CLOSE_BREAK"},
                            },
                        },
                    },
                    {
                        "source": "REVERSAL_EARLY", "side": "SHORT",
                        "estimated_fill_price": 99.0, "entry_touch_candle_open": 99.5,
                        "stop_loss": 105.0, "take_profit_1": 90.0,
                        "entry_open_inside_zone": True, "entry_far_edge_touched": True,
                        "outcome": "TP2_REACHED_AFTER_TP1", "entry_failure_diagnosis": {},
                    },
                ],
            }
        }
    }
    audit = build_audit(sample)
    assert audit["entry_zone_touched_count"] == 3
    assert audit["entry_open_inside_zone_count"] == 3
    assert audit["far_edge_touched_count"] == 1
    assert audit["far_edge_not_touched_count"] == 2
    assert audit["outcomes_by_far_edge"]["FAR_EDGE_NOT_TOUCHED"]["stop_before_tp1_count"] == 2
    assert audit["outcomes_by_far_edge"]["FAR_EDGE_TOUCHED"]["tp1_reached_count"] == 1
    assert audit["stop_diagnosis_counts"]["LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE"] == 1
    detail = audit["stop_diagnosis_detail"]["LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE"]
    assert detail["median_time_to_stop_minutes"] == 12
    assert detail["entry_timing_finding_counts"]["NO_INTERVENING_CLOSED_MINUTES"] == 1
    assert detail["post_stop_stop_level_reclaimed_count"] == 1
    assert abs(audit["outcomes_by_far_edge"]["FAR_EDGE_NOT_TOUCHED"]["median_adverse_fill_vs_open_bps"] - round(0.5 / 100.5 * 10000.0, 6)) < 1e-12
    assert audit["outcomes_by_far_edge"]["FAR_EDGE_NOT_TOUCHED"]["median_rr1_at_estimated_fill"] == 1.5
    assert audit["outcomes_by_far_edge"]["FAR_EDGE_NOT_TOUCHED"]["median_rr1_at_touch_candle_open_proxy"] == round(9.5 / 5.5, 6)
    recovery = build_post_stop_recovery_profile(sample)
    assert recovery["stop_case_count"] == 2
    assert recovery["complete_recovered_count"] == 1
    assert recovery["complete_no_tp1_count"] == 1
    assert recovery["as_of_stop_factor_breakdowns"]["1h_structure_state"]["MIXED_SEQUENCE"]["recovered_tp1_after_stop_count"] == 1
    assert recovery["post_stop_entry_level_reclaim_watch"]["entry_level_reclaimed"]["recovered_tp1_after_stop_count"] == 1
    assert "future post_stop_tp1_reached outcome itself" in recovery["legacy_stop_diagnosis_semantics"]["critical_note"]
    test_depths = ("PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50")
    fairness_case_a = {
        key: {
            "early_entry_touch": True,
            "early_outcome_class": "STOP",
            "early_risk_reward_1": 2.0,
            "delayed_entry_price": 100.0,
            "delayed_outcome_class": "TP1" if key == "PULLBACK_38P2" else "STOP",
            "delayed_risk_reward_1": 2.0,
            "delayed_outcome": "TP1_REACHED",
        }
        for key in test_depths
    }
    fairness_case_b = {
        key: {
            "early_entry_touch": True,
            "early_outcome_class": "TP1",
            "early_risk_reward_1": 1.5,
            "delayed_entry_price": None,
            "delayed_outcome_class": "UNRESOLVED",
            "delayed_risk_reward_1": None,
            "delayed_outcome": (
                "NO_15M_CONFIRMATION_WITHIN_HORIZON"
                if key == "PULLBACK_25"
                else "TP1_REACHED_BEFORE_PULLBACK_ENTRY"
            ),
        }
        for key in test_depths
    }
    fairness_sample = {
        "summary": {
            "entry_decision_ohlc_execution_audit": {
                "delayed_entry_research": {
                    "hybrid_entry_audit": {
                        "adaptive_walk_forward": {
                            "candidate_count": 3,
                            "walk_forward_decision_count": 2,
                            "fixed_method_benchmarks_same_out_of_sample_cohort": {
                                "EARLY": {"known_candidate_count": 2},
                                "PULLBACK_25": {"known_candidate_count": 2},
                                "PULLBACK_38P2": {"known_candidate_count": 2},
                                "PULLBACK_50": {"known_candidate_count": 3},
                            },
                        },
                        "cases_by_setup": {"a": fairness_case_a, "b": fairness_case_b},
                        "adaptive_cases_by_setup": {
                            "a": {
                                "walk_forward_evaluation_eligible": True,
                                "selected_result_known": True,
                                "selected_reward_r_proxy": 2.0,
                                "selected_trade_entered": True,
                                "selected_outcome_class": "TP1",
                                "selected_missed_tp1_before_entry": False,
                            },
                            "b": {
                                "walk_forward_evaluation_eligible": True,
                                "selected_result_known": True,
                                "selected_reward_r_proxy": 0.0,
                                "selected_trade_entered": False,
                                "selected_outcome_class": "NO_TRADE_NON_POSITIVE_EXPECTANCY",
                                "selected_missed_tp1_before_entry": False,
                            },
                            "c": {
                                "walk_forward_evaluation_eligible": False,
                                "selected_result_known": False,
                                "selected_reward_r_proxy": None,
                                "selected_trade_entered": False,
                                "selected_outcome_class": "NO_TRADE_WARMUP",
                            },
                        },
                    },
                },
            },
        },
    }
    fairness = build_adaptive_selection_fairness_audit(fairness_sample)
    assert fairness["candidate_count"] == 3
    assert fairness["walk_forward_decision_count"] == 2
    assert fairness["warmup_or_ineligible_count"] == 1
    assert fairness["matched_oos_candidate_count"] == 2
    assert fairness["methods"]["PULLBACK_38P2"]["cumulative_reward_r_proxy"] == 2.0
    assert fairness["methods"]["ADAPTIVE"]["cumulative_reward_r_proxy"] == 2.0
    assert fairness["original_method_specific_denominators_differ"] is True
    assert "does not independently prove" in build_panel(audit, recovery, fairness)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        run_self_test()
        print("Entry execution diagnostics self-test: PASS")
        return

    report = json.loads(REPORT_JSON.read_text(encoding="utf-8-sig"))
    audit = build_audit(report)
    recovery = build_post_stop_recovery_profile(report)
    fairness = build_adaptive_selection_fairness_audit(report)
    report.setdefault("summary", {})["entry_execution_diagnostics_audit"] = audit
    report.setdefault("research_audits", {})["entry_execution_diagnostics_audit"] = audit
    report.setdefault("summary", {})["post_stop_recovery_research_audit"] = recovery
    report.setdefault("research_audits", {})["post_stop_recovery_research_audit"] = recovery
    report.setdefault("summary", {})["adaptive_entry_fair_cohort_audit"] = fairness
    report.setdefault("research_audits", {})["adaptive_entry_fair_cohort_audit"] = fairness
    metadata = report.setdefault("metadata", {})
    derived = metadata.setdefault("derived_replay_audits", {})
    derived["entry_execution_diagnostics_audit"] = {
        "version": SCHEMA,
        "method": "DERIVED_FROM_PERSISTED_ENTRY_EXECUTION_CASES",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "status": audit["status"],
        "case_count": audit["case_count"],
        "entry_zone_touched_count": audit["entry_zone_touched_count"],
        "stop_case_count": audit["stop_case_count"],
    }
    derived["post_stop_recovery_research_audit"] = {
        "version": recovery["version"],
        "method": "DERIVED_FROM_PERSISTED_1M_POST_STOP_DIAGNOSTICS",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "status": recovery["status"],
        "stop_case_count": recovery["stop_case_count"],
        "complete_recovered_count": recovery["complete_recovered_count"],
        "complete_no_tp1_count": recovery["complete_no_tp1_count"],
    }
    derived["adaptive_entry_fair_cohort_audit"] = {
        "version": fairness["version"],
        "method": fairness["method"],
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "status": fairness["status"],
        "matched_oos_candidate_count": fairness["matched_oos_candidate_count"],
        "walk_forward_decision_count": fairness["walk_forward_decision_count"],
        "unresolved_excluded_count": fairness["unresolved_excluded_count"],
    }
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    enrich_html(REPORT_HTML, audit, recovery, fairness)
    print(
        "Entry execution diagnostics: "
        + f"{audit['case_count']} cases, {audit['stop_case_count']} Stop cases, "
        + f"{audit['far_edge_touched_count']} far-edge touched, "
        + f"{audit['far_edge_not_touched_count']} not touched."
    )


if __name__ == "__main__":
    main()
