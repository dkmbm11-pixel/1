#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic integration test for audit_top_bottom_shadow.py."""
import csv
import sqlite3
import tempfile
from pathlib import Path

from audit_top_bottom_shadow import (run_audit, range_location_context,
                                     load_1m_archive, simulate_confirmed_trade)
from top_bottom_detector_shadow import run_self_test


def run():
    detector_tests = run_self_test()
    assert detector_tests.get('rearm_after_reclaimed_micro_break') == 'PASS', detector_tests
    assert detector_tests.get('bounded_rearm_window') == 'PASS', detector_tests
    print(f"detector_unit_tests: PASS ({len(detector_tests)} cases)")

    # Location diagnostics must use only the fully closed bars before the event.
    fifteen = {}
    for i in range(96):
        close_ms = (i + 1) * 900_000 - 1
        fifteen[close_ms] = {
            "open_time_ms": close_ms - 899_999, "close_time_ms": close_ms,
            "open": 100 + i, "high": 101 + i, "low": 90 + i,
            "close": 100 + i,
        }
    event_ms = 96 * 900_000 + 899_999
    before = range_location_context(fifteen, event_ms, "SHORT", 196.0)
    fifteen[event_ms + 900_000] = {
        "open_time_ms": event_ms + 1, "close_time_ms": event_ms + 900_000,
        "open": 100, "high": 10000, "low": 1, "close": 100,
    }
    after_future_bar = range_location_context(fifteen, event_ms, "SHORT", 196.0)
    assert before == after_future_bar, (before, after_future_bar)
    assert before["24h"]["directional_edge_20pct"] is True, before
    assert before["4h"]["directional_edge_20pct"] is True, before
    print("no_lookahead_location_diagnostics: PASS")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / "vision.sqlite3"
        replay = root / "replay.csv"
        conn = sqlite3.connect(db)
        conn.executescript("""
            CREATE TABLE archive_files (
                market TEXT, symbol TEXT, interval TEXT, status TEXT, row_count INTEGER
            );
            CREATE TABLE klines (
                market TEXT, symbol TEXT, interval TEXT,
                open_time_ms INTEGER, close_time_ms INTEGER,
                open REAL, high REAL, low REAL, close REAL
            );
        """)
        conn.execute(
            "INSERT INTO archive_files VALUES('FUTURES','BTCUSDT','1m','READY',16)"
        )
        # The event 15M candle closes at 899999. The immediately prior 1M bar
        # has a low of 99; the first post-event 1M close breaks below it.
        for i in range(16):
            open_ms = 840_000 + i * 60_000
            close_ms = open_ms + 59_999
            if i == 0:
                o, h, lo, cl = 100.0, 101.0, 99.0, 100.0
            elif i == 1:
                o, h, lo, cl = 100.0, 100.5, 97.0, 98.0
            else:
                o, h, lo, cl = 98.0, 99.0, 96.0, 97.0
            conn.execute(
                "INSERT INTO klines VALUES(?,?,?,?,?,?,?,?,?)",
                ("FUTURES", "BTCUSDT", "1m", open_ms, close_ms, o, h, lo, cl),
            )
        # Complete the confirmation candle, then provide the post-confirmation
        # next-open Entry and enough price action to hit the benchmark targets.
        for j, (o, h, lo, cl) in enumerate([
            (100.0, 101.0, 99.0, 100.0),
            (100.0, 101.0, 91.0, 92.0),
            (92.0, 94.0, 65.0, 70.0),
        ]):
            open_ms = 1_800_000 + j * 60_000
            conn.execute(
                "INSERT INTO klines VALUES(?,?,?,?,?,?,?,?,?)",
                ("FUTURES", "BTCUSDT", "1m", open_ms, open_ms + 59_999, o, h, lo, cl),
            )
        conn.commit()
        conn.close()

        fields = [
            "close_time_ms", "replay_open", "replay_high", "replay_low", "replay_close",
            "decision_engine_v2_reversal_short_event_candle_closed",
            "decision_engine_v2_reversal_short_event_time_ms",
            "decision_engine_v2_reversal_short_event_type",
            "decision_engine_v2_reversal_short_sweep_extreme",
        ]
        with replay.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerow({
                "close_time_ms": 899_999, "replay_open": 100, "replay_high": 105,
                "replay_low": 98, "replay_close": 100,
                "decision_engine_v2_reversal_short_event_candle_closed": "False",
                "decision_engine_v2_reversal_short_event_time_ms": "",
                "decision_engine_v2_reversal_short_event_type": "",
                "decision_engine_v2_reversal_short_sweep_extreme": "",
            })
            # The engine publishes the closed-event flag on the following
            # Replay row while preserving the original event candle timestamp.
            writer.writerow({
                "close_time_ms": 1_799_999, "replay_open": 100, "replay_high": 100,
                "replay_low": 96, "replay_close": 97,
                "decision_engine_v2_reversal_short_event_candle_closed": "True",
                "decision_engine_v2_reversal_short_event_time_ms": 899_999,
                "decision_engine_v2_reversal_short_event_type": "BEARISH_UTAD_RECLAIM",
                "decision_engine_v2_reversal_short_sweep_extreme": 105,
            })

        report = run_audit(replay, db, 899_999, 900_000, 0.5)
        assert report["event_count"] == 1, report
        assert report["archive_1m_rows"] == 19, report
        assert report["episodes"][0]["final_state"] == "CONFIRMED", report["episodes"][0]
        assert report["episodes"][0]["trigger_time_ms"] == 959_999, report["episodes"][0]
        assert report["episodes"][0]["confirmation_time_ms"] == 1_799_999, report["episodes"][0]
        assert report["location_diagnostics"]["episodes_with_context"] == 0, report["location_diagnostics"]
        tests = report["episodes"][0]["execution_tests"]
        assert len(tests) == 3, tests
        assert all(x["outcome"] == "TP2_REACHED_AFTER_TP1" for x in tests), tests
        assert report["execution_summary"]["confirmed_episode_count"] == 1
        print("delayed_event_notification_deduplication: PASS")
        print("chronological_shadow_and_execution_audit_integration: PASS")
        # Backward-compatible marker for older local updater source validation.
        print("chronological_shadow_audit_integration: PASS (legacy validation alias)")

        # Current app monthly DB partitions must also be readable.
        monthly_root = root / "monthly_db"
        month_db = monthly_root / "2026" / "BTCUSDT_2026-12.db"
        month_db.parent.mkdir(parents=True)
        conn = sqlite3.connect(month_db)
        conn.execute("""
            CREATE TABLE ohlcv_candles (
                symbol TEXT, market TEXT, interval TEXT, open_time_ms INTEGER,
                close_time_ms INTEGER, open REAL, high REAL, low REAL, close REAL
            )
        """)
        conn.execute(
            "INSERT INTO ohlcv_candles VALUES(?,?,?,?,?,?,?,?,?)",
            ("BTCUSDT", "BINANCE_USDM_FUTURES", "1m", 0, 59_999, 100, 101, 99, 100),
        )
        conn.commit()
        conn.close()
        monthly_rows, monthly_status = load_1m_archive(monthly_root, 0, 60_000)
        assert len(monthly_rows) == 1 and monthly_rows[0]["open"] == 100, monthly_rows
        assert any(x.get("table") == "ohlcv_candles" for x in monthly_status), monthly_status
        print("monthly_market_database_loader: PASS")

        # Same-minute Stop and target touches are never presented as an unambiguous win.
        confirmation_ms = 899_999
        path = []
        for i in range(15):
            open_ms = i * 60_000
            path.append({
                "open_time_ms": open_ms, "close_time_ms": open_ms + 59_999,
                "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            })
        path.append({
            "open_time_ms": 900_000, "close_time_ms": 959_999,
            "open": 100.0, "high": 109.0, "low": 80.0, "close": 90.0,
        })
        path_by_open = {x["open_time_ms"]: x for x in path}
        ambiguous = simulate_confirmed_trade(
            "SHORT", 105.0, confirmation_ms, path, path_by_open, 0.1, 1.0
        )
        assert ambiguous["outcome"] == "AMBIGUOUS_STOP_AND_TARGET_SAME_1M_STOP_FIRST", ambiguous
        print("conservative_same_1m_ohlc_ambiguity: PASS")


if __name__ == "__main__":
    run()
