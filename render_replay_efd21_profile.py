#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Enrich the saved Replay JSON with diagnostic-only Replay audits.

This job does not rerun HistoricalReplayEngine. It derives diagnostics from the
persisted JSON/CSV snapshot and publishes JSON only. Entry/Stop authority,
original Replay timestamps and original source fingerprints stay intact.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from xml.etree import ElementTree as ET
from datetime import datetime, timezone
from html import escape
from pathlib import Path

import binance_market_collector as MARKET_COLLECTOR

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "binance 1.0.py"
REPORT_JSON = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.json"
REPORT_CSV = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.csv"
TP_SUCCESS_SVG = ROOT / "binance_replay_reports" / "BTCUSDT_TP_SUCCESS_ONLY_CHART.svg"
TP_SUCCESS_PNG = ROOT / "binance_replay_reports" / "BTCUSDT_TP_SUCCESS_ONLY_CHART.png"
TP_SUCCESS_CHART_SCHEMA = "TP_SUCCESS_ONLY_STATIC_CHART_1.0"
DATABASE_MANIFEST = ROOT / "database" / "manifest.json"

EFD_PANEL_START = '<div class="panel"><h2>Stop-touch candle profile · EFD 2.1</h2>'
EFD_PANEL_END = '<div class="panel"><h2>Post-Entry path audit</h2>'
CHART_SCOPE_PANEL_START = '<div class="panel"><h2>Replay candle scope audit</h2>'
CHART_SCOPE_PANEL_END = '<div class="toolbar">'
INTERACTION_PANEL_START = '<div class="panel"><h2>Stop recovery interaction · 1H structure × wick × side</h2>'
INTERACTION_PANEL_END = EFD_PANEL_START
SUMMARY_MARKER = ' $("summary").textContent='
CHART_DATA_MARKER = "const D="
EFD_INIT_MARKER = ", EFD="
CHART_INIT_END_MARKER = ", $=id=>document.getElementById(id)"
EVENT_COLORS_MARKER = "const eventColors="
EFD_RENDER_MARKER = "function efdNum(value"
INTERACTION_JS_START = "const structureWickAudit=D.stop_recovery_structure_wick_audit||{};"
INTERACTION_JS_END = "const comparisonAudit=(D.post_stop_recovery_audit||{}).comparative_cohort_audit||{};"
EFD_SCHEMA = "EFD_2.1_FOUR_INDEPENDENT_AXES_STOP_TOUCH_PROFILE"
INTERACTION_SCHEMA = "STOP_RECOVERY_STRUCTURE_WICK_INTERACTION_1.0"
SOURCE_STRUCTURE_SCHEMA = "STOP_RECOVERY_SOURCE_SIDE_1H_STATE_1.0"
COLLECTOR_FRESHNESS_SCHEMA = "BINANCE_COLLECTOR_FRESHNESS_AUDIT_1.0"
COLLECTOR_PANEL_START = '<div class="panel" id="collectorFreshnessPanel"><h2>Binance market-data collector health · BINANCE_COLLECTOR_FRESHNESS_AUDIT_1.0</h2>'
COLLECTOR_PANEL_END = "<!-- END BINANCE COLLECTOR HEALTH -->"
DATABASE_MANIFEST_FRESHNESS_SCHEMA = "BINANCE_DATABASE_MANIFEST_FRESHNESS_AUDIT_1.0"
DATABASE_MANIFEST_PANEL_START = '<div class="panel" id="databaseManifestFreshnessPanel"><h2>Database sync vs Replay snapshot · BINANCE_DATABASE_MANIFEST_FRESHNESS_AUDIT_1.0</h2>'
DATABASE_MANIFEST_PANEL_END = "<!-- END DATABASE MANIFEST FRESHNESS -->"
SOURCE_FINGERPRINT_SCHEMA = "REPLAY_SOURCE_FINGERPRINT_AUDIT_1.0"
SOURCE_FINGERPRINT_PANEL_START = '<div class="panel" id="replaySourceFingerprintAuditPanel"><h2>Replay source fingerprint audit · REPLAY_SOURCE_FINGERPRINT_AUDIT_1.0</h2>'
SOURCE_FINGERPRINT_PANEL_END = "<!-- END REPLAY SOURCE FINGERPRINT AUDIT -->"
REPLAY_ACCOUNTING_SCHEMA = "REPLAY_ACCOUNTING_AUDIT_1.0"
REPLAY_ACCOUNTING_PANEL_START = '<div class="panel" id="replayAccountingAuditPanel"><h2>Replay accounting audit · REPLAY_ACCOUNTING_AUDIT_1.0</h2>'
REPLAY_ACCOUNTING_PANEL_END = "<!-- END REPLAY ACCOUNTING AUDIT -->"
REPLAY_INPUT_COVERAGE_SCHEMA = "REPLAY_REQUIRED_INPUT_COVERAGE_AUDIT_1.0"
TP1_CONTINUATION_SCHEMA = "TP1_CONTINUATION_OHLC_AUDIT_1.0"
ENTRY_TP_SIGNATURE_SCHEMA = "ENTRY_TP_OUTCOME_SIGNATURE_AUDIT_1.1"
ENTRY_TP_SIGNATURE_PANEL_START = '<div class="panel" id="entryTpOutcomeSignaturePanel"><h2>Entry-time TP outcome signatures · ENTRY_TP_OUTCOME_SIGNATURE_AUDIT_1.1</h2>'
ENTRY_TP_SIGNATURE_PANEL_END = "<!-- END ENTRY-TIME TP OUTCOME SIGNATURE AUDIT -->"
TP1_CONTINUATION_PANEL_START = '<div class="panel" id="tp1ContinuationAuditPanel"><h2>TP1 continuation audit · TP1_CONTINUATION_OHLC_AUDIT_1.0</h2>'
TP1_CONTINUATION_PANEL_END = "<!-- END TP1 CONTINUATION AUDIT -->"

# These inputs mirror HistoricalReplayProvider.fetch_all and
# HistoricalReplayProvider._fetch_historical_context in "binance 1.0.py".
# Criticality describes their Replay role; it does not make optional inputs
# hard gates for the V2 Decision Engine.
REPLAY_REQUIRED_INPUT_SPECS = (
    {"input": "FUTURES:15m", "dataset": "BINANCE_USDM_FUTURES:15m", "kind": "OHLCV", "role": "CORE_STRUCTURE"},
    {"input": "FUTURES:1h", "dataset": "BINANCE_USDM_FUTURES:1h", "kind": "OHLCV", "role": "CORE_STRUCTURE"},
    {"input": "FUTURES:4h", "dataset": "BINANCE_USDM_FUTURES:4h", "kind": "OHLCV", "role": "CORE_STRUCTURE"},
    {"input": "FUTURES:1d", "dataset": "BINANCE_USDM_FUTURES:1d", "kind": "OHLCV", "role": "DAILY_CONTEXT"},
    {"input": "SPOT:5m", "dataset": "BINANCE_SPOT:5m", "kind": "OHLCV", "role": "FLOW_CONTEXT"},
    {"input": "FUTURES:5m", "dataset": "BINANCE_USDM_FUTURES:5m", "kind": "OHLCV", "role": "FLOW_CONTEXT"},
    {"input": "FUTURES:1m", "dataset": "BINANCE_USDM_FUTURES:1m", "kind": "OHLCV", "role": "CONDITIONAL_EXECUTION", "max_range_days": 45},
    {"input": "historical_open_interest", "dataset": "open_interest", "kind": "METRIC", "role": "OPTIONAL_METRIC_CONTEXT"},
    {"input": "historical_funding", "dataset": "funding_rate", "kind": "METRIC", "role": "OPTIONAL_METRIC_CONTEXT"},
    {"input": "historical_top_trader_positioning.positions", "dataset": "top_trader_positions", "kind": "METRIC", "role": "OPTIONAL_METRIC_CONTEXT"},
    {"input": "historical_top_trader_positioning.accounts", "dataset": "top_trader_accounts", "kind": "METRIC", "role": "OPTIONAL_METRIC_CONTEXT"},
)


def _extract_between(text: str, start_marker: str, end_marker: str) -> str:
    start = text.find(start_marker)
    if start < 0:
        raise ValueError(f"Missing source template marker: {start_marker}")
    end = text.find(end_marker, start + len(start_marker))
    if end < 0:
        raise ValueError(f"Missing source template end marker: {end_marker}")
    return text[start:end]


def _wilson_95(successes: int, total: int):
    if total <= 0:
        return None
    z = 1.96
    p = successes / total
    denominator = 1.0 + z * z / total
    center = (p + z * z / (2.0 * total)) / denominator
    margin = (
        z * ((p * (1.0 - p) / total) + (z * z / (4.0 * total * total))) ** 0.5
        / denominator
    )
    return [
        round(max(0.0, center - margin) * 100.0, 2),
        round(min(1.0, center + margin) * 100.0, 2),
    ]


def _sample_tier(total: int) -> str:
    return (
        "VERY_SMALL" if total < 5
        else "SMALL" if total < 20
        else "MODERATE" if total < 50
        else "LARGE"
    )


def build_efd_profile(report: dict) -> dict:
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    failure = execution.get("entry_failure_diagnosis") or {}
    if failure.get("axes_schema_version") != EFD_SCHEMA:
        raise ValueError("Replay JSON does not contain the EFD 2.1 Stop-touch profile.")
    profile = {
        "status": failure.get("status", "UNAVAILABLE"),
        "axes_schema_version": failure.get("axes_schema_version"),
        "stop_case_count": failure.get("stop_case_count", 0),
        "diagnosed_case_count": failure.get("diagnosed_case_count", 0),
        "insufficient_evidence_count": failure.get("insufficient_evidence_count", 0),
        "stop_touch_candle_behavior": failure.get("stop_touch_candle_behavior") or {},
        "by_source": failure.get("by_source") or {},
        "by_side": failure.get("by_side") or {},
    }
    behavior = profile["stop_touch_candle_behavior"]
    observations = int(behavior.get("stop_touch_candle_observation_count") or 0)
    if observations != int(profile["stop_case_count"] or 0):
        raise ValueError(
            "EFD observation count does not reconcile with Stop case count: "
            f"{observations} vs {profile['stop_case_count']}"
        )
    return profile


def build_structure_wick_audit(failure: dict) -> dict:
    """Recalculate the joint audit from saved as-of-Stop case observations."""
    cases = failure.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("EFD Stop cases must be a list.")

    def wick_bucket(record: dict) -> str:
        try:
            value = float(record.get("stop_wick_penetration_r"))
        except (TypeError, ValueError, OverflowError):
            return "UNKNOWN"
        if value != value or value < 0 or value in (float("inf"), float("-inf")):
            return "UNKNOWN"
        if value <= 0:
            return "NO_WICK_BEYOND_STOP"
        if value <= 0.10:
            return "0_TO_0_10R"
        if value <= 0.25:
            return "0_10_TO_0_25R"
        if value <= 0.50:
            return "0_25_TO_0_50R"
        return "0_50R_OR_MORE"

    def reclaim_status(record: dict) -> str:
        value = record.get("stop_close_reclaimed_level")
        if value is True:
            return "CLOSE_RECLAIMED"
        if value is False:
            return "CLOSE_NOT_RECLAIMED"
        return "CLOSE_RECLAIM_UNKNOWN"

    def structure_state(record: dict):
        frame = ((record.get("stop_structure_context") or {}).get("1h") or {})
        if frame.get("status") != "READY":
            return None
        return str(frame.get("structure_state") or "UNKNOWN").strip().upper() or "UNKNOWN"

    def summarize_group(items: list[dict]) -> dict:
        recovered = sum(1 for item in items if item.get("post_stop_tp1_reached") is True)
        complete_no_tp1 = sum(1 for item in items if item.get("post_stop_tp1_reached") is False)
        unknown = sum(1 for item in items if item.get("post_stop_tp1_reached") is None)
        denominator = recovered + complete_no_tp1
        reclaim_yes = sum(1 for item in items if item.get("stop_close_reclaimed_level") is True)
        reclaim_no = sum(1 for item in items if item.get("stop_close_reclaimed_level") is False)
        return {
            "case_count": len(items),
            "close_reclaimed_count": reclaim_yes,
            "close_not_reclaimed_count": reclaim_no,
            "close_reclaim_unknown_count": len(items) - reclaim_yes - reclaim_no,
            "tp1_reached_after_stop_count": recovered,
            "tp1_not_reached_complete_horizon_count": complete_no_tp1,
            "unknown_or_incomplete_outcome_count": unknown,
            "eligible_recovery_comparison_count": denominator,
            "recovery_rate_pct": round(100.0 * recovered / denominator, 2) if denominator else None,
            "recovery_rate_wilson_95_ci_pct": _wilson_95(recovered, denominator),
            "sample_size_tier": _sample_tier(denominator),
            "small_sample_flag": denominator < 20,
        }

    def aggregate(items: list[dict], key_fn) -> dict:
        groups = {}
        for item in items:
            key = str(key_fn(item) or "UNKNOWN").strip().upper() or "UNKNOWN"
            groups.setdefault(key, []).append(item)
        return {key: summarize_group(group) for key, group in sorted(groups.items())}

    ready_1h = []
    not_ready_1h = 0
    unknown_wick = 0
    joint_groups = {}
    for item in cases:
        state = structure_state(item)
        bucket = wick_bucket(item)
        side = str(item.get("side") or "UNKNOWN").strip().upper() or "UNKNOWN"
        reclaim = reclaim_status(item)
        if state is None:
            not_ready_1h += 1
        if bucket == "UNKNOWN":
            unknown_wick += 1
        if state is None or bucket == "UNKNOWN":
            continue
        ready_1h.append(item)
        key = "|".join((state, bucket, side, reclaim))
        joint_groups.setdefault(key, []).append(item)

    reclaim_groups = {
        "CLOSE_RECLAIMED": [x for x in cases if reclaim_status(x) == "CLOSE_RECLAIMED"],
        "CLOSE_NOT_RECLAIMED": [x for x in cases if reclaim_status(x) == "CLOSE_NOT_RECLAIMED"],
        "CLOSE_RECLAIM_UNKNOWN": [x for x in cases if reclaim_status(x) == "CLOSE_RECLAIM_UNKNOWN"],
    }
    horizon = int((failure.get("post_stop_recovery_audit") or {}).get("post_stop_horizon_minutes") or 480)
    audit = {
        "version": INTERACTION_SCHEMA,
        "status": "READY" if joint_groups else "INSUFFICIENT_READY_STOP_CONTEXT",
        "diagnostic_only": True,
        "stop_case_count": len(cases),
        "joint_interaction_case_count": len(ready_1h),
        "excluded_1h_context_not_ready_count": not_ready_1h,
        "excluded_wick_penetration_unknown_count": unknown_wick,
        "post_stop_horizon_minutes": horizon,
        "outcome_denominator_policy": (
            "All STOP_BEFORE_TP1 cases are counted in descriptive case and close-reclaim counts. "
            "Recovery rate uses only post_stop_tp1_reached=true or false, where false requires a "
            "complete contiguous post-Stop horizon. UNKNOWN_OR_INCOMPLETE outcomes are reported "
            "separately and excluded from recovery-rate denominators. The joint interaction includes "
            "only cases with READY 1H structure_state available strictly as-of Stop and a known "
            "non-negative Stop wick penetration in planned-risk units. 1H structure and wick are "
            "as-of-Stop descriptors; post-Stop TP1 is the retrospective outcome. This audit is "
            "diagnostic only and cannot alter V2 Entry/Stop authority."
        ),
        "by_reclaim_status": {key: summarize_group(group) for key, group in reclaim_groups.items()},
        "by_side": aggregate(cases, lambda item: item.get("side")),
        "by_wick_bucket": aggregate(cases, wick_bucket),
        "by_1h_structure_state": aggregate(
            [x for x in cases if structure_state(x) is not None],
            lambda item: structure_state(item),
        ),
        "joint_1h_state_wick_side_reclaim": {
            key: summarize_group(group) for key, group in sorted(joint_groups.items())
        },
        "source_side_1h_state_audit": {
            "version": SOURCE_STRUCTURE_SCHEMA,
            "status": (
                "READY" if any(structure_state(item) is not None for item in cases)
                else "INSUFFICIENT_READY_1H_CONTEXT"
            ),
            "diagnostic_only": True,
            "stop_case_count": len(cases),
            "ready_1h_context_case_count": sum(
                1 for item in cases if structure_state(item) is not None
            ),
            "excluded_1h_context_not_ready_count": not_ready_1h,
            "by_source": aggregate(cases, lambda item: item.get("source")),
            "by_source_side": aggregate(
                cases, lambda item: str(item.get("source") or "UNKNOWN") + "|"
                + str(item.get("side") or "UNKNOWN")
            ),
            "by_source_side_1h_state": aggregate(
                [item for item in cases if structure_state(item) is not None],
                lambda item: "|".join((
                    str(item.get("source") or "UNKNOWN").strip().upper() or "UNKNOWN",
                    str(item.get("side") or "UNKNOWN").strip().upper() or "UNKNOWN",
                    structure_state(item),
                )),
            ),
            "by_side_1h_state": aggregate(
                [item for item in cases if structure_state(item) is not None],
                lambda item: "|".join((
                    str(item.get("side") or "UNKNOWN").strip().upper() or "UNKNOWN",
                    structure_state(item),
                )),
            ),
            "outcome_denominator_policy": (
                "Source and source×side summaries include every STOP_BEFORE_TP1 case. "
                "The source×side×1H-state table includes only cases whose 1H structure "
                "context is READY strictly as-of Stop. All three groupings retain unknown "
                "or incomplete post-Stop outcomes as a separate count; recovery rates use "
                "only post_stop_tp1_reached=true or false, where false requires a complete "
                "contiguous post-Stop horizon. Missing 1H context is excluded only from "
                "the 1H-state grouping, never relabelled as a structure state. This audit "
                "is diagnostic only and cannot alter V2 Entry/Stop authority."
            ),
            "sample_size_note": (
                "Groups are descriptive and unadjusted. Wilson 95% intervals and sample "
                "tiers show uncertainty; no source/side/1H-state cell is a validated rule."
            ),
        },
        "sample_size_note": (
            "Every joint cell is reported, including VERY_SMALL and SMALL samples. "
            "Wilson 95% intervals describe uncertainty; no cell is a validated predictive rule."
        ),
    }
    if len(cases) != int(failure.get("stop_case_count") or 0):
        raise ValueError(
            "Saved EFD Stop case count does not reconcile: "
            f"{len(cases)} vs {failure.get('stop_case_count')}"
        )
    if sum(x["case_count"] for x in audit["by_reclaim_status"].values()) != len(cases):
        raise ValueError("Stop close-reclaim groups do not reconcile to all Stop cases.")
    if sum(x["case_count"] for x in audit["joint_1h_state_wick_side_reclaim"].values()) != len(ready_1h):
        raise ValueError("Joint 1H structure/wick/side groups do not reconcile.")
    return audit


def _chart_data_from_html(html: str) -> dict:
    start = html.find(CHART_DATA_MARKER)
    if start < 0:
        raise ValueError("Replay HTML chart data initializer was not found.")
    start += len(CHART_DATA_MARKER)
    end = html.find(EFD_INIT_MARKER, start)
    if end < 0:
        raise ValueError("Replay HTML EFD initializer boundary was not found.")
    value = json.loads(html[start:end])
    if not isinstance(value, dict):
        raise ValueError("Replay HTML chart data is not a JSON object.")
    return value


def _timestamp_ms(value: str):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


def build_collector_freshness_audit(
    report: dict, now_ms: int | None = None, manifest: dict | None = None,
) -> dict:
    """Prefer a newer manifest collector record over the older Replay inventory snapshot."""
    metadata = report.get("metadata") or {}
    database = metadata.get("market_database") or {}
    inventory = database.get("inventory") or {}
    latest = inventory.get("latest_collector_run")
    record_source = "REPLAY_DATABASE_SNAPSHOT" if isinstance(latest, dict) else "MISSING"
    manifest_latest = manifest.get("latest_collector_run") if isinstance(manifest, dict) else None
    if isinstance(manifest_latest, dict):
        try:
            manifest_time = int(manifest_latest.get("captured_at_ms") or 0)
            snapshot_time = int(latest.get("captured_at_ms") or 0) if isinstance(latest, dict) else 0
        except (TypeError, ValueError, OverflowError):
            manifest_time = snapshot_time = 0
        if manifest_time > 0 and manifest_time >= snapshot_time:
            latest = manifest_latest
            record_source = "DATABASE_MANIFEST"
    now_ms = int(
        now_ms if now_ms is not None
        else datetime.now(timezone.utc).timestamp() * 1000
    )
    as_of = datetime.fromtimestamp(now_ms / 1000, timezone.utc).isoformat()
    if not isinstance(latest, dict):
        return {
            "version": COLLECTOR_FRESHNESS_SCHEMA,
            "status": "MISSING",
            "freshness_status": "MISSING",
            "collector_status": None,
            "captured_at_utc": None,
            "age_minutes": None,
            "stale_after_minutes": 90,
            "failed_dataset_count": 0,
            "failed_datasets": [],
            "dataset_results_recorded": False,
            "dataset_results": [],
            "inserted_row_count": 0,
            "inserted_datasets": [],
            "restored_months": [],
            "failure_class_counts": {},
            "failure_pattern_counts": {},
            "action_run_id": None,
            "collector_capture_run_id": None,
            "collector_record_source": record_source,
            "runtime": {},
            "as_of_utc": as_of,
            "diagnostic_only": True,
            "replay_engine_rerun": False,
            "scope_note": "No persisted collector run is available. ANALYZE_SUCCESS snapshots are not collector runs and are not used as substitutes.",
        }

    details = latest.get("details") if isinstance(latest.get("details"), dict) else {}
    runtime = details.get("runtime") if isinstance(details.get("runtime"), dict) else {}
    diagnostics = details.get("failure_diagnostics") if isinstance(details.get("failure_diagnostics"), dict) else {}
    try:
        captured_ms = int(latest.get("captured_at_ms"))
        if captured_ms <= 0:
            raise ValueError("non-positive captured_at_ms")
        captured_at = datetime.fromtimestamp(captured_ms / 1000, timezone.utc).isoformat()
        age_ms = now_ms - captured_ms
        if age_ms < 0:
            age_minutes = None
            freshness_status = "FUTURE_TIMESTAMP"
        else:
            age_minutes = round(age_ms / 60000.0, 1)
            freshness_status = "FRESH" if age_minutes <= 90 else "STALE"
    except (TypeError, ValueError, OverflowError, OSError):
        captured_at = None
        age_minutes = None
        freshness_status = "INVALID_TIMESTAMP"

    collector_status = str(latest.get("status") or "UNKNOWN").strip().upper()
    if freshness_status in {"FUTURE_TIMESTAMP", "INVALID_TIMESTAMP"}:
        status = freshness_status
    elif collector_status == "COLLECTOR_PARTIAL":
        status = "PARTIAL" if freshness_status == "FRESH" else "STALE_PARTIAL"
    elif collector_status == "COLLECTOR_SUCCESS":
        status = "FRESH_SUCCESS" if freshness_status == "FRESH" else "STALE_SUCCESS"
    else:
        status = "UNKNOWN_COLLECTOR_STATUS"

    failed_datasets = details.get("failed_datasets") or []
    if not isinstance(failed_datasets, list):
        failed_datasets = []
    # Manifest summaries use dataset_results + dataset_results_recorded.
    # Replay's embedded SQLite inventory stores capture_runs.details verbatim,
    # where the Collector's per-dataset list is named "results".
    raw_dataset_results = details.get("dataset_results")
    dataset_results_recorded = (
        details.get("dataset_results_recorded") is True
        and isinstance(raw_dataset_results, list)
    )
    if not dataset_results_recorded and isinstance(details.get("results"), list):
        raw_dataset_results = details.get("results")
        dataset_results_recorded = True
    dataset_results = []
    if dataset_results_recorded:
        for item in raw_dataset_results:
            if not isinstance(item, dict) or not str(item.get("dataset") or "").strip():
                continue
            safe_item = {
                "dataset": str(item.get("dataset")).strip(),
                "status": str(item.get("status") or "UNKNOWN").strip().upper(),
            }
            try:
                inserted = int(item.get("inserted") or 0)
            except (TypeError, ValueError, OverflowError):
                inserted = None
            if inserted is not None and inserted >= 0:
                safe_item["inserted"] = inserted
            months = item.get("months")
            if isinstance(months, list):
                safe_months = sorted({
                    str(month) for month in months
                    if re.fullmatch(r"\d{4}-\d{2}", str(month))
                })
                if safe_months:
                    safe_item["months"] = safe_months
            dataset_results.append(safe_item)
    inserted_row_count = sum(int(item.get("inserted") or 0) for item in dataset_results)
    return {
        "version": COLLECTOR_FRESHNESS_SCHEMA,
        "status": status,
        "freshness_status": freshness_status,
        "collector_status": collector_status,
        "captured_at_utc": captured_at,
        "age_minutes": age_minutes,
        "stale_after_minutes": 90,
        "failed_dataset_count": int(diagnostics.get("failed_dataset_count") or len(failed_datasets)),
        "failed_datasets": [str(item) for item in failed_datasets],
        "dataset_results_recorded": dataset_results_recorded,
        "dataset_results": dataset_results,
        "inserted_row_count": inserted_row_count,
        "inserted_datasets": [
            item for item in dataset_results if int(item.get("inserted") or 0) > 0
        ],
        "restored_months": (
            [str(month) for month in details.get("restored_months", [])]
            if isinstance(details.get("restored_months"), list) else []
        ),
        "failure_class_counts": diagnostics.get("api_failure_class_counts") or {},
        "failure_pattern_counts": diagnostics.get("failure_pattern_counts") or {},
        "action_run_id": str(runtime.get("github_run_id") or "") or None,
        "collector_capture_run_id": str(latest.get("run_id") or "") or None,
        "collector_record_source": record_source,
        "collector": str(details.get("collector") or "UNKNOWN"),
        "runtime": runtime,
        "as_of_utc": as_of,
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "scope_note": (
            "This audit prefers a newer compact collector record from database/manifest.json; "
            "otherwise it uses the latest collector run embedded in the Replay snapshot. The HTML "
            "render step does not query the live SQLite database. Embedded row-level capture_run_id "
            "provenance is used separately to prove which exact Collector OHLCV rows entered the "
            "database-primary Replay input. Historical metric rows remain API-first, so linked DB "
            "rows are not called consumed without timestamp-precedence evidence. A PARTIAL Collector "
            "run may have successful datasets while failed datasets remain unavailable; no ANALYZE_SUCCESS "
            "snapshot is substituted for a Collector run."
        ),
    }


def build_database_manifest_freshness_audit(report: dict, manifest: dict | None) -> dict:
    """Separate overall SQLite Replay-input lineage from post-manifest freshness proof."""
    metadata = report.get("metadata") or {}
    replay_cutoff = metadata.get("selected_end_utc")
    manifest = manifest if isinstance(manifest, dict) else {}
    manifest_updated = manifest.get("updated_at_utc")
    cutoff_ms = _timestamp_ms(replay_cutoff)
    updated_ms = _timestamp_ms(manifest_updated)
    partitions = manifest.get("partitions") if isinstance(manifest.get("partitions"), dict) else {}

    # First reconcile every SQLite OHLCV dataset actually used by Replay. This
    # proves overall input lineage independently of whether its Collector run
    # happened before or after the latest remote manifest sync.
    ohlcv_sources = ((metadata.get("market_database") or {}).get("ohlcv_source_audit") or {})
    input_datasets = []
    input_totals = {
        "sqlite_rows_consumed": 0,
        "exact_capture_linked_rows": 0,
        "collector_linked_rows": 0,
        "non_collector_linked_rows": 0,
        "unlinked_or_unproven_rows": 0,
    }
    input_reconciliation_mismatch_count = 0
    for input_key, source in sorted(ohlcv_sources.items()):
        if not isinstance(source, dict):
            continue
        try:
            database_rows = max(0, int(source.get("database_rows_used_count") or 0))
        except (TypeError, ValueError, OverflowError):
            database_rows = 0
        if database_rows <= 0:
            continue

        lineage = source.get("row_lineage") if isinstance(source.get("row_lineage"), dict) else {}
        provenance = (
            lineage.get("database_capture_provenance")
            if isinstance(lineage.get("database_capture_provenance"), dict) else {}
        )
        def _safe_count(value):
            try:
                return max(0, int(value or 0))
            except (TypeError, ValueError, OverflowError):
                return 0

        replay_sqlite_rows = _safe_count(provenance.get("replay_sqlite_row_count"))
        exact_rows = _safe_count(provenance.get("rows_with_exact_single_capture_run_link"))
        collector_rows = _safe_count(provenance.get("rows_with_collector_run_link"))
        non_collector_rows = _safe_count(provenance.get("rows_with_non_collector_capture_run_link"))
        unlinked_rows = max(0, database_rows - exact_rows)
        row_count_matches = replay_sqlite_rows == database_rows
        fully_exact = (
            str(provenance.get("status") or "").upper() == "FULL_EXACT_CAPTURE_RUN_LINKAGE"
            and row_count_matches
            and exact_rows == database_rows
            and unlinked_rows == 0
            and collector_rows + non_collector_rows == exact_rows
        )
        if not row_count_matches or exact_rows > database_rows or collector_rows + non_collector_rows > exact_rows:
            input_reconciliation_mismatch_count += 1
            unlinked_rows = max(unlinked_rows, 1)

        input_totals["sqlite_rows_consumed"] += database_rows
        input_totals["exact_capture_linked_rows"] += min(exact_rows, database_rows)
        input_totals["collector_linked_rows"] += min(collector_rows, database_rows)
        input_totals["non_collector_linked_rows"] += min(non_collector_rows, database_rows)
        input_totals["unlinked_or_unproven_rows"] += unlinked_rows
        input_datasets.append({
            "input": str(input_key),
            "database_rows_consumed": database_rows,
            "provenance_status": str(provenance.get("status") or "MISSING").upper(),
            "provenance_replay_sqlite_rows": replay_sqlite_rows,
            "exact_capture_linked_rows": min(exact_rows, database_rows),
            "collector_linked_rows": min(collector_rows, database_rows),
            "non_collector_linked_rows": min(non_collector_rows, database_rows),
            "unlinked_or_unproven_rows": unlinked_rows,
            "row_count_reconciliation": "PASS" if row_count_matches else "FAIL",
            "lineage_status": "FULL_EXACT_CAPTURE_RUN_LINKAGE" if fully_exact else "PARTIAL_OR_UNKNOWN",
            "capture_run_count": _safe_count(provenance.get("capture_run_count")),
        })

    if not input_datasets:
        input_lineage_status = "NOT_APPLICABLE_NO_SQLITE_ROWS"
    elif (
        input_totals["unlinked_or_unproven_rows"] == 0
        and input_reconciliation_mismatch_count == 0
        and input_totals["exact_capture_linked_rows"] == input_totals["sqlite_rows_consumed"]
    ):
        input_lineage_status = "FULL_EXACT_CAPTURE_RUN_LINKAGE"
    else:
        input_lineage_status = "PARTIAL_OR_UNKNOWN_CAPTURE_RUN_LINKAGE"

    input_row_reconciliation_status = (
        "PASS" if input_reconciliation_mismatch_count == 0
        and input_totals["unlinked_or_unproven_rows"] == 0
        else "FAIL"
    )

    # Separately identify Collector OHLCV rows captured after the last manifest
    # sync and no later than this Replay's cutoff. This is a freshness question,
    # not the definition of overall SQLite row lineage.
    consumed_after_manifest = []
    for input_key, source in sorted(ohlcv_sources.items()):
        if not isinstance(source, dict) or int(source.get("database_rows_used_count") or 0) <= 0:
            continue
        provenance = ((source.get("row_lineage") or {}).get("database_capture_provenance") or {})
        if str(provenance.get("status") or "").upper() != "FULL_EXACT_CAPTURE_RUN_LINKAGE":
            continue
        for run in provenance.get("capture_runs") or []:
            if not isinstance(run, dict) or not str(run.get("capture_run_status") or "").upper().startswith("COLLECTOR_"):
                continue
            try:
                captured_ms = int(run.get("captured_at_ms"))
                linked_rows = int(run.get("source_record_count") or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            if (
                linked_rows > 0 and str(run.get("capture_run_id") or "").strip()
                and updated_ms is not None and cutoff_ms is not None
                and captured_ms > updated_ms and captured_ms <= cutoff_ms
            ):
                consumed_after_manifest.append({
                    "input": str(input_key),
                    "dataset": str(run.get("dataset") or input_key),
                    "capture_run_id": str(run.get("capture_run_id") or ""),
                    "collector": str(run.get("collector") or "UNKNOWN"),
                    "capture_run_status": str(run.get("capture_run_status") or "").upper(),
                    "captured_at_utc": datetime.fromtimestamp(
                        captured_ms / 1000, timezone.utc,
                    ).isoformat(),
                    "linked_sqlite_rows_consumed": linked_rows,
                    "dataset_result_inserted": run.get("dataset_result_inserted"),
                })
    consumed_after_manifest.sort(
        key=lambda item: (item["captured_at_utc"], item["dataset"], item["capture_run_id"])
    )
    consumed_row_count = sum(
        int(item.get("linked_sqlite_rows_consumed") or 0) for item in consumed_after_manifest
    )
    latest_consumed_capture = (
        consumed_after_manifest[-1]["captured_at_utc"] if consumed_after_manifest else None
    )

    synced_partitions = []
    for month, entry in partitions.items():
        if not isinstance(entry, dict):
            continue
        synced_at = entry.get("synced_at_utc")
        synced_ms = _timestamp_ms(synced_at)
        if synced_ms is not None:
            synced_partitions.append((synced_ms, str(month), str(synced_at)))
    synced_partitions.sort()
    latest_partition = synced_partitions[-1] if synced_partitions else None

    if not manifest:
        status = "MANIFEST_MISSING"
        delta_minutes = None
        updated_after = None
    elif updated_ms is None:
        status = "INVALID_MANIFEST_TIMESTAMP"
        delta_minutes = None
        updated_after = None
    elif cutoff_ms is None:
        status = "INVALID_REPLAY_CUTOFF"
        delta_minutes = None
        updated_after = None
    else:
        delta_ms = updated_ms - cutoff_ms
        delta_minutes = round(delta_ms / 60000.0, 2)
        updated_after = delta_ms > 0
        status = (
            "MANIFEST_SYNC_AFTER_REPLAY_CUTOFF"
            if updated_after else "REPLAY_CUTOFF_AT_OR_AFTER_MANIFEST_SYNC"
        )

    later_partitions = [
        {"month": month, "synced_at_utc": synced_at}
        for synced_ms, month, synced_at in synced_partitions
        if cutoff_ms is not None and synced_ms > cutoff_ms
    ]
    return {
        "version": DATABASE_MANIFEST_FRESHNESS_SCHEMA,
        "status": status,
        "replay_selected_end_utc": str(replay_cutoff) if replay_cutoff else None,
        "manifest_updated_at_utc": str(manifest_updated) if manifest_updated else None,
        "manifest_update_minus_replay_cutoff_minutes": delta_minutes,
        "manifest_updated_after_replay_cutoff": updated_after,
        "latest_partition_sync_at_utc": latest_partition[2] if latest_partition else None,
        "partitions_synced_after_replay_cutoff": later_partitions,
        "data_available_after_replay_cutoff": "UNKNOWN",
        "database_input_lineage_status": input_lineage_status,
        "database_input_row_reconciliation_status": input_row_reconciliation_status,
        "database_input_dataset_count": len(input_datasets),
        "database_input_sqlite_rows_consumed_count": input_totals["sqlite_rows_consumed"],
        "database_input_exact_capture_linked_rows_count": input_totals["exact_capture_linked_rows"],
        "database_input_collector_linked_rows_count": input_totals["collector_linked_rows"],
        "database_input_non_collector_linked_rows_count": input_totals["non_collector_linked_rows"],
        "database_input_unlinked_or_unproven_rows_count": input_totals["unlinked_or_unproven_rows"],
        "database_input_reconciliation_mismatch_count": input_reconciliation_mismatch_count,
        "database_input_datasets": input_datasets,
        "local_sqlite_capture_lineage_status": (
            "PROVEN_LOCAL_SQLITE_ROWS_AFTER_MANIFEST_SYNC_CONSUMED"
            if consumed_row_count > 0 else "NOT_PROVEN"
        ),
        "local_sqlite_rows_after_manifest_sync_consumed_count": consumed_row_count,
        "local_sqlite_capture_runs_after_manifest_sync_consumed_count": len({
            item["capture_run_id"] for item in consumed_after_manifest
        }),
        "latest_local_sqlite_capture_consumed_utc": latest_consumed_capture,
        "local_sqlite_capture_evidence": consumed_after_manifest,
        "newer_database_data_consumed_by_replay": (
            "PROVEN_EXACT_CAPTURE_RUN_LINKED_SQLITE_OHLCV_ROWS_AFTER_MANIFEST_SYNC"
            if consumed_row_count > 0 else "NOT_PROVEN"
        ),
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "diagnostic_only": True,
        "scope_note": (
            "Overall SQLite Replay-input lineage is audited per OHLCV dataset using the exact "
            "capture_run_id links attached to rows actually selected from SQLite. This is separate "
            "from the narrower post-manifest-sync check below. Rows linked to ANALYZE_SUCCESS runs "
            "are exact SQLite capture lineage but are not classified as Collector rows. The "
            "post-manifest check counts only exact Collector-linked rows captured after the remote "
            "manifest update and at or before the Replay cutoff. No database file is uploaded."
        ),
    }

def build_database_manifest_freshness_panel(audit: dict) -> str:
    status = escape(str(audit.get("status") or "UNAVAILABLE"))
    replay_cutoff = escape(str(audit.get("replay_selected_end_utc") or "unknown"))
    manifest_updated = escape(str(audit.get("manifest_updated_at_utc") or "unknown"))
    delta = audit.get("manifest_update_minus_replay_cutoff_minutes")
    delta_text = "unknown" if delta is None else f"{float(delta):+.2f} min"
    later = audit.get("partitions_synced_after_replay_cutoff") or []
    later_text = ", ".join(
        escape(str(item.get("month") or "unknown")) + " @ "
        + escape(str(item.get("synced_at_utc") or "unknown"))
        for item in later
    ) if later else "none identified"
    scope_note = escape(str(audit.get("scope_note") or ""))
    consumed = escape(str(audit.get("newer_database_data_consumed_by_replay") or "NOT_PROVEN"))
    lineage_status = escape(str(audit.get("local_sqlite_capture_lineage_status") or "NOT_PROVEN"))
    linked_rows = int(audit.get("local_sqlite_rows_after_manifest_sync_consumed_count") or 0)

    input_status = escape(str(audit.get("database_input_lineage_status") or "UNKNOWN"))
    input_reconciliation = escape(str(audit.get("database_input_row_reconciliation_status") or "UNKNOWN"))
    input_rows = int(audit.get("database_input_sqlite_rows_consumed_count") or 0)
    exact_rows = int(audit.get("database_input_exact_capture_linked_rows_count") or 0)
    collector_rows = int(audit.get("database_input_collector_linked_rows_count") or 0)
    non_collector_rows = int(audit.get("database_input_non_collector_linked_rows_count") or 0)
    unknown_rows = int(audit.get("database_input_unlinked_or_unproven_rows_count") or 0)
    dataset_count = int(audit.get("database_input_dataset_count") or 0)
    datasets = audit.get("database_input_datasets") or []
    dataset_text = " · ".join(
        escape(str(item.get("input") or "UNKNOWN"))
        + ": " + str(int(item.get("exact_capture_linked_rows") or 0))
        + "/" + str(int(item.get("database_rows_consumed") or 0)) + " exact"
        for item in datasets if isinstance(item, dict)
    ) if datasets else "none"
    evidence = audit.get("local_sqlite_capture_evidence") or []
    evidence_text = " · ".join(
        escape(str(item.get("dataset") or "UNKNOWN"))
        + ": " + str(int(item.get("linked_sqlite_rows_consumed") or 0))
        + " rows @ " + escape(str(item.get("captured_at_utc") or "unknown"))
        for item in evidence if isinstance(item, dict)
    ) if evidence else "none"
    return (
        DATABASE_MANIFEST_PANEL_START
        + '<p id="databaseManifestFreshnessSummary"><strong>Status: ' + status + '</strong>'
        + ' · Manifest updated: ' + manifest_updated
        + ' · Replay cutoff: ' + replay_cutoff
        + ' · Sync minus cutoff: ' + delta_text + '</p>'
        + '<p>SQLite Replay input lineage: <strong>' + input_status + '</strong>'
        + ' · Exact linked rows: ' + str(exact_rows) + '/' + str(input_rows)
        + ' · Datasets: ' + str(dataset_count)
        + ' · Collector-linked: ' + str(collector_rows)
        + ' · Analysis-capture-linked: ' + str(non_collector_rows)
        + ' · Unlinked/unknown: ' + str(unknown_rows)
        + ' · Row reconciliation: ' + input_reconciliation + '</p>'
        + '<p>SQLite input by dataset: ' + dataset_text + '</p>'
        + '<p>Partitions synced after Replay cutoff: ' + later_text + '</p>'
        + '<p>Local SQLite row lineage after manifest sync: ' + lineage_status
        + ' · Exact linked OHLCV rows consumed after manifest sync: ' + str(linked_rows) + '</p>'
        + '<p>Capture evidence after manifest sync: ' + evidence_text + '</p>'
        + '<p>Newer database data consumed by Replay: ' + consumed + '</p>'
        + '<p>' + scope_note + '</p>'
        + DATABASE_MANIFEST_PANEL_END
    )

def build_replay_source_fingerprint_audit(
    report: dict, project_root: Path | str | None = None,
) -> dict:
    """Compare saved Replay fingerprints with source files in this repository checkout.

    This is a provenance check only. It does not import or rerun HistoricalReplayEngine
    and does not inspect or claim that a local SQLite dataset was consumed.
    """
    metadata = report.get("metadata") or {}
    fingerprints = metadata.get("source_fingerprints")
    fingerprints = fingerprints if isinstance(fingerprints, dict) else {}
    root = Path(project_root) if project_root is not None else ROOT
    coverage = metadata.get("historical_metric_coverage") or {}
    archive = metadata.get("binance_vision_local_archive") or {}

    decision_used = bool(
        metadata.get("decision_engine_version")
        or metadata.get("decision_engine_authority")
    )
    database_used = bool(
        isinstance(metadata.get("market_database"), dict)
        or any(
            isinstance(value, dict) and value.get("database_records_used") is True
            for value in coverage.values()
        )
    )
    archive_status = str(archive.get("status") or "").upper()
    archive_cache_status = str(archive.get("cache_status") or "").upper()
    if archive_status == "NOT_USED" or archive_cache_status == "NOT_FOUND":
        archive_use = "NOT_USED"
    elif archive_status in {"USED", "READY"} or archive_cache_status in {"USED", "READY", "AVAILABLE"}:
        archive_use = "USED"
    else:
        archive_use = "UNKNOWN"

    specs = (
        ("binance_1_0_py_sha256", "binance 1.0.py", "Main application + embedded Replay", "USED"),
        ("binance_decision_engine_py_sha256", "binance_decision_engine.py", "Decision Engine V2", "USED" if decision_used else "UNKNOWN"),
        ("binance_market_database_py_sha256", "binance_market_database.py", "Market Database", "USED" if database_used else "UNKNOWN"),
        ("binance_vision_archive_py_sha256", "binance_vision_archive.py", "Vision Archive helper", archive_use),
    )
    sources = {}
    for key, filename, label, use_status in specs:
        expected = fingerprints.get(key)
        path = root / filename
        actual = None
        if path.is_file():
            try:
                actual = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                actual = None

        if not expected:
            comparison = "FINGERPRINT_NOT_RECORDED"
        elif actual is None:
            comparison = "FILE_MISSING_OR_UNREADABLE"
        elif str(expected).lower() == actual:
            comparison = "MATCH"
        else:
            comparison = "MISMATCH"

        if comparison == "MATCH":
            status = "MATCH"
        elif use_status == "USED":
            status = comparison + "_USED"
        elif use_status == "NOT_USED":
            status = comparison + "_NOT_USED"
        else:
            status = comparison + "_USE_UNKNOWN"

        sources[key] = {
            "label": label,
            "path": filename,
            "use_status": use_status,
            "expected_sha256": str(expected) if expected else None,
            "actual_sha256": actual,
            "comparison": comparison,
            "status": status,
        }

    consumed_mismatches = [
        key for key, item in sources.items()
        if item["use_status"] == "USED" and item["comparison"] != "MATCH"
    ]
    unknown_mismatches = [
        key for key, item in sources.items()
        if item["use_status"] == "UNKNOWN" and item["comparison"] != "MATCH"
    ]
    unused_mismatches = [
        key for key, item in sources.items()
        if item["use_status"] == "NOT_USED" and item["comparison"] != "MATCH"
    ]

    revision = str(metadata.get("source_revision") or "")
    revision_kind = str(metadata.get("source_revision_kind") or "")
    app_actual = sources["binance_1_0_py_sha256"]["actual_sha256"]
    if revision_kind == "LOCAL_SOURCE_SHA256" and revision.startswith("LOCAL_SHA256:"):
        revision_hash = revision.split(":", 1)[1].lower()
        revision_status = "MATCH" if app_actual and revision_hash == app_actual else "MISMATCH"
    elif revision_kind == "GITHUB_COMMIT":
        revision_hash = None
        revision_status = "NOT_APPLICABLE"
    else:
        revision_hash = None
        revision_status = "UNAVAILABLE"

    if consumed_mismatches or revision_status == "MISMATCH":
        overall_status = "FAIL"
    elif unknown_mismatches:
        overall_status = "INCOMPLETE"
    elif unused_mismatches:
        overall_status = "PASS_WITH_UNUSED_MISMATCH"
    else:
        overall_status = "PASS"

    return {
        "version": SOURCE_FINGERPRINT_SCHEMA,
        "method": "SHA256_CURRENT_CHECKOUT_FILES_VS_ORIGINAL_REPLAY_SOURCE_FINGERPRINTS",
        "status": overall_status,
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "source_revision": revision or None,
        "source_revision_kind": revision_kind or None,
        "source_revision_check": {
            "status": revision_status,
            "recorded_local_sha256": revision_hash,
            "current_main_source_sha256": app_actual,
        },
        "source_count": len(sources),
        "matched_source_count": sum(1 for item in sources.values() if item["comparison"] == "MATCH"),
        "consumed_source_mismatch_count": len(consumed_mismatches),
        "unknown_use_mismatch_count": len(unknown_mismatches),
        "unused_source_mismatch_count": len(unused_mismatches),
        "consumed_source_mismatches": consumed_mismatches,
        "unknown_use_mismatches": unknown_mismatches,
        "unused_source_mismatches": unused_mismatches,
        "sources": sources,
        "embedded_replay_engine": {
            "expected_sha256": fingerprints.get("embedded_replay_engine_sha256"),
            "verification_status": "NOT_RECOMPUTED_BY_RENDERER",
            "covered_by_main_source_match": sources["binance_1_0_py_sha256"]["comparison"] == "MATCH",
        },
        "scope_note": (
            "Hashes the current repository checkout and compares it with the fingerprints saved "
            "by the original local Replay. A mismatch in a source marked NOT_USED is reported "
            "but does not invalidate the consumed Replay inputs. This audit does not rerun the "
            "engine, inspect local SQLite bytes, or prove which database rows were consumed."
        ),
    }


def build_replay_source_fingerprint_panel(audit: dict) -> str:
    status = escape(str(audit.get("status") or "UNAVAILABLE"))
    rows = []
    for item in (audit.get("sources") or {}).values():
        rows.append(
            "<tr><td>" + escape(str(item.get("label") or "unknown")) + "</td>"
            + "<td>" + escape(str(item.get("use_status") or "UNKNOWN")) + "</td>"
            + "<td>" + escape(str(item.get("status") or "UNAVAILABLE")) + "</td>"
            + "<td><code>" + escape(str(item.get("expected_sha256") or "not recorded")) + "</code></td>"
            + "<td><code>" + escape(str(item.get("actual_sha256") or "unavailable")) + "</code></td></tr>"
        )
    table = (
        "<table><thead><tr><th>Source</th><th>Use in Replay</th><th>Comparison</th>"
        "<th>Recorded SHA-256</th><th>Current SHA-256</th></tr></thead><tbody>"
        + "".join(rows) + "</tbody></table>"
    )
    scope_note = escape(str(audit.get("scope_note") or ""))
    return (
        SOURCE_FINGERPRINT_PANEL_START
        + '<p id="replaySourceFingerprintAuditSummary"><strong>Status: ' + status + "</strong>"
        + " · Matched: " + str(int(audit.get("matched_source_count") or 0))
        + "/" + str(int(audit.get("source_count") or 0))
        + " · Consumed-source mismatches: " + str(int(audit.get("consumed_source_mismatch_count") or 0))
        + " · Unused-source mismatches: " + str(int(audit.get("unused_source_mismatch_count") or 0))
        + " · Use-unknown mismatches: " + str(int(audit.get("unknown_use_mismatch_count") or 0))
        + "</p>" + table + "<p>" + scope_note + "</p>"
        + SOURCE_FINGERPRINT_PANEL_END
    )



def _capture_run_group(provenance: dict, capture_run_id: str | None) -> dict | None:
    """Return row-count evidence for one exact capture_run_id."""
    if not isinstance(provenance, dict) or not capture_run_id:
        return None
    for item in provenance.get("capture_runs") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("capture_run_id") or "") == str(capture_run_id):
            return item
    return None


def _metric_capture_provenance(report: dict, metric_key: str) -> dict:
    metadata = report.get("metadata") or {}
    integrity = metadata.get("historical_metric_source_integrity_audit") or {}
    datasets = integrity.get("datasets") or {}
    item = datasets.get(metric_key) if isinstance(datasets, dict) else None
    return (
        item.get("database_capture_provenance")
        if isinstance(item, dict) and isinstance(item.get("database_capture_provenance"), dict)
        else {}
    )


def build_collector_dataset_consumption_audit(report: dict, collector_audit: dict) -> dict:
    """Classify Collector inserts only when Replay source use and exact row evidence support it."""
    metadata = report.get("metadata") or {}
    market_database = metadata.get("market_database") or {}
    ohlcv_sources = market_database.get("ohlcv_source_audit") or {}
    summary = report.get("summary") or {}
    metric_coverage = summary.get("historical_metric_coverage") or {}

    source_map = {
        "BINANCE_SPOT:1m": ("OHLCV", "SPOT:1m", None, None),
        "BINANCE_SPOT:5m": ("OHLCV", "SPOT:5m", ohlcv_sources.get("SPOT:5m"), None),
        "BINANCE_USDM_FUTURES:1m": ("OHLCV", "FUTURES:1m", ohlcv_sources.get("FUTURES:1m"), None),
        "BINANCE_USDM_FUTURES:5m": ("OHLCV", "FUTURES:5m", ohlcv_sources.get("FUTURES:5m"), None),
        "BINANCE_USDM_FUTURES:15m": ("OHLCV", "FUTURES:15m", ohlcv_sources.get("FUTURES:15m"), None),
        "BINANCE_USDM_FUTURES:1h": ("OHLCV", "FUTURES:1h", ohlcv_sources.get("FUTURES:1h"), None),
        "BINANCE_USDM_FUTURES:4h": ("OHLCV", "FUTURES:4h", ohlcv_sources.get("FUTURES:4h"), None),
        "BINANCE_USDM_FUTURES:1d": ("OHLCV", "FUTURES:1d", ohlcv_sources.get("FUTURES:1d"), None),
        "funding_rate": ("METRIC", "historical_funding", metric_coverage.get("historical_funding"), "funding"),
        "open_interest": ("METRIC", "historical_open_interest", metric_coverage.get("historical_open_interest"), "open_interest_15m"),
        "top_trader_positions": (
            "METRIC", "historical_top_trader_positioning.positions",
            (metric_coverage.get("historical_top_trader_positioning") or {}).get("positions"),
            "top_trader_positions_1h",
        ),
        "top_trader_accounts": (
            "METRIC", "historical_top_trader_positioning.accounts",
            (metric_coverage.get("historical_top_trader_positioning") or {}).get("accounts"),
            "top_trader_accounts_1h",
        ),
    }

    results = collector_audit.get("dataset_results") or []
    collector_run_id = str(collector_audit.get("collector_capture_run_id") or "")
    datasets = []
    for item in results:
        if not isinstance(item, dict):
            continue
        dataset = str(item.get("dataset") or "").strip()
        if not dataset:
            continue
        try:
            inserted = int(item.get("inserted") or 0)
            if inserted < 0:
                inserted = None
        except (TypeError, ValueError, OverflowError):
            inserted = None
        entry = {
            "dataset": dataset,
            "collector_status": str(item.get("status") or "UNKNOWN").upper(),
            "inserted_rows": inserted,
        }
        mapping = source_map.get(dataset)
        # A zero-row Collector run says nothing by itself about older SQLite history.
        # For OHLCV, prove historical consumption only when every SQLite row used by
        # Replay has an exact single capture-run link and the row counts reconcile.
        if (
            inserted == 0
            and entry["collector_status"] not in {"UNAVAILABLE", "FAILED", "GAP_DETECTED"}
            and mapping is not None
        ):
            source_kind, source_key, source_info, _ = mapping
            if source_kind == "OHLCV" and isinstance(source_info, dict):
                lineage = source_info.get("row_lineage") or {}
                provenance = lineage.get("database_capture_provenance") or {}
                try:
                    database_rows_used = max(0, int(source_info.get("database_rows_used_count") or 0))
                    replay_sqlite_rows = max(0, int(provenance.get("replay_sqlite_row_count") or 0))
                    exactly_linked_rows = max(
                        0, int(provenance.get("rows_with_exact_single_capture_run_link") or 0)
                    )
                    rows_without_exact_link = max(
                        0, int(provenance.get("rows_without_exact_single_capture_run_link") or 0)
                    )
                except (TypeError, ValueError, OverflowError):
                    database_rows_used = replay_sqlite_rows = exactly_linked_rows = 0
                    rows_without_exact_link = 1
                database_used = (
                    source_info.get("database_records_used") is True or database_rows_used > 0
                )
                historical_lineage_proven = (
                    database_used
                    and provenance.get("status") == "FULL_EXACT_CAPTURE_RUN_LINKAGE"
                    and database_rows_used > 0
                    and database_rows_used == replay_sqlite_rows == exactly_linked_rows
                    and rows_without_exact_link == 0
                )
                if historical_lineage_proven:
                    entry["source_kind"] = source_kind
                    entry["replay_source_key"] = source_key
                    entry["source_status"] = str(source_info.get("status") or "UNKNOWN").upper()
                    entry["database_capture_provenance_status"] = "FULL_EXACT_CAPTURE_RUN_LINKAGE"
                    entry["latest_collector_run_linked_sqlite_rows"] = 0
                    entry["latest_collector_run_linked_dataset"] = None
                    entry["latest_collector_run_link_status"] = "NO_NEW_ROWS_THIS_RUN"
                    entry["replay_sqlite_rows_exactly_linked_and_used"] = exactly_linked_rows
                    entry["replay_relevance"] = (
                        "EXISTING_SQLITE_HISTORY_EXACTLY_LINKED_AND_CONSUMED_NO_NEW_COLLECTOR_ROWS"
                    )
                    datasets.append(entry)
                    continue

        if inserted == 0:
            if entry["collector_status"] in {"UNAVAILABLE", "FAILED", "GAP_DETECTED"}:
                entry["replay_relevance"] = "NO_ROWS_INSERTED"
            elif entry["collector_status"] == "UP_TO_DATE":
                entry["replay_relevance"] = "NO_NEW_ROWS_THIS_RUN_UP_TO_DATE"
            elif entry["collector_status"] == "NO_NEW_ROWS":
                entry["replay_relevance"] = "NO_NEW_ROWS_THIS_RUN_EXISTING_HISTORY_UNVERIFIED"
            elif entry["collector_status"] == "READY":
                entry["replay_relevance"] = "ZERO_NEW_ROWS_REPORTED_HISTORY_UNVERIFIED"
            else:
                entry["replay_relevance"] = "ZERO_INSERT_COUNT_STATUS_UNKNOWN"
        elif mapping is None:
            entry["replay_relevance"] = "NOT_MAPPED_TO_REPLAY_INPUTS"
        else:
            source_kind, source_key, source_info, metric_provenance_key = mapping
            entry["source_kind"] = source_kind
            entry["replay_source_key"] = source_key
            if source_info is None:
                entry["replay_relevance"] = "NOT_IN_REPLAY_INPUTS"
            else:
                entry["source_status"] = str(source_info.get("status") or "UNKNOWN").upper()
                metric_endpoint_audit = {}
                metric_selection_audit = {}
                if source_kind == "METRIC":
                    raw_metric_audit = source_info.get("source_audit") or {}
                    if isinstance(raw_metric_audit, dict):
                        if "request_status" in raw_metric_audit:
                            metric_endpoint_audit = raw_metric_audit
                        elif metric_provenance_key:
                            candidate_audit = raw_metric_audit.get(metric_provenance_key)
                            if isinstance(candidate_audit, dict):
                                metric_endpoint_audit = candidate_audit
                    integrity = metadata.get("historical_metric_source_integrity_audit") or {}
                    integrity_datasets = integrity.get("datasets") or {}
                    integrity_item = (
                        integrity_datasets.get(metric_provenance_key)
                        if isinstance(integrity_datasets, dict) and metric_provenance_key else None
                    )
                    if isinstance(integrity_item, dict):
                        metric_selection_audit = integrity_item.get("source_selection_audit") or {}

                database_used = (
                    source_info.get("database_records_used") is True
                    or (
                        source_kind == "OHLCV"
                        and int(source_info.get("database_rows_used_count") or 0) > 0
                    )
                )
                api_used = (
                    source_info.get("api_records_used") is True
                    or str(source_info.get("source_mode") or "").upper() == "API_ONLY"
                    or (
                        source_kind == "METRIC"
                        and int(metric_endpoint_audit.get("api_rows_returned") or 0) > 0
                    )
                )
                if source_kind == "OHLCV":
                    lineage = source_info.get("row_lineage") or {}
                    provenance = lineage.get("database_capture_provenance") or {}
                else:
                    provenance = _metric_capture_provenance(report, metric_provenance_key)
                run_group = _capture_run_group(provenance, collector_run_id)
                linked_rows = (
                    int(run_group.get("source_record_count") or 0)
                    if isinstance(run_group, dict) else 0
                )
                entry["collector_capture_run_id"] = collector_run_id or None
                entry["database_capture_provenance_status"] = (
                    str(provenance.get("status") or "NOT_AUDITED").upper()
                    if isinstance(provenance, dict) else "NOT_AUDITED"
                )
                entry["latest_collector_run_linked_sqlite_rows"] = linked_rows
                entry["latest_collector_run_linked_dataset"] = (
                    str(run_group.get("dataset") or "") if isinstance(run_group, dict) else None
                )
                entry["latest_collector_run_link_status"] = (
                    "EXACT_CAPTURE_RUN_LINKAGE"
                    if run_group and linked_rows > 0
                    and provenance.get("status") == "FULL_EXACT_CAPTURE_RUN_LINKAGE"
                    else "NO_EXACT_REPLAY_ROW_LINKAGE"
                )
                if database_used and source_kind == "OHLCV":
                    if entry["latest_collector_run_link_status"] == "EXACT_CAPTURE_RUN_LINKAGE":
                        entry["replay_relevance"] = (
                            "LATEST_COLLECTOR_SQLITE_ROWS_EXACTLY_LINKED_AND_CONSUMED"
                        )
                    else:
                        entry["replay_relevance"] = (
                            "LOCAL_DATABASE_PRIMARY_WITH_API_FILL_ROW_LINKAGE_UNPROVEN"
                            if api_used else "LOCAL_DATABASE_PRIMARY_ROW_LINKAGE_UNPROVEN"
                        )
                elif database_used and linked_rows > 0 and source_kind == "METRIC":
                    def _metric_count(value):
                        try:
                            return max(0, int(value or 0))
                        except (TypeError, ValueError, OverflowError):
                            return 0

                    selected_rows = _metric_count(
                        metric_selection_audit.get("latest_collector_rows_selected_from_database")
                    )
                    shadowed_rows = _metric_count(
                        metric_selection_audit.get("latest_collector_rows_shadowed_by_api")
                    )
                    selection_checks = metric_selection_audit.get("checks") or {}
                    selection_linked = (
                        metric_selection_audit.get("status") == "PASS"
                        and str(metric_selection_audit.get("latest_collector_capture_run_id") or "")
                        == collector_run_id
                        and _metric_count(metric_selection_audit.get("latest_collector_rows_in_database"))
                        == linked_rows
                        and selected_rows + shadowed_rows == linked_rows
                        and _metric_count(metric_selection_audit.get("merge_mismatch_count")) == 0
                        and _metric_count(metric_selection_audit.get("missing_merged_timestamp_count")) == 0
                        and _metric_count(metric_selection_audit.get("unexpected_merged_timestamp_count")) == 0
                        and isinstance(selection_checks, dict)
                        and all(value is True for value in selection_checks.values())
                        and entry["latest_collector_run_link_status"] == "EXACT_CAPTURE_RUN_LINKAGE"
                    )
                    entry["latest_collector_metric_rows_selected_from_database"] = selected_rows
                    entry["latest_collector_metric_rows_shadowed_by_api"] = shadowed_rows
                    entry["metric_source_selection_audit_status"] = (
                        "PASS" if selection_linked else "UNPROVEN"
                    )
                    if selection_linked and selected_rows > 0 and shadowed_rows > 0:
                        entry["replay_relevance"] = (
                            "LATEST_COLLECTOR_METRIC_ROWS_PARTIALLY_SELECTED_API_FIRST_PROVEN"
                        )
                    elif selection_linked and selected_rows > 0 and shadowed_rows == 0:
                        entry["replay_relevance"] = (
                            "LATEST_COLLECTOR_METRIC_ROWS_FULLY_SELECTED_API_FIRST_PROVEN"
                        )
                    elif selection_linked and selected_rows == 0 and shadowed_rows == linked_rows:
                        entry["replay_relevance"] = (
                            "LATEST_COLLECTOR_METRIC_ROWS_ALL_API_SHADOWED_NOT_CONSUMED"
                        )
                    else:
                        entry["replay_relevance"] = (
                            "LATEST_COLLECTOR_ROWS_LINKED_METRIC_API_PRECEDENCE_UNPROVEN"
                        )
                elif database_used and api_used:
                    entry["replay_relevance"] = "DATABASE_FALLBACK_USED_ROW_LINKAGE_UNPROVEN"
                elif database_used:
                    entry["replay_relevance"] = "DATABASE_USED_ROW_LINKAGE_UNPROVEN"
                elif api_used:
                    entry["replay_relevance"] = "API_ONLY_REPLAY_DATABASE_INSERT_NOT_CONSUMED"
                else:
                    entry["replay_relevance"] = "REPLAY_INPUT_CONSUMPTION_UNKNOWN"
        datasets.append(entry)

    counts = {}
    for item in datasets:
        state = item.get("replay_relevance") or "UNKNOWN"
        counts[state] = counts.get(state, 0) + 1
    inserted_dataset_count = sum(
        1 for item in datasets
        if isinstance(item.get("inserted_rows"), int) and item["inserted_rows"] > 0
    )
    return {
        "version": "COLLECTOR_REPLAY_DATASET_RELEVANCE_AUDIT_1.0",
        "status": "READY" if collector_audit.get("dataset_results_recorded") is True else "UNAVAILABLE",
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "dataset_count": len(datasets),
        "inserted_dataset_count": inserted_dataset_count,
        "replay_relevance_counts": counts,
        "datasets": datasets,
        "scope_note": (
            "This maps Collector datasets to Replay inputs and joins each Collector run to exact "
            "SQLite row provenance embedded in the Replay report. For OHLCV, a matching latest "
            "capture_run_id proves that newly inserted Collector rows were part of the database-primary "
            "Replay input; when the latest run inserts zero rows, historical SQLite rows are marked "
            "consumed only if all Replay-used SQLite rows reconcile to exact capture-run links. This "
            "does not attribute historical rows to the latest Collector run; API fills cover only missing "
            "timestamps. For historical metrics, exact DB capture linkage is "
            "combined with the metric source-selection audit, matching Collector run ID, and row-count "
            "reconciliation to distinguish rows selected from SQLite from rows shadowed by API-first "
            "timestamp precedence. Only selected SQLite rows are classified as consumed; API-shadowed "
            "rows are explicitly not consumed. Missing or inconsistent selection evidence remains "
            "unproven. Collector freshness is independent of whether previously captured rows were consumed."
        ),
    }


def _replay_input_snapshot(report: dict, spec: dict) -> dict:
    """Read the saved Replay's actual source/coverage record without inferring row linkage."""
    metadata = report.get("metadata") or {}
    summary = report.get("summary") or {}
    if spec.get("kind") == "OHLCV":
        source = (
            ((metadata.get("market_database") or {}).get("ohlcv_source_audit") or {})
            .get(spec.get("input"))
        )
        if not isinstance(source, dict):
            return {"status": "AUDIT_MISSING"}
        missing = source.get("missing_rows_after_fallback")
        merged = source.get("merged_rows")
        expected = source.get("expected_rows")
        if isinstance(missing, int):
            actual_status = "READY" if missing == 0 else "PARTIAL"
        elif str(source.get("api_request_status") or "").upper() == "SUCCESS":
            actual_status = "SOURCE_FETCH_SUCCESS_COVERAGE_UNKNOWN"
        else:
            actual_status = "UNKNOWN"
        return {
            "status": actual_status,
            "source_mode": str(source.get("source_mode") or "UNKNOWN"),
            "api_records_used": source.get("api_records_used"),
            "database_records_used": source.get("database_records_used"),
            "record_count": merged,
            "expected_rows": expected,
            "missing_rows_after_fallback": missing,
        }

    coverage = summary.get("historical_metric_coverage") or {}
    if spec.get("input") == "historical_top_trader_positioning.positions":
        source = (coverage.get("historical_top_trader_positioning") or {}).get("positions")
    elif spec.get("input") == "historical_top_trader_positioning.accounts":
        source = (coverage.get("historical_top_trader_positioning") or {}).get("accounts")
    else:
        source = coverage.get(spec.get("input"))
    if not isinstance(source, dict):
        return {"status": "AUDIT_MISSING"}
    source_audit = source.get("source_audit") or {}
    if isinstance(source_audit, dict) and "request_status" not in source_audit:
        # The parent Top Trader object stores its two endpoint audits by key.
        endpoint_audits = [
            item for item in source_audit.values() if isinstance(item, dict)
        ]
        source_audit = next(
            (item for item in endpoint_audits
             if item.get("endpoint", "").lower().find("position" if spec["input"].endswith("positions") else "account") >= 0),
            {},
        )
    api_used = source.get("api_records_used")
    database_used = source.get("database_records_used")
    if api_used is None:
        api_used = source_audit.get("api_records_used")
    if database_used is None:
        database_used = source_audit.get("database_records_used")
    modes = []
    if api_used is True:
        modes.append("API")
    if database_used is True:
        modes.append("DATABASE")
    return {
        "status": str(source.get("status") or "UNKNOWN").upper(),
        "source_mode": "+".join(modes) if modes else "UNKNOWN",
        "api_records_used": api_used,
        "database_records_used": database_used,
        "record_count": source.get("record_count"),
        "gap_count": source.get("gap_count"),
    }


def build_replay_required_input_coverage_audit(report: dict, collector_audit: dict) -> dict:
    """Compare declared Replay inputs with Collector config, latest run, and saved Replay coverage."""
    try:
        configured = set(MARKET_COLLECTOR.configured_collector_dataset_ids())
        registry_status = "READY"
    except Exception:
        configured = set()
        registry_status = "UNAVAILABLE"

    results = collector_audit.get("dataset_results") or []
    by_dataset = {
        str(item.get("dataset") or "").strip(): item
        for item in results if isinstance(item, dict) and item.get("dataset")
    }
    try:
        relevance_audit = build_collector_dataset_consumption_audit(report, collector_audit)
        relevance_by_dataset = {
            str(item.get("dataset") or "").strip(): item
            for item in relevance_audit.get("datasets") or []
            if isinstance(item, dict) and item.get("dataset")
        }
    except Exception:
        # Keep required-input coverage available even if the optional row-lineage audit is malformed.
        relevance_by_dataset = {}
    start_ms = _timestamp_ms((report.get("metadata") or {}).get("selected_start_utc"))
    end_ms = _timestamp_ms((report.get("metadata") or {}).get("selected_end_utc"))
    range_days = (
        (end_ms - start_ms) / 86400000.0
        if start_ms is not None and end_ms is not None and end_ms >= start_ms else None
    )

    rows = []
    for spec in REPLAY_REQUIRED_INPUT_SPECS:
        conditional = spec.get("max_range_days")
        applicable = not (
            conditional is not None and range_days is not None
            and range_days > float(conditional)
        )
        dataset = spec["dataset"]
        collector_result = by_dataset.get(dataset)
        configured_here = dataset in configured if registry_status == "READY" else None
        replay_snapshot = _replay_input_snapshot(report, spec)

        if not applicable:
            collector_state = "NOT_APPLICABLE_FOR_REPLAY_RANGE"
        elif registry_status != "READY":
            collector_state = "REGISTRY_UNAVAILABLE"
        elif not configured_here:
            collector_state = "NOT_CONFIGURED_IN_COLLECTOR"
        elif collector_result is None:
            collector_state = "CONFIGURED_NOT_RECORDED_IN_LATEST_RUN"
        else:
            status = str(collector_result.get("status") or "UNKNOWN").upper()
            try:
                inserted = int(collector_result.get("inserted") or 0)
            except (TypeError, ValueError, OverflowError):
                inserted = None
            if status in {"UNAVAILABLE", "FAILED"}:
                collector_state = "UNAVAILABLE_IN_LATEST_RUN"
            elif status == "GAP_DETECTED":
                collector_state = "GAP_DETECTED_IN_LATEST_RUN"
            elif inserted is not None and inserted > 0:
                collector_state = "ROWS_INSERTED_THIS_RUN_CONSUMPTION_UNPROVEN"
            elif status == "UP_TO_DATE":
                collector_state = "UP_TO_DATE_NO_NEW_ROWS_THIS_RUN"
            elif status == "NO_NEW_ROWS":
                collector_state = "NO_NEW_ROWS_EXISTING_HISTORY_UNVERIFIED"
            elif status == "READY":
                collector_state = "READY_ZERO_NEW_INSERTS_EXISTING_HISTORY_UNVERIFIED"
            else:
                collector_state = "LATEST_RUN_RESULT_STATUS_UNKNOWN"

        try:
            inserted_rows = (
                int(collector_result.get("inserted") or 0)
                if collector_result is not None else None
            )
        except (TypeError, ValueError, OverflowError):
            inserted_rows = None

        relevance_item = relevance_by_dataset.get(dataset) or {}
        replay_relevance = str(relevance_item.get("replay_relevance") or "UNPROVEN")
        def _nonnegative_int(value):
            try:
                return max(0, int(value or 0))
            except (TypeError, ValueError, OverflowError):
                return 0

        linked_sqlite_rows = _nonnegative_int(
            relevance_item.get("latest_collector_run_linked_sqlite_rows")
        )
        selected_sqlite_rows = _nonnegative_int(
            relevance_item.get("latest_collector_metric_rows_selected_from_database")
        )
        api_shadowed_rows = _nonnegative_int(
            relevance_item.get("latest_collector_metric_rows_shadowed_by_api")
        )
        historical_sqlite_rows = _nonnegative_int(
            relevance_item.get("replay_sqlite_rows_exactly_linked_and_used")
        )
        consumption_evidence = "Not established by exact row-selection evidence"
        if replay_relevance == "EXISTING_SQLITE_HISTORY_EXACTLY_LINKED_AND_CONSUMED_NO_NEW_COLLECTOR_ROWS":
            collector_state = "NO_NEW_COLLECTOR_ROWS_EXISTING_SQLITE_HISTORY_EXACTLY_LINKED_AND_CONSUMED"
            consumption_evidence = (
                f"Collector inserted 0 new rows this run; Replay consumed "
                f"{historical_sqlite_rows} previously captured SQLite rows with exact capture-run lineage"
            )
        elif replay_relevance == "LATEST_COLLECTOR_SQLITE_ROWS_EXACTLY_LINKED_AND_CONSUMED":
            collector_state = "EXACT_SQLITE_ROWS_LINKED_AND_CONSUMED"
            consumption_evidence = f"Exact SQLite lineage: {linked_sqlite_rows} rows consumed"
        elif replay_relevance == "LATEST_COLLECTOR_METRIC_ROWS_PARTIALLY_SELECTED_API_FIRST_PROVEN":
            collector_state = "PARTIALLY_SELECTED_FROM_SQLITE"
            consumption_evidence = (
                f"SQLite selected {selected_sqlite_rows}/{linked_sqlite_rows} linked rows; "
                f"API shadowed {api_shadowed_rows}"
            )
        elif replay_relevance == "LATEST_COLLECTOR_METRIC_ROWS_FULLY_SELECTED_API_FIRST_PROVEN":
            collector_state = "ALL_LINKED_SQLITE_ROWS_SELECTED"
            consumption_evidence = f"SQLite selected all {selected_sqlite_rows} linked rows"
        elif replay_relevance == "LATEST_COLLECTOR_METRIC_ROWS_ALL_API_SHADOWED_NOT_CONSUMED":
            collector_state = "ALL_LINKED_SQLITE_ROWS_SHADOWED_BY_API"
            consumption_evidence = f"API shadowed all {api_shadowed_rows} linked SQLite rows; none selected"
        elif replay_relevance == "API_ONLY_REPLAY_DATABASE_INSERT_NOT_CONSUMED":
            collector_state = "API_ONLY_DATABASE_INSERT_NOT_CONSUMED"
            consumption_evidence = "Replay used API data; this Collector database insert was not consumed"
        elif replay_relevance == "NOT_IN_REPLAY_INPUTS":
            collector_state = "NOT_A_REPLAY_INPUT"
            consumption_evidence = "Dataset is not part of this Replay input set"

        rows.append({
            "input": spec["input"],
            "dataset": dataset,
            "kind": spec["kind"],
            "role": spec["role"],
            "applicable_to_replay": applicable,
            "collector_configured": configured_here,
            "collector_latest_run_status": (
                str(collector_result.get("status") or "UNKNOWN").upper()
                if collector_result is not None else "NOT_RECORDED"
            ),
            "collector_latest_run_inserted_rows": inserted_rows,
            "collector_state": collector_state,
            "collector_replay_relevance": replay_relevance,
            "collector_linked_sqlite_rows": linked_sqlite_rows,
            "collector_sqlite_rows_selected": selected_sqlite_rows,
            "collector_sqlite_rows_shadowed_by_api": api_shadowed_rows,
            "replay_sqlite_rows_exactly_linked_and_used": historical_sqlite_rows,
            "collector_consumption_evidence": consumption_evidence,
            "replay_snapshot_status": (
                replay_snapshot.get("status") if applicable else "NOT_APPLICABLE"
            ),
            "replay_source_mode": replay_snapshot.get("source_mode", "UNKNOWN"),
            "replay_api_records_used": replay_snapshot.get("api_records_used"),
            "replay_database_records_used": replay_snapshot.get("database_records_used"),
            "replay_record_count": replay_snapshot.get("record_count"),
            "replay_expected_rows": replay_snapshot.get("expected_rows"),
            "replay_missing_rows_after_fallback": replay_snapshot.get("missing_rows_after_fallback"),
            "replay_gap_count": replay_snapshot.get("gap_count"),
        })

    applicable_rows = [item for item in rows if item["applicable_to_replay"]]
    replay_ready = sum(1 for item in applicable_rows if item["replay_snapshot_status"] == "READY")
    replay_not_ready = sum(
        1 for item in applicable_rows
        if item["replay_snapshot_status"] not in {"READY", "NOT_APPLICABLE"}
    )
    configured_count = sum(
        1 for item in applicable_rows if item["collector_configured"] is True
    )
    not_configured = sum(
        1 for item in applicable_rows if item["collector_state"] == "NOT_CONFIGURED_IN_COLLECTOR"
    )
    collector_unavailable = sum(
        1 for item in applicable_rows
        if item["collector_state"] in {"UNAVAILABLE_IN_LATEST_RUN", "GAP_DETECTED_IN_LATEST_RUN"}
    )
    run_record_missing = sum(
        1 for item in applicable_rows
        if item["collector_state"] == "CONFIGURED_NOT_RECORDED_IN_LATEST_RUN"
    )
    return {
        "version": REPLAY_INPUT_COVERAGE_SCHEMA,
        "status": "READY" if replay_not_ready == 0 else "PARTIAL_REPLAY_INPUT_COVERAGE",
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "registry_status": registry_status,
        "replay_range_days": round(range_days, 4) if range_days is not None else None,
        "input_count": len(rows),
        "applicable_input_count": len(applicable_rows),
        "replay_ready_input_count": replay_ready,
        "replay_not_ready_input_count": replay_not_ready,
        "collector_configured_input_count": configured_count,
        "collector_not_configured_input_count": not_configured,
        "collector_unavailable_input_count": collector_unavailable,
        "collector_missing_latest_run_record_count": run_record_missing,
        "inputs": rows,
        "scope_note": (
            "The registry reflects configured Collector datasets, not successful collection. "
            "Collector inserted counts describe this run only; UP_TO_DATE/NO_NEW_ROWS do not mean "
            "the archive is empty. Collector state is cross-checked against the dataset-level Replay "
            "consumption audit: exact linkage for newly inserted OHLCV rows is tied to the "
            "latest capture run; when this run inserts zero rows, existing OHLCV SQLite history is "
            "marked consumed only if every Replay-used SQLite row has a matching exact capture-run "
            "link and row counts reconcile. Historical consumption is not attributed to the latest "
            "Collector run. Metric rows are classified as fully selected, partially selected, or "
            "shadowed by API only when the matching capture run and row-selection reconciliation pass. "
            "Linked/selected row counts are not assumed to equal Collector inserted counts. Missing or inconsistent "
            "evidence stays unproven. Replay source status comes from the saved Replay snapshot. "
            "The 1M execution input applies only to Replay ranges of 45 days or less. This audit is "
            "diagnostic only and does not alter V2 Entry/SL/TP authority."
        ),
    }


def build_replay_required_input_coverage_table(audit: dict) -> str:
    audit = audit if isinstance(audit, dict) else {}
    rows = audit.get("inputs") or []
    if not rows:
        return (
            '<h3>Replay required-input coverage · ' + REPLAY_INPUT_COVERAGE_SCHEMA
            + '</h3><p>Unavailable</p>'
        )
    table_rows = []
    for item in rows:
        applicable = bool(item.get("applicable_to_replay"))
        collector_state = str(item.get("collector_state") or "UNKNOWN")
        replay_status = str(item.get("replay_snapshot_status") or "UNKNOWN")
        table_rows.append(
            "<tr><td>" + escape(str(item.get("input") or "UNKNOWN")) + "</td>"
            + "<td>" + escape(str(item.get("role") or "UNKNOWN")) + "</td>"
            + "<td>" + escape(collector_state) + "</td>"
            + "<td>" + escape(str(item.get("collector_consumption_evidence") or "Not established")) + "</td>"
            + "<td>" + escape(str(item.get("collector_latest_run_status") or "UNKNOWN"))
            + " / inserted " + escape(str(item.get("collector_latest_run_inserted_rows")))
            + "</td><td>" + escape(replay_status) + " / "
            + escape(str(item.get("replay_source_mode") or "UNKNOWN")) + "</td></tr>"
        )
    return (
        '<h3>Replay required-input coverage · ' + REPLAY_INPUT_COVERAGE_SCHEMA
        + ' · ' + escape(str(audit.get("status") or "UNAVAILABLE")) + '</h3>'
        + '<p>Replay ready: ' + str(int(audit.get("replay_ready_input_count") or 0))
        + '/' + str(int(audit.get("applicable_input_count") or 0))
        + ' · Collector configured: ' + str(int(audit.get("collector_configured_input_count") or 0))
        + ' · Collector not configured: ' + str(int(audit.get("collector_not_configured_input_count") or 0))
        + ' · Collector unavailable: ' + str(int(audit.get("collector_unavailable_input_count") or 0))
        + ' · Missing latest-run records: ' + str(int(audit.get("collector_missing_latest_run_record_count") or 0))
        + '</p><table><thead><tr><th>Replay input</th><th>Role</th>'
        + '<th>Collector state</th><th>SQLite / Replay evidence</th><th>Latest collector run</th>'
        + '<th>Saved Replay</th></tr></thead><tbody>'
        + "".join(table_rows) + '</tbody></table>'
        + '<p>' + escape(str(audit.get("scope_note") or "")) + '</p>'
    )



def build_collector_freshness_panel(audit: dict) -> str:
    """Render an explicit HTML panel; dataset names and runner metadata are escaped."""
    status = escape(str(audit.get("status") or "UNAVAILABLE"))
    captured = escape(str(audit.get("captured_at_utc") or "unknown"))
    age = audit.get("age_minutes")
    age_text = "unknown" if age is None else f"{float(age):.1f} min"
    failed = audit.get("failed_datasets") or []
    failed_text = ", ".join(escape(str(item)) for item in failed) if failed else "none"
    patterns = audit.get("failure_pattern_counts") or {}
    pattern_text = ", ".join(
        f"{escape(str(key))}: {escape(str(value))}"
        for key, value in sorted(patterns.items())
    ) if patterns else "none"
    run_id = escape(str(audit.get("action_run_id") or "unavailable"))
    record_source = escape(str(audit.get("collector_record_source") or "UNKNOWN"))
    runtime = audit.get("runtime") or {}
    runner = escape(str(runtime.get("runner_environment") or "unknown"))
    note = escape(str(audit.get("scope_note") or ""))
    dataset_results_recorded = audit.get("dataset_results_recorded") is True
    if dataset_results_recorded:
        dataset_results = audit.get("dataset_results") or []
        if dataset_results:
            ingestion_text = " · ".join(
                escape(str(item.get("dataset") or "UNKNOWN"))
                + ": " + escape(str(item.get("status") or "UNKNOWN"))
                + ", inserted " + str(int(item.get("inserted") or 0))
                for item in dataset_results if isinstance(item, dict)
            )
        else:
            ingestion_text = "No per-dataset results were present in this collector run."
    else:
        ingestion_text = "Per-dataset insert counts were not recorded by this collector version."
    restored = audit.get("restored_months") or []
    restored_text = ", ".join(escape(str(item)) for item in restored) if restored else "none"
    relevance_audit = audit.get("replay_dataset_relevance_audit") or {}
    relevance_rows = relevance_audit.get("datasets") or []
    relevance_text = " · ".join(
        escape(str(item.get("dataset") or "UNKNOWN")) + ": "
        + escape(str(item.get("replay_relevance") or "UNKNOWN"))
        + " (Replay source: " + escape(str(item.get("replay_source_key") or "none"))
        + " · exact linked SQLite rows: "
        + str(int(item.get("latest_collector_run_linked_sqlite_rows") or 0)) + ")"
        for item in relevance_rows if isinstance(item, dict)
    ) if relevance_rows else "Unavailable"
    return (
        COLLECTOR_PANEL_START
        + '<p id="collectorFreshnessSummary"><strong>Status: ' + status + '</strong>'
        + ' · Captured: ' + captured + ' · Age at render: ' + age_text
        + ' · Record source: ' + record_source
        + ' · Stale threshold: 90 min · Failed datasets: '
        + str(int(audit.get("failed_dataset_count") or 0)) + '</p>'
        + '<p>Runner: ' + runner + ' · GitHub Actions run: ' + run_id + '</p>'
        + '<p>Failed dataset list: ' + failed_text + '</p>'
        + '<p>API failure patterns: ' + pattern_text + '</p>'
        + '<p>Inserted rows total: ' + str(int(audit.get("inserted_row_count") or 0))
        + ' · Restored months: ' + restored_text + '</p>'
        + '<p>Per-dataset ingestion: ' + ingestion_text + '</p>'
        + '<p>Replay input relevance: ' + relevance_text + '</p>'
        + build_replay_required_input_coverage_table(
            audit.get("replay_required_input_coverage_audit") or {}
        )
        + '<p>' + note + '</p>'
        + COLLECTOR_PANEL_END
    )


def build_csv_ohlc_integrity_audit(report: dict, csv_text: str) -> dict:
    """Validate the complete Replay 15m CSV timeline without any chart dependency."""
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\\ufeff")))
    rows = list(reader)
    required = ("time_utc", "replay_open", "replay_high", "replay_low", "replay_close")
    fields = list(reader.fieldnames or [])
    missing_columns = [name for name in required if name not in fields]
    invalid_timestamp_rows = 0
    invalid_ohlc_rows = 0
    duplicate_timestamps = 0
    out_of_order_rows = 0
    price_close_mismatches = 0
    timestamps = []
    seen = set()
    previous = None
    interval_ms = 15 * 60 * 1000
    gap_count = 0
    missing_interval_count = 0
    largest_gap_ms = 0
    mismatch_samples = []

    def audit_number(value):
        try:
            parsed = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return parsed if math.isfinite(parsed) else None

    for row_index, row in enumerate(rows, start=2):
        time_ms = _timestamp_ms(row.get("time_utc"))
        if time_ms is None:
            invalid_timestamp_rows += 1
        else:
            timestamps.append(time_ms)
            if time_ms in seen:
                duplicate_timestamps += 1
            seen.add(time_ms)
            if previous is not None:
                if time_ms < previous:
                    out_of_order_rows += 1
                elif time_ms > previous:
                    delta = time_ms - previous
                    if delta > interval_ms:
                        gap_count += 1
                        missing_interval_count += max(0, (delta // interval_ms) - 1)
                        largest_gap_ms = max(largest_gap_ms, delta)
            previous = time_ms

        try:
            values = [float(row[name]) for name in required[1:]]
            open_price, high, low, close = values
            valid = (
                all(math.isfinite(value) for value in values)
                and low > 0
                and high >= max(open_price, close, low)
                and low <= min(open_price, close)
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            valid = False
            close = None
        if not valid:
            invalid_ohlc_rows += 1
            if len(mismatch_samples) < 5:
                mismatch_samples.append({"row": row_index, "time_utc": row.get("time_utc"), "reason": "INVALID_OR_MISSING_OHLC"})
        price_value = audit_number(row.get("price"))
        if close is not None and price_value is not None and not math.isclose(price_value, close, rel_tol=0.0, abs_tol=1e-8):
            price_close_mismatches += 1
            if len(mismatch_samples) < 5:
                mismatch_samples.append({"row": row_index, "time_utc": row.get("time_utc"), "reason": "PRICE_DOES_NOT_MATCH_REPLAY_CLOSE", "price": price_value, "close": close})

    summary = report.get("summary") or {}
    try:
        replay_bar_count = int(summary.get("replay_bars_15m"))
    except (TypeError, ValueError, OverflowError):
        replay_bar_count = None

    unique_count = len(seen)
    checks = {
        "required_ohlc_columns_present": not missing_columns,
        "all_timestamps_parse": invalid_timestamp_rows == 0,
        "timestamps_unique": duplicate_timestamps == 0,
        "timestamps_chronological": out_of_order_rows == 0,
        "ohlc_values_valid": invalid_ohlc_rows == 0,
        "price_matches_replay_close": price_close_mismatches == 0,
        "json_replay_bar_count_matches_csv": replay_bar_count == len(rows),
    }
    failed = [name for name, passed in checks.items() if not passed]
    first_ms = min(timestamps) if timestamps else None
    last_ms = max(timestamps) if timestamps else None
    return {
        "version": "CSV_OHLC_INTEGRITY_AUDIT_1.0",
        "status": "PASS" if not failed else "DEGRADED",
        "diagnostic_only": True,
        "method": "FULL_REPLAY_CSV_TIMESTAMP_OHLC_PRICE_AND_ROW_COUNT_VALIDATION",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "decision_engine_v2_changed": False,
        "timeframe": "15m",
        "expected_interval_ms": interval_ms,
        "row_count": len(rows),
        "unique_timestamp_count": unique_count,
        "duplicate_timestamp_count": duplicate_timestamps,
        "invalid_timestamp_row_count": invalid_timestamp_rows,
        "out_of_order_row_count": out_of_order_rows,
        "invalid_ohlc_row_count": invalid_ohlc_rows,
        "price_close_mismatch_count": price_close_mismatches,
        "gap_count": gap_count,
        "missing_15m_interval_count": missing_interval_count,
        "largest_gap_ms": largest_gap_ms,
        "json_replay_bar_count": replay_bar_count,
        "first_time_utc": datetime.fromtimestamp(first_ms / 1000, timezone.utc).isoformat() if first_ms is not None else None,
        "last_time_utc": datetime.fromtimestamp(last_ms / 1000, timezone.utc).isoformat() if last_ms is not None else None,
        "missing_columns": missing_columns,
        "checks": checks,
        "failed_checks": failed,
        "mismatch_samples": mismatch_samples,
        "gap_semantics": "Gaps are reported, not automatically treated as corruption; they may reflect unavailable source candles.",
        "limitations": [
            "This validates internal CSV consistency, not independent exchange authenticity.",
            "It does not prove local database row lineage or historical order fills.",
            "Missing 15m intervals are reported separately and require source-coverage review.",
        ],
    }


def _self_test_csv_ohlc_integrity_audit() -> None:
    header = "time_utc,price,replay_open,replay_high,replay_low,replay_close\n"
    row1 = "2026-11-24T00:14:59.999+00:00,103,100,105,98,103\n"
    row2 = "2026-11-24T00:29:59.999+00:00,104,103,106,99,104\n"
    report = {"summary": {"replay_bars_15m": 2}}
    good = build_csv_ohlc_integrity_audit(report, header + row1 + row2)
    assert good["status"] == "PASS", good
    assert good["row_count"] == 2 and good["missing_15m_interval_count"] == 0
    bad = build_csv_ohlc_integrity_audit(
        report,
        header + row1 + "2026-11-24T00:44:59.999+00:00,999,103,102,99,104\n",
    )
    assert bad["status"] == "DEGRADED", bad
    assert bad["price_close_mismatch_count"] == 1
    assert bad["missing_15m_interval_count"] == 1
    assert bad["invalid_ohlc_row_count"] == 1


PEAK_TROUGH_ACCURACY_SCHEMA = "PEAK_TROUGH_ACCURACY_AUDIT_1.0"


def _peak_trough_time_ms(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            parsed = float(value)
            return int(parsed) if math.isfinite(parsed) else None
        except (TypeError, ValueError, OverflowError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000.0)
    except (TypeError, ValueError, OverflowError):
        return None


def _peak_trough_number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _peak_trough_iso(ms):
    return datetime.fromtimestamp(ms / 1000.0, timezone.utc).isoformat() if ms is not None else None


def _peak_trough_outcome_bucket(value):
    value = str(value or "UNKNOWN").upper()
    if value == "TP2_REACHED_AFTER_TP1":
        return "TP2"
    if value in {"TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON", "TP1_REACHED"}:
        return "TP1_ONLY"
    if value == "TP1_THEN_STOP_BEFORE_TP2":
        return "TP1_THEN_STOP"
    if value == "STOP_BEFORE_TP1":
        return "STOP_BEFORE_TP1"
    if "AMBIGUOUS" in value:
        return "AMBIGUOUS"
    return "UNRESOLVED"


def build_peak_trough_accuracy_audit(report: dict) -> dict:
    """Compare as-of reversal candidates with future-confirmed 4H Major pivot labels.

    Only candidates strictly earlier than pivot_time count as early detections.
    Future pivot labels are retrospective only and never enter Decision Engine V2.
    """
    summary = report.get("summary") or {}
    events = report.get("events") or []
    if not isinstance(events, list):
        events = []

    alert_window_ms = 6 * 60 * 60 * 1000
    candidate_window_ms = 24 * 60 * 60 * 1000
    pivots = []

    for event in events:
        if not isinstance(event, dict) or event.get("event_type") != "4H_SWING_CONFIRMED":
            continue
        swing = event.get("swing") if isinstance(event.get("swing"), dict) else {}
        layer = str(swing.get("layer") or event.get("state") or "").upper()
        pivot_type = str(swing.get("type") or event.get("direction") or "").upper()
        if layer != "MAJOR" or pivot_type not in {"HIGH", "LOW"}:
            continue
        pivot_ms = _peak_trough_time_ms(swing.get("pivot_time_ms") or event.get("pivot_time_utc"))
        confirmed_ms = _peak_trough_time_ms(
            swing.get("confirmed_at_ms") or event.get("pivot_confirmed_at_utc") or event.get("time_utc")
        )
        price = _peak_trough_number(swing.get("price"))
        atr = _peak_trough_number(swing.get("atr_at_pivot"))
        if pivot_ms is None or confirmed_ms is None or price is None or price <= 0:
            continue
        pivots.append({
            "swing_id": str(swing.get("swing_id") or event.get("swing_id") or f"4H:{pivot_type}:{pivot_ms}"),
            "type": pivot_type,
            "side": "LONG" if pivot_type == "LOW" else "SHORT",
            "role": str(swing.get("role") or "MAJOR_TURN_" + pivot_type),
            "pivot_time_ms": pivot_ms,
            "confirmed_at_ms": confirmed_ms,
            "pivot_price": price,
            "atr_at_pivot": atr if atr is not None and atr > 0 else None,
        })
    pivots.sort(key=lambda item: (item["pivot_time_ms"], item["swing_id"]))

    raw_cases = summary.get("entry_decision_ohlc_execution_audit_cases")
    if not isinstance(raw_cases, list):
        execution = summary.get("entry_decision_ohlc_execution_audit") or {}
        raw_cases = execution.get("cases") or []

    candidate_map = {}
    for item in raw_cases if isinstance(raw_cases, list) else []:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "").upper()
        side = str(item.get("side") or "").upper()
        setup_id = str(item.get("setup_id") or "").strip()
        candidate_ms = _peak_trough_time_ms(item.get("candidate_time_ms"))
        if candidate_ms is None:
            candidate_ms = _peak_trough_time_ms(item.get("candidate_time_utc"))
        price = _peak_trough_number(item.get("candidate_price"))
        if source not in {"REVERSAL_EARLY", "REVERSAL_CONFIRMED"}:
            continue
        if not setup_id or side not in {"LONG", "SHORT"} or candidate_ms is None or price is None or price <= 0:
            continue
        record = {
            "setup_id": setup_id,
            "source": source,
            "side": side,
            "candidate_time_ms": candidate_ms,
            "candidate_price": price,
            "entry_time_ms": _peak_trough_time_ms(item.get("entry_time_ms")) or _peak_trough_time_ms(item.get("entry_time_utc")),
            "entry_price": _peak_trough_number(item.get("estimated_fill_price")),
            "outcome": str(item.get("outcome") or "UNKNOWN"),
        }
        previous = candidate_map.get(setup_id)
        if previous is None or candidate_ms < previous["candidate_time_ms"]:
            candidate_map[setup_id] = record
    candidates = list(candidate_map.values())

    # Separate same-direction early warnings from actual near-pivot detections.
    directional_candidates_by_pivot = {}
    near_pairs = []
    for pivot in pivots:
        directional = []
        for candidate in candidates:
            lead_ms = pivot["pivot_time_ms"] - candidate["candidate_time_ms"]
            if candidate["side"] != pivot["side"] or not (0 < lead_ms <= candidate_window_ms):
                continue
            distance_abs = abs(candidate["candidate_price"] - pivot["pivot_price"])
            distance_pct = distance_abs / pivot["pivot_price"] * 100.0
            distance_atr = distance_abs / pivot["atr_at_pivot"] if pivot["atr_at_pivot"] else None
            pair = {"swing_id": pivot["swing_id"], "setup_id": candidate["setup_id"],
                    "distance_pct": distance_pct, "distance_atr": distance_atr, "lead_ms": lead_ms}
            directional.append((pair, candidate))
            if distance_atr is not None and distance_atr <= 1.0:
                near_pairs.append(pair)
        directional.sort(key=lambda item: (
            item[0]["distance_atr"] if item[0]["distance_atr"] is not None else float("inf"),
            item[0]["lead_ms"], item[1]["setup_id"]))
        directional_candidates_by_pivot[pivot["swing_id"]] = directional

    near_pairs.sort(key=lambda item: (
        item["distance_atr"], item["lead_ms"], item["swing_id"], item["setup_id"]))
    pivot_map = {item["swing_id"]: item for item in pivots}
    candidate_by_id = {item["setup_id"]: item for item in candidates}
    matched_pivots, matched_candidates = set(), set()
    for pair in near_pairs:
        swing_id, setup_id = pair["swing_id"], pair["setup_id"]
        if swing_id in matched_pivots or setup_id in matched_candidates:
            continue
        pivot, candidate = pivot_map[swing_id], candidate_by_id[setup_id]
        pivot["near_pivot_candidate_match"] = {
            "setup_id": setup_id, "source": candidate["source"],
            "candidate_time_utc": _peak_trough_iso(candidate["candidate_time_ms"]),
            "candidate_price": candidate["candidate_price"],
            "lead_minutes": round(pair["lead_ms"] / 60000.0, 3),
            "distance_pct": round(pair["distance_pct"], 4),
            "distance_atr": round(pair["distance_atr"], 4),
            "entry_time_utc": _peak_trough_iso(candidate["entry_time_ms"]),
            "entry_price": candidate["entry_price"], "outcome": candidate["outcome"],
            "outcome_bucket": _peak_trough_outcome_bucket(candidate["outcome"]),
        }
        matched_pivots.add(swing_id)
        matched_candidates.add(setup_id)

    for pivot in pivots:
        pivot_ms = pivot["pivot_time_ms"]
        side = pivot["side"]
        alerts = []
        setups = {}
        late_candidates = [
            item for item in candidates
            if item["side"] == side and pivot_ms <= item["candidate_time_ms"] <= pivot["confirmed_at_ms"]
        ]
        for event in events:
            if not isinstance(event, dict) or str(event.get("direction") or "").upper() != side:
                continue
            event_ms = _peak_trough_time_ms(event.get("time_utc") or event.get("timestamp_utc"))
            if event_ms is None:
                continue
            if event.get("event_type") == "REVERSAL_PRE_ALERT":
                lead_ms = pivot_ms - event_ms
                if 0 < lead_ms <= alert_window_ms:
                    alerts.append({
                        "time_ms": event_ms,
                        "state": str(event.get("state") or "UNKNOWN"),
                    })
            elif event.get("event_type") == "REVERSAL_SETUP":
                lead_ms = pivot_ms - event_ms
                setup_id = str(event.get("setup_id") or "").strip()
                if setup_id and 0 < lead_ms <= candidate_window_ms:
                    prior = setups.get(setup_id)
                    if prior is None or event_ms > prior["time_ms"]:
                        setups[setup_id] = {
                            "time_ms": event_ms,
                            "signal": str(event.get("signal") or "UNKNOWN"),
                            "early_state": str(event.get("early_state") or event.get("early_structural_state") or "UNKNOWN"),
                            "confirmed_state": str(event.get("confirmed_state") or "UNKNOWN"),
                        }

        alerts.sort(key=lambda item: item["time_ms"])
        setup_records = list(setups.values())
        ready_setups = [
            item for item in setup_records
            if any(token in (item["early_state"] + " " + item["confirmed_state"]).upper()
                   for token in ("READY", "ARMED", "WAIT_RETEST", "WAIT_LIVE_PRICE"))
        ]
        directional = directional_candidates_by_pivot.get(pivot["swing_id"], [])
        nearest_directional = directional[0] if directional else None
        near_match = pivot.get("near_pivot_candidate_match")
        if near_match:
            detection_class = "NEAR_PIVOT_ENTRY_CANDIDATE_BEFORE_PIVOT"
        elif directional:
            detection_class = "DIRECTIONAL_CANDIDATE_BEFORE_PIVOT"
        elif ready_setups:
            detection_class = "READY_SETUP_BEFORE_PIVOT"
        elif setup_records:
            detection_class = "SETUP_ONLY_BEFORE_PIVOT"
        elif alerts:
            detection_class = "PRE_ALERT_ONLY"
        else:
            detection_class = "NO_PRIOR_REVERSAL_SIGNAL"

        nearest_directional_record = None
        if nearest_directional:
            pair, candidate = nearest_directional
            nearest_directional_record = {
                "setup_id": candidate["setup_id"], "source": candidate["source"],
                "candidate_time_utc": _peak_trough_iso(candidate["candidate_time_ms"]),
                "candidate_price": candidate["candidate_price"],
                "lead_minutes": round(pair["lead_ms"] / 60000.0, 3),
                "distance_pct": round(pair["distance_pct"], 4),
                "distance_atr": round(pair["distance_atr"], 4) if pair["distance_atr"] is not None else None,
                "outcome": candidate["outcome"],
                "outcome_bucket": _peak_trough_outcome_bucket(candidate["outcome"]),
            }

        pivot.update({
            "pivot_time_utc": _peak_trough_iso(pivot_ms),
            "confirmed_at_utc": _peak_trough_iso(pivot["confirmed_at_ms"]),
            "confirmation_delay_minutes": round((pivot["confirmed_at_ms"] - pivot_ms) / 60000.0, 3),
            "prior_alert_event_count_6h": len(alerts),
            "prior_strong_alert_count_6h": sum(1 for item in alerts if item["state"] == "PRE_REVERSAL_ALERT"),
            "first_prior_alert_utc": _peak_trough_iso(alerts[0]["time_ms"]) if alerts else None,
            "last_prior_alert_utc": _peak_trough_iso(alerts[-1]["time_ms"]) if alerts else None,
            "prior_setup_instance_count_24h": len(setup_records),
            "prior_ready_setup_instance_count_24h": len(ready_setups),
            "prior_setup_signals": sorted({item["signal"] for item in setup_records}),
            "late_candidate_between_pivot_and_confirmation_count": len(late_candidates),
            "prior_directional_candidate_count_24h": len(directional),
            "nearest_prior_directional_candidate": nearest_directional_record,
            "detection_class": detection_class,
            "near_pivot_candidate_match": near_match,
        })

    def summarize(items):
        matched = [item for item in items if item.get("near_pivot_candidate_match")]
        directional = [item for item in items if item.get("prior_directional_candidate_count_24h", 0) > 0]
        leads = [item["near_pivot_candidate_match"]["lead_minutes"] for item in matched]
        distances = [
            item["near_pivot_candidate_match"]["distance_atr"]
            for item in matched if item["near_pivot_candidate_match"]["distance_atr"] is not None
        ]

        def median(values):
            ordered = sorted(values)
            if not ordered:
                return None
            middle = len(ordered) // 2
            if len(ordered) % 2:
                return ordered[middle]
            return (ordered[middle - 1] + ordered[middle]) / 2.0

        buckets = {
            "WITHIN_0_5_ATR": 0, "0_5_TO_1_ATR": 0, "1_TO_2_ATR": 0,
            "OVER_2_ATR": 0, "ATR_UNAVAILABLE": 0,
        }
        outcomes = {}
        for item in matched:
            match = item["near_pivot_candidate_match"]
            distance = match["distance_atr"]
            if distance is None:
                buckets["ATR_UNAVAILABLE"] += 1
            elif distance <= 0.5:
                buckets["WITHIN_0_5_ATR"] += 1
            elif distance <= 1.0:
                buckets["0_5_TO_1_ATR"] += 1
            elif distance <= 2.0:
                buckets["1_TO_2_ATR"] += 1
            else:
                buckets["OVER_2_ATR"] += 1
            bucket = match["outcome_bucket"]
            outcomes[bucket] = outcomes.get(bucket, 0) + 1
        return {
            "pivot_count": len(items),
            "near_pivot_entry_candidate_before_pivot_count": len(matched),
            "prior_directional_candidate_pivot_count": len(directional),
            "directional_but_not_near_pivot_count": sum(1 for item in directional if not item.get("near_pivot_candidate_match")),
            "ready_setup_before_pivot_count": sum(1 for item in items if item["prior_ready_setup_instance_count_24h"] > 0),
            "setup_only_before_pivot_count": sum(1 for item in items if item["detection_class"] == "SETUP_ONLY_BEFORE_PIVOT"),
            "pre_alert_only_count": sum(1 for item in items if item["detection_class"] == "PRE_ALERT_ONLY"),
            "no_prior_signal_count": sum(1 for item in items if item["detection_class"] == "NO_PRIOR_REVERSAL_SIGNAL"),
            "late_candidate_before_confirmation_count": sum(1 for item in items if item["late_candidate_between_pivot_and_confirmation_count"] > 0),
            "median_candidate_lead_minutes": round(median(leads), 3) if leads else None,
            "median_candidate_distance_atr": round(median(distances), 4) if distances else None,
            "candidate_distance_buckets": buckets,
            "matched_candidate_outcomes": outcomes,
        }

    by_side = {
        side: summarize([item for item in pivots if item["side"] == side])
        for side in ("LONG", "SHORT")
    }
    by_role = {
        role: summarize([item for item in pivots if item["role"] == role])
        for role in sorted({item["role"] for item in pivots})
    }
    unmatched = [item for item in candidates if item["setup_id"] not in matched_candidates]
    return {
        "version": PEAK_TROUGH_ACCURACY_SCHEMA,
        "status": "READY" if pivots else "NO_MAJOR_PIVOTS",
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "pivot_source": "CONFIRMED_4H_MAJOR_SWING_EVENTS",
        "candidate_source": "V2_OHLC_EXECUTION_AUDIT_REVERSAL_EARLY_AND_CONFIRMED",
        "pivot_count": len(pivots),
        "reversal_candidate_count": len(candidates),
        "matched_candidate_count": len(matched_candidates),
        "unmatched_candidate_count": len(unmatched),
        "near_pivot_candidate_match_count": len(matched_candidates),
        "pivots_with_near_pivot_candidate_count": len(matched_pivots),
        "near_pivot_coverage_pct": round(100.0 * len(matched_pivots) / len(pivots), 2) if pivots else None,
        "candidate_to_near_pivot_match_rate_pct": round(100.0 * len(matched_candidates) / len(candidates), 2) if candidates else None,
        "candidate_lookback_hours": 24,
        "near_pivot_max_distance_atr": 1.0,
        "pre_alert_lookback_hours": 6,
        "by_side": by_side,
        "by_role": by_role,
        "pivots": pivots,
        "unmatched_candidate_samples": [
            {
                "setup_id": item["setup_id"], "side": item["side"], "source": item["source"],
                "candidate_time_utc": _peak_trough_iso(item["candidate_time_ms"]),
                "candidate_price": item["candidate_price"], "outcome": item["outcome"],
            }
            for item in unmatched[:30]
        ],
        "lookahead_policy": (
            "A prior candidate counts only when candidate_time_ms is strictly earlier than pivot_time_ms. "
            "Entry time is not substituted for candidate time. Future-confirmed 4H pivots are retrospective "
            "labels only and never enter live candidate generation or Decision Engine V2."
        ),
        "interpretation_limits": [
            "Directional candidates within 24 hours are reported separately from near-pivot candidates; only candidates within 1.0 ATR count as near-pivot matches.",
            "A near-pivot match is descriptive, not proof that the candidate was caused by the pivot.",
            "Only selected V2 reversal candidates with an OHLC execution-audit case count as Entry candidates; pre-alert and setup events are reported separately.",
            "The 24-hour candidate and 6-hour pre-alert windows are provisional and require testing across additional Replay periods.",
            "Candidate outcomes are retrospective OHLC touch classifications, not verified exchange fills or realized PnL.",
            "Major Structure Break pivots are separated by role from Major Turn pivots; they are not necessarily clean reversal extrema.",
        ],
    }


def _self_test_peak_trough_accuracy_audit() -> None:
    base = 1767225600000
    low_time = base + 12 * 60 * 60 * 1000
    high_time = base + 36 * 60 * 60 * 1000

    def iso(ms):
        return datetime.fromtimestamp(ms / 1000.0, timezone.utc).isoformat()

    sample = {
        "summary": {
            "entry_decision_ohlc_execution_audit_cases": [
                {
                    "setup_id": "REVERSAL:LONG:1", "source": "REVERSAL_EARLY", "side": "LONG",
                    "candidate_time_ms": low_time - 15 * 60 * 1000, "candidate_price": 98,
                    "outcome": "TP2_REACHED_AFTER_TP1",
                },
                {
                    "setup_id": "REVERSAL:SHORT:FAR", "source": "REVERSAL_EARLY", "side": "SHORT",
                    "candidate_time_ms": high_time - 30 * 60 * 1000, "candidate_price": 140,
                    "outcome": "STOP_BEFORE_TP1",
                },
            ]
        },
        "events": [
            {
                "event_type": "4H_SWING_CONFIRMED", "state": "MAJOR", "direction": "LOW",
                "swing": {
                    "swing_id": "LOW_TEST", "type": "LOW", "layer": "MAJOR", "role": "MAJOR_TURN_LOW",
                    "pivot_time_ms": low_time, "confirmed_at_ms": low_time + 8 * 60 * 60 * 1000,
                    "price": 100, "atr_at_pivot": 4,
                },
            },
            {
                "event_type": "4H_SWING_CONFIRMED", "state": "MAJOR", "direction": "HIGH",
                "swing": {
                    "swing_id": "HIGH_TEST", "type": "HIGH", "layer": "MAJOR", "role": "MAJOR_TURN_HIGH",
                    "pivot_time_ms": high_time, "confirmed_at_ms": high_time + 8 * 60 * 60 * 1000,
                    "price": 120, "atr_at_pivot": 5,
                },
            },
            {
                "event_type": "REVERSAL_PRE_ALERT", "direction": "LONG", "state": "PRE_REVERSAL_ALERT",
                "time_utc": iso(low_time - 30 * 60 * 1000), "price": 99,
            },
            {
                "event_type": "REVERSAL_SETUP", "direction": "LONG", "setup_id": "LONG_TEST",
                "time_utc": iso(low_time - 20 * 60 * 1000), "early_state": "EARLY_ENTRY_ARMED",
                "confirmed_state": "WAIT_CONFIRMATION", "signal": "BULLISH_SPRING_CANDIDATE",
            },
            {
                "event_type": "REVERSAL_PRE_ALERT", "direction": "SHORT", "state": "PRE_REVERSAL_ALERT",
                "time_utc": iso(high_time - 25 * 60 * 1000), "price": 119,
            },
            {
                "event_type": "REVERSAL_SETUP", "direction": "SHORT", "setup_id": "SHORT_TEST",
                "time_utc": iso(high_time - 10 * 60 * 1000), "early_state": "EARLY_ENTRY_WAIT_RETEST",
                "confirmed_state": "WAIT_CONFIRMATION", "signal": "BEARISH_RESISTANCE_REJECTION",
            },
            {
                "event_type": "REVERSAL_PRE_ALERT", "direction": "LONG", "state": "PRE_REVERSAL_ALERT",
                "time_utc": iso(low_time + 5 * 60 * 1000), "price": 100,
            },
        ],
    }
    audit = build_peak_trough_accuracy_audit(sample)
    assert audit["status"] == "READY", audit
    assert audit["pivot_count"] == 2, audit
    low = next(item for item in audit["pivots"] if item["swing_id"] == "LOW_TEST")
    high = next(item for item in audit["pivots"] if item["swing_id"] == "HIGH_TEST")
    assert low["detection_class"] == "NEAR_PIVOT_ENTRY_CANDIDATE_BEFORE_PIVOT", low
    assert low["near_pivot_candidate_match"]["outcome_bucket"] == "TP2", low
    assert low["prior_alert_event_count_6h"] == 1, low
    assert low["prior_ready_setup_instance_count_24h"] == 1, low
    assert high["detection_class"] == "DIRECTIONAL_CANDIDATE_BEFORE_PIVOT", high
    assert high["near_pivot_candidate_match"] is None, high
    assert high["nearest_prior_directional_candidate"]["distance_atr"] == 4.0, high
    assert high["prior_alert_event_count_6h"] == 1, high
    assert audit["by_side"]["LONG"]["near_pivot_entry_candidate_before_pivot_count"] == 1
    assert audit["by_side"]["SHORT"]["ready_setup_before_pivot_count"] == 1
    assert audit["by_side"]["SHORT"]["prior_directional_candidate_pivot_count"] == 1
    assert audit["by_side"]["SHORT"]["directional_but_not_near_pivot_count"] == 1







REVERSAL_QUALITY_GATE_SCHEMA = "REVERSAL_QUALITY_GATE_SHADOW_1.0"
REVERSAL_ENTRY_STAGE_RESEARCH_SCHEMA = "REVERSAL_ENTRY_STAGE_RESEARCH_1.0"
REVERSAL_GATE_OUTCOME_SEPARATION_SCHEMA = "REVERSAL_GATE_OUTCOME_SEPARATION_1.0"
EARLY_REVERSAL_STOP_CAUSE_SCHEMA = "EARLY_REVERSAL_STOP_CAUSE_1.0"
EARLY_REVERSAL_CANDIDATE_DISCRIMINATOR_SCHEMA = "EARLY_REVERSAL_LOW_PROGRESS_VS_TP1_1.0"
REVERSAL_QUALITY_GATE_PANEL_START = '<div class="panel" id="reversalQualityGatePanel">'
REVERSAL_QUALITY_GATE_PANEL_END = "<!-- END REVERSAL QUALITY GATE SHADOW -->"


def _reversal_gate_parse_datetime_ms(value) -> int | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        text = value.strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


def _reversal_gate_number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _reversal_gate_flag(value) -> str:
    if value is True:
        return "TRUE"
    if value is False:
        return "FALSE"
    text = str(value or "").strip().upper()
    return text if text in {"TRUE", "FALSE"} else "UNKNOWN"


def _reversal_gate_evaluate_case(case: dict) -> dict:
    """Evaluate only frozen candidate-time fields; never inspect post-candidate path outcomes."""
    context = case.get("candidate_context")
    if not isinstance(context, dict):
        context = {}

    candidate_ms = case.get("candidate_time_ms")
    try:
        candidate_ms = int(candidate_ms)
    except (TypeError, ValueError, OverflowError):
        candidate_ms = _reversal_gate_parse_datetime_ms(case.get("candidate_time_utc"))

    snapshot_ms = _reversal_gate_parse_datetime_ms(context.get("snapshot_time_utc"))
    checks: dict[str, str] = {}
    reasons: list[str] = []

    if candidate_ms is None or snapshot_ms is None:
        checks["AS_OF_SNAPSHOT"] = "WAIT"
        reasons.append("MISSING_CANDIDATE_OR_SNAPSHOT_TIME")
    elif snapshot_ms > candidate_ms:
        checks["AS_OF_SNAPSHOT"] = "NO_TRADE"
        reasons.append("SNAPSHOT_AFTER_CANDIDATE_LOOKAHEAD_RISK")
    else:
        checks["AS_OF_SNAPSHOT"] = "PASS"

    sweep = _reversal_gate_flag(context.get("sweep_detected"))
    liquidity_sweep = _reversal_gate_flag(context.get("liquidity_sweep_confirmed"))
    if "FALSE" in {sweep, liquidity_sweep}:
        checks["LIQUIDITY_SWEEP"] = "NO_TRADE"
        reasons.append("SWEEP_NOT_CONFIRMED")
    elif sweep == "TRUE" and liquidity_sweep == "TRUE":
        checks["LIQUIDITY_SWEEP"] = "PASS"
    else:
        checks["LIQUIDITY_SWEEP"] = "WAIT"
        reasons.append("SWEEP_EVIDENCE_MISSING")

    event_closed = _reversal_gate_flag(context.get("event_candle_closed"))
    reclaim = _reversal_gate_flag(context.get("reclaim_confirmed"))
    rejection = _reversal_gate_flag(context.get("directional_rejection_confirmed"))
    if "FALSE" in {event_closed, reclaim, rejection}:
        checks["RECLAIM_REJECTION"] = "NO_TRADE"
        reasons.append("CLOSED_RECLAIM_OR_REJECTION_FAILED")
    elif event_closed == reclaim == rejection == "TRUE":
        checks["RECLAIM_REJECTION"] = "PASS"
    else:
        checks["RECLAIM_REJECTION"] = "WAIT"
        reasons.append("RECLAIM_REJECTION_EVIDENCE_MISSING")

    event_ms = context.get("reversal_event_time_ms")
    try:
        event_ms = int(event_ms)
    except (TypeError, ValueError, OverflowError):
        event_ms = None
    event_age = _reversal_gate_number(context.get("reversal_event_age_15m_bars"))
    signal = str(context.get("v2_reversal_signal") or "").upper()
    if candidate_ms is not None and event_ms is not None and event_ms > candidate_ms:
        checks["FOLLOW_THROUGH"] = "NO_TRADE"
        reasons.append("REVERSAL_EVENT_AFTER_CANDIDATE")
    elif (
        candidate_ms is not None
        and event_ms is not None
        and event_ms <= candidate_ms
        and event_age is not None
        and event_age >= 1
        and "FOLLOWTHROUGH" in signal
        and event_closed == "TRUE"
    ):
        checks["FOLLOW_THROUGH"] = "PASS"
    else:
        checks["FOLLOW_THROUGH"] = "WAIT"
        reasons.append("FOLLOW_THROUGH_NOT_PROVEN")

    flow_state = str(context.get("flow_alignment_state") or "UNKNOWN").upper()
    try:
        flow_known = int(context.get("flow_alignment_known_count"))
    except (TypeError, ValueError, OverflowError):
        flow_known = 0
    if flow_state == "OPPOSITION_MAJORITY":
        checks["FLOW"] = "NO_TRADE"
        reasons.append("FLOW_OPPOSES_REVERSAL")
    elif flow_state == "ALL_KNOWN_LANES_SUPPORT" and flow_known >= 4:
        checks["FLOW"] = "PASS"
    else:
        checks["FLOW"] = "WAIT"
        reasons.append("FLOW_NOT_FULLY_ALIGNED_OR_INCOMPLETE")

    side = str(case.get("side") or context.get("side") or "").upper()
    structure_1h = str(context.get("structure_1h") or "UNKNOWN").upper()
    structure_4h = str(context.get("structure_4h") or "UNKNOWN").upper()
    if side == "LONG":
        aligned = "BULLISH_HH_HL"
        opposite = "BEARISH_LH_LL"
    elif side == "SHORT":
        aligned = "BEARISH_LH_LL"
        opposite = "BULLISH_HH_HL"
    else:
        aligned = opposite = "INVALID_SIDE"

    h1_opposes = structure_1h == opposite
    h4_opposes = structure_4h == opposite
    if h1_opposes and h4_opposes:
        checks["HIGHER_TIMEFRAME"] = "NO_TRADE"
        reasons.append("1H_AND_4H_BOTH_STRONGLY_OPPOSE")
    elif (
        structure_1h == aligned
        and structure_4h in {aligned, "RANGE_OR_MIXED"}
    ):
        checks["HIGHER_TIMEFRAME"] = "PASS"
    else:
        checks["HIGHER_TIMEFRAME"] = "WAIT"
        reasons.append("1H_SUPPORT_OR_4H_NON_OPPOSITION_NOT_CONFIRMED")

    rr = _reversal_gate_number(context.get("risk_reward_1"))
    if rr is None:
        checks["RISK_REWARD"] = "WAIT"
        reasons.append("RISK_REWARD_UNKNOWN")
    elif rr < 1.5:
        checks["RISK_REWARD"] = "NO_TRADE"
        reasons.append("RISK_REWARD_BELOW_1_5")
    else:
        checks["RISK_REWARD"] = "PASS"

    stop = _reversal_gate_number(case.get("stop_loss"))
    sweep_extreme = _reversal_gate_number(context.get("sweep_extreme"))
    if stop is None or sweep_extreme is None or side not in {"LONG", "SHORT"}:
        checks["STOP_INVALIDATION"] = "WAIT"
        reasons.append("STOP_OR_SWEEP_EXTREME_UNKNOWN")
    elif (side == "LONG" and stop < sweep_extreme) or (
        side == "SHORT" and stop > sweep_extreme
    ):
        checks["STOP_INVALIDATION"] = "PASS"
    else:
        checks["STOP_INVALIDATION"] = "NO_TRADE"
        reasons.append("STOP_NOT_OUTSIDE_SWEEP_INVALIDATION")

    target_quality = str(context.get("target_quality_state") or "UNKNOWN").upper()
    if target_quality == "VERIFIED_MARKET_TARGET":
        checks["TARGET_QUALITY"] = "PASS"
    elif target_quality in {"INVALID", "REJECTED", "NO_VALID_TARGET"}:
        checks["TARGET_QUALITY"] = "NO_TRADE"
        reasons.append("TARGET_QUALITY_INVALID")
    else:
        checks["TARGET_QUALITY"] = "WAIT"
        reasons.append("TARGET_QUALITY_NOT_VERIFIED")

    # The saved candidate snapshot cannot prove whether a later live price is being chased.
    # This diagnostic is intentionally not included in the overall gate decision.
    candidate_price = _reversal_gate_number(case.get("candidate_price"))
    entry_min = _reversal_gate_number(case.get("entry_min"))
    entry_max = _reversal_gate_number(case.get("entry_max"))
    candidate_inside_zone = (
        candidate_price is not None
        and entry_min is not None
        and entry_max is not None
        and entry_min <= candidate_price <= entry_max
    )
    no_chase = {
        "status": "NOT_PROVEN_AT_ENTRY_STAGE",
        "candidate_inside_planned_zone": candidate_inside_zone,
        "included_in_gate_decision": False,
    }

    required_states = list(checks.values())
    if "NO_TRADE" in required_states:
        decision = "NO_TRADE"
    elif required_states and all(value == "PASS" for value in required_states):
        decision = "PASS"
    else:
        decision = "WAIT"

    oi_statuses = [
        str(context.get(key) or "UNKNOWN").upper()
        for key in ("oi_15m_status", "oi_1h_status", "oi_4h_status")
    ]
    oi_deltas = [
        _reversal_gate_number(context.get(key))
        for key in ("open_interest_delta_15m", "open_interest_delta_1h", "open_interest_delta_4h")
    ]
    oi_context = (
        "AVAILABLE_DIAGNOSTIC_ONLY"
        if all(value == "PARSED" for value in oi_statuses) and all(value is not None for value in oi_deltas)
        else "PARTIAL_OR_UNKNOWN"
    )

    return {
        "decision": decision,
        "checks": checks,
        "reason_codes": sorted(set(reasons)),
        "no_chase_entry_stage": no_chase,
        "oi_context_status": oi_context,
        "flow_alignment_state": flow_state,
        "structure_1h": structure_1h,
        "structure_4h": structure_4h,
        "risk_reward_1": rr,
        "snapshot_time_utc": context.get("snapshot_time_utc"),
    }



def _build_early_reversal_filter_walk_forward(early_pairs: list[tuple[dict, dict]]) -> dict:
    """Select a small candidate-only filter using only labels already observed before each setup."""
    history_window = 40
    minimum_history_observations = 12
    minimum_history_per_class = 4
    minimum_tp1_retention_pct = 70.0
    minimum_balanced_accuracy_pct = 55.0

    tp1_outcomes = {
        "TP2_REACHED_AFTER_TP1",
        "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        "TP1_THEN_STOP_BEFORE_TP2",
        "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END",
        "TP1_REACHED_TP2_UNRESOLVED_DATA_GAP",
    }

    def _timestamp(value) -> int | None:
        if isinstance(value, bool) or value is None:
            return None
        try:
            if isinstance(value, (int, float)):
                number = float(value)
                return int(number) if math.isfinite(number) else None
            return _reversal_gate_parse_datetime_ms(str(value))
        except (TypeError, ValueError, OverflowError):
            return None

    def _age_is_one(features: dict) -> bool:
        return features.get("event_age_15m_bars") == 1

    def _flow_not_opposed(features: dict) -> bool:
        return features.get("flow_alignment_state") != "OPPOSITION_MAJORITY"

    def _intraday_not_opposed(features: dict) -> bool:
        return features.get("intraday_structure_alignment_state") != "OPPOSITION_MAJORITY"

    def _h4_not_opposed(features: dict) -> bool:
        return features.get("structure_4h_side_alignment") != "OPPOSED"

    predicates = {
        "AGE_1_ONLY": _age_is_one,
        "AGE_1_AND_FLOW_NOT_OPPOSED": lambda f: _age_is_one(f) and _flow_not_opposed(f),
        "AGE_1_AND_INTRADAY_NOT_OPPOSED": lambda f: _age_is_one(f) and _intraday_not_opposed(f),
        "AGE_1_AND_FLOW_AND_INTRADAY_NOT_OPPOSED": (
            lambda f: _age_is_one(f) and _flow_not_opposed(f) and _intraday_not_opposed(f)
        ),
        "AGE_1_AND_FLOW_NOT_OPPOSED_AND_H4_NOT_OPPOSED": (
            lambda f: _age_is_one(f) and _flow_not_opposed(f) and _h4_not_opposed(f)
        ),
    }
    complexity = {
        "AGE_1_ONLY": 1,
        "AGE_1_AND_FLOW_NOT_OPPOSED": 2,
        "AGE_1_AND_INTRADAY_NOT_OPPOSED": 2,
        "AGE_1_AND_FLOW_AND_INTRADAY_NOT_OPPOSED": 3,
        "AGE_1_AND_FLOW_NOT_OPPOSED_AND_H4_NOT_OPPOSED": 3,
    }

    prepared = []
    outcome_label_counts = {
        "LOW_PROGRESS_STOP": 0,
        "OTHER_STOP": 0,
        "TP1_WINNER": 0,
        "UNRESOLVED_OR_AMBIGUOUS": 0,
    }
    invalid_snapshot_count = 0
    missing_candidate_time_count = 0
    missing_label_release_time_count = 0
    invalid_label_order_count = 0
    label_time_mismatch_count = 0

    for case, _decision in early_pairs or []:
        if not isinstance(case, dict):
            continue
        context = case.get("candidate_context")
        if not isinstance(context, dict):
            invalid_snapshot_count += 1
            continue
        candidate_ms = _timestamp(case.get("candidate_time_ms"))
        if candidate_ms is None:
            candidate_ms = _timestamp(case.get("candidate_time_utc"))
        snapshot_ms = _timestamp(context.get("snapshot_time_utc"))
        if candidate_ms is None:
            missing_candidate_time_count += 1
            continue
        if snapshot_ms is None or snapshot_ms > candidate_ms:
            invalid_snapshot_count += 1
            continue

        outcome = str(case.get("outcome") or "UNKNOWN").upper()
        diagnosis = case.get("entry_failure_diagnosis")
        if not isinstance(diagnosis, dict):
            diagnosis = {}
        diagnosis_label = str(diagnosis.get("diagnosis") or "UNKNOWN").upper()
        if outcome == "STOP_BEFORE_TP1" and diagnosis_label == "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE":
            label = "LOW_PROGRESS_STOP"
        elif outcome == "STOP_BEFORE_TP1":
            label = "OTHER_STOP"
        elif outcome in tp1_outcomes:
            label = "TP1_WINNER"
        else:
            label = "UNRESOLVED_OR_AMBIGUOUS"
        outcome_label_counts[label] += 1

        raw_age = _reversal_gate_number(context.get("reversal_event_age_15m_bars"))
        event_age = (
            int(raw_age)
            if raw_age is not None and raw_age.is_integer() and raw_age >= 1
            else None
        )
        side = str(case.get("side") or context.get("side") or "").upper()
        h4 = str(context.get("structure_4h") or "UNKNOWN").upper()
        if side == "LONG":
            h4_alignment = (
                "ALIGNED" if h4.startswith("BULLISH")
                else "OPPOSED" if h4.startswith("BEARISH")
                else "MIXED_OR_UNKNOWN"
            )
        elif side == "SHORT":
            h4_alignment = (
                "ALIGNED" if h4.startswith("BEARISH")
                else "OPPOSED" if h4.startswith("BULLISH")
                else "MIXED_OR_UNKNOWN"
            )
        else:
            h4_alignment = "MIXED_OR_UNKNOWN"

        features = {
            "event_age_15m_bars": event_age,
            "flow_alignment_state": str(context.get("flow_alignment_state") or "UNKNOWN").upper(),
            "intraday_structure_alignment_state": str(
                context.get("intraday_structure_alignment_state") or "UNKNOWN"
            ).upper(),
            "structure_4h_side_alignment": h4_alignment,
        }

        release_ms = None
        release_source = None
        if label in {"LOW_PROGRESS_STOP", "TP1_WINNER"}:
            release_ms = _timestamp(case.get("price_path_first_event_time_ms"))
            if release_ms is not None:
                release_source = "FIRST_CONFIRMED_1M_PRICE_PATH_EVENT"
            else:
                # Conservative fallback: a terminal timestamp is later than or equal to
                # the first TP1/Stop touch, so it cannot make a label available too early.
                release_ms = _timestamp(case.get("outcome_time_utc"))
                if release_ms is not None:
                    release_source = "TERMINAL_OUTCOME_TIME_CONSERVATIVE_FALLBACK"
            if release_ms is None:
                missing_label_release_time_count += 1
                label = None
            elif release_ms <= candidate_ms:
                invalid_label_order_count += 1
                label = None
            else:
                expected_event = "STOP" if outcome == "STOP_BEFORE_TP1" else "TP1"
                observed_event = str(case.get("price_path_first_event") or "").upper()
                if observed_event and observed_event != expected_event:
                    label_time_mismatch_count += 1
                    label = None
                elif case.get("price_path_first_event_matches_execution_audit") is False:
                    label_time_mismatch_count += 1
                    label = None

        prepared.append({
            "setup_id": str(case.get("setup_id") or "UNKNOWN"),
            "candidate_time_ms": candidate_ms,
            "label": label,
            "label_release_time_ms": release_ms if label in {"LOW_PROGRESS_STOP", "TP1_WINNER"} else None,
            "label_release_source": release_source,
            "features": features,
        })

    prepared.sort(key=lambda item: (item["candidate_time_ms"], item["setup_id"]))

    def _rule_metrics(history: list[dict], predicate) -> dict:
        low_total = sum(1 for item in history if item["label"] == "LOW_PROGRESS_STOP")
        tp1_total = sum(1 for item in history if item["label"] == "TP1_WINNER")
        low_retained = sum(
            1 for item in history
            if item["label"] == "LOW_PROGRESS_STOP" and predicate(item["features"])
        )
        tp1_retained = sum(
            1 for item in history
            if item["label"] == "TP1_WINNER" and predicate(item["features"])
        )
        stop_rejection = (
            100.0 * (low_total - low_retained) / low_total if low_total else None
        )
        tp1_retention = 100.0 * tp1_retained / tp1_total if tp1_total else None
        balanced_accuracy = (
            (stop_rejection + tp1_retention) / 2.0
            if stop_rejection is not None and tp1_retention is not None
            else None
        )
        return {
            "history_low_progress_stop_count": low_total,
            "history_tp1_winner_count": tp1_total,
            "history_low_progress_stop_retained": low_retained,
            "history_tp1_winner_retained": tp1_retained,
            "history_stop_rejection_pct": round(stop_rejection, 2) if stop_rejection is not None else None,
            "history_tp1_retention_pct": round(tp1_retention, 2) if tp1_retention is not None else None,
            "history_balanced_accuracy_pct": round(balanced_accuracy, 2) if balanced_accuracy is not None else None,
        }

    decisions = []
    selected_rule_counts = {"ALL": 0}
    selected_rule_counts.update({name: 0 for name in predicates})
    default_reason_counts = {"WARMUP_KEEP_ALL": 0, "NO_FILTER_EVIDENCE_KEEP_ALL": 0}
    history_ready_count = 0
    same_time_groups = {}
    for item in prepared:
        same_time_groups[item["candidate_time_ms"]] = same_time_groups.get(item["candidate_time_ms"], 0) + 1

    for item in prepared:
        candidate_ms = item["candidate_time_ms"]
        available_history = [
            prior for prior in prepared
            if prior["label"] in {"LOW_PROGRESS_STOP", "TP1_WINNER"}
            and prior.get("label_release_time_ms") is not None
            and prior["label_release_time_ms"] < candidate_ms
        ]
        available_history.sort(
            key=lambda prior: (prior["label_release_time_ms"], prior["candidate_time_ms"], prior["setup_id"])
        )
        history = available_history[-history_window:]
        history_low = sum(1 for prior in history if prior["label"] == "LOW_PROGRESS_STOP")
        history_tp1 = sum(1 for prior in history if prior["label"] == "TP1_WINNER")
        history_max_event_ms = max(
            (prior["label_release_time_ms"] for prior in history),
            default=None,
        )
        history_ready = (
            len(history) >= minimum_history_observations
            and history_low >= minimum_history_per_class
            and history_tp1 >= minimum_history_per_class
        )

        selected_rule = "ALL"
        selected_metrics = None
        if history_ready:
            history_ready_count += 1
            candidates = []
            for rule_name, predicate in predicates.items():
                metrics = _rule_metrics(history, predicate)
                balanced = metrics.get("history_balanced_accuracy_pct")
                tp1_retention = metrics.get("history_tp1_retention_pct")
                if (
                    balanced is not None
                    and tp1_retention is not None
                    and balanced >= minimum_balanced_accuracy_pct
                    and tp1_retention >= minimum_tp1_retention_pct
                ):
                    candidates.append((rule_name, metrics))
            if candidates:
                candidates.sort(
                    key=lambda pair: (
                        -float(pair[1]["history_balanced_accuracy_pct"]),
                        -float(pair[1]["history_tp1_retention_pct"]),
                        complexity[pair[0]],
                        pair[0],
                    )
                )
                selected_rule, selected_metrics = candidates[0]
            else:
                default_reason_counts["NO_FILTER_EVIDENCE_KEEP_ALL"] += 1
        else:
            default_reason_counts["WARMUP_KEEP_ALL"] += 1

        retained = predicates[selected_rule](item["features"]) if selected_rule != "ALL" else True
        selected_rule_counts[selected_rule] += 1
        decisions.append({
            "setup_id": item["setup_id"],
            "candidate_time_ms": candidate_ms,
            "selected_rule": selected_rule,
            "decision": "RETAIN" if retained else "FILTER_OUT",
            "retrospective_label_diagnostic_only": item["label"] or "EXCLUDED_FROM_BINARY_LABEL_COHORT",
            "label_release_time_ms": item.get("label_release_time_ms"),
            "training_label_count": len(history),
            "training_low_progress_stop_count": history_low,
            "training_tp1_winner_count": history_tp1,
            "training_latest_event_time_ms": history_max_event_ms,
            "training_latest_event_strictly_before_candidate": (
                history_max_event_ms is None or history_max_event_ms < candidate_ms
            ),
            "history_ready": history_ready,
            "selected_rule_history_metrics": selected_metrics,
        })

    def _oos_metrics(items: list[dict]) -> dict:
        low_total = sum(1 for item in items if item["retrospective_label_diagnostic_only"] == "LOW_PROGRESS_STOP")
        tp1_total = sum(1 for item in items if item["retrospective_label_diagnostic_only"] == "TP1_WINNER")
        low_retained = sum(
            1 for item in items
            if item["retrospective_label_diagnostic_only"] == "LOW_PROGRESS_STOP"
            and item["decision"] == "RETAIN"
        )
        tp1_retained = sum(
            1 for item in items
            if item["retrospective_label_diagnostic_only"] == "TP1_WINNER"
            and item["decision"] == "RETAIN"
        )
        low_rejected = low_total - low_retained
        tp1_rejected = tp1_total - tp1_retained
        stop_rejection_pct = round(100.0 * low_rejected / low_total, 2) if low_total else None
        tp1_retention_pct = round(100.0 * tp1_retained / tp1_total, 2) if tp1_total else None
        balanced = (
            round((stop_rejection_pct + tp1_retention_pct) / 2.0, 2)
            if stop_rejection_pct is not None and tp1_retention_pct is not None
            else None
        )
        return {
            "binary_label_case_count": low_total + tp1_total,
            "low_progress_stop_count": low_total,
            "low_progress_stop_retained": low_retained,
            "low_progress_stop_rejected": low_rejected,
            "low_progress_stop_rejection_pct": stop_rejection_pct,
            "tp1_winner_count": tp1_total,
            "tp1_winner_retained": tp1_retained,
            "tp1_winner_rejected": tp1_rejected,
            "tp1_winner_retention_pct": tp1_retention_pct,
            "balanced_accuracy_pct": balanced,
        }

    labeled_decisions = [
        item for item in decisions
        if item["retrospective_label_diagnostic_only"] in {"LOW_PROGRESS_STOP", "TP1_WINNER"}
    ]
    active_labeled = [item for item in labeled_decisions if item["selected_rule"] != "ALL"]
    rule_breakdowns = {}
    for rule_name in ["ALL", *predicates.keys()]:
        selected = [item for item in labeled_decisions if item["selected_rule"] == rule_name]
        if selected:
            rule_breakdowns[rule_name] = _oos_metrics(selected)

    same_time_group_count = sum(1 for count in same_time_groups.values() if count > 1)
    same_time_peer_count = sum(count for count in same_time_groups.values() if count > 1)
    return {
        "version": "EARLY_REVERSAL_FILTER_WALK_FORWARD_1.0",
        "status": "READY_DIAGNOSTIC_ONLY" if prepared else "UNAVAILABLE",
        "diagnostic_only": True,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "replay_engine_rerun": False,
        "method": "STRICT_EVENT_TIME_EXPANDING_WALK_FORWARD_CANDIDATE_ONLY_FILTER_SELECTION",
        "candidate_count": len(early_pairs or []),
        "valid_as_of_candidate_count": len(prepared),
        "invalid_or_missing_snapshot_count": invalid_snapshot_count,
        "missing_candidate_time_count": missing_candidate_time_count,
        "outcome_label_counts_before_event_time_validation": outcome_label_counts,
        "eligible_binary_label_count": len(labeled_decisions),
        "eligible_binary_label_counts": {
            "LOW_PROGRESS_STOP": sum(1 for item in labeled_decisions if item["retrospective_label_diagnostic_only"] == "LOW_PROGRESS_STOP"),
            "TP1_WINNER": sum(1 for item in labeled_decisions if item["retrospective_label_diagnostic_only"] == "TP1_WINNER"),
        },
        "missing_label_release_time_count": missing_label_release_time_count,
        "invalid_or_noncausal_label_event_time_count": invalid_label_order_count,
        "first_event_vs_outcome_mismatch_count": label_time_mismatch_count,
        "history_window": history_window,
        "minimum_history_observations": minimum_history_observations,
        "minimum_history_per_class": minimum_history_per_class,
        "minimum_tp1_retention_pct": minimum_tp1_retention_pct,
        "minimum_balanced_accuracy_pct": minimum_balanced_accuracy_pct,
        "history_ready_candidate_decision_count": history_ready_count,
        "warmup_or_insufficient_history_decision_count": default_reason_counts["WARMUP_KEEP_ALL"],
        "no_filter_evidence_decision_count": default_reason_counts["NO_FILTER_EVIDENCE_KEEP_ALL"],
        "default_reason_counts": {key: value for key, value in default_reason_counts.items() if value},
        "selected_rule_counts": {
            key: value for key, value in selected_rule_counts.items() if value
        },
        "same_timestamp_candidate_group_count": same_time_group_count,
        "same_timestamp_candidate_count": same_time_peer_count,
        "all_training_event_times_strictly_precede_candidate": all(
            item["training_latest_event_strictly_before_candidate"] for item in decisions
        ),
        "oos_binary_metrics_all_decisions": _oos_metrics(labeled_decisions),
        "oos_binary_metrics_filter_active_only": _oos_metrics(active_labeled),
        "oos_metrics_by_selected_rule": rule_breakdowns,
        "selection_policy": (
            "At each candidate timestamp, only LOW_PROGRESS_STOP and TP1_WINNER labels whose first "
            "confirmed 1M path event timestamp is strictly earlier than that candidate timestamp are "
            "eligible for training. Same-timestamp candidates share the same history; peer outcomes "
            "are not visible until a later timestamp. Use the last 40 matured labels, require at least "
            "12 labels with at least 4 per class, and select only a rule with >=70% prior TP1 retention "
            "and >=55% prior balanced accuracy. If no rule qualifies, keep ALL candidates."
        ),
        "label_policy": (
            "LOW_PROGRESS_STOP is STOP_BEFORE_TP1 with the retrospective low-favourable-progress diagnosis. "
            "TP1_WINNER includes an observed TP1 first-touch regardless of later TP2/Stop outcome. Other "
            "Stop diagnoses, unresolved, same-candle ambiguous, data-gap and invalid cases do not train "
            "the binary selector and remain counted separately. A terminal outcome timestamp is only a "
            "conservative fallback when a first-event timestamp is absent."
        ),
        "validation_scope": "CHRONOLOGICAL_WALK_FORWARD_WITHIN_ONE_REPLAY_WINDOW_NOT_INDEPENDENT_EXTERNAL_OOS",
        "verified_fill_count": 0,
        "cases": decisions,
        "limitations": [
            "The selector is a shadow research diagnostic; it does not change Decision Engine V2 or live Entry/SL/TP authority.",
            "The binary target intentionally compares low-progress directional failures with TP1 winners; other Stop diagnoses and unresolved setups are excluded from model training and binary metrics.",
            "The walk-forward uses one Replay window and is not an independent external out-of-sample test.",
            "All labels come from 1M OHLC path touch proxies, not verified exchange fills; fees, spread and slippage are not modeled.",
        ],
    }


def _build_reversal_gate_outcome_separation(
    cases: list[dict], decisions: list[dict],
) -> dict:
    """Compare frozen candidate-time features with post-decision OHLC outcomes."""
    pairs = list(zip(cases, decisions))

    def _outcome_bucket(case: dict) -> str:
        outcome = str(case.get("outcome") or "UNKNOWN").upper()
        if outcome == "STOP_BEFORE_TP1":
            return "STOP"
        if outcome in {
            "TP2_REACHED_AFTER_TP1",
            "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
            "TP1_THEN_STOP_BEFORE_TP2",
            "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END",
            "TP1_REACHED_TP2_UNRESOLVED_DATA_GAP",
        }:
            return "TP1"
        return "UNRESOLVED"

    def _metrics(items: list[tuple[dict, dict]]) -> dict:
        counts = {"STOP": 0, "TP1": 0, "UNRESOLVED": 0}
        for case, _decision in items:
            counts[_outcome_bucket(case)] += 1
        resolved = counts["STOP"] + counts["TP1"]
        stop_rate = round(100.0 * counts["STOP"] / resolved, 1) if resolved else None
        tp1_rate = round(100.0 * counts["TP1"] / resolved, 1) if resolved else None
        stop_rate_wilson_95_ci = None
        if resolved:
            z = 1.959963984540054
            p = counts["STOP"] / resolved
            z2 = z * z
            denominator = 1.0 + z2 / resolved
            center = (p + z2 / (2.0 * resolved)) / denominator
            margin = (
                z * math.sqrt(
                    (p * (1.0 - p) / resolved)
                    + (z2 / (4.0 * resolved * resolved))
                ) / denominator
            )
            stop_rate_wilson_95_ci = [
                round(100.0 * max(0.0, center - margin), 1),
                round(100.0 * min(1.0, center + margin), 1),
            ]
        return {
            "case_count": len(items),
            "stop_before_tp1_count": counts["STOP"],
            "tp1_reached_count": counts["TP1"],
            "unresolved_or_ambiguous_count": counts["UNRESOLVED"],
            "resolved_count": resolved,
            "stop_rate_pct_of_resolved": stop_rate,
            "stop_rate_wilson_95_ci_pct": stop_rate_wilson_95_ci,
            "tp1_rate_pct_of_resolved": tp1_rate,
            "rate_denominator": "STOP_BEFORE_TP1_PLUS_TP1_REACHED_ONLY",
            "sample_flag": (
                "INSUFFICIENT_RESOLVED_SAMPLE"
                if resolved < 20 or len(items) < 20
                else "DESCRIPTIVE_SAMPLE_ONLY"
            ),
        }

    def _risk_band(value) -> str:
        number = _reversal_gate_number(value)
        if number is None:
            return "UNKNOWN"
        if number < 1.5:
            return "BELOW_1_5"
        if number < 2.0:
            return "1_5_TO_1_99"
        if number < 3.0:
            return "2_TO_2_99"
        return "3_OR_MORE"

    def _score_band(value) -> str:
        number = _reversal_gate_number(value)
        if number is None:
            return "UNKNOWN"
        if number < 60:
            return "BELOW_60"
        if number < 70:
            return "60_TO_69"
        if number < 80:
            return "70_TO_79"
        return "80_OR_MORE"

    feature_extractors = {
        "FLOW_CHECK": lambda case, decision: (decision.get("checks") or {}).get("FLOW"),
        "HIGHER_TIMEFRAME_CHECK": lambda case, decision: (decision.get("checks") or {}).get("HIGHER_TIMEFRAME"),
        "RISK_REWARD_CHECK": lambda case, decision: (decision.get("checks") or {}).get("RISK_REWARD"),
        "STOP_INVALIDATION_CHECK": lambda case, decision: (decision.get("checks") or {}).get("STOP_INVALIDATION"),
        "FLOW_ALIGNMENT_STATE": lambda case, decision: (
            (case.get("candidate_context") or {}).get("flow_alignment_state")
        ),
        "STRUCTURE_1H": lambda case, decision: (
            (case.get("candidate_context") or {}).get("structure_1h")
        ),
        "STRUCTURE_4H": lambda case, decision: (
            (case.get("candidate_context") or {}).get("structure_4h")
        ),
        "RISK_REWARD_BAND": lambda case, decision: _risk_band(
            (case.get("candidate_context") or {}).get("risk_reward_1")
        ),
        "CANDIDATE_SCORE_BAND": lambda case, decision: _score_band(
            (case.get("candidate_context") or {}).get("score", case.get("score"))
        ),
        "REVERSAL_EVENT_AGE_15M_BARS": lambda case, decision: (
            (case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")
        ),
        "REVERSAL_EVENT_AGE_X_SCORE": lambda case, decision: (
            "AGE_" + (
                str(int(_reversal_gate_number((case.get("candidate_context") or {}).get("reversal_event_age_15m_bars"))))
                if _reversal_gate_number((case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")) is not None
                else "UNKNOWN"
            ) + "|SCORE_" + _score_band(
                (case.get("candidate_context") or {}).get("score", case.get("score"))
            )
        ),
        "REVERSAL_EVENT_AGE_X_SIDE": lambda case, decision: (
            "AGE_" + (
                str(int(_reversal_gate_number((case.get("candidate_context") or {}).get("reversal_event_age_15m_bars"))))
                if _reversal_gate_number((case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")) is not None
                else "UNKNOWN"
            ) + "|SIDE_" + str(
                case.get("side") or (case.get("candidate_context") or {}).get("side") or "UNKNOWN"
            ).upper()
        ),
        "REVERSAL_EVENT_AGE_X_FLOW": lambda case, decision: (
            "AGE_" + (
                str(int(_reversal_gate_number((case.get("candidate_context") or {}).get("reversal_event_age_15m_bars"))))
                if _reversal_gate_number((case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")) is not None
                else "UNKNOWN"
            ) + "|FLOW_" + str(
                (case.get("candidate_context") or {}).get("flow_alignment_state") or "UNKNOWN"
            ).upper()
        ),
        "REVERSAL_EVENT_AGE_X_INTRADAY": lambda case, decision: (
            "AGE_" + (
                str(int(_reversal_gate_number((case.get("candidate_context") or {}).get("reversal_event_age_15m_bars"))))
                if _reversal_gate_number((case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")) is not None
                else "UNKNOWN"
            ) + "|INTRADAY_" + str(
                (case.get("candidate_context") or {}).get("intraday_structure_alignment_state") or "UNKNOWN"
            ).upper()
        ),
    }

    feature_breakdowns = {}
    for feature, extractor in feature_extractors.items():
        grouped: dict[str, list[tuple[dict, dict]]] = {}
        for case, decision in pairs:
            raw_value = extractor(case, decision)
            key = str(raw_value or "UNKNOWN").upper()
            grouped.setdefault(key, []).append((case, decision))
        feature_breakdowns[feature] = {
            key: _metrics(grouped[key]) for key in sorted(grouped)
        }

    scenario_predicates = {
        "BASELINE_ALL_REVERSALS": lambda case, decision: True,
        "HIGHER_TIMEFRAME_PASS_ONLY": lambda case, decision: (
            (decision.get("checks") or {}).get("HIGHER_TIMEFRAME") == "PASS"
        ),
        "FLOW_SUPPORT_MAJORITY_ONLY": lambda case, decision: (
            str((case.get("candidate_context") or {}).get("flow_alignment_state") or "").upper()
            == "SUPPORT_MAJORITY"
        ),
        "HTF_PASS_AND_FLOW_SUPPORT_MAJORITY": lambda case, decision: (
            (decision.get("checks") or {}).get("HIGHER_TIMEFRAME") == "PASS"
            and str((case.get("candidate_context") or {}).get("flow_alignment_state") or "").upper()
            == "SUPPORT_MAJORITY"
        ),
        "SHADOW_GATE_PASS_ONLY": lambda case, decision: decision.get("decision") == "PASS",
        "FLOW_NOT_OPPOSED_ONLY": lambda case, decision: (
            (decision.get("checks") or {}).get("FLOW") != "NO_TRADE"
        ),
        "CONJUNCTIVE_OPPOSITION_VETO_ONLY": lambda case, decision: not (
            (decision.get("checks") or {}).get("HIGHER_TIMEFRAME") == "NO_TRADE"
            and (decision.get("checks") or {}).get("FLOW") == "NO_TRADE"
        ),
        "FRESH_REVERSAL_EVENT_AGE_1_ONLY": lambda case, decision: (
            _reversal_gate_number(
                (case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")
            ) == 1
        ),
        "REVERSAL_EARLY_EVENT_AGE_1_ONLY": lambda case, decision: (
            str(case.get("source") or "").upper() == "REVERSAL_EARLY"
            and _reversal_gate_number(
                (case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")
            ) == 1
        ),
        "REVERSAL_EARLY_EVENT_AGE_2_PLUS_ONLY": lambda case, decision: (
            str(case.get("source") or "").upper() == "REVERSAL_EARLY"
            and (lambda age: age is not None and age >= 2)(
                _reversal_gate_number(
                    (case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")
                )
            )
        ),
        "REVERSAL_EVENT_AGE_2_PLUS_ONLY": lambda case, decision: (
            (lambda age: age is not None and age >= 2)(
                _reversal_gate_number(
                    (case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")
                )
            )
        ),
        "FRESH_AGE_1_AND_SCORE_80_PLUS": lambda case, decision: (
            _reversal_gate_number(
                (case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")
            ) == 1
            and _reversal_gate_number(
                (case.get("candidate_context") or {}).get("score", case.get("score"))
            ) is not None
            and _reversal_gate_number(
                (case.get("candidate_context") or {}).get("score", case.get("score"))
            ) >= 80
        ),
        "FRESH_AGE_1_AND_INTRADAY_MIXED": lambda case, decision: (
            _reversal_gate_number(
                (case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")
            ) == 1
            and str(
                (case.get("candidate_context") or {}).get("intraday_structure_alignment_state") or ""
            ).upper() == "MIXED"
        ),
        "FRESH_AGE_1_INTRADAY_MIXED_AND_FLOW_SUPPORT": lambda case, decision: (
            _reversal_gate_number(
                (case.get("candidate_context") or {}).get("reversal_event_age_15m_bars")
            ) == 1
            and str(
                (case.get("candidate_context") or {}).get("intraday_structure_alignment_state") or ""
            ).upper() == "MIXED"
            and str(
                (case.get("candidate_context") or {}).get("flow_alignment_state") or ""
            ).upper() in {"SUPPORT_MAJORITY", "ALL_KNOWN_LANES_SUPPORT"}
        ),
    }
    candidate_filter_scenarios = {}
    baseline_metrics = _metrics(pairs)
    baseline_stop_count = baseline_metrics["stop_before_tp1_count"]
    baseline_tp1_count = baseline_metrics["tp1_reached_count"]
    for name, predicate in scenario_predicates.items():
        retained = [(case, decision) for case, decision in pairs if predicate(case, decision)]
        excluded = [(case, decision) for case, decision in pairs if not predicate(case, decision)]
        retained_metrics = _metrics(retained)
        excluded_metrics = _metrics(excluded)
        candidate_filter_scenarios[name] = {
            "selection_basis": "FROZEN_CANDIDATE_TIME_FIELDS_ONLY",
            "retained": retained_metrics,
            "excluded": excluded_metrics,
            "tradeoff_vs_baseline": {
                "baseline_case_count": baseline_metrics["case_count"],
                "retained_case_pct": (
                    round(100.0 * len(retained) / len(pairs), 1) if pairs else None
                ),
                "baseline_stop_count": baseline_stop_count,
                "excluded_stop_count": excluded_metrics["stop_before_tp1_count"],
                "stop_exclusion_pct": (
                    round(100.0 * excluded_metrics["stop_before_tp1_count"] / baseline_stop_count, 1)
                    if baseline_stop_count else None
                ),
                "baseline_tp1_count": baseline_tp1_count,
                "retained_tp1_count": retained_metrics["tp1_reached_count"],
                "tp1_retention_pct": (
                    round(100.0 * retained_metrics["tp1_reached_count"] / baseline_tp1_count, 1)
                    if baseline_tp1_count else None
                ),
            },
        }

    stop_pairs = [
        (case, decision) for case, decision in pairs
        if _outcome_bucket(case) == "STOP"
    ]
    diagnosis_counts: dict[str, int] = {}
    axis_counts: dict[str, dict[str, int]] = {
        key: {} for key in (
            "ENTRY_TIMING", "STOP_DISTANCE", "TARGET_DISTANCE", "DIRECTIONAL_FAILURE",
        )
    }
    diagnosed_count = 0
    for case, _decision in stop_pairs:
        diagnosis = case.get("entry_failure_diagnosis")
        if not isinstance(diagnosis, dict):
            diagnosis = {}
        label = str(diagnosis.get("diagnosis") or "UNKNOWN").upper()
        diagnosis_counts[label] = diagnosis_counts.get(label, 0) + 1
        if diagnosis:
            diagnosed_count += 1
        findings = diagnosis.get("axis_findings") or {}
        for axis in axis_counts:
            value = str(findings.get(axis) or "UNKNOWN").upper()
            axis_counts[axis][value] = axis_counts[axis].get(value, 0) + 1

    early_stop_records = []
    snapshot_status_counts = {"VALID_AS_OF": 0, "MISSING_TIME": 0, "AFTER_CANDIDATE": 0}
    for case, _decision in stop_pairs:
        if str(case.get("source") or "").upper() != "REVERSAL_EARLY":
            continue
        context = case.get("candidate_context")
        if not isinstance(context, dict):
            context = {}
        candidate_ms = case.get("candidate_time_ms")
        try:
            candidate_ms = int(candidate_ms)
        except (TypeError, ValueError, OverflowError):
            candidate_ms = _reversal_gate_parse_datetime_ms(case.get("candidate_time_utc"))
        snapshot_ms = _reversal_gate_parse_datetime_ms(context.get("snapshot_time_utc"))
        if candidate_ms is None or snapshot_ms is None:
            snapshot_status = "MISSING_TIME"
        elif snapshot_ms > candidate_ms:
            snapshot_status = "AFTER_CANDIDATE"
        else:
            snapshot_status = "VALID_AS_OF"
        snapshot_status_counts[snapshot_status] += 1

        age_value = _reversal_gate_number(context.get("reversal_event_age_15m_bars"))
        if snapshot_status != "VALID_AS_OF" or age_value is None or age_value < 1 or not age_value.is_integer():
            age_bucket = "UNKNOWN"
        elif age_value >= 4:
            age_bucket = "4+"
        else:
            age_bucket = str(int(age_value))
        diagnosis = case.get("entry_failure_diagnosis")
        if not isinstance(diagnosis, dict):
            diagnosis = {}
        label = str(diagnosis.get("diagnosis") or "UNKNOWN").upper()
        early_stop_records.append({
            "age_bucket": age_bucket,
            "diagnosis_label": label,
            "diagnosis": diagnosis,
        })

    def _median_stop_field(records: list[dict], field: str, recovered_only: bool = False):
        values = []
        for record in records:
            diagnosis = record["diagnosis"]
            if recovered_only and diagnosis.get("post_stop_tp1_reached") is not True:
                continue
            value = _reversal_gate_number(diagnosis.get(field))
            if value is not None:
                values.append(value)
        if not values:
            return None
        values.sort()
        middle = len(values) // 2
        if len(values) % 2:
            return round(values[middle], 4)
        return round((values[middle - 1] + values[middle]) / 2.0, 4)

    def _early_stop_metrics(records: list[dict]) -> dict:
        recovered = sum(
            1 for record in records
            if record["diagnosis"].get("post_stop_tp1_reached") is True
        )
        not_recovered = sum(
            1 for record in records
            if record["diagnosis"].get("post_stop_tp1_reached") is False
        )
        unknown = len(records) - recovered - not_recovered
        return {
            "stop_case_count": len(records),
            "post_stop_tp1_reached_count": recovered,
            "post_stop_tp1_not_reached_complete_horizon_count": not_recovered,
            "post_stop_tp1_unknown_or_incomplete_count": unknown,
            "median_mfe_before_stop_r": _median_stop_field(records, "mfe_before_stop_r"),
            "median_stop_wick_penetration_r": _median_stop_field(records, "stop_wick_penetration_r"),
            "median_time_to_stop_minutes": _median_stop_field(records, "time_to_stop_minutes"),
            "median_minutes_to_tp1_after_stop": _median_stop_field(
                records, "post_stop_minutes_to_tp1_from_stop", recovered_only=True,
            ),
        }

    by_age_records: dict[str, list[dict]] = {}
    by_diagnosis_records: dict[str, list[dict]] = {}
    by_age_diagnosis_records: dict[str, list[dict]] = {}
    for record in early_stop_records:
        age = record["age_bucket"]
        diagnosis = record["diagnosis_label"]
        by_age_records.setdefault(age, []).append(record)
        by_diagnosis_records.setdefault(diagnosis, []).append(record)
        by_age_diagnosis_records.setdefault(age + "|" + diagnosis, []).append(record)

    age_order = {"1": 0, "2": 1, "3": 2, "4+": 3, "UNKNOWN": 4}
    early_stop_cause_audit = {
        "version": EARLY_REVERSAL_STOP_CAUSE_SCHEMA,
        "status": "READY_DIAGNOSTIC_ONLY" if early_stop_records else "UNAVAILABLE",
        "diagnostic_only": True,
        "source": "REVERSAL_EARLY",
        "stop_case_count": len(early_stop_records),
        "candidate_snapshot_status_counts": snapshot_status_counts,
        "by_event_age": {
            key: _early_stop_metrics(by_age_records[key])
            for key in sorted(by_age_records, key=lambda value: age_order.get(value, 99))
        },
        "by_diagnosis": {
            key: _early_stop_metrics(by_diagnosis_records[key])
            for key in sorted(by_diagnosis_records)
        },
        "by_event_age_and_diagnosis": {
            key: _early_stop_metrics(by_age_diagnosis_records[key])
            for key in sorted(
                by_age_diagnosis_records,
                key=lambda value: (
                    age_order.get(value.split("|", 1)[0], 99),
                    value.split("|", 1)[1],
                ),
            )
        },
        "diagnosis_semantics": {
            "STOP_TOO_TIGHT_OR_SWEEP": "OUTCOME_DEFINED_POST_STOP_TP1_RECOVERY",
            "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE": "RETROSPECTIVE_LOW_PROGRESS_STOP_DIAGNOSIS",
            "PARTIAL_FAVORABLE_PROGRESS_THEN_STOP": "RETROSPECTIVE_PARTIAL_PROGRESS_STOP_DIAGNOSIS",
            "NEAR_TP1_THEN_STOP": "RETROSPECTIVE_NEAR_TP1_STOP_DIAGNOSIS",
        },
        "diagnosis_semantics_note": (
            "STOP_TOO_TIGHT_OR_SWEEP is assigned when TP1 is reached after the original Stop. "
            "It is an outcome-defined retrospective label, not independent evidence that the "
            "Stop was too tight or that a liquidity sweep occurred. Do not use it to justify "
            "widening Stop Loss or as a candidate-time filter."
        ),
        "interpretation_policy": (
            "Age is read only from a candidate_context snapshot whose timestamp is present and "
            "does not postdate candidate_time. Stop diagnosis and post-stop TP1 recovery are "
            "retrospective execution diagnostics, never candidate-time gate inputs. A complete "
            "post-Stop horizon with no TP1 is distinct from unknown/incomplete. This table "
            "separates low-progress directional failures from Stop-touch recoveries; it does "
            "not authorize widening Stop Loss or changing V2 Entry/SL/TP."
        ),
    }

    early_pairs = [
        (case, decision) for case, decision in pairs
        if str(case.get("source") or "").upper() == "REVERSAL_EARLY"
    ]
    discriminator_records = []
    discriminator_snapshot_status_counts = {
        "VALID_AS_OF": 0, "MISSING_TIME": 0, "AFTER_CANDIDATE": 0,
    }
    early_outcome_counts = {"LOW_PROGRESS_STOP": 0, "OTHER_STOP": 0, "TP1_WINNER": 0, "UNRESOLVED": 0}
    for case, _decision in early_pairs:
        outcome = _outcome_bucket(case)
        diagnosis = case.get("entry_failure_diagnosis")
        if not isinstance(diagnosis, dict):
            diagnosis = {}
        diagnosis_label = str(diagnosis.get("diagnosis") or "UNKNOWN").upper()
        if outcome == "TP1":
            label = "TP1_WINNER"
        elif outcome == "STOP" and diagnosis_label == "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE":
            label = "LOW_PROGRESS_STOP"
        elif outcome == "STOP":
            label = "OTHER_STOP"
        else:
            label = "UNRESOLVED"
        early_outcome_counts[label] += 1

        context = case.get("candidate_context")
        if not isinstance(context, dict):
            context = {}
        candidate_ms = case.get("candidate_time_ms")
        try:
            candidate_ms = int(candidate_ms)
        except (TypeError, ValueError, OverflowError):
            candidate_ms = _reversal_gate_parse_datetime_ms(case.get("candidate_time_utc"))
        snapshot_ms = _reversal_gate_parse_datetime_ms(context.get("snapshot_time_utc"))
        if candidate_ms is None or snapshot_ms is None:
            snapshot_status = "MISSING_TIME"
        elif snapshot_ms > candidate_ms:
            snapshot_status = "AFTER_CANDIDATE"
        else:
            snapshot_status = "VALID_AS_OF"
        discriminator_snapshot_status_counts[snapshot_status] += 1
        if label not in {"LOW_PROGRESS_STOP", "TP1_WINNER"} or snapshot_status != "VALID_AS_OF":
            continue
        discriminator_records.append({
            "label": label,
            "case": case,
            "context": context,
        })

    def _candidate_age_bucket(context: dict) -> str:
        age = _reversal_gate_number(context.get("reversal_event_age_15m_bars"))
        if age is None or age < 1 or not age.is_integer():
            return "UNKNOWN"
        return "4+" if age >= 4 else str(int(age))

    def _side_alignment(side: str, value: str) -> str:
        side = str(side or "").upper()
        value = str(value or "").upper()
        if side not in {"LONG", "SHORT"}:
            return "UNKNOWN"
        aligned = "BULLISH" if side == "LONG" else "BEARISH"
        opposed = "BEARISH" if side == "LONG" else "BULLISH"
        if value.startswith(aligned):
            return "ALIGNED"
        if value.startswith(opposed):
            return "OPPOSED"
        return "MIXED_OR_UNKNOWN"

    def _daily_alignment(case: dict, context: dict) -> str:
        side = str(case.get("side") or context.get("side") or "").upper()
        bias = str(context.get("v2_daily_bias") or "").upper()
        if bias in {"", "MIXED_OR_UNAVAILABLE", "UNKNOWN", "UNAVAILABLE"}:
            return "MIXED_OR_UNKNOWN"
        if (side == "LONG" and bias == "BULLISH") or (side == "SHORT" and bias == "BEARISH"):
            return "ALIGNED"
        if (side == "LONG" and bias == "BEARISH") or (side == "SHORT" and bias == "BULLISH"):
            return "OPPOSED"
        return "MIXED_OR_UNKNOWN"

    def _spot_futures_15m_alignment(case: dict, context: dict) -> str:
        side = str(case.get("side") or context.get("side") or "").upper()
        aligned = "BULLISH" if side == "LONG" else "BEARISH"
        opposed = "BEARISH" if side == "LONG" else "BULLISH"
        spot = str(context.get("flow_spot_15m") or "").upper()
        futures = str(context.get("flow_futures_15m") or "").upper()
        if side not in {"LONG", "SHORT"} or spot not in {"BULLISH", "BEARISH"} or futures not in {"BULLISH", "BEARISH"}:
            return "PARTIAL_OR_UNKNOWN"
        if spot == aligned and futures == aligned:
            return "BOTH_SUPPORT"
        if spot == opposed and futures == opposed:
            return "BOTH_OPPOSE"
        return "SPOT_FUTURES_SPLIT"

    discriminator_features = {
        "EVENT_AGE_15M_BARS": lambda case, context: _candidate_age_bucket(context),
        "FLOW_ALIGNMENT_STATE": lambda case, context: str(context.get("flow_alignment_state") or "UNKNOWN").upper(),
        "INTRADAY_STRUCTURE_ALIGNMENT_STATE": lambda case, context: str(
            context.get("intraday_structure_alignment_state") or "UNKNOWN"
        ).upper(),
        "STRUCTURE_1H_SIDE_ALIGNMENT": lambda case, context: _side_alignment(
            case.get("side") or context.get("side"), context.get("structure_1h")
        ),
        "STRUCTURE_4H_SIDE_ALIGNMENT": lambda case, context: _side_alignment(
            case.get("side") or context.get("side"), context.get("structure_4h")
        ),
        "DAILY_BIAS_SIDE_ALIGNMENT": lambda case, context: _daily_alignment(case, context),
        "SPOT_FUTURES_15M_FLOW_ALIGNMENT": lambda case, context: _spot_futures_15m_alignment(case, context),
        "CHOCH_15M_STATE": lambda case, context: str(
            context.get("choch_evaluation_state") or "UNKNOWN"
        ).upper(),
        "CANDIDATE_SCORE_BAND": lambda case, context: _score_band(
            context.get("score", case.get("score"))
        ),
    }
    discriminator_feature_distributions = {}
    for feature_name, extractor in discriminator_features.items():
        grouped: dict[str, dict[str, int]] = {}
        for record in discriminator_records:
            category = str(extractor(record["case"], record["context"]) or "UNKNOWN").upper()
            item = grouped.setdefault(category, {"low_progress_stop_count": 0, "tp1_winner_count": 0})
            item["low_progress_stop_count" if record["label"] == "LOW_PROGRESS_STOP" else "tp1_winner_count"] += 1
        discriminator_feature_distributions[feature_name] = {
            key: grouped[key] for key in sorted(grouped)
        }

    discriminator_predicates = {
        "AGE_1_ONLY": lambda case, context: _candidate_age_bucket(context) == "1",
        "AGE_1_AND_FLOW_NOT_OPPOSED": lambda case, context: (
            _candidate_age_bucket(context) == "1"
            and str(context.get("flow_alignment_state") or "UNKNOWN").upper() != "OPPOSITION_MAJORITY"
        ),
        "AGE_1_AND_INTRADAY_NOT_OPPOSED": lambda case, context: (
            _candidate_age_bucket(context) == "1"
            and str(context.get("intraday_structure_alignment_state") or "UNKNOWN").upper()
            != "OPPOSITION_MAJORITY"
        ),
        "AGE_1_AND_FLOW_AND_INTRADAY_NOT_OPPOSED": lambda case, context: (
            _candidate_age_bucket(context) == "1"
            and str(context.get("flow_alignment_state") or "UNKNOWN").upper() != "OPPOSITION_MAJORITY"
            and str(context.get("intraday_structure_alignment_state") or "UNKNOWN").upper()
            != "OPPOSITION_MAJORITY"
        ),
        "AGE_1_AND_FLOW_NOT_OPPOSED_AND_H4_NOT_OPPOSED": lambda case, context: (
            _candidate_age_bucket(context) == "1"
            and str(context.get("flow_alignment_state") or "UNKNOWN").upper() != "OPPOSITION_MAJORITY"
            and _side_alignment(
                case.get("side") or context.get("side"), context.get("structure_4h")
            ) != "OPPOSED"
        ),
    }
    low_total = sum(1 for record in discriminator_records if record["label"] == "LOW_PROGRESS_STOP")
    winner_total = sum(1 for record in discriminator_records if record["label"] == "TP1_WINNER")
    discriminator_scenarios = {}
    for scenario_name, predicate in discriminator_predicates.items():
        retained_low = sum(
            1 for record in discriminator_records
            if record["label"] == "LOW_PROGRESS_STOP"
            and predicate(record["case"], record["context"])
        )
        retained_winners = sum(
            1 for record in discriminator_records
            if record["label"] == "TP1_WINNER"
            and predicate(record["case"], record["context"])
        )
        rejected_low = low_total - retained_low
        discriminator_scenarios[scenario_name] = {
            "selection_basis": "VALID_FROZEN_CANDIDATE_TIME_FIELDS_ONLY",
            "low_progress_stop_total": low_total,
            "low_progress_stop_retained": retained_low,
            "low_progress_stop_rejected": rejected_low,
            "low_progress_stop_rejection_pct": (
                round(100.0 * rejected_low / low_total, 1) if low_total else None
            ),
            "tp1_winner_total": winner_total,
            "tp1_winner_retained": retained_winners,
            "tp1_winner_retention_pct": (
                round(100.0 * retained_winners / winner_total, 1) if winner_total else None
            ),
        }
    base_filter = discriminator_predicates["AGE_1_AND_FLOW_NOT_OPPOSED"]
    base_filter_hard_cases = []
    for record in discriminator_records:
        selected = base_filter(record["case"], record["context"])
        disposition = None
        if record["label"] == "LOW_PROGRESS_STOP" and selected:
            disposition = "LOW_PROGRESS_STOP_RETAINED_BY_BASE_FILTER"
        elif record["label"] == "TP1_WINNER" and not selected:
            disposition = "TP1_WINNER_REJECTED_BY_BASE_FILTER"
        if disposition is None:
            continue
        case = record["case"]
        context = record["context"]
        side = case.get("side") or context.get("side")
        base_filter_hard_cases.append({
            "setup_id": str(case.get("setup_id") or "UNKNOWN"),
            "disposition": disposition,
            "side": str(side or "UNKNOWN").upper(),
            "candidate_time_utc": case.get("candidate_time_utc"),
            "snapshot_time_utc": context.get("snapshot_time_utc"),
            "event_age_15m_bars": _candidate_age_bucket(context),
            "flow_alignment_state": str(context.get("flow_alignment_state") or "UNKNOWN").upper(),
            "intraday_structure_alignment_state": str(
                context.get("intraday_structure_alignment_state") or "UNKNOWN"
            ).upper(),
            "structure_1h_side_alignment": _side_alignment(side, context.get("structure_1h")),
            "structure_4h_side_alignment": _side_alignment(side, context.get("structure_4h")),
            "daily_bias_side_alignment": _daily_alignment(case, context),
            "spot_futures_15m_flow_alignment": _spot_futures_15m_alignment(case, context),
            "choch_15m_state": str(context.get("choch_evaluation_state") or "UNKNOWN").upper(),
            "choch_1h_state": str(context.get("choch_1h_evaluation_state") or "UNKNOWN").upper(),
            "candidate_score_band": _score_band(context.get("score", case.get("score"))),
            "risk_reward_1": _reversal_gate_number(context.get("risk_reward_1")),
            "risk_pct": _reversal_gate_number(context.get("risk_pct")),
            "reversal_event_type": str(context.get("reversal_event_type") or "UNKNOWN").upper(),
        })

    salvage_predicate = lambda case, context: (
        _candidate_age_bucket(context) == "1"
        and str(context.get("flow_alignment_state") or "UNKNOWN").upper() == "OPPOSITION_MAJORITY"
        and (
            _side_alignment(case.get("side") or context.get("side"), context.get("structure_1h")) == "ALIGNED"
            or _side_alignment(case.get("side") or context.get("side"), context.get("structure_4h")) == "ALIGNED"
            or _daily_alignment(case, context) == "ALIGNED"
        )
    )
    salvage_records = [
        record for record in discriminator_records
        if salvage_predicate(record["case"], record["context"])
    ]
    salvage_low_count = sum(1 for record in salvage_records if record["label"] == "LOW_PROGRESS_STOP")
    salvage_winner_count = sum(1 for record in salvage_records if record["label"] == "TP1_WINNER")
    base_filter_hard_case_audit = {
        "version": "EARLY_REVERSAL_BASE_FILTER_HARD_CASES_1.0",
        "diagnostic_only": True,
        "base_filter": "AGE_1_AND_FLOW_NOT_OPPOSED",
        "low_progress_stop_retained_count": sum(
            1 for item in base_filter_hard_cases
            if item["disposition"] == "LOW_PROGRESS_STOP_RETAINED_BY_BASE_FILTER"
        ),
        "tp1_winner_rejected_count": sum(
            1 for item in base_filter_hard_cases
            if item["disposition"] == "TP1_WINNER_REJECTED_BY_BASE_FILTER"
        ),
        "candidate_snapshot_policy": "VALID_FROZEN_CANDIDATE_TIME_FIELDS_ONLY",
        "cases": base_filter_hard_cases,
        "flow_opposition_salvage_check": {
            "predicate": "AGE_1_AND_FLOW_OPPOSITION_AND_ANY_1H_4H_OR_DAILY_ALIGNMENT",
            "low_progress_stop_selected": salvage_low_count,
            "tp1_winner_selected": salvage_winner_count,
            "separation": "NONE" if salvage_low_count == salvage_winner_count else "DESCRIPTIVE_ONLY",
            "interpretation": (
                "A simple alignment override among age-1 flow-opposed cases selects both "
                "low-progress Stops and TP1 winners; it does not separate the outcomes."
            ),
        },
        "interpretation": (
            "These are the false-retain and false-reject cases for the base diagnostic filter. "
            "The rows expose only candidate-time snapshots; retrospective outcome labels identify "
            "which cases to inspect and are not predictors. No additional rule is promoted."
        ),
    }
    def _candidate_numeric_stats(field: str, label: str) -> dict:
        values = [
            value for record in discriminator_records
            if record["label"] == label
            for value in [_reversal_gate_number(
                record["context"].get(field, record["case"].get(field))
            )]
            if value is not None
        ]
        ordered = sorted(values)
        if not ordered:
            median_value = mean_value = None
        else:
            middle = len(ordered) // 2
            median_value = (
                ordered[middle] if len(ordered) % 2
                else (ordered[middle - 1] + ordered[middle]) / 2.0
            )
            mean_value = math.fsum(ordered) / len(ordered)
        return {
            "available_count": len(ordered),
            "missing_count": sum(1 for record in discriminator_records if record["label"] == label) - len(ordered),
            "median": round(median_value, 3) if median_value is not None else None,
            "mean": round(mean_value, 3) if mean_value is not None else None,
        }

    candidate_age_counts = {
        "LOW_PROGRESS_STOP": {"AGE_1": 0, "AGE_2_PLUS": 0, "UNKNOWN": 0},
        "TP1_WINNER": {"AGE_1": 0, "AGE_2_PLUS": 0, "UNKNOWN": 0},
    }
    candidate_choch_counts = {
        timeframe: {
            label: {"confirmed_count": 0, "not_confirmed_count": 0, "unknown_count": 0}
            for label in ("LOW_PROGRESS_STOP", "TP1_WINNER")
        }
        for timeframe in ("15M", "1H")
    }
    for record in discriminator_records:
        label = record["label"]
        age_value = _reversal_gate_number(
            record["context"].get("reversal_event_age_15m_bars")
        )
        age_bucket = (
            "AGE_1" if age_value == 1
            else "AGE_2_PLUS" if age_value is not None and age_value >= 2
            else "UNKNOWN"
        )
        candidate_age_counts[label][age_bucket] += 1
        for timeframe, field in (
            ("15M", "choch_confirmed"),
            ("1H", "choch_1h_confirmed"),
        ):
            flag = _reversal_gate_flag(record["context"].get(field))
            key = (
                "confirmed_count" if flag == "TRUE"
                else "not_confirmed_count" if flag == "FALSE"
                else "unknown_count"
            )
            candidate_choch_counts[timeframe][label][key] += 1

    candidate_time_feature_review = {
        "version": "REVERSAL_EARLY_CANDIDATE_TIME_FEATURE_REVIEW_1.0",
        "diagnostic_only": True,
        "candidate_snapshot_policy": "VALID_FROZEN_CANDIDATE_TIME_FIELDS_ONLY",
        "cohort_counts": {
            "LOW_PROGRESS_STOP": low_total,
            "TP1_WINNER": winner_total,
        },
        "event_age_15m_bars": candidate_age_counts,
        "candidate_score": {
            label: _candidate_numeric_stats("score", label)
            for label in ("LOW_PROGRESS_STOP", "TP1_WINNER")
        },
        "planned_risk_reward_1": {
            label: _candidate_numeric_stats("risk_reward_1", label)
            for label in ("LOW_PROGRESS_STOP", "TP1_WINNER")
        },
        "choch": candidate_choch_counts,
        "research_conclusion": (
            "NO_FILTER_PROMOTION: event age 2+ is enriched in low-progress Stops but also occurs "
            "in TP1 winners; candidate score medians overlap; planned RR1 is not a quality proxy "
            "because the Stop cohort has the higher median; and closed CHoCH confirmation is too "
            "rare in this early-entry cohort to require as a hard gate. Continue collecting "
            "independent Replay windows before changing V2 or Entry/SL/TP."
        ),
    }
    walk_forward_filter_audit = _build_early_reversal_filter_walk_forward(early_pairs)
    early_reversal_discriminator_audit = {
        "version": EARLY_REVERSAL_CANDIDATE_DISCRIMINATOR_SCHEMA,
        "status": "READY_DIAGNOSTIC_ONLY" if discriminator_records else "UNAVAILABLE",
        "diagnostic_only": True,
        "early_setup_count": len(early_pairs),
        "early_outcome_counts": early_outcome_counts,
        "comparison_cohort_counts": {
            "low_progress_stop_count": low_total,
            "tp1_winner_count": winner_total,
            "other_stop_diagnosis_excluded_count": early_outcome_counts["OTHER_STOP"],
            "unresolved_or_ambiguous_excluded_count": early_outcome_counts["UNRESOLVED"],
        },
        "candidate_snapshot_status_counts": discriminator_snapshot_status_counts,
        "valid_comparison_case_count": len(discriminator_records),
        "feature_distributions": discriminator_feature_distributions,
        "candidate_time_feature_review": candidate_time_feature_review,
        "candidate_only_filter_scenarios": discriminator_scenarios,
        "chronological_walk_forward_audit": walk_forward_filter_audit,
        "base_filter_hard_case_audit": base_filter_hard_case_audit,
        "interpretation_policy": (
            "The contrast compares only REVERSAL_EARLY STOP cases diagnosed as "
            "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE against TP1-reaching "
            "REVERSAL_EARLY cases. Other Stop diagnoses and unresolved outcomes are excluded "
            "and counted separately. Feature values come only from candidate_context snapshots "
            "whose snapshot_time_utc is present and no later than candidate_time. Outcomes and "
            "Stop diagnosis define the retrospective comparison labels only; they are never "
            "used as candidate-time predictors or V2 gate inputs. This is one Replay window, "
            "not independent OOS validation and not a production filter."
        ),
    }
    early_stop_cause_audit["candidate_vs_tp1_discriminator_audit"] = early_reversal_discriminator_audit

    return {
        "version": REVERSAL_GATE_OUTCOME_SEPARATION_SCHEMA,
        "status": "DESCRIPTIVE_ONLY_NOT_OOS_VALIDATED",
        "candidate_feature_breakdowns": feature_breakdowns,
        "candidate_filter_scenarios": candidate_filter_scenarios,
        "post_entry_stop_diagnosis": {
            "stop_case_count": len(stop_pairs),
            "diagnosis_present_count": diagnosed_count,
            "diagnosis_missing_count": len(stop_pairs) - diagnosed_count,
            "diagnosis_counts": diagnosis_counts,
            "axis_finding_counts": axis_counts,
            "early_reversal_stop_cause_audit": early_stop_cause_audit,
            "use_policy": "POST_ENTRY_DIAGNOSTIC_ONLY_NEVER_USED_AS_CANDIDATE_FILTER",
        },
        "interpretation_limits": [
            "Candidate features are frozen as-of candidate time; outcomes are joined only after each gate decision is computed.",
            "Stop rate uses only resolved STOP_BEFORE_TP1 and TP1_REACHED cases; unresolved, ambiguous and right-censored cases are shown separately and excluded from that denominator.",
            "Filter scenarios are counterfactual cohort descriptions, not promoted entry rules or evidence of causality.",
            "Single-factor, conjunctive-opposition and reversal-event-freshness rows are stress tests only; no candidate filter is promoted to live use.",
            "Reversal event age is read from the frozen candidate-time snapshot; freshness cohorts are descriptive, may be correlated with setup identity and require independent-window validation.",
            "The sample is a single Replay window and is not independent out-of-sample validation.",
            "OHLC touch outcomes are not verified fills; fees, spread and slippage are not modeled.",
        ],
        "scope_note": (
            "This audit measures whether frozen candidate-time feature groups separate later Replay outcomes. "
            "The post-entry Stop diagnosis is descriptive only. Nothing in this audit changes Decision Engine V2 "
            "or Entry/SL/TP authority."
        ),
    }




def build_entry_tp_outcome_signature_audit(report: dict) -> dict:
    """Compare frozen candidate-time features across distinct TP outcome cohorts."""
    execution = ((report.get("summary") or {}).get("entry_decision_ohlc_execution_audit") or {})
    cases = execution.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("Replay execution cases must be a list for Entry TP outcome audit.")

    outcome_labels = {
        "TP2_REACHED_AFTER_TP1": "TP2",
        "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON": "TP1_ONLY",
        "TP1_THEN_STOP_BEFORE_TP2": "TP1_THEN_STOP",
        "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END": "TP1_UNRESOLVED",
        "TP1_REACHED_TP2_UNRESOLVED_DATA_GAP": "TP1_UNRESOLVED",
        "STOP_BEFORE_TP1": "STOP_BEFORE_TP1",
    }
    labels = ("TP2", "TP1_ONLY", "TP1_THEN_STOP", "TP1_UNRESOLVED", "STOP_BEFORE_TP1")
    seen = set()
    valid = []
    duplicate_setup_id_count = 0
    missing_context_count = 0
    invalid_snapshot_count = 0
    excluded_other_outcome_count = 0

    def numeric(value):
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return value if math.isfinite(value) else None

    def int_value(value):
        try:
            result = int(value)
            return result if result >= 0 else None
        except (TypeError, ValueError, OverflowError):
            return None

    def side_alignment(state, side):
        value = str(state or "UNKNOWN").strip().upper()
        expected = "BULLISH_HH_HL" if side == "LONG" else "BEARISH_LH_LL"
        opposite = "BEARISH_LH_LL" if side == "LONG" else "BULLISH_HH_HL"
        if value == expected:
            return "ALIGNED"
        if value == opposite:
            return "OPPOSED"
        return "MIXED_OR_UNKNOWN"

    def flow_class(context):
        state = str(context.get("flow_alignment_state") or "UNKNOWN").strip().upper()
        if state in {"ALL_KNOWN_LANES_SUPPORT", "SUPPORT_MAJORITY"}:
            return "SUPPORT"
        if state == "OPPOSITION_MAJORITY":
            return "OPPOSED"
        if state == "MIXED":
            return "MIXED"
        return "UNKNOWN"

    def median(values):
        clean = sorted(value for value in values if isinstance(value, (int, float)) and math.isfinite(value))
        if not clean:
            return None
        middle = len(clean) // 2
        result = clean[middle] if len(clean) % 2 else (clean[middle - 1] + clean[middle]) / 2.0
        return round(result, 6)

    for case in cases:
        if not isinstance(case, dict):
            continue
        setup_id = str(case.get("setup_id") or "").strip()
        if not setup_id or setup_id in seen:
            duplicate_setup_id_count += 1
            continue
        seen.add(setup_id)
        outcome = str(case.get("outcome") or "").strip().upper()
        label = outcome_labels.get(outcome)
        if label is None:
            excluded_other_outcome_count += 1
            continue
        context = case.get("candidate_context")
        if not isinstance(context, dict) or not context:
            missing_context_count += 1
            continue
        candidate_ms = _execution_timestamp_ms(case.get("candidate_time_ms"))
        if candidate_ms is None:
            candidate_ms = _execution_timestamp_ms(case.get("candidate_time_utc"))
        snapshot_ms = _execution_timestamp_ms(context.get("snapshot_time_utc"))
        if candidate_ms is None or snapshot_ms is None or snapshot_ms > candidate_ms:
            invalid_snapshot_count += 1
            continue
        side = str(case.get("side") or context.get("side") or "").strip().upper()
        if side not in {"LONG", "SHORT"}:
            invalid_snapshot_count += 1
            continue
        flow = flow_class(context)
        structure_1h = side_alignment(context.get("structure_1h"), side)
        structure_4h = side_alignment(context.get("structure_4h"), side)
        shadow_profile = context.get("entry_context_shadow_profile")
        shadow_profile = shadow_profile if isinstance(shadow_profile, dict) else {}
        shadow_state = str(
            context.get("entry_context_shadow_state")
            or shadow_profile.get("profile_state")
            or "NOT_CAPTURED"
        ).strip().upper()
        shadow_flow_state = str(
            context.get("entry_context_shadow_flow_state")
            or shadow_profile.get("flow_state")
            or "NOT_CAPTURED"
        ).strip().upper()
        shadow_1h_alignment = str(
            context.get("entry_context_shadow_1h_alignment")
            or ((shadow_profile.get("structure_side_alignment") or {}).get("1h"))
            or "NOT_CAPTURED"
        ).strip().upper()
        known_flow = flow != "UNKNOWN"
        valid.append({
            "setup_id": setup_id,
            "source": str(case.get("source") or context.get("source_code") or "UNKNOWN").strip().upper() or "UNKNOWN",
            "side": side,
            "outcome": label,
            "candidate_time_ms": candidate_ms,
            "snapshot_time_ms": snapshot_ms,
            "flow": flow,
            "flow_known": known_flow,
            "structure_1h": structure_1h,
            "structure_4h": structure_4h,
            "flow_and_1h_support": flow == "SUPPORT" and structure_1h == "ALIGNED",
            "entry_context_shadow_state": shadow_state,
            "entry_context_shadow_flow_state": shadow_flow_state,
            "entry_context_shadow_1h_alignment": shadow_1h_alignment,
            "sweep_reclaim": str(context.get("sweep_reclaim_evidence_state") or "UNKNOWN").strip().upper(),
            "reversal_event_type": str(context.get("reversal_event_type") or "UNKNOWN").strip().upper(),
            "event_age_15m_bars": int_value(context.get("reversal_event_age_15m_bars")),
            "target_quality": str(context.get("target_quality_state") or "UNKNOWN").strip().upper(),
            "crowding_risk": str(context.get("crowding_risk") or "UNKNOWN").strip().upper(),
            "score": numeric(context.get("score")),
            "risk_reward_1": numeric(context.get("risk_reward_1")),
            "risk_pct": numeric(context.get("risk_pct")),
            "intraday_structure": str(context.get("intraday_structure_alignment_state") or "UNKNOWN").strip().upper(),
        })

    def summarize(items):
        count = len(items)
        flow_known = [x for x in items if x["flow_known"]]
        structure_1h_known = [x for x in items if x["structure_1h"] != "MIXED_OR_UNKNOWN"]
        structure_4h_known = [x for x in items if x["structure_4h"] != "MIXED_OR_UNKNOWN"]
        flow_support = sum(1 for x in flow_known if x["flow"] == "SUPPORT")
        structure_1h_aligned = sum(1 for x in structure_1h_known if x["structure_1h"] == "ALIGNED")
        structure_4h_aligned = sum(1 for x in structure_4h_known if x["structure_4h"] == "ALIGNED")
        both = sum(1 for x in items if x["flow_and_1h_support"])
        event_age_known = [x for x in items if x["event_age_15m_bars"] is not None]
        sweep_known = [x for x in items if x["sweep_reclaim"] != "UNKNOWN"]
        shadow_counts = {
            state: sum(1 for x in items if x["entry_context_shadow_state"] == state)
            for state in sorted({x["entry_context_shadow_state"] for x in items})
        }
        shadow_captured = [
            x for x in items
            if x["entry_context_shadow_state"] not in {"NOT_CAPTURED", "INSUFFICIENT_CONTEXT"}
        ]
        return {
            "case_count": count,
            "side_counts": {
                side: sum(1 for x in items if x["side"] == side)
                for side in ("LONG", "SHORT") if any(x["side"] == side for x in items)
            },
            "flow_state_counts": {
                state: sum(1 for x in items if x["flow"] == state)
                for state in ("SUPPORT", "OPPOSED", "MIXED", "UNKNOWN")
                if any(x["flow"] == state for x in items)
            },
            "flow_support_count": flow_support,
            "flow_known_count": len(flow_known),
            "flow_support_rate_pct": round(100.0 * flow_support / len(flow_known), 2) if flow_known else None,
            "flow_support_wilson_95_ci_pct": _wilson_95(flow_support, len(flow_known)),
            "structure_1h_alignment_counts": {
                state: sum(1 for x in items if x["structure_1h"] == state)
                for state in ("ALIGNED", "OPPOSED", "MIXED_OR_UNKNOWN")
                if any(x["structure_1h"] == state for x in items)
            },
            "structure_1h_aligned_count": structure_1h_aligned,
            "structure_1h_known_count": len(structure_1h_known),
            "structure_1h_aligned_rate_pct": round(100.0 * structure_1h_aligned / len(structure_1h_known), 2) if structure_1h_known else None,
            "structure_4h_alignment_counts": {
                state: sum(1 for x in items if x["structure_4h"] == state)
                for state in ("ALIGNED", "OPPOSED", "MIXED_OR_UNKNOWN")
                if any(x["structure_4h"] == state for x in items)
            },
            "structure_4h_aligned_count": structure_4h_aligned,
            "structure_4h_known_count": len(structure_4h_known),
            "structure_4h_aligned_rate_pct": round(100.0 * structure_4h_aligned / len(structure_4h_known), 2) if structure_4h_known else None,
            "flow_and_1h_support_count": both,
            "flow_and_1h_support_rate_pct_of_cohort": round(100.0 * both / count, 2) if count else None,
            "entry_context_shadow_state_counts": shadow_counts,
            "entry_context_shadow_captured_count": len(shadow_captured),
            "entry_context_shadow_joint_support_count": sum(
                1 for x in shadow_captured
                if x["entry_context_shadow_state"] == "FLOW_AND_1H_SUPPORT"
            ),
            "entry_context_shadow_flow_state_counts": {
                state: sum(1 for x in shadow_captured if x["entry_context_shadow_flow_state"] == state)
                for state in sorted({x["entry_context_shadow_flow_state"] for x in shadow_captured})
            },
            "entry_context_shadow_1h_alignment_counts": {
                state: sum(1 for x in shadow_captured if x["entry_context_shadow_1h_alignment"] == state)
                for state in sorted({x["entry_context_shadow_1h_alignment"] for x in shadow_captured})
            },
            "intraday_structure_alignment_counts": {
                state: sum(1 for x in items if x["intraday_structure"] == state)
                for state in sorted({x["intraday_structure"] for x in items})
            },
            "sweep_reclaim_confirmed_count": sum(1 for x in sweep_known if x["sweep_reclaim"] == "CONFIRMED_SWEEP_RECLAIM_AND_REJECTION"),
            "sweep_reclaim_known_count": len(sweep_known),
            "event_age_1_count": sum(1 for x in event_age_known if x["event_age_15m_bars"] == 1),
            "event_age_known_count": len(event_age_known),
            "target_quality_counts": {
                state: sum(1 for x in items if x["target_quality"] == state)
                for state in sorted({x["target_quality"] for x in items})
            },
            "crowding_risk_counts": {
                state: sum(1 for x in items if x["crowding_risk"] == state)
                for state in sorted({x["crowding_risk"] for x in items})
            },
            "median_score": median([x["score"] for x in items]),
            "median_risk_reward_1": median([x["risk_reward_1"] for x in items]),
            "median_risk_pct": median([x["risk_pct"] for x in items]),
        }

    def group(items, key_fn):
        result = {}
        for item in items:
            key = key_fn(item)
            result.setdefault(key, []).append(item)
        return {key: summarize(group_items) for key, group_items in sorted(result.items())}

    by_outcome = group(valid, lambda x: x["outcome"])
    by_source_outcome = group(valid, lambda x: x["source"] + "|" + x["outcome"])
    by_source_side_outcome = group(valid, lambda x: x["source"] + "|" + x["side"] + "|" + x["outcome"])
    outcome_counts = {label: int((by_outcome.get(label) or {}).get("case_count") or 0) for label in labels}
    return {
        "version": ENTRY_TP_SIGNATURE_SCHEMA,
        "status": "READY" if valid else "UNAVAILABLE_NO_VALID_CANDIDATE_SNAPSHOTS",
        "diagnostic_only": True,
        "shadow_only": True,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "unit_of_analysis": "ONE_UNIQUE_SETUP_ID_WITH_FROZEN_AS_OF_CANDIDATE_CONTEXT",
        "all_execution_case_count": len(cases),
        "valid_candidate_snapshot_count": len(valid),
        "candidate_context_missing_count": missing_context_count,
        "candidate_snapshot_invalid_or_lookahead_count": invalid_snapshot_count,
        "duplicate_setup_id_count": duplicate_setup_id_count,
        "excluded_other_outcome_count": excluded_other_outcome_count,
        "case_count_by_outcome": outcome_counts,
        "by_outcome": by_outcome,
        "by_source_outcome": by_source_outcome,
        "by_source_side_outcome": by_source_side_outcome,
        "feature_policy": (
            "Only candidate_context snapshots with snapshot_time_utc <= candidate_time are admitted. "
            "Flow and 1H/4H structure are normalized to the setup side. Outcome labels are retrospective "
            "cohort labels only and are never predictors. Missing and mixed values remain separate."
        ),
        "sample_size_policy": (
            "All cohorts and source/side subgroups are descriptive. Wilson 95% intervals are reported "
            "for Flow support; small samples are not promoted to filters or Decision Engine rules."
        ),
        "limitations": [
            "The cohort is one saved Replay window and is not independent out-of-sample validation.",
            "Entry, TP1, TP2 and Stop labels are estimated OHLC touch outcomes, not verified fills.",
            "This audit summarizes frozen candidate-time context; it does not rerun HistoricalReplayEngine.",
            "No result from this audit is fed into live analysis or Decision Engine V2.",
        ],
        "scope_note": (
            "This audit separates TP2, TP1-only and TP1-then-Stop at the moment the candidate appeared, "
            "with STOP_BEFORE_TP1 shown only as a comparison cohort. It changes no Entry/SL/TP authority."
        ),
    }


def build_entry_tp_outcome_signature_panel(audit: dict) -> str:
    audit = audit if isinstance(audit, dict) else {}
    rows = []
    groups = audit.get("by_source_outcome") or {}
    for key, stats in groups.items():
        try:
            source, outcome = key.split("|", 1)
        except ValueError:
            source, outcome = key, "UNKNOWN"
        flow = stats.get("flow_support_rate_pct")
        s1h = stats.get("structure_1h_aligned_rate_pct")
        s4h = stats.get("structure_4h_aligned_rate_pct")
        both = stats.get("flow_and_1h_support_rate_pct_of_cohort")
        age1 = stats.get("event_age_1_count", 0)
        age_known = stats.get("event_age_known_count", 0)
        sweep = stats.get("sweep_reclaim_confirmed_count", 0)
        sweep_known = stats.get("sweep_reclaim_known_count", 0)
        shadow_counts = stats.get("entry_context_shadow_state_counts") or {}
        shadow_text = ", ".join(
            f"{name} {value}" for name, value in sorted(shadow_counts.items())
        ) or "—"
        def percent(value):
            return f"{value:.1f}%" if isinstance(value, (int, float)) else "—"
        rows.append(
            "<tr>"
            f"<td>{escape(source)}</td><td>{escape(outcome)}</td><td>{stats.get('case_count', 0)}</td>"
            f"<td>{percent(flow)} ({stats.get('flow_support_count', 0)}/{stats.get('flow_known_count', 0)})</td>"
            f"<td>{percent(s1h)} ({stats.get('structure_1h_aligned_count', 0)}/{stats.get('structure_1h_known_count', 0)})</td>"
            f"<td>{percent(s4h)} ({stats.get('structure_4h_aligned_count', 0)}/{stats.get('structure_4h_known_count', 0)})</td>"
            f"<td>{percent(both)} ({stats.get('flow_and_1h_support_count', 0)}/{stats.get('case_count', 0)})</td>"
            f"<td>{age1}/{age_known}</td><td>{sweep}/{sweep_known}</td>"
            f"<td>{escape(shadow_text)}</td>"
            f"<td>{stats.get('median_score') if stats.get('median_score') is not None else '—'}</td>"
            f"<td>{stats.get('median_risk_reward_1') if stats.get('median_risk_reward_1') is not None else '—'}</td>"
            "</tr>"
        )
    if not rows:
        rows.append('<tr><td colspan="12">No valid as-of candidate snapshots.</td></tr>')
    summary = (
        f"Status: {escape(str(audit.get('status') or 'UNAVAILABLE'))} · "
        f"Valid candidate snapshots: {audit.get('valid_candidate_snapshot_count', 0)} · "
        f"TP2: {(audit.get('case_count_by_outcome') or {}).get('TP2', 0)} · "
        f"TP1 only: {(audit.get('case_count_by_outcome') or {}).get('TP1_ONLY', 0)} · "
        f"TP1 then Stop: {(audit.get('case_count_by_outcome') or {}).get('TP1_THEN_STOP', 0)} · "
        f"Stop before TP1: {(audit.get('case_count_by_outcome') or {}).get('STOP_BEFORE_TP1', 0)}"
    )
    return (
        ENTRY_TP_SIGNATURE_PANEL_START
        + f'<p id="entryTpOutcomeSignatureSummary">{summary}</p>'
        + '<p class="muted">Snapshot features are frozen at Candidate time. Structure alignment is side-aware. '
        'The Stop-before-TP1 group is a comparator only; it is not used to justify broad Stop optimization.</p>'
        + "<table><thead><tr><th>Source</th><th>Outcome</th><th>N</th><th>Flow support</th><th>1H aligned</th>"
        "<th>4H aligned</th><th>Flow + 1H</th><th>Event age 1</th><th>Sweep/reclaim confirmed</th>"
        "<th>Entry shadow profile</th><th>Median score</th><th>Median RR1</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
        + f'<p class="muted">{escape(str(audit.get("feature_policy") or ""))}</p>'
        + f'<p class="muted">{escape(str(audit.get("limitations", [""])[0]))}</p>'
        + ENTRY_TP_SIGNATURE_PANEL_END
    )


def _self_test_entry_tp_outcome_signature_audit() -> None:
    sample = {
        "summary": {
            "entry_decision_ohlc_execution_audit": {
                "cases": [
                    {
                        "setup_id": "TP2_A", "source": "REVERSAL_EARLY", "side": "LONG",
                        "outcome": "TP2_REACHED_AFTER_TP1", "candidate_time_utc": "2026-01-01T00:15:00+00:00",
                        "candidate_context": {
                            "snapshot_time_utc": "2026-01-01T00:15:00+00:00", "side": "LONG",
                            "flow_alignment_state": "SUPPORT_MAJORITY", "structure_1h": "BULLISH_HH_HL",
                            "entry_context_shadow_state": "FLOW_AND_1H_SUPPORT",
                            "entry_context_shadow_flow_state": "PARTIAL_SUPPORT",
                            "entry_context_shadow_1h_alignment": "ALIGNED",
                            "structure_4h": "RANGE_OR_MIXED", "score": 70, "risk_reward_1": 1.8,
                            "reversal_event_age_15m_bars": 1, "sweep_reclaim_evidence_state": "CONFIRMED_SWEEP_RECLAIM_AND_REJECTION",
                        },
                    },
                    {
                        "setup_id": "TP1_ONLY_A", "source": "REVERSAL_EARLY", "side": "LONG",
                        "outcome": "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON", "candidate_time_utc": "2026-01-01T00:30:00+00:00",
                        "candidate_context": {
                            "snapshot_time_utc": "2026-01-01T00:30:00+00:00", "side": "LONG",
                            "flow_alignment_state": "MIXED", "structure_1h": "BEARISH_LH_LL",
                            "structure_4h": "RANGE_OR_MIXED", "score": 68, "risk_reward_1": 1.7,
                            "reversal_event_age_15m_bars": 1, "sweep_reclaim_evidence_state": "CONFIRMED_SWEEP_RECLAIM_AND_REJECTION",
                        },
                    },
                    {
                        "setup_id": "AFTER_TP1_STOP_A", "source": "BREAKOUT_RETEST", "side": "SHORT",
                        "outcome": "TP1_THEN_STOP_BEFORE_TP2", "candidate_time_utc": "2026-01-01T00:45:00+00:00",
                        "candidate_context": {
                            "snapshot_time_utc": "2026-01-01T00:45:00+00:00", "side": "SHORT",
                            "flow_alignment_state": "ALL_KNOWN_LANES_SUPPORT", "structure_1h": "BEARISH_LH_LL",
                            "structure_4h": "BEARISH_LH_LL", "score": 82, "risk_reward_1": 2.0,
                        },
                    },
                    {
                        "setup_id": "STOP_A", "source": "REVERSAL_EARLY", "side": "LONG",
                        "outcome": "STOP_BEFORE_TP1", "candidate_time_utc": "2026-01-01T01:00:00+00:00",
                        "candidate_context": {
                            "snapshot_time_utc": "2026-01-01T01:00:00+00:00", "side": "LONG",
                            "flow_alignment_state": "OPPOSITION_MAJORITY", "structure_1h": "BEARISH_LH_LL",
                        },
                    },
                    {
                        "setup_id": "LOOKAHEAD_A", "source": "REVERSAL_EARLY", "side": "LONG",
                        "outcome": "TP2_REACHED_AFTER_TP1", "candidate_time_utc": "2026-01-01T01:15:00+00:00",
                        "candidate_context": {
                            "snapshot_time_utc": "2026-01-01T01:30:00+00:00", "side": "LONG",
                            "flow_alignment_state": "SUPPORT_MAJORITY",
                        },
                    },
                ]
            }
        }
    }
    result = build_entry_tp_outcome_signature_audit(sample)
    assert result["case_count_by_outcome"]["TP2"] == 1, result
    assert result["case_count_by_outcome"]["TP1_ONLY"] == 1, result
    assert result["case_count_by_outcome"]["TP1_THEN_STOP"] == 1, result
    assert result["case_count_by_outcome"]["STOP_BEFORE_TP1"] == 1, result
    assert result["candidate_snapshot_invalid_or_lookahead_count"] == 1, result
    tp2 = result["by_source_outcome"]["REVERSAL_EARLY|TP2"]
    assert tp2["flow_support_count"] == 1 and tp2["structure_1h_aligned_count"] == 1, tp2
    assert tp2["entry_context_shadow_state_counts"] == {"FLOW_AND_1H_SUPPORT": 1}, tp2
    assert tp2["entry_context_shadow_joint_support_count"] == 1, tp2
    tp1_only = result["by_source_outcome"]["REVERSAL_EARLY|TP1_ONLY"]
    assert tp1_only["structure_1h_alignment_counts"]["OPPOSED"] == 1, tp1_only



def _summarize_tp1_continuation_signature(items: list[dict]) -> dict:
    """Summarize Flow and 1H side-alignment jointly, preserving known denominators."""
    flow_support_states = {"ALL_KNOWN_LANES_SUPPORT", "SUPPORT_MAJORITY"}
    flow_known = [
        item for item in items
        if str(item.get("flow_alignment_state") or "UNKNOWN").upper() != "UNKNOWN"
    ]
    flow_support = [
        item for item in flow_known
        if str(item.get("flow_alignment_state") or "").upper() in flow_support_states
    ]
    structure_known = [
        item for item in items
        if str(item.get("structure_1h_side_alignment") or "MIXED_OR_UNKNOWN").upper()
        != "MIXED_OR_UNKNOWN"
    ]
    structure_aligned = [
        item for item in structure_known
        if str(item.get("structure_1h_side_alignment") or "").upper() == "ALIGNED"
    ]
    joint_known = [
        item for item in items
        if str(item.get("flow_alignment_state") or "UNKNOWN").upper() != "UNKNOWN"
        and str(item.get("structure_1h_side_alignment") or "MIXED_OR_UNKNOWN").upper()
        != "MIXED_OR_UNKNOWN"
    ]
    joint_support = [
        item for item in joint_known
        if str(item.get("flow_alignment_state") or "").upper() in flow_support_states
        and str(item.get("structure_1h_side_alignment") or "").upper() == "ALIGNED"
    ]

    signature_counts = {}
    for item in items:
        flow = str(item.get("flow_alignment_state") or "UNKNOWN").upper()
        structure = str(item.get("structure_1h_side_alignment") or "MIXED_OR_UNKNOWN").upper()
        flow_is_known = flow != "UNKNOWN"
        structure_is_known = structure != "MIXED_OR_UNKNOWN"
        if not flow_is_known and not structure_is_known:
            label = "INSUFFICIENT_CONTEXT"
        elif flow in flow_support_states and structure == "ALIGNED":
            label = "FLOW_AND_1H_SUPPORT"
        elif flow in flow_support_states:
            label = "FLOW_ONLY_SUPPORT"
        elif structure == "ALIGNED":
            label = "STRUCTURE_1H_ONLY_SUPPORT"
        else:
            label = "NEITHER_SUPPORT"
        signature_counts[label] = signature_counts.get(label, 0) + 1

    return {
        "flow_support_count": len(flow_support),
        "flow_known_count": len(flow_known),
        "flow_support_rate_pct": round(100.0 * len(flow_support) / len(flow_known), 2) if flow_known else None,
        "flow_support_wilson_95_ci_pct": _wilson_95(len(flow_support), len(flow_known)),
        "structure_1h_aligned_count": len(structure_aligned),
        "structure_1h_known_count": len(structure_known),
        "structure_1h_aligned_rate_pct": round(100.0 * len(structure_aligned) / len(structure_known), 2) if structure_known else None,
        "structure_1h_aligned_wilson_95_ci_pct": _wilson_95(len(structure_aligned), len(structure_known)),
        "joint_flow_1h_support_count": len(joint_support),
        "joint_flow_1h_known_count": len(joint_known),
        "joint_flow_1h_support_rate_pct": round(100.0 * len(joint_support) / len(joint_known), 2) if joint_known else None,
        "joint_flow_1h_support_wilson_95_ci_pct": _wilson_95(len(joint_support), len(joint_known)),
        "joint_flow_1h_support_rate_pct_of_all_cases": round(100.0 * len(joint_support) / len(items), 2) if items else None,
        "continuation_signature_state_counts": dict(sorted(signature_counts.items())),
        "continuation_signature_policy": (
            "FLOW_AND_1H_SUPPORT is a research descriptor only. It is not an Entry gate, "
            "position-sizing rule, or instruction to hold TP2."
        ),
    }


def _summarize_tp1_post_price_path(items: list[dict]) -> dict:
    """Describe post-TP1 price behaviour; this is retrospective cohort analysis only."""
    count = len(items)
    metrics = {
        "snapshot_close_above_tp1_count": 0,
        "snapshot_close_at_or_below_tp1_count": 0,
        "any_tp1_retest_count": 0,
        "repeated_tp1_retest_count": 0,
        "all_closes_adverse_count": 0,
        "at_least_one_favorable_close_count": 0,
        "max_adverse_streak_ge_2_count": 0,
        "max_adverse_streak_ge_3_count": 0,
        "post_tp1_mfe_gt_mae_count": 0,
    }
    retest_bars = []
    adverse_rates = []
    max_streaks = []
    mfe_values = []
    mae_values = []

    for item in items:
        price = item.get("price") or {}
        displacement = price.get("close_displacement_from_tp1_r")
        retests = int(price.get("tp1_retest_bar_count") or 0)
        adverse = int(price.get("adverse_close_count") or 0)
        favorable = int(price.get("favorable_close_count") or 0)
        bars = int(item.get("bars_after_tp1") or 0)
        streak = int(price.get("max_consecutive_adverse_closes") or 0)
        mfe = price.get("post_tp1_mfe_r")
        mae = price.get("post_tp1_mae_r")

        if isinstance(displacement, (int, float)) and math.isfinite(displacement):
            key = (
                "snapshot_close_above_tp1_count"
                if displacement > 0 else "snapshot_close_at_or_below_tp1_count"
            )
            metrics[key] += 1
        if retests > 0:
            metrics["any_tp1_retest_count"] += 1
        if retests >= 2:
            metrics["repeated_tp1_retest_count"] += 1
        if bars > 0 and adverse == bars:
            metrics["all_closes_adverse_count"] += 1
        if favorable > 0:
            metrics["at_least_one_favorable_close_count"] += 1
        if streak >= 2:
            metrics["max_adverse_streak_ge_2_count"] += 1
        if streak >= 3:
            metrics["max_adverse_streak_ge_3_count"] += 1
        if (
            isinstance(mfe, (int, float)) and math.isfinite(mfe)
            and isinstance(mae, (int, float)) and math.isfinite(mae)
            and mfe > mae
        ):
            metrics["post_tp1_mfe_gt_mae_count"] += 1

        retest_bars.append(retests)
        adverse_rate = price.get("adverse_close_rate_pct")
        if isinstance(adverse_rate, (int, float)) and math.isfinite(adverse_rate):
            adverse_rates.append(float(adverse_rate))
        max_streaks.append(streak)
        if isinstance(mfe, (int, float)) and math.isfinite(mfe):
            mfe_values.append(float(mfe))
        if isinstance(mae, (int, float)) and math.isfinite(mae):
            mae_values.append(float(mae))

    def rate(key):
        value = metrics[key]
        return {
            "count": value,
            "denominator": count,
            "rate_pct": round(100.0 * value / count, 2) if count else None,
            "wilson_95_ci_pct": _wilson_95(value, count),
        }

    def median(values):
        clean = sorted(values)
        if not clean:
            return None
        middle = len(clean) // 2
        result = clean[middle] if len(clean) % 2 else (clean[middle - 1] + clean[middle]) / 2.0
        return round(result, 6)

    return {
        "case_count": count,
        "snapshot_close_above_tp1": rate("snapshot_close_above_tp1_count"),
        "snapshot_close_at_or_below_tp1": rate("snapshot_close_at_or_below_tp1_count"),
        "any_tp1_retest": rate("any_tp1_retest_count"),
        "repeated_tp1_retest": rate("repeated_tp1_retest_count"),
        "all_closes_adverse": rate("all_closes_adverse_count"),
        "at_least_one_favorable_close": rate("at_least_one_favorable_close_count"),
        "max_adverse_streak_ge_2": rate("max_adverse_streak_ge_2_count"),
        "max_adverse_streak_ge_3": rate("max_adverse_streak_ge_3_count"),
        "post_tp1_mfe_gt_mae": rate("post_tp1_mfe_gt_mae_count"),
        "median_tp1_retest_bar_count": median(retest_bars),
        "median_adverse_close_rate_pct": median(adverse_rates),
        "median_max_adverse_streak": median(max_streaks),
        "median_post_tp1_mfe_r": median(mfe_values),
        "median_post_tp1_mae_r": median(mae_values),
        "definition_note": (
            "Retest counts closed 15M bars whose range touches TP1; repeated means at least two such bars. "
            "All-adverse means every close in the snapshot horizon is on the adverse side of TP1. "
            "MFE>MAE compares favourable and adverse excursion from TP1 in R units. "
            "These are retrospective descriptions, not predictive filters."
        ),
    }


def _self_test_tp1_post_price_path() -> None:
    """Test post-TP1 price-path distributions and denominators."""
    samples = [
        {
            "bars_after_tp1": 2,
            "price": {
                "close_displacement_from_tp1_r": 0.2,
                "tp1_retest_bar_count": 2,
                "adverse_close_count": 2,
                "favorable_close_count": 0,
                "max_consecutive_adverse_closes": 2,
                "post_tp1_mfe_r": 0.2,
                "post_tp1_mae_r": 0.1,
                "adverse_close_rate_pct": 100.0,
            },
        },
        {
            "bars_after_tp1": 2,
            "price": {
                "close_displacement_from_tp1_r": -0.1,
                "tp1_retest_bar_count": 0,
                "adverse_close_count": 1,
                "favorable_close_count": 1,
                "max_consecutive_adverse_closes": 1,
                "post_tp1_mfe_r": 0.1,
                "post_tp1_mae_r": 0.2,
                "adverse_close_rate_pct": 50.0,
            },
        },
    ]
    result = _summarize_tp1_post_price_path(samples)
    assert result["case_count"] == 2, result
    assert result["snapshot_close_above_tp1"]["count"] == 1, result
    assert result["any_tp1_retest"]["count"] == 1, result
    assert result["repeated_tp1_retest"]["count"] == 1, result
    assert result["all_closes_adverse"]["count"] == 1, result
    assert result["at_least_one_favorable_close"]["count"] == 1, result
    assert result["max_adverse_streak_ge_2"]["count"] == 1, result
    assert result["post_tp1_mfe_gt_mae"]["count"] == 1, result


def _self_test_tp1_continuation_signature() -> None:
    """Ensure joint metrics use known denominators and preserve unknown values."""
    samples = [
        {"flow_alignment_state": "SUPPORT_MAJORITY", "structure_1h_side_alignment": "ALIGNED"},
        {"flow_alignment_state": "ALL_KNOWN_LANES_SUPPORT", "structure_1h_side_alignment": "OPPOSED"},
        {"flow_alignment_state": "MIXED", "structure_1h_side_alignment": "ALIGNED"},
        {"flow_alignment_state": "UNKNOWN", "structure_1h_side_alignment": "MIXED_OR_UNKNOWN"},
        {"flow_alignment_state": "OPPOSITION_MAJORITY", "structure_1h_side_alignment": "MIXED_OR_UNKNOWN"},
    ]
    result = _summarize_tp1_continuation_signature(samples)
    assert result["flow_support_count"] == 2, result
    assert result["flow_known_count"] == 4, result
    assert result["structure_1h_aligned_count"] == 2, result
    assert result["structure_1h_known_count"] == 3, result
    assert result["joint_flow_1h_support_count"] == 1, result
    assert result["joint_flow_1h_known_count"] == 3, result
    assert result["continuation_signature_state_counts"] == {
        "FLOW_AND_1H_SUPPORT": 1,
        "FLOW_ONLY_SUPPORT": 1,
        "INSUFFICIENT_CONTEXT": 1,
        "NEITHER_SUPPORT": 1,
        "STRUCTURE_1H_ONLY_SUPPORT": 1,
    }, result


def build_tp1_continuation_audit(report: dict, csv_text: str) -> dict:
    """Compare strictly as-of 15M snapshots after TP1; outcome labels are retrospective only."""
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    cases = execution.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("Replay execution cases must be a list for TP1 continuation audit.")

    reader = csv.DictReader(io.StringIO(str(csv_text or "").lstrip("\ufeff")))
    timeline = []
    invalid_rows = 0
    for raw in reader:
        try:
            close_ms = int(raw.get("close_time_ms") or 0)
        except (TypeError, ValueError, OverflowError):
            invalid_rows += 1
            continue
        if close_ms <= 0:
            invalid_rows += 1
            continue
        values = {}
        valid = True
        for key in ("replay_open", "replay_high", "replay_low", "replay_close"):
            try:
                value = float(raw.get(key))
            except (TypeError, ValueError, OverflowError):
                valid = False
                break
            if not math.isfinite(value):
                valid = False
                break
            values[key] = value
        if not valid:
            invalid_rows += 1
            continue
        if (
            values["replay_low"] <= 0
            or values["replay_high"] < max(values["replay_open"], values["replay_close"], values["replay_low"])
            or values["replay_low"] > min(values["replay_open"], values["replay_close"])
        ):
            invalid_rows += 1
            continue
        timeline.append({
            "close_time_ms": close_ms,
            "open_time_ms": close_ms - 899999,
            "ohlc": values,
            "raw": raw,
        })
    timeline.sort(key=lambda item: item["close_time_ms"])
    rows_by_open = {item["open_time_ms"]: item for item in timeline}

    def number(value):
        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return result if math.isfinite(result) else None

    def integer(value):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return None

    def median(values):
        clean = sorted(value for value in values if isinstance(value, (int, float)) and math.isfinite(value))
        if not clean:
            return None
        middle = len(clean) // 2
        result = clean[middle] if len(clean) % 2 else (clean[middle - 1] + clean[middle]) / 2.0
        return round(result, 6)

    def side_alignment(state, side):
        value = str(state or "UNKNOWN").upper()
        expected = "BULLISH_HH_HL" if side == "LONG" else "BEARISH_LH_LL"
        opposite = "BEARISH_LH_LL" if side == "LONG" else "BULLISH_HH_HL"
        if value == expected:
            return "ALIGNED"
        if value == opposite:
            return "OPPOSED"
        return "MIXED_OR_UNKNOWN"

    def flow_state(raw, side):
        lane_fields = {
            "spot_15m": "flow_spot_15m",
            "spot_1h": "flow_spot_1h",
            "futures_15m": "flow_futures_15m",
            "futures_1h": "flow_futures_1h",
        }
        expected = "BULLISH" if side == "LONG" else "BEARISH"
        support = opposed = known = 0
        lane_values = {}
        for lane, field in lane_fields.items():
            value = str(raw.get(field) or "UNKNOWN").upper()
            lane_values[lane] = value
            if value in {"BULLISH", "BEARISH"}:
                known += 1
                if value == expected:
                    support += 1
                else:
                    opposed += 1
        if known == 0:
            state = "UNKNOWN"
        elif support == known:
            state = "ALL_KNOWN_LANES_SUPPORT"
        elif support > opposed:
            state = "SUPPORT_MAJORITY"
        elif opposed > support:
            state = "OPPOSITION_MAJORITY"
        else:
            state = "MIXED"
        return {
            "state": state,
            "support_count": support,
            "opposed_count": opposed,
            "known_count": known,
            "lanes": lane_values,
        }

    def ratio_side_alignment(metric, side):
        if not metric or metric.get("as_of_snapshot") is not True or metric.get("value") is None:
            return "UNKNOWN"
        value = float(metric["value"])
        if abs(value - 1.0) < 1e-9:
            return "NEUTRAL"
        aligned = value > 1.0 if side == "LONG" else value < 1.0
        return "ALIGNED" if aligned else "OPPOSED"

    def metric_asof(raw, value_key, status_key, timestamp_key, snapshot_ms):
        status = str(raw.get(status_key) or "UNKNOWN").upper()
        timestamp = integer(raw.get(timestamp_key))
        value = number(raw.get(value_key))
        if status not in {"PARSED", "READY"} or timestamp is None or timestamp > snapshot_ms or value is None:
            return {
                "value": None,
                "status": status,
                "timestamp_ms": timestamp,
                "as_of_snapshot": False,
            }
        return {
            "value": round(value, 10),
            "status": status,
            "timestamp_ms": timestamp,
            "as_of_snapshot": True,
        }

    outcome_labels = {
        "TP2_REACHED_AFTER_TP1": "TP2",
        "TP1_THEN_STOP_BEFORE_TP2": "STOP_AFTER_TP1",
        "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON": "TP1_ONLY_WITHIN_HORIZON",
        "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END": "TP1_UNRESOLVED_AT_REPLAY_END",
        "TP1_REACHED_TP2_UNRESOLVED_DATA_GAP": "TP1_UNRESOLVED_DATA_GAP",
    }
    horizon_bars = {"15M": 1, "30M": 2, "1H": 4, "4H": 16}
    horizon_samples = {key: [] for key in horizon_bars}
    exclusions = {
        key: {
            "terminal_before_snapshot_count": 0,
            "insufficient_contiguous_post_tp1_bars_count": 0,
            "missing_first_post_tp1_bar_count": 0,
        }
        for key in horizon_bars
    }
    case_count_by_outcome = {}
    tp1_case_count = 0
    excluded_no_tp1_time = 0
    excluded_invalid_plan = 0
    duplicate_setup_ids = 0
    seen_setup_ids = set()

    for case in cases:
        if not isinstance(case, dict):
            continue
        outcome = str(case.get("outcome") or "")
        label = outcome_labels.get(outcome)
        if label is None:
            continue
        setup_id = str(case.get("setup_id") or "")
        if not setup_id or setup_id in seen_setup_ids:
            duplicate_setup_ids += 1
            continue
        seen_setup_ids.add(setup_id)
        if str(case.get("price_path_first_event") or "").upper() != "TP1":
            excluded_no_tp1_time += 1
            continue
        tp1_ms = integer(case.get("price_path_first_event_time_ms"))
        if tp1_ms is None:
            tp1_ms = _timestamp_ms(case.get("price_path_first_event_time_utc"))
        if tp1_ms is None:
            excluded_no_tp1_time += 1
            continue
        side = str(case.get("side") or "").upper()
        entry = number(case.get("entry_price"))
        if entry is None:
            entry = number(case.get("estimated_fill_price"))
        stop = number(case.get("stop_loss"))
        tp1 = number(case.get("take_profit_1"))
        if side not in {"LONG", "SHORT"} or entry is None or stop is None or tp1 is None:
            excluded_invalid_plan += 1
            continue
        risk = abs(entry - stop)
        if risk <= 0:
            excluded_invalid_plan += 1
            continue
        try:
            path_end_ms = int(case.get("price_path_end_time_ms") or 0)
        except (TypeError, ValueError, OverflowError):
            path_end_ms = 0
        if path_end_ms <= tp1_ms:
            excluded_no_tp1_time += 1
            continue
        terminal_ms = _timestamp_ms(case.get("outcome_time_utc"))
        # The next *fully post-TP1* 15M candle is used. A 15M candle that opened
        # before the 1M TP1 touch is excluded to avoid mixing pre- and post-TP1 OHLC.
        expected_open_ms = (tp1_ms // 900000 + 1) * 900000
        sequence = []
        open_ms = expected_open_ms
        while True:
            item = rows_by_open.get(open_ms)
            if item is None:
                break
            if item["close_time_ms"] > path_end_ms:
                break
            sequence.append(item)
            open_ms += 900000

        tp1_case_count += 1
        case_count_by_outcome[label] = case_count_by_outcome.get(label, 0) + 1
        if not sequence:
            for horizon in horizon_bars:
                exclusions[horizon]["missing_first_post_tp1_bar_count"] += 1
            continue

        for horizon, required_bars in horizon_bars.items():
            if len(sequence) < required_bars:
                exclusions[horizon]["insufficient_contiguous_post_tp1_bars_count"] += 1
                continue
            history = sequence[:required_bars]
            snapshot_time_ms = history[-1]["close_time_ms"]
            if terminal_ms is not None and terminal_ms <= snapshot_time_ms:
                exclusions[horizon]["terminal_before_snapshot_count"] += 1
                continue

            adverse_closes = 0
            favorable_closes = 0
            max_adverse_streak = 0
            adverse_streak = 0
            retest_count = 0
            mfe_abs = 0.0
            mae_abs = 0.0
            for bar in history:
                ohlc = bar["ohlc"]
                if side == "LONG":
                    signed_close = ohlc["replay_close"] - tp1
                    mfe_abs = max(mfe_abs, ohlc["replay_high"] - tp1)
                    mae_abs = max(mae_abs, tp1 - ohlc["replay_low"])
                    retest = ohlc["replay_low"] <= tp1
                else:
                    signed_close = tp1 - ohlc["replay_close"]
                    mfe_abs = max(mfe_abs, tp1 - ohlc["replay_low"])
                    mae_abs = max(mae_abs, ohlc["replay_high"] - tp1)
                    retest = ohlc["replay_high"] >= tp1
                if signed_close < 0:
                    adverse_closes += 1
                    adverse_streak += 1
                    max_adverse_streak = max(max_adverse_streak, adverse_streak)
                elif signed_close > 0:
                    favorable_closes += 1
                    adverse_streak = 0
                else:
                    adverse_streak = 0
                if retest:
                    retest_count += 1

            snapshot = history[-1]["raw"]
            flow = flow_state(snapshot, side)
            close_disp_r = (
                (number(snapshot.get("replay_close")) - tp1) / risk
                if side == "LONG" else (tp1 - number(snapshot.get("replay_close"))) / risk
            )
            structure_1h = side_alignment(snapshot.get("structure_1h"), side)
            structure_4h = side_alignment(snapshot.get("structure_4h"), side)
            metric_data = {
                "open_interest_delta_15m": metric_asof(
                    snapshot, "decision_engine_v2_open_interest_delta_15m",
                    "decision_engine_v2_oi_15m_status", "decision_engine_v2_oi_15m_timestamp_ms",
                    snapshot_time_ms,
                ),
                "open_interest_delta_1h": metric_asof(
                    snapshot, "decision_engine_v2_open_interest_delta_1h",
                    "decision_engine_v2_oi_1h_status", "decision_engine_v2_oi_1h_timestamp_ms",
                    snapshot_time_ms,
                ),
                "open_interest_delta_4h": metric_asof(
                    snapshot, "decision_engine_v2_open_interest_delta_4h",
                    "decision_engine_v2_oi_4h_status", "decision_engine_v2_oi_4h_timestamp_ms",
                    snapshot_time_ms,
                ),
                "funding_rate_percent": metric_asof(
                    snapshot, "decision_engine_v2_funding_rate_percent",
                    "decision_engine_v2_funding_status", "decision_engine_v2_funding_timestamp_ms",
                    snapshot_time_ms,
                ),
                "top_trader_positions_ratio": metric_asof(
                    snapshot, "decision_engine_v2_top_trader_positions_ratio",
                    "decision_engine_v2_top_trader_positions_status", "decision_engine_v2_top_trader_positions_timestamp_ms",
                    snapshot_time_ms,
                ),
                "top_trader_accounts_ratio": metric_asof(
                    snapshot, "decision_engine_v2_top_trader_accounts_ratio",
                    "decision_engine_v2_top_trader_accounts_status", "decision_engine_v2_top_trader_accounts_timestamp_ms",
                    snapshot_time_ms,
                ),
            }
            horizon_samples[horizon].append({
                "setup_id": setup_id,
                "source": str(case.get("source") or "UNKNOWN"),
                "side": side,
                "outcome": label,
                "snapshot_time_ms": snapshot_time_ms,
                "snapshot_age_minutes": round((snapshot_time_ms - tp1_ms) / 60000.0, 3),
                "bars_after_tp1": required_bars,
                "flow_alignment_state": flow["state"],
                "flow_alignment_support_count": flow["support_count"],
                "flow_alignment_opposed_count": flow["opposed_count"],
                "flow_alignment_known_count": flow["known_count"],
                "flow_lanes": flow["lanes"],
                "structure_1h_side_alignment": structure_1h,
                "structure_4h_side_alignment": structure_4h,
                "daily_bias": str(snapshot.get("decision_engine_v2_daily_bias") or "UNKNOWN"),
                "trend_regime": str(snapshot.get("decision_engine_v2_trend_regime") or "UNKNOWN"),
                "crowding_risk": str(snapshot.get("decision_engine_v2_crowding_risk") or "UNKNOWN"),
                "funding_direction": str(snapshot.get("decision_engine_v2_funding_direction") or "UNKNOWN"),
                "top_trader_ratio_agreement": str(snapshot.get("decision_engine_v2_top_trader_ratio_agreement") or "UNKNOWN"),
                "metrics": metric_data,
                "top_trader_positions_side_alignment": ratio_side_alignment(
                    metric_data.get("top_trader_positions_ratio"), side
                ),
                "top_trader_accounts_side_alignment": ratio_side_alignment(
                    metric_data.get("top_trader_accounts_ratio"), side
                ),
                "price": {
                    "close_displacement_from_tp1_r": round(close_disp_r, 6) if close_disp_r is not None else None,
                    "post_tp1_mfe_r": round(mfe_abs / risk, 6),
                    "post_tp1_mae_r": round(mae_abs / risk, 6),
                    "adverse_close_count": adverse_closes,
                    "favorable_close_count": favorable_closes,
                    "adverse_close_rate_pct": round(100.0 * adverse_closes / required_bars, 2),
                    "max_consecutive_adverse_closes": max_adverse_streak,
                    "tp1_retest_bar_count": retest_count,
                },
            })

    def summarize_samples(samples):
        labels = sorted({item["outcome"] for item in samples})
        by_outcome = {}
        for label in labels:
            group = [item for item in samples if item["outcome"] == label]
            flow_lane_counts = {}
            for lane in ("spot_15m", "spot_1h", "futures_15m", "futures_1h"):
                values = [
                    item["flow_lanes"].get(lane, "UNKNOWN")
                    for item in group
                ]
                flow_lane_counts[lane] = {
                    value: values.count(value)
                    for value in sorted(set(values))
                }
            market_metric_summary = {}
            for metric_name in (
                "open_interest_delta_15m",
                "open_interest_delta_1h",
                "open_interest_delta_4h",
                "funding_rate_percent",
                "top_trader_positions_ratio",
                "top_trader_accounts_ratio",
            ):
                observations = [
                    item["metrics"].get(metric_name) or {}
                    for item in group
                ]
                usable = [
                    item for item in observations
                    if item.get("as_of_snapshot") is True and item.get("value") is not None
                ]
                signs = []
                for item in usable:
                    value = float(item["value"])
                    signs.append("POSITIVE" if value > 0 else "NEGATIVE" if value < 0 else "ZERO")
                market_metric_summary[metric_name] = {
                    "as_of_usable_count": len(usable),
                    "missing_or_not_as_of_count": len(observations) - len(usable),
                    "status_counts": {
                        status: sum(1 for item in observations if item.get("status", "UNKNOWN") == status)
                        for status in sorted({item.get("status", "UNKNOWN") for item in observations})
                    },
                    "sign_counts": {
                        sign: signs.count(sign) for sign in sorted(set(signs))
                    },
                    "median_value": median([item.get("value") for item in usable]),
                }
            by_outcome[label] = {
                "case_count": len(group),
                **_summarize_tp1_continuation_signature(group),
                "post_tp1_price_path_signature": _summarize_tp1_post_price_path(group),
                "flow_alignment_state_counts": {
                    state: sum(1 for item in group if item["flow_alignment_state"] == state)
                    for state in sorted({item["flow_alignment_state"] for item in group})
                },
                "flow_lane_sign_counts": flow_lane_counts,
                "structure_1h_side_alignment_counts": {
                    state: sum(1 for item in group if item["structure_1h_side_alignment"] == state)
                    for state in sorted({item["structure_1h_side_alignment"] for item in group})
                },
                "structure_4h_side_alignment_counts": {
                    state: sum(1 for item in group if item["structure_4h_side_alignment"] == state)
                    for state in sorted({item["structure_4h_side_alignment"] for item in group})
                },
                "daily_bias_counts": {
                    value: sum(1 for item in group if item["daily_bias"] == value)
                    for value in sorted({item["daily_bias"] for item in group})
                },
                "crowding_risk_counts": {
                    value: sum(1 for item in group if item["crowding_risk"] == value)
                    for value in sorted({item["crowding_risk"] for item in group})
                },
                "funding_direction_counts": {
                    value: sum(1 for item in group if item["funding_direction"] == value)
                    for value in sorted({item["funding_direction"] for item in group})
                },
                "top_trader_ratio_agreement_counts": {
                    value: sum(1 for item in group if item["top_trader_ratio_agreement"] == value)
                    for value in sorted({item["top_trader_ratio_agreement"] for item in group})
                },
                "top_trader_positions_side_alignment_counts": {
                    value: sum(1 for item in group if item["top_trader_positions_side_alignment"] == value)
                    for value in sorted({item["top_trader_positions_side_alignment"] for item in group})
                },
                "top_trader_accounts_side_alignment_counts": {
                    value: sum(1 for item in group if item["top_trader_accounts_side_alignment"] == value)
                    for value in sorted({item["top_trader_accounts_side_alignment"] for item in group})
                },
                "market_metric_summary": market_metric_summary,
                "median_close_displacement_from_tp1_r": median([
                    item["price"]["close_displacement_from_tp1_r"] for item in group
                ]),
                "median_post_tp1_mfe_r": median([item["price"]["post_tp1_mfe_r"] for item in group]),
                "median_post_tp1_mae_r": median([item["price"]["post_tp1_mae_r"] for item in group]),
                "median_adverse_close_rate_pct": median([
                    item["price"]["adverse_close_rate_pct"] for item in group
                ]),
                "median_max_consecutive_adverse_closes": median([
                    item["price"]["max_consecutive_adverse_closes"] for item in group
                ]),
            }
        return {
            "eligible_snapshot_count": len(samples),
            "outcome_counts": {
                label: int(stats.get("case_count") or 0)
                for label, stats in by_outcome.items()
            },
            "by_outcome": by_outcome,
        }

    horizons = {}
    for horizon in horizon_bars:
        stats = summarize_samples(horizon_samples[horizon])
        stats.update(exclusions[horizon])
        stats["required_contiguous_post_tp1_bars"] = horizon_bars[horizon]
        horizons[horizon] = stats

    return {
        "version": TP1_CONTINUATION_SCHEMA,
        "status": "READY" if tp1_case_count else "UNAVAILABLE",
        "diagnostic_only": True,
        "shadow_only": True,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "unit_of_analysis": "ONE_UNIQUE_TP1_REACHED_SETUP_ID",
        "case_count": tp1_case_count,
        "case_count_by_outcome": dict(sorted(case_count_by_outcome.items())),
        "duplicate_setup_id_count": duplicate_setup_ids,
        "excluded_no_tp1_time_count": excluded_no_tp1_time,
        "excluded_invalid_plan_count": excluded_invalid_plan,
        "csv_15m_row_count": len(timeline),
        "invalid_or_rejected_csv_row_count": invalid_rows,
        "horizons": horizons,
        "snapshot_feature_policy": (
            "Only complete 15M candles whose open_time_ms is strictly after the estimated 1M TP1 touch are used. "
            "Each horizon uses only its first 1/2/4/16 contiguous closed 15M bars. "
            "OI, funding and Top Trader values are admitted only when their saved metric timestamp is at or before the snapshot close. "
            "Outcome labels are retrospective cohort labels and are never predictors."
        ),
        "outcome_label_policy": (
            "TP2 is a persisted TP2_REACHED_AFTER_TP1 result; STOP_AFTER_TP1 is TP1_THEN_STOP_BEFORE_TP2; "
            "TP1_ONLY and unresolved labels retain their persisted 8H/replay-end semantics."
        ),
        "execution_limitations": (
            "TP1/TP2/Stop are estimated OHLC touch labels, not verified exchange fills. "
            "Post-TP1 price excursion is measured from complete 15M OHLC candles; spread, fees, slippage, queue position and partial fills are not modeled."
        ),
        "scope_note": (
            "This renderer-side audit does not rerun HistoricalReplayEngine, change V2 authority, or infer missing post-TP1 metric values. "
            "It adds strictly as-of 15M snapshots after TP1 so TP2 continuation can be studied separately from TP1 capture."
        ),
    }


def build_tp1_continuation_panel(audit: dict) -> str:
    audit = audit if isinstance(audit, dict) else {}
    horizons = audit.get("horizons") or {}
    rows = []
    order = ("15M", "30M", "1H", "4H")
    for horizon in order:
        item = horizons.get(horizon) or {}
        counts = item.get("outcome_counts") or {}
        tp2 = counts.get("TP2", 0)
        stop = counts.get("STOP_AFTER_TP1", 0)
        tp1_only = counts.get("TP1_ONLY_WITHIN_HORIZON", 0)
        unresolved = counts.get("TP1_UNRESOLVED_AT_REPLAY_END", 0) + counts.get("TP1_UNRESOLVED_DATA_GAP", 0)
        rows.append(
            "<tr>"
            f"<td>{escape(horizon)}</td>"
            f"<td>{item.get('eligible_snapshot_count', 0)}</td>"
            f"<td>{tp2}</td><td>{tp1_only}</td><td>{stop}</td><td>{unresolved}</td>"
            f"<td>{item.get('terminal_before_snapshot_count', 0)}</td>"
            f"<td>{item.get('insufficient_contiguous_post_tp1_bars_count', 0) + item.get('missing_first_post_tp1_bar_count', 0)}</td>"
            "</tr>"
        )
    feature_rows = []
    for horizon in order:
        item = horizons.get(horizon) or {}
        for outcome, label in (
            ("TP2", "Đi tiếp TP2"),
            ("TP1_ONLY_WITHIN_HORIZON", "Chỉ đạt TP1"),
            ("STOP_AFTER_TP1", "TP1 rồi Stop"),
            ("TP1_UNRESOLVED_AT_REPLAY_END", "Chưa phân định"),
        ):
            stats = (item.get("by_outcome") or {}).get(outcome)
            if not stats:
                continue
            flow_counts = stats.get("flow_alignment_state_counts") or {}
            flow_known = sum(flow_counts.values())
            flow_support = flow_counts.get("ALL_KNOWN_LANES_SUPPORT", 0) + flow_counts.get("SUPPORT_MAJORITY", 0)
            flow_pct = f"{100.0 * flow_support / flow_known:.1f}%" if flow_known else "—"
            s1h = stats.get("structure_1h_side_alignment_counts") or {}
            s4h = stats.get("structure_4h_side_alignment_counts") or {}
            known1 = sum(s1h.values())
            known4 = sum(s4h.values())
            aligned1 = f"{100.0 * s1h.get('ALIGNED', 0) / known1:.1f}%" if known1 else "—"
            aligned4 = f"{100.0 * s4h.get('ALIGNED', 0) / known4:.1f}%" if known4 else "—"
            market = stats.get("market_metric_summary") or {}
            def sign_cell(metric_name):
                metric = market.get(metric_name) or {}
                signs = metric.get("sign_counts") or {}
                usable = metric.get("as_of_usable_count", 0)
                if not usable:
                    return "—"
                return (
                    f"+{signs.get('POSITIVE', 0)}/-{signs.get('NEGATIVE', 0)} "
                    f"(n={usable})"
                )
            def alignment_cell(field):
                counts = stats.get(field) or {}
                known = sum(value for key, value in counts.items() if key in {"ALIGNED", "OPPOSED", "NEUTRAL"})
                if not known:
                    return "—"
                return f"{counts.get('ALIGNED', 0)}/{known}"
            feature_rows.append(
                "<tr>"
                f"<td>{escape(horizon)}</td><td>{escape(label)}</td><td>{stats.get('case_count', 0)}</td>"
                f"<td>{flow_pct}</td><td>{aligned1}</td><td>{aligned4}</td>"
                f"<td>{escape(sign_cell('open_interest_delta_15m'))}</td>"
                f"<td>{escape(sign_cell('open_interest_delta_1h'))}</td>"
                f"<td>{escape(sign_cell('funding_rate_percent'))}</td>"
                f"<td>P {escape(alignment_cell('top_trader_positions_side_alignment_counts'))}; "
                f"A {escape(alignment_cell('top_trader_accounts_side_alignment_counts'))}</td>"
                f"<td>{stats.get('median_post_tp1_mfe_r') if stats.get('median_post_tp1_mfe_r') is not None else '—'}</td>"
                f"<td>{stats.get('median_post_tp1_mae_r') if stats.get('median_post_tp1_mae_r') is not None else '—'}</td>"
                f"<td>{stats.get('median_adverse_close_rate_pct') if stats.get('median_adverse_close_rate_pct') is not None else '—'}</td>"
                "</tr>"
            )
    signature_rows = []
    for horizon in order:
        item = horizons.get(horizon) or {}
        for outcome, label in (
            ("TP2", "Đi tiếp TP2"),
            ("TP1_ONLY_WITHIN_HORIZON", "Chỉ đạt TP1"),
            ("STOP_AFTER_TP1", "TP1 rồi Stop"),
            ("TP1_UNRESOLVED_AT_REPLAY_END", "Chưa phân định"),
        ):
            stats = (item.get("by_outcome") or {}).get(outcome)
            if not stats:
                continue
            flow_n = stats.get("flow_support_count", 0)
            flow_known = stats.get("flow_known_count", 0)
            flow_rate = stats.get("flow_support_rate_pct")
            structure_n = stats.get("structure_1h_aligned_count", 0)
            structure_known = stats.get("structure_1h_known_count", 0)
            structure_rate = stats.get("structure_1h_aligned_rate_pct")
            joint_n = stats.get("joint_flow_1h_support_count", 0)
            joint_known = stats.get("joint_flow_1h_known_count", 0)
            joint_rate = stats.get("joint_flow_1h_support_rate_pct")
            ci = stats.get("joint_flow_1h_support_wilson_95_ci_pct")
            ci_text = f"{ci[0]:.1f}–{ci[1]:.1f}%" if isinstance(ci, list) and len(ci) == 2 else "—"
            state_counts = stats.get("continuation_signature_state_counts") or {}
            state_text = (
                f"both {state_counts.get('FLOW_AND_1H_SUPPORT', 0)} · "
                f"Flow-only {state_counts.get('FLOW_ONLY_SUPPORT', 0)} · "
                f"1H-only {state_counts.get('STRUCTURE_1H_ONLY_SUPPORT', 0)} · "
                f"neither {state_counts.get('NEITHER_SUPPORT', 0)} · "
                f"unknown {state_counts.get('INSUFFICIENT_CONTEXT', 0)}"
            )
            flow_text = f"{flow_n}/{flow_known} ({flow_rate:.1f}%)" if flow_rate is not None else f"{flow_n}/{flow_known} (—)"
            structure_text = f"{structure_n}/{structure_known} ({structure_rate:.1f}%)" if structure_rate is not None else f"{structure_n}/{structure_known} (—)"
            joint_text = f"{joint_n}/{joint_known} ({joint_rate:.1f}%)" if joint_rate is not None else f"{joint_n}/{joint_known} (—)"
            signature_rows.append(
                "<tr>"
                f"<td>{escape(horizon)}</td><td>{escape(label)}</td><td>{stats.get('case_count', 0)}</td>"
                f"<td>{escape(flow_text)}</td><td>{escape(structure_text)}</td>"
                f"<td>{escape(joint_text)}</td><td>{escape(ci_text)}</td><td>{escape(state_text)}</td>"
                "</tr>"
            )
    if not signature_rows:
        signature_rows.append('<tr><td colspan="8">No joint Flow/1H continuation snapshots available.</td></tr>')

    price_path_rows = []
    for horizon in order:
        item = horizons.get(horizon) or {}
        for outcome, label in (
            ("TP2", "Đi tiếp TP2"),
            ("TP1_ONLY_WITHIN_HORIZON", "Chỉ đạt TP1"),
            ("STOP_AFTER_TP1", "TP1 rồi Stop"),
            ("TP1_UNRESOLVED_AT_REPLAY_END", "Chưa phân định"),
        ):
            stats = (item.get("by_outcome") or {}).get(outcome)
            if not stats:
                continue
            path_stats = stats.get("post_tp1_price_path_signature") or {}
            def path_cell(key):
                metric = path_stats.get(key) or {}
                n = metric.get("count", 0)
                denominator = metric.get("denominator", stats.get("case_count", 0))
                rate = metric.get("rate_pct")
                return f"{n}/{denominator} ({rate:.1f}%)" if rate is not None else f"{n}/{denominator} (—)"
            price_path_rows.append(
                "<tr>"
                f"<td>{escape(horizon)}</td><td>{escape(label)}</td><td>{stats.get('case_count', 0)}</td>"
                f"<td>{escape(path_cell('snapshot_close_above_tp1'))}</td>"
                f"<td>{escape(path_cell('any_tp1_retest'))}</td>"
                f"<td>{escape(path_cell('repeated_tp1_retest'))}</td>"
                f"<td>{escape(path_cell('all_closes_adverse'))}</td>"
                f"<td>{escape(path_cell('at_least_one_favorable_close'))}</td>"
                f"<td>{escape(path_cell('max_adverse_streak_ge_2'))}</td>"
                f"<td>{escape(path_cell('post_tp1_mfe_gt_mae'))}</td>"
                "</tr>"
            )
    if not price_path_rows:
        price_path_rows.append('<tr><td colspan="10">No post-TP1 price path signatures available.</td></tr>')

    if not rows:
        rows.append('<tr><td colspan="8">No eligible TP1 cases in this Replay snapshot.</td></tr>')
    if not feature_rows:
        feature_rows.append('<tr><td colspan="13">No as-of TP1 snapshots available.</td></tr>')
    summary = (
        f"Status: {escape(str(audit.get('status') or 'UNAVAILABLE'))} · "
        f"TP1 cases: {audit.get('case_count', 0)} · "
        f"15M CSV rows: {audit.get('csv_15m_row_count', 0)} · "
        "Renderer-side, diagnostic only; no Entry/SL/TP authority changed."
    )
    return (
        TP1_CONTINUATION_PANEL_START
        + f'<p id="tp1ContinuationAuditSummary">{summary}</p>'
        + "<p class=\"muted\">Snapshot horizons use 1, 2, 4 or 16 complete 15M candles strictly after TP1. "
        "Rows are excluded when TP2/Stop already happened before the snapshot. Labels below are retrospective groups, not predictors.</p>"
        + "<table><thead><tr><th>Snapshot</th><th>N</th><th>TP2</th><th>TP1 only</th><th>Stop after TP1</th><th>Unresolved</th><th>Already terminal</th><th>Insufficient data</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
        + "<h3>Price path and market context by eventual outcome</h3>"
        + "<table><thead><tr><th>Snapshot</th><th>Outcome group</th><th>N</th><th>Flow support</th><th>1H aligned</th><th>4H aligned</th><th>OI 15m (+/-)</th><th>OI 1h (+/-)</th><th>Funding (+/-)</th><th>Top Trader (+/-)</th><th>Median MFE (R)</th><th>Median MAE (R)</th><th>Median adverse closes</th></tr></thead><tbody>"
        + "".join(feature_rows)
        + "</tbody></table>"
        + "<h3>TP2 continuation signature · Flow + 1H (shadow research)</h3>"
        + "<p class=\"muted\">Each rate uses its known denominator. Joint support means Flow supports the setup side and 1H structure is aligned on the same snapshot. Wilson 95% intervals show uncertainty; this is descriptive only and never filters or holds a live trade.</p>"
        + "<table><thead><tr><th>Snapshot</th><th>Outcome</th><th>N</th><th>Flow support</th><th>1H aligned</th><th>Joint support</th><th>Joint 95% CI</th><th>Signature split</th></tr></thead><tbody>"
        + "".join(signature_rows)
        + "</tbody></table>"
        + "<h3>Post-TP1 price behaviour by outcome (shadow research)</h3>"
        + "<p class=\"muted\">Close above TP1 is measured at the end of the snapshot. Retest counts closed 15M bars whose range touched TP1; repeated means at least two bars. All-adverse means every close in the horizon was on the adverse side of TP1. MFE>MAE compares favourable versus adverse excursion from TP1 in R. These are retrospective summaries, not entry or trade-management rules.</p>"
        + "<table><thead><tr><th>Snapshot</th><th>Outcome</th><th>N</th><th>Close &gt; TP1</th><th>Retest ≥1</th><th>Retest ≥2</th><th>All closes adverse</th><th>At least 1 favourable close</th><th>Adverse streak ≥2</th><th>MFE &gt; MAE</th></tr></thead><tbody>"
        + "".join(price_path_rows)
        + "</tbody></table>"
        + f'<p class="muted">{escape(str(audit.get("snapshot_feature_policy") or ""))}</p>'
        + f'<p class="muted">{escape(str(audit.get("execution_limitations") or ""))}</p>'
        + TP1_CONTINUATION_PANEL_END
    )


def build_reversal_entry_stage_audit(report: dict) -> dict:
    """Summarize existing confirmation/pullback counterfactuals without rerunning V2."""
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    delayed = execution.get("delayed_entry_research") or {}
    baseline = (
        (execution.get("reversal_early_quality_diagnostic") or {}).get("cohort_counts")
        or {}
    )

    def _count(value) -> int:
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            return 0
        return number if number >= 0 else 0

    def _number(value) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) else None

    baseline_candidates = _count(baseline.get("reversal_early_total"))
    baseline_stops = _count(baseline.get("stop_before_tp1"))
    baseline_tp1 = _count(baseline.get("tp1_reached"))
    baseline_unresolved = _count(baseline.get("unresolved_or_ambiguous_excluded"))
    baseline_resolved = _count(
        baseline.get("resolved_directional_denominator")
    ) or baseline_stops + baseline_tp1
    baseline_stop_rate = (
        round(100.0 * baseline_stops / baseline_resolved, 2)
        if baseline_resolved else None
    )

    depths = delayed.get("pullback_depths") or {}
    depth_audits = {}
    for key in ("PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50"):
        item = depths.get(key)
        if not isinstance(item, dict):
            continue
        exclusion = item.get("exclusion_cohort_audit") or {}
        hybrid = item.get("hybrid_entry_comparison") or {}
        stop_count = _count(item.get("stop_before_tp1_count"))
        tp1_count = _count(item.get("tp1_reached_count"))
        resolved = _count(item.get("resolved_count")) or stop_count + tp1_count
        stop_rate = _number(item.get("stop_rate_pct"))
        if stop_rate is None and resolved:
            stop_rate = round(100.0 * stop_count / resolved, 2)
        excluded_stops = _count(exclusion.get("excluded_baseline_stop_count"))
        excluded_tp1 = _count(exclusion.get("excluded_baseline_tp1_count"))
        excluded_unresolved = _count(exclusion.get("excluded_baseline_unresolved_count"))
        excluded_resolved = _count(exclusion.get("excluded_baseline_resolved_count"))
        paired_transitions = (
            hybrid.get("paired_outcome_transitions")
            or item.get("paired_outcome_transitions")
            or {}
        )
        expected_pairs = (
            _count(paired_transitions.get("EARLY_STOP_TO_DELAYED_STOP"))
            + _count(paired_transitions.get("EARLY_TP1_TO_DELAYED_TP1"))
        )
        if not expected_pairs:
            expected_pairs = (
                _count(paired_transitions.get("BASELINE_STOP_TO_DELAYED_STOP"))
                + _count(paired_transitions.get("BASELINE_TP1_TO_DELAYED_TP1"))
            )
        changed_pairs = sum(
            _count(value) for name, value in paired_transitions.items()
            if name not in {
                "EARLY_STOP_TO_DELAYED_STOP",
                "EARLY_TP1_TO_DELAYED_TP1",
                "BASELINE_STOP_TO_DELAYED_STOP",
                "BASELINE_TP1_TO_DELAYED_TP1",
            }
        )
        depth_audits[key] = {
            "candidate_count": _count(item.get("candidate_count")),
            "confirmation_count": _count(item.get("confirmation_count")),
            "entry_touch_count": _count(item.get("entry_touch_count")),
            "stop_before_tp1_count": stop_count,
            "tp1_reached_count": tp1_count,
            "resolved_count": resolved,
            "unresolved_after_entry_count": max(
                0, _count(item.get("entry_touch_count")) - resolved
            ),
            "stop_rate_pct_of_resolved": stop_rate,
            "no_confirmation_count": _count(item.get("no_confirmation_count")),
            "invalidated_before_confirmation_count": _count(
                item.get("invalidated_before_confirmation_count")
            ),
            "tp1_before_entry_count": _count(item.get("tp1_before_entry_count")),
            "no_shallow_pullback_count": _count(item.get("no_shallow_pullback_count")),
            "data_gap_count": _count(item.get("data_gap_count")),
            "ambiguous_count": _count(item.get("ambiguous_count")),
            "median_entry_delay_minutes": _number(item.get("median_entry_delay_minutes")),
            "median_risk_reward_1": _number(item.get("median_risk_reward_1")),
            "excluded_early_setup_count": _count(exclusion.get("excluded_setup_count")),
            "excluded_baseline_stop_count": excluded_stops,
            "excluded_baseline_tp1_count": excluded_tp1,
            "excluded_baseline_unresolved_count": excluded_unresolved,
            "excluded_baseline_resolved_count": excluded_resolved,
            "excluded_baseline_stop_rate_pct": _number(
                exclusion.get("excluded_baseline_stop_rate_pct")
            ),
            "baseline_stop_exclusion_pct": (
                round(100.0 * excluded_stops / baseline_stops, 2)
                if baseline_stops else None
            ),
            "baseline_tp1_retention_pct": (
                round(100.0 * tp1_count / baseline_tp1, 2)
                if baseline_tp1 else None
            ),
            "stop_rate_improvement_vs_early_pp": (
                round(baseline_stop_rate - stop_rate, 2)
                if baseline_stop_rate is not None and stop_rate is not None else None
            ),
            "paired_resolved_outcome_count": _count(
                hybrid.get("paired_resolved_outcome_count")
                or item.get("paired_resolved_count")
            ),
            "paired_same_outcome_transition_count": expected_pairs,
            "paired_changed_outcome_transition_count": changed_pairs,
            "delayed_win_transition_count": _count(
                hybrid.get("delayed_win_transition_count")
            ),
            "delayed_loss_transition_count": _count(
                hybrid.get("delayed_loss_transition_count")
            ),
            "median_entry_price_improvement_r_vs_early": _number(
                hybrid.get("median_delayed_entry_price_improvement_r_vs_early")
            ),
            "median_risk_reward_1_delta_vs_early": _number(
                hybrid.get("median_risk_reward_1_delta_delayed_minus_early")
            ),
            "median_mfe_delta_r_vs_early": _number(
                hybrid.get("median_mfe_delta_r_delayed_minus_early")
            ),
            "provisional_entry_quality_leader": hybrid.get(
                "provisional_entry_quality_leader"
            ),
            "outcome_counts": dict(item.get("outcome_counts") or {}),
            "paired_outcome_transitions": dict(paired_transitions),
            "exclusion_reasons": dict(exclusion.get("by_exclusion_reason") or {}),
        }

    hybrid = delayed.get("hybrid_entry_audit") or {}
    adaptive = hybrid.get("adaptive_walk_forward") or {}
    adaptive_cases = hybrid.get("adaptive_cases_by_setup") or {}
    fixed_benchmarks = adaptive.get("fixed_method_benchmarks_same_out_of_sample_cohort") or {}

    def _iso_week_key(timestamp_ms) -> str:
        stamp = _number(timestamp_ms)
        if stamp is None or stamp <= 0:
            return "UNKNOWN_TIME"
        try:
            return datetime.fromtimestamp(stamp / 1000.0, timezone.utc).strftime("%G-W%V")
        except (OverflowError, OSError, ValueError):
            return "UNKNOWN_TIME"

    weekly_walk_forward: dict[str, dict[str, object]] = {}
    warmup_candidate_count = 0
    for setup_id, candidate in adaptive_cases.items():
        if not isinstance(candidate, dict):
            continue
        if candidate.get("walk_forward_evaluation_eligible") is not True:
            warmup_candidate_count += 1
            continue
        week = _iso_week_key(candidate.get("candidate_time_ms"))
        group = weekly_walk_forward.setdefault(week, {
            "decision_count": 0,
            "known_outcome_count": 0,
            "unresolved_outcome_count": 0,
            "trade_count": 0,
            "no_trade_count": 0,
            "stop_count": 0,
            "tp1_count": 0,
            "missed_tp1_before_entry_count": 0,
            "selected_method_counts": {},
        })
        group["decision_count"] += 1
        method = str(candidate.get("selected_method") or "UNKNOWN")
        methods = group["selected_method_counts"]
        methods[method] = methods.get(method, 0) + 1
        if candidate.get("selected_result_known") is True:
            group["known_outcome_count"] += 1
            if candidate.get("selected_trade_entered") is True:
                group["trade_count"] += 1
            else:
                group["no_trade_count"] += 1
            outcome_class = str(candidate.get("selected_outcome_class") or "").upper()
            if outcome_class == "STOP":
                group["stop_count"] += 1
            elif outcome_class == "TP1":
                group["tp1_count"] += 1
            if candidate.get("selected_missed_tp1_before_entry") is True:
                group["missed_tp1_before_entry_count"] += 1
        else:
            group["unresolved_outcome_count"] += 1

    selected_methods = {
        str(key): _count(value)
        for key, value in (adaptive.get("selected_method_counts") or {}).items()
    }
    fixed_method_audits = {}
    for method in ("EARLY", "PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50"):
        item = fixed_benchmarks.get(method) or {}
        fixed_method_audits[method] = {
            "known_candidate_count": _count(item.get("known_candidate_count")),
            "trade_count": _count(item.get("trade_count")),
            "no_trade_count": _count(item.get("no_trade_count")),
            "missed_tp1_before_entry_count": _count(item.get("missed_tp1_before_entry_count")),
            "stop_count": _count(item.get("stop_count")),
            "tp1_count": _count(item.get("tp1_count")),
            "cumulative_reward_r_proxy": _number(item.get("cumulative_reward_r_proxy")),
            "mean_reward_r_proxy_per_candidate": _number(item.get("mean_reward_r_proxy_per_candidate")),
            "mean_reward_r_proxy_per_trade": _number(item.get("mean_reward_r_proxy_per_trade")),
        }

    adaptive_walk_forward_audit = {
        "status": str(adaptive.get("status") or "NOT_AVAILABLE"),
        "selection_model": adaptive.get("selection_model"),
        "selection_policy": adaptive.get("selection_policy"),
        "reward_proxy_policy": adaptive.get("reward_proxy_policy"),
        "history_window": _count(adaptive.get("history_window")),
        "minimum_history_observations": _count(adaptive.get("minimum_history_observations")),
        "minimum_history_trades": _count(adaptive.get("minimum_history_trades")),
        "candidate_count": _count(adaptive.get("candidate_count")),
        "warmup_candidate_count": _count(adaptive.get("warmup_candidate_count")) or warmup_candidate_count,
        "walk_forward_decision_count": _count(adaptive.get("walk_forward_decision_count")),
        "known_out_of_sample_count": _count(adaptive.get("adaptive_known_out_of_sample_count")),
        "unresolved_out_of_sample_count": _count(adaptive.get("adaptive_unresolved_out_of_sample_count")),
        "trade_count": _count(adaptive.get("adaptive_trade_count")),
        "no_trade_count": _count(adaptive.get("adaptive_no_trade_count")),
        "missed_tp1_before_entry_count": _count(adaptive.get("adaptive_missed_tp1_before_entry_count")),
        "stop_count": _count(adaptive.get("adaptive_stop_count")),
        "tp1_count": _count(adaptive.get("adaptive_tp1_count")),
        "cumulative_reward_r_proxy": _number(adaptive.get("adaptive_cumulative_reward_r_proxy")),
        "mean_reward_r_proxy_per_candidate": _number(adaptive.get("adaptive_mean_reward_r_proxy_per_candidate")),
        "mean_reward_r_proxy_per_trade": _number(adaptive.get("adaptive_mean_reward_r_proxy_per_trade")),
        "selected_method_counts": selected_methods,
        "fixed_method_benchmarks": fixed_method_audits,
        "weekly_walk_forward": dict(sorted(weekly_walk_forward.items())),
        "same_timestamp_candidate_group_count": _count(adaptive.get("same_timestamp_candidate_group_count")),
        "same_timestamp_batching_policy": adaptive.get("same_timestamp_batching_policy"),
        "verified_fill_count": _count(adaptive.get("verified_fill_count")),
        "validation_scope": "CHRONOLOGICAL_WALK_FORWARD_WITHIN_ONE_REPLAY_WINDOW_NOT_INDEPENDENT_EXTERNAL_OOS",
        "limitations": [
            "The trailing selector uses only prior outcomes and appends a candidate outcome after selection; this is chronological walk-forward, not an independent external data window.",
            "The fixed-method benchmark denominators vary because each method has a different number of known outcomes; read known_candidate_count beside every mean.",
            "Reward is a TP1-only R proxy and is not realized PnL; partial exits, TP2 management, fees, spread and slippage are not modeled.",
            "Unresolved outcomes do not train the selector; no-entry candidates that are fully observed contribute 0R under the saved selector policy.",
            "OHLC touch outcomes are not verified exchange fills.",
        ],
    }

    available = bool(depth_audits) and baseline_resolved > 0
    lowest_stop_depth = min(
        (
            key for key, item in depth_audits.items()
            if item.get("stop_rate_pct_of_resolved") is not None
        ),
        key=lambda key: depth_audits[key]["stop_rate_pct_of_resolved"],
        default=None,
    )
    highest_tp1_retention_depth = max(
        (
            key for key, item in depth_audits.items()
            if item.get("baseline_tp1_retention_pct") is not None
        ),
        key=lambda key: depth_audits[key]["baseline_tp1_retention_pct"],
        default=None,
    )
    best_price_depth = max(
        (
            key for key, item in depth_audits.items()
            if item.get("median_entry_price_improvement_r_vs_early") is not None
        ),
        key=lambda key: depth_audits[key]["median_entry_price_improvement_r_vs_early"],
        default=None,
    )
    return {
        "version": REVERSAL_ENTRY_STAGE_RESEARCH_SCHEMA,
        "status": "DESCRIPTIVE_ONLY_NOT_OOS_VALIDATED" if available else "NOT_AVAILABLE",
        "diagnostic_only": True,
        "shadow_only": True,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "replay_engine_rerun": False,
        "authority": "DECISION_ENGINE_V2_REMAINS_SOLE_ENTRY_SL_TP_AUTHORITY",
        "candidate_count": baseline_candidates,
        "baseline_early": {
            "stop_before_tp1_count": baseline_stops,
            "tp1_reached_count": baseline_tp1,
            "unresolved_or_ambiguous_count": baseline_unresolved,
            "resolved_count": baseline_resolved,
            "stop_rate_pct_of_resolved": baseline_stop_rate,
        },
        "confirmation_policy": delayed.get("confirmation_policy"),
        "pullback_policy": delayed.get("pullback_policy"),
        "execution_policy": delayed.get("execution_policy"),
        "depths": depth_audits,
        "adaptive_walk_forward": adaptive_walk_forward_audit,
        "tradeoff_readout": {
            "lowest_stop_rate_depth": lowest_stop_depth,
            "highest_tp1_retention_depth": highest_tp1_retention_depth,
            "best_median_entry_price_depth": best_price_depth,
            "note": (
                "Pullback depth changes which Early candidates receive a delayed Entry touch. "
                "For matched resolved cases, paired outcomes must be read from the transition table; "
                "a lower selected-cohort Stop rate does not mean the delayed Entry converted a Stop into TP1."
            ),
        },
        "verified_fill_count": _count(delayed.get("verified_fill_count")),
        "limitations": [
            "All delayed Entry and outcome observations use closed 1M OHLC touch proxies, not verified exchange fills.",
            "The confirmation requires a later closed 15M close beyond the candidate candle extreme; pullback levels use only favourable extremes known before the current 1M candle.",
            "The original candidate Stop Loss and TP1 are retained for comparability; same-1M-candle Entry/SL/TP1 ordering remains ambiguous.",
            "Stop-rate denominators include only resolved STOP_BEFORE_TP1 and TP1_REACHED cases; unresolved, no-entry and ambiguous cases remain separate.",
            "The cohort is one Replay window with no independent out-of-sample validation or fees/spread/slippage model.",
            "This audit is a renderer-side summary of saved delayed_entry_research; it does not rerun HistoricalReplayEngine or change V2 Entry/SL/TP.",
        ],
        "scope_note": (
            "Entry-stage confirmation and pullback are counterfactual research only. A setup without a later closed "
            "15M confirmation or without a subsequent 1M pullback touch is not treated as an entered trade. "
            "The analysis does not alter Decision Engine V2 authority."
        ),
    }


def build_reversal_quality_gate_shadow(report: dict) -> dict:
    """Build a diagnostic shadow gate from frozen V2 reversal snapshots and persisted outcomes."""
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    cases = execution.get("cases") or []
    reversal_cases = [
        case for case in cases
        if isinstance(case, dict)
        and str(case.get("source") or "").startswith("REVERSAL")
    ]
    decisions = []
    gate_counts = {"PASS": 0, "WAIT": 0, "NO_TRADE": 0}
    feature_counts: dict[str, dict[str, int]] = {}
    outcomes_by_gate: dict[str, dict[str, object]] = {
        key: {"case_count": 0, "outcome_counts": {}, "stop_before_tp1": 0,
              "tp1_reached": 0, "tp2_reached": 0, "tp1_then_stop": 0,
              "unresolved_or_ambiguous": 0}
        for key in ("PASS", "WAIT", "NO_TRADE")
    }

    def _aggregate(group_cases: list[dict], group_decisions: list[dict]) -> dict:
        statuses = {"PASS": 0, "WAIT": 0, "NO_TRADE": 0}
        outcomes: dict[str, int] = {}
        for case, decision in zip(group_cases, group_decisions):
            status = decision["decision"]
            statuses[status] = statuses.get(status, 0) + 1
            outcome = str(case.get("outcome") or "UNKNOWN")
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
        return {
            "case_count": len(group_cases),
            "gate_decisions": statuses,
            "outcome_counts": outcomes,
        }

    for case in reversal_cases:
        result = _reversal_gate_evaluate_case(case)
        decision = {
            "setup_id": case.get("setup_id"),
            "side": str(case.get("side") or "").upper(),
            "source": case.get("source"),
            "candidate_time_utc": case.get("candidate_time_utc"),
            "decision": result["decision"],
            "checks": result["checks"],
            "reason_codes": result["reason_codes"],
            "no_chase_entry_stage": result["no_chase_entry_stage"],
            "oi_context_status": result["oi_context_status"],
            "flow_alignment_state": result["flow_alignment_state"],
            "structure_1h": result["structure_1h"],
            "structure_4h": result["structure_4h"],
            "risk_reward_1": result["risk_reward_1"],
            "snapshot_time_utc": result["snapshot_time_utc"],
            # Outcome is diagnostic-only and is never passed to _reversal_gate_evaluate_case.
            "outcome_diagnostic_only": case.get("outcome"),
        }
        decisions.append(decision)
        gate_counts[result["decision"]] = gate_counts.get(result["decision"], 0) + 1
        for feature, state in result["checks"].items():
            bucket = feature_counts.setdefault(feature, {"PASS": 0, "WAIT": 0, "NO_TRADE": 0})
            bucket[state] = bucket.get(state, 0) + 1

        outcome = str(case.get("outcome") or "UNKNOWN")
        group = outcomes_by_gate[result["decision"]]
        group["case_count"] += 1
        group["outcome_counts"][outcome] = group["outcome_counts"].get(outcome, 0) + 1
        if outcome == "STOP_BEFORE_TP1":
            group["stop_before_tp1"] += 1
        elif outcome == "TP2_REACHED_AFTER_TP1":
            group["tp1_reached"] += 1
            group["tp2_reached"] += 1
        elif outcome.startswith("TP1_"):
            group["tp1_reached"] += 1
            if outcome == "TP1_THEN_STOP_BEFORE_TP2":
                group["tp1_then_stop"] += 1
        else:
            group["unresolved_or_ambiguous"] += 1

    source_groups = {}
    for source in ("REVERSAL_EARLY", "REVERSAL_CONFIRMED"):
        selected = [
            (case, decision)
            for case, decision in zip(reversal_cases, decisions)
            if case.get("source") == source
        ]
        source_groups[source] = _aggregate(
            [item[0] for item in selected], [item[1] for item in selected]
        )

    side_groups = {}
    for side in ("LONG", "SHORT"):
        selected = [
            (case, decision)
            for case, decision in zip(reversal_cases, decisions)
            if str(case.get("side") or "").upper() == side
        ]
        side_groups[side] = _aggregate(
            [item[0] for item in selected], [item[1] for item in selected]
        )

    unique_ids = [case.get("setup_id") for case in reversal_cases if case.get("setup_id")]
    duplicate_setup_ids = len(unique_ids) - len(set(unique_ids))
    missing_context_count = sum(
        1 for case in reversal_cases if not isinstance(case.get("candidate_context"), dict)
    )
    missing_context_by_source = {
        source: sum(
            1 for case in reversal_cases
            if case.get("source") == source
            and not isinstance(case.get("candidate_context"), dict)
        )
        for source in ("REVERSAL_EARLY", "REVERSAL_CONFIRMED")
    }

    efd = execution.get("entry_failure_diagnosis") or {}
    stop_diagnoses = efd.get("by_diagnosis") or {}
    stop_cause_counts = {
        key: value.get("stop_case_count")
        for key, value in stop_diagnoses.items()
        if isinstance(value, dict)
    }
    outcome_separation = _build_reversal_gate_outcome_separation(reversal_cases, decisions)
    saved_research = report.get("research_audits") or {}
    saved_fingerprint = saved_research.get("replay_source_fingerprint_audit") or {}
    early_stop_payload = (
        outcome_separation.get("post_entry_stop_diagnosis") or {}
    ).get("early_reversal_stop_cause_audit") or {}
    early_discriminator_payload = early_stop_payload.get("candidate_vs_tp1_discriminator_audit") or {}
    walk_forward_payload = early_discriminator_payload.get("chronological_walk_forward_audit") or {}
    if walk_forward_payload:
        walk_forward_payload["source_fingerprint_status"] = saved_fingerprint.get("status", "UNKNOWN")
        walk_forward_payload["consumed_source_mismatch_count"] = saved_fingerprint.get(
            "consumed_source_mismatch_count", None,
        )
        walk_forward_payload["replay_engine_source_matches_saved_report"] = (
            saved_fingerprint.get("status") in {"PASS", "PASS_WITH_UNUSED_MISMATCH"}
            and saved_fingerprint.get("consumed_source_mismatch_count") == 0
            and saved_fingerprint.get("unknown_use_mismatch_count", 0) == 0
        )

    early = source_groups.get("REVERSAL_EARLY") or {}
    confirmed = source_groups.get("REVERSAL_CONFIRMED") or {}
    delayed = execution.get("delayed_entry_research") or {}
    p50 = (delayed.get("pullback_depths") or {}).get("PULLBACK_50") or {}
    p50_summary = {
        key: p50.get(key)
        for key in (
            "candidate_count", "confirmation_count", "entry_touch_count",
            "stop_before_tp1_count", "tp1_reached_count", "resolved_count",
            "stop_rate_pct", "median_entry_delay_minutes", "median_risk_reward_1",
            "paired_resolved_count", "paired_outcome_transitions",
        )
    } if p50 else {"status": "UNAVAILABLE"}
    p50_summary["by_side"] = {
        side: {
            key: metrics.get(key)
            for key in (
                "candidate_count", "confirmation_count", "entry_touch_count",
                "stop_before_tp1_count", "tp1_reached_count", "resolved_count",
                "stop_rate_pct", "median_entry_delay_minutes", "median_risk_reward_1",
            )
        }
        for side, metrics in (p50.get("by_side") or {}).items()
        if isinstance(metrics, dict)
    }

    pass_validation = {
        "status": "NOT_VALIDATED_OOS",
        "gate_oos_case_count": 0,
        "target_oos_case_count_min": 100,
        "target_oos_case_count_max": 200,
        "minimum_expectancy_r_after_costs": 0.20,
        "minimum_profit_factor_after_costs": 1.30,
        "verified_fill_count": execution.get("verified_fill_count", 0),
        "cost_model_status": "MISSING_FEES_SPREAD_AND_SLIPPAGE",
        "expectancy_r_after_costs": None,
        "profit_factor_after_costs": None,
    }

    return {
        "version": REVERSAL_QUALITY_GATE_SCHEMA,
        "status": "PARTIAL_CONTEXT" if missing_context_count else "READY_DIAGNOSTIC_ONLY",
        "diagnostic_only": True,
        "shadow_only": True,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "replay_engine_rerun": False,
        "source_revision_preserved": True,
        "authority": "DECISION_ENGINE_V2_REMAINS_SOLE_ENTRY_SL_TP_AUTHORITY",
        "case_count": len(reversal_cases),
        "unique_setup_id_count": len(set(unique_ids)),
        "duplicate_setup_id_count": duplicate_setup_ids,
        "candidate_snapshot_count": len(reversal_cases) - missing_context_count,
        "missing_candidate_context_count": missing_context_count,
        "missing_candidate_context_by_source": missing_context_by_source,
        "gate_decisions": gate_counts,
        "decision_counts_by_side": side_groups,
        "decision_counts_by_source": source_groups,
        "feature_state_counts": feature_counts,
        "outcomes_by_gate_decision": outcomes_by_gate,
        "stop_cause_counts_all_modules": stop_cause_counts,
        "outcome_separation_audit": outcome_separation,
        "variant_comparison": {
            "EARLY_BASELINE": early,
            "CONFIRMED_BASELINE": confirmed,
            "PULLBACK_50_DIAGNOSTIC": p50_summary,
            "one_gate_decision_per_setup_id": True,
            "variant_selection_status": "NOT_YET_ASSIGNED_ACROSS_EARLY_CONFIRMED_AND_P50",
            "variant_selection_blocker": (
                "Confirmed setups do not yet carry a stable parent reversal-event ID linked to the Early "
                "candidate. Do not pair by nearest timestamp or count Early and Confirmed as independent "
                "opportunities until identity linkage is proven."
            ),
            "note": (
                "Gate decisions are one per persisted V2 reversal setup_id. Pullback 50 remains a "
                "separate same-setup counterfactual audit; its touch counts are not added to Early "
                "or Confirmed trade counts. Confirmed setups without their own frozen candidate "
                "snapshot remain WAIT rather than inheriting a different setup's context."
            ),
        },
        "oos_validation": pass_validation,
        "input_semantics": {
            "candidate_snapshot_policy": "FROZEN_CANDIDATE_CONTEXT_ONLY_SNAPSHOT_MUST_NOT_POSTDATE_CANDIDATE",
            "flow_source": (report.get("metadata") or {}).get("flow_source"),
            "flow_limit": (
                "Saved flow is a Binance Spot + USD-M Futures 5M taker-buy quote-volume delta proxy; "
                "it is not anchored CoinGlass CVD or a full independent Taker Delta archive."
            ),
            "oi_policy": (
                "OI changes are retained as parsed context, not directionally gated from sign alone; "
                "rising/falling OI without price/position context is not a directional confirmation."
            ),
            "choch_policy": "CHoCH is not a hard requirement in Shadow v1.",
            "no_chase_policy": (
                "Candidate-time price inside a planned zone is only a plan geometry check. "
                "Actual post-candidate chase / pullback entry is not proven by this snapshot and "
                "must be checked at the later entry stage."
            ),
            "outcome_policy": (
                "STOP/TP outcomes are used only after gate decisions are frozen, for diagnostic "
                "cohort reporting; they never feed PASS/WAIT/NO_TRADE."
            ),
        },
        "limitations": [
            *[
                f"{count} {source} setups without a persisted candidate_context snapshot remain WAIT."
                for source, count in missing_context_by_source.items()
                if count
            ],
            "OHLC path outcomes are not verified exchange fills.",
            "No fees, spread or slippage model is present, so expectancy and profit factor after costs are not computed.",
            "Current Gate sample is not an independent 100-200 case OOS validation.",
            "The saved flow source is a 5M quote-volume delta proxy, not CoinGlass-anchored CVD.",
            "Pullback 50 remains a separate diagnostic counterfactual and is not promoted to production.",
        ],
        "cases": decisions,
        "scope_note": (
            "Diagnostic-only Shadow gate for REVERSAL_EARLY and REVERSAL_CONFIRMED setups. "
            "The evaluator reads frozen candidate_context, candidate timestamp, planned SL and the "
            "candidate-time risk/target fields only. The saved outcome is appended after evaluation "
            "for cohort measurement. No Decision Engine V2 Entry/SL/TP logic is changed."
        ),
    }


def build_reversal_walk_forward_oos_validation(audit: dict) -> dict:
    """Compare realized within-window walk-forward metrics with the selector's stated targets."""
    early = (
        ((audit.get("outcome_separation_audit") or {}).get("post_entry_stop_diagnosis") or {})
        .get("early_reversal_stop_cause_audit") or {}
    )
    discriminator = early.get("candidate_vs_tp1_discriminator_audit") or {}
    walk = discriminator.get("chronological_walk_forward_audit") or {}
    all_metrics = walk.get("oos_binary_metrics_all_decisions") or {}
    active_metrics = walk.get("oos_binary_metrics_filter_active_only") or {}

    def finite_number(value):
        if isinstance(value, bool) or value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) else None

    minimum_retention = finite_number(walk.get("minimum_tp1_retention_pct"))
    minimum_accuracy = finite_number(walk.get("minimum_balanced_accuracy_pct"))
    metrics = {}
    for key, label, threshold in (
        ("tp1_winner_retention_pct", "TP1_WINNER_RETENTION", minimum_retention),
        ("balanced_accuracy_pct", "BALANCED_ACCURACY", minimum_accuracy),
    ):
        all_value = finite_number(all_metrics.get(key))
        active_value = finite_number(active_metrics.get(key))
        active_status = (
            "UNAVAILABLE" if threshold is None or active_value is None
            else "MEETS_TARGET" if active_value >= threshold
            else "BELOW_TARGET"
        )
        metrics[label] = {
            "minimum_pct": threshold,
            "all_decisions_pct": all_value,
            "filter_active_only_pct": active_value,
            "filter_active_status": active_status,
        }

    active_statuses = [item["filter_active_status"] for item in metrics.values()]
    if not metrics or any(value == "UNAVAILABLE" for value in active_statuses):
        status = "NOT_ASSESSABLE"
    elif all(value == "MEETS_TARGET" for value in active_statuses):
        status = "WITHIN_WINDOW_TARGETS_MET"
    else:
        status = "WITHIN_WINDOW_TARGETS_NOT_MET"

    active = walk.get("oos_binary_metrics_filter_active_only") or {}
    all_decisions = walk.get("oos_binary_metrics_all_decisions") or {}
    return {
        "version": "REVERSAL_FILTER_WALK_FORWARD_TARGET_AUDIT_1.0",
        "status": status,
        "diagnostic_only": True,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "replay_engine_rerun": False,
        "validation_scope": walk.get(
            "validation_scope",
            "CHRONOLOGICAL_WALK_FORWARD_WITHIN_ONE_REPLAY_WINDOW_NOT_INDEPENDENT_EXTERNAL_OOS",
        ),
        "candidate_count": walk.get("candidate_count", 0),
        "filter_active_binary_label_count": active.get("binary_label_case_count", 0),
        "all_decisions_binary_label_count": all_decisions.get("binary_label_case_count", 0),
        "metrics": metrics,
        "interpretation": (
            "The filter-active chronological walk-forward outcomes are compared with the "
            "minimum thresholds that were used to select rules from prior history. This is "
            "a within-window research check, not independent external OOS validation and "
            "not a production Entry gate."
        ),
    }


def build_reversal_quality_gate_panel(audit: dict) -> str:
    counts = audit.get("gate_decisions") or {}
    sides = audit.get("decision_counts_by_side") or {}
    sources = audit.get("decision_counts_by_source") or {}
    p50 = (audit.get("variant_comparison") or {}).get("PULLBACK_50_DIAGNOSTIC") or {}

    def _cell(value) -> str:
        return escape(str(value if value is not None else "UNKNOWN"))

    def _summary_row(label: str, item: dict) -> str:
        gate = item.get("gate_decisions") or {}
        return (
            "<tr><td>" + _cell(label) + "</td><td>" + _cell(item.get("case_count", 0))
            + "</td><td>" + _cell(gate.get("PASS", 0)) + "</td><td>"
            + _cell(gate.get("WAIT", 0)) + "</td><td>"
            + _cell(gate.get("NO_TRADE", 0)) + "</td></tr>"
        )

    rows = [
        _summary_row("LONG", sides.get("LONG") or {}),
        _summary_row("SHORT", sides.get("SHORT") or {}),
        _summary_row("REVERSAL_EARLY", sources.get("REVERSAL_EARLY") or {}),
        _summary_row("REVERSAL_CONFIRMED", sources.get("REVERSAL_CONFIRMED") or {}),
    ]
    summary_text = (
        "Cases: " + str(audit.get("case_count", 0))
        + " · PASS: " + str(counts.get("PASS", 0))
        + " · WAIT: " + str(counts.get("WAIT", 0))
        + " · NO TRADE: " + str(counts.get("NO_TRADE", 0))
        + " · Missing frozen snapshots: " + str(audit.get("missing_candidate_context_count", 0))
    )
    p50_side = p50.get("by_side") or {}
    long_p50 = p50_side.get("LONG") or {}
    short_p50 = p50_side.get("SHORT") or {}
    p50_text = (
        "Pullback 50 diagnostic: touches " + str(p50.get("entry_touch_count", "UNKNOWN"))
        + " · Stop " + str(p50.get("stop_before_tp1_count", "UNKNOWN"))
        + " · TP1 " + str(p50.get("tp1_reached_count", "UNKNOWN"))
        + " · median delay " + str(p50.get("median_entry_delay_minutes", "UNKNOWN")) + " min"
        + " · median RR1 " + str(p50.get("median_risk_reward_1", "UNKNOWN"))
        + " · LONG stop/TP1 " + str(long_p50.get("stop_before_tp1_count", "UNKNOWN"))
        + "/" + str(long_p50.get("tp1_reached_count", "UNKNOWN"))
        + " · SHORT stop/TP1 " + str(short_p50.get("stop_before_tp1_count", "UNKNOWN"))
        + "/" + str(short_p50.get("tp1_reached_count", "UNKNOWN"))
    )
    entry_stage = audit.get("entry_stage_research_audit") or {}
    entry_baseline = entry_stage.get("baseline_early") or {}
    entry_depths = entry_stage.get("depths") or {}

    def _entry_stage_row(label: str, item: dict) -> str:
        improvement = item.get("median_entry_price_improvement_r_vs_early")
        rr_delta = item.get("median_risk_reward_1_delta_vs_early")
        quality_delta = (
            ("UNKNOWN" if improvement is None else str(improvement))
            + " / "
            + ("UNKNOWN" if rr_delta is None else str(rr_delta))
        )
        return (
            "<tr><td>" + _cell(label) + "</td><td>" + _cell(item.get("confirmation_count", 0))
            + "</td><td>" + _cell(item.get("entry_touch_count", 0))
            + "</td><td>" + _cell(item.get("stop_before_tp1_count", 0))
            + "</td><td>" + _cell(item.get("tp1_reached_count", 0))
            + "</td><td>" + _cell(item.get("unresolved_after_entry_count", 0))
            + "</td><td>" + _cell(item.get("stop_rate_pct_of_resolved"))
            + "</td><td>" + _cell(item.get("excluded_baseline_stop_count", 0))
            + "</td><td>" + _cell(item.get("excluded_baseline_tp1_count", 0))
            + "</td><td>" + _cell(item.get("median_entry_delay_minutes"))
            + "</td><td>" + _cell(quality_delta) + "</td></tr>"
        )

    entry_rows = [
        _entry_stage_row("25% pullback", entry_depths.get("PULLBACK_25") or {}),
        _entry_stage_row("38.2% pullback", entry_depths.get("PULLBACK_38P2") or {}),
        _entry_stage_row("50% pullback", entry_depths.get("PULLBACK_50") or {}),
    ]
    entry_stage_baseline_text = (
        "Early baseline: "
        + str(entry_stage.get("candidate_count", 0)) + " candidates · "
        + str(entry_baseline.get("stop_before_tp1_count", 0)) + " Stop · "
        + str(entry_baseline.get("tp1_reached_count", 0)) + " TP1 · "
        + str(entry_baseline.get("unresolved_or_ambiguous_count", 0)) + " unresolved · "
        + str(entry_baseline.get("stop_rate_pct_of_resolved", "UNKNOWN"))
        + "% Stop of resolved."
    )
    entry_stage_note = (
        "Paired outcomes and filter trade-offs: "
        + str({
            key: {
                "same_outcome_pairs": (entry_depths.get(key) or {}).get("paired_same_outcome_transition_count"),
                "changed_outcome_pairs": (entry_depths.get(key) or {}).get("paired_changed_outcome_transition_count"),
                "early_Stop_excluded": (entry_depths.get(key) or {}).get("excluded_baseline_stop_count"),
                "early_TP1_not_entered": (entry_depths.get(key) or {}).get("excluded_baseline_tp1_count"),
                "unresolved_excluded": (entry_depths.get(key) or {}).get("excluded_baseline_unresolved_count"),
            }
            for key in ("PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50")
            if key in entry_depths
        })
        + ". Entry ΔR / RR1 Δ are median delayed-minus-Early comparisons. A negative value means delayed Entry is worse on that measure."
    )
    walk_forward = entry_stage.get("adaptive_walk_forward") or {}
    walk_fixed = walk_forward.get("fixed_method_benchmarks") or {}
    walk_methods = walk_forward.get("selected_method_counts") or {}
    walk_weekly = walk_forward.get("weekly_walk_forward") or {}

    def _fixed_method_row(label: str, item: dict) -> str:
        return (
            "<tr><td>" + _cell(label) + "</td><td>" + _cell(item.get("known_candidate_count", 0))
            + "</td><td>" + _cell(item.get("trade_count", 0))
            + "</td><td>" + _cell(item.get("no_trade_count", 0))
            + "</td><td>" + _cell(item.get("stop_count", 0))
            + "</td><td>" + _cell(item.get("tp1_count", 0))
            + "</td><td>" + _cell(item.get("missed_tp1_before_entry_count", 0))
            + "</td><td>" + _cell(item.get("cumulative_reward_r_proxy"))
            + "</td><td>" + _cell(item.get("mean_reward_r_proxy_per_candidate"))
            + "</td></tr>"
        )

    fixed_method_rows = [
        _fixed_method_row("Early", walk_fixed.get("EARLY") or {}),
        _fixed_method_row("Pullback 25%", walk_fixed.get("PULLBACK_25") or {}),
        _fixed_method_row("Pullback 38.2%", walk_fixed.get("PULLBACK_38P2") or {}),
        _fixed_method_row("Pullback 50%", walk_fixed.get("PULLBACK_50") or {}),
    ]

    def _weekly_walk_row(week: str, item: dict) -> str:
        method_text = ", ".join(
            key + ":" + str(value)
            for key, value in sorted((item.get("selected_method_counts") or {}).items())
        )
        return (
            "<tr><td>" + _cell(week) + "</td><td>" + _cell(item.get("decision_count", 0))
            + "</td><td>" + _cell(item.get("known_outcome_count", 0))
            + "</td><td>" + _cell(item.get("unresolved_outcome_count", 0))
            + "</td><td>" + _cell(item.get("trade_count", 0))
            + "</td><td>" + _cell(item.get("no_trade_count", 0))
            + "</td><td>" + _cell(item.get("stop_count", 0))
            + "</td><td>" + _cell(item.get("tp1_count", 0))
            + "</td><td>" + _cell(item.get("missed_tp1_before_entry_count", 0))
            + "</td><td>" + _cell(method_text) + "</td></tr>"
        )

    weekly_walk_rows = [
        _weekly_walk_row(week, item) for week, item in sorted(walk_weekly.items())
    ]
    walk_forward_text = (
        "Chronological walk-forward: "
        + str(walk_forward.get("walk_forward_decision_count", 0)) + " decisions after "
        + str(walk_forward.get("warmup_candidate_count", 0)) + " warm-up candidates · "
        + str(walk_forward.get("known_out_of_sample_count", 0)) + " known / "
        + str(walk_forward.get("unresolved_out_of_sample_count", 0)) + " unresolved · "
        + str(walk_forward.get("trade_count", 0)) + " trades / "
        + str(walk_forward.get("no_trade_count", 0)) + " no-trade · "
        + str(walk_forward.get("missed_tp1_before_entry_count", 0)) + " missed TP1 · "
        + str(walk_forward.get("cumulative_reward_r_proxy", "UNKNOWN")) + "R cumulative proxy."
    )
    walk_methods_text = (
        "Adaptive selections: "
        + ", ".join(key + "=" + str(value) for key, value in sorted(walk_methods.items()))
        + "."
    )
    walk_forward_note = (
        "Training window " + str(walk_forward.get("history_window", "UNKNOWN"))
        + " candidates; minimum " + str(walk_forward.get("minimum_history_observations", "UNKNOWN"))
        + " known observations and " + str(walk_forward.get("minimum_history_trades", "UNKNOWN"))
        + " resolved trades. PULLBACK_25 selected "
        + str(walk_methods.get("PULLBACK_25", 0))
        + " times. This is rolling walk-forward inside one Replay period, not an independent external OOS test. "
        "The R proxy excludes unresolved cases and ignores fees/spread/slippage."
    )
    separation = audit.get("outcome_separation_audit") or {}
    scenarios = separation.get("candidate_filter_scenarios") or {}

    def _outcome_row(label: str, scenario: dict) -> str:
        retained = scenario.get("retained") or {}
        tradeoff = scenario.get("tradeoff_vs_baseline") or {}
        return (
            "<tr><td>" + _cell(label) + "</td><td>" + _cell(retained.get("case_count", 0))
            + "</td><td>" + _cell(retained.get("stop_before_tp1_count", 0))
            + "</td><td>" + _cell(retained.get("tp1_reached_count", 0))
            + "</td><td>" + _cell(retained.get("unresolved_or_ambiguous_count", 0))
            + "</td><td>" + _cell(retained.get("stop_rate_pct_of_resolved"))
            + "</td><td>" + _cell(tradeoff.get("stop_exclusion_pct"))
            + "</td><td>" + _cell(tradeoff.get("tp1_retention_pct"))
            + "</td></tr>"
        )

    feature_breakdowns = separation.get("candidate_feature_breakdowns") or {}

    def _feature_row(label: str, item: dict) -> str:
        ci = item.get("stop_rate_wilson_95_ci_pct")
        ci_text = (str(ci[0]) + "–" + str(ci[1]) + "%") if isinstance(ci, list) and len(ci) == 2 else "UNKNOWN"
        return (
            "<tr><td>" + _cell(label) + "</td><td>" + _cell(item.get("case_count", 0))
            + "</td><td>" + _cell(item.get("stop_before_tp1_count", 0))
            + "</td><td>" + _cell(item.get("tp1_reached_count", 0))
            + "</td><td>" + _cell(item.get("unresolved_or_ambiguous_count", 0))
            + "</td><td>" + _cell(item.get("stop_rate_pct_of_resolved"))
            + "</td><td>" + _cell(ci_text)
            + "</td><td>" + _cell(item.get("sample_flag", "UNKNOWN"))
            + "</td></tr>"
        )

    joint_feature_rows = []
    for feature_name in (
        "REVERSAL_EVENT_AGE_X_SCORE",
        "REVERSAL_EVENT_AGE_X_FLOW",
        "REVERSAL_EVENT_AGE_X_INTRADAY",
        "REVERSAL_EVENT_AGE_X_SIDE",
    ):
        groups = feature_breakdowns.get(feature_name) or {}
        for group_name, item in sorted(groups.items()):
            joint_feature_rows.append(_feature_row(feature_name + " · " + group_name, item))

    outcome_rows = [
        _outcome_row("All reversal candidates", scenarios.get("BASELINE_ALL_REVERSALS") or {}),
        _outcome_row("1H/4H support only", scenarios.get("HIGHER_TIMEFRAME_PASS_ONLY") or {}),
        _outcome_row("Flow support majority only", scenarios.get("FLOW_SUPPORT_MAJORITY_ONLY") or {}),
        _outcome_row("HTF + flow support", scenarios.get("HTF_PASS_AND_FLOW_SUPPORT_MAJORITY") or {}),
        _outcome_row("Shadow Gate PASS only", scenarios.get("SHADOW_GATE_PASS_ONLY") or {}),
        _outcome_row("Flow not opposed", scenarios.get("FLOW_NOT_OPPOSED_ONLY") or {}),
        _outcome_row("Veto only when 1H/4H + flow oppose", scenarios.get("CONJUNCTIVE_OPPOSITION_VETO_ONLY") or {}),
        _outcome_row("Fresh reversal event · age 1 × 15M", scenarios.get("FRESH_REVERSAL_EVENT_AGE_1_ONLY") or {}),
        _outcome_row("Early lane · event age 1 × 15M", scenarios.get("REVERSAL_EARLY_EVENT_AGE_1_ONLY") or {}),
        _outcome_row("Early lane · event age 2+ × 15M", scenarios.get("REVERSAL_EARLY_EVENT_AGE_2_PLUS_ONLY") or {}),
        _outcome_row("Reversal event age 2+ × 15M", scenarios.get("REVERSAL_EVENT_AGE_2_PLUS_ONLY") or {}),
        _outcome_row("Fresh age 1 + candidate score ≥80", scenarios.get("FRESH_AGE_1_AND_SCORE_80_PLUS") or {}),
        _outcome_row("Fresh age 1 + intraday mixed", scenarios.get("FRESH_AGE_1_AND_INTRADAY_MIXED") or {}),
        _outcome_row("Fresh age 1 + intraday mixed + flow support", scenarios.get("FRESH_AGE_1_INTRADAY_MIXED_AND_FLOW_SUPPORT") or {}),
    ]
    post_stop = separation.get("post_entry_stop_diagnosis") or {}
    early_stop_audit = post_stop.get("early_reversal_stop_cause_audit") or {}
    early_stop_rows = []
    early_age_order = {"1": 0, "2": 1, "3": 2, "4+": 3, "UNKNOWN": 4}
    early_age_diagnosis = early_stop_audit.get("by_event_age_and_diagnosis") or {}
    for key, item in sorted(
        early_age_diagnosis.items(),
        key=lambda pair: (
            early_age_order.get(pair[0].split("|", 1)[0], 99),
            pair[0].split("|", 1)[1] if "|" in pair[0] else pair[0],
        ),
    ):
        age, diagnosis = key.split("|", 1) if "|" in key else ("UNKNOWN", key)
        display_diagnosis = (
            "POST_STOP_TP1_RECOVERY (OUTCOME-DEFINED)"
            if diagnosis.upper() == "STOP_TOO_TIGHT_OR_SWEEP"
            else diagnosis
        )
        early_stop_rows.append(
            "<tr><td>" + _cell(age) + "</td><td>" + _cell(display_diagnosis) + "</td><td>"
            + _cell(item.get("stop_case_count", 0)) + "</td><td>"
            + _cell(item.get("post_stop_tp1_reached_count", 0)) + "</td><td>"
            + _cell(item.get("post_stop_tp1_not_reached_complete_horizon_count", 0)) + "</td><td>"
            + _cell(item.get("post_stop_tp1_unknown_or_incomplete_count", 0)) + "</td><td>"
            + _cell(item.get("median_mfe_before_stop_r")) + "</td><td>"
            + _cell(item.get("median_stop_wick_penetration_r")) + "</td></tr>"
        )
    early_discriminator = early_stop_audit.get("candidate_vs_tp1_discriminator_audit") or {}
    hard_case_audit = early_discriminator.get("base_filter_hard_case_audit") or {}
    hard_case_rows = []
    for item in hard_case_audit.get("cases") or []:
        hard_case_rows.append(
            "<tr><td>" + _cell(item.get("disposition")) + "</td><td>" + _cell(item.get("setup_id"))
            + "</td><td>" + _cell(item.get("side")) + "</td><td>" + _cell(item.get("event_age_15m_bars"))
            + "</td><td>" + _cell(item.get("flow_alignment_state")) + "</td><td>"
            + _cell(item.get("intraday_structure_alignment_state")) + "</td><td>"
            + _cell(item.get("structure_1h_side_alignment")) + "</td><td>"
            + _cell(item.get("structure_4h_side_alignment")) + "</td><td>"
            + _cell(item.get("daily_bias_side_alignment")) + "</td><td>"
            + _cell(item.get("spot_futures_15m_flow_alignment")) + "</td><td>"
            + _cell(item.get("candidate_score_band")) + "</td><td>"
            + _cell(item.get("choch_15m_state")) + "</td></tr>"
        )
    hard_case_summary = (
        "Base filter false-retains: " + str(hard_case_audit.get("low_progress_stop_retained_count", 0))
        + " low-progress Stops · false-rejects: " + str(hard_case_audit.get("tp1_winner_rejected_count", 0))
        + " TP1 winners. Flow-opposition salvage selects "
        + str((hard_case_audit.get("flow_opposition_salvage_check") or {}).get("low_progress_stop_selected", 0))
        + " low-progress Stops and "
        + str((hard_case_audit.get("flow_opposition_salvage_check") or {}).get("tp1_winner_selected", 0))
        + " TP1 winners, so it does not separate them."
    )
    discriminator_feature_rows = []
    for feature_name, categories in (early_discriminator.get("feature_distributions") or {}).items():
        for category, item in categories.items():
            discriminator_feature_rows.append(
                "<tr><td>" + _cell(feature_name) + "</td><td>" + _cell(category) + "</td><td>"
                + _cell(item.get("low_progress_stop_count", 0)) + "</td><td>"
                + _cell(item.get("tp1_winner_count", 0)) + "</td></tr>"
            )
    discriminator_scenario_rows = []
    scenario_labels = {
        "AGE_1_ONLY": "Keep event age = 1",
        "AGE_1_AND_FLOW_NOT_OPPOSED": "Keep age = 1 + Flow not opposed",
        "AGE_1_AND_INTRADAY_NOT_OPPOSED": "Keep age = 1 + intraday not opposed",
        "AGE_1_AND_FLOW_AND_INTRADAY_NOT_OPPOSED": "Keep age = 1 + Flow and intraday not opposed",
        "AGE_1_AND_FLOW_NOT_OPPOSED_AND_H4_NOT_OPPOSED": "Keep age = 1 + Flow not opposed + 4H not opposed",
    }
    for scenario_name, item in (early_discriminator.get("candidate_only_filter_scenarios") or {}).items():
        discriminator_scenario_rows.append(
            "<tr><td>" + _cell(scenario_labels.get(scenario_name, scenario_name)) + "</td><td>"
            + _cell(item.get("low_progress_stop_rejected", 0)) + " / "
            + _cell(item.get("low_progress_stop_total", 0)) + " ("
            + _cell(item.get("low_progress_stop_rejection_pct")) + "%)</td><td>"
            + _cell(item.get("tp1_winner_retained", 0)) + " / "
            + _cell(item.get("tp1_winner_total", 0)) + " ("
            + _cell(item.get("tp1_winner_retention_pct")) + "%)</td></tr>"
        )
    discriminator_summary = (
        "Comparison: " + str((early_discriminator.get("comparison_cohort_counts") or {}).get("low_progress_stop_count", 0))
        + " low-progress Stop cases vs "
        + str((early_discriminator.get("comparison_cohort_counts") or {}).get("tp1_winner_count", 0))
        + " TP1 winners · other Stop diagnoses excluded: "
        + str((early_discriminator.get("comparison_cohort_counts") or {}).get("other_stop_diagnosis_excluded_count", 0))
        + " · unresolved excluded: "
        + str((early_discriminator.get("comparison_cohort_counts") or {}).get("unresolved_or_ambiguous_excluded_count", 0))
        + " · valid candidate snapshots: " + str(early_discriminator.get("valid_comparison_case_count", 0))
        + ". " + str(early_discriminator.get("interpretation_policy") or "")
    )
    walk_filter = early_discriminator.get("chronological_walk_forward_audit") or {}
    walk_filter_all = walk_filter.get("oos_binary_metrics_all_decisions") or {}
    walk_filter_active = walk_filter.get("oos_binary_metrics_filter_active_only") or {}
    walk_validation = build_reversal_walk_forward_oos_validation(audit)
    walk_validation_rows = []
    for metric_name, metric in walk_validation.get("metrics", {}).items():
        walk_validation_rows.append(
            "<tr><td>" + _cell(metric_name) + "</td><td>"
            + _cell(metric.get("minimum_pct")) + "%</td><td>"
            + _cell(metric.get("all_decisions_pct")) + "%</td><td>"
            + _cell(metric.get("filter_active_only_pct")) + "%</td><td>"
            + _cell(metric.get("filter_active_status")) + "</td></tr>"
        )
    walk_validation_summary = (
        walk_validation.get("status", "NOT_ASSESSABLE")
        + " · filter-active labelled cases: "
        + str(walk_validation.get("filter_active_binary_label_count", 0))
        + " · no V2 promotion from this within-window result."
    )
    walk_filter_summary = (
        "Strict event-time walk-forward: "
        + str(walk_filter.get("candidate_count", 0)) + " Early setups · "
        + str(walk_filter.get("eligible_binary_label_count", 0)) + " binary-labelled cases · "
        + str(walk_filter.get("history_ready_candidate_decision_count", 0)) + " decisions with mature history · "
        + str(walk_filter.get("warmup_or_insufficient_history_decision_count", 0)) + " warm-up kept ALL · "
        + str(walk_filter.get("selected_rule_counts") or {})
        + " · source fingerprint " + str(walk_filter.get("source_fingerprint_status", "UNKNOWN"))
        + " (consumed mismatches " + str(walk_filter.get("consumed_source_mismatch_count", "UNKNOWN")) + ")"
        + ". All decisions: rejected low-progress Stops "
        + str(walk_filter_all.get("low_progress_stop_rejected", 0)) + "/"
        + str(walk_filter_all.get("low_progress_stop_count", 0)) + " ("
        + str(walk_filter_all.get("low_progress_stop_rejection_pct")) + "%) · retained TP1 winners "
        + str(walk_filter_all.get("tp1_winner_retained", 0)) + "/"
        + str(walk_filter_all.get("tp1_winner_count", 0)) + " ("
        + str(walk_filter_all.get("tp1_winner_retention_pct")) + "%). Filter-active only: "
        + str(walk_filter_active.get("low_progress_stop_rejected", 0)) + "/"
        + str(walk_filter_active.get("low_progress_stop_count", 0)) + " Stops rejected · "
        + str(walk_filter_active.get("tp1_winner_retained", 0)) + "/"
        + str(walk_filter_active.get("tp1_winner_count", 0)) + " TP1 retained. Strictly earlier first-event timestamps only; this is within-window research, not external OOS."
    )
    candidate_review = early_discriminator.get("candidate_time_feature_review") or {}
    review_age = candidate_review.get("event_age_15m_bars") or {}
    review_age_stop = review_age.get("LOW_PROGRESS_STOP") or {}
    review_age_tp1 = review_age.get("TP1_WINNER") or {}
    review_score = candidate_review.get("candidate_score") or {}
    review_score_stop = review_score.get("LOW_PROGRESS_STOP") or {}
    review_score_tp1 = review_score.get("TP1_WINNER") or {}
    review_rr = candidate_review.get("planned_risk_reward_1") or {}
    review_rr_stop = review_rr.get("LOW_PROGRESS_STOP") or {}
    review_rr_tp1 = review_rr.get("TP1_WINNER") or {}
    review_choch = candidate_review.get("choch") or {}
    review_choch_15m = review_choch.get("15M") or {}
    review_choch_1h = review_choch.get("1H") or {}
    review_choch_15m_stop = review_choch_15m.get("LOW_PROGRESS_STOP") or {}
    review_choch_15m_tp1 = review_choch_15m.get("TP1_WINNER") or {}
    review_choch_1h_stop = review_choch_1h.get("LOW_PROGRESS_STOP") or {}
    review_choch_1h_tp1 = review_choch_1h.get("TP1_WINNER") or {}
    candidate_time_review_text = (
        "Candidate-time review · low-progress Stop / TP1 cohorts: "
        + str(review_age_stop.get("AGE_1", 0)) + "/" + str(review_age_stop.get("AGE_2_PLUS", 0))
        + " Stop cases at age 1 / age 2+ vs "
        + str(review_age_tp1.get("AGE_1", 0)) + "/" + str(review_age_tp1.get("AGE_2_PLUS", 0))
        + " TP1 winners. Score median "
        + str(review_score_stop.get("median", "UNKNOWN")) + " vs "
        + str(review_score_tp1.get("median", "UNKNOWN"))
        + "; planned RR1 median "
        + str(review_rr_stop.get("median", "UNKNOWN")) + "R vs "
        + str(review_rr_tp1.get("median", "UNKNOWN")) + "R. Confirmed CHoCH 15M "
        + str(review_choch_15m_stop.get("confirmed_count", 0)) + " / "
        + str(review_choch_15m_tp1.get("confirmed_count", 0))
        + ", CHoCH 1H "
        + str(review_choch_1h_stop.get("confirmed_count", 0)) + " / "
        + str(review_choch_1h_tp1.get("confirmed_count", 0))
        + ". " + str(candidate_review.get("research_conclusion") or "No candidate-only filter is promoted.")
    )
    coverage_audit = audit.get("candidate_snapshot_coverage_audit") or {}
    recovery_audit = audit.get("candidate_snapshot_recovery_audit") or {}
    recovery_counts = recovery_audit.get("recovery_counts") or {}
    coverage_status = coverage_audit.get("snapshot_status_counts") or {}
    coverage_by_source = coverage_audit.get("by_source") or {}
    coverage_rows = []
    for source_name, item in sorted(coverage_by_source.items()):
        status_counts = item.get("snapshot_status_counts") or {}
        valid_labels = item.get("valid_snapshot_label_counts") or {}
        outcome_labels = item.get("outcome_label_counts") or {}
        coverage_rows.append(
            "<tr><td>" + _cell(source_name) + "</td><td>" + _cell(item.get("case_count", 0))
            + "</td><td>" + _cell(outcome_labels.get("LOW_PROGRESS_STOP", 0))
            + "</td><td>" + _cell(outcome_labels.get("TP1_WINNER", 0))
            + "</td><td>" + _cell(status_counts.get("VALID_AS_OF", 0))
            + "</td><td>" + _cell(status_counts.get("MISSING_CONTEXT", 0))
            + "</td><td>" + _cell(status_counts.get("MISSING_TIME", 0))
            + "</td><td>" + _cell(status_counts.get("AFTER_CANDIDATE", 0))
            + "</td><td>" + _cell(valid_labels.get("LOW_PROGRESS_STOP", 0))
            + "</td><td>" + _cell(valid_labels.get("TP1_WINNER", 0))
            + "</td></tr>"
        )
    coverage_summary_text = (
        str(coverage_audit.get("total_execution_case_count", 0)) + " execution cases: "
        + str(coverage_status.get("VALID_AS_OF", 0)) + " valid frozen candidate snapshots · "
        + str(coverage_status.get("MISSING_CONTEXT", 0)) + " missing context · "
        + str(coverage_status.get("MISSING_TIME", 0)) + " missing timestamps · "
        + str(coverage_status.get("AFTER_CANDIDATE", 0)) + " future-dated snapshots. "
        + str((coverage_audit.get("valid_snapshot_comparison_counts") or {}).get("low_progress_stop_count", 0))
        + " low-progress Stops and "
        + str((coverage_audit.get("valid_snapshot_comparison_counts") or {}).get("tp1_winner_count", 0))
        + " TP1 winners have valid snapshots for candidate-time comparison. "
        + "Exact CSV recovery restored " + str(recovery_audit.get("restored_context_count", 0))
        + " missing contexts from unique same-setup, same-candidate-time rows; rejected duplicate, "
        + "timestamp or source mismatches: "
        + str(recovery_counts.get("duplicate_exact_rows", 0)
              + recovery_counts.get("row_timestamp_mismatch", 0)
              + recovery_counts.get("source_mismatch", 0)
              + recovery_counts.get("plan_source_or_side_mismatch", 0))
        + ". Future rows used: " + str(recovery_audit.get("future_rows_used", "UNKNOWN")) + ". "
        + str(coverage_audit.get("interpretation") or "")
    )
    early_stop_summary = (
        "REVERSAL_EARLY Stop cases: " + str(early_stop_audit.get("stop_case_count", 0))
        + " · candidate snapshots as-of: "
        + str((early_stop_audit.get("candidate_snapshot_status_counts") or {}).get("VALID_AS_OF", 0))
        + " · missing timestamps: "
        + str((early_stop_audit.get("candidate_snapshot_status_counts") or {}).get("MISSING_TIME", 0))
        + " · future snapshots rejected: "
        + str((early_stop_audit.get("candidate_snapshot_status_counts") or {}).get("AFTER_CANDIDATE", 0))
        + ". " + str(early_stop_audit.get("interpretation_policy") or "")
    )
    displayed_diagnosis_counts = {}
    for diagnosis_name, diagnosis_count in (post_stop.get("diagnosis_counts") or {}).items():
        display_name = (
            "POST_STOP_TP1_RECOVERY (OUTCOME-DEFINED)"
            if str(diagnosis_name).upper() == "STOP_TOO_TIGHT_OR_SWEEP"
            else str(diagnosis_name)
        )
        displayed_diagnosis_counts[display_name] = (
            displayed_diagnosis_counts.get(display_name, 0) + int(diagnosis_count or 0)
        )
    separation_note = (
        "Outcome separation is descriptive only. Resolved-only stop rate excludes "
        "unresolved/ambiguous cases. Retrospective outcome labels: "
        + str(displayed_diagnosis_counts)
        + ". No filter is promoted; OOS remains unvalidated."
    )
    style = "width:100%;border-collapse:collapse;margin:8px 0"
    return "".join([
        REVERSAL_QUALITY_GATE_PANEL_START,
        "<h2>Reversal Quality Gate · Shadow 1.0</h2>",
        "<p>" + _cell(REVERSAL_QUALITY_GATE_SCHEMA) + "</p>",
        "<p id=\"reversalQualityGateSummary\">" + _cell(summary_text) + "</p>",
        "<p>Shadow-only. V2 remains the sole Entry/SL/TP authority; PASS means eligible for a later entry-stage check, not a live order authorization.</p>",
        "<table style=\"" + style + "\"><thead><tr><th>Group</th><th>Cases</th><th>PASS</th><th>WAIT</th><th>NO TRADE</th></tr></thead><tbody>",
        "".join(rows),
        "</tbody></table>",
        "<p>" + _cell(p50_text) + "</p>",
        "<h3>Entry-Stage Confirmation and Pullback · Research Only</h3>",
        "<p>" + _cell(entry_stage_baseline_text) + "</p>",
        "<table style=\"" + style + "\"><thead><tr><th>Entry method</th><th>15M confirms</th><th>1M touches</th><th>Stop</th><th>TP1</th><th>Unresolved</th><th>Stop % resolved</th><th>Early Stops excluded</th><th>Early TP1 not entered</th><th>Median delay min</th><th>Median Entry ΔR / RR1 Δ</th></tr></thead><tbody>",
        "".join(entry_rows),
        "</tbody></table>",
        "<p>" + _cell(entry_stage_note) + "</p>",
        "<p>15M confirmation means a later closed 15M candle closes beyond the candidate candle extreme. A 1M pullback touch is still an OHLC estimate. No verified fills are available; this is not live Entry authority or a production filter.</p>",
        "<h3>Chronological Walk-Forward · Same Replay Window</h3>",
        "<p>" + _cell(walk_forward_text) + "</p>",
        "<p>" + _cell(walk_methods_text) + "</p>",
        "<table style=\"" + style + "\"><thead><tr><th>Fixed method</th><th>Known OOS</th><th>Trades</th><th>No trade</th><th>Stop</th><th>TP1</th><th>Missed TP1</th><th>Cumulative R proxy</th><th>Mean R / candidate</th></tr></thead><tbody>",
        "".join(fixed_method_rows),
        "</tbody></table>",
        "<table style=\"" + style + "\"><thead><tr><th>UTC week</th><th>Decisions</th><th>Known</th><th>Unresolved</th><th>Trades</th><th>No trade</th><th>Stop</th><th>TP1</th><th>Missed TP1</th><th>Selected methods</th></tr></thead><tbody>",
        "".join(weekly_walk_rows),
        "</tbody></table>",
        "<p>" + _cell(walk_forward_note) + "</p>",
        "<h3>Candidate Feature Outcome Separation · Research Only</h3>",
        "<table style=\"" + style + "\"><thead><tr><th>Candidate filter</th><th>Retained</th><th>Stop</th><th>TP1</th><th>Unresolved</th><th>Stop % resolved</th><th>Stop cases excluded %</th><th>TP1 retained %</th></tr></thead><tbody>",
        "".join(outcome_rows),
        "</tbody></table>",
        "<p>" + _cell(separation_note) + "</p>",
        "<h3>Candidate-Time Snapshot Coverage · All Execution Modules</h3>",
        "<p id=\"candidateSnapshotCoverageSummary\">" + _cell(coverage_summary_text) + "</p>",
        "<table style=\"" + style + "\"><thead><tr><th>Source</th><th>Cases</th><th>Low-progress Stop</th><th>TP1 winner</th><th>Valid snapshot</th><th>Missing context</th><th>Missing time</th><th>Future snapshot</th><th>Valid low-progress</th><th>Valid TP1</th></tr></thead><tbody>",
        "".join(coverage_rows),
        "</tbody></table>",
        "<h3>Early Reversal Stop Outcome Attribution × Candidate Freshness · Diagnostic</h3>",
        "<p>" + _cell(early_stop_summary) + "</p>",
        "<table style=\"" + style + "\"><thead><tr><th>Event age · 15M bars</th><th>Retrospective outcome label</th><th>Stop cases</th><th>TP1 after Stop</th><th>No TP1 · complete horizon</th><th>Unknown / incomplete</th><th>Median MFE before Stop (R)</th><th>Median wick beyond Stop (R)</th></tr></thead><tbody>",
        "".join(early_stop_rows),
        "</tbody></table>",
        "<p id=\"stopDiagnosisOutcomeLabelWarning\">Interpretation guard: STOP_TOO_TIGHT_OR_SWEEP is assigned only when TP1 is reached after the original Stop. It is an outcome-defined retrospective label, not independent evidence that the Stop was too tight or that a liquidity sweep occurred. Do not use this label to widen Stop Loss or as a candidate-time filter.</p>",
        "<h3>Low-Progress Stop vs TP1 Winner · Candidate Feature Comparison</h3>",
        "<p>" + _cell(discriminator_summary) + "</p>",
        "<table style=\"" + style + "\"><thead><tr><th>Candidate-only selection test</th><th>Low-progress Stops rejected</th><th>TP1 winners retained</th></tr></thead><tbody>",
        "".join(discriminator_scenario_rows),
        "</tbody></table>",
        "<h4>Strict Event-Time Walk-Forward · Candidate Filter Shadow</h4>",
        "<p>" + _cell(walk_filter_summary) + "</p>",
        "<h4>Candidate-Time Feature Review · Diagnostic Only</h4>",
        "<p id=\"candidateTimeFeatureReview\">" + _cell(candidate_time_review_text) + "</p>",
        "<h4>Walk-Forward Target Audit · Shadow Only</h4>",
        "<p id=\"reversalWalkForwardTargetAuditSummary\">" + _cell(walk_validation_summary) + "</p>",
        "<table style=\""+style+"\"><thead><tr><th>Metric</th><th>Minimum</th><th>All decisions</th><th>Filter-active only</th><th>Filter-active check</th></tr></thead><tbody>",
        "".join(walk_validation_rows),
        "</tbody></table>",
        "<p>"+_cell(walk_validation.get("interpretation") or "")+"</p>",
        "<p>The selector trains only after a prior setup's first 1M Stop/TP1 event is strictly earlier than the current candidate time. Same-time peers share the same history. Other Stop diagnoses and unresolved cases do not train the binary selector. The selector defaults to ALL during warm-up or when historical separation is weak.</p>",
        "<table style=\"" + style + "\"><thead><tr><th>Candidate feature</th><th>Value</th><th>Low-progress Stops</th><th>TP1 winners</th></tr></thead><tbody>",
        "".join(discriminator_feature_rows),
        "</tbody></table>",
        "<h4>Base Filter Hard Cases · Candidate-Time Snapshots Only</h4>",
        "<p>" + _cell(hard_case_summary) + "</p>",
        "<table style=\"" + style + "\"><thead><tr><th>Disposition</th><th>Setup ID</th><th>Side</th><th>Event age</th><th>Flow</th><th>Intraday</th><th>1H</th><th>4H</th><th>Daily</th><th>Spot/Futures 15M</th><th>Score</th><th>CHoCH 15M</th></tr></thead><tbody>",
        "".join(hard_case_rows),
        "</tbody></table>",
        "<p>Counts compare retrospective labels but all feature values are frozen candidate-time values. The cohort excludes other Stop diagnoses and unresolved outcomes; small sample and single-window limitations apply. Do not promote these filters to V2 without independent OOS replay.</p>",
        "<h3>Freshness × Candidate Context Cross-tabs · Diagnostic</h3>",
        "<table style=\"" + style + "\"><thead><tr><th>Candidate cohort</th><th>Cases</th><th>Stop</th><th>TP1</th><th>Unresolved</th><th>Stop % resolved</th><th>Stop 95% Wilson CI</th><th>Sample</th></tr></thead><tbody>",
        "".join(joint_feature_rows),
        "</tbody></table>",
        "<p>Cross-tabs use frozen candidate-time context and are descriptive only; small groups are not entry rules. Stop confidence intervals use the Wilson 95% interval; stop exclusion and TP1 retention are measured against all reversal cases in this Replay window.</p>",
        "<p>Flow uses the saved Binance 5M taker-buy quote-volume delta proxy, not anchored CoinGlass CVD. OI is contextual, not directionally gated from sign alone. CHoCH is not mandatory. No-chase must be checked at the later entry stage.</p>",
        "<p>OOS validation: NOT VALIDATED. Target 100-200 independent OOS setups; fees/spread/slippage and verified fills are not yet available.</p>",
        "<p>" + _cell(audit.get("scope_note") or "") + "</p>",
        REVERSAL_QUALITY_GATE_PANEL_END,
    ])


def recover_candidate_contexts_from_replay_csv(report: dict, csv_text: str) -> dict:
    """Rehydrate missing contexts only from a unique exact candidate row in saved Replay CSV."""
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    cases = execution.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("Replay execution cases must be a list.")

    reader = csv.DictReader(io.StringIO(str(csv_text or "").lstrip("\ufeff")))
    if not reader.fieldnames:
        return {
            "version": "REPLAY_CSV_EXACT_CANDIDATE_CONTEXT_RECOVERY_1.0",
            "status": "UNAVAILABLE_NO_CSV_HEADER",
            "replay_engine_rerun": False,
            "restored_context_count": 0,
        }

    required_columns = {
        "close_time_ms", "time_utc", "entry_decision_candidate_setup_id",
        "entry_decision_source", "entry_decision_selected_plan_json",
    }
    missing_columns = sorted(required_columns - set(reader.fieldnames or []))
    if missing_columns:
        return {
            "version": "REPLAY_CSV_EXACT_CANDIDATE_CONTEXT_RECOVERY_1.0",
            "status": "UNAVAILABLE_REQUIRED_CSV_COLUMNS_MISSING",
            "missing_columns": missing_columns,
            "replay_engine_rerun": False,
            "restored_context_count": 0,
        }

    rows_by_key: dict[tuple[int, str], list[dict]] = {}
    csv_row_count = 0
    for row in reader:
        csv_row_count += 1
        setup_id = str(row.get("entry_decision_candidate_setup_id") or "").strip()
        close_ms_raw = str(row.get("close_time_ms") or "").strip()
        if close_ms_raw and close_ms_raw.lstrip("-").isdigit():
            try:
                close_ms = int(close_ms_raw)
            except (TypeError, ValueError, OverflowError):
                close_ms = None
        else:
            close_ms = _execution_timestamp_ms(row.get("close_time_ms"))
        if not setup_id or setup_id in {"—", "-"} or close_ms is None:
            continue
        rows_by_key.setdefault((close_ms, setup_id), []).append(row)

    def numeric(value):
        try:
            result = float(value)
            return result if math.isfinite(result) else None
        except (TypeError, ValueError, OverflowError):
            return None

    def timestamp(value):
        if isinstance(value, str):
            text_value = value.strip()
            if text_value and text_value.lstrip("-").isdigit():
                try:
                    return int(text_value)
                except (TypeError, ValueError, OverflowError):
                    return None
        return _execution_timestamp_ms(value)

    def boolean(value):
        if isinstance(value, bool):
            return value
        text_value = str(value or "").strip().upper()
        if text_value in {"TRUE", "1", "YES"}:
            return True
        if text_value in {"FALSE", "0", "NO"}:
            return False
        return None

    def label(value):
        text_value = str(value or "").strip()
        return text_value.upper() if text_value and text_value not in {"—", "-"} else "UNKNOWN"

    def direction(value):
        text_value = label(value)
        return text_value if text_value in {"BULLISH", "BEARISH"} else "UNKNOWN"

    plan_fields = (
        "source_code", "side", "status", "reason", "entry_authority",
        "eligible", "selected", "structural_ready", "entry", "entry_min",
        "entry_max", "stop_loss", "take_profit_1", "take_profit_2",
        "risk_reward_1", "risk_pct", "score", "priority_score",
        "target_source", "target_quality_state", "flow_state",
        "daily_context", "daily_alignment", "setup_id", "setup_event_time_ms",
        "setup_anchor_timeframe", "setup_anchor_type", "setup_anchor_price",
    )
    breakout_fields = (
        "radar_status", "radar_direction", "radar_score",
        "radar_lookback_bars", "compression_valid", "range_high", "range_low",
        "trigger_up", "trigger_down", "breakout_state", "breakout_direction",
        "breakout_timeframe", "breakout_time_ms", "breakout_age_bars",
        "breakout_level", "breakout_trigger", "breakout_invalidation",
        "breakout_entry_early_status", "breakout_entry_retest_status",
        "breakout_entry_no_retest_status", "breakout_15m_state",
        "breakout_15m_direction", "breakout_15m_time_ms", "breakout_15m_level",
        "breakout_1h_state", "breakout_1h_direction", "breakout_1h_time_ms",
        "breakout_1h_level", "breakout_4h_state", "breakout_4h_direction",
        "breakout_4h_time_ms", "breakout_4h_level", "breakout_1d_state",
        "breakout_1d_direction", "breakout_1d_time_ms", "breakout_1d_level",
        "decision_engine_v2_breakout_state", "decision_engine_v2_breakout_direction",
        "decision_engine_v2_breakout_compression_valid",
        "decision_engine_v2_breakout_range_high", "decision_engine_v2_breakout_range_low",
        "decision_engine_v2_breakout_setup_event_time_ms", "decision_engine_v2_breakout_level",
        "decision_engine_v2_breakout_watch_score", "decision_engine_v2_breakout_watch_direction",
        "decision_engine_v2_pre_breakout_watch_state", "decision_engine_v2_pre_breakout_watch_id",
        "decision_engine_v2_pre_breakout_watch_tier",
        "decision_engine_v2_breakout_watch_edge_touches",
        "decision_engine_v2_breakout_watch_top_touches",
        "decision_engine_v2_breakout_watch_bottom_touches",
        "decision_engine_v2_pre_breakout_rearm_state",
        "decision_engine_v2_pre_breakout_rearm_mode",
        "decision_engine_v2_post_watch_continuation_state",
        "decision_engine_v2_core_watch_outcome", "decision_engine_v2_core_watch_id",
        "decision_engine_v2_core_watch_handoff_class",
    )
    trend_fields = (
        "trend_trade_status", "trend_trade_direction",
        "trend_trade_daily_alignment_status", "trend_trade_reason",
        "trend_trade_daily_bias", "decision_engine_v2_trend_state",
        "decision_engine_v2_trend_regime", "decision_engine_v2_trend_plan_entry",
        "decision_engine_v2_trend_plan_stop_loss",
        "decision_engine_v2_trend_plan_take_profit_1",
        "decision_engine_v2_trend_plan_risk_reward_1",
        "decision_engine_v2_trend_plan_structural_ready",
        "decision_engine_v2_trend_base_stop_loss",
        "decision_engine_v2_trend_base_risk_reward_1",
        "decision_engine_v2_trend_stop_risk_expansion",
        "decision_engine_v2_trend_risk_reward_delta",
    )
    intermediate_fields = (
        "intermediate_replay_candidate_id", "intermediate_replay_zone_low",
        "intermediate_replay_zone_high", "intermediate_replay_zone_tolerance",
        "intermediate_replay_zone_state", "intermediate_replay_retest_confirmed_this_bar",
        "intermediate_replay_zone_broken_this_bar", "intermediate_replay_v2_blocker",
        "structure_4h_swing_map_status", "structure_4h_active_major_swing_id",
        "structure_4h_active_major_direction", "structure_4h_active_major_leg_direction",
        "structure_4h_latest_intermediate_entry_candidate_id",
        "structure_4h_latest_intermediate_entry_candidate_side",
        "structure_4h_latest_intermediate_entry_candidate_price",
        "structure_4h_latest_intermediate_entry_candidate_pivot_time_ms",
        "structure_4h_latest_intermediate_entry_candidate_confirmed_at_ms",
        "decision_engine_v2_major_wave_context_status",
        "decision_engine_v2_major_wave_context_applied",
        "decision_engine_v2_major_wave_intermediate_swing_id",
        "decision_engine_v2_major_wave_stop_reference_price",
    )

    def source_fields(row, fields):
        return {field: row[field] for field in fields if field in row and row[field] != ""}

    def make_context(case: dict, row: dict, plan: dict) -> dict:
        side = str(case.get("side") or plan.get("side") or "").strip().upper()
        expected = "BULLISH" if side == "LONG" else "BEARISH" if side == "SHORT" else None
        opposed = "BEARISH" if expected == "BULLISH" else "BULLISH" if expected == "BEARISH" else None
        structures = [direction(row.get(key)) for key in ("structure_15m", "structure_1h", "structure_4h")]
        known_structures = [value for value in structures if value in {"BULLISH", "BEARISH"}]
        structure_support = sum(value == expected for value in known_structures) if expected else 0
        structure_opposed = sum(value == opposed for value in known_structures) if expected else 0
        if len(known_structures) < 2:
            structure_state = "INSUFFICIENT_DATA"
        elif structure_support == len(known_structures):
            structure_state = "ALL_KNOWN_TFS_SUPPORT"
        elif structure_support > structure_opposed:
            structure_state = "SUPPORT_MAJORITY"
        elif structure_opposed > structure_support:
            structure_state = "OPPOSITION_MAJORITY"
        else:
            structure_state = "MIXED"

        flow_values = [
            direction(row.get(key))
            for key in ("flow_spot_15m", "flow_spot_1h", "flow_futures_15m", "flow_futures_1h")
        ]
        known_flow = [value for value in flow_values if value in {"BULLISH", "BEARISH"}]
        flow_support = sum(value == expected for value in known_flow) if expected else 0
        flow_opposed = sum(value == opposed for value in known_flow) if expected else 0
        if len(known_flow) < 3:
            flow_state = "INSUFFICIENT_DATA"
        elif flow_support == len(known_flow):
            flow_state = "ALL_KNOWN_LANES_SUPPORT"
        elif flow_support > flow_opposed:
            flow_state = "SUPPORT_MAJORITY"
        elif flow_opposed > flow_support:
            flow_state = "OPPOSITION_MAJORITY"
        else:
            flow_state = "MIXED"

        plan_snapshot = {field: plan[field] for field in plan_fields if field in plan}
        context = {
            "version": "V2_NON_REVERSAL_CANDIDATE_CONTEXT_1.0",
            "snapshot_policy": "EXACT_CLOSED_15M_CSV_CANDIDATE_ROW_ONLY",
            "snapshot_time_utc": row.get("time_utc"),
            "candidate_time_ms": timestamp(row.get("close_time_ms")),
            "source_code": str(case.get("source") or "").strip().upper(),
            "side": label(side),
            "candidate_setup_id": str(row.get("entry_decision_candidate_setup_id") or ""),
            "candidate_setup_is_new": boolean(row.get("entry_decision_candidate_setup_is_new")),
            "candidate_setup_bars_seen": numeric(row.get("entry_decision_candidate_setup_bars_seen")),
            "candidate_price": numeric(row.get("price")),
            "candidate_candle_high": numeric(row.get("replay_high")),
            "candidate_candle_low": numeric(row.get("replay_low")),
            "candidate_candle_close": numeric(row.get("replay_close")),
            "entry_decision_state": label(row.get("entry_decision_state")),
            "decision_engine_v2_state": label(row.get("decision_engine_v2_state")),
            "decision_engine_v2_entry_state": label(row.get("decision_engine_v2_entry_state")),
            "decision_engine_v2_entry_side": label(row.get("decision_engine_v2_entry_side")),
            "decision_engine_v2_entry_source": label(row.get("decision_engine_v2_entry_source")),
            "structure_15m": label(row.get("structure_15m")),
            "structure_1h": label(row.get("structure_1h")),
            "structure_4h": label(row.get("structure_4h")),
            "structure_1d": label(row.get("structure_1d")),
            "daily_bias": label(row.get("daily_bias")),
            "v2_daily_bias": label(row.get("decision_engine_v2_daily_bias")),
            "v2_trend_regime": label(row.get("decision_engine_v2_trend_regime")),
            "intraday_structure_alignment_state": structure_state,
            "intraday_structure_support_count": structure_support,
            "intraday_structure_opposed_count": structure_opposed,
            "intraday_structure_known_count": len(known_structures),
            "flow_alignment_state": flow_state,
            "flow_alignment_support_count": flow_support,
            "flow_alignment_opposed_count": flow_opposed,
            "flow_alignment_known_count": len(known_flow),
            "flow_spot_15m": label(row.get("flow_spot_15m")),
            "flow_spot_1h": label(row.get("flow_spot_1h")),
            "flow_spot_4h": label(row.get("flow_spot_4h")),
            "flow_futures_15m": label(row.get("flow_futures_15m")),
            "flow_futures_1h": label(row.get("flow_futures_1h")),
            "open_interest_delta_15m": numeric(row.get("decision_engine_v2_open_interest_delta_15m")),
            "open_interest_delta_1h": numeric(row.get("decision_engine_v2_open_interest_delta_1h")),
            "open_interest_delta_4h": numeric(row.get("decision_engine_v2_open_interest_delta_4h")),
            "oi_15m_status": label(row.get("decision_engine_v2_oi_15m_status")),
            "oi_1h_status": label(row.get("decision_engine_v2_oi_1h_status")),
            "oi_4h_status": label(row.get("decision_engine_v2_oi_4h_status")),
            "funding_rate_percent": numeric(row.get("decision_engine_v2_funding_rate_percent")),
            "funding_direction": label(row.get("decision_engine_v2_funding_direction")),
            "funding_status": label(row.get("decision_engine_v2_funding_status")),
            "top_trader_positions_ratio": numeric(row.get("decision_engine_v2_top_trader_positions_ratio")),
            "top_trader_accounts_ratio": numeric(row.get("decision_engine_v2_top_trader_accounts_ratio")),
            "top_trader_ratio_agreement": label(row.get("decision_engine_v2_top_trader_ratio_agreement")),
            "top_trader_positions_status": label(row.get("decision_engine_v2_top_trader_positions_status")),
            "top_trader_accounts_status": label(row.get("decision_engine_v2_top_trader_accounts_status")),
            "crowding_risk": label(row.get("decision_engine_v2_crowding_risk")),
            "atr_15m": numeric(row.get("decision_engine_v2_atr_15m")),
            "atr_4h": numeric(row.get("decision_engine_v2_atr_4h")),
            "risk_reward_1": numeric(plan.get("risk_reward_1")),
            "risk_pct": numeric(plan.get("risk_pct")),
            "score": numeric(plan.get("score", plan.get("priority_score"))),
            "target_source": label(plan.get("target_source")),
            "target_quality_state": label(plan.get("target_quality_state")),
            "plan_flow_state": label(plan.get("flow_state")),
            "plan_daily_context": label(plan.get("daily_context")),
            "plan_daily_alignment": label(plan.get("daily_alignment")),
            "plan_snapshot": plan_snapshot,
            "breakout_context": source_fields(row, breakout_fields),
            "trend_context": source_fields(row, trend_fields),
            "intermediate_swing_context": source_fields(row, intermediate_fields),
        }
        return context

    recovery_counts = {
        "restored": 0,
        "already_present": 0,
        "missing_case_time_or_setup": 0,
        "no_exact_row": 0,
        "duplicate_exact_rows": 0,
        "row_timestamp_mismatch": 0,
        "source_mismatch": 0,
        "plan_json_invalid": 0,
        "plan_source_or_side_mismatch": 0,
    }
    for case in cases:
        if not isinstance(case, dict):
            continue
        existing = case.get("candidate_context")
        if isinstance(existing, dict) and existing:
            recovery_counts["already_present"] += 1
            continue
        source = str(case.get("source") or "").strip().upper()
        if source in {"REVERSAL_EARLY", "REVERSAL_CONFIRMED"}:
            continue
        candidate_ms = _execution_timestamp_ms(case.get("candidate_time_ms"))
        setup_id = str(case.get("setup_id") or "").strip()
        if candidate_ms is None or not setup_id:
            recovery_counts["missing_case_time_or_setup"] += 1
            continue
        matches = rows_by_key.get((candidate_ms, setup_id), [])
        if not matches:
            recovery_counts["no_exact_row"] += 1
            continue
        if len(matches) != 1:
            recovery_counts["duplicate_exact_rows"] += 1
            continue
        row = matches[0]
        row_time_ms = _execution_timestamp_ms(row.get("time_utc"))
        if row_time_ms != candidate_ms or timestamp(row.get("close_time_ms")) != candidate_ms:
            recovery_counts["row_timestamp_mismatch"] += 1
            continue
        if str(row.get("entry_decision_source") or "").strip().upper() != source:
            recovery_counts["source_mismatch"] += 1
            continue
        try:
            plan = json.loads(row.get("entry_decision_selected_plan_json") or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            recovery_counts["plan_json_invalid"] += 1
            continue
        if not isinstance(plan, dict):
            recovery_counts["plan_json_invalid"] += 1
            continue
        plan_source = str(plan.get("source_code") or "").strip().upper()
        plan_side = str(plan.get("side") or "").strip().upper()
        if plan_source != source or (case.get("side") and plan_side != str(case.get("side")).strip().upper()):
            recovery_counts["plan_source_or_side_mismatch"] += 1
            continue
        case["candidate_context"] = make_context(case, row, plan)
        recovery_counts["restored"] += 1

    attempted = (
        recovery_counts["restored"]
        + recovery_counts["no_exact_row"]
        + recovery_counts["duplicate_exact_rows"]
        + recovery_counts["row_timestamp_mismatch"]
        + recovery_counts["source_mismatch"]
        + recovery_counts["plan_json_invalid"]
        + recovery_counts["plan_source_or_side_mismatch"]
        + recovery_counts["missing_case_time_or_setup"]
    )
    return {
        "version": "REPLAY_CSV_EXACT_CANDIDATE_CONTEXT_RECOVERY_1.0",
        "status": "READY" if recovery_counts["restored"] or recovery_counts["already_present"] else "NO_RECOVERABLE_CONTEXTS",
        "method": "UNIQUE_SETUP_ID_AND_EXACT_CANDIDATE_CLOSE_TIMESTAMP_JOIN",
        "csv_timeline_row_count": csv_row_count,
        "execution_case_count": len(cases),
        "recovery_counts": recovery_counts,
        "attempted_missing_context_count": attempted,
        "restored_context_count": recovery_counts["restored"],
        "all_restored_rows_match_source_setup_and_candidate_timestamp": True,
        "future_rows_used": False,
        "post_entry_or_outcome_fields_used": False,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "interpretation": (
            "Missing non-reversal candidate contexts were recovered only by a unique exact join on "
            "setup_id and candidate close timestamp to the already-saved Replay CSV timeline row. "
            "The row timestamp and selected-plan source/side are verified before copying fields. "
            "No later candle, entry outcome, Stop diagnosis, or post-entry field is used. "
            "This restores the saved report's candidate-time evidence; it does not rerun the Replay engine."
        ),
    }


def build_candidate_snapshot_coverage_audit(report: dict) -> dict:
    """Audit frozen candidate-time context availability across every execution module."""
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    cases = execution.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("Replay execution cases must be a list.")

    tp1_outcomes = {
        "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END",
        "TP1_THEN_STOP_BEFORE_TP2",
        "TP2_REACHED_AFTER_TP1",
    }
    feature_fields = (
        "reversal_event_age_15m_bars",
        "flow_alignment_state",
        "intraday_structure_alignment_state",
        "structure_1h",
        "structure_4h",
        "v2_daily_bias",
        "flow_spot_15m",
        "flow_futures_15m",
        "choch_confirmed",
        "choch_1h_confirmed",
        "score",
        "risk_reward_1",
        "risk_pct",
        "open_interest_delta_15m",
        "funding_rate_percent",
        "top_trader_positions_ratio",
        "top_trader_accounts_ratio",
    )
    totals = {
        "VALID_AS_OF": 0,
        "MISSING_CONTEXT": 0,
        "MISSING_TIME": 0,
        "AFTER_CANDIDATE": 0,
    }
    global_labels: dict[str, int] = {}
    by_source: dict[str, dict] = {}

    def label_case(case: dict) -> str:
        outcome = str(case.get("outcome") or "").strip().upper()
        diagnosis = case.get("entry_failure_diagnosis")
        diagnosis = diagnosis if isinstance(diagnosis, dict) else {}
        diagnosis_label = str(diagnosis.get("diagnosis") or "").strip().upper()
        if (
            outcome == "STOP_BEFORE_TP1"
            and diagnosis_label == "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE"
        ):
            return "LOW_PROGRESS_STOP"
        if outcome in tp1_outcomes:
            return "TP1_WINNER"
        if outcome == "STOP_BEFORE_TP1":
            return "OTHER_STOP"
        if outcome in {
            "ENTRY_AND_STOP_SAME_CANDLE_AMBIGUOUS",
            "ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL_WITHIN_HORIZON",
        }:
            return "UNRESOLVED_OR_AMBIGUOUS"
        return "OTHER_OR_UNKNOWN"

    def timestamp(value, fallback=None):
        parsed = _execution_timestamp_ms(value)
        if parsed is None and fallback is not None:
            parsed = _execution_timestamp_ms(fallback)
        return parsed

    for case in cases:
        if not isinstance(case, dict):
            continue
        source = str(case.get("source") or "UNKNOWN").strip().upper() or "UNKNOWN"
        outcome_label = label_case(case)
        global_labels[outcome_label] = global_labels.get(outcome_label, 0) + 1
        context = case.get("candidate_context")
        if not isinstance(context, dict) or not context:
            snapshot_status = "MISSING_CONTEXT"
            context = {}
        else:
            candidate_ms = timestamp(case.get("candidate_time_ms"), case.get("candidate_time_utc"))
            snapshot_ms = timestamp(context.get("snapshot_time_utc"))
            if candidate_ms is None or snapshot_ms is None:
                snapshot_status = "MISSING_TIME"
            elif snapshot_ms > candidate_ms:
                snapshot_status = "AFTER_CANDIDATE"
            else:
                snapshot_status = "VALID_AS_OF"
        totals[snapshot_status] += 1

        row = by_source.setdefault(source, {
            "case_count": 0,
            "outcome_label_counts": {},
            "snapshot_status_counts": {
                "VALID_AS_OF": 0,
                "MISSING_CONTEXT": 0,
                "MISSING_TIME": 0,
                "AFTER_CANDIDATE": 0,
            },
            "valid_snapshot_label_counts": {},
            "candidate_feature_nonempty_counts": {field: 0 for field in feature_fields},
        })
        row["case_count"] += 1
        row["outcome_label_counts"][outcome_label] = (
            row["outcome_label_counts"].get(outcome_label, 0) + 1
        )
        row["snapshot_status_counts"][snapshot_status] += 1
        if snapshot_status == "VALID_AS_OF":
            row["valid_snapshot_label_counts"][outcome_label] = (
                row["valid_snapshot_label_counts"].get(outcome_label, 0) + 1
            )
            for field in feature_fields:
                value = context.get(field)
                if value is not None and str(value).strip() != "":
                    row["candidate_feature_nonempty_counts"][field] += 1

    valid_count = totals["VALID_AS_OF"]
    missing_context_count = totals["MISSING_CONTEXT"]
    missing_time_count = totals["MISSING_TIME"]
    after_count = totals["AFTER_CANDIDATE"]
    gap_count = len(cases) - valid_count
    low_valid = sum(
        row["valid_snapshot_label_counts"].get("LOW_PROGRESS_STOP", 0)
        for row in by_source.values()
    )
    tp1_valid = sum(
        row["valid_snapshot_label_counts"].get("TP1_WINNER", 0)
        for row in by_source.values()
    )
    return {
        "version": "CANDIDATE_TIME_SNAPSHOT_COVERAGE_1.0",
        "status": "READY" if gap_count == 0 else "READY_WITH_COVERAGE_GAPS",
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "total_execution_case_count": len(cases),
        "snapshot_status_counts": totals,
        "missing_or_noncausal_snapshot_count": gap_count,
        "retrospective_outcome_label_counts": global_labels,
        "valid_snapshot_comparison_counts": {
            "low_progress_stop_count": low_valid,
            "tp1_winner_count": tp1_valid,
            "binary_comparison_case_count": low_valid + tp1_valid,
        },
        "by_source": by_source,
        "feature_fields_audited": list(feature_fields),
        "interpretation": (
            "Candidate-time feature comparisons are permitted only for cases with a non-empty "
            "candidate_context whose snapshot_time_utc is present and no later than candidate_time. "
            "Outcome labels identify retrospective cohorts only and are never predictors. "
            "Modules without frozen snapshots must not inherit filters learned from REVERSAL_EARLY. "
            "Capture complete candidate-time snapshots for each module, then rerun Historical Replay "
            "before evaluating cross-module filters or changing V2."
        ),
        "scope_note": (
            "Coverage is measured from persisted Decision Engine V2 execution cases. This renderer "
            "audit does not reconstruct missing historical snapshots, infer candidate-time fields "
            "from later candles, or rerun HistoricalReplayEngine."
        ),
    }



def build_candidate_time_feature_comparison_audit(report: dict) -> dict:
    """Compare frozen candidate-time features across retrospective outcome cohorts by module."""
    execution = ((report.get("summary") or {}).get("entry_decision_ohlc_execution_audit") or {})
    cases = execution.get("cases") or []
    tp1_outcomes = {
        "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END",
        "TP1_THEN_STOP_BEFORE_TP2",
        "TP2_REACHED_AFTER_TP1",
    }
    features_by_source = {
        "REVERSAL_EARLY": (
            "reversal_event_age_15m_bars", "intraday_structure_support_count",
            "intraday_structure_opposed_count", "flow_alignment_state",
            "flow_alignment_support_count", "flow_alignment_opposed_count",
            "structure_1h", "structure_4h", "v2_daily_bias",
            "choch_1h_evaluation_state", "score",
        ),
        "REVERSAL_CONFIRMED": (
            "reversal_event_age_15m_bars", "intraday_structure_support_count",
            "flow_alignment_state", "structure_1h", "structure_4h",
            "v2_daily_bias", "choch_1h_evaluation_state", "score",
        ),
        "BREAKOUT_EARLY": (
            "decision_engine_v2_entry_side", "v2_daily_bias", "v2_trend_regime",
            "structure_1h", "structure_4h", "flow_alignment_state",
            "flow_spot_15m", "flow_spot_1h", "flow_futures_15m",
            "flow_futures_1h", "crowding_risk", "top_trader_ratio_agreement",
        ),
        "BREAKOUT_RETEST": (
            "decision_engine_v2_entry_side", "v2_daily_bias", "v2_trend_regime",
            "structure_1h", "structure_4h", "flow_alignment_state",
        ),
        "TREND": (
            "decision_engine_v2_entry_side", "v2_daily_bias", "v2_trend_regime",
            "structure_1h", "structure_4h", "flow_alignment_state",
            "flow_spot_15m", "flow_spot_1h", "flow_futures_15m",
            "flow_futures_1h", "crowding_risk", "top_trader_ratio_agreement",
        ),
    }

    by_source = {}
    for case in cases:
        if not isinstance(case, dict):
            continue
        source = str(case.get("source") or "UNKNOWN").strip().upper() or "UNKNOWN"
        row = by_source.setdefault(source, {
            "execution_case_count": 0,
            "valid_snapshot_count": 0,
            "low_progress_stop_count": 0,
            "tp1_winner_count": 0,
            "excluded_other_outcome_count": 0,
            "_cohort_cases": [],
        })
        row["execution_case_count"] += 1
        context = case.get("candidate_context")
        if not isinstance(context, dict) or not context:
            row["excluded_other_outcome_count"] += 1
            continue
        candidate_ms = _execution_timestamp_ms(case.get("candidate_time_ms"))
        if candidate_ms is None:
            candidate_ms = _execution_timestamp_ms(case.get("candidate_time_utc"))
        snapshot_ms = _execution_timestamp_ms(context.get("snapshot_time_utc"))
        if candidate_ms is None or snapshot_ms is None or snapshot_ms > candidate_ms:
            row["excluded_other_outcome_count"] += 1
            continue
        row["valid_snapshot_count"] += 1
        outcome = str(case.get("outcome") or "").strip().upper()
        diagnosis = case.get("entry_failure_diagnosis")
        diagnosis = diagnosis if isinstance(diagnosis, dict) else {}
        diagnosis_label = str(diagnosis.get("diagnosis") or "").strip().upper()
        if outcome == "STOP_BEFORE_TP1" and diagnosis_label == "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE":
            label = "LOW_PROGRESS_STOP"
            row["low_progress_stop_count"] += 1
        elif outcome in tp1_outcomes:
            label = "TP1_WINNER"
            row["tp1_winner_count"] += 1
        else:
            row["excluded_other_outcome_count"] += 1
            continue
        row["_cohort_cases"].append((context, label))

    for source, row in by_source.items():
        fields = features_by_source.get(source, ())
        feature_rows = {}
        for field in fields:
            buckets = {}
            for context, label in row["_cohort_cases"]:
                value = context.get(field)
                if value is None or (isinstance(value, str) and not value.strip()):
                    value = "UNKNOWN"
                if isinstance(value, (dict, list)):
                    continue
                key = str(value)
                bucket = buckets.setdefault(key, {"low_progress_stop": 0, "tp1_winner": 0})
                bucket["low_progress_stop" if label == "LOW_PROGRESS_STOP" else "tp1_winner"] += 1
            comparisons = []
            for value, counts in buckets.items():
                stop_count = counts["low_progress_stop"]
                tp1_count = counts["tp1_winner"]
                if stop_count < 2 or tp1_count < 2:
                    continue
                total = stop_count + tp1_count
                comparisons.append({
                    "value": value,
                    "low_progress_stop_count": stop_count,
                    "tp1_winner_count": tp1_count,
                    "comparison_count": total,
                    "low_progress_stop_rate_pct": round(100 * stop_count / total, 1),
                })
            if comparisons:
                feature_rows[field] = comparisons
        row["feature_comparisons"] = feature_rows
        row["feature_fields_requested"] = list(fields)
        del row["_cohort_cases"]

    return {
        "version": "CANDIDATE_TIME_FEATURE_COHORT_COMPARISON_1.0",
        "method": "FROZEN_AS_OF_CANDIDATE_CONTEXT_BY_SOURCE_WITH_RETROSPECTIVE_LABELS",
        "status": "READY" if by_source else "NO_EXECUTION_CASES",
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "minimum_each_outcome_per_feature_value": 2,
        "outcome_label_policy": (
            "LOW_PROGRESS_STOP is STOP_BEFORE_TP1 with the persisted low-favorable-progress diagnosis; "
            "TP1_WINNER includes persisted TP1/TP2 reached outcomes. Other, ambiguous, unresolved, "
            "and noncausal snapshots are excluded from feature comparisons."
        ),
        "feature_policy": (
            "Only scalar fields from candidate_context snapshots at or before candidate_time are used. "
            "Outcome labels are cohort labels only and are never predictors. Comparisons are descriptive, "
            "module-specific, and not evidence of predictive performance or out-of-sample validity."
        ),
        "by_source": by_source,
    }




def build_candidate_time_feature_walk_forward_audit(report: dict) -> dict:
    """Evaluate simple module-specific feature gates using only outcomes known before each candidate."""
    execution = ((report.get("summary") or {}).get("entry_decision_ohlc_execution_audit") or {})
    cases = execution.get("cases") or []
    tp1_outcomes = {
        "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END",
        "TP1_THEN_STOP_BEFORE_TP2",
        "TP2_REACHED_AFTER_TP1",
    }
    features_by_source = {
        "REVERSAL_EARLY": (
            "reversal_event_age_15m_bars", "intraday_structure_support_count",
            "intraday_structure_opposed_count", "flow_alignment_state",
            "structure_1h", "structure_4h", "choch_1h_evaluation_state",
        ),
        "REVERSAL_CONFIRMED": (
            "reversal_event_age_15m_bars", "intraday_structure_support_count",
            "flow_alignment_state", "structure_1h", "structure_4h",
            "choch_1h_evaluation_state",
        ),
        "BREAKOUT_EARLY": (
            "decision_engine_v2_entry_side", "v2_daily_bias", "v2_trend_regime",
            "structure_1h", "structure_4h", "flow_alignment_state",
            "flow_spot_15m", "flow_spot_1h", "flow_futures_15m",
            "flow_futures_1h",
        ),
        "BREAKOUT_RETEST": (
            "decision_engine_v2_entry_side", "v2_daily_bias", "v2_trend_regime",
            "structure_1h", "structure_4h", "flow_alignment_state",
        ),
        "TREND": (
            "decision_engine_v2_entry_side", "v2_daily_bias", "v2_trend_regime",
            "structure_1h", "structure_4h", "flow_alignment_state",
            "flow_spot_15m", "flow_spot_1h", "flow_futures_15m",
            "flow_futures_1h",
        ),
    }
    minimum_history_total = 8
    minimum_history_per_outcome = 3
    high_risk_stop_rate = 0.70

    def candidate_timestamp(case):
        value = _execution_timestamp_ms(case.get("candidate_time_ms"))
        return value if value is not None else _execution_timestamp_ms(case.get("candidate_time_utc"))

    def outcome_label(case):
        outcome = str(case.get("outcome") or "").strip().upper()
        diagnosis = case.get("entry_failure_diagnosis")
        diagnosis = diagnosis if isinstance(diagnosis, dict) else {}
        diagnosis_label = str(diagnosis.get("diagnosis") or "").strip().upper()
        if (
            outcome == "STOP_BEFORE_TP1"
            and diagnosis_label == "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE"
        ):
            return "LOW_PROGRESS_STOP"
        if outcome in tp1_outcomes:
            return "TP1_WINNER"
        return None

    def outcome_event_timestamp(case, label):
        first_event = str(case.get("price_path_first_event") or "").strip().upper()
        first_event_ms = _execution_timestamp_ms(case.get("price_path_first_event_time_ms"))
        outcome_ms = _execution_timestamp_ms(case.get("outcome_time_utc"))
        diagnosis = case.get("entry_failure_diagnosis")
        diagnosis = diagnosis if isinstance(diagnosis, dict) else {}
        stop_ms = _execution_timestamp_ms(diagnosis.get("stop_time_ms"))
        if label == "LOW_PROGRESS_STOP":
            if first_event == "STOP":
                return first_event_ms or stop_ms or outcome_ms
            return stop_ms or first_event_ms or outcome_ms
        if label == "TP1_WINNER":
            if first_event == "TP1":
                return first_event_ms or outcome_ms
            return outcome_ms or first_event_ms
        return None

    def feature_value(context, field):
        value = context.get(field)
        if value is None or isinstance(value, (dict, list)):
            return None
        if isinstance(value, str):
            value = value.strip()
            if not value or value.upper() in {"UNKNOWN", "UNAVAILABLE", "NONE", "NULL", "N/A"}:
                return None
        return str(value)

    grouped = {}
    for case in cases:
        if not isinstance(case, dict):
            continue
        source = str(case.get("source") or "UNKNOWN").strip().upper() or "UNKNOWN"
        context = case.get("candidate_context")
        if not isinstance(context, dict) or not context:
            grouped.setdefault(source, {"execution_case_count": 0, "valid_cases": []})["execution_case_count"] += 1
            continue
        candidate_ms = candidate_timestamp(case)
        snapshot_ms = _execution_timestamp_ms(context.get("snapshot_time_utc"))
        grouped.setdefault(source, {"execution_case_count": 0, "valid_cases": []})["execution_case_count"] += 1
        if candidate_ms is None or snapshot_ms is None or snapshot_ms > candidate_ms:
            continue
        label = outcome_label(case)
        grouped[source]["valid_cases"].append({
            "case": case,
            "context": context,
            "candidate_time_ms": candidate_ms,
            "outcome_time_ms": outcome_event_timestamp(case, label) if label else None,
            "label": label,
        })

    by_source = {}
    for source, bucket in grouped.items():
        source_features = features_by_source.get(source, ())
        valid_cases = sorted(
            bucket["valid_cases"],
            key=lambda row: (row["candidate_time_ms"], str(row["case"].get("setup_id") or "")),
        )
        labelled_cases = [row for row in valid_cases if row["label"]]
        low_total = sum(row["label"] == "LOW_PROGRESS_STOP" for row in labelled_cases)
        tp1_total = sum(row["label"] == "TP1_WINNER" for row in labelled_cases)
        feature_results = {}

        for field in source_features:
            eligible = [
                row for row in labelled_cases
                if feature_value(row["context"], field) is not None
            ]
            flagged_stop = 0
            flagged_tp1 = 0
            training_ready_decisions = 0
            no_training_decisions = 0
            future_outcome_exclusions = set()
            flagged_values = {}

            for current in eligible:
                current_time = current["candidate_time_ms"]
                current_value = feature_value(current["context"], field)
                history = []
                for prior in valid_cases:
                    if prior["candidate_time_ms"] >= current_time:
                        continue
                    if not prior["label"]:
                        continue
                    prior_value = feature_value(prior["context"], field)
                    if prior_value != current_value:
                        continue
                    if prior["outcome_time_ms"] is None:
                        continue
                    if prior["outcome_time_ms"] >= current_time:
                        future_outcome_exclusions.add(
                            str(prior["case"].get("setup_id") or prior["candidate_time_ms"])
                        )
                        continue
                    history.append(prior)

                history_stops = sum(row["label"] == "LOW_PROGRESS_STOP" for row in history)
                history_tp1 = sum(row["label"] == "TP1_WINNER" for row in history)
                history_total = history_stops + history_tp1
                if (
                    history_total < minimum_history_total
                    or history_stops < minimum_history_per_outcome
                    or history_tp1 < minimum_history_per_outcome
                ):
                    no_training_decisions += 1
                    continue

                training_ready_decisions += 1
                stop_rate = history_stops / history_total
                if stop_rate < high_risk_stop_rate:
                    continue

                if current["label"] == "LOW_PROGRESS_STOP":
                    flagged_stop += 1
                else:
                    flagged_tp1 += 1
                value_row = flagged_values.setdefault(current_value, {
                    "oos_flagged_count": 0,
                    "oos_low_progress_stop_count": 0,
                    "oos_tp1_winner_count": 0,
                    "historical_stop_count_at_first_flag": history_stops,
                    "historical_tp1_count_at_first_flag": history_tp1,
                    "historical_stop_rate_pct_at_first_flag": round(100 * stop_rate, 1),
                })
                value_row["oos_flagged_count"] += 1
                if current["label"] == "LOW_PROGRESS_STOP":
                    value_row["oos_low_progress_stop_count"] += 1
                else:
                    value_row["oos_tp1_winner_count"] += 1

            oos_count = len(eligible)
            feature_results[field] = {
                "oos_labelled_candidate_count": oos_count,
                "oos_low_progress_stop_count": sum(
                    row["label"] == "LOW_PROGRESS_STOP" for row in eligible
                ),
                "oos_tp1_winner_count": sum(
                    row["label"] == "TP1_WINNER" for row in eligible
                ),
                "training_ready_decision_count": training_ready_decisions,
                "insufficient_prior_history_decision_count": no_training_decisions,
                "high_risk_gate_flagged_count": flagged_stop + flagged_tp1,
                "low_progress_stop_avoided_count": flagged_stop,
                "tp1_winner_missed_count": flagged_tp1,
                "low_progress_stop_avoidance_pct": (
                    round(100 * flagged_stop / sum(row["label"] == "LOW_PROGRESS_STOP" for row in eligible), 1)
                    if any(row["label"] == "LOW_PROGRESS_STOP" for row in eligible) else None
                ),
                "tp1_winner_retention_pct": (
                    round(100 * (1 - flagged_tp1 / sum(row["label"] == "TP1_WINNER" for row in eligible)), 1)
                    if any(row["label"] == "TP1_WINNER" for row in eligible) else None
                ),
                "future_outcome_candidate_exclusion_count": len(future_outcome_exclusions),
                "flagged_values": flagged_values,
            }

        by_source[source] = {
            "execution_case_count": bucket["execution_case_count"],
            "valid_as_of_candidate_snapshot_count": len(valid_cases),
            "low_progress_stop_count": low_total,
            "tp1_winner_count": tp1_total,
            "feature_walk_forward": feature_results,
        }

    return {
        "version": "CANDIDATE_TIME_FEATURE_WALK_FORWARD_1.0",
        "method": "MODULE_SPECIFIC_EXPANDING_HISTORY_OUTCOME_EVENT_TIME_STRICTLY_BEFORE_CANDIDATE",
        "status": "READY" if by_source else "NO_EXECUTION_CASES",
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "minimum_history_total": minimum_history_total,
        "minimum_history_per_outcome": minimum_history_per_outcome,
        "high_risk_stop_rate_threshold_pct": round(100 * high_risk_stop_rate, 1),
        "same_timestamp_policy": (
            "Candidates with the same candidate timestamp are evaluated against history strictly earlier "
            "than that timestamp; same-time peers never train one another."
        ),
        "outcome_availability_policy": (
            "A prior LOW_PROGRESS_STOP can train only after its STOP event timestamp; a prior TP1_WINNER "
            "can train only after its first TP1 event timestamp. Cases without a trustworthy event time "
            "are excluded from training but remain in their labelled out-of-sample denominator."
        ),
        "feature_policy": (
            "Each predeclared feature is evaluated independently within its own source module. A category "
            "is flagged only when prior completed observations for that same value meet the minimum sample "
            "and the historical low-progress Stop rate is at least the configured threshold. Feature values "
            "are read only from candidate_context snapshots no later than candidate_time. This is diagnostic, "
            "not a promoted trading filter or a verified-fill backtest."
        ),
        "by_source": by_source,
    }



def _sum_nonnegative_counts(value) -> int | None:
    if not isinstance(value, dict):
        return None
    counts = list(value.values())
    if any(
        not isinstance(count, int) or isinstance(count, bool) or count < 0
        for count in counts
    ):
        return None
    return sum(counts)


def build_replay_accounting_audit(report: dict) -> dict:
    """Reconcile report aggregates without rerunning the Replay Engine or changing Entry logic."""
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    cohorts = execution.get("cohort_breakdowns") or {}
    reversal_quality = execution.get("reversal_early_quality_diagnostic") or {}
    reversal_counts = reversal_quality.get("cohort_counts") or {}
    bars = summary.get("replay_bars_15m")
    try:
        bars = int(bars)
        if bars < 0:
            bars = None
    except (TypeError, ValueError, OverflowError):
        bars = None

    checks: dict[str, str] = {}
    observed: dict[str, object] = {}
    failed_checks: list[str] = []
    missing_checks: list[str] = []

    def reconcile(name: str, actual, expected) -> None:
        if actual is None or expected is None:
            checks[name] = "MISSING"
            missing_checks.append(name)
        elif actual == expected:
            checks[name] = "PASS"
        else:
            checks[name] = "FAIL"
            failed_checks.append(name)
        observed[name] = {"actual": actual, "expected": expected}

    def require_condition(name: str, available: bool, passed: bool | None) -> None:
        if not available or passed is None:
            checks[name] = "MISSING"
            missing_checks.append(name)
        elif passed:
            checks[name] = "PASS"
        else:
            checks[name] = "FAIL"
            failed_checks.append(name)
        observed[name] = {"passed": passed if available else None}

    events = report.get("events")
    event_count = len(events) if isinstance(events, list) else None
    reconcile("event_count_matches_event_array", summary.get("event_count"), event_count)

    state_fields = (
        "decision_engine_v2_state_counts",
        "decision_engine_v2_entry_state_counts",
        "decision_engine_v2_reversal_long_state_counts",
        "decision_engine_v2_reversal_short_state_counts",
        "decision_engine_v2_breakout_state_counts",
        "decision_engine_v2_trend_state_counts",
    )
    for field in state_fields:
        reconcile(field + "_sum_matches_replay_bars", _sum_nonnegative_counts(summary.get(field)), bars)

    candidate_bars = summary.get("entry_decision_structural_candidate_bars")
    selected_sides = _sum_nonnegative_counts(summary.get("entry_decision_selected_side_counts"))
    selected_sources = _sum_nonnegative_counts(summary.get("entry_decision_selected_source_counts"))
    reconcile("selected_side_counts_match_structural_candidate_bars", selected_sides, candidate_bars)
    reconcile("selected_source_counts_match_structural_candidate_bars", selected_sources, candidate_bars)
    reconcile(
        "decision_engine_candidate_bars_match_structural_candidate_bars",
        summary.get("decision_engine_v2_candidate_bars"),
        candidate_bars,
    )

    candidate_setups = execution.get("candidate_setups")
    valid_plans = execution.get("valid_plan_count")
    invalid_plans = execution.get("invalid_plan_count")
    by_source = cohorts.get("by_source") if isinstance(cohorts, dict) else None
    by_source_total = (
        sum(v.get("case_count", 0) for v in by_source.values()
            if isinstance(v, dict) and isinstance(v.get("case_count"), int)
            and not isinstance(v.get("case_count"), bool) and v.get("case_count") >= 0)
        if isinstance(by_source, dict)
        and all(isinstance(v, dict) and isinstance(v.get("case_count"), int)
                and not isinstance(v.get("case_count"), bool) and v.get("case_count") >= 0
                for v in by_source.values())
        else None
    )
    reconcile("execution_source_cohorts_match_candidate_setups", by_source_total, candidate_setups)
    reconcile(
        "execution_valid_and_invalid_plans_match_candidate_setups",
        (valid_plans + invalid_plans)
        if isinstance(valid_plans, int) and not isinstance(valid_plans, bool)
        and isinstance(invalid_plans, int) and not isinstance(invalid_plans, bool)
        and valid_plans >= 0 and invalid_plans >= 0 else None,
        candidate_setups,
    )
    reconcile("execution_outcomes_match_candidate_setups", _sum_nonnegative_counts(execution.get("outcome_counts")), candidate_setups)

    touched = execution.get("estimated_entry_zone_touched_count")
    require_condition(
        "estimated_entry_touches_do_not_exceed_valid_plans",
        isinstance(touched, int) and not isinstance(touched, bool)
        and isinstance(valid_plans, int) and not isinstance(valid_plans, bool),
        touched <= valid_plans if isinstance(touched, int) and not isinstance(touched, bool)
        and isinstance(valid_plans, int) and not isinstance(valid_plans, bool) else None,
    )
    verified_fills = execution.get("verified_fill_count")
    require_condition(
        "verified_fills_do_not_exceed_estimated_touches",
        isinstance(verified_fills, int) and not isinstance(verified_fills, bool)
        and isinstance(touched, int) and not isinstance(touched, bool),
        verified_fills <= touched if isinstance(verified_fills, int) and not isinstance(verified_fills, bool)
        and isinstance(touched, int) and not isinstance(touched, bool) else None,
    )

    early_total = reversal_counts.get("reversal_early_total")
    early_parts = (
        reversal_counts.get("stop_before_tp1"),
        reversal_counts.get("tp1_reached"),
        reversal_counts.get("unresolved_or_ambiguous_excluded"),
    )
    early_parts_sum = (
        sum(early_parts)
        if all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in early_parts)
        else None
    )
    reconcile("reversal_early_outcome_cohorts_match_total", early_parts_sum, early_total)
    resolved = (
        reversal_counts.get("resolved_directional_denominator")
    )
    resolved_parts = (
        reversal_counts.get("stop_before_tp1"),
        reversal_counts.get("tp1_reached"),
    )
    resolved_sum = (
        sum(resolved_parts)
        if all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in resolved_parts)
        else None
    )
    reconcile("reversal_early_resolved_denominator_reconciles", resolved_sum, resolved)

    status = "FAIL" if failed_checks else "INCOMPLETE" if missing_checks else "PASS"
    return {
        "version": REPLAY_ACCOUNTING_SCHEMA,
        "status": status,
        "diagnostic_only": True,
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "check_count": len(checks),
        "passed_check_count": sum(value == "PASS" for value in checks.values()),
        "failed_check_count": len(failed_checks),
        "missing_check_count": len(missing_checks),
        "checks": checks,
        "observed": observed,
        "failed_checks": failed_checks,
        "missing_checks": missing_checks,
        "execution_semantics": {
            "model": execution.get("model"),
            "verified_fill_count": verified_fills,
        },
        "scope_note": (
            "Counts-only reconciliation across persisted Replay summary, event array, Decision Engine V2 "
            "state counts, selected candidate totals, execution cohorts and Reversal Early outcomes. "
            "A PASS confirms arithmetic consistency only; it does not prove source completeness, no-lookahead, "
            "signal quality, independent samples, verified fills or profitable performance. "
            "This audit does not rerun HistoricalReplayEngine or alter Entry/SL/TP authority."
        ),
    }


def build_replay_accounting_panel(audit: dict) -> str:
    observed = audit.get("observed") or {}

    def actual(name):
        value = observed.get(name)
        return value.get("actual") if isinstance(value, dict) else "UNKNOWN"

    bars_check = actual("decision_engine_v2_state_counts_sum_matches_replay_bars")
    event_check = actual("event_count_matches_event_array")
    side_check = actual("selected_side_counts_match_structural_candidate_bars")
    source_check = actual("selected_source_counts_match_structural_candidate_bars")
    execution_check = actual("execution_source_cohorts_match_candidate_setups")
    outcomes_check = actual("execution_outcomes_match_candidate_setups")
    verified_fills = (audit.get("execution_semantics") or {}).get("verified_fill_count", "UNKNOWN")
    lines = [
        REPLAY_ACCOUNTING_PANEL_START,
        '<p id="replayAccountingAuditSummary">Status: '
        + escape(str(audit.get("status") or "UNAVAILABLE"))
        + " · Checks: " + escape(str(audit.get("passed_check_count", 0))) + "/"
        + escape(str(audit.get("check_count", 0))) + " passed · Failed: "
        + escape(str(audit.get("failed_check_count", 0))) + " · Missing: "
        + escape(str(audit.get("missing_check_count", 0))) + "</p>",
        "<p>Replay-bar state reconciliation: " + escape(str(bars_check))
        + " · Event count: " + escape(str(event_check))
        + " · Selected side/source: " + escape(str(side_check))
        + " / " + escape(str(source_check)) + "</p>",
        "<p>Execution candidate cases: " + escape(str(execution_check))
        + " · Outcome cases: " + escape(str(outcomes_check))
        + " · Verified fills recorded: " + escape(str(verified_fills)) + "</p>",
        "<p>" + escape(str(audit.get("scope_note") or "")) + "</p>",
        REPLAY_ACCOUNTING_PANEL_END,
    ]
    return "".join(lines)

def _embed_chart_data(
    html: str, audit: dict, candle_scope_audit: dict, collector_audit: dict,
    manifest_audit: dict | None = None, source_fingerprint_audit: dict | None = None,
    replay_accounting_audit: dict | None = None,
    reversal_quality_gate_audit: dict | None = None,
    tp1_continuation_audit: dict | None = None,
) -> str:
    marker = "const D="
    start = html.find(marker)
    if start < 0:
        raise ValueError("Replay HTML chart data initializer was not found.")
    start += len(marker)
    end = html.find(EFD_INIT_MARKER, start)
    if end < 0:
        raise ValueError("Replay HTML EFD initializer boundary was not found.")
    chart_data = json.loads(html[start:end])
    chart_data["stop_recovery_structure_wick_audit"] = audit
    chart_data["chart_candle_scope_audit"] = candle_scope_audit
    chart_data["collector_freshness_audit"] = collector_audit
    chart_data["database_manifest_freshness_audit"] = manifest_audit or {}
    chart_data["replay_source_fingerprint_audit"] = source_fingerprint_audit or {}
    chart_data["replay_accounting_audit"] = replay_accounting_audit or {}
    chart_data["reversal_quality_gate_shadow_audit"] = reversal_quality_gate_audit or {}
    encoded = json.dumps(chart_data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return html[:start] + encoded + html[end:]


def _ensure_chart_marker_labels(html: str) -> str:
    """Show compact TP labels on the overview and make hit markers easier to see."""
    legacy = 'if(x.kind==="major"||x.kind==="entry"||x.kind==="stop"||x.kind==="reclaim"||x.kind==="tp1_hit"){'
    current = 'if(x.kind==="major"||x.kind==="stop"||x.kind==="reclaim"||x.kind==="tp1_hit"){'
    updated = 'if(x.show_label!==false&&(x.kind==="major"||x.kind==="stop"||x.kind==="reclaim"||x.kind==="tp1_hit"||x.kind==="tp1_reached"||x.kind==="tp2_reached")){'
    if legacy in html:
        html = html.replace(legacy, updated, 1)
    elif current in html:
        html = html.replace(current, updated, 1)
    elif updated not in html:
        raise ValueError("Replay chart marker-label template is missing.")

    old_radius = 'ctx.arc(px,py,x.kind==="major"?6:(x.kind==="system"?3:4),0,Math.PI*2);'
    new_radius = 'ctx.arc(px,py,x.kind==="major"?6:(x.kind==="system"?3:(x.kind==="tp1_reached"?5:(x.kind==="tp2_reached"?6:4))),0,Math.PI*2);'
    if old_radius in html:
        html = html.replace(old_radius, new_radius, 1)
    # Compatibility fixtures may contain only the marker-label condition.
    # Full Replay chart HTML contains this canvas draw expression and receives
    # the larger TP1/TP2 markers; older minimal templates remain supported.

    old_label = 'ctx.fillText((x.label||"").slice(0,32),px+5,Math.max(T+12,py-8));'
    new_label = 'ctx.fillText((x.chart_label||x.label||"").slice(0,12),px+5,Math.max(T+12,py-8));'
    if old_label in html:
        html = html.replace(old_label, new_label, 1)

    ambiguity_note = '<span>TP2* = TP1 and TP2 touched in the same 1M candle; intrabar order unknown</span>'
    if ambiguity_note not in html:
        tp_legend = '<span><i class="dot" style="background:#34d399"></i>TP1 reached (OHLC)</span><span><i class="dot" style="background:#fb923c"></i>TP2 reached (OHLC)</span>'
        if tp_legend in html:
            html = html.replace(tp_legend, tp_legend + ambiguity_note, 1)
    return html


def _ensure_static_chart_fallback(html: str) -> str:
    """Embed an SVG 4H chart behind the canvas as a no-JavaScript fallback."""
    if 'id="chartFallback"' in html:
        return html

    marker = CHART_DATA_MARKER
    start = html.find(marker)
    if start < 0:
        raise ValueError("Replay HTML chart data initializer was not found for SVG fallback.")
    start += len(marker)
    end = html.find(EFD_INIT_MARKER, start)
    if end < 0:
        raise ValueError("Replay HTML EFD initializer boundary was not found for SVG fallback.")
    chart_data = json.loads(html[start:end])

    candles = []
    for row in chart_data.get("candles_4h") or []:
        if not isinstance(row, dict):
            continue
        try:
            t = float(row.get("time_ms"))
            o = float(row.get("open"))
            h = float(row.get("high"))
            l = float(row.get("low"))
            c = float(row.get("close"))
        except (TypeError, ValueError):
            continue
        if all(math.isfinite(v) for v in (t, o, h, l, c)) and h >= l:
            candles.append({"time_ms": t, "open": o, "high": h, "low": l, "close": c})
    candles.sort(key=lambda x: x["time_ms"])

    width, height = 1600.0, 680.0
    left, right, top, bottom = 92.0, 28.0, 38.0, 58.0
    plot_w, plot_h = width - left - right, height - top - bottom
    svg = [
        '<svg id="chartFallback" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 680" preserveAspectRatio="none" role="img" aria-label="Static BTCUSDT 4H Replay chart with TP1 and TP2 markers">',
        '<rect x="0" y="0" width="1600" height="680" fill="#0b1728"/>',
    ]

    if candles:
        low = min(x["low"] for x in candles)
        high = max(x["high"] for x in candles)
        pad = max((high - low) * 0.06, high * 0.0005)
        min_price, max_price = low - pad, high + pad
        first, last = candles[0]["time_ms"], candles[-1]["time_ms"]
        span = max(1.0, last - first)

        def xp(t):
            return left + (float(t) - first) / span * plot_w

        def yp(p):
            return top + (max_price - float(p)) / (max_price - min_price) * plot_h

        for i in range(6):
            y = top + plot_h * i / 5
            price = max_price - (max_price - min_price) * i / 5
            svg.append(
                f'<line x1="{left:.2f}" y1="{y:.2f}" x2="{left + plot_w:.2f}" y2="{y:.2f}" stroke="#25364d" stroke-width="1"/>'
            )
            svg.append(
                f'<text x="8" y="{y + 4:.2f}" fill="#9fb0c5" font-family="Segoe UI,Arial,sans-serif" font-size="12">{price:.1f}</text>'
            )

        step = plot_w / max(1, len(candles))
        body_w = max(2.0, min(16.0, step * 0.68))
        for row in candles:
            x = xp(row["time_ms"])
            y_high, y_low = yp(row["high"]), yp(row["low"])
            y_open, y_close = yp(row["open"]), yp(row["close"])
            color = "#22c55e" if row["close"] >= row["open"] else "#ef4444"
            rect_y = min(y_open, y_close)
            rect_h = max(1.0, abs(y_open - y_close))
            svg.append(
                f'<line x1="{x:.2f}" y1="{y_high:.2f}" x2="{x:.2f}" y2="{y_low:.2f}" stroke="{color}" stroke-width="1.3"/>'
            )
            svg.append(
                f'<rect x="{x - body_w / 2:.2f}" y="{rect_y:.2f}" width="{body_w:.2f}" height="{rect_h:.2f}" fill="{color}"/>'
            )

        for i in range(6):
            t = first + span * i / 5
            try:
                stamp = datetime.fromtimestamp(t / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
            except (OverflowError, OSError, ValueError):
                stamp = ""
            svg.append(
                f'<text x="{left + plot_w * i / 5 - 34:.2f}" y="{top + plot_h + 26:.2f}" fill="#9fb0c5" font-family="Segoe UI,Arial,sans-serif" font-size="11">{escape(stamp)}</text>'
            )

        marker_rows = []
        for row in chart_data.get("swings") or []:
            if isinstance(row, dict):
                marker_rows.append({
                    "time_ms": row.get("time_ms"),
                    "price": row.get("price"),
                    "label": str(row.get("role") or "") + " " + str(row.get("type") or ""),
                    "kind": "major" if row.get("layer") == "MAJOR" else "intermediate",
                })
        marker_rows.extend(x for x in (chart_data.get("entry_markers") or []) if isinstance(x, dict))

        colors = {
            "major": "#eab308",
            "intermediate": "#a78bfa",
            "candidate": "#38bdf8",
            "stop": "#fb7185",
            "reclaim": "#facc15",
            "tp1_hit": "#34d399",
            "tp1_reached": "#34d399",
            "tp2_reached": "#fb923c",
        }
        label_kinds = {"major", "stop", "reclaim", "tp1_hit", "tp1_reached", "tp2_reached"}
        for row in marker_rows:
            kind = str(row.get("kind") or "")
            if kind in {"entry", "system"}:
                continue
            try:
                t = float(row.get("time_ms"))
                price = float(row.get("price"))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(t) or not math.isfinite(price) or t < first or t > last:
                continue
            x, y = xp(t), yp(price)
            radius = 6 if kind in {"major", "tp2_reached"} else (5 if kind == "tp1_reached" else (3 if kind == "system" else 4))
            color = colors.get(kind, "#94a3b8")
            svg.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{radius}" fill="{color}"/>')
            if kind in label_kinds:
                label = str(row.get("chart_label") or row.get("label") or kind)[:12]
                svg.append(
                    f'<text x="{x + 6:.2f}" y="{max(top + 12, y - 8):.2f}" fill="{color}" stroke="#0b1728" stroke-width="2.5" paint-order="stroke" font-family="Segoe UI,Arial,sans-serif" font-size="11">{escape(label)}</text>'
                )
    else:
        svg.append(
            '<text x="60" y="80" fill="#e5edf7" font-family="Segoe UI,Arial,sans-serif" font-size="16">No 4H candles available in this Replay artifact.</text>'
        )

    svg.append("</svg>")
    svg_markup = "".join(svg)
    canvas = '<canvas id="chart" width="1600" height="680"></canvas>'
    if canvas not in html:
        raise ValueError("Replay chart canvas template is missing for SVG fallback.")
    stage = '<div id="chartStage">' + svg_markup + canvas + "</div>"
    html = html.replace(canvas, stage, 1)

    fallback_css = (
        "#chartStage{position:relative;width:100%;aspect-ratio:40/17;background:#0b1728;"
        "border:1px solid #283b55;border-radius:8px;overflow:hidden}"
        "#chartFallback{position:absolute;inset:0;width:100%;height:100%;display:block;z-index:0;pointer-events:none}"
        "#chartStage #chart{position:relative;z-index:1;display:block;width:100%;height:100%;"
        "background:transparent;border:0;border-radius:0}"
    )
    canvas_css = "canvas{width:100%;height:auto;background:#0b1728;border:1px solid #283b55;border-radius:8px}"
    if canvas_css in html:
        html = html.replace(canvas_css, canvas_css + fallback_css, 1)
    elif fallback_css not in html:
        style_end = html.find("</style>")
        if style_end < 0:
            raise ValueError("Replay chart stylesheet boundary is missing for SVG fallback.")
        html = html[:style_end] + fallback_css + html[style_end:]
    return html


def render_existing_html(
    source: str, html: str, profile: dict, interaction_audit: dict, candle_scope_audit: dict,
    collector_audit: dict | None = None,
    manifest_audit: dict | None = None,
    source_fingerprint_audit: dict | None = None,
    replay_accounting_audit: dict | None = None,
    reversal_quality_gate_audit: dict | None = None,
    tp1_continuation_audit: dict | None = None,
    entry_tp_signature_audit: dict | None = None,
) -> str:
    collector_audit = collector_audit or {
        "version": COLLECTOR_FRESHNESS_SCHEMA, "status": "UNAVAILABLE",
        "failed_dataset_count": 0, "failed_datasets": [], "failure_pattern_counts": {},
        "runtime": {}, "scope_note": "Collector audit was not supplied.",
    }
    # Copy the exact presentation panel and its renderer from the application source.
    interaction_panel = _extract_between(source, INTERACTION_PANEL_START, INTERACTION_PANEL_END)
    interaction_js = _extract_between(source, INTERACTION_JS_START, INTERACTION_JS_END)
    if INTERACTION_JS_START not in interaction_js:
        raise ValueError("Stop recovery interaction JavaScript is missing from current source.")

    if INTERACTION_PANEL_START in html:
        old_start = html.find(INTERACTION_PANEL_START)
        old_end = html.find(INTERACTION_PANEL_END, old_start)
        if old_end < 0:
            raise ValueError("Existing Stop recovery interaction panel has no end boundary.")
        html = html[:old_start] + interaction_panel + html[old_end:]
    else:
        if INTERACTION_PANEL_END not in html:
            raise ValueError("Stop-touch EFD panel boundary is missing from Replay HTML.")
        html = html.replace(INTERACTION_PANEL_END, interaction_panel + INTERACTION_PANEL_END, 1)

    scope_panel = _extract_between(source, CHART_SCOPE_PANEL_START, CHART_SCOPE_PANEL_END)
    scope15 = candle_scope_audit.get("html_15m_detail_windows") or {}
    timeline = candle_scope_audit.get("full_replay_timeline") or {}
    scope_summary = (
        "CHART_CANDLE_SCOPE_AUDIT_1.0 · Audit " + str(candle_scope_audit.get("status") or "UNAVAILABLE")
        + " · Full Replay CSV rows: " + str(timeline.get("csv_row_count", 0))
        + " · 15M candles inside selected detail windows: "
        + str(scope15.get("csv_timeline_candles_inside_detail_windows_count", 0))
        + " · Replay candles outside detail windows (intentionally not embedded): "
        + str(scope15.get("csv_timeline_candles_outside_detail_windows_count", 0))
        + " · Context candles outside CSV range: " + str(scope15.get("html_context_candles_not_in_full_csv_count", 0))
        + " · Missing candles inside detail windows: "
        + str(scope15.get("csv_candles_inside_detail_windows_missing_from_html_count", 0))
        + " · OHLC compared: " + str((candle_scope_audit.get("html_15m_ohlc_equivalence") or {}).get("compared_shared_candle_count", 0))
        + " · OHLC mismatched candles: " + str((candle_scope_audit.get("html_15m_ohlc_equivalence") or {}).get("ohlc_mismatched_candle_count", 0))
        + " · Invalid OHLC rows: " + str(timeline.get("invalid_ohlc_row_count", 0))
        + ". " + str(candle_scope_audit.get("scope_note") or "")
    )
    scope_panel = scope_panel.replace("__CHART_SCOPE_AUDIT__", scope_summary)
    if CHART_SCOPE_PANEL_START in html:
        old_start = html.find(CHART_SCOPE_PANEL_START)
        old_end = html.find(CHART_SCOPE_PANEL_END, old_start)
        if old_end < 0:
            raise ValueError("Existing Replay candle scope panel has no end boundary.")
        html = html[:old_start] + scope_panel + html[old_end:]
    else:
        if CHART_SCOPE_PANEL_END not in html:
            raise ValueError("Replay HTML toolbar boundary is missing.")
        html = html.replace(CHART_SCOPE_PANEL_END, scope_panel + CHART_SCOPE_PANEL_END, 1)

    collector_panel = build_collector_freshness_panel(collector_audit)
    if COLLECTOR_PANEL_START in html:
        panel_start = html.find(COLLECTOR_PANEL_START)
        panel_end = html.find(COLLECTOR_PANEL_END, panel_start)
        if panel_end < 0:
            raise ValueError("Existing collector health panel has no end boundary.")
        html = html[:panel_start] + collector_panel + html[panel_end + len(COLLECTOR_PANEL_END):]
    else:
        if CHART_SCOPE_PANEL_END not in html:
            raise ValueError("Replay toolbar boundary is missing for collector health panel.")
        html = html.replace(CHART_SCOPE_PANEL_END, collector_panel + CHART_SCOPE_PANEL_END, 1)

    manifest_panel = build_database_manifest_freshness_panel(manifest_audit or {
        "version": DATABASE_MANIFEST_FRESHNESS_SCHEMA,
        "status": "UNAVAILABLE",
        "scope_note": "Database manifest audit was not supplied.",
    })
    if DATABASE_MANIFEST_PANEL_START in html:
        panel_start = html.find(DATABASE_MANIFEST_PANEL_START)
        panel_end = html.find(DATABASE_MANIFEST_PANEL_END, panel_start)
        if panel_end < 0:
            raise ValueError("Existing database manifest freshness panel has no end boundary.")
        html = html[:panel_start] + manifest_panel + html[panel_end + len(DATABASE_MANIFEST_PANEL_END):]
    else:
        if CHART_SCOPE_PANEL_END not in html:
            raise ValueError("Replay toolbar boundary is missing for database manifest freshness panel.")
        html = html.replace(CHART_SCOPE_PANEL_END, manifest_panel + CHART_SCOPE_PANEL_END, 1)

    if INTERACTION_JS_START in html:
        js_start = html.find(INTERACTION_JS_START)
        js_end = html.find(INTERACTION_JS_END, js_start)
        if js_end < 0:
            raise ValueError("Existing Stop recovery interaction JavaScript is incomplete.")
        html = html[:js_start] + interaction_js + html[js_end:]
    else:
        if INTERACTION_JS_END not in html:
            raise ValueError("Replay HTML recovery cohort JavaScript boundary is missing.")
        html = html.replace(INTERACTION_JS_END, interaction_js + INTERACTION_JS_END, 1)

    accounting_audit = replay_accounting_audit or {
        "version": REPLAY_ACCOUNTING_SCHEMA,
        "status": "INCOMPLETE",
        "check_count": 0,
        "passed_check_count": 0,
        "failed_check_count": 0,
        "missing_check_count": 0,
        "checks": {},
        "observed": {},
        "scope_note": "Replay accounting audit was not supplied.",
    }

    html = _embed_chart_data(
        html, interaction_audit, candle_scope_audit, collector_audit, manifest_audit,
        source_fingerprint_audit, accounting_audit, reversal_quality_gate_audit,
    )

    source_fingerprint_panel = build_replay_source_fingerprint_panel(
        source_fingerprint_audit or {
            "version": SOURCE_FINGERPRINT_SCHEMA,
            "status": "UNAVAILABLE",
            "source_count": 0,
            "matched_source_count": 0,
            "consumed_source_mismatch_count": 0,
            "unused_source_mismatch_count": 0,
            "unknown_use_mismatch_count": 0,
            "sources": {},
            "scope_note": "Source fingerprint audit was not supplied.",
        }
    )
    if SOURCE_FINGERPRINT_PANEL_START in html:
        panel_start = html.find(SOURCE_FINGERPRINT_PANEL_START)
        panel_end = html.find(SOURCE_FINGERPRINT_PANEL_END, panel_start)
        if panel_end < 0:
            raise ValueError("Existing Replay source fingerprint panel has no end boundary.")
        html = html[:panel_start] + source_fingerprint_panel + html[panel_end + len(SOURCE_FINGERPRINT_PANEL_END):]
    else:
        if CHART_SCOPE_PANEL_END not in html:
            raise ValueError("Replay toolbar boundary is missing for source fingerprint panel.")
        html = html.replace(CHART_SCOPE_PANEL_END, source_fingerprint_panel + CHART_SCOPE_PANEL_END, 1)


    accounting_panel = build_replay_accounting_panel(accounting_audit)
    if REPLAY_ACCOUNTING_PANEL_START in html:
        panel_start = html.find(REPLAY_ACCOUNTING_PANEL_START)
        panel_end = html.find(REPLAY_ACCOUNTING_PANEL_END, panel_start)
        if panel_end < 0:
            raise ValueError("Existing Replay accounting audit panel has no end boundary.")
        html = html[:panel_start] + accounting_panel + html[panel_end + len(REPLAY_ACCOUNTING_PANEL_END):]
    else:
        if CHART_SCOPE_PANEL_START not in html:
            raise ValueError("Replay candle scope panel boundary is missing for accounting audit.")
        html = html.replace(CHART_SCOPE_PANEL_START, accounting_panel + CHART_SCOPE_PANEL_START, 1)


    gate_audit = reversal_quality_gate_audit or {
        "version": REVERSAL_QUALITY_GATE_SCHEMA,
        "case_count": 0,
        "gate_decisions": {"PASS": 0, "WAIT": 0, "NO_TRADE": 0},
        "decision_counts_by_side": {},
        "decision_counts_by_source": {},
        "scope_note": "Reversal Quality Gate audit was not supplied.",
    }
    gate_panel = build_reversal_quality_gate_panel(gate_audit)
    if REVERSAL_QUALITY_GATE_PANEL_START in html:
        gate_start = html.find(REVERSAL_QUALITY_GATE_PANEL_START)
        gate_end = html.find(REVERSAL_QUALITY_GATE_PANEL_END, gate_start)
        if gate_end < 0:
            raise ValueError("Existing Reversal Quality Gate panel has no end boundary.")
        html = html[:gate_start] + gate_panel + html[gate_end + len(REVERSAL_QUALITY_GATE_PANEL_END):]
    else:
        if EFD_PANEL_START not in html:
            raise ValueError("EFD panel boundary is missing for Reversal Quality Gate panel.")
        html = html.replace(EFD_PANEL_START, gate_panel + EFD_PANEL_START, 1)

    entry_tp_panel = build_entry_tp_outcome_signature_panel(entry_tp_signature_audit or {})
    if ENTRY_TP_SIGNATURE_PANEL_START in html:
        entry_panel_start = html.find(ENTRY_TP_SIGNATURE_PANEL_START)
        entry_panel_end = html.find(ENTRY_TP_SIGNATURE_PANEL_END, entry_panel_start)
        if entry_panel_end < 0:
            raise ValueError("Existing Entry TP outcome signature panel has no end boundary.")
        html = html[:entry_panel_start] + entry_tp_panel + html[entry_panel_end + len(ENTRY_TP_SIGNATURE_PANEL_END):]
    else:
        if EFD_PANEL_START not in html:
            raise ValueError("EFD panel boundary is missing for Entry TP signature panel.")
        html = html.replace(EFD_PANEL_START, entry_tp_panel + EFD_PANEL_START, 1)

    tp1_panel = build_tp1_continuation_panel(tp1_continuation_audit or {})
    if TP1_CONTINUATION_PANEL_START in html:
        panel_start = html.find(TP1_CONTINUATION_PANEL_START)
        panel_end = html.find(TP1_CONTINUATION_PANEL_END, panel_start)
        if panel_end < 0:
            raise ValueError("Existing TP1 continuation panel has no end boundary.")
        html = html[:panel_start] + tp1_panel + html[panel_end + len(TP1_CONTINUATION_PANEL_END):]
    else:
        if EFD_PANEL_START not in html:
            raise ValueError("EFD panel boundary is missing for TP1 continuation panel.")
        html = html.replace(EFD_PANEL_START, tp1_panel + EFD_PANEL_START, 1)

    # Keep the EFD 2.1 profile and renderer synchronized with the JSON.
    efd_panel = _extract_between(source, EFD_PANEL_START, EFD_PANEL_END)
    helpers = _extract_between(source, EFD_RENDER_MARKER, EVENT_COLORS_MARKER)
    if EFD_PANEL_START in html:
        old_start = html.find(EFD_PANEL_START)
        old_end = html.find(EFD_PANEL_END, old_start)
        if old_end < 0:
            raise ValueError("Existing EFD panel has no end boundary.")
        html = html[:old_start] + efd_panel + html[old_end:]
    else:
        if EFD_PANEL_END not in html:
            raise ValueError("Post-Entry path panel boundary is missing.")
        html = html.replace(EFD_PANEL_END, efd_panel + EFD_PANEL_END, 1)

    if "function efdNum(value" in html:
        helper_start = html.find("function efdNum(value")
        helper_end = html.find(EVENT_COLORS_MARKER, helper_start)
        if helper_end < 0:
            raise ValueError("Existing EFD JavaScript block is incomplete.")
        html = html[:helper_start] + helpers + html[helper_end:]
    else:
        summary_start = html.find('$("summary").textContent=')
        statement_end = html.find(";", summary_start)
        line_end = html.find("\n", statement_end)
        if summary_start < 0 or statement_end < 0 or line_end < 0:
            raise ValueError("Could not locate chart summary initializer for EFD renderer.")
        html = html[:line_end + 1] + helpers + html[line_end + 1:]

    encoded_profile = json.dumps(profile, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    if EFD_INIT_MARKER in html:
        start = html.find(EFD_INIT_MARKER)
        end = html.find(CHART_INIT_END_MARKER, start)
        if end < 0:
            raise ValueError("Replay HTML EFD profile initializer is malformed.")
        html = html[:start] + EFD_INIT_MARKER + encoded_profile + html[end:]
    else:
        if CHART_INIT_END_MARKER not in html:
            raise ValueError("Replay HTML chart initializer was not found.")
        html = html.replace(CHART_INIT_END_MARKER, EFD_INIT_MARKER + encoded_profile + CHART_INIT_END_MARKER, 1)

    required = (
        'id="chartCandleScopeSummary"',
        'id="collectorFreshnessPanel"',
        'id="collectorFreshnessSummary"',
        'id="databaseManifestFreshnessPanel"',
        'id="databaseManifestFreshnessSummary"',
        'id="replaySourceFingerprintAuditPanel"',
        'id="replaySourceFingerprintAuditSummary"',
        'id="replayAccountingAuditPanel"',
        'id="replayAccountingAuditSummary"',
        REPLAY_ACCOUNTING_SCHEMA,
        SOURCE_FINGERPRINT_SCHEMA,
        DATABASE_MANIFEST_FRESHNESS_SCHEMA,
        COLLECTOR_FRESHNESS_SCHEMA,
        CHART_SCOPE_PANEL_START,
        'id="stopRecoveryReclaimTable"',
        'id="stopRecoveryStructureWickTable"',
        'id="stopTouchSummary"',
        'id="stopTouchBucketTable"',
        'id="stopTouchBySource"',
        'id="stopTouchBySide"',
        INTERACTION_JS_START,
        "joint_1h_state_wick_side_reclaim",
        'id="stopRecoverySourceStructureSummary"',
        'id="stopRecoverySourceStructureTable"',
        'id="stopRecoverySideStructureSummary"',
        'id="stopRecoverySideStructureTable"',
        SOURCE_STRUCTURE_SCHEMA,
        EFD_SCHEMA,
        REVERSAL_QUALITY_GATE_SCHEMA,
        ENTRY_TP_SIGNATURE_SCHEMA,
        'id="entryTpOutcomeSignaturePanel"',
        'id="entryTpOutcomeSignatureSummary"',
        'id="reversalQualityGateSummary"',
        'id="candidateSnapshotCoverageSummary"',
    )
    for marker in required:
        if marker not in html:
            raise ValueError(f"Rendered Replay HTML is missing required marker: {marker}")
    if html.count('id="stopRecoveryStructureWickTable"') != 1:
        raise ValueError("Expected exactly one Stop recovery interaction table.")
    if html.count('id="stopTouchSummary"') != 1:
        raise ValueError("Expected exactly one EFD 2.1 summary panel.")
    # Keep the Replay chart readable: Estimated Entry markers and Entry price lines
    # remain in the underlying audit data but are hidden from the visual chart.
    old_markers = 'function visibleMarkers(markers){return (markers||[]).filter(x=>x.kind!=="system"||categoryEnabled(x.category));}'
    new_markers = 'function visibleMarkers(markers){return (markers||[]).filter(x=>x.kind!=="entry"&&(x.kind!=="system"||categoryEnabled(x.category)));}'
    if old_markers in html:
        html = html.replace(old_markers, new_markers, 1)
    old_lines = 'lines:selected.price_lines||[]'
    new_lines = 'lines:(selected.price_lines||[]).filter(x=>x.kind!=="entry")'
    if old_lines in html:
        html = html.replace(old_lines, new_lines, 1)
    entry_legend = '<span><i class="dot" style="background:#f97316"></i>Estimated Entry</span>'
    if entry_legend in html:
        html = html.replace(entry_legend, '', 1)
    candidate_legend = '<span><i class="dot" style="background:#38bdf8"></i>V2 Candidate</span>'
    tp_legend = '<span><i class="dot" style="background:#34d399"></i>TP1 reached (OHLC)</span><span><i class="dot" style="background:#fb923c"></i>TP2 reached (OHLC)</span>'
    if candidate_legend in html and 'TP1 reached (OHLC)' not in html:
        html = html.replace(candidate_legend, candidate_legend + tp_legend, 1)
    old_color = 'tp1_hit:"#34d399"}[x.kind]||"#94a3b8");'
    new_color = 'tp1_hit:"#34d399",tp1_reached:"#34d399",tp2_reached:"#fb923c"}[x.kind]||"#94a3b8");'
    if old_color in html:
        html = html.replace(old_color, new_color, 1)
    elif new_color not in html:
        raise ValueError("Replay chart marker-color template is missing.")
    html = _ensure_chart_marker_labels(html)
    html = _ensure_static_chart_fallback(html)
    return html



def _execution_timestamp_ms(value):
    """Parse an execution timestamp without guessing missing times."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            number = float(value)
            return int(number) if math.isfinite(number) else None
        except (TypeError, ValueError, OverflowError):
            return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000)
    except (TypeError, ValueError, OverflowError):
        return None


def _build_execution_outcome_markers(report: dict) -> tuple[list[dict], dict]:
    """Build precise TP markers from saved post-Entry closed-OHLC execution cases."""
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    cases = execution.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("Replay execution audit cases must be a list.")

    markers = []
    tp1_count = 0
    tp2_count = 0
    tp2_same_1m_candle_as_tp1_count = 0
    for case in cases:
        if not isinstance(case, dict):
            continue
        setup_id = str(case.get("setup_id") or "").strip()
        outcome = str(case.get("outcome") or "").strip().upper()
        first_event = str(case.get("price_path_first_event") or "").strip().upper()
        first_event_ms = _execution_timestamp_ms(case.get("price_path_first_event_time_ms"))
        entry_ms = _execution_timestamp_ms(case.get("entry_time_ms") or case.get("entry_time_utc"))

        def finite_price(field):
            try:
                value = float(case.get(field))
                return value if math.isfinite(value) and value > 0 else None
            except (TypeError, ValueError, OverflowError):
                return None

        if first_event == "TP1":
            target1 = finite_price("take_profit_1")
            if not setup_id or first_event_ms is None or target1 is None:
                raise ValueError(
                    "TP1 first-event record is missing setup ID, exact timestamp, or target price."
                )
            if entry_ms is not None and first_event_ms <= entry_ms:
                raise ValueError("TP1 marker is not strictly after the estimated Entry candle.")
            markers.append({
                "time_ms": first_event_ms,
                "price": target1,
                "label": "TP1 reached (estimated OHLC touch)",
                "chart_label": "TP1",
                "kind": "tp1_reached",
                "setup_id": setup_id,
                "show_label": True,
                "verified_fill": False,
            })
            tp1_count += 1

        if outcome == "TP2_REACHED_AFTER_TP1":
            target2 = finite_price("take_profit_2")
            outcome_ms = _execution_timestamp_ms(case.get("outcome_time_utc") or case.get("outcome_time_ms"))
            if not setup_id or first_event != "TP1" or first_event_ms is None or target2 is None:
                raise ValueError("TP2 outcome does not have a matching preceding TP1 record.")
            if outcome_ms is None:
                raise ValueError("TP2 outcome is missing its terminal OHLC timestamp.")
            if outcome_ms < first_event_ms:
                raise ValueError("TP2 timestamp cannot precede the recorded TP1 timestamp.")
            if entry_ms is not None and outcome_ms <= entry_ms:
                raise ValueError("TP2 marker is not strictly after the estimated Entry candle.")
            same_1m_candle = outcome_ms == first_event_ms
            if same_1m_candle:
                tp2_same_1m_candle_as_tp1_count += 1
            markers.append({
                "time_ms": outcome_ms,
                "price": target2,
                "label": (
                    "TP2 same 1M candle as TP1 · order unknown"
                    if same_1m_candle else "TP2 reached (estimated OHLC touch)"
                ),
                "chart_label": "TP2*" if same_1m_candle else "TP2",
                "kind": "tp2_reached",
                "setup_id": setup_id,
                "show_label": True,
                "sequence_ambiguous_same_1m_candle": same_1m_candle,
                "verified_fill": False,
            })
            tp2_count += 1

    markers.sort(key=lambda item: (item["time_ms"], item["setup_id"], item["kind"]))
    audit = {
        "version": "REPLAY_EXECUTION_OUTCOME_MARKERS_1.0",
        "status": "READY",
        "source": "PERSISTED_DECISION_ENGINE_V2_OHLC_EXECUTION_AUDIT_CASES",
        "model": "CLOSED_1M_OHLC_TOUCH_PROXY_NOT_VERIFIED_ORDER_FILL",
        "case_count": len(cases),
        "tp1_marker_count": tp1_count,
        "tp2_marker_count": tp2_count,
        "tp2_same_1m_candle_as_tp1_count": tp2_same_1m_candle_as_tp1_count,
        "total_marker_count": len(markers),
        "verified_fill_count": 0,
        "no_engine_rerun": True,
        "scope_note": (
            "TP1 uses price_path_first_event_time_ms only when the persisted first "
            "post-Entry event is TP1. TP2 uses outcome_time_utc only for "
            "TP2_REACHED_AFTER_TP1 cases. Markers are estimated OHLC touches, "
            "not exchange fills or realized PnL."
        ),
    }
    return markers, audit


def inject_execution_outcome_markers(html: str, report: dict) -> str:
    """Overlay TP1/TP2 markers on the 4H overview and matching detail panels."""
    marker = "const D="
    start = html.find(marker)
    if start < 0:
        raise ValueError("Replay HTML chart data initializer was not found.")
    start += len(marker)
    end = html.find(EFD_INIT_MARKER, start)
    if end < 0:
        raise ValueError("Replay HTML EFD initializer boundary was not found.")
    chart_data = json.loads(html[start:end])
    if not isinstance(chart_data, dict):
        raise ValueError("Replay HTML chart data must be an object.")

    outcome_markers, audit = _build_execution_outcome_markers(report)
    overview = chart_data.get("entry_markers")
    overview = overview if isinstance(overview, list) else []
    overview = [
        item for item in overview
        if not isinstance(item, dict)
        or item.get("kind") not in {"tp1_reached", "tp2_reached"}
    ]
    overview.extend(dict(item, show_label=True) for item in outcome_markers)
    chart_data["entry_markers"] = overview

    detail_counts = {"detail_15m": 0, "detail_1m": 0}
    for collection_name in ("detail_15m", "detail_1m"):
        panels = chart_data.get(collection_name)
        if not isinstance(panels, list):
            continue
        for panel in panels:
            if not isinstance(panel, dict):
                continue
            panel_markers = panel.get("markers")
            panel_markers = panel_markers if isinstance(panel_markers, list) else []
            panel_markers = [
                item for item in panel_markers
                if not isinstance(item, dict)
                or item.get("kind") not in {"tp1_reached", "tp2_reached"}
            ]
            lower = _execution_timestamp_ms(panel.get("event_start_ms"))
            upper = _execution_timestamp_ms(panel.get("event_end_ms"))
            if lower is None or upper is None:
                stamps = [
                    _execution_timestamp_ms(item.get("time_ms"))
                    for item in (panel.get("candles") or [])
                    if isinstance(item, dict)
                ]
                stamps = [value for value in stamps if value is not None]
                lower = min(stamps) if stamps else None
                upper = max(stamps) if stamps else None
            if lower is not None and upper is not None:
                for item in outcome_markers:
                    if lower <= item["time_ms"] <= upper:
                        detail_marker = dict(item, show_label=True)
                        panel_markers.append(detail_marker)
                        detail_counts[collection_name] += 1
            panel["markers"] = panel_markers

    audit["detail_panel_marker_counts"] = detail_counts
    chart_data["execution_outcome_marker_audit"] = audit
    encoded = json.dumps(chart_data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return html[:start] + encoded + html[end:]


def _self_test_execution_outcome_markers() -> None:
    """Deterministic test for TP1 timing, TP2 sequencing, and non-TP exclusion."""
    sample = {
        "summary": {
            "entry_decision_ohlc_execution_audit": {
                "cases": [
                    {
                        "setup_id": "TP2_CASE", "outcome": "TP2_REACHED_AFTER_TP1",
                        "entry_time_utc": "2026-01-01T00:00:00+00:00",
                        "price_path_first_event": "TP1", "price_path_first_event_time_ms": 1767225720000,
                        "outcome_time_utc": "2026-01-01T00:05:00+00:00",
                        "take_profit_1": 101, "take_profit_2": 102,
                    },
                    {
                        "setup_id": "SAME_1M_TP_CASE", "outcome": "TP2_REACHED_AFTER_TP1",
                        "entry_time_utc": "2026-01-01T00:00:00+00:00",
                        "price_path_first_event": "TP1", "price_path_first_event_time_ms": 1767225780000,
                        "outcome_time_utc": "2026-01-01T00:03:00+00:00",
                        "take_profit_1": 103, "take_profit_2": 104,
                    },
                    {
                        "setup_id": "TP1_ONLY_CASE", "outcome": "TP1_THEN_STOP_BEFORE_TP2",
                        "entry_time_utc": "2026-01-01T00:00:00+00:00",
                        "price_path_first_event": "TP1", "price_path_first_event_time_ms": 1767225840000,
                        "outcome_time_utc": "2026-01-01T00:10:00+00:00",
                        "take_profit_1": 105, "take_profit_2": 106,
                    },
                    {
                        "setup_id": "STOP_CASE", "outcome": "STOP_BEFORE_TP1",
                        "entry_time_utc": "2026-01-01T00:00:00+00:00",
                        "price_path_first_event": "STOP", "price_path_first_event_time_ms": 1767225900000,
                        "take_profit_1": 107, "take_profit_2": 108,
                    },
                    {
                        "setup_id": "AMBIGUOUS_CASE", "outcome": "ENTRY_AND_STOP_SAME_CANDLE_AMBIGUOUS",
                        "entry_time_utc": "2026-01-01T00:00:00+00:00",
                        "price_path_first_event": "NO_SL_TP1_TOUCH_IN_OBSERVED_PATH",
                        "take_profit_1": 109, "take_profit_2": 110,
                    },
                ]
            }
        }
    }
    markers, audit = _build_execution_outcome_markers(sample)
    assert audit["tp1_marker_count"] == 3, audit
    assert audit["tp2_marker_count"] == 2, audit
    assert audit["tp2_same_1m_candle_as_tp1_count"] == 1, audit
    assert all(item["verified_fill"] is False for item in markers)
    same_candle_tp2 = next(
        item for item in markers
        if item["kind"] == "tp2_reached" and item["sequence_ambiguous_same_1m_candle"]
    )
    assert "order unknown" in same_candle_tp2["label"]
    assert same_candle_tp2["chart_label"] == "TP2*"
    assert same_candle_tp2["show_label"] is True
    assert all(item["show_label"] is True for item in markers)
    tp2 = next(
        item for item in markers
        if item["kind"] == "tp2_reached" and item["setup_id"] == "TP2_CASE"
    )
    tp1 = next(
        item for item in markers
        if item["kind"] == "tp1_reached" and item["setup_id"] == "TP2_CASE"
    )
    assert tp2["time_ms"] > tp1["time_ms"]
    assert tp2["chart_label"] == "TP2"
    assert tp1["chart_label"] == "TP1"

def _self_test_chart_candle_scope_audit() -> None:
    """Validate row-level CSV/HTML OHLC matching and mismatch detection."""
    time_ms = 1795479299999
    html_chart = {
        "candles_15m": [{
            "time_ms": time_ms, "open": 100.0, "high": 105.0, "low": 98.0, "close": 103.0,
        }],
        "detail_15m": [{
            "candle_start_ms": time_ms, "candle_end_ms": time_ms,
        }],
    }
    html = CHART_DATA_MARKER + json.dumps(html_chart) + EFD_INIT_MARKER
    csv_header = "time_utc,replay_open,replay_high,replay_low,replay_close\n"
    csv_row = "2026-11-24T00:14:59.999+00:00,100,105,98,103\n"
    report = {"summary": {"replay_bars_15m": 1}}

    matching = build_chart_candle_scope_audit(report, html, csv_header + csv_row)
    equivalence = matching.get("html_15m_ohlc_equivalence") or {}
    assert matching["status"] == "PASS", matching
    assert equivalence.get("compared_shared_candle_count") == 1, equivalence
    assert equivalence.get("ohlc_mismatched_candle_count") == 0, equivalence

    mismatched = build_chart_candle_scope_audit(
        report, html, csv_header + "2026-11-24T00:14:59.999+00:00,100,106,98,103\n",
    )
    mismatch_equivalence = mismatched.get("html_15m_ohlc_equivalence") or {}
    assert mismatched["status"] == "DEGRADED", mismatched
    assert mismatch_equivalence.get("ohlc_mismatched_candle_count") == 1, mismatch_equivalence
    assert mismatch_equivalence.get("field_mismatch_counts", {}).get("high") == 1, mismatch_equivalence




def _sanitize_svg_xml_document(svg_text: str) -> tuple[str, dict]:
    """Remove misplaced XML declarations/BOMs and validate a standalone SVG document."""
    original = str(svg_text or "")
    had_utf8_bom = original.startswith("\ufeff")
    declaration_count_before = len(re.findall(r"<\?xml\b.*?\?>", original, flags=re.IGNORECASE | re.DOTALL))
    normalized = original.lstrip("\ufeff \t\r\n")
    normalized = re.sub(
        r"<\?xml\b.*?\?>",
        "",
        normalized,
        flags=re.IGNORECASE | re.DOTALL,
    )
    normalized = normalized.lstrip("\ufeff \t\r\n")

    if not normalized.startswith("<svg"):
        raise ValueError("TP-success SVG must start directly with the <svg> root element.")
    if re.search(r"<\?xml\b", normalized, flags=re.IGNORECASE):
        raise ValueError("TP-success SVG still contains an XML declaration after sanitization.")

    try:
        root = ET.fromstring(normalized)
    except ET.ParseError as exc:
        raise ValueError(f"TP-success SVG is not well-formed XML: {exc}") from exc

    if root.tag != "{http://www.w3.org/2000/svg}svg":
        raise ValueError(f"Unexpected TP-success SVG root element: {root.tag!r}")

    return normalized, {
        "status": "PASS",
        "root_element_at_document_start": True,
        "leading_utf8_bom_removed": had_utf8_bom,
        "misplaced_xml_declarations_removed": declaration_count_before,
        "remaining_xml_declaration_count": 0,
        "xml_well_formed": True,
        "root_element": "svg",
    }


def _rasterize_svg_to_png(svg_text: str) -> tuple[bytes, dict]:
    """Rasterize the simple static TP-success SVG using Pillow for resilient PNG delivery."""
    from PIL import Image, ImageDraw, ImageFont

    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError as exc:
        raise ValueError(f"Cannot rasterize malformed TP-success SVG: {exc}") from exc
    if root.tag != "{http://www.w3.org/2000/svg}svg":
        raise ValueError("Cannot rasterize TP-success SVG with an unexpected root element.")

    view_box = [float(value) for value in (root.attrib.get("viewBox") or "0 0 1800 920").replace(",", " ").split()]
    if len(view_box) != 4 or view_box[2] <= 0 or view_box[3] <= 0:
        raise ValueError("TP-success SVG has an invalid viewBox.")
    view_x, view_y, view_width, view_height = view_box
    width = int(round(float(root.attrib.get("width") or view_width)))
    height = int(round(float(root.attrib.get("height") or view_height)))
    if width <= 0 or height <= 0 or width > 6000 or height > 6000:
        raise ValueError("TP-success PNG dimensions are outside the allowed bounds.")
    scale_x = width / view_width
    scale_y = height / view_height

    def number(value, default=0.0):
        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            return float(default)
        return result if math.isfinite(result) else float(default)

    def coordinate(value, axis="x"):
        result = number(value)
        return (result - (view_x if axis == "x" else view_y)) * (scale_x if axis == "x" else scale_y)

    def color(value, opacity=1.0):
        raw = str(value or "none").strip().lower()
        if raw in {"none", "transparent", ""}:
            return None
        if raw.startswith("#"):
            hex_value = raw[1:]
            if len(hex_value) == 3:
                hex_value = "".join(ch * 2 for ch in hex_value)
            if len(hex_value) == 6:
                red, green, blue = (int(hex_value[pos:pos + 2], 16) for pos in (0, 2, 4))
                alpha = int(max(0.0, min(1.0, opacity)) * 255)
                return (red, green, blue, alpha)
        named = {
            "white": (255, 255, 255, 255),
            "black": (0, 0, 0, 255),
            "red": (255, 0, 0, 255),
            "green": (0, 128, 0, 255),
        }
        return named.get(raw)

    font_cache = {}
    def font_for(size, bold=False):
        key = (max(6, int(round(size))), bool(bold))
        if key not in font_cache:
            candidates = (
                ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                ("C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf"),
                ("C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf"),
            )
            font = None
            for candidate in candidates:
                try:
                    font = ImageFont.truetype(candidate, key[0])
                    break
                except OSError:
                    continue
            font_cache[key] = font or ImageFont.load_default()
        return font_cache[key]

    image = Image.new("RGBA", (width, height), (11, 23, 40, 255))
    supported = {"rect", "line", "polygon", "circle", "text"}
    unsupported = []
    rendered_count = 0

    for element in list(root):
        tag = element.tag.split("}")[-1]
        if tag in {"title", "desc"}:
            continue
        if tag not in supported:
            unsupported.append(tag)
            continue

        attrs = element.attrib
        opacity = number(attrs.get("opacity"), 1.0)
        fill = color(attrs.get("fill"), opacity * number(attrs.get("fill-opacity"), 1.0))
        stroke = color(attrs.get("stroke"), opacity * number(attrs.get("stroke-opacity"), 1.0))
        stroke_width = max(1, int(round(number(attrs.get("stroke-width"), 1.0) * (scale_x + scale_y) / 2.0)))
        layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)

        if tag == "rect":
            x1 = coordinate(attrs.get("x"), "x")
            y1 = coordinate(attrs.get("y"), "y")
            x2 = x1 + number(attrs.get("width")) * scale_x
            y2 = y1 + number(attrs.get("height")) * scale_y
            draw.rectangle((x1, y1, x2, y2), fill=fill, outline=stroke, width=stroke_width if stroke else 1)
        elif tag == "line":
            xy = (
                coordinate(attrs.get("x1"), "x"), coordinate(attrs.get("y1"), "y"),
                coordinate(attrs.get("x2"), "x"), coordinate(attrs.get("y2"), "y"),
            )
            draw.line(xy, fill=stroke or fill, width=stroke_width)
        elif tag == "polygon":
            pairs = re.findall(r"[-+]?(?:\d*\.)?\d+(?:[eE][-+]?\d+)?", attrs.get("points", ""))
            if len(pairs) >= 6 and len(pairs) % 2 == 0:
                points = [
                    (coordinate(pairs[idx], "x"), coordinate(pairs[idx + 1], "y"))
                    for idx in range(0, len(pairs), 2)
                ]
                draw.polygon(points, fill=fill)
                if stroke:
                    draw.line(points + [points[0]], fill=stroke, width=stroke_width, joint="curve")
        elif tag == "circle":
            cx = coordinate(attrs.get("cx"), "x")
            cy = coordinate(attrs.get("cy"), "y")
            rx = number(attrs.get("r")) * scale_x
            ry = number(attrs.get("r")) * scale_y
            draw.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=fill, outline=stroke, width=stroke_width if stroke else 1)
        elif tag == "text":
            text_value = "".join(element.itertext())
            if text_value:
                x = coordinate(attrs.get("x"), "x")
                y = coordinate(attrs.get("y"), "y")
                size = number(attrs.get("font-size"), 12.0) * (scale_x + scale_y) / 2.0
                bold = str(attrs.get("font-weight") or "").lower() in {"bold", "700", "800", "900"}
                font = font_for(size, bold)
                draw.text(
                    (x, y),
                    text_value,
                    font=font,
                    fill=fill or (255, 255, 255, 255),
                    anchor="ls",
                    stroke_width=stroke_width if stroke else 0,
                    stroke_fill=stroke,
                )

        image.alpha_composite(layer)
        rendered_count += 1

    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG", optimize=True)
    png_bytes = buffer.getvalue()
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("TP-success PNG output does not have a valid PNG signature.")
    return png_bytes, {
        "status": "PASS",
        "format": "PNG",
        "width": width,
        "height": height,
        "rendered_element_count": rendered_count,
        "unsupported_element_tags": sorted(set(unsupported)),
        "byte_count": len(png_bytes),
        "png_signature_valid": True,
        "source_svg_xml_valid": True,
    }


def _self_test_svg_png_fallback() -> None:
    """Test SVG-to-PNG fallback output independently of network/CDN delivery."""
    sample = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 60">'
        '<rect x="0" y="0" width="100" height="60" fill="#0b1728"/>'
        '<line x1="5" y1="5" x2="90" y2="50" stroke="#ffffff" stroke-width="2"/>'
        '<circle cx="50" cy="30" r="8" fill="#34d399"/>'
        '<text x="5" y="55" fill="#ffffff" font-size="10">TP1</text>'
        '</svg>'
    )
    png_bytes, audit = _rasterize_svg_to_png(sample)
    assert audit["status"] == "PASS", audit
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n"), audit
    from PIL import Image
    with Image.open(io.BytesIO(png_bytes)) as image:
        image.verify()
    assert audit["width"] == 100 and audit["height"] == 60, audit


def _self_test_svg_xml_sanitization() -> None:
    """Regression test for the browser error: XML declaration is only valid at document start."""
    malformed = (
        "\ufeff \n"
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        "<svg xmlns=\"http://www.w3.org/2000/svg\"><!-- test -->"
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        "</svg>"
    )
    cleaned, audit = _sanitize_svg_xml_document(malformed)
    assert cleaned.startswith("<svg"), cleaned[:80]
    assert "<?xml" not in cleaned.lower(), cleaned[:160]
    assert audit["misplaced_xml_declarations_removed"] == 2, audit
    assert ET.fromstring(cleaned).tag == "{http://www.w3.org/2000/svg}svg"


def build_tp_success_only_svg(report: dict, csv_text: str) -> tuple[str, dict]:
    """Build a static 4H SVG containing only setups that reached TP1.

    Entry markers are estimated from the persisted conservative fill proxy.
    TP1/TP2 are historical closed-1M OHLC touches, never verified exchange fills.
    """
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    cases = execution.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("Replay execution cases must be a list.")

    tp1_outcomes = {
        "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END",
        "TP1_REACHED_TP2_UNRESOLVED_DATA_GAP",
        "TP1_THEN_STOP_BEFORE_TP2",
        "TP2_REACHED_AFTER_TP1",
    }

    def number(value):
        if isinstance(value, bool):
            return None
        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return result if math.isfinite(result) else None

    trades = []
    invalid_winner_count = 0
    for case in cases:
        if not isinstance(case, dict):
            continue
        outcome = str(case.get("outcome") or "").strip().upper()
        first_event = str(case.get("price_path_first_event") or "").strip().upper()
        if outcome not in tp1_outcomes and first_event != "TP1":
            continue

        setup_id = str(case.get("setup_id") or "").strip()
        side = str(case.get("side") or "").strip().upper()
        entry_ms = _execution_timestamp_ms(case.get("entry_time_ms") or case.get("entry_time_utc"))
        entry_price = number(case.get("estimated_fill_price"))
        tp1_ms = _execution_timestamp_ms(
            case.get("price_path_first_event_time_ms")
            or case.get("price_path_first_event_time_utc")
        )
        tp1_price = number(case.get("take_profit_1"))
        if (
            not setup_id or side not in {"LONG", "SHORT"}
            or entry_ms is None or entry_price is None
            or tp1_ms is None or tp1_price is None
            or entry_price <= 0 or tp1_price <= 0
            or entry_ms >= tp1_ms
        ):
            invalid_winner_count += 1
            continue

        tp2_ms = None
        tp2_price = None
        if outcome == "TP2_REACHED_AFTER_TP1":
            tp2_ms = _execution_timestamp_ms(case.get("outcome_time_utc") or case.get("outcome_time_ms"))
            tp2_price = number(case.get("take_profit_2"))
            if tp2_ms is None or tp2_price is None or tp2_price <= 0 or tp2_ms < tp1_ms:
                tp2_ms = None
                tp2_price = None

        trades.append({
            "setup_id": setup_id,
            "side": side,
            "source": str(case.get("source") or "UNKNOWN"),
            "entry_ms": entry_ms,
            "entry_price": entry_price,
            "tp1_ms": tp1_ms,
            "tp1_price": tp1_price,
            "tp2_ms": tp2_ms,
            "tp2_price": tp2_price,
            "outcome": outcome,
        })

    if invalid_winner_count:
        raise ValueError(
            f"{invalid_winner_count} TP1-reaching cases lack valid estimated Entry/TP1 marker data."
        )
    if not trades:
        raise ValueError("No TP1-reaching execution cases are available for the static chart.")

    # The replay CSV contains complete 15M OHLC rows. Aggregate them into UTC 4H candles.
    reader = csv.DictReader(io.StringIO(csv_text.lstrip("\ufeff")))
    required_columns = {"close_time_ms", "replay_open", "replay_high", "replay_low", "replay_close"}
    if not reader.fieldnames or not required_columns.issubset(set(reader.fieldnames)):
        raise ValueError("Replay CSV is missing required 15M OHLC columns for the TP-success chart.")

    four_hours_ms = 4 * 60 * 60 * 1000
    fifteen_minutes_ms = 15 * 60 * 1000
    candle_map = {}
    invalid_candle_rows = 0
    for row in reader:
        close_ms = _execution_timestamp_ms(row.get("close_time_ms"))
        if close_ms is None:
            close_ms = _execution_timestamp_ms(row.get("time_utc"))
        prices = [number(row.get(key)) for key in ("replay_open", "replay_high", "replay_low", "replay_close")]
        if close_ms is None or any(value is None for value in prices):
            invalid_candle_rows += 1
            continue
        opened, high, low, closed = prices
        if min(opened, high, low, closed) <= 0 or high < max(opened, closed, low) or low > min(opened, closed, high):
            invalid_candle_rows += 1
            continue
        # Binance close timestamps are one millisecond before the next 15M boundary.
        open_ms = close_ms - fifteen_minutes_ms + 1
        bucket_ms = (open_ms // four_hours_ms) * four_hours_ms
        candle = candle_map.get(bucket_ms)
        if candle is None:
            candle_map[bucket_ms] = {
                "time_ms": bucket_ms,
                "first_open_ms": open_ms,
                "last_close_ms": close_ms,
                "open": opened,
                "high": high,
                "low": low,
                "close": closed,
            }
        else:
            candle["high"] = max(candle["high"], high)
            candle["low"] = min(candle["low"], low)
            if open_ms < candle["first_open_ms"]:
                candle["first_open_ms"] = open_ms
                candle["open"] = opened
            if close_ms >= candle["last_close_ms"]:
                candle["last_close_ms"] = close_ms
                candle["close"] = closed

    candles = sorted(candle_map.values(), key=lambda item: item["time_ms"])
    if not candles:
        raise ValueError("No valid 4H candles could be aggregated from Replay CSV.")
    if invalid_candle_rows:
        raise ValueError(f"Replay CSV contains {invalid_candle_rows} invalid OHLC rows; refusing incomplete static chart.")

    all_prices = (
        [value for candle in candles for value in (candle["high"], candle["low"])]
        + [value for trade in trades for value in (
            trade["entry_price"], trade["tp1_price"], trade["tp2_price"]
        ) if value is not None]
    )
    min_price, max_price = min(all_prices), max(all_prices)
    price_pad = max((max_price - min_price) * 0.055, max_price * 0.0005)
    min_price -= price_pad
    max_price += price_pad

    width, height = 1800.0, 920.0
    left, right, top, bottom = 105.0, 42.0, 76.0, 116.0
    plot_width, plot_height = width - left - right, height - top - bottom
    first_ms = candles[0]["time_ms"]
    last_ms = candles[-1]["time_ms"] + four_hours_ms
    for trade in trades:
        last_ms = max(last_ms, trade["tp2_ms"] or trade["tp1_ms"])
    span_ms = max(1.0, last_ms - first_ms)

    def x_pos(timestamp):
        return left + (float(timestamp) - first_ms) / span_ms * plot_width

    def y_pos(price):
        return top + (max_price - float(price)) / (max_price - min_price) * plot_height

    svg = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1800 920" role="img" aria-labelledby="chartTitle chartDesc">',
        '<!-- Standalone SVG regenerated and XML-validated by Binance Replay renderer. -->',
        '<title id="chartTitle">BTCUSDT Replay — only setups that reached TP1</title>',
        '<desc id="chartDesc">Static 4H candlestick chart. Only estimated Entry, TP1 and reached TP2 markers from TP1-winning setups are shown.</desc>',
        '<rect width="1800" height="920" fill="#0b1728"/>',
        '<text x="105" y="36" fill="#f1f5f9" font-family="Segoe UI,Arial,sans-serif" font-size="25" font-weight="700">BTCUSDT Replay · TP-success setups only</text>',
        f'<text x="105" y="58" fill="#9fb0c5" font-family="Segoe UI,Arial,sans-serif" font-size="13">{len(trades)} setups reached TP1 · {sum(1 for trade in trades if trade["tp2_ms"] is not None)} also reached TP2 · 4H candles / UTC</text>',
    ]

    for tick in range(6):
        y = top + plot_height * tick / 5
        price = max_price - (max_price - min_price) * tick / 5
        svg.append(
            f'<line x1="{left:.2f}" y1="{y:.2f}" x2="{left + plot_width:.2f}" y2="{y:.2f}" stroke="#293b53" stroke-width="1"/>'
        )
        svg.append(
            f'<text x="12" y="{y + 4:.2f}" fill="#a9b8ca" font-family="Segoe UI,Arial,sans-serif" font-size="13">{price:,.0f}</text>'
        )

    step = plot_width / max(1, len(candles))
    body_width = max(2.0, min(12.0, step * 0.68))
    for candle in candles:
        x = x_pos(candle["time_ms"] + 2 * 60 * 60 * 1000)
        y_high, y_low = y_pos(candle["high"]), y_pos(candle["low"])
        y_open, y_close = y_pos(candle["open"]), y_pos(candle["close"])
        color = "#22c55e" if candle["close"] >= candle["open"] else "#ef4444"
        body_y = min(y_open, y_close)
        body_height = max(1.0, abs(y_open - y_close))
        svg.append(
            f'<line x1="{x:.2f}" y1="{y_high:.2f}" x2="{x:.2f}" y2="{y_low:.2f}" stroke="{color}" stroke-width="1.3"/>'
        )
        svg.append(
            f'<rect x="{x - body_width / 2:.2f}" y="{body_y:.2f}" width="{body_width:.2f}" height="{body_height:.2f}" fill="{color}" opacity="0.88"/>'
        )

    # Plot only the 32 TP1-reaching setup paths: estimated Entry, TP1, and TP2 if reached.
    events = []
    for trade in trades:
        events.append({
            "time_ms": trade["entry_ms"], "price": trade["entry_price"],
            "kind": "entry", "side": trade["side"], "setup_id": trade["setup_id"],
            "label": "ENTRY " + trade["side"], "detail": trade["source"],
        })
        events.append({
            "time_ms": trade["tp1_ms"], "price": trade["tp1_price"],
            "kind": "tp1", "side": trade["side"], "setup_id": trade["setup_id"],
            "label": "TP1", "detail": trade["outcome"],
        })
        if trade["tp2_ms"] is not None:
            events.append({
                "time_ms": trade["tp2_ms"], "price": trade["tp2_price"],
                "kind": "tp2", "side": trade["side"], "setup_id": trade["setup_id"],
                "label": (
                    "TP2*" if trade["tp2_ms"] == trade["tp1_ms"] else "TP2"
                ), "detail": trade["outcome"],
            })

    events.sort(key=lambda item: (item["time_ms"], item["kind"], item["setup_id"]))
    label_positions = []
    for event in events:
        x, y = x_pos(event["time_ms"]), y_pos(event["price"])
        if event["kind"] == "entry":
            if event["side"] == "LONG":
                points = f"{x:.2f},{y - 7:.2f} {x - 6:.2f},{y + 5:.2f} {x + 6:.2f},{y + 5:.2f}"
            else:
                points = f"{x - 6:.2f},{y - 5:.2f} {x + 6:.2f},{y - 5:.2f} {x:.2f},{y + 7:.2f}"
            color = "#60a5fa"
            svg.append(
                f'<polygon points="{points}" fill="{color}" stroke="#dbeafe" stroke-width="0.7">'
                f'<title>{escape(event["setup_id"])} · estimated Entry {event["price"]:.2f} · {event["side"]}</title></polygon>'
            )
        elif event["kind"] == "tp1":
            color = "#34d399"
            svg.append(
                f'<circle cx="{x:.2f}" cy="{y:.2f}" r="5.2" fill="{color}" stroke="#d1fae5" stroke-width="0.7">'
                f'<title>{escape(event["setup_id"])} · TP1 {event["price"]:.2f}</title></circle>'
            )
        else:
            color = "#fb923c"
            svg.append(
                f'<rect x="{x - 5:.2f}" y="{y - 5:.2f}" width="10" height="10" fill="{color}" stroke="#ffedd5" stroke-width="0.7">'
                f'<title>{escape(event["setup_id"])} · TP2 {event["price"]:.2f} · {escape(event["detail"])}</title></rect>'
            )

        label_y = y - 10
        attempts = 0
        while any(abs(x - prior_x) < 52 and abs(label_y - prior_y) < 13 for prior_x, prior_y in label_positions):
            label_y -= 13
            attempts += 1
            if attempts > 5:
                label_y = min(top + plot_height - 8, y + 18)
                break
        label_positions.append((x, label_y))
        label = event["label"]
        svg.append(
            f'<text x="{x + 7:.2f}" y="{label_y:.2f}" fill="{color}" stroke="#0b1728" stroke-width="3" paint-order="stroke" font-family="Segoe UI,Arial,sans-serif" font-size="11" font-weight="700">{escape(label)}</text>'
        )

    # Time axis.
    for tick in range(7):
        timestamp = first_ms + span_ms * tick / 6
        stamp = datetime.fromtimestamp(timestamp / 1000.0, tz=timezone.utc).strftime("%d %b")
        x = left + plot_width * tick / 6
        svg.append(
            f'<text x="{x - 22:.2f}" y="{top + plot_height + 28:.2f}" fill="#a9b8ca" font-family="Segoe UI,Arial,sans-serif" font-size="13">{stamp}</text>'
        )

    legend_y = height - 54
    legends = [
        ("#60a5fa", "polygon", "Estimated Entry (LONG ▲ / SHORT ▼)"),
        ("#34d399", "circle", "TP1 reached"),
        ("#fb923c", "rect", "TP2 reached"),
    ]
    legend_x = [left, left + 500, left + 850]
    for (color, shape, label), x in zip(legends, legend_x):
        if shape == "polygon":
            svg.append(f'<polygon points="{x:.2f},{legend_y - 6:.2f} {x - 6:.2f},{legend_y + 6:.2f} {x + 6:.2f},{legend_y + 6:.2f}" fill="{color}"/>')
        elif shape == "circle":
            svg.append(f'<circle cx="{x:.2f}" cy="{legend_y:.2f}" r="5" fill="{color}"/>')
        else:
            svg.append(f'<rect x="{x - 5:.2f}" y="{legend_y - 5:.2f}" width="10" height="10" fill="{color}"/>')
        svg.append(
            f'<text x="{x + 14:.2f}" y="{legend_y + 4:.2f}" fill="#e2e8f0" font-family="Segoe UI,Arial,sans-serif" font-size="14">{escape(label)}</text>'
        )

    note = (
        "Filtered to setups that reached TP1; failed-before-TP1 setups are omitted. "
        "Entry uses the conservative estimated fill proxy, not an exchange fill. "
        "TP1/TP2 are closed 1M OHLC touch labels. TP2* means TP1 and TP2 touched in the same 1M candle; intrabar order is unknown. "
        "Verified exchange fills: 0."
    )
    svg.extend([
        f'<text x="{left}" y="{height - 20}" fill="#9fb0c5" font-family="Segoe UI,Arial,sans-serif" font-size="11">{escape(note)}</text>',
        "</svg>",
    ])

    tp2_count = sum(1 for trade in trades if trade["tp2_ms"] is not None)
    audit = {
        "version": TP_SUCCESS_CHART_SCHEMA,
        "status": "READY",
        "method": "TP1_OUTCOME_CASE_FILTER_PLUS_ESTIMATED_ENTRY_AND_RECORDED_TP_TOUCH_TIMES",
        "source": "PERSISTED_REPLAY_JSON_EXECUTION_CASES_AND_FULL_15M_REPLAY_CSV",
        "case_count": len(cases),
        "tp1_setup_count": len(trades),
        "estimated_entry_marker_count": len(trades),
        "tp1_marker_count": len(trades),
        "tp2_marker_count": tp2_count,
        "excluded_non_tp1_setup_count": len(cases) - len(trades),
        "invalid_tp1_winner_case_count": invalid_winner_count,
        "candle_timeframe": "4H",
        "candle_count": len(candles),
        "invalid_ohlc_row_count": invalid_candle_rows,
        "verified_fill_count": 0,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "scope_note": (
            "Only setups whose first recorded post-Entry event is TP1 or whose persisted outcome "
            "is a TP1-reaching outcome are drawn. ENTRY is an estimated conservative fill proxy. "
            "TP1 and TP2 are closed 1M OHLC touch observations, not verified fills or realized PnL. "
            "TP2* marks a same-1M-candle TP1/TP2 touch with unknown intrabar ordering."
        ),
    }
    svg_text, svg_xml_audit = _sanitize_svg_xml_document("".join(svg))
    audit["xml_document_audit"] = svg_xml_audit
    return svg_text, audit


def _self_test_tp_success_only_svg() -> None:
    """Test winner filtering, estimated Entry timing, TP2 sequencing and OHLC aggregation."""
    tp2_entry_ms = _execution_timestamp_ms("2026-01-01T00:01:00+00:00")
    tp1_ms = _execution_timestamp_ms("2026-01-01T00:20:00+00:00")
    tp2_ms = _execution_timestamp_ms("2026-01-01T00:40:00+00:00")
    tp1_only_entry_ms = _execution_timestamp_ms("2026-01-01T01:01:00+00:00")
    tp1_only_tp1_ms = _execution_timestamp_ms("2026-01-01T01:30:00+00:00")
    stop_entry_ms = _execution_timestamp_ms("2026-01-01T02:01:00+00:00")
    sample = {
        "summary": {
            "entry_decision_ohlc_execution_audit": {
                "cases": [
                    {
                        "setup_id": "TP2_LONG", "side": "LONG", "source": "REVERSAL_EARLY",
                        "outcome": "TP2_REACHED_AFTER_TP1", "price_path_first_event": "TP1",
                        "entry_time_utc": tp2_entry_ms, "estimated_fill_price": 100,
                        "price_path_first_event_time_ms": tp1_ms, "take_profit_1": 105,
                        "outcome_time_utc": tp2_ms, "take_profit_2": 110,
                    },
                    {
                        "setup_id": "TP1_ONLY_SHORT", "side": "SHORT", "source": "BREAKOUT_EARLY",
                        "outcome": "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON", "price_path_first_event": "TP1",
                        "entry_time_utc": tp1_only_entry_ms, "estimated_fill_price": 120,
                        "price_path_first_event_time_ms": tp1_only_tp1_ms, "take_profit_1": 115,
                        "take_profit_2": 110,
                    },
                    {
                        "setup_id": "STOP_EXCLUDED", "side": "LONG", "source": "TREND",
                        "outcome": "STOP_BEFORE_TP1", "price_path_first_event": "STOP",
                        "entry_time_utc": stop_entry_ms, "estimated_fill_price": 100,
                        "price_path_first_event_time_ms": stop_entry_ms + 5 * 60_000,
                        "take_profit_1": 105, "take_profit_2": 110,
                    },
                ]
            }
        }
    }
    csv_text = (
        "time_utc,close_time_ms,replay_open,replay_high,replay_low,replay_close\n"
        "2026-01-01T00:14:59.999+00:00,1767226499999,100,106,99,105\n"
        "2026-01-01T00:29:59.999+00:00,1767227399999,105,108,104,107\n"
        "2026-01-01T00:44:59.999+00:00,1767228299999,107,111,106,110\n"
        "2026-01-01T00:59:59.999+00:00,1767229199999,110,112,109,111\n"
    )
    svg, audit = build_tp_success_only_svg(sample, csv_text)
    assert audit["status"] == "READY", audit
    assert audit["tp1_setup_count"] == 2, audit
    assert audit["estimated_entry_marker_count"] == 2, audit
    assert audit["tp1_marker_count"] == 2, audit
    assert audit["tp2_marker_count"] == 1, audit
    assert audit["excluded_non_tp1_setup_count"] == 1, audit
    assert "STOP_EXCLUDED" not in svg
    assert "TP2_LONG" in svg and "TP1_ONLY_SHORT" in svg
    assert "TP2 reached" in svg and "Verified exchange fills: 0" in svg
    assert svg.startswith("<svg"), svg[:80]
    assert "<?xml" not in svg.lower(), svg[:160]
    assert ET.fromstring(svg).tag == "{http://www.w3.org/2000/svg}svg"
    _self_test_svg_xml_sanitization()


def main() -> None:
    source = SOURCE.read_text(encoding="utf-8-sig")
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8-sig"))
    csv_text = REPORT_CSV.read_text(encoding="utf-8-sig")
    manifest = json.loads(DATABASE_MANIFEST.read_text(encoding="utf-8-sig")) if DATABASE_MANIFEST.exists() else {}

    candidate_snapshot_recovery_audit = recover_candidate_contexts_from_replay_csv(report, csv_text)
    entry_tp_signature_audit = build_entry_tp_outcome_signature_audit(report)
    tp1_continuation_audit = build_tp1_continuation_audit(report, csv_text)
    profile = build_efd_profile(report)
    csv_ohlc_integrity_audit = build_csv_ohlc_integrity_audit(report, csv_text)
    _self_test_csv_ohlc_integrity_audit()
    collector_audit = build_collector_freshness_audit(report, manifest=manifest)
    collector_audit["replay_dataset_relevance_audit"] = build_collector_dataset_consumption_audit(report, collector_audit)
    required_input_audit = build_replay_required_input_coverage_audit(report, collector_audit)
    collector_audit["replay_required_input_coverage_audit"] = required_input_audit
    manifest_audit = build_database_manifest_freshness_audit(report, manifest)
    source_fingerprint_audit = build_replay_source_fingerprint_audit(report, project_root=ROOT)
    replay_accounting_audit = build_replay_accounting_audit(report)
    reversal_quality_gate_audit = build_reversal_quality_gate_shadow(report)
    candidate_snapshot_coverage_audit = build_candidate_snapshot_coverage_audit(report)
    candidate_time_feature_comparison_audit = build_candidate_time_feature_comparison_audit(report)
    candidate_time_feature_walk_forward_audit = build_candidate_time_feature_walk_forward_audit(report)
    reversal_quality_gate_audit["candidate_snapshot_coverage_audit"] = candidate_snapshot_coverage_audit
    reversal_quality_gate_audit["candidate_snapshot_recovery_audit"] = candidate_snapshot_recovery_audit
    entry_stage_research_audit = build_reversal_entry_stage_audit(report)
    reversal_quality_gate_audit["entry_stage_research_audit"] = entry_stage_research_audit
    summary = report.setdefault("summary", {})
    peak_trough_accuracy_audit = build_peak_trough_accuracy_audit(report)
    _self_test_peak_trough_accuracy_audit()
    summary["peak_trough_accuracy_audit"] = peak_trough_accuracy_audit
    report.setdefault("research_audits", {})["peak_trough_accuracy_audit"] = peak_trough_accuracy_audit
    summary["tp1_continuation_ohlc_audit"] = tp1_continuation_audit
    report.setdefault("research_audits", {})["tp1_continuation_ohlc_audit"] = tp1_continuation_audit
    summary["entry_tp_outcome_signature_audit"] = entry_tp_signature_audit
    report.setdefault("research_audits", {})["entry_tp_outcome_signature_audit"] = entry_tp_signature_audit
    summary["candidate_time_feature_comparison_audit"] = candidate_time_feature_comparison_audit
    summary["candidate_time_feature_walk_forward_audit"] = candidate_time_feature_walk_forward_audit
    report.setdefault("research_audits", {})["candidate_time_feature_walk_forward_audit"] = candidate_time_feature_walk_forward_audit
    report.setdefault("research_audits", {})["candidate_time_feature_comparison_audit"] = candidate_time_feature_comparison_audit
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    failure = execution.get("entry_failure_diagnosis") or {}
    interaction_audit = build_structure_wick_audit(failure)

    # This enrichment is derived from persisted Stop case diagnostics; it does not
    # alter the original Replay's source revision or claim that the Engine was rerun.
    failure["stop_recovery_structure_wick_audit"] = interaction_audit
    execution["entry_failure_diagnosis"] = failure
    summary["entry_decision_ohlc_execution_audit"] = execution
    metadata = report.setdefault("metadata", {})
    report.setdefault("research_audits", {})["stop_recovery_structure_wick_audit"] = interaction_audit
    report.setdefault("summary", {})["csv_ohlc_integrity_audit"] = csv_ohlc_integrity_audit
    report.setdefault("research_audits", {})["csv_ohlc_integrity_audit"] = csv_ohlc_integrity_audit
    report.setdefault("metadata", {}).setdefault("derived_replay_audits", {})["csv_ohlc_integrity_audit"] = {
        "version": csv_ohlc_integrity_audit["version"],
        "status": csv_ohlc_integrity_audit["status"],
        "row_count": csv_ohlc_integrity_audit["row_count"],
        "invalid_ohlc_row_count": csv_ohlc_integrity_audit["invalid_ohlc_row_count"],
        "missing_15m_interval_count": csv_ohlc_integrity_audit["missing_15m_interval_count"],
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "decision_engine_v2_changed": False,
    }
    chart_path_audit = report.setdefault("summary", {}).get("chart_price_path_audit") or {}
    if isinstance(chart_path_audit, dict):
        chart_path_audit["chart_artifact"] = None
        chart_path_audit["chart_artifact_status"] = "DISABLED_JSON_CSV_ONLY"
        report["summary"]["chart_price_path_audit"] = chart_path_audit
    report.setdefault("research_audits", {})["collector_freshness_audit"] = collector_audit
    report.setdefault("research_audits", {})["replay_required_input_coverage_audit"] = required_input_audit
    report.setdefault("research_audits", {})["database_manifest_freshness_audit"] = manifest_audit
    report.setdefault("research_audits", {})["replay_source_fingerprint_audit"] = source_fingerprint_audit
    report.setdefault("research_audits", {})["replay_accounting_audit"] = replay_accounting_audit
    summary["replay_accounting_audit"] = replay_accounting_audit
    summary["reversal_quality_gate_shadow_audit"] = reversal_quality_gate_audit
    summary["reversal_entry_stage_research_audit"] = entry_stage_research_audit
    report.setdefault("research_audits", {})["reversal_entry_stage_research_audit"] = entry_stage_research_audit
    report.setdefault("research_audits", {})["reversal_quality_gate_shadow_audit"] = reversal_quality_gate_audit
    report.setdefault("research_audits", {})["candidate_snapshot_coverage_audit"] = candidate_snapshot_coverage_audit
    report.setdefault("research_audits", {})["candidate_snapshot_recovery_audit"] = candidate_snapshot_recovery_audit
    metadata["collector_freshness_audit"] = collector_audit
    metadata["replay_required_input_coverage_audit"] = required_input_audit
    metadata["database_manifest_freshness_audit"] = manifest_audit
    metadata["replay_source_fingerprint_audit"] = source_fingerprint_audit
    metadata["replay_accounting_audit"] = replay_accounting_audit
    derived = metadata.setdefault("derived_replay_audits", {})
    derived["peak_trough_accuracy_audit"] = {
        "version": PEAK_TROUGH_ACCURACY_SCHEMA,
        "status": peak_trough_accuracy_audit.get("status"),
        "pivot_count": peak_trough_accuracy_audit.get("pivot_count", 0),
        "matched_candidate_count": peak_trough_accuracy_audit.get("matched_candidate_count", 0),
        "unmatched_candidate_count": peak_trough_accuracy_audit.get("unmatched_candidate_count", 0),
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
    }
    derived["entry_tp_outcome_signature_audit"] = {
        "version": ENTRY_TP_SIGNATURE_SCHEMA,
        "method": "FROZEN_AS_OF_CANDIDATE_CONTEXT_BY_SOURCE_SIDE_AND_DISTINCT_TP_OUTCOME",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "decision_engine_v2_changed": False,
        "status": entry_tp_signature_audit.get("status"),
        "valid_candidate_snapshot_count": entry_tp_signature_audit.get("valid_candidate_snapshot_count", 0),
        "case_count_by_outcome": entry_tp_signature_audit.get("case_count_by_outcome", {}),
    }
    derived["tp1_continuation_ohlc_audit"] = {
        "version": TP1_CONTINUATION_SCHEMA,
        "method": "STRICT_AS_OF_POST_TP1_15M_CSV_SNAPSHOTS_WITH_RETROSPECTIVE_OUTCOME_LABELS",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "decision_engine_v2_changed": False,
        "case_count": tp1_continuation_audit["case_count"],
        "horizon_snapshot_counts": {
            horizon: stats["eligible_snapshot_count"]
            for horizon, stats in tp1_continuation_audit["horizons"].items()
        },
    }
    derived["stop_recovery_structure_wick_audit"] = {
        "version": INTERACTION_SCHEMA,
        "method": "DERIVED_FROM_PERSISTED_EFD_STOP_CASE_RECORDS",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "original_source_revision_preserved": True,
        "case_count": interaction_audit["stop_case_count"],
        "joint_interaction_case_count": interaction_audit["joint_interaction_case_count"],
    }
    derived["replay_required_input_coverage_audit"] = {
        "version": REPLAY_INPUT_COVERAGE_SCHEMA,
        "method": "COLLECTOR_DATASET_REGISTRY_VS_REPLAY_PROVIDER_INPUTS_AND_SAVED_REPLAY_COVERAGE",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "status": required_input_audit["status"],
        "applicable_input_count": required_input_audit["applicable_input_count"],
        "replay_ready_input_count": required_input_audit["replay_ready_input_count"],
        "collector_configured_input_count": required_input_audit["collector_configured_input_count"],
        "collector_not_configured_input_count": required_input_audit["collector_not_configured_input_count"],
        "collector_unavailable_input_count": required_input_audit["collector_unavailable_input_count"],
        "collector_missing_latest_run_record_count": required_input_audit["collector_missing_latest_run_record_count"],
    }
    derived["collector_freshness_audit"] = {
        "version": COLLECTOR_FRESHNESS_SCHEMA,
        "method": "DERIVED_FROM_PERSISTED_MARKET_DATABASE_COLLECTOR_RUN",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "status": collector_audit["status"],
        "collector_run_id": collector_audit.get("collector_capture_run_id"),
        "collector_record_source": collector_audit.get("collector_record_source"),
        "failed_dataset_count": collector_audit["failed_dataset_count"],
        "replay_dataset_relevance_status": (collector_audit.get("replay_dataset_relevance_audit") or {}).get("status"),
        "replay_relevance_counts": (collector_audit.get("replay_dataset_relevance_audit") or {}).get("replay_relevance_counts", {}),
        "as_of_utc": collector_audit["as_of_utc"],
    }
    derived["database_manifest_freshness_audit"] = {
        "version": DATABASE_MANIFEST_FRESHNESS_SCHEMA,
        "method": "COMPARE_REPOSITORY_DATABASE_MANIFEST_WITH_REPLAY_CUTOFF",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "status": manifest_audit["status"],
        "manifest_updated_after_replay_cutoff": manifest_audit["manifest_updated_after_replay_cutoff"],
        "local_sqlite_capture_lineage_status": manifest_audit.get("local_sqlite_capture_lineage_status"),
        "local_sqlite_rows_after_manifest_sync_consumed_count": manifest_audit.get(
            "local_sqlite_rows_after_manifest_sync_consumed_count", 0,
        ),
        "local_sqlite_capture_runs_after_manifest_sync_consumed_count": manifest_audit.get(
            "local_sqlite_capture_runs_after_manifest_sync_consumed_count", 0,
        ),
        "newer_database_data_consumed_by_replay": manifest_audit["newer_database_data_consumed_by_replay"],
    }
    derived["replay_source_fingerprint_audit"] = {
        "version": SOURCE_FINGERPRINT_SCHEMA,
        "method": "SHA256_CURRENT_CHECKOUT_FILES_VS_ORIGINAL_REPLAY_SOURCE_FINGERPRINTS",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "status": source_fingerprint_audit["status"],
        "matched_source_count": source_fingerprint_audit["matched_source_count"],
        "consumed_source_mismatch_count": source_fingerprint_audit["consumed_source_mismatch_count"],
        "unused_source_mismatch_count": source_fingerprint_audit["unused_source_mismatch_count"],
    }
    derived["replay_accounting_audit"] = {
        "version": REPLAY_ACCOUNTING_SCHEMA,
        "method": "COUNTS_ONLY_RECONCILIATION_OF_PERSISTED_REPLAY_ARTIFACTS",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "status": replay_accounting_audit["status"],
        "check_count": replay_accounting_audit["check_count"],
        "failed_check_count": replay_accounting_audit["failed_check_count"],
        "missing_check_count": replay_accounting_audit["missing_check_count"],
    }
    derived["reversal_entry_stage_research_audit"] = {
        "version": REVERSAL_ENTRY_STAGE_RESEARCH_SCHEMA,
        "method": "RENDERER_SUMMARY_OF_PERSISTED_DELAYED_ENTRY_RESEARCH",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "decision_engine_v2_changed": False,
        "status": entry_stage_research_audit.get("status"),
        "depth_count": len(entry_stage_research_audit.get("depths") or {}),
    }
    derived["candidate_snapshot_recovery_audit"] = {
        "version": candidate_snapshot_recovery_audit["version"],
        "method": candidate_snapshot_recovery_audit["method"],
        "replay_engine_rerun": False,
        "status": candidate_snapshot_recovery_audit["status"],
        "restored_context_count": candidate_snapshot_recovery_audit["restored_context_count"],
        "future_rows_used": False,
    }
    derived["candidate_time_feature_comparison_audit"] = {
        "version": candidate_time_feature_comparison_audit["version"],
        "method": candidate_time_feature_comparison_audit["method"],
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "decision_engine_v2_changed": False,
        "status": candidate_time_feature_comparison_audit["status"],
        "by_source": {
            source: {
                "execution_case_count": values["execution_case_count"],
                "valid_snapshot_count": values["valid_snapshot_count"],
                "low_progress_stop_count": values["low_progress_stop_count"],
                "tp1_winner_count": values["tp1_winner_count"],
                "feature_comparison_count": len(values.get("feature_comparisons") or {}),
            }
            for source, values in candidate_time_feature_comparison_audit["by_source"].items()
        },
    }
    derived["candidate_time_feature_walk_forward_audit"] = {
        "version": candidate_time_feature_walk_forward_audit["version"],
        "method": candidate_time_feature_walk_forward_audit["method"],
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "decision_engine_v2_changed": False,
        "status": candidate_time_feature_walk_forward_audit["status"],
        "parameters": {
            "minimum_history_total": candidate_time_feature_walk_forward_audit["minimum_history_total"],
            "minimum_history_per_outcome": candidate_time_feature_walk_forward_audit["minimum_history_per_outcome"],
            "high_risk_stop_rate_threshold_pct": candidate_time_feature_walk_forward_audit["high_risk_stop_rate_threshold_pct"],
        },
        "by_source": {
            source: {
                "execution_case_count": values["execution_case_count"],
                "valid_as_of_candidate_snapshot_count": values["valid_as_of_candidate_snapshot_count"],
                "low_progress_stop_count": values["low_progress_stop_count"],
                "tp1_winner_count": values["tp1_winner_count"],
                "feature_walk_forward_count": len(values.get("feature_walk_forward") or {}),
                "features_with_oos_flags": sum(
                    1 for feature in (values.get("feature_walk_forward") or {}).values()
                    if feature.get("high_risk_gate_flagged_count", 0) > 0
                ),
            }
            for source, values in candidate_time_feature_walk_forward_audit["by_source"].items()
        },
    }
    derived["candidate_snapshot_coverage_audit"] = {
        "version": candidate_snapshot_coverage_audit["version"],
        "method": "VALIDATE_SAVED_CANDIDATE_CONTEXT_TIMESTAMP_AGAINST_CANDIDATE_TIME_BY_EXECUTION_SOURCE",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "status": candidate_snapshot_coverage_audit["status"],
        "total_execution_case_count": candidate_snapshot_coverage_audit["total_execution_case_count"],
        "snapshot_status_counts": candidate_snapshot_coverage_audit["snapshot_status_counts"],
        "valid_snapshot_comparison_counts": candidate_snapshot_coverage_audit["valid_snapshot_comparison_counts"],
    }
    derived["reversal_quality_gate_shadow_audit"] = {
        "version": REVERSAL_QUALITY_GATE_SCHEMA,
        "method": "FROZEN_CANDIDATE_CONTEXT_SHADOW_GATE_WITH_POST_DECISION_OUTCOME_COHORTS",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "decision_engine_v2_changed": False,
        "status": reversal_quality_gate_audit["status"],
        "case_count": reversal_quality_gate_audit["case_count"],
        "candidate_snapshot_count": reversal_quality_gate_audit["candidate_snapshot_count"],
        "missing_candidate_context_count": reversal_quality_gate_audit["missing_candidate_context_count"],
        "gate_decisions": reversal_quality_gate_audit["gate_decisions"],
        "oos_validation_status": (reversal_quality_gate_audit.get("oos_validation") or {}).get("status"),
    }
    _self_test_entry_tp_outcome_signature_audit()
    _self_test_tp1_continuation_signature()
    _self_test_tp1_post_price_path()
    _self_test_execution_outcome_markers()
    _self_test_tp_success_only_svg()
    _tp_success_svg, tp_success_chart_audit = build_tp_success_only_svg(report, csv_text)
    TP_SUCCESS_SVG.parent.mkdir(parents=True, exist_ok=True)
    TP_SUCCESS_SVG.write_text(_tp_success_svg, encoding="utf-8", newline="")
    tp_success_chart_audit["chart_artifact_status"] = "RENDERED_STATIC_SVG"
    tp_success_chart_audit["chart_artifact_path"] = str(TP_SUCCESS_SVG.relative_to(ROOT))
    summary["tp_success_only_chart_audit"] = tp_success_chart_audit
    report.setdefault("research_audits", {})["tp_success_only_chart_audit"] = tp_success_chart_audit
    metadata.setdefault("derived_replay_audits", {})["tp_success_only_chart_audit"] = {
        "version": TP_SUCCESS_CHART_SCHEMA,
        "method": tp_success_chart_audit["method"],
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "status": tp_success_chart_audit["status"],
        "tp1_setup_count": tp_success_chart_audit["tp1_setup_count"],
        "estimated_entry_marker_count": tp_success_chart_audit["estimated_entry_marker_count"],
        "tp1_marker_count": tp_success_chart_audit["tp1_marker_count"],
        "tp2_marker_count": tp_success_chart_audit["tp2_marker_count"],
        "excluded_non_tp1_setup_count": tp_success_chart_audit["excluded_non_tp1_setup_count"],
    }
    REPORT_JSON.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="",
    )
    print(
        "Stop recovery structure-wick audit enriched from saved Replay cases: "
        f"stop_cases={interaction_audit['stop_case_count']}, "
        f"joint_ready={interaction_audit['joint_interaction_case_count']}, "
        f"excluded_1h={interaction_audit['excluded_1h_context_not_ready_count']}, "
        f"reclaim={interaction_audit['by_reclaim_status']['CLOSE_RECLAIMED']['case_count']}, "
        f"non_reclaim={interaction_audit['by_reclaim_status']['CLOSE_NOT_RECLAIMED']['case_count']}, "
        f"csv_integrity={csv_ohlc_integrity_audit.get('status')}, "
        f"csv_rows={csv_ohlc_integrity_audit.get('row_count', 0)}, "
        f"csv_missing_15m={csv_ohlc_integrity_audit.get('missing_15m_interval_count', 0)}, "
        f"collector_status={collector_audit.get('status')}, "
        f"collector_failed_datasets={collector_audit.get('failed_dataset_count')}, "
        f"replay_required_inputs={required_input_audit.get('replay_ready_input_count')}/{required_input_audit.get('applicable_input_count')}, "
        f"collector_inputs_not_configured={required_input_audit.get('collector_not_configured_input_count')}, "
        f"source_fingerprint_status={source_fingerprint_audit.get('status')}, "
        f"source_consumed_mismatches={source_fingerprint_audit.get('consumed_source_mismatch_count')}, "
        f"source_unused_mismatches={source_fingerprint_audit.get('unused_source_mismatch_count')}, "
        f"replay_accounting_status={replay_accounting_audit.get('status')}, "
        f"replay_accounting_failed={replay_accounting_audit.get('failed_check_count')}, "
        f"reversal_gate={reversal_quality_gate_audit.get('gate_decisions')}, "
        f"entry_tp_signature_cases={entry_tp_signature_audit.get('valid_candidate_snapshot_count')}, "
        f"entry_tp_signature_outcomes={entry_tp_signature_audit.get('case_count_by_outcome')}, "
        f"tp1_cases={tp1_continuation_audit.get('case_count')}, "
        f"tp1_snapshots_15m={tp1_continuation_audit.get('horizons', {}).get('15M', {}).get('eligible_snapshot_count')}, "
        f"tp1_snapshots_1h={tp1_continuation_audit.get('horizons', {}).get('1H', {}).get('eligible_snapshot_count')}, "
        f"json_bytes={REPORT_JSON.stat().st_size}, "
        "replay_engine_rerun=false"
    )


if __name__ == "__main__":
    main()
