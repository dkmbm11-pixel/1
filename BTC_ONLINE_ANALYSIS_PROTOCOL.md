# BTC Online Analysis Protocol — CoinGlass Legend 1.0

This protocol governs manual / online BTC analysis and mirrors the four-layer decision dashboard in CoinGlass Legend 1.0. Keep the product/version name fixed at **1.0**.

## Objective

Identify and navigate the full major BTC 1D swing cycle in both directions: preparation, early breakout/breakdown, confirmation, retest, continuation legs, pullbacks, exhaustion, failed breaks and reversals. The goal is to capture the swing early without promoting weak alerts into executable entries.

## Daily swing turning-point map

Use the same major-turn framework as the desktop engine:
- Build an adaptive ZigZag from closed 1D OHLC, using the median True Range percentage of the latest 30 daily candles multiplied by 1.65, bounded between 4.5% and 8.5%.
- Mark a Daily HIGH only after a later closed Daily candle reverses down through the threshold; mark a Daily LOW only after a later closed Daily candle reverses up through the threshold. Record pivot price, pivot bar, confirmation bar, confirmation delay and swing-leg percentage / duration.
- Keep the active, unconfirmed extreme separate from confirmed historical pivots. Never present a still-forming extreme as a confirmed top or bottom.
- An early opposite-side turn radar may be raised when price has retraced at least 18% of the adaptive threshold (with a 1.0% minimum) from the active extreme and there is opposing 4H / 1H structure or opposing Spot + Futures flow. Show its side, score, 1H structure trigger and extreme-based invalidation as radar context only.
- The turn map never grants Entry permission. Executable Entry still uses the independent structural trigger, retest, fresh execution quote and directional-flow gates below.
- Evaluate the historical sequence for alternating major highs/lows and continuation legs. Distinguish confirmation delay from the actual pivot date; do not claim the exact top/bottom was tradable at the pivot itself.

## Four-layer analysis format

### 01 — Market Location: Where are we?

Start with the strategic 1D context:
- Daily bias: bullish / bearish / mixed, supported by closed 1D OHLC and SMA20/SMA50 context.
- Daily cycle state: prepare, range, early breakout, confirmed breakout, pullback, retest hold, active trend, continuation, second leg, exhaustion, failed breakout, reversal prepare or reversal confirmed.
- 20D range, price location within the range, compression / expansion and current breakout level when available.
- State clearly when lower-timeframe strength is counter-trend against the 1D bias. An intraday reversal watch is not a confirmed Daily reversal.

### 02 — Swing Progress: Where are we within the move?

Use a consistent timeframe hierarchy:
- **1D:** strategic direction and major swing-cycle phase.
- **4H:** identify the early wave, breakout acceptance, retest, pullback and next continuation leg.
- **1H:** validate structure, hold / rejection and retest quality.
- **15M:** execution trigger, sweep/reclaim, CHoCH and closed-candle confirmation.

Explicitly identify the current leg (first leg, pullback, retest, continuation, second leg or exhaustion), what has already happened, and what transition must happen next. Do not wait for a Daily close to issue an early radar warning; use the Daily close as higher-timeframe confirmation. A missed first breakout does not mean the analysis is finished: keep tracking pullbacks, retests and second / third continuation legs.

### 03 — Long / Short Readiness: What can be traded?

Always show Long and Short as separate lanes, even when one side has no setup. Use these distinct states:

`PRE-ALERT → OBSERVATION / EARLY CANDIDATE → MICRO TRIGGER → RETEST → ENTRY READY`

- **Pre-alert:** location / precursor only. Not an entry.
- **Observation / Early Candidate:** reaction at the zone or early evidence exists. Show the candidate trigger and invalidation where available. Not automatically Entry Ready.
- **Micro Trigger:** specify whether a live price crossed the level or a closed 15M candle confirmed it. A live cross alone is not a closed-candle trigger.
- **Retest:** require a separate hold / rejection test; do not chase a trigger that has already moved away.
- **Entry Ready:** only when the structural setup, closed-candle trigger, retest / execution gate, fresh execution reference and directional flow requirements are satisfied.

Only publish an executable plan when supported: entry zone, trigger, stop / invalidation, TP1 / TP2, risk-reward and expiry / invalidation condition. If any required condition is missing, explicitly say what is missing and keep the lane at WAIT / CANDIDATE. Never invent Entry, SL, TP or probability. Pre-alert scores and liquidity-zone scores rank evidence; they are not probabilities.

### 04 — Next Action: What must happen next?

Finish with a short action map:
1. Priority scenario and the exact zone / level to watch.
2. Trigger condition (e.g. sweep and reclaim, failed breakout, 15M CHoCH, 1H hold, 4H retest).
3. Flow confirmation required.
4. Invalidation condition.
5. The next state transition that would change the decision.

If Long and Short both have meaningful evidence, state both branches and the condition that resolves the conflict. Avoid vague “wait and see”; specify what to watch and what changes the status.

## Evidence set and interpretation rules

Use the agreed BTC evidence set when current data is available:
- Multi-timeframe closed-candle structure: 1D / 4H / 1H / 15M.
- Liquidation heatmap / verified levels across 24H, 3D and 7D, with clustered zones above and below price.
- Open Interest and OI Delta by timeframe.
- Funding.
- Spot CVD and Spot Taker Delta.
- Futures CVD and Futures Taker Delta.
- Top Trader Long/Short positions and accounts.
- Order-book walls / depth only as context; passive OBD / Bid-Ask panels are excluded from reversal scoring.

Interpretation constraints:
- OI is participation / leverage context, not directional evidence by itself.
- Spot and Futures flow must be evaluated separately; a conflict is a real gate, not something to average away.
- Preserve signs exactly: values without a leading minus sign are positive; values with a leading minus sign are negative.
- Do not sum overlapping 24H / 3D / 7D liquidation notionals.
- Do not treat a liquidation pool as a guaranteed price target or a signal to enter.
- Separate chart snapshot, closed OHLC, market type / symbol and live execution reference. A stale or unsynchronized price blocks entry validation.
- State data timestamp, freshness, missing metrics and source limitations. Never imply CoinGlass metrics were checked if only public price / OHLC data was available.

## Standard online answer structure

1. **Market Location** — price, 1D bias, cycle stage and range context.
2. **Swing Progress** — current leg, 1D/4H/1H/15M structure, retest / continuation / exhaustion status.
3. **Long lane** — state, evidence, zone, trigger, invalidation, TP and missing gate.
4. **Short lane** — same fields, independently evaluated.
5. **Next Action** — highest-priority zone, exact trigger, flow confirmation, invalidation and next transition.
6. **Data quality** — timestamp, freshness, OHLC sync and what could not be verified.

The online analysis and the desktop Dashboard must describe the same market phase and apply the same alert-versus-entry rules. If the data source or timestamp differs, disclose that difference instead of forcing identical conclusions.
