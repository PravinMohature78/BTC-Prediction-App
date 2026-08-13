# Kalshi BTC Event Predictor

Docker-ready Kalshi BTC prediction project.

The app uses Kalshi public market data instead of scraping the chart page. It scans BTC Kalshi markets, fetches 30-day history/candlestick data where available, summarizes prediction-market sentiment, optionally asks Anthropic Claude for Bayesian inference, and exposes 15-minute and 1-hour Yes/No probabilities, projected BTC close values, and explicit buy/no-buy recommendations through a browser dashboard.

The dashboard separates two probability concepts:

- `Ends YES` / `Ends NO`: estimated chance the selected Kalshi event ultimately resolves YES or NO.
- `Raw model YES`: the pre-calibration model output before the local machine-learning calibration layer adjusts it.

## Project Layout

```text
backend/
  server.py                         Static file server + JSON API
  kalshi_predictor/
    kalshi_client.py                Kalshi public market-data client
    features.py                     Candlestick normalization and features
    anthropic_client.py             Optional Claude API inference
    database.py                     SQLite 10-day market data store
    market_summary.py               Kalshi summary metrics and simulation fallback
    model.py                        Ridge model + validation metrics
    learning.py                     Online logistic calibration from resolved Kalshi outcomes
    service.py                      Prediction orchestration and cache
    settings.py                     Environment configuration
frontend/
  index.html
  styles.css
  app.js
config/
  app.json
Dockerfile
docker-compose.yml
requirements.txt
```

## Run With Docker

```bash
docker compose up --build
```

`requirements.txt` is included for deployment compatibility. The current backend uses only the Python standard library, so no third-party runtime packages are installed.

Open:

```text
http://localhost:8080
```

For access from other devices outside your network, especially while your local machine is asleep, deploy the Docker app to an always-on server. See [REMOTE_ACCESS.md](REMOTE_ACCESS.md).

## Important Configuration

```bash
APP_HOST=0.0.0.0
APP_PORT=8080
ACCESS_USERNAME=admin
ACCESS_PASSWORD=
KALSHI_MARKET_TICKER=
KALSHI_LOOKBACK_DAYS=30
KALSHI_CANDLE_PERIOD=60
KALSHI_CACHE_TTL_SECONDS=10
DATABASE_PATH=data/cache/kalshi_btc_10d.sqlite3
DATA_RETENTION_DAYS=30
EVENT_FEE_DOLLARS=0.02
BACKGROUND_COLLECTOR_ENABLED=true
BACKGROUND_SPOT_SECONDS=1
BACKGROUND_PREDICTION_SECONDS=10
BACKGROUND_OUTCOME_SECONDS=45
BACKGROUND_HISTORY_SECONDS=300
OUTCOME_CHECK_LIMIT=120
FIRST_PREDICTION_STABILIZE_SECONDS=15
FIRST_PREDICTION_SAMPLE_SECONDS=5
FIRST_PREDICTION_MIN_SAMPLES=3
FIRST_PREDICTION_MAX_START_SECONDS=210
ANTHROPIC_API_KEY=
```

`KALSHI_MARKET_TICKER` is optional but recommended for production use. If empty, the backend first checks Kalshi BTC crypto series such as `KXBTCD`, then falls back to general market discovery. Exact ticker configuration is more reliable because Kalshi event names and available chart history change.

Current Kalshi BTC markets may have very little history immediately after opening. In that case the app does not fake confidence; it falls back to market-implied or locally computed probability and shows a warning.

Live predictions do not download Kalshi market history on every 10-second refresh. `TOP_MARKETS_FOR_HISTORY=0` keeps first-call latency low; historical learning comes from the SQLite backfill tables and resolved-outcome sync instead.

Claude inference is optional. Add `ANTHROPIC_API_KEY` in `.env` to enable server-side calls to `claude-sonnet-4-6`. Without a key, the app uses the local fallback model.

## Learning Loop

The app stores model outputs in `data/cache/prediction_log.jsonl`. A backend background collector runs inside Docker even when the browser is closed. It records BTC ticks, refreshes predictions, checks due Kalshi events for results (`yes` or `no`), writes resolved outcomes back to the log, and trains a small online logistic calibration model in `data/cache/calibration.json`.

This means the visible `Ends YES` / `Ends NO` percentages improve only after enough markets have resolved. Until then the app shows that ML is collecting outcomes.

The service also caches resolved historical Kalshi BTC markets in SQLite and blends those old outcomes into the current forecast with a shrinkage prior, so the model uses more than the current live quote.

For current events, the app treats the first locked prediction as the official call. New 15-minute events intentionally sample for about `FIRST_PREDICTION_STABILIZE_SECONDS` before that first call is locked. If the event is already past `FIRST_PREDICTION_MAX_START_SECONDS`, the app marks the event as a missed first-call window instead of creating a late scored prediction. Later model movement is shown as “changed since first call,” but dashboard hit rate and Brier score are calculated from the first locked prediction.

## 10-Day SQLite Store

The app also writes normalized data to:

```text
data/cache/kalshi_btc_10d.sqlite3
```

Docker persists that file through the existing mounted volume:

```yaml
./data/cache:/app/data/cache
```

The database keeps 10 days by default and prunes older rows automatically. It stores:

- `btc_ticks`: live BTC spot ticks from `/api/spot` and `/api/predict`.
- `prediction_snapshots`: compact prediction request snapshots.
- `forecast_predictions`: one normalized prediction row per event contract/horizon.
- `contract_quotes`: primary and 60-minute ladder Kalshi quote snapshots.
- `resolved_outcomes`: settled Kalshi results used for learning.
- `historical_kalshi_markets`: resolved Kalshi BTC markets pulled from old events for the historical prior.
- `historical_btc_candles`: cached Binance BTC 1-minute candles used by historical backfills.
- `historical_backfill_features`: leakage-safe training rows built from old Kalshi outcomes and BTC candles.

Use `DATA_RETENTION_DAYS` to change the retention window.

## API

```text
GET /api/health
GET /api/markets
GET /api/predict
GET /api/predict?force=1
GET /api/spot
GET /api/performance
GET /api/database
GET /api/backfill
GET /api/backfill?run=1&days=30
```

`/api/predict` returns:

- selected Kalshi market
- data mode
- candle coverage
- 15-minute forecast
- 1-hour forecast
- model validation metrics
- warning/fallback status

`/api/spot` is the lightweight live BTC ticker path used by the prediction page every second. It updates the displayed BTC price without changing the locked single prediction for the current Kalshi event.

`/api/database` returns the SQLite path, retention setting, file size, and row counts for each database table.

`/api/backfill` returns the historical backfill status and stored feature-row counts. Add `run=1` to start a background backfill. `days` is clamped to 1-90 days. For a small smoke test, use `max_events_per_series`, for example:

```text
GET /api/backfill?run=1&days=30&max_events_per_series=20
```

`/api/performance?refresh=1` forces an immediate result sync. Normal dashboard loads stay fast and use locally cached results while the background collector keeps syncing.

## Historical Backfill

The backfill job pulls resolved Kalshi BTC events, caches Binance BTC 1-minute candles around each event, and stores feature rows using only candles available before the event prediction time. This avoids future leakage when backtesting old events. After enough similar rows exist, the live prediction blend uses a `historical_backfill` prior based on matching target distance and recent momentum.

Run inside Docker:

```bash
docker compose exec kalshi-btc-predictor python -m backend.kalshi_predictor.historical_backfill --days 90
```

Or run the wrapper:

```bash
docker compose exec kalshi-btc-predictor python scripts/backfill_history.py --days 90
```

## Observability

The default stack exposes app metrics at `/metrics`, routes them through OpenTelemetry Collector, stores them in Prometheus, and shows them in Grafana at `http://localhost:3000`.

Telemetry flow:

```text
kalshi-btc-predictor /metrics
  -> OpenTelemetry Collector prometheus receiver
  -> OpenTelemetry Collector prometheus exporter :9464
  -> Prometheus
  -> Grafana
```

The OpenTelemetry Collector also tails app JSON logs from `data/cache/logs/*.jsonl` through a `filelog` receiver and accepts future OTLP telemetry on local ports:

```text
OTLP gRPC: http://127.0.0.1:4317
OTLP HTTP: http://127.0.0.1:4318
Collector health: http://127.0.0.1:13133
```

Prometheus scrapes the collector's Prometheus exporter inside Docker at `otel-collector:9464/metrics`.

The collector config is in:

```text
config/otel-collector.yml
```

Elastic log search is available as an optional Docker Compose profile. The app writes ECS-shaped JSON lines to:

```text
data/cache/logs/app.jsonl
```

Start Elasticsearch, Kibana, and Filebeat locally:

```bash
docker compose --profile elastic up -d
```

Kibana runs at:

```text
http://localhost:5601
```

Create a Kibana data view for:

```text
kalshi-btc-app-logs-*
```

Useful log fields include:

- `event.action`
- `btc.horizon_minutes`
- `btc.ticker`
- `btc.first_call.side`
- `btc.updated_call.side`
- `btc.prediction.changed`
- `btc.trade.decision`
- `btc.trade.blockers`
- `http.response.status_code`

For local safety, Elasticsearch and Kibana ports are bound to `127.0.0.1` and the Elastic services are not started unless the `elastic` profile is enabled. Do not expose those ports publicly without enabling Elastic security and credentials.

## Fee-Aware Buy Calls

The prediction page shows separate buy recommendations for the 15-minute event and the 60-minute strike ladder. A `BUY YES` or `BUY NO` call is only shown when the model finds executable value after subtracting the configured Robinhood-style transaction fee. Otherwise the app says `NO BUY` and explains the current ask, fee, and entry-alert price separately.

```text
fee-adjusted edge = model fair probability - Kalshi ask - EVENT_FEE_DOLLARS
```

The app treats asks below 1¢ and asks at 100¢ as non-executable, so it will not recommend fake zero-cost trades. Each card includes the projected BTC close value/range, the max buy price, early sell threshold, or a no-buy instruction. Early sell plans assume a second transaction fee.

## Accuracy Notes

This project is built like a real prediction tool, not a demo:

- It trains from Kalshi market candlesticks.
- It validates on a holdout/walk-forward slice.
- It reports hit rate and mean absolute error.
- It falls back to market-implied probability when Kalshi returns too few candles.
- It pulls probabilities toward 50% when validation does not show edge.
- It records predictions, resolved outcomes, and fee-adjusted bet calls to the 10-day SQLite store.

No model can guarantee short-horizon crypto event accuracy. For better production accuracy, add more signals:

- BTC spot/derivatives candles
- order book depth
- Kalshi order book imbalance
- trade flow
- realized volatility regime
- funding/liquidation data
- news/macro event filters

## Kalshi Data Source

The project uses the Kalshi public market-data API base:

```text
https://external-api.kalshi.com/trade-api/v2
```

Relevant public endpoints used by the service:

- `/markets`
- `/markets/{ticker}`
- `/markets/{ticker}/candlesticks`

Kalshi documentation: [docs.kalshi.com](https://docs.kalshi.com/)
