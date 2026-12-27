"""Focused regression tests for the standalone Binance 1.0 application."""
import json
import csv
import io
import asyncio
import importlib.util
import math
import sqlite3
import tempfile
import sys
import time
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch

from binance_replay import HistoricalReplayProvider, HistoricalReplayEngine
import binance_decision_engine as V2_CORE
from binance_decision_engine import DecisionEngineV2
import binance_market_database as MARKET_DB
import binance_market_collector as MARKET_COLLECTOR
import binance_vision_archive as VISION_ARCHIVE
import render_replay_efd21_profile as REPLAY_RENDERER

SOURCE = Path(__file__).with_name("binance 1.0.py")
SPEC = importlib.util.spec_from_file_location("binance_1_0_app", SOURCE)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Could not load Binance 1.0 source.")
APP = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = APP
SPEC.loader.exec_module(APP)



class ReportUploadLocalDatabaseTests(unittest.TestCase):
    def test_report_upload_syncs_all_local_monthly_database_partitions(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            path = manager.db_path("2026-12")
            path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(path)
            connection.execute("CREATE TABLE sample(value TEXT)")
            connection.commit()
            connection.close()
            with patch.object(APP, "upload_report_to_github", return_value={
                "commit_sha": "report-commit", "created": False,
                "url": "https://github.com/dkmbm11-pixel/1/blob/main/binance_report",
            }) as upload_report, patch.object(APP, "sync_monthly_databases", return_value={
                "status": "SYNCED", "partitions": [{"month": "2026-12", "status": "SYNCED"}],
                "pending_months": [],
            }) as upload_database:
                result = APP.upload_report_and_market_database_to_github(
                    temp, "test-token", "FULL REPORT",
                )
            self.assertEqual(result["status"], "SYNCED")
            self.assertEqual(result["report"]["status"], "UPLOADED")
            self.assertEqual(result["database"]["status"], "SYNCED")
            self.assertEqual(result["database"]["months_requested"], ["2026-12"])
            upload_report.assert_called_once_with(
                "test-token", "FULL REPORT", repository=APP.GITHUB_REPORT_REPOSITORY,
            )
            upload_database.assert_called_once_with(
                temp, "test-token", repository=MARKET_DB.DATABASE_REPOSITORY,
                months=["2026-12"],
            )
            self.assertEqual(manager.pending_months(), ["2026-12"])

    def test_failed_report_upload_does_not_attempt_database_sync(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(
                APP, "upload_report_to_github", side_effect=RuntimeError("report rejected"),
            ), patch.object(APP, "sync_monthly_databases") as upload_database:
                result = APP.upload_report_and_market_database_to_github(
                    temp, "test-token", "FULL REPORT",
                )
            self.assertEqual(result["status"], "FAILED")
            self.assertEqual(result["report"]["status"], "FAILED")
            self.assertEqual(result["database"]["status"], "NOT_ATTEMPTED")
            upload_database.assert_not_called()

    def test_database_only_sync_does_not_require_a_successful_report(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            path = manager.db_path("2026-12")
            path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(path)
            connection.execute("CREATE TABLE sample(value TEXT)")
            connection.commit()
            connection.close()
            with patch.object(APP, "sync_monthly_databases", return_value={
                "status": "SYNCED",
                "partitions": [{"month": "2026-12", "status": "SYNCED"}],
                "pending_months": [],
            }) as upload_database:
                result = APP.sync_market_database_to_github(temp, "test-token")
            self.assertEqual(result["status"], "SYNCED")
            self.assertEqual(result["months_requested"], ["2026-12"])
            upload_database.assert_called_once_with(
                temp, "test-token", repository=MARKET_DB.DATABASE_REPOSITORY,
                months=["2026-12"],
            )

    def test_database_only_sync_reports_empty_local_store_without_remote_call(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(APP, "sync_monthly_databases") as upload_database:
                result = APP.sync_market_database_to_github(temp, "test-token")
            self.assertEqual(result["status"], "NO_LOCAL_DATABASE")
            upload_database.assert_not_called()

    def test_app_exposes_local_collector_sync_control_and_guards(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertIn('text="SYNC DATA", command=self.sync_market_data_from_tool', source)
        self.assertIn("def sync_market_data_from_tool(self):", source)
        self.assertIn("def _local_market_collector_sync_worker(", source)
        self.assertIn("save_github_token_to_file(token)", source)
        self.assertIn('"--bootstrap-days-1m", "7"', source)
        self.assertIn('"--bootstrap-days-ohlc", "30"', source)
        self.assertIn('kind == "local_collector_sync_done"', source)
        self.assertIn('kind == "local_collector_sync_error"', source)
        self.assertIn("Hãy đợi Collector hoàn tất trước khi ANALYZE", source)
        self.assertIn("Hãy chạy Replay sau khi Collector hoàn tất", source)

    def test_app_exposes_report_and_database_upload_plus_replay_restore(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertIn('text="UPLOAD REPORT + DB"', source)
        self.assertIn('text="UPLOAD DB"', source)
        self.assertIn("def upload_market_database_to_github(self):", source)
        self.assertIn("sync_market_database_to_github(ROOT_DIR, token, months=months)", source)
        self.assertIn('kind == "github_database_upload_done"', source)
        self.assertIn('kind == "github_database_upload_error"', source)
        self.assertIn('self.upload_analysis_report_to_github(automatic=True)', source)
        self.assertIn('upload_report_and_market_database_to_github(', source)
        self.assertIn("restore_database_range(", source)
        self.assertIn("DATABASE_REPOSITORY", source)
        self.assertNotIn('"LOCAL_ONLY_NO_REMOTE_RESTORE"', source)


class DecisionEngineInputIntegrityTests(unittest.TestCase):
    def test_bars_reject_impossible_ohlc_geometry(self):
        valid = {"open": 100, "high": 105, "low": 98, "close": 103, "volume": 10}
        impossible_high = {**valid, "high": 102}
        impossible_low = {**valid, "low": 101}
        non_positive_low = {**valid, "low": 0}
        rows = V2_CORE._bars([valid, impossible_high, impossible_low, non_positive_low])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["close"], 103.0)

    def test_bars_reject_negative_volume_and_non_finite_prices(self):
        valid = {"open": 100, "high": 105, "low": 98, "close": 103, "volume": 10}
        negative_volume = {**valid, "volume": -1}
        infinite_price = {**valid, "close": float("inf")}
        self.assertEqual(V2_CORE._bars([negative_volume, infinite_price, valid]), [
            {"open": 100.0, "high": 105.0, "low": 98.0, "close": 103.0,
             "volume": 10.0, "close_time_ms": None}
        ])

    def test_bars_reject_invalid_or_future_timestamps(self):
        valid = {"open": 100, "high": 105, "low": 98, "close": 103, "volume": 10,
                 "close_time_ms": 1000}
        malformed = {**valid, "close_time_ms": "not-a-time"}
        future = {**valid, "close_time_ms": 1001}
        self.assertEqual(V2_CORE._bars([malformed, future, valid], as_of_ms=1000)[0]["close_time_ms"], 1000)

    def test_bars_preserve_valid_wick_and_flat_candles(self):
        wick = {"open": 100, "high": 110, "low": 95, "close": 100, "volume": 0}
        flat = {"open": 100, "high": 100, "low": 100, "close": 100, "volume": 0}
        self.assertEqual(len(V2_CORE._bars([wick, flat])), 2)


class UpdaterIntegrityTests(unittest.TestCase):
    def test_updater_has_no_hash_pins_and_validates_downloaded_and_installed_sources(self):
        bootstrap = Path(__file__).with_name("UPDATE_Binance_1.0.bat").read_text(
            encoding="utf-8-sig"
        )
        updater = Path(__file__).with_name("UPDATE_Binance_1.0.ps1").read_text(
            encoding="utf-8-sig"
        )
        # The BAT is now a small bootstrap; source download, file-marker
        # validation, transactional install and rollback live in the PS1.
        self.assertIn("UPDATE_Binance_1.0.ps1", bootstrap)
        self.assertIn("BINANCE_1_0_UPDATER_SCRIPT_V1", bootstrap)
        self.assertNotIn("Get-FileHash", updater)
        self.assertNotIn("SHA-256", updater)
        self.assertNotIn("Expected=", updater)
        self.assertIn("Invoke-WebRequest", updater)
        self.assertIn(
            "File='binance_decision_engine.py';Markers=@('ENGINE_ID','class DecisionEngineV2','ENGINE_VERSION = ','2.0.5','TOP_BOTTOM_RECOGNITION_SHADOW_1.0','_top_bottom_recognition_shadow')",
            updater,
        )
        self.assertIn(
            "File='binance_market_database.py';Markers=@('class MonthlyMarketDatabase','def record_analysis_snapshot','def read_key_liquidation_snapshots','def inspect_database_inventory','def restore_database_range','def sync_monthly_databases')",
            updater,
        )
        self.assertIn(
            "File='binance_market_collector.py';Markers=@('def load_github_token_from_dpapi_file','def _collect_top_trader','collector_source')",
            updater,
        )
        self.assertIn(
            "File='RUN_LOCAL_COLLECTOR_Binance_1.0.bat';Markers=@('binance_market_collector.py','This runs Binance API collection from this Windows network.','--bootstrap-days-1m 7 --bootstrap-days-ohlc 30')",
            updater,
        )
        # The window title is cosmetic and must not block an update.
        self.assertNotIn("File='RUN_LOCAL_COLLECTOR_Binance_1.0.bat';Markers=@('Binance 1.0 - Local Market Collector'", updater)
        main_source = SOURCE.read_text(encoding="utf-8")
        self.assertIn("except (ModuleNotFoundError, ImportError) as import_error:", main_source)
        self.assertIn("missing_new_database_api", main_source)
        self.assertIn("importlib.reload(database_module)", main_source)
        self.assertIn("def inspect_database_inventory", MARKET_DB.__file__ and Path(MARKET_DB.__file__).read_text(encoding="utf-8"))

        self.assertIn(
            "File='binance 1.0.py';Markers=@('APP_VERSION =','from binance_decision_engine import','class App:','def main():','def _summarize_top_bottom_recognition_shadow','data-event-category=','TOP_BOTTOM','TOP/BOTTOM SHADOW')",
            updater,
        )
        self.assertIn("Get-CimInstance -ClassName Win32_Process", updater)
        self.assertIn("$_.Name -in @('python.exe','pythonw.exe','py.exe')", updater)
        self.assertNotIn('-Filter "Name=', updater)
        self.assertIn("Close every Binance 1.0 window", updater)
        self.assertIn("$source=[System.IO.File]::ReadAllText($x.Temp)", updater)
        self.assertIn("$installed=[System.IO.File]::ReadAllText($x.Target)", updater)
        self.assertIn("pre_update.bak", updater)
        self.assertIn("UPDATE COMPLETED SUCCESSFULLY", updater)
        collector_launcher = Path(__file__).with_name("RUN_LOCAL_COLLECTOR_Binance_1.0.bat").read_text(
            encoding="utf-8-sig"
        )
        self.assertIn("title Binance 1.0 - Local Market Collector", collector_launcher)
        self.assertIn("binance_market_collector.py\" --bootstrap-days-1m 7 --bootstrap-days-ohlc 30", collector_launcher)
        self.assertNotIn("binance_market_collector.py\" --local", collector_launcher)

    def test_v2_tp1_quality_summary_reports_watch_only_fallback_and_verified_target(self):
        fallback_summary = APP.summarize_v2_tp1_quality({
            "state": "WAIT_NO_VALID_ENTRY",
            "candidate_audit": [
                {"reason": "TARGET_NOT_MARKET_VALIDATED"},
                {"reason": "TARGET_NOT_MARKET_VALIDATED"},
                {"reason": "PLAN_NOT_STRUCTURALLY_READY"},
            ],
            "selected": None,
        })
        self.assertIn("2 fallback-only candidate(s) blocked from Entry", fallback_summary)
        self.assertIn("WATCH_ONLY", fallback_summary)
        self.assertIn("minimum effective RR=1.50R", fallback_summary)

        selected_summary = APP.summarize_v2_tp1_quality({
            "state": "STRUCTURAL_CANDIDATE_REPLAY_ONLY",
            "candidate_audit": [],
            "selected": {
                "plan": {
                    "target_source": "STRUCTURE_OR_LIQUIDITY",
                    "target_quality_state": "VERIFIED_MARKET_TARGET",
                },
            },
        })
        self.assertIn("source=STRUCTURE_OR_LIQUIDITY", selected_summary)
        self.assertIn("quality=VERIFIED_MARKET_TARGET", selected_summary)


class DecisionEngineV2Tests(unittest.TestCase):
    @staticmethod
    def _trend_candles(count, interval_ms, *, down=False, start_ms=1_700_000_000_000):
        rows = []
        for index in range(count):
            drift = -0.035 * index if down else 0.0
            center = 100.0 + drift + 1.4 * math.sin(index * math.pi / 4.0)
            open_price = center - 0.12
            close_price = center + 0.08
            rows.append({
                "open": open_price,
                "high": max(open_price, close_price) + 0.30,
                "low": min(open_price, close_price) - 0.30,
                "close": close_price,
                "volume": 100.0,
                "close_time_ms": start_ms + (index + 1) * interval_ms - 1,
            })
        return rows

    @classmethod
    def _top_bottom_short_fixture(cls):
        interval_15m = 15 * 60 * 1000
        base = (1_700_000_000_000 // interval_15m) * interval_15m
        candles15 = cls._trend_candles(30, interval_15m, start_ms=base)
        pivot_highs, _ = V2_CORE._pivots(candles15)
        if not pivot_highs:
            raise AssertionError("Synthetic top fixture must contain a confirmed 15M swing high.")
        reference = float(pivot_highs[-1]["price"])
        event_open = base + 30 * interval_15m
        event = {
            "open_time_ms": event_open,
            "close_time_ms": event_open + interval_15m - 1,
            "open": reference + 0.10,
            "high": reference + 3.00,
            "low": reference - 1.00,
            "close": reference - 0.30,
            "volume": 200.0,
        }
        candles15.append(event)
        event_close = int(event["close_time_ms"])

        minute_bars = []
        first_open = event_close + 1
        for index in range(15):
            open_ms = first_open + index * 60_000
            if index == 0:
                o, h, lo, cl = reference + 0.40, reference + 0.70, reference, reference + 0.30
            elif index == 1:
                # Closed 1M close breaks below the previous minute low.
                o, h, lo, cl = reference + 0.25, reference + 0.40, reference - 0.80, reference - 0.50
            else:
                o, h, lo, cl = reference - 0.50, reference - 0.10, reference - 1.00, reference - 0.60
            minute_bars.append({
                "open_time_ms": open_ms,
                "close_time_ms": open_ms + 59_999,
                "open": o, "high": h, "low": lo, "close": cl,
                "volume": 10.0,
            })
        acceptance_open = event_close + 1
        acceptance = {
            "open_time_ms": acceptance_open,
            "close_time_ms": acceptance_open + interval_15m - 1,
            "open": reference - 0.50,
            "high": reference - 0.10,
            "low": reference - 1.50,
            "close": reference - 1.20,
            "volume": 300.0,
        }
        return candles15, minute_bars, acceptance, event_close, reference

    @classmethod
    def _reversal_snapshot(cls, *, live_quote_valid):
        interval = 15 * 60 * 1000
        c15 = cls._trend_candles(70, interval)
        pivot_lows = V2_CORE._pivots(c15[:68])[1]
        if not pivot_lows:
            raise AssertionError("Synthetic reversal fixture must contain a confirmed swing low.")
        reference = pivot_lows[-1]["price"]
        c15[68] = {
            "open": reference - 0.30,
            "high": reference + 0.60,
            "low": reference - 0.80,
            "close": reference + 0.25,
            "volume": 150.0,
            "close_time_ms": 1_700_000_000_000 + 69 * interval - 1,
        }
        c15[69] = {
            "open": reference + 0.30,
            "high": reference + 1.10,
            "low": reference + 0.10,
            "close": reference + 0.90,
            "volume": 180.0,
            "close_time_ms": 1_700_000_000_000 + 70 * interval - 1,
        }
        c1h = cls._trend_candles(60, 60 * 60 * 1000, down=True)
        c4h = cls._trend_candles(60, 4 * 60 * 60 * 1000, down=True)
        c1d = cls._trend_candles(40, 24 * 60 * 60 * 1000, down=True)
        flow = {
            "spot": {
                "spot_cvd_15m": "BULLISH",
                "spot_cvd_1h": "BULLISH",
                "spot_cvd_4h": "BULLISH",
            },
            "futures": {
                "futures_cvd_15m": "BULLISH",
                "futures_cvd_1h": "BULLISH",
            },
        }
        return {
            "as_of_ms": c15[-1]["close_time_ms"],
            "price": c15[-1]["close"],
            "live_quote_valid": live_quote_valid,
            "candles": {"15m": c15, "1h": c1h, "4h": c4h, "1d": c1d},
            "flow": flow,
            "metrics": [],
            "liquidation": {
                "long_zones": [{"nearest_edge_price": 75.0}],
                "short_zones": [{"nearest_edge_price": 125.0}],
            },
        }

    @staticmethod
    def _major_wave_candidate_context(*, side="LONG", parent_matches=True, confirmed_at_ms=1_700_000_000_000):
        major_id = "4H:LOW:1699990000000" if side == "LONG" else "4H:HIGH:1699990000000"
        candidate = {
            "swing_id": "4H:LOW:1700000000000" if side == "LONG" else "4H:HIGH:1700000000000",
            "type": "LOW" if side == "LONG" else "HIGH",
            "layer": "INTERMEDIATE",
            "role": "PULLBACK_LOW" if side == "LONG" else "PULLBACK_HIGH",
            "price": 90.0 if side == "LONG" else 110.0,
            "pivot_time_ms": 1_699_999_000_000,
            "confirmed_at_ms": confirmed_at_ms,
            "parent_major_swing_id": major_id if parent_matches else "4H:HIGH:OTHER",
            "intermediate_entry_candidate_eligible": True,
            "intermediate_entry_candidate_side": side,
            "intermediate_entry_candidate_reason": (
                "PULLBACK_LOW_WITHIN_ACTIVE_BULLISH_MAJOR_LEG"
                if side == "LONG" else "PULLBACK_HIGH_WITHIN_ACTIVE_BEARISH_MAJOR_LEG"
            ),
        }
        return {
            "status": "READY",
            "active_major_swing_id": major_id,
            "active_major_type": "LOW" if side == "LONG" else "HIGH",
            "active_major_direction": "BULLISH" if side == "LONG" else "BEARISH",
            "active_major_leg_direction": "BULLISH" if side == "LONG" else "BEARISH",
            "latest_intermediate_entry_candidate": candidate,
        }

    def test_entry_context_shadow_profile_is_side_relative_and_non_authoritative(self):
        structures = {
            "15m": {"state": "BULLISH_HH_HL"},
            "1h": {"state": "BULLISH_CHOCH"},
            "4h": {"state": "BEARISH_LH_LL"},
        }
        aligned_flow = {
            "spot_cvd_15m": "BULLISH",
            "spot_cvd_1h": "BULLISH",
            "futures_cvd_15m": "BULLISH",
            "futures_cvd_1h": "BULLISH",
        }
        long_profile = V2_CORE._entry_context_shadow_profile(
            "LONG", "REVERSAL_EARLY", structures, aligned_flow, "MIXED_OR_UNAVAILABLE",
        )
        self.assertEqual(long_profile["profile_state"], "FLOW_AND_1H_SUPPORT")
        self.assertEqual(long_profile["flow_known_count"], 4)
        self.assertEqual(long_profile["flow_support_count"], 4)
        self.assertEqual(long_profile["structure_side_alignment"], {
            "15m": "ALIGNED", "1h": "ALIGNED", "4h": "OPPOSED",
        })
        self.assertTrue(long_profile["diagnostic_only"])
        self.assertFalse(long_profile["affects_candidate_eligibility"])
        self.assertFalse(long_profile["affects_candidate_priority"])
        self.assertFalse(long_profile["affects_entry_authority"])

        short_profile = V2_CORE._entry_context_shadow_profile(
            "SHORT", "REVERSAL_EARLY", structures, aligned_flow, "MIXED_OR_UNAVAILABLE",
        )
        self.assertEqual(short_profile["profile_state"], "NEITHER_SUPPORT")
        self.assertEqual(short_profile["flow_state"], "CONFLICT")
        self.assertEqual(short_profile["structure_side_alignment"]["1h"], "OPPOSED")

        flow_only_profile = V2_CORE._entry_context_shadow_profile(
            "LONG",
            "BREAKOUT_EARLY",
            {"1h": {"state": "RANGE_OR_MIXED"}},
            {"spot_cvd_15m": "BULLISH"},
            "MIXED_OR_UNAVAILABLE",
        )
        self.assertEqual(flow_only_profile["profile_state"], "FLOW_ONLY_SUPPORT")
        self.assertEqual(flow_only_profile["flow_known_count"], 1)

        unknown_profile = V2_CORE._entry_context_shadow_profile(
            "LONG", "TREND", {}, {}, "MIXED_OR_UNAVAILABLE",
        )
        self.assertEqual(unknown_profile["profile_state"], "INSUFFICIENT_CONTEXT")
        self.assertEqual(unknown_profile["status"], "INSUFFICIENT_CONTEXT")

    def test_major_wave_context_accepts_only_active_confirmed_counter_leg_intermediate(self):
        as_of = 1_700_100_000_000
        valid = V2_CORE._validated_major_wave_context(
            self._major_wave_candidate_context(), as_of,
        )
        self.assertEqual(valid["status"], "ACTIVE_PULLBACK_CONTEXT")
        self.assertEqual(valid["entry_side"], "LONG")
        self.assertEqual(valid["entry_authority"], "NONE_CONTEXT_ONLY")

        wrong_parent = V2_CORE._validated_major_wave_context(
            self._major_wave_candidate_context(parent_matches=False), as_of,
        )
        self.assertEqual(wrong_parent["status"], "NO_ACTIVE_PULLBACK_CANDIDATE")

        future_confirmed = V2_CORE._validated_major_wave_context(
            self._major_wave_candidate_context(confirmed_at_ms=as_of + 1), as_of,
        )
        self.assertEqual(future_confirmed["status"], "PULLBACK_CANDIDATE_NOT_CONFIRMED_AS_OF")

    def test_major_wave_reference_only_widens_trend_stop_after_all_existing_gates(self):
        interval = 15 * 60 * 1000
        candles15 = self._trend_candles(40, interval)
        previous = candles15[-2]
        latest = candles15[-1]
        latest["low"] = 90.1
        latest["close"] = 90.8
        latest["open"] = 90.4
        latest["high"] = 91.2
        price = latest["close"]
        structures = {
            "15m": {"atr": 0.8, "state": "BULLISH_CHOCH"},
            "1h": {"state": "BULLISH_HH_HL"},
            "4h": {"atr": 2.0, "state": "BULLISH_HH_HL"},
        }
        flow = {
            "spot_cvd_15m": "BULLISH", "spot_cvd_1h": "BULLISH",
            "spot_cvd_4h": "BULLISH",
            "futures_cvd_15m": "BULLISH", "futures_cvd_1h": "BULLISH",
        }
        liquidation = {"short_zones": [{"nearest_edge_price": 130.0}]}
        baseline = V2_CORE._trend_analysis(
            structures, candles15, flow, liquidation, price, True, "BULLISH",
        )
        context = V2_CORE._validated_major_wave_context(
            self._major_wave_candidate_context(), latest["close_time_ms"],
        )
        with_major_pullback = V2_CORE._trend_analysis(
            structures, candles15, flow, liquidation, price, True, "BULLISH", context,
        )
        self.assertIsNotNone(baseline.get("plan"))
        self.assertIsNotNone(with_major_pullback.get("plan"))
        self.assertTrue(with_major_pullback["major_wave_context_applied"])
        self.assertEqual(
            with_major_pullback["major_wave_context_status"],
            "APPLIED_TO_TREND_STOP_REFERENCE",
        )
        self.assertLess(
            with_major_pullback["plan"]["stop_loss"],
            baseline["plan"]["stop_loss"],
        )
        self.assertEqual(
            with_major_pullback["plan"]["major_wave_stop_reference_timeframe"], "4h",
        )
        self.assertEqual(
            with_major_pullback["plan"]["major_wave_entry_context"]["entry_authority"],
            "NONE_CONTEXT_ONLY",
        )

    def test_major_wave_context_waits_for_4h_intermediate_retest_before_trend_entry(self):
        interval = 15 * 60 * 1000
        candles15 = self._trend_candles(40, interval)
        previous = candles15[-2]
        latest = candles15[-1]
        latest["low"] = previous["low"] - 0.10
        latest["close"] = previous["close"] + 0.10
        latest["open"] = latest["close"] - 0.05
        latest["high"] = latest["close"] + 0.30
        price = latest["close"]
        structures = {
            "15m": {"atr": 0.8, "state": "BULLISH_CHOCH"},
            "1h": {"state": "BULLISH_HH_HL"},
            "4h": {"atr": 2.0, "state": "BULLISH_HH_HL"},
        }
        flow = {
            "spot_cvd_15m": "BULLISH", "spot_cvd_1h": "BULLISH",
            "spot_cvd_4h": "BULLISH",
            "futures_cvd_15m": "BULLISH", "futures_cvd_1h": "BULLISH",
        }
        context = V2_CORE._validated_major_wave_context(
            self._major_wave_candidate_context(), latest["close_time_ms"],
        )
        result = V2_CORE._trend_analysis(
            structures, candles15, flow,
            {"short_zones": [{"nearest_edge_price": 130.0}]},
            price, True, "BULLISH", context,
        )
        self.assertEqual(result["state"], "WAIT_INTERMEDIATE_PULLBACK_RETEST")
        self.assertEqual(
            result["major_wave_context_status"], "WAIT_INTERMEDIATE_PULLBACK_RETEST",
        )
        self.assertFalse(result["major_wave_context_applied"])
        self.assertIsNone(result.get("plan"))
        self.assertFalse(result["major_wave_pullback_zone"]["retest_confirmed"])

    def test_major_wave_context_cannot_create_entry_or_change_daily_bias(self):
        context = self._major_wave_candidate_context()
        as_of = 1_700_100_000_000
        baseline = DecisionEngineV2.analyze({
            "as_of_ms": as_of, "price": 100.0, "candles": {},
        })
        with_context = DecisionEngineV2.analyze({
            "as_of_ms": as_of, "price": 100.0, "candles": {},
            "major_wave_context": context,
        })
        self.assertEqual(
            with_context["market_location"]["daily_bias"],
            baseline["market_location"]["daily_bias"],
        )
        self.assertEqual(with_context["entry_decision"]["candidate_count"], 0)
        self.assertTrue(with_context["audit"]["major_wave_context_cannot_create_entry"])
        self.assertTrue(with_context["audit"]["major_wave_context_cannot_change_market_bias"])

    def test_major_wave_report_lines_explain_context_and_stop_authority(self):
        context = {
            "status": "ACTIVE_PULLBACK_CONTEXT",
            "active_major_swing_id": "4H:LOW:1000",
            "major_leg_direction": "BULLISH",
            "intermediate_swing_id": "4H:LOW:2000",
            "intermediate_role": "PULLBACK_LOW",
            "entry_side": "LONG",
            "pivot_price": 90.0,
        }
        trend = {
            "major_wave_context": context,
            "major_wave_context_status": "APPLIED_TO_TREND_STOP_REFERENCE",
            "major_wave_context_applied": True,
            "plan": {
                "major_wave_stop_reference_price": 90.0,
                "major_wave_stop_price_with_buffer": 89.8,
                "stop_loss": 89.8,
            },
        }
        lines = APP.BTCAnalysisEngine._major_wave_report_lines(context, trend)
        rendered = "\\n".join(lines)
        self.assertIn("Intermediate 4H:LOW:2000 PULLBACK_LOW @ 90.00", rendered)
        self.assertIn("CONTEXT ONLY", rendered)
        self.assertIn("4H pivot 90.0", rendered)
        self.assertIn("V2 proposed SL 89.8", rendered)
        self.assertIn("Entry authority remains V2", rendered)

        inactive = APP.BTCAnalysisEngine._major_wave_report_lines(
            {"status": "NO_ACTIVE_PULLBACK_CANDIDATE"},
            {"major_wave_context_status": "NO_ACTIVE_PULLBACK_CANDIDATE"},
        )
        self.assertIn("no active Intermediate pullback reference", inactive[0])
        self.assertIn("does not create Entry or change Market Bias", inactive[1])

    def test_v2_engine_has_independent_identity_and_single_authority(self):
        result = DecisionEngineV2.analyze({"candles": {}, "price": 100.0})
        self.assertEqual(result["engine_id"], "BINANCE_DECISION_ENGINE_V2")
        self.assertEqual(result["engine_version"], "2.0.5")
        self.assertTrue(result["audit"]["closed_ohlc_only"])
        self.assertTrue(result["audit"]["daily_is_context_not_reversal_veto"])
        self.assertIn("FALLBACK_WATCH_ONLY", result["audit"]["tp1_target_policy"])

    def test_v2_filters_every_future_candle_at_replay_timestamp(self):
        interval = 15 * 60 * 1000
        bars = self._trend_candles(45, interval)
        as_of = bars[-2]["close_time_ms"]
        expected_close = bars[-2]["close"]
        result = DecisionEngineV2.analyze({
            "as_of_ms": as_of,
            "price": expected_close,
            "live_quote_valid": False,
            "candles": {"15m": bars, "1h": [], "4h": [], "1d": []},
        })
        self.assertEqual(
            result["market_location"]["structures"]["15m"]["last_close"],
            expected_close,
        )
        self.assertEqual(result["as_of_ms"], as_of)

    def test_v2_top_bottom_recognizes_failed_breakout_reclaim_without_wick_sweep(self):
        interval = 15 * 60 * 1000
        base = self._trend_candles(30, interval)
        highs, _lows = V2_CORE._pivots(base)
        reference = float(highs[-1]["price"])
        next_close = base[-1]["close_time_ms"] + interval
        breakout = {
            "open": reference + 0.30, "high": reference + 1.40,
            "low": reference - 0.20, "close": reference + 0.80,
            "volume": 180.0, "close_time_ms": next_close - 1,
        }
        failure_close = next_close + interval - 1
        failure = {
            "open": reference - 0.15, "high": reference + 0.02,
            "low": reference - 0.25, "close": reference - 0.20,
            "volume": 200.0, "close_time_ms": failure_close,
        }
        event = V2_CORE._latest_location_failure_event(
            "SHORT", base + [breakout, failure],
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["event_type"], "BEARISH_FAILED_BREAKOUT_RECLAIM")
        self.assertEqual(event["event_time_ms"], failure_close)
        self.assertEqual(event["breakout_attempt_time_ms"], next_close - 1)
        self.assertEqual(event["reference"], reference)

    def test_v2_top_bottom_recognizes_long_failed_breakdown_reclaim_without_wick_sweep(self):
        interval = 15 * 60 * 1000
        base = self._trend_candles(30, interval, down=True)
        _highs, lows = V2_CORE._pivots(base)
        reference = float(lows[-1]["price"])
        next_close = base[-1]["close_time_ms"] + interval
        breakdown = {
            "open": reference - 0.30, "high": reference + 0.20,
            "low": reference - 1.40, "close": reference - 0.80,
            "volume": 180.0, "close_time_ms": next_close - 1,
        }
        failure_close = next_close + interval - 1
        failure = {
            "open": reference + 0.15, "high": reference + 0.25,
            "low": reference - 0.02, "close": reference + 0.20,
            "volume": 200.0, "close_time_ms": failure_close,
        }
        event = V2_CORE._latest_location_failure_event(
            "LONG", base + [breakdown, failure],
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["event_type"], "BULLISH_FAILED_BREAKOUT_RECLAIM")
        self.assertEqual(event["event_time_ms"], failure_close)
        self.assertEqual(event["breakout_attempt_time_ms"], next_close - 1)
        self.assertEqual(event["reference"], reference)

    def test_v2_top_bottom_detects_short_exhaustion_rejection_after_new_peak(self):
        interval = 15 * 60 * 1000
        base = self._trend_candles(30, interval)
        peak_close = base[-1]["close_time_ms"] + interval
        peak = {
            "open": 110.0, "high": 120.0, "low": 108.0, "close": 114.0,
            "volume": 250.0, "close_time_ms": peak_close,
        }
        reject_close = peak_close + interval
        rejection = {
            "open": 114.0, "high": 116.0, "low": 107.0, "close": 108.0,
            "volume": 280.0, "close_time_ms": reject_close,
        }
        event = V2_CORE._latest_location_failure_event(
            "SHORT", base + [peak, rejection],
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["event_type"], "BEARISH_EXHAUSTION_REJECTION")
        self.assertEqual(event["event_time_ms"], reject_close)
        self.assertEqual(event["extreme_candle_time_ms"], peak_close)
        self.assertEqual(event["event_extreme"], 120.0)
        self.assertGreater(event["event_time_ms"], event["extreme_candle_time_ms"])

        # A peak without its later closed rejection candle must not be labelled early.
        self.assertIsNone(V2_CORE._latest_location_failure_event("SHORT", base + [peak]))

    def test_v2_top_bottom_51k_peak_is_not_replaced_by_later_lower_high_sweep(self):
        interval = 15 * 60 * 1000
        aligned_start = (1_700_000_000_000 // interval) * interval
        base = self._trend_candles(30, interval, start_ms=aligned_start)
        for bar in base:
            for key in ("open", "high", "low", "close"):
                bar[key] += 50_500.0
        # A confirmed pre-peak swing high, below the later 51,104.4 extreme.
        base[-3]["high"] = 50_973.5
        base[-2]["high"] = 50_950.0
        base[-1]["high"] = 50_940.0
        peak_close = base[-1]["close_time_ms"] + interval
        peak = {
            "open": 50_660.0, "high": 51_104.4, "low": 50_590.7, "close": 50_938.4,
            "volume": 500.0, "close_time_ms": peak_close,
        }
        rejection_close = peak_close + interval
        rejection = {
            "open": 50_938.4, "high": 51_008.9, "low": 50_647.0, "close": 50_651.0,
            "volume": 600.0, "close_time_ms": rejection_close,
        }
        event = V2_CORE._latest_location_failure_event(
            "SHORT", base + [peak, rejection],
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["event_type"], "BEARISH_EXHAUSTION_REJECTION")
        self.assertEqual(event["event_extreme"], 51_104.4)
        self.assertEqual(event["extreme_candle_time_ms"], peak_close)
        self.assertEqual(event["event_time_ms"], rejection_close)
        self.assertGreater(event["event_time_ms"], event["extreme_candle_time_ms"])

    def test_v2_top_bottom_detects_long_exhaustion_rejection_mirror(self):
        interval = 15 * 60 * 1000
        base = self._trend_candles(30, interval, down=True)
        trough_close = base[-1]["close_time_ms"] + interval
        trough = {
            "open": 90.0, "high": 92.0, "low": 80.0, "close": 86.0,
            "volume": 250.0, "close_time_ms": trough_close,
        }
        reject_close = trough_close + interval
        rejection = {
            "open": 86.0, "high": 93.0, "low": 84.0, "close": 92.0,
            "volume": 280.0, "close_time_ms": reject_close,
        }
        event = V2_CORE._latest_location_failure_event(
            "LONG", base + [trough, rejection],
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["event_type"], "BULLISH_EXHAUSTION_REJECTION")
        self.assertEqual(event["event_time_ms"], reject_close)
        self.assertEqual(event["extreme_candle_time_ms"], trough_close)
        self.assertEqual(event["event_extreme"], 80.0)

    def test_v2_top_bottom_exhaustion_event_then_1m_break_and_15m_acceptance(self):
        interval = 15 * 60 * 1000
        aligned_start = (1_700_000_000_000 // interval) * interval
        base = self._trend_candles(30, interval, start_ms=aligned_start)
        peak_close = base[-1]["close_time_ms"] + interval
        peak = {
            "open": 110.0, "high": 120.0, "low": 108.0, "close": 114.0,
            "volume": 250.0, "close_time_ms": peak_close,
        }
        event_close = peak_close + interval
        rejection = {
            "open": 114.0, "high": 116.0, "low": 107.0, "close": 108.0,
            "volume": 280.0, "close_time_ms": event_close,
        }
        candles15 = base + [peak, rejection]
        minute_bars = []
        first_open = event_close + 1
        for index in range(15):
            open_ms = first_open + index * 60_000
            if index == 0:
                o, h, lo, cl = 109.0, 110.0, 108.0, 109.0
            elif index == 1:
                o, h, lo, cl = 109.0, 109.5, 106.0, 107.0
            else:
                o, h, lo, cl = 107.0, 107.5, 105.0, 106.0
            minute_bars.append({
                "open_time_ms": open_ms,
                "close_time_ms": open_ms + 59_999,
                "open": o, "high": h, "low": lo, "close": cl,
                "volume": 10.0,
            })
        acceptance = {
            "open_time_ms": event_close + 1,
            "close_time_ms": event_close + interval,
            "open": 107.0, "high": 108.0, "low": 105.0, "close": 106.0,
            "volume": 300.0,
        }
        analysis_as_of = int(acceptance["close_time_ms"])
        minute_as_of = int(minute_bars[-1]["close_time_ms"])
        result = V2_CORE._top_bottom_recognition_shadow(
            candles15 + [acceptance], minute_bars, analysis_as_of, minute_as_of,
        )
        short = result["sides"]["SHORT"]
        self.assertEqual(short["event_type"], "BEARISH_EXHAUSTION_REJECTION")
        self.assertEqual(short["event_time_ms"], event_close)
        self.assertEqual(short["state"], "CONFIRMED")
        self.assertGreater(short["trigger_time_ms"], event_close)
        self.assertEqual(short["confirmation_time_ms"], analysis_as_of)
        self.assertTrue(result["diagnostic_only"])
        self.assertFalse(result["affects_entry_authority"])

    def test_v2_top_bottom_shadow_early_micro_break_precedes_15m_acceptance(self):
        candles15, minute_bars, _acceptance, event_close, _reference = self._top_bottom_short_fixture()
        minute_as_of = int(minute_bars[6]["close_time_ms"])
        result = V2_CORE._top_bottom_recognition_shadow(
            candles15, minute_bars[:7], event_close, minute_as_of,
        )
        short_watch = result["sides"]["SHORT"]
        self.assertEqual(short_watch["state"], "EARLY_MICRO_BREAK")
        self.assertIsNotNone(short_watch["trigger_time_ms"])
        self.assertIsNone(short_watch["confirmation_time_ms"])
        self.assertTrue(result["diagnostic_only"])
        self.assertFalse(result["affects_entry_authority"])

    def test_v2_top_bottom_shadow_requires_later_closed_15m_acceptance(self):
        candles15, minute_bars, acceptance, event_close, _reference = self._top_bottom_short_fixture()
        candles15 = candles15 + [acceptance]
        as_of = int(acceptance["close_time_ms"])
        result = V2_CORE._top_bottom_recognition_shadow(
            candles15, minute_bars, as_of, as_of,
        )
        short_watch = result["sides"]["SHORT"]
        self.assertEqual(short_watch["state"], "CONFIRMED")
        self.assertEqual(short_watch["confirmation_time_ms"], as_of)
        self.assertEqual(short_watch["entry_not_before_ms"], as_of + 1)
        self.assertGreater(short_watch["trigger_time_ms"], event_close)
        self.assertTrue(result["diagnostic_only"])
        self.assertFalse(result["affects_candidate_eligibility"])
        self.assertFalse(result["affects_candidate_priority"])
        self.assertFalse(result["affects_entry_authority"])

    def test_v2_top_bottom_shadow_blocks_confirmation_across_1m_gap(self):
        candles15, minute_bars, _acceptance, event_close, _reference = self._top_bottom_short_fixture()
        minute_as_of = int(minute_bars[6]["close_time_ms"])
        result = V2_CORE._top_bottom_recognition_shadow(
            candles15, minute_bars[1:7], event_close, minute_as_of,
        )
        self.assertEqual(result["sides"]["SHORT"]["state"], "DATA_GAP")
        self.assertIsNone(result["sides"]["SHORT"]["trigger_time_ms"])

    def test_v2_top_bottom_shadow_never_reads_1m_after_its_minute_asof(self):
        candles15, minute_bars, _acceptance, event_close, _reference = self._top_bottom_short_fixture()
        minute_as_of = int(minute_bars[0]["close_time_ms"])
        result = V2_CORE._top_bottom_recognition_shadow(
            candles15, minute_bars, event_close, minute_as_of,
        )
        self.assertEqual(result["sides"]["SHORT"]["state"], "ARMED")
        self.assertIsNone(result["sides"]["SHORT"]["trigger_time_ms"])

    def test_v2_top_bottom_shadow_cannot_change_authoritative_entry_decision(self):
        candles15, minute_bars, _acceptance, event_close, _reference = self._top_bottom_short_fixture()
        snapshot = {
            "as_of_ms": event_close,
            "minute_as_of_ms": int(minute_bars[6]["close_time_ms"]),
            "price": float(candles15[-1]["close"]),
            "live_quote_valid": False,
            "candles": {
                "15m": candles15,
                "1m": minute_bars[:7],
                "1h": self._trend_candles(60, 60 * 60 * 1000, down=True),
                "4h": self._trend_candles(60, 4 * 60 * 60 * 1000, down=True),
                "1d": self._trend_candles(40, 24 * 60 * 60 * 1000, down=True),
            },
            "flow": {"spot": {}, "futures": {}},
            "metrics": [],
            "liquidation": {"long_zones": [], "short_zones": []},
        }
        with_shadow = DecisionEngineV2.analyze(snapshot)
        without_minute = dict(snapshot)
        without_minute["candles"] = dict(snapshot["candles"])
        without_minute["candles"].pop("1m")
        without_shadow_input = DecisionEngineV2.analyze(without_minute)
        self.assertEqual(with_shadow["entry_decision"], without_shadow_input["entry_decision"])
        self.assertTrue(with_shadow["top_bottom_recognition"]["diagnostic_only"])
        self.assertFalse(with_shadow["audit"]["top_bottom_recognition_affects_entry_authority"])

    def test_v2_counter_daily_sweep_can_produce_early_reversal_candidate(self):
        snapshot = self._reversal_snapshot(live_quote_valid=True)
        result = DecisionEngineV2.analyze(snapshot)
        long_lane = result["reversal"]["LONG"]
        self.assertIn(long_lane["state"], {
            "EARLY_TRIGGERED", "CONFIRMED_REVERSAL",
        })
        self.assertEqual(long_lane["signal"], "BULLISH_SPRING_RECLAIM_FOLLOWTHROUGH")
        self.assertTrue(long_lane["early"].get("structural_ready"))
        self.assertTrue(long_lane["early"].get("executable"))
        self.assertTrue(result["audit"]["daily_is_context_not_reversal_veto"])
        self.assertIn("FALLBACK_WATCH_ONLY", result["audit"]["tp1_target_policy"])

    @staticmethod
    def _breakout_fixture(price, *, breakout_bars=1, fully_confirmed=False):
        candles1h = [{
            "open": 101.2, "high": 102.0, "low": 100.0,
            "close": 101.7, "volume": 100.0,
            "close_time_ms": (index + 1) * 60 * 60 * 1000,
        } for index in range(30)]
        candles15 = [{
            "open": 101.2, "high": 101.9, "low": 101.0,
            "close": 101.7, "volume": 100.0,
            "close_time_ms": (index + 1) * 15 * 60 * 1000,
        } for index in range(30)]
        for index in range(30 - breakout_bars, 30):
            candles15[index] = {
                "open": price - 0.15, "high": price + 0.40,
                "low": price - 0.08, "close": price,
                "volume": 160.0,
                "close_time_ms": (index + 1) * 15 * 60 * 1000,
            }
        flow = {
            "spot_cvd_15m": "BULLISH",
            "spot_cvd_1h": "BULLISH",
            "futures_cvd_15m": "BULLISH",
            "futures_cvd_1h": "BULLISH",
        }
        if fully_confirmed:
            flow["spot_cvd_4h"] = "BULLISH"
        return V2_CORE._breakout_analysis(
            candles15, candles1h,
            {
                "1h": {"atr": 1.0, "state": "BULLISH_HH_HL"},
                "15m": {"atr": 1.0, "state": "BULLISH_CHOCH"},
                "4h": {"atr": 1.0, "state": "MIXED"},
            },
            flow, {"short_zones": [{"nearest_edge_price": 106.0}]}, price, True,
        )

    def test_v2_pre_breakout_directional_pressure_is_watch_not_breakout(self):
        interval = 60 * 60 * 1000
        candles1h = []
        for index in range(30):
            candles1h.append({
                "open": 101.2, "high": 102.0, "low": 100.0,
                "close": 101.7, "volume": 100.0,
                "close_time_ms": (index + 1) * interval,
            })
        candles15 = [{
            "open": 101.2, "high": 101.9, "low": 101.0, "close": 101.7,
            "volume": 100.0, "close_time_ms": (index + 1) * 15 * 60 * 1000,
        } for index in range(30)]
        flow = {
            "spot_cvd_15m": "BULLISH", "spot_cvd_1h": "BULLISH",
            "futures_cvd_15m": "BULLISH", "futures_cvd_1h": "BULLISH",
        }
        result = V2_CORE._breakout_analysis(
            candles15, candles1h,
            {"1h": {"atr": 1.0}, "15m": {"atr": 1.0},
             "4h": {"state": "MIXED"}},
            flow, {}, 101.7, True,
        )
        self.assertEqual(result["state"], "PRE_BREAKOUT_WATCH")
        self.assertEqual(result["direction"], "BULLISH")
        self.assertEqual(result["watch_tier"], "CORE")
        self.assertEqual(
            result["watch_tier_reason"],
            "FULL_SPOT_FUTURES_FLOW_AND_THREE_OR_MORE_EDGE_TESTS",
        )
        self.assertIsNone(result["early"])

        partial_flow = {"spot_cvd_15m": "BULLISH"}
        partial = V2_CORE._breakout_analysis(
            candles15, candles1h,
            {"1h": {"atr": 1.0}, "15m": {"atr": 1.0},
             "4h": {"state": "MIXED"}},
            partial_flow, {}, 101.7, True,
        )
        self.assertEqual(partial["state"], "PRE_BREAKOUT_WATCH")
        self.assertEqual(partial["watch_tier"], "EARLY")
        self.assertNotEqual(
            partial["watch_tier_reason"],
            "FULL_SPOT_FUTURES_FLOW_AND_THREE_OR_MORE_EDGE_TESTS",
        )

    def test_v2_closed_breakout_can_create_early_plan_near_range_edge(self):
        result = self._breakout_fixture(102.2, breakout_bars=1)
        self.assertEqual(result["state"], "EARLY_BREAKOUT")
        self.assertIsNotNone(result["early"])
        self.assertTrue(result["early"]["structural_ready"])
        self.assertLessEqual(result["breakout_extension_atr"], 0.75)

    def test_v2_extended_breakout_is_not_chased(self):
        result = self._breakout_fixture(104.0, breakout_bars=2, fully_confirmed=True)
        self.assertGreater(result["breakout_extension_atr"], 1.25)
        self.assertIsNone(result["early"])
        self.assertIsNone(result["no_retest"])

    def test_v2_no_retest_continuation_requires_confirmed_flow_and_not_extended(self):
        result = self._breakout_fixture(102.4, breakout_bars=2, fully_confirmed=True)
        self.assertEqual(result["state"], "BREAKOUT_CONTINUATION")
        self.assertTrue(result["no_retest_extension_ok"])
        self.assertIsNotNone(result["no_retest"])
        self.assertEqual(result["no_retest"]["status"], "NO_RETEST_CONTINUATION_ENTRY_READY")

    def test_v2_market_context_keeps_missing_replay_inputs_unknown(self):
        result = V2_CORE._market_context([
            {"id": "spot_cvd_15m", "direction": "BULLISH", "value": 10,
             "status": "PARSED", "freshness": "FRESH"},
        ])
        self.assertIsNone(result["funding"]["value"])
        self.assertIsNone(result["top_trader"]["positions_ratio"])
        self.assertTrue(all(value is None for value in result["open_interest_delta"].values()))
        self.assertEqual(result["crowding_risk"], "UNKNOWN")
        self.assertIn("RISK_CONTEXT_ONLY", result["role"])

    def test_v2_top_trader_ratio_infers_long_short_tilt_and_agreement(self):
        aligned = V2_CORE._market_context([
            {"id": "top_trader_1h", "value": 1.7, "status": "PARSED", "freshness": "FRESH"},
            {"id": "top_trader_accounts_1h", "value": 1.3, "status": "PARSED", "freshness": "FRESH"},
        ])
        self.assertEqual(aligned["top_trader"]["positions_direction"], "BULLISH")
        self.assertEqual(aligned["top_trader"]["accounts_direction"], "BULLISH")
        self.assertIs(aligned["top_trader"]["agreement"], True)

        divergent = V2_CORE._market_context([
            {"id": "top_trader_1h", "value": 1.7, "status": "PARSED", "freshness": "FRESH"},
            {"id": "top_trader_accounts_1h", "value": 0.8, "status": "PARSED", "freshness": "FRESH"},
        ])
        self.assertEqual(divergent["top_trader"]["positions_direction"], "BULLISH")
        self.assertEqual(divergent["top_trader"]["accounts_direction"], "BEARISH")
        self.assertIs(divergent["top_trader"]["agreement"], False)

        partial = V2_CORE._market_context([
            {"id": "top_trader_1h", "value": 1.7, "status": "PARSED", "freshness": "FRESH"},
        ])
        self.assertEqual(partial["top_trader"]["positions_direction"], "BULLISH")
        self.assertIsNone(partial["top_trader"]["accounts_direction"])
        self.assertIsNone(partial["top_trader"]["agreement"])

    def test_v2_tp2_is_always_beyond_tp1_for_long_and_short(self):
        long_plan = V2_CORE._make_plan(
            "LONG", "TEST", "TEST_READY", 100.0, 90.0,
            {"1h": {"swing_highs": [{"price": 200.0}], "swing_lows": []}},
            {}, 1.0, 80, "1h",
        )
        short_plan = V2_CORE._make_plan(
            "SHORT", "TEST", "TEST_READY", 100.0, 110.0,
            {"1h": {"swing_highs": [], "swing_lows": [{"price": 75.0}]}},
            {}, 1.0, 80, "1h",
        )
        self.assertIsNotNone(long_plan)
        self.assertIsNotNone(short_plan)
        self.assertEqual(long_plan["target_source"], "STRUCTURE_OR_LIQUIDITY")
        self.assertEqual(short_plan["target_source"], "STRUCTURE_OR_LIQUIDITY")
        self.assertGreater(long_plan["take_profit_2"], long_plan["take_profit_1"])
        self.assertLess(short_plan["take_profit_2"], short_plan["take_profit_1"])

    def test_v2_r_multiple_target_is_guidance_only_until_market_target_is_validated(self):
        long_target, long_source = V2_CORE._target_for(
            "LONG", 100.0, 90.0, {}, {},
        )
        short_target, short_source = V2_CORE._target_for(
            "SHORT", 100.0, 110.0, {}, {},
        )
        self.assertEqual(long_target, 120.0)
        self.assertEqual(short_target, 80.0)
        self.assertEqual(long_source, "RISK_MULTIPLE_FALLBACK")
        self.assertEqual(short_source, "RISK_MULTIPLE_FALLBACK")

        for side, stop in (("LONG", 90.0), ("SHORT", 110.0)):
            plan = V2_CORE._make_plan(
                side, "TEST", "TEST_READY", 100.0, stop,
                {}, {}, 1.0, 80, "1h",
            )
            self.assertIsNotNone(plan)
            self.assertEqual(plan["status"], "WAIT_TARGET_CONFIRMATION")
            self.assertFalse(plan["structural_ready"])
            self.assertEqual(plan["target_quality_state"], "R_MULTIPLE_GUIDANCE_ONLY")
            self.assertEqual(plan["entry_authority"], "WATCH_ONLY")

        liquidation_plan = V2_CORE._make_plan(
            "LONG", "TEST", "TEST_READY", 100.0, 90.0,
            {}, {"short_zones": [{"nearest_edge_price": 120.0}]},
            1.0, 80, "1h",
        )
        self.assertIsNotNone(liquidation_plan)
        self.assertTrue(liquidation_plan["structural_ready"])
        self.assertEqual(liquidation_plan["target_source"], "STRUCTURE_OR_LIQUIDITY")

    def test_v2_fallback_target_cannot_enter_entry_resolver(self):
        snapshot = self._reversal_snapshot(live_quote_valid=True)
        snapshot["liquidation"] = {"long_zones": [], "short_zones": []}
        result = DecisionEngineV2.analyze(snapshot)
        early = result["reversal"]["LONG"]["early"]
        self.assertEqual(early["status"], "WAIT_TARGET_CONFIRMATION")
        self.assertFalse(early["structural_ready"])
        self.assertFalse(early["executable"])
        self.assertEqual(early["execution_status"], "WAIT_MARKET_VALIDATED_TARGET")
        self.assertEqual(result["entry_decision"]["state"], "WAIT_NO_VALID_ENTRY")
        self.assertTrue(any(
            item["reason"] == "TARGET_NOT_MARKET_VALIDATED"
            for item in result["entry_decision"]["candidate_audit"]
        ))

    def test_v2_trend_candidate_has_replay_execution_status_and_setup_time(self):
        interval = 15 * 60 * 1000
        candles15 = self._trend_candles(25, interval)
        candles15[-2].update({
            "open": 100.4, "high": 101.1, "low": 100.0, "close": 100.8,
        })
        candles15[-1].update({
            "open": 100.7, "high": 101.4, "low": 100.0, "close": 101.0,
        })
        structures = {
            "15m": {"state": "BULLISH_HH_HL", "atr": 1.0},
            "1h": {"state": "BULLISH_HH_HL", "atr": 1.0},
            "4h": {"state": "BULLISH_HH_HL", "atr": 1.0},
            "1d": {
                "state": "BULLISH_HH_HL", "atr": 1.0,
                "swing_highs": [{"price": 110.0}],
            },
        }
        flow = {
            "spot_cvd_15m": "BULLISH",
            "spot_cvd_1h": "BULLISH",
            "futures_cvd_15m": "BULLISH",
            "futures_cvd_1h": "BULLISH",
        }
        result = V2_CORE._trend_analysis(
            structures, candles15, flow, {}, 101.0, False, "BULLISH",
        )
        self.assertEqual(result["state"], "ENTRY_CANDIDATE")
        plan = result["plan"]
        self.assertFalse(plan["executable"])
        self.assertTrue(plan["structural_ready"])
        self.assertEqual(plan["execution_status"], "STRUCTURAL_READY_REPLAY_ONLY_NO_FILL")
        expected_anchor_time, expected_anchor_price, expected_anchor_type = V2_CORE._trend_pullback_anchor(
            candles15, "LONG", lookback=8,
        )
        self.assertEqual(plan["setup_event_time_ms"], expected_anchor_time)
        self.assertEqual(plan["setup_anchor_timeframe"], "15m")
        self.assertEqual(plan["setup_anchor_type"], expected_anchor_type)
        self.assertEqual(plan["setup_anchor_price"], round(expected_anchor_price, 8))

    def test_trend_pullback_anchor_is_stable_until_a_new_pullback_extreme(self):
        interval = 15 * 60 * 1000
        candles = self._trend_candles(25, interval)
        anchor_time, anchor_price, anchor_type = V2_CORE._trend_pullback_anchor(candles, "LONG", 8)
        self.assertEqual(anchor_type, "PULLBACK_LOW")
        self.assertIsNotNone(anchor_time)
        self.assertIsNotNone(anchor_price)

        # Later response candles remain above the active pullback low, so the
        # same pullback keeps its setup identity over successive 15M bars.
        continued = [dict(item) for item in candles]
        for offset in (1, 2):
            continued.append({
                "open": anchor_price + 0.35,
                "high": anchor_price + 1.10,
                "low": anchor_price + 0.15,
                "close": anchor_price + 0.80,
                "volume": 100.0,
                "close_time_ms": candles[-1]["close_time_ms"] + offset * interval,
            })
            next_time, _next_price, _next_type = V2_CORE._trend_pullback_anchor(
                continued, "LONG", 8,
            )
            self.assertEqual(next_time, anchor_time)

        # A fresh lower low is a new pullback episode and must receive a new ID.
        continued.append({
            "open": anchor_price + 0.10,
            "high": anchor_price + 0.70,
            "low": anchor_price - 0.50,
            "close": anchor_price + 0.30,
            "volume": 120.0,
            "close_time_ms": continued[-1]["close_time_ms"] + interval,
        })
        new_time, new_price, new_type = V2_CORE._trend_pullback_anchor(continued, "LONG", 8)
        self.assertGreater(new_time, anchor_time)
        self.assertLess(new_price, anchor_price)
        self.assertEqual(new_type, "PULLBACK_LOW")

    def test_v2_replay_candidate_never_claims_live_entry_or_fill(self):
        snapshot = self._reversal_snapshot(live_quote_valid=False)
        result = DecisionEngineV2.analyze(snapshot)
        decision = result["entry_decision"]
        shadow = decision.get("entry_context_shadow") or {}
        self.assertTrue(shadow.get("diagnostic_only"))
        self.assertFalse(shadow.get("affects_candidate_eligibility"))
        self.assertFalse(shadow.get("affects_candidate_priority"))
        self.assertFalse(shadow.get("affects_entry_authority"))
        self.assertIsInstance(shadow.get("selected_profile"), dict)
        self.assertEqual(
            decision["selected"]["plan"]["entry_context_shadow_profile"],
            shadow["selected_profile"],
        )
        self.assertEqual(decision["state"], "STRUCTURAL_CANDIDATE_REPLAY_ONLY")
        self.assertFalse(decision["live_execution_authorized"])
        self.assertFalse(result["audit"]["historical_fill_simulated"])
        self.assertEqual(decision["selection_mode"], "REPLAY_AUDIT_ONLY")
        self.assertEqual(decision["side"], "LONG")
        self.assertIsInstance(decision["selected"], dict)
        self.assertEqual(decision["selected"]["source_code"], "REVERSAL_EARLY")
        selected_plan = decision["selected"]["plan"]
        for field in ("entry", "stop_loss", "take_profit_1", "take_profit_2", "risk_reward_1"):
            self.assertIsNotNone(selected_plan.get(field), field)
        self.assertGreater(selected_plan["take_profit_2"], selected_plan["take_profit_1"])
        self.assertEqual(
            selected_plan["setup_event_time_ms"],
            snapshot["candles"]["15m"][-2]["close_time_ms"],
        )
        self.assertTrue(selected_plan["setup_id"].startswith("REVERSAL:LONG:"))
        selected_audit = [
            item for item in decision["candidate_audit"] if item.get("selected")
        ]
        self.assertEqual(len(selected_audit), 1)
        self.assertEqual(selected_audit[0]["source_code"], "REVERSAL_EARLY")
        self.assertTrue(selected_audit[0]["eligible"])

    def test_embedded_replay_objects_have_a_stable_source_fingerprint(self):
        fingerprint = APP.source_objects_sha256(
            APP.HistoricalReplayProvider,
            APP.HistoricalReplayEngine,
        )
        self.assertRegex(fingerprint or "", r"^[0-9a-f]{64}$")

    def test_source_revision_falls_back_to_exact_local_file_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "binance 1.0.py"
            source.write_text("local test source", encoding="utf-8")
            identity = APP.source_revision_identity(source, git_sha="")
            self.assertEqual(identity["source_revision"], "LOCAL_SHA256:" + APP.file_sha256(source))
            self.assertEqual(identity["source_revision_kind"], "LOCAL_SOURCE_SHA256")

            commit = "a" * 40
            identity = APP.source_revision_identity(source, git_sha=commit)
            self.assertEqual(identity["source_revision"], commit)
            self.assertEqual(identity["source_revision_kind"], "GITHUB_COMMIT")

    def test_key_liquidation_observation_timing_reports_real_capture_intervals(self):
        rows = [
            {"range_code": "24h", "captured_at_ms": 1000},
            {"range_code": "24h", "captured_at_ms": 2000},
            {"range_code": "24h", "captured_at_ms": 5000},
            {"range_code": "24h", "captured_at_ms": 5000},
            {"range_code": "3d", "captured_at_ms": 3000},
            {"range_code": "3d", "captured_at_ms": 9000},
        ]
        result = APP.summarize_key_liquidation_observation_timing(rows)
        self.assertEqual(result["24h"]["observation_count"], 4)
        self.assertEqual(result["24h"]["unique_observation_times"], 3)
        self.assertEqual(result["24h"]["median_interval_ms"], 2000)
        self.assertEqual(result["24h"]["max_interval_ms"], 3000)
        self.assertEqual(result["24h"]["first_observed_at_ms"], 1000)
        self.assertEqual(result["24h"]["last_observed_at_ms"], 5000)
        self.assertEqual(result["7d"]["status"], "NO_OBSERVATIONS")

    def test_v2_does_not_authorize_entry_when_ohlc_is_missing(self):
        result = DecisionEngineV2.analyze({
            "price": 100.0, "live_quote_valid": True, "candles": {},
        })
        self.assertEqual(result["status"], "WAIT_OHLC")
        self.assertEqual(result["entry_decision"]["state"], "WAIT_NO_VALID_ENTRY")




class ExecutionReplayAuditTests(unittest.TestCase):
    @staticmethod
    def row(time, *, open_, high, low, close, plan=None, setup_id="SETUP-LONG"):
        item = {
            "time_utc": time,
            "price": close,
            "replay_open": open_,
            "replay_high": high,
            "replay_low": low,
            "replay_close": close,
            "entry_decision_candidate_setup_id": "—",
            "entry_decision_selected_plan_json": "",
            "entry_decision_source": "—",
            "entry_decision_execution_audit_status": "NOT_A_STRUCTURAL_CANDIDATE",
        }
        if plan is not None:
            item["entry_decision_candidate_setup_id"] = setup_id
            item["entry_decision_selected_plan_json"] = __import__("json").dumps(plan)
            item["entry_decision_source"] = plan.get("source_code", "REVERSAL_EARLY")
        return item

    @staticmethod
    def long_plan():
        return {
            "setup_id": "SETUP-LONG", "side": "LONG", "source_code": "REVERSAL_EARLY",
            "entry_authority": "V2_ENTRY_CANDIDATE", "structural_ready": True,
            "entry_min": 99.0, "entry_max": 101.0, "stop_loss": 95.0,
            "take_profit_1": 110.0, "take_profit_2": 115.0,
        }

    def test_1h_choch_confirms_only_after_a_closed_hour_breaks_the_pre_event_swing(self):
        values = [
            (100, 95, 97), (104, 94, 99), (110, 93, 101), (103, 88, 95),
            (102, 90, 96), (108, 91, 99), (101, 85, 92), (100, 89, 94),
            (99, 90, 94), (100, 87, 93), (112, 98, 110),
        ]
        candles = [
            {
                "open": close, "high": high, "low": low, "close": close,
                "close_time_ms": (index + 1) * 60 * 60 * 1000 - 1,
            }
            for index, (high, low, close) in enumerate(values)
        ]
        event_ms = 10 * 60 * 60 * 1000
        candidate_ms = candles[-1]["close_time_ms"]
        result = APP.HistoricalReplayEngine._replay_1h_choch_evidence(
            candles, "LONG", event_ms, candidate_ms,
        )
        self.assertIs(result["choch_1h_confirmed"], True)
        self.assertEqual(result["choch_1h_evaluation_state"], "CONFIRMED_CLOSED_1H_SWING_BREAK")
        self.assertEqual(result["choch_1h_pre_event_structure"], "BEARISH_LH_LL")
        self.assertLess(result["choch_1h_reference_swing_time_ms"], event_ms)
        self.assertGreater(result["choch_1h_time_ms"], event_ms)
        self.assertLessEqual(result["choch_1h_time_ms"], candidate_ms)
        self.assertEqual(result["choch_1h_event_order_state"], "VALID_SWING_EVENT_CHOCH_CANDIDATE_ORDER")

    def test_1h_choch_reports_mixed_pre_event_structure_without_labeling_it_opposite(self):
        values = [
            (100, 95, 97), (104, 94, 99), (110, 93, 101), (103, 88, 95),
            (102, 98, 100), (108, 99, 104), (101, 95, 98), (100, 97, 98),
            (99, 98, 98.5), (100, 96, 98), (112, 90, 100),
        ]
        candles = [
            {
                "open": close, "high": high, "low": low, "close": close,
                "close_time_ms": (index + 1) * 60 * 60 * 1000 - 1,
            }
            for index, (high, low, close) in enumerate(values)
        ]
        event_ms = 10 * 60 * 60 * 1000
        result = APP.HistoricalReplayEngine._replay_1h_choch_evidence(
            candles, "LONG", event_ms, candles[-1]["close_time_ms"],
        )
        self.assertIs(result["choch_1h_confirmed"], False)
        self.assertEqual(result["choch_1h_pre_event_structure"], "MIXED_OR_NON_TREND")
        self.assertEqual(result["choch_1h_evaluation_state"], "PRE_EVENT_STRUCTURE_NOT_OPPOSITE")

    def test_1h_choch_does_not_use_a_hourly_close_after_the_candidate_snapshot(self):
        values = [
            (100, 95, 97), (104, 94, 99), (110, 93, 101), (103, 88, 95),
            (102, 90, 96), (108, 91, 99), (101, 85, 92), (100, 89, 94),
            (99, 90, 94), (100, 87, 93), (112, 98, 110),
        ]
        candles = [
            {
                "open": close, "high": high, "low": low, "close": close,
                "close_time_ms": (index + 1) * 60 * 60 * 1000 - 1,
            }
            for index, (high, low, close) in enumerate(values)
        ]
        event_ms = 10 * 60 * 60 * 1000
        candidate_ms = event_ms + 30 * 60 * 1000
        result = APP.HistoricalReplayEngine._replay_1h_choch_evidence(
            candles, "LONG", event_ms, candidate_ms,
        )
        self.assertIs(result["choch_1h_confirmed"], False)
        self.assertEqual(result["choch_1h_evaluation_state"], "WAITING_FOR_CLOSED_1H_SWING_BREAK")
        self.assertEqual(result["choch_1h_post_event_closed_bars"], 0)
        self.assertIsNone(result["choch_1h_time_ms"])

    def test_non_reversal_execution_cases_freeze_asof_context_for_breakout_retest_and_trend(self):
        candidate_time = "2026-12-20T10:00:00+00:00"
        candidate_ms = int(datetime.fromisoformat(candidate_time).timestamp() * 1000)
        module_cases = (
            (
                "BREAKOUT_EARLY",
                {
                    "decision_engine_v2_breakout_state": "EARLY_BREAKOUT",
                    "decision_engine_v2_breakout_direction": "BULLISH",
                    "decision_engine_v2_breakout_setup_event_time_ms": candidate_ms - 900_000,
                    "decision_engine_v2_breakout_level": 104.0,
                    "decision_engine_v2_pre_breakout_watch_state": "PROMOTED_TO_CORE",
                    "radar_status": "PRE_BREAKOUT_WATCH",
                    "radar_direction": "BULLISH",
                    "range_high": 104.0,
                    "range_low": 96.0,
                },
                "breakout_context",
                "decision_engine_v2_breakout_state",
                "EARLY_BREAKOUT",
            ),
            (
                "BREAKOUT_RETEST",
                {
                    "decision_engine_v2_breakout_state": "CONFIRMED_BREAKOUT",
                    "decision_engine_v2_breakout_direction": "BULLISH",
                    "breakout_entry_retest_status": "RETEST_HOLD_CONTINUATION",
                    "breakout_15m_state": "CONFIRMED_BREAKOUT",
                    "intermediate_replay_candidate_id": "4H:INTERMEDIATE:TEST",
                    "intermediate_replay_zone_low": 100.0,
                    "intermediate_replay_zone_high": 102.0,
                    "intermediate_replay_zone_state": "RETEST_IN_PROGRESS",
                },
                "breakout_context",
                "breakout_entry_retest_status",
                "RETEST_HOLD_CONTINUATION",
            ),
            (
                "TREND",
                {
                    "trend_trade_status": "ENTRY_CANDIDATE",
                    "trend_trade_direction": "BULLISH",
                    "trend_trade_daily_alignment_status": "ALIGNED",
                    "decision_engine_v2_trend_state": "ENTRY_CANDIDATE",
                    "decision_engine_v2_trend_regime": "BULLISH",
                    "decision_engine_v2_trend_plan_structural_ready": True,
                    "decision_engine_v2_major_wave_context_status": "READY",
                },
                "trend_context",
                "decision_engine_v2_trend_state",
                "ENTRY_CANDIDATE",
            ),
        )

        for index, (source, fields, nested_context, expected_field, expected_value) in enumerate(module_cases):
            setup_id = f"NON_REVERSAL:{source}:{index}"
            plan = {
                **self.long_plan(),
                "setup_id": setup_id,
                "source_code": source,
                "risk_reward_1": 2.25,
                "risk_pct": 0.55,
                "score": 76,
                "target_source": "STRUCTURE_OR_LIQUIDITY",
                "target_quality_state": "VERIFIED_MARKET_TARGET",
                "flow_state": "FULL_ALIGNMENT",
                "daily_context": "WITH_DAILY_TREND",
                "daily_alignment": "ALIGNED",
            }
            origin = self.row(
                candidate_time, open_=102, high=104, low=101.5, close=103,
                plan=plan, setup_id=setup_id,
            )
            origin.update({
                "close_time_ms": candidate_ms,
                "structure_15m": "BULLISH_HH_HL",
                "structure_1h": "BULLISH_HH_HL",
                "structure_4h": "BULLISH_HH_HL",
                "structure_1d": "BULLISH_HH_HL",
                "daily_bias": "BULLISH",
                "decision_engine_v2_daily_bias": "BULLISH",
                "flow_spot_15m": "BULLISH",
                "flow_spot_1h": "BULLISH",
                "flow_spot_4h": "BULLISH",
                "flow_futures_15m": "BULLISH",
                "flow_futures_1h": "BULLISH",
                "decision_engine_v2_open_interest_delta_15m": 125.5,
                "decision_engine_v2_oi_15m_status": "PARSED",
                "decision_engine_v2_funding_rate_percent": 0.001,
                "decision_engine_v2_funding_status": "PARSED",
                "decision_engine_v2_top_trader_positions_ratio": 1.25,
                "decision_engine_v2_top_trader_accounts_ratio": 1.45,
                "decision_engine_v2_crowding_risk": "LOW",
                "decision_engine_v2_atr_15m": 2.4,
                "decision_engine_v2_atr_4h": 12.0,
                "entry_decision_candidate_setup_is_new": True,
                "entry_decision_candidate_setup_bars_seen": 1,
                **fields,
            })
            # A later row for the same setup deliberately carries conflicting values.
            # The saved context must remain the first, exact candidate-time snapshot.
            later = dict(origin)
            later["time_utc"] = "2026-12-20T10:15:00+00:00"
            later["close_time_ms"] = candidate_ms + 900_000
            later["structure_1h"] = "BEARISH_LH_LL"
            later["flow_spot_15m"] = "BEARISH"
            later["decision_engine_v2_breakout_state"] = "FAILED_BREAKOUT"
            later["decision_engine_v2_trend_state"] = "INVALIDATED"

            result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(
                [origin, later], 2,
            )
            self.assertEqual(len(result["cases"]), 1)
            context = result["cases"][0]["candidate_context"]
            self.assertEqual(context["version"], "V2_NON_REVERSAL_CANDIDATE_CONTEXT_1.0")
            self.assertEqual(context["snapshot_time_utc"], candidate_time)
            self.assertEqual(context["candidate_time_ms"], candidate_ms)
            self.assertEqual(context["source_code"], source)
            self.assertEqual(context["structure_1h"], "BULLISH_HH_HL")
            self.assertEqual(context["flow_spot_15m"], "BULLISH")
            self.assertEqual(context["risk_reward_1"], 2.25)
            self.assertEqual(context[nested_context][expected_field], expected_value)
            self.assertEqual(context["open_interest_delta_15m"], 125.5)
            self.assertNotIn("outcome", context)
            self.assertNotIn("entry_time_utc", context)
            self.assertNotIn("post_stop_tp1_reached", context)
            self.assertEqual(
                result["cases"][0]["candidate_time_ms"],
                candidate_ms,
            )

    def test_reversal_early_execution_diagnostic_uses_asof_candidate_context_and_excludes_unresolved(self):
        base = self.long_plan()
        def plan(setup_id, risk_reward, risk_pct, score):
            return {
                **base,
                "setup_id": setup_id,
                "source_code": "REVERSAL_EARLY",
                "risk_reward_1": risk_reward,
                "risk_pct": risk_pct,
                "score": score,
                "target_source": "STRUCTURE_OR_LIQUIDITY",
                "target_quality_state": "VERIFIED_MARKET_TARGET",
                "event_level": 98.5,
                "flow_state": "PARTIAL_SUPPORT",
                "daily_context": "COUNTER_DAILY_TREND_PRIORITY_REDUCED",
                "daily_alignment": "COUNTER_TREND_REVERSAL",
            }

        def candidate(time, setup_id, selected_plan, *, structure_1h, flow_spot_15m):
            item = self.row(
                time, open_=102, high=104, low=101.5, close=103,
                plan=selected_plan, setup_id=setup_id,
            )
            item.update({
                "structure_15m": "BULLISH_HH_HL",
                "structure_1h": structure_1h,
                "structure_4h": "BEARISH_LH_LL",
                "structure_1d": "BEARISH_LH_LL",
                "daily_bias": "BEARISH",
                "decision_engine_v2_daily_bias": "BEARISH",
                "long_signal": "BULLISH_SPRING_RECLAIM_FOLLOWTHROUGH",
                "long_early_structural_status": "EARLY_ENTRY_READY",
                "decision_engine_v2_reversal_long_state": "EARLY_TRIGGERED",
                "flow_spot_15m": flow_spot_15m,
                "flow_spot_1h": "BULLISH",
                "flow_spot_4h": "UNKNOWN",
                "flow_futures_15m": "BEARISH",
                "flow_futures_1h": "BEARISH",
                "decision_engine_v2_oi_15m_status": "PARSED",
                "decision_engine_v2_oi_15m_freshness": "FRESH",
                "decision_engine_v2_oi_1h_status": "MISSING",
                "decision_engine_v2_oi_4h_status": "MISSING",
                "decision_engine_v2_funding_status": "PARSED",
                "decision_engine_v2_top_trader_positions_status": "MISSING",
                "decision_engine_v2_top_trader_accounts_status": "MISSING",
                "decision_engine_v2_funding_direction": "UNKNOWN",
                "decision_engine_v2_crowding_risk": "UNKNOWN",
                "decision_engine_v2_open_interest_delta_15m": 12.5,
                "decision_engine_v2_funding_rate_percent": 0.001,
                "entry_decision_candidate_setup_bars_seen": 1,
            })
            return item

        stop_plan = plan("REV-EARLY-STOP", 1.8, 0.6, 72)
        tp1_plan = plan("REV-EARLY-TP1", 2.6, 0.4, 84)
        unresolved_plan = plan("REV-EARLY-OPEN", 2.1, 0.5, 78)
        rows = [
            candidate("2026-12-20T10:00:00+00:00", "REV-EARLY-STOP", stop_plan,
                      structure_1h="BEARISH_LH_LL", flow_spot_15m="BEARISH"),
            self.row("2026-12-20T10:15:00+00:00", open_=102, high=103, low=100, close=101),
            self.row("2026-12-20T10:30:00+00:00", open_=101, high=103, low=94, close=96),
            candidate("2026-12-20T10:45:00+00:00", "REV-EARLY-TP1", tp1_plan,
                      structure_1h="BULLISH_HH_HL", flow_spot_15m="BULLISH"),
            self.row("2026-12-20T11:00:00+00:00", open_=102, high=103, low=100, close=101),
            self.row("2026-12-20T11:15:00+00:00", open_=101, high=111, low=100, close=110),
            candidate("2026-12-20T11:30:00+00:00", "REV-EARLY-OPEN", unresolved_plan,
                      structure_1h="UNKNOWN", flow_spot_15m="UNKNOWN"),
            self.row("2026-12-20T11:45:00+00:00", open_=102, high=103, low=100, close=101),
            self.row("2026-12-20T12:00:00+00:00", open_=102, high=105, low=102, close=104),
        ]

        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(rows, 2)
        cases = {item["setup_id"]: item for item in result["cases"]}
        self.assertEqual(cases["REV-EARLY-STOP"]["outcome"], "STOP_BEFORE_TP1")
        self.assertEqual(
            cases["REV-EARLY-TP1"]["outcome"],
            "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        )
        self.assertEqual(
            cases["REV-EARLY-OPEN"]["outcome"],
            "ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL_WITHIN_HORIZON",
        )

        frozen = cases["REV-EARLY-STOP"]["candidate_context"]
        self.assertEqual(frozen["snapshot_time_utc"], "2026-12-20T10:00:00+00:00")
        self.assertEqual(frozen["structure_1h"], "BEARISH_LH_LL")
        self.assertEqual(frozen["flow_spot_15m"], "BEARISH")
        self.assertEqual(frozen["daily_bias"], "BEARISH")
        self.assertEqual(frozen["plan_flow_state"], "PARTIAL_SUPPORT")
        self.assertEqual(frozen["intraday_structure_alignment_state"], "OPPOSITION_MAJORITY")
        self.assertEqual(frozen["intraday_structure_support_count"], 1)
        self.assertEqual(frozen["intraday_structure_opposed_count"], 2)
        self.assertEqual(frozen["flow_alignment_state"], "OPPOSITION_MAJORITY")
        self.assertEqual(frozen["flow_alignment_support_count"], 1)
        self.assertEqual(frozen["flow_alignment_opposed_count"], 3)
        self.assertEqual(frozen["legacy_signal"], "BULLISH_SPRING_RECLAIM_FOLLOWTHROUGH")
        self.assertEqual(frozen["signal"], frozen["legacy_signal"])
        self.assertEqual(rows[0]["entry_decision_reversal_early_quality_context_json"] != "", True)

        diagnostic = result["reversal_early_quality_diagnostic"]
        self.assertEqual(diagnostic["cohort_counts"], {
            "reversal_early_total": 3,
            "stop_before_tp1": 1,
            "tp1_reached": 1,
            "unresolved_or_ambiguous_excluded": 1,
            "resolved_directional_denominator": 2,
        })
        self.assertEqual(
            diagnostic["by_feature"]["structure_1h"]["BEARISH_LH_LL"]["stop_before_tp1"],
            1,
        )
        self.assertEqual(
            diagnostic["by_feature"]["structure_1h"]["BULLISH_HH_HL"]["tp1_reached"],
            1,
        )
        self.assertEqual(
            diagnostic["by_feature"]["legacy_signal"]["BULLISH_SPRING_RECLAIM_FOLLOWTHROUGH"]["stop_before_tp1"],
            1,
        )
        self.assertEqual(
            diagnostic["field_semantics"]["legacy_signal"].startswith("Legacy baseline"),
            True,
        )
        self.assertEqual(
            diagnostic["by_segment"]["legacy_readiness_x_flow_alignment"][
                "EARLY_ENTRY_READY|OPPOSITION_MAJORITY"
            ],
            {
                "stop_before_tp1": 1,
                "tp1_reached": 0,
                "unresolved_or_ambiguous_excluded": 1,
                "resolved_count": 1,
                "stop_rate_pct": 100.0,
                "stop_rate_wilson_95_ci_lower_pct": 20.65,
                "stop_rate_wilson_95_ci_upper_pct": 100.0,
                "sample_size_tier": "VERY_SMALL",
                "small_sample_flag": True,
            },
        )
        self.assertEqual(
            diagnostic["by_segment"]["legacy_readiness_x_flow_alignment"][
                "EARLY_ENTRY_READY|MIXED"
            ]["tp1_reached"],
            1,
        )
        self.assertEqual(
            diagnostic["numeric_by_outcome"]["risk_reward_1"]["stop_before_tp1"]["median"],
            1.8,
        )
        self.assertEqual(
            diagnostic["numeric_by_outcome"]["risk_reward_1"]["tp1_reached"]["median"],
            2.6,
        )
        self.assertEqual(result["verified_fill_count"], 0)

    def test_long_execution_audit_excludes_candidate_bar_and_tracks_tp2(self):
        rows = [
            self.row("2026-12-20T10:00:00+00:00", open_=102, high=104, low=101.5, close=103,
                     plan=self.long_plan()),
            self.row("2026-12-20T10:15:00+00:00", open_=103, high=105, low=100.5, close=102),
            self.row("2026-12-20T10:30:00+00:00", open_=102, high=111, low=101, close=110),
            self.row("2026-12-20T10:45:00+00:00", open_=110, high=116, low=109, close=115),
        ]
        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(rows, 8)
        case = result["cases"][0]
        self.assertEqual(case["outcome"], "TP2_REACHED_AFTER_TP1")
        self.assertEqual(case["bars_to_entry"], 1)
        self.assertEqual(case["estimated_fill_price"], 101.0)
        self.assertEqual(case["entry_time_utc"], "2026-12-20T10:15:00+00:00")
        self.assertEqual(result["verified_fill_count"], 0)
        self.assertEqual(rows[0]["entry_decision_execution_audit_status"], "TP2_REACHED_AFTER_TP1")

    def test_entry_zone_touch_open_at_replay_end_is_not_reported_as_filled(self):
        rows = [
            self.row("2026-12-20T10:00:00+00:00", open_=102, high=104, low=101.5, close=103,
                     plan=self.long_plan()),
            self.row("2026-12-20T10:15:00+00:00", open_=103, high=105, low=100.5, close=102),
        ]

        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(rows, 2)
        case = result["cases"][0]

        self.assertEqual(
            case["outcome"],
            "ENTRY_ZONE_TOUCHED_ESTIMATED_OPEN_AT_REPLAY_END",
        )
        self.assertIsNotNone(case["estimated_fill_price"])
        self.assertFalse(case["verified_fill"])
        self.assertEqual(result["estimated_entry_zone_touched_count"], 1)
        self.assertEqual(result["verified_fill_count"], 0)


    def test_entry_stop_and_tp1_in_same_candle_is_ambiguous(self):
        rows = [
            self.row("2026-12-20T10:00:00+00:00", open_=102, high=104, low=101.5, close=103,
                     plan=self.long_plan()),
            self.row("2026-12-20T10:15:00+00:00", open_=100, high=111, low=94, close=105),
        ]
        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(rows, 8)
        self.assertEqual(result["cases"][0]["outcome"], "ENTRY_STOP_TP1_SAME_CANDLE_AMBIGUOUS")
        self.assertEqual(result["estimated_entry_zone_touched_count"], 1)

    def test_long_stop_before_tp1_is_counted_only_after_estimated_entry_touch(self):
        rows = [
            self.row("2026-12-20T10:00:00+00:00", open_=102, high=104, low=101.5, close=103,
                     plan=self.long_plan()),
            self.row("2026-12-20T10:15:00+00:00", open_=102, high=103, low=100, close=101),
            self.row("2026-12-20T10:30:00+00:00", open_=101, high=105, low=94, close=96),
        ]
        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(rows, 8)
        self.assertEqual(result["cases"][0]["outcome"], "STOP_BEFORE_TP1")
        self.assertEqual(result["cases"][0]["bars_to_outcome"], 2)

    def test_short_execution_audit_uses_short_entry_and_target_geometry(self):
        plan = {
            "setup_id": "SETUP-SHORT", "side": "SHORT", "source_code": "REVERSAL_CONFIRMED",
            "entry_authority": "V2_ENTRY_CANDIDATE", "structural_ready": True,
            "entry_min": 99.0, "entry_max": 101.0, "stop_loss": 105.0,
            "take_profit_1": 90.0, "take_profit_2": 85.0,
        }
        rows = [
            self.row("2026-12-20T10:00:00+00:00", open_=98, high=99, low=96, close=98,
                     plan=plan, setup_id="SETUP-SHORT"),
            self.row("2026-12-20T10:15:00+00:00", open_=98, high=99.5, low=95, close=97),
            self.row("2026-12-20T10:30:00+00:00", open_=97, high=98, low=89, close=91),
            self.row("2026-12-20T10:45:00+00:00", open_=91, high=92, low=84, close=85),
        ]
        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(rows, 8)
        case = result["cases"][0]
        self.assertEqual(case["outcome"], "TP2_REACHED_AFTER_TP1")
        self.assertEqual(case["estimated_fill_price"], 99.0)

    def test_entry_zone_not_touched_and_invalid_plan_are_not_misreported_as_fills(self):
        plan = self.long_plan()
        rows = [
            self.row("2026-12-20T10:00:00+00:00", open_=102, high=104, low=101.5, close=103,
                     plan=plan),
            self.row("2026-12-20T10:15:00+00:00", open_=104, high=106, low=102, close=105),
            self.row("2026-12-20T10:30:00+00:00", open_=105, high=107, low=102, close=106),
        ]
        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(rows, 2)
        self.assertEqual(result["cases"][0]["outcome"], "ENTRY_ZONE_NOT_TOUCHED_WITHIN_HORIZON")
        invalid_rows = [
            self.row("2026-12-20T10:00:00+00:00", open_=102, high=104, low=101.5, close=103,
                     plan={**plan, "stop_loss": 100.5}),
        ]
        invalid = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(invalid_rows, 2)
        self.assertEqual(invalid["cases"][0]["outcome"], "INVALID_OR_INCOMPLETE_ENTRY_PLAN")
        self.assertEqual(invalid["verified_fill_count"], 0)



    def test_cohort_breakdowns_separate_source_side_and_exclude_ambiguous_outcomes_from_rates(self):
        long_plan_1 = {**self.long_plan(), "source_code": "REVERSAL_EARLY"}
        long_plan_2 = {
            **self.long_plan(), "setup_id": "SETUP-LONG-2",
            "source_code": "REVERSAL_EARLY",
        }
        short_plan = {
            "setup_id": "SETUP-SHORT-3", "side": "SHORT",
            "source_code": "REVERSAL_CONFIRMED",
            "entry_authority": "V2_ENTRY_CANDIDATE", "structural_ready": True,
            "entry_min": 99.0, "entry_max": 101.0, "stop_loss": 105.0,
            "take_profit_1": 90.0, "take_profit_2": 85.0,
        }
        rows = [
            self.row("2026-12-20T10:00:00+00:00", open_=102, high=104, low=101.5, close=103,
                     plan=long_plan_1, setup_id="SETUP-LONG-1"),
            self.row("2026-12-20T10:15:00+00:00", open_=102, high=103, low=100, close=101),
            self.row("2026-12-20T10:30:00+00:00", open_=110, high=116, low=109, close=115),
            self.row("2026-12-20T11:00:00+00:00", open_=102, high=104, low=101.5, close=103,
                     plan=long_plan_2, setup_id="SETUP-LONG-2"),
            self.row("2026-12-20T11:15:00+00:00", open_=102, high=103, low=100, close=101),
            self.row("2026-12-20T11:30:00+00:00", open_=101, high=105, low=94, close=96),
            self.row("2026-12-20T12:00:00+00:00", open_=100, high=102, low=99, close=101,
                     plan=short_plan, setup_id="SETUP-SHORT-3"),
            self.row("2026-12-20T12:15:00+00:00", open_=100, high=106, low=99, close=101),
        ]
        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(rows, 8)
        cohorts = result["cohort_breakdowns"]
        early = cohorts["by_source"]["REVERSAL_EARLY"]
        self.assertEqual(early["case_count"], 2)
        self.assertEqual(early["resolved_directional_outcome_count"], 2)
        self.assertEqual(early["tp1_reached_count"], 1)
        self.assertEqual(early["stop_before_tp1_count"], 1)
        self.assertEqual(early["rates_pct"]["tp1_reached_rate_of_resolved_outcomes"], 50.0)
        self.assertEqual(early["rates_pct"]["stop_before_tp1_rate_of_resolved_outcomes"], 50.0)
        confirmed = cohorts["by_source"]["REVERSAL_CONFIRMED"]
        self.assertEqual(confirmed["ambiguous_count"], 1)
        self.assertEqual(confirmed["resolved_directional_outcome_count"], 0)
        self.assertIsNone(confirmed["rates_pct"]["tp1_reached_rate_of_resolved_outcomes"])
        self.assertEqual(cohorts["by_source_side"]["REVERSAL_EARLY|LONG"]["case_count"], 2)
        self.assertEqual(cohorts["by_side"]["SHORT"]["ambiguous_count"], 1)


    def test_tp1_reached_with_tp2_unresolved_at_replay_end_counts_as_tp1(self):
        plan = {**self.long_plan(), "setup_id": "SETUP-TP1-UNRESOLVED"}
        rows = [
            self.row(
                "2026-12-20T10:00:00+00:00", open_=100, high=103, low=99.5, close=101,
                plan=plan, setup_id="SETUP-TP1-UNRESOLVED",
            ),
            self.row("2026-12-20T10:15:00+00:00", open_=100, high=105, low=99.5, close=103),
            self.row("2026-12-20T10:30:00+00:00", open_=105, high=111, low=102, close=110),
        ]
        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(rows, 4)
        case = result["cases"][0]
        self.assertEqual(case["outcome"], "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END")
        early = result["cohort_breakdowns"]["by_source"]["REVERSAL_EARLY"]
        self.assertEqual(early["tp1_reached_count"], 1)
        self.assertEqual(early["resolved_directional_outcome_count"], 1)
        self.assertEqual(early["rates_pct"]["tp1_reached_rate_of_resolved_outcomes"], 100.0)
        self.assertEqual(early["unresolved_after_touch_count"], 1)

    def test_1m_execution_audit_uses_only_post_signal_minutes_and_refines_15m_ambiguity(self):
        plan = self.long_plan()
        origin_ms = int(APP.datetime.fromisoformat("2026-12-20T10:00:00+00:00").timestamp() * 1000)
        timeline = [
            {
                **self.row("2026-12-20T10:00:00+00:00", open_=102, high=111, low=94, close=105,
                           plan=plan),
                "close_time_ms": origin_ms,
            }
        ]
        def minute(offset, open_, high, low, close):
            close_ms = origin_ms + offset * 60_000
            return {
                "open_time_ms": close_ms - 59_999,
                "close_time_ms": close_ms,
                "open": open_, "high": high, "low": low, "close": close,
            }
        execution = [
            minute(1, 102, 104, 102, 103),  # no Entry touch
            minute(2, 103, 104, 98.5, 101),  # Entry zone and far edge
            minute(3, 101, 111, 100, 110),  # TP1
            minute(4, 110, 116, 109, 115),  # TP2
        ]
        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(
            timeline, 32, execution_candles=execution,
            execution_window_end_ms=origin_ms + 4 * 60_000,
        )
        case = result["cases"][0]
        self.assertEqual(result["model"], "CLOSED_1M_OHLC_TOUCH_PROXY_NOT_VERIFIED_ORDER_FILL")
        self.assertEqual(case["execution_timeframe"], "1m")
        self.assertEqual(case["outcome"], "TP2_REACHED_AFTER_TP1")
        self.assertEqual(case["bars_to_entry"], 2)
        self.assertEqual(case["entry_time_utc"], "2026-12-20T10:02:00.000+00:00")
        self.assertFalse(case["verified_fill"])
        self.assertEqual(case["entry_touch_mode"], "INTRABAR_ZONE_TOUCH")
        self.assertFalse(case["entry_open_inside_zone"])
        self.assertTrue(case["entry_far_edge_touched"])
        self.assertEqual(result["entry_intrabar_zone_touch_count"], 1)
        self.assertEqual(result["entry_far_edge_touched_count"], 1)
        self.assertEqual(result["verified_fill_count"], 0)

    def test_1m_entry_touch_audit_distinguishes_open_inside_zone_from_adverse_edge_touch(self):
        plan = {**self.long_plan(), "entry_min": 100.0, "entry_max": 102.0}
        origin_ms = int(APP.datetime.fromisoformat("2026-12-20T10:00:00+00:00").timestamp() * 1000)
        timeline = [{
            **self.row("2026-12-20T10:00:00+00:00", open_=101, high=103, low=100, close=101,
                       plan=plan),
            "close_time_ms": origin_ms,
        }]
        execution = [{
            "open_time_ms": origin_ms + 1,
            "close_time_ms": origin_ms + 60_000,
            "open": 101.0, "high": 101.8, "low": 100.4, "close": 101.5,
        }]
        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(
            timeline, 2, execution_candles=execution,
            execution_window_end_ms=origin_ms + 60_000,
        )
        case = result["cases"][0]
        self.assertEqual(case["entry_touch_mode"], "OPEN_INSIDE_ENTRY_ZONE")
        self.assertTrue(case["entry_open_inside_zone"])
        self.assertFalse(case["entry_far_edge_touched"])
        self.assertEqual(result["entry_open_inside_zone_count"], 1)
        self.assertEqual(result["entry_far_edge_touched_count"], 0)
        self.assertEqual(result["entry_zone_touch_without_far_edge_count"], 1)
        self.assertEqual(result["entry_touch_mode_counts"]["OPEN_INSIDE_ENTRY_ZONE"], 1)

    def test_1m_execution_audit_stops_at_first_missing_minute_instead_of_using_later_prices(self):
        plan = self.long_plan()
        origin_ms = int(APP.datetime.fromisoformat("2026-12-20T10:00:00+00:00").timestamp() * 1000)
        timeline = [
            {
                **self.row("2026-12-20T10:00:00+00:00", open_=102, high=104, low=101.5, close=103,
                           plan=plan),
                "close_time_ms": origin_ms,
            }
        ]
        execution = [
            {
                "open_time_ms": origin_ms + 1,
                "close_time_ms": origin_ms + 60_000,
                "open": 102, "high": 103, "low": 100, "close": 101,
            },
            # Minute 2 is missing. The following TP1-looking candle must not be used.
            {
                "open_time_ms": origin_ms + 120_001,
                "close_time_ms": origin_ms + 180_000,
                "open": 101, "high": 111, "low": 100, "close": 110,
            },
        ]
        result = APP.HistoricalReplayEngine._simulate_v2_candidate_execution_audit(
            timeline, 32, execution_candles=execution,
            execution_window_end_ms=origin_ms + 180_000,
        )
        case = result["cases"][0]
        self.assertTrue(case["execution_data_gap"])
        self.assertEqual(case["outcome"], "EXECUTION_DATA_GAP_AFTER_ENTRY")
        self.assertEqual(case["bars_to_entry"], 1)
        self.assertFalse(case["verified_fill"])


    @staticmethod
    def delayed_case(candidate_ms=900_000, side="LONG"):
        return {
            "setup_id": "DELAYED-" + side,
            "side": side,
            "source": "REVERSAL_EARLY",
            "candidate_time_ms": candidate_ms,
            "candidate_time_utc": "2026-12-20T00:15:00+00:00",
            "candidate_price": 104.0,
            "candidate_candle_high": 105.0,
            "candidate_candle_low": 95.0,
            "candidate_candle_close": 104.0,
            "stop_loss": 88.0 if side == "LONG" else 112.0,
            "take_profit_1": 130.0 if side == "LONG" else 70.0,
            "candidate_context": {"sweep_extreme": 90.0 if side == "LONG" else 110.0},
        }

    @staticmethod
    def delayed_minute(stamp, open_, high, low, close):
        return {
            "time_ms": stamp,
            "time_utc": "2026-12-20T00:00:00+00:00",
            "replay_open": open_,
            "replay_high": high,
            "replay_low": low,
            "replay_close": close,
        }

    def test_delayed_pullback_requires_a_later_closed_15m_break_and_excludes_candidate_candle(self):
        candidate_ms = 900_000
        timeline = [
            {
                "close_time_ms": candidate_ms,
                "replay_high": 105.0, "replay_low": 95.0, "replay_close": 104.0,
            },
            {
                "close_time_ms": candidate_ms + 900_000,
                "replay_high": 106.0, "replay_low": 100.0, "replay_close": 104.5,
            },
            {
                "close_time_ms": candidate_ms + 1_800_000,
                "replay_high": 108.0, "replay_low": 100.0, "replay_close": 104.8,
            },
        ]
        result = APP.HistoricalReplayEngine._simulate_delayed_pullback_entry_research(
            [self.delayed_case()], timeline, [], max_forward_bars=1,
        )
        paths = result["cases_by_depth"]
        self.assertEqual(result["status"], "READY")
        self.assertEqual(
            paths["PULLBACK_25"][0]["outcome"],
            "NO_15M_CONFIRMATION_WITHIN_HORIZON",
        )
        self.assertIsNone(paths["PULLBACK_25"][0]["estimated_entry_price"])
        self.assertEqual(result["verified_fill_count"], 0)

    def test_delayed_pullback_compares_25_38_2_and_50_percent_after_confirmation(self):
        candidate_ms = 900_000
        confirmation_ms = candidate_ms + 900_000
        timeline = [
            {
                "close_time_ms": candidate_ms,
                "replay_high": 105.0, "replay_low": 95.0, "replay_close": 104.0,
            },
            {
                "close_time_ms": confirmation_ms,
                "replay_high": 112.0, "replay_low": 106.0, "replay_close": 110.0,
            },
        ]
        execution = []
        for minute in range(1, 16):
            stamp = candidate_ms + minute * 60_000
            if minute == 15:
                execution.append(self.delayed_minute(stamp, 108.0, 112.0, 107.0, 110.0))
            else:
                execution.append(self.delayed_minute(stamp, 104.0, 105.0, 103.0, 104.0))
        execution.extend([
            self.delayed_minute(confirmation_ms + 60_000, 111.0, 112.5, 110.5, 111.0),
            self.delayed_minute(confirmation_ms + 120_000, 111.0, 111.5, 106.4, 108.0),
            self.delayed_minute(confirmation_ms + 180_000, 108.0, 109.0, 103.5, 104.0),
            self.delayed_minute(confirmation_ms + 240_000, 104.0, 105.0, 100.9, 102.0),
        ])
        result = APP.HistoricalReplayEngine._simulate_delayed_pullback_entry_research(
            [self.delayed_case()], timeline, execution,
            max_forward_bars=2, execution_window_end_ms=confirmation_ms + 240_000,
        )
        paths = result["cases_by_depth"]
        shallow = paths["PULLBACK_25"][0]
        middle = paths["PULLBACK_38P2"][0]
        deep = paths["PULLBACK_50"][0]
        self.assertEqual(shallow["outcome"], "NO_TP1_OR_STOP_BY_REPLAY_END")
        self.assertEqual(middle["outcome"], "NO_TP1_OR_STOP_BY_REPLAY_END")
        self.assertEqual(deep["outcome"], "NO_TP1_OR_STOP_BY_REPLAY_END")
        self.assertAlmostEqual(shallow["estimated_entry_price"], 106.875, places=3)
        self.assertAlmostEqual(middle["estimated_entry_price"], 103.905, places=3)
        self.assertAlmostEqual(deep["estimated_entry_price"], 101.25, places=3)
        self.assertEqual(shallow["entry_delay_minutes"], 17.0)
        self.assertEqual(middle["entry_delay_minutes"], 18.0)
        self.assertEqual(deep["entry_delay_minutes"], 19.0)
        self.assertGreaterEqual(shallow["max_adverse_excursion_r"], 0.0)
        self.assertEqual(result["verified_fill_count"], 0)


    def test_delayed_pullback_marks_entry_stop_tp1_same_1m_candle_ambiguous_for_both_sides(self):
        candidate_ms = 900_000
        confirmation_ms = candidate_ms + 900_000
        for side in ("LONG", "SHORT"):
            if side == "LONG":
                confirmation = {
                    "close_time_ms": confirmation_ms,
                    "replay_high": 112.0, "replay_low": 106.0, "replay_close": 110.0,
                }
                pre_confirmation_minutes = [
                    self.delayed_minute(
                        candidate_ms + minute * 60_000, 104.0, 105.0, 103.0, 104.0,
                    )
                    for minute in range(1, 15)
                ]
                confirmation_minute = self.delayed_minute(
                    confirmation_ms, 108.0, 112.0, 107.0, 110.0,
                )
                entry_stop_tp1_minute = self.delayed_minute(
                    confirmation_ms + 60_000, 110.0, 131.0, 87.0, 100.0,
                )
            else:
                confirmation = {
                    "close_time_ms": confirmation_ms,
                    "replay_high": 94.0, "replay_low": 88.0, "replay_close": 90.0,
                }
                pre_confirmation_minutes = [
                    self.delayed_minute(
                        candidate_ms + minute * 60_000, 100.0, 104.0, 96.0, 100.0,
                    )
                    for minute in range(1, 15)
                ]
                confirmation_minute = self.delayed_minute(
                    confirmation_ms, 95.0, 96.0, 88.0, 90.0,
                )
                entry_stop_tp1_minute = self.delayed_minute(
                    confirmation_ms + 60_000, 100.0, 113.0, 69.0, 90.0,
                )

            timeline = [
                {
                    "close_time_ms": candidate_ms,
                    "replay_high": 105.0, "replay_low": 95.0, "replay_close": 104.0,
                },
                confirmation,
            ]
            execution = (
                pre_confirmation_minutes
                + [confirmation_minute, entry_stop_tp1_minute]
            )
            result = APP.HistoricalReplayEngine._simulate_delayed_pullback_entry_research(
                [self.delayed_case(candidate_ms=candidate_ms, side=side)],
                timeline,
                execution,
                max_forward_bars=2,
                execution_window_end_ms=confirmation_ms + 60_000,
            )
            self.assertEqual(result["verified_fill_count"], 0)
            for depth_key in ("PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50"):
                path = result["cases_by_depth"][depth_key][0]
                self.assertEqual(
                    path["outcome"],
                    "ENTRY_STOP_TP1_SAME_1M_CANDLE_AMBIGUOUS",
                    msg=f"{side} {depth_key}",
                )
                self.assertIsNotNone(path["estimated_entry_price"])

    def test_delayed_pullback_mae_excludes_uncertain_entry_touch_candle_wick(self):
        candidate_ms = 900_000
        confirmation_ms = candidate_ms + 900_000
        timeline = [
            {
                "close_time_ms": candidate_ms,
                "replay_high": 105.0, "replay_low": 95.0, "replay_close": 104.0,
            },
            {
                "close_time_ms": confirmation_ms,
                "replay_high": 112.0, "replay_low": 106.0, "replay_close": 110.0,
            },
        ]
        execution = []
        for minute in range(1, 16):
            stamp = candidate_ms + minute * 60_000
            if minute == 15:
                execution.append(self.delayed_minute(stamp, 108.0, 112.0, 107.0, 110.0))
            else:
                execution.append(self.delayed_minute(stamp, 104.0, 105.0, 103.0, 104.0))
        execution.extend([
            self.delayed_minute(confirmation_ms + 60_000, 111.0, 112.5, 110.5, 111.0),
            self.delayed_minute(confirmation_ms + 120_000, 111.0, 111.5, 90.0, 106.0),
            self.delayed_minute(confirmation_ms + 180_000, 108.0, 109.0, 106.5, 108.0),
        ])
        result = APP.HistoricalReplayEngine._simulate_delayed_pullback_entry_research(
            [self.delayed_case()], timeline, execution,
            max_forward_bars=2, execution_window_end_ms=confirmation_ms + 180_000,
        )
        path = result["cases_by_depth"]["PULLBACK_25"][0]
        self.assertEqual(path["outcome"], "NO_TP1_OR_STOP_BY_REPLAY_END")
        self.assertAlmostEqual(path["estimated_entry_price"], 106.875, places=3)
        self.assertAlmostEqual(path["entry_bar_adverse_excursion_proxy"], 16.875, places=3)
        self.assertAlmostEqual(path["max_adverse_excursion"], 0.375, places=3)
        self.assertLess(path["max_adverse_excursion_r"], 0.03)
        self.assertEqual(path["post_entry_observation_bars"], 1)
        self.assertIsNone(path["max_adverse_excursion_after_15m_r"])
        self.assertEqual(result["verified_fill_count"], 0)

    def test_delayed_pullback_exports_searchable_fields_to_candidate_csv_row(self):
        candidate_ms = 900_000
        confirmation_ms = candidate_ms + 900_000
        timeline = [
            {
                "close_time_ms": candidate_ms,
                "replay_high": 105.0, "replay_low": 95.0, "replay_close": 104.0,
            },
            {
                "close_time_ms": confirmation_ms,
                "replay_high": 108.0, "replay_low": 100.0, "replay_close": 104.8,
            },
        ]
        execution = [
            self.delayed_minute(candidate_ms + minute * 60_000, 104.0, 105.0, 103.0, 104.0)
            for minute in range(1, 16)
        ]
        result = APP.HistoricalReplayEngine._simulate_delayed_pullback_entry_research(
            [self.delayed_case()], timeline, execution,
            max_forward_bars=1, execution_window_end_ms=confirmation_ms,
        )
        self.assertIn("entry_decision_delayed_pullback_research_json", timeline[0])
        payload = json.loads(timeline[0]["entry_decision_delayed_pullback_research_json"])
        self.assertIn("PULLBACK_25", payload)
        self.assertIn("entry_decision_delayed_pullback_25_outcome", timeline[0])
        self.assertEqual(result["verified_fill_count"], 0)

    def test_delayed_pullback_is_invalidated_when_stop_is_touched_before_confirmation(self):
        candidate_ms = 900_000
        confirmation_ms = candidate_ms + 900_000
        timeline = [
            {
                "close_time_ms": candidate_ms,
                "replay_high": 105.0, "replay_low": 95.0, "replay_close": 104.0,
            },
            {
                "close_time_ms": confirmation_ms,
                "replay_high": 112.0, "replay_low": 106.0, "replay_close": 110.0,
            },
        ]
        execution = []
        for minute in range(1, 16):
            stamp = candidate_ms + minute * 60_000
            if minute == 4:
                execution.append(self.delayed_minute(stamp, 90.0, 91.0, 87.0, 89.0))
            elif minute == 15:
                execution.append(self.delayed_minute(stamp, 108.0, 112.0, 106.0, 110.0))
            else:
                execution.append(self.delayed_minute(stamp, 104.0, 105.0, 103.0, 104.0))
        result = APP.HistoricalReplayEngine._simulate_delayed_pullback_entry_research(
            [self.delayed_case()], timeline, execution,
            max_forward_bars=1, execution_window_end_ms=confirmation_ms,
        )
        for path in result["cases_by_depth"].values():
            self.assertEqual(path[0]["outcome"], "INVALIDATED_BEFORE_CONFIRMATION")
            self.assertIsNone(path[0]["estimated_entry_price"])


    def test_delayed_pullback_audits_excluded_setups_against_baseline_outcomes(self):
        candidate_ms = 900_000
        long_case = self.delayed_case(candidate_ms=candidate_ms, side="LONG")
        long_case["outcome"] = "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON"
        short_case = self.delayed_case(candidate_ms=candidate_ms, side="SHORT")
        short_case["outcome"] = "STOP_BEFORE_TP1"
        timeline = [
            {
                "close_time_ms": candidate_ms,
                "replay_high": 105.0, "replay_low": 95.0, "replay_close": 104.0,
            },
            {
                "close_time_ms": candidate_ms + 900_000,
                "replay_high": 106.0, "replay_low": 100.0, "replay_close": 104.5,
            },
        ]
        result = APP.HistoricalReplayEngine._simulate_delayed_pullback_entry_research(
            [long_case, short_case], timeline, [], max_forward_bars=1,
        )
        for depth_key in ("PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50"):
            depth = result["pullback_depths"][depth_key]
            audit = depth["exclusion_cohort_audit"]
            no_confirmation = audit["by_exclusion_reason"]["NO_CONFIRMATION"]
            self.assertEqual(audit["entry_touched_count"], 0)
            self.assertEqual(audit["excluded_setup_count"], 2)
            self.assertEqual(audit["excluded_baseline_resolved_count"], 2)
            self.assertEqual(audit["excluded_baseline_stop_count"], 1)
            self.assertEqual(audit["excluded_baseline_tp1_count"], 1)
            self.assertEqual(audit["excluded_baseline_stop_rate_pct"], 50.0)
            self.assertEqual(no_confirmation["candidate_count"], 2)
            self.assertEqual(no_confirmation["baseline_stop_count"], 1)
            self.assertEqual(no_confirmation["baseline_tp1_count"], 1)
            self.assertEqual(no_confirmation["baseline_unresolved_count"], 0)
            self.assertEqual(audit["interpretation_policy"][:8], "Baseline")


class FourHourSwingHierarchyTests(unittest.TestCase):
    @staticmethod
    def _candles(values):
        interval_ms = 4 * 60 * 60 * 1000
        rows = []
        for index, close in enumerate(values):
            close = float(close)
            rows.append({
                "open": close,
                "high": close + 0.6,
                "low": close - 0.6,
                "close": close,
                "volume": 1.0,
                "close_time_ms": (index + 1) * interval_ms - 1,
            })
        return rows

    def test_pivot_is_not_visible_until_both_right_4h_candles_are_closed(self):
        rows = self._candles([
            100, 98, 96, 99, 103, 108, 116, 110, 104, 97, 88,
            92, 98, 103, 98, 92, 84, 90, 96, 101, 98, 94, 90,
        ])
        engine = APP.HistoricalReplayEngine
        before = engine._build_4h_multilayer_swing_map(rows[:8], APP.BTCAnalysisEngine)
        after = engine._build_4h_multilayer_swing_map(rows[:9], APP.BTCAnalysisEngine)
        before_ids = {item["swing_id"] for item in before.get("confirmed_turns", [])}
        after_by_id = {item["swing_id"]: item for item in after.get("confirmed_turns", [])}
        expected_id = f"4H:HIGH:{rows[6]['close_time_ms']}"
        self.assertNotIn(expected_id, before_ids)
        self.assertIn(expected_id, after_by_id)
        self.assertEqual(after_by_id[expected_id]["confirmed_at_ms"], rows[8]["close_time_ms"])
        self.assertEqual(after_by_id[expected_id]["confirmation_delay_4h_bars"], 2)

    def test_timeline_swing_fields_are_compact_and_event_keeps_full_record(self):
        swing = {
            "swing_id": "4H:LOW:1710000000000",
            "type": "LOW",
            "layer": "INTERMEDIATE",
            "role": "PULLBACK_LOW",
            "price": 62000.5,
            "pivot_time_ms": 1710000000000,
            "confirmed_at_ms": 1710028800000,
            "parent_major_swing_id": "4H:LOW:1709900000000",
            "excursion_atr_multiple": 2.25,
            "entry_authority": "NONE_DIAGNOSTIC_ONLY",
        }
        engine = APP.HistoricalReplayEngine
        fields = engine._four_hour_swing_timeline_fields({
            "status": "READY",
            "confirmed_major_count": 3,
            "confirmed_intermediate_count": 4,
            "confirmed_micro_count": 5,
            "active_major_swing_id": "4H:LOW:1709900000000",
            "active_major_direction": "BULLISH",
            "latest_pivot": swing,
            "confirmed_turns": [swing],
        })
        self.assertNotIn("structure_4h_swing_hierarchy_json", fields)
        self.assertEqual(fields["structure_4h_intermediate_swing_count"], 4)
        self.assertEqual(fields["structure_4h_latest_swing_id"], swing["swing_id"])
        self.assertIn("structure_4h_latest_intermediate_entry_candidate_id", fields)
        event = engine._build_4h_swing_confirmed_event(
            swing, "2024-03-09T08:15:00+00:00", 62100.0, 1710058500000,
        )
        self.assertEqual(event["event_type"], "4H_SWING_CONFIRMED")
        self.assertEqual(event["swing"], swing)
        self.assertEqual(event["swing"]["parent_major_swing_id"], swing["parent_major_swing_id"])
        self.assertEqual(event["detection_delay_minutes"], 495.0)

    def test_intermediate_swings_are_linked_to_the_latest_major_leg(self):
        rows = self._candles([
            100, 99, 98, 99, 100, 101, 100, 99, 98, 99,
            100, 101, 100, 99, 98, 99, 100, 101, 100, 99,
            98, 103, 115, 108, 102, 96, 90, 94, 98, 101,
            98, 94, 90, 93, 97, 101, 98, 94, 92, 96, 100,
        ])
        result = APP.HistoricalReplayEngine._build_4h_multilayer_swing_map(
            rows, APP.BTCAnalysisEngine,
        )
        turns = result.get("confirmed_turns") or []
        intermediates = [item for item in turns if item.get("layer") == "INTERMEDIATE"]
        majors = [item for item in turns if item.get("layer") == "MAJOR"]
        self.assertEqual(result["status"], "READY")
        self.assertGreaterEqual(len(majors), 1)
        self.assertGreaterEqual(len(intermediates), 1)
        self.assertTrue(any(item.get("parent_major_swing_id") for item in intermediates))
        self.assertTrue(all(item.get("entry_authority") == "NONE_DIAGNOSTIC_ONLY" for item in turns))
        for item in intermediates:
            expected_candidate = item.get("role") in ("PULLBACK_LOW", "PULLBACK_HIGH")
            self.assertEqual(item.get("intermediate_entry_candidate_eligible"), expected_candidate)
            if expected_candidate:
                self.assertIn(item.get("intermediate_entry_candidate_side"), ("LONG", "SHORT"))
        candidate = result.get("latest_intermediate_entry_candidate")
        latest_intermediate = result.get("latest_intermediate")
        if candidate:
            self.assertTrue(candidate.get("intermediate_entry_candidate_eligible"))
            self.assertEqual(candidate.get("parent_major_swing_id"), result.get("active_major_swing_id"))
            self.assertEqual(candidate.get("context_status"), "ACTIVE_PULLBACK_CONTEXT")
            self.assertEqual(candidate.get("swing_id"), latest_intermediate.get("swing_id"))
        elif latest_intermediate:
            self.assertFalse(
                latest_intermediate.get("intermediate_entry_candidate_eligible")
                and latest_intermediate.get("parent_major_swing_id") == result.get("active_major_swing_id")
            )
        self.assertIn(result["active_major_direction"], ("BULLISH", "BEARISH"))
        self.assertEqual(result["active_major_leg_direction"], result["active_major_direction"])


    @staticmethod
    def _fixed_pivot_engine(high_pivots, low_pivots, atr=1000.0):
        class FixedPivotEngine:
            @staticmethod
            def _confirmed_swings(rows, left=2, right=2):
                return (
                    [{"index": index, "price": price} for index, price in high_pivots],
                    [{"index": index, "price": price} for index, price in low_pivots],
                )

            @staticmethod
            def _atr(rows):
                return atr

        return FixedPivotEngine

    @staticmethod
    def _fixed_pivot_rows(count=22, override_closes=None):
        interval_ms = 4 * 60 * 60 * 1000
        override_closes = override_closes or {}
        rows = []
        for index in range(count):
            close = float(override_closes.get(index, 53000.0))
            rows.append({
                "open": close,
                "high": close + 500.0,
                "low": close - 500.0,
                "close": close,
                "volume": 1.0,
                "close_time_ms": (index + 1) * interval_ms - 1,
            })
        return rows

    def test_close_break_below_active_major_low_forces_major_structure_break(self):
        # The lower low is only 3 ATR from the immediately previous swing,
        # below the ordinary 4 ATR Major threshold, but it closes below the
        # active Major Low anchor. It must invalidate the old bullish anchor.
        rows = self._fixed_pivot_rows(override_closes={15: 49500.0})
        engine_cls = self._fixed_pivot_engine(
            high_pivots=[(6, 56000.0), (12, 52000.0)],
            low_pivots=[(3, 50800.0), (9, 50000.0), (15, 49000.0)],
        )

        result = APP.HistoricalReplayEngine._build_4h_multilayer_swing_map(
            rows, engine_cls,
        )
        turns = {item["index"]: item for item in result["confirmed_turns"]}
        broken = turns[15]

        self.assertEqual(result["status"], "READY")
        self.assertEqual(broken["excursion_atr_multiple"], 3.0)
        self.assertEqual(broken["layer"], "MAJOR")
        self.assertEqual(broken["layer_reason"], "MAJOR_ANCHOR_CLOSE_BREAK")
        self.assertEqual(broken["role"], "MAJOR_STRUCTURE_BREAK_LOW")
        self.assertEqual(broken["major_anchor_breach_state"], "CONFIRMED_CLOSE_BREAK")
        self.assertEqual(broken["major_anchor_price"], 50000.0)
        self.assertEqual(broken["structure_break_bias"], "BEARISH")
        self.assertEqual(broken["parent_major_swing_id"], turns[9]["swing_id"])
        self.assertFalse(broken["intermediate_entry_candidate_eligible"])
        self.assertEqual(result["major_structure_break_count"], 1)
        self.assertEqual(result["active_major_swing_id"], broken["swing_id"])
        self.assertEqual(result["active_major_leg_direction"], "BULLISH")

    def test_wick_only_break_below_major_anchor_is_sweep_not_pullback_entry(self):
        # The pivot wick penetrates the old Major Low, but the 4H close
        # reclaims the anchor. Keep the parent Major intact and suppress the
        # Intermediate Long pullback reference.
        rows = self._fixed_pivot_rows(override_closes={15: 50500.0})
        engine_cls = self._fixed_pivot_engine(
            high_pivots=[(6, 56000.0), (12, 52000.0)],
            low_pivots=[(3, 50800.0), (9, 50000.0), (15, 49000.0)],
        )

        result = APP.HistoricalReplayEngine._build_4h_multilayer_swing_map(
            rows, engine_cls,
        )
        turns = {item["index"]: item for item in result["confirmed_turns"]}
        swept = turns[15]

        self.assertEqual(swept["layer"], "INTERMEDIATE")
        self.assertEqual(swept["role"], "SWEEP_BELOW_MAJOR_ANCHOR")
        self.assertEqual(swept["major_anchor_breach_state"], "WICK_ONLY_SWEEP")
        self.assertFalse(swept["intermediate_entry_candidate_eligible"])
        self.assertEqual(swept["intermediate_entry_candidate_reason"], "MAJOR_ANCHOR_BREACH_NOT_PULLBACK")
        self.assertEqual(result["major_structure_break_count"], 0)
        self.assertEqual(result["major_anchor_sweep_count"], 1)
        self.assertEqual(result["active_major_swing_id"], turns[9]["swing_id"])

    def test_close_break_above_active_major_high_forces_major_structure_break(self):
        # Symmetric bearish-anchor test: a higher high closing above the
        # active Major High must flip the structural reference even below 4 ATR.
        rows = self._fixed_pivot_rows(override_closes={12: 56500.0})
        engine_cls = self._fixed_pivot_engine(
            high_pivots=[(6, 56000.0), (12, 57000.0)],
            low_pivots=[(3, 50000.0), (9, 54000.0)],
        )

        result = APP.HistoricalReplayEngine._build_4h_multilayer_swing_map(
            rows, engine_cls,
        )
        turns = {item["index"]: item for item in result["confirmed_turns"]}
        broken = turns[12]

        self.assertEqual(broken["excursion_atr_multiple"], 3.0)
        self.assertEqual(broken["layer"], "MAJOR")
        self.assertEqual(broken["role"], "MAJOR_STRUCTURE_BREAK_HIGH")
        self.assertEqual(broken["major_anchor_breach_state"], "CONFIRMED_CLOSE_BREAK")
        self.assertEqual(broken["structure_break_bias"], "BULLISH")
        self.assertEqual(result["major_structure_break_count"], 1)
        self.assertEqual(result["active_major_swing_id"], broken["swing_id"])
        self.assertEqual(result["active_major_leg_direction"], "BEARISH")


class ReplayChartPricePathAuditTests(unittest.TestCase):
    def test_entry_quality_audit_separates_major_roles_and_intermediate_context(self):
        base = 1_800_200_000_000
        cases = [
            {
                "setup_id": "TURN-1", "source": "REVERSAL_EARLY", "side": "LONG",
                "entry_time_ms": base + 180_000, "path_first_event": "TP1",
                "path_status": "COMPLETE_1M_PATH", "path_complete": True,
                "mfe_r_to_first_event": 1.5, "mae_r_to_first_event": 0.3,
                "outcome": "TP2_REACHED_AFTER_TP1",
            },
            {
                "setup_id": "BREAK-1", "source": "REVERSAL_EARLY", "side": "SHORT",
                "entry_time_ms": base + 180_000, "path_first_event": "STOP",
                "path_status": "COMPLETE_1M_PATH", "path_complete": True,
                "mfe_r_to_first_event": 0.2, "mae_r_to_first_event": 1.1,
                "outcome": "STOP_BEFORE_TP1",
            },
            {
                "setup_id": "TREND-SAME", "source": "TREND", "side": "LONG",
                "entry_time_ms": base + 180_000, "path_first_event": "NO_SL_TP1_TOUCH_IN_OBSERVED_PATH",
                "path_status": "COMPLETE_1M_PATH", "path_complete": True,
                "mfe_r_to_first_event": 0.8, "mae_r_to_first_event": 0.4,
                "outcome": "ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL_WITHIN_HORIZON",
            },
            {
                "setup_id": "TREND-OPPOSITE", "source": "TREND", "side": "SHORT",
                "entry_time_ms": base + 180_000, "path_first_event": "STOP",
                "path_status": "COMPLETE_1M_PATH", "path_complete": True,
                "mfe_r_to_first_event": 0.1, "mae_r_to_first_event": 1.0,
                "outcome": "STOP_BEFORE_TP1",
            },
            {
                "setup_id": "TREND-NONE", "source": "TREND", "side": "LONG",
                "entry_time_ms": base + 900_000, "path_first_event": "TP1",
                "path_status": "COMPLETE_1M_PATH", "path_complete": True,
                "mfe_r_to_first_event": 1.1, "mae_r_to_first_event": 0.2,
                "outcome": "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
            },
        ]
        scorecard = {
            "major_extreme_count": 2, "coverage_pct": 100,
            "extremes": [
                {
                    "match_status": "MATCHED", "matched_setup_id": "TURN-1",
                    "swing_id": "MAJOR-TURN", "role": "MAJOR_TURN_LOW",
                    "pivot_time_ms": base, "pivot_price": 100, "entry_distance_atr": 0.4,
                    "entry_timing_relation": "ENTRY_BEFORE_PIVOT",
                },
                {
                    "match_status": "MATCHED", "matched_setup_id": "BREAK-1",
                    "swing_id": "MAJOR-BREAK", "role": "MAJOR_STRUCTURE_BREAK_HIGH",
                    "pivot_time_ms": base, "pivot_price": 110, "entry_distance_atr": 0.7,
                    "entry_timing_relation": "ENTRY_AFTER_PIVOT_CONFIRMATION",
                },
            ],
        }
        intermediate = {
            "candidates": [{
                "swing_id": "INT-LONG", "side": "LONG", "status": "RETEST_CONFIRMED",
                "confirmed_at_ms": base + 60_000,
                "first_active_time_utc": datetime.fromtimestamp((base + 120_000) / 1000, timezone.utc).isoformat(),
                "last_active_time_utc": datetime.fromtimestamp((base + 300_000) / 1000, timezone.utc).isoformat(),
                "parent_major_swing_id": "MAJOR-ANCHOR",
            }],
        }
        audit = APP.HistoricalReplayEngine._build_replay_entry_quality_cohort_audit(
            cases, scorecard, intermediate,
        )
        self.assertEqual(audit["by_major_context"]["MAJOR_TURN"]["case_count"], 1)
        self.assertEqual(audit["by_major_context"]["MAJOR_STRUCTURE_BREAK"]["case_count"], 1)
        self.assertEqual(audit["by_major_context"]["UNMATCHED"]["case_count"], 3)
        self.assertEqual(cases[2]["intermediate_context_status"], "TREND_ENTRY_WITH_SAME_SIDE_INTERMEDIATE_CONTEXT")
        self.assertEqual(cases[3]["intermediate_context_status"], "TREND_ENTRY_DURING_OPPOSITE_SIDE_INTERMEDIATE_CONTEXT")
        self.assertEqual(cases[4]["intermediate_context_status"], "TREND_ENTRY_WITHOUT_ACTIVE_INTERMEDIATE_CONTEXT")
        self.assertEqual(audit["intermediate_pullback"]["trend_entry_same_side_context_match_count"], 1)
        self.assertEqual(audit["intermediate_pullback"]["trend_entry_opposite_side_context_count"], 1)
        self.assertEqual(audit["intermediate_pullback"]["trend_entry_without_active_context_count"], 1)
        self.assertEqual(audit["by_entry_module"]["REVERSAL_EARLY"]["tp1_first_rate_pct_of_resolved"], 50.0)
        self.assertFalse(audit["decision_engine_v2_changed"])

    def test_price_path_excludes_entry_candle_and_measures_mfe_mae_to_first_event(self):
        entry_ms = 1_800_000_000_000
        timeline = [{
            "entry_decision_candidate_setup_id": "SETUP-1",
            "entry_decision_candidate_setup_is_new": True,
        }]
        execution = {"cases": [{
            "setup_id": "SETUP-1", "side": "LONG", "source": "REVERSAL_EARLY",
            "candidate_time_ms": entry_ms - 900_000, "candidate_price": 99,
            "entry_time_ms": entry_ms,
            "entry_time_utc": datetime.fromtimestamp(entry_ms / 1000, timezone.utc).isoformat(),
            "estimated_fill_price": 100, "stop_loss": 95, "take_profit_1": 110,
            "take_profit_2": 120, "outcome": "TP2_REACHED_AFTER_TP1",
        }]}
        minute_candles = [
            {"close_time_ms": entry_ms, "open": 100, "high": 125, "low": 80, "close": 100},
            {"close_time_ms": entry_ms + 60_000, "open": 100, "high": 103, "low": 98, "close": 102},
            {"close_time_ms": entry_ms + 120_000, "open": 102, "high": 111, "low": 99, "close": 110},
            {"close_time_ms": entry_ms + 180_000, "open": 110, "high": 112, "low": 108, "close": 111},
        ]
        audit, chart = APP.HistoricalReplayEngine._build_replay_chart_price_path_audit(
            timeline, execution, execution_candles_1m=minute_candles,
            candles_15m=[], candles_4h=[], swing_events=[], system_events=[],
            start_ms=entry_ms - 3_600_000, end_ms=entry_ms + 3_600_000,
            major_extreme_scorecard={}, path_horizon_minutes=180,
        )
        case = execution["cases"][0]
        self.assertEqual(case["price_path_status"], "PARTIAL_1M_PATH")
        self.assertTrue(case["price_path_entry_candle_excluded"])
        self.assertEqual(case["price_path_observed_bars"], 3)
        self.assertEqual(case["price_path_first_event"], "TP1")
        self.assertAlmostEqual(case["price_path_mfe_r_to_first_event"], 2.2)
        self.assertAlmostEqual(case["price_path_mae_r_to_first_event"], 0.4)
        self.assertTrue(case["price_path_first_event_matches_execution_audit"])
        self.assertEqual(timeline[0]["entry_decision_price_path_first_event"], "TP1")
        self.assertEqual(audit["measured_path_count"], 1)
        self.assertEqual(chart["version"], "CHART_REPLAY_VIEW_1.0")

    def test_price_path_does_not_guess_order_when_sl_and_tp1_share_a_minute(self):
        entry_ms = 1_800_100_000_000
        execution = {"cases": [{
            "setup_id": "AMB-1", "side": "LONG", "source": "REVERSAL_EARLY",
            "candidate_time_ms": entry_ms - 900_000, "candidate_price": 100,
            "entry_time_ms": entry_ms,
            "entry_time_utc": datetime.fromtimestamp(entry_ms / 1000, timezone.utc).isoformat(),
            "estimated_fill_price": 100, "stop_loss": 95, "take_profit_1": 110,
            "take_profit_2": 115, "outcome": "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        }]}
        minute_candles = [
            {"close_time_ms": entry_ms + 60_000, "open": 100, "high": 112, "low": 94, "close": 101},
        ]
        audit, _chart = APP.HistoricalReplayEngine._build_replay_chart_price_path_audit(
            [], execution, execution_candles_1m=minute_candles,
            candles_15m=[], candles_4h=[], swing_events=[], system_events=[],
            start_ms=entry_ms - 1, end_ms=entry_ms + 600_000,
            major_extreme_scorecard={}, path_horizon_minutes=60,
        )
        case = execution["cases"][0]
        self.assertEqual(case["price_path_first_event"], "STOP_AND_TP1_SAME_CANDLE_AMBIGUOUS")
        self.assertIsNone(case["price_path_first_event_matches_execution_audit"])
        self.assertEqual(audit["first_event_counts"]["STOP_AND_TP1_SAME_CANDLE_AMBIGUOUS"], 1)

    def test_chart_builder_includes_all_event_groups_and_entry_case_windows(self):
        entry_ms = 1_800_200_000_000
        cases = [
            {
                "setup_id": "CASE-LONG", "side": "LONG", "source": "REVERSAL_EARLY",
                "candidate_time_ms": entry_ms - 900_000, "candidate_price": 100.0,
                "entry_time_ms": entry_ms, "estimated_fill_price": 100.0,
                "stop_loss": 95.0, "take_profit_1": 110.0, "take_profit_2": 115.0,
                "outcome": "ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL_WITHIN_HORIZON",
            },
            {
                "setup_id": "CASE-SHORT", "side": "SHORT", "source": "BREAKOUT_EARLY",
                "candidate_time_ms": entry_ms + 300_000, "candidate_price": 100.0,
                "entry_time_ms": entry_ms + 900_000, "estimated_fill_price": 100.0,
                "stop_loss": 105.0, "take_profit_1": 90.0, "take_profit_2": 85.0,
                "outcome": "ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL_WITHIN_HORIZON",
            },
        ]
        minute_candles = [
            {
                "close_time_ms": entry_ms + offset * 60_000,
                "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            }
            for offset in range(-60, 181)
        ]
        fifteen_candles = [
            {
                "close_time_ms": entry_ms + offset * 15 * 60_000,
                "open": 100.0, "high": 102.0, "low": 98.0, "close": 100.0,
            }
            for offset in range(-20, 61)
        ]
        event_specs = [
            ("REVERSAL_PRE_ALERT", "LONG", "OBSERVATION_ZONE"),
            ("REVERSAL_SETUP", "SHORT", "SETUP_ACTIVE"),
            ("V2_PRE_BREAKOUT_WATCH_WEAKENED", "BULLISH", "COMPRESSION_DIRECTION_UNRESOLVED"),
            ("BREAKOUT_TIMEFRAME_LIFECYCLE", "BEARISH", "RETEST_HOLD_CONTINUATION"),
            ("DECISION_ENGINE_V2_STATE", "UNRESOLVED", "WAIT_NO_VALID_ENTRY"),
        ]
        events = [
            {
                "event_type": event_type,
                "time_utc": datetime.fromtimestamp((entry_ms + index * 60_000) / 1000, timezone.utc).isoformat(),
                "price": 100.0, "direction": direction, "state": state,
                "details": "fixture event " + event_type,
            }
            for index, (event_type, direction, state) in enumerate(event_specs)
        ]
        timeline = [
            {"entry_decision_candidate_setup_id": item["setup_id"], "entry_decision_candidate_setup_is_new": True}
            for item in cases
        ]
        audit, chart = APP.HistoricalReplayEngine._build_replay_chart_price_path_audit(
            timeline, {"cases": cases},
            execution_candles_1m=minute_candles, candles_15m=fifteen_candles,
            candles_4h=[], swing_events=[], system_events=events,
            start_ms=entry_ms - 10 * 60_000, end_ms=entry_ms + 2 * 60 * 60_000,
            major_extreme_scorecard={}, path_horizon_minutes=180,
        )
        self.assertEqual(len(chart["system_events"]), len(events))
        self.assertEqual(
            {item["category"] for item in chart["system_events"]},
            {"REVERSAL_PRE_ALERT", "REVERSAL_SETUP", "PRE_BREAKOUT_WATCH", "BREAKOUT", "DECISION"},
        )
        self.assertEqual(len(chart["detail_15m"]), 2)
        self.assertEqual({item["id"] for item in chart["detail_15m"]}, {
            "ENTRY15M|CASE-LONG", "ENTRY15M|CASE-SHORT",
        })
        self.assertEqual(len(chart["detail_1m"]), 2)
        self.assertEqual({item["id"] for item in chart["detail_1m"]}, {
            "ENTRY1M|CASE-LONG", "ENTRY1M|CASE-SHORT",
        })
        self.assertEqual(audit["candles"]["system_event_count"], len(events))
        self.assertEqual(audit["candles"]["event_group_counts"]["PRE_BREAKOUT_WATCH"], 1)
        scope = chart["chart_candle_scope_audit"]
        self.assertEqual(scope["version"], "CHART_CANDLE_SCOPE_AUDIT_1.0")
        self.assertEqual(scope["status"], "PASS")
        self.assertEqual(scope["15m"]["source_candle_count"], len(fifteen_candles))
        self.assertEqual(scope["15m"]["replay_scope_candle_count"], 9)
        self.assertEqual(scope["15m"]["detail_window_missing_from_shared_count"], 0)
        self.assertEqual(scope["15m"]["shared_outside_detail_windows_count"], 0)
        self.assertEqual(scope["15m"]["replay_scope_outside_detail_windows_count"], 0)
        self.assertEqual(scope["1m"]["detail_window_missing_from_shared_count"], 0)
        self.assertGreater(len(chart["candles_15m"]), 0)
        self.assertGreaterEqual(len(chart["candles_1m"]), 181)
        self.assertNotIn("candles", chart["detail_15m"][0])
        self.assertNotIn("candles", chart["detail_1m"][0])
        self.assertTrue(chart["detail_1m"][0]["event_start_ms"] < chart["detail_1m"][0]["event_end_ms"])
        self.assertEqual(chart["entry_quality_audit"]["entry_case_count"], 2)
        self.assertTrue(all(marker["kind"] != "system" for marker in chart["detail_1m"][0]["markers"]))

    def test_fixed_horizon_event_metrics_measure_1r_barriers_without_entry_candle(self):
        entry_ms = 1_800_300_000_000
        path = []
        for index in range(1, 16):
            high, low = (106.0, 99.0) if index == 2 else (102.0, 99.0)
            path.append({
                "time_ms": entry_ms + index * 60_000,
                "open": 100.0, "high": high, "low": low, "close": 101.0,
            })
        metrics = APP.HistoricalReplayEngine._calculate_replay_fixed_horizon_path_metrics(
            path, "LONG", 100.0, 5.0, entry_ms, interval_ms=60_000,
        )
        self.assertTrue(metrics["15m"]["complete"])
        self.assertEqual(metrics["15m"]["first_barrier"], "PROFIT_1R_FIRST")
        self.assertEqual(metrics["15m"]["first_barrier_time_ms"], entry_ms + 120_000)
        self.assertAlmostEqual(metrics["15m"]["mfe_r"], 1.2)
        self.assertAlmostEqual(metrics["15m"]["mae_r"], 0.2)
        self.assertFalse(metrics["1h"]["complete"])
        self.assertEqual(metrics["1h"]["first_barrier"], "PROFIT_1R_FIRST")
        self.assertIsNone(metrics["1h"]["mfe_r"])
        self.assertEqual(metrics["1h"]["barrier_state"], "PROFIT_1R_FIRST")

        short_path = [
            {
                "time_ms": entry_ms + index * 60_000,
                "open": 100.0, "high": 106.0 if index == 1 else 102.0,
                "low": 99.0, "close": 101.0,
            }
            for index in range(1, 16)
        ]
        short_metrics = APP.HistoricalReplayEngine._calculate_replay_fixed_horizon_path_metrics(
            short_path, "SHORT", 100.0, 5.0, entry_ms, interval_ms=60_000,
        )
        self.assertEqual(short_metrics["15m"]["first_barrier"], "LOSS_1R_FIRST")

        ambiguous_path = [
            {
                "time_ms": entry_ms + index * 60_000,
                "open": 100.0, "high": 106.0 if index == 1 else 102.0,
                "low": 94.0 if index == 1 else 99.0, "close": 100.0,
            }
            for index in range(1, 16)
        ]
        ambiguous_metrics = APP.HistoricalReplayEngine._calculate_replay_fixed_horizon_path_metrics(
            ambiguous_path, "LONG", 100.0, 5.0, entry_ms, interval_ms=60_000,
        )
        self.assertEqual(
            ambiguous_metrics["15m"]["first_barrier"],
            "SAME_CANDLE_1R_BARRIER_AMBIGUOUS",
        )

        gap_path = [item for index, item in enumerate(path) if index != 9]
        gap_metrics = APP.HistoricalReplayEngine._calculate_replay_fixed_horizon_path_metrics(
            gap_path, "LONG", 100.0, 5.0, entry_ms, interval_ms=60_000,
        )
        self.assertFalse(gap_metrics["15m"]["complete"])
        self.assertEqual(gap_metrics["15m"]["first_barrier"], "PROFIT_1R_FIRST")
        self.assertIsNone(gap_metrics["15m"]["mfe_r"])

        quiet_gap_path = [
            {
                "time_ms": entry_ms + index * 60_000,
                "open": 100.0, "high": 102.0, "low": 99.0, "close": 100.0,
            }
            for index in range(1, 16) if index != 9
        ]
        quiet_gap_metrics = APP.HistoricalReplayEngine._calculate_replay_fixed_horizon_path_metrics(
            quiet_gap_path, "LONG", 100.0, 5.0, entry_ms, interval_ms=60_000,
        )
        self.assertEqual(
            quiet_gap_metrics["15m"]["barrier_state"],
            "UNKNOWN_INCOMPLETE_HORIZON",
        )

    def test_entry_signal_event_study_deduplicates_and_splits_long_short_context(self):
        def metric(first_barrier, mfe, mae):
            return {
                "complete": True,
                "first_barrier": first_barrier,
                "barrier_state": first_barrier,
                "mfe_r": mfe,
                "mae_r": mae,
            }

        long_case = {
            "setup_id": "EVENT-LONG-1", "side": "LONG", "source": "REVERSAL_EARLY",
            "path_source": "BINANCE_USDM_FUTURES_1M_OHLC",
            "entry_time_ms": 1_800_400_000_000, "entry_price": 100.0,
            "candidate_time_ms": 1_800_399_000_000,
            "entry_precondition_snapshot": {
                "lookahead_safe": True, "v2_reversal_long_state": "EARLY_TRIGGERED",
                "v2_reversal_short_state": "BLOCKED", "structure_1h": "BEARISH_LH_LL",
                "v2_reversal_long_event_type": "SWEEP_RECLAIM",
                "v2_reversal_long_event_time_integrity": "AS_OF_CANDIDATE",
                "v2_reversal_long_sweep_detected": True,
                "v2_reversal_long_reclaim_confirmed": True,
                "v2_reversal_long_directional_rejection_confirmed": True,
                "v2_reversal_long_choch_confirmed": True,
                "v2_reversal_long_choch_time_integrity": "AS_OF_CANDIDATE",
                "spot_flow_15m_sign": "POSITIVE",
                "spot_flow_15m_alignment": "ALIGNED",
                "v2_open_interest_delta_15m_sign": "POSITIVE",
                "v2_funding_rate_percent_sign": "NEGATIVE",
            },
            "fixed_horizon_metrics": {
                horizon: metric(
                    "PROFIT_1R_FIRST" if horizon == "15m" else None,
                    1.2 if horizon == "15m" else None,
                    0.2 if horizon == "15m" else None,
                )
                for horizon in ("15m", "1h", "4h", "8h")
            },
        }
        duplicate = {**long_case, "source": "DUPLICATE_SHOULD_NOT_COUNT"}
        short_case = {
            "setup_id": "EVENT-SHORT-1", "side": "SHORT", "source": "REVERSAL_CONFIRMED",
            "path_source": "BINANCE_USDM_FUTURES_15M_OHLC_FALLBACK",
            "entry_time_ms": 1_800_500_000_000, "entry_price": 100.0,
            "candidate_time_ms": 1_800_499_000_000,
            "entry_precondition_snapshot": {"lookahead_safe": False, "v2_reversal_short_state": "TRIGGERED"},
            "fixed_horizon_metrics": {
                horizon: metric(
                    "LOSS_1R_FIRST" if horizon == "15m" else None,
                    0.1 if horizon == "15m" else None,
                    1.0 if horizon == "15m" else None,
                )
                for horizon in ("15m", "1h", "4h", "8h")
            },
        }
        study = APP.HistoricalReplayEngine._build_entry_signal_event_study(
            [long_case, duplicate, short_case]
        )
        self.assertEqual(study["version"], "ENTRY_SIGNAL_EVENT_STUDY_1.6")
        self.assertEqual(study["unique_setup_count"], 2)
        self.assertEqual(study["duplicate_setup_rows_discarded"], 1)
        self.assertEqual(study["estimated_entry_touch_case_count"], 2)
        self.assertEqual(study["lookahead_safe_candidate_snapshot_count"], 1)
        self.assertEqual(study["missing_or_rejected_candidate_snapshot_count"], 1)
        self.assertIn("LONG|REVERSAL_EARLY|1M", study["by_side_source"])
        self.assertIn("SHORT|REVERSAL_CONFIRMED|15M_FALLBACK", study["by_side_source"])
        long_stats = study["by_side_source"]["LONG|REVERSAL_EARLY|1M"]["horizons"]["15m"]
        short_stats = study["by_side_source"]["SHORT|REVERSAL_CONFIRMED|15M_FALLBACK"]["horizons"]["15m"]
        self.assertEqual(long_stats["profit_1r_first_count"], 1)
        self.assertEqual(long_stats["loss_1r_first_count"], 0)
        self.assertEqual(long_stats["profit_1r_first_rate_pct_of_resolved_barriers"], 100.0)
        self.assertEqual(short_stats["profit_1r_first_count"], 0)
        self.assertEqual(short_stats["loss_1r_first_count"], 1)
        long_factors = study["factor_comparison_by_side_and_resolution"]["LONG"]["1M"]
        self.assertIn("EARLY_TRIGGERED", long_factors["v2_reversal_long_state"])
        self.assertIn("SWEEP_RECLAIM", long_factors["v2_reversal_long_event_type"])
        self.assertIn("TRUE", long_factors["v2_reversal_long_sweep_detected"])
        self.assertIn("ALIGNED", long_factors["spot_flow_15m_alignment"])
        self.assertIn("POSITIVE", long_factors["v2_open_interest_delta_15m_sign"])
        self.assertIn("NEGATIVE", long_factors["v2_funding_rate_percent_sign"])
        self.assertNotIn("v2_reversal_short_state", long_factors)
        self.assertNotIn("v2_reversal_short_sweep_detected", long_factors)
        self.assertEqual(study["factor_comparison_by_side_and_resolution"]["SHORT"], {})
        scope = study["factor_research_scope"]
        self.assertEqual(scope["version"], "NO_HEATMAP_ENTRY_RESEARCH_1.1")
        self.assertFalse(scope["heatmap_required"])
        self.assertFalse(scope["key_liquidation_factors_included"])
        self.assertIn("SIDE_SPECIFIC_SWEEP_RECLAIM_REJECTION_CHOCH", scope["factor_families"])

    def test_entry_signal_chronology_keeps_same_timestamp_setups_together(self):
        cases = []
        ten_hours_ms = 10 * 60 * 60 * 1000
        timestamps = [ten_hours_ms * value for value in (1, 2, 3, 4, 5, 5, 6, 7, 8, 9)]
        for index, candidate_ms in enumerate(timestamps):
            barrier = "PROFIT_1R_FIRST" if index % 2 == 0 else "LOSS_1R_FIRST"
            metric = {
                "complete": True,
                "first_barrier": barrier,
                "barrier_state": barrier,
                "mfe_r": 1.1 if barrier == "PROFIT_1R_FIRST" else 0.2,
                "mae_r": 0.2 if barrier == "PROFIT_1R_FIRST" else 1.1,
            }
            cases.append({
                "setup_id": "CHRONO-" + str(index),
                "side": "LONG", "source": "REVERSAL_EARLY",
                "path_source": "BINANCE_USDM_FUTURES_1M_OHLC",
                "candidate_time_ms": candidate_ms,
                "entry_time_ms": (
                    candidate_ms + 9 * 60 * 60 * 1000 + 30 * 60 * 1000
                    if index == 6 else candidate_ms + 60_000
                ),
                "path_end_time_ms": (
                    None if index == 6 else candidate_ms + 60_000 + 8 * 60 * 60 * 1000
                ),
                "entry_price": 100.0,
                "entry_precondition_snapshot": {
                    "lookahead_safe": index != 9,
                    "spot_flow_15m_alignment": "ALIGNED" if index % 2 == 0 else "OPPOSED",
                    "spot_flow_1h_alignment": "ALIGNED" if index == 8 else None,
                    "futures_flow_15m_alignment": None if index == 0 else (
                        "ALIGNED" if index % 2 == 0 else "OPPOSED"
                    ),
                    "v2_reversal_long_event_type": "BULLISH_SPRING_RECLAIM" if index % 2 == 0 else None,
                },
                "fixed_horizon_metrics": {
                    horizon: {
                        **dict(metric),
                        "observed_bars": 480 if horizon == "8h" else 60,
                        "interval_ms": 60_000,
                    }
                    for horizon in ("15m", "1h", "4h", "8h")
                },
            })
        # One entry-touch case without a candidate time remains in overall counts,
        # but cannot be assigned to either chronological phase.
        cases.append({
            "setup_id": "CHRONO-MISSING-TIME",
            "side": "LONG", "source": "REVERSAL_EARLY",
            "path_source": "BINANCE_USDM_FUTURES_1M_OHLC",
            "candidate_time_ms": None, "entry_time_ms": 10_060_000,
            "entry_price": 100.0,
            "fixed_horizon_metrics": {
                horizon: {
                    "complete": True, "first_barrier": "LOSS_1R_FIRST",
                    "barrier_state": "LOSS_1R_FIRST", "mfe_r": 0.2, "mae_r": 1.1,
                }
                for horizon in ("15m", "1h", "4h", "8h")
            },
        })
        duplicate = dict(cases[0])
        duplicate["source"] = "DUPLICATE_SHOULD_NOT_COUNT"
        study = APP.HistoricalReplayEngine._build_entry_signal_event_study(
            cases + [duplicate]
        )
        validation = study["chronological_validation"]
        self.assertEqual(validation["version"], "ENTRY_CHRONOLOGICAL_VALIDATION_1.4")
        self.assertEqual(validation["factor_validation_version"], "ENTRY_CHRONOLOGICAL_FACTOR_VALIDATION_1.2")
        self.assertEqual(validation["status"], "READY")
        self.assertEqual(study["unique_setup_count"], 11)
        self.assertEqual(study["duplicate_setup_rows_discarded"], 1)
        self.assertEqual(study["estimated_entry_touch_case_count"], 11)
        self.assertEqual(validation["candidate_timestamped_case_count"], 10)
        self.assertEqual(validation["missing_candidate_timestamp_case_count"], 1)
        self.assertEqual(validation["discovery_pre_purge_case_count"], 7)
        self.assertEqual(validation["discovery_purged_overlap_case_count"], 1)
        self.assertEqual(validation["discovery_case_count"], 6)
        self.assertEqual(validation["holdout_case_count"], 3)
        self.assertEqual(validation["split_boundary_candidate_time_ms"], 7 * ten_hours_ms)
        self.assertEqual(validation["discovery"]["end_candidate_time_ms"], 5 * ten_hours_ms)
        self.assertEqual(validation["holdout"]["start_candidate_time_ms"], 7 * ten_hours_ms)
        discovery = validation["discovery"]["overall"]["horizons"]["4h"]
        holdout = validation["holdout"]["overall"]["horizons"]["4h"]
        self.assertEqual(discovery["profit_1r_first_count"], 3)
        self.assertEqual(discovery["loss_1r_first_count"], 3)
        self.assertEqual(holdout["profit_1r_first_count"], 1)
        self.assertEqual(holdout["loss_1r_first_count"], 2)
        self.assertIn(
            "LONG|REVERSAL_EARLY|1M",
            validation["discovery"]["by_side_source_resolution"],
        )
        self.assertIn(
            "LONG|REVERSAL_EARLY|1M",
            validation["holdout"]["by_side_source_resolution"],
        )
        discovery_factor_group = validation["discovery"][
            "by_side_source_resolution_and_factor"
        ]["LONG|REVERSAL_EARLY|1M"]
        holdout_factor_group = validation["holdout"][
            "by_side_source_resolution_and_factor"
        ]["LONG|REVERSAL_EARLY|1M"]
        self.assertEqual(validation["discovery"]["factor_snapshot_case_count"], 6)
        self.assertEqual(validation["holdout"]["factor_snapshot_case_count"], 2)
        self.assertEqual(discovery_factor_group["case_count"], 6)
        self.assertEqual(holdout_factor_group["case_count"], 2)
        discovery_flow = discovery_factor_group["factors"]["spot_flow_15m_alignment"]
        holdout_flow = holdout_factor_group["factors"]["spot_flow_15m_alignment"]
        self.assertEqual(sum(bucket["case_count"] for bucket in discovery_flow.values()), 6)
        self.assertEqual(sum(bucket["case_count"] for bucket in holdout_flow.values()), 2)
        self.assertIn("UNKNOWN", discovery_factor_group["factors"]["futures_flow_15m_alignment"])
        self.assertEqual(
            discovery_factor_group["factors"]["futures_flow_15m_alignment"]["UNKNOWN"]["case_count"],
            1,
        )
        # A later Holdout case with lookahead_safe=False is excluded from factor cohorts.
        self.assertNotEqual(holdout_factor_group["case_count"], validation["holdout_case_count"])

        replication = validation["factor_replication_audit"]
        self.assertEqual(replication["version"], "ENTRY_FACTOR_REPLICATION_AUDIT_1.1")
        self.assertEqual(validation["factor_replication_version"], "ENTRY_FACTOR_REPLICATION_AUDIT_1.1")
        self.assertGreater(replication["matched_bucket_count"], 0)
        self.assertGreater(replication["discovery_only_bucket_count"], 0)
        self.assertGreater(replication["holdout_only_bucket_count"], 0)
        self.assertEqual(replication["minimum_resolved_barriers_per_phase_for_sample_floor"], 5)
        aligned_replication = next(
            row for row in replication["rows"]
            if row["cohort_key"] == "LONG|REVERSAL_EARLY|1M"
            and row["factor"] == "spot_flow_15m_alignment"
            and row["value"] == "ALIGNED"
        )
        self.assertEqual(aligned_replication["comparison_state"], "MATCHED")
        self.assertEqual(aligned_replication["discovery"]["4h"]["case_count"], 3)
        self.assertEqual(aligned_replication["holdout"]["4h"]["case_count"], 1)
        self.assertEqual(aligned_replication["holdout_minus_discovery_4h_rate_pp"], 0.0)
        self.assertEqual(aligned_replication["sample_status_4h"], "UNDERPOWERED_RESOLVED_N_LT_5")
        # Relative contrasts use the other factor values inside the same
        # side/source/resolution and chronological phase, not the whole market.
        self.assertEqual(aligned_replication["discovery_complement_4h"]["case_count"], 3)
        self.assertEqual(aligned_replication["discovery_complement_4h"]["loss_1r_first_count"], 3)
        self.assertEqual(aligned_replication["discovery_bucket_vs_complement_4h_rate_pp"], 100.0)
        self.assertEqual(aligned_replication["holdout_complement_4h"]["case_count"], 1)
        self.assertEqual(aligned_replication["holdout_complement_4h"]["loss_1r_first_count"], 1)
        self.assertEqual(aligned_replication["holdout_bucket_vs_complement_4h_rate_pp"], 100.0)
        self.assertEqual(aligned_replication["holdout_minus_discovery_bucket_lift_4h_pp"], 0.0)
        unknown_replication = next(
            row for row in replication["rows"]
            if row["cohort_key"] == "LONG|REVERSAL_EARLY|1M"
            and row["factor"] == "futures_flow_15m_alignment"
            and row["value"] == "UNKNOWN"
        )
        self.assertEqual(unknown_replication["comparison_state"], "DISCOVERY_ONLY")
        self.assertIsNone(unknown_replication["holdout"]["4h"])

    def test_15m_fallback_excludes_bar_that_opened_before_estimated_entry(self):
        entry_ms = 1_800_600_000_000
        case = {
            "setup_id": "FALLBACK-OVERLAP-LONG", "side": "LONG",
            "source": "REVERSAL_EARLY", "candidate_time_ms": entry_ms - 900_000,
            "candidate_price": 100.0, "entry_time_ms": entry_ms,
            "estimated_fill_price": 100.0, "stop_loss": 95.0,
            "take_profit_1": 110.0, "take_profit_2": 115.0,
            "outcome": "ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL_WITHIN_HORIZON",
        }
        candles = [{
            # This 15M bar closes after Entry but its opening range overlaps Entry.
            "open_time_ms": entry_ms - 600_000, "close_time_ms": entry_ms + 299_999,
            "open": 100.0, "high": 120.0, "low": 80.0, "close": 100.0,
        }]
        for index in range(4):
            open_ms = entry_ms + 300_000 + index * 900_000
            candles.append({
                "open_time_ms": open_ms, "close_time_ms": open_ms + 899_999,
                "open": 100.0, "high": 102.0, "low": 98.0, "close": 100.0,
            })
        audit, _chart = APP.HistoricalReplayEngine._build_replay_chart_price_path_audit(
            [], {"cases": [case]}, execution_candles_1m=[],
            candles_15m=candles, candles_4h=[], swing_events=[], system_events=[],
            start_ms=entry_ms - 3_600_000, end_ms=entry_ms + 3_600_000,
            major_extreme_scorecard={}, path_horizon_minutes=60,
        )
        self.assertEqual(case["price_path_source"], "BINANCE_USDM_FUTURES_15M_OHLC_FALLBACK")
        self.assertEqual(case["price_path_observed_bars"], 4)
        self.assertEqual(case["price_path_start_time_ms"], candles[1]["close_time_ms"])
        self.assertEqual(
            case["price_path_first_event"], "NO_SL_TP1_TOUCH_IN_OBSERVED_PATH",
        )
        # Off-alignment fallback is retained as data, but not treated as a complete fixed horizon.
        self.assertFalse(case["price_path_fixed_horizon_metrics"]["15m"]["complete"])
        self.assertIsNone(case["price_path_fixed_horizon_metrics"]["15m"]["mfe_r"])

    def test_chart_html_is_standalone_and_has_4h_15m_1m_views(self):
        html = APP.HistoricalReplayEngine._render_replay_chart_html({
            "version": "CHART_REPLAY_VIEW_1.0", "symbol": "BTCUSDT",
            "candles_4h": [{"time_ms": 1, "open": 1, "high": 2, "low": 0.5, "close": 1.5}],
            "swings": [], "entry_markers": [{
                "time_ms": 1, "price": 1.4, "label": "Estimated Entry fixture", "kind": "entry",
            }],
            "system_events": [{
                "time_ms": 1, "price": 1.5, "event_type": "BREAKOUT_DETECTED",
                "category": "BREAKOUT", "details": "fixture event",
            }],
            "event_counts": {"BREAKOUT_DETECTED": 1},
            "candles_15m": [], "candles_1m": [],
            "entry_quality_audit": {
                "by_entry_module": {}, "by_major_context": {},
                "major_context_coverage": {}, "intermediate_pullback": {},
            },
            "detail_15m": [{
                "id": "ENTRY15M|CASE-1", "candle_start_ms": 1, "candle_end_ms": 2,
                "event_start_ms": 1, "event_end_ms": 2, "markers": [],
            }],
            "detail_1m": [{
                "id": "ENTRY1M|CASE-1", "setup_id": "CASE-1",
                "candle_start_ms": 1, "candle_end_ms": 2,
                "event_start_ms": 1, "event_end_ms": 2, "markers": [],
            }],
            "path_cases": [],
        }, {"measured_path_count": 0})
        self.assertIn("4H · full replay overview", html)
        self.assertIn("15M · all Entry cases + Major pivots", html)
        self.assertIn("Entry Signal Event Study", html)
        self.assertIn("Chronological discovery vs later holdout", html)
        self.assertIn("entryStudyChronologyTable", html)
        self.assertIn("Entry Signal Event Study · 1.6", html)
        self.assertIn("Discovery complement 4H rate", html)
        self.assertIn("Discovery complement 4H CI", html)
        self.assertIn("Holdout complement 4H CI", html)
        self.assertIn("Holdout bucket − complement", html)
        self.assertIn("1M · Entry + Stop→TP1 recovery windows", html)
        self.assertIn("const D=", html)
        self.assertIn('x.kind!=="entry"', html)
        self.assertNotIn('>Estimated Entry</span>', html)
        self.assertNotIn("cdn.", html.lower())
        self.assertIn("System event history", html)
        self.assertIn("Entry quality cohorts", html)
        self.assertIn("Major context", html)
        self.assertIn("data-event-category", html)
        self.assertIn("enableEvents", html)
        self.assertIn("eventPageSize=100", html)
        self.assertIn("eventPrev", html)
        self.assertIn("ENTRY1M|", html)
        self.assertIn("click any case to open its 1m entry window", html.lower())
        self.assertIn("event.time_ms>=x.candle_start_ms", html)
        self.assertIn("Number.isFinite(x.candle_start_ms)", html)
        self.assertIn("candles:bars", html)



    def test_chart_html_renders_efd21_stop_touch_profile_and_group_tables(self):
        profile = {
            "status": "READY",
            "axes_schema_version": "EFD_2.1_FOUR_INDEPENDENT_AXES_STOP_TOUCH_PROFILE",
            "stop_case_count": 2,
            "diagnosed_case_count": 2,
            "insufficient_evidence_count": 0,
            "stop_touch_candle_behavior": {
                "stop_touch_candle_observation_count": 2,
                "close_reclaim_observation_count": 2,
                "close_reclaimed_stop_count": 1,
                "close_not_reclaimed_stop_count": 1,
                "close_reclaim_rate_pct": 50.0,
                "median_stop_wick_penetration_r": 0.12,
                "max_stop_wick_penetration_r": 0.25,
                "wick_penetration_bucket_counts": {
                    "NO_WICK_BEYOND_STOP": 0,
                    "0_TO_0_10R": 1,
                    "0_10_TO_0_25R": 1,
                    "0_25_TO_0_50R": 0,
                    "0_50R_OR_MORE": 0,
                },
            },
            "by_source": {
                "REVERSAL_EARLY": {
                    "stop_case_count": 2,
                    "post_stop_tp1_reached_count": 1,
                    "stop_touch_candle_behavior": {
                        "close_reclaim_observation_count": 2,
                        "close_reclaimed_stop_count": 1,
                        "close_reclaim_rate_pct": 50.0,
                        "median_stop_wick_penetration_r": 0.12,
                        "max_stop_wick_penetration_r": 0.25,
                    },
                },
            },
            "by_side": {
                "LONG": {
                    "stop_case_count": 2,
                    "post_stop_tp1_reached_count": 1,
                    "stop_touch_candle_behavior": {
                        "close_reclaim_observation_count": 2,
                        "close_reclaimed_stop_count": 1,
                        "close_reclaim_rate_pct": 50.0,
                        "median_stop_wick_penetration_r": 0.12,
                        "max_stop_wick_penetration_r": 0.25,
                    },
                },
            },
        }
        html = APP.HistoricalReplayEngine._render_replay_chart_html(
            {"candles_4h": [], "system_events": [], "path_cases": []},
            path_audit={},
            execution_audit={"entry_failure_diagnosis": profile},
        )
        self.assertIn("Stop-touch candle profile · EFD 2.1", html)
        self.assertIn('id="stopTouchBucketTable"', html)
        self.assertIn('id="stopTouchBySource"', html)
        self.assertIn('id="stopTouchBySide"', html)
        self.assertIn("EFD_2.1_FOUR_INDEPENDENT_AXES_STOP_TOUCH_PROFILE", html)
        self.assertIn('"close_reclaim_rate_pct":50.0', html)
        self.assertIn("REVERSAL_EARLY", html)
        self.assertIn("renderEfdStopTouchProfile()", html)


class MajorExtremeEntryScorecardTests(unittest.TestCase):
    def test_scorecard_matches_major_extremes_one_to_one_and_marks_timing(self):
        hour = 60 * 60 * 1000
        base = 1_800_000_000_000

        def pivot(swing_id, kind, offset_hours, price, atr, confirmed_delay=8):
            stamp = base + offset_hours * hour
            return {
                "event_type": "4H_SWING_CONFIRMED",
                "swing": {
                    "swing_id": swing_id,
                    "layer": "MAJOR",
                    "type": kind,
                    "role": "MAJOR_TURN_" + kind,
                    "price": price,
                    "atr_at_pivot": atr,
                    "pivot_time_ms": stamp,
                    "confirmed_at_ms": stamp + confirmed_delay * hour,
                },
            }

        events = [
            pivot("LOW-A", "LOW", 0, 100.0, 10.0),
            pivot("LOW-B", "LOW", 12, 98.0, 10.0),
            pivot("HIGH-A", "HIGH", 36, 120.0, 20.0),
            pivot("LOW-MISSED", "LOW", 72, 90.0, 10.0),
        ]
        cases = [
            {
                "setup_id": "REVERSAL:LONG:A",
                "source": "REVERSAL_EARLY",
                "side": "LONG",
                "candidate_time_ms": base + 3 * hour,
                "candidate_price": 102.0,
                "entry_time_utc": base + 4 * hour,
                "estimated_fill_price": 104.0,
                "outcome": "STOP_BEFORE_TP1",
            },
            {
                "setup_id": "TREND:LONG:B",
                "source": "TREND",
                "side": "LONG",
                "candidate_time_ms": base + 13 * hour,
                "candidate_price": 99.0,
                "entry_time_utc": base + 13 * hour,
                "estimated_fill_price": 99.0,
                "outcome": "TP2_REACHED_AFTER_TP1",
            },
            {
                "setup_id": "REVERSAL:SHORT:C",
                "source": "REVERSAL_CONFIRMED",
                "side": "SHORT",
                "candidate_time_ms": base + 45 * hour,
                "candidate_price": 119.5,
                "entry_time_utc": base + 45 * hour,
                "estimated_fill_price": 119.0,
                "outcome": "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
            },
        ]
        timeline = [
            {"entry_decision_candidate_setup_id": "REVERSAL:LONG:A", "entry_decision_candidate_setup_is_new": True},
            {"entry_decision_candidate_setup_id": "TREND:LONG:B", "entry_decision_candidate_setup_is_new": True},
            {"entry_decision_candidate_setup_id": "REVERSAL:SHORT:C", "entry_decision_candidate_setup_is_new": True},
        ]

        result = APP.HistoricalReplayEngine._build_major_extreme_entry_scorecard(
            events, {"cases": cases}, timeline=timeline, max_time_window_hours=24,
        )
        by_id = {item["swing_id"]: item for item in result["extremes"]}

        self.assertEqual(result["status"], "READY")
        self.assertTrue(result["diagnostic_only"])
        self.assertEqual(result["scorecard_version"], "MAJOR_EXTREME_ENTRY_SCORECARD_1.0")
        self.assertEqual(result["major_extreme_count"], 4)
        self.assertEqual(result["matched_extreme_count"], 3)
        self.assertEqual(result["unmatched_extreme_count"], 1)
        self.assertEqual(result["matched_entry_count"], 3)
        self.assertEqual(result["coverage_pct"], 75.0)

        low_a = by_id["LOW-A"]
        self.assertEqual(low_a["matched_setup_id"], "REVERSAL:LONG:A")
        self.assertAlmostEqual(low_a["entry_distance_atr"], 0.4, places=4)
        self.assertEqual(low_a["entry_distance_bucket"], "WITHIN_0_5_ATR")
        self.assertEqual(low_a["entry_timing_relation"], "ENTRY_AFTER_PIVOT_BEFORE_CONFIRMATION")
        self.assertAlmostEqual(low_a["entry_time_offset_minutes_from_pivot"], 240.0, places=2)

        low_b = by_id["LOW-B"]
        self.assertEqual(low_b["matched_setup_id"], "TREND:LONG:B")
        self.assertAlmostEqual(low_b["entry_distance_atr"], 0.1, places=4)
        self.assertEqual(low_b["entry_timing_relation"], "ENTRY_AFTER_PIVOT_BEFORE_CONFIRMATION")

        high_a = by_id["HIGH-A"]
        self.assertEqual(high_a["matched_setup_id"], "REVERSAL:SHORT:C")
        self.assertAlmostEqual(high_a["entry_distance_atr"], 0.05, places=4)
        self.assertEqual(high_a["entry_timing_relation"], "ENTRY_AFTER_PIVOT_CONFIRMATION")

        missed = by_id["LOW-MISSED"]
        self.assertEqual(missed["match_status"], "UNMATCHED")
        self.assertEqual(missed["unmatched_reason"], "NO_CANDIDATE_WITHIN_TIME_WINDOW")
        self.assertEqual(result["by_side"]["LONG"]["extreme_count"], 3)
        self.assertEqual(result["by_side"]["SHORT"]["matched_count"], 1)
        self.assertEqual(result["verified_fill_count"], 0)

        # The audit is attached only to the candidate's first timeline row.
        self.assertTrue(timeline[0]["major_extreme_scorecard_matched"])
        self.assertEqual(timeline[0]["major_extreme_scorecard_swing_id"], "LOW-A")
        self.assertEqual(timeline[0]["major_extreme_scorecard_timing_relation"], "ENTRY_AFTER_PIVOT_BEFORE_CONFIRMATION")
        self.assertTrue(timeline[1]["major_extreme_scorecard_matched"])
        self.assertTrue(timeline[2]["major_extreme_scorecard_matched"])

    def test_scorecard_does_not_reuse_an_entry_or_match_wrong_side(self):
        base = 1_800_000_000_000
        hour = 60 * 60 * 1000
        events = [
            {"event_type": "4H_SWING_CONFIRMED", "swing": {
                "swing_id": "LOW-1", "layer": "MAJOR", "type": "LOW",
                "price": 100.0, "atr_at_pivot": 10.0,
                "pivot_time_ms": base, "confirmed_at_ms": base + 8 * hour,
            }},
            {"event_type": "4H_SWING_CONFIRMED", "swing": {
                "swing_id": "LOW-2", "layer": "MAJOR", "type": "LOW",
                "price": 101.0, "atr_at_pivot": 10.0,
                "pivot_time_ms": base + hour, "confirmed_at_ms": base + 9 * hour,
            }},
        ]
        cases = [{
            "setup_id": "ONLY-ONE-LONG",
            "source": "REVERSAL_EARLY",
            "side": "LONG",
            "entry_time_utc": base + 2 * hour,
            "estimated_fill_price": 100.5,
            "outcome": "STOP_BEFORE_TP1",
        }, {
            "setup_id": "WRONG-SIDE-SHORT",
            "source": "TREND",
            "side": "SHORT",
            "entry_time_utc": base + 2 * hour,
            "estimated_fill_price": 100.0,
            "outcome": "STOP_BEFORE_TP1",
        }]

        result = APP.HistoricalReplayEngine._build_major_extreme_entry_scorecard(
            events, {"cases": cases}, max_time_window_hours=24,
        )
        self.assertEqual(result["matched_extreme_count"], 1)
        self.assertEqual(result["matched_entry_count"], 1)
        self.assertEqual(result["unmatched_extreme_count"], 1)
        self.assertEqual(
            result["unmatched_extreme_reasons"],
            {"CANDIDATES_ASSIGNED_TO_CLOSER_EXTREMES": 1},
        )
        matched = [item for item in result["extremes"] if item["match_status"] == "MATCHED"]
        self.assertEqual(matched[0]["matched_side"], "LONG")
        self.assertEqual(matched[0]["matched_setup_id"], "ONLY-ONE-LONG")



class HistoricalReplayTests(unittest.TestCase):
    def test_top_bottom_shadow_audit_deduplicates_repeated_snapshots_by_episode(self):
        base = {
            "decision_engine_v2_top_bottom_long_event_type": "BEARISH_FAILED_BREAKOUT_RECLAIM",
            "decision_engine_v2_top_bottom_long_event_time_ms": 1_800_000_000_000,
            "decision_engine_v2_top_bottom_long_trigger_time_ms": None,
            "decision_engine_v2_top_bottom_long_confirmation_time_ms": None,
            "decision_engine_v2_top_bottom_long_micro_edge": 100.0,
            "decision_engine_v2_top_bottom_short_event_time_ms": None,
        }
        rows = [
            {**base, "decision_engine_v2_top_bottom_long_state": "ARMED",
             "decision_engine_v2_top_bottom_status": "WATCHING"},
            {**base, "decision_engine_v2_top_bottom_long_state": "EARLY_MICRO_BREAK",
             "decision_engine_v2_top_bottom_long_trigger_time_ms": 1_800_000_060_000,
             "decision_engine_v2_top_bottom_status": "EARLY_MICRO_BREAK"},
            {**base, "decision_engine_v2_top_bottom_long_state": "CONFIRMED",
             "decision_engine_v2_top_bottom_long_trigger_time_ms": 1_800_000_060_000,
             "decision_engine_v2_top_bottom_long_confirmation_time_ms": 1_800_000_900_000,
             "decision_engine_v2_top_bottom_status": "CONFIRMED"},
        ]
        events = [
            {"event_type": "TOP_BOTTOM_RECOGNITION_SHADOW"},
            {"event_type": "TOP_BOTTOM_RECOGNITION_SHADOW"},
        ]
        audit = APP.HistoricalReplayEngine._summarize_top_bottom_recognition_shadow(
            rows, events, {"status": "READY", "record_count": 100},
        )
        self.assertEqual(audit["status"], "READY")
        self.assertEqual(audit["unique_episode_count"], 1)
        self.assertEqual(audit["micro_break_episode_count"], 1)
        self.assertEqual(audit["confirmed_episode_count"], 1)
        self.assertEqual(audit["state_transition_event_count"], 2)
        self.assertEqual(audit["episodes"][0]["last_state"], "CONFIRMED")
        self.assertEqual(audit["episodes"][0]["event_type"], "BEARISH_FAILED_BREAKOUT_RECLAIM")
        self.assertEqual(audit["event_type_counts"], {"BEARISH_FAILED_BREAKOUT_RECLAIM": 1})
        self.assertFalse(audit["affects_entry_authority"])

    def test_top_bottom_shadow_audit_keeps_data_gaps_separate_from_confirmations(self):
        row = {
            "decision_engine_v2_top_bottom_status": "DATA_LIMITED",
            "decision_engine_v2_top_bottom_long_state": "DATA_GAP",
            "decision_engine_v2_top_bottom_long_event_time_ms": 1_800_000_000_000,
            "decision_engine_v2_top_bottom_long_trigger_time_ms": None,
            "decision_engine_v2_top_bottom_long_confirmation_time_ms": None,
            "decision_engine_v2_top_bottom_short_state": "NO_RECENT_CLOSED_15M_FAILURE_EVENT",
            "decision_engine_v2_top_bottom_short_event_time_ms": None,
        }
        audit = APP.HistoricalReplayEngine._summarize_top_bottom_recognition_shadow(
            [row], [], {"status": "PARTIAL", "gap_count": 1},
        )
        self.assertEqual(audit["status"], "PARTIAL_1M_COVERAGE")
        self.assertEqual(audit["unique_episode_count"], 1)
        self.assertEqual(audit["data_gap_episode_count"], 1)
        self.assertEqual(audit["confirmed_episode_count"], 0)
        self.assertEqual(audit["final_episode_state_counts"], {"DATA_GAP": 1})

    def test_top_bottom_shadow_events_get_a_dedicated_chart_category(self):
        event_time = "2026-12-20T10:15:00+00:00"
        _audit, chart = APP.HistoricalReplayEngine._build_replay_chart_price_path_audit(
            [], {"cases": []},
            execution_candles_1m=[],
            candles_15m=[], candles_4h=[], swing_events=[],
            system_events=[{
                "event_type": "TOP_BOTTOM_RECOGNITION_SHADOW",
                "time_utc": event_time, "price": 100.0,
                "direction": "SHORT", "state": "CONFIRMED",
                "details": "1M micro-break then closed 15M acceptance",
            }],
            start_ms=1_797_000_000_000, end_ms=1_797_000_900_000,
            major_extreme_scorecard={}, path_horizon_minutes=60,
        )
        self.assertEqual(chart["system_events"][0]["category"], "TOP_BOTTOM")
        self.assertEqual(chart["event_group_counts"]["TOP_BOTTOM"], 1)

    def test_execution_input_audit_separates_asof_snapshot_from_fill_limitations(self):
        with_key_levels = APP.HistoricalReplayEngine._execution_input_audit_fields({
            "usable_ranges": ["24h"],
            "snapshots_used": [{
                "range_code": "24h",
                "validation_status": "DOM_VALIDATED",
                "captured_at_ms": 1_800_000_000_000,
            }],
            "rejected_ranges": {"3d": "SNAPSHOT_EXPIRED"},
        })
        missing_with_key_levels = with_key_levels["entry_decision_missing_inputs"].split(";")
        self.assertEqual(missing_with_key_levels, ["HISTORICAL_EXECUTABLE_TICKER"])
        self.assertEqual(
            with_key_levels["entry_decision_liquidation_context_status"],
            "AS_OF_KEY_LEVEL_SNAPSHOTS_AVAILABLE",
        )
        self.assertNotIn("INTRABAR_FILL_ORDER", with_key_levels["entry_decision_missing_inputs"])
        self.assertIn(
            "INTRABAR_FILL_ORDER_UNRESOLVED_WHEN_TOUCHES_SHARE_1M_CANDLE",
            with_key_levels["entry_decision_execution_limitations"],
        )

        without_key_levels = APP.HistoricalReplayEngine._execution_input_audit_fields({
            "usable_ranges": [],
            "snapshots_used": [],
            "rejected_ranges": {"24h": "SNAPSHOT_EXPIRED"},
        })
        self.assertEqual(
            without_key_levels["entry_decision_missing_inputs"].split(";"),
            ["HISTORICAL_EXECUTABLE_TICKER", "COINGLASS_LIQUIDATION_SNAPSHOTS"],
        )
        self.assertEqual(
            without_key_levels["entry_decision_liquidation_context_status"],
            "NO_VALID_AS_OF_KEY_LEVEL_SNAPSHOTS",
        )

        malformed_context = APP.HistoricalReplayEngine._execution_input_audit_fields(None)
        self.assertEqual(
            malformed_context["entry_decision_liquidation_context_status"],
            "NO_VALID_AS_OF_KEY_LEVEL_SNAPSHOTS",
        )

    def test_entry_precondition_snapshot_rejects_future_and_unstamped_external_metrics(self):
        origin = {
            "close_time_ms": 1_800_000_000_000,
            "entry_decision_candidate_setup_is_new": True,
            "decision_engine_v2_daily_bias": "BEARISH",
            "structure_1h": "BEARISH",
            "decision_engine_v2_funding_rate_percent": 0.012,
            "decision_engine_v2_funding_timestamp_ms": 1_800_000_000_001,
            "decision_engine_v2_funding_status": "READY",
            "entry_decision_candidate_audit_json": '[{"source_code":"TREND","eligible":true,"reason":"READY"}]',
        }
        case = {"candidate_time_ms": 1_800_000_000_000}
        snapshot = APP.HistoricalReplayEngine._build_replay_entry_precondition_snapshot(origin, case)
        self.assertEqual(snapshot["status"], "AS_OF_CANDIDATE_SNAPSHOT")
        self.assertTrue(snapshot["lookahead_safe"])
        self.assertEqual(snapshot["v2_daily_bias"], "BEARISH")
        self.assertIsNone(snapshot["v2_funding_rate_percent"])
        self.assertEqual(snapshot["v2_funding_status"], "FUTURE_TIMESTAMP_REJECTED")
        self.assertEqual(snapshot["candidate_audit"][0]["reason"], "READY")

        future_origin = dict(origin)
        future_origin["close_time_ms"] += 60_000
        future = APP.HistoricalReplayEngine._build_replay_entry_precondition_snapshot(
            future_origin, case,
        )
        self.assertEqual(future["status"], "FUTURE_SNAPSHOT_REJECTED")
        self.assertFalse(future["lookahead_safe"])
        self.assertNotIn("v2_daily_bias", future)

    def test_entry_precondition_snapshot_preserves_categorical_flow_and_numeric_signs(self):
        origin = {
            "close_time_ms": 1_800_000_000_000,
            "entry_decision_candidate_setup_is_new": True,
            "flow_spot_15m": "BULLISH",
            "flow_spot_1h": "BEARISH",
            "flow_futures_15m": "BULLISH",
            "flow_futures_1h": "BEARISH",
        }
        case = {"candidate_time_ms": 1_800_000_000_000, "side": "LONG"}
        snapshot = APP.HistoricalReplayEngine._build_replay_entry_precondition_snapshot(
            origin, case,
        )
        self.assertEqual(snapshot["spot_flow_15m_sign"], "BULLISH")
        self.assertEqual(snapshot["spot_flow_1h_sign"], "BEARISH")
        self.assertEqual(snapshot["futures_flow_15m_sign"], "BULLISH")
        self.assertEqual(snapshot["futures_flow_1h_sign"], "BEARISH")
        self.assertEqual(snapshot["spot_flow_15m_alignment"], "ALIGNED")
        self.assertEqual(snapshot["spot_flow_1h_alignment"], "OPPOSED")
        self.assertEqual(snapshot["futures_flow_15m_alignment"], "ALIGNED")
        self.assertEqual(snapshot["futures_flow_1h_alignment"], "OPPOSED")

        numeric_origin = {
            **origin,
            "flow_spot_15m": 12.5,
            "flow_spot_1h": -7,
            "flow_futures_15m": "0",
            "flow_futures_1h": "-2.5",
        }
        numeric = APP.HistoricalReplayEngine._build_replay_entry_precondition_snapshot(
            numeric_origin, case,
        )
        self.assertEqual(numeric["spot_flow_15m_sign"], "POSITIVE")
        self.assertEqual(numeric["spot_flow_1h_sign"], "NEGATIVE")
        self.assertEqual(numeric["futures_flow_15m_sign"], "ZERO")
        self.assertEqual(numeric["futures_flow_1h_sign"], "NEGATIVE")
        self.assertEqual(numeric["spot_flow_15m_alignment"], "ALIGNED")
        self.assertEqual(numeric["spot_flow_1h_alignment"], "OPPOSED")
        self.assertEqual(numeric["futures_flow_15m_alignment"], "NEUTRAL")
        self.assertEqual(numeric["futures_flow_1h_alignment"], "OPPOSED")

    def test_entry_precondition_snapshot_rejects_future_reversal_and_choch_events(self):
        candidate_ms = 1_800_000_000_000
        origin = {
            "close_time_ms": candidate_ms,
            "entry_decision_candidate_setup_is_new": True,
            "decision_engine_v2_reversal_long_event_type": "SWEEP_RECLAIM",
            "decision_engine_v2_reversal_long_sweep_detected": True,
            "decision_engine_v2_reversal_long_reclaim_confirmed": True,
            "decision_engine_v2_reversal_long_directional_rejection_confirmed": True,
            "decision_engine_v2_reversal_long_event_candle_closed": True,
            "decision_engine_v2_reversal_long_event_time_ms": candidate_ms + 60_000,
            "decision_engine_v2_reversal_long_choch_confirmed": True,
            "decision_engine_v2_reversal_long_choch_evaluation_state": "CONFIRMED",
            "decision_engine_v2_reversal_long_choch_time_ms": candidate_ms + 120_000,
            "decision_engine_v2_reversal_long_choch_timeframe": "1H",
            "decision_engine_v2_reversal_long_choch_level": 100.0,
        }
        snapshot = APP.HistoricalReplayEngine._build_replay_entry_precondition_snapshot(
            origin, {"candidate_time_ms": candidate_ms, "side": "LONG"},
        )
        self.assertTrue(snapshot["lookahead_safe"])
        self.assertEqual(
            snapshot["v2_reversal_long_event_time_integrity"],
            "FUTURE_TIMESTAMP_REJECTED",
        )
        self.assertIsNone(snapshot["v2_reversal_long_sweep_detected"])
        self.assertIsNone(snapshot["v2_reversal_long_reclaim_confirmed"])
        self.assertEqual(
            snapshot["v2_reversal_long_choch_time_integrity"],
            "FUTURE_TIMESTAMP_REJECTED",
        )
        self.assertIsNone(snapshot["v2_reversal_long_choch_confirmed"])
        self.assertIsNone(snapshot["v2_reversal_long_choch_level"])

        asof_origin = {
            **origin,
            "decision_engine_v2_reversal_long_event_time_ms": candidate_ms,
            "decision_engine_v2_reversal_long_choch_time_ms": candidate_ms,
        }
        asof = APP.HistoricalReplayEngine._build_replay_entry_precondition_snapshot(
            asof_origin, {"candidate_time_ms": candidate_ms, "side": "LONG"},
        )
        self.assertEqual(asof["v2_reversal_long_event_time_integrity"], "AS_OF_CANDIDATE")
        self.assertTrue(asof["v2_reversal_long_sweep_detected"])
        self.assertEqual(asof["v2_reversal_long_choch_time_integrity"], "AS_OF_CANDIDATE")
        self.assertTrue(asof["v2_reversal_long_choch_confirmed"])

    def test_entry_precondition_audit_compares_stop_and_tp1_by_asof_factor(self):
        cases = [
            {
                "source": "TREND", "path_first_event": "STOP",
                "mfe_r_to_first_event": 0.2, "mae_r_to_first_event": 0.9,
                "path_complete": True,
                "entry_precondition_snapshot": {
                    "lookahead_safe": True, "status": "AS_OF_CANDIDATE_SNAPSHOT",
                    "v2_daily_bias": "BEARISH", "v2_trend_state": "ENTRY_CANDIDATE",
                    "v2_funding_rate_percent": 0.01,
                    "futures_flow_1h_sign": "BEARISH",
                    "spot_flow_15m_alignment": "OPPOSED",
                    "spot_flow_1h_alignment": "ALIGNED",
                    "futures_flow_15m_alignment": "OPPOSED",
                    "futures_flow_1h_alignment": "OPPOSED",
                },
            },
            {
                "source": "TREND", "path_first_event": "TP1",
                "mfe_r_to_first_event": 1.0, "mae_r_to_first_event": 0.2,
                "path_complete": True,
                "entry_precondition_snapshot": {
                    "lookahead_safe": True, "status": "AS_OF_CANDIDATE_SNAPSHOT",
                    "v2_daily_bias": "BULLISH", "v2_trend_state": "ENTRY_CANDIDATE",
                    "v2_funding_rate_percent": 0.02,
                    "futures_flow_1h_sign": "BULLISH",
                    "spot_flow_15m_alignment": "ALIGNED",
                    "spot_flow_1h_alignment": "ALIGNED",
                    "futures_flow_15m_alignment": "ALIGNED",
                    "futures_flow_1h_alignment": "ALIGNED",
                },
            },
            {
                "source": "TREND", "path_first_event": "STOP",
                "mfe_r_to_first_event": 0.1, "mae_r_to_first_event": 1.0,
                "path_complete": True,
                "entry_precondition_snapshot": {
                    "lookahead_safe": False, "status": "FUTURE_SNAPSHOT_REJECTED",
                    "v2_daily_bias": "BULLISH",
                },
            },
        ]
        audit = APP.HistoricalReplayEngine._build_replay_entry_precondition_audit(cases)
        self.assertEqual(audit["entry_case_count"], 3)
        self.assertEqual(audit["candidate_time_snapshot_count"], 2)
        self.assertEqual(audit["missing_or_rejected_snapshot_count"], 1)
        self.assertEqual(
            audit["by_module_and_factor"]["TREND"]["v2_daily_bias"]["BEARISH"]["stop_first_count"],
            1,
        )
        self.assertEqual(
            audit["by_module_and_factor"]["TREND"]["v2_daily_bias"]["BULLISH"]["tp1_first_count"],
            1,
        )
        self.assertEqual(audit["numeric_metrics_by_module_outcome"]["TREND"]["STOP_FIRST"]["v2_funding_rate_percent"]["median"], 0.01)
        self.assertEqual(
            audit["by_module_and_factor"]["TREND"]["futures_flow_1h_sign"]["BEARISH"]["stop_first_count"],
            1,
        )
        self.assertEqual(
            audit["by_module_and_factor"]["TREND"]["futures_flow_1h_sign"]["BULLISH"]["tp1_first_count"],
            1,
        )
        self.assertEqual(
            audit["by_module_and_factor"]["TREND"]["spot_flow_15m_alignment"]["OPPOSED"]["stop_first_count"],
            1,
        )
        self.assertEqual(
            audit["by_module_and_factor"]["TREND"]["spot_flow_1h_alignment"]["ALIGNED"]["tp1_first_count"],
            1,
        )
        self.assertEqual(
            audit["by_module_and_factor"]["TREND"]["futures_flow_15m_alignment"]["OPPOSED"]["stop_first_count"],
            1,
        )
        self.assertEqual(
            audit["by_module_and_factor"]["TREND"]["futures_flow_1h_alignment"]["ALIGNED"]["tp1_first_count"],
            1,
        )
        self.assertFalse(audit["decision_engine_v2_changed"])

    def test_intermediate_pullback_replay_audit_detects_retest_blocker_and_stop_rr_impact(self):
        confirmed = 1_700_000_000_000
        swing = {
            "swing_id": "4H:LOW:1700000000000",
            "layer": "INTERMEDIATE",
            "role": "PULLBACK_LOW",
            "type": "LOW",
            "price": 100.0,
            "pivot_time_ms": confirmed - 4 * 60 * 60 * 1000,
            "confirmed_at_ms": confirmed,
            "parent_major_swing_id": "4H:LOW:1699990000000",
            "major_leg_direction": "BULLISH",
            "intermediate_entry_candidate_eligible": True,
            "intermediate_entry_candidate_side": "LONG",
            "excursion_atr_multiple": 2.0,
        }

        def row(offset, low, close, *, trend="WAIT_SPOT_FUTURES_FLOW", applied=False,
                stop=None, rr=None, base_stop=95.0, base_rr=2.0, entry_side=None):
            stamp = confirmed + offset
            return {
                "close_time_ms": stamp,
                "time_utc": datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat(),
                "structure_4h_latest_intermediate_entry_candidate_id": swing["swing_id"],
                "structure_4h_active_major_swing_id": swing["parent_major_swing_id"],
                "replay_low": low,
                "replay_high": close + 1.0,
                "replay_close": close,
                "price": close,
                "decision_engine_v2_atr_15m": 1.0,
                "decision_engine_v2_atr_4h": 10.0,
                "decision_engine_v2_trend_state": trend,
                "decision_engine_v2_major_wave_context_status": (
                    "APPLIED_TO_TREND_STOP_REFERENCE" if applied else "ACTIVE_PULLBACK_CONTEXT_AVAILABLE"
                ),
                "decision_engine_v2_major_wave_context_applied": applied,
                "decision_engine_v2_entry_state": "STRUCTURAL_CANDIDATE_REPLAY_ONLY",
                "decision_engine_v2_entry_source": "TREND" if applied else "—",
                "decision_engine_v2_entry_side": entry_side or ("LONG" if applied else "—"),
                "decision_engine_v2_daily_bias": "BULLISH",
                "structure_1h": "BULLISH_HH_HL",
                "structure_4h": "BULLISH_HH_HL",
                "decision_engine_v2_trend_plan_entry": 105.0 if applied else None,
                "decision_engine_v2_trend_plan_stop_loss": stop,
                "decision_engine_v2_trend_plan_take_profit_1": 125.0 if applied else None,
                "decision_engine_v2_trend_plan_risk_reward_1": rr,
                "decision_engine_v2_trend_base_stop_loss": base_stop,
                "decision_engine_v2_trend_base_risk_reward_1": base_rr,
                "decision_engine_v2_trend_stop_risk_expansion": (
                    abs(105.0 - stop) - abs(105.0 - base_stop) if applied and stop is not None else None
                ),
                "decision_engine_v2_trend_risk_reward_delta": rr - base_rr if applied and rr is not None else None,
                "decision_engine_v2_major_wave_stop_reference_price": 100.0 if applied else None,
            }

        rows = [
            row(15 * 60 * 1000, 103.0, 104.0),
            row(30 * 60 * 1000, 102.0, 106.0),
            # Intermediate candidate is LONG, but V2 selects a SHORT Trend plan here.
            row(45 * 60 * 1000, 100.5, 106.0, trend="ENTRY_CANDIDATE",
                applied=True, stop=107.0, rr=1.67, base_stop=105.0, base_rr=2.0,
                entry_side="SHORT"),
            # A separate same-side Trend candidate must remain counted as aligned.
            row(60 * 60 * 1000, 101.0, 106.0, trend="ENTRY_CANDIDATE",
                applied=True, stop=93.0, rr=1.67, base_stop=95.0, base_rr=2.0,
                entry_side="LONG"),
            # Zone break after the retest must update the candidate lifecycle.
            # Low pierces the LONG zone while the close remains above the 100 pivot.
            row(75 * 60 * 1000, 97.0, 101.0, trend="WAIT_1H_4H_ALIGNMENT"),
        ]
        audit = APP.HistoricalReplayEngine._build_intermediate_pullback_replay_audit(
            rows, [{"event_type": "4H_SWING_CONFIRMED", "swing": swing}],
        )
        candidate = audit["candidates"][0]
        self.assertEqual(candidate["status"], "RETESTED_THEN_ZONE_BROKEN")
        self.assertEqual(candidate["lifecycle_state"], "RETESTED_THEN_ZONE_BROKEN")
        self.assertEqual(candidate["first_zone_break_relation_to_retest"], "AFTER_FIRST_RETEST")
        self.assertEqual(candidate["first_retest"]["trend_state"], "WAIT_SPOT_FUTURES_FLOW")
        self.assertFalse(candidate["first_retest"]["major_wave_context_applied"])
        self.assertEqual(candidate["first_retest"]["time_utc"], rows[1]["time_utc"])
        self.assertEqual(candidate["first_zone_break"]["time_utc"], rows[4]["time_utc"])
        self.assertEqual(audit["context_applied_candidate_count"], 1)
        self.assertEqual(audit["trend_entry_candidate_bars"], 1)
        self.assertEqual(audit["trend_entry_candidate_any_side_bars"], 2)
        self.assertEqual(audit["trend_entry_candidate_opposite_side_bars"], 1)
        self.assertEqual(audit["trend_selected_entry_bars"], 1)
        self.assertEqual(audit["trend_selected_entry_any_side_bars"], 2)
        self.assertEqual(audit["trend_selected_entry_opposite_side_bars"], 1)
        self.assertEqual(len(audit["trend_side_mismatch_samples"]), 1)
        self.assertAlmostEqual(
            candidate["trend_plan_samples_after_context_application"][0]["risk_reward_delta"],
            -0.33, places=6,
        )
        self.assertEqual(rows[1]["intermediate_replay_zone_state"], "RETEST_CONFIRMED_THIS_BAR")
        self.assertEqual(rows[1]["intermediate_replay_v2_blocker"], "WAIT_SPOT_FUTURES_FLOW")
        self.assertEqual(rows[2]["intermediate_replay_zone_state"], "RETEST_CONFIRMED_THIS_BAR")
        self.assertEqual(rows[3]["intermediate_replay_zone_state"], "RETEST_CONFIRMED_THIS_BAR")
        self.assertEqual(rows[4]["intermediate_replay_zone_state"], "ZONE_BROKEN_THIS_BAR")
        self.assertEqual(audit["retested_then_zone_broken_count"], 1)
        self.assertEqual(audit["verified_fill_count"], 0)

    def test_intermediate_pullback_replay_audit_distinguishes_zone_break_and_expiry(self):
        confirmed = 1_700_000_000_000
        broken_swing = {
            "swing_id": "4H:LOW:1700000000000",
            "layer": "INTERMEDIATE", "role": "PULLBACK_LOW", "type": "LOW",
            "price": 100.0, "pivot_time_ms": confirmed - 10_000,
            "confirmed_at_ms": confirmed, "parent_major_swing_id": "MAJOR_A",
            "intermediate_entry_candidate_eligible": True,
            "intermediate_entry_candidate_side": "LONG",
        }
        waiting_swing = {
            **broken_swing,
            "swing_id": "4H:HIGH:1700000000000",
            "role": "PULLBACK_HIGH", "type": "HIGH", "price": 120.0,
            "parent_major_swing_id": "MAJOR_B",
            "intermediate_entry_candidate_side": "SHORT",
        }

        def make_row(stamp, candidate_id, major_id, *, low, high, close):
            return {
                "close_time_ms": stamp,
                "time_utc": datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat(),
                "structure_4h_latest_intermediate_entry_candidate_id": candidate_id,
                "structure_4h_active_major_swing_id": major_id,
                "replay_low": low, "replay_high": high, "replay_close": close, "price": close,
                "decision_engine_v2_atr_15m": 1.0, "decision_engine_v2_atr_4h": 10.0,
                "decision_engine_v2_trend_state": "WAIT_1H_4H_ALIGNMENT",
                "decision_engine_v2_major_wave_context_applied": False,
            }

        rows = [
            make_row(confirmed + 15 * 60 * 1000, broken_swing["swing_id"], "MAJOR_A",
                     low=97.0, high=105.0, close=101.0),
            make_row(confirmed + 30 * 60 * 1000, waiting_swing["swing_id"], "MAJOR_B",
                     low=116.0, high=117.0, close=116.5),
            make_row(confirmed + 45 * 60 * 1000, "", "MAJOR_B",
                     low=119.0, high=123.0, close=121.0),
        ]
        audit = APP.HistoricalReplayEngine._build_intermediate_pullback_replay_audit(
            rows,
            [
                {"event_type": "4H_SWING_CONFIRMED", "swing": broken_swing},
                {"event_type": "4H_SWING_CONFIRMED", "swing": waiting_swing},
            ],
        )
        by_id = {item["swing_id"]: item for item in audit["candidates"]}
        self.assertEqual(by_id[broken_swing["swing_id"]]["status"], "ZONE_BROKEN_WITHOUT_RETEST")
        self.assertEqual(by_id[waiting_swing["swing_id"]]["status"], "EXPIRED_WITHOUT_RETEST")
        self.assertEqual(
            by_id[waiting_swing["swing_id"]]["expiry_reason"],
            "NO_LONGER_SELECTED_AS_ACTIVE_CANDIDATE",
        )
        self.assertEqual(rows[0]["intermediate_replay_zone_state"], "ZONE_BROKEN_THIS_BAR")

    def test_intermediate_pullback_replay_audit_recovers_warmup_candidate_without_event(self):
        confirmed = 1_700_000_000_000
        swing_id = "4H:LOW:1700000000000"
        row = {
            "close_time_ms": confirmed + 15 * 60 * 1000,
            "time_utc": datetime.fromtimestamp(
                (confirmed + 15 * 60 * 1000) / 1000, timezone.utc,
            ).isoformat(),
            "structure_4h_latest_intermediate_entry_candidate_id": swing_id,
            "structure_4h_latest_intermediate_entry_candidate_side": "LONG",
            "structure_4h_latest_intermediate_entry_candidate_price": 100.0,
            "structure_4h_latest_intermediate_entry_candidate_pivot_time_ms": confirmed - 8 * 60 * 60 * 1000,
            "structure_4h_latest_intermediate_entry_candidate_confirmed_at_ms": confirmed,
            "structure_4h_latest_intermediate_entry_candidate_parent_major_id": "MAJOR_A",
            "structure_4h_active_major_leg_direction": "BULLISH",
            "decision_engine_v2_atr_15m": 1.0,
            "decision_engine_v2_atr_4h": 10.0,
            "replay_low": 103.0,
            "replay_high": 106.0,
            "replay_close": 104.0,
            "price": 104.0,
            "decision_engine_v2_trend_state": "WAIT_1H_4H_ALIGNMENT",
            "decision_engine_v2_major_wave_context_applied": False,
        }
        audit = APP.HistoricalReplayEngine._build_intermediate_pullback_replay_audit(
            [row], [],
        )
        self.assertEqual(audit["candidate_event_count"], 1)
        self.assertEqual(audit["active_candidate_count"], 1)
        self.assertEqual(audit["candidates"][0]["candidate_source"], "TIMELINE_WARMUP_CONTEXT")
        self.assertEqual(audit["candidates"][0]["status"], "WAITING_AT_REPLAY_END")
        self.assertEqual(row["intermediate_replay_zone_state"], "WAITING_FOR_RETEST")

    def test_intermediate_pullback_replay_audit_rejects_pre_confirmation_rows(self):
        confirmed = 1_700_000_000_000
        swing = {
            "swing_id": "4H:LOW:1700000000000",
            "layer": "INTERMEDIATE", "role": "PULLBACK_LOW", "type": "LOW",
            "price": 100.0, "pivot_time_ms": confirmed - 100_000,
            "confirmed_at_ms": confirmed, "parent_major_swing_id": "MAJOR_A",
            "intermediate_entry_candidate_eligible": True,
            "intermediate_entry_candidate_side": "LONG",
        }
        row = {
            "close_time_ms": confirmed - 1,
            "structure_4h_latest_intermediate_entry_candidate_id": swing["swing_id"],
            "decision_engine_v2_atr_15m": 1.0, "decision_engine_v2_atr_4h": 10.0,
            "replay_low": 100.5, "replay_high": 102.0, "replay_close": 101.0,
            "decision_engine_v2_trend_state": "WAIT_1H_4H_ALIGNMENT",
            "decision_engine_v2_major_wave_context_applied": False,
        }
        audit = APP.HistoricalReplayEngine._build_intermediate_pullback_replay_audit(
            [row], [{"event_type": "4H_SWING_CONFIRMED", "swing": swing}],
        )
        self.assertEqual(audit["active_candidate_count"], 0)
        self.assertEqual(audit["candidates"][0]["status"], "NOT_OBSERVED_AS_ACTIVE_CANDIDATE")
        self.assertEqual(row["intermediate_replay_zone_state"], "CANDIDATE_NOT_CONFIRMED_AS_OF")


    def test_candidate_setup_tracker_counts_same_setup_once_across_multiple_bars(self):
        registry = {}
        first, first_bars = APP.HistoricalReplayEngine._record_candidate_setup(
            registry, "REVERSAL:LONG:12345", "LONG", "REVERSAL_EARLY",
            "2026-11-20T00:00:00+00:00", 100.0,
        )
        second, second_bars = APP.HistoricalReplayEngine._record_candidate_setup(
            registry, "REVERSAL:LONG:12345", "LONG", "REVERSAL_CONFIRMED",
            "2026-11-20T00:15:00+00:00", 101.0,
        )
        self.assertTrue(first)
        self.assertEqual(first_bars, 1)
        self.assertFalse(second)
        self.assertEqual(second_bars, 2)
        self.assertEqual(len(registry), 1)
        self.assertEqual(registry["REVERSAL:LONG:12345"]["bars"], 2)
        self.assertEqual(
            registry["REVERSAL:LONG:12345"]["source_counts"],
            {"REVERSAL_EARLY": 1, "REVERSAL_CONFIRMED": 1},
        )


    def test_historical_key_levels_are_used_only_as_of_capture_and_within_range_ttl(self):
        captured = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
        snapshot = {
            "range_code": "24h",
            "captured_at_ms": captured,
            "row_count": 2,
            "validation_status": "DOM_VALIDATED",
            "range_label_validation": "VERIFIED_AT_ANALYSIS",
            "payload": {
                "range_label_validation": "VERIFIED_AT_ANALYSIS",
                "expected_range_label": "24 hour",
                "detected_range_label": "24 hour",
                "row_count": 2,
                "dom_validation": {
                    "status": "DOM_VALIDATED", "row_count": 2, "valid_row_count": 2,
                },
                "levels": [
                    {"side": "SHORT", "price_display": "102,000",
                     "value_display": "12.4M", "distance_pct": "+2.0%",
                     "raw_row": "SHORT 102000 12.4M +2.0%"},
                    {"side": "LONG", "price_display": "98,000",
                     "value_display": "8.7M", "distance_pct": "-2.0%",
                     "raw_row": "LONG 98000 8.7M -2.0%"},
                ],
            },
        }
        engine = APP.HistoricalReplayEngine
        live = engine._historical_liquidation_context(
            {"24h": snapshot}, captured + 15 * 60 * 1000, 100000.0,
            APP.BTCAnalysisEngine,
        )
        self.assertEqual(live["usable_ranges"], ["24h"])
        self.assertEqual(len(live["long_zones"]), 1)
        self.assertEqual(len(live["short_zones"]), 1)
        self.assertEqual(live["snapshots_used"][0]["captured_at_ms"], captured)

        future = engine._historical_liquidation_context(
            {"24h": snapshot}, captured - 1, 100000.0, APP.BTCAnalysisEngine,
        )
        self.assertEqual(future["usable_ranges"], [])
        self.assertEqual(future["rejected_ranges"]["24h"], "FUTURE_SNAPSHOT_BLOCKED")

        stale = engine._historical_liquidation_context(
            {"24h": snapshot}, captured + engine.KEY_LEVEL_MAX_AGE_MS["24h"] + 1,
            100000.0, APP.BTCAnalysisEngine,
        )
        self.assertEqual(stale["usable_ranges"], [])
        self.assertEqual(stale["rejected_ranges"]["24h"], "SNAPSHOT_EXPIRED")

        invalid = dict(snapshot)
        invalid["range_label_validation"] = "FAILED_OR_INCOMPLETE"
        rejected = engine._historical_liquidation_context(
            {"24h": invalid}, captured + 1000, 100000.0, APP.BTCAnalysisEngine,
        )
        self.assertEqual(rejected["usable_ranges"], [])
        self.assertEqual(rejected["rejected_ranges"]["24h"], "RANGE_LABEL_NOT_VERIFIED")

    @staticmethod
    def _kline(open_ms, interval_ms, delta_quote=10.0):
        close_ms = open_ms + interval_ms - 1
        total_quote = 100.0
        taker_buy_quote = (total_quote + delta_quote) / 2.0
        return [
            open_ms, "100", "102", "99", "101", "1",
            close_ms, str(total_quote), 10, "0.5", str(taker_buy_quote), "0",
        ]

    def test_historical_metric_pagination_stops_on_repeated_terminal_page(self):
        calls = []

        def paged(path, params, api_key=None):
            calls.append(dict(params))
            if len(calls) == 1:
                return [
                    {"timestamp": 100, "sumOpenInterest": "10"},
                    {"timestamp": 200, "sumOpenInterest": "11"},
                ]
            # Simulate an overlapping/stale page returned by the API after
            # the cursor has already advanced past timestamp 200.
            return [
                {"timestamp": 200, "sumOpenInterest": "11"},
                {"timestamp": 200, "sumOpenInterest": "11"},
            ]

        with patch.object(APP.HistoricalReplayProvider, "_request_metric_json",
                          side_effect=paged):
            rows = APP.HistoricalReplayProvider._fetch_metric_series(
                "/futures/data/openInterestHist",
                100,
                300,
                period="",
                timestamp_field="timestamp",
                limit=2,
            )

        self.assertEqual([row["timestamp"] for row in rows], [100, 200])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["startTime"], 201)

    def test_historical_metric_pagination_splits_period_windows_at_api_limit(self):
        period_ms = 15 * 60 * 1000
        start = 1_700_000_000_000
        end = start + period_ms * 1200 - 1
        source_rows = [
            {"timestamp": start + index * period_ms,
             "sumOpenInterest": str(1000 + index)}
            for index in range(1200)
        ]
        calls = []

        def paged(path, params, api_key=None):
            calls.append(dict(params))
            return [
                dict(row) for row in source_rows
                if params["startTime"] <= row["timestamp"] <= params["endTime"]
            ]

        with patch.object(APP.HistoricalReplayProvider, "_request_metric_json",
                          side_effect=paged), \
             patch.object(APP.time, "sleep", return_value=None):
            rows = APP.HistoricalReplayProvider._fetch_metric_series(
                "/futures/data/openInterestHist",
                start,
                end,
                period="15m",
                timestamp_field="timestamp",
                limit=500,
            )

        self.assertEqual(len(rows), 1200)
        self.assertEqual([row["timestamp"] for row in rows],
                         [row["timestamp"] for row in source_rows])
        self.assertEqual(len(calls), 3)
        self.assertEqual([call["limit"] for call in calls], [500, 500, 500])
        self.assertEqual(calls[0]["endTime"] + 1, calls[1]["startTime"])
        self.assertEqual(calls[1]["endTime"] + 1, calls[2]["startTime"])
        self.assertEqual(calls[-1]["endTime"], end)

    def test_historical_metric_request_stops_host_fallback_on_ip_rate_limit(self):
        calls = []

        def rate_limited(request, timeout):
            calls.append(request.full_url)
            raise HTTPError(
                request.full_url, 429, "Too Many Requests",
                {"Retry-After": "30"}, None,
            )

        with patch.object(APP, "urlopen", side_effect=rate_limited):
            with self.assertRaisesRegex(RuntimeError, "HTTP 429.*Retry-After=30"):
                APP.HistoricalReplayProvider._request_metric_json(
                    "/futures/data/openInterestHist",
                    {"symbol": "BTCUSDT", "period": "15m"},
                )
        self.assertEqual(len(calls), 1)

    def test_historical_metric_request_sends_only_the_api_key_header_for_top_trader(self):
        captured = {}

        class FakeResponse:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def read(self):
                return b"[]"

        def success(request, timeout):
            captured["url"] = request.full_url
            captured["api_key_header"] = request.get_header("X-mbx-apikey")
            captured["timeout"] = timeout
            return FakeResponse()

        with patch.object(APP, "urlopen", side_effect=success):
            result = APP.HistoricalReplayProvider._request_metric_json(
                "/futures/data/topLongShortPositionRatio",
                {"symbol": "BTCUSDT", "period": "1h"},
                api_key="LOCAL_READ_ONLY_KEY",
            )
        self.assertEqual(result, [])
        self.assertEqual(captured["api_key_header"], "LOCAL_READ_ONLY_KEY")
        self.assertNotIn("LOCAL_READ_ONLY_KEY", captured["url"])

    def test_hybrid_entry_audit_compares_same_setup_early_and_delayed_execution(self):
        candidate_ms = 900_000

        def stamp(offset_ms):
            return datetime.fromtimestamp(
                (candidate_ms + offset_ms) / 1000.0, timezone.utc,
            ).isoformat(timespec="milliseconds")

        def candle(offset_ms, open_, high, low, close):
            return {
                "time_ms": candidate_ms + offset_ms,
                "time_utc": stamp(offset_ms),
                "open": open_, "high": high, "low": low, "close": close,
            }

        early = {
            "setup_id": "REVERSAL:LONG:900000",
            "side": "LONG",
            "source": "REVERSAL_EARLY",
            "candidate_time_ms": candidate_ms,
            "entry_time_utc": stamp(60_000),
            "estimated_fill_price": 100.0,
            "stop_loss": 90.0,
            "take_profit_1": 120.0,
            "outcome": "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        }
        delayed = {
            "setup_id": early["setup_id"],
            "side": "LONG",
            "estimated_entry_time_utc": stamp(240_000),
            "estimated_entry_price": 99.0,
            "risk_reward_1": 21.0 / 9.0,
            "max_adverse_excursion_r": 0.8,
            "max_favorable_excursion_after_entry_bar_r": 1.2,
            "outcome": "STOP_BEFORE_TP1",
        }
        minutes = [
            candle(60_000, 100.0, 102.0, 99.0, 101.0),
            candle(120_000, 101.0, 105.0, 99.0, 104.0),
            candle(180_000, 104.0, 121.0, 103.0, 120.0),
            candle(240_000, 120.0, 121.0, 98.0, 100.0),
            candle(300_000, 100.0, 102.0, 99.0, 101.0),
        ]

        result = APP.HistoricalReplayEngine._build_hybrid_entry_audit(
            [early],
            {"PULLBACK_25": {"cases": [delayed]}},
            minutes,
            horizon=1,
            tape_end_ms=candidate_ms + 300_000,
        )
        summary = result["by_depth"]["PULLBACK_25"]
        record = result["cases_by_setup"][early["setup_id"]]["PULLBACK_25"]

        self.assertEqual(summary["paired_entry_touch_count"], 1)
        self.assertEqual(summary["paired_resolved_outcome_count"], 1)
        self.assertEqual(
            summary["paired_outcome_transitions"],
            {"EARLY_TP1_TO_DELAYED_STOP": 1},
        )
        self.assertAlmostEqual(record["entry_price_improvement_r"], 0.1, places=4)
        self.assertAlmostEqual(record["early_risk_reward_1"], 2.0, places=4)
        self.assertAlmostEqual(record["risk_reward_1_delta"], (21.0 / 9.0) - 2.0, places=4)
        self.assertAlmostEqual(record["early_mae_after_entry_bar_r"], 0.1, places=4)
        # The TP1 terminal candle is excluded from MFE, matching the Delayed policy.
        self.assertAlmostEqual(record["early_mfe_after_entry_bar_r"], 0.5, places=4)
        self.assertEqual(record["early_outcome_consistent_with_baseline"], True)
        self.assertEqual(result["verified_fill_count"], 0)

    def test_hybrid_entry_audit_does_not_resolve_ambiguous_terminal_outcomes(self):
        candidate_ms = 900_000

        def stamp(offset_ms):
            return datetime.fromtimestamp(
                (candidate_ms + offset_ms) / 1000.0, timezone.utc,
            ).isoformat(timespec="milliseconds")

        early = {
            "setup_id": "REVERSAL:SHORT:900000",
            "side": "SHORT",
            "source": "REVERSAL_EARLY",
            "candidate_time_ms": candidate_ms,
            "entry_time_utc": stamp(60_000),
            "estimated_fill_price": 100.0,
            "stop_loss": 110.0,
            "take_profit_1": 80.0,
            "outcome": "TP1_THEN_STOP_BEFORE_TP2",
        }
        delayed = {
            "setup_id": early["setup_id"],
            "side": "SHORT",
            "estimated_entry_time_utc": stamp(240_000),
            "estimated_entry_price": 99.0,
            "risk_reward_1": 1.9,
            "max_adverse_excursion_r": None,
            "max_favorable_excursion_after_entry_bar_r": None,
            "outcome": "ENTRY_AND_TP1_SAME_1M_CANDLE_AMBIGUOUS",
        }
        minutes = [
            {
                "time_ms": candidate_ms + 60_000,
                "time_utc": stamp(60_000),
                "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            },
            {
                "time_ms": candidate_ms + 120_000,
                "time_utc": stamp(120_000),
                "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0,
            },
        ]
        result = APP.HistoricalReplayEngine._build_hybrid_entry_audit(
            [early],
            {"PULLBACK_25": {"cases": [delayed]}},
            minutes,
            horizon=1,
            tape_end_ms=candidate_ms + 180_000,
        )
        summary = result["by_depth"]["PULLBACK_25"]
        record = result["cases_by_setup"][early["setup_id"]]["PULLBACK_25"]

        self.assertEqual(summary["paired_resolved_outcome_count"], 0)
        self.assertEqual(summary["paired_outcome_transitions"], {})
        self.assertEqual(record["delayed_outcome_class"], "UNRESOLVED")
        self.assertEqual(record["outcome_transition"], "NOT_PAIRED")
        self.assertEqual(result["verified_fill_count"], 0)

    def test_entry_failure_diagnosis_measures_excursions_and_post_stop_tp1(self):
        candidate_ms = 900_000

        def stamp(offset_ms):
            return datetime.fromtimestamp(
                (candidate_ms + offset_ms) / 1000.0, timezone.utc,
            ).isoformat(timespec="milliseconds")

        def candle(offset_ms, high, low, close=100.0):
            return {
                "time_ms": candidate_ms + offset_ms,
                "time_utc": stamp(offset_ms),
                "replay_open": 100.0,
                "replay_high": high,
                "replay_low": low,
                "replay_close": close,
            }

        case = {
            "setup_id": "REVERSAL:LONG:EFD-1",
            "source": "REVERSAL_EARLY",
            "side": "LONG",
            "candidate_time_ms": candidate_ms,
            "entry_time_utc": stamp(60_000),
            "outcome_time_utc": stamp(240_000),
            "estimated_fill_price": 100.0,
            "stop_loss": 90.0,
            "take_profit_1": 120.0,
            "execution_timeframe": "1m",
            "outcome": "STOP_BEFORE_TP1",
        }
        # Entry and Stop candles deliberately contain extreme wicks. They must
        # not leak into the pre-stop MFE/MAE because intrabar order is unknown.
        minutes = [
            candle(60_000, 115.0, 80.0),
            candle(120_000, 104.0, 97.0),
            candle(180_000, 105.0, 98.0),
            candle(240_000, 110.0, 89.0),
            candle(300_000, 110.0, 98.0, close=101.0),
            candle(360_000, 121.0, 100.0, close=115.0),
        ]

        result = APP.HistoricalReplayEngine._diagnose_entry_failures(
            [case], minutes, max_forward_bars=1,
            execution_window_end_ms=candidate_ms + 360_000,
        )
        diagnosis = case["entry_failure_diagnosis"]

        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["stop_case_count"], 1)
        self.assertEqual(diagnosis["diagnosis"], "STOP_TOO_TIGHT_OR_SWEEP")
        self.assertEqual(diagnosis["post_stop_tp1_reached"], True)
        self.assertEqual(diagnosis["post_stop_horizon_minutes"], 15)
        self.assertEqual(diagnosis["post_stop_horizon_anchor_time_ms"], candidate_ms + 240_000)
        self.assertEqual(diagnosis["post_stop_horizon_end_time_ms"], candidate_ms + 1_140_000)
        self.assertEqual(diagnosis["post_stop_first_tp1_time_ms"], candidate_ms + 360_000)
        self.assertEqual(diagnosis["post_stop_minutes_to_tp1_from_stop"], 2.0)
        self.assertEqual(diagnosis["post_stop_stop_level_reclaimed"], True)
        self.assertEqual(diagnosis["post_stop_minutes_to_stop_level_reclaim"], 1.0)
        self.assertEqual(diagnosis["post_stop_entry_level_reclaimed"], True)
        self.assertEqual(diagnosis["post_stop_minutes_to_entry_level_reclaim"], 1.0)
        self.assertEqual(diagnosis["post_stop_favorable_close_count"], 2)
        self.assertEqual(diagnosis["post_stop_adverse_close_count"], 0)
        self.assertEqual(diagnosis["evidence_state"], "PRE_STOP_AND_POST_STOP_TAPE_READY")
        self.assertEqual(diagnosis["pre_stop_observation_count"], 2)
        self.assertAlmostEqual(diagnosis["mfe_before_stop_r"], 0.5, places=4)
        self.assertAlmostEqual(diagnosis["mae_before_stop_r"], 0.3, places=4)
        self.assertAlmostEqual(diagnosis["tp1_distance_progress_before_stop_pct"], 25.0, places=2)
        self.assertEqual(result["by_source"]["REVERSAL_EARLY"]["stop_case_count"], 1)
        self.assertEqual(result["by_side"]["LONG"]["stop_case_count"], 1)
        self.assertEqual(
            result["by_source_side"]["REVERSAL_EARLY|LONG"]["post_stop_tp1_reached_count"],
            1,
        )
        self.assertEqual(result["verified_fill_count"], 0)
        recovery = result["post_stop_recovery_audit"]
        self.assertEqual(recovery["version"], "POST_STOP_RECOVERY_AUDIT_1.2")
        self.assertEqual(recovery["tp1_reached_after_stop_count"], 1)
        self.assertEqual(recovery["both_levels_reclaimed_count"], 1)
        self.assertEqual(recovery["median_minutes_to_tp1_from_stop"], 2.0)

        chart_minutes = [
            {
                "time_ms": item["time_ms"],
                "open": item["replay_open"], "high": item["replay_high"],
                "low": item["replay_low"], "close": item["replay_close"],
            }
            for item in minutes
        ]
        path_audit, chart_data = APP.HistoricalReplayEngine._build_replay_chart_price_path_audit(
            [], {"cases": [case], "entry_failure_diagnosis": result},
            execution_candles_1m=chart_minutes,
            candles_15m=[], candles_4h=[], swing_events=[], system_events=[],
        )
        self.assertEqual(path_audit["post_stop_recovery_audit"]["tp1_reached_after_stop_count"], 1)
        self.assertEqual(path_audit["candles"]["1m_post_stop_recovery_detail_panel_count"], 1)
        recovery_panel = next(
            item for item in chart_data["detail_1m"]
            if item["id"] == "RECOVERY1M|REVERSAL:LONG:EFD-1"
        )
        self.assertEqual(recovery_panel["panel_type"], "POST_STOP_RECOVERY")
        marker_kinds = {item["kind"] for item in recovery_panel["markers"]}
        self.assertTrue({"stop", "reclaim", "tp1_hit"}.issubset(marker_kinds))

    def test_entry_failure_post_stop_reclaim_direction_is_inverted_for_short(self):
        candidate_ms = 900_000

        def stamp(offset_ms):
            return datetime.fromtimestamp(
                (candidate_ms + offset_ms) / 1000.0, timezone.utc,
            ).isoformat(timespec="milliseconds")

        def candle(offset_ms, high, low, close=100.0):
            return {
                "time_ms": candidate_ms + offset_ms,
                "time_utc": stamp(offset_ms),
                "replay_open": 100.0,
                "replay_high": high,
                "replay_low": low,
                "replay_close": close,
            }

        case = {
            "setup_id": "TREND:SHORT:EFD-SHORT-RECLAIM",
            "source": "TREND",
            "side": "SHORT",
            "candidate_time_ms": candidate_ms,
            "entry_time_utc": stamp(60_000),
            "outcome_time_utc": stamp(180_000),
            "estimated_fill_price": 100.0,
            "stop_loss": 110.0,
            "take_profit_1": 80.0,
            "execution_timeframe": "1m",
            "outcome": "STOP_BEFORE_TP1",
        }
        minutes = [
            candle(60_000, 115.0, 80.0, close=100.0),
            candle(120_000, 102.0, 98.0, close=100.0),
            candle(180_000, 111.0, 99.0, close=110.0),
            candle(240_000, 102.0, 97.0, close=99.0),
            candle(300_000, 105.0, 79.0, close=85.0),
        ]
        result = APP.HistoricalReplayEngine._diagnose_entry_failures(
            [case], minutes, max_forward_bars=1,
            execution_window_end_ms=candidate_ms + 300_000,
        )
        diagnosis = case["entry_failure_diagnosis"]
        self.assertEqual(diagnosis["post_stop_tp1_reached"], True)
        self.assertEqual(diagnosis["post_stop_minutes_to_tp1_from_stop"], 2.0)
        self.assertTrue(diagnosis["post_stop_stop_level_reclaimed"])
        self.assertTrue(diagnosis["post_stop_entry_level_reclaimed"])
        self.assertEqual(diagnosis["post_stop_minutes_to_entry_level_reclaim"], 1.0)
        self.assertEqual(result["post_stop_recovery_audit"]["tp1_reached_after_stop_count"], 1)

    def test_entry_failure_diagnosis_does_not_bridge_a_missing_minute(self):
        candidate_ms = 900_000

        def stamp(offset_ms):
            return datetime.fromtimestamp(
                (candidate_ms + offset_ms) / 1000.0, timezone.utc,
            ).isoformat(timespec="milliseconds")

        case = {
            "setup_id": "REVERSAL:SHORT:EFD-GAP",
            "source": "REVERSAL_CONFIRMED",
            "side": "SHORT",
            "candidate_time_ms": candidate_ms,
            "entry_time_utc": stamp(60_000),
            "outcome_time_utc": stamp(180_000),
            "estimated_fill_price": 100.0,
            "stop_loss": 110.0,
            "take_profit_1": 80.0,
            "execution_timeframe": "1m",
            "outcome": "STOP_BEFORE_TP1",
        }
        minutes = [
            {
                "time_ms": candidate_ms + 60_000,
                "replay_open": 100.0, "replay_high": 101.0,
                "replay_low": 99.0, "replay_close": 100.0,
            },
            # The +120s candle is intentionally missing.
            {
                "time_ms": candidate_ms + 180_000,
                "replay_open": 100.0, "replay_high": 111.0,
                "replay_low": 98.0, "replay_close": 101.0,
            },
        ]

        result = APP.HistoricalReplayEngine._diagnose_entry_failures(
            [case], minutes, max_forward_bars=1,
            execution_window_end_ms=candidate_ms + 180_000,
        )
        diagnosis = case["entry_failure_diagnosis"]

        self.assertEqual(result["status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(diagnosis["diagnosis"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(diagnosis["evidence_state"], "INSUFFICIENT_EVIDENCE")
        self.assertIsNone(diagnosis["mfe_before_stop_r"])
        self.assertEqual(result["insufficient_evidence_count"], 1)

    def test_entry_failure_diagnosis_keeps_post_stop_truncation_unknown(self):
        candidate_ms = 900_000

        def stamp(offset_ms):
            return datetime.fromtimestamp(
                (candidate_ms + offset_ms) / 1000.0, timezone.utc,
            ).isoformat(timespec="milliseconds")

        case = {
            "setup_id": "TREND:LONG:EFD-TRUNCATED",
            "source": "TREND",
            "side": "LONG",
            "candidate_time_ms": candidate_ms,
            "entry_time_utc": stamp(60_000),
            "outcome_time_utc": stamp(180_000),
            "estimated_fill_price": 100.0,
            "stop_loss": 90.0,
            "take_profit_1": 120.0,
            "execution_timeframe": "1m",
            "outcome": "STOP_BEFORE_TP1",
        }
        minutes = [
            {
                "time_ms": candidate_ms + 60_000,
                "replay_open": 100.0, "replay_high": 110.0,
                "replay_low": 89.0, "replay_close": 100.0,
            },
            {
                "time_ms": candidate_ms + 120_000,
                "replay_open": 100.0, "replay_high": 101.0,
                "replay_low": 99.0, "replay_close": 100.0,
            },
            {
                "time_ms": candidate_ms + 180_000,
                "replay_open": 100.0, "replay_high": 101.0,
                "replay_low": 89.0, "replay_close": 90.0,
            },
            {
                "time_ms": candidate_ms + 240_000,
                "replay_open": 90.0, "replay_high": 95.0,
                "replay_low": 89.0, "replay_close": 92.0,
            },
        ]

        result = APP.HistoricalReplayEngine._diagnose_entry_failures(
            [case], minutes, max_forward_bars=1,
            execution_window_end_ms=candidate_ms + 240_000,
        )
        diagnosis = case["entry_failure_diagnosis"]

        self.assertEqual(diagnosis["diagnosis"], "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE")
        self.assertEqual(diagnosis["post_stop_tp1_reached"], None)
        self.assertEqual(diagnosis["post_stop_path_state"], "TRUNCATED_AT_REPLAY_END")
        self.assertEqual(diagnosis["evidence_state"], "PRE_STOP_PATH_READY_POST_STOP_INCOMPLETE")
        self.assertEqual(result["by_source"]["TREND"]["post_stop_tp1_unknown_count"], 1)

    def test_adaptive_hybrid_entry_uses_only_prior_resolved_outcomes(self):
        strategies = ("EARLY", "PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50")
        rows = []
        for index in range(12):
            rows.append({
                "setup_id": f"SETUP-{index:03d}",
                "candidate_time_ms": (index + 1) * 900_000,
                "strategies": {
                    "EARLY": {"reward_r": -1.0, "trade_entered": True, "outcome_class": "STOP"},
                    "PULLBACK_25": {"reward_r": 2.0, "trade_entered": True, "outcome_class": "TP1"},
                    "PULLBACK_38P2": {"reward_r": 0.0, "trade_entered": False, "outcome_class": "NO_ENTRY"},
                    "PULLBACK_50": {"reward_r": -1.0, "trade_entered": True, "outcome_class": "STOP"},
                },
            })

        # The current candidate has an intentionally excellent Early result and a
        # poor 25% result. It must still select from the previous 12 outcomes only.
        rows.append({
            "setup_id": "SETUP-012",
            "candidate_time_ms": 13 * 900_000,
            "strategies": {
                "EARLY": {"reward_r": 5.0, "trade_entered": True, "outcome_class": "TP1"},
                "PULLBACK_25": {"reward_r": -1.0, "trade_entered": True, "outcome_class": "STOP"},
                "PULLBACK_38P2": {"reward_r": 0.0, "trade_entered": False, "outcome_class": "NO_ENTRY"},
                "PULLBACK_50": {"reward_r": -1.0, "trade_entered": True, "outcome_class": "STOP"},
            },
        })
        result = APP.HistoricalReplayEngine._walk_forward_adaptive_entry_audit(rows)
        chosen = result["cases_by_setup"]["SETUP-012"]

        self.assertEqual(chosen["selected_method"], "PULLBACK_25")
        self.assertEqual(chosen["decision_state"], "SELECTED_HIGHEST_PRIOR_WALK_FORWARD_EXPECTANCY")
        self.assertEqual(chosen["training_scores"]["PULLBACK_25"]["known_outcome_count"], 12)
        self.assertEqual(chosen["training_scores"]["PULLBACK_25"]["resolved_trade_count"], 12)
        self.assertAlmostEqual(chosen["qualified_method_scores"]["PULLBACK_25"], 2.0, places=4)
        self.assertEqual(chosen["selected_reward_r_proxy"], -1.0)
        self.assertEqual(result["verified_fill_count"], 0)

    def test_adaptive_hybrid_entry_batches_candidates_with_same_timestamp(self):
        strategies = ("EARLY", "PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50")
        rows = []
        for index in range(12):
            rows.append({
                "setup_id": f"PRIOR-{index:03d}",
                "candidate_time_ms": (index + 1) * 900_000,
                "strategies": {
                    "EARLY": {"reward_r": -1.0, "trade_entered": True, "outcome_class": "STOP"},
                    "PULLBACK_25": {"reward_r": 2.0, "trade_entered": True, "outcome_class": "TP1"},
                    "PULLBACK_38P2": {"reward_r": 0.0, "trade_entered": False, "outcome_class": "NO_ENTRY"},
                    "PULLBACK_50": {"reward_r": -1.0, "trade_entered": True, "outcome_class": "STOP"},
                },
            })

        shared_timestamp = 13 * 900_000
        # The first peer has an intentionally extreme Early reward. It must not
        # enter the training history before the second peer at this same timestamp.
        for setup_id, early_reward in (("SAME-TIME-A", 100.0), ("SAME-TIME-B", -1.0)):
            rows.append({
                "setup_id": setup_id,
                "candidate_time_ms": shared_timestamp,
                "strategies": {
                    "EARLY": {
                        "reward_r": early_reward, "trade_entered": True,
                        "outcome_class": "TP1" if early_reward > 0 else "STOP",
                    },
                    "PULLBACK_25": {"reward_r": -1.0, "trade_entered": True, "outcome_class": "STOP"},
                    "PULLBACK_38P2": {"reward_r": 0.0, "trade_entered": False, "outcome_class": "NO_ENTRY"},
                    "PULLBACK_50": {"reward_r": -1.0, "trade_entered": True, "outcome_class": "STOP"},
                },
            })

        result = APP.HistoricalReplayEngine._walk_forward_adaptive_entry_audit(rows)
        first = result["cases_by_setup"]["SAME-TIME-A"]
        second = result["cases_by_setup"]["SAME-TIME-B"]

        self.assertEqual(first["selected_method"], "PULLBACK_25")
        self.assertEqual(second["selected_method"], "PULLBACK_25")
        self.assertEqual(first["training_observation_count"], 12)
        self.assertEqual(second["training_observation_count"], 12)
        self.assertAlmostEqual(second["qualified_method_scores"]["PULLBACK_25"], 2.0, places=4)
        self.assertAlmostEqual(second["qualified_method_scores"]["EARLY"], -1.0, places=4)
        self.assertEqual(result["same_timestamp_candidate_group_count"], 1)
        self.assertEqual(result["same_timestamp_candidate_count"], 2)
        self.assertEqual(result["max_same_timestamp_group_size"], 2)
        self.assertEqual(result["verified_fill_count"], 0)

    def test_adaptive_hybrid_entry_chooses_no_trade_when_all_prior_expectancies_non_positive(self):
        strategies = ("EARLY", "PULLBACK_25", "PULLBACK_38P2", "PULLBACK_50")
        rows = []
        for index in range(12):
            rows.append({
                "setup_id": f"NEG-{index:03d}",
                "candidate_time_ms": (index + 1) * 900_000,
                "strategies": {
                    name: {"reward_r": -1.0, "trade_entered": True, "outcome_class": "STOP"}
                    for name in strategies
                },
            })
        rows.append({
            "setup_id": "NEG-012",
            "candidate_time_ms": 13 * 900_000,
            "strategies": {
                name: {"reward_r": 1.5, "trade_entered": True, "outcome_class": "TP1"}
                for name in strategies
            },
        })
        result = APP.HistoricalReplayEngine._walk_forward_adaptive_entry_audit(rows)
        chosen = result["cases_by_setup"]["NEG-012"]

        self.assertEqual(chosen["selected_method"], "NO_TRADE_NON_POSITIVE_EXPECTANCY")
        self.assertEqual(chosen["selected_reward_r_proxy"], 0.0)
        self.assertEqual(chosen["decision_state"], "NO_TRADE_ALL_QUALIFIED_EXPECTANCIES_NON_POSITIVE")

    def test_replay_requests_public_top_trader_history_without_api_key(self):
        now_ms = 1_800_000_000_000
        start_ms = now_ms - 6 * 60 * 60 * 1000
        end_ms = now_ms - 1
        stamps = list(range(start_ms, start_ms + 6 * 60 * 60 * 1000, 60 * 60 * 1000))
        calls = []

        def fetch_metric(path, _start, _end, *, period, timestamp_field,
                         api_key=None, cancel_event=None, limit=500):
            calls.append({"path": path, "api_key": api_key, "period": period,
                          "timestamp_field": timestamp_field, "limit": limit})
            if path.endswith("topLongShortPositionRatio"):
                return [{"timestamp": stamp, "longShortRatio": "1.6"} for stamp in stamps]
            if path.endswith("topLongShortAccountRatio"):
                return [{"timestamp": stamp, "longShortRatio": "1.3"} for stamp in stamps]
            return []

        empty_database_context = {
            "open_interest_15m": [],
            "funding": [],
            "top_trader_positions_1h": [],
            "top_trader_accounts_1h": [],
        }
        with patch.object(APP, "read_historical_metric_context", return_value=empty_database_context), patch.object(APP.HistoricalReplayProvider, "_fetch_metric_series", side_effect=fetch_metric), patch.object(APP.time, "sleep", return_value=None):
            context = APP.HistoricalReplayProvider._fetch_historical_context(
                start_ms, end_ms, api_key=None, now_ms=now_ms,
            )

        top_calls = [item for item in calls if "topLongShort" in item["path"]]
        self.assertEqual(
            {item["path"] for item in top_calls},
            {
                "/futures/data/topLongShortPositionRatio",
                "/futures/data/topLongShortAccountRatio",
            },
        )
        self.assertTrue(all(item["api_key"] is None for item in top_calls))
        self.assertEqual(len(context["top_trader_positions_1h"]), len(stamps))
        self.assertEqual(len(context["top_trader_accounts_1h"]), len(stamps))
        self.assertEqual(
            context["coverage"]["historical_top_trader_positioning"]["status"],
            "READY",
        )
        for key in ("top_trader_positions_1h", "top_trader_accounts_1h"):
            audit = context["coverage"]["historical_top_trader_positioning"]["source_audit"][key]
            self.assertEqual(audit["request_status"], "SUCCESS")
            self.assertEqual(audit["api_rows_returned"], len(stamps))
            self.assertEqual(audit["database_rows_before_merge"], 0)
            self.assertEqual(audit["api_rows_new_to_database"], len(stamps))
            self.assertEqual(audit["api_rows_overlapping_database"], 0)
            self.assertEqual(audit["merged_unique_rows"], len(stamps))
            self.assertTrue(audit["api_records_used"])
            self.assertFalse(audit["database_records_used"])
        self.assertFalse(context["api_key_used_for_top_trader"])
        self.assertFalse(any("NO_API_KEY" in str(value) for value in context["coverage"].values()))

    def test_top_trader_source_audit_counts_api_db_overlap_and_new_rows(self):
        audit = APP.HistoricalReplayProvider._historical_metric_source_audit(
            "/futures/data/topLongShortPositionRatio",
            [{"timestamp": 1000}, {"timestamp": 2000}, {"timestamp": 2000}],
            [{"timestamp": 2000}, {"timestamp": 3000}, {"timestamp": 3000}],
        )
        self.assertEqual(audit["request_status"], "SUCCESS")
        self.assertTrue(audit["request_attempted"])
        self.assertEqual(audit["api_rows_returned"], 2)
        self.assertEqual(audit["database_rows_before_merge"], 2)
        self.assertEqual(audit["api_rows_new_to_database"], 1)
        self.assertEqual(audit["api_rows_overlapping_database"], 1)
        self.assertEqual(audit["merged_unique_rows"], 3)
        self.assertTrue(audit["database_records_used"])
        self.assertTrue(audit["api_records_used"])

    def test_metric_timestamp_cadence_profile_reports_mixed_5m_and_15m_intervals(self):
        start = 1_800_000_000_000
        step_5m = 5 * 60 * 1000
        offsets = (0, 1, 2, 5, 6, 9, 10)
        rows = [
            {"timestamp": start + index * step_5m}
            for index in offsets
        ]
        # Duplicate timestamps are ignored in the cadence distribution.
        rows.append({"timestamp": start + 5 * step_5m})
        profile = APP.HistoricalReplayProvider._metric_timestamp_cadence_profile(
            rows, "timestamp", expected_cadence_ms=step_5m,
        )
        self.assertEqual(profile["record_count"], 7)
        self.assertEqual(profile["interval_count"], 6)
        self.assertEqual(profile["observed_median_interval_ms"], step_5m)
        self.assertEqual(profile["dominant_interval_ms"], step_5m)
        self.assertEqual(profile["expected_cadence_ms"], step_5m)

        mixed = rows + [
            {"timestamp": start + 7 * step_5m},
            {"timestamp": start + 9 * step_5m},
        ]
        audit = APP.HistoricalReplayProvider._historical_metric_source_audit(
            "/futures/data/openInterestHist",
            mixed, [{"timestamp": start + 3 * step_5m}],
            database_expected_cadence_ms=step_5m,
            api_expected_cadence_ms=15 * 60 * 1000,
        )
        self.assertEqual(audit["database_cadence_profile"]["dominant_interval_ms"], step_5m)
        self.assertEqual(audit["api_cadence_profile"]["record_count"], 1)
        self.assertEqual(audit["api_cadence_profile"]["expected_cadence_ms"], 15 * 60 * 1000)
        self.assertEqual(audit["merged_cadence_profile"]["dominant_interval_ms"], step_5m)
        self.assertEqual(audit["source_cadence_policy"],
                         "DATABASE_AND_API_CADENCE_ARE_REPORTED_SEPARATELY; "
                         "MERGED_UNION_HAS_NO_SINGLE_EXPECTED_CADENCE")

    def test_historical_metric_source_audit_exposes_duplicates_invalid_timestamps_and_reconciles(self):
        audit = APP.HistoricalReplayProvider._historical_metric_source_audit(
            "/futures/data/openInterestHist",
            [
                {"timestamp": 1000},
                {"timestamp": 2000},
                {"timestamp": 2000},
                {"timestamp": "bad"},
                None,
            ],
            [
                {"timestamp": 2000},
                {"timestamp": 3000},
                {"timestamp": 3000},
                {"timestamp": None},
                "not-a-row",
            ],
        )
        self.assertEqual(audit["database_rows_raw"], 5)
        self.assertEqual(audit["database_rows_available"], 2)
        self.assertEqual(audit["database_rows_invalid_timestamp"], 2)
        self.assertEqual(audit["database_duplicate_timestamp_rows"], 1)
        self.assertEqual(audit["api_rows_raw"], 5)
        self.assertEqual(audit["api_rows_returned"], 2)
        self.assertEqual(audit["api_rows_invalid_timestamp"], 2)
        self.assertEqual(audit["api_duplicate_timestamp_rows"], 1)
        self.assertEqual(audit["api_rows_new_to_database"], 1)
        self.assertEqual(audit["api_rows_overlapping_database"], 1)
        self.assertEqual(audit["database_rows_added_to_api"], 1)
        self.assertEqual(audit["merged_unique_rows"], 3)
        self.assertEqual(audit["integrity_status"], "PASS")
        self.assertEqual(audit["integrity_failed_checks"], [])

        aggregate = APP.HistoricalReplayProvider._historical_metric_source_integrity_audit(
            {"open_interest_15m": audit}
        )
        self.assertEqual(aggregate["status"], "PASS")
        self.assertEqual(aggregate["dataset_count"], 1)
        self.assertEqual(aggregate["check_count"], 5)
        self.assertEqual(aggregate["failed_check_count"], 0)
        self.assertEqual(
            aggregate["datasets"]["open_interest_15m"]["database_duplicate_timestamp_rows"],
            1,
        )

    def test_historical_metric_source_integrity_audit_fails_when_dataset_audit_failed(self):
        broken = {
            "integrity_status": "FAIL",
            "integrity_checks": {"merged_unique_rows_reconcile": False},
            "integrity_failed_checks": ["merged_unique_rows_reconcile"],
        }
        aggregate = APP.HistoricalReplayProvider._historical_metric_source_integrity_audit(
            {"funding": broken}
        )
        self.assertEqual(aggregate["status"], "FAIL")
        self.assertEqual(aggregate["failed_check_count"], 1)
        self.assertEqual(
            aggregate["datasets"]["funding"]["failed_checks"],
            ["merged_unique_rows_reconcile"],
        )

    def test_top_trader_source_audit_records_database_fallback_on_api_error(self):
        audit = APP.HistoricalReplayProvider._historical_metric_source_audit(
            "/futures/data/topLongShortAccountRatio",
            [{"timestamp": 1000}, {"timestamp": 2000}],
            [],
            request_status="ERROR",
            error="HTTP 503: service unavailable",
        )
        self.assertTrue(audit["request_attempted"])
        self.assertEqual(audit["request_status"], "ERROR")
        self.assertEqual(audit["api_rows_returned"], 0)
        self.assertEqual(audit["database_rows_before_merge"], 2)
        self.assertEqual(audit["api_rows_new_to_database"], 0)
        self.assertEqual(audit["merged_unique_rows"], 2)
        self.assertTrue(audit["database_records_used"])
        self.assertFalse(audit["api_records_used"])
        self.assertIn("HTTP 503", audit["api_error"])

    def test_top_trader_source_audit_marks_out_of_window_endpoint_as_not_attempted(self):
        audit = APP.HistoricalReplayProvider._historical_metric_source_audit(
            "/futures/data/topLongShortPositionRatio",
            [{"timestamp": 1000}],
            [],
            request_status="SKIPPED_OUTSIDE_API_HISTORY_WINDOW",
        )
        self.assertFalse(audit["request_attempted"])
        self.assertEqual(audit["request_status"], "SKIPPED_OUTSIDE_API_HISTORY_WINDOW")
        self.assertEqual(audit["database_rows_before_merge"], 1)
        self.assertFalse(audit["api_records_used"])
        self.assertEqual(audit["merged_unique_rows"], 1)

    def test_replay_historical_metrics_are_as_of_and_use_exact_oi_horizons(self):
        step = 15 * 60 * 1000
        start = 1_800_000_000_000
        as_of = start + 16 * step
        oi_rows = [
            {
                "timestamp": start + index * step,
                "sumOpenInterestValue": str(1000.0 + index * 10.0),
            }
            for index in range(18)
        ]
        funding_rows = [
            {"fundingTime": as_of - 8 * 60 * 60 * 1000, "fundingRate": "0.0002", "rateType": "Regular"},
            {"fundingTime": as_of - 2 * 60 * 60 * 1000, "fundingRate": "-0.0005", "rateType": "Regular"},
            {"fundingTime": as_of - 60 * 60 * 1000, "fundingRate": "0.009", "rateType": "Special"},
            {"fundingTime": as_of + 60_000, "fundingRate": "0.019", "rateType": "Regular"},
        ]
        positions = [
            {"timestamp": as_of - 15 * 60 * 1000, "longShortRatio": "1.7"},
            {"timestamp": as_of + 60_000, "longShortRatio": "9.0"},
        ]
        accounts = [
            {"timestamp": as_of - 15 * 60 * 1000, "longShortRatio": "1.3"},
            {"timestamp": as_of + 60_000, "longShortRatio": "8.0"},
        ]
        metrics = APP.HistoricalReplayProvider._historical_context_metrics({
            "open_interest_15m": oi_rows,
            "funding": funding_rows,
            "top_trader_positions_1h": positions,
            "top_trader_accounts_1h": accounts,
        }, as_of)
        by_id = {item["id"]: item for item in metrics}
        self.assertAlmostEqual(by_id["open_interest_delta_15m"]["value"], 10.0)
        self.assertAlmostEqual(by_id["open_interest_delta_1h"]["value"], 40.0)
        self.assertAlmostEqual(by_id["open_interest_delta_4h"]["value"], 160.0)
        self.assertAlmostEqual(by_id["funding_4h"]["value"], -0.05)
        self.assertEqual(by_id["funding_4h"]["timestamp_ms"], as_of - 2 * 60 * 60 * 1000)
        self.assertAlmostEqual(by_id["top_trader_1h"]["value"], 1.7)
        self.assertAlmostEqual(by_id["top_trader_accounts_1h"]["value"], 1.3)
        self.assertTrue(all(item["freshness"] == "FRESH" for item in metrics))
        self.assertTrue(all(
            item.get("timestamp_ms", as_of) <= as_of for item in metrics
        ))

    def test_replay_historical_oi_delta_stays_missing_when_exact_baseline_is_absent(self):
        step = 15 * 60 * 1000
        start = 1_800_000_000_000
        as_of = start + 3 * step
        metrics = APP.HistoricalReplayProvider._historical_context_metrics({
            "open_interest_15m": [
                {"timestamp": start, "sumOpenInterestValue": "1000"},
                {"timestamp": start + step, "sumOpenInterestValue": "1010"},
                # Deliberately missing the 30m sample.
                {"timestamp": start + 3 * step, "sumOpenInterestValue": "1030"},
            ],
        }, as_of)
        by_id = {item["id"]: item for item in metrics}
        self.assertEqual(by_id["open_interest_delta_15m"]["status"], "MISSING")
        self.assertEqual(by_id["open_interest_delta_15m"]["reason"], "EXACT_HISTORICAL_BASELINE_NOT_AVAILABLE")
        self.assertEqual(by_id["open_interest_delta_1h"]["status"], "MISSING")
        self.assertEqual(by_id["open_interest_delta_4h"]["status"], "MISSING")
        self.assertEqual(by_id["funding_4h"]["freshness"], "MISSING")
        self.assertEqual(by_id["top_trader_1h"]["freshness"], "MISSING")

    def test_replay_funding_uses_recent_regular_cadence_and_ignores_special_rates(self):
        as_of = 1_800_000_000_000
        # Older samples were 8h apart. The latest regular window changed to 4h.
        offsets_hours = [240 - 8 * index for index in range(21)]
        offsets_hours.extend(range(76, 7, -4))
        rows = [
            {
                "fundingTime": as_of - hours * 60 * 60 * 1000,
                "fundingRate": "0.0001",
                "rateType": "Regular",
            }
            for hours in offsets_hours
        ]
        # A more recent Special dividend record must not refresh regular Funding.
        rows.append({
            "fundingTime": as_of - 60 * 60 * 1000,
            "fundingRate": "0.01",
            "rateType": "Special",
        })
        rows.sort(key=lambda item: item["fundingTime"])
        metrics = APP.HistoricalReplayProvider._historical_context_metrics({
            "funding": rows,
        }, as_of)
        funding = next(item for item in metrics if item["id"] == "funding_4h")
        self.assertEqual(funding["freshness"], "MISSING")
        self.assertEqual(
            funding["reason"],
            "NO_REGULAR_FUNDING_EVENT_WITHIN_OBSERVED_CADENCE_WINDOW",
        )

    def test_replay_historical_top_trader_and_funding_do_not_carry_stale_values(self):
        as_of = 1_800_000_000_000
        metrics = APP.HistoricalReplayProvider._historical_context_metrics({
            "funding": [{
                "fundingTime": as_of - 13 * 60 * 60 * 1000,
                "fundingRate": "0.0001",
            }],
            "top_trader_positions_1h": [{
                "timestamp": as_of - 2 * 60 * 60 * 1000,
                "longShortRatio": "1.8",
            }],
            "top_trader_accounts_1h": [{
                "timestamp": as_of - 2 * 60 * 60 * 1000,
                "longShortRatio": "1.6",
            }],
        }, as_of)
        by_id = {item["id"]: item for item in metrics}
        self.assertEqual(by_id["funding_4h"]["freshness"], "MISSING")
        self.assertEqual(by_id["top_trader_1h"]["freshness"], "MISSING")
        self.assertEqual(by_id["top_trader_accounts_1h"]["freshness"], "MISSING")

    def test_historical_parser_uses_only_fully_closed_bars(self):
        interval_ms = HistoricalReplayProvider.INTERVAL_MS["5m"]
        rows = [
            self._kline(0, interval_ms, 10),
            self._kline(interval_ms, interval_ms, -10),
        ]
        parsed = HistoricalReplayProvider.parse_kline_rows(
            rows, "5m", now_ms=interval_ms + 1000
        )
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["open_time_ms"], 0)
        self.assertEqual(parsed[0]["close_time_ms"], interval_ms - 1)

    def test_historical_parsers_reject_negative_or_impossible_volume_components(self):
        interval_ms = HistoricalReplayProvider.INTERVAL_MS["5m"]
        rows = []
        for index in range(4):
            row = self._kline(index * interval_ms, interval_ms)
            if index == 0:
                row[5] = "-1"  # Negative base volume.
            elif index == 1:
                row[7] = "-1"  # Negative quote volume.
            elif index == 2:
                row[9] = "1.0000001"  # Taker-buy base volume exceeds total base volume.
            else:
                row[10] = "100.0000001"  # Taker-buy quote volume exceeds total quote volume.
            rows.append(row)

        for provider in (HistoricalReplayProvider, APP.HistoricalReplayProvider):
            with self.subTest(provider=provider.__name__):
                parsed = provider.parse_kline_rows(
                    rows, "5m", now_ms=4 * interval_ms + 1000,
                )
                self.assertEqual(parsed, [])

    def test_historical_parser_deduplicates_identical_closed_candles(self):
        interval_ms = HistoricalReplayProvider.INTERVAL_MS["5m"]
        row = self._kline(0, interval_ms)
        parsed = HistoricalReplayProvider.parse_kline_rows(
            [row, list(row)], "5m", now_ms=interval_ms + 1000,
        )
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["open_time_ms"], 0)

    def test_historical_parser_rejects_conflicting_duplicate_open_timestamp(self):
        interval_ms = HistoricalReplayProvider.INTERVAL_MS["5m"]
        first = self._kline(0, interval_ms)
        conflicting = self._kline(0, interval_ms, delta_quote=20.0)
        conflicting[4] = "100.5"  # Valid close, but conflicts at the same open timestamp.
        with self.assertRaisesRegex(ValueError, "nến trùng timestamp"):
            HistoricalReplayProvider.parse_kline_rows(
                [first, conflicting], "5m", now_ms=interval_ms + 1000,
            )

    def test_embedded_replay_parser_deduplicates_identical_closed_candles(self):
        interval_ms = APP.HistoricalReplayProvider.INTERVAL_MS["5m"]
        row = self._kline(0, interval_ms)
        parsed = APP.HistoricalReplayProvider.parse_kline_rows(
            [row, list(row)], "5m", now_ms=interval_ms + 1000,
        )
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["open_time_ms"], 0)

    def test_embedded_replay_parser_rejects_conflicting_duplicate_open_timestamp(self):
        interval_ms = APP.HistoricalReplayProvider.INTERVAL_MS["5m"]
        first = self._kline(0, interval_ms)
        conflicting = self._kline(0, interval_ms, delta_quote=20.0)
        conflicting[4] = "100.5"
        with self.assertRaisesRegex(ValueError, "nến trùng timestamp"):
            APP.HistoricalReplayProvider.parse_kline_rows(
                [first, conflicting], "5m", now_ms=interval_ms + 1000,
            )

    def test_embedded_replay_fetch_rejects_conflicting_duplicate_across_api_pages(self):
        interval_ms = APP.HistoricalReplayProvider.INTERVAL_MS["5m"]
        start = ((int(time.time() * 1000) - 60 * 60 * 1000) // interval_ms) * interval_ms
        first = self._kline(start, interval_ms)
        conflicting = self._kline(start, interval_ms, delta_quote=20.0)
        conflicting[4] = "100.5"
        next_candle = self._kline(start + interval_ms, interval_ms)
        with patch.object(
            APP.HistoricalReplayProvider,
            "_request_json",
            side_effect=[[first], [conflicting, next_candle]],
        ) as request_page, \
             patch.object(APP.HistoricalReplayProvider, "PAGE_LIMIT", 1), \
             patch.object(APP.time, "sleep", return_value=None):
            with self.assertRaisesRegex(ValueError, "nến trùng timestamp"):
                APP.HistoricalReplayProvider._fetch_series(
                    "SPOT", "5m", start, start + interval_ms,
                )
        self.assertEqual(request_page.call_count, 2)

    def test_historical_parser_rejects_open_timestamp_off_interval_grid(self):
        interval_ms = HistoricalReplayProvider.INTERVAL_MS["5m"]
        row = self._kline(1, interval_ms)
        with self.assertRaisesRegex(ValueError, "open timestamp nến không căn lưới"):
            HistoricalReplayProvider.parse_kline_rows(
                [row], "5m", now_ms=interval_ms + 1000,
            )

    def test_embedded_replay_parser_rejects_open_timestamp_off_interval_grid(self):
        interval_ms = APP.HistoricalReplayProvider.INTERVAL_MS["5m"]
        row = self._kline(1, interval_ms)
        with self.assertRaisesRegex(ValueError, "open timestamp nến không căn lưới"):
            APP.HistoricalReplayProvider.parse_kline_rows(
                [row], "5m", now_ms=interval_ms + 1000,
            )

    def test_historical_parser_rejects_bad_close_timestamp(self):
        interval_ms = HistoricalReplayProvider.INTERVAL_MS["15m"]
        row = self._kline(0, interval_ms)
        row[6] -= 1
        with self.assertRaisesRegex(ValueError, "timestamp nến không khớp"):
            HistoricalReplayProvider.parse_kline_rows([row], "15m", now_ms=interval_ms + 1)

    def test_replay_flow_proxy_preserves_signed_quote_delta(self):
        interval_ms = HistoricalReplayProvider.INTERVAL_MS["5m"]
        bars = [
            {
                "quote_volume": 100.0,
                "taker_buy_quote_volume": 60.0,
            },
            {
                "quote_volume": 100.0,
                "taker_buy_quote_volume": 60.0,
            },
            {
                "quote_volume": 100.0,
                "taker_buy_quote_volume": 60.0,
            },
            {
                "quote_volume": 100.0,
                "taker_buy_quote_volume": 40.0,
            },
        ]
        result = HistoricalReplayEngine._delta_window(bars, 3, 3)
        self.assertEqual(result["direction"], "BULLISH")
        self.assertAlmostEqual(result["value"], 60.0)
        # Index 3 is deliberately excluded: end_index=3 means only the first 3 closed bars.
        self.assertEqual(
            HistoricalReplayEngine._delta_window(bars, 3, 3)["direction"],
            "BULLISH",
        )

    def test_replay_range_accepts_june_to_december_and_caps_at_240_days(self):
        start_ms = 1_700_000_000_000
        day_ms = 24 * 60 * 60 * 1000
        june_to_december = start_ms + 210 * day_ms

        # Both the standalone helper and the embedded desktop app accept the
        # requested 01-Jun through 27-Dec window and allow a 240-day maximum.
        for provider in (HistoricalReplayProvider, APP.HistoricalReplayProvider):
            self.assertEqual(provider.MAX_REPLAY_DAYS, 240)
            self.assertEqual(provider.MAX_EXECUTION_TAPE_DAYS, 240)
            self.assertEqual(
                provider.validate_range(
                    start_ms, june_to_december, now_ms=june_to_december + 1000
                ),
                (start_ms, june_to_december),
            )
            too_long = start_ms + 241 * day_ms
            with self.assertRaisesRegex(ValueError, "tối đa 240 ngày"):
                provider.validate_range(
                    start_ms, too_long, now_ms=too_long + 1000
                )

    def test_replay_input_fingerprint_is_deterministic_and_covers_consumed_inputs(self):
        dataset = {
            "symbol": "BTCUSDT",
            "market": "BINANCE_USDM_FUTURES",
            "start_ms": 1_800_000_000_000,
            "end_ms": 1_800_086_400_000,
            "frames": {
                "15m": [{"close_time_ms": 1_800_000_000_000, "close": 100.0}],
                "1h": [{"close_time_ms": 1_800_000_000_000, "close": 100.0}],
                "4h": [{"close_time_ms": 1_800_000_000_000, "close": 100.0}],
                "1d": [{"close_time_ms": 1_800_000_000_000, "close": 100.0}],
            },
            "flow_5m": {
                "spot": [{"close_time_ms": 1_800_000_000_000, "delta": 10.0}],
                "futures": [{"close_time_ms": 1_800_000_000_000, "delta": -5.0}],
            },
            "historical_metrics": {
                "open_interest": [{"timestamp": 1_800_000_000_000, "value": 12.0}],
                "funding": [{"fundingTime": 1_800_000_000_000, "fundingRate": 0.001}],
            },
            "historical_key_liquidation_snapshots": [
                {"captured_at_ms": 1_800_000_000_000, "range_code": "24h", "levels": []},
            ],
            "execution_candles_1m": [
                {"open_time_ms": 1_800_000_000_000, "close_time_ms": 1_800_000_059_999, "close": 100.0},
            ],
            "execution_1m_coverage": {"status": "READY", "record_count": 1},
        }
        first = APP.HistoricalReplayEngine._build_replay_input_fingerprint(dataset)
        second = APP.HistoricalReplayEngine._build_replay_input_fingerprint(dataset)
        self.assertEqual(first["status"], "READY")
        self.assertEqual(first["version"], "HISTORICAL_REPLAY_INPUT_FINGERPRINT_1.0")
        self.assertEqual(first["component_count"], 10)
        self.assertEqual(first["overall_sha256"], second["overall_sha256"])
        self.assertEqual(len(first["overall_sha256"]), 64)
        self.assertEqual(
            first["components"]["futures_15m_ohlcv"]["first_timestamp_ms"],
            1_800_000_000_000,
        )
        self.assertEqual(
            first["components"]["futures_1m_execution"]["item_count"],
            1,
        )
        changed = {
            **dataset,
            "flow_5m": {
                **dataset["flow_5m"],
                "futures": [{"close_time_ms": 1_800_000_000_000, "delta": -4.0}],
            },
        }
        changed_fingerprint = APP.HistoricalReplayEngine._build_replay_input_fingerprint(changed)
        self.assertNotEqual(first["overall_sha256"], changed_fingerprint["overall_sha256"])
        self.assertNotEqual(
            first["components"]["futures_5m_flow"]["sha256"],
            changed_fingerprint["components"]["futures_5m_flow"]["sha256"],
        )
        non_finite = {
            **dataset,
            "historical_metrics": {"open_interest": [{"timestamp": 1_800_000_000_000, "value": float("nan")}]},
        }
        non_finite_fingerprint = APP.HistoricalReplayEngine._build_replay_input_fingerprint(non_finite)
        self.assertEqual(non_finite_fingerprint["status"], "READY")
        self.assertEqual(len(non_finite_fingerprint["overall_sha256"]), 64)

    def test_walk_forward_never_passes_future_candles_to_engine(self):
        interval_15m = 15 * 60 * 1000
        interval_1h = 60 * 60 * 1000
        interval_4h = 4 * 60 * 60 * 1000
        base = 1_700_000_000_000
        current15 = base + 40 * interval_15m
        current_close = current15 + interval_15m - 1

        def candle(open_ms, interval_ms):
            return {
                "open_time_ms": open_ms,
                "close_time_ms": open_ms + interval_ms - 1,
                "open": 100.0,
                "high": 102.0,
                "low": 99.0,
                "close": 101.0,
                "volume": 10.0,
            }

        c15 = [candle(base + i * interval_15m, interval_15m) for i in range(42)]
        last_closed_1h_open = current_close - interval_1h + 1
        last_closed_4h_open = current_close - interval_4h + 1
        first_1h_open = last_closed_1h_open - 40 * interval_1h
        first_4h_open = last_closed_4h_open - 40 * interval_4h
        c1h = [candle(first_1h_open + i * interval_1h, interval_1h) for i in range(42)]
        c4h = [candle(first_4h_open + i * interval_4h, interval_4h) for i in range(42)]
        # Keep one future candle in each source array. It must not reach the engine.
        start_ms = current_close
        end_ms = current_close
        seen = []

        class StubEngine:
            @staticmethod
            def _market_structure(candles):
                return {"state": "TEST"}

            @staticmethod
            def _build_prediction_radar(c15_arg, c1h_arg, c4h_arg, price, *args, **kwargs):
                stamp = c15_arg[-1]["close_time_ms"]
                seen.append((
                    max(x["close_time_ms"] for x in c15_arg),
                    max(x["close_time_ms"] for x in c1h_arg),
                    max(x["close_time_ms"] for x in c4h_arg),
                    stamp,
                ))
                return {
                    "breakout": {}, "breakout_lifecycle": {},
                    "major_reversal": {}, "daily_swing_cycle": {},
                }

            @staticmethod
            def _detect_reversal_setups(price, ohlc_data, liquidation, metrics):
                stamp = ohlc_data["timeframes"]["15m"]["candles"][-1]["close_time_ms"]
                self_seen = [
                    max(ohlc_data["timeframes"][tf]["candles"][-1]["close_time_ms"] for tf in ("15m", "1h", "4h"))
                ]
                seen.append((self_seen[0],) * 3 + (stamp,))
                return {}

        dataset = {
            "start_ms": start_ms,
            "end_ms": end_ms,
            "frames": {
                "15m": c15,
                "1h": c1h,
                "4h": c4h,
                "1d": [],
            },
            "flow_5m": {"spot": [], "futures": []},
            "warnings": [],
            "flow_source": "TEST",
        }
        result = HistoricalReplayEngine.run(dataset, StubEngine)
        self.assertEqual(result["summary"]["replay_bars_15m"], 1)
        self.assertTrue(seen)
        for latest15, latest1h, latest4h, replay_stamp in seen:
            self.assertLessEqual(latest15, replay_stamp)
            self.assertLessEqual(latest1h, replay_stamp)
            self.assertLessEqual(latest4h, replay_stamp)


    def test_pre_breakout_lead_times_require_active_same_direction_alert_within_24h(self):
        events = [
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-01T00:00:00+00:00", "direction": "BEARISH"},
            {"event_type": "BREAKOUT_DETECTED", "time_utc": "2026-12-02T01:00:00+00:00", "direction": "BEARISH"},
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-03T00:00:00+00:00", "direction": "BULLISH"},
            {"event_type": "PRE_BREAKOUT_WATCH_ENDED", "time_utc": "2026-12-03T02:00:00+00:00", "direction": "BULLISH"},
            {"event_type": "BREAKOUT_DETECTED", "time_utc": "2026-12-03T04:00:00+00:00", "direction": "BULLISH"},
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-04T00:00:00+00:00", "direction": "BEARISH"},
            {"event_type": "BREAKOUT_DETECTED", "time_utc": "2026-12-04T09:30:00+00:00", "direction": "BEARISH"},
            {"event_type": "BREAKOUT_DETECTED", "time_utc": "2026-12-04T10:00:00+00:00", "direction": "BULLISH"},
        ]
        leads = APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(events)
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["direction"], "BEARISH")
        self.assertEqual(leads[0]["pre_alert_time_utc"], "2026-12-04T00:00:00+00:00")
        self.assertEqual(leads[0]["lead_hours"], 9.5)


    def test_pre_breakout_lead_uses_source_candle_time_when_detection_is_late(self):
        events = [
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-14T08:29:59+00:00", "direction": "BEARISH"},
            {"event_type": "PRE_BREAKOUT_WATCH_ENDED", "time_utc": "2026-12-14T08:44:59+00:00", "direction": "BEARISH", "state": "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE"},
            {
                "event_type": "BREAKOUT_DETECTED",
                "time_utc": "2026-12-14T09:14:59+00:00",
                "breakout_candle_time_utc": "2026-12-14T08:44:59+00:00",
                "direction": "BEARISH",
            },
        ]
        leads = APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(events)
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["breakout_time_utc"], "2026-12-14T08:44:59+00:00")
        self.assertEqual(leads[0]["breakout_detected_time_utc"], "2026-12-14T09:14:59+00:00")
        self.assertEqual(leads[0]["pre_alert_time_utc"], "2026-12-14T08:29:59+00:00")
        self.assertEqual(leads[0]["lead_hours"], 0.25)

    def test_breakout_selector_prefers_newer_source_candle_over_higher_timeframe_priority(self):
        events = [
            {"timeframe": "1d", "close_time_ms": 1_800, "priority": 4, "age": 0},
            {"timeframe": "4h", "close_time_ms": 2_100, "priority": 3, "age": 2},
            {"timeframe": "15m", "close_time_ms": 2_200, "priority": 1, "age": 0},
        ]
        selected = APP.BTCAnalysisEngine._select_latest_breakout_event(events)
        self.assertEqual(selected["timeframe"], "15m")

    def test_breakout_selector_uses_higher_timeframe_only_for_same_source_close(self):
        events = [
            {"timeframe": "1d", "close_time_ms": 2_200, "priority": 4, "age": 0},
            {"timeframe": "15m", "close_time_ms": 2_200, "priority": 1, "age": 0},
        ]
        selected = APP.BTCAnalysisEngine._select_latest_breakout_event(events)
        self.assertEqual(selected["timeframe"], "1d")

    def test_breakout_detection_classifier_excludes_lifecycle_states(self):
        classifier = APP.HistoricalReplayEngine._is_new_breakout_detection_state
        self.assertTrue(classifier("EARLY_BREAKOUT"))
        self.assertTrue(classifier("CONFIRMED_BREAKOUT"))
        for state in (
            "FAILED_BREAKOUT", "RETEST_IN_PROGRESS", "RETEST_HOLD_CONTINUATION",
            "BREAKOUT_HOLDING", "SECOND_LEG", "BREAKOUT_CONTINUATION",
        ):
            with self.subTest(state=state):
                self.assertFalse(classifier(state))

    def test_breakout_summary_separates_detection_from_lifecycle_events(self):
        events = [
            {"event_type": "BREAKOUT_DETECTED", "state": "EARLY_BREAKOUT"},
            {"event_type": "BREAKOUT_DETECTED", "state": "CONFIRMED_BREAKOUT"},
            {"event_type": "BREAKOUT_LIFECYCLE", "state": "RETEST_IN_PROGRESS"},
            {"event_type": "BREAKOUT_LIFECYCLE", "state": "FAILED_BREAKOUT"},
            {"event_type": "BREAKOUT_LIFECYCLE", "state": "BREAKOUT_HOLDING"},
        ]
        summary = APP.HistoricalReplayEngine._summarize_breakout_events(events)
        self.assertEqual(summary["detected_events"], 2)
        self.assertEqual(summary["lifecycle_events"], 3)
        self.assertEqual(summary["detection_state_counts"], {
            "CONFIRMED_BREAKOUT": 1,
            "EARLY_BREAKOUT": 1,
        })
        self.assertEqual(summary["lifecycle_state_counts"], {
            "BREAKOUT_HOLDING": 1,
            "FAILED_BREAKOUT": 1,
            "RETEST_IN_PROGRESS": 1,
        })

    def test_pre_breakout_matching_ignores_legacy_lifecycle_mislabeled_as_detection(self):
        events = [
            {
                "event_type": "PRE_BREAKOUT_WATCH",
                "time_utc": "2026-12-14T08:00:00+00:00",
                "direction": "BEARISH",
            },
            {
                "event_type": "BREAKOUT_DETECTED",
                "time_utc": "2026-12-14T09:30:00+00:00",
                "breakout_candle_time_utc": "2026-12-14T08:15:00+00:00",
                "direction": "BEARISH",
                "state": "RETEST_IN_PROGRESS",
            },
            {
                "event_type": "BREAKOUT_DETECTED",
                "time_utc": "2026-12-14T10:00:00+00:00",
                "breakout_candle_time_utc": "2026-12-14T09:00:00+00:00",
                "direction": "BEARISH",
                "state": "CONFIRMED_BREAKOUT",
            },
        ]
        leads = APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(events)
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["breakout_time_utc"], "2026-12-14T09:00:00+00:00")
        self.assertEqual(leads[0]["lead_hours"], 1.0)

    def test_pre_breakout_lead_does_not_use_late_detection_to_create_false_warning(self):
        events = [
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-14T08:29:59+00:00", "direction": "BEARISH"},
            {
                "event_type": "BREAKOUT_DETECTED",
                "time_utc": "2026-12-14T09:14:59+00:00",
                "breakout_candle_time_utc": "2026-12-14T08:14:59+00:00",
                "direction": "BEARISH",
            },
        ]
        self.assertEqual(APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(events), [])

    def test_pre_breakout_lead_intervals_are_isolated_by_direction(self):
        events = [
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-14T08:00:00+00:00", "direction": "BULLISH"},
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-14T08:15:00+00:00", "direction": "BEARISH"},
            {
                "event_type": "BREAKOUT_DETECTED",
                "time_utc": "2026-12-14T09:00:00+00:00",
                "breakout_candle_time_utc": "2026-12-14T08:30:00+00:00",
                "direction": "BEARISH",
            },
            {
                "event_type": "BREAKOUT_DETECTED",
                "time_utc": "2026-12-14T09:15:00+00:00",
                "breakout_candle_time_utc": "2026-12-14T08:45:00+00:00",
                "direction": "BULLISH",
            },
        ]
        leads = APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(events)
        self.assertEqual({item["direction"] for item in leads}, {"BULLISH", "BEARISH"})
        self.assertEqual(len(leads), 2)

    def test_pre_breakout_lead_time_is_closed_when_legacy_radar_leaves_watch_state(self):
        events = [
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-10T00:00:00+00:00", "direction": "BEARISH"},
            {"event_type": "BREAKOUT_RADAR_STATE", "time_utc": "2026-12-10T01:00:00+00:00", "direction": "UNRESOLVED"},
            {"event_type": "BREAKOUT_DETECTED", "time_utc": "2026-12-10T02:00:00+00:00", "direction": "BEARISH"},
        ]
        self.assertEqual(APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(events), [])

    def test_pre_breakout_lead_stays_open_during_hysteresis_radar_state(self):
        events = [
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-10T00:00:00+00:00",
             "direction": "BEARISH", "watch_id": "PRE-BREAKOUT-0001"},
            {"event_type": "BREAKOUT_RADAR_STATE", "time_utc": "2026-12-10T00:15:00+00:00",
             "direction": "UNRESOLVED", "state": "COMPRESSION_DIRECTION_UNRESOLVED",
             "watch_id": "PRE-BREAKOUT-0001"},
            {"event_type": "BREAKOUT_DETECTED", "time_utc": "2026-12-10T01:00:00+00:00",
             "breakout_candle_time_utc": "2026-12-10T01:00:00+00:00", "direction": "BEARISH",
             "state": "EARLY_BREAKOUT"},
            {"event_type": "PRE_BREAKOUT_WATCH_ENDED", "time_utc": "2026-12-10T01:15:00+00:00",
             "direction": "BEARISH", "state": "DIRECTION_PRESSURE_LOST_TIMEOUT",
             "watch_id": "PRE-BREAKOUT-0001"},
        ]
        leads = APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(events)
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["lead_hours"], 1.0)

    def test_reversal_summary_distinguishes_structural_ready_from_missing_live_quote(self):
        events = [
            {
                "event_type": "REVERSAL_SETUP", "setup_id": "LONG-READY",
                "state": "SETUP_ACTIVE",
                "early_state": "EARLY_ENTRY_WAIT_LIVE_PRICE",
                "confirmed_state": "WAIT_CONFIRMATION",
                "early_structural_state": "EARLY_ENTRY_READY",
                "confirmed_structural_state": "WAIT_CONFIRMATION",
            },
        ]
        summary = APP.HistoricalReplayEngine._summarize_reversal_setup_events(events)
        self.assertEqual(summary["early_structurally_ready_instances"], 1)
        self.assertEqual(summary["early_ready_wait_live_instances"], 1)
        self.assertEqual(summary["confirmed_structurally_ready_instances"], 0)

    def test_reversal_setup_summary_counts_instances_separately_from_state_events(self):
        events = [
            {"event_type": "REVERSAL_SETUP", "setup_id": "LONG-0001", "state": "SETUP_ARMED"},
            {"event_type": "REVERSAL_SETUP", "setup_id": "LONG-0001", "state": "TRIGGERED_WAIT_RETEST"},
            {"event_type": "REVERSAL_SETUP", "setup_id": "LONG-0001", "state": "TARGET_REACHED_BEFORE_ENTRY"},
            {"event_type": "REVERSAL_SETUP", "setup_id": "SHORT-0001", "state": "INVALIDATED"},
            {"event_type": "REVERSAL_SETUP", "setup_id": "LONG-0002", "state": "SETUP_ARMED"},
        ]
        summary = APP.HistoricalReplayEngine._summarize_reversal_setup_events(events)
        self.assertEqual(summary["lifecycle_events"], 5)
        self.assertEqual(summary["instances"], 3)
        self.assertEqual(summary["active_instances"], 1)
        self.assertEqual(summary["terminal_outcomes"], {
            "INVALIDATED": 1,
            "TARGET_REACHED_BEFORE_ENTRY": 1,
        })


    def test_replay_loop_uses_pre_breakout_watch_hysteresis(self):
        interval_15m = 15 * 60 * 1000
        interval_1h = 60 * 60 * 1000
        interval_4h = 4 * 60 * 60 * 1000
        base = 1_700_000_000_000

        def candle(open_ms, interval_ms):
            return {
                "open_time_ms": open_ms,
                "close_time_ms": open_ms + interval_ms - 1,
                "open": 95.0, "high": 96.0, "low": 94.0, "close": 95.0,
                "volume": 100.0,
            }

        c15 = [candle(base + i * interval_15m, interval_15m) for i in range(43)]
        first_stamp = c15[40]["close_time_ms"]
        second_stamp = c15[41]["close_time_ms"]
        third_stamp = c15[42]["close_time_ms"]
        first_1h_open = first_stamp - interval_1h + 1 - 40 * interval_1h
        first_4h_open = first_stamp - interval_4h + 1 - 40 * interval_4h
        c1h = [candle(first_1h_open + i * interval_1h, interval_1h) for i in range(42)]
        c4h = [candle(first_4h_open + i * interval_4h, interval_4h) for i in range(42)]

        class StubEngine:
            @staticmethod
            def _market_structure(_candles):
                return {"state": "TEST"}

            @staticmethod
            def _build_prediction_radar(c15_arg, _c1h, _c4h, _price, *_args, **_kwargs):
                status = (
                    "PRE_BREAKOUT_WATCH"
                    if c15_arg[-1]["close_time_ms"] == first_stamp
                    else "COMPRESSION_DIRECTION_UNRESOLVED"
                )
                return {
                    "breakout": {
                        "status": status,
                        "direction": "BEARISH" if status == "PRE_BREAKOUT_WATCH" else "UNRESOLVED",
                        "score": 67 if status == "PRE_BREAKOUT_WATCH" else 41,
                        "lookback_bars": 24, "range_high": 100.0, "range_low": 90.0,
                        "trigger_up": 100.1, "trigger_down": 89.9,
                    },
                    "breakout_lifecycle": {}, "major_reversal": {}, "daily_swing_cycle": {},
                }

            @staticmethod
            def _detect_reversal_setups(*_args, **_kwargs):
                return {}

        dataset = {
            # Replay date filtering uses candle open_time_ms; the analysis cursor
            # itself advances only once each selected 15M candle is fully closed.
            "start_ms": c15[40]["open_time_ms"], "end_ms": third_stamp,
            "frames": {"15m": c15, "1h": c1h, "4h": c4h, "1d": []},
            "flow_5m": {"spot": [], "futures": []},
            "warnings": [], "flow_source": "TEST",
        }
        original_v2_analyze = APP.DecisionEngineV2.analyze

        def fake_v2_analyze(snapshot):
            current_stamp = snapshot.get("as_of_ms")
            if current_stamp == first_stamp:
                v2_state, v2_direction = "PRE_BREAKOUT_WATCH", "BEARISH"
            elif current_stamp == second_stamp:
                v2_state, v2_direction = "PRE_BREAKOUT_WATCH", "UNRESOLVED"
            else:
                v2_state, v2_direction = "EARLY_BREAKOUT", "BEARISH"
            breakout_result = {
                "state": v2_state, "direction": v2_direction,
                "watch_tier": "EARLY" if v2_direction == "BEARISH" else "OBSERVATION",
                "watch_score": 60, "lookback_hours": 24,
                "range_high": 100.0, "range_low": 90.0,
                "breakout_level": 90.0,
                "setup_event_time_ms": third_stamp if current_stamp == third_stamp else None,
            }
            return {
                "engine_id": "BINANCE_DECISION_ENGINE_V2",
                "engine_version": "2.0.0",
                "market_location": {"daily_bias": "MIXED_OR_UNAVAILABLE", "trend_regime": "UNKNOWN"},
                "reversal": {"LONG": {}, "SHORT": {}},
                "breakout": breakout_result,
                "trend": {"state": "WAIT_ALIGNMENT"},
                "entry_decision": {
                    "state": "WAIT_NO_VALID_ENTRY", "side": None, "selected": None,
                    "structural_candidates": [], "candidate_audit": [],
                    "candidate_count": 0, "selection_mode": "NONE",
                    "live_execution_authorized": False, "reason": "test fixture",
                },
            }

        APP.DecisionEngineV2.analyze = staticmethod(fake_v2_analyze)
        try:
            replay = APP.HistoricalReplayEngine.run(dataset, StubEngine)
        finally:
            APP.DecisionEngineV2.analyze = staticmethod(original_v2_analyze)
        summary = replay["summary"]
        self.assertEqual(summary["pre_breakout_watch_instances"], 1)
        self.assertEqual(summary["pre_breakout_watch_events"], 1)
        self.assertEqual(summary["pre_breakout_watch_softened_periods"], 1)
        self.assertEqual(summary["pre_breakout_watch_end_reason_counts"], {
            "REPLAY_END_WITH_WATCH_ACTIVE": 1,
        })
        self.assertEqual(summary["decision_engine_v2_pre_breakout_watch_instances"], 1)
        self.assertEqual(summary["decision_engine_v2_pre_breakout_watch_softened_periods"], 1)
        self.assertEqual(summary["decision_engine_v2_breakout_detection_events"], 1)
        self.assertEqual(summary["decision_engine_v2_pre_breakout_matched_breakouts"], 1)
        self.assertEqual(summary["decision_engine_v2_pre_breakout_unmatched_breakouts"], 0)
        self.assertEqual(
            summary["decision_engine_v2_pre_breakout_lead_times"][0]["lead_hours"], 0.5,
        )

    def test_pre_breakout_watch_hysteresis_survives_temporary_direction_loss_and_recovers(self):
        def row(time_text, status, direction, high=100.0, low=90.0):
            return {
                "time_utc": time_text, "price": 95.0,
                "radar_status": status, "radar_direction": direction,
                "radar_lookback_bars": 24, "radar_score": 67,
                "range_high": high, "range_low": low,
            }

        active, first, generation, state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            None, row("2026-12-20T10:00:00+00:00", "PRE_BREAKOUT_WATCH", "BEARISH"), 0,
        )
        self.assertEqual(state, "ACTIVE")
        self.assertEqual(len([e for e in first if e["event_type"] == "PRE_BREAKOUT_WATCH"]), 1)
        active, faded, generation, state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            active, row("2026-12-20T10:15:00+00:00", "COMPRESSION_DIRECTION_UNRESOLVED", "UNRESOLVED"), generation,
        )
        self.assertEqual(state, "WEAKENED")
        self.assertIsNotNone(active)
        self.assertEqual(active["degraded_bars"], 1)
        self.assertEqual(faded[0]["event_type"], "PRE_BREAKOUT_WATCH_WEAKENED")
        active, recovered, generation, state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            active, row("2026-12-20T10:30:00+00:00", "PRE_BREAKOUT_WATCH", "BEARISH"), generation,
        )
        self.assertEqual(state, "ACTIVE")
        self.assertIsNotNone(active)
        self.assertEqual(active["degraded_bars"], 0)
        self.assertEqual(recovered[0]["event_type"], "PRE_BREAKOUT_WATCH_RESTORED")

    def test_pre_breakout_watch_hysteresis_expires_after_four_consecutive_unresolved_bars(self):
        def row(minute, status):
            return {
                "time_utc": f"2026-12-20T10:{minute:02d}:00+00:00", "price": 95.0,
                "radar_status": status, "radar_direction": "UNRESOLVED",
                "radar_lookback_bars": 24, "radar_score": 41,
                "range_high": 100.0, "range_low": 90.0,
            }

        active, _events, generation, _state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            None, row(0, "PRE_BREAKOUT_WATCH") | {"radar_direction": "BEARISH"}, 0,
        )
        all_events = []
        for minute in (15, 30, 45, 0):
            if minute == 0:
                current = {
                    "time_utc": "2026-12-20T11:00:00+00:00", "price": 95.0,
                    "radar_status": "COMPRESSION_DIRECTION_UNRESOLVED", "radar_direction": "UNRESOLVED",
                    "radar_lookback_bars": 24, "radar_score": 41,
                    "range_high": 100.0, "range_low": 90.0,
                }
            else:
                current = row(minute, "COMPRESSION_DIRECTION_UNRESOLVED")
            active, events, generation, _state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
                active, current, generation,
            )
            all_events.extend(events)
        self.assertIsNone(active)
        ended = [e for e in all_events if e["event_type"] == "PRE_BREAKOUT_WATCH_ENDED"]
        self.assertEqual(len(ended), 1)
        self.assertEqual(ended[0]["state"], "DIRECTION_PRESSURE_LOST_TIMEOUT")

    def test_pre_breakout_watch_ends_immediately_when_compression_disappears(self):
        initial = {
            "time_utc": "2026-12-20T10:00:00+00:00", "price": 95.0,
            "radar_status": "PRE_BREAKOUT_WATCH", "radar_direction": "BEARISH",
            "radar_lookback_bars": 24, "radar_score": 67,
            "range_high": 100.0, "range_low": 90.0,
        }
        active, _events, generation, _state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(None, initial, 0)
        no_compression = dict(initial)
        no_compression.update({
            "time_utc": "2026-12-20T10:15:00+00:00",
            "radar_status": "NO_CLEAR_COMPRESSION",
            "radar_direction": "UNRESOLVED",
        })
        active, events, generation, state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            active, no_compression, generation,
        )
        self.assertIsNone(active)
        self.assertEqual(state, "ENDED")
        self.assertEqual(events[0]["state"], "NO_CLEAR_COMPRESSION")

    def test_pre_breakout_bullish_watch_survives_a_rising_support_edge(self):
        initial = {
            "time_utc": "2026-12-20T10:00:00+00:00", "price": 95.0,
            "radar_status": "PRE_BREAKOUT_WATCH", "radar_direction": "BULLISH",
            "radar_lookback_bars": 24, "radar_score": 67,
            "range_high": 100.0, "range_low": 90.0,
        }
        active, _events, generation, _state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            None, initial, 0,
        )
        tightened = dict(initial)
        tightened.update({
            "time_utc": "2026-12-20T10:15:00+00:00",
            "radar_status": "PRE_BREAKOUT_EARLY_WATCH",
            "range_low": 96.0,
        })
        active, events, generation, state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            active, tightened, generation,
        )
        self.assertEqual(state, "ACTIVE")
        self.assertIsNotNone(active)
        self.assertEqual(active["latest_range_low"], 96.0)
        self.assertFalse(any(event["event_type"] == "PRE_BREAKOUT_WATCH_ENDED" for event in events))

    def test_pre_breakout_bearish_watch_survives_a_falling_resistance_edge(self):
        initial = {
            "time_utc": "2026-12-20T10:00:00+00:00", "price": 95.0,
            "radar_status": "PRE_BREAKOUT_WATCH", "radar_direction": "BEARISH",
            "radar_lookback_bars": 24, "radar_score": 67,
            "range_high": 100.0, "range_low": 90.0,
        }
        active, _events, generation, _state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            None, initial, 0,
        )
        tightened = dict(initial)
        tightened.update({
            "time_utc": "2026-12-20T10:15:00+00:00",
            "radar_status": "PRE_BREAKOUT_EARLY_WATCH",
            "range_high": 94.0,
        })
        active, events, generation, state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            active, tightened, generation,
        )
        self.assertEqual(state, "ACTIVE")
        self.assertIsNotNone(active)
        self.assertEqual(active["latest_range_high"], 94.0)
        self.assertFalse(any(event["event_type"] == "PRE_BREAKOUT_WATCH_ENDED" for event in events))

    def test_v2_breakout_setup_key_ignores_recomputed_range_level(self):
        first = APP.HistoricalReplayEngine._v2_breakout_detection_key(
            1795442399999, "BULLISH",
        )
        recomputed_level = APP.HistoricalReplayEngine._v2_breakout_detection_key(
            1795442399999, "BULLISH",
        )
        self.assertEqual(first, (1795442399999, "BULLISH"))
        self.assertEqual(first, recomputed_level)
        self.assertIsNone(
            APP.HistoricalReplayEngine._v2_breakout_detection_key(
                1795442399999, "UNRESOLVED",
            )
        )

    def test_pre_breakout_v2_lead_matching_uses_only_v2_watch_and_detection_events(self):
        events = [
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH",
                "time_utc": "2026-12-20T10:00:00+00:00",
                "direction": "BULLISH", "watch_id": "V2-WATCH-1",
                "watch_tier": "EARLY", "price": 100.0,
            },
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH_ENDED",
                "time_utc": "2026-12-20T10:30:00+00:00",
                "direction": "BULLISH", "watch_id": "V2-WATCH-1",
                "state": "BREAKOUT_ALREADY_MOVED",
            },
            {
                "event_type": "V2_BREAKOUT_DETECTED",
                "time_utc": "2026-12-20T10:30:00+00:00",
                "breakout_candle_time_utc": "2026-12-20T10:30:00+00:00",
                "direction": "BULLISH", "state": "EARLY_BREAKOUT",
                "source": "DECISION_ENGINE_V2",
            },
            {
                "event_type": "BREAKOUT_DETECTED",
                "time_utc": "2026-12-20T11:00:00+00:00",
                "breakout_candle_time_utc": "2026-12-20T11:00:00+00:00",
                "direction": "BULLISH", "state": "EARLY_BREAKOUT",
                "source": "LEGACY_BASELINE",
            },
        ]
        leads = APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(
            events,
            watch_event_prefix="V2_",
            detection_event_types={"V2_BREAKOUT_DETECTED"},
        )
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["lead_hours"], 0.5)
        self.assertEqual(leads[0]["watch_id"], "V2-WATCH-1")
        self.assertEqual(leads[0]["breakout_detected_time_utc"], "2026-12-20T10:30:00+00:00")
        summary = APP.HistoricalReplayEngine._summarize_pre_breakout_watch_events(
            events, event_prefix="V2_",
        )
        self.assertEqual(summary["instances"], 1)
        self.assertEqual(summary["end_reason_counts"], {"BREAKOUT_ALREADY_MOVED": 1})

    def test_v2_breakout_match_audit_separates_same_edge_expiry_from_repeat_events(self):
        events = [
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH",
                "time_utc": "2026-12-20T09:00:00+00:00",
                "direction": "BULLISH", "watch_id": "V2-WATCH-CORE",
                "watch_tier": "CORE", "range_high": 100.0, "range_low": 90.0,
            },
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH_ENDED",
                "time_utc": "2026-12-20T10:00:00+00:00",
                "direction": "BULLISH", "watch_id": "V2-WATCH-CORE",
                "watch_tier": "CORE", "state": "MAX_WATCH_AGE_EXPIRED",
                "range_high": 100.0, "range_low": 90.0,
            },
            {
                "event_type": "V2_BREAKOUT_DETECTED",
                "time_utc": "2026-12-20T10:30:00+00:00",
                "breakout_candle_time_utc": "2026-12-20T10:30:00+00:00",
                "direction": "BULLISH", "state": "EARLY_BREAKOUT",
                "breakout_level": 100.0,
            },
            {
                "event_type": "V2_BREAKOUT_DETECTED",
                "time_utc": "2026-12-20T10:45:00+00:00",
                "breakout_candle_time_utc": "2026-12-20T10:45:00+00:00",
                "direction": "BULLISH", "state": "CONFIRMED_BREAKOUT",
                "breakout_level": 100.0,
            },
        ]
        audit = APP.HistoricalReplayEngine._audit_v2_pre_breakout_breakout_matches(
            events, matched_leads=[],
        )
        self.assertEqual(audit["detection_count"], 2)
        self.assertEqual(audit["matched_count"], 0)
        self.assertEqual(audit["repeat_same_level_count"], 1)
        self.assertEqual(audit["independent_unmatched_count"], 1)
        self.assertEqual(
            audit["events"][0]["audit_class"],
            "SAME_EDGE_BREAKOUT_AFTER_WATCH_END_WITHIN_2H",
        )
        self.assertEqual(
            audit["events"][1]["audit_class"],
            "REPEAT_SAME_LEVEL_DETECTION",
        )
        self.assertEqual(
            audit["core_watch_outcome_counts"],
            {"SAME_EDGE_BREAKOUT_AFTER_CORE_WATCH_END": 1},
        )


    def test_v2_matched_breakout_records_prior_same_edge_watch_successor_handoff(self):
        episodes = [
            {
                "watch_id": "V2-CORE-OLD", "direction": "BULLISH", "watch_tier": "CORE",
                "start_time_utc": "2026-12-20T09:00:00+00:00",
                "end_time_utc": "2026-12-20T10:00:00+00:00",
                "end_reason": "MAX_WATCH_AGE_EXPIRED",
                "start_range_high": 100.0, "start_range_low": 90.0,
            },
            {
                "watch_id": "V2-EARLY-NEXT", "direction": "BULLISH", "watch_tier": "EARLY",
                "start_time_utc": "2026-12-20T10:15:00+00:00",
                "end_time_utc": "2026-12-20T10:30:00+00:00",
                "end_reason": "BREAKOUT_ALREADY_MOVED",
                "start_range_high": 100.5, "start_range_low": 90.0,
            },
        ]
        events = [{
            "event_type": "V2_BREAKOUT_DETECTED",
            "time_utc": "2026-12-20T10:45:00+00:00",
            "breakout_candle_time_utc": "2026-12-20T10:45:00+00:00",
            "direction": "BULLISH", "state": "EARLY_BREAKOUT",
            "breakout_level": 100.0,
        }]
        leads = [{
            "direction": "BULLISH",
            "breakout_time_utc": "2026-12-20T10:45:00+00:00",
            "watch_id": "V2-EARLY-NEXT",
            "watch_tier": "EARLY",
            "pre_alert_time_utc": "2026-12-20T10:15:00+00:00",
            "lead_hours": 0.5,
        }]
        audit = APP.HistoricalReplayEngine._audit_v2_pre_breakout_breakout_matches(
            events, matched_leads=leads, watch_episodes=episodes,
        )
        lineage = audit["events"][0]["prior_watch_handoff"]
        self.assertEqual(audit["prior_watch_handoff_count"], 1)
        self.assertEqual(audit["prior_watch_handoff_class_counts"], {
            "SAME_EDGE_BREAKOUT_MATCHED_TO_SUCCESSOR_WATCH": 1,
        })
        self.assertEqual(lineage["prior_watch_id"], "V2-CORE-OLD")
        self.assertEqual(lineage["matched_watch_id"], "V2-EARLY-NEXT")
        self.assertEqual(lineage["gap_after_prior_watch_end_minutes"], 45.0)
        self.assertEqual(lineage["handoff_class"], "SAME_EDGE_BREAKOUT_MATCHED_TO_SUCCESSOR_WATCH")
        self.assertEqual(lineage["authority"], "POST_REPLAY_AUDIT_ONLY_NO_ENTRY")

    def test_v2_matched_breakout_does_not_report_false_handoff_without_same_edge_prior_watch(self):
        episodes = [{
            "watch_id": "V2-OLD-DIFFERENT-RANGE", "direction": "BEARISH", "watch_tier": "CORE",
            "start_time_utc": "2026-12-20T09:00:00+00:00",
            "end_time_utc": "2026-12-20T10:00:00+00:00",
            "end_reason": "MAX_WATCH_AGE_EXPIRED",
            "start_range_high": 110.0, "start_range_low": 100.0,
        }, {
            "watch_id": "V2-NEW", "direction": "BEARISH", "watch_tier": "EARLY",
            "start_time_utc": "2026-12-20T10:15:00+00:00",
            "end_time_utc": "2026-12-20T10:30:00+00:00",
            "end_reason": "BREAKOUT_ALREADY_MOVED",
            "start_range_high": 110.0, "start_range_low": 100.0,
        }]
        events = [{
            "event_type": "V2_BREAKOUT_DETECTED",
            "time_utc": "2026-12-20T10:45:00+00:00",
            "breakout_candle_time_utc": "2026-12-20T10:45:00+00:00",
            "direction": "BEARISH", "state": "EARLY_BREAKOUT",
            "breakout_level": 98.0,
        }]
        leads = [{
            "direction": "BEARISH",
            "breakout_time_utc": "2026-12-20T10:45:00+00:00",
            "watch_id": "V2-NEW", "watch_tier": "EARLY",
            "pre_alert_time_utc": "2026-12-20T10:15:00+00:00",
            "lead_hours": 0.5,
        }]
        audit = APP.HistoricalReplayEngine._audit_v2_pre_breakout_breakout_matches(
            events, matched_leads=leads, watch_episodes=episodes,
        )
        self.assertEqual(audit["prior_watch_handoff_count"], 0)
        self.assertNotIn("prior_watch_handoff", audit["events"][0])


    def test_v2_core_watch_audit_links_same_edge_breakout_to_successor_watch(self):
        events = [
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH",
                "time_utc": "2026-12-20T09:00:00+00:00",
                "direction": "BEARISH", "watch_id": "V2-CORE-1",
                "watch_tier": "CORE", "range_high": 110.0, "range_low": 100.0,
            },
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH_ENDED",
                "time_utc": "2026-12-20T10:00:00+00:00",
                "direction": "BEARISH", "watch_id": "V2-CORE-1",
                "watch_tier": "CORE", "state": "MAX_WATCH_AGE_EXPIRED",
                "range_high": 110.0, "range_low": 100.0,
            },
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH",
                "time_utc": "2026-12-20T10:00:00+00:00",
                "direction": "BEARISH", "watch_id": "V2-EARLY-2",
                "watch_tier": "EARLY", "range_high": 109.0, "range_low": 100.0,
            },
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH_ENDED",
                "time_utc": "2026-12-20T10:30:00+00:00",
                "direction": "BEARISH", "watch_id": "V2-EARLY-2",
                "watch_tier": "EARLY", "state": "BREAKOUT_ALREADY_MOVED",
                "range_high": 109.0, "range_low": 100.0,
            },
            {
                "event_type": "V2_BREAKOUT_DETECTED",
                "time_utc": "2026-12-20T10:30:00+00:00",
                "breakout_candle_time_utc": "2026-12-20T10:30:00+00:00",
                "direction": "BEARISH", "state": "EARLY_BREAKOUT",
                "breakout_level": 100.0,
            },
        ]
        leads = APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(
            events, watch_event_prefix="V2_",
            detection_event_types={"V2_BREAKOUT_DETECTED"},
        )
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["watch_id"], "V2-EARLY-2")
        audit = APP.HistoricalReplayEngine._audit_v2_pre_breakout_breakout_matches(
            events, matched_leads=leads,
        )
        self.assertEqual(
            audit["core_watch_outcome_counts"],
            {"SAME_EDGE_BREAKOUT_MATCHED_TO_ANOTHER_WATCH": 1},
        )
        self.assertEqual(
            audit["core_watch_outcomes"][0]["matched_watch_id"],
            "V2-EARLY-2",
        )
        self.assertEqual(
            audit["core_watch_outcomes"][0]["matched_watch_tier"],
            "EARLY",
        )
        self.assertEqual(
            audit["core_watch_outcomes"][0]["handoff_class"],
            "CORE_TO_EARLY_WATCH_HANDOFF",
        )
        self.assertEqual(
            audit["core_watch_outcomes"][0]["core_upgraded_periods"],
            0,
        )

    def test_v2_core_watch_started_at_core_is_not_counted_as_promotion(self):
        events = [
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH",
                "time_utc": "2026-12-20T09:00:00+00:00",
                "direction": "BULLISH",
                "watch_id": "V2-CORE-START",
                "watch_tier": "CORE",
                "range_high": 100.0,
                "range_low": 90.0,
                "core_promotion_time_utc": "2026-12-20T09:00:00+00:00",
            },
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH_ENDED",
                "time_utc": "2026-12-20T10:00:00+00:00",
                "direction": "BULLISH",
                "watch_id": "V2-CORE-START",
                "watch_tier": "CORE",
                "state": "MAX_WATCH_AGE_EXPIRED",
                "range_high": 100.0,
                "range_low": 90.0,
            },
        ]
        summary = APP.HistoricalReplayEngine._summarize_pre_breakout_watch_events(
            events, event_prefix="V2_",
        )
        self.assertEqual(summary["instances"], 1)
        self.assertEqual(summary["episodes"][0]["watch_tier"], "CORE")
        self.assertEqual(summary["episodes"][0]["upgraded_periods"], 0)
        self.assertIsNone(summary["episodes"][0]["core_promotion_time_utc"])

    def test_v2_core_promotion_requires_and_records_explicit_upgrade_event(self):
        events = [
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH",
                "time_utc": "2026-12-20T09:00:00+00:00",
                "direction": "BULLISH",
                "watch_id": "V2-EARLY-TO-CORE",
                "watch_tier": "EARLY",
                "range_high": 100.0,
                "range_low": 90.0,
            },
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH_UPGRADED",
                "time_utc": "2026-12-20T09:45:00+00:00",
                "direction": "BULLISH",
                "watch_id": "V2-EARLY-TO-CORE",
                "watch_tier": "CORE",
                "latest_watch_score": 72,
                "latest_edge_touches": 4,
            },
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH_ENDED",
                "time_utc": "2026-12-20T10:30:00+00:00",
                "direction": "BULLISH",
                "watch_id": "V2-EARLY-TO-CORE",
                "watch_tier": "CORE",
                "state": "BREAKOUT_ALREADY_MOVED",
                "range_high": 100.0,
                "range_low": 90.0,
            },
        ]
        summary = APP.HistoricalReplayEngine._summarize_pre_breakout_watch_events(
            events, event_prefix="V2_",
        )
        episode = summary["episodes"][0]
        self.assertEqual(episode["watch_tier"], "CORE")
        self.assertEqual(episode["upgraded_periods"], 1)
        self.assertEqual(
            episode["core_promotion_time_utc"],
            "2026-12-20T09:45:00+00:00",
        )
        self.assertEqual(episode["core_promotion_score"], 72)
        self.assertEqual(episode["core_promotion_edge_touches"], 4)

    def test_v2_core_start_does_not_emit_false_core_promoted_csv_event(self):
        start = "2026-12-20T09:00:00+00:00"
        end = "2026-12-20T10:00:00+00:00"
        timeline = [{"time_utc": start}, {"time_utc": end}]
        audit = {
            "events": [],
            "core_watch_outcomes": [{
                "watch_id": "V2-CORE-START",
                "direction": "BULLISH",
                "start_time_utc": start,
                "end_time_utc": end,
                "end_reason": "MAX_WATCH_AGE_EXPIRED",
                "outcome": "MAX_AGE_EXPIRED_NO_SAME_EDGE_BREAKOUT",
                "matched_watch_id": None,
                "core_start_watch_tier": "CORE",
                "core_upgraded_periods": 0,
                # Guard against stale/legacy start-time values being interpreted as promotion.
                "core_promotion_time_utc": start,
                "handoff_class": "CORE_NO_SAME_EDGE_BREAKOUT",
            }],
        }
        rows = APP.HistoricalReplayEngine._attach_v2_pre_breakout_audits_to_timeline(
            timeline, audit,
        )
        start_row = rows[0]
        self.assertIn(
            "CORE_WATCH_STARTED",
            start_row["decision_engine_v2_core_watch_lifecycle_event_types"],
        )
        self.assertNotIn(
            "CORE_PROMOTED",
            start_row["decision_engine_v2_core_watch_lifecycle_event_types"],
        )

    def test_v2_breakout_and_core_audits_are_attached_to_csv_timeline_rows(self):
        timeline = [
            {"time_utc": "2026-12-20T09:00:00+00:00"},
            {"time_utc": "2026-12-20T09:30:00+00:00"},
            {"time_utc": "2026-12-20T10:00:00+00:00"},
            {"time_utc": "2026-12-20T10:30:00+00:00"},
        ]
        match_audit = {
            "events": [{
                "direction": "BEARISH",
                "breakout_time_utc": "2026-12-20T10:30:00+00:00",
                "breakout_detected_time_utc": "2026-12-20T10:30:00+00:00",
                "breakout_level": 100.0,
                "audit_class": "MATCHED_PRE_BREAKOUT_WATCH",
                "watch_id": "V2-EARLY-2",
                "watch_tier": "EARLY",
                "lead_hours": 0.5,
            }],
            "core_watch_outcomes": [{
                "watch_id": "V2-CORE-1",
                "direction": "BEARISH",
                "start_time_utc": "2026-12-20T09:00:00+00:00",
                "end_time_utc": "2026-12-20T10:00:00+00:00",
                "end_reason": "MAX_WATCH_AGE_EXPIRED",
                "outcome": "SAME_EDGE_BREAKOUT_MATCHED_TO_ANOTHER_WATCH",
                "matched_breakout_time_utc": None,
                "candidate_breakout_time_utc": "2026-12-20T10:30:00+00:00",
                "matched_watch_id": "V2-EARLY-2",
                "matched_watch_tier": "EARLY",
                "handoff_class": "CORE_TO_EARLY_WATCH_HANDOFF",
                "core_start_watch_tier": "EARLY",
                "core_start_watch_score": 52,
                "core_peak_watch_score": 68,
                "core_start_edge_touches": 1,
                "core_peak_edge_touches": 3,
                "core_upgraded_periods": 1,
                "core_promotion_time_utc": "2026-12-20T09:30:00+00:00",
                "core_promotion_score": 68,
                "core_promotion_edge_touches": 3,
                "lead_hours": None,
            }],
        }
        attached = APP.HistoricalReplayEngine._attach_v2_pre_breakout_audits_to_timeline(
            timeline, match_audit,
        )
        rows = {row["time_utc"]: row for row in attached}
        breakout_row = rows["2026-12-20T10:30:00+00:00"]
        self.assertEqual(
            breakout_row["decision_engine_v2_breakout_match_audit_class"],
            "MATCHED_PRE_BREAKOUT_WATCH",
        )
        self.assertEqual(
            breakout_row["decision_engine_v2_breakout_match_audit_watch_id"],
            "V2-EARLY-2",
        )
        self.assertEqual(
            breakout_row["decision_engine_v2_breakout_match_audit_lead_hours"],
            0.5,
        )
        end_row = rows["2026-12-20T10:00:00+00:00"]
        self.assertEqual(
            end_row["decision_engine_v2_core_watch_outcome"],
            "SAME_EDGE_BREAKOUT_MATCHED_TO_ANOTHER_WATCH",
        )
        self.assertEqual(
            end_row["decision_engine_v2_core_watch_handoff_class"],
            "CORE_TO_EARLY_WATCH_HANDOFF",
        )
        self.assertEqual(
            end_row["decision_engine_v2_core_watch_matched_watch_tier"],
            "EARLY",
        )
        promotion_row = rows["2026-12-20T09:30:00+00:00"]
        self.assertIn(
            "CORE_PROMOTED",
            promotion_row["decision_engine_v2_core_watch_lifecycle_event_types"],
        )
        self.assertIn(
            "CORE_WATCH_STARTED",
            rows["2026-12-20T09:00:00+00:00"]["decision_engine_v2_core_watch_lifecycle_event_types"],
        )

    def test_v2_same_range_rearm_requires_timeout_compression_near_edge_and_full_flow(self):
        ended_watch = {
            "watch_id": "PRE-BREAKOUT-0026",
            "time_utc": "2026-12-13T04:44:59+00:00",
            "state": "DIRECTION_PRESSURE_LOST_TIMEOUT",
            "direction": "BULLISH",
            "range_high": 100.0,
            "range_low": 90.0,
        }
        row = {
            "time_utc": "2026-12-13T04:59:59+00:00",
            "price": 98.0,
            "radar_status": "COMPRESSION_DIRECTION_UNRESOLVED",
            "compression_valid": True,
            "range_high": 100.0,
            "range_low": 92.0,
            "radar_score": 49,
            "top_touches": 2,
            "spot_flow_15m": "BULLISH",
            "spot_flow_1h": "BULLISH",
            "futures_flow_15m": "BULLISH",
            "futures_flow_1h": "BULLISH",
        }
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_rearm(
            ended_watch, row,
        )
        self.assertTrue(result["eligible"])
        self.assertEqual(result["reason"], "SAME_RANGE_NEAR_EDGE_WITH_SPOT_FUTURES_15M_1H_CONFIRMATION")
        self.assertEqual(result["direction"], "BULLISH")
        self.assertEqual(result["edge_distance_fraction"], 0.25)
        self.assertEqual(result["age_minutes"], 15.0)

    def test_v2_post_watch_audit_covers_all_timeout_episodes_and_uses_v2_score(self):
        timeline = [
            {
                "time_utc": "2026-12-20T10:15:00+00:00",
                "radar_score": 99,  # Legacy baseline must not drive this audit.
                "decision_engine_v2_breakout_watch_score": 49,
                "decision_engine_v2_post_watch_continuation_from_watch_id": "V2-TIMEOUT-1",
                "decision_engine_v2_post_watch_continuation_state": "PENDING",
                "decision_engine_v2_post_watch_continuation_reason": "CONTINUATION_SCORE_BELOW_THRESHOLD",
                "decision_engine_v2_post_watch_continuation_score_gate_state": "BLOCKED",
                "decision_engine_v2_post_watch_continuation_flow_gate_state": "PASS",
                "flow_spot_15m": "BULLISH",
                "flow_spot_1h": "BULLISH",
                "flow_futures_15m": "BULLISH",
                "flow_futures_1h": "BULLISH",
            },
            {
                "time_utc": "2026-12-20T10:30:00+00:00",
                "radar_score": 10,
                "decision_engine_v2_breakout_watch_score": 57,
                "decision_engine_v2_post_watch_continuation_from_watch_id": "V2-TIMEOUT-1",
                "decision_engine_v2_post_watch_continuation_state": "READY",
                "decision_engine_v2_post_watch_continuation_reason": "SAME_RANGE_FULL_FLOW_CONTINUATION_SCORE_CONFIRMATION",
                "decision_engine_v2_post_watch_continuation_score_gate_state": "PASS",
                "decision_engine_v2_post_watch_continuation_flow_gate_state": "PASS",
                "flow_spot_15m": "BULLISH",
                "flow_spot_1h": "BULLISH",
                "flow_futures_15m": "BULLISH",
                "flow_futures_1h": "BULLISH",
            },
            {
                "time_utc": "2026-12-20T11:15:00+00:00",
                "price": 105.0,
                "decision_engine_v2_breakout_compression_valid": True,
                "decision_engine_v2_breakout_watch_direction": "BEARISH",
                "decision_engine_v2_breakout_range_high": 110.0,
                "decision_engine_v2_breakout_range_low": 100.0,
                "decision_engine_v2_breakout_watch_score": 57,
                "flow_spot_15m": "BEARISH",
                "flow_spot_1h": "BEARISH",
                "flow_futures_15m": "BEARISH",
                "flow_futures_1h": "BEARISH",
            },
            {
                "time_utc": "2026-12-20T11:30:00+00:00",
                "price": 104.0,
                "decision_engine_v2_breakout_compression_valid": True,
                "decision_engine_v2_breakout_watch_direction": "BEARISH",
                "decision_engine_v2_breakout_range_high": 110.0,
                "decision_engine_v2_breakout_range_low": 100.0,
                "decision_engine_v2_breakout_watch_score": 52,
                "flow_spot_15m": "BEARISH",
                "flow_spot_1h": "BEARISH",
                "flow_futures_15m": "BEARISH",
                "flow_futures_1h": "BEARISH",
            },
            {
                "time_utc": "2026-12-20T11:45:00+00:00",
                "price": 104.0,
                "decision_engine_v2_breakout_compression_valid": True,
                "decision_engine_v2_breakout_watch_direction": "BEARISH",
                "decision_engine_v2_breakout_range_high": 110.0,
                "decision_engine_v2_breakout_range_low": 100.0,
                "decision_engine_v2_breakout_watch_score": 62,
                "flow_spot_15m": "BEARISH",
                "flow_spot_1h": "BEARISH",
                "flow_futures_15m": "BEARISH",
                "flow_futures_1h": "BULLISH",
            },
            {
                "time_utc": "2026-12-20T13:15:00+00:00",
                "price": 104.0,
                "decision_engine_v2_breakout_compression_valid": True,
                "decision_engine_v2_breakout_watch_direction": "BEARISH",
                "decision_engine_v2_breakout_range_high": 110.0,
                "decision_engine_v2_breakout_range_low": 100.0,
                "decision_engine_v2_breakout_watch_score": 99,
                "flow_spot_15m": "BEARISH",
                "flow_spot_1h": "BEARISH",
                "flow_futures_15m": "BEARISH",
                "flow_futures_1h": "BEARISH",
            },
        ]
        episodes = [
            {
                "watch_id": "V2-TIMEOUT-1",
                "direction": "BULLISH",
                "watch_tier": "EARLY",
                "end_time_utc": "2026-12-20T10:00:00+00:00",
                "end_reason": "DIRECTION_PRESSURE_LOST_TIMEOUT",
            },
            {
                "watch_id": "V2-MAX-AGE-2",
                "direction": "BEARISH",
                "watch_tier": "CORE",
                "start_time_utc": "2026-12-20T10:00:00+00:00",
                "start_range_high": 110.0,
                "start_range_low": 100.0,
                "end_time_utc": "2026-12-20T11:00:00+00:00",
                "end_reason": "MAX_WATCH_AGE_EXPIRED",
            },
            {
                "watch_id": "V2-EARLY-SUCCESSOR",
                "direction": "BEARISH",
                "watch_tier": "EARLY",
                "start_time_utc": "2026-12-20T11:15:00+00:00",
                "start_range_high": 110.0,
                "start_range_low": 100.0,
                "end_time_utc": "2026-12-20T11:45:00+00:00",
                "end_reason": "BREAKOUT_ALREADY_MOVED",
            },
        ]
        breakout_audit = [{
            "watch_id": "V2-TIMEOUT-1",
            "direction": "BULLISH",
            "breakout_time_utc": "2026-12-20T17:30:00+00:00",
            "audit_class": "SAME_EDGE_BREAKOUT_AFTER_WATCH_END_WITHIN_24H",
            "gap_after_end_minutes": 450,
            "breakout_level": 100.0,
        }, {
            "watch_id": "V2-EARLY-SUCCESSOR",
            "watch_tier": "EARLY",
            "direction": "BEARISH",
            "breakout_time_utc": "2026-12-20T11:45:00+00:00",
            "breakout_detected_time_utc": "2026-12-20T11:45:00+00:00",
            "audit_class": "MATCHED_PRE_BREAKOUT_WATCH",
            "breakout_level": 100.0,
        }]
        rearm_events = [{
            "prior_watch_id": "V2-TIMEOUT-1",
            "watch_id": "V2-REARM-1",
            "time_utc": "2026-12-20T10:30:00+00:00",
            "rearm_mode": "POST_TIMEOUT_FULL_FLOW_CONTINUATION",
            "score_gate_state": "PASS",
            "flow_gate_state": "PASS",
        }]

        audit = APP.HistoricalReplayEngine._summarize_v2_pre_breakout_post_watch_recovery_audit(
            timeline, episodes, breakout_audit, rearm_events, 55.0,
        )
        self.assertEqual(audit["timeout_watch_count"], 2)
        self.assertEqual(audit["timeout_end_reason_counts"], {
            "DIRECTION_PRESSURE_LOST_TIMEOUT": 1,
            "MAX_WATCH_AGE_EXPIRED": 1,
        })
        self.assertEqual(audit["monitored_watch_count"], 1)
        self.assertEqual(audit["not_monitored_max_watch_age_count"], 1)
        self.assertEqual(audit["post_watch_monitor_bar_count"], 2)
        self.assertEqual(audit["full_four_lane_flow_aligned_bars"], 2)
        self.assertEqual(audit["full_flow_and_score_gate_pass_bars"], 1)
        self.assertEqual(audit["score_below_threshold_with_full_flow_bars"], 1)

        monitored = audit["watch_audits"][0]
        self.assertEqual(monitored["max_v2_breakout_watch_score"], 57.0)
        self.assertEqual(monitored["max_v2_score_with_full_flow"], 57.0)
        self.assertEqual(
            monitored["first_full_flow_aligned_time_utc"],
            "2026-12-20T10:15:00+00:00",
        )
        self.assertEqual(
            monitored["first_score_and_flow_gate_pass_time_utc"],
            "2026-12-20T10:30:00+00:00",
        )
        self.assertEqual(
            monitored["same_watch_breakout_audit"][0]["gap_after_end_minutes"],
            450,
        )
        self.assertEqual(monitored["rearm_events"][0]["rearm_mode"], "POST_TIMEOUT_FULL_FLOW_CONTINUATION")

        max_age = audit["watch_audits"][1]
        self.assertEqual(max_age["monitor_status"], "NOT_MONITORED_MAX_WATCH_AGE_POLICY")
        self.assertEqual(max_age["post_watch_bar_count"], 0)
        observer = max_age["max_age_observation"]
        self.assertEqual(observer["status"], "SAME_RANGE_COMPRESSION_OBSERVED")
        self.assertEqual(observer["authority"], "OBSERVATION_ONLY_NO_REARM_NO_ENTRY")
        self.assertEqual(observer["observation_bar_count"], 3)
        self.assertEqual(observer["full_four_lane_flow_aligned_bars"], 2)
        self.assertEqual(observer["score_and_flow_observation_pass_bars"], 1)
        self.assertEqual(observer["score_below_threshold_with_full_flow_bars"], 1)
        self.assertEqual(observer["max_v2_breakout_watch_score"], 62.0)
        self.assertEqual(observer["max_v2_score_with_full_flow"], 57.0)
        self.assertEqual(
            observer["first_score_and_flow_observation_pass_time_utc"],
            "2026-12-20T11:15:00+00:00",
        )
        self.assertEqual(audit["max_watch_age_observation_watch_count"], 1)
        self.assertEqual(audit["max_watch_age_observation_bar_count"], 3)
        self.assertEqual(audit["max_watch_age_score_and_flow_observation_pass_bars"], 1)
        self.assertEqual(audit["max_watch_age_same_edge_breakout_watch_count"], 1)
        self.assertEqual(audit["max_watch_age_same_edge_breakout_count"], 1)
        self.assertEqual(audit["max_watch_age_successor_handoff_watch_count"], 1)
        self.assertEqual(audit["max_watch_age_score_flow_pass_before_breakout_watch_count"], 1)
        self.assertEqual(
            audit["max_watch_age_observation_watch_audits"][0]["authority"],
            "OBSERVATION_ONLY_NO_REARM_NO_ENTRY",
        )
        self.assertEqual(
            observer["breakout_lineage_status"],
            "SAME_EDGE_BREAKOUT_MATCHED_TO_SUCCESSOR_WATCH",
        )
        self.assertEqual(observer["same_edge_breakout_count"], 1)
        self.assertEqual(
            observer["first_same_edge_breakout_handoff_class"],
            "MAX_AGE_TO_EARLY_SUCCESSOR_WATCH",
        )
        self.assertEqual(
            observer["first_same_edge_breakout_matched_watch_id"],
            "V2-EARLY-SUCCESSOR",
        )
        self.assertTrue(observer["first_score_flow_pass_before_first_breakout"])
        self.assertEqual(
            observer["minutes_from_first_score_flow_pass_to_first_breakout"],
            30.0,
        )
        self.assertEqual(
            observer["breakout_lineage_authority"],
            "POST_REPLAY_AUDIT_ONLY_NO_ENTRY",
        )

    def test_v2_max_age_observation_is_attached_to_csv_at_watch_end(self):
        timeline = [{"time_utc": "2026-12-20T11:00:00+00:00"}]
        recovery_audit = {
            "max_watch_age_observation_watch_audits": [{
                "watch_id": "V2-MAX-AGE-1",
                "direction": "BEARISH",
                "watch_tier": "CORE",
                "end_time_utc": "2026-12-20T11:00:00+00:00",
                "end_reason": "MAX_WATCH_AGE_EXPIRED",
                "status": "SAME_RANGE_COMPRESSION_OBSERVED",
                "observation_horizon_hours": 2.0,
                "observation_bar_count": 3,
                "full_four_lane_flow_aligned_bars": 2,
                "score_and_flow_observation_pass_bars": 1,
                "same_edge_breakout_count": 1,
                "first_same_edge_breakout_time_utc": "2026-12-20T11:45:00+00:00",
                "first_same_edge_breakout_handoff_class": "MAX_AGE_TO_EARLY_SUCCESSOR_WATCH",
                "same_edge_breakout_audits": [{
                    "breakout_time_utc": "2026-12-20T11:45:00+00:00",
                    "matched_watch_id": "V2-EARLY-SUCCESSOR",
                    "handoff_class": "MAX_AGE_TO_EARLY_SUCCESSOR_WATCH",
                }],
                "authority": "OBSERVATION_ONLY_NO_REARM_NO_ENTRY",
            }],
        }
        rows = APP.HistoricalReplayEngine._attach_v2_pre_breakout_audits_to_timeline(
            timeline, {"events": [], "core_watch_outcomes": []}, recovery_audit,
        )
        self.assertEqual(rows[0]["decision_engine_v2_max_age_observation_event_count"], 1)
        self.assertEqual(
            rows[0]["decision_engine_v2_max_age_observation_event_types"],
            "MAX_WATCH_AGE_OBSERVATION_ONLY",
        )
        event = __import__("json").loads(
            rows[0]["decision_engine_v2_max_age_observation_events_json"]
        )[0]
        self.assertEqual(event["watch_id"], "V2-MAX-AGE-1")
        self.assertEqual(event["authority"], "OBSERVATION_ONLY_NO_REARM_NO_ENTRY")
        self.assertEqual(
            rows[0]["decision_engine_v2_max_age_observation_same_edge_breakout_count"],
            1,
        )
        self.assertEqual(
            rows[0]["decision_engine_v2_max_age_observation_first_breakout_time_utc"],
            "2026-12-20T11:45:00+00:00",
        )
        self.assertEqual(
            rows[0]["decision_engine_v2_max_age_observation_breakout_handoff_class"],
            "MAX_AGE_TO_EARLY_SUCCESSOR_WATCH",
        )
        lineage = __import__("json").loads(
            rows[0]["decision_engine_v2_max_age_observation_breakouts_json"]
        )
        self.assertEqual(lineage[0]["matched_watch_id"], "V2-EARLY-SUCCESSOR")

    def test_v2_post_timeout_continuation_rearms_away_from_edge_only_on_strong_full_flow(self):
        ended_watch = {
            "watch_id": "PRE-BREAKOUT-POST-TIMEOUT",
            "time_utc": "2026-12-13T04:44:59+00:00",
            "state": "DIRECTION_PRESSURE_LOST_TIMEOUT",
            "direction": "BULLISH",
            "range_high": 100.0,
            "range_low": 90.0,
        }
        row = {
            "time_utc": "2026-12-13T05:14:59+00:00",
            "price": 96.0,
            "radar_status": "COMPRESSION_DIRECTION_UNRESOLVED",
            "compression_valid": True,
            "range_high": 100.0,
            "range_low": 90.0,
            "radar_score": 60,
            "spot_flow_15m": "BULLISH",
            "spot_flow_1h": "BULLISH",
            "futures_flow_15m": "BULLISH",
            "futures_flow_1h": "BULLISH",
        }

        strict = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_rearm(
            ended_watch, row,
        )
        self.assertFalse(strict["eligible"])
        self.assertEqual(strict["reason"], "PRICE_NOT_YET_NEAR_ACTIVE_EDGE")
        self.assertEqual(strict["edge_distance_fraction"], 0.4)

        continuation = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_continuation_rearm(
            ended_watch, row,
        )
        self.assertTrue(continuation["eligible"])
        self.assertEqual(
            continuation["reason"],
            "SAME_RANGE_FULL_FLOW_CONTINUATION_SCORE_CONFIRMATION",
        )
        self.assertEqual(continuation["score_threshold"], 55.0)
        self.assertEqual(continuation["edge_distance_fraction"], 0.4)
        self.assertEqual(
            continuation["rearm_mode"],
            "POST_TIMEOUT_FULL_FLOW_CONTINUATION",
        )
        self.assertFalse(continuation.get("score_gate_override", False))

    def test_v2_post_timeout_continuation_requires_score_55_and_all_four_flow_lanes(self):
        ended_watch = {
            "watch_id": "PRE-BREAKOUT-POST-TIMEOUT",
            "time_utc": "2026-12-13T04:44:59+00:00",
            "state": "DIRECTION_PRESSURE_LOST_TIMEOUT",
            "direction": "BULLISH",
            "range_high": 100.0,
            "range_low": 90.0,
        }
        aligned = {
            "time_utc": "2026-12-13T05:14:59+00:00",
            "price": 96.0,
            "radar_status": "COMPRESSION_DIRECTION_UNRESOLVED",
            "compression_valid": True,
            "range_high": 100.0,
            "range_low": 90.0,
            "radar_score": 54.99,
            "spot_flow_15m": "BULLISH",
            "spot_flow_1h": "BULLISH",
            "futures_flow_15m": "BULLISH",
            "futures_flow_1h": "BULLISH",
        }
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_continuation_rearm(
            ended_watch, aligned,
        )
        self.assertFalse(result["eligible"])
        self.assertFalse(result["terminal"])
        self.assertEqual(result["reason"], "CONTINUATION_SCORE_BELOW_THRESHOLD")
        self.assertEqual(result["score_gate_state"], "BLOCKED")
        self.assertEqual(result["flow_gate_state"], "PASS")

        mixed = dict(aligned, radar_score=60, futures_flow_1h="BEARISH")
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_continuation_rearm(
            ended_watch, mixed,
        )
        self.assertFalse(result["eligible"])
        self.assertFalse(result["terminal"])
        self.assertEqual(result["reason"], "CONTINUATION_FULL_FLOW_NOT_ALIGNED")
        self.assertEqual(result["score_gate_state"], "PASS")
        self.assertEqual(result["flow_gate_state"], "BLOCKED")

    def test_v2_post_timeout_continuation_rejects_broken_or_redefined_range(self):
        ended_watch = {
            "watch_id": "PRE-BREAKOUT-POST-TIMEOUT",
            "time_utc": "2026-12-13T04:44:59+00:00",
            "state": "DIRECTION_PRESSURE_LOST_TIMEOUT",
            "direction": "BULLISH",
            "range_high": 100.0,
            "range_low": 90.0,
        }
        base = {
            "time_utc": "2026-12-13T05:14:59+00:00",
            "price": 96.0,
            "radar_status": "COMPRESSION_DIRECTION_UNRESOLVED",
            "compression_valid": True,
            "range_high": 100.0,
            "range_low": 90.0,
            "radar_score": 60,
            "spot_flow_15m": "BULLISH",
            "spot_flow_1h": "BULLISH",
            "futures_flow_15m": "BULLISH",
            "futures_flow_1h": "BULLISH",
        }
        broken = dict(base, price=101.0)
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_continuation_rearm(
            ended_watch, broken,
        )
        self.assertFalse(result["eligible"])
        self.assertTrue(result["terminal"])
        self.assertEqual(result["reason"], "PRICE_LEFT_COMPRESSED_RANGE")

        redefined = dict(base, range_high=103.0)
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_continuation_rearm(
            ended_watch, redefined,
        )
        self.assertFalse(result["eligible"])
        self.assertTrue(result["terminal"])
        self.assertEqual(result["reason"], "SAME_RANGE_EDGE_NOT_PRESERVED")

    def test_v2_same_range_rearm_low_score_override_requires_all_four_flow_lanes(self):
        ended_watch = {
            "watch_id": "PRE-BREAKOUT-0026",
            "time_utc": "2026-12-13T04:44:59+00:00",
            "state": "DIRECTION_PRESSURE_LOST_TIMEOUT",
            "direction": "BULLISH",
            "range_high": 100.0,
            "range_low": 90.0,
        }
        aligned = {
            "time_utc": "2026-12-13T04:59:59+00:00",
            "price": 98.0,
            "radar_status": "COMPRESSION_DIRECTION_UNRESOLVED",
            "compression_valid": True,
            "range_high": 100.0,
            "range_low": 92.0,
            "radar_score": 20,
            "spot_flow_15m": "BULLISH",
            "spot_flow_1h": "BULLISH",
            "futures_flow_15m": "BULLISH",
            "futures_flow_1h": "BULLISH",
        }
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_rearm(
            ended_watch, aligned,
        )
        self.assertTrue(result["eligible"])
        self.assertEqual(
            result["reason"],
            "SAME_RANGE_NEAR_EDGE_WITH_FULL_FLOW_SCORE_OVERRIDE",
        )
        self.assertTrue(result["score_gate_override"])
        self.assertEqual(result["score_gate_state"], "OVERRIDDEN_FULL_FLOW")
        self.assertEqual(result["flow_gate_state"], "PASS")
        self.assertEqual(result["radar_score"], 20.0)
        self.assertEqual(result["score_threshold"], 45.0)

        mixed = dict(aligned, futures_flow_1h="BEARISH")
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_rearm(
            ended_watch, mixed,
        )
        self.assertFalse(result["eligible"])
        self.assertEqual(
            result["reason"],
            "SPOT_FUTURES_15M_1H_NOT_FULLY_ALIGNED",
        )
        self.assertEqual(result["flow_gate_state"], "BLOCKED")
        self.assertEqual(
            result["score_gate_state"],
            "WAITING_FOR_FULL_FLOW_OVERRIDE",
        )

    def test_v2_same_range_rearm_rejects_mixed_flow_and_price_far_from_edge(self):
        ended_watch = {
            "watch_id": "PRE-BREAKOUT-0026",
            "time_utc": "2026-12-13T04:44:59+00:00",
            "state": "DIRECTION_PRESSURE_LOST_TIMEOUT",
            "direction": "BULLISH",
            "range_high": 100.0,
            "range_low": 90.0,
        }
        base = {
            "time_utc": "2026-12-13T04:59:59+00:00",
            "price": 98.0,
            "radar_status": "COMPRESSION_DIRECTION_UNRESOLVED",
            "compression_valid": True,
            "range_high": 100.0,
            "range_low": 92.0,
            "radar_score": 49,
            "top_touches": 2,
            "spot_flow_15m": "BULLISH",
            "spot_flow_1h": "BULLISH",
            "futures_flow_15m": "BULLISH",
            "futures_flow_1h": "BULLISH",
        }
        mixed = dict(base, futures_flow_1h="BEARISH")
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_rearm(ended_watch, mixed)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "SPOT_FUTURES_15M_1H_NOT_FULLY_ALIGNED")
        far = dict(base, price=96.0)
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_rearm(ended_watch, far)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "PRICE_NOT_YET_NEAR_ACTIVE_EDGE")
        self.assertFalse(result["terminal"])

    def test_v2_same_range_rearm_never_revives_redefined_expired_or_invalidated_watch(self):
        ended_watch = {
            "watch_id": "PRE-BREAKOUT-0026",
            "time_utc": "2026-12-13T04:44:59+00:00",
            "state": "DIRECTION_PRESSURE_LOST_TIMEOUT",
            "direction": "BULLISH",
            "range_high": 100.0,
            "range_low": 90.0,
        }
        row = {
            "time_utc": "2026-12-13T04:59:59+00:00",
            "price": 98.0,
            "radar_status": "COMPRESSION_DIRECTION_UNRESOLVED",
            "compression_valid": True,
            "range_high": 102.0,
            "range_low": 92.0,
            "radar_score": 49,
            "top_touches": 2,
            "spot_flow_15m": "BULLISH",
            "spot_flow_1h": "BULLISH",
            "futures_flow_15m": "BULLISH",
            "futures_flow_1h": "BULLISH",
        }
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_rearm(ended_watch, row)
        self.assertFalse(result["eligible"])
        self.assertTrue(result["terminal"])
        self.assertEqual(result["reason"], "SAME_RANGE_EDGE_NOT_PRESERVED")
        expired = dict(row, range_high=100.0, time_utc="2026-12-13T07:00:00+00:00")
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_rearm(ended_watch, expired)
        self.assertFalse(result["eligible"])
        self.assertTrue(result["terminal"])
        self.assertEqual(result["reason"], "REARM_WINDOW_EXPIRED")
        invalid_end = dict(ended_watch, state="RANGE_REDEFINED")
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_rearm(invalid_end, row)
        self.assertFalse(result["eligible"])
        self.assertTrue(result["terminal"])
        self.assertEqual(result["reason"], "END_REASON_NOT_REARMABLE")
        opposite_pressure = dict(row, radar_direction="BEARISH")
        result = APP.HistoricalReplayEngine._evaluate_v2_pre_breakout_rearm(
            ended_watch, opposite_pressure,
        )
        self.assertFalse(result["eligible"])
        self.assertTrue(result["terminal"])
        self.assertEqual(result["reason"], "OPPOSITE_DIRECTION_PRESSURE")

    def test_v2_near_miss_audit_flags_same_range_breakout_after_timeout_only(self):
        events = [
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH_ENDED",
                "time_utc": "2026-12-20T10:30:00+00:00",
                "direction": "BULLISH",
                "watch_id": "V2-WATCH-1",
                "state": "DIRECTION_PRESSURE_LOST_TIMEOUT",
                "range_high": 100.0,
                "range_low": 90.0,
            },
            {
                "event_type": "V2_BREAKOUT_DETECTED",
                "time_utc": "2026-12-20T11:00:00+00:00",
                "breakout_candle_time_utc": "2026-12-20T11:00:00+00:00",
                "direction": "BULLISH", "state": "EARLY_BREAKOUT",
                "breakout_level": 100.5,
            },
            {
                "event_type": "V2_BREAKOUT_DETECTED",
                "time_utc": "2026-12-20T14:00:00+00:00",
                "breakout_candle_time_utc": "2026-12-20T14:00:00+00:00",
                "direction": "BULLISH", "state": "EARLY_BREAKOUT",
                "breakout_level": 100.5,
            },
        ]
        result = APP.HistoricalReplayEngine._summarize_v2_pre_breakout_near_misses(
            events, max_gap_hours=2.0,
        )
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["end_reason_counts"], {"DIRECTION_PRESSURE_LOST_TIMEOUT": 1})
        self.assertEqual(result["episodes"][0]["watch_id"], "V2-WATCH-1")
        self.assertEqual(result["episodes"][0]["lead_after_end_minutes"], 30.0)
        self.assertEqual(
            result["episodes"][0]["classification"],
            "SAME_RANGE_BREAKOUT_AFTER_WATCH_END",
        )

        matched = APP.HistoricalReplayEngine._summarize_v2_pre_breakout_near_misses(
            events,
            matched_leads=[{
                "direction": "BULLISH",
                "breakout_time_utc": "2026-12-20T11:00:00+00:00",
            }],
            max_gap_hours=2.0,
        )
        self.assertEqual(matched["count"], 0)

    def test_v2_near_miss_audit_ignores_different_range_edge_and_wrong_direction(self):
        events = [
            {
                "event_type": "V2_PRE_BREAKOUT_WATCH_ENDED",
                "time_utc": "2026-12-20T10:30:00+00:00",
                "direction": "BULLISH",
                "watch_id": "V2-WATCH-1",
                "state": "RANGE_REDEFINED",
                "range_high": 100.0,
                "range_low": 90.0,
            },
            {
                "event_type": "V2_BREAKOUT_DETECTED",
                "time_utc": "2026-12-20T11:00:00+00:00",
                "breakout_candle_time_utc": "2026-12-20T11:00:00+00:00",
                "direction": "BULLISH", "state": "EARLY_BREAKOUT",
                "breakout_level": 105.0,
            },
            {
                "event_type": "V2_BREAKOUT_DETECTED",
                "time_utc": "2026-12-20T11:15:00+00:00",
                "breakout_candle_time_utc": "2026-12-20T11:15:00+00:00",
                "direction": "BEARISH", "state": "EARLY_BREAKOUT",
                "breakout_level": 90.0,
            },
        ]
        result = APP.HistoricalReplayEngine._summarize_v2_pre_breakout_near_misses(
            events, max_gap_hours=2.0,
        )
        self.assertEqual(result["count"], 0)

    def test_pre_breakout_watch_ends_when_range_is_materially_redefined(self):
        initial = {
            "time_utc": "2026-12-20T10:00:00+00:00", "price": 95.0,
            "radar_status": "PRE_BREAKOUT_WATCH", "radar_direction": "BEARISH",
            "radar_lookback_bars": 24, "radar_score": 67,
            "range_high": 100.0, "range_low": 90.0,
        }
        active, _events, generation, _state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(None, initial, 0)
        redefined = dict(initial)
        redefined.update({
            "time_utc": "2026-12-20T10:15:00+00:00",
            "radar_status": "COMPRESSION_DIRECTION_UNRESOLVED",
            "radar_direction": "UNRESOLVED",
            "range_high": 102.0,
        })
        active, events, generation, state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            active, redefined, generation,
        )
        self.assertIsNone(active)
        self.assertEqual(state, "ENDED")
        self.assertEqual(events[0]["state"], "RANGE_REDEFINED")

    def test_pre_breakout_watch_softened_episode_still_matches_live_touch(self):
        rows = [
            {
                "time_utc": "2026-12-20T10:00:00+00:00", "price": 95.0,
                "radar_status": "PRE_BREAKOUT_WATCH", "radar_direction": "BEARISH",
                "radar_lookback_bars": 24, "radar_score": 67,
                "range_high": 100.0, "range_low": 90.0,
            },
            {
                "time_utc": "2026-12-20T10:15:00+00:00", "price": 94.5,
                "radar_status": "COMPRESSION_DIRECTION_UNRESOLVED", "radar_direction": "UNRESOLVED",
                "radar_lookback_bars": 24, "radar_score": 41,
                "range_high": 100.0, "range_low": 90.0,
            },
            {
                "time_utc": "2026-12-20T10:30:00+00:00", "price": 89.0,
                "radar_status": "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE", "radar_direction": "BEARISH",
                "radar_lookback_bars": 24, "radar_score": 67,
                "range_high": 100.0, "range_low": 90.0,
            },
        ]
        active = None
        generation = 0
        events = []
        for item in rows:
            active, generated, generation, _state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
                active, item, generation,
            )
            events.extend(generated)
        touches = APP.HistoricalReplayEngine._calculate_pre_breakout_touch_lead_times(events)
        self.assertEqual(len(touches), 1)
        self.assertEqual(touches[0]["lead_hours"], 0.5)
        self.assertEqual(touches[0]["pre_alert_time_utc"], rows[0]["time_utc"])

    def test_pre_breakout_watch_summary_reports_soften_restore_and_end_reason(self):
        events = [
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-20T10:00:00+00:00", "direction": "BEARISH", "watch_id": "PRE-BREAKOUT-0001", "price": 95},
            {"event_type": "PRE_BREAKOUT_WATCH_WEAKENED", "time_utc": "2026-12-20T10:15:00+00:00", "direction": "BEARISH", "watch_id": "PRE-BREAKOUT-0001"},
            {"event_type": "PRE_BREAKOUT_WATCH_RESTORED", "time_utc": "2026-12-20T10:30:00+00:00", "direction": "BEARISH", "watch_id": "PRE-BREAKOUT-0001"},
            {"event_type": "PRE_BREAKOUT_WATCH_ENDED", "time_utc": "2026-12-20T10:45:00+00:00", "direction": "BEARISH", "watch_id": "PRE-BREAKOUT-0001", "state": "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE", "price": 89},
        ]
        summary = APP.HistoricalReplayEngine._summarize_pre_breakout_watch_events(events)
        self.assertEqual(summary["instances"], 1)
        self.assertEqual(summary["softened_periods"], 1)
        self.assertEqual(summary["restored_periods"], 1)
        self.assertEqual(summary["end_reason_counts"]["LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE"], 1)
        self.assertEqual(summary["episodes"][0]["duration_minutes"], 45.0)

    def test_pre_breakout_watch_to_touch_is_counted_before_warning_end_event(self):
        events = [
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-14T08:29:59+00:00", "direction": "BEARISH", "price": 47078.5},
            {"event_type": "PRE_BREAKOUT_WATCH_ENDED", "time_utc": "2026-12-14T08:44:59+00:00", "direction": "BEARISH", "state": "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE"},
            {"event_type": "BREAKOUT_RADAR_STATE", "time_utc": "2026-12-14T08:44:59+00:00", "direction": "BEARISH", "state": "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE", "price": 46960.3},
        ]
        touches = APP.HistoricalReplayEngine._calculate_pre_breakout_touch_lead_times(events)
        self.assertEqual(len(touches), 1)
        self.assertEqual(touches[0]["direction"], "BEARISH")
        self.assertEqual(touches[0]["lead_hours"], 0.25)
        self.assertEqual(touches[0]["touch_price"], 46960.3)

    def test_pre_breakout_touch_consumes_warning_before_later_breakout_detection(self):
        events = [
            {"event_type": "PRE_BREAKOUT_WATCH", "time_utc": "2026-12-14T08:29:59+00:00", "direction": "BEARISH"},
            {"event_type": "PRE_BREAKOUT_WATCH_ENDED", "time_utc": "2026-12-14T08:44:59+00:00", "direction": "BEARISH", "state": "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE"},
            {"event_type": "BREAKOUT_RADAR_STATE", "time_utc": "2026-12-14T08:44:59+00:00", "direction": "BEARISH", "state": "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE"},
            {"event_type": "BREAKOUT_DETECTED", "time_utc": "2026-12-14T22:44:59+00:00", "direction": "BEARISH"},
        ]
        self.assertEqual(APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(events), [])

    def test_reversal_early_terminal_does_not_close_confirmed_lane(self):
        events = [
            {
                "event_type": "REVERSAL_SETUP", "setup_id": "SHORT-0001",
                "state": "SETUP_ACTIVE", "early_state": "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY",
                "confirmed_state": "CONFIRMED_ENTRY_WAIT_RETEST",
                "early_terminal": True, "confirmed_terminal": False,
            },
        ]
        summary = APP.HistoricalReplayEngine._summarize_reversal_setup_events(events)
        self.assertEqual(summary["instances"], 1)
        self.assertEqual(summary["active_instances"], 1)
        self.assertEqual(summary["terminal_outcomes"], {})
        self.assertEqual(summary["early_lane_terminal_outcomes"], {
            "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY": 1,
        })
        self.assertEqual(summary["confirmed_lane_terminal_outcomes"], {})

    def test_reversal_setup_identity_changes_when_reference_level_moves_materially(self):
        self.assertTrue(APP.HistoricalReplayEngine._reversal_setup_identity_changed(
            "BEARISH_RESISTANCE_REJECTION", 46519.9,
            "BEARISH_RESISTANCE_REJECTION", 46677.7,
        ))
        self.assertFalse(APP.HistoricalReplayEngine._reversal_setup_identity_changed(
            "BEARISH_RESISTANCE_REJECTION", 46519.9,
            "BEARISH_RESISTANCE_REJECTION", 46540.0,
        ))
        # A label transition at the same zone is a maturity update, not a new event.
        self.assertFalse(APP.HistoricalReplayEngine._reversal_setup_identity_changed(
            "BEARISH_RESISTANCE_REJECTION", 46519.9,
            "BEARISH_UTAD_CANDIDATE", 46519.9,
        ))
        self.assertFalse(APP.HistoricalReplayEngine._reversal_setup_identity_changed(
            "BULLISH_SPRING_CANDIDATE", 46519.9,
            "BULLISH_CHOCH_RETEST", 46519.9,
        ))

    def test_terminal_reversal_setup_does_not_emit_second_terminal_same_identity(self):
        self.assertTrue(APP.HistoricalReplayEngine._reversal_setup_terminal_event_already_recorded(
            "LONG-0001", True, False, "INVALIDATED",
        ))
        self.assertFalse(APP.HistoricalReplayEngine._reversal_setup_terminal_event_already_recorded(
            "LONG-0002", False, False, "INVALIDATED",
        ))
        self.assertFalse(APP.HistoricalReplayEngine._reversal_setup_terminal_event_already_recorded(
            "LONG-0003", True, True, "INVALIDATED",
        ))
        self.assertFalse(APP.HistoricalReplayEngine._reversal_setup_terminal_event_already_recorded(
            "LONG-0004", True, False, None,
        ))

    def test_terminal_reversal_setup_is_not_logged_again_when_identity_changes(self):
        row = {"time_utc": "2026-12-20T13:44:59+00:00", "price": 47161.2}
        event = APP.HistoricalReplayEngine._reversal_setup_retirement_event(
            "LONG", "LONG-0001", True, True,
            {
                "early_state": "EARLY_ENTRY_INVALIDATED",
                "confirmed_state": "CONFIRMED_ENTRY_INVALIDATED",
                "early_terminal": True,
                "confirmed_terminal": True,
            },
            "BULLISH_SUPPORT_REJECTION", 61920.6, row,
        )
        self.assertIsNone(event)

    def test_live_reversal_setup_identity_change_is_logged_as_superseded(self):
        row = {"time_utc": "2026-12-20T13:44:59+00:00", "price": 47161.2}
        event = APP.HistoricalReplayEngine._reversal_setup_retirement_event(
            "SHORT", "SHORT-0001", False, True,
            {
                "early_state": "EARLY_ENTRY_WAIT_RETEST",
                "confirmed_state": "WAIT_CONFIRMATION",
                "early_terminal": False,
                "confirmed_terminal": False,
            },
            "BEARISH_RESISTANCE_REJECTION", 46519.9, row,
        )
        self.assertIsNotNone(event)
        self.assertEqual(event["state"], "SUPERSEDED")
        self.assertEqual(event["terminal_outcome"], "SUPERSEDED")
        self.assertFalse(event["early_terminal"])
        self.assertFalse(event["confirmed_terminal"])

    def test_reversal_summary_preserves_original_terminal_reason(self):
        events = [
            {
                "event_type": "REVERSAL_SETUP", "setup_id": "LONG-0001",
                "state": "SETUP_CLOSED", "early_state": "EARLY_ENTRY_INVALIDATED",
                "confirmed_state": "CONFIRMED_ENTRY_INVALIDATED",
                "early_terminal": True, "confirmed_terminal": True,
                "terminal_outcome": "INVALIDATED",
            },
            {
                "event_type": "REVERSAL_SETUP", "setup_id": "LONG-0002",
                "state": "SETUP_ACTIVE", "early_state": "EARLY_ENTRY_WAIT_RETEST",
                "confirmed_state": "WAIT_CONFIRMATION",
                "early_terminal": False, "confirmed_terminal": False,
            },
        ]
        summary = APP.HistoricalReplayEngine._summarize_reversal_setup_events(events)
        self.assertEqual(summary["terminal_outcomes"], {"INVALIDATED": 1})
        self.assertEqual(summary["active_instances"], 1)

    def test_reversal_setup_summary_requires_both_lanes_to_finish(self):
        events = [
            {
                "event_type": "REVERSAL_SETUP", "setup_id": "SHORT-0001",
                "state": "SETUP_ACTIVE", "early_state": "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY",
                "confirmed_state": "CONFIRMED_ENTRY_WAIT_RETEST",
                "early_terminal": True, "confirmed_terminal": False,
            },
            {
                "event_type": "REVERSAL_SETUP", "setup_id": "SHORT-0001",
                "state": "SETUP_CLOSED", "early_state": "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY",
                "confirmed_state": "CONFIRMED_ENTRY_EXPIRED",
                "early_terminal": True, "confirmed_terminal": True,
                "terminal_outcome": "BOTH_LANES_TERMINAL",
            },
        ]
        summary = APP.HistoricalReplayEngine._summarize_reversal_setup_events(events)
        self.assertEqual(summary["active_instances"], 0)
        self.assertEqual(summary["terminal_outcomes"], {"BOTH_LANES_TERMINAL": 1})
        self.assertEqual(summary["confirmed_lane_terminal_outcomes"], {
            "CONFIRMED_ENTRY_EXPIRED": 1,
        })


    def test_reversal_early_context_alignment_is_side_aware_and_marks_unknown_data(self):
        short_origin = {
            "structure_15m": "BEARISH_LH_LL",
            "structure_1h": "BEARISH_LH_LL",
            "structure_4h": "BEARISH_LH_LL",
            "flow_spot_15m": "BEARISH",
            "flow_spot_1h": "BEARISH",
            "flow_futures_15m": "BEARISH",
            "flow_futures_1h": "BEARISH",
        }
        short_alignment = APP.HistoricalReplayEngine._reversal_early_context_alignment(
            short_origin, "SHORT",
        )
        self.assertEqual(short_alignment["intraday_structure_alignment_state"], "ALL_KNOWN_TFS_SUPPORT")
        self.assertEqual(short_alignment["flow_alignment_state"], "ALL_KNOWN_LANES_SUPPORT")
        self.assertEqual(short_alignment["intraday_structure_support_count"], 3)
        self.assertEqual(short_alignment["flow_alignment_support_count"], 4)

        long_alignment = APP.HistoricalReplayEngine._reversal_early_context_alignment(
            short_origin, "LONG",
        )
        self.assertEqual(long_alignment["intraday_structure_alignment_state"], "ALL_KNOWN_TFS_SUPPORT" if False else "OPPOSITION_MAJORITY")
        self.assertEqual(long_alignment["flow_alignment_state"], "OPPOSITION_MAJORITY")

        unknown_alignment = APP.HistoricalReplayEngine._reversal_early_context_alignment(
            {"structure_15m": "RANGE_OR_MIXED", "flow_spot_15m": "UNKNOWN"}, "LONG",
        )
        self.assertEqual(unknown_alignment["intraday_structure_alignment_state"], "INSUFFICIENT_DATA")
        self.assertEqual(unknown_alignment["flow_alignment_state"], "INSUFFICIENT_DATA")
        self.assertEqual(unknown_alignment["intraday_structure_known_count"], 0)
        self.assertEqual(unknown_alignment["flow_alignment_known_count"], 0)


    def test_reversal_early_candidate_context_uses_v2_lane_event_evidence_and_leaves_choch_unknown(self):
        origin = {
            "time_utc": "2026-12-21T12:00:00+00:00",
            "price": 100.0,
            "structure_15m": "BULLISH_HH_HL",
            "structure_1h": "BULLISH_HH_HL",
            "structure_4h": "RANGE_OR_MIXED",
            "structure_1d": "BEARISH_LH_LL",
            "daily_bias": "UNAVAILABLE",
            "decision_engine_v2_daily_bias": "BEARISH",
            "decision_engine_v2_reversal_long_state": "EARLY_TRIGGERED",
            "decision_engine_v2_reversal_long_signal": "BULLISH_SPRING_RECLAIM_FOLLOWTHROUGH",
            "decision_engine_v2_reversal_long_event_type": "BULLISH_SPRING_RECLAIM",
            "decision_engine_v2_reversal_long_sweep_detected": True,
            "decision_engine_v2_reversal_long_reclaim_confirmed": True,
            "decision_engine_v2_reversal_long_directional_rejection_confirmed": True,
            "decision_engine_v2_reversal_long_event_candle_closed": True,
            "decision_engine_v2_reversal_long_event_time_ms": 1797854400000,
            "decision_engine_v2_reversal_long_event_age_15m_bars": 1,
            "decision_engine_v2_reversal_long_event_reference": 99.5,
            "decision_engine_v2_reversal_long_sweep_extreme": 98.8,
            "decision_engine_v2_reversal_long_choch_confirmed": None,
            "decision_engine_v2_reversal_long_choch_evaluation_state": "NOT_EVALUATED_BY_REVERSAL_LANE",
            "decision_engine_v2_reversal_long_sweep_detection_scope": "LAST_14_CLOSED_15M_CANDLES",
        }
        context = APP.HistoricalReplayEngine._reversal_early_candidate_context(
            origin, {"side": "LONG", "event_level": 99.5}, "LONG",
        )
        self.assertEqual(context["v2_reversal_state"], "EARLY_TRIGGERED")
        self.assertEqual(context["v2_reversal_signal"], "BULLISH_SPRING_RECLAIM_FOLLOWTHROUGH")
        self.assertEqual(context["reversal_event_type"], "BULLISH_SPRING_RECLAIM")
        self.assertEqual(context["sweep_detected"], "TRUE")
        self.assertEqual(context["reclaim_confirmed"], "TRUE")
        self.assertEqual(context["directional_rejection_confirmed"], "TRUE")
        self.assertEqual(context["event_candle_closed"], "TRUE")
        self.assertEqual(context["liquidity_sweep_confirmed"], "TRUE")
        self.assertEqual(context["sweep_reclaim_evidence_state"], "CONFIRMED_SWEEP_RECLAIM_AND_REJECTION")
        self.assertEqual(context["choch_confirmed"], "UNKNOWN")
        self.assertEqual(context["choch_evaluation_state"], "NOT_EVALUATED_BY_REVERSAL_LANE")
        self.assertEqual(context["v2_daily_bias"], "BEARISH")
        self.assertEqual(context["reversal_event_time_ms"], 1797854400000)
        self.assertEqual(context["reversal_event_age_15m_bars"], 1)
        self.assertEqual(context["reversal_event_reference"], 99.5)
        self.assertEqual(context["sweep_extreme"], 98.8)

    def test_replay_reversal_candidate_context_covers_early_and_confirmed_only(self):
        candidate_dt = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        candidate_ms = int(candidate_dt.timestamp() * 1000)
        origin = {
            "time_utc": candidate_dt.isoformat(),
            "price": 100.0,
            "structure_15m": "BULLISH_HH_HL",
            "structure_1h": "BULLISH_HH_HL",
            "structure_4h": "RANGE_OR_MIXED",
            "structure_1d": "BEARISH_LH_LL",
            "decision_engine_v2_daily_bias": "BULLISH",
            "decision_engine_v2_reversal_long_state": "CONFIRMED_REVERSAL",
            "decision_engine_v2_reversal_long_signal": "BULLISH_SPRING_RECLAIM_FOLLOWTHROUGH",
            "decision_engine_v2_reversal_long_event_type": "BULLISH_SPRING_RECLAIM",
            "decision_engine_v2_reversal_long_sweep_detected": True,
            "decision_engine_v2_reversal_long_reclaim_confirmed": True,
            "decision_engine_v2_reversal_long_directional_rejection_confirmed": True,
            "decision_engine_v2_reversal_long_event_candle_closed": True,
            "decision_engine_v2_reversal_long_event_time_ms": candidate_ms - 900_000,
            "decision_engine_v2_reversal_long_event_age_15m_bars": 1,
            "decision_engine_v2_reversal_long_event_reference": 99.5,
            "decision_engine_v2_reversal_long_sweep_extreme": 98.8,
            "flow_spot_15m": "BULLISH",
            "flow_spot_1h": "BULLISH",
            "flow_futures_15m": "BULLISH",
            "flow_futures_1h": "BULLISH",
        }
        plan = {
            "side": "LONG",
            "event_level": 99.5,
            "risk_reward_1": 2.0,
            "target_quality_state": "VERIFIED_MARKET_TARGET",
        }
        for source in ("REVERSAL_EARLY", "REVERSAL_CONFIRMED"):
            with self.subTest(source=source):
                context = APP.HistoricalReplayEngine._build_replay_reversal_candidate_context(
                    source, origin, plan, "LONG", [],
                )
                self.assertIsInstance(context, dict)
                self.assertEqual(context["snapshot_time_utc"], candidate_dt.isoformat())
                self.assertEqual(context["side"], "LONG")
                self.assertEqual(context["sweep_detected"], "TRUE")
                self.assertEqual(context["flow_alignment_state"], "ALL_KNOWN_LANES_SUPPORT")
                self.assertEqual(context["reversal_event_time_ms"], candidate_ms - 900_000)
                self.assertEqual(context["risk_reward_1"], 2.0)
        self.assertIsNone(
            APP.HistoricalReplayEngine._build_replay_reversal_candidate_context(
                "TREND", origin, plan, "LONG", [],
            )
        )

    def test_v2_reversal_lane_exports_detected_closed_sweep_reclaim_without_claiming_choch(self):
        candles = []
        for index in range(30):
            candles.append({
                "open": 101.0, "high": 102.0, "low": 100.0, "close": 101.0,
                "close_time_ms": 1_800_000_000_000 + index * 900_000,
            })
        candles[27] = {
            "open": 101.3, "high": 101.5, "low": 99.0, "close": 101.4,
            "close_time_ms": 1_800_000_000_000 + 27 * 900_000,
        }
        structures = {
            "15m": {"atr": 2.0},
            "1h": {"state": "BULLISH_HH_HL"},
            "4h": {"state": "BULLISH_HH_HL"},
        }
        with patch.object(V2_CORE, "_pivots", return_value=([], [{"price": 100.0}])):
            with patch.object(V2_CORE, "_flow_score", return_value={
                "state": "MIXED", "supportive": False, "confirmed": False, "points": 0,
            }):
                result = V2_CORE._reversal_lane(
                    "LONG", candles, structures, {}, {}, 101.0, False, "BULLISH",
                )

        self.assertEqual(result["event_type"], "BULLISH_SPRING_RECLAIM")
        self.assertTrue(result["sweep_detected"])
        self.assertTrue(result["reclaim_confirmed"])
        self.assertTrue(result["directional_rejection_confirmed"])
        self.assertTrue(result["event_candle_closed"])
        self.assertEqual(result["event_time_ms"], candles[27]["close_time_ms"])
        self.assertEqual(result["event_age_15m_bars"], 2)
        self.assertIsNone(result["choch_confirmed"])
        self.assertEqual(result["choch_evaluation_state"], "INSUFFICIENT_PRE_EVENT_SWING_HISTORY")
        self.assertEqual(result["choch_timeframe"], "15m")
        self.assertEqual(result["sweep_detection_scope"], "LAST_14_CLOSED_15M_CANDLES")

    def test_reversal_choch_requires_opposite_structure_and_a_later_closed_15m_break(self):
        candles = [
            {
                "open": 101.0, "high": 102.0, "low": 100.0, "close": 101.0,
                "close_time_ms": 1_800_000_000_000 + index * 900_000,
            }
            for index in range(30)
        ]
        event_index = 25
        bearish_highs = [
            {"index": 10, "price": 112.0, "time": candles[10]["close_time_ms"]},
            {"index": 20, "price": 105.0, "time": candles[20]["close_time_ms"]},
        ]
        bearish_lows = [
            {"index": 12, "price": 100.0, "time": candles[12]["close_time_ms"]},
            {"index": 21, "price": 95.0, "time": candles[21]["close_time_ms"]},
        ]
        candles[26]["close"] = 106.0
        with patch.object(V2_CORE, "_pivots", return_value=(bearish_highs, bearish_lows)):
            long_result = V2_CORE._reversal_choch_evidence("LONG", candles, event_index, 2.0)
        self.assertIs(long_result["choch_confirmed"], True)
        self.assertEqual(long_result["choch_evaluation_state"], "CONFIRMED_CLOSED_15M_SWING_BREAK")
        self.assertEqual(long_result["choch_pre_event_structure"], "BEARISH_LH_LL")
        self.assertEqual(long_result["choch_level"], 105.0)
        self.assertEqual(long_result["choch_time_ms"], candles[26]["close_time_ms"])

        bullish_highs = [
            {"index": 10, "price": 100.0, "time": candles[10]["close_time_ms"]},
            {"index": 20, "price": 110.0, "time": candles[20]["close_time_ms"]},
        ]
        bullish_lows = [
            {"index": 12, "price": 90.0, "time": candles[12]["close_time_ms"]},
            {"index": 21, "price": 95.0, "time": candles[21]["close_time_ms"]},
        ]
        short_candles = [dict(item) for item in candles]
        short_candles[26]["close"] = 94.0
        with patch.object(V2_CORE, "_pivots", return_value=(bullish_highs, bullish_lows)):
            short_result = V2_CORE._reversal_choch_evidence("SHORT", short_candles, event_index, 2.0)
        self.assertIs(short_result["choch_confirmed"], True)
        self.assertEqual(short_result["choch_pre_event_structure"], "BULLISH_HH_HL")
        self.assertEqual(short_result["choch_level"], 95.0)

    def test_reversal_choch_stays_false_or_unknown_without_valid_closed_break(self):
        candles = [
            {
                "open": 101.0, "high": 102.0, "low": 100.0, "close": 101.0,
                "close_time_ms": 1_800_000_000_000 + index * 900_000,
            }
            for index in range(30)
        ]
        highs = [
            {"index": 10, "price": 112.0, "time": candles[10]["close_time_ms"]},
            {"index": 20, "price": 105.0, "time": candles[20]["close_time_ms"]},
        ]
        lows = [
            {"index": 12, "price": 100.0, "time": candles[12]["close_time_ms"]},
            {"index": 21, "price": 95.0, "time": candles[21]["close_time_ms"]},
        ]
        with patch.object(V2_CORE, "_pivots", return_value=(highs, lows)):
            not_broken = V2_CORE._reversal_choch_evidence("LONG", candles, 25, 2.0)
        self.assertIs(not_broken["choch_confirmed"], False)
        self.assertEqual(not_broken["choch_evaluation_state"], "WAITING_FOR_CLOSED_15M_SWING_BREAK")

        bullish_highs = [
            {"index": 10, "price": 100.0, "time": candles[10]["close_time_ms"]},
            {"index": 20, "price": 110.0, "time": candles[20]["close_time_ms"]},
        ]
        bullish_lows = [
            {"index": 12, "price": 90.0, "time": candles[12]["close_time_ms"]},
            {"index": 21, "price": 95.0, "time": candles[21]["close_time_ms"]},
        ]
        with patch.object(V2_CORE, "_pivots", return_value=(bullish_highs, bullish_lows)):
            wrong_structure = V2_CORE._reversal_choch_evidence("LONG", candles, 25, 2.0)
        self.assertIs(wrong_structure["choch_confirmed"], False)
        self.assertEqual(wrong_structure["choch_evaluation_state"], "PRE_EVENT_STRUCTURE_NOT_OPPOSITE")

        with patch.object(V2_CORE, "_pivots", return_value=([], [])):
            insufficient = V2_CORE._reversal_choch_evidence("LONG", candles, 25, 2.0)
        self.assertIsNone(insufficient["choch_confirmed"])
        self.assertEqual(insufficient["choch_evaluation_state"], "INSUFFICIENT_PRE_EVENT_SWING_HISTORY")

    def test_reversal_candidate_context_validates_choch_event_time_order_and_bar_lags(self):
        event_ms = 1_800_000_000_000
        swing_ms = event_ms - 900_000
        choch_ms = event_ms + 900_000
        snapshot_ms = event_ms + 1_800_000

        def iso(ms):
            return datetime.fromtimestamp(ms / 1000.0, timezone.utc).isoformat()

        origin = {
            "time_utc": iso(snapshot_ms),
            "price": 100.0,
            "decision_engine_v2_reversal_short_event_time_ms": event_ms,
            "decision_engine_v2_reversal_short_choch_confirmed": True,
            "decision_engine_v2_reversal_short_choch_evaluation_state": "CONFIRMED_CLOSED_15M_SWING_BREAK",
            "decision_engine_v2_reversal_short_choch_timeframe": "15m",
            "decision_engine_v2_reversal_short_choch_time_ms": choch_ms,
            "decision_engine_v2_reversal_short_choch_level": 95.0,
            "decision_engine_v2_reversal_short_choch_reference_swing_time_ms": swing_ms,
            "decision_engine_v2_reversal_short_choch_pre_event_structure": "BULLISH_HH_HL",
        }
        context = APP.HistoricalReplayEngine._reversal_early_candidate_context(
            origin, {"side": "SHORT"}, "SHORT",
        )
        self.assertEqual(context["choch_event_order_state"], "VALID_SWING_EVENT_CHOCH_CANDIDATE_ORDER")
        self.assertEqual(context["choch_reference_lead_15m_bars"], 1)
        self.assertEqual(context["choch_confirmation_lag_15m_bars"], 1)
        self.assertEqual(context["choch_candidate_age_15m_bars"], 1)

        invalid_origin = dict(origin)
        invalid_origin["decision_engine_v2_reversal_short_choch_time_ms"] = snapshot_ms + 900_000
        invalid = APP.HistoricalReplayEngine._reversal_early_candidate_context(
            invalid_origin, {"side": "SHORT"}, "SHORT",
        )
        self.assertEqual(invalid["choch_event_order_state"], "CHOCH_AFTER_CANDIDATE_SNAPSHOT")
        self.assertIsNone(invalid["choch_confirmation_lag_15m_bars"])
        self.assertIsNone(invalid["choch_candidate_age_15m_bars"])

    def test_reversal_early_summary_reports_choch_timing_by_side_and_outcome(self):
        cases = [
            {
                "source": "REVERSAL_EARLY",
                "side": "SHORT",
                "outcome": "STOP_BEFORE_TP1",
                "candidate_context": {
                    "side": "SHORT", "choch_confirmed": "TRUE",
                    "choch_evaluation_state": "CONFIRMED_CLOSED_15M_SWING_BREAK",
                    "choch_event_order_state": "VALID_SWING_EVENT_CHOCH_CANDIDATE_ORDER",
                    "structure_15m": "BEARISH_LH_LL",
                    "choch_reference_lead_15m_bars": 1,
                    "choch_confirmation_lag_15m_bars": 1,
                    "choch_candidate_age_15m_bars": 0,
                },
            },
            {
                "source": "REVERSAL_EARLY",
                "side": "LONG",
                "outcome": "STOP_BEFORE_TP1",
                "candidate_context": {
                    "side": "LONG", "choch_confirmed": "TRUE",
                    "choch_evaluation_state": "CONFIRMED_CLOSED_15M_SWING_BREAK",
                    "choch_event_order_state": "CHOCH_AFTER_CANDIDATE_SNAPSHOT",
                    "structure_15m": "BULLISH_HH_HL",
                },
            },
            {
                "source": "REVERSAL_EARLY",
                "side": "SHORT",
                "outcome": "TP2_REACHED_AFTER_TP1",
                "candidate_context": {
                    "side": "SHORT", "choch_confirmed": "FALSE",
                    "choch_evaluation_state": "WAITING_FOR_CLOSED_15M_SWING_BREAK",
                    "choch_event_order_state": "NOT_CONFIRMED",
                    "structure_15m": "BEARISH_LH_LL",
                },
            },
        ]
        diagnostic = APP.HistoricalReplayEngine._summarize_reversal_early_execution_quality(cases)
        timing = diagnostic["choch_timing_audit"]
        self.assertEqual(timing["candidate_context_count"], 3)
        self.assertEqual(timing["choch_state_counts"], {"TRUE": 2, "FALSE": 1, "UNKNOWN": 0})
        self.assertEqual(timing["confirmed_count"], 2)
        self.assertEqual(timing["confirmed_time_order_valid_count"], 1)
        self.assertEqual(timing["confirmed_time_order_invalid_or_incomplete_count"], 1)
        self.assertEqual(timing["sweep_to_choch_15m_bars"]["median"], 1.0)
        self.assertEqual(timing["choch_to_candidate_15m_bars"]["count"], 1)
        self.assertEqual(timing["by_side"]["SHORT"]["confirmed_timing_valid_count"], 1)
        segment = diagnostic["by_segment"]["side_x_choch_timing"]
        self.assertEqual(
            segment["SHORT|FALSE|WAITING_FOR_CLOSED_15M_SWING_BREAK|NOT_CONFIRMED"]["tp1_reached"],
            1,
        )
        # Side-specific feature cohorts must not mix LONG and SHORT outcomes.
        short_structure = diagnostic["by_side"]["SHORT"]["by_feature"]["structure_15m"]["BEARISH_LH_LL"]
        self.assertEqual(short_structure["stop_before_tp1"], 1)
        self.assertEqual(short_structure["tp1_reached"], 1)
        self.assertEqual(short_structure["stop_rate_pct"], 50.0)
        self.assertEqual(short_structure["stop_rate_wilson_95_ci_lower_pct"], 9.45)
        self.assertEqual(short_structure["stop_rate_wilson_95_ci_upper_pct"], 90.55)
        self.assertEqual(short_structure["sample_size_tier"], "VERY_SMALL")
        self.assertEqual(short_structure["small_sample_flag"], True)
        long_structure = diagnostic["by_side"]["LONG"]["by_feature"]["structure_15m"]["BULLISH_HH_HL"]
        self.assertEqual(long_structure["stop_before_tp1"], 1)
        self.assertEqual(long_structure["tp1_reached"], 0)
        self.assertEqual(long_structure["stop_rate_pct"], 100.0)
        self.assertEqual(long_structure["small_sample_flag"], True)

    def test_reversal_early_quality_counts_tp1_when_tp2_is_unresolved(self):
        cases = [
            {
                "source": "REVERSAL_EARLY",
                "side": "LONG",
                "outcome": "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END",
                "candidate_context": {"side": "LONG"},
            },
            {
                "source": "REVERSAL_EARLY",
                "side": "SHORT",
                "outcome": "TP1_REACHED_TP2_UNRESOLVED_DATA_GAP",
                "candidate_context": {"side": "SHORT"},
            },
        ]
        diagnostic = APP.HistoricalReplayEngine._summarize_reversal_early_execution_quality(cases)
        counts = diagnostic["cohort_counts"]
        self.assertEqual(counts["reversal_early_total"], 2)
        self.assertEqual(counts["stop_before_tp1"], 0)
        self.assertEqual(counts["tp1_reached"], 2)
        self.assertEqual(counts["unresolved_or_ambiguous_excluded"], 0)
        self.assertEqual(counts["resolved_directional_denominator"], 2)

    def test_reversal_early_quality_adds_wilson_intervals_and_sample_size_tiers(self):
        cases = []
        expected_tiers = (
            (1, "VERY_SMALL"),
            (5, "SMALL"),
            (20, "MODERATE"),
            (50, "LARGE"),
        )
        for sample_size, tier in expected_tiers:
            for _ in range(sample_size):
                cases.append({
                    "source": "REVERSAL_EARLY",
                    "side": "LONG",
                    "outcome": "STOP_BEFORE_TP1",
                    "candidate_context": {
                        "side": "LONG",
                        "legacy_signal": tier,
                    },
                })
        cases.append({
            "source": "REVERSAL_EARLY",
            "side": "LONG",
            "outcome": "ENTRY_ZONE_TOUCHED_ESTIMATED_OPEN_AT_REPLAY_END",
            "candidate_context": {
                "side": "LONG",
                "intraday_structure_alignment_state": "NO_RESOLVED",
                "flow_alignment_state": "NO_RESOLVED",
            },
        })

        diagnostic = APP.HistoricalReplayEngine._summarize_reversal_early_execution_quality(cases)
        lower_bounds = []
        for sample_size, tier in expected_tiers:
            group = diagnostic["by_feature"]["legacy_signal"][tier]
            self.assertEqual(group["resolved_count"], sample_size)
            self.assertEqual(group["sample_size_tier"], tier)
            self.assertEqual(group["stop_rate_pct"], 100.0)
            self.assertEqual(group["stop_rate_wilson_95_ci_upper_pct"], 100.0)
            self.assertIsNotNone(group["stop_rate_wilson_95_ci_lower_pct"])
            lower_bounds.append(group["stop_rate_wilson_95_ci_lower_pct"])

        self.assertEqual(lower_bounds, sorted(lower_bounds))
        self.assertEqual(lower_bounds[0], 20.65)
        no_resolved = diagnostic["by_segment"]["intraday_structure_x_flow_alignment"][
            "NO_RESOLVED|NO_RESOLVED"
        ]
        self.assertEqual(no_resolved["resolved_count"], 0)
        self.assertIsNone(no_resolved["stop_rate_wilson_95_ci_lower_pct"])
        self.assertIsNone(no_resolved["stop_rate_wilson_95_ci_upper_pct"])
        self.assertEqual(no_resolved["sample_size_tier"], "NO_RESOLVED_OUTCOMES")
        self.assertEqual(no_resolved["small_sample_flag"], True)
        self.assertIn("statistical_reliability", diagnostic)
        self.assertIn("temporal dependence", diagnostic["statistical_reliability"]["interpretation"])

    def test_reversal_early_weekly_mtf_flow_breakdown_uses_candidate_utc_iso_week(self):
        def make_case(side, outcome, when, structure, flow):
            return {
                "source": "REVERSAL_EARLY",
                "side": side,
                "outcome": outcome,
                "candidate_context": {
                    "side": side,
                    "snapshot_time_utc": when,
                    "intraday_structure_alignment_state": structure,
                    "flow_alignment_state": flow,
                },
            }

        cases = [
            make_case(
                "LONG", "STOP_BEFORE_TP1", "2026-12-31T23:30:00-02:00",
                "OPPOSITION_MAJORITY", "MIXED",
            ),
            make_case(
                "LONG", "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
                "2027-01-01T00:15:00+00:00", "OPPOSITION_MAJORITY", "MIXED",
            ),
            make_case(
                "SHORT", "STOP_BEFORE_TP1", "2027-01-04T00:15:00+00:00",
                "SUPPORT_MAJORITY", "OPPOSITION_MAJORITY",
            ),
            make_case(
                "SHORT", "ENTRY_ZONE_TOUCHED_ESTIMATED_OPEN_AT_REPLAY_END", "invalid-time",
                "MIXED", "SUPPORT_MAJORITY",
            ),
        ]
        diagnostic = APP.HistoricalReplayEngine._summarize_reversal_early_execution_quality(cases)
        weekly = diagnostic["by_utc_week"]

        # 2026-12-31 at -02:00 is 2027-01-01 UTC, ISO week 2026-W53.
        self.assertIn("2026-W53", weekly)
        long_week = weekly["2026-W53"]["LONG"]
        self.assertEqual(long_week["candidate_count"], 2)
        self.assertEqual(long_week["stop_before_tp1"], 1)
        self.assertEqual(long_week["tp1_reached"], 1)
        self.assertEqual(long_week["resolved_count"], 2)
        self.assertEqual(long_week["stop_rate_pct"], 50.0)
        self.assertEqual(long_week["sample_size_tier"], "VERY_SMALL")
        combined = long_week["by_mtf_flow_alignment"][
            "OPPOSITION_MAJORITY|MIXED"
        ]
        self.assertEqual(combined["candidate_count"], 2)
        self.assertEqual(combined["stop_rate_pct"], 50.0)

        self.assertIn("2027-W01", weekly)
        short_week = weekly["2027-W01"]["SHORT"]
        self.assertEqual(short_week["stop_before_tp1"], 1)
        self.assertEqual(short_week["resolved_count"], 1)
        self.assertEqual(short_week["sample_size_tier"], "VERY_SMALL")

        unknown_time = weekly["UNKNOWN_TIME"]["SHORT"]
        self.assertEqual(unknown_time["candidate_count"], 1)
        self.assertEqual(unknown_time["unresolved_or_ambiguous_excluded"], 1)
        self.assertEqual(unknown_time["resolved_count"], 0)
        self.assertEqual(unknown_time["sample_size_tier"], "NO_RESOLVED_OUTCOMES")
        self.assertEqual(
            diagnostic["temporal_stability_policy"]["bucket"],
            "UTC ISO calendar week derived from frozen candidate_context.snapshot_time_utc.",
        )

    def test_reversal_early_mtf_flow_multiweek_stability_pools_without_counting_unknown_time_as_week(self):
        def make_case(outcome, when):
            return {
                "source": "REVERSAL_EARLY",
                "side": "LONG",
                "outcome": outcome,
                "candidate_context": {
                    "side": "LONG",
                    "snapshot_time_utc": when,
                    "intraday_structure_alignment_state": "OPPOSITION_MAJORITY",
                    "flow_alignment_state": "MIXED",
                },
            }

        cases = [
            make_case("STOP_BEFORE_TP1", "2027-01-04T00:15:00+00:00"),
            make_case(
                "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
                "2027-01-11T00:15:00+00:00",
            ),
            make_case("STOP_BEFORE_TP1", "2027-01-18T00:15:00+00:00"),
            make_case("ENTRY_ZONE_TOUCHED_ESTIMATED_OPEN_AT_REPLAY_END", "2027-01-18T01:15:00+00:00"),
            make_case("ENTRY_ZONE_TOUCHED_ESTIMATED_OPEN_AT_REPLAY_END", "invalid-time"),
        ]

        diagnostic = APP.HistoricalReplayEngine._summarize_reversal_early_execution_quality(cases)
        group = diagnostic["by_mtf_flow_stability"]["LONG"][
            "OPPOSITION_MAJORITY|MIXED"
        ]

        self.assertEqual(group["candidate_count"], 5)
        self.assertEqual(group["stop_before_tp1"], 2)
        self.assertEqual(group["tp1_reached"], 1)
        self.assertEqual(group["unresolved_or_ambiguous_excluded"], 2)
        self.assertEqual(group["resolved_count"], 3)
        self.assertEqual(group["stop_rate_pct"], 66.67)
        self.assertEqual(group["unknown_time_candidate_count"], 1)
        self.assertEqual(
            group["weeks_present"], ["2027-W01", "2027-W02", "2027-W03"]
        )
        self.assertEqual(group["weeks_with_resolved_outcomes_count"], 3)
        self.assertEqual(group["weeks_stop_majority"], ["2027-W01", "2027-W03"])
        self.assertEqual(group["weeks_tp1_majority"], ["2027-W02"])
        self.assertEqual(group["weeks_tied_count"], 0)
        self.assertEqual(group["weeks_without_resolved_outcomes"], [])
        self.assertEqual(
            group["weeks_stop_majority_pct_of_resolved_weeks"], 66.67
        )
        self.assertIn("multiweek_stability_policy", diagnostic)
        self.assertIn(
            "does not alter Entry eligibility",
            diagnostic["multiweek_stability_policy"]["interpretation"],
        )

    def test_reversal_early_mtf_flow_multiweek_reports_equal_week_rates_and_concentration(self):
        def make_case(outcome, when):
            return {
                "source": "REVERSAL_EARLY",
                "side": "LONG",
                "outcome": outcome,
                "candidate_context": {
                    "side": "LONG",
                    "snapshot_time_utc": when,
                    "intraday_structure_alignment_state": "OPPOSITION_MAJORITY",
                    "flow_alignment_state": "MIXED",
                },
            }

        cases = [
            make_case("STOP_BEFORE_TP1", "2027-01-04T00:15:00+00:00"),
            make_case("STOP_BEFORE_TP1", "2027-01-11T00:15:00+00:00"),
        ]
        cases.extend(
            make_case("TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON", "2027-01-11T01:00:00+00:00")
            for _ in range(9)
        )
        cases.extend([
            make_case("STOP_BEFORE_TP1", "2027-01-18T00:15:00+00:00"),
            make_case("STOP_BEFORE_TP1", "2027-01-18T01:00:00+00:00"),
        ])

        diagnostic = APP.HistoricalReplayEngine._summarize_reversal_early_execution_quality(cases)
        group = diagnostic["by_mtf_flow_stability"]["LONG"][
            "OPPOSITION_MAJORITY|MIXED"
        ]

        self.assertEqual(group["resolved_count"], 13)
        self.assertEqual(group["stop_before_tp1"], 4)
        self.assertEqual(group["tp1_reached"], 9)
        self.assertEqual(group["stop_rate_pct"], 30.77)
        self.assertEqual(group["weekly_stop_rate_mean_pct_equal_week_weight"], 70.0)
        self.assertEqual(group["weekly_stop_rate_median_pct"], 100.0)
        self.assertEqual(group["weekly_stop_rate_min_pct"], 10.0)
        self.assertEqual(group["weekly_stop_rate_max_pct"], 100.0)
        self.assertEqual(group["pooled_stop_rate_minus_equal_week_mean_pp"], -39.23)
        self.assertEqual(group["largest_week_candidate_share_pct"], 76.92)
        self.assertEqual(group["largest_week_resolved_outcome_share_pct"], 76.92)

        observations = group["weekly_observations"]
        self.assertEqual([item["week"] for item in observations], [
            "2027-W01", "2027-W02", "2027-W03"
        ])
        self.assertEqual([item["resolved_count"] for item in observations], [1, 10, 2])
        self.assertEqual([item["direction"] for item in observations], [
            "STOP_MAJORITY", "TP1_MAJORITY", "STOP_MAJORITY"
        ])
        self.assertEqual([item["stop_rate_pct"] for item in observations], [
            100.0, 10.0, 100.0
        ])

    def test_reversal_early_cohort_integrity_audit_reconciles_weekly_and_unknown_time_counts(self):
        def make_case(outcome, when):
            return {
                "source": "REVERSAL_EARLY",
                "side": "LONG",
                "outcome": outcome,
                "candidate_context": {
                    "side": "LONG",
                    "snapshot_time_utc": when,
                    "intraday_structure_alignment_state": "OPPOSITION_MAJORITY",
                    "flow_alignment_state": "MIXED",
                },
            }

        cases = [
            make_case("STOP_BEFORE_TP1", "2027-01-04T00:15:00+00:00"),
            make_case("TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON", "2027-01-04T01:00:00+00:00"),
            make_case("ENTRY_ZONE_TOUCHED_ESTIMATED_OPEN_AT_REPLAY_END", "2027-01-11T00:15:00+00:00"),
            make_case("STOP_BEFORE_TP1", "invalid-time"),
            make_case("ENTRY_ZONE_TOUCHED_ESTIMATED_OPEN_AT_REPLAY_END", "invalid-time"),
        ]

        diagnostic = APP.HistoricalReplayEngine._summarize_reversal_early_execution_quality(cases)
        audit = diagnostic["cohort_integrity_audit"]

        self.assertEqual(audit["status"], "PASS")
        self.assertGreater(audit["check_count"], 0)
        self.assertEqual(audit["failed_check_count"], 0)
        self.assertEqual(audit["groups_checked"], 1)
        self.assertEqual(audit["cohort_totals"], {
            "candidate_count": 5,
            "stop_before_tp1": 2,
            "tp1_reached": 1,
            "unresolved_or_ambiguous_excluded": 2,
            "resolved_count": 3,
        })
        self.assertEqual(audit["known_time_weekly_totals"], {
            "candidate_count": 3,
            "stop_before_tp1": 1,
            "tp1_reached": 1,
            "unresolved_or_ambiguous_excluded": 1,
            "resolved_count": 2,
        })
        self.assertEqual(audit["unknown_time_totals"], {
            "candidate_count": 2,
            "stop_before_tp1": 1,
            "tp1_reached": 0,
            "unresolved_or_ambiguous_excluded": 1,
            "resolved_count": 1,
        })
        self.assertEqual(audit["pooled_totals"], audit["cohort_totals"])
        self.assertIn("not signal quality", audit["policy"])

    def test_reversal_early_candidate_context_freezes_multitimeframe_and_sweep_evidence(self):
        origin = {
            "time_utc": "2026-12-20T12:00:00+00:00",
            "price": 100.0,
            "structure_15m": "BULLISH_HH_HL",
            "structure_1h": "BEARISH_LH_LL",
            "structure_4h": "BEARISH_LH_LL",
            "structure_1d": "BULLISH_HH_HL",
            "daily_bias": "BEARISH",
            "flow_spot_15m": "BULLISH",
        }
        plan = {
            "side": "LONG",
            "event_level": 99.5,
            "reversal_event_type": "BULLISH_SPRING_RECLAIM",
            "event_candle_closed": True,
            "zone_reaction_confirmed": True,
            "liquidity_sweep_confirmed": True,
            "choch_confirmed": True,
            "flow_supportive": True,
        }

        context = APP.HistoricalReplayEngine._reversal_early_candidate_context(
            origin, plan, "LONG",
        )
        self.assertEqual(context["structure_15m"], "BULLISH_HH_HL")
        self.assertEqual(context["structure_1h"], "BEARISH_LH_LL")
        self.assertEqual(context["structure_4h"], "BEARISH_LH_LL")
        self.assertEqual(context["structure_1d"], "BULLISH_HH_HL")
        self.assertEqual(context["daily_bias"], "BEARISH")
        self.assertEqual(context["reversal_event_type"], "BULLISH_SPRING_RECLAIM")
        self.assertEqual(context["liquidity_sweep_confirmed"], "TRUE")
        # A legacy plan flag is not sufficient proof of CHoCH; only the V2 lane's
        # closed-candle detector may populate this field.
        self.assertEqual(context["choch_confirmed"], "UNKNOWN")
        self.assertEqual(context["choch_evaluation_state"], "NOT_EVALUATED_NO_V2_LANE_EVIDENCE")
        self.assertEqual(context["sweep_reclaim_evidence_state"], "CONFIRMED_SWEEP_RECLAIM_AND_REJECTION")

        incomplete = APP.HistoricalReplayEngine._reversal_early_candidate_context(
            origin, {"side": "LONG"}, "LONG",
        )
        self.assertEqual(incomplete["reversal_event_type"], "UNKNOWN")
        self.assertEqual(incomplete["liquidity_sweep_confirmed"], "UNKNOWN")
        self.assertEqual(incomplete["sweep_reclaim_evidence_state"], "EVIDENCE_FIELDS_INCOMPLETE")

    def test_reversal_early_mtf_and_sweep_segments_remain_side_separated(self):
        def make_case(side, outcome, structure_15m, structure_1h, structure_4h,
                      structure_1d, daily_bias, sweep, choch, event_type):
            return {
                "source": "REVERSAL_EARLY",
                "side": side,
                "outcome": outcome,
                "candidate_context": {
                    "side": side,
                    "structure_15m": structure_15m,
                    "structure_1h": structure_1h,
                    "structure_4h": structure_4h,
                    "structure_1d": structure_1d,
                    "daily_bias": daily_bias,
                    "v2_daily_bias": ("BEARISH" if side == "LONG" else "BULLISH"),
                    "liquidity_sweep_confirmed": sweep,
                    "choch_confirmed": choch,
                    "reversal_event_type": event_type,
                },
            }

        cases = [
            make_case("LONG", "STOP_BEFORE_TP1", "BULLISH_HH_HL", "BEARISH_LH_LL",
                      "BEARISH_LH_LL", "BEARISH_LH_LL", "BEARISH", "TRUE", "TRUE",
                      "BULLISH_SPRING_RECLAIM"),
            make_case("LONG", "TP2_REACHED_AFTER_TP1", "BULLISH_HH_HL", "BEARISH_LH_LL",
                      "BEARISH_LH_LL", "BEARISH_LH_LL", "BEARISH", "TRUE", "TRUE",
                      "BULLISH_SPRING_RECLAIM"),
            make_case("SHORT", "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
                      "BEARISH_LH_LL", "BEARISH_LH_LL", "BULLISH_HH_HL",
                      "BULLISH_HH_HL", "BULLISH", "TRUE", "FALSE",
                      "BEARISH_UTAD_RECLAIM"),
        ]
        diagnostic = APP.HistoricalReplayEngine._summarize_reversal_early_execution_quality(cases)
        long_segments = diagnostic["by_side"]["LONG"]["by_segment"]
        short_segments = diagnostic["by_side"]["SHORT"]["by_segment"]

        long_mtf = long_segments["structure_15m_x_1h"]["BULLISH_HH_HL|BEARISH_LH_LL"]
        self.assertEqual(long_mtf["resolved_count"], 2)
        self.assertEqual(long_mtf["stop_rate_pct"], 50.0)
        short_mtf = short_segments["structure_15m_x_1h"]["BEARISH_LH_LL|BEARISH_LH_LL"]
        self.assertEqual(short_mtf["resolved_count"], 1)
        self.assertEqual(short_mtf["stop_rate_pct"], 0.0)

        long_daily = long_segments["v2_daily_bias_x_4h_structure"]["BEARISH|BEARISH_LH_LL"]
        self.assertEqual(long_daily["resolved_count"], 2)
        short_daily = short_segments["v2_daily_bias_x_4h_structure"]["BULLISH|BULLISH_HH_HL"]
        self.assertEqual(short_daily["resolved_count"], 1)

        long_sweep = long_segments["sweep_reclaim_x_choch"]["TRUE|TRUE"]
        self.assertEqual(long_sweep["stop_before_tp1"], 1)
        self.assertEqual(long_sweep["tp1_reached"], 1)
        short_sweep = short_segments["sweep_reclaim_x_choch"]["TRUE|FALSE"]
        self.assertEqual(short_sweep["tp1_reached"], 1)
        self.assertEqual(short_sweep["stop_before_tp1"], 0)
        self.assertNotIn("TRUE|FALSE", long_segments["sweep_reclaim_x_choch"])
        self.assertNotIn("TRUE|TRUE", short_segments["sweep_reclaim_x_choch"])

    def test_reversal_early_segments_are_split_independently_by_long_and_short(self):
        def case(side, outcome, structure, flow):
            return {
                "source": "REVERSAL_EARLY",
                "side": side,
                "outcome": outcome,
                "candidate_context": {
                    "side": side,
                    "legacy_early_structural_state": "EARLY_ENTRY_READY",
                    "intraday_structure_alignment_state": structure,
                    "flow_alignment_state": flow,
                },
            }

        cases = [
            case("LONG", "STOP_BEFORE_TP1", "OPPOSITION_MAJORITY", "SUPPORT_MAJORITY"),
            case("LONG", "TP2_REACHED_AFTER_TP1", "OPPOSITION_MAJORITY", "SUPPORT_MAJORITY"),
            case("LONG", "ENTRY_ZONE_TOUCHED_ESTIMATED_OPEN_AT_REPLAY_END", "OPPOSITION_MAJORITY", "SUPPORT_MAJORITY"),
            case("SHORT", "STOP_BEFORE_TP1", "MIXED", "OPPOSITION_MAJORITY"),
            case("SHORT", "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON", "MIXED", "OPPOSITION_MAJORITY"),
        ]

        diagnostic = APP.HistoricalReplayEngine._summarize_reversal_early_execution_quality(cases)
        long_side = diagnostic["by_side"]["LONG"]
        short_side = diagnostic["by_side"]["SHORT"]

        self.assertEqual(long_side["cohort_counts"], {
            "reversal_early_total": 3,
            "stop_before_tp1": 1,
            "tp1_reached": 1,
            "unresolved_or_ambiguous_excluded": 1,
            "resolved_directional_denominator": 2,
        })
        self.assertEqual(short_side["cohort_counts"], {
            "reversal_early_total": 2,
            "stop_before_tp1": 1,
            "tp1_reached": 1,
            "unresolved_or_ambiguous_excluded": 0,
            "resolved_directional_denominator": 2,
        })

        long_group = long_side["by_segment"]["intraday_structure_x_flow_alignment"][
            "OPPOSITION_MAJORITY|SUPPORT_MAJORITY"
        ]
        self.assertEqual(long_group["stop_before_tp1"], 1)
        self.assertEqual(long_group["tp1_reached"], 1)
        self.assertEqual(long_group["unresolved_or_ambiguous_excluded"], 1)
        self.assertEqual(long_group["stop_rate_pct"], 50.0)

        short_group = short_side["by_segment"]["intraday_structure_x_flow_alignment"][
            "MIXED|OPPOSITION_MAJORITY"
        ]
        self.assertEqual(short_group["stop_before_tp1"], 1)
        self.assertEqual(short_group["tp1_reached"], 1)
        self.assertEqual(short_group["unresolved_or_ambiguous_excluded"], 0)
        self.assertEqual(short_group["stop_rate_pct"], 50.0)

        self.assertNotIn(
            "MIXED|OPPOSITION_MAJORITY",
            long_side["by_segment"]["intraday_structure_x_flow_alignment"],
        )
        self.assertNotIn(
            "OPPOSITION_MAJORITY|SUPPORT_MAJORITY",
            short_side["by_segment"]["intraday_structure_x_flow_alignment"],
        )
        self.assertEqual(
            diagnostic["by_segment"]["intraday_structure_x_flow_alignment"][
                "OPPOSITION_MAJORITY|SUPPORT_MAJORITY"
            ]["resolved_count"],
            2,
        )


class HistoricalReplayLocalRetentionTests(unittest.TestCase):
    def test_save_report_overwrites_one_latest_pair_and_removes_legacy_replay_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "replay_20261201_20261210_20261220_120000Z.json").write_text(
                '{"old": true}', encoding="utf-8"
            )
            (root / "replay_20261201_20261210_20261220_120000Z.csv").write_text(
                "old\\n", encoding="utf-8"
            )
            (root / "replay_20261211_20261220_20261221_080000Z.json").write_text(
                '{"older": true}', encoding="utf-8"
            )
            (root / "keep_this_note.txt").write_text("unrelated", encoding="utf-8")

            first_result = {
                "metadata": {"symbol": "BTCUSDT", "selected_start_utc": "2026-12-01T00:00:00Z"},
                "summary": {"revision": 1},
                "events": [{"event_type": "BREAKOUT"}],
                "timeline": [{"time_utc": "2026-12-20T12:00:00Z", "event_type": "BREAKOUT"}],
            }
            first_files = APP.HistoricalReplayEngine.save_report(first_result, root)
            self.assertEqual(Path(first_files["json_path"]).name, "BTCUSDT_LATEST_REPLAY.json")
            self.assertEqual(Path(first_files["csv_path"]).name, "BTCUSDT_LATEST_REPLAY.csv")
            self.assertEqual(
                {path.name for path in root.iterdir() if path.is_file()},
                {
                    "BTCUSDT_LATEST_REPLAY.json",
                    "BTCUSDT_LATEST_REPLAY.csv",
                    "keep_this_note.txt",
                },
            )

            second_result = {
                **first_result,
                "summary": {"revision": 2},
                "events": [{"event_type": "REVERSAL"}],
                "timeline": [{"time_utc": "2026-12-21T08:00:00Z", "event_type": "REVERSAL"}],
            }
            second_files = APP.HistoricalReplayEngine.save_report(second_result, root)
            self.assertEqual(first_files, second_files)
            payload = __import__("json").loads(
                Path(second_files["json_path"]).read_text(encoding="utf-8")
            )
            self.assertEqual(payload["summary"]["revision"], 2)
            self.assertEqual(payload["events"][0]["event_type"], "REVERSAL")
            self.assertIn("REVERSAL", Path(second_files["csv_path"]).read_text(encoding="utf-8-sig"))
            self.assertFalse(list(root.glob("replay_*.json")))
            self.assertFalse(list(root.glob("replay_*.csv")))
            self.assertEqual((root / "keep_this_note.txt").read_text(encoding="utf-8"), "unrelated")


    def test_save_report_persists_event_study_chronological_and_factor_audits_in_json(self):
        entry_signal_event_study = {
            "version": "ENTRY_SIGNAL_EVENT_STUDY_1.0",
            "status": "READY",
            "unique_setup_count": 2,
            "estimated_entry_touch_case_count": 2,
            "lookahead_safe_candidate_snapshot_count": 2,
            "missing_or_rejected_candidate_snapshot_count": 0,
            "chronological_validation": {
                "version": "ENTRY_CHRONOLOGICAL_VALIDATION_1.4",
                "status": "READY",
                "discovery_case_count": 1,
                "holdout_case_count": 1,
                "factor_validation_version": "ENTRY_CHRONOLOGICAL_FACTOR_VALIDATION_1.2",
                "factor_replication_audit": {
                    "version": "ENTRY_FACTOR_REPLICATION_AUDIT_1.1",
                    "status": "READY",
                    "matched_bucket_count": 4,
                    "discovery_only_bucket_count": 2,
                    "holdout_only_bucket_count": 1,
                    "underpowered_matched_bucket_count": 3,
                },
            },
        }
        entry_quality_audit = {
            "version": "ENTRY_QUALITY_COHORT_AUDIT_1.0",
            "status": "READY",
        }
        post_stop_recovery_audit = {
            "version": "POST_STOP_RECOVERY_AUDIT_1.0",
            "status": "READY",
        }
        result = {
            "metadata": {"symbol": "BTCUSDT"},
            "summary": {"revision": 1},
            "events": [],
            "timeline": [{"time_utc": "2026-12-20T10:00:00Z", "price": 90000}],
            "chart_data": {
                "entry_signal_event_study": entry_signal_event_study,
                "entry_quality_audit": entry_quality_audit,
                "post_stop_recovery_audit": post_stop_recovery_audit,
            },
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            files = APP.HistoricalReplayEngine.save_report(result, Path(temp_dir))
            payload = __import__("json").loads(
                Path(files["json_path"]).read_text(encoding="utf-8")
            )

            self.assertEqual(payload["research_audits"]["status"], "READY")
            self.assertEqual(
                payload["research_audits"]["entry_signal_event_study"],
                entry_signal_event_study,
            )
            self.assertEqual(
                payload["research_audits"]["entry_quality_cohort_audit"],
                entry_quality_audit,
            )
            self.assertEqual(
                payload["research_audits"]["post_stop_recovery_audit"],
                post_stop_recovery_audit,
            )
            index = payload["summary"]["research_audit_index"]
            self.assertEqual(index["chronological_validation_version"], "ENTRY_CHRONOLOGICAL_VALIDATION_1.4")
            self.assertEqual(index["factor_validation_version"], "ENTRY_CHRONOLOGICAL_FACTOR_VALIDATION_1.2")
            self.assertEqual(index["factor_replication_version"], "ENTRY_FACTOR_REPLICATION_AUDIT_1.1")
            self.assertEqual(index["matched_factor_bucket_count"], 4)
            self.assertEqual(index["discovery_case_count"], 1)
            self.assertEqual(index["holdout_case_count"], 1)
            self.assertNotIn("chart_data", payload)
            self.assertEqual(set(files), {"json_path", "csv_path"})
            self.assertFalse(Path(temp_dir, "BTCUSDT_LATEST_REPLAY_CHART.html").exists())


    def test_save_report_csv_includes_columns_introduced_after_first_timeline_row(self):
        context = __import__("json").dumps({
            "legacy_signal": "BULLISH_SPRING_RECLAIM_FOLLOWTHROUGH",
            "v2_reversal_state": "EARLY_TRIGGERED",
        }, ensure_ascii=False, separators=(",", ":"))
        result = {
            "metadata": {"symbol": "BTCUSDT"},
            "summary": {},
            "events": [],
            "timeline": [
                {"time_utc": "2026-12-20T10:00:00Z", "entry_decision_state": "WAIT"},
                {
                    "time_utc": "2026-12-20T10:15:00Z",
                    "entry_decision_state": "EARLY_TRIGGERED",
                    "entry_decision_reversal_early_quality_context_json": context,
                },
                {
                    "time_utc": "2026-12-20T10:30:00Z",
                    "entry_decision_state": "WAIT",
                    "late_added_diagnostic_column": "preserved",
                },
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            files = APP.HistoricalReplayEngine.save_report(result, Path(temp_dir))
            with Path(files["csv_path"]).open("r", encoding="utf-8-sig", newline="") as handle:
                records = list(__import__("csv").DictReader(handle))

        context_column = "entry_decision_reversal_early_quality_context_json"
        self.assertEqual(len(records), 3)
        self.assertIn(context_column, records[0])
        self.assertEqual(records[0][context_column], "")
        self.assertEqual(records[1][context_column], context)
        self.assertEqual(records[2]["late_added_diagnostic_column"], "preserved")


class GitHubReplayUploadTests(unittest.TestCase):
    def test_replay_upload_requires_both_matching_saved_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            json_path = root / "replay_20261201_20261210_20261220_120000Z.json"
            csv_path = root / "replay_20261201_20261210_20261220_120000Z.csv"
            json_path.write_text('{"summary": {}}', encoding="utf-8")
            csv_path.write_text("time,event\\n", encoding="utf-8")
            result = {"files": {"json_path": str(json_path), "csv_path": str(csv_path)}}
            self.assertTrue(APP.replay_report_uploadable(result))
            self.assertFalse(APP.replay_report_uploadable(result, upload_active=True))
            self.assertFalse(APP.replay_report_uploadable({"files": {"json_path": str(json_path)}}))
            other_csv = root / "different.csv"
            other_csv.write_text("time,event\\n", encoding="utf-8")
            mismatched = {"files": {"json_path": str(json_path), "csv_path": str(other_csv)}}
            self.assertFalse(APP.replay_report_uploadable(mismatched))

    def test_private_vision_replay_cannot_be_enabled_or_uploaded_to_github(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            stem = "replay_20261201_20261210_20261220_120000Z"
            json_path = root / (stem + ".json")
            csv_path = root / (stem + ".csv")
            metadata = {
                "symbol": "BTCUSDT",
                "binance_vision_local_archive": {
                    "status": "USED_LOCAL_ONLY",
                    "distribution_policy": "LOCAL_ONLY_DO_NOT_UPLOAD_OR_SHARE",
                    "datasets": ["SPOT:5m"],
                },
            }
            json_path.write_text(json.dumps({"metadata": metadata, "events": []}), encoding="utf-8")
            csv_path.write_text("time_utc,event_type\\n", encoding="utf-8")
            result = {
                "metadata": metadata,
                "files": {"json_path": str(json_path), "csv_path": str(csv_path)},
            }
            self.assertTrue(APP.replay_report_has_private_vision_source(result))
            self.assertFalse(APP.replay_report_uploadable(result))

            calls = []
            original_request = APP._github_api_json_request
            APP._github_api_json_request = lambda *args, **kwargs: calls.append(args)
            try:
                with self.assertRaisesRegex(ValueError, "LOCAL ONLY"):
                    APP.upload_replay_reports_to_github(
                        "test-token",
                        {"json_path": str(json_path), "csv_path": str(csv_path)},
                    )
            finally:
                APP._github_api_json_request = original_request
            self.assertEqual(calls, [])


    def test_replay_upload_creates_json_and_csv_in_separate_github_folder(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            stem = "replay_20261201_20261210_20261220_120000Z"
            json_path = root / (stem + ".json")
            csv_path = root / (stem + ".csv")
            json_content = '{"metadata": {"symbol": "BTCUSDT"}, "events": []}'
            csv_content = "time_utc,event_type\\n2026-12-20T12:00:00Z,BREAKOUT\\n"
            json_path.write_text(json_content, encoding="utf-8")
            csv_path.write_text(csv_content, encoding="utf-8")
            calls = []
            original_request = APP._github_api_json_request

            def fake_request(method, url, token, payload=None, **kwargs):
                calls.append({
                    "method": method,
                    "url": url,
                    "token": token,
                    "payload": payload,
                    "kwargs": kwargs,
                })
                if method == "GET":
                    return None
                index = sum(1 for item in calls if item["method"] == "PUT")
                return {
                    "commit": {"sha": f"commit-{index}"},
                    "content": {"sha": f"blob-{index}"},
                }

            APP._github_api_json_request = fake_request
            try:
                result = APP.upload_replay_reports_to_github(
                    "test-token",
                    {"json_path": str(json_path), "csv_path": str(csv_path)},
                )
            finally:
                APP._github_api_json_request = original_request

            self.assertEqual(len(result["files"]), 2)
            self.assertEqual([call["method"] for call in calls], ["GET", "PUT", "GET", "PUT"])
            self.assertIn("/contents/binance_replay_reports/", calls[0]["url"])
            self.assertEqual(
                [item["path"] for item in result["files"]],
                [
                    "binance_replay_reports/BTCUSDT_LATEST_REPLAY.json",
                    "binance_replay_reports/BTCUSDT_LATEST_REPLAY.csv",
                ],
            )
            self.assertEqual([item["created"] for item in result["files"]], [True, True])
            import base64
            put_calls = [call for call in calls if call["method"] == "PUT"]
            self.assertEqual(base64.b64decode(put_calls[0]["payload"]["content"]).decode("utf-8"), json_content)
            self.assertEqual(base64.b64decode(put_calls[1]["payload"]["content"]).decode("utf-8"), csv_content)
            self.assertTrue(all(item["url"].startswith("https://github.com/dkmbm11-pixel/1/blob/main/") for item in result["files"]))

    def test_replay_upload_overwrites_the_existing_stable_latest_pair(self):
        """A later Replay replaces the exact same GitHub JSON/CSV destinations."""
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            stem = "replay_20261201_20261220_20261221_080000Z"
            json_path = root / (stem + ".json")
            csv_path = root / (stem + ".csv")
            json_content = '{"metadata": {"symbol": "BTCUSDT", "revision": 2}}'
            csv_content = "time_utc,event_type\\n2026-12-21T08:00:00Z,REVERSAL\\n"
            json_path.write_text(json_content, encoding="utf-8")
            csv_path.write_text(csv_content, encoding="utf-8")
            calls = []
            original_request = APP._github_api_json_request

            def fake_request(method, url, token, payload=None, **kwargs):
                calls.append({"method": method, "url": url, "payload": payload})
                if method == "GET":
                    if url.endswith("BTCUSDT_LATEST_REPLAY.json?ref=main"):
                        return {"sha": "previous-json-blob"}
                    if url.endswith("BTCUSDT_LATEST_REPLAY.csv?ref=main"):
                        return {"sha": "previous-csv-blob"}
                    raise AssertionError("Unexpected Replay destination: " + url)
                index = sum(1 for item in calls if item["method"] == "PUT")
                return {
                    "commit": {"sha": f"overwrite-commit-{index}"},
                    "content": {"sha": f"new-blob-{index}"},
                }

            APP._github_api_json_request = fake_request
            try:
                result = APP.upload_replay_reports_to_github(
                    "test-token",
                    {"json_path": str(json_path), "csv_path": str(csv_path)},
                )
            finally:
                APP._github_api_json_request = original_request

            put_calls = [call for call in calls if call["method"] == "PUT"]
            self.assertEqual([call["payload"].get("sha") for call in put_calls], [
                "previous-json-blob", "previous-csv-blob",
            ])
            self.assertEqual([item["created"] for item in result["files"]], [False, False])
            self.assertEqual([item["path"] for item in result["files"]], [
                "binance_replay_reports/BTCUSDT_LATEST_REPLAY.json",
                "binance_replay_reports/BTCUSDT_LATEST_REPLAY.csv",
            ])
            import base64
            self.assertEqual(
                base64.b64decode(put_calls[0]["payload"]["content"]).decode("utf-8"),
                json_content,
            )
            self.assertEqual(
                base64.b64decode(put_calls[1]["payload"]["content"]).decode("utf-8"),
                csv_content,
            )

    def test_replay_upload_button_tracks_completed_result_and_shared_upload_lock(self):
        class FakeButton:
            def __init__(self):
                self.state = None

            def configure(self, **kwargs):
                self.state = kwargs.get("state", self.state)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            json_path = root / "replay.json"
            csv_path = root / "replay.csv"
            json_path.write_text('{"events": []}', encoding="utf-8")
            csv_path.write_text("time,event\\n", encoding="utf-8")
            app = object.__new__(APP.App)
            app.upload_replay_button = FakeButton()
            app._replay_result = None
            app._github_upload_active = False
            APP.App._refresh_replay_upload_button(app)
            self.assertEqual(app.upload_replay_button.state, "disabled")

            app._replay_result = {"files": {"json_path": str(json_path), "csv_path": str(csv_path)}}
            APP.App._refresh_replay_upload_button(app)
            self.assertEqual(app.upload_replay_button.state, "normal")

            app._github_upload_active = True
            APP.App._refresh_replay_upload_button(app)
            self.assertEqual(app.upload_replay_button.state, "disabled")


class BinanceMetricProviderTests(unittest.TestCase):
    def test_ohlc_provider_accepts_contiguous_closed_candles(self):
        interval = "15m"
        cfg = APP.OHLCDataProvider.CONFIG[interval]
        interval_ms = cfg["interval_ms"]
        start_ms = 1_700_000_000_000
        rows = []
        for index in range(cfg["minimum"]):
            open_ms = start_ms + index * interval_ms
            close_ms = open_ms + interval_ms - 1
            rows.append([open_ms, "100", "102", "99", "101", "12", close_ms])
        parsed, lag_ms = APP.OHLCDataProvider._parse_rows(
            rows, interval, now_ms=rows[-1][6] + 2
        )
        self.assertEqual(len(parsed), cfg["minimum"])
        self.assertEqual(parsed[-1]["close_time_ms"], rows[-1][6])
        self.assertEqual(lag_ms, 2)

    def test_ohlc_provider_fails_closed_when_an_internal_candle_is_missing(self):
        interval = "15m"
        cfg = APP.OHLCDataProvider.CONFIG[interval]
        interval_ms = cfg["interval_ms"]
        start_ms = 1_700_000_000_000
        indices = [i for i in range(cfg["minimum"] + 1) if i != 4]
        rows = []
        for index in indices:
            open_ms = start_ms + index * interval_ms
            close_ms = open_ms + interval_ms - 1
            rows.append([open_ms, "100", "102", "99", "101", "12", close_ms])
        with self.assertRaisesRegex(ValueError, "chuỗi OHLC bị thiếu/lệch nến"):
            APP.OHLCDataProvider._parse_rows(
                rows, interval, now_ms=rows[-1][6] + 2
            )

    def test_flow_delta_uses_only_closed_1m_candles_and_supports_both_units(self):
        rows = [
            [0, "0", "0", "0", "0", "10", 59999, "1000", 1, "6", "600", "0"],
            [60000, "0", "0", "0", "0", "20", 119999, "2000", 1, "7", "700", "0"],
            # Open candle at now_ms=150000 must be excluded.
            [120000, "0", "0", "0", "0", "900", 179999, "9000", 1, "800", "8000", "0"],
            # Duplicate open time must not be double-counted.
            [0, "0", "0", "0", "0", "50", 59999, "5000", 1, "40", "4000", "0"],
        ]
        base_result = APP.BinanceMetricDataProvider.flow_delta_from_klines(
            rows, window_bars=2, now_ms=150000, volume_unit="base"
        )
        quote_result = APP.BinanceMetricDataProvider.flow_delta_from_klines(
            rows, window_bars=2, now_ms=150000, volume_unit="quote"
        )
        self.assertEqual(base_result["bars"], 2)
        self.assertAlmostEqual(base_result["value"], -4.0)
        self.assertAlmostEqual(quote_result["value"], -400.0)
        self.assertEqual(base_result["timestamp_ms"], 119999)

    def test_flow_delta_fails_closed_when_closed_bars_are_missing(self):
        with self.assertRaises(ValueError):
            APP.BinanceMetricDataProvider.flow_delta_from_klines(
                [[0, "0", "0", "0", "0", "0", 59999, "100", 1, "0.01", "60", "0"]],
                window_bars=15,
                now_ms=100000,
            )



    def test_flow_delta_uses_exact_fixed_15m_interval(self):
        start_ms = 60_000
        end_ms = start_ms + 15 * 60_000
        now_ms = end_ms + 60_000
        rows = []
        for index in range(15):
            open_ms = start_ms + index * 60_000
            close_ms = open_ms + 59_999
            rows.append([
                open_ms, "1", "1", "1", "1", "10", close_ms,
                "1000", 10, "7", "700", "0",
            ])
        result = APP.BinanceMetricDataProvider.flow_delta_from_klines(
            rows, window_bars=15, now_ms=now_ms, volume_unit="base",
            interval_start_ms=start_ms, interval_end_ms=end_ms,
        )
        self.assertAlmostEqual(result["value"], 60.0)
        self.assertEqual(result["interval_start_ms"], start_ms)
        self.assertEqual(result["interval_end_ms"], end_ms)
        self.assertEqual(result["bars"], 15)
        with self.assertRaisesRegex(ValueError, "không đủ"):
            APP.BinanceMetricDataProvider.flow_delta_from_klines(
                rows[:-1], window_bars=15, now_ms=now_ms, volume_unit="base",
                interval_start_ms=start_ms, interval_end_ms=end_ms,
            )

    def test_taker_ratio_31_minute_start_timestamp_uses_15m_period_end(self):
        now_ms = 2_000_000_000_000
        period_start = now_ms - 31 * 60 * 1000
        result = APP.BinanceMetricDataProvider.taker_delta_from_ratio_rows(
            [{"symbol": "BTCUSDT", "timestamp": period_start,
              "buyVol": "120.0", "sellVol": "100.0"}],
            now_ms=now_ms,
        )
        self.assertEqual(result["source"], "BINANCE FUT")
        self.assertEqual(result["period_start_ms"], period_start)
        self.assertEqual(result["period_end_ms"], period_start + 15 * 60 * 1000)
        self.assertEqual(result["timestamp_ms"], period_start + 15 * 60 * 1000)
        self.assertEqual(result["age_from_period_end_ms"], 16 * 60 * 1000)
        self.assertEqual(result["period_status"], "CLOSED")
        self.assertEqual(result["period_progress_pct"], 100.0)
        self.assertAlmostEqual(result["value"], 20.0)
        self.assertIn("15m bucket START", result["basis"])

    def test_taker_ratio_marks_current_bucket_as_in_progress(self):
        now_ms = 2_000_000_000_000
        period_start = now_ms - 5 * 60 * 1000
        result = APP.BinanceMetricDataProvider.taker_delta_from_ratio_rows(
            [{"symbol": "BTCUSDT", "timestamp": period_start,
              "buyVol": "120.0", "sellVol": "100.0"}],
            now_ms=now_ms,
        )
        self.assertEqual(result["period_status"], "IN_PROGRESS")
        self.assertEqual(result["timestamp_ms"], now_ms)
        self.assertEqual(result["age_from_period_end_ms"], 0)
        self.assertGreater(result["period_progress_pct"], 0)
        self.assertLess(result["period_progress_pct"], 100)


    def test_taker_ratio_require_closed_ignores_newer_in_progress_bucket(self):
        now_ms = 2_000_000_000_000
        completed_start = now_ms - 31 * 60 * 1000
        current_start = now_ms - 5 * 60 * 1000
        rows = [
            {"symbol": "BTCUSDT", "timestamp": completed_start,
             "buyVol": "120.0", "sellVol": "100.0"},
            {"symbol": "BTCUSDT", "timestamp": current_start,
             "buyVol": "90.0", "sellVol": "110.0"},
        ]
        result = APP.BinanceMetricDataProvider.taker_delta_from_ratio_rows(
            rows, now_ms=now_ms, require_closed=True
        )
        self.assertEqual(result["period_status"], "CLOSED")
        self.assertEqual(result["period_start_ms"], completed_start)
        self.assertEqual(result["period_end_ms"], completed_start + 15 * 60 * 1000)

    def test_in_progress_only_taker_ratio_falls_back_to_one_common_closed_window(self):
        now_ms = 2_000_000_000_000
        current_start = now_ms - 5 * 60 * 1000
        ratio_rows = [{
            "symbol": "BTCUSDT", "timestamp": current_start,
            "buyVol": "90.0", "sellVol": "110.0",
        }]
        klines = []
        for index in range(15):
            open_ms = now_ms - (15 - index) * 60 * 1000
            close_ms = open_ms + 59_999
            klines.append([
                open_ms, "1", "1", "1", "1", "10", close_ms,
                "1000", 10, "7", "700", "0",
            ])
        result = APP.BinanceMetricDataProvider.taker_delta_with_fallback(
            ratio_rows, klines, now_ms=now_ms
        )
        self.assertEqual(result["source"], "BINANCE_USDM_FUTURES_1M_KLINE_FALLBACK")
        self.assertEqual(result["period_status"], "CLOSED")
        self.assertEqual(result["interval_start_ms"], klines[0][0])
        self.assertEqual(result["interval_end_ms"], klines[-1][6] + 1)
        self.assertEqual(result["period_start_ms"], result["interval_start_ms"])
        self.assertEqual(result["period_end_ms"], result["interval_end_ms"])

    def test_stale_taker_ratio_falls_back_to_15_closed_1m_futures_klines(self):
        now_ms = 2_000_000_000_000
        stale_start = now_ms - 46 * 60 * 1000
        ratio_rows = [{
            "symbol": "BTCUSDT", "timestamp": stale_start,
            "buyVol": "120.0", "sellVol": "100.0",
        }]
        klines = []
        for index in range(15):
            open_ms = now_ms - (15 - index) * 60 * 1000
            close_ms = open_ms + 59_999
            # Binance kline fields: base volume index 5, quote volume index 7,
            # taker buy base volume index 9, taker buy quote volume index 10.
            klines.append([
                open_ms, "1", "1", "1", "1", "10", close_ms,
                "1000", 10, "7", "700", "0"
            ])
        result = APP.BinanceMetricDataProvider.taker_delta_with_fallback(
            ratio_rows, klines, now_ms=now_ms
        )
        self.assertEqual(result["source"], "BINANCE_USDM_FUTURES_1M_KLINE_FALLBACK")
        self.assertEqual(result["bars"], 15)
        self.assertAlmostEqual(result["value"], 60.0)
        self.assertIn("Taker Ratio stale", result["fallback_reason"])
        self.assertIn("fallback for Taker Delta", result["basis"])

    def test_stale_taker_ratio_without_15_closed_klines_fails_closed(self):
        now_ms = 2_000_000_000_000
        ratio_rows = [{
            "symbol": "BTCUSDT", "timestamp": now_ms - 46 * 60 * 1000,
            "buyVol": "120.0", "sellVol": "100.0",
        }]
        with self.assertRaisesRegex(RuntimeError, "1m Kline fallback failed"):
            APP.BinanceMetricDataProvider.taker_delta_with_fallback(
                ratio_rows, [], now_ms=now_ms
            )

    def test_taker_ratio_invalid_symbol_and_future_timestamp_are_not_used(self):
        now_ms = 2_000_000_000_000
        rows = [
            {"symbol": "ETHUSDT", "timestamp": now_ms - 60_000,
             "buyVol": "10", "sellVol": "5"},
            {"symbol": "BTCUSDT", "timestamp": now_ms + 120_000,
             "buyVol": "10", "sellVol": "5"},
        ]
        with self.assertRaisesRegex(ValueError, "Không có bản ghi Taker Ratio hợp lệ"):
            APP.BinanceMetricDataProvider.taker_delta_from_ratio_rows(rows, now_ms=now_ms)

    def test_dom_validation_status_is_accepted_by_quality_audit_only_with_exact_row_parity(self):
        engine = APP.BTCAnalysisEngine
        self.assertTrue(engine._coordinate_audit_passed("DOM_VALIDATED", 8, 8, 8))
        self.assertTrue(engine._coordinate_audit_passed("MATCH", 8, 8, 8))
        self.assertFalse(engine._coordinate_audit_passed("DOM_VALIDATED", 7, 8, 8))
        self.assertFalse(engine._coordinate_audit_passed("NOT MAPPED", 8, 8, 8))

    def test_mixed_timeframe_metric_span_is_diagnostic_but_heatmap_range_spread_gates(self):
        engine = APP.BTCAnalysisEngine
        normal = engine._timing_quality_audit(74.3, 0.0)
        self.assertTrue(normal["metric_observation_spread_is_diagnostic"])
        self.assertFalse(normal["warning"])
        self.assertEqual(normal["warning_basis"], "COINGLASS_RANGE_CAPTURE_SPREAD_ONLY")
        delayed_ranges = engine._timing_quality_audit(1.0, 46.0)
        self.assertTrue(delayed_ranges["warning"])

    def test_provider_rows_cover_every_engine_metric(self):
        now_ms = int(time.time() * 1000)
        values = {}
        for spec in APP.DEFAULT_INDICATORS:
            metric_id = spec["id"]
            if metric_id == "btc_price":
                value = 90000.0
            elif metric_id in ("top_trader_1h", "top_trader_accounts_1h"):
                value = 1.15
            elif metric_id == "open_interest_4h":
                value = 1000000000.0
            elif metric_id == "funding_4h":
                value = 0.005
            else:
                value = 125.0
            values[metric_id] = {
                "value": value,
                "timestamp_ms": now_ms,
                "source": "BINANCE_TEST",
                "basis": "test fixture",
            }

        rows = APP.BinanceMetricDataProvider.build_rows(values)
        self.assertEqual(len(rows), APP.EXPECTED_INDICATOR_COUNT)
        checks = APP.BTCAnalysisEngine.check_indicators(rows)
        self.assertEqual(set(checks), {row["id"] for row in rows})
        failures = {
            metric_id: result.get("reason")
            for metric_id, result in checks.items()
            if result["status"] != "PASS"
        }
        self.assertEqual(failures, {})

    def test_missing_binance_metric_is_not_filled_with_a_placeholder_number(self):
        rows = APP.BinanceMetricDataProvider.build_rows({})
        self.assertEqual(len(rows), APP.EXPECTED_INDICATOR_COUNT)
        row = rows[0]
        self.assertEqual(row["indicator_value"], "UNAVAILABLE")
        self.assertIsNone(row["last_test_at"])
        self.assertEqual(row["source_status"], "UNAVAILABLE")



class AutoAnalysisPrerequisiteTests(unittest.TestCase):
    def test_auto_analysis_does_not_require_binance_api_key_for_public_top_trader(self):
        class LiveBrowser:
            def is_alive(self):
                return True

        app = APP.App.__new__(APP.App)
        app._binance_api_key = None
        app.liquidation_browser = LiveBrowser()
        self.assertEqual(app._auto_prerequisite_error(), "")

    def test_auto_analysis_still_requires_coin_glass_capture_browser(self):
        app = APP.App.__new__(APP.App)
        app._binance_api_key = None
        app.liquidation_browser = None
        self.assertIn("CoinGlass Heatmap Chromium", app._auto_prerequisite_error())


class AnalysisEngineRegressionTests(unittest.TestCase):
    def test_scenario_gate_denominators_match_the_metrics_it_counts(self):
        summary = APP.format_scenario_gate_summary({
            "scenario_gate_status": "NOT_CONFIRMED",
            "spot": {"total_count": 3, "bullish_count": 3, "bearish_count": 0},
            "futures": {"total_count": 2, "bullish_count": 1, "bearish_count": 1},
            "spot_scenario_match_count": 4,
            "futures_scenario_match_count": 1,
            "spot_scenario_total_count": 4,
            "futures_scenario_total_count": 3,
            "spot_scenario_confirmed": True,
            "futures_scenario_confirmed": False,
            "full_flow_alignment": False,
            "flow_confirmation_label": "NOT_CONFIRMED",
        })
        self.assertIn("Spot 4/4", summary)
        self.assertIn("Futures 1/3", summary)
        self.assertIn("Spot scenario True", summary)
        self.assertIn("Futures scenario False", summary)

    def test_early_long_candidate_is_retired_when_live_ticker_has_reached_tp1(self):
        def candle(open_price, high, low, close):
            return {"open": open_price, "high": high, "low": low, "close": close}
        candles = [
            candle(100.0, 100.5, 99.7, 100.1),
            candle(100.1, 100.5, 99.5, 100.0),
            candle(100.0, 100.4, 99.6, 100.1),
            candle(100.0, 102.0, 98.5, 101.5),
        ]
        args = {
            "candles": candles,
            "atr": 1.0,
            "long_zones": [{
                "min_price": 99.0, "max_price": 101.0,
                "verified_range_count": 3, "range_count": 2, "score": 76,
            }],
            "short_zones": [{"min_price": 108.0, "max_price": 110.0}],
            "swing_levels": {"LONG": [], "SHORT": []},
            "flow_snapshot": {
                "spot": {"15m": "BULLISH"},
                "futures": {"15m": "BEARISH"},
            },
            "oi_snapshot": {"15m": None},
            "max_age_bars": 2,
            "live_quote_valid": True,
        }
        engine = APP.BTCAnalysisEngine
        missed = engine._build_early_reversal_candidates(
            live_price=109.0, **args
        )["LONG"]
        self.assertEqual(missed["state"], "TARGET_REACHED_BEFORE_ENTRY")
        self.assertEqual(missed["candidate_gate_state"], "TARGET_REACHED_BEFORE_ENTRY")
        self.assertEqual(missed["execution_eligibility"], "MISSED_NO_CHASE")
        self.assertFalse(missed["candidate_qualified"])
        self.assertEqual(missed["target_before_entry_audit"]["source"], "FRESH_LIVE_TICKER")

        still_waiting = engine._build_early_reversal_candidates(
            live_price=105.0, **args
        )["LONG"]
        self.assertEqual(still_waiting["state"], "OBSERVATION_ZONE")
        self.assertEqual(still_waiting["execution_eligibility"], "OBSERVATION_ONLY")

    def test_early_short_candidate_is_retired_when_closed_candle_reaches_tp1(self):
        def candle(open_price, high, low, close):
            return {"open": open_price, "high": high, "low": low, "close": close}
        candles = [
            candle(100.0, 100.5, 99.7, 100.1),
            candle(100.1, 101.0, 99.5, 100.0),
            candle(100.0, 102.5, 99.6, 100.1),
            candle(100.0, 103.0, 98.0, 98.5),
            candle(98.4, 98.8, 89.0, 89.5),
        ]
        result = APP.BTCAnalysisEngine._build_early_reversal_candidates(
            candles=candles,
            atr=1.0,
            live_price=91.0,
            long_zones=[{"min_price": 88.0, "max_price": 90.0}],
            short_zones=[{
                "min_price": 99.0, "max_price": 101.0,
                "verified_range_count": 3, "range_count": 2, "score": 76,
            }],
            swing_levels={"LONG": [], "SHORT": []},
            flow_snapshot={
                "spot": {"15m": "BULLISH"},
                "futures": {"15m": "BEARISH"},
            },
            oi_snapshot={"15m": None},
            max_age_bars=2,
        )["SHORT"]
        self.assertEqual(result["state"], "TARGET_REACHED_BEFORE_ENTRY")
        self.assertEqual(result["execution_eligibility"], "MISSED_NO_CHASE")
        self.assertFalse(result["candidate_qualified"])
        self.assertEqual(result["target_before_entry_audit"]["source"], "CLOSED_15M_HIGH_LOW")

    def test_directional_flow_uses_cvd_votes_without_double_counting_taker_delta(self):
        engine = APP.BTCAnalysisEngine
        self.assertEqual(
            engine.SPOT_FLOW_METRIC_IDS,
            ("spot_cvd_15m", "spot_cvd_1h", "spot_cvd_4h"),
        )
        self.assertEqual(
            engine.FUTURES_FLOW_METRIC_IDS,
            ("futures_cvd_15m", "futures_cvd_1h"),
        )
        self.assertNotIn("spot_taker_delta_15m", engine.SPOT_FLOW_METRIC_IDS)
        self.assertNotIn("futures_taker_delta_15m", engine.FUTURES_FLOW_METRIC_IDS)
        self.assertNotIn("spot_taker_delta_15m", engine.FLOW_WEIGHTS)
        self.assertNotIn("futures_taker_delta_15m", engine.FLOW_WEIGHTS)

    def test_daily_mixed_gate_blocks_trend_and_countertrend_reversal_entries(self):
        gate = APP.daily_reversal_entry_gate_reason
        self.assertEqual(gate("LONG", "MIXED"), "DAILY_BIAS_MIXED")
        self.assertEqual(gate("SHORT", "MIXED"), "DAILY_BIAS_MIXED")
        self.assertEqual(
            gate("LONG", "BEARISH", daily_alerts={}, phase="early"),
            "DAILY_COUNTER_TREND_NO_TURN_PERMISSION",
        )

    def test_major_reversal_context_is_not_counted_as_actual_zone_rejection(self):
        components = {
            "proximity": 10,
            "liquidity_confluence": 20,
            "pressure_exhaustion": 10,
            "spot_futures_context": 5,
            "oi_context": 0,
            "crowding_context": 0,
            "4h_swing_overlap": 0,
            "closed_15m_rejection": 0,
        }
        context_only = APP.major_reversal_score_breakdown(
            components, pressure_exhaustion_zone_specific=False
        )
        at_zone = APP.major_reversal_score_breakdown(
            components, pressure_exhaustion_zone_specific=True
        )
        self.assertEqual(context_only["actual_reversal_evidence_points"], 0)
        self.assertEqual(context_only["precursor_context_points"], 45)
        self.assertEqual(at_zone["actual_reversal_evidence_points"], 10)
        self.assertEqual(at_zone["total_points"], context_only["total_points"])

    def test_latest_funding_is_not_mislabeled_as_a_four_hour_metric(self):
        row = next(x for x in APP.DEFAULT_INDICATORS if x["id"] == "funding_4h")
        self.assertEqual(row["name"], "Latest Funding Rate")
        self.assertEqual(row["tf"], "LATEST")
        self.assertEqual(APP.BTCAnalysisEngine.METRIC_NAMES["funding_4h"], "Latest Funding Rate")
        self.assertEqual(APP.BTCAnalysisEngine.METRIC_MAX_AGE_MIN["funding_4h"], 15)

    def test_heatmap_levels_require_range_label_verification_for_the_correct_slot(self):
        audit = APP.BTCAnalysisEngine._range_label_audit_passed
        correct = {
            "range_label_validation": "VERIFIED_AT_ANALYSIS",
            "expected_range_label": "24 hour",
            "detected_range_label": "24 hour",
        }
        self.assertTrue(audit(correct, "24h"))
        self.assertFalse(audit({}, "24h"))
        self.assertFalse(audit(dict(correct, detected_range_label="3 day"), "24h"))
        self.assertFalse(audit(dict(correct, expected_range_label="3 day"), "24h"))

class HeatmapRangeSelectionTests(unittest.TestCase):
    def test_waits_for_full_page_load_without_reading_range_label(self):
        class FakePage:
            def __init__(self):
                self.events = []

            async def wait_for_load_state(self, state, timeout):
                self.events.append(("load_state", state, timeout))

            async def evaluate(self, _script):
                self.events.append(("ready_state", "complete"))
                return "complete"

            async def wait_for_timeout(self, milliseconds):
                self.events.append(("sleep", milliseconds))

        async def run_check():
            worker = object.__new__(APP.LiquidationWorker)
            page = FakePage()

            async def forbidden_range_read(_page):
                raise AssertionError("Không được đọc nhãn Range trên giao diện.")

            worker._async_read_display_range = forbidden_range_read
            result = await worker._async_wait_heatmap_ready(
                page, "24 hour", "24h", timeout_ms=5000
            )
            return page, result

        page, result = asyncio.run(run_check())
        self.assertEqual(page.events[0][0:2], ("load_state", "load"))
        self.assertIn(("ready_state", "complete"), page.events)
        self.assertIn(("sleep", 1800), page.events)
        self.assertEqual(result["load_event"], "FIRED")
        self.assertEqual(result["document_ready_state"], "complete")
        self.assertFalse(result["range_label_checked"])

    def test_manual_tab_assignment_does_not_inspect_visible_range_labels(self):
        class FakePage:
            def __init__(self, name):
                self.name = name

            def is_closed(self):
                return False

        async def forbidden_range_read(_page):
            raise AssertionError("Capture mapping must not inspect Range labels.")

        worker = object.__new__(APP.LiquidationWorker)
        pages = {
            "24h": FakePage("tab-24h"),
            "3d": FakePage("tab-3d"),
            "7d": FakePage("tab-7d"),
        }
        worker.range_pages = pages
        worker.range_selection_status = {}
        worker._async_read_display_range = forbidden_range_read

        selected = worker._manual_range_pages_for_capture(["24h", "3d", "7d"])
        self.assertEqual([item[1] for item in selected], ["24h", "3d", "7d"])
        self.assertEqual([item[2] for item in selected],
                         [pages["24h"], pages["3d"], pages["7d"]])
        for _label, code, _page in selected:
            status = worker.range_selection_status[code]
            self.assertIsNone(status["verified"])
            self.assertTrue(status["manual_required"])
            self.assertEqual(status["range_label_check"], "DISABLED")
            self.assertEqual(status["method"], "MANUAL_TAB_ASSIGNMENT")

    def test_manual_tab_assignment_preserves_a_missing_slot_for_analysis_validation(self):
        class FakePage:
            def is_closed(self):
                return False

        worker = object.__new__(APP.LiquidationWorker)
        worker.range_pages = {"24h": FakePage(), "3d": None, "7d": FakePage()}
        worker.range_selection_status = {}
        selected = worker._manual_range_pages_for_capture(["24h", "3d", "7d"])
        self.assertEqual([item[1] for item in selected], ["24h", "3d", "7d"])
        self.assertIsNone(selected[1][2])
        self.assertIsNone(worker.range_selection_status["24h"]["verified"])
        self.assertFalse(worker.range_selection_status["3d"]["verified"])
        self.assertEqual(worker.range_selection_status["3d"]["failure_type"], "RANGE_TAB_MISSING")
        self.assertEqual(worker.range_selection_status["3d"]["range_label_check"], "FAILED_AT_ANALYSIS")

    def test_visible_range_labels_are_verified_when_analysis_starts(self):
        class FakePage:
            def __init__(self, code):
                self.code = code

            def is_closed(self):
                return False

        worker = object.__new__(APP.LiquidationWorker)
        worker.range_pages = {
            "24h": FakePage("24h"),
            "3d": FakePage("3d"),
            "7d": FakePage("7d"),
        }
        worker.range_selection_status = {}
        reads = []

        async def read_range(page):
            reads.append(page.code)
            return {"24h": "24 hour", "3d": "3 day", "7d": "1 week"}[page.code]

        worker._async_read_display_range = read_range
        selected = worker._manual_range_pages_for_capture(["24h", "3d", "7d"])
        inspected = asyncio.run(worker._validate_manual_range_pages_for_analysis(selected))
        self.assertEqual(len(inspected), 3)
        self.assertEqual(set(reads), {"24h", "3d", "7d"})
        for code, label in (("24h", "24 hour"), ("3d", "3 day"), ("7d", "1 week")):
            status = worker.range_selection_status[code]
            self.assertTrue(status["verified"])
            self.assertEqual(status["detected_label"], label)
            self.assertEqual(status["range_label_check"], "VERIFIED_AT_ANALYSIS")
            self.assertEqual(status["method"], "VISIBLE_RANGE_LABEL_AT_ANALYSIS")

    def test_analysis_range_mismatch_blocks_before_refresh(self):
        class FakePage:
            def is_closed(self):
                return False

        worker = object.__new__(APP.LiquidationWorker)
        worker.range_pages = {"24h": FakePage()}
        worker.range_selection_status = {}
        refreshed = []

        async def wrong_range(_page):
            return "3 day"

        async def refresh(_page, _label, _code):
            refreshed.append(True)
            return {}

        worker._async_read_display_range = wrong_range
        worker._async_refresh_and_wait = refresh
        with tempfile.TemporaryDirectory() as temp_dir:
            successes, failures, _session = asyncio.run(
                worker._capture_ranges_concurrently(
                    ["24h"], {"session_dir": temp_dir}
                )
            )
        self.assertEqual(successes, [])
        self.assertEqual(len(failures), 1)
        self.assertIn("cần 24 hour", failures[0]["error"])
        self.assertEqual(failures[0]["failure_type"], "RANGE_VALIDATION")
        self.assertEqual(failures[0]["expected_range_label"], "24 hour")
        self.assertEqual(failures[0]["detected_range_label"], "3 day")
        self.assertEqual(failures[0]["range_label_check"], "FAILED_AT_ANALYSIS")
        self.assertEqual(refreshed, [])

    def test_missing_heatmap_tab_blocks_all_refreshes(self):
        class FakePage:
            def __init__(self, code):
                self.code = code

            def is_closed(self):
                return False

        worker = object.__new__(APP.LiquidationWorker)
        worker.range_pages = {
            "24h": FakePage("24h"),
            "3d": FakePage("3d"),
            # 7d is deliberately missing.
        }
        worker.range_selection_status = {}
        refreshed = []

        async def read_range(page):
            return {"24h": "24 hour", "3d": "3 day"}[page.code]

        async def refresh(_page, _label, code):
            refreshed.append(code)
            return {}

        worker._async_read_display_range = read_range
        worker._async_refresh_and_wait = refresh
        with tempfile.TemporaryDirectory() as temp_dir:
            successes, failures, _session = asyncio.run(
                worker._capture_ranges_concurrently(
                    ["24h", "3d", "7d"], {"session_dir": temp_dir}
                )
            )
        self.assertEqual(successes, [])
        self.assertEqual(refreshed, [])
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["range_code"], "7d")
        self.assertEqual(failures[0]["failure_type"], "RANGE_TAB_MISSING")
        self.assertIn("thiếu hoặc đã đóng", failures[0]["error"])
        self.assertEqual(worker.range_selection_status["7d"]["range_label_check"], "FAILED_AT_ANALYSIS")

    def test_closed_heatmap_tab_blocks_all_refreshes(self):
        class FakePage:
            def __init__(self, code, closed=False):
                self.code = code
                self.closed = closed

            def is_closed(self):
                return self.closed

        worker = object.__new__(APP.LiquidationWorker)
        worker.range_pages = {
            "24h": FakePage("24h"),
            "3d": FakePage("3d"),
            "7d": FakePage("7d", closed=True),
        }
        worker.range_selection_status = {}
        refreshed = []

        async def read_range(page):
            return {"24h": "24 hour", "3d": "3 day"}[page.code]

        async def refresh(_page, _label, code):
            refreshed.append(code)
            return {}

        worker._async_read_display_range = read_range
        worker._async_refresh_and_wait = refresh
        with tempfile.TemporaryDirectory() as temp_dir:
            successes, failures, _session = asyncio.run(
                worker._capture_ranges_concurrently(
                    ["24h", "3d", "7d"], {"session_dir": temp_dir}
                )
            )
        self.assertEqual(successes, [])
        self.assertEqual(refreshed, [])
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["range_code"], "7d")
        self.assertEqual(failures[0]["failure_type"], "RANGE_TAB_MISSING")

    def test_missing_heatmap_tab_popup_is_explicit(self):
        message = APP.heatmap_range_validation_message([{
            "range_code": "7d",
            "failure_type": "RANGE_TAB_MISSING",
            "expected_range_label": "1 week",
        }])
        self.assertIn("tab bị thiếu hoặc đã đóng", message)
        self.assertIn("7D", message)
        self.assertIn("1 week", message)
        self.assertIn("không tạo báo cáo mới", message)

    def test_decision_dashboard_defines_daily_bias_in_its_own_scope(self):
        source = SOURCE.read_text(encoding="utf-8")
        start = source.index("    def _render_decision_dashboard(self, report):")
        end = source.index("\n    def copy_analysis_summary(self):", start)
        method_source = source[start:end]

        assignment = 'daily_bias_v2 = str(v2_market.get("daily_bias") or "UNKNOWN")'
        self.assertIn(assignment, method_source)
        first_use = method_source.index("daily_bias_v2", method_source.index(assignment) + len(assignment))
        self.assertGreater(first_use, method_source.index(assignment))
        self.assertIn("alert.get('daily_context', daily_bias_v2)", method_source)
        self.assertIn("lane.get('daily_context', daily_bias_v2)", method_source)

    def test_report_upload_buttons_enable_when_dashboard_summary_was_not_retained(self):
        class FakeVar:
            def __init__(self):
                self.value = None

            def set(self, value):
                self.value = value

        class FakeButton:
            def __init__(self):
                self.state = None

            def configure(self, **kwargs):
                self.state = kwargs.get("state", self.state)

        app = object.__new__(APP.App)
        app.analysis_last_report = {
            "report_text": "FULL ENGINE REPORT",
            "btc_price": 87500,
            "flow": {"bias": "BULLISH", "stage": "MARKUP"},
            "data_quality": {"status": "READY", "fresh_metrics": 15, "expected_metrics": 15},
            "decision_engine_v2": {
                "engine_id": "BINANCE_DECISION_ENGINE_V2",
                "engine_version": "2.0",
                "status": "READY",
                "market_location": {
                    "daily_bias": "BULLISH",
                    "trend_regime": "TRENDING",
                    "structures": {"1d": {"state": "UP"}, "4h": {"state": "UP"}},
                },
                "reversal": {"LONG": {"state": "WAIT_SWEEP", "score": 10}},
            },
            "entry_decision": {"state": "WAIT_NO_VALID_ENTRY", "reason": "Chờ trigger"},
        }
        app.analysis_summary_text = ""
        app._analysis_report_stale = False
        app._github_upload_active = False
        app.report_freshness_var = FakeVar()
        app.report_freshness_label = None
        app.upload_report_button = FakeButton()
        app.upload_report_page_button = FakeButton()

        APP.App._refresh_github_upload_buttons(app)

        self.assertIn("BTC DECISION SUMMARY", app.analysis_summary_text)
        self.assertIn("MAJOR REVERSAL WATCH", app.analysis_summary_text)
        self.assertEqual(app.upload_report_button.state, "normal")
        self.assertEqual(app.upload_report_page_button.state, "normal")

    def test_analysis_error_is_kept_visible_in_analysis_page(self):
        class FakeVar:
            def __init__(self):
                self.value = None

            def set(self, value):
                self.value = value

        class FakeLabel:
            def __init__(self):
                self.manager = ""
                self.pack_args = None

            def winfo_manager(self):
                return self.manager

            def pack(self, **kwargs):
                self.manager = "packed"
                self.pack_args = kwargs

        app = object.__new__(APP.App)
        app.analysis_status_var = FakeVar()
        app.analysis_error_var = FakeVar()
        app.analysis_error_label = FakeLabel()
        app.analysis_views = object()
        detail = "RuntimeError: dashboard render failed"
        result = APP.App._show_analysis_error(app, detail)

        self.assertEqual(result, detail)
        self.assertEqual(app._last_analysis_error, detail)
        self.assertIn(detail, app.analysis_status_var.value)
        self.assertIn(detail, app.analysis_error_var.value)
        self.assertEqual(app.analysis_error_label.manager, "packed")
        self.assertIs(app.analysis_error_label.pack_args["before"], app.analysis_views)

    def test_stale_report_is_retained_but_upload_buttons_are_disabled(self):
        class FakeVar:
            def __init__(self):
                self.value = None

            def set(self, value):
                self.value = value

        class FakeButton:
            def __init__(self):
                self.state = None

            def configure(self, **kwargs):
                self.state = kwargs.get("state", self.state)

        app = object.__new__(APP.App)
        app.analysis_last_report = {"report_text": "old engine report"}
        app.analysis_summary_text = "old decision summary"
        app._analysis_report_stale = False
        app._analysis_report_stale_reason = None
        app._analysis_last_success_at = "2026-12-20 15:00:00 +0700"
        app._github_upload_active = False
        app.report_freshness_var = FakeVar()
        app.report_freshness_label = None
        app.upload_report_button = FakeButton()
        app.upload_report_page_button = FakeButton()

        APP.App._mark_analysis_report_stale(app, "Range Heatmap sai")
        self.assertIsNotNone(app.analysis_last_report)
        self.assertEqual(app.analysis_last_report["report_text"], "old engine report")
        self.assertTrue(app._analysis_report_stale)
        self.assertIn("STALE", app.report_freshness_var.value)
        self.assertIn("2026-12-20 15:00:00 +0700", app.report_freshness_var.value)
        self.assertEqual(app.upload_report_button.state, "disabled")
        self.assertEqual(app.upload_report_page_button.state, "disabled")

    def test_stale_report_direct_upload_is_rejected(self):
        app = object.__new__(APP.App)
        app._github_upload_active = False
        app._analysis_report_stale = True
        app._analysis_last_success_at = "2026-12-20 15:00:00 +0700"
        warnings = []
        original = APP.messagebox.showwarning
        APP.messagebox.showwarning = lambda title, message: warnings.append((title, message))
        try:
            result = APP.App.upload_analysis_report_to_github(app)
        finally:
            APP.messagebox.showwarning = original
        self.assertFalse(result)
        self.assertEqual(warnings[0][0], "UPLOAD REPORT · STALE")
        self.assertIn("không được upload", warnings[0][1])

    def test_report_freshness_helpers_require_fresh_success_for_upload(self):
        report = {"report_text": "engine"}
        summary = "decision"
        self.assertTrue(APP.analysis_report_uploadable(report, summary))
        self.assertFalse(APP.analysis_report_uploadable(report, summary, stale=True))
        self.assertFalse(APP.analysis_report_uploadable(report, summary, upload_active=True))
        stale_text = APP.analysis_report_freshness_text(
            report, summary, stale=True,
            last_success_at="2026-12-20 15:00:00 +0700",
        )
        self.assertIn("STALE", stale_text)
        self.assertIn("2026-12-20 15:00:00 +0700", stale_text)
        self.assertIn("UPLOAD ĐÃ KHÓA", stale_text)

    def test_chromium_windows_are_not_sent_to_background(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertNotIn("keep_chromium_window_background(", source)
        self.assertNotIn('self.events.put(("keep_tool_front",', source)

    def test_chromium_windows_start_maximized_not_minimized(self):
        args = APP.chromium_window_launch_args()
        self.assertIn("--start-maximized", args)
        self.assertNotIn("--start-minimized", args)
        self.assertIn("--window-position=0,0", args)

    def test_manual_tab_mapping_remains_24h_3d_7d(self):
        expected = (
            ("24 hour", "24h"),
            ("3 day", "3d"),
            ("1 week", "7d"),
        )
        self.assertEqual(APP.LIQUIDATION_RANGES, expected)

    def test_heatmap_startup_never_forces_a_foreground_tab_switch(self):
        source = SOURCE.read_text(encoding="utf-8")
        start = source.index("class LiquidationWorker")
        next_class = source.find("\nclass ", start + len("class LiquidationWorker"))
        worker_source = source[start:next_class if next_class >= 0 else len(source)]
        self.assertNotIn("bring_to_front(", worker_source)
        self.assertIn("new_background_page_async(context)", worker_source)
        self.assertIn("page.goto(LIQUIDATION_URL, wait_until=\"domcontentloaded\"", worker_source)
        run_start = worker_source.index("async def _run_async(self):")
        next_method = worker_source.index("\n    async def _set_window_marker_async", run_start)
        startup_body = worker_source[run_start:next_method]
        self.assertNotIn("_validate_manual_range_pages_for_analysis(", startup_body)
        diagnostic_start = worker_source.index("async def _async_save_range_diagnostic")
        diagnostic_end = worker_source.index("\n    async def _run_async", diagnostic_start)
        diagnostic_body = worker_source[diagnostic_start:diagnostic_end]
        self.assertNotIn("await self._async_read_display_range(page)", diagnostic_body)

    def test_background_tab_helpers_never_fall_back_to_foreground_new_page(self):
        class ModernAsyncContext:
            def __init__(self):
                self.kwargs = None

            async def new_page(self, **kwargs):
                self.kwargs = kwargs
                return "background-async-page"

        class LegacyAsyncContext:
            async def new_page(self):
                return "foreground-async-page"

        class ModernSyncContext:
            def __init__(self):
                self.kwargs = None

            def new_page(self, **kwargs):
                self.kwargs = kwargs
                return "background-sync-page"

        class LegacySyncContext:
            def new_page(self):
                return "foreground-sync-page"

        modern_async = ModernAsyncContext()
        page = asyncio.run(APP.new_background_page_async(modern_async))
        self.assertEqual(page, "background-async-page")
        self.assertEqual(modern_async.kwargs, {"background": True})

        with self.assertRaisesRegex(RuntimeError, "background=True"):
            asyncio.run(APP.new_background_page_async(LegacyAsyncContext()))

        modern_sync = ModernSyncContext()
        self.assertEqual(APP.new_background_page_sync(modern_sync), "background-sync-page")
        self.assertEqual(modern_sync.kwargs, {"background": True})

        with self.assertRaisesRegex(RuntimeError, "background=True"):
            APP.new_background_page_sync(LegacySyncContext())

class BinanceDecisionReportPresentationTests(unittest.TestCase):
    def test_inactive_wait_setup_does_not_claim_a_valid_tp_rr_plan(self):
        note = APP.reversal_plan_quality_note({
            "lifecycle": "WAIT_SETUP",
            "plan_quality": "INACTIVE",
            "watch_only_reason": None,
        })
        self.assertIn("Chưa có setup được Armed", note)
        self.assertNotIn("Có ít nhất một nhánh", note)

    def test_target_reached_before_entry_gets_explicit_missed_plan_note(self):
        note = APP.reversal_plan_quality_note({
            "lifecycle": "TARGET_REACHED_BEFORE_ENTRY",
            "plan_quality": "TARGET_REACHED_BEFORE_ENTRY",
        })
        self.assertIn("TP1 đã bị chạm trước Entry hợp lệ", note)
        self.assertIn("không dùng lại Entry/SL/TP", note)

    def test_valid_plan_note_keeps_plan_quality_separate_from_entry_readiness(self):
        note = APP.reversal_plan_quality_note({
            "lifecycle": "SETUP_ARMED",
            "plan_quality": "PLAN_VALID",
        })
        self.assertIn("TP1/RR hợp lệ", note)
        self.assertIn("chờ quyền giao dịch", note)

    def test_heatmap_range_popup_lists_expected_and_detected_labels(self):
        message = APP.heatmap_range_validation_message([
            {
                "range_code": "24h",
                "expected_range_label": "24 hour",
                "detected_range_label": "3 day",
            },
            {
                "range_code": "7d",
                "expected_range_label": "1 week",
                "detected_range_label": None,
            },
        ])
        self.assertIn("ANALYZE đã dừng", message)
        self.assertIn("24H: đang là 3 day · yêu cầu 24 hour", message)
        self.assertIn("7D: đang là không đọc được · yêu cầu 1 week", message)
        self.assertIn("Cửa sổ Chromium vẫn mở", message)

    def test_heatmap_range_mismatch_aborts_analysis_and_shows_popup(self):
        class FakeVar:
            def __init__(self):
                self.value = None

            def set(self, value):
                self.value = value

        class FakeNotebook:
            def select(self, _page):
                pass

        app = object.__new__(APP.App)
        app._capture_both_active = True
        app._analysis_run_active = True
        app._auto_enabled = False
        app._capture_both_errors = []
        app.status = FakeVar()
        app.analysis_status_var = FakeVar()
        app.main_notebook = FakeNotebook()
        app.analysis_page = object()
        idle_updates = []
        app._set_analysis_button_idle = lambda value: idle_updates.append(value)
        popup_calls = []
        original_showwarning = APP.messagebox.showwarning
        APP.messagebox.showwarning = lambda title, message: popup_calls.append((title, message))
        try:
            app._abort_analysis_for_heatmap_range({
                "failures": [{
                    "range_code": "3d",
                    "expected_range_label": "3 day",
                    "detected_range_label": "24 hour",
                }]
            })
        finally:
            APP.messagebox.showwarning = original_showwarning

        self.assertTrue(app._capture_both_aborted)
        self.assertFalse(app._capture_both_active)
        self.assertFalse(app._analysis_run_active)
        self.assertEqual(len(idle_updates), 1)
        self.assertEqual(popup_calls[0][0], "ANALYZE · HEATMAP RANGE")
        self.assertIn("3D: đang là 24 hour · yêu cầu 3 day", popup_calls[0][1])
        self.assertIn("không tạo báo cáo", app.analysis_status_var.value)

    def test_heatmap_range_failure_is_dispatched_as_fatal_event_and_blocks_completion(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertIn('"RANGE_TAB_MISSING"', source)
        self.assertIn('("liquidation_range_validation_failed"', source)
        worker_start = source.index("async def _capture_all_ranges_parallel")
        worker_end = source.index("\n    async def _capture_single_range_parallel", worker_start)
        worker_body = source[worker_start:worker_end]
        self.assertIn('("liquidation_range_validation_failed"', worker_body)

        abort_start = source.index("def _abort_analysis_for_heatmap_range")
        finish_start = source.index("def _maybe_finish_capture_both", abort_start)
        abort_body = source[abort_start:finish_start]
        self.assertIn('messagebox.showwarning("ANALYZE · HEATMAP RANGE"', abort_body)
        self.assertIn('self._capture_both_aborted = True', abort_body)

        finish_end = source.index("def _finish_full_analysis_run", finish_start)
        finish_body = source[finish_start:finish_end]
        self.assertIn('getattr(self, "_capture_both_aborted", False)', finish_body)

    def test_report_brand_and_reversal_event_wording_are_consistent(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertIn('"BINANCE "+APP_VERSION+" · BTC ANALYSIS ENGINE"', source)
        self.assertIn('"BINANCE " + APP_VERSION + " · BTC DECISION · V2 AUTHORITATIVE"', source)
        self.assertIn('"1) MARKET LOCATION"', source)
        self.assertIn('"2) MAJOR REVERSAL WATCH"', source)
        self.assertIn('"3) BREAKOUT / TREND"', source)
        self.assertNotIn('"1D ALERT"', source)
        self.assertNotIn('"COINGLASS LEGEND "+APP_VERSION+" · BTC ANALYSIS ENGINE"', source)
        self.assertIn('REVERSAL EVENT WINDOW {side}', source)
        self.assertNotIn('SETUP EXPIRY {side}', source)
        self.assertIn("V2 chưa có setup đạt đủ trigger, flow, MTF và RR; Daily chỉ là context cho Reversal, live quote được kiểm tra riêng.", source)

    def test_direct_launch_bootstraps_missing_v2_module_safely(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertIn("def _bootstrap_decision_engine_module():", source)
        self.assertIn("DECISION_ENGINE_MODULE_URL", source)
        self.assertIn("ENGINE_ID = \"BINANCE_DECISION_ENGINE_V2\"", source)
        self.assertIn("class DecisionEngineV2", source)
        self.assertIn("os.replace(temp_path, module_path)", source)
        self.assertIn("automatic recovery failed", source)


class CoinGlassDOMValidationTests(unittest.TestCase):
    def test_key_levels_dom_requires_complete_short_and_long_rows(self):
        rows = [
            {"side": "SHORT", "price": "45,500", "value_display": "1.25M", "distance_pct": "+2.1%"},
            {"side": "LONG", "price": "42,800", "value_display": "850K", "distance_pct": "-3.9%"},
        ]
        result = APP.LiquidationWorker._validate_dom_key_levels_rows(rows)
        self.assertEqual(result["status"], "DOM_VALIDATED")
        self.assertEqual(result["valid_row_count"], 2)
        self.assertEqual(result["short_rows"], 1)
        self.assertEqual(result["long_rows"], 1)
        self.assertTrue(all(row["coordinate_status"] == "DOM_VALIDATED" for row in rows))

    def test_key_levels_dom_fails_closed_for_missing_side_or_malformed_fields(self):
        rows = [
            {"side": "SHORT", "price": "45500", "value_display": "1.25M", "distance_pct": "+2.1%"},
            {"side": "SHORT", "price": "not-a-price", "value_display": "unknown", "distance_pct": "3.9%"},
        ]
        result = APP.LiquidationWorker._validate_dom_key_levels_rows(rows)
        self.assertEqual(result["status"], "DOM_CHECK")
        self.assertEqual(result["valid_row_count"], 1)
        self.assertGreaterEqual(len(result["issues"]), 2)
        self.assertEqual(rows[1]["coordinate_status"], "DOM_CHECK")

    def test_dom_only_capture_skips_page_screenshot(self):
        class FakePage:
            pass

        worker = object.__new__(APP.LiquidationWorker)

        async def extract_dom(_page):
            return "Above / Short\n45,500 1.25M +2.1%\nBelow / Long\n42,800 850K -3.9%"

        worker._async_extract_key_section = extract_dom
        with tempfile.TemporaryDirectory() as temp_dir:
            result = asyncio.run(worker._capture_range_viewport_async(
                {"page": FakePage(), "range_code": "24h"},
                Path(temp_dir), None, None, None,
            ))
        self.assertIsNone(result["roi_capture"])
        self.assertIn("Above / Short", result["section"])



class SwingDecisionCoreTests(unittest.TestCase):
    def test_high_quality_early_reversal_is_not_vetoed_by_mixed_daily_context(self):
        plan = {
            "status": "EARLY_ENTRY_READY",
            "plan_quality": "PLAN_VALID",
            "risk_reward_1": 1.6,
            "take_profit_1": 110.0,
            "event_age_15m_bars": 1,
            "max_age_15m_bars": 8,
            "event_candle_closed": True,
            "zone_reaction_confirmed": True,
            "liquidity_sweep_confirmed": True,
            "choch_confirmed": False,
            "flow_supportive": False,
        }
        self.assertEqual(
            APP.daily_reversal_entry_gate_reason("LONG", "MIXED", phase="early", plan=plan),
            "",
        )

    def test_weak_early_watch_does_not_gain_countertrend_entry_permission(self):
        plan = {
            "status": "EARLY_ENTRY_ARMED",
            "plan_quality": "PLAN_VALID",
            "risk_reward_1": 1.5,
            "take_profit_1": 110.0,
            "event_age_15m_bars": 1,
            "max_age_15m_bars": 8,
            "event_candle_closed": True,
            "zone_reaction_confirmed": False,
            "liquidity_sweep_confirmed": False,
            "choch_confirmed": False,
            "flow_supportive": False,
        }
        self.assertEqual(
            APP.daily_reversal_entry_gate_reason("LONG", "MIXED", phase="early", plan=plan),
            "EARLY_REVERSAL_EVIDENCE_INSUFFICIENT",
        )

    def test_confirmed_countertrend_reversal_requires_mtf_and_flow_permission(self):
        plan = {
            "status": "CONFIRMED_ENTRY_WAIT_RETEST",
            "plan_quality": "PLAN_VALID",
            "risk_reward_1": 1.8,
            "take_profit_1": 90.0,
            "event_age_15m_bars": 2,
            "max_age_15m_bars": 8,
            "entry_permission_confirmed": True,
            "flow_supportive": True,
            "structure_1h_state": "BULLISH_HH_HL",
            "structure_4h_state": "MIXED",
        }
        self.assertEqual(
            APP.daily_reversal_entry_gate_reason("LONG", "BEARISH", phase="confirmed", plan=plan),
            "",
        )
        plan["flow_supportive"] = False
        self.assertEqual(
            APP.daily_reversal_entry_gate_reason("LONG", "BEARISH", phase="confirmed", plan=plan),
            "CONFIRMED_REVERSAL_STRUCTURE_FLOW_PERMISSION_NOT_MET",
        )

    def test_daily_turn_warning_does_not_veto_high_quality_intraday_reversal(self):
        plan = {
            "status": "EARLY_ENTRY_READY",
            "plan_quality": "PLAN_VALID",
            "risk_reward_1": 2.0,
            "take_profit_1": 110.0,
            "event_age_15m_bars": 0,
            "max_age_15m_bars": 8,
            "event_candle_closed": True,
            "zone_reaction_confirmed": True,
            "liquidity_sweep_confirmed": True,
            "flow_supportive": True,
        }
        alerts = {"top": {"active": True, "gate_reason": "1D TOP", "state": "DAILY TOP WARNING"}}
        self.assertEqual(
            APP.daily_reversal_entry_gate_reason("LONG", "MIXED", alerts, "early", plan),
            "",
        )
        # Context-only callers still retain the conservative legacy result.
        self.assertEqual(
            APP.daily_reversal_entry_gate_reason("LONG", "MIXED", alerts, "early"),
            "1D TOP",
        )

    def test_dashboard_lane_displays_daily_warning_without_locking_reversal_entry(self):
        snapshot = APP.App._dashboard_side_lane_snapshot(
            "LONG",
            structural={
                "signal": "BULLISH_SPRING_CANDIDATE",
                "entry_readiness": "ENTRY_READY",
                "confirmed": {"trigger": "Wait 1H flow confirmation"},
            },
            candidate={"state": "WAIT"},
            pre_alert={"state": "PRE_REVERSAL_ALERT", "level": 100.0, "score": 75},
            daily_alerts={
                "top": {"active": True, "gate_reason": "1D TOP", "state": "DAILY TOP WARNING"}
            },
        )
        self.assertIn("STRUCTURE", snapshot["state"])
        self.assertNotIn("ENTRY GATE LOCKED", snapshot["state"])
        self.assertIn("DAILY CONTEXT WARNING", snapshot["alert"])

    def test_swing_manager_holds_warning_and_only_tightens_long_stop(self):
        result = APP.evaluate_swing_position_management(
            "LONG", entry_price=100, current_price=130, hard_stop=90, atr_1h=10,
            structure_1h="BULLISH_HH_HL", structure_4h="BULLISH_HH_HL",
            last_confirmed_swing_low=120, trailing_stop=95,
            opposing_reversal_candidate=True,
        )
        self.assertEqual(result["state"], "HOLD_REVERSAL_WARNING")
        self.assertTrue(result["stop_tightened"])
        self.assertAlmostEqual(result["protective_stop"], 118.0)
        self.assertGreaterEqual(result["protective_stop"], 95.0)

    def test_swing_manager_exits_only_after_opposing_1h_structure_and_flow_confirm(self):
        waiting = APP.evaluate_swing_position_management(
            "LONG", entry_price=100, current_price=110, hard_stop=90, atr_1h=5,
            structure_1h="BEARISH_LH_LL", structure_4h="BULLISH_HH_HL",
            opposing_reversal_confirmed=True, opposing_flow_supportive=False,
        )
        self.assertEqual(waiting["state"], "HOLD_REVERSAL_WARNING")
        exited = APP.evaluate_swing_position_management(
            "LONG", entry_price=100, current_price=110, hard_stop=90, atr_1h=5,
            structure_1h="BEARISH_LH_LL", structure_4h="BULLISH_HH_HL",
            opposing_reversal_confirmed=True, opposing_flow_supportive=True,
        )
        self.assertEqual(exited["state"], "EXIT_REVERSAL_CONFIRMED")
        choch_exit = APP.evaluate_swing_position_management(
            "LONG", entry_price=100, current_price=110, hard_stop=90, atr_1h=5,
            structure_1h="BEARISH_CHOCH", structure_4h="BULLISH_HH_HL",
            opposing_reversal_confirmed=True, opposing_flow_supportive=True,
        )
        self.assertEqual(choch_exit["state"], "EXIT_REVERSAL_CONFIRMED")

    def test_breakout_lifecycle_can_be_scoped_per_timeframe(self):
        def candles(count, breakout=False):
            rows = []
            for index in range(count):
                row = {
                    "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                    "volume": 100.0, "close_time_ms": (index + 1) * 900000,
                }
                rows.append(row)
            if breakout:
                rows[-1] = {
                    "open": 100.0, "high": 105.0, "low": 99.5, "close": 104.5,
                    "volume": 180.0, "close_time_ms": count * 900000,
                }
            return rows

        c15 = candles(60, breakout=True)
        c1h = candles(60, breakout=True)
        c4h = candles(60, breakout=False)
        c1d = candles(40, breakout=False)
        args = (c15, c1h, c4h, c1d, 104.5, {}, {})
        result_15m = APP.BTCAnalysisEngine._build_breakout_lifecycle(
            *args, timeframe_filter="15m"
        )
        result_1h = APP.BTCAnalysisEngine._build_breakout_lifecycle(
            *args, timeframe_filter="1h"
        )
        self.assertEqual(result_15m["timeframe"], "15m")
        self.assertEqual(result_1h["timeframe"], "1h")
        self.assertEqual(result_15m["state"], "EARLY_BREAKOUT")
        self.assertEqual(result_1h["state"], "EARLY_BREAKOUT")



class BreakoutEntryEngineTests(unittest.TestCase):
    @staticmethod
    def _ohlc_context(price=103.0, live_valid=True):
        candle = {
            "open": 102.0, "high": 103.5, "low": 101.5, "close": 103.0,
            "volume": 100.0, "close_time_ms": 900000,
        }
        candles = [dict(candle) for _ in range(60)]
        return {
            "status": "READY",
            "price_sync": {
                "execution_price": price,
                "live_quote_valid": live_valid,
                "execution_price_source": "BINANCE_USDM_TICKER",
            },
            "timeframes": {
                "15m": {"candles": candles},
                "1h": {"candles": candles},
                "4h": {"candles": candles},
            },
        }

    @staticmethod
    def _lifecycle(state, *, retest=False, age=0, spot=True, futures=False):
        return {
            "state": state, "direction": "BULLISH", "timeframe": "15m",
            "event_age_bars": age, "breakout_time_ms": 900000,
            "score": 78, "volume_ratio": 1.55,
            "breakout_level": 100.0, "trigger": 101.0,
            "invalidation": 99.0, "event_extreme": 102.0,
            "retest_detected": retest, "live_retest_hold": retest,
            "flow_support": {
                "spot": spot, "futures": futures,
                "spot_aligned_votes": 2 if spot else 0,
                "futures_aligned_votes": 2 if futures else 0,
                "spot_opposed_votes": 0, "futures_opposed_votes": 0,
            },
        }

    def _run_engine(self, lifecycle, *, price=103.0, live_valid=True, daily="BEARISH"):
        engine = APP.BTCAnalysisEngine
        original_structure = engine.__dict__["_market_structure"]
        original_atr = engine.__dict__["_atr"]
        engine._market_structure = staticmethod(
            lambda _candles: {"state": "BULLISH_HH_HL", "atr": 10.0}
        )
        engine._atr = staticmethod(lambda _candles: 10.0)
        try:
            return engine._build_breakout_entry_plans(
                {"15m": lifecycle}, self._ohlc_context(price, live_valid),
                {
                    "nearest_short_zones": [
                        {"min_price": 110.0, "max_price": 111.0},
                        {"min_price": 120.0, "max_price": 121.0},
                    ],
                    "nearest_long_zones": [],
                },
                daily_bias=daily,
            )
        finally:
            engine._market_structure = original_structure
            engine._atr = original_atr

    def test_early_breakout_entry_requires_closed_breakout_flow_volume_and_live_rr(self):
        result = self._run_engine(self._lifecycle("EARLY_BREAKOUT"))
        plan = result["early"]
        self.assertEqual(plan["status"], "EARLY_BREAKOUT_ENTRY_READY")
        self.assertEqual(plan["entry"], 103.0)
        self.assertEqual(plan["stop_loss"], 99.0)
        self.assertGreaterEqual(plan["risk_reward_1"], 1.5)
        self.assertEqual(plan["daily_priority_penalty"], 8)
        self.assertTrue(plan["daily_entry_permission"])

    def test_confirmed_breakout_requires_retest_both_flows_and_mtf(self):
        result = self._run_engine(
            self._lifecycle("RETEST_HOLD_CONTINUATION", retest=True, age=1, spot=True, futures=True)
        )
        self.assertEqual(result["confirmed"]["status"], "CONFIRMED_BREAKOUT_ENTRY_READY")
        self.assertTrue(result["confirmed"]["structure_flow_permission"])

    def test_no_retest_continuation_requires_follow_through_and_both_flows(self):
        result = self._run_engine(
            self._lifecycle("BREAKOUT_CONTINUATION", retest=False, age=1, spot=True, futures=True)
        )
        self.assertEqual(
            result["no_retest"]["status"],
            "NO_RETEST_CONTINUATION_ENTRY_READY",
        )

    def test_breakout_engine_does_not_chase_overextended_price(self):
        result = self._run_engine(self._lifecycle("EARLY_BREAKOUT"), price=110.0)
        self.assertNotEqual(result["early"]["status"], "EARLY_BREAKOUT_ENTRY_READY")
        self.assertIn("WAIT", result["early"]["entry_readiness"])

    def test_breakout_entry_waits_for_fresh_binance_ticker(self):
        result = self._run_engine(
            self._lifecycle("EARLY_BREAKOUT"), price=103.0, live_valid=False
        )
        self.assertEqual(result["early"]["status"], "WAIT_LIVE_PRICE")

    def test_breakout_ready_plans_are_rendered_in_entry_dashboard(self):
        report = {
            "reversal_setups": {
                "breakout_entry_plans": {
                    "early": {
                        "status": "EARLY_BREAKOUT_ENTRY_READY",
                        "daily_entry_permission": True,
                        "side": "LONG", "direction": "BULLISH",
                        "timeframe": "15m", "entry": 103.0,
                        "stop_loss": 99.0, "take_profit_1": 110.0,
                        "take_profit_2": 120.0, "risk_reward_1": 1.75,
                        "reason": "test breakout plan",
                    },
                },
            },
        }
        snapshot = APP.App._dashboard_entry_trade_snapshot(report)
        self.assertTrue(snapshot["has_entry"])
        self.assertIn("EARLY BREAKOUT", snapshot["title"])
        self.assertIn("103.0", snapshot["levels"])

    def test_breakout_entry_prefers_15m_when_qualified_timeframes_share_close_time(self):
        engine = APP.BTCAnalysisEngine
        original_structure = engine.__dict__["_market_structure"]
        original_atr = engine.__dict__["_atr"]
        engine._market_structure = staticmethod(
            lambda _candles: {"state": "BULLISH_HH_HL", "atr": 10.0}
        )
        engine._atr = staticmethod(lambda _candles: 10.0)
        try:
            lifecycle_15m = self._lifecycle("EARLY_BREAKOUT")
            lifecycle_1h = self._lifecycle("EARLY_BREAKOUT")
            lifecycle_15m["breakout_time_ms"] = 900000
            lifecycle_1h["breakout_time_ms"] = 900000
            result = engine._build_breakout_entry_plans(
                {"15m": lifecycle_15m, "1h": lifecycle_1h},
                self._ohlc_context(),
                {
                    "nearest_short_zones": [
                        {"min_price": 110.0, "max_price": 111.0},
                        {"min_price": 120.0, "max_price": 121.0},
                    ],
                    "nearest_long_zones": [],
                },
                daily_bias="BULLISH",
            )
        finally:
            engine._market_structure = original_structure
            engine._atr = original_atr
        self.assertEqual(result["selected_timeframe"], "15m")
        self.assertEqual(result["early"]["timeframe"], "15m")


class SwingPositionPersistenceTests(unittest.TestCase):
    def test_active_position_requires_correct_side_and_hard_stop(self):
        long_position = APP.validate_active_swing_position({
            "side": "LONG", "entry_price": 100, "hard_stop": 90,
        })
        self.assertEqual(long_position["side"], "LONG")
        self.assertEqual(long_position["status"], "OPEN")
        with self.assertRaisesRegex(ValueError, "LONG"):
            APP.validate_active_swing_position({
                "side": "LONG", "entry_price": 100, "hard_stop": 105,
            })
        with self.assertRaisesRegex(ValueError, "SHORT"):
            APP.validate_active_swing_position({
                "side": "SHORT", "entry_price": 100, "hard_stop": 95,
            })

    def test_position_save_load_and_manual_close_archive(self):
        with tempfile.TemporaryDirectory() as temp:
            position_path = Path(temp) / "active.json"
            history_path = Path(temp) / "history.jsonl"
            saved = APP.save_active_swing_position({
                "side": "SHORT", "entry_price": 100, "hard_stop": 110,
            }, path=position_path)
            self.assertEqual(saved["status"], "OPEN")
            loaded = APP.load_active_swing_position(position_path)
            self.assertEqual(loaded["side"], "SHORT")
            closed = APP.close_active_swing_position(
                "USER_CONFIRMED_ACTUAL_CLOSE",
                path=position_path, history_path=history_path,
            )
            self.assertEqual(closed["status"], "CLOSED")
            self.assertEqual(closed["close_reason"], "USER_CONFIRMED_ACTUAL_CLOSE")
            self.assertFalse(position_path.exists())
            history = history_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(history), 1)
            self.assertIn('"status": "CLOSED"', history[0])

    def test_position_manager_tightens_stop_and_keeps_position_open(self):
        result = APP.advance_active_swing_position(
            {
                "side": "LONG", "entry_price": 100, "hard_stop": 90,
                "trailing_stop": 95, "status": "OPEN",
            },
            current_price=130, atr_1h=10,
            structure_1h="BULLISH_HH_HL", structure_4h="BULLISH_HH_HL",
            last_confirmed_swing_low=120,
            opposing_reversal_candidate=True,
        )
        self.assertEqual(result["state"], "HOLD_REVERSAL_WARNING")
        self.assertEqual(result["position"]["status"], "OPEN")
        self.assertAlmostEqual(result["position"]["trailing_stop"], 118.0)
        self.assertFalse(result["position"]["exit_review_required"])

    def test_confirmed_reversal_requests_review_but_never_auto_closes_position(self):
        result = APP.advance_active_swing_position(
            {
                "side": "LONG", "entry_price": 100, "hard_stop": 90,
                "trailing_stop": 95, "status": "OPEN",
            },
            current_price=110, atr_1h=5,
            structure_1h="BEARISH_LH_LL", structure_4h="BULLISH_HH_HL",
            opposing_reversal_candidate=True,
            opposing_reversal_confirmed=True,
            opposing_flow_supportive=True,
        )
        self.assertEqual(result["state"], "EXIT_REVERSAL_CONFIRMED")
        self.assertTrue(result["position"]["exit_review_required"])
        self.assertEqual(result["position"]["status"], "OPEN")

    def test_stop_breach_requires_manual_close_confirmation(self):
        result = APP.advance_active_swing_position(
            {
                "side": "SHORT", "entry_price": 100, "hard_stop": 110,
                "trailing_stop": 108, "status": "OPEN",
            },
            current_price=109, atr_1h=5,
            structure_1h="BEARISH_LH_LL", structure_4h="BEARISH_LH_LL",
        )
        self.assertEqual(result["state"], "STOP_EXIT")
        self.assertTrue(result["position"]["exit_review_required"])
        self.assertEqual(result["position"]["status"], "OPEN")




class EntryDecisionOrchestratorTests(unittest.TestCase):
    @staticmethod
    def _plan(side="LONG", *, entry=100, stop=95, target=112, rr=2.4, score=50):
        direction = "BULLISH" if side == "LONG" else "BEARISH"
        return {
            "status": "EARLY_ENTRY_READY",
            "side": side,
            "direction": direction,
            "plan_quality": "PLAN_VALID",
            "entry": entry,
            "entry_min": entry,
            "entry_max": entry,
            "stop_loss": stop,
            "take_profit_1": target,
            "risk_reward_1": rr,
            "score": score,
            "daily_entry_permission": True,
        }

    def test_resolver_selects_only_one_same_direction_entry(self):
        early = self._plan("LONG", entry=100, stop=95, target=112, rr=2.4, score=80)
        confirmed = dict(early, status="CONFIRMED_ENTRY_READY", entry=103, entry_min=103,
                         entry_max=103, take_profit_1=114, risk_reward_1=1.3, score=40)
        decision = APP.resolve_trade_entry_candidates(
            {},
            {"LONG": {
                "daily_entry_permission": True,
                "early": early,
                "confirmed": confirmed,
            }},
        )
        self.assertEqual(decision["state"], "ENTRY_READY")
        self.assertEqual(decision["candidate_count"], 2)
        self.assertEqual(decision["selected"]["source_code"], "REVERSAL_EARLY")
        self.assertEqual(len(decision["candidates"]), 2)

    def test_resolver_blocks_opposing_long_and_short_ready_plans(self):
        long_plan = self._plan("LONG", entry=100, stop=95, target=112, rr=2.4)
        short_plan = self._plan("SHORT", entry=100, stop=105, target=88, rr=2.4)
        decision = APP.resolve_trade_entry_candidates(
            {},
            {
                "LONG": {"daily_entry_permission": True, "early": long_plan},
                "SHORT": {"daily_entry_permission": True, "early": short_plan},
            },
        )
        self.assertEqual(decision["state"], "OPPOSING_ENTRY_CONFLICT")
        self.assertIsNone(decision["selected"])
        self.assertIsNone(decision["side"])

    def test_resolver_rejects_entry_below_minimum_executable_rr(self):
        plan = self._plan("LONG", entry=100, stop=95, target=105, rr=1.0)
        decision = APP.resolve_trade_entry_candidates(
            {},
            {"LONG": {"daily_entry_permission": True, "early": plan}},
        )
        self.assertEqual(decision["state"], "WAIT_NO_VALID_ENTRY")
        self.assertIn("RR_BELOW_MINIMUM", [x["reason"] for x in decision["rejected"]])

    def test_resolver_respects_phase_level_entry_permission(self):
        plan = self._plan("LONG")
        plan["daily_entry_permission"] = False
        decision = APP.resolve_trade_entry_candidates(
            {},
            {"LONG": {"daily_entry_permission": True, "early": plan}},
        )
        self.assertEqual(decision["state"], "WAIT_NO_VALID_ENTRY")
        self.assertIn("ENTRY_PERMISSION_BLOCKED", [x["reason"] for x in decision["rejected"]])

    def test_dashboard_blocks_conflicting_ready_directions(self):
        long_plan = self._plan("LONG")
        short_plan = self._plan("SHORT", entry=100, stop=105, target=88, rr=2.4)
        report = {
            "reversal_setups": {
                "LONG": {"daily_entry_permission": True, "early": long_plan},
                "SHORT": {"daily_entry_permission": True, "early": short_plan},
            },
        }
        snapshot = APP.App._dashboard_entry_trade_snapshot(report)
        self.assertFalse(snapshot["has_entry"])
        self.assertEqual(snapshot["title"], "ENTRY CONFLICT · WAIT")
        self.assertIn("BOTH BLOCKED", snapshot["state"])




class ReplaySignalGapAndCoverageTests(unittest.TestCase):
    def test_reversal_signal_gap_is_retained_until_fourth_missing_bar(self):
        prior_lanes = {
            "early_state": "EARLY_ENTRY_WAIT_LIVE_PRICE",
            "confirmed_state": "CONFIRMED_ENTRY_WAIT_LIVE_PRICE",
            "early_terminal": False,
            "confirmed_terminal": False,
        }
        prior_plans = {
            "early": {"stop_loss": 95.0, "take_profit_1": 110.0},
            "confirmed": {"stop_loss": 94.0, "take_profit_1": 112.0},
        }
        candle = {"high": 104.0, "low": 98.0}
        for missing in range(3):
            result = APP.HistoricalReplayEngine._advance_reversal_setup_signal_gap(
                "LONG", missing, prior_lanes, prior_plans, candle
            )
            self.assertEqual(result["state"], "SETUP_ACTIVE")
            self.assertIsNone(result["terminal_outcome"])
            prior_lanes = result["lanes"]
        final = APP.HistoricalReplayEngine._advance_reversal_setup_signal_gap(
            "LONG", 3, prior_lanes, prior_plans, candle
        )
        self.assertEqual(final["state"], "SETUP_CLOSED")
        self.assertEqual(final["terminal_outcome"], "SIGNAL_LOST_TIMEOUT")
        self.assertTrue(final["lanes"]["early_terminal"])
        self.assertTrue(final["lanes"]["confirmed_terminal"])

    def test_reversal_signal_gap_uses_ohlc_for_stop_and_target(self):
        stop = APP.HistoricalReplayEngine._reversal_gap_lane_outcome(
            "LONG", {"stop_loss": 95.0, "take_profit_1": 110.0},
            {"high": 102.0, "low": 94.0},
        )
        target = APP.HistoricalReplayEngine._reversal_gap_lane_outcome(
            "SHORT", {"stop_loss": 105.0, "take_profit_1": 90.0},
            {"high": 104.0, "low": 89.0},
        )
        ambiguous = APP.HistoricalReplayEngine._reversal_gap_lane_outcome(
            "LONG", {"stop_loss": 95.0, "take_profit_1": 110.0},
            {"high": 111.0, "low": 94.0},
        )
        stop_without_target = APP.HistoricalReplayEngine._reversal_gap_lane_outcome(
            "LONG", {"stop_loss": 95.0, "take_profit_1": None},
            {"high": 102.0, "low": 94.0},
        )
        self.assertEqual(stop["state"], "INVALIDATED")
        self.assertEqual(stop_without_target["state"], "INVALIDATED")
        self.assertEqual(target["state"], "TARGET_REACHED_BEFORE_ENTRY")
        self.assertEqual(ambiguous["state"], "AMBIGUOUS_OHLC_STOP_AND_TARGET")
        self.assertFalse(ambiguous["terminal"])

    def test_replay_counts_trend_breakout_and_reversal_structural_candidates(self):
        count = APP.HistoricalReplayEngine._replay_structural_candidate_count(
            {"status": "WAIT_LIQUIDITY_TARGET"},
            {
                "LONG": {
                    "early": {"structural_status": "EARLY_ENTRY_READY"},
                    "confirmed": {"structural_status": "WAIT_RETEST"},
                },
            },
            {
                "early": {"replay_structural_ready": True},
                "confirmed": {"replay_structural_ready": False},
                "no_retest": {"replay_structural_ready": True},
            },
        )
        self.assertEqual(count, 4)

    def test_target_before_entry_same_15m_bar_is_ambiguous(self):
        same_bar = APP.audit_target_before_entry(
            "LONG", 110.0,
            [{"high": 111.0, "low": 99.0, "close_time_ms": 900}],
            entry_ready=True, entry_candle_offset=0,
        )
        self.assertFalse(same_bar["target_touched_before_entry"])
        self.assertEqual(same_bar["state"], "AMBIGUOUS_TARGET_AND_ENTRY_SAME_15M_CANDLE")
        self.assertEqual(same_bar["classification"], "SAME_CANDLE_ORDER_UNKNOWN")

        prior_bar = APP.audit_target_before_entry(
            "LONG", 110.0,
            [
                {"high": 111.0, "low": 100.0, "close_time_ms": 899},
                {"high": 109.0, "low": 100.0, "close_time_ms": 900},
            ],
            entry_ready=True, entry_candle_offset=1,
        )
        self.assertTrue(prior_bar["target_touched_before_entry"])
        self.assertEqual(prior_bar["classification"], "TARGET_BEFORE_ENTRY_CONFIRMED")
        self.assertEqual(prior_bar["candle_offset"], 0)


    def _run_early_target_1m_audit(self, minute_rows, *, side="LONG",
                                   target=110.0, entry_min=100.0, entry_max=101.0,
                                   audit_snapshot_time=None):
        target_close_ms = (1_800_000_000_000 // (15 * 60_000) + 1) * (15 * 60_000) - 1
        target_close_utc = datetime.fromtimestamp(target_close_ms / 1000.0, timezone.utc).isoformat()
        case = {
            "setup_id": "EARLY-1M-TEST",
            "direction": side,
            "ready_time_utc": "2026-12-01T10:00:00+00:00",
            "target_audit_time_utc": audit_snapshot_time or target_close_utc,
            "entry_min_at_target_audit": entry_min,
            "entry_max_at_target_audit": entry_max,
            "tp1_at_target_audit": target,
            "target_before_entry_audit": {
                "classification": "SAME_CANDLE_ORDER_UNKNOWN",
                "target": target,
                "candle_close_time_ms": target_close_ms,
            },
        }
        summary = APP.HistoricalReplayEngine._audit_early_reversal_target_order_1m(
            {"early_ready_target_before_entry_cases": [case]},
            minute_rows,
            execution_window_end_ms=target_close_ms,
        )
        return case["target_before_entry_1m_audit"], summary, case, target_close_ms

    @staticmethod
    def _one_minute_candle(close_ms, *, high, low, open_price=None, close_price=None):
        open_price = float((high + low) / 2 if open_price is None else open_price)
        close_price = float(open_price if close_price is None else close_price)
        return {
            "open_time_ms": close_ms - 59_999,
            "close_time_ms": close_ms,
            "open": open_price, "high": float(high), "low": float(low), "close": close_price,
        }

    def _target_bar_minutes(self, target_close_ms, touches):
        start = target_close_ms - 14 * 60_000
        rows = []
        for index in range(15):
            high, low = touches.get(index, (105.0, 102.0))
            rows.append(self._one_minute_candle(
                start + index * 60_000, high=high, low=low,
            ))
        return rows

    def test_early_reversal_1m_audit_orders_target_before_entry_in_same_15m_candle(self):
        target_close_ms = (1_800_000_000_000 // (15 * 60_000) + 1) * (15 * 60_000) - 1
        rows = self._target_bar_minutes(target_close_ms, {
            2: (111.0, 102.0),   # TP1 first
            7: (105.0, 100.5),   # Entry zone later
        })
        audit, summary, _, _ = self._run_early_target_1m_audit(rows)
        self.assertEqual(audit["classification"], "TARGET_BEFORE_ENTRY_CONFIRMED_1M")
        self.assertEqual(summary["target_before_entry_confirmed_count"], 1)
        self.assertEqual(summary["status"], "READY")
        self.assertFalse(audit["verified_fill"])

    def test_early_reversal_1m_audit_orders_entry_before_target_in_same_15m_candle(self):
        target_close_ms = (1_800_000_000_000 // (15 * 60_000) + 1) * (15 * 60_000) - 1
        rows = self._target_bar_minutes(target_close_ms, {
            1: (105.0, 100.5),   # Entry zone first
            8: (111.0, 102.0),   # TP1 later
        })
        audit, summary, _, _ = self._run_early_target_1m_audit(rows)
        self.assertEqual(audit["classification"], "ENTRY_BEFORE_TARGET_CONFIRMED_1M")
        self.assertEqual(summary["entry_before_target_confirmed_count"], 1)
        self.assertTrue(audit["entry_zone_touched_before_target"])
        self.assertFalse(audit["verified_fill"])

    def test_early_reversal_1m_audit_keeps_same_minute_order_ambiguous(self):
        target_close_ms = (1_800_000_000_000 // (15 * 60_000) + 1) * (15 * 60_000) - 1
        rows = self._target_bar_minutes(target_close_ms, {
            3: (111.0, 100.5),   # Both in the same 1m candle
        })
        audit, summary, _, _ = self._run_early_target_1m_audit(rows)
        self.assertEqual(audit["classification"], "SAME_1M_CANDLE_ORDER_UNKNOWN")
        self.assertEqual(summary["same_1m_candle_ambiguous_count"], 1)
        self.assertEqual(summary["status"], "READY")

    def test_early_reversal_1m_audit_stops_at_first_missing_minute(self):
        target_close_ms = (1_800_000_000_000 // (15 * 60_000) + 1) * (15 * 60_000) - 1
        rows = self._target_bar_minutes(target_close_ms, {
            5: (111.0, 100.5),
        })
        rows = [row for row in rows if row["close_time_ms"] != target_close_ms - 10 * 60_000]
        audit, summary, _, _ = self._run_early_target_1m_audit(rows)
        self.assertEqual(audit["classification"], "MINUTE_DATA_GAP_UNKNOWN")
        self.assertEqual(summary["unknown_or_unresolved_count"], 1)
        self.assertEqual(summary["status"], "PARTIAL")

    def test_early_reversal_1m_audit_does_not_use_minutes_after_target_15m_candle(self):
        target_close_ms = (1_800_000_000_000 // (15 * 60_000) + 1) * (15 * 60_000) - 1
        rows = self._target_bar_minutes(target_close_ms, {})
        rows.append(self._one_minute_candle(
            target_close_ms + 60_000, high=111.0, low=100.5,
        ))
        audit, summary, _, _ = self._run_early_target_1m_audit(rows)
        self.assertEqual(audit["classification"], "ONE_MINUTE_15M_TARGET_MISMATCH")
        self.assertEqual(summary["unknown_or_unresolved_count"], 1)

    def test_early_reversal_1m_audit_uses_short_side_entry_and_target_directions(self):
        target_close_ms = (1_800_000_000_000 // (15 * 60_000) + 1) * (15 * 60_000) - 1
        rows = self._target_bar_minutes(target_close_ms, {
            2: (100.5, 95.0),   # Short Entry zone first
            6: (99.5, 89.0),    # Short TP1 later
        })
        audit, summary, _, _ = self._run_early_target_1m_audit(
            rows, side="SHORT", target=90.0, entry_min=99.0, entry_max=100.0,
        )
        self.assertEqual(audit["classification"], "ENTRY_BEFORE_TARGET_CONFIRMED_1M")
        self.assertEqual(summary["entry_before_target_confirmed_count"], 1)

    def test_reversal_target_audit_uses_ambiguous_event_snapshot_not_first_ready_snapshot(self):
        ready_time = "2026-11-23T13:29:59.999+00:00"
        ambiguous_time = "2026-11-23T13:59:59.999+00:00"
        target_close_ms = 1795442399999
        audit = {
            "target_touched_before_entry": False,
            "state": "AMBIGUOUS_TARGET_AND_ENTRY_SAME_15M_CANDLE",
            "classification": "SAME_CANDLE_ORDER_UNKNOWN",
            "target": 61448.8,
            "source": "CLOSED_15M_HIGH_LOW_SAME_ENTRY_CANDLE",
            "candle_close_time_ms": target_close_ms,
        }
        events = [
            {
                "event_type": "REVERSAL_SETUP", "time_utc": ready_time,
                "price": 61317.3, "direction": "LONG", "setup_id": "LONG-SNAPSHOT-TEST",
                "state": "SETUP_ACTIVE", "early_state": "EARLY_ENTRY_WAIT_LIVE_PRICE",
                "early_structural_state": "EARLY_ENTRY_READY",
                "early_entry_min": 61103.23, "early_entry_max": 61133.28,
                "early_take_profit_1": None, "early_stop_loss": 61029.26,
                "early_terminal": False, "confirmed_terminal": False,
            },
            {
                "event_type": "REVERSAL_SETUP", "time_utc": ambiguous_time,
                "price": 63833.3, "direction": "LONG", "setup_id": "LONG-SNAPSHOT-TEST",
                "state": "SETUP_ACTIVE", "early_state": "EARLY_ENTRY_WAIT_LIVE_PRICE",
                "early_structural_state": "EARLY_ENTRY_READY",
                "early_entry_min": 61101.2, "early_entry_max": 61165.77,
                "early_take_profit_1": 61448.8, "early_stop_loss": 60981.55,
                "early_target_before_entry_audit": audit,
                "early_terminal": False, "confirmed_terminal": False,
            },
            {
                "event_type": "REVERSAL_SETUP", "time_utc": "2026-11-23T14:14:59.999+00:00",
                "price": 63472.4, "direction": "LONG", "setup_id": "LONG-SNAPSHOT-TEST",
                "state": "SETUP_ACTIVE", "early_state": "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY",
                "early_structural_state": "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY",
                "early_target_before_entry_audit": {
                    "target_touched_before_entry": True, "state": "TARGET_REACHED_BEFORE_ENTRY",
                    "classification": "TARGET_BEFORE_ENTRY_CONFIRMED", "target": 61448.8,
                    "source": "CLOSED_15M_HIGH_LOW", "candle_close_time_ms": target_close_ms,
                },
                "early_terminal": True, "confirmed_terminal": False,
            },
        ]
        summary = APP.HistoricalReplayEngine._summarize_reversal_setup_events(events)
        case = summary["early_ready_target_before_entry_cases"][0]
        self.assertEqual(case["ready_time_utc"], ready_time)
        self.assertEqual(case["target_audit_time_utc"], ambiguous_time)
        self.assertEqual(case["entry_min_at_target_audit"], 61101.2)
        self.assertEqual(case["entry_max_at_target_audit"], 61165.77)
        self.assertEqual(case["tp1_at_target_audit"], 61448.8)
        self.assertEqual(case["stop_at_target_audit"], 60981.55)

        # End-to-end regression: first-ready snapshot had no TP1, but the
        # ambiguous event snapshot carries the correct frozen Entry zone and TP1.
        minute_rows = self._target_bar_minutes(target_close_ms, {
            2: (61460.0, 61200.0),  # TP1 first
            7: (61200.0, 61120.0),  # the event-specific Entry zone later
        })
        one_minute_audit = APP.HistoricalReplayEngine._audit_early_reversal_target_order_1m(
            summary, minute_rows, execution_window_end_ms=target_close_ms,
        )
        case_after_audit = summary["early_ready_target_before_entry_cases"][0]
        self.assertEqual(
            case_after_audit["target_before_entry_1m_audit"]["classification"],
            "TARGET_BEFORE_ENTRY_CONFIRMED_1M",
        )
        self.assertEqual(one_minute_audit["target_before_entry_confirmed_count"], 1)

    def test_ready_lane_target_is_counted_even_when_setup_terminal_is_mixed(self):
        audit = {
            "target_touched_before_entry": True,
            "state": "TARGET_REACHED_BEFORE_ENTRY",
            "classification": "TARGET_DURING_SIGNAL_GAP_BEFORE_ENTRY",
            "target": 110.0,
            "source": "CLOSED_15M_HIGH_LOW_DURING_SIGNAL_GAP",
            "observed_price": 111.0,
            "candle_close_time_ms": 900,
        }
        events = [
            {
                "event_type": "REVERSAL_SETUP", "time_utc": "2026-12-01T10:00:00+00:00",
                "price": 105.0, "direction": "LONG", "setup_id": "LONG-TEST-1",
                "state": "SETUP_ACTIVE",
                "early_state": "EARLY_ENTRY_WAIT_LIVE_PRICE",
                "confirmed_state": "WAIT_CONFIRMATION",
                "early_structural_state": "EARLY_ENTRY_READY",
                "confirmed_structural_state": "WAIT_CONFIRMATION",
                "early_entry_min": 100.0, "early_entry_max": 101.0,
                "early_take_profit_1": 110.0, "early_stop_loss": 95.0,
                "early_terminal": False, "confirmed_terminal": False,
            },
            {
                "event_type": "REVERSAL_SETUP", "time_utc": "2026-12-01T10:30:00+00:00",
                "price": 111.0, "direction": "LONG", "setup_id": "LONG-TEST-1",
                "state": "SETUP_CLOSED",
                "early_state": "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY",
                "confirmed_state": "CONFIRMED_ENTRY_EXPIRED",
                "early_structural_state": "EARLY_ENTRY_READY",
                "confirmed_structural_state": "CONFIRMED_ENTRY_EXPIRED",
                "early_terminal": True, "confirmed_terminal": True,
                "terminal_outcome": "BOTH_LANES_TERMINAL",
                "early_target_before_entry_audit": audit,
            },
        ]
        summary = APP.HistoricalReplayEngine._summarize_reversal_setup_events(events)
        self.assertEqual(summary["terminal_outcomes"], {"BOTH_LANES_TERMINAL": 1})
        self.assertEqual(summary["early_ready_target_before_entry_instances"], 1)
        self.assertEqual(summary["confirmed_ready_target_before_entry_instances"], 0)
        case = summary["early_ready_target_before_entry_cases"][0]
        self.assertEqual(case["interpretation"], "OHLC_CONFIRMS_TARGET_BEFORE_ENTRY")
        self.assertEqual(case["target_before_entry_audit"]["candle_close_time_ms"], 900)

    def test_ambiguous_early_target_1m_cohort_includes_invalidated_and_expired_setups(self):
        first_close_ms = (1_800_000_000_000 // (15 * 60_000) + 1) * (15 * 60_000) - 1
        second_close_ms = first_close_ms + 15 * 60_000

        def stamp(close_ms):
            return datetime.fromtimestamp(
                close_ms / 1000.0, timezone.utc,
            ).isoformat(timespec="milliseconds")

        events = []
        for setup_id, final_state, close_ms, terminal_outcome in (
            ("LONG-0104", "EARLY_ENTRY_INVALIDATED", first_close_ms, "INVALIDATED"),
            ("LONG-0121", "EARLY_ENTRY_EXPIRED", second_close_ms, "EXPIRED"),
        ):
            ambiguous_audit = {
                "target_touched_before_entry": False,
                "state": "AMBIGUOUS_TARGET_AND_ENTRY_SAME_15M_CANDLE",
                "classification": "SAME_CANDLE_ORDER_UNKNOWN",
                "target": 110.0,
                "source": "CLOSED_15M_HIGH_LOW_SAME_ENTRY_CANDLE",
                "candle_close_time_ms": close_ms,
            }
            ready_time = stamp(close_ms - 30 * 60_000)
            audit_time = stamp(close_ms)
            common = {
                "event_type": "REVERSAL_SETUP",
                "direction": "LONG",
                "setup_id": setup_id,
                "signal": "BULLISH_SPRING_CANDIDATE",
                "level": 105.0,
                "early_entry_min": 100.0,
                "early_entry_max": 101.0,
                "early_take_profit_1": 110.0,
                "early_stop_loss": 95.0,
                "early_terminal": False,
                "confirmed_terminal": False,
                "state": "SETUP_ACTIVE",
            }
            events.append({
                **common,
                "time_utc": ready_time,
                "price": 105.0,
                "early_state": "EARLY_ENTRY_WAIT_LIVE_PRICE",
                "early_structural_state": "EARLY_ENTRY_READY",
            })
            events.append({
                **common,
                "time_utc": audit_time,
                "price": 105.0,
                "early_state": "EARLY_ENTRY_WAIT_LIVE_PRICE",
                "early_structural_state": "EARLY_ENTRY_READY",
                "early_target_before_entry_audit": ambiguous_audit,
            })
            events.append({
                "event_type": "REVERSAL_SETUP",
                "time_utc": stamp(close_ms + 15 * 60_000),
                "price": 106.0,
                "direction": "LONG",
                "setup_id": setup_id,
                "state": "SETUP_CLOSED",
                "early_state": final_state,
                "early_structural_state": final_state,
                "early_terminal": True,
                "confirmed_terminal": False,
                "terminal_outcome": terminal_outcome,
            })

        summary = APP.HistoricalReplayEngine._summarize_reversal_setup_events(events)
        candidates = summary["early_ready_ambiguous_target_1m_cases"]
        self.assertEqual(
            {item["setup_id"] for item in candidates},
            {"LONG-0104", "LONG-0121"},
        )
        self.assertEqual(
            {item["final_lane_state"] for item in candidates},
            {"EARLY_ENTRY_INVALIDATED", "EARLY_ENTRY_EXPIRED"},
        )
        # Keep the final target-before-entry lifecycle count separate from
        # the broader cohort that needs same-15M-candle ordering analysis.
        self.assertEqual(summary["early_ready_target_before_entry_instances"], 0)

        first_minutes = self._target_bar_minutes(first_close_ms, {
            2: (111.0, 102.0),  # LONG-0104: TP1 first
            7: (105.0, 100.5),  # Entry zone later
        })
        second_minutes = self._target_bar_minutes(second_close_ms, {
            2: (105.0, 100.5),  # LONG-0121: Entry zone first
            7: (111.0, 102.0),  # TP1 later
        })
        audit_summary = APP.HistoricalReplayEngine._audit_early_reversal_target_order_1m(
            summary,
            first_minutes + second_minutes,
            execution_window_end_ms=second_close_ms,
        )
        self.assertEqual(audit_summary["candidate_count"], 2)
        self.assertEqual(audit_summary["audited_count"], 2)
        self.assertEqual(
            audit_summary["outcome_counts"],
            {
                "ENTRY_BEFORE_TARGET_CONFIRMED_1M": 1,
                "TARGET_BEFORE_ENTRY_CONFIRMED_1M": 1,
            },
        )

    def test_reversal_gap_persists_target_before_entry_ohlc_evidence(self):
        prior_lanes = {
            "early_state": "EARLY_ENTRY_WAIT_LIVE_PRICE",
            "confirmed_state": "CONFIRMED_ENTRY_WAIT_LIVE_PRICE",
            "early_terminal": False,
            "confirmed_terminal": False,
        }
        prior_plans = {
            "early": {"stop_loss": 95.0, "take_profit_1": 110.0},
            "confirmed": {"stop_loss": 94.0, "take_profit_1": 120.0},
        }
        result = APP.HistoricalReplayEngine._advance_reversal_setup_signal_gap(
            "LONG", 0, prior_lanes, prior_plans,
            {"high": 111.0, "low": 100.0, "close_time_ms": 901},
        )
        self.assertEqual(result["state"], "SETUP_ACTIVE")
        self.assertEqual(result["lanes"]["early_state"], "TARGET_REACHED_BEFORE_ENTRY")
        self.assertTrue(result["lanes"]["early_target_before_entry_audit"]["target_touched_before_entry"])
        self.assertEqual(result["lanes"]["early_target_before_entry_audit"]["candle_close_time_ms"], 901)
        self.assertFalse(result["lanes"]["confirmed_terminal"])

    def test_pre_breakout_early_watch_can_upgrade_to_core_without_new_episode(self):
        def row(minute, status):
            return {
                "time_utc": f"2026-12-20T10:{minute:02d}:00+00:00",
                "price": 95.0, "radar_status": status, "radar_direction": "BEARISH",
                "radar_lookback_bars": 24, "radar_score": 42,
                "range_high": 100.0, "range_low": 90.0,
            }

        active, first, generation, state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            None, row(0, "PRE_BREAKOUT_EARLY_WATCH"), 0,
        )
        self.assertEqual(state, "ACTIVE")
        self.assertEqual(active["watch_tier"], "EARLY")
        self.assertEqual(first[0]["watch_tier"], "EARLY")

        active, upgraded, generation, state = APP.HistoricalReplayEngine._advance_pre_breakout_watch(
            active, row(15, "PRE_BREAKOUT_WATCH"), generation,
        )
        self.assertEqual(state, "ACTIVE")
        self.assertEqual(active["watch_tier"], "CORE")
        self.assertEqual(len([e for e in upgraded if e["event_type"] == "PRE_BREAKOUT_WATCH_UPGRADED"]), 1)

        summary = APP.HistoricalReplayEngine._summarize_pre_breakout_watch_events(first + upgraded)
        self.assertEqual(summary["instances"], 1)
        self.assertEqual(summary["upgraded_periods"], 1)
        self.assertEqual(summary["watch_tier_counts"], {"CORE": 1})

    def test_pre_breakout_timeframe_leads_match_independently_per_timeframe(self):
        source_ms = int(datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc).timestamp() * 1000)
        events = [
            {
                "event_type": "PRE_BREAKOUT_WATCH",
                "time_utc": "2026-12-01T10:00:00+00:00",
                "direction": "BEARISH", "watch_id": "PRE-BREAKOUT-1",
                "watch_tier": "EARLY",
            },
            {
                "event_type": "BREAKOUT_TIMEFRAME_DETECTED",
                "time_utc": "2026-12-01T12:00:00+00:00",
                "direction": "BEARISH", "state": "EARLY_BREAKOUT",
                "timeframe": "15m", "breakout_time_ms": source_ms,
            },
            {
                "event_type": "BREAKOUT_TIMEFRAME_DETECTED",
                "time_utc": "2026-12-01T12:00:00+00:00",
                "direction": "BEARISH", "state": "EARLY_BREAKOUT",
                "timeframe": "1h", "breakout_time_ms": source_ms,
            },
        ]
        leads = APP.HistoricalReplayEngine._calculate_pre_breakout_lead_times(
            events, include_timeframe_events=True,
        )
        self.assertEqual(len(leads), 2)
        self.assertEqual({x["breakout_timeframe"] for x in leads}, {"15m", "1h"})
        self.assertEqual({x["lead_hours"] for x in leads}, {1.0})
        self.assertEqual({x["watch_tier"] for x in leads}, {"EARLY"})


    def test_ready_lane_target_audit_survives_setup_supersession(self):
        audit = {
            "target_touched_before_entry": True,
            "state": "TARGET_REACHED_BEFORE_ENTRY",
            "classification": "TARGET_BEFORE_ENTRY_CONFIRMED",
            "target": 110.0,
            "source": "CLOSED_15M_HIGH_LOW",
            "candle_offset": 2,
            "candle_close_time_ms": 902,
        }
        prior_lanes = {
            "early_state": "EARLY_ENTRY_TARGET_REACHED_BEFORE_ENTRY",
            "confirmed_state": "CONFIRMED_ENTRY_WAIT_RETEST",
            "early_terminal": True,
            "confirmed_terminal": False,
            "early_target_before_entry_audit": audit,
        }
        retirement = APP.HistoricalReplayEngine._reversal_setup_retirement_event(
            "LONG", "LONG-TEST-2", False, True,
            prior_lanes, "BULLISH_SPRING_CANDIDATE", 105.0,
            {"time_utc": "2026-12-01T11:00:00+00:00", "price": 111.0},
        )
        summary = APP.HistoricalReplayEngine._summarize_reversal_setup_events([
            {
                "event_type": "REVERSAL_SETUP", "setup_id": "LONG-TEST-2",
                "time_utc": "2026-12-01T10:00:00+00:00", "price": 105.0,
                "direction": "LONG", "state": "SETUP_ACTIVE",
                "early_state": "EARLY_ENTRY_WAIT_LIVE_PRICE",
                "confirmed_state": "CONFIRMED_ENTRY_WAIT_RETEST",
                "early_structural_state": "EARLY_ENTRY_READY",
                "early_terminal": False, "confirmed_terminal": False,
            },
            retirement,
        ])
        self.assertEqual(
            retirement["early_target_before_entry_audit"]["candle_close_time_ms"], 902
        )
        self.assertEqual(summary["early_ready_target_before_entry_instances"], 1)
        self.assertEqual(
            summary["early_ready_target_before_entry_cases"][0]["interpretation"],
            "OHLC_CONFIRMS_TARGET_BEFORE_ENTRY",
        )


class MonthlyMarketDatabaseTests(unittest.TestCase):
    @staticmethod
    def _candle(open_ms, *, interval="15m", close_ms=None):
        return {
            "symbol": "BTCUSDT", "market": "BINANCE_USDM_FUTURES",
            "interval": interval, "open_time_ms": open_ms,
            "close_time_ms": close_ms if close_ms is not None else open_ms + 899999,
            "open": 100.0, "high": 105.0, "low": 98.0, "close": 103.0,
            "volume": 12.0, "quote_volume": 1230.0, "trade_count": 42,
            "taker_buy_base_volume": 7.0, "taker_buy_quote_volume": 720.0,
        }

    def test_analysis_capture_partitions_api_data_by_utc_month_and_excludes_heatmap(self):
        with tempfile.TemporaryDirectory() as temp:
            dec = int(datetime(2026, 12, 31, 23, 45, tzinfo=timezone.utc).timestamp() * 1000)
            jan = int(datetime(2027, 1, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
            metrics = [
                {
                    "id": "spot_cvd_15m", "name": "Spot CVD 15M",
                    "indicator_value": "+123.45", "last_test_at": "2026-12-31T23:45:00+00:00",
                    "metric_source": "Binance Spot REST API", "source_status": "FRESH_CANDIDATE",
                    "source_basis": "closed 1m klines",
                },
                {
                    "id": "funding_4h", "name": "Funding",
                    "indicator_value": "0.0125", "last_test_at": "2027-01-01T00:00:00+00:00",
                    "metric_source": "Binance USD-M Futures REST API", "source_status": "FRESH_CANDIDATE",
                },
                {
                    "id": "liquidation_heatmap_24h", "name": "Heatmap",
                    "indicator_value": "9000000", "last_test_at": "2026-12-31T23:45:00+00:00",
                    "metric_source": "CoinGlass", "source_status": "READY",
                },
            ]
            result = MARKET_DB.record_analysis_snapshot(
                temp, metrics,
                {"status": "READY", "source": "Binance USD-M Futures public Klines",
                 "timeframes": {"15m": {"candles": [self._candle(dec), self._candle(jan)]}}},
            )
            self.assertFalse(result["heatmap_saved"])
            self.assertFalse(result["key_liquidation_levels_saved"])
            self.assertIn("2026-12", result["months"])
            self.assertIn("2027-01", result["months"])

            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            dec_path = manager.db_path("2026-12")
            jan_path = manager.db_path("2027-01")
            self.assertTrue(dec_path.is_file())
            self.assertTrue(jan_path.is_file())
            conn = sqlite3.connect(dec_path)
            try:
                candles = conn.execute("SELECT COUNT(*) FROM ohlcv_candles").fetchone()[0]
                metrics_saved = conn.execute("SELECT metric_id FROM metric_snapshots").fetchall()
                table_names = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()}
            finally:
                conn.close()
            self.assertEqual(candles, 1)
            self.assertIn(("spot_cvd_15m",), metrics_saved)
            self.assertNotIn(("liquidation_heatmap_24h",), metrics_saved)
            self.assertIn("key_liquidation_snapshots", table_names)
            self.assertIn("key_liquidation_observations", table_names)
            self.assertFalse(any("heatmap" in name.lower() for name in table_names))

    def test_complete_key_liquidation_snapshots_deduplicate_and_keep_every_changed_state(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            base = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)

            def make_payload(code, stamp, extra_price=0.0):
                iso = datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat()
                label = {"24h": "24H", "3d": "3D", "7d": "7D"}[code]
                return {
                    "schema_version": "1.1", "symbol": "BTC", "range_code": code,
                    "range_label": label, "captured_at_local": iso,
                    "capture_batch_id": "batch-1", "capture_mode": "PARALLEL_REFRESH_DOM_ONLY",
                    "range_label_validation": "VERIFIED_AT_ANALYSIS",
                    "expected_range_label": label, "detected_range_label": label,
                    "row_count": 2,
                    "levels": [
                        {"side": "SHORT", "price": 105000.0 + extra_price,
                         "price_display": "105,000", "value_display": "12.4M",
                         "distance_pct": "+1.2%", "raw_row": "SHORT 105000 12.4M +1.2%"},
                        {"side": "LONG", "price": 95000.0,
                         "price_display": "95,000", "value_display": "8.7M",
                         "distance_pct": "-1.4%", "raw_row": "LONG 95000 8.7M -1.4%"},
                    ],
                    "dom_validation": {
                        "status": "DOM_VALIDATED", "row_count": 2, "valid_row_count": 2,
                        "short_rows": 1, "long_rows": 1,
                    },
                    "refresh": {"clicked": True}, "refresh_verification": "VERIFIED",
                    "raw_key_liquidation_levels_text":
                        "SHORT 105000 12.4M +1.2%\\nLONG 95000 8.7M -1.4%",
                }

            first_payloads = {
                code: make_payload(code, base) for code in ("24h", "3d", "7d")
            }
            first = manager.save_key_liquidation_levels(first_payloads, captured_at_ms=base)
            self.assertEqual(first["inserted"], 3)
            self.assertEqual(first["observations_recorded"], 3)
            self.assertEqual(first["ranges_received"], 3)

            repeated_payloads = {
                code: make_payload(code, base + 2 * 60 * 1000)
                for code in ("24h", "3d", "7d")
            }
            repeated = manager.save_key_liquidation_levels(
                repeated_payloads, captured_at_ms=base + 2 * 60 * 1000,
            )
            self.assertEqual(repeated["inserted"], 0)
            self.assertEqual(repeated["observations_recorded"], 3)
            self.assertEqual(repeated["unchanged_skipped"], 3)

            changed_payloads = dict(repeated_payloads)
            changed_payloads["3d"] = make_payload("3d", base + 5 * 60 * 1000, extra_price=250.0)
            changed = manager.save_key_liquidation_levels(
                changed_payloads, captured_at_ms=base + 5 * 60 * 1000,
            )
            self.assertEqual(changed["inserted"], 1)
            self.assertEqual(changed["observations_recorded"], 1)
            self.assertEqual(changed["unchanged_skipped"], 2)

            observations = MARKET_DB.read_key_liquidation_snapshots(
                temp, base - 1, base + 10 * 60 * 1000,
            )
            self.assertEqual(len(observations), 7)
            changed_3d = [item for item in observations if item["range_code"] == "3d"]
            self.assertEqual(len(changed_3d), 3)
            self.assertEqual(
                [item["captured_at_ms"] for item in changed_3d],
                [base, base + 2 * 60 * 1000, base + 5 * 60 * 1000],
            )
            self.assertEqual(
                [item["snapshot_captured_at_ms"] for item in changed_3d],
                [base, base, base + 5 * 60 * 1000],
            )
            self.assertEqual(changed_3d[-1]["payload"]["levels"][0]["price"], 105250.0)
            self.assertEqual(changed_3d[-1]["row_count"], 2)
            self.assertEqual(changed_3d[-1]["validation_status"], "DOM_VALIDATED")

            hourly_payloads = {
                code: make_payload(
                    code, base + 65 * 60 * 1000,
                    extra_price=(250.0 if code == "3d" else 0.0),
                )
                for code in ("24h", "3d", "7d")
            }
            hourly = manager.save_key_liquidation_levels(
                hourly_payloads, captured_at_ms=base + 65 * 60 * 1000,
            )
            self.assertEqual(hourly["refreshed"], 3)
            self.assertEqual(hourly["observations_recorded"], 3)
            conn = sqlite3.connect(manager.db_path("2026-12"))
            try:
                counts = conn.execute("""
                    SELECT range_code,COUNT(*)
                    FROM key_liquidation_snapshots GROUP BY range_code ORDER BY range_code
                """).fetchall()
                observed = conn.execute("""
                    SELECT last_seen_at_ms,observation_count
                    FROM key_liquidation_snapshots WHERE range_code='24h'
                """).fetchone()
            finally:
                conn.close()
            self.assertEqual(counts, [("24h", 1), ("3d", 2), ("7d", 1)])
            self.assertEqual(observed, (base + 65 * 60 * 1000, 2))

    def test_repeated_analysis_upserts_do_not_duplicate_candles_or_metric_snapshots(self):
        with tempfile.TemporaryDirectory() as temp:
            stamp = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            metrics = [{
                "id": "spot_cvd_15m", "indicator_value": "-10.5",
                "last_test_at": "2026-12-21T12:00:00+00:00",
                "metric_source": "Binance Spot REST API", "source_status": "READY",
            }]
            context = {"status": "READY", "timeframes": {"15m": {"candles": [self._candle(stamp)]}}}
            first = MARKET_DB.record_analysis_snapshot(temp, metrics, context)
            second = MARKET_DB.record_analysis_snapshot(temp, metrics, context)
            self.assertEqual(first["candle_rows_inserted"], 1)
            self.assertEqual(first["metric_rows_inserted"], 1)
            self.assertEqual(second["candle_rows_inserted"], 0)
            self.assertEqual(second["metric_rows_inserted"], 0)
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            conn = sqlite3.connect(manager.db_path("2026-12"))
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM ohlcv_candles").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM metric_snapshots").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM capture_runs").fetchone()[0], 2)
            finally:
                conn.close()

    def test_invalid_ohlc_is_rejected_and_not_persisted(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            stamp = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
            invalid = self._candle(stamp)
            invalid["high"] = 99.0
            result = manager.save_candles([invalid])
            self.assertEqual(result["inserted"], 0)
            self.assertEqual(result["rejected"], 1)

    def test_market_source_filter_excludes_non_binance_and_heatmap_metrics(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            rows = [
                {"id": "funding_4h", "indicator_value": "0.01",
                 "metric_source": "Binance Futures API", "last_test_at": "2026-12-21T00:00:00Z"},
                {"id": "heatmap_7d", "indicator_value": "123",
                 "metric_source": "Binance Heatmap API", "last_test_at": "2026-12-21T00:00:00Z"},
                {"id": "some_metric", "indicator_value": "123",
                 "metric_source": "CoinGlass UI", "last_test_at": "2026-12-21T00:00:00Z"},
            ]
            result = manager.save_metrics(rows)
            self.assertEqual(result["inserted"], 1)
            manager.write_local_manifest()
            path = manager.db_path("2026-12")
            conn = sqlite3.connect(path)
            try:
                saved = conn.execute("SELECT metric_id FROM metric_snapshots").fetchall()
            finally:
                conn.close()
            self.assertEqual(saved, [("funding_4h",)])

    def test_source_watermark_never_moves_backwards(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            manager.update_watermark(
                source="BINANCE", dataset="klines", market="BINANCE_USDM_FUTURES",
                interval="15m", last_open_time_ms=2000,
            )
            manager.update_watermark(
                source="BINANCE", dataset="klines", market="BINANCE_USDM_FUTURES",
                interval="15m", last_open_time_ms=1000,
            )
            self.assertEqual(
                manager.latest_watermark(
                    source="BINANCE", dataset="klines",
                    market="BINANCE_USDM_FUTURES", interval="15m",
                ),
                2000,
            )

    def test_remote_database_merge_unions_rows_without_duplicates(self):
        with tempfile.TemporaryDirectory() as temp:
            local_root = Path(temp) / "local"
            remote_root = Path(temp) / "remote"
            local = MARKET_DB.MonthlyMarketDatabase(local_root)
            remote = MARKET_DB.MonthlyMarketDatabase(remote_root)
            first_stamp = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
            second_stamp = first_stamp + 900000
            local.save_candles([self._candle(first_stamp)])
            remote.save_candles([self._candle(first_stamp), self._candle(second_stamp)])
            target = local.db_path("2026-12")
            incoming = remote.db_path("2026-12")
            inserted = MARKET_DB.merge_sqlite_databases(target, incoming)
            self.assertGreaterEqual(inserted, 1)
            conn = sqlite3.connect(target)
            try:
                count = conn.execute("SELECT COUNT(*) FROM ohlcv_candles").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(count, 2)

    def test_pending_version_prevents_clearing_a_newer_analysis_upload(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            manager.mark_pending(["2026-12"])
            first_version = manager.pending_version("2026-12")
            manager.mark_pending(["2026-12"])
            second_version = manager.pending_version("2026-12")
            self.assertGreater(second_version, first_version)
            self.assertFalse(manager.clear_pending("2026-12", expected_version=first_version))
            self.assertIn("2026-12", manager.pending_months())
            self.assertTrue(manager.clear_pending("2026-12", expected_version=second_version))
            self.assertNotIn("2026-12", manager.pending_months())

    def test_local_manifest_publishes_compact_latest_collector_run_not_full_result_payload(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            stamp = int(datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
            collector_run_id = manager.record_capture_run(
                captured_at_ms=stamp,
                candle_count=1,
                metric_count=0,
                status="COLLECTOR_PARTIAL",
                details={
                    "collector": "GITHUB_ACTIONS",
                    "runtime": {
                        "github_event_name": "schedule",
                        "github_run_id": "51300000000",
                        "runner_environment": "github-hosted",
                        "runner_os": "Linux",
                        "runner_arch": "X64",
                        "hostname": "must-not-be-exported",
                    },
                    "failed_datasets": ["open_interest"],
                    "failure_diagnostics": {
                        "failed_dataset_count": 1,
                        "api_failure_class_counts": {"GEO_RESTRICTED": 1},
                        "failure_pattern_counts": {"BINANCE_LOCATION_RESTRICTION_CONFIRMED": 1},
                    },
                    "restored_months": ["2026-12", "../unsafe", "2026-12"],
                    "results": [
                        {
                            "dataset": "BINANCE_SPOT:1m",
                            "status": "READY",
                            "inserted": 19,
                            "months": ["2026-12", "../unsafe"],
                            "api_key": "must-not-be-exported",
                        },
                        {
                            "dataset": "open_interest",
                            "status": "UNAVAILABLE",
                            "inserted": 0,
                            "error": "must-not-be-exported",
                        },
                        {"raw_response_body": "must-not-be-exported"},
                    ],
                },
            )
            # A newer ANALYZE_SUCCESS is not a collector run and must not replace it.
            manager.record_capture_run(
                captured_at_ms=stamp + 60_000,
                candle_count=0,
                metric_count=0,
                status="ANALYZE_SUCCESS",
                details={"source": "desktop analysis"},
            )

            manifest = manager.write_local_manifest()
            self.assertEqual(manifest["storage_mode"], "LOCAL_ONLY")
            self.assertFalse(manifest["remote_release_sync_enabled"])
            self.assertEqual(manifest["pending_sync_months"], [])
            latest = manifest["latest_collector_run"]
            serialized = json.dumps(latest, ensure_ascii=False)

            self.assertEqual(latest["run_id"], collector_run_id)
            self.assertEqual(latest["captured_at_ms"], stamp)
            self.assertEqual(latest["status"], "COLLECTOR_PARTIAL")
            self.assertEqual(latest["details"]["failed_datasets"], ["open_interest"])
            self.assertEqual(latest["details"]["runtime"]["github_run_id"], "51300000000")
            self.assertEqual(
                latest["details"]["failure_diagnostics"]["failure_pattern_counts"]
                ["BINANCE_LOCATION_RESTRICTION_CONFIRMED"],
                1,
            )
            self.assertTrue(latest["details"]["dataset_results_recorded"])
            self.assertEqual(latest["details"]["restored_months"], ["2026-12"])
            self.assertEqual(latest["details"]["dataset_results"], [
                {
                    "dataset": "BINANCE_SPOT:1m",
                    "status": "READY",
                    "inserted": 19,
                    "months": ["2026-12"],
                },
                {
                    "dataset": "open_interest",
                    "status": "UNAVAILABLE",
                    "inserted": 0,
                },
            ])
            self.assertNotIn("hostname", serialized)
            self.assertNotIn("raw_response_body", serialized)
            self.assertNotIn("api_key", serialized)
            self.assertNotIn("error", serialized)
            self.assertNotIn("must-not-be-exported", serialized)


    def test_remote_manifest_does_not_roll_back_newer_collector_run(self):
        import base64

        existing_run = {
            "run_id": "newest-existing-run",
            "captured_at_ms": 2_000,
            "status": "COLLECTOR_PARTIAL",
        }
        existing_manifest = {
            "schema_version": MARKET_DB.DATABASE_SCHEMA_VERSION,
            "partitions": {"2026-12": {"month": "2026-12", "status": "SYNCED"}},
            "latest_collector_run": existing_run,
        }
        current_response = {
            "sha": "existing-manifest-sha",
            "content": base64.b64encode(
                json.dumps(existing_manifest).encode("utf-8")
            ).decode("ascii"),
        }

        for candidate_time in (1_999, 2_000):
            with self.subTest(candidate_time=candidate_time):
                candidate = {
                    "run_id": f"older-candidate-{candidate_time}",
                    "captured_at_ms": candidate_time,
                    "status": "COLLECTOR_SUCCESS",
                    "details": {"collector": "LOCAL_WINDOWS"},
                }
                with patch.object(
                    MARKET_DB, "_github_json",
                    side_effect=[current_response, {"commit": {"sha": "manifest-commit"}}],
                ) as github_json:
                    result = MARKET_DB._update_remote_manifest(
                        "owner/repo", "test-token", "main", "2026-12",
                        {"month": "2026-12", "status": "SYNCED"},
                        latest_collector_run=candidate,
                    )

                self.assertEqual(result, "manifest-commit")
                put_payload = github_json.call_args_list[1].args[3]
                written = json.loads(base64.b64decode(put_payload["content"]).decode("utf-8"))
                self.assertEqual(written["latest_collector_run"], existing_run)
                self.assertEqual(written["partitions"]["2026-12"]["status"], "SYNCED")

    def test_remote_manifest_replaces_collector_run_only_with_newer_capture(self):
        import base64

        existing_run = {
            "run_id": "previous-run",
            "captured_at_ms": 2_000,
            "status": "COLLECTOR_PARTIAL",
        }
        existing_manifest = {
            "schema_version": MARKET_DB.DATABASE_SCHEMA_VERSION,
            "partitions": {},
            "latest_collector_run": existing_run,
        }
        current_response = {
            "sha": "existing-manifest-sha",
            "content": base64.b64encode(
                json.dumps(existing_manifest).encode("utf-8")
            ).decode("ascii"),
        }
        candidate = {
            "run_id": "newer-run",
            "captured_at_ms": 2_001,
            "status": "COLLECTOR_SUCCESS",
            "details": {"collector": "LOCAL_WINDOWS"},
        }
        with patch.object(
            MARKET_DB, "_github_json",
            side_effect=[current_response, {"commit": {"sha": "manifest-commit"}}],
        ) as github_json:
            result = MARKET_DB._update_remote_manifest(
                "owner/repo", "test-token", "main", "2026-12",
                {"month": "2026-12", "status": "SYNCED"},
                latest_collector_run=candidate,
            )

        self.assertEqual(result, "manifest-commit")
        put_payload = github_json.call_args_list[1].args[3]
        written = json.loads(base64.b64decode(put_payload["content"]).decode("utf-8"))
        self.assertEqual(written["latest_collector_run"], candidate)

    def test_monthly_manifest_declares_utc_partitions_and_key_levels_only_storage(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            stamp = int(datetime(2026, 12, 21, tzinfo=timezone.utc).timestamp() * 1000)
            manager.save_candles([self._candle(stamp)])
            manifest = manager.write_local_manifest()
            self.assertEqual(manifest["partitioning"], "UTC_CALENDAR_MONTH")
            self.assertEqual(
                manifest["heatmap_storage"], "KEY_LIQUIDATION_LEVELS_ONLY_NO_FULL_HEATMAP"
            )
            self.assertEqual(
                manifest["key_liquidation_levels_storage"],
                "FULL_SNAPSHOTS_DEDUPLICATED_BY_CONSECUTIVE_CONTENT",
            )
            self.assertEqual(manifest["partitions"][0]["month"], "2026-12")


class MonthlyMarketDatabaseReplayReadTests(unittest.TestCase):
    def test_desktop_analyze_snapshots_feed_replay_context_with_normalized_units(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            stamp = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            iso = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).isoformat()
            rows = [
                {"id": "open_interest_4h", "indicator_value": "125000.0",
                 "last_test_at": iso, "metric_source": "BINANCE FUT",
                 "source_status": "FRESH_CANDIDATE"},
                {"id": "funding_4h", "indicator_value": "0.0125",
                 "last_test_at": iso, "metric_source": "BINANCE FUT",
                 "source_status": "FRESH_CANDIDATE"},
                {"id": "top_trader_1h", "indicator_value": "1.25",
                 "last_test_at": iso, "metric_source": "BINANCE FUT",
                 "source_status": "FRESH_CANDIDATE"},
                {"id": "top_trader_accounts_1h", "indicator_value": "1.15",
                 "last_test_at": iso, "metric_source": "BINANCE FUT",
                 "source_status": "FRESH_CANDIDATE"},
                {"id": "spot_cvd_15m", "indicator_value": "-123.0",
                 "last_test_at": iso, "metric_source": "BINANCE SPOT",
                 "source_status": "FRESH_CANDIDATE"},
            ]
            result = manager.save_metrics(rows, captured_at_ms=stamp + 1000)
            self.assertEqual(result["inserted"], 5)
            context = MARKET_DB.read_historical_metric_context(temp, stamp - 1, stamp + 1)
            # Desktop latest-value metrics retain observation times. They are not
            # relabelled as historical OI samples or Funding settlement timestamps.
            self.assertEqual(context["open_interest_15m"], [])
            self.assertEqual(context["funding"], [])
            conn = sqlite3.connect(manager.db_path("2026-12"))
            try:
                oi_market = conn.execute(
                    "SELECT market FROM metric_snapshots WHERE metric_id='open_interest_4h'"
                ).fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(oi_market, "BINANCE_USDM_FUTURES")
            self.assertEqual(context["top_trader_positions_1h"][0]["longShortRatio"], 1.25)
            self.assertEqual(context["top_trader_accounts_1h"][0]["longShortRatio"], 1.15)

            conn = sqlite3.connect(manager.db_path("2026-12"))
            try:
                market = conn.execute(
                    "SELECT market FROM metric_snapshots WHERE metric_id='spot_cvd_15m'"
                ).fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(market, "BINANCE_SPOT")



    def test_ohlcv_read_links_backfilled_rows_to_capture_run_in_later_month_partition(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            market_open = int(datetime(2026, 12, 31, 23, 45, tzinfo=timezone.utc).timestamp() * 1000)
            captured_at = int(datetime(2027, 1, 1, 0, 5, tzinfo=timezone.utc).timestamp() * 1000)
            candle = MonthlyMarketDatabaseTests._candle(market_open)
            saved = manager.save_candles(
                [candle], source="BINANCE_USDM_PUBLIC_KLINES",
                captured_at_ms=captured_at,
            )
            self.assertEqual(saved["inserted"], 1)
            run_id = manager.record_capture_run(
                captured_at_ms=captured_at,
                candle_count=1,
                metric_count=0,
                status="COLLECTOR_SUCCESS",
                details={
                    "collector": "LOCAL_WINDOWS",
                    "results": [{
                        "dataset": "BINANCE_USDM_FUTURES:15m",
                        "status": "READY",
                        "inserted": 1,
                    }],
                },
            )
            rows = MARKET_DB.read_ohlcv_range(
                temp, "FUTURES", "15m", market_open, market_open,
            )
            provenance = rows[0]["_source_provenance"]
            self.assertEqual(provenance["capture_run_id"], run_id)
            self.assertEqual(provenance["capture_run_link_status"], "EXACT_CAPTURED_AT_MATCH")
            self.assertEqual(provenance["dataset_result_status"], "READY")

    def test_ohlcv_read_links_rows_to_exact_collector_capture_run(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            stamp = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            candle = MonthlyMarketDatabaseTests._candle(stamp)
            result = manager.save_candles(
                [candle], source="BINANCE_USDM_PUBLIC_KLINES",
                captured_at_ms=stamp + 5_000,
            )
            self.assertEqual(result["inserted"], 1)
            manager.record_capture_run(
                captured_at_ms=stamp + 5_000,
                candle_count=1,
                metric_count=0,
                status="COLLECTOR_SUCCESS",
                details={
                    "collector": "LOCAL_WINDOWS",
                    "results": [{
                        "dataset": "BINANCE_USDM_FUTURES:15m",
                        "status": "READY",
                        "inserted": 1,
                    }],
                },
            )

            rows = MARKET_DB.read_ohlcv_range(
                temp, "FUTURES", "15m", stamp, stamp,
            )
            provenance = rows[0]["_source_provenance"]
            self.assertEqual(provenance["source"], "BINANCE_USDM_PUBLIC_KLINES")
            self.assertEqual(provenance["captured_at_ms"], stamp + 5_000)
            self.assertRegex(provenance["capture_run_id"], r"^[0-9a-f]{32}$")
            self.assertEqual(provenance["capture_run_status"], "COLLECTOR_SUCCESS")
            self.assertEqual(provenance["collector"], "LOCAL_WINDOWS")
            self.assertEqual(provenance["dataset_result_status"], "READY")
            self.assertEqual(provenance["dataset_result_inserted"], 1)

    def test_derived_five_minute_rows_retain_each_underlying_minute_capture_link(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            start = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            captured_at = start + 20_000
            rows = []
            for index in range(5):
                row = MonthlyMarketDatabaseTests._candle(
                    start + index * 60_000,
                    interval="1m",
                    close_ms=start + (index + 1) * 60_000 - 1,
                )
                row["market"] = "BINANCE_USDM_FUTURES"
                rows.append(row)
            saved = manager.save_candles(
                rows, source="BINANCE_USDM_PUBLIC_KLINES",
                default_market="BINANCE_USDM_FUTURES",
                captured_at_ms=captured_at,
            )
            self.assertEqual(saved["inserted"], 5)
            manager.record_capture_run(
                captured_at_ms=captured_at,
                candle_count=5,
                metric_count=0,
                status="COLLECTOR_SUCCESS",
                details={
                    "collector": "LOCAL_WINDOWS",
                    "results": [{
                        "dataset": "BINANCE_USDM_FUTURES:1m",
                        "status": "READY",
                        "inserted": 5,
                    }],
                },
            )

            candles = MARKET_DB.read_ohlcv_range(
                temp, "FUTURES", "5m", start, start,
            )
            self.assertEqual(len(candles), 1)
            provenance = candles[0]["_source_provenance"]
            self.assertEqual(provenance["kind"], "DERIVED_FROM_1M")
            self.assertEqual(len(provenance["source_records"]), 5)
            self.assertEqual(
                {item["capture_run_id"] for item in provenance["source_records"]},
                {manager.latest_collector_run()["run_id"]},
            )
            self.assertTrue(all(
                item["capture_run_link_status"] == "EXACT_CAPTURED_AT_MATCH"
                for item in provenance["source_records"]
            ))

    def test_metric_capture_run_is_found_in_different_month_partition(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            observed = int(datetime(2026, 12, 31, 23, 50, tzinfo=timezone.utc).timestamp() * 1000)
            captured = int(datetime(2027, 1, 1, 0, 2, tzinfo=timezone.utc).timestamp() * 1000)
            saved = manager.save_metrics([{
                "id": "open_interest_value_5m",
                "metric_source": "BINANCE_USDM_HISTORICAL_OI",
                "source_status": "READY",
                "timestamp_ms": observed,
                "last_test_value": 125000.0,
                "market": "BINANCE_USDM_FUTURES",
                "tf": "5m",
            }], captured_at_ms=captured)
            self.assertEqual(saved["inserted"], 1)
            run_id = manager.record_capture_run(
                captured_at_ms=captured,
                candle_count=0,
                metric_count=1,
                status="COLLECTOR_SUCCESS",
                details={
                    "collector": "LOCAL_WINDOWS",
                    "results": [{"dataset": "open_interest", "status": "READY", "inserted": 1}],
                },
            )
            context = MARKET_DB.read_historical_metric_context(
                temp, observed - 1, observed + 1,
            )
            provenance = context["open_interest_15m"][0]["_source_provenance"]
            self.assertEqual(provenance["capture_run_id"], run_id)
            self.assertEqual(provenance["capture_run_link_status"], "EXACT_CAPTURED_AT_MATCH")

    def test_historical_metric_rows_retain_exact_capture_run_provenance(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            observed = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            captured = observed + 10_000
            result = manager.save_metrics([{
                "id": "open_interest_value_5m",
                "metric_source": "BINANCE_USDM_HISTORICAL_OI",
                "source_status": "READY",
                "timestamp_ms": observed,
                "last_test_value": 125000.0,
                "market": "BINANCE_USDM_FUTURES",
                "tf": "5m",
            }], captured_at_ms=captured)
            self.assertEqual(result["inserted"], 1)
            manager.record_capture_run(
                captured_at_ms=captured,
                candle_count=0,
                metric_count=1,
                status="COLLECTOR_SUCCESS",
                details={
                    "collector": "LOCAL_WINDOWS",
                    "results": [{
                        "dataset": "open_interest",
                        "status": "READY",
                        "inserted": 1,
                    }],
                },
            )
            context = MARKET_DB.read_historical_metric_context(
                temp, observed - 1, observed + 1,
            )
            provenance = context["open_interest_15m"][0]["_source_provenance"]
            self.assertEqual(provenance["source"], "BINANCE_USDM_HISTORICAL_OI")
            self.assertEqual(provenance["capture_run_status"], "COLLECTOR_SUCCESS")
            self.assertEqual(provenance["collector"], "LOCAL_WINDOWS")
            self.assertEqual(provenance["dataset_result_status"], "READY")
            self.assertEqual(provenance["dataset_result_inserted"], 1)


    def test_local_database_manifest_preserves_github_backup_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            enabled = manager.write_local_manifest(remote_release_sync_enabled=True)
            self.assertEqual(enabled["storage_mode"], "LOCAL_SQLITE_WITH_GITHUB_RELEASE_BACKUP")
            self.assertTrue(enabled["remote_release_sync_enabled"])
            preserved = manager.write_local_manifest()
            self.assertTrue(preserved["remote_release_sync_enabled"])
            disabled = manager.write_local_manifest(remote_release_sync_enabled=False)
            self.assertEqual(disabled["storage_mode"], "LOCAL_ONLY")
            self.assertFalse(disabled["remote_release_sync_enabled"])

    def test_database_inventory_runs_integrity_check_and_counts_monthly_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            stamp = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            candle = MonthlyMarketDatabaseTests._candle(stamp)
            saved = manager.save_candles([candle], source="BINANCE_USDM_PUBLIC_KLINES")
            self.assertEqual(saved["inserted"], 1)
            metric_result = manager.save_metrics([{
                "id": "funding_rate",
                "metric_source": "BINANCE_USDM_FUNDING_RATE",
                "source_status": "READY",
                "timestamp_ms": stamp,
                "last_test_value": 0.0001,
                "market": "BINANCE_USDM_FUTURES",
                "tf": "8h",
            }])
            self.assertEqual(metric_result["inserted"], 1)
            iso = datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat()
            key_result = manager.save_key_liquidation_levels({
                "24h": {
                    "captured_at_local": iso,
                    "range_label": "24 hour",
                    "range_label_validation": "VERIFIED_AT_ANALYSIS",
                    "expected_range_label": "24 hour",
                    "detected_range_label": "24 hour",
                    "levels": [{
                        "side": "SHORT", "price_display": "102,000",
                        "value_display": "12.4M", "distance_pct": "+2.0%",
                        "raw_row": "SHORT 102000 12.4M +2.0%",
                    }],
                    "dom_validation": {
                        "status": "DOM_VALIDATED", "row_count": 1, "valid_row_count": 1,
                    },
                    "refresh_verification": "VERIFIED",
                },
            }, captured_at_ms=stamp)
            self.assertEqual(key_result["inserted"], 1)
            manager.record_capture_run(
                captured_at_ms=stamp,
                candle_count=1,
                metric_count=1,
                status="COLLECTOR_SUCCESS",
                details={
                    "collector": "GITHUB_ACTIONS_SCHEDULED",
                    "results": [{"dataset": "funding_rate", "status": "READY", "inserted": 1}],
                },
            )

            inventory = MARKET_DB.inspect_database_inventory(
                temp, stamp - 60_000, stamp + 60_000,
            )
            self.assertEqual(inventory["status"], "READY")
            self.assertEqual(inventory["partition_count"], 1)
            self.assertEqual(inventory["integrity_ok_count"], 1)
            month = inventory["months"][0]
            self.assertEqual(month["integrity_check"], "ok")
            self.assertEqual(month["table_counts"]["ohlcv_candles"], 1)
            self.assertEqual(month["table_counts"]["metric_snapshots"], 1)
            self.assertEqual(month["table_counts"]["key_liquidation_snapshots"], 1)
            self.assertEqual(month["table_counts"]["key_liquidation_observations"], 1)
            self.assertEqual(month["table_counts"]["capture_runs"], 1)
            self.assertEqual(month["capture_run_status_counts"]["COLLECTOR_SUCCESS"], 1)
            self.assertEqual(inventory["latest_capture_run"]["status"], "COLLECTOR_SUCCESS")
            self.assertEqual(
                inventory["latest_capture_run"]["details"]["collector"],
                "GITHUB_ACTIONS_SCHEDULED",
            )
            self.assertEqual(inventory["latest_collector_run"]["status"], "COLLECTOR_SUCCESS")
            self.assertEqual(
                inventory["latest_collector_run"]["details"]["collector"],
                "GITHUB_ACTIONS_SCHEDULED",
            )
            self.assertEqual(
                month["ohlcv_by_market_interval"]["BINANCE_USDM_FUTURES:15m"], 1,
            )
            self.assertEqual(month["key_liquidation_by_range"]["24h"]["snapshots"], 1)
            self.assertEqual(month["key_liquidation_observations_by_range"]["24h"], 1)

    def test_one_minute_spot_futures_data_aggregates_into_closed_five_minute_flow(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            start = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            rows = []
            for index in range(10):
                item = MonthlyMarketDatabaseTests._candle(
                    start + index * 60_000, interval="1m",
                    close_ms=start + (index + 1) * 60_000 - 1,
                )
                item["market"] = "BINANCE_SPOT"
                item["quote_volume"] = 100.0
                item["taker_buy_base_volume"] = 3.0
                item["taker_buy_quote_volume"] = 60.0
                rows.append(item)
            saved = manager.save_candles(rows, source="BINANCE_SPOT_PUBLIC_KLINES")
            self.assertEqual(saved["inserted"], 10)
            candles = MARKET_DB.read_ohlcv_range(temp, "SPOT", "5m", start, start + 9 * 60_000)
            self.assertEqual(len(candles), 2)
            self.assertEqual(candles[0]["volume"], 60.0)
            self.assertEqual(candles[0]["quote_volume"], 500.0)
            self.assertEqual(candles[0]["taker_buy_quote_volume"], 300.0)
            self.assertEqual(candles[1]["open_time_ms"], start + 5 * 60_000)

    def test_native_five_minute_candles_are_preferred_and_fill_database_gaps(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            start = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)

            native = MonthlyMarketDatabaseTests._candle(
                start, interval="5m", close_ms=start + 5 * 60_000 - 1,
            )
            native["market"] = "BINANCE_SPOT"
            native["quote_volume"] = 777.0
            native["taker_buy_quote_volume"] = 444.0
            native_saved = manager.save_candles(
                [native], source="BINANCE_SPOT_PUBLIC_KLINES",
            )
            self.assertEqual(native_saved["inserted"], 1)

            minute_rows = []
            for index in range(10):
                item = MonthlyMarketDatabaseTests._candle(
                    start + index * 60_000, interval="1m",
                    close_ms=start + (index + 1) * 60_000 - 1,
                )
                item["market"] = "BINANCE_SPOT"
                item["quote_volume"] = 100.0
                item["taker_buy_base_volume"] = 3.0
                item["taker_buy_quote_volume"] = 60.0
                minute_rows.append(item)
            minute_saved = manager.save_candles(
                minute_rows, source="BINANCE_SPOT_PUBLIC_KLINES",
            )
            self.assertEqual(minute_saved["inserted"], 10)

            candles = MARKET_DB.read_ohlcv_range(
                temp, "SPOT", "5m", start, start + 10 * 60_000 - 1,
            )
            self.assertEqual(len(candles), 2)
            # Native 5m data wins over overlapping 1m-derived data.
            self.assertEqual(candles[0]["quote_volume"], 777.0)
            self.assertEqual(candles[0]["taker_buy_quote_volume"], 444.0)
            # The second 5m bucket is derived only because no native row exists.
            self.assertEqual(candles[1]["open_time_ms"], start + 5 * 60_000)
            self.assertEqual(candles[1]["quote_volume"], 500.0)
            self.assertEqual(candles[1]["taker_buy_quote_volume"], 300.0)

    def test_incomplete_one_minute_group_is_not_interpolated(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            start = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            rows = []
            for index in (0, 1, 2, 4):
                item = MonthlyMarketDatabaseTests._candle(
                    start + index * 60_000, interval="1m",
                    close_ms=start + (index + 1) * 60_000 - 1,
                )
                item["market"] = "BINANCE_USDM_FUTURES"
                rows.append(item)
            manager.save_candles(rows, source="BINANCE_USDM_PUBLIC_KLINES")
            candles = MARKET_DB.read_ohlcv_range(temp, "FUTURES", "5m", start, start + 4 * 60_000)
            self.assertEqual(candles, [])

    def test_historical_metric_context_reads_oi_funding_and_top_trader(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            stamp = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            metrics = [
                {"id": "open_interest_value_5m", "last_test_value": "123456",
                 "timestamp_ms": stamp, "metric_source": "BINANCE_USDM_HISTORICAL_OI",
                 "source_status": "READY", "market": "BINANCE_USDM_FUTURES", "tf": "5m"},
                {"id": "funding_rate", "last_test_value": "0.0001",
                 "timestamp_ms": stamp, "metric_source": "BINANCE_USDM_FUNDING_RATE",
                 "source_status": "READY", "market": "BINANCE_USDM_FUTURES", "tf": "8h"},
                {"id": "top_trader_positions", "last_test_value": "1.25",
                 "timestamp_ms": stamp, "metric_source": "BINANCE_USDM_TOP_TRADER",
                 "source_status": "READY", "market": "BINANCE_USDM_FUTURES", "tf": "1h"},
                {"id": "top_trader_accounts", "last_test_value": "1.15",
                 "timestamp_ms": stamp, "metric_source": "BINANCE_USDM_TOP_TRADER",
                 "source_status": "READY", "market": "BINANCE_USDM_FUTURES", "tf": "1h"},
            ]
            saved = manager.save_metrics(metrics)
            self.assertEqual(saved["inserted"], 4)
            context = MARKET_DB.read_historical_metric_context(temp, stamp - 1000, stamp + 1000)
            self.assertEqual(context["open_interest_15m"][0]["sumOpenInterestValue"], 123456.0)
            self.assertEqual(context["funding"][0]["fundingRate"], 0.0001)
            self.assertEqual(context["top_trader_positions_1h"][0]["longShortRatio"], 1.25)
            self.assertEqual(context["top_trader_accounts_1h"][0]["longShortRatio"], 1.15)

    def test_replay_series_prefers_local_database_when_database_is_complete(self):
        interval_ms = APP.HistoricalReplayProvider.INTERVAL_MS["5m"]
        now_ms = int(time.time() * 1000)
        start = ((now_ms - 30 * 60 * 1000) // interval_ms) * interval_ms
        raw = [start, "100", "102", "99", "101", "1",
               start + interval_ms - 1, "100", 10, "0.5", "55", "0"]
        candle = APP.HistoricalReplayProvider.parse_kline_rows([raw], "5m")[0]
        audit = {}
        with patch.object(APP, "read_ohlcv_range", return_value=[candle]) as read_db, \
             patch.object(APP.HistoricalReplayProvider, "_fetch_series",
                          side_effect=AssertionError("API must not be requested for complete local DB data")) as fetch_api, \
             patch.object(APP.BINANCE_VISION_ARCHIVE, "default_cache_directory",
                          side_effect=AssertionError("Vision must not be requested for complete local DB data")):
            result = APP.HistoricalReplayProvider._fetch_series_with_database(
                "SPOT", "5m", start, start, source_audit=audit,
            )
        read_db.assert_called_once()
        fetch_api.assert_not_called()
        self.assertEqual(len(result), 1)
        self.assertEqual(audit["SPOT:5m"]["source_mode"], "DATABASE_ONLY")
        self.assertTrue(audit["SPOT:5m"]["database_records_used"])
        self.assertFalse(audit["SPOT:5m"]["api_records_used"])
        self.assertEqual(audit["SPOT:5m"]["api_request_status"], "NOT_REQUESTED_DATABASE_COMPLETE")
    def test_replay_series_uses_database_first_and_api_only_fills_missing_candles(self):
        interval_ms = APP.HistoricalReplayProvider.INTERVAL_MS["5m"]
        now_ms = int(time.time() * 1000)
        start = ((now_ms - 60 * 60 * 1000) // interval_ms) * interval_ms

        def candle(open_ms, delta_quote):
            raw = [open_ms, "100", "102", "99", "101", "1",
                   open_ms + interval_ms - 1, "100", 10, "0.5",
                   str((100 + delta_quote) / 2.0), "0"]
            return APP.HistoricalReplayProvider.parse_kline_rows([raw], "5m")[0]

        api_candle = candle(start, 10.0)
        db_candle = candle(start + interval_ms, 20.0)
        calls, audit = [], {}
        with patch.object(APP, "read_ohlcv_range", return_value=[db_candle]) as read_db, \
             patch.object(APP.HistoricalReplayProvider, "_fetch_series",
                          return_value=[api_candle]) as fetch_api:
            result = APP.HistoricalReplayProvider._fetch_series_with_database(
                "SPOT", "5m", start, start + interval_ms,
                database_fallback_callback=lambda reason: calls.append(reason),
                source_audit=audit,
            )
        read_db.assert_called_once()
        self.assertEqual(calls, ["OHLCV:SPOT:5m"])
        fetch_api.assert_called_once()
        self.assertEqual(fetch_api.call_args.args[:4], ("SPOT", "5m", start, start))
        self.assertEqual([row["open_time_ms"] for row in result], [start, start + interval_ms])
        self.assertEqual(audit["SPOT:5m"]["source_mode"], "DATABASE_PLUS_API_FILL")
        self.assertTrue(audit["SPOT:5m"]["database_records_used"])
        self.assertTrue(audit["SPOT:5m"]["api_records_used"])
        self.assertEqual(audit["SPOT:5m"]["database_rows_used_count"], 1)
        self.assertEqual(audit["SPOT:5m"]["api_rows_added_to_replay"], 1)
        self.assertEqual(audit["SPOT:5m"]["missing_rows_after_fallback"], 0)
    def test_replay_historical_metrics_uses_api_without_database_when_coverage_is_ready(self):
        now_ms = 1_800_000_000_000
        step = 15 * 60 * 1000
        start_ms, end_ms = now_ms - 6 * 60 * 60 * 1000, now_ms - 1
        oi = [{"timestamp": start_ms + i * step, "sumOpenInterestValue": str(1000 + i)}
              for i in range(24)]
        top_stamps = list(range(start_ms, start_ms + 6 * 60 * 60 * 1000, 60 * 60 * 1000))

        def fetch_metric(path, _start, _end, *, period, timestamp_field,
                         api_key=None, cancel_event=None, limit=500):
            if path.endswith("openInterestHist"):
                return oi
            if path.endswith("fundingRate"):
                return [{"fundingTime": start_ms, "fundingRate": "0.0001", "rateType": "Regular"}]
            if path.endswith("topLongShortPositionRatio"):
                return [{"timestamp": stamp, "longShortRatio": "1.6"} for stamp in top_stamps]
            if path.endswith("topLongShortAccountRatio"):
                return [{"timestamp": stamp, "longShortRatio": "1.3"} for stamp in top_stamps]
            return []

        with patch.object(APP, "read_historical_metric_context",
                          side_effect=AssertionError("DB must not be read when API coverage is READY")), \
             patch.object(APP.HistoricalReplayProvider, "_fetch_metric_series",
                          side_effect=fetch_metric):
            context = APP.HistoricalReplayProvider._fetch_historical_context(
                start_ms, end_ms, now_ms=now_ms,
            )
        self.assertEqual(context["coverage"]["historical_open_interest"]["status"], "READY")
        self.assertEqual(context["coverage"]["historical_funding"]["status"], "READY")
        self.assertEqual(context["coverage"]["historical_top_trader_positioning"]["status"], "READY")
        self.assertFalse(context["database_fallback"]["attempted"])
        self.assertEqual(context["database_fallback"]["read_status"], "NOT_NEEDED_API_COVERAGE_READY")
        self.assertEqual(context["source_integrity_audit"]["status"], "PASS")
        self.assertEqual(context["source_integrity_audit"]["dataset_count"], 4)
        for key in context["source_audit"]:
            self.assertTrue(context["source_audit"][key]["api_records_used"])
            self.assertFalse(context["source_audit"][key]["database_records_used"])

    def test_replay_historical_metrics_uses_database_only_for_api_incomplete_dataset(self):
        now_ms = 1_800_000_000_000
        step = 15 * 60 * 1000
        start_ms, end_ms = now_ms - 4 * 60 * 60 * 1000, now_ms - 1
        oi_api = [
            {"timestamp": start_ms + i * step, "sumOpenInterestValue": str(1000 + i)}
            for i in range(16) if i != 5
        ]
        missing_stamp = start_ms + 5 * step
        top_stamps = list(range(start_ms, start_ms + 4 * 60 * 60 * 1000, 60 * 60 * 1000))

        def fetch_metric(path, _start, _end, *, period, timestamp_field,
                         api_key=None, cancel_event=None, limit=500):
            if path.endswith("openInterestHist"):
                return oi_api
            if path.endswith("fundingRate"):
                return [{"fundingTime": start_ms, "fundingRate": "0.0001", "rateType": "Regular"}]
            if path.endswith("topLongShortPositionRatio"):
                return [{"timestamp": stamp, "longShortRatio": "1.6"} for stamp in top_stamps]
            if path.endswith("topLongShortAccountRatio"):
                return [{"timestamp": stamp, "longShortRatio": "1.3"} for stamp in top_stamps]
            return []

        database_context = {
            "open_interest_15m": [{"timestamp": missing_stamp, "sumOpenInterestValue": "1055"}],
            "funding": [{"fundingTime": start_ms, "fundingRate": "0.0099"}],
            "top_trader_positions_1h": [{"timestamp": top_stamps[0], "longShortRatio": "9.9"}],
            "top_trader_accounts_1h": [{"timestamp": top_stamps[0], "longShortRatio": "8.8"}],
        }
        with patch.object(APP, "read_historical_metric_context",
                          return_value=database_context) as read_db, \
             patch.object(APP.HistoricalReplayProvider, "_fetch_metric_series",
                          side_effect=fetch_metric):
            context = APP.HistoricalReplayProvider._fetch_historical_context(
                start_ms, end_ms, now_ms=now_ms,
            )
        read_db.assert_called_once()
        self.assertEqual(context["coverage"]["historical_open_interest"]["status"], "READY")
        self.assertTrue(context["coverage"]["historical_open_interest"]["database_records_used"])
        oi_coverage = context["coverage"]["historical_open_interest"]
        self.assertEqual(oi_coverage["coverage_basis"],
                         "MIXED_DATABASE_5M_PLUS_API_15M_TIMESTAMP_UNION")
        self.assertIsNone(oi_coverage["expected_cadence_ms"])
        self.assertEqual(oi_coverage["expected_cadence_by_source_ms"]["database"], 5 * 60 * 1000)
        self.assertEqual(oi_coverage["expected_cadence_by_source_ms"]["api"], 15 * 60 * 1000)
        self.assertEqual(oi_coverage["source_coverage"]["api_15m"]["expected_cadence_ms"], step)
        self.assertEqual(oi_coverage["source_coverage"]["database_5m"]["expected_cadence_ms"], 5 * 60 * 1000)
        self.assertEqual(
            oi_coverage["source_audit"]["database_cadence_profile"]["expected_cadence_ms"],
            5 * 60 * 1000,
        )
        self.assertEqual(
            oi_coverage["source_audit"]["api_cadence_profile"]["expected_cadence_ms"], step,
        )
        self.assertEqual(context["open_interest_15m"][5]["sumOpenInterestValue"], "1055")
        self.assertFalse(
            context["coverage"]["historical_top_trader_positioning"]["positions"]["database_records_used"]
        )
        self.assertEqual(context["top_trader_positions_1h"][0]["longShortRatio"], "1.6")
        self.assertEqual(context["database_fallback"]["used_datasets"], ["open_interest_15m"])

    def test_replay_series_uses_monthly_database_when_api_is_unavailable(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            start = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            rows = []
            for index in range(5):
                item = MonthlyMarketDatabaseTests._candle(
                    start + index * 60_000, interval="1m",
                    close_ms=start + (index + 1) * 60_000 - 1,
                )
                item["market"] = "BINANCE_SPOT"
                rows.append(item)
            manager.save_candles(rows, source="BINANCE_SPOT_PUBLIC_KLINES")
            with patch.object(APP, "read_ohlcv_range",
                              side_effect=lambda _root, *args: MARKET_DB.read_ohlcv_range(temp, *args)):
                with patch.object(APP.HistoricalReplayProvider, "_fetch_series",
                                  side_effect=RuntimeError("API intentionally unavailable")):
                    candles = APP.HistoricalReplayProvider._fetch_series_with_database(
                        "SPOT", "5m", start, start,
                    )
            self.assertEqual(len(candles), 1)
            self.assertEqual(candles[0]["open_time_ms"], start)

    def test_replay_series_fails_closed_on_unexpected_database_api_ohlcv_conflict(self):
        interval_ms = APP.HistoricalReplayProvider.INTERVAL_MS["5m"]
        now_ms = int(time.time() * 1000)
        start = ((now_ms - 60 * 60 * 1000) // interval_ms) * interval_ms

        def candle(open_ms, delta_quote):
            raw = [open_ms, "100", "102", "99", "101", "1",
                   open_ms + interval_ms - 1, "100", 10, "0.5",
                   str((100 + delta_quote) / 2.0), "0"]
            return APP.HistoricalReplayProvider.parse_kline_rows([raw], "5m")[0]

        db_candle = candle(start + interval_ms, 20.0)
        api_missing_candle = candle(start, 10.0)
        conflicting_api_candle = candle(start + interval_ms, 30.0)
        with patch.object(APP, "read_ohlcv_range", return_value=[db_candle]), \
             patch.object(APP.HistoricalReplayProvider, "_fetch_series",
                          return_value=[api_missing_candle, conflicting_api_candle]):
            with self.assertRaisesRegex(ValueError, "API và SQLite khác OHLCV"):
                APP.HistoricalReplayProvider._fetch_series_with_database(
                    "SPOT", "5m", start, start + interval_ms,
                )

    def test_api_metric_rows_override_matching_database_timestamp(self):
        existing = [{"timestamp": 1000, "longShortRatio": 1.1}]
        incoming = [{"timestamp": 1000, "longShortRatio": 1.2},
                    {"timestamp": 2000, "longShortRatio": 1.3}]
        merged = APP.HistoricalReplayProvider._merge_historical_rows(
            existing, incoming, "timestamp",
        )
        self.assertEqual([row["timestamp"] for row in merged], [1000, 2000])
        self.assertEqual(merged[0]["longShortRatio"], 1.2)

    def test_metric_source_selection_audit_proves_api_precedence_and_latest_collector_usage(self):
        captured_at = 1_800_000_000_000

        def database_row(timestamp, value):
            return {
                "timestamp": timestamp,
                "sumOpenInterestValue": str(value),
                "_source_provenance": {
                    "source_records": [{
                        "capture_run_id": "latest-collector-run",
                        "capture_run_status": "COLLECTOR_SUCCESS",
                        "collector": "LOCAL_WINDOWS",
                        "captured_at_ms": captured_at,
                        "capture_run_link_status": "EXACT_CAPTURED_AT_MATCH",
                    }],
                },
            }

        database_rows = [database_row(1000, 100), database_row(2000, 200)]
        api_rows = [
            {"timestamp": 2000, "sumOpenInterestValue": "222"},
            {"timestamp": 3000, "sumOpenInterestValue": "300"},
        ]
        merged_rows = APP.HistoricalReplayProvider._merge_historical_rows(
            database_rows, api_rows, "timestamp",
        )
        audit = APP.HistoricalReplayProvider._historical_metric_source_selection_audit(
            database_rows, api_rows, merged_rows, "timestamp",
        )

        self.assertEqual(audit["status"], "PASS")
        self.assertEqual(audit["database_rows_selected"], 1)
        self.assertEqual(audit["api_rows_selected"], 2)
        self.assertEqual(audit["overlap_rows_api_preferred"], 1)
        self.assertEqual(audit["latest_collector_capture_run_id"], "latest-collector-run")
        self.assertEqual(audit["latest_collector_rows_in_database"], 2)
        self.assertEqual(audit["latest_collector_rows_selected_from_database"], 1)
        self.assertEqual(audit["latest_collector_rows_shadowed_by_api"], 1)
        self.assertEqual(audit["merge_mismatch_count"], 0)
        self.assertEqual(audit["failed_checks"], [])

    def test_metric_source_selection_audit_fails_when_consumed_row_violates_api_precedence(self):
        database_rows = [{"timestamp": 1000, "sumOpenInterestValue": "100"}]
        api_rows = [{"timestamp": 1000, "sumOpenInterestValue": "110"}]
        tampered_merged_rows = [{"timestamp": 1000, "sumOpenInterestValue": "100"}]
        audit = APP.HistoricalReplayProvider._historical_metric_source_selection_audit(
            database_rows, api_rows, tampered_merged_rows, "timestamp",
        )
        self.assertEqual(audit["status"], "FAIL")
        self.assertEqual(audit["merge_mismatch_count"], 1)
        self.assertIn("merged_rows_follow_api_first_precedence", audit["failed_checks"])


    def test_replay_series_uses_private_vision_cache_after_api_and_monthly_database(self):
        interval_ms = APP.HistoricalReplayProvider.INTERVAL_MS["5m"]
        now_ms = int(time.time() * 1000)
        start = ((now_ms - 60 * 60 * 1000) // interval_ms) * interval_ms

        def candle(open_ms, delta_quote):
            raw = [open_ms, "100", "102", "99", "101", "1",
                   open_ms + interval_ms - 1, "100", 10, "0.5",
                   str((100 + delta_quote) / 2.0), "0"]
            return APP.HistoricalReplayProvider.parse_kline_rows([raw], "5m")[0]

        api_candle = candle(start, 10.0)
        vision_candle = candle(start + interval_ms, 20.0)

        class FakeVisionCache:
            def read_ohlcv_range(self, market, interval, start_ms, end_ms, symbol="BTCUSDT"):
                self.request = (market, interval, start_ms, end_ms, symbol)
                return [vision_candle]

        fake_cache = FakeVisionCache()
        audit = {}
        with tempfile.TemporaryDirectory() as temp:
            cache_path = Path(temp) / "binance_vision_archive.sqlite3"
            cache_path.write_bytes(b"private-local-cache-placeholder")
            with patch.object(APP.BINANCE_VISION_ARCHIVE, "default_cache_directory",
                              return_value=Path(temp)), \
                 patch.object(APP.BINANCE_VISION_ARCHIVE, "BinanceVisionLocalCache",
                              return_value=fake_cache), \
                 patch.object(APP, "read_ohlcv_range", return_value=[]), \
                 patch.object(APP.HistoricalReplayProvider, "_fetch_series",
                              return_value=[api_candle]):
                result = APP.HistoricalReplayProvider._fetch_series_with_database(
                    "SPOT", "5m", start, start + interval_ms,
                    source_audit=audit,
                )

        self.assertEqual([row["open_time_ms"] for row in result], [start, start + interval_ms])
        self.assertEqual(audit["SPOT:5m"]["source_mode"], "API_PLUS_VISION_LOCAL")
        self.assertEqual(audit["SPOT:5m"]["vision_local_rows_added"], 1)
        self.assertTrue(audit["SPOT:5m"]["vision_local_archive_records_used"])
        self.assertEqual(audit["SPOT:5m"]["vision_local_archive_distribution"], "LOCAL_ONLY")
        self.assertFalse(audit["SPOT:5m"]["database_records_used"])
        self.assertEqual(fake_cache.request[0:2], ("SPOT", "5m"))

    def test_replay_source_does_not_open_api_or_vision_when_database_is_complete(self):
        interval_ms = APP.HistoricalReplayProvider.INTERVAL_MS["5m"]
        now_ms = int(time.time() * 1000)
        start = ((now_ms - 30 * 60 * 1000) // interval_ms) * interval_ms
        raw = [start, "100", "102", "99", "101", "1",
               start + interval_ms - 1, "100", 10, "0.5", "55", "0"]
        candle = APP.HistoricalReplayProvider.parse_kline_rows([raw], "5m")
        audit = {}
        with patch.object(APP, "read_ohlcv_range", return_value=candle), \
             patch.object(APP.BINANCE_VISION_ARCHIVE, "default_cache_directory",
                          side_effect=AssertionError("Vision must not be opened for complete DB data")), \
             patch.object(APP.HistoricalReplayProvider, "_fetch_series",
                          side_effect=AssertionError("API must not be requested for complete DB data")) as fetch_api:
            result = APP.HistoricalReplayProvider._fetch_series_with_database(
                "SPOT", "5m", start, start, source_audit=audit,
            )
        fetch_api.assert_not_called()
        self.assertEqual(len(result), 1)
        self.assertEqual(audit["SPOT:5m"]["source_mode"], "DATABASE_ONLY")
    def test_replay_series_fails_closed_when_vision_cannot_fill_remaining_ohlc_gap(self):
        interval_ms = APP.HistoricalReplayProvider.INTERVAL_MS["5m"]
        now_ms = int(time.time() * 1000)
        start = ((now_ms - 60 * 60 * 1000) // interval_ms) * interval_ms

        def candle(open_ms):
            raw = [open_ms, "100", "102", "99", "101", "1",
                   open_ms + interval_ms - 1, "100", 10, "0.5", "55", "0"]
            return APP.HistoricalReplayProvider.parse_kline_rows([raw], "5m")[0]

        api_candle = candle(start)
        database_candle = candle(start + interval_ms)
        invalid_vision_candle = candle(start + 2 * interval_ms)
        invalid_vision_candle["high"] = 98.0

        class FakeVisionCache:
            def read_ohlcv_range(self, market, interval, start_ms, end_ms, symbol="BTCUSDT"):
                self.request = (market, interval, start_ms, end_ms, symbol)
                return [invalid_vision_candle]

        fake_cache = FakeVisionCache()
        audit = {}
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "binance_vision_archive.sqlite3").write_bytes(
                b"private-local-cache-placeholder"
            )
            with patch.object(APP.BINANCE_VISION_ARCHIVE, "default_cache_directory",
                              return_value=Path(temp)), \
                 patch.object(APP.BINANCE_VISION_ARCHIVE, "BinanceVisionLocalCache",
                              return_value=fake_cache), \
                 patch.object(APP, "read_ohlcv_range", return_value=[database_candle]), \
                 patch.object(APP.HistoricalReplayProvider, "_fetch_series",
                              return_value=[api_candle]):
                with self.assertRaisesRegex(ValueError, "thiếu 1 timestamp"):
                    APP.HistoricalReplayProvider._fetch_series_with_database(
                        "SPOT", "5m", start, start + 2 * interval_ms,
                        source_audit=audit,
                    )

        source = audit["SPOT:5m"]
        self.assertEqual(source["expected_rows"], 3)
        self.assertEqual(source["api_rows_returned"], 1)
        self.assertEqual(source["database_rows_used_count"], 1)
        self.assertEqual(source["api_rows_added_to_replay"], 1)
        self.assertEqual(source["vision_local_rows_available"], 0)
        self.assertEqual(source["vision_local_rows_rejected"], 1)
        self.assertEqual(source["missing_rows_after_fallback"], 1)
        self.assertEqual(source["source_mode"], "DATABASE_PLUS_API_FILL")
        self.assertFalse(source["vision_local_archive_records_used"])
        self.assertEqual(fake_cache.request[0:2], ("SPOT", "5m"))
    def test_local_collector_never_restores_or_syncs_monthly_github_releases(self):
        with tempfile.TemporaryDirectory() as temp:
            def fake_kline(manager, market, interval, *args, **kwargs):
                return {
                    "dataset": f"{market}:{interval}",
                    "status": "READY",
                    "inserted": 1,
                    "months": ["2026-12"],
                }
            with patch.object(MARKET_COLLECTOR, "restore_recent_months") as restore_remote, patch.object(MARKET_COLLECTOR, "sync_monthly_databases") as sync_remote, patch.object(MARKET_COLLECTOR, "_collect_klines_safely", side_effect=fake_kline), patch.object(MARKET_COLLECTOR, "_collect_funding", return_value={"dataset": "funding_rate", "status": "READY", "inserted": 1, "months": []}), patch.object(MARKET_COLLECTOR, "_collect_open_interest", return_value={"dataset": "open_interest", "status": "READY", "inserted": 1, "months": []}), patch.object(MARKET_COLLECTOR, "_collect_top_trader", return_value=[]):
                result = MARKET_COLLECTOR.collect(temp, token=None, collector_source="LOCAL_WINDOWS", local_only=True)
            self.assertEqual(result["status"], "SUCCESS")
            self.assertEqual(result["database_storage_mode"], "LOCAL_ONLY")
            self.assertEqual(result["sync"]["status"], "LOCAL_ONLY")
            self.assertFalse(result["sync"]["remote_restore_attempted"])
            self.assertFalse(result["sync"]["remote_sync_attempted"])
            restore_remote.assert_not_called()
            sync_remote.assert_not_called()
            local_manifest = MARKET_DB.MonthlyMarketDatabase(temp).write_local_manifest()
            self.assertEqual(local_manifest["storage_mode"], "LOCAL_ONLY")
            self.assertFalse(local_manifest["remote_release_sync_enabled"])

    def test_local_collector_cli_loads_saved_dpapi_token_for_github_database_sync(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(
                MARKET_COLLECTOR, "load_github_token_from_dpapi_file", return_value="saved-token",
            ) as load_token, patch.object(
                MARKET_COLLECTOR, "collect", return_value={"status": "SUCCESS"},
            ) as collect:
                exit_code = MARKET_COLLECTOR.main(["--root", temp])
            self.assertEqual(exit_code, 0)
            load_token.assert_called_once()
            args, kwargs = collect.call_args
            self.assertEqual(args[0], temp)
            self.assertEqual(args[1], "saved-token")
            self.assertFalse(kwargs["local_only"])

    def test_collector_continues_after_spot_endpoint_is_blocked_and_records_partial_run(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(MARKET_COLLECTOR, "restore_recent_months", return_value=[]), \
                 patch.object(MARKET_COLLECTOR, "_collect_klines",
                              side_effect=RuntimeError("HTTP 451 restricted location")), \
                 patch.object(MARKET_COLLECTOR, "_collect_funding", return_value={
                     "dataset": "funding_rate", "status": "READY", "inserted": 1,
                     "months": [],
                 }), \
                 patch.object(MARKET_COLLECTOR, "_collect_open_interest", return_value={
                     "dataset": "open_interest", "status": "READY", "inserted": 1,
                     "months": [],
                 }), \
                 patch.object(MARKET_COLLECTOR, "_collect_top_trader", return_value=[]), \
                 patch.object(MARKET_COLLECTOR, "sync_monthly_databases", return_value={
                     "status": "SYNCED", "partitions": [], "pending_months": [],
                 }):
                result = MARKET_COLLECTOR.collect(temp, "test-token")

            self.assertEqual(result["status"], "PARTIAL")
            self.assertEqual(result["capture_status"], "COLLECTOR_PARTIAL")
            self.assertEqual(len(result["failed_datasets"]), 8)
            self.assertTrue(all(item["status"] == "UNAVAILABLE" for item in result["datasets"][:8]))
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            inventory = MARKET_DB.inspect_database_inventory(temp)
            self.assertEqual(inventory["latest_collector_run"]["status"], "COLLECTOR_PARTIAL")
            details = inventory["latest_collector_run"]["details"]
            self.assertEqual(len(details["failed_datasets"]), 8)
            self.assertIn("HTTP 451", details["results"][0]["error"])

    def test_top_trader_history_is_attempted_without_an_api_key(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            now_ms = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            sample_time = now_ms - 60 * 60 * 1000
            calls = []

            def public_fetch(bases, path, params, *, api_key=None, timestamp_field=0,
                             limit=1000, max_pages=250):
                calls.append({"path": path, "api_key": api_key, "params": dict(params)})
                return ([{"timestamp": sample_time, "longShortRatio": "1.234"}], 1)

            with patch.object(MARKET_COLLECTOR, "_fetch_paged", side_effect=public_fetch):
                results = MARKET_COLLECTOR._collect_top_trader(manager, now_ms, api_key=None)

            self.assertEqual([item["status"] for item in results], ["READY", "READY"])
            self.assertEqual([item["dataset"] for item in results], [
                "top_trader_positions", "top_trader_accounts",
            ])
            self.assertEqual(len(calls), 2)
            self.assertTrue(all(item["api_key"] is None for item in calls))
            context = MARKET_DB.read_historical_metric_context(
                temp, sample_time - 1, sample_time + 1,
            )
            self.assertEqual(context["top_trader_positions_1h"][0]["longShortRatio"], 1.234)
            self.assertEqual(context["top_trader_accounts_1h"][0]["longShortRatio"], 1.234)

    def test_collector_metric_pagination_splits_period_windows_at_api_limit(self):
        period_ms = 5 * 60 * 1000
        start = 1_700_000_000_000
        end = start + period_ms * 1200 - 1
        source_rows = [
            {"timestamp": start + index * period_ms,
             "sumOpenInterest": str(2000 + index)}
            for index in range(1200)
        ]
        calls = []

        def paged(bases, path, params, api_key=None):
            calls.append(dict(params))
            return [
                dict(row) for row in source_rows
                if params["startTime"] <= row["timestamp"] <= params["endTime"]
            ]

        with patch.object(MARKET_COLLECTOR, "_get_json", side_effect=paged), \
             patch.object(MARKET_COLLECTOR.time, "sleep", return_value=None):
            rows, pages = MARKET_COLLECTOR._fetch_paged(
                MARKET_COLLECTOR.FUTURES_BASES,
                "/futures/data/openInterestHist",
                {"symbol": "BTCUSDT", "period": "5m",
                 "startTime": start, "endTime": end},
                timestamp_field="timestamp",
                limit=500,
                max_pages=10,
            )

        self.assertEqual(len(rows), 1200)
        self.assertEqual(pages, 3)
        self.assertEqual([int(row["timestamp"]) for row in rows],
                         [row["timestamp"] for row in source_rows])
        self.assertEqual(calls[0]["endTime"] + 1, calls[1]["startTime"])
        self.assertEqual(calls[1]["endTime"] + 1, calls[2]["startTime"])
        self.assertTrue(all(call["limit"] == 500 for call in calls))

    @staticmethod
    def _raw_kline(open_ms, interval_ms=15 * 60 * 1000):
        return [
            open_ms, "100.0", "105.0", "98.0", "103.0", "10.0",
            open_ms + interval_ms - 1, "1000.0", 42, "5.0", "500.0",
        ]

    def test_collector_holds_watermark_at_first_gap_and_recovers_after_backfill(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = MARKET_DB.MonthlyMarketDatabase(temp)
            base = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
            source = "BINANCE_USDM_PUBLIC_KLINES"
            market = "BINANCE_USDM_FUTURES"
            interval = "15m"
            manager.update_watermark(
                source=source, dataset="klines", market=market, interval=interval,
                last_open_time_ms=base, fetched_at_ms=base,
            )
            now_ms = base + 60 * 60 * 1000
            partial = [
                self._raw_kline(base + 15 * 60 * 1000),
                self._raw_kline(base + 45 * 60 * 1000),
            ]
            with patch.object(MARKET_COLLECTOR, "_fetch_paged", return_value=(partial, 1)):
                first = MARKET_COLLECTOR._collect_klines(
                    manager, "FUTURES", interval, now_ms, bootstrap_days=30,
                )
            self.assertEqual(first["status"], "GAP_DETECTED")
            self.assertEqual(first["gap_count"], 1)
            self.assertEqual(first["last_open_time_ms"], base + 15 * 60 * 1000)
            self.assertEqual(
                manager.latest_watermark(
                    source=source, dataset="klines", market=market, interval=interval,
                ),
                base + 15 * 60 * 1000,
            )

            recovered = [
                self._raw_kline(base + 30 * 60 * 1000),
                self._raw_kline(base + 45 * 60 * 1000),
            ]
            with patch.object(MARKET_COLLECTOR, "_fetch_paged", return_value=(recovered, 1)):
                second = MARKET_COLLECTOR._collect_klines(
                    manager, "FUTURES", interval, now_ms, bootstrap_days=30,
                )
            self.assertEqual(second["status"], "READY")
            self.assertEqual(second["last_open_time_ms"], base + 45 * 60 * 1000)
            self.assertEqual(
                manager.latest_watermark(
                    source=source, dataset="klines", market=market, interval=interval,
                ),
                base + 45 * 60 * 1000,
            )

            conn = sqlite3.connect(manager.db_path("2026-12"))
            try:
                rows = conn.execute(
                    "SELECT recovery_status FROM collection_gaps WHERE dataset='klines'"
                ).fetchall()
            finally:
                conn.close()
            self.assertEqual(rows, [("RECOVERED_BY_BACKFILL",)])


class BinanceMarketCollectorRequestTests(unittest.TestCase):
    def setUp(self):
        # Keep host-level 451 circuit state isolated between test cases.
        MARKET_COLLECTOR._reset_collector_request_state()

    def tearDown(self):
        MARKET_COLLECTOR._reset_collector_request_state()

    class FakeResponse:
        def __init__(self, status, payload=b"[]", headers=None):
            self.status = status
            self.payload = payload
            self.headers = headers or {}
            self.read_called = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size=-1):
            self.read_called = True
            return self.payload if size is None or size < 0 else self.payload[:size]

    def test_spot_bases_include_official_public_market_data_and_alternate_hosts(self):
        hosts = {base.rsplit("/", 1)[-1] for base in MARKET_COLLECTOR.SPOT_BASES}
        self.assertIn("data-api.binance.vision", hosts)
        self.assertIn("api-gcp.binance.com", hosts)
        self.assertIn("api3.binance.com", hosts)
        self.assertIn("api4.binance.com", hosts)
        self.assertNotIn("data-api.binance.vision", MARKET_COLLECTOR.FUTURES_BASES)

    def test_geo_blocked_host_is_not_retried_for_each_dataset_in_same_run(self):
        blocked_host = "https://blocked.example"
        working_host = "https://working.example"
        calls = []
        responses = [
            HTTPError(blocked_host + "/test", 451, "Unavailable", {}, None),
            self.FakeResponse(200, b"[]"),
            self.FakeResponse(200, b"[]"),
        ]

        def fake_urlopen(request, timeout):
            calls.append(request.full_url.split("/", 3)[2])
            response = responses[len(calls) - 1]
            if isinstance(response, HTTPError):
                raise response
            return response

        MARKET_COLLECTOR._reset_collector_request_state()
        try:
            with patch.object(MARKET_COLLECTOR, "urlopen", side_effect=fake_urlopen):
                first = MARKET_COLLECTOR._get_json(
                    (blocked_host, working_host), "/api/v3/klines", {"symbol": "BTCUSDT"},
                )
                second = MARKET_COLLECTOR._get_json(
                    (blocked_host, working_host), "/api/v3/klines", {"symbol": "BTCUSDT"},
                )

            self.assertEqual(first, [])
            self.assertEqual(second, [])
            self.assertEqual(calls, [
                "blocked.example", "working.example", "working.example",
            ])
            self.assertIn(blocked_host, MARKET_COLLECTOR.GEO_BLOCKED_BASES_THIS_RUN)
        finally:
            MARKET_COLLECTOR._reset_collector_request_state()

    def test_explicit_binance_location_restriction_stops_all_futures_hosts_for_run(self):
        calls = []
        message = (
            '{"code":0,"msg":"Service unavailable from a restricted location '
            "according to 'b. Eligibility' in https://www.binance.com/en/terms. "
            'Please contact customer service if you believe you received this message in error."}'
        )
        response = HTTPError(
            "https://fapi.binance.com/fapi/v1/klines",
            451,
            "Unavailable",
            {"Content-Type": "application/json", "Server": "CloudFront"},
            __import__("io").BytesIO(message.encode("utf-8")),
        )

        spot_response = self.FakeResponse(200, b"[]")

        def fake_urlopen(request, timeout):
            host = request.full_url.split("/", 3)[2]
            calls.append(host)
            if host == "fapi.binance.com":
                raise response
            if host == "data-api.binance.vision":
                return spot_response
            raise AssertionError(
                "Only the first Futures host and the independent Spot host should be requested."
            )

        MARKET_COLLECTOR._reset_collector_request_state()
        with patch.object(MARKET_COLLECTOR, "urlopen", side_effect=fake_urlopen):
            with self.assertRaises(MARKET_COLLECTOR.BinanceAPIRequestError) as caught:
                MARKET_COLLECTOR._get_json(
                    MARKET_COLLECTOR.FUTURES_BASES,
                    "/fapi/v1/klines",
                    {"symbol": "BTCUSDT", "interval": "1m"},
                )
            self.assertEqual(calls, ["fapi.binance.com"])
            self.assertEqual(
                MARKET_COLLECTOR.GEO_BLOCKED_BASES_THIS_RUN,
                set(MARKET_COLLECTOR.FUTURES_BASES),
            )
            attempt = caught.exception.endpoint_attempts[0]
            self.assertEqual(attempt["failure_class"], "GEO_RESTRICTED")
            self.assertTrue(attempt["location_restriction_confirmed"])
            self.assertIn("restricted location", attempt["response_body_preview"].lower())

            with self.assertRaises(MARKET_COLLECTOR.BinanceAPIRequestError) as skipped:
                MARKET_COLLECTOR._get_json(
                    MARKET_COLLECTOR.FUTURES_BASES,
                    "/futures/data/openInterestHist",
                    {"symbol": "BTCUSDT", "period": "5m"},
                )
            self.assertEqual(calls, ["fapi.binance.com"])
            metadata = MARKET_COLLECTOR._request_failure_metadata(skipped.exception)
            self.assertEqual(
                metadata["endpoint_failure_diagnostic"]["pattern"],
                "BINANCE_LOCATION_RESTRICTION_CONFIRMED",
            )
            self.assertEqual(
                metadata["endpoint_failure_diagnostic"]["skipped_endpoint_count"], 3,
            )
            spot_rows = MARKET_COLLECTOR._get_json(
                MARKET_COLLECTOR.SPOT_BASES,
                "/api/v3/klines",
                {"symbol": "BTCUSDT", "interval": "1m"},
            )
            self.assertEqual(spot_rows, [])
            self.assertTrue(spot_response.read_called)
            self.assertEqual(
                calls,
                ["fapi.binance.com", "data-api.binance.vision"],
            )
            self.assertNotIn(
                "https://data-api.binance.vision",
                MARKET_COLLECTOR.GEO_BLOCKED_BASES_THIS_RUN,
            )

    def test_collection_request_state_reset_clears_previous_geo_restriction_state(self):
        MARKET_COLLECTOR.GEO_BLOCKED_BASES_THIS_RUN.add("https://blocked.example")
        MARKET_COLLECTOR.BINANCE_LOCATION_RESTRICTION_CONFIRMED_THIS_RUN = True

        MARKET_COLLECTOR._reset_collector_request_state()

        self.assertEqual(MARKET_COLLECTOR.GEO_BLOCKED_BASES_THIS_RUN, set())
        self.assertFalse(MARKET_COLLECTOR.BINANCE_LOCATION_RESTRICTION_CONFIRMED_THIS_RUN)


    def test_get_json_fails_over_after_http_451_and_non_final_202(self):
        calls = []
        responses = [
            HTTPError("https://fapi.binance.com/test", 451, "Unavailable", {}, None),
            self.FakeResponse(202, b'{"accepted": true}'),
            self.FakeResponse(200, b"[]"),
        ]

        def fake_urlopen(request, timeout):
            calls.append(request.full_url.split("/", 3)[2])
            response = responses[len(calls) - 1]
            if isinstance(response, HTTPError):
                raise response
            return response

        with patch.object(MARKET_COLLECTOR, "urlopen", side_effect=fake_urlopen):
            rows = MARKET_COLLECTOR._get_json(
                MARKET_COLLECTOR.FUTURES_BASES,
                "/fapi/v1/klines",
                {"symbol": "BTCUSDT", "interval": "1m"},
            )

        self.assertEqual(rows, [])
        self.assertEqual(calls, [
            "fapi.binance.com", "fapi1.binance.com", "fapi2.binance.com",
        ])
        self.assertTrue(responses[1].read_called)
        self.assertTrue(responses[2].read_called)

    def test_get_json_rejects_non_array_200_payload_and_fails_over(self):
        responses = [
            self.FakeResponse(200, b'{"code": -1000, "msg": "temporary upstream error"}'),
            self.FakeResponse(200, b"[]"),
        ]
        calls = []

        def fake_urlopen(request, timeout):
            calls.append(request.full_url)
            return responses[len(calls) - 1]

        with patch.object(MARKET_COLLECTOR, "urlopen", side_effect=fake_urlopen):
            rows = MARKET_COLLECTOR._get_json(
                MARKET_COLLECTOR.FUTURES_BASES,
                "/fapi/v1/fundingRate",
                {"symbol": "BTCUSDT"},
            )

        self.assertEqual(rows, [])
        self.assertEqual(len(calls), 2)
        self.assertTrue(responses[0].read_called)
        self.assertTrue(responses[1].read_called)

    def test_get_json_exposes_structured_diagnostics_when_all_hosts_fail(self):
        responses = [
            HTTPError("https://fapi.binance.com/test", 451, "Unavailable", {}, None),
            self.FakeResponse(
                202, b'{"accepted": true, "token": "do-not-persist"}',
                headers={
                    "Server": "edge-proxy",
                    "Via": "egress-gateway",
                    "Content-Type": "application/json",
                    "X-MBX-APIKEY": "must-not-be-stored",
                },
            ),
            HTTPError("https://fapi2.binance.com/test", 451, "Unavailable", {}, None),
        ]
        calls = []

        def fake_urlopen(request, timeout):
            calls.append(request.full_url)
            response = responses[len(calls) - 1]
            if isinstance(response, HTTPError):
                raise response
            return response

        with patch.object(MARKET_COLLECTOR, "urlopen", side_effect=fake_urlopen):
            with self.assertRaises(MARKET_COLLECTOR.BinanceAPIRequestError) as caught:
                MARKET_COLLECTOR._get_json(
                    MARKET_COLLECTOR.FUTURES_BASES,
                    "/futures/data/openInterestHist",
                    {"symbol": "BTCUSDT", "period": "5m"},
                )

        error = caught.exception
        self.assertEqual(error.failure_class, "MIXED_ENDPOINT_FAILURE")
        self.assertEqual(
            [item.get("http_status") for item in error.endpoint_attempts],
            [451, 202, 451],
        )
        self.assertTrue(responses[1].read_called)
        self.assertEqual(
            [item["failure_class"] for item in error.endpoint_attempts],
            ["GEO_RESTRICTED", "NON_FINAL_HTTP_RESPONSE", "GEO_RESTRICTED"],
        )
        self.assertIn("HTTP 202", str(error))
        self.assertEqual(
            error.endpoint_attempts[1]["response_headers"]["server"], "edge-proxy",
        )
        self.assertEqual(
            error.endpoint_attempts[1]["response_headers"]["via"], "egress-gateway",
        )
        self.assertIn("accepted", error.endpoint_attempts[1]["response_body_preview"])
        self.assertIn("[REDACTED]", error.endpoint_attempts[1]["response_body_preview"])
        self.assertNotIn("do-not-persist", repr(error.endpoint_attempts))
        self.assertNotIn("must-not-be-stored", repr(error.endpoint_attempts))
        self.assertNotIn("X-MBX-APIKEY", repr(error.endpoint_attempts))
        metadata = MARKET_COLLECTOR._request_failure_metadata(error)
        self.assertEqual(
            metadata["endpoint_failure_diagnostic"]["pattern"],
            "GEO_RESTRICTED_AND_NON_FINAL_HOST_RESPONSES",
        )
        self.assertFalse(metadata["endpoint_failure_diagnostic"]["market_data_accepted"])
        summary = MARKET_COLLECTOR._collector_failure_diagnostics([
            {
                "dataset": "open_interest", "status": "UNAVAILABLE",
                **metadata,
            },
            {
                "dataset": "funding_rate", "status": "UNAVAILABLE",
                **metadata,
            },
        ])
        self.assertEqual(summary["failed_dataset_count"], 2)
        self.assertEqual(
            summary["failure_pattern_counts"]["GEO_RESTRICTED_AND_NON_FINAL_HOST_RESPONSES"],
            2,
        )
        self.assertIn(
            "HTTP 202 remains an unclassified non-final response",
            summary["interpretation"],
        )

    def test_get_json_stops_host_fallback_on_ip_rate_limit_and_keeps_retry_after(self):
        calls = []

        def rate_limited(request, timeout):
            calls.append(request.full_url)
            raise HTTPError(
                request.full_url, 429, "Too Many Requests",
                {"Retry-After": "30"}, None,
            )

        with patch.object(MARKET_COLLECTOR, "urlopen", side_effect=rate_limited):
            with self.assertRaises(MARKET_COLLECTOR.BinanceAPIRequestError) as caught:
                MARKET_COLLECTOR._get_json(
                    MARKET_COLLECTOR.FUTURES_BASES,
                    "/fapi/v1/fundingRate",
                    {"symbol": "BTCUSDT"},
                    api_key="LOCAL_READ_ONLY_KEY",
                )

        self.assertEqual(len(calls), 1)
        self.assertEqual(caught.exception.failure_class, "IP_RATE_LIMITED")
        self.assertIn("HTTP 429", str(caught.exception))
        self.assertIn("Retry-After=30", str(caught.exception))
        self.assertEqual(caught.exception.endpoint_attempts[0]["retry_after"], "30")
        self.assertNotIn("LOCAL_READ_ONLY_KEY", repr(caught.exception.endpoint_attempts))

    def test_klines_collection_result_carries_endpoint_failure_audit(self):
        with tempfile.TemporaryDirectory() as temp:
            error = MARKET_COLLECTOR.BinanceAPIRequestError(
                "HTTP 451",
                failure_class="GEO_RESTRICTED",
                endpoint_attempts=[{
                    "endpoint": "fapi.binance.com",
                    "http_status": 451,
                    "failure_class": "GEO_RESTRICTED",
                }],
            )
            with patch.object(MARKET_COLLECTOR, "_collect_klines", side_effect=error):
                result = MARKET_COLLECTOR._collect_klines_safely(
                    MARKET_DB.MonthlyMarketDatabase(temp),
                    "FUTURES", "1m", 1_800_000, bootstrap_days=7,
                )

        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertEqual(result["api_failure_class"], "GEO_RESTRICTED")
        self.assertEqual(result["endpoint_attempts"][0]["http_status"], 451)


class CollectorRuntimeAuditTests(unittest.TestCase):
    def test_collector_cli_returns_nonzero_when_collection_is_partial(self):
        with patch.object(MARKET_COLLECTOR, "collect", return_value={
            "status": "PARTIAL", "failed_datasets": ["open_interest"],
        }):
            self.assertEqual(MARKET_COLLECTOR.main(["--token", "test-token"]), 2)

    def test_collector_cli_returns_zero_when_collection_is_complete(self):
        with patch.object(MARKET_COLLECTOR, "collect", return_value={
            "status": "SUCCESS", "failed_datasets": [],
        }):
            self.assertEqual(MARKET_COLLECTOR.main(["--token", "test-token"]), 0)

    def test_local_collector_cli_does_not_load_or_require_a_github_token(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(MARKET_COLLECTOR, "collect", return_value={
                "status": "SUCCESS", "failed_datasets": [], "database_storage_mode": "LOCAL_ONLY",
            }) as collect, patch.object(MARKET_COLLECTOR, "load_github_token_from_dpapi_file") as token_loader:
                code = MARKET_COLLECTOR.main(["--local", "--root", temp])
            self.assertEqual(code, 0)
            token_loader.assert_not_called()
            self.assertIsNone(collect.call_args.args[1])
            self.assertTrue(collect.call_args.kwargs["local_only"])
            self.assertEqual(collect.call_args.kwargs["collector_source"], "LOCAL_WINDOWS")

    def test_local_collector_reads_the_apps_current_user_dpapi_token_format(self):
        self.assertEqual(
            MARKET_COLLECTOR.GITHUB_TOKEN_FILE_MAGIC,
            APP.GITHUB_TOKEN_FILE_MAGIC,
        )
        with tempfile.TemporaryDirectory() as temp:
            token_file = Path(temp) / "github_token.dpapi"
            token_file.write_bytes(
                MARKET_COLLECTOR.GITHUB_TOKEN_FILE_MAGIC + b"encrypted-test-payload",
            )
            token = MARKET_COLLECTOR.load_github_token_from_dpapi_file(
                token_file, unprotect=lambda payload: b"local-test-token",
            )
            self.assertEqual(token, "local-test-token")

            token_file.write_bytes(b"not-a-binance-token-file")
            with self.assertRaisesRegex(RuntimeError, "DPAPI format"):
                MARKET_COLLECTOR.load_github_token_from_dpapi_file(
                    token_file, unprotect=lambda payload: b"unused",
                )

    def test_local_collector_runtime_is_identified_without_host_identity(self):
        metadata = MARKET_COLLECTOR.collector_runtime_metadata(
            {}, collector="LOCAL_WINDOWS",
        )
        self.assertEqual(metadata["runner_environment"], "LOCAL")
        self.assertEqual(metadata["github_event_name"], "LOCAL_RUN")
        self.assertNotIn("runner_name", metadata)

    def test_runtime_metadata_identifies_runner_type_without_machine_identity(self):
        metadata = MARKET_COLLECTOR.collector_runtime_metadata({
            "RUNNER_ENVIRONMENT": "self-hosted",
            "RUNNER_OS": "Windows",
            "RUNNER_ARCH": "X64",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_RUN_ID": "50802000000",
            "RUNNER_NAME": "private-desktop-name",
            "GITHUB_TOKEN": "must-not-be-recorded",
        })
        self.assertEqual(metadata["runner_environment"], "self-hosted")
        self.assertEqual(metadata["runner_os"], "Windows")
        self.assertEqual(metadata["runner_arch"], "X64")
        self.assertEqual(metadata["github_event_name"], "workflow_dispatch")
        self.assertEqual(metadata["github_run_id"], "50802000000")
        self.assertNotIn("private-desktop-name", repr(metadata))
        self.assertNotIn("must-not-be-recorded", repr(metadata))
        self.assertNotIn("runner_name", metadata)

    def test_database_inventory_recognizes_current_and_legacy_collector_markers(self):
        stamp = int(datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
        for collector_marker in ("GITHUB_ACTIONS", "GITHUB_ACTIONS_SCHEDULED", "LOCAL_WINDOWS"):
            with self.subTest(collector_marker=collector_marker), tempfile.TemporaryDirectory() as temp:
                manager = MARKET_DB.MonthlyMarketDatabase(temp)
                manager.record_capture_run(
                    captured_at_ms=stamp, candle_count=0, metric_count=0,
                    details={"collector": collector_marker}, status="COLLECTOR_PARTIAL",
                )
                inventory = MARKET_DB.inspect_database_inventory(temp)
                self.assertIsNotNone(inventory["latest_collector_run"])
                self.assertEqual(
                    inventory["latest_collector_run"]["details"]["collector"],
                    collector_marker,
                )
    def test_collector_workflow_is_manual_only_and_cannot_upload_database_files(self):
        workflow_path = (
            Path(__file__).resolve().parent
            / ".github" / "workflows" / "collect-binance-market-data.yml"
        )
        source = workflow_path.read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", source)
        self.assertNotIn("schedule:", source)
        self.assertNotIn("push:", source)
        self.assertIn("contents: read", source)
        self.assertNotIn("contents: write", source)
        self.assertNotIn("GITHUB_TOKEN", source)
        self.assertIn("does not call Binance APIs", source)


class ReplayCollectorFreshnessAuditTests(unittest.TestCase):
    @staticmethod
    def _report(status, captured_at_ms, failed_datasets=None, failure_patterns=None):
        failed_datasets = failed_datasets or []
        return {
            "metadata": {
                "market_database": {
                    "inventory": {
                        "latest_collector_run": {
                            "run_id": "collector-test-run",
                            "captured_at_ms": captured_at_ms,
                            "status": status,
                            "details": {
                                "collector": "GITHUB_ACTIONS",
                                "failed_datasets": failed_datasets,
                                "failure_diagnostics": {
                                    "failed_dataset_count": len(failed_datasets),
                                    "api_failure_class_counts": {"MIXED_ENDPOINT_FAILURE": len(failed_datasets)},
                                    "failure_pattern_counts": failure_patterns or {},
                                },
                                "runtime": {
                                    "github_event_name": "schedule",
                                    "github_run_id": "51299999999",
                                    "runner_environment": "github-hosted",
                                },
                            },
                        },
                    },
                },
            },
        }

    def test_recent_partial_collector_is_not_reported_as_healthy(self):
        stamp = int(datetime(2026, 12, 23, 8, 30, tzinfo=timezone.utc).timestamp() * 1000)
        report = self._report(
            "COLLECTOR_PARTIAL",
            stamp,
            ["BINANCE_USDM_FUTURES:15m", "open_interest"],
            {"NON_FINAL_HTTP_202_RESPONSES": 2},
        )
        audit = REPLAY_RENDERER.build_collector_freshness_audit(
            report, now_ms=stamp + 30 * 60 * 1000,
        )
        self.assertEqual(audit["status"], "PARTIAL")
        self.assertEqual(audit["freshness_status"], "FRESH")
        self.assertEqual(audit["failed_dataset_count"], 2)
        self.assertEqual(audit["action_run_id"], "51299999999")
        self.assertEqual(audit["failure_pattern_counts"]["NON_FINAL_HTTP_202_RESPONSES"], 2)
        panel = REPLAY_RENDERER.build_collector_freshness_panel(audit)
        self.assertIn("BINANCE_COLLECTOR_FRESHNESS_AUDIT_1.0", panel)
        self.assertIn("BINANCE_USDM_FUTURES:15m", panel)
        self.assertIn("Status: PARTIAL", panel)

    def test_embedded_capture_run_raw_results_are_used_by_freshness_audit(self):
        stamp = int(datetime(2026, 12, 23, 8, 30, tzinfo=timezone.utc).timestamp() * 1000)
        report = self._report("COLLECTOR_SUCCESS", stamp)
        details = report["metadata"]["market_database"]["inventory"]["latest_collector_run"]["details"]
        details["collector"] = "LOCAL_WINDOWS"
        details["results"] = [
            {
                "dataset": "BINANCE_USDM_FUTURES:15m",
                "status": "READY",
                "inserted": 12,
                "months": ["2026-12"],
                "gap_count": 0,
            },
            {
                "dataset": "open_interest",
                "status": "READY",
                "inserted": 1270,
                "months": ["2026-12"],
            },
        ]

        audit = REPLAY_RENDERER.build_collector_freshness_audit(
            report, now_ms=stamp + 5 * 60 * 1000,
        )

        self.assertEqual(audit["collector_record_source"], "REPLAY_DATABASE_SNAPSHOT")
        self.assertEqual(audit["collector"], "LOCAL_WINDOWS")
        self.assertTrue(audit["dataset_results_recorded"])
        self.assertEqual(audit["inserted_row_count"], 1282)
        self.assertEqual(audit["inserted_datasets"], [
            {
                "dataset": "BINANCE_USDM_FUTURES:15m",
                "status": "READY",
                "inserted": 12,
                "months": ["2026-12"],
            },
            {
                "dataset": "open_interest",
                "status": "READY",
                "inserted": 1270,
                "months": ["2026-12"],
            },
        ])

    def test_newer_manifest_collector_run_supersedes_stale_replay_inventory_snapshot(self):
        snapshot_stamp = int(datetime(2026, 12, 23, 8, 30, tzinfo=timezone.utc).timestamp() * 1000)
        manifest_stamp = int(datetime(2026, 12, 23, 10, 7, tzinfo=timezone.utc).timestamp() * 1000)
        now_ms = int(datetime(2026, 12, 23, 10, 19, tzinfo=timezone.utc).timestamp() * 1000)
        report = self._report(
            "COLLECTOR_PARTIAL",
            snapshot_stamp,
            ["BINANCE_USDM_FUTURES:15m"],
            {"NON_FINAL_HTTP_202_RESPONSES": 1},
        )
        manifest = {
            "latest_collector_run": {
                "run_id": "manifest-collector-run",
                "captured_at_ms": manifest_stamp,
                "status": "COLLECTOR_PARTIAL",
                "details": {
                    "collector": "GITHUB_ACTIONS",
                    "failed_datasets": ["open_interest", "funding_rate"],
                    "dataset_results_recorded": True,
                    "dataset_results": [
                        {"dataset": "BINANCE_SPOT:1m", "status": "READY", "inserted": 19, "months": ["2026-12"]},
                        {"dataset": "open_interest", "status": "UNAVAILABLE", "inserted": 0},
                    ],
                    "restored_months": ["2026-11", "2026-12"],
                    "failure_diagnostics": {
                        "failed_dataset_count": 2,
                        "api_failure_class_counts": {"GEO_RESTRICTED": 2},
                        "failure_pattern_counts": {"BINANCE_LOCATION_RESTRICTION_CONFIRMED": 2},
                    },
                    "runtime": {
                        "github_event_name": "schedule",
                        "github_run_id": "51300000000",
                        "runner_environment": "github-hosted",
                    },
                },
            },
        }

        audit = REPLAY_RENDERER.build_collector_freshness_audit(
            report, now_ms=now_ms, manifest=manifest,
        )
        panel = REPLAY_RENDERER.build_collector_freshness_panel(audit)

        self.assertEqual(audit["status"], "PARTIAL")
        self.assertEqual(audit["collector_record_source"], "DATABASE_MANIFEST")
        self.assertEqual(audit["collector_capture_run_id"], "manifest-collector-run")
        self.assertEqual(audit["action_run_id"], "51300000000")
        self.assertEqual(audit["age_minutes"], 12.0)
        self.assertEqual(audit["failed_dataset_count"], 2)
        self.assertEqual(audit["failed_datasets"], ["open_interest", "funding_rate"])
        self.assertTrue(audit["dataset_results_recorded"])
        self.assertEqual(audit["inserted_row_count"], 19)
        self.assertEqual(audit["inserted_datasets"], [
            {"dataset": "BINANCE_SPOT:1m", "status": "READY", "inserted": 19, "months": ["2026-12"]}
        ])
        self.assertEqual(audit["restored_months"], ["2026-11", "2026-12"])
        self.assertIn("Record source: DATABASE_MANIFEST", panel)
        self.assertIn("Inserted rows total: 19", panel)
        self.assertIn("BINANCE_SPOT:1m: READY, inserted 19", panel)

    def test_older_manifest_collector_run_does_not_replace_newer_replay_snapshot(self):
        snapshot_stamp = int(datetime(2026, 12, 23, 10, 7, tzinfo=timezone.utc).timestamp() * 1000)
        manifest_stamp = int(datetime(2026, 12, 23, 8, 30, tzinfo=timezone.utc).timestamp() * 1000)
        now_ms = int(datetime(2026, 12, 23, 10, 19, tzinfo=timezone.utc).timestamp() * 1000)
        report = self._report("COLLECTOR_SUCCESS", snapshot_stamp)
        manifest = {
            "latest_collector_run": {
                "run_id": "older-manifest-run",
                "captured_at_ms": manifest_stamp,
                "status": "COLLECTOR_PARTIAL",
                "details": {"collector": "GITHUB_ACTIONS"},
            },
        }

        audit = REPLAY_RENDERER.build_collector_freshness_audit(
            report, now_ms=now_ms, manifest=manifest,
        )

        self.assertEqual(audit["collector_record_source"], "REPLAY_DATABASE_SNAPSHOT")
        self.assertEqual(audit["status"], "FRESH_SUCCESS")
        self.assertEqual(audit["action_run_id"], "51299999999")


    def test_successful_but_stale_collector_is_not_reported_as_fresh(self):
        stamp = int(datetime(2026, 12, 23, 6, 0, tzinfo=timezone.utc).timestamp() * 1000)
        report = self._report("COLLECTOR_SUCCESS", stamp)
        audit = REPLAY_RENDERER.build_collector_freshness_audit(
            report, now_ms=stamp + 91 * 60 * 1000,
        )
        self.assertEqual(audit["status"], "STALE_SUCCESS")
        self.assertEqual(audit["freshness_status"], "STALE")
        self.assertEqual(audit["age_minutes"], 91.0)

    def test_missing_collector_does_not_substitute_analysis_snapshot(self):
        audit = REPLAY_RENDERER.build_collector_freshness_audit(
            {"metadata": {"market_database": {"inventory": {}}}},
            now_ms=int(datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc).timestamp() * 1000),
        )
        self.assertEqual(audit["status"], "MISSING")
        self.assertEqual(audit["freshness_status"], "MISSING")
        self.assertIn("ANALYZE_SUCCESS", audit["scope_note"])

    def test_future_collector_timestamp_is_flagged(self):
        stamp = int(datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc).timestamp() * 1000)
        report = self._report("COLLECTOR_SUCCESS", stamp + 60_000)
        audit = REPLAY_RENDERER.build_collector_freshness_audit(report, now_ms=stamp)
        self.assertEqual(audit["status"], "FUTURE_TIMESTAMP")
        self.assertIsNone(audit["age_minutes"])





class CollectorReplayDatasetRelevanceAuditTests(unittest.TestCase):
    def test_collector_rows_are_mapped_to_replay_inputs_without_claiming_row_consumption(self):
        report = {
            "metadata": {
                "market_database": {
                    "ohlcv_source_audit": {
                        "SPOT:5m": {
                            "status": "READY",
                            "source_mode": "API_ONLY",
                            "api_records_used": True,
                            "database_records_used": False,
                        },
                        "FUTURES:5m": {
                            "status": "READY",
                            "source_mode": "API_ONLY",
                            "api_records_used": True,
                            "database_records_used": False,
                        },
                    },
                },
            },
            "summary": {
                "historical_metric_coverage": {
                    "historical_funding": {
                        "status": "READY",
                        "api_records_used": True,
                        "database_records_used": False,
                    },
                    "historical_open_interest": {
                        "status": "READY",
                        "api_records_used": True,
                        "database_records_used": True,
                    },
                },
            },
        }
        collector = {
            "dataset_results_recorded": True,
            "dataset_results": [
                {"dataset": "BINANCE_SPOT:1m", "status": "READY", "inserted": 212},
                {"dataset": "BINANCE_USDM_FUTURES:5m", "status": "READY", "inserted": 20},
                {"dataset": "open_interest", "status": "READY", "inserted": 5},
                {"dataset": "funding_rate", "status": "READY", "inserted": 0},
            ],
        }

        audit = REPLAY_RENDERER.build_collector_dataset_consumption_audit(report, collector)
        rows = {item["dataset"]: item for item in audit["datasets"]}

        self.assertEqual(rows["BINANCE_SPOT:1m"]["replay_relevance"], "NOT_IN_REPLAY_INPUTS")
        self.assertEqual(
            rows["BINANCE_USDM_FUTURES:5m"]["replay_relevance"],
            "API_ONLY_REPLAY_DATABASE_INSERT_NOT_CONSUMED",
        )
        self.assertEqual(
            rows["open_interest"]["replay_relevance"],
            "DATABASE_FALLBACK_USED_ROW_LINKAGE_UNPROVEN",
        )
        self.assertEqual(
            rows["funding_rate"]["replay_relevance"],
            "ZERO_NEW_ROWS_REPORTED_HISTORY_UNVERIFIED",
        )
        self.assertEqual(audit["inserted_dataset_count"], 3)
        self.assertFalse(audit["replay_engine_rerun"])


    def test_ohlcv_database_primary_source_is_not_labeled_as_fallback(self):
        report = {
            "metadata": {
                "market_database": {
                    "ohlcv_source_audit": {
                        "FUTURES:5m": {
                            "status": "READY",
                            "source_mode": "DATABASE_PLUS_API_FILL",
                            "api_records_used": True,
                            "database_records_used": True,
                        },
                        "SPOT:5m": {
                            "status": "READY",
                            "source_mode": "DATABASE_ONLY",
                            "api_records_used": False,
                            "database_records_used": True,
                        },
                    },
                },
            },
            "summary": {},
        }
        collector = {
            "dataset_results_recorded": True,
            "dataset_results": [
                {"dataset": "BINANCE_USDM_FUTURES:5m", "status": "READY", "inserted": 20},
                {"dataset": "BINANCE_SPOT:5m", "status": "READY", "inserted": 10},
            ],
        }

        audit = REPLAY_RENDERER.build_collector_dataset_consumption_audit(report, collector)
        rows = {item["dataset"]: item for item in audit["datasets"]}
        self.assertEqual(
            rows["BINANCE_USDM_FUTURES:5m"]["replay_relevance"],
            "LOCAL_DATABASE_PRIMARY_WITH_API_FILL_ROW_LINKAGE_UNPROVEN",
        )
        self.assertEqual(
            rows["BINANCE_SPOT:5m"]["replay_relevance"],
            "LOCAL_DATABASE_PRIMARY_ROW_LINKAGE_UNPROVEN",
        )

    def test_latest_collector_ohlcv_rows_are_exactly_linked_and_marked_consumed(self):
        captured = int(datetime(2026, 12, 23, 18, 7, tzinfo=timezone.utc).timestamp() * 1000)
        provenance = {
            "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
            "capture_runs": [{
                "capture_run_id": "latest-run",
                "capture_run_status": "COLLECTOR_SUCCESS",
                "collector": "LOCAL_WINDOWS",
                "captured_at_ms": captured,
                "dataset": "BINANCE_USDM_FUTURES:5m",
                "source_record_count": 635,
                "dataset_result_inserted": 635,
            }],
        }
        report = {
            "metadata": {
                "market_database": {
                    "ohlcv_source_audit": {
                        "FUTURES:5m": {
                            "status": "READY",
                            "source_mode": "DATABASE_PLUS_API_FILL",
                            "api_records_used": True,
                            "database_records_used": True,
                            "database_rows_used_count": 8641,
                            "row_lineage": {
                                "database_capture_provenance": provenance,
                            },
                        },
                    },
                },
            },
            "summary": {},
        }
        collector = {
            "collector_capture_run_id": "latest-run",
            "dataset_results_recorded": True,
            "dataset_results": [{
                "dataset": "BINANCE_USDM_FUTURES:5m",
                "status": "READY",
                "inserted": 635,
            }],
        }

        audit = REPLAY_RENDERER.build_collector_dataset_consumption_audit(report, collector)
        row = audit["datasets"][0]
        self.assertEqual(
            row["replay_relevance"],
            "LATEST_COLLECTOR_SQLITE_ROWS_EXACTLY_LINKED_AND_CONSUMED",
        )
        self.assertEqual(row["latest_collector_run_linked_sqlite_rows"], 635)
        self.assertEqual(row["latest_collector_run_link_status"], "EXACT_CAPTURE_RUN_LINKAGE")
        self.assertEqual(row["database_capture_provenance_status"], "FULL_EXACT_CAPTURE_RUN_LINKAGE")

    def test_zero_new_collector_rows_proves_existing_ohlcv_sqlite_history_consumption(self):
        provenance = {
            "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
            "replay_sqlite_row_count": 3214,
            "rows_with_exact_single_capture_run_link": 3214,
            "rows_without_exact_single_capture_run_link": 0,
            "capture_runs": [{
                "capture_run_id": "older-capture-run",
                "capture_run_status": "COLLECTOR_SUCCESS",
                "collector": "LOCAL_WINDOWS",
                "captured_at_ms": 1_798_120_000_000,
                "dataset": "BINANCE_USDM_FUTURES:15m",
                "source_record_count": 3214,
                "dataset_result_inserted": 3214,
            }],
        }
        report = {
            "metadata": {
                "market_database": {
                    "ohlcv_source_audit": {
                        "FUTURES:15m": {
                            "status": "READY",
                            "source_mode": "DATABASE_PLUS_API_FILL",
                            "api_records_used": True,
                            "database_records_used": True,
                            "database_rows_used_count": 3214,
                            "merged_rows": 3651,
                            "expected_rows": 3651,
                            "missing_rows_after_fallback": 0,
                            "row_lineage": {
                                "database_capture_provenance": provenance,
                            },
                        },
                    },
                },
            },
            "summary": {},
        }
        collector = {
            "collector_capture_run_id": "latest-zero-row-run",
            "dataset_results_recorded": True,
            "dataset_results": [{
                "dataset": "BINANCE_USDM_FUTURES:15m",
                "status": "READY",
                "inserted": 0,
            }],
        }

        dataset_audit = REPLAY_RENDERER.build_collector_dataset_consumption_audit(
            report, collector
        )
        dataset_row = dataset_audit["datasets"][0]
        self.assertEqual(
            dataset_row["replay_relevance"],
            "EXISTING_SQLITE_HISTORY_EXACTLY_LINKED_AND_CONSUMED_NO_NEW_COLLECTOR_ROWS",
        )
        self.assertEqual(dataset_row["latest_collector_run_linked_sqlite_rows"], 0)
        self.assertEqual(dataset_row["replay_sqlite_rows_exactly_linked_and_used"], 3214)
        self.assertEqual(dataset_row["latest_collector_run_link_status"], "NO_NEW_ROWS_THIS_RUN")

        coverage = REPLAY_RENDERER.build_replay_required_input_coverage_audit(
            report, collector
        )
        coverage_row = {
            item["input"]: item for item in coverage["inputs"]
        }["FUTURES:15m"]
        self.assertEqual(
            coverage_row["collector_state"],
            "NO_NEW_COLLECTOR_ROWS_EXISTING_SQLITE_HISTORY_EXACTLY_LINKED_AND_CONSUMED",
        )
        self.assertEqual(coverage_row["collector_linked_sqlite_rows"], 0)
        self.assertEqual(coverage_row["replay_sqlite_rows_exactly_linked_and_used"], 3214)
        self.assertIn("inserted 0 new rows", coverage_row["collector_consumption_evidence"])
        self.assertIn("3214 previously captured SQLite rows", coverage_row["collector_consumption_evidence"])


    def test_failed_zero_insert_collector_run_is_not_hidden_by_historical_sqlite_lineage(self):
        provenance = {
            "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
            "replay_sqlite_row_count": 3214,
            "rows_with_exact_single_capture_run_link": 3214,
            "rows_without_exact_single_capture_run_link": 0,
            "capture_runs": [{
                "capture_run_id": "older-capture-run",
                "capture_run_status": "COLLECTOR_SUCCESS",
                "collector": "LOCAL_WINDOWS",
                "captured_at_ms": 1_798_120_000_000,
                "dataset": "BINANCE_USDM_FUTURES:15m",
                "source_record_count": 3214,
                "dataset_result_inserted": 3214,
            }],
        }
        report = {
            "metadata": {
                "market_database": {
                    "ohlcv_source_audit": {
                        "FUTURES:15m": {
                            "status": "READY",
                            "source_mode": "DATABASE_PLUS_API_FILL",
                            "api_records_used": True,
                            "database_records_used": True,
                            "database_rows_used_count": 3214,
                            "row_lineage": {
                                "database_capture_provenance": provenance,
                            },
                        },
                    },
                },
            },
            "summary": {},
        }
        collector = {
            "collector_capture_run_id": "latest-failed-run",
            "dataset_results_recorded": True,
            "dataset_results": [{
                "dataset": "BINANCE_USDM_FUTURES:15m",
                "status": "FAILED",
                "inserted": 0,
            }],
        }

        audit = REPLAY_RENDERER.build_collector_dataset_consumption_audit(
            report, collector
        )
        row = audit["datasets"][0]
        self.assertEqual(row["replay_relevance"], "NO_ROWS_INSERTED")
        self.assertNotEqual(
            row["replay_relevance"],
            "EXISTING_SQLITE_HISTORY_EXACTLY_LINKED_AND_CONSUMED_NO_NEW_COLLECTOR_ROWS",
        )


    def test_latest_collector_metric_rows_are_linked_but_api_precedence_stays_unproven(self):
        provenance = {
            "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
            "capture_runs": [{
                "capture_run_id": "latest-run",
                "capture_run_status": "COLLECTOR_SUCCESS",
                "collector": "LOCAL_WINDOWS",
                "captured_at_ms": 1_798_049_269_491,
                "dataset": "open_interest",
                "source_record_count": 635,
                "dataset_result_inserted": 1270,
            }],
        }
        report = {
            "metadata": {
                "market_database": {"ohlcv_source_audit": {}},
                "historical_metric_source_integrity_audit": {
                    "datasets": {
                        "open_interest_15m": {
                            "database_capture_provenance": provenance,
                        },
                    },
                },
            },
            "summary": {
                "historical_metric_coverage": {
                    "historical_open_interest": {
                        "status": "READY",
                        "api_records_used": True,
                        "database_records_used": True,
                        "record_count": 8922,
                    },
                },
            },
        }
        collector = {
            "collector_capture_run_id": "latest-run",
            "dataset_results_recorded": True,
            "dataset_results": [{
                "dataset": "open_interest",
                "status": "READY",
                "inserted": 1270,
            }],
        }

        audit = REPLAY_RENDERER.build_collector_dataset_consumption_audit(report, collector)
        row = audit["datasets"][0]
        self.assertEqual(
            row["replay_relevance"],
            "LATEST_COLLECTOR_ROWS_LINKED_METRIC_API_PRECEDENCE_UNPROVEN",
        )
        self.assertEqual(row["latest_collector_run_linked_sqlite_rows"], 635)
        self.assertEqual(row["latest_collector_run_link_status"], "EXACT_CAPTURE_RUN_LINKAGE")

    def test_missing_dataset_insert_counts_are_not_claimed_as_consumed(self):
        audit = REPLAY_RENDERER.build_collector_dataset_consumption_audit(
            {"metadata": {}, "summary": {}},
            {
                "dataset_results_recorded": False,
                "dataset_results": [],
            },
        )

        self.assertEqual(audit["status"], "UNAVAILABLE")
        self.assertEqual(audit["datasets"], [])
        self.assertEqual(audit["inserted_dataset_count"], 0)

    def test_collector_panel_displays_replay_input_relevance(self):
        report = {
            "metadata": {
                "market_database": {
                    "ohlcv_source_audit": {},
                },
            },
            "summary": {},
        }
        collector = {
            "dataset_results_recorded": True,
            "dataset_results": [
                {"dataset": "BINANCE_SPOT:1m", "status": "READY", "inserted": 212},
            ],
        }
        collector["replay_dataset_relevance_audit"] = (
            REPLAY_RENDERER.build_collector_dataset_consumption_audit(report, collector)
        )
        panel = REPLAY_RENDERER.build_collector_freshness_panel(collector)

        self.assertIn("Replay input relevance:", panel)
        self.assertIn("BINANCE_SPOT:1m: NOT_IN_REPLAY_INPUTS", panel)


class ReplayRequiredInputCoverageAuditTests(unittest.TestCase):
    @staticmethod
    def _ready_report():
        start = "2026-12-01T00:00:00+00:00"
        end = "2026-12-20T00:00:00+00:00"
        ohlcv = {}
        for spec in REPLAY_RENDERER.REPLAY_REQUIRED_INPUT_SPECS:
            if spec["kind"] != "OHLCV":
                continue
            market, interval = spec["input"].split(":")
            ohlcv[spec["input"]] = {
                "market": market,
                "interval": interval,
                "source_mode": "API_ONLY",
                "api_request_status": "SUCCESS",
                "api_rows_returned": 100,
                "expected_rows": 100,
                "missing_rows_after_fallback": 0,
                "merged_rows": 100,
                "api_records_used": True,
                "database_records_used": False,
            }
        metric = {
            "historical_open_interest": {
                "status": "READY", "record_count": 30,
                "api_records_used": True, "database_records_used": False,
                "source_audit": {"api_records_used": True, "database_records_used": False},
            },
            "historical_funding": {
                "status": "READY", "record_count": 10,
                "api_records_used": True, "database_records_used": False,
                "source_audit": {"api_records_used": True, "database_records_used": False},
            },
            "historical_top_trader_positioning": {
                "status": "READY",
                "positions": {
                    "status": "READY", "record_count": 20,
                    "api_records_used": True, "database_records_used": False,
                    "source_audit": {"api_records_used": True, "database_records_used": False},
                },
                "accounts": {
                    "status": "READY", "record_count": 20,
                    "api_records_used": True, "database_records_used": False,
                    "source_audit": {"api_records_used": True, "database_records_used": False},
                },
            },
        }
        return {
            "metadata": {
                "selected_start_utc": start,
                "selected_end_utc": end,
                "market_database": {"ohlcv_source_audit": ohlcv},
            },
            "summary": {"historical_metric_coverage": metric},
        }

    def test_collector_registry_includes_spot_5m_replay_flow_fallback(self):
        self.assertIn(("SPOT", "5m", "ohlc"), MARKET_COLLECTOR.COLLECTOR_KLINE_DATASETS)
        self.assertIn("BINANCE_SPOT:5m", MARKET_COLLECTOR.configured_collector_dataset_ids())

    def test_required_input_audit_joins_exact_sqlite_consumption_evidence(self):
        report = self._ready_report()
        run_id = "collector-run-joined-audit"

        ohlcv_provenance = {
            "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
            "capture_runs": [{
                "capture_run_id": run_id,
                "capture_run_status": "COLLECTOR_SUCCESS",
                "dataset": "BINANCE_USDM_FUTURES:5m",
                "source_record_count": 20,
                "dataset_result_inserted": 20,
            }],
        }
        report["metadata"]["market_database"]["ohlcv_source_audit"]["FUTURES:5m"] = {
            "market": "FUTURES",
            "interval": "5m",
            "status": "READY",
            "source_mode": "DATABASE_PLUS_API_FILL",
            "api_records_used": True,
            "database_records_used": True,
            "database_rows_used_count": 100,
            "row_lineage": {"database_capture_provenance": ohlcv_provenance},
        }

        def metric_provenance(dataset, linked_rows, selected_rows, shadowed_rows):
            return {
                "database_capture_provenance": {
                    "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
                    "capture_runs": [{
                        "capture_run_id": run_id,
                        "capture_run_status": "COLLECTOR_SUCCESS",
                        "dataset": dataset,
                        "source_record_count": linked_rows,
                        "dataset_result_inserted": linked_rows,
                    }],
                },
                "source_selection_audit": {
                    "status": "PASS",
                    "latest_collector_capture_run_id": run_id,
                    "latest_collector_rows_in_database": linked_rows,
                    "latest_collector_rows_selected_from_database": selected_rows,
                    "latest_collector_rows_shadowed_by_api": shadowed_rows,
                    "merge_mismatch_count": 0,
                    "missing_merged_timestamp_count": 0,
                    "unexpected_merged_timestamp_count": 0,
                    "checks": {
                        "capture_run_matches": True,
                        "row_counts_reconcile": True,
                    },
                },
            }

        report["metadata"]["historical_metric_source_integrity_audit"] = {
            "datasets": {
                "open_interest_15m": metric_provenance(
                    "open_interest", linked_rows=6, selected_rows=4, shadowed_rows=2
                ),
                "top_trader_positions_1h": metric_provenance(
                    "top_trader_positions", linked_rows=4, selected_rows=0, shadowed_rows=4
                ),
            },
        }
        report["summary"]["historical_metric_coverage"]["historical_open_interest"].update({
            "api_records_used": True,
            "database_records_used": True,
        })
        report["summary"]["historical_metric_coverage"]["historical_top_trader_positioning"] = {
            "positions": {
                "status": "READY",
                "record_count": 20,
                "api_records_used": True,
                "database_records_used": True,
                "source_audit": [{
                    "endpoint": "top_trader_positions_1h",
                    "api_rows_returned": 20,
                }],
            },
            "accounts": {
                "status": "READY",
                "record_count": 20,
                "api_records_used": True,
                "database_records_used": False,
            },
        }

        collector = {
            "collector_capture_run_id": run_id,
            "dataset_results_recorded": True,
            "dataset_results": [
                {"dataset": "BINANCE_USDM_FUTURES:5m", "status": "READY", "inserted": 20},
                {"dataset": "open_interest", "status": "READY", "inserted": 12},
                {"dataset": "top_trader_positions", "status": "READY", "inserted": 4},
            ],
        }

        audit = REPLAY_RENDERER.build_replay_required_input_coverage_audit(report, collector)
        rows = {item["input"]: item for item in audit["inputs"]}

        self.assertEqual(
            rows["FUTURES:5m"]["collector_state"],
            "EXACT_SQLITE_ROWS_LINKED_AND_CONSUMED",
        )
        self.assertEqual(rows["FUTURES:5m"]["collector_linked_sqlite_rows"], 20)
        self.assertEqual(
            rows["historical_open_interest"]["collector_state"],
            "PARTIALLY_SELECTED_FROM_SQLITE",
        )
        self.assertEqual(rows["historical_open_interest"]["collector_sqlite_rows_selected"], 4)
        self.assertEqual(rows["historical_open_interest"]["collector_sqlite_rows_shadowed_by_api"], 2)
        self.assertIn("4/6 linked rows", rows["historical_open_interest"]["collector_consumption_evidence"])
        self.assertEqual(
            rows["historical_top_trader_positioning.positions"]["collector_state"],
            "ALL_LINKED_SQLITE_ROWS_SHADOWED_BY_API",
        )
        self.assertEqual(
            rows["historical_top_trader_positioning.positions"]["collector_sqlite_rows_selected"],
            0,
        )
        self.assertIn(
            "none selected",
            rows["historical_top_trader_positioning.positions"]["collector_consumption_evidence"],
        )

        panel = REPLAY_RENDERER.build_replay_required_input_coverage_table(audit)
        self.assertIn("SQLite / Replay evidence", panel)
        self.assertIn("SQLite selected 4/6 linked rows", panel)
        self.assertIn("API shadowed all 4 linked SQLite rows; none selected", panel)

    def test_required_input_audit_separates_collector_run_from_replay_api_coverage(self):
        report = self._ready_report()
        configured = set(MARKET_COLLECTOR.configured_collector_dataset_ids())
        results = [
            {"dataset": dataset, "status": "UNAVAILABLE", "inserted": 0}
            for dataset in configured
            if dataset != "BINANCE_SPOT:5m"
        ]
        collector = {
            "dataset_results_recorded": True,
            "dataset_results": results,
        }

        audit = REPLAY_RENDERER.build_replay_required_input_coverage_audit(report, collector)
        rows = {item["input"]: item for item in audit["inputs"]}
        spot = rows["SPOT:5m"]
        futures = rows["FUTURES:5m"]

        self.assertEqual(audit["status"], "READY")
        self.assertEqual(audit["replay_ready_input_count"], 11)
        self.assertTrue(spot["collector_configured"])
        self.assertEqual(spot["collector_state"], "CONFIGURED_NOT_RECORDED_IN_LATEST_RUN")
        self.assertEqual(spot["replay_snapshot_status"], "READY")
        self.assertEqual(spot["replay_source_mode"], "API_ONLY")
        self.assertEqual(futures["collector_state"], "UNAVAILABLE_IN_LATEST_RUN")
        self.assertEqual(futures["replay_snapshot_status"], "READY")
        self.assertEqual(audit["collector_missing_latest_run_record_count"], 1)
        self.assertEqual(audit["collector_unavailable_input_count"], 10)

    def test_required_input_audit_flags_dataset_absent_from_collector_registry(self):
        report = self._ready_report()
        collector = {"dataset_results_recorded": True, "dataset_results": []}
        with patch.object(
            REPLAY_RENDERER.MARKET_COLLECTOR,
            "configured_collector_dataset_ids",
            return_value=("BINANCE_USDM_FUTURES:5m",),
        ):
            audit = REPLAY_RENDERER.build_replay_required_input_coverage_audit(report, collector)
        rows = {item["input"]: item for item in audit["inputs"]}
        self.assertEqual(rows["SPOT:5m"]["collector_state"], "NOT_CONFIGURED_IN_COLLECTOR")
        self.assertEqual(rows["SPOT:5m"]["replay_snapshot_status"], "READY")
        self.assertEqual(audit["collector_not_configured_input_count"], 10)

    def test_required_input_audit_marks_one_minute_execution_not_applicable_over_45_days(self):
        report = self._ready_report()
        report["metadata"]["selected_start_utc"] = "2026-10-01T00:00:00+00:00"
        report["metadata"]["selected_end_utc"] = "2026-12-20T00:00:00+00:00"
        audit = REPLAY_RENDERER.build_replay_required_input_coverage_audit(
            report, {"dataset_results_recorded": True, "dataset_results": []}
        )
        rows = {item["input"]: item for item in audit["inputs"]}
        self.assertFalse(rows["FUTURES:1m"]["applicable_to_replay"])
        self.assertEqual(rows["FUTURES:1m"]["collector_state"], "NOT_APPLICABLE_FOR_REPLAY_RANGE")
        self.assertEqual(audit["applicable_input_count"], 10)

    def test_collector_panel_displays_required_input_coverage_table(self):
        report = self._ready_report()
        collector = {
            "dataset_results_recorded": True,
            "dataset_results": [],
        }
        collector["replay_required_input_coverage_audit"] = (
            REPLAY_RENDERER.build_replay_required_input_coverage_audit(report, collector)
        )
        panel = REPLAY_RENDERER.build_collector_freshness_panel(collector)
        self.assertIn("REPLAY_REQUIRED_INPUT_COVERAGE_AUDIT_1.0", panel)
        self.assertIn("Replay required-input coverage", panel)
        self.assertIn("SPOT:5m", panel)
        self.assertIn("API_ONLY", panel)


class ReplayDatabaseManifestFreshnessAuditTests(unittest.TestCase):
    def test_manifest_audit_separates_full_sqlite_input_lineage_from_post_sync_freshness(self):
        def captured_at(value):
            return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)

        report = {
            "metadata": {
                "selected_end_utc": "2026-12-24T13:00:00+00:00",
                "market_database": {
                    "ohlcv_source_audit": {
                        "FUTURES:5m": {
                            "database_rows_used_count": 10,
                            "row_lineage": {
                                "database_capture_provenance": {
                                    "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
                                    "replay_sqlite_row_count": 10,
                                    "rows_with_exact_single_capture_run_link": 10,
                                    "rows_with_collector_run_link": 8,
                                    "rows_with_non_collector_capture_run_link": 2,
                                    "capture_run_count": 2,
                                    "capture_runs": [
                                        {
                                            "capture_run_id": "collector-run",
                                            "capture_run_status": "COLLECTOR_SUCCESS",
                                            "captured_at_ms": captured_at("2026-12-24T10:00:00Z"),
                                            "source_record_count": 8,
                                        },
                                        {
                                            "capture_run_id": "analysis-run",
                                            "capture_run_status": "ANALYZE_SUCCESS",
                                            "captured_at_ms": captured_at("2026-12-24T11:00:00Z"),
                                            "source_record_count": 2,
                                        },
                                    ],
                                },
                            },
                        },
                        "FUTURES:1m": {
                            "database_rows_used_count": 5,
                            "row_lineage": {
                                "database_capture_provenance": {
                                    "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
                                    "replay_sqlite_row_count": 5,
                                    "rows_with_exact_single_capture_run_link": 5,
                                    "rows_with_collector_run_link": 5,
                                    "rows_with_non_collector_capture_run_link": 0,
                                    "capture_run_count": 1,
                                    "capture_runs": [{
                                        "capture_run_id": "collector-run-2",
                                        "capture_run_status": "COLLECTOR_SUCCESS",
                                        "captured_at_ms": captured_at("2026-12-24T11:30:00Z"),
                                        "source_record_count": 5,
                                    }],
                                },
                            },
                        },
                    },
                },
            },
        }
        manifest = {
            "updated_at_utc": "2026-12-24T12:00:00+00:00",
            "partitions": {"2026-12": {"synced_at_utc": "2026-12-24T12:00:00+00:00"}},
        }

        audit = REPLAY_RENDERER.build_database_manifest_freshness_audit(report, manifest)
        self.assertEqual(audit["database_input_lineage_status"], "FULL_EXACT_CAPTURE_RUN_LINKAGE")
        self.assertEqual(audit["database_input_row_reconciliation_status"], "PASS")
        self.assertEqual(audit["database_input_dataset_count"], 2)
        self.assertEqual(audit["database_input_sqlite_rows_consumed_count"], 15)
        self.assertEqual(audit["database_input_exact_capture_linked_rows_count"], 15)
        self.assertEqual(audit["database_input_collector_linked_rows_count"], 13)
        self.assertEqual(audit["database_input_non_collector_linked_rows_count"], 2)
        self.assertEqual(audit["database_input_unlinked_or_unproven_rows_count"], 0)
        self.assertEqual(audit["local_sqlite_capture_lineage_status"], "NOT_PROVEN")
        self.assertEqual(audit["local_sqlite_rows_after_manifest_sync_consumed_count"], 0)

        panel = REPLAY_RENDERER.build_database_manifest_freshness_panel(audit)
        self.assertIn("SQLite Replay input lineage: <strong>FULL_EXACT_CAPTURE_RUN_LINKAGE</strong>", panel)
        self.assertIn("Exact linked rows: 15/15", panel)
        self.assertIn("Collector-linked: 13", panel)
        self.assertIn("Analysis-capture-linked: 2", panel)
        self.assertIn("Local SQLite row lineage after manifest sync: NOT_PROVEN", panel)

    def test_manifest_audit_marks_sqlite_input_partial_when_provenance_row_count_mismatches(self):
        report = {
            "metadata": {
                "selected_end_utc": "2026-12-24T13:00:00+00:00",
                "market_database": {
                    "ohlcv_source_audit": {
                        "FUTURES:5m": {
                            "database_rows_used_count": 3,
                            "row_lineage": {
                                "database_capture_provenance": {
                                    "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
                                    "replay_sqlite_row_count": 2,
                                    "rows_with_exact_single_capture_run_link": 2,
                                    "rows_with_collector_run_link": 2,
                                    "rows_with_non_collector_capture_run_link": 0,
                                    "capture_run_count": 1,
                                    "capture_runs": [],
                                },
                            },
                        },
                    },
                },
            },
        }
        audit = REPLAY_RENDERER.build_database_manifest_freshness_audit(
            report, {"updated_at_utc": "2026-12-24T12:00:00+00:00", "partitions": {}}
        )
        self.assertEqual(audit["database_input_lineage_status"], "PARTIAL_OR_UNKNOWN_CAPTURE_RUN_LINKAGE")
        self.assertEqual(audit["database_input_row_reconciliation_status"], "FAIL")
        self.assertEqual(audit["database_input_reconciliation_mismatch_count"], 1)
        self.assertEqual(audit["database_input_unlinked_or_unproven_rows_count"], 1)
    def test_manifest_synced_after_replay_cutoff_is_flagged_without_claiming_consumption(self):
        report = {
            "metadata": {
                "selected_end_utc": "2026-12-23T09:02:14.690000+00:00",
            },
        }
        manifest = {
            "updated_at_utc": "2026-12-23T10:07:05.369505+00:00",
            "partitions": {
                "2026-11": {"synced_at_utc": "2026-12-21T13:08:26.026002+00:00"},
                "2026-12": {"synced_at_utc": "2026-12-23T10:07:05.243309+00:00"},
            },
        }
        audit = REPLAY_RENDERER.build_database_manifest_freshness_audit(report, manifest)

        self.assertEqual(audit["status"], "MANIFEST_SYNC_AFTER_REPLAY_CUTOFF")
        self.assertTrue(audit["manifest_updated_after_replay_cutoff"])
        self.assertEqual(audit["partitions_synced_after_replay_cutoff"], [{
            "month": "2026-12",
            "synced_at_utc": "2026-12-23T10:07:05.243309+00:00",
        }])
        self.assertEqual(audit["data_available_after_replay_cutoff"], "UNKNOWN")
        self.assertEqual(audit["newer_database_data_consumed_by_replay"], "NOT_PROVEN")
        self.assertFalse(audit["replay_engine_rerun"])

        panel = REPLAY_RENDERER.build_database_manifest_freshness_panel(audit)
        self.assertIn("BINANCE_DATABASE_MANIFEST_FRESHNESS_AUDIT_1.0", panel)
        self.assertIn("MANIFEST_SYNC_AFTER_REPLAY_CUTOFF", panel)
        self.assertIn("Newer database data consumed by Replay: NOT_PROVEN", panel)

    def test_manifest_audit_proves_exact_local_ohlcv_rows_consumed_after_manifest_sync(self):
        cutoff = "2026-12-24T10:14:08.848000+00:00"
        manifest_sync = "2026-12-23T15:58:24.180617+00:00"
        collector_capture = "2026-12-23T18:07:49.491000+00:00"
        captured_ms = int(datetime.fromisoformat(
            collector_capture.replace("Z", "+00:00")
        ).timestamp() * 1000)
        report = {
            "metadata": {
                "selected_end_utc": cutoff,
                "market_database": {
                    "ohlcv_source_audit": {
                        "FUTURES:5m": {
                            "database_rows_used_count": 8641,
                            "row_lineage": {
                                "database_capture_provenance": {
                                    "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
                                    "capture_runs": [{
                                        "capture_run_id": "local-collector-run",
                                        "capture_run_status": "COLLECTOR_SUCCESS",
                                        "collector": "LOCAL_WINDOWS",
                                        "captured_at_ms": captured_ms,
                                        "dataset": "BINANCE_USDM_FUTURES:5m",
                                        "source_record_count": 635,
                                        "dataset_result_inserted": 635,
                                    }],
                                },
                            },
                        },
                    },
                },
            },
        }
        manifest = {
            "updated_at_utc": manifest_sync,
            "partitions": {
                "2026-12": {"synced_at_utc": manifest_sync},
            },
        }

        audit = REPLAY_RENDERER.build_database_manifest_freshness_audit(report, manifest)
        self.assertEqual(audit["status"], "REPLAY_CUTOFF_AT_OR_AFTER_MANIFEST_SYNC")
        self.assertEqual(
            audit["local_sqlite_capture_lineage_status"],
            "PROVEN_LOCAL_SQLITE_ROWS_AFTER_MANIFEST_SYNC_CONSUMED",
        )
        self.assertEqual(audit["local_sqlite_rows_after_manifest_sync_consumed_count"], 635)
        self.assertEqual(audit["local_sqlite_capture_runs_after_manifest_sync_consumed_count"], 1)
        self.assertEqual(
            audit["newer_database_data_consumed_by_replay"],
            "PROVEN_EXACT_CAPTURE_RUN_LINKED_SQLITE_OHLCV_ROWS_AFTER_MANIFEST_SYNC",
        )
        self.assertEqual(
            audit["local_sqlite_capture_evidence"][0]["capture_run_id"],
            "local-collector-run",
        )
        self.assertFalse(audit["replay_engine_rerun"])

        panel = REPLAY_RENDERER.build_database_manifest_freshness_panel(audit)
        self.assertIn("Exact linked OHLCV rows consumed after manifest sync: 635", panel)
        self.assertIn("PROVEN_EXACT_CAPTURE_RUN_LINKED_SQLITE_OHLCV_ROWS_AFTER_MANIFEST_SYNC", panel)

    def test_manifest_audit_does_not_count_analysis_snapshots_or_post_cutoff_rows(self):
        cutoff = "2026-12-24T10:14:08.848000+00:00"
        captured_after_cutoff = int(datetime(
            2026, 12, 24, 10, 15, tzinfo=timezone.utc,
        ).timestamp() * 1000)
        report = {
            "metadata": {
                "selected_end_utc": cutoff,
                "market_database": {
                    "ohlcv_source_audit": {
                        "FUTURES:5m": {
                            "database_rows_used_count": 1,
                            "row_lineage": {
                                "database_capture_provenance": {
                                    "status": "FULL_EXACT_CAPTURE_RUN_LINKAGE",
                                    "capture_runs": [{
                                        "capture_run_id": "post-cutoff-run",
                                        "capture_run_status": "ANALYZE_SUCCESS",
                                        "collector": None,
                                        "captured_at_ms": captured_after_cutoff,
                                        "dataset": "BINANCE_USDM_FUTURES:5m",
                                        "source_record_count": 1,
                                    }],
                                },
                            },
                        },
                    },
                },
            },
        }
        manifest = {"updated_at_utc": "2026-12-23T15:58:24+00:00", "partitions": {}}
        audit = REPLAY_RENDERER.build_database_manifest_freshness_audit(report, manifest)
        self.assertEqual(audit["local_sqlite_rows_after_manifest_sync_consumed_count"], 0)
        self.assertEqual(audit["local_sqlite_capture_lineage_status"], "NOT_PROVEN")
        self.assertEqual(audit["newer_database_data_consumed_by_replay"], "NOT_PROVEN")

    def test_manifest_sync_at_replay_cutoff_is_not_classified_as_newer(self):
        cutoff = "2026-12-23T09:02:14+00:00"
        report = {"metadata": {"selected_end_utc": cutoff}}
        manifest = {
            "updated_at_utc": cutoff,
            "partitions": {
                "2026-12": {"synced_at_utc": "2026-12-23T09:02:14+00:00"},
            },
        }
        audit = REPLAY_RENDERER.build_database_manifest_freshness_audit(report, manifest)

        self.assertEqual(audit["status"], "REPLAY_CUTOFF_AT_OR_AFTER_MANIFEST_SYNC")
        self.assertFalse(audit["manifest_updated_after_replay_cutoff"])
        self.assertEqual(audit["partitions_synced_after_replay_cutoff"], [])

    def test_missing_manifest_and_invalid_replay_cutoff_remain_explicit(self):
        missing = REPLAY_RENDERER.build_database_manifest_freshness_audit(
            {"metadata": {"selected_end_utc": "2026-12-23T09:02:14+00:00"}},
            None,
        )
        invalid_cutoff = REPLAY_RENDERER.build_database_manifest_freshness_audit(
            {"metadata": {"selected_end_utc": "not-a-timestamp"}},
            {"updated_at_utc": "2026-12-23T10:07:05+00:00", "partitions": {}},
        )

        self.assertEqual(missing["status"], "MANIFEST_MISSING")
        self.assertEqual(missing["manifest_updated_after_replay_cutoff"], None)
        self.assertEqual(invalid_cutoff["status"], "INVALID_REPLAY_CUTOFF")
        self.assertEqual(invalid_cutoff["manifest_updated_after_replay_cutoff"], None)


class CandidateSnapshotCsvRecoveryTests(unittest.TestCase):
    def test_non_reversal_context_recovery_requires_unique_exact_candidate_row(self):
        candidate_utc = "2026-12-20T10:00:00+00:00"
        candidate_ms = int(datetime.fromisoformat(candidate_utc).timestamp() * 1000)
        plan = {
            "setup_id": "CSV:BREAKOUT:1",
            "source_code": "BREAKOUT_EARLY",
            "side": "LONG",
            "entry_authority": "V2_ENTRY_CANDIDATE",
            "structural_ready": True,
            "entry_min": 99.0,
            "entry_max": 101.0,
            "stop_loss": 95.0,
            "take_profit_1": 110.0,
            "risk_reward_1": 2.25,
            "risk_pct": 0.55,
            "score": 76,
        }
        fieldnames = [
            "time_utc", "close_time_ms", "entry_decision_candidate_setup_id",
            "entry_decision_source", "entry_decision_candidate_setup_is_new",
            "entry_decision_candidate_setup_bars_seen", "entry_decision_selected_plan_json",
            "entry_decision_state", "decision_engine_v2_state",
            "structure_15m", "structure_1h", "structure_4h", "structure_1d",
            "daily_bias", "decision_engine_v2_daily_bias",
            "flow_spot_15m", "flow_spot_1h", "flow_spot_4h",
            "flow_futures_15m", "flow_futures_1h",
            "decision_engine_v2_open_interest_delta_15m",
            "decision_engine_v2_funding_rate_percent",
            "decision_engine_v2_top_trader_positions_ratio",
            "decision_engine_v2_atr_15m", "decision_engine_v2_atr_4h",
            "price", "replay_high", "replay_low", "replay_close",
            "decision_engine_v2_breakout_state", "decision_engine_v2_breakout_direction",
            "decision_engine_v2_breakout_level", "radar_status", "range_high", "range_low",
        ]
        rows = [
            {
                "time_utc": candidate_utc,
                "close_time_ms": str(candidate_ms),
                "entry_decision_candidate_setup_id": "CSV:BREAKOUT:1",
                "entry_decision_source": "BREAKOUT_EARLY",
                "entry_decision_candidate_setup_is_new": "True",
                "entry_decision_candidate_setup_bars_seen": "1",
                "entry_decision_selected_plan_json": json.dumps(plan),
                "entry_decision_state": "STRUCTURAL_CANDIDATE_REPLAY_ONLY",
                "decision_engine_v2_state": "ENTRY_CANDIDATE",
                "structure_15m": "BULLISH_HH_HL",
                "structure_1h": "BULLISH_HH_HL",
                "structure_4h": "BULLISH_HH_HL",
                "structure_1d": "BULLISH_HH_HL",
                "daily_bias": "BULLISH",
                "decision_engine_v2_daily_bias": "BULLISH",
                "flow_spot_15m": "BULLISH",
                "flow_spot_1h": "BULLISH",
                "flow_spot_4h": "BULLISH",
                "flow_futures_15m": "BULLISH",
                "flow_futures_1h": "BULLISH",
                "decision_engine_v2_open_interest_delta_15m": "125.5",
                "decision_engine_v2_funding_rate_percent": "0.001",
                "decision_engine_v2_top_trader_positions_ratio": "1.25",
                "decision_engine_v2_atr_15m": "2.4",
                "decision_engine_v2_atr_4h": "12",
                "price": "103",
                "replay_high": "104",
                "replay_low": "101.5",
                "replay_close": "103",
                "decision_engine_v2_breakout_state": "EARLY_BREAKOUT",
                "decision_engine_v2_breakout_direction": "BULLISH",
                "decision_engine_v2_breakout_level": "104",
                "radar_status": "PRE_BREAKOUT_WATCH",
                "range_high": "104",
                "range_low": "96",
            },
            {
                "time_utc": "2026-12-20T10:15:00+00:00",
                "close_time_ms": str(candidate_ms + 900_000),
                "entry_decision_candidate_setup_id": "CSV:BREAKOUT:1",
                "entry_decision_source": "BREAKOUT_EARLY",
                "entry_decision_candidate_setup_is_new": "False",
                "entry_decision_candidate_setup_bars_seen": "2",
                "entry_decision_selected_plan_json": json.dumps(plan),
                "decision_engine_v2_breakout_state": "FAILED_BREAKOUT",
                "structure_1h": "BEARISH_LH_LL",
                "flow_spot_15m": "BEARISH",
            },
            {
                "time_utc": candidate_utc,
                "close_time_ms": str(candidate_ms),
                "entry_decision_candidate_setup_id": "CSV:DUPLICATE:1",
                "entry_decision_source": "TREND",
                "entry_decision_candidate_setup_is_new": "True",
                "entry_decision_selected_plan_json": json.dumps({
                    **plan, "setup_id": "CSV:DUPLICATE:1", "source_code": "TREND",
                }),
            },
            {
                "time_utc": candidate_utc,
                "close_time_ms": str(candidate_ms),
                "entry_decision_candidate_setup_id": "CSV:DUPLICATE:1",
                "entry_decision_source": "TREND",
                "entry_decision_candidate_setup_is_new": "True",
                "entry_decision_selected_plan_json": json.dumps({
                    **plan, "setup_id": "CSV:DUPLICATE:1", "source_code": "TREND",
                }),
            },
        ]
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

        report = {
            "summary": {
                "entry_decision_ohlc_execution_audit": {
                    "cases": [
                        {
                            "setup_id": "CSV:BREAKOUT:1",
                            "source": "BREAKOUT_EARLY",
                            "side": "LONG",
                            "candidate_time_ms": candidate_ms,
                            "candidate_time_utc": candidate_utc,
                            "outcome": "STOP_BEFORE_TP1",
                        },
                        {
                            "setup_id": "CSV:MISSING:1",
                            "source": "TREND",
                            "side": "LONG",
                            "candidate_time_ms": candidate_ms + 1_800_000,
                            "candidate_time_utc": "2026-12-20T10:30:00+00:00",
                            "outcome": "TP2_REACHED_AFTER_TP1",
                        },
                        {
                            "setup_id": "CSV:DUPLICATE:1",
                            "source": "TREND",
                            "side": "LONG",
                            "candidate_time_ms": candidate_ms,
                            "candidate_time_utc": candidate_utc,
                            "outcome": "STOP_BEFORE_TP1",
                        },
                    ],
                },
            },
        }
        audit = REPLAY_RENDERER.recover_candidate_contexts_from_replay_csv(
            report, buffer.getvalue(),
        )
        cases = report["summary"]["entry_decision_ohlc_execution_audit"]["cases"]
        recovered = cases[0]["candidate_context"]
        self.assertEqual(audit["status"], "READY")
        self.assertEqual(audit["restored_context_count"], 1)
        self.assertEqual(audit["recovery_counts"]["no_exact_row"], 1)
        self.assertEqual(audit["recovery_counts"]["duplicate_exact_rows"], 1)
        self.assertEqual(recovered["snapshot_time_utc"], candidate_utc)
        self.assertEqual(recovered["candidate_time_ms"], candidate_ms)
        self.assertEqual(recovered["source_code"], "BREAKOUT_EARLY")
        self.assertEqual(recovered["structure_1h"], "BULLISH_HH_HL")
        self.assertEqual(recovered["flow_alignment_state"], "ALL_KNOWN_LANES_SUPPORT")
        self.assertEqual(recovered["open_interest_delta_15m"], 125.5)
        self.assertEqual(recovered["breakout_context"]["decision_engine_v2_breakout_state"], "EARLY_BREAKOUT")
        self.assertNotIn("outcome", recovered)
        self.assertNotIn("entry_time_utc", recovered)
        self.assertFalse(audit["future_rows_used"])
        self.assertFalse(audit["replay_engine_rerun"])
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])
        self.assertNotIn("candidate_context", cases[1])
        self.assertNotIn("candidate_context", cases[2])


class ReplayAccountingAuditTests(unittest.TestCase):
    @staticmethod
    def _report():
        execution = {
            "model": "CLOSED_1M_OHLC_TOUCH_PROXY_NOT_VERIFIED_ORDER_FILL",
            "candidate_setups": 1,
            "valid_plan_count": 1,
            "invalid_plan_count": 0,
            "estimated_entry_zone_touched_count": 1,
            "verified_fill_count": 0,
            "outcome_counts": {"STOP_BEFORE_TP1": 1},
            "cohort_breakdowns": {
                "by_source": {
                    "REVERSAL_EARLY": {"case_count": 1},
                },
            },
            "reversal_early_quality_diagnostic": {
                "cohort_counts": {
                    "reversal_early_total": 1,
                    "stop_before_tp1": 0,
                    "tp1_reached": 1,
                    "unresolved_or_ambiguous_excluded": 0,
                    "resolved_directional_denominator": 1,
                },
            },
        }
        summary = {
            "replay_bars_15m": 3,
            "event_count": 2,
            "decision_engine_v2_state_counts": {"WAIT_SETUP": 2, "STRUCTURAL_CANDIDATE": 1},
            "decision_engine_v2_entry_state_counts": {"WAIT_NO_VALID_ENTRY": 2, "STRUCTURAL_CANDIDATE_REPLAY_ONLY": 1},
            "decision_engine_v2_reversal_long_state_counts": {"WAIT_SWEEP": 3},
            "decision_engine_v2_reversal_short_state_counts": {"WAIT_SWEEP": 3},
            "decision_engine_v2_breakout_state_counts": {"NO_COMPRESSION": 3},
            "decision_engine_v2_trend_state_counts": {"WAIT_ALIGNMENT": 3},
            "entry_decision_structural_candidate_bars": 1,
            "decision_engine_v2_candidate_bars": 1,
            "entry_decision_selected_side_counts": {"LONG": 1},
            "entry_decision_selected_source_counts": {"REVERSAL_EARLY": 1},
            "entry_decision_ohlc_execution_audit": execution,
        }
        return {"summary": summary, "events": [{}, {}]}

    def test_consistent_replay_aggregates_pass(self):
        report = self._report()
        audit = REPLAY_RENDERER.build_replay_accounting_audit(report)

        self.assertEqual(audit["status"], "PASS")
        self.assertEqual(audit["failed_check_count"], 0)
        self.assertEqual(audit["missing_check_count"], 0)
        self.assertEqual(audit["execution_semantics"]["verified_fill_count"], 0)
        self.assertFalse(audit["replay_engine_rerun"])
        self.assertFalse(audit["entry_stop_logic_changed"])

    def test_count_mismatches_fail_and_name_the_failed_checks(self):
        report = self._report()
        report["summary"]["decision_engine_v2_state_counts"] = {"WAIT_SETUP": 2}
        report["summary"]["entry_decision_ohlc_execution_audit"]["outcome_counts"] = {}

        audit = REPLAY_RENDERER.build_replay_accounting_audit(report)

        self.assertEqual(audit["status"], "FAIL")
        self.assertIn(
            "decision_engine_v2_state_counts_sum_matches_replay_bars",
            audit["failed_checks"],
        )
        self.assertIn("execution_outcomes_match_candidate_setups", audit["failed_checks"])

    def test_missing_aggregates_are_incomplete_not_silently_passed(self):
        audit = REPLAY_RENDERER.build_replay_accounting_audit({"summary": {}, "events": []})

        self.assertEqual(audit["status"], "INCOMPLETE")
        self.assertGreater(audit["missing_check_count"], 0)
        self.assertEqual(audit["failed_check_count"], 0)

    def test_accounting_panel_discloses_proxy_fill_semantics(self):
        audit = REPLAY_RENDERER.build_replay_accounting_audit(self._report())
        panel = REPLAY_RENDERER.build_replay_accounting_panel(audit)

        self.assertIn("REPLAY_ACCOUNTING_AUDIT_1.0", panel)
        self.assertIn('id="replayAccountingAuditSummary"', panel)
        self.assertIn("Verified fills recorded: 0", panel)


class ReplaySourceFingerprintAuditTests(unittest.TestCase):
    def _make_project(self, root):
        contents = {
            "binance 1.0.py": b"main replay source",
            "binance_decision_engine.py": b"decision engine source",
            "binance_market_database.py": b"market database source",
            "binance_vision_archive.py": b"vision archive source",
        }
        for name, payload in contents.items():
            (root / name).write_bytes(payload)
        fingerprints = {
            "binance_1_0_py_sha256": APP.file_sha256(root / "binance 1.0.py"),
            "binance_decision_engine_py_sha256": APP.file_sha256(root / "binance_decision_engine.py"),
            "binance_market_database_py_sha256": APP.file_sha256(root / "binance_market_database.py"),
            "binance_vision_archive_py_sha256": APP.file_sha256(root / "binance_vision_archive.py"),
            "embedded_replay_engine_sha256": "a" * 64,
        }
        report = {
            "metadata": {
                "source_revision": "LOCAL_SHA256:" + fingerprints["binance_1_0_py_sha256"],
                "source_revision_kind": "LOCAL_SOURCE_SHA256",
                "source_fingerprints": fingerprints,
                "decision_engine_version": "V2",
                "decision_engine_authority": "DECISION_ENGINE_V2_ONLY",
                "historical_metric_coverage": {
                    "historical_open_interest": {"database_records_used": True},
                },
                "binance_vision_local_archive": {
                    "status": "NOT_USED",
                    "cache_status": "NOT_FOUND",
                },
            },
        }
        return report, fingerprints

    def test_all_consumed_sources_match_and_unused_vision_is_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report, _ = self._make_project(root)
            audit = REPLAY_RENDERER.build_replay_source_fingerprint_audit(report, root)

        self.assertEqual(audit["status"], "PASS")
        self.assertEqual(audit["matched_source_count"], 4)
        self.assertEqual(audit["source_revision_check"]["status"], "MATCH")
        self.assertEqual(audit["sources"]["binance_vision_archive_py_sha256"]["use_status"], "NOT_USED")
        self.assertEqual(audit["embedded_replay_engine"]["verification_status"], "NOT_RECOMPUTED_BY_RENDERER")

    def test_used_source_mismatch_fails_but_unused_archive_mismatch_is_nonblocking(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report, _ = self._make_project(root)
            (root / "binance_vision_archive.py").write_bytes(b"new unused archive source")
            unused_audit = REPLAY_RENDERER.build_replay_source_fingerprint_audit(report, root)

            (root / "binance_decision_engine.py").write_bytes(b"changed used decision engine")
            used_audit = REPLAY_RENDERER.build_replay_source_fingerprint_audit(report, root)

        self.assertEqual(unused_audit["status"], "PASS_WITH_UNUSED_MISMATCH")
        self.assertEqual(unused_audit["unused_source_mismatch_count"], 1)
        self.assertEqual(used_audit["status"], "FAIL")
        self.assertEqual(used_audit["consumed_source_mismatch_count"], 1)
        self.assertEqual(
            used_audit["sources"]["binance_decision_engine_py_sha256"]["status"],
            "MISMATCH_USED",
        )

    def test_missing_used_source_fingerprint_or_file_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report, _ = self._make_project(root)
            (root / "binance_market_database.py").unlink()
            audit = REPLAY_RENDERER.build_replay_source_fingerprint_audit(report, root)

        self.assertEqual(audit["status"], "FAIL")
        self.assertEqual(
            audit["sources"]["binance_market_database_py_sha256"]["status"],
            "FILE_MISSING_OR_UNREADABLE_USED",
        )

    def test_source_fingerprint_panel_discloses_use_and_recorded_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report, fingerprints = self._make_project(root)
            audit = REPLAY_RENDERER.build_replay_source_fingerprint_audit(report, root)
        panel = REPLAY_RENDERER.build_replay_source_fingerprint_panel(audit)

        self.assertIn("REPLAY_SOURCE_FINGERPRINT_AUDIT_1.0", panel)
        self.assertIn("Replay source fingerprint audit", panel)
        self.assertIn("Vision Archive helper", panel)
        self.assertIn(fingerprints["binance_vision_archive_py_sha256"], panel)
        self.assertIn("NOT_USED", panel)


class EntryFailureDiagnosisFourAxisTests(unittest.TestCase):
    @staticmethod
    def _stamp(candidate_ms, offset_ms):
        return datetime.fromtimestamp(
            (candidate_ms + offset_ms) / 1000.0, timezone.utc,
        ).isoformat(timespec="milliseconds")

    def test_four_efd_axes_are_independent_and_keep_replay_limits(self):
        candidate_ms = 1_800_000

        def candle(offset_ms, high, low, close=100.0):
            return {
                "time_ms": candidate_ms + offset_ms,
                "time_utc": self._stamp(candidate_ms, offset_ms),
                "open": 100.0, "high": high, "low": low, "close": close,
            }

        # Exactly 20 contiguous, strictly pre-candidate candles establish the
        # local range baseline. No future candle contributes to this baseline.
        minutes = [
            {
                "time_ms": candidate_ms - offset * 60_000,
                "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            }
            for offset in range(20, 0, -1)
        ]
        minutes.extend([
            candle(60_000, 101.0, 99.0, 100.0),
            candle(120_000, 110.0, 99.0, 106.0),
            candle(180_000, 103.0, 99.0, 101.0),  # Entry-touch candle excluded.
            candle(240_000, 102.0, 99.0, 99.0),
            candle(300_000, 101.0, 98.0, 98.0),
            candle(360_000, 100.0, 88.0, 92.0),  # Stop wick below 90; close reclaims.
            candle(420_000, 105.0, 94.0, 100.0),
            candle(480_000, 121.0, 99.0, 120.0),  # TP1 reached after Stop.
        ])
        case = {
            "setup_id": "REVERSAL:LONG:EFD-FOUR-AXES",
            "source": "REVERSAL_EARLY",
            "side": "LONG",
            "candidate_time_ms": candidate_ms,
            "entry_time_utc": self._stamp(candidate_ms, 180_000),
            "outcome_time_utc": self._stamp(candidate_ms, 360_000),
            "estimated_fill_price": 100.0,
            "stop_loss": 90.0,
            "take_profit_1": 120.0,
            "execution_timeframe": "1m",
            "outcome": "STOP_BEFORE_TP1",
        }

        result = APP.HistoricalReplayEngine._diagnose_entry_failures(
            [case], minutes, max_forward_bars=1,
            execution_window_end_ms=candidate_ms + 900_000,
        )
        diagnosis = case["entry_failure_diagnosis"]

        self.assertEqual(result["status"], "READY")
        self.assertEqual(
            result["axes_schema_version"],
            "EFD_2.1_FOUR_INDEPENDENT_AXES_STOP_TOUCH_PROFILE",
        )
        stop_profile = result["stop_touch_candle_behavior"]
        self.assertEqual(stop_profile["stop_touch_candle_observation_count"], 1)
        self.assertEqual(stop_profile["close_reclaim_observation_count"], 1)
        self.assertEqual(stop_profile["close_reclaimed_stop_count"], 1)
        self.assertEqual(stop_profile["close_not_reclaimed_stop_count"], 0)
        self.assertEqual(stop_profile["close_reclaim_rate_pct"], 100.0)
        self.assertAlmostEqual(stop_profile["median_stop_wick_penetration_r"], 0.2, places=4)
        self.assertEqual(stop_profile["wick_penetration_bucket_counts"]["0_10_TO_0_25R"], 1)
        self.assertEqual(
            result["by_source"]["REVERSAL_EARLY"]["stop_touch_candle_behavior"]
            ["close_reclaimed_stop_count"],
            1,
        )
        self.assertEqual(diagnosis["entry_timing_finding"], "FAVORABLE_MOVE_BEFORE_ENTRY")
        self.assertAlmostEqual(diagnosis["pre_entry_mfe_r"], 1.0, places=4)
        self.assertEqual(diagnosis["stop_distance_finding"], "3_TO_10X_MEDIAN_1M_RANGE")
        self.assertAlmostEqual(diagnosis["risk_to_median_1m_range_multiple"], 5.0, places=4)
        self.assertAlmostEqual(diagnosis["stop_wick_penetration_r"], 0.2, places=4)
        self.assertTrue(diagnosis["stop_close_reclaimed_level"])
        self.assertEqual(diagnosis["target_distance_finding"], "TP1_REACHED_AFTER_STOP")
        self.assertAlmostEqual(diagnosis["risk_reward_1"], 2.0, places=4)
        self.assertEqual(
            diagnosis["directional_failure_finding"],
            "DIRECTIONAL_FAILURE_CANDIDATE",
        )
        self.assertEqual(
            diagnosis["axis_findings"],
            {
                "ENTRY_TIMING": "FAVORABLE_MOVE_BEFORE_ENTRY",
                "STOP_DISTANCE": "3_TO_10X_MEDIAN_1M_RANGE",
                "TARGET_DISTANCE": "TP1_REACHED_AFTER_STOP",
                "DIRECTIONAL_FAILURE": "DIRECTIONAL_FAILURE_CANDIDATE",
            },
        )
        self.assertEqual(result["by_axis"]["ENTRY_TIMING"]["FAVORABLE_MOVE_BEFORE_ENTRY"], 1)
        self.assertEqual(result["by_axis"]["TARGET_DISTANCE"]["TP1_REACHED_AFTER_STOP"], 1)
        self.assertEqual(result["verified_fill_count"], 0)

    def test_entry_timing_axis_does_not_bridge_missing_candidate_to_entry_minute(self):
        candidate_ms = 3_600_000

        def stamp(offset_ms):
            return self._stamp(candidate_ms, offset_ms)

        case = {
            "setup_id": "TREND:SHORT:EFD-PRE-ENTRY-GAP",
            "source": "TREND",
            "side": "SHORT",
            "candidate_time_ms": candidate_ms,
            "entry_time_utc": stamp(180_000),
            "outcome_time_utc": stamp(360_000),
            "estimated_fill_price": 100.0,
            "stop_loss": 110.0,
            "take_profit_1": 80.0,
            "execution_timeframe": "1m",
            "outcome": "STOP_BEFORE_TP1",
        }
        minutes = [
            # +60s exists but +120s is missing; +180s is the Entry candle.
            {"time_ms": candidate_ms + 60_000, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0},
            {"time_ms": candidate_ms + 180_000, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0},
            {"time_ms": candidate_ms + 240_000, "open": 100.0, "high": 101.0, "low": 99.0, "close": 101.0},
            {"time_ms": candidate_ms + 300_000, "open": 100.0, "high": 102.0, "low": 99.0, "close": 102.0},
            {"time_ms": candidate_ms + 360_000, "open": 100.0, "high": 111.0, "low": 99.0, "close": 109.0},
        ]

        APP.HistoricalReplayEngine._diagnose_entry_failures(
            [case], minutes, max_forward_bars=1,
            execution_window_end_ms=candidate_ms + 360_000,
        )
        diagnosis = case["entry_failure_diagnosis"]

        self.assertEqual(diagnosis["pre_entry_path_state"], "DATA_GAP_BEFORE_ENTRY")
        self.assertEqual(diagnosis["entry_timing_finding"], "INSUFFICIENT_PRE_ENTRY_TAPE")
        self.assertIsNone(diagnosis["pre_entry_mfe_r"])
        self.assertEqual(diagnosis["pre_entry_observation_count"], 0)
        self.assertEqual(diagnosis["axis_findings"]["ENTRY_TIMING"], "INSUFFICIENT_PRE_ENTRY_TAPE")
        self.assertNotEqual(diagnosis["entry_timing_finding"], "NO_MATERIAL_PRE_ENTRY_MOVE")


class PostStopRecoveryCohortComparisonTests(unittest.TestCase):
    @staticmethod
    def _stamp(value):
        return datetime.fromtimestamp(value / 1000.0, timezone.utc).isoformat(timespec="milliseconds")

    def test_comparison_separates_recovered_complete_no_tp1_and_unknown_paths(self):
        minute_ms = 60_000
        hour_ms = 60 * minute_ms
        base_stop_ms = 1_800_000_000_000
        base_stop_ms -= base_stop_ms % hour_ms
        cases = []
        minute_rows = []
        stop_times = []

        for index, outcome in enumerate(("RECOVERED", "NO_TP1", "GAP")):
            stop_ms = base_stop_ms + index * 2 * hour_ms
            candidate_ms = stop_ms - 2 * minute_ms
            entry_ms = stop_ms - minute_ms
            stop_times.append(stop_ms)
            case_side = {"RECOVERED": "LONG", "NO_TP1": "SHORT", "GAP": "LONG"}[outcome]
            case_source = {
                "RECOVERED": "REVERSAL_EARLY",
                "NO_TP1": "BREAKOUT_EARLY",
                "GAP": "TREND",
            }[outcome]
            cases.append({
                "setup_id": "REVERSAL:" + case_side + ":COHORT-" + outcome,
                "source": case_source,
                "side": case_side,
                "candidate_time_ms": candidate_ms,
                "entry_time_utc": self._stamp(entry_ms),
                "outcome_time_utc": self._stamp(stop_ms),
                "estimated_fill_price": 100.0,
                "stop_loss": 105.0 if case_side == "SHORT" else 95.0,
                "take_profit_1": 80.0 if case_side == "SHORT" else 120.0,
                "execution_timeframe": "1m",
                "outcome": "STOP_BEFORE_TP1",
            })

            for offset in range(20, 0, -1):
                stamp = candidate_ms - offset * minute_ms
                minute_rows.append({
                    "time_ms": stamp, "open": 100.0, "high": 101.0,
                    "low": 99.0, "close": 100.0,
                })
            minute_rows.append({
                "time_ms": entry_ms, "open": 100.0, "high": 101.0,
                "low": 99.0, "close": 100.0,
            })
            is_short = case_side == "SHORT"
            minute_rows.append({
                "time_ms": stop_ms, "open": 100.0,
                "high": 106.0 if is_short else 101.0,
                "low": 99.0 if is_short else 94.0,
                "close": 105.5 if is_short else 94.5,
            })
            for offset in range(1, 16):
                if outcome == "GAP" and offset == 2:
                    continue
                target_touch = outcome == "RECOVERED" and offset == 1
                minute_rows.append({
                    "time_ms": stop_ms + offset * minute_ms,
                    "open": 100.0,
                    "high": 110.0 if is_short else (121.0 if target_touch else 110.0),
                    "low": (79.0 if target_touch else 90.0) if is_short else 99.0,
                    "close": 101.0,
                })

        first_stop = min(stop_times)
        last_stop = max(stop_times)
        candles_15m = [
            {
                "close_time_ms": first_stop - 80 * 15 * minute_ms + index * 15 * minute_ms,
                "open": 100.0, "high": 105.0, "low": 95.0, "close": 100.0,
            }
            for index in range(120)
        ]
        candles_1h = [
            {
                "close_time_ms": first_stop - 50 * hour_ms + index * hour_ms,
                "open": 100.0, "high": 105.0, "low": 95.0, "close": 100.0,
            }
            for index in range(60)
        ]

        result = APP.HistoricalReplayEngine._diagnose_entry_failures(
            cases,
            minute_rows,
            max_forward_bars=1,
            execution_window_end_ms=last_stop + 15 * minute_ms,
            candles_15m=candles_15m,
            candles_1h=candles_1h,
        )
        audit = result["post_stop_recovery_audit"]["comparative_cohort_audit"]
        structure_wick = result["stop_recovery_structure_wick_audit"]

        self.assertEqual(
            structure_wick["version"],
            "STOP_RECOVERY_STRUCTURE_WICK_INTERACTION_1.0",
        )
        self.assertEqual(structure_wick["status"], "READY")
        self.assertTrue(structure_wick["diagnostic_only"])
        self.assertEqual(structure_wick["stop_case_count"], 3)
        self.assertEqual(structure_wick["joint_interaction_case_count"], 3)
        self.assertEqual(structure_wick["excluded_1h_context_not_ready_count"], 0)
        self.assertEqual(structure_wick["excluded_wick_penetration_unknown_count"], 0)
        self.assertEqual(
            structure_wick["by_reclaim_status"]["CLOSE_NOT_RECLAIMED"]["case_count"],
            3,
        )
        self.assertEqual(
            structure_wick["by_reclaim_status"]["CLOSE_NOT_RECLAIMED"]["tp1_reached_after_stop_count"],
            1,
        )
        self.assertEqual(
            structure_wick["by_reclaim_status"]["CLOSE_NOT_RECLAIMED"]["tp1_not_reached_complete_horizon_count"],
            1,
        )
        self.assertEqual(
            structure_wick["by_reclaim_status"]["CLOSE_NOT_RECLAIMED"]["unknown_or_incomplete_outcome_count"],
            1,
        )
        self.assertEqual(
            structure_wick["by_wick_bucket"]["0_10_TO_0_25R"]["case_count"],
            3,
        )
        self.assertEqual(structure_wick["by_side"]["LONG"]["case_count"], 2)
        self.assertEqual(structure_wick["by_side"]["SHORT"]["case_count"], 1)
        joint_rows = structure_wick["joint_1h_state_wick_side_reclaim"]
        self.assertEqual(sum(row["case_count"] for row in joint_rows.values()), 3)
        self.assertTrue(all("0_10_TO_0_25R" in key for key in joint_rows))
        self.assertTrue(all("CLOSE_NOT_RECLAIMED" in key for key in joint_rows))
        source_state = structure_wick["source_side_1h_state_audit"]
        self.assertEqual(source_state["version"], "STOP_RECOVERY_SOURCE_SIDE_1H_STATE_1.0")
        self.assertEqual(source_state["status"], "READY")
        self.assertTrue(source_state["diagnostic_only"])
        self.assertEqual(source_state["stop_case_count"], 3)
        self.assertEqual(source_state["ready_1h_context_case_count"], 3)
        self.assertEqual(source_state["excluded_1h_context_not_ready_count"], 0)
        self.assertEqual(source_state["by_source"]["REVERSAL_EARLY"]["case_count"], 1)
        self.assertEqual(source_state["by_source_side"]["BREAKOUT_EARLY|SHORT"]["case_count"], 1)
        source_state_groups = source_state["by_source_side_1h_state"]
        self.assertEqual(sum(row["case_count"] for row in source_state_groups.values()), 3)
        self.assertTrue(all(len(key.split("|")) == 3 for key in source_state_groups))
        side_state_groups = source_state["by_side_1h_state"]
        self.assertEqual(sum(row["case_count"] for row in side_state_groups.values()), 3)
        self.assertTrue(all(len(key.split("|")) == 2 for key in side_state_groups))
        self.assertTrue(all(bool(key.split("|")[1]) for key in side_state_groups))
        # READY 1H data can still have an unresolved structure label; keep it as UNKNOWN.
        self.assertEqual(
            sum(row["case_count"] for key, row in side_state_groups.items()
                if key.startswith("LONG|")), 2
        )
        self.assertEqual(
            sum(row["case_count"] for key, row in side_state_groups.items()
                if key.startswith("SHORT|")), 1
        )
        self.assertEqual(
            sum(row["tp1_reached_after_stop_count"] for row in side_state_groups.values()), 1
        )
        self.assertEqual(
            sum(row["tp1_not_reached_complete_horizon_count"] for row in side_state_groups.values()), 1
        )
        self.assertEqual(
            sum(row["unknown_or_incomplete_outcome_count"] for row in side_state_groups.values()), 1
        )
        self.assertIn("strictly as-of Stop", source_state["outcome_denominator_policy"])
        self.assertIn("complete contiguous post-Stop horizon", structure_wick["outcome_denominator_policy"])
        self.assertIn("cannot alter V2 Entry/Stop authority", structure_wick["outcome_denominator_policy"])

        self.assertEqual(audit["version"], "POST_STOP_RECOVERY_COHORT_COMPARISON_1.3")
        self.assertEqual(audit["cohort_counts"]["TP1_REACHED_AFTER_STOP"], 1)
        self.assertEqual(audit["cohort_counts"]["TP1_NOT_REACHED_COMPLETE_HORIZON"], 1)
        self.assertEqual(audit["cohort_counts"]["UNKNOWN_OR_INCOMPLETE"], 1)
        self.assertEqual(audit["eligible_comparison_case_count"], 2)
        self.assertEqual(audit["post_stop_horizon_minutes"], 15)
        self.assertIn("anchored at the Stop-touch candle", audit["denominator_policy"])
        self.assertEqual(audit["excluded_unknown_or_incomplete_count"], 1)

        recovered = audit["by_cohort"]["TP1_REACHED_AFTER_STOP"]
        no_tp1 = audit["by_cohort"]["TP1_NOT_REACHED_COMPLETE_HORIZON"]
        unknown = audit["by_cohort"]["UNKNOWN_OR_INCOMPLETE"]
        self.assertEqual(recovered["case_count"], 1)
        self.assertEqual(no_tp1["case_count"], 1)
        self.assertEqual(unknown["case_count"], 1)
        self.assertEqual(recovered["context_ready_counts"]["15m"], 1)
        self.assertEqual(recovered["context_ready_counts"]["1h"], 1)
        self.assertEqual(no_tp1["context_ready_counts"]["both_timeframes"], 1)
        self.assertTrue(recovered["post_stop_path_descriptive"]["not_for_stop_context_comparison"])
        self.assertIn("first TP1", recovered["post_stop_path_descriptive"]["observation_window_note"])

        stratified = audit["stratified_comparison"]
        long_group = stratified["by_side"]["LONG"]
        short_group = stratified["by_side"]["SHORT"]
        self.assertEqual(long_group["recovered_count"], 1)
        self.assertEqual(long_group["complete_no_tp1_count"], 0)
        self.assertEqual(long_group["recovery_rate_pct"], 100.0)
        self.assertEqual(short_group["recovered_count"], 0)
        self.assertEqual(short_group["complete_no_tp1_count"], 1)
        self.assertEqual(short_group["recovery_rate_pct"], 0.0)
        self.assertEqual(stratified["by_source"]["REVERSAL_EARLY"]["recovered_count"], 1)
        self.assertEqual(stratified["by_source"]["BREAKOUT_EARLY"]["complete_no_tp1_count"], 1)
        self.assertEqual(
            stratified["by_source_side"]["REVERSAL_EARLY|LONG"]["recovered_count"], 1
        )
        self.assertEqual(
            stratified["by_source_side"]["BREAKOUT_EARLY|SHORT"]["complete_no_tp1_count"], 1
        )
        self.assertIn("unadjusted", stratified["method_note"])

        side_factor_comparison = audit["factor_comparison_by_side"]
        self.assertEqual(side_factor_comparison["LONG"]["recovered_case_count"], 1)
        self.assertEqual(side_factor_comparison["LONG"]["complete_no_tp1_case_count"], 0)
        self.assertEqual(side_factor_comparison["SHORT"]["recovered_case_count"], 0)
        self.assertEqual(side_factor_comparison["SHORT"]["complete_no_tp1_case_count"], 1)
        for side, expected_recovered, expected_no_tp1 in (
            ("LONG", 1, 0),
            ("SHORT", 0, 1),
        ):
            pattern_group = side_factor_comparison[side]["factor_comparison"]["15m.pattern"]
            self.assertEqual(pattern_group["context_ready_recovered_count"], expected_recovered)
            self.assertEqual(pattern_group["context_ready_complete_no_tp1_count"], expected_no_tp1)
            self.assertEqual(
                sum(row["recovered_count"] for row in pattern_group["factors"].values()),
                expected_recovered,
            )
            self.assertEqual(
                sum(row["complete_no_tp1_count"] for row in pattern_group["factors"].values()),
                expected_no_tp1,
            )

        pattern_comparison = audit["factor_comparison"]["15m.pattern"]
        self.assertEqual(pattern_comparison["context_ready_recovered_count"], 1)
        self.assertEqual(pattern_comparison["context_ready_complete_no_tp1_count"], 1)
        self.assertEqual(
            sum(item["recovered_count"] for item in pattern_comparison["factors"].values()),
            1,
        )
        self.assertEqual(
            sum(item["complete_no_tp1_count"] for item in pattern_comparison["factors"].values()),
            1,
        )
        for item in pattern_comparison["factors"].values():
            if item["resolved_comparison_count"]:
                self.assertIsNotNone(item["recovery_rate_wilson_95_ci_pct"])
                self.assertEqual(len(item["recovery_rate_wilson_95_ci_pct"]), 2)
                self.assertIn(item["sample_size_tier"], {"VERY_SMALL", "SMALL", "MODERATE", "LARGE"})
                self.assertEqual(item["small_sample_flag"], item["resolved_comparison_count"] < 20)

        chart_html = APP.HistoricalReplayEngine._render_replay_chart_html(
            {
                "post_stop_recovery_audit": {"comparative_cohort_audit": audit},
                "stop_recovery_structure_wick_audit": structure_wick,
            },
            path_audit={},
        )
        self.assertIn('id="stopRecoveryReclaimTable"', chart_html)
        self.assertIn('id="stopRecoveryStructureWickTable"', chart_html)
        self.assertIn('id="chartCandleScopeSummary"', chart_html)
        self.assertIn("CHART_CANDLE_SCOPE_AUDIT_1.0", chart_html)
        self.assertIn("joint_1h_state_wick_side_reclaim", chart_html)
        self.assertIn('id="stopRecoverySourceStructureSummary"', chart_html)
        self.assertIn('id="stopRecoverySourceStructureTable"', chart_html)
        self.assertIn('id="stopRecoverySideStructureSummary"', chart_html)
        self.assertIn('id="stopRecoverySideStructureTable"', chart_html)
        self.assertIn("STOP_RECOVERY_SOURCE_SIDE_1H_STATE_1.0", chart_html)
        self.assertIn("STOP_RECOVERY_STRUCTURE_WICK_INTERACTION_1.0", chart_html)
        self.assertIn('id="recoveryFactorTable"', chart_html)
        self.assertIn('id="recoveryFactorSideTable"', chart_html)
        self.assertIn('id="recoveryStrataTable"', chart_html)
        self.assertIn("POST_STOP_RECOVERY_COHORT_COMPARISON_1.3", chart_html)

        self.assertEqual(
            cases[0]["entry_failure_diagnosis"]["post_stop_comparison_cohort"],
            "TP1_REACHED_AFTER_STOP",
        )
        self.assertEqual(
            cases[1]["entry_failure_diagnosis"]["post_stop_comparison_cohort"],
            "TP1_NOT_REACHED_COMPLETE_HORIZON",
        )
        self.assertEqual(
            cases[2]["entry_failure_diagnosis"]["post_stop_comparison_cohort"],
            "UNKNOWN_OR_INCOMPLETE",
        )


class StopStructureContextAuditTests(unittest.TestCase):
    @staticmethod
    def _candles(interval_ms, count, end_ms, high=105.0, low=95.0):
        first_ms = end_ms - (count - 1) * interval_ms
        return [
            {"close_time_ms": first_ms + index * interval_ms,
             "open": 100.0, "high": high, "low": low, "close": 100.0}
            for index in range(count)
        ]

    def test_context_uses_only_closed_bars_and_detects_range_sweeps(self):
        interval_15m = 15 * 60_000
        interval_1h = 60 * 60_000
        stop_ms = 1_800_000_000_000
        fifteen = self._candles(interval_15m, 60, stop_ms - interval_15m)
        fifteen.append({"close_time_ms": stop_ms, "open": 99.0, "high": 104.0, "low": 94.0, "close": 98.0})
        fifteen.append({"close_time_ms": stop_ms + interval_15m, "open": 100.0, "high": 250.0, "low": 1.0, "close": 200.0})
        hourly = self._candles(interval_1h, 13, stop_ms - interval_1h, high=110.0, low=90.0)
        hourly.append({"close_time_ms": stop_ms, "open": 100.0, "high": 111.0, "low": 95.0, "close": 105.0})
        hourly.append({"close_time_ms": stop_ms + interval_1h, "open": 100.0, "high": 300.0, "low": 1.0, "close": 250.0})

        context = APP.HistoricalReplayEngine._build_stop_structure_context(
            stop_ms, candles_15m=fifteen, candles_1h=hourly,
        )
        self.assertEqual(context["version"], "STOP_STRUCTURE_CONTEXT_1.1")
        self.assertEqual(context["15m"]["status"], "READY")
        self.assertEqual(context["15m"]["pattern"], "NO_RANGE_BREAK")
        self.assertEqual(context["15m"]["bar_time_ms"], stop_ms - interval_15m)
        self.assertEqual(context["15m"]["prior_range_high"], 105.0)
        self.assertEqual(context["15m"]["prior_range_low"], 95.0)
        self.assertEqual(context["15m"]["future_candles_excluded"], 1)
        self.assertEqual(context["15m"]["same_timestamp_candles_excluded"], 1)
        self.assertEqual(context["1h"]["status"], "READY")
        self.assertEqual(context["1h"]["pattern"], "NO_RANGE_BREAK")
        self.assertEqual(context["1h"]["bar_time_ms"], stop_ms - interval_1h)
        self.assertEqual(context["1h"]["future_candles_excluded"], 1)
        self.assertEqual(context["1h"]["same_timestamp_candles_excluded"], 1)

    def test_structure_choch_candidate_uses_only_pivots_confirmed_by_stop(self):
        interval = 15 * 60_000
        stop_ms = 1_800_000_000_000
        start = stop_ms - 60 * interval
        rows = []
        for index in range(60):
            row = {"close_time_ms": start + index * interval,
                   "open": 100.0, "high": 102.0, "low": 98.0, "close": 100.0}
            if index == 10:
                row["low"] = 95.0
            elif index == 15:
                row["high"] = 110.0
            elif index == 20:
                row["low"] = 97.0
            elif index == 25:
                row["high"] = 115.0
            rows.append(row)
        rows.append({"close_time_ms": stop_ms, "open": 100.0, "high": 102.0, "low": 94.0, "close": 96.0})

        context = APP.HistoricalReplayEngine._build_stop_structure_context(
            stop_ms, candles_15m=rows, candles_1h=[],
        )
        fifteen = context["15m"]
        self.assertEqual(fifteen["structure_status"], "READY")
        self.assertEqual(fifteen["structure_state"], "BULLISH_SEQUENCE")
        self.assertEqual(fifteen["choch_state"], "NO_CHOCH_CLOSE_BREAK")
        self.assertEqual(fifteen["bar_time_ms"], stop_ms - interval)
        self.assertEqual(fifteen["same_timestamp_candles_excluded"], 1)
        self.assertLess(fifteen["latest_confirmed_pivot_low"]["confirmed_at_ms"], stop_ms)

    def test_missing_candle_cadence_keeps_range_context_unknown(self):
        interval = 15 * 60_000
        stop_ms = 1_800_000_000_000
        # One extra pre-Stop candle is required because the strict as-of-Stop policy excludes
        # the candle sharing the Stop timestamp before cadence validation runs.
        rows = self._candles(interval, 19, stop_ms)
        rows.pop(7)
        context = APP.HistoricalReplayEngine._build_stop_structure_context(
            stop_ms, candles_15m=rows, candles_1h=[],
        )
        self.assertEqual(context["15m"]["status"], "DATA_GAP_IN_RANGE_LOOKBACK")
        self.assertEqual(context["15m"]["pattern"], "UNKNOWN")
        self.assertIsNone(context["15m"]["prior_range_high"])




class BinanceVisionLocalArchiveTests(unittest.TestCase):
    @staticmethod
    def _archive_bytes(rows, filename="BTCUSDT-1m-2026-12-20.csv"):
        import io
        import zipfile
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(filename, "\n".join(",".join(str(value) for value in row) for row in rows) + "\n")
        return output.getvalue()

    @staticmethod
    def _row(open_raw, close_raw):
        return [
            open_raw, "100.0", "102.0", "99.0", "101.0",
            "2.5", close_raw, "252.5", "12", "1.2", "121.2", "0",
        ]

    def test_vision_archive_cli_returns_success_only_for_complete_coverage(self):
        import io

        class FakeCache:
            db_path = "private-cache.sqlite3"

            def sync_range(self, *args, **kwargs):
                return {"coverage": {"status": "READY"}}

        output = io.StringIO()
        with patch.object(VISION_ARCHIVE, "BinanceVisionLocalCache", return_value=FakeCache()):
            with patch("sys.stdout", output):
                exit_code = VISION_ARCHIVE.main([
                    "--market", "FUTURES", "--intervals", "5m",
                    "--start", "2026-12-01", "--end", "2026-12-02",
                ])
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["status"], "READY")
        self.assertEqual(exit_code, 0)

    def test_vision_archive_cli_returns_nonzero_for_partial_coverage(self):
        import io

        class FakeCache:
            db_path = "private-cache.sqlite3"

            def sync_range(self, *args, **kwargs):
                return {"coverage": {"status": "PARTIAL"}}

        output = io.StringIO()
        with patch.object(VISION_ARCHIVE, "BinanceVisionLocalCache", return_value=FakeCache()):
            with patch("sys.stdout", output):
                exit_code = VISION_ARCHIVE.main([
                    "--market", "FUTURES", "--intervals", "5m",
                    "--start", "2026-12-01", "--end", "2026-12-02",
                ])
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["status"], "PARTIAL")
        self.assertEqual(exit_code, 1)

    def test_vision_archive_cli_reports_empty_dataset_selection(self):
        import io

        class FakeCache:
            db_path = "private-cache.sqlite3"

        output = io.StringIO()
        with patch.object(VISION_ARCHIVE, "BinanceVisionLocalCache", return_value=FakeCache()):
            with patch("sys.stdout", output):
                exit_code = VISION_ARCHIVE.main([
                    "--market", "FUTURES", "--intervals", "",
                    "--start", "2026-12-01", "--end", "2026-12-02",
                ])
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["status"], "NO_DATASETS")
        self.assertEqual(exit_code, 2)

    def test_vision_archive_audit_only_reads_cache_without_network_sync(self):
        import io

        class FakeCache:
            db_path = "private-cache.sqlite3"

            def coverage_report(self, market, interval, start_ms, end_ms, symbol="BTCUSDT"):
                self.request = (market, interval, start_ms, end_ms, symbol)
                return {
                    "status": "PARTIAL",
                    "expected_rows": 288,
                    "actual_unique_rows": 287,
                    "gap_count": 1,
                    "missing_open_time_samples_ms": [1796083200000],
                }

            def sync_range(self, *args, **kwargs):
                raise AssertionError("Audit-only mode must never download archives.")

        fake_cache = FakeCache()
        output = io.StringIO()
        with patch.object(VISION_ARCHIVE, "BinanceVisionLocalCache", return_value=fake_cache):
            with patch("sys.stdout", output):
                exit_code = VISION_ARCHIVE.main([
                    "--market", "FUTURES", "--intervals", "5m,15m",
                    "--start", "2026-12-01", "--end", "2026-12-02",
                    "--audit-only",
                ])
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["status"], "PARTIAL")
        self.assertEqual(payload["mode"], "AUDIT_ONLY")
        self.assertEqual(len(payload["datasets"]), 2)
        self.assertEqual(payload["datasets"][0]["coverage"]["gap_count"], 1)
        self.assertEqual(fake_cache.request[0:2], ("FUTURES", "15m"))
        self.assertEqual(exit_code, 1)

    def test_missing_vision_module_bootstrap_downloads_valid_module_atomically(self):
        payload = Path(VISION_ARCHIVE.__file__).read_bytes()

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return payload

        calls = []

        def fake_open(request, timeout):
            calls.append((request.full_url, timeout))
            return FakeResponse()

        with tempfile.TemporaryDirectory() as temp:
            module_path = Path(temp) / "binance_vision_archive.py"
            result = APP._bootstrap_binance_vision_archive_module(
                module_path, opener=fake_open,
            )
            self.assertEqual(result, module_path)
            self.assertEqual(module_path.read_bytes(), payload)
            self.assertFalse(module_path.with_name(module_path.name + ".download.tmp").exists())

        self.assertEqual(len(calls), 1)
        self.assertIn("/main/binance_vision_archive.py", calls[0][0])
        self.assertEqual(calls[0][1], 25)

    def test_invalid_vision_module_bootstrap_preserves_existing_file(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return b"not a Binance Vision module"

        with tempfile.TemporaryDirectory() as temp:
            module_path = Path(temp) / "binance_vision_archive.py"
            module_path.write_bytes(b"existing-safe-module")
            with self.assertRaisesRegex(RuntimeError, "not a valid Binance Vision"):
                APP._bootstrap_binance_vision_archive_module(
                    module_path,
                    opener=lambda request, timeout: FakeResponse(),
                    force=True,
                )
            self.assertEqual(module_path.read_bytes(), b"existing-safe-module")
            self.assertFalse(module_path.with_name(module_path.name + ".download.tmp").exists())

    def test_loaded_vision_module_availability_is_explicit_and_fingerprinted(self):
        self.assertEqual(APP.VISION_ARCHIVE_MODULE_STATUS, "READY")
        module_path = Path(APP.__file__).resolve().with_name("binance_vision_archive.py")
        self.assertTrue(module_path.is_file())
        self.assertEqual(
            APP.file_sha256(module_path),
            APP.file_sha256(Path(VISION_ARCHIVE.__file__)),
        )

    def test_vision_cache_status_distinguishes_missing_and_present_database(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(
                APP.BINANCE_VISION_ARCHIVE,
                "default_cache_directory",
                return_value=Path(temp),
            ):
                self.assertEqual(APP._vision_archive_cache_status(), "NOT_FOUND")
                (Path(temp) / "binance_vision_archive.sqlite3").write_bytes(b"cache")
                self.assertEqual(APP._vision_archive_cache_status(), "PRESENT")

    def test_vision_cache_status_reports_unavailable_module_without_path_details(self):
        with patch.object(APP, "BINANCE_VISION_ARCHIVE", None):
            self.assertEqual(APP._vision_archive_cache_status(), "MODULE_UNAVAILABLE")

    def test_corrupt_vision_module_syntax_is_recovered_from_repository(self):
        payload = Path(VISION_ARCHIVE.__file__).read_bytes()

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return payload

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            app_path = root / "binance 1.0.py"
            app_path.write_text("# bootstrap test\\n", encoding="utf-8")
            module_path = root / "binance_vision_archive.py"
            module_path.write_text("def broken(:\\n", encoding="utf-8")
            old_sys_path = list(sys.path)
            old_module = sys.modules.pop("binance_vision_archive", None)
            try:
                sys.path.insert(0, temp)
                with patch.object(APP, "__file__", str(app_path)):
                    with patch.object(APP, "urlopen", return_value=FakeResponse()):
                        recovered = APP._load_binance_vision_archive_module()
                self.assertTrue(hasattr(recovered, "BinanceVisionLocalCache"))
                self.assertEqual(module_path.read_bytes(), payload)
            finally:
                sys.modules.pop("binance_vision_archive", None)
                if old_module is not None:
                    sys.modules["binance_vision_archive"] = old_module
                sys.path[:] = old_sys_path

    def test_official_archive_urls_use_spot_and_usdm_layout(self):
        spot = VISION_ARCHIVE.archive_url(
            "SPOT", "BTCUSDT", "5m", "daily", "2026-12-20",
        )
        futures = VISION_ARCHIVE.archive_url(
            "FUTURES", "BTCUSDT", "1m", "monthly", "2026-11",
        )
        self.assertIn("/spot/daily/klines/BTCUSDT/5m/", spot)
        self.assertIn("BTCUSDT-5m-2026-12-20.zip", spot)
        self.assertIn("/futures/um/monthly/klines/BTCUSDT/1m/", futures)
        self.assertIn("BTCUSDT-1m-2026-11.zip", futures)

    def test_spot_microsecond_archive_timestamps_are_normalized_to_ms(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            cache = VISION_ARCHIVE.BinanceVisionLocalCache(temp)
            base_ms = int(datetime(2026, 12, 20, tzinfo=timezone.utc).timestamp() * 1000)
            row = self._row(base_ms * 1000, (base_ms + 59_999) * 1000)
            payload = self._archive_bytes([row])
            digest = hashlib.sha256(payload).hexdigest()
            result = cache.ingest_archive_bytes(
                "SPOT", "BTCUSDT", "1m", "daily", "2026-12-20",
                payload, digest + "  BTCUSDT-1m-2026-12-20.zip",
            )
            self.assertEqual(result["status"], "READY")
            candle = cache.read_ohlcv_range("SPOT", "1m", base_ms, base_ms)[0]
            self.assertEqual(candle["open_time_ms"], base_ms)
            self.assertEqual(candle["close_time_ms"], base_ms + 59_999)
            self.assertEqual(candle["taker_buy_quote_volume"], 121.2)
            self.assertNotIn("market_database_local", str(cache.db_path).lower())

    def test_checksum_mismatch_never_imports_archive_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = VISION_ARCHIVE.BinanceVisionLocalCache(temp)
            base_ms = int(datetime(2026, 12, 20, tzinfo=timezone.utc).timestamp() * 1000)
            payload = self._archive_bytes([self._row(base_ms, base_ms + 59_999)])
            with self.assertRaises(VISION_ARCHIVE.BinanceVisionArchiveError):
                cache.ingest_archive_bytes(
                    "FUTURES", "BTCUSDT", "1m", "daily", "2026-12-20",
                    payload, "0" * 64,
                )
            self.assertEqual(cache.read_ohlcv_range("FUTURES", "1m", base_ms, base_ms), [])

    def test_future_microsecond_timestamp_is_rejected(self):
        base_ms = int(datetime(2026, 12, 20, tzinfo=timezone.utc).timestamp() * 1000)
        payload = self._archive_bytes([
            self._row(base_ms * 1000, (base_ms + 59_999) * 1000),
        ])
        with self.assertRaises(VISION_ARCHIVE.BinanceVisionArchiveError):
            VISION_ARCHIVE.parse_kline_archive(
                payload, "FUTURES", "1m", "daily", "2026-12-20",
            )

    def test_sync_range_does_not_count_next_day_boundary_as_missing_candle(self):
        import hashlib
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            cache = VISION_ARCHIVE.BinanceVisionLocalCache(temp)
            day = "2026-12-20"
            base_ms = int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)
            hour_ms = 60 * 60 * 1000
            rows = [
                self._row(base_ms + hour * hour_ms, base_ms + (hour + 1) * hour_ms - 1)
                for hour in range(24)
            ]
            payload = self._archive_bytes(rows, filename="BTCUSDT-1h-2026-12-20.csv")
            digest = hashlib.sha256(payload).hexdigest()

            def ingest_daily(market, symbol, interval, period_type, period_key, force=False):
                self.assertEqual((market, symbol, interval, period_type, period_key),
                                 ("FUTURES", "BTCUSDT", "1h", "daily", day))
                result = cache.ingest_archive_bytes(
                    market, symbol, interval, period_type, period_key,
                    payload, digest + "  BTCUSDT-1h-2026-12-20.zip",
                )
                return result

            with patch.object(cache, "_download_period", side_effect=ingest_daily):
                summary = cache.sync_range(
                    "FUTURES", "1h", day, day, pause_seconds=0,
                )

            self.assertEqual(summary["coverage"]["status"], "READY")
            self.assertEqual(summary["coverage"]["expected_rows"], 24)
            self.assertEqual(summary["coverage"]["actual_unique_rows"], 24)
            self.assertEqual(summary["coverage"]["gap_count"], 0)

    def test_coverage_audit_keeps_missing_minute_explicit(self):
        import hashlib
        with tempfile.TemporaryDirectory() as temp:
            cache = VISION_ARCHIVE.BinanceVisionLocalCache(temp)
            base_ms = int(datetime(2026, 12, 20, tzinfo=timezone.utc).timestamp() * 1000)
            rows = [
                self._row(base_ms, base_ms + 59_999),
                self._row(base_ms + 2 * 60_000, base_ms + 3 * 60_000 - 1),
            ]
            payload = self._archive_bytes(rows)
            digest = hashlib.sha256(payload).hexdigest()
            cache.ingest_archive_bytes(
                "FUTURES", "BTCUSDT", "1m", "daily", "2026-12-20",
                payload, digest,
            )
            report = cache.coverage_report(
                "FUTURES", "1m", base_ms, base_ms + 2 * 60_000,
                now_ms=base_ms + 10 * 60_000,
            )
            self.assertEqual(report["status"], "PARTIAL")
            self.assertEqual(report["expected_rows"], 3)
            self.assertEqual(report["actual_unique_rows"], 2)
            self.assertEqual(report["gap_count"], 1)
            self.assertEqual(report["missing_open_time_samples_ms"], [base_ms + 60_000])
            self.assertEqual(report["storage_scope"], "LOCAL_USER_CACHE_NOT_GITHUB_RELEASE")



class ReversalQualityGateShadowTests(unittest.TestCase):
    @staticmethod
    def _valid_case():
        candidate_time = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        candidate_ms = int(candidate_time.timestamp() * 1000)
        event_ms = candidate_ms - 15 * 60 * 1000
        return {
            "setup_id": "REVERSAL:LONG:TEST",
            "source": "REVERSAL_EARLY",
            "side": "LONG",
            "candidate_time_utc": candidate_time.isoformat(),
            "candidate_time_ms": candidate_ms,
            "candidate_price": 100.0,
            "entry_min": 99.0,
            "entry_max": 101.0,
            "stop_loss": 94.0,
            "outcome": "STOP_BEFORE_TP1",
            "price_path_first_event": "STOP",
            "candidate_context": {
                "snapshot_time_utc": candidate_time.isoformat(),
                "side": "LONG",
                "sweep_detected": "TRUE",
                "liquidity_sweep_confirmed": "TRUE",
                "event_candle_closed": "TRUE",
                "reclaim_confirmed": "TRUE",
                "directional_rejection_confirmed": "TRUE",
                "reversal_event_time_ms": event_ms,
                "reversal_event_age_15m_bars": 1,
                "v2_reversal_signal": "BULLISH_SPRING_RECLAIM_FOLLOWTHROUGH",
                "flow_alignment_state": "ALL_KNOWN_LANES_SUPPORT",
                "flow_alignment_known_count": 4,
                "structure_1h": "BULLISH_HH_HL",
                "structure_4h": "RANGE_OR_MIXED",
                "risk_reward_1": 1.5,
                "sweep_extreme": 95.0,
                "target_quality_state": "VERIFIED_MARKET_TARGET",
                "oi_15m_status": "PARSED",
                "oi_1h_status": "PARSED",
                "oi_4h_status": "PARSED",
                "open_interest_delta_15m": 10.0,
                "open_interest_delta_1h": 20.0,
                "open_interest_delta_4h": 30.0,
            },
        }

    @staticmethod
    def _report(cases):
        return {
            "metadata": {
                "flow_source": "Binance 5M taker-buy quote-volume delta proxy",
            },
            "summary": {
                "decision_engine": "BINANCE_DECISION_ENGINE_V2",
                "entry_decision_ohlc_execution_audit": {
                    "cases": cases,
                    "verified_fill_count": 0,
                    "entry_failure_diagnosis": {"by_diagnosis": {}},
                    "delayed_entry_research": {},
                },
            },
        }

    def test_all_confirmed_candidate_evidence_can_pass_shadow_without_authorizing_live_entry(self):
        report = self._report([self._valid_case()])
        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(report)
        self.assertEqual(audit["gate_decisions"], {"PASS": 1, "WAIT": 0, "NO_TRADE": 0})
        checks = audit["cases"][0]["checks"]
        for key in (
            "LIQUIDITY_SWEEP", "RECLAIM_REJECTION", "FOLLOW_THROUGH",
            "FLOW", "HIGHER_TIMEFRAME", "RISK_REWARD",
            "STOP_INVALIDATION", "TARGET_QUALITY",
        ):
            self.assertEqual(checks[key], "PASS")
        self.assertEqual(audit["cases"][0]["decision"], "PASS")
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertEqual(
            audit["variant_comparison"]["variant_selection_status"],
            "NOT_YET_ASSIGNED_ACROSS_EARLY_CONFIRMED_AND_P50",
        )
        self.assertTrue(audit["variant_comparison"]["one_gate_decision_per_setup_id"])
        self.assertEqual(
            audit["cases"][0]["no_chase_entry_stage"]["status"],
            "NOT_PROVEN_AT_ENTRY_STAGE",
        )
        self.assertFalse(audit["cases"][0]["no_chase_entry_stage"]["included_in_gate_decision"])

    def test_future_outcome_cannot_change_candidate_time_gate_decision(self):
        first = self._valid_case()
        second = self._valid_case()
        second["outcome"] = "TP2_REACHED_AFTER_TP1"
        second["price_path_first_event"] = "TP1"
        first_decision = REPLAY_RENDERER.build_reversal_quality_gate_shadow(
            self._report([first])
        )["cases"][0]["decision"]
        second_decision = REPLAY_RENDERER.build_reversal_quality_gate_shadow(
            self._report([second])
        )["cases"][0]["decision"]
        self.assertEqual(first_decision, "PASS")
        self.assertEqual(second_decision, first_decision)

    def test_outcome_separation_reports_resolved_denominator_without_changing_gate(self):
        stopped = self._valid_case()
        tp1 = self._valid_case()
        tp1["setup_id"] = "REVERSAL:LONG:TP1"
        tp1["outcome"] = "TP2_REACHED_AFTER_TP1"
        tp1_at_end = self._valid_case()
        tp1_at_end["setup_id"] = "REVERSAL:LONG:TP1_AT_END"
        tp1_at_end["outcome"] = "TP1_REACHED_TP2_UNRESOLVED_AT_REPLAY_END"
        unresolved = self._valid_case()
        unresolved["setup_id"] = "REVERSAL:LONG:UNRESOLVED"
        unresolved["outcome"] = "ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL_WITHIN_HORIZON"

        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(
            self._report([stopped, tp1, tp1_at_end, unresolved])
        )
        separation = audit["outcome_separation_audit"]
        baseline = separation["candidate_filter_scenarios"]["BASELINE_ALL_REVERSALS"]["retained"]

        self.assertEqual(audit["gate_decisions"]["PASS"], 4)
        self.assertEqual(baseline["case_count"], 4)
        self.assertEqual(baseline["stop_before_tp1_count"], 1)
        self.assertEqual(baseline["tp1_reached_count"], 2)
        self.assertEqual(baseline["unresolved_or_ambiguous_count"], 1)
        self.assertEqual(baseline["resolved_count"], 3)
        self.assertEqual(baseline["stop_rate_pct_of_resolved"], 33.3)
        self.assertEqual(
            baseline["rate_denominator"],
            "STOP_BEFORE_TP1_PLUS_TP1_REACHED_ONLY",
        )
        self.assertEqual(
            separation["candidate_feature_breakdowns"]["HIGHER_TIMEFRAME_CHECK"]["PASS"]["case_count"],
            4,
        )
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])

    def test_conjunctive_opposition_stress_test_keeps_single_factor_winners(self):
        dual_opposition_stop = self._valid_case()
        dual_opposition_stop["setup_id"] = "REVERSAL:LONG:DUAL_OPPOSITION_STOP"
        dual_opposition_stop["candidate_context"]["flow_alignment_state"] = "OPPOSITION_MAJORITY"
        dual_opposition_stop["candidate_context"]["flow_alignment_known_count"] = 4
        dual_opposition_stop["candidate_context"]["structure_1h"] = "BEARISH_LH_LL"
        dual_opposition_stop["candidate_context"]["structure_4h"] = "BEARISH_LH_LL"
        dual_opposition_stop["outcome"] = "STOP_BEFORE_TP1"

        flow_only_winner = self._valid_case()
        flow_only_winner["setup_id"] = "REVERSAL:LONG:FLOW_ONLY_WINNER"
        flow_only_winner["candidate_context"]["flow_alignment_state"] = "OPPOSITION_MAJORITY"
        flow_only_winner["candidate_context"]["flow_alignment_known_count"] = 4
        flow_only_winner["outcome"] = "TP2_REACHED_AFTER_TP1"

        htf_only_winner = self._valid_case()
        htf_only_winner["setup_id"] = "REVERSAL:LONG:HTF_ONLY_WINNER"
        htf_only_winner["candidate_context"]["structure_1h"] = "BEARISH_LH_LL"
        htf_only_winner["candidate_context"]["structure_4h"] = "BEARISH_LH_LL"
        htf_only_winner["outcome"] = "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON"

        neutral_stop = self._valid_case()
        neutral_stop["setup_id"] = "REVERSAL:LONG:NEUTRAL_STOP"
        neutral_stop["outcome"] = "STOP_BEFORE_TP1"

        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(
            self._report([
                dual_opposition_stop, flow_only_winner, htf_only_winner, neutral_stop,
            ])
        )
        scenarios = audit["outcome_separation_audit"]["candidate_filter_scenarios"]
        conjunctive = scenarios["CONJUNCTIVE_OPPOSITION_VETO_ONLY"]
        self.assertEqual(conjunctive["retained"]["case_count"], 3)
        self.assertEqual(conjunctive["retained"]["stop_before_tp1_count"], 1)
        self.assertEqual(conjunctive["retained"]["tp1_reached_count"], 2)
        self.assertEqual(conjunctive["excluded"]["case_count"], 1)
        self.assertEqual(conjunctive["excluded"]["stop_before_tp1_count"], 1)
        self.assertEqual(conjunctive["excluded"]["tp1_reached_count"], 0)

        flow_not_opposed = scenarios["FLOW_NOT_OPPOSED_ONLY"]
        self.assertEqual(flow_not_opposed["retained"]["case_count"], 2)
        self.assertEqual(flow_not_opposed["retained"]["tp1_reached_count"], 1)
        self.assertEqual(flow_not_opposed["excluded"]["tp1_reached_count"], 1)
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])

    def test_reversal_freshness_cohorts_use_frozen_candidate_age_and_do_not_change_gate(self):
        fresh_win = self._valid_case()
        fresh_win["setup_id"] = "REVERSAL:LONG:FRESH_WIN"
        fresh_win["candidate_context"]["reversal_event_age_15m_bars"] = 1
        fresh_win["candidate_context"]["score"] = 85
        fresh_win["outcome"] = "TP2_REACHED_AFTER_TP1"

        fresh_stop = self._valid_case()
        fresh_stop["setup_id"] = "REVERSAL:LONG:FRESH_STOP"
        fresh_stop["candidate_context"]["reversal_event_age_15m_bars"] = 1
        fresh_stop["candidate_context"]["score"] = 70
        fresh_stop["outcome"] = "STOP_BEFORE_TP1"

        stale_win = self._valid_case()
        stale_win["setup_id"] = "REVERSAL:LONG:STALE_WIN"
        stale_win["candidate_context"]["reversal_event_age_15m_bars"] = 2
        stale_win["candidate_context"]["score"] = 85
        stale_win["outcome"] = "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON"

        stale_stop = self._valid_case()
        stale_stop["setup_id"] = "REVERSAL:LONG:STALE_STOP"
        stale_stop["candidate_context"]["reversal_event_age_15m_bars"] = 2
        stale_stop["candidate_context"]["score"] = 70
        stale_stop["outcome"] = "STOP_BEFORE_TP1"

        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(
            self._report([fresh_win, fresh_stop, stale_win, stale_stop])
        )
        separation = audit["outcome_separation_audit"]
        scenarios = separation["candidate_filter_scenarios"]
        fresh = scenarios["FRESH_REVERSAL_EVENT_AGE_1_ONLY"]
        stale = scenarios["REVERSAL_EVENT_AGE_2_PLUS_ONLY"]
        fresh_high_score = scenarios["FRESH_AGE_1_AND_SCORE_80_PLUS"]

        self.assertEqual(audit["gate_decisions"], {"PASS": 4, "WAIT": 0, "NO_TRADE": 0})
        self.assertEqual(fresh["retained"]["case_count"], 2)
        self.assertEqual(fresh["retained"]["stop_before_tp1_count"], 1)
        self.assertEqual(fresh["retained"]["tp1_reached_count"], 1)
        self.assertEqual(stale["retained"]["case_count"], 2)
        self.assertEqual(stale["retained"]["stop_before_tp1_count"], 1)
        self.assertEqual(stale["retained"]["tp1_reached_count"], 1)
        early_stale = scenarios["REVERSAL_EARLY_EVENT_AGE_2_PLUS_ONLY"]
        self.assertEqual(early_stale["retained"]["case_count"], 2)
        self.assertEqual(early_stale["retained"]["stop_before_tp1_count"], 1)
        self.assertEqual(early_stale["retained"]["tp1_reached_count"], 1)
        self.assertEqual(fresh_high_score["retained"]["case_count"], 1)
        self.assertEqual(fresh_high_score["retained"]["tp1_reached_count"], 1)

        # Freshness cohorts report uncertainty and explicit winner/stop retention trade-offs.
        self.assertEqual(fresh["retained"]["stop_rate_wilson_95_ci_pct"], [9.5, 90.5])
        self.assertEqual(fresh["tradeoff_vs_baseline"]["stop_exclusion_pct"], 50.0)
        self.assertEqual(fresh["tradeoff_vs_baseline"]["tp1_retention_pct"], 50.0)

        # Intraday mixed is a counterfactual research cohort, not a production gate.
        fresh_win["candidate_context"]["intraday_structure_alignment_state"] = "MIXED"
        fresh_stop["candidate_context"]["intraday_structure_alignment_state"] = "MIXED"
        audit_mixed = REPLAY_RENDERER.build_reversal_quality_gate_shadow(
            self._report([fresh_win, fresh_stop, stale_win, stale_stop])
        )
        mixed_scenarios = audit_mixed["outcome_separation_audit"]["candidate_filter_scenarios"]
        mixed = mixed_scenarios["FRESH_AGE_1_AND_INTRADAY_MIXED"]
        self.assertEqual(mixed["retained"]["case_count"], 2)
        self.assertEqual(mixed["retained"]["stop_before_tp1_count"], 1)
        self.assertEqual(mixed["retained"]["tp1_reached_count"], 1)
        self.assertEqual(
            mixed_scenarios["FRESH_AGE_1_INTRADAY_MIXED_AND_FLOW_SUPPORT"]["retained"]["case_count"],
            2,
        )

        self.assertEqual(
            separation["candidate_feature_breakdowns"]["REVERSAL_EVENT_AGE_15M_BARS"]["1"]["case_count"],
            2,
        )
        self.assertEqual(
            separation["candidate_feature_breakdowns"]["REVERSAL_EVENT_AGE_X_SIDE"]["AGE_1|SIDE_LONG"]["case_count"],
            2,
        )
        self.assertEqual(
            separation["candidate_feature_breakdowns"]["REVERSAL_EVENT_AGE_X_SCORE"]["AGE_1|SCORE_80_OR_MORE"]["case_count"],
            1,
        )
        self.assertEqual(
            separation["candidate_feature_breakdowns"]["REVERSAL_EVENT_AGE_X_FLOW"]["AGE_1|FLOW_ALL_KNOWN_LANES_SUPPORT"]["case_count"],
            2,
        )
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])

    def test_early_stop_cause_audit_separates_directional_failure_from_stop_recovery(self):
        def stopped(setup_id, age, diagnosis, recovered, mfe, wick):
            case = self._valid_case()
            case["setup_id"] = setup_id
            case["candidate_context"]["reversal_event_age_15m_bars"] = age
            case["outcome"] = "STOP_BEFORE_TP1"
            case["entry_failure_diagnosis"] = {
                "diagnosis": diagnosis,
                "post_stop_tp1_reached": recovered,
                "mfe_before_stop_r": mfe,
                "stop_wick_penetration_r": wick,
                "time_to_stop_minutes": 30,
                "post_stop_minutes_to_tp1_from_stop": 120 if recovered is True else None,
            }
            return case

        low_progress = stopped(
            "REVERSAL:LONG:LOW_PROGRESS", 1,
            "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE",
            False, 0.10, 0.02,
        )
        partial = stopped(
            "REVERSAL:LONG:PARTIAL", 1,
            "PARTIAL_FAVORABLE_PROGRESS_THEN_STOP",
            None, 0.80, 0.10,
        )
        recovered = stopped(
            "REVERSAL:SHORT:RECOVERED", 2,
            "STOP_TOO_TIGHT_OR_SWEEP",
            True, 0.20, 0.08,
        )
        unrelated = stopped(
            "TREND:SHORT:NOT_EARLY", 3,
            "STOP_TOO_TIGHT_OR_SWEEP",
            True, 0.30, 0.05,
        )
        unrelated["source"] = "TREND"

        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(
            self._report([low_progress, partial, recovered, unrelated])
        )
        stop_audit = audit["outcome_separation_audit"]["post_entry_stop_diagnosis"][
            "early_reversal_stop_cause_audit"
        ]
        self.assertEqual(stop_audit["status"], "READY_DIAGNOSTIC_ONLY")
        self.assertEqual(stop_audit["stop_case_count"], 3)
        self.assertEqual(stop_audit["candidate_snapshot_status_counts"]["VALID_AS_OF"], 3)
        self.assertEqual(
            stop_audit["by_diagnosis"]["LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE"][
                "post_stop_tp1_not_reached_complete_horizon_count"
            ],
            1,
        )
        self.assertEqual(
            stop_audit["by_diagnosis"]["STOP_TOO_TIGHT_OR_SWEEP"]["post_stop_tp1_reached_count"],
            1,
        )
        self.assertEqual(
            stop_audit["diagnosis_semantics"]["STOP_TOO_TIGHT_OR_SWEEP"],
            "OUTCOME_DEFINED_POST_STOP_TP1_RECOVERY",
        )
        self.assertIn(
            "not independent evidence",
            stop_audit["diagnosis_semantics_note"],
        )
        self.assertEqual(
            stop_audit["by_event_age_and_diagnosis"]["1|PARTIAL_FAVORABLE_PROGRESS_THEN_STOP"][
                "post_stop_tp1_unknown_or_incomplete_count"
            ],
            1,
        )
        panel = REPLAY_RENDERER.build_reversal_quality_gate_panel(audit)
        self.assertIn("Early Reversal Stop Outcome Attribution × Candidate Freshness", panel)
        self.assertIn("POST_STOP_TP1_RECOVERY (OUTCOME-DEFINED)", panel)
        self.assertIn("STOP_TOO_TIGHT_OR_SWEEP is assigned only when TP1 is reached after the original Stop", panel)
        self.assertIn("Median wick beyond Stop (R)", panel)
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])
        self.assertFalse(audit["replay_engine_rerun"])

    def test_early_low_progress_stop_discriminator_uses_candidate_time_features_only(self):
        def make_case(setup_id, age, flow_state, intraday_state, outcome, diagnosis=None, snapshot_offset_ms=0):
            case = self._valid_case()
            case["setup_id"] = setup_id
            case["outcome"] = outcome
            case["candidate_context"]["reversal_event_age_15m_bars"] = age
            case["candidate_context"]["flow_alignment_state"] = flow_state
            case["candidate_context"]["intraday_structure_alignment_state"] = intraday_state
            candidate_ms = case["candidate_time_ms"]
            case["candidate_context"]["snapshot_time_utc"] = datetime.fromtimestamp(
                (candidate_ms + snapshot_offset_ms) / 1000, tz=timezone.utc,
            ).isoformat()
            if diagnosis is not None:
                case["entry_failure_diagnosis"] = {"diagnosis": diagnosis}
            return case

        low_age1_opposed = make_case(
            "REVERSAL:LONG:LOW_AGE1_OPPOSED", 1, "OPPOSITION_MAJORITY",
            "MIXED", "STOP_BEFORE_TP1",
            "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE",
        )
        low_age2_mixed = make_case(
            "REVERSAL:LONG:LOW_AGE2_MIXED", 2, "MIXED",
            "OPPOSITION_MAJORITY", "STOP_BEFORE_TP1",
            "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE",
        )
        win_age1_support = make_case(
            "REVERSAL:LONG:WIN_AGE1_SUPPORT", 1, "SUPPORT_MAJORITY",
            "MIXED", "TP2_REACHED_AFTER_TP1",
        )
        win_age2_support = make_case(
            "REVERSAL:LONG:WIN_AGE2_SUPPORT", 2, "SUPPORT_MAJORITY",
            "MIXED", "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
        )
        win_age1_opposed = make_case(
            "REVERSAL:SHORT:WIN_AGE1_OPPOSED", 1, "OPPOSITION_MAJORITY",
            "OPPOSITION_MAJORITY", "TP1_THEN_STOP_BEFORE_TP2",
        )
        future_snapshot_low = make_case(
            "REVERSAL:LONG:FUTURE_SNAPSHOT_LOW", 1, "MIXED",
            "MIXED", "STOP_BEFORE_TP1",
            "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE",
            snapshot_offset_ms=60_000,
        )
        other_stop = make_case(
            "REVERSAL:LONG:OTHER_STOP", 1, "MIXED",
            "MIXED", "STOP_BEFORE_TP1",
            "STOP_TOO_TIGHT_OR_SWEEP",
        )
        unresolved = make_case(
            "REVERSAL:LONG:UNRESOLVED", 1, "MIXED",
            "MIXED", "ENTRY_ZONE_TOUCHED_ESTIMATED_NO_TP1_OR_SL_WITHIN_HORIZON",
        )

        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(self._report([
            low_age1_opposed, low_age2_mixed, win_age1_support, win_age2_support,
            win_age1_opposed, future_snapshot_low, other_stop, unresolved,
        ]))
        discriminator = audit["outcome_separation_audit"]["post_entry_stop_diagnosis"][
            "early_reversal_stop_cause_audit"
        ]["candidate_vs_tp1_discriminator_audit"]
        self.assertEqual(discriminator["comparison_cohort_counts"], {
            "low_progress_stop_count": 2,
            "tp1_winner_count": 3,
            "other_stop_diagnosis_excluded_count": 1,
            "unresolved_or_ambiguous_excluded_count": 1,
        })
        self.assertEqual(discriminator["candidate_snapshot_status_counts"]["AFTER_CANDIDATE"], 1)
        self.assertEqual(discriminator["valid_comparison_case_count"], 5)
        age1 = discriminator["candidate_only_filter_scenarios"]["AGE_1_ONLY"]
        self.assertEqual(age1["low_progress_stop_rejected"], 1)
        self.assertEqual(age1["low_progress_stop_rejection_pct"], 50.0)
        self.assertEqual(age1["tp1_winner_retained"], 2)
        self.assertEqual(age1["tp1_winner_retention_pct"], 66.7)
        age1_flow = discriminator["candidate_only_filter_scenarios"]["AGE_1_AND_FLOW_NOT_OPPOSED"]
        self.assertEqual(age1_flow["low_progress_stop_rejected"], 2)
        self.assertEqual(age1_flow["tp1_winner_retained"], 1)
        self.assertEqual(age1_flow["tp1_winner_retention_pct"], 33.3)
        self.assertEqual(
            discriminator["feature_distributions"]["FLOW_ALIGNMENT_STATE"]["OPPOSITION_MAJORITY"][
                "low_progress_stop_count"
            ],
            1,
        )
        hard_cases = discriminator["base_filter_hard_case_audit"]
        self.assertEqual(hard_cases["low_progress_stop_retained_count"], 0)
        self.assertEqual(hard_cases["tp1_winner_rejected_count"], 2)
        self.assertEqual(len(hard_cases["cases"]), 2)
        self.assertEqual(
            hard_cases["flow_opposition_salvage_check"]["low_progress_stop_selected"],
            1,
        )
        self.assertEqual(
            hard_cases["flow_opposition_salvage_check"]["tp1_winner_selected"],
            1,
        )
        self.assertTrue(all(
            item["snapshot_time_utc"] <= item["candidate_time_utc"]
            for item in hard_cases["cases"]
        ))
        self.assertIn(
            "AGE_1_AND_FLOW_NOT_OPPOSED_AND_H4_NOT_OPPOSED",
            discriminator["candidate_only_filter_scenarios"],
        )
        panel = REPLAY_RENDERER.build_reversal_quality_gate_panel(audit)
        self.assertIn("Low-Progress Stop vs TP1 Winner", panel)
        self.assertIn("TP1 winners retained", panel)
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])
        self.assertFalse(audit["replay_engine_rerun"])

    def test_candidate_time_feature_review_does_not_promote_score_rr_or_choch_filters(self):
        low_age1 = self._valid_case()
        low_age1["setup_id"] = "REVERSAL:LONG:LOW_AGE1"
        low_age1["candidate_context"].update({
            "score": 70,
            "risk_reward_1": 2.5,
            "choch_confirmed": True,
            "choch_1h_confirmed": False,
        })
        low_age1["entry_failure_diagnosis"] = {
            "diagnosis": "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE",
        }

        low_age2 = self._valid_case()
        low_age2["setup_id"] = "REVERSAL:LONG:LOW_AGE2"
        low_age2["candidate_context"].update({
            "reversal_event_age_15m_bars": 2,
            "score": 68,
            "risk_reward_1": 3.0,
            "choch_confirmed": False,
            "choch_1h_confirmed": False,
        })
        low_age2["entry_failure_diagnosis"] = {
            "diagnosis": "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE",
        }

        tp1_age1 = self._valid_case()
        tp1_age1["setup_id"] = "REVERSAL:LONG:TP1_AGE1"
        tp1_age1["candidate_context"].update({
            "score": 70,
            "risk_reward_1": 1.8,
            "choch_confirmed": False,
            "choch_1h_confirmed": False,
        })
        tp1_age1["outcome"] = "TP2_REACHED_AFTER_TP1"

        tp1_age2 = self._valid_case()
        tp1_age2["setup_id"] = "REVERSAL:LONG:TP1_AGE2"
        tp1_age2["candidate_context"].update({
            "reversal_event_age_15m_bars": 2,
            "score": 68,
            "risk_reward_1": 2.1,
            "choch_confirmed": False,
            "choch_1h_confirmed": False,
        })
        tp1_age2["outcome"] = "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON"

        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(
            self._report([low_age1, low_age2, tp1_age1, tp1_age2])
        )
        discriminator = audit["outcome_separation_audit"]["post_entry_stop_diagnosis"][
            "early_reversal_stop_cause_audit"
        ]["candidate_vs_tp1_discriminator_audit"]
        review = discriminator["candidate_time_feature_review"]
        self.assertEqual(review["cohort_counts"], {"LOW_PROGRESS_STOP": 2, "TP1_WINNER": 2})
        self.assertEqual(review["event_age_15m_bars"]["LOW_PROGRESS_STOP"]["AGE_2_PLUS"], 1)
        self.assertEqual(review["event_age_15m_bars"]["TP1_WINNER"]["AGE_2_PLUS"], 1)
        self.assertEqual(review["candidate_score"]["LOW_PROGRESS_STOP"]["median"], 69.0)
        self.assertEqual(review["candidate_score"]["TP1_WINNER"]["median"], 69.0)
        self.assertEqual(review["planned_risk_reward_1"]["LOW_PROGRESS_STOP"]["median"], 2.75)
        self.assertEqual(review["planned_risk_reward_1"]["TP1_WINNER"]["median"], 1.95)
        self.assertEqual(review["choch"]["15M"]["LOW_PROGRESS_STOP"]["confirmed_count"], 1)
        self.assertEqual(review["choch"]["15M"]["TP1_WINNER"]["confirmed_count"], 0)
        self.assertEqual(review["choch"]["1H"]["LOW_PROGRESS_STOP"]["confirmed_count"], 0)
        self.assertIn("NO_FILTER_PROMOTION", review["research_conclusion"])
        panel = REPLAY_RENDERER.build_reversal_quality_gate_panel(audit)
        self.assertIn("Candidate-Time Feature Review", panel)
        self.assertIn("candidateTimeFeatureReview", panel)
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])
        self.assertFalse(audit["replay_engine_rerun"])

    def test_candidate_snapshot_coverage_audit_blocks_cross_module_filter_extrapolation(self):
        candidate_time = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc).isoformat()
        cases = [
            {
                "setup_id": "EARLY_VALID_STOP",
                "source": "REVERSAL_EARLY",
                "candidate_time_utc": candidate_time,
                "candidate_time_ms": int(datetime.fromisoformat(candidate_time).timestamp() * 1000),
                "candidate_context": {
                    "snapshot_time_utc": candidate_time,
                    "flow_alignment_state": "MIXED",
                    "score": 70,
                },
                "outcome": "STOP_BEFORE_TP1",
                "entry_failure_diagnosis": {
                    "diagnosis": "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE",
                },
            },
            {
                "setup_id": "CONFIRMED_VALID_TP1",
                "source": "REVERSAL_CONFIRMED",
                "candidate_time_utc": candidate_time,
                "candidate_time_ms": int(datetime.fromisoformat(candidate_time).timestamp() * 1000),
                "candidate_context": {
                    "snapshot_time_utc": (
                        datetime.fromisoformat(candidate_time) - timedelta(minutes=15)
                    ).isoformat(),
                    "flow_alignment_state": "SUPPORT_MAJORITY",
                },
                "outcome": "TP2_REACHED_AFTER_TP1",
            },
            {
                "setup_id": "BREAKOUT_MISSING_CONTEXT",
                "source": "BREAKOUT_EARLY",
                "candidate_time_utc": candidate_time,
                "candidate_time_ms": int(datetime.fromisoformat(candidate_time).timestamp() * 1000),
                "candidate_context": None,
                "outcome": "STOP_BEFORE_TP1",
                "entry_failure_diagnosis": {
                    "diagnosis": "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE",
                },
            },
            {
                "setup_id": "TREND_FUTURE_CONTEXT",
                "source": "TREND",
                "candidate_time_utc": candidate_time,
                "candidate_time_ms": int(datetime.fromisoformat(candidate_time).timestamp() * 1000),
                "candidate_context": {
                    "snapshot_time_utc": (
                        datetime.fromisoformat(candidate_time) + timedelta(minutes=15)
                    ).isoformat(),
                    "flow_alignment_state": "SUPPORT_MAJORITY",
                },
                "outcome": "TP1_REACHED_TP2_UNREACHED_WITHIN_HORIZON",
            },
        ]
        audit = REPLAY_RENDERER.build_candidate_snapshot_coverage_audit({
            "summary": {
                "entry_decision_ohlc_execution_audit": {
                    "cases": cases,
                },
            },
        })
        self.assertEqual(audit["total_execution_case_count"], 4)
        self.assertEqual(audit["snapshot_status_counts"], {
            "VALID_AS_OF": 2,
            "MISSING_CONTEXT": 1,
            "MISSING_TIME": 0,
            "AFTER_CANDIDATE": 1,
        })
        self.assertEqual(
            audit["valid_snapshot_comparison_counts"],
            {
                "low_progress_stop_count": 1,
                "tp1_winner_count": 1,
                "binary_comparison_case_count": 2,
            },
        )
        self.assertEqual(
            audit["by_source"]["BREAKOUT_EARLY"]["snapshot_status_counts"]["MISSING_CONTEXT"],
            1,
        )
        self.assertEqual(
            audit["by_source"]["TREND"]["snapshot_status_counts"]["AFTER_CANDIDATE"],
            1,
        )
        self.assertEqual(
            audit["by_source"]["REVERSAL_CONFIRMED"]["valid_snapshot_label_counts"]["TP1_WINNER"],
            1,
        )
        self.assertIn("must not inherit filters learned from REVERSAL_EARLY", audit["interpretation"])
        self.assertFalse(audit["replay_engine_rerun"])
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])

    def test_reversal_filter_walk_forward_releases_only_strictly_prior_events_and_batches_same_time_peers(self):
        base_ms = int(datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)

        def make_case(setup_id, candidate_ms, label, age, release_offset_ms=500):
            case = self._valid_case()
            candidate_utc = datetime.fromtimestamp(candidate_ms / 1000, tz=timezone.utc)
            case["setup_id"] = setup_id
            case["candidate_time_ms"] = candidate_ms
            case["candidate_time_utc"] = candidate_utc.isoformat()
            case["candidate_context"]["snapshot_time_utc"] = candidate_utc.isoformat()
            case["candidate_context"]["reversal_event_age_15m_bars"] = age
            case["candidate_context"]["flow_alignment_state"] = "MIXED"
            case["candidate_context"]["intraday_structure_alignment_state"] = "MIXED"
            case["candidate_context"]["structure_4h"] = "BULLISH_HH_HL"
            case["price_path_first_event_time_ms"] = candidate_ms + release_offset_ms
            if label == "LOW_PROGRESS_STOP":
                case["outcome"] = "STOP_BEFORE_TP1"
                case["price_path_first_event"] = "STOP"
                case["entry_failure_diagnosis"] = {
                    "diagnosis": "LOW_FAVORABLE_PROGRESS_DIRECTIONAL_FAILURE_CANDIDATE",
                }
            else:
                case["outcome"] = "TP2_REACHED_AFTER_TP1"
                case["price_path_first_event"] = "TP1"
                case.pop("entry_failure_diagnosis", None)
            return case

        cases = []
        for index in range(12):
            label = "LOW_PROGRESS_STOP" if index < 6 else "TP1_WINNER"
            age = 2 if label == "LOW_PROGRESS_STOP" else 1
            cases.append(make_case(
                f"REVERSAL:LONG:TRAIN-{index:02d}",
                base_ms + index * 1_000,
                label,
                age,
            ))

        # This label is not mature at the next two candidates: its first event
        # occurs after their candidate timestamp and must not enter their history.
        lagged = make_case(
            "REVERSAL:LONG:LAGGED",
            base_ms + 11_900,
            "LOW_PROGRESS_STOP",
            2,
            release_offset_ms=600,
        )
        same_time_age1 = make_case(
            "REVERSAL:LONG:SAME-TIME-AGE1",
            base_ms + 12_000,
            "TP1_WINNER",
            1,
            release_offset_ms=1_000,
        )
        same_time_age2 = make_case(
            "REVERSAL:LONG:SAME-TIME-AGE2",
            base_ms + 12_000,
            "LOW_PROGRESS_STOP",
            2,
            release_offset_ms=1_000,
        )
        later = make_case(
            "REVERSAL:LONG:LATER",
            base_ms + 14_000,
            "TP1_WINNER",
            1,
        )
        cases.extend([lagged, same_time_age1, same_time_age2, later])

        report = self._report(cases)
        report["research_audits"] = {
            "replay_source_fingerprint_audit": {
                "status": "FAIL",
                "consumed_source_mismatch_count": 1,
            },
        }
        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(report)
        discriminator = audit["outcome_separation_audit"]["post_entry_stop_diagnosis"][
            "early_reversal_stop_cause_audit"
        ]["candidate_vs_tp1_discriminator_audit"]
        walk = discriminator["chronological_walk_forward_audit"]
        decisions = {item["setup_id"]: item for item in walk["cases"]}

        self.assertEqual(walk["candidate_count"], 16)
        self.assertEqual(walk["eligible_binary_label_count"], 16)
        self.assertEqual(walk["same_timestamp_candidate_group_count"], 1)
        self.assertTrue(walk["all_training_event_times_strictly_precede_candidate"])
        self.assertEqual(sum(walk["selected_rule_counts"].values()), walk["candidate_count"])
        self.assertEqual(walk["source_fingerprint_status"], "FAIL")
        self.assertEqual(walk["consumed_source_mismatch_count"], 1)
        self.assertFalse(walk["replay_engine_source_matches_saved_report"])

        peer_a = decisions["REVERSAL:LONG:SAME-TIME-AGE1"]
        peer_b = decisions["REVERSAL:LONG:SAME-TIME-AGE2"]
        self.assertEqual(peer_a["training_label_count"], 12)
        self.assertEqual(peer_b["training_label_count"], 12)
        self.assertEqual(peer_a["training_latest_event_time_ms"], peer_b["training_latest_event_time_ms"])
        self.assertEqual(peer_a["selected_rule"], "AGE_1_ONLY")
        self.assertEqual(peer_b["selected_rule"], "AGE_1_ONLY")
        self.assertEqual(peer_a["decision"], "RETAIN")
        self.assertEqual(peer_b["decision"], "FILTER_OUT")

        later_decision = decisions["REVERSAL:LONG:LATER"]
        self.assertEqual(later_decision["training_label_count"], 15)
        self.assertLess(
            later_decision["training_latest_event_time_ms"],
            later_decision["candidate_time_ms"],
        )
        self.assertEqual(walk["validation_scope"], (
            "CHRONOLOGICAL_WALK_FORWARD_WITHIN_ONE_REPLAY_WINDOW_NOT_INDEPENDENT_EXTERNAL_OOS"
        ))
        panel = REPLAY_RENDERER.build_reversal_quality_gate_panel(audit)
        self.assertIn("Strict Event-Time Walk-Forward", panel)
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])

    def test_both_higher_timeframes_opposing_produces_no_trade(self):
        case = self._valid_case()
        case["candidate_context"]["structure_1h"] = "BEARISH_LH_LL"
        case["candidate_context"]["structure_4h"] = "BEARISH_LH_LL"
        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(self._report([case]))
        self.assertEqual(audit["cases"][0]["checks"]["HIGHER_TIMEFRAME"], "NO_TRADE")
        self.assertEqual(audit["cases"][0]["decision"], "NO_TRADE")

    def test_missing_confirmed_snapshot_stays_wait_not_false_pass_or_no_trade(self):
        case = self._valid_case()
        case["source"] = "REVERSAL_CONFIRMED"
        case["candidate_context"] = None
        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(self._report([case]))
        self.assertEqual(audit["cases"][0]["decision"], "WAIT")
        self.assertEqual(audit["missing_candidate_context_count"], 1)
        self.assertEqual(audit["missing_candidate_context_by_source"], {
            "REVERSAL_EARLY": 0, "REVERSAL_CONFIRMED": 1,
        })
        self.assertTrue(any(
            "1 REVERSAL_CONFIRMED" in item for item in audit["limitations"]
        ))
        self.assertEqual(audit["status"], "PARTIAL_CONTEXT")

    def test_snapshot_after_candidate_is_rejected_as_lookahead_risk(self):
        case = self._valid_case()
        candidate_ms = case["candidate_time_ms"]
        case["candidate_context"]["snapshot_time_utc"] = datetime.fromtimestamp(
            (candidate_ms + 60_000) / 1000, tz=timezone.utc,
        ).isoformat()
        audit = REPLAY_RENDERER.build_reversal_quality_gate_shadow(self._report([case]))
        self.assertEqual(audit["cases"][0]["checks"]["AS_OF_SNAPSHOT"], "NO_TRADE")
        self.assertEqual(audit["cases"][0]["decision"], "NO_TRADE")




class ReversalEntryStageResearchTests(unittest.TestCase):
    @staticmethod
    def _report():
        def depth(
            touch, stop, tp1, unresolved, excluded, excluded_stop, excluded_tp1,
            median_delay, price_improvement, rr_delta, transitions, no_shallow=0,
            excluded_unresolved=0,
        ):
            resolved = stop + tp1
            return {
                "candidate_count": 73,
                "confirmation_count": 60,
                "entry_touch_count": touch,
                "stop_before_tp1_count": stop,
                "tp1_reached_count": tp1,
                "resolved_count": resolved,
                "stop_rate_pct": round(100.0 * stop / resolved, 2),
                "no_confirmation_count": 13,
                "invalidated_before_confirmation_count": 6,
                "tp1_before_entry_count": excluded_tp1,
                "no_shallow_pullback_count": no_shallow,
                "data_gap_count": 0,
                "ambiguous_count": 0,
                "median_entry_delay_minutes": median_delay,
                "median_risk_reward_1": 1.8,
                "outcome_counts": {
                    "STOP_BEFORE_TP1": stop,
                    "TP1_REACHED": tp1,
                    "NO_TP1_OR_STOP_WITHIN_HORIZON": unresolved,
                },
                "exclusion_cohort_audit": {
                    "excluded_setup_count": excluded,
                    "excluded_baseline_resolved_count": excluded_stop + excluded_tp1,
                    "excluded_baseline_stop_count": excluded_stop,
                    "excluded_baseline_tp1_count": excluded_tp1,
                    "excluded_baseline_unresolved_count": excluded_unresolved,
                    "excluded_baseline_stop_rate_pct": (
                        round(100.0 * excluded_stop / (excluded_stop + excluded_tp1), 2)
                        if excluded_stop + excluded_tp1 else None
                    ),
                    "by_exclusion_reason": {},
                },
                "paired_resolved_count": resolved,
                "paired_outcome_transitions": transitions,
                "hybrid_entry_comparison": {
                    "paired_resolved_outcome_count": resolved,
                    "paired_outcome_transitions": transitions,
                    "delayed_win_transition_count": 0,
                    "delayed_loss_transition_count": 0,
                    "median_delayed_entry_price_improvement_r_vs_early": price_improvement,
                    "median_risk_reward_1_delta_delayed_minus_early": rr_delta,
                    "median_mfe_delta_r_delayed_minus_early": -0.3,
                    "provisional_entry_quality_leader": "EARLY_ENTRY_QUALITY_EDGE",
                },
            }

        transitions_25 = {
            "EARLY_STOP_TO_DELAYED_STOP": 22,
            "EARLY_TP1_TO_DELAYED_TP1": 14,
        }
        transitions_38 = {
            "EARLY_STOP_TO_DELAYED_STOP": 22,
            "EARLY_TP1_TO_DELAYED_TP1": 13,
        }
        transitions_50 = {
            "EARLY_STOP_TO_DELAYED_STOP": 22,
            "EARLY_TP1_TO_DELAYED_TP1": 11,
        }
        return {
            "summary": {
                "entry_decision_ohlc_execution_audit": {
                    "verified_fill_count": 0,
                    "reversal_early_quality_diagnostic": {
                        "cohort_counts": {
                            "reversal_early_total": 73,
                            "stop_before_tp1": 41,
                            "tp1_reached": 18,
                            "unresolved_or_ambiguous_excluded": 14,
                            "resolved_directional_denominator": 59,
                        },
                    },
                    "delayed_entry_research": {
                        "status": "READY",
                        "candidate_count": 73,
                        "verified_fill_count": 0,
                        "confirmation_policy": "Later closed 15M close beyond candidate extreme.",
                        "pullback_policy": "Dynamic pullback based only on prior favourable extremes.",
                        "execution_policy": "Original SL and TP1 retained.",
                        "pullback_depths": {
                            "PULLBACK_25": depth(
                                50, 22, 14, 14, 23, 19, 4, 49.5, -0.2342, -0.6292,
                                transitions_25,
                            ),
                            "PULLBACK_38P2": depth(
                                49, 22, 13, 14, 24, 19, 5, 66.0, -0.1086, -0.3017,
                                transitions_38,
                            ),
                            "PULLBACK_50": depth(
                                43, 22, 11, 10, 30, 19, 7, 62.0, 0.0631, 0.1775,
                                transitions_50, no_shallow=4, excluded_unresolved=4,
                            ),
                        },
                    },
                },
            },
        }

    def test_chronological_walk_forward_is_exposed_without_claiming_external_oos(self):
        report = self._report()
        delayed = report["summary"]["entry_decision_ohlc_execution_audit"]["delayed_entry_research"]
        delayed["hybrid_entry_audit"] = {
            "adaptive_walk_forward": {
                "status": "READY",
                "history_window": 20,
                "minimum_history_observations": 10,
                "minimum_history_trades": 5,
                "candidate_count": 3,
                "warmup_candidate_count": 1,
                "walk_forward_decision_count": 2,
                "adaptive_known_out_of_sample_count": 1,
                "adaptive_unresolved_out_of_sample_count": 1,
                "adaptive_trade_count": 1,
                "adaptive_no_trade_count": 0,
                "adaptive_missed_tp1_before_entry_count": 0,
                "adaptive_stop_count": 1,
                "adaptive_tp1_count": 0,
                "adaptive_cumulative_reward_r_proxy": -1.0,
                "adaptive_mean_reward_r_proxy_per_candidate": -1.0,
                "adaptive_mean_reward_r_proxy_per_trade": -1.0,
                "selected_method_counts": {
                    "NO_TRADE_WARMUP": 1, "PULLBACK_25": 1, "PULLBACK_50": 1,
                },
                "fixed_method_benchmarks_same_out_of_sample_cohort": {
                    "EARLY": {
                        "known_candidate_count": 2, "trade_count": 2, "no_trade_count": 0,
                        "missed_tp1_before_entry_count": 0, "stop_count": 1, "tp1_count": 1,
                        "cumulative_reward_r_proxy": 0.5,
                        "mean_reward_r_proxy_per_candidate": 0.25,
                        "mean_reward_r_proxy_per_trade": 0.25,
                    },
                    "PULLBACK_25": {
                        "known_candidate_count": 1, "trade_count": 1, "no_trade_count": 0,
                        "missed_tp1_before_entry_count": 0, "stop_count": 1, "tp1_count": 0,
                        "cumulative_reward_r_proxy": -1.0,
                        "mean_reward_r_proxy_per_candidate": -1.0,
                        "mean_reward_r_proxy_per_trade": -1.0,
                    },
                },
            },
            "adaptive_cases_by_setup": {
                "WARMUP": {
                    "candidate_time_ms": 1795482899999,
                    "walk_forward_evaluation_eligible": False,
                    "selected_method": "NO_TRADE_WARMUP",
                },
                "STOP": {
                    "candidate_time_ms": 1795852799999,
                    "walk_forward_evaluation_eligible": True,
                    "selected_method": "PULLBACK_25",
                    "selected_result_known": True,
                    "selected_trade_entered": True,
                    "selected_outcome_class": "STOP",
                    "selected_missed_tp1_before_entry": False,
                },
                "UNKNOWN": {
                    "candidate_time_ms": 1795909499999,
                    "walk_forward_evaluation_eligible": True,
                    "selected_method": "PULLBACK_50",
                    "selected_result_known": False,
                    "selected_trade_entered": False,
                    "selected_outcome_class": "UNRESOLVED",
                    "selected_missed_tp1_before_entry": False,
                },
            },
        }
        audit = REPLAY_RENDERER.build_reversal_entry_stage_audit(report)
        walk = audit["adaptive_walk_forward"]

        self.assertEqual(walk["walk_forward_decision_count"], 2)
        self.assertEqual(walk["known_out_of_sample_count"], 1)
        self.assertEqual(walk["unresolved_out_of_sample_count"], 1)
        self.assertEqual(walk["selected_method_counts"]["PULLBACK_25"], 1)
        self.assertEqual(walk["fixed_method_benchmarks"]["EARLY"]["known_candidate_count"], 2)
        self.assertEqual(walk["fixed_method_benchmarks"]["PULLBACK_25"]["mean_reward_r_proxy_per_candidate"], -1.0)
        self.assertEqual(walk["weekly_walk_forward"]["2026-W48"]["stop_count"], 1)
        self.assertEqual(walk["weekly_walk_forward"]["2026-W48"]["unresolved_outcome_count"], 1)
        self.assertEqual(
            walk["validation_scope"],
            "CHRONOLOGICAL_WALK_FORWARD_WITHIN_ONE_REPLAY_WINDOW_NOT_INDEPENDENT_EXTERNAL_OOS",
        )
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])

    def test_entry_stage_audit_reconciles_baseline_exclusions_and_tradeoffs(self):
        audit = REPLAY_RENDERER.build_reversal_entry_stage_audit(self._report())
        p25 = audit["depths"]["PULLBACK_25"]
        p50 = audit["depths"]["PULLBACK_50"]

        self.assertEqual(audit["status"], "DESCRIPTIVE_ONLY_NOT_OOS_VALIDATED")
        self.assertEqual(audit["baseline_early"]["resolved_count"], 59)
        self.assertEqual(audit["baseline_early"]["stop_rate_pct_of_resolved"], 69.49)
        self.assertEqual(p25["entry_touch_count"], 50)
        self.assertEqual(p25["excluded_baseline_stop_count"], 19)
        self.assertEqual(p25["excluded_baseline_tp1_count"], 4)
        self.assertEqual(p25["baseline_tp1_retention_pct"], 77.78)
        self.assertEqual(p25["stop_rate_improvement_vs_early_pp"], 8.38)
        self.assertEqual(p25["paired_changed_outcome_transition_count"], 0)
        self.assertEqual(p50["excluded_baseline_unresolved_count"], 4)
        self.assertEqual(p50["median_entry_price_improvement_r_vs_early"], 0.0631)
        self.assertFalse(audit["decision_engine_v2_changed"])
        self.assertFalse(audit["entry_stop_logic_changed"])
        self.assertFalse(audit["replay_engine_rerun"])

class ReplayOHLCVRowLineageTests(unittest.TestCase):
    def test_sqlite_api_and_merged_row_fingerprints_reconcile_exact_replay_input(self):
        step = 60_000
        start_ms = 1_800_000_000_000
        end_ms = start_ms + 2 * step
        now_ms = end_ms + step + 1

        def candle(open_ms, price):
            return {
                "open_time_ms": open_ms,
                "close_time_ms": open_ms + step - 1,
                "open": price,
                "high": price + 2.0,
                "low": price - 2.0,
                "close": price + 1.0,
                "volume": 10.0,
                "quote_volume": 1000.0,
                "taker_buy_volume": 6.0,
                "taker_buy_quote_volume": 600.0,
            }

        database_rows = [candle(start_ms, 100.0)]
        api_rows = [
            candle(start_ms + step, 101.0),
            candle(start_ms + 2 * step, 102.0),
        ]
        source_audit = {}

        with patch.object(APP, "read_ohlcv_range", return_value=database_rows), \
             patch.object(APP.HistoricalReplayProvider, "_fetch_series", return_value=api_rows), \
             patch.object(APP.time, "time", return_value=now_ms / 1000.0), \
             patch.object(APP, "BINANCE_VISION_ARCHIVE", None):
            replay_rows = APP.HistoricalReplayProvider._fetch_series_with_database(
                "FUTURES", "1m", start_ms, end_ms, source_audit=source_audit,
            )

        self.assertEqual([row["open_time_ms"] for row in replay_rows], [
            start_ms, start_ms + step, start_ms + 2 * step,
        ])
        lineage = source_audit["FUTURES:1m"]["row_lineage"]
        self.assertEqual(lineage["version"], "OHLCV_ROW_LINEAGE_1.0")
        self.assertEqual(lineage["database"]["row_count"], 1)
        self.assertEqual(lineage["api_fill"]["row_count"], 2)
        self.assertEqual(lineage["vision_local"]["row_count"], 0)
        self.assertEqual(lineage["merged_replay_input"]["row_count"], 3)
        self.assertTrue(lineage["row_count_reconciliation"]["passed"])
        self.assertEqual(lineage["row_count_reconciliation"]["expected_rows"], 3)
        self.assertEqual(lineage["row_count_reconciliation"]["merged_rows"], 3)
        for source_name in ("database", "api_fill", "vision_local", "merged_replay_input"):
            self.assertRegex(lineage[source_name]["timestamp_sha256"], r"^[0-9a-f]{64}$")
            self.assertRegex(lineage[source_name]["ohlcv_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotEqual(
            lineage["database"]["ohlcv_sha256"],
            lineage["merged_replay_input"]["ohlcv_sha256"],
        )

    def test_capture_run_provenance_audit_keeps_unlinked_rows_unknown(self):
        run_id = "a" * 32
        rows = [
            {"_source_provenance": {
                "source": "BINANCE_USDM_PUBLIC_KLINES",
                "capture_run_id": run_id,
                "capture_run_status": "COLLECTOR_SUCCESS",
                "capture_run_link_status": "EXACT_CAPTURED_AT_MATCH",
                "collector": "LOCAL_WINDOWS",
                "dataset": "BINANCE_USDM_FUTURES:1m",
                "dataset_result_status": "READY",
                "dataset_result_inserted": 10,
            }},
            {"_source_provenance": {
                "source": "LEGACY_SOURCE",
                "capture_run_id": None,
                "capture_run_status": None,
                "collector": None,
            }},
        ]
        audit = APP.HistoricalReplayProvider._capture_run_provenance_audit(rows)
        self.assertEqual(audit["status"], "PARTIAL_CAPTURE_RUN_LINKAGE")
        self.assertEqual(audit["replay_sqlite_row_count"], 2)
        self.assertEqual(audit["rows_with_exact_single_capture_run_link"], 1)
        self.assertEqual(audit["rows_with_collector_run_link"], 1)
        self.assertEqual(audit["rows_without_exact_single_capture_run_link"], 1)
        self.assertEqual(audit["capture_run_count"], 1)
        self.assertEqual(audit["capture_runs"][0]["capture_run_id"], run_id)
        self.assertEqual(audit["dataset_result_status_counts"]["READY"], 1)
        self.assertEqual(audit["dataset_result_status_counts"]["NO_MATCHING_DATASET_RESULT"], 1)

    def test_capture_run_provenance_audit_reports_multi_run_derived_candle_as_partial(self):
        rows = [{
            "_source_provenance": {
                "kind": "DERIVED_FROM_1M",
                "source_records": [
                    {"source": "BINANCE_USDM_PUBLIC_KLINES", "capture_run_id": "a" * 32,
                     "capture_run_status": "COLLECTOR_SUCCESS", "collector": "LOCAL_WINDOWS"},
                    {"source": "BINANCE_USDM_PUBLIC_KLINES", "capture_run_id": "b" * 32,
                     "capture_run_status": "COLLECTOR_SUCCESS", "collector": "LOCAL_WINDOWS"},
                ],
            },
        }]
        audit = APP.HistoricalReplayProvider._capture_run_provenance_audit(rows)
        self.assertEqual(audit["status"], "PARTIAL_CAPTURE_RUN_LINKAGE")
        self.assertEqual(audit["rows_with_exact_single_capture_run_link"], 0)
        self.assertEqual(audit["rows_with_collector_run_link"], 0)
        self.assertEqual(audit["rows_without_exact_single_capture_run_link"], 1)
        self.assertEqual(audit["capture_run_count"], 2)


    def test_identical_source_rows_produce_stable_fingerprints_independent_of_input_order(self):
        step = 60_000
        start_ms = 1_800_000_000_000
        end_ms = start_ms + step
        now_ms = end_ms + step + 1

        def candle(open_ms, price):
            return {
                "open_time_ms": open_ms, "close_time_ms": open_ms + step - 1,
                "open": price, "high": price + 1, "low": price - 1,
                "close": price, "volume": 1, "quote_volume": 10,
                "taker_buy_volume": 0.5, "taker_buy_quote_volume": 5,
            }

        rows = [candle(start_ms, 100.0), candle(start_ms + step, 101.0)]
        fingerprints = []
        for ordered_rows in (rows, list(reversed(rows))):
            audit = {}
            with patch.object(APP, "read_ohlcv_range", return_value=[]), \
                 patch.object(APP.HistoricalReplayProvider, "_fetch_series", return_value=ordered_rows), \
                 patch.object(APP.time, "time", return_value=now_ms / 1000.0), \
                 patch.object(APP, "BINANCE_VISION_ARCHIVE", None):
                APP.HistoricalReplayProvider._fetch_series_with_database(
                    "FUTURES", "1m", start_ms, end_ms, source_audit=audit,
                )
            fingerprints.append(audit["FUTURES:1m"]["row_lineage"]["api_fill"]["ohlcv_sha256"])
        self.assertEqual(fingerprints[0], fingerprints[1])


class ReplayChartMarkerRendererCompatibilityTests(unittest.TestCase):
    def test_renderer_supports_entry_marker_free_chart_template(self):
        html = '<script>if(x.kind==="major"||x.kind==="stop"||x.kind==="reclaim"||x.kind==="tp1_hit"){drawLabel(x);}</script>'
        rendered = REPLAY_RENDERER._ensure_chart_marker_labels(html)
        self.assertIn('x.kind==="tp1_reached"', rendered)
        self.assertIn('x.kind==="tp2_reached"', rendered)
        self.assertNotIn('x.kind==="entry"', rendered)

    def test_renderer_upgrades_legacy_chart_template_without_leaving_entry_label(self):
        html = '<script>if(x.kind==="major"||x.kind==="entry"||x.kind==="stop"||x.kind==="reclaim"||x.kind==="tp1_hit"){drawLabel(x);}</script>'
        rendered = REPLAY_RENDERER._ensure_chart_marker_labels(html)
        self.assertIn('x.kind==="tp1_reached"', rendered)
        self.assertNotIn('x.kind==="entry"', rendered)

    def test_renderer_rejects_unknown_chart_marker_template(self):
        with self.assertRaisesRegex(ValueError, "marker-label template is missing"):
            REPLAY_RENDERER._ensure_chart_marker_labels("<script>function draw(){}</script>")


class ReversalWalkForwardTargetAuditTests(unittest.TestCase):
    def test_filter_active_oos_metrics_below_selection_targets_are_flagged(self):
        audit = {
            "outcome_separation_audit": {
                "post_entry_stop_diagnosis": {
                    "early_reversal_stop_cause_audit": {
                        "candidate_vs_tp1_discriminator_audit": {
                            "chronological_walk_forward_audit": {
                                "candidate_count": 74,
                                "minimum_tp1_retention_pct": 70,
                                "minimum_balanced_accuracy_pct": 55,
                                "validation_scope": "CHRONOLOGICAL_WALK_FORWARD_WITHIN_ONE_REPLAY_WINDOW_NOT_INDEPENDENT_EXTERNAL_OOS",
                                "oos_binary_metrics_all_decisions": {
                                    "binary_label_case_count": 40,
                                    "tp1_winner_retention_pct": 73.68,
                                    "balanced_accuracy_pct": 53.51,
                                },
                                "oos_binary_metrics_filter_active_only": {
                                    "binary_label_case_count": 27,
                                    "tp1_winner_retention_pct": 58.33,
                                    "balanced_accuracy_pct": 52.5,
                                },
                            },
                        },
                    },
                },
            },
        }
        result = REPLAY_RENDERER.build_reversal_walk_forward_oos_validation(audit)
        self.assertEqual(result["status"], "WITHIN_WINDOW_TARGETS_NOT_MET")
        self.assertEqual(
            result["metrics"]["TP1_WINNER_RETENTION"]["filter_active_status"],
            "BELOW_TARGET",
        )
        self.assertEqual(
            result["metrics"]["BALANCED_ACCURACY"]["filter_active_status"],
            "BELOW_TARGET",
        )
        self.assertFalse(result["decision_engine_v2_changed"])
        self.assertFalse(result["entry_stop_logic_changed"])
        self.assertFalse(result["replay_engine_rerun"])

    def test_missing_walk_forward_metrics_are_not_treated_as_pass(self):
        result = REPLAY_RENDERER.build_reversal_walk_forward_oos_validation({})
        self.assertEqual(result["status"], "NOT_ASSESSABLE")


if __name__ == "__main__":
    unittest.main(verbosity=2)