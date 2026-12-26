# BTCUSDT — General Top/Bottom Recognition System v0.11

- Research only; built from the existing Selected-7 Replay snapshot.
- Market: Binance USD-M Futures BTCUSDT.
- Selected-7 execution-path cases: 2026-12-05 LONG bottom, later 47.4k SHORT setup (2026-12-10 UTC / 2026-12-11 Vietnam time), 2026-12-16 LONG bottom.\n- Separate 10 Dec Vietnam-local top audit: 51,104.4 USD at 2026-12-09 17:11 UTC / 2026-12-10 00:11 ICT; source: `BTCUSDT_51K_REVERSAL_AUDIT.html`.
- Source chart: `BTCUSDT_TOP_BOTTOM_7_SETUP.html`
- Shadow detector: `top_bottom_detector_shadow.py`; first connected as a diagnostic-only module in Decision Engine V2.0.3, with failed-breakout/reclaim in V2.0.4 and two-candle exhaustion-rejection in V2.0.5.
- Source schema: `SELECTED_7_USDM_1M_OHLC_PATH_EXPORT_1.1`
- Original Selected-7 source Replay snapshot: Binance Decision Engine V2.0.2. Sections 8–9 document the later V2.0.4–V2.0.5 diagnostic-only integration; original Entry authority is unchanged.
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

## 4. Three Selected-7 execution-path cases (separate from the 51k top audit)

All timestamps below are UTC. The event / candidate / follow-through timestamps and OHLC are from the Selected-7 1M path export and its paired 15M Replay analysis.

| Date / target | Event → candidate | Pattern label in source | Control-shift evidence | Selected Entry | Baseline result |
|---|---|---|---|---:|---|
| 05 Dec — bottom / LONG | 13:29 → 13:44 | Bullish Spring-Reclaim | Candidate 15M close 42,283.9; next follow-through close 43,083.4, above candidate high 42,430 | 42,427.39 | No TP1 or SL within 8h; MFE about 2.10R, MAE about 0.459R |
| Later 47.4k SHORT (10 Dec UTC / 11 Dec ICT) | 20:29 → 20:44 UTC | Bearish UTAD-Reclaim | Candidate 15M close 47,408.4; next follow-through close 47,312.7, below candidate low 47,380 | 47,385.39 | TP1 46,815.10 then TP2 46,598.99; MAE about 0.628R |
| 16 Dec — bottom / LONG | 18:29 → 18:44 | Bullish Spring-Reclaim | Candidate 15M close 42,992.8; next follow-through close 43,385.7, above candidate high 43,019.7 | 43,028.97 | TP1 44,431 then TP2 44,989.26; no post-entry adverse close below Entry in the inspected path |

### Candidate-level checks

- 05 Dec: event 1M sweep low 41,420 and reclaim close 41,921.3; the source reference level was 41,714.2. The candidate 15M candle then closed above the preceding local 1M highs. The follow-through close was above the candidate high. This is a valid bottom candidate under the staged process, but it did not reach TP1 inside the 8h path. Do not label it a full TP winner.
- Later 47.4k SHORT: event 1M high 47,590 and reclaim close 47,445.2; source reference level 47,578.3. This is a separate lower-price continuation/reversal setup after the 51k peak, not the 51k top itself. The candidate candle itself did not close below the preceding 3-minute low, so a strict immediate 1M micro-break is not a universal requirement. The next 15M follow-through close below 47,380 supplied the later control-shift confirmation. The selected Entry was earlier and the path subsequently reached TP2.
- 16 Dec: event 1M low 42,488.8 and reclaim close 42,678.4; source reference level 42,522. The candidate 15M close 42,992.8 exceeded the preceding local 1M highs; follow-through then closed above the candidate high. This is the cleanest of these three on the selected price-structure sequence.

## 4.1 Corrected audit — 10 Dec Vietnam-local peak near 51k

The 10 Dec top intended in this review is the **51,104.4 USD** 1M high, recorded at **2026-12-09 17:11 UTC = 2026-12-10 00:11 ICT (Vietnam time)**. The 47,385.39 SHORT in the Selected-7 chart is a separate later setup: its listed 20:44 UTC Entry is 2026-12-11 03:44 ICT, not the 51k top.

Source: `BTCUSDT_51K_REVERSAL_AUDIT.html`; Binance USD-M Futures 1M public klines, 900/900 candles present from 2026-12-09 12:00 to 2026-12-10 03:00 UTC.

| Local time (ICT, 10 Dec) | Evidence | Research interpretation |
|---|---|---|
| 00:11 | Primary 1M high 51,104.4 | Actual top reference; cannot be labelled confirmed in real time merely because it later becomes the maximum |
| 00:16 | Lower high 51,008.9 | First evidence of failure below the primary high |
| 00:18 close → 00:19 next open | 1M close 50,817.2 below prior 1M low 50,916.9; Entry 50,817.3 | Candidate A: first executable post-top breakdown, about 8 minutes after the high |
| 00:34 | TP1 50,384.6 | Candidate A reaches 1R |
| 01:55 | Retest high 51,069.8, still below 51,104.4 | Important adverse retest; candidate A MAE 0.584R and fixed Stop 51,250 was not touched |
| 01:57 close → 01:58 next open | 1M close 50,834.5 below prior 1M low 50,865.8; Entry 50,834.4 | Candidate B: second-peak retest failure |
| 02:03 / 02:05 | Candidate B TP1 50,418.8 / TP2 50,003.1; candidate A TP2 49,951.9 at 02:05 | Both research candidates reached TP2 under the audit's fixed-Stop test |

Both A and B are **post-top reversal entries**, not exact-top calls. Candidate A's MAE/MFE were 0.584R / 4.879R; candidate B's were 0.160R / 5.121R. Both used the same diagnostic Stop at 51,250. These are OHLC path tests, not exchange fills, and do not include fees, spread, slippage or queue position.

Crucially, the 15M Replay rows in the same audit show `WAIT_NO_VALID_ENTRY`: at 00:44 ICT it was only in `SWEEP_RECLAIM_WATCH`; at 01:44 ICT it was marked `STALE_REVERSAL_EVENT` and waiting for a retest/trigger; at 01:59 ICT the early/confirmed candidates were invalidated. Therefore:

- **Existing 15M Engine result:** did not issue a valid Entry around the 51k top in this audit.
- **1M research branch:** identifies an executable post-top breakdown 8 minutes after the peak, and a second retest-failure entry later.
- **What is not proven:** exact-peak prediction, general top-detection accuracy, false-positive rate, or that the 1M diagnostic rule is ready for production.

The 51k audit must be scored as a separate top-recognition case. Do not use the later 47.4k SHORT outcome as the result for the 51k top.
 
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
| Later 47.4k SHORT (Entry 47,385.39) | 47,385.39 / 47,624.51 | 11 Dec 00:26:59.999 UTC | 11 Dec 03:01:59.999 UTC | No | 0.6278R | 4.2836R |
| 16 Dec LONG | 43,028.97 / 42,434.54 | 17 Dec 00:35:59.999 | 17 Dec 01:37:59.999 | No | 0.0000R adverse (the lowest wick remained above Entry) | 3.9364R |

The 05 Dec 8h path reached a maximum high of 44,999.3, below TP1 at 45,399.9; it is a detected reversal candidate with favorable excursion, but not a TP1 trade. The later 47.4k SHORT (dated 10 Dec UTC / 11 Dec ICT) and 16 Dec paths touched TP2 after TP1. The 47.4k case must not be counted as evidence that the 51k peak was detected. These distinctions must remain separate in system scoring: detecting a turning area is not the same as producing a completed profitable trade.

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

## 7. Improvement — 1M micro-break + closed-15M acceptance (shadow only)

### 7.1 Why the 51k top was missed by the current 15M lane

The existing V2.0.2 reversal lane did identify a bearish UTAD/Sweep-Reclaim event, but its follow-through test uses the low of the full 15M event candle as the SHORT trigger.

| Time UTC | As-of evidence | Existing / shadow interpretation |
|---|---|---|
| 09 Dec 17:14:59 | 15M O/H/L/C = 50,660.0 / 51,104.4 / 50,590.7 / 50,938.4; event type `BEARISH_UTAD_RECLAIM`; state `SWEEP_RECLAIM_WATCH` | The top event was recognized; 15M event-candle low 50,590.7 became the old follow-through edge. |
| 09 Dec 17:18 close | 1M close 50,817.2 below immediately prior 1M low 50,916.9 by 99.7 | New shadow branch records an early micro-break and freezes 50,916.9 as the micro-edge. |
| 09 Dec 17:29:59 | 15M close 50,651.0, below the new edge 50,916.9 but still 60.3 above the old event-candle low 50,590.7; Flow 3/4 bearish | New branch confirms on the first closed 15M acceptance; the existing event-candle-low trigger remains unbroken, explaining its `WAIT_NO_VALID_ENTRY`. |

All times above are UTC; add seven hours for Vietnam time. The 1M peak itself was 51,104.4 at 17:11 UTC on 09 Dec (00:11 ICT on 10 Dec). The proposed branch would therefore create an early warning at the 17:18 1M close and a confirmed state only after the 17:29 15M close. A confirmed Entry is not backdated: it is eligible no earlier than the next 1M open after that 15M close. The exact next-minute open and its TP/SL outcome still need to be recomputed from the complete raw 1M path.

### 7.2 The false-break control and the pending lane

The same acceptance rule must reject a break that quickly fails:

| Case | First 1M break | Subsequent evidence | New shadow state |
|---|---|---|---|
| 09 Dec SHORT near 48.5k | 1M close below candidate edge 48,504 at 11:19 UTC | 1M reclaim at 11:23; first 15M close 11:29 at 48,669.4, still above the edge and about 0.844R adverse against the saved Entry/Stop plan | `DEFENSIVE_REVIEW`; no confirmed reversal Entry |
| 05 Dec LONG | Candidate edge 42,430 later broken on 1M | First 15M close was not accepted and was only 0.151R adverse; second 15M close at +30m accepted | `PENDING_15M_ACCEPTANCE`, then `CONFIRMED` |
| 27 Nov SHORT | Candidate edge 61,670 later broken on 1M | First 15M close was not accepted but was 0.064R favourable; second close at +30m accepted | `PENDING_15M_ACCEPTANCE`, then `CONFIRMED` |

The first post-candidate 15M close must not be a universal hard gate: the 27 Nov and 05 Dec cases show why a modest first-bar non-acceptance may remain pending. Conversely, the 09 Dec failure shows why a quick 1M break alone is not enough. The 0.75R adverse threshold in the prototype is a provisional defensive-review threshold taken from this diagnostic comparison; it is not statistically calibrated and must not become an automatic live exit or veto.

### 7.3 Updated staged detector

1. **Location / event arm:** accept an existing as-of 15M Sweep-Reclaim / failed-breakout event and freeze its event extreme. This module does not invent an event from future pivot labels.
2. **Early micro-break:** after the event, a fully closed 1M candle closes beyond the immediately prior 1M low (SHORT) or high (LONG), or beyond an already frozen candidate edge. This is an alert/candidate, not an Entry.
3. **15M acceptance:** require a later fully closed 15M close beyond that frozen micro-edge. If the first 15M close does not accept but adverse R remains below the provisional 0.75R review band, allow one more 15M close. A materially adverse non-acceptance becomes `DEFENSIVE_REVIEW`; two non-accepting closes expire the candidate.
4. **Confirmed Entry:** only the next eligible 1M open after the 15M acceptance. Do not backdate an Entry to the earlier 1M break or use the same 1M candle's intrabar hindsight.
5. **Episode control:** one primary position per campaign/episode. The 18:57 UTC second-peak signal B occurred while A's position was still active in the same falling leg; classify B as a retest/management observation, not a second independent full-risk trade. Re-entry is allowed only after the prior attempt has ended and a distinct new episode is formed.
6. **Context:** Flow/OI/Funding/Top Trader remain confidence and management context, not hard gates. At the first 51k 15M acceptance, Flow was 3/4 bearish; this supports the candidate but does not create it.
7. **Risk:** retain the original plan's frozen invalidation for shadow comparison. Do not promote the diagnostic 51,250 stop or a new ATR buffer as a universal stop until a broader sensitivity test is complete.

### 7.4 Broader audit context

The current Replay JSON's retrospective Major-extreme audit records 10 confirmed 4H Major pivots and 82 reversal candidates; 3 candidates are within the audit's provisional 24h / 1 ATR matching rule (30% pivot coverage; 3.66% candidate-to-near-pivot match rate). This is a location-coverage diagnostic, not a precision or win-rate statistic. The 51k case has no near-pivot candidate under that rule; its nearest prior directional candidate is materially distant and stopped before TP1. The 4H pivot label is timestamped at the 4H bar close, whereas the separate 1M audit identifies the actual wick high at 17:11 UTC; do not treat those timestamps as the same instant.

The fixed seven-case candidate-edge audit remains the useful small control set: 6/7 cases received 15M acceptance on the first or second post-candidate close; 09 Dec was the sole case without acceptance before Stop. The sample is selected and small, so these observations justify a shadow test, not a claimed accuracy rate.

### 7.5 Prototype and verification status

- Added `top_bottom_detector_shadow.py`: a standalone state observer with LONG/SHORT symmetry, frozen micro-edge, closed-bar/server-time checks, duplicate/out-of-order checks, missing-minute detection, pending/defensive/expiry states and one-active-episode guard.
- Deterministic self-tests cover the 51k micro-break/15M acceptance sequence, the 09 Dec reclaim failure, the 05 Dec pending-then-accept sequence, the LONG mirror, duplicate-episode prevention and data-integrity guards. These are state-machine tests using known audit milestones, not a full historical scan.
- GitHub Actions validation: **PASS** on commit `f5e0b96f40d0826186a8ccad80d0fcf89bf9cf15`; Python 3.12 compile succeeded and all 7 deterministic self-tests passed: 51k early break/acceptance, 09 Dec false-break/reclaim, 05 Dec pending/acceptance, LONG mirror, duplicate episode guard, 1M data-integrity guard, and missing-15M guard. [Run #51877266015](https://github.com/dkmbm11-pixel/1/actions/runs/51877266015).
- At the initial prototype stage it was standalone. As of Engine V2.0.4, the module is imported by `binance_decision_engine.py` as a diagnostic-only shadow and displayed in the live/Replay watch UI; it remains outside AUTO, cannot create Entry, and does not place orders.

- Added `audit_top_bottom_shadow.py`: chronological runner that reads the private Binance Vision `klines` SQLite cache (FUTURES/BTCUSDT/1m) and the historical Replay CSV's closed 15M reversal-event rows. It seeds the immediately prior 1M candle, processes only later closed 1M bars, synchronizes closed 15M acceptance, and writes episode states/transitions plus source coverage and detected 1M gaps to JSON.
- Added `SELF_TEST_top_bottom_shadow.py`: integration fixture with a temporary SQLite archive and Replay CSV. It verifies that a 1M micro-break is timestamped at its real close and is confirmed only on the subsequent closed 15M candle.
- GitHub Actions run #3: **PASS** (commit `649efda90be7d252cc19a603f6e08a6588666076`). Both the 7 state-machine tests and the chronological SQLite/CSV integration test passed. [Run #51952454449](https://github.com/dkmbm11-pixel/1/actions/runs/51952454449). The integration test uses synthetic fixtures; it does not represent the full local archive scan.
- Local invocation (run after the local Binance Vision archive cache and Replay CSV are present):
  ```powershell
  python audit_top_bottom_shadow.py --replay-csv "binance_replay_reports\\BTCUSDT_LATEST_REPLAY.csv" --archive-db "$env:LOCALAPPDATA\\Binance 1.0\\binance_vision_cache\\binance_vision_archive.sqlite3" --start "2026-11-25T00:00:00Z" --end "2026-12-25T18:00:00Z" --output "TOP_BOTTOM_SHADOW_AUDIT.json"
  ```
- The local updater now downloads the detector, chronological audit runner and integration test as companion research files. Updater syntax/retry validation: **PASS**, [run #51952540983](https://github.com/dkmbm11-pixel/1/actions/runs/51952540983). This does not change the application engine or connect the detector to Live.
- The chronological audit has not yet been run against the user's private/local archive. Do not infer its coverage or outcome from the synthetic integration fixture.
- Still required: run the detector across the complete chronological 1M archive, generate all candidate episodes (including failed and no-trade periods), compare exact confirmed Entry/SL/TP with ambiguous OHLC rules, and report precision, recall, missed turns, lead time, MAE/MFE and false alerts.
- No Engine V2.0.2, live signal authority, official Entry, Stop or TP was changed.

---

## 8. Research conclusion from the initial Selected-7 sample

The common research framework remains **Location → Failure → Control Shift → Executable Trigger → Management**. The initial Selected-7 sample, later 47.4k SHORT and separate 51k local-time top are distinct evidence groups; a reversal candidate is not automatically a TP-winning trade.

This paragraph records the research conclusion before the code integration described below. The following sections document the subsequent V2.0.3 diagnostic integration and the V2.0.4 failed-breakout extension. The 1M/15M shadow remains diagnostic-only: it does not change Entry authority, AUTO, selected setup IDs, Stop or TP. Full local archive Replay and outcome scoring are still pending.


## 9. Engine V2.0.3 integration and V2.0.4 extension — diagnostic shadow only

The original shadow state machine was connected to Binance 1.0 Live Analysis and walk-forward Replay in V2.0.3. V2.0.4 adds failed-breakout reclaim as a second closed-15M event branch. Both versions leave the authoritative Entry resolver unchanged.

### 9.1 Live analysis input policy

- `OHLCDataProvider\` requests a separate optional 1M USD-M Futures stream (up to 180 closed candles, at least 60 candles, max lag 5 minutes).
- 15M/1H/4H/1D structure and reversal lanes remain bounded by the latest closed 15M timestamp (\`as_of_ms\`).
- The separate 1M stream is bounded by its own latest closed minute (\`minute_as_of_ms\`), which may be later than the latest 15M close. This allows an early 1M warning without exposing future 15M structure.
- If 1M is missing or stale, the base V2 analysis remains available; the shadow reports an unavailable / waiting / data-limited state rather than fabricating a signal.

### 9.2 Replay no-lookahead policy

- \`HistoricalReplayEngine.run\` advances the 1M execution-candle cursor only while \`close_time_ms <= current 15M Replay timestamp\`.
- Each 15M snapshot passes only the 1M candles available at that exact timestamp. 1M bars after the Replay timestamp are not visible to the detector.
- Replay exports the shadow status, LONG/SHORT states, event time, frozen micro-edge, 1M trigger time/close, 15M confirmation time/close and \`entry_not_before_ms\`.
- State changes are also emitted as \`TOP_BOTTOM_RECOGNITION_SHADOW\` events. These are diagnostics, not executable trades.

### 9.3 Output and authority boundary

- \`NO_RECENT_CLOSED_15M_FAILURE_EVENT\`: no recent closed-candle location/failure candidate.
- \`WAIT_1M_AFTER_EVENT\` / \`ARMED\`: an event is closed but no eligible 1M micro-break has occurred.
- \`EARLY_MICRO_BREAK\`: early warning only; not an Entry.
- \`PENDING_15M_ACCEPTANCE\`: 1M micro-break exists, but the later 15M close has not accepted the frozen edge.
- \`CONFIRMED\`: 15M acceptance is closed; the earliest eligible 1M Entry time is the next bar after \`confirmation_time_ms\`.
- \`DATA_GAP\`, \`MINUTE_STREAM_LAG\`, \`DATA_INVALID\`, \`EXPIRED\`, \`INVALIDATED\` or \`DEFENSIVE_REVIEW\`: do not infer a trigger/confirmation across missing or invalid data.

The output declares \`diagnostic_only=true\`, \`affects_candidate_eligibility=false\`, \`affects_candidate_priority=false\` and \`affects_entry_authority=false\`. The original V2 reversal, breakout, trend and single Entry/SL/TP resolver remain authoritative. This update does not activate AUTO, place orders, create a shadow-derived Entry, or change the original selected-seven trade plans.

### 9.4 Validation still required before production promotion

- Deterministic state-machine tests must prove 1M Early → later 15M Confirmed, LONG/SHORT symmetry, missing-minute rejection, minute-as-of filtering and identical authoritative \`entry_decision\` with or without the optional 1M input.
- Full Binance 1.0 regression tests passed 454/454 on 2026-12-26 (GitHub Actions run #807 and #808). Updater syntax/marker validation passed in run #10; these CI results validate repository code and fixtures, not a local Windows installation or the private historical archive.
- Re-run the selected-seven Replay with complete 1M coverage, inspect each chosen episode and its false-positive controls, then calculate next-eligible-1M Entry, structural Stop, TP1/TP2, MAE/MFE and ambiguous OHLC handling.
- The 51k audit's retrospective A/B entries are not proof that this hybrid sequence produces those same fills. Its 1M trigger and 15M confirmation timestamps must be re-evaluated with next-bar execution after the confirmation close.
- The private/local Binance Vision archive and Windows installation are not changed by GitHub CI. A local update and full Replay run are still required to validate the data available on that machine.

### 9.5 Replay episode audit and chart visibility

- Replay now groups repeated 15M rows by `(side, source 15M event timestamp)` so the same active reversal episode is counted once rather than once per candle.
- The saved summary includes unique episodes, episodes with a 1M micro-break, episodes with a later 15M confirmation, data-gap episodes, final episode-state counts and the exact 1M execution-coverage object.
- A 15M confirmation is deliberately not counted as an Entry fill or as a TP result. Execution and outcome scoring remain a separate next-stage audit.
- Chart Replay has a dedicated `TOP_BOTTOM` event category and its own overlay toggle, separate from generic `OTHER`; the Windows Replay event list also highlights these events.
- CI regression tests cover repeated-snapshot deduplication, data-gap/confirmation separation and the dedicated chart category. Live private/local archive coverage is still required before interpreting any real episode counts.
### 9.6 Failed-breakout reclaim branch (V2.0.4)

- The 15M event finder now supports a second failure branch besides same-candle sweep/reclaim: a prior closed 15M candle closes beyond a previously confirmed swing, then the next closed 15M candle rejects and closes back inside the same reference.
- The breakout attempt candle is excluded from the swing-reference calculation, so the reference must already be confirmed before the attempted break.
- The episode timestamp is the later reclaim/rejection candle close. The earlier breakout candle is retained as `breakout_attempt_time_ms`; it is not retroactively treated as the trigger or an Entry.
- LONG uses failed downside break + reclaim above the prior swing low; SHORT uses failed upside break + reclaim below the prior swing high. The existing 1M micro-break and later 15M acceptance sequence remains unchanged.
- Implemented event branches are `SWEEP_RECLAIM` (Spring / UTAD), `FAILED_BREAKOUT_RECLAIM` (distinct breakout close followed by later rejection close), and, since V2.0.5, `EXHAUSTION_REJECTION` (a fresh extreme candle followed by a distinct closed-15M rejection candle).
- Independent failed-retest remains unimplemented; it needs its own closed-candle definition and false-positive controls.
### 9.7 Version, validation and deployment state

- Decision Engine source version: `2.0.5`.
- Main application loads optional closed 1M candles for Live Analysis and consumes 1M candles causally in Replay. Replay exports both the extreme-candle timestamp and the later rejection-event timestamp, as well as 1M trigger, later 15M confirmation, micro-edge, data-gap state and 1M coverage.
- Full Binance 1.0 regression: **458/458 PASS** in GitHub Actions run #820 on 2026-12-26. The four additional tests cover SHORT exhaustion, LONG exhaustion, the exact 51k 15M OHLC precedence fixture, and exhaustion → 1M micro-break → later 15M acceptance.
- Updater and 51k updater validation passed in GitHub Actions runs #15 and #17. The updater and startup bootstrap now require Engine `2.0.5`.
- CI validates code and deterministic fixtures only. It does not access the private/local Binance Vision SQLite archive or update the user's Windows installation.
- The saved latest Selected-7 Replay/CSV/JSON is still the earlier V2.0.4 result set; V2.0.5 must be installed locally and replayed against the local 1M archive before claiming market replay effectiveness.
- No live AUTO, order execution, shadow-derived Entry, or authoritative Entry/SL/TP path is changed.


### 9.8 V2.0.5 two-candle exhaustion-rejection branch — diagnostic only

The selected 51k audit showed a concrete weakness in the earlier shadow: a 15M UTAD/reclaim event could trigger and confirm too early, then be invalidated when price printed the final high. A second event could then be frozen around a later lower-high candle rather than the actual extreme. V2.0.5 adds a separate exhaustion-rejection branch so the final extreme can be retained without backdating a signal.

**SHORT / top sequence**

1. A fully closed 15M candle makes a fresh high beyond the preceding rolling 8-bar high by an adaptive threshold of at least 2.5% of 15M ATR or 0.005% of price.
2. That extreme candle must show an upper exhaustion wick of at least 20% of its full range and at least 8% of ATR; its close cannot be pinned too near the high.
3. A distinct later closed 15M candle must form a lower high, close directionally below the extreme candle close by at least half the adaptive threshold, have a meaningful bearish body (at least 45% of its own range and 10% ATR), and close in the lower 35% of its range.
4. Only when that later rejection candle closes is `BEARISH_EXHAUSTION_REJECTION` emitted. The prior extreme candle's close timestamp is retained separately as `extreme_candle_time_ms`; the event timestamp is the later rejection close.

**LONG / bottom sequence** mirrors the same conditions: a fresh low, lower exhaustion wick, then a distinct higher-low rejection candle with a strong bullish close. It emits `BULLISH_EXHAUSTION_REJECTION` only after that second candle is closed.

**False-positive protection and execution sequence**

- If the extreme candle itself already qualifies as a valid same-candle Spring/UTAD sweep-reclaim against a prior confirmed pivot, do not relabel its following candle as a separate exhaustion event.
- Exhaustion is evaluated before the single-candle sweep/reclaim and failed-breakout branches so the later lower-high/higher-low candle cannot steal the earlier extreme as the frozen top/bottom. The explicit overlap guard preserves an already-valid Spring/UTAD event.
- Once emitted, exhaustion uses the existing shadow sequence unchanged: subsequent closed 1M micro-break → later closed 15M acceptance → earliest theoretical eligibility is the next 1M candle after that confirmation close. A 1M break alone remains an early warning, not an Entry.
- Missing/out-of-order minutes, stale streams, invalid bars and 15M gaps remain fail-closed. No trigger or confirmation is inferred across a gap.

**Tests and limitations**

- CI run #820 passed **458/458** regression tests. New fixtures include the 51,104.4 peak followed by the 51,008.9 lower-high rejection candle. The fixture asserts that the event keeps the earlier 51,104.4 extreme while the event timestamp remains the later closed rejection candle.
- This exact OHLC fixture validates branch ordering and no-backdating; it is not a full historical 1M re-run of the real 51k market path.
- A separate offline spot-check applied the V2.0.5 15M exhaustion predicates to the already-published Replay CSV (15M OHLC only): the 17:14:59.999 UTC candle contains the 51,104.4 high but does not yet emit the new exhaustion event; after the next 15M rejection candle closes at 17:29:59.999 UTC, the rule identifies `BEARISH_EXHAUSTION_REJECTION`, freezes `event_extreme=51,104.4`, and retains `extreme_candle_time_ms=17:14:59.999 UTC`. This is a bounded 15M condition check, not a full V2.0.5 HistoricalReplayEngine run or a validated 1M Entry/confirmation path.
- The current saved 51k HTML A/B entries remain retrospective 1M path hypotheses. They are not generated by V2.0.5 and are not verified fills.
- Full local Selected-7 Replay and the 51k minute-by-minute audit under V2.0.5 are still required. The local Binance Vision archive is not accessible to GitHub CI.
- This V2.0.5 addition remains research/diagnostic only: no Entry, Stop, TP, candidate eligibility, candidate priority, AUTO or live order authority is changed.
