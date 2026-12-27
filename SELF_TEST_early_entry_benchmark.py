#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deterministic no-lookahead tests for first-micro-break Early Entry simulation."""
from __future__ import annotations

from audit_top_bottom_shadow import simulate_confirmed_trade


MINUTE = 60_000


def _bar(open_ms: int, open_price: float, high: float, low: float, close: float) -> dict:
    return {
        "open_time_ms": open_ms,
        "close_time_ms": open_ms + MINUTE - 1,
        "open": open_price,
        "high": high,
        "low": low,
        "close": close,
    }


def _fixture(side: str) -> tuple[int, float, list[dict], dict[int, dict]]:
    # Fifteen fully closed one-minute bars ending at 14:59:59.999 UTC-like offset.
    bars = [
        _bar(i * MINUTE, 100.0, 101.0, 99.0, 100.0)
        for i in range(15)
    ]
    signal_close_ms = bars[-1]["close_time_ms"]
    entry_time_ms = signal_close_ms + 1
    if side == "LONG":
        event_extreme = 95.0
        entry_bar = _bar(entry_time_ms, 100.0, 119.0, 100.0, 118.0)
    else:
        event_extreme = 105.0
        entry_bar = _bar(entry_time_ms, 100.0, 100.0, 81.0, 82.0)

    # This following candle is outside the one-minute horizon and must not be used.
    after_horizon = _bar(entry_time_ms + MINUTE, 100.0, 1_000.0, 1.0, 100.0)
    all_bars = bars + [entry_bar, after_horizon]
    return signal_close_ms, event_extreme, all_bars, {
        item["open_time_ms"]: item for item in all_bars
    }


def run() -> None:
    for side in ("LONG", "SHORT"):
        signal_ms, extreme, bars, by_open = _fixture(side)
        result = simulate_confirmed_trade(
            side=side,
            event_extreme=extreme,
            confirmation_time_ms=signal_ms,
            one_minute=bars,
            one_by_open=by_open,
            horizon_hours=1 / 60,
            stop_buffer_multiple=2.0,
            data_cutoff_ms=signal_ms + 2 * MINUTE - 1,
            entry_signal_label="first closed 1M micro-break",
        )
        assert result["signal_close_time_ms"] == signal_ms
        assert result["entry_time_ms"] == signal_ms + 1
        assert result["entry_policy"] == (
            "next 1M open strictly after first closed 1M micro-break"
        )
        assert result["outcome"] == "TP2_REACHED_AFTER_TP1", result
        assert result["bars_held"] == 1, result

        insufficient = simulate_confirmed_trade(
            side=side,
            event_extreme=extreme,
            confirmation_time_ms=signal_ms,
            one_minute=bars[1:],
            one_by_open=by_open,
            horizon_hours=1 / 60,
            stop_buffer_multiple=2.0,
            entry_signal_label="first closed 1M micro-break",
        )
        assert insufficient["outcome"] == "INSUFFICIENT_CONTIGUOUS_1M_STOP_BUFFER_HISTORY"

        cutoff = simulate_confirmed_trade(
            side=side,
            event_extreme=extreme,
            confirmation_time_ms=signal_ms,
            one_minute=bars,
            one_by_open=by_open,
            horizon_hours=1 / 60,
            stop_buffer_multiple=2.0,
            data_cutoff_ms=signal_ms,
            entry_signal_label="first closed 1M micro-break",
        )
        assert cutoff["outcome"] == "ENTRY_AFTER_DATA_CUTOFF"

    print("early_entry_benchmark_no_lookahead_tests: PASS")


if __name__ == "__main__":
    run()
