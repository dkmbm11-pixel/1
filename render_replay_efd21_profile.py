#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Enrich the saved Replay artifacts with diagnostic-only Stop audits.

This job does not rerun HistoricalReplayEngine. It uses the already persisted
STOP_BEFORE_TP1 case records, adds the EFD 2.1 profile and 1H-structure × wick
interaction to JSON, and refreshes the corresponding HTML panels. Entry/Stop
authority, original Replay timestamps and original source fingerprints stay intact.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "binance 1.0.py"
REPORT_JSON = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.json"
REPORT_HTML = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY_CHART.html"

EFD_PANEL_START = '<div class="panel"><h2>Stop-touch candle profile · EFD 2.1</h2>'
EFD_PANEL_END = '<div class="panel"><h2>Post-Entry path audit</h2>'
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


def _embed_chart_data(html: str, audit: dict) -> str:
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
    encoded = json.dumps(chart_data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return html[:start] + encoded + html[end:]


def render_existing_html(source: str, html: str, profile: dict, interaction_audit: dict) -> str:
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

    html = _embed_chart_data(html, interaction_audit)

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
        line_end = html.find("\\n", statement_end)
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
        'id="stopRecoveryReclaimTable"',
        'id="stopRecoveryStructureWickTable"',
        'id="stopTouchSummary"',
        'id="stopTouchBucketTable"',
        'id="stopTouchBySource"',
        'id="stopTouchBySide"',
        INTERACTION_JS_START,
        "joint_1h_state_wick_side_reclaim",
        EFD_SCHEMA,
    )
    for marker in required:
        if marker not in html:
            raise ValueError(f"Rendered Replay HTML is missing required marker: {marker}")
    if html.count('id="stopRecoveryStructureWickTable"') != 1:
        raise ValueError("Expected exactly one Stop recovery interaction table.")
    if html.count('id="stopTouchSummary"') != 1:
        raise ValueError("Expected exactly one EFD 2.1 summary panel.")
    return html


def main() -> None:
    source = SOURCE.read_text(encoding="utf-8-sig")
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8-sig"))
    html = REPORT_HTML.read_text(encoding="utf-8-sig")

    profile = build_efd_profile(report)
    summary = report.setdefault("summary", {})
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    failure = execution.get("entry_failure_diagnosis") or {}
    interaction_audit = build_structure_wick_audit(failure)

    # This enrichment is derived from persisted Stop case diagnostics; it does not
    # alter the original Replay's source revision or claim that the Engine was rerun.
    failure["stop_recovery_structure_wick_audit"] = interaction_audit
    execution["entry_failure_diagnosis"] = failure
    summary["entry_decision_ohlc_execution_audit"] = execution
    report.setdefault("research_audits", {})["stop_recovery_structure_wick_audit"] = interaction_audit
    report.setdefault("metadata", {})["derived_replay_audits"] = {
        "stop_recovery_structure_wick_audit": {
            "version": INTERACTION_SCHEMA,
            "method": "DERIVED_FROM_PERSISTED_EFD_STOP_CASE_RECORDS",
            "replay_engine_rerun": False,
            "entry_stop_logic_changed": False,
            "original_source_revision_preserved": True,
            "case_count": interaction_audit["stop_case_count"],
            "joint_interaction_case_count": interaction_audit["joint_interaction_case_count"],
        }
    }

    rendered = render_existing_html(source, html, profile, interaction_audit)
    REPORT_JSON.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\\n",
        encoding="utf-8",
        newline="",
    )
    REPORT_HTML.write_text(rendered, encoding="utf-8", newline="")

    print(
        "Stop recovery structure-wick audit enriched from saved Replay cases: "
        f"stop_cases={interaction_audit['stop_case_count']}, "
        f"joint_ready={interaction_audit['joint_interaction_case_count']}, "
        f"excluded_1h={interaction_audit['excluded_1h_context_not_ready_count']}, "
        f"reclaim={interaction_audit['by_reclaim_status']['CLOSE_RECLAIMED']['case_count']}, "
        f"non_reclaim={interaction_audit['by_reclaim_status']['CLOSE_NOT_RECLAIMED']['case_count']}, "
        f"json_bytes={REPORT_JSON.stat().st_size}, html_bytes={REPORT_HTML.stat().st_size}, "
        "replay_engine_rerun=false"
    )


if __name__ == "__main__":
    main()
