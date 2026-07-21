from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .professional_engine import prompt_feature_block, validate_prediction_payload


def _fallback(target_price: float | None, ridge_prediction: float | None, error: str) -> dict[str, Any]:
    target = int(target_price or 0)
    reason = "Claude unavailable - using market-implied probability."
    return {
        "short_term": {"yes_pct": 50, "no_pct": 50, "target_price": target, "reasoning": reason},
        "long_term": {"yes_pct": 50, "no_pct": 50, "target_price": target, "reasoning": reason},
        "confidence": "low",
        "raw_model_yes": ridge_prediction,
        "calibration_applied": False,
        "error": error,
    }


def _candidate_cache_paths(filename: str) -> list[Path]:
    paths: list[Path] = []
    try:
        from .settings import load_settings

        settings = load_settings()
        paths.append(Path(settings.cache_dir) / filename)
    except Exception:
        pass
    try:
        from kalshi_predictor.settings import DATA_DIR  # type: ignore

        paths.append(Path(DATA_DIR) / "cache" / filename)
    except Exception:
        pass
    paths.append(Path("data/cache") / filename)
    return paths


def _load_calibration_payload() -> dict[str, Any]:
    for path in _candidate_cache_paths("calibration.json"):
        try:
            with path.open(encoding="utf-8") as file:
                payload = json.load(file)
            return payload if isinstance(payload, dict) else {}
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            continue
    return {}


def _load_calibration_bias() -> float | None:
    payload = _load_calibration_payload()
    try:
        value = payload.get("yes_bias_pct")
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _calibration_sample_count() -> int:
    payload = _load_calibration_payload()
    for key in ("n_samples", "trainedSamples", "samples"):
        try:
            return int(payload.get(key) or 0)
        except (TypeError, ValueError):
            continue
    return 0


def _get_db_path() -> str:
    try:
        from .settings import load_settings

        return str(load_settings().database_path)
    except Exception:
        pass
    try:
        from kalshi_predictor.settings import DATABASE_PATH  # type: ignore

        return str(DATABASE_PATH)
    except Exception:
        pass
    return "data/cache/kalshi_btc_10d.sqlite3"


def _load_30d_yes_rate(ridge_prediction: float | None, db_path: str) -> tuple[float | None, int]:
    if ridge_prediction is None:
        return None, 0
    bucket_low = max(0.0, ridge_prediction - 0.10)
    bucket_high = min(1.0, ridge_prediction + 0.10)
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=30)
    try:
        con = sqlite3.connect(db_path)
        cur = con.cursor()
        resolved_cols = _table_columns(cur, "resolved_outcomes")
        if {"predicted_yes_prob", "actual_outcome", "resolved_at"}.issubset(resolved_cols):
            cur.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN LOWER(actual_outcome) = 'yes' THEN 1 ELSE 0 END) AS yes_count
                FROM resolved_outcomes
                WHERE predicted_yes_prob BETWEEN ? AND ?
                  AND resolved_at >= ?
                """,
                (bucket_low, bucket_high, cutoff_dt.isoformat()),
            )
        else:
            forecast_cols = _table_columns(cur, "forecast_predictions")
            if not {"yes_probability", "actual", "resolved_at"}.issubset(forecast_cols):
                con.close()
                return None, 0
            cur.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN actual = 1 THEN 1 ELSE 0 END) AS yes_count
                FROM forecast_predictions
                WHERE yes_probability BETWEEN ? AND ?
                  AND actual IS NOT NULL
                  AND COALESCE(resolved_at, updated_at, first_generated_at) >= ?
                """,
                (bucket_low, bucket_high, int(cutoff_dt.timestamp())),
            )
        row = cur.fetchone()
        con.close()
        total, yes_count = row if row else (0, 0)
        total = int(total or 0)
        yes_count = int(yes_count or 0)
        if total < 5:
            return None, total
        return round(yes_count / total * 100, 1), total
    except Exception:
        return None, 0


def _table_columns(cur: sqlite3.Cursor, table_name: str) -> set[str]:
    try:
        cur.execute(f"PRAGMA table_info({table_name})")
        return {str(row[1]) for row in cur.fetchall()}
    except sqlite3.Error:
        return set()


def _liquidity_label(utc_hour: int) -> str:
    if 13 <= utc_hour <= 21:
        return "peak-liquidity window"
    if 0 <= utc_hour <= 6:
        return "low-liquidity / Asia session"
    return "moderate-liquidity window"


def _build_prompt(
    market_summary: dict[str, Any],
    ridge_prediction: float | None,
    btc_spot: float | None,
    target_price: float | None,
    close_ts: float | None,
    calib_bias: float | None,
    yes_rate: float | None,
    yes_rate_n: int,
    calib_n: int | None = None,
    engineered_features: dict[str, Any] | None = None,
) -> str:
    now_utc = datetime.now(timezone.utc)
    first_market = _first_market(market_summary)
    ticker = first_market.get("ticker") or market_summary.get("ticker") or "unknown"
    yes_ask = _format_optional(first_market.get("yes_ask") or first_market.get("yesAsk"))
    no_ask = _format_optional(first_market.get("no_ask") or first_market.get("noAsk"))
    seconds_to_expiry = None if close_ts is None else max(0, int(close_ts - time.time()))
    distance_line = _price_distance_line(btc_spot, target_price)
    seconds_text = "unknown" if seconds_to_expiry is None else f"{seconds_to_expiry} ({seconds_to_expiry // 60} minutes)"
    spot_text = "unknown" if btc_spot is None else f"${btc_spot:,.2f}"
    btc_24h_change = _float_from_summary(market_summary, first_market, "usd24hChange", "btc24hChange", "changePct")
    btc_24h_text = "unknown" if btc_24h_change is None else f"{btc_24h_change:+.2f}%"
    ridge_text = "unknown" if ridge_prediction is None else f"{ridge_prediction * 100:.1f}%"
    target_text = "unknown" if target_price is None else f"${target_price:,.0f}"
    return (
        "You are an expert Bayesian prediction analyst specializing in short-horizon Bitcoin\n"
        "price events on Kalshi prediction markets.\n\n"
        "=== KALSHI EVENT ===\n"
        f"Ticker: {ticker}\n"
        f"Event: Will BTC close above {target_text}?\n"
        f"Yes ask: {yes_ask}  |  No ask: {no_ask}\n"
        f"Seconds to event expiry: {seconds_text}\n"
        f"{distance_line}\n\n"
        "=== BTC MARKET STATE ===\n"
        f"Spot price: {spot_text}\n"
        f"24h change: {btc_24h_text}\n"
        f"Current time: {now_utc.strftime('%A')} {now_utc.hour:02d}:{now_utc.minute:02d} UTC  ({_liquidity_label(now_utc.hour)})\n\n"
        "=== KALSHI MARKET SIGNALS (30-day window) ===\n"
        f"{_summary_lines(market_summary)}\n\n"
        "=== MODEL SELF-KNOWLEDGE ===\n"
        f"Ridge model YES probability: {ridge_text}\n"
        f"Model calibration bias: {_calibration_bias_text(calib_bias, int(calib_n or 0))}\n"
        f"Historical YES resolution rate: {_yes_rate_text(yes_rate, yes_rate_n, ridge_prediction)}\n\n"
        "=== ENGINEERED FEATURE BUNDLE ===\n"
        f"{_engineered_feature_text(engineered_features)}\n\n"
        "=== TASK ===\n"
        "Using Bayesian inference over all the above signals, provide:\n"
        "1. 15-minute forecast: probability BTC closes above target in ~15 minutes (YES/NO %)\n"
        "2. 1-hour forecast: probability BTC closes above target in ~60 minutes (YES/NO %)\n"
        "3. Confidence level: high | med | low\n"
        "4. Brief reasoning (2 sentences max)\n\n"
        "Adjust for the calibration bias and historical resolution rate when they differ\n"
        "significantly from the model output. Pull probability toward 0.5 when volatility\n"
        "is high, time to expiry is very short (<60s), or confidence is low.\n\n"
        "Respond ONLY with valid JSON. No markdown, no preamble, no explanation outside the JSON."
    )


def _parse_claude_response(text: str, target_price: float | None, ridge_prediction: float | None) -> dict[str, Any]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", text)
        if not match:
            raise
        payload = json.loads(match.group(0))
    if not isinstance(payload, dict) or not isinstance(payload.get("short_term"), dict) or not isinstance(payload.get("long_term"), dict):
        raise ValueError("Claude response missing short_term or long_term")
    cleaned = validate_prediction_payload(payload, target_price)
    cleaned["raw_model_yes"] = ridge_prediction
    cleaned["calibration_applied"] = False
    return cleaned


def get_claude_prediction(
    market_summary: dict,
    ridge_prediction: float | None = None,
    btc_spot: float | None = None,
    target_price: float | None = None,
    close_ts: float | None = None,
    engineered_features: dict[str, Any] | None = None,
) -> dict:
    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        return _fallback(target_price, ridge_prediction, "no api key")
    calib_bias = _load_calibration_bias()
    calib_n = _calibration_sample_count()
    yes_rate, yes_rate_n = _load_30d_yes_rate(ridge_prediction, _get_db_path())
    prompt = _build_prompt(market_summary, ridge_prediction, btc_spot, target_price, close_ts, calib_bias, yes_rate, yes_rate_n, calib_n, engineered_features)
    try:
        result = _call_claude(api_key, os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6").strip() or "claude-sonnet-4-6", 400, prompt, target_price, ridge_prediction)
        result["calibration_applied"] = calib_bias is not None and calib_n >= 10
        return result
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, Exception) as exc:
        return _fallback(target_price, ridge_prediction, str(exc))


def _call_claude(
    api_key: str,
    model: str,
    max_tokens: int,
    prompt: str,
    target_price: float | None,
    ridge_prediction: float | None,
) -> dict[str, Any]:
    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    body = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
    }
    request = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.loads(response.read().decode("utf-8"))
    text = "\n".join(part.get("text", "") for part in payload.get("content", []) if part.get("type") == "text")
    return _parse_claude_response(text, target_price, ridge_prediction)


def _clean_horizon(item: dict[str, Any], target_price: float | None) -> dict[str, Any]:
    yes = _clamp_int(item.get("yes_pct", 50), 1, 99)
    target = target_price if target_price is not None else item.get("target_price", 0)
    return {
        "yes_pct": yes,
        "no_pct": 100 - yes,
        "target_price": int(round(float(target or 0))),
        "reasoning": str(item.get("reasoning") or "No reasoning returned.")[:120],
    }


def _price_distance_line(btc_spot: float | None, target_price: float | None) -> str:
    if btc_spot is None or target_price is None or btc_spot <= 0:
        return "Price distance to target: unknown"
    distance_pct = (target_price - btc_spot) / btc_spot * 100
    dollars = target_price - btc_spot
    if dollars > 0:
        direction = f"BTC must rise ${abs(dollars):,.0f} to cross ${target_price:,.0f}"
    elif dollars < 0:
        direction = f"BTC must fall ${abs(dollars):,.0f} to cross ${target_price:,.0f}"
    else:
        direction = f"BTC is at the ${target_price:,.0f} target"
    return f"Price distance to target: {distance_pct:+.2f}%  ({direction})"


def _calibration_bias_text(calib_bias: float | None, samples: int) -> str:
    if calib_bias is None or samples < 10:
        return "insufficient data (calibration still collecting outcomes)"
    if abs(calib_bias) < 0.5:
        return "well-calibrated  (bias < 0.5%)"
    if calib_bias < 0:
        return f"over-predicts YES by {abs(calib_bias):.1f}%  (n={samples} resolved outcomes)"
    return f"under-predicts YES by {calib_bias:.1f}%  (n={samples} resolved outcomes)"


def _yes_rate_text(yes_rate: float | None, sample_count: int, ridge_prediction: float | None) -> str:
    if yes_rate is None:
        return f"insufficient data  (n={sample_count} resolved outcomes in this bucket)"
    if ridge_prediction is None:
        bucket = "unknown probability bucket"
    else:
        low = max(0.0, ridge_prediction - 0.10) * 100
        high = min(1.0, ridge_prediction + 0.10) * 100
        bucket = f"at {low:.0f}-{high:.0f}% probability bucket"
    return f"{yes_rate:.1f}%  {bucket}  (n={sample_count}, last 30 days)"


def _summary_lines(market_summary: dict[str, Any]) -> str:
    keys = (
        "contractsScanned",
        "historyContractsScanned",
        "avgYes",
        "avgNo",
        "avgDailyVolume",
        "marketResolutionRate",
        "impliedVolatilityIndex",
        "thirtyDayYesBias",
        "totalVolume",
    )
    lines = [f"{key}: {market_summary.get(key)}" for key in keys if key in market_summary]
    markets = market_summary.get("markets")
    if markets:
        lines.append(f"topMarkets: {json.dumps(markets[:5], separators=(',', ':'))}")
    return "\n".join(lines) if lines else json.dumps(market_summary, separators=(",", ":"))


def _engineered_feature_text(features: dict[str, Any] | None) -> str:
    if not features:
        return "No engineered feature bundle supplied; use only market summary and historical data."
    try:
        return prompt_feature_block(
            features.get("features") or features,
            features.get("historicalMetrics") or {},
            features.get("calibration") or {},
        )
    except Exception:
        return json.dumps(features, separators=(",", ":"), ensure_ascii=False)[:4000]


def _first_market(market_summary: dict[str, Any]) -> dict[str, Any]:
    markets = market_summary.get("markets")
    if isinstance(markets, list) and markets and isinstance(markets[0], dict):
        return markets[0]
    return {}


def _format_optional(value: Any) -> str:
    if value in (None, ""):
        return "unknown"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if 0 <= number <= 1:
        return f"{number * 100:.0f}c"
    return f"{number:.2f}"


def _float_from_summary(summary: dict[str, Any], first_market: dict[str, Any], *keys: str) -> float | None:
    for source in (summary, first_market):
        for key in keys:
            try:
                value = source.get(key)
                if value not in (None, ""):
                    return float(value)
            except (TypeError, ValueError):
                continue
    return None


def _clamp_int(value: Any, low: int, high: int) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        number = 50
    return max(low, min(high, number))


class AnthropicClient:
    def __init__(self, api_key: str, model: str, max_tokens: int):
        self.api_key = api_key
        self.model = model
        self.max_tokens = max_tokens

    def enabled(self) -> bool:
        return bool(self.api_key)

    def predict(
        self,
        summary: dict[str, Any],
        btc_price: dict[str, Any],
        ridge_prediction: float | None = None,
        target_price: float | None = None,
        close_ts: float | None = None,
        engineered_features: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.enabled():
            raise RuntimeError("ANTHROPIC_API_KEY is not configured")
        btc_spot = _float_from_summary(btc_price, {}, "usd", "price")
        calib_bias = _load_calibration_bias()
        calib_n = _calibration_sample_count()
        yes_rate, yes_rate_n = _load_30d_yes_rate(ridge_prediction, _get_db_path())
        prompt = _build_prompt(summary, ridge_prediction, btc_spot, target_price, close_ts, calib_bias, yes_rate, yes_rate_n, calib_n, engineered_features)
        result = _call_claude(self.api_key, self.model, 400, prompt, target_price, ridge_prediction)
        result["calibration_applied"] = calib_bias is not None and calib_n >= 10
        return result
