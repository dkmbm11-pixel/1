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


---

# Addendum 0.2 — Selected 7: Follow-through, entry depth and +1R audit

- Updated: 2026-12-25
- Source JSON SHA: `621116ea6bdb74943f06dff78eef7aa78c7c3a5b`
- Source CSV SHA: `aa4c270d039a6ac9fc4db8e9b4f928da975d0344`
- Scope remains the same seven setup IDs in Section 1. No other candidate is included in the analysis below.

## A. Follow-through is now precisely defined

The saved Replay research uses this no-lookahead confirmation rule:

- LONG: a later, closed 15M candle must close strictly above the candidate 15M candle high.
- SHORT: a later, closed 15M candle must close strictly below the candidate 15M candle low.
- The candidate candle itself cannot confirm.

On the seven selected setups:
- 6/7 received this follow-through confirmation.
- Confirmation was 15 minutes later in four cases and 30 minutes later in two cases.
- 2026-12-09 SHORT was the only one without confirmation.

The six confirmed cases all reached the +1R barrier before the -1R barrier in the saved 1M path summary. The unconfirmed 2026-12-09 SHORT reached Stop first, with only 0.2702R maximum favourable progress before Stop. This is a strong selected-sample association, not yet proof that confirmation alone causes better expectancy.

## B. Pullback coverage across the same seven setups

The delayed-entry engine is explicitly defined as:
- wait for a later closed 15M close beyond the candidate extreme;
- calculate dynamic pullback retracement from the sweep extreme to the best favourable extreme known before each current 1M candle;
- only permit the current 1M candle to touch a level already calculated before that candle;
- do not enter if TP1 or Stop occurred before the pullback entry.

| Entry variant | Entry touch | TP1 reached after entry | Unresolved after entry | TP1 before Entry | No 15M confirmation | Median delay | Median planned TP1 R:R |
|---|---:|---:|---:|---:|---:|---:|---:|
| Pullback 25% | 6/7 | 5 | 1 | 0 | 1 | 44m | 1.3022 |
| Pullback 38.2% | 5/7 | 4 | 1 | 1 | 1 | 46m | 2.0534 |
| Pullback 50% | 4/7 | 3 | 1 | 2 | 1 | 46.5m | 2.2662 |

The TP1 outcome counts above refer to the delayed-entry audit's saved TP1 touch classification; they are not claims that a delayed entry also reached TP2. The audit does not establish a verified exchange fill.

### Per-setup result

| Setup | Flow | Pullback 25% | Pullback 38.2% | Pullback 50% | Original early plan |
|---|---:|---|---|---|---|
| 27 Nov SHORT | 3/4 | TP1; 2.79R | TP1; 2.66R | TP1 before Entry | TP2 |
| 30 Nov 04:14 SHORT | 2/4 | TP1; 3.08R | TP1; 3.82R | TP1; 4.75R | TP1 only |
| 30 Nov 13:44 SHORT | 2/4 | TP1; 0.94R | TP1; 1.33R | TP1; 1.84R | TP1 only |
| 05 Dec LONG | 1/4 | unresolved; 1.01R | unresolved; 1.39R | unresolved; 1.87R | no TP1/Stop within 8h |
| 09 Dec SHORT | 1/4 | no confirmation | no confirmation | no confirmation | Stop before TP1 |
| 10 Dec SHORT | 3/4 | TP1; 1.59R | TP1; 2.05R | TP1; 2.66R | TP2 |
| 16 Dec LONG | 3/4 | TP1 after 247m; 0.43R | TP1 before Entry | TP1 before Entry | TP2 |

### Interpretation

1. **Do not make Pullback 50% the only Entry method.** It missed the earlier TP1 in two strong original setups: 27 Nov SHORT and 16 Dec LONG, both of which reached TP2 under the original early-entry proxy.
2. **Pullback 25% maximizes coverage in this sample**, touching all six confirmed setups, but can produce a poor remaining R:R when price has already travelled: 0.94R on 30 Nov 13:44 and 0.43R on 16 Dec.
3. **Pullback 38.2% and 50% improve planned R:R in some slower SHORT episodes**, especially 30 Nov 04:14, but their lower coverage and missed-before-entry cases matter.
4. **Use a minimum remaining TP1 R:R check for any delayed add-on.** A 1.5R floor is a proposed research threshold, not a validated optimum. It would reject delayed 25% entries on 30 Nov 13:44, 05 Dec, and 16 Dec; it would also reject 38.2% on 30 Nov 13:44 and 05 Dec.
5. **10 Dec is a warning against judging variants solely by the TP1 label.** The original early plan reached TP2, while all three delayed-depth audits are classified TP1. The delayed-entry study's TP1 classification is not a like-for-like proof of TP2 continuation.

The current `hybrid_entry_comparison` is a paired comparison of an early-entry scenario against a delayed-entry scenario for the same setup. It does **not** simulate a combined position with a starter filled early and a separately sized add-on filled later. Therefore the proposed split-position Hybrid has not yet been backtested.

## C. +1R timing and what can safely be concluded

| Setup | First +1R barrier | Time from candidate | Original outcome |
|---|---|---:|---|
| 27 Nov SHORT | 14:30 UTC | 346m | TP2 |
| 30 Nov 04:14 SHORT | 06:16 UTC | 122m | TP1 only |
| 30 Nov 13:44 SHORT | 15:30 UTC | 106m | TP1 only |
| 05 Dec LONG | 14:23 UTC | 39m | No TP1/Stop within 8h |
| 09 Dec SHORT | -1R/Stop first | 16m | Stop before TP1 |
| 10 Dec SHORT | 22:42 UTC | 118m | TP2 |
| 16 Dec LONG | 19:07 UTC | 23m | TP2 |

Six of seven selected paths reached +1R first; the single failure reached Stop first. Time-to-+1R among the six ranges from 23 minutes to 346 minutes (median 112 minutes). This makes +1R a useful management checkpoint, but not a fixed time-stop.

Important limitation: the published selected-case JSON stores fixed-horizon MFE/MAE and first-barrier summaries, not the complete timestamped 1M OHLC sequence after +1R. The exported CSV is 15M OHLC, not the full 1M path. Therefore the present files cannot prove whether moving Stop to breakeven at +1R, taking 25%/50% profit there, or trailing a 15M swing would have improved realized R. Do not adopt automatic breakeven or partial-take rules from these summaries alone.

## D. Best interim decision matrix from these seven cases

This is the strongest working hypothesis to test next, not a live-authority rule:

| As-of Flow | Entry handling to test | Exit expectation to test |
|---|---|---|
| 3/4 supports | Preserve an early Entry opportunity; do not wait exclusively for a deep pullback. A later add-on is allowed only if it is still before TP1 and retains at least 1.5R planned TP1 R:R. | Partial at TP1 and test a runner toward TP2. |
| 2/4 supports | Wait for the closed-15M follow-through, then prefer a valid 25%–50% pullback with at least 1.5R remaining TP1 R:R. | TP1-first; only keep a runner if further follow-through persists. |
| 1/4 supports | No add-on without follow-through. If no follow-through, skip the setup. If follow-through exists, test reduced total risk and protect the trade at +1R rather than assuming TP2. | TP1-first; no automatic TP2 assumption. |

Why this matrix is preferred:
- The three 3/4 cases are exactly the three original TP2 cases. Two are compatible with waiting for some pullback; 16 Dec is the fast move where deeper pullbacks missed TP1.
- The two 2/4 cases are both 30 Nov SHORT setups and both reached TP1; deeper retracements improved planned R:R in these two examples.
- The 1/4 cases split: 05 Dec had follow-through and reached +1R but no TP1 within the horizon; 09 Dec had no follow-through and stopped first. Thus weak Flow alone is not enough to reject, but missing follow-through is a strong warning in this selected sample.

## E. Required next Replay work

Before changing any Entry or exit authority:

1. Export the exact closed 1M OHLC path for each of the seven selected setups, from candidate time through TP1/TP2/Stop or the full observation horizon.
2. Re-run four exit policies on the same entry and stop: hold unchanged; partial at +1R; move Stop to breakeven after a closed 15M confirmation beyond +1R; and trail the last confirmed 15M swing. Respect intrabar ordering and ambiguous candles.
3. Run a true split-position simulation: small early starter plus add-on at 25%, 38.2%, or 50%, with total risk capped to the same initial risk budget. Do not simply sum two full-risk positions.
4. Apply the proposed 1.5R delayed-entry floor and report exactly which setup opportunities it rejects.
5. Compare results as net R after spread, fees and slippage; report verified fills separately from OHLC touch proxies.

## F. Updated conclusion

The best current working method remains:

**Spring/UTAD Sweep → Reclaim → later closed-15M follow-through → Flow-aware Entry urgency → early opportunity retained for strong Flow → conditional pullback add-on only with sufficient remaining R:R → +1R management checkpoint → TP1/TP2 decision scaled by Flow.**

The most important refinement is that the Entry should not be one-size-fits-all:
- Strong Flow 3/4 should preserve the chance to catch fast early reversals.
- Medium Flow 2/4 can wait longer for a better pullback, provided the target remains at least 1.5R away.
- Weak Flow 1/4 should not add without follow-through; the 05 Dec and 09 Dec cases show why it must be treated differently from simply blocking every weak-Flow setup.

This is still a seven-setup, selected-sample hypothesis. There are zero verified exchange fills. No Engine V2.0.2, live Entry authority, Stop, or TP behavior has been changed. This GitHub report update does not update the local Windows tool.
