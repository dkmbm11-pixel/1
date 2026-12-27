import json
import unittest
from datetime import datetime, timedelta, timezone

from build_prebreakout_watch_outcome_audit import analyze_rows


def make_rows(future_bars=96, append_post_cutoff=False, direction="BEARISH"):
    base = datetime(2026, 1, 1, 0, 14, 59, 999000, tzinfo=timezone.utc)
    rows = []
    for index in range(15 + future_bars):
        stamp = base + timedelta(minutes=15 * index)
        row = {
            "time_utc": stamp.isoformat(timespec="milliseconds"),
            "replay_open": "100", "replay_high": "100.5", "replay_low": "98.5",
            "replay_close": "99",
            "decision_engine_v2_pre_breakout_watch_id": "W1" if index == 15 else "—",
            "decision_engine_v2_pre_breakout_watch_tier": "EARLY" if index == 15 else "—",
            "decision_engine_v2_breakout_watch_direction": direction if index == 15 else "—",
            "decision_engine_v2_breakout_watch_score": "60" if index == 15 else "—",
            "decision_engine_v2_breakout_watch_edge_touches": "2" if index == 15 else "—",
            "decision_engine_v2_breakout_compression_valid": "True" if index == 15 else "—",
            "decision_engine_v2_breakout_range_high": "101" if index == 15 else "—",
            "decision_engine_v2_breakout_range_low": "99.5" if index == 15 else "—",
            "decision_engine_v2_trend_regime": "MIXED_OR_TRANSITION",
            "structure_4h": "RANGE_OR_MIXED",
            "flow_spot_15m": "BEARISH", "flow_spot_1h": "BEARISH",
            "flow_spot_4h": "BULLISH", "flow_futures_15m": "BEARISH",
            "flow_futures_1h": "BEARISH",
            "decision_engine_v2_funding_rate_percent": "0.004",
            "decision_engine_v2_top_trader_positions_ratio": "1.9",
            "decision_engine_v2_top_trader_accounts_ratio": "2.8",
            "decision_engine_v2_open_interest_delta_15m": "-10",
            "decision_engine_v2_open_interest_delta_1h": "-20",
            "decision_engine_v2_open_interest_delta_4h": "-30",
            "decision_engine_v2_breakout_match_audit_events_json": "[]",
            "decision_engine_v2_core_watch_lifecycle_events_json": "[]",
            "decision_engine_v2_max_age_observation_events_json": "[]",
        }
        if index < 15:
            row["replay_low"] = "99.5"
            row["replay_close"] = "100"
        if index == 15:
            row.update({"replay_high": "100.5", "replay_low": "99.5", "replay_close": "99.8"})
        if index == 16:
            row["decision_engine_v2_breakout_match_audit_events_json"] = json.dumps([{
                "audit_class": "MATCHED_PRE_BREAKOUT_WATCH", "watch_id": "W1",
                "direction": direction, "breakout_time_utc": stamp.isoformat(timespec="milliseconds"),
                "breakout_detected_time_utc": stamp.isoformat(timespec="milliseconds"), "watch_tier": "EARLY",
            }])
        rows.append(row)
    if append_post_cutoff:
        after = base + timedelta(minutes=15 * (15 + future_bars))
        row = dict(rows[-1])
        row["time_utc"] = after.isoformat(timespec="milliseconds")
        row["decision_engine_v2_pre_breakout_watch_id"] = "W_AFTER"
        row["decision_engine_v2_pre_breakout_watch_tier"] = "EARLY"
        rows.append(row)
    return rows


class PrebreakoutWatchOutcomeAuditTests(unittest.TestCase):
    def test_next_open_proxy_and_directional_outcomes(self):
        rows = make_rows()
        report = analyze_rows(rows, rows[-1]["time_utc"])
        watch = report["watch_records"][0]
        self.assertEqual(watch["primary_status"], "DIRECT_BREAKOUT_MATCH")
        self.assertEqual(watch["outcomes"]["4h"]["entry_proxy_price"], 100.0)
        self.assertAlmostEqual(watch["outcomes"]["4h"]["directional_mfe_pct"], 1.5, places=6)
        self.assertAlmostEqual(watch["outcomes"]["4h"]["directional_mae_pct"], 0.5, places=6)
        self.assertTrue(watch["outcomes"]["4h"]["frozen_range_close_break"])
        self.assertTrue(watch["quality_proxy_4h"])

    def test_post_cutoff_watch_is_excluded(self):
        rows = make_rows(append_post_cutoff=True)
        report = analyze_rows(rows, rows[-2]["time_utc"])
        self.assertEqual(report["summary"]["watch_count"], 1)
        self.assertEqual(report["source"]["replay_rows_excluded_after_cutoff"], 1)
        self.assertFalse(report["post_cutoff_market_candles_used"])

    def test_incomplete_horizons_are_not_filled_with_future_data(self):
        rows = make_rows(future_bars=16)
        report = analyze_rows(rows, rows[-1]["time_utc"])
        watch = report["watch_records"][0]
        self.assertTrue(watch["outcomes"]["4h"]["complete"])
        self.assertFalse(watch["outcomes"]["12h"]["complete"])
        self.assertFalse(watch["outcomes"]["24h"]["complete"])
        self.assertIsNone(watch["outcomes"]["12h"]["directional_mfe_pct"])

    def test_unresolved_direction_has_no_directional_outcome(self):
        rows = make_rows(direction="UNRESOLVED")
        report = analyze_rows(rows, rows[-1]["time_utc"])
        watch = report["watch_records"][0]
        self.assertTrue(watch["outcomes"]["4h"]["complete"])
        self.assertFalse(watch["outcomes"]["4h"]["direction_valid"])
        self.assertIsNone(watch["outcomes"]["4h"]["directional_mfe_pct"])
        self.assertIsNone(watch["outcomes"]["4h"]["frozen_range_close_break"])
        self.assertIsNone(watch["quality_proxy_4h"])

    def test_first_bar_features_use_only_previous_closed_bars(self):
        rows = make_rows()
        report = analyze_rows(rows, rows[-1]["time_utc"])
        features = report["watch_records"][0]["first_bar_features"]
        self.assertEqual(features["previous_15m_range_sample_count"], 15)
        self.assertAlmostEqual(features["previous_15m_range_median"], 1.0)
        self.assertAlmostEqual(features["range_vs_previous_15m_median"], 1.0)


if __name__ == "__main__":
    unittest.main()
