# BTCUSDT — Selected 7 Setup Trade Method Research

- Research version: `SELECTED_7_TRADE_METHOD_RESEARCH_0.1`
- Date: 2026-12-25
- Source Replay JSON SHA: `621116ea6bdb74943f06dff78eef7aa78c7c3a5b`
- Source Replay CSV SHA: `aa4c270d039a6ac9fc4db8e9b4f928da975d0344`
- Engine: Binance Decision Engine V2.0.2
- Scope: ONLY the seven explicitly selected setup IDs below.
- Status: diagnostic / research only. No Engine V2.0.2, candidate, Entry, Stop, TP, or live-authority change.

## 1. Fixed scope

| UTC date/time | Side | Setup ID |
|---|---|---|
| 2026-11-27 08:44 | SHORT | `REVERSAL:SHORT:1795768199999` |
| 2026-11-30 04:14 | SHORT | `REVERSAL:SHORT:1796011199999` |
| 2026-11-30 13:44 | SHORT | `REVERSAL:SHORT:1796043599999` |
| 2026-12-05 13:44 | LONG | `REVERSAL:LONG:1796477399999` |
| 2026-12-09 11:14 | SHORT | `REVERSAL:SHORT:1796813999999` |
| 2026-12-10 20:44 | SHORT | `REVERSAL:SHORT:1796934599999` |
| 2026-12-16 18:44 | LONG | `REVERSAL:LONG:1797445799999` |

No other candidate, date, or setup is included in the conclusions below.

## 2. Observed common setup

All seven selected candidates had:
- a closed event candle;
- a detected liquidity sweep;
- reclaim confirmed;
- directional rejection confirmed;
- liquidity-sweep confirmation;
- V2 reversal state `EARLY_TRIGGERED`;
- no confirmed CHOCH at the candidate timestamp.

Six events had age 1 closed 15M bar; the 2026-11-30 13:44 SHORT had age 3 bars. Requiring a confirmed 15M/1H CHOCH before considering an entry would have rejected all seven at their original candidate timestamps. Higher-timeframe alignment must therefore remain context, not an unconditional reversal veto, for this research hypothesis.

## 3. As-of candidate evidence and observed path

| Candidate UTC | Flow alignment | Existing 15M confirmation marker | Outcome audit | Maximum favorable excursion |
|---|---:|---:|---|---:|
| 2026-11-27 08:44 SHORT | 3/4 support | +30m | TP2 | 5.6952R |
| 2026-11-30 04:14 SHORT | 2/4 support | +15m | TP1 only | 3.6911R |
| 2026-11-30 13:44 SHORT | 2/4 support | +15m | TP1 only | 2.0610R |
| 2026-12-05 13:44 LONG | 1/4 support | +30m | No TP1/SL within 8h | 2.1036R |
| 2026-12-09 11:14 SHORT | 1/4 support | No confirmation | Stop before TP1 | 0.2702R before Stop |
| 2026-12-10 20:44 SHORT | 3/4 support | +15m | TP2 | 4.2836R |
| 2026-12-16 18:44 LONG | 3/4 support | +15m | TP2 | 3.9364R |

The existing research confirmation marker is taken from the saved delayed-pullback research fields. It is a retrospective as-of-candidate audit field, not a newly invented live trigger. Its exact production trigger semantics must be verified before implementation.

### 3.1 Flow and outcome association

- Flow 3/4 support: 3 of 3 selected cases reached TP2.
- Flow 2/4 support: 2 of 2 selected cases reached TP1 but did not reach TP2 within the recorded outcome horizon.
- Flow 1/4 support: one unresolved case had MFE 2.1036R but did not reach its TP1 target; the other case had no 15M confirmation and stopped before TP1.

This is a strong descriptive separation in this selected sample, not a general win-rate estimate. Do not hard-block all 1/4 cases: 2026-12-05 still travelled more than 2R favorably before its 8-hour horizon ended, while remaining below the planned TP1 distance.

### 3.2 Follow-through and adverse path

Six of seven setups have the saved 15M follow-through/pullback-confirmation marker. Those same six reached the +1R barrier before the -1R barrier in the saved 1M path audit. The 2026-12-09 SHORT is the only case without that confirmation; it reached Stop first, with only 0.2702R favorable progress before Stop. The stop-time diagnostic labels it a low-favorable-progress directional-failure candidate and records an upper sweep/reclaim on 1H.

This is the clearest common feature to test as a position-management gate. It is not yet proof that a fixed 15M confirmation rule improves net expectancy.

## 4. Entry timing comparison

The saved early-versus-delayed research compares 25%, 38.2%, and 50% pullback variants after the same selected reversal episodes. These are estimated OHLC proxy outcomes, not verified fills.

| Setup | Pullback 25 | Pullback 38.2 | Pullback 50 | Key implication |
|---|---|---|---|---|
| 27 Nov SHORT | TP1 reached | TP1 reached | TP1 reached before 50% entry | 50% can miss a fast move |
| 30 Nov 04:14 SHORT | TP1 reached | TP1 reached | TP1 reached | Deeper pullback improved estimated R:R in this episode |
| 30 Nov 13:44 SHORT | TP1 reached | TP1 reached | TP1 reached | Deeper pullback improved estimated R:R in this episode |
| 05 Dec LONG | No TP1/Stop | No TP1/Stop | No TP1/Stop | No pullback depth solved the unresolved case |
| 09 Dec SHORT | No 15M confirmation | No 15M confirmation | No 15M confirmation | Do not add position without follow-through |
| 10 Dec SHORT | TP1 reached | TP1 reached | TP1 reached | Delayed entries did not reproduce the early entry's TP2 result in the saved delayed study |
| 16 Dec LONG | TP1 reached after 247m; R:R1 0.4339 | TP1 before entry | TP1 before entry | Waiting for a deep pullback missed the original TP2 opportunity |

Interpretation:
- A 50% pullback-only policy is not robust across the selected cases.
- Pullback 25%–38.2% can improve entry price/risk in some episodes, but can reduce the remaining reward or miss the move.
- Early-only entry is exposed to the 2026-12-09 failure.
- The most promising research design is a small early starter plus a conditional add-on after follow-through and a valid pullback. Do not assign a fixed starter/add-on percentage until a paired simulation is run.

## 5. Proposed research strategy (not production rules)

### Stage A — Reversal event
1. Detect a closed 15M Spring/Reclaim (LONG) or UTAD/Reclaim (SHORT).
2. Require sweep, reclaim, and directional rejection to be explicitly true.
3. Prefer a fresh event (age 1 bar); allow age up to 3 only for research comparison.
4. Record the event reference, sweep extreme, event age, and the complete as-of snapshot.
5. Do not demand 1H/4H/Daily alignment or confirmed CHOCH as a hard veto for this reversal lane.

### Stage B — Early risk and follow-through
1. Treat the initial candidate as an early opportunity, not proof of a confirmed move.
2. Test a limited-risk starter at the initial valid Entry zone so fast reversals are not automatically missed.
3. Observe the next two closed 15M bars for the precisely defined follow-through condition.
4. If confirmation is absent, do not add exposure; expire the add-on opportunity. The 2026-12-09 SHORT is the selected negative example.
5. If confirmation arrives, permit an add-on only if price returns to a valid pullback zone and the revised plan still has acceptable structural R:R. Test 25% and 38.2% first; keep 50% as a comparison arm, not the default.
6. If price reaches the target before a pullback entry, mark the add-on as missed; do not chase.

### Stage C — Stop and target management
1. Keep the initial invalidation tied to the sweep extreme plus a volatility/structure buffer; size the position from that stop distance.
2. Preserve the original stop until its invalidation condition is met. Do not widen it to rescue a trade.
3. At +1R, test several management policies side-by-side: no change, partial realization, break-even stop, and a closed-15M structural trail.
4. For Flow 3/4, test a TP1 partial plus a runner to TP2.
5. For Flow 2/4, test TP1-first management and a smaller runner only when further follow-through persists.
6. For Flow 1/4, do not auto-reject the setup; require follow-through before add-on and test smaller total risk / TP1-first handling.
7. Do not promote any of these policies until the exact 1M path is replayed with intrabar ordering, costs, spread, and slippage assumptions.

## 6. Current best working hypothesis

**Sweep → Reclaim → small early starter → 15M follow-through → conditional 25%/38.2% pullback add-on → +1R risk-management review → Flow-scaled TP1/TP2 exit.**

Why this is preferred:
- It preserves the fast TP2 cases on 27 Nov and 16 Dec rather than waiting for a deep pullback.
- It avoids adding exposure to the 09 Dec failure, which lacked the saved 15M confirmation.
- It uses Flow as an exit/position-quality modifier rather than a single all-or-nothing signal gate.
- It does not impose a Daily/4H trend veto that would have excluded selected counter-trend reversals.

## 7. Required next tests before any Engine change

1. Validate the exact follow-through field's calculation and timestamp ordering; prove it uses only data available at the time of confirmation.
2. Run a paired, same-seven-case test: early-only vs pullback-25 vs pullback-38.2 vs pullback-50 vs hybrid. Keep setup identity and original stop/target constant.
3. Simulate starter/add-on sizes as a parameter sweep rather than hand-picking a percentage.
4. Reconstruct 1M price paths after first +1R to test partial TP, break-even, and structural-trail alternatives. Current summary MFE/MAE is insufficient to prove the best stop movement.
5. Reconcile JSON and CSV outcomes, preserve same-candle ambiguity, and report missed-before-entry separately from true losses.
6. Add fees, spread, slippage, and order-fill limitations before quoting net PnL or win rate.

## 8. Data and execution limitations

- Latest saved Replay snapshot ends at 2026-12-25 11:47:16.479 UTC.
- The selected report has zero verified exchange fills. Entry is a conservative estimated OHLC proxy and outcomes are closed-1M touch proxies.
- Spread, fees, slippage, queue position, partial fills, and intrabar event ordering are not fully modeled.
- The seven setups are a curated research cohort; no performance claim can be generalized to the whole market.
- This report does not update local Windows software. A GitHub report commit does not change the local Binance 1.0 tool.
- No Decision Engine V2.0.2, live authority, Entry, SL, or TP behavior is modified by this research.

## References

- [Selected 7 setup chart](BTCUSDT_SELECTED_ENTRY_CHART.svg)
- [Latest Replay JSON](BTCUSDT_LATEST_REPLAY.json)
- [Latest Replay CSV](BTCUSDT_LATEST_REPLAY.csv)
