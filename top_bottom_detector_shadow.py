#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shadow-only reversal watcher: 1M micro-break + closed-15M acceptance.

Not imported by binance_decision_engine.py. No API, account, or order actions.
The caller must arm an episode from an as-of location/failure event, such as a
closed-15M Sweep-Reclaim. A 1M break is only an early candidate. Confirmation
requires a later closed 15M close beyond the frozen micro-edge.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Optional


def _finite(value: Any, field: str) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be numeric") from exc
    if not (float("-inf") < x < float("inf")):
        raise ValueError(f"{field} must be finite")
    return x


@dataclass(frozen=True)
class Bar:
    open_time_ms: int
    close_time_ms: int
    open: float
    high: float
    low: float
    close: float

    @classmethod
    def read(cls, row: dict[str, Any]) -> "Bar":
        required = ("open_time_ms", "close_time_ms", "open", "high", "low", "close")
        missing = [k for k in required if k not in row]
        if missing:
            raise ValueError("missing fields: " + ", ".join(missing))
        b = cls(
            int(row["open_time_ms"]), int(row["close_time_ms"]),
            _finite(row["open"], "open"), _finite(row["high"], "high"),
            _finite(row["low"], "low"), _finite(row["close"], "close"),
        )
        if b.close_time_ms < b.open_time_ms:
            raise ValueError("invalid candle timestamps")
        if b.low <= 0 or b.high < max(b.open, b.close, b.low) or b.low > min(b.open, b.close):
            raise ValueError("invalid OHLC")
        return b


@dataclass
class ReversalWatch:
    episode_id: str
    side: str
    event_time_ms: int
    event_extreme: float
    candidate_edge: Optional[float] = None
    planned_entry: Optional[float] = None
    original_stop: Optional[float] = None
    break_buffer: float = 0.0
    acceptance_buffer: float = 0.0
    defensive_review_r: float = 0.75
    max_pending_15m_closes: int = 2
    max_rearm_15m_closes: int = 8

    state: str = "ARMED"
    previous_1m: Optional[Bar] = None
    last_1m_close_ms: Optional[int] = None
    # Seed from the last observed closed 15M timestamp at arm time.
    last_15m_close_ms: Optional[int] = None
    micro_edge: Optional[float] = None
    first_trigger_time_ms: Optional[int] = None
    # trigger_time_ms remains the latest micro-break attempt for compatibility.
    trigger_time_ms: Optional[int] = None
    trigger_close: Optional[float] = None
    one_minute_reclaimed: bool = False
    first_reclaim_time_ms: Optional[int] = None
    non_accepting_15m_closes: int = 0
    rearm_15m_closes: int = 0
    micro_break_attempts: int = 0
    reclaim_count: int = 0
    last_15m_adverse_r: Optional[float] = None
    confirmation_time_ms: Optional[int] = None
    confirmation_close: Optional[float] = None
    reason: str = ""

    def __post_init__(self) -> None:
        self.side = str(self.side).upper()
        if self.side not in {"LONG", "SHORT"}:
            raise ValueError("side must be LONG or SHORT")
        if not self.episode_id:
            raise ValueError("episode_id is required")
        self.event_extreme = _finite(self.event_extreme, "event_extreme")
        if self.candidate_edge is not None:
            self.candidate_edge = _finite(self.candidate_edge, "candidate_edge")
        self.break_buffer = max(0.0, _finite(self.break_buffer, "break_buffer"))
        self.acceptance_buffer = max(0.0, _finite(self.acceptance_buffer, "acceptance_buffer"))
        self.defensive_review_r = max(0.0, _finite(self.defensive_review_r, "defensive_review_r"))
        if self.max_pending_15m_closes < 1:
            raise ValueError("max_pending_15m_closes must be >= 1")
        if self.max_rearm_15m_closes < 1:
            raise ValueError("max_rearm_15m_closes must be >= 1")
        if self.planned_entry is not None:
            self.planned_entry = _finite(self.planned_entry, "planned_entry")
        if self.original_stop is not None:
            self.original_stop = _finite(self.original_stop, "original_stop")
        if self.planned_entry is not None and self.original_stop is not None:
            if self.original_stop == self.planned_entry:
                raise ValueError("entry and stop must differ")
            if self.side == "SHORT" and self.original_stop <= self.planned_entry:
                raise ValueError("SHORT stop must be above Entry")
            if self.side == "LONG" and self.original_stop >= self.planned_entry:
                raise ValueError("LONG stop must be below Entry")

    @property
    def risk(self) -> Optional[float]:
        if self.planned_entry is None or self.original_stop is None:
            return None
        return abs(self.planned_entry - self.original_stop)

    def _adverse_r(self, close: float) -> Optional[float]:
        if self.risk is None:
            return None
        if self.side == "SHORT":
            return max(0.0, (close - self.planned_entry) / self.risk)
        return max(0.0, (self.planned_entry - close) / self.risk)

    def process_1m(self, row: dict[str, Any], server_time_ms: int) -> dict[str, Any]:
        b = Bar.read(row)
        if b.open_time_ms % 60_000 != 0 or b.close_time_ms + 1 != b.open_time_ms + 60_000:
            raise ValueError("1M candle is not aligned to a complete 60-second interval")
        if b.close_time_ms >= int(server_time_ms):
            raise ValueError("1M candle is not closed as of exchange server time")
        if b.close_time_ms <= self.event_time_ms:
            raise ValueError("1M candle is not later than the armed event")
        if self.last_1m_close_ms is not None:
            if b.close_time_ms <= self.last_1m_close_ms:
                raise ValueError("duplicate/out-of-order 1M candle")
            if self.previous_1m is None or b.open_time_ms != self.previous_1m.open_time_ms + 60_000:
                self.state = "DATA_GAP"
                self.reason = "missing/non-contiguous 1M candle; no neutral inference is allowed"
                self.previous_1m = b
                self.last_1m_close_ms = b.close_time_ms
                return self.snapshot()

        active = {"ARMED", "EARLY_MICRO_BREAK", "PENDING_15M_ACCEPTANCE", "RECLAIMED_UNCONFIRMED"}
        if self.state in active:
            if self.side == "SHORT" and b.high > self.event_extreme + self.break_buffer:
                self.state, self.reason = "INVALIDATED", "price exceeded frozen event high"
            elif self.side == "LONG" and b.low < self.event_extreme - self.break_buffer:
                self.state, self.reason = "INVALIDATED", "price exceeded frozen event low"
            elif self.state in {"ARMED", "RECLAIMED_UNCONFIRMED"} and self.previous_1m is not None:
                rearmed = self.state == "RECLAIMED_UNCONFIRMED"
                # A failed break gets a fresh local edge; never reuse the failed edge.
                edge = (self.previous_1m.low if self.side == "SHORT" else self.previous_1m.high) if rearmed else self.candidate_edge
                if edge is None:
                    edge = self.previous_1m.low if self.side == "SHORT" else self.previous_1m.high
                broke = (
                    b.close < edge - self.break_buffer
                    if self.side == "SHORT"
                    else b.close > edge + self.break_buffer
                )
                if broke:
                    self.micro_edge = edge
                    if self.first_trigger_time_ms is None:
                        self.first_trigger_time_ms = b.close_time_ms
                    self.trigger_time_ms = b.close_time_ms
                    self.trigger_close = b.close
                    self.non_accepting_15m_closes = 0
                    self.rearm_15m_closes = 0
                    self.last_15m_adverse_r = None
                    self.micro_break_attempts += 1
                    self.state = "EARLY_MICRO_BREAK"
                    self.reason = ("re-armed: new closed 1M structure edge broke; await fresh 15M acceptance"
                                   if rearmed else "closed 1M candle broke frozen structure edge; await 15M acceptance")
            elif self.state in {"EARLY_MICRO_BREAK", "PENDING_15M_ACCEPTANCE"} and self.micro_edge is not None:
                reclaimed = (
                    b.close >= self.micro_edge + self.break_buffer
                    if self.side == "SHORT"
                    else b.close <= self.micro_edge - self.break_buffer
                )
                if reclaimed:
                    self.one_minute_reclaimed = True
                    if self.first_reclaim_time_ms is None:
                        self.first_reclaim_time_ms = b.close_time_ms
                    self.reclaim_count += 1
                    self.state = "RECLAIMED_UNCONFIRMED"
                    self.reason = "1M close reclaimed broken micro-edge before 15M acceptance"

        self.previous_1m = b
        self.last_1m_close_ms = b.close_time_ms
        return self.snapshot()

    def process_15m(self, row: dict[str, Any], server_time_ms: int) -> dict[str, Any]:
        b = Bar.read(row)
        if b.open_time_ms % 900_000 != 0 or b.close_time_ms + 1 != b.open_time_ms + 900_000:
            raise ValueError("15M candle is not aligned to a complete 900-second interval")
        if b.close_time_ms >= int(server_time_ms):
            raise ValueError("15M candle is not closed as of exchange server time")
        if self.last_15m_close_ms is not None:
            if b.close_time_ms <= self.last_15m_close_ms:
                raise ValueError("duplicate/out-of-order 15M candle")
            if b.close_time_ms - self.last_15m_close_ms != 900_000:
                self.state = "DATA_GAP"
                self.reason = "missing/non-contiguous 15M candle; do not confirm across a data gap"
                self.last_15m_close_ms = b.close_time_ms
                return self.snapshot()
        self.last_15m_close_ms = b.close_time_ms

        if self.state == "RECLAIMED_UNCONFIRMED":
            # A reclaim is not permission to ignore adverse 15M closes. Apply
            # the same defensive-risk gate before allowing another micro-break.
            adverse_r = self._adverse_r(b.close)
            self.last_15m_adverse_r = adverse_r
            if adverse_r is not None and adverse_r >= self.defensive_review_r:
                self.state = "DEFENSIVE_REVIEW"
                self.reason = f"reclaimed setup has {adverse_r:.3f}R adverse 15M close; review/cancel, no auto action"
            else:
                self.rearm_15m_closes += 1
                if self.rearm_15m_closes >= self.max_rearm_15m_closes:
                    self.state = "EXPIRED"
                    self.reason = "no fresh 1M micro-break inside bounded re-arm window"
                else:
                    self.reason = "failed micro-break retained; monitoring for a fresh local 1M structure break"
            return self.snapshot()
        if self.state not in {"EARLY_MICRO_BREAK", "PENDING_15M_ACCEPTANCE"} or self.micro_edge is None or self.trigger_time_ms is None:
            return self.snapshot()
        if b.close_time_ms <= self.trigger_time_ms:
            return self.snapshot()

        accepted = (
            b.close < self.micro_edge - self.acceptance_buffer
            if self.side == "SHORT"
            else b.close > self.micro_edge + self.acceptance_buffer
        )
        if accepted:
            self.state = "CONFIRMED"
            self.confirmation_time_ms = b.close_time_ms
            self.confirmation_close = b.close
            self.reason = "closed 15M candle accepted beyond the frozen micro-edge"
            return self.snapshot()

        self.non_accepting_15m_closes += 1
        adverse_r = self._adverse_r(b.close)
        self.last_15m_adverse_r = adverse_r
        if adverse_r is not None and adverse_r >= self.defensive_review_r:
            self.state = "DEFENSIVE_REVIEW"
            self.reason = f"non-accepting 15M close is {adverse_r:.3f}R adverse; review/cancel, no auto action"
        elif self.non_accepting_15m_closes >= self.max_pending_15m_closes:
            self.state = "EXPIRED"
            self.reason = "15M acceptance did not arrive inside pending window"
        else:
            self.state = "PENDING_15M_ACCEPTANCE"
            self.reason = "first 15M close did not accept; allow one more closed 15M bar"
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        out = asdict(self)
        out.pop("previous_1m", None)
        out["risk"] = self.risk
        out["adverse_r_at_trigger"] = (
            self._adverse_r(self.trigger_close) if self.trigger_close is not None else None
        )
        out["entry_not_before_ms"] = (
            self.confirmation_time_ms + 1 if self.confirmation_time_ms is not None else None
        )
        out["entry_policy"] = "next eligible 1M open after 15M confirmation; never backdate to 1M break"
        return out


class EpisodeRegistry:
    """One active primary trade per campaign; retest signals do not double-count."""
    def __init__(self) -> None:
        self._active: dict[str, str] = {}

    def register(self, campaign_id: str, episode_id: str) -> bool:
        if not campaign_id or not episode_id:
            raise ValueError("campaign_id and episode_id are required")
        active = self._active.get(campaign_id)
        if active is not None:
            return active == episode_id
        self._active[campaign_id] = episode_id
        return True

    def close(self, campaign_id: str, episode_id: str) -> None:
        if self._active.get(campaign_id) == episode_id:
            del self._active[campaign_id]


def _bar(t: int, o: float, h: float, l: float, c: float, interval: int = 60_000) -> dict[str, Any]:
    return {"open_time_ms": t, "close_time_ms": t + interval - 1,
            "open": o, "high": h, "low": l, "close": c}


def run_self_test() -> dict[str, str]:
    tests: dict[str, str] = {}

    # 51k: 1M close below 50,916.9, then 15M close at 50,651 accepts.
    t = 900_000
    w = ReversalWatch("51k-A", "SHORT", t - 5*60_000, 51_104.4,
                      planned_entry=50_817.3, original_stop=51_250.0)
    p = _bar(t, 50_950, 50_980, 50_916.9, 50_940)
    s = _bar(t+60_000, 50_940, 50_960, 50_800, 50_817.2)
    w.process_1m(p, p["close_time_ms"]+1)
    x = w.process_1m(s, s["close_time_ms"]+1)
    assert x["state"] == "EARLY_MICRO_BREAK" and x["micro_edge"] == 50_916.9
    m = _bar(t+15*60_000, 50_938.4, 51_008.9, 50_647.0, 50_651.0, 15*60_000)
    x = w.process_15m(m, m["close_time_ms"]+1)
    assert x["state"] == "CONFIRMED" and x["entry_not_before_ms"] == m["close_time_ms"]+1
    tests["51k_micro_break_then_15m_acceptance"] = "PASS"

    # 09-Dec control: a close below 48,504 is reclaimed; 15M closes back above.
    t = 1_800_000
    w = ReversalWatch("09dec-fail", "SHORT", t-10*60_000, 48_750.0,
                      candidate_edge=48_504.0, planned_entry=48_481.53, original_stop=48_704.06)
    p = _bar(t, 48_520, 48_530, 48_504, 48_515)
    s = _bar(t+60_000, 48_515, 48_520, 48_460, 48_473)
    w.process_1m(p, p["close_time_ms"]+1)
    assert w.process_1m(s, s["close_time_ms"]+1)["state"] == "EARLY_MICRO_BREAK"
    for minute in (2, 3, 4):
        b = _bar(t+minute*60_000, 48_480, 48_495, 48_465, 48_478)
        w.process_1m(b, b["close_time_ms"]+1)
    b = _bar(t+5*60_000, 48_495, 48_530, 48_490, 48_525)
    assert w.process_1m(b, b["close_time_ms"]+1)["one_minute_reclaimed"]
    m = _bar(t+15*60_000, 48_520, 48_690, 48_500, 48_669.4, 15*60_000)
    x = w.process_15m(m, m["close_time_ms"]+1)
    assert x["state"] == "DEFENSIVE_REVIEW" and 0.84 < x["last_15m_adverse_r"] < 0.85
    tests["09dec_reclaim_blocks_false_confirmation"] = "PASS"

    # 05-Dec style: modestly adverse first 15M close stays pending; next accepts.
    t = 2_700_000
    w = ReversalWatch("05dec-pending", "LONG", t-5*60_000, 41_420.0,
                      candidate_edge=42_430.0, planned_entry=42_427.39, original_stop=41_204.76)
    p = _bar(t, 42_180, 42_200, 42_100, 42_180)
    s = _bar(t+60_000, 42_200, 42_440, 42_150, 42_431)
    w.process_1m(p, p["close_time_ms"]+1)
    assert w.process_1m(s, s["close_time_ms"]+1)["state"] == "EARLY_MICRO_BREAK"
    m1 = _bar(t+15*60_000, 42_250, 42_300, 42_100, 42_242.4, 15*60_000)
    assert w.process_15m(m1, m1["close_time_ms"]+1)["state"] == "PENDING_15M_ACCEPTANCE"
    m2 = _bar(t+30*60_000, 42_242.4, 42_520, 42_230, 42_500, 15*60_000)
    assert w.process_15m(m2, m2["close_time_ms"]+1)["state"] == "CONFIRMED"
    tests["05dec_pending_then_acceptance"] = "PASS"

    # Re-arm after reclaim using a fresh local edge, not the failed edge.
    t = 4_500_000
    w = ReversalWatch("rearm-short", "SHORT", t-5*60_000, 110.0,
                      candidate_edge=100.0, max_rearm_15m_closes=4)
    bars = [
        _bar(t, 100.5, 101.0, 100.0, 100.5),
        _bar(t+60_000, 100.5, 100.7, 99.0, 99.5),
        _bar(t+120_000, 99.5, 100.5, 99.2, 100.2),
    ]
    for b in bars:
        state = w.process_1m(b, b["close_time_ms"]+1)
    assert state["state"] == "RECLAIMED_UNCONFIRMED"
    b = _bar(t+180_000, 100.2, 100.3, 98.5, 98.9)
    state = w.process_1m(b, b["close_time_ms"]+1)
    assert state["state"] == "EARLY_MICRO_BREAK", state
    assert state["micro_edge"] == 99.2 and state["micro_break_attempts"] == 2, state
    assert state["first_trigger_time_ms"] == bars[1]["close_time_ms"], state
    assert state["trigger_time_ms"] == b["close_time_ms"], state
    tests["rearm_after_reclaimed_micro_break"] = "PASS"
    tests["first_trigger_preserved_across_rearm"] = "PASS"

    # A campaign cannot remain armed indefinitely after reclaim.
    t = 5_400_000
    w = ReversalWatch("rearm-timeout", "SHORT", t-5*60_000, 110.0,
                      candidate_edge=100.0, max_rearm_15m_closes=2,
                      last_15m_close_ms=t-1)
    p = _bar(t, 100.5, 101.0, 100.0, 100.5)
    q = _bar(t+60_000, 100.5, 100.7, 99.0, 99.5)
    w.process_1m(p, p["close_time_ms"]+1)
    w.process_1m(q, q["close_time_ms"]+1)
    r = _bar(t+120_000, 99.5, 100.5, 99.2, 100.2)
    w.process_1m(r, r["close_time_ms"]+1)
    for n in (0, 1):
        m = _bar(t+n*900_000, 100.0, 101.0, 99.0, 100.0, 15*60_000)
        state = w.process_15m(m, m["close_time_ms"]+1)
    assert state["state"] == "EXPIRED", state
    tests["bounded_rearm_window"] = "PASS"

    # LONG mirror.
    t = 3_600_000
    w = ReversalWatch("long-mirror", "LONG", t-5*60_000, 42_488.8)
    p = _bar(t, 42_600, 42_650, 42_550, 42_610)
    s = _bar(t+60_000, 42_610, 42_700, 42_590, 42_680)
    w.process_1m(p, p["close_time_ms"]+1)
    assert w.process_1m(s, s["close_time_ms"]+1)["state"] == "EARLY_MICRO_BREAK"
    m = _bar(t+15*60_000, 42_610, 42_800, 42_590, 42_720, 15*60_000)
    assert w.process_15m(m, m["close_time_ms"]+1)["state"] == "CONFIRMED"
    tests["long_mirror"] = "PASS"

    # One primary active entry per campaign; B cannot double-count while A is open.
    book = EpisodeRegistry()
    assert book.register("51k-campaign", "A")
    assert not book.register("51k-campaign", "B")
    book.close("51k-campaign", "A")
    assert book.register("51k-campaign", "B")
    tests["same_episode_duplicate_guard"] = "PASS"

    # Closed-candle, duplicate and missing-minute guards.
    t = 5_400_000
    w = ReversalWatch("integrity", "SHORT", t-1, 100)
    b = _bar(t, 99, 100, 98, 99)
    try:
        w.process_1m(b, b["close_time_ms"])
        raise AssertionError("unclosed bar accepted")
    except ValueError:
        pass
    w.process_1m(b, b["close_time_ms"]+1)
    try:
        w.process_1m(b, b["close_time_ms"]+1)
        raise AssertionError("duplicate bar accepted")
    except ValueError:
        pass
    gap = _bar(t+120_000, 98, 99, 97, 98)
    assert w.process_1m(gap, gap["close_time_ms"]+1)["state"] == "DATA_GAP"
    tests["data_integrity_guards"] = "PASS"

    # Seed the last closed 15M boundary; skipping the next 15M candle must block confirmation.
    t = 7_200_000
    gap15 = ReversalWatch("gap15", "SHORT", t-10*60_000, 100.0,
                          last_15m_close_ms=t-1)
    p = _bar(t+60_000, 99, 99.5, 98.5, 99)
    s = _bar(t+120_000, 99, 99.2, 97.0, 97.5)
    gap15.process_1m(p, p["close_time_ms"]+1)
    gap15.process_1m(s, s["close_time_ms"]+1)
    skipped_m15 = _bar(t+900_000, 97.5, 98, 96, 97, 15*60_000)
    assert gap15.process_15m(skipped_m15, skipped_m15["close_time_ms"]+1)["state"] == "DATA_GAP"
    tests["missing_15m_guard"] = "PASS"
    return tests


if __name__ == "__main__":
    for name, result in run_self_test().items():
        print(f"{name}: {result}")
