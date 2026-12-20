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



class HeatmapRangeSelectionTests(unittest.TestCase):
    def test_waits_for_full_page_load_and_stable_range_chip_before_selection(self):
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
            reads = iter([None, "24 hour", "24 hour", "24 hour"])

            async def fake_read(_page):
                value = next(reads)
                page.events.append(("range_read", value))
                return value

            worker._async_read_display_range = fake_read
            result = await worker._async_wait_heatmap_ready(
                page, "24 hour", "24h", timeout_ms=5000, stable_samples=3
            )
            return page, result

        page, result = asyncio.run(run_check())
        self.assertEqual(page.events[0][0:2], ("load_state", "load"))
        self.assertEqual(result["load_event"], "FIRED")
        self.assertEqual(result["document_ready_state"], "complete")
        self.assertEqual(result["toolbar_stable_samples"], 3)
        first_range_read = next(i for i, item in enumerate(page.events) if item[0] == "range_read")
        self.assertLess(0, first_range_read)

    def test_wait_for_heatmap_ready_fails_closed_if_range_toolbar_never_appears(self):
        class FakePage:
            async def wait_for_load_state(self, state, timeout):
                self.load_state = state

            async def evaluate(self, _script):
                return "complete"

            async def wait_for_timeout(self, _milliseconds):
                return None

        async def run_check():
            worker = object.__new__(APP.LiquidationWorker)

            async def fake_read(_page):
                return None

            worker._async_read_display_range = fake_read
            return await worker._async_wait_heatmap_ready(
                FakePage(), "3 day", "3d", timeout_ms=1000, stable_samples=2
            )

        with self.assertRaisesRegex(RuntimeError, "Không thực hiện click Range"):
            asyncio.run(run_check())

    def test_chromium_windows_start_maximized_not_minimized(self):
        args = APP.chromium_window_launch_args()
        self.assertIn("--start-maximized", args)
        self.assertNotIn("--start-minimized", args)
        self.assertIn("--window-position=0,0", args)

    def test_coinGlass_range_labels_match_exact_menu_text(self):
        expected = (
            ("24 hour", "24h"),
            ("3 day", "3d"),
            ("1 week", "7d"),
        )
        self.assertEqual(APP.LIQUIDATION_RANGES, expected)
        for label, _code in expected:
            self.assertEqual(APP.LiquidationWorker._canonical_range_text(label), label)
            self.assertEqual(APP.LiquidationWorker._canonical_range_text(label.upper()), label)

    def test_auto_range_selection_sets_and_verifies_each_heatmap_page_after_open(self):
        class FakeMouse:
            def __init__(self, page):
                self.page = page

            async def click(self, x, y):
                if not self.page.menu_open:
                    self.page.menu_open = True
                    return
                if y < 80:
                    self.page.current = "24 hour"
                elif y < 130:
                    self.page.current = "3 day"
                else:
                    self.page.current = "1 week"

        class FakeKeyboard:
            def __init__(self, page):
                self.page = page

            async def press(self, key):
                if key == "Escape":
                    self.page.menu_open = False

        class FakeRangePage:
            def __init__(self):
                self.current = "24 hour"
                self.menu_open = False
                self.front_count = 0
                self.mouse = FakeMouse(self)
                self.keyboard = FakeKeyboard(self)

            async def bring_to_front(self):
                self.front_count += 1

            async def evaluate(self, script, *args):
                if "const rangeText=s=>" in script:
                    return {"x": 20, "y": 20, "method": "DOM_RANGE_CONTROL"}
                if "const aliases = new Map" in script:
                    if not self.menu_open:
                        return []
                    labels = [("24 hour", 45), ("3 day", 95), ("1 week", 145)]
                    return [{
                        "label": label, "selected": self.current == label,
                        "role": "menuitem", "cls": "dropdown-option",
                        "x": 100, "y": y, "w": 100, "h": 30,
                    } for label, y in labels]
                if "const selector='button,[role=button]" in script:
                    return [{
                        "text": "Range " + self.current, "aria": "", "title": "",
                        "area": 100, "y": 20, "x": 20,
                    }]
                return None

            async def wait_for_timeout(self, milliseconds):
                return None

        async def run_checks():
            worker = object.__new__(APP.LiquidationWorker)
            pages = {code: FakeRangePage() for code in ("24h", "3d", "7d")}
            targets = {"24h": "24 hour", "3d": "3 day", "7d": "1 week"}
            results = {}
            for code, label in targets.items():
                results[code] = await worker._async_select_range(pages[code], label, code)
            return pages, results

        pages, results = asyncio.run(run_checks())
        for code, label in (("24h", "24 hour"), ("3d", "3 day"), ("7d", "1 week")):
            self.assertEqual(pages[code].current, label)
            self.assertTrue(results[code]["verified"])
            self.assertEqual(results[code]["target"], label)
            self.assertEqual(pages[code].front_count, 1)

    def test_heatmap_range_pages_are_activated_and_selected_sequentially(self):
        class FakePage:
            def __init__(self):
                self.current = None

            async def bring_to_front(self):
                return None

            async def wait_for_timeout(self, _milliseconds):
                return None

        async def run_checks():
            worker = object.__new__(APP.LiquidationWorker)
            worker.range_pages = {}
            worker.range_selection_status = {}
            worker.range_tabs_shared = False
            order = []

            async def fake_select(page, label, code):
                order.append(code)
                page.current = label
                await asyncio.sleep(0)
                return {"range_code": code, "target": label, "verified": True}

            async def fake_read(page):
                return page.current

            worker._async_select_range = fake_select
            worker._async_read_display_range = fake_read
            selected = [
                ("24 hour", "24h", FakePage()),
                ("3 day", "3d", FakePage()),
                ("1 week", "7d", FakePage()),
            ]
            results = await worker._async_select_ranges_sequential(selected)
            return order, results, worker

        order, results, worker = asyncio.run(run_checks())
        self.assertEqual(order, ["24h", "3d", "7d"])
        self.assertEqual(len(results), 3)
        self.assertTrue(all(item["verified"] for item in results))
        self.assertFalse(worker.range_tabs_shared)

    def test_range_menu_detection_accepts_plain_dom_rows_without_semantic_roles(self):
        class FakePage:
            async def bring_to_front(self):
                return None

        async def run_check():
            worker = object.__new__(APP.LiquidationWorker)

            async def no_ocr(_page, _tag):
                return [], {}

            worker._async_ocr_viewport_lines = no_ocr
            menu = [
                {"label": "24 hour", "selected": True, "role": "", "cls": "", "x": 100, "y": 80, "w": 110, "h": 30},
                {"label": "3 day", "selected": False, "role": "", "cls": "", "x": 100, "y": 114, "w": 110, "h": 30},
                {"label": "1 week", "selected": False, "role": "", "cls": "", "x": 100, "y": 148, "w": 110, "h": 30},
            ]
            return await worker._async_range_menu_is_open(FakePage(), menu)

        self.assertTrue(asyncio.run(run_check()))

    def test_detects_coinGlass_range_state_shared_across_tabs(self):
        class FakePage:
            def __init__(self, current):
                self.current = current

            async def bring_to_front(self):
                return None

            async def wait_for_timeout(self, _milliseconds):
                return None

        async def run_checks():
            worker = object.__new__(APP.LiquidationWorker)

            async def fake_read(page):
                return page.current

            worker._async_read_display_range = fake_read
            selected = [
                ("24 hour", "24h", FakePage("1 week")),
                ("3 day", "3d", FakePage("1 week")),
                ("1 week", "7d", FakePage("1 week")),
            ]
            return await worker._async_detect_shared_range_state(selected)

        state = asyncio.run(run_checks())
        self.assertTrue(state["shared"])
        self.assertEqual(set(state["observed"].values()), {"1 week"})

    def test_range_selector_switches_to_shared_tab_mode_when_tabs_sync(self):
        class FakePage:
            async def bring_to_front(self):
                return None

            async def wait_for_timeout(self, _milliseconds):
                return None

        async def run_checks():
            worker = object.__new__(APP.LiquidationWorker)
            shared = {"current": "24 hour"}
            pages = [FakePage(), FakePage(), FakePage()]
            selected = [
                ("24 hour", "24h", pages[0]),
                ("3 day", "3d", pages[1]),
                ("1 week", "7d", pages[2]),
            ]
            worker.range_pages = {code: page for _label, code, page in selected}
            worker.range_selection_status = {}
            worker.range_tabs_shared = False

            async def fake_select(_page, label, code):
                shared["current"] = label
                return {"range_code": code, "target": label, "verified": True}

            async def fake_read(_page):
                return shared["current"]

            worker._async_select_range = fake_select
            worker._async_read_display_range = fake_read
            results = await worker._async_select_ranges_sequential(selected)
            return worker, pages, results

        worker, pages, results = asyncio.run(run_checks())
        self.assertTrue(worker.range_tabs_shared)
        self.assertEqual(len({id(page) for page in worker.range_pages.values()}), 1)
        self.assertTrue(all(item["method"] == "SHARED_TAB_SEQUENTIAL" for item in results))
        self.assertEqual(set(worker.range_selection_status), {"24h", "3d", "7d"})


    def test_shared_range_mode_captures_one_period_at_a_time_on_same_tab(self):
        async def run_checks(temp_dir):
            worker = object.__new__(APP.LiquidationWorker)

            class FakePage:
                def is_closed(self):
                    return False

            page = FakePage()
            worker.range_pages = {"24h": page, "3d": page, "7d": page}
            worker.range_tabs_shared = True
            calls = []

            async def fake_capture(range_codes, data):
                calls.append((range_codes[0], data["session_dir"]))
                return ([{"range_code": range_codes[0]}], [], Path(data["session_dir"]))

            worker._capture_ranges_concurrently = fake_capture
            result = await worker._capture_ranges_shared_tab_sequential(
                ["24h", "3d", "7d"], {"session_dir": temp_dir}
            )
            return calls, result

        with tempfile.TemporaryDirectory() as temp_dir:
            calls, (successes, failures, session) = asyncio.run(run_checks(temp_dir))
        self.assertEqual([code for code, _path in calls], ["24h", "3d", "7d"])
        self.assertEqual(len(successes), 3)
        self.assertEqual(failures, [])
        self.assertEqual(session, Path(temp_dir))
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
