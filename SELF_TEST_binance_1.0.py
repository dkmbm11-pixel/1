"""Focused regression tests for the standalone Binance 1.0 application."""
import asyncio
import importlib.util
import tempfile
import sys
import time
import unittest
from pathlib import Path

SOURCE = Path(__file__).with_name("binance 1.0.py")
SPEC = importlib.util.spec_from_file_location("binance_1_0_app", SOURCE)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Could not load Binance 1.0 source.")
APP = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = APP
SPEC.loader.exec_module(APP)


class BinanceMetricProviderTests(unittest.TestCase):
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
        self.assertAlmostEqual(result["value"], 20.0)
        self.assertIn("period START", result["basis"])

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
