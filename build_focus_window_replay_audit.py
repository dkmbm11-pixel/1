#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnostic-only, UTC-focused Replay audit for selected BTCUSDT dates.

Reads the persisted Replay JSON/CSV snapshot. It does not rerun HistoricalReplayEngine
and does not change Decision Engine V2, candidate eligibility, Entry, Stop or TP.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
REPORT_JSON = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.json"
REPORT_CSV = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.csv"
SCHEMA = "BTCUSDT_FOCUS_WINDOW_REPLAY_AUDIT_1.1"
FOCUS_DATES = {"2026-12-05", "2026-12-09", "2026-12-10", "2026-12-16"}
PRE_CUTOFF_DATE = "2026-12-03"
MAX_EPISODE_GAP_MINUTES = 360
REFERENCE_TOLERANCE_PCT = 0.25
MAX_PRIOR_EVENT_MINUTES = 360

OUTCOME_BUCKETS = {
    "TP2_REACHED_AFTER_TP1": "TP2",
    "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON": "TP1_ONLY",
    "TP1_THEN_STOP_BEFORE_TP2": "TP1_THEN_STOP",
    "STOP_BEFORE_TP1": "STOP_BEFORE_TP1",
    "ENTRY_AND_STOP_SAME_CANDLE_AMBIGUOUS": "AMBIGUOUS",
    "ENTRY_AND_TP1_SAME_CANDLE_AMBIGUOUS": "AMBIGUOUS",
    "ENTRY_STOP_TP1_SAME_CANDLE_AMBIGUOUS": "AMBIGUOUS",
}

CONTEXT_FIELDS = (
    "signal", "legacy_signal", "score", "risk_reward_1",
    "daily_bias", "structure_15m", "structure_1h", "structure_4h",
    "flow_alignment_state", "flow_spot_15m", "flow_spot_1h", "flow_spot_4h",
    "flow_futures_15m", "flow_futures_1h", "flow_futures_4h",
    "open_interest_delta_15m", "open_interest_delta_1h", "open_interest_delta_4h",
    "funding_rate", "top_trader_position_ratio",
    "v2_reversal_state", "reversal_event_type", "reversal_event_reference",
    "event_level", "sweep_extreme", "reversal_event_age_15m_bars",
    "sweep_detected", "reclaim_confirmed", "directional_rejection_confirmed",
    "choch_confirmed", "breakout_state", "breakout_direction", "trend_state",
    "active_major_leg_direction", "major_leg_direction",
    "core_watch_id", "core_watch_tier", "matched_watch_id",
    "breakout_watch_id", "watch_id", "event_id",
)

CASE_FIELDS = (
    "setup_id", "source", "side", "candidate_time_utc", "candidate_time_ms",
    "candidate_price", "entry_min", "entry_max", "estimated_fill_price",
    "entry_time_utc", "entry_time_ms", "entry_touch_time_ms",
    "entry_touch_candle_open", "entry_open_inside_zone", "entry_far_edge_touched",
    "entry_touch_mode", "bars_to_entry", "execution_model", "verified_fill",
    "stop_loss", "take_profit_1", "take_profit_2", "risk_reward_1",
    "outcome", "outcome_reason", "candidate_context",
)

CSV_CONTEXT_FIELDS = (
    "decision_engine_v2_version", "daily_bias", "structure_15m", "structure_1h",
    "structure_4h", "flow_alignment_state", "flow_spot_15m", "flow_spot_1h",
    "flow_futures_15m", "flow_futures_1h", "open_interest_delta_15m",
    "open_interest_delta_1h", "open_interest_delta_4h",
    "entry_decision_candidate_setup_id", "entry_decision_source",
    "entry_decision_side", "price",
)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _time(value: Any) -> datetime | None:
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value else None


def _event_time(event: dict) -> datetime | None:
    for key in ("time_utc", "timestamp_utc", "event_time_utc", "time_ms", "timestamp_ms", "event_time_ms"):
        parsed = _time(event.get(key))
        if parsed is not None:
            return parsed
    return None


def _event_type(event: dict) -> str:
    return str(event.get("event_type") or event.get("type") or event.get("name") or "UNKNOWN").upper()


def _direction(value: Any) -> str | None:
    raw = str(value or "").strip().upper()
    if raw in {"LONG", "BUY", "BULLISH", "UP"}:
        return "LONG"
    if raw in {"SHORT", "SELL", "BEARISH", "DOWN"}:
        return "SHORT"
    return None


def _case_time(case: dict) -> datetime | None:
    return _time(case.get("candidate_time_utc")) or _time(case.get("candidate_time_ms"))


def _bucket(outcome: Any) -> str:
    value = str(outcome or "UNKNOWN").strip().upper()
    if value in OUTCOME_BUCKETS:
        return OUTCOME_BUCKETS[value]
    if "AMBIGUOUS" in value:
        return "AMBIGUOUS"
    if value.startswith("ENTRY_ZONE_TOUCHED") or value in {
        "OPEN_AT_REPLAY_END", "ENTRY_OPEN_AT_REPLAY_END"
    }:
        return "UNRESOLVED"
    return "UNRESOLVED"


def _entry_interaction_summary(items: list[dict]) -> dict:
    touched = [item for item in items if _number(item.get("estimated_fill_price")) is not None]
    bars = Counter(str(item.get("bars_to_entry")) if item.get("bars_to_entry") is not None else "UNKNOWN" for item in touched)
    modes = Counter(str(item.get("entry_touch_mode") or "UNKNOWN") for item in touched)
    return {
        "candidate_count": len(items),
        "estimated_entry_zone_touch_count": len(touched),
        "immediate_next_1m_bar_count": sum(_number(item.get("bars_to_entry")) == 1 for item in touched),
        "open_inside_zone_count": sum(item.get("entry_open_inside_zone") is True for item in touched),
        "far_edge_touched_count": sum(item.get("entry_far_edge_touched") is True for item in touched),
        "far_edge_not_touched_count": sum(item.get("entry_far_edge_touched") is False for item in touched),
        "verified_fill_count": sum(item.get("verified_fill") is True for item in items),
        "bars_to_entry_counts": dict(sorted(bars.items())),
        "entry_touch_mode_counts": dict(sorted(modes.items())),
        "interpretation": (
            "Immediate next-bar open inside zone is an OHLC proxy and is not a later retest or verified exchange fill. "
            "Far-edge touch records zone traversal only."
        ),
    }


def _counter_summary(items: list[dict]) -> dict:
    counts = Counter(_bucket(item.get("outcome")) for item in items)
    tp1_reached = counts["TP2"] + counts["TP1_ONLY"] + counts["TP1_THEN_STOP"]
    resolved = tp1_reached + counts["STOP_BEFORE_TP1"]
    return {
        "candidate_count": len(items),
        "TP2": counts["TP2"],
        "TP1_ONLY": counts["TP1_ONLY"],
        "TP1_THEN_STOP": counts["TP1_THEN_STOP"],
        "STOP_BEFORE_TP1": counts["STOP_BEFORE_TP1"],
        "AMBIGUOUS": counts["AMBIGUOUS"],
        "UNRESOLVED": counts["UNRESOLVED"],
        "TP1_REACHED": tp1_reached,
        "directional_resolved": resolved,
        "TP1_rate_pct_of_directional_resolved": round(100 * tp1_reached / resolved, 2) if resolved else None,
        "small_sample_flag": len(items) < 5,
    }


def _candidate_context(case: dict) -> dict:
    context = case.get("candidate_context")
    if not isinstance(context, dict):
        context = {}
    return {key: context.get(key) for key in CONTEXT_FIELDS if key in context}


def _case_detail(case: dict, csv_row: dict | None, match_status: str) -> dict:
    detail = {key: case.get(key) for key in CASE_FIELDS if key in case}
    detail["outcome_bucket"] = _bucket(case.get("outcome"))
    detail["candidate_context_as_saved"] = _candidate_context(case)
    detail["csv_exact_candidate_join"] = {
        "status": match_status,
        "join_key": "candidate_time_ms == close_time_ms AND setup_id == entry_decision_candidate_setup_id",
        "fields": {key: csv_row.get(key) for key in CSV_CONTEXT_FIELDS if csv_row and key in csv_row},
    }
    diagnosis = case.get("entry_failure_diagnosis") or {}
    if isinstance(diagnosis, dict) and diagnosis:
        keep = (
            "diagnosis", "evidence_state", "entry_delay_minutes", "time_to_stop_minutes",
            "pre_entry_mfe_r", "pre_entry_mae_r", "pre_entry_tp1_progress_pct",
            "entry_timing_finding", "risk_to_median_1m_range_multiple",
            "risk_vs_local_range_band", "stop_wick_penetration_r",
            "stop_close_reclaimed_level", "post_stop_tp1_reached",
            "post_stop_path_state", "post_stop_minutes_to_tp1_from_stop",
            "post_stop_minutes_to_tp1_from_entry", "post_stop_stop_level_reclaimed",
            "post_stop_minutes_to_stop_level_reclaim", "post_stop_entry_level_reclaimed",
            "post_stop_minutes_to_entry_level_reclaim",
        )
        detail["entry_failure_diagnosis_as_saved"] = {
            key: diagnosis.get(key) for key in keep if key in diagnosis
        }
        structure = diagnosis.get("stop_structure_context") or {}
        if isinstance(structure, dict):
            detail["stop_structure_as_saved"] = {
                tf: {
                    key: (structure.get(tf) or {}).get(key)
                    for key in ("status", "pattern", "structure_state", "choch_state", "bar_age_minutes")
                    if key in (structure.get(tf) or {})
                }
                for tf in ("15m", "1h") if isinstance(structure.get(tf), dict)
            }
    return detail


def _case_reference(case: dict) -> float | None:
    context = case.get("candidate_context") or {}
    for key in ("reversal_event_reference", "event_level", "breakout_level", "watch_level"):
        value = _number(context.get(key))
        if value is not None and value > 0:
            return value
    return None


def _episode_link_reason(a: dict, b: dict) -> str | None:
    """Return an auditable linkage reason for two candidates, else None."""
    ta, tb = _case_time(a), _case_time(b)
    if ta is None or tb is None:
        return None
    gap = abs((tb - ta).total_seconds()) / 60.0
    if gap > MAX_EPISODE_GAP_MINUTES:
        return None
    if str(a.get("side") or "").upper() != str(b.get("side") or "").upper():
        return None

    ca, cb = a.get("candidate_context") or {}, b.get("candidate_context") or {}
    type_a = str(ca.get("reversal_event_type") or ca.get("signal") or "").upper()
    type_b = str(cb.get("reversal_event_type") or cb.get("signal") or "").upper()
    if type_a and type_b and type_a != type_b:
        return None

    ra, rb = _case_reference(a), _case_reference(b)
    sa, sb = _number(ca.get("sweep_extreme")), _number(cb.get("sweep_extreme"))

    def close(x, y):
        return (
            x is not None and y is not None and x > 0 and y > 0
            and abs(x - y) / max(x, y) * 100.0 <= REFERENCE_TOLERANCE_PCT
        )

    if close(ra, rb):
        return "SAME_EVENT_REFERENCE_WITHIN_0_25PCT"
    # Adjacent reversal candidates may roll the prior sweep extreme into the
    # next candidate's reference level. This is a structural link, not equality
    # of references, and is explicitly recorded to prevent double counting.
    if close(ra, sb) or close(rb, sa):
        return "REFERENCE_TO_OTHER_CANDIDATE_SWEEP_LINK"
    if close(sa, sb):
        return "SAME_SWEEP_EXTREME_WITHIN_0_25PCT"

    ids_a = {str(ca.get(k)) for k in ("core_watch_id", "matched_watch_id", "breakout_watch_id", "watch_id", "event_id") if ca.get(k)}
    ids_b = {str(cb.get(k)) for k in ("core_watch_id", "matched_watch_id", "breakout_watch_id", "watch_id", "event_id") if cb.get(k)}
    if ids_a.intersection(ids_b):
        return "SHARED_WATCH_OR_EVENT_ID"
    return None


def _episodes(cases: list[dict]) -> list[dict]:
    ordered = sorted(cases, key=lambda item: _case_time(item) or datetime.max.replace(tzinfo=timezone.utc))
    groups: list[list[dict]] = []
    group_links: list[list[dict]] = []
    for case in ordered:
        matched_index = None
        matched_case = None
        reason = None
        # Compare against all members, not only the most recent one, so a
        # linked reference/sweep chain is not split by an intermediate level.
        for group_index in range(len(groups) - 1, -1, -1):
            for member in reversed(groups[group_index]):
                candidate_reason = _episode_link_reason(member, case)
                if candidate_reason:
                    matched_index, matched_case, reason = group_index, member, candidate_reason
                    break
            if matched_index is not None:
                break
        if matched_index is None:
            groups.append([case])
            group_links.append([])
        else:
            groups[matched_index].append(case)
            group_links[matched_index].append({
                "from_setup_id": matched_case.get("setup_id"),
                "to_setup_id": case.get("setup_id"),
                "evidence": reason,
            })
    result = []
    for index, group in enumerate(groups, 1):
        first, last = group[0], group[-1]
        result.append({
            "episode_id": f"FOCUS_EPISODE_{index:03d}",
            "side": first.get("side"),
            "source_set": sorted({str(item.get("source") or "UNKNOWN") for item in group}),
            "reversal_event_type_set": sorted({
                str((item.get("candidate_context") or {}).get("reversal_event_type")
                    or (item.get("candidate_context") or {}).get("signal") or "UNKNOWN")
                for item in group
            }),
            "event_reference_levels": [_case_reference(item) for item in group],
            "sweep_extremes": [
                _number((item.get("candidate_context") or {}).get("sweep_extreme"))
                for item in group
            ],
            "start_utc": first.get("candidate_time_utc"),
            "end_utc": last.get("candidate_time_utc"),
            "candidate_count": len(group),
            "candidate_setup_ids": [item.get("setup_id") for item in group],
            "candidate_outcomes": [_bucket(item.get("outcome")) for item in group],
            "episode_outcome_summary": _counter_summary(group),
            "linkage_evidence": group_links[index - 1],
            "grouping_policy": (
                "PROBABLE_EPISODE: same side and compatible reversal label within "
                f"{MAX_EPISODE_GAP_MINUTES} minutes, linked by same reference, "
                "reference-to-other-sweep cross-link, same sweep extreme, or shared watch/event ID. "
                "Grouping is heuristic and is not ground truth."
            ),
        })
    return result


def _event_level(event: dict) -> float | None:
    for key in ("level", "price", "reference", "event_level", "watch_level"):
        value = _number(event.get(key))
        if value is not None and value > 0:
            return value
    return None


def _event_is_relevant(event: dict) -> bool:
    kind = _event_type(event)
    return any(token in kind for token in (
        "ALERT", "WATCH", "BREAKOUT", "REVERSAL", "CANDIDATE",
        "ENTRY", "SETUP", "SWEEP", "RECLAIM", "CHOCH", "STRUCTURE",
    ))


def _event_detail(event: dict) -> dict:
    keys = (
        "event_type", "type", "time_utc", "timestamp_utc", "time_ms", "timestamp_ms",
        "direction", "side", "state", "price", "level", "reference", "event_level",
        "score", "details", "message", "watch_id", "event_id", "setup_id",
    )
    item = {key: event.get(key) for key in keys if key in event}
    item["normalized_event_type"] = _event_type(event)
    item["normalized_direction"] = _direction(event.get("direction") or event.get("side"))
    item["event_level_normalized"] = _event_level(event)
    return item


def _prior_events_for_case(case: dict, events: list[dict]) -> list[dict]:
    candidate_time = _case_time(case)
    if candidate_time is None:
        return []
    side = _direction(case.get("side"))
    reference = _case_reference(case)
    found = []
    for event in events:
        if not _event_is_relevant(event):
            continue
        event_time = _event_time(event)
        if event_time is None or event_time >= candidate_time:
            continue
        age = (candidate_time - event_time).total_seconds() / 60.0
        if age > MAX_PRIOR_EVENT_MINUTES:
            continue
        event_side = _direction(event.get("direction") or event.get("side"))
        if side and event_side and side != event_side:
            continue
        level = _event_level(event)
        if reference is not None and level is not None:
            if abs(reference - level) / reference * 100.0 > 0.50:
                continue
        found.append((event_time, age, event))
    found.sort(key=lambda item: item[0])
    return [
        {
            **_event_detail(event),
            "age_before_candidate_minutes": round(age, 2),
            "match_policy": "STRICTLY_PRIOR_WITHIN_6H; direction-compatible; level within 0.50% when both levels exist",
        }
        for _, age, event in found[-12:]
    ]


def build_audit(report: dict, csv_text: str) -> dict:
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    raw_cases = execution.get("cases") or []
    events = report.get("events") or []
    if not isinstance(raw_cases, list) or not isinstance(events, list):
        raise ValueError("Replay execution cases and events must be lists")

    csv_rows = list(csv.DictReader(io.StringIO(str(csv_text or "").lstrip("\ufeff"))))
    rows_by_key: dict[tuple[int, str], list[dict]] = defaultdict(list)
    for row in csv_rows:
        try:
            ts = int(float(row.get("close_time_ms") or ""))
        except (TypeError, ValueError, OverflowError):
            continue
        setup_id = str(row.get("entry_decision_candidate_setup_id") or "").strip()
        if setup_id and setup_id not in {"—", "-"}:
            rows_by_key[(ts, setup_id)].append(row)

    selected = []
    rejected = Counter()
    for case in raw_cases:
        if not isinstance(case, dict):
            continue
        timestamp = _case_time(case)
        if timestamp is None:
            rejected["MISSING_CANDIDATE_TIME"] += 1
            continue
        date = timestamp.date().isoformat()
        is_focus = date in FOCUS_DATES
        is_pre = date < PRE_CUTOFF_DATE
        if not (is_focus or is_pre):
            continue
        try:
            candidate_ms = int(float(case.get("candidate_time_ms")))
        except (TypeError, ValueError, OverflowError):
            candidate_ms = int(timestamp.timestamp() * 1000)
        setup_id = str(case.get("setup_id") or "").strip()
        matches = rows_by_key.get((candidate_ms, setup_id), [])
        if len(matches) == 1:
            csv_row, status = matches[0], "EXACT_ONE_ROW"
        elif not matches:
            csv_row, status = None, "NO_EXACT_CSV_ROW"
            rejected[status] += 1
        else:
            csv_row, status = None, "DUPLICATE_EXACT_CSV_ROWS"
            rejected[status] += 1
        detail = _case_detail(case, csv_row, status)
        detail["candidate_date_utc"] = date
        detail["prior_context_events"] = _prior_events_for_case(case, events)
        selected.append(detail)

    by_date = {}
    for date in sorted({item["candidate_date_utc"] for item in selected}):
        items = [item for item in selected if item["candidate_date_utc"] == date]
        by_source_side = {}
        for source in sorted({str(item.get("source") or "UNKNOWN") for item in items}):
            for side in sorted({str(item.get("side") or "UNKNOWN") for item in items if str(item.get("source") or "UNKNOWN") == source}):
                cohort = [item for item in items if str(item.get("source") or "UNKNOWN") == source and str(item.get("side") or "UNKNOWN") == side]
                by_source_side[f"{source}|{side}"] = _counter_summary(cohort)
        by_date[date] = {
            **_counter_summary(items),
            "entry_interaction": _entry_interaction_summary(items),
            "by_source_and_side": by_source_side,
            "cases": items,
            "probable_episodes": _episodes([
                {
                    **item,
                    "candidate_time_utc": item.get("candidate_time_utc"),
                    "candidate_time_ms": item.get("candidate_time_ms"),
                    "candidate_context": item.get("candidate_context_as_saved") or {},
                }
                for item in items
            ]),
        }

    pre_cases = [item for item in selected if item["candidate_date_utc"] < PRE_CUTOFF_DATE]
    all_events = []
    for event in events:
        if not isinstance(event, dict) or not _event_is_relevant(event):
            continue
        event_time = _event_time(event)
        if event_time is None:
            continue
        date = event_time.date().isoformat()
        if date < PRE_CUTOFF_DATE or date in FOCUS_DATES:
            all_events.append((event_time, event))
    all_events.sort(key=lambda item: item[0])
    event_by_date = defaultdict(list)
    event_type_counts = defaultdict(Counter)
    for event_time, event in all_events:
        date = event_time.date().isoformat()
        detail = _event_detail(event)
        event_by_date[date].append(detail)
        event_type_counts[date][_event_type(event)] += 1

    pre_days = {}
    focus_days = {}
    for date in sorted(set(event_by_date) | {item["candidate_date_utc"] for item in pre_cases}):
        if date < PRE_CUTOFF_DATE:
            day_cases = [item for item in pre_cases if item["candidate_date_utc"] == date]
            pre_days[date] = {
                "candidate_summary": _counter_summary(day_cases),
                "event_type_counts": dict(sorted(event_type_counts[date].items())),
                "event_timeline": event_by_date.get(date, []),
            }
        elif date in FOCUS_DATES:
            focus_days[date] = {
                "event_type_counts": dict(sorted(event_type_counts[date].items())),
                "event_timeline": event_by_date.get(date, []),
            }

    pre_cutoff_summary = _counter_summary(pre_cases)
    episodes_all = _episodes([
        {
            **item,
            "candidate_time_utc": item.get("candidate_time_utc"),
            "candidate_time_ms": item.get("candidate_time_ms"),
            "candidate_context": item.get("candidate_context_as_saved") or {},
        }
        for item in selected
    ])
    return {
        "version": SCHEMA,
        "status": "READY" if selected else "NO_MATCHING_FOCUS_CASES",
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_tp_authority_changed": False,
        "timezone_policy": "ALL_FOCUS_WINDOWS_USE_UTC_CANDIDATE_DATE; no Vietnam-local date conversion",
        "focus_utc_dates": sorted(FOCUS_DATES),
        "pre_cutoff_utc_exclusive": PRE_CUTOFF_DATE,
        "pre_cutoff_scope": "ALL CANDIDATE CASES AND RELEVANT EVENTS WITH UTC DATE BEFORE 2026-12-03",
        "candidate_scope_count": len(selected),
        "candidate_case_csv_join": {
            "exact_one_row_count": sum(item["csv_exact_candidate_join"]["status"] == "EXACT_ONE_ROW" for item in selected),
            "rejected_join_counts": dict(sorted(rejected.items())),
            "policy": "Exact setup ID and candidate 15M close timestamp; source/side/price are visible for cross-check where available.",
        },
        "outcome_denominator_policy": (
            "TP1 reached = TP2 + TP1-only + TP1-then-Stop. Directional resolved = TP1 reached + Stop-before-TP1. "
            "Ambiguous and unresolved outcomes remain separate. Small cohorts are explicitly flagged."
        ),
        "pre_cutoff_candidate_summary": pre_cutoff_summary,
        "episode_grouping_policy": (
            "Probable same episode only when side and available reversal-event/signal labels are compatible, and candidates "
            f"are no more than {MAX_EPISODE_GAP_MINUTES} minutes apart, linked by same reference, reference-to-other-sweep "
            "cross-link, same sweep extreme, or shared watch/event identity. The linkage evidence is recorded per episode; "
            "grouping is heuristic and not ground truth."
        ),
        "entry_touch_interpretation": (
            "The saved 1M touch fields are descriptive OHLC proxies. An immediate next-bar open inside the entry zone "
            "is not called a later retest. A far-edge touch is not proof of an exchange fill. Verified fills remain separate."
        ),
        "by_utc_date": by_date,
        "pre_2026_12_03_daily_event_timeline": pre_days,
        "focus_date_event_timeline": focus_days,
        "probable_episodes_across_scope": episodes_all,
        "limitations": [
            "Derived only from the saved Replay JSON/CSV snapshot; HistoricalReplayEngine is not rerun.",
            "Prior event matching is a diagnostic subset, not proof that a specific alert caused or authorized the candidate.",
            "Probable episode grouping is heuristic and all underlying candidate cases remain available separately.",
            "OHLC touch outcomes and entry interactions are not verified exchange fills or realized PnL.",
            "No V2 scoring, priority, eligibility, Entry, Stop, TP, or live authority is changed.",
        ],
    }


def run_self_test() -> None:
    t1 = int(datetime(2026, 12, 10, 20, 29, tzinfo=timezone.utc).timestamp() * 1000)
    t2 = int(datetime(2026, 12, 10, 20, 44, tzinfo=timezone.utc).timestamp() * 1000)
    row_header = "close_time_ms,entry_decision_candidate_setup_id,entry_decision_source,entry_decision_side,price,decision_engine_v2_version"
    row1 = f"{t1},A,REVERSAL_EARLY,SHORT,47445.2,2.0.2"
    row2 = f"{t2},B,REVERSAL_EARLY,SHORT,47408.4,2.0.2"
    report = {
        "summary": {"entry_decision_ohlc_execution_audit": {"cases": [
            {"setup_id": "A", "source": "REVERSAL_EARLY", "side": "SHORT", "candidate_time_ms": t1,
             "candidate_time_utc": "2026-12-10T20:29:00+00:00", "candidate_price": 47445.2,
             "outcome": "TP2_REACHED_AFTER_TP1", "candidate_context": {"reversal_event_type": "UTAD", "reversal_event_reference": 47578.3}},
            {"setup_id": "B", "source": "REVERSAL_EARLY", "side": "SHORT", "candidate_time_ms": t2,
             "candidate_time_utc": "2026-12-10T20:44:00+00:00", "candidate_price": 47408.4,
             "outcome": "TP2_REACHED_AFTER_TP1", "candidate_context": {"reversal_event_type": "UTAD", "reversal_event_reference": 47578.3}},
        ]}},
        "events": [{"event_type": "REVERSAL_PRE_ALERT", "time_utc": "2026-12-10T20:00:00+00:00",
                    "direction": "SHORT", "level": 47578.3, "state": "READY"}],
    }
    # 10 Dec: same UTAD reference should remain one episode.
    audit = build_audit(report, row_header + "\n" + row1 + "\n" + row2 + "\n")
    day = audit["by_utc_date"]["2026-12-10"]
    assert audit["status"] == "READY"
    assert day["candidate_count"] == 2
    assert day["TP2"] == 2
    assert len(day["probable_episodes"]) == 1
    assert audit["candidate_case_csv_join"]["exact_one_row_count"] == 2
    assert day["cases"][0]["prior_context_events"]
    assert day["entry_interaction"]["immediate_next_1m_bar_count"] == 0

    # 16 Dec: the first candidate's sweep extreme becomes the next candidate's
    # event reference. This cross-link should group the TP1 and TP2 candidates.
    base = int(datetime(2026, 12, 16, 16, 59, tzinfo=timezone.utc).timestamp() * 1000)
    linked_a = {
        "setup_id": "C", "source": "REVERSAL_EARLY", "side": "LONG",
        "candidate_time_ms": base, "candidate_time_utc": "2026-12-16T16:59:00+00:00",
        "candidate_context": {
            "reversal_event_type": "BULLISH_SPRING_RECLAIM",
            "reversal_event_reference": 42638.9, "sweep_extreme": 42522.0,
        }, "outcome": "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
    }
    linked_b = {
        "setup_id": "D", "source": "REVERSAL_EARLY", "side": "LONG",
        "candidate_time_ms": base + 105 * 60_000, "candidate_time_utc": "2026-12-16T18:44:00+00:00",
        "candidate_context": {
            "reversal_event_type": "BULLISH_SPRING_RECLAIM",
            "reversal_event_reference": 42522.0, "sweep_extreme": 42488.8,
        }, "outcome": "TP2_REACHED_AFTER_TP1",
    }
    linked_episodes = _episodes([linked_a, linked_b])
    assert len(linked_episodes) == 1
    assert linked_episodes[0]["candidate_outcomes"] == ["TP1_ONLY", "TP2"]
    assert linked_episodes[0]["linkage_evidence"][0]["evidence"] == "REFERENCE_TO_OTHER_CANDIDATE_SWEEP_LINK"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        run_self_test()
        print("Focus-window Replay audit self-test: PASS")
        return
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8-sig"))
    csv_text = REPORT_CSV.read_text(encoding="utf-8-sig")
    audit = build_audit(report, csv_text)
    report.setdefault("summary", {})["focus_window_replay_audit"] = audit
    report.setdefault("research_audits", {})["focus_window_replay_audit"] = audit
    report.setdefault("metadata", {}).setdefault("derived_replay_audits", {})["focus_window_replay_audit"] = {
        "version": SCHEMA,
        "method": "DIAGNOSTIC_FROM_PERSISTED_JSON_CSV_NO_ENGINE_RERUN",
        "status": audit["status"],
        "candidate_scope_count": audit["candidate_scope_count"],
        "exact_one_row_count": audit["candidate_case_csv_join"]["exact_one_row_count"],
        "decision_engine_v2_changed": False,
        "entry_stop_tp_authority_changed": False,
    }
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        "Focus-window audit: "
        f"{audit['candidate_scope_count']} candidate cases; "
        f"{audit['candidate_case_csv_join']['exact_one_row_count']} exact CSV joins; "
        f"{len(audit['probable_episodes_across_scope'])} probable episodes."
    )


if __name__ == "__main__":
    main()
