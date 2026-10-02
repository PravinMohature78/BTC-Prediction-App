from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    project_root: Path
    cache_dir: Path
    kalshi_api_base: str
    market_ticker: str
    lookback_days: int
    history_limit: int
    markets_limit: int
    top_markets_for_history: int
    ticker_filters: tuple[str, ...]
    cache_ttl_seconds: int
    candle_period: int
    database_path: str
    data_retention_days: int
    event_fee_dollars: float
    background_collector_enabled: bool
    background_spot_seconds: int
    background_prediction_seconds: int
    background_outcome_seconds: int
    background_history_seconds: int
    outcome_check_limit: int
    first_prediction_stabilize_seconds: int
    first_prediction_sample_seconds: int
    first_prediction_min_samples: int
    first_prediction_max_start_seconds: int
    anthropic_api_key: str
    anthropic_model: str
    anthropic_max_tokens: int
    access_username: str
    access_password: str
    structured_logging_enabled: bool
    log_level: str
    log_dir: Path


def _env_bool(name: str, default: str = "true") -> bool:
    return os.getenv(name, default).strip().lower() not in {"0", "false", "no", "off"}


def resolve_path(path_value: Any, base_dir: Path | None = None) -> Path:
    if path_value is None:
        path_value = ""
    candidate = Path(path_value).expanduser()
    if candidate.is_absolute():
        return candidate
    base = (base_dir or Path.cwd()).expanduser()
    return (base / candidate).absolute()


def load_settings() -> Settings:
    project_root = Path(__file__).resolve().parents[2]
    cache_dir = resolve_path("data/cache", project_root)
    database_path = resolve_path(os.getenv("DATABASE_PATH", "data/cache/kalshi_btc_10d.sqlite3").strip(), project_root)
    log_dir = resolve_path(os.getenv("LOG_DIR", "data/cache/logs").strip(), project_root)
    return Settings(
        host=os.getenv("APP_HOST", "0.0.0.0"),
        port=int(os.getenv("APP_PORT", "8080")),
        project_root=project_root,
        cache_dir=cache_dir,
        kalshi_api_base=os.getenv("KALSHI_API_BASE", "https://external-api.kalshi.com/trade-api/v2").rstrip("/"),
        market_ticker=os.getenv("KALSHI_MARKET_TICKER", "").strip(),
        lookback_days=int(os.getenv("KALSHI_LOOKBACK_DAYS", "30")),
        history_limit=int(os.getenv("HISTORY_LIMIT", "100")),
        markets_limit=int(os.getenv("MARKETS_LIMIT", "80")),
        top_markets_for_history=int(os.getenv("TOP_MARKETS_FOR_HISTORY", "0")),
        ticker_filters=tuple(x.strip().upper() for x in os.getenv("KALSHI_TICKER_FILTERS", "KXBTCD,BTCD,BTC-,KXBTC").split(",") if x.strip()),
        cache_ttl_seconds=int(os.getenv("KALSHI_CACHE_TTL_SECONDS", "30")),
        candle_period=int(os.getenv("KALSHI_CANDLE_PERIOD", "60")),
        database_path=str(database_path),
        data_retention_days=int(os.getenv("DATA_RETENTION_DAYS", "30")),
        event_fee_dollars=float(os.getenv("EVENT_FEE_DOLLARS", "0.02")),
        background_collector_enabled=_env_bool("BACKGROUND_COLLECTOR_ENABLED", "true"),
        background_spot_seconds=int(os.getenv("BACKGROUND_SPOT_SECONDS", "1")),
        background_prediction_seconds=int(os.getenv("BACKGROUND_PREDICTION_SECONDS", "30")),
        background_outcome_seconds=int(os.getenv("BACKGROUND_OUTCOME_SECONDS", "45")),
        background_history_seconds=int(os.getenv("BACKGROUND_HISTORY_SECONDS", "300")),
        outcome_check_limit=int(os.getenv("OUTCOME_CHECK_LIMIT", "120")),
        first_prediction_stabilize_seconds=int(os.getenv("FIRST_PREDICTION_STABILIZE_SECONDS", "30")),
        first_prediction_sample_seconds=int(os.getenv("FIRST_PREDICTION_SAMPLE_SECONDS", "5")),
        first_prediction_min_samples=int(os.getenv("FIRST_PREDICTION_MIN_SAMPLES", "5")),
        first_prediction_max_start_seconds=int(os.getenv("FIRST_PREDICTION_MAX_START_SECONDS", "300")),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6").strip(),
        anthropic_max_tokens=int(os.getenv("ANTHROPIC_MAX_TOKENS", "1000")),
        access_username=os.getenv("ACCESS_USERNAME", "admin").strip() or "admin",
        access_password=os.getenv("ACCESS_PASSWORD", "").strip(),
        structured_logging_enabled=_env_bool("STRUCTURED_LOGGING_ENABLED", "true"),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        log_dir=log_dir,
    )
