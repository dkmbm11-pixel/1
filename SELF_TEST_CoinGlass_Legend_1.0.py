# -*- coding: utf-8 -*-
"""Regression tests for CoinGlass Legend 1.0 reversal-state safety rules.

Run on the user's Windows environment:
    python SELF_TEST_CoinGlass_Legend_1.0.py
No browser, OCR, network, or exchange connection is required.
"""
from __future__ import annotations

import importlib.util
import inspect
import unittest
import base64
import io
import json
from datetime import datetime, timedelta
from urllib.error import HTTPError
from pathlib import Path
import uuid

SOURCE = Path(__file__).with_name("CoinGlass_Legend_1.0.py")
if not SOURCE.is_file():
    raise SystemExit(f"Missing source file: {SOURCE.name}")

SPEC = importlib.util.spec_from_file_location("coinglass_legend_1_0_under_test", SOURCE)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(MODULE)
ENGINE = MODULE.BTCAnalysisEngine


class PreReversalEvidenceScoringTests(unittest.TestCase):
    def test_correlated_candle_evidence_counts_only_strongest_signal(self):
        self.assertEqual(MODULE.pre_reversal_candle_evidence_score(True, True, True), 20)
        self.assertEqual(MODULE.pre_reversal_candle_evidence_score(True, False, True), 15)
        self.assertEqual(MODULE.pre_reversal_candle_evidence_score(False, True, False), 20)
        self.assertEqual(MODULE.pre_reversal_candle_evidence_score(False, False, False), 0)


class TargetBeforeEntryAuditTests(unittest.TestCase):
    def test_short_tp_touch_after_event_invalidates_unentered_plan(self):
        audit = MODULE.audit_target_before_entry(
            "SHORT", 98.0,
            [{"high": 101.0, "low": 97.5, "close_time_ms": 15}],
        )
        self.assertTrue(audit["target_touched_before_entry"])
        self.assertEqual(audit["state"], "TARGET_REACHED_BEFORE_ENTRY")
        self.assertEqual(audit["source"], "CLOSED_15M_HIGH_LOW")
        self.assertEqual(audit["observed_price"], 97.5)

    def test_tp_touched_inside_signal_candle_is_pre_entry(self):
        audit = MODULE.audit_target_before_entry(
            "SHORT", 98.0, [{"high": 101.0, "low": 97.0, "close_time_ms": 0}],
        )
        self.assertTrue(audit["target_touched_before_entry"])
        self.assertEqual(audit["state"], "TARGET_REACHED_BEFORE_ENTRY")


    def test_long_tp_touch_after_event_invalidates_unentered_plan(self):
        audit = MODULE.audit_target_before_entry(
            "LONG", 103.0,
            [{"high": 104.0, "low": 99.0, "close_time_ms": 30}],
        )
        self.assertTrue(audit["target_touched_before_entry"])
        self.assertEqual(audit["observed_price"], 104.0)

    def test_fresh_live_ticker_can_detect_target_before_entry_when_ohlc_did_not(self):
        audit = MODULE.audit_target_before_entry(
            "SHORT", 98.0, [{"high": 101.0, "low": 99.0}],
            live_price=97.7, live_quote_valid=True,
        )
        self.assertTrue(audit["target_touched_before_entry"])
        self.assertEqual(audit["source"], "FRESH_LIVE_TICKER")

    def test_target_touch_after_entry_ready_candle_is_not_counted_as_pre_entry(self):
        audit = MODULE.audit_target_before_entry(
            "SHORT", 98.0,
            [
                {"high": 101.0, "low": 99.0},
                {"high": 100.0, "low": 96.0},
            ],
            entry_ready=True, entry_candle_offset=0,
            live_price=96.0, live_quote_valid=True,
        )
        self.assertFalse(audit["target_touched_before_entry"])
        self.assertEqual(audit["state"], "NOT_REACHED_BEFORE_ENTRY")

    def test_tp_touch_on_entry_confirmation_candle_is_conservatively_pre_entry(self):
        audit = MODULE.audit_target_before_entry(
            "SHORT", 98.0,
            [{"high": 100.0, "low": 97.0}],
            entry_ready=True, entry_candle_offset=0,
        )
        self.assertTrue(audit["target_touched_before_entry"])
        self.assertEqual(audit["source"], "CLOSED_15M_HIGH_LOW")

    def test_confirmed_retest_index_is_initialized_for_both_directions(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertEqual(source.count("confirmed_retest_index = None"), 2)


    def test_target_reached_setup_is_removed_from_active_priority(self):
        result = {
            "LONG": {},
            "SHORT": {
                "signal": "BEARISH_CHOCH_RETEST",
                "lifecycle": "TARGET_REACHED_BEFORE_ENTRY",
                "expiry": {"state": "TARGET_REACHED_BEFORE_ENTRY"},
                "early": {"status": "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY"},
                "confirmed": {"status": "WAIT_CONFIRMATION"},
            },
            "pre_alerts": {},
        }
        result = ENGINE._apply_setup_priority(result, 100.0, {})
        self.assertEqual(result["SHORT"]["priority_role"], "INACTIVE")
        self.assertEqual(result["SHORT"]["entry_readiness"], "TARGET_REACHED_BEFORE_ENTRY")
        self.assertEqual(result["setup_management"]["status"], "NO_ACTIVE_SETUP")
        self.assertIsNone(result["setup_management"]["active_setup_priority"]["side"])


class FlowConfirmationLabelTests(unittest.TestCase):
    def test_partial_scenario_confirmation_is_not_full_alignment(self):
        self.assertEqual(
            MODULE.classify_flow_confirmation_label(False, True, True),
            "PARTIAL_SCENARIO_CONFIRMATION",
        )

    def test_full_alignment_has_distinct_label(self):
        self.assertEqual(
            MODULE.classify_flow_confirmation_label(True, True, True),
            "FULL_SPOT_FUTURES_ALIGNMENT",
        )

    def test_one_failed_scenario_is_not_confirmed(self):
        self.assertEqual(
            MODULE.classify_flow_confirmation_label(False, True, False),
            "NOT_CONFIRMED",
        )

    def test_trade_setup_carries_partial_flow_label_without_claiming_full_alignment(self):
        result = ENGINE._build_trade_setup(
            candidate="BEARISH", bias="BEARISH", price=100.0,
            ohlc_data=None, liquidation={}, spot_confirmed=True,
            futures_confirmed=True, data_quality="READY", daily_bias="MIXED",
            flow_confirmation_label="PARTIAL_SCENARIO_CONFIRMATION",
            full_flow_alignment=False,
        )
        self.assertTrue(result["flow_confirmation"])
        self.assertEqual(result["flow_confirmation_label"], "PARTIAL_SCENARIO_CONFIRMATION")
        self.assertFalse(result["full_flow_alignment"])
        self.assertTrue(result["spot_scenario_confirmed"])
        self.assertTrue(result["futures_scenario_confirmed"])


class MajorReversalScoreBreakdownTests(unittest.TestCase):
    def test_location_score_is_precursor_context_not_actual_reversal_evidence(self):
        breakdown = MODULE.major_reversal_score_breakdown({
            "proximity": 24, "liquidity_confluence": 18,
            "closed_15m_rejection": 0, "pressure_exhaustion": 10,
            "spot_futures_context": 10, "oi_context": 0,
            "crowding_context": 5, "4h_swing_overlap": 0,
        }, pressure_exhaustion_zone_specific=False)
        self.assertEqual(breakdown["location_points"], 42)
        self.assertEqual(breakdown["precursor_context_points"], 67)
        self.assertEqual(breakdown["actual_reversal_evidence_points"], 0)
        self.assertEqual(breakdown["at_zone_rejection_points"], 0)
        self.assertEqual(breakdown["pressure_exhaustion_context_points"], 10)
        self.assertEqual(breakdown["total_points"], 67)
        self.assertFalse(breakdown["cap_applied"])

    def test_zone_specific_exhaustion_moves_into_actual_reversal_evidence(self):
        components = {
            "proximity": 24, "liquidity_confluence": 18,
            "closed_15m_rejection": 0, "pressure_exhaustion": 10,
            "spot_futures_context": 10, "oi_context": 0,
            "crowding_context": 5, "4h_swing_overlap": 0,
        }
        precursor = MODULE.major_reversal_score_breakdown(
            components, pressure_exhaustion_zone_specific=False
        )
        at_zone = MODULE.major_reversal_score_breakdown(
            components, pressure_exhaustion_zone_specific=True
        )
        self.assertEqual(at_zone["precursor_context_points"], 57)
        self.assertEqual(at_zone["actual_reversal_evidence_points"], 10)
        self.assertEqual(at_zone["pressure_exhaustion_context_points"], 0)
        self.assertEqual(at_zone["pressure_exhaustion_at_zone_points"], 10)
        self.assertEqual(at_zone["total_points"], precursor["total_points"])

    def test_radar_flow_support_never_claims_full_metric_alignment(self):
        self.assertEqual(
            MODULE.classify_reversal_radar_flow_support(True, True),
            "DUAL_VENUE_SCENARIO_SUPPORT",
        )
        self.assertEqual(
            MODULE.classify_reversal_radar_flow_support(True, False),
            "PARTIAL_SCENARIO_SUPPORT",
        )
        self.assertEqual(
            MODULE.classify_reversal_radar_flow_support(False, False),
            "NOT_CONFIRMED",
        )


class SetupPriorityExpiryTests(unittest.TestCase):
    def test_last_eligible_pending_retest_is_demoted_and_marked_expiry_imminent(self):
        result = MODULE.calculate_setup_priority_urgency(
            {
                "display_state": "LAST_ELIGIBLE_BAR",
                "event_age_15m_bars": 3,
                "eligible_closed_bars_remaining": 0,
                "expires_on_next_15m_close": True,
            },
            "CONFIRMED_RETEST", 2, 65.0,
        )
        self.assertEqual(result["urgency_state"], "EXPIRY_IMMINENT")
        self.assertEqual(result["effective_tier"], 1)
        self.assertEqual(result["priority_score"], 50.0)
        self.assertEqual(result["expiry_priority_penalty"], 15)
        self.assertTrue(result["expires_on_next_15m_close"])

    def test_entry_ready_live_price_check_is_not_demoted_by_candle_expiry(self):
        result = MODULE.calculate_setup_priority_urgency(
            {"display_state": "LAST_ELIGIBLE_BAR", "expires_on_next_15m_close": True},
            "ENTRY_READY_CHECK_SPREAD", 3, 85.0,
        )
        self.assertEqual(result["urgency_state"], "NORMAL")
        self.assertEqual(result["effective_tier"], 3)
        self.assertEqual(result["priority_score"], 85.0)
        self.assertEqual(result["expiry_priority_penalty"], 0)

    def test_non_urgent_same_tier_setup_outranks_last_eligible_retest(self):
        def setup(expiry, age):
            return {
                "signal": "STRUCTURAL_RETEST",
                "lifecycle": "TRIGGERED_WAIT_RETEST",
                "event_age_15m_bars": age,
                "expiry": expiry,
                "early": {},
                "confirmed": {
                    "status": "WAIT_CONFIRMATION",
                    "trigger_closed_15m_confirmed": True,
                    "trigger_retest_confirmed": False,
                    "entry": 100.0, "retest_min": 99.9, "retest_max": 100.1,
                    "take_profit_1": 95.0, "risk_reward_1": 1.5,
                },
            }
        result = {
            "LONG": setup(
                {"display_state": "ACTIVE", "event_age_15m_bars": 1, "bars_remaining": 2}, 1
            ),
            "SHORT": setup(
                {"display_state": "LAST_ELIGIBLE_BAR", "event_age_15m_bars": 3,
                 "bars_remaining": 0, "eligible_closed_bars_remaining": 0,
                 "expires_on_next_15m_close": True}, 3
            ),
            "pre_alerts": {},
        }
        result = ENGINE._apply_setup_priority(result, 100.0, {})
        management = result["setup_management"]
        self.assertEqual(management["active_setup_priority"]["side"], "LONG")
        self.assertEqual(result["SHORT"]["priority_urgency"], "EXPIRY_IMMINENT")
        self.assertEqual(result["SHORT"]["expiry_priority_penalty"], 15)
        short_rank = next(x for x in management["ranking"] if x["side"] == "SHORT")
        self.assertEqual(short_rank["urgency_state"], "EXPIRY_IMMINENT")
        self.assertEqual(short_rank["bars_remaining"], 0)


class MetricFreshnessByTimeframeTests(unittest.TestCase):
    def _metric(self, metric_id, age_minutes):
        stamp = (datetime.now().astimezone() - timedelta(minutes=age_minutes)).isoformat()
        return {"id": metric_id, "indicator_value": "125.50", "last_test_at": stamp}

    def test_15m_flow_is_stale_after_30_minutes(self):
        parsed = ENGINE._parse_metric_base(self._metric("spot_cvd_15m", 31))
        self.assertEqual(parsed["freshness"], "STALE")
        self.assertEqual(parsed["status"], "STALE")
        self.assertEqual(parsed["max_age_minutes"], 30)

    def test_1h_flow_remains_fresh_inside_90_minute_window(self):
        parsed = ENGINE._parse_metric_base(self._metric("futures_cvd_1h", 80))
        self.assertEqual(parsed["freshness"], "FRESH")
        self.assertEqual(parsed["max_age_minutes"], 90)

    def test_4h_context_uses_its_own_five_hour_window(self):
        fresh = ENGINE._parse_metric_base(self._metric("funding_4h", 290))
        stale = ENGINE._parse_metric_base(self._metric("open_interest_delta_4h", 301))
        self.assertEqual(fresh["freshness"], "FRESH")
        self.assertEqual(stale["freshness"], "STALE")
        self.assertEqual(stale["max_age_minutes"], 300)

    def test_btc_price_uses_short_chart_snapshot_freshness(self):
        parsed = ENGINE._parse_metric_base(self._metric("btc_price", 4))
        self.assertEqual(parsed["freshness"], "STALE")
        self.assertEqual(parsed["max_age_minutes"], 3)


class DailyReversalEntryGateTests(unittest.TestCase):
    @staticmethod
    def alert(key, gate_reason, state):
        return {key: {"active": True, "gate_reason": gate_reason, "state": state}}

    def test_mixed_daily_locks_both_entry_directions(self):
        for side in ("LONG", "SHORT"):
            with self.subTest(side=side):
                self.assertEqual(MODULE.daily_reversal_entry_gate_reason(side, "MIXED", {}), "DAILY_BIAS_MIXED")

    def test_unavailable_daily_locks_entry(self):
        self.assertEqual(MODULE.daily_reversal_entry_gate_reason("LONG", "UNAVAILABLE", {}), "DAILY_BIAS_UNAVAILABLE")

    def test_daily_aligned_entry_can_pass_without_countertrend_turn_alert(self):
        self.assertEqual(MODULE.daily_reversal_entry_gate_reason("LONG", "BULLISH", {}), "")
        self.assertEqual(MODULE.daily_reversal_entry_gate_reason("SHORT", "BEARISH", {}), "")

    def test_countertrend_entry_needs_actual_daily_turn_candidate(self):
        self.assertEqual(
            MODULE.daily_reversal_entry_gate_reason("SHORT", "BULLISH", {}),
            "DAILY_COUNTER_TREND_NO_TURN_PERMISSION",
        )

    def test_daily_precursor_without_at_zone_candidate_does_not_grant_countertrend_entry(self):
        alerts = self.alert("top", "1D TOP PRECURSOR", "PRECURSOR WATCH · TOP · CHƯA CHẠM ZONE")
        self.assertEqual(
            MODULE.daily_reversal_entry_gate_reason("SHORT", "BULLISH", alerts, "early"),
            "DAILY_COUNTER_TREND_NO_TURN_PERMISSION",
        )

    def test_at_zone_daily_early_candidate_allows_early_but_not_confirmed_path(self):
        alerts = self.alert("top", "1D TOP", "EARLY TOP CANDIDATE · 15M EFFORT/RESULT PROXY AT LIQUIDITY")
        self.assertEqual(MODULE.daily_reversal_entry_gate_reason("SHORT", "BULLISH", alerts, "early"), "")
        self.assertEqual(
            MODULE.daily_reversal_entry_gate_reason("SHORT", "BULLISH", alerts, "confirmed"),
            "DAILY_TURN_NOT_CONFIRMED_FOR_CONFIRMED_ENTRY",
        )

    def test_daily_reversal_setup_allows_confirmed_countertrend_path(self):
        alerts = self.alert("bottom", "1D BOTTOM", "BOTTOM REVERSAL SETUP · 4H/1H + FLOW")
        self.assertEqual(MODULE.daily_reversal_entry_gate_reason("LONG", "BEARISH", alerts, "confirmed"), "")

    def test_daily_top_suppresses_long_even_when_long_matches_daily_bias(self):
        alerts = self.alert("top", "1D TOP", "EARLY TOP CANDIDATE")
        self.assertEqual(MODULE.daily_reversal_entry_gate_reason("LONG", "BULLISH", alerts), "1D TOP")

    def test_setup_priority_keeps_mixed_daily_event_audit_only(self):
        def plan(status):
            return {
                "status": status, "entry": 100.0, "stop_loss": 101.0,
                "take_profit_1": 97.0, "risk_reward_1": 1.5,
                "entry_min": 99.9, "entry_max": 100.1,
            }
        result = {
            "LONG": {
                "signal": "BULLISH_CHOCH_RETEST", "lifecycle": "ENTRY_READY",
                "early": plan("EARLY_ENTRY_READY"), "confirmed": plan("CONFIRMED_ENTRY_READY"),
            },
            "SHORT": {}, "pre_alerts": {},
        }
        result = ENGINE._apply_setup_priority(result, 100.0, {}, daily_bias="MIXED")
        self.assertFalse(result["LONG"]["daily_entry_permission"])
        self.assertEqual(result["LONG"]["priority_role"], "AUDIT_ONLY_SUPPRESSED")
        self.assertEqual(result["LONG"]["entry_readiness"], "SUPPRESSED_BY_DAILY_BIAS_MIXED")
        self.assertEqual(result["setup_management"]["status"], "DAILY_DIRECTION_SUPPRESSED")

    def test_countertrend_early_candidate_keeps_only_early_path_permitted(self):
        def plan(status):
            return {
                "status": status, "entry": 100.0, "stop_loss": 101.0,
                "take_profit_1": 97.0, "risk_reward_1": 1.5,
                "entry_min": 99.9, "entry_max": 100.1,
            }
        result = {
            "LONG": {},
            "SHORT": {
                "signal": "BEARISH_UTAD_CANDIDATE", "lifecycle": "ENTRY_READY",
                "early": plan("EARLY_ENTRY_READY"), "confirmed": plan("CONFIRMED_ENTRY_READY"),
            },
            "pre_alerts": {},
        }
        alerts = self.alert("top", "1D TOP", "EARLY TOP CANDIDATE · 15M EFFORT/RESULT PROXY AT LIQUIDITY")
        result = ENGINE._apply_setup_priority(result, 100.0, alerts, daily_bias="BULLISH")
        self.assertTrue(result["SHORT"]["daily_entry_permission"])
        self.assertTrue(result["SHORT"]["early"]["daily_entry_permission"])
        self.assertFalse(result["SHORT"]["confirmed"]["daily_entry_permission"])
        self.assertEqual(result["setup_management"]["active_setup_priority"]["path"], "EARLY")

    def test_dashboard_active_setup_labels_confirmed_path_blocked_by_daily_gate(self):
        snapshot = MODULE.App._dashboard_active_setup_snapshot({
            "reversal_setups": {
                "setup_management": {"active_setup_priority": {"side": "SHORT"}},
                "prediction_radar": {"daily_swing_cycle": {}},
                "SHORT": {
                    "signal": "BEARISH_UTAD_CANDIDATE",
                    "lifecycle": "TRIGGERED_WAIT_RETEST",
                    "priority_path": "EARLY",
                    "daily_entry_permission": True,
                    "entry_readiness": "WAIT_CONDITIONS",
                    "early": {
                        "status": "EARLY_ENTRY_WAIT_RETEST", "daily_entry_permission": True,
                        "entry_min": 101.0, "entry_max": 102.0,
                        "stop_loss": 103.0, "take_profit_1": 98.0, "risk_reward_1": 1.5,
                    },
                    "confirmed": {
                        "status": "CONFIRMED_ENTRY_READY", "daily_entry_permission": False,
                        "daily_gate_reason": "DAILY_TURN_NOT_CONFIRMED_FOR_CONFIRMED_ENTRY",
                        "entry": 100.0, "stop_loss": 103.0,
                        "take_profit_1": 96.0, "risk_reward_1": 1.3,
                    },
                    "expiry": {},
                },
            }
        })
        self.assertTrue(snapshot["show"])
        self.assertIn("CONFIRMED DAILY GATE BLOCKED", snapshot["note"])
        self.assertNotIn("CONFIRMED TRIGGER", snapshot["levels"])

    def test_dashboard_never_displays_daily_gate_blocked_reversal_entry(self):
        snapshot = MODULE.App._dashboard_entry_trade_snapshot({
            "trade_setup": {"status": "WAIT_DAILY_BIAS"},
            "reversal_setups": {
                "LONG": {
                    "signal": "BULLISH_CHOCH_RETEST", "entry_readiness": "ENTRY_READY",
                    "daily_bias": "MIXED", "daily_entry_permission": False,
                    "daily_gate_reason": "DAILY_BIAS_MIXED",
                    "early": {
                        "status": "EARLY_ENTRY_READY", "daily_entry_permission": False,
                        "entry": 100.0, "stop_loss": 99.0,
                        "take_profit_1": 102.0, "risk_reward_1": 2.0,
                    },
                }
            },
        })
        self.assertFalse(snapshot["has_entry"])
        self.assertEqual(snapshot["title"], "NO ACTIVE ENTRY")
        self.assertIn("DAILY_BIAS_MIXED", snapshot["note"])


class ReversalFlowClassificationTests(unittest.TestCase):
    def test_latest_report_spot_futures_conflict_is_not_reversal_divergence(self):
        snapshot = {
            "spot": {
                "spot_cvd_15m": "BEARISH",
                "spot_cvd_1h": "BEARISH",
                "spot_cvd_4h": "BEARISH",
                "spot_taker_delta_15m": "BULLISH",
            },
            "futures": {
                "futures_cvd_15m": "BULLISH",
                "futures_cvd_1h": "BEARISH",
                "futures_taker_delta_15m": "BULLISH",
            },
        }
        result = MODULE.classify_pre_reversal_flow_context(
            "SHORT", snapshot, price_rejection=True, price_exhaustion=True
        )
        self.assertEqual(result["state"], "FLOW_DISAGREEMENT")
        self.assertTrue(result["venue_disagreement"])
        self.assertFalse(result["reversal_divergence"])
        self.assertEqual(result["score_points"], 0)

    def test_same_venue_htf_pressure_and_confirmed_15m_counterflow_is_divergence(self):
        snapshot = {
            "spot": {
                "spot_cvd_15m": "BEARISH",
                "spot_cvd_1h": "BULLISH",
                "spot_cvd_4h": "BULLISH",
                "spot_taker_delta_15m": "BEARISH",
            },
            "futures": {
                "futures_cvd_15m": "BEARISH",
                "futures_cvd_1h": "BULLISH",
                "futures_taker_delta_15m": "BEARISH",
            },
        }
        result = MODULE.classify_pre_reversal_flow_context(
            "SHORT", snapshot, price_rejection=True, price_exhaustion=False
        )
        self.assertEqual(result["state"], "REVERSAL_DIVERGENCE")
        self.assertFalse(result["venue_disagreement"])
        self.assertTrue(result["counterflow_vs_htf"])
        self.assertTrue(result["reversal_divergence"])
        self.assertEqual(result["score_points"], 10)

    def test_flow_shift_without_closed_candle_response_is_not_divergence(self):
        snapshot = {
            "spot": {
                "spot_cvd_15m": "BEARISH",
                "spot_cvd_1h": "BULLISH",
                "spot_cvd_4h": "BULLISH",
                "spot_taker_delta_15m": "BEARISH",
            },
            "futures": {
                "futures_cvd_15m": "BEARISH",
                "futures_cvd_1h": "BULLISH",
                "futures_taker_delta_15m": "BEARISH",
            },
        }
        result = MODULE.classify_pre_reversal_flow_context("SHORT", snapshot)
        self.assertEqual(result["state"], "COUNTERFLOW_WAIT_PRICE_RESPONSE")
        self.assertTrue(result["counterflow_vs_htf"])
        self.assertFalse(result["reversal_divergence"])
        self.assertEqual(result["score_points"], 0)

    def test_conflicting_15m_cvd_and_taker_pair_is_not_counterflow(self):
        snapshot = {
            "spot": {
                "spot_cvd_15m": "BEARISH",
                "spot_cvd_1h": "BULLISH",
                "spot_cvd_4h": "BULLISH",
                "spot_taker_delta_15m": "BULLISH",
            },
            "futures": {
                "futures_cvd_15m": "BULLISH",
                "futures_cvd_1h": "BULLISH",
                "futures_taker_delta_15m": "BULLISH",
            },
        }
        result = MODULE.classify_pre_reversal_flow_context(
            "SHORT", snapshot, price_rejection=True
        )
        self.assertFalse(result["counterflow_vs_htf"])
        self.assertFalse(result["reversal_divergence"])


class DailyPrecursorLabelTests(unittest.TestCase):
    def test_top_precursor_is_not_presented_as_a_confirmed_daily_top(self):
        daily = {
            "turning_points": {
                "current_leg": "UP",
                "candidate": {"state": "NO_ACTIVE_TURN"},
            },
        }
        radar = {
            "major_reversal": {
                "SHORT": {
                    "state": "PRECURSOR_WATCH", "score": 52,
                    "level": 47524.0, "distance_pct": 0.73,
                    "zone_interaction_state": "NEAR_ZONE_ONLY",
                    "zone_touch_detected": False, "zone_reaction_detected": False,
                },
            },
        }
        alerts = MODULE.App._dashboard_daily_alert_snapshot(daily, radar)
        self.assertEqual(alerts["top"]["title"], "TOP PRECURSOR · SHORT WATCH")
        self.assertIn("CHƯA CHẠM ZONE", alerts["top"]["state"])
        self.assertEqual(alerts["top"]["gate_reason"], "1D TOP PRECURSOR")
        self.assertEqual(
            MODULE.daily_setup_suppression_reason("LONG", alerts),
            "1D TOP PRECURSOR",
        )
        self.assertEqual(MODULE.daily_setup_suppression_reason("SHORT", alerts), "")

    def test_bottom_precursor_label_is_symmetric(self):
        daily = {
            "turning_points": {
                "current_leg": "DOWN",
                "candidate": {"state": "NO_ACTIVE_TURN"},
            },
        }
        radar = {
            "major_reversal": {
                "LONG": {
                    "state": "PRECURSOR_WATCH", "score": 48,
                    "level": 46689.0, "distance_pct": 1.0,
                    "zone_interaction_state": "NEAR_ZONE_ONLY",
                    "zone_touch_detected": False, "zone_reaction_detected": False,
                },
            },
        }
        alerts = MODULE.App._dashboard_daily_alert_snapshot(daily, radar)
        self.assertEqual(alerts["bottom"]["title"], "BOTTOM PRECURSOR · LONG WATCH")
        self.assertIn("CHƯA CHẠM ZONE", alerts["bottom"]["state"])
        self.assertEqual(alerts["bottom"]["gate_reason"], "1D BOTTOM PRECURSOR")
        self.assertEqual(
            MODULE.daily_setup_suppression_reason("SHORT", alerts),
            "1D BOTTOM PRECURSOR",
        )


class PreReversalIntegrationTests(unittest.TestCase):
    def test_reversal_engine_uses_shared_flow_classifier_and_actual_zone_touch(self):
        source = inspect.getsource(ENGINE._detect_reversal_setups)
        self.assertIn("classify_pre_reversal_flow_context(", source)
        self.assertIn("zone_touch_detected", source)
        self.assertIn("qualifies_for_early_alert", source)
        self.assertIn("absorption_scope", source)


class NoOhlcPreAlertScoringTests(unittest.TestCase):
    def test_flow_disagreement_and_oi_do_not_score_reversal_without_ohlc(self):
        metrics = []
        directions = {
            "spot_cvd_15m": "BEARISH",
            "spot_cvd_1h": "BEARISH",
            "spot_cvd_4h": "BEARISH",
            "spot_taker_delta_15m": "BULLISH",
            "futures_cvd_15m": "BULLISH",
            "futures_cvd_1h": "BEARISH",
            "futures_taker_delta_15m": "BULLISH",
            "open_interest_delta_15m": "CONTRACTING",
        }
        for metric_id, direction in directions.items():
            metrics.append({
                "id": metric_id, "status": "PARSED", "freshness": "FRESH",
                "direction": direction,
            })
        liquidation = {
            "long_zones": [{
                "min_price": 90.0, "max_price": 91.0,
                "verified_range_count": 1, "range_count": 3,
                "ranges": ["24h", "3d", "7d"], "score": 80,
            }],
            "short_zones": [],
        }
        result = ENGINE._pre_alerts_without_ohlc(
            91.4, liquidation, metrics, "OHLC unavailable"
        )
        long_alert = result["LONG"]
        self.assertEqual(long_alert["flow_context_state"], "FLOW_DISAGREEMENT")
        self.assertTrue(long_alert["flow_disagreement"])
        self.assertFalse(long_alert["flow_divergence"])
        self.assertEqual(long_alert["flow_context_score"], 0)
        self.assertEqual(long_alert["score"], long_alert["approach_score"])
        self.assertNotEqual(long_alert["state"], "PRE_REVERSAL_ALERT")
        self.assertFalse(long_alert["candle_evidence_available"])


class DirectionalFlowScoreTests(unittest.TestCase):
    def test_oi_is_excluded_from_directional_flow_score(self):
        score, components = MODULE.calculate_directional_flow_score(
            spot_share=0.809,
            futures_share=0.733,
            spot_coverage=1.0,
            futures_coverage=1.0,
            trader_supports=False,
        )
        self.assertEqual(score, 69)
        self.assertEqual(components, {
            "spot_weighted_flow_45": 36,
            "futures_weighted_flow_45": 33,
            "top_trader_alignment_10": 0,
        })
        self.assertFalse(any("oi" in key.lower() for key in components))

    def test_score_clamps_invalid_or_out_of_range_ratios(self):
        score, components = MODULE.calculate_directional_flow_score(
            spot_share=1.5,
            futures_share=-0.2,
            spot_coverage=1.0,
            futures_coverage=float("nan"),
            trader_supports=True,
        )
        self.assertEqual(score, 55)
        self.assertEqual(components["spot_weighted_flow_45"], 45)
        self.assertEqual(components["futures_weighted_flow_45"], 0)
        self.assertEqual(components["top_trader_alignment_10"], 10)


class RawMetricAuditTests(unittest.TestCase):
    def test_metric_audit_preserves_signed_raw_values_and_parsed_direction(self):
        metrics = [
            {
                "id": "spot_cvd_15m",
                "name": "Spot CVD 15m",
                "raw": "-73.91K",
                "display": "-73.91K",
                "direction": "BEARISH",
                "status": "PARSED",
                "freshness": "FRESH",
                "captured_at": "2026-12-19T11:39:00+07:00",
            },
            {
                "id": "open_interest_delta_15m",
                "name": "OI Delta 15m",
                "raw": "13.67",
                "display": "13.67",
                "direction": "EXPANDING",
                "status": "PARSED",
                "freshness": "FRESH",
                "captured_at": "2026-12-19T11:39:00+07:00",
            },
        ]
        lines = MODULE.format_raw_metric_audit_lines(metrics)
        self.assertEqual(len(lines), 2)
        self.assertIn("raw=-73.91K", lines[0])
        self.assertIn("direction=BEARISH", lines[0])
        self.assertIn("raw=13.67", lines[1])
        self.assertIn("direction=EXPANDING", lines[1])

    def test_empty_metric_audit_is_explicit(self):
        lines = MODULE.format_raw_metric_audit_lines([])
        self.assertEqual(len(lines), 1)
        self.assertIn("Không có metric audit", lines[0])


class LifecycleInvalidationTests(unittest.TestCase):
    def evaluate(self, **kwargs):
        base = dict(
            direction="LONG",
            level=100.0,
            stop_loss=95.0,
            live_price=94.0,
            candles_after_event=[],
            event_age_15m_bars=0,
            atr=2.0,
            max_age_bars=4,
            live_quote_valid=False,
            execution_price_source="BINANCE_CHART_CAPTURE",
        )
        base.update(kwargs)
        return ENGINE._evaluate_setup_lifecycle(**base)

    def test_chart_snapshot_below_stop_does_not_claim_live_breach(self):
        result = self.evaluate(live_price=94.0)
        self.assertEqual(result["state"], "ACTIVE")
        self.assertIsNone(result["invalidation_type"])
        self.assertFalse(result["live_ticker_validated"])

    def test_fresh_binance_ticker_below_stop_is_live_sl_breach(self):
        result = self.evaluate(
            live_price=94.0,
            live_quote_valid=True,
            execution_price_source="BINANCE_USDM_FUTURES_LAST_PRICE",
        )
        self.assertEqual(result["state"], "INVALIDATED")
        self.assertEqual(result["invalidation_type"], "LIVE_SL_BREACH")

    def test_closed_15m_low_touching_stop_is_candle_sl_breach(self):
        result = self.evaluate(
            live_price=99.0,
            candles_after_event=[{"low": 94.5, "high": 102.0, "close": 99.0}],
        )
        self.assertEqual(result["invalidation_type"], "CANDLE_SL_BREACH")
        self.assertEqual(result["invalidation_source"], "CLOSED_15M_HIGH_LOW")

    def test_closed_15m_close_breaking_event_level_is_structure_invalidation(self):
        result = self.evaluate(
            live_price=99.0,
            candles_after_event=[{"low": 97.0, "high": 101.0, "close": 99.5}],
        )
        self.assertEqual(result["invalidation_type"], "STRUCTURE_INVALIDATED")
        self.assertEqual(result["invalidation_source"], "CLOSED_15M_CLOSE")

    def test_short_live_stop_is_symmetric(self):
        result = self.evaluate(
            direction="SHORT",
            level=100.0,
            stop_loss=105.0,
            live_price=106.0,
            live_quote_valid=True,
            execution_price_source="BINANCE_USDM_FUTURES_LAST_PRICE",
        )
        self.assertEqual(result["invalidation_type"], "LIVE_SL_BREACH")


class TriggerAndAlertTests(unittest.TestCase):
    def test_live_cross_without_closed_15m_break_is_not_confirmed(self):
        result = ENGINE._trigger_confirmation_audit(
            "LONG",
            101.0,
            102.0,
            [{"close": 100.0}, {"close": 100.5}],
            0,
        )
        self.assertEqual(result["state"], "LIVE_CROSSED_WAIT_15M_CLOSE")
        self.assertFalse(result["closed_15m_confirmed"])

    def test_closed_15m_break_confirms_trigger(self):
        result = ENGINE._trigger_confirmation_audit(
            "LONG",
            101.0,
            102.0,
            [{"close": 100.0}, {"close": 101.2}],
            0,
        )
        self.assertEqual(result["state"], "CLOSED_15M_CONFIRMED")
        self.assertTrue(result["closed_15m_confirmed"])

    def test_observation_candidate_is_not_promoted_by_pre_alert_score(self):
        explanation = ENGINE._pre_alert_candidate_explanation(
            {"state": "PRE_REVERSAL_ALERT", "score": 100},
            {
                "state": "OBSERVATION_ZONE",
                "candidate_gate_state": "WAIT_MICRO_TRIGGER",
                "entry_trigger": 101.25,
            },
        )
        self.assertIn("OBSERVATION ZONE", explanation)
        self.assertIn("101.25", explanation)
        self.assertNotIn("đã kích hoạt", explanation.lower())


class PredictionRadarTests(unittest.TestCase):
    @staticmethod
    def flat_candles(count=40, wide=True):
        rows = []
        for i in range(count):
            if wide and i < count - 12:
                rows.append({"open": 99.0, "high": 102.0, "low": 98.0,
                             "close": 100.0, "close_time_ms": i * 1000})
            else:
                rows.append({"open": 100.2, "high": 101.2, "low": 99.5,
                             "close": 100.8, "close_time_ms": i * 1000})
        return rows

    @staticmethod
    def aligned_bullish_flow():
        return {
            "spot": {
                "spot_cvd_15m": "BULLISH",
                "spot_cvd_1h": "BULLISH",
                "spot_cvd_4h": "BULLISH",
                "spot_taker_delta_15m": "BULLISH",
            },
            "futures": {
                "futures_cvd_15m": "BULLISH",
                "futures_cvd_1h": "BULLISH",
                "futures_taker_delta_15m": "BULLISH",
            },
        }

    def test_missing_ohlc_blocks_both_prediction_lanes(self):
        result = ENGINE._build_prediction_radar([], [], [], 100.0, [], [], {}, {}, [])
        self.assertEqual(result["status"], "BLOCKED_NO_OHLC")
        self.assertEqual(result["major_reversal"]["status"], "BLOCKED_NO_OHLC")
        self.assertEqual(result["breakout"]["status"], "BLOCKED_NO_OHLC")
        self.assertEqual(result["breakout"]["entry_permission"], "NEVER_FROM_RADAR")

    def test_compression_with_aligned_flow_creates_prebreakout_watch_not_entry(self):
        c15 = self.flat_candles(40, wide=False)
        c1h = self.flat_candles(40, wide=True)
        c4h = self.flat_candles(40, wide=True)
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 100.8, [], [],
            self.aligned_bullish_flow(),
            {"15m": "EXPANDING", "1h": "EXPANDING", "4h": "EXPANDING"},
            [],
        )
        breakout = result["breakout"]
        self.assertEqual(result["status"], "READY")
        self.assertEqual(breakout["status"], "PRE_BREAKOUT_WATCH")
        self.assertEqual(breakout["direction"], "BULLISH")
        self.assertGreater(breakout["score"], 0)
        self.assertEqual(breakout["entry_permission"], "NEVER_FROM_RADAR")
        self.assertNotIn("entry", breakout)
        self.assertNotIn("stop_loss", breakout)

    def test_conflicting_spot_futures_does_not_force_breakout_direction(self):
        c15 = self.flat_candles(40, wide=False)
        c1h = self.flat_candles(40, wide=True)
        c4h = self.flat_candles(40, wide=True)
        flow = self.aligned_bullish_flow()
        flow["futures"] = {key: "BEARISH" for key in flow["futures"]}
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 100.8, [], [],
            flow, {"15m": "EXPANDING", "1h": "EXPANDING"}, [],
        )
        self.assertEqual(result["breakout"]["direction"], "UNRESOLVED")
        self.assertEqual(result["breakout"]["status"], "COMPRESSION_DIRECTION_UNRESOLVED")

    def test_radar_exposes_24_48_72_closed_1h_windows(self):
        c15 = self.flat_candles(40, wide=False)
        c1h = self.flat_candles(80, wide=True)
        c4h = self.flat_candles(40, wide=True)
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 100.8, [], [],
            self.aligned_bullish_flow(),
            {"15m": "UNKNOWN", "1h": "UNKNOWN"},
            [],
        )
        breakout = result["breakout"]
        self.assertEqual(set(breakout["lookback_windows"]), {"24", "48", "72"})
        self.assertEqual(breakout["available_lookbacks"], [24, 48, 72])
        self.assertEqual(breakout["lookback_bars"], 24)
        self.assertEqual(breakout["status"], "PRE_BREAKOUT_WATCH")
        self.assertEqual(breakout["entry_permission"], "NEVER_FROM_RADAR")

    def test_longer_1h_sideway_window_is_selected_when_24_bar_window_is_not_compressed(self):
        c1h = []
        # A repeated broad range precedes the recent directional move and compression.
        for _ in range(48):
            c1h.append({"open": 101.0, "high": 102.0, "low": 90.0,
                        "close": 101.0, "volume": 100.0})
        c1h[-1] = {"open": 101.0, "high": 102.0, "low": 90.0,
                    "close": 90.0, "volume": 100.0}
        for i in range(12):
            opn = 90.0 + i
            c1h.append({"open": opn, "high": opn+1.0, "low": opn,
                        "close": opn+1.0, "volume": 100.0})
        for _ in range(13):
            c1h.append({"open": 101.4, "high": 102.0, "low": 101.15,
                        "close": 101.8, "volume": 100.0})
        c15 = self.flat_candles(40, wide=False)
        c4h = self.flat_candles(40, wide=False)
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 101.8, [], [],
            self.aligned_bullish_flow(),
            {"15m": "UNKNOWN", "1h": "UNKNOWN"},
            [],
        )
        breakout = result["breakout"]
        self.assertEqual(breakout["lookback_windows"]["24"]["status"], "NO_CLEAR_COMPRESSION")
        self.assertEqual(breakout["lookback_windows"]["48"]["status"], "PRE_BREAKOUT_WATCH")
        self.assertEqual(breakout["lookback_bars"], 48)
        self.assertEqual(breakout["direction"], "BULLISH")
        self.assertEqual(breakout["status"], "PRE_BREAKOUT_WATCH")

    def test_bearish_edge_pressure_creates_short_prebreakout_watch(self):
        c15 = self.flat_candles(40, wide=False)
        c1h = self.flat_candles(40, wide=True)
        for i in range(-12, -1):
            c1h[i] = {"open": 98.7, "high": 99.3, "low": 98.0,
                      "close": 98.3, "volume": 100.0}
        c1h[-1] = {"open": 98.7, "high": 99.3, "low": 98.0,
                   "close": 98.3, "volume": 100.0}
        c4h = self.flat_candles(40, wide=False)
        bearish_flow = {
            "spot": {
                "spot_cvd_15m": "BEARISH", "spot_cvd_1h": "BEARISH",
                "spot_cvd_4h": "BEARISH", "spot_taker_delta_15m": "BEARISH",
            },
            "futures": {
                "futures_cvd_15m": "BEARISH", "futures_cvd_1h": "BEARISH",
                "futures_taker_delta_15m": "BEARISH",
            },
        }
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 98.3, [], [], bearish_flow,
            {"15m": "UNKNOWN", "1h": "UNKNOWN"}, [],
        )
        breakout = result["breakout"]
        self.assertEqual(breakout["status"], "PRE_BREAKOUT_WATCH")
        self.assertEqual(breakout["direction"], "BEARISH")
        self.assertTrue(breakout["lower_pressure"])
        self.assertEqual(breakout["entry_permission"], "NEVER_FROM_RADAR")

    def test_major_reversal_radar_marks_location_without_entry_permission(self):
        c15 = self.flat_candles(40, wide=False)
        c15[-4] = {"open": 101.4, "high": 101.6, "low": 100.8, "close": 101.0}
        c15[-3] = {"open": 101.0, "high": 101.2, "low": 100.2, "close": 100.4}
        c15[-2] = {"open": 100.4, "high": 100.6, "low": 99.6, "close": 99.9}
        c15[-1] = {"open": 99.6, "high": 100.3, "low": 99.0, "close": 100.1}
        c1h = self.flat_candles(40, wide=False)
        c4h = self.flat_candles(40, wide=False)
        support = {
            "side": "LONG", "min_price": 99.0, "max_price": 99.7,
            "ranges": ["24h", "3d", "7d"], "range_count": 3,
            "verified_range_count": 3, "score": 80,
        }
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 100.0, [support], [],
            self.aligned_bullish_flow(),
            {"15m": "CONTRACTING", "1h": "CONTRACTING", "4h": "UNKNOWN"},
            [],
        )
        candidate = result["major_reversal"]["LONG"]
        self.assertEqual(candidate["state"], "AT_ZONE_REVERSAL_BUILDING")
        self.assertEqual(result["major_reversal"]["status"], "AT_ZONE_REVERSAL_BUILDING")
        self.assertTrue(candidate["zone_reaction_detected"])
        self.assertTrue(candidate["zone_touch_detected"])
        self.assertEqual(candidate["zone_interaction_state"], "AT_ZONE_WITH_REACTION")
        self.assertGreater(candidate["score"], 0)
        self.assertEqual(candidate["entry_permission"], "NEVER_FROM_RADAR")
        self.assertIsNotNone(candidate["trigger"])
        self.assertIsNotNone(candidate["invalidation"])



    def test_major_reversal_maturity_separates_near_zone_from_at_zone(self):
        classify = MODULE.classify_major_reversal_maturity
        self.assertEqual(
            classify(73, 0.49, False, 10, True, False, False),
            "PRECURSOR_WATCH",
        )
        self.assertEqual(
            classify(73, 0.49, False, 10, True, True, True),
            "AT_ZONE_REVERSAL_BUILDING",
        )
        self.assertEqual(
            classify(73, 0.49, False, 10, True, False, True),
            "AT_ZONE_NO_REACTION_WATCH",
        )
        self.assertEqual(
            classify(73, 0.49, False, 10, True, True, True, invalidation_live_touched=True),
            "LIVE_INVALIDATION_TOUCHED_WAIT_15M_CLOSE",
        )

    def test_major_reversal_zone_touch_has_priority_over_score_threshold(self):
        classify = MODULE.classify_major_reversal_maturity
        # A high score is not enough: an actual touch without valid response stays watch-only.
        self.assertEqual(
            classify(48, 0.4, False, 0, False, False, True),
            "AT_ZONE_NO_REACTION_WATCH",
        )
        self.assertEqual(
            classify(73, 0.4, False, 0, True, False, True),
            "AT_ZONE_NO_REACTION_WATCH",
        )
        self.assertEqual(
            classify(48, 0.4, False, 0, True, True, True),
            "AT_ZONE_REACTION_WATCH",
        )
        self.assertEqual(
            classify(73, 0.4, False, 10, True, True, True),
            "AT_ZONE_REVERSAL_BUILDING",
        )
        self.assertEqual(
            classify(73, 0.4, False, 10, True, False, False),
            "PRECURSOR_WATCH",
        )

    def test_reversal_invalidation_is_outside_heatmap_zone_boundary(self):
        c15 = self.flat_candles(40, wide=False)
        c1h = self.flat_candles(40, wide=False)
        c4h = self.flat_candles(40, wide=False)
        resistance = {
            "side": "SHORT", "min_price": 101.0, "max_price": 101.8,
            "ranges": ["24h", "3d", "7d"], "range_count": 3,
            "verified_range_count": 3, "score": 80,
        }
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 100.0, [], [resistance],
            self.aligned_bullish_flow(),
            {"15m": "UNKNOWN", "1h": "UNKNOWN"}, [],
        )
        candidate = result["major_reversal"]["SHORT"]
        self.assertAlmostEqual(candidate["invalidation_reference"], 101.8)
        self.assertGreater(candidate["invalidation"], 101.8)
        self.assertEqual(candidate["entry_permission"], "NEVER_FROM_RADAR")

    def test_futures_opposing_majority_does_not_count_as_short_support(self):
        c15 = self.flat_candles(40, wide=False)
        c1h = self.flat_candles(40, wide=False)
        c4h = self.flat_candles(40, wide=False)
        resistance = {
            "side": "SHORT", "min_price": 101.0, "max_price": 101.5,
            "ranges": ["24h", "3d", "7d"], "range_count": 3,
            "verified_range_count": 3, "score": 80,
        }
        flow = {
            "spot": {
                "spot_cvd_15m": "BEARISH", "spot_cvd_1h": "BEARISH",
                "spot_cvd_4h": "BEARISH", "spot_taker_delta_15m": "BULLISH",
            },
            "futures": {
                "futures_cvd_15m": "BULLISH", "futures_cvd_1h": "BULLISH",
                "futures_taker_delta_15m": "BEARISH",
            },
        }
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 100.0, [], [resistance], flow,
            {"15m": "EXPANDING", "1h": "EXPANDING"}, [],
        )
        short = result["major_reversal"]["SHORT"]
        self.assertTrue(short["flow_support"]["spot"])
        self.assertFalse(short["flow_support"]["futures"])
        self.assertEqual(short["score_components"]["spot_futures_context"], 5)





    def test_live_price_invalidation_is_warning_until_closed_1h_confirms(self):
        c15 = self.flat_candles(40, wide=False)
        c1h = self.flat_candles(40, wide=True)
        c4h = self.flat_candles(40, wide=True)
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 99.0, [], [],
            self.aligned_bullish_flow(),
            {"15m": "UNKNOWN", "1h": "UNKNOWN"}, [],
        )
        breakout = result["breakout"]
        self.assertEqual(breakout["direction"], "BULLISH")
        self.assertTrue(breakout["invalidation_live_touched"])
        self.assertFalse(breakout["invalidation_closed_confirmed"])
        self.assertEqual(breakout["invalidation_state"], "LIVE_PRICE_CROSSED_WAIT_1H_CLOSE")
        self.assertEqual(breakout["invalidation_reference"], "1H_CLOSED_RANGE_MIDPOINT")

    def test_closed_1h_invalidation_overrides_live_only_warning(self):
        c15 = self.flat_candles(40, wide=False)
        c1h = self.flat_candles(40, wide=True)
        c1h[-1] = {
            "open": 99.5, "high": 100.2, "low": 98.8, "close": 99.0,
            "close_time_ms": 999999,
        }
        c4h = self.flat_candles(40, wide=True)
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 99.0, [], [],
            self.aligned_bullish_flow(),
            {"15m": "UNKNOWN", "1h": "UNKNOWN"}, [],
        )
        breakout = result["breakout"]
        self.assertTrue(breakout["invalidation_live_touched"])
        self.assertTrue(breakout["invalidation_closed_confirmed"])
        self.assertEqual(breakout["invalidation_state"], "INVALIDATED_BY_CLOSED_1H")
        self.assertIsNone(breakout["invalidation"])
        self.assertEqual(breakout["reference_level"], breakout["range_mid"])

    def test_unresolved_compression_marks_midpoint_invalidation_not_applicable(self):
        c15 = self.flat_candles(40, wide=False)
        c1h = self.flat_candles(40, wide=True)
        c4h = self.flat_candles(40, wide=True)
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 100.0, [], [], {},
            {"15m": "UNKNOWN", "1h": "UNKNOWN"}, [],
        )
        breakout = result["breakout"]
        self.assertEqual(breakout["direction"], "UNRESOLVED")
        self.assertEqual(
            breakout["invalidation_state"],
            "NOT_APPLICABLE_DIRECTION_UNRESOLVED",
        )
        self.assertFalse(breakout["invalidation_live_touched"])
        self.assertFalse(breakout["invalidation_closed_confirmed"])
        self.assertIsNone(breakout["invalidation"])
        self.assertEqual(breakout["reference_level"], breakout["range_mid"])
        self.assertTrue(any("chưa xác định hướng breakout" in item.lower()
                            for item in breakout["evidence"]))


class OHLCProviderDailyTests(unittest.TestCase):
    def test_daily_klines_parse_as_closed_optional_context(self):
        day_ms = 24 * 60 * 60 * 1000
        rows = []
        for i in range(100):
            opened = i * day_ms
            rows.append([
                opened, "100.0", "101.0", "99.0", "100.5", "25.0",
                opened + day_ms - 1,
            ])
        candles, lag = MODULE.OHLCDataProvider._parse_rows(
            rows, "1d", now_ms=100 * day_ms
        )
        self.assertEqual(len(candles), 100)
        self.assertEqual(candles[-1]["close"], 100.5)
        self.assertEqual(lag, 1)
        self.assertIn("1d", MODULE.OHLCDataProvider.CONFIG)
        self.assertIn("1d", MODULE.OHLCDataProvider.CONFIG)


class BreakoutLifecycleTests(unittest.TestCase):
    @staticmethod
    def flat(count=40):
        return [
            {"open": 100.2, "high": 101.2, "low": 99.5, "close": 100.8,
             "volume": 100.0, "close_time_ms": i * 1000}
            for i in range(count)
        ]

    @classmethod
    def daily_breakout(cls):
        candles = cls.flat(40)
        candles[36] = {
            "open": 100.8, "high": 108.0, "low": 100.0, "close": 107.2,
            "volume": 250.0, "close_time_ms": 36 * 1000,
        }
        candles[37] = {
            "open": 106.5, "high": 107.5, "low": 100.8, "close": 102.5,
            "volume": 130.0, "close_time_ms": 37 * 1000,
        }
        candles[38] = {
            "open": 102.5, "high": 105.0, "low": 102.0, "close": 104.0,
            "volume": 110.0, "close_time_ms": 38 * 1000,
        }
        candles[39] = {
            "open": 104.0, "high": 107.0, "low": 103.5, "close": 106.5,
            "volume": 140.0, "close_time_ms": 39 * 1000,
        }
        return candles

    def analyse(self, c15=None, c1h=None, c4h=None, c1d=None, flow=None, oi=None, live_price=106.5):
        return ENGINE._build_breakout_lifecycle(
            c15 if c15 is not None else self.flat(),
            c1h if c1h is not None else self.flat(),
            c4h if c4h is not None else self.flat(),
            c1d if c1d is not None else [],
            live_price,
            flow or {},
            oi or {},
        )

    @classmethod
    def four_hour_breakout_with_latest_retest(cls):
        candles = cls.flat(40)
        candles[38] = {
            "open": 100.8, "high": 108.0, "low": 100.0, "close": 107.2,
            "volume": 250.0, "close_time_ms": 38 * 1000,
        }
        # The latest closed candle touches the breakout band and closes back above it,
        # but its body is bearish; live price then moves beyond the retest band.
        candles[39] = {
            "open": 107.2, "high": 108.0, "low": 100.8, "close": 106.8,
            "volume": 140.0, "close_time_ms": 39 * 1000,
        }
        return candles

    def test_latest_retest_is_not_left_in_progress_after_live_price_holds_above_band(self):
        result = self.analyse(c4h=self.four_hour_breakout_with_latest_retest(), live_price=108.5)
        self.assertEqual(result["timeframe"], "4h")
        self.assertEqual(result["state"], "RETEST_HOLD_CONTINUATION")
        self.assertTrue(result["retest_detected"])
        self.assertTrue(result["live_retest_hold"])
        self.assertTrue(any("retest không còn ở trạng thái in-progress" in item for item in result["evidence"]))

    def test_daily_breakout_retest_then_hold_is_continuation(self):
        result = self.analyse(c1d=self.daily_breakout())
        self.assertEqual(result["timeframe"], "1d")
        self.assertEqual(result["direction"], "BULLISH")
        self.assertEqual(result["state"], "RETEST_HOLD_CONTINUATION")
        self.assertTrue(result["retest_detected"])
        self.assertEqual(result["entry_permission"], "NEVER_FROM_BREAKOUT_RADAR")

    def test_daily_breakout_follow_through_detects_second_leg(self):
        candles = self.daily_breakout()
        candles[39] = {
            "open": 108.0, "high": 111.0, "low": 107.5, "close": 110.0,
            "volume": 220.0, "close_time_ms": 39 * 1000,
        }
        result = self.analyse(c1d=candles)
        self.assertEqual(result["state"], "SECOND_LEG")
        self.assertEqual(result["direction"], "BULLISH")
        self.assertTrue(result["retest_detected"])

    def test_close_back_inside_range_marks_failed_breakout(self):
        candles = self.flat(40)
        candles[38] = {
            "open": 100.8, "high": 108.0, "low": 100.0, "close": 107.2,
            "volume": 250.0, "close_time_ms": 38 * 1000,
        }
        candles[39] = {
            "open": 100.0, "high": 100.5, "low": 98.0, "close": 99.0,
            "volume": 180.0, "close_time_ms": 39 * 1000,
        }
        result = self.analyse(c1d=candles)
        self.assertEqual(result["state"], "FAILED_BREAKOUT")
        self.assertEqual(result["direction"], "BULLISH")

    def test_closed_15m_break_is_early_breakout_without_daily_data(self):
        c15 = self.flat(40)
        c15[-1] = {
            "open": 100.8, "high": 108.0, "low": 100.0, "close": 107.2,
            "volume": 220.0, "close_time_ms": 39 * 1000,
        }
        result = self.analyse(c15=c15, c1d=[])
        self.assertEqual(result["state"], "EARLY_BREAKOUT")
        self.assertEqual(result["timeframe"], "15m")
        self.assertEqual(result["daily_context"], "UNAVAILABLE")
        self.assertEqual(result["entry_permission"], "NEVER_FROM_BREAKOUT_RADAR")

class DailyStructureBiasTests(unittest.TestCase):
    @staticmethod
    def pivots_bullish():
        return [{"type":"HIGH","price":100.0},{"type":"LOW","price":80.0},
                {"type":"HIGH","price":110.0},{"type":"LOW","price":90.0}]

    @staticmethod
    def pivots_bearish():
        return [{"type":"HIGH","price":120.0},{"type":"LOW","price":100.0},
                {"type":"HIGH","price":110.0},{"type":"LOW","price":90.0}]

    def test_higher_high_and_higher_low_define_bullish_daily_structure(self):
        result=MODULE.derive_daily_structure_context(self.pivots_bullish(),105.0,2.0)
        self.assertEqual(result["bias"],"BULLISH")
        self.assertEqual(result["effective_bias"],"BULLISH")
        self.assertEqual(result["status"],"BULLISH_HH_HL")
        self.assertFalse(result["broken"])

    def test_lower_high_and_lower_low_define_bearish_daily_structure(self):
        result=MODULE.derive_daily_structure_context(self.pivots_bearish(),95.0,2.0)
        self.assertEqual(result["bias"],"BEARISH")
        self.assertEqual(result["status"],"BEARISH_LH_LL")
        self.assertFalse(result["broken"])

    def test_mixed_swing_sequence_does_not_force_direction(self):
        pivots=[{"type":"HIGH","price":100.0},{"type":"LOW","price":80.0},
                {"type":"HIGH","price":110.0},{"type":"LOW","price":75.0}]
        result=MODULE.derive_daily_structure_context(pivots,90.0,2.0)
        self.assertEqual(result["bias"],"MIXED")
        self.assertEqual(result["status"],"MIXED_SWING_STRUCTURE")

    def test_daily_close_below_last_higher_low_marks_bull_trend_broken(self):
        result=MODULE.derive_daily_structure_context(self.pivots_bullish(),89.0,2.0)
        self.assertTrue(result["broken"])
        self.assertEqual(result["effective_bias"],"MIXED")
        self.assertEqual(result["break_direction"],"BEARISH")
        self.assertEqual(result["status"],"BULLISH_STRUCTURE_BROKEN")

    def test_structure_direction_overrides_opposing_ma_and_active_counter_leg(self):
        daily={
            "state":"TREND_ACTIVE","direction":"BEARISH","daily_bias":"BULLISH",
            "daily_structure_bias":"BULLISH","daily_structure_status":"BULLISH_HH_HL",
            "daily_structure_broken":False,"daily_ma_bias":"BEARISH",
            "daily_bias_basis":"CONFIRMED_1D_HH_HL","swing_direction":"BEARISH",
            "swing_flow_support":{"spot":True,"futures":True},
            "structure":{"4h":"BULLISH_HH_HL","1h":"BULLISH_HH_HL","15m":"RANGE_OR_MIXED"},
            "flow_support":{"spot":True,"futures":True},
            "turning_points":{"current_leg":"DOWN","candidate":{"state":"NO_ACTIVE_TURN"}},
        }
        result=MODULE.build_trend_reversal_assessment(daily,{})
        self.assertEqual(result["trend_direction"],"BULLISH")
        self.assertIn("MA có độ trễ"," ".join(result["trend_evidence"]))

    def test_intraday_reversal_prepare_does_not_overwrite_mixed_daily_trend_context(self):
        daily = {
            "state": "REVERSAL_PREPARE", "direction": "BEARISH", "daily_bias": "MIXED",
            "daily_structure_bias": "MIXED", "daily_structure_status": "MIXED_SWING_STRUCTURE",
            "daily_structure_broken": False, "daily_ma_bias": "BULLISH",
            "daily_bias_basis": "MIXED_1D_SWING_STRUCTURE",
            "structure": {"4h": "BEARISH_LH_LL", "1h": "BEARISH_LH_LL"},
            "turning_points": {"current_leg": "DOWN", "candidate": {"state": "NO_ACTIVE_TURN"}},
        }
        result = MODULE.build_trend_reversal_assessment(daily, {})
        self.assertEqual(result["trend_direction"], "UNRESOLVED")
        self.assertEqual(result["decision_code"], "WAIT_DAILY_CONTEXT")

    def test_broken_daily_swing_marks_trend_broken_not_reversed(self):
        daily={
            "state":"TREND_ACTIVE","direction":"UNRESOLVED","daily_bias":"MIXED",
            "daily_structure_bias":"BULLISH","daily_structure_status":"BULLISH_STRUCTURE_BROKEN",
            "daily_structure_broken":True,"daily_structure_invalidation":90.0,
            "daily_ma_bias":"BULLISH","daily_bias_basis":"DAILY_STRUCTURE_BROKEN_WAIT_RESEQUENCE",
            "structure":{"4h":"BEARISH_LH_LL","1h":"BEARISH_LH_LL"},
            "turning_points":{"current_leg":"DOWN","candidate":{"state":"NO_ACTIVE_TURN"}},
        }
        result=MODULE.build_trend_reversal_assessment(daily,{})
        self.assertEqual(result["trend_direction"],"BULLISH")
        self.assertEqual(result["trend_strength"],"BROKEN")
        self.assertEqual(result["reversal_side"],"SHORT")
        self.assertEqual(result["decision_code"],"DAILY_STRUCTURE_BROKEN")
        self.assertNotEqual(result["reversal_risk"],"CONFIRMED")


class DailySwingCycleTests(unittest.TestCase):
    @staticmethod
    def flat_daily(count=100):
        return [
            {"open": 100.2, "high": 101.0, "low": 99.0, "close": 100.5,
             "volume": 100.0, "close_time_ms": i * 86400000}
            for i in range(count)
        ]

    @staticmethod
    def flow(direction="BULLISH"):
        opposite = "BEARISH" if direction == "BULLISH" else "BULLISH"
        return {
            "spot": {
                "spot_cvd_15m": direction, "spot_cvd_1h": direction,
                "spot_cvd_4h": direction, "spot_taker_delta_15m": direction,
            },
            "futures": {
                "futures_cvd_15m": direction, "futures_cvd_1h": direction,
                "futures_taker_delta_15m": direction,
            },
        }

    @classmethod
    def rising_daily(cls):
        rows=[]
        for i in range(100):
            base=80.0+i*0.5
            rows.append({"open":base-0.1,"high":base+0.5,"low":base-0.5,
                         "close":base+0.4,"volume":100.0,"close_time_ms":i*86400000})
        return rows

    @classmethod
    def falling_daily(cls):
        rows=[]
        for i in range(100):
            base=160.0-i*0.5
            rows.append({"open":base+0.1,"high":base+0.5,"low":base-0.5,
                         "close":base-0.4,"volume":100.0,"close_time_ms":i*86400000})
        return rows

    @classmethod
    def prepare_daily(cls, direction):
        rows=cls.flat_daily()
        for i in range(80,95):
            rows[i]={"open":100.0,"high":105.0,"low":95.0,"close":100.5,
                     "volume":100.0,"close_time_ms":i*86400000}
        for i in range(95,100):
            if direction=="BULLISH":
                rows[i]={"open":104.2,"high":105.0,"low":104.0,"close":104.8,
                         "volume":100.0,"close_time_ms":i*86400000}
            else:
                rows[i]={"open":95.8,"high":96.0,"low":95.0,"close":95.2,
                         "volume":100.0,"close_time_ms":i*86400000}
        return rows

    def analyse(self, daily, price=None, flow=None, oi=None, intraday=None):
        flat=PredictionRadarTests.flat_candles(40,wide=False)
        return ENGINE._build_daily_swing_cycle(
            daily, flat, flat, flat,
            price if price is not None else daily[-1]["close"],
            flow or {}, oi or {}, intraday or {},
        )

    def test_daily_uptrend_is_tracked_as_active_long_swing(self):
        result=self.analyse(self.rising_daily())
        self.assertEqual(result["daily_bias"],"BULLISH")
        self.assertEqual(result["state"],"TREND_ACTIVE")
        self.assertEqual(result["direction"],"BULLISH")
        self.assertEqual(result["entry_lane"],"WAIT_NEXT_4H_1H_PULLBACK")

    def test_daily_downtrend_is_tracked_as_active_short_swing(self):
        result=self.analyse(self.falling_daily())
        self.assertEqual(result["daily_bias"],"BEARISH")
        self.assertEqual(result["state"],"TREND_ACTIVE")
        self.assertEqual(result["direction"],"BEARISH")

    def test_compressed_daily_range_prepares_bullish_breakout(self):
        result=self.analyse(self.prepare_daily("BULLISH"),flow=self.flow("BULLISH"))
        self.assertEqual(result["state"],"PREPARE_BREAKOUT_LONG")
        self.assertEqual(result["direction"],"BULLISH")
        self.assertLess(result["compression_ratio"],0.82)
        self.assertEqual(result["entry_lane"],"WAIT_DAILY_RANGE_BREAK")
        self.assertEqual(result["breakout_watch"]["status"],"PRE_BREAKOUT_WATCH")
        self.assertEqual(result["breakout_watch"]["direction"],"BULLISH")
        self.assertGreater(result["breakout_watch"]["trigger_long"],result["range_high"])
        self.assertTrue(result["breakout_watch"]["requires_daily_close"])

    def test_compressed_daily_range_prepares_bearish_breakdown(self):
        result=self.analyse(self.prepare_daily("BEARISH"),flow=self.flow("BEARISH"))
        self.assertEqual(result["state"],"PREPARE_BREAKDOWN_SHORT")
        self.assertEqual(result["direction"],"BEARISH")
        self.assertEqual(result["breakout_watch"]["status"],"PRE_BREAKOUT_WATCH")
        self.assertEqual(result["breakout_watch"]["direction"],"BEARISH")
        self.assertLess(result["breakout_watch"]["trigger_short"],result["range_low"])

    def test_daily_live_price_reaching_breakout_threshold_waits_for_daily_close(self):
        daily = self.prepare_daily("BULLISH")
        base = self.analyse(daily, flow=self.flow("BULLISH"))
        threshold = base["trigger_long"]
        result = self.analyse(daily, price=threshold + 0.25, flow=self.flow("BULLISH"))
        self.assertEqual(result["breakout_watch"]["status"],"TRIGGER_TOUCHED_WAIT_1D_CLOSE")
        self.assertEqual(result["breakout_watch"]["direction"],"BULLISH")
        self.assertTrue(result["breakout_watch"]["requires_daily_close"])

    def test_stale_daily_breakout_does_not_block_next_compression_watch(self):
        daily = self.prepare_daily("BULLISH")
        daily[90] = {
            "open": 100.0, "high": 111.0, "low": 99.0, "close": 110.0,
            "volume": 220.0, "close_time_ms": 90 * 86400000,
        }
        for i in range(95, 100):
            daily[i] = {
                "open": 110.3, "high": 111.0, "low": 109.5, "close": 110.6,
                "volume": 100.0, "close_time_ms": i * 86400000,
            }
        result = self.analyse(daily, price=110.6, flow=self.flow("BULLISH"))
        self.assertEqual(result["breakout_watch"]["status"], "PRE_BREAKOUT_WATCH")
        self.assertEqual(result["breakout_watch"]["direction"], "BULLISH")
        self.assertGreater(result["breakout_watch"]["trigger_long"], result["breakout_watch"]["range_high"])

    def test_daily_close_breaking_twenty_day_range_confirms_swing(self):
        candles=self.flat_daily()
        candles[-1]={"open":100.5,"high":108.0,"low":100.4,"close":107.2,
                     "volume":250.0,"close_time_ms":99*86400000}
        result=self.analyse(candles)
        self.assertEqual(result["state"],"DAILY_BREAKOUT_CONFIRMED")
        self.assertEqual(result["direction"],"BULLISH")
        self.assertIsNotNone(result["breakout_level"])
        self.assertEqual(result["entry_lane"],"WAIT_4H_HOLD_AND_1H_RETEST")

    def test_daily_breakout_after_a_held_retest_is_second_leg(self):
        candles=self.flat_daily()
        candles[97]={"open":100.5,"high":108.0,"low":100.2,"close":107.2,
                     "volume":250.0,"close_time_ms":97*86400000}
        candles[98]={"open":106.0,"high":106.5,"low":100.7,"close":102.0,
                     "volume":130.0,"close_time_ms":98*86400000}
        candles[99]={"open":102.2,"high":110.0,"low":102.0,"close":109.0,
                     "volume":220.0,"close_time_ms":99*86400000}
        result=self.analyse(candles)
        self.assertEqual(result["state"],"SECOND_LEG")
        self.assertTrue(result["retest_detected"])
        self.assertTrue(any("breakout thứ hai" in x for x in result["evidence"]))

    def test_failed_daily_breakout_is_invalidated(self):
        candles=self.flat_daily()
        candles[98]={"open":100.5,"high":108.0,"low":100.2,"close":107.2,
                     "volume":250.0,"close_time_ms":98*86400000}
        candles[99]={"open":107.0,"high":108.0,"low":98.5,"close":99.5,
                     "volume":180.0,"close_time_ms":99*86400000}
        result=self.analyse(candles)
        self.assertEqual(result["state"],"FAILED_BREAKOUT")
        self.assertEqual(result["direction"],"BULLISH")

    def test_daily_down_break_against_prior_uptrend_is_reversal(self):
        candles=self.rising_daily()
        candles[99]={"open":130.0,"high":130.5,"low":109.5,"close":110.0,
                     "volume":300.0,"close_time_ms":99*86400000}
        result=self.analyse(candles)
        self.assertEqual(result["state"],"REVERSAL_CONFIRMED")
        self.assertEqual(result["direction"],"BEARISH")

    def test_daily_expansion_with_rejection_and_opposite_flow_flags_exhaustion(self):
        candles=self.rising_daily()
        candles[99]={"open":129.4,"high":139.0,"low":124.0,"close":129.0,
                     "volume":300.0,"close_time_ms":99*86400000}
        result=self.analyse(candles,flow=self.flow("BEARISH"))
        self.assertEqual(result["state"],"EXHAUSTION_WATCH")
        self.assertTrue(result["exhaustion_warning"])
        self.assertEqual(result["direction"],"BULLISH")


class TrendReversalAssessmentTests(unittest.TestCase):
    @staticmethod
    def base():
        return {
            "state": "CONTINUATION",
            "direction": "BULLISH",
            "daily_bias": "BULLISH",
            "daily_close": 110.0,
            "retest_detected": True,
            "exhaustion_warning": False,
            "structure": {
                "4h": "BULLISH_HH_HL",
                "1h": "BULLISH_HH_HL",
                "15m": "BULLISH_HH_HL",
            },
            "flow_support": {"spot": True, "futures": True},
            "turning_points": {
                "candidate": {
                    "state": "NO_ACTIVE_TURN", "side": None,
                    "spot_opposing_votes": 0, "futures_opposing_votes": 0,
                }
            },
        }

    def test_strong_trend_and_low_reversal_risk_means_continue_trend(self):
        result = MODULE.build_trend_reversal_assessment(self.base(), {})
        self.assertEqual(result["trend_strength"], "STRONG")
        self.assertEqual(result["trend_direction"], "BULLISH")
        self.assertEqual(result["reversal_risk"], "LOW")
        self.assertEqual(result["reversal_side"], "SHORT")
        self.assertEqual(result["decision_code"], "CONTINUE_TREND")

    def test_strong_trend_can_coexist_with_high_reversal_risk_without_short_entry(self):
        daily = self.base()
        daily["structure"]["4h"] = "BEARISH_LH_LL"
        daily["turning_points"]["candidate"] = {
            "state": "EARLY_REVERSAL_CANDIDATE",
            "side": "SHORT",
            "spot_opposing_votes": 2,
            "futures_opposing_votes": 1,
        }
        major = {
            "SHORT": {"state": "REVERSAL_BUILDING", "score": 75},
            "LONG": {"state": "LOCATION_ONLY", "score": 20},
        }
        result = MODULE.build_trend_reversal_assessment(daily, major)
        self.assertEqual(result["trend_strength"], "STRONG")
        self.assertEqual(result["reversal_risk"], "HIGH")
        self.assertEqual(result["reversal_side"], "SHORT")
        self.assertEqual(result["decision_code"], "TREND_STRONG_REVERSAL_RISK_HIGH")
        self.assertIn("chưa Short/Long ngược xu hướng", result["next_action"])


    def test_active_daily_up_leg_can_be_strong_even_when_daily_bias_is_bearish(self):
        daily = self.base()
        daily.update({
            "state": "TREND_ACTIVE",
            "direction": "BEARISH",
            "daily_bias": "BEARISH",
            "swing_direction": "BULLISH",
            "swing_flow_support": {"spot": True, "futures": True},
        })
        daily["turning_points"] = {
            "current_leg": "UP",
            "candidate": {
                "state": "EARLY_REVERSAL_CANDIDATE",
                "side": "SHORT",
                "spot_opposing_votes": 2,
                "futures_opposing_votes": 2,
            },
        }
        major = {"SHORT": {"state": "REVERSAL_BUILDING", "score": 72}}
        result = MODULE.build_trend_reversal_assessment(daily, major)
        self.assertEqual(result["trend_direction"], "BULLISH")
        self.assertEqual(result["daily_bias"], "BEARISH")
        self.assertEqual(result["trend_strength"], "STRONG")
        self.assertEqual(result["reversal_side"], "SHORT")
        self.assertEqual(result["reversal_risk"], "HIGH")

    def test_reversal_risk_scope_keeps_intraday_pre_alert_separate(self):
        result = MODULE.build_trend_reversal_assessment(
            self.base(),
            {"SHORT": {"state": "NEAR_ZONE_REVERSAL_BUILDING", "score": 100}},
        )
        self.assertEqual(result["reversal_risk_scope"], "DAILY_SWING_MAJOR_RADAR_MTF_FLOW")
        self.assertEqual(result["pre_reversal_alert_scope"], "SEPARATE_INTRADAY_15M_EARLY_WARNING_NOT_ADDED")

    def test_macro_regime_is_separated_from_mixed_daily_structure_and_current_leg(self):
        daily = self.base()
        daily.update({
            "state": "TREND_ACTIVE",
            "direction": "BEARISH",
            "daily_bias": "MIXED",
            "daily_structure_bias": "MIXED",
            "daily_structure_status": "MIXED_SWING_STRUCTURE",
            "daily_structure_broken": False,
            "daily_ma_bias": "BEARISH",
            "daily_bias_basis": "MIXED_1D_SWING_STRUCTURE",
            "swing_direction": "BULLISH",
        })
        daily["turning_points"] = {
            "current_leg": "UP",
            "candidate": {"state": "NO_ACTIVE_TURN"},
        }
        result = MODULE.build_trend_reversal_assessment(daily, {})
        self.assertEqual(result["trend_direction"], "UNRESOLVED")
        self.assertEqual(result["trend_strength"], "UNRESOLVED")
        self.assertEqual(result["trend_strength_score"], 0)
        self.assertEqual(result["macro_regime_direction"], "BEARISH")
        self.assertEqual(result["daily_structure_bias"], "MIXED")
        self.assertEqual(result["current_leg_direction"], "BULLISH")
        self.assertEqual(result["trend_direction_basis"], "MACRO_CYCLE_CONTEXT_ONLY")
        self.assertEqual(result["reversal_side"], "SHORT")
        self.assertEqual(result["reversal_reference_direction"], "BULLISH")
        self.assertEqual(result["reversal_reference_basis"], "CURRENT_LEG_WHILE_DAILY_MIXED")
        self.assertEqual(
            result["decision_code"],
            "MACRO_REGIME_CONTEXT_ONLY_DAILY_STRUCTURE_MIXED",
        )
        self.assertIn("DAILY STRUCTURE MIXED", result["decision_label"])
        self.assertIn("CURRENT LEG BULLISH", result["decision_label"])
        self.assertIn("Không coi BEARISH là xu hướng Daily mới", result["next_action"])
        label = MODULE.daily_cycle_context_label(daily, result)
        self.assertIn("DAILY CYCLE CONTEXT ONLY", label)
        self.assertIn("MACRO REGIME BEARISH", label)
        self.assertIn("ACTIONABLE 1D STRUCTURE MIXED", label)
        self.assertIn("CURRENT LEG BULLISH", label)

    def test_daily_reversal_requires_4h_1h_and_both_flows_before_confirmed_label(self):
        daily = self.base()
        daily.update({
            "state": "REVERSAL_CONFIRMED",
            "direction": "BEARISH",
            "daily_bias": "BULLISH",
        })
        daily["structure"] = {
            "4h": "BEARISH_LH_LL",
            "1h": "BEARISH_LH_LL",
            "15m": "BEARISH_LH_LL",
        }
        result = MODULE.build_trend_reversal_assessment(daily, {})
        self.assertEqual(result["trend_direction"], "BEARISH")
        self.assertEqual(result["reversal_risk"], "CONFIRMED")
        self.assertEqual(result["reversal_risk_score"], 100)
        self.assertEqual(result["decision_code"], "CONFIRMED_REVERSAL")

    def test_daily_reversal_without_mtf_and_dual_flow_confirmation_stays_high_risk(self):
        daily = self.base()
        daily.update({"state": "REVERSAL_CONFIRMED", "direction": "BEARISH"})
        daily["structure"]["4h"] = "BULLISH_HH_HL"
        daily["flow_support"]["futures"] = False
        result = MODULE.build_trend_reversal_assessment(daily, {})
        self.assertEqual(result["reversal_risk"], "HIGH")
        self.assertNotEqual(result["reversal_risk"], "CONFIRMED")
        self.assertNotEqual(result["decision_code"], "CONFIRMED_REVERSAL")

    def test_failed_breakout_marks_old_trend_broken_not_automatically_reversed(self):
        daily = self.base()
        daily["state"] = "FAILED_BREAKOUT"
        result = MODULE.build_trend_reversal_assessment(daily, {})
        self.assertEqual(result["trend_strength"], "BROKEN")
        self.assertEqual(result["decision_code"], "REASSESS_OPPOSITE_DIRECTION")



class DailyLiquidityTurnRadarTests(unittest.TestCase):
    @staticmethod
    def daily_rows():
        rows = []
        for index in range(24):
            rows.append({
                "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                "volume": 100.0, "close_time_ms": index * 86400000,
            })
        return rows

    @staticmethod
    def zone(side, low, high, verified=3):
        return {
            "side": side, "min_price": low, "max_price": high,
            "ranges": ["24h", "3d", "7d"], "range_count": 3,
            "verified_range_count": verified, "score": 85.0,
        }

    @staticmethod
    def flow(direction, include_futures=True):
        spot = {
            "spot_cvd_15m": direction,
            "spot_cvd_1h": direction,
            "spot_cvd_4h": direction,
        }
        futures = ({
            "futures_cvd_15m": direction,
            "futures_cvd_1h": direction,
        } if include_futures else {})
        return {"spot": spot, "futures": futures}

    @staticmethod
    def taker_metrics(spot=500.0, futures=700.0):
        rows = []
        if spot is not None:
            rows.append({
                "id": "spot_taker_delta_15m", "value": spot,
                "status": "PARSED", "freshness": "FRESH",
            })
        if futures is not None:
            rows.append({
                "id": "futures_taker_delta_15m", "value": futures,
                "status": "PARSED", "freshness": "FRESH",
            })
        return rows

    @staticmethod
    def top_intraday():
        return [
            {"open": 110.2, "high": 112.0, "low": 109.8, "close": 111.0},
            {"open": 111.0, "high": 112.7, "low": 110.2, "close": 111.3},
            {"open": 111.3, "high": 113.0, "low": 110.4, "close": 110.9},
        ]

    @staticmethod
    def bottom_intraday():
        return [
            {"open": 91.7, "high": 92.0, "low": 89.8, "close": 90.8},
            {"open": 90.8, "high": 91.5, "low": 89.5, "close": 90.1},
            {"open": 90.1, "high": 91.0, "low": 88.5, "close": 90.9},
        ]

    def test_liquidation_proximity_alone_is_location_only_not_a_top(self):
        candles = self.daily_rows()
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.0, [], [self.zone("SHORT", 110.0, 112.0)],
            {}, {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"}, []
        )
        self.assertEqual(result["TOP"]["state"], "LOCATION_ONLY")
        self.assertNotEqual(result["TOP"]["state"], "EARLY_TOP_CANDIDATE")
        self.assertEqual(result["TOP"]["daily_reaction"], "NONE")

    def test_daily_sweep_without_taker_effort_result_waits_instead_of_false_early_top(self):
        candles = self.daily_rows()
        candles[-1].update({"open": 108.0, "high": 113.0, "low": 107.0, "close": 109.0})
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.0, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BEARISH", include_futures=False), {},
            {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"}, []
        )
        self.assertEqual(result["TOP"]["state"], "SWEEP_RECLAIM_WAIT_EFFORT_RESULT")
        self.assertFalse(result["TOP"]["absorption"])
        self.assertEqual(result["TOP"]["entry_permission"], "NEVER_FROM_DAILY_LIQUIDITY_RADAR")

    def test_top_early_warning_requires_positive_taker_and_inefficient_upward_response(self):
        candles = self.daily_rows()
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.0, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BULLISH"), {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(spot=500.0, futures=700.0), self.top_intraday()
        )
        self.assertEqual(result["TOP"]["state"], "EARLY_TOP_CANDIDATE")
        self.assertTrue(result["TOP"]["exhaustion"])
        self.assertTrue(result["TOP"]["absorption"])
        self.assertTrue(result["TOP"]["effort_result"]["buy_exhaustion"])
        self.assertTrue(result["TOP"]["effort_result"]["sell_absorption"])
        self.assertEqual(result["TOP"]["effort_result"]["evidence_quality"], "DIRECTIONAL_PROXY_ONLY")
        self.assertFalse(result["TOP"]["effort_result"]["historical_taker_baseline_available"])
        self.assertEqual(result["TOP"]["daily_reaction"], "NONE")
        self.assertEqual(result["TOP"]["effort_location"], "ACTUAL_ZONE_TOUCH")
        self.assertTrue(result["TOP"]["effort_at_zone"])
        self.assertEqual(result["TOP"]["effort_result"]["magnitude_assessment"],
                         "DIRECTION_ONLY_NO_HISTORICAL_TAKER_BASELINE")

    def test_near_zone_absorption_is_not_mislabeled_as_actual_pool_absorption(self):
        candles = self.daily_rows()
        near_but_not_touching = [
            {"open": 109.4, "high": 109.75, "low": 109.0, "close": 109.50},
            {"open": 109.50, "high": 109.80, "low": 109.1, "close": 109.55},
            {"open": 109.55, "high": 109.86, "low": 109.2, "close": 109.58},
        ]
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.5, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BULLISH"), {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(spot=500.0, futures=700.0), near_but_not_touching
        )
        top = result["TOP"]
        self.assertEqual(top["effort_location"], "NEAR_ZONE_ONLY")
        self.assertFalse(top["effort_at_zone"])
        self.assertTrue(top["near_zone_absorption"])
        self.assertFalse(top["absorption"])
        self.assertEqual(top["state"], "NEAR_ZONE_ABSORPTION_WATCH")
        self.assertLessEqual(top["intraday_zone_tolerance"], 0.11)
        evidence = " ".join(top["evidence"])
        self.assertIn("chưa chạm pool", evidence)
        self.assertIn("NEAR-ZONE WATCH", evidence)

    def test_top_requires_rejection_after_buy_effort_not_just_positive_delta(self):
        candles = self.daily_rows()
        efficient_up = [
            {"open": 109.0, "high": 110.2, "low": 108.9, "close": 110.1},
            {"open": 110.1, "high": 111.3, "low": 110.0, "close": 111.2},
            {"open": 111.2, "high": 112.4, "low": 111.1, "close": 112.3},
        ]
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.0, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BEARISH"), {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(spot=500.0, futures=700.0), efficient_up
        )
        self.assertNotEqual(result["TOP"]["state"], "EARLY_TOP_CANDIDATE")
        self.assertFalse(result["TOP"]["absorption"])

    def test_sweep_reclaim_with_absorption_flow_and_structure_confirms_top(self):
        candles = self.daily_rows()
        candles[-1].update({"open": 108.0, "high": 113.0, "low": 107.0, "close": 109.0})
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.0, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BEARISH"), {},
            {"4h": "BEARISH_LH_LL", "1h": "BEARISH_LH_LL"},
            self.taker_metrics(spot=500.0, futures=700.0), self.top_intraday()
        )
        self.assertEqual(result["TOP"]["state"], "TOP_REVERSAL_SETUP_CONFIRMED")
        self.assertEqual(result["best_side"], "SHORT")
        self.assertTrue(result["TOP"]["flow_support"]["spot"])
        self.assertTrue(result["TOP"]["flow_support"]["futures"])
        self.assertTrue(result["TOP"]["absorption"])

    def test_acceptance_above_short_pool_is_not_a_top_signal(self):
        candles = self.daily_rows()
        candles[-1].update({"open": 112.5, "high": 114.0, "low": 112.0, "close": 113.5})
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 113.5, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BEARISH"), {},
            {"4h": "BEARISH_LH_LL", "1h": "BEARISH_LH_LL"},
            self.taker_metrics(spot=500.0, futures=700.0), self.top_intraday()
        )
        self.assertEqual(result["TOP"]["state"], "UPSIDE_ACCEPTANCE_CONTINUATION")
        self.assertNotEqual(result["TOP"]["state"], "TOP_REVERSAL_SETUP_CONFIRMED")

    def test_bottom_early_warning_is_symmetric_for_negative_taker_and_downward_absorption(self):
        candles = self.daily_rows()
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 92.8, [self.zone("LONG", 90.0, 92.0)], [],
            self.flow("BEARISH"), {}, {"4h": "BEARISH_LH_LL", "1h": "BEARISH_LH_LL"},
            self.taker_metrics(spot=-500.0, futures=-700.0), self.bottom_intraday()
        )
        self.assertEqual(result["BOTTOM"]["state"], "EARLY_BOTTOM_CANDIDATE")
        self.assertTrue(result["BOTTOM"]["exhaustion"])
        self.assertTrue(result["BOTTOM"]["absorption"])
        self.assertTrue(result["BOTTOM"]["effort_result"]["sell_exhaustion"])
        self.assertTrue(result["BOTTOM"]["effort_result"]["buy_absorption"])

    def test_sweep_reclaim_with_absorption_flow_and_structure_confirms_bottom(self):
        candles = self.daily_rows()
        candles[-1].update({"open": 92.0, "high": 95.0, "low": 88.0, "close": 94.0})
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 94.0, [self.zone("LONG", 90.0, 92.0)], [],
            self.flow("BULLISH"), {},
            {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(spot=-500.0, futures=-700.0), self.bottom_intraday()
        )
        self.assertEqual(result["BOTTOM"]["state"], "BOTTOM_REVERSAL_SETUP_CONFIRMED")
        self.assertEqual(result["best_side"], "LONG")
        self.assertTrue(result["BOTTOM"]["absorption"])

    def test_unverified_liquidation_zone_cannot_create_daily_radar(self):
        candles = self.daily_rows()
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.0, [], [self.zone("SHORT", 110.0, 112.0, verified=0)],
            self.flow("BEARISH"), {},
            {"4h": "BEARISH_LH_LL", "1h": "BEARISH_LH_LL"},
            self.taker_metrics(), self.top_intraday()
        )
        self.assertEqual(result["TOP"]["state"], "NO_VERIFIED_LIQUIDITY_ZONE")

    def test_stale_taker_metrics_cannot_create_absorption_alert(self):
        candles = self.daily_rows()
        metrics = self.taker_metrics()
        for row in metrics:
            row["freshness"] = "STALE"
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.0, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BULLISH"), {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            metrics, self.top_intraday()
        )
        self.assertNotEqual(result["TOP"]["state"], "EARLY_TOP_CANDIDATE")
        self.assertFalse(result["TOP"]["absorption"])


    def test_old_daily_touch_and_sweep_cannot_create_live_early_top_when_15m_is_elsewhere(self):
        candles = self.daily_rows()
        # The only zone reaction happened five closed Daily candles ago.
        candles[-6].update({"open": 112.0, "high": 114.0, "low": 109.0, "close": 110.0})
        away_15m = [
            {"open": 104.0, "high": 104.5, "low": 103.5, "close": 104.0},
            {"open": 104.0, "high": 104.4, "low": 103.6, "close": 104.0},
            {"open": 104.0, "high": 104.6, "low": 103.4, "close": 104.0},
        ]
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 104.0, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BULLISH"), {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(), away_15m
        )
        self.assertEqual(result["TOP"]["historical_touch_age_1d_bars"], 5)
        self.assertFalse(result["TOP"]["effort_at_zone"])
        self.assertFalse(result["TOP"]["absorption"])
        self.assertNotEqual(result["TOP"]["state"], "EARLY_TOP_CANDIDATE")
        self.assertNotEqual(result["TOP"]["state"], "TOP_REVERSAL_SETUP_CONFIRMED")

    def test_one_venue_taker_sign_is_not_enough_to_label_exhaustion(self):
        result = ENGINE._build_daily_liquidity_turn_radar(
            self.daily_rows(), 109.0, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BULLISH"), {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(spot=500.0, futures=None), self.top_intraday()
        )
        self.assertFalse(result["TOP"]["effort_result"]["buy_exhaustion"])
        self.assertFalse(result["TOP"]["effort_result"]["sell_absorption"])
        self.assertNotEqual(result["TOP"]["state"], "EARLY_TOP_CANDIDATE")

    def test_mixed_spot_futures_taker_signs_do_not_create_absorption(self):
        result = ENGINE._build_daily_liquidity_turn_radar(
            self.daily_rows(), 109.0, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BULLISH"), {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(spot=500.0, futures=-700.0), self.top_intraday()
        )
        self.assertFalse(result["TOP"]["effort_result"]["buy_exhaustion"])
        self.assertFalse(result["TOP"]["effort_result"]["sell_exhaustion"])
        self.assertFalse(result["TOP"]["absorption"])

    def test_cvd_cross_venue_conflict_is_detected_in_both_directions(self):
        bullish_spot_bearish_futures = {
            "spot": {
                "spot_cvd_15m": "BULLISH", "spot_cvd_1h": "BULLISH", "spot_cvd_4h": "BULLISH",
            },
            "futures": {
                "futures_cvd_15m": "BEARISH", "futures_cvd_1h": "BEARISH",
            },
        }
        bearish_spot_bullish_futures = {
            "spot": {
                "spot_cvd_15m": "BEARISH", "spot_cvd_1h": "BEARISH", "spot_cvd_4h": "BEARISH",
            },
            "futures": {
                "futures_cvd_15m": "BULLISH", "futures_cvd_1h": "BULLISH",
            },
        }
        top = ENGINE._build_daily_liquidity_turn_radar(
            self.daily_rows(), 109.0, [], [self.zone("SHORT", 110.0, 112.0)],
            bullish_spot_bearish_futures, {}, {"4h": "BEARISH_LH_LL", "1h": "BEARISH_LH_LL"},
            self.taker_metrics(), self.top_intraday()
        )
        bottom = ENGINE._build_daily_liquidity_turn_radar(
            self.daily_rows(), 92.8, [self.zone("LONG", 90.0, 92.0)], [],
            bearish_spot_bullish_futures, {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(spot=-500.0, futures=-700.0), self.bottom_intraday()
        )
        self.assertTrue(top["TOP"]["flow_support"]["conflict"])
        self.assertTrue(bottom["BOTTOM"]["flow_support"]["conflict"])
        self.assertNotEqual(top["TOP"]["state"], "TOP_REVERSAL_SETUP_CONFIRMED")
        self.assertNotEqual(bottom["BOTTOM"]["state"], "BOTTOM_REVERSAL_SETUP_CONFIRMED")

    def test_dashboard_daily_alert_and_direction_gate_consume_liquidity_turn_radar(self):
        daily = {
            "state": "TREND_ACTIVE", "direction": "BULLISH", "daily_bias": "BULLISH",
            "turning_points": {"current_leg": "UP", "candidate": {"state": "NO_ACTIVE_TURN"}},
            "liquidity_turn_radar": {
                "TOP": {
                    "state": "EARLY_TOP_CANDIDATE", "effort_at_zone": True,
                    "level": 112000.0, "distance_pct": 0.5, "score": 78,
                    "reaction_age_1d_bars": None, "flow_support": {"conflict": True},
                },
            },
        }
        alerts = MODULE.App._dashboard_daily_alert_snapshot(daily, {})
        self.assertIn("top", alerts)
        self.assertIn("EARLY TOP CANDIDATE", alerts["top"]["state"])
        self.assertEqual(MODULE.daily_setup_suppression_reason("LONG", alerts), "1D TOP")
        self.assertEqual(MODULE.daily_setup_suppression_reason("SHORT", alerts), "")

    def test_bottom_liquidity_turn_radar_suppresses_short_entry_lane(self):
        daily = {
            "state": "TREND_ACTIVE", "direction": "BEARISH", "daily_bias": "BEARISH",
            "turning_points": {"current_leg": "DOWN", "candidate": {"state": "NO_ACTIVE_TURN"}},
            "liquidity_turn_radar": {
                "BOTTOM": {
                    "state": "EARLY_BOTTOM_CANDIDATE", "effort_at_zone": True,
                    "level": 90000.0, "distance_pct": 0.6, "score": 81,
                    "reaction_age_1d_bars": None, "flow_support": {"conflict": False},
                },
            },
        }
        alerts = MODULE.App._dashboard_daily_alert_snapshot(daily, {})
        self.assertIn("bottom", alerts)
        self.assertEqual(MODULE.daily_setup_suppression_reason("SHORT", alerts), "1D BOTTOM")
        self.assertEqual(MODULE.daily_setup_suppression_reason("LONG", alerts), "")

    def test_trend_assessment_scores_only_daily_trend_flow_not_pullback_flow(self):
        daily = {
            "state": "TREND_ACTIVE", "direction": "BULLISH", "daily_bias": "BULLISH",
            "daily_structure_bias": "BULLISH", "daily_structure_status": "BULLISH_HH_HL",
            "daily_structure_broken": False, "daily_bias_basis": "CONFIRMED_1D_HH_HL",
            "daily_ma_bias": "BULLISH", "swing_direction": "BEARISH",
            "turning_points": {"current_leg": "DOWN", "candidate": {"state": "NO_ACTIVE_TURN"}},
            "structure": {},
            "trend_flow_support": {"direction": "BULLISH", "spot": False, "futures": False},
            "pullback_flow_support": {"direction": "BEARISH", "spot": True, "futures": True},
        }
        assessment = MODULE.build_trend_reversal_assessment(daily, {})
        self.assertFalse(any(
            "Spot và Futures cùng hỗ trợ hướng xu hướng Daily nền." in item
            for item in assessment["trend_evidence"]
        ))
        self.assertTrue(any(
            "timing context" in item for item in assessment["trend_evidence"]
        ))

    def test_daily_liquidity_setup_increases_reversal_risk_but_is_not_final_pivot(self):
        daily = {
            "state": "TREND_ACTIVE", "direction": "BULLISH", "daily_bias": "BULLISH",
            "daily_structure_bias": "BULLISH", "daily_structure_status": "BULLISH_HH_HL",
            "daily_structure_broken": False, "daily_ma_bias": "BULLISH",
            "turning_points": {"current_leg": "UP", "candidate": {"state": "NO_ACTIVE_TURN"}},
            "structure": {},
            "trend_flow_support": {"direction": "BULLISH", "spot": False, "futures": False},
            "liquidity_turn_radar": {
                "TOP": {
                    "state": "TOP_REVERSAL_SETUP_CONFIRMED", "effort_at_zone": True,
                    "level": 112000.0, "score": 90,
                },
            },
        }
        assessment = MODULE.build_trend_reversal_assessment(daily, {})
        self.assertEqual(assessment["reversal_side"], "SHORT")
        self.assertGreaterEqual(assessment["reversal_risk_score"], 32)
        self.assertEqual(assessment["reversal_risk"], "ELEVATED")
        self.assertTrue(any("chưa phải final confirmed 1D pivot" in item for item in assessment["reversal_evidence"]))


    def test_near_zone_buffer_does_not_count_as_actual_absorption_touch(self):
        candles = self.daily_rows()
        near_only_15m = [
            {"open": 109.0, "high": 109.45, "low": 108.8, "close": 109.2},
            {"open": 109.1, "high": 109.42, "low": 108.9, "close": 109.2},
            {"open": 109.0, "high": 109.45, "low": 108.85, "close": 109.2},
        ]
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.0, [], [self.zone("SHORT", 109.5, 110.5)],
            self.flow("BEARISH"), {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(spot=500.0, futures=700.0), near_only_15m
        )
        self.assertTrue(result["TOP"]["near_zone_interaction"])
        self.assertFalse(result["TOP"]["actual_zone_touch"])
        self.assertFalse(result["TOP"]["effort_at_zone"])
        self.assertFalse(result["TOP"]["absorption"])
        self.assertNotEqual(result["TOP"]["state"], "EARLY_TOP_CANDIDATE")
        self.assertNotEqual(result["TOP"]["state"], "TOP_REVERSAL_SETUP_CONFIRMED")
        self.assertTrue(any("chưa giao dịch vào liquidation zone" in x
                            for x in result["TOP"]["evidence"]))

    def test_actual_15m_zone_overlap_is_required_for_at_zone_effort(self):
        candles = self.daily_rows()
        actual_touch_15m = [
            {"open": 109.0, "high": 109.7, "low": 108.8, "close": 109.4},
            {"open": 109.2, "high": 109.6, "low": 109.0, "close": 109.3},
            {"open": 109.1, "high": 109.8, "low": 109.0, "close": 109.4},
        ]
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.0, [], [self.zone("SHORT", 109.5, 110.5)],
            self.flow("BEARISH"), {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(spot=500.0, futures=700.0), actual_touch_15m
        )
        self.assertTrue(result["TOP"]["actual_zone_touch"])
        self.assertTrue(result["TOP"]["effort_at_zone"])
        self.assertTrue(result["TOP"]["absorption"])

    def test_nearest_live_top_pool_beats_distant_historical_sweep_zone(self):
        candles = self.daily_rows()
        # An old sweep happened at the distant pool five Daily candles ago.
        candles[-6].update({"open": 112.0, "high": 114.0, "low": 109.0, "close": 110.0})
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.0, [],
            [
                self.zone("SHORT", 111.0, 112.0),
                self.zone("SHORT", 109.5, 110.5),
            ],
            {}, {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"}, [],
            [
                {"open": 104.0, "high": 104.5, "low": 103.5, "close": 104.0},
                {"open": 104.0, "high": 104.4, "low": 103.6, "close": 104.0},
                {"open": 104.0, "high": 104.6, "low": 103.4, "close": 104.0},
            ],
        )
        self.assertAlmostEqual(result["TOP"]["level"], 110.0, places=2)
        self.assertLess(result["TOP"]["distance_pct"], 1.0)
        self.assertNotEqual(result["TOP"]["state"], "HISTORICAL_SWEEP_RECLAIM_WAIT_RETEST")

    def test_fresh_distant_top_sweep_waits_for_retest_not_taker_confirmation_at_old_price(self):
        candles = self.daily_rows()
        candles[-1].update({"open": 108.0, "high": 113.0, "low": 107.0, "close": 109.0})
        away_15m = [
            {"open": 120.0, "high": 120.5, "low": 119.5, "close": 120.0},
            {"open": 120.0, "high": 120.4, "low": 119.6, "close": 120.0},
            {"open": 120.0, "high": 120.6, "low": 119.4, "close": 120.0},
        ]
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 120.0, [], [self.zone("SHORT", 110.0, 112.0)],
            self.flow("BEARISH"), {}, {"4h": "BEARISH_LH_LL", "1h": "BEARISH_LH_LL"},
            self.taker_metrics(spot=500.0, futures=700.0), away_15m
        )
        self.assertEqual(result["TOP"]["state"], "SWEEP_RECLAIM_WAIT_RETEST")
        self.assertFalse(result["TOP"]["effort_at_zone"])
        self.assertFalse(result["TOP"]["absorption"])
        self.assertGreater(result["TOP"]["distance_pct"], 1.5)

    def test_fresh_distant_bottom_sweep_waits_for_retest_symmetrically(self):
        candles = self.daily_rows()
        candles[-1].update({"open": 92.0, "high": 95.0, "low": 88.0, "close": 94.0})
        away_15m = [
            {"open": 80.0, "high": 80.5, "low": 79.5, "close": 80.0},
            {"open": 80.0, "high": 80.4, "low": 79.6, "close": 80.0},
            {"open": 80.0, "high": 80.6, "low": 79.4, "close": 80.0},
        ]
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 80.0, [self.zone("LONG", 90.0, 92.0)], [],
            self.flow("BULLISH"), {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"},
            self.taker_metrics(spot=-500.0, futures=-700.0), away_15m
        )
        self.assertEqual(result["BOTTOM"]["state"], "SWEEP_RECLAIM_WAIT_RETEST")
        self.assertFalse(result["BOTTOM"]["effort_at_zone"])
        self.assertFalse(result["BOTTOM"]["absorption"])
        self.assertGreater(result["BOTTOM"]["distance_pct"], 1.5)

    def test_full_report_displays_daily_trend_flow_and_pullback_flow_separately(self):
        source = inspect.getsource(ENGINE.format_report)
        self.assertIn("DAILY TREND FLOW:", source)
        self.assertIn("DAILY ACTIVE LEG / PULLBACK FLOW:", source)
        self.assertIn("timing context only, not a Daily trend vote", source)


    def test_historical_touch_evidence_does_not_claim_price_is_waiting_for_reaction_now(self):
        candles = self.daily_rows()
        candles[-6].update({"open": 109.5, "high": 112.0, "low": 109.0, "close": 110.0})
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 109.5, [], [self.zone("SHORT", 110.0, 112.0)],
            {}, {}, {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL"}, [],
            [
                {"open": 104.0, "high": 104.5, "low": 103.5, "close": 104.0},
                {"open": 104.0, "high": 104.4, "low": 103.6, "close": 104.0},
                {"open": 104.0, "high": 104.6, "low": 103.4, "close": 104.0},
            ],
        )
        self.assertEqual(result["TOP"]["state"], "HISTORICAL_LIQUIDITY_TOUCH")
        evidence = " ".join(result["TOP"]["evidence"])
        self.assertIn("historical touch", evidence)
        self.assertIn("5 nến Daily", evidence)
        self.assertNotIn("Giá đã test vùng thanh khoản; đang chờ xác nhận phản ứng.", evidence)

    def test_daily_downside_acceptance_but_live_reclaim_is_separate_state(self):
        candles = self.daily_rows()
        candles[-1].update({"open": 87.0, "high": 90.0, "low": 84.0, "close": 85.0})
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 94.0, [self.zone("LONG", 90.0, 92.0)], [],
            {}, {}, {"4h": "BEARISH_LH_LL", "1h": "BEARISH_LH_LL"}, [],
            [
                {"open": 93.5, "high": 94.0, "low": 93.0, "close": 93.7},
                {"open": 93.7, "high": 94.1, "low": 93.4, "close": 93.8},
                {"open": 93.8, "high": 94.2, "low": 93.6, "close": 94.0},
            ],
        )
        bottom = result["BOTTOM"]
        self.assertTrue(bottom["daily_acceptance_confirmed"])
        self.assertTrue(bottom["live_reclaimed_after_acceptance"])
        self.assertEqual(bottom["state"], "DOWNSIDE_ACCEPTANCE_THEN_LIVE_RECLAIM_WAIT_1D_CLOSE")
        self.assertEqual(bottom["daily_reaction"], "DAILY_ACCEPTANCE_LIVE_RECLAIM")
        self.assertTrue(any("chưa có nến 1D đóng xác nhận reclaim" in x for x in bottom["evidence"]))
        self.assertNotEqual(result["best_side"], "LONG")

    def test_high_daily_atr_does_not_hide_live_reclaim_above_long_zone(self):
        candles = self.daily_rows()
        for candle in candles:
            candle.update({"open": 10000.0, "high": 10350.0, "low": 9650.0, "close": 10000.0})
        candles[-1].update({"open": 10000.0, "high": 10350.0, "low": 9650.0, "close": 9900.0})
        result = ENGINE._build_daily_liquidity_turn_radar(
            candles, 10080.0, [self.zone("LONG", 10000.0, 10020.0)], [],
            {}, {}, {"4h": "BEARISH_LH_LL", "1h": "BEARISH_LH_LL"}, [],
            [
                {"open": 10040.0, "high": 10060.0, "low": 10020.0, "close": 10050.0},
                {"open": 10050.0, "high": 10070.0, "low": 10030.0, "close": 10060.0},
                {"open": 10060.0, "high": 10080.0, "low": 10040.0, "close": 10070.0},
            ],
        )
        bottom = result["BOTTOM"]
        self.assertTrue(bottom["daily_acceptance_confirmed"])
        self.assertTrue(bottom["live_reclaimed_after_acceptance"])
        self.assertLess(bottom["live_reclaim_tolerance"], 30.0)
        self.assertEqual(bottom["state"], "DOWNSIDE_ACCEPTANCE_THEN_LIVE_RECLAIM_WAIT_1D_CLOSE")
        self.assertTrue(any("ngưỡng live" in item for item in bottom["evidence"]))

    def test_live_reclaim_state_is_taken_from_selected_zone_not_last_iterated_zone(self):
        candles = self.daily_rows()
        for candle in candles:
            candle.update({"open": 10000.0, "high": 10350.0, "low": 9650.0, "close": 10000.0})
        candles[-1].update({"open": 10000.0, "high": 10350.0, "low": 9650.0, "close": 9900.0})
        near_zone = self.zone("LONG", 10000.0, 10020.0)
        farther_zone = self.zone("LONG", 9800.0, 9820.0)
        intraday = [
            {"open": 10040.0, "high": 10060.0, "low": 10020.0, "close": 10050.0},
            {"open": 10050.0, "high": 10070.0, "low": 10030.0, "close": 10060.0},
            {"open": 10060.0, "high": 10080.0, "low": 10040.0, "close": 10070.0},
        ]
        for zones in ([near_zone, farther_zone], [farther_zone, near_zone]):
            with self.subTest(zone_order=[z["min_price"] for z in zones]):
                result = ENGINE._build_daily_liquidity_turn_radar(
                    candles, 10080.0, zones, [],
                    {}, {}, {"4h": "BEARISH_LH_LL", "1h": "BEARISH_LH_LL"}, [],
                    intraday,
                )
                bottom = result["BOTTOM"]
                self.assertEqual(bottom["min_price"], 10000.0)
                self.assertTrue(bottom["daily_acceptance_confirmed"])
                self.assertTrue(bottom["live_reclaimed_after_acceptance"])
                self.assertEqual(bottom["state"], "DOWNSIDE_ACCEPTANCE_THEN_LIVE_RECLAIM_WAIT_1D_CLOSE")
                self.assertEqual(bottom["live_price"], 10080.0)
                reclaim_evidence = " ".join(bottom["evidence"])
                self.assertIn("reclaim qua vùng 10000.00–10020.00", reclaim_evidence)
                self.assertNotIn("reclaim qua vùng 9800.00–9820.00", reclaim_evidence)

    def test_full_report_explains_breakout_invalidation_is_closed_1h_midpoint_with_live_audit(self):
        source = inspect.getsource(ENGINE.format_report)
        self.assertIn("invalidation_reference", source)
        self.assertIn("invalidation_state", source)
        self.assertIn("invalidation_live_price", source)
        self.assertIn("invalidation_1h_close", source)
        self.assertIn("range midpoint/reference", source)
        self.assertIn("last closed swing extreme/reference", source)

    def test_full_report_includes_daily_acceptance_live_reclaim_audit(self):
        source = inspect.getsource(ENGINE.format_report)
        self.assertIn("LIVE RECLAIM AUDIT", source)
        self.assertIn("live_reclaimed_after_acceptance", source)
        self.assertIn("live_reclaim_tolerance", source)
        self.assertIn("daily_acceptance_confirmed", source)

    def test_full_report_displays_major_reversal_zone_interaction_audit(self):
        source = inspect.getsource(ENGINE.format_report)
        self.assertIn('candidate.get("zone_interaction_state")', source)
        self.assertIn('"AT_ZONE_WITH_REACTION"', source)
        self.assertIn('"AT_ZONE_NO_VALID_REACTION"', source)
        self.assertIn('"NEAR_ZONE_ONLY"', source)
        self.assertIn("zone interaction {zone_interaction}", source)
        self.assertIn("15M touches", source)


class DailySwingTurnMapTests(unittest.TestCase):
    @staticmethod
    def wave_daily(include_final_down=False):
        closes = [100.0] * 20
        current = closes[-1]
        targets = [130.0, 95.0, 125.0, 90.0, 120.0]
        if include_final_down:
            targets.append(90.0)
        for target in targets:
            start = current
            for step in range(1, 16):
                closes.append(start + (target - start) * step / 15.0)
            current = target
        rows = []
        previous = closes[0]
        for index, close in enumerate(closes):
            opn = previous if index else close
            rows.append({
                "open": opn,
                "high": max(opn, close) * 1.004,
                "low": min(opn, close) * 0.996,
                "close": close,
                "volume": 100.0,
                "close_time_ms": index * 86400000,
            })
            previous = close
        return rows

    def test_adaptive_daily_zigzag_tracks_alternating_major_highs_and_lows(self):
        candles = self.wave_daily()
        flat = PredictionRadarTests.flat_candles(40, wide=False)
        result = ENGINE._build_daily_swing_turn_map(candles, flat, flat, {}, candles[-1]["close"])
        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["method"], "ADAPTIVE_DAILY_ZIGZAG")
        turns = result["confirmed_turns"]
        self.assertGreaterEqual(len(turns), 4)
        kinds = [item["type"] for item in turns]
        self.assertIn("HIGH", kinds)
        self.assertIn("LOW", kinds)
        self.assertTrue(all(a != b for a, b in zip(kinds, kinds[1:])))
        self.assertTrue(all(item["confirmation_delay_bars"] >= 1 for item in turns))
        self.assertTrue(all(item["reversal_pct_at_confirmation"] > 0 for item in turns))
        self.assertTrue(result["confirmed_legs"])
        self.assertEqual(result["entry_permission"], "NEVER_FROM_DAILY_TURN_MAP")

    def test_daily_turn_map_is_symmetric_and_only_emits_a_long_radar_candidate(self):
        candles = self.wave_daily(include_final_down=True)
        flat = PredictionRadarTests.flat_candles(40, wide=False)
        flow = {
            "spot": {"spot_cvd_15m": "BULLISH"},
            "futures": {"futures_cvd_15m": "BULLISH"},
        }
        result = ENGINE._build_daily_swing_turn_map(
            candles, flat, flat, flow, candles[-1]["close"] * 1.025
        )
        self.assertEqual(result["current_leg"], "DOWN")
        self.assertEqual(result["candidate"]["side"], "LONG")
        self.assertEqual(result["candidate"]["state"], "PRECURSOR_WATCH")
        self.assertEqual(result["candidate"]["entry_permission"], "NEVER_FROM_DAILY_TURN_MAP")
        self.assertEqual(result["entry_permission"], "NEVER_FROM_DAILY_TURN_MAP")

    def test_no_active_daily_turn_exposes_last_extreme_as_reference_not_invalidation(self):
        candles = self.wave_daily()
        flat = PredictionRadarTests.flat_candles(40, wide=False)
        result = ENGINE._build_daily_swing_turn_map(
            candles, flat, flat, {}, candles[-1]["close"]
        )
        candidate = result["candidate"]
        self.assertEqual(candidate["state"], "NO_ACTIVE_TURN")
        self.assertIsNone(candidate["invalidation"])
        self.assertEqual(
            candidate["reference_level"],
            result["active_extreme"]["price"],
        )

    def test_daily_swing_cycle_includes_turning_point_map(self):
        candles = self.wave_daily()
        flat = PredictionRadarTests.flat_candles(40, wide=False)
        result = ENGINE._build_daily_swing_cycle(
            candles, flat, flat, flat, candles[-1]["close"], {}, {}, {}
        )
        self.assertEqual(result["turning_points"]["status"], "READY")
        self.assertIn("confirmed_turns", result["turning_points"])



class FullReportCopyTests(unittest.TestCase):
    def test_full_report_starts_with_summary_then_engine_report(self):
        summary = "COINGLASS LEGEND 1.0 · BTC DECISION SUMMARY\nBTC $46,900"
        engine = "COINGLASS LEGEND 1.0 · BTC ANALYSIS ENGINE\n1) DIRECTIONAL FLOW"
        result = MODULE.compose_full_report_text(summary, engine)
        self.assertTrue(result.startswith(summary))
        self.assertIn("\n\n" + engine, result)
        self.assertLess(result.index("BTC DECISION SUMMARY"), result.index("BTC ANALYSIS ENGINE"))

    def test_empty_summary_keeps_engine_report(self):
        engine = "COINGLASS LEGEND 1.0 · BTC ANALYSIS ENGINE"
        self.assertEqual(MODULE.compose_full_report_text("", engine), engine)

    def test_empty_engine_keeps_summary(self):
        summary = "COINGLASS LEGEND 1.0 · BTC DECISION SUMMARY"
        self.assertEqual(MODULE.compose_full_report_text(summary, ""), summary)


class RadarTriggerGateTests(unittest.TestCase):
    def test_unreached_liquidation_zone_does_not_get_a_stale_trigger(self):
        c15 = [
            {"open": 99.9, "high": 100.4, "low": 99.5, "close": 100.1,
             "close_time_ms": i * 1000}
            for i in range(40)
        ]
        c1h = PredictionRadarTests.flat_candles(40, wide=True)
        c4h = PredictionRadarTests.flat_candles(40, wide=True)
        resistance = {
            "side": "SHORT", "min_price": 101.0, "max_price": 101.8,
            "ranges": ["24h", "3d", "7d"], "range_count": 3,
            "verified_range_count": 3, "score": 80,
        }
        result = ENGINE._build_prediction_radar(
            c15, c1h, c4h, 100.0, [], [resistance],
            PredictionRadarTests.aligned_bullish_flow(),
            {"15m": "UNKNOWN", "1h": "UNKNOWN"}, [],
        )
        candidate = result["major_reversal"]["SHORT"]
        self.assertFalse(candidate["zone_reaction_detected"])
        self.assertIsNone(candidate["trigger"])
        self.assertEqual(candidate["trigger_state"], "WAIT_ZONE_REACTION")



class DailyTrendEntryGateTests(unittest.TestCase):
    @staticmethod
    def flat_candles(count=48):
        return [
            {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
             "volume": 100.0, "close_time_ms": index * 60_000}
            for index in range(count)
        ]

    def build_trade_setup(self, candidate, daily_bias, data_quality="INCOMPLETE"):
        candles = self.flat_candles()
        ohlc = {
            "status": "READY",
            "timeframes": {
                tf: {"candles": list(candles)} for tf in ("15m", "1h", "4h")
            },
            "price_sync": {},
        }
        return ENGINE._build_trade_setup(
            candidate=candidate, bias=candidate, price=100.0,
            ohlc_data=ohlc, liquidation={},
            spot_confirmed=False, futures_confirmed=False,
            data_quality=data_quality, daily_bias=daily_bias,
        )

    def test_bullish_trend_entry_is_blocked_when_daily_bias_is_bearish(self):
        result = self.build_trade_setup("BULLISH", "BEARISH", data_quality="READY")
        self.assertEqual(result["status"], "WAIT_DAILY_ALIGNMENT")
        self.assertEqual(result["daily_alignment_status"], "COUNTER_DAILY_TREND")
        self.assertIn("không mở Trend Entry ngược sóng 1D", result["reason"])

    def test_bearish_trend_entry_is_blocked_when_daily_bias_is_bullish(self):
        result = self.build_trade_setup("BEARISH", "BULLISH", data_quality="READY")
        self.assertEqual(result["status"], "WAIT_DAILY_ALIGNMENT")
        self.assertEqual(result["daily_alignment_status"], "COUNTER_DAILY_TREND")

    def test_trend_entry_waits_when_daily_bias_is_unavailable_or_mixed(self):
        for daily_bias in ("UNAVAILABLE", "MIXED"):
            with self.subTest(daily_bias=daily_bias):
                result = self.build_trade_setup("BULLISH", daily_bias, data_quality="READY")
                self.assertEqual(result["status"], "WAIT_DAILY_BIAS")
                expected_alignment = (
                    "DAILY_STRUCTURE_MIXED" if daily_bias == "MIXED"
                    else "DAILY_BIAS_UNAVAILABLE"
                )
                self.assertEqual(result["daily_alignment_status"], expected_alignment)
                if daily_bias == "MIXED":
                    self.assertIn("MIXED", result["reason"])
                    self.assertNotIn("80 nến", result["reason"])

    def test_daily_aligned_trend_passes_daily_gate_then_hits_next_gate(self):
        long_result = self.build_trade_setup("BULLISH", "BULLISH")
        short_result = self.build_trade_setup("BEARISH", "BEARISH")
        for result in (long_result, short_result):
            self.assertEqual(result["daily_alignment_status"], "ALIGNED")
            self.assertEqual(result["status"], "WAIT_DATA_QUALITY")

    def test_dashboard_does_not_show_legacy_trend_entry_without_daily_gate(self):
        snapshot = MODULE.App._dashboard_entry_trade_snapshot({
            "trade_setup": {
                "status": "READY_CONDITIONAL_ENTRY", "direction": "BEARISH",
                "entry": 47100.0, "stop_loss": 47200.0, "take_profit_1": 46900.0,
            },
            "reversal_setups": {},
        })
        self.assertFalse(snapshot["has_entry"])
        self.assertEqual(snapshot["title"], "NO ACTIVE ENTRY")

    def test_countertrend_reversal_entry_is_explicitly_labelled(self):
        snapshot = MODULE.App._dashboard_entry_trade_snapshot({
            "trade_setup": {"status": "WAIT_DAILY_ALIGNMENT"},
            "reversal_setups": {
                "LONG": {
                    "entry_readiness": "ENTRY_READY",
                    "daily_bias": "BEARISH",
                    "daily_alignment": "COUNTER_TREND_REVERSAL",
                    "early": {
                        "status": "EARLY_ENTRY_READY", "entry": 46000.0,
                        "stop_loss": 45500.0, "take_profit_1": 47000.0,
                        "risk_reward_1": 2.0,
                    },
                },
            },
        })
        self.assertTrue(snapshot["has_entry"])
        self.assertIn("LONG · REVERSAL EARLY", snapshot["title"])
        self.assertIn("COUNTER-TREND REVERSAL · DAILY BIAS BEARISH", snapshot["state"])
        self.assertIn("COUNTER-TREND REVERSAL · DAILY BIAS BEARISH", snapshot["note"])


class DashboardSnapshotTests(unittest.TestCase):
    def test_dashboard_radar_summary_separates_context_from_zone_reaction(self):
        source = inspect.getsource(MODULE.App._render_decision_dashboard)
        self.assertIn("PRECURSOR CONTEXT", source)
        self.assertIn("ZONE-REACTION EVIDENCE", source)
        self.assertIn("RADAR RANK", source)

    def test_dashboard_initializes_daily_alerts_before_rendering_them(self):
        source = inspect.getsource(MODULE.App._render_decision_dashboard)
        assignment = "daily_alerts = self._dashboard_daily_alert_snapshot(daily_swing, radar)"
        first_use = "alert_snapshot = daily_alerts.get(alert_key)"
        self.assertIn(assignment, source)
        self.assertIn(first_use, source)
        self.assertLess(source.index(assignment), source.index(first_use))

    def test_report_formats_counter_direction_observation_zones_as_audit_only(self):
        source = inspect.getsource(ENGINE.format_report)
        self.assertIn("daily_alerts = App._dashboard_daily_alert_snapshot(daily_swing, radar)", source)
        self.assertIn("daily_observation_zone_audit_label(side, daily_alerts)", source)
        self.assertIn("pre_audit_tag", source)
        self.assertIn("candidate_audit_tag", source)

    def test_report_marks_daily_suppressed_reversal_and_expiry_as_audit_only(self):
        source = inspect.getsource(ENGINE.format_report)
        self.assertIn("daily_setup_suppression_reason(side, daily_alerts)", source)
        self.assertIn("AUDIT ONLY · SUPPRESSED BY", source)
        self.assertIn("ENTRY READINESS: {('SUPPRESSED · NOT ACTIVE / NOT ENTRY", source)
        self.assertIn("SETUP EXPIRY {side}: {expiry_label}", source)

    def test_report_uses_explicit_flow_label_and_major_score_breakdown(self):
        source = inspect.getsource(ENGINE.format_report)
        radar_source = inspect.getsource(ENGINE._build_prediction_radar)
        priority_source = inspect.getsource(MODULE.calculate_setup_priority_urgency)
        self.assertIn("setup.get('flow_confirmation_label', 'NOT_CONFIRMED')", source)
        self.assertIn("SCORE BREAKDOWN / RADAR RANK (points, not probability)", source)
        self.assertIn("PRECURSOR / LOCATION CONTEXT", source)
        self.assertIn("ACTUAL ZONE-REACTION EVIDENCE", source)
        self.assertIn("FULL METRIC ALIGNMENT NOT ESTABLISHED BY RADAR", radar_source)
        self.assertIn("zone-specific", source)
        self.assertIn("EXPIRY_IMMINENT", priority_source)

    def test_nearest_pre_alert_summary_immediately_marks_daily_suppression(self):
        source = inspect.getsource(ENGINE.format_report)
        self.assertIn('nearest_daily_gate = daily_setup_suppression_reason(nearest.get("side"), daily_alerts)', source)
        self.assertIn("nearest_audit_tag = (", source)
        self.assertIn("score {nearest.get('score', 0)}/100{nearest_audit_tag}", source)

    def test_full_report_marks_every_counter_daily_prealert_and_candidate_audit_only(self):
        source = inspect.getsource(ENGINE.format_report)
        self.assertIn(
            "pre_audit_tag = daily_observation_zone_audit_label(side, daily_alerts)",
            source,
        )
        self.assertIn(
            "candidate_audit_tag = daily_observation_zone_audit_label(side, daily_alerts)",
            source,
        )
        self.assertIn(
            "cls._pre_alert_display_label(pre_for_side) + candidate_audit_tag",
            source,
        )

    @staticmethod
    def _daily_top_radar_fixture():
        daily = {
            "state": "TREND_ACTIVE",
            "direction": "BEARISH",
            "daily_bias": "BEARISH",
            "turning_points": {
                "current_leg": "UP",
                "candidate": {"state": "NO_ACTIVE_TURN", "side": None},
            },
        }
        radar = {
            "daily_swing_cycle": daily,
            "major_reversal": {
                "SHORT": {
                    "state": "PRECURSOR_WATCH",
                    "level": 47483.0,
                    "distance_pct": 0.77,
                    "score": 59,
                },
            },
        }
        return radar

    def test_daily_top_suppresses_counter_direction_long_from_active_setup_priority(self):
        result = {
            "LONG": {
                "signal": "BULLISH_CHOCH_RETEST",
                "lifecycle": "SETUP_ARMED",
                "entry_readiness": "WAIT_CONDITIONS",
                "event_age_15m_bars": 0,
                "expiry": {"event_age_15m_bars": 0},
                "early": {
                    "status": "EARLY_ENTRY_ARMED",
                    "entry_min": 99.0, "entry_max": 101.0,
                    "take_profit_1": 110.0, "risk_reward_1": 2.0,
                },
                "confirmed": {},
            },
            "SHORT": {},
            "pre_alerts": {},
        }
        result = ENGINE._apply_setup_priority(
            result, 100.0, {"top": {"title": "1D SẮP ĐỈNH"}},
        )
        management = result["setup_management"]
        self.assertEqual(management["status"], "DAILY_DIRECTION_SUPPRESSED")
        self.assertIsNone(management["active_setup_priority"]["side"])
        self.assertEqual(management["active_setup_priority"]["role"], "AUDIT_ONLY_SUPPRESSED")
        self.assertEqual(result["active_directions"], [])
        self.assertEqual(result["daily_suppressed_directions"], ["LONG"])
        self.assertEqual(result["LONG"]["daily_turn_gate"], "1D TOP")
        self.assertEqual(result["LONG"]["lifecycle"], "SETUP_ARMED")
        self.assertEqual(result["LONG"]["entry_readiness"], "SUPPRESSED_BY_1D_TOP")

    def test_daily_top_hides_counter_direction_long_from_dashboard_active_setup(self):
        radar = self._daily_top_radar_fixture()
        report = {
            "reversal_setups": {
                "prediction_radar": radar,
                "setup_management": {"active_setup_priority": {"side": "LONG"}},
                "LONG": {
                    "signal": "BULLISH_CHOCH_RETEST",
                    "lifecycle": "SETUP_ARMED",
                    "early": {"take_profit_1": 48000.0},
                },
            },
        }
        snapshot = MODULE.App._dashboard_active_setup_snapshot(report)
        self.assertFalse(snapshot["show"])
        self.assertIn("NO ACTIVE STRUCTURAL SETUP", snapshot["title"])
        self.assertIn("LONG AUDIT ONLY", snapshot["note"])
        self.assertNotIn("SETUP ARMED", snapshot["state"])

    def test_daily_top_keeps_counter_direction_long_lane_visible_but_locks_entry(self):
        snapshot = MODULE.App._dashboard_side_lane_snapshot(
            "LONG",
            {"signal": "BULLISH_CHOCH_RETEST", "lifecycle": "SETUP_ARMED"},
            {"entry_trigger": 47178.7, "invalidation": 46889.7,
             "take_profit_1": 47782.0, "risk_reward_1": 2.09},
            {},
            daily_alerts={"top": {"title": "SẮP ĐỈNH · SHORT TURN"}},
        )
        self.assertIn("COUNTER-TREND WATCH", snapshot["title"])
        self.assertIn("ENTRY GATE LOCKED BY 1D TOP", snapshot["state"])
        self.assertIn("RAW PLAN", snapshot["levels"])
        self.assertIn("vẫn hiển thị để theo dõi", snapshot["next"])
        self.assertIn("khóa việc xếp Active Setup và cấp Entry", snapshot["next"])

    def test_daily_top_labels_long_pre_reversal_alert_audit_only_in_dashboard_lane(self):
        snapshot = MODULE.App._dashboard_side_lane_snapshot(
            "LONG",
            {"lifecycle": "WAIT_SETUP"},
            {"state": "WAIT"},
            {
                "state": "PRE_REVERSAL_ALERT", "level": 46851.7,
                "score": 92, "evidence": ["Râu từ chối", "Hấp thụ đối ứng"],
            },
            daily_alerts={"top": {"title": "SẮP ĐỈNH · SHORT TURN"}},
        )
        self.assertIn("COUNTER-TREND WATCH · ENTRY GATE LOCKED BY 1D TOP", snapshot["title"])
        self.assertIn("COUNTER-TREND WATCH · ENTRY GATE LOCKED BY 1D TOP", snapshot["alert"])
        self.assertIn("92/100", snapshot["alert"])

    def test_daily_top_blocks_counter_direction_long_from_entry_panel(self):
        radar = self._daily_top_radar_fixture()
        report = {
            "trade_setup": {"status": "WAIT"},
            "reversal_setups": {
                "prediction_radar": radar,
                "LONG": {
                    "signal": "BULLISH_CHOCH_RETEST",
                    "entry_readiness": "ENTRY_READY",
                    "daily_alignment": "COUNTER_TREND_REVERSAL",
                    "daily_bias": "BEARISH",
                    "early": {
                        "status": "EARLY_ENTRY_READY",
                        "entry_min": 47100.0, "entry_max": 47120.0,
                        "stop_loss": 46890.0, "take_profit_1": 47400.0,
                    },
                },
            },
        }
        snapshot = MODULE.App._dashboard_entry_trade_snapshot(report)
        self.assertFalse(snapshot["has_entry"])
        self.assertEqual(snapshot["title"], "NO ACTIVE ENTRY")
        self.assertIn("LONG · AUDIT ONLY · SUPPRESSED BY 1D TOP", snapshot["note"])

    def test_breakout_opposite_directions_are_explicitly_flagged(self):
        note = MODULE.breakout_direction_conflict_note(
            {"status": "PRE_BREAKOUT_WATCH", "direction": "BEARISH"},
            {"state": "RETEST_HOLD_CONTINUATION", "direction": "BULLISH", "timeframe": "4h"},
        )
        self.assertIn("DIRECTION CONFLICT", note)
        self.assertIn("RADAR BEARISH", note)
        self.assertIn("4H LIFECYCLE BULLISH", note)
        self.assertIn("không cấp Entry", note)

    def test_breakout_direction_conflict_is_not_reported_when_not_opposed_or_inactive(self):
        aligned = MODULE.breakout_direction_conflict_note(
            {"status": "PRE_BREAKOUT_WATCH", "direction": "BEARISH"},
            {"state": "RETEST_HOLD_CONTINUATION", "direction": "BEARISH", "timeframe": "4h"},
        )
        inactive = MODULE.breakout_direction_conflict_note(
            {"status": "PRE_BREAKOUT_WATCH", "direction": "BEARISH"},
            {"state": "FAILED_BREAKOUT", "direction": "BULLISH", "timeframe": "4h"},
        )
        unresolved = MODULE.breakout_direction_conflict_note(
            {"status": "NO_CLEAR_COMPRESSION", "direction": "BEARISH"},
            {"state": "RETEST_HOLD_CONTINUATION", "direction": "BULLISH", "timeframe": "4h"},
        )
        self.assertEqual(aligned, "")
        self.assertEqual(inactive, "")
        self.assertEqual(unresolved, "")

    def test_intraday_pre_alert_information_is_preserved_in_prepare(self):
        report = {
            "btc_price": 47000.0,
            "flow": {"bias": "CONFLICT"},
            "reversal_setups": {
                "prediction_radar": {},
                "pre_alerts": {
                    "SHORT": {
                        "state": "PRE_REVERSAL_ALERT", "score": 77,
                        "level": 47269.7, "distance_pct": 0.597,
                    },
                },
                "early_reversal_candidates": {
                    "SHORT": {
                        "entry_trigger": 46889.8,
                        "invalidation": 47078.0,
                    },
                },
            },
        }
        snapshot = MODULE.App._dashboard_trade_preparation_snapshot(report)
        result = MODULE.App._dashboard_compact_preparation_text(snapshot)
        self.assertIn("SHORT PREPARE", result)
        self.assertIn("PRE-ALERT 77/100", result)
        self.assertIn("47,269.7", result)
        self.assertIn("sweep/rejection", result.lower())
        self.assertIn("micro trigger $46,889.8", result.lower())
        self.assertIn("invalidation ref", result.lower())
        self.assertIn("47,078", result)
        self.assertNotIn("candidate 47,078", result.lower())
        self.assertIn("PREPARE ONLY", result)

    def test_compact_preparation_uses_highest_priority_item_not_first_source(self):
        snapshot = {
            "short": {
                "sources": ["1D SẮP ĐỈNH / SHORT TURN", "INTRADAY PRE REVERSAL ALERT"],
                "zones": ["47,483–47,549", "47,269.7"],
                "triggers": ["Daily warning trigger", "Sweep/rejection + CHoCH giảm 15M"],
                "invalidations": ["hypothesis 47,576.4", "candidate 47,576.4"],
                "items": [
                    {"source": "1D SẮP ĐỈNH / SHORT TURN", "zone": "47,483–47,549",
                     "trigger": "Daily warning trigger", "invalidation": "hypothesis 47,576.4",
                     "priority_rank": 2, "score": 49},
                    {"source": "INTRADAY PRE REVERSAL ALERT", "zone": "47,269.7",
                     "trigger": "Sweep/rejection + CHoCH giảm 15M", "invalidation": "candidate 47,576.4",
                     "priority_rank": 1, "score": 77},
                ],
            },
            "long": {"sources": [], "items": []},
        }
        result = MODULE.App._dashboard_compact_preparation_text(snapshot)
        self.assertIn("PRE-ALERT 77/100", result)
        self.assertIn("47,269.7", result)
        self.assertNotIn("47,483–47,549", result)

    def test_compact_preparation_limits_dashboard_to_one_line_per_side(self):
        snapshot = {
            "short": {
                "sources": ["1D SẮP ĐỈNH", "NEAR UPPER LIQUIDITY", "OTHER"],
                "zones": ["47,483–47,549", "48,000", "48,500"],
                "triggers": ["Sweep/rejection + CHoCH giảm 15M và flow xác nhận", "Extra trigger detail"],
                "invalidations": ["hypothesis 47,580"],
            },
            "long": {
                "sources": ["NEAR LOWER LIQUIDITY"],
                "zones": ["46,688", "46,323"],
                "triggers": ["Sweep/reclaim + CHoCH tăng 15M và Spot flow xác nhận"],
                "invalidations": ["hypothesis 46,200"],
            },
        }
        result = MODULE.App._dashboard_compact_preparation_text(snapshot)
        self.assertIn("SHORT PREPARE", result)
        self.assertIn("LONG PREPARE", result)
        self.assertIn("47,483–47,549", result)
        self.assertIn("46,688", result)
        self.assertIn("PREPARE ONLY", result)
        self.assertEqual(len(result.splitlines()), 3)

    def test_compact_dashboard_text_truncates_long_details(self):
        result = MODULE.App._compact_dashboard_text("A" * 250, 80)
        self.assertEqual(len(result), 80)
        self.assertTrue(result.endswith("…"))

    def test_active_setup_snapshot_shows_trigger_retest_and_last_eligible_expiry(self):
        snapshot = MODULE.App._dashboard_active_setup_snapshot({
            "trade_setup": {"status": "WAIT_FLOW"},
            "reversal_setups": {
                "setup_management": {"active_setup_priority": {"side": "SHORT"}},
                "SHORT": {
                    "signal": "BEARISH_RESISTANCE_REJECTION",
                    "lifecycle": "TRIGGERED_WAIT_RETEST",
                    "entry_readiness": "WAIT_CONDITIONS",
                    "early_entry_readiness": "EARLY_ENTRY_WAIT_RETEST",
                    "confirmed_entry_readiness": "WAIT_CONFIRMATION",
                    "expiry": {
                        "display_state": "LAST_ELIGIBLE_BAR",
                        "event_age_15m_bars": 3,
                        "max_age_15m_bars": 4,
                        "eligible_closed_bars_remaining": 0,
                        "expires_on_next_15m_close": True,
                    },
                    "confirmed": {
                        "status": "WAIT_CONFIRMATION",
                        "entry": 47200.8,
                        "retest_min": 47172.5,
                        "retest_max": 47229.1,
                        "stop_loss": 47581.5,
                        "take_profit_1": 46688.0,
                        "risk_reward_1": 1.35,
                        "trigger_confirmation_state": "CLOSED_15M_CONFIRMED",
                        "trigger_closed_15m_confirmed": True,
                        "trigger_retest_confirmed": False,
                        "trigger": "Trigger đã xác nhận; chờ retest riêng.",
                    },
                    "early": {
                        "status": "EARLY_ENTRY_WAIT_RETEST",
                        "entry_min": 47483.8,
                        "entry_max": 47518.0,
                        "stop_loss": 47581.5,
                    },
                },
            },
        })
        self.assertIn("SHORT · BEARISH_RESISTANCE_REJECTION", snapshot["title"])
        self.assertIn("TRIGGER CONFIRMED · WAIT SEPARATE RETEST", snapshot["state"])
        self.assertIn("CONFIRMED TRIGGER", snapshot["levels"])
        self.assertIn("RETEST", snapshot["levels"])
        self.assertIn("TP1", snapshot["levels"])
        self.assertNotIn("EARLY_ENTRY_WAIT_RETEST", snapshot["levels"])
        self.assertNotIn("TP1 —", snapshot["levels"])
        self.assertIn("LAST ELIGIBLE BAR", snapshot["expiry"])
        self.assertIn("EXPIRES NEXT 15M CLOSE", snapshot["expiry"])
        self.assertIn("chờ retest riêng", snapshot["note"])
        self.assertTrue(snapshot["expiry_urgent"])
        self.assertTrue(snapshot["show"])

    def test_expired_active_setup_is_marked_historical_and_inactive(self):
        snapshot = MODULE.App._dashboard_active_setup_snapshot({
            "reversal_setups": {
                "setup_management": {"active_setup_priority": {"side": "LONG"}},
                "LONG": {
                    "signal": "BULLISH_SPRING_CANDIDATE",
                    "lifecycle": "EXPIRED",
                    "expiry": {
                        "state": "EXPIRED",
                        "display_state": "EXPIRED",
                        "event_age_15m_bars": 4,
                        "max_age_15m_bars": 4,
                        "reason": "Event age đã đạt giới hạn.",
                    },
                    "confirmed": {
                        "entry": 42000.0,
                        "stop_loss": 41500.0,
                        "take_profit_1": 43000.0,
                        "trigger_confirmation_state": "CLOSED_15M_CONFIRMED",
                        "trigger_closed_15m_confirmed": True,
                    },
                },
            },
        })
        self.assertIn("LAST SETUP · HISTORICAL · LONG", snapshot["title"])
        self.assertIn("EXPIRED", snapshot["title"])
        self.assertIn("HISTORICAL / INACTIVE PLAN", snapshot["levels"])
        self.assertIn("SETUP INACTIVE", snapshot["expiry"])
        self.assertIn("chờ tín hiệu mới", snapshot["note"])
        self.assertTrue(snapshot["expiry_urgent"])
        self.assertTrue(snapshot["show"])

    def test_target_reached_before_entry_is_historical_and_inactive_in_dashboard(self):
        snapshot = MODULE.App._dashboard_active_setup_snapshot({
            "reversal_setups": {
                "setup_management": {"active_setup_priority": {"side": "SHORT"}},
                "SHORT": {
                    "signal": "BEARISH_CHOCH_RETEST",
                    "lifecycle": "TARGET_REACHED_BEFORE_ENTRY",
                    "entry_readiness": "TARGET_REACHED_BEFORE_ENTRY",
                    "expiry": {
                        "state": "TARGET_REACHED_BEFORE_ENTRY",
                        "display_state": "TARGET_REACHED_BEFORE_ENTRY",
                        "reason": "TP1 đã chạm trước Entry.",
                    },
                    "early": {
                        "status": "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY",
                        "entry_min": 47100.0, "entry_max": 47130.0,
                        "stop_loss": 47230.0, "take_profit_1": 46838.0,
                    },
                    "confirmed": {"status": "WAIT_CONFIRMATION"},
                },
            },
        })
        self.assertIn("LAST SETUP · HISTORICAL · SHORT", snapshot["title"])
        self.assertIn("TARGET_REACHED_BEFORE_ENTRY", snapshot["title"])
        self.assertIn("TP1 REACHED BEFORE ENTRY", snapshot["state"])
        self.assertIn("MISSED MOVE", snapshot["expiry"])
        self.assertIn("HISTORICAL / INACTIVE PLAN", snapshot["levels"])
        self.assertIn("không đuổi giá", snapshot["note"])
        self.assertTrue(snapshot["expiry_urgent"])
        self.assertTrue(snapshot["show"])

    def test_historical_summary_does_not_get_active_setup_prefix(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertIn('startswith("LAST SETUP · HISTORICAL")', source)


    def test_no_active_setup_snapshot_is_hidden_from_dashboard(self):
        snapshot = MODULE.App._dashboard_active_setup_snapshot({
            "reversal_setups": {
                "setup_management": {"active_setup_priority": {"side": "—"}},
                "pre_alerts": {
                    "SHORT": {"state": "PRE_REVERSAL_ALERT", "score": 77, "level": 47269.7},
                },
            },
        })
        self.assertFalse(snapshot["show"])
        self.assertEqual(snapshot["title"], "NO ACTIVE STRUCTURAL SETUP")

    def test_daily_top_warning_keeps_short_preparation_and_suppresses_long(self):
        report = {
            "btc_price": 47000.0,
            "flow": {"bias": "CONFLICT"},
            "trade_setup": {"status": "WAIT_FLOW", "direction": None},
            "liquidation": {
                "nearest_short_zones": [
                    {"min_price": 47495.0, "max_price": 47530.0, "distance_abs_pct": 0.50},
                ],
                "nearest_long_zones": [
                    {"min_price": 46740.0, "max_price": 46740.0, "distance_abs_pct": 0.55},
                ],
            },
            "reversal_setups": {
                "prediction_radar": {
                    "daily_swing_cycle": {
                        "state": "SECOND_LEG", "direction": "BULLISH", "daily_bias": "BULLISH",
                        "daily_close": 46900.0, "entry_lane": "WAIT_NEXT_4H_1H_PULLBACK",
                        "invalidation": 46100.0,
                        "turning_points": {
                            "current_leg": "UP",
                            "active_extreme": {"type": "HIGH", "price": 47200.0},
                            "candidate": {"state": "NO_ACTIVE_TURN"},
                        },
                        "breakout_watch": {
                            "status": "PRE_BREAKOUT_WATCH", "direction": "BEARISH",
                            "trigger_long": 47500.0, "trigger_short": 46500.0,
                            "compression_ratio": 0.80,
                        },
                    },
                    "major_reversal": {
                        "status": "PRECURSOR_WATCH", "best_side": "SHORT",
                        "SHORT": {"state": "PRECURSOR_WATCH", "level": 47394.0,
                                  "distance_pct": 0.83, "score": 52, "invalidation": 47600.0},
                    },
                    "breakout_lifecycle": {
                        "state": "SECOND_LEG", "direction": "BULLISH", "timeframe": "4h",
                        "breakout_level": 46800.0, "trigger": 46850.0, "invalidation": 46400.0,
                    },
                },
                "pre_alerts": {
                    "SHORT": {"state": "PRE_REVERSAL_ALERT", "level": 47269.7, "score": 95},
                    "LONG": {
                        "state": "PRE_REVERSAL_ALERT", "level": 46851.7, "score": 80,
                        "evidence": ["Râu từ chối", "Hấp thụ đối ứng"],
                    },
                },
                "early_reversal_candidates": {
                    "SHORT": {"state": "OBSERVATION_ZONE", "entry_trigger": 47055.2,
                              "invalidation": 47408.2},
                },
                "SHORT": {
                    "signal": "BEARISH_UTAD_CANDIDATE", "lifecycle": "SETUP_ARMED",
                    "level": 47269.7, "entry_readiness": "WATCH_ONLY_NO_VALID_TP",
                    "early": {"status": "EARLY_ENTRY_ARMED", "entry_min": 47243.5,
                              "entry_max": 47271.3, "stop_loss": 47408.2},
                    "confirmed": {"status": "WAIT_CONFIRMATION", "trigger": 47055.2},
                    "watch_only_reason": "Thiếu TP1/RR hợp lệ.",
                },
            },
        }
        snapshot = MODULE.App._dashboard_trade_preparation_snapshot(report)
        self.assertTrue(snapshot["active"])
        self.assertIn("1D SẮP ĐỈNH / SHORT TURN", snapshot["short"]["sources"])
        self.assertIn("INTRADAY PRE REVERSAL ALERT", snapshot["short"]["sources"])
        self.assertIn("STRUCTURAL BEARISH UTAD CANDIDATE", snapshot["short"]["sources"])
        self.assertIn("NEAR UPPER LIQUIDITY", snapshot["short"]["sources"])
        self.assertIn("LOWER LIQUIDITY BREAKDOWN ALTERNATIVE", snapshot["short"]["sources"])
        self.assertIn("DAILY BREAKDOWN / 1D", snapshot["short"]["sources"])
        self.assertTrue(snapshot["long"]["sources"])
        self.assertIn("INTRADAY PRE REVERSAL ALERT", snapshot["long"]["sources"])
        self.assertIn("1D TOP", snapshot["title"])
        self.assertIn("COUNTER-TREND WATCH", snapshot["long"]["text"])
        self.assertIn("ENTRY GATE LOCKED BY 1D TOP", snapshot["long"]["text"])
        self.assertIn("NOT ENTRY", snapshot["long"]["text"])
        self.assertIn("PREPARE", snapshot["short"]["text"])
        self.assertIn("NOT ENTRY", snapshot["short"]["text"])
        self.assertIn("Spot/Futures đang xung đột", snapshot["short"]["text"])
        self.assertIn("hypothesis $47,600.0", snapshot["short"]["text"])
        self.assertIn("DAILY BREAKDOWN", snapshot["short"]["text"])

    def test_trade_preparation_is_empty_when_no_alerts_or_liquidity_watches_exist(self):
        snapshot = MODULE.App._dashboard_trade_preparation_snapshot({
            "flow": {"bias": "NEUTRAL"},
            "trade_setup": {"status": "WAIT_FLOW"},
            "reversal_setups": {
                "prediction_radar": {
                    "daily_swing_cycle": {
                        "state": "RANGE_WATCH", "direction": "UNRESOLVED",
                        "daily_bias": "MIXED",
                        "turning_points": {"current_leg": "UNRESOLVED"},
                    },
                    "major_reversal": {
                        "LONG": {"state": "NO_NEAR_MAJOR_LEVEL"},
                        "SHORT": {"state": "NO_NEAR_MAJOR_LEVEL"},
                    },
                    "breakout_lifecycle": {"state": "NO_RECENT_BREAKOUT", "direction": "UNRESOLVED"},
                },
                "pre_alerts": {
                    "LONG": {"state": "WAIT"},
                    "SHORT": {"state": "WAIT"},
                },
            },
        })
        self.assertFalse(snapshot["active"])
        self.assertIn("NO ACTIVE PREPARATION", snapshot["title"])
        self.assertIn("không dùng cảnh báo đơn lẻ làm Entry", snapshot["text"])

    def test_compact_dashboard_wraplength_tracks_card_width(self):
        class FakeMaster:
            def __init__(self, width):
                self.width = width
            def winfo_width(self):
                return self.width

        class FakeLabel:
            def __init__(self, width):
                self.master = FakeMaster(width)
                self.options = {}
            def winfo_exists(self):
                return True
            def configure(self, **kwargs):
                self.options.update(kwargs)

        dashboard = type("DashboardStub", (), {})()
        entry_label = FakeLabel(300)
        radar_label = FakeLabel(420)
        narrow_label = FakeLabel(150)
        very_narrow_label = FakeLabel(90)
        dashboard.dashboard_entry_wrap_labels = [entry_label, narrow_label, very_narrow_label]
        dashboard.dashboard_radar_wrap_labels = [radar_label]
        MODULE.App._update_dashboard_compact_wraplengths(dashboard)
        self.assertEqual(entry_label.options["wraplength"], 266)
        self.assertEqual(radar_label.options["wraplength"], 386)
        self.assertEqual(narrow_label.options["wraplength"], 116)
        self.assertEqual(very_narrow_label.options["wraplength"], 72)

    def test_dashboard_uses_stacked_panels_when_window_is_narrow(self):
        self.assertEqual(MODULE.App._dashboard_column_count(540), 1)
        self.assertEqual(MODULE.App._dashboard_column_count(919), 1)
        self.assertEqual(MODULE.App._dashboard_column_count(920), 2)
        self.assertEqual(MODULE.App._dashboard_column_count(1280), 2)

    def test_entry_trade_panel_hides_watch_only_candidates(self):
        snapshot = MODULE.App._dashboard_entry_trade_snapshot({
            "trade_setup": {"status": "WAIT_1H_STRUCTURE", "reason": "1H chưa xác nhận."},
            "reversal_setups": {
                "LONG": {"signal": None, "entry_readiness": "WAIT"},
                "SHORT": {
                    "signal": "BEARISH_UTAD_CANDIDATE",
                    "entry_readiness": "WATCH_ONLY_NO_VALID_TP",
                    "watch_only_reason": "Không có TP1/RR hợp lệ.",
                    "early": {"status": "EARLY_ENTRY_WAIT_RETEST"},
                    "confirmed": {"status": "WATCH_ONLY_NO_VALID_TP"},
                },
            },
        })
        self.assertFalse(snapshot["has_entry"])
        self.assertEqual(snapshot["title"], "NO ACTIVE ENTRY")
        self.assertIn("WAIT", snapshot["state"])
        self.assertNotIn("47,135", snapshot["levels"])

    def test_entry_trade_panel_shows_only_valid_conditional_trend_entry(self):
        snapshot = MODULE.App._dashboard_entry_trade_snapshot({
            "trade_setup": {
                "status": "READY_CONDITIONAL_ENTRY", "direction": "BEARISH",
                "daily_bias": "BEARISH", "daily_alignment_status": "ALIGNED",
                "entry": 47108.8, "stop_loss": 47204.3,
                "take_profit_1": 46900.0, "take_profit_2": 46750.0,
                "risk_reward_1": 1.5, "reason": "Flow + 1H/4H confirmed.",
            },
            "reversal_setups": {},
        })
        self.assertTrue(snapshot["has_entry"])
        self.assertIn("SHORT · TREND TRADE", snapshot["title"])
        self.assertIn("ENTRY PLAN READY", snapshot["state"])
        self.assertIn("47,108.8", snapshot["levels"])
        self.assertIn("SL $47,204.3", snapshot["levels"])
        self.assertIn("TP1 $46,900.0", snapshot["levels"])
        self.assertIn("NOT AN ORDER", snapshot["state"])

    def test_entry_trade_panel_requires_global_permission_for_reversal(self):
        blocked = MODULE.App._dashboard_entry_trade_snapshot({
            "trade_setup": {"status": "WAIT"},
            "reversal_setups": {
                "LONG": {
                    "entry_readiness": "WAIT_CONDITIONS",
                    "early": {"status": "EARLY_ENTRY_READY", "entry": 46000.0,
                              "stop_loss": 45500.0, "take_profit_1": 47000.0},
                },
            },
        })
        self.assertFalse(blocked["has_entry"])
        ready = MODULE.App._dashboard_entry_trade_snapshot({
            "trade_setup": {"status": "WAIT"},
            "reversal_setups": {
                "LONG": {
                    "entry_readiness": "ENTRY_READY",
                    "early": {"status": "EARLY_ENTRY_READY", "entry": 46000.0,
                              "stop_loss": 45500.0, "take_profit_1": 47000.0,
                              "risk_reward_1": 2.0},
                },
            },
        })
        self.assertTrue(ready["has_entry"])
        self.assertIn("LONG · REVERSAL EARLY", ready["title"])

    def test_precursor_watch_short_is_shown_as_early_top_warning_on_up_leg(self):
        snapshot = MODULE.App._dashboard_daily_alert_snapshot(
            {
                "state": "REVERSAL_PREPARE", "direction": "BULLISH",
                "daily_bias": "BEARISH", "daily_close": 45715.6,
                "turning_points": {
                    "current_leg": "UP",
                    "active_extreme": {"type": "HIGH", "price": 46483.2},
                    "candidate": {"state": "NO_ACTIVE_TURN"},
                },
            },
            {
                "major_reversal": {
                    "status": "PRECURSOR_WATCH", "best_side": "SHORT",
                    "SHORT": {"state": "PRECURSOR_WATCH", "level": 47394.0,
                              "distance_pct": 0.83, "score": 52},
                },
                "breakout": {"status": "NO_CLEAR_COMPRESSION", "direction": "BEARISH"},
            },
        )
        self.assertEqual(set(snapshot), {"top"})
        self.assertIn("PRECURSOR WATCH", snapshot["top"]["state"])
        self.assertIn("CHƯA XÁC NHẬN ĐỈNH 1D", snapshot["top"]["state"])
        self.assertIn("47,394", snapshot["top"]["detail"])
        self.assertIn("NOT ENTRY", snapshot["top"]["state"])

    def test_daily_alert_radar_returns_only_currently_active_alerts(self):
        snapshot = MODULE.App._dashboard_daily_alert_snapshot(
            {
                "state": "REVERSAL_PREPARE", "direction": "BULLISH", "daily_bias": "BEARISH",
                "daily_close": 45715.6, "trigger_long": 47400.0, "trigger_short": 40700.0,
                "turning_points": {
                    "current_leg": "UP",
                    "active_extreme": {"type": "HIGH", "price": 47100.0},
                    "candidate": {"state": "PRECURSOR_WATCH", "side": "SHORT", "score": 48},
                },
            },
            {
                "major_reversal": {
                    "SHORT": {"state": "REVERSAL_BUILDING", "level": 47394.0,
                              "distance_pct": 0.96, "score": 67},
                    "LONG": {"state": "NO_NEAR_MAJOR_LEVEL", "score": 0},
                },
                # Intraday compression / breakout must never become a Daily alert.
                "breakout": {"status": "PRE_BREAKOUT_WATCH", "direction": "BEARISH"},
                "breakout_lifecycle": {"state": "CONFIRMED_BREAKOUT", "direction": "BULLISH", "timeframe": "4h"},
            },
        )
        self.assertEqual(set(snapshot), {"top"})
        self.assertIn("AT-ZONE REVERSAL BUILDING", snapshot["top"]["state"])
        self.assertIn("NOT ENTRY", snapshot["top"]["state"])

    def test_daily_prebreakout_alert_shows_exact_daily_close_threshold(self):
        snapshot = MODULE.App._dashboard_daily_alert_snapshot(
            {
                "state": "REVERSAL_PREPARE", "direction": "BULLISH", "daily_bias": "BEARISH",
                "breakout_watch": {
                    "status": "PRE_BREAKOUT_WATCH", "direction": "BULLISH",
                    "trigger_long": 51025.0, "trigger_short": 48975.0,
                    "compression_ratio": 0.78,
                },
            },
            {
                "breakout": {"status": "NO_CLEAR_COMPRESSION", "direction": "BEARISH"},
                "breakout_lifecycle": {"state": "CONFIRMED_BREAKOUT", "direction": "BEARISH", "timeframe": "4h"},
            },
        )
        self.assertEqual(set(snapshot), {"breakout"})
        self.assertIn("EARLY ALERT", snapshot["breakout"]["state"])
        self.assertIn("BREAK ABOVE", snapshot["breakout"]["state"])
        self.assertIn("51,025", snapshot["breakout"]["detail"])
        self.assertIn("nến 1D phải đóng trên", snapshot["breakout"]["detail"])
        self.assertTrue(snapshot["breakout"]["active"])

    def test_daily_prebreakout_alert_can_show_both_boundaries_when_direction_unresolved(self):
        snapshot = MODULE.App._dashboard_daily_alert_snapshot(
            {
                "state": "RANGE_WATCH", "daily_bias": "MIXED",
                "breakout_watch": {
                    "status": "PRE_BREAKOUT_WATCH", "direction": "UNRESOLVED",
                    "trigger_long": 51025.0, "trigger_short": 48975.0,
                    "compression_ratio": 0.75,
                },
            },
            {},
        )
        self.assertEqual(set(snapshot), {"breakout"})
        self.assertIn("TWO-SIDED", snapshot["breakout"]["state"])
        self.assertIn("51,025", snapshot["breakout"]["detail"])
        self.assertIn("48,975", snapshot["breakout"]["detail"])

    def test_intraday_breakout_without_daily_compression_does_not_create_daily_alert(self):
        snapshot = MODULE.App._dashboard_daily_alert_snapshot(
            {"state": "REVERSAL_PREPARE", "daily_bias": "BEARISH"},
            {"breakout": {"status": "PRE_BREAKOUT_WATCH", "direction": "BULLISH"}},
        )
        self.assertEqual(snapshot, {})

    def test_bearish_daily_up_leg_is_labeled_corrective_rally_not_continuation(self):
        snapshot = MODULE.App._dashboard_daily_alert_snapshot(
            {
                "state": "TREND_ACTIVE", "direction": "BEARISH", "daily_bias": "BEARISH",
                "daily_close": 45715.6, "entry_lane": "WAIT_NEXT_4H_1H_PULLBACK",
                "turning_points": {"current_leg": "UP", "candidate": {"state": "NO_ACTIVE_TURN"}},
            },
            {},
        )
        alert = snapshot["bear_continue"]
        self.assertEqual(alert["title"], "HỒI TRONG XU HƯỚNG GIẢM · 1D")
        self.assertIn("COUNTER-TREND PULLBACK", alert["state"])
        self.assertIn("Leg UP", alert["detail"])
        self.assertNotIn("GIẢM TIẾP DIỄN", alert["title"])

    def test_bullish_daily_down_leg_is_labeled_pullback_not_continuation(self):
        snapshot = MODULE.App._dashboard_daily_alert_snapshot(
            {
                "state": "TREND_ACTIVE", "direction": "BULLISH", "daily_bias": "BULLISH",
                "daily_close": 52000.0, "entry_lane": "WAIT_NEXT_4H_1H_PULLBACK",
                "turning_points": {"current_leg": "DOWN", "candidate": {"state": "NO_ACTIVE_TURN"}},
            },
            {},
        )
        alert = snapshot["bull_continue"]
        self.assertEqual(alert["title"], "ĐIỀU CHỈNH TRONG XU HƯỚNG TĂNG · 1D")
        self.assertIn("COUNTER-TREND PULLBACK", alert["state"])
        self.assertIn("Leg DOWN", alert["detail"])
        self.assertNotIn("TĂNG TIẾP DIỄN", alert["title"])

    def test_daily_top_marks_long_observation_zone_audit_only(self):
        tag = MODULE.daily_observation_zone_audit_label(
            "LONG", {"top": {"title": "1D SẮP ĐỈNH"}},
        )
        self.assertEqual(tag, " · COUNTER-TREND WATCH · ENTRY GATE LOCKED BY 1D TOP")

    def test_daily_top_does_not_suppress_short_observation_zone(self):
        tag = MODULE.daily_observation_zone_audit_label(
            "SHORT", {"top": {"title": "1D SẮP ĐỈNH"}},
        )
        self.assertEqual(tag, "")

    def test_daily_bottom_marks_short_observation_zone_audit_only(self):
        tag = MODULE.daily_observation_zone_audit_label(
            "SHORT", {"bottom": {"title": "1D SẮP ĐÁY"}},
        )
        self.assertEqual(tag, " · COUNTER-TREND WATCH · ENTRY GATE LOCKED BY 1D BOTTOM")

    def test_daily_bottom_does_not_suppress_long_observation_zone(self):
        tag = MODULE.daily_observation_zone_audit_label(
            "LONG", {"bottom": {"title": "1D SẮP ĐÁY"}},
        )
        self.assertEqual(tag, "")

    def test_both_daily_turn_warnings_mark_both_observation_zones_audit_only(self):
        alerts = {
            "top": {"title": "1D SẮP ĐỈNH"},
            "bottom": {"title": "1D SẮP ĐÁY"},
        }
        self.assertIn("DAILY TURN CONFLICT", MODULE.daily_observation_zone_audit_label("LONG", alerts))
        self.assertIn("DAILY TURN CONFLICT", MODULE.daily_observation_zone_audit_label("SHORT", alerts))

    def test_daily_alert_radar_marks_confirmed_daily_second_leg(self):
        snapshot = MODULE.App._dashboard_daily_alert_snapshot(
            {
                "state": "SECOND_LEG", "direction": "BULLISH", "daily_bias": "BULLISH",
                "daily_close": 52000.0, "entry_lane": "WAIT_NEXT_4H_1H_PULLBACK",
                "turning_points": {"current_leg": "UP", "candidate": {"state": "NO_ACTIVE_TURN"}},
            },
            {},
        )
        self.assertEqual(set(snapshot), {"bull_continue"})
        self.assertIn("ACTIVE · BULLISH DAILY CONTINUATION", snapshot["bull_continue"]["state"])

    def test_daily_alert_radar_uses_daily_breakout_not_intraday_breakout_for_1d_alert(self):
        snapshot = MODULE.App._dashboard_daily_alert_snapshot(
            {
                "state": "DAILY_BREAKOUT_CONFIRMED", "direction": "BULLISH",
                "daily_bias": "BULLISH", "trigger_long": 51000.0,
                "turning_points": {"current_leg": "UP", "candidate": {"state": "NO_ACTIVE_TURN"}},
            },
            {
                "breakout_lifecycle": {"state": "CONFIRMED_BREAKOUT", "direction": "BULLISH", "timeframe": "4h"},
            },
        )
        self.assertIn("1D BREAKOUT CONFIRMED", snapshot["breakout"]["state"])
        self.assertIn("WAIT RETEST", snapshot["breakout"]["state"])
        self.assertIn("51,000", snapshot["breakout"]["detail"])

    def test_live_price_extension_is_not_mislabeled_as_daily_retracement(self):
        snapshot = MODULE.App._dashboard_swing_progress_snapshot({
            "state": "CONTINUATION", "daily_bias": "BULLISH", "event_age_1d_bars": 0,
            "retest_detected": False, "exhaustion_warning": False,
            "entry_lane": "WAIT_NEXT_4H_1H_PULLBACK",
            "structure": {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL", "15m": "RANGE_OR_MIXED"},
            "turning_points": {
                "current_leg": "UP", "retracement_pct": 0, "live_extension_pct": 0.99,
                "live_extension_direction": "ABOVE",
                "active_extreme": {"type": "HIGH", "price": 46483.2, "basis": "LAST_CLOSED_1D_CANDLE"},
                "confirmed_turns": [], "candidate": {"state": "NO_ACTIVE_TURN"},
            },
            "intraday_breakout": {"state": "CONFIRMED_BREAKOUT", "direction": "BULLISH", "timeframe": "4h"},
            "next_action": "Chờ pullback 4H/1H.",
        })
        self.assertIn("LAST CLOSED 1D HIGH", snapshot["detail"])
        self.assertIn("LIVE ABOVE +0.99%", snapshot["detail"])
        self.assertIn("DAILY CLOSE NOT CONFIRMED", snapshot["detail"])

    def test_swing_progress_snapshot_tracks_leg_retest_exhaustion_and_timeframes(self):
        snapshot = MODULE.App._dashboard_swing_progress_snapshot({
            "state": "SECOND_LEG", "daily_bias": "BULLISH",
            "event_age_1d_bars": 3, "retest_detected": True,
            "exhaustion_warning": False, "entry_lane": "WAIT_NEXT_4H_1H_PULLBACK",
            "intraday_breakout": {
                "state": "SECOND_LEG", "direction": "BULLISH", "timeframe": "4h",
            },
            "structure": {
                "4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL",
                "15m": "RANGE_OR_MIXED",
            },
            "next_action": "Chờ pullback 4H/1H kế tiếp.",
        })
        self.assertIn("SECOND LEG", snapshot["phase"])
        self.assertIn("1D BULLISH", snapshot["detail"])
        self.assertIn("4H BULLISH_HH_HL", snapshot["detail"])
        self.assertIn("1H BULLISH_HH_HL", snapshot["detail"])
        self.assertIn("RETEST OBSERVED", snapshot["detail"])
        self.assertIn("NO EXHAUSTION WARNING", snapshot["detail"])
        self.assertIn("3 daily bars since event", snapshot["detail"])
        self.assertGreaterEqual(len(snapshot["detail"].splitlines()), 5)
        self.assertIn("WAIT_NEXT_4H_1H_PULLBACK", snapshot["next"])

    def test_swing_progress_snapshot_renders_confirmed_daily_pivots_and_turn_radar(self):
        snapshot = MODULE.App._dashboard_swing_progress_snapshot({
            "state": "REVERSAL_PREPARE", "daily_bias": "BEARISH",
            "event_age_1d_bars": 8, "retest_detected": True,
            "exhaustion_warning": False, "entry_lane": "WAIT_15M_TRIGGER_AND_1H_HOLD",
            "structure": {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL", "15m": "RANGE_OR_MIXED"},
            "turning_points": {
                "current_leg": "DOWN", "retracement_pct": 2.1,
                "active_extreme": {"type": "LOW", "price": 42000.0},
                "confirmed_turns": [
                    {"type": "HIGH", "price": 60000.0},
                    {"type": "LOW", "price": 41000.0},
                    {"type": "HIGH", "price": 54000.0},
                    {"type": "LOW", "price": 42000.0},
                ],
                "candidate": {"state": "PRECURSOR_WATCH", "side": "LONG", "score": 48},
            },
            "intraday_breakout": {"state": "CONFIRMED_BREAKOUT", "direction": "BULLISH", "timeframe": "4h"},
            "next_action": "Chờ 1H xác nhận và 15M trigger.",
        })
        self.assertIn("1D PIVOTS", snapshot["detail"])
        self.assertIn("HIGH $60,000.0", snapshot["detail"])
        self.assertIn("LOW $42,000.0", snapshot["detail"])
        self.assertIn("ACTIVE DOWN LEG", snapshot["detail"])
        self.assertIn("TURN RADAR · LONG PRECURSOR_WATCH", snapshot["detail"])

    def test_daily_cycle_snapshot_exposes_daily_bias_and_multitimeframe_location(self):
        snapshot = MODULE.App._dashboard_cycle_snapshot({
            "state": "REVERSAL_PREPARE", "direction": "BULLISH", "daily_bias": "BEARISH",
            "score": 30, "daily_close": 45715.6, "sma20": 49229.2, "sma50": 60870.6,
            "range_low": 40797.1, "range_high": 61479.0, "compression_ratio": 0.94,
            "structure": {"4h": "BULLISH_HH_HL", "1h": "BULLISH_HH_HL", "15m": "RANGE_OR_MIXED"},
            "next_action": "Chờ 4H structure và Daily close xác nhận.",
        })
        self.assertIn("REVERSAL WATCH", snapshot["title"])
        self.assertIn("DAILY BIAS BEARISH", snapshot["title"])
        self.assertIn("1D BEARISH", snapshot["structure"])
        self.assertIn("4H BULLISH_HH_HL", snapshot["structure"])
        self.assertIn("NOW: REVERSAL WATCH", snapshot["progress"])
        self.assertIn("ngược xu hướng Daily", snapshot["explanation"])
        self.assertIn("Daily close", snapshot["next"])

    def test_long_candidate_triggered_is_not_rendered_as_entry_ready(self):
        snapshot = MODULE.App._dashboard_side_lane_snapshot(
            "LONG", {"lifecycle": "WAIT_SETUP"},
            {"state": "EARLY_CANDIDATE_TRIGGERED", "entry_trigger": 46948.0,
             "invalidation": 46751.6, "take_profit_1": 47269.7,
             "take_profit_2": 47337.0, "risk_reward_1": 1.64},
            {"state": "OBSERVATION_ZONE", "level": 46767.6, "score": 52},
        )
        self.assertIn("EARLY_CANDIDATE_TRIGGERED", snapshot["title"])
        self.assertIn("CHƯA PHẢI ENTRY READY", snapshot["state"])
        self.assertIn("46,948", snapshot["levels"])
        self.assertIn("ret​​est riêng".replace("\u200b", ""), snapshot["next"])
        self.assertIn("NOT ENTRY", snapshot["alert"])

    def test_expired_candidate_levels_are_marked_historical_and_inactive(self):
        snapshot = MODULE.App._dashboard_side_lane_snapshot(
            "LONG", {"lifecycle": "WAIT_SETUP"},
            {"state": "EXPIRED", "entry_trigger": 46948.0,
             "invalidation": 46751.6, "take_profit_1": 47269.7,
             "take_profit_2": 47337.0, "risk_reward_1": 1.64},
            {"state": "OBSERVATION_ZONE", "level": 46767.6, "score": 37},
        )
        self.assertTrue(snapshot["levels"].startswith("HISTORICAL / INACTIVE"))
        self.assertIn("CANDIDATE EXPIRED", snapshot["state"])

    def test_pre_alert_short_is_kept_separate_from_trade_setup(self):
        snapshot = MODULE.App._dashboard_side_lane_snapshot(
            "SHORT", {"lifecycle": "WAIT_SETUP"},
            {"state": "WAIT"},
            {"state": "PRE_REVERSAL_ALERT", "level": 47135.2, "score": 80,
             "evidence": ["Râu từ chối", "Có dấu hiệu hấp thụ"]},
        )
        self.assertIn("PRE-ALERT ONLY", snapshot["state"])
        self.assertIn("NOT ENTRY", snapshot["state"])
        self.assertIn("47,135", snapshot["alert"])
        self.assertIn("CHoCH 15M", snapshot["next"])


    def test_dashboard_entry_snapshot_accepts_valid_continuation_route(self):
        report = {
            "flow": {"bias": "BEARISH"},
            "trade_setup": {"status": "WAIT_FLOW"},
            "reversal_setups": {
                "prediction_radar": {"daily_swing_cycle": {"daily_bias": "BEARISH"}},
                "SHORT": {
                    "signal": "BEARISH_CHOCH_RETEST",
                    "daily_entry_permission": True,
                    "daily_bias": "BEARISH",
                    "daily_alignment": "WITH_DAILY_TREND",
                    "entry_readiness": "ENTRY_READY",
                    "continuation": {
                        "status": "CONTINUATION_ENTRY_READY",
                        "daily_entry_permission": True,
                        "entry": 98.0, "stop_loss": 105.0,
                        "take_profit_1": 88.0, "take_profit_2": None,
                        "risk_reward_1": 1.43,
                        "trigger": "Closed trigger + follow-through; no retest.",
                    },
                },
            },
        }
        snapshot = MODULE.App._dashboard_entry_trade_snapshot(report)
        self.assertTrue(snapshot["has_entry"])
        self.assertIn("SHORT · REVERSAL CONTINUATION", snapshot["title"])
        self.assertIn("ENTRY $98.0", snapshot["levels"])
        self.assertIn("RR 1.43R", snapshot["levels"])

    def test_dashboard_cycle_snapshot_does_not_call_mixed_structure_an_active_daily_trend(self):
        daily = {
            "state": "TREND_ACTIVE", "direction": "BEARISH", "daily_bias": "MIXED",
            "daily_structure_bias": "MIXED", "daily_structure_broken": False,
            "turning_points": {"current_leg": "UP"},
        }
        snapshot = MODULE.App._dashboard_cycle_snapshot(daily)
        self.assertIn("STRUCTURE MIXED", snapshot["title"])
        self.assertIn("MACRO BEARISH", snapshot["title"])
        self.assertIn("CURRENT LEG BULLISH", snapshot["explanation"])
        self.assertIn("CYCLE CONTEXT ONLY", snapshot["progress"])
        self.assertNotIn("TREND ACTIVE · BEARISH", snapshot["title"])

    def test_dashboard_cycle_snapshot_marks_broken_daily_structure_for_reassessment(self):
        daily = {
            "state": "TREND_ACTIVE", "direction": "BEARISH", "daily_bias": "MIXED",
            "daily_structure_bias": "BEARISH", "daily_structure_broken": True,
            "turning_points": {"current_leg": "UP"},
        }
        snapshot = MODULE.App._dashboard_cycle_snapshot(daily)
        self.assertIn("STRUCTURE BROKEN", snapshot["title"])
        self.assertIn("PRIOR BEARISH INVALIDATED", snapshot["title"])
        self.assertIn("STRUCTURE BROKEN", snapshot["progress"])
        self.assertIn("CURRENT LEG BULLISH", snapshot["explanation"])
        label = MODULE.daily_cycle_context_label(daily)
        self.assertIn("DAILY STRUCTURE BROKEN", label)
        self.assertIn("PRIOR STRUCTURE BEARISH INVALIDATED", label)

    def test_daily_bullish_continuation_suppresses_short_only(self):
        alerts = {
            "bull_continue": {
                "active": True, "direction": "BULLISH",
                "gate_reason": "1D BULLISH TREND",
            },
        }
        self.assertEqual(MODULE.daily_setup_suppression_reason("SHORT", alerts), "1D BULLISH TREND")
        self.assertEqual(MODULE.daily_setup_suppression_reason("LONG", alerts), "")

    def test_daily_bearish_continuation_suppresses_long_only(self):
        alerts = {
            "bear_continue": {
                "active": True, "direction": "BEARISH",
                "gate_reason": "1D BEARISH TREND",
            },
        }
        self.assertEqual(MODULE.daily_setup_suppression_reason("LONG", alerts), "1D BEARISH TREND")
        self.assertEqual(MODULE.daily_setup_suppression_reason("SHORT", alerts), "")

    def test_daily_bullish_breakout_suppresses_short_only(self):
        alerts = {
            "breakout": {
                "active": True, "direction": "BULLISH",
                "gate_reason": "1D BULLISH BREAKOUT",
            },
        }
        self.assertEqual(MODULE.daily_setup_suppression_reason("SHORT", alerts), "1D BULLISH BREAKOUT")
        self.assertEqual(MODULE.daily_setup_suppression_reason("LONG", alerts), "")

    def test_daily_bearish_breakdown_suppresses_long_only(self):
        alerts = {
            "breakout": {
                "active": True, "direction": "BEARISH",
                "gate_reason": "1D BEARISH BREAKDOWN",
            },
        }
        self.assertEqual(MODULE.daily_setup_suppression_reason("LONG", alerts), "1D BEARISH BREAKDOWN")
        self.assertEqual(MODULE.daily_setup_suppression_reason("SHORT", alerts), "")

    def test_two_sided_daily_breakout_suppresses_both_directions(self):
        alerts = {
            "breakout": {
                "active": True, "direction": "UNRESOLVED",
                "direction_unresolved": True,
                "gate_reason": "DAILY BREAKOUT DIRECTION UNRESOLVED",
            },
        }
        for side in ("LONG", "SHORT"):
            self.assertEqual(
                MODULE.daily_setup_suppression_reason(side, alerts),
                "DAILY BREAKOUT DIRECTION UNRESOLVED",
            )

    def test_conflicting_daily_bullish_and_bearish_alerts_suppress_both(self):
        alerts = {
            "bull_continue": {"active": True, "direction": "BULLISH"},
            "bear_continue": {"active": True, "direction": "BEARISH"},
        }
        for side in ("LONG", "SHORT"):
            self.assertEqual(MODULE.daily_setup_suppression_reason(side, alerts), "DAILY DIRECTION CONFLICT")

    def test_daily_top_turn_has_priority_over_bullish_continuation_context(self):
        alerts = {
            "top": {"active": True, "direction": "BEARISH"},
            "bull_continue": {"active": True, "direction": "BULLISH"},
        }
        self.assertEqual(MODULE.daily_setup_suppression_reason("LONG", alerts), "1D TOP")
        self.assertEqual(MODULE.daily_setup_suppression_reason("SHORT", alerts), "")

    def test_daily_bearish_continuation_is_visible_but_gates_long_entry_panel(self):
        radar = {
            "daily_swing_cycle": {
                "state": "TREND_ACTIVE", "direction": "BEARISH",
                "daily_bias": "BEARISH", "daily_close": 45000.0,
                "turning_points": {"current_leg": "DOWN", "candidate": {"state": "NO_ACTIVE_TURN"}},
            },
        }
        report = {
            "trade_setup": {"status": "WAIT"},
            "reversal_setups": {
                "prediction_radar": radar,
                "LONG": {
                    "entry_readiness": "ENTRY_READY",
                    "early": {
                        "status": "EARLY_ENTRY_READY", "entry": 44000.0,
                        "stop_loss": 44500.0, "take_profit_1": 43000.0,
                    },
                },
            },
        }
        alerts = MODULE.App._dashboard_daily_alert_snapshot(
            radar["daily_swing_cycle"], radar,
        )
        self.assertIn("bear_continue", alerts)
        self.assertEqual(alerts["bear_continue"]["direction"], "BEARISH")
        snapshot = MODULE.App._dashboard_entry_trade_snapshot(report)
        self.assertFalse(snapshot["has_entry"])
        self.assertEqual(snapshot["title"], "NO ACTIVE ENTRY")

    def test_daily_bullish_continuation_gates_short_trade_preparation_lane(self):
        daily = {
            "state": "TREND_ACTIVE", "direction": "BULLISH",
            "daily_bias": "BULLISH", "daily_close": 52000.0,
            "turning_points": {"current_leg": "UP", "candidate": {"state": "NO_ACTIVE_TURN"}},
        }
        report = {"reversal_setups": {"prediction_radar": {"daily_swing_cycle": daily}}}
        snapshot = MODULE.App._dashboard_trade_preparation_snapshot(report)
        self.assertTrue(snapshot["short"]["suppressed"])
        self.assertEqual(snapshot["short"]["suppressed_reason"], "1D BULLISH TREND")
        self.assertIn("COUNTER-TREND WATCH ONLY", snapshot["short"]["text"])
        self.assertIn("ENTRY GATE LOCKED BY 1D BULLISH TREND", snapshot["short"]["text"])
        self.assertIn("1D BULLISH CONTINUATION", snapshot["long"]["sources"])
        self.assertIn("SHORT COUNTER-TREND WATCH VISIBLE", snapshot["title"])
        self.assertIn("ENTRY GATE LOCKED BY 1D BULLISH TREND", snapshot["title"])

    def test_daily_breakout_warning_metadata_is_directional(self):
        bull = MODULE.App._dashboard_daily_alert_snapshot(
            {"state": "PREPARE_BREAKOUT_LONG", "direction": "BULLISH", "trigger_long": 51000.0},
            {},
        )
        bear = MODULE.App._dashboard_daily_alert_snapshot(
            {"state": "PREPARE_BREAKDOWN_SHORT", "direction": "BEARISH", "trigger_short": 45000.0},
            {},
        )
        self.assertEqual(bull["breakout"]["direction"], "BULLISH")
        self.assertEqual(bear["breakout"]["direction"], "BEARISH")
        self.assertEqual(
            MODULE.daily_setup_suppression_reason("SHORT", bull), "1D BULLISH BREAKOUT",
        )
        self.assertEqual(
            MODULE.daily_setup_suppression_reason("LONG", bear), "1D BEARISH BREAKDOWN",
        )

    def test_daily_top_turn_blocks_aligned_trend_entry_until_turn_gate_releases(self):
        radar = {
            "daily_swing_cycle": {
                "state": "TREND_ACTIVE", "direction": "BULLISH",
                "daily_bias": "BULLISH", "daily_close": 52000.0,
                "turning_points": {
                    "current_leg": "UP",
                    "active_extreme": {"type": "HIGH", "price": 52500.0},
                    "candidate": {"state": "NO_ACTIVE_TURN"},
                },
            },
            "major_reversal": {
                "SHORT": {
                    "state": "PRECURSOR_WATCH", "level": 52500.0,
                    "distance_pct": 0.9, "score": 60,
                },
            },
        }
        report = {
            "trade_setup": {
                "status": "READY_CONDITIONAL_ENTRY", "direction": "BULLISH",
                "daily_bias": "BULLISH", "daily_alignment_status": "ALIGNED",
                "entry": 52000.0, "stop_loss": 51500.0, "take_profit_1": 53000.0,
            },
            "reversal_setups": {"prediction_radar": radar},
        }
        alerts = MODULE.App._dashboard_daily_alert_snapshot(
            radar["daily_swing_cycle"], radar,
        )
        self.assertIn("top", alerts)
        self.assertEqual(MODULE.daily_setup_suppression_reason("LONG", alerts), "1D TOP PRECURSOR")
        snapshot = MODULE.App._dashboard_entry_trade_snapshot(report)
        self.assertFalse(snapshot["has_entry"])
        self.assertEqual(snapshot["title"], "NO ACTIVE ENTRY")

    def test_engine_history_applies_daily_gate_to_primary_trend_setup(self):
        source = inspect.getsource(MODULE.App._record_engine_trade_signal)
        self.assertIn("primary_side", source)
        self.assertIn("daily_setup_suppression_reason(primary_side, daily_alerts)", source)

    def test_full_report_explains_daily_reversal_risk_and_intraday_pre_alert_scopes(self):
        source = inspect.getsource(ENGINE.format_report)
        self.assertIn("REVERSAL RISK SCOPE: Daily swing/major-liquidity radar", source)
        self.assertIn("INTRADAY PRE-REVERSAL SCOPE: 15M early-warning lane is separate", source)
        self.assertIn("daily_cycle_context_label(daily_swing, assessment)", source)

    def test_full_report_labels_daily_suppressed_trend_entry_audit_only(self):
        source = inspect.getsource(ENGINE.format_report)
        self.assertIn("TREND TRADE DAILY DIRECTION GATE: AUDIT ONLY", source)
        self.assertIn("daily_setup_suppression_reason(trend_side, daily_alerts)", source)

class NoRetestContinuationTests(unittest.TestCase):
    @staticmethod
    def build(**overrides):
        args = {
            "direction": "SHORT",
            "trigger_price": 100.0,
            "live_price": 98.0,
            "latest_candle": {"open": 99.0, "high": 99.5, "low": 97.8, "close": 98.5},
            "atr": 3.0,
            "stop_loss": 105.0,
            "take_profit_1": 88.0,
            "take_profit_2": None,
            "trigger_confirmed": True,
            "retest_confirmed": False,
            "retest_zone_touched": False,
            "follow_through_candle_seen": True,
            "setup_invalidated": False,
            "setup_expired": False,
            "structure_flow_permission": True,
            "daily_permission": True,
            "live_quote_valid": True,
            "target_reached_before_entry": False,
        }
        args.update(overrides)
        return MODULE.BTCAnalysisEngine._build_no_retest_continuation_plan(**args)

    def test_short_continuation_uses_live_entry_and_recalculates_rr(self):
        plan = self.build()
        self.assertEqual(plan["status"], "CONTINUATION_ENTRY_READY")
        self.assertEqual(plan["entry"], 98.0)
        self.assertEqual(plan["stop_loss"], 105.0)
        self.assertEqual(plan["take_profit_1"], 88.0)
        self.assertEqual(plan["risk_reward_1"], 1.43)
        self.assertAlmostEqual(plan["progress_atr"], 0.667, places=3)

    def test_long_continuation_is_symmetric(self):
        plan = self.build(
            direction="LONG", trigger_price=100.0, live_price=102.0,
            latest_candle={"open": 101.0, "high": 102.2, "low": 100.8, "close": 101.5},
            stop_loss=95.0, take_profit_1=112.0,
        )
        self.assertEqual(plan["status"], "CONTINUATION_ENTRY_READY")
        self.assertEqual(plan["entry"], 102.0)
        self.assertEqual(plan["risk_reward_1"], 1.43)

    def test_continuation_requires_a_closed_trigger_and_follow_through(self):
        self.assertEqual(self.build(trigger_confirmed=False)["status"], "WAIT_TRIGGER")
        self.assertEqual(self.build(follow_through_candle_seen=False)["status"], "WAIT_FOLLOW_THROUGH")
        self.assertEqual(
            self.build(latest_candle={"open": 99.0, "high": 100.0, "low": 98.0, "close": 99.5})["status"],
            "WAIT_FOLLOW_THROUGH",
        )

    def test_continuation_does_not_bypass_structure_flow_or_daily_gates(self):
        self.assertEqual(self.build(structure_flow_permission=False)["status"], "WAIT_STRUCTURE_FLOW")
        blocked = self.build(daily_permission=False)
        self.assertEqual(blocked["status"], "BLOCKED_DAILY_PERMISSION")
        self.assertFalse(blocked["daily_entry_permission"])

    def test_continuation_requires_fresh_live_ticker(self):
        self.assertEqual(self.build(live_quote_valid=False)["status"], "WAIT_LIVE_PRICE")

    def test_touching_retest_band_without_valid_rejection_is_not_continuation(self):
        self.assertEqual(self.build(retest_zone_touched=True)["status"], "RETEST_TOUCHED_NO_HOLD")
        self.assertEqual(self.build(retest_confirmed=True)["status"], "RETEST_ROUTE_CONFIRMED")

    def test_expired_trigger_without_retest_is_audited_not_reused(self):
        plan = self.build(setup_expired=True)
        self.assertEqual(plan["status"], "EXPIRED_NO_RETEST")
        self.assertIsNone(plan["entry"])

    def test_tp_already_reached_is_reported_as_missed_continuation(self):
        plan = self.build(target_reached_before_entry=True)
        self.assertEqual(plan["status"], "MISSED_CONTINUATION")
        self.assertIsNone(plan["entry"])

    def test_continuation_rejects_overextension_and_low_live_rr(self):
        overextended = self.build(live_price=96.0)
        self.assertEqual(overextended["status"], "OVEREXTENDED_NO_CHASE")
        low_rr = self.build(take_profit_1=93.0)
        self.assertEqual(low_rr["status"], "NO_VALID_TP_RR")
        self.assertLess(low_rr["risk_reward_1"], 1.20)

    def test_setup_priority_can_select_continuation_as_a_distinct_entry_path(self):
        continuation = self.build()
        item = {
            "signal": "BEARISH_CHOCH_RETEST",
            "lifecycle": "TRIGGERED_WAIT_RETEST",
            "expiry": {"event_age_15m_bars": 1, "bars_remaining": 2, "state": "ACTIVE"},
            "event_age_15m_bars": 1,
            "early": {},
            "confirmed": {},
            "continuation": continuation,
            "entry_readiness": "WAIT_CONDITIONS",
        }
        result = {
            "LONG": {"signal": None, "lifecycle": "WAIT_SETUP"},
            "SHORT": item,
            "pre_alerts": {"LONG": {}, "SHORT": {}},
        }
        MODULE.BTCAnalysisEngine._apply_setup_priority(
            result, 98.0, daily_alerts={}, daily_bias="BEARISH",
        )
        self.assertEqual(item["priority_path"], "CONTINUATION")
        self.assertEqual(item["entry_readiness"], "ENTRY_READY")
        self.assertEqual(item["continuation_entry_readiness"], "ENTRY_READY")

    def test_daily_mixed_bias_suppresses_a_ready_continuation(self):
        continuation = self.build()
        item = {
            "signal": "BEARISH_CHOCH_RETEST",
            "lifecycle": "TRIGGERED_WAIT_RETEST",
            "expiry": {"event_age_15m_bars": 1, "bars_remaining": 2, "state": "ACTIVE"},
            "event_age_15m_bars": 1,
            "early": {},
            "confirmed": {},
            "continuation": continuation,
            "entry_readiness": "WAIT_CONDITIONS",
        }
        result = {
            "LONG": {"signal": None, "lifecycle": "WAIT_SETUP"},
            "SHORT": item,
            "pre_alerts": {"LONG": {}, "SHORT": {}},
        }
        MODULE.BTCAnalysisEngine._apply_setup_priority(
            result, 98.0, daily_alerts={}, daily_bias="MIXED",
        )
        self.assertEqual(item["continuation"]["status"], "BLOCKED_DAILY_PERMISSION")
        self.assertFalse(item["continuation"]["daily_entry_permission"])
        self.assertIsNone(item.get("priority_path"))


class GitHubReportUploadTests(unittest.TestCase):
    class Response:
        def __init__(self, payload):
            self.payload = json.dumps(payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return self.payload

    def test_upload_updates_existing_report_with_summary_and_engine_text(self):
        requests = []
        responses = [
            self.Response({"sha": "existing-blob-sha"}),
            self.Response({
                "commit": {"sha": "new-commit-sha"},
                "content": {"sha": "new-blob-sha"},
            }),
        ]

        def fake_open(request, timeout):
            requests.append(request)
            self.assertEqual(timeout, 30)
            return responses.pop(0)

        full_report = MODULE.compose_full_report_text(
            "BTC DECISION SUMMARY\\nBTC $47000",
            "BTC ANALYSIS ENGINE\\nMetrics + structure",
        )
        result = MODULE.upload_report_to_github(
            "test-token", full_report, opener=fake_open,
        )
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0].get_method(), "GET")
        self.assertIn("/contents/report?ref=main", requests[0].full_url)
        self.assertEqual(requests[1].get_method(), "PUT")
        self.assertEqual(requests[1].get_header("Authorization"), "Bearer test-token")
        body = json.loads(requests[1].data.decode("utf-8"))
        self.assertEqual(body["sha"], "existing-blob-sha")
        self.assertEqual(body["branch"], "main")
        self.assertEqual(base64.b64decode(body["content"]).decode("utf-8"), full_report)
        self.assertEqual(result["commit_sha"], "new-commit-sha")
        self.assertEqual(result["content_sha"], "new-blob-sha")
        self.assertFalse(result["created"])
        self.assertTrue(result["url"].endswith("/blob/main/report"))

    def test_upload_creates_report_when_file_does_not_exist(self):
        requests = []

        def fake_open(request, timeout):
            requests.append(request)
            if request.get_method() == "GET":
                raise HTTPError(
                    request.full_url, 404, "Not Found", {},
                    io.BytesIO(b'{"message":"Not Found"}'),
                )
            return self.Response({"commit": {"sha": "created-commit"}})

        result = MODULE.upload_report_to_github(
            "test-token", "Summary\\n\\nEngine", opener=fake_open,
        )
        body = json.loads(requests[1].data.decode("utf-8"))
        self.assertNotIn("sha", body)
        self.assertTrue(result["created"])
        self.assertEqual(result["commit_sha"], "created-commit")

    def test_upload_rejects_missing_token_or_empty_report(self):
        with self.assertRaises(ValueError):
            MODULE.upload_report_to_github("", "Full report")
        with self.assertRaises(ValueError):
            MODULE.upload_report_to_github("test-token", "  ")

    def test_ui_exposes_upload_action_and_uses_complete_report_composition(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertIn('text="UPLOAD REPORT"', source)
        self.assertIn('text="UPLOAD TO GITHUB"', source)
        self.assertIn("compose_full_report_text(summary_text, engine_text)", source)
        self.assertIn("self._github_token = load_github_token()", source)
        self.assertIn("self._github_token = token", source)
        self.assertIn("save_github_token_to_file(token)", source)
        self.assertIn("github_token.dpapi", source)
        upload_start = source.index("def upload_analysis_report_to_github")
        upload_end = source.index("def _github_upload_worker", upload_start)
        upload_method = source[upload_start:upload_end]
        self.assertNotIn(r"\\n", upload_method)
        self.assertIn("daily_entry_permission", source)
        self.assertIn("daily_reversal_entry_gate_reason", source)
        self.assertIn("BLOCKED BY ", source)
        self.assertIn("DAILY GATE BLOCKED · ", source)
        self.assertIn("_build_no_retest_continuation_plan", source)
        self.assertIn("CONTINUATION_ENTRY_READY", source)
        self.assertIn('text="TỰ UPLOAD SAU ANALYZE"', source)
        self.assertIn("auto_upload_report_var.get()", source)
        self.assertIn("_save_auto_upload_report_setting", source)
        self.assertIn("auto_upload_report=enabled", source)
        self.assertIn("upload_analysis_report_to_github(automatic=True)", source)
        self.assertIn("args=(token, payload, bool(automatic))", source)
        self.assertIn("continuation_tp1, continuation_tp2, continuation_target_source = targets_for(", source)
        self.assertIn("continuation_target_audit = audit_target_before_entry(", source)
        self.assertIn("target_reached_before_entry=bool(confirmed_target_missed or continuation_target_missed)", source)


    def test_github_token_is_persisted_in_separate_dpapi_file_not_plaintext_config(self):
        source = SOURCE.read_text(encoding="utf-8")
        ignore = SOURCE.with_name(".gitignore").read_text(encoding="utf-8")
        self.assertIn('GITHUB_TOKEN_FILE = ROOT_DIR / "github_token.dpapi"', source)
        self.assertIn("CryptProtectData", source)
        self.assertIn("CryptUnprotectData", source)
        self.assertIn("load_github_token_from_file()", source)
        self.assertIn("save_github_token_to_file(token)", source)
        self.assertIn("/github_token.dpapi", ignore)
        self.assertIn(".github_token_test_*.dpapi", ignore)
        self.assertNotIn('"github_token":', source)

    def test_dpapi_token_file_round_trip_uses_an_isolated_temporary_file(self):
        if MODULE.os.name != "nt":
            self.skipTest("Windows DPAPI is only available on Windows.")
        path = SOURCE.with_name(".github_token_test_" + uuid.uuid4().hex + ".dpapi")
        token = "COINGLASS_LEGEND_TEST_TOKEN_NOT_VALID"
        try:
            self.assertTrue(MODULE.save_github_token_to_file(token, path=path))
            self.assertTrue(path.is_file())
            self.assertNotIn(token.encode("utf-8"), path.read_bytes())
            self.assertEqual(MODULE.load_github_token_from_file(path=path), token)
        finally:
            MODULE.delete_github_token_file(path=path)
        self.assertFalse(path.exists())

    def test_windows_credential_manager_round_trip_uses_an_isolated_temporary_target(self):
        if MODULE.os.name != "nt":
            self.skipTest("Windows Credential Manager is only available on Windows.")
        target = MODULE.GITHUB_TOKEN_CREDENTIAL_TARGET + "/SELF_TEST_" + uuid.uuid4().hex
        token = "COINGLASS_LEGEND_TEST_TOKEN_NOT_VALID"
        try:
            self.assertTrue(MODULE.save_github_token_to_credential_manager(token, target=target))
            self.assertEqual(MODULE.load_github_token_from_credential_manager(target=target), token)
        finally:
            MODULE.delete_github_token_from_credential_manager(target=target)
        self.assertIsNone(MODULE.load_github_token_from_credential_manager(target=target))

    def test_credential_manager_helpers_fail_closed_off_windows(self):
        if MODULE.os.name == "nt":
            self.skipTest("This regression check targets the non-Windows CI runner.")
        self.assertIsNone(MODULE.load_github_token_from_credential_manager())
        with self.assertRaises(OSError):
            MODULE.save_github_token_to_credential_manager("test-token")
        with self.assertRaises(OSError):
            MODULE.delete_github_token_from_credential_manager()


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(DirectionalFlowScoreTests)
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(PreReversalEvidenceScoringTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(FlowConfirmationLabelTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ReversalFlowClassificationTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DailyPrecursorLabelTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(PreReversalIntegrationTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(NoOhlcPreAlertScoringTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(RawMetricAuditTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(LifecycleInvalidationTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(TriggerAndAlertTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(PredictionRadarTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(OHLCProviderDailyTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(BreakoutLifecycleTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DailyStructureBiasTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DailySwingCycleTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(TrendReversalAssessmentTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DailyLiquidityTurnRadarTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DailySwingTurnMapTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(FullReportCopyTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(RadarTriggerGateTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DailyTrendEntryGateTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(NoRetestContinuationTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DashboardSnapshotTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(MetricFreshnessByTimeframeTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(DailyReversalEntryGateTests))
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(GitHubReportUploadTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
