#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Render the EFD 2.1 Stop-touch panel into the existing Binance Replay HTML.

This is a presentation-only refresh: it reads the existing Replay JSON, preserves
all embedded chart data, and copies the panel/template from the current app source.
It does not rerun the market replay or modify Entry/Stop logic.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "binance 1.0.py"
REPORT_JSON = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.json"
REPORT_HTML = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY_CHART.html"

PANEL_START = '<div class="panel"><h2>Stop-touch candle profile · EFD 2.1</h2>'
PANEL_END = '<div class="panel"><h2>Post-Entry path audit</h2>'
SUMMARY_MARKER = '$("summary").textContent='
CHART_INIT_MARKER = ", $=id=>document.getElementById(id)"
EFD_INIT_MARKER = ", EFD="
EVENT_COLORS_MARKER = "const eventColors="
RENDER_FUNCTION_MARKER = "function renderEfdStopTouchProfile()"


def _extract_between(text: str, start_marker: str, end_marker: str) -> str:
    start = text.find(start_marker)
    if start < 0:
        raise ValueError(f"Missing template marker: {start_marker}")
    end = text.find(end_marker, start + len(start_marker))
    if end < 0:
        raise ValueError(f"Missing template end marker: {end_marker}")
    return text[start:end]


def build_efd_profile(report: dict) -> dict:
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    failure = execution.get("entry_failure_diagnosis") or {}
    if failure.get("axes_schema_version") != "EFD_2.1_FOUR_INDEPENDENT_AXES_STOP_TOUCH_PROFILE":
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


def render_existing_html(source: str, html: str, profile: dict) -> str:
    panel = _extract_between(source, PANEL_START, PANEL_END)
    helpers = _extract_between(source, "function efdNum(value", EVENT_COLORS_MARKER)
    if RENDER_FUNCTION_MARKER not in helpers:
        raise ValueError("EFD render function is missing from the current source template.")

    # Replace or insert the EFD panel immediately before the Post-Entry path audit.
    if PANEL_START in html:
        old_start = html.find(PANEL_START)
        old_end = html.find(PANEL_END, old_start)
        if old_end < 0:
            raise ValueError("Existing EFD panel has no closing insertion boundary.")
        html = html[:old_start] + panel + html[old_end:]
    else:
        if PANEL_END not in html:
            raise ValueError("Replay HTML does not contain the Post-Entry panel boundary.")
        html = html.replace(PANEL_END, panel + PANEL_END, 1)

    # Attach the exact profile from the JSON to the existing chart data initializer.
    encoded = json.dumps(profile, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    if EFD_INIT_MARKER in html:
        start = html.find(EFD_INIT_MARKER)
        end = html.find(CHART_INIT_MARKER, start)
        if end < 0:
            raise ValueError("Existing EFD initializer is malformed.")
        html = html[:start] + EFD_INIT_MARKER + encoded + html[end:]
    else:
        if CHART_INIT_MARKER not in html:
            raise ValueError("Replay HTML chart initializer was not found.")
        html = html.replace(CHART_INIT_MARKER, EFD_INIT_MARKER + encoded + CHART_INIT_MARKER, 1)

    # Replace existing EFD helpers, or insert them after the chart summary assignment.
    if "function efdNum(value" in html:
        helper_start = html.find("function efdNum(value")
        helper_end = html.find(EVENT_COLORS_MARKER, helper_start)
        if helper_end < 0:
            raise ValueError("Existing EFD JavaScript block is incomplete.")
        html = html[:helper_start] + helpers + html[helper_end:]
    else:
        summary_start = html.find(SUMMARY_MARKER)
        if summary_start < 0:
            raise ValueError("Replay HTML summary initializer was not found.")
        statement_end = html.find(";", summary_start)
        line_end = html.find("\\n", statement_end)
        if statement_end < 0 or line_end < 0:
            raise ValueError("Could not locate the end of the summary initializer.")
        html = html[:line_end + 1] + helpers + html[line_end + 1:]

    # Keep the large existing chart payload and the report's case/event data intact.
    if "const D={" not in html:
        raise ValueError("Embedded chart data was unexpectedly removed.")
    if html.count('id="stopTouchSummary"') != 1:
        raise ValueError("Expected exactly one EFD Stop-touch summary panel.")
    if html.count("renderEfdStopTouchProfile();") != 1:
        raise ValueError("Expected exactly one EFD profile renderer call.")
    if encoded not in html:
        raise ValueError("EFD JSON profile was not embedded in the HTML.")
    return html


def main() -> None:
    source = SOURCE.read_text(encoding="utf-8-sig")
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8-sig"))
    html = REPORT_HTML.read_text(encoding="utf-8-sig")
    profile = build_efd_profile(report)
    rendered = render_existing_html(source, html, profile)
    REPORT_HTML.write_text(rendered, encoding="utf-8", newline="")

    behavior = profile["stop_touch_candle_behavior"]
    print(
        "EFD 2.1 HTML rendered from existing Replay JSON: "
        f"observations={behavior.get('stop_touch_candle_observation_count')}, "
        f"close_reclaim={behavior.get('close_reclaimed_stop_count')}/"
        f"{behavior.get('close_reclaim_observation_count')}, "
        f"stop_cases={profile.get('stop_case_count')}, "
        f"html_bytes={REPORT_HTML.stat().st_size}"
    )


if __name__ == "__main__":
    main()
