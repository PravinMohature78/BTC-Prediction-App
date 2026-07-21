# BTC Kalshi Prediction Model Report

Generated: 2026-07-20 7:50 PM America/Los_Angeles

## Executive Summary

The model is useful for event-direction tracking, but it is not yet proven as a profit-making trade model.

- Overall first-call event hit rate is 72.6% across 1,901 resolved predictions.
- 15 minute prediction has improved recently: 72.8% in the last 7 days versus 67.3% in the prior 7 days.
- 60 minute prediction is still strong all-time at 86.1%, but recent performance weakened to 78.8% in the last 7 days.
- BUY-call performance remains weak all-time at 44.4%.
- The stricter trade gate issued 0 resolved BUY trades in the last 7 days, so there is not enough recent real trade-call evidence to trust it with money.

The right read is: the model is learning and filtering more aggressively, but the event-prediction score and the money-making trade score are different. The event model is improving in 15m, but the trade model is still unproven.

## System Status

| Item | Status |
| --- | --- |
| App health | OK |
| Background collector | Running |
| BTC spot refresh | Every 1 second |
| Prediction refresh | Every 30 seconds |
| Outcome sync | Every 45 seconds |
| Historical sync | Every 300 seconds |
| SQLite quick check | OK |
| Data retention | 30 days |
| Fee setting | $0.02 per event contract |
| First prediction stabilize time | 15 seconds |
| Anthropic / Claude | Disabled |
| Active model mode | Local model + calibration |

## Data Store

| Table | Rows |
| --- | ---: |
| Forecast predictions | 1,948 |
| Resolved outcomes | 163,341 |
| Historical Kalshi markets | 163,340 |
| Contract quote snapshots | 1,930,198 |
| Prediction snapshots | 10,388 |
| BTC ticks | 64,439 |
| Historical BTC candles | 43,195 |
| Historical backfill feature rows | 0 |

Important note: the historical BTC candles and historical Kalshi markets are stored, but `historical_backfill_features` currently has 0 rows. That means the app has stored history, but the leakage-safe historical feature training table is not populated yet.

## Overall Performance

| Metric | Value |
| --- | ---: |
| Total predictions | 1,903 |
| Resolved predictions | 1,901 |
| Pending predictions | 2 |
| Correct first-call predictions | 1,380 |
| Overall hit rate | 72.6% |
| Overall Brier score | 0.1871 |
| Trained samples | 1,901 |
| Resolved BUY calls | 99 |
| Correct BUY calls | 44 |
| BUY-call hit rate | 44.4% |

Brier score measures probability calibration. Lower is better. A score around 0.187 means the probability estimates are useful but still not sharp enough to trust blindly.

## Horizon Breakdown

| Horizon | Resolved | Correct | Hit Rate | Brier |
| --- | ---: | ---: | ---: | ---: |
| 15 minute | 1,434 | 978 | 68.2% | 0.2042 |
| 60 minute | 467 | 402 | 86.1% | 0.1346 |

The 60 minute model is better all-time, but the recent trend matters. Its recent score has dropped.

## Recent Trend

### Last 24 Hours

| Horizon | Resolved | Correct | Hit Rate | Brier | Resolved BUY Calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| 15 minute | 58 | 49 | 84.5% | 0.1827 | 0 |
| 60 minute | 23 | 18 | 78.3% | 0.2072 | 0 |

### Last 7 Days

| Horizon | Resolved | Correct | Hit Rate | Brier | Resolved BUY Calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| 15 minute | 449 | 327 | 72.8% | 0.1979 | 0 |
| 60 minute | 160 | 126 | 78.8% | 0.1707 | 0 |

### Previous 7 Days

| Horizon | Resolved | Correct | Hit Rate | Brier | BUY Hit Rate |
| --- | ---: | ---: | ---: | ---: | ---: |
| 15 minute | 413 | 278 | 67.3% | 0.2110 | 31.6% |
| 60 minute | 159 | 142 | 89.3% | 0.1229 | 38.1% |

## What Improved

The 15 minute event model improved meaningfully.

- Prior 7 days: 67.3%
- Last 7 days: 72.8%
- Last 24 hours: 84.5%

The Brier score also improved for 15 minute predictions:

- Prior 7 days: 0.2110
- Last 7 days: 0.1979
- Last 24 hours: 0.1827

This suggests the stricter first-call stabilization and calibration are helping 15 minute event-direction calls.

## What Got Worse

The 60 minute event model weakened recently.

- Prior 7 days: 89.3%
- Last 7 days: 78.8%
- Last 24 hours: 78.3%

The 60 minute Brier score also worsened:

- Prior 7 days: 0.1229
- Last 7 days: 0.1707
- Last 24 hours: 0.2072

This means the 60 minute model is still strong all-time, but it is currently less reliable than the all-time number suggests.

## Trade / BUY Call Status

The trade model is not profit-ready.

All-time BUY-call performance:

- Resolved BUY calls: 99
- Correct BUY calls: 44
- BUY-call hit rate: 44.4%

Last 7 days:

- Resolved BUY calls: 0

The stricter model is blocking trades, which is safer than forcing bad calls. But because it has not produced resolved BUY calls recently, we cannot say the new BUY gate is profitable yet.

Do not confuse these two outputs:

- Event prediction: where the event may end.
- Trade recommendation: whether the price is good enough to buy after fees.

The event prediction is currently useful. The trade recommendation still needs more evidence.

## Volatility Breakdown

| Volatility Regime | Resolved | Correct | Hit Rate | Brier |
| --- | ---: | ---: | ---: | ---: |
| Quiet | 386 | 270 | 69.9% | 0.2032 |
| Normal | 70 | 54 | 77.1% | 0.1745 |
| High | 97 | 70 | 72.2% | 0.1943 |
| Unknown | 1,348 | 986 | 73.1% | 0.1826 |

The model is currently best in normal volatility, but that sample is still small. Quiet markets are not automatically safer for profit because contract prices and fees still matter.

## Reliability Assessment

| Area | Assessment |
| --- | --- |
| 15m event prediction | Improving |
| 60m event prediction | Strong all-time, weaker recently |
| Probability calibration | Useful, not excellent |
| BUY / trade recommendations | Not reliable yet |
| Data collection | Running correctly |
| Database health | Repaired and currently OK |
| Historical feature training | Incomplete because feature table is empty |

## Main Risks

1. BUY calls have not proven profitable.
2. No resolved BUY calls in the last 7 days means the new stricter trade gate lacks recent evidence.
3. The 60 minute model's recent drop means the all-time 86.1% figure should not be treated as current trade confidence.
4. Historical backfill feature rows are not populated, so historical training is not fully using the stored BTC candle data.
5. Fees matter. A 2 cent transaction fee can turn small model edges into losing trades.

## Recommended Next Steps

1. Keep the current strict BUY gate.
   The old BUY calls were only 44.4% accurate all-time, so loosening the gate now would be risky.

2. Populate `historical_backfill_features`.
   The database has historical Kalshi markets and BTC candles, but the training feature table is empty. This is the most important data-engineering gap.

3. Add a trade-papering dashboard metric.
   Track hypothetical P&L for all skipped candidates that had positive edge, so the model can learn whether it is being too strict or correctly avoiding bad trades.

4. Split scoring by purpose.
   Show separate scores for:
   - Event direction accuracy
   - Trade recommendation accuracy
   - Fee-adjusted P&L
   - First-call accuracy
   - Updated-call accuracy

5. Treat 60 minute calls cautiously until recent hit rate recovers.
   The last 7 day 60 minute score is 78.8%, down from 89.3% in the prior 7 days.

## Bottom Line

The model is better than a demo, and the 15 minute event-prediction side is improving. But it is not yet a reliable money-making system.

Use it to monitor event direction and collect more data. Do not trust BUY calls with meaningful money until the resolved BUY hit rate rises above the trust threshold and the app shows positive fee-adjusted results over a real recent sample.
