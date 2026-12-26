#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Chronological shadow audit over the private Binance Vision 1M cache.

Uses only already-closed Replay 15M event rows and verified local 1M archive
candles. It never writes to the database, imports the production engine, or
places orders. Missing bars are reported, never interpolated.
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
                # Keep the event's own 15M candle row, not later repeated state rows.
                if close_ms == event_ms:
                    events[key] = dict(row)
    return rows, events


def load_1m_archive(path: Path, start_ms: int, end_ms: int):
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        status = conn.execute("""
            SELECT status, COUNT(*) AS files, SUM(row_count) AS declared_rows
            FROM archive_files
            WHERE market='FUTURES' AND symbol='BTCUSDT' AND interval='1m'
            GROUP BY status
        """).fetchall()
        rows = conn.execute("""
            SELECT open_time_ms, close_time_ms, open, high, low, close
            FROM klines
            WHERE market='FUTURES' AND symbol='BTCUSDT' AND interval='1m'
              AND open_time_ms >= ? AND open_time_ms <= ?
            ORDER BY open_time_ms
        """, (start_ms - INTERVAL_1M, end_ms)).fetchall()
        return [dict(r) for r in rows], [dict(r) for r in status]
    finally:
        conn.close()


def run_audit(replay_csv: Path, archive_db: Path, start_ms: int, end_ms: int,
              horizon_hours: float = 6.0):
    if end_ms <= start_ms:
        raise ValueError("end must be after start")
    if not replay_csv.is_file():
        raise FileNotFoundError(f"Replay CSV not found: {replay_csv}")
    if not archive_db.is_file():
        raise FileNotFoundError(f"Binance Vision archive DB not found: {archive_db}")
    horizon_ms = int(horizon_hours * 3_600_000)
    replay_15m, events = load_replay(replay_csv, start_ms, end_ms, end_ms + horizon_ms)
    one_minute, archive_status = load_1m_archive(
        archive_db, start_ms, end_ms + horizon_ms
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

        horizon_end = min(end_ms + int(horizon_hours * 3_600_000),
                          event_ms + int(horizon_hours * 3_600_000))
        relevant_1m = [x for x in one_minute
                       if event_ms < int(x["close_time_ms"]) <= horizon_end]
        seen_transitions = []
        last_state = watch.state
        for bar in relevant_1m:
            result = watch.process_1m(bar, int(bar["close_time_ms"]) + 1)
            if result["state"] != last_state:
                seen_transitions.append({
                    "time_ms": int(bar["close_time_ms"]),
                    "from": last_state, "to": result["state"],
                    "reason": result["reason"],
                })
                last_state = result["state"]
            close_ms = int(bar["close_time_ms"])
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
        outcomes.append({
            "side": side, "event_time_ms": event_ms, "event_type": event_type,
            "prior_range_location": location_context,
            "event_extreme": extreme, "candidate_edge_1m": edge,
            "final_state": snap["state"], "reason": snap["reason"],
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
        })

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
        "horizon_hours": horizon_hours,
        "replay_15m_rows": len(replay_15m),
        "archive_1m_rows": len(one_minute),
        "event_count": len(event_rows),
        "final_states": dict(transitions),
        "missing_event_15m": missing_event_15m,
        "missing_pre_event_1m": missing_pre_1m,
        "one_minute_gap_count": len(gaps),
        "archive_file_status": archive_status,
        "scope_limitations": [
            "Only reversal events already emitted in the historical 15M Replay are armed; this does not measure events the upstream event detector never emitted.",
            "This audit measures state recognition and timing, not fills, PnL, TP/SL, fees, spread or slippage.",
            "A missing 1M or 15M bar is not interpolated; the affected episode is marked as a data gap or missing source.",
            "Initial micro-edge uses the immediately preceding 1M low/high; after a reclaim, a fresh local 1M edge is used for a new attempt.",
            "Re-arm is shadow-only and bounded by eight closed 15M candles; this does not alter Entry, SL, TP, AUTO or live order authority.",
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
    parser.add_argument("--output", type=Path, default=Path("TOP_BOTTOM_SHADOW_AUDIT.json"))
    args = parser.parse_args(argv)
    report = run_audit(args.replay_csv, args.archive_db,
                       parse_utc_ms(args.start), parse_utc_ms(args.end),
                       args.horizon_hours)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "episodes" and k != "detected_1m_gaps"},
                     ensure_ascii=False, indent=2))
    print(f"Saved: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
