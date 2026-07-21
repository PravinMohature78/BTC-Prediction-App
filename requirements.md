# Codex Task: Rewrite `backend/kalshi_predictor/anthropic_client.py`

## Context — what this project does

This is a Docker-based Python backend that predicts Bitcoin price events on Kalshi
prediction markets. It:
- Fetches BTC Kalshi market data via the Kalshi public API
- Trains a Ridge regression model on 30-day Kalshi candlestick history
- Optionally calls the Anthropic Claude API for a Bayesian second-opinion inference
- Returns 15-minute and 1-hour YES/NO probability forecasts with fee-adjusted buy recommendations

The entire backend uses **only the Python standard library** — no third-party packages
(no requests, no httpx, no pandas, no numpy). Use `urllib.request` for HTTP,
`json` for parsing, `sqlite3` for the database, `datetime` for time.

---

## File to modify

**`backend/kalshi_predictor/anthropic_client.py`**

This file currently:
1. Accepts a `market_summary` dict (Kalshi sentiment data) and an optional `ridge_prediction` float
2. Builds a text prompt summarising Kalshi market data
3. POSTs to `https://api.anthropic.com/v1/messages` using `urllib.request`
4. Parses the response and returns a structured dict in a specific JSON format (see below)

**Do not change the function signature of the public entry point** or the output JSON
format. Only enrich the prompt sent to Claude and add helper functions that supply
the new context fields.

---

## Project file map (for reference — do not modify these files)

```
backend/
  kalshi_predictor/
    anthropic_client.py   ← MODIFY THIS FILE
    database.py           ← read for SQLite path and table schema
    learning.py           ← writes calibration.json; read schema from here
    service.py            ← calls anthropic_client; passes market_summary dict
    settings.py           ← contains DATABASE_PATH, DATA_DIR, ANTHROPIC_API_KEY
    model.py              ← Ridge model; not modified
    features.py           ← feature engineering; not modified
    kalshi_client.py      ← Kalshi API client; not modified
    market_summary.py     ← builds market_summary dict; not modified
data/
  cache/
    kalshi_btc_10d.sqlite3   ← SQLite DB (path from settings.DATABASE_PATH)
    calibration.json          ← written by learning.py
    prediction_log.jsonl      ← not needed here
```

---

## Existing public function signature — do not change

```python
def get_claude_prediction(
    market_summary: dict,
    ridge_prediction: float | None = None,
    btc_spot: float | None = None,
    target_price: float | None = None,
    close_ts: float | None = None,   # Unix timestamp of Kalshi event close
) -> dict:
    """
    Returns a prediction dict. Never raises — returns a fallback dict on any error.
    """
```

> `btc_spot`, `target_price`, and `close_ts` are already passed by `service.py` but
> currently unused in the prompt. Wire them up.

---

## New context fields to add to the Claude prompt

Add the following six fields to the prompt text sent to Claude. Each section below
specifies the exact source, computation, and fallback.

---

### 1. `price_distance_pct`

**What it is:** How far BTC spot must move (as a %) to cross the Kalshi event
target. Positive = BTC must rise; negative = BTC must fall.

**Computation:**
```python
if btc_spot and target_price and btc_spot > 0:
    price_distance_pct = (target_price - btc_spot) / btc_spot * 100
else:
    price_distance_pct = None
```

**In prompt (example):**
```
Price distance to target: +0.21%  (BTC must rise $230 to cross $107,000)
```
If `None`, omit the line or write `Price distance to target: unknown`.

---

### 2. `seconds_to_expiry`

**What it is:** Seconds until the Kalshi event resolves. As this approaches zero,
the model should weight the current Kalshi ask price more heavily.

**Computation:**
```python
import time
if close_ts:
    seconds_to_expiry = max(0, int(close_ts - time.time()))
else:
    seconds_to_expiry = None
```

**In prompt (example):**
```
Seconds to event expiry: 480  (8 minutes)
```
If `None`, write `Seconds to event expiry: unknown`.

---

### 3. `utc_hour` and `4. weekday`

**What it is:** UTC hour (0–23) and weekday name (Monday–Sunday) at the time of
the prediction call. BTC liquidity and directional bias vary strongly by time of day
and day of week.

**Computation:**
```python
from datetime import datetime, timezone
now_utc = datetime.now(timezone.utc)
utc_hour = now_utc.hour
weekday = now_utc.strftime("%A")  # e.g. "Tuesday"
```

**In prompt (example):**
```
Current time context: Tuesday 14:22 UTC  (peak-liquidity window)
```

Add a human-readable liquidity label:
- Hours 13–21 UTC → `"peak-liquidity window"`
- Hours 00–06 UTC → `"low-liquidity / Asia session"`
- All others → `"moderate-liquidity window"`

---

### 5. `calibration_bias`

**What it is:** The model's historical over- or under-prediction of YES probability,
computed by `learning.py` and stored in `data/cache/calibration.json`.

**File location:** `settings.DATA_DIR / "cache" / "calibration.json"`
If `settings` is unavailable, fall back to `"data/cache/calibration.json"` relative
to the working directory, or `None`.

**Expected `calibration.json` schema** (written by `learning.py`):
```json
{
  "intercept": -0.12,
  "coef": 1.08,
  "n_samples": 47,
  "last_updated": "2025-07-01T14:30:00",
  "yes_bias_pct": -3.2
}
```
The key to use is `"yes_bias_pct"` — a float representing how many percentage
points the model systematically over-predicts YES.
- Negative = model over-predicts YES (e.g. `-3.2` means model says 65% but truth is 61.8%)
- Positive = model under-predicts YES

**Computation:**
```python
import json, os

def _load_calibration_bias() -> float | None:
    paths_to_try = []
    try:
        from kalshi_predictor.settings import DATA_DIR
        paths_to_try.append(os.path.join(DATA_DIR, "cache", "calibration.json"))
    except Exception:
        pass
    paths_to_try.append("data/cache/calibration.json")

    for path in paths_to_try:
        try:
            with open(path) as f:
                data = json.load(f)
            return data.get("yes_bias_pct")   # float or None
        except (FileNotFoundError, json.JSONDecodeError, KeyError):
            continue
    return None
```

**In prompt (example):**
```
Model calibration bias: over-predicts YES by 3.2%  (n=47 resolved outcomes)
```
If `yes_bias_pct` is `None` or `n_samples < 10`, write:
```
Model calibration bias: insufficient data (calibration still collecting outcomes)
```
If `abs(yes_bias_pct) < 0.5`, write:
```
Model calibration bias: well-calibrated  (bias < 0.5%)
```

---

### 6. `30d_yes_resolution_rate`

**What it is:** Among historical Kalshi BTC events that the model gave a similar
probability to the current one, what percentage actually resolved YES? This gives
Claude ground truth to correct against.

**Database:** `settings.DATABASE_PATH` (SQLite file at `data/cache/kalshi_btc_10d.sqlite3`)

**Table:** `resolved_outcomes`

**Expected schema** (from `database.py`):
```sql
CREATE TABLE IF NOT EXISTS resolved_outcomes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT,
    predicted_yes_prob REAL,    -- model's YES probability at time of prediction
    actual_outcome TEXT,         -- 'yes' or 'no'
    resolved_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

**Query:** Find the 30-day YES resolution rate for the probability bucket that
contains the current `ridge_prediction`. Use ±10 percentage-point buckets.

```python
import sqlite3
from datetime import datetime, timezone, timedelta

def _load_30d_yes_rate(
    ridge_prediction: float | None,
    db_path: str,
) -> tuple[float | None, int]:
    """Returns (yes_rate_pct, sample_count). yes_rate_pct is None if too few samples."""
    if ridge_prediction is None:
        return None, 0

    bucket_low  = max(0.0, ridge_prediction - 0.10)
    bucket_high = min(1.0, ridge_prediction + 0.10)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()

    try:
        con = sqlite3.connect(db_path)
        cur = con.cursor()
        cur.execute("""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN LOWER(actual_outcome) = 'yes' THEN 1 ELSE 0 END) AS yes_count
            FROM resolved_outcomes
            WHERE predicted_yes_prob BETWEEN ? AND ?
              AND resolved_at >= ?
        """, (bucket_low, bucket_high, cutoff))
        row = cur.fetchone()
        con.close()

        total, yes_count = row if row else (0, 0)
        total    = total    or 0
        yes_count = yes_count or 0

        if total < 5:
            return None, total
        return round(yes_count / total * 100, 1), total

    except Exception:
        return None, 0
```

**In prompt (example):**
```
Historical YES resolution rate: 61.0%  at 60–70% probability bucket  (n=23, last 30 days)
```
If `n < 5`, write:
```
Historical YES resolution rate: insufficient data  (n=N resolved outcomes in this bucket)
```

---

## Updated prompt template

Replace the existing prompt construction in `get_claude_prediction()` with this
structure. Preserve any existing Kalshi market summary fields already in the prompt.
**Add the new fields in a clearly labelled section after the existing Kalshi data.**

```
You are an expert Bayesian prediction analyst specializing in short-horizon Bitcoin
price events on Kalshi prediction markets.

=== KALSHI EVENT ===
Ticker: {ticker}
Event: Will BTC close above ${target_price:,.0f}?
Yes ask: {yes_ask}  |  No ask: {no_ask}
Seconds to event expiry: {seconds_to_expiry}
Price distance to target: {price_distance_pct:+.2f}%  ({direction_description})

=== BTC MARKET STATE ===
Spot price: ${btc_spot:,.2f}
24h change: {btc_24h_change:+.2f}%
Current time: {weekday} {utc_hour:02d}:xx UTC  ({liquidity_label})

=== KALSHI MARKET SIGNALS (30-day window) ===
{existing kalshi_summary fields — keep whatever is already here}

=== MODEL SELF-KNOWLEDGE ===
Ridge model YES probability: {ridge_prediction_pct:.1f}%
Model calibration bias: {calibration_bias_text}
Historical YES resolution rate: {yes_rate_text}

=== TASK ===
Using Bayesian inference over all the above signals, provide:
1. 15-minute forecast: probability BTC closes above target in ~15 minutes (YES/NO %)
2. 1-hour forecast: probability BTC closes above target in ~60 minutes (YES/NO %)
3. Confidence level: high | med | low
4. Brief reasoning (2 sentences max)

Adjust for the calibration bias and historical resolution rate when they differ
significantly from the model output. Pull probability toward 0.5 when volatility
is high, time to expiry is very short (<60s), or confidence is low.

Respond ONLY with valid JSON. No markdown, no preamble, no explanation outside the JSON.
```

---

## Output JSON format — do not change

The function must return a dict matching this exact schema. This is what
`service.py` reads and what the frontend displays:

```json
{
  "short_term": {
    "yes_pct": 63,
    "no_pct": 37,
    "target_price": 107000,
    "reasoning": "Strong order book imbalance and positive MACD cross support YES."
  },
  "long_term": {
    "yes_pct": 58,
    "no_pct": 42,
    "target_price": 107000,
    "reasoning": "1-hour window has wider uncertainty; funding rate provides mild support."
  },
  "confidence": "med",
  "raw_model_yes": 0.61,
  "calibration_applied": true
}
```

Field rules:
- `yes_pct` and `no_pct` are integers that sum to 100
- `confidence` is exactly one of: `"high"` | `"med"` | `"low"`
- `reasoning` is a single string, max 120 chars
- `raw_model_yes` is the `ridge_prediction` float passed in (pass through unchanged)
- `calibration_applied` is `true` if `calibration_bias` was non-None and `n_samples >= 10`, else `false`

If Claude returns invalid JSON or the API call fails for any reason, return this
fallback (do not raise):
```python
{
    "short_term": {"yes_pct": 50, "no_pct": 50, "target_price": int(target_price or 0), "reasoning": "Claude unavailable — using market-implied probability."},
    "long_term":  {"yes_pct": 50, "no_pct": 50, "target_price": int(target_price or 0), "reasoning": "Claude unavailable — using market-implied probability."},
    "confidence": "low",
    "raw_model_yes": ridge_prediction,
    "calibration_applied": False,
    "error": str(e),   # the exception message
}
```

---

## API call — keep as-is except the prompt body

The existing Anthropic API call structure works. Preserve it. Only the prompt string
changes. Required headers:

```python
headers = {
    "Content-Type": "application/json",
    "x-api-key": api_key,
    "anthropic-version": "2023-06-01",
}
body = {
    "model": "claude-sonnet-4-6",
    "max_tokens": 400,
    "messages": [{"role": "user", "content": prompt}],
}
```

Use `urllib.request.urlopen` with a `urllib.request.Request` object. Set a timeout
of 10 seconds. Catch `urllib.error.URLError`, `urllib.error.HTTPError`, `json.JSONDecodeError`,
and broad `Exception` — all must fall through to the fallback dict.

---

## Edge cases and defensive requirements

| Situation | Required behaviour |
|---|---|
| `btc_spot` is `None` | Skip price_distance_pct line in prompt; do not crash |
| `close_ts` is `None` | Write "Seconds to expiry: unknown" in prompt |
| `calibration.json` missing or malformed | Write calibration bias as "insufficient data"; set `calibration_applied: false` |
| SQLite file missing or table not yet created | `_load_30d_yes_rate` returns `(None, 0)`; write "insufficient data" in prompt |
| `ridge_prediction` is `None` | Omit raw_model_yes from prompt; still call Claude |
| Claude returns JSON with `yes_pct + no_pct != 100` | Normalize: `no_pct = 100 - yes_pct` |
| Claude returns `yes_pct` outside 0–100 | Clamp to `[1, 99]` |
| Claude response missing `short_term` or `long_term` key | Use fallback dict |
| API key is empty string or None | Skip Claude call entirely; return fallback with `error: "no api key"` |

---

## No new dependencies

The backend intentionally uses only the Python standard library. Do not import:
- `requests`, `httpx`, `aiohttp` (use `urllib.request`)
- `numpy`, `pandas` (use plain lists and `statistics` module if needed)
- Any package not in Python 3.11 stdlib

---

## File structure to produce

The rewritten `anthropic_client.py` should have this internal structure:

```
# Module-level imports (stdlib only)

# ── Private helpers ────────────────────────────────────────────────────────────
def _load_calibration_bias() -> float | None: ...
def _load_30d_yes_rate(ridge_prediction, db_path) -> tuple[float | None, int]: ...
def _get_db_path() -> str: ...          # reads from settings or falls back to default path
def _liquidity_label(utc_hour: int) -> str: ...
def _build_prompt(market_summary, ridge_prediction, btc_spot, target_price,
                  close_ts, calib_bias, yes_rate, yes_rate_n) -> str: ...
def _parse_claude_response(text: str, target_price, ridge_prediction) -> dict: ...

# ── Public entry point ─────────────────────────────────────────────────────────
def get_claude_prediction(market_summary, ridge_prediction=None,
                           btc_spot=None, target_price=None, close_ts=None) -> dict: ...
```

Keep all helpers private (underscore prefix). `get_claude_prediction` is the only
public symbol.

---

## Acceptance criteria

The rewrite is correct when:
1. `get_claude_prediction({}, ridge_prediction=0.62, btc_spot=106770.0, target_price=107000.0, close_ts=time.time()+480)` returns a dict with keys `short_term`, `long_term`, `confidence`, `raw_model_yes`, `calibration_applied` — even when `calibration.json` and the SQLite DB do not exist.
2. Passing `close_ts=None` and `btc_spot=None` does not raise.
3. Passing an empty string as `ANTHROPIC_API_KEY` returns the fallback dict immediately without making a network call.
4. The returned `yes_pct + no_pct == 100` in all cases.
5. No import outside the Python standard library.