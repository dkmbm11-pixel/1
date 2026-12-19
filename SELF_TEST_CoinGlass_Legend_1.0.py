# -*- coding: utf-8 -*-
"""Regression tests for CoinGlass Legend 1.0 reversal-state safety rules.

Run on the user's Windows environment:
    python SELF_TEST_CoinGlass_Legend_1.0.py
No browser, OCR, network, or exchange connection is required.
"""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

SOURCE = Path(__file__).with_name("CoinGlass_Legend_1.0.py")
if not SOURCE.is_file():
    raise SystemExit(f"Missing source file: {SOURCE.name}")

SPEC = importlib.util.spec_from_file_location("coinglass_legend_1_0_under_test", SOURCE)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(MODULE)
ENGINE = MODULE.BTCAnalysisEngine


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


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(LifecycleInvalidationTests)
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(TriggerAndAlertTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
