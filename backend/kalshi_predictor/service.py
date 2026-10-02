from __future__ import annotations

import time
import json
import logging
import math
import re
import threading
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .anthropic_client import AnthropicClient
from .database import TenDayStore
from .features import (
    build_rows,
    detect_anomaly,
    feature_vector,
    fetch_binance_indicator_snapshot,
    fetch_coinbase_indicator_snapshot,
    normalize_candles,
)
from .external_signals import fetch_trade_flow_imbalance
from .historical_backfill import HistoricalBackfillJob
from .http import HttpError, get_json
from .kalshi_client import KalshiClient, MarketSelection
from .learning import OnlineCalibrator
from .market_summary import parse_history, simulated_summary, summarize_markets
from .model import Forecast, bootstrap_confidence_interval, train_and_predict
from .professional_engine import (
    append_prediction_jsonl,
    build_professional_prediction,
    professional_history_record,
)
from .settings import Settings


EVENT_LOCK_VERSION = 14
MICRO_GAP_THRESHOLD_PCT = 0.010
STABLE_UPDATE_CONFIRMATIONS = 3
STABLE_UPDATE_MIN_SECONDS = 25
STABLE_UPDATE_MIN_MARGIN = 0.08
STABLE_UPDATE_MIN_DELTA = 0.08
STABLE_UPDATE_NEAR_STRIKE_PCT = 0.030
DASHBOARD_PERFORMANCE_CACHE_SECONDS = 8
LOGGER = logging.getLogger("kalshi_btc.predictor")


class PredictorService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = KalshiClient(settings.kalshi_api_base)
        self.anthropic = AnthropicClient(settings.anthropic_api_key, settings.anthropic_model, settings.anthropic_max_tokens)
        self._cache: dict[str, Any] = {}
        self.cache_dir = settings.cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_file = self.cache_dir / "last_snapshot.json"
        self.past_file = self.cache_dir / "past_outcomes.json"
        self.vol_file = self.cache_dir / "btc_volatility.json"
        self.event_lock_file = self.cache_dir / "event_predictions.json"
        self.professional_history_file = self.cache_dir / "professional_predictions.jsonl"
        self.learning = OnlineCalibrator(self.cache_dir / "prediction_log.jsonl", self.cache_dir / "calibration.json")
        self.store = TenDayStore(Path(settings.database_path), settings.data_retention_days)
        self._background_prediction_refreshing = False
        self._background_outcome_refreshing = False
        self._background_history_refreshing = False
        self._startup_maintenance_running = False
        self._paper_ledger_refreshing = False
        self._performance_refreshing: set[str] = set()
        self._background_lock = threading.Lock()
        self._backfill_lock = threading.Lock()
        self._outcome_lock = threading.Lock()
        self._background_stop = threading.Event()
        self._first_call_repair_last_at = 0
        self._backfill_state: dict[str, Any] = {
            "running": False,
            "lastStartedAt": None,
            "lastFinishedAt": None,
            "lastError": "",
            "lastResult": None,
            "progress": {},
        }
        self._background_state: dict[str, Any] = {
            "enabled": settings.background_collector_enabled,
            "running": False,
            "startedAt": None,
            "lastSpotAt": None,
            "lastPredictionAt": None,
            "lastOutcomeSyncAt": None,
            "lastHistorySyncAt": None,
            "lastFeatureSyncAt": None,
            "lastFeatureSyncResult": None,
            "lastFeatureSyncError": "",
            "startupMaintenanceStatus": "pending",
            "startupMaintenanceAt": None,
            "lastError": "",
            "loopCount": 0,
        }
        if self.settings.background_collector_enabled:
            self._start_background_collector()
            self._schedule_startup_maintenance(delay_seconds=30)
        else:
            self._seed_resolved_outcomes_from_history()
            self._sync_database_from_log()
            self._repair_first_calls_from_locks()
            self._retrain_learning_from_database()
            self._background_state["startupMaintenanceStatus"] = "complete"
            self._background_state["startupMaintenanceAt"] = int(time.time())

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "kalshiApiBase": self.settings.kalshi_api_base,
            "lookbackDays": self.settings.lookback_days,
            "cacheTtlSeconds": self.settings.cache_ttl_seconds,
            "anthropicEnabled": self.anthropic.enabled(),
            "anthropicModel": self.settings.anthropic_model,
            "databasePath": self.settings.database_path,
            "dataRetentionDays": self.settings.data_retention_days,
            "eventFeeDollars": self.settings.event_fee_dollars,
            "firstPredictionStabilizeSeconds": self.settings.first_prediction_stabilize_seconds,
            "firstPredictionSampleSeconds": self.settings.first_prediction_sample_seconds,
            "firstPredictionMinSamples": self.settings.first_prediction_min_samples,
            "firstPredictionMaxStartSeconds": self.settings.first_prediction_max_start_seconds,
            "background": self.background_status(),
        }

    def markets(self) -> dict[str, Any]:
        selection = self._select_market()
        return {"selected": asdict(selection)}

    def performance(
        self,
        refresh: bool = False,
        page: int = 1,
        page_size: int = 100,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_filters = filters or {}
        cache_key = self._performance_cache_key(page, page_size, clean_filters)
        if not refresh:
            cached = self._cache.get(cache_key)
            if cached and time.time() - cached["created"] < DASHBOARD_PERFORMANCE_CACHE_SECONDS:
                payload = dict(cached["payload"])
                payload["cache"] = "hit"
                return payload
            if cached:
                self._schedule_performance_refresh(cache_key, page, page_size, clean_filters)
                payload = dict(cached["payload"])
                payload["cache"] = "stale-hit"
                payload["backgroundRefresh"] = True
                return payload

        if refresh:
            self._refresh_outcomes(max_checks=self.settings.outcome_check_limit)

        response = self._build_performance_response(refresh, page, page_size, clean_filters)
        if not refresh:
            self._cache[cache_key] = {"created": time.time(), "payload": response}
        return response

    def _build_performance_response(
        self,
        refresh: bool,
        page: int,
        page_size: int,
        filters: dict[str, Any],
    ) -> dict[str, Any]:
        if refresh or not self.settings.background_collector_enabled:
            self._sync_database_from_log()
            self._repair_first_calls_from_locks()

        requested_horizon = self._dashboard_horizon_filter(filters)
        if not refresh and self._can_use_fast_dashboard(filters, requested_horizon):
            fast = self.store.dashboard_fast_performance(int(requested_horizon or 15), page=page, page_size=page_size)
            model = self.learning.status()
            for summary in [fast["summary"], fast["filteredSummary"], *fast["byHorizon"], *fast["filteredByHorizon"]]:
                summary["trainedSamples"] = model.get("trainedSamples", 0)
                summary["modelUpdatedAt"] = model.get("updatedAt")
            return {
                "summary": fast["summary"],
                "byHorizon": fast["byHorizon"],
                "filteredSummary": fast["filteredSummary"],
                "filteredByHorizon": fast["filteredByHorizon"],
                "byVolatility": [],
                "filteredByVolatility": [],
                "paperTrading": {},
                "filteredPaperTrading": {},
                "paperTradingByHorizon": [],
                "activeFilters": filters,
                "recent": [self.learning._display_row(row) for row in fast["rows"]],
                "pagination": fast["pagination"],
                "updatedAt": int(time.time()),
                "cache": "local-fast",
                "source": "sqlite-fast",
                "paperLedger": self._cached_paper_ledger(blocking=False),
                "background": self.background_status(),
            }

        rows = self.store.learning_rows(limit=3000, horizon_minutes=requested_horizon)
        if rows:
            payload = self.learning.performance(
                None,
                rows=rows,
                page=page,
                page_size=page_size,
                filters=filters,
            )
            source = "sqlite"
        else:
            payload = self.learning.performance(
                None,
                page=page,
                page_size=page_size,
                filters=filters,
            )
            source = "prediction_log"
        response = {
            **payload,
            "cache": "miss" if refresh else "local",
            "source": source,
            "paperLedger": self._cached_paper_ledger(),
            "background": self.background_status(),
        }
        return response

    def _schedule_performance_refresh(
        self,
        cache_key: str,
        page: int,
        page_size: int,
        filters: dict[str, Any],
    ) -> None:
        with self._background_lock:
            if cache_key in self._performance_refreshing:
                return
            self._performance_refreshing.add(cache_key)
        thread = threading.Thread(
            target=self._background_performance_refresh,
            args=(cache_key, page, page_size, dict(filters)),
            daemon=True,
            name="kalshi-btc-dashboard-cache-refresh",
        )
        thread.start()

    def _background_performance_refresh(
        self,
        cache_key: str,
        page: int,
        page_size: int,
        filters: dict[str, Any],
    ) -> None:
        try:
            response = self._build_performance_response(False, page, page_size, filters)
            self._cache[cache_key] = {"created": time.time(), "payload": response}
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "dashboard performance cache refresh failed",
                extra={"event.action": "dashboard_performance_cache_refresh_failed", "error.type": type(exc).__name__},
            )
        finally:
            with self._background_lock:
                self._performance_refreshing.discard(cache_key)

    @staticmethod
    def _performance_cache_key(page: int, page_size: int, filters: dict[str, Any]) -> str:
        try:
            normalized_filters = json.dumps(filters or {}, sort_keys=True, separators=(",", ":"))
        except TypeError:
            normalized_filters = str(sorted((filters or {}).items()))
        return f"performance:{int(page or 1)}:{int(page_size or 100)}:{normalized_filters}"

    @staticmethod
    def _dashboard_horizon_filter(filters: dict[str, Any]) -> int | None:
        try:
            value = int(str((filters or {}).get("horizon") or ""))
        except (TypeError, ValueError):
            return None
        return value if value in (15, 60) else None

    @staticmethod
    def _can_use_fast_dashboard(filters: dict[str, Any], horizon: int | None) -> bool:
        if horizon not in (15, 60):
            return False
        filters = filters or {}
        simple_defaults = {
            "volatility": "all",
            "status": "all",
            "call": "all",
            "search": "",
            "dateFromTs": "",
            "dateToTs": "",
            "timeFromMinutes": "",
            "timeToMinutes": "",
        }
        return all(str(filters.get(key) or default) == default for key, default in simple_defaults.items())

    def _cached_paper_ledger(self, blocking: bool = True) -> dict[str, Any]:
        cached = self._cache.get("paper_trade_ledger")
        if cached and time.time() - cached["created"] < 30:
            return cached["payload"]
        if not blocking:
            self._schedule_paper_ledger_refresh()
            return cached["payload"] if cached else {}
        payload = self.store.paper_trade_ledger_summary()
        self._cache["paper_trade_ledger"] = {"created": time.time(), "payload": payload}
        return payload

    def _schedule_paper_ledger_refresh(self) -> None:
        with self._background_lock:
            if self._paper_ledger_refreshing:
                return
            self._paper_ledger_refreshing = True
        thread = threading.Thread(target=self._background_paper_ledger_refresh, daemon=True, name="kalshi-btc-paper-ledger-refresh")
        thread.start()

    def _background_paper_ledger_refresh(self) -> None:
        try:
            payload = self.store.paper_trade_ledger_summary()
            self._cache["paper_trade_ledger"] = {"created": time.time(), "payload": payload}
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "paper ledger cache refresh failed",
                extra={"event.action": "paper_ledger_cache_refresh_failed", "error.type": type(exc).__name__},
            )
        finally:
            with self._background_lock:
                self._paper_ledger_refreshing = False

    def _clear_performance_cache(self) -> None:
        for key in [key for key in self._cache if key.startswith("performance:")]:
            self._cache.pop(key, None)
        self._cache.pop("paper_trade_ledger", None)

    def database(self) -> dict[str, Any]:
        self._sync_database_from_log()
        self._repair_first_calls_from_locks()
        return {**self.store.stats(), "backfill": self.backfill_status(), "background": self.background_status()}

    def backfill(self, days: int = 30, run: bool = False, max_events_per_series: int | None = None) -> dict[str, Any]:
        if not run:
            return self.backfill_status()
        with self._backfill_lock:
            if self._backfill_state.get("running"):
                return self.backfill_status()
            self._backfill_state.update({
                "running": True,
                "lastStartedAt": int(time.time()),
                "lastFinishedAt": None,
                "lastError": "",
                "progress": {"phase": "queued", "days": days},
            })
        thread = threading.Thread(
            target=self._backfill_worker,
            args=(days, max_events_per_series),
            daemon=True,
            name="kalshi-btc-historical-backfill",
        )
        thread.start()
        return self.backfill_status()

    def backfill_status(self) -> dict[str, Any]:
        with self._backfill_lock:
            state = dict(self._backfill_state)
        try:
            stats = self.store.backfill_feature_stats()
        except Exception as exc:  # noqa: BLE001
            stats = {"error": str(exc)}
        return {**state, "storedFeatureStats": stats}

    def _backfill_worker(self, days: int, max_events_per_series: int | None) -> None:
        def update(progress: dict[str, Any]) -> None:
            with self._backfill_lock:
                self._backfill_state["progress"] = progress

        try:
            job = HistoricalBackfillJob(self.client, self.store, status_callback=update)
            result = job.run(days=days, max_events_per_series=max_events_per_series)
            with self._backfill_lock:
                self._backfill_state.update({
                    "running": False,
                    "lastFinishedAt": int(time.time()),
                    "lastError": "",
                    "lastResult": result,
                    "progress": {"phase": "complete", "updatedAt": int(time.time())},
                })
            self._cache.pop("past_outcomes", None)
            self._clear_performance_cache()
            LOGGER.info(
                "historical backfill completed",
                extra={
                    "event.action": "historical_backfill_completed",
                    "kalshi.backfill.days": days,
                    "kalshi.backfill.max_events_per_series": max_events_per_series,
                    "kalshi.backfill.result": result,
                },
            )
        except Exception as exc:  # noqa: BLE001
            with self._backfill_lock:
                self._backfill_state.update({
                    "running": False,
                    "lastFinishedAt": int(time.time()),
                    "lastError": str(exc),
                    "progress": {"phase": "failed", "error": str(exc), "updatedAt": int(time.time())},
                })
            LOGGER.exception(
                "historical backfill failed",
                extra={
                    "event.action": "historical_backfill_failed",
                    "kalshi.backfill.days": days,
                    "kalshi.backfill.max_events_per_series": max_events_per_series,
                },
            )

    def ask(self, query: str) -> dict[str, Any]:
        clean_query = (query or "").strip() or "Should I buy now and show last 5 hours results"
        lower = clean_query.lower()
        horizon = self._query_horizon(lower)
        window_seconds = self._query_window_seconds(lower)
        wants_results = any(token in lower for token in (
            "result", "results", "hit", "accuracy", "miss", "correct", "performance", "last", "hour", "hours", "today",
        ))
        wants_buy = any(token in lower for token in (
            "buy", "bet", "trade", "should", "which", "now", "entry", "stock",
        ))
        if not wants_results and not wants_buy:
            wants_buy = True
            wants_results = True

        source_rows = self.store.learning_rows(limit=20000)
        performance = self.learning.performance(None, rows=source_rows, page=1, page_size=300) if source_rows else self.learning.performance(None)
        rows = self._query_rows(performance.get("recent", []), window_seconds, horizon)
        stats = self._query_stats(rows)
        recommendations: list[dict[str, Any]] = []
        prediction_generated_at = None
        if wants_buy:
            prediction = self.predict(force=False)
            prediction_generated_at = prediction.get("generatedAt")
            recommendations = self._query_recommendations(prediction, horizon)

        answer_parts: list[str] = []
        if recommendations:
            buyable = [item for item in recommendations if item.get("action") == "BET"]
            if buyable:
                answer_parts.append("Buy signal exists: " + "; ".join(
                    f"{item['horizonLabel']} BUY {item['side']} on {item['strikeLabel']} at {item['buyAtOrBelow']}"
                    for item in buyable
                ) + ".")
            else:
                answer_parts.append("Skip trade right now. The current model does not show fee-adjusted value that clears the buy rules.")
            answer_parts.append("Current calls: " + "; ".join(
                f"{item['horizonLabel']} first {item['firstCall']} latest {item['latestCall']} decision {item['decisionLabel']}"
                for item in recommendations
            ) + ".")
        if wants_results:
            scope = f"{self._query_window_label(window_seconds)}"
            if horizon:
                scope += f" for {horizon}m"
            if stats["resolved"]:
                answer_parts.append(
                    f"Results in {scope}: {stats['resolved']} resolved, {stats['correct']} correct, "
                    f"first-call hit rate {stats['hitRatePct']}."
                )
            else:
                answer_parts.append(
                    f"Results in {scope}: no resolved first-call outcomes yet; {stats['pending']} pending rows are still waiting."
                )
            if stats["betResolved"]:
                answer_parts.append(
                    f"Logged buys in this window: {stats['betResolved']} resolved, {stats['betCorrect']} won, "
                    f"buy hit rate {stats['betHitRatePct']}."
                )
        return {
            "query": clean_query,
            "answer": " ".join(answer_parts).strip(),
            "intent": {
                "buy": wants_buy,
                "results": wants_results,
                "horizonMinutes": horizon,
                "windowSeconds": window_seconds,
                "windowLabel": self._query_window_label(window_seconds),
            },
            "recommendations": recommendations,
            "stats": stats,
            "rows": rows[:50],
            "performanceSummary": performance.get("summary", {}),
            "predictionGeneratedAt": prediction_generated_at,
            "generatedAt": int(time.time()),
        }

    def spot(self) -> dict[str, Any]:
        cache_key = "spot"
        cached = self._cache.get(cache_key)
        if cached and time.time() - cached["created"] < 0.8:
            return {**cached["payload"], "cache": "hit"}
        btc_price = self._btc_spot_price()
        generated_at = int(time.time())
        self._record_spot(btc_price, generated_at)
        base = self._latest_prediction_payload()
        payload: dict[str, Any] = {
            "btcPrice": btc_price,
            "generatedAt": generated_at,
            "baseGeneratedAt": base.get("generatedAt") if base else None,
        }
        if base:
            market = base.get("market", {})
            forecasts = base.get("forecasts", [])
            live_forecasts_full = self._live_forecasts_for_spot(forecasts, btc_price)
            live_forecasts = [self._compact_live_forecast(forecast) for forecast in live_forecasts_full]
            payload.update({
                "mode": f"{base.get('mode', 'model')}-locked-live-spot",
                "market": market,
                "liveForecasts": live_forecasts,
                "decisionHorizonMinutes": 15,
                "decisionMode": "15m-earning-60m-context",
                "recommendation": self._money_recommendation(self._decision_forecasts(forecasts)),
                "recommendationsByHorizon": self._recommendations_by_horizon(forecasts),
                "learning": self.learning.status(),
                "pastData": base.get("pastData") or self._past_outcome_stats(),
            })
        self._cache[cache_key] = {"created": time.time(), "payload": payload}
        return {**payload, "cache": "miss"}

    def predict(self, force: bool = False) -> dict[str, Any]:
        cache_key = "prediction"
        cached = self._cache.get(cache_key)
        if not force:
            if cached:
                stale = time.time() - cached["created"] >= self.settings.cache_ttl_seconds
                if stale:
                    self._schedule_prediction_refresh()
                payload = self._with_decision_focus(cached["payload"])
                return {**payload, "cache": "stale-hit" if stale else "hit", "backgroundRefresh": stale}
            snapshot = self._load_snapshot()
            if snapshot:
                generated_at = int(snapshot.get("generatedAt") or 0)
                stale = time.time() - generated_at >= self.settings.cache_ttl_seconds
                snapshot = self._with_decision_focus(snapshot)
                self._cache[cache_key] = {"created": generated_at or time.time(), "payload": snapshot}
                if stale:
                    self._schedule_prediction_refresh()
                return {**snapshot, "cache": "file-stale-hit" if stale else "file-hit", "backgroundRefresh": stale}
        btc_price = self._btc_spot_price()
        self._record_spot(btc_price, int(time.time()))
        summary, summary_warning = self._load_summary()
        prediction, model_mode, model_warning = self._ai_or_local_prediction(summary, btc_price)
        past_data = self._past_outcome_stats()
        market = summary.get("markets", [{}])[0] if summary.get("markets") else {
            "ticker": "SIMULATED-BTC",
            "title": "Simulated BTC market summary",
            "source": "simulated-fallback",
            "close_time": "",
        }
        learning_status = self._learning_status_for_prediction()
        price_action = self._price_action_profile(float(btc_price.get("usd") or 0.0))
        btc_indicators = self._btc_indicator_snapshot()
        microstructure = self._microstructure_snapshot(btc_indicators)
        anomaly_guard = self._anomaly_guard()
        session_hour_rate = self.store.get_session_hour_rate(datetime.now(timezone.utc).hour)
        forecasts = self._forecasts_from_prediction(prediction, btc_price)
        forecasts = self._apply_learning(forecasts, market)
        forecasts = self._apply_past_outcomes(forecasts, past_data)
        forecasts = self._attach_price_action(forecasts, price_action)
        forecasts = self._attach_contracts(forecasts, btc_price, btc_indicators, microstructure, anomaly_guard, session_hour_rate)
        forecasts = self._apply_event_locks(forecasts)
        recommendation = self._money_recommendation(self._decision_forecasts(forecasts))
        recommendations_by_horizon = self._recommendations_by_horizon(forecasts)
        payload = {
            "mode": model_mode,
            "market": market,
            "btcPrice": btc_price,
            "summary": summary,
            "modelInputs": {
                "kalshiContractsScanned": summary.get("contractsScanned", 0),
                "avgDailyVolume": summary.get("avgDailyVolume", 0),
                "marketResolutionRate": summary.get("marketResolutionRate", 0),
                "impliedVolatilityIndex": summary.get("impliedVolatilityIndex", 0),
                "thirtyDayYesBias": summary.get("thirtyDayYesBias", "neutral"),
                "lastDataSync": int(time.time()),
                "resolvedBtcOutcomeSamples": past_data.get("totalSamples", 0),
                "priceActionSamples": price_action.get("samples", 0),
                "priceActionSource": price_action.get("source", "local-btc-ticks"),
                "binance1mSamples": btc_indicators.get("samples", 0),
                "binanceRsi14": btc_indicators.get("rsi14"),
                "binanceMacdHist": btc_indicators.get("macdHist"),
                "binanceReturn1m": btc_indicators.get("return1m"),
                "binanceReturn5m": btc_indicators.get("return5m"),
                "bollingerB": microstructure.get("bollingerB"),
                "vwapDeviationPct": microstructure.get("vwapDeviationPct"),
                "volumeSpike": microstructure.get("volumeSpike"),
                "tradeFlow": microstructure.get("tradeFlow"),
                "anomalyGuard": anomaly_guard,
                "sessionHourRate": session_hour_rate,
                "binanceIndicatorSource": btc_indicators.get("source", "binance-btcusdt-1m"),
            },
            "btcIndicators": btc_indicators,
            "microstructure": microstructure,
            "anomalyGuard": anomaly_guard,
            "sessionHourRate": session_hour_rate,
            "candles": {
                "count": summary.get("historyContractsScanned", 0),
                "lookbackDays": self.settings.lookback_days,
                "intervalMinutes": self.settings.candle_period // 60,
                "firstTs": None,
                "lastTs": None,
            },
            "forecasts": forecasts,
            "decisionHorizonMinutes": 15,
            "decisionMode": "15m-earning-60m-context",
            "recommendation": recommendation,
            "recommendationsByHorizon": recommendations_by_horizon,
            "learning": learning_status,
            "pastData": past_data,
            "priceAction": price_action,
            "background": self.background_status(),
            "generatedAt": int(time.time()),
            "warning": " ".join(x for x in (summary_warning, model_warning) if x),
        }
        self._save_snapshot(payload)
        self.learning.record_prediction(payload)
        self._record_prediction(payload)
        self._record_professional_history(payload)
        self._log_prediction_payload(payload)
        self._sync_database_from_log()
        payload = self._with_decision_focus(payload)
        self._cache[cache_key] = {"created": time.time(), "payload": payload}
        return {**payload, "cache": "miss"}

    def _with_decision_focus(self, payload: dict[str, Any]) -> dict[str, Any]:
        forecasts = payload.get("forecasts") if isinstance(payload, dict) else None
        if not isinstance(forecasts, list) or not forecasts:
            return payload
        next_payload = dict(payload)
        next_payload["decisionHorizonMinutes"] = 15
        next_payload["decisionMode"] = "15m-earning-60m-context"
        next_payload["recommendation"] = self._money_recommendation(self._decision_forecasts(forecasts))
        if not isinstance(next_payload.get("recommendationsByHorizon"), dict):
            next_payload["recommendationsByHorizon"] = self._recommendations_by_horizon(forecasts)
        return next_payload

    @staticmethod
    def _decision_forecasts(forecasts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        primary = [
            forecast for forecast in forecasts
            if int(forecast.get("horizonMinutes") or 0) == 15
        ]
        return primary or forecasts[:1]

    def _query_horizon(self, text: str) -> int | None:
        if re.search(r"\b15\s*(m|min|minute|minutes)\b", text):
            return 15
        if re.search(r"\b(60\s*(m|min|minute|minutes)|1\s*(h|hr|hour)|one\s*hour)\b", text):
            return 60
        return None

    def _query_window_seconds(self, text: str) -> int:
        if "today" in text:
            now = datetime.now()
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            return max(3600, int((now - midnight).total_seconds()))
        if "yesterday" in text:
            return 48 * 3600
        match = re.search(r"\blast\s+(\d{1,3})\s*(h|hr|hrs|hour|hours)\b", text)
        if match:
            return max(1, min(168, int(match.group(1)))) * 3600
        match = re.search(r"\b(\d{1,3})\s*(h|hr|hrs|hour|hours)\b", text)
        if match:
            return max(1, min(168, int(match.group(1)))) * 3600
        match = re.search(r"\blast\s+(\d{1,3})\s*(m|min|mins|minute|minutes)\b", text)
        if match:
            return max(5, min(240, int(match.group(1)))) * 60
        if "last hour" in text or "1 hour" in text or "one hour" in text:
            return 3600
        if "last day" in text or "24 hour" in text:
            return 24 * 3600
        return 5 * 3600

    def _query_rows(self, rows: list[dict[str, Any]], window_seconds: int, horizon: int | None) -> list[dict[str, Any]]:
        since = int(time.time()) - int(window_seconds)
        filtered: list[dict[str, Any]] = []
        for row in rows:
            row_horizon = int(row.get("horizonMinutes") or 0)
            if horizon and row_horizon != horizon:
                continue
            activity_ts = max(
                int(row.get("resolvedAt") or 0),
                int(row.get("lastUpdatedAt") or 0),
                int(row.get("generatedAt") or 0),
            )
            if activity_ts >= since:
                filtered.append(row)
        return sorted(filtered, key=lambda item: max(
            int(item.get("resolvedAt") or 0),
            int(item.get("lastUpdatedAt") or 0),
            int(item.get("generatedAt") or 0),
        ), reverse=True)

    def _query_stats(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        resolved = [row for row in rows if row.get("actual") in (0, 1)]
        pending = [row for row in rows if row.get("actual") not in (0, 1)]
        correct = [row for row in resolved if row.get("correct") is True]
        bet_resolved = [row for row in resolved if row.get("betAction") == "BET"]
        bet_correct = [row for row in bet_resolved if row.get("betCorrect") is True]
        return {
            "total": len(rows),
            "resolved": len(resolved),
            "pending": len(pending),
            "correct": len(correct),
            "miss": len(resolved) - len(correct),
            "hitRate": (len(correct) / len(resolved)) if resolved else None,
            "hitRatePct": self._fmt_pct((len(correct) / len(resolved)) if resolved else None),
            "betResolved": len(bet_resolved),
            "betCorrect": len(bet_correct),
            "betMiss": len(bet_resolved) - len(bet_correct),
            "betHitRate": (len(bet_correct) / len(bet_resolved)) if bet_resolved else None,
            "betHitRatePct": self._fmt_pct((len(bet_correct) / len(bet_resolved)) if bet_resolved else None),
        }

    def _query_recommendations(self, prediction: dict[str, Any], horizon: int | None) -> list[dict[str, Any]]:
        recommendations: list[dict[str, Any]] = []
        for forecast in prediction.get("forecasts", []):
            forecast_horizon = int(forecast.get("horizonMinutes") or 0)
            if horizon and forecast_horizon != horizon:
                continue
            outcome = forecast.get("eventOutcome") or {}
            latest = forecast.get("stableLatestForecast") or forecast.get("latestForecast") or {}
            bet = forecast.get("betSignal") or {}
            plan = bet.get("tradePlan") or {}
            contract = forecast.get("selectedContract") or forecast.get("contract") or {}
            yes = self._float(outcome.get("yesProbability", forecast.get("yesProbability")))
            latest_yes = self._float(latest.get("yesProbability")) or self._float((forecast.get("predictionChange") or {}).get("currentYesProbability")) or yes
            latest_side = latest.get("predictedSide") or (forecast.get("predictionChange") or {}).get("currentSide") or outcome.get("predictedSide")
            first_call_status = self._first_call_status(forecast)
            first_call_label = (
                first_call_status
                if first_call_status in {"PENDING", "MISSED", "UNSCORED"}
                else f"{outcome.get('predictedSide') or '--'} {self._fmt_pct(yes)}"
            )
            recommendations.append({
                "horizonMinutes": forecast_horizon,
                "horizonLabel": "15m" if forecast_horizon <= 15 else "60m",
                "ticker": contract.get("ticker") or "",
                "eventTicker": contract.get("eventTicker") or "",
                "strikeLabel": contract.get("strikeLabel") or "",
                "closeTime": contract.get("closeTime") or "",
                "firstCall": first_call_label,
                "latestCall": f"{latest_side or '--'} {self._fmt_pct(latest_yes)}",
                "decisionLabel": bet.get("decisionLabel") or ("BUY " + str(bet.get("side") or "") if bet.get("action") == "BET" else "SKIP TRADE"),
                "action": bet.get("action") or "",
                "side": bet.get("side") or "",
                "fairPrice": bet.get("fairPrice"),
                "ask": bet.get("ask"),
                "edge": bet.get("edge"),
                "buyAtOrBelow": self._fmt_cents(plan.get("buyAtOrBelow")),
                "reason": bet.get("reason") or "",
                "plan": plan.get("summary") or "",
                "projectedClosePrice": forecast.get("projectedClosePrice"),
                "projectedCloseLow": forecast.get("projectedCloseLow"),
                "projectedCloseHigh": forecast.get("projectedCloseHigh"),
            })
        return recommendations

    @staticmethod
    def _query_window_label(seconds: int) -> str:
        if seconds % 3600 == 0:
            hours = seconds // 3600
            return "last hour" if hours == 1 else f"last {hours} hours"
        minutes = seconds // 60
        return f"last {minutes} minutes"

    @staticmethod
    def _is_first_call_pending(forecast: dict[str, Any]) -> bool:
        lock = forecast.get("predictionLock") if isinstance(forecast.get("predictionLock"), dict) else {}
        pending = forecast.get("firstPredictionLock") if isinstance(forecast.get("firstPredictionLock"), dict) else {}
        return bool(pending) and pending.get("locked") is False and not lock.get("lockedAt")

    @classmethod
    def _first_call_status(cls, forecast: dict[str, Any]) -> str:
        lock = forecast.get("predictionLock") if isinstance(forecast.get("predictionLock"), dict) else {}
        pending = forecast.get("firstPredictionLock") if isinstance(forecast.get("firstPredictionLock"), dict) else {}
        if bool(pending) and pending.get("locked") is False and not lock.get("lockedAt"):
            return "MISSED" if pending.get("reason") == "missed_first_call_window" else "PENDING"
        if lock.get("lockedAt"):
            return "LOCKED"
        if int(forecast.get("horizonMinutes") or 0) <= 15:
            return "UNSCORED"
        return "LOCKED"

    @staticmethod
    def _fmt_cents(value: Any) -> str:
        try:
            if value in (None, ""):
                return "--"
            return f"{round(float(value) * 100)} cents"
        except (TypeError, ValueError):
            return "--"

    def _record_spot(self, btc_price: dict[str, Any], generated_at: int) -> None:
        try:
            self.store.record_spot(btc_price, generated_at)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "database spot write failed",
                extra={"event.action": "database_spot_write_failed", "error.type": type(exc).__name__},
            )

    def _record_prediction(self, payload: dict[str, Any]) -> None:
        try:
            self.store.record_prediction_payload(payload)
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "database prediction write failed",
                extra={"event.action": "database_prediction_write_failed", "error.type": type(exc).__name__},
            )

    def _record_professional_history(self, payload: dict[str, Any]) -> None:
        try:
            for forecast in payload.get("forecasts", []):
                append_prediction_jsonl(self.professional_history_file, professional_history_record(payload, forecast))
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "professional prediction history write failed",
                extra={"event.action": "professional_prediction_history_write_failed", "error.type": type(exc).__name__},
            )

    def _log_prediction_payload(self, payload: dict[str, Any]) -> None:
        try:
            generated_at = int(payload.get("generatedAt") or time.time())
            btc_price = payload.get("btcPrice") if isinstance(payload.get("btcPrice"), dict) else {}
            recommendation = payload.get("recommendation") if isinstance(payload.get("recommendation"), dict) else {}
            forecasts = payload.get("forecasts") if isinstance(payload.get("forecasts"), list) else []
            for forecast in forecasts:
                if not isinstance(forecast, dict):
                    continue
                event_outcome = forecast.get("eventOutcome") if isinstance(forecast.get("eventOutcome"), dict) else {}
                contract = forecast.get("selectedContract") or forecast.get("contract") or {}
                latest = forecast.get("stableLatestForecast") if isinstance(forecast.get("stableLatestForecast"), dict) else {}
                raw_latest = forecast.get("latestForecast") if isinstance(forecast.get("latestForecast"), dict) else {}
                change = forecast.get("predictionChange") if isinstance(forecast.get("predictionChange"), dict) else {}
                stability = forecast.get("predictionUpdateStability") if isinstance(forecast.get("predictionUpdateStability"), dict) else {}
                lock = forecast.get("predictionLock") if isinstance(forecast.get("predictionLock"), dict) else {}
                pending = forecast.get("firstPredictionLock") if isinstance(forecast.get("firstPredictionLock"), dict) else {}
                first_call_status = self._first_call_status(forecast)
                official_first_call = first_call_status == "LOCKED"
                first_call_side = event_outcome.get("predictedSide") or forecast.get("predictedSide") or ""
                first_call_yes = self._float(event_outcome.get("yesProbability") or forecast.get("yesProbability"))
                if not official_first_call:
                    first_call_side = ""
                    first_call_yes = None
                first_signal = forecast.get("firstBetSignal") if isinstance(forecast.get("firstBetSignal"), dict) else {}
                trade_policy = first_signal.get("tradePolicy") if isinstance(first_signal.get("tradePolicy"), dict) else {}
                if not trade_policy:
                    trade_policy = forecast.get("tradePolicy") if isinstance(forecast.get("tradePolicy"), dict) else {}
                LOGGER.info(
                    "prediction generated",
                    extra={
                        "event.action": "prediction_generated",
                        "event.created": generated_at,
                        "btc.spot.usd": self._float(btc_price.get("usd")),
                        "btc.horizon_minutes": int(forecast.get("horizonMinutes") or 0),
                        "btc.ticker": contract.get("ticker") or forecast.get("ticker") or latest.get("ticker") or "",
                        "btc.event_ticker": contract.get("eventTicker") or forecast.get("eventTicker") or latest.get("eventTicker") or "",
                        "btc.strike": self._float(contract.get("strike") or forecast.get("targetPrice")),
                        "btc.strike_label": contract.get("strikeLabel") or forecast.get("selectedStrikeLabel") or "",
                        "btc.first_call.official": official_first_call,
                        "btc.first_call.status": first_call_status.lower(),
                        "btc.first_call.reason": pending.get("reason") or "",
                        "btc.first_call.side": first_call_side,
                        "btc.first_call.yes_probability": first_call_yes,
                        "btc.updated_call.side": latest.get("predictedSide") or change.get("currentSide") or "",
                        "btc.updated_call.yes_probability": self._float(latest.get("yesProbability") or change.get("currentYesProbability")),
                        "btc.raw_updated_call.side": raw_latest.get("predictedSide") or "",
                        "btc.raw_updated_call.yes_probability": self._float(raw_latest.get("yesProbability")),
                        "btc.updated_call.stability": stability.get("status") or "",
                        "btc.prediction.changed": bool(change.get("changed")),
                        "btc.prediction.delta_yes_probability": self._float(change.get("deltaYesProbability")),
                        "btc.prediction_lock.status": lock.get("status") or "",
                        "btc.prediction_lock.mode": lock.get("mode") or "",
                        "btc.trade.decision": first_signal.get("decisionLabel") or forecast.get("betDecisionLabel") or recommendation.get("action") or "",
                        "btc.trade.side": first_signal.get("side") or forecast.get("betSide") or "",
                        "btc.trade.ask": self._float(first_signal.get("ask") or forecast.get("betAsk")),
                        "btc.trade.edge": self._float(first_signal.get("edge") or forecast.get("betEdge")),
                        "btc.trade.allowed": bool(trade_policy.get("allowed")),
                        "btc.trade.blockers": trade_policy.get("blockers") or [],
                        "btc.trade.notes": trade_policy.get("notes") or [],
                        "btc.volatility.regime": forecast.get("volatilityRegime") or "",
                        "btc.model.mode": payload.get("mode") or "",
                    },
                )
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "prediction observability log failed",
                extra={"event.action": "prediction_observability_log_failed", "error.type": type(exc).__name__},
            )

    def _sync_database_from_log(self) -> None:
        try:
            self.store.sync_prediction_log(self.learning.log_file)
            self.store.rebuild_session_hour_rates()
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning(
                "database log sync failed",
                extra={"event.action": "database_log_sync_failed", "error.type": type(exc).__name__},
            )

    def _repair_first_calls_from_locks(self) -> dict[str, Any]:
        try:
            now = int(time.time())
            if now - self._first_call_repair_last_at < 60:
                return {"locksChecked": 0, "rowsRepaired": 0, "skipped": True, "updatedAt": now}
            self._first_call_repair_last_at = now
            payload = self._load_json_file(self.event_lock_file) or {}
            locks = payload.get("locks") if isinstance(payload.get("locks"), dict) else {}
            result = self.store.repair_first_calls_from_locks(locks)
            self._background_state["firstCallLocksChecked"] = result.get("locksChecked")
            self._background_state["firstCallRowsRepaired"] = result.get("rowsRepaired")
            return result
        except Exception as exc:  # noqa: BLE001
            self._background_state["firstCallRepairError"] = str(exc)
            LOGGER.warning(
                "database first-call repair failed",
                extra={"event.action": "database_first_call_repair_failed", "error.type": type(exc).__name__},
            )
            return {"locksChecked": 0, "rowsRepaired": 0, "error": str(exc), "updatedAt": int(time.time())}

    def _retrain_learning_from_database(self) -> dict[str, Any]:
        try:
            rows = self.store.learning_rows(limit=5000)
            if rows:
                return self.learning.retrain(rows)
        except Exception as exc:  # noqa: BLE001
            print(f"database learning retrain failed: {exc}")
        return self.learning.status()

    def _seed_resolved_outcomes_from_history(self) -> None:
        try:
            seeded = self.store.seed_resolved_from_historical()
            self.store.rebuild_session_hour_rates()
            self._background_state["seededResolvedRows"] = seeded.get("resolvedRows")
            self._background_state["seededHistoricalRows"] = seeded.get("historicalRows")
            self._background_state["forecastRowsResolved"] = seeded.get("forecastRowsResolved")
        except Exception as exc:  # noqa: BLE001
            print(f"database historical seed failed: {exc}")

    def _schedule_startup_maintenance(self, delay_seconds: int = 30) -> None:
        with self._background_lock:
            if self._startup_maintenance_running:
                return
            self._startup_maintenance_running = True
            self._background_state["startupMaintenanceStatus"] = "queued"
        thread = threading.Thread(
            target=self._startup_maintenance,
            args=(max(0, int(delay_seconds or 0)),),
            daemon=True,
            name="kalshi-btc-startup-maintenance",
        )
        thread.start()

    def _startup_maintenance(self, delay_seconds: int) -> None:
        try:
            if delay_seconds:
                self._background_stop.wait(delay_seconds)
            if self._background_stop.is_set():
                return
            self._background_state["startupMaintenanceStatus"] = "running"
            self._repair_first_calls_from_locks()
            self._retrain_learning_from_database()
            self._clear_performance_cache()
            self._background_state["startupMaintenanceStatus"] = "complete"
            self._background_state["startupMaintenanceAt"] = int(time.time())
        except Exception as exc:  # noqa: BLE001
            self._background_state["startupMaintenanceStatus"] = f"failed: {exc}"
            self._background_state["lastError"] = str(exc)
            LOGGER.warning(
                "startup maintenance failed",
                extra={"event.action": "startup_maintenance_failed", "error.type": type(exc).__name__},
            )
        finally:
            with self._background_lock:
                self._startup_maintenance_running = False

    def background_status(self) -> dict[str, Any]:
        return {
            **self._background_state,
            "predictionRefreshing": self._background_prediction_refreshing,
            "outcomeRefreshing": self._background_outcome_refreshing,
            "historyRefreshing": self._background_history_refreshing,
            "startupMaintenanceRunning": self._startup_maintenance_running,
            "spotEverySeconds": self.settings.background_spot_seconds,
            "predictionEverySeconds": self.settings.background_prediction_seconds,
            "outcomeEverySeconds": self.settings.background_outcome_seconds,
            "historyEverySeconds": self.settings.background_history_seconds,
        }

    def _start_background_collector(self) -> None:
        with self._background_lock:
            if self._background_state.get("running"):
                return
            now = int(time.time())
            self._background_state.update({
                "running": True,
                "startedAt": now,
                "lastError": "",
            })
        thread = threading.Thread(target=self._background_collect_loop, daemon=True, name="kalshi-btc-collector")
        thread.start()

    def _background_collect_loop(self) -> None:
        last_spot = 0.0
        last_prediction = time.time()
        last_outcomes = time.time()
        history_interval = max(300, self.settings.background_history_seconds)
        last_history = time.time() - history_interval + 60
        # Let the HTTP server finish binding before the first network-heavy sync.
        self._background_stop.wait(2.0)
        while not self._background_stop.is_set():
            now = time.time()
            try:
                if now - last_spot >= max(1, self.settings.background_spot_seconds):
                    self._background_collect_spot()
                    last_spot = now
                if now - last_prediction >= max(10, self.settings.background_prediction_seconds):
                    self.predict(force=True)
                    self._background_state["lastPredictionAt"] = int(time.time())
                    last_prediction = now
                if now - last_outcomes >= max(10, self.settings.background_outcome_seconds):
                    self._schedule_outcome_refresh()
                    last_outcomes = now
                if now - last_history >= history_interval:
                    self._schedule_history_refresh()
                    last_history = now
                self._background_state["loopCount"] = int(self._background_state.get("loopCount") or 0) + 1
                self._background_state["lastError"] = ""
            except Exception as exc:  # noqa: BLE001
                self._background_state["lastError"] = str(exc)
                LOGGER.exception(
                    "background collector failed",
                    extra={"event.action": "background_collector_failed", "error.type": type(exc).__name__},
                )
            self._background_stop.wait(1.0)
        self._background_state["running"] = False

    def _background_collect_spot(self) -> None:
        btc_price = self._btc_spot_price()
        generated_at = int(time.time())
        self._record_spot(btc_price, generated_at)
        self._cache["spot"] = {
            "created": time.time(),
            "payload": {
                "btcPrice": btc_price,
                "generatedAt": generated_at,
                "baseGeneratedAt": (self._latest_prediction_payload() or {}).get("generatedAt"),
            },
        }
        self._background_state["lastSpotAt"] = generated_at

    def _sync_historical_features_from_store(self, max_markets: int = 2500) -> dict[str, Any]:
        def update(progress: dict[str, Any]) -> None:
            with self._backfill_lock:
                self._backfill_state["progress"] = {"mode": "background-incremental", **progress}

        with self._backfill_lock:
            if self._backfill_state.get("running"):
                result = {
                    "ok": False,
                    "skipped": True,
                    "reason": "historical feature sync skipped because another backfill is running",
                    "updatedAt": int(time.time()),
                }
                self._background_state["lastFeatureSyncResult"] = result
                return result
            self._backfill_state.update({
                "running": True,
                "lastStartedAt": int(time.time()),
                "lastFinishedAt": None,
                "lastError": "",
                "progress": {"mode": "background-incremental", "phase": "queued"},
            })
        try:
            days = max(30, min(90, int(self.settings.data_retention_days or 30)))
            job = HistoricalBackfillJob(self.client, self.store, status_callback=update)
            result = job.run_incremental_from_store(days=days, max_markets=max_markets)
            with self._backfill_lock:
                self._backfill_state.update({
                    "running": False,
                    "lastFinishedAt": int(time.time()),
                    "lastError": "",
                    "lastResult": result,
                    "progress": {"mode": "background-incremental", "phase": "complete", "updatedAt": int(time.time())},
                })
            self._background_state["lastFeatureSyncAt"] = int(time.time())
            self._background_state["lastFeatureSyncResult"] = {
                "source": result.get("source"),
                "marketsFound": result.get("marketsFound"),
                "featureRowsBuilt": result.get("featureRowsBuilt"),
                "featureRowsWritten": result.get("featureRowsWritten"),
                "btcCandlesFetched": result.get("btcCandlesFetched"),
                "updatedAt": result.get("updatedAt"),
            }
            self._background_state["lastFeatureSyncError"] = ""
            self._cache.pop("past_outcomes", None)
            self._clear_performance_cache()
            return result
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": str(exc), "updatedAt": int(time.time())}
            with self._backfill_lock:
                self._backfill_state.update({
                    "running": False,
                    "lastFinishedAt": int(time.time()),
                    "lastError": str(exc),
                    "lastResult": result,
                    "progress": {"mode": "background-incremental", "phase": "failed", "error": str(exc), "updatedAt": int(time.time())},
                })
            self._background_state["lastFeatureSyncAt"] = int(time.time())
            self._background_state["lastFeatureSyncResult"] = result
            self._background_state["lastFeatureSyncError"] = str(exc)
            print(f"historical feature sync failed: {exc}")
            return result

    def _schedule_outcome_refresh(self) -> None:
        with self._background_lock:
            if self._background_outcome_refreshing:
                return
            self._background_outcome_refreshing = True
        thread = threading.Thread(target=self._background_outcome_refresh, daemon=True)
        thread.start()

    def _background_outcome_refresh(self) -> None:
        try:
            self._refresh_outcomes(max_checks=self.settings.outcome_check_limit)
        except Exception as exc:  # noqa: BLE001
            print(f"background outcome refresh failed: {exc}")
            self._background_state["lastError"] = str(exc)
        finally:
            with self._background_lock:
                self._background_outcome_refreshing = False

    def _schedule_history_refresh(self) -> None:
        with self._background_lock:
            if self._background_history_refreshing:
                return
            self._background_history_refreshing = True
        thread = threading.Thread(target=self._background_history_refresh, daemon=True)
        thread.start()

    def _background_history_refresh(self) -> None:
        try:
            self._past_outcome_stats(force=True)
            self._sync_historical_features_from_store()
            self._background_state["lastHistorySyncAt"] = int(time.time())
        except Exception as exc:  # noqa: BLE001
            self._background_state["lastError"] = str(exc)
            LOGGER.exception(
                "background history refresh failed",
                extra={"event.action": "background_history_refresh_failed", "error.type": type(exc).__name__},
            )
        finally:
            with self._background_lock:
                self._background_history_refreshing = False

    def _refresh_outcomes(self, max_checks: int) -> dict[str, Any]:
        if not self._outcome_lock.acquire(blocking=False):
            return self.learning.status()
        try:
            status = self.learning.refresh(self.client, max_checks=max_checks)
            self._sync_database_from_log()
            status = self._retrain_learning_from_database()
            self._clear_performance_cache()
            self._background_state["lastOutcomeSyncAt"] = int(time.time())
            return status
        finally:
            self._outcome_lock.release()

    def _learning_status_for_prediction(self) -> dict[str, Any]:
        if self.settings.background_collector_enabled:
            self._schedule_outcome_refresh()
            return self.learning.status()
        return self._refresh_outcomes(max_checks=self.settings.outcome_check_limit)

    def _schedule_prediction_refresh(self) -> None:
        with self._background_lock:
            if self._background_prediction_refreshing:
                return
            self._background_prediction_refreshing = True
        thread = threading.Thread(target=self._background_prediction_refresh, daemon=True)
        thread.start()

    def _background_prediction_refresh(self) -> None:
        try:
            self.predict(force=True)
        except Exception as exc:  # noqa: BLE001
            print(f"background prediction refresh failed: {exc}")
        finally:
            with self._background_lock:
                self._background_prediction_refreshing = False

    def _apply_event_locks(self, forecasts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        payload = self._load_json_file(self.event_lock_file) or {"locks": {}}
        locks = payload.get("locks") if isinstance(payload.get("locks"), dict) else {}
        now = int(time.time())
        changed = False
        locked_forecasts = []
        active_keys: set[str] = set()
        for forecast in forecasts:
            key = self._event_lock_key(forecast)
            if not key:
                locked_forecasts.append(forecast)
                continue
            active_keys.add(key)
            existing = locks.get(key)
            existing_is_valid = (
                isinstance(existing, dict)
                and existing.get("lockVersion") == EVENT_LOCK_VERSION
                and isinstance(existing.get("forecast"), dict)
                and self._lock_matches_forecast(existing["forecast"], forecast)
            )
            if existing_is_valid and self._existing_lock_missed_first_call_window(existing, forecast):
                locks.pop(key, None)
                existing = None
                existing_is_valid = False
                changed = True
            if existing_is_valid:
                first_forecast = existing["forecast"]
                raw_snapshot = self._forecast_snapshot(forecast)
                stability = self._stable_prediction_update(existing, first_forecast, forecast, raw_snapshot)
                stable_forecast = self._forecast_from_snapshot(forecast, stability["stableForecast"])
                change = self._prediction_change(first_forecast, stable_forecast)
                raw_change = self._prediction_change(first_forecast, forecast)
                if stability.get("summary"):
                    change["summary"] = (
                        f"{change['summary']} {stability['summary']}"
                        if change.get("changed")
                        else stability["summary"]
                    )
                locked = self._locked_forecast_with_current_trade(first_forecast, forecast)
                locked["predictionLock"] = {
                    "key": key,
                    "lockedAt": existing.get("lockedAt"),
                    "updatedAt": now,
                    "mode": "first-call-frozen",
                    "status": "changed" if change["changed"] else "unchanged",
                    "version": EVENT_LOCK_VERSION,
                    "officialScoring": "first_prediction",
                }
                locked["predictionChange"] = change
                locked["rawPredictionChange"] = raw_change
                locked["latestForecast"] = raw_snapshot
                locked["stableLatestForecast"] = stability["stableForecast"]
                locked["predictionUpdateStability"] = self._public_stability_state(stability)
                locks[key] = {
                    "lockVersion": EVENT_LOCK_VERSION,
                    "lockedAt": existing.get("lockedAt") or now,
                    "updatedAt": now,
                    "closeTime": ((forecast.get("contract") or {}).get("closeTime") or ""),
                    "forecast": first_forecast,
                    "latestForecast": raw_snapshot,
                    "stableLatestForecast": stability["stableForecast"],
                    "stableUpdate": self._stored_stability_state(stability),
                }
                changed = changed or change["changed"]
                locked_forecasts.append(locked)
                continue
            seconds_to_close = self._seconds_to_close(forecast)
            seconds_since_event_open = self._seconds_since_event_open(forecast)
            should_lock, lock_reason = self.should_lock_first_call(
                "15m" if int(forecast.get("horizonMinutes") or 0) <= 15 else "60m",
                self._first_call_price_distance_pct(forecast),
                str((forecast.get("eventOutcome") or {}).get("confidence") or "").lower(),
                seconds_since_event_open,
                seconds_to_close,
            )
            if not should_lock:
                unlocked = dict(forecast)
                summary = (
                    "Missed the first-call window; this event will not be scored or traded."
                    if lock_reason == "missed_first_call_window"
                    else f"First official prediction not locked yet: {lock_reason}."
                )
                unlocked["firstPredictionLock"] = {
                    "locked": False,
                    "reason": lock_reason,
                    "priceDistancePct": self._first_call_price_distance_pct(forecast),
                    "secondsSinceEventOpen": round(seconds_since_event_open, 1),
                    "secondsToClose": round(seconds_to_close, 1),
                    "maxStartSeconds": self._first_call_max_start_seconds(),
                    "version": EVENT_LOCK_VERSION,
                }
                unlocked["predictionChange"] = {
                    "changed": False,
                    "summary": summary,
                    "previousSide": None,
                    "currentSide": ((forecast.get("eventOutcome") or {}).get("predictedSide")),
                    "previousYesProbability": None,
                    "currentYesProbability": (forecast.get("eventOutcome") or {}).get("yesProbability", forecast.get("yesProbability")),
                    "deltaYesProbability": 0.0,
                }
                locked_forecasts.append(unlocked)
                continue
            official = self._stabilize_first_forecast(forecast)
            locked = dict(official)
            locked["predictionLock"] = {
                "key": key,
                "lockedAt": now,
                "updatedAt": now,
                "mode": "first-call-frozen",
                "status": "new",
                "version": EVENT_LOCK_VERSION,
                "officialScoring": "first_prediction",
            }
            locked["predictionChange"] = {
                "changed": False,
                "summary": "First official prediction locked; hit rate will score this call.",
                "previousSide": None,
                "currentSide": ((locked.get("eventOutcome") or {}).get("predictedSide")),
                "previousYesProbability": None,
                "currentYesProbability": (locked.get("eventOutcome") or {}).get("yesProbability", locked.get("yesProbability")),
                "deltaYesProbability": 0.0,
            }
            locks[key] = {
                "lockVersion": EVENT_LOCK_VERSION,
                "lockedAt": now,
                "updatedAt": now,
                "closeTime": ((locked.get("contract") or {}).get("closeTime") or ""),
                "forecast": locked,
                "latestForecast": self._forecast_snapshot(locked),
                "stableLatestForecast": self._forecast_snapshot(locked),
                "stableUpdate": {
                    "status": "stable",
                    "candidate": None,
                    "candidateCount": 0,
                    "updatedAt": now,
                },
            }
            locked_forecasts.append(locked)
            changed = True
        for key, value in list(locks.items()):
            close_ts = self._parse_ts((value or {}).get("closeTime"))
            if close_ts and close_ts < time.time() - 3 * 86400:
                locks.pop(key, None)
                changed = True
        if changed:
            self._save_json_file(self.event_lock_file, {"updatedAt": now, "activeKeys": sorted(active_keys), "locks": locks})
        return locked_forecasts

    def should_lock_first_call(
        self,
        horizon: str,
        price_distance_pct: float,
        confidence: str,
        seconds_since_event_open: float,
        seconds_to_close: float,
    ) -> tuple[bool, str]:
        abs_dist = abs(float(price_distance_pct or 0.0))
        total = max(1.0, float(seconds_to_close or 0.0) + float(seconds_since_event_open or 0.0))
        elapsed_ratio = self._clamp(float(seconds_since_event_open or 0.0) / total, 0.0, 1.0)
        is_15m = str(horizon).lower().startswith("15")
        if is_15m and float(seconds_since_event_open or 0.0) > self._first_call_max_start_seconds():
            return False, "missed_first_call_window"
        if elapsed_ratio > 0.80:
            return True, "forced_final_window"
        guard_active = is_15m and float(seconds_since_event_open or 0.0) < self._first_call_guard_seconds()
        if guard_active and abs_dist < MICRO_GAP_THRESHOLD_PCT:
            return False, "micro_gap_skip"
        if guard_active and str(confidence or "").lower() == "low" and abs_dist < 0.05:
            return False, "low_confidence_near_strike"
        if is_15m and str(confidence or "").lower() == "low" and abs_dist < 0.05:
            return True, "guard_stabilized"
        return True, "normal"

    def _first_call_max_start_seconds(self) -> int:
        settings = getattr(self, "settings", None)
        value = getattr(settings, "first_prediction_max_start_seconds", 210)
        try:
            return max(30, int(value or 210))
        except (TypeError, ValueError):
            return 210

    def _first_call_guard_seconds(self) -> int:
        settings = getattr(self, "settings", None)
        value = getattr(settings, "first_prediction_stabilize_seconds", 15)
        try:
            return max(5, int(value or 15))
        except (TypeError, ValueError):
            return 15

    def _existing_lock_missed_first_call_window(self, existing: dict[str, Any], forecast: dict[str, Any]) -> bool:
        first_forecast = existing.get("forecast") if isinstance(existing, dict) else {}
        if not isinstance(first_forecast, dict):
            return False
        horizon = int(forecast.get("horizonMinutes") or first_forecast.get("horizonMinutes") or 0)
        if horizon > 15 or horizon <= 0:
            return False
        locked_at = self._float(existing.get("lockedAt"))
        if locked_at is None:
            return False
        close_ts = self._parse_ts((forecast.get("selectedContract") or {}).get("closeTime"))
        if not close_ts:
            close_ts = self._parse_ts((forecast.get("contract") or {}).get("closeTime"))
        if not close_ts:
            close_ts = self._parse_ts(existing.get("closeTime"))
        if not close_ts:
            close_ts = self._parse_ts(((first_forecast.get("selectedContract") or {}).get("closeTime")))
        if not close_ts:
            close_ts = self._parse_ts(((first_forecast.get("contract") or {}).get("closeTime")))
        if not close_ts:
            return False
        event_open_ts = close_ts - max(60.0, horizon * 60.0)
        return (locked_at - event_open_ts) > self._first_call_max_start_seconds()

    def _first_call_price_distance_pct(self, forecast: dict[str, Any]) -> float:
        pricing = forecast.get("contractPricing") if isinstance(forecast.get("contractPricing"), dict) else {}
        value = self._float(pricing.get("priceDistancePct"))
        if value is not None:
            return value
        expected = self._float(forecast.get("expectedMove"))
        if expected is not None:
            return expected * 100.0
        contract = forecast.get("selectedContract") or forecast.get("contract") or {}
        current = self._float(forecast.get("currentPrice"))
        strike = self._float(contract.get("strike")) or self._float(forecast.get("targetPrice"))
        if current is not None and strike is not None:
            return self._price_distance_pct(current, strike)
        return 0.0

    def _seconds_to_close(self, forecast: dict[str, Any]) -> float:
        contract = forecast.get("selectedContract") or forecast.get("contract") or {}
        close_ts = self._parse_ts(contract.get("closeTime"))
        if not close_ts:
            return 0.0
        return max(0.0, close_ts - time.time())

    def _seconds_since_event_open(self, forecast: dict[str, Any]) -> float:
        horizon = int(forecast.get("horizonMinutes") or 15)
        duration = max(60.0, horizon * 60.0)
        return max(0.0, duration - self._seconds_to_close(forecast))

    def _locked_forecast_with_current_trade(self, first_forecast: dict[str, Any], current_forecast: dict[str, Any]) -> dict[str, Any]:
        locked = dict(first_forecast)
        first_contract = first_forecast.get("selectedContract") or first_forecast.get("contract") or {}
        first_ticker = str(first_contract.get("ticker") or "")
        horizon = int(first_forecast.get("horizonMinutes") or current_forecast.get("horizonMinutes") or 0)
        refreshed_contract = None
        strike = self._float(first_contract.get("strike")) or self._float(first_forecast.get("targetPrice"))
        if horizon and strike is not None:
            try:
                candidate = self._contract_for_horizon(horizon, strike)
                if candidate.get("ticker") == first_ticker:
                    refreshed_contract = candidate
            except Exception:  # noqa: BLE001
                refreshed_contract = None
        current_contract = current_forecast.get("selectedContract") or current_forecast.get("contract") or {}
        if refreshed_contract is None and current_contract.get("ticker") == first_ticker:
            refreshed_contract = current_contract
        if refreshed_contract is not None:
            locked["contract"] = refreshed_contract
            locked["selectedContract"] = refreshed_contract
        for key in (
            "currentPrice",
            "btcIndicators",
            "microstructure",
            "anomalyGuard",
            "sessionHourRate",
            "historicalBackfillPrior",
            "volatilityRegime",
            "volatilityProfile",
            "confidenceInterval",
            "contractPricing",
            "professionalPrediction",
            "projectedClose",
            "projectedClosePrice",
            "projectedCloseLow",
            "projectedCloseHigh",
        ):
            if key in current_forecast and current_forecast.get(key) is not None:
                locked[key] = current_forecast.get(key)
        outcome = dict(first_forecast.get("eventOutcome") or {})
        yes = self._float(outcome.get("yesProbability", first_forecast.get("yesProbability"))) or 0.5
        yes = self._clamp(yes, 0.01, 0.99)
        outcome.update(self._event_outcome_from_yes(yes))
        locked.update({
            "eventOutcome": outcome,
            "yesProbability": yes,
            "noProbability": 1.0 - yes,
            "predictedYes": yes,
            "currentYes": yes,
            "direction": "up" if yes >= 0.56 else "down" if yes <= 0.44 else "flat",
            "firstBetSignal": first_forecast.get("betSignal"),
        })
        pricing = dict(locked.get("contractPricing") or {})
        active_contract = locked.get("selectedContract") or locked.get("contract") or {}
        if active_contract:
            pricing.update({
                "currentPrice": locked.get("currentPrice"),
                "strike": active_contract.get("strike"),
                "minutesToClose": self._minutes_to_close(active_contract, horizon or 15),
            })
            locked["contractPricing"] = pricing
        locked["betSignal"] = self._bet_signal(locked)
        return locked

    def _stabilize_first_forecast(self, forecast: dict[str, Any]) -> dict[str, Any]:
        horizon = int(forecast.get("horizonMinutes") or 0)
        plan = self._first_prediction_stabilization_plan(forecast)
        wait_seconds = int(plan.get("targetSeconds") or 0)
        max_wait_seconds = int(plan.get("maxSeconds") or wait_seconds)
        if horizon > 15 or wait_seconds <= 0:
            return forecast
        seconds_since_event_open = self._seconds_since_event_open(forecast)
        remaining_first_call_window = self._first_call_max_start_seconds() - seconds_since_event_open
        if remaining_first_call_window <= 0:
            locked = dict(forecast)
            locked["firstPredictionStabilization"] = {
                "enabled": True,
                "skipped": True,
                "reason": "First-call window already closed.",
                "sampleCount": 1,
                "seconds": 0,
            }
            return locked
        max_wait_seconds = min(max_wait_seconds, max(0, int(remaining_first_call_window)))
        wait_seconds = min(wait_seconds, max_wait_seconds)
        contract = forecast.get("contract") or {}
        close_ts = self._parse_ts(contract.get("closeTime"))
        now = time.time()
        if close_ts and close_ts - now < max(90, min(max_wait_seconds, wait_seconds) + 30):
            locked = dict(forecast)
            locked["firstPredictionStabilization"] = {
                "enabled": True,
                "skipped": True,
                "reason": "Event is too close to completion for a stabilization window.",
                "sampleCount": 1,
                "seconds": 0,
            }
            return locked
        interval = max(5, int(self.settings.first_prediction_sample_seconds or 15))
        min_samples = max(1, int(self.settings.first_prediction_min_samples or 3))
        started = time.time()
        samples = [forecast]
        stability = self._first_prediction_sample_stability([
            float((forecast.get("eventOutcome") or {}).get("yesProbability", forecast.get("yesProbability", 0.5)) or 0.5)
        ])
        while True:
            elapsed = time.time() - started
            yes_values = [
                float((sample.get("eventOutcome") or {}).get("yesProbability", sample.get("yesProbability", 0.5)) or 0.5)
                for sample in samples
            ]
            stability = self._first_prediction_sample_stability(yes_values)
            target_reached = elapsed >= wait_seconds and len(samples) >= min_samples
            if target_reached and stability.get("stable"):
                break
            if elapsed >= max_wait_seconds:
                break
            if elapsed + interval > max_wait_seconds + 1:
                break
            if close_ts and close_ts - time.time() < 90:
                break
            time.sleep(interval)
            sample = self._resample_first_forecast(forecast)
            if sample:
                samples.append(sample)
        yes_values = [
            float((sample.get("eventOutcome") or {}).get("yesProbability", sample.get("yesProbability", 0.5)) or 0.5)
            for sample in samples
        ]
        sorted_yes = sorted(yes_values)
        median_yes = sorted_yes[len(sorted_yes) // 2]
        selected_index = min(range(len(samples)), key=lambda idx: abs(yes_values[idx] - median_yes))
        locked = dict(samples[selected_index])
        locked["firstPredictionStabilization"] = {
            "enabled": True,
            "skipped": False,
            "sampleCount": len(samples),
            "seconds": round(time.time() - started, 1),
            "method": "median-of-sampled-window",
            "plan": plan,
            "stability": stability,
            "yesMin": min(yes_values),
            "yesMax": max(yes_values),
            "yesMedian": median_yes,
        }
        return locked

    def _first_prediction_stabilization_plan(self, forecast: dict[str, Any]) -> dict[str, Any]:
        horizon = int(forecast.get("horizonMinutes") or 0)
        base = max(5, int(getattr(self.settings, "first_prediction_stabilize_seconds", 30) or 30))
        max_start = self._first_call_max_start_seconds()
        if horizon > 15:
            return {"targetSeconds": 0, "maxSeconds": 0, "reasons": ["not_15m"]}
        seconds_since_event_open = self._seconds_since_event_open(forecast)
        remaining = max(0, int(max_start - seconds_since_event_open))
        outcome = forecast.get("eventOutcome") if isinstance(forecast.get("eventOutcome"), dict) else {}
        yes = self._float(outcome.get("yesProbability")) or self._float(forecast.get("yesProbability")) or 0.5
        margin = abs(float(yes) - 0.5)
        distance_pct = abs(self._first_call_price_distance_pct(forecast))
        confidence = str(outcome.get("confidence") or forecast.get("confidenceLabel") or "").lower()
        volatility = str(
            forecast.get("volatilityRegime")
            or outcome.get("volatilityRegime")
            or ((forecast.get("volatilityProfile") or {}).get("regime") if isinstance(forecast.get("volatilityProfile"), dict) else "")
            or ""
        ).lower()
        anomaly = forecast.get("anomalyGuard") if isinstance(forecast.get("anomalyGuard"), dict) else {}
        reasons: list[str] = []
        target = base
        if margin >= 0.18 and distance_pct >= 0.12 and confidence != "low" and volatility != "high":
            reasons.append("strong_margin_and_distance")
        elif margin >= 0.12 and distance_pct >= 0.08 and confidence != "low":
            target = max(target, 60)
            reasons.append("moderate_signal")
        else:
            target = max(target, 120)
            reasons.append("ambiguous_signal")
        if distance_pct < MICRO_GAP_THRESHOLD_PCT:
            target = max(target, 240)
            reasons.append("micro_gap_near_strike")
        elif distance_pct < 0.05:
            target = max(target, 180)
            reasons.append("near_strike")
        if margin < 0.06:
            target = max(target, 240)
            reasons.append("low_probability_margin")
        if confidence == "low":
            target = max(target, 180)
            reasons.append("low_confidence")
        if volatility == "high":
            target = max(target, 180)
            reasons.append("high_volatility")
        if anomaly.get("detected"):
            target = max(target, 240)
            reasons.append("short_window_anomaly")
        target = min(max_start, target)
        return {
            "targetSeconds": max(0, min(int(target), remaining)),
            "maxSeconds": max(0, min(max_start, remaining)),
            "baseSeconds": base,
            "maxStartSeconds": max_start,
            "secondsSinceEventOpen": round(seconds_since_event_open, 1),
            "priceDistancePct": round(distance_pct, 4),
            "probabilityMargin": round(margin, 4),
            "confidence": confidence or "unknown",
            "volatilityRegime": volatility or "unknown",
            "reasons": reasons,
        }

    @staticmethod
    def _first_prediction_sample_stability(yes_values: list[float]) -> dict[str, Any]:
        clean = [max(0.0, min(1.0, float(value))) for value in yes_values if value is not None]
        if not clean:
            return {"stable": False, "reason": "no_samples", "sampleCount": 0}
        yes_min = min(clean)
        yes_max = max(clean)
        span = yes_max - yes_min
        median = sorted(clean)[len(clean) // 2]
        crosses_side = yes_min < 0.5 < yes_max
        median_margin = abs(median - 0.5)
        stable = not crosses_side and span <= 0.10 and median_margin >= 0.04
        reasons = []
        if crosses_side:
            reasons.append("samples_cross_yes_no_boundary")
        if span > 0.10:
            reasons.append("sample_range_too_wide")
        if median_margin < 0.04:
            reasons.append("median_too_close_to_50_50")
        return {
            "stable": stable,
            "reason": "stable" if stable else ", ".join(reasons) or "insufficient_margin",
            "sampleCount": len(clean),
            "yesMin": round(yes_min, 4),
            "yesMax": round(yes_max, 4),
            "yesMedian": round(median, 4),
            "yesRange": round(span, 4),
        }

    def _resample_first_forecast(self, forecast: dict[str, Any]) -> dict[str, Any] | None:
        try:
            horizon = int(forecast.get("horizonMinutes") or 0)
            base_model_yes = ((forecast.get("contractPricing") or {}).get("modelProbabilityBeforeStrikePricing"))
            if base_model_yes is None:
                base_model_yes = forecast.get("rawYesProbability", forecast.get("yesProbability", 0.5))
            base_model_yes = self._clamp(float(base_model_yes or 0.5), 0.01, 0.99)
            btc_price = self._btc_spot_price()
            generated_at = int(time.time())
            self._record_spot(btc_price, generated_at)
            btc_indicators = self._btc_indicator_snapshot()
            current_contract = forecast.get("contract") or {}
            target = self._float(current_contract.get("strike")) or self._float(forecast.get("targetPrice")) or float(btc_price.get("usd") or 0)
            contract = self._contract_for_horizon(horizon, target)
            if current_contract.get("eventTicker") and contract.get("eventTicker") != current_contract.get("eventTicker"):
                contract = current_contract
            resampled = dict(forecast)
            resampled.update({
                "contract": contract,
                "yesProbability": base_model_yes,
                "noProbability": 1.0 - base_model_yes,
                "predictedYes": base_model_yes,
                "currentYes": base_model_yes,
            })
            resampled = self._price_contract_forecast(resampled, btc_price, btc_indicators)
            resampled["betSignal"] = self._bet_signal(resampled)
            return resampled
        except Exception as exc:  # noqa: BLE001
            print(f"first prediction stabilization sample failed: {exc}")
            return None

    def _stable_prediction_update(
        self,
        existing: dict[str, Any],
        first_forecast: dict[str, Any],
        current_forecast: dict[str, Any],
        raw_snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        now = int(time.time())
        first_snapshot = self._forecast_snapshot(first_forecast)
        stable_snapshot = existing.get("stableLatestForecast") if isinstance(existing.get("stableLatestForecast"), dict) else None
        if not stable_snapshot:
            stable_snapshot = first_snapshot
        stored_state = existing.get("stableUpdate") if isinstance(existing.get("stableUpdate"), dict) else {}
        previous_candidate = stored_state.get("candidate") if isinstance(stored_state.get("candidate"), dict) else None

        stable_yes = self._float(stable_snapshot.get("yesProbability"))
        if stable_yes is None:
            stable_yes = self._float(first_snapshot.get("yesProbability")) or 0.5
        raw_yes = self._float(raw_snapshot.get("yesProbability"))
        if raw_yes is None:
            raw_yes = stable_yes
        stable_side = str(stable_snapshot.get("predictedSide") or ("YES" if stable_yes >= 0.5 else "NO"))
        raw_side = str(raw_snapshot.get("predictedSide") or ("YES" if raw_yes >= 0.5 else "NO"))
        margin = abs(raw_yes - 0.5)
        delta = abs(raw_yes - stable_yes)
        horizon = int(current_forecast.get("horizonMinutes") or first_forecast.get("horizonMinutes") or 0)
        distance_pct = abs(self._first_call_price_distance_pct(current_forecast))
        raw_label = f"raw live {raw_side} {self._fmt_pct(raw_yes)}"
        stable_label = f"stable updated call remains {stable_side} {self._fmt_pct(stable_yes)}"

        if raw_side == stable_side:
            stable_snapshot = raw_snapshot
            return {
                "status": "stable",
                "stableForecast": stable_snapshot,
                "rawForecast": raw_snapshot,
                "candidate": None,
                "candidateCount": 0,
                "candidateFirstSeenAt": None,
                "confirmed": False,
                "summary": f"{stable_label}; {raw_label} agrees.",
                "updatedAt": now,
            }

        blockers: list[str] = []
        if margin < STABLE_UPDATE_MIN_MARGIN:
            blockers.append(f"raw side is only {margin * 100:.1f}% from 50/50")
        if delta < STABLE_UPDATE_MIN_DELTA:
            blockers.append(f"move from stable call is only {delta * 100:.1f}%")
        if horizon <= 15 and distance_pct < STABLE_UPDATE_NEAR_STRIKE_PCT and margin < 0.16:
            blockers.append("BTC is too close to the target for a reliable live flip")
        if blockers:
            return {
                "status": "noise_ignored",
                "stableForecast": stable_snapshot,
                "rawForecast": raw_snapshot,
                "candidate": None,
                "candidateCount": 0,
                "candidateFirstSeenAt": None,
                "confirmed": False,
                "summary": f"{stable_label}. Ignoring {raw_label}: {'; '.join(blockers)}.",
                "updatedAt": now,
            }

        if previous_candidate and previous_candidate.get("predictedSide") == raw_side:
            candidate_count = int(stored_state.get("candidateCount") or 0) + 1
            first_seen_at = int(stored_state.get("candidateFirstSeenAt") or now)
        else:
            candidate_count = 1
            first_seen_at = now
        held_seconds = max(0, now - first_seen_at)
        confirmed = candidate_count >= STABLE_UPDATE_CONFIRMATIONS and held_seconds >= STABLE_UPDATE_MIN_SECONDS
        if confirmed:
            return {
                "status": "confirmed_change",
                "stableForecast": raw_snapshot,
                "rawForecast": raw_snapshot,
                "candidate": None,
                "candidateCount": 0,
                "candidateFirstSeenAt": None,
                "confirmed": True,
                "summary": (
                    f"Confirmed stable update to {raw_side} {self._fmt_pct(raw_yes)} after "
                    f"{candidate_count} refreshes over {held_seconds}s."
                ),
                "updatedAt": now,
            }
        return {
            "status": "watching",
            "stableForecast": stable_snapshot,
            "rawForecast": raw_snapshot,
            "candidate": raw_snapshot,
            "candidateCount": candidate_count,
            "candidateFirstSeenAt": first_seen_at,
            "confirmed": False,
            "summary": (
                f"{stable_label}. Watching {raw_label}; needs "
                f"{STABLE_UPDATE_CONFIRMATIONS} matching refreshes and {STABLE_UPDATE_MIN_SECONDS}s before it becomes the updated call "
                f"({candidate_count}/{STABLE_UPDATE_CONFIRMATIONS}, {held_seconds}s)."
            ),
            "updatedAt": now,
        }

    def _forecast_from_snapshot(self, forecast: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
        next_forecast = dict(forecast)
        yes = self._float(snapshot.get("yesProbability"))
        if yes is None:
            yes = self._float(forecast.get("yesProbability")) or 0.5
        yes = self._clamp(yes, 0.01, 0.99)
        outcome = dict(next_forecast.get("eventOutcome") or {})
        outcome.update(self._event_outcome_from_yes(yes))
        next_forecast.update({
            "eventOutcome": outcome,
            "yesProbability": yes,
            "noProbability": 1.0 - yes,
            "predictedYes": yes,
            "currentYes": yes,
            "direction": "up" if yes >= 0.56 else "down" if yes <= 0.44 else "flat",
        })
        return next_forecast

    @staticmethod
    def _stored_stability_state(stability: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": stability.get("status"),
            "candidate": stability.get("candidate"),
            "candidateCount": stability.get("candidateCount", 0),
            "candidateFirstSeenAt": stability.get("candidateFirstSeenAt"),
            "updatedAt": stability.get("updatedAt"),
        }

    @staticmethod
    def _public_stability_state(stability: dict[str, Any]) -> dict[str, Any]:
        return {
            "status": stability.get("status"),
            "confirmed": bool(stability.get("confirmed")),
            "candidateCount": stability.get("candidateCount", 0),
            "candidateFirstSeenAt": stability.get("candidateFirstSeenAt"),
            "updatedAt": stability.get("updatedAt"),
            "summary": stability.get("summary"),
            "rawForecast": stability.get("rawForecast"),
            "stableForecast": stability.get("stableForecast"),
            "requiredConfirmations": STABLE_UPDATE_CONFIRMATIONS,
            "requiredSeconds": STABLE_UPDATE_MIN_SECONDS,
        }

    def _forecast_snapshot(self, forecast: dict[str, Any]) -> dict[str, Any]:
        outcome = forecast.get("eventOutcome") or {}
        bet = forecast.get("betSignal") or {}
        contract = forecast.get("selectedContract") or forecast.get("contract") or {}
        return {
            "horizonMinutes": forecast.get("horizonMinutes"),
            "ticker": contract.get("ticker"),
            "eventTicker": contract.get("eventTicker"),
            "strikeLabel": contract.get("strikeLabel"),
            "yesProbability": outcome.get("yesProbability", forecast.get("yesProbability")),
            "noProbability": outcome.get("noProbability", forecast.get("noProbability")),
            "predictedSide": outcome.get("predictedSide"),
            "betAction": bet.get("action"),
            "betSide": bet.get("side"),
            "betDecisionLabel": bet.get("decisionLabel"),
            "generatedAt": int(time.time()),
        }

    def _event_lock_key(self, forecast: dict[str, Any]) -> str:
        horizon = int(forecast.get("horizonMinutes") or 0)
        contract = forecast.get("contract") or {}
        event_ticker = contract.get("eventTicker") or contract.get("ticker") or ""
        if not horizon or not event_ticker:
            return ""
        return f"v{EVENT_LOCK_VERSION}:{horizon}:{event_ticker}"

    def _lock_matches_forecast(self, locked: dict[str, Any], current: dict[str, Any]) -> bool:
        if int(locked.get("horizonMinutes") or 0) != int(current.get("horizonMinutes") or 0):
            return False
        locked_contract = locked.get("contract") or {}
        current_contract = current.get("contract") or {}
        if locked_contract.get("seriesTicker") != current_contract.get("seriesTicker"):
            return False
        if locked_contract.get("eventTicker") != current_contract.get("eventTicker"):
            return False
        return bool(locked_contract.get("ticker") and current_contract.get("ticker"))

    def _prediction_change(self, previous: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
        previous_outcome = previous.get("eventOutcome") or {}
        current_outcome = current.get("eventOutcome") or {}
        previous_bet = previous.get("betSignal") or {}
        current_bet = current.get("betSignal") or {}
        previous_contract = previous.get("selectedContract") or previous.get("contract") or {}
        current_contract = current.get("selectedContract") or current.get("contract") or {}
        previous_yes = self._float(previous_outcome.get("yesProbability", previous.get("yesProbability")))
        current_yes = self._float(current_outcome.get("yesProbability", current.get("yesProbability")))
        previous_side = previous_outcome.get("predictedSide") or ("YES" if (previous_yes or 0.5) >= 0.5 else "NO")
        current_side = current_outcome.get("predictedSide") or ("YES" if (current_yes or 0.5) >= 0.5 else "NO")
        delta = (current_yes or 0.5) - (previous_yes or 0.5)
        previous_action = str(previous_bet.get("action") or "")
        current_action = str(current_bet.get("action") or "")
        previous_trade = f"{previous_action} {previous_bet.get('side') or ''}".strip()
        current_trade = f"{current_action} {current_bet.get('side') or ''}".strip()
        previous_strike = str(previous_contract.get("strikeLabel") or "")
        current_strike = str(current_contract.get("strikeLabel") or "")
        changed = (
            abs(delta) >= 0.015
            or previous_side != current_side
            or previous_trade != current_trade
            or (previous_strike and current_strike and previous_strike != current_strike)
        )
        if not changed:
            summary = f"No material change since first call. YES moved {self._fmt_signed_pct(delta)}."
        else:
            summary = (
                f"Changed since first call from {previous_side} {self._fmt_pct(previous_yes)} to "
                f"{current_side} {self._fmt_pct(current_yes)}; YES moved {self._fmt_signed_pct(delta)}."
            )
            if previous_trade != current_trade:
                summary += f" Trade decision changed from {previous_trade or 'NONE'} to {current_trade or 'NONE'}."
            if previous_strike and current_strike and previous_strike != current_strike:
                summary += f" Selected strike changed from {previous_strike} to {current_strike}."
        return {
            "changed": changed,
            "summary": summary,
            "previousSide": previous_side,
            "currentSide": current_side,
            "previousStrikeLabel": previous_strike,
            "currentStrikeLabel": current_strike,
            "previousYesProbability": previous_yes,
            "currentYesProbability": current_yes,
            "deltaYesProbability": delta,
            "previousTradeDecision": previous_trade,
            "currentTradeDecision": current_trade,
            "changedAt": int(time.time()) if changed else None,
        }

    def _load_summary(self) -> tuple[dict[str, Any], str]:
        cache_key = "market_summary"
        now = time.time()
        cached = self._cache.get(cache_key)
        summary_ttl = max(30, int(self.settings.cache_ttl_seconds or 0) * 3)
        if cached and now - float(cached.get("created") or 0.0) < summary_ttl:
            return cached.get("summary", simulated_summary()), cached.get("warning", "")
        snapshot = self._load_snapshot()
        if snapshot:
            generated_at = int(snapshot.get("generatedAt") or 0)
            snapshot_summary = snapshot.get("summary")
            if (
                isinstance(snapshot_summary, dict)
                and generated_at
                and now - generated_at <= max(90, summary_ttl)
            ):
                warning = "Using recent cached Kalshi market summary; live event quotes still refresh."
                self._cache[cache_key] = {"created": now, "summary": snapshot_summary, "warning": warning}
                return snapshot_summary, warning
        try:
            markets = self.client.list_btc_markets(self.settings.ticker_filters, self.settings.markets_limit)
            if not markets:
                raise HttpError("No BTC markets matched configured filters")
            histories: dict[str, Any] = {}
            cutoff_ts = int(time.time()) - self.settings.lookback_days * 86400
            for market in markets[: max(0, self.settings.top_markets_for_history)]:
                try:
                    raw_history = self.client.market_history(market.ticker, self.settings.history_limit)
                    points = parse_history(raw_history, cutoff_ts)
                    if points:
                        histories[market.ticker] = points
                except HttpError:
                    try:
                        raw_candles = self.client.load_market_candles(
                            market_ticker=market.ticker,
                            series_ticker=market.series_ticker,
                            lookback_days=self.settings.lookback_days,
                            period_interval=self.settings.candle_period,
                        )
                        candles = normalize_candles(raw_candles)
                        if candles:
                            histories[market.ticker] = [
                                type("HistoryLike", (), {"ts": c.ts, "yes": c.yes_close, "volume": c.volume})()
                                for c in candles
                            ]
                    except HttpError:
                        continue
            summary = summarize_markets(markets, histories, self.settings.lookback_days)
            warning = "" if histories else "Kalshi BTC markets were found, but per-prediction history scan is disabled; stored historical features drive training."
            self._cache[cache_key] = {"created": now, "summary": summary, "warning": warning}
            return summary, warning
        except Exception as exc:  # noqa: BLE001
            cached = self._load_snapshot()
            if cached:
                return cached.get("summary", simulated_summary()), f"Kalshi API failed ({exc}); using last cached snapshot."
            return simulated_summary(), f"Kalshi API failed ({exc}); using simulated fallback data."

    def _ai_or_local_prediction(self, summary: dict[str, Any], btc_price: dict[str, Any]) -> tuple[dict[str, Any], str, str]:
        if self.anthropic.enabled():
            try:
                return self.anthropic.predict(summary, btc_price), "claude-bayesian-inference", ""
            except Exception as exc:  # noqa: BLE001
                return self._local_prediction(summary, btc_price), "local-json-fallback", f"Claude returned invalid/unavailable output ({exc}); local fallback used."
        return self._local_prediction(summary, btc_price), "local-bayesian-fallback", "ANTHROPIC_API_KEY is not configured; local fallback used."

    def _local_prediction(self, summary: dict[str, Any], btc_price: dict[str, Any]) -> dict[str, Any]:
        avg_yes = float(summary.get("avgYes", 50))
        vol = float(summary.get("impliedVolatilityIndex", 2.5))
        bias = summary.get("thirtyDayYesBias", "neutral")
        bias_adj = 3 if bias == "bullish" else -3 if bias == "bearish" else 0
        short_yes = int(max(1, min(99, round(avg_yes + bias_adj + min(4, vol / 2)))))
        long_yes = int(max(1, min(99, round(avg_yes + bias_adj + min(6, vol)))))
        price = float(btc_price.get("usd") or 0)
        short_target = int(round(price * (1 + (short_yes - 50) / 10_000)))
        long_target = int(round(price * (1 + (long_yes - 50) / 7_500)))
        return {
            "short_term": {
                "yes_pct": short_yes,
                "no_pct": 100 - short_yes,
                "target_price": short_target,
                "reasoning": f"Kalshi avg YES {avg_yes:.1f}% with {bias} 30d bias and vol index {vol:.2f}.",
            },
            "long_term": {
                "yes_pct": long_yes,
                "no_pct": 100 - long_yes,
                "target_price": long_target,
                "reasoning": f"One-hour view gives more weight to 30d bias and implied volatility.",
            },
            "confidence": "med" if summary.get("historyContractsScanned", 0) else "low",
        }

    def _forecasts_from_prediction(self, prediction: dict[str, Any], btc_price: dict[str, Any]) -> list[dict[str, Any]]:
        current_price = float(btc_price.get("usd") or 0)
        items = [("short_term", 15), ("long_term", 60)]
        forecasts = []
        for key, horizon in items:
            item = prediction[key]
            yes = int(item["yes_pct"]) / 100.0
            no = int(item["no_pct"]) / 100.0
            target = float(item.get("target_price") or current_price)
            forecasts.append({
                "horizonMinutes": horizon,
                "currentYes": yes,
                "predictedYes": yes,
                "rawYesProbability": yes,
                "rawNoProbability": no,
                "yesProbability": yes,
                "noProbability": no,
                "direction": "up" if yes >= 0.6 else "down" if yes <= 0.4 else "flat",
                "expectedMove": 0 if not current_price else (target - current_price) / current_price,
                "targetPrice": int(round(target)),
                "reasoning": item.get("reasoning", ""),
                "metrics": {"samples": 0, "hitRate": 0.5, "mae": 0.0, "rmse": 0.0},
            })
        return forecasts

    def _apply_learning(self, forecasts: list[dict[str, Any]], market: dict[str, Any]) -> list[dict[str, Any]]:
        return [self.learning.apply(forecast, market) for forecast in forecasts]

    def _apply_past_outcomes(self, forecasts: list[dict[str, Any]], past_data: dict[str, Any]) -> list[dict[str, Any]]:
        adjusted = []
        for forecast in forecasts:
            if forecast.get("pastDataApplied"):
                adjusted.append(forecast)
                continue
            horizon = int(forecast.get("horizonMinutes") or 0)
            series = "KXBTC15M" if horizon <= 15 else "KXBTCD"
            series_stats = (past_data.get("series") or {}).get(series) or (past_data.get("series") or {}).get("ALL") or {}
            samples = int(series_stats.get("samples") or 0)
            yes_rate = self._float(series_stats.get("yesRate"))
            model_yes = self._clamp(float(forecast.get("yesProbability") or 0.5), 0.01, 0.99)
            weight = 0.0
            blended_yes = model_yes
            if yes_rate is not None and samples >= 8:
                prior_strength = 24.0
                empirical_yes = ((yes_rate * samples) + (0.5 * prior_strength)) / (samples + prior_strength)
                weight = min(0.42, max(0.10, samples / (samples + 90.0)))
                blended_yes = self._clamp((1.0 - weight) * model_yes + weight * empirical_yes, 0.01, 0.99)
            next_forecast = dict(forecast)
            event_outcome = dict(next_forecast.get("eventOutcome") or {})
            event_outcome.update(self._event_outcome_from_yes(blended_yes))
            event_outcome.update({
                "pastSamples": samples,
                "pastYesRate": yes_rate,
                "historicalPriorYes": ((yes_rate * samples) + 12.0) / (samples + 24.0) if yes_rate is not None and samples else None,
                "pastBlendWeight": weight,
            })
            next_forecast.update({
                "yesProbability": blended_yes,
                "noProbability": 1.0 - blended_yes,
                "predictedYes": blended_yes,
                "currentYes": blended_yes,
                "direction": "up" if blended_yes >= 0.56 else "down" if blended_yes <= 0.44 else "flat",
                "eventOutcome": event_outcome,
                "pastData": {
                    "seriesTicker": series,
                    "samples": samples,
                    "yesRate": yes_rate,
                    "blendWeight": weight,
                    "prior": event_outcome.get("historicalPriorYes"),
                    "source": past_data.get("source", "kalshi-resolved-markets"),
                },
                "pastDataApplied": True,
            })
            adjusted.append(next_forecast)
        return adjusted

    def _price_action_profile(self, current_price: float) -> dict[str, Any]:
        try:
            return self.store.price_action_profile(current_price=current_price, now_ts=int(time.time()))
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "samples": 0,
                "source": "local-btc-ticks",
                "reason": str(exc),
                "updatedAt": int(time.time()),
            }

    @staticmethod
    def _attach_price_action(forecasts: list[dict[str, Any]], price_action: dict[str, Any]) -> list[dict[str, Any]]:
        return [{**forecast, "priceAction": price_action} for forecast in forecasts]

    def _btc_indicator_snapshot(self) -> dict[str, Any]:
        cached = self._cache.get("btc_indicators")
        if cached and time.time() - cached["created"] < 20:
            return cached["payload"]
        try:
            payload = fetch_binance_indicator_snapshot(limit=120)
            payload["updatedAt"] = int(time.time())
        except Exception as exc:  # noqa: BLE001
            binance_error = str(exc)
            try:
                payload = fetch_coinbase_indicator_snapshot(limit=120)
                payload.update({
                    "updatedAt": int(time.time()),
                    "fallback": True,
                    "fallbackReason": f"Binance 1m candles unavailable: {binance_error}",
                })
            except Exception as fallback_exc:  # noqa: BLE001
                payload = None
                fallback_error = str(fallback_exc)
            if payload is not None:
                self._cache["btc_indicators"] = {"created": time.time(), "payload": payload}
                return payload
            if cached:
                payload = {
                    **cached["payload"],
                    "stale": True,
                    "reason": f"Binance 1m candles unavailable: {binance_error}; Coinbase fallback unavailable: {fallback_error}",
                    "updatedAt": int(time.time()),
                }
            else:
                payload = {
                    "available": False,
                    "source": "binance-btcusdt-1m",
                    "samples": 0,
                    "reason": f"Binance 1m candles unavailable: {binance_error}; Coinbase fallback unavailable: {fallback_error}",
                    "updatedAt": int(time.time()),
                }
        self._cache["btc_indicators"] = {"created": time.time(), "payload": payload}
        return payload

    def _professional_performance_rows(self) -> list[dict[str, Any]]:
        cached = self._cache.get("professional_performance_rows")
        if cached and time.time() - cached["created"] < 30:
            return cached["payload"]
        try:
            source_rows = self.store.learning_rows(limit=5000)
            rows = (self.learning.performance(None, rows=source_rows, page=1, page_size=300).get("recent") or []) if source_rows else (self.learning.performance(None).get("recent") or [])
        except Exception as exc:  # noqa: BLE001
            print(f"professional performance cache failed: {exc}")
            rows = []
        self._cache["professional_performance_rows"] = {"created": time.time(), "payload": rows}
        return rows

    def _trade_performance_rows(self) -> list[dict[str, Any]]:
        cached = self._cache.get("trade_performance_rows")
        if cached and time.time() - cached["created"] < 60:
            return cached["payload"]
        try:
            rows = self.store.learning_rows(limit=20000)
        except Exception as exc:  # noqa: BLE001
            print(f"trade performance rows failed: {exc}")
            rows = []
        self._cache["trade_performance_rows"] = {"created": time.time(), "payload": rows}
        return rows

    def _time_to_close_bucket(self, minutes: float | None) -> str:
        value = float(minutes or 0)
        if value <= 2:
            return "0-2m"
        if value <= 5:
            return "2-5m"
        if value <= 10:
            return "5-10m"
        if value <= 15:
            return "10-15m"
        if value <= 30:
            return "15-30m"
        if value <= 45:
            return "30-45m"
        if value <= 60:
            return "45-60m"
        return "60m+"

    def _row_minutes_to_close(self, row: dict[str, Any]) -> float | None:
        close_ts = self._parse_ts(row.get("closeTime"))
        generated_at = self._float(row.get("generatedAt"))
        if close_ts is None or generated_at is None:
            return None
        return max(0.0, (close_ts - generated_at) / 60.0)

    def _event_accuracy_stats(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        resolved = [row for row in rows if row.get("actual") in (0, 1)]
        if not resolved:
            return {"samples": 0, "correct": 0, "hitRate": None, "brierScore": None}
        correct = 0
        errors = []
        for row in resolved:
            actual = int(row.get("actual"))
            yes = self._clamp(self._float(row.get("yesProbability")) or 0.5, 0.01, 0.99)
            if (yes >= 0.5 and actual == 1) or (yes < 0.5 and actual == 0):
                correct += 1
            errors.append((yes - actual) ** 2)
        return {
            "samples": len(resolved),
            "correct": correct,
            "hitRate": correct / len(resolved),
            "brierScore": round(sum(errors) / len(errors), 4) if errors else None,
        }

    def _trade_accuracy_stats(self, rows: list[dict[str, Any]], side: str | None = None) -> dict[str, Any]:
        trades = [
            row for row in rows
            if row.get("actual") in (0, 1)
            and str(row.get("betAction") or "").upper() == "BET"
            and (side is None or str(row.get("betSide") or "").upper() == side)
        ]
        if not trades:
            return {"samples": 0, "correct": 0, "hitRate": None}
        correct = 0
        for row in trades:
            actual = int(row.get("actual"))
            bet_side = str(row.get("betSide") or "").upper()
            if (bet_side == "YES" and actual == 1) or (bet_side == "NO" and actual == 0):
                correct += 1
        return {"samples": len(trades), "correct": correct, "hitRate": correct / len(trades)}

    def _trade_quality_stats(self, horizon: int, side: str, minutes_to_close: float, volatility_regime: str = "unknown") -> dict[str, Any]:
        rows = self._trade_performance_rows()
        horizon_rows = [row for row in rows if int(row.get("horizonMinutes") or 0) == int(horizon or 0)]
        volatility_rows = [
            row for row in horizon_rows
            if str(row.get("volatilityRegime") or "unknown").lower() == volatility_regime
        ]
        bucket = self._time_to_close_bucket(minutes_to_close)
        bucket_rows = [
            row for row in horizon_rows
            if self._time_to_close_bucket(
                self._row_minutes_to_close(row) if self._row_minutes_to_close(row) is not None else float(horizon or 0)
            ) == bucket
        ]
        return {
            "horizon": self._event_accuracy_stats(horizon_rows),
            "bucket": self._event_accuracy_stats(bucket_rows),
            "volatility": self._event_accuracy_stats(volatility_rows),
            "trade": self._trade_accuracy_stats(horizon_rows),
            "sideTrade": self._trade_accuracy_stats(horizon_rows, side),
            "timeToCloseBucket": bucket,
        }

    def _trade_ev_stats(
        self,
        horizon: int,
        side: str,
        ask: float | None,
        minutes_to_close: float,
        volatility_regime: str,
        fee: float,
    ) -> dict[str, Any]:
        ask_value = self._float(ask)
        ask_bucket = self._ask_price_bucket(ask_value)
        time_bucket = self._time_to_close_bucket(minutes_to_close)
        side = str(side or "").upper()
        rows = []
        for row in self._trade_performance_rows():
            row_side = str(row.get("betSide") or "").upper()
            row_ask = self._float(row.get("betAsk"))
            actual = row.get("actual")
            if (
                int(row.get("horizonMinutes") or 0) != int(horizon or 0)
                or row_side != side
                or row_ask is None
                or row_ask <= 0
                or row_ask >= 1
                or actual not in (0, 1)
            ):
                continue
            row_minutes = self._row_minutes_to_close(row)
            row_time_bucket = self._time_to_close_bucket(row_minutes if row_minutes is not None else float(horizon or 0))
            row_volatility = str(row.get("volatilityRegime") or "unknown").lower()
            if row_volatility not in {"quiet", "normal", "high"}:
                row_volatility = "unknown"
            won = (side == "YES" and actual == 1) or (side == "NO" and actual == 0)
            cost = row_ask + fee
            rows.append({
                "ask": row_ask,
                "askBucket": self._ask_price_bucket(row_ask),
                "timeBucket": row_time_bucket,
                "volatilityRegime": row_volatility,
                "won": won,
                "cost": cost,
                "pnl": (1.0 if won else 0.0) - cost,
            })

        exact_rows = [
            row for row in rows
            if row["askBucket"] == ask_bucket
            and row["timeBucket"] == time_bucket
            and row["volatilityRegime"] == volatility_regime
        ]
        price_rows = [row for row in rows if row["askBucket"] == ask_bucket]
        side_rows = rows
        scopes = [
            ("exact_price_time_vol", exact_rows, 12),
            ("price_bucket", price_rows, 20),
            ("side_history", side_rows, 30),
        ]
        selected_name = "collecting"
        selected_rows: list[dict[str, Any]] = []
        selected_min_samples = 20
        for name, scoped_rows, min_samples in scopes:
            if len(scoped_rows) >= min_samples:
                selected_name = name
                selected_rows = scoped_rows
                selected_min_samples = min_samples
                break
        if not selected_rows:
            selected_name, selected_rows, selected_min_samples = max(scopes, key=lambda item: len(item[1]))

        selected = self._trade_ev_bucket(selected_rows)
        avg_pnl = self._float(selected.get("avgPnl"))
        return {
            "side": side,
            "ask": ask_value,
            "askBucket": ask_bucket,
            "timeToCloseBucket": time_bucket,
            "volatilityRegime": volatility_regime,
            "selectedScope": selected_name,
            "minSamples": selected_min_samples,
            "sufficient": int(selected.get("samples") or 0) >= selected_min_samples,
            "profitable": avg_pnl is not None and avg_pnl > 0,
            "clearsFeeBuffer": avg_pnl is not None and avg_pnl >= fee,
            **selected,
            "exact": self._trade_ev_bucket(exact_rows),
            "priceBucket": self._trade_ev_bucket(price_rows),
            "sideHistory": self._trade_ev_bucket(side_rows),
        }

    def _trade_ev_bucket(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        count = len(rows)
        if not count:
            return {
                "samples": 0,
                "wins": 0,
                "losses": 0,
                "hitRate": None,
                "totalPnl": 0,
                "avgPnl": None,
                "totalCost": 0,
                "roiOnCost": None,
                "avgAsk": None,
            }
        wins = sum(1 for row in rows if row.get("won"))
        total_pnl = sum(float(row.get("pnl") or 0.0) for row in rows)
        total_cost = sum(float(row.get("cost") or 0.0) for row in rows)
        avg_ask = sum(float(row.get("ask") or 0.0) for row in rows) / count
        return {
            "samples": count,
            "wins": wins,
            "losses": count - wins,
            "hitRate": wins / count,
            "totalPnl": round(total_pnl, 4),
            "avgPnl": round(total_pnl / count, 4),
            "totalCost": round(total_cost, 4),
            "roiOnCost": round(total_pnl / total_cost, 4) if total_cost > 0 else None,
            "avgAsk": round(avg_ask, 4),
        }

    @staticmethod
    def _ask_price_bucket(ask: float | None) -> str:
        if ask is None:
            return "unknown"
        cents = max(0.0, min(100.0, float(ask) * 100.0))
        if cents < 5:
            return "1-5c"
        if cents < 10:
            return "5-10c"
        if cents < 20:
            return "10-20c"
        if cents < 35:
            return "20-35c"
        if cents < 50:
            return "35-50c"
        if cents < 65:
            return "50-65c"
        if cents < 80:
            return "65-80c"
        if cents < 95:
            return "80-95c"
        return "95-99c"

    def _trade_quality_policy(
        self,
        forecast: dict[str, Any],
        best: dict[str, Any],
        predicted_side: str,
        fee: float,
    ) -> dict[str, Any]:
        horizon = int(forecast.get("horizonMinutes") or 0)
        contract = forecast.get("selectedContract") or forecast.get("contract") or {}
        pricing = forecast.get("contractPricing") if isinstance(forecast.get("contractPricing"), dict) else {}
        minutes = self._float(pricing.get("minutesToClose"))
        if minutes is None:
            minutes = self._minutes_to_close(contract, horizon or 15)
        side = str(best.get("side") or "").upper()
        volatility_regime = str(
            forecast.get("volatilityRegime")
            or pricing.get("volatilityRegime")
            or ((forecast.get("eventOutcome") or {}).get("volatilityRegime") if isinstance(forecast.get("eventOutcome"), dict) else "")
            or "unknown"
        ).lower()
        if volatility_regime not in {"quiet", "normal", "high"}:
            volatility_regime = "unknown"
        base_edge = 0.10 if horizon <= 15 else 0.08
        base_confidence = 0.12 if horizon <= 15 else 0.09
        min_edge = base_edge
        min_confidence = base_confidence
        blockers: list[str] = []
        notes: list[str] = []
        stats = self._trade_quality_stats(horizon, side, minutes, volatility_regime)
        event_stats = stats.get("horizon") or {}
        bucket_stats = stats.get("bucket") or {}
        volatility_stats = stats.get("volatility") or {}
        trade_stats = stats.get("trade") or {}
        side_trade_stats = stats.get("sideTrade") or {}
        ask = self._float(best.get("ask"))
        ev_stats = self._trade_ev_stats(horizon, side, ask, minutes, volatility_regime, fee)
        required_trade_hit_rate = self._required_trade_hit_rate(ask, fee)
        trust_gate = {
            "status": "collecting",
            "source": "resolved-history",
            "minTradeSamples": 20,
            "minTradeHitRate": required_trade_hit_rate,
            "breakEvenHitRate": self._break_even_hit_rate(ask, fee),
            "minEdgeMargin": 0.08,
            "minEventSamples": 40,
            "minEventHitRate": 0.56,
        }

        if volatility_regime == "high":
            min_edge += 0.06 if horizon <= 15 else 0.035
            min_confidence += 0.04 if horizon <= 15 else 0.02
            notes.append("high BTC volatility regime")
            vol_hit = self._float(volatility_stats.get("hitRate"))
            if horizon <= 15 and int(volatility_stats.get("samples") or 0) >= 12 and vol_hit is not None and vol_hit < 0.50:
                blockers.append("15m high-volatility hit rate is below 50%")
        elif volatility_regime == "normal":
            min_edge += 0.02 if horizon <= 15 else 0.01
            min_confidence += 0.01
            notes.append("normal BTC volatility regime")

        if minutes <= 2:
            min_edge += 0.04
            min_confidence += 0.02
            notes.append("event is inside the final 2 minutes")
        elif minutes <= 5:
            min_edge += 0.02
            min_confidence += 0.01
            notes.append("event is close to expiration")

        event_hit = self._float(event_stats.get("hitRate"))
        event_brier = self._float(event_stats.get("brierScore"))
        event_samples = int(event_stats.get("samples") or 0)
        if event_samples >= 30:
            if event_hit is not None and event_hit < 0.55:
                min_edge += 0.03
                min_confidence += 0.02
                blockers.append("first-call hit rate is below the real-money trust threshold")
            if event_brier is not None and event_brier > 0.22:
                min_edge += 0.025
                notes.append("recent Brier score is high for this horizon")
            elif event_brier is not None and event_brier > 0.20:
                min_edge += 0.015
                notes.append("recent Brier score needs extra edge")

        bucket_hit = self._float(bucket_stats.get("hitRate"))
        if int(bucket_stats.get("samples") or 0) >= 20 and bucket_hit is not None and bucket_hit < 0.53:
            min_edge += 0.02
            min_confidence += 0.01
            notes.append("this time-to-close bucket has been unreliable")

        trade_hit = self._float(trade_stats.get("hitRate"))
        trade_samples = int(trade_stats.get("samples") or 0)
        if trade_samples >= 20:
            trust_gate.update({
                "status": "allowed" if trade_hit is not None and trade_hit >= required_trade_hit_rate else "blocked",
                "source": "resolved-buy-calls",
                "samples": trade_samples,
                "hitRate": trade_hit,
            })
            if trade_hit is not None and trade_hit < required_trade_hit_rate:
                blockers.append(
                    f"resolved BUY hit rate is below the ask-adjusted trust threshold "
                    f"({trade_hit * 100:.1f}% < {required_trade_hit_rate * 100:.1f}%)"
                )
        elif event_samples >= 40:
            trust_gate.update({
                "status": "allowed" if event_hit is not None and event_hit >= 0.56 else "blocked",
                "source": "first-call-event-history",
                "samples": event_samples,
                "hitRate": event_hit,
            })
            if event_hit is not None and event_hit < 0.56:
                blockers.append("first-call event hit rate is below the 56% fallback trust threshold")
        else:
            trust_gate.update({
                "status": "blocked",
                "samples": max(trade_samples, event_samples),
                "hitRate": trade_hit if trade_hit is not None else event_hit,
            })
            blockers.append("not enough resolved history to trust real-money BUY calls")

        if trade_samples >= 15:
            break_even_hit = self._break_even_hit_rate(ask, fee)
            if trade_hit is not None and break_even_hit is not None and trade_hit < break_even_hit:
                min_edge += 0.05
                blockers.append(
                    f"recent BUY calls are below break-even for this ask "
                    f"({trade_hit * 100:.1f}% < {break_even_hit * 100:.1f}%)"
                )
            elif trade_hit is not None and trade_hit < required_trade_hit_rate:
                min_edge += 0.03
                notes.append("recent BUY calls need a larger edge")

        side_trade_hit = self._float(side_trade_stats.get("hitRate"))
        if int(side_trade_stats.get("samples") or 0) >= 8 and side_trade_hit is not None and side_trade_hit < required_trade_hit_rate:
            min_edge += 0.025
            blockers.append(
                f"recent BUY {side} calls are below the side-specific ask-adjusted threshold "
                f"({side_trade_hit * 100:.1f}% < {required_trade_hit_rate * 100:.1f}%)"
            )

        ev_samples = int(ev_stats.get("samples") or 0)
        ev_min_samples = int(ev_stats.get("minSamples") or 0)
        ev_avg_pnl = self._float(ev_stats.get("avgPnl"))
        if ask is not None:
            if not ev_stats.get("sufficient"):
                min_edge += 0.035
                blockers.append(
                    f"not enough same-price P&L history for BUY {side} in the {ev_stats.get('askBucket')} ask bucket "
                    f"({ev_samples}/{ev_min_samples} samples)"
                )
            elif ev_avg_pnl is None or ev_avg_pnl <= 0:
                min_edge += 0.06
                blockers.append(
                    f"similar BUY {side} trades in the {ev_stats.get('selectedScope')} bucket have negative net P&L after fees"
                )
            elif ev_avg_pnl < fee:
                min_edge += 0.035
                blockers.append(
                    f"similar BUY {side} trades only average ${ev_avg_pnl:+.2f} per contract, below the fee buffer"
                )
            else:
                notes.append(
                    f"similar BUY {side} trades average ${ev_avg_pnl:+.2f} per contract after fees"
                )

        backfill_prior = (
            forecast.get("historicalBackfillPrior")
            or pricing.get("historicalBackfillPrior")
            or ((forecast.get("eventOutcome") or {}).get("historicalBackfillPrior") if isinstance(forecast.get("eventOutcome"), dict) else None)
            or {}
        )
        historical_feature_model = (
            forecast.get("historicalFeatureModel")
            if isinstance(forecast.get("historicalFeatureModel"), dict)
            else pricing.get("historicalFeatureModel")
            if isinstance(pricing.get("historicalFeatureModel"), dict)
            else (
                (forecast.get("eventOutcome") or {}).get("historicalFeatureModel")
                if isinstance(forecast.get("eventOutcome"), dict)
                and isinstance((forecast.get("eventOutcome") or {}).get("historicalFeatureModel"), dict)
                else {}
            )
        )
        historical_feature_ev = self._historical_feature_ev_gate(historical_feature_model, side, ask, fee)
        if historical_feature_ev.get("available"):
            hist_edge = self._float(historical_feature_ev.get("edge"))
            validation = historical_feature_ev.get("validation") if isinstance(historical_feature_ev.get("validation"), dict) else {}
            validation_samples = int(validation.get("samples") or 0)
            validation_hit = self._float(validation.get("hitRate"))
            validation_brier = self._float(validation.get("brierScore"))
            if validation_samples >= 30 and validation_hit is not None and validation_hit < 0.53:
                min_edge += 0.035
                blockers.append("historical feature model validation is below the real-money trust threshold")
            elif validation_samples >= 30 and validation_brier is not None and validation_brier > 0.24:
                min_edge += 0.025
                notes.append("historical feature model calibration is weak")
            if hist_edge is None or hist_edge <= 0:
                min_edge += 0.04
                blockers.append(f"historical feature model does not show positive fee-adjusted EV for BUY {side}")
            elif hist_edge < fee:
                min_edge += 0.025
                blockers.append(f"historical feature edge for BUY {side} is below the {fee:.0%} fee buffer")
            else:
                notes.append(f"historical feature EV ${hist_edge:+.2f}/contract for BUY {side}")
        elif ask is not None:
            min_edge += 0.015
            notes.append("historical feature model is still collecting enough examples")
        if not backfill_prior.get("available"):
            min_edge += 0.01
            notes.append("no similar historical backfill sample yet")
        elif int(backfill_prior.get("samples") or 0) < 20:
            min_edge += 0.01
            notes.append("similar historical sample is small")

        anomaly = forecast.get("anomalyGuard") or pricing.get("anomalyGuard") or {}
        if anomaly.get("detected"):
            blockers.append("BTC short-window anomaly is active")

        professional = forecast.get("professionalPrediction") if isinstance(forecast.get("professionalPrediction"), dict) else {}
        confidence_score = self._float((professional.get("confidence") or {}).get("score") if isinstance(professional.get("confidence"), dict) else None)
        if confidence_score is not None:
            if confidence_score < 45:
                blockers.append("professional confidence score is too low")
            elif confidence_score < 58:
                min_edge += 0.015
                notes.append("professional confidence score is modest")

        interval = forecast.get("confidenceInterval") or pricing.get("confidenceInterval") or professional.get("confidenceInterval") or {}
        ci_low, ci_high, ci_reliable = self._confidence_interval_bounds(interval)
        confidence_floor_edge = None
        if ci_low is not None and ci_high is not None:
            width = ci_high - ci_low
            if ci_reliable and width > 0.24:
                min_edge += 0.025
                min_confidence += 0.02
                notes.append("confidence range is wide")
            ask = self._float(best.get("ask"))
            if ask is not None:
                floor_probability = ci_low if side == "YES" else 1.0 - ci_high
                confidence_floor_edge = floor_probability - ask - fee
                if ci_reliable and confidence_floor_edge < 0:
                    blockers.append("confidence range does not protect the entry price after fees")

        probability_margin = abs((self._float(best.get("probability")) or 0.5) - 0.5)
        min_edge = min(0.24, max(base_edge, min_edge))
        min_confidence = min(0.24, max(base_confidence, min_confidence))
        edge = self._float(best.get("edge"))
        allowed = (
            not blockers
            and side == predicted_side
            and edge is not None
            and edge >= min_edge
            and probability_margin >= min_confidence
        )
        return {
            "allowed": allowed,
            "blockers": blockers,
            "notes": notes,
            "timeToCloseBucket": stats.get("timeToCloseBucket"),
            "minutesToClose": round(float(minutes or 0.0), 2),
            "minRequiredEdge": round(min_edge, 4),
            "minConfidenceMargin": round(min_confidence, 4),
            "breakEvenHitRate": trust_gate.get("breakEvenHitRate"),
            "requiredTradeHitRate": trust_gate.get("minTradeHitRate"),
            "probabilityMargin": round(probability_margin, 4),
            "confidenceFloorEdge": round(confidence_floor_edge, 4) if confidence_floor_edge is not None else None,
            "eventSamples": int(event_stats.get("samples") or 0),
            "eventHitRate": event_stats.get("hitRate"),
            "eventBrierScore": event_stats.get("brierScore"),
            "bucketSamples": int(bucket_stats.get("samples") or 0),
            "bucketHitRate": bucket_stats.get("hitRate"),
            "volatilityRegime": volatility_regime,
            "volatilitySamples": int(volatility_stats.get("samples") or 0),
            "volatilityHitRate": volatility_stats.get("hitRate"),
            "volatilityBrierScore": volatility_stats.get("brierScore"),
            "tradeSamples": int(trade_stats.get("samples") or 0),
            "tradeHitRate": trade_stats.get("hitRate"),
            "sideTradeSamples": int(side_trade_stats.get("samples") or 0),
            "sideTradeHitRate": side_trade_stats.get("hitRate"),
            "modelTrust": trust_gate,
            "evGate": ev_stats,
            "historicalFeatureEV": historical_feature_ev,
        }

    def _required_trade_hit_rate(self, ask: float | None, fee: float, margin: float = 0.08) -> float:
        break_even = self._break_even_hit_rate(ask, fee)
        if break_even is None:
            return 0.58
        return self._clamp(break_even + max(0.0, float(margin or 0.0)), 0.08, 0.92)

    def _break_even_hit_rate(self, ask: float | None, fee: float) -> float | None:
        ask_value = self._float(ask)
        if ask_value is None:
            return None
        return self._clamp(ask_value + max(0.0, float(fee or 0.0)), 0.01, 0.99)

    def _historical_feature_ev_gate(
        self,
        historical_feature_model: dict[str, Any],
        side: str,
        ask: float | None,
        fee: float,
    ) -> dict[str, Any]:
        ask_value = self._float(ask)
        if not isinstance(historical_feature_model, dict) or not historical_feature_model.get("available"):
            return {
                "available": False,
                "source": "historical_feature_model",
                "reason": "model unavailable",
                "ask": ask_value,
                "side": str(side or "").upper() or "NONE",
            }
        yes_probability = self._float(historical_feature_model.get("yesProbability"))
        if yes_probability is None or ask_value is None:
            return {
                "available": False,
                "source": "historical_feature_model",
                "reason": "missing probability or ask",
                "ask": ask_value,
                "side": str(side or "").upper() or "NONE",
                "yesProbability": yes_probability,
            }
        clean_side = str(side or "").upper()
        side_probability = yes_probability if clean_side == "YES" else 1.0 - yes_probability
        edge = side_probability - ask_value - max(0.0, float(fee or 0.0))
        return {
            "available": True,
            "source": "historical_feature_model",
            "side": clean_side,
            "ask": ask_value,
            "fee": max(0.0, float(fee or 0.0)),
            "yesProbability": yes_probability,
            "sideProbability": side_probability,
            "edge": round(edge, 4),
            "profitable": edge > 0,
            "clearsFeeBuffer": edge >= max(0.0, float(fee or 0.0)),
            "samples": int(historical_feature_model.get("samples") or 0),
            "trainedSamples": int(historical_feature_model.get("trainedSamples") or 0),
            "validation": historical_feature_model.get("validation") if isinstance(historical_feature_model.get("validation"), dict) else {},
        }

    @staticmethod
    def _policy_with_signal_agreement(policy: dict[str, Any], agreement: dict[str, Any], for_buy: bool = False) -> dict[str, Any]:
        next_policy = dict(policy or {})
        next_policy["signalAgreement"] = agreement or {}
        blockers = list(next_policy.get("blockers") or [])
        if agreement and not agreement.get("pass_watch"):
            total = PredictorService._agreement_total(agreement)
            blockers.append(
                f"signal agreement too low: {int(agreement.get('agreed') or 0)}/{total} agree ({agreement.get('direction') or 'SPLIT'})"
            )
        elif for_buy and agreement and not agreement.get("pass_buy"):
            total = PredictorService._agreement_total(agreement)
            blockers.append(
                f"BUY needs 4/{total} signal agreement; only {int(agreement.get('agreed') or 0)}/{total} agree"
            )
        next_policy["blockers"] = blockers
        next_policy["allowed"] = bool(next_policy.get("allowed")) and not blockers
        return next_policy

    def _confidence_interval_bounds(self, interval: Any) -> tuple[float | None, float | None, bool]:
        if isinstance(interval, dict):
            low = self._float(interval.get("low"))
            high = self._float(interval.get("high"))
            reliable = bool(interval.get("reliable", low is not None and high is not None))
            return low, high, reliable
        if isinstance(interval, (list, tuple)) and len(interval) >= 2:
            low = self._float(interval[0])
            high = self._float(interval[1])
            return low, high, low is not None and high is not None
        return None, None, False

    def _trade_policy_summary(self, policy: dict[str, Any]) -> str:
        if not policy:
            return ""
        parts = [
            f"Trade gate requires {float(policy.get('minRequiredEdge') or 0) * 100:.1f}% fee-adjusted edge",
            f"{float(policy.get('minConfidenceMargin') or 0) * 100:.1f}% distance from 50/50",
        ]
        if policy.get("requiredTradeHitRate") is not None:
            parts.append(
                f"ask-adjusted BUY hit threshold {float(policy.get('requiredTradeHitRate') or 0) * 100:.1f}%"
            )
        if int(policy.get("tradeSamples") or 0) > 0 and policy.get("tradeHitRate") is not None:
            parts.append(
                f"recent BUY hit rate {float(policy['tradeHitRate']) * 100:.1f}% on {int(policy.get('tradeSamples') or 0)} resolved buys"
            )
        elif int(policy.get("eventSamples") or 0) > 0 and policy.get("eventHitRate") is not None:
            parts.append(
                f"event-call hit rate {float(policy['eventHitRate']) * 100:.1f}% on {int(policy.get('eventSamples') or 0)} resolved events"
            )
        trust = policy.get("modelTrust") if isinstance(policy.get("modelTrust"), dict) else {}
        if trust:
            status = str(trust.get("status") or "collecting")
            source = str(trust.get("source") or "history")
            hit = self._float(trust.get("hitRate"))
            samples = int(trust.get("samples") or 0)
            hit_text = f", {hit * 100:.1f}% hit" if hit is not None else ""
            parts.append(f"trust {status} from {source} ({samples} samples{hit_text})")
        ev_gate = policy.get("evGate") if isinstance(policy.get("evGate"), dict) else {}
        if ev_gate:
            samples = int(ev_gate.get("samples") or 0)
            min_samples = int(ev_gate.get("minSamples") or 0)
            avg_pnl = self._float(ev_gate.get("avgPnl"))
            scope = str(ev_gate.get("selectedScope") or "price-history").replace("_", " ")
            if avg_pnl is not None:
                parts.append(f"{scope} P&L ${avg_pnl:+.2f}/contract on {samples}/{min_samples} samples")
            else:
                parts.append(f"{scope} P&L collecting ({samples}/{min_samples} samples)")
        feature_ev = policy.get("historicalFeatureEV") if isinstance(policy.get("historicalFeatureEV"), dict) else {}
        if feature_ev and feature_ev.get("available"):
            edge = self._float(feature_ev.get("edge"))
            side = str(feature_ev.get("side") or "")
            samples = int(feature_ev.get("samples") or 0)
            if edge is not None:
                parts.append(f"historical-feature EV ${edge:+.2f}/contract for BUY {side} on {samples} examples")
        agreement = policy.get("signalAgreement") if isinstance(policy.get("signalAgreement"), dict) else {}
        if agreement:
            total = self._agreement_total(agreement)
            parts.append(
                f"signal agreement {int(agreement.get('agreed') or 0)}/{total} {agreement.get('direction') or 'SPLIT'}"
            )
        blockers = policy.get("blockers") or []
        if blockers:
            parts.append("blocked by " + "; ".join(str(item) for item in blockers[:2]))
        return "Trade gate: " + "; ".join(parts) + "."

    @staticmethod
    def _agreement_total(agreement: dict[str, Any]) -> int:
        return int(agreement.get("total") or len(agreement.get("signals") or {}) or 5)

    def _microstructure_snapshot(self, btc_indicators: dict[str, Any] | None = None) -> dict[str, Any]:
        cached = self._cache.get("microstructure")
        if cached and time.time() - cached["created"] < 10:
            return cached["payload"]
        indicators = btc_indicators or self._btc_indicator_snapshot()
        try:
            trade_flow = fetch_trade_flow_imbalance(lookback_seconds=60)
        except Exception:  # noqa: BLE001
            trade_flow = {"imbalance": 0.0, "buy_vol": 0.0, "sell_vol": 0.0, "label": "neutral", "source": "binance-aggtrades"}
        payload = {
            "tradeFlow": trade_flow,
            "bollingerB": indicators.get("bollingerB"),
            "vwapDeviationPct": indicators.get("vwapDeviationPct"),
            "volumeSpike": indicators.get("volumeSpike") or {"multiplier": 1.0, "is_spike": False, "label": "normal"},
            "source": indicators.get("source", "binance-btcusdt-1m"),
            "updatedAt": int(time.time()),
        }
        self._cache["microstructure"] = {"created": time.time(), "payload": payload}
        return payload

    def _anomaly_guard(self) -> dict[str, Any]:
        prices = self.store.recent_btc_prices(seconds=60)
        detected = detect_anomaly(prices, threshold_pct=0.004, window_size=30)
        move_pct = 0.0
        if len(prices) >= 2 and prices[-30 if len(prices) >= 30 else 0] > 0:
            start = prices[-30] if len(prices) >= 30 else prices[0]
            move_pct = abs(prices[-1] - start) / start
        return {
            "detected": detected,
            "recentSamples": len(prices),
            "windowSeconds": 30,
            "thresholdPct": 0.004,
            "movePct": move_pct,
            "confidenceMultiplier": 0.45 if detected else 1.0,
            "reason": "BTC moved too fast in the last 30 seconds; confidence is suppressed." if detected else "No short-window BTC anomaly detected.",
        }

    def _volatility_profile(
        self,
        indicators: dict[str, Any] | None,
        microstructure: dict[str, Any] | None,
        price_action: dict[str, Any] | None,
        anomaly_guard: dict[str, Any] | None,
    ) -> dict[str, Any]:
        indicators = indicators or {}
        microstructure = microstructure or {}
        price_action = price_action or {}
        anomaly_guard = anomaly_guard or {}
        volume_spike = microstructure.get("volumeSpike") if isinstance(microstructure.get("volumeSpike"), dict) else {}
        if not volume_spike:
            volume_spike = indicators.get("volumeSpike") if isinstance(indicators.get("volumeSpike"), dict) else {}
        abs_1m = abs(self._float(indicators.get("return1m")) or 0.0)
        abs_5m = abs(self._float(indicators.get("return5m")) or 0.0)
        sigma = abs(self._float(price_action.get("sigma")) or 0.0)
        move_30s = abs(self._float(anomaly_guard.get("movePct")) or 0.0)
        volume_multiplier = max(0.0, self._float(volume_spike.get("multiplier")) or 0.0)
        score = max(
            abs_1m / 0.0015 if abs_1m else 0.0,
            abs_5m / 0.0035 if abs_5m else 0.0,
            sigma / 0.0045 if sigma else 0.0,
            move_30s / 0.004 if move_30s else 0.0,
            (volume_multiplier - 1.0) / 1.5 if volume_multiplier > 1.0 else 0.0,
        )
        if anomaly_guard.get("detected") or abs_1m >= 0.0015 or abs_5m >= 0.0035 or sigma >= 0.0045 or volume_multiplier >= 2.5:
            regime = "high"
        elif abs_1m >= 0.0008 or abs_5m >= 0.002 or sigma >= 0.0028 or move_30s >= 0.002 or volume_multiplier >= 1.5:
            regime = "normal"
        elif indicators or microstructure or price_action:
            regime = "quiet"
        else:
            regime = "unknown"
        return {
            "regime": regime,
            "score": round(score, 4),
            "return1mAbs": abs_1m,
            "return5mAbs": abs_5m,
            "sigma": sigma,
            "move30s": move_30s,
            "volumeMultiplier": volume_multiplier,
        }

    def _forecast_volatility_profile(self, forecast: dict[str, Any]) -> dict[str, Any]:
        existing = forecast.get("volatilityProfile")
        if isinstance(existing, dict) and existing.get("regime"):
            return existing
        pricing = forecast.get("contractPricing") if isinstance(forecast.get("contractPricing"), dict) else {}
        indicators = forecast.get("btcIndicators") if isinstance(forecast.get("btcIndicators"), dict) else {}
        if not indicators:
            indicators = pricing.get("binanceIndicators") if isinstance(pricing.get("binanceIndicators"), dict) else {}
        micro = forecast.get("microstructure") if isinstance(forecast.get("microstructure"), dict) else {}
        if not micro:
            micro = pricing.get("microstructure") if isinstance(pricing.get("microstructure"), dict) else {}
        anomaly = forecast.get("anomalyGuard") if isinstance(forecast.get("anomalyGuard"), dict) else {}
        if not anomaly:
            anomaly = pricing.get("anomalyGuard") if isinstance(pricing.get("anomalyGuard"), dict) else {}
        price_action = forecast.get("priceAction") if isinstance(forecast.get("priceAction"), dict) else {}
        if pricing.get("priceActionSigma") is not None:
            price_action = {**price_action, "sigma": pricing.get("priceActionSigma")}
        return self._volatility_profile(indicators, micro, price_action, anomaly)

    def _confidence_interval_for_horizon(self, horizon_minutes: int, fallback_probability: float) -> dict[str, Any]:
        values = self.store.recent_forecast_probabilities(horizon_minutes, limit=20)
        if len(values) < 5:
            values = values + [fallback_probability]
        return bootstrap_confidence_interval(values)

    def _attach_contracts(
        self,
        forecasts: list[dict[str, Any]],
        btc_price: dict[str, Any],
        btc_indicators: dict[str, Any] | None = None,
        microstructure: dict[str, Any] | None = None,
        anomaly_guard: dict[str, Any] | None = None,
        session_hour_rate: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        attached = []
        indicators = btc_indicators or self._btc_indicator_snapshot()
        micro = microstructure or self._microstructure_snapshot(indicators)
        anomaly = anomaly_guard or self._anomaly_guard()
        hour_rate = session_hour_rate or self.store.get_session_hour_rate(datetime.now(timezone.utc).hour)
        for forecast in forecasts:
            horizon = int(forecast.get("horizonMinutes") or 0)
            contract = self._contract_for_horizon(horizon, float(forecast.get("targetPrice") or btc_price.get("usd") or 0))
            next_forecast = dict(forecast)
            next_forecast["contract"] = contract
            next_forecast["microstructure"] = micro
            next_forecast["anomalyGuard"] = anomaly
            next_forecast["sessionHourRate"] = hour_rate
            next_forecast = self._price_contract_forecast(next_forecast, btc_price, indicators)
            next_forecast["betSignal"] = self._bet_signal(next_forecast)
            if horizon > 15:
                next_forecast = self._with_strike_ladder(next_forecast, btc_price)
            attached.append(next_forecast)
        return attached

    def _price_contract_forecast(
        self,
        forecast: dict[str, Any],
        btc_price: dict[str, Any],
        btc_indicators: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        contract = forecast.get("contract") or {}
        current_price = float(btc_price.get("usd") or forecast.get("currentPrice") or 0)
        strike = self._float(contract.get("strike"))
        if not contract.get("available") or not current_price or not strike:
            return forecast
        minutes = self._minutes_to_close(contract, int(forecast.get("horizonMinutes") or 15))
        strike_probability, vol_data = self._strike_probability(current_price, strike, minutes)
        market_mid = self._market_mid(contract)
        model_yes = self._clamp(float(forecast.get("yesProbability") or 0.5), 0.01, 0.99)
        price_distance_pct = self._price_distance_pct(current_price, strike)
        order_book_imbalance = self._order_book_imbalance(contract)
        indicators = btc_indicators or forecast.get("btcIndicators") or self._btc_indicator_snapshot()
        microstructure = forecast.get("microstructure") or self._microstructure_snapshot(indicators)
        anomaly_guard = forecast.get("anomalyGuard") or self._anomaly_guard()
        session_hour_rate = forecast.get("sessionHourRate") or self.store.get_session_hour_rate(datetime.now(timezone.utc).hour)
        backfill_prior = self.store.backfill_prior(
            int(forecast.get("horizonMinutes") or 15),
            price_distance_pct,
            self._float(indicators.get("return5m")),
        )
        price_action = forecast.get("priceAction") or {}
        historical_feature_model = self.store.historical_feature_prediction(
            int(forecast.get("horizonMinutes") or 15),
            self._historical_feature_input(
                price_distance_pct,
                indicators,
                price_action,
                vol_data,
                microstructure,
            ),
        )
        feature_adjusted_yes, feature_factors = self._feature_adjusted_probability(
            model_yes,
            price_distance_pct,
            order_book_imbalance,
            indicators,
            int(forecast.get("horizonMinutes") or 15),
            current_price,
            microstructure,
            session_hour_rate,
        )
        action_probability = self._price_action_contract_probability(price_action, current_price, strike, int(forecast.get("horizonMinutes") or 15), minutes, vol_data)
        volatility_profile = self._volatility_profile(indicators, microstructure, {**price_action, **action_probability}, anomaly_guard)
        rule_yes = self._rule_based_probability(
            price_distance_pct,
            order_book_imbalance,
            microstructure,
            vol_data,
            int(forecast.get("horizonMinutes") or 15),
            anomaly_guard,
        )
        horizon_minutes = int(forecast.get("horizonMinutes") or 15)
        confidence_interval = self._confidence_interval_for_horizon(horizon_minutes, feature_adjusted_yes)
        yes_ask_for_weights = self._tradable_ask(contract.get("yesAsk"))
        adaptive_weights = self.get_blend_weights(
            "15m" if horizon_minutes <= 15 else "60m",
            yes_ask_for_weights if yes_ask_for_weights is not None else market_mid if market_mid is not None else 0.5,
            price_distance_pct,
        )
        backfill_weight = self._historical_backfill_weight(backfill_prior, horizon_minutes, price_distance_pct)
        feature_model_weight = self._historical_feature_weight(historical_feature_model, horizon_minutes, price_distance_pct)
        if market_mid is None:
            components = [
                ("strike_distance", adaptive_weights["strike_distance"], strike_probability),
                ("rule_baseline", adaptive_weights["rule_baseline"], rule_yes),
                ("historical_feature_ml", feature_model_weight, historical_feature_model.get("yesProbability")),
                ("historical_backfill", backfill_weight, backfill_prior.get("yesRate")),
                ("local_price_action", adaptive_weights["price_action"], action_probability.get("yesProbability")),
                ("history_ml", adaptive_weights["history_ml"] + (0.10 if not backfill_prior.get("available") else 0.0), feature_adjusted_yes),
            ]
        else:
            components = [
                ("strike_distance", adaptive_weights["strike_distance"], strike_probability),
                ("kalshi_mid", adaptive_weights["kalshi_mid"], market_mid),
                ("rule_baseline", adaptive_weights["rule_baseline"], rule_yes),
                ("historical_feature_ml", feature_model_weight, historical_feature_model.get("yesProbability")),
                ("historical_backfill", backfill_weight, backfill_prior.get("yesRate")),
                ("local_price_action", adaptive_weights["price_action"], action_probability.get("yesProbability")),
                ("history_ml", 0.04 if backfill_prior.get("available") else adaptive_weights["history_ml"], feature_adjusted_yes),
            ]
        blended_yes, blend_weights = self._weighted_probability(components)
        blended_yes = self._clamp(blended_yes, 0.01, 0.99)
        professional = build_professional_prediction(
            forecast=forecast,
            contract=contract,
            btc_price=btc_price,
            price_action=price_action,
            btc_indicators=indicators,
            volatility=vol_data,
            current_yes=blended_yes,
            model_yes=feature_adjusted_yes,
            market_yes=market_mid,
            strike_yes=strike_probability,
            action_yes=action_probability.get("yesProbability"),
            historical_yes=(
                self._float(historical_feature_model.get("yesProbability"))
                or self._float(backfill_prior.get("yesRate"))
                or self._float((forecast.get("pastData") or {}).get("prior"))
            ),
            performance_rows=self._professional_performance_rows(),
            event_fee=max(0.0, float(self.settings.event_fee_dollars or 0.0)),
            generated_at=int(time.time()),
            microstructure=microstructure,
            session_hour_rate=session_hour_rate,
            anomaly_guard=anomaly_guard,
            rule_yes=rule_yes,
            confidence_interval=confidence_interval,
        )
        blended_yes = self._clamp(float(professional.get("posteriorProbability") or blended_yes), 0.01, 0.99)
        close_projection = self._projected_close(current_price, minutes, blended_yes, vol_data, action_probability)
        next_forecast = dict(forecast)
        event_outcome = dict(next_forecast.get("eventOutcome") or {})
        event_outcome.update(self._event_outcome_from_yes(blended_yes))
        event_outcome.update({
            "strikeModelProbability": strike_probability,
            "marketMidProbability": market_mid,
            "priceActionProbability": action_probability.get("yesProbability"),
            "priceActionExpectedReturn": action_probability.get("expectedReturn"),
            "priceActionSigma": action_probability.get("sigma"),
            "priceActionSamples": price_action.get("samples"),
            "featureAdjustedProbability": feature_adjusted_yes,
            "priceDistancePct": price_distance_pct,
            "orderBookImbalance": order_book_imbalance,
            "binanceIndicators": indicators,
            "microstructure": microstructure,
            "anomalyGuard": anomaly_guard,
            "sessionHourRate": session_hour_rate,
            "historicalBackfillPrior": backfill_prior,
            "historicalFeatureModel": historical_feature_model,
            "featureFactors": feature_factors,
            "volatilityRegime": volatility_profile.get("regime"),
            "volatilityProfile": volatility_profile,
            "ruleBasedProbability": rule_yes,
            "confidenceInterval": confidence_interval,
            "professionalPosteriorProbability": professional.get("posteriorProbability"),
            "calibratedProbability": professional.get("calibratedPrediction"),
            "ensembleProbability": (professional.get("ensemble") or {}).get("probability"),
            "confidenceScore": (professional.get("confidence") or {}).get("score"),
            "confidenceLabel": (professional.get("confidence") or {}).get("label"),
            "suggestedAction": (professional.get("suggestedAction") or {}).get("action"),
            "blendWeights": blend_weights,
            "minutesToClose": minutes,
            "projectedClosePrice": close_projection.get("price"),
            "projectedCloseLow": close_projection.get("low"),
            "projectedCloseHigh": close_projection.get("high"),
        })
        if anomaly_guard.get("detected"):
            event_outcome["confidence"] = "low"
            event_outcome["confidenceReason"] = anomaly_guard.get("reason")
        next_forecast.update({
            "currentPrice": current_price,
            "yesProbability": blended_yes,
            "noProbability": 1.0 - blended_yes,
            "predictedYes": blended_yes,
            "currentYes": blended_yes,
            "direction": "up" if blended_yes >= 0.56 else "down" if blended_yes <= 0.44 else "flat",
            "expectedMove": 0.0 if current_price <= 0 else (strike - current_price) / current_price,
            "targetPrice": strike,
            "projectedClosePrice": close_projection.get("price"),
            "projectedCloseLow": close_projection.get("low"),
            "projectedCloseHigh": close_projection.get("high"),
            "projectedClose": close_projection,
            "microstructure": microstructure,
            "anomalyGuard": anomaly_guard,
            "sessionHourRate": session_hour_rate,
            "historicalBackfillPrior": backfill_prior,
            "historicalFeatureModel": historical_feature_model,
            "confidenceInterval": confidence_interval,
            "btcIndicators": indicators,
            "volatilityRegime": volatility_profile.get("regime"),
            "volatilityProfile": volatility_profile,
            "eventOutcome": event_outcome,
            "professionalPrediction": professional,
            "contractPricing": {
                "currentPrice": current_price,
                "strike": strike,
                "priceDistancePct": price_distance_pct,
                "orderBookImbalance": order_book_imbalance,
                "minutesToClose": minutes,
                "projectedClose": close_projection,
                "strikeModelProbability": strike_probability,
                "marketMidProbability": market_mid,
                "modelProbabilityBeforeStrikePricing": model_yes,
                "featureAdjustedProbability": feature_adjusted_yes,
                "ruleBasedProbability": rule_yes,
                "professionalPosteriorProbability": professional.get("posteriorProbability"),
                "calibratedProbability": professional.get("calibratedPrediction"),
                "ensembleProbability": (professional.get("ensemble") or {}).get("probability"),
                "confidenceScore": (professional.get("confidence") or {}).get("score"),
                "confidenceLabel": (professional.get("confidence") or {}).get("label"),
                "featureFactors": feature_factors,
                "microstructure": microstructure,
                "anomalyGuard": anomaly_guard,
                "sessionHourRate": session_hour_rate,
                "historicalBackfillPrior": backfill_prior,
                "historicalFeatureModel": historical_feature_model,
                "volatilityRegime": volatility_profile.get("regime"),
                "volatilityProfile": volatility_profile,
                "confidenceInterval": confidence_interval,
                "binanceIndicators": indicators,
                "priceActionProbability": action_probability.get("yesProbability"),
                "priceActionExpectedReturn": action_probability.get("expectedReturn"),
                "priceActionSigma": action_probability.get("sigma"),
                "priceActionUpProbability": action_probability.get("upProbability"),
                "priceActionSamples": price_action.get("samples"),
                "blendWeights": blend_weights,
                "historicalBackfillWeight": backfill_weight,
                "historicalFeatureWeight": feature_model_weight,
                "adaptiveBlendWeights": adaptive_weights,
                "hourlyVolatility": vol_data.get("hourlyVolatility"),
                "volatilitySamples": vol_data.get("samples"),
                "volatilitySource": vol_data.get("source"),
            },
        })
        return next_forecast

    def _historical_backfill_weight(self, backfill_prior: dict[str, Any], horizon_minutes: int, price_distance_pct: float) -> float:
        if not isinstance(backfill_prior, dict) or not backfill_prior.get("available"):
            return 0.0
        samples = int(backfill_prior.get("samples") or 0)
        if samples < 20:
            return 0.06
        weight = 0.18 if int(horizon_minutes or 15) <= 15 else 0.16
        if samples >= 500:
            weight += 0.08
        elif samples >= 200:
            weight += 0.05
        elif samples >= 80:
            weight += 0.02
        if abs(float(price_distance_pct or 0.0)) <= 0.08:
            weight += 0.03
        return self._clamp(weight, 0.06, 0.32)

    def _historical_feature_input(
        self,
        price_distance_pct: float,
        indicators: dict[str, Any],
        price_action: dict[str, Any],
        vol_data: dict[str, Any],
        microstructure: dict[str, Any],
    ) -> dict[str, Any]:
        indicators = indicators or {}
        price_action = price_action or {}
        microstructure = microstructure or {}
        returns = price_action.get("returns") if isinstance(price_action.get("returns"), dict) else {}
        horizons = price_action.get("horizons") if isinstance(price_action.get("horizons"), dict) else {}
        h15 = horizons.get("15") if isinstance(horizons.get("15"), dict) else {}
        h60 = horizons.get("60") if isinstance(horizons.get("60"), dict) else {}
        volume_spike = microstructure.get("volumeSpike") if isinstance(microstructure.get("volumeSpike"), dict) else {}
        if not volume_spike:
            volume_spike = indicators.get("volumeSpike") if isinstance(indicators.get("volumeSpike"), dict) else {}
        return {
            "predictionTs": int(time.time()),
            "priceDistancePct": price_distance_pct,
            "return1m": self._float(indicators.get("return1m")) or self._float(returns.get("1m")),
            "return5m": self._float(indicators.get("return5m")) or self._float(returns.get("5m")),
            "return15m": self._float(returns.get("15m")),
            "return60m": self._float(returns.get("60m")),
            "realizedVol15m": self._float(h15.get("sigma")) or self._float(vol_data.get("hourlyVolatility")),
            "realizedVol60m": self._float(h60.get("sigma")) or self._float(vol_data.get("hourlyVolatility")),
            "rsi14": self._float(indicators.get("rsi14")),
            "macdHist": self._float(indicators.get("macdHist")),
            "bollingerB": self._float(microstructure.get("bollingerB")) or self._float(indicators.get("bollingerB")),
            "vwapDeviationPct": self._float(microstructure.get("vwapDeviationPct")) or self._float(indicators.get("vwapDeviationPct")),
            "volumeSpikeMultiplier": self._float(volume_spike.get("multiplier")),
        }

    def _historical_feature_weight(
        self,
        historical_feature_model: dict[str, Any],
        horizon_minutes: int,
        price_distance_pct: float,
    ) -> float:
        if not isinstance(historical_feature_model, dict) or not historical_feature_model.get("available"):
            return 0.0
        validation = historical_feature_model.get("validation") if isinstance(historical_feature_model.get("validation"), dict) else {}
        hit_rate = self._float(validation.get("hitRate"))
        brier = self._float(validation.get("brierScore"))
        samples = int(historical_feature_model.get("samples") or 0)
        weight = 0.20 if int(horizon_minutes or 15) <= 15 else 0.17
        if samples >= 3000:
            weight += 0.06
        elif samples >= 1000:
            weight += 0.04
        elif samples >= 300:
            weight += 0.02
        if hit_rate is not None:
            if hit_rate >= 0.62:
                weight += 0.07
            elif hit_rate >= 0.58:
                weight += 0.04
            elif hit_rate < 0.53:
                weight *= 0.55
        if brier is not None:
            if brier <= 0.19:
                weight += 0.03
            elif brier > 0.235:
                weight *= 0.65
        if abs(float(price_distance_pct or 0.0)) <= 0.08:
            weight += 0.02
        return self._clamp(weight, 0.04, 0.36)

    def _feature_adjusted_probability(
        self,
        base_yes: float,
        price_distance_pct: float,
        order_book_imbalance: float,
        btc_indicators: dict[str, Any],
        horizon_minutes: int,
        current_price: float,
        microstructure: dict[str, Any] | None = None,
        session_hour_rate: dict[str, Any] | None = None,
    ) -> tuple[float, dict[str, Any]]:
        base_yes = self._clamp(float(base_yes or 0.5), 0.01, 0.99)
        distance_scale = 0.35 if horizon_minutes <= 15 else 0.75
        distance_effect = -self._clamp(price_distance_pct / distance_scale, -3.0, 3.0) * 0.9
        imbalance_effect = self._clamp(order_book_imbalance, -1.0, 1.0) * 0.45
        return_1m = self._float(btc_indicators.get("return1m")) or 0.0
        return_5m = self._float(btc_indicators.get("return5m")) or 0.0
        rsi14 = self._float(btc_indicators.get("rsi14")) or 50.0
        macd_hist = self._float(btc_indicators.get("macdHist")) or 0.0
        momentum_effect = (
            self._clamp(return_1m / 0.0015, -1.5, 1.5) * 0.20
            + self._clamp(return_5m / 0.004, -1.5, 1.5) * 0.26
        )
        rsi_effect = self._clamp((rsi14 - 50.0) / 25.0, -1.5, 1.5) * 0.18
        macd_pct = 0.0 if current_price <= 0 else macd_hist / current_price
        macd_effect = self._clamp(macd_pct / 0.0002, -1.5, 1.5) * 0.16
        micro = microstructure or {}
        trade_flow = micro.get("tradeFlow") if isinstance(micro.get("tradeFlow"), dict) else {}
        volume_spike = micro.get("volumeSpike") if isinstance(micro.get("volumeSpike"), dict) else {}
        trade_imbalance = self._float(trade_flow.get("imbalance")) or 0.0
        trade_flow_effect = self._clamp(trade_imbalance, -1.0, 1.0) * 0.18
        bollinger_b = self._float(micro.get("bollingerB"))
        bollinger_effect = 0.0 if bollinger_b is None else self._clamp((0.5 - bollinger_b) / 0.5, -1.5, 1.5) * 0.10
        vwap_deviation_pct = self._float(micro.get("vwapDeviationPct"))
        vwap_effect = 0.0 if vwap_deviation_pct is None else self._clamp(vwap_deviation_pct / 0.18, -1.5, 1.5) * 0.10
        volume_multiplier = self._float(volume_spike.get("multiplier")) or 1.0
        recent_direction = 1.0 if (return_1m + return_5m) > 0 else -1.0 if (return_1m + return_5m) < 0 else 0.0
        volume_effect = self._clamp((volume_multiplier - 1.0) / 1.5, 0.0, 1.5) * recent_direction * 0.08
        hour_rate = session_hour_rate or {}
        session_yes = self._float(hour_rate.get("yesRate")) or 0.5
        session_effect = (session_yes - 0.5) * (0.45 if hour_rate.get("reliable") else 0.16)
        total_effect = (
            distance_effect
            + imbalance_effect
            + momentum_effect
            + rsi_effect
            + macd_effect
            + trade_flow_effect
            + bollinger_effect
            + vwap_effect
            + volume_effect
            + session_effect
        )
        adjusted = self._sigmoid(self._logit(base_yes) + total_effect)
        return self._clamp(adjusted, 0.01, 0.99), {
            "baseYesProbability": base_yes,
            "priceDistancePct": price_distance_pct,
            "priceDistanceEffect": distance_effect,
            "orderBookImbalance": order_book_imbalance,
            "orderBookEffect": imbalance_effect,
            "return1m": return_1m,
            "return5m": return_5m,
            "momentumEffect": momentum_effect,
            "rsi14": rsi14,
            "rsiEffect": rsi_effect,
            "macdHist": macd_hist,
            "macdEffect": macd_effect,
            "tradeFlowImbalance": trade_imbalance,
            "tradeFlowEffect": trade_flow_effect,
            "bollingerB": bollinger_b,
            "bollingerEffect": bollinger_effect,
            "vwapDeviationPct": vwap_deviation_pct,
            "vwapEffect": vwap_effect,
            "volumeSpikeMultiplier": volume_multiplier,
            "volumeEffect": volume_effect,
            "sessionHourYesRate": session_yes,
            "sessionHourSamples": hour_rate.get("nSamples", 0),
            "sessionHourReliable": bool(hour_rate.get("reliable")),
            "sessionHourEffect": session_effect,
            "totalLogitEffect": total_effect,
            "source": btc_indicators.get("source", "binance-btcusdt-1m"),
        }

    def _order_book_imbalance(self, contract: dict[str, Any]) -> float:
        yes_bid = self._float(contract.get("yesBid"))
        yes_ask = self._float(contract.get("yesAsk"))
        no_bid = self._float(contract.get("noBid"))
        no_ask = self._float(contract.get("noAsk"))
        yes_support = [value for value in (yes_bid, None if no_ask is None else 1.0 - no_ask) if value is not None and 0.0 < value < 1.0]
        no_support = [value for value in (no_bid, None if yes_ask is None else 1.0 - yes_ask) if value is not None and 0.0 < value < 1.0]
        if not yes_support or not no_support:
            return 0.0
        yes_pressure = sum(yes_support) / len(yes_support)
        no_pressure = sum(no_support) / len(no_support)
        denominator = max(0.01, yes_pressure + no_pressure)
        return self._clamp((yes_pressure - no_pressure) / denominator, -1.0, 1.0)

    @staticmethod
    def _price_distance_pct(current_price: float, strike: float) -> float:
        if current_price <= 0:
            return 0.0
        return ((strike - current_price) / current_price) * 100.0

    def _live_forecasts_for_spot(self, forecasts: list[dict[str, Any]], btc_price: dict[str, Any]) -> list[dict[str, Any]]:
        current_price = self._float(btc_price.get("usd"))
        if not forecasts or current_price is None or current_price <= 0:
            return [self._normalize_trade_wording(forecast) for forecast in forecasts]
        live = []
        for forecast in forecasts:
            horizon = int(forecast.get("horizonMinutes") or 0)
            if horizon <= 15:
                live.append(self._normalize_trade_wording(self._live_single_event_forecast(forecast, current_price)))
                continue
            live.append(self._normalize_trade_wording(self._live_ladder_forecast(forecast, current_price)))
        return live

    def _live_single_event_forecast(self, forecast: dict[str, Any], current_price: float) -> dict[str, Any]:
        horizon = int(forecast.get("horizonMinutes") or 15)
        current_contract = forecast.get("selectedContract") or forecast.get("contract") or {}
        strike = self._float(current_contract.get("strike")) or self._float(forecast.get("targetPrice")) or current_price
        contract = self._contract_for_horizon(horizon, strike)
        if current_contract.get("eventTicker") and contract.get("eventTicker") != current_contract.get("eventTicker"):
            contract = current_contract
        outcome = dict(forecast.get("eventOutcome") or {})
        minutes = self._minutes_to_close(contract, horizon)
        locked_yes = self._clamp(
            self._float(outcome.get("yesProbability", forecast.get("yesProbability"))) or 0.5,
            0.01,
            0.99,
        )
        live_strike_yes, vol_data = self._strike_probability(current_price, float(contract.get("strike") or strike), minutes)
        action_probability = self._price_action_contract_probability(
            forecast.get("priceAction") or {},
            current_price,
            float(contract.get("strike") or strike),
            horizon,
            minutes,
            vol_data,
        )
        market_mid = self._market_mid(contract)
        yes, live_weights = self._weighted_probability([
            ("current_distance", 0.48, live_strike_yes),
            ("local_price_action", 0.22, action_probability.get("yesProbability")),
            ("kalshi_mid", 0.20, market_mid),
            ("first_call_prior", 0.10, locked_yes),
        ])
        yes = self._clamp(yes, 0.01, 0.99)
        outcome.update(self._event_outcome_from_yes(yes))
        outcome.update({
            "lockedFirstYesProbability": locked_yes,
            "liveStrikeProbability": live_strike_yes,
            "marketMidProbability": market_mid,
            "priceActionProbability": action_probability.get("yesProbability"),
            "liveDiagnosticWeights": live_weights,
        })
        projected = self._projected_close(
            current_price,
            minutes,
            yes,
            vol_data,
            action_probability if action_probability.get("available") else None,
        )
        volatility_profile = self._forecast_volatility_profile(forecast)
        pricing = dict(forecast.get("contractPricing") or {})
        pricing.update({
            "currentPrice": current_price,
            "strike": contract.get("strike") or strike,
            "minutesToClose": minutes,
            "projectedClose": projected,
            "liveDiagnosticProbability": yes,
            "lockedFirstYesProbability": locked_yes,
            "liveStrikeProbability": live_strike_yes,
            "marketMidProbability": market_mid,
            "priceActionProbability": action_probability.get("yesProbability"),
            "liveDiagnosticWeights": live_weights,
            "volatilityRegime": volatility_profile.get("regime"),
            "volatilityProfile": volatility_profile,
        })
        live_forecast = dict(forecast)
        live_forecast.update({
            "contract": contract,
            "selectedContract": contract,
            "currentPrice": current_price,
            "yesProbability": yes,
            "noProbability": 1.0 - yes,
            "predictedYes": yes,
            "currentYes": yes,
            "direction": "up" if yes >= 0.56 else "down" if yes <= 0.44 else "flat",
            "targetPrice": contract.get("strike") or strike,
            "expectedMove": 0.0 if current_price <= 0 else (float(contract.get("strike") or strike) - current_price) / current_price,
            "projectedClosePrice": projected.get("price"),
            "projectedCloseLow": projected.get("low"),
            "projectedCloseHigh": projected.get("high"),
            "projectedClose": projected,
            "volatilityRegime": volatility_profile.get("regime"),
            "volatilityProfile": volatility_profile,
            "eventOutcome": outcome,
            "contractPricing": pricing,
            "liveSpotUpdatedAt": int(time.time()),
            "liveSpotMode": "current-btc-single-target-diagnostic",
        })
        live_forecast["betSignal"] = self._bet_signal(live_forecast)
        return live_forecast

    def _live_ladder_forecast(self, forecast: dict[str, Any], current_price: float) -> dict[str, Any]:
        rows = forecast.get("strikeLadder") or []
        if not rows:
            return forecast
        contract = forecast.get("contract") or forecast.get("selectedContract") or {}
        vol_data = self._btc_volatility()
        volatility_profile = self._forecast_volatility_profile(forecast)
        live_rows = []
        for row in rows:
            strike = self._float(row.get("strike"))
            if strike is None:
                continue
            minutes = self._float(row.get("minutesToClose")) or self._minutes_to_close(contract, 60)
            strike_yes, _ = self._strike_probability(current_price, strike, minutes)
            prior_yes = self._float(row.get("yesProbability")) or self._float(forecast.get("yesProbability")) or 0.5
            yes = self._clamp((0.72 * strike_yes) + (0.28 * prior_yes), 0.01, 0.99)
            row_contract = {
                **contract,
                "available": True,
                "ticker": row.get("ticker") or contract.get("ticker"),
                "strike": strike,
                "strikeLabel": row.get("strikeLabel") or contract.get("strikeLabel"),
                "yesAsk": row.get("yesAsk"),
                "noAsk": row.get("noAsk"),
                "yesBid": row.get("yesBid"),
                "noBid": row.get("noBid"),
                "lastPrice": row.get("lastPrice"),
            }
            temp_forecast = {
                **forecast,
                "contract": row_contract,
                "currentPrice": current_price,
                "yesProbability": yes,
                "noProbability": 1.0 - yes,
                "volatilityRegime": volatility_profile.get("regime"),
                "volatilityProfile": volatility_profile,
                "eventOutcome": self._event_outcome_from_yes(yes),
            }
            signal = self._bet_signal(temp_forecast)
            projected = self._projected_close(current_price, minutes, yes, vol_data, None)
            live_row = {
                **row,
                "yesProbability": yes,
                "noProbability": 1.0 - yes,
                "currentPrice": current_price,
                "distanceToSpot": strike - current_price,
                "distanceToSpotPct": self._price_distance_pct(current_price, strike),
                "isBelowSpot": strike < current_price,
                "isNearest": False,
                "projectedClosePrice": projected.get("price"),
                "projectedCloseLow": projected.get("low"),
                "projectedCloseHigh": projected.get("high"),
                "action": signal.get("action", ""),
                "side": signal.get("side", ""),
                "edge": signal.get("edge"),
                "grossEdge": signal.get("grossEdge"),
                "feeAdjustedEdge": signal.get("feeAdjustedEdge"),
                "fee": signal.get("fee"),
                "fairPrice": signal.get("fairPrice"),
                "ask": signal.get("ask"),
                "tradePolicy": signal.get("tradePolicy"),
                "tradePlan": signal.get("tradePlan"),
                "signalAgreement": signal.get("signalAgreement"),
                "reason": signal.get("reason", ""),
            }
            live_rows.append(live_row)
        live_rows.sort(key=lambda item: float(item.get("strike") or 0))
        around = self._annotate_ladder_rows(
            self._ladder_rows_around_price(live_rows, current_price, radius=4),
            current_price,
        )
        candidates = self._rank_ladder_candidates(around)
        summary = self._ladder_candidate_summary(around)
        best_bet = self._best_ladder_row(around, "BET")
        best_no_buy = self._best_ladder_row(around, "PASS")
        selected = best_bet or best_no_buy or (around[0] if around else None)
        live_forecast = dict(forecast)
        live_forecast.update({
            "currentPrice": current_price,
            "strikeLadder": live_rows,
            "strikeLadderAroundSpot": around,
            "strikeLadderCandidates": candidates,
            "strikeLadderSummary": summary,
            "strikeLadderBest": selected,
            "volatilityRegime": volatility_profile.get("regime"),
            "volatilityProfile": volatility_profile,
            "liveSpotUpdatedAt": int(time.time()),
            "liveSpotMode": "current-btc-nearby-ladder",
        })
        if selected:
            selected_yes = self._float(selected.get("yesProbability")) or 0.5
            selected_contract = {
                **contract,
                "available": True,
                "ticker": selected.get("ticker") or contract.get("ticker"),
                "strike": selected.get("strike"),
                "strikeLabel": selected.get("strikeLabel"),
                "yesAsk": selected.get("yesAsk"),
                "noAsk": selected.get("noAsk"),
                "yesBid": selected.get("yesBid"),
                "noBid": selected.get("noBid"),
                "lastPrice": selected.get("lastPrice"),
            }
            live_forecast.update({
                "selectedContract": selected_contract,
                "selectedStrikeLabel": selected.get("strikeLabel"),
                "selectedStrike": selected.get("strike"),
                "yesProbability": selected_yes,
                "noProbability": 1.0 - selected_yes,
                "predictedYes": selected_yes,
                "currentYes": selected_yes,
                "direction": "up" if selected_yes >= 0.56 else "down" if selected_yes <= 0.44 else "flat",
                "targetPrice": selected.get("strike"),
                "expectedMove": 0.0 if current_price <= 0 else (float(selected.get("strike") or current_price) - current_price) / current_price,
                "projectedClosePrice": selected.get("projectedClosePrice"),
                "projectedCloseLow": selected.get("projectedCloseLow"),
                "projectedCloseHigh": selected.get("projectedCloseHigh"),
                "eventOutcome": self._event_outcome_from_yes(selected_yes),
                "betSignal": {
                    **(forecast.get("betSignal") or {}),
                    "action": selected.get("action"),
                    "side": selected.get("side"),
                    "decisionLabel": f"BUY {selected.get('side')}" if selected.get("action") == "BET" else "SKIP TRADE",
                    "probability": selected.get("fairPrice"),
                    "ask": selected.get("ask"),
                    "edge": selected.get("edge"),
                    "grossEdge": selected.get("grossEdge"),
                    "feeAdjustedEdge": selected.get("feeAdjustedEdge"),
                    "fee": selected.get("fee"),
                    "fairPrice": selected.get("fairPrice"),
                    "ticker": selected.get("ticker"),
                    "strike": selected.get("strike"),
                    "strikeLabel": selected.get("strikeLabel"),
                    "tradePolicy": selected.get("tradePolicy"),
                    "tradePlan": selected.get("tradePlan"),
                    "reason": selected.get("reason") or "Live diagnostic 60m nearby ladder update.",
                },
            })
        return live_forecast

    def _compact_live_forecast(self, forecast: dict[str, Any]) -> dict[str, Any]:
        forecast = self._normalize_trade_wording(forecast)
        selected = forecast.get("selectedContract") or forecast.get("contract") or {}
        outcome = forecast.get("eventOutcome") if isinstance(forecast.get("eventOutcome"), dict) else {}
        pricing = forecast.get("contractPricing") if isinstance(forecast.get("contractPricing"), dict) else {}
        historical_feature_model = (
            forecast.get("historicalFeatureModel")
            if isinstance(forecast.get("historicalFeatureModel"), dict)
            else outcome.get("historicalFeatureModel")
            if isinstance(outcome.get("historicalFeatureModel"), dict)
            else pricing.get("historicalFeatureModel")
            if isinstance(pricing.get("historicalFeatureModel"), dict)
            else None
        )
        historical_feature_summary = self._compact_historical_feature_model(historical_feature_model)
        selected_contract = {
            "available": selected.get("available"),
            "ticker": selected.get("ticker"),
            "eventTicker": selected.get("eventTicker"),
            "strike": selected.get("strike"),
            "strikeLabel": selected.get("strikeLabel"),
            "closeTime": selected.get("closeTime"),
            "yesBid": selected.get("yesBid"),
            "yesAsk": selected.get("yesAsk"),
            "noBid": selected.get("noBid"),
            "noAsk": selected.get("noAsk"),
            "lastPrice": selected.get("lastPrice"),
        }
        return {
            "horizonMinutes": forecast.get("horizonMinutes"),
            "currentPrice": forecast.get("currentPrice"),
            "yesProbability": forecast.get("yesProbability"),
            "noProbability": forecast.get("noProbability"),
            "direction": forecast.get("direction"),
            "targetPrice": forecast.get("targetPrice"),
            "expectedMove": forecast.get("expectedMove"),
            "projectedClosePrice": forecast.get("projectedClosePrice"),
            "projectedCloseLow": forecast.get("projectedCloseLow"),
            "projectedCloseHigh": forecast.get("projectedCloseHigh"),
            "projectedClose": forecast.get("projectedClose"),
            "volatilityRegime": forecast.get("volatilityRegime"),
            "volatilityProfile": forecast.get("volatilityProfile"),
            "historicalFeatureModel": historical_feature_summary,
            "eventOutcome": {
                "yesProbability": outcome.get("yesProbability", forecast.get("yesProbability")),
                "noProbability": outcome.get("noProbability", forecast.get("noProbability")),
                "predictedSide": outcome.get("predictedSide"),
                "confidence": outcome.get("confidence"),
                "learningMode": outcome.get("learningMode"),
                "trainedSamples": outcome.get("trainedSamples"),
                "volatilityRegime": outcome.get("volatilityRegime", forecast.get("volatilityRegime")),
                "historicalFeatureModel": historical_feature_summary,
            },
            "betSignal": forecast.get("betSignal"),
            "selectedContract": selected_contract,
            "selectedStrikeLabel": forecast.get("selectedStrikeLabel"),
            "selectedStrike": forecast.get("selectedStrike"),
            "strikeLadderAroundSpot": forecast.get("strikeLadderAroundSpot") or [],
            "strikeLadderCandidates": forecast.get("strikeLadderCandidates") or [],
            "strikeLadderSummary": forecast.get("strikeLadderSummary") or {},
            "strikeLadderBest": forecast.get("strikeLadderBest"),
            "liveSpotUpdatedAt": forecast.get("liveSpotUpdatedAt"),
            "liveSpotMode": forecast.get("liveSpotMode"),
        }

    @staticmethod
    def _compact_historical_feature_model(model: Any) -> dict[str, Any] | None:
        if not isinstance(model, dict):
            return None
        validation = model.get("validation") if isinstance(model.get("validation"), dict) else {}
        return {
            "available": bool(model.get("available")),
            "source": model.get("source"),
            "yesProbability": model.get("yesProbability"),
            "rawYesProbability": model.get("rawYesProbability"),
            "shrinkageStrength": model.get("shrinkageStrength"),
            "samples": model.get("samples"),
            "trainedSamples": model.get("trainedSamples"),
            "validation": {
                "samples": validation.get("samples"),
                "hitRate": validation.get("hitRate"),
                "brierScore": validation.get("brierScore"),
                "yesRate": validation.get("yesRate"),
            },
            "updatedAt": model.get("updatedAt"),
            "reason": model.get("reason"),
        }

    def _normalize_trade_wording(self, forecast: dict[str, Any]) -> dict[str, Any]:
        next_forecast = dict(forecast)
        bet = dict(next_forecast.get("betSignal") or {})
        if bet:
            if str(bet.get("decisionLabel") or "").strip().upper() == "NO BUY":
                bet["decisionLabel"] = "SKIP TRADE"
            if isinstance(bet.get("reason"), str):
                bet["reason"] = self._plain_trade_text(bet["reason"])
            plan = dict(bet.get("tradePlan") or {})
            if plan:
                if str(plan.get("decision") or "").strip().upper() == "NO BUY":
                    plan["decision"] = "SKIP TRADE"
                for key in ("summary", "entryAlert", "feeNote"):
                    if isinstance(plan.get(key), str):
                        plan[key] = self._plain_trade_text(plan[key])
                bet["tradePlan"] = plan
            next_forecast["betSignal"] = bet
        return next_forecast

    @staticmethod
    def _plain_trade_text(text: str) -> str:
        replacements = (
            ("No buy:", "Skip trade:"),
            ("No buy right now.", "Skip trade right now."),
            ("No final bet after", "Skip trade after"),
            ("No final bet.", "Skip trade."),
            ("do not buy now", "skip trade now"),
            ("Do not buy now", "Skip trade now"),
            ("model will not recommend a buy", "model recommends skipping this trade"),
        )
        cleaned = text
        for old, new in replacements:
            cleaned = cleaned.replace(old, new)
        return cleaned

    @staticmethod
    def _ladder_rows_around_price(rows: list[dict[str, Any]], current_price: float, radius: int = 4) -> list[dict[str, Any]]:
        if not rows:
            return []
        nearest_index = min(range(len(rows)), key=lambda idx: abs(float(rows[idx].get("strike") or 0) - current_price))
        start = max(0, nearest_index - radius)
        end = min(len(rows), nearest_index + radius + 1)
        return [dict(row) for row in rows[start:end]]

    def _annotate_ladder_rows(self, rows: list[dict[str, Any]], current_price: float | None) -> list[dict[str, Any]]:
        if not rows:
            return []
        nearest_ticker = ""
        if current_price and current_price > 0:
            nearest = min(
                rows,
                key=lambda item: abs(float(item.get("strike") or 0) - current_price),
            )
            nearest_ticker = str(nearest.get("ticker") or "")
        annotated = []
        for item in rows:
            row = dict(item)
            strike = self._float(row.get("strike"))
            if current_price and current_price > 0 and strike is not None:
                row["distanceToSpot"] = strike - current_price
                row["distanceToSpotPct"] = self._price_distance_pct(current_price, strike)
                row["isBelowSpot"] = strike < current_price
                row["isNearest"] = str(row.get("ticker") or "") == nearest_ticker
            policy = row.get("tradePolicy") if isinstance(row.get("tradePolicy"), dict) else {}
            trust = policy.get("modelTrust") if isinstance(policy.get("modelTrust"), dict) else {}
            agreement = policy.get("signalAgreement") if isinstance(policy.get("signalAgreement"), dict) else {}
            if not agreement and isinstance(row.get("signalAgreement"), dict):
                agreement = row.get("signalAgreement") or {}
            edge = self._float(row.get("edge"))
            min_edge = self._float(policy.get("minRequiredEdge"))
            side = str(row.get("side") or "").upper()
            action = str(row.get("action") or "").upper()
            pass_watch = bool(agreement.get("pass_watch"))
            pass_buy = bool(agreement.get("pass_buy"))
            trusted_buy = action == "BET" and bool(policy.get("allowed", True)) and pass_buy
            clears_edge = edge is not None and min_edge is not None and edge >= min_edge and pass_watch
            positive_edge = edge is not None and edge > 0
            if trusted_buy:
                status = "trusted_buy"
                label = f"BUY {side}".strip()
            elif clears_edge:
                status = "watch_only"
                label = f"WATCH {side}".strip()
            elif positive_edge:
                status = "wait_for_price"
                label = f"WAIT {side}".strip()
            else:
                status = "skip"
                label = "SKIP TRADE"
            row.update({
                "trustedBuy": trusted_buy,
                "valueCandidate": clears_edge,
                "positiveEdgeCandidate": positive_edge,
                "candidateStatus": status,
                "candidateLabel": label,
                "trustStatus": trust.get("status") or ("trusted" if trusted_buy else "blocked" if policy.get("blockers") else "collecting"),
                "minRequiredEdge": min_edge,
                "candidateScore": self._ladder_candidate_score(row),
            })
            annotated.append(row)
        ranked_ids = {
            str(row.get("ticker") or ""): index + 1
            for index, row in enumerate(self._rank_ladder_candidates(annotated))
        }
        for row in annotated:
            row["candidateRank"] = ranked_ids.get(str(row.get("ticker") or ""))
        return annotated

    def _rank_ladder_candidates(self, rows: list[dict[str, Any]], limit: int = 9) -> list[dict[str, Any]]:
        if not rows:
            return []
        ranked = sorted(
            (dict(row) for row in rows),
            key=lambda row: self._ladder_candidate_score(row),
            reverse=True,
        )
        for index, row in enumerate(ranked[:limit]):
            row["candidateRank"] = index + 1
        return ranked[:limit]

    def _ladder_candidate_score(self, row: dict[str, Any]) -> float:
        edge = self._float(row.get("edge"))
        min_edge = self._float(row.get("minRequiredEdge"))
        if min_edge is None:
            policy = row.get("tradePolicy") if isinstance(row.get("tradePolicy"), dict) else {}
            min_edge = self._float(policy.get("minRequiredEdge")) or 0.0
        distance = abs(self._float(row.get("distanceToSpotPct")) or 0.0)
        score = (edge if edge is not None else -1.0) - (distance * 0.01)
        if row.get("candidateStatus") == "trusted_buy" or row.get("trustedBuy"):
            score += 2.0
        elif edge is not None and edge >= min_edge:
            score += 1.0
        elif edge is not None and edge > 0:
            score += 0.35
        if row.get("isNearest"):
            score += 0.05
        return score

    @staticmethod
    def _ladder_candidate_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
        if not rows:
            return {
                "nearbyCount": 0,
                "trustedBuyCount": 0,
                "watchOnlyCount": 0,
                "positiveEdgeCount": 0,
            }
        trusted = [row for row in rows if row.get("candidateStatus") == "trusted_buy"]
        watch = [row for row in rows if row.get("candidateStatus") == "watch_only"]
        positive = [row for row in rows if row.get("positiveEdgeCandidate")]
        return {
            "nearbyCount": len(rows),
            "trustedBuyCount": len(trusted),
            "watchOnlyCount": len(watch),
            "positiveEdgeCount": len(positive),
        }

    def _with_strike_ladder(self, forecast: dict[str, Any], btc_price: dict[str, Any]) -> dict[str, Any]:
        contract = forecast.get("contract") or {}
        ladder_contracts = contract.get("ladderContracts") or []
        if not ladder_contracts:
            return forecast
        model_yes = ((forecast.get("contractPricing") or {}).get("modelProbabilityBeforeStrikePricing"))
        if model_yes is None:
            model_yes = forecast.get("rawYesProbability", forecast.get("yesProbability", 0.5))
        btc_indicators = forecast.get("btcIndicators") or self._btc_indicator_snapshot()
        rows = []
        priced_by_ticker: dict[str, dict[str, Any]] = {}
        for ladder_contract in ladder_contracts:
            temp_forecast = dict(forecast)
            temp_forecast.update({
                "contract": ladder_contract,
                "yesProbability": model_yes,
                "noProbability": 1.0 - float(model_yes or 0.5),
                "predictedYes": model_yes,
                "currentYes": model_yes,
            })
            priced = self._price_contract_forecast(temp_forecast, btc_price, btc_indicators)
            signal = self._bet_signal(priced)
            priced["betSignal"] = signal
            priced_by_ticker[str(ladder_contract.get("ticker") or "")] = priced
            rows.append({
                "ticker": ladder_contract.get("ticker", ""),
                "strike": ladder_contract.get("strike"),
                "strikeLabel": ladder_contract.get("strikeLabel", ""),
                "yesProbability": priced.get("yesProbability"),
                "noProbability": priced.get("noProbability"),
                "yesAsk": ladder_contract.get("yesAsk"),
                "noAsk": ladder_contract.get("noAsk"),
                "yesBid": ladder_contract.get("yesBid"),
                "noBid": ladder_contract.get("noBid"),
                "lastPrice": ladder_contract.get("lastPrice"),
                "minutesToClose": (priced.get("contractPricing") or {}).get("minutesToClose"),
                "projectedClosePrice": priced.get("projectedClosePrice"),
                "projectedCloseLow": priced.get("projectedCloseLow"),
                "projectedCloseHigh": priced.get("projectedCloseHigh"),
                "action": signal.get("action", ""),
                "side": signal.get("side", ""),
                "edge": signal.get("edge"),
                "grossEdge": signal.get("grossEdge"),
                "feeAdjustedEdge": signal.get("feeAdjustedEdge"),
                "fee": signal.get("fee"),
                "fairPrice": signal.get("fairPrice"),
                "ask": signal.get("ask"),
                "tradePolicy": signal.get("tradePolicy"),
                "tradePlan": signal.get("tradePlan"),
                "signalAgreement": signal.get("signalAgreement"),
                "reason": signal.get("reason", ""),
            })
        rows = [row for row in rows if row.get("strike") is not None]
        rows.sort(key=lambda row: float(row.get("strike") or 0))
        current_price = self._float(btc_price.get("usd")) or self._float(forecast.get("currentPrice"))
        around = self._annotate_ladder_rows(
            self._ladder_rows_around_price(rows, current_price, radius=4) if current_price else rows[:9],
            current_price,
        )
        candidates = self._rank_ladder_candidates(around)
        summary = self._ladder_candidate_summary(around)
        best_bet = self._best_ladder_row(around, "BET")
        best_no_buy = self._best_ladder_row(around, "PASS")
        next_forecast = dict(forecast)
        next_forecast["strikeLadder"] = rows
        next_forecast["strikeLadderAroundSpot"] = around
        next_forecast["strikeLadderCandidates"] = candidates
        next_forecast["strikeLadderSummary"] = summary
        next_forecast["strikeLadderBest"] = best_bet or best_no_buy
        selected = best_bet or best_no_buy
        if selected:
            selected_contract = next(
                (item for item in ladder_contracts if item.get("ticker") == selected.get("ticker")),
                None,
            )
            if selected_contract:
                next_forecast["selectedContract"] = selected_contract
                next_forecast["selectedStrikeLabel"] = selected_contract.get("strikeLabel")
                next_forecast["selectedStrike"] = selected_contract.get("strike")
                selected_priced = priced_by_ticker.get(str(selected_contract.get("ticker") or ""))
                if selected_priced:
                    next_forecast["professionalPrediction"] = selected_priced.get("professionalPrediction")
                    next_forecast["contractPricing"] = selected_priced.get("contractPricing", next_forecast.get("contractPricing"))
            selected_yes = self._float(selected.get("yesProbability"))
            selected_no = self._float(selected.get("noProbability"))
            if selected_yes is not None and selected_no is not None:
                event_outcome = dict(next_forecast.get("eventOutcome") or {})
                event_outcome.update(self._event_outcome_from_yes(selected_yes))
                next_forecast.update({
                    "yesProbability": selected_yes,
                    "noProbability": selected_no,
                    "predictedYes": selected_yes,
                    "currentYes": selected_yes,
                    "direction": "up" if selected_yes >= 0.56 else "down" if selected_yes <= 0.44 else "flat",
                    "targetPrice": selected.get("strike") or next_forecast.get("targetPrice"),
                    "expectedMove": (
                        0.0 if not next_forecast.get("currentPrice") or not selected.get("strike")
                        else (float(selected.get("strike")) - float(next_forecast.get("currentPrice"))) / float(next_forecast.get("currentPrice"))
                    ),
                    "projectedClosePrice": selected.get("projectedClosePrice") or next_forecast.get("projectedClosePrice"),
                    "projectedCloseLow": selected.get("projectedCloseLow") or next_forecast.get("projectedCloseLow"),
                    "projectedCloseHigh": selected.get("projectedCloseHigh") or next_forecast.get("projectedCloseHigh"),
                    "eventOutcome": event_outcome,
                })
        if best_bet:
            plan = best_bet.get("tradePlan") or self._trade_plan(
                "BET",
                str(best_bet.get("side") or ""),
                float(best_bet.get("fairPrice") or 0.5),
                self._float(best_bet.get("ask")),
                None,
                max(0.0, float(self.settings.event_fee_dollars or 0.0)),
                0.04,
            )
            next_forecast["betSignal"] = {
                "action": "BET",
                "side": best_bet.get("side"),
                "decisionLabel": f"BUY {best_bet.get('side')}",
                "probability": best_bet.get("fairPrice"),
                "ask": best_bet.get("ask"),
                "edge": best_bet.get("edge"),
                "grossEdge": best_bet.get("grossEdge"),
                "feeAdjustedEdge": best_bet.get("feeAdjustedEdge"),
                "fee": best_bet.get("fee"),
                "fairPrice": best_bet.get("fairPrice"),
                "ticker": best_bet.get("ticker"),
                "strike": best_bet.get("strike"),
                "strikeLabel": best_bet.get("strikeLabel"),
                "tradePolicy": best_bet.get("tradePolicy"),
                "tradePlan": plan,
                "reason": (
                    f"Best 60m ladder buy is {best_bet.get('side')} on {best_bet.get('strikeLabel')}: "
                    f"fair {float(best_bet.get('fairPrice') or 0) * 100:.1f}% vs ask {float(best_bet.get('ask') or 0) * 100:.0f}¢, "
                    f"fee-adjusted edge {self._fmt_signed_pct(best_bet.get('edge'))} after the "
                    f"{float(best_bet.get('fee') or self.settings.event_fee_dollars or 0) * 100:.0f}¢ transaction fee."
                ),
            }
        elif best_no_buy:
            next_forecast["betSignal"] = {
                **(next_forecast.get("betSignal") or {}),
                "action": "PASS",
                "side": best_no_buy.get("side"),
                "decisionLabel": "SKIP TRADE",
                "probability": best_no_buy.get("fairPrice"),
                "ask": best_no_buy.get("ask"),
                "edge": best_no_buy.get("edge"),
                "grossEdge": best_no_buy.get("grossEdge"),
                "feeAdjustedEdge": best_no_buy.get("feeAdjustedEdge"),
                "fee": best_no_buy.get("fee"),
                "fairPrice": best_no_buy.get("fairPrice"),
                "ticker": best_no_buy.get("ticker"),
                "strike": best_no_buy.get("strike"),
                "strikeLabel": best_no_buy.get("strikeLabel"),
                "tradePolicy": best_no_buy.get("tradePolicy"),
                "tradePlan": best_no_buy.get("tradePlan"),
                "reason": best_no_buy.get("reason") or "No 60m ladder strike clears fee-adjusted buy rules.",
            }
        return next_forecast

    @staticmethod
    def _best_ladder_row(rows: list[dict[str, Any]], action: str) -> dict[str, Any] | None:
        candidates = [row for row in rows if row.get("action") == action and row.get("edge") is not None]
        if not candidates:
            return None
        return max(candidates, key=lambda row: float(row.get("edge") or -9.0))

    def _contract_for_horizon(self, horizon: int, target_price: float) -> dict[str, Any]:
        if horizon <= 15:
            return self._active_event_contract(
                series_ticker="KXBTC15M",
                contract_type="15-minute up/down",
                target_price=target_price,
                rule_summary="YES wins if BTC finishes at or above the 15-minute starting target.",
            )
        return self._active_event_contract(
            series_ticker="KXBTCD",
            contract_type="1-hour above strike",
            target_price=target_price,
            rule_summary="YES wins if BTC is above the shown strike at the event time.",
        )

    def _active_event_contract(self, series_ticker: str, contract_type: str, target_price: float, rule_summary: str) -> dict[str, Any]:
        try:
            event_ticker = self._current_event_ticker(series_ticker)
            detail = self.client.get_event(event_ticker)
            event = detail.get("event", {"event_ticker": event_ticker})
            if not detail.get("markets"):
                raise HttpError(f"No markets on {event_ticker}")
        except Exception:
            try:
                fallback = self._event_detail_with_markets(series_ticker)
                if not fallback:
                    raise HttpError(f"No {series_ticker} events found")
                event, detail = fallback
            except Exception as exc:  # noqa: BLE001
                return {
                    "available": False,
                    "contractType": contract_type,
                    "seriesTicker": series_ticker,
                    "ticker": "",
                    "strike": target_price,
                    "strikeLabel": f"Approx target ${target_price:,.0f}",
                    "ruleSummary": rule_summary,
                    "error": str(exc),
                }
        try:
            markets = [
                market for market in detail.get("markets", [])
                if self._market_matches_series(market, detail.get("event", event), series_ticker)
            ]
            if not markets:
                raise HttpError(f"No {series_ticker} markets found on {event['event_ticker']}")
            market = self._choose_contract_market(markets, target_price)
            if not market:
                raise HttpError(f"No market found for {event['event_ticker']}")
            strike = self._strike_from_market(market)
            title = str(detail.get("event", event).get("title") or event.get("title") or market.get("title") or "")
            sub_title = str(detail.get("event", event).get("sub_title") or event.get("sub_title") or "")
            return {
                "available": True,
                "contractType": contract_type,
                "seriesTicker": series_ticker,
                "eventTicker": market.get("event_ticker") or event.get("event_ticker"),
                "ticker": market.get("ticker", ""),
                "title": title,
                "subtitle": market.get("yes_sub_title") or market.get("subtitle") or market.get("no_sub_title") or sub_title,
                "eventWindow": sub_title,
                "strike": strike,
                "strikeLabel": self._strike_label(market, strike),
                "closeTime": market.get("close_time") or event.get("strike_date") or "",
                "status": market.get("status", ""),
                "yesBid": self._float(market.get("yes_bid_dollars")),
                "yesAsk": self._float(market.get("yes_ask_dollars")),
                "noBid": self._float(market.get("no_bid_dollars")),
                "noAsk": self._float(market.get("no_ask_dollars")),
                "lastPrice": self._float(market.get("last_price_dollars")),
                "ruleSummary": rule_summary,
                "ladderContracts": self._ladder_contracts(markets, event, contract_type, rule_summary) if series_ticker == "KXBTCD" else [],
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "contractType": contract_type,
                "seriesTicker": series_ticker,
                "ticker": "",
                "strike": target_price,
                "strikeLabel": f"Approx target ${target_price:,.0f}",
                "ruleSummary": rule_summary,
                "error": str(exc),
            }

    def _event_detail_with_markets(self, series_ticker: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        events = self.client.list_events(series_ticker=series_ticker, limit=200).get("events", [])
        now = time.time()
        scored = []
        for event in events:
            strike_ts = self._parse_ts(event.get("strike_date"))
            if not strike_ts:
                continue
            delta = strike_ts - now
            if delta < -300:
                continue
            scored.append((abs(delta), event))
        scored.sort(key=lambda item: item[0])
        for _, event in scored[:30]:
            try:
                detail = self.client.get_event(str(event.get("event_ticker", "")))
            except Exception:
                continue
            markets = [
                market for market in detail.get("markets", [])
                if self._market_matches_series(market, detail.get("event", event), series_ticker)
            ]
            if markets:
                detail = dict(detail)
                detail["markets"] = markets
                return event, detail
        return None

    @staticmethod
    def _market_matches_series(market: dict[str, Any], event: dict[str, Any], series_ticker: str) -> bool:
        expected = series_ticker.upper()
        event_series = str(event.get("series_ticker") or "").upper()
        event_ticker = str(market.get("event_ticker") or event.get("event_ticker") or "").upper()
        ticker = str(market.get("ticker") or "").upper()
        return event_series == expected or event_ticker.startswith(expected) or ticker.startswith(expected)

    def _current_event_ticker(self, series_ticker: str) -> str:
        now_et = datetime.now(ZoneInfo("America/New_York"))
        if series_ticker == "KXBTC15M":
            close_et = self._ceil_dt(now_et, minutes=15)
            return f"KXBTC15M-{self._ticker_date(close_et)}{close_et:%H%M}"
        if series_ticker in {"KXBTCD", "KXBTC"}:
            close_et = self._ceil_dt(now_et, minutes=60)
            return f"{series_ticker}-{self._ticker_date(close_et)}{close_et:%H}"
        raise HttpError(f"Unsupported event series {series_ticker}")

    def _ceil_dt(self, value: datetime, minutes: int) -> datetime:
        discard = timedelta(minutes=value.minute % minutes, seconds=value.second, microseconds=value.microsecond)
        value = value - discard
        if discard:
            value = value + timedelta(minutes=minutes)
        return value

    @staticmethod
    def _ticker_date(value: datetime) -> str:
        return f"{value:%y}{value:%b}".upper() + f"{value:%d}"

    def _choose_event(self, events: list[dict[str, Any]]) -> dict[str, Any] | None:
        now = time.time()
        scored = []
        for event in events:
            strike_ts = self._parse_ts(event.get("strike_date"))
            if not strike_ts:
                continue
            delta = strike_ts - now
            active_bonus = 0.0 if delta >= -600 else -10_000.0
            scored.append((active_bonus - abs(delta), event))
        if not scored:
            return events[0] if events else None
        scored.sort(key=lambda item: item[0], reverse=True)
        return scored[0][1]

    def _choose_contract_market(self, markets: list[dict[str, Any]], target_price: float) -> dict[str, Any] | None:
        if not markets:
            return None
        active = [m for m in markets if str(m.get("status", "")).lower() in {"active", "open", "initialized"}] or markets
        if len(active) == 1:
            return active[0]
        target = target_price or self._strike_from_market(active[0]) or 0.0
        def score(market: dict[str, Any]) -> tuple[float, float]:
            strike = self._strike_from_market(market)
            distance = abs((strike or target) - target)
            volume = self._float(market.get("volume_fp")) or 0.0
            open_interest = self._float(market.get("open_interest_fp")) or 0.0
            return (distance, -(volume + open_interest / 10.0))
        return sorted(active, key=score)[0]

    def _ladder_contracts(
        self,
        markets: list[dict[str, Any]],
        event: dict[str, Any],
        contract_type: str,
        rule_summary: str,
    ) -> list[dict[str, Any]]:
        active = [m for m in markets if str(m.get("status", "")).lower() in {"active", "open", "initialized"}] or markets
        contracts = []
        for market in active:
            strike = self._strike_from_market(market)
            if strike is None:
                continue
            contracts.append({
                "available": True,
                "contractType": contract_type,
                "seriesTicker": "KXBTCD",
                "eventTicker": market.get("event_ticker") or event.get("event_ticker"),
                "ticker": market.get("ticker", ""),
                "title": market.get("title") or event.get("title") or "",
                "subtitle": market.get("yes_sub_title") or market.get("subtitle") or market.get("no_sub_title") or "",
                "eventWindow": event.get("sub_title", ""),
                "strike": strike,
                "strikeLabel": self._strike_label(market, strike),
                "closeTime": market.get("close_time") or event.get("strike_date") or "",
                "status": market.get("status", ""),
                "yesBid": self._float(market.get("yes_bid_dollars")),
                "yesAsk": self._float(market.get("yes_ask_dollars")),
                "noBid": self._float(market.get("no_bid_dollars")),
                "noAsk": self._float(market.get("no_ask_dollars")),
                "lastPrice": self._float(market.get("last_price_dollars")),
                "ruleSummary": rule_summary,
            })
        contracts.sort(key=lambda contract: float(contract.get("strike") or 0))
        return contracts

    def _minutes_to_close(self, contract: dict[str, Any], fallback_minutes: int) -> float:
        close_ts = self._parse_ts(contract.get("closeTime"))
        if not close_ts:
            return float(max(1, fallback_minutes))
        return max(1.0, (close_ts - time.time()) / 60.0)

    def _strike_probability(self, current_price: float, strike: float, minutes_to_close: float) -> tuple[float, dict[str, Any]]:
        vol_data = self._btc_volatility()
        hourly_vol = max(0.0005, float(vol_data.get("hourlyVolatility") or 0.0045))
        sigma = hourly_vol * math.sqrt(max(minutes_to_close, 1.0) / 60.0)
        if sigma <= 0:
            return (1.0 if current_price >= strike else 0.0), vol_data
        distance = math.log(max(strike, 1.0) / max(current_price, 1.0))
        probability = 1.0 - self._normal_cdf(distance / sigma)
        return self._clamp(probability, 0.01, 0.99), vol_data

    def _price_action_contract_probability(
        self,
        price_action: dict[str, Any],
        current_price: float,
        strike: float,
        horizon_minutes: int,
        minutes_to_close: float,
        vol_data: dict[str, Any],
    ) -> dict[str, Any]:
        if not price_action.get("available"):
            return {"available": False, "yesProbability": None}
        horizons = price_action.get("horizons") or {}
        profile = horizons.get(str(horizon_minutes)) or horizons.get("15" if horizon_minutes <= 15 else "60") or {}
        expected_return = self._float(profile.get("expectedReturn"))
        sigma = self._float(profile.get("sigma"))
        if expected_return is None:
            return {"available": False, "yesProbability": None}
        if sigma is None:
            hourly_vol = max(0.0005, float(vol_data.get("hourlyVolatility") or 0.0045))
            sigma = hourly_vol * math.sqrt(max(minutes_to_close, 1.0) / 60.0)
        time_ratio = self._clamp(minutes_to_close / max(1.0, float(horizon_minutes or 15)), 0.15, 1.25)
        expected_return *= time_ratio
        sigma = max(0.0008, sigma * math.sqrt(time_ratio))
        distance = math.log(max(strike, 1.0) / max(current_price, 1.0))
        probability = 1.0 - self._normal_cdf((distance - expected_return) / sigma)
        return {
            "available": True,
            "yesProbability": self._clamp(probability, 0.01, 0.99),
            "expectedReturn": expected_return,
            "sigma": sigma,
            "score": profile.get("score"),
            "upProbability": profile.get("upProbability"),
        }

    def _weighted_probability(self, components: list[tuple[str, float, float | None]]) -> tuple[float, dict[str, float]]:
        valid = [
            (name, max(0.0, float(weight)), self._clamp(float(probability), 0.01, 0.99))
            for name, weight, probability in components
            if probability is not None and weight > 0
        ]
        total = sum(weight for _, weight, _ in valid)
        if total <= 0:
            return 0.5, {}
        weights = {name: round(weight / total, 3) for name, weight, _ in valid}
        blended = sum((weight / total) * probability for _, weight, probability in valid)
        return blended, weights

    @staticmethod
    def get_blend_weights(horizon: str, yes_ask: float, price_distance_pct: float) -> dict[str, float]:
        abs_dist = abs(float(price_distance_pct or 0.0))
        yes_ask = max(0.0, min(1.0, float(yes_ask or 0.5)))
        if str(horizon).lower().startswith("15"):
            if abs_dist < 0.05:
                return {"strike_distance": 0.15, "kalshi_mid": 0.35, "rule_baseline": 0.14, "price_action": 0.22, "history_ml": 0.14}
            if yes_ask > 0.80:
                return {"strike_distance": 0.18, "kalshi_mid": 0.38, "rule_baseline": 0.12, "price_action": 0.18, "history_ml": 0.14}
            return {"strike_distance": 0.32, "kalshi_mid": 0.16, "rule_baseline": 0.14, "price_action": 0.24, "history_ml": 0.14}
        return {"strike_distance": 0.30, "kalshi_mid": 0.20, "rule_baseline": 0.14, "price_action": 0.22, "history_ml": 0.14}

    def compute_trade_entry_probability(
        self,
        posterior_yes: float,
        calibrated_yes: float,
        kalshi_yes_ask: float,
        kalshi_mid_yes: float,
    ) -> float:
        calibrated = self._clamp(float(calibrated_yes if calibrated_yes is not None else posterior_yes or 0.5), 0.01, 0.99)
        mid = self._clamp(float(kalshi_mid_yes if kalshi_mid_yes is not None else calibrated), 0.01, 0.99)
        ask = self._clamp(float(kalshi_yes_ask if kalshi_yes_ask is not None else mid), 0.01, 0.99)
        probability = calibrated
        if ask > 0.90:
            probability = 0.35 * calibrated + 0.65 * mid
        elif ask > 0.80:
            probability = 0.55 * calibrated + 0.45 * mid
        elif ask > 0.65:
            probability = 0.75 * calibrated + 0.25 * mid
        elif ask < 0.10:
            probability = 1.0 - (0.35 * (1.0 - calibrated) + 0.65 * (1.0 - mid))
        elif ask < 0.20:
            probability = 1.0 - (0.55 * (1.0 - calibrated) + 0.45 * (1.0 - mid))
        elif ask < 0.35:
            probability = 1.0 - (0.75 * (1.0 - calibrated) + 0.25 * (1.0 - mid))
        return self._clamp(probability, 0.01, 0.99)

    @staticmethod
    def fee_adjusted_edge(trade_yes_prob: float, yes_ask: float | None, no_ask: float | None, fee: float = 0.02, side: str = "YES") -> float | None:
        try:
            probability = max(0.01, min(0.99, float(trade_yes_prob)))
            fee = max(0.0, float(fee or 0.0))
            if str(side or "").upper() == "YES":
                if yes_ask is None:
                    return None
                return probability - float(yes_ask) - fee
            if no_ask is None:
                return None
            return (1.0 - probability) - float(no_ask) - fee
        except Exception:  # noqa: BLE001
            return None

    def check_signal_agreement(
        self,
        posterior_yes: float | None,
        calibrated_yes: float | None,
        rule_yes: float | None,
        session_hour_yes: float | None,
        price_action_yes: float | None,
        historical_yes: float | None = None,
        tolerance_pct: float = 10.0,
    ) -> dict[str, Any]:
        signals = {
            "posterior": self._signal_probability_pct(posterior_yes),
            "calibrated": self._signal_probability_pct(calibrated_yes),
            "rule": self._signal_probability_pct(rule_yes),
            "session_hour": self._signal_probability_pct(session_hour_yes),
            "price_action": self._signal_probability_pct(price_action_yes),
            "historical_backfill": self._signal_probability_pct(historical_yes),
        }
        active = {key: value for key, value in signals.items() if value is not None}
        if len(active) < 2:
            return {"agreed": 0, "required": 3, "total": len(active), "direction": "SPLIT", "agreement_score": 0.0, "pass_watch": False, "pass_buy": False, "signals": active}
        threshold = max(0.0, float(tolerance_pct or 10.0)) / 2.0
        yes_side = [key for key, value in active.items() if value > 50.0 + threshold]
        no_side = [key for key, value in active.items() if value < 50.0 - threshold]
        if len(yes_side) >= 3 and not no_side:
            direction = "YES"
            agreed = len(yes_side)
        elif len(no_side) >= 3 and not yes_side:
            direction = "NO"
            agreed = len(no_side)
        else:
            direction = "SPLIT"
            agreed = 0
        score = agreed / max(1, len(active))
        return {
            "agreed": agreed,
            "required": 3,
            "total": len(active),
            "direction": direction,
            "agreement_score": round(score, 3),
            "pass_watch": agreed >= 3 and direction != "SPLIT",
            "pass_buy": agreed >= 4 and direction != "SPLIT",
            "signals": active,
        }

    @staticmethod
    def _signal_probability_pct(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if number <= 1.0:
            number *= 100.0
        if not math.isfinite(number):
            return None
        return max(0.0, min(100.0, number))

    def _rule_based_probability(
        self,
        price_distance_pct: float,
        order_book_imbalance: float,
        microstructure: dict[str, Any],
        vol_data: dict[str, Any],
        horizon_minutes: int,
        anomaly_guard: dict[str, Any] | None = None,
    ) -> float | None:
        if (anomaly_guard or {}).get("detected"):
            return None
        volume_spike = microstructure.get("volumeSpike") if isinstance(microstructure.get("volumeSpike"), dict) else {}
        if volume_spike.get("label") == "spike":
            return None
        hourly_vol = self._float(vol_data.get("hourlyVolatility")) or 0.0
        vol_scale = 0.50 if hourly_vol >= 0.015 else 0.75 if hourly_vol >= 0.009 else 1.0
        if horizon_minutes <= 15:
            distance_scale = 0.35
        else:
            distance_scale = 0.75
        distance_effect = -self._clamp(price_distance_pct / distance_scale, -1.0, 1.0) * 0.12
        book_effect = self._clamp(order_book_imbalance, -1.0, 1.0) * 0.05
        trade_flow = microstructure.get("tradeFlow") if isinstance(microstructure.get("tradeFlow"), dict) else {}
        trade_effect = self._clamp(self._float(trade_flow.get("imbalance")) or 0.0, -1.0, 1.0) * 0.04
        vwap = self._float(microstructure.get("vwapDeviationPct")) or 0.0
        vwap_effect = self._clamp(vwap / 0.25, -1.0, 1.0) * 0.03
        bollinger = self._float(microstructure.get("bollingerB"))
        bollinger_effect = 0.0 if bollinger is None else self._clamp((0.5 - bollinger) / 0.5, -1.0, 1.0) * 0.025
        probability = 0.50 + vol_scale * (distance_effect + book_effect + trade_effect + vwap_effect + bollinger_effect)
        return self._clamp(probability, 0.05, 0.95)

    def _market_mid(self, contract: dict[str, Any]) -> float | None:
        bid = self._float(contract.get("yesBid"))
        ask = self._float(contract.get("yesAsk"))
        values = [value for value in (bid, ask, self._float(contract.get("lastPrice"))) if value is not None and value > 0]
        if bid is not None and ask is not None and bid > 0 and ask > 0:
            return self._clamp((bid + ask) / 2.0, 0.01, 0.99)
        if values:
            return self._clamp(sum(values) / len(values), 0.01, 0.99)
        return None

    def _projected_close(
        self,
        current_price: float,
        minutes_to_close: float,
        yes_probability: float,
        vol_data: dict[str, Any],
        price_action: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        hourly_vol = max(0.0005, float(vol_data.get("hourlyVolatility") or 0.0045))
        time_scale = math.sqrt(max(minutes_to_close, 1.0) / 60.0)
        one_sigma = max(1.0, current_price * hourly_vol * time_scale)
        expected_return = self._float((price_action or {}).get("expectedReturn"))
        if expected_return is None:
            directional_bias = (self._clamp(yes_probability, 0.01, 0.99) - 0.5) * 2.0
            projected = max(1.0, current_price + directional_bias * one_sigma)
            source = vol_data.get("source", "volatility-model")
        else:
            sigma_return = self._float((price_action or {}).get("sigma"))
            sigma_price = max(one_sigma, current_price * max(0.0008, sigma_return or 0.0))
            directional_bias = (self._clamp(yes_probability, 0.01, 0.99) - 0.5) * 0.35
            projected = max(1.0, current_price * math.exp(expected_return) + directional_bias * sigma_price)
            one_sigma = sigma_price
            source = "local-tick-price-action"
        return {
            "price": round(projected, 2),
            "low": round(max(1.0, projected - one_sigma), 2),
            "high": round(projected + one_sigma, 2),
            "oneSigmaMove": round(one_sigma, 2),
            "minutesToClose": round(minutes_to_close, 2),
            "source": source,
        }

    def _btc_volatility(self) -> dict[str, Any]:
        cached = self._cache.get("btc_volatility")
        if cached and time.time() - cached["created"] < 6 * 60 * 60:
            return cached["payload"]
        file_payload = self._load_json_file(self.vol_file)
        if file_payload and time.time() - int(file_payload.get("updatedAt") or 0) < 6 * 60 * 60:
            self._cache["btc_volatility"] = {"created": time.time(), "payload": file_payload}
            return file_payload
        try:
            payload = self._fetch_btc_volatility()
        except Exception as exc:  # noqa: BLE001
            payload = file_payload or {
                "hourlyVolatility": 0.0045,
                "samples": 0,
                "source": f"fallback: {exc}",
                "updatedAt": int(time.time()),
            }
        self._save_json_file(self.vol_file, payload)
        self._cache["btc_volatility"] = {"created": time.time(), "payload": payload}
        return payload

    def _fetch_btc_volatility(self) -> dict[str, Any]:
        end_dt = datetime.now(timezone.utc)
        start_dt = end_dt - timedelta(days=self.settings.lookback_days)
        cursor = start_dt
        candles: dict[int, float] = {}
        while cursor < end_dt:
            chunk_end = min(cursor + timedelta(hours=250), end_dt)
            data = get_json("https://api.exchange.coinbase.com/products/BTC-USD/candles", {
                "granularity": 3600,
                "start": cursor.isoformat(),
                "end": chunk_end.isoformat(),
            }, timeout=10.0)
            for row in data if isinstance(data, list) else []:
                if len(row) >= 5:
                    candles[int(row[0])] = float(row[4])
            cursor = chunk_end
        ordered = [price for _, price in sorted(candles.items()) if price > 0]
        returns = [math.log(ordered[i] / ordered[i - 1]) for i in range(1, len(ordered)) if ordered[i - 1] > 0]
        if len(returns) < 24:
            raise HttpError("Not enough Coinbase candles for volatility")
        mean = sum(returns) / len(returns)
        variance = sum((value - mean) ** 2 for value in returns) / max(1, len(returns) - 1)
        hourly_vol = self._clamp(math.sqrt(variance), 0.0008, 0.03)
        return {
            "hourlyVolatility": hourly_vol,
            "samples": len(returns),
            "lookbackDays": self.settings.lookback_days,
            "source": "coinbase-hourly-close",
            "updatedAt": int(time.time()),
        }

    def _bet_signal(self, forecast: dict[str, Any]) -> dict[str, Any]:
        outcome = forecast.get("eventOutcome") or {}
        posterior_yes = self._clamp(float(outcome.get("yesProbability", forecast.get("yesProbability", 0.5)) or 0.5), 0.01, 0.99)
        pricing = forecast.get("contractPricing") if isinstance(forecast.get("contractPricing"), dict) else {}
        professional = forecast.get("professionalPrediction") if isinstance(forecast.get("professionalPrediction"), dict) else {}
        calibrated_yes = self._float(pricing.get("calibratedProbability"))
        if calibrated_yes is None:
            calibrated_yes = self._float(professional.get("calibratedPrediction"))
        if calibrated_yes is None:
            calibrated_yes = self._float(outcome.get("calibratedProbability"))
        if calibrated_yes is None:
            calibrated_yes = posterior_yes
        calibrated_yes = self._clamp(calibrated_yes, 0.01, 0.99)
        contract = forecast.get("contract") or {}
        horizon = int(forecast.get("horizonMinutes") or 0)
        if not contract.get("available"):
            return {
                "action": "WAIT",
                "side": "NONE",
                "decisionLabel": "SKIP TRADE",
                "reason": "No active Kalshi contract was found for this horizon.",
            }
        yes_ask = self._tradable_ask(contract.get("yesAsk"))
        no_ask = self._tradable_ask(contract.get("noAsk"))
        fee = max(0.0, float(self.settings.event_fee_dollars or 0.0))
        market_mid_yes = self._float(pricing.get("marketMidProbability"))
        if market_mid_yes is None:
            market_mid_yes = self._market_mid(contract)
        if market_mid_yes is None:
            market_mid_yes = posterior_yes
        yes_ask_for_entry = yes_ask if yes_ask is not None else market_mid_yes
        trade_yes = self.compute_trade_entry_probability(posterior_yes, calibrated_yes, yes_ask_for_entry, market_mid_yes)
        trade_no = 1.0 - trade_yes
        yes_gross_edge = None if yes_ask is None else trade_yes - yes_ask
        no_gross_edge = None if no_ask is None else trade_no - no_ask
        yes_edge = self.fee_adjusted_edge(trade_yes, yes_ask, no_ask, fee, "YES")
        no_edge = self.fee_adjusted_edge(trade_yes, yes_ask, no_ask, fee, "NO")
        historical_feature_model = (
            pricing.get("historicalFeatureModel")
            if isinstance(pricing.get("historicalFeatureModel"), dict)
            else outcome.get("historicalFeatureModel")
            if isinstance(outcome.get("historicalFeatureModel"), dict)
            else forecast.get("historicalFeatureModel")
            if isinstance(forecast.get("historicalFeatureModel"), dict)
            else {}
        )
        historical_backfill = (
            pricing.get("historicalBackfillPrior")
            if isinstance(pricing.get("historicalBackfillPrior"), dict)
            else outcome.get("historicalBackfillPrior")
            if isinstance(outcome.get("historicalBackfillPrior"), dict)
            else forecast.get("historicalBackfillPrior")
            if isinstance(forecast.get("historicalBackfillPrior"), dict)
            else {}
        )
        historical_signal_yes = (
            self._float(historical_feature_model.get("yesProbability"))
            if historical_feature_model.get("available")
            else self._float(historical_backfill.get("yesRate"))
        )
        agreement = self.check_signal_agreement(
            posterior_yes,
            calibrated_yes,
            pricing.get("ruleBasedProbability") if pricing.get("ruleBasedProbability") is not None else outcome.get("ruleBasedProbability"),
            (pricing.get("sessionHourRate") or outcome.get("sessionHourRate") or {}).get("yesRate") if isinstance(pricing.get("sessionHourRate") or outcome.get("sessionHourRate"), dict) else None,
            pricing.get("priceActionProbability") if pricing.get("priceActionProbability") is not None else outcome.get("priceActionProbability"),
            historical_signal_yes,
        )
        candidates = [
            {
                "side": "YES",
                "probability": trade_yes,
                "ask": yes_ask,
                "edge": yes_edge,
                "grossEdge": yes_gross_edge,
            },
            {
                "side": "NO",
                "probability": trade_no,
                "ask": no_ask,
                "edge": no_edge,
                "grossEdge": no_gross_edge,
            },
        ]
        predicted_side = "YES" if posterior_yes >= 0.5 else "NO"
        priced = [candidate for candidate in candidates if candidate["edge"] is not None]
        if not priced:
            best = max(candidates, key=lambda item: item["probability"])
            policy = self._trade_quality_policy(forecast, best, predicted_side, fee)
            policy = self._policy_with_signal_agreement(policy, agreement, for_buy=False)
            min_edge = float(policy.get("minRequiredEdge") or (0.10 if horizon <= 15 else 0.08))
            best["maxEntryPrice"] = self._clamp(float(best["probability"]) - fee - min_edge, 0.01, 0.98)
            return {
                "action": "PASS",
                "side": best["side"],
                "probability": best["probability"],
                "eventProbability": posterior_yes if best["side"] == "YES" else 1.0 - posterior_yes,
                "calibratedProbability": calibrated_yes if best["side"] == "YES" else 1.0 - calibrated_yes,
                "tradeProbability": trade_yes if best["side"] == "YES" else trade_no,
                "fee": fee,
                "decisionLabel": "SKIP TRADE",
                "tradePolicy": policy,
                "signalAgreement": agreement,
                "reason": (
                    "Executable Kalshi ask prices are unavailable, below 1¢, or at 100¢, "
                    f"so the model recommends skipping this trade. {self._trade_policy_summary(policy)}"
                ),
                "tradePlan": self._trade_plan("PASS", best["side"], best["probability"], None, None, fee, min_edge),
            }
        best = max(priced, key=lambda item: item["edge"])
        other = next(item for item in candidates if item["side"] != best["side"])
        policy = self._trade_quality_policy(forecast, best, predicted_side, fee)
        policy = self._policy_with_signal_agreement(policy, agreement, for_buy=False)
        min_edge = float(policy.get("minRequiredEdge") or (0.10 if horizon <= 15 else 0.08))
        min_confidence = float(policy.get("minConfidenceMargin") or (0.12 if horizon <= 15 else 0.09))
        for candidate in candidates:
            candidate["maxEntryPrice"] = self._clamp(float(candidate["probability"]) - fee - min_edge, 0.01, 0.98)
        best = next(candidate for candidate in candidates if candidate["side"] == best["side"])
        other = next(item for item in candidates if item["side"] != best["side"])
        value_note = ""
        if best["side"] != predicted_side:
            value_note = f" {predicted_side} is more likely, but {best['side']} is underpriced."
        policy_summary = self._trade_policy_summary(policy)
        signal = {
            "side": best["side"],
            "probability": best["probability"],
            "eventProbability": posterior_yes if best["side"] == "YES" else 1.0 - posterior_yes,
            "calibratedProbability": calibrated_yes if best["side"] == "YES" else 1.0 - calibrated_yes,
            "tradeProbability": trade_yes if best["side"] == "YES" else trade_no,
            "ask": best["ask"],
            "edge": best["edge"],
            "grossEdge": best["grossEdge"],
            "feeAdjustedEdge": best["edge"],
            "yesEdge": yes_edge,
            "noEdge": no_edge,
            "yesGrossEdge": yes_gross_edge,
            "noGrossEdge": no_gross_edge,
            "fee": fee,
            "maxEntryPrice": best["maxEntryPrice"],
            "fairPrice": best["probability"],
            "oppositeSide": other["side"],
            "oppositeProbability": other["probability"],
            "minRequiredEdge": min_edge,
            "minConfidenceMargin": min_confidence,
            "tradePolicy": policy,
            "strike": contract.get("strike"),
            "strikeLabel": contract.get("strikeLabel"),
            "ticker": contract.get("ticker"),
            "signalAgreement": agreement,
            "posteriorYesProbability": posterior_yes,
            "calibratedYesProbability": calibrated_yes,
            "tradeYesProbability": trade_yes,
            "marketMidYesProbability": market_mid_yes,
        }
        probability_margin = abs(best["probability"] - 0.5)
        if probability_margin < min_confidence:
            signal.update({
                "action": "PASS",
                "decisionLabel": "SKIP TRADE",
                "reason": (
                    f"Best priced side is {best['side']}, but model confidence is only "
                    f"{probability_margin * 100:.1f}% away from 50/50; this trade needs "
                    f"{min_confidence * 100:.1f}%. Skip trade after the {fee * 100:.0f}¢ fee. {policy_summary}"
                ),
                "tradePlan": self._trade_plan("PASS", best["side"], best["probability"], best["ask"], best["maxEntryPrice"], fee, min_edge),
            })
            return signal
        if not agreement.get("pass_watch"):
            agreement_total = self._agreement_total(agreement)
            signal.update({
                "action": "PASS",
                "decisionLabel": "SKIP TRADE",
                "reason": (
                    f"Signal agreement is too low for a watch or buy call: "
                    f"{int(agreement.get('agreed') or 0)}/{agreement_total} agree ({agreement.get('direction')}). "
                    f"{policy_summary}"
                ),
                "tradePlan": self._trade_plan("PASS", best["side"], best["probability"], best["ask"], best["maxEntryPrice"], fee, min_edge),
            })
            return signal
        if policy.get("blockers"):
            signal.update({
                "action": "PASS",
                "decisionLabel": "SKIP TRADE",
                "reason": (
                    f"Best priced side is {best['side']}, but the trade gate blocked it: "
                    f"{'; '.join(str(item) for item in (policy.get('blockers') or [])[:3])}. {policy_summary}"
                ),
                "tradePlan": self._trade_plan("PASS", best["side"], best["probability"], best["ask"], best["maxEntryPrice"], fee, min_edge),
            })
            return signal
        if best["edge"] >= min_edge and best["side"] == predicted_side and policy.get("allowed") and agreement.get("pass_buy"):
            plan = self._trade_plan("BET", best["side"], best["probability"], best["ask"], best["maxEntryPrice"], fee, min_edge)
            signal.update({
                "action": "BET",
                "decisionLabel": f"BUY {best['side']}",
                "reason": (
                    f"After the {fee * 100:.0f}¢ fee, model fair value is {best['probability'] * 100:.1f}% "
                    f"vs ask {best['ask'] * 100:.0f}¢, giving {self._fmt_signed_pct(best['edge'])} edge.{value_note} "
                    f"{policy_summary}"
                ),
                "tradePlan": plan,
            })
            return signal
        if best["edge"] >= min_edge:
            agreement_total = self._agreement_total(agreement)
            signal.update({
                "action": "PASS",
                "decisionLabel": "SKIP TRADE",
                "valueOnly": True,
                "reason": (
                    f"Skip trade: {best['side']} is cheap after the {fee * 100:.0f}¢ transaction fee "
                    f"({best['probability'] * 100:.1f}% fair vs {best['ask'] * 100:.0f}¢ ask), " +
                    (
                        f"but the final event call is {predicted_side}. Only buy when the trade side matches the final event call. "
                        if best["side"] != predicted_side
                        else f"but only {int(agreement.get('agreed') or 0)}/{agreement_total} signals agree; BUY needs 4/{agreement_total}. "
                    ) +
                    f"{policy_summary}"
                ),
                "tradePlan": self._trade_plan("PASS", best["side"], best["probability"], best["ask"], best["maxEntryPrice"], fee, min_edge, value_only=True),
            })
            return signal
        signal.update({
            "action": "PASS",
            "decisionLabel": "SKIP TRADE",
            "reason": (
                f"Best priced side is {best['side']}, but Kalshi ask is {best['ask'] * 100:.0f}¢ plus "
                f"{fee * 100:.0f}¢ fee vs model fair {best['probability'] * 100:.1f}% "
                f"({self._fmt_signed_pct(best['edge'])} fee-adjusted edge). {policy_summary}"
            ),
            "tradePlan": self._trade_plan("PASS", best["side"], best["probability"], best["ask"], best["maxEntryPrice"], fee, min_edge),
        })
        return signal

    def _trade_plan(
        self,
        action: str,
        side: str,
        fair_price: float,
        ask: float | None,
        max_entry: float | None,
        fee: float,
        min_edge: float,
        value_only: bool = False,
    ) -> dict[str, Any]:
        if ask is None or max_entry is None:
            return {
                "action": action,
                "side": side,
                "fee": fee,
                "fairPrice": fair_price,
                "decision": "SKIP TRADE",
                "entryAlert": "",
                "feeNote": f"{fee * 100:.0f}¢ transaction fee is included.",
                "summary": "Decision: skip trade now. Executable ask price is unavailable.",
            }
        early_sell = self._clamp(ask + (2 * fee) + 0.02, 0.01, 0.99)
        if action == "BET":
            entry_alert = f"Buy {side} at {max_entry * 100:.0f}¢ or lower."
            summary = (
                f"Decision: buy {side} only at {max_entry * 100:.0f}¢ or lower. "
                f"Hold to event completion unless the market bid reaches {early_sell * 100:.0f}¢ or higher. "
                f"The {fee * 100:.0f}¢ buy transaction fee is included; early sell assumes another {fee * 100:.0f}¢ fee."
            )
        elif value_only:
            entry_alert = ""
            summary = (
                f"Decision: skip trade now. {side} is mathematically cheap at this ask, but it is not the predicted ending side. "
                f"Ignore it unless the final event call changes."
            )
        else:
            entry_alert = f"Alert only if {side} ask falls to {max_entry * 100:.0f}¢ or lower."
            summary = (
                f"Decision: skip trade now. Current ask {ask * 100:.0f}¢ is too high after the "
                f"{fee * 100:.0f}¢ transaction fee. Entry alert: {side} at {max_entry * 100:.0f}¢ or lower."
            )
        return {
            "action": action,
            "side": side,
            "fee": fee,
            "fairPrice": fair_price,
            "currentAsk": ask,
            "buyAtOrBelow": max_entry,
            "earlySellAtOrAbove": early_sell,
            "holdUntilCompletion": action == "BET",
            "minRequiredEdge": min_edge,
            "decision": "BUY" if action == "BET" else "SKIP TRADE",
            "entryAlert": entry_alert,
            "feeNote": f"{fee * 100:.0f}¢ buy fee included; selling early costs another {fee * 100:.0f}¢.",
            "summary": summary,
        }

    @staticmethod
    def _tradable_ask(value: Any) -> float | None:
        try:
            if value in (None, ""):
                return None
            ask = float(value)
        except (TypeError, ValueError):
            return None
        if ask < 0.01 or ask >= 1.0:
            return None
        return ask

    def _with_bet_signal(self, forecast: dict[str, Any]) -> dict[str, Any]:
        next_forecast = dict(forecast)
        next_forecast["betSignal"] = self._bet_signal(next_forecast)
        return next_forecast

    def _strike_label(self, market: dict[str, Any], strike: float | None) -> str:
        label = str(market.get("yes_sub_title") or market.get("subtitle") or market.get("no_sub_title") or "").strip()
        if label:
            return label
        if strike is not None:
            return f"${strike:,.2f}"
        return "Strike unavailable"

    def _strike_from_market(self, market: dict[str, Any]) -> float | None:
        for key in ("floor_strike", "cap_strike"):
            value = self._float(market.get(key))
            if value is not None:
                return value
        ticker = str(market.get("ticker", ""))
        if "-T" in ticker:
            return self._float(ticker.rsplit("-T", 1)[-1])
        return None

    def _dynamic_forecasts(self, forecasts: list[dict[str, Any]], btc_price: dict[str, Any], base_btc_price: dict[str, Any]) -> list[dict[str, Any]]:
        live_price = float(btc_price.get("usd") or 0)
        base_price = float(base_btc_price.get("usd") or 0)
        if not forecasts or live_price <= 0 or base_price <= 0:
            return forecasts
        drift = (live_price - base_price) / base_price
        dynamic = []
        for forecast in forecasts:
            horizon = int(forecast.get("horizonMinutes") or 0)
            base_yes = float(forecast.get("yesProbability") or 0.5)
            expected_move = float(forecast.get("expectedMove") or 0.0)
            direction_sign = 1.0 if expected_move >= 0 else -1.0
            sensitivity = 55.0 if horizon <= 15 else 32.0
            yes = self._clamp(base_yes + direction_sign * drift * sensitivity, 0.01, 0.99)
            target = float(forecast.get("targetPrice") or live_price)
            next_forecast = dict(forecast)
            next_forecast.update({
                "currentPrice": live_price,
                "modelSpotPrice": base_price,
                "priceDriftFromModel": drift,
                "yesProbability": yes,
                "noProbability": 1.0 - yes,
                "predictedYes": yes,
                "currentYes": yes,
                "expectedMove": 0.0 if live_price <= 0 else (target - live_price) / live_price,
                "direction": "up" if yes >= 0.6 else "down" if yes <= 0.4 else "flat",
            })
            next_forecast["betSignal"] = self._bet_signal(next_forecast)
            dynamic.append(next_forecast)
        return dynamic

    def _money_recommendation(self, forecasts: list[dict[str, Any]]) -> dict[str, Any]:
        if not forecasts:
            return {"action": "Wait", "detail": "No forecast is available yet.", "className": "wait"}
        forecasts = [self._normalize_trade_wording(forecast) for forecast in forecasts]
        signals = []
        for forecast in forecasts:
            signal = forecast.get("betSignal") or {}
            if signal.get("edge") is None:
                continue
            signals.append((float(signal.get("edge")), forecast, signal))
        bets = [item for item in signals if item[2].get("action") == "BET"]
        if bets:
            edge, forecast, signal = max(bets, key=lambda item: item[0])
            horizon = int(forecast.get("horizonMinutes") or 0)
            side = signal.get("side", "")
            ask = signal.get("ask")
            fee = float(signal.get("fee") or self.settings.event_fee_dollars or 0.0)
            plan = signal.get("tradePlan") or {}
            return {
                "action": f"BUY {side} {horizon}m",
                "detail": (
                    f"Fee-adjusted value: model fair {float(signal.get('probability') or 0) * 100:.1f}% "
                    f"vs ask {float(ask or 0) * 100:.0f}¢ after the {fee * 100:.0f}¢ transaction fee, "
                    f"edge {self._fmt_signed_pct(edge)}. {plan.get('summary') or ''}"
                ),
                "className": "long" if side == "YES" else "short",
            }
        value_only = [item for item in signals if item[2].get("action") == "VALUE"]
        if value_only:
            edge, forecast, signal = max(value_only, key=lambda item: item[0])
            horizon = int(forecast.get("horizonMinutes") or 0)
            likely = "YES" if float(forecast.get("yesProbability") or 0.5) >= 0.5 else "NO"
            fee = float(signal.get("fee") or self.settings.event_fee_dollars or 0.0)
            plan = signal.get("tradePlan") or {}
            return {
                "action": "SKIP TRADE",
                "detail": (
                    f"{signal.get('side')} on {horizon}m has {self._fmt_signed_pct(edge)} fee-adjusted edge after "
                    f"the {fee * 100:.0f}¢ transaction fee, but the model says {likely} is the likely ending side. "
                    f"Skip trade. {plan.get('summary') or ''}"
                ),
                "className": "wait",
            }
        if signals:
            edge, forecast, signal = max(signals, key=lambda item: item[0])
            horizon = int(forecast.get("horizonMinutes") or 0)
            if edge > 0 and signal.get("reason"):
                return {
                    "action": "SKIP TRADE",
                    "detail": f"{signal.get('reason')} Horizon: {horizon}m.",
                    "className": "wait",
                }
            return {
                "action": "SKIP TRADE",
                "detail": (
                    f"No positive value after Kalshi ask prices and the "
                    f"{float(signal.get('fee') or self.settings.event_fee_dollars or 0) * 100:.0f}¢ transaction fee. "
                    f"Best priced side: {signal.get('side')} on {horizon}m with {self._fmt_signed_pct(edge)} fee-adjusted edge."
                ),
                "className": "wait",
            }
        unpriced = [
            (forecast, forecast.get("betSignal") or {})
            for forecast in forecasts
            if (forecast.get("betSignal") or {}).get("reason")
        ]
        if unpriced:
            forecast, signal = unpriced[0]
            horizon = int(forecast.get("horizonMinutes") or 0)
            return {
                "action": "SKIP TRADE",
                "detail": f"{signal.get('reason')} Horizon: {horizon}m.",
                "className": "wait",
            }
        horizon_label = "selected"
        if len(forecasts) == 1:
            horizon = int(forecasts[0].get("horizonMinutes") or 0)
            horizon_label = "15m single-target" if horizon == 15 else f"{horizon}m"
        avg_yes = (
            sum(float(forecast.get("yesProbability") or 0.5) for forecast in forecasts)
            / max(1, len(forecasts))
        ) * 100
        if avg_yes >= 62:
            return {
                "action": "SKIP TRADE",
                "detail": f"{horizon_label} model leans YES, but there is no trusted executable BUY signal after prices, fees, and history checks.",
                "className": "wait",
            }
        if avg_yes <= 38:
            return {
                "action": "SKIP TRADE",
                "detail": f"{horizon_label} model leans NO, but there is no trusted executable BUY signal after prices, fees, and history checks.",
                "className": "wait",
            }
        return {"action": "Wait", "detail": "Mixed or weak signals; wait for a cleaner edge.", "className": "wait"}

    def _recommendations_by_horizon(self, forecasts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        recommendations: dict[str, dict[str, Any]] = {}
        for forecast in forecasts:
            horizon = int(forecast.get("horizonMinutes") or 0)
            if horizon:
                recommendations[str(horizon)] = self._money_recommendation([forecast])
        return recommendations

    def _past_outcome_stats(self, force: bool = False) -> dict[str, Any]:
        cached = self._cache.get("past_outcomes")
        if not force and cached and time.time() - cached["created"] < 15 * 60:
            return cached["payload"]
        file_payload = self._load_past_outcomes()
        file_has_samples = bool(file_payload and int(file_payload.get("totalSamples") or 0) > 0)
        if not force and file_has_samples and time.time() - int(file_payload.get("updatedAt") or 0) < 30 * 60:
            self._cache["past_outcomes"] = {"created": time.time(), "payload": file_payload}
            return file_payload
        try:
            payload = self._fetch_past_outcomes()
        except Exception as exc:  # noqa: BLE001
            payload = file_payload or {
                "source": "kalshi-resolved-markets",
                "totalSamples": 0,
                "series": {},
                "updatedAt": int(time.time()),
                "error": str(exc),
            }
        self._save_past_outcomes(payload)
        self._cache["past_outcomes"] = {"created": time.time(), "payload": payload}
        return payload

    def _fetch_past_outcomes(self) -> dict[str, Any]:
        markets: list[dict[str, Any]] = []
        for status in ("closed", "settled"):
            cursor = None
            for _ in range(3):
                payload = self.client.list_markets(limit=200, status=status, cursor=cursor)
                batch = payload.get("markets", [])
                markets.extend(batch)
                cursor = payload.get("cursor")
                if not cursor:
                    break
        markets.extend(self._resolved_event_markets("KXBTC15M", max_events=192))
        markets.extend(self._resolved_event_markets("KXBTCD", max_events=168))
        buckets: dict[str, dict[str, float]] = {
            "ALL": {"samples": 0, "yes": 0},
            "KXBTC15M": {"samples": 0, "yes": 0},
            "KXBTCD": {"samples": 0, "yes": 0},
            "KXBTC": {"samples": 0, "yes": 0},
        }
        seen: set[str] = set()
        stored_samples: list[dict[str, Any]] = []
        for market in markets:
            ticker = str(market.get("ticker") or "").upper()
            event_ticker = str(market.get("event_ticker") or "").upper()
            if ticker in seen:
                continue
            seen.add(ticker)
            series = self._btc_series_family(market)
            if not series:
                continue
            actual = self._actual_from_market_result(market)
            if actual is None:
                continue
            stored_samples.append({
                "ticker": ticker,
                "eventTicker": event_ticker,
                "seriesTicker": series,
                "title": market.get("title") or "",
                "closeTime": market.get("close_time") or market.get("strike_date") or "",
                "strike": self._strike_from_market(market),
                "strikeLabel": self._strike_label(market, self._strike_from_market(market)),
                "actual": actual,
                "actualLabel": "YES" if actual == 1 else "NO",
                "kalshiStatus": market.get("status") or "",
                "kalshiResult": market.get("result") or "",
                "payload": market,
            })
            for key in ("ALL", series):
                buckets.setdefault(key, {"samples": 0, "yes": 0})
                buckets[key]["samples"] += 1
                buckets[key]["yes"] += actual
            if event_ticker.startswith("KXBTCD") and series != "KXBTCD":
                buckets["KXBTCD"]["samples"] += 1
                buckets["KXBTCD"]["yes"] += actual
        series_payload = {}
        total_samples = 0
        for key, bucket in buckets.items():
            samples = int(bucket["samples"])
            yes_count = int(bucket["yes"])
            if samples <= 0:
                continue
            series_payload[key] = {
                "samples": samples,
                "yesCount": yes_count,
                "noCount": samples - yes_count,
                "yesRate": yes_count / samples,
            }
            if key == "ALL":
                total_samples = samples
        if stored_samples:
            try:
                self.store.record_historical_outcomes(stored_samples)
                seeded = self.store.seed_resolved_from_historical()
            except Exception as exc:  # noqa: BLE001
                print(f"database historical outcome write failed: {exc}")
                seeded = {}
        else:
            seeded = {}
        return {
            "source": "kalshi-resolved-markets",
            "totalSamples": total_samples,
            "storedSamples": len(stored_samples),
            "seededResolvedRows": seeded.get("resolvedRows"),
            "series": series_payload,
            "updatedAt": int(time.time()),
        }

    def _resolved_event_markets(self, series_ticker: str, max_events: int) -> list[dict[str, Any]]:
        now = time.time()
        cursor = None
        checked = 0
        markets: list[dict[str, Any]] = []
        for _ in range(4):
            try:
                payload = self.client.list_events(series_ticker=series_ticker, limit=200, cursor=cursor)
            except Exception:
                break
            for event in payload.get("events", []):
                if checked >= max_events:
                    return markets
                strike_ts = self._parse_ts(event.get("strike_date"))
                if strike_ts and strike_ts > now - 60:
                    continue
                event_ticker = str(event.get("event_ticker") or "")
                if not event_ticker:
                    continue
                checked += 1
                try:
                    detail = self.client.get_event(event_ticker)
                except Exception:
                    continue
                for market in detail.get("markets", []):
                    market = dict(market)
                    market.setdefault("series_ticker", series_ticker)
                    markets.append(market)
            cursor = payload.get("cursor")
            if not cursor or checked >= max_events:
                break
        return markets

    def _btc_series_family(self, market: dict[str, Any]) -> str | None:
        text = " ".join(str(market.get(key, "")) for key in ("series_ticker", "ticker", "event_ticker", "title", "yes_sub_title")).upper()
        if "KXBTC15M" in text:
            return "KXBTC15M"
        if "KXBTCD" in text:
            return "KXBTCD"
        if "KXBTC" in text or "BITCOIN" in text or "BTC" in text:
            return "KXBTC"
        return None

    @staticmethod
    def _actual_from_market_result(market: dict[str, Any]) -> int | None:
        result = str(market.get("result") or "").lower()
        if result == "yes":
            return 1
        if result == "no":
            return 0
        settlement = market.get("settlement_value_dollars")
        try:
            if settlement not in (None, ""):
                return 1 if float(settlement) >= 0.5 else 0
        except (TypeError, ValueError):
            return None
        return None

    def _load_past_outcomes(self) -> dict[str, Any] | None:
        try:
            if not self.past_file.exists():
                return None
            return json.loads(self.past_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def _save_past_outcomes(self, payload: dict[str, Any]) -> None:
        try:
            self.past_file.parent.mkdir(parents=True, exist_ok=True)
            self.past_file.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def _event_outcome_from_yes(yes: float) -> dict[str, Any]:
        side = "YES" if yes >= 0.5 else "NO"
        edge = abs(yes - 0.5)
        confidence = "high" if edge >= 0.18 else "medium" if edge >= 0.08 else "low"
        return {
            "yesProbability": yes,
            "noProbability": 1.0 - yes,
            "predictedSide": side,
            "confidence": confidence,
        }

    @staticmethod
    def _normal_cdf(value: float) -> float:
        return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))

    @staticmethod
    def _logit(value: float) -> float:
        value = max(0.001, min(0.999, value))
        return math.log(value / (1.0 - value))

    @staticmethod
    def _sigmoid(value: float) -> float:
        if value >= 0:
            z = math.exp(-value)
            return 1.0 / (1.0 + z)
        z = math.exp(value)
        return z / (1.0 + z)

    def _btc_spot_price(self) -> dict[str, Any]:
        coinbase_error = ""
        try:
            data = get_json("https://api.exchange.coinbase.com/products/BTC-USD/ticker", timeout=5.0)
            return {
                "usd": float(data["price"]),
                "bid": float(data.get("bid") or 0.0),
                "ask": float(data.get("ask") or 0.0),
                "tradeId": int(data.get("trade_id") or 0),
                "exchangeTime": str(data.get("time") or ""),
                "usd24hChange": 0.0,
                "source": "Coinbase",
            }
        except Exception as exc:  # noqa: BLE001
            coinbase_error = str(exc)
        try:
            data = get_json("https://api.coingecko.com/api/v3/simple/price", {
                "ids": "bitcoin",
                "vs_currencies": "usd",
                "include_24hr_change": "true",
            }, timeout=5.0)
            return {
                "usd": float(data["bitcoin"]["usd"]),
                "usd24hChange": float(data["bitcoin"].get("usd_24h_change", 0.0)),
                "source": "CoinGecko",
            }
        except Exception:
            return {"usd": 0.0, "usd24hChange": 0.0, "source": f"unavailable: {coinbase_error}"}

    def _latest_prediction_payload(self) -> dict[str, Any] | None:
        cached = self._cache.get("prediction")
        if cached:
            return cached.get("payload")
        return self._load_snapshot()

    def _save_snapshot(self, payload: dict[str, Any]) -> None:
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            self.cache_file.write_text(json.dumps(payload), encoding="utf-8")
        except OSError:
            pass

    def _load_snapshot(self) -> dict[str, Any] | None:
        try:
            if not self.cache_file.exists():
                return None
            return json.loads(self.cache_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    @staticmethod
    def _load_json_file(path: Path) -> dict[str, Any] | None:
        try:
            if not path.exists():
                return None
            payload = json.loads(path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else None
        except (OSError, json.JSONDecodeError):
            return None

    @staticmethod
    def _save_json_file(path: Path, payload: dict[str, Any]) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def _parse_ts(value: Any) -> float | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _float(value: Any) -> float | None:
        try:
            if value in (None, ""):
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    def _select_market(self) -> MarketSelection:
        cache_key = "market"
        cached = self._cache.get(cache_key)
        if cached and time.time() - cached["created"] < 10 * 60:
            return cached["market"]
        try:
            market = self.client.select_market(self.settings.market_ticker or None)
        except Exception as exc:  # noqa: BLE001
            if not self.settings.market_ticker:
                raise
            print(f"configured Kalshi market {self.settings.market_ticker} unavailable; auto-discovering: {exc}")
            market = self.client.select_market(None)
        self._cache[cache_key] = {"created": time.time(), "market": market}
        return market

    def _model_prediction(self, selection: MarketSelection, candles: list[Any]) -> dict[str, Any]:
        interval_minutes = max(1, round((candles[-1].ts - candles[0].ts) / 60 / max(1, len(candles) - 1)))
        current = candles[-1].yes_close
        forecasts: list[Forecast] = []
        btc_indicators = self._btc_indicator_snapshot()
        for horizon in (15, 60):
            horizon_steps = max(1, round(horizon / interval_minutes))
            xs, ys = build_rows(candles, horizon_steps)
            forecasts.append(train_and_predict(
                xs,
                ys,
                feature_vector(candles, len(candles) - 1, btc_indicators=btc_indicators),
                current,
                horizon,
            ))
        return {
            "mode": "kalshi-candlestick-model",
            "market": asdict(selection),
            "btcIndicators": btc_indicators,
            "candles": {
                "count": len(candles),
                "lookbackDays": round((candles[-1].ts - candles[0].ts) / 86400, 2),
                "intervalMinutes": interval_minutes,
                "firstTs": candles[0].ts,
                "lastTs": candles[-1].ts,
            },
            "forecasts": [self._forecast_dict(forecast) for forecast in forecasts],
            "generatedAt": int(time.time()),
            "warning": "Model is trained only on Kalshi market-price candlesticks. Use as a decision aid, not a guarantee.",
        }

    def _fallback_prediction(self, selection: MarketSelection, candles: list[Any]) -> dict[str, Any]:
        market_yes = self._midpoint(selection)
        forecasts = []
        for horizon in (15, 60):
            forecasts.append({
                "horizonMinutes": horizon,
                "currentYes": market_yes,
                "predictedYes": market_yes,
                "yesProbability": market_yes,
                "noProbability": 1.0 - market_yes,
                "direction": "flat",
                "expectedMove": 0.0,
                "metrics": {"samples": len(candles), "hitRate": 0.5, "mae": 0.0, "rmse": 0.0},
            })
        return {
            "mode": "market-implied-fallback",
            "market": asdict(selection),
            "candles": {
                "count": len(candles),
                "lookbackDays": 0 if len(candles) < 2 else round((candles[-1].ts - candles[0].ts) / 86400, 2),
                "intervalMinutes": self.settings.candle_period // 60,
                "firstTs": candles[0].ts if candles else None,
                "lastTs": candles[-1].ts if candles else None,
            },
            "forecasts": forecasts,
            "generatedAt": int(time.time()),
            "warning": "Kalshi returned too few usable candlesticks for this selected BTC market. Showing market-implied probability from current bid/ask/last price until enough Kalshi chart history exists or KALSHI_MARKET_TICKER is set to a market with history.",
        }

    @staticmethod
    def _midpoint(selection: MarketSelection) -> float:
        values = [v for v in (selection.yes_bid, selection.yes_ask, selection.last_price) if v is not None and v > 0]
        if not values:
            return 0.5
        return max(0.0, min(1.0, sum(values) / len(values)))

    @staticmethod
    def _clamp(value: float, low: float, high: float) -> float:
        return max(low, min(high, value))

    @staticmethod
    def _fmt_signed_pct(value: Any) -> str:
        pct = float(value or 0.0) * 100.0
        if abs(pct) < 0.05:
            pct = 0.0
        return f"{pct:+.1f}%"

    @staticmethod
    def _fmt_pct(value: Any) -> str:
        if value is None:
            return "--"
        return f"{float(value) * 100:.1f}%"

    @staticmethod
    def _forecast_dict(forecast: Forecast) -> dict[str, Any]:
        data = asdict(forecast)
        data["horizonMinutes"] = data.pop("horizon_minutes")
        data["currentYes"] = data.pop("current_yes")
        data["predictedYes"] = data.pop("predicted_yes")
        data["yesProbability"] = data.pop("yes_probability")
        data["noProbability"] = data.pop("no_probability")
        data["expectedMove"] = data.pop("expected_move")
        return data
