#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Chronological Sweep-Reclaim shadow and execution benchmark audit.

Uses only closed Replay 15M event rows and closed local USD-M Futures 1M candles.
Reads monthly Binance 1.0 SQLite partitions or the legacy Vision audit DB in
read-only mode. It never imports the production engine or places orders.
Missing bars are reported, never interpolated.
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from top_bottom_detector_shadow import ReversalWatch, Bar

INTERVAL_1M = 60_000
INTERVAL_15M = 900_000


def parse_utc_ms(value: str) -> int:
    text = str(value).strip()
    if not text:
        raise ValueError("empty UTC date")
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def as_bool(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def finite(value: Any) -> float | None:
    try:
        x = float(value)
        return x if x == x and abs(x) != float("inf") else None
    except (TypeError, ValueError, OverflowError):
        return None


def range_location_context(fifteen: dict[int, dict[str, Any]], event_ms: int,
                           side: str, extreme: float) -> dict[str, Any]:
    """No-lookahead location diagnostics from fully closed bars before the event."""
    result: dict[str, Any] = {}
    ordered = sorted((close_ms, bar) for close_ms, bar in fifteen.items()
                     if close_ms < event_ms)
    for label, count in (("4h", 16), ("24h", 96)):
        window = ordered[-count:]
        if len(window) != count:
            result[label] = None
            continue
        closes = [int(x[0]) for x in window]
        if any(b - a != INTERVAL_15M for a, b in zip(closes, closes[1:])):
            result[label] = None
            continue
        high = max(float(bar["high"]) for _, bar in window)
        low = min(float(bar["low"]) for _, bar in window)
        span = high - low
        if span <= 0:
            result[label] = None
            continue
        percentile = (float(extreme) - low) / span
        aligned = percentile >= 0.80 if side == "SHORT" else percentile <= 0.20
        result[label] = {
            "prior_high": high, "prior_low": low,
            "extreme_range_percentile": round(percentile, 4),
            "directional_edge_20pct": bool(aligned),
            "window_bars": count,
            "window_end_before_event": closes[-1],
        }
    return result


def load_replay(path: Path, start_ms: int, event_end_ms: int, data_end_ms: int):
    rows: dict[int, dict[str, Any]] = {}
    events: dict[tuple[str, int, str], dict[str, Any]] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"close_time_ms", "replay_open", "replay_high", "replay_low", "replay_close"}
        if not required.issubset(set(reader.fieldnames or [])):
            raise ValueError("Replay CSV missing required OHLC/time columns")
        for row in reader:
            try:
                close_ms = int(row["close_time_ms"])
            except (TypeError, ValueError):
                continue
            if start_ms <= close_ms <= data_end_ms:
                rows[close_ms] = row
            for side in ("long", "short"):
                prefix = f"decision_engine_v2_reversal_{side}_"
                if not as_bool(row.get(prefix + "event_candle_closed")):
                    continue
                event_ms = finite(row.get(prefix + "event_time_ms"))
                event_type = str(row.get(prefix + "event_type") or "").strip()
                if event_ms is None or not event_type:
                    continue
                event_ms = int(event_ms)
                if not start_ms <= event_ms <= event_end_ms:
                    continue
                key = (side.upper(), event_ms, event_type)
                # The closed-event flag is emitted on the first Replay row after
                # the event candle. Resolve OHLC by event_ms from the 15M row map;
                # retain only the first notification for each immutable event key.
                events.setdefault(key, dict(row))
    return rows, events


def load_1m_archive(path: Path, start_ms: int, end_ms: int):
    """Read 1M Futures candles from either legacy archive DBs or monthly app DBs.

    A directory is accepted and searched recursively for monthly SQLite partitions.
    Rows are deduplicated by open timestamp; gaps are never interpolated.
    """
    if not path.exists():
        raise FileNotFoundError(f"1M database path not found: {path}")
    if path.is_file():
        candidates = [path]
    else:
        candidates = sorted(path.rglob("*.db"))
    if not candidates:
        raise FileNotFoundError(f"No SQLite .db files found under: {path}")

    by_open: dict[int, dict[str, Any]] = {}
    status_rows: list[dict[str, Any]] = []
    for db_path in candidates:
        try:
            uri = db_path.resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=15)
            conn.row_factory = sqlite3.Row
        except sqlite3.Error as exc:
            status_rows.append({"database": str(db_path), "status": "OPEN_FAILED", "error": str(exc)})
            continue
        try:
            tables = {str(r[0]) for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}

            # Current Binance 1.0 monthly partition schema.
            if "ohlcv_candles" in tables:
                try:
                    rows = conn.execute("""
                        SELECT open_time_ms, close_time_ms, open, high, low, close
                        FROM ohlcv_candles
                        WHERE symbol='BTCUSDT' AND interval='1m'
                          AND (upper(market) LIKE '%FUTURES%' OR upper(market) LIKE '%USDM%')
                          AND open_time_ms >= ? AND open_time_ms <= ?
                        ORDER BY open_time_ms
                    """, (start_ms - INTERVAL_1M, end_ms)).fetchall()
                    for row in rows:
                        item = dict(row)
                        by_open.setdefault(int(item["open_time_ms"]), item)
                    status_rows.append({
                        "database": str(db_path), "table": "ohlcv_candles",
                        "rows_loaded": len(rows), "status": "READ",
                    })
                except sqlite3.Error as exc:
                    status_rows.append({
                        "database": str(db_path), "table": "ohlcv_candles",
                        "status": "READ_FAILED", "error": str(exc),
                    })

            # Backward compatibility with the earlier Binance Vision audit DB.
            if "klines" in tables:
                try:
                    rows = conn.execute("""
                        SELECT open_time_ms, close_time_ms, open, high, low, close
                        FROM klines
                        WHERE market='FUTURES' AND symbol='BTCUSDT' AND interval='1m'
                          AND open_time_ms >= ? AND open_time_ms <= ?
                        ORDER BY open_time_ms
                    """, (start_ms - INTERVAL_1M, end_ms)).fetchall()
                    for row in rows:
                        item = dict(row)
                        by_open.setdefault(int(item["open_time_ms"]), item)
                    status_rows.append({
                        "database": str(db_path), "table": "klines",
                        "rows_loaded": len(rows), "status": "READ",
                    })
                    if "archive_files" in tables:
                        status = conn.execute("""
                            SELECT status, COUNT(*) AS files, SUM(row_count) AS declared_rows
                            FROM archive_files
                            WHERE market='FUTURES' AND symbol='BTCUSDT' AND interval='1m'
                            GROUP BY status
                        """).fetchall()
                        status_rows.extend({
                            "database": str(db_path), "table": "archive_files", **dict(row)
                        } for row in status)
                except sqlite3.Error as exc:
                    status_rows.append({
                        "database": str(db_path), "table": "klines",
                        "status": "READ_FAILED", "error": str(exc),
                    })
        finally:
            conn.close()

    return sorted(by_open.values(), key=lambda x: int(x["open_time_ms"])), status_rows


def simulate_confirmed_trade(
    side: str,
    event_extreme: float,
    confirmation_time_ms: int,
    one_minute: list[dict[str, Any]],
    one_by_open: dict[int, dict[str, Any]],
    horizon_hours: float,
    stop_buffer_multiple: float,
    data_cutoff_ms: int | None = None,
    entry_signal_label: str = "closed 15M confirmation",
) -> dict[str, Any]:
    """Benchmark a signal-close entry: next 1M open, frozen event extreme Stop.

    TP1/TP2 are transparent 1R/2R comparison barriers, not claimed structural
    liquidity targets. Intrabar stop/target ambiguity is classified conservatively.
    The same function is used for first closed 1M micro-break and later 15M confirmation.
    """
    side = str(side).upper()
    entry_time_ms = int(confirmation_time_ms) + 1
    result: dict[str, Any] = {
        "stop_buffer_multiple": float(stop_buffer_multiple),
        "signal_close_time_ms": int(confirmation_time_ms),
        "entry_time_ms": entry_time_ms,
        "entry_policy": f"next 1M open strictly after {entry_signal_label}",
        "target_model": "fixed_R_benchmark_TP1_1R_TP2_2R_not_structural_targets",
    }

    prior = [x for x in one_minute
             if confirmation_time_ms - 15 * INTERVAL_1M < int(x["close_time_ms"]) <= confirmation_time_ms]
    if len(prior) != 15 or any(
        int(b["open_time_ms"]) - int(a["open_time_ms"]) != INTERVAL_1M
        for a, b in zip(prior, prior[1:])
    ) or not prior or int(prior[-1]["close_time_ms"]) != int(confirmation_time_ms):
        result.update({"outcome": "INSUFFICIENT_CONTIGUOUS_1M_STOP_BUFFER_HISTORY"})
        return result

    if data_cutoff_ms is not None and entry_time_ms > int(data_cutoff_ms):
        result.update({
            "outcome": "ENTRY_AFTER_DATA_CUTOFF",
            "observation_cutoff_time_ms": int(data_cutoff_ms),
        })
        return result

    entry_bar = one_by_open.get(entry_time_ms)
    if entry_bar is None:
        result.update({"outcome": "MISSING_NEXT_1M_ENTRY_BAR"})
        return result

    ranges = sorted(float(x["high"]) - float(x["low"]) for x in prior)
    median_range = ranges[len(ranges) // 2]
    buffer = median_range * float(stop_buffer_multiple)
    entry = float(entry_bar["open"])
    extreme = float(event_extreme)
    stop = extreme + buffer if side == "SHORT" else extreme - buffer
    if (side == "SHORT" and stop <= entry) or (side == "LONG" and stop >= entry):
        result.update({
            "outcome": "ENTRY_OPEN_ALREADY_BEYOND_SWEEP_STOP",
            "entry_price": entry, "stop_price": stop,
            "median_prior_1m_range": median_range, "stop_buffer": buffer,
        })
        return result

    risk = abs(entry - stop)
    direction = -1.0 if side == "SHORT" else 1.0
    tp1 = entry + direction * risk
    tp2 = entry + direction * 2.0 * risk
    path_end = entry_time_ms + int(float(horizon_hours) * 3_600_000)
    observed_end = path_end if data_cutoff_ms is None else min(path_end, int(data_cutoff_ms) + 1)
    path = [x for x in one_minute
            if entry_time_ms <= int(x["open_time_ms"]) < observed_end]
    result.update({
        "entry_price": entry, "stop_price": stop,
        "tp1_price": tp1, "tp2_price": tp2,
        "risk_price": risk, "median_prior_1m_range": median_range,
        "stop_buffer": buffer, "horizon_end_time_ms": path_end,
        "observation_cutoff_time_ms": data_cutoff_ms,
        "observation_end_exclusive_ms": observed_end,
    })
    if not path or int(path[0]["open_time_ms"]) != entry_time_ms:
        result.update({"outcome": "MISSING_NEXT_1M_ENTRY_BAR"})
        return result

    tp1_seen = False
    tp1_time_ms = None
    previous_open = entry_time_ms - INTERVAL_1M
    bars_held = 0
    last_close_ms = entry_time_ms - 1
    for bar in path:
        open_ms = int(bar["open_time_ms"])
        if open_ms != previous_open + INTERVAL_1M:
            result.update({
                "outcome": "TP1_THEN_DATA_GAP" if tp1_seen else "DATA_GAP_BEFORE_TP1",
                "bars_held": bars_held, "tp1_time_ms": tp1_time_ms,
                "last_observed_close_ms": last_close_ms,
                "missing_before_open_ms": open_ms,
            })
            return result
        previous_open = open_ms
        last_close_ms = int(bar["close_time_ms"])
        bars_held += 1
        high, low = float(bar["high"]), float(bar["low"])
        if side == "SHORT":
            stop_hit = high >= stop
            tp1_hit = low <= tp1
            tp2_hit = low <= tp2
        else:
            stop_hit = low <= stop
            tp1_hit = high >= tp1
            tp2_hit = high >= tp2

        target_hit = tp2_hit or tp1_hit
        if stop_hit and target_hit:
            result.update({
                "outcome": (
                    "TP1_THEN_AMBIGUOUS_STOP_TP2_SAME_1M_STOP_FIRST"
                    if tp1_seen and tp2_hit else
                    "TP1_THEN_AMBIGUOUS_STOP_TP1_SAME_1M_STOP_FIRST"
                    if tp1_seen else
                    "AMBIGUOUS_STOP_AND_TARGET_SAME_1M_STOP_FIRST"
                ),
                "first_barrier_time_ms": last_close_ms,
                "tp1_time_ms": tp1_time_ms,
                "bars_held": bars_held,
                "ambiguity_policy": "conservative_stop_first_when_same_1M_OHLC_touches_stop_and_target",
            })
            return result
        if stop_hit:
            result.update({
                "outcome": "TP1_THEN_STOP_BEFORE_TP2" if tp1_seen else "STOP_BEFORE_TP1",
                "first_barrier_time_ms": last_close_ms,
                "tp1_time_ms": tp1_time_ms, "bars_held": bars_held,
            })
            return result
        if tp2_hit:
            result.update({
                "outcome": "TP2_REACHED_AFTER_TP1",
                "first_barrier_time_ms": last_close_ms,
                "tp1_time_ms": tp1_time_ms or last_close_ms,
                "tp2_time_ms": last_close_ms, "bars_held": bars_held,
            })
            return result
        if tp1_hit and not tp1_seen:
            tp1_seen = True
            tp1_time_ms = last_close_ms

    horizon_complete = last_close_ms >= path_end - 1
    if tp1_seen:
        outcome = "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON" if horizon_complete else "TP1_REACHED_TP2_UNREACHED_HORIZON_TRUNCATED"
    else:
        outcome = "NO_TP1_OR_STOP_WITHIN_HORIZON" if horizon_complete else "NO_TP1_OR_STOP_HORIZON_TRUNCATED"
    result.update({
        "outcome": outcome, "tp1_time_ms": tp1_time_ms,
        "bars_held": bars_held, "last_observed_close_ms": last_close_ms,
        "horizon_complete": horizon_complete,
    })
    return result


def summarize_execution_tests(episodes: list[dict[str, Any]], multipliers: list[float]) -> dict[str, Any]:
    by_multiple: dict[str, Any] = {}
    confirmed = [e for e in episodes if e.get("final_state") == "CONFIRMED"]
    for multiple in multipliers:
        key = f"{multiple:g}x"
        counts = Counter()
        side_counts = {"LONG": Counter(), "SHORT": Counter()}
        for episode in confirmed:
            tests = episode.get("execution_tests") or []
            match = next((x for x in tests if float(x.get("stop_buffer_multiple", -1)) == float(multiple)), None)
            if match is None:
                counts["MISSING_SIMULATION"] += 1
                continue
            counts[str(match.get("outcome", "UNKNOWN"))] += 1
            side_counts[episode["side"]][str(match.get("outcome", "UNKNOWN"))] += 1
        by_multiple[key] = {
            "confirmed_episodes": len(confirmed),
            "outcome_counts": dict(counts),
            "long_outcome_counts": dict(side_counts["LONG"]),
            "short_outcome_counts": dict(side_counts["SHORT"]),
        }
    return {
        "purpose": "research-only execution benchmark across all detected episodes; not live authority",
        "entry_policy": "next exact 1M open after a later closed 15M confirmation",
        "stop_policy": "beyond the frozen sweep extreme by 1x/2x/3x median range of the prior 15 closed 1M bars",
        "target_policy": "TP1=1R and TP2=2R fixed benchmark barriers; not structural/liquidity target selection",
        "ambiguous_ohlc_policy": "when one 1M bar touches Stop and a target, classify conservatively as Stop-first ambiguity",
        "costs": "fees, spread, slippage, queue position and partial fills are not included",
        "confirmed_episode_count": len(confirmed),
        "stop_buffer_sensitivity": by_multiple,
    }


def build_first_trigger_context(
    side: str, event_time_ms: int, event_extreme: float, candidate_edge: float,
    trigger_bar: dict[str, Any], one_by_close: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    """Freeze only facts available when the first closed 1M trigger candle completes."""
    side = str(side).upper()
    trigger_close_ms = int(trigger_bar["close_time_ms"])
    expected = [trigger_close_ms - offset * INTERVAL_1M for offset in range(15, 0, -1)]
    prior = [one_by_close.get(close_ms) for close_ms in expected]
    available = [bar for bar in prior if bar is not None]
    contiguous = (
        len(available) == 15
        and all(int(bar["close_time_ms"]) == ts for bar, ts in zip(available, expected))
        and all(int(b["open_time_ms"]) - int(a["open_time_ms"]) == INTERVAL_1M
                for a, b in zip(available, available[1:]))
    )
    median_range = None
    if contiguous:
        ranges = sorted(float(bar["high"]) - float(bar["low"]) for bar in available)
        median_range = ranges[len(ranges) // 2]
    o, h, lo, c = (float(trigger_bar[k]) for k in ("open", "high", "low", "close"))
    candle_range = max(0.0, h - lo)
    directional_body = c - o if side == "LONG" else o - c
    edge_distance = c - candidate_edge if side == "LONG" else candidate_edge - c
    sweep_distance = c - event_extreme if side == "LONG" else event_extreme - c

    def relative(value: float) -> float | None:
        if median_range is None or median_range <= 0:
            return None
        return round(value / median_range, 6)

    return {
        "signal_close_time_ms": trigger_close_ms,
        "entry_not_before_time_ms": trigger_close_ms + 1,
        "trigger_candle": {
            "open": o, "high": h, "low": lo, "close": c,
            "range": round(candle_range, 8),
        },
        "original_candidate_edge": float(candidate_edge),
        "event_extreme": float(event_extreme),
        "event_to_first_trigger_minutes": round((trigger_close_ms - event_time_ms) / 60_000, 6),
        "favourable_edge_break_distance": round(edge_distance, 8),
        "favourable_distance_from_sweep_extreme": round(sweep_distance, 8),
        "directional_body_fraction_of_trigger_range": (
            round(directional_body / candle_range, 6) if candle_range > 0 else None
        ),
        "favourable_close_location": (
            round((c - lo) / candle_range if side == "LONG" else (h - c) / candle_range, 6)
            if candle_range > 0 else None
        ),
        "prior_15_closed_1m_bar_count": len(available),
        "prior_15_closed_1m_contiguous": contiguous,
        "prior_15_closed_1m_first_close_time_ms": (
            int(available[0]["close_time_ms"]) if available else None
        ),
        "prior_15_closed_1m_last_close_time_ms": (
            int(available[-1]["close_time_ms"]) if available else None
        ),
        "prior_15_closed_1m_median_range": (
            round(median_range, 8) if median_range is not None else None
        ),
        "edge_break_strength_in_prior_15x1m_median_ranges": relative(edge_distance),
        "trigger_range_in_prior_15x1m_median_ranges": relative(candle_range),
        "distance_from_sweep_extreme_in_prior_15x1m_median_ranges": relative(sweep_distance),
        "feature_availability": (
            "complete_15_bar_baseline"
            if contiguous and median_range is not None and median_range > 0
            else "insufficient_or_zero_range_prior_15_bar_baseline"
        ),
        "no_future_data_used": True,
    }


def run_audit(replay_csv: Path, archive_db: Path, start_ms: int, end_ms: int,
              horizon_hours: float = 6.0,
              stop_buffer_multipliers: tuple[float, ...] = (1.0, 2.0, 3.0),
              data_cutoff_ms: int | None = None):
    if end_ms <= start_ms:
        raise ValueError("end must be after start")
    if not replay_csv.is_file():
        raise FileNotFoundError(f"Replay CSV not found: {replay_csv}")
    if not archive_db.exists():
        raise FileNotFoundError(f"Local 1M market database path not found: {archive_db}")
    if not stop_buffer_multipliers or any(float(x) <= 0 for x in stop_buffer_multipliers):
        raise ValueError("stop buffer multipliers must be positive")
    horizon_ms = int(horizon_hours * 3_600_000)
    if data_cutoff_ms is None:
        data_cutoff_ms = end_ms + horizon_ms
    data_cutoff_ms = int(data_cutoff_ms)
    if data_cutoff_ms < end_ms:
        raise ValueError("data cutoff must be at or after the event scan end")
    replay_15m, events = load_replay(replay_csv, start_ms, end_ms, data_cutoff_ms)
    one_minute, archive_status = load_1m_archive(
        archive_db, start_ms, data_cutoff_ms
    )
    one_by_close = {int(x["close_time_ms"]): x for x in one_minute}
    one_by_open = {int(x["open_time_ms"]): x for x in one_minute}
    fifteen = {}
    for close_ms, row in replay_15m.items():
        try:
            fifteen[close_ms] = {
                "open_time_ms": close_ms - INTERVAL_15M + 1,
                "close_time_ms": close_ms,
                "open": float(row["replay_open"]),
                "high": float(row["replay_high"]),
                "low": float(row["replay_low"]),
                "close": float(row["replay_close"]),
            }
        except (TypeError, ValueError):
            continue

    outcomes = []
    transitions = Counter()
    missing_pre_1m = 0
    missing_event_15m = 0
    event_rows = sorted(events.items(), key=lambda item: (item[0][1], item[0][0]))
    for (side, event_ms, event_type), event_row in event_rows:
        event_bar = fifteen.get(event_ms)
        prior_1m = one_by_close.get(event_ms)
        if event_bar is None:
            missing_event_15m += 1
            outcomes.append({"side": side, "event_time_ms": event_ms,
                             "event_type": event_type, "final_state": "DATA_MISSING_EVENT_15M"})
            continue
        if prior_1m is None:
            missing_pre_1m += 1
            outcomes.append({"side": side, "event_time_ms": event_ms,
                             "event_type": event_type, "final_state": "DATA_MISSING_PRE_EVENT_1M"})
            continue

        extreme_col = f"decision_engine_v2_reversal_{side.lower()}_sweep_extreme"
        extreme = finite(event_row.get(extreme_col))
        if extreme is None:
            extreme = float(event_bar["high"] if side == "SHORT" else event_bar["low"])
        edge = float(prior_1m["low"] if side == "SHORT" else prior_1m["high"])
        watch = ReversalWatch(
            episode_id=f"{side}:{event_ms}:{event_type}",
            side=side,
            event_time_ms=event_ms,
            event_extreme=extreme,
            candidate_edge=edge,
            last_15m_close_ms=event_ms,
        )
        # Seed the immediately prior closed 1M bar so the first post-event bar
        # is evaluated without one extra candle of artificial delay.
        watch.previous_1m = Bar.read(prior_1m)
        watch.last_1m_close_ms = int(prior_1m["close_time_ms"])

        horizon_end = min(data_cutoff_ms,
                          event_ms + int(horizon_hours * 3_600_000))
        relevant_1m = [x for x in one_minute
                       if event_ms < int(x["close_time_ms"]) <= horizon_end]
        seen_transitions = []
        first_trigger_context = None
        last_state = watch.state
        for bar in relevant_1m:
            result = watch.process_1m(bar, int(bar["close_time_ms"]) + 1)
            close_ms = int(bar["close_time_ms"])
            if (
                first_trigger_context is None
                and watch.first_trigger_time_ms is not None
                and close_ms == int(watch.first_trigger_time_ms)
            ):
                first_trigger_context = build_first_trigger_context(
                    side, event_ms, extreme, edge, bar, one_by_close
                )
            if result["state"] != last_state:
                seen_transitions.append({
                    "time_ms": int(bar["close_time_ms"]),
                    "from": last_state, "to": result["state"],
                    "reason": result["reason"],
                })
                last_state = result["state"]
            if close_ms % INTERVAL_15M == INTERVAL_15M - 1:
                if close_ms not in fifteen:
                    watch.state = "DATA_GAP"
                    watch.reason = "missing 15M Replay candle; do not infer acceptance"
                    result = watch.snapshot()
                else:
                    result = watch.process_15m(fifteen[close_ms], close_ms + 1)
                if result["state"] != last_state:
                    seen_transitions.append({
                        "time_ms": close_ms,
                        "from": last_state, "to": result["state"],
                        "reason": result["reason"],
                    })
                    last_state = result["state"]
            if watch.state in {"CONFIRMED", "INVALIDATED", "DEFENSIVE_REVIEW",
                               "EXPIRED", "DATA_GAP"}:
                break

        snap = watch.snapshot()
        transitions[snap["state"]] += 1
        location_context = range_location_context(fifteen, event_ms, side, extreme)
        episode = {
            "side": side, "event_time_ms": event_ms, "event_type": event_type,
            "prior_range_location": location_context,
            "event_extreme": extreme, "candidate_edge_1m": edge,
            "final_state": snap["state"], "reason": snap["reason"],
            "first_trigger_time_ms": snap["first_trigger_time_ms"],
            "first_trigger_context": first_trigger_context,
            "trigger_time_ms": snap["trigger_time_ms"],
            "confirmation_time_ms": snap["confirmation_time_ms"],
            "confirmation_close": snap["confirmation_close"],
            "one_minute_reclaimed": snap["one_minute_reclaimed"],
            "reclaim_count": snap["reclaim_count"],
            "micro_break_attempts": snap["micro_break_attempts"],
            "rearm_15m_closes": snap["rearm_15m_closes"],
            "non_accepting_15m_closes": snap["non_accepting_15m_closes"],
            "last_15m_adverse_r": snap["last_15m_adverse_r"],
            "transitions": seen_transitions,
        }
        # Counterfactual EARLY entry: next 1M open after the first ever closed
        # micro-break. Run on confirmed AND later-invalidated episodes so the
        # early signal can be evaluated without conditioning on future confirmation.
        if snap["first_trigger_time_ms"] is not None:
            episode["early_trigger_execution_tests"] = [
                simulate_confirmed_trade(
                    side, extreme, int(snap["first_trigger_time_ms"]),
                    one_minute, one_by_open, horizon_hours, multiple,
                    data_cutoff_ms=data_cutoff_ms,
                    entry_signal_label="first closed 1M micro-break",
                )
                for multiple in stop_buffer_multipliers
            ]
        else:
            episode["early_trigger_execution_tests"] = []

        if snap["state"] == "CONFIRMED" and snap["confirmation_time_ms"] is not None:
            episode["execution_tests"] = [
                simulate_confirmed_trade(
                    side, extreme, int(snap["confirmation_time_ms"]),
                    one_minute, one_by_open, horizon_hours, multiple,
                    data_cutoff_ms=data_cutoff_ms,
                )
                for multiple in stop_buffer_multipliers
            ]
        else:
            episode["execution_tests"] = []
        outcomes.append(episode)

    gaps = []
    ordered = sorted(one_minute, key=lambda x: int(x["open_time_ms"]))
    for prev, cur in zip(ordered, ordered[1:]):
        if int(cur["open_time_ms"]) - int(prev["open_time_ms"]) != INTERVAL_1M:
            gaps.append({
                "after_close_ms": int(prev["close_time_ms"]),
                "before_open_ms": int(cur["open_time_ms"]),
                "missing_minutes": (int(cur["open_time_ms"]) -
                                    int(prev["open_time_ms"])) // INTERVAL_1M - 1,
            })
    location_available = [x for x in outcomes if any(v is not None for v in (x.get("prior_range_location") or {}).values())]
    def edge_count(label: str) -> int:
        return sum(1 for x in location_available
                   if x["prior_range_location"].get(label)
                   and x["prior_range_location"][label]["directional_edge_20pct"])
    execution_summary = summarize_execution_tests(outcomes, list(stop_buffer_multipliers))
    summary = {
        "symbol": "BTCUSDT", "market": "USD-M FUTURES",
        "location_diagnostics": {
            "purpose": "diagnostic only; not an Entry filter and not used by the live engine",
            "episodes_with_context": len(location_available),
            "episodes_total": len(outcomes),
            "directional_edge_20pct_4h": edge_count("4h"),
            "directional_edge_20pct_24h": edge_count("24h"),
            "definition": "SHORT extreme in top 20% or LONG extreme in bottom 20% of the prior closed-bar range; event candle and future bars excluded",
        },
        "start_time_ms": start_ms, "end_time_ms": end_ms,
        "data_cutoff_ms": data_cutoff_ms,
        "data_cutoff_utc": datetime.fromtimestamp(data_cutoff_ms / 1000, timezone.utc).isoformat(),
        "post_cutoff_market_candles_used": False,
        "early_entry_benchmark_version": "1.0",
        "first_trigger_context_version": "1.0",
        "first_trigger_context_policy": {
            "snapshot": "the first-ever 1M micro-break candle, captured immediately after that candle closes",
            "entry_boundary": "the next exact 1M open; all context timestamps and baseline bars precede this boundary",
            "baseline": "the preceding 15 fully closed 1M candles strictly before the trigger candle",
            "normalization": "favourable edge overshoot, trigger candle range, and distance from frozen sweep extreme divided by the prior-15-bar median range",
            "candle_shape": "directional body fraction and favourable close location are calculated from the first-trigger candle only",
            "not_available": "no 15-bar baseline or normalized feature is inferred if the preceding 15 contiguous 1M bars are not present",
        },
        "early_entry_benchmark_policy": {
            "signal": "first ever closed 1M micro-break trigger",
            "entry": "next exact 1M open after that trigger close",
            "stop": "beyond the frozen event extreme by the selected multiple of the prior 15 closed 1M-bar median range",
            "targets": "TP1=1R and TP2=2R recalculated from the Early Entry and its corresponding Stop",
            "horizon": "same configured duration from each entry; observation capped by the hard data cutoff",
            "cohort": "all episodes with a recorded first_trigger_time_ms, including episodes later INVALIDATED or not confirmed",
        },
        "horizon_hours": horizon_hours,
        "replay_15m_rows": len(replay_15m),
        "archive_1m_rows": len(one_minute),
        "archive_1m_coverage_start_ms": int(one_minute[0]["open_time_ms"]) if one_minute else None,
        "archive_1m_coverage_end_ms": int(one_minute[-1]["close_time_ms"]) if one_minute else None,
        "event_count": len(event_rows),
        "final_states": dict(transitions),
        "missing_event_15m": missing_event_15m,
        "missing_pre_event_1m": missing_pre_1m,
        "one_minute_gap_count": len(gaps),
        "archive_file_status": archive_status,
        "execution_summary": execution_summary,
        "scope_limitations": [
            "Only reversal events already emitted in the historical 15M Replay are armed; this does not measure events the upstream event detector never emitted.",
            "Execution outcomes are hypothetical OHLC touch proxies. Confirmed Entry uses the next 1M open after closed 15M acceptance; Early Entry uses the next 1M open after the first ever closed 1M micro-break. Each variant applies the same Stop/TP formula and horizon from its own Entry; price levels therefore differ between variants.",
            "Early Entry is simulated for every episode with a recorded first trigger, including those later INVALIDATED; do not condition Early performance on future confirmation when evaluating the Early signal.",
            "First-trigger context contains only the first closed 1M signal candle and the preceding 15 closed 1M candles; its next eligible Entry is the following 1M open.",
            "If the prior-15-bar history is incomplete or has zero median range, normalized first-trigger features are unavailable rather than estimated.",
            "Early-versus-Confirmed paired outcomes are conditional on episodes that eventually CONFIRMED and are therefore a timing comparison, not an unconditional Early signal quality estimate.",
            "A missing 1M or 15M bar is not interpolated; the affected episode is marked as a data gap or missing source.",
            "Initial micro-edge uses the immediately preceding 1M low/high; after a reclaim, a fresh local 1M edge is used for a new attempt.",
            "Re-arm is shadow-only and bounded by eight closed 15M candles; this does not alter Entry, SL, TP, AUTO or live order authority.",
            "Market candles after the explicit data cutoff are excluded. Confirmed-trade horizons that reach the cutoff are marked truncated; no next-day candles are inferred or fetched.",
        ],
        "episodes": outcomes,
        "detected_1m_gaps": gaps[:500],
    }
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay-csv", required=True, type=Path)
    parser.add_argument("--archive-db", required=True, type=Path)
    parser.add_argument("--start", required=True, help="UTC ISO date/time")
    parser.add_argument("--end", required=True, help="UTC ISO date/time")
    parser.add_argument("--horizon-hours", type=float, default=6.0)
    parser.add_argument("--data-cutoff", default=None,
                        help="inclusive UTC data cutoff; caps Replay candles, 1M candles, and execution observation")
    parser.add_argument("--stop-buffer-multipliers", default="1,2,3",
                        help="comma-separated positive multiples of prior 15-bar median 1M range")
    parser.add_argument("--output", type=Path, default=Path("TOP_BOTTOM_SHADOW_AUDIT.json"))
    parser.add_argument("--trades-csv", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        multipliers = tuple(float(x.strip()) for x in args.stop_buffer_multipliers.split(",") if x.strip())
    except ValueError as exc:
        raise SystemExit(f"Invalid --stop-buffer-multipliers: {exc}")
    report = run_audit(args.replay_csv, args.archive_db,
                       parse_utc_ms(args.start), parse_utc_ms(args.end),
                       args.horizon_hours, multipliers,
                       parse_utc_ms(args.data_cutoff) if args.data_cutoff else None)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    trades_csv = args.trades_csv or args.output.with_name(args.output.stem + "_trades.csv")
    trades_csv.parent.mkdir(parents=True, exist_ok=True)
    trade_fields = [
        "side", "event_time_ms", "event_type", "final_state", "confirmation_time_ms",
        "stop_buffer_multiple", "outcome", "entry_time_ms", "entry_price", "stop_price",
        "tp1_price", "tp2_price", "risk_price", "stop_buffer", "tp1_time_ms",
        "tp2_time_ms", "first_barrier_time_ms", "bars_held", "horizon_complete",
    ]
    with trades_csv.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=trade_fields, extrasaction="ignore")
        writer.writeheader()
        for episode in report["episodes"]:
            tests = episode.get("execution_tests") or []
            for test in tests:
                row = dict(episode)
                row.update(test)
                writer.writerow(row)
    print(json.dumps({k: v for k, v in report.items() if k != "episodes" and k != "detected_1m_gaps"},
                     ensure_ascii=False, indent=2))
    print(f"Saved: {args.output}")
    print(f"Saved: {trades_csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
