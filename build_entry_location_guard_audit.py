#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a no-lookahead, diagnostic-only Entry Location Guard audit from saved Replay artifacts.

The audit reconstructs complete UTC 4H candles from saved 15M OHLC rows, and only
uses 4H pivots that were confirmed by two right-hand 4H closes at or before each
candidate timestamp. Outcome labels are used only for retrospective cohort
comparisons. This module never changes Entry/SL/TP authority or Replay outcomes.
"""
from __future__ import annotations

import csv
import io
import json
import math
import statistics
from pathlib import Path
from html import escape

ROOT = Path(__file__).resolve().parent
REPORT_JSON = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.json"
REPORT_CSV = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY.csv"
REPORT_HTML = ROOT / "binance_replay_reports" / "BTCUSDT_LATEST_REPLAY_CHART.html"

SCHEMA = "ENTRY_LOCATION_GUARD_SHADOW_AUDIT_1.0"
M15_MS = 15 * 60 * 1000
H4_MS = 4 * 60 * 60 * 1000
PIVOT_LEFT = 2
PIVOT_RIGHT = 2
THRESHOLDS_ATR = (0.50, 0.75, 1.00, 1.50)
DEFAULT_RESEARCH_THRESHOLD_ATR = 0.75

OUTCOME_ORDER = (
    "TP2_REACHED_AFTER_TP1",
    "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
    "TP1_THEN_STOP_BEFORE_TP2",
    "STOP_BEFORE_TP1",
    "ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL_WITHIN_HORIZON",
    "ENTRY_AND_STOP_SAME_CANDLE_AMBIGUOUS",
)


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _integer(value):
    try:
        if value is None or str(value).strip() == "":
            return None
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None


def _read_csv_rows(csv_text):
    return list(csv.DictReader(io.StringIO(str(csv_text or "").lstrip("\ufeff"))))


def _build_complete_4h_bars(csv_rows):
    """Aggregate only exact, complete 16-candle UTC 4H buckets from 15M rows."""
    buckets = {}
    valid_15m_count = 0
    rejected_15m_count = 0
    for row in csv_rows:
        close_ms = _integer(row.get("close_time_ms"))
        open_price = _number(row.get("replay_open"))
        high = _number(row.get("replay_high"))
        low = _number(row.get("replay_low"))
        close = _number(row.get("replay_close"))
        if close_ms is None or None in (open_price, high, low, close):
            rejected_15m_count += 1
            continue
        open_ms = close_ms + 1 - M15_MS
        if (
            open_ms < 0
            or min(open_price, high, low, close) <= 0
            or high < max(open_price, close, low)
            or low > min(open_price, close)
        ):
            rejected_15m_count += 1
            continue
        bucket_start = (open_ms // H4_MS) * H4_MS
        buckets.setdefault(bucket_start, []).append({
            "open_time_ms": open_ms,
            "close_time_ms": close_ms,
            "open": open_price,
            "high": high,
            "low": low,
            "close": close,
        })
        valid_15m_count += 1

    bars = []
    incomplete_bucket_count = 0
    for bucket_start, items in sorted(buckets.items()):
        items.sort(key=lambda item: item["open_time_ms"])
        if len(items) != 16:
            incomplete_bucket_count += 1
            continue
        complete = all(
            item["open_time_ms"] == bucket_start + index * M15_MS
            and item["close_time_ms"] == bucket_start + (index + 1) * M15_MS - 1
            for index, item in enumerate(items)
        )
        if not complete:
            incomplete_bucket_count += 1
            continue
        bars.append({
            "open_time_ms": bucket_start,
            "close_time_ms": bucket_start + H4_MS - 1,
            "open": items[0]["open"],
            "high": max(item["high"] for item in items),
            "low": min(item["low"] for item in items),
            "close": items[-1]["close"],
            "source_15m_candle_count": 16,
        })

    return bars, {
        "valid_15m_row_count": valid_15m_count,
        "rejected_15m_row_count": rejected_15m_count,
        "raw_4h_bucket_count": len(buckets),
        "complete_4h_bar_count": len(bars),
        "incomplete_4h_bucket_count": incomplete_bucket_count,
    }


def _atr(bars, period=14):
    if len(bars) < 2:
        return None
    true_ranges = []
    for index, bar in enumerate(bars):
        previous_close = bars[index - 1]["close"] if index else bar["close"]
        true_ranges.append(max(
            bar["high"] - bar["low"],
            abs(bar["high"] - previous_close),
            abs(bar["low"] - previous_close),
        ))
    sample = true_ranges[-min(period, len(true_ranges)):]
    return sum(sample) / len(sample) if sample else None


def _confirmed_pivots(bars, left=PIVOT_LEFT, right=PIVOT_RIGHT):
    """Return pivots whose full left/right window is inside the supplied closed bars."""
    highs, lows = [], []
    if len(bars) < left + right + 1:
        return highs, lows
    for index in range(left, len(bars) - right):
        current = bars[index]
        window = bars[index - left:index + right + 1]
        confirmed_at = bars[index + right]["close_time_ms"]
        if all(
            current["high"] > item["high"]
            for offset, item in enumerate(window) if offset != left
        ):
            highs.append({
                "index": index,
                "price": current["high"],
                "pivot_time_ms": current["close_time_ms"],
                "confirmed_at_ms": confirmed_at,
            })
        if all(
            current["low"] < item["low"]
            for offset, item in enumerate(window) if offset != left
        ):
            lows.append({
                "index": index,
                "price": current["low"],
                "pivot_time_ms": current["close_time_ms"],
                "confirmed_at_ms": confirmed_at,
            })
    return highs, lows


def _entry_location_profile(bars, side, candidate_price, candidate_time_ms):
    """Measure room to the nearest opposing 4H pivot known at candidate time."""
    side = str(side or "").strip().upper()
    price = _number(candidate_price)
    as_of_ms = _integer(candidate_time_ms)
    if side not in {"LONG", "SHORT"} or price is None or price <= 0 or as_of_ms is None:
        return {
            "status": "INSUFFICIENT_CANDIDATE_FIELDS",
            "state": "UNKNOWN",
            "side": side or "UNKNOWN",
            "distance_to_opposing_4h_swing_atr": None,
        }

    closed_bars = [
        bar for bar in bars
        if bar["close_time_ms"] <= as_of_ms
    ]
    if len(closed_bars) < PIVOT_LEFT + PIVOT_RIGHT + 1:
        return {
            "status": "INSUFFICIENT_4H_HISTORY",
            "state": "UNKNOWN",
            "side": side,
            "price": round(price, 8),
            "as_of_time_ms": as_of_ms,
            "closed_4h_bar_count": len(closed_bars),
            "distance_to_opposing_4h_swing_atr": None,
        }

    atr_4h = _atr(closed_bars)
    if atr_4h is None or atr_4h <= 0:
        return {
            "status": "INSUFFICIENT_4H_ATR",
            "state": "UNKNOWN",
            "side": side,
            "price": round(price, 8),
            "as_of_time_ms": as_of_ms,
            "closed_4h_bar_count": len(closed_bars),
            "distance_to_opposing_4h_swing_atr": None,
        }

    pivot_highs, pivot_lows = _confirmed_pivots(closed_bars)
    if side == "LONG":
        opposing = [pivot for pivot in pivot_highs if pivot["price"] > price]
        swing_type = "HIGH"
    else:
        opposing = [pivot for pivot in pivot_lows if pivot["price"] < price]
        swing_type = "LOW"

    nearest = min(opposing, key=lambda item: abs(item["price"] - price)) if opposing else None
    distance_atr = (
        abs(nearest["price"] - price) / atr_4h
        if nearest is not None else None
    )
    if distance_atr is None:
        state = "NO_CONFIRMED_OPPOSING_4H_SWING_IN_VIEW"
        status = "NO_CONFIRMED_OPPOSING_4H_SWING"
    elif distance_atr <= DEFAULT_RESEARCH_THRESHOLD_ATR:
        state = "AT_OPPOSING_4H_SWING_EXTREME"
        status = "READY"
    elif distance_atr <= 1.50:
        state = "NEAR_OPPOSING_4H_SWING_EXTREME"
        status = "READY"
    else:
        state = "ROOM_TO_OPPOSING_4H_SWING"
        status = "READY"

    return {
        "status": status,
        "state": state,
        "side": side,
        "price": round(price, 8),
        "as_of_time_ms": as_of_ms,
        "closed_4h_bar_count": len(closed_bars),
        "atr_4h": round(atr_4h, 8),
        "opposing_swing_type": swing_type,
        "opposing_swing_price": round(nearest["price"], 8) if nearest else None,
        "opposing_swing_pivot_time_ms": nearest["pivot_time_ms"] if nearest else None,
        "opposing_swing_confirmed_at_ms": nearest["confirmed_at_ms"] if nearest else None,
        "distance_to_opposing_4h_swing_atr": round(distance_atr, 6) if distance_atr is not None else None,
        "diagnostic_only": True,
        "uses_only_closed_4h_bars_as_of_candidate": True,
        "future_pivots_used": False,
    }


def _median(values):
    clean = [value for value in values if _number(value) is not None]
    return round(statistics.median(clean), 6) if clean else None


def _summarize_group(items):
    ready = [
        item for item in items
        if item["location"]["status"] == "READY"
        and item["location"].get("distance_to_opposing_4h_swing_atr") is not None
    ]
    distance_states = {}
    for item in items:
        state = item["location"].get("state") or "UNKNOWN"
        distance_states[state] = distance_states.get(state, 0) + 1
    return {
        "case_count": len(items),
        "ready_distance_count": len(ready),
        "unknown_or_no_pivot_count": len(items) - len(ready),
        "distance_state_counts": dict(sorted(distance_states.items())),
        "median_distance_atr": _median([
            item["location"]["distance_to_opposing_4h_swing_atr"] for item in ready
        ]),
        "threshold_sensitivity": {
            str(threshold): {
                "flagged_count": sum(
                    item["location"]["distance_to_opposing_4h_swing_atr"] <= threshold
                    for item in ready
                ),
                "ready_denominator": len(ready),
            }
            for threshold in THRESHOLDS_ATR
        },
    }


def build_entry_location_guard_audit(report, csv_text):
    summary = report.get("summary") or {}
    execution = summary.get("entry_decision_ohlc_execution_audit") or {}
    cases = execution.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("Replay execution cases must be a list.")

    csv_rows = _read_csv_rows(csv_text)
    if not csv_rows:
        return {
            "version": SCHEMA,
            "status": "UNAVAILABLE_NO_REPLAY_CSV_ROWS",
            "diagnostic_only": True,
            "decision_engine_v2_changed": False,
            "entry_stop_logic_changed": False,
            "case_count": len(cases),
            "matched_exact_candidate_rows": 0,
            "cases": [],
        }

    rows_by_key = {}
    for row in csv_rows:
        timestamp = _integer(row.get("close_time_ms"))
        setup_id = str(row.get("entry_decision_candidate_setup_id") or "").strip()
        if timestamp is None or not setup_id or setup_id in {"—", "-"}:
            continue
        rows_by_key.setdefault((timestamp, setup_id), []).append(row)

    bars, bar_coverage = _build_complete_4h_bars(csv_rows)
    audited_cases = []
    rejection_counts = {}
    engine_versions = {}
    for case in cases:
        setup_id = str(case.get("setup_id") or "").strip()
        candidate_time_ms = _integer(case.get("candidate_time_ms"))
        matches = rows_by_key.get((candidate_time_ms, setup_id), [])
        if len(matches) != 1:
            reason = "NO_EXACT_CSV_ROW" if not matches else "DUPLICATE_EXACT_CSV_ROWS"
            rejection_counts[reason] = rejection_counts.get(reason, 0) + 1
            continue

        row = matches[0]
        row_source = str(row.get("entry_decision_source") or "").strip().upper()
        row_side = str(row.get("entry_decision_side") or "").strip().upper()
        case_source = str(case.get("source") or "").strip().upper()
        case_side = str(case.get("side") or "").strip().upper()
        if row_source != case_source or row_side != case_side:
            rejection_counts["SOURCE_OR_SIDE_MISMATCH"] = rejection_counts.get("SOURCE_OR_SIDE_MISMATCH", 0) + 1
            continue

        candidate_price = _number(case.get("candidate_price"))
        row_price = _number(row.get("price"))
        if candidate_price is None or row_price is None or abs(candidate_price - row_price) > 1e-7:
            rejection_counts["CANDIDATE_PRICE_MISMATCH"] = rejection_counts.get("CANDIDATE_PRICE_MISMATCH", 0) + 1
            continue

        engine_version = str(row.get("decision_engine_v2_version") or "UNKNOWN").strip()
        engine_versions[engine_version] = engine_versions.get(engine_version, 0) + 1
        location = _entry_location_profile(
            bars, case_side, candidate_price, candidate_time_ms,
        )
        major_leg = str(row.get("structure_4h_active_major_leg_direction") or "").strip().upper()
        expected_direction = "BULLISH" if case_side == "LONG" else "BEARISH"
        major_leg_alignment = (
            "ALIGNED" if major_leg == expected_direction else
            "OPPOSED" if major_leg in {"BULLISH", "BEARISH"} else
            "UNKNOWN"
        )

        audited_cases.append({
            "setup_id": setup_id,
            "source": case_source,
            "side": case_side,
            "candidate_time_utc": case.get("candidate_time_utc"),
            "candidate_time_ms": candidate_time_ms,
            "candidate_price": round(candidate_price, 8),
            "outcome": str(case.get("outcome") or "UNKNOWN"),
            "major_4h_leg_direction": major_leg or "UNKNOWN",
            "major_4h_leg_alignment": major_leg_alignment,
            "location": location,
            "outcome_used_as_predictor": False,
            "candidate_snapshot_join": "EXACT_SETUP_ID_AND_CANDIDATE_CLOSE_TIME",
            "candidate_snapshot_engine_version": engine_version,
        })

    expected_cases = len(cases)
    exact_match_count = len(audited_cases)
    outcome_labels = sorted({item["outcome"] for item in audited_cases})
    by_outcome = {
        label: _summarize_group([item for item in audited_cases if item["outcome"] == label])
        for label in outcome_labels
    }
    by_side = {
        side: _summarize_group([item for item in audited_cases if item["side"] == side])
        for side in ("LONG", "SHORT")
        if any(item["side"] == side for item in audited_cases)
    }
    by_source_side_outcome = {}
    grouped = {}
    for item in audited_cases:
        key = "|".join((item["source"], item["side"], item["outcome"]))
        grouped.setdefault(key, []).append(item)
    for key, items in sorted(grouped.items()):
        by_source_side_outcome[key] = _summarize_group(items)

    threshold_impact = {}
    for threshold in THRESHOLDS_ATR:
        per_outcome = {}
        for outcome in OUTCOME_ORDER:
            cohort = [item for item in audited_cases if item["outcome"] == outcome]
            known = [
                item for item in cohort
                if item["location"]["status"] == "READY"
                and item["location"].get("distance_to_opposing_4h_swing_atr") is not None
            ]
            flagged = [
                item for item in known
                if item["location"]["distance_to_opposing_4h_swing_atr"] <= threshold
            ]
            per_outcome[outcome] = {
                "total_cases": len(cohort),
                "known_distance_cases": len(known),
                "hypothetically_flagged_count": len(flagged),
                "hypothetically_retained_known_count": len(known) - len(flagged),
                "unknown_or_no_pivot_count": len(cohort) - len(known),
                "flagged_pct_of_known": round(100.0 * len(flagged) / len(known), 2) if known else None,
            }
        threshold_impact[str(threshold)] = {
            "threshold_atr": threshold,
            "unknown_policy": "KEEP_ELIGIBLE_DO_NOT_BLOCK",
            "by_outcome": per_outcome,
        }

    metadata = report.get("metadata") or {}
    metadata_version = str(metadata.get("decision_engine_version") or "UNKNOWN")
    version_mismatch = bool(
        engine_versions
        and (len(engine_versions) != 1 or metadata_version not in engine_versions)
    )
    status = "READY" if exact_match_count == expected_cases and expected_cases > 0 else (
        "PARTIAL_EXACT_CANDIDATE_JOIN" if exact_match_count else "UNAVAILABLE_NO_MATCHED_CASES"
    )

    return {
        "version": SCHEMA,
        "status": status,
        "diagnostic_only": True,
        "shadow_only": True,
        "replay_engine_rerun": False,
        "decision_engine_v2_changed": False,
        "entry_stop_logic_changed": False,
        "entry_sl_tp_authority_changed": False,
        "unit_of_analysis": "ONE_UNIQUE_V2_EXECUTION_CASE_MATCHED_TO_EXACT_CANDIDATE_15M_CLOSE",
        "distance_definition": (
            "LONG measures to the nearest confirmed 4H swing HIGH above candidate price; "
            "SHORT measures to the nearest confirmed 4H swing LOW below candidate price. "
            "Distance is divided by the as-of 4H ATR."
        ),
        "pivot_confirmation_policy": (
            "Only complete UTC 4H candles composed of exactly sixteen consecutive 15M candles are used. "
            "A 4H pivot requires two left and two right closed 4H candles; its confirmation close must "
            "be at or before the candidate timestamp. An unfinished 4H candle and every future pivot are excluded."
        ),
        "candidate_price_policy": (
            "The candidate-time closed 15M price is used, not the later estimated fill price. "
            "This keeps the location feature aligned to the time the candidate was created."
        ),
        "candidate_snapshot_join_policy": (
            "Each execution case is joined to exactly one saved CSV row by setup_id and candidate close timestamp, "
            "then checked for matching source, side and candidate price."
        ),
        "case_count": expected_cases,
        "matched_exact_candidate_rows": exact_match_count,
        "rejected_candidate_rows": rejection_counts,
        "candidate_row_engine_version_counts": engine_versions,
        "report_metadata_engine_version": metadata_version,
        "candidate_row_engine_version_metadata_mismatch": version_mismatch,
        "ohlc_coverage": bar_coverage,
        "complete_4h_bar_count": len(bars),
        "by_outcome": by_outcome,
        "by_side": by_side,
        "by_source_side_outcome": by_source_side_outcome,
        "threshold_impact": threshold_impact,
        "research_threshold_atr": DEFAULT_RESEARCH_THRESHOLD_ATR,
        "hard_gate_promoted": False,
        "guard_action": "DIAGNOSTIC_FLAG_ONLY_NO_ENTRY_VETO_OR_PRIORITY_CHANGE",
        "unknown_or_no_pivot_policy": "KEEP_ELIGIBLE_DO_NOT_BLOCK",
        "limitations": [
            "The comparison uses one saved Replay window and is not independent out-of-sample validation.",
            "Entry/TP/Stop outcomes are estimated OHLC-touch labels, not verified Binance fills or PnL.",
            "The report metadata engine version is compared with the engine version recorded on each exact candidate CSV row; a mismatch means the saved candidate timeline was not generated by the metadata version.",
            "Distance to an opposing swing is only one location feature. A nearby target pivot can still be crossed during strong continuation, so it must not be used as a universal hard veto.",
        ],
        "interpretation": (
            "This audit tests whether a simple opposing-4H-swing distance is safe as a top/bottom guard. "
            "Threshold impact is hypothetical and retrospective; no candidate is actually blocked, reprioritized or changed."
        ),
        "cases": audited_cases,
    }


def _fmt(value, digits=1):
    return "—" if value is None else f"{value:.{digits}f}"


def render_html_panel(audit):
    start = "<!-- ENTRY LOCATION GUARD SHADOW AUDIT START -->"
    end = "<!-- ENTRY LOCATION GUARD SHADOW AUDIT END -->"
    rows = []
    for outcome in OUTCOME_ORDER:
        item = (audit.get("by_outcome") or {}).get(outcome)
        if not item:
            continue
        threshold = (audit.get("threshold_impact") or {}).get(str(DEFAULT_RESEARCH_THRESHOLD_ATR), {}).get("by_outcome", {}).get(outcome, {})
        rows.append(
            "<tr>"
            f"<td>{escape(outcome)}</td>"
            f"<td>{item.get('case_count', 0)}</td>"
            f"<td>{item.get('ready_distance_count', 0)}</td>"
            f"<td>{threshold.get('hypothetically_flagged_count', 0)}</td>"
            f"<td>{_fmt(item.get('median_distance_atr'), 2)}</td>"
            "</tr>"
        )

    threshold_rows = []
    for threshold in THRESHOLDS_ATR:
        impact = (audit.get("threshold_impact") or {}).get(str(threshold), {}).get("by_outcome", {})
        tp2 = impact.get("TP2_REACHED_AFTER_TP1", {})
        stop = impact.get("STOP_BEFORE_TP1", {})
        threshold_rows.append(
            "<tr>"
            f"<td>{threshold:.2f} ATR</td>"
            f"<td>{tp2.get('hypothetically_flagged_count', 0)}/{tp2.get('known_distance_cases', 0)}</td>"
            f"<td>{stop.get('hypothetically_flagged_count', 0)}/{stop.get('known_distance_cases', 0)}</td>"
            "</tr>"
        )

    mismatch = audit.get("candidate_row_engine_version_metadata_mismatch")
    mismatch_text = (
        "WARNING: report metadata version and candidate-row engine versions differ."
        if mismatch else "Candidate-row engine version matches report metadata."
    )
    exact = audit.get("matched_exact_candidate_rows", 0)
    count = audit.get("case_count", 0)
    panel = f"""
{start}
<div class="panel" id="entryLocationGuardShadowAudit">
  <h2>Entry location guard · ENTRY_LOCATION_GUARD_SHADOW_AUDIT_1.0</h2>
  <p><strong>{exact}/{count}</strong> execution cases joined to the exact candidate-time CSV row.
  Complete UTC 4H bars: <strong>{audit.get('complete_4h_bar_count', 0)}</strong>.
  <strong>{escape(mismatch_text)}</strong></p>
  <p>LONG distance = nearest confirmed 4H HIGH above candidate price; SHORT distance = nearest confirmed 4H LOW below candidate price.
  Pivots use two right-hand closed 4H candles. Unknown/no-pivot cases stay eligible.</p>
  <table>
    <thead><tr><th>Outcome cohort</th><th>Cases</th><th>Known distance</th><th>Would flag at 0.75 ATR</th><th>Median distance (ATR)</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  <h3>Hypothetical threshold sensitivity</h3>
  <table>
    <thead><tr><th>Threshold</th><th>TP2 cases flagged / known</th><th>Stop-before-TP1 flagged / known</th></tr></thead>
    <tbody>{''.join(threshold_rows)}</tbody>
  </table>
  <p><strong>Authority: SHADOW ONLY.</strong> No Entry, SL, TP, eligibility or priority is changed. A universal distance veto is not promoted; it can filter successful TP2 continuation setups as well as poor entries.</p>
</div>
{end}
"""
    if not audit.get("by_outcome"):
        panel = f"""
{start}
<div class="panel" id="entryLocationGuardShadowAudit">
  <h2>Entry location guard · ENTRY_LOCATION_GUARD_SHADOW_AUDIT_1.0</h2>
  <p>Audit status: {escape(str(audit.get('status') or 'UNAVAILABLE'))}. No candidates were changed.</p>
</div>
{end}
"""
    return panel


def _write_json(path, report):
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_html_panel(path, audit):
    if not path.exists():
        return False
    html = path.read_text(encoding="utf-8-sig")
    panel = render_html_panel(audit)
    start = "<!-- ENTRY LOCATION GUARD SHADOW AUDIT START -->"
    end = "<!-- ENTRY LOCATION GUARD SHADOW AUDIT END -->"
    if start in html and end in html:
        before, remainder = html.split(start, 1)
        _, after = remainder.split(end, 1)
        html = before + panel + after
    elif "</body>" in html:
        html = html.replace("</body>", panel + "\n</body>", 1)
    else:
        html += "\n" + panel
    path.write_text(html, encoding="utf-8")
    return True


def run_self_tests():
    # A pivot is not visible until both right-hand 4H candles have closed.
    synthetic = []
    highs = [105, 110, 120, 111, 108, 107, 106]
    lows = [95, 96, 97, 98, 96, 95, 94]
    for index, (high, low) in enumerate(zip(highs, lows)):
        synthetic.append({
            "open_time_ms": index * H4_MS,
            "close_time_ms": (index + 1) * H4_MS - 1,
            "open": 100.0,
            "high": high,
            "low": low,
            "close": 100.0,
        })
    before_confirmation = _entry_location_profile(
        synthetic, "LONG", 110.0, synthetic[3]["close_time_ms"],
    )
    after_confirmation = _entry_location_profile(
        synthetic, "LONG", 110.0, synthetic[4]["close_time_ms"],
    )
    assert before_confirmation["status"] == "INSUFFICIENT_4H_HISTORY"
    assert before_confirmation["distance_to_opposing_4h_swing_atr"] is None
    assert after_confirmation["status"] == "READY"
    assert after_confirmation["opposing_swing_price"] == 120
    assert after_confirmation["future_pivots_used"] is False

    # Incomplete 4H buckets must never be promoted into structural bars.
    csv_rows = []
    start = 0
    for index in range(16):
        open_ms = start + index * M15_MS
        csv_rows.append({
            "close_time_ms": str(open_ms + M15_MS - 1),
            "replay_open": "100",
            "replay_high": "101",
            "replay_low": "99",
            "replay_close": "100",
        })
    csv_rows.extend([
        {
            "close_time_ms": str(H4_MS + M15_MS - 1),
            "replay_open": "100",
            "replay_high": "101",
            "replay_low": "99",
            "replay_close": "100",
        }
    ])
    bars, coverage = _build_complete_4h_bars(csv_rows)
    assert len(bars) == 1
    assert coverage["incomplete_4h_bucket_count"] == 1
    assert bars[0]["close_time_ms"] == H4_MS - 1

    # A diagnostic flag is not an execution veto: the audit exposes no authority switch.
    profile = _entry_location_profile(synthetic, "LONG", 119.0, synthetic[4]["close_time_ms"])
    assert profile["diagnostic_only"] is True
    assert profile["uses_only_closed_4h_bars_as_of_candidate"] is True
    print("Entry Location Guard shadow audit self-tests: PASS")


def main():
    import sys
    if "--self-test" in sys.argv:
        run_self_tests()
        return
    if not REPORT_JSON.exists() or not REPORT_CSV.exists():
        raise FileNotFoundError("Latest Replay JSON/CSV is missing; cannot build Entry Location audit.")
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8-sig"))
    csv_text = REPORT_CSV.read_text(encoding="utf-8-sig")
    audit = build_entry_location_guard_audit(report, csv_text)
    report.setdefault("summary", {})["entry_location_guard_shadow_audit"] = audit
    report.setdefault("research_audits", {})["entry_location_guard_shadow_audit"] = audit
    derived = report.setdefault("metadata", {}).setdefault("derived_replay_audits", {})
    derived["entry_location_guard_shadow_audit"] = {
        "version": SCHEMA,
        "method": "EXACT_CANDIDATE_CSV_JOIN_PLUS_AS_OF_CONFIRMED_4H_SWING_DISTANCE",
        "replay_engine_rerun": False,
        "entry_stop_logic_changed": False,
        "decision_engine_v2_changed": False,
        "status": audit.get("status"),
        "case_count": audit.get("case_count", 0),
        "matched_exact_candidate_rows": audit.get("matched_exact_candidate_rows", 0),
        "complete_4h_bar_count": audit.get("complete_4h_bar_count", 0),
        "candidate_row_engine_version_metadata_mismatch": audit.get(
            "candidate_row_engine_version_metadata_mismatch"
        ),
        "hard_gate_promoted": False,
    }
    _write_json(REPORT_JSON, report)
    _write_html_panel(REPORT_HTML, audit)
    print(
        "Entry Location Guard shadow audit: "
        f"{audit.get('status')} · {audit.get('matched_exact_candidate_rows')}/"
        f"{audit.get('case_count')} exact candidate rows · "
        f"{audit.get('complete_4h_bar_count')} complete 4H bars · no Entry/SL/TP changes"
    )


if __name__ == "__main__":
    main()
