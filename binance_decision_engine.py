# -*- coding: utf-8 -*-
"""Binance 1.0 independent decision engine.

This module is the authoritative V2 decision path for live analysis and historical
Replay. It consumes only closed OHLC candles plus the flow/liquidity snapshots that
are actually available. It never fabricates missing historical market context or fills.
"""
from __future__ import annotations

import math
from typing import Any

try:
    from top_bottom_detector_shadow import ReversalWatch as _ReversalWatch
except Exception:
    _ReversalWatch = None

ENGINE_ID = "BINANCE_DECISION_ENGINE_V2"
ENGINE_VERSION = "2.0.5"
MIN_EXECUTABLE_RR = 1.50
TARGET_POLICY = "STRUCTURAL_OR_LIQUIDITY_TARGET_REQUIRED_FOR_ENTRY_R_MULTIPLE_FALLBACK_WATCH_ONLY"
TIMEFRAMES = ("15m", "1h", "4h", "1d")


def _num(value: Any, default=None):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _bars(values, as_of_ms=None):
    """Normalize closed OHLC rows and reject impossible candles before structure analysis."""
    result = []
    for item in values or []:
        if not isinstance(item, dict):
            continue
        close_time = item.get("close_time_ms")
        if close_time is not None:
            try:
                close_time = int(close_time)
                if close_time < 0:
                    continue
                if as_of_ms is not None and close_time > int(as_of_ms):
                    continue
            except (TypeError, ValueError, OverflowError):
                continue
        raw_open_time = item.get("open_time_ms")
        try:
            open_time = int(raw_open_time) if raw_open_time is not None else None
            if open_time is not None and open_time < 0:
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        candle = {
            "open": _num(item.get("open")),
            "high": _num(item.get("high")),
            "low": _num(item.get("low")),
            "close": _num(item.get("close")),
            "volume": _num(item.get("volume"), 0.0),
            "close_time_ms": close_time,
        }
        if open_time is not None:
            candle["open_time_ms"] = open_time
        o, h, low, c, volume = (
            candle["open"], candle["high"], candle["low"],
            candle["close"], candle["volume"],
        )
        # Reject impossible OHLC geometry, not merely high < low. A malformed
        # candle can otherwise create a false pivot, sweep/reclaim, or breakout.
        if (
            None in (o, h, low, c, volume)
            or low <= 0
            or h < max(o, c, low)
            or low > min(o, c)
            or volume < 0
        ):
            continue
        result.append(candle)
    result.sort(key=lambda x: (x.get("close_time_ms") is None, x.get("close_time_ms") or 0))
    return result


def _atr(candles, period=14):
    if len(candles) < 2:
        return None
    values = []
    for i, candle in enumerate(candles):
        prev_close = candles[i - 1]["close"] if i else candle["close"]
        values.append(max(
            candle["high"] - candle["low"],
            abs(candle["high"] - prev_close),
            abs(candle["low"] - prev_close),
        ))
    sample = values[-min(period, len(values)):]
    return sum(sample) / len(sample) if sample else None


def _pivots(candles, left=2, right=2):
    highs, lows = [], []
    if len(candles) < left + right + 3:
        return highs, lows
    for i in range(left, len(candles) - right):
        current = candles[i]
        window = candles[i-left:i+right+1]
        if all(current["high"] > item["high"] for j, item in enumerate(window) if j != left):
            highs.append({"index": i, "price": current["high"], "time": current.get("close_time_ms")})
        if all(current["low"] < item["low"] for j, item in enumerate(window) if j != left):
            lows.append({"index": i, "price": current["low"], "time": current.get("close_time_ms")})
    return highs, lows


def _reversal_choch_evidence(side, candles15, event_index, atr15):
    """Evaluate post-sweep CHoCH using only confirmed swings and closed 15M candles."""
    side = str(side or "").strip().upper()
    result = {
        "choch_confirmed": None,
        "choch_evaluation_state": "INSUFFICIENT_PRE_EVENT_SWING_HISTORY",
        "choch_timeframe": "15m",
        "choch_time_ms": None,
        "choch_level": None,
        "choch_reference_swing_time_ms": None,
        "choch_pre_event_structure": "UNKNOWN",
    }
    candles = list(candles15 or [])
    try:
        event_index = int(event_index)
    except (TypeError, ValueError, OverflowError):
        return result
    if side not in ("LONG", "SHORT") or event_index < 1 or event_index >= len(candles):
        return result

    # _pivots confirms a swing only after its two right-hand candles have closed.
    # Restrict this structural read to bars strictly before the sweep candle.
    pre_event = candles[:event_index]
    highs, lows = _pivots(pre_event)
    if len(highs) < 2 or len(lows) < 2:
        return result

    if side == "LONG":
        pre_event_opposite = (
            highs[-1]["price"] < highs[-2]["price"]
            and lows[-1]["price"] < lows[-2]["price"]
        )
        result["choch_pre_event_structure"] = "BEARISH_LH_LL"
        reference_swing = highs[-1]
        crossed = lambda close, level, buffer: close > level + buffer
    else:
        pre_event_opposite = (
            highs[-1]["price"] > highs[-2]["price"]
            and lows[-1]["price"] > lows[-2]["price"]
        )
        result["choch_pre_event_structure"] = "BULLISH_HH_HL"
        reference_swing = lows[-1]
        crossed = lambda close, level, buffer: close < level - buffer

    if not pre_event_opposite:
        result.update({
            "choch_confirmed": False,
            "choch_evaluation_state": "PRE_EVENT_STRUCTURE_NOT_OPPOSITE",
        })
        return result

    level = _num(reference_swing.get("price"))
    if level is None:
        return result
    current_close = _num(candles[-1].get("close"), 0.0) or 0.0
    atr_value = _num(atr15, 0.0) or 0.0
    break_buffer = max(atr_value * 0.025, abs(current_close) * 0.00005)
    result["choch_level"] = round(level, 8)
    result["choch_reference_swing_time_ms"] = reference_swing.get("time")

    # The sweep candle itself is excluded: a later closed 15M candle must break
    # the prior opposite-trend swing, so the event and structure break are ordered.
    for candle in candles[event_index + 1:]:
        close = _num(candle.get("close"))
        if close is not None and crossed(close, level, break_buffer):
            result.update({
                "choch_confirmed": True,
                "choch_evaluation_state": "CONFIRMED_CLOSED_15M_SWING_BREAK",
                "choch_time_ms": candle.get("close_time_ms"),
            })
            return result

    result.update({
        "choch_confirmed": False,
        "choch_evaluation_state": "WAITING_FOR_CLOSED_15M_SWING_BREAK",
    })
    return result


def _latest_location_failure_event(side, candles15, max_age_bars=4):
    """Find a just-closed 15M location/failure event using only already-confirmed references.

    Supported branches:
      - SWEEP_RECLAIM: current 15M candle wicks beyond a prior confirmed swing and reclaims it.
      - FAILED_BREAKOUT_RECLAIM: the prior 15M candle closes beyond a prior confirmed swing,
        then the current closed 15M candle rejects and closes back inside that reference.

    A failed-breakout event is timestamped at the reclaim/rejection candle close, never at
    the earlier breakout candle. Both branches feed the same later 1M micro-break / 15M
    acceptance shadow; neither branch creates an Entry.
    """
    side = str(side or "").strip().upper()
    candles = list(candles15 or [])
    if side not in {"LONG", "SHORT"} or len(candles) < 25:
        return None
    first_index = max(24, len(candles) - 1 - int(max_age_bars))
    for index in range(len(candles) - 1, first_index - 1, -1):
        candle = candles[index]
        price = _num(candle.get("close"))
        if price is None or price <= 0:
            continue
        atr_event = _atr(candles[:index + 1])
        threshold = max((atr_event or price * 0.0015) * 0.025, price * 0.00005)
        body = abs(candle["close"] - candle["open"])
        span = max(candle["high"] - candle["low"], 1e-9)
        # Third branch: exhaustion rejection after a fresh local extreme.
        # The extreme candle is NOT timestamped as an event until a distinct,
        # later closed candle confirms rejection. This prevents lookahead/backdating.
        if index < 26:
            continue
        extreme = candles[index - 1]
        prior_extreme_window = candles[max(0, index - 9):index - 1]
        if len(prior_extreme_window) < 6:
            continue
        extreme_atr = _atr(candles[:index]) or price * 0.0015
        extreme_threshold = max(extreme_atr * 0.025, price * 0.00005)
        extreme_span = max(float(extreme["high"]) - float(extreme["low"]), 1e-9)
        rejection_body = abs(float(candle["close"]) - float(candle["open"]))
        rejection_span = max(float(candle["high"]) - float(candle["low"]), 1e-9)
        # Do not relabel an already-valid same-candle sweep/reclaim as a
        # two-candle exhaustion event on the following bar.
        peak_is_sweep_reclaim = False
        peak_prior_highs, peak_prior_lows = _pivots(candles[:index - 1])
        if side == "SHORT" and peak_prior_highs:
            peak_reference = float(peak_prior_highs[-1]["price"])
            peak_upper_wick = float(extreme["high"]) - max(
                float(extreme["open"]), float(extreme["close"]),
            )
            peak_short_close_position = (
                float(extreme["high"]) - float(extreme["close"])
            ) / extreme_span
            peak_is_sweep_reclaim = (
                float(extreme["high"]) > peak_reference + extreme_threshold
                and float(extreme["close"]) < peak_reference
                and peak_upper_wick >= max(
                    abs(float(extreme["close"]) - float(extreme["open"])) * 0.8,
                    extreme_atr * 0.07,
                )
                and peak_short_close_position >= 0.58
            )
        elif side == "LONG" and peak_prior_lows:
            peak_reference = float(peak_prior_lows[-1]["price"])
            peak_lower_wick = min(
                float(extreme["open"]), float(extreme["close"]),
            ) - float(extreme["low"])
            peak_long_close_position = (
                float(extreme["close"]) - float(extreme["low"])
            ) / extreme_span
            peak_is_sweep_reclaim = (
                float(extreme["low"]) < peak_reference - extreme_threshold
                and float(extreme["close"]) > peak_reference
                and peak_lower_wick >= max(
                    abs(float(extreme["close"]) - float(extreme["open"])) * 0.8,
                    extreme_atr * 0.07,
                )
                and peak_long_close_position >= 0.58
            )
        if side == "SHORT":
            prior_extreme = max(float(item["high"]) for item in prior_extreme_window)
            upper_wick = float(extreme["high"]) - max(
                float(extreme["open"]), float(extreme["close"]),
            )
            extreme_close_position = (
                float(extreme["close"]) - float(extreme["low"])
            ) / extreme_span
            fresh_extreme = float(extreme["high"]) > prior_extreme + extreme_threshold
            wick_exhaustion = upper_wick >= max(
                extreme_span * 0.20, extreme_atr * 0.08,
            )
            lower_high = float(candle["high"]) < float(extreme["high"]) - extreme_threshold
            rejection_close = (
                float(candle["close"]) < float(extreme["close"]) - extreme_threshold * 0.50
            )
            directional_body = (
                float(candle["close"]) < float(candle["open"])
                and rejection_body >= max(rejection_span * 0.45, extreme_atr * 0.10)
            )
            close_at_rejection_side = (
                (float(candle["high"]) - float(candle["close"])) / rejection_span >= 0.65
            )
            if (
                not peak_is_sweep_reclaim and fresh_extreme and wick_exhaustion and extreme_close_position <= 0.80
                and lower_high and rejection_close and directional_body
                and close_at_rejection_side
            ):
                return {
                    "index": index,
                    "age_15m_bars": len(candles) - 1 - index,
                    "event_time_ms": candle.get("close_time_ms"),
                    "event_extreme": float(extreme["high"]),
                    "reference": prior_extreme,
                    "wick": upper_wick,
                    "atr_at_event": atr_event,
                    "event_type": "BEARISH_EXHAUSTION_REJECTION",
                    "extreme_candle_time_ms": extreme.get("close_time_ms"),
                }
        else:
            prior_extreme = min(float(item["low"]) for item in prior_extreme_window)
            lower_wick = min(float(extreme["open"]), float(extreme["close"])) - float(extreme["low"])
            extreme_close_position = (
                float(extreme["close"]) - float(extreme["low"])
            ) / extreme_span
            fresh_extreme = float(extreme["low"]) < prior_extreme - extreme_threshold
            wick_exhaustion = lower_wick >= max(
                extreme_span * 0.20, extreme_atr * 0.08,
            )
            higher_low = float(candle["low"]) > float(extreme["low"]) + extreme_threshold
            rejection_close = (
                float(candle["close"]) > float(extreme["close"]) + extreme_threshold * 0.50
            )
            directional_body = (
                float(candle["close"]) > float(candle["open"])
                and rejection_body >= max(rejection_span * 0.45, extreme_atr * 0.10)
            )
            close_at_rejection_side = (
                (float(candle["close"]) - float(candle["low"])) / rejection_span >= 0.65
            )
            if (
                not peak_is_sweep_reclaim and fresh_extreme and wick_exhaustion and extreme_close_position >= 0.20
                and higher_low and rejection_close and directional_body
                and close_at_rejection_side
            ):
                return {
                    "index": index,
                    "age_15m_bars": len(candles) - 1 - index,
                    "event_time_ms": candle.get("close_time_ms"),
                    "event_extreme": float(extreme["low"]),
                    "reference": prior_extreme,
                    "wick": lower_wick,
                    "atr_at_event": atr_event,
                    "event_type": "BULLISH_EXHAUSTION_REJECTION",
                    "extreme_candle_time_ms": extreme.get("close_time_ms"),
                }

        # First branch: a single closed candle sweeps and reclaims a prior confirmed pivot.
        prior = candles[:index]
        highs, lows = _pivots(prior)
        reference = (
            lows[-1]["price"] if side == "LONG" and lows else
            highs[-1]["price"] if side == "SHORT" and highs else None
        )
        if reference is not None:
            if side == "LONG":
                wick = min(candle["open"], candle["close"]) - candle["low"]
                close_position = (candle["close"] - candle["low"]) / span
            else:
                wick = candle["high"] - max(candle["open"], candle["close"])
                close_position = (candle["high"] - candle["close"]) / span
            sweep = (
                candle["low"] < reference - threshold
                if side == "LONG" else candle["high"] > reference + threshold
            )
            reclaim = (
                candle["close"] > reference
                if side == "LONG" else candle["close"] < reference
            )
            rejection = wick >= max(body * 0.8, (atr_event or price * 0.0015) * 0.07)
            if sweep and reclaim and rejection and close_position >= 0.58:
                return {
                    "index": index,
                    "age_15m_bars": len(candles) - 1 - index,
                    "event_time_ms": candle.get("close_time_ms"),
                    "event_extreme": candle["low"] if side == "LONG" else candle["high"],
                    "reference": reference,
                    "wick": wick,
                    "atr_at_event": atr_event,
                    "event_type": "BULLISH_SPRING_RECLAIM" if side == "LONG" else "BEARISH_UTAD_RECLAIM",
                }

        # Second branch: require a breakout close first, then a distinct later candle
        # to reject the same reference. The breakout candle is excluded from pivot
        # construction so the level was knowable before the attempted break.
        if index < 25:
            continue
        pre_attempt = candles[:index - 1]
        prior_highs, prior_lows = _pivots(pre_attempt)
        failed_reference = (
            prior_lows[-1]["price"] if side == "LONG" and prior_lows else
            prior_highs[-1]["price"] if side == "SHORT" and prior_highs else None
        )
        if failed_reference is None:
            continue
        breakout = candles[index - 1]
        breakout_close = _num(breakout.get("close"))
        if breakout_close is None:
            continue
        failed_close = candle["close"]
        if side == "LONG":
            attempted_break = breakout_close < failed_reference - threshold
            reclaimed_inside = failed_close > failed_reference
            failure_wick = min(candle["open"], candle["close"]) - candle["low"]
            failure_close_position = (candle["close"] - candle["low"]) / span
            still_not_a_new_sweep = candle["low"] >= failed_reference - threshold
            event_extreme = min(float(breakout["low"]), float(candle["low"]))
        else:
            attempted_break = breakout_close > failed_reference + threshold
            reclaimed_inside = failed_close < failed_reference
            failure_wick = candle["high"] - max(candle["open"], candle["close"])
            failure_close_position = (candle["high"] - candle["close"]) / span
            still_not_a_new_sweep = candle["high"] <= failed_reference + threshold
            event_extreme = max(float(breakout["high"]), float(candle["high"]))
        failure_body = abs(candle["close"] - candle["open"])
        failure_rejection = failure_wick >= max(
            failure_body * 0.8, (atr_event or price * 0.0015) * 0.07,
        )
        if (
            attempted_break and reclaimed_inside and still_not_a_new_sweep
            and failure_rejection and failure_close_position >= 0.58
        ):
            return {
                "index": index,
                "age_15m_bars": len(candles) - 1 - index,
                "event_time_ms": candle.get("close_time_ms"),
                "event_extreme": event_extreme,
                "reference": failed_reference,
                "wick": failure_wick,
                "atr_at_event": atr_event,
                "event_type": (
                    "BULLISH_FAILED_BREAKOUT_RECLAIM"
                    if side == "LONG" else "BEARISH_FAILED_BREAKOUT_RECLAIM"
                ),
                "breakout_attempt_time_ms": breakout.get("close_time_ms"),
            }
    return None


def _shadow_bar_row(candle, interval_ms):
    """Restore interval-aligned open times when historical fixtures only retain close time."""
    row = dict(candle)
    close_ms = _num(row.get("close_time_ms"))
    if close_ms is None:
        raise ValueError("closed candle has no close_time_ms")
    close_ms = int(close_ms)
    open_ms = row.get("open_time_ms")
    if open_ms is None:
        open_ms = close_ms + 1 - int(interval_ms)
    row["open_time_ms"] = int(open_ms)
    return row


def _top_bottom_recognition_shadow(candles15, candles1m, analysis_as_of_ms, minute_as_of_ms):
    """Diagnostic top/bottom recognition: closed 15M location-failure + 1M break + 15M acceptance.

    This output never creates a candidate or changes the authoritative Entry/SL/TP path.
    1M bars are bounded by minute_as_of_ms; 15M acceptance bars are bounded by
    analysis_as_of_ms. The two clocks are intentionally separate for live early warnings.
    """
    output = {
        "schema": "TOP_BOTTOM_RECOGNITION_SHADOW_1.0",
        "status": "INSUFFICIENT_DATA",
        "diagnostic_only": True,
        "affects_candidate_eligibility": False,
        "affects_candidate_priority": False,
        "affects_entry_authority": False,
        "analysis_as_of_ms": analysis_as_of_ms,
        "minute_as_of_ms": minute_as_of_ms,
        "entry_policy": "next eligible 1M open after later closed 15M acceptance; never backdate to micro-break",
        "sides": {"LONG": {}, "SHORT": {}},
    }
    if _ReversalWatch is None:
        output["status"] = "MODULE_UNAVAILABLE"
        output["reason"] = "top_bottom_detector_shadow.py is not installed; authoritative V2 path is unchanged."
        return output
    try:
        analysis_as_of = int(analysis_as_of_ms) if analysis_as_of_ms is not None else None
        minute_as_of = int(minute_as_of_ms) if minute_as_of_ms is not None else analysis_as_of
    except (TypeError, ValueError, OverflowError):
        output["status"] = "INVALID_TIMESTAMP"
        return output
    if analysis_as_of is None or minute_as_of is None:
        output["status"] = "WAIT_TIME_ALIGNMENT"
        return output

    minute_rows = []
    for item in candles1m or []:
        if not isinstance(item, dict):
            continue
        close_ms = _num(item.get("close_time_ms"))
        if close_ms is None or int(close_ms) > minute_as_of:
            continue
        try:
            minute_rows.append(_shadow_bar_row(item, 60_000))
        except (TypeError, ValueError, OverflowError):
            continue
    minute_rows.sort(key=lambda item: (int(item["close_time_ms"]), int(item["open_time_ms"])))

    overall_states = []
    for side in ("LONG", "SHORT"):
        event = _latest_location_failure_event(side, candles15, max_age_bars=4)
        if event is None:
            output["sides"][side] = {
                "state": "NO_RECENT_CLOSED_15M_FAILURE_EVENT",
                "event_time_ms": None,
                "trigger_time_ms": None,
                "confirmation_time_ms": None,
                "reason": "No closed 15M sweep/reclaim candidate in the active four-bar window.",
            }
            overall_states.append("NO_RECENT_EVENT")
            continue
        event_time = int(event["event_time_ms"])
        side_output = {
            "side": side,
            "event_type": event["event_type"],
            "event_time_ms": event_time,
            "extreme_candle_time_ms": event.get("extreme_candle_time_ms"),
            "event_age_15m_bars": event["age_15m_bars"],
            "event_reference": round(float(event["reference"]), 8),
            "event_extreme": round(float(event["event_extreme"]), 8),
            "event_wick": round(float(event["wick"]), 8),
        }
        side_minutes = [
            item for item in minute_rows
            if int(item["close_time_ms"]) > event_time
        ]
        expected_first_open = event_time + 1
        if not side_minutes:
            side_output.update({
                "state": "WAIT_1M_AFTER_EVENT",
                "trigger_time_ms": None,
                "confirmation_time_ms": None,
                "reason": "The 15M location/failure event is closed; waiting for subsequent closed 1M candles.",
            })
            output["sides"][side] = side_output
            overall_states.append("WAIT_1M_AFTER_EVENT")
            continue
        if int(side_minutes[0]["open_time_ms"]) != expected_first_open:
            side_output.update({
                "state": "DATA_GAP",
                "trigger_time_ms": None,
                "confirmation_time_ms": None,
                "expected_first_1m_open_ms": expected_first_open,
                "observed_first_1m_open_ms": int(side_minutes[0]["open_time_ms"]),
                "reason": "1M archive/API does not begin immediately after the frozen 15M event; no trigger is inferred.",
            })
            output["sides"][side] = side_output
            overall_states.append("DATA_GAP")
            continue
        if int(side_minutes[-1]["close_time_ms"]) < minute_as_of:
            side_output.update({
                "state": "MINUTE_STREAM_LAG",
                "last_1m_close_time_ms": int(side_minutes[-1]["close_time_ms"]),
                "trigger_time_ms": None,
                "confirmation_time_ms": None,
                "reason": "Latest complete 1M candle is older than minute_as_of_ms; wait rather than infer a missing candle.",
            })
            output["sides"][side] = side_output
            overall_states.append("MINUTE_STREAM_LAG")
            continue
        event_atr = _num(event.get("atr_at_event"), 0.0) or 0.0
        one_minute_atr = _atr(side_minutes, 14) or (float(event["event_extreme"]) * 0.0005)
        break_buffer = max(one_minute_atr * 0.02, float(event["event_extreme"]) * 0.00001)
        acceptance_buffer = max(event_atr * 0.025, float(event["event_extreme"]) * 0.00005)
        watch = _ReversalWatch(
            episode_id=f"{side}:{event_time}",
            side=side,
            event_time_ms=event_time,
            event_extreme=float(event["event_extreme"]),
            break_buffer=break_buffer,
            acceptance_buffer=acceptance_buffer,
            last_15m_close_ms=event_time,
        )
        side_15m = []
        for item in candles15 or []:
            close_ms = _num(item.get("close_time_ms"))
            if close_ms is None or int(close_ms) <= event_time or int(close_ms) > analysis_as_of:
                continue
            try:
                side_15m.append(_shadow_bar_row(item, 15 * 60_000))
            except (TypeError, ValueError, OverflowError):
                continue
        timeline = []
        timeline.extend((int(item["close_time_ms"]), 0, "1m", item) for item in side_minutes)
        timeline.extend((int(item["close_time_ms"]), 1, "15m", item) for item in side_15m)
        timeline.sort(key=lambda item: (item[0], item[1]))
        try:
            for close_ms, _priority, timeframe, bar in timeline:
                if timeframe == "1m":
                    watch.process_1m(bar, minute_as_of + 1)
                else:
                    watch.process_15m(bar, analysis_as_of + 1)
                if watch.state in {"DATA_GAP", "INVALIDATED", "EXPIRED", "DEFENSIVE_REVIEW"}:
                    # Continue no further once the event is terminal.
                    break
            state = watch.state
            snapshot = watch.snapshot()
            side_output.update({
                "state": state,
                "micro_edge": snapshot.get("micro_edge"),
                "trigger_time_ms": snapshot.get("trigger_time_ms"),
                "trigger_close": snapshot.get("trigger_close"),
                "confirmation_time_ms": snapshot.get("confirmation_time_ms"),
                "confirmation_close": snapshot.get("confirmation_close"),
                "entry_not_before_ms": snapshot.get("entry_not_before_ms"),
                "one_minute_reclaimed": snapshot.get("one_minute_reclaimed"),
                "non_accepting_15m_closes": snapshot.get("non_accepting_15m_closes"),
                "reason": snapshot.get("reason"),
                "diagnostic_only": True,
            })
        except (TypeError, ValueError, OverflowError) as exc:
            side_output.update({
                "state": "DATA_INVALID",
                "trigger_time_ms": None,
                "confirmation_time_ms": None,
                "reason": f"{type(exc).__name__}: {exc}",
            })
        output["sides"][side] = side_output
        overall_states.append(str(side_output.get("state") or "UNKNOWN"))

    if any(state == "CONFIRMED" for state in overall_states):
        output["status"] = "CONFIRMED"
    elif any(state == "EARLY_MICRO_BREAK" for state in overall_states):
        output["status"] = "EARLY_MICRO_BREAK"
    elif any(state in {"PENDING_15M_ACCEPTANCE", "RECLAIMED_UNCONFIRMED", "WAIT_1M_AFTER_EVENT"} for state in overall_states):
        output["status"] = "PENDING"
    elif any(state in {"DATA_GAP", "DATA_INVALID", "MINUTE_STREAM_LAG", "MODULE_UNAVAILABLE"} for state in overall_states):
        output["status"] = "DATA_LIMITED"
    elif all(state == "NO_RECENT_EVENT" for state in overall_states):
        output["status"] = "NO_RECENT_EVENT"
    else:
        output["status"] = "WATCHING"
    return output


def _structure(candles):
    if len(candles) < 20:
        return {
            "state": "INSUFFICIENT", "swing_highs": [], "swing_lows": [],
            "atr": _atr(candles), "last_close": candles[-1]["close"] if candles else None,
        }
    highs, lows = _pivots(candles)
    state = "MIXED"
    if len(highs) >= 2 and len(lows) >= 2:
        if (highs[-1]["price"] > highs[-2]["price"]
                and lows[-1]["price"] > lows[-2]["price"]):
            state = "BULLISH_HH_HL"
        elif (highs[-1]["price"] < highs[-2]["price"]
                and lows[-1]["price"] < lows[-2]["price"]):
            state = "BEARISH_LH_LL"
    if highs and candles[-1]["close"] > highs[-1]["price"]:
        state = "BULLISH_CHOCH"
    elif lows and candles[-1]["close"] < lows[-1]["price"]:
        state = "BEARISH_CHOCH"
    return {
        "state": state,
        "swing_highs": highs[-6:],
        "swing_lows": lows[-6:],
        "atr": _atr(candles),
        "last_close": candles[-1]["close"] if candles else None,
        "last_swing_high": highs[-1]["price"] if highs else None,
        "last_swing_low": lows[-1]["price"] if lows else None,
    }


def _direction(value):
    if isinstance(value, dict):
        value = value.get("direction") or value.get("state")
    text = str(value or "").strip().upper()
    return text if text in ("BULLISH", "BEARISH") else None


def _flow_map(flow_snapshot, metrics):
    result = {}
    for group in ("spot", "futures"):
        rows = (flow_snapshot or {}).get(group) or {}
        for key, value in rows.items():
            direction = _direction(value)
            if direction:
                result[str(key)] = direction
    for metric in metrics or []:
        if not isinstance(metric, dict):
            continue
        if str(metric.get("freshness") or "FRESH").upper() in ("STALE", "OLD", "MISSING"):
            continue
        direction = _direction(metric.get("direction"))
        if direction:
            result[str(metric.get("id") or "")] = direction
    return result


def _market_context(metrics):
    """Read positioning/OI/Funding as risk context only; absent history stays UNKNOWN."""
    rows = {
        str(item.get("id") or ""): item
        for item in (metrics or [])
        if isinstance(item, dict)
    }

    def value(metric_id):
        item = rows.get(metric_id) or {}
        freshness = str(item.get("freshness") or "FRESH").upper()
        status = str(item.get("status") or "").upper()
        if freshness in ("STALE", "OLD", "MISSING") or status in ("MISSING", "STALE", "ERROR"):
            return None
        return _num(item.get("value"))

    def direction(metric_id):
        item = rows.get(metric_id) or {}
        freshness = str(item.get("freshness") or "FRESH").upper()
        if freshness in ("STALE", "OLD", "MISSING"):
            return None
        return str(item.get("direction") or "").upper() or None

    positions = value("top_trader_1h")
    accounts = value("top_trader_accounts_1h")
    funding = value("funding_4h")
    oi = {
        "15m": value("open_interest_delta_15m"),
        "1h": value("open_interest_delta_1h"),
        "4h": value("open_interest_delta_4h"),
    }
    def ratio_direction(ratio):
        # Binance Top Trader longShortRatio > 1 means net long positioning;
        # < 1 means net short positioning. This is positioning tilt, not trade flow.
        if ratio is None:
            return None
        if ratio > 1.0:
            return "BULLISH"
        if ratio < 1.0:
            return "BEARISH"
        return None

    trader_position_direction = (
        direction("top_trader_1h") or ratio_direction(positions)
    )
    trader_accounts_direction = (
        direction("top_trader_accounts_1h") or ratio_direction(accounts)
    )
    funding_direction = direction("funding_4h")
    crowding = "UNKNOWN"
    if positions is not None and accounts is not None and funding is not None:
        crowd_long = (positions >= 1.5 or accounts >= 1.5) and funding > 0
        crowd_short = (positions <= (1.0 / 1.5) or accounts <= (1.0 / 1.5)) and funding < 0
        if crowd_long and crowd_short:
            crowding = "POSITIONING_DIVERGENCE"
        elif crowd_long:
            crowding = "LONG_CROWDING_RISK"
        elif crowd_short:
            crowding = "SHORT_CROWDING_RISK"
        else:
            crowding = "NO_EXTREME_CROWDING_DETECTED"
    return {
        "open_interest_delta": oi,
        "funding": {"value": funding, "direction": funding_direction},
        "top_trader": {
            "positions_ratio": positions,
            "accounts_ratio": accounts,
            "positions_direction": trader_position_direction,
            "accounts_direction": trader_accounts_direction,
            "agreement": (
                trader_position_direction == trader_accounts_direction
                if trader_position_direction and trader_accounts_direction else None
            ),
        },
        "crowding_risk": crowding,
        "role": "RISK_CONTEXT_ONLY_NOT_STANDALONE_DIRECTION_OR_ENTRY_VETO",
    }


def _flow_score(flow, side):
    target = "BULLISH" if side == "LONG" else "BEARISH"
    spot_keys = ("spot_cvd_15m", "spot_cvd_1h", "spot_cvd_4h", "spot_taker_delta_15m")
    futures_keys = ("futures_cvd_15m", "futures_cvd_1h", "futures_taker_delta_15m")
    spot = [flow.get(key) for key in spot_keys if flow.get(key)]
    futures = [flow.get(key) for key in futures_keys if flow.get(key)]
    spot_match = sum(value == target for value in spot)
    futures_match = sum(value == target for value in futures)
    spot_opposed = sum(value != target for value in spot)
    futures_opposed = sum(value != target for value in futures)
    spot_confirmed = bool(
        spot_match >= 2 and (
            flow.get("spot_cvd_1h") == target or flow.get("spot_cvd_4h") == target
        )
    )
    futures_confirmed = bool(
        futures_match >= 2 and flow.get("futures_cvd_1h") == target
    )
    supportive = bool(
        (spot_match >= 1 or futures_match >= 1)
        and not (spot_opposed >= 2 and futures_opposed >= 2)
    )
    return {
        "spot_matches": spot_match, "futures_matches": futures_match,
        "spot_opposed": spot_opposed, "futures_opposed": futures_opposed,
        "spot_confirmed": spot_confirmed, "futures_confirmed": futures_confirmed,
        "confirmed": spot_confirmed and futures_confirmed,
        "supportive": supportive,
        "points": min(20, spot_match * 3 + futures_match * 3),
        "state": (
            "FULL_ALIGNMENT" if spot_confirmed and futures_confirmed else
            "PARTIAL_SUPPORT" if supportive else
            "CONFLICT" if (spot_opposed or futures_opposed) else "UNKNOWN"
        ),
    }


def _entry_location_shadow_profile(side, structures, price):
    """Describe room to the nearest opposing confirmed 4H swing; never gates Entry."""
    side = str(side or "").strip().upper()
    price = _num(price)
    data = (structures or {}).get("4h") or {}
    atr4h = _num(data.get("atr"))
    if side not in {"LONG", "SHORT"} or price is None or price <= 0 or atr4h is None or atr4h <= 0:
        return {
            "schema": "ENTRY_LOCATION_SHADOW_PROFILE_1.0",
            "status": "INSUFFICIENT_4H_CONTEXT",
            "side": side,
            "diagnostic_only": True,
            "affects_candidate_eligibility": False,
            "affects_candidate_priority": False,
            "affects_entry_authority": False,
        }
    key = "swing_highs" if side == "LONG" else "swing_lows"
    relation = (lambda value: value > price) if side == "LONG" else (lambda value: value < price)
    pivots = []
    for item in data.get(key, []) or []:
        value = _num((item or {}).get("price"))
        if value is not None and relation(value):
            pivots.append({"price": value, "time_ms": (item or {}).get("time")})
    nearest = min(pivots, key=lambda item: abs(item["price"] - price)) if pivots else None
    distance_atr = abs(nearest["price"] - price) / atr4h if nearest else None
    if distance_atr is None:
        state = "NO_CONFIRMED_OPPOSING_4H_SWING_IN_VIEW"
    elif distance_atr <= 0.75:
        state = "AT_OPPOSING_4H_SWING_EXTREME"
    elif distance_atr <= 1.50:
        state = "NEAR_OPPOSING_4H_SWING_EXTREME"
    else:
        state = "ROOM_TO_OPPOSING_4H_SWING"
    return {
        "schema": "ENTRY_LOCATION_SHADOW_PROFILE_1.0",
        "status": "READY",
        "side": side,
        "price": round(price, 8),
        "atr_4h": round(atr4h, 8),
        "opposing_swing_type": "HIGH" if side == "LONG" else "LOW",
        "opposing_swing_price": round(nearest["price"], 8) if nearest else None,
        "opposing_swing_time_ms": nearest["time_ms"] if nearest else None,
        "distance_to_opposing_swing_atr": round(distance_atr, 4) if distance_atr is not None else None,
        "state": state,
        "diagnostic_only": True,
        "affects_candidate_eligibility": False,
        "affects_candidate_priority": False,
        "affects_entry_authority": False,
        "policy": "Closed 4H confirmed pivots available as-of this snapshot only; no future pivot or outcome data is used. Research label only.",
    }


def _entry_context_shadow_profile(side, source, structures, flow, daily_bias):
    """Capture side-relative Entry context for research; never changes V2 authority."""
    side = str(side or "").strip().upper()
    if side not in {"LONG", "SHORT"}:
        side = "UNKNOWN"
    target = "BULLISH" if side == "LONG" else "BEARISH"
    opposite = "BEARISH" if side == "LONG" else "BULLISH"
    structures = structures if isinstance(structures, dict) else {}
    flow = flow if isinstance(flow, dict) else {}

    spot_keys = ("spot_cvd_15m", "spot_cvd_1h", "spot_cvd_4h", "spot_taker_delta_15m")
    futures_keys = ("futures_cvd_15m", "futures_cvd_1h", "futures_taker_delta_15m")
    flow_values = [
        flow.get(key)
        for key in spot_keys + futures_keys
        if flow.get(key) in {"BULLISH", "BEARISH"}
    ]
    flow_known_count = len(flow_values)
    flow_support_count = sum(1 for value in flow_values if value == target)
    flow_opposed_count = sum(1 for value in flow_values if value == opposite)
    flow_result = _flow_score(flow, side) if side in {"LONG", "SHORT"} else {
        "state": "UNKNOWN", "supportive": False, "confirmed": False,
        "spot_matches": 0, "futures_matches": 0,
        "spot_opposed": 0, "futures_opposed": 0,
    }

    def structure_alignment(timeframe):
        item = structures.get(timeframe) or {}
        state = str(item.get("state") or "UNKNOWN").strip().upper()
        if state.startswith(target):
            return "ALIGNED"
        if state.startswith(opposite):
            return "OPPOSED"
        return "MIXED_OR_UNKNOWN"

    alignments = {
        timeframe: structure_alignment(timeframe)
        for timeframe in ("15m", "1h", "4h")
    }
    known_structure_count = sum(
        1 for value in alignments.values() if value != "MIXED_OR_UNKNOWN"
    )
    aligned_structure_count = sum(
        1 for value in alignments.values() if value == "ALIGNED"
    )
    opposed_structure_count = sum(
        1 for value in alignments.values() if value == "OPPOSED"
    )
    one_hour_alignment = alignments["1h"]

    if flow_known_count == 0 and one_hour_alignment == "MIXED_OR_UNKNOWN":
        profile_state = "INSUFFICIENT_CONTEXT"
    elif flow_result.get("supportive") and one_hour_alignment == "ALIGNED":
        profile_state = "FLOW_AND_1H_SUPPORT"
    elif flow_result.get("supportive"):
        profile_state = "FLOW_ONLY_SUPPORT"
    elif one_hour_alignment == "ALIGNED":
        profile_state = "STRUCTURE_1H_ONLY_SUPPORT"
    else:
        profile_state = "NEITHER_SUPPORT"

    return {
        "schema": "ENTRY_CONTEXT_SHADOW_PROFILE_1.0",
        "status": "READY" if flow_known_count or known_structure_count else "INSUFFICIENT_CONTEXT",
        "source_code": str(source or "UNKNOWN").strip().upper(),
        "side": side,
        "profile_state": profile_state,
        "flow_state": str(flow_result.get("state") or "UNKNOWN"),
        "flow_supportive": bool(flow_result.get("supportive")),
        "flow_confirmed": bool(flow_result.get("confirmed")),
        "flow_known_count": flow_known_count,
        "flow_support_count": flow_support_count,
        "flow_opposed_count": flow_opposed_count,
        "flow_spot_support_count": int(flow_result.get("spot_matches") or 0),
        "flow_futures_support_count": int(flow_result.get("futures_matches") or 0),
        "flow_spot_opposed_count": int(flow_result.get("spot_opposed") or 0),
        "flow_futures_opposed_count": int(flow_result.get("futures_opposed") or 0),
        "structure_side_alignment": alignments,
        "structure_known_count": known_structure_count,
        "structure_aligned_count": aligned_structure_count,
        "structure_opposed_count": opposed_structure_count,
        "daily_bias": str(daily_bias or "MIXED_OR_UNAVAILABLE").strip().upper(),
        "research_policy": (
            "Descriptive as-of candidate context only. This profile does not change candidate "
            "eligibility, priority score, selected side, Entry, Stop, TP, or live execution authority."
        ),
        "diagnostic_only": True,
        "affects_candidate_eligibility": False,
        "affects_candidate_priority": False,
        "affects_entry_authority": False,
    }


def _zone_prices(liquidation, side, entry):
    key = "short_zones" if side == "LONG" else "long_zones"
    values = []
    for zone in (liquidation or {}).get(key, []) or []:
        if not isinstance(zone, dict):
            continue
        candidates = [
            zone.get("nearest_edge_price"), zone.get("min_price"),
            zone.get("max_price"), zone.get("price"),
        ]
        for raw in candidates:
            value = _num(raw)
            if value is not None and value > 0:
                if side == "LONG" and value > entry:
                    values.append(value)
                elif side == "SHORT" and value < entry:
                    values.append(value)
    return sorted(set(values), reverse=(side == "SHORT"))


def _target_for(side, entry, stop, structures, liquidation):
    risk = (entry - stop) if side == "LONG" else (stop - entry)
    if risk <= 0:
        return None, None
    structural = []
    for tf in ("1h", "4h", "1d"):
        data = structures.get(tf) or {}
        key = "swing_highs" if side == "LONG" else "swing_lows"
        for item in data.get(key, []) or []:
            value = _num(item.get("price"))
            if value is not None and ((side == "LONG" and value > entry) or
                                      (side == "SHORT" and value < entry)):
                structural.append(value)
    pools = _zone_prices(liquidation, side, entry)
    candidates = sorted(set(structural + pools), reverse=(side == "SHORT"))
    min_target = entry + risk * MIN_EXECUTABLE_RR if side == "LONG" else entry - risk * MIN_EXECUTABLE_RR
    eligible = [
        value for value in candidates
        if (value >= min_target if side == "LONG" else value <= min_target)
    ]
    if eligible:
        return eligible[0], "STRUCTURE_OR_LIQUIDITY"
    # Keep a 2R reference for planning context only. _make_plan marks it
    # WATCH_ONLY, and the Entry resolver rejects it until a real swing or
    # verified liquidation target supports the required minimum R:R.
    fallback = entry + risk * 2.0 if side == "LONG" else entry - risk * 2.0
    return fallback, "RISK_MULTIPLE_FALLBACK"


def _make_plan(side, source, status, entry, stop, structures, liquidation,
               atr_value, score, timeframe, event_level=None, reason=""):
    entry, stop = _num(entry), _num(stop)
    if entry is None or stop is None or entry <= 0 or stop <= 0:
        return None
    risk = entry - stop if side == "LONG" else stop - entry
    if risk <= max(entry * 0.00015, 1e-8):
        return None
    atr_value = _num(atr_value, entry * 0.002)
    buffer = max(atr_value * 0.15, entry * 0.00025)
    zone_half = max(atr_value * 0.12, entry * 0.0003)
    target, target_source = _target_for(side, entry, stop, structures, liquidation)
    if target is None:
        return None
    target_quality_pass = target_source == "STRUCTURE_OR_LIQUIDITY"
    plan_status = status if target_quality_pass else "WAIT_TARGET_CONFIRMATION"
    # Validate RR at the adverse edge of the proposed Entry zone, not only at its midpoint.
    adverse_entry = entry + zone_half if side == "LONG" else entry - zone_half
    effective_risk = adverse_entry - stop if side == "LONG" else stop - adverse_entry
    effective_reward = target - adverse_entry if side == "LONG" else adverse_entry - target
    rr = effective_reward / effective_risk if effective_risk > 0 else 0.0
    if effective_risk <= 0 or effective_reward <= 0:
        return None
    if target_quality_pass and rr < MIN_EXECUTABLE_RR:
        return None
    # TP2 must always be farther from Entry than TP1. A distant structural TP1
    # must not leave the fixed 3R TP2 behind it.
    if side == "LONG":
        take_profit_2 = max(entry + risk * 3.0, target + risk)
    else:
        take_profit_2 = min(entry - risk * 3.0, target - risk)
    return {
        "status": plan_status,
        "structural_status": plan_status,
        "target_quality_state": (
            "VERIFIED_MARKET_TARGET" if target_quality_pass
            else "R_MULTIPLE_GUIDANCE_ONLY"
        ),
        "structural_ready": bool(target_quality_pass),
        "entry_authority": "V2_ENTRY_CANDIDATE" if target_quality_pass else "WATCH_ONLY",
        "side": side,
        "direction": "BULLISH" if side == "LONG" else "BEARISH",
        "source_code": source,
        "timeframe": timeframe,
        "entry": round(entry, 2),
        "entry_min": round(entry - zone_half, 2),
        "entry_max": round(entry + zone_half, 2),
        "stop_loss": round(stop, 2),
        "take_profit_1": round(target, 2),
        "take_profit_2": round(take_profit_2, 2),
        "risk_reward_1": round(rr, 3),
        "risk_pct": round(risk / entry * 100.0, 3),
        "target_source": target_source,
        "event_level": round(event_level, 2) if _num(event_level) is not None else None,
        "score": int(max(0, min(100, score))),
        "reason": reason,
        "min_rr": MIN_EXECUTABLE_RR,
        "stop_buffer": round(buffer, 2),
    }


def _reversal_lane(side, candles15, structures, flow, liquidation, price,
                   live_quote_valid, daily_bias):
    result = {
        "state": "WAIT_SWEEP", "signal": None, "score": 0, "evidence": [],
        "early": {"status": "WAIT_SWEEP", "structural_status": "WAIT_SWEEP"},
        "confirmed": {"status": "WAIT_CONFIRMATION", "structural_status": "WAIT_CONFIRMATION"},
        "daily_context": "DAILY_CONTEXT_UNKNOWN",
        "event_type": "NONE_DETECTED_IN_LOOKBACK",
        "sweep_detected": False,
        "reclaim_confirmed": False,
        "directional_rejection_confirmed": False,
        "event_candle_closed": None,
        "event_time_ms": None,
        "event_age_15m_bars": None,
        "event_reference": None,
        "sweep_extreme": None,
        "choch_confirmed": None,
        "choch_evaluation_state": "NOT_EVALUATED_BY_REVERSAL_LANE",
        "choch_timeframe": "15m",
        "choch_time_ms": None,
        "choch_level": None,
        "choch_reference_swing_time_ms": None,
        "choch_pre_event_structure": "UNKNOWN",
        "sweep_detection_scope": "LAST_14_CLOSED_15M_CANDLES",
    }
    if len(candles15) < 25:
        result["state"] = "INSUFFICIENT_OHLC"
        return result
    target = "BULLISH" if side == "LONG" else "BEARISH"
    data15 = structures.get("15m") or {}
    atr15 = _num(data15.get("atr"), price * 0.002)
    event = None
    search_start = max(24, len(candles15) - 14)
    for index in range(len(candles15) - 2, search_start - 1, -1):
        prior = candles15[:index]
        highs, lows = _pivots(prior)
        reference = (lows[-1]["price"] if side == "LONG" and lows else
                     highs[-1]["price"] if side == "SHORT" and highs else None)
        if reference is None:
            continue
        candle = candles15[index]
        body = abs(candle["close"] - candle["open"])
        if side == "LONG":
            wick = min(candle["open"], candle["close"]) - candle["low"]
            sweep = candle["low"] < reference - max(atr15 * 0.025, price * 0.00005)
            reclaim = candle["close"] > reference and wick >= max(body * 0.8, atr15 * 0.07)
            close_position = (candle["close"] - candle["low"]) / max(candle["high"] - candle["low"], 1e-9)
            directional_rejection = close_position >= 0.58
        else:
            wick = candle["high"] - max(candle["open"], candle["close"])
            sweep = candle["high"] > reference + max(atr15 * 0.025, price * 0.00005)
            reclaim = candle["close"] < reference and wick >= max(body * 0.8, atr15 * 0.07)
            close_position = (candle["high"] - candle["close"]) / max(candle["high"] - candle["low"], 1e-9)
            directional_rejection = close_position >= 0.58
        if sweep and reclaim and directional_rejection:
            event = {"index": index, "candle": candle, "reference": reference, "wick": wick}
            break
    if event is None:
        return result

    event_age = len(candles15) - 1 - int(event["index"])
    event_candle = event["candle"]
    event_time_ms = event_candle.get("close_time_ms")
    sweep_extreme = event_candle["low"] if side == "LONG" else event_candle["high"]
    result.update({
        "event_type": "BULLISH_SPRING_RECLAIM" if side == "LONG" else "BEARISH_UTAD_RECLAIM",
        "sweep_detected": True,
        "reclaim_confirmed": True,
        "directional_rejection_confirmed": True,
        "event_candle_closed": True,
        "event_time_ms": event_time_ms,
        "event_age_15m_bars": event_age,
        "event_reference": round(event["reference"], 2),
        "sweep_extreme": round(sweep_extreme, 2),
        "choch_confirmed": None,
        "choch_evaluation_state": "NOT_EVALUATED_BY_REVERSAL_LANE",
    })
    result.update(_reversal_choch_evidence(side, candles15, event["index"], atr15))
    if event_age > 4:
        result.update({
            "state": "STALE_REVERSAL_EVENT",
            "signal": "STALE_SWEEP_RECLAIM",
            "level": round(event["reference"], 2),
            "evidence": ["Sweep/reclaim pattern is older than the 4-bar early-entry window; do not revive the stale setup."],
        })
        return result

    later = candles15[event["index"] + 1:]
    if side == "LONG":
        trigger = event_candle["high"]
        invalidation = event_candle["low"]
        follow_through = any(item["close"] > trigger for item in later)
        hard_invalidated = any(item["close"] < invalidation - atr15 * 0.12 for item in later)
    else:
        trigger = event_candle["low"]
        invalidation = event_candle["high"]
        follow_through = any(item["close"] < trigger for item in later)
        hard_invalidated = any(item["close"] > invalidation + atr15 * 0.12 for item in later)
    flow_result = _flow_score(flow, side)
    structure1h = (structures.get("1h") or {}).get("state", "INSUFFICIENT")
    structure4h = (structures.get("4h") or {}).get("state", "INSUFFICIENT")
    structure_aligned = (
        structure1h.startswith(target) or
        (target == "BULLISH" and structure1h == "BULLISH_CHOCH") or
        (target == "BEARISH" and structure1h == "BEARISH_CHOCH")
    )
    structure4h_opposed = (
        (side == "LONG" and structure4h.startswith("BEARISH")) or
        (side == "SHORT" and structure4h.startswith("BULLISH"))
    )
    current_close = candles15[-1]["close"]
    not_chasing = abs(price - current_close) <= max(atr15 * 0.75, price * 0.002)
    triggered = follow_through and current_close > trigger if side == "LONG" else follow_through and current_close < trigger
    score = 42 + (18 if flow_result["supportive"] else 0) + (15 if structure_aligned else 0)
    score += 10 if flow_result["confirmed"] else 0
    score += 8 if not structure4h_opposed else 0
    score = min(100, score)
    signal = (
        "BULLISH_SPRING_RECLAIM_FOLLOWTHROUGH"
        if side == "LONG" else "BEARISH_UTAD_RECLAIM_FOLLOWTHROUGH"
    )
    evidence = [
        f"{'Spring' if side == 'LONG' else 'UTAD'}-like sweep/reclaim at {event['reference']:.2f}",
        f"Closed 15M rejection wick {event['wick']:.2f}",
        "Follow-through above sweep candle" if side == "LONG" and triggered else
        "Follow-through below sweep candle" if side == "SHORT" and triggered else
        "Waiting for a closed 15M follow-through candle",
        f"Flow {flow_result['state']}",
        f"1H structure {structure1h}; 4H structure {structure4h}",
    ]
    if result.get("choch_confirmed") is True:
        evidence.append(
            f"Closed 15M {result.get('choch_pre_event_structure')} CHoCH above/below "
            f"{result.get('choch_level')} at {result.get('choch_time_ms')}"
        )
    else:
        evidence.append(
            f"15M CHoCH: {result.get('choch_evaluation_state')}"
        )
    # CHoCH is recorded as independent evidence only; Entry gates are unchanged.
    daily_counter = (
        (side == "LONG" and daily_bias == "BEARISH") or
        (side == "SHORT" and daily_bias == "BULLISH")
    )
    result.update({
        "state": ("INVALIDATED" if hard_invalidated else
                  "CONFIRMED_REVERSAL" if triggered and structure_aligned and flow_result["confirmed"] and not structure4h_opposed else
                  "EARLY_TRIGGERED" if triggered and flow_result["supportive"] else
                  "SWEEP_RECLAIM_WATCH"),
        "signal": signal,
        "score": score,
        "level": round(event["reference"], 2),
        "trigger": round(trigger, 2),
        "invalidation": round(invalidation, 2),
        "event_time_ms": event_candle.get("close_time_ms"),
        "flow": flow_result,
        "evidence": evidence,
        "daily_context": "COUNTER_DAILY_TREND_PRIORITY_REDUCED" if daily_counter else
                         "WITH_DAILY_TREND" if daily_bias == target else
                         "DAILY_CONTEXT_UNAVAILABLE_OR_MIXED",
        "entry_not_chased": not_chasing,
    })
    if hard_invalidated:
        result["early"] = {"status": "EARLY_ENTRY_INVALIDATED", "structural_status": "EARLY_ENTRY_INVALIDATED"}
        result["confirmed"] = {"status": "CONFIRMED_ENTRY_INVALIDATED", "structural_status": "CONFIRMED_ENTRY_INVALIDATED"}
        return result
    if triggered and flow_result["supportive"] and not_chasing:
        stop = invalidation - atr15 * 0.18 if side == "LONG" else invalidation + atr15 * 0.18
        early_plan = _make_plan(
            side, "REVERSAL_EARLY", "EARLY_ENTRY_READY", price, stop,
            structures, liquidation, atr15, score, "15m", event["reference"],
            "Sweep/reclaim + closed 15M follow-through. Daily is context only; verify live price before entry.",
        )
        if early_plan:
            early_plan["daily_context"] = result["daily_context"]
            early_plan["flow_state"] = flow_result["state"]
            early_plan["executable"] = bool(live_quote_valid and early_plan.get("structural_ready"))
            early_plan["structural_ready"] = bool(early_plan.get("structural_ready"))
            event_time_ms = _num(event["candle"].get("close_time_ms"))
            if event_time_ms is not None:
                early_plan["setup_event_time_ms"] = int(event_time_ms)
            early_plan["execution_status"] = (
                "WAIT_MARKET_VALIDATED_TARGET" if not early_plan.get("structural_ready") else
                "LIVE_REVALIDATION_REQUIRED" if live_quote_valid else
                "STRUCTURAL_READY_REPLAY_ONLY_NO_FILL"
            )
            result["early"] = early_plan
        else:
            result["early"] = {
                "status": "WAIT_RR_QUALITY", "structural_status": "WAIT_RR_QUALITY",
                "reason": "Structural reversal detected, but no target supports the minimum 1.50R.",
            }
    if (triggered and flow_result["confirmed"] and structure_aligned
            and not structure4h_opposed and not_chasing):
        stop = invalidation - atr15 * 0.18 if side == "LONG" else invalidation + atr15 * 0.18
        confirmed_plan = _make_plan(
            side, "REVERSAL_CONFIRMED", "CONFIRMED_ENTRY_READY", price, stop,
            structures, liquidation, atr15, min(100, score + 8), "1h", event["reference"],
            "Sweep/reclaim + 15M follow-through + 1H structure + Spot/Futures flow; 4H is non-opposing.",
        )
        if confirmed_plan:
            confirmed_plan["daily_context"] = result["daily_context"]
            confirmed_plan["flow_state"] = flow_result["state"]
            confirmed_plan["executable"] = bool(live_quote_valid and confirmed_plan.get("structural_ready"))
            confirmed_plan["structural_ready"] = bool(confirmed_plan.get("structural_ready"))
            event_time_ms = _num(event["candle"].get("close_time_ms"))
            if event_time_ms is not None:
                confirmed_plan["setup_event_time_ms"] = int(event_time_ms)
            confirmed_plan["execution_status"] = (
                "WAIT_MARKET_VALIDATED_TARGET" if not confirmed_plan.get("structural_ready") else
                "LIVE_REVALIDATION_REQUIRED" if live_quote_valid else
                "STRUCTURAL_READY_REPLAY_ONLY_NO_FILL"
            )
            result["confirmed"] = confirmed_plan
    return result


def _breakout_analysis(candles15, candles1h, structures, flow, liquidation, price, live_quote_valid):
    result = {
        "state": "NO_COMPRESSION", "direction": "UNRESOLVED",
        "watch": None, "early": None, "retest": None, "no_retest": None,
        "range_high": None, "range_low": None, "timeframe": None,
        "evidence": [],
    }
    if len(candles15) < 25 or len(candles1h) < 26:
        result["state"] = "INSUFFICIENT_OHLC"
        return result
    atr1h = _num((structures.get("1h") or {}).get("atr"), price * 0.004)
    selected = None
    for lookback in (24, 48, 72):
        if len(candles1h) < lookback + 1:
            continue
        window = candles1h[-lookback-1:-1]
        high = max(item["high"] for item in window)
        low = min(item["low"] for item in window)
        width = high - low
        width_pct = width / price * 100.0
        compression_ratio = width / max(atr1h, 1e-9)
        if width_pct <= 4.5 and compression_ratio <= 7.5:
            selected = (lookback, high, low, window)
            break
    if selected is None:
        return result
    lookback, high, low, window = selected
    width = high - low
    if width <= 0:
        return result
    tolerance = max(atr1h * 0.30, width * 0.06)
    top_touches = sum(1 for item in window[-12:] if high - item["high"] <= tolerance)
    bottom_touches = sum(1 for item in window[-12:] if item["low"] - low <= tolerance)
    last_price_position = (price - low) / width
    flow_bull = _flow_score(flow, "LONG")
    flow_bear = _flow_score(flow, "SHORT")
    direction = None
    if last_price_position >= 0.68 and flow_bull["supportive"] and top_touches >= 2:
        direction = "BULLISH"
    elif last_price_position <= 0.32 and flow_bear["supportive"] and bottom_touches >= 2:
        direction = "BEARISH"
    latest = candles15[-1]
    atr15 = _num((structures.get("15m") or {}).get("atr"), price * 0.0015)
    buffer = max(atr15 * 0.06, price * 0.00015)
    break_up = latest["close"] > high + buffer
    break_down = latest["close"] < low - buffer
    if break_up:
        direction = "BULLISH"
    elif break_down:
        direction = "BEARISH"
    if direction is None or not (break_up or break_down):
        watch_direction = direction or "UNRESOLVED"
        directional_flow = (
            flow_bull if direction == "BULLISH" else
            flow_bear if direction == "BEARISH" else None
        )
        edge_touches = (
            top_touches if direction == "BULLISH" else
            bottom_touches if direction == "BEARISH" else 0
        )
        watch_score = min(75, 35 + 5 * max(top_touches, bottom_touches)
                          + (directional_flow["points"] if directional_flow else 0))
        # CORE is deliberately selective: require repeated tests of the active
        # breakout edge plus simultaneous Spot and Futures confirmation. A
        # directional hint with only partial flow remains EARLY, not CORE.
        core_watch = bool(
            direction in ("BULLISH", "BEARISH")
            and edge_touches >= 3
            and watch_score >= 60
            and directional_flow
            and directional_flow["confirmed"]
        )
        watch_tier = (
            "CORE" if core_watch else
            "EARLY" if direction in ("BULLISH", "BEARISH") else "OBSERVATION"
        )
        result.update({
            "state": "PRE_BREAKOUT_WATCH",
            "direction": watch_direction,
            "watch_tier": watch_tier,
            "watch_tier_reason": (
                "FULL_SPOT_FUTURES_FLOW_AND_THREE_OR_MORE_EDGE_TESTS"
                if core_watch else
                "DIRECTIONAL_COMPRESSION_WITH_PARTIAL_EVIDENCE"
                if direction in ("BULLISH", "BEARISH") else
                "NO_RESOLVED_DIRECTIONAL_PRESSURE"
            ),
            "watch_score": watch_score,
            "edge_touches": edge_touches,
            "range_high": round(high, 2), "range_low": round(low, 2),
            "lookback_hours": lookback,
            "top_touches": top_touches, "bottom_touches": bottom_touches,
            "trigger_up": round(high + buffer, 2),
            "trigger_down": round(low - buffer, 2),
            "invalidation": round(low if direction == "BULLISH" else high, 2)
                if direction in ("BULLISH", "BEARISH") else None,
            "evidence": [
                f"{lookback}H compression range {low:.2f}–{high:.2f}",
                f"Edge tests upper {top_touches}, lower {bottom_touches}",
                f"Directional pressure {watch_direction}; closed 15M range breakout not yet confirmed",
            ],
        })
        return result

    side = "LONG" if direction == "BULLISH" else "SHORT"
    flow_result = flow_bull if side == "LONG" else flow_bear
    breakout_level = high if side == "LONG" else low
    break_closed = break_up if side == "LONG" else break_down
    breakout_extension_atr = (
        (price - breakout_level) / max(atr15, 1e-9)
        if side == "LONG" else
        (breakout_level - price) / max(atr15, 1e-9)
    )
    early_extension_ok = breakout_extension_atr <= 0.75
    continuation_extension_ok = breakout_extension_atr <= 1.25
    breakout_indices = [
        index for index, candle in enumerate(candles15[-8:])
        if (candle["close"] > breakout_level + buffer if side == "LONG"
            else candle["close"] < breakout_level - buffer)
    ]
    # Track the most recent closed 15M candle that crossed out of the range.
    # Early and retest candidates from that move will share one setup identity.
    setup_event_time_ms = None
    for index, candle in enumerate(candles15):
        previous_close = candles15[index - 1]["close"] if index else None
        crossed = (
            candle["close"] > breakout_level + buffer
            if side == "LONG" else candle["close"] < breakout_level - buffer
        )
        was_inside = (
            previous_close is None or previous_close <= breakout_level + buffer
            if side == "LONG" else
            previous_close is None or previous_close >= breakout_level - buffer
        )
        if crossed and was_inside:
            setup_event_time_ms = _num(candle.get("close_time_ms"))
    if setup_event_time_ms is None and breakout_indices:
        fallback_index = max(0, len(candles15) - 8) + breakout_indices[0]
        setup_event_time_ms = _num(candles15[fallback_index].get("close_time_ms"))
    retest_found = False
    if breakout_indices:
        first_break = max(0, len(candles15) - 8) + breakout_indices[0]
        for candle in candles15[first_break + 1:]:
            if side == "LONG":
                if candle["low"] <= breakout_level + tolerance and candle["close"] > breakout_level:
                    retest_found = True
            else:
                if candle["high"] >= breakout_level - tolerance and candle["close"] < breakout_level:
                    retest_found = True
    continuation = len(breakout_indices) >= 2 and not retest_found
    no_retest_extension_ok = continuation_extension_ok
    volume_sample = [item["volume"] for item in candles15[-21:-1] if item["volume"] > 0]
    average_volume = sum(volume_sample) / len(volume_sample) if volume_sample else 0.0
    volume_ratio = latest["volume"] / average_volume if average_volume > 0 else None
    structure1h = (structures.get("1h") or {}).get("state", "INSUFFICIENT")
    structure4h = (structures.get("4h") or {}).get("state", "INSUFFICIENT")
    structure1h_aligned = structure1h.startswith(direction)
    structure4h_opposed = (
        (side == "LONG" and structure4h.startswith("BEARISH")) or
        (side == "SHORT" and structure4h.startswith("BULLISH"))
    )
    result.update({
        "state": "BREAKOUT_RETEST" if retest_found else
                 "BREAKOUT_CONTINUATION" if continuation else
                 "EARLY_BREAKOUT",
        "direction": direction,
        "range_high": round(high, 2), "range_low": round(low, 2),
        "lookback_hours": lookback,
        "timeframe": "15m",
        "breakout_level": round(breakout_level, 2),
        "setup_event_time_ms": int(setup_event_time_ms) if setup_event_time_ms is not None else None,
        "top_touches": top_touches, "bottom_touches": bottom_touches,
        "flow": flow_result,
        "volume_ratio": round(volume_ratio, 3) if volume_ratio is not None else None,
        "retest_detected": retest_found,
        "breakout_extension_atr": round(breakout_extension_atr, 3),
        "no_retest_extension_ok": no_retest_extension_ok,
        "structure_1h": structure1h,
        "structure_4h": structure4h,
        "evidence": [
            f"{lookback}H range break {direction} at {breakout_level:.2f}",
            f"Volume ratio {volume_ratio:.2f}" if volume_ratio is not None else "Volume baseline unavailable",
            f"Flow {flow_result['state']}",
            f"1H {structure1h}; 4H {structure4h}",
            "Retest held" if retest_found else "No separate retest detected",
        ],
    })
    if break_closed and flow_result["supportive"] and early_extension_ok:
        stop = breakout_level - atr15 * 0.75 if side == "LONG" else breakout_level + atr15 * 0.75
        score = 55 + flow_result["points"] + (12 if volume_ratio is not None and volume_ratio >= 1.15 else 0)
        score += 12 if structure1h_aligned else 0
        score += 8 if not structure4h_opposed else 0
        early_plan = _make_plan(
            side, "BREAKOUT_EARLY", "EARLY_BREAKOUT_ENTRY_READY", price, stop,
            structures, liquidation, atr15, score, "15m", breakout_level,
            "Closed 15M break of a compressed 1H range with directional flow; do not chase if price is extended.",
        )
        if early_plan:
            early_plan["executable"] = bool(live_quote_valid and early_plan.get("structural_ready"))
            early_plan["structural_ready"] = bool(early_plan.get("structural_ready"))
            if setup_event_time_ms is not None:
                early_plan["setup_event_time_ms"] = int(setup_event_time_ms)
            early_plan["execution_status"] = (
                "WAIT_MARKET_VALIDATED_TARGET" if not early_plan.get("structural_ready") else
                "LIVE_REVALIDATION_REQUIRED" if live_quote_valid else
                "STRUCTURAL_READY_REPLAY_ONLY_NO_FILL"
            )
            result["early"] = early_plan
    if retest_found and continuation_extension_ok and flow_result["confirmed"] and structure1h_aligned and not structure4h_opposed:
        stop = breakout_level - atr15 * 0.75 if side == "LONG" else breakout_level + atr15 * 0.75
        plan = _make_plan(
            side, "BREAKOUT_RETEST", "CONFIRMED_BREAKOUT_ENTRY_READY", price, stop,
            structures, liquidation, atr15, min(100, score if 'score' in locals() else 82), "1h", breakout_level,
            "Breakout followed by a separate retest and hold; Spot/Futures flow aligned.",
        )
        if plan:
            plan["executable"] = bool(live_quote_valid and plan.get("structural_ready"))
            plan["structural_ready"] = bool(plan.get("structural_ready"))
            if setup_event_time_ms is not None:
                plan["setup_event_time_ms"] = int(setup_event_time_ms)
            plan["execution_status"] = (
                "WAIT_MARKET_VALIDATED_TARGET" if not plan.get("structural_ready") else
                "LIVE_REVALIDATION_REQUIRED" if live_quote_valid else
                "STRUCTURAL_READY_REPLAY_ONLY_NO_FILL"
            )
            result["retest"] = plan
    if continuation and no_retest_extension_ok and flow_result["confirmed"] and structure1h_aligned and not structure4h_opposed:
        stop = breakout_level - atr15 * 0.90 if side == "LONG" else breakout_level + atr15 * 0.90
        plan = _make_plan(
            side, "BREAKOUT_NO_RETEST", "NO_RETEST_CONTINUATION_ENTRY_READY", price, stop,
            structures, liquidation, atr15, 78 + flow_result["points"] // 2, "15m", breakout_level,
            "Two or more closed 15M candles held beyond the range without a retest; continuation entry only while not extended.",
        )
        if plan:
            plan["executable"] = bool(live_quote_valid and plan.get("structural_ready"))
            plan["structural_ready"] = bool(plan.get("structural_ready"))
            if setup_event_time_ms is not None:
                plan["setup_event_time_ms"] = int(setup_event_time_ms)
            plan["execution_status"] = (
                "WAIT_MARKET_VALIDATED_TARGET" if not plan.get("structural_ready") else
                "LIVE_REVALIDATION_REQUIRED" if live_quote_valid else
                "STRUCTURAL_READY_REPLAY_ONLY_NO_FILL"
            )
            result["no_retest"] = plan
    return result


def _trend_pullback_anchor(candles15, side, lookback=8):
    """Return the closed 15M extreme that anchors one trend pullback episode.

    The anchor is selected only from candles already available to this snapshot.
    Keeping it stable across response candles prevents each 15M bar in the same
    pullback from becoming a different Trend setup.
    """
    candles = list(candles15 or [])
    if not candles:
        return None, None, None
    try:
        window_size = max(1, int(lookback))
    except (TypeError, ValueError, OverflowError):
        window_size = 8
    window_start = max(0, len(candles) - window_size)
    window = candles[window_start:]
    if side == "LONG":
        offset = min(range(len(window)), key=lambda index: _num(window[index].get("low"), math.inf))
        anchor_type = "PULLBACK_LOW"
        anchor_price = _num(window[offset].get("low"))
    else:
        offset = max(range(len(window)), key=lambda index: _num(window[index].get("high"), -math.inf))
        anchor_type = "PULLBACK_HIGH"
        anchor_price = _num(window[offset].get("high"))
    anchor = window[offset]
    anchor_time_ms = _num(anchor.get("close_time_ms"))
    return (
        int(anchor_time_ms) if anchor_time_ms is not None else None,
        anchor_price,
        anchor_type,
    )


def _validated_major_wave_context(raw_context, as_of_ms):
    """Validate one active 4H Intermediate pullback reference without granting Entry authority."""
    empty = {
        "status": "NO_ACTIVE_PULLBACK_CANDIDATE",
        "entry_side": None,
        "authority": "CONTEXT_ONLY",
        "entry_authority": "NONE_CONTEXT_ONLY",
    }
    if not isinstance(raw_context, dict) or str(raw_context.get("status") or "").upper() != "READY":
        return {**empty, "status": "MAJOR_WAVE_CONTEXT_UNAVAILABLE"}

    active_major_id = str(raw_context.get("active_major_swing_id") or "")
    active_major_type = str(raw_context.get("active_major_type") or "").upper()
    major_direction = str(
        raw_context.get("active_major_leg_direction")
        or raw_context.get("active_major_direction")
        or ""
    ).upper()
    expected_direction = (
        "BULLISH" if active_major_type == "LOW" else
        "BEARISH" if active_major_type == "HIGH" else None
    )
    if not active_major_id or not expected_direction or major_direction != expected_direction:
        return {**empty, "status": "INVALID_ACTIVE_MAJOR_CONTEXT"}

    candidate = raw_context.get("latest_intermediate_entry_candidate")
    if not isinstance(candidate, dict):
        return {**empty, "active_major_swing_id": active_major_id}
    candidate_type = str(candidate.get("type") or "").upper()
    candidate_role = str(candidate.get("role") or "").upper()
    expected_type = "LOW" if expected_direction == "BULLISH" else "HIGH"
    expected_role = "PULLBACK_LOW" if expected_direction == "BULLISH" else "PULLBACK_HIGH"
    expected_side = "LONG" if expected_direction == "BULLISH" else "SHORT"
    if (
        str(candidate.get("layer") or "").upper() != "INTERMEDIATE"
        or candidate.get("intermediate_entry_candidate_eligible") is not True
        or str(candidate.get("parent_major_swing_id") or "") != active_major_id
        or candidate_type != expected_type
        or candidate_role != expected_role
        or str(candidate.get("intermediate_entry_candidate_side") or "").upper() != expected_side
    ):
        return {**empty, "active_major_swing_id": active_major_id}

    try:
        as_of = int(as_of_ms)
        pivot_time = int(candidate.get("pivot_time_ms"))
        confirmed_at = int(candidate.get("confirmed_at_ms"))
        pivot_price = float(candidate.get("price"))
    except (TypeError, ValueError, OverflowError):
        return {**empty, "status": "INVALID_PULLBACK_CANDIDATE_TIME_OR_PRICE",
                "active_major_swing_id": active_major_id}
    if (
        as_of <= 0 or pivot_time <= 0 or confirmed_at < pivot_time
        or confirmed_at > as_of or pivot_price <= 0 or not math.isfinite(pivot_price)
    ):
        return {**empty, "status": "PULLBACK_CANDIDATE_NOT_CONFIRMED_AS_OF",
                "active_major_swing_id": active_major_id}

    return {
        "status": "ACTIVE_PULLBACK_CONTEXT",
        "active_major_swing_id": active_major_id,
        "major_leg_direction": expected_direction,
        "intermediate_swing_id": str(candidate.get("swing_id") or ""),
        "intermediate_type": candidate_type,
        "intermediate_role": candidate_role,
        "parent_major_swing_id": active_major_id,
        "entry_side": expected_side,
        "pivot_price": round(pivot_price, 8),
        "pivot_time_ms": pivot_time,
        "confirmed_at_ms": confirmed_at,
        "candidate_reason": str(candidate.get("intermediate_entry_candidate_reason") or ""),
        "authority": "CONTEXT_ONLY",
        "entry_authority": "NONE_CONTEXT_ONLY",
    }


def _trend_analysis(structures, candles15, flow, liquidation, price, live_quote_valid, daily_bias, major_wave_context=None):
    context = dict(major_wave_context) if isinstance(major_wave_context, dict) else {
        "status": "MAJOR_WAVE_CONTEXT_UNAVAILABLE",
        "entry_side": None,
        "authority": "CONTEXT_ONLY",
        "entry_authority": "NONE_CONTEXT_ONLY",
    }
    result = {
        "state": "WAIT_ALIGNMENT", "direction": None, "daily_bias": daily_bias, "plan": None,
        "major_wave_context": context,
        "major_wave_context_status": (
            "ACTIVE_PULLBACK_CONTEXT_AVAILABLE"
            if context.get("status") == "ACTIVE_PULLBACK_CONTEXT"
            else str(context.get("status") or "NO_ACTIVE_PULLBACK_CANDIDATE")
        ),
        "major_wave_context_applied": False,
    }
    direction = "BULLISH" if daily_bias == "BULLISH" else "BEARISH" if daily_bias == "BEARISH" else None
    if not direction:
        result["state"] = "WAIT_DAILY_STRUCTURE"
        return result
    side = "LONG" if direction == "BULLISH" else "SHORT"
    aligned = all(
        (structures.get(tf) or {}).get("state", "").startswith(direction)
        for tf in ("1h", "4h")
    )
    if not aligned:
        result["state"] = "WAIT_1H_4H_ALIGNMENT"
        return result
    flow_result = _flow_score(flow, side)
    if not flow_result["confirmed"]:
        result["state"] = "WAIT_SPOT_FUTURES_FLOW"
        return result
    if len(candles15) < 25:
        result["state"] = "WAIT_15M_PULLBACK"
        return result
    atr15 = _num((structures.get("15m") or {}).get("atr"), price * 0.0015)
    previous = candles15[-2]
    latest = candles15[-1]
    if side == "LONG":
        pullback = latest["low"] <= previous["low"] + atr15 * 0.20 and latest["close"] > latest["open"]
        stop = min(item["low"] for item in candles15[-4:]) - atr15 * 0.18
    else:
        pullback = latest["high"] >= previous["high"] - atr15 * 0.20 and latest["close"] < latest["open"]
        stop = max(item["high"] for item in candles15[-4:]) + atr15 * 0.18
    if not pullback:
        result["state"] = "WAIT_15M_PULLBACK"
        return result
    setup_event_time_ms, setup_anchor_price, setup_anchor_type = _trend_pullback_anchor(
        candles15, side, lookback=8,
    )

    major_wave_context_applied = False
    major_wave_stop_reference = None
    major_wave_pullback_zone = None
    if context.get("status") == "ACTIVE_PULLBACK_CONTEXT":
        if str(context.get("entry_side") or "").upper() != side:
            result["major_wave_context_status"] = "IGNORED_DAILY_DIRECTION_MISMATCH"
        else:
            reference_price = _num(context.get("pivot_price"))
            pivot_time_ms = _num(context.get("pivot_time_ms"))
            latest_15m_time_ms = _num(latest.get("close_time_ms"))
            valid_geometry = (
                reference_price is not None
                and pivot_time_ms is not None
                and latest_15m_time_ms is not None
                and pivot_time_ms < latest_15m_time_ms
                and ((side == "LONG" and reference_price < price)
                     or (side == "SHORT" and reference_price > price))
            )
            if valid_geometry:
                atr4h = _num((structures.get("4h") or {}).get("atr"))
                if atr4h is None or atr4h <= 0:
                    result["state"] = "WAIT_4H_PULLBACK_ATR"
                    result["major_wave_context_status"] = "WAIT_4H_PULLBACK_ATR"
                    return result
                zone_tolerance = max(atr4h * 0.20, atr15 * 0.75, price * 0.0005)
                zone_low = reference_price - zone_tolerance
                zone_high = reference_price + zone_tolerance
                latest_extreme = latest["low"] if side == "LONG" else latest["high"]
                zone_broken = (
                    latest_extreme < zone_low if side == "LONG"
                    else latest_extreme > zone_high
                )
                zone_retested = (
                    zone_low <= latest["low"] <= zone_high and latest["close"] > reference_price
                    if side == "LONG" else
                    zone_low <= latest["high"] <= zone_high and latest["close"] < reference_price
                )
                major_wave_pullback_zone = {
                    "timeframe": "4h",
                    "pivot_price": round(reference_price, 8),
                    "zone_low": round(zone_low, 8),
                    "zone_high": round(zone_high, 8),
                    "tolerance_atr_4h": 0.20,
                    "retest_time_ms": latest.get("close_time_ms") if zone_retested else None,
                    "retest_confirmed": bool(zone_retested),
                    "zone_broken": bool(zone_broken),
                    "trigger_timeframe": "15m",
                    "entry_authority": "NONE_CONTEXT_ONLY",
                }
                result["major_wave_pullback_zone"] = major_wave_pullback_zone
                if zone_broken:
                    result["state"] = "INVALIDATED_INTERMEDIATE_PULLBACK_ZONE"
                    result["major_wave_context_status"] = "INVALIDATED_INTERMEDIATE_PULLBACK_ZONE"
                    return result
                if not zone_retested:
                    result["state"] = "WAIT_INTERMEDIATE_PULLBACK_RETEST"
                    result["major_wave_context_status"] = "WAIT_INTERMEDIATE_PULLBACK_RETEST"
                    return result

                buffer = atr15 * 0.18
                major_wave_stop_reference = (
                    reference_price - buffer if side == "LONG" else reference_price + buffer
                )
                # The 4H correction extreme may only widen the structural stop; it never tightens risk.
                stop = (
                    min(stop, major_wave_stop_reference)
                    if side == "LONG" else max(stop, major_wave_stop_reference)
                )
                major_wave_context_applied = True
                result["major_wave_context_status"] = "APPLIED_TO_TREND_STOP_REFERENCE"
            else:
                result["major_wave_context_status"] = "IGNORED_INVALID_PULLBACK_GEOMETRY"

    rationale = (
        "1D trend context + aligned 4H/1H structure + confirmed Spot/Futures flow + 15M pullback response."
    )
    if major_wave_context_applied:
        rationale += (
            " Active 4H Intermediate pullback is used as the major-wave structural stop reference; "
            "it cannot create an Entry by itself."
        )
    plan = _make_plan(
        side, "TREND", "READY_CONDITIONAL_ENTRY", price, stop, structures,
        liquidation, atr15, 72 + flow_result["points"] // 2, "1d", None, rationale,
    )
    result.update({
        "state": (
            "ENTRY_CANDIDATE" if plan and plan.get("structural_ready") else
            "WAIT_TARGET_CONFIRMATION" if plan else "WAIT_RR_QUALITY"
        ),
        "direction": direction,
        "flow": flow_result,
        "plan": plan,
        "daily_context": "TREND_ONLY_WITH_DAILY_DIRECTION",
        "major_wave_context_applied": major_wave_context_applied,
        "major_wave_pullback_zone": major_wave_pullback_zone,
    })
    if plan:
        plan["executable"] = bool(live_quote_valid and plan.get("structural_ready"))
        plan["structural_ready"] = bool(plan.get("structural_ready"))
        plan["execution_status"] = (
            "WAIT_MARKET_VALIDATED_TARGET" if not plan.get("structural_ready") else
            "LIVE_REVALIDATION_REQUIRED" if live_quote_valid else
            "STRUCTURAL_READY_REPLAY_ONLY_NO_FILL"
        )
        if setup_event_time_ms is not None:
            plan["setup_event_time_ms"] = setup_event_time_ms
        plan["setup_anchor_timeframe"] = "15m"
        plan["setup_anchor_type"] = setup_anchor_type
        plan["setup_anchor_price"] = round(setup_anchor_price, 8) if setup_anchor_price is not None else None
        plan["daily_alignment_status"] = "ALIGNED"
        if major_wave_context_applied:
            plan["major_wave_entry_context"] = {
                "major_swing_id": context.get("active_major_swing_id"),
                "major_leg_direction": context.get("major_leg_direction"),
                "intermediate_swing_id": context.get("intermediate_swing_id"),
                "intermediate_role": context.get("intermediate_role"),
                "intermediate_pivot_price": context.get("pivot_price"),
                "intermediate_pivot_time_ms": context.get("pivot_time_ms"),
                "intermediate_confirmed_at_ms": context.get("confirmed_at_ms"),
                "entry_side": side,
                "authority": "CONTEXT_ONLY",
                "entry_authority": "NONE_CONTEXT_ONLY",
            }
            plan["major_wave_stop_reference_timeframe"] = "4h"
            plan["major_wave_stop_reference_type"] = context.get("intermediate_role")
            plan["major_wave_stop_reference_price"] = round(
                _num(context.get("pivot_price")), 8
            )
            plan["major_wave_stop_price_with_buffer"] = round(
                major_wave_stop_reference, 8
            )
    return result

class DecisionEngineV2:
    """Single walk-forward decision engine shared by live analysis and Replay."""

    @staticmethod
    def analyze(snapshot):
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        as_of_ms = snapshot.get("as_of_ms")
        candles = {
            tf: _bars((snapshot.get("candles") or {}).get(tf), as_of_ms)
            for tf in TIMEFRAMES
        }
        minute_as_of_ms = snapshot.get("minute_as_of_ms", as_of_ms)
        candles_1m = _bars(
            (snapshot.get("candles") or {}).get("1m"),
            minute_as_of_ms,
        )
        price = _num(snapshot.get("price"))
        if price is None and candles["15m"]:
            price = candles["15m"][-1]["close"]
        live_quote_valid = bool(snapshot.get("live_quote_valid"))
        flow = _flow_map(snapshot.get("flow"), snapshot.get("metrics"))
        market_context = _market_context(snapshot.get("metrics"))
        major_wave_context = _validated_major_wave_context(
            snapshot.get("major_wave_context"), as_of_ms,
        )
        structures = {tf: _structure(candles[tf]) for tf in TIMEFRAMES}
        daily_state = structures["1d"]["state"]
        if daily_state.startswith("BULLISH"):
            daily_bias = "BULLISH"
        elif daily_state.startswith("BEARISH"):
            daily_bias = "BEARISH"
        else:
            daily_bias = "MIXED_OR_UNAVAILABLE"

        if price is None or price <= 0 or len(candles["15m"]) < 25:
            return {
                "engine_id": ENGINE_ID, "engine_version": ENGINE_VERSION,
                "status": "WAIT_OHLC", "as_of_ms": as_of_ms,
                "market_location": {
                    "daily_bias": daily_bias, "structures": structures,
                    "major_wave_context": major_wave_context,
                },
                "flow": flow, "market_context": market_context,
                "reversal": {"LONG": {}, "SHORT": {}},
                "top_bottom_recognition": {
                    "schema": "TOP_BOTTOM_RECOGNITION_SHADOW_1.0",
                    "status": "INSUFFICIENT_OHLC",
                    "diagnostic_only": True,
                    "affects_candidate_eligibility": False,
                    "affects_candidate_priority": False,
                    "affects_entry_authority": False,
                    "sides": {"LONG": {"state": "INSUFFICIENT_15M"}, "SHORT": {"state": "INSUFFICIENT_15M"}},
                },
                "breakout": {"state": "INSUFFICIENT_OHLC"},
                "trend": {"state": "INSUFFICIENT_OHLC"},
                "entry_decision": {
                    "state": "WAIT_NO_VALID_ENTRY", "side": None, "selected": None,
                    "structural_candidates": [], "reason": "Thiếu OHLC đóng hợp lệ 15M/1H.",
                    "candidate_count": 0, "live_execution_authorized": False,
                    "entry_context_shadow": {
                        "schema": "ENTRY_CONTEXT_SHADOW_PROFILE_1.0",
                        "diagnostic_only": True,
                        "candidate_count": 0,
                        "candidate_profiles": [],
                        "selected_profile": None,
                        "affects_candidate_eligibility": False,
                        "affects_candidate_priority": False,
                        "affects_entry_authority": False,
                    },
                },
                "audit": {
                    "closed_ohlc_only": True,
                    "top_bottom_recognition_is_diagnostic_only": True,
                    "top_bottom_recognition_affects_entry_authority": False,
                    "minute_ohlc_as_of_ms": minute_as_of_ms,
                    "daily_is_context_not_reversal_veto": True,
                    "major_wave_context_cannot_create_entry": True,
                    "major_wave_context_cannot_change_market_bias": True,
                    "min_executable_rr": MIN_EXECUTABLE_RR,
                    "tp1_target_policy": TARGET_POLICY,
                    "liquidation_context_available": False,
                    "live_quote_valid": live_quote_valid,
                    "historical_fill_simulated": False,
                },
            }

        liquidation = snapshot.get("liquidation") or {}
        reversals = {
            side: _reversal_lane(
                side, candles["15m"], structures, flow, liquidation, price,
                live_quote_valid, daily_bias,
            )
            for side in ("LONG", "SHORT")
        }
        top_bottom_recognition = _top_bottom_recognition_shadow(
            candles["15m"], candles_1m, as_of_ms, minute_as_of_ms,
        )
        breakout = _breakout_analysis(
            candles["15m"], candles["1h"], structures, flow, liquidation,
            price, live_quote_valid,
        )
        trend = _trend_analysis(
            structures, candles["15m"], flow, liquidation, price,
            live_quote_valid, daily_bias, major_wave_context,
        )

        candidates = []
        candidate_audit = []

        def _side_code(value):
            direction = str(value or "").strip().upper()
            if direction in ("LONG", "BULLISH"):
                return "LONG"
            if direction in ("SHORT", "BEARISH"):
                return "SHORT"
            return None

        def add(plan, source, priority, side_hint=None, status_hint=None):
            side = _side_code(
                (plan.get("side") or plan.get("direction")) if isinstance(plan, dict)
                else side_hint
            ) or _side_code(side_hint)
            plan_status = (
                str(plan.get("status") or status_hint or "PLAN_AVAILABLE")
                if isinstance(plan, dict) else str(status_hint or "NO_PLAN")
            )
            audit = {
                "source_code": source,
                "side": side or "—",
                "status": plan_status,
                "eligible": False,
                "selected": False,
                "risk_reward_1": None,
                "priority_score": None,
                "target_source": None,
                "target_quality_state": None,
                "reason": "NO_PLAN_AVAILABLE",
            }
            if not isinstance(plan, dict):
                candidate_audit.append(audit)
                return
            audit["target_source"] = plan.get("target_source")
            audit["target_quality_state"] = plan.get("target_quality_state")
            if not plan.get("structural_ready"):
                audit["reason"] = (
                    "TARGET_NOT_MARKET_VALIDATED"
                    if plan.get("target_quality_state") == "R_MULTIPLE_GUIDANCE_ONLY"
                    else "PLAN_NOT_STRUCTURALLY_READY"
                )
                candidate_audit.append(audit)
                return

            rr = _num(plan.get("risk_reward_1"))
            if rr is None or rr < MIN_EXECUTABLE_RR:
                audit["risk_reward_1"] = round(rr, 3) if rr is not None else None
                audit["reason"] = "RR_MISSING_OR_BELOW_MINIMUM"
                candidate_audit.append(audit)
                return
            if side not in ("LONG", "SHORT"):
                audit["reason"] = "INVALID_DIRECTION"
                candidate_audit.append(audit)
                return

            # Shadow-only Entry context: retained for future TP-success cohort research.
            # It is deliberately excluded from rank, eligibility and selection gates.
            shadow_profile = _entry_context_shadow_profile(
                side, source, structures, flow, daily_bias,
            )
            plan["entry_context_shadow_profile"] = shadow_profile
            audit["entry_context_shadow_profile"] = shadow_profile
            location_profile = _entry_location_shadow_profile(side, structures, price)
            plan["entry_location_shadow_profile"] = location_profile
            audit["entry_location_shadow_profile"] = location_profile

            score = _num(plan.get("score"), 0.0)
            rank = round(priority + score * 0.12 + rr * 2, 3)
            event_time_ms = _num(plan.get("setup_event_time_ms"))
            setup_family = (
                "REVERSAL" if source.startswith("REVERSAL_") else
                "BREAKOUT" if source.startswith("BREAKOUT_") else
                source
            )
            setup_id = (
                f"{setup_family}:{side}:{int(event_time_ms)}"
                if event_time_ms is not None else None
            )
            if setup_id:
                plan["setup_id"] = setup_id
            candidate = {
                "side": side,
                "source_code": source,
                "setup_id": setup_id,
                "status": plan.get("status"),
                "plan": dict(plan),
                "entry_context_shadow_profile": shadow_profile,
                "effective_rr": rr,
                "priority_score": rank,
                "_audit_index": len(candidate_audit),
            }
            audit.update({
                "side": side,
                "setup_id": setup_id,
                "eligible": True,
                "risk_reward_1": round(rr, 3),
                "priority_score": rank,
                "reason": "ELIGIBLE_PENDING_SELECTION",
            })
            candidate_audit.append(audit)
            candidates.append(candidate)

        for side in ("LONG", "SHORT"):
            lane = reversals[side]
            add(
                lane.get("confirmed"), "REVERSAL_CONFIRMED", 100,
                side_hint=side, status_hint=(lane.get("confirmed") or {}).get("status"),
            )
            add(
                lane.get("early"), "REVERSAL_EARLY", 95,
                side_hint=side, status_hint=(lane.get("early") or {}).get("status"),
            )
        add(
            breakout.get("retest"), "BREAKOUT_RETEST", 92,
            side_hint=breakout.get("direction"), status_hint=breakout.get("state"),
        )
        add(
            breakout.get("early"), "BREAKOUT_EARLY", 90,
            side_hint=breakout.get("direction"), status_hint=breakout.get("state"),
        )
        add(
            breakout.get("no_retest"), "BREAKOUT_NO_RETEST", 88,
            side_hint=breakout.get("direction"), status_hint=breakout.get("state"),
        )
        add(
            trend.get("plan"), "TREND", 70,
            side_hint=trend.get("direction"), status_hint=trend.get("state"),
        )

        candidate_sides = {item["side"] for item in candidates}
        entry_decision = {
            "state": "WAIT_NO_VALID_ENTRY",
            "side": None,
            "selected": None,
            "structural_candidates": candidates,
            "candidate_audit": candidate_audit,
            "candidate_count": len(candidates),
            "selection_mode": "NONE",
            "reason": "Chưa có setup qua toàn bộ cấu trúc, flow và R:R gates.",
            "live_execution_authorized": False,
        }
        entry_decision["entry_context_shadow"] = {
            "schema": "ENTRY_CONTEXT_SHADOW_PROFILE_1.0",
            "diagnostic_only": True,
            "candidate_count": len(candidates),
            "candidate_profiles": [
                {
                    "source_code": item.get("source_code"),
                    "setup_id": item.get("setup_id"),
                    "profile": item.get("entry_context_shadow_profile"),
                }
                for item in candidates
            ],
            "selected_profile": None,
            "affects_candidate_eligibility": False,
            "affects_candidate_priority": False,
            "affects_entry_authority": False,
        }
        # Location guard is exported as a first-class shadow audit so Replay
        # can cohort-test late LONGs near 4H highs and late SHORTs near 4H lows.
        # It deliberately does not change eligibility, ranking, selection or authority.
        entry_decision["entry_location_shadow"] = {
            "schema": "ENTRY_LOCATION_SHADOW_PROFILE_1.0",
            "diagnostic_only": True,
            "candidate_count": len(candidates),
            "candidate_profiles": [
                {
                    "side": item.get("side"),
                    "source_code": item.get("source_code"),
                    "setup_id": item.get("setup_id"),
                    "profile": (item.get("plan") or {}).get("entry_location_shadow_profile"),
                }
                for item in candidates
            ],
            "selected_profile": None,
            "affects_candidate_eligibility": False,
            "affects_candidate_priority": False,
            "affects_entry_authority": False,
            "policy": (
                "Research-only classification using confirmed 4H opposing pivots "
                "available as-of each snapshot; never uses future pivots or outcomes."
            ),
        }
        if len(candidate_sides) > 1:
            entry_decision.update({
                "state": "OPPOSING_ENTRY_CONFLICT",
                "selection_mode": "BLOCKED_OPPOSING_DIRECTION",
                "reason": "Có structural-ready LONG và SHORT đồng thời; khóa cả hai, không ép chọn hướng.",
            })
            for item in candidates:
                audit = candidate_audit[item["_audit_index"]]
                audit["reason"] = "BLOCKED_OPPOSING_DIRECTION_CONFLICT"
        elif candidates:
            selected = max(
                candidates,
                key=lambda item: (item["priority_score"], item["effective_rr"]),
            )
            selected_audit = candidate_audit[selected["_audit_index"]]
            selected_audit.update({
                "selected": True,
                "reason": "SELECTED_STRUCTURAL_CANDIDATE",
            })
            entry_decision["entry_context_shadow"]["selected_profile"] = selected.get(
                "entry_context_shadow_profile"
            )
            entry_decision["entry_location_shadow"]["selected_profile"] = (
                selected.get("plan") or {}
            ).get("entry_location_shadow_profile")
            for item in candidates:
                if item is selected:
                    continue
                candidate_audit[item["_audit_index"]]["reason"] = (
                    "LOWER_PRIORITY_SAME_DIRECTION"
                )
            for item in candidates:
                item.pop("_audit_index", None)

            if not live_quote_valid:
                entry_decision.update({
                    "state": "STRUCTURAL_CANDIDATE_REPLAY_ONLY",
                    "side": selected["side"],
                    "selected": selected,
                    "selection_mode": "REPLAY_AUDIT_ONLY",
                    "reason": (
                        f"Chọn candidate cấu trúc {selected['source_code']} {selected['side']} "
                        f"· RR {selected['effective_rr']:.2f}R. Chỉ ghi nhận để audit Replay; "
                        "không có live executable quote và không giả lập khớp lệnh."
                    ),
                    "live_execution_authorized": False,
                })
            else:
                entry_decision.update({
                    "state": "ENTRY_READY",
                    "side": selected["side"],
                    "selected": selected,
                    "selection_mode": "LIVE_ENTRY_READY",
                    "reason": (
                        f"V2 chọn {selected['source_code']} {selected['side']} · "
                        f"RR {selected['effective_rr']:.2f}R · một Entry có quyền ưu tiên."
                    ),
                    "live_execution_authorized": True,
                })

        # Internal audit indexes only link candidate objects to their audit rows.
        # Keep them out of exported Replay/Live payloads.
        for item in candidates:
            item.pop("_audit_index", None)

        reversal_states = {side: reversals[side].get("state") for side in ("LONG", "SHORT")}
        status = "ENTRY_READY" if entry_decision["state"] == "ENTRY_READY" else (
            "OPPOSING_ENTRY_CONFLICT" if entry_decision["state"] == "OPPOSING_ENTRY_CONFLICT" else
            "STRUCTURAL_CANDIDATE" if candidates else "WAIT_SETUP"
        )
        return {
            "engine_id": ENGINE_ID, "engine_version": ENGINE_VERSION,
            "status": status, "as_of_ms": as_of_ms, "price": round(price, 2),
            "market_location": {
                "daily_bias": daily_bias,
                "structures": structures,
                "major_wave_context": major_wave_context,
                "trend_regime": (
                    "BULLISH" if all(structures[tf]["state"].startswith("BULLISH") for tf in ("1d", "4h", "1h")) else
                    "BEARISH" if all(structures[tf]["state"].startswith("BEARISH") for tf in ("1d", "4h", "1h")) else
                    "MIXED_OR_TRANSITION"
                ),
            },
            "flow": flow,
            "market_context": market_context,
            "reversal": reversals,
            "reversal_states": reversal_states,
            "top_bottom_recognition": top_bottom_recognition,
            "breakout": breakout,
            "trend": trend,
            "entry_decision": entry_decision,
            "audit": {
                "closed_ohlc_only": True,
                "top_bottom_recognition_is_diagnostic_only": True,
                "top_bottom_recognition_affects_entry_authority": False,
                "minute_ohlc_as_of_ms": minute_as_of_ms,
                "daily_is_context_not_reversal_veto": True,
                "major_wave_context_cannot_create_entry": True,
                "major_wave_context_cannot_change_market_bias": True,
                "min_executable_rr": MIN_EXECUTABLE_RR,
                "tp1_target_policy": TARGET_POLICY,
                "liquidation_context_available": bool(
                    (liquidation.get("long_zones") or liquidation.get("short_zones"))
                ),
                "live_quote_valid": live_quote_valid,
                "historical_fill_simulated": False,
            },
        }
