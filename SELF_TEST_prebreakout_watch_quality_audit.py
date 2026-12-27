import unittest

from build_prebreakout_watch_quality_audit import analyze_rows


CUTOFF = "2026-12-25T23:59:59.999Z"


def row(time_utc, watch_id="—", tier="—", **extra):
    value = {
        "time_utc": time_utc,
        "decision_engine_v2_pre_breakout_watch_id": watch_id,
        "decision_engine_v2_pre_breakout_watch_tier": tier,
        "decision_engine_v2_breakout_watch_direction": "BEARISH",
        "decision_engine_v2_breakout_watch_score": "70",
        "decision_engine_v2_breakout_compression_valid": "True",
        "decision_engine_v2_breakout_match_audit_events_json": "[]",
        "decision_engine_v2_core_watch_lifecycle_events_json": "[]",
        "decision_engine_v2_max_age_observation_events_json": "[]",
    }
    value.update(extra)
    return value


class PrebreakoutWatchAuditTests(unittest.TestCase):
    def test_direct_match_and_lead_time(self):
        rows = [
            row("2026-12-01T10:00:00Z", "W1", "EARLY"),
            row(
                "2026-12-01T11:00:00Z",
                **{
                    "decision_engine_v2_breakout_match_audit_events_json":
                    '[{"audit_class":"MATCHED_PRE_BREAKOUT_WATCH",'
                    '"watch_id":"W1","direction":"BEARISH","watch_tier":"EARLY",'
                    '"pre_alert_time_utc":"2026-12-01T10:00:00Z",'
                    '"breakout_time_utc":"2026-12-01T11:00:00Z",'
                    '"breakout_detected_time_utc":"2026-12-01T11:00:00Z",'
                    '"breakout_state":"EARLY_BREAKOUT","breakout_level":100,'
                    '"lead_hours":1.0}]'
                },
            ),
        ]
        report = analyze_rows(rows, CUTOFF)
        self.assertEqual(report["summary"]["watch_count"], 1)
        self.assertEqual(report["summary"]["direct_breakout_match_event_count"], 1)
        self.assertEqual(report["summary"]["direct_match_lead_hours_median_by_tier"]["EARLY"], 1.0)
        self.assertEqual(report["watch_records"][0]["primary_status"], "DIRECT_BREAKOUT_MATCH")

    def test_core_timeout_is_not_counted_as_direct_match(self):
        lifecycle = [
            {
                "event_type": "CORE_WATCH_STARTED",
                "watch_id": "W2",
                "direction": "BEARISH",
            },
            {
                "event_type": "CORE_WATCH_ENDED",
                "watch_id": "W2",
                "direction": "BEARISH",
                "end_time_utc": "2026-12-01T13:00:00Z",
                "end_reason": "MAX_WATCH_AGE_EXPIRED",
                "outcome": "MAX_AGE_EXPIRED_NO_SAME_EDGE_BREAKOUT",
            },
        ]
        observation = [{
            "event_type": "MAX_WATCH_AGE_OBSERVATION_ONLY",
            "watch_id": "W2",
            "end_time_utc": "2026-12-01T13:00:00Z",
            "end_reason": "MAX_WATCH_AGE_EXPIRED",
            "first_same_edge_breakout_time_utc": None,
        }]
        rows = [
            row(
                "2026-12-01T12:00:00Z",
                "W2",
                "CORE",
                decision_engine_v2_core_watch_lifecycle_events_json=__import__("json").dumps(lifecycle[:1]),
            ),
            row(
                "2026-12-01T13:00:00Z",
                decision_engine_v2_core_watch_lifecycle_events_json=__import__("json").dumps(lifecycle[1:]),
                decision_engine_v2_max_age_observation_events_json=__import__("json").dumps(observation),
            ),
        ]
        report = analyze_rows(rows, CUTOFF)
        watch = report["watch_records"][0]
        self.assertTrue(watch["reached_core"])
        self.assertEqual(watch["primary_status"], "NO_SAME_EDGE_BREAKOUT_IN_WATCH_AUDIT")
        self.assertEqual(report["summary"]["direct_breakout_match_event_count"], 0)
        self.assertEqual(report["summary"]["core_watch_outcome_counts"]["NO_SAME_EDGE_BREAKOUT_IN_WATCH_AUDIT"], 1)

    def test_same_edge_after_end_is_separate_from_direct_match(self):
        rows = [
            row("2026-12-01T10:00:00Z", "W3", "EARLY"),
            row(
                "2026-12-01T11:00:00Z",
                **{
                    "decision_engine_v2_breakout_match_audit_events_json":
                    '[{"audit_class":"SAME_EDGE_BREAKOUT_AFTER_WATCH_END_WITHIN_2H",'
                    '"watch_id":"W3","direction":"BEARISH",'
                    '"breakout_time_utc":"2026-12-01T11:00:00Z",'
                    '"breakout_detected_time_utc":"2026-12-01T11:00:00Z",'
                    '"gap_after_end_minutes":30}]'
                },
            ),
        ]
        report = analyze_rows(rows, CUTOFF)
        watch = report["watch_records"][0]
        self.assertEqual(watch["primary_status"], "SAME_EDGE_BREAKOUT_AFTER_WATCH_END")
        self.assertEqual(report["summary"]["direct_breakout_match_event_count"], 0)
        self.assertEqual(report["summary"]["additional_watch_ids_with_same_edge_breakout_after_end"], 1)

    def test_post_cutoff_rows_and_embedded_events_are_excluded(self):
        rows = [
            row("2026-12-25T23:45:00Z", "W4", "EARLY"),
            row(
                "2026-12-25T23:50:00Z",
                **{
                    "decision_engine_v2_breakout_match_audit_events_json":
                    '[{"audit_class":"MATCHED_PRE_BREAKOUT_WATCH","watch_id":"W4",'
                    '"direction":"BEARISH","watch_tier":"EARLY","lead_hours":1,'
                    '"breakout_time_utc":"2026-12-26T00:15:00Z",'
                    '"breakout_detected_time_utc":"2026-12-26T00:15:00Z"}]'
                },
            ),
            row("2026-12-26T00:15:00Z", "W5", "CORE"),
        ]
        report = analyze_rows(rows, CUTOFF)
        self.assertEqual(report["source"]["replay_rows_excluded_after_cutoff"], 1)
        self.assertEqual(report["summary"]["watch_count"], 1)
        self.assertEqual(report["summary"]["direct_breakout_match_event_count"], 0)
        self.assertFalse(report["post_cutoff_market_candles_used"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
