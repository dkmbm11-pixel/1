#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synthetic no-lookahead tests for the Pre-Breakout Watch 1M audit."""
import unittest
from datetime import datetime, timezone

from build_prebreakout_watch_1m_audit import analyze_watch_cohort


BASE = int(datetime(2026, 12, 1, 0, 14, 59, 999000, tzinfo=timezone.utc).timestamp() * 1000)
INTERVAL_15M = 15 * 60_000
CUTOFF = BASE + 60 * 60 * 1000


def replay_row(close_ms, watch_id="—", **extra):
    row = {
        "close_time_ms": str(close_ms),
        "replay_open": "100",
        "replay_high": "100.5",
        "replay_low": "99.5",
        "replay_close": "100",
        "decision_engine_v2_pre_breakout_watch_id": watch_id,
        "decision_engine_v2_pre_breakout_watch_tier": "EARLY",
        "decision_engine_v2_breakout_watch_direction": "BULLISH",
        "decision_engine_v2_breakout_watch_score": "58",
        "decision_engine_v2_breakout_watch_edge_touches": "2",
        "decision_engine_v2_breakout_range_high": "101",
        "decision_engine_v2_breakout_range_low": "95",
        "decision_engine_v2_breakout_compression_valid": "True",
        "decision_engine_v2_trend_regime": "MIXED_OR_TRANSITION",
        "structure_4h": "RANGE_OR_MIXED",
        "flow_spot_1h": "BULLISH",
        "flow_futures_1h": "BULLISH",
        "decision_engine_v2_breakout_match_audit_events_json": "[]",
    }
    row.update(extra)
    return row


def minute(open_ms, open_price, high, low, close):
    return {
        "open_time_ms": open_ms,
        "close_time_ms": open_ms + 59_999,
        "open": open_price,
        "high": high,
        "low": low,
        "close": close,
    }


class PrebreakoutWatch1MAuditTests(unittest.TestCase):
    def test_range_break_acceptance_retest_and_micro_break(self):
        start = BASE + 1
        previous = minute(start - 60_000, 100.0, 100.2, 99.8, 100.0)
        bars = [
            minute(start, 100.0, 102.0, 99.9, 101.5),            # range close + local micro-break
            minute(start + 60_000, 101.5, 101.9, 101.1, 101.6), # remains outside
            minute(start + 120_000, 101.4, 101.7, 100.8, 101.3),# retest, accepted close
            minute(start + 180_000, 101.3, 101.8, 101.2, 101.5),
        ]
        rows = [replay_row(BASE, "W1"), replay_row(BASE + INTERVAL_15M, replay_close="102")]
        report = analyze_watch_cohort(rows, [previous] + bars, CUTOFF)
        watch = report["watch_records"][0]
        path = watch["range_path"]
        self.assertEqual(path["first_close_beyond_time_ms"], start + 59_999)
        self.assertEqual(path["first_three_consecutive_1m_closes_beyond_time_ms"], start + 120_000 + 59_999)
        self.assertEqual(path["first_retest_status"], "ACCEPTED_CLOSE_OUTSIDE")
        self.assertEqual(watch["micro_break_attempt_count"], 1)
        self.assertEqual(watch["micro_break_attempts"][0]["micro_edge"], 100.2)
        self.assertEqual(watch["micro_break_attempts"][0]["next_1m_entry_price"], 101.5)
        self.assertEqual(watch["first_15m_close_acceptance_beyond_frozen_range_time_ms"], BASE + INTERVAL_15M)
        self.assertFalse(watch["outcomes_from_next_1m_open"]["4h"]["complete"])

    def test_milestone_entries_use_next_1m_open_after_closed_trigger(self):
        start = BASE + 1
        previous = minute(start - 60_000, 100.0, 100.2, 99.8, 100.0)
        bars = [minute(start,100,102,99.9,101.5), minute(start+60_000,101.5,101.9,101.1,101.6),
                minute(start+120_000,101.6,101.7,100.8,101.3), minute(start+180_000,101.3,101.8,101.2,101.5),
                minute(BASE+INTERVAL_15M+1,102,102.2,101.8,102.1)]
        rows=[replay_row(BASE,"W_EXEC"),replay_row(BASE+INTERVAL_15M,replay_close="102",replay_open="101.5",replay_high="102.1",replay_low="101.4")]
        watch=analyze_watch_cohort(rows,[previous]+bars,CUTOFF)["watch_records"][0]
        stages=watch["milestone_execution"]
        first=stages["first_1m_range_close"]
        self.assertEqual(first["status"],"EXECUTABLE_NEXT_1M_OPEN")
        self.assertEqual(first["decision_time_ms"],BASE+60_000)
        self.assertEqual(first["entry_open_time_ms"],BASE+60_001)
        self.assertEqual(first["entry_open_price"],101.5)
        self.assertEqual(first["trigger_candle"]["timeframe"],"1m")
        third=stages["three_consecutive_1m_closes"]
        self.assertEqual(third["entry_open_time_ms"],BASE+180_001)
        self.assertEqual(third["entry_open_price"],101.3)
        accept=stages["first_15m_acceptance"]
        self.assertEqual(accept["entry_open_time_ms"],BASE+INTERVAL_15M+1)
        self.assertEqual(accept["entry_open_price"],102.0)
        self.assertEqual(accept["trigger_candle"]["timeframe"],"15m")

    def test_milestone_is_not_executable_without_next_one_minute_candle(self):
        start=BASE+1
        watch=analyze_watch_cohort([replay_row(BASE,"W_NO_NEXT")],[minute(start-60_000,100,100.2,99.8,100),minute(start,100,102,99.9,101.5)],CUTOFF)["watch_records"][0]
        stage=watch["milestone_execution"]["first_1m_range_close"]
        self.assertEqual(stage["status"],"NO_NEXT_1M_CANDLE_AT_EXECUTION")
        self.assertIsNone(stage["entry_open_price"])

    def test_micro_reclaim_allows_fresh_local_edge_attempt(self):
        start = BASE + 1
        previous = minute(start - 60_000, 100.0, 100.2, 99.8, 100.0)
        bars = [
            minute(start, 100.0, 101.0, 99.9, 100.8),              # break prev high 100.2
            minute(start + 60_000, 100.8, 100.9, 99.7, 100.0),     # reclaim 100.2
            minute(start + 120_000, 100.0, 100.5, 99.9, 100.4),    # break fresh prev high 100.9? No
            minute(start + 180_000, 100.4, 101.1, 100.3, 101.0),   # break fresh prev high 100.5
        ]
        report = analyze_watch_cohort([replay_row(BASE, "W2")], [previous] + bars, CUTOFF)
        watch = report["watch_records"][0]
        self.assertEqual(watch["micro_reclaim_count"], 1)
        self.assertEqual(watch["micro_break_attempt_count"], 2)
        self.assertEqual(watch["micro_break_attempts"][1]["micro_edge"], 100.5)

    def test_short_direction_uses_previous_low_and_lower_range_edge(self):
        start = BASE + 1
        prior = minute(start - 60_000, 100.0, 100.2, 99.8, 100.0)
        bars = [
            minute(start, 100.0, 100.1, 98.0, 98.5),
            minute(start + 60_000, 98.5, 99.0, 98.0, 98.2),
        ]
        first = replay_row(BASE, "WS", **{
            "decision_engine_v2_breakout_watch_direction": "BEARISH",
            "decision_engine_v2_breakout_range_high": "105",
            "decision_engine_v2_breakout_range_low": "99",
        })
        report = analyze_watch_cohort([first], [prior] + bars, CUTOFF)
        watch = report["watch_records"][0]
        self.assertEqual(watch["frozen_directional_range_edge"], 99.0)
        self.assertEqual(watch["micro_break_attempt_count"], 1)
        self.assertEqual(watch["micro_break_attempts"][0]["micro_edge"], 99.8)
        self.assertEqual(watch["range_path"]["first_close_beyond_time_ms"], start + 59_999)

    def test_watch_ids_group_once_and_direct_match_is_retrospective(self):
        start = BASE + 1
        prev = minute(start - 60_000, 100.0, 100.2, 99.8, 100.0)
        bars = [minute(start, 100, 102, 99.8, 101.5)]
        first = replay_row(BASE, "W4")
        continued = replay_row(BASE + 15 * 60_000, "W4", **{
            "decision_engine_v2_breakout_match_audit_events_json":
            '[{"audit_class":"MATCHED_PRE_BREAKOUT_WATCH","watch_id":"W4"}]'
        })
        report = analyze_watch_cohort([first, continued], [prev] + bars, CUTOFF)
        self.assertEqual(report["summary"]["all_watches"]["watch_count"], 1)
        watch = report["watch_records"][0]
        self.assertTrue(watch["retrospective_direct_match"])
        self.assertEqual(watch["direct_breakout_match_event_count"], 1)

    def test_first_gap_stops_sequence_and_is_not_interpolated(self):
        start = BASE + 1
        prev = minute(start - 60_000, 100, 100.2, 99.8, 100)
        bars = [
            minute(start, 100, 102, 99.9, 101.5),
            minute(start + 120_000, 101.5, 102, 101, 101.7), # one missing minute
        ]
        report = analyze_watch_cohort([replay_row(BASE, "W5")], [prev] + bars, CUTOFF)
        watch = report["watch_records"][0]
        self.assertEqual(watch["contiguous_1m_sequence_bar_count"], 1)
        self.assertEqual(watch["first_1m_gap_expected_open_time_ms"], start + 60_000)
        self.assertFalse(watch["outcomes_from_next_1m_open"]["4h"]["complete"])


if __name__ == "__main__":
    unittest.main()
