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


def build_panel(audit: dict) -> str:
    edge = audit.get("outcomes_by_far_edge") or {}
    diagnosis = audit.get("stop_diagnosis_detail") or {}

    def cell(value: Any) -> str:
        if value is None:
            return "—"
        if isinstance(value, float):
            return f"{value:.2f}"
        return html.escape(str(value))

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
    total_open = audit.get("entry_open_inside_zone_count", 0)
    total_touch = audit.get("entry_zone_touched_count", 0)
    far_count = audit.get("far_edge_touched_count", 0)
    nofar_count = audit.get("far_edge_not_touched_count", 0)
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
        "<h3>Stop-before-TP1 diagnosis · " + cell(audit.get("stop_case_count")) + " cases</h3>",
        '<div class="tablewrap"><table><thead><tr><th>Diagnosis</th><th>Cases</th><th>Far edge touched</th><th>Not touched</th><th>Median MFE before Stop (R)</th><th>Median TP1 progress before Stop</th><th>TP1 after Stop</th></tr></thead><tbody>',
        "".join(diagnosis_rows),
        "</tbody></table></div>",
        "<p><b>Interpretation:</b> Entry fill-price assumptions can alter risk multiples and any PnL estimate, "
        "but cannot by themselves explain the saved Stop/TP1 touch labels: those labels use the plan's fixed "
        "Stop and TP1 price levels against later 1M candles. These are OHLC proxies, not verified fills.</p>",
        "<p>" + html.escape(str(audit.get("scope_note") or "")) + "</p>",
        "</section>",
        PANEL_END,
    ])


def enrich_html(path: Path, audit: dict) -> None:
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
                            "post_stop_tp1_reached": False},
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
    assert audit["entry_zone_touched_count"] == 2
    assert audit["entry_open_inside_zone_count"] == 2
    assert audit["far_edge_touched_count"] == 1
    assert audit["far_edge_not_touched_count"] == 1
    assert audit["outcomes_by_far_edge"]["FAR_EDGE_NOT_TOUCHED"]["stop_before_tp1_count"] == 1
    assert audit["outcomes_by_far_edge"]["FAR_EDGE_TOUCHED"]["tp1_reached_count"] == 1
    assert audit["stop_diagnosis_counts"]["LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE"] == 1
    assert abs(audit["outcomes_by_far_edge"]["FAR_EDGE_NOT_TOUCHED"]["median_adverse_fill_vs_open_bps"] - round(0.5 / 100.5 * 10000.0, 6)) < 1e-12
    assert audit["outcomes_by_far_edge"]["FAR_EDGE_NOT_TOUCHED"]["median_rr1_at_estimated_fill"] == 1.5
    assert audit["outcomes_by_far_edge"]["FAR_EDGE_NOT_TOUCHED"]["median_rr1_at_touch_candle_open_proxy"] == round(9.5 / 5.5, 6)
    assert "Far-edge touch is a separate price-path observation" in build_panel(audit)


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
    report.setdefault("summary", {})["entry_execution_diagnostics_audit"] = audit
    report.setdefault("research_audits", {})["entry_execution_diagnostics_audit"] = audit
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
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    enrich_html(REPORT_HTML, audit)
    print(
        "Entry execution diagnostics: "
        + f"{audit['case_count']} cases, {audit['stop_case_count']} Stop cases, "
        + f"{audit['far_edge_touched_count']} far-edge touched, "
        + f"{audit['far_edge_not_touched_count']} not touched."
    )


if __name__ == "__main__":
    main()
