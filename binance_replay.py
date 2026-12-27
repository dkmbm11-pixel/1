# -*- coding: utf-8 -*-
"""Historical, no-lookahead replay for Binance 1.0.

The replay uses only fully closed Binance klines and the existing BTCAnalysisEngine
rule functions. It never sends orders and only uses timestamped Binance market data.
"""
from __future__ import annotations

import csv
import json
import math
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class ReplayCancelled(RuntimeError):
    pass


class HistoricalReplayProvider:
    SYMBOL = "BTCUSDT"
    MAX_REPLAY_DAYS = 240
    MAX_EXECUTION_TAPE_DAYS = MAX_REPLAY_DAYS
    PAGE_LIMIT = 1000
    INTERVAL_MS = {
        "5m": 5 * 60 * 1000,
        "15m": 15 * 60 * 1000,
        "1h": 60 * 60 * 1000,
        "4h": 4 * 60 * 60 * 1000,
        "1d": 24 * 60 * 60 * 1000,
    }
    FUTURES_BASES = (
        "https://fapi.binance.com",
        "https://fapi1.binance.com",
        "https://fapi2.binance.com",
    )
    SPOT_BASES = (
        "https://api.binance.com",
        "https://api1.binance.com",
        "https://api2.binance.com",
    )

    @classmethod
    def validate_range(cls, start_ms, end_ms, now_ms=None):
        start_ms, end_ms = int(start_ms), int(end_ms)
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        if start_ms <= 0 or end_ms <= start_ms:
            raise ValueError("Khoảng Replay không hợp lệ: ngày kết thúc phải sau ngày bắt đầu.")
        if end_ms - start_ms > cls.MAX_REPLAY_DAYS * 24 * 60 * 60 * 1000:
            raise ValueError(f"Replay tối đa {cls.MAX_REPLAY_DAYS} ngày mỗi lượt.")
        if start_ms >= now_ms:
            raise ValueError("Ngày bắt đầu Replay phải nằm trong quá khứ.")
        return start_ms, min(end_ms, now_ms - 1)

    @classmethod
    def _request_json(cls, market, interval, cursor_ms, end_ms):
        if market == "SPOT":
            bases, path = cls.SPOT_BASES, "/api/v3/klines"
        elif market == "FUTURES":
            bases, path = cls.FUTURES_BASES, "/fapi/v1/klines"
        else:
            raise ValueError("Market Replay không hợp lệ.")
        params = urlencode({
            "symbol": cls.SYMBOL,
            "interval": interval,
            "startTime": int(cursor_ms),
            "endTime": int(end_ms),
            "limit": cls.PAGE_LIMIT,
        })
        errors = []
        for base in bases:
            try:
                request = Request(
                    base + path + "?" + params,
                    headers={"User-Agent": "Binance-1.0-Historical-Replay/1.0", "Accept": "application/json"},
                )
                with urlopen(request, timeout=12.0) as response:
                    if int(getattr(response, "status", 200)) != 200:
                        raise RuntimeError("HTTP " + str(getattr(response, "status", "unknown")))
                    payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, list):
                    raise ValueError("Binance Klines trả dữ liệu không phải danh sách.")
                return payload
            except Exception as exc:
                errors.append(base + ": " + type(exc).__name__ + ": " + str(exc))
        raise RuntimeError("Không tải được Binance " + market + " " + interval + ": " + " | ".join(errors))

    @classmethod
    def parse_kline_rows(cls, raw_rows, interval, now_ms=None):
        if interval not in cls.INTERVAL_MS:
            raise ValueError("Kline interval không được hỗ trợ: " + str(interval))
        interval_ms = cls.INTERVAL_MS[interval]
        now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
        parsed, by_open = [], {}
        for row in raw_rows if isinstance(raw_rows, list) else []:
            if not isinstance(row, (list, tuple)) or len(row) < 11:
                continue
            try:
                open_ms, close_ms = int(row[0]), int(row[6])
                opn, high, low, close = (float(row[i]) for i in (1, 2, 3, 4))
                volume = float(row[5])
                quote_volume = float(row[7])
                taker_buy_volume = float(row[9])
                taker_buy_quote_volume = float(row[10])
            except (TypeError, ValueError, OverflowError):
                continue
            if close_ms >= now_ms:
                continue
            if open_ms % interval_ms != 0:
                raise ValueError(
                    f"{interval}: open timestamp nến không căn lưới interval ({open_ms})."
                )
            values = (opn, high, low, close, volume, quote_volume, taker_buy_volume, taker_buy_quote_volume)
            if not all(math.isfinite(value) for value in values):
                continue
            # Binance taker-buy fields are subsets of total base/quote volume.
            # Reject malformed rows before they can distort the signed Flow proxy.
            if min(volume, quote_volume, taker_buy_volume, taker_buy_quote_volume) < 0:
                continue
            base_volume_tolerance = max(1e-12, abs(volume) * 1e-10)
            quote_volume_tolerance = max(1e-12, abs(quote_volume) * 1e-10)
            if (
                taker_buy_volume > volume + base_volume_tolerance
                or taker_buy_quote_volume > quote_volume + quote_volume_tolerance
            ):
                continue
            if min(opn, high, low, close) <= 0 or high < max(opn, close, low) or low > min(opn, close):
                continue
            if close_ms + 1 != open_ms + interval_ms:
                raise ValueError(
                    f"{interval}: timestamp nến không khớp interval ({open_ms}->{close_ms})."
                )
            candle = {
                "open_time_ms": open_ms,
                "close_time_ms": close_ms,
                "open": opn,
                "high": high,
                "low": low,
                "close": close,
                "volume": volume,
                "quote_volume": quote_volume,
                "taker_buy_volume": taker_buy_volume,
                "taker_buy_quote_volume": taker_buy_quote_volume,
            }
            previous = by_open.get(open_ms)
            if previous is not None:
                if previous != candle:
                    raise ValueError(
                        f"{interval}: nến trùng timestamp nhưng dữ liệu OHLCV không nhất quán ({open_ms})."
                    )
                continue
            by_open[open_ms] = candle
            parsed.append(candle)
        parsed.sort(key=lambda item: item["open_time_ms"])
        return parsed

    @classmethod
    def _fetch_series(cls, market, interval, start_ms, end_ms, cancel_event=None):
        interval_ms = cls.INTERVAL_MS[interval]
        cursor = int(start_ms) - (int(start_ms) % interval_ms)
        end_ms = int(end_ms)
        by_open = {}
        while cursor <= end_ms:
            if cancel_event is not None and cancel_event.is_set():
                raise ReplayCancelled("Người dùng đã dừng Replay.")
            raw_rows = cls._request_json(market, interval, cursor, end_ms)
            if not raw_rows:
                break
            parsed = cls.parse_kline_rows(raw_rows, interval)
            for candle in parsed:
                if start_ms <= candle["open_time_ms"] <= end_ms:
                    open_ms = candle["open_time_ms"]
                    previous = by_open.get(open_ms)
                    if previous is not None and previous != candle:
                        raise ValueError(
                            f"{market} {interval}: nến trùng timestamp nhưng dữ liệu OHLCV "
                            f"không nhất quán ({open_ms})."
                        )
                    by_open[open_ms] = candle
            page_opens = []
            for row in raw_rows:
                try:
                    page_opens.append(int(row[0]))
                except (TypeError, ValueError, IndexError):
                    continue
            if not page_opens:
                break
            last_open = max(page_opens)
            next_cursor = last_open + interval_ms
            if next_cursor <= cursor:
                raise RuntimeError(f"Binance pagination không tiến lên ở {market} {interval}.")
            cursor = next_cursor
            if len(raw_rows) < cls.PAGE_LIMIT:
                break
            time.sleep(0.015)
        candles = sorted(by_open.values(), key=lambda item: item["open_time_ms"])
        for previous, current in zip(candles, candles[1:]):
            if current["open_time_ms"] - previous["open_time_ms"] != interval_ms:
                raise ValueError(
                    f"{market} {interval}: dữ liệu lịch sử thiếu/lệch nến giữa "
                    f"{previous['open_time_ms']} và {current['open_time_ms']}."
                )
        if not candles:
            raise RuntimeError(f"Binance không trả nến {market} {interval} trong khoảng đã chọn.")
        return candles

    @classmethod
    def fetch_all(cls, start_ms, end_ms, cancel_event=None, progress=None):
        start_ms, end_ms = cls.validate_range(start_ms, end_ms)
        now_ms = int(time.time() * 1000)
        end_ms = min(end_ms, now_ms - 1)
        if end_ms <= start_ms:
            raise ValueError("Không còn nến đã đóng trong khoảng thời gian đã chọn.")
        warnings = []
        frames = {}
        # Warm-up candles are fetched before the selected replay start. Each timeframe
        # is independently filtered to its last fully closed candle during replay.
        warmup = {"15m": 8, "1h": 8, "4h": 35, "1d": 60}
        for index, interval in enumerate(("15m", "1h", "4h", "1d"), start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise ReplayCancelled("Người dùng đã dừng Replay.")
            fetch_start = start_ms - warmup[interval] * 24 * 60 * 60 * 1000
            if progress:
                progress(0.03 + index * 0.07, f"Đang tải Binance Futures {interval.upper()} OHLC…")
            candles = cls._fetch_series("FUTURES", interval, fetch_start, end_ms, cancel_event)
            frames[interval] = candles
        flow_data = {}
        flow_start = start_ms - 6 * 60 * 60 * 1000
        for index, market in enumerate(("SPOT", "FUTURES"), start=1):
            if cancel_event is not None and cancel_event.is_set():
                raise ReplayCancelled("Người dùng đã dừng Replay.")
            if progress:
                progress(0.35 + index * 0.07, f"Đang tải Binance {market} 5M flow history…")
            try:
                flow_data[market.lower()] = cls._fetch_series(
                    market, "5m", flow_start, end_ms, cancel_event
                )
            except Exception as exc:
                if isinstance(exc, ReplayCancelled):
                    raise
                flow_data[market.lower()] = []
                warnings.append(f"{market} 5M flow không khả dụng: {type(exc).__name__}: {exc}")
        if len(frames.get("15m", [])) < 40 or len(frames.get("1h", [])) < 40 or len(frames.get("4h", [])) < 40:
            raise ValueError("Không đủ warm-up OHLC tối thiểu 40 nến cho 15M/1H/4H.")
        return {
            "symbol": cls.SYMBOL,
            "market": "BINANCE_USDM_FUTURES",
            "start_ms": start_ms,
            "end_ms": end_ms,
            "frames": frames,
            "flow_5m": flow_data,
            "flow_source": "Binance Spot + USD-M Futures 5M Klines · taker-buy quote-volume delta proxy",
            "warnings": warnings,
            "data_quality": "READY" if not warnings else "PARTIAL_FLOW",
        }


class HistoricalReplayEngine:
    """Walk-forward replay using only candles closed at each replay timestamp."""

    @staticmethod
    def _delta_window(bars, end_index, window_bars):
        start_index = end_index - window_bars
        if start_index < 0:
            return None
        window = bars[start_index:end_index]
        if len(window) != window_bars:
            return None
        delta = math.fsum(
            2.0 * float(item.get("taker_buy_quote_volume", 0.0))
            - float(item.get("quote_volume", 0.0))
            for item in window
        )
        if not math.isfinite(delta) or abs(delta) < 1e-12:
            return None
        return {"direction": "BULLISH" if delta > 0 else "BEARISH", "value": round(delta, 8)}

    @classmethod
    def _flow_at(cls, flow_data, spot_index, futures_index):
        definitions = (
            ("spot", "spot_cvd_15m", 3, spot_index),
            ("spot", "spot_cvd_1h", 12, spot_index),
            ("spot", "spot_cvd_4h", 48, spot_index),
            ("futures", "futures_cvd_15m", 3, futures_index),
            ("futures", "futures_cvd_1h", 12, futures_index),
        )
        snapshot = {"spot": {}, "futures": {}}
        metrics = []
        for group, metric_id, count, end_index in definitions:
            bars = flow_data.get(group) or []
            result = cls._delta_window(bars, end_index, count)
            if result is None:
                continue
            snapshot[group][metric_id] = result["direction"]
            metrics.append({
                "id": metric_id,
                "value": result["value"],
                "direction": result["direction"],
                "status": "PARSED",
                "freshness": "FRESH",
                "source": "BINANCE_5M_KLINE_REPLAY_PROXY",
            })
        return snapshot, metrics

    @staticmethod
    def _status(value, default="—"):
        if isinstance(value, dict):
            return str(value.get("state") or value.get("status") or default)
        return default if value in (None, "") else str(value)

    @classmethod
    def run(cls, dataset, engine_cls, cancel_event=None, progress=None):
        frames = dataset.get("frames") or {}
        c15_all = frames.get("15m") or []
        c1h_all = frames.get("1h") or []
        c4h_all = frames.get("4h") or []
        c1d_all = frames.get("1d") or []
        flow_data = dataset.get("flow_5m") or {}
        spot_all = flow_data.get("spot") or []
        futures_all = flow_data.get("futures") or []
        start_ms, end_ms = int(dataset["start_ms"]), int(dataset["end_ms"])
        timeline, events = [], []
        positions = {"1h": 0, "4h": 0, "1d": 0, "spot": 0, "futures": 0}
        previous_signatures = {}
        breakout_ids = set()
        total = sum(start_ms <= int(c.get("close_time_ms", 0)) <= end_ms for c in c15_all)
        processed = 0
        last_progress = 0
        for i, current15 in enumerate(c15_all):
            stamp = int(current15.get("close_time_ms", 0))
            if stamp < start_ms or stamp > end_ms:
                continue
            if cancel_event is not None and cancel_event.is_set():
                raise ReplayCancelled("Người dùng đã dừng Replay.")
            for key, source in (("1h", c1h_all), ("4h", c4h_all), ("1d", c1d_all),
                                ("spot", spot_all), ("futures", futures_all)):
                while positions[key] < len(source) and int(source[positions[key]].get("close_time_ms", 0)) <= stamp:
                    positions[key] += 1
            c15 = c15_all[max(0, i - 219):i + 1]
            c1h = c1h_all[max(0, positions["1h"] - 179):positions["1h"]]
            c4h = c4h_all[max(0, positions["4h"] - 179):positions["4h"]]
            c1d = c1d_all[max(0, positions["1d"] - 399):positions["1d"]]
            price = float(current15["close"])
            spot_cut = spot_all[:positions["spot"]]
            futures_cut = futures_all[:positions["futures"]]
            flow_snapshot, metrics = cls._flow_at(
                {"spot": spot_cut, "futures": futures_cut},
                len(spot_cut), len(futures_cut),
            )
            oi_snapshot = {"15m": "UNKNOWN", "1h": "UNKNOWN", "4h": "UNKNOWN"}
            radar = engine_cls._build_prediction_radar(
                c15, c1h, c4h, price,
                [], [], flow_snapshot, oi_snapshot, metrics,
                candles_1d=c1d,
            ) if min(len(c15), len(c1h), len(c4h)) >= 40 else {}
            ohlc_data = {
                "status": "READY",
                "source": "Binance historical USD-M Futures Klines",
                "fetched_at_local": datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat(),
                "price_sync": {"execution_price": price, "live_quote_valid": False},
                "timeframes": {
                    "15m": {"candles": c15, "count": len(c15), "status": "READY"},
                    "1h": {"candles": c1h, "count": len(c1h), "status": "READY"},
                    "4h": {"candles": c4h, "count": len(c4h), "status": "READY"},
                    "1d": {"candles": c1d, "count": len(c1d), "status": "READY"},
                },
            }
            reversal = engine_cls._detect_reversal_setups(
                price, ohlc_data, {"long_zones": [], "short_zones": []}, metrics
            ) if min(len(c15), len(c1h), len(c4h)) >= 40 else {}
            breakout = radar.get("breakout") or {}
            lifecycle = radar.get("breakout_lifecycle") or {}
            major = radar.get("major_reversal") or {}
            daily = radar.get("daily_swing_cycle") or {}
            long_side = reversal.get("LONG") or {}
            short_side = reversal.get("SHORT") or {}
            pre_alerts = reversal.get("pre_alerts") or {}
            long_pre = pre_alerts.get("LONG") or {}
            short_pre = pre_alerts.get("SHORT") or {}
            row = {
                "time_utc": datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat(),
                "close_time_ms": stamp,
                "price": round(price, 2),
                "structure_15m": engine_cls._market_structure(c15).get("state", "—") if len(c15) >= 40 else "—",
                "structure_1h": engine_cls._market_structure(c1h).get("state", "—") if len(c1h) >= 40 else "—",
                "structure_4h": engine_cls._market_structure(c4h).get("state", "—") if len(c4h) >= 40 else "—",
                "structure_1d": engine_cls._market_structure(c1d).get("state", "—") if len(c1d) >= 20 else "—",
                "daily_bias": daily.get("daily_bias") or daily.get("bias") or "—",
                "radar_status": breakout.get("status", "—"),
                "radar_direction": breakout.get("direction", "UNRESOLVED"),
                "radar_score": breakout.get("score"),
                "radar_lookback_bars": breakout.get("lookback_bars"),
                "range_high": breakout.get("range_high"),
                "range_low": breakout.get("range_low"),
                "trigger_up": breakout.get("trigger_up"),
                "trigger_down": breakout.get("trigger_down"),
                "breakout_state": lifecycle.get("state", "—"),
                "breakout_direction": lifecycle.get("direction", "—"),
                "breakout_timeframe": lifecycle.get("timeframe", "—"),
                "breakout_time_ms": lifecycle.get("breakout_time_ms"),
                "breakout_age_bars": lifecycle.get("event_age_bars"),
                "breakout_level": lifecycle.get("breakout_level"),
                "breakout_trigger": lifecycle.get("trigger"),
                "breakout_invalidation": lifecycle.get("invalidation"),
                "major_reversal_state": major.get("status", "—"),
                "long_reversal_state": cls._status(long_side),
                "short_reversal_state": cls._status(short_side),
                "long_pre_alert": long_pre.get("state", "—"),
                "short_pre_alert": short_pre.get("state", "—"),
                "long_signal": long_side.get("signal") or "—",
                "short_signal": short_side.get("signal") or "—",
                "long_early_status": cls._status(long_side.get("early")),
                "long_confirmed_status": cls._status(long_side.get("confirmed")),
                "short_early_status": cls._status(short_side.get("early")),
                "short_confirmed_status": cls._status(short_side.get("confirmed")),
                "flow_spot_15m": flow_snapshot.get("spot", {}).get("spot_cvd_15m", "UNKNOWN"),
                "flow_spot_1h": flow_snapshot.get("spot", {}).get("spot_cvd_1h", "UNKNOWN"),
                "flow_spot_4h": flow_snapshot.get("spot", {}).get("spot_cvd_4h", "UNKNOWN"),
                "flow_futures_15m": flow_snapshot.get("futures", {}).get("futures_cvd_15m", "UNKNOWN"),
                "flow_futures_1h": flow_snapshot.get("futures", {}).get("futures_cvd_1h", "UNKNOWN"),
            }
            timeline.append(row)

            radar_signature = (row["radar_status"], row["radar_direction"], row["radar_lookback_bars"])
            if radar_signature != previous_signatures.get("radar"):
                if row["radar_status"] in (
                    "PRE_BREAKOUT_WATCH", "LIVE_BREAKOUT_TOUCHED_WAIT_1H_CLOSE",
                    "PRE_BREAKOUT_HYPOTHESIS_INVALIDATED", "COMPRESSION_DIRECTION_UNRESOLVED",
                ):
                    events.append({
                        "event_type": "PRE_BREAKOUT_WATCH" if row["radar_status"] == "PRE_BREAKOUT_WATCH" else "BREAKOUT_RADAR_STATE",
                        "time_utc": row["time_utc"], "price": row["price"],
                        "direction": row["radar_direction"], "state": row["radar_status"],
                        "details": (
                            f"Lookback {row['radar_lookback_bars']}H · range "
                            f"{row['range_low']}–{row['range_high']} · score {row['radar_score']}"
                        ),
                    })
                previous_signatures["radar"] = radar_signature

            breakout_time = row["breakout_time_ms"]
            if breakout_time and start_ms <= int(breakout_time) <= end_ms:
                breakout_key = (
                    int(breakout_time), row["breakout_timeframe"],
                    row["breakout_direction"], row["breakout_level"],
                )
                if breakout_key not in breakout_ids:
                    breakout_ids.add(breakout_key)
                    events.append({
                        "event_type": "BREAKOUT_DETECTED",
                        "time_utc": datetime.fromtimestamp(int(breakout_time) / 1000, timezone.utc).isoformat(),
                        "price": row["price"], "direction": row["breakout_direction"],
                        "state": row["breakout_state"],
                        "details": (
                            f"TF {row['breakout_timeframe']} · level {row['breakout_level']} · "
                            f"trigger {row['breakout_trigger']} · score {lifecycle.get('score')}"
                        ),
                    })

            life_signature = (row["breakout_state"], row["breakout_direction"], row["breakout_time_ms"])
            if life_signature != previous_signatures.get("lifecycle"):
                if row["breakout_state"] in (
                    "FAILED_BREAKOUT", "RETEST_IN_PROGRESS", "RETEST_HOLD_CONTINUATION",
                    "SECOND_LEG", "BREAKOUT_CONTINUATION", "BREAKOUT_HOLDING",
                ):
                    events.append({
                        "event_type": "BREAKOUT_LIFECYCLE",
                        "time_utc": row["time_utc"], "price": row["price"],
                        "direction": row["breakout_direction"], "state": row["breakout_state"],
                        "details": f"TF {row['breakout_timeframe']} · level {row['breakout_level']}",
                    })
                previous_signatures["lifecycle"] = life_signature

            for side, pre in (("LONG", long_pre), ("SHORT", short_pre)):
                signature = (pre.get("state"), pre.get("level"), pre.get("score"))
                key = "pre_" + side.lower()
                if signature != previous_signatures.get(key):
                    if pre.get("state") in ("PRE_REVERSAL_ALERT", "OBSERVATION_ZONE"):
                        events.append({
                            "event_type": "REVERSAL_PRE_ALERT",
                            "time_utc": row["time_utc"], "price": row["price"],
                            "direction": side, "state": pre.get("state"),
                            "details": f"Level {pre.get('level')} · score {pre.get('score')} · {pre.get('message', '')}",
                        })
                    previous_signatures[key] = signature

            for side, side_data in (("LONG", long_side), ("SHORT", short_side)):
                early = side_data.get("early") or {}
                confirmed = side_data.get("confirmed") or {}
                setup_signature = (
                    side_data.get("status"), side_data.get("lifecycle"), side_data.get("signal"),
                    cls._status(early), cls._status(confirmed), side_data.get("level"),
                )
                setup_key = "setup_" + side.lower()
                if setup_signature != previous_signatures.get(setup_key):
                    lifecycle_state = str(side_data.get("lifecycle") or "").upper()
                    status_state = str(side_data.get("status") or "").upper()
                    meaningful = bool(side_data.get("signal")) or (
                        lifecycle_state not in ("", "WAIT", "WAIT_SETUP", "NO_SETUP")
                        or status_state not in ("", "WAIT", "WAIT_PRICE_ACTION", "WAIT_OHLC")
                    )
                    if meaningful:
                        events.append({
                            "event_type": "REVERSAL_SETUP",
                            "time_utc": row["time_utc"], "price": row["price"],
                            "direction": side,
                            "state": lifecycle_state or status_state,
                            "details": (
                                f"signal {side_data.get('signal') or '—'} · "
                                f"level {side_data.get('level') or '—'} · "
                                f"early {cls._status(early)} · confirmed {cls._status(confirmed)}"
                            ),
                        })
                    previous_signatures[setup_key] = setup_signature

            processed += 1
            if progress and (processed == total or processed % 20 == 0):
                percent = 0.50 + 0.49 * (processed / max(1, total))
                if int(percent * 100) != last_progress:
                    progress(percent, f"Replay walk-forward: {processed:,}/{total:,} nến 15M…")
                    last_progress = int(percent * 100)

        if not timeline:
            raise ValueError("Không có nến 15M đã đóng trong khoảng Replay đã chọn.")
        pre_events = [event for event in events if event["event_type"] == "PRE_BREAKOUT_WATCH"]
        breakout_events = [event for event in events if event["event_type"] == "BREAKOUT_DETECTED"]
        leads = []
        for breakout_event in breakout_events:
            prior = [
                event for event in pre_events
                if event.get("direction") == breakout_event.get("direction")
                and event.get("time_utc", "") < breakout_event.get("time_utc", "")
            ]
            if prior:
                latest_pre = prior[-1]
                before = datetime.fromisoformat(latest_pre["time_utc"])
                after = datetime.fromisoformat(breakout_event["time_utc"])
                leads.append({
                    "direction": breakout_event["direction"],
                    "breakout_time_utc": breakout_event["time_utc"],
                    "pre_alert_time_utc": latest_pre["time_utc"],
                    "lead_hours": round((after - before).total_seconds() / 3600.0, 2),
                })
        summary = {
            "replay_bars_15m": len(timeline),
            "pre_breakout_watch_events": len(pre_events),
            "breakout_events": len(breakout_events),
            "failed_breakout_state_events": sum(event["event_type"] == "BREAKOUT_LIFECYCLE" and event["state"] == "FAILED_BREAKOUT" for event in events),
            "reversal_pre_alert_events": sum(event["event_type"] == "REVERSAL_PRE_ALERT" for event in events),
            "reversal_setup_events": sum(event["event_type"] == "REVERSAL_SETUP" for event in events),
            "pre_breakout_lead_times": leads,
            "event_count": len(events),
            "first_replay_time_utc": timeline[0]["time_utc"],
            "last_replay_time_utc": timeline[-1]["time_utc"],
            "first_price": timeline[0]["price"],
            "last_price": timeline[-1]["price"],
        }
        metadata = {
            "symbol": dataset.get("symbol", "BTCUSDT"),
            "market": dataset.get("market", "BINANCE_USDM_FUTURES"),
            "selected_start_utc": datetime.fromtimestamp(start_ms / 1000, timezone.utc).isoformat(),
            "selected_end_utc": datetime.fromtimestamp(end_ms / 1000, timezone.utc).isoformat(),
            "flow_source": dataset.get("flow_source"),
            "warnings": list(dataset.get("warnings") or []),
            "data_quality": dataset.get("data_quality", "UNKNOWN"),
            "lookahead_control": "At each 15M close, only 15M/1H/4H/1D/5M candles with close_time_ms <= replay timestamp are supplied to the engines.",
            "missing_historical_inputs": [
                "CoinGlass Heatmap and Key Liquidation data are disabled and are not part of Replay inputs.",
                "Historical OI, Funding and Top Trader positioning were not loaded; these remain UNKNOWN.",
                "Replay flow uses the same signed quote-volume delta formula re-aggregated from Binance 5M Klines; it is not an anchored external CVD feed.",
                "Replay is an engine-state audit, not a verified historical order fill/backtest. No Entry is executable from this report.",
            ],
        }
        return {"metadata": metadata, "summary": summary, "events": events, "timeline": timeline}

    @staticmethod
    def save_report(result, output_dir):
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        metadata = result.get("metadata") or {}
        start = str(metadata.get("selected_start_utc", "start"))[:10].replace("-", "")
        end = str(metadata.get("selected_end_utc", "end"))[:10].replace("-", "")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        stem = f"replay_{start}_{end}_{stamp}Z"
        json_path = output_dir / (stem + ".json")
        csv_path = output_dir / (stem + ".csv")
        json_payload = {
            "metadata": metadata,
            "summary": result.get("summary") or {},
            "events": result.get("events") or [],
        }
        json_path.write_text(json.dumps(json_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        rows = result.get("timeline") or []
        if rows:
            with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()), extrasaction="ignore")
                writer.writeheader()
                writer.writerows(rows)
        else:
            csv_path.write_text("", encoding="utf-8-sig")
        return {"json_path": str(json_path), "csv_path": str(csv_path)}
