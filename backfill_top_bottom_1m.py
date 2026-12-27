#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Backfill missing BTCUSDT USD-M Futures 1m candles into the local monthly DB.

Uses Binance's unauthenticated public klines endpoint. Existing candles are never
overwritten. Overlapping timestamps are checked for OHLC conflicts before writes.
The end timestamp is exclusive and both boundaries must align to a UTC minute.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from binance_market_collector import (
    FUTURES_BASES,
    _fetch_paged,
    _normalize_kline,
    utc_now_ms,
)
from binance_market_database import MonthlyMarketDatabase

SYMBOL = "BTCUSDT"
MARKET = "BINANCE_USDM_FUTURES"
INTERVAL = "1m"
SOURCE = "BINANCE_USDM_PUBLIC_KLINES"
STEP_MS = 60_000
DEFAULT_START = "2026-12-17T00:46:00Z"
DEFAULT_END_EXCLUSIVE = "2026-12-26T00:00:00Z"


def parse_utc_ms(value: str) -> int:
    text = str(value or "").strip()
    if not text:
        raise ValueError("UTC timestamp is required.")
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        raise ValueError("Timestamp must include a UTC offset or trailing Z.")
    return int(parsed.astimezone(timezone.utc).timestamp() * 1000)


def expected_open_times(start_ms: int, end_exclusive_ms: int) -> range:
    if start_ms % STEP_MS or end_exclusive_ms % STEP_MS:
        raise ValueError("Start and exclusive end must align to exact UTC minute boundaries.")
    if end_exclusive_ms <= start_ms:
        raise ValueError("End UTC must be later than Start UTC.")
    return range(start_ms, end_exclusive_ms, STEP_MS)


def fetch_candles(start_ms: int, end_exclusive_ms: int, *, now_ms=None, fetcher=None):
    now_ms = int(now_ms if now_ms is not None else utc_now_ms())
    if end_exclusive_ms > now_ms:
        raise ValueError("Backfill end is in the future; only fully closed candles are allowed.")
    request = fetcher or _fetch_paged
    rows, pages = request(
        FUTURES_BASES,
        "/fapi/v1/klines",
        {
            "symbol": SYMBOL,
            "interval": INTERVAL,
            "startTime": int(start_ms),
            "endTime": int(end_exclusive_ms) - 1,
            "limit": 1000,
        },
        timestamp_field=0,
        limit=1000,
        max_pages=250,
    )
    by_open = {}
    rejected = 0
    for raw in rows:
        candle = _normalize_kline(raw, MARKET, INTERVAL)
        if candle is None:
            rejected += 1
            continue
        opened = int(candle["open_time_ms"])
        closed = int(candle["close_time_ms"])
        if opened < start_ms or opened >= end_exclusive_ms:
            continue
        if opened % STEP_MS or closed != opened + STEP_MS - 1:
            raise ValueError(f"Binance returned a misaligned 1m candle: {opened}/{closed}")
        if closed >= now_ms:
            continue
        if opened in by_open:
            raise ValueError(f"Binance returned a duplicate 1m timestamp: {opened}")
        by_open[opened] = candle
    return [by_open[key] for key in sorted(by_open)], int(pages), rejected


def _ohlc_equal(left, right):
    return all(
        math.isclose(float(left[key]), float(right[key]), rel_tol=1e-10, abs_tol=1e-8)
        for key in ("open", "high", "low", "close")
    )


def read_existing_candles(manager: MonthlyMarketDatabase, start_ms: int, end_exclusive_ms: int):
    existing = {}
    for path in sorted(manager.root.glob("*/*.db")):
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
            try:
                tables = {
                    str(row[0]) for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                if "ohlcv_candles" not in tables:
                    continue
                rows = conn.execute(
                    """
                    SELECT open_time_ms, open, high, low, close
                    FROM ohlcv_candles
                    WHERE symbol=? AND market=? AND interval=?
                      AND open_time_ms>=? AND open_time_ms<?
                    ORDER BY open_time_ms
                    """,
                    (SYMBOL, MARKET, INTERVAL, start_ms, end_exclusive_ms),
                ).fetchall()
                for row in rows:
                    opened = int(row[0])
                    item = {
                        "open": float(row[1]), "high": float(row[2]),
                        "low": float(row[3]), "close": float(row[4]),
                    }
                    previous = existing.get(opened)
                    if previous is not None and not _ohlc_equal(previous, item):
                        raise ValueError(
                            f"Conflicting existing OHLC rows at {opened}; "
                            "no data was changed."
                        )
                    existing.setdefault(opened, item)
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise RuntimeError(f"Could not inspect monthly database {path}: {exc}") from exc
    return existing


def group_missing_minutes(expected, present):
    ranges = []
    first = last = None
    count = 0
    for stamp in expected:
        if stamp in present:
            if first is not None:
                ranges.append({
                    "start_utc": datetime.fromtimestamp(first / 1000, timezone.utc).isoformat(),
                    "end_utc": datetime.fromtimestamp((last + STEP_MS) / 1000, timezone.utc).isoformat(),
                    "missing_minutes": count,
                })
                first = last = None
                count = 0
        else:
            if first is None:
                first = stamp
            last = stamp
            count += 1
    if first is not None:
        ranges.append({
            "start_utc": datetime.fromtimestamp(first / 1000, timezone.utc).isoformat(),
            "end_utc": datetime.fromtimestamp((last + STEP_MS) / 1000, timezone.utc).isoformat(),
            "missing_minutes": count,
        })
    return ranges


def run_backfill(project_root, start_ms, end_exclusive_ms, *, fetcher=None, now_ms=None):
    expected = expected_open_times(start_ms, end_exclusive_ms)
    manager = MonthlyMarketDatabase(project_root, symbol=SYMBOL)
    before = read_existing_candles(manager, start_ms, end_exclusive_ms)
    fetched, pages, rejected = fetch_candles(
        start_ms, end_exclusive_ms, now_ms=now_ms, fetcher=fetcher
    )
    fetched_by_open = {int(row["open_time_ms"]): row for row in fetched}

    conflicts = []
    to_save = []
    already_present = 0
    for stamp, candle in fetched_by_open.items():
        old = before.get(stamp)
        if old is None:
            to_save.append(candle)
        elif _ohlc_equal(old, candle):
            already_present += 1
        else:
            conflicts.append(stamp)
    if conflicts:
        raise ValueError(
            "Fetched Binance OHLC conflicts with existing DB candles at: "
            + ", ".join(str(x) for x in conflicts[:10])
            + ". No rows were written."
        )

    save_result = manager.save_candles(
        to_save,
        source=SOURCE,
        default_market=MARKET,
        captured_at_ms=int(now_ms if now_ms is not None else utc_now_ms()),
    )
    after = read_existing_candles(manager, start_ms, end_exclusive_ms)
    missing = group_missing_minutes(expected, set(after))
    expected_count = len(expected)
    covered_count = expected_count - sum(x["missing_minutes"] for x in missing)
    report = {
        "purpose": "local-only historical BTCUSDT USD-M Futures 1m backfill for Sweep/Reclaim Replay audit",
        "source": "Binance USD-M Futures public /fapi/v1/klines",
        "api_key_required": False,
        "symbol": SYMBOL,
        "market": MARKET,
        "interval": INTERVAL,
        "start_utc_inclusive": datetime.fromtimestamp(start_ms / 1000, timezone.utc).isoformat(),
        "end_utc_exclusive": datetime.fromtimestamp(end_exclusive_ms / 1000, timezone.utc).isoformat(),
        "expected_minutes": expected_count,
        "api_pages": pages,
        "api_candles_received": len(fetched),
        "api_rows_rejected": rejected,
        "already_present_matching": already_present,
        "database_rows_inserted": int(save_result.get("inserted") or 0),
        "database_rows_rejected": int(save_result.get("rejected") or 0),
        "updated_months": save_result.get("months") or [],
        "covered_minutes_after_backfill": covered_count,
        "missing_minutes_after_backfill": expected_count - covered_count,
        "missing_ranges": missing,
        "database_root": str(manager.root),
        "status": "COMPLETE" if not missing else "PARTIAL",
        "overwrite_policy": "existing OHLC values are never overwritten; conflicts abort before writes",
        "idempotent": True,
    }
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--start", default=DEFAULT_START, help="UTC inclusive, minute-aligned")
    parser.add_argument("--end-exclusive", default=DEFAULT_END_EXCLUSIVE,
                        help="UTC exclusive, minute-aligned")
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        start_ms = parse_utc_ms(args.start)
        end_ms = parse_utc_ms(args.end_exclusive)
        report = run_backfill(args.root, start_ms, end_ms)
        output = args.report or (
            Path(args.root) / "local_replay_reports" / "TOP_BOTTOM_1M_BACKFILL_REPORT.json"
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print(f"Saved report: {output}")
        return 0 if report["status"] == "COMPLETE" else 2
    except Exception as exc:
        print(f"BACKFILL FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
