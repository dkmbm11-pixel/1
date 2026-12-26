# BTCUSDT — General Top/Bottom Recognition System v0.2

- Research only; built from the existing Selected-7 Replay snapshot.
- Market: Binance USD-M Futures BTCUSDT.
- Tested target events: 2026-12-05 LONG bottom, 2026-12-10 SHORT top, 2026-12-16 LONG bottom.
- Source chart: `BTCUSDT_TOP_BOTTOM_7_SETUP.html`
- Source schema: `SELECTED_7_USDM_1M_OHLC_PATH_EXPORT_1.1`
- Source Replay engine snapshot: Binance Decision Engine V2.0.2; this document does not modify it.
- No-lookahead policy: a state can only be emitted after its source candle is closed; Entry is the next eligible candle / observed pullback touch, never the signal candle's intrabar hindsight.

## 1. Objective

Do not require every top or bottom to have the same candle pattern. Detect the common process underneath different shapes:

1. **Location:** price reaches a meaningful prior swing / liquidity reference, measured relative to recent volatility rather than a fixed USD distance.
2. **Failure:** price probes beyond that reference or attempts continuation, but cannot sustain the break; reclaim / rejection is confirmed by a closed candle.
3. **Control shift:** the opposite side demonstrates acceptance, through a closed-candle move beyond a local structure edge or a directional follow-through close.
4. **Executable trigger:** a later closed candle or pullback gives a measurable Entry and a structural invalidation level.
5. **Management:** evaluate MAE/MFE, TP1, runner TP2 and whether an early Stop adjustment would prematurely remove the runner.

These are states, not one rigid pattern. A sweep is one possible failure signature, not a mandatory shape for every future reversal. A retest failure, failed breakout, V-turn or range-distribution process may enter through the same Failure / Control-Shift interface.

## 2. Proposed state machine

| State | Minimum evidence | What the system may say |
|---|---|---|
| S0 — Location Watch | Price is at a prior swing/liquidity zone; distance normalized by ATR / recent swing range | Potential top/bottom zone; no trade |
| S1 — Failure Candidate | Sweep-and-reclaim, failed breakout, failed retest, or exhaustion + rejection on closed data | Early candidate; direction is provisional |
| S2 — Control Shift | Closed candle accepts beyond a local structure boundary or a follow-through candle closes beyond the candidate edge | Structural candidate; invalidate if reclaimed the wrong way |
| S3 — Entry Ready | Next-candle execution or a defined pullback retest is actually touched; Stop is beyond the structural invalidation | Simulated Entry with explicit R |
| S4 — Manage | TP1 / runner / invalidation evaluated from subsequent OHLC without assuming intrabar order | Trade outcome and MAE/MFE |

**Important:** Flow, OI, Funding and Top Trader are contextual evidence / confidence modifiers. They must not veto a clean price structure by themselves, nor can one metric independently declare a top or bottom. Existing agreed data groups remain the source: price structure, OI/OI Delta, Funding, Spot/Futures CVD proxy, Taker Delta and Top Trader. Do not add new indicators for this v0.1.

## 3. No-lookahead rules

- Use only fully closed candles to create S1/S2.
- Store the exact timestamp when each state first becomes knowable.
- If S2 requires a later 15M close, the system cannot label the earlier wick as a confirmed reversal.
- Entry is the next eligible price touch after S3, not the signal candle close unless the replay explicitly models that execution.
- Stop / TP are frozen at Entry for the baseline comparison.
- If one OHLC candle touches both Stop and target, mark outcome ambiguous or apply a declared conservative intrabar rule.
- Do not move Stop to breakeven automatically after TP1. Compare runner policies separately.
- Normalize distances by ATR / initial risk (R); do not use one fixed USD threshold across all price regimes.

## 4. Three requested case tests

All timestamps below are UTC. The event / candidate / follow-through timestamps and OHLC are from the Selected-7 1M path export and its paired 15M Replay analysis.

| Date / target | Event → candidate | Pattern label in source | Control-shift evidence | Selected Entry | Baseline result |
|---|---|---|---|---:|---|
| 05 Dec — bottom / LONG | 13:29 → 13:44 | Bullish Spring-Reclaim | Candidate 15M close 42,283.9; next follow-through close 43,083.4, above candidate high 42,430 | 42,427.39 | No TP1 or SL within 8h; MFE about 2.10R, MAE about 0.459R |
| 10 Dec — top / SHORT | 20:29 → 20:44 | Bearish UTAD-Reclaim | Candidate 15M close 47,408.4; next follow-through close 47,312.7, below candidate low 47,380 | 47,385.39 | TP1 46,815.10 then TP2 46,598.99; MAE about 0.628R |
| 16 Dec — bottom / LONG | 18:29 → 18:44 | Bullish Spring-Reclaim | Candidate 15M close 42,992.8; next follow-through close 43,385.7, above candidate high 43,019.7 | 43,028.97 | TP1 44,431 then TP2 44,989.26; no post-entry adverse close below Entry in the inspected path |

### Candidate-level checks

- 05 Dec: event 1M sweep low 41,420 and reclaim close 41,921.3; the source reference level was 41,714.2. The candidate 15M candle then closed above the preceding local 1M highs. The follow-through close was above the candidate high. This is a valid bottom candidate under the staged process, but it did not reach TP1 inside the 8h path. Do not label it a full TP winner.
- 10 Dec: event 1M high 47,590 and reclaim close 47,445.2; source reference level 47,578.3. The candidate candle itself did not close below the preceding 3-minute low, so a strict immediate 1M micro-break is not a universal requirement. The next 15M follow-through close below 47,380 supplied the later control-shift confirmation. The selected Entry was earlier and the path subsequently reached TP2.
- 16 Dec: event 1M low 42,488.8 and reclaim close 42,678.4; source reference level 42,522. The candidate 15M close 42,992.8 exceeded the preceding local 1M highs; follow-through then closed above the candidate high. This is the cleanest of these three on the selected price-structure sequence.

## 5. What the three tests do and do not prove

**Conditional detection result:** 3/3 selected historical cases can be described by the same staged framework without requiring identical candle shapes. The LONG cases use Spring-Reclaim; the SHORT case uses UTAD-Reclaim. All three had a subsequent 15M directional follow-through beyond the candidate edge.

**This is not a 100% accuracy result.** These three dates were selected because they were already known successful / intended reversal setups. They are positive examples, not a blind sample. They do not measure false positives, missed reversals, or precision. The 05 Dec trade also did not reach TP1 in its 8h horizon, despite the reversal candidate and positive MFE.

To claim accuracy, the next validation set must include:
- all candidate tops/bottoms emitted in the same date range, including failed candidates;
- nearby non-reversal controls where price reached a similar location but continued the old trend;
- periods with no selected setup, so missed tops/bottoms can be measured;
- walk-forward dates not used to define thresholds.

Report precision, recall, false-alert rate, lead time to local extreme, MAE, MFE, TP1/TP2 rate and ambiguous OHLC rate separately. Keep the sample-size warning visible.


## 6. Rechecked 1M execution-path measurements

The 480 post-Entry 1M candles embedded in the Selected-7 chart were independently re-read for these three cases. Times are UTC; target/stop outcomes are first OHLC touches, not verified exchange fills.

| Case | Entry / SL | TP1 first touch | TP2 first touch | SL touch | MAE | MFE |
|---|---:|---|---|---|---:|---:|
| 05 Dec LONG | 42,427.39 / 41,204.76 | Not reached | Not reached | No | 0.4585R | 2.1036R |
| 10 Dec SHORT | 47,385.39 / 47,624.51 | 11 Dec 00:26:59.999 | 11 Dec 03:01:59.999 | No | 0.6278R | 4.2836R |
| 16 Dec LONG | 43,028.97 / 42,434.54 | 17 Dec 00:35:59.999 | 17 Dec 01:37:59.999 | No | 0.0000R adverse (the lowest wick remained above Entry) | 3.9364R |

The 05 Dec 8h path reached a maximum high of 44,999.3, below TP1 at 45,399.9; it is a detected reversal candidate with favorable excursion, but not a TP1 trade. The 10 Dec and 16 Dec paths touched TP2 after TP1. These distinctions must remain separate in system scoring: detecting a turning area is not the same as producing a completed profitable trade.

### 6.1 System output contract (research prototype)

Every candidate should emit an auditable record rather than one opaque score:

- location_state: WATCH / NOT_IN_ZONE, with reference level, swing source and volatility-normalized distance.
- failure_type: SWEEP_RECLAIM / FAILED_BREAKOUT / FAILED_RETEST / EXHAUSTION_REJECTION / NONE.
- failure_time: first timestamp the closed-candle evidence is knowable.
- control_shift_state: UNCONFIRMED / CONFIRMED, with timeframe, broken structure edge and close timestamp.
- entry_state: NOT_READY / NEXT_BAR_ENTRY / PULLBACK_TOUCHED / EXPIRED.
- invalidation_price: structural failure boundary, frozen at entry.
- context_snapshot: existing OI/OI Delta, Funding, Spot/Futures CVD proxy, Taker Delta and Top Trader values as-of the decision timestamp. Context modifies confidence; it cannot independently create or veto a price-structure event.
- outcome: MAE, MFE, TP1/TP2/Stop first-touch times, ambiguous OHLC status and bars-to-event/entry.

### 6.2 Adaptation without a single rigid pattern

The common detector is the state sequence Location → Failure → Control Shift → Entry → Management. The failure_type is a branch, not a mandatory checklist: a candidate may use a sweep-reclaim, failed breakout, failed retest or exhaustion/rejection. The control-shift test must be defined relative to the local structure edge for that branch; do not require every reversal to print the same lower-high / higher-low or immediate 1M break.

Use a two-speed output:
- Early candidate: location + one closed-candle failure signature. It warns that a reversal may be forming; it is not automatically an Entry.
- Confirmed candidate: failure plus a closed-candle control shift. Entry is only issued on the next eligible bar or an actually touched pullback zone.
- Expired / invalidated: price closes back through the structural invalidation boundary, or the opportunity moves beyond the defined entry zone.

Thresholds should be normalized by ATR / local swing range and calibrated only on training dates. Do not tune each case independently.

## 7. Current conclusion

The common method is **Location → Failure → Control Shift → Executable Trigger → Management**, not “every top must form a lower high” or “every bottom must form a Spring.” The three requested cases support this as a useful research architecture, but not yet as a validated strategy or replacement for Engine V2.0.2.

No Engine, live signal authority, selected setup ID, Entry, Stop or TP was changed. This file records a research framework and retrospective case audit only. Version 0.2 adds a clearer output contract and rechecked 1M path measurements; it is not a production detector.
