from __future__ import annotations

import argparse
import bisect
import math
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .database import TenDayStore
from .features import BtcMinuteCandle, btc_indicator_snapshot, normalize_coinbase_candles
from .http import HttpError, get_json
from .kalshi_client import KalshiClient


SERIES_HORIZONS = {
    "KXBTC15M": 15,
    "KXBTCD": 60,
}

StatusCallback = Callable[[dict[str, Any]], None]


@dataclass
class BackfillMarket:
    ticker: str
    event_ticker: str
    series_ticker: str
    horizon_minutes: int
    close_ts: int
    close_time: str
    strike: float | None
    strike_label: str
    actual: int
    market: dict[str, Any]


class HistoricalBackfillJob:
    def __init__(
        self,
        client: KalshiClient,
        store: TenDayStore,
        *,
        status_callback: StatusCallback | None = None,
    ):
        self.client = client
        self.store = store
        self.status_callback = status_callback

    def run(
        self,
        *,
        days: int = 30,
        series: tuple[str, ...] = ("KXBTC15M", "KXBTCD"),
        max_events_per_series: int | None = None,
    ) -> dict[str, Any]:
        days = max(1, min(90, int(days or 30)))
        series = tuple(item for item in series if item in SERIES_HORIZONS) or ("KXBTC15M", "KXBTCD")
        now = int(time.time())
        start_ts = now - days * 86400
        self._status({"phase": "collecting-kalshi-events", "days": days, "series": list(series)})
        markets: list[BackfillMarket] = []
        for series_ticker in series:
            markets.extend(self._collect_markets(series_ticker, start_ts, now, max_events_per_series))
        markets = self._dedupe_markets(markets)
        self._status({"phase": "storing-kalshi-outcomes", "markets": len(markets)})
        self.store.record_historical_outcomes([self._outcome_row(market) for market in markets])
        self.store.seed_resolved_from_historical()
        if not markets:
            return self._result(days, start_ts, now, [], 0, 0, 0)

        candle_start = min(m.close_ts - (m.horizon_minutes + 120) * 60 for m in markets)
        candle_end = max(m.close_ts + 60 for m in markets)
        self._status({"phase": "loading-btc-candles", "startTs": candle_start, "endTs": candle_end})
        candles, fetched_candles = self._load_btc_candles(candle_start, candle_end)
        self._status({"phase": "building-feature-rows", "markets": len(markets), "candles": len(candles)})
        feature_rows = []
        for market in markets:
            row = self._feature_row(market, candles)
            if row:
                feature_rows.append(row)
        written = self.store.record_backfill_features(feature_rows)
        self.store.rebuild_session_hour_rates()
        return self._result(days, start_ts, now, markets, len(feature_rows), written, fetched_candles)

    def run_from_store(
        self,
        *,
        days: int = 30,
        series: tuple[str, ...] = ("KXBTC15M", "KXBTCD"),
        max_markets: int | None = None,
        missing_only: bool = True,
    ) -> dict[str, Any]:
        days = max(1, min(90, int(days or 30)))
        series = tuple(item for item in series if item in SERIES_HORIZONS) or ("KXBTC15M", "KXBTCD")
        now = int(time.time())
        bounds = self.store.historical_btc_candle_bounds()
        candle_min = int(bounds.get("oldestTs") or 0)
        candle_max = int(bounds.get("newestTs") or 0)
        if not candle_min or not candle_max:
            return self._stored_result(days, now - days * 86400, now, [], 0, 0, "no-cached-btc-candles")
        start_ts = max(now - days * 86400, candle_min + 2 * 3600)
        end_ts = min(now, candle_max)
        self._status({
            "phase": "loading-stored-kalshi-markets",
            "days": days,
            "series": list(series),
            "startTs": start_ts,
            "endTs": end_ts,
            "missingOnly": missing_only,
        })
        stored_rows = self.store.historical_markets_for_feature_backfill(
            start_ts,
            end_ts,
            series=series,
            missing_only=missing_only,
            limit=max_markets,
        )
        markets = [self._market_from_stored_row(row) for row in stored_rows]
        markets = self._dedupe_markets([market for market in markets if market is not None])
        if not markets:
            return self._stored_result(days, start_ts, end_ts, [], 0, 0, "no-stored-markets-needing-features")
        candle_start = min(m.close_ts - (m.horizon_minutes + 120) * 60 for m in markets)
        candle_end = max(m.close_ts + 60 for m in markets)
        self._status({
            "phase": "loading-stored-btc-candles",
            "markets": len(markets),
            "startTs": candle_start,
            "endTs": candle_end,
        })
        candles = self._load_cached_btc_candles(candle_start, candle_end)
        self._status({"phase": "building-stored-feature-rows", "markets": len(markets), "candles": len(candles)})
        feature_rows = self._feature_rows_fast(markets, candles)
        written = self.store.record_backfill_features(feature_rows)
        self.store.rebuild_session_hour_rates()
        return self._stored_result(days, start_ts, end_ts, markets, len(feature_rows), written, "stored-sqlite")

    def run_incremental_from_store(
        self,
        *,
        days: int = 30,
        series: tuple[str, ...] = ("KXBTC15M", "KXBTCD"),
        max_markets: int | None = 2500,
    ) -> dict[str, Any]:
        days = max(1, min(90, int(days or 30)))
        series = tuple(item for item in series if item in SERIES_HORIZONS) or ("KXBTC15M", "KXBTCD")
        now = int(time.time())
        start_ts = now - days * 86400
        self._status({
            "phase": "loading-missing-stored-kalshi-markets",
            "days": days,
            "series": list(series),
            "startTs": start_ts,
            "endTs": now,
            "missingOnly": True,
        })
        stored_rows = self.store.historical_markets_for_feature_backfill(
            start_ts,
            now,
            series=series,
            missing_only=True,
            limit=max_markets,
        )
        markets = [self._market_from_stored_row(row) for row in stored_rows]
        markets = self._dedupe_markets([market for market in markets if market is not None])
        if not markets:
            return self._stored_result(days, start_ts, now, [], 0, 0, "no-stored-markets-needing-features")
        candle_start = min(m.close_ts - (m.horizon_minutes + 120) * 60 for m in markets)
        candle_end = max(m.close_ts + 60 for m in markets)
        self._status({
            "phase": "loading-incremental-btc-candles",
            "markets": len(markets),
            "startTs": candle_start,
            "endTs": candle_end,
        })
        candles, fetched_candles = self._load_btc_candles(candle_start, candle_end)
        self._status({"phase": "building-incremental-feature-rows", "markets": len(markets), "candles": len(candles)})
        feature_rows = self._feature_rows_fast(markets, candles)
        written = self.store.record_backfill_features(feature_rows)
        self.store.rebuild_session_hour_rates()
        result = self._stored_result(days, start_ts, now, markets, len(feature_rows), written, "incremental-stored-sqlite")
        result["btcCandlesFetched"] = fetched_candles
        return result

    def _market_from_stored_row(self, row: dict[str, Any]) -> BackfillMarket | None:
        series_ticker = str(row.get("seriesTicker") or "").upper()
        if series_ticker not in SERIES_HORIZONS:
            return None
        close_ts = _int(row.get("closeTs")) or _parse_ts(row.get("closeTime"))
        actual = _int(row.get("actual"))
        ticker = str(row.get("ticker") or "").upper()
        if close_ts is None or actual not in (0, 1) or not ticker:
            return None
        market = dict(row.get("payload") or {})
        market.setdefault("ticker", ticker)
        market.setdefault("event_ticker", row.get("eventTicker") or "")
        market.setdefault("series_ticker", series_ticker)
        market.setdefault("title", row.get("title") or "")
        market.setdefault("close_time", row.get("closeTime") or "")
        market.setdefault("status", row.get("kalshiStatus") or "")
        market.setdefault("result", str(row.get("kalshiResult") or row.get("actualLabel") or "").lower())
        strike = _float(row.get("strike"))
        return BackfillMarket(
            ticker=ticker,
            event_ticker=str(row.get("eventTicker") or market.get("event_ticker") or "").upper(),
            series_ticker=series_ticker,
            horizon_minutes=SERIES_HORIZONS[series_ticker],
            close_ts=int(close_ts),
            close_time=str(row.get("closeTime") or market.get("close_time") or ""),
            strike=strike,
            strike_label=str(row.get("strikeLabel") or _strike_label(market, strike)),
            actual=int(actual),
            market=market,
        )

    def _load_cached_btc_candles(self, start_ts: int, end_ts: int) -> list[BtcMinuteCandle]:
        rows = self.store.historical_btc_candles(_minute_floor(start_ts), _minute_floor(end_ts))
        candles = [
            BtcMinuteCandle(
                ts=int(row["ts"]),
                open=_float(row.get("open")),
                high=_float(row.get("high")),
                low=_float(row.get("low")),
                close=float(row.get("close") or 0.0),
                volume=_float(row.get("volume")) or 0.0,
            )
            for row in rows
            if _float(row.get("close")) is not None and float(row.get("close") or 0.0) > 0
        ]
        candles.sort(key=lambda candle: candle.ts)
        return candles

    def _collect_markets(
        self,
        series_ticker: str,
        start_ts: int,
        end_ts: int,
        max_events: int | None,
    ) -> list[BackfillMarket]:
        cursor = None
        checked_events = 0
        output: list[BackfillMarket] = []
        max_pages = 120
        for page in range(max_pages):
            payload = self.client.list_events(series_ticker=series_ticker, limit=200, cursor=cursor)
            events = payload.get("events") or []
            if not events:
                break
            for event in events:
                if max_events is not None and checked_events >= max_events:
                    return output
                event_ticker = str(event.get("event_ticker") or "")
                event_ts = _parse_ts(event.get("strike_date") or event.get("close_time"))
                if event_ts is not None and event_ts > end_ts + 300:
                    continue
                if event_ts is not None and event_ts < start_ts - 86400:
                    continue
                if not event_ticker:
                    continue
                checked_events += 1
                try:
                    detail = self.client.get_event(event_ticker)
                except HttpError:
                    continue
                for raw_market in detail.get("markets", []):
                    market = dict(raw_market)
                    market.setdefault("series_ticker", series_ticker)
                    close_ts = _parse_ts(market.get("close_time") or event.get("strike_date"))
                    if close_ts is None or close_ts < start_ts or close_ts > end_ts:
                        continue
                    actual = _actual_from_market_result(market)
                    if actual is None:
                        continue
                    ticker = str(market.get("ticker") or "").upper()
                    if not ticker:
                        continue
                    strike = _strike_from_market(market)
                    output.append(BackfillMarket(
                        ticker=ticker,
                        event_ticker=str(market.get("event_ticker") or event_ticker).upper(),
                        series_ticker=series_ticker,
                        horizon_minutes=SERIES_HORIZONS[series_ticker],
                        close_ts=int(close_ts),
                        close_time=str(market.get("close_time") or event.get("strike_date") or ""),
                        strike=strike,
                        strike_label=_strike_label(market, strike),
                        actual=actual,
                        market=market,
                    ))
            cursor = payload.get("cursor")
            self._status({
                "phase": "collecting-kalshi-events",
                "seriesTicker": series_ticker,
                "page": page + 1,
                "eventsChecked": checked_events,
                "marketsFound": len(output),
            })
            if not cursor:
                break
        return output

    def _load_btc_candles(self, start_ts: int, end_ts: int) -> tuple[list[BtcMinuteCandle], int]:
        start_ts = _minute_floor(start_ts)
        end_ts = _minute_floor(end_ts)
        existing = self.store.historical_btc_candles(start_ts, end_ts)
        existing_ts = {int(row["ts"]) for row in existing}
        fetched: list[dict[str, Any]] = []
        chunk_seconds = 999 * 60
        chunk_start = start_ts
        while chunk_start <= end_ts:
            chunk_end = min(end_ts, chunk_start + chunk_seconds)
            expected = range(chunk_start, chunk_end + 1, 60)
            expected_count = max(1, ((chunk_end - chunk_start) // 60) + 1)
            cached_count = sum(1 for ts in expected if ts in existing_ts)
            if cached_count / expected_count < 0.95:
                try:
                    rows = fetch_binance_1m_candles_range(chunk_start, chunk_end)
                except HttpError:
                    rows = fetch_coinbase_1m_candles_range(chunk_start, chunk_end)
                fetched.extend(rows)
                existing_ts.update(int(row["ts"]) for row in rows if row.get("ts") is not None)
                if rows:
                    self.store.record_historical_btc_candles(rows)
                self._status({
                    "phase": "loading-btc-candles",
                    "chunkStartTs": chunk_start,
                    "chunkEndTs": chunk_end,
                    "fetchedCandles": len(rows),
                })
                time.sleep(0.04)
            chunk_start = chunk_end + 60
        rows = self.store.historical_btc_candles(start_ts, end_ts)
        candles = [
            BtcMinuteCandle(
                ts=int(row["ts"]),
                open=_float(row.get("open")),
                high=_float(row.get("high")),
                low=_float(row.get("low")),
                close=float(row.get("close") or 0.0),
                volume=_float(row.get("volume")) or 0.0,
            )
            for row in rows
            if _float(row.get("close")) is not None and float(row.get("close") or 0.0) > 0
        ]
        candles.sort(key=lambda candle: candle.ts)
        return candles, len(fetched)

    def _feature_row(self, market: BackfillMarket, candles: list[BtcMinuteCandle]) -> dict[str, Any] | None:
        prediction_ts = market.close_ts - market.horizon_minutes * 60
        before_prediction = [c for c in candles if c.ts <= prediction_ts and c.close > 0]
        if len(before_prediction) < 20:
            return None
        btc_prediction = before_prediction[-1].close
        close_candle = _last_at_or_before(candles, market.close_ts)
        btc_close = close_candle.close if close_candle else None
        indicator_window = before_prediction[-180:]
        indicators = btc_indicator_snapshot(indicator_window, source="historical-binance-btcusdt-1m")
        volume_spike = indicators.get("volumeSpike") if isinstance(indicators.get("volumeSpike"), dict) else {}
        price_distance = None
        if market.strike is not None and btc_prediction > 0:
            price_distance = (market.strike - btc_prediction) / btc_prediction * 100.0
        return {
            "ticker": market.ticker,
            "eventTicker": market.event_ticker,
            "seriesTicker": market.series_ticker,
            "horizonMinutes": market.horizon_minutes,
            "closeTs": market.close_ts,
            "predictionTs": prediction_ts,
            "strike": market.strike,
            "strikeLabel": market.strike_label,
            "actual": market.actual,
            "actualLabel": "YES" if market.actual == 1 else "NO",
            "btcPrediction": btc_prediction,
            "btcClose": btc_close,
            "priceDistancePct": price_distance,
            "return1m": _log_return(before_prediction, prediction_ts, 60),
            "return5m": _log_return(before_prediction, prediction_ts, 5 * 60),
            "return15m": _log_return(before_prediction, prediction_ts, 15 * 60),
            "return60m": _log_return(before_prediction, prediction_ts, 60 * 60),
            "realizedVol15m": _realized_vol(before_prediction, prediction_ts, 15 * 60),
            "realizedVol60m": _realized_vol(before_prediction, prediction_ts, 60 * 60),
            "rsi14": indicators.get("rsi14"),
            "macdHist": indicators.get("macdHist"),
            "bollingerB": indicators.get("bollingerB"),
            "vwapDeviationPct": indicators.get("vwapDeviationPct"),
            "volumeSpikeMultiplier": volume_spike.get("multiplier"),
            "candleSamples": len(indicator_window),
            "source": "kalshi-binance-historical-backfill",
            "payload": {
                "kalshiMarket": market.market,
                "indicatorSource": indicators.get("source"),
            },
        }

    def _feature_rows_fast(self, markets: list[BackfillMarket], candles: list[BtcMinuteCandle]) -> list[dict[str, Any]]:
        candles = [c for c in candles if c.close > 0]
        candles.sort(key=lambda candle: candle.ts)
        if len(candles) < 20:
            return []
        candle_ts = [c.ts for c in candles]
        context_cache: dict[tuple[int, int], dict[str, Any] | None] = {}
        rows: list[dict[str, Any]] = []
        for market in markets:
            prediction_ts = market.close_ts - market.horizon_minutes * 60
            cache_key = (prediction_ts, market.close_ts)
            context = context_cache.get(cache_key)
            if cache_key not in context_cache:
                context = self._feature_context(candles, candle_ts, prediction_ts, market.close_ts)
                context_cache[cache_key] = context
            if not context:
                continue
            price_distance = None
            if market.strike is not None and context["btcPrediction"] > 0:
                price_distance = (market.strike - context["btcPrediction"]) / context["btcPrediction"] * 100.0
            rows.append({
                "ticker": market.ticker,
                "eventTicker": market.event_ticker,
                "seriesTicker": market.series_ticker,
                "horizonMinutes": market.horizon_minutes,
                "closeTs": market.close_ts,
                "predictionTs": prediction_ts,
                "strike": market.strike,
                "strikeLabel": market.strike_label,
                "actual": market.actual,
                "actualLabel": "YES" if market.actual == 1 else "NO",
                "btcPrediction": context["btcPrediction"],
                "btcClose": context.get("btcClose"),
                "priceDistancePct": price_distance,
                "return1m": context.get("return1m"),
                "return5m": context.get("return5m"),
                "return15m": context.get("return15m"),
                "return60m": context.get("return60m"),
                "realizedVol15m": context.get("realizedVol15m"),
                "realizedVol60m": context.get("realizedVol60m"),
                "rsi14": context.get("rsi14"),
                "macdHist": context.get("macdHist"),
                "bollingerB": context.get("bollingerB"),
                "vwapDeviationPct": context.get("vwapDeviationPct"),
                "volumeSpikeMultiplier": context.get("volumeSpikeMultiplier"),
                "candleSamples": context.get("candleSamples"),
                "source": "stored-kalshi-btc-candle-backfill",
                "payload": {
                    "kalshiMarket": market.market,
                    "indicatorSource": context.get("indicatorSource"),
                    "leakageGuard": "features use candles at or before prediction_ts only",
                },
            })
        return rows

    def _feature_context(
        self,
        candles: list[BtcMinuteCandle],
        candle_ts: list[int],
        prediction_ts: int,
        close_ts: int,
    ) -> dict[str, Any] | None:
        pred_idx = bisect.bisect_right(candle_ts, prediction_ts) - 1
        if pred_idx < 19:
            return None
        close_idx = bisect.bisect_right(candle_ts, close_ts) - 1
        btc_prediction = candles[pred_idx].close
        if btc_prediction <= 0:
            return None
        btc_close = candles[close_idx].close if close_idx >= 0 else None
        indicator_window = candles[max(0, pred_idx - 179):pred_idx + 1]
        indicators = btc_indicator_snapshot(indicator_window, source="stored-historical-btc-1m")
        volume_spike = indicators.get("volumeSpike") if isinstance(indicators.get("volumeSpike"), dict) else {}
        return {
            "btcPrediction": btc_prediction,
            "btcClose": btc_close,
            "return1m": self._fast_log_return(candles, candle_ts, prediction_ts, 60),
            "return5m": self._fast_log_return(candles, candle_ts, prediction_ts, 5 * 60),
            "return15m": self._fast_log_return(candles, candle_ts, prediction_ts, 15 * 60),
            "return60m": self._fast_log_return(candles, candle_ts, prediction_ts, 60 * 60),
            "realizedVol15m": self._fast_realized_vol(candles, candle_ts, prediction_ts, 15 * 60),
            "realizedVol60m": self._fast_realized_vol(candles, candle_ts, prediction_ts, 60 * 60),
            "rsi14": indicators.get("rsi14"),
            "macdHist": indicators.get("macdHist"),
            "bollingerB": indicators.get("bollingerB"),
            "vwapDeviationPct": indicators.get("vwapDeviationPct"),
            "volumeSpikeMultiplier": volume_spike.get("multiplier"),
            "candleSamples": len(indicator_window),
            "indicatorSource": indicators.get("source"),
        }

    @staticmethod
    def _fast_log_return(
        candles: list[BtcMinuteCandle],
        candle_ts: list[int],
        now_ts: int,
        lookback_seconds: int,
    ) -> float | None:
        latest_idx = bisect.bisect_right(candle_ts, now_ts) - 1
        previous_idx = bisect.bisect_right(candle_ts, now_ts - lookback_seconds) - 1
        if latest_idx < 0 or previous_idx < 0:
            return None
        latest = candles[latest_idx]
        previous = candles[previous_idx]
        if latest.close <= 0 or previous.close <= 0:
            return None
        return math.log(latest.close / previous.close)

    @staticmethod
    def _fast_realized_vol(
        candles: list[BtcMinuteCandle],
        candle_ts: list[int],
        now_ts: int,
        lookback_seconds: int,
    ) -> float | None:
        start_idx = bisect.bisect_left(candle_ts, now_ts - lookback_seconds)
        end_idx = bisect.bisect_right(candle_ts, now_ts)
        window = candles[start_idx:end_idx]
        if len(window) < 3:
            return None
        returns = [
            math.log(window[i].close / window[i - 1].close)
            for i in range(1, len(window))
            if window[i - 1].close > 0 and window[i].close > 0
        ]
        if not returns:
            return None
        return math.sqrt(sum(value * value for value in returns) / len(returns))

    def _outcome_row(self, market: BackfillMarket) -> dict[str, Any]:
        return {
            "ticker": market.ticker,
            "eventTicker": market.event_ticker,
            "seriesTicker": market.series_ticker,
            "title": market.market.get("title") or "",
            "closeTime": market.close_time,
            "strike": market.strike,
            "strikeLabel": market.strike_label,
            "actual": market.actual,
            "actualLabel": "YES" if market.actual == 1 else "NO",
            "kalshiStatus": market.market.get("status") or "",
            "kalshiResult": market.market.get("result") or "",
            "payload": market.market,
        }

    def _result(
        self,
        days: int,
        start_ts: int,
        end_ts: int,
        markets: list[BackfillMarket],
        feature_rows: int,
        written: int,
        fetched_candles: int,
    ) -> dict[str, Any]:
        stats = self.store.backfill_feature_stats()
        by_series: dict[str, dict[str, Any]] = {}
        for market in markets:
            item = by_series.setdefault(market.series_ticker, {"events": set(), "markets": 0})
            item["events"].add(market.event_ticker)
            item["markets"] += 1
        series_summary = {
            key: {"events": len(value["events"]), "markets": value["markets"]}
            for key, value in by_series.items()
        }
        payload = {
            "ok": True,
            "daysRequested": days,
            "startTs": start_ts,
            "endTs": end_ts,
            "marketsFound": len(markets),
            "featureRowsBuilt": feature_rows,
            "featureRowsWritten": written,
            "btcCandlesFetched": fetched_candles,
            "series": series_summary,
            "storedFeatureStats": stats,
            "updatedAt": int(time.time()),
        }
        self._status({"phase": "complete", **payload})
        return payload

    def _stored_result(
        self,
        days: int,
        start_ts: int,
        end_ts: int,
        markets: list[BackfillMarket],
        feature_rows: int,
        written: int,
        source: str,
    ) -> dict[str, Any]:
        stats = self.store.backfill_feature_stats()
        by_series: dict[str, dict[str, Any]] = {}
        for market in markets:
            item = by_series.setdefault(market.series_ticker, {"events": set(), "markets": 0})
            item["events"].add(market.event_ticker)
            item["markets"] += 1
        payload = {
            "ok": True,
            "source": source,
            "daysRequested": days,
            "startTs": start_ts,
            "endTs": end_ts,
            "marketsFound": len(markets),
            "featureRowsBuilt": feature_rows,
            "featureRowsWritten": written,
            "btcCandlesFetched": 0,
            "series": {
                key: {"events": len(value["events"]), "markets": value["markets"]}
                for key, value in by_series.items()
            },
            "storedFeatureStats": stats,
            "updatedAt": int(time.time()),
        }
        self._status({"phase": "complete", **payload})
        return payload

    def _dedupe_markets(self, markets: list[BackfillMarket]) -> list[BackfillMarket]:
        by_ticker: dict[str, BackfillMarket] = {}
        for market in markets:
            by_ticker[market.ticker] = market
        return sorted(by_ticker.values(), key=lambda item: (item.close_ts, item.series_ticker, item.ticker))

    def _status(self, payload: dict[str, Any]) -> None:
        if self.status_callback:
            self.status_callback({**payload, "updatedAt": int(time.time())})


def fetch_binance_1m_candles_range(start_ts: int, end_ts: int, symbol: str = "BTCUSDT", timeout: float = 8.0) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({
        "symbol": symbol.upper(),
        "interval": "1m",
        "startTime": int(start_ts) * 1000,
        "endTime": int(end_ts) * 1000,
        "limit": 1000,
    })
    rows = get_json(f"https://api.binance.com/api/v3/klines?{params}", timeout=timeout)
    candles = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, list) or len(row) < 6:
            continue
        ts = _int(row[0])
        close = _float(row[4])
        if ts is None or close is None or close <= 0:
            continue
        candles.append({
            "ts": ts // 1000,
            "open": _float(row[1]),
            "high": _float(row[2]),
            "low": _float(row[3]),
            "close": close,
            "volume": _float(row[5]) or 0.0,
            "source": f"binance-{symbol.lower()}-1m",
        })
    return candles


def fetch_coinbase_1m_candles_range(start_ts: int, end_ts: int, product_id: str = "BTC-USD", timeout: float = 8.0) -> list[dict[str, Any]]:
    candles_by_ts: dict[int, dict[str, Any]] = {}
    chunk_start = int(start_ts)
    # Coinbase rejects 1-minute candle requests above 300 buckets.
    max_chunk_seconds = 299 * 60
    while chunk_start <= int(end_ts):
        chunk_end = min(int(end_ts), chunk_start + max_chunk_seconds)
        params = urllib.parse.urlencode({
            "granularity": 60,
            "start": datetime.fromtimestamp(chunk_start, timezone.utc).isoformat(),
            "end": datetime.fromtimestamp(chunk_end, timezone.utc).isoformat(),
        })
        rows = get_json(f"https://api.exchange.coinbase.com/products/{product_id}/candles?{params}", timeout=timeout)
        for row in normalize_coinbase_candles(rows if isinstance(rows, list) else []):
            ts = _int(row.get("ts"))
            close = _float(row.get("close"))
            if ts is None or close is None or close <= 0:
                continue
            candles_by_ts[int(ts)] = {
                "ts": int(ts),
                "open": _float(row.get("open")),
                "high": _float(row.get("high")),
                "low": _float(row.get("low")),
                "close": close,
                "volume": _float(row.get("volume")) or 0.0,
                "source": f"coinbase-{product_id.lower()}-1m",
            }
        chunk_start = chunk_end + 60
        if chunk_start <= int(end_ts):
            time.sleep(0.04)
    return [candles_by_ts[ts] for ts in sorted(candles_by_ts)]


def main() -> None:
    from pathlib import Path

    from .settings import load_settings

    parser = argparse.ArgumentParser(description="Backfill Kalshi BTC historical outcomes and BTC candle features.")
    parser.add_argument("--days", type=int, default=30, help="History window to backfill. Clamped to 1-90 days.")
    parser.add_argument("--series", default="KXBTC15M,KXBTCD", help="Comma-separated Kalshi series tickers.")
    parser.add_argument("--max-events-per-series", type=int, default=None, help="Optional safety limit while testing.")
    parser.add_argument("--from-store", action="store_true", help="Build feature rows from stored SQLite Kalshi markets and BTC candles without network calls.")
    parser.add_argument("--incremental", action="store_true", help="Build missing stored feature rows and fetch only the BTC candles needed for those rows.")
    parser.add_argument("--include-existing", action="store_true", help="Rebuild rows even when historical_backfill_features already has that ticker.")
    parser.add_argument("--max-markets", type=int, default=None, help="Optional max stored markets to convert when --from-store is used.")
    args = parser.parse_args()

    settings = load_settings()
    store = TenDayStore(Path(settings.database_path), settings.data_retention_days)
    client = KalshiClient(settings.kalshi_api_base)

    def report(status: dict[str, Any]) -> None:
        print(status)

    job = HistoricalBackfillJob(client, store, status_callback=report)
    series = tuple(item.strip().upper() for item in args.series.split(",") if item.strip())
    if args.incremental:
        result = job.run_incremental_from_store(
            days=args.days,
            series=series,
            max_markets=args.max_markets,
        )
    elif args.from_store:
        result = job.run_from_store(
            days=args.days,
            series=series,
            max_markets=args.max_markets,
            missing_only=not args.include_existing,
        )
    else:
        result = job.run(
            days=args.days,
            series=series,
            max_events_per_series=args.max_events_per_series,
        )
    print(result)


def _last_at_or_before(candles: list[BtcMinuteCandle], ts: int) -> BtcMinuteCandle | None:
    latest = None
    for candle in candles:
        if candle.ts <= ts:
            latest = candle
        else:
            break
    return latest


def _log_return(candles: list[BtcMinuteCandle], now_ts: int, lookback_seconds: int) -> float | None:
    latest = _last_at_or_before(candles, now_ts)
    previous = _last_at_or_before(candles, now_ts - lookback_seconds)
    if not latest or not previous or latest.close <= 0 or previous.close <= 0:
        return None
    return math.log(latest.close / previous.close)


def _realized_vol(candles: list[BtcMinuteCandle], now_ts: int, lookback_seconds: int) -> float | None:
    cutoff = now_ts - lookback_seconds
    window = [c for c in candles if cutoff <= c.ts <= now_ts and c.close > 0]
    if len(window) < 3:
        return None
    returns = [
        math.log(window[i].close / window[i - 1].close)
        for i in range(1, len(window))
        if window[i - 1].close > 0 and window[i].close > 0
    ]
    if not returns:
        return None
    return math.sqrt(sum(value * value for value in returns) / len(returns))


def _actual_from_market_result(market: dict[str, Any]) -> int | None:
    result = str(market.get("result") or "").lower()
    if result == "yes":
        return 1
    if result == "no":
        return 0
    settlement = _float(market.get("settlement_value_dollars"))
    if settlement is not None:
        return 1 if settlement >= 0.5 else 0
    return None


def _strike_from_market(market: dict[str, Any]) -> float | None:
    for key in ("floor_strike", "cap_strike"):
        value = _float(market.get(key))
        if value is not None:
            return value
    ticker = str(market.get("ticker", ""))
    if "-T" in ticker:
        return _float(ticker.rsplit("-T", 1)[-1])
    return None


def _strike_label(market: dict[str, Any], strike: float | None) -> str:
    label = str(market.get("yes_sub_title") or market.get("subtitle") or market.get("no_sub_title") or "").strip()
    if label:
        return label
    if strike is not None:
        return f"${strike:,.2f}"
    return "Strike unavailable"


def _parse_ts(value: Any) -> int | None:
    if not value:
        return None
    try:
        if isinstance(value, (int, float)):
            return int(value)
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        return None


def _minute_floor(value: int) -> int:
    return int(value) - (int(value) % 60)


def _float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    try:
        if value in (None, ""):
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    main()
