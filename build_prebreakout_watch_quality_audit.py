#!/usr/bin/env python3
"""Build a no-lookahead audit of pre-breakout Watch lifecycles from Replay CSV.

This is an offline diagnostic only. It does not modify the live detector,
Decision Engine, Entry authority, Stop, TP, or alert thresholds.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_REPLAY = Path("binance_replay_reports/BTCUSDT_LATEST_REPLAY.csv")
DEFAULT_EXECUTION_AUDIT = Path("TOP_BOTTOM_EXECUTION_AUDIT.json")
DEFAULT_JSON = Path("binance_replay_reports/BTCUSDT_PREBREAKOUT_WATCH_QUALITY_AUDIT.json")
DEFAULT_MD = Path("binance_replay_reports/BTCUSDT_PREBREAKOUT_WATCH_QUALITY_AUDIT.md")
PLACEHOLDERS = {"", "—", "-", "NONE", "NULL"}
MATCHED = "MATCHED_PRE_BREAKOUT_WATCH"
AFTER_END_CLASSES = {
    "SAME_EDGE_BREAKOUT_AFTER_WATCH_END_WITHIN_2H",
    "SAME_EDGE_BREAKOUT_AFTER_WATCH_END_WITHIN_24H",
}
NO_SAME_EDGE_OUTCOMES = {
    "MAX_AGE_EXPIRED_NO_SAME_EDGE_BREAKOUT",
    "RANGE_REDEFINED_NO_SAME_EDGE_BREAKOUT",
}


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _valid(value: Any) -> bool:
    return _text(value).upper() not in PLACEHOLDERS


def _parse_time(value: Any) -> datetime | None:
    raw = _text(value)
    if not raw or raw in PLACEHOLDERS:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: Any) -> str | None:
    parsed = _parse_time(value)
    return parsed.isoformat(timespec="milliseconds") if parsed else None


def _json_list(value: Any) -> list[dict[str, Any]]:
    try:
        parsed = json.loads(_text(value) or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _median(values: list[float]) -> float | None:
    return round(float(statistics.median(values)), 6) if values else None


def _counter_dict(counter: Counter) -> dict[str, int]:
    return dict(sorted(counter.items()))


def analyze_rows(
    source_rows: list[dict[str, Any]],
    cutoff_utc: str,
    source_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Analyze rows at or before cutoff_utc; all events are taken from saved Replay audits."""
    cutoff = _parse_time(cutoff_utc)
    if cutoff is None:
        raise ValueError("A valid timezone-aware data cutoff is required.")

    included: list[dict[str, Any]] = []
    excluded_after_cutoff = 0
    invalid_timestamp_rows = 0
    for raw in source_rows:
        row = dict(raw)
        ts = _parse_time(row.get("time_utc"))
        if ts is None:
            invalid_timestamp_rows += 1
            continue
        if ts > cutoff:
            excluded_after_cutoff += 1
            continue
        row["_parsed_time"] = ts
        included.append(row)
    included.sort(key=lambda item: item["_parsed_time"])

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    breakout_events: list[dict[str, Any]] = []
    lifecycle_events: list[dict[str, Any]] = []
    max_age_events: list[dict[str, Any]] = []

    for row in included:
        watch_id = _text(row.get("decision_engine_v2_pre_breakout_watch_id"))
        if _valid(watch_id):
            grouped[watch_id].append(row)
        for field, target in (
            ("decision_engine_v2_breakout_match_audit_events_json", breakout_events),
            ("decision_engine_v2_core_watch_lifecycle_events_json", lifecycle_events),
            ("decision_engine_v2_max_age_observation_events_json", max_age_events),
        ):
            for event in _json_list(row.get(field)):
                event = dict(event)
                event["_audit_row_time_utc"] = _iso(row.get("time_utc"))
                detected = _parse_time(
                    event.get("breakout_detected_time_utc")
                    or event.get("breakout_time_utc")
                    or event.get("end_time_utc")
                )
                if detected is not None and detected > cutoff:
                    continue
                target.append(event)

    direct_by_watch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    after_end_by_watch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    late_by_watch: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in breakout_events:
        watch_id = _text(event.get("watch_id"))
        audit_class = _text(event.get("audit_class"))
        if not _valid(watch_id):
            continue
        if audit_class == MATCHED:
            direct_by_watch[watch_id].append(event)
        elif audit_class in AFTER_END_CLASSES:
            after_end_by_watch[watch_id].append(event)
        elif audit_class == "PRIOR_SAME_DIRECTION_WATCH_OUTSIDE_MAX_LEAD":
            late_by_watch[watch_id].append(event)

    lifecycle_end_by_watch: dict[str, dict[str, Any]] = {}
    core_started_ids: set[str] = set()
    promoted_ids: set[str] = set()
    for event in lifecycle_events:
        watch_id = _text(event.get("watch_id"))
        event_type = _text(event.get("event_type"))
        if not _valid(watch_id):
            continue
        if event_type == "CORE_WATCH_STARTED":
            core_started_ids.add(watch_id)
        elif event_type == "CORE_PROMOTED":
            promoted_ids.add(watch_id)
        elif event_type == "CORE_WATCH_ENDED":
            lifecycle_end_by_watch[watch_id] = event

    max_age_by_watch: dict[str, dict[str, Any]] = {}
    for event in max_age_events:
        watch_id = _text(event.get("watch_id"))
        if _valid(watch_id):
            max_age_by_watch[watch_id] = event

    watch_records: list[dict[str, Any]] = []
    for watch_id, rows in sorted(grouped.items(), key=lambda pair: pair[1][0]["_parsed_time"]):
        rows.sort(key=lambda item: item["_parsed_time"])
        tiers = [_text(row.get("decision_engine_v2_pre_breakout_watch_tier")).upper() for row in rows]
        has_early = "EARLY" in tiers
        has_core = "CORE" in tiers or watch_id in core_started_ids
        directions = [
            _text(row.get("decision_engine_v2_breakout_watch_direction")).upper()
            for row in rows
            if _text(row.get("decision_engine_v2_breakout_watch_direction")).upper()
            not in {"", "—", "-", "UNRESOLVED", "NONE", "NULL"}
        ]
        direction = directions[0] if directions else "UNRESOLVED"
        first_core_row = next((row for row in rows if
                               _text(row.get("decision_engine_v2_pre_breakout_watch_tier")).upper() == "CORE"), None)
        promotion_time = None
        for row in rows:
            promotion_time = promotion_time or _iso(
                row.get("decision_engine_v2_pre_breakout_watch_core_promotion_time_utc")
            )
        if first_core_row and not promotion_time:
            promotion_time = _iso(first_core_row.get("time_utc"))

        direct = sorted(direct_by_watch.get(watch_id, []),
                        key=lambda event: _parse_time(event.get("breakout_time_utc")) or cutoff)
        after_end = sorted(after_end_by_watch.get(watch_id, []),
                           key=lambda event: _parse_time(event.get("breakout_time_utc")) or cutoff)
        late = sorted(late_by_watch.get(watch_id, []),
                      key=lambda event: _parse_time(event.get("breakout_time_utc")) or cutoff)
        lifecycle_end = lifecycle_end_by_watch.get(watch_id)
        age_observation = max_age_by_watch.get(watch_id)
        lifecycle_outcome = _text((lifecycle_end or {}).get("outcome"))

        if direct:
            primary_status = "DIRECT_BREAKOUT_MATCH"
        elif lifecycle_outcome == "SAME_EDGE_BREAKOUT_MATCHED_TO_ANOTHER_WATCH":
            primary_status = "SAME_EDGE_BREAKOUT_HANDED_TO_SUCCESSOR_WATCH"
        elif lifecycle_outcome == "SAME_EDGE_BREAKOUT_AFTER_CORE_WATCH_END" or after_end:
            primary_status = "SAME_EDGE_BREAKOUT_AFTER_WATCH_END"
        elif lifecycle_outcome in NO_SAME_EDGE_OUTCOMES:
            primary_status = "NO_SAME_EDGE_BREAKOUT_IN_WATCH_AUDIT"
        elif age_observation and _valid(age_observation.get("first_same_edge_breakout_time_utc")):
            primary_status = "SAME_EDGE_BREAKOUT_ONLY_AFTER_MAX_AGE"
        elif late:
            primary_status = "SAME_DIRECTION_BREAKOUT_OUTSIDE_MAX_LEAD"
        else:
            primary_status = "NO_DIRECT_MATCH_OR_UNCLASSIFIED"

        compression_true = sum(
            _text(row.get("decision_engine_v2_breakout_compression_valid")).lower() == "true"
            for row in rows
        )
        scores = [
            number for row in rows
            if (number := _number(row.get("decision_engine_v2_breakout_watch_score"))) is not None
        ]
        core_bar_count = sum(tier == "CORE" for tier in tiers)
        early_bar_count = sum(tier == "EARLY" for tier in tiers)
        end_time = (
            _iso((lifecycle_end or {}).get("end_time_utc"))
            or _iso((age_observation or {}).get("end_time_utc"))
            or _iso(rows[-1].get("time_utc"))
        )
        watch_records.append({
            "watch_id": watch_id,
            "direction": direction,
            "first_observed_time_utc": _iso(rows[0].get("time_utc")),
            "last_observed_time_utc": _iso(rows[-1].get("time_utc")),
            "observed_end_time_utc": end_time,
            "initial_tier": tiers[0] if tiers else "UNKNOWN",
            "reached_core": has_core,
            "core_promotion_time_utc": promotion_time,
            "row_count": len(rows),
            "early_bar_count": early_bar_count,
            "core_bar_count": core_bar_count,
            "compression_true_bar_count": compression_true,
            "compression_true_fraction": round(compression_true / len(rows), 4) if rows else None,
            "peak_watch_score_observed": max(scores) if scores else None,
            "primary_status": primary_status,
            "core_lifecycle_outcome": lifecycle_outcome or None,
            "core_end_reason": _text((lifecycle_end or {}).get("end_reason")) or None,
            "direct_breakouts": [
                {
                    "breakout_time_utc": _iso(event.get("breakout_time_utc")),
                    "direction": event.get("direction"),
                    "breakout_state": event.get("breakout_state"),
                    "breakout_level": event.get("breakout_level"),
                    "watch_tier_at_match": event.get("watch_tier"),
                    "lead_hours_from_watch_start": event.get("lead_hours"),
                }
                for event in direct
            ],
            "same_edge_breakouts_after_end": [
                {
                    "breakout_time_utc": _iso(event.get("breakout_time_utc")),
                    "audit_class": event.get("audit_class"),
                    "gap_after_end_minutes": event.get("gap_after_end_minutes"),
                }
                for event in after_end
            ],
            "same_direction_breakouts_outside_max_lead": len(late),
            "max_age_observation": ({
                "first_same_edge_breakout_time_utc": _iso(
                    age_observation.get("first_same_edge_breakout_time_utc")
                ),
                "end_reason": age_observation.get("end_reason"),
            } if age_observation else None),
        })

    class_counts = Counter(_text(event.get("audit_class")) or "UNKNOWN" for event in breakout_events)
    unique_breakouts: dict[tuple[Any, ...], dict[str, Any]] = {}
    for event in breakout_events:
        if _text(event.get("audit_class")) == "REPEAT_SAME_LEVEL_DETECTION":
            continue
        key = (
            _text(event.get("breakout_time_utc")),
            _text(event.get("direction")),
            _text(event.get("breakout_state")),
            _text(event.get("breakout_level")),
        )
        unique_breakouts[key] = event

    direct_events = [event for event in breakout_events if _text(event.get("audit_class")) == MATCHED]
    matched_leads_by_tier: dict[str, list[float]] = defaultdict(list)
    for event in direct_events:
        tier = _text(event.get("watch_tier")).upper() or "UNKNOWN"
        lead = _number(event.get("lead_hours"))
        if lead is not None:
            matched_leads_by_tier[tier].append(lead)

    watch_status_counts = Counter(record["primary_status"] for record in watch_records)
    core_records = [record for record in watch_records if record["reached_core"]]
    core_status_counts = Counter(record["primary_status"] for record in core_records)
    after_end_watch_ids = {
        _text(event.get("watch_id")) for event in breakout_events
        if _text(event.get("audit_class")) in AFTER_END_CLASSES and _valid(event.get("watch_id"))
    }
    direct_watch_ids = set(direct_by_watch)
    additional_after_end_watch_ids = after_end_watch_ids - direct_watch_ids

    metadata = source_metadata or {}
    timestamps = [_parse_time(row.get("time_utc")) for row in included]
    first_time = min((ts for ts in timestamps if ts is not None), default=None)
    last_time = max((ts for ts in timestamps if ts is not None), default=None)
    total_early_bars = sum(record["early_bar_count"] for record in watch_records)
    total_core_bars = sum(record["core_bar_count"] for record in watch_records)

    report = {
        "schema_version": "1.0",
        "purpose": "Offline pre-breakout Watch lifecycle quality audit; no live behavior change.",
        "symbol": "BTCUSDT",
        "market": "Binance USD-M Futures",
        "data_cutoff_utc": cutoff.isoformat(timespec="milliseconds"),
        "post_cutoff_market_candles_used": False,
        "source": {
            "replay_csv": str(metadata.get("replay_csv", DEFAULT_REPLAY)),
            "execution_audit_json": str(metadata.get("execution_audit_json", DEFAULT_EXECUTION_AUDIT)),
            "replay_rows_included": len(included),
            "replay_rows_excluded_after_cutoff": excluded_after_cutoff,
            "rows_with_invalid_timestamp": invalid_timestamp_rows,
            "first_replay_time_utc": first_time.isoformat(timespec="milliseconds") if first_time else None,
            "last_replay_time_utc": last_time.isoformat(timespec="milliseconds") if last_time else None,
        },
        "summary": {
            "watch_count": len(watch_records),
            "watch_reached_core_count": len(core_records),
            "early_only_watch_count": sum(not record["reached_core"] for record in watch_records),
            "early_tier_bar_count": total_early_bars,
            "core_tier_bar_count": total_core_bars,
            "directly_matched_watch_count": len(direct_watch_ids),
            "direct_breakout_match_event_count": len(direct_events),
            "direct_match_event_count_by_watch_tier": dict(sorted(Counter(
                _text(event.get("watch_tier")).upper() or "UNKNOWN" for event in direct_events
            ).items())),
            "direct_match_lead_hours_median_by_tier": {
                tier: _median(values) for tier, values in sorted(matched_leads_by_tier.items())
            },
            "additional_watch_ids_with_same_edge_breakout_after_end": len(additional_after_end_watch_ids),
            "core_watch_outcome_counts": _counter_dict(core_status_counts),
            "all_watch_outcome_counts": _counter_dict(watch_status_counts),
            "breakout_audit_event_count": len(breakout_events),
            "unique_breakout_events_excluding_repeat_detections": len(unique_breakouts),
            "breakout_audit_class_counts": _counter_dict(class_counts),
            "core_watch_started_event_count": sum(
                _text(event.get("event_type")) == "CORE_WATCH_STARTED" for event in lifecycle_events
            ),
            "core_watch_promoted_event_count": sum(
                _text(event.get("event_type")) == "CORE_PROMOTED" for event in lifecycle_events
            ),
            "core_watch_ended_event_count": sum(
                _text(event.get("event_type")) == "CORE_WATCH_ENDED" for event in lifecycle_events
            ),
            "max_age_observation_event_count": len(max_age_events),
        },
        "watch_records": watch_records,
        "direct_breakout_matches": [
            {
                "watch_id": event.get("watch_id"),
                "direction": event.get("direction"),
                "watch_tier": event.get("watch_tier"),
                "pre_alert_time_utc": _iso(event.get("pre_alert_time_utc")),
                "breakout_time_utc": _iso(event.get("breakout_time_utc")),
                "breakout_detected_time_utc": _iso(event.get("breakout_detected_time_utc")),
                "breakout_state": event.get("breakout_state"),
                "breakout_level": event.get("breakout_level"),
                "lead_hours": event.get("lead_hours"),
            }
            for event in sorted(
                direct_events,
                key=lambda item: _parse_time(item.get("breakout_time_utc")) or cutoff,
            )
        ],
        "methodology": {
            "watch_unit": "One unique PRE-BREAKOUT watch_id; consecutive successor watches remain separate records.",
            "direct_match": "Uses the Replay audit's MATCHED_PRE_BREAKOUT_WATCH classification only.",
            "after_end_match": "Same-edge breakout detected after a Watch ended, retained separately from direct matches.",
            "handoff": "CORE lifecycle outcome SAME_EDGE_BREAKOUT_MATCHED_TO_ANOTHER_WATCH; not counted as a direct match for the expired CORE Watch.",
            "late_match": "PRIOR_SAME_DIRECTION_WATCH_OUTSIDE_MAX_LEAD is stale context, not a successful pre-breakout match.",
            "repeat_detection": "REPEAT_SAME_LEVEL_DETECTION is excluded when counting unique breakout events.",
            "cutoff": "The cutoff comes from TOP_BOTTOM_EXECUTION_AUDIT.json; rows and embedded event timestamps after it are excluded.",
            "limitations": [
                "A Watch match is a directional pre-breakout association, not a trade Entry, fill, TP result, or proof of profitability.",
                "Successor handoffs can refer to the same market move; Watch records and event rows are not statistically independent.",
                "Breakout audit labels are replay-generated classifications; no new threshold was trained in this report.",
                "The replay window and selected market period do not establish out-of-sample alert precision.",
            ],
        },
    }
    return report


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# BTCUSDT — Pre-Breakout Watch Quality Audit",
        "",
        f"- Schema: `{report['schema_version']}`",
        f"- Cutoff (UTC): `{report['data_cutoff_utc']}`",
        f"- Replay rows included: {report['source']['replay_rows_included']}",
        f"- Rows excluded after cutoff: {report['source']['replay_rows_excluded_after_cutoff']}",
        "- Scope: offline diagnostics only; no live detector, alert, or Entry changes.",
        "",
        "## Summary",
        "",
        "| Metric | Result |",
        "|---|---:|",
        f"| Unique Watch IDs | {summary['watch_count']} |",
        f"| Watches reaching CORE | {summary['watch_reached_core_count']} |",
        f"| EARLY-only Watches | {summary['early_only_watch_count']} |",
        f"| EARLY-tier 15M bars | {summary['early_tier_bar_count']} |",
        f"| CORE-tier 15M bars | {summary['core_tier_bar_count']} |",
        f"| Directly matched Watch IDs | {summary['directly_matched_watch_count']} |",
        f"| Direct breakout match events | {summary['direct_breakout_match_event_count']} |",
        f"| Additional Watch IDs with same-edge breakout after end | {summary['additional_watch_ids_with_same_edge_breakout_after_end']} |",
        f"| Unique breakout events (repeat detections removed) | {summary['unique_breakout_events_excluding_repeat_detections']} |",
        "",
        "### Direct match lead time",
        "",
        "| Tier when breakout matched | Events | Median lead |",
        "|---|---:|---:|",
    ]
    for tier, count in summary["direct_match_event_count_by_watch_tier"].items():
        median = summary["direct_match_lead_hours_median_by_tier"].get(tier)
        lines.append(f"| {tier} | {count} | {median if median is not None else 'n/a'} hours |")

    lines += [
        "",
        "### Breakout event audit classes",
        "",
        "| Audit class | Events |",
        "|---|---:|",
    ]
    for event_class, count in summary["breakout_audit_class_counts"].items():
        lines.append(f"| {event_class} | {count} |")

    lines += [
        "",
        "### CORE Watch lifecycle",
        "",
        "| Watch ID | Direction | Start UTC | CORE promotion UTC | CORE bars | Lifecycle classification | End reason |",
        "|---|---|---|---|---:|---|---|",
    ]
    for record in report["watch_records"]:
        if not record["reached_core"]:
            continue
        lines.append(
            f"| {record['watch_id']} | {record['direction']} | "
            f"{record['first_observed_time_utc']} | {record['core_promotion_time_utc'] or '—'} | "
            f"{record['core_bar_count']} | {record['primary_status']} | "
            f"{record['core_end_reason'] or '—'} |"
        )

    lines += [
        "",
        "### Directly matched breakout events",
        "",
        "| Watch | Direction | Tier | Pre-alert UTC | Breakout UTC | State | Lead |",
        "|---|---|---|---|---|---|---:|",
    ]
    for event in report["direct_breakout_matches"]:
        lines.append(
            f"| {event['watch_id']} | {event['direction']} | {event['watch_tier']} | "
            f"{event['pre_alert_time_utc']} | {event['breakout_time_utc']} | "
            f"{event['breakout_state']} | {event['lead_hours']}h |"
        )

    lines += [
        "",
        "## Interpretation guardrails",
        "",
        "- A direct match means the replay audit associated a closed-candle breakout with a preceding Watch within the configured maximum lead window. It is not a trade result.",
        "- A CORE Watch that times out and hands the same edge to a successor EARLY Watch must be labelled as a handoff, not credited as a direct CORE breakout.",
        "- Same-edge breakouts after a Watch ends are reported separately. Stale same-direction breakouts outside the maximum lead window are not counted as hits.",
        "- Repeat detections at an already-detected level are not counted as new breakout events.",
        "- Consecutive Watch IDs may be correlated and may describe the same underlying market move.",
        "",
        "## Method and limitations",
        "",
        report["methodology"]["watch_unit"],
        "",
        report["methodology"]["direct_match"],
        "",
        report["methodology"]["after_end_match"],
        "",
        report["methodology"]["handoff"],
        "",
        report["methodology"]["late_match"],
        "",
        report["methodology"]["cutoff"],
        "",
    ]
    lines.extend(f"- {item}" for item in report["methodology"]["limitations"])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay-csv", type=Path, default=DEFAULT_REPLAY)
    parser.add_argument("--execution-audit-json", type=Path, default=DEFAULT_EXECUTION_AUDIT)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_JSON)
    parser.add_argument("--output-md", type=Path, default=DEFAULT_MD)
    args = parser.parse_args()

    with args.execution_audit_json.open("r", encoding="utf-8") as handle:
        execution_audit = json.load(handle)
    cutoff = execution_audit.get("data_cutoff_utc")
    if not cutoff:
        raise ValueError("Execution audit is missing data_cutoff_utc.")

    with args.replay_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    report = analyze_rows(
        rows,
        cutoff,
        {
            "replay_csv": str(args.replay_csv),
            "execution_audit_json": str(args.execution_audit_json),
        },
    )
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_md.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    args.output_md.write_text(render_markdown(report), encoding="utf-8")
    print(
        "prebreakout_watch_quality_audit: PASS "
        f"{report['summary']['watch_count']} watches / "
        f"{report['summary']['watch_reached_core_count']} CORE / "
        f"{report['summary']['direct_breakout_match_event_count']} direct matches; "
        f"cutoff={report['data_cutoff_utc']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
