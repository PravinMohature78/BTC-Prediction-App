# BTC Kalshi Prediction Model Evolution Report

Generated: 2026-08-07, America/Los_Angeles

This report summarizes the model work from the first available project history through the current deployed Docker app. It focuses on changes made to improve prediction quality, calibration, historical learning, trade gating, dashboard clarity, and monitoring.

Important distinction:

- Event-call accuracy means whether the model called the Kalshi event result as YES or NO.
- Trade profitability means whether a BUY YES or BUY NO entry was profitable after price, spread, and the 2 cent transaction fee.

The event-call model is measurable and currently useful as a directional signal. The trade model is still not profitable enough to trust with real money.

## Current Bottom Line

Current live model status from `/api/performance`:

| Scope | Resolved | Correct | Hit Rate | Brier Score |
| --- | ---: | ---: | ---: | ---: |
| All first-call events | 1,956 | 1,428 | 73.0% | 0.1916 |
| 15 minute first-call events | 1,276 | 903 | 70.8% | 0.1973 |
| 60 minute first-call events | 680 | 525 | 77.2% | 0.1809 |

Current fee-adjusted trade status:

| Scope | Resolved BUY-like Calls | Correct | Hit Rate | Total P&L After Fee |
| --- | ---: | ---: | ---: | ---: |
| All trusted BUY calls | 20 | 8 | 40.0% | -$3.11 |
| 15 minute trusted BUY calls | 10 | 3 | 30.0% | -$2.25 |
| 60 minute trusted BUY calls | 10 | 5 | 50.0% | -$0.86 |

Conclusion: the current system is better at predicting event direction than making profitable trades. The strict trade gate is correctly blocking many trades, but the existing resolved BUY sample is still negative after fees.

## Timeline Of Model Improvements

### 1. First Runtime Baseline: 2026-07-13 Model Report

The earliest model report in the project documented the first serious runtime baseline.

Key capabilities at that point:

- Local Bayesian fallback model when Claude was not configured.
- Kalshi BTC market and contract ingestion.
- Separate 15 minute and 60 minute event forecasts.
- Live BTC spot collection every second.
- Background worker collecting predictions and resolved outcomes.
- Online logistic calibration from resolved Kalshi outcomes.
- First-call locking so hit rate scores one prediction per event.
- Explicit split between event probability and trade recommendation.
- Fee-aware recommendation logic using the 2 cent transaction fee.

Baseline performance from that report:

| Scope | Resolved | Correct | Hit Rate | Brier |
| --- | ---: | ---: | ---: | ---: |
| All horizons | 1,294 | 928 | 71.7% | 0.1855 |
| 15 minute | 987 | 652 | 66.1% | 0.2071 |
| 60 minute | 307 | 276 | 89.9% | 0.1158 |

Baseline weakness:

- BUY-like trade calls were only 44.4% accurate.
- Historical backfill feature table was empty.
- Event accuracy was much better than real trade profitability.

### 2. Initial Project Build: 2026-07-20

Commit: `c23c444 Initial commit without datasets`

This established the full Docker-ready app rather than a static demo.

Major model-related capabilities added:

- Docker backend and frontend app.
- Kalshi public API client.
- Market summary pipeline.
- Ridge/local model components.
- Online learning layer.
- SQLite storage for predictions, quotes, outcomes, and historical markets.
- 15m and 60m prediction pages.
- Dashboard for performance and prediction history.
- Ask/query page.
- Historical backfill scripts.
- Optional Claude/Anthropic prediction wrapper.
- Remote access documentation.
- Architecture and model reports.

Why it mattered:

- Moved the project from a single visible prediction page into a real data-collecting prediction system.
- Started preserving model outputs and outcomes so future calibration could happen.

### 3. Production EV Transformation: 2026-07-20

Commit: `f91897c repair 1`

This pass focused on expected value and historical learning.

Changes:

- Added stored historical feature backfill from local SQLite data.
- Reconstructed historical prediction-time features without using future data.
- Added leakage-safe feature rows using candles at or before the prediction timestamp.
- Added historical feature table support.
- Added backfill tests.
- Added production EV transformation report.

Feature groups built from history:

- BTC price at prediction time.
- BTC close at event close.
- Distance to target/strike.
- 1m, 5m, 15m, and 60m returns.
- 15m and 60m realized volatility.
- RSI-14.
- MACD histogram.
- Bollinger position.
- VWAP deviation.
- Volume spike multiplier.

Why it mattered:

- The model could start learning from old Kalshi events using structured features instead of relying mostly on current quote data.
- This reduced future leakage risk in backtests.

### 4. Backfill And Paper Metrics: 2026-07-26

Commit: `13e2c9b Improve model backfill and paper trading metrics`

This pass made the historical and paper-trading workflow more useful.

Changes:

- Improved historical backfill job.
- Added dashboard time filters.
- Added better paper trading metrics.
- Improved historical sync and background model usage.
- Added frontend display for paper-trade results.
- Added tests for dashboard filters and signal features.
- Updated `.env` defaults for faster model learning and larger data windows.

Important config direction from this phase:

- `FIRST_PREDICTION_STABILIZE_SECONDS` reduced for faster first-call availability.
- `BACKGROUND_HISTORY_SECONDS` moved toward a 5 minute refresh cadence.
- `DATA_RETENTION_DAYS` increased to 30 days.
- Exact Kalshi ticker configuration encouraged to avoid stale market selection.

Why it mattered:

- The dashboard became a scoring system, not just a display.
- The app could track whether trade recommendations were actually working after fees.

### 5. Prometheus Monitoring: 2026-07-26

Commit: `068871f Add Prometheus monitoring stack`

This pass added observability.

Changes:

- Added `/metrics` endpoint.
- Added Prometheus configuration.
- Added Grafana dashboard provisioning.
- Added alert rules.
- Added metrics collector tests.

Why it mattered:

- Model health, collector activity, database counts, hit rate, and trade/P&L metrics became observable outside the app UI.
- This made it easier to notice stale data, background collector issues, and degraded model performance.

### 6. Historical ML Trade Gating: 2026-08-04

Commit: `da33b94 Improve historical ML trade gating`

This pass made trade recommendations stricter.

Changes:

- Added historical EV gate.
- Added side-specific and price-bucket trade evidence.
- Added historical feature model checks before allowing BUY.
- Added model trust thresholds based on sample count and hit rate.
- Added session/hour and volatility-aware trade policy checks.
- Added detailed blockers and notes explaining why a BUY is blocked.
- Added database repair script.
- Added tests for database and signal features.

Why it mattered:

- The app stopped treating positive mathematical edge as enough.
- It now asks whether similar trades historically made money after fees.
- This is why the app often says `NO BUY` even when the event prediction is confident.

### 7. First-Call Lock And Scoring Repair: 2026-08-07

Uncommitted working-tree change at report time.

This pass fixed a critical data-quality issue: some 15m warmup predictions could enter history and make it look like the first call changed mid-event.

Changes:

- `OnlineCalibrator.record_prediction()` skips unofficial 15m warmup forecasts.
- Existing locked first-call rows no longer overwrite first probability, side, ticker, strike, BTC-at-call, or first bet fields.
- `TenDayStore.record_prediction_payload()` ignores unofficial 15m forecasts before writing scored rows or paper trades.
- `TenDayStore.sync_prediction_log()` ignores legacy unlocked 15m rows instead of importing them into SQLite.
- `learning_rows()` excludes `15m locked_at IS NULL` rows from hit-rate/model views.
- Recent probability helpers also exclude unlocked 15m rows.
- Dashboard now exposes and displays `lockedAt`, `isOfficialFirstCall`, and `firstCallStatus`.
- Added regression tests for pending calls, locked-call preservation, legacy row promotion, and scoring exclusion.

Verification:

- Backend tests passed: 45.
- Frontend syntax check passed.
- Docker app rebuilt and restarted.
- Recent 15m dashboard rows now show `isOfficialFirstCall: true` and `lockedAt`.

Why it mattered:

- First-call hit rate is now more honest.
- Warmup rows no longer pollute 15m scoring.
- Updated calls can still move during the event, but they are shown separately from the frozen first call.

## Current Data Coverage

Current live database status from `/api/database`:

| Table | Rows |
| --- | ---: |
| `btc_ticks` | 27,287 |
| `historical_btc_candles` | 76,308 |
| `prediction_snapshots` | 7,271 |
| `forecast_predictions` | 2,511 |
| `contract_quotes` | 1,337,709 |
| `paper_trades` | 2,229 |
| `resolved_outcomes` | 241,432 |
| `historical_kalshi_markets` | 241,430 |
| `historical_backfill_features` | 209,322 |
| `session_hour_rates` | 24 |

Historical backfill feature coverage:

| Horizon | Rows | YES Count | YES Rate | Distance Rule Hit Rate |
| --- | ---: | ---: | ---: | ---: |
| 15 minute | 4,522 | 2,242 | 49.6% | 60.6% |
| 60 minute | 204,800 | 106,464 | 52.0% | 99.1% |
| All | 209,322 | 108,706 | 51.9% | 98.3% |

Important note: the 60m distance-rule hit rate is not directly tradable. Many 60m strike ladder rows are far away from price and easy to classify after distance is considered. The useful question is whether a specific contract is underpriced after fees, not simply whether the final close is above or below a far-away strike.

## Current Model Architecture

The app is an ensemble and gating system, not one single model.

### Data Inputs

- Kalshi BTC contract data: ticker, strike, close time, bid/ask, last price, result.
- Live BTC spot ticks.
- Historical Kalshi markets.
- Historical BTC 1 minute candles.
- Local prediction log.
- SQLite forecast/outcome tables.
- Optional Anthropic/Claude response when configured.

### Prediction Layers

1. Base probability model
   - Starts from local Bayesian/ridge-style probability and Kalshi market context.

2. Feature adjustment
   - Uses distance to strike, volatility, order-book imbalance, short-term returns, RSI/MACD, Bollinger/VWAP, and price action.

3. Historical backfill prior
   - Looks up similar historical events by horizon, distance, and momentum.

4. Online calibration
   - Trains from resolved first-call outcomes.
   - Produces calibrated probability and Brier score.

5. Professional/local ensemble
   - Combines rule model, calibrated model, session hour, price action, historical backfill, and market-implied signals.

6. First-call locking
   - Freezes one official call for the event.
   - Tracks updated call separately.

7. Trade gate
   - Requires fee-adjusted edge.
   - Checks side-specific history.
   - Checks bucket-level trade EV.
   - Blocks trades when confidence or historical profitability is weak.

## Current Performance By Volatility

| Volatility Regime | Resolved | Correct | Hit Rate | Brier |
| --- | ---: | ---: | ---: | ---: |
| Quiet | 844 | 595 | 70.5% | 0.2009 |
| Normal | 161 | 115 | 71.4% | 0.2007 |
| High | 200 | 134 | 67.0% | 0.2121 |
| Unknown | 751 | 584 | 77.8% | 0.1739 |

Interpretation:

- High volatility remains weaker.
- Unknown regime looks strong partly because older rows had less detailed volatility tagging.
- The model should avoid treating quiet markets as automatically profitable, because fees and contract prices still dominate trade P&L.

## What Improved Since The Start

1. Data collection improved from ad hoc prediction display to a persistent background collector.
2. Historical Kalshi markets are now stored locally.
3. Historical BTC candles are cached locally.
4. Historical feature rows are now available and leakage-safe.
5. The model uses old outcomes, not only current live price.
6. The dashboard separates event call from trade recommendation.
7. Paper trading and fee-adjusted P&L are tracked.
8. 15m and 60m hit rates are split.
9. Dashboard filters allow horizon/date/time/status analysis.
10. 60m strike ladder recommendations became dynamic and price-aware.
11. First-call locking prevents multiple mid-event predictions from being scored as separate calls.
12. Warmup 15m calls are excluded from official scoring.
13. Prometheus/Grafana monitoring was added.
14. Database repair and integrity checks were added.
15. Trade gates became stricter and more explainable.

## What Is Still Weak

### 1. BUY calls are not profitable yet

The current resolved trusted BUY sample is negative:

- 20 resolved trusted BUY calls.
- 8 correct.
- 40.0% hit rate.
- -$3.11 total P&L after fees.

### 2. 15m event accuracy is not enough by itself

15m first-call event hit rate is 70.8%, but 15m trusted BUY hit rate is only 30.0%.

That means the model can often be directionally right while still selecting bad entry prices or bad sides for trading.

### 3. Historical feature model is useful but not decisive

The 15m historical feature table has 4,522 rows, but the 15m distance-rule baseline is only about 60.6%. That is useful signal, not a standalone edge.

### 4. Trade sample size is still small

There are only 20 resolved trusted BUY calls in the current scoring set. That is not enough to declare the trade model reliable.

### 5. Fees are harsh

A 2 cent fee makes many small apparent edges untradable. Even high hit-rate buckets can lose money if the ask price is too high.

## Current Trust Assessment

| Area | Status |
| --- | --- |
| 15m event direction | Useful but not trade-safe |
| 60m event direction | Better hit rate, still not direct profit |
| First-call scoring | Much more reliable after 2026-08-07 fix |
| Historical data coverage | Stronger than before |
| Online calibration | Active and trained from SQLite rows |
| Trade recommendations | Not reliable yet |
| Paper P&L | Negative |
| Monitoring | Available through Prometheus/Grafana |

## Recommended Next Improvements

1. Keep paper trading only until BUY calls show positive P&L over at least 100 resolved trusted trades.
2. Add stricter entry-price filters for 15m, especially near expiry.
3. Train a separate trade-selection model from `paper_trades`, not just event outcomes.
4. Add side-specific calibration: separate YES and NO reliability curves.
5. Add time-to-close buckets to model training, not only trade gating.
6. Add market-regime drift detection so old 60m performance does not overrule recent weakness.
7. Make the dashboard show EV by bucket: side, ask range, horizon, volatility, and time-to-close.
8. Keep first-call hit rate and updated-call hit rate separate forever.

## Final Read

The model has improved substantially as a prediction system:

- It collects more data.
- It learns from historical outcomes.
- It has leakage-safe backfill features.
- It has online calibration.
- It has first-call locking.
- It tracks real fee-adjusted trade outcomes.
- It now avoids scoring unstable 15m warmup predictions.

But it has not yet become a profitable trading system. The clearest evidence is the trusted BUY P&L: it is still negative after fees. The next real milestone is not higher event hit rate; it is positive paper-trade P&L over a larger resolved sample.
