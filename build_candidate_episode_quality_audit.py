#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a whole-window, episode-deduplicated Replay quality audit.

This audit groups repeated setup candidates that likely belong to one market
event, then reports outcomes at both setup and probable-episode level.
Candidate-time features are accepted only from snapshots timestamped at or
before the candidate close. Outcomes are labels only, never predictors.

It is diagnostic research. It does not change Decision Engine V2, candidate
eligibility, Entry, Stop, TP, or live execution authority.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from build_focus_window_replay_audit import _bucket, _case_time, _episodes, _time

ROOT = Path(__file__).resolve().parent
REPORT_JSON = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.json"
SCHEMA = "CANDIDATE_EPISODE_QUALITY_AUDIT_1.0"

REVERSAL_SOURCES = {"REVERSAL_EARLY", "REVERSAL_CONFIRMED"}
BREAKOUT_SOURCES = {"BREAKOUT_EARLY", "BREAKOUT_RETEST"}


def _side(value: Any) -> str:
    text = str(value or "UNKNOWN").upper()
    return text if text in {"LONG", "SHORT"} else "UNKNOWN"


def _module(source: Any) -> str:
    value = str(source or "UNKNOWN").upper()
    if value in REVERSAL_SOURCES:
        return "REVERSAL"
    if value in BREAKOUT_SOURCES:
        return "BREAKOUT"
    if value == "TREND":
        return "TREND"
    return "OTHER"


def _episode_outcome(cases: list[dict]) -> str:
    buckets = [_bucket(case.get("outcome")) for case in cases]
    has_tp2 = "TP2" in buckets
    has_tp1_only = "TP1_ONLY" in buckets
    has_tp1_stop = "TP1_THEN_STOP" in buckets
    has_stop = "STOP_BEFORE_TP1" in buckets
    has_tp1 = has_tp2 or has_tp1_only or has_tp1_stop
    if has_tp1 and has_stop:
        return "MIXED_TP1_AND_STOP_CANDIDATES"
    if has_tp2:
        return "TP2_REACHED"
    if has_tp1_only:
        return "TP1_ONLY"
    if has_tp1_stop:
        return "TP1_THEN_STOP"
    if has_stop:
        return "STOP_BEFORE_TP1"
    if "AMBIGUOUS" in buckets:
        return "AMBIGUOUS_ONLY"
    return "UNRESOLVED_ONLY"


def _asof_context(case: dict) -> tuple[dict, str]:
    context = case.get("candidate_context")
    if not isinstance(context, dict) or not context:
        return {}, "MISSING_CONTEXT"
    candidate_time = _case_time(case)
    snapshot_time = _time(context.get("snapshot_time_utc"))
    if candidate_time is None or snapshot_time is None:
        return {}, "MISSING_CANDIDATE_OR_SNAPSHOT_TIME"
    if snapshot_time > candidate_time:
        return {}, "REJECTED_FUTURE_SNAPSHOT"
    return context, "VALID_AS_OF_CANDIDATE"


def _structure_alignment(value: Any, side: str) -> str:
    raw = str(value or "UNKNOWN").upper()
    aligned = "BULLISH_HH_HL" if side == "LONG" else "BEARISH_LH_LL"
    opposed = "BEARISH_LH_LL" if side == "LONG" else "BULLISH_HH_HL"
    if raw == aligned:
        return "ALIGNED"
    if raw == opposed:
        return "OPPOSED"
    return "MIXED_OR_UNKNOWN"


def _daily_alignment(context: dict, side: str) -> str:
    raw = str(context.get("v2_daily_bias") or context.get("daily_bias") or "UNKNOWN").upper()
    if raw in {"UNAVAILABLE", "MIXED_OR_UNAVAILABLE", "UNKNOWN", "NONE"}:
        return "MIXED_OR_UNKNOWN"
    if raw == ("BULLISH" if side == "LONG" else "BEARISH"):
        return "ALIGNED"
    if raw == ("BEARISH" if side == "LONG" else "BULLISH"):
        return "OPPOSED"
    return "MIXED_OR_UNKNOWN"


def _event_age(context: dict) -> str:
    value = context.get("reversal_event_age_15m_bars")
    try:
        age = float(value)
    except (TypeError, ValueError, OverflowError):
        return "UNKNOWN"
    if age <= 1:
        return "FRESH_1_BAR"
    if age <= 2:
        return "AGE_2_BARS"
    return "AGE_3_PLUS_BARS"


def _episode_stats(items: list[dict]) -> dict:
    counts = Counter(item["episode_outcome"] for item in items)
    pure_resolved = sum(counts[key] for key in (
        "TP2_REACHED", "TP1_ONLY", "TP1_THEN_STOP", "STOP_BEFORE_TP1"
    ))
    tp1_reached = sum(counts[key] for key in ("TP2_REACHED", "TP1_ONLY", "TP1_THEN_STOP"))
    return {
        "episode_count": len(items),
        "TP2_REACHED": counts["TP2_REACHED"],
        "TP1_ONLY": counts["TP1_ONLY"],
        "TP1_THEN_STOP": counts["TP1_THEN_STOP"],
        "STOP_BEFORE_TP1": counts["STOP_BEFORE_TP1"],
        "MIXED_TP1_AND_STOP_CANDIDATES": counts["MIXED_TP1_AND_STOP_CANDIDATES"],
        "AMBIGUOUS_ONLY": counts["AMBIGUOUS_ONLY"],
        "UNRESOLVED_ONLY": counts["UNRESOLVED_ONLY"],
        "pure_resolved_episode_count": pure_resolved,
        "TP1_reached_pct_of_pure_resolved": round(100.0 * tp1_reached / pure_resolved, 2) if pure_resolved else None,
        "denominator_policy": (
            "Pure resolved episode denominator only: TP2 + TP1-only + TP1-then-Stop + Stop-before-TP1. "
            "Mixed episodes, ambiguous episodes and unresolved episodes are excluded from this rate and shown separately."
        ),
        "small_sample_flag": len(items) < 5,
    }


def _feature_cohorts(episodes: list[dict]) -> dict:
    feature_keys = (
        "event_age_15m",
        "flow_alignment_state",
        "structure_15m_alignment",
        "structure_1h_alignment",
        "structure_4h_alignment",
        "daily_bias_alignment",
    )
    output = {}
    for feature in feature_keys:
        groups = defaultdict(list)
        for episode in episodes:
            value = episode.get("first_candidate_asof_features", {}).get(feature, "UNKNOWN")
            groups[str(value)].append(episode)
        output[feature] = {
            value: _episode_stats(group) for value, group in sorted(groups.items())
        }
    return output


def build_audit(report: dict) -> dict:
    execution = (report.get("summary") or {}).get("entry_decision_ohlc_execution_audit") or {}
    raw_cases = execution.get("cases") or []
    if not isinstance(raw_cases, list):
        raise ValueError("entry_decision_ohlc_execution_audit.cases must be a list")

    # One persisted setup ID is one candidate. Duplicate IDs are retained only
    # once so that duplicate report rows cannot inflate the setup denominator.
    by_id = {}
    duplicate_ids = Counter()
    rejected = Counter()
    for case in raw_cases:
        if not isinstance(case, dict):
            rejected["INVALID_CASE_ROW"] += 1
            continue
        setup_id = str(case.get("setup_id") or "").strip()
        if not setup_id:
            rejected["MISSING_SETUP_ID"] += 1
            continue
        if _case_time(case) is None:
            rejected["MISSING_CANDIDATE_TIME"] += 1
            continue
        if setup_id in by_id:
            duplicate_ids[setup_id] += 1
            continue
        by_id[setup_id] = case

    cases = sorted(by_id.values(), key=lambda item: _case_time(item))
    grouped = _episodes(cases)
    episodes = []
    case_by_id = {str(case["setup_id"]): case for case in cases}

    for grouped_episode in grouped:
        members = [
            case_by_id[setup_id]
            for setup_id in grouped_episode.get("candidate_setup_ids", [])
            if setup_id in case_by_id
        ]
        if not members:
            continue
        members.sort(key=lambda item: _case_time(item))
        first = members[0]
        context, snapshot_status = _asof_context(first)
        side = _side(first.get("side"))
        source = str(first.get("source") or "UNKNOWN").upper()
        features = {
            "event_age_15m": _event_age(context),
            "flow_alignment_state": str(context.get("flow_alignment_state") or "UNKNOWN").upper(),
            "structure_15m_alignment": _structure_alignment(context.get("structure_15m"), side),
            "structure_1h_alignment": _structure_alignment(context.get("structure_1h"), side),
            "structure_4h_alignment": _structure_alignment(context.get("structure_4h"), side),
            "daily_bias_alignment": _daily_alignment(context, side),
        } if snapshot_status == "VALID_AS_OF_CANDIDATE" else {
            key: "UNKNOWN" for key in (
                "event_age_15m", "flow_alignment_state", "structure_15m_alignment",
                "structure_1h_alignment", "structure_4h_alignment", "daily_bias_alignment"
            )
        }
        episodes.append({
            "episode_id": grouped_episode.get("episode_id"),
            "module": _module(source),
            "first_source": source,
            "source_set": sorted({str(item.get("source") or "UNKNOWN").upper() for item in members}),
            "side": side,
            "start_utc": grouped_episode.get("start_utc"),
            "end_utc": grouped_episode.get("end_utc"),
            "candidate_count": len(members),
            "candidate_setup_ids": [str(item.get("setup_id")) for item in members],
            "candidate_outcomes": [_bucket(item.get("outcome")) for item in members],
            "episode_outcome": _episode_outcome(members),
            "linkage_evidence": grouped_episode.get("linkage_evidence", []),
            "first_candidate_snapshot_status": snapshot_status,
            "first_candidate_asof_features": features,
        })

    by_module_side = defaultdict(list)
    by_module = defaultdict(list)
    for episode in episodes:
        by_module_side[f"{episode['module']}|{episode['side']}"].append(episode)
        by_module[episode["module"]].append(episode)

    case_outcomes = Counter(_bucket(case.get("outcome")) for case in cases)
    module_side_summary = {
        key: _episode_stats(value) for key, value in sorted(by_module_side.items())
    }
    module_summary = {
        key: _episode_stats(value) for key, value in sorted(by_module.items())
    }

    return {
        "version": SCHEMA,
        "status": "READY" if episodes else "UNAVAILABLE_NO_CANDIDATES",
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_tp_authority_changed": False,
        "hard_gate_promoted": False,
        "candidate_unit": "ONE_UNIQUE_SETUP_ID",
        "episode_unit": "ONE_PROBABLE_MARKET_EPISODE_USING_EXISTING_FOCUS_AUDIT_LINKAGE_POLICY",
        "candidate_count": len(cases),
        "raw_case_row_count": len(raw_cases),
        "duplicate_setup_id_count": sum(duplicate_ids.values()),
        "rejected_case_rows": dict(sorted(rejected.items())),
        "candidate_outcome_counts": dict(sorted(case_outcomes.items())),
        "probable_episode_count": len(episodes),
        "candidate_per_episode_distribution": dict(sorted(Counter(str(item["candidate_count"]) for item in episodes).items())),
        "episode_outcome_summary": _episode_stats(episodes),
        "episode_outcomes_by_module": module_summary,
        "episode_outcomes_by_module_and_side": module_side_summary,
        "asof_snapshot_status_counts": dict(sorted(Counter(item["first_candidate_snapshot_status"] for item in episodes).items())),
        "episode_feature_cohorts": _feature_cohorts(episodes),
        "probable_episodes": episodes,
        "method_contract_v0_1": {
            "reversal": [
                "Treat Spring-Reclaim and UTAD-Reclaim as reversal-event families, not standalone Entry commands.",
                "Prefer fresh event context (candidate-time event age of one closed 15M bar); older events are lower-priority observations, not automatic vetoes.",
                "Use Flow alignment and 15M structure as quality evidence. Do not require every Flow lane or every timeframe to agree.",
                "Do not require confirmed CHoCH; keep it as supplementary structure evidence.",
                "Keep Daily/1H/4H bias as context. A counter-trend reversal may remain a candidate, but must be labelled as counter-trend.",
            ],
            "breakout": [
                "Keep Breakout Early and Breakout Retest separate from reversal candidates.",
                "Treat a closed breakout as detection, not proof of a held breakout or a completed Entry.",
                "Research retest/hold and continuation entries as separate execution variants; invalidate a setup if price closes back inside the broken range.",
            ],
            "entry_comparison": [
                "Compare Early, later confirmation, and 25%/38.2%/50% pullback variants as separate same-event execution paths.",
                "Do not count a TP1 reached before the delayed entry as a delayed-entry win; classify it as a missed-entry/no-trade case.",
                "A Stop followed by later TP1 is still a stopped first attempt; any re-entry requires a new, strictly later confirmation.",
            ],
            "research_rules": [
                "Outcome labels are joined only after candidate-time features are frozen.",
                "Deduplicate probable same-event candidates for episode-level statistics while retaining every setup-level row.",
                "Do not promote a rule to V2 until an independent chronological holdout, verified-fill or defensible cost model, and adequate sample are available.",
            ],
        },
        "grouping_policy": (
            "Uses build_focus_window_replay_audit._episodes: same side and compatible event/signal labels, within the configured "
            "episode time window, with reference/sweep/watch linkage. It is a probable-episode heuristic, not ground truth. "
            "All setup-level IDs and outcomes remain visible."
        ),
        "outcome_policy": (
            "An episode is MIXED when at least one candidate reaches TP1 and another candidate Stops before TP1. "
            "Mixed episodes are not counted as pure wins or pure losses. TP1-then-Stop remains distinct from TP1-only and TP2."
        ),
        "lookahead_policy": (
            "Feature values use only the earliest candidate in each probable episode and only when its candidate_context.snapshot_time_utc "
            "exists and is <= candidate_time. Future or missing snapshots become UNKNOWN. Retrospective outcomes are used only as labels."
        ),
        "limitations": [
            "Episode linkage is heuristic; a stable parent event ID is not yet proven for all Early and Confirmed candidates.",
            "OHLC touch outcomes are not verified exchange fills and do not include fees, spread, slippage, queue priority or partial fills.",
            "The audit is a whole-window descriptive comparison, not independent external out-of-sample validation.",
            "The current dataset has partial market-context coverage; unknown candidate-time features remain UNKNOWN.",
            "No V2 score, priority, eligibility, Entry, Stop, TP or live authority is changed.",
        ],
    }


def run_self_test() -> None:
    base_ms = 1796933699999
    cases = [
        {
            "setup_id": "A", "side": "SHORT", "source": "REVERSAL_EARLY",
            "candidate_time_ms": base_ms, "candidate_time_utc": "2026-12-10T20:29:59.999+00:00",
            "outcome": "STOP_BEFORE_TP1",
            "candidate_context": {
                "snapshot_time_utc": "2026-12-10T20:29:59.999+00:00",
                "reversal_event_type": "BEARISH_UTAD_RECLAIM",
                "reversal_event_reference": 47578.3, "sweep_extreme": 47620.0,
                "reversal_event_age_15m_bars": 1, "flow_alignment_state": "SUPPORT_MAJORITY",
                "structure_15m": "BEARISH_LH_LL", "structure_1h": "BEARISH_LH_LL",
                "structure_4h": "RANGE_OR_MIXED", "v2_daily_bias": "BEARISH",
            },
        },
        {
            "setup_id": "B", "side": "SHORT", "source": "REVERSAL_EARLY",
            "candidate_time_ms": base_ms + 15 * 60_000, "candidate_time_utc": "2026-12-10T20:44:59.999+00:00",
            "outcome": "TP2_REACHED_AFTER_TP1",
            "candidate_context": {
                "snapshot_time_utc": "2026-12-10T20:44:59.999+00:00",
                "reversal_event_type": "BEARISH_UTAD_RECLAIM",
                "reversal_event_reference": 47578.3, "sweep_extreme": 47550.0,
                "reversal_event_age_15m_bars": 1, "flow_alignment_state": "OPPOSITION_MAJORITY",
                "structure_15m": "BEARISH_LH_LL", "structure_1h": "BEARISH_LH_LL",
                "structure_4h": "RANGE_OR_MIXED", "v2_daily_bias": "BEARISH",
            },
        },
    ]
    audit = build_audit({"summary": {"entry_decision_ohlc_execution_audit": {"cases": cases}}})
    assert audit["candidate_count"] == 2
    assert audit["probable_episode_count"] == 1
    assert audit["episode_outcome_summary"]["MIXED_TP1_AND_STOP_CANDIDATES"] == 1
    assert audit["episode_feature_cohorts"]["event_age_15m"]["FRESH_1_BAR"]["episode_count"] == 1
    assert audit["decision_engine_v2_changed"] is False

    future = {
        "setup_id": "C", "side": "LONG", "source": "REVERSAL_EARLY",
        "candidate_time_ms": base_ms + 60 * 60_000, "candidate_time_utc": "2026-12-10T21:29:59.999+00:00",
        "outcome": "STOP_BEFORE_TP1",
        "candidate_context": {
            "snapshot_time_utc": "2026-12-10T21:44:59.999+00:00",
            "reversal_event_type": "BULLISH_SPRING_RECLAIM",
            "reversal_event_reference": 42000.0, "sweep_extreme": 41900.0,
            "reversal_event_age_15m_bars": 1, "flow_alignment_state": "SUPPORT_MAJORITY",
        },
    }
    second = build_audit({"summary": {"entry_decision_ohlc_execution_audit": {"cases": [future]}}})
    assert second["asof_snapshot_status_counts"] == {"REJECTED_FUTURE_SNAPSHOT": 1}
    assert second["probable_episodes"][0]["first_candidate_asof_features"]["flow_alignment_state"] == "UNKNOWN"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        run_self_test()
        print("Candidate episode quality audit self-test: PASS")
        return

    report = json.loads(REPORT_JSON.read_text(encoding="utf-8-sig"))
    audit = build_audit(report)
    report.setdefault("research_audits", {})["candidate_episode_quality_audit"] = audit
    report.setdefault("metadata", {}).setdefault("derived_replay_audits", {})["candidate_episode_quality_audit"] = {
        "version": SCHEMA,
        "method": "WHOLE_WINDOW_EPISODE_DEDUPED_DIAGNOSTIC_NO_ENGINE_RERUN",
        "status": audit["status"],
        "candidate_count": audit["candidate_count"],
        "probable_episode_count": audit["probable_episode_count"],
        "decision_engine_v2_changed": False,
        "entry_stop_tp_authority_changed": False,
    }
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        "Candidate episode quality audit: "
        f"{audit['candidate_count']} unique setups -> {audit['probable_episode_count']} probable episodes; "
        f"mixed episodes={audit['episode_outcome_summary']['MIXED_TP1_AND_STOP_CANDIDATES']}."
    )


if __name__ == "__main__":
    main()
