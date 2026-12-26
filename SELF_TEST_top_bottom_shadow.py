#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic integration test for audit_top_bottom_shadow.py."""
import csv
import sqlite3
import tempfile
from pathlib import Path

from audit_top_bottom_shadow import run_audit, range_location_context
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
                "decision_engine_v2_reversal_short_event_candle_closed": "True",
                "decision_engine_v2_reversal_short_event_time_ms": 899_999,
                "decision_engine_v2_reversal_short_event_type": "BEARISH_UTAD_RECLAIM",
                "decision_engine_v2_reversal_short_sweep_extreme": 105,
            })
            writer.writerow({
                "close_time_ms": 1_799_999, "replay_open": 100, "replay_high": 100,
                "replay_low": 96, "replay_close": 97,
                "decision_engine_v2_reversal_short_event_candle_closed": "False",
                "decision_engine_v2_reversal_short_event_time_ms": "",
                "decision_engine_v2_reversal_short_event_type": "",
                "decision_engine_v2_reversal_short_sweep_extreme": "",
            })

        report = run_audit(replay, db, 899_999, 900_000, 0.5)
        assert report["event_count"] == 1, report
        assert report["archive_1m_rows"] == 16, report
        assert report["episodes"][0]["final_state"] == "CONFIRMED", report["episodes"][0]
        assert report["episodes"][0]["trigger_time_ms"] == 959_999, report["episodes"][0]
        assert report["episodes"][0]["confirmation_time_ms"] == 1_799_999, report["episodes"][0]
        assert report["location_diagnostics"]["episodes_with_context"] == 0, report["location_diagnostics"]
        print("chronological_shadow_audit_integration: PASS")


if __name__ == "__main__":
    run()
