# Architecture

```mermaid
flowchart LR
  Browser["Frontend dashboard"]
  API["Python HTTP API"]
  Client["Kalshi client"]
  Model["Prediction service<br/>Kalshi summary + Claude/local model"]
  DB["SQLite 10-day store<br/>data/cache/kalshi_btc_10d.sqlite3"]
  Claude["Anthropic Claude API<br/>optional"]
  Spot["CoinGecko BTC spot"]
  Kalshi["Kalshi public API"]

  Browser --> API
  API --> Model
  Model --> Client
  Model --> Claude
  Model --> Spot
  Model --> DB
  Client --> Kalshi
  Kalshi --> Client
  Model --> API
  API --> Browser
```

## Runtime Flow

```mermaid
sequenceDiagram
  participant UI as Frontend
  participant API as Backend API
  participant K as Kalshi API
  participant M as Model

  UI->>API: GET /api/predict
  API->>K: Fetch BTC markets
  API->>K: Fetch history or candlesticks for top markets
  API->>M: Compute Kalshi summary metrics
  API->>M: Add BTC spot price
  M->>M: Call Claude if key is configured
  M->>M: Use local fallback if Claude is unavailable
  M->>M: Store BTC ticks, predictions, quotes, and outcomes in SQLite
  M-->>API: 15m and 1h Yes/No probabilities + recommendation
  API-->>UI: JSON forecast payload
```

## Components

| Component | Role |
| --- | --- |
| `backend/server.py` | Serves static frontend and API routes. |
| `kalshi_client.py` | Fetches Kalshi markets, selected market details, and candlesticks. |
| `features.py` | Normalizes Kalshi candles for history fallback. |
| `market_summary.py` | Computes contracts scanned, avg YES/NO, volume, resolution rate, volatility index, and 30d bias. |
| `anthropic_client.py` | Calls Claude with a strict JSON prompt when `ANTHROPIC_API_KEY` is set. |
| `database.py` | Maintains the 10-day SQLite store for BTC ticks, prediction rows, Kalshi quotes, and outcomes. |
| `model.py` | Retained local regression utilities for candle-rich markets. |
| `service.py` | Coordinates discovery, summary, Claude/local fallback, recommendation, caching, and response formatting. |
| `frontend/app.js` | Calls the backend and renders the dashboard. |

## Fallback Logic

If Kalshi history is unavailable, the service falls back to Kalshi series candlesticks. If Kalshi itself is unavailable, it uses the last cached snapshot or simulated market data in the configured ranges. If Claude is unavailable or returns invalid JSON, the service computes a local Bayesian-style prediction from the Kalshi summary.

## Docker Boundary

The container exposes one HTTP port:

```text
8080
```

Everything else runs inside the same container. There are no Python package dependencies beyond the standard library.

Runtime data is persisted by the Docker volume:

```text
./data/cache:/app/data/cache
```

The SQLite database file is `data/cache/kalshi_btc_10d.sqlite3`.
