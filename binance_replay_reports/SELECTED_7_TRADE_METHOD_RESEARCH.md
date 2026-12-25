# BTCUSDT — Selected 7 Setup Trade Method Research

- Research version: `SELECTED_7_TRADE_METHOD_RESEARCH_1.1`
- Date: 2026-12-26
- Latest Replay cutoff: `2026-12-25T14:56:50.669Z`
- Source Replay JSON Git blob SHA: `bbc5debedcdc43798e176f5ba40e1acebd6cdebf`
- Source Replay CSV Git blob SHA: `ef7d35520aee8c4472b02a4006262037b99e0cb3`
- Engine: Binance Decision Engine V2.0.2
- Scope: ONLY the seven explicitly selected setup IDs below.
- Selected 7 chart HTML Git blob SHA: `6797bc77a8367e4ec8d113b2abd7ac6a62d9056e`
- Replay input fingerprint: `d132a657f418e607a432cd1022ad6e7f6e0b643c8e9e38a0282896df2b775d31`
- Latest 1M path export: 7/7 complete; 1,680 pre-candidate candles + 3,360 post-Entry candles.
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

---

# Addendum 0.3 — TOP → BOTTOM route obstacles and 1M path export

- Updated: 2026-12-25
- Scope remains ONLY the seven selected setup IDs in Section 1.
- Replay source update: `binance 1.0.py` commit `73a75c3b834425eebfbb8f388948624a40a27c3b`.
- Source blob SHA: `7f61603e8e051fef4b7ad00e976e03c49eca1064`.
- Export schema: `SELECTED_7_USDM_1M_OHLC_PATH_EXPORT_1.0`.
- Engine V2.0.2, candidate selection, Entry, Stop, TP and live authority remain unchanged.

## A. What the current Replay already proves

The published Replay snapshot contains a complete, closed USD-M Futures 1M path for each of the seven selected setups:
- 7/7 selected cases have `COMPLETE_1M_PATH`.
- Each selected case has 480 observed minutes (eight hours) after the estimated Entry candle close.
- The Entry-touch candle is excluded from the measured path.
- These are OHLC path observations, not verified exchange fills. The selected report still records zero verified fills.

The current published JSON only retains the per-case path summaries (MFE/MAE, first TP1/Stop event, timestamps and fixed-horizon barriers). It does not retain the full OHLC sequence. The CSV is the 15M Replay timeline, not the full 1M execution tape. Therefore no exact count of intermediate 1M support/resistance interactions can honestly be claimed from the current published snapshot.

## B. Replay source change — preserve the seven 1M paths

A diagnostic-only exporter has been added under `summary.chart_price_path_audit.selected_7_1m_path_export`. On the next local Replay it will record, for the seven setup IDs only:
- setup ID, side, candidate time, estimated Entry time/price, original Stop, TP1 and TP2;
- each closed 1M candle's open/close timestamp and OHLC;
- path source, completeness, observed minute count, missing setup IDs and exported candle count.

Lookahead controls:
- A candle is included only when its close timestamp is strictly later than the estimated Entry candle close.
- The Entry-touch candle is not included.
- The exporter copies the existing Replay path; it does not fetch future data, interpolate missing minutes, alter Entry/SL/TP or authorize an order.
- A path gap or incomplete path remains visibly marked; it must not be treated as continuous.

This is a source-code change only until the user updates and runs the local Windows application and creates a new Replay JSON. The current published Replay JSON and CSV have not been regenerated by this GitHub source commit.

## C. How to measure the route from TOP to BOTTOM

The intended analysis is not to label every historical swing as a barrier. It must reconstruct only the levels that were knowable at each candle close.

For each SHORT route (top → lower prices), build a timestamped map of:
1. nearest previously confirmed 15M swing lows;
2. previously confirmed 1H swing lows;
3. previously confirmed 4H major swing lows;
4. prior completed-session/day lows and any already-known structural/liquidity target used by the plan.

For each LONG route, mirror the analysis with previously confirmed swing highs and prior completed-session/day highs.

A swing pivot becomes usable only after its confirmation timestamp. The pivot's visual turning-point timestamp alone is not enough. The current bar and any later-confirmed pivot must not be used to claim that a barrier was visible earlier. Where the existing Replay event/pivot records do not carry a reliable confirmation time, the level must be marked unknown rather than backfilled.

At each subsequent closed 1M candle, retain the nearest untested opposing level and measure:
- distance from current price to the level in price, percentage, ATR and original risk units (R);
- whether the level lies before Entry→TP1 or TP1→TP2;
- first touch time, wick penetration, close location and whether price closed through the level;
- whether a later closed 15M candle confirms the break;
- whether a retest holds or the price reclaims back through the level;
- favourable/adverse excursion and remaining distance to TP1/TP2 after the interaction.

Each interaction should be classified as `APPROACH`, `TOUCH`, `REJECTION`, `CLOSED_BREAK`, `RETEST_HOLD`, `RECLAIM_FAILURE` or `UNKNOWN`. Do not infer a successful break from a wick alone. Same-candle ordering remains ambiguous whenever the OHLC range touches multiple relevant levels.

## D. Candidate route-management hypothesis — research only

- **Before the first opposing obstacle:** preserve the original position and Stop; do not exit only because price pauses for one candle.
- **At a meaningful obstacle before TP1:** measure whether the close rejects the level or breaks through it. A clear rejection is a reason to test partial realization / tighter protection; a confirmed break with a successful retest is a reason to test retaining the runner.
- **Between TP1 and TP2:** keep the runner only while the sequence continues to make lower highs/lower lows for SHORT, or higher lows/higher highs for LONG, without a confirmed opposing reclaim.
- **Near a potential bottom for SHORT:** test a symmetric reversal sequence — downside liquidity sweep, reclaim back above the swept level, bullish rejection, then a later closed 15M candle closing strictly above the candidate candle high. This identifies a confirmed reversal attempt, not the exact bottom.
- **Do not hard-veto a trade merely because one opposing swing is nearby.** First measure whether it actually blocks the planned target or whether price breaks and retests it successfully.

A possible “route quality” diagnostic should count the confirmed opposing barriers between current price and TP1/TP2, calculate their distance in R, and record the first barrier's reaction. Any weighting, minimum clear space or profit-taking percentage remains unselected until the same seven paths are measured and compared. This avoids inventing a numeric threshold from hindsight.

## E. Current seven-case limitation

The selected sample contains five SHORTs and two LONGs (27 Nov, 30 Nov twice, 9 Dec and 10 Dec are SHORT; 5 Dec and 16 Dec are LONG). It can help test the downward route and individual obstacle reactions, but it cannot validate a symmetric top-to-bottom and bottom-to-top strategy across both directions. Results must remain per-setup, with all seven paths displayed; do not turn this cohort into a general win-rate claim.

## F. Next validation after local Replay export

1. **COMPLETED in the current published snapshot:** exactly seven selected IDs, seven complete 1M paths, 3,360 candles total, no missing setup IDs, and 480 observed minutes per setup. The 15M CSV has 2,930 rows and its timestamp/OHLC reconciliation passes.
2. Derive the as-of 15M/1H/4H obstacle map with strict pivot confirmation timestamps.
3. Produce a per-setup route table showing each obstacle, first touch, rejection/break/retest, distance in R, and whether TP1 or TP2 was subsequently reached.
4. Separate an obstacle that only slows price from one that genuinely prevents TP1/TP2 in the observed path.
5. Compare hold-to-target against partial-at-obstacle / runner-after-break policies on the same path, with same-candle ambiguity and transaction-cost assumptions stated.
6. Keep JSON/CSV output consistency and all diagnostics separate from Decision Engine V2.0.2 authority.

**Status:** the 1M path exporter is now present in the published Replay JSON and chart. The seven selected paths are complete, but the confirmed 15M/1H obstacle inventory and route-policy comparison remain unfinished. This report update does not change Engine V2.0.2, Entry, Stop, TP, or live execution authority.

## G. Latest Replay snapshot validation — 2026-12-25

The latest published Replay pair covers 2026-11-25 00:00 UTC through 2026-12-25 12:35:29 UTC. The final recorded 15M replay bar is 2026-12-25 12:29:59.999 UTC. Engine remains Binance Decision Engine V2.0.2.

### G1. Export and JSON/CSV consistency

- Selected scope: exactly the seven setup IDs in Section 1.
- Selected 1M path export: 7/7 complete paths, 480 candles per setup, 3,360 USD-M Futures 1M candles total; no missing setup IDs.
- Export policy: only closed 1M candles whose close time is strictly later than the estimated Entry candle close. The Entry-touch candle is excluded; no interpolation is used.
- 15M CSV: 2,930 data rows, matching the JSON replay-bar count. First and last timestamps match JSON. The 481-column CSV contains OHLC fields.
- `CSV_OHLC_INTEGRITY_AUDIT_1.0`: PASS; zero duplicate timestamps, invalid timestamps, out-of-order rows, invalid OHLC rows, close mismatches, or missing 15M intervals.
- `REPLAY_ACCOUNTING_AUDIT_1.0`: PASS, 17/17 arithmetic/reconciliation checks. These checks do not independently prove historical exchange fills or strategy profitability.

### G2. Updated seven-path outcome audit

The following first-touch checks were recalculated from the exported 1M OHLC candles after the estimated Entry. “Bar index” is the zero-based position in the exported path; the UTC timestamp is the candle close time.

| Setup (UTC) | Side | First observed outcome | First touch |
|---|---|---|---|
| 2026-11-27 08:44 | SHORT | TP2 after TP1 | TP1 bar 352 — 2026-11-27 14:38:59.999 UTC; TP2 bar 356 — 14:42:59.999 UTC |
| 2026-11-30 04:14 | SHORT | TP1, no TP2 within 8h | TP1 bar 472 — 2026-11-30 12:08:59.999 UTC |
| 2026-11-30 13:44 | SHORT | TP1, no TP2 within 8h | TP1 bar 332 — 2026-11-30 19:18:59.999 UTC |
| 2026-12-05 13:44 | LONG | No TP1 or SL within 8h | Neither barrier touched |
| 2026-12-09 11:14 | SHORT | Stop before TP1 | Stop bar 14 — 2026-12-09 11:30:59.999 UTC |
| 2026-12-10 20:44 | SHORT | TP2 after TP1 | TP1 bar 134 — 2026-12-10 23:00:59.999 UTC; TP2 bar 374 — 2026-12-11 03:00:59.999 UTC |
| 2026-12-16 18:44 | LONG | TP2 after TP1 | TP1 bar 348 — 2026-12-17 00:34:59.999 UTC; TP2 bar 410 — 2026-12-17 01:36:59.999 UTC |

Summary: 3 TP2, 2 TP1-only, 1 Stop-before-TP1, and 1 unresolved within the eight-hour observation window. No selected path has SL and TP1 first touched in the same 1M candle. These are OHLC touch outcomes based on estimated Entry prices, not verified fills.

Full-window MFE/MAE in R, recalculated from each exported 480-minute path:

| Setup (UTC) | MFE | MAE |
|---|---:|---:|
| 2026-11-27 08:44 SHORT | 5.6952R | 0.1952R |
| 2026-11-30 04:14 SHORT | 3.6911R | 0.8144R |
| 2026-11-30 13:44 SHORT | 2.0610R | 0.4474R |
| 2026-12-05 13:44 LONG | 2.1036R | 0.4585R |
| 2026-12-09 11:14 SHORT | 0.2702R | 11.7866R |
| 2026-12-10 20:44 SHORT | 4.2836R | 0.6278R |
| 2026-12-16 18:44 LONG | 3.9364R | 0.0000R |

MAE is measured across the complete eight-hour path, including price action after a Stop touch. In particular, the 2026-12-09 SHORT's 11.7866R is post-stop adverse travel, not a loss that a correctly honored Stop should realize. The 2026-12-16 LONG never traded below estimated Entry in the observed path.

### G3. Source, accounting, and freshness controls

- Replay source revision: the saved local main-source SHA matches the current repository source. The consumed Decision Engine and Market Database source fingerprints also match.
- Source fingerprint audit: `PASS_WITH_UNUSED_MISMATCH`; the only mismatch is `binance_vision_archive.py`, explicitly marked `NOT_USED`. No consumed-source mismatch is reported.
- Required Replay input coverage: READY, 11/11 applicable inputs.
- Database row lineage: 37,621 consumed SQLite OHLCV rows have exact capture-run linkage; no unlinked or unproven rows were reported. This does not prove that rows captured after the latest manifest sync were consumed.
- Freshness warning: latest Collector success was 2026-12-25 09:28:42 UTC (16:28:42 Vietnam), about 193 minutes before the Replay cutoff; the stale threshold is 90 minutes. The database manifest was last updated 09:31:44 UTC, about 184 minutes before the Replay cutoff. Newer data after that manifest cutoff is UNKNOWN / NOT PROVEN.
- Overall market context remains `PARTIAL_MARKET_CONTEXT`; the Replay input coverage being READY does not mean every optional historical context source is complete.

### G4. Chart and remaining work

The current `BTCUSDT_TOP_BOTTOM_7_SETUP.html` contains all seven selected setup IDs and references the current JSON Git blob `0aba08ce3a588cc1330db610e1a2556537ef11f1` and CSV Git blob `154db542ea32502251fa27296b30355f99a4ea8e`. The chart is synchronized with this Replay pair; it did not require a rebuild for this update.

What remains unresolved:
1. Build the full as-of 15M/1H/4H obstacle list, with each pivot's confirmation timestamp; the current CSV supplies 15M/1H structure states but not a complete pivot inventory for those timeframes.
2. Measure obstacle distance in R, first touch, wick/close break, retest, and subsequent TP1/TP2 outcome for each of the same seven paths.
3. Compare hold, partial-at-obstacle, and runner-after-confirmed-break exits on identical paths, with same-candle ambiguity and costs specified. No new exit policy is validated yet.

**Next local data-refresh action:** because Collector freshness is STALE, run Collector in the Windows Binance 1.0 tool, then run Replay again over the same 2026-11-25 to 2026-12-25 window and republish the JSON/CSV pair. The GitHub chart and this report do not update the local Windows application by themselves. Do not change Decision Engine V2.0.2 or its Entry/SL/TP authority on the basis of this seven-case sample.


## H. Latest fresh Replay snapshot — 2026-12-25 13:09 UTC

The latest published snapshot advances the Replay cutoff to **2026-12-25 13:09:57 UTC** (20:09:57 Vietnam). The replay window now contains 2,932 15M bars through 12:59:59.999 UTC.

- Selected cohort remains exactly seven setups: 7/7 complete 1M paths, 3,360 candles total (480 per setup).
- The seven first-touch outcomes and MFE/MAE values remain unchanged from Section G. This snapshot does not alter the interpretation: 3 TP2, 2 TP1-only, 1 Stop-before-TP1, 1 unresolved within eight hours.
- CSV integrity remains PASS: 2,932 rows; zero duplicate, invalid, out-of-order, mismatched-close or missing-15M-interval rows.
- Replay accounting remains PASS: 17/17 checks.
- Required input coverage remains READY (11/11 applicable inputs).
- Collector freshness has improved: latest Collector success at 2026-12-25 13:06:09 UTC, approximately 10 minutes before the Replay cutoff; status `FRESH_SUCCESS`.
- Database lineage reconciliation remains PASS with 37,947 consumed SQLite rows and no unlinked/unproven rows. The manifest update preceded the Replay cutoff by approximately 3.44 minutes; data arriving after the cutoff remains UNKNOWN.
- Main source fingerprint matches; the only source mismatch remains the unused Vision Archive helper, not a consumed Replay input.

The chart source references have been advanced to the current JSON/CSV blobs. The chart's selected 1M paths are unchanged, so the plotted seven-case price path data remains applicable. This is a chart/report synchronization, not a change to Engine V2.0.2, Entry, SL, TP, or live execution authority.

**Current remaining research task:** measure the confirmed as-of 15M/1H/4H opposing obstacles and compare route/exit policies on the same seven paths. Do not infer obstacle breaks from wicks alone, and do not claim a new exit method validated until the per-obstacle audit is complete.


---

# Addendum 0.3 — Latest Replay refresh and seven-path recheck

- Updated: 2026-12-25
- Latest Replay cutoff: 2026-12-25 13:09:57.897 UTC
- Current Replay JSON Git blob SHA: `0aba08ce3a588cc1330db610e1a2556537ef11f1`
- Current Replay CSV Git blob SHA: `154db542ea32502251fa27296b30355f99a4ea8e`
- Scope: the same seven fixed setup IDs only.
- Engine: Binance Decision Engine V2.0.2; no production rule or authority change.

## D. Recheck of the seven selected outcomes

The refreshed Replay's selected-entry audit still returns the same seven classifications:

| Setup UTC | Side | Latest Replay outcome |
|---|---|---|
| 27 Nov 08:44 | SHORT | TP2 |
| 30 Nov 04:14 | SHORT | TP1; TP2 not reached within horizon |
| 30 Nov 13:44 | SHORT | TP1; TP2 not reached within horizon |
| 05 Dec 13:44 | LONG | Unresolved: neither TP1 nor SL within 8h |
| 09 Dec 11:14 | SHORT | Stop before TP1 |
| 10 Dec 20:44 | SHORT | TP2 |
| 16 Dec 18:44 | LONG | TP2 |

The refresh extends the Replay snapshot, but does not change the observed outcome of these seven historical paths. Do not reinterpret the 05-Dec case as a loss: its 8-hour path remained unresolved under the saved TP/SL rules.

## E. Route-management implications retained from the 1M path review

- **27 Nov SHORT:** TP2 was reached before the nearest confirmed opposing 4H pivot became a close-confirmed break. The runner should not be exited merely because price first wicks into the obstacle.
- **30 Nov 04:14 SHORT:** price closed through and retested the nearby 4H support before later reaching TP1. A pause/retest at an obstacle is not automatically a full reversal.
- **30 Nov 13:44 SHORT:** TP1 coincided with the major 4H support at 58,200.1. This remains the clearest case for protecting TP1 rather than assuming an uninterrupted extension to TP2.
- **10 Dec SHORT and 16 Dec LONG:** both reached TP2 before the nearest opposing confirmed 4H pivot; preserving a runner was justified by the realized path.
- **05 Dec LONG and 09 Dec SHORT:** neither failure/unresolved outcome is explained by a nearby 4H opposing pivot. Entry quality and follow-through/Flow deserve more attention than simply widening the obstacle map.

These are observations from seven selected examples, not a validated exit rule. Full as-of-time 15M and 1H pivot inventories are still absent from the exported chart data, so the obstacle map is not yet a complete multi-timeframe route map.

## F. Data integrity and execution caveat

- Replay accounting audit: PASS, 17/17 arithmetic reconciliation checks.
- CSV OHLC integrity audit: PASS, 2,932 unique 15M rows, no duplicate/out-of-order/invalid OHLC rows or timestamp gaps in the exported CSV.
- Collector freshness: FRESH_SUCCESS; latest recorded Collector capture 13:06:09 UTC, before the 13:09:57 Replay cutoff. The current snapshot reports 640 inserted rows across 10 datasets.
- Required Replay inputs: READY, 11/11 applicable inputs.
- The chart's selected-entry audit still reports zero verified exchange fills. Entry and outcome remain conservative OHLC proxies; fees, spread, slippage, queue position and partial fills are not fully modeled.
- Accounting/CSV PASS confirms internal consistency, not strategy profitability, exchange authenticity or independent out-of-sample validation.

## G. Next research task

Keep the seven setups fixed. Complete the missing as-of-time 15M/1H opposing-pivot inventory, then run a paired 1M exit-policy comparison on these same seven paths: baseline TP1/TP2, TP1 protection at a coincident major obstacle, and a runner managed by closed-15M structure. Preserve same-candle ambiguity and do not change Engine V2.0.2 until the comparison is independently validated.


## I. Nearest confirmed 4H obstacle and 1M/15M/1H route audit — 2026-12-25

This section uses the same seven setup IDs in Section 1 and the current Replay pair:
- JSON Git blob: `0aba08ce3a588cc1330db610e1a2556537ef11f1`
- CSV Git blob: `154db542ea32502251fa27296b30355f99a4ea8e`
- Engine remains Binance Decision Engine V2.0.2. No Engine, Entry, Stop, TP, or live authority is changed.

### I1. Method and as-of control

For each selected candidate, the location audit takes the nearest opposing 4H swing: a confirmed 4H LOW below a SHORT candidate or a confirmed 4H HIGH above a LONG candidate. It uses only complete closed 4H candles, a two-left/two-right pivot confirmation, and a confirmation timestamp no later than the candidate timestamp. The audit explicitly reports `future_pivots_used=false` for all seven cases.

Distance in R is measured from the estimated Entry proxy to the opposing pivot, divided by the original Entry-to-Stop risk. The route audit uses the seven exported 480-candle 1M paths and closed 15M/1H candles no later than each path's 8-hour end. Wick contact, candle close-through, and later retest are kept distinct. One-minute OHLC cannot establish the exact intrabar order when TP and a pivot are touched in the same candle.

### I2. Nearest opposing 4H pivot and observed route

| Candidate UTC | Side | Confirmed opposing 4H pivot | Distance | Observed 8-hour route |
|---|---|---:|---:|---|
| 2026-11-27 08:44 | SHORT | 59,877.6; confirmed 2026-11-26 23:59 | 1.82 ATR / 3.54R | TP1 at 14:38. TP2 and pivot wick touched in the same 1M candle at 14:42; first 1M close below pivot at 14:46; 15M close below at 14:59. 15M reclaim at 15:44 and 1H close above at 15:59 occurred after TP2. Do not infer extra runner value beyond TP2 from this path. |
| 2026-11-30 04:14 | SHORT | 59,877.6; confirmed 2026-11-26 23:59 | 0.58 ATR / 1.17R | Pivot wick and 1M close-through at 07:21; a one-minute retest closed back above at 07:22, but the 15M candle closed below at 07:29. No 15M/1H close-back-above occurred within the path. TP1 reached at 12:08; TP2 not reached. The one-minute reclaim did not invalidate the move. |
| 2026-11-30 13:44 | SHORT | 58,900.3; confirmed 2026-11-28 23:59 | 0.43 ATR / 0.51R | Pivot wick and 1M close-through at 14:09; one-minute retest closed above at 14:10. First 15M close below at 15:14 and a 15M retest closed below at 15:29. A single 1H close above at 16:59 was followed by a close below at 17:59; the hourly reclaim did not persist. TP1 reached at 19:18; TP2 not reached. The closer 4H pivot is 58,900.3; 58,200.1 is this setup's TP1, not the nearest opposing swing in the as-of location audit. |
| 2026-12-05 13:44 | LONG | 52,775.0; confirmed 2026-12-04 23:59 | 3.23 ATR / 8.46R | The opposing 4H high was not touched in the 8-hour path. Neither TP1 nor Stop was touched. The obstacle was too far away to explain the unresolved result. |
| 2026-12-09 11:14 | SHORT | 46,529.1; confirmed 2026-12-08 11:59 | 1.59 ATR / 8.77R | The opposing 4H low was not touched in the 8-hour path. Stop was reached at 11:30, before TP1. This failure occurred before the mapped obstacle became relevant. |
| 2026-12-10 20:44 | SHORT | 46,529.1; confirmed 2026-12-08 11:59 | 0.65 ATR / 3.58R | TP1 reached at 23:00. TP2 and the pivot wick/close-through occurred in the same 1M candle at 03:00; exact intrabar ordering is unknown. The 15M candle closed below at 03:14, then closed back above on the retest at 03:29. TP2 had already been touched; this path does not justify extending the runner beyond TP2. |
| 2026-12-16 18:44 | LONG | 46,168.9; confirmed 2026-12-15 23:59 | 2.54 ATR / 5.28R | TP1 reached at 00:34 and TP2 at 01:36. The opposing 4H high was not touched within the 8-hour path; both planned targets were reached before that obstacle. |

### I3. What the obstacle route adds to the trade method

1. **A pivot touch is not an exit signal by itself.** On both 30-Nov SHORTs, a one-minute retest/reclaim followed the initial break. The closed 15M evidence was more useful: 04:14 closed below the pivot at 07:29 and did not reclaim within the path; 13:44 closed below at 15:14 and its first 15M retest held below at 15:29. Both subsequently reached TP1.
2. **Do not exit on one isolated reclaim.** On 30-Nov 13:44, even a single 1H close above 58,900.3 was followed by the next 1H close below; TP1 was still reached later. A persistent 1H structural reversal may be a better runner-invalidation candidate than a single 1M or 15M reclaim, but it has not been validated as a rule.
3. **Protect TP2 when it coincides with the next 4H obstacle.** On 27-Nov and 10-Dec, TP2 was only 0.13R and 0.29R before the opposing 4H pivot respectively. In both cases the pivot was touched in the same 1M candle as TP2. The subsequent 15M reclaim argues against assuming a reliable extension beyond TP2.
4. **Near-pivot status is not a hard veto.** The three selected cases within 0.75 ATR of an opposing 4H pivot were 30-Nov 04:14 (TP1), 30-Nov 13:44 (TP1), and 10-Dec (TP2). A distance guard can identify where a reaction is likely to matter, but it would also flag a TP2 winner.

### I4. Flow cohort and shadow-gate check on the same seven

The current shadow audit's `flow_alignment_state` separates the selected outcomes descriptively:
- `SUPPORT_MAJORITY`: 27-Nov, 10-Dec, and 16-Dec — all three reached TP2.
- `MIXED`: both 30-Nov SHORTs — both reached TP1 but not TP2 within the observation horizon.
- `OPPOSITION_MAJORITY`: 05-Dec LONG and 09-Dec SHORT — one remained unresolved with 2.1036R MFE; the other stopped before TP1.

This supports testing Flow as a position-management layer: preserve a TP2 runner when Flow is supportive, prioritize TP1 protection when Flow is mixed, and avoid adding exposure until follow-through when Flow opposes. It does **not** justify automatically rejecting every opposition-majority setup because the 05-Dec LONG still made meaningful favourable progress.

The separate quality-gate shadow decision was `WAIT` on four cases and `NO_TRADE` on three. Its `NO_TRADE` group includes the 16-Dec LONG, which reached TP2. Therefore the shadow gate must remain diagnostic; promoting it as a hard Entry filter would have discarded a selected TP2 winner.

### I5. Working route-management hypothesis and remaining validation

The best current hypothesis for these seven cases is:

**Entry → map the nearest confirmed opposing 4H pivot → treat 1M wick/reclaim as a warning, not an exit → require closed 15M evidence to confirm a break → use 1H structure/persistence to test runner invalidation → protect TP1/TP2 when the target is at or just before the next 4H obstacle.**

This is a research hypothesis, not a validated production rule. The full 15M/1H pivot inventory, a same-path comparison of partial-at-TP1 / TP2 / runner-trail exits, and fee/spread/slippage assumptions remain outstanding. No candidate eligibility, Engine V2.0.2 authority, Entry, Stop, or TP behavior is changed by this report.


---

## J. 15M / 1H pivot route and false-exit audit — 2026-12-25

This diagnostic extends the obstacle map for the same seven selected setups. It does not alter the reversal candidate, Engine V2.0.2, Entry, Stop, TP, or live authority.

### J1. Construction and no-lookahead rules

- Source: the current 2,932-row, closed-15M Replay CSV and the seven embedded 480-candle 1M OHLC paths in the selected-entry HTML chart.
- 15M pivots: two-left / two-right swing test. 1H bars are reconstructed from four consecutive closed 15M bars, then the same two-left / two-right test is applied.
- A pivot is eligible at candidate time only when the second right-hand candle has closed no later than the candidate timestamp. All pivot levels listed below satisfy this as-of rule.
- The route test begins after the estimated Entry. It records the first 1M wick touch, first subsequent timeframe close through the level, and first later retest. It is restricted to the eight-hour path; no later retests are imported.
- SHORT support pivots are lows below Entry; LONG resistance pivots are highs above Entry. Distance is measured from estimated Entry in units of the original Entry-to-Stop risk.
- These are diagnostic fractal pivots, not a claim that they reproduce the Engine's internal 15M/1H swing hierarchy. The existing 4H obstacle audit remains the major-structure reference.

### J2. Nearest as-of 15M and 1H obstacle on each path

| Setup UTC | Side | Nearest 15M obstacle | First 15M reaction | Nearest 1H obstacle | First 1H reaction |
|---|---|---:|---|---:|---|
| 27 Nov 08:44 | SHORT | 61,620 · 0.20R | Touch 09:47; close below 09:59; retest closed back above 10:14; two adverse 15M closes, then re-break below 10:44. TP2 14:42. | 60,438 · 2.47R | Same level as TP1. Touch at TP1 14:38; first 1H close below 14:59, after TP2 had already touched. |
| 30 Nov 04:14 | SHORT | 60,262.4 · 0.13R | Touch 04:19; close below 04:29; retest closed above 04:44; three adverse 15M closes, then re-break below 05:29. TP1 12:08. | 59,916.6 · 1.07R | Touch 07:20; 1H close below 07:59; no retest inside the eight-hour path. TP1 12:08. |
| 30 Nov 13:44 | SHORT | 59,218 · 0.05R | Touch 13:46; close below 13:59; adverse retest 14:44; re-break below 14:59. TP1 19:18. | 59,211 · 0.06R | Touch 13:46; close below 13:59; first retest 14:59 closed below the level (held in trade direction). TP1 19:18. |
| 05 Dec 13:44 | LONG | 44,900 · 2.02R | Touched 17:43; no 15M close above within eight hours. Neither TP1 nor Stop was reached. | 45,399.9 · 2.43R | Not touched; this 1H pivot is exactly the planned TP1 price. |
| 09 Dec 11:14 | SHORT | 48,108 · 1.68R | Not touched before Stop. | 47,282.6 · 5.39R | Not touched before Stop. Stop occurred at 11:30, so the mapped support was not the cause of failure. |
| 10 Dec 20:44 | SHORT | 47,380.4 · 0.02R | Touch 20:50; close below 20:59; adverse retest 21:14; re-break below 21:29. TP1 23:00; TP2 03:00. | 47,282.6 · 0.43R | Touch 20:51; 1H close below 22:59; adverse retest 00:59; re-break below 01:59. TP1 was already reached; TP2 followed at 03:00. |
| 16 Dec 18:44 | LONG | 43,064.9 · 0.06R | Touch 18:46; 15M close above 18:59; no retest inside the path. TP1 00:34; TP2 01:36. | 43,912.1 · 1.49R | Touch 20:04; 1H close above 21:59; adverse retest 22:59; re-break above 23:59. TP1 00:34; TP2 01:36. |

### J3. What would have gone wrong with a naive pivot exit

A counterfactual exit at the **first adverse retest close on 15M** would have exited four later TP1/TP2 winners too early:
- 27 Nov SHORT: about +0.18R at the retest close, versus the path later reaching TP2.
- 30 Nov 04:14 SHORT: about +0.04R, versus later reaching TP1.
- 30 Nov 13:44 SHORT: about -0.20R, versus later reaching TP1.
- 10 Dec SHORT: about -0.16R, versus later reaching TP2.

A counterfactual exit at the **first adverse retest close on 1H** would also have been premature on two TP2 winners:
- 10 Dec SHORT: about +0.22R at the 00:59 retest close, after TP1 but before TP2; price then re-broke below the pivot at 01:59 and reached TP2 at 03:00.
- 16 Dec LONG: about +1.46R at the 22:59 retest close, before TP1; price re-broke above the pivot at 23:59 and subsequently reached both TP1 and TP2.

These R values are illustrative close-price exits on the historical OHLC path, not executable fills and not net of fees/slippage.

### J4. Research conclusions

1. **Do not use a raw 15M pivot touch or first retest as a runner exit.** The four false-exit examples show that even two or three adverse 15M closes around a very near-entry micro pivot can reverse again and continue toward the planned target.
2. **A single 1H adverse retest is also not sufficient by itself.** Both 10-Dec SHORT and 16-Dec LONG had one adverse 1H retest before later re-breaking in the original direction and reaching TP2.
3. **Separate micro pivots from meaningful route obstacles.** The nearest 15M/1H pivots were only 0.02R–0.20R away in several cases. They were useful for describing immediate price friction, but not reliable standalone exit levels.
4. **The 05-Dec LONG is the clearest resistance example.** Price touched the 44,900 15M resistance at 2.02R but did not produce a 15M close above it during the eight-hour path; planned TP1 at 45,399.9 was not reached. This is a candidate for testing partial protection after a failed close-through, not proof of a universal exit.
5. **Keep the hierarchy:** 15M for timing/short-term reaction; 1H for persistence and local structure; 4H for the major route obstacle. Even this hierarchy needs a paired path test before it becomes a rule.

### J5. Current working method after this audit

**Entry → pre-map 1H/4H opposing pivots confirmed at Entry → treat near-entry 15M pivots as minor friction → at an obstacle distinguish wick touch, closed-bar break, and retest → do not exit on one adverse reclaim → look for a sustained 1H structural failure or a failed re-break → protect TP1/TP2 when the target is at or just before the next major 4H obstacle.**

This remains a research hypothesis from seven selected examples. It does not establish an optimal number of confirmation bars, partial-exit percentage, or trailing-stop formula. The next required test is a paired 1M path simulation of hold-to-target versus partial protection at a major obstacle and runner exit only after sustained 1H failure, with fees, spread, slippage, and same-candle ambiguity stated. No production rule is promoted.


---

## K. Paired exit-policy comparison on the same seven 1M paths — 2026-12-25

### K1. Comparison assumptions

This is a diagnostic scenario comparison, not a claim about the live Engine's configured position sizing. To make exit policies comparable, the baseline below assumes:
- One unit of initial position risk, with the original Entry and Stop unchanged.
- 50% of position exits at TP1 and 50% at TP2.
- If TP1 is reached but TP2 is not reached within the 8-hour path, the remaining 50% is marked at the final 1M close.
- If neither TP1 nor Stop is reached, the whole position is marked at the final 1M close and labelled unresolved.
- If Stop is reached before TP1, the full position realizes -1R.
- No fees, funding, spread, slippage, queue position, partial fills or verified exchange fills are included. All prices are OHLC-derived proxies.

R is measured against the original Entry-to-Stop distance. These figures are gross scenario returns, not backtest expectancy or executable P&L.

### K2. Baseline: 50% TP1 / 50% TP2-or-horizon mark

| Setup | Baseline gross R | Treatment |
|---|---:|---|
| 27 Nov SHORT | +2.9385R | 50% TP1 + 50% TP2 |
| 30 Nov 04:14 SHORT | +2.9706R | 50% TP1 + remaining 50% marked at 8h close |
| 30 Nov 13:44 SHORT | +1.0385R | 50% TP1 + remaining 50% marked at 8h close |
| 05 Dec LONG | +1.1055R | Unresolved; full position marked at 8h close |
| 09 Dec SHORT | -1.0000R | Stop before TP1 |
| 10 Dec SHORT | +2.8368R | 50% TP1 + 50% TP2 |
| 16 Dec LONG | +2.8282R | 50% TP1 + 50% TP2 |
| **Total / mean** | **+12.7181R / +1.8169R per setup** | 7 selected paths only |

### K3. Policy A — partial protection at a major 4H obstacle

Hypothesis tested: close 25% of the original position at the first touch of a pre-Entry confirmed MAJOR 4H opposing pivot; allocate another 25% to TP1 and 50% to TP2 or the 8-hour mark. If no major pivot is touched, leave the baseline allocation unchanged.

Result: **no aggregate change; +12.7181R total / +1.8169R mean.**

Reason:
- 30 Nov 13:44 SHORT is the only selected path that touches its pre-mapped MAJOR 4H obstacle during the observation window. That obstacle is 58,200.1, exactly the TP1 level; the extra 25% protection therefore exits at the same price as the ordinary TP1 tranche.
- The other six paths do not touch their pre-mapped MAJOR 4H obstacle before Stop or the 8-hour cutoff. The 27-Nov 4H obstacle is an INTERMEDIATE pivot, not a MAJOR pivot, and is reached only after TP2.

Interpretation: the sample does not demonstrate incremental benefit from taking an additional partial at a MAJOR 4H obstacle. It does support explicitly marking when TP1 and a major obstacle coincide, because that is where TP1 protection is naturally important.

### K4. Policy B — exit at the first adverse 1H retest

This is the intentionally early-exit counterfactual: after a mapped 1H pivot is closed through in trade direction, exit the exposed position at the first retest candle that closes back on the adverse side of that pivot.

Only two selected paths have such adverse 1H retests:
- **10 Dec SHORT:** after TP1, the first adverse 1H retest close is 47,332.2 against the 47,282.6 pivot. Closing the remaining 50% there produces about +1.3037R total, versus +2.8368R under baseline. Price later re-breaks below the pivot and reaches TP2.
- **16 Dec LONG:** before TP1, the first adverse 1H retest close is 43,895.8 against the 43,912.1 pivot. Exiting the full position there produces about +1.4583R, versus +2.8282R under baseline. Price later re-breaks above the pivot and reaches TP1 and TP2.

Across all seven paths, this first-retest exit counterfactual reduces the gross total from +12.7181R to approximately **+9.8151R**, and the mean from +1.8169R to **+1.4022R per setup**. It sacrifices approximately 2.9030R across these seven paths.

Interpretation: first adverse 1H retest is too sensitive to serve as an automatic runner exit. This is consistent with the 15M false-exit audit.

### K5. Policy C — require the next completed 1H candle to confirm sustained failure

Tested rule: after the first adverse 1H retest close, wait for the next complete 1H candle. Exit only if that next 1H close remains beyond the same pivot on the adverse side. If it closes back in the original trade direction, cancel the exit condition and keep managing toward TP2.

Observed:
- 10 Dec SHORT: the 00:59 adverse retest closes above 47,282.6, but the next completed 1H candle closes below the pivot. No sustained-failure exit.
- 16 Dec LONG: the 22:59 adverse retest closes below 43,912.1, but the next completed 1H candle closes above the pivot. No sustained-failure exit.
- The other five paths do not produce this two-stage adverse 1H sequence within their selected 8-hour paths.

Result: no exit is triggered on the seven paths; gross scenario result remains **+12.7181R total / +1.8169R mean**, identical to baseline.

Interpretation: this two-stage condition avoids the two observed premature 1H exits. However, zero triggers in seven selected cases does not prove it is optimal; the observation horizon and sample are small.

### K6. Decision after the paired comparison

- Do not adopt Policy A as an additional partial rule yet; it made no measurable difference on this sample.
- Reject a first-adverse-1H-retest automatic exit as too early on the two affected winners.
- Keep Policy C only as a research candidate: a retest is a warning, while the next completed 1H close determines whether the adverse reclaim persists.
- Continue to use TP1/TP2 and the original Stop as the baseline. No change to Engine V2.0.2, candidate eligibility, Entry, Stop, TP, or signal authority.
- The next meaningful validation requires additional independent reversal episodes and a longer post-TP1 horizon, with exact same-candle sequencing and execution costs modeled. The seven selected cases remain the fixed development sample, not an out-of-sample validation set.


---

## L. Extended post-Entry path through the latest Replay cutoff and runner protection — 2026-12-25

### L1. Data window extension

The original selected chart exports 480 closed 1M candles (8 hours) per setup. This addendum extends each path using those same 1M candles, followed by closed 15M Replay CSV bars strictly after the final exported 1M candle, through **2026-12-25 12:59:59.999 UTC**.

The continuation is lower-resolution than the initial path. Any event after the 8-hour 1M window is timestamped to a 15M close, not described as a one-minute fill. The 15M CSV has 2,932 rows and its integrity audit remains PASS. The 1H close test reconstructs each hour from four consecutive completed 15M bars and only uses the completed hourly close.

### L2. Revised first target/stop sequence

The original 8-hour labels were incomplete for some setups. Extending the path changes two cases that were previously TP1-only/unresolved:

| Setup UTC | Side | First TP1 | First TP2 | Stop sequence | Extended result |
|---|---|---|---|---|---|
| 27 Nov 08:44 | SHORT | 14:38 (1M) | 14:42 (1M) | No earlier Stop | TP2 |
| 30 Nov 04:14 | SHORT | 12:08 (1M) | 14:29 (15M) | No Stop before TP2 | TP2; beyond original 8h window |
| 30 Nov 13:44 | SHORT | 19:18 (1M) | Dec 03 05:44 (15M), but only after Stop | Original SL crossed Dec 01 02:29 (15M); a 1H close back above Entry occurred earlier, Nov 30 22:59 | TP1, then runner protection; later TP2 is not a valid trade outcome |
| 05 Dec 13:44 | LONG | Dec 06 12:29 (15M) | Dec 06 12:44 (15M) | No earlier Stop | TP2; beyond original 8h window |
| 09 Dec 11:14 | SHORT | — | — | SL at 11:30 (1M), before TP1 | Stop before TP1 |
| 10 Dec 20:44 | SHORT | 23:00 (1M) | Dec 11 03:00 (1M) | No Stop before TP2 | TP2 |
| 16 Dec 18:44 | LONG | Dec 17 00:34 (1M) | Dec 17 01:36 (1M) | No Stop before TP2 | TP2 |

**Extended classification: five cases reached TP2 before a valid protective exit; one reached TP1 and then required runner protection before TP2; one stopped before TP1.** The later Dec 03 TP2 touch on the 30-Nov 13:44 SHORT is excluded because the position would already have exited after the earlier Stop/close-based invalidation.

### L3. Runner policy tested: 1H close-based break-even protection

After TP1:
- Realize 50% at TP1.
- Do not exit the remaining 50% on an intrabar wick back through Entry.
- Exit the runner only if a **completed 1H candle closes back through the estimated Entry price against the position**, provided TP2 has not already been touched.
- If TP2 is touched first, exit the remaining 50% at TP2.
- The original Stop remains active before TP1.

Why use an hourly close instead of a wick stop:
- On 10-Dec SHORT, a 1M wick crossed the Entry/BE price at 00:58, but the completed 1H candle did not close above Entry. Price subsequently reached TP2 at 03:00. A wick-triggered BE stop would have removed the runner before TP2.
- On 30-Nov 13:44 SHORT, the first completed 1H close back above Entry occurred at 22:59, at 59,309.9 versus Entry 59,250.6. This was before the original Stop touch at 02:29 on Dec 01, so the runner exited at about -0.086R on that half instead of -1R.

### L4. Paired gross-R comparison over the extended path

Assumption: 50% exits at TP1; the remaining 50% exits at TP2, at the original Stop if crossed first, or under the close-based BE rule. No fees, spread, slippage, funding, partial fills or verified exchange fills are included.

| Setup | Original Stop / TP2 baseline | 1H close-based BE before TP2 |
|---|---:|---:|
| 27 Nov SHORT | +2.9385R | +2.9385R |
| 30 Nov 04:14 SHORT | +3.6767R | +3.6767R |
| 30 Nov 13:44 SHORT | +0.2626R | +0.7195R |
| 05 Dec LONG | +2.8726R | +2.8726R |
| 09 Dec SHORT | -1.0000R | -1.0000R |
| 10 Dec SHORT | +2.8368R | +2.8368R |
| 16 Dec LONG | +2.8282R | +2.8282R |
| **Total / mean** | **+14.4154R / +2.0593R** | **+14.8723R / +2.1246R** |

The observed improvement is **+0.4569R total** across the seven paths, entirely from protecting the 30-Nov 13:44 runner earlier than its original Stop. The other six cases are unchanged: five reached TP2 before the close-based BE invalidation, and 09-Dec stopped before TP1.

### L5. 1H swing-pivot trailing comparison

A second shadow policy was tested: after TP1, trail behind the latest as-of-confirmed 1H swing pivot using a two-left/two-right pivot rule. If TP2 is reached first, take 25% at TP2 and keep 25% as a runner; if the pivot trail triggers before TP2, close the full remaining 50%.

This produced approximately **+13.427R total / +1.918R mean**, below the static TP1/TP2 baseline of +14.4154R. The main giveback occurred on the 30-Nov 04:14, 10-Dec and 16-Dec paths, where the trail allowed more retracement than simply taking TP2. This sample does not support replacing TP2 with a 1H pivot runner as the default.

### L6. Current best working method from these seven paths

**Before TP1:** keep the original Stop; do not widen it.

**At TP1:** realize the planned partial. Do not move the runner to an intrabar wick-triggered breakeven stop, because the 10-Dec path shows that this would have exited before TP2.

**Between TP1 and TP2:** keep the runner toward TP2. Use a completed 1H close back through Entry as a protective invalidation only if it occurs before TP2. The 30-Nov 13:44 case is the selected example where this protects the remaining position.

**At TP2:** realize the remaining planned target under the current plan. The seven-case comparison does not yet justify extending the whole runner beyond TP2 with a 1H pivot trail.

This is the strongest current research hypothesis for this fixed seven-case sample. It is not statistically validated, is not independent out-of-sample evidence, and does not alter Engine V2.0.2, candidate eligibility, Entry, Stop, TP or live authority. All extended events beyond the first eight hours use 15M OHLC, not 1M tick/order data. The reported R figures are gross scenario calculations, not actual fills or net P&L.


### L7. Same-candle ambiguity check for the extended first-touch sequence

The first decisive post-8-hour event was checked separately on each selected path. No extended 15M candle touched the original Stop and the next decisive target in the same bar; TP1 and TP2 were also reached on separate bars where the 15M continuation was needed. The 1M portion retains its existing no-same-candle-ambiguity audit. This removes one major ordering ambiguity from the seven extended classifications, but does not turn 15M OHLC into tick-level execution evidence.


---

## M. TP1 partial-allocation sensitivity — 2026-12-25

### M1. Purpose and fixed assumptions

The previous paired test used a 50% TP1 / 50% runner split. This addendum changes only that split; it keeps the same seven selected setup paths, estimated Entry, original Stop and TP1/TP2 levels.

For each split:
- The stated TP1 percentage of the original position exits at TP1.
- The remaining percentage stays open to TP2.
- Before TP1, the original Stop still applies to the full position.
- After TP1, compare (a) the original Stop for the runner with (b) a completed 1H close back through Entry against the trade, provided TP2 has not already been reached.
- If TP2 is reached first, the runner exits at TP2.
- No fees, spread, slippage, funding, queue position, partial fills, or verified exchange fills are included.

### M2. Allocation results

| TP1 partial | Runner | Original Stop / TP2 baseline | 1H close-based BE |
|---:|---:|---:|---:|
| 25% | 75% | +14.9298R | **+15.6152R** |
| 33% | 67% | +14.7583R | +15.3676R |
| 40% | 60% | +14.6212R | +15.1695R |
| 50% | 50% | +14.4154R | +14.8723R |
| 60% | 40% | +14.2096R | +14.5752R |
| 67% | 33% | +14.0724R | +14.3771R |
| 75% | 25% | +13.9009R | +14.1294R |

Mean gross R per selected setup is each total divided by seven. The 25% TP1 / 75% runner split is the highest gross-R result in this fixed sample because five cases reached TP2 within the extended path, while the sixth TP1 winner (30-Nov 13:44 SHORT) reversed before TP2. This is a property of the selected paths, not evidence that 25/75 is generally optimal.

### M3. The trade-off is concentrated in the 30-Nov 13:44 SHORT

This is the only selected setup that reached TP1, then turned back before TP2 and before the original Stop. Its TP1 outcome was +1.5251R on the full-position risk basis. Its remaining runner would have exited at approximately -1R under the original Stop, or approximately -0.0861R under the 1H close-based Entry invalidation.

| TP1 partial | Total trade R if runner reaches original Stop | Total trade R if runner exits at 1H close-based BE |
|---:|---:|---:|
| 25% | -0.3687R | +0.3167R |
| 33% | -0.1583R | +0.4510R |
| 40% | +0.0100R | +0.5584R |
| 50% | +0.2626R | +0.7195R |
| 60% | +0.5151R | +0.8806R |
| 67% | +0.6834R | +0.9880R |
| 75% | +0.8938R | +1.1223R |

The 09-Dec SHORT remains -1R before TP1 for every allocation. Reducing the TP1 partial does not reduce that initial-stop loss because the whole position is exposed before TP1.

### M4. Decision

- Do not promote 25% TP1 / 75% runner simply because it maximizes the gross total on these seven selected paths.
- Do not promote 75% TP1 as an automatic safer setting either; it gives up more of the reward on the five TP2 paths.
- Keep 50% / 50% as a neutral comparison baseline for further testing, not as a proven optimum.
- Preserve the 1H close-based Entry invalidation as a research candidate after TP1; it improved only the 30-Nov 13:44 runner on this sample and did not change the other six paths.
- The next validation should include independent reversal episodes and report both expectancy and drawdown / worst-case trade contribution, not total R alone.

No Engine V2.0.2, candidate eligibility, Entry, Stop, TP or live-authority behavior is changed. This addendum is a research comparison on the same fixed seven-case development sample and is not out-of-sample validation.


---

## N. True split-position Entry simulation: early starter + conditional pullback add-on — 2026-12-25

### N1. Purpose and fixed scope

This test closes the gap identified after Addendum M: the earlier comparison tested early and delayed entries as separate alternatives, but did not simulate one combined position with an early starter and a separately sized add-on.

Scope is unchanged: ONLY the seven setup IDs in Section 1. Source files were cross-checked against the selected chart:
- Replay JSON blob: `0aba08ce3a588cc1330db610e1a2556537ef11f1`
- Replay CSV blob: `154db542ea32502251fa27296b30355f99a4ea8e`
- Selected chart blob: `142600a4f663da5e510491a421d60bd857fece3c`
- Replay cutoff: `2026-12-25 13:09:57.897 UTC`
- 3,360 selected 1M OHLC candles (480 per setup), followed by the 2,932 closed-15M Replay rows for the extended path.

### N2. Position sizing and event rules

Each setup has a maximum initial risk budget of 1R, measured from each tranche's own estimated Entry to the original Stop:
- Starter receives 25%, 50%, or 75% of the 1R risk budget at the original early Entry.
- The add-on receives the unused 75%, 50%, or 25% only if the saved delayed-entry audit records a valid later closed-15M follow-through and a subsequent pullback touch at 25%, 38.2%, or 50%.
- Tranche quantity is sized as its allocated risk divided by that tranche's Entry-to-original-Stop distance. The two tranches are not each assigned 1R. If no add-on touch occurs, unused risk remains unused; it is not redeployed.
- If TP1 or the original Stop occurs before the add-on, no add-on is entered. The add-on fill candle is excluded from subsequent exit sequencing because the exact order of the OHLC touch within that candle is unknown.
- The original Stop applies to the full filled position before TP1. At TP1, 50% of each filled tranche is realized; the other 50% is kept as a runner.
- After TP1, the runner exits at TP2, or at the first completed 1H close through the combined position's weighted-average Entry in the adverse direction, whichever occurs first. A wick through Entry alone does not trigger this rule.
- The combined weighted-average Entry is recomputed from the filled tranche quantities. The same 1H close-based rule is used in the early-only benchmark so the comparison isolates the effect of adding the second tranche.

All Entry touches are estimated OHLC proxies, not verified fills. The initial 8h path uses 1M candles; the continuation uses 15M OHLC, with completed 1H closes reconstructed from completed 15M bars. No selected path produced a flagged same-bar conflict among Stop, TP1, TP2, and the modeled 1H close exit. This does not resolve queue, spread, slippage, or intrabar execution uncertainty.

### N3. Paired result across the nine hybrid variants

| Starter / add-on risk | Add-on pullback | Add-on touches | Mean risk deployed per setup | Gross total | Mean per setup | Gross R per deployed R |
|---:|---:|---:|---:|---:|---:|---:|
| 25% / 75% | 25% | 6/7 | 0.8929R | +11.9570R | +1.7081R | 1.9131 |
| 25% / 75% | 38.2% | 5/7 | 0.7857R | +12.9027R | +1.8432R | 2.3459 |
| 25% / 75% | 50% | 4/7 | 0.6786R | +12.4896R | +1.7842R | 2.6294 |
| 50% / 50% | 25% | 6/7 | 0.9286R | +12.9288R | +1.8470R | 1.9890 |
| 50% / 50% | 38.2% | 5/7 | 0.8571R | +13.5592R | +1.9370R | 2.2599 |
| 50% / 50% | 50% | 4/7 | 0.7857R | +13.2838R | +1.8977R | 2.4152 |
| 75% / 25% | 25% | 6/7 | 0.9643R | +13.9006R | +1.9858R | 2.0593 |
| 75% / 25% | 38.2% | 5/7 | 0.9286R | **+14.2158R** | **+2.0308R** | 2.1870 |
| 75% / 25% | 50% | 4/7 | 0.8929R | +14.0781R | +2.0112R | 2.2525 |

Reference benchmark: 100% early Entry with the same TP1/runner and weighted-average 1H close-based protection produces **+14.8723R total / +2.1246R per setup**, deploying 1R on each of the seven setups (7R total).

The largest hybrid gross total is 75% starter / 25% add-on at 38.2% pullback: +14.2158R. It is still **0.6565R below** the full-risk early-only benchmark. The hybrid's average deployed risk is 0.9286R per setup (6.5R across the cohort), so its gross return per deployed risk unit is 2.1870R versus 2.1246R for the benchmark. This small normalized difference is descriptive only; the denominator varies because unfilled add-ons leave risk unused, and the cohort contains only seven selected examples.

The 25% starter / 75% add-on at 50% pullback has the highest ratio per deployed risk unit (2.6294), but it produces only +12.4896R total, fills only 4/7 add-ons, and deploys just 4.75R across the cohort. This ratio must not be mistaken for the best total strategy or used to select a production allocation.

### N4. What the individual paths explain

- **09 Dec SHORT:** no later closed-15M follow-through and no add-on for any depth. The loss is reduced to the starter's allocated risk (-0.25R, -0.50R, or -0.75R depending on the split), but the setup is not rescued; a full-size early-only position loses -1R.
- **27 Nov SHORT:** the 50% pullback is not reached before TP1. A 50%-depth add-on therefore misses the fast move; shallow add-ons are possible.
- **16 Dec LONG:** TP1 arrives before the 38.2% and 50% pullbacks, so those add-ons are not entered. The 25% pullback does fill late and the combined position eventually reaches TP2, but the saved delayed-only audit shows that this late entry has only 0.4339R planned TP1 reward-to-risk when considered alone.
- **30 Nov 13:44 SHORT:** add-ons fill at all three depths. After TP1, the completed 1H close back through the combined weighted-average Entry exits the runner before the original Stop; this is the only selected episode where the close-based protection changes the post-TP1 outcome.
- **05 Dec LONG:** all three pullback levels are touched after follow-through, but entry depth changes the remaining target distance. The deeper pullback has a better planned TP1 R:R, while the early position retains more exposure to the eventual move.
- **30 Nov 04:14 SHORT and 10 Dec SHORT:** pullback add-ons are available, but the earlier full-size position also reaches TP2. The better add-on price improves some tranche outcomes, but does not compensate for reducing early participation enough to beat the 100% early benchmark in this seven-case sample.

### N5. Decision after the true hybrid test

1. **Do not replace early Entry with pullback-only Entry.** The 27 Nov and 16 Dec paths show why a deep retracement can arrive too late or not at all.
2. **Do not promote a fixed starter/add-on split yet.** None of the nine hybrid variants beats the full-risk early-only benchmark in total gross R on these seven selected paths.
3. A 75% early starter / 25% add-on at 38.2% is the closest hybrid by total gross R and has 5/7 add-on touches, but it remains a research comparison, not a production recommendation.
4. The hybrid's defensible potential benefit is lower exposure when confirmation or pullback never arrives, especially on 09 Dec; the cost is reduced exposure on some successful fast reversals.
5. Keep all variants in shadow research. No Engine V2.0.2, candidate eligibility, Entry, Stop, TP, or live-authority behavior is modified.

### N6. Limits

These are gross scenario returns from selected OHLC paths, not executable P&L or an independent out-of-sample result. There are zero verified exchange fills. Fees, funding, spread, slippage, queue position, partial-fill behavior, and actual order execution are not modeled. The post-8h extension is 15M OHLC, not 1M/tick data. The cohort is a fixed, deliberately selected development sample; the apparent performance differences are not statistically validated.


---

## O. Four-hour pre-candidate 1M path study — 2026-12-26

### O1. Data integrity and scope

This addendum uses the latest Replay snapshot only and the same seven setup IDs in Section 1. It does not add other candidates.

- Replay window: `2026-11-25T00:00:00Z` to `2026-12-25T14:56:50.669Z`.
- Engine: Binance Decision Engine V2.0.2; input fingerprint: `d132a657f418e607a432cd1022ad6e7f6e0b643c8e9e38a0282896df2b775d31`.
- Selected export schema: `SELECTED_7_USDM_1M_OHLC_PATH_EXPORT_1.1`.
- All seven setup IDs match the fixed scope; `missing_setup_ids=[]`.
- Pre-candidate path: 240 contiguous closed 1M candles per setup, ending exactly at candidate time: 7/7 complete, 1,680 candles total, zero gaps.
- Post-Entry path: 480 closed 1M candles per setup: 7/7 complete, 3,360 candles total.
- Every saved candidate snapshot has `lookahead_safe=true`, `snapshot_age_ms=0`; the pre-candidate export uses only bars with `close_time_ms <= candidate_time_ms`.
- Event 15M OHLC below is reconstructed from its 15 closed 1M candles. Candidate 15M OHLC is reconstructed from the 15 closed 1M candles ending at the candidate timestamp. This makes the candle definitions explicit and reproducible.

The current HTML chart was regenerated from this Replay JSON and embeds all 5,040 selected 1M candles. The chart shows Candidate, estimated Entry, SL, TP1 and TP2; it is a diagnostic artifact, not a live chart.

### O2. Event candle → candidate candle

For SHORT, sweep depth is event high minus the event reference and reclaim distance is reference minus event close. For LONG, sweep depth is reference minus event low and reclaim distance is event close minus reference. Candidate close location is measured toward the intended reversal direction: `(high-close)/(high-low)` for SHORT and `(close-low)/(high-low)` for LONG. Candidate body % is absolute body divided by the candidate candle range.

| Setup UTC | Side | Event age | Sweep depth | Reclaim close | Event close → candidate close in trade direction | Candidate close location | Candidate body % | 8h OHLC result |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| 27 Nov 08:44 | SHORT | 1 bar | 324.0 | 71.6 | +56.3 | 43.4% | 37.4% | TP2 |
| 30 Nov 04:14 | SHORT | 1 bar | 37.0 | 182.5 | +68.2 | 98.5% | 39.6% | TP1 only |
| 30 Nov 13:44 | SHORT | 3 bars | 133.9 | 182.2 | +305.2 | 90.0% | 87.8% | TP1 only |
| 05 Dec 13:44 | LONG | 1 bar | 294.2 | 207.1 | +362.6 | 84.6% | 38.2% | No TP1/SL within 8h |
| 09 Dec 11:14 | SHORT | 1 bar | 15.4 | 89.6 | +33.1 | 93.4% | 19.4% | Stop before TP1 |
| 10 Dec 20:44 | SHORT | 1 bar | 11.7 | 133.1 | +36.8 | 80.3% | TP2 |
| 16 Dec 18:44 | LONG | 1 bar | 33.2 | 156.4 | +314.4 | 93.1% | TP2 |

Price distances in this table are BTCUSDT price units, not R. All seven event candles satisfy the directional reclaim definition: each SHORT event candle traded above its reference and closed below it; each LONG event candle traded below its reference and closed above it. The sweep price is the event candle's 1M-reconstructed high (SHORT) or low (LONG) in all seven cases.

Six candidates are one closed 15M bar after their reversal event; 30-Nov 13:44 SHORT is three bars after its event (two intervening 15M candles). All seven candidate 15M candles close in the intended direction relative to the event candle close. This is useful as an event-to-candidate sequence description, but it is not by itself a sufficient entry filter.

### O3. What the 1M evidence supports

**A. Sweep → reclaim is the most consistent event-level feature in this cohort.** All 7/7 have an event candle that takes the sweep level and closes back through the recorded reference in the reversal direction. This is the clearest common event definition in the selected sample. It should be preserved as the first stage of the reversal lane.

**B. A following directional 15M close is useful, but not enough to validate the trade alone.** All seven candidates show a favorable close versus the event candle close, yet 09-Dec SHORT still stops before TP1. The saved follow-through audit remains more discriminating: six of seven later receive the separate closed-15M break beyond the candidate candle extreme; those six are the six paths that reached +1R before -1R in the saved 1M path study. 09-Dec is the sole unconfirmed case and stopped first. This association is descriptive on seven selected examples, not a proven causal rule.

**C. Do not impose a hard candidate-candle body or close-location threshold.**
- 27-Nov SHORT reached TP2 even though its candidate close location was only 43.4%; a rule requiring 70% or 80% would discard a winner.
- 09-Dec SHORT closed at 93.4% toward its intended direction, yet stopped before TP1. A strong close location is not sufficient confirmation.
- 10-Dec SHORT reached TP2 with a 25.5% body/range ratio, so a large-body requirement would also risk excluding a winner.
These measurements are worth retaining as quality descriptors, not hard gates.

**D. The four-hour background often moves against the eventual reversal.** Six of the seven 4h pre-candidate windows have a net close-to-close move against the eventual trade direction; 10-Dec SHORT is the exception. The window range varies substantially: approximately 0.89% to 10.15%, with 05-Dec LONG in the extreme-volatility window. The selected reversals therefore arise across different volatility conditions and often while higher-timeframe structure remains opposed. A universal 4h trend-alignment or fixed-range veto would not fit this cohort.

**E. Weak Flow alone is not a sufficient veto.** 05-Dec LONG has only 1/4 Flow alignment but later receives follow-through and records 2.1036R MFE in the first 8h without touching TP1 or SL. 09-Dec SHORT also has 1/4 alignment, but lacks the later follow-through and stops first. In this pair, follow-through differentiates the path better than the initial Flow count alone. Keep Flow as a risk/position-quality modifier; do not turn 1/4 into an automatic rejection.

### O4. Updated working sequence to test

This remains a research sequence, not a live-authority change:

1. **Event / pre-alert:** use a closed 15M Spring-Reclaim (LONG) or UTAD-Reclaim (SHORT): sweep beyond the event reference, then close back through the reference with directional rejection confirmed. Record the sweep extreme and reference separately.
2. **Early candidate:** wait for the following eligible closed 15M candidate candle, preserving the current V2 candidate/plan logic. Record its full 15M OHLC, close location, body %, and move from the event close. Do not demand a minimum body % or close-location % from this seven-case sample.
3. **Confirmation lane:** require the later closed 15M candle to close strictly beyond the candidate candle high (LONG) or low (SHORT). The candidate candle itself cannot confirm. The six confirmed cases and the one 09-Dec failure support testing this as an add-on / risk-escalation gate, not as a reason to rewrite the original event timestamp retrospectively.
4. **Entry participation:** retain the early-entry comparison so fast reversals are not missed. Test conditional add-ons only after follow-through and only if the pullback is reached before TP1/Stop and the remaining plan still meets its R:R floor. The existing true split-position test found that none of the nine hybrid variants beat the full-risk early-only gross total on this fixed sample; therefore do not promote a fixed starter/add-on split.
5. **Management:** keep the existing TP1/runner tests as shadow scenarios. Do not infer the best allocation or stop movement from the pre-candidate candles. The earlier Addenda L–N results remain same-cohort gross OHLC scenarios, not out-of-sample validation.

### O5. What this changes — and what it does not

This update improves the evidence available to analyze the *formation* of the seven selected reversals. It does not change the recorded seven outcomes, candidate eligibility, Entry, SL, TP, or Engine V2.0.2. It does not prove actual fills, and it does not add new setup examples.

The JSON still reports zero verified exchange fills. OHLC can establish that a candle traded through a price level, not that a real order would have filled there. Fees, spread, slippage, funding, queue priority, partial fills, and exact intrabar ordering are not fully modeled. The seven cases are a curated development cohort, not an independent validation set.

### O6. Latest artifacts

- [Latest Replay JSON](BTCUSDT_LATEST_REPLAY.json) — blob SHA `bbc5debedcdc43798e176f5ba40e1acebd6cdebf`
- [Latest Replay CSV](BTCUSDT_LATEST_REPLAY.csv) — blob SHA `ef7d35520aee8c4472b02a4006262037b99e0cb3`
- [Updated selected 7 chart](BTCUSDT_TOP_BOTTOM_7_SETUP.html) — blob SHA `d969cd3d2471dfe06d93e011a21e9e57edb03d54`

Earlier addenda preserve the source hashes from the snapshots used at the time those analyses were run. Addendum O is the current analysis tied to the latest Replay pair above.


---

## P. Candidate-time Flow / OI / structure cross-check — 2026-12-26

### P1. Frozen candidate-time observations

This section uses only the same seven selected setup IDs and each saved `entry_precondition_snapshot`. Flow alignment is counted across Spot 15M, Spot 1H, Futures 15M and Futures 1H. A lane counts as aligned only when its saved value is `ALIGNED`; missing or unknown values are not counted as support.

| Setup | Side | Flow aligned / 4 | OI Δ15m / 1h / 4h | Top Trader positions / accounts | 15m / 1h / 4h structure | 8h result |
|---|---|---:|---|---|---|---|
| SHORT 27Nov | SHORT | 3/4 | NEGATIVE/NEGATIVE/NEGATIVE | OPPOSED/OPPOSED | BEARISH_LH_LL/BULLISH_HH_HL/RANGE_OR_MIXED | TP2 |
| SHORT 30Nov04:14 | SHORT | 2/4 | NEGATIVE/NEGATIVE/POSITIVE | OPPOSED/OPPOSED | BULLISH_HH_HL/BULLISH_HH_HL/BEARISH_LH_LL | TP1-only |
| SHORT 30Nov13:44 | SHORT | 2/4 | NEGATIVE/NEGATIVE/NEGATIVE | OPPOSED/OPPOSED | RANGE_OR_MIXED/RANGE_OR_MIXED/BEARISH_LH_LL | TP1-only |
| LONG 05Dec | LONG | 1/4 | NEGATIVE/POSITIVE/NEGATIVE | ALIGNED/ALIGNED | BEARISH_LH_LL/BEARISH_LH_LL/BEARISH_LH_LL | No TP1/SL in 8h |
| SHORT 09Dec | SHORT | 1/4 | NEGATIVE/NEGATIVE/POSITIVE | OPPOSED/OPPOSED | BULLISH_HH_HL/BEARISH_LH_LL/BEARISH_LH_LL | SL before TP1 |
| SHORT 10Dec | SHORT | 3/4 | POSITIVE/POSITIVE/POSITIVE | OPPOSED/OPPOSED | BULLISH_HH_HL/BEARISH_LH_LL/RANGE_OR_MIXED | TP2 |
| LONG 16Dec | LONG | 3/4 | POSITIVE/POSITIVE/POSITIVE | ALIGNED/ALIGNED | RANGE_OR_MIXED/BEARISH_LH_LL/BEARISH_LH_LL | TP2 |

### P2. Small-sample separation visible in these seven

- **Flow 3/4:** 3/3 reached TP2 (27-Nov SHORT, 10-Dec SHORT, 16-Dec LONG).
- **Flow 2/4:** 2/2 reached TP1 but did not reach TP2 within the 8h window (30-Nov 04:14 SHORT and 30-Nov 13:44 SHORT).
- **Flow 1/4:** one remained unresolved without TP1/SL during 8h (05-Dec LONG; recorded MFE about 2.10R), and one stopped before TP1 (09-Dec SHORT).

This is a clean descriptive ordering inside the fixed seven-case cohort: higher multi-lane Flow support coincides with greater realized path extension in this sample. It is **not** a validated predictive threshold. In particular, 05-Dec demonstrates that 1/4 support must not automatically veto a reversal: the move developed substantially but did not touch the fixed TP1 within the observation window. Flow should initially classify expected continuation quality / position management, not decide whether the reversal exists.

### P3. Inputs that do not justify hard gates

- **Open Interest direction is not a simple discriminator.** TP2 winners include a case with negative OI Δ on all three horizons (27-Nov) and cases with positive OI Δ on all three horizons (10-Dec and 16-Dec). TP1-only and failed/unresolved cases also show mixed signs. Do not require OI expansion or contraction as a universal reversal filter.
- **Top Trader alignment is not a short-side veto.** All five selected SHORT cases have both Top Trader positions and accounts marked opposed at candidate time, including all three profitable SHORTs. A hard Top Trader opposition gate would remove winners.
- **Higher-timeframe structure is contextual, not a prerequisite.** TP2 winners occur with 1H bullish, 1H bearish, and 4H bearish/range contexts. No CHOCH is confirmed at candidate time in any of the seven. A mandatory CHOCH or full 1H/4H alignment gate would reject valid early reversals.
- **The 09-Dec loss is not explained by a single opposite-flow or OI flag.** It has 1/4 Flow support, but the 05-Dec unresolved long also has 1/4. The later closed-15M follow-through distinction remains important: the 09-Dec setup is the only one in this selected cohort without the saved follow-through confirmation.

### P4. Working use in the strategy (research only)

1. Keep **Sweep → Reclaim** as the event definition.
2. Keep the **Early Candidate** lane available; do not wait for CHOCH.
3. Record Flow support as a four-lane quality descriptor:
   - 3/4: continuation / runner potential was strongest in this sample.
   - 2/4: TP1-first; be cautious about assuming TP2 extension.
   - 1/4: lower confidence; demand the later price follow-through before increasing exposure, but do not automatically discard the setup.
4. Use OI, Top Trader and higher-timeframe structure as context / risk modifiers only. No hard veto is supported by these seven.
5. Keep Entry, SL and TP authority unchanged until this sequence is tested on additional chronological, out-of-sample data.

### P5. Scope and limitations

A separate Replay research audit contains 75 reversal candidates for entry-stage comparison. It is intentionally **not** imported into this seven-setup analysis because the current project scope is restricted to the selected seven. No aggregate result from that broader cohort is used to change the conclusions here.

The source Replay remains Engine V2.0.2, JSON blob SHA `bbc5debedcdc43798e176f5ba40e1acebd6cdebf`, CSV blob SHA `ef7d35520aee8c4472b02a4006262037b99e0cb3`, selected-7 chart blob SHA `6797bc77a8367e4ec8d113b2abd7ac6a62d9056e`. This addendum is diagnostic only: no Replay rerun, no Engine V2.0.2 changes, no Entry/SL/TP changes, and no claim of verified exchange fills.


---

## Q. Candidate-edge acceptance and 09-Dec vs 10-Dec paired audit — 2026-12-26

### Q1. Scope, source and measurement

This audit uses **only the same seven fixed setup IDs** and the currently published selected-7 HTML chart. It does not add candidates or use the separate 75-candidate cohort.

- Replay JSON blob: `bbc5debedcdc43798e176f5ba40e1acebd6cdebf`
- Replay CSV blob: `ef7d35520aee8c4472b02a4006262037b99e0cb3`
- Selected-7 HTML blob: `6797bc77a8367e4ec8d113b2abd7ac6a62d9056e`
- Engine: Binance Decision Engine V2.0.2.
- Each candidate edge is reconstructed from the 15 closed 1M candles inside its candidate 15M candle: candidate LOW for SHORT, candidate HIGH for LONG.
- The first post-candidate 15M close is read from the final 1M close at the corresponding 15M boundary. The saved post-Entry path omits the estimated Entry-touch minute; therefore this audit uses the boundary close for close-confirmation and does not claim a complete first-bar 15M high/low.
- Confirmation means a **closed 15M close strictly beyond the candidate edge**: below candidate LOW for SHORT, above candidate HIGH for LONG. A wick or a 1M close alone does not count as 15M confirmation.
- The signed mark-to-market R at the first 15M close is measured from the original estimated Entry and original Entry-to-Stop risk. Positive is favourable; negative is adverse.
- All times are UTC. No future candle is used to label an earlier state.

### Q2. First break, reclaim and 15M acceptance across all seven

| Setup | Candidate edge | First post-candidate 15M close | Move at that close | First 15M close beyond edge | First 1M close beyond → first 1M reclaim | 8h outcome |
|---|---:|---|---:|---|---|---|
| 27 Nov 08:44 SHORT | 61,670.0 | 08:59 · 61,693.4 · not confirmed | +0.064R | 09:14 · +30m | 09:14 → 09:15 · 1m | TP2 |
| 30 Nov 04:14 SHORT | 60,341.3 | 04:29 · 60,231.5 · confirmed | +0.215R | 04:29 · +15m | 04:17 → 05:00 · 43m | TP1 only |
| 30 Nov 13:44 SHORT | 59,234.2 | 13:59 · 59,148.5 · confirmed | +0.148R | 13:59 · +15m | 13:46 → 13:47 · 1m | TP1 only |
| 05 Dec 13:44 LONG | 42,430.0 | 13:59 · 42,242.4 · not confirmed | -0.151R | 14:14 · +30m | 13:56 → 13:58 · 2m | No TP1/SL in 8h |
| 09 Dec 11:14 SHORT | 48,504.0 | 11:29 · 48,669.4 · not confirmed | -0.844R | None before Stop | 11:19 → 11:23 · 4m | Stop before TP1 |
| 10 Dec 20:44 SHORT | 47,380.0 | 20:59 · 47,312.7 · confirmed | +0.304R | 20:59 · +15m | 20:50 → 21:08 · 18m | TP2 |
| 16 Dec 18:44 LONG | 43,019.7 | 18:59 · 43,385.7 · confirmed | +0.600R | 18:59 · +15m | 18:46 → no reclaim in 8h path | TP2 |

For the 1M break/reclaim column, "reclaim" means a later 1M close back inside/across the candidate edge. If no such close occurs in the saved 480-minute path, it is reported as none. These 1M events are descriptive only; they are not promoted as standalone confirmation.

### Q3. Why 09 Dec failed while 10 Dec extended

The two SHORTs look similar at the event/candidate level, so candle appearance alone does not explain the different result:

| Candidate-time feature | 09 Dec SHORT | 10 Dec SHORT |
|---|---:|---:|
| Flow alignment | 1/4 | 3/4 |
| Sweep depth | 15.4 | 11.7 |
| Reclaim close distance | 89.6 | 133.1 |
| Event close → candidate close in trade direction | +33.1 | +36.8 |
| Candidate close location | 93.4% | 80.3% |
| Candidate body / range | 19.4% | 25.5% |
| Candidate → first 1M close beyond candidate LOW | 5m | 6m |
| First 1M reclaim after that break | 4m later | 18m later |
| First post-candidate 15M close | -0.844R adverse; still above candidate LOW | +0.304R favourable; below candidate LOW |
| Later 15M confirmation | None before Stop | +15m |

**09 Dec path:** the first 1M close below candidate LOW 48,504 occurred at 11:19, but price closed back above that level at 11:23. The first post-candidate 15M close then finished at 48,669.4, which was -0.844R from the original Entry and only 34.66 points (0.156R) below the 48,704.06 Stop. The next 1M candle reached a high of 48,712.6 and hit the Stop at 11:30:59. No closed 15M close below candidate LOW occurred before the Stop.

A purely hypothetical exit at the 11:29:59 close of 48,669.4 would have reduced the gross loss from about -1.000R to about -0.844R, a 0.156R difference. This is only an OHLC close-price counterfactual; it is not a tested executable order, and fees, spread and slippage are absent.

**10 Dec path:** the first 1M close below candidate LOW 47,380 occurred at 20:50. The first 15M close at 20:59 finished at 47,312.7, confirming below that edge while the trade was +0.304R. Price did not close back above candidate LOW until 21:08, after the 15M acceptance close had already occurred. TP1 was reached at 23:00:59 and TP2 at 03:00:59 on 11 Dec.

The distinction is therefore not simply that one candidate candle looked stronger. The stronger observable separation is **whether price earns a closed-15M acceptance beyond the candidate extreme before the adverse path reaches Stop**, with Flow support providing a continuation-quality clue (1/4 versus 3/4). The high candidate close-location on 09 Dec (93.4%) did not protect it; 10 Dec succeeded with a lower 80.3% close-location.

### Q4. What the other five cases prevent us from overfitting

1. **Do not require the very first 15M close to confirm.** On 27 Nov, the first close was not confirmed but was still +0.064R; the next 15M close at +30m confirmed and the path reached TP2. On 05 Dec, the first close was not confirmed and was -0.151R; the next 15M close at +30m confirmed, and the path later reached about 2.10R MFE without touching TP1 or Stop.
2. **Do not treat a quick 1M reclaim as automatic failure.** 27 Nov and 30 Nov 13:44 both had a 1M reclaim just one minute after the first close beyond the candidate edge, yet each later received 15M confirmation and reached its target outcome.
3. **Do not treat a single 1M hold as sufficient.** The 09 Dec break stayed below candidate LOW for several 1M closes, but the 15M bar ultimately closed back above the edge and the Stop followed. The closed-15M acceptance state is more useful than a brief 1M excursion.
4. **The first 15M close's R location matters.** The three cases whose first 15M close did not confirm were 27 Nov (+0.064R), 05 Dec (-0.151R), and 09 Dec (-0.844R). The first two had room to wait for another 15M close; 09 Dec was already close to its Stop and failed immediately afterward. This is an observed separation in three cases, not a statistically validated threshold.
5. **Flow is context, not a hard veto.** 09 Dec had 1/4 Flow and 10 Dec had 3/4. But 05 Dec also had 1/4 and still received later 15M confirmation with substantial MFE. OI and structure likewise remain context only under Addendum P.

### Q5. Working method to test next — not a production rule

Keep the early reversal lane and the existing Entry/Stop/TP unchanged. Add a **post-candidate acceptance state** only as a diagnostic / shadow layer:

- **ACCEPTED:** a closed 15M candle closes strictly beyond the candidate extreme in the trade direction. This supports continuation confidence and may be tested for add-on eligibility / runner confidence; it must not retroactively change the original candidate timestamp.
- **PENDING:** the first 15M close does not confirm, but price remains near Entry or only modestly adverse. Keep the early position under its original Stop and allow the next closed 15M candle to confirm; this preserves the 27 Nov and 05 Dec paths.
- **DEFENSIVE REVIEW:** the first 15M close does not confirm and price is already materially adverse / very close to the original Stop. Test a risk-reduction or early-exit response; 09 Dec is the only selected example. A provisional test band such as roughly 0.75R adverse or 0.20R remaining to Stop may be examined, but neither number is validated and neither should be placed in the live Engine from this sample.

Do not exit solely on a 1M reclaim, do not require confirmation on the first post-candidate 15M candle, and do not auto-reject 1/4 Flow. The intended separation is: **Early Entry keeps the chance to catch the turn; closed-15M acceptance grades whether to add or hold for continuation; adverse failure state tests how to protect risk when confirmation does not arrive.**

### Q6. Status and limits

- This is a chart-path re-analysis of the seven already exported setups, not a Replay engine rerun.
- No new candidates were included.
- No Decision Engine V2.0.2, candidate eligibility, Entry, Stop, TP, or live-authority behavior changed.
- No chart, JSON or CSV was rebuilt; only this research report was updated.
- Zero verified exchange fills are available. Results are OHLC path observations, not executable net P&L. The seven cases are a selected development sample; the candidate risk band and acceptance workflow require chronological out-of-sample validation before any implementation.


---

## R. First post-candidate 15M risk-location sensitivity — 2026-12-26

### R1. Seven-case audit

This section reuses only the first post-candidate 15M close measurements in Addendum Q. It does not add candidates, alter the original Entry/Stop, or simulate a new fill.

| Setup | First 15M close state | Mark-to-market R | Review at -0.50R? | Review at -0.75R? |
|---|---|---:|---|---|
| 27 Nov SHORT | Not accepted; modestly favourable | +0.064R | No | No |
| 30 Nov 04:14 SHORT | Accepted | +0.215R | No | No |
| 30 Nov 13:44 SHORT | Accepted | +0.148R | No | No |
| 05 Dec LONG | Not accepted; modestly adverse | -0.151R | No | No |
| 09 Dec SHORT | Not accepted; sharply adverse | -0.844R | Yes | Yes |
| 10 Dec SHORT | Accepted | +0.304R | No | No |
| 16 Dec LONG | Accepted | +0.600R | No | No |

### R2. What the sensitivity says — and does not say

- In this selected seven-case sample, a **diagnostic review flag** requiring both (a) no closed-15M acceptance beyond the candidate edge and (b) first-close mark-to-market at or below -0.50R or -0.75R identifies only 09-Dec.
- The same flag does not trigger on 27-Nov (+0.064R) or 05-Dec (-0.151R), the two non-accepted first closes that later developed further. This is the key reason to combine acceptance state with adverse R-location rather than exit on a failed first close alone.
- A -1.00R threshold would not flag the 09-Dec first close because it was -0.844R at that timestamp; the Stop was reached on the following 1M path. Therefore the review band must be tested before the original Stop, not after it.
- The seven selected cases cannot validate either -0.50R or -0.75R as an optimal threshold. They are candidate values for chronological out-of-sample testing only.

### R3. Provisional shadow-state specification

At the first closed 15M candle after the candidate:

1. **ACCEPTED:** close is strictly beyond the candidate extreme in the trade direction. Keep the original plan; record acceptance for continuation / runner analysis.
2. **PENDING:** no acceptance and mark-to-market is better than -0.50R. Keep the original Stop and observe the next closed 15M candle; do not force an exit merely because the first close failed.
3. **DEFENSIVE REVIEW:** no acceptance and mark-to-market is at or below -0.50R. Flag for a risk-management study; compare -0.50R and -0.75R review bands in a chronological holdout. This is not an automatic exit, stop adjustment, or production rule.

Keep the original Entry, Stop and TP untouched during this shadow test. The audit must record the state using only information available at that 15M close, then measure subsequent OHLC path separately. A future close must never be used to relabel the earlier state.

### R4. Status

Research-only addition to the selected-7 report. No Replay rerun, no chart/JSON/CSV rebuild, no Decision Engine V2.0.2 change, and no Entry/Stop/TP or live-authority change. Outcomes remain estimated OHLC observations with zero verified exchange fills and no full transaction-cost model.


---

## S. 1M path audit after first closed-15M defensive state — 2026-12-26

### S1. Exact source and method

This audit uses only the same seven fixed setup IDs. It reads the 480 post-Entry 1M OHLC candles embedded per case in the selected-7 HTML artifact, rather than inferring the minute path from 15M candles.

- Selected-7 HTML blob: `6797bc77a8367e4ec8d113b2abd7ac6a62d9056e`
- Embedded path schema: `SELECTED_7_USDM_1M_OHLC_PATH_EXPORT_1.1`
- Replay JSON blob: `bbc5debedcdc43798e176f5ba40e1acebd6cdebf`
- Replay CSV blob: `ef7d35520aee8c4472b02a4006262037b99e0cb3`
- 480 post-Entry 1M candles per selected case; 3,360 candles total.
- First post-candidate 15M close is the 1M candle close at candidate time + 15 minutes. Acceptance is a strict close beyond the candidate extreme in the intended direction.
- MAE below is calculated from after that first 15M close until the first TP1 or Stop touch; for 05-Dec, neither TP1 nor Stop occurred within the saved 8-hour path. These are OHLC excursions, not verified fills.

### S2. What happened after the first 15M close

| Setup | First 15M close | Accepted? | Worst later adverse excursion before TP1/Stop | Original 8h outcome |
|---|---:|---|---:|---|
| 27-Nov SHORT | +0.064R | No; next close accepted at +0.132R | -0.195R | TP2 |
| 30-Nov 04:14 SHORT | +0.215R | Yes | -0.814R | TP1 only |
| 30-Nov 13:44 SHORT | +0.148R | Yes | -0.447R | TP1 only |
| 05-Dec LONG | -0.151R | No; next close accepted at +0.537R | -0.459R | No TP1/Stop; MFE about +2.10R |
| 09-Dec SHORT | -0.844R | No | Stop touched in the next 1M candle | Stop before TP1 |
| 10-Dec SHORT | +0.304R | Yes | -0.628R | TP2 |
| 16-Dec LONG | +0.600R | Yes | 0.000R adverse (no post-close move below Entry before TP1) | TP2 |

**09-Dec minute sequence:** the 15M close was 48,669.4 at 11:29:59.999 UTC, or -0.844R from the estimated Entry. The original Stop was 48,704.06, only 34.66 points (about 0.156R) away. The next 1M candle, timestamped 11:30:59.999 UTC, printed a high of 48,712.6 and crossed the Stop. There was no closed-15M acceptance before the Stop. The 1M candle's high extends about 1.038R adverse from Entry; this does not establish the actual Stop fill price or slippage.

### S3. Capital-protection counterfactual

A conditional first-close review flag defined as **(1) no 15M acceptance and (2) first post-candidate 15M close at or below -0.50R** identifies only 09-Dec in this seven-case sample. A -0.75R threshold identifies the same single case.

If the entire estimated position had been closed at the 09-Dec first 15M close of -0.844R, versus the original OHLC Stop outcome of -1.000R, the gross improvement would be about **+0.156R**, or 15.6% of the original initial risk. This is not a -0.50R exit: the alert arrives only after the first 15M candle has already moved to -0.844R.

Illustrative partial reductions at that close, leaving the remainder at the unchanged original Stop:
- Close 25% at -0.844R; remaining 75% reaches -1.000R: combined result about **-0.961R**, saving 0.039R.
- Close 50% at -0.844R; remaining 50% reaches -1.000R: combined result about **-0.922R**, saving 0.078R.
- Close 100% at -0.844R: combined result about **-0.844R**, saving 0.156R.

These are price-only arithmetic scenarios. They omit fees, spread, slippage, partial-fill uncertainty and alert/execution latency.

### S4. Why a generic -0.50R trailing exit is unsafe

The minute path shows two profitable setups would have been cut by a generic drawdown rule after they had already achieved first-15M acceptance:

- **30-Nov 04:14 SHORT:** later traded to about -0.566R at 05:05:59.999 and -0.721R at 05:06:59.999 before eventually reaching TP1.
- **10-Dec SHORT:** later traded to about -0.580R at 21:35:59.999 after its first 15M close had accepted; it subsequently reached TP1 and TP2.

Therefore, the result does **not** support a universal -0.50R or -0.75R trailing Stop. The only potentially useful distinction in this small sample is the joint state at the first post-candidate 15M close: acceptance versus no acceptance, combined with how adverse the close already is.

The other two non-accepted first closes reinforce the need for that combination: 27-Nov was only +0.064R and 05-Dec was -0.151R, and both received a later 15M acceptance. Automatically exiting every first-close failure would risk discarding these developing reversals.

### S5. Shadow-state recommendation for further validation

Retain the original Entry, Stop and TP. Test the following as a **review state**, not an automatic exit:

1. **ACCEPTED:** first post-candidate 15M close is strictly beyond the candidate extreme. Do not apply a generic -0.50R trailing exit; the 30-Nov 04:14 and 10-Dec paths show why.
2. **PENDING:** no acceptance, but first-close mark-to-market is better than -0.50R. Preserve the original plan and allow the next closed 15M candle; this retains the 27-Nov and 05-Dec paths.
3. **DEFENSIVE REVIEW:** no acceptance and first-close mark-to-market is at or below -0.50R. Compare close-25%, close-50% and close-100% counterfactuals, with the remaining position still governed by the original Stop. The 09-Dec case is the only selected example.

The selected seven support only a **single-case hypothesis**: this conditional review would have reduced the 09-Dec loss without flagging the other six cases. It does not validate the threshold or demonstrate positive net expectancy. Test it on a larger, strictly chronological holdout before any production implementation.

### S6. Status and limits

- Re-read and analyzed the existing 1M chart payload; no new candles or candidates were generated.
- No Replay engine rerun; no JSON, CSV or HTML chart rebuild.
- No Decision Engine V2.0.2, candidate, Entry, Stop, TP or live-authority change.
- Zero verified exchange fills; all entry/exit values remain estimated OHLC proxies.


---

## T. First-15M-window 1M adverse-wick early warning audit — 2026-12-26

### T1. Measurement

Only the same seven fixed setup IDs are included. For each selected case, the first 14 post-entry 1M OHLC candles up to the first post-candidate 15M close were measured.

- Source: selected-7 HTML embedded `SELECTED_7_USDM_1M_OHLC_PATH_EXPORT_1.1` payload.
- Risk unit: absolute estimated Entry-to-original-Stop distance.
- Adverse wick R: SHORT uses (1M high − Entry)/risk; LONG uses (Entry − 1M low)/risk.
- Adverse close R uses the 1M close instead of the high/low.
- A wick crossing is only an intraminute OHLC range observation; it does not prove an executable fill or the order of trades within that minute.

### T2. First 15M window comparison

| Setup | Maximum adverse 1M wick in first window | Maximum adverse 1M close | 1M closes beyond candidate edge / 14 |
|---|---:|---:|---:|
| 27-Nov SHORT | +0.058R | +0.035R | 0 |
| 30-Nov 04:14 SHORT | +0.135R | +0.097R | 13 |
| 30-Nov 13:44 SHORT | +0.096R | +0.080R | 7 |
| 05-Dec LONG | +0.389R | +0.364R | 2 |
| 09-Dec SHORT | **+0.932R** | **+0.844R** | 5 |
| 10-Dec SHORT | +0.226R | +0.156R | 10 |
| 16-Dec LONG | -0.018R | -0.131R | 14 |

Only 09-Dec crossed the **0.50R adverse wick** level during this first 15M window. The other six did not. The negative values on 16-Dec mean the lowest observed LONG price in that window was still above Entry, i.e. there was no adverse excursion below Entry.

### T3. 09-Dec minute sequence

- **11:17:59.999 UTC:** the 1M candle printed a high of 48,597.9. This was +0.523R adverse from estimated Entry 48,481.53, crossing the 0.50R watch level. But the candle closed at 48,555.6, only +0.333R adverse. This is a wick-only early warning, not a confirmed 1M close through the threshold.
- **11:19:59.999 UTC:** the 1M candle closed at 48,473, below candidate LOW 48,504.
- **11:23:59.999 UTC:** it closed back above the candidate edge at 48,525. The following minute again closed below it at 48,466.8; subsequent closes oscillated around the edge.
- **11:29:59.999 UTC:** the first post-candidate 15M close was 48,669.4, +0.844R adverse for the SHORT and still above candidate LOW. Thus there was no 15M acceptance.
- **11:30:59.999 UTC:** the next 1M candle reached 48,712.6 and crossed original Stop 48,704.06.

The early 0.50R wick watch appeared about 12 minutes before the 15M close and about 13 minutes before the subsequent 1M Stop-touch candle. It did not, by itself, prove failure: that 1M candle recovered to a less adverse close, and price later traded below the candidate edge. The failure only became clear at the 15M close, when the market had already moved to -0.844R.

### T4. Practical interpretation

This supports a two-stage **warning / decision** hypothesis for further shadow testing, not a new live exit rule:

1. **EARLY RISK WATCH:** during the first post-candidate 15M window, flag any 1M wick that reaches at least 0.50R adverse. Do not auto-exit on this wick alone. In the selected seven it occurred only on 09-Dec, but the sample is too small to validate its predictive value.
2. **15M DECISION:** at the first closed 15M boundary, check both (a) strict acceptance beyond the candidate extreme and (b) close-based adverse R. No acceptance plus close at or beyond -0.50R becomes DEFENSIVE REVIEW. A recovered wick with a close better than -0.50R remains a warning only; allow the next 15M close under the original Stop.

The 1M candidate-edge break/reclaim alone is not a safe exit trigger. Several selected winners had early 1M edge excursions or reclaims, and 05-Dec received its 15M acceptance only on the following 15M close. Keep the closed-15M acceptance state as the decision layer.

### T5. Limits and status

- The single 09-Dec warning is descriptive, not a calibrated probability or validated universal threshold.
- 1M OHLC cannot reveal intraminute trade ordering, executable quote, spread, slippage or exchange fills.
- No verified exchange fills are present.
- No Replay rerun, no JSON/CSV/HTML rebuild, and no Decision Engine V2.0.2 or Entry/Stop/TP/live-authority changes. This is a research-report addition only.


---

## U. Runtime feasibility audit for a live 1M Risk Watcher — 2026-12-26

### U1. Source-code audit

This is a code-path inspection of the current repository, not a claim that the desktop app or local Windows database was run in this session.

| Capability | Existing implementation | Finding |
|---|---|---|
| Binance USD-M Futures 1M archive | `binance_market_collector.py` registers `FUTURES:1m`; Spot 1M is also registered. | Available in the local Collector. |
| Closed-candle filtering | Collector normalizes Binance `close_time_ms` and saves only when `close_time_ms < now_ms`; watermark/gap tracking is present. | Good base for closed-only data, but current time is local `now_ms`. |
| Collector cadence | `RUN_LOCAL_COLLECTOR_Binance_1.0.bat` invokes one collection process. The app's SYNC DATA action likewise launches one Collector cycle. | No continuous one-minute watcher is present. |
| GitHub workflow | `.github/workflows/collect-binance-market-data.yml` explicitly says it does not call Binance APIs; collection is intended to run on the user's Windows machine. | GitHub Actions is not the live data collector. |
| AUTO ANALYZE | Main app default interval is 5 minutes (configurable from 1 to 1,440 minutes). Each cycle captures the current Heatmap and performs the broader analysis. | This is not a dedicated closed-1M risk monitor. |
| Existing 1M API use in the app | The main app fetches Spot/Futures 1M klines for Flow calculations and a Futures 1M fallback for Taker Delta. | These candles are currently consumed as Flow inputs, not as a persistent active-trade risk state. |
| Collector / AUTO concurrency | SYNC DATA refuses to start while AUTO is enabled; Collector also disables Analyze, AUTO and Replay while it runs. | The full Collector cannot be repurposed as a concurrent minute-by-minute monitor. |
| Decision Engine | V2 consumes closed OHLC and produces the current candidate/plan; the Replay path is timestamp-bounded. | No separate live 1M Risk Watcher is wired into the engine or UI. |
| Actual fills | Selected-7 Replay has zero verified exchange fills; the current market-data path is read-only. | A planned Entry can provide proxy R, but actual position R requires a real fill supplied separately. |

Relevant source versions inspected:
- `binance_market_collector.py` blob `c22f16ec181d8f86e16d7704c9c4a3c7bac6afe2`
- `binance 1.0.py` blob `9179736e4689b78def093384529b25946100dd2b`
- `binance_decision_engine.py` blob `01775ec7805cc03b001e1bc005773f040f6b0c4e`
- `.github/workflows/collect-binance-market-data.yml` blob `34f81c44941e310827a319c7e475169ceafc6145`

**Conclusion:** the data source and closed-1M archive already exist, but the live warning/decision state machine does not. Changing AUTO from five minutes to one minute would not solve this cleanly: AUTO includes Heatmap capture and full analysis, while the Collector and AUTO are mutually exclusive. The minute watcher should be a small independent observer, not another full Replay or Collector run.

### U2. Preferred feed and close-time policy

Use Binance USD-M Futures BTCUSDT 1M candles for stop-distance risk because the selected Entry/Stop plans and Replay OHLC path are USD-M Futures-based. Spot 1M may remain available as optional context, but must not replace Futures prices for this risk calculation.

Preferred first implementation is a small REST observer:
- Request `GET /fapi/v1/klines?symbol=BTCUSDT&interval=1m&limit=3` while at least one candidate/position is being watched.
- Read exchange time from `GET /fapi/v1/time` and use the returned `serverTime` as the as-of clock; do not decide that a candle is closed from the Windows clock alone.
- Accept a row only when its close time is strictly earlier than the exchange server time. Process each 1M open-time once, in chronological order.
- Poll only while a watch is active (a modest 5-second REST cadence is an engineering starting point, not a validated trading parameter). On each response, backfill any missing minute before advancing the cursor.
- If the expected minute is missing, duplicated inconsistently, or stale, show `DATA_GAP / DATA_STALE`; never interpret missing data as “no adverse move”.
- Persist the last processed 1M close timestamp and each alert state so restarting the app does not repeat an old warning or silently skip a candle.

Binance's current USD-M documentation defines the Futures Kline endpoint, the close-time field, and request weight by limit; for a limit below 100 the endpoint weight is 1. The separate Futures server-time endpoint returns `serverTime` with weight 1. References:
- https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Kline-Candlestick-Data
- https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Check-Server-Time

A Futures Kline WebSocket is a later low-latency alternative: the official stream carries a closed flag `k.x` and updates the current candle at 250 ms. It requires reconnect/backfill handling and is not needed for the first REST version. This is a market-Kline stream, not the historical Force Order collection that was previously dropped:
- https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams/Kline-Candlestick-Streams

### U3. Proposed observer state machine (no order actions)

The observer should be separate from `BINANCE_DECISION_ENGINE_V2`. It reads a V2 candidate/plan snapshot and closed Binance candles; it does not vote on or replace Entry authority.

1. **ARMED:** a candidate has a stable setup ID, side, candidate extreme, planned Entry zone and original Stop. The observer waits for an Entry touch or a user-recorded actual fill before starting position-risk calculations.
2. **EARLY_RISK_WATCH:** within the first post-candidate 15M window, a completed Futures 1M candle's adverse wick reaches 0.50R:
   - LONG: `low <= entry - 0.50 * abs(entry - stop)`
   - SHORT: `high >= entry + 0.50 * abs(entry - stop)`
   Record whether the 1M close recovered inside 0.50R or also closed beyond the threshold. The alert timestamp is the candle close/availability time; OHLC cannot identify the exact intraminute crossing time.
3. **15M_ACCEPTED:** a fully closed 15M candle closes strictly beyond the candidate extreme in the intended direction. This is a continuation-quality state, not an instruction to add size.
4. **PENDING:** no 15M acceptance, but the first 15M close is better than -0.50R. Keep the original plan under its original Stop and observe the next closed 15M candle.
5. **DEFENSIVE_REVIEW:** no 15M acceptance and the first post-candidate 15M close is at or below -0.50R adverse. Notify and display the remaining distance to the original Stop. Do not automatically close or modify an order.
6. **ORIGINAL_STOP_TOUCHED:** a completed Futures 1M OHLC range reaches the original Stop. Report a price-level touch only; do not claim an exchange fill.

Use `ACTUAL_FILL_R` only when the user supplies a real fill or an authorized account source provides it. Otherwise label the measure `PLANNED_ENTRY_PROXY_R`. Never present proxy R as the user's realized position P&L. The observer is alert-only and should not require Binance trading permissions or place/cancel orders.

### U4. What the selected seven say about this implementation

The selected-7 path study shows why the two stages must remain separate:
- 09-Dec SHORT was the only case with a first-window adverse 1M wick beyond 0.50R (+0.523R at 11:17 UTC); its 1M close recovered to +0.333R adverse. The first 15M close later reached -0.844R without acceptance.
- The other six selected cases did not touch 0.50R adverse wick during their first 15M window.
- A warning must therefore not become an immediate exit. The 1M wick is a notification; the first closed 15M candle is the decision checkpoint.
- The same sample does not validate 0.50R as a universal threshold or prove net expectancy. Keep it in shadow/notification mode until tested on a longer chronological holdout.

### U5. Implementation order and acceptance tests

Recommended build sequence:
1. Build a standalone `risk_watch_observer.py` (or equivalent module) with no imports that mutate V2 Entry/Stop/TP authority.
2. Feed it frozen V2 candidate snapshots and closed USD-M Futures 1M candles; keep the observer's own setup ID, state, cursor and timestamps.
3. Add restart recovery, deduplication, gap/backfill, server-time synchronization and stale-feed status before showing any “safe/no warning” state.
4. Run historical deterministic tests against the existing seven 1M paths, then forward shadow observation on new days. Include deliberately missing, duplicated, delayed and out-of-order minutes.
5. Only after shadow validation, consider a compact dashboard status: `ARMED`, `EARLY RISK WATCH`, `PENDING`, `ACCEPTED`, `DEFENSIVE REVIEW`, `STOP PRICE TOUCHED`, or `DATA STALE`.

Minimum no-lookahead acceptance checks:
- No 1M candle is consumed before its close time is earlier than exchange server time.
- Every minute is processed at most once and no missing minute is silently skipped.
- The 15M decision is emitted only after the full 15M candle is closed.
- Candidate edge, Entry and original Stop are frozen from the as-of candidate/plan snapshot; no later recalculation can rewrite an earlier warning.
- A data gap/stale feed produces an unavailable state, not a neutral/green state.
- Planned proxy R and actual-fill R are always distinguished.

### U6. Status and limits

This is an implementation-readiness report only. No source-code module or UI was changed; no local Windows app was run; no new market data was collected; no Replay engine rerun; no JSON/CSV/HTML chart rebuild; no V2.0.2, Entry, Stop, TP or live-authority change. The selected seven remain the only trade cases in this report.


---

## V. Merge same-direction signals into two SHORT trend campaigns and select the primary Entry — 2026-12-26

### V1. Campaign grouping

The user's grouping is applied as two same-direction SHORT campaigns. This is a campaign-level view; the original setup IDs and attempt outcomes remain intact underneath it.

| Campaign | Included selected setups | Direction | Campaign-level interpretation |
|---|---|---|---|
| A — 27-Nov to 30-Nov | 27-Nov 08:44; 30-Nov 04:14; 30-Nov 13:44 UTC | SHORT | One broader downward campaign with one early primary entry and two later same-direction re-entry candidates. |
| B — 09-Dec to 10-Dec | 09-Dec 11:14; 10-Dec 20:44 UTC | SHORT | One broader downward campaign with a failed first attempt on 09-Dec and a fresh, accepted re-entry on 10-Dec. |

Campaign grouping does **not** mean the market was a single uninterrupted trade. The 27-Nov position had already reached TP2 before the later 30-Nov candidates; 09-Dec was stopped before the fresh 10-Dec candidate. Each new position still requires its own Entry, Stop and risk accounting.

### V2. Campaign A — select 27-Nov 08:45 UTC as the primary Entry

| Candidate | Estimated Entry | Original Stop | TP1 | TP2 | Planned R to TP1 / TP2 | Observed 8h result | Maximum adverse excursion |
|---|---:|---:|---:|---:|---:|---|---:|
| 27-Nov 08:44 | **61,726.69** | 62,249.36 | 60,438.00 | 59,943.64 | **2.466R / 3.411R** | TP2 | **0.195R** |
| 30-Nov 04:14 | 60,311.09 | 60,680.57 | 59,121.00 | 58,784.23 | 3.221R / 4.132R | TP1 only | 0.814R |
| 30-Nov 13:44 | 59,250.60 | 59,939.40 | 58,200.10 | 57,292.20 | 1.525R / 2.843R | TP1 only | 0.447R |

**Primary selection: 27-Nov 08:45 UTC, estimated SHORT Entry 61,726.69.**

Reasons:
- It captures the earliest and highest of the three selected SHORT Entry prices.
- The first post-candidate 15M close was only +0.064R favourable and did not yet close below candidate LOW 61,670. The next closed 15M candle confirmed at +30m, at 61,657.8 (+0.132R from the original Entry). This shows the early Entry could be retained while acceptance was allowed to arrive later.
- Maximum adverse excursion in the saved 1M path was only 0.195R.
- TP1 was touched at 14:38:59 UTC and TP2 at 14:42:59 UTC. The full 8h path reached about +5.695R MFE.
- Waiting for the +30m confirmation price 61,657.8, while keeping the same original Stop and targets, reduces planned R:R to about 2.062R at TP1 and 2.898R at TP2, versus 2.466R / 3.411R for the early Entry.

The 30-Nov 04:14 candidate has the highest *planned* R:R in Campaign A, but the realized OHLC path required 0.814R adverse excursion and reached TP1 only. The 30-Nov 13:44 candidate had a smaller 0.447R adverse excursion and also reached TP1 only. They remain useful later re-entry observations, but neither replaces the 27-Nov primary Entry when selecting one anchor for this campaign. Under a strict one-primary-position policy, do not stack both 30-Nov signals on top of the already completed 27-Nov campaign trade.

### V3. Campaign B — 09-Dec is the failed attempt; select 10-Dec 20:45 UTC as the fresh re-entry

| Candidate | Estimated Entry | Original Stop | TP1 | TP2 | Planned R to TP1 / TP2 | Observed 8h result | First post-candidate 15M close |
|---|---:|---:|---:|---:|---:|---|---|
| 09-Dec 11:14 | 48,481.53 | 48,704.06 | 47,282.60 | 47,093.84 | 5.388R / 6.236R | Stop before TP1 | -0.844R; not accepted |
| **10-Dec 20:44** | **47,385.39** | **47,624.51** | **46,815.10** | **46,598.99** | **2.385R / 3.289R** | **TP2** | **+0.304R; accepted** |

**Primary fresh re-entry: 10-Dec 20:45 UTC, estimated SHORT Entry 47,385.39.**

Reasons:
- The 09-Dec candidate had only 1/4 Flow alignment. Its first 15M close was 48,669.4 (-0.844R), still above candidate LOW 48,504; it never earned a closed-15M acceptance before the original Stop was touched.
- On 10-Dec a distinct new Sweep-Reclaim candidate appeared. Flow alignment was 3/4, and its first post-candidate 15M close was 47,312.7 (+0.304R) and strictly below candidate LOW 47,380.
- TP1 was touched at 23:00:59 UTC and TP2 at 03:00:59 UTC on 11-Dec. The saved path reached about +4.284R MFE.
- Waiting until the first 15M confirmation close at 47,312.7 with the same Stop/targets lowers planned R:R to approximately 1.596R at TP1 and 2.289R at TP2, versus 2.385R / 3.289R for the early Entry.

Do not erase the 09-Dec loss when grouping the campaign. At one initial risk unit for each attempt, the two attempts are approximately:
- Original 09-Dec Stop (-1.000R) plus 10-Dec TP2 (+3.289R) = **+2.289R gross** across two separate attempts.
- If a hypothetical 09-Dec Defensive Review had closed at the first 15M close (-0.844R), followed by 10-Dec TP2 (+3.289R), the sum would be **+2.445R gross**.
These are price-only counterfactual sums in each trade's own R unit. They are not net P&L, verified fills or evidence that the defensive exit was executable.

### V4. Consolidated Entry rule to test

Use one campaign ID for same-direction candidates that belong to the same broader directional move, while preserving every setup attempt and its outcome.

1. **Primary Entry:** prefer the earliest fresh Sweep-Reclaim candidate that has a viable original plan and acceptable Entry-to-Stop geometry. Keep the early Entry lane; do not automatically delay Entry until the 15M confirmation candle.
2. **Continuation state:** use the next closed 15M acceptance beyond the candidate edge to grade whether to hold the planned runner. It is not a retroactive Entry and does not erase an earlier candidate's risk.
3. **Failed attempt:** if the first 15M close does not accept and is already at or below -0.50R adverse, enter DEFENSIVE REVIEW. A Stop/failure remains in the campaign ledger.
4. **Re-entry:** allow a later same-direction Entry only after a **new, distinct** Sweep-Reclaim candidate is generated after the prior attempt has ended, and it independently satisfies the as-of Entry plan. The 10-Dec setup is the selected example. Do not average down or reuse the stopped 09-Dec plan.
5. **Duplicate control:** signals from the same campaign are not automatically multiple full-size trades. Keep one active position per campaign unless a separately tested scale-in/re-entry rule authorizes otherwise. After TP2, later same-direction signals are classified as new re-entry candidates, not added retrospectively to the completed trade.

### V5. Consolidated selection

- **Campaign A primary:** 27-Nov 08:45 UTC SHORT @ 61,726.69; SL 62,249.36; TP1 60,438.00; TP2 59,943.64.
- **Campaign B fresh re-entry:** 10-Dec 20:45 UTC SHORT @ 47,385.39; SL 47,624.51; TP1 46,815.10; TP2 46,598.99.
- **09-Dec remains a failed first attempt** in Campaign B; it is not silently dropped.
- The 30-Nov candidates remain later same-direction re-entry observations in Campaign A; they are not counted as three independent campaigns.

This selection is supported by the seven selected development cases only. It is a retrospective research comparison, not an independently validated live strategy. Planned Entry prices are conservative OHLC proxies; there are zero verified exchange fills. Fees, spread, slippage, funding, partial fills and queue priority are not included.

### V6. Status

Research report only. No Replay rerun; no JSON, CSV, or chart rebuild in this section; no Decision Engine V2.0.2, Entry, Stop, TP, candidate authority or live behavior change. The scope remains only the same seven selected setups.
