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


def build_selected_cohort_report(audit: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    setups = config.get("setups")
    policy = config.get("selection_policy") or {}
    if not isinstance(setups, list) or len(setups) != 5:
        raise ValueError("Selected cohort config must contain exactly five setups.")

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
    sensitivity: dict[str, Counter] = defaultdict(Counter)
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
            deviation_pct = distance / reference_price * 100.0
            candidates.append({
                "episode": episode,
                "event_time_ms": event_ms,
                "event_type": str(episode.get("event_type") or ""),
                "entry_price": entry_price,
                "absolute_entry_difference": distance,
                "entry_deviation_pct": deviation_pct,
            })

        if not candidates:
            raise ValueError(f"No {candidate_state} {side} candidates with a {reference_multiple:g}x Entry on {date_utc} ({setup_id}).")

        candidates.sort(key=lambda x: (x["absolute_entry_difference"], x["event_time_ms"]))
        if len(candidates) > 1 and math.isclose(
            candidates[0]["absolute_entry_difference"],
            candidates[1]["absolute_entry_difference"],
            rel_tol=0,
            abs_tol=1e-9,
        ):
            raise ValueError(f"Ambiguous equal-distance candidates for {setup_id}; do not auto-select.")
        chosen = candidates[0]
        if chosen["entry_deviation_pct"] > max_deviation_pct:
            raise ValueError(
                f"Closest candidate for {setup_id} is {chosen['entry_deviation_pct']:.4f}% "
                f"from reference, above {max_deviation_pct:.4f}% limit."
            )

        episode = chosen["episode"]
        key = (side, chosen["event_time_ms"], str(episode.get("event_type") or ""))
        if key in used_keys:
            raise ValueError(f"One audit episode was selected more than once: {key}")
        used_keys.add(key)

        tests = sorted(
            [dict(x) for x in (episode.get("execution_tests") or [])],
            key=lambda x: float(x.get("stop_buffer_multiple", 0)),
        )
        multiples = {float(x["stop_buffer_multiple"]) for x in tests if x.get("stop_buffer_multiple") is not None}
        if expected_multiples is None:
            expected_multiples = multiples
        elif multiples != expected_multiples:
            raise ValueError(f"Execution stop-buffer variants differ for {setup_id}: {multiples} vs {expected_multiples}")
        if not tests:
            raise ValueError(f"Selected episode {setup_id} has no execution benchmark rows.")

        for test in tests:
            sensitivity[f"{float(test['stop_buffer_multiple']):g}x"][str(test.get("outcome") or "UNKNOWN")] += 1

        candidate_trace = [{
            "event_time_ms": item["event_time_ms"],
            "event_time_utc": utc_stamp(item["event_time_ms"]),
            "event_type": item["event_type"],
            "entry_price_1x": item["entry_price"],
            "absolute_entry_difference": item["absolute_entry_difference"],
            "entry_deviation_pct": item["entry_deviation_pct"],
            "selected": item is chosen,
        } for item in candidates]

        selected.append({
            "setup_id": setup_id,
            "label": setup.get("label") or setup_id,
            "date_utc": date_utc,
            "side": side,
            "reference_entry_price": reference_price,
            "selection_entry_price": chosen["entry_price"],
            "selection_entry_difference": chosen["absolute_entry_difference"],
            "selection_entry_deviation_pct": chosen["entry_deviation_pct"],
            "selection_rule": "nearest confirmed same-day/same-side 1x next-1M-open Entry to fixed reference price",
            "candidate_count": len(candidates),
            "candidate_trace": candidate_trace,
            "episode": {
                "event_time_ms": int(episode["event_time_ms"]),
                "event_time_utc": utc_stamp(int(episode["event_time_ms"])),
                "event_type": episode.get("event_type"),
                "final_state": episode.get("final_state"),
                "reason": episode.get("reason"),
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
            },
        })

    return {
        "schema_version": "1.0",
        "cohort_id": config.get("cohort_id", "BTCUSDT_SELECTED_SWEEP_RECLAIM_5"),
        "purpose": "Focused comparison of the five preselected BTCUSDT reversal setups; not a broad event performance claim.",
        "selection_policy": {
            **policy,
            "reference_price_only": True,
            "tp_sl_outcomes_used_for_selection": False,
            "selection_note": "Candidates are chosen by same UTC date, side and distance to the fixed reference Entry. TP/SL outcomes are attached only after selection.",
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
        "commonality_summary": _commonality_summary(selected),
        "stop_buffer_sensitivity": {
            key: {"selected_setups": sum(counts.values()), "outcome_counts": dict(counts)}
            for key, counts in sorted(sensitivity.items(), key=lambda item: float(item[0][:-1]))
        },
        "selected_setups": selected,
        "limitations": [
            "This cohort contains five hand-selected historical setups and is not an independent sample or a statistically validated expectancy estimate.",
            "Reference-entry matching is a retrospective alignment step to map the preselected chart entries to their closest confirmed audit episodes; it is not a live entry rule.",
            "Benchmark outcomes use next 1M open after closed 15M confirmation, fixed TP1=1R and TP2=2R, and prior-15-bar median-range stop buffers.",
            "OHLC outcomes are hypothetical touch proxies and exclude fees, spread, slippage, queue position and partial fills.",
            "The upstream Replay must contain the selected UTC dates and the local 1M database must cover each selected episode's full six-hour execution horizon.",
        ],
    }


def write_trades_csv(report: dict[str, Any], output: Path) -> None:
    fields = [
        "setup_id", "date_utc", "side", "event_time_utc", "confirmation_time_utc",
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
            episode = setup["episode"]
            for test in episode["execution_tests"]:
                row = {
                    **setup,
                    "event_time_utc": episode["event_time_utc"],
                    "confirmation_time_utc": episode["confirmation_time_utc"],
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
