#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a no-lookahead LONG reversal alert-to-candidate timing audit.

This renderer-side research audit uses only saved Replay events that occur
strictly before each candidate. Outcomes are attached after matching for
retrospective cohort comparison only. It never changes Decision Engine V2,
Entry/Stop/TP, or live execution authority.
"""
from __future__ import annotations

import argparse
import html
import json
import math
import re
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPORT_JSON = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.json"
REPORT_HTML = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY_CHART.html"
SCHEMA = "REVERSAL_PRE_ENTRY_TIMING_AUDIT_1.0"
PANEL_START = "<!-- REVERSAL_PRE_ENTRY_TIMING_PANEL_START -->"
PANEL_END = "<!-- REVERSAL_PRE_ENTRY_TIMING_PANEL_END -->"
LOCAL_TZ = timezone(timedelta(hours=7))
FOCUS_LOCAL_DATE = "2026-12-16"
MAX_ALERT_LOOKBACK_MINUTES = 360
MAX_EPISODE_GAP_MINUTES = 60
LEVEL_TOLERANCE_PCT = 0.25
REVERSAL_SOURCES = {"REVERSAL_EARLY", "REVERSAL_CONFIRMED"}


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _time(value):
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value):
    return value.astimezone(timezone.utc).isoformat() if value else None


def _median(values):
    clean = [x for item in values if (x := _number(item)) is not None]
    return round(statistics.median(clean), 3) if clean else None


def _event_type(event):
    return str(event.get("event_type") or event.get("type") or "").upper()


def _candidate_time(case):
    return _time(case.get("candidate_time_utc")) or _time(case.get("candidate_time_ms"))


def _alert_level(event):
    direct = _number(event.get("level"))
    if direct is not None:
        return direct
    details = str(event.get("details") or "")
    match = re.search(r"(?:Level|level)\s*:?\s*\$?([0-9][0-9,]*(?:\.[0-9]+)?)", details)
    if not match:
        return None
    return _number(match.group(1).replace(",", ""))


def _case_outcome_bucket(outcome):
    value = str(outcome or "UNKNOWN")
    if value == "TP2_REACHED_AFTER_TP1":
        return "TP2"
    if value == "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON":
        return "TP1_ONLY"
    if value == "TP1_THEN_STOP_BEFORE_TP2":
        return "TP1_THEN_STOP"
    if value == "STOP_BEFORE_TP1":
        return "STOP_BEFORE_TP1"
    if "AMBIGUOUS" in value:
        return "AMBIGUOUS"
    return "UNRESOLVED"


def _episode_for_case(case, alerts):
    candidate_time = _candidate_time(case)
    context = case.get("candidate_context") or {}
    reference = _number(context.get("reversal_event_reference"))
    if reference is None:
        reference = _number(context.get("event_level"))
    if candidate_time is None or reference is None or reference <= 0:
        return None

    eligible = []
    for event in alerts:
        event_time = _time(event.get("time_utc") or event.get("timestamp_utc"))
        level = _alert_level(event)
        if event_time is None or level is None or level <= 0:
            continue
        age_minutes = (candidate_time - event_time).total_seconds() / 60.0
        if age_minutes <= 0 or age_minutes > MAX_ALERT_LOOKBACK_MINUTES:
            continue
        if abs(level - reference) / reference * 100.0 > LEVEL_TOLERANCE_PCT:
            continue
        eligible.append((event_time, event, age_minutes))
    if not eligible:
        return None

    eligible.sort(key=lambda item: item[0])
    episodes = []
    current = []
    for item in eligible:
        if current and (item[0] - current[-1][0]).total_seconds() / 60.0 > MAX_EPISODE_GAP_MINUTES:
            episodes.append(current)
            current = []
        current.append(item)
    if current:
        episodes.append(current)
    episode = episodes[-1]
    first_time, first_event, _ = episode[0]
    last_time, last_event, _ = episode[-1]
    return {
        "episode_start_utc": _iso(first_time),
        "episode_last_alert_utc": _iso(last_time),
        "episode_start_state": first_event.get("state"),
        "episode_last_state": last_event.get("state"),
        "episode_alert_count": len(episode),
        "episode_start_price": _number(first_event.get("price")),
        "episode_last_price": _number(last_event.get("price")),
        "episode_level": _alert_level(first_event),
        "lead_from_first_alert_minutes": round((candidate_time - first_time).total_seconds() / 60.0, 3),
        "lead_from_last_alert_minutes": round((candidate_time - last_time).total_seconds() / 60.0, 3),
        "episode_id": "LONG_ALERT_" + first_time.strftime("%Y%m%dT%H%M%S"),
        "matching_policy": "LONG_ALERT_LEVEL_WITHIN_0.25PCT_AND_STRICTLY_BEFORE_CANDIDATE",
    }


def _lead_bucket(minutes):
    if minutes is None:
        return "NO_MATCHED_PRIOR_ALERT"
    if minutes <= 15:
        return "0_TO_15_MIN"
    if minutes <= 60:
        return "15_TO_60_MIN"
    if minutes <= 180:
        return "1_TO_3_HOURS"
    return "3_TO_6_HOURS"


def _flow_15m_combo(row):
    spot = str(row.get("flow_spot_15m") or "UNKNOWN").upper()
    futures = str(row.get("flow_futures_15m") or "UNKNOWN").upper()
    if spot == "BULLISH" and futures == "BULLISH":
        return "BOTH_15M_BULLISH"
    if spot == "BULLISH" and futures == "BEARISH":
        return "SPOT_ONLY_BULLISH"
    if spot == "BEARISH" and futures == "BULLISH":
        return "FUTURES_ONLY_BULLISH"
    if spot == "BEARISH" and futures == "BEARISH":
        return "BOTH_15M_BEARISH"
    return "MIXED_OR_UNKNOWN"


def _higher_tf_structure(row):
    s1 = str(row.get("structure_1h") or "UNKNOWN").upper()
    s4 = str(row.get("structure_4h") or "UNKNOWN").upper()
    b1 = s1 == "BULLISH_HH_HL"
    b4 = s4 == "BULLISH_HH_HL"
    if b1 and b4:
        return "1H_AND_4H_BULLISH"
    if b1:
        return "1H_ONLY_BULLISH"
    if b4:
        return "4H_ONLY_BULLISH"
    if s1 != "UNKNOWN" and s4 != "UNKNOWN":
        return "NEITHER_1H_NOR_4H_BULLISH"
    return "UNKNOWN"


def _oi_sign_regime(row):
    values = [_number(row.get(key)) for key in (
        "open_interest_delta_15m", "open_interest_delta_1h", "open_interest_delta_4h"
    )]
    if any(value is None for value in values):
        return "INCOMPLETE"
    positives = sum(value > 0 for value in values)
    negatives = sum(value < 0 for value in values)
    if positives == 3:
        return "ALL_3_POSITIVE"
    if negatives == 3:
        return "ALL_3_NEGATIVE"
    if positives >= 2:
        return "MOSTLY_POSITIVE"
    if negatives >= 2:
        return "MOSTLY_NEGATIVE"
    return "MIXED"


def _cohort_stats(rows):
    counts = {
        "case_count": len(rows),
        "TP2": sum(row.get("outcome_bucket") == "TP2" for row in rows),
        "TP1_ONLY": sum(row.get("outcome_bucket") == "TP1_ONLY" for row in rows),
        "TP1_THEN_STOP": sum(row.get("outcome_bucket") == "TP1_THEN_STOP" for row in rows),
        "STOP_BEFORE_TP1": sum(row.get("outcome_bucket") == "STOP_BEFORE_TP1" for row in rows),
        "AMBIGUOUS": sum(row.get("outcome_bucket") == "AMBIGUOUS" for row in rows),
    }
    counts["UNRESOLVED"] = (
        counts["case_count"] - counts["TP2"] - counts["TP1_ONLY"]
        - counts["TP1_THEN_STOP"] - counts["STOP_BEFORE_TP1"] - counts["AMBIGUOUS"]
    )
    counts["TP1_REACHED"] = counts["TP2"] + counts["TP1_ONLY"] + counts["TP1_THEN_STOP"]
    counts["RESOLVED_DIRECTIONAL"] = counts["TP1_REACHED"] + counts["STOP_BEFORE_TP1"]
    denom = counts["RESOLVED_DIRECTIONAL"]
    counts["TP1_RATE_PCT_OF_RESOLVED"] = (
        round(100.0 * counts["TP1_REACHED"] / denom, 2) if denom else None
    )
    counts["STOP_RATE_PCT_OF_RESOLVED"] = (
        round(100.0 * counts["STOP_BEFORE_TP1"] / denom, 2) if denom else None
    )
    counts["TP2_RATE_PCT_OF_TP1_REACHED"] = (
        round(100.0 * counts["TP2"] / counts["TP1_REACHED"], 2)
        if counts["TP1_REACHED"] else None
    )
    counts["small_sample_flag"] = len(rows) < 5
    return counts


def _candidate_iso_week(row):
    date_value = str(row.get("candidate_local_date") or "")
    try:
        iso = datetime.fromisoformat(date_value).isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    except ValueError:
        return "UNKNOWN_WEEK"


def build_flow_structure_cohort_audit(rows):
    """Retrospective outcome comparison by fields known at candidate time."""
    features = {
        "spot_15m_flow": lambda row: str(row.get("flow_spot_15m") or "UNKNOWN").upper(),
        "futures_15m_flow": lambda row: str(row.get("flow_futures_15m") or "UNKNOWN").upper(),
        "combined_15m_flow": _flow_15m_combo,
        "flow_alignment_state": lambda row: str(row.get("flow_alignment_state") or "UNKNOWN").upper(),
        "spot_1h_flow": lambda row: str(row.get("flow_spot_1h") or "UNKNOWN").upper(),
        "higher_tf_structure": _higher_tf_structure,
        "daily_bias": lambda row: str(row.get("daily_bias") or "UNKNOWN").upper(),
        "spring_event_age_15m_bars": lambda row: str(row.get("reversal_event_age_15m_bars") if row.get("reversal_event_age_15m_bars") is not None else "UNKNOWN"),
        "oi_delta_sign_regime": _oi_sign_regime,
    }
    by_feature = {}
    for feature, key_fn in features.items():
        groups = {}
        for row in rows:
            key = key_fn(row)
            groups.setdefault(key, []).append(row)
        by_feature[feature] = {
            key: _cohort_stats(group) for key, group in sorted(groups.items())
        }

    weekly = {}
    for row in rows:
        week = _candidate_iso_week(row)
        key = f"{week}|{str(row.get('flow_spot_15m') or 'UNKNOWN').upper()}"
        weekly.setdefault(key, []).append(row)

    weekly_by_spot_15m = {
        key: _cohort_stats(group) for key, group in sorted(weekly.items())
    }

    def _known_flow(row, key):
        value = str(row.get(key) or "").upper()
        return value if value in {"BULLISH", "BEARISH"} else None

    def _all_oi_positive(row):
        values = [_number(row.get(key)) for key in (
            "open_interest_delta_15m", "open_interest_delta_1h", "open_interest_delta_4h"
        )]
        if any(value is None for value in values):
            return None
        return all(value > 0 for value in values)

    def _age_one(row):
        value = _number(row.get("reversal_event_age_15m_bars"))
        return None if value is None else value == 1

    # These intersections are declared before reading outcomes. Unknown source
    # values are excluded from both sides rather than silently counted as false.
    joint_definitions = {
        "SPOT15_BULLISH_AND_SPOT1H_BULLISH": lambda row: (
            _known_flow(row, "flow_spot_15m") == "BULLISH"
            and _known_flow(row, "flow_spot_1h") == "BULLISH"
        ) if _known_flow(row, "flow_spot_15m") and _known_flow(row, "flow_spot_1h") else None,
        "SPOT15_BULLISH_AND_ALL_3_OI_POSITIVE": lambda row: (
            _known_flow(row, "flow_spot_15m") == "BULLISH" and _all_oi_positive(row)
        ) if _known_flow(row, "flow_spot_15m") and _all_oi_positive(row) is not None else None,
        "SPOT1H_BULLISH_AND_ALL_3_OI_POSITIVE": lambda row: (
            _known_flow(row, "flow_spot_1h") == "BULLISH" and _all_oi_positive(row)
        ) if _known_flow(row, "flow_spot_1h") and _all_oi_positive(row) is not None else None,
        "SPOT15_BULLISH_AND_SPRING_AGE_1": lambda row: (
            _known_flow(row, "flow_spot_15m") == "BULLISH" and _age_one(row)
        ) if _known_flow(row, "flow_spot_15m") and _age_one(row) is not None else None,
        "SPOT15_BEARISH_AND_FUTURES15_BULLISH": lambda row: (
            _known_flow(row, "flow_spot_15m") == "BEARISH"
            and _known_flow(row, "flow_futures_15m") == "BULLISH"
        ) if _known_flow(row, "flow_spot_15m") and _known_flow(row, "flow_futures_15m") else None,
        "SPOT1H_BULLISH_ALL_OI_POSITIVE_AND_SPRING_AGE_1": lambda row: (
            _known_flow(row, "flow_spot_1h") == "BULLISH"
            and _all_oi_positive(row) and _age_one(row)
        ) if (
            _known_flow(row, "flow_spot_1h") and _all_oi_positive(row) is not None
            and _age_one(row) is not None
        ) else None,
    }
    joint_context_signatures = {}
    for label, predicate in joint_definitions.items():
        known_rows = []
        matched_rows = []
        not_matched_rows = []
        for row in rows:
            matched = predicate(row)
            if matched is None:
                continue
            known_rows.append(row)
            (matched_rows if matched else not_matched_rows).append(row)
        joint_context_signatures[label] = {
            "known_case_count": len(known_rows),
            "unknown_case_count": len(rows) - len(known_rows),
            "matched": _cohort_stats(matched_rows),
            "not_matched": _cohort_stats(not_matched_rows),
        }

    # Weekly breakdown tests whether aggregate signatures are concentrated in
    # a single market regime. It remains descriptive and is not an OOS test.
    joint_context_weekly = {}
    for label, predicate in joint_definitions.items():
        weekly_groups = {}
        for row in rows:
            matched = predicate(row)
            if matched is None:
                continue
            week = _candidate_iso_week(row)
            bucket = weekly_groups.setdefault(week, {"matched": [], "not_matched": []})
            bucket["matched" if matched else "not_matched"].append(row)
        joint_context_weekly[label] = {
            week: {
                "known_case_count": len(bucket["matched"]) + len(bucket["not_matched"]),
                "matched": _cohort_stats(bucket["matched"]),
                "not_matched": _cohort_stats(bucket["not_matched"]),
            }
            for week, bucket in sorted(weekly_groups.items())
        }

    return {
        "version": "LONG_REVERSAL_FLOW_STRUCTURE_COHORT_AUDIT_1.2",
        "status": "READY" if rows else "UNAVAILABLE_NO_CANDIDATES",
        "diagnostic_only": True,
        "candidate_count": len(rows),
        "by_feature": by_feature,
        "weekly_by_spot_15m": weekly_by_spot_15m,
        "joint_context_signatures": joint_context_signatures,
        "joint_context_weekly": joint_context_weekly,
        "joint_context_weekly_method": "DESCRIPTIVE_ISO_WEEK_BREAKDOWN_NOT_OUT_OF_SAMPLE_VALIDATION",
        "method": "AS_OF_CANDIDATE_FEATURES_WITH_RETROSPECTIVE_OUTCOME_LABELS",
        "outcome_denominator_policy": (
            "Directional resolved denominator = TP2 + TP1-only + TP1-then-Stop + Stop-before-TP1. "
            "Ambiguous and unresolved cases are reported separately and excluded from rates."
        ),
        "small_sample_policy": "Any cohort with fewer than five cases is explicitly flagged; percentages are descriptive only.",
        "decision_engine_v2_changed": False,
        "entry_stop_tp_authority_changed": False,
        "hard_gate_promoted": False,
        "interpretation": (
            "The 15M Spot/Futures split is descriptive. A bearish Spot 15M lane with bullish Futures 15M "
            "may be a caution context in this sample, but this audit does not establish independent predictive "
            "power or authorize a hard Entry veto. Spot-positive cohorts also contain Stop outcomes."
        ),
        "limitations": [
            "Small retrospective cohort; multiple correlated features are not independent.",
            "Joint signatures are exploratory intersections and are not independently validated predictors.",
            "Replay outcomes are estimated closed-OHLC touch proxies, not verified exchange fills.",
            "Unavailable historical metrics remain unknown and are excluded from joint-signature denominators.",
            "No thresholds or candidate eligibility rules are changed.",
        ],
    }


def build_audit(report):
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    raw_cases = execution.get("cases") or []
    events = report.get("events") or []
    if not isinstance(raw_cases, list) or not isinstance(events, list):
        raise ValueError("Replay cases and events must be lists")

    alerts = [
        event for event in events
        if isinstance(event, dict)
        and _event_type(event) == "REVERSAL_PRE_ALERT"
        and str(event.get("direction") or "").upper() == "LONG"
    ]
    candidates = [
        case for case in raw_cases
        if isinstance(case, dict)
        and str(case.get("side") or "").upper() == "LONG"
        and str(case.get("source") or "").upper() in REVERSAL_SOURCES
        and _candidate_time(case) is not None
    ]

    details = []
    for case in sorted(candidates, key=lambda item: _candidate_time(item)):
        context = case.get("candidate_context") or {}
        candidate_time = _candidate_time(case)
        matched = _episode_for_case(case, alerts)
        local_time = candidate_time.astimezone(LOCAL_TZ)
        row = {
            "setup_id": case.get("setup_id"),
            "source": case.get("source"),
            "side": "LONG",
            "candidate_time_utc": _iso(candidate_time),
            "candidate_time_vietnam": local_time.isoformat(),
            "candidate_local_date": local_time.date().isoformat(),
            "candidate_price": _number(case.get("candidate_price")),
            "entry_min": _number(case.get("entry_min")),
            "entry_max": _number(case.get("entry_max")),
            "estimated_fill_price": _number(case.get("estimated_fill_price")),
            "stop_loss": _number(case.get("stop_loss")),
            "take_profit_1": _number(case.get("take_profit_1")),
            "take_profit_2": _number(case.get("take_profit_2")),
            "outcome": case.get("outcome"),
            "outcome_bucket": _case_outcome_bucket(case.get("outcome")),
            "signal": context.get("signal") or context.get("legacy_signal"),
            "v2_reversal_state": context.get("v2_reversal_state"),
            "reversal_event_type": context.get("reversal_event_type"),
            "reversal_event_reference": _number(context.get("reversal_event_reference")),
            "sweep_extreme": _number(context.get("sweep_extreme")),
            "reversal_event_age_15m_bars": context.get("reversal_event_age_15m_bars"),
            "score": _number(context.get("score")),
            "risk_reward_1": _number(context.get("risk_reward_1")),
            "daily_bias": context.get("daily_bias"),
            "structure_15m": context.get("structure_15m"),
            "structure_1h": context.get("structure_1h"),
            "structure_4h": context.get("structure_4h"),
            "flow_alignment_state": context.get("flow_alignment_state"),
            "flow_spot_15m": context.get("flow_spot_15m"),
            "flow_spot_1h": context.get("flow_spot_1h"),
            "flow_spot_4h": context.get("flow_spot_4h"),
            "flow_futures_15m": context.get("flow_futures_15m"),
            "flow_futures_1h": context.get("flow_futures_1h"),
            "sweep_detected": context.get("sweep_detected"),
            "reclaim_confirmed": context.get("reclaim_confirmed"),
            "directional_rejection_confirmed": context.get("directional_rejection_confirmed"),
            "open_interest_delta_15m": _number(context.get("open_interest_delta_15m")),
            "open_interest_delta_1h": _number(context.get("open_interest_delta_1h")),
            "open_interest_delta_4h": _number(context.get("open_interest_delta_4h")),
            "prior_alert_episode": matched,
            "lead_bucket": _lead_bucket(
                matched.get("lead_from_first_alert_minutes") if matched else None
            ),
            "verified_fill": bool(case.get("verified_fill")),
            "execution_model": case.get("execution_model"),
        }
        details.append(row)

    outcome_counts = {}
    lead_buckets = {}
    for row in details:
        outcome = row["outcome_bucket"]
        outcome_counts[outcome] = outcome_counts.get(outcome, 0) + 1
        bucket = lead_buckets.setdefault(row["lead_bucket"], {
            "case_count": 0, "outcome_counts": {}, "lead_minutes": []
        })
        bucket["case_count"] += 1
        bucket["outcome_counts"][outcome] = bucket["outcome_counts"].get(outcome, 0) + 1
        if row["prior_alert_episode"]:
            bucket["lead_minutes"].append(
                row["prior_alert_episode"]["lead_from_first_alert_minutes"]
            )
    for bucket in lead_buckets.values():
        bucket["median_lead_minutes"] = _median(bucket.pop("lead_minutes"))

    matched_rows = [row for row in details if row["prior_alert_episode"]]
    focus_rows = [row for row in details if row["candidate_local_date"] == FOCUS_LOCAL_DATE]
    flow_structure = build_flow_structure_cohort_audit(details)
    report_version = (report.get("metadata") or {}).get("decision_engine_version")
    versions = {
        "NOT_EMBEDDED_IN_EXECUTION_CASE": len(details)
    } if details else {}

    return {
        "version": SCHEMA,
        "status": "READY" if details else "UNAVAILABLE_NO_LONG_REVERSAL_CASES",
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_tp_logic_changed": False,
        "verified_fill_count": sum(row["verified_fill"] for row in details),
        "method": "MATCH_LONG_REVERSAL_PRE_ALERT_EPISODE_TO_CANDIDATE_BY_LEVEL_AND_AS_OF_TIME",
        "lookahead_policy": (
            "Only REVERSAL_PRE_ALERT events strictly earlier than each candidate timestamp are eligible. "
            "Alerts after the candidate or on its same timestamp are excluded. Outcome labels are attached "
            "only after matching and are used only for retrospective cohort summaries."
        ),
        "matching_policy": {
            "direction": "LONG",
            "alert_event_type": "REVERSAL_PRE_ALERT",
            "reference_level": "candidate_context.reversal_event_reference, falling back to event_level",
            "maximum_lookback_minutes": MAX_ALERT_LOOKBACK_MINUTES,
            "maximum_gap_within_episode_minutes": MAX_EPISODE_GAP_MINUTES,
            "level_tolerance_pct": LEVEL_TOLERANCE_PCT,
            "episode_selection": "Most recent contiguous prior alert episode at the matching level",
        },
        "timezone_for_focus_date": "Asia/Ho_Chi_Minh (UTC+07:00)",
        "focus_local_date": FOCUS_LOCAL_DATE,
        "long_reversal_candidate_count": len(details),
        "matched_prior_alert_candidate_count": len(matched_rows),
        "unmatched_prior_alert_candidate_count": len(details) - len(matched_rows),
        "median_lead_from_first_prior_alert_minutes": _median([
            row["prior_alert_episode"]["lead_from_first_alert_minutes"]
            for row in matched_rows
        ]),
        "median_lead_from_last_prior_alert_minutes": _median([
            row["prior_alert_episode"]["lead_from_last_alert_minutes"]
            for row in matched_rows
        ]),
        "outcome_counts": dict(sorted(outcome_counts.items())),
        "lead_bucket_breakdown": dict(sorted(lead_buckets.items())),
        "flow_structure_cohort_audit": flow_structure,
        "focus_date_case_count": len(focus_rows),
        "focus_date_cases": focus_rows,
        "candidate_cases": details,
        "engine_version_context": {
            "report_metadata_engine_version": report_version,
            "candidate_snapshot_version_counts": versions,
            "note": "Execution case objects do not embed their candidate snapshot engine version; only report metadata is available here. This audit does not infer per-case versions, rerun or alter the decision engine.",
        },
        "interpretation": (
            "This audit measures how early saved LONG reversal alerts appeared before selected LONG reversal "
            "candidates at the same Spring/Reclaim reference level. It does not prove that an earlier alert "
            "was executable, nor that entering at the alert would preserve the candidate's Stop/TP plan. "
            "Small cohorts remain descriptive; no Entry gate or priority is changed."
        ),
        "limitations": [
            "Alert level matching is a retrospective association using a fixed 0.25% tolerance.",
            "An alert is not an Entry and may lack structure, flow, retest or executable RR confirmation.",
            "Candidate outcomes remain closed-OHLC proxies, not verified order fills.",
            "The audit is limited to saved Replay events and does not infer missing alerts.",
        ],
    }


def build_panel(audit):
    def esc(value):
        if value is None:
            return "—"
        if isinstance(value, float):
            return f"{value:,.2f}"
        return html.escape(str(value))

    rows = []
    for row in audit.get("candidate_cases", [])[-40:]:
        alert = row.get("prior_alert_episode") or {}
        rows.append(
            "<tr><td>" + esc(row.get("candidate_time_vietnam")) + "</td>"
            + "<td>" + esc(row.get("signal")) + "</td>"
            + "<td>" + esc(alert.get("lead_from_first_alert_minutes")) + "</td>"
            + "<td>" + esc(alert.get("lead_from_last_alert_minutes")) + "</td>"
            + "<td>" + esc(row.get("candidate_price")) + "</td>"
            + "<td>" + esc(row.get("estimated_fill_price")) + "</td>"
            + "<td>" + esc(row.get("stop_loss")) + "</td>"
            + "<td>" + esc(row.get("take_profit_1")) + "</td>"
            + "<td>" + esc(row.get("take_profit_2")) + "</td>"
            + "<td>" + esc(row.get("outcome_bucket")) + "</td></tr>"
        )
    focus = audit.get("focus_date_cases") or []
    focus_lines = []
    for row in focus:
        alert = row.get("prior_alert_episode") or {}
        focus_lines.append(
            "<li><b>" + esc(row.get("candidate_time_vietnam")) + "</b> · "
            + esc(row.get("signal")) + " · candidate " + esc(row.get("candidate_price"))
            + " · alert lead " + esc(alert.get("lead_from_first_alert_minutes"))
            + " min · outcome " + esc(row.get("outcome_bucket")) + "</li>"
        )
    if not focus_lines:
        focus_lines = ["<li>No LONG reversal execution candidate on the focus date.</li>"]

    flow_audit = audit.get("flow_structure_cohort_audit") or {}
    cohort_rows = []
    feature_labels = {
        "combined_15m_flow": "Combined 15M Spot/Futures",
        "spot_15m_flow": "Spot 15M",
        "futures_15m_flow": "Futures 15M",
        "flow_alignment_state": "Flow alignment",
        "spot_1h_flow": "Spot 1H",
        "higher_tf_structure": "1H × 4H structure",
        "oi_delta_sign_regime": "OI Δ sign pattern",
        "spring_event_age_15m_bars": "Spring event age (15M bars)",
    }
    feature_data = flow_audit.get("by_feature") or {}
    for feature, label in feature_labels.items():
        for bucket, item in (feature_data.get(feature) or {}).items():
            cohort_rows.append(
                "<tr><td>" + esc(label) + "</td><td>" + esc(bucket) + "</td><td>"
                + esc(item.get("case_count")) + "</td><td>" + esc(item.get("TP2"))
                + "</td><td>" + esc(item.get("TP1_ONLY")) + "</td><td>"
                + esc(item.get("TP1_THEN_STOP")) + "</td><td>"
                + esc(item.get("STOP_BEFORE_TP1")) + "</td><td>"
                + esc(item.get("UNRESOLVED")) + "</td><td>"
                + esc(item.get("TP1_RATE_PCT_OF_RESOLVED")) + "%</td><td>"
                + esc(item.get("TP2_RATE_PCT_OF_TP1_REACHED")) + "%</td>"
                + (" · small n" if item.get("small_sample_flag") else "")
                + "</td></tr>"
            )
    weekly_rows = []
    for bucket, item in (flow_audit.get("weekly_by_spot_15m") or {}).items():
        weekly_rows.append(
            "<tr><td>" + esc(bucket) + "</td><td>" + esc(item.get("case_count"))
            + "</td><td>" + esc(item.get("TP2")) + "</td><td>"
            + esc(item.get("TP1_ONLY")) + "</td><td>"
            + esc(item.get("STOP_BEFORE_TP1")) + "</td><td>"
            + esc(item.get("UNRESOLVED")) + "</td></tr>"
        )

    joint_rows = []
    for label, item in (flow_audit.get("joint_context_signatures") or {}).items():
        matched = item.get("matched") or {}
        other = item.get("not_matched") or {}
        joint_rows.append(
            "<tr><td>" + esc(label) + "</td><td>" + esc(item.get("known_case_count"))
            + "</td><td>" + esc(matched.get("case_count")) + "</td><td>"
            + esc(matched.get("TP2")) + "</td><td>" + esc(matched.get("TP1_ONLY"))
            + "</td><td>" + esc(matched.get("TP1_THEN_STOP")) + "</td><td>"
            + esc(matched.get("STOP_BEFORE_TP1")) + "</td><td>"
            + esc(matched.get("UNRESOLVED")) + "</td><td>"
            + esc(matched.get("TP2_RATE_PCT_OF_TP1_REACHED")) + "%</td><td>"
            + esc(other.get("case_count")) + "</td><td>" + esc(other.get("TP2"))
            + "</td><td>" + esc(other.get("STOP_BEFORE_TP1")) + "</td></tr>"
        )

    joint_weekly_rows = []
    for label, weeks in (flow_audit.get("joint_context_weekly") or {}).items():
        for week, item in weeks.items():
            matched = item.get("matched") or {}
            other = item.get("not_matched") or {}
            joint_weekly_rows.append(
                "<tr><td>" + esc(label) + "</td><td>" + esc(week) + "</td><td>"
                + esc(item.get("known_case_count")) + "</td><td>"
                + esc(matched.get("case_count")) + "</td><td>" + esc(matched.get("TP2"))
                + "</td><td>" + esc(matched.get("TP1_ONLY")) + "</td><td>"
                + esc(matched.get("TP1_THEN_STOP")) + "</td><td>"
                + esc(matched.get("STOP_BEFORE_TP1")) + "</td><td>"
                + esc(matched.get("UNRESOLVED")) + "</td><td>"
                + esc(matched.get("TP2_RATE_PCT_OF_TP1_REACHED")) + "%</td><td>"
                + esc(other.get("case_count")) + "</td><td>" + esc(other.get("TP2"))
                + "</td><td>" + esc(other.get("STOP_BEFORE_TP1")) + "</td></tr>"
            )

    return "".join([
        PANEL_START,
        '<section class="panel" id="reversalPreEntryTimingPanel">',
        "<h2>LONG Reversal Alert → Candidate Timing · Diagnostic Only</h2>",
        "<p>Focus date: <b>" + esc(audit.get("focus_local_date")) + "</b> local time · "
        "LONG reversal candidates: <b>" + esc(audit.get("long_reversal_candidate_count")) + "</b> · "
        "matched prior alert episodes: <b>" + esc(audit.get("matched_prior_alert_candidate_count")) + "</b> · "
        "median lead: <b>" + esc(audit.get("median_lead_from_first_prior_alert_minutes")) + " min</b>.</p>",
        "<h3>Focus date cases · Asia/Ho_Chi_Minh</h3><ul>",
        "".join(focus_lines),
        "</ul>",
        '<div class="tablewrap"><table><thead><tr><th>Candidate time (VN)</th><th>Signal</th>'
        "<th>First alert lead (min)</th><th>Last alert lead (min)</th><th>Candidate</th>"
        "<th>Estimated fill</th><th>Stop</th><th>TP1</th><th>TP2</th><th>Outcome</th>"
        "</tr></thead><tbody>",
        "".join(rows),
        "</tbody></table></div>",
        "<h3>Flow × Structure outcome cohorts · " + esc(flow_audit.get("candidate_count")) + " LONG reversal cases</h3>",
        "<p>Features are measured from the saved candidate-time snapshot. Outcomes are attached only for retrospective comparison. Rates exclude ambiguous and unresolved cases; small cohorts are flagged.</p>",
        '<div class="tablewrap"><table><thead><tr><th>As-of feature</th><th>Bucket</th><th>Cases</th><th>TP2</th><th>TP1 only</th><th>TP1 then Stop</th><th>Stop before TP1</th><th>Unresolved</th><th>TP1 % resolved</th><th>TP2 % of TP1</th></tr></thead><tbody>',
        "".join(cohort_rows),
        "</tbody></table></div>",
        "<h4>Weekly Spot 15M stability check</h4>",
        '<div class="tablewrap"><table><thead><tr><th>ISO week | Spot 15M</th><th>Cases</th><th>TP2</th><th>TP1 only</th><th>Stop</th><th>Unresolved</th></tr></thead><tbody>',
        "".join(weekly_rows),
        "</tbody></table></div>",
        "<h4>Joint candidate-time signatures · diagnostic only</h4>",
        "<p>Each signature is evaluated only when every required as-of feature is known. Matched and non-matched cohorts are compared; unknown rows are excluded. Percentages are descriptive and small groups are not trade rules.</p>",
        '<div class="tablewrap"><table><thead><tr><th>Predeclared joint signature</th><th>Known</th><th>Matched</th><th>TP2</th><th>TP1 only</th><th>TP1 then Stop</th><th>Stop before TP1</th><th>Unresolved</th><th>TP2 % of TP1</th><th>Not matched</th><th>Other TP2</th><th>Other Stop</th></tr></thead><tbody>',
        "".join(joint_rows),
        "</tbody></table></div>",
        "<h4>Joint signatures by ISO week · stability diagnostic</h4>",
        "<p>Descriptive time-slice comparison only; weeks with few candidates are not independent validation folds.</p>",
        '<div class="tablewrap"><table><thead><tr><th>Signature</th><th>ISO week</th><th>Known</th><th>Matched</th><th>TP2</th><th>TP1 only</th><th>TP1 then Stop</th><th>Stop before TP1</th><th>Unresolved</th><th>Matched TP2 % of TP1</th><th>Not matched</th><th>Other TP2</th><th>Other Stop</th></tr></thead><tbody>',
        "".join(joint_weekly_rows),
        "</tbody></table></div>",
        "<p><b>Research conclusion:</b> " + esc(flow_audit.get("interpretation")) + "</p>",
        "<p><b>No-lookahead rule:</b> only same-level LONG alerts strictly before the candidate are matched; "
        "same-bar and future alerts are excluded. The alert is not treated as an Entry. "
        "No Decision Engine V2 gates, priority, Entry, Stop or TP settings are changed.</p>",
        "<p>" + esc(audit.get("interpretation")) + "</p>",
        "</section>",
        PANEL_END,
    ])


def _write_panel(path, audit):
    if not path.exists():
        return
    content = path.read_text(encoding="utf-8-sig")
    panel = build_panel(audit)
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


def run_self_test():
    report = {
        "metadata": {"decision_engine_version": "2.0.2"},
        "events": [
            {"type": "REVERSAL_PRE_ALERT", "direction": "LONG",
             "time_utc": "2026-12-16T16:14:59.999+00:00", "price": 42780.1,
             "details": "Level 42638.9 · score 65 · PRE-REVERSAL ALERT LONG", "state": "PRE_REVERSAL_ALERT"},
            {"type": "REVERSAL_PRE_ALERT", "direction": "LONG",
             "time_utc": "2026-12-16T16:29:59.999+00:00", "price": 42676.1,
             "details": "Level 42,638.9 · score 50 · OBSERVATION ZONE", "state": "OBSERVATION_ZONE"},
            # Must not be used because it is on the same timestamp as the candidate.
            {"type": "REVERSAL_PRE_ALERT", "direction": "LONG",
             "time_utc": "2026-12-16T16:59:59.999+00:00", "price": 42865.1,
             "details": "Level 42638.9 · score 42 · OBSERVATION ZONE", "state": "OBSERVATION_ZONE"},
            # Must not be used because it is after the candidate.
            {"type": "REVERSAL_PRE_ALERT", "direction": "LONG",
             "time_utc": "2026-12-16T17:14:59.999+00:00", "price": 42971.5,
             "details": "Level 42638.9 · score 35 · OBSERVATION ZONE", "state": "OBSERVATION_ZONE"},
        ],
        "summary": {"entry_decision_ohlc_execution_audit": {"cases": [
            {
                "setup_id": "REVERSAL:LONG:1", "source": "REVERSAL_EARLY", "side": "LONG",
                "candidate_time_utc": "2026-12-16T16:59:59.999+00:00",
                "candidate_price": 42865.1, "entry_min": 42826.93, "entry_max": 42903.27,
                "estimated_fill_price": 42903.27, "stop_loss": 42464.75,
                "take_profit_1": 44431, "take_profit_2": 44831.35,
                "outcome": "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
                "candidate_context": {
                    "reversal_event_reference": 42638.9, "event_level": 42638.9,
                    "signal": "BULLISH_SUPPORT_REJECTION", "score": 60,
                },
            }
        ]}},
    }
    audit = build_audit(report)
    assert audit["long_reversal_candidate_count"] == 1
    assert audit["matched_prior_alert_candidate_count"] == 1
    case = audit["candidate_cases"][0]
    assert case["candidate_local_date"] == FOCUS_LOCAL_DATE
    assert case["prior_alert_episode"]["episode_alert_count"] == 2
    assert case["prior_alert_episode"]["lead_from_first_alert_minutes"] == 45.0
    assert case["prior_alert_episode"]["lead_from_last_alert_minutes"] == 30.0
    assert case["outcome_bucket"] == "TP1_ONLY"
    assert audit["focus_date_case_count"] == 1
    assert case["prior_alert_episode"]["episode_level"] == 42638.9
    assert "No-lookahead rule" in build_panel(audit)

    sample_cohorts = [
        {
            "flow_spot_15m": "BEARISH", "flow_futures_15m": "BULLISH",
            "flow_alignment_state": "OPPOSITION_MAJORITY",
            "flow_spot_1h": "BEARISH", "structure_1h": "BEARISH_LH_LL",
            "structure_4h": "RANGE_OR_MIXED", "daily_bias": "BEARISH",
            "reversal_event_age_15m_bars": 1, "outcome_bucket": "STOP_BEFORE_TP1",
            "candidate_local_date": "2026-12-16",
            "open_interest_delta_15m": 1, "open_interest_delta_1h": 1,
            "open_interest_delta_4h": -1,
        },
        {
            "flow_spot_15m": "BULLISH", "flow_futures_15m": "BULLISH",
            "flow_alignment_state": "SUPPORT_MAJORITY",
            "flow_spot_1h": "BULLISH", "structure_1h": "BULLISH_HH_HL",
            "structure_4h": "BULLISH_HH_HL", "daily_bias": "MIXED",
            "reversal_event_age_15m_bars": 1, "outcome_bucket": "TP2",
            "candidate_local_date": "2026-12-17",
            "open_interest_delta_15m": 1, "open_interest_delta_1h": 1,
            "open_interest_delta_4h": 1,
        },
        {
            "flow_spot_15m": "BULLISH", "flow_futures_15m": "BULLISH",
            "flow_alignment_state": "SUPPORT_MAJORITY",
            "flow_spot_1h": "BEARISH", "structure_1h": "BEARISH_LH_LL",
            "structure_4h": "BEARISH_LH_LL", "daily_bias": "BEARISH",
            "reversal_event_age_15m_bars": 1, "outcome_bucket": "TP1_ONLY",
            "candidate_local_date": "2026-12-16",
            "open_interest_delta_15m": 1, "open_interest_delta_1h": 1,
            "open_interest_delta_4h": -1,
        },
    ]
    cohorts = build_flow_structure_cohort_audit(sample_cohorts)
    combo = cohorts["by_feature"]["combined_15m_flow"]
    assert combo["FUTURES_ONLY_BULLISH"]["STOP_BEFORE_TP1"] == 1
    assert combo["BOTH_15M_BULLISH"]["TP1_REACHED"] == 2
    assert combo["BOTH_15M_BULLISH"]["TP2"] == 1
    assert cohorts["hard_gate_promoted"] is False
    weekly_signature = cohorts["joint_context_weekly"]["SPOT15_BULLISH_AND_ALL_3_OI_POSITIVE"]
    assert weekly_signature["2026-W51"]["matched"]["case_count"] == 1
    assert weekly_signature["2026-W51"]["matched"]["TP2"] == 1
    assert weekly_signature["2026-W51"]["not_matched"]["case_count"] == 2
    assert cohorts["joint_context_weekly_method"] == "DESCRIPTIVE_ISO_WEEK_BREAKDOWN_NOT_OUT_OF_SAMPLE_VALIDATION"
    assert "Joint signatures by ISO week" in build_panel({
        "flow_structure_cohort_audit": cohorts,
    })


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        run_self_test()
        print("LONG reversal pre-entry timing audit self-test: PASS")
        return

    report = json.loads(REPORT_JSON.read_text(encoding="utf-8-sig"))
    audit = build_audit(report)
    report.setdefault("summary", {})["reversal_pre_entry_timing_audit"] = audit
    report.setdefault("research_audits", {})["reversal_pre_entry_timing_audit"] = audit
    flow_cohort = audit.get("flow_structure_cohort_audit") or {}
    report.setdefault("summary", {})["long_reversal_flow_structure_cohort_audit"] = flow_cohort
    report.setdefault("research_audits", {})["long_reversal_flow_structure_cohort_audit"] = flow_cohort
    derived = report.setdefault("metadata", {}).setdefault("derived_replay_audits", {})
    derived["long_reversal_flow_structure_cohort_audit"] = {
        "version": flow_cohort.get("version"),
        "method": "DERIVED_FROM_SAVED_LONG_REVERSAL_CANDIDATE_SNAPSHOTS_AND_OUTCOMES",
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_tp_authority_changed": False,
        "hard_gate_promoted": False,
        "status": flow_cohort.get("status"),
        "candidate_count": flow_cohort.get("candidate_count"),
    }
    derived["reversal_pre_entry_timing_audit"] = {
        "version": SCHEMA,
        "method": "DERIVED_FROM_SAVED_PRE_CANDIDATE_ALERT_EVENTS_AND_EXECUTION_CASES",
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_tp_logic_changed": False,
        "status": audit["status"],
        "candidate_count": audit["long_reversal_candidate_count"],
        "matched_prior_alert_candidate_count": audit["matched_prior_alert_candidate_count"],
        "focus_date": FOCUS_LOCAL_DATE,
        "focus_date_case_count": audit["focus_date_case_count"],
    }
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_panel(REPORT_HTML, audit)
    print(
        "LONG reversal pre-entry timing audit: "
        + f"{audit['long_reversal_candidate_count']} candidates, "
        + f"{audit['matched_prior_alert_candidate_count']} matched prior-alert episodes, "
        + f"{audit['focus_date_case_count']} focus-date cases."
    )


if __name__ == "__main__":
    main()
