#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a transparent audit for the fixed five BTCUSDT Sweep-Reclaim setups.

This script does not rerun detection. It selects the five previously chosen
setups from a broad chronological audit using only UTC date, side and a fixed
reference-entry price. TP/SL outcomes are never used to choose a candidate.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_stamp(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


def _entry_test(episode: dict[str, Any], multiple: float) -> dict[str, Any] | None:
    for test in episode.get("execution_tests") or []:
        try:
            if math.isclose(float(test.get("stop_buffer_multiple")), multiple, rel_tol=0, abs_tol=1e-9):
                return test
        except (TypeError, ValueError):
            continue
    return None


def _truth(value: Any) -> bool:
    return value is True or str(value).strip().lower() in {"true", "1", "yes", "y"}


def _episode_timing_diagnostics(episode: dict[str, Any]) -> dict[str, Any]:
    """Resolve first trigger without guessing across legacy multi-attempt episodes."""
    event_ms = int(episode["event_time_ms"])
    latest_raw = episode.get("trigger_time_ms")
    latest_ms = int(latest_raw) if latest_raw is not None else None
    first_raw = episode.get("first_trigger_time_ms")
    first_ms = int(first_raw) if first_raw is not None else None
    source = "detector_first_trigger_field" if first_ms is not None else None

    if first_ms is None:
        for transition in episode.get("transitions") or []:
            if str(transition.get("to") or "") == "EARLY_MICRO_BREAK":
                transition_ms = transition.get("time_ms")
                if transition_ms is not None:
                    first_ms = int(transition_ms)
                    source = "first_early_micro_break_transition"
                    break

    attempts = int(episode.get("micro_break_attempts") or 0)
    if first_ms is None and attempts <= 1 and latest_ms is not None:
        first_ms = latest_ms
        source = "single_attempt_legacy_fallback"

    if first_ms is not None:
        if first_ms <= event_ms:
            raise ValueError("first micro-break trigger must occur after the event candle")
        if latest_ms is not None and first_ms > latest_ms:
            raise ValueError("first micro-break trigger cannot be after the latest trigger")

    confirm_raw = episode.get("confirmation_time_ms")
    confirm_ms = int(confirm_raw) if confirm_raw is not None else None

    def minutes_between(end_ms: int | None, start_ms: int | None) -> float | None:
        if end_ms is None or start_ms is None:
            return None
        if end_ms < start_ms:
            raise ValueError("episode timing is not chronological")
        return (end_ms - start_ms) / 60_000

    return {
        "first_trigger_time_ms": first_ms,
        "first_trigger_time_utc": utc_stamp(first_ms),
        "first_trigger_source": source,
        "event_to_first_trigger_minutes": minutes_between(first_ms, event_ms),
        "first_to_latest_trigger_minutes": minutes_between(latest_ms, first_ms),
        "latest_trigger_to_confirmation_minutes": minutes_between(confirm_ms, latest_ms),
        "event_to_confirmation_minutes": minutes_between(confirm_ms, event_ms),
    }


def _episode_timing_summary(selected: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    for setup in selected:
        for episode in setup.get("episodes") or [setup["episode"]]:
            rows.append({
                "setup_id": setup["setup_id"],
                "side": setup["side"],
                "event_time_utc": episode["event_time_utc"],
                "episode_index": episode.get("episode_index", 1),
                "episode_role": episode.get("episode_role", "primary_reference_match"),
                "event_to_first_trigger_minutes": episode.get("event_to_first_trigger_minutes"),
                "first_to_latest_trigger_minutes": episode.get("first_to_latest_trigger_minutes"),
                "latest_trigger_to_confirmation_minutes": episode.get("latest_trigger_to_confirmation_minutes"),
                "event_to_confirmation_minutes": episode.get("event_to_confirmation_minutes"),
                "micro_break_attempts": episode.get("micro_break_attempts"),
                "reclaim_count": episode.get("reclaim_count"),
                "first_trigger_source": episode.get("first_trigger_source"),
                "independence_note": "Episode rows may belong to the same broader market move and are not independent trades.",
            })

    def stats(field: str) -> dict[str, Any]:
        values = [float(row[field]) for row in rows if row.get(field) is not None]
        return {
            "count": len(values),
            "values": values,
            "mean": (sum(values) / len(values)) if values else None,
            "min": min(values) if values else None,
            "max": max(values) if values else None,
        }

    source_counts = Counter(str(row["first_trigger_source"] or "UNAVAILABLE") for row in rows)
    return {
        "scope": "all selected episode records, retaining both LONG 2026-12-16 episodes separately",
        "episode_rows": len(rows),
        "episodes_with_first_trigger_time": sum(row["event_to_first_trigger_minutes"] is not None for row in rows),
        "episodes_with_multiple_micro_break_attempts": sum(int(row.get("micro_break_attempts") or 0) > 1 for row in rows),
        "first_trigger_source_counts": dict(source_counts),
        "event_to_first_trigger_minutes": stats("event_to_first_trigger_minutes"),
        "first_to_latest_trigger_minutes": stats("first_to_latest_trigger_minutes"),
        "latest_trigger_to_confirmation_minutes": stats("latest_trigger_to_confirmation_minutes"),
        "event_to_confirmation_minutes": stats("event_to_confirmation_minutes"),
        "per_episode": rows,
        "interpretation": "Timing diagnostics only; they do not filter, rank, or authorize Entry and do not establish statistical expectancy.",
    }


def _commonality_summary(selected: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(selected)
    edge4 = 0
    edge24 = 0
    reclaimed = 0
    triggered = 0
    confirmed = 0
    delays = []
    for setup in selected:
        episode = setup["episode"]
        location = episode.get("prior_range_location") or {}
        if _truth((location.get("4h") or {}).get("directional_edge_20pct")):
            edge4 += 1
        if _truth((location.get("24h") or {}).get("directional_edge_20pct")):
            edge24 += 1
        if _truth(episode.get("one_minute_reclaimed")):
            reclaimed += 1
        trigger_ms = episode.get("trigger_time_ms")
        confirmation_ms = episode.get("confirmation_time_ms")
        if trigger_ms is not None:
            triggered += 1
        if confirmation_ms is not None:
            confirmed += 1
        if trigger_ms is not None and confirmation_ms is not None:
            delays.append((int(confirmation_ms) - int(trigger_ms)) / 60_000)
    return {
        "selected_setups": total,
        "prior_4h_directional_edge_20pct": {"count": edge4, "total": total, "all_five": edge4 == total},
        "prior_24h_directional_edge_20pct": {"count": edge24, "total": total, "all_five": edge24 == total},
        "one_minute_reclaimed": {"count": reclaimed, "total": total, "all_five": reclaimed == total},
        "micro_break_trigger_recorded": {"count": triggered, "total": total, "all_five": triggered == total},
        "15m_confirmation_recorded": {"count": confirmed, "total": total, "all_five": confirmed == total},
        "trigger_to_15m_confirmation_delay_minutes": {
            "values": delays,
            "mean": (sum(delays) / len(delays)) if delays else None,
            "max": max(delays) if delays else None,
        },
    }


def _parse_utc_anchor_ms(value: Any, setup_id: str) -> int:
    raw = str(value or "").strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid include_event_times_utc anchor for {setup_id}: {value}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"UTC anchor must include timezone information for {setup_id}: {value}")
    return int(parsed.astimezone(timezone.utc).timestamp() * 1000)


def _episode_record(candidate: dict[str, Any], episode_index: int, episode_role: str) -> dict[str, Any]:
    episode = candidate["episode"]
    timing = _episode_timing_diagnostics(episode)
    tests = sorted(
        [dict(x) for x in (episode.get("execution_tests") or [])],
        key=lambda x: float(x.get("stop_buffer_multiple", 0)),
    )
    return {
        "episode_index": episode_index,
        "episode_role": episode_role,
        "selection_entry_price": candidate["entry_price"],
        "selection_entry_difference": candidate["absolute_entry_difference"],
        "selection_entry_deviation_pct": candidate["entry_deviation_pct"],
        "event_time_ms": int(episode["event_time_ms"]),
        "event_time_utc": utc_stamp(int(episode["event_time_ms"])),
        "event_type": episode.get("event_type"),
        "final_state": episode.get("final_state"),
        "reason": episode.get("reason"),
        "first_trigger_time_ms": timing["first_trigger_time_ms"],
        "first_trigger_time_utc": timing["first_trigger_time_utc"],
        "first_trigger_source": timing["first_trigger_source"],
        "event_to_first_trigger_minutes": timing["event_to_first_trigger_minutes"],
        "first_to_latest_trigger_minutes": timing["first_to_latest_trigger_minutes"],
        "latest_trigger_to_confirmation_minutes": timing["latest_trigger_to_confirmation_minutes"],
        "event_to_confirmation_minutes": timing["event_to_confirmation_minutes"],
        "trigger_time_ms": episode.get("trigger_time_ms"),
        "trigger_time_utc": utc_stamp(episode.get("trigger_time_ms")),
        "confirmation_time_ms": episode.get("confirmation_time_ms"),
        "confirmation_time_utc": utc_stamp(episode.get("confirmation_time_ms")),
        "event_extreme": episode.get("event_extreme"),
        "prior_range_location": episode.get("prior_range_location"),
        "one_minute_reclaimed": episode.get("one_minute_reclaimed"),
        "reclaim_count": episode.get("reclaim_count"),
        "micro_break_attempts": episode.get("micro_break_attempts"),
        "rearm_15m_closes": episode.get("rearm_15m_closes"),
        "non_accepting_15m_closes": episode.get("non_accepting_15m_closes"),
        "execution_tests": tests,
    }


def build_selected_cohort_report(audit: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    setups = config.get("setups")
    policy = config.get("selection_policy") or {}
    if not isinstance(setups, list) or len(setups) != 5:
        raise ValueError("Selected cohort config must contain exactly five setup groups.")

    candidate_state = str(policy.get("candidate_state") or "CONFIRMED").upper()
    reference_multiple = float(policy.get("price_reference_multiple", 1.0))
    max_deviation_pct = float(policy.get("max_reference_entry_deviation_pct", 1.0))
    if reference_multiple <= 0 or max_deviation_pct <= 0:
        raise ValueError("Reference multiple and maximum deviation must be positive.")

    episodes = audit.get("episodes")
    if not isinstance(episodes, list):
        raise ValueError("Input Execution Audit has no episodes array.")

    selected = []
    used_keys: set[tuple[str, int, str]] = set()
    representative_sensitivity: dict[str, Counter] = defaultdict(Counter)
    episode_sensitivity: dict[str, Counter] = defaultdict(Counter)
    expected_multiples: set[float] | None = None

    for setup in setups:
        setup_id = str(setup.get("setup_id") or "").strip()
        date_utc = str(setup.get("date_utc") or "").strip()
        side = str(setup.get("side") or "").upper()
        reference_price = float(setup.get("reference_entry_price"))
        if not setup_id or len(date_utc) != 10 or side not in {"LONG", "SHORT"} or reference_price <= 0:
            raise ValueError(f"Invalid selected setup config: {setup}")

        try:
            day_start = int(datetime.fromisoformat(date_utc).replace(tzinfo=timezone.utc).timestamp() * 1000)
        except ValueError as exc:
            raise ValueError(f"Invalid UTC date for {setup_id}: {date_utc}") from exc
        day_end = day_start + 86_400_000

        candidates = []
        for episode in episodes:
            if str(episode.get("side") or "").upper() != side:
                continue
            if str(episode.get("final_state") or "").upper() != candidate_state:
                continue
            try:
                event_ms = int(episode.get("event_time_ms"))
            except (TypeError, ValueError):
                continue
            if not day_start <= event_ms < day_end:
                continue
            reference_test = _entry_test(episode, reference_multiple)
            if reference_test is None:
                continue
            try:
                entry_price = float(reference_test["entry_price"])
            except (KeyError, TypeError, ValueError):
                continue
            distance = abs(entry_price - reference_price)
            candidates.append({
                "episode": episode,
                "event_time_ms": event_ms,
                "event_type": str(episode.get("event_type") or ""),
                "entry_price": entry_price,
                "absolute_entry_difference": distance,
                "entry_deviation_pct": distance / reference_price * 100.0,
            })

        if not candidates:
            raise ValueError(f"No {candidate_state} {side} candidates with a {reference_multiple:g}x Entry on {date_utc} ({setup_id}).")

        candidates.sort(key=lambda x: (x["absolute_entry_difference"], x["event_time_ms"]))
        explicit_anchors = setup.get("include_event_times_utc")
        if explicit_anchors is not None:
            if not isinstance(explicit_anchors, list) or not explicit_anchors:
                raise ValueError(f"include_event_times_utc must be a non-empty list for {setup_id}.")
            anchor_ms = [_parse_utc_anchor_ms(value, setup_id) for value in explicit_anchors]
            if len(set(anchor_ms)) != len(anchor_ms):
                raise ValueError(f"Duplicate UTC anchors in {setup_id}; do not double-count an episode.")
            candidate_by_time = {item["event_time_ms"]: item for item in candidates}
            missing = [stamp for stamp in anchor_ms if stamp not in candidate_by_time]
            if missing:
                raise ValueError(f"Explicit confirmed UTC episode(s) missing for {setup_id}: {missing}")
            selected_candidates = [candidate_by_time[stamp] for stamp in anchor_ms]
        else:
            if len(candidates) > 1 and math.isclose(
                candidates[0]["absolute_entry_difference"],
                candidates[1]["absolute_entry_difference"],
                rel_tol=0,
                abs_tol=1e-9,
            ):
                raise ValueError(f"Ambiguous equal-distance candidates for {setup_id}; do not auto-select.")
            selected_candidates = [candidates[0]]

        primary = min(selected_candidates, key=lambda x: (x["absolute_entry_difference"], x["event_time_ms"]))
        if primary["entry_deviation_pct"] > max_deviation_pct:
            raise ValueError(
                f"Closest selected candidate for {setup_id} is {primary['entry_deviation_pct']:.4f}% "
                f"from reference, above {max_deviation_pct:.4f}% limit."
            )

        selected_keys = set()
        for candidate in selected_candidates:
            episode = candidate["episode"]
            key = (side, candidate["event_time_ms"], str(episode.get("event_type") or ""))
            if key in used_keys:
                raise ValueError(f"One audit episode was selected more than once: {key}")
            used_keys.add(key)
            selected_keys.add(key)

        records_by_time = {}
        ordered_candidates = sorted(selected_candidates, key=lambda x: x["event_time_ms"])
        for index, candidate in enumerate(ordered_candidates, start=1):
            role = "primary_reference_match" if candidate is primary else "preserved_additional_episode"
            record = _episode_record(candidate, index, role)
            records_by_time[candidate["event_time_ms"]] = record
            tests = record["execution_tests"]
            multiples = {float(x["stop_buffer_multiple"]) for x in tests if x.get("stop_buffer_multiple") is not None}
            if expected_multiples is None:
                expected_multiples = multiples
            elif multiples != expected_multiples:
                raise ValueError(f"Execution stop-buffer variants differ for {setup_id}: {multiples} vs {expected_multiples}")
            if not tests:
                raise ValueError(f"Selected episode {setup_id} at {record['event_time_utc']} has no execution benchmark rows.")
            for test in tests:
                episode_sensitivity[f"{float(test['stop_buffer_multiple']):g}x"][str(test.get("outcome") or "UNKNOWN")] += 1

        primary_record = records_by_time[primary["event_time_ms"]]
        for test in primary_record["execution_tests"]:
            representative_sensitivity[f"{float(test['stop_buffer_multiple']):g}x"][str(test.get("outcome") or "UNKNOWN")] += 1

        candidate_trace = [{
            "event_time_ms": item["event_time_ms"],
            "event_time_utc": utc_stamp(item["event_time_ms"]),
            "event_type": item["event_type"],
            "entry_price_1x": item["entry_price"],
            "absolute_entry_difference": item["absolute_entry_difference"],
            "entry_deviation_pct": item["entry_deviation_pct"],
            "selected": (side, item["event_time_ms"], item["event_type"]) in selected_keys,
            "selection_role": (
                "primary_reference_match" if item is primary
                else "preserved_additional_episode"
                if (side, item["event_time_ms"], item["event_type"]) in selected_keys
                else None
            ),
        } for item in candidates]

        records = [records_by_time[item["event_time_ms"]] for item in ordered_candidates]
        selected.append({
            "setup_id": setup_id,
            "label": setup.get("label") or setup_id,
            "date_utc": date_utc,
            "side": side,
            "reference_entry_price": reference_price,
            "selection_entry_price": primary["entry_price"],
            "selection_entry_difference": primary["absolute_entry_difference"],
            "selection_entry_deviation_pct": primary["entry_deviation_pct"],
            "selection_rule": (
                "all explicitly anchored confirmed UTC episodes retained separately"
                if explicit_anchors is not None
                else "nearest confirmed same-day/same-side 1x next-1M-open Entry to fixed reference price"
            ),
            "candidate_count": len(candidates),
            "episode_count": len(records),
            "episode_selection_policy": "explicit_event_time_anchors" if explicit_anchors is not None else "nearest_reference_entry",
            "trade_independence_note": setup.get("trade_independence_note"),
            "candidate_trace": candidate_trace,
            "episodes": records,
            "episode": primary_record,
        })

    selected_episode_count = sum(len(item["episodes"]) for item in selected)
    return {
        "schema_version": "1.1",
        "cohort_id": config.get("cohort_id", "BTCUSDT_SELECTED_SWEEP_RECLAIM_5"),
        "purpose": "Focused comparison of the five preselected BTCUSDT reversal setup groups; a group may preserve multiple distinct detector episodes.",
        "episode_grouping_policy": "preserve_explicit_utc_episodes_under_the_same_setup_group; do_not_assume_nested_episodes_are_independent_trades",
        "selection_policy": {
            **policy,
            "reference_price_only": True,
            "tp_sl_outcomes_used_for_selection": False,
            "selection_note": "Candidates are matched by UTC date and side; explicit include_event_times_utc anchors retain every named episode. TP/SL outcomes are attached only after episode selection.",
        },
        "input_audit": {
            "start_time_ms": audit.get("start_time_ms"),
            "end_time_ms": audit.get("end_time_ms"),
            "data_cutoff_ms": audit.get("data_cutoff_ms"),
            "data_cutoff_utc": audit.get("data_cutoff_utc"),
            "post_cutoff_market_candles_used": audit.get("post_cutoff_market_candles_used"),
            "horizon_hours": audit.get("horizon_hours"),
            "replay_15m_rows": audit.get("replay_15m_rows"),
            "archive_1m_rows": audit.get("archive_1m_rows"),
            "archive_1m_coverage_start_ms": audit.get("archive_1m_coverage_start_ms"),
            "archive_1m_coverage_end_ms": audit.get("archive_1m_coverage_end_ms"),
            "missing_event_15m": audit.get("missing_event_15m"),
            "missing_pre_event_1m": audit.get("missing_pre_event_1m"),
            "one_minute_gap_count": audit.get("one_minute_gap_count"),
        },
        "selected_setup_count": len(selected),
        "selected_episode_count": selected_episode_count,
        "representative_setup_summary_note": "The legacy setup-level commonality and stop-buffer summary count one reference-matched representative episode per setup group. Additional preserved episodes are reported separately below.",
        "commonality_summary": _commonality_summary(selected),
        "episode_timing_summary": _episode_timing_summary(selected),
        "stop_buffer_sensitivity": {
            key: {"selected_setups": sum(counts.values()), "outcome_counts": dict(counts)}
            for key, counts in sorted(representative_sensitivity.items(), key=lambda item: float(item[0][:-1]))
        },
        "episode_level_stop_buffer_sensitivity": {
            key: {
                "episode_rows": sum(counts.values()),
                "outcome_counts": dict(counts),
                "independence_note": "Episode rows may belong to the same broader market move and are not an independent-trade sample.",
            }
            for key, counts in sorted(episode_sensitivity.items(), key=lambda item: float(item[0][:-1]))
        },
        "selected_setups": selected,
        "limitations": [
            "This cohort contains five hand-selected historical setup groups and is not an independent sample or a statistically validated expectancy estimate.",
            "Explicitly anchored episodes are retained as separate detector episodes under their original setup group; they are not automatically counted as independent trades.",
            "For backward compatibility, episode refers to the reference-matched representative; episodes contains every selected episode in that setup group.",
            "Benchmark outcomes use next 1M open after closed 15M confirmation, fixed TP1=1R and TP2=2R, and prior-15-bar median-range stop buffers.",
            "OHLC outcomes are hypothetical touch proxies and exclude fees, spread, slippage, queue position and partial fills.",
            "The upstream Replay must contain the selected UTC dates and the local 1M database must cover each selected episode's full six-hour execution horizon.",
        ],
    }


def write_trades_csv(report: dict[str, Any], output: Path) -> None:
    fields = [
        "setup_id", "date_utc", "side", "episode_index", "episode_role",
        "episode_count_for_setup", "event_time_utc", "first_trigger_time_utc",
        "event_to_first_trigger_minutes", "first_to_latest_trigger_minutes",
        "latest_trigger_to_confirmation_minutes", "event_to_confirmation_minutes",
        "micro_break_attempts", "reclaim_count", "one_minute_reclaimed", "confirmation_time_utc",
        "reference_entry_price", "selection_entry_price", "selection_entry_deviation_pct",
        "stop_buffer_multiple", "entry_price", "stop_price", "tp1_price", "tp2_price",
        "risk_price", "stop_buffer", "outcome", "tp1_time_ms", "tp2_time_ms",
        "first_barrier_time_ms", "bars_held", "horizon_complete",
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for setup in report["selected_setups"]:
            group_episodes = setup.get("episodes") or [setup["episode"]]
            for episode in group_episodes:
                for test in episode["execution_tests"]:
                    row = {
                        "setup_id": setup["setup_id"],
                        "date_utc": setup["date_utc"],
                        "side": setup["side"],
                        "episode_index": episode.get("episode_index", 1),
                        "episode_role": episode.get("episode_role", "primary_reference_match"),
                        "episode_count_for_setup": len(group_episodes),
                        "event_time_utc": episode["event_time_utc"],
                        "first_trigger_time_utc": episode.get("first_trigger_time_utc"),
                        "event_to_first_trigger_minutes": episode.get("event_to_first_trigger_minutes"),
                        "first_to_latest_trigger_minutes": episode.get("first_to_latest_trigger_minutes"),
                        "latest_trigger_to_confirmation_minutes": episode.get("latest_trigger_to_confirmation_minutes"),
                        "event_to_confirmation_minutes": episode.get("event_to_confirmation_minutes"),
                        "micro_break_attempts": episode.get("micro_break_attempts"),
                        "reclaim_count": episode.get("reclaim_count"),
                        "one_minute_reclaimed": episode.get("one_minute_reclaimed"),
                        "confirmation_time_utc": episode["confirmation_time_utc"],
                        "reference_entry_price": setup["reference_entry_price"],
                        "selection_entry_price": episode.get("selection_entry_price", setup["selection_entry_price"]),
                        "selection_entry_deviation_pct": episode.get("selection_entry_deviation_pct", setup["selection_entry_deviation_pct"]),
                    }
                    row.update(test)
                    writer.writerow(row)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit-json", type=Path, default=Path("local_replay_reports/TOP_BOTTOM_EXECUTION_AUDIT.json"))
    parser.add_argument("--config", type=Path, default=Path("BTCUSDT_SELECTED_SWEEP_RECLAIM_COHORT.json"))
    parser.add_argument("--output", type=Path, default=Path("local_replay_reports/BTCUSDT_SELECTED_SETUP_AUDIT.json"))
    parser.add_argument("--trades-csv", type=Path, default=Path("local_replay_reports/BTCUSDT_SELECTED_SETUP_TRADES.csv"))
    args = parser.parse_args(argv)

    audit = json.loads(args.audit_json.read_text(encoding="utf-8-sig"))
    config = json.loads(args.config.read_text(encoding="utf-8-sig"))
    report = build_selected_cohort_report(audit, config)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    write_trades_csv(report, args.trades_csv)
    print(json.dumps({
        "cohort_id": report["cohort_id"],
        "selected_setup_count": report["selected_setup_count"],
        "stop_buffer_sensitivity": report["stop_buffer_sensitivity"],
        "saved_json": str(args.output),
        "saved_csv": str(args.trades_csv),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
