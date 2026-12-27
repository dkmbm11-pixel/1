#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Synthetic chronology/no-lookahead tests for the Pre-Breakout sequence audit."""
import unittest
from build_prebreakout_sequence_audit import analyze_report


def watch(wid="W1", direction="BULLISH", close=1_060_000, triple=1_180_000,
          accept=1_900_000, retest=1_120_000, direct=False):
    return {
        "watch_id": wid, "signal_close_time_ms": 1_000_000,
        "signal_close_time_utc": "2026-12-01T00:14:59.999+00:00",
        "direction": direction, "initial_tier": "EARLY", "start_score": 58,
        "retrospective_direct_match": direct,
        "range_path": {
            "first_close_beyond_time_ms": close,
            "first_three_consecutive_1m_closes_beyond_time_ms": triple,
            "first_retest_time_ms": retest,
            "first_retest_status": "ACCEPTED_CLOSE_OUTSIDE",
        },
        "first_15m_close_acceptance_beyond_frozen_range_time_ms": accept,
        "outcomes_from_next_1m_open": {
            "4h": {"complete": True, "directional_mfe_pct": 1.2, "directional_mae_pct": 0.3, "directional_close_return_pct": 0.7},
            "12h": {"complete": True, "directional_mfe_pct": 1.8, "directional_mae_pct": 0.4, "directional_close_return_pct": 1.1},
            "24h": {"complete": True, "directional_mfe_pct": 2.4, "directional_mae_pct": 0.6, "directional_close_return_pct": 1.3},
        },
    }


def source(records, post_cutoff=False):
    return {
        "schema_version": "1.0", "symbol": "BTCUSDT",
        "data_cutoff_utc": "2026-12-25T23:59:59.999+00:00",
        "post_cutoff_market_candles_used": post_cutoff,
        "source": {"replay_15m_rows": 100, "archive_1m_rows_loaded": 10000},
        "watch_records": records,
    }


class PrebreakoutSequenceAuditTests(unittest.TestCase):
    def test_ordered_sequence_and_latency_are_chronological(self):
        report = analyze_report(source([watch()]))
        row = report["watch_records"][0]
        self.assertTrue(row["ordered_sequence"])
        self.assertEqual(row["first_1m_range_close_minutes"], 1.0)
        self.assertEqual(row["three_1m_closes_minutes"], 3.0)
        self.assertEqual(row["first_15m_acceptance_minutes"], 15.0)
        self.assertEqual(row["retest_relation"], "BEFORE_THREE_CLOSES")
        self.assertEqual(report["summary"]["all_watches"]["ordered_full_sequence_within_minutes"]["15"], 1)

    def test_acceptance_before_three_closes_is_not_strict_sequence(self):
        row = analyze_report(source([watch(accept=1_150_000)]))["watch_records"][0]
        self.assertFalse(row["ordered_sequence"])
        self.assertEqual(row["sequence_classification"], "15M_ACCEPTANCE_NOT_AFTER_THREE_CLOSES")

    def test_three_closes_must_follow_first_range_close(self):
        row = analyze_report(source([watch(triple=1_050_000)]))["watch_records"][0]
        self.assertFalse(row["ordered_sequence"])
        self.assertEqual(row["sequence_classification"], "THREE_CLOSES_NOT_AFTER_FIRST_RANGE_CLOSE")

    def test_unresolved_direction_is_not_directionally_qualified(self):
        report = analyze_report(source([watch(direction="UNRESOLVED")]))
        self.assertEqual(report["summary"]["all_watches"]["direction_valid_watch_count"], 0)
        self.assertFalse(report["watch_records"][0]["ordered_sequence"])

    def test_retrospective_label_does_not_change_sequence_classification(self):
        a = analyze_report(source([watch(direct=False)]))
        b = analyze_report(source([watch(direct=True)]))
        self.assertEqual(a["watch_records"][0]["ordered_sequence"], b["watch_records"][0]["ordered_sequence"])
        self.assertEqual(a["summary"]["all_watches"]["ordered_sequence_count"], 1)
        self.assertEqual(b["summary"]["all_watches"]["ordered_sequence_count"], 1)

    def test_post_cutoff_report_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "no-post-cutoff"):
            analyze_report(source([watch()], post_cutoff=True))

    def test_duplicate_watch_ids_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate Watch ID"):
            analyze_report(source([watch(), watch()]))

    def test_price_context_is_not_mislabelled_as_sequence_entry(self):
        context = analyze_report(source([watch()]))["summary"]["all_watches"]["watch_start_price_context_not_sequence_entry"]
        self.assertIn("not to a later sequence milestone", context["anchor"])
        self.assertEqual(context["4h_quality_proxy_count"], 1)


if __name__ == "__main__":
    unittest.main()
