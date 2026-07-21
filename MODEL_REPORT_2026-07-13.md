# Kalshi BTC Prediction Model Report

Generated from the running Docker app on 2026-07-13 20:32 PDT.

This report separates two things that are easy to confuse:

- Event prediction accuracy: whether the model called YES/NO correctly at event close.
- Trade accuracy: whether a suggested BUY would have been a good real-money trade after price, spread, and the 2 cent transaction fee.

The event model, especially 60 minute direction, is currently much stronger than the trade execution model. The app should not be trusted for real-money BUY calls until the BUY hit rate improves.

## Current Runtime Status

- App mode: `local-bayesian-fallback`
- BTC spot used by the snapshot: `$62,382.47` from Coinbase
- Main market source: Kalshi BTC event/contract data
- Live background worker: running
- BTC spot collection: every 1 second
- Prediction refresh: every 30 seconds
- Outcome sync: every 45 seconds
- History sync: every 300 seconds
- Learning mode: `online-logistic-calibration`
- Logged learning samples: `1,294`
- Pending samples: `2`
- Learning Brier score: `0.2447`
- Anthropic API status: not configured, so local fallback/professional local engine is being used
- Binance 1 minute source status: unavailable in this runtime because Binance returned HTTP 451; Coinbase 1 minute fallback is being used

## Model Architecture

The app is not a single model. It is an ensemble and gating system:

1. Kalshi market ingestion
   - Reads active 15 minute and 60 minute BTC contracts.
   - Reads YES/NO bid, ask, last price, strike, close time, and ladder contracts.
   - For 60 minute events, scans nearby `$100` strike ladder contracts.

2. BTC spot and price action
   - Records live BTC ticks locally.
   - Uses short-window BTC movement, local returns, volatility, projected close, RSI/MACD-style indicators, Bollinger position, VWAP deviation, and volume spike signals.

3. Historical outcome priors
   - Uses stored Kalshi resolved outcomes.
   - Current stored historical market sample count: `30,990`.
   - Current stored resolved outcome rows: `132,812`.

4. Feature-adjusted probability model
   - Uses price distance to target/strike.
   - Uses order-book imbalance.
   - Uses local price action probability.
   - Uses rule-based probability.
   - Uses market-implied probability.
   - Uses historical/ML calibration.

5. Professional local ensemble
   - Combines ridge-style prediction, logistic-style prediction, rule-based model, moving average, historical bucket, session-hour prior, market implied probability, Bayesian prior, and price-action probability.
   - Returns posterior probability, calibrated probability, confidence score, and suggested action.

6. First-call locking
   - The first event call is locked for official scoring.
   - Later live movement is shown as an updated diagnostic.
   - Hit rate is calculated from the first call, not from every changing live update.

7. Trade quality gate
   - Includes the 2 cent fee.
   - Requires minimum fee-adjusted edge.
   - Requires distance away from 50/50.
   - Blocks BUY calls when recent real-money-like BUY calls have weak hit rate.
   - Current trust threshold requires BUY hit rate of at least `58%`.
   - Current BUY hit rates are below that threshold, so BUY calls are blocked.

## Current Prediction Snapshot

### 15 Minute Event

- Contract: `KXBTC15M-26JUL132345-45`
- Target: `Target Price: $62,386.42`
- Close time: `2026-07-14T03:45:00Z`
- First locked event call: `YES`
- First locked YES probability: `54.5%`
- First locked NO probability: `45.5%`
- Confidence: low
- Latest diagnostic call: `NO`
- Latest diagnostic YES probability: `45.7%`
- Change from first call: YES moved `-8.8%`
- Projected BTC close: `$62,406.26`
- Projected range: `$62,133.52` to `$62,679.00`
- Trade decision: `SKIP TRADE`
- Best priced side shown: `NO`
- Model fair value: `46c`
- Ask: `43c`
- Fee-adjusted edge: `+0.5%`
- Professional posterior: `45.7% YES`
- Professional calibrated probability: `37.1% YES`
- Professional confidence score: `23.1`, low
- Professional action: `AVOID`

15 minute trade blockers:

- Resolved BUY hit rate is below the 58% real-money trust threshold.
- Recent BUY calls have been losing money.
- Recent BUY NO calls are below the side-specific trust threshold.
- Professional confidence score is too low.

### 60 Minute Event

- Contract: `KXBTCD-26JUL1400-T62299.99`
- First locked strike: `$62,300 or above`
- Close time: `2026-07-14T04:00:00Z`
- First locked event call: `YES`
- First locked YES probability: `66.8%`
- First locked NO probability: `33.2%`
- Confidence: medium
- Latest diagnostic strike: `$62,200 or above`
- Latest diagnostic call: `YES`
- Latest diagnostic YES probability: `69.3%`
- Change from first call: YES moved `+2.6%`
- Projected BTC close: `$62,445.40`
- Projected range: `$61,983.23` to `$62,907.57`
- Trade decision: `SKIP TRADE`
- Best priced side shown: `NO`
- Model fair value: `33c`
- Ask: `13c`
- Fee-adjusted edge: `+18.2%`
- Professional posterior: `69.3% YES`
- Professional calibrated probability: `53.8% YES`
- Professional confidence score: `50.1`, medium
- Professional action shown internally: `BUY NO`, but the final trade gate blocks it

60 minute trade blockers:

- Resolved BUY hit rate is below the 58% real-money trust threshold.
- Recent BUY calls have been losing money.
- Recent BUY NO calls are below the side-specific trust threshold.

### 60 Minute Nearby $100 Strike Ladder

Current ladder summary:

- Nearby strikes displayed: `9`
- Trusted BUY candidates: `0`
- Watch-only value candidates: `5`
- Positive-edge candidates: `9`

Rows:

| Strike | Rank | Label | Status | Fee Edge | YES Ask | NO Ask |
| --- | ---: | --- | --- | ---: | ---: | ---: |
| `$62,100 or above` | 8 | `WAIT NO` | wait for price | `+12.3%` | `98c` | `3c` |
| `$62,200 or above` | 2 | `WATCH NO` | watch only | `+22.8%` | `96c` | `5c` |
| `$62,300 or above` | 1 | `WATCH NO` | watch only | `+23.2%` | `93c` | `8c` |
| `$62,400 or above` | 6 | `WAIT NO` | wait for price | `+17.1%` | `80c` | `21c` |
| `$62,500 or above` | 7 | `WAIT NO` | wait for price | `+6.8%` | `51c` | `50c` |
| `$62,600 or above` | 9 | `WAIT YES` | wait for price | `+1.9%` | `24c` | `77c` |
| `$62,700 or above` | 5 | `WATCH YES` | watch only | `+20.0%` | `9c` | `92c` |
| `$62,800 or above` | 3 | `WATCH YES` | watch only | `+21.6%` | `4c` | `97c` |
| `$62,900 or above` | 4 | `WATCH YES` | watch only | `+20.8%` | `3c` | `98c` |

Important: `WATCH` is not a BUY instruction. It means the row has mathematical value before the trust gate, but the real-money BUY gate is still blocked.

## Performance From Beginning Of Stored Predictions

All-time stored model performance:

| Scope | Resolved | Correct | Hit Rate | Brier Score |
| --- | ---: | ---: | ---: | ---: |
| All horizons | `1,294` | `928` | `71.7%` | `0.1855` |
| 15 minute | `987` | `652` | `66.1%` | `0.2071` |
| 60 minute | `307` | `276` | `89.9%` | `0.1158` |

Trade-call performance:

| Scope | Resolved Trade Calls | Correct Trade Calls | Hit Rate |
| --- | ---: | ---: | ---: |
| BUY-like trade calls | `99` | `44` | `44.4%` |

This is the critical weak point. The event prediction model can be right while a trade still loses because of entry price, spread, fees, and bad side selection. Current BUY-call hit rate is not acceptable for real-money use.

## Performance By Volatility Regime

| Volatility Regime | Resolved | Correct | Hit Rate | Brier Score |
| --- | ---: | ---: | ---: | ---: |
| Quiet | `56` | `35` | `62.5%` | `0.2189` |
| Normal | `14` | `12` | `85.7%` | `0.1579` |
| High | `21` | `18` | `85.7%` | `0.1404` |
| Unknown | `1,203` | `863` | `71.7%` | `0.1850` |

The known volatility sample sizes are still small. The quiet-volatility performance is weaker than normal/high in this snapshot.

## Historical Data And Database Coverage

Database:

- Path inside Docker: `/app/data/cache/kalshi_btc_10d.sqlite3`
- Retention setting: `30` days
- Size: about `3.74 GB`

Tables:

| Table | Rows | Oldest | Newest |
| --- | ---: | --- | --- |
| `btc_ticks` | `53,885` | `2026-06-30 15:19:21 PDT` | `2026-07-13 20:33:02 PDT` |
| `historical_btc_candles` | `0` | `--` | `--` |
| `prediction_snapshots` | `7,770` | `2026-06-30 15:20:20 PDT` | `2026-07-13 20:32:25 PDT` |
| `forecast_predictions` | `1,341` | `2026-06-30 20:17:32 PDT` | `2026-07-13 20:32:25 PDT` |
| `contract_quotes` | `1,447,292` | `2026-06-30 15:20:20 PDT` | `2026-07-13 20:32:25 PDT` |
| `resolved_outcomes` | `132,812` | `2026-06-13 15:15:00 PDT` | `2026-07-13 20:30:34 PDT` |
| `historical_kalshi_markets` | `132,811` | `2026-07-01 08:55:35 PDT` | `2026-07-13 20:28:31 PDT` |
| `historical_backfill_features` | `0` | `--` | `--` |
| `session_hour_rates` | `24` | `2026-07-13 20:33:03 PDT` | `2026-07-13 20:33:03 PDT` |

Historical outcome summary:

| Series | Samples | YES Count | NO Count | YES Rate |
| --- | ---: | ---: | ---: | ---: |
| All BTC resolved markets | `30,990` | `16,079` | `14,911` | `51.9%` |
| 15 minute BTC | `192` | `89` | `103` | `46.4%` |
| 60 minute BTC daily ladder | `30,798` | `15,990` | `14,808` | `51.9%` |

## Current Model Signals

Current global inputs:

- Kalshi contracts scanned: `200`
- 30 day YES bias: bearish
- Local BTC tick samples used by price action: `1,077`
- 1 minute candle samples: `120`
- RSI 14: `63.0`
- MACD histogram: `16.86`
- 1 minute return: `+0.033%`
- 5 minute return: `+0.061%`
- Bollinger percent B: `0.920`
- VWAP deviation: `+0.022%`
- Volume label: low
- Trade flow: neutral
- Session-hour prior: `51.3% YES` from `5,761` samples
- Anomaly guard: not detected

15 minute blend weights:

- Strike distance: `32%`
- Kalshi mid: `16%`
- Rule baseline: `14%`
- Local price action: `24%`
- History/ML: `14%`

60 minute blend weights:

- Strike distance: `30%`
- Kalshi mid: `20%`
- Rule baseline: `14%`
- Local price action: `22%`
- History/ML: `14%`

## What Is Good

- 60 minute first-call event direction is currently strong: `89.9%` hit rate on `307` resolved events.
- Historical Kalshi resolved market coverage is large.
- Background collection is running.
- The app is correctly separating first locked call from later live diagnostic changes.
- The 60 minute ladder now shows multiple nearby `$100` strikes instead of hiding everything behind one selected call.

## What Is Weak

- Trade-call hit rate is weak: `44.4%`.
- 15 minute event hit rate is only `66.1%`, and the latest 15 minute call flipped from YES to NO after the first call.
- BUY/NO trade recommendations are blocked because recent BUY calls have lost money.
- Historical backfill features table is empty, so feature-level historical backtesting is not yet populated.
- Binance 1 minute candles are unavailable in this environment; the app is using Coinbase fallback.
- Known volatility regime sample sizes are still small.

## Practical Interpretation

Use the model this way right now:

- 60 minute event direction: useful as a probability signal.
- 60 minute ladder: useful for watching nearby `$100` strikes and understanding where value might appear.
- 15 minute calls: noisy, use caution.
- BUY calls: do not trust yet. The trade gate is correctly blocking them.
- `WATCH`: not a buy. It means there may be value, but the model has not earned real-money trust.
- `SKIP TRADE`: do not buy YES or NO.

The next meaningful milestone is not more event hit rate. It is getting the fee-adjusted BUY-call hit rate above `58%` on at least `100` to `200` resolved trade-like samples.

