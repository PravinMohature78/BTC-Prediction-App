from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any


class TenDayStore:
    DEFAULT_FEE = 0.02
    PAPER_LEDGER_SCOPE = (
        "(source = 'primary_model_signal' OR source = 'primary_counterfactual' "
        "OR (source = 'ladder_model_signal' AND decision = 'BET'))"
    )

    def __init__(self, db_path: Path, retention_days: int = 10):
        self.db_path = db_path
        self.retention_days = max(1, int(retention_days or 10))
        self._lock = threading.Lock()
        self._last_prune_ts = 0
        self._historical_model_cache: dict[int, dict[str, Any]] = {}
        self._init_schema()

    def record_spot(self, btc_price: dict[str, Any], generated_at: int | None = None) -> None:
        ts = int(generated_at or time.time())
        source = str(btc_price.get("source") or "unknown")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO btc_ticks (
                    ts, source, usd, bid, ask, trade_id, exchange_time, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    source,
                    self._float(btc_price.get("usd")),
                    self._float(btc_price.get("bid")),
                    self._float(btc_price.get("ask")),
                    self._int(btc_price.get("tradeId")),
                    str(btc_price.get("exchangeTime") or ""),
                    self._json(btc_price),
                    int(time.time()),
                ),
            )
            self._maybe_prune(conn)

    def price_action_profile(self, current_price: float | None = None, now_ts: int | None = None) -> dict[str, Any]:
        now = int(now_ts or time.time())
        cutoff = now - 6 * 3600
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ts, usd
                FROM btc_ticks
                WHERE usd IS NOT NULL AND usd > 0 AND ts >= ?
                ORDER BY ts
                """,
                (cutoff,),
            ).fetchall()
        prices_by_ts: dict[int, float] = {}
        for row in rows:
            ts = self._int(row["ts"])
            price = self._float(row["usd"])
            if ts is not None and price is not None and price > 0:
                prices_by_ts[ts] = price
        if current_price is not None and current_price > 0:
            prices_by_ts[now] = float(current_price)
        points = sorted(prices_by_ts.items())
        if len(points) < 4:
            return {
                "available": False,
                "samples": len(points),
                "source": "local-btc-ticks",
                "reason": "Not enough stored BTC ticks for price-action features.",
                "updatedAt": now,
            }

        latest_ts, latest_price = points[-1]
        current = float(current_price or latest_price)
        returns = {
            "1m": self._window_return(points, current, now, 60),
            "5m": self._window_return(points, current, now, 5 * 60),
            "15m": self._window_return(points, current, now, 15 * 60),
            "60m": self._window_return(points, current, now, 60 * 60),
        }
        sigma_15 = self._event_sigma(points, now, 15)
        sigma_60 = self._event_sigma(points, now, 60)
        h15_return = self._weighted_return(returns, [("1m", 0.40), ("5m", 0.38), ("15m", 0.22)])
        h60_return = self._weighted_return(returns, [("5m", 0.25), ("15m", 0.35), ("60m", 0.40)])
        return {
            "available": True,
            "samples": len(points),
            "source": "local-btc-ticks",
            "updatedAt": now,
            "latestTs": latest_ts,
            "latestPrice": current,
            "returns": returns,
            "horizons": {
                "15": self._horizon_action(h15_return, sigma_15),
                "60": self._horizon_action(h60_return, sigma_60),
            },
        }

    def recent_btc_prices(self, seconds: int = 60) -> list[float]:
        now = int(time.time())
        cutoff = now - max(1, int(seconds or 60))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT usd
                FROM btc_ticks
                WHERE usd IS NOT NULL AND usd > 0 AND ts >= ?
                ORDER BY ts
                """,
                (cutoff,),
            ).fetchall()
        return [float(row["usd"]) for row in rows if self._float(row["usd"]) is not None]

    def recent_forecast_probabilities(self, horizon_minutes: int, limit: int = 20) -> list[float]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT yes_probability
                FROM forecast_predictions
                WHERE horizon_minutes = ? AND yes_probability IS NOT NULL
                  AND NOT (horizon_minutes <= 15 AND locked_at IS NULL)
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (int(horizon_minutes or 0), max(5, min(100, int(limit or 20)))),
            ).fetchall()
        return [float(row["yes_probability"]) for row in rows if self._float(row["yes_probability"]) is not None]

    def learning_rows(self, limit: int = 5000, horizon_minutes: int | None = None) -> list[dict[str, Any]]:
        max_rows = max(100, min(20000, int(limit or 5000)))
        horizon = self._int(horizon_minutes)
        horizon_clause = "AND fp.horizon_minutes = ?" if horizon in (15, 60) else ""
        params: list[Any] = []
        if horizon_clause:
            params.append(int(horizon or 0))
        params.append(max_rows)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    fp.id, fp.ticker, fp.event_ticker, fp.horizon_minutes,
                    fp.first_generated_at, fp.updated_at, fp.close_time, fp.strike,
                    fp.strike_label, fp.btc_usd, fp.model_mode, fp.raw_yes_probability,
                    fp.yes_probability, fp.no_probability, fp.predicted_side,
                    fp.bet_action, fp.bet_side, fp.bet_edge, fp.bet_ask, fp.bet_fair,
                    fp.locked_at, fp.payload_json,
                    COALESCE(fp.actual, ro.actual) AS actual,
                    COALESCE(fp.actual_label, ro.actual_label) AS actual_label,
                    COALESCE(fp.resolved_at, ro.resolved_at) AS resolved_at,
                    COALESCE(NULLIF(fp.kalshi_status, ''), ro.kalshi_status) AS kalshi_status,
                    COALESCE(NULLIF(fp.kalshi_result, ''), ro.kalshi_result) AS kalshi_result
                FROM forecast_predictions fp
                LEFT JOIN resolved_outcomes ro ON ro.ticker = fp.ticker
                WHERE fp.yes_probability IS NOT NULL
                  AND NOT (fp.horizon_minutes <= 15 AND fp.locked_at IS NULL)
                  {horizon_clause}
                ORDER BY fp.first_generated_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [self._forecast_prediction_row(row) for row in rows]

    def dashboard_fast_performance(
        self,
        horizon_minutes: int,
        page: int = 1,
        page_size: int = 100,
    ) -> dict[str, Any]:
        horizon = int(horizon_minutes)
        page_size = max(1, min(500, int(page_size or 100)))
        page = max(1, int(page or 1))
        offset = (page - 1) * page_size
        with self._lock, self._connect() as conn:
            grouped = conn.execute(
                """
                SELECT
                    horizon_minutes,
                    COUNT(*) AS total,
                    SUM(CASE WHEN actual IN (0, 1) THEN 1 ELSE 0 END) AS resolved,
                    SUM(CASE WHEN actual NOT IN (0, 1) OR actual IS NULL THEN 1 ELSE 0 END) AS pending,
                    SUM(CASE
                        WHEN actual IN (0, 1)
                         AND ((yes_probability >= 0.5 AND actual = 1) OR (yes_probability < 0.5 AND actual = 0))
                        THEN 1 ELSE 0 END) AS correct,
                    AVG(CASE
                        WHEN actual IN (0, 1)
                        THEN (yes_probability - actual) * (yes_probability - actual)
                        ELSE NULL END) AS brier,
                    SUM(CASE WHEN actual IN (0, 1) AND bet_action = 'BET' THEN 1 ELSE 0 END) AS bet_resolved,
                    SUM(CASE
                        WHEN actual IN (0, 1)
                         AND bet_action = 'BET'
                         AND ((bet_side = 'YES' AND actual = 1) OR (bet_side = 'NO' AND actual = 0))
                        THEN 1 ELSE 0 END) AS bet_correct
                FROM (
                    SELECT
                        fp.horizon_minutes,
                        fp.yes_probability,
                        fp.bet_action,
                        fp.bet_side,
                        COALESCE(fp.actual, ro.actual) AS actual
                    FROM forecast_predictions fp
                    LEFT JOIN resolved_outcomes ro ON ro.ticker = fp.ticker
                    WHERE fp.yes_probability IS NOT NULL
                      AND NOT (fp.horizon_minutes <= 15 AND fp.locked_at IS NULL)
                )
                GROUP BY horizon_minutes
                """
            ).fetchall()
            detail_count = min(page_size, 25)
            page_sql = """
                SELECT
                    fp.id, fp.ticker, fp.event_ticker, fp.horizon_minutes,
                    fp.first_generated_at, fp.updated_at, fp.close_time, fp.strike,
                    fp.strike_label, fp.btc_usd, fp.model_mode, fp.raw_yes_probability,
                    fp.yes_probability, fp.no_probability, fp.predicted_side,
                    fp.bet_action, fp.bet_side, fp.bet_edge, fp.bet_ask, fp.bet_fair,
                    fp.locked_at, {payload_expr} AS payload_json,
                    COALESCE(fp.actual, ro.actual) AS actual,
                    COALESCE(fp.actual_label, ro.actual_label) AS actual_label,
                    COALESCE(fp.resolved_at, ro.resolved_at) AS resolved_at,
                    COALESCE(NULLIF(fp.kalshi_status, ''), ro.kalshi_status) AS kalshi_status,
                    COALESCE(NULLIF(fp.kalshi_result, ''), ro.kalshi_result) AS kalshi_result
                FROM forecast_predictions fp
                LEFT JOIN resolved_outcomes ro ON ro.ticker = fp.ticker
                WHERE fp.yes_probability IS NOT NULL
                  AND NOT (fp.horizon_minutes <= 15 AND fp.locked_at IS NULL)
                  AND fp.horizon_minutes = ?
                ORDER BY fp.first_generated_at DESC
                LIMIT ? OFFSET ?
                """
            detailed_rows = conn.execute(
                page_sql.format(payload_expr="fp.payload_json"),
                (horizon, detail_count, offset),
            ).fetchall() if detail_count else []
            remaining_count = max(0, page_size - detail_count)
            lean_rows = conn.execute(
                page_sql.format(payload_expr="NULL"),
                (horizon, remaining_count, offset + detail_count),
            ).fetchall() if remaining_count else []
            page_rows = [*detailed_rows, *lean_rows]
        summaries = {int(row["horizon_minutes"] or 0): self._dashboard_summary_from_row(row) for row in grouped}
        selected = summaries.get(horizon, self._empty_dashboard_summary(horizon))
        total_rows = int(selected.get("total") or 0)
        total_pages = max(1, math.ceil(total_rows / page_size))
        page = max(1, min(page, total_pages))
        start = (page - 1) * page_size
        end = start + page_size
        return {
            "summary": self._merge_dashboard_summaries(summaries),
            "byHorizon": [
                summaries.get(15, self._empty_dashboard_summary(15)),
                summaries.get(60, self._empty_dashboard_summary(60)),
            ],
            "filteredSummary": selected,
            "filteredByHorizon": [
                selected if horizon == 15 else self._empty_dashboard_summary(15),
                selected if horizon == 60 else self._empty_dashboard_summary(60),
            ],
            "rows": [self._forecast_prediction_row(row) for row in page_rows],
            "pagination": {
                "page": page,
                "pageSize": page_size,
                "totalRows": total_rows,
                "totalPages": total_pages,
                "start": start + 1 if total_rows else 0,
                "end": min(end, total_rows),
                "sourceRows": total_rows,
            },
        }

    @staticmethod
    def _dashboard_summary_from_row(row: sqlite3.Row) -> dict[str, Any]:
        total = int(row["total"] or 0)
        resolved = int(row["resolved"] or 0)
        correct = int(row["correct"] or 0)
        bet_resolved = int(row["bet_resolved"] or 0)
        bet_correct = int(row["bet_correct"] or 0)
        brier = row["brier"]
        return {
            "horizonMinutes": int(row["horizon_minutes"] or 0),
            "total": total,
            "resolved": resolved,
            "pending": int(row["pending"] or max(0, total - resolved)),
            "correct": correct,
            "hitRate": (correct / resolved) if resolved else None,
            "brierScore": round(float(brier), 4) if brier is not None else None,
            "betResolved": bet_resolved,
            "betCorrect": bet_correct,
            "betHitRate": (bet_correct / bet_resolved) if bet_resolved else None,
        }

    @staticmethod
    def _empty_dashboard_summary(horizon: int | None = None) -> dict[str, Any]:
        payload = {
            "total": 0,
            "resolved": 0,
            "pending": 0,
            "correct": 0,
            "hitRate": None,
            "brierScore": None,
            "betResolved": 0,
            "betCorrect": 0,
            "betHitRate": None,
        }
        if horizon is not None:
            payload["horizonMinutes"] = int(horizon)
        return payload

    @classmethod
    def _merge_dashboard_summaries(cls, summaries: dict[int, dict[str, Any]]) -> dict[str, Any]:
        rows = list(summaries.values())
        if not rows:
            return cls._empty_dashboard_summary()
        total = sum(int(row.get("total") or 0) for row in rows)
        resolved = sum(int(row.get("resolved") or 0) for row in rows)
        pending = sum(int(row.get("pending") or 0) for row in rows)
        correct = sum(int(row.get("correct") or 0) for row in rows)
        bet_resolved = sum(int(row.get("betResolved") or 0) for row in rows)
        bet_correct = sum(int(row.get("betCorrect") or 0) for row in rows)
        weighted_brier = sum(
            float(row.get("brierScore") or 0.0) * int(row.get("resolved") or 0)
            for row in rows
            if row.get("brierScore") is not None
        )
        return {
            "total": total,
            "resolved": resolved,
            "pending": pending,
            "correct": correct,
            "hitRate": (correct / resolved) if resolved else None,
            "brierScore": round(weighted_brier / resolved, 4) if resolved else None,
            "betResolved": bet_resolved,
            "betCorrect": bet_correct,
            "betHitRate": (bet_correct / bet_resolved) if bet_resolved else None,
        }

    def historical_btc_candles(self, start_ts: int, end_ts: int) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ts, open, high, low, close, volume, source
                FROM historical_btc_candles
                WHERE ts >= ? AND ts <= ?
                ORDER BY ts
                """,
                (int(start_ts), int(end_ts)),
            ).fetchall()
        return [
            {
                "ts": int(row["ts"]),
                "open": self._float(row["open"]),
                "high": self._float(row["high"]),
                "low": self._float(row["low"]),
                "close": self._float(row["close"]),
                "volume": self._float(row["volume"]) or 0.0,
                "source": row["source"] or "binance-btcusdt-1m",
            }
            for row in rows
        ]

    def historical_btc_candle_bounds(self) -> dict[str, int | None]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS rows, MIN(ts) AS oldest_ts, MAX(ts) AS newest_ts
                FROM historical_btc_candles
                WHERE close IS NOT NULL AND close > 0
                """
            ).fetchone()
        return {
            "rows": int(row["rows"] or 0),
            "oldestTs": self._int(row["oldest_ts"]),
            "newestTs": self._int(row["newest_ts"]),
        }

    def historical_markets_for_feature_backfill(
        self,
        start_ts: int,
        end_ts: int,
        *,
        series: tuple[str, ...] = ("KXBTC15M", "KXBTCD"),
        missing_only: bool = True,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        clean_series = tuple(str(item).strip().upper() for item in series if str(item).strip()) or ("KXBTC15M", "KXBTCD")
        placeholders = ",".join("?" for _ in clean_series)
        missing_clause = "AND f.ticker IS NULL" if missing_only else ""
        limit_clause = "LIMIT ?" if limit is not None and int(limit) > 0 else ""
        params: list[Any] = [*clean_series, int(start_ts), int(end_ts)]
        if limit_clause:
            params.append(int(limit or 0))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    h.ticker,
                    h.event_ticker,
                    h.series_ticker,
                    h.title,
                    h.close_time,
                    CAST(strftime('%s', h.close_time) AS INTEGER) AS close_ts,
                    h.strike,
                    h.strike_label,
                    h.actual,
                    h.actual_label,
                    h.kalshi_status,
                    h.kalshi_result,
                    h.payload_json
                FROM historical_kalshi_markets h
                LEFT JOIN historical_backfill_features f ON f.ticker = h.ticker
                WHERE h.series_ticker IN ({placeholders})
                  AND h.actual IN (0, 1)
                  AND CAST(strftime('%s', h.close_time) AS INTEGER) >= ?
                  AND CAST(strftime('%s', h.close_time) AS INTEGER) <= ?
                  {missing_clause}
                ORDER BY close_ts, h.series_ticker, h.ticker
                {limit_clause}
                """,
                tuple(params),
            ).fetchall()
        output = []
        for row in rows:
            payload = self._loads(row["payload_json"])
            output.append({
                "ticker": row["ticker"] or "",
                "eventTicker": row["event_ticker"] or "",
                "seriesTicker": row["series_ticker"] or "",
                "title": row["title"] or "",
                "closeTime": row["close_time"] or "",
                "closeTs": self._int(row["close_ts"]),
                "strike": self._float(row["strike"]),
                "strikeLabel": row["strike_label"] or "",
                "actual": self._int(row["actual"]),
                "actualLabel": row["actual_label"] or "",
                "kalshiStatus": row["kalshi_status"] or "",
                "kalshiResult": row["kalshi_result"] or "",
                "payload": payload if isinstance(payload, dict) else {},
            })
        return output

    def record_historical_btc_candles(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        now = int(time.time())
        written = 0
        with self._lock, self._connect() as conn:
            for row in rows:
                ts = self._int(row.get("ts"))
                close = self._float(row.get("close"))
                if ts is None or close is None or close <= 0:
                    continue
                conn.execute(
                    """
                    INSERT INTO historical_btc_candles (
                        ts, open, high, low, close, volume, source, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(ts) DO UPDATE SET
                        open = excluded.open,
                        high = excluded.high,
                        low = excluded.low,
                        close = excluded.close,
                        volume = excluded.volume,
                        source = excluded.source,
                        updated_at = excluded.updated_at
                    """,
                    (
                        ts,
                        self._float(row.get("open")),
                        self._float(row.get("high")),
                        self._float(row.get("low")),
                        close,
                        self._float(row.get("volume")) or 0.0,
                        str(row.get("source") or "binance-btcusdt-1m"),
                        now,
                    ),
                )
                written += 1
            self._maybe_prune(conn)
        return written

    def record_backfill_features(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        now = int(time.time())
        written = 0
        with self._lock, self._connect() as conn:
            for row in rows:
                ticker = str(row.get("ticker") or "")
                if not ticker:
                    continue
                conn.execute(
                    """
                    INSERT INTO historical_backfill_features (
                        ticker, event_ticker, series_ticker, horizon_minutes, close_ts,
                        prediction_ts, strike, strike_label, actual, actual_label,
                        btc_prediction, btc_close, price_distance_pct, return_1m,
                        return_5m, return_15m, return_60m, realized_vol_15m,
                        realized_vol_60m, rsi14, macd_hist, bollinger_b,
                        vwap_deviation_pct, volume_spike_multiplier, candle_samples,
                        source, payload_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(ticker) DO UPDATE SET
                        event_ticker = excluded.event_ticker,
                        series_ticker = excluded.series_ticker,
                        horizon_minutes = excluded.horizon_minutes,
                        close_ts = excluded.close_ts,
                        prediction_ts = excluded.prediction_ts,
                        strike = excluded.strike,
                        strike_label = excluded.strike_label,
                        actual = excluded.actual,
                        actual_label = excluded.actual_label,
                        btc_prediction = excluded.btc_prediction,
                        btc_close = excluded.btc_close,
                        price_distance_pct = excluded.price_distance_pct,
                        return_1m = excluded.return_1m,
                        return_5m = excluded.return_5m,
                        return_15m = excluded.return_15m,
                        return_60m = excluded.return_60m,
                        realized_vol_15m = excluded.realized_vol_15m,
                        realized_vol_60m = excluded.realized_vol_60m,
                        rsi14 = excluded.rsi14,
                        macd_hist = excluded.macd_hist,
                        bollinger_b = excluded.bollinger_b,
                        vwap_deviation_pct = excluded.vwap_deviation_pct,
                        volume_spike_multiplier = excluded.volume_spike_multiplier,
                        candle_samples = excluded.candle_samples,
                        source = excluded.source,
                        payload_json = excluded.payload_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        ticker,
                        str(row.get("eventTicker") or ""),
                        str(row.get("seriesTicker") or ""),
                        self._int(row.get("horizonMinutes")),
                        self._int(row.get("closeTs")),
                        self._int(row.get("predictionTs")),
                        self._float(row.get("strike")),
                        str(row.get("strikeLabel") or ""),
                        self._int(row.get("actual")),
                        str(row.get("actualLabel") or ""),
                        self._float(row.get("btcPrediction")),
                        self._float(row.get("btcClose")),
                        self._float(row.get("priceDistancePct")),
                        self._float(row.get("return1m")),
                        self._float(row.get("return5m")),
                        self._float(row.get("return15m")),
                        self._float(row.get("return60m")),
                        self._float(row.get("realizedVol15m")),
                        self._float(row.get("realizedVol60m")),
                        self._float(row.get("rsi14")),
                        self._float(row.get("macdHist")),
                        self._float(row.get("bollingerB")),
                        self._float(row.get("vwapDeviationPct")),
                        self._float(row.get("volumeSpikeMultiplier")),
                        self._int(row.get("candleSamples")),
                        str(row.get("source") or "historical-backfill"),
                        self._json(row.get("payload") or row),
                        now,
                    ),
                )
                written += 1
            self._maybe_prune(conn)
        return written

    def backfill_feature_stats(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            summary = conn.execute(
                """
                SELECT COUNT(*) AS rows,
                       MIN(prediction_ts) AS oldest_prediction,
                       MAX(prediction_ts) AS newest_prediction,
                       SUM(CASE WHEN actual = 1 THEN 1 ELSE 0 END) AS yes_count,
                       SUM(CASE
                           WHEN price_distance_pct IS NOT NULL
                            AND ((price_distance_pct <= 0 AND actual = 1) OR (price_distance_pct > 0 AND actual = 0))
                           THEN 1 ELSE 0 END) AS distance_rule_correct,
                       SUM(CASE WHEN price_distance_pct IS NOT NULL THEN 1 ELSE 0 END) AS distance_rule_total
                FROM historical_backfill_features
                """
            ).fetchone()
            by_series = conn.execute(
                """
                SELECT series_ticker, horizon_minutes, COUNT(*) AS rows,
                       SUM(CASE WHEN actual = 1 THEN 1 ELSE 0 END) AS yes_count,
                       SUM(CASE
                           WHEN price_distance_pct IS NOT NULL
                            AND ((price_distance_pct <= 0 AND actual = 1) OR (price_distance_pct > 0 AND actual = 0))
                           THEN 1 ELSE 0 END) AS distance_rule_correct,
                       SUM(CASE WHEN price_distance_pct IS NOT NULL THEN 1 ELSE 0 END) AS distance_rule_total,
                       MIN(prediction_ts) AS oldest_prediction,
                       MAX(prediction_ts) AS newest_prediction
                FROM historical_backfill_features
                GROUP BY series_ticker, horizon_minutes
                ORDER BY rows DESC
                """
            ).fetchall()
        total = int(summary["rows"] or 0)
        yes_count = int(summary["yes_count"] or 0)
        distance_total = int(summary["distance_rule_total"] or 0)
        distance_correct = int(summary["distance_rule_correct"] or 0)
        return {
            "rows": total,
            "yesCount": yes_count,
            "noCount": max(0, total - yes_count),
            "yesRate": (yes_count / total) if total else None,
            "distanceRule": {
                "samples": distance_total,
                "correct": distance_correct,
                "hitRate": (distance_correct / distance_total) if distance_total else None,
            },
            "oldestPredictionTs": summary["oldest_prediction"],
            "newestPredictionTs": summary["newest_prediction"],
            "bySeries": [
                {
                    "seriesTicker": row["series_ticker"] or "",
                    "horizonMinutes": int(row["horizon_minutes"] or 0),
                    "rows": int(row["rows"] or 0),
                    "yesCount": int(row["yes_count"] or 0),
                    "yesRate": (float(row["yes_count"] or 0) / float(row["rows"])) if row["rows"] else None,
                    "distanceRule": {
                        "samples": int(row["distance_rule_total"] or 0),
                        "correct": int(row["distance_rule_correct"] or 0),
                        "hitRate": (
                            float(row["distance_rule_correct"] or 0) / float(row["distance_rule_total"])
                            if row["distance_rule_total"] else None
                        ),
                    },
                    "oldestPredictionTs": row["oldest_prediction"],
                    "newestPredictionTs": row["newest_prediction"],
                }
                for row in by_series
            ],
        }

    def backfill_prior(
        self,
        horizon_minutes: int,
        price_distance_pct: float | None,
        return_5m: float | None = None,
    ) -> dict[str, Any]:
        horizon = int(horizon_minutes or 0)
        if price_distance_pct is None:
            return {"available": False, "yesRate": None, "samples": 0, "source": "historical_backfill_features"}
        distance = float(price_distance_pct)
        narrow_band = max(0.04, min(0.35, abs(distance) * 0.45 + 0.04))
        wide_band = max(0.12, min(0.80, abs(distance) * 0.90 + 0.12))
        momentum = self._float(return_5m)
        with self._lock, self._connect() as conn:
            rows = self._backfill_prior_rows(conn, horizon, distance, narrow_band, momentum, same_momentum=True)
            source = "distance+momentum"
            if len(rows) < 20:
                rows = self._backfill_prior_rows(conn, horizon, distance, narrow_band, None, same_momentum=False)
                source = "distance"
            if len(rows) < 20:
                rows = self._backfill_prior_rows(conn, horizon, distance, wide_band, None, same_momentum=False)
                source = "wide-distance"
        samples = len(rows)
        if samples < 8:
            return {"available": False, "yesRate": None, "samples": samples, "source": source}
        yes = sum(int(row["actual"] or 0) for row in rows)
        yes_rate = yes / samples
        prior_strength = 16.0
        smoothed = ((yes_rate * samples) + 0.5 * prior_strength) / (samples + prior_strength)
        return {
            "available": True,
            "yesRate": smoothed,
            "rawYesRate": yes_rate,
            "samples": samples,
            "source": source,
            "distanceBandPct": wide_band if source == "wide-distance" else narrow_band,
        }

    def _backfill_prior_rows(
        self,
        conn: sqlite3.Connection,
        horizon: int,
        distance: float,
        band: float,
        momentum: float | None,
        *,
        same_momentum: bool,
    ) -> list[sqlite3.Row]:
        params: list[Any] = [horizon, distance, band, horizon]
        momentum_clause = ""
        if same_momentum and momentum is not None and abs(momentum) > 0.00001:
            momentum_clause = "AND return_5m IS NOT NULL AND (return_5m >= 0) = ?"
            params.append(1 if momentum >= 0 else 0)
        return conn.execute(
            f"""
            SELECT actual
            FROM historical_backfill_features
            WHERE horizon_minutes = ?
              AND price_distance_pct IS NOT NULL
              AND ABS(price_distance_pct - ?) <= ?
              AND (? <= 15 OR ABS(price_distance_pct) < 0.5)
              {momentum_clause}
            ORDER BY prediction_ts DESC
            LIMIT 1000
            """,
            tuple(params),
        ).fetchall()

    def historical_feature_prediction(
        self,
        horizon_minutes: int,
        features: dict[str, Any],
        *,
        max_rows: int = 8000,
    ) -> dict[str, Any]:
        horizon = int(horizon_minutes or 0)
        if horizon <= 0:
            return {"available": False, "source": "historical_feature_model", "reason": "missing horizon"}
        model = self._historical_feature_model(horizon, max_rows=max_rows)
        if not model.get("available"):
            return model
        x = self._historical_feature_vector(features)
        raw = self._sigmoid(sum(float(w) * value for w, value in zip(model["weights"], x)))
        validation = model.get("validation") or {}
        hit_rate = self._float(validation.get("hitRate"))
        brier = self._float(validation.get("brierScore"))
        if hit_rate is None:
            strength = 0.25
        elif hit_rate >= 0.62:
            strength = 0.90
        elif hit_rate >= 0.58:
            strength = 0.74
        elif hit_rate >= 0.54:
            strength = 0.55
        elif hit_rate >= 0.51:
            strength = 0.35
        else:
            strength = 0.18
        if brier is not None and brier > 0.24:
            strength *= 0.65
        yes = self._clamp(0.5 + (raw - 0.5) * strength, 0.01, 0.99)
        return {
            "available": True,
            "source": "historical_feature_model",
            "yesProbability": yes,
            "rawYesProbability": raw,
            "shrinkageStrength": round(strength, 4),
            "samples": model.get("samples"),
            "trainedSamples": model.get("trainedSamples"),
            "validation": validation,
            "featureNames": model.get("featureNames"),
            "updatedAt": model.get("updatedAt"),
        }

    def _historical_feature_model(self, horizon: int, *, max_rows: int) -> dict[str, Any]:
        now = int(time.time())
        cached = self._historical_model_cache.get(horizon)
        if cached and now - int(cached.get("cachedAt") or 0) < 5 * 60:
            return cached
        rows = self._historical_feature_rows(horizon, max_rows=max_rows)
        if len(rows) < 120:
            model = {
                "available": False,
                "source": "historical_feature_model",
                "reason": "not enough historical feature rows",
                "samples": len(rows),
                "cachedAt": now,
            }
            self._historical_model_cache[horizon] = model
            return model
        examples = [(self._historical_feature_vector(row), int(row["actual"])) for row in rows if self._int(row["actual"]) in (0, 1)]
        if len(examples) < 120:
            model = {
                "available": False,
                "source": "historical_feature_model",
                "reason": "not enough resolved historical examples",
                "samples": len(examples),
                "cachedAt": now,
            }
            self._historical_model_cache[horizon] = model
            return model
        split = max(80, int(len(examples) * 0.80))
        split = min(split, len(examples) - 30)
        train_rows = examples[:split]
        test_rows = examples[split:]
        weights = self._train_logistic_model(train_rows)
        validation = self._score_logistic_model(weights, test_rows)
        model = {
            "available": True,
            "source": "historical_feature_model",
            "horizonMinutes": horizon,
            "samples": len(examples),
            "trainedSamples": len(train_rows),
            "validation": validation,
            "weights": weights,
            "featureNames": self._historical_feature_names(),
            "updatedAt": now,
            "cachedAt": now,
        }
        self._historical_model_cache[horizon] = model
        return model

    def _historical_feature_rows(self, horizon: int, *, max_rows: int) -> list[sqlite3.Row]:
        limit = max(200, min(20000, int(max_rows or 8000)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    prediction_ts,
                    actual,
                    price_distance_pct,
                    return_1m,
                    return_5m,
                    return_15m,
                    return_60m,
                    realized_vol_15m,
                    realized_vol_60m,
                    rsi14,
                    macd_hist,
                    bollinger_b,
                    vwap_deviation_pct,
                    volume_spike_multiplier
                FROM historical_backfill_features
                WHERE horizon_minutes = ?
                  AND actual IN (0, 1)
                  AND price_distance_pct IS NOT NULL
                  AND (? <= 15 OR ABS(price_distance_pct) < 0.5)
                ORDER BY prediction_ts DESC
                LIMIT ?
                """,
                (horizon, horizon, limit),
            ).fetchall()
        return list(reversed(rows))

    def _train_logistic_model(self, examples: list[tuple[list[float], int]]) -> list[float]:
        n_features = len(examples[0][0])
        weights = [0.0 for _ in range(n_features)]
        l2 = 0.002
        base_lr = 0.035
        epochs = 90
        for epoch in range(epochs):
            lr = base_lr / (1.0 + epoch / 45.0)
            for x, actual in examples:
                pred = self._sigmoid(sum(weight * value for weight, value in zip(weights, x)))
                error = pred - float(actual)
                for i, value in enumerate(x):
                    penalty = 0.0 if i == 0 else l2 * weights[i]
                    weights[i] -= lr * (error * value + penalty)
        return [round(weight, 8) for weight in weights]

    def _score_logistic_model(self, weights: list[float], examples: list[tuple[list[float], int]]) -> dict[str, Any]:
        if not examples:
            return {"samples": 0, "hitRate": None, "brierScore": None}
        preds = [self._sigmoid(sum(weight * value for weight, value in zip(weights, x))) for x, _ in examples]
        correct = sum(1 for pred, (_, actual) in zip(preds, examples) if (pred >= 0.5) == (actual == 1))
        brier = sum((pred - float(actual)) ** 2 for pred, (_, actual) in zip(preds, examples)) / len(examples)
        yes_rate = sum(actual for _, actual in examples) / len(examples)
        return {
            "samples": len(examples),
            "correct": correct,
            "hitRate": correct / len(examples),
            "brierScore": round(brier, 4),
            "yesRate": yes_rate,
        }

    @staticmethod
    def _historical_feature_names() -> list[str]:
        return [
            "intercept",
            "price_distance_pct",
            "return_1m",
            "return_5m",
            "return_15m",
            "return_60m",
            "realized_vol_15m",
            "realized_vol_60m",
            "rsi14",
            "macd_hist",
            "bollinger_b",
            "vwap_deviation_pct",
            "volume_spike_multiplier",
            "session_sin",
            "session_cos",
        ]

    def _historical_feature_vector(self, row: dict[str, Any] | sqlite3.Row) -> list[float]:
        prediction_ts = self._int(self._get_value(row, "prediction_ts", "predictionTs")) or int(time.time())
        hour = datetime.utcfromtimestamp(prediction_ts).hour + datetime.utcfromtimestamp(prediction_ts).minute / 60.0
        angle = (hour / 24.0) * 2.0 * math.pi
        return [
            1.0,
            self._norm(self._get_float(row, "price_distance_pct", "priceDistancePct"), 0.50),
            self._norm(self._get_float(row, "return_1m", "return1m"), 0.0020),
            self._norm(self._get_float(row, "return_5m", "return5m"), 0.0060),
            self._norm(self._get_float(row, "return_15m", "return15m"), 0.0120),
            self._norm(self._get_float(row, "return_60m", "return60m"), 0.0250),
            self._norm(self._get_float(row, "realized_vol_15m", "realizedVol15m"), 0.0040),
            self._norm(self._get_float(row, "realized_vol_60m", "realizedVol60m"), 0.0100),
            self._norm((self._get_float(row, "rsi14") or 50.0) - 50.0, 25.0),
            self._norm(self._get_float(row, "macd_hist", "macdHist"), 120.0),
            self._norm((self._get_float(row, "bollinger_b", "bollingerB") or 0.5) - 0.5, 0.5),
            self._norm(self._get_float(row, "vwap_deviation_pct", "vwapDeviationPct"), 0.25),
            self._norm((self._get_float(row, "volume_spike_multiplier", "volumeSpikeMultiplier") or 1.0) - 1.0, 1.5),
            math.sin(angle),
            math.cos(angle),
        ]

    @staticmethod
    def _norm(value: float | None, scale: float) -> float:
        if value is None:
            return 0.0
        if not math.isfinite(float(value)) or scale <= 0:
            return 0.0
        return max(-4.0, min(4.0, float(value) / scale))

    def _get_float(self, row: dict[str, Any] | sqlite3.Row, *keys: str) -> float | None:
        for key in keys:
            value = self._get_value(row, key)
            parsed = self._float(value)
            if parsed is not None:
                return parsed
        return None

    @staticmethod
    def _get_value(row: dict[str, Any] | sqlite3.Row, *keys: str) -> Any:
        for key in keys:
            try:
                if isinstance(row, sqlite3.Row):
                    return row[key]
                if key in row:
                    return row.get(key)
            except (KeyError, IndexError):
                continue
        return None

    def record_prediction_payload(self, payload: dict[str, Any]) -> None:
        generated_at = int(payload.get("generatedAt") or time.time())
        market = payload.get("market") or {}
        btc_price = payload.get("btcPrice") or {}
        self.record_spot(btc_price, generated_at)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO prediction_snapshots (
                    generated_at, mode, market_ticker, event_ticker, btc_usd, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    generated_at,
                    str(payload.get("mode") or ""),
                    str(market.get("ticker") or ""),
                    str(market.get("event_ticker") or market.get("eventTicker") or ""),
                    self._float(btc_price.get("usd")),
                    self._json(self._compact_snapshot(payload)),
                    int(time.time()),
                ),
            )
            for forecast in payload.get("forecasts", []):
                if self._is_unofficial_forecast(forecast):
                    continue
                self._insert_forecast(conn, forecast, payload, generated_at)
                self._insert_contract_quote(conn, forecast.get("contract") or {}, forecast, generated_at, "primary")
                self._insert_paper_trades_for_forecast(conn, forecast, payload, generated_at, "primary")
                for row in forecast.get("strikeLadder") or []:
                    self._insert_ladder_quote(conn, row, forecast, generated_at)
                    self._insert_paper_trades_for_ladder_row(conn, row, forecast, payload, generated_at)
            self._resolve_paper_trades(conn)
            self._maybe_prune(conn)

    def sync_prediction_log(self, log_file: Path) -> None:
        if not log_file.exists():
            return
        rows: list[dict[str, Any]] = []
        try:
            for line in log_file.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        except (OSError, json.JSONDecodeError):
            return
        rows.sort(key=lambda item: int(item.get("generatedAt") or 0))
        with self._lock, self._connect() as conn:
            for row in rows:
                log_row = dict(row)
                if self._is_unofficial_log_row(log_row):
                    continue
                log_row["updatedAt"] = log_row.get("generatedAt")
                log_row.pop("lastUpdatedAt", None)
                self._insert_log_row(conn, log_row)
            self._backfill_forecast_outcomes(conn)
            self._resolve_paper_trades(conn)
            self._maybe_prune(conn)
            self._rebuild_session_hour_rates(conn)

    def record_historical_outcomes(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        with self._lock, self._connect() as conn:
            for row in rows:
                ticker = str(row.get("ticker") or "")
                if not ticker:
                    continue
                actual = row.get("actual")
                actual = int(actual) if actual in (0, 1) else None
                if actual is None:
                    continue
                conn.execute(
                    """
                    INSERT INTO historical_kalshi_markets (
                        ticker, event_ticker, series_ticker, title, close_time, strike,
                        strike_label, actual, actual_label, kalshi_status, kalshi_result,
                        payload_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(ticker) DO UPDATE SET
                        event_ticker = excluded.event_ticker,
                        series_ticker = excluded.series_ticker,
                        title = excluded.title,
                        close_time = excluded.close_time,
                        strike = excluded.strike,
                        strike_label = excluded.strike_label,
                        actual = excluded.actual,
                        actual_label = excluded.actual_label,
                        kalshi_status = excluded.kalshi_status,
                        kalshi_result = excluded.kalshi_result,
                        payload_json = excluded.payload_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        ticker,
                        str(row.get("eventTicker") or ""),
                        str(row.get("seriesTicker") or ""),
                        str(row.get("title") or ""),
                        str(row.get("closeTime") or ""),
                        self._float(row.get("strike")),
                        str(row.get("strikeLabel") or ""),
                        actual,
                        str(row.get("actualLabel") or ("YES" if actual == 1 else "NO")),
                        str(row.get("kalshiStatus") or ""),
                        str(row.get("kalshiResult") or ""),
                        self._json(row.get("payload") or row),
                        int(time.time()),
                    ),
                )
                resolved_at = self._parse_time(row.get("closeTime")) or int(time.time())
                conn.execute(
                    """
                    INSERT INTO resolved_outcomes (
                        ticker, event_ticker, actual, actual_label, resolved_at,
                        kalshi_status, kalshi_result, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(ticker) DO UPDATE SET
                        event_ticker = excluded.event_ticker,
                        actual = excluded.actual,
                        actual_label = excluded.actual_label,
                        resolved_at = excluded.resolved_at,
                        kalshi_status = excluded.kalshi_status,
                        kalshi_result = excluded.kalshi_result,
                        updated_at = excluded.updated_at
                    """,
                    (
                        ticker,
                        str(row.get("eventTicker") or ""),
                        actual,
                        str(row.get("actualLabel") or ("YES" if actual == 1 else "NO")),
                        resolved_at,
                        str(row.get("kalshiStatus") or ""),
                        str(row.get("kalshiResult") or ""),
                        int(time.time()),
                    ),
                )
            self._maybe_prune(conn)
            self._resolve_paper_trades(conn)
            self._rebuild_session_hour_rates(conn)

    def seed_resolved_from_historical(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ticker, event_ticker, actual, actual_label, close_time,
                       kalshi_status, kalshi_result, updated_at
                FROM historical_kalshi_markets
                WHERE actual IN (0, 1)
                """
            ).fetchall()
            for row in rows:
                actual = self._int(row["actual"])
                if actual not in (0, 1):
                    continue
                resolved_at = self._parse_time(row["close_time"]) or self._int(row["updated_at"]) or int(time.time())
                conn.execute(
                    """
                    INSERT INTO resolved_outcomes (
                        ticker, event_ticker, actual, actual_label, resolved_at,
                        kalshi_status, kalshi_result, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(ticker) DO UPDATE SET
                        event_ticker = excluded.event_ticker,
                        actual = excluded.actual,
                        actual_label = excluded.actual_label,
                        resolved_at = excluded.resolved_at,
                        kalshi_status = excluded.kalshi_status,
                        kalshi_result = excluded.kalshi_result,
                        updated_at = excluded.updated_at
                    """
                    ,
                    (
                        str(row["ticker"] or ""),
                        str(row["event_ticker"] or ""),
                        actual,
                        str(row["actual_label"] or ("YES" if actual == 1 else "NO")),
                        resolved_at,
                        str(row["kalshi_status"] or ""),
                        str(row["kalshi_result"] or ""),
                        int(time.time()),
                    ),
                )
            forecast_rows_resolved = self._backfill_forecast_outcomes(conn)
            paper_rows_resolved = self._resolve_paper_trades(conn)
            self._maybe_prune(conn)
            self._rebuild_session_hour_rates(conn)
            resolved_count = conn.execute("SELECT COUNT(*) AS count FROM resolved_outcomes").fetchone()
        return {
            "historicalRows": len(rows),
            "resolvedRows": int(resolved_count["count"] or 0),
            "forecastRowsResolved": forecast_rows_resolved,
            "paperRowsResolved": paper_rows_resolved,
            "updatedAt": int(time.time()),
        }

    def backfill_forecast_outcomes(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            forecast_rows_resolved = self._backfill_forecast_outcomes(conn)
            paper_rows_resolved = self._resolve_paper_trades(conn)
            self._rebuild_session_hour_rates(conn)
            resolved_count = conn.execute("SELECT COUNT(*) AS count FROM resolved_outcomes").fetchone()
            unresolved_count = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM forecast_predictions fp
                WHERE fp.yes_probability IS NOT NULL
                  AND (fp.actual IS NULL OR fp.actual NOT IN (0, 1))
                  AND EXISTS (
                      SELECT 1
                      FROM resolved_outcomes ro
                      WHERE ro.ticker = fp.ticker
                        AND ro.actual IN (0, 1)
                  )
                """
            ).fetchone()
        return {
            "forecastRowsResolved": forecast_rows_resolved,
            "paperRowsResolved": paper_rows_resolved,
            "resolvedRows": int(resolved_count["count"] or 0),
            "remainingResolvableForecastRows": int(unresolved_count["count"] or 0),
            "updatedAt": int(time.time()),
        }

    def repair_first_calls_from_locks(self, locks: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(locks, dict) or not locks:
            return {"locksChecked": 0, "rowsRepaired": 0, "updatedAt": int(time.time())}
        checked = 0
        repaired = 0
        with self._lock, self._connect() as conn:
            for value in locks.values():
                if not isinstance(value, dict) or not isinstance(value.get("forecast"), dict):
                    continue
                forecast = value["forecast"]
                contract = forecast.get("selectedContract") or forecast.get("contract") or {}
                horizon = self._int(forecast.get("horizonMinutes"))
                event_ticker = str(contract.get("eventTicker") or contract.get("event_ticker") or "")
                ticker = str(contract.get("ticker") or "")
                if not horizon or not event_ticker or not ticker:
                    continue
                outcome = forecast.get("eventOutcome") if isinstance(forecast.get("eventOutcome"), dict) else {}
                yes = self._float(outcome.get("yesProbability")) or self._float(forecast.get("yesProbability"))
                if yes is None:
                    continue
                yes = self._clamp(yes, 0.01, 0.99)
                no = self._float(outcome.get("noProbability"))
                if no is None:
                    no = 1.0 - yes
                side = str(outcome.get("predictedSide") or ("YES" if yes >= 0.5 else "NO"))
                bet = forecast.get("betSignal") if isinstance(forecast.get("betSignal"), dict) else {}
                locked_at = (
                    self._int(value.get("lockedAt"))
                    or self._int((forecast.get("predictionLock") or {}).get("lockedAt") if isinstance(forecast.get("predictionLock"), dict) else None)
                    or self._int(value.get("updatedAt"))
                    or int(time.time())
                )
                prediction_id = f"{horizon}:{event_ticker}"
                checked += 1
                cursor = conn.execute(
                    """
                    UPDATE forecast_predictions
                    SET first_generated_at = ?,
                        ticker = ?,
                        event_ticker = ?,
                        close_time = ?,
                        strike = ?,
                        strike_label = ?,
                        raw_yes_probability = ?,
                        yes_probability = ?,
                        no_probability = ?,
                        predicted_side = ?,
                        bet_action = ?,
                        bet_side = ?,
                        bet_edge = ?,
                        bet_ask = ?,
                        bet_fair = ?,
                        locked_at = ?
                    WHERE id = ?
                    """,
                    (
                        locked_at,
                        ticker,
                        event_ticker,
                        str(contract.get("closeTime") or ""),
                        self._float(contract.get("strike")),
                        str(contract.get("strikeLabel") or ""),
                        self._float(forecast.get("rawYesProbability")),
                        yes,
                        no,
                        side,
                        str(bet.get("action") or ""),
                        str(bet.get("side") or ""),
                        self._float(bet.get("edge")),
                        self._float(bet.get("ask")),
                        self._float(bet.get("fairPrice")),
                        locked_at,
                        prediction_id,
                    ),
                )
                repaired += max(0, int(cursor.rowcount or 0))
        return {"locksChecked": checked, "rowsRepaired": repaired, "updatedAt": int(time.time())}

    def paper_trade_ledger_summary(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            return self._paper_trade_ledger_summary(conn)

    def stats(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            tables = {}
            for table, ts_col in (
                ("btc_ticks", "ts"),
                ("historical_btc_candles", "ts"),
                ("prediction_snapshots", "generated_at"),
                ("forecast_predictions", "updated_at"),
                ("contract_quotes", "ts"),
                ("paper_trades", "generated_at"),
                ("resolved_outcomes", "resolved_at"),
                ("historical_kalshi_markets", "updated_at"),
                ("historical_backfill_features", "prediction_ts"),
                ("session_hour_rates", "last_updated"),
            ):
                row = conn.execute(
                    f"SELECT COUNT(*) AS count, MIN({ts_col}) AS oldest, MAX({ts_col}) AS newest FROM {table}"
                ).fetchone()
                tables[table] = {
                    "rows": int(row["count"] or 0),
                    "oldestTs": row["oldest"],
                    "newestTs": row["newest"],
                }
            size_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
            return {
                "path": str(self.db_path),
                "retentionDays": self.retention_days,
                "sizeBytes": size_bytes,
                "tables": tables,
                "paperLedger": self._paper_trade_ledger_summary(conn),
                "updatedAt": int(time.time()),
            }

    def rebuild_session_hour_rates(self) -> None:
        with self._lock, self._connect() as conn:
            self._rebuild_session_hour_rates(conn)

    def get_session_hour_rate(self, utc_hour: int) -> dict[str, Any]:
        hour = max(0, min(23, int(utc_hour or 0)))
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT utc_hour, yes_count, total_count, yes_rate, last_updated
                FROM session_hour_rates
                WHERE utc_hour = ?
                """,
                (hour,),
            ).fetchone()
        if not row:
            return {"utcHour": hour, "yesRate": 0.5, "nSamples": 0, "reliable": False, "lastUpdated": None}
        samples = int(row["total_count"] or 0)
        raw_rate = self._float(row["yes_rate"])
        yes_rate = raw_rate if raw_rate is not None and samples >= 5 else 0.5
        return {
            "utcHour": hour,
            "yesRate": max(0.0, min(1.0, float(yes_rate))),
            "nSamples": samples,
            "reliable": samples >= 10,
            "lastUpdated": row["last_updated"],
        }

    def _init_schema(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode = WAL;
                PRAGMA synchronous = NORMAL;

                CREATE TABLE IF NOT EXISTS store_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS btc_ticks (
                    ts INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    usd REAL,
                    bid REAL,
                    ask REAL,
                    trade_id INTEGER,
                    exchange_time TEXT,
                    payload_json TEXT,
                    created_at INTEGER NOT NULL,
                    PRIMARY KEY (ts, source)
                );

                CREATE TABLE IF NOT EXISTS historical_btc_candles (
                    ts INTEGER PRIMARY KEY,
                    open REAL,
                    high REAL,
                    low REAL,
                    close REAL,
                    volume REAL,
                    source TEXT,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS prediction_snapshots (
                    generated_at INTEGER PRIMARY KEY,
                    mode TEXT,
                    market_ticker TEXT,
                    event_ticker TEXT,
                    btc_usd REAL,
                    payload_json TEXT,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS forecast_predictions (
                    id TEXT PRIMARY KEY,
                    ticker TEXT,
                    event_ticker TEXT,
                    horizon_minutes INTEGER,
                    first_generated_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    close_time TEXT,
                    strike REAL,
                    strike_label TEXT,
                    btc_usd REAL,
                    model_mode TEXT,
                    raw_yes_probability REAL,
                    yes_probability REAL,
                    no_probability REAL,
                    predicted_side TEXT,
                    bet_action TEXT,
                    bet_side TEXT,
                    bet_edge REAL,
                    bet_ask REAL,
                    bet_fair REAL,
                    locked_at INTEGER,
                    actual INTEGER,
                    actual_label TEXT,
                    resolved_at INTEGER,
                    kalshi_status TEXT,
                    kalshi_result TEXT,
                    payload_json TEXT
                );

                CREATE TABLE IF NOT EXISTS contract_quotes (
                    id TEXT PRIMARY KEY,
                    ts INTEGER NOT NULL,
                    ticker TEXT NOT NULL,
                    event_ticker TEXT,
                    series_ticker TEXT,
                    horizon_minutes INTEGER,
                    source TEXT,
                    strike REAL,
                    strike_label TEXT,
                    close_time TEXT,
                    status TEXT,
                    yes_bid REAL,
                    yes_ask REAL,
                    no_bid REAL,
                    no_ask REAL,
                    last_price REAL,
                    fair_price REAL,
                    model_yes_probability REAL,
                    model_no_probability REAL,
                    bet_action TEXT,
                    bet_side TEXT,
                    bet_edge REAL,
                    payload_json TEXT
                );

                CREATE TABLE IF NOT EXISTS paper_trades (
                    id TEXT PRIMARY KEY,
                    prediction_id TEXT,
                    quote_id TEXT,
                    ticker TEXT NOT NULL,
                    event_ticker TEXT,
                    horizon_minutes INTEGER,
                    generated_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    close_time TEXT,
                    source TEXT,
                    decision TEXT,
                    side TEXT,
                    ask REAL,
                    fair_price REAL,
                    edge REAL,
                    fee REAL,
                    cost REAL,
                    model_yes_probability REAL,
                    predicted_side TEXT,
                    volatility_regime TEXT,
                    minutes_to_close REAL,
                    price_distance_pct REAL,
                    spread REAL,
                    market_mid REAL,
                    historical_feature_edge REAL,
                    signal_agreement_score REAL,
                    actual INTEGER,
                    won INTEGER,
                    pnl REAL,
                    resolved_at INTEGER,
                    payload_json TEXT
                );

                CREATE TABLE IF NOT EXISTS resolved_outcomes (
                    ticker TEXT PRIMARY KEY,
                    event_ticker TEXT,
                    actual INTEGER,
                    actual_label TEXT,
                    resolved_at INTEGER,
                    kalshi_status TEXT,
                    kalshi_result TEXT,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS historical_kalshi_markets (
                    ticker TEXT PRIMARY KEY,
                    event_ticker TEXT,
                    series_ticker TEXT,
                    title TEXT,
                    close_time TEXT,
                    strike REAL,
                    strike_label TEXT,
                    actual INTEGER,
                    actual_label TEXT,
                    kalshi_status TEXT,
                    kalshi_result TEXT,
                    payload_json TEXT,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS historical_backfill_features (
                    ticker TEXT PRIMARY KEY,
                    event_ticker TEXT,
                    series_ticker TEXT,
                    horizon_minutes INTEGER,
                    close_ts INTEGER,
                    prediction_ts INTEGER,
                    strike REAL,
                    strike_label TEXT,
                    actual INTEGER,
                    actual_label TEXT,
                    btc_prediction REAL,
                    btc_close REAL,
                    price_distance_pct REAL,
                    return_1m REAL,
                    return_5m REAL,
                    return_15m REAL,
                    return_60m REAL,
                    realized_vol_15m REAL,
                    realized_vol_60m REAL,
                    rsi14 REAL,
                    macd_hist REAL,
                    bollinger_b REAL,
                    vwap_deviation_pct REAL,
                    volume_spike_multiplier REAL,
                    candle_samples INTEGER,
                    source TEXT,
                    payload_json TEXT,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS session_hour_rates (
                    utc_hour INTEGER PRIMARY KEY,
                    yes_count INTEGER DEFAULT 0,
                    total_count INTEGER DEFAULT 0,
                    yes_rate REAL DEFAULT 0.5,
                    last_updated INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_btc_ticks_ts ON btc_ticks(ts);
                CREATE INDEX IF NOT EXISTS idx_historical_btc_candles_ts ON historical_btc_candles(ts);
                CREATE INDEX IF NOT EXISTS idx_forecast_generated ON forecast_predictions(first_generated_at);
                CREATE INDEX IF NOT EXISTS idx_forecast_event ON forecast_predictions(event_ticker, horizon_minutes);
                CREATE INDEX IF NOT EXISTS idx_forecast_horizon_generated ON forecast_predictions(horizon_minutes, first_generated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_contract_quotes_ts ON contract_quotes(ts);
                CREATE INDEX IF NOT EXISTS idx_contract_quotes_ticker ON contract_quotes(ticker);
                CREATE INDEX IF NOT EXISTS idx_paper_trades_generated ON paper_trades(generated_at);
                CREATE INDEX IF NOT EXISTS idx_paper_trades_ticker ON paper_trades(ticker);
                CREATE INDEX IF NOT EXISTS idx_paper_trades_source ON paper_trades(source, decision, side);
                CREATE INDEX IF NOT EXISTS idx_historical_series ON historical_kalshi_markets(series_ticker, updated_at);
                CREATE INDEX IF NOT EXISTS idx_backfill_series_prediction ON historical_backfill_features(series_ticker, prediction_ts);
                CREATE INDEX IF NOT EXISTS idx_backfill_horizon_distance ON historical_backfill_features(horizon_minutes, price_distance_pct, prediction_ts);
                """
            )

    def _rebuild_session_hour_rates(self, conn: sqlite3.Connection) -> None:
        cutoff = int(time.time()) - self.retention_days * 86400
        rows = conn.execute(
            """
            SELECT actual, resolved_at
            FROM resolved_outcomes
            WHERE actual IN (0, 1) AND COALESCE(resolved_at, updated_at) >= ?
            """,
            (cutoff,),
        ).fetchall()
        buckets = {hour: {"yes": 0, "total": 0} for hour in range(24)}
        for row in rows:
            actual = self._int(row["actual"])
            resolved_at = self._int(row["resolved_at"]) or int(time.time())
            if actual not in (0, 1):
                continue
            hour = datetime.utcfromtimestamp(resolved_at).hour
            buckets[hour]["total"] += 1
            buckets[hour]["yes"] += 1 if actual == 1 else 0
        now = int(time.time())
        for hour, bucket in buckets.items():
            total = int(bucket["total"])
            yes = int(bucket["yes"])
            rate = (yes / total) if total else 0.5
            conn.execute(
                """
                INSERT INTO session_hour_rates (
                    utc_hour, yes_count, total_count, yes_rate, last_updated
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(utc_hour) DO UPDATE SET
                    yes_count = excluded.yes_count,
                    total_count = excluded.total_count,
                    yes_rate = excluded.yes_rate,
                    last_updated = excluded.last_updated
                """,
                (hour, yes, total, rate, now),
            )

    def _backfill_forecast_outcomes(self, conn: sqlite3.Connection) -> int:
        before = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM forecast_predictions fp
            WHERE fp.yes_probability IS NOT NULL
              AND (fp.actual IS NULL OR fp.actual NOT IN (0, 1))
              AND EXISTS (
                  SELECT 1
                  FROM resolved_outcomes ro
                  WHERE ro.ticker = fp.ticker
                    AND ro.actual IN (0, 1)
              )
            """
        ).fetchone()
        conn.execute(
            """
            UPDATE forecast_predictions
            SET
                actual = (
                    SELECT ro.actual
                    FROM resolved_outcomes ro
                    WHERE ro.ticker = forecast_predictions.ticker
                      AND ro.actual IN (0, 1)
                    LIMIT 1
                ),
                actual_label = COALESCE(
                    NULLIF((
                        SELECT ro.actual_label
                        FROM resolved_outcomes ro
                        WHERE ro.ticker = forecast_predictions.ticker
                          AND ro.actual IN (0, 1)
                        LIMIT 1
                    ), ''),
                    CASE (
                        SELECT ro.actual
                        FROM resolved_outcomes ro
                        WHERE ro.ticker = forecast_predictions.ticker
                          AND ro.actual IN (0, 1)
                        LIMIT 1
                    ) WHEN 1 THEN 'YES' ELSE 'NO' END
                ),
                resolved_at = COALESCE(
                    resolved_at,
                    (
                        SELECT ro.resolved_at
                        FROM resolved_outcomes ro
                        WHERE ro.ticker = forecast_predictions.ticker
                          AND ro.actual IN (0, 1)
                        LIMIT 1
                    )
                ),
                kalshi_status = COALESCE(
                    NULLIF(kalshi_status, ''),
                    (
                        SELECT ro.kalshi_status
                        FROM resolved_outcomes ro
                        WHERE ro.ticker = forecast_predictions.ticker
                          AND ro.actual IN (0, 1)
                        LIMIT 1
                    ),
                    kalshi_status
                ),
                kalshi_result = COALESCE(
                    NULLIF(kalshi_result, ''),
                    (
                        SELECT ro.kalshi_result
                        FROM resolved_outcomes ro
                        WHERE ro.ticker = forecast_predictions.ticker
                          AND ro.actual IN (0, 1)
                        LIMIT 1
                    ),
                    kalshi_result
                )
            WHERE yes_probability IS NOT NULL
              AND (actual IS NULL OR actual NOT IN (0, 1))
              AND EXISTS (
                  SELECT 1
                  FROM resolved_outcomes ro
                  WHERE ro.ticker = forecast_predictions.ticker
                    AND ro.actual IN (0, 1)
              )
            """
        )
        after = conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM forecast_predictions fp
            WHERE fp.yes_probability IS NOT NULL
              AND (fp.actual IS NULL OR fp.actual NOT IN (0, 1))
              AND EXISTS (
                  SELECT 1
                  FROM resolved_outcomes ro
                  WHERE ro.ticker = fp.ticker
                    AND ro.actual IN (0, 1)
              )
            """
        ).fetchone()
        return max(0, int(before["count"] or 0) - int(after["count"] or 0))

    def _forecast_prediction_row(self, row: sqlite3.Row) -> dict[str, Any]:
        payload = self._loads(row["payload_json"])
        if not isinstance(payload, dict):
            payload = {}
        latest = (
            payload.get("stableLatestForecast")
            if isinstance(payload.get("stableLatestForecast"), dict)
            else payload.get("latestForecast")
            if isinstance(payload.get("latestForecast"), dict)
            else {}
        )
        raw_latest = payload.get("latestForecast") if isinstance(payload.get("latestForecast"), dict) else {}
        latest_outcome = latest.get("eventOutcome") if isinstance(latest.get("eventOutcome"), dict) else {}
        change = payload.get("predictionChange") if isinstance(payload.get("predictionChange"), dict) else {}
        if not change and isinstance(payload.get("lastPredictionChange"), dict):
            change = payload.get("lastPredictionChange") or {}
        bet = payload.get("betSignal") if isinstance(payload.get("betSignal"), dict) else {}
        trade_policy = bet.get("tradePolicy") if isinstance(bet.get("tradePolicy"), dict) else {}
        pricing = payload.get("contractPricing") if isinstance(payload.get("contractPricing"), dict) else {}
        projected = payload.get("projectedClose") if isinstance(payload.get("projectedClose"), dict) else {}
        volatility = self._volatility_profile(payload)
        updated_yes = self._float(latest_outcome.get("yesProbability")) if latest_outcome else self._float(latest.get("yesProbability"))
        if updated_yes is None:
            updated_yes = self._float(change.get("currentYesProbability"))
        updated_no = self._float(latest_outcome.get("noProbability")) if latest_outcome else self._float(latest.get("noProbability"))
        if updated_no is None and updated_yes is not None:
            updated_no = 1.0 - updated_yes
        actual = self._int(row["actual"])
        horizon = self._int(row["horizon_minutes"]) or 0
        locked_at = self._int(row["locked_at"])
        official_first_call = horizon > 15 or locked_at is not None
        return {
            "id": row["id"],
            "ticker": row["ticker"] or "",
            "eventTicker": row["event_ticker"] or "",
            "title": payload.get("title") or "",
            "closeTime": row["close_time"] or "",
            "horizonMinutes": horizon,
            "generatedAt": self._int(row["first_generated_at"]) or 0,
            "lastUpdatedAt": self._int(row["updated_at"]) or self._int(row["first_generated_at"]) or 0,
            "lockedAt": locked_at,
            "isOfficialFirstCall": official_first_call,
            "firstCallStatus": "locked" if official_first_call else "warmup-unscored",
            "modelMode": row["model_mode"] or "",
            "btcPrice": self._float(row["btc_usd"]),
            "strike": self._float(row["strike"]),
            "strikeLabel": row["strike_label"] or "",
            "marketYes": self._float(pricing.get("marketMidProbability")),
            "rawYesProbability": self._float(row["raw_yes_probability"]),
            "yesProbability": self._float(row["yes_probability"]),
            "noProbability": self._float(row["no_probability"]),
            "predictedSide": row["predicted_side"] or "",
            "updatedYesProbability": updated_yes,
            "updatedNoProbability": updated_no,
            "updatedPredictedSide": (
                latest_outcome.get("predictedSide")
                or latest.get("predictedSide")
                or change.get("currentSide")
                or ""
            ),
            "rawUpdatedYesProbability": self._float(raw_latest.get("yesProbability")),
            "rawUpdatedPredictedSide": raw_latest.get("predictedSide") or "",
            "predictionUpdateStability": payload.get("predictionUpdateStability") if isinstance(payload.get("predictionUpdateStability"), dict) else {},
            "betAction": row["bet_action"] or "",
            "betSide": row["bet_side"] or "",
            "betDecisionLabel": bet.get("decisionLabel") or "",
            "betEdge": self._float(row["bet_edge"]),
            "betAsk": self._float(row["bet_ask"]),
            "betFair": self._float(row["bet_fair"]),
            "tradePolicy": trade_policy,
            "volatilityRegime": volatility.get("regime"),
            "volatilityScore": volatility.get("score"),
            "volatilityReason": volatility.get("reason"),
            "projectedClosePrice": self._float(payload.get("projectedClosePrice")) or self._float(projected.get("price")),
            "projectedCloseLow": self._float(payload.get("projectedCloseLow")) or self._float(projected.get("low")),
            "projectedCloseHigh": self._float(payload.get("projectedCloseHigh")) or self._float(projected.get("high")),
            "predictionChanges": payload.get("predictionChanges") if isinstance(payload.get("predictionChanges"), list) else [],
            "lastPredictionChange": change or None,
            "actual": actual if actual in (0, 1) else None,
            "actualLabel": row["actual_label"] or ("YES" if actual == 1 else "NO" if actual == 0 else ""),
            "resolvedAt": self._int(row["resolved_at"]),
            "kalshiStatus": row["kalshi_status"] or "",
            "kalshiResult": row["kalshi_result"] or "",
        }

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _insert_forecast(
        self,
        conn: sqlite3.Connection,
        forecast: dict[str, Any],
        payload: dict[str, Any],
        generated_at: int,
    ) -> None:
        contract = forecast.get("selectedContract") or forecast.get("contract") or {}
        bet = forecast.get("betSignal") or {}
        outcome = forecast.get("eventOutcome") or {}
        ticker = str(contract.get("ticker") or "")
        horizon = int(forecast.get("horizonMinutes") or 0)
        if not ticker or not horizon:
            return
        row = {
            "ticker": ticker,
            "eventTicker": contract.get("eventTicker") or contract.get("event_ticker") or "",
            "horizonMinutes": horizon,
            "generatedAt": generated_at,
            "closeTime": contract.get("closeTime") or "",
            "strike": contract.get("strike"),
            "strikeLabel": contract.get("strikeLabel") or "",
            "btcPrice": (payload.get("btcPrice") or {}).get("usd"),
            "modelMode": payload.get("mode") or "",
            "rawYesProbability": forecast.get("rawYesProbability"),
            "yesProbability": outcome.get("yesProbability", forecast.get("yesProbability")),
            "noProbability": outcome.get("noProbability", forecast.get("noProbability")),
            "predictedSide": outcome.get("predictedSide") or forecast.get("direction") or "",
            "betAction": bet.get("action") or "",
            "betSide": bet.get("side") or "",
            "betEdge": bet.get("edge"),
            "betAsk": bet.get("ask"),
            "betFair": bet.get("fairPrice"),
            "lockedAt": (forecast.get("predictionLock") or {}).get("lockedAt"),
            "payload": self._compact_forecast(forecast),
        }
        self._insert_log_row(conn, row)

    def _insert_log_row(self, conn: sqlite3.Connection, row: dict[str, Any]) -> None:
        ticker = str(row.get("ticker") or "")
        horizon = int(row.get("horizonMinutes") or 0)
        if not ticker or not horizon:
            return
        event_key = str(row.get("eventTicker") or ticker)
        prediction_id = f"{horizon}:{event_key}"
        generated_at = int(row.get("generatedAt") or time.time())
        updated_at = self._int(row.get("updatedAt")) or self._int(row.get("lastUpdatedAt")) or int(time.time())
        actual = row.get("actual")
        actual = int(actual) if actual in (0, 1) else None
        conn.execute(
            """
            INSERT INTO forecast_predictions (
                id, ticker, event_ticker, horizon_minutes, first_generated_at, updated_at,
                close_time, strike, strike_label, btc_usd, model_mode, raw_yes_probability,
                yes_probability, no_probability, predicted_side, bet_action, bet_side,
                bet_edge, bet_ask, bet_fair, locked_at, actual, actual_label, resolved_at,
                kalshi_status, kalshi_result, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                first_generated_at = CASE
                    WHEN forecast_predictions.locked_at IS NULL AND excluded.locked_at IS NOT NULL
                    THEN excluded.first_generated_at
                    ELSE forecast_predictions.first_generated_at
                END,
                updated_at = MAX(forecast_predictions.updated_at, excluded.updated_at),
                ticker = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.ticker
                    ELSE forecast_predictions.ticker
                END,
                event_ticker = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.event_ticker
                    ELSE forecast_predictions.event_ticker
                END,
                close_time = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.close_time
                    ELSE forecast_predictions.close_time
                END,
                strike = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.strike
                    ELSE forecast_predictions.strike
                END,
                strike_label = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.strike_label
                    ELSE forecast_predictions.strike_label
                END,
                btc_usd = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.btc_usd
                    ELSE forecast_predictions.btc_usd
                END,
                model_mode = excluded.model_mode,
                raw_yes_probability = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.raw_yes_probability
                    ELSE forecast_predictions.raw_yes_probability
                END,
                yes_probability = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.yes_probability
                    ELSE forecast_predictions.yes_probability
                END,
                no_probability = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.no_probability
                    ELSE forecast_predictions.no_probability
                END,
                predicted_side = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.predicted_side
                    ELSE forecast_predictions.predicted_side
                END,
                bet_action = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.bet_action
                    ELSE forecast_predictions.bet_action
                END,
                bet_side = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.bet_side
                    ELSE forecast_predictions.bet_side
                END,
                bet_edge = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.bet_edge
                    ELSE forecast_predictions.bet_edge
                END,
                bet_ask = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.bet_ask
                    ELSE forecast_predictions.bet_ask
                END,
                bet_fair = CASE
                    WHEN forecast_predictions.locked_at IS NULL THEN excluded.bet_fair
                    ELSE forecast_predictions.bet_fair
                END,
                locked_at = COALESCE(forecast_predictions.locked_at, excluded.locked_at),
                payload_json = excluded.payload_json,
                actual = COALESCE(excluded.actual, forecast_predictions.actual),
                actual_label = COALESCE(excluded.actual_label, forecast_predictions.actual_label),
                resolved_at = COALESCE(excluded.resolved_at, forecast_predictions.resolved_at),
                kalshi_status = COALESCE(NULLIF(excluded.kalshi_status, ''), forecast_predictions.kalshi_status),
                kalshi_result = COALESCE(NULLIF(excluded.kalshi_result, ''), forecast_predictions.kalshi_result)
            WHERE excluded.updated_at >= forecast_predictions.updated_at
            """,
            (
                prediction_id,
                ticker,
                str(row.get("eventTicker") or ""),
                horizon,
                generated_at,
                updated_at,
                str(row.get("closeTime") or ""),
                self._float(row.get("strike")),
                str(row.get("strikeLabel") or ""),
                self._float(row.get("btcPrice")),
                str(row.get("modelMode") or ""),
                self._float(row.get("rawYesProbability")),
                self._float(row.get("yesProbability")),
                self._float(row.get("noProbability")),
                str(row.get("predictedSide") or ""),
                str(row.get("betAction") or ""),
                str(row.get("betSide") or ""),
                self._float(row.get("betEdge")),
                self._float(row.get("betAsk")),
                self._float(row.get("betFair")),
                self._int(row.get("lockedAt")),
                actual,
                str(row.get("actualLabel") or "") if actual is not None else None,
                self._int(row.get("resolvedAt")),
                str(row.get("kalshiStatus") or ""),
                str(row.get("kalshiResult") or ""),
                self._json(row.get("payload") or row),
            ),
        )
        if actual is not None:
            conn.execute(
                """
                INSERT INTO resolved_outcomes (
                    ticker, event_ticker, actual, actual_label, resolved_at, kalshi_status, kalshi_result, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticker) DO UPDATE SET
                    actual = excluded.actual,
                    actual_label = excluded.actual_label,
                    resolved_at = excluded.resolved_at,
                    kalshi_status = excluded.kalshi_status,
                    kalshi_result = excluded.kalshi_result,
                    updated_at = excluded.updated_at
                """,
                (
                    ticker,
                    str(row.get("eventTicker") or ""),
                    actual,
                    str(row.get("actualLabel") or ("YES" if actual == 1 else "NO")),
                    self._int(row.get("resolvedAt")) or int(time.time()),
                    str(row.get("kalshiStatus") or ""),
                    str(row.get("kalshiResult") or ""),
                    int(time.time()),
                ),
            )

    def _insert_contract_quote(
        self,
        conn: sqlite3.Connection,
        contract: dict[str, Any],
        forecast: dict[str, Any],
        ts: int,
        source: str,
    ) -> None:
        ticker = str(contract.get("ticker") or "")
        if not ticker:
            return
        bet = forecast.get("betSignal") or {}
        quote_id = f"{source}:{ts}:{ticker}"
        conn.execute(
            """
            INSERT OR REPLACE INTO contract_quotes (
                id, ts, ticker, event_ticker, series_ticker, horizon_minutes, source,
                strike, strike_label, close_time, status, yes_bid, yes_ask, no_bid,
                no_ask, last_price, fair_price, model_yes_probability, model_no_probability,
                bet_action, bet_side, bet_edge, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                quote_id,
                ts,
                ticker,
                str(contract.get("eventTicker") or ""),
                str(contract.get("seriesTicker") or ""),
                int(forecast.get("horizonMinutes") or 0),
                source,
                self._float(contract.get("strike")),
                str(contract.get("strikeLabel") or ""),
                str(contract.get("closeTime") or ""),
                str(contract.get("status") or ""),
                self._float(contract.get("yesBid")),
                self._float(contract.get("yesAsk")),
                self._float(contract.get("noBid")),
                self._float(contract.get("noAsk")),
                self._float(contract.get("lastPrice")),
                self._float(bet.get("fairPrice")),
                self._float(forecast.get("yesProbability")),
                self._float(forecast.get("noProbability")),
                str(bet.get("action") or ""),
                str(bet.get("side") or ""),
                self._float(bet.get("edge")),
                self._json(self._compact_contract(contract)),
            ),
        )

    def _insert_ladder_quote(
        self,
        conn: sqlite3.Connection,
        row: dict[str, Any],
        forecast: dict[str, Any],
        ts: int,
    ) -> None:
        ticker = str(row.get("ticker") or "")
        if not ticker:
            return
        quote_id = f"ladder:{ts}:{ticker}"
        contract = forecast.get("contract") or {}
        conn.execute(
            """
            INSERT OR REPLACE INTO contract_quotes (
                id, ts, ticker, event_ticker, series_ticker, horizon_minutes, source,
                strike, strike_label, close_time, status, yes_bid, yes_ask, no_bid,
                no_ask, last_price, fair_price, model_yes_probability, model_no_probability,
                bet_action, bet_side, bet_edge, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                quote_id,
                ts,
                ticker,
                str(contract.get("eventTicker") or ""),
                str(contract.get("seriesTicker") or "KXBTCD"),
                int(forecast.get("horizonMinutes") or 0),
                "ladder",
                self._float(row.get("strike")),
                str(row.get("strikeLabel") or ""),
                str(contract.get("closeTime") or ""),
                str(contract.get("status") or ""),
                self._float(row.get("yesBid")),
                self._float(row.get("yesAsk")),
                self._float(row.get("noBid")),
                self._float(row.get("noAsk")),
                self._float(row.get("lastPrice")),
                self._float(row.get("fairPrice")),
                self._float(row.get("yesProbability")),
                self._float(row.get("noProbability")),
                str(row.get("action") or ""),
                str(row.get("side") or ""),
                self._float(row.get("edge")),
                self._json(row),
            ),
            )

    def _insert_paper_trades_for_forecast(
        self,
        conn: sqlite3.Connection,
        forecast: dict[str, Any],
        payload: dict[str, Any],
        generated_at: int,
        quote_source: str,
    ) -> None:
        contract = forecast.get("selectedContract") or forecast.get("contract") or {}
        ticker = str(contract.get("ticker") or "")
        horizon = int(forecast.get("horizonMinutes") or 0)
        if not ticker or not horizon:
            return
        event_ticker = str(contract.get("eventTicker") or contract.get("event_ticker") or "")
        prediction_id = f"{horizon}:{event_ticker or ticker}"
        quote_id = f"{quote_source}:{generated_at}:{ticker}"
        bet = forecast.get("betSignal") if isinstance(forecast.get("betSignal"), dict) else {}
        model_side = str(bet.get("side") or "").upper()
        if model_side in {"YES", "NO"}:
            self._insert_paper_trade(
                conn,
                prediction_id=prediction_id,
                quote_id=quote_id,
                ticker=ticker,
                event_ticker=event_ticker,
                horizon=horizon,
                generated_at=generated_at,
                close_time=str(contract.get("closeTime") or ""),
                source=f"{quote_source}_model_signal",
                decision=str(bet.get("action") or "PASS").upper(),
                side=model_side,
                ask=self._float(bet.get("ask")) or self._side_ask(contract, model_side),
                fair_price=self._side_fair_from_bet_or_forecast(bet, forecast, model_side),
                edge=self._side_edge_from_bet_or_quote(bet, forecast, contract, model_side),
                fee=self._float(bet.get("fee")) or self.DEFAULT_FEE,
                forecast=forecast,
                quote=contract,
                payload={"betSignal": bet, "kind": "model-signal"},
            )

        for side in ("YES", "NO"):
            ask = self._side_ask(contract, side)
            fair = self._side_probability_from_forecast(forecast, side)
            self._insert_paper_trade(
                conn,
                prediction_id=prediction_id,
                quote_id=quote_id,
                ticker=ticker,
                event_ticker=event_ticker,
                horizon=horizon,
                generated_at=generated_at,
                close_time=str(contract.get("closeTime") or ""),
                source=f"{quote_source}_counterfactual",
                decision="PAPER",
                side=side,
                ask=ask,
                fair_price=fair,
                edge=self._fee_adjusted_side_edge(fair, ask, self.DEFAULT_FEE),
                fee=self.DEFAULT_FEE,
                forecast=forecast,
                quote=contract,
                payload={"kind": "counterfactual"},
            )

    def _insert_paper_trades_for_ladder_row(
        self,
        conn: sqlite3.Connection,
        row: dict[str, Any],
        forecast: dict[str, Any],
        payload: dict[str, Any],
        generated_at: int,
    ) -> None:
        ticker = str(row.get("ticker") or "")
        horizon = int(forecast.get("horizonMinutes") or 0)
        action = str(row.get("action") or "").upper()
        row_side = str(row.get("side") or "").upper()
        if not ticker or not horizon or action != "BET" or row_side not in {"YES", "NO"}:
            return
        contract = forecast.get("contract") or forecast.get("selectedContract") or {}
        event_ticker = str(contract.get("eventTicker") or contract.get("event_ticker") or "")
        prediction_id = f"{horizon}:{event_ticker or ticker}"
        quote_id = f"ladder:{generated_at}:{ticker}"
        quote = {
            **contract,
            "ticker": ticker,
            "eventTicker": event_ticker,
            "strike": row.get("strike"),
            "strikeLabel": row.get("strikeLabel"),
            "closeTime": row.get("closeTime") or contract.get("closeTime"),
            "yesBid": row.get("yesBid"),
            "yesAsk": row.get("yesAsk"),
            "noBid": row.get("noBid"),
            "noAsk": row.get("noAsk"),
            "lastPrice": row.get("lastPrice"),
        }
        ladder_forecast = {
            **forecast,
            "yesProbability": row.get("yesProbability"),
            "noProbability": row.get("noProbability"),
            "targetPrice": row.get("strike"),
            "contractPricing": {
                **(forecast.get("contractPricing") if isinstance(forecast.get("contractPricing"), dict) else {}),
                "minutesToClose": row.get("minutesToClose"),
                "priceDistancePct": row.get("distanceToSpotPct"),
            },
            "betSignal": {
                "action": row.get("action"),
                "side": row.get("side"),
                "ask": row.get("ask"),
                "edge": row.get("edge"),
                "fairPrice": row.get("fairPrice"),
                "fee": row.get("fee"),
                "tradePolicy": row.get("tradePolicy"),
                "signalAgreement": row.get("signalAgreement"),
            },
        }
        self._insert_paper_trade(
            conn,
            prediction_id=prediction_id,
            quote_id=quote_id,
            ticker=ticker,
            event_ticker=event_ticker,
            horizon=horizon,
            generated_at=generated_at,
            close_time=str(quote.get("closeTime") or ""),
            source="ladder_model_signal",
            decision=action,
            side=row_side,
            ask=self._float(row.get("ask")) or self._side_ask(quote, row_side),
            fair_price=self._float(row.get("fairPrice")) or self._side_probability_from_forecast(ladder_forecast, row_side),
            edge=self._float(row.get("edge")),
            fee=self._float(row.get("fee")) or self.DEFAULT_FEE,
            forecast=ladder_forecast,
            quote=quote,
            payload={"ladderRow": row, "kind": "ladder-model-signal"},
        )

    @staticmethod
    def _is_pending_first_call(forecast: dict[str, Any]) -> bool:
        lock = forecast.get("predictionLock") if isinstance(forecast.get("predictionLock"), dict) else {}
        pending = forecast.get("firstPredictionLock") if isinstance(forecast.get("firstPredictionLock"), dict) else {}
        return bool(pending) and pending.get("locked") is False and not lock.get("lockedAt")

    def _is_unofficial_forecast(self, forecast: dict[str, Any]) -> bool:
        horizon = int(forecast.get("horizonMinutes") or 0)
        if self._is_pending_first_call(forecast):
            return True
        if horizon > 15:
            return False
        lock = forecast.get("predictionLock") if isinstance(forecast.get("predictionLock"), dict) else {}
        return self._int(lock.get("lockedAt")) is None

    def _is_unofficial_log_row(self, row: dict[str, Any]) -> bool:
        horizon = int(row.get("horizonMinutes") or 0)
        if horizon > 15:
            return False
        if self._int(row.get("lockedAt")) is not None:
            return False
        return True

    def _insert_paper_trade(
        self,
        conn: sqlite3.Connection,
        *,
        prediction_id: str,
        quote_id: str,
        ticker: str,
        event_ticker: str,
        horizon: int,
        generated_at: int,
        close_time: str,
        source: str,
        decision: str,
        side: str,
        ask: float | None,
        fair_price: float | None,
        edge: float | None,
        fee: float,
        forecast: dict[str, Any],
        quote: dict[str, Any],
        payload: dict[str, Any],
    ) -> None:
        clean_side = str(side or "").upper()
        ask_value = self._float(ask)
        fee_value = max(0.0, self._float(fee) if self._float(fee) is not None else self.DEFAULT_FEE)
        if clean_side not in {"YES", "NO"} or ask_value is None or ask_value <= 0 or ask_value >= 1:
            return
        fair_value = self._float(fair_price)
        edge_value = self._float(edge)
        if edge_value is None and fair_value is not None:
            edge_value = self._fee_adjusted_side_edge(fair_value, ask_value, fee_value)
        pricing = forecast.get("contractPricing") if isinstance(forecast.get("contractPricing"), dict) else {}
        policy = (forecast.get("betSignal") or {}).get("tradePolicy") if isinstance(forecast.get("betSignal"), dict) else {}
        if not isinstance(policy, dict):
            policy = {}
        hist_ev = policy.get("historicalFeatureEV") if isinstance(policy.get("historicalFeatureEV"), dict) else {}
        signal_agreement = (forecast.get("betSignal") or {}).get("signalAgreement") if isinstance(forecast.get("betSignal"), dict) else {}
        if not isinstance(signal_agreement, dict):
            signal_agreement = policy.get("signalAgreement") if isinstance(policy.get("signalAgreement"), dict) else {}
        trade_payload = {
            **payload,
            "forecast": self._compact_forecast(forecast),
            "quote": self._compact_contract(quote),
        }
        conn.execute(
            """
            INSERT INTO paper_trades (
                id, prediction_id, quote_id, ticker, event_ticker, horizon_minutes,
                generated_at, updated_at, close_time, source, decision, side,
                ask, fair_price, edge, fee, cost, model_yes_probability,
                predicted_side, volatility_regime, minutes_to_close, price_distance_pct,
                spread, market_mid, historical_feature_edge, signal_agreement_score,
                actual, won, pnl, resolved_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                updated_at = excluded.updated_at,
                decision = excluded.decision,
                ask = excluded.ask,
                fair_price = excluded.fair_price,
                edge = excluded.edge,
                fee = excluded.fee,
                cost = excluded.cost,
                model_yes_probability = excluded.model_yes_probability,
                predicted_side = excluded.predicted_side,
                volatility_regime = excluded.volatility_regime,
                minutes_to_close = excluded.minutes_to_close,
                price_distance_pct = excluded.price_distance_pct,
                spread = excluded.spread,
                market_mid = excluded.market_mid,
                historical_feature_edge = excluded.historical_feature_edge,
                signal_agreement_score = excluded.signal_agreement_score,
                payload_json = excluded.payload_json,
                actual = COALESCE(paper_trades.actual, excluded.actual),
                won = COALESCE(paper_trades.won, excluded.won),
                pnl = COALESCE(paper_trades.pnl, excluded.pnl),
                resolved_at = COALESCE(paper_trades.resolved_at, excluded.resolved_at)
            """
            ,
            (
                f"{source}:{generated_at}:{ticker}:{clean_side}",
                prediction_id,
                quote_id,
                ticker,
                event_ticker,
                horizon,
                generated_at,
                int(time.time()),
                close_time,
                source,
                str(decision or "PAPER").upper(),
                clean_side,
                ask_value,
                fair_value,
                edge_value,
                fee_value,
                ask_value + fee_value,
                self._float((forecast.get("eventOutcome") or {}).get("yesProbability")) or self._float(forecast.get("yesProbability")),
                str((forecast.get("eventOutcome") or {}).get("predictedSide") or forecast.get("direction") or ""),
                str(forecast.get("volatilityRegime") or pricing.get("volatilityRegime") or ""),
                self._float(pricing.get("minutesToClose")),
                self._float(pricing.get("priceDistancePct")),
                self._side_spread(quote, clean_side),
                self._side_mid(quote, clean_side),
                self._float(hist_ev.get("edge")) if str(hist_ev.get("side") or "").upper() == clean_side else None,
                self._float(signal_agreement.get("agreement_score")),
                None,
                None,
                None,
                None,
                self._json(trade_payload),
            ),
        )

    def _resolve_paper_trades(self, conn: sqlite3.Connection) -> int:
        rows = conn.execute(
            """
            SELECT pt.id, pt.side, pt.ask, pt.fee, ro.actual, ro.resolved_at
            FROM paper_trades pt
            JOIN resolved_outcomes ro ON ro.ticker = pt.ticker
            WHERE ro.actual IN (0, 1)
              AND (pt.actual IS NULL OR pt.actual NOT IN (0, 1))
            LIMIT 50000
            """
        ).fetchall()
        for row in rows:
            side = str(row["side"] or "").upper()
            actual = self._int(row["actual"])
            ask = self._float(row["ask"])
            fee = self._float(row["fee"]) or self.DEFAULT_FEE
            if side not in {"YES", "NO"} or actual not in (0, 1) or ask is None:
                continue
            won = (side == "YES" and actual == 1) or (side == "NO" and actual == 0)
            cost = ask + fee
            pnl = (1.0 if won else 0.0) - cost
            conn.execute(
                """
                UPDATE paper_trades
                SET actual = ?, won = ?, pnl = ?, cost = ?, resolved_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    actual,
                    1 if won else 0,
                    round(pnl, 6),
                    round(cost, 6),
                    self._int(row["resolved_at"]) or int(time.time()),
                    int(time.time()),
                    row["id"],
                ),
            )
        return len(rows)

    def _side_ask(self, quote: dict[str, Any], side: str) -> float | None:
        return self._float(quote.get("yesAsk" if str(side).upper() == "YES" else "noAsk"))

    def _side_bid(self, quote: dict[str, Any], side: str) -> float | None:
        return self._float(quote.get("yesBid" if str(side).upper() == "YES" else "noBid"))

    def _side_mid(self, quote: dict[str, Any], side: str) -> float | None:
        bid = self._side_bid(quote, side)
        ask = self._side_ask(quote, side)
        if bid is None or ask is None:
            return None
        return (bid + ask) / 2.0

    def _side_spread(self, quote: dict[str, Any], side: str) -> float | None:
        bid = self._side_bid(quote, side)
        ask = self._side_ask(quote, side)
        if bid is None or ask is None:
            return None
        return ask - bid

    def _side_probability_from_forecast(self, forecast: dict[str, Any], side: str) -> float | None:
        outcome = forecast.get("eventOutcome") if isinstance(forecast.get("eventOutcome"), dict) else {}
        yes = self._float(outcome.get("yesProbability")) or self._float(forecast.get("yesProbability"))
        no = self._float(outcome.get("noProbability")) or self._float(forecast.get("noProbability"))
        if no is None and yes is not None:
            no = 1.0 - yes
        return yes if str(side).upper() == "YES" else no

    def _side_fair_from_bet_or_forecast(self, bet: dict[str, Any], forecast: dict[str, Any], side: str) -> float | None:
        if str(bet.get("side") or "").upper() == str(side).upper():
            fair = self._float(bet.get("fairPrice")) or self._float(bet.get("probability"))
            if fair is not None:
                return fair
        trade_yes = self._float(bet.get("tradeYesProbability"))
        if trade_yes is not None:
            return trade_yes if str(side).upper() == "YES" else 1.0 - trade_yes
        return self._side_probability_from_forecast(forecast, side)

    def _side_edge_from_bet_or_quote(
        self,
        bet: dict[str, Any],
        forecast: dict[str, Any],
        quote: dict[str, Any],
        side: str,
    ) -> float | None:
        clean_side = str(side).upper()
        edge = self._float(bet.get("yesEdge" if clean_side == "YES" else "noEdge"))
        if edge is not None:
            return edge
        if clean_side == str(bet.get("side") or "").upper():
            edge = self._float(bet.get("edge"))
            if edge is not None:
                return edge
        return self._fee_adjusted_side_edge(
            self._side_fair_from_bet_or_forecast(bet, forecast, clean_side),
            self._side_ask(quote, clean_side),
            self._float(bet.get("fee")) or self.DEFAULT_FEE,
        )

    def _fee_adjusted_side_edge(self, fair: float | None, ask: float | None, fee: float) -> float | None:
        fair_value = self._float(fair)
        ask_value = self._float(ask)
        if fair_value is None or ask_value is None:
            return None
        return fair_value - ask_value - max(0.0, float(fee or 0.0))

    def _paper_trade_ledger_summary(self, conn: sqlite3.Connection) -> dict[str, Any]:
        return {
            "overall": self._paper_trade_group(conn, self.PAPER_LEDGER_SCOPE),
            "modelBuys": self._paper_trade_group(conn, "source LIKE ? AND decision = ?", ("%model_signal", "BET")),
            "modelSignals": self._paper_trade_group(
                conn,
                "source = ? OR (source = ? AND decision = ?)",
                ("primary_model_signal", "ladder_model_signal", "BET"),
            ),
            "counterfactual": self._paper_trade_group(conn, "source = ?", ("primary_counterfactual",)),
            "counterfactualYes": self._paper_trade_group(conn, "source = ? AND side = ?", ("primary_counterfactual", "YES")),
            "counterfactualNo": self._paper_trade_group(conn, "source = ? AND side = ?", ("primary_counterfactual", "NO")),
            "byHorizon": [
                {"horizonMinutes": 15, **self._paper_trade_group(conn, f"{self.PAPER_LEDGER_SCOPE} AND horizon_minutes = ?", (15,))},
                {"horizonMinutes": 60, **self._paper_trade_group(conn, f"{self.PAPER_LEDGER_SCOPE} AND horizon_minutes = ?", (60,))},
            ],
            "updatedAt": int(time.time()),
        }

    def _paper_trade_group(
        self,
        conn: sqlite3.Connection,
        where: str = "",
        params: tuple[Any, ...] = (),
    ) -> dict[str, Any]:
        clause = f"WHERE {where}" if where else ""
        row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN actual IN (0, 1) THEN 1 ELSE 0 END) AS resolved,
                SUM(CASE WHEN actual IN (0, 1) AND won = 1 THEN 1 ELSE 0 END) AS wins,
                SUM(CASE WHEN actual IN (0, 1) AND won = 0 THEN 1 ELSE 0 END) AS losses,
                SUM(CASE WHEN actual IN (0, 1) THEN COALESCE(pnl, 0) ELSE 0 END) AS pnl,
                SUM(CASE WHEN actual IN (0, 1) THEN COALESCE(cost, 0) ELSE 0 END) AS cost
            FROM paper_trades
            {clause}
            """,
            tuple(params),
        ).fetchone()
        total = int(row["total"] or 0)
        resolved = int(row["resolved"] or 0)
        wins = int(row["wins"] or 0)
        losses = int(row["losses"] or 0)
        pnl = float(row["pnl"] or 0.0)
        cost = float(row["cost"] or 0.0)
        return {
            "total": total,
            "resolved": resolved,
            "pending": max(0, total - resolved),
            "wins": wins,
            "losses": losses,
            "hitRate": (wins / resolved) if resolved else None,
            "totalPnl": round(pnl, 4),
            "avgPnl": round(pnl / resolved, 4) if resolved else None,
            "totalCost": round(cost, 4),
            "roiOnCost": round(pnl / cost, 4) if cost > 0 else None,
        }

    def _maybe_prune(self, conn: sqlite3.Connection) -> None:
        now = int(time.time())
        if now - self._last_prune_ts < 3600:
            return
        cutoff = now - self.retention_days * 86400
        backfill_cutoff = now - max(self.retention_days, 90) * 86400
        conn.execute("DELETE FROM btc_ticks WHERE ts < ?", (cutoff,))
        conn.execute("DELETE FROM historical_btc_candles WHERE ts < ?", (backfill_cutoff,))
        conn.execute("DELETE FROM prediction_snapshots WHERE generated_at < ?", (cutoff,))
        conn.execute("DELETE FROM forecast_predictions WHERE first_generated_at < ?", (cutoff,))
        conn.execute("DELETE FROM contract_quotes WHERE ts < ?", (cutoff,))
        conn.execute("DELETE FROM paper_trades WHERE generated_at < ?", (cutoff,))
        conn.execute("DELETE FROM resolved_outcomes WHERE COALESCE(resolved_at, updated_at) < ?", (cutoff,))
        conn.execute("DELETE FROM historical_kalshi_markets WHERE updated_at < ?", (cutoff,))
        conn.execute("DELETE FROM historical_backfill_features WHERE prediction_ts < ?", (backfill_cutoff,))
        conn.execute(
            "INSERT OR REPLACE INTO store_metadata (key, value, updated_at) VALUES (?, ?, ?)",
            ("last_prune_cutoff", str(cutoff), now),
        )
        self._last_prune_ts = now

    def _compact_snapshot(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "generatedAt": payload.get("generatedAt"),
            "mode": payload.get("mode"),
            "market": payload.get("market"),
            "btcPrice": payload.get("btcPrice"),
            "modelInputs": payload.get("modelInputs"),
            "btcIndicators": payload.get("btcIndicators"),
            "recommendation": payload.get("recommendation"),
            "recommendationsByHorizon": payload.get("recommendationsByHorizon"),
            "learning": payload.get("learning"),
            "warning": payload.get("warning"),
        }

    def _compact_forecast(self, forecast: dict[str, Any]) -> dict[str, Any]:
        compact = dict(forecast)
        compact.pop("strikeLadder", None)
        contract = dict(compact.get("contract") or {})
        contract.pop("ladderContracts", None)
        compact["contract"] = contract
        return compact

    def _compact_contract(self, contract: dict[str, Any]) -> dict[str, Any]:
        compact = dict(contract)
        compact.pop("ladderContracts", None)
        return compact

    def _volatility_profile(self, payload: dict[str, Any]) -> dict[str, Any]:
        pricing = payload.get("contractPricing") if isinstance(payload.get("contractPricing"), dict) else {}
        indicators = payload.get("btcIndicators") if isinstance(payload.get("btcIndicators"), dict) else {}
        if not indicators:
            indicators = pricing.get("binanceIndicators") if isinstance(pricing.get("binanceIndicators"), dict) else {}
        micro = payload.get("microstructure") if isinstance(payload.get("microstructure"), dict) else {}
        if not micro:
            micro = pricing.get("microstructure") if isinstance(pricing.get("microstructure"), dict) else {}
        anomaly = payload.get("anomalyGuard") if isinstance(payload.get("anomalyGuard"), dict) else {}
        if not anomaly:
            anomaly = pricing.get("anomalyGuard") if isinstance(pricing.get("anomalyGuard"), dict) else {}
        price_action = payload.get("priceAction") if isinstance(payload.get("priceAction"), dict) else {}
        volume_spike = micro.get("volumeSpike") if isinstance(micro.get("volumeSpike"), dict) else {}
        if not volume_spike:
            volume_spike = indicators.get("volumeSpike") if isinstance(indicators.get("volumeSpike"), dict) else {}
        abs_1m = abs(self._float(indicators.get("return1m")) or 0.0)
        abs_5m = abs(self._float(indicators.get("return5m")) or 0.0)
        sigma = abs(self._float(pricing.get("priceActionSigma")) or self._float(price_action.get("sigma")) or 0.0)
        move_30s = abs(self._float(anomaly.get("movePct")) or 0.0)
        volume_multiplier = max(0.0, self._float(volume_spike.get("multiplier")) or 0.0)
        score = max(
            abs_1m / 0.0015 if abs_1m else 0.0,
            abs_5m / 0.0035 if abs_5m else 0.0,
            sigma / 0.0045 if sigma else 0.0,
            move_30s / 0.004 if move_30s else 0.0,
            (volume_multiplier - 1.0) / 1.5 if volume_multiplier > 1.0 else 0.0,
        )
        if anomaly.get("detected") or abs_1m >= 0.0015 or abs_5m >= 0.0035 or sigma >= 0.0045 or volume_multiplier >= 2.5:
            regime = "high"
        elif abs_1m >= 0.0008 or abs_5m >= 0.002 or sigma >= 0.0028 or move_30s >= 0.002 or volume_multiplier >= 1.5:
            regime = "normal"
        elif indicators or micro or price_action:
            regime = "quiet"
        else:
            regime = "unknown"
        reasons = []
        if abs_1m:
            reasons.append(f"1m {abs_1m * 100:.2f}%")
        if abs_5m:
            reasons.append(f"5m {abs_5m * 100:.2f}%")
        if sigma:
            reasons.append(f"sigma {sigma * 100:.2f}%")
        if volume_multiplier:
            reasons.append(f"volume x{volume_multiplier:.2f}")
        if anomaly.get("detected"):
            reasons.append("anomaly")
        return {"regime": regime, "score": round(score, 4), "reason": ", ".join(reasons)}

    @staticmethod
    def _window_return(points: list[tuple[int, float]], current: float, now: int, seconds: int) -> float | None:
        target = now - seconds
        previous = None
        for ts, price in points:
            if ts <= target:
                previous = price
            else:
                break
        if previous is None:
            previous = points[0][1]
        if previous <= 0 or current <= 0:
            return None
        return math.log(current / previous)

    @classmethod
    def _event_sigma(cls, points: list[tuple[int, float]], now: int, horizon_minutes: int) -> float:
        cutoff = now - max(15 * 60, horizon_minutes * 60)
        recent = [(ts, price) for ts, price in points if ts >= cutoff and price > 0]
        if len(recent) < 4:
            recent = points[-min(len(points), 120):]
        log_returns = [
            math.log(recent[i][1] / recent[i - 1][1])
            for i in range(1, len(recent))
            if recent[i - 1][1] > 0 and recent[i][1] > 0
        ]
        if not log_returns:
            return 0.0015 if horizon_minutes <= 15 else 0.0035
        variance = sum(value * value for value in log_returns) / len(log_returns)
        median_gap = cls._median_gap([ts for ts, _ in recent])
        steps = max(1.0, (horizon_minutes * 60.0) / max(1.0, median_gap))
        return max(0.0008, min(0.04, math.sqrt(variance * steps)))

    @staticmethod
    def _median_gap(timestamps: list[int]) -> float:
        gaps = sorted(
            timestamps[i] - timestamps[i - 1]
            for i in range(1, len(timestamps))
            if timestamps[i] > timestamps[i - 1]
        )
        if not gaps:
            return 60.0
        return float(gaps[len(gaps) // 2])

    @staticmethod
    def _weighted_return(returns: dict[str, float | None], weights: list[tuple[str, float]]) -> float:
        valid = [(returns.get(name), weight) for name, weight in weights if returns.get(name) is not None]
        total = sum(weight for _, weight in valid)
        if total <= 0:
            return 0.0
        return sum(float(value or 0.0) * weight for value, weight in valid) / total

    @staticmethod
    def _horizon_action(expected_return: float, sigma: float) -> dict[str, Any]:
        score = expected_return / max(sigma, 0.0008)
        up_probability = 1.0 / (1.0 + math.exp(-max(-8.0, min(8.0, score * 1.15))))
        return {
            "expectedReturn": expected_return,
            "sigma": sigma,
            "score": score,
            "upProbability": max(0.05, min(0.95, up_probability)),
        }

    @staticmethod
    def _sigmoid(value: float) -> float:
        bounded = max(-50.0, min(50.0, float(value or 0.0)))
        return 1.0 / (1.0 + math.exp(-bounded))

    @staticmethod
    def _clamp(value: float, low: float, high: float) -> float:
        return max(low, min(high, float(value)))

    @staticmethod
    def _json(payload: Any) -> str:
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)

    @staticmethod
    def _loads(value: Any) -> Any:
        if not value:
            return None
        try:
            return json.loads(str(value))
        except (TypeError, json.JSONDecodeError):
            return None

    @staticmethod
    def _float(value: Any) -> float | None:
        try:
            if value in (None, ""):
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _int(value: Any) -> int | None:
        try:
            if value in (None, ""):
                return None
            return int(float(value))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_time(value: Any) -> int | None:
        if not value:
            return None
        try:
            return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())
        except (TypeError, ValueError):
            return None
