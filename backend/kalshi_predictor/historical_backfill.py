from __future__ import annotations

import argparse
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
    params = urllib.parse.urlencode({
        "granularity": 60,
        "start": datetime.fromtimestamp(int(start_ts), timezone.utc).isoformat(),
        "end": datetime.fromtimestamp(int(end_ts), timezone.utc).isoformat(),
    })
    rows = get_json(f"https://api.exchange.coinbase.com/products/{product_id}/candles?{params}", timeout=timeout)
    candles = []
    for row in normalize_coinbase_candles(rows if isinstance(rows, list) else []):
        ts = _int(row.get("ts"))
        close = _float(row.get("close"))
        if ts is None or close is None or close <= 0:
            continue
        candles.append({
            "ts": ts,
            "open": _float(row.get("open")),
            "high": _float(row.get("high")),
            "low": _float(row.get("low")),
            "close": close,
            "volume": _float(row.get("volume")) or 0.0,
            "source": f"coinbase-{product_id.lower()}-1m",
        })
    return candles


def main() -> None:
    from pathlib import Path

    from .settings import load_settings

    parser = argparse.ArgumentParser(description="Backfill Kalshi BTC historical outcomes and BTC candle features.")
    parser.add_argument("--days", type=int, default=30, help="History window to backfill. Clamped to 1-90 days.")
    parser.add_argument("--series", default="KXBTC15M,KXBTCD", help="Comma-separated Kalshi series tickers.")
    parser.add_argument("--max-events-per-series", type=int, default=None, help="Optional safety limit while testing.")
    args = parser.parse_args()

    settings = load_settings()
    store = TenDayStore(Path(settings.database_path), settings.data_retention_days)
    client = KalshiClient(settings.kalshi_api_base)

    def report(status: dict[str, Any]) -> None:
        print(status)

    job = HistoricalBackfillJob(client, store, status_callback=report)
    result = job.run(
        days=args.days,
        series=tuple(item.strip().upper() for item in args.series.split(",") if item.strip()),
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
