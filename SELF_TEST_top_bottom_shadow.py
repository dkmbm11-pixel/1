#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic integration test for audit_top_bottom_shadow.py."""
import csv
import sqlite3
import tempfile
from pathlib import Path

from audit_top_bottom_shadow import (run_audit, range_location_context,
                                     load_1m_archive, simulate_confirmed_trade,
                                     build_first_trigger_context)
from top_bottom_detector_shadow import run_self_test
from summarize_selected_sweep_reclaim import build_selected_cohort_report, write_trades_csv



def test_selected_setup_cohort_filter():
    root = Path(__file__).resolve().parent
    config = __import__("json").loads(
        (root / "BTCUSDT_SELECTED_SWEEP_RECLAIM_COHORT.json").read_text(encoding="utf-8")
    )
    episodes = []
    for index, setup in enumerate(config["setups"]):
        day = setup["date_utc"]
        base = int(__import__("datetime").datetime.fromisoformat(
            day + "T12:00:00+00:00"
        ).timestamp() * 1000)
        side = setup["side"]
        ref = float(setup["reference_entry_price"])

        def make_episode(event_ms, entry, state="CONFIRMED", suffix=""):
            return {
                "side": side,
                "event_time_ms": event_ms,
                "event_type": "TEST_" + setup["setup_id"] + suffix,
                "final_state": state,
                "first_trigger_time_ms": event_ms + 60_000 if suffix != "_FARTHER" else None,
                "trigger_time_ms": event_ms + 120_000,
                "confirmation_time_ms": event_ms + 900_000,
                "micro_break_attempts": 1,
                "reclaim_count": 0,
                "transitions": ([{"time_ms": event_ms + 60_000, "to": "EARLY_MICRO_BREAK"}]
                                if suffix == "_FARTHER" else []),
                "execution_tests": [
                    {
                        "stop_buffer_multiple": mult,
                        "entry_price": entry,
                        "stop_price": entry - 100 if side == "LONG" else entry + 100,
                        "tp1_price": entry + 100 if side == "LONG" else entry - 100,
                        "tp2_price": entry + 200 if side == "LONG" else entry - 200,
                        "outcome": "STOP_BEFORE_TP1" if suffix == "_NEAREST" else ("TP2_REACHED_AFTER_TP1" if mult < 3 else "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON"),
                        "risk_price": 100,
                        "stop_buffer": 10 * mult,
                        "bars_held": 20,
                    }
                    for mult in (1.0, 2.0, 3.0)
                ],
            }

        explicit_anchors = setup.get("include_event_times_utc")
        if explicit_anchors:
            explicit_ms = [
                int(__import__("datetime").datetime.fromisoformat(
                    anchor.replace("Z", "+00:00")
                ).timestamp() * 1000)
                for anchor in explicit_anchors
            ]
            assert len(explicit_ms) == 2, explicit_ms
            episodes.append(make_episode(explicit_ms[0], ref * 1.0005, suffix="_NEAREST"))
            episodes.append(make_episode(explicit_ms[1], ref * 1.003, suffix="_FARTHER"))
        else:
            episodes.append(make_episode(base, ref * 1.0005, suffix="_NEAREST"))
            episodes.append(make_episode(base + 1_800_000, ref * 1.003, suffix="_FARTHER"))

        invalidated_time = (explicit_ms[-1] + 3_600_000) if explicit_anchors else (base + 3_600_000)
        episodes.append(make_episode(invalidated_time, ref, state="INVALIDATED", suffix="_INVALIDATED"))

    episodes.append({
        "side": "SHORT", "event_time_ms": 1798378200000, "event_type": "OUT_OF_SCOPE_26DEC",
        "final_state": "CONFIRMED", "execution_tests": [],
    })
    audit = {
        "start_time_ms": 0, "end_time_ms": 1, "horizon_hours": 6,
        "replay_15m_rows": 1, "archive_1m_rows": 1,
        "archive_1m_coverage_start_ms": 0, "archive_1m_coverage_end_ms": 1,
        "missing_event_15m": 0, "missing_pre_event_1m": 0, "one_minute_gap_count": 0,
        "episodes": episodes,
    }
    report = build_selected_cohort_report(audit, config)
    assert report["selected_setup_count"] == 5, report
    assert report["selected_episode_count"] == 6, report
    assert len(report["selected_setups"]) == 5, report
    assert all(x["candidate_count"] >= 2 for x in report["selected_setups"]), report
    assert all(test["outcome"] == "STOP_BEFORE_TP1" for x in report["selected_setups"] for test in x["episode"]["execution_tests"]), report
    assert all(x["episode"]["event_type"].endswith("_NEAREST") for x in report["selected_setups"]), report
    assert all("26DEC" not in ep["event_type"] for x in report["selected_setups"] for ep in x["episodes"]), report

    long16_report = next(x for x in report["selected_setups"] if x["setup_id"] == "LONG_2026-12-16")
    assert len(long16_report["episodes"]) == 2, long16_report
    assert [x["event_time_utc"] for x in long16_report["episodes"]] == [
        "2026-12-16T16:44:59.999000Z", "2026-12-16T18:29:59.999000Z"
    ], long16_report["episodes"]
    assert {x["episode_role"] for x in long16_report["episodes"]} == {
        "primary_reference_match", "preserved_additional_episode"
    }
    assert report["stop_buffer_sensitivity"]["1x"]["selected_setups"] == 5
    assert report["episode_level_stop_buffer_sensitivity"]["1x"]["episode_rows"] == 6
    timing_rows = report["episode_timing_summary"]["per_episode"]
    assert len(timing_rows) == 6, timing_rows
    assert all(row["event_to_first_trigger_minutes"] == 1.0 for row in timing_rows), timing_rows
    assert all(row["first_to_latest_trigger_minutes"] == 1.0 for row in timing_rows), timing_rows
    assert all(row["latest_trigger_to_confirmation_minutes"] == 13.0 for row in timing_rows), timing_rows
    assert report["episode_timing_summary"]["first_trigger_source_counts"]["first_early_micro_break_transition"] >= 1

    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "selected_trades.csv"
        write_trades_csv(report, output)
        with output.open("r", encoding="utf-8-sig", newline="") as handle:
            trades = list(csv.DictReader(handle))
        assert len(trades) == 18, len(trades)
        long16_rows = [row for row in trades if row["setup_id"] == "LONG_2026-12-16"]
        assert len(long16_rows) == 6, long16_rows
        assert {row["event_time_utc"] for row in long16_rows} == {
            "2026-12-16T16:44:59.999000Z", "2026-12-16T18:29:59.999000Z"
        }
        assert {row["episode_count_for_setup"] for row in long16_rows} == {"2"}
        assert {row["first_trigger_time_utc"] for row in long16_rows} == {
            "2026-12-16T16:45:59.999000Z", "2026-12-16T18:30:59.999000Z"
        }
        assert all(float(row["event_to_first_trigger_minutes"]) == 1.0 for row in long16_rows)
        assert {row["micro_break_attempts"] for row in long16_rows} == {"1"}
        assert {row["setup_id"] for row in trades} == {x["setup_id"] for x in report["selected_setups"]}
    print("selected_setup_cohort_exact_anchor_filter: PASS")
    print("selected_setup_multi_episode_retention: PASS")
    print("selected_setup_trade_export: PASS")

def test_first_trigger_context_no_lookahead():
    baseline = {}
    for index in range(15):
        open_ms = index * 60_000
        close_ms = open_ms + 59_999
        baseline[close_ms] = {
            "open_time_ms": open_ms, "close_time_ms": close_ms,
            "open": 100.0, "high": 102.0, "low": 100.0, "close": 101.0,
        }
    trigger_ms = 15 * 60_000 + 59_999
    trigger_bar = {
        "open_time_ms": 15 * 60_000, "close_time_ms": trigger_ms,
        "open": 100.0, "high": 102.0, "low": 99.0, "close": 99.5,
    }
    before = build_first_trigger_context(
        "SHORT", 15 * 60_000 - 1, 110.0, 100.0, trigger_bar, baseline
    )
    assert before["prior_15_closed_1m_bar_count"] == 15, before
    assert before["prior_15_closed_1m_contiguous"] is True, before
    assert before["prior_15_closed_1m_median_range"] == 2.0, before
    assert before["edge_break_strength_in_prior_15x1m_median_ranges"] == 0.25, before
    assert before["trigger_range_in_prior_15x1m_median_ranges"] == 1.5, before
    assert before["directional_body_fraction_of_trigger_range"] == 0.166667, before
    assert before["favourable_close_location"] == 0.833333, before
    assert before["distance_from_sweep_extreme_in_prior_15x1m_median_ranges"] == 5.25, before

    future_bar = {
        "open_time_ms": trigger_ms + 1, "close_time_ms": trigger_ms + 60_000,
        "open": 99.5, "high": 1_000.0, "low": 1.0, "close": 500.0,
    }
    with_future = dict(baseline)
    with_future[future_bar["close_time_ms"]] = future_bar
    after = build_first_trigger_context(
        "SHORT", 15 * 60_000 - 1, 110.0, 100.0, trigger_bar, with_future
    )
    assert before == after, (before, after)
    print("first_trigger_context_uses_only_closed_signal_and_prior_15_bars: PASS")


def run():
    test_first_trigger_context_no_lookahead()
    test_selected_setup_cohort_filter()
    detector_tests = run_self_test()
    assert detector_tests.get('rearm_after_reclaimed_micro_break') == 'PASS', detector_tests
    assert detector_tests.get('first_trigger_preserved_across_rearm') == 'PASS', detector_tests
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

        report = run_audit(replay, db, 899_999, 900_000, 0.5, data_cutoff_ms=1_919_999)
        assert report["event_count"] == 1, report
        assert report["data_cutoff_ms"] == 1_919_999, report
        assert report["post_cutoff_market_candles_used"] is False, report
        assert report["archive_1m_rows"] == 18, report
        assert report["archive_1m_coverage_end_ms"] == 1_919_999, report
        assert report["episodes"][0]["final_state"] == "CONFIRMED", report["episodes"][0]
        assert report["episodes"][0]["first_trigger_time_ms"] == 959_999, report["episodes"][0]
        assert report["episodes"][0]["trigger_time_ms"] == 959_999, report["episodes"][0]
        trigger_context = report["episodes"][0]["first_trigger_context"]
        assert trigger_context["signal_close_time_ms"] == 959_999, trigger_context
        assert trigger_context["entry_not_before_time_ms"] == 960_000, trigger_context
        assert trigger_context["trigger_candle"] == {
            "open": 100.0, "high": 100.5, "low": 97.0, "close": 98.0, "range": 3.5
        }, trigger_context
        assert trigger_context["favourable_edge_break_distance"] == 1.0, trigger_context
        assert trigger_context["directional_body_fraction_of_trigger_range"] == 0.571429, trigger_context
        assert trigger_context["favourable_close_location"] == 0.714286, trigger_context
        assert trigger_context["prior_15_closed_1m_bar_count"] == 1, trigger_context
        assert trigger_context["prior_15_closed_1m_contiguous"] is False, trigger_context
        assert trigger_context["prior_15_closed_1m_median_range"] is None, trigger_context
        assert trigger_context["edge_break_strength_in_prior_15x1m_median_ranges"] is None, trigger_context
        assert trigger_context["no_future_data_used"] is True, trigger_context
        assert report["first_trigger_context_version"] == "1.0"
        assert report["episodes"][0]["confirmation_time_ms"] == 1_799_999, report["episodes"][0]
        assert report["location_diagnostics"]["episodes_with_context"] == 0, report["location_diagnostics"]
        tests = report["episodes"][0]["execution_tests"]
        assert len(tests) == 3, tests
        assert tests[0]["outcome"] == "TP1_REACHED_TP2_UNREACHED_HORIZON_TRUNCATED", tests[0]
        assert all(x["outcome"].endswith("_HORIZON_TRUNCATED") for x in tests), tests
        assert all(x["horizon_complete"] is False for x in tests), tests
        assert all(x["last_observed_close_ms"] == 1_919_999 for x in tests), tests
        assert report["execution_summary"]["confirmed_episode_count"] == 1
        print("explicit_data_cutoff_excludes_next_day_bars: PASS")
        print("delayed_event_notification_deduplication: PASS")
        print("first_trigger_timestamp_export: PASS")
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
