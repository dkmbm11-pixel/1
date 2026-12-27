#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for the local 1m historical backfill tool."""
import sqlite3
import tempfile
from pathlib import Path

from backfill_top_bottom_1m import (
    expected_open_times, group_missing_minutes, parse_utc_ms, run_backfill,
)

def fake_fetcher(bases, path, params, *, timestamp_field=0, limit=1000, max_pages=250):
    assert path == "/fapi/v1/klines"
    assert params["symbol"] == "BTCUSDT"
    assert params["interval"] == "1m"
    rows = []
    stamp = int(params["startTime"])
    end = int(params["endTime"])
    while stamp <= end:
        # Binance Kline wire schema: open, OHLC, base volume, close, ...
        rows.append([
            stamp, "100", "102", "99", "101", "1",
            stamp + 59_999, "100", 10, "0.4", "40", "0",
        ])
        stamp += 60_000
    return rows, 1

def test_range_helpers():
    start = parse_utc_ms("2026-11-25T00:00:00Z")
    end = parse_utc_ms("2026-11-25T00:04:00Z")
    assert list(expected_open_times(start, end)) == [
        start, start + 60_000, start + 120_000, start + 180_000
    ]
    missing = group_missing_minutes(expected_open_times(start, end), {start, start + 120_000})
    assert len(missing) == 2 and sum(x["missing_minutes"] for x in missing) == 2, missing
    print("minute_aligned_utc_range_and_gap_grouping: PASS")

def test_backfill_and_idempotency():
    start = parse_utc_ms("2026-11-25T00:00:00Z")
    end = parse_utc_ms("2026-11-25T00:04:00Z")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        first = run_backfill(root, start, end, fetcher=fake_fetcher, now_ms=end + 60_000)
        assert first["status"] == "COMPLETE", first
        assert first["database_rows_inserted"] == 4, first
        assert first["covered_minutes_after_backfill"] == 4, first
        second = run_backfill(root, start, end, fetcher=fake_fetcher, now_ms=end + 60_000)
        assert second["status"] == "COMPLETE", second
        assert second["database_rows_inserted"] == 0, second
        assert second["already_present_matching"] == 4, second
        db = root / "market_database_local" / "2026" / "BTCUSDT_2026-11.db"
        conn = sqlite3.connect(db)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM ohlcv_candles WHERE symbol='BTCUSDT' "
                "AND market='BINANCE_USDM_FUTURES' AND interval='1m'"
            ).fetchone()[0]
        finally:
            conn.close()
        assert count == 4, count
    print("monthly_database_backfill_and_idempotency: PASS")

def test_conflict_aborts_before_write():
    start = parse_utc_ms("2026-11-25T00:00:00Z")
    end = parse_utc_ms("2026-11-25T00:01:00Z")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # Seed a candle with values that differ from the public API fixture.
        from binance_market_database import MonthlyMarketDatabase
        manager = MonthlyMarketDatabase(root)
        manager.save_candles([{
            "symbol":"BTCUSDT","market":"BINANCE_USDM_FUTURES","interval":"1m",
            "open_time_ms":start,"close_time_ms":start+59_999,
            "open":90,"high":92,"low":89,"close":91,"volume":1,
        }], source="EXISTING_TEST_SOURCE", default_market="BINANCE_USDM_FUTURES")
        try:
            run_backfill(root, start, end, fetcher=fake_fetcher, now_ms=end+60_000)
        except ValueError as exc:
            assert "conflicts" in str(exc).lower(), exc
        else:
            raise AssertionError("Conflicting OHLC was not rejected")
        conn = sqlite3.connect(manager.db_path("2026-11"))
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM ohlcv_candles WHERE open_time_ms=?", (start,)
            ).fetchone()[0]
        finally:
            conn.close()
        assert count == 1, count
    print("existing_ohlc_conflict_protection: PASS")


def test_tail_backfill_execution_window_contract():
    start = parse_utc_ms("2026-12-26T13:07:00Z")
    end = parse_utc_ms("2026-12-26T21:38:00Z")
    assert len(expected_open_times(start, end)) == 511

    root = Path(__file__).resolve().parent
    launcher = (root / "BACKFILL_TOP_BOTTOM_1M_TAIL_LOCAL.bat").read_text(encoding="utf-8")
    for marker in (
        "2026-12-26 13:07",
        "2026-12-26 21:38",
        '--start "2026-12-26T13:07:00Z"',
        '--end-exclusive "2026-12-26T21:38:00Z"',
        "TOP_BOTTOM_1M_TAIL_BACKFILL_REPORT.json",
    ):
        assert marker in launcher, marker

    updater = (root / "UPDATE_Binance_1.0.ps1").read_text(encoding="utf-8")
    assert "BACKFILL_TOP_BOTTOM_1M_TAIL_LOCAL.bat" in updater
    batch_updater = (root / "UPDATE_Binance_1.0.bat").read_text(encoding="utf-8")
    for source in (updater, batch_updater):
        assert r"$blob.content -replace '\\s',''" not in source
        assert r"$blob.content -replace '\s',''" in source
    print("tail_backfill_execution_window_contract: PASS")
    print("github_blob_base64_fallback_regex: PASS")

def main():
    test_range_helpers()
    test_backfill_and_idempotency()
    test_conflict_aborts_before_write()
    test_tail_backfill_execution_window_contract()
    print("TOP-BOTTOM 1M BACKFILL SELF-TEST PASSED")

if __name__ == "__main__":
    main()
