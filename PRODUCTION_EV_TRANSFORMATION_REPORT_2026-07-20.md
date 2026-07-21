# Production EV Transformation Report

Generated: 2026-07-20, America/Los_Angeles

## Purpose

This report documents the first production-grade improvement pass for the BTC Kalshi prediction engine.

The goal is not to maximize raw prediction accuracy or promise fixed daily profit. The goal is to improve long-term, fee-adjusted expected value through better calibration, historical learning, stricter trade gating, and explainable recommendations.

## Starting Point

Before this pass, the model had these key issues:

| Area | Status Before |
| --- | --- |
| Overall first-call event accuracy | 72.6% |
| 15m recent accuracy | Improving, about 72.8% last 7 days |
| 60m recent accuracy | Declining, about 78.8% last 7 days |
| Overall Brier score | About 0.187 |
| BUY recommendation accuracy | 44.4% |
| Resolved BUY calls in last 7 days | 0 |
| Historical feature table | 0 rows |
| Historical prior availability | Mostly unavailable |
| Main risk | Event direction looked useful, but trade recommendations were not profitable enough after fees |

## Root Causes Of Poor BUY Performance

### 1. Event Accuracy Was Being Confused With Trade Edge

The model can be correct about the event result and still recommend a bad trade if the market price is too expensive.

Example:

```text
Event probability says YES is likely.
But YES ask price + fee is already higher than the model fair value.
The event call may be right, but the trade has negative EV.
```

This is why the system must keep two separate outputs:

- Event direction prediction
- Trade recommendation

### 2. Historical Feature Backfill Was Empty

The `historical_backfill_features` table had 0 rows.

That meant the live model had stored historical Kalshi outcomes and BTC candles, but could not use them as structured prediction-time feature rows.

Impact:

- Historical bucket priors were often unavailable.
- Similar historical event matching was weak.
- The model leaned too much on current market state and live implied prices.
- Trade thresholds lacked enough historical evidence.

### 3. BUY Calls Had Weak Historical Evidence

All-time resolved BUY calls:

| Metric | Value |
| --- | ---: |
| Resolved BUY calls | 99 |
| Correct BUY calls | 44 |
| BUY hit rate | 44.4% |

That is below the trust gate and below what is needed after a 2 cent transaction fee.

### 4. Recent 60m Concept Drift

The 60m event model remains strong all-time, but recent performance weakened.

| Window | 60m Hit Rate | Brier |
| --- | ---: | ---: |
| All-time | 86.0% | 0.1356 |
| Recent 7 day period from prior report | 78.8% | 0.1707 |

This suggests market regime drift or calibration drift. A model that worked well historically may not have the same edge under current conditions.

### 5. Fees Make Small Edges Untradable

The app uses a 2 cent transaction fee.

At minimum:

```text
break-even fair value > ask price + fee
```

For real edge, the model needs a buffer above break-even. A tiny apparent edge is not enough.

## Implemented Improvements

### Improvement 1: Stored Historical Feature Backfill

Implemented a no-network historical backfill path:

```bash
python -m backend.kalshi_predictor.historical_backfill --from-store --days 30
```

This builds feature rows from:

- Stored `historical_kalshi_markets`
- Stored `historical_btc_candles`

It does not call Kalshi, Binance, or Coinbase.

### Improvement 2: Leakage-Safe Feature Reconstruction

For each historical market, the feature builder reconstructs the prediction-time feature vector using only candles at or before:

```text
prediction_ts = close_ts - horizon_minutes
```

This prevents future price leakage.

Features populated include:

- BTC price at prediction time
- BTC close value at event close
- Distance to target price
- 1m / 5m / 15m / 60m returns
- 15m / 60m realized volatility
- RSI-14
- MACD histogram
- Bollinger position
- VWAP deviation
- Volume spike multiplier
- Time/horizon metadata

### Improvement 3: Fast Cached Feature Builder

The builder caches repeated event-time BTC contexts.

This matters because 60m Kalshi events have many strike contracts at the same close time. Without caching, the same BTC indicators would be recalculated thousands of times.

### Improvement 4: Historical Prior Index

Added a SQLite index for live historical-prior lookup:

```sql
CREATE INDEX IF NOT EXISTS idx_backfill_horizon_distance
ON historical_backfill_features(horizon_minutes, price_distance_pct, prediction_ts);
```

Without this, live predictions could scan the full feature table repeatedly, especially across the 60m strike ladder.

### Improvement 5: Regression Tests

Added test coverage confirming that:

- Stored historical markets can build backfill features without a network client.
- Feature rows use candles before prediction time, not future candles.
- Backfill feature stats are recorded correctly.

Test status:

```text
24 tests passed
```

## Before And After

### Historical Feature Table

| Metric | Before | After |
| --- | ---: | ---: |
| `historical_backfill_features` rows | 0 | 108,974 |
| 15m feature rows | 0 | 2,348 |
| 60m feature rows | 0 | 106,626 |
| Stored historical prior | Mostly unavailable | Available |
| SQLite quick check | OK | OK |

### Backfill Feature Distribution

| Horizon | Rows | YES Count | YES Rate |
| --- | ---: | ---: | ---: |
| 15m | 2,348 | 1,167 | 49.7% |
| 60m | 106,626 | 55,329 | 51.9% |
| Total | 108,974 | 56,496 | 51.8% |

### Historical Distance Rule Baseline

| Horizon | Samples | Correct | Hit Rate |
| --- | ---: | ---: | ---: |
| 15m | 2,346 | 1,443 | 61.5% |
| 60m | 106,626 | 105,558 | 99.0% |

Important: the 60m distance-rule number is not a tradable edge by itself. Many 60m ladder contracts are far from the final price and become obvious after distance is known. This baseline is useful for feature calibration, not as a standalone trading strategy.

### Live Historical Prior Availability

After the backfill, direct prior checks return usable historical samples.

Examples:

| Horizon | Distance | Prior YES Rate | Raw YES Rate | Samples | Source |
| --- | ---: | ---: | ---: | ---: | --- |
| 15m | +0.05% | 48.7% | 48.6% | 658 | distance + momentum |
| 15m | -0.05% | 57.4% | 57.8% | 313 | distance + momentum |
| 60m | +0.10% | 36.9% | 36.2% | 293 | distance + momentum |
| 60m | -0.10% | 67.1% | 68.0% | 297 | distance + momentum |
| 60m | +1.00% | 4.5% | 3.8% | 1,000 | distance + momentum |

Fresh forced prediction after the change confirmed historical prior usage:

| Horizon | Similar Historical Samples | Prior Source |
| --- | ---: | --- |
| 15m | 752 | distance + momentum |
| 60m | 179 | distance + momentum |

## Current Model Score After This Pass

| Metric | Value |
| --- | ---: |
| Total predictions | 1,912 |
| Resolved predictions | 1,910 |
| Correct predictions | 1,385 |
| Overall hit rate | 72.5% |
| Overall Brier score | 0.1874 |
| Trained samples | 1,910 |
| BUY-call hit rate | 44.4% |

By horizon:

| Horizon | Resolved | Correct | Hit Rate | Brier |
| --- | ---: | ---: | ---: | ---: |
| 15m | 1,440 | 981 | 68.1% | 0.2044 |
| 60m | 470 | 404 | 86.0% | 0.1356 |

## Statistical Significance

The historical backfill table population is a data availability improvement, not yet a proven profitability improvement.

What is statistically meaningful now:

- The model now has 108,974 leakage-safe historical feature rows available.
- Historical priors now return hundreds to 1,000 comparable samples for common distance/momentum buckets.
- The previous empty-feature-table failure is fixed.

What is not statistically proven yet:

- That BUY recommendations are profitable after fees.
- That the new historical prior improves live trade P&L.
- That recent 60m degradation is solved.

The next validation needs to compare trade strategies on a holdout set, not just event-direction accuracy.

## Remaining Limitations

1. No full paper-trading engine exists yet.
2. No fee-adjusted P&L curve is tracked for skipped positive-edge candidates.
3. No model ensemble benchmark has been completed.
4. No reliability curve or calibration error dashboard has been added yet.
5. Full forced prediction refresh can still take over 2 minutes because of external market scanning and Kalshi data loading.
6. BUY-call sample size after the stricter gate is still too small.

## Prioritized Roadmap

### Priority 1: Paper Trading Engine

Track every candidate trade, including skipped ones.

Required outputs:

- Candidate side
- Ask price
- Fair value
- Fee-adjusted EV
- Outcome
- Hypothetical P&L
- Strategy label

Compare:

- Current strict strategy
- Conservative strategy
- Aggressive strategy
- Adaptive strategy

### Priority 2: Backtest Strategy Thresholds

Use the new `historical_backfill_features` table to optimize thresholds by:

- Horizon
- Distance-to-strike bucket
- Volatility regime
- Momentum direction
- Time to close
- Liquidity/spread where available

### Priority 3: Calibration Dashboard

Add:

- Reliability buckets
- Calibration error
- Brier by horizon
- Brier by volatility
- Confidence distribution
- Rolling 24h / 7d / 30d performance

### Priority 4: Model Benchmarking

Benchmark simple models before adding complexity:

- Current local calibrated model
- Logistic regression
- Historical bucket model
- Market-implied probability blend
- Weighted ensemble

Use holdout evaluation and fee-adjusted EV, not only hit rate.

### Priority 5: Risk Management

Add stake control only after trade EV is proven:

- Fixed stake
- Fractional Kelly
- Daily stop loss
- Maximum open exposure
- Consecutive loss lockout

## Bottom Line

This pass fixed the biggest data-engineering gap: the model now has a large leakage-safe historical feature table and can use historical priors in live predictions.

This should improve calibration and reduce blind reliance on live market-implied prices, but it does not prove profitability yet.

The system is closer to a production EV engine, but the next decisive step is paper-trading/backtesting every candidate trade and measuring fee-adjusted P&L.
