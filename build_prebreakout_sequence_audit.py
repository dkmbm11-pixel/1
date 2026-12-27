#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline audit of the chronological 1M range-close -> 3 closes -> 15M acceptance path."""
import argparse
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_INPUT = Path("local_replay_reports/BTCUSDT_PREBREAKOUT_WATCH_1M_AUDIT.json")
DEFAULT_OUTPUT = Path("local_replay_reports/BTCUSDT_PREBREAKOUT_SEQUENCE_AUDIT.json")
MINUTE_MS = 60_000
WINDOWS = (15, 30, 60)


def _int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return None if isinstance(value, float) and value != result else result


def _minutes(start, end):
    return round((end - start) / MINUTE_MS, 6) if start is not None and end is not None else None


def _utc(value):
    return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat(timespec="milliseconds") if value is not None else None


def _median(values):
    values = [float(x) for x in values if isinstance(x, (int, float))]
    return round(statistics.median(values), 6) if values else None


def _execution_stage_stats(rows, stage_name):
    available=[row["milestone_execution"][stage_name] for row in rows if isinstance(row.get("milestone_execution"),dict) and isinstance(row["milestone_execution"].get(stage_name),dict)]
    if not available:
        return {"data_available":False,"attempted_milestone_count":None,"executable_entry_count":None,"no_next_1m_candle_count":None,"median_entry_price":None,"horizons":{}}
    attempted=[x for x in available if x.get("status")!="NOT_REACHED"]
    executable=[x for x in available if x.get("status")=="EXECUTABLE_NEXT_1M_OPEN" and isinstance(x.get("entry_open_price"),(int,float))]
    horizons={}
    for label in ("4h","12h","24h"):
        complete=[x.get("horizon_outcomes",{}).get(label,{}) for x in executable if isinstance(x.get("horizon_outcomes"),dict) and x.get("horizon_outcomes",{}).get(label,{}).get("complete") is True]
        quality=[x for x in complete if isinstance(x.get("directional_mfe_pct"),(int,float)) and isinstance(x.get("directional_mae_pct"),(int,float)) and x["directional_mfe_pct"]>=1.0 and x["directional_mae_pct"]<=0.5]
        horizons[label]={"complete_windows":len(complete),"median_directional_mfe_pct":_median([x.get("directional_mfe_pct") for x in complete]),"median_directional_mae_pct":_median([x.get("directional_mae_pct") for x in complete]),"median_directional_close_return_pct":_median([x.get("directional_close_return_pct") for x in complete]),"mfe_ge_1pct_mae_le_0_5pct_count":len(quality),"mfe_ge_1pct_mae_le_0_5pct_rate":round(len(quality)/len(complete),6) if complete else None}
    return {"data_available":True,"attempted_milestone_count":len(attempted),"executable_entry_count":len(executable),"no_next_1m_candle_count":sum(x.get("status")=="NO_NEXT_1M_CANDLE_AT_EXECUTION" for x in available),"median_entry_price":_median([x.get("entry_open_price") for x in executable]),"entry_policy":"Next eligible 1M open strictly after the trigger candle close; no same-candle fills.","horizons":horizons}


def _stats(rows):
    valid = [x for x in rows if x["direction_valid"]]
    ordered = [x for x in valid if x["ordered_sequence"]]

    def vals(key):
        return [x[key] for x in valid if isinstance(x[key], (int, float)) and x[key] >= 0]

    def within(key, minutes):
        return sum(isinstance(x[key], (int, float)) and 0 <= x[key] <= minutes for x in valid)

    h4 = [x["watch_start_outcomes"].get("4h", {}) for x in valid]
    h4 = [x for x in h4 if x.get("complete")]
    h24 = [x["watch_start_outcomes"].get("24h", {}) for x in valid]
    h24 = [x for x in h24 if x.get("complete")]
    quality = [x for x in h4 if isinstance(x.get("directional_mfe_pct"), (int, float))
               and isinstance(x.get("directional_mae_pct"), (int, float))
               and x["directional_mfe_pct"] >= 1.0 and x["directional_mae_pct"] <= 0.5]
    retests = [x for x in rows if x["retest_relation"] != "NOT_OBSERVED_OR_NOT_COMPARABLE"]
    return {
        "watch_count": len(rows),
        "direction_valid_watch_count": len(valid),
        "first_1m_range_close_count": sum(x["first_1m_range_close_minutes"] is not None for x in valid),
        "three_consecutive_1m_closes_count": sum(x["three_1m_closes_minutes"] is not None for x in valid),
        "first_15m_acceptance_count": sum(x["first_15m_acceptance_minutes"] is not None for x in valid),
        "close_then_three_closes_count": sum(x["close_precedes_three_closes"] for x in valid),
        "three_closes_then_15m_acceptance_count": sum(x["three_closes_precede_15m_acceptance"] for x in valid),
        "ordered_sequence_count": len(ordered),
        "stage_latency_median_minutes": {
            "first_1m_range_close": _median(vals("first_1m_range_close_minutes")),
            "three_consecutive_1m_closes": _median(vals("three_1m_closes_minutes")),
            "first_15m_acceptance": _median(vals("first_15m_acceptance_minutes")),
            "close_to_three_closes": _median(vals("minutes_close_to_three_closes")),
            "three_closes_to_15m_acceptance": _median(vals("minutes_three_closes_to_15m_acceptance")),
            "ordered_full_sequence": _median([x["first_15m_acceptance_minutes"] for x in ordered]),
        },
        "ordered_full_sequence_within_minutes": {
            str(w): sum(x["ordered_sequence"] and x["first_15m_acceptance_minutes"] <= w for x in valid)
            for w in WINDOWS
        },
        "milestones_within_minutes_of_watch_start": {
            str(w): {
                "first_1m_range_close": within("first_1m_range_close_minutes", w),
                "three_consecutive_1m_closes": within("three_1m_closes_minutes", w),
            } for w in WINDOWS
        },
        "first_retest_relative_to_three_closes": {
            "observed": len(retests),
            "before_three_closes": sum(x["retest_relation"] == "BEFORE_THREE_CLOSES" for x in retests),
            "after_three_closes": sum(x["retest_relation"] == "AFTER_THREE_CLOSES" for x in retests),
            "accepted_close_outside": sum(x.get("first_retest_status") == "ACCEPTED_CLOSE_OUTSIDE" for x in rows),
            "failed_close_back_inside": sum(x.get("first_retest_status") == "FAILED_CLOSE_BACK_INSIDE" for x in rows),
            "accepted_after_three_closes": sum(x["retest_relation"] == "AFTER_THREE_CLOSES" and x.get("first_retest_status") == "ACCEPTED_CLOSE_OUTSIDE" for x in rows),
        },
        "watch_start_price_context_not_sequence_entry": {
            "4h_complete_directional_windows": len(h4),
            "4h_median_mfe_pct": _median([x.get("directional_mfe_pct") for x in h4]),
            "4h_median_mae_pct": _median([x.get("directional_mae_pct") for x in h4]),
            "4h_median_close_return_pct": _median([x.get("directional_close_return_pct") for x in h4]),
            "4h_quality_proxy_count": len(quality),
            "4h_quality_proxy_rate": round(len(quality) / len(h4), 6) if h4 else None,
            "4h_quality_proxy_definition": "directional MFE >= 1.0% and MAE <= 0.5%; diagnostic only",
            "24h_complete_directional_windows": len(h24),
            "24h_median_close_return_pct": _median([x.get("directional_close_return_pct") for x in h24]),
            "anchor": "All price outcomes start at the next 1M open after the first Watch 15M bar, not at a later sequence milestone.",
        },
        "executable_milestone_execution": {
            "available_watch_rows": sum(isinstance(x.get("milestone_execution"),dict) for x in valid),
            "available": any(isinstance(x.get("milestone_execution"),dict) for x in valid),
            "reason_unavailable": None if any(isinstance(x.get("milestone_execution"),dict) for x in valid) else "Input report predates milestone execution fields; rerun RUN_PREBREAKOUT_WATCH_1M_AUDIT_LOCAL.bat after updating.",
            "stages": {stage:_execution_stage_stats(valid,stage) for stage in ("first_1m_range_close","three_consecutive_1m_closes","first_15m_acceptance")},
        },
    }


def analyze_report(source):
    if not isinstance(source, dict) or source.get("schema_version") != "1.0":
        raise ValueError("Expected schema_version 1.0 Pre-Breakout Watch 1M audit.")
    if source.get("post_cutoff_market_candles_used") is not False:
        raise ValueError("Input does not confirm no-post-cutoff data.")
    cutoff, watches = source.get("data_cutoff_utc"), source.get("watch_records")
    if not isinstance(cutoff, str) or not cutoff or not isinstance(watches, list):
        raise ValueError("Input is missing data cutoff or watch_records.")

    seen, rows = set(), []
    for watch in watches:
        if not isinstance(watch, dict):
            raise ValueError("Watch record must be an object.")
        wid = str(watch.get("watch_id") or "").strip()
        if not wid or wid in seen:
            raise ValueError(f"Missing or duplicate Watch ID: {wid!r}")
        seen.add(wid)
        signal = _int(watch.get("signal_close_time_ms"))
        if signal is None:
            raise ValueError(f"{wid}: invalid signal close timestamp.")
        direction = str(watch.get("direction") or "UNRESOLVED").upper()
        directional = direction in {"BULLISH", "BEARISH"}
        path = watch.get("range_path") if isinstance(watch.get("range_path"), dict) else {}
        close = _int(path.get("first_close_beyond_time_ms"))
        triple = _int(path.get("first_three_consecutive_1m_closes_beyond_time_ms"))
        accept = _int(watch.get("first_15m_close_acceptance_beyond_frozen_range_time_ms"))
        retest = _int(path.get("first_retest_time_ms"))

        close_after = close is not None and close > signal
        triple_after_close = close is not None and triple is not None and triple > close
        accept_after = accept is not None and accept > signal
        triple_before_accept = triple is not None and accept is not None and triple < accept
        ordered = bool(directional and close_after and triple_after_close and accept_after and triple_before_accept)

        if not directional:
            classification = "UNRESOLVED_DIRECTION"
        elif close is None:
            classification = "NO_1M_RANGE_CLOSE"
        elif not close_after:
            classification = "INVALID_1M_RANGE_CLOSE_TIME"
        elif triple is None:
            classification = "NO_THREE_CONSECUTIVE_1M_CLOSES"
        elif not triple_after_close:
            classification = "THREE_CLOSES_NOT_AFTER_FIRST_RANGE_CLOSE"
        elif accept is None:
            classification = "NO_15M_ACCEPTANCE"
        elif not accept_after:
            classification = "INVALID_15M_ACCEPTANCE_TIME"
        elif not triple_before_accept:
            classification = "15M_ACCEPTANCE_NOT_AFTER_THREE_CLOSES"
        else:
            classification = "ORDERED_1M_CLOSE_THREE_CLOSES_15M_ACCEPTANCE"

        relation = "NOT_OBSERVED_OR_NOT_COMPARABLE"
        if retest is not None and triple is not None:
            relation = "BEFORE_THREE_CLOSES" if retest < triple else ("AFTER_THREE_CLOSES" if retest > triple else "SAME_CLOSE_TIMESTAMP")
        outcomes = watch.get("outcomes_from_next_1m_open")
        outcomes = outcomes if isinstance(outcomes, dict) else {}
        rows.append({
            "watch_id": wid,
            "signal_close_time_utc": watch.get("signal_close_time_utc"),
            "direction": direction,
            "direction_valid": directional,
            "initial_tier": watch.get("initial_tier"),
            "start_score": watch.get("start_score"),
            "retrospective_direct_match": bool(watch.get("retrospective_direct_match")),
            "first_1m_range_close_time_utc": _utc(close),
            "three_consecutive_1m_closes_time_utc": _utc(triple),
            "first_15m_acceptance_time_utc": _utc(accept),
            "first_1m_range_close_minutes": _minutes(signal, close),
            "three_1m_closes_minutes": _minutes(signal, triple),
            "first_15m_acceptance_minutes": _minutes(signal, accept),
            "minutes_close_to_three_closes": _minutes(close, triple),
            "minutes_three_closes_to_15m_acceptance": _minutes(triple, accept),
            "close_precedes_three_closes": bool(close_after and triple_after_close),
            "three_closes_precede_15m_acceptance": bool(accept_after and triple_before_accept),
            "ordered_sequence": ordered,
            "sequence_classification": classification,
            "first_retest_time_utc": _utc(retest),
            "first_retest_status": path.get("first_retest_status"),
            "retest_relation": relation,
            "micro_break_attempt_count": watch.get("micro_break_attempt_count"),
            "micro_reclaim_count": watch.get("micro_reclaim_count"),
            "milestone_execution": watch.get("milestone_execution") if isinstance(watch.get("milestone_execution"),dict) else None,
            "watch_start_outcomes": {k: outcomes.get(k, {}) for k in ("4h", "12h", "24h")},
        })

    direct = [x for x in rows if x["retrospective_direct_match"]]
    non_direct = [x for x in rows if not x["retrospective_direct_match"]]
    source_meta = source.get("source") if isinstance(source.get("source"), dict) else {}
    milestone_execution_available = any(isinstance(x.get("milestone_execution"),dict) for x in rows)
    return {
        "schema_version": "1.0",
        "purpose": "Offline chronology funnel audit: 1M frozen-range close -> three consecutive 1M closes outside -> later 15M acceptance.",
        "symbol": source.get("symbol", "BTCUSDT"),
        "market": source.get("market"),
        "data_cutoff_utc": cutoff,
        "post_cutoff_market_candles_used": False,
        "input_report": {
            "filename": "BTCUSDT_PREBREAKOUT_WATCH_1M_AUDIT.json",
            "watch_count": len(watches),
            "replay_15m_rows": source_meta.get("replay_15m_rows"),
            "archive_1m_rows_loaded": source_meta.get("archive_1m_rows_loaded"),
            "archive_1m_coverage_start_utc": source_meta.get("archive_1m_coverage_start_utc"),
            "archive_1m_coverage_end_utc": source_meta.get("archive_1m_coverage_end_utc"),
            "milestone_execution_data_available": milestone_execution_available,
        },
        "sequence_definition": {
            "stage_1": "First closed 1M close beyond the frozen directional range edge recorded at Watch start.",
            "stage_2": "Three consecutive closed 1M candles close beyond the same frozen edge.",
            "stage_3": "A later Replay 15M close accepts beyond the same frozen edge.",
            "ordered_sequence": "signal close < first 1M range close < third consecutive 1M close < first 15M acceptance.",
            "fast_windows": "Completion within 15, 30, or 60 minutes from Watch-start signal close.",
            "retrospective_direct_match": "Post-hoc cohort split only; never used to define sequence classification.",
            "executable_entry": "Fill assumption is the next eligible 1M open after the decision candle closes; same-candle fills are prohibited.",
            "price_outcomes": "4h/12h/24h MFE, MAE and close return start from that next 1M open using subsequent 1M OHLC only.",
        },
        "summary": {
            "all_watches": _stats(rows),
            "retrospective_direct_match_watches": _stats(direct),
            "non_direct_match_watches": _stats(non_direct),
        },
        "limitations": [
            "Watch IDs may be consecutive observations of one move and are not independent trades.",
            "Direct-match is retrospective and unavailable as a predictor at Watch initiation.",
            *([] if milestone_execution_available else ["Input report predates executable milestone OHLC/next-open fields; rerun RUN_PREBREAKOUT_WATCH_1M_AUDIT_LOCAL.bat after updating to compute stage entries and returns."]),
            "All price outcome context is anchored to the next 1M open after the Watch-start 15M bar, not to a later sequence milestone.",
            "Only the first retest is retained; later retest/reclaim cycles cannot be reconstructed.",
            "One historical Replay window only; no out-of-sample validation, transaction costs, slippage, confidence intervals, or proof of independent signals.",
            "No detector, Decision Engine, Entry, Stop, TP, alert, or order-execution behavior is changed.",
        ],
        "watch_records": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if not args.input.is_file():
        raise SystemExit(f"Input report not found: {args.input}")
    source = json.loads(args.input.read_text(encoding="utf-8-sig"))
    report = analyze_report(source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = report["summary"]["all_watches"]
    fast = summary["ordered_full_sequence_within_minutes"]["60"]
    print(f"PRE-BREAKOUT SEQUENCE AUDIT: watches={summary['watch_count']}, ordered={summary['ordered_sequence_count']}, ordered_within_60m={fast}")
    print(f"Output: {args.output}")


if __name__ == "__main__":
    main()
