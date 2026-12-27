#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""No-lookahead 1M breakout-path audit after each first 15M Pre-Breakout Watch bar.

This is an offline diagnostic. It reads the existing monthly SQLite DB in
read-only mode via audit_top_bottom_shadow.load_1m_archive and never changes
the live engine, detector, Entry, Stop, TP, or alert behaviour.
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from audit_top_bottom_shadow import load_1m_archive, parse_utc_ms

DEFAULT_REPLAY = Path("binance_replay_reports/BTCUSDT_LATEST_REPLAY.csv")
DEFAULT_EXECUTION_AUDIT = Path("local_replay_reports/TOP_BOTTOM_EXECUTION_AUDIT.json")
DEFAULT_ARCHIVE_DB = Path("market_database_local")
DEFAULT_OUTPUT = Path("local_replay_reports/BTCUSDT_PREBREAKOUT_WATCH_1M_AUDIT.json")
INTERVAL_1M = 60_000
INTERVAL_15M = 900_000
HORIZONS_MINUTES = {"4h": 240, "12h": 720, "24h": 1440}
PLACEHOLDERS = {"", "—", "-", "NONE", "NULL"}


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _valid(value: Any) -> bool:
    return _text(value).upper() not in PLACEHOLDERS


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _iso_ms(value: int | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(int(value) / 1000, timezone.utc).isoformat(timespec="milliseconds")


def _median(values: list[float]) -> float | None:
    return round(float(statistics.median(values)), 6) if values else None


def _json_events(value: Any) -> list[dict[str, Any]]:
    try:
        data = json.loads(_text(value) or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _watch_starts(replay_rows: list[dict[str, Any]], cutoff_ms: int) -> list[dict[str, Any]]:
    starts: dict[str, dict[str, Any]] = {}
    direct_matches: dict[str, int] = Counter()
    for row in sorted(replay_rows, key=lambda item: int(_number(item.get("close_time_ms")) or 0)):
        close_ms = _number(row.get("close_time_ms"))
        if close_ms is None or close_ms > cutoff_ms:
            continue
        for event in _json_events(row.get("decision_engine_v2_breakout_match_audit_events_json")):
            watch_id = _text(event.get("watch_id"))
            if watch_id and event.get("audit_class") == "MATCHED_PRE_BREAKOUT_WATCH":
                direct_matches[watch_id] += 1

        watch_id = _text(row.get("decision_engine_v2_pre_breakout_watch_id"))
        if not _valid(watch_id) or watch_id in starts:
            continue
        starts[watch_id] = {
            "watch_id": watch_id,
            "signal_close_time_ms": int(close_ms),
            "signal_close_time_utc": _iso_ms(int(close_ms)),
            "direction": _text(row.get("decision_engine_v2_breakout_watch_direction")).upper() or "UNRESOLVED",
            "initial_tier": _text(row.get("decision_engine_v2_pre_breakout_watch_tier")).upper() or "UNKNOWN",
            "start_score": _number(row.get("decision_engine_v2_breakout_watch_score")),
            "edge_touches_at_start": _number(row.get("decision_engine_v2_breakout_watch_edge_touches")),
            "frozen_range_high": _number(row.get("decision_engine_v2_breakout_range_high")),
            "frozen_range_low": _number(row.get("decision_engine_v2_breakout_range_low")),
            "compression_valid_at_start": _text(row.get("decision_engine_v2_breakout_compression_valid")).lower() == "true",
            "trend_regime_at_start": _text(row.get("decision_engine_v2_trend_regime")) or None,
            "structure_4h_at_start": _text(row.get("structure_4h")) or None,
            "flow_spot_1h_at_start": _text(row.get("flow_spot_1h")) or None,
            "flow_futures_1h_at_start": _text(row.get("flow_futures_1h")) or None,
        }
    for watch_id, record in starts.items():
        record["direct_breakout_match_event_count"] = int(direct_matches.get(watch_id, 0))
        record["retrospective_direct_match"] = bool(direct_matches.get(watch_id, 0))
    return sorted(starts.values(), key=lambda item: item["signal_close_time_ms"])


def _valid_minute_rows(minute_rows: list[dict[str, Any]], cutoff_ms: int) -> list[dict[str, Any]]:
    by_open: dict[int, dict[str, Any]] = {}
    for raw in minute_rows:
        try:
            opened = int(raw["open_time_ms"])
            closed = int(raw["close_time_ms"])
            values = {key: float(raw[key]) for key in ("open", "high", "low", "close")}
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if opened % INTERVAL_1M or closed != opened + INTERVAL_1M - 1 or closed > cutoff_ms:
            continue
        if not all(value == value and abs(value) != float("inf") for value in values.values()):
            continue
        if values["low"] > min(values["open"], values["close"]) or values["high"] < max(values["open"], values["close"]):
            continue
        item = {"open_time_ms": opened, "close_time_ms": closed, **values}
        previous = by_open.get(opened)
        if previous is not None and any(previous[key] != item[key] for key in ("open", "high", "low", "close")):
            raise ValueError(f"Conflicting 1M OHLC at {opened}; audit stopped.")
        by_open[opened] = item
    return [by_open[key] for key in sorted(by_open)]


def _directional_break(direction: str, price: float, level: float) -> bool:
    return price > level if direction == "BULLISH" else price < level


def _micro_breaks(
    bars: list[dict[str, Any]], previous_bar: dict[str, Any] | None, direction: str
) -> tuple[list[dict[str, Any]], list[int], bool]:
    """Mirror the shadow detector's prior-1M high/low break and reclaim mechanics.

    This is an offline proxy initialized from the immediately preceding closed 1M
    candle. It does not invoke a live event candidate, event-extreme invalidation,
    15M re-arm gate, or production Entry authority.
    """
    if direction not in {"BULLISH", "BEARISH"} or previous_bar is None:
        return [], [], False
    attempts: list[dict[str, Any]] = []
    reclaims: list[int] = []
    state = "ARMED"
    active_edge: float | None = None
    prior = previous_bar
    contiguous = True
    for bar in bars:
        if int(bar["open_time_ms"]) != int(prior["open_time_ms"]) + INTERVAL_1M:
            contiguous = False
            break
        if state in {"ARMED", "RECLAIMED"}:
            edge = float(prior["high"] if direction == "BULLISH" else prior["low"])
            if _directional_break(direction, float(bar["close"]), edge):
                attempts.append({
                    "signal_close_time_ms": int(bar["close_time_ms"]),
                    "signal_close_time_utc": _iso_ms(int(bar["close_time_ms"])),
                    "micro_edge": edge,
                    "next_1m_entry_time_ms": int(bar["close_time_ms"]) + 1,
                    "next_1m_entry_price": None,
                    "trigger_open": float(bar["open"]),
                    "trigger_high": float(bar["high"]),
                    "trigger_low": float(bar["low"]),
                    "trigger_close": float(bar["close"]),
                    "status": "MICRO_BREAK",
                })
                active_edge = edge
                state = "TRIGGERED"
        elif state == "TRIGGERED" and active_edge is not None:
            reclaimed = (
                float(bar["close"]) <= active_edge
                if direction == "BULLISH"
                else float(bar["close"]) >= active_edge
            )
            if reclaimed:
                reclaims.append(int(bar["close_time_ms"]))
                if attempts:
                    attempts[-1]["status"] = "RECLAIMED_BEFORE_NEXT_15M_CONFIRMATION"
                    attempts[-1]["reclaim_time_ms"] = int(bar["close_time_ms"])
                state = "RECLAIMED"
                active_edge = None
        prior = bar
    by_open = {int(bar["open_time_ms"]): bar for bar in bars}
    for attempt in attempts:
        entry = by_open.get(int(attempt["next_1m_entry_time_ms"]))
        if entry is not None:
            attempt["next_1m_entry_price"] = float(entry["open"])
    return attempts, reclaims, contiguous


def _first_15m_acceptance(
    replay_rows: list[dict[str, Any]], after_ms: int, edge: float, direction: str,
    before_ms: int | None = None,
) -> int | None:
    for row in sorted(replay_rows, key=lambda item: int(_number(item.get("close_time_ms")) or 0)):
        close_ms = _number(row.get("close_time_ms"))
        close = _number(row.get("replay_close"))
        if close_ms is None or close is None or close_ms <= after_ms:
            continue
        if before_ms is not None and close_ms >= before_ms:
            break
        if _directional_break(direction, close, edge):
            return int(close_ms)
    return None


def _range_path(
    bars: list[dict[str, Any]], direction: str, edge: float | None
) -> dict[str, Any]:
    result = {
        "edge_valid": edge is not None and direction in {"BULLISH", "BEARISH"},
        "first_wick_beyond_time_ms": None,
        "first_close_beyond_time_ms": None,
        "first_three_consecutive_1m_closes_beyond_time_ms": None,
        "wick_only_poke_count": 0,
        "close_break_attempt_count": 0,
        "close_reclaim_count": 0,
        "first_retest_time_ms": None,
        "first_retest_status": None,
        "last_close_outside": False,
        "max_consecutive_closes_outside": 0,
    }
    if edge is None or direction not in {"BULLISH", "BEARISH"}:
        return result

    prior_outside = False
    consecutive_outside = 0
    first_break_seen = False
    for bar in bars:
        wick = float(bar["high"]) > edge if direction == "BULLISH" else float(bar["low"]) < edge
        outside = _directional_break(direction, float(bar["close"]), edge)
        if wick and result["first_wick_beyond_time_ms"] is None:
            result["first_wick_beyond_time_ms"] = int(bar["close_time_ms"])
        if wick and not outside:
            result["wick_only_poke_count"] += 1
        if outside and not prior_outside:
            result["close_break_attempt_count"] += 1
            if result["first_close_beyond_time_ms"] is None:
                result["first_close_beyond_time_ms"] = int(bar["close_time_ms"])
                first_break_seen = True
        if prior_outside and not outside:
            result["close_reclaim_count"] += 1
        if outside:
            consecutive_outside += 1
            result["max_consecutive_closes_outside"] = max(
                result["max_consecutive_closes_outside"], consecutive_outside
            )
            if consecutive_outside >= 3 and result["first_three_consecutive_1m_closes_beyond_time_ms"] is None:
                result["first_three_consecutive_1m_closes_beyond_time_ms"] = int(bar["close_time_ms"])
        else:
            consecutive_outside = 0

        if first_break_seen and result["first_retest_time_ms"] is None:
            # A retest must occur on a later 1M candle than the first accepted close.
            first_close = int(result["first_close_beyond_time_ms"])
            if int(bar["open_time_ms"]) > first_close:
                touched = float(bar["low"]) <= edge if direction == "BULLISH" else float(bar["high"]) >= edge
                if touched:
                    result["first_retest_time_ms"] = int(bar["close_time_ms"])
                    result["first_retest_status"] = "ACCEPTED_CLOSE_OUTSIDE" if outside else "FAILED_CLOSE_BACK_INSIDE"
        prior_outside = outside
    result["last_close_outside"] = prior_outside
    return result


def _horizon_outcomes(
    all_bars_by_open: dict[int, dict[str, Any]], entry_open_ms: int, cutoff_ms: int,
    direction: str,
) -> dict[str, Any]:
    outcomes: dict[str, Any] = {}
    for label, minutes in HORIZONS_MINUTES.items():
        required = [entry_open_ms + index * INTERVAL_1M for index in range(minutes)]
        available = [all_bars_by_open.get(stamp) for stamp in required]
        complete = all(item is not None for item in available) and (
            required[-1] + INTERVAL_1M - 1 <= cutoff_ms
        )
        item: dict[str, Any] = {
            "horizon_minutes": minutes,
            "complete": bool(complete),
            "observed_bar_count": sum(row is not None for row in available),
            "missing_bar_count": sum(row is None for row in available),
            "entry_open_ms": entry_open_ms,
            "entry_open_utc": _iso_ms(entry_open_ms),
            "entry_open_price": None,
            "directional_mfe_pct": None,
            "directional_mae_pct": None,
            "directional_close_return_pct": None,
        }
        first = all_bars_by_open.get(entry_open_ms)
        if first is not None:
            item["entry_open_price"] = float(first["open"])
        if complete and direction in {"BULLISH", "BEARISH"}:
            window = [row for row in available if row is not None]
            entry = float(window[0]["open"])
            max_high = max(float(row["high"]) for row in window)
            min_low = min(float(row["low"]) for row in window)
            last_close = float(window[-1]["close"])
            if direction == "BULLISH":
                mfe, mae, close_return = (max_high-entry)/entry*100, (entry-min_low)/entry*100, (last_close-entry)/entry*100
            else:
                mfe, mae, close_return = (entry-min_low)/entry*100, (max_high-entry)/entry*100, (entry-last_close)/entry*100
            item.update({
                "directional_mfe_pct": round(mfe, 6),
                "directional_mae_pct": round(mae, 6),
                "directional_close_return_pct": round(close_return, 6),
            })
        elif not complete:
            item["incomplete_reason"] = "MISSING_1M_CANDLES_OR_HORIZON_AFTER_DATA_CUTOFF"
        outcomes[label] = item
    return outcomes


def _snapshot_1m(bar: dict[str, Any] | None) -> dict[str, Any] | None:
    if bar is None:
        return None
    return {"timeframe": "1m", "open_time_ms": int(bar["open_time_ms"]), "close_time_ms": int(bar["close_time_ms"]),
            "open": float(bar["open"]), "high": float(bar["high"]), "low": float(bar["low"]), "close": float(bar["close"])}


def _snapshot_15m(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    try:
        close_ms = int(float(row["close_time_ms"]))
        values = {key: float(row[f"replay_{key}"]) for key in ("open", "high", "low", "close")}
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return {"timeframe": "15m", "open_time_ms": close_ms - INTERVAL_15M + 1, "close_time_ms": close_ms, **values}


def _milestone_execution(decision_time_ms, all_bars_by_open, cutoff_ms, direction, trigger_candle):
    if decision_time_ms is None:
        return {"status": "NOT_REACHED", "decision_time_ms": None, "decision_time_utc": None,
                "entry_rule": "Next eligible 1M candle open strictly after the closed decision candle.",
                "entry_open_time_ms": None, "entry_open_time_utc": None, "entry_open_price": None,
                "trigger_candle": None, "entry_candle": None, "horizon_outcomes": {}}
    decision_time_ms = int(decision_time_ms)
    entry_open_ms = decision_time_ms + 1
    entry_bar = all_bars_by_open.get(entry_open_ms)
    return {
        "status": "EXECUTABLE_NEXT_1M_OPEN" if entry_bar is not None else "NO_NEXT_1M_CANDLE_AT_EXECUTION",
        "decision_time_ms": decision_time_ms, "decision_time_utc": _iso_ms(decision_time_ms),
        "entry_rule": "Next eligible 1M candle open strictly after the closed decision candle.",
        "entry_open_time_ms": entry_open_ms, "entry_open_time_utc": _iso_ms(entry_open_ms),
        "entry_open_price": float(entry_bar["open"]) if entry_bar is not None else None,
        "trigger_candle": trigger_candle, "entry_candle": _snapshot_1m(entry_bar),
        "horizon_outcomes": _horizon_outcomes(all_bars_by_open, entry_open_ms, cutoff_ms, direction),
    }


def analyze_watch_cohort(
    replay_rows: list[dict[str, Any]],
    minute_rows: list[dict[str, Any]],
    cutoff_ms: int,
    *,
    archive_status: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    watches = _watch_starts(replay_rows, cutoff_ms)
    minutes = _valid_minute_rows(minute_rows, cutoff_ms)
    by_open = {int(row["open_time_ms"]): row for row in minutes}
    replay_by_close: dict[int, dict[str, Any]] = {}
    for replay_row in replay_rows:
        close_ms = _number(replay_row.get("close_time_ms"))
        if close_ms is not None:
            replay_by_close[int(close_ms)] = replay_row
    records: list[dict[str, Any]] = []

    for watch in watches:
        direction = watch["direction"]
        signal_close = int(watch["signal_close_time_ms"])
        entry_open = signal_close + 1
        horizon_end = min(entry_open + 24 * 60 * INTERVAL_1M - 1, cutoff_ms)
        observed = [
            row for row in minutes
            if entry_open <= int(row["open_time_ms"]) <= horizon_end
        ]
        # Sequence measurements stop at the first gap; no state is carried over it.
        sequence: list[dict[str, Any]] = []
        first_gap_ms = None
        expected_open = entry_open
        for row in observed:
            opened = int(row["open_time_ms"])
            if opened != expected_open:
                first_gap_ms = expected_open
                break
            sequence.append(row)
            expected_open += INTERVAL_1M

        previous = by_open.get(entry_open - INTERVAL_1M)
        micro_attempts, micro_reclaims, micro_contiguous = _micro_breaks(
            sequence, previous, direction
        )
        for attempt in micro_attempts:
            attempt["first_15m_acceptance_time_ms"] = _first_15m_acceptance(
                replay_rows,
                int(attempt["signal_close_time_ms"]),
                float(attempt["micro_edge"]),
                direction,
                attempt.get("reclaim_time_ms"),
            )
            if attempt["first_15m_acceptance_time_ms"] is not None:
                attempt["first_15m_acceptance_time_utc"] = _iso_ms(attempt["first_15m_acceptance_time_ms"])
            else:
                attempt["first_15m_acceptance_time_utc"] = None

        range_edge = watch["frozen_range_high"] if direction == "BULLISH" else watch["frozen_range_low"]
        range_data = _range_path(sequence, direction, range_edge)
        next_15m_accept = (
            _first_15m_acceptance(replay_rows, signal_close, float(range_edge), direction)
            if range_edge is not None and direction in {"BULLISH", "BEARISH"} else None
        )
        first_range_close = range_data["first_close_beyond_time_ms"]
        third_close = range_data["first_three_consecutive_1m_closes_beyond_time_ms"]
        first_range_trigger = by_open.get(int(first_range_close) - INTERVAL_1M + 1) if first_range_close is not None else None
        third_close_trigger = by_open.get(int(third_close) - INTERVAL_1M + 1) if third_close is not None else None
        acceptance_trigger = replay_by_close.get(int(next_15m_accept)) if next_15m_accept is not None else None
        milestone_execution = {
            "first_1m_range_close": _milestone_execution(first_range_close, by_open, cutoff_ms, direction, _snapshot_1m(first_range_trigger)),
            "three_consecutive_1m_closes": _milestone_execution(third_close, by_open, cutoff_ms, direction, _snapshot_1m(third_close_trigger)),
            "first_15m_acceptance": _milestone_execution(next_15m_accept, by_open, cutoff_ms, direction, _snapshot_15m(acceptance_trigger)),
        }
        gaps = max(0, len(observed) - len(sequence))
        records.append({
            **watch,
            "entry_observation_start_time_ms": entry_open,
            "entry_observation_start_time_utc": _iso_ms(entry_open),
            "frozen_directional_range_edge": range_edge,
            "frozen_directional_range_edge_name": "range_high" if direction == "BULLISH" else "range_low" if direction == "BEARISH" else None,
            "observed_1m_bar_count_24h_or_cutoff": len(observed),
            "contiguous_1m_sequence_bar_count": len(sequence),
            "first_1m_gap_expected_open_time_ms": first_gap_ms,
            "first_1m_gap_expected_open_time_utc": _iso_ms(first_gap_ms),
            "micro_break_attempt_count": len(micro_attempts),
            "micro_break_attempts": micro_attempts,
            "micro_reclaim_count": len(micro_reclaims),
            "micro_reclaim_times_ms": micro_reclaims,
            "micro_sequence_contiguous": bool(micro_contiguous),
            "range_path": range_data,
            "first_15m_close_acceptance_beyond_frozen_range_time_ms": next_15m_accept,
            "first_15m_close_acceptance_beyond_frozen_range_time_utc": _iso_ms(next_15m_accept),
            "milestone_execution": milestone_execution,
            "outcomes_from_next_1m_open": _horizon_outcomes(by_open, entry_open, cutoff_ms, direction),
        })

    def group_summary(selected: list[dict[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {"watch_count": len(selected)}
        valid_direction = [row for row in selected if row["direction"] in {"BULLISH", "BEARISH"}]
        out["direction_valid_watch_count"] = len(valid_direction)
        for horizon in ("4h", "12h", "24h"):
            complete = [
                row["outcomes_from_next_1m_open"][horizon]
                for row in valid_direction
                if row["outcomes_from_next_1m_open"][horizon]["complete"]
            ]
            out[horizon] = {
                "complete_directional_windows": len(complete),
                "median_directional_mfe_pct": _median([item["directional_mfe_pct"] for item in complete if item["directional_mfe_pct"] is not None]),
                "median_directional_mae_pct": _median([item["directional_mae_pct"] for item in complete if item["directional_mae_pct"] is not None]),
                "median_directional_close_return_pct": _median([item["directional_close_return_pct"] for item in complete if item["directional_close_return_pct"] is not None]),
            }
        for label, maximum_minutes in (("15m", 15), ("30m", 30), ("60m", 60)):
            threshold_ms = maximum_minutes * INTERVAL_1M
            out[f"range_close_break_within_{label}"] = sum(
                1 for row in valid_direction
                if row["range_path"]["first_close_beyond_time_ms"] is not None
                and row["range_path"]["first_close_beyond_time_ms"] - row["signal_close_time_ms"] <= threshold_ms
            )
            out[f"micro_break_within_{label}"] = sum(
                1 for row in valid_direction
                if row["micro_break_attempts"]
                and row["micro_break_attempts"][0]["signal_close_time_ms"] - row["signal_close_time_ms"] <= threshold_ms
            )
            out[f"three_1m_closes_outside_within_{label}"] = sum(
                1 for row in valid_direction
                if row["range_path"]["first_three_consecutive_1m_closes_beyond_time_ms"] is not None
                and row["range_path"]["first_three_consecutive_1m_closes_beyond_time_ms"] - row["signal_close_time_ms"] <= threshold_ms
            )
        out["watches_with_successful_retest"] = sum(
            row["range_path"]["first_retest_status"] == "ACCEPTED_CLOSE_OUTSIDE" for row in valid_direction
        )
        out["watches_with_failed_retest"] = sum(
            row["range_path"]["first_retest_status"] == "FAILED_CLOSE_BACK_INSIDE" for row in valid_direction
        )
        out["watches_with_micro_reclaim"] = sum(bool(row["micro_reclaim_count"]) for row in valid_direction)
        out["retrospective_direct_match_watch_count"] = sum(row["retrospective_direct_match"] for row in selected)
        return out

    by_tier = {
        tier: group_summary([row for row in records if row["initial_tier"] == tier])
        for tier in sorted({row["initial_tier"] for row in records})
    }
    direct = [row for row in records if row["retrospective_direct_match"]]
    non_direct = [row for row in records if not row["retrospective_direct_match"]]
    first_open_times = [int(row["open_time_ms"]) for row in minutes]
    return {
        "schema_version": "1.0",
        "purpose": "Offline 1M breakout-path audit after the first closed 15M Pre-Breakout Watch bar; no live behaviour change.",
        "symbol": "BTCUSDT",
        "market": "Binance USD-M Futures",
        "data_cutoff_utc": _iso_ms(cutoff_ms),
        "post_cutoff_market_candles_used": False,
        "method": {
            "signal_time": "Close of the first 15M Replay bar carrying a unique Pre-Breakout Watch ID.",
            "first_eligible_1m_bar": "The first 1M candle whose open_time_ms is signal close_time_ms + 1ms.",
            "frozen_range_edge": "The Watch-start breakout_range_high for BULLISH or breakout_range_low for BEARISH; not recalculated after the signal.",
            "wick_break": "A 1M high/low beyond the frozen directional edge.",
            "range_close_break": "A 1M close beyond the frozen directional edge.",
            "three_close_acceptance": "Three consecutive closed 1M candles beyond the frozen directional edge.",
            "micro_break_proxy": "A closed 1M candle closing beyond the immediately preceding closed 1M candle high (BULLISH) or low (BEARISH). It is a measurement proxy initialized after the Watch, not an invocation of the live detector.",
            "micro_reclaim": "After a micro-break, a later 1M close returns through that attempt's frozen prior-candle edge in the opposite direction; a subsequent attempt uses its immediately preceding candle edge.",
            "range_retest": "After the first 1M close break, a later 1M candle touches/crosses the frozen range edge; accepted if its close remains outside, failed if it closes back inside.",
            "15m_acceptance": "First later Replay 15M close beyond the same frozen range edge.",
            "outcomes": "1M OHLC directional MFE/MAE/close return measured from the next 1M open for contiguous 4h/12h/24h windows.",
            "retrospective_direct_match": "Audit association only; this label is not available at Watch initiation and is not used as a predictor.",
        },
        "source": {
            "replay_15m_rows": len(replay_rows),
            "archive_1m_rows_loaded": len(minutes),
            "archive_1m_coverage_start_utc": _iso_ms(first_open_times[0]) if first_open_times else None,
            "archive_1m_coverage_end_utc": _iso_ms(first_open_times[-1] + INTERVAL_1M - 1) if first_open_times else None,
            "archive_status": archive_status or [],
            "watch_count": len(records),
        },
        "summary": {
            "all_watches": group_summary(records),
            "direct_match_watches": group_summary(direct),
            "non_direct_match_watches": group_summary(non_direct),
            "by_initial_tier": by_tier,
            "status_counts": dict(sorted(Counter(
                "UNRESOLVED" if row["direction"] not in {"BULLISH", "BEARISH"}
                else "NO_RANGE_EDGE" if row["frozen_directional_range_edge"] is None
                else "MICRO_AND_RANGE_BREAK" if row["micro_break_attempt_count"] and row["range_path"]["first_close_beyond_time_ms"] is not None
                else "MICRO_BREAK_ONLY" if row["micro_break_attempt_count"]
                else "RANGE_BREAK_ONLY" if row["range_path"]["first_close_beyond_time_ms"] is not None
                else "WICK_ONLY" if row["range_path"]["first_wick_beyond_time_ms"] is not None
                else "NO_BREAK"
                for row in records
            ).items())),
        },
        "watch_records": records,
        "limitations": [
            "Watch IDs may be consecutive observations of the same market move and are not independent trades.",
            "Retrospective direct-match status is an outcome label and must not be used to form an entry-time predictor.",
            "The micro-break proxy uses the immediately preceding 1M candle high/low. It measures the same local-edge concept as the shadow detector's first trigger, but does not reproduce event arming, event-extreme invalidation, the 15M re-arm gate, or production Entry authority.",
            "The range-level tests use a frozen level from the first Watch row; later range redefinitions are ignored.",
            "No missing 1M candle is interpolated. Micro-break sequencing stops at the first gap; MFE/MAE windows are only complete when every required 1M candle exists before cutoff.",
            "This is one Replay window, not an out-of-sample validation or a trade profitability test.",
        ],
    }


def run_audit(
    replay_csv: Path,
    archive_db: Path,
    execution_audit: Path,
) -> dict[str, Any]:
    if not replay_csv.exists():
        raise FileNotFoundError(f"Replay CSV not found: {replay_csv}")
    if not archive_db.exists():
        raise FileNotFoundError(f"1M database path not found: {archive_db}")
    if not execution_audit.exists():
        raise FileNotFoundError(f"Execution audit JSON not found: {execution_audit}")

    cutoff_ms = parse_utc_ms(json.loads(execution_audit.read_text(encoding="utf-8"))["data_cutoff_utc"])
    with replay_csv.open("r", encoding="utf-8-sig", newline="") as handle:
        replay_rows = list(csv.DictReader(handle))
    replay_cut = [
        row for row in replay_rows
        if (_number(row.get("close_time_ms")) is not None and int(float(row["close_time_ms"])) <= cutoff_ms)
    ]
    watches = _watch_starts(replay_cut, cutoff_ms)
    if not watches:
        raise ValueError("No Pre-Breakout Watch IDs were found in the Replay CSV.")

    first_signal = min(int(row["signal_close_time_ms"]) for row in watches)
    one_minute, archive_status = load_1m_archive(
        archive_db, first_signal - 16 * INTERVAL_1M, cutoff_ms
    )
    return analyze_watch_cohort(
        replay_cut, one_minute, cutoff_ms, archive_status=archive_status
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay-csv", type=Path, default=DEFAULT_REPLAY)
    parser.add_argument("--archive-db", type=Path, default=DEFAULT_ARCHIVE_DB)
    parser.add_argument("--execution-audit", type=Path, default=DEFAULT_EXECUTION_AUDIT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)

    report = run_audit(args.replay_csv, args.archive_db, args.execution_audit)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = report["summary"]["all_watches"]
    print(
        "PREBREAKOUT WATCH 1M AUDIT: PASS | "
        f"{summary['watch_count']} watches / "
        f"{summary['range_close_break_within_15m']} range closes within 15m / "
        f"{summary['micro_break_within_15m']} micro-break proxies within 15m"
    )
    print(f"Saved: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
