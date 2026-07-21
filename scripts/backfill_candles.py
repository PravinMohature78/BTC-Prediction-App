from __future__ import annotations

import argparse
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from backend.kalshi_predictor.database import TenDayStore
from backend.kalshi_predictor.features import normalize_coinbase_candles
from backend.kalshi_predictor.historical_backfill import HistoricalBackfillJob
from backend.kalshi_predictor.kalshi_client import KalshiClient
from backend.kalshi_predictor.settings import load_settings


COINBASE_EXCHANGE_CANDLES = "https://api.exchange.coinbase.com/products/BTC-USD/candles"


def fetch_coinbase_batch(start_ts: int, end_ts: int, timeout: float = 8.0) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({
        "granularity": 60,
        "start": datetime.fromtimestamp(start_ts, timezone.utc).isoformat(),
        "end": datetime.fromtimestamp(end_ts, timezone.utc).isoformat(),
    })
    request = urllib.request.Request(
        f"{COINBASE_EXCHANGE_CANDLES}?{params}",
        headers={"Accept": "application/json", "User-Agent": "kalshi-btc-predictor-backfill/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - public market data endpoint
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"Coinbase batch failed: {exc}")
        return []
    rows = []
    for candle in normalize_coinbase_candles(payload if isinstance(payload, list) else []):
        rows.append({
            "ts": candle.get("ts"),
            "open": candle.get("open"),
            "high": candle.get("high"),
            "low": candle.get("low"),
            "close": candle.get("close"),
            "volume": candle.get("volume"),
            "source": "coinbase-btc-usd-1m",
        })
    return rows


def backfill_candles(days: int = 30, batch_hours: int = 4) -> dict[str, Any]:
    settings = load_settings()
    store = TenDayStore(Path(settings.database_path), settings.data_retention_days)
    days = max(1, min(90, int(days or 30)))
    batch_hours = max(1, min(5, int(batch_hours or 4)))
    end = datetime.now(timezone.utc)
    cursor = end - timedelta(days=days)
    inserted = 0
    skipped = 0
    batches = 0
    while cursor < end:
        batch_end = min(cursor + timedelta(hours=batch_hours), end)
        start_ts = int(cursor.timestamp())
        end_ts = int(batch_end.timestamp())
        expected = max(1, ((end_ts - start_ts) // 60) + 1)
        existing = store.historical_btc_candles(start_ts, end_ts)
        if len(existing) / expected >= 0.95:
            skipped += 1
            print(f"{cursor.isoformat()} -> {batch_end.isoformat()}: skipped {len(existing)}/{expected} cached")
            cursor = batch_end
            continue
        rows = fetch_coinbase_batch(start_ts, end_ts)
        written = store.record_historical_btc_candles(rows)
        inserted += written
        batches += 1
        print(f"{cursor.isoformat()} -> {batch_end.isoformat()}: fetched {len(rows)}, wrote {written}")
        cursor = batch_end
        time.sleep(0.35)
    return {"days": days, "batches": batches, "batchesSkipped": skipped, "candlesWritten": inserted, "databasePath": settings.database_path}


def run_feature_backfill(days: int, max_events_per_series: int | None = None) -> dict[str, Any]:
    settings = load_settings()
    store = TenDayStore(Path(settings.database_path), settings.data_retention_days)
    client = KalshiClient(settings.kalshi_api_base)
    job = HistoricalBackfillJob(client, store)
    return job.run(days=days, max_events_per_series=max_events_per_series)


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill historical BTC 1-minute candles from Coinbase.")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--batch-hours", type=int, default=4)
    parser.add_argument("--features", action="store_true", help="Also run the Kalshi historical feature backfill after candles are stored.")
    parser.add_argument("--max-events-per-series", type=int, default=None)
    args = parser.parse_args()
    candle_result = backfill_candles(days=args.days, batch_hours=args.batch_hours)
    print(json.dumps({"candles": candle_result}, indent=2, sort_keys=True))
    if args.features:
        feature_result = run_feature_backfill(args.days, args.max_events_per_series)
        print(json.dumps({"features": feature_result}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
