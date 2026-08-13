from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from .http import HttpError, get_json


BTC_TERMS = ("bitcoin", "btc", "xbt")
BTC_SERIES = ("KXBTC15M", "KXBTCD", "KXBTC")


@dataclass
class MarketSelection:
    ticker: str
    event_ticker: str
    title: str
    close_time: str
    yes_bid: float | None
    yes_ask: float | None
    last_price: float | None
    liquidity: float | None
    source: str
    series_ticker: str


class KalshiClient:
    def __init__(self, api_base: str):
        self.api_base = api_base.rstrip("/")

    def list_markets(self, limit: int = 200, status: str = "open", cursor: str | None = None) -> dict[str, Any]:
        params = {"limit": limit, "status": status}
        if cursor:
            params["cursor"] = cursor
        return get_json(f"{self.api_base}/markets", params)

    def get_market(self, ticker: str) -> dict[str, Any]:
        return get_json(f"{self.api_base}/markets/{ticker}")

    def market_history(self, ticker: str, limit: int) -> list[dict[str, Any]]:
        payload = get_json(f"{self.api_base}/markets/{ticker}/history", {"limit": limit})
        return payload.get("history") or payload.get("market_history") or payload.get("data") or []

    def list_events(self, series_ticker: str, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
        params = {"series_ticker": series_ticker, "limit": limit}
        if cursor:
            params["cursor"] = cursor
        return get_json(f"{self.api_base}/events", params)

    def get_event(self, event_ticker: str) -> dict[str, Any]:
        return get_json(f"{self.api_base}/events/{event_ticker}")

    def discover_btc_market(self, pages: int = 8) -> MarketSelection:
        series_selection = self._discover_from_btc_series()
        if series_selection:
            return series_selection
        cursor = None
        candidates: list[dict[str, Any]] = []
        for _ in range(pages):
            payload = self.list_markets(limit=200, status="open", cursor=cursor)
            markets = payload.get("markets", [])
            candidates.extend(markets)
            cursor = payload.get("cursor")
            if not cursor:
                break
        scored = [(self._score_market(market), market) for market in candidates]
        scored = [(score, market) for score, market in scored if score >= 10]
        scored.sort(key=lambda item: item[0], reverse=True)
        if not scored:
            raise HttpError("No open Kalshi BTC/Bitcoin market found. Set KALSHI_MARKET_TICKER to a specific ticker.")
        return self._to_selection(scored[0][1], "auto-discovered")

    def list_btc_markets(self, ticker_filters: tuple[str, ...], limit: int = 200) -> list[MarketSelection]:
        markets = []
        try:
            payload = self.list_markets(limit=limit, status="open")
            for market in payload.get("markets", []):
                if self._matches_filters(market, ticker_filters):
                    markets.append(self._to_selection(market, "filtered-markets"))
        except HttpError:
            pass
        if markets:
            return self._sort_live_markets(markets, limit)
        for series in BTC_SERIES:
            try:
                for event in self.list_events(series_ticker=series, limit=20).get("events", []):
                    detail = self.get_event(str(event.get("event_ticker", "")))
                    for market in detail.get("markets", []):
                        markets.append(self._to_selection(market, "btc-series"))
            except HttpError:
                continue
        return self._sort_live_markets(markets, limit)

    def _sort_live_markets(self, markets: list[MarketSelection], limit: int) -> list[MarketSelection]:
        now = time.time()
        return sorted(markets, key=lambda market: self._live_market_sort_key(market, now))[:limit]

    def _live_market_sort_key(self, market: MarketSelection, now: float) -> tuple[float, float, float, float]:
        close_ts = self._parse_ts(market.close_time)
        if close_ts is None:
            live_penalty = 2.0
            closeness = 10**9
        else:
            delta = close_ts - now
            live_penalty = 0.0 if delta >= -300 else 1.0
            closeness = abs(delta)
        has_quotes = 0.0 if market.yes_bid is not None and market.yes_ask is not None else 1.0
        liquidity = -(market.liquidity or 0.0)
        return (live_penalty, closeness, has_quotes, liquidity)

    def _discover_from_btc_series(self) -> MarketSelection | None:
        best: tuple[float, dict[str, Any]] | None = None
        for series in BTC_SERIES:
            try:
                events = self.list_events(series_ticker=series, limit=20).get("events", [])
            except HttpError:
                continue
            for event in events:
                try:
                    detail = self.get_event(str(event.get("event_ticker", "")))
                except HttpError:
                    continue
                for market in detail.get("markets", []):
                    score = self._score_series_market(market, series)
                    if best is None or score > best[0]:
                        best = (score, market)
        if best is None:
            return None
        return self._to_selection(best[1], "btc-series")

    def select_market(self, ticker: str | None = None) -> MarketSelection:
        if ticker:
            payload = self.get_market(ticker)
            return self._to_selection(payload.get("market", payload), "configured")
        return self.discover_btc_market()

    def market_candlesticks(self, market_ticker: str, series_ticker: str, start_ts: int, end_ts: int, period_interval: int) -> dict[str, Any]:
        routes = [
            f"{self.api_base}/series/{series_ticker}/markets/{market_ticker}/candlesticks",
            f"{self.api_base}/series/{series_ticker}/markets/{market_ticker}/candlesticks/",
            f"{self.api_base}/markets/{market_ticker}/candlesticks",
            f"{self.api_base}/market/{market_ticker}/candlesticks",
        ]
        errors = []
        for route in routes:
            try:
                return get_json(route, {
                    "start_ts": start_ts,
                    "end_ts": end_ts,
                    "period_interval": period_interval,
                })
            except HttpError as exc:
                errors.append(str(exc))
        raise HttpError("Kalshi candlestick endpoint failed. " + " | ".join(errors))

    def load_market_candles(self, market_ticker: str, series_ticker: str, lookback_days: int, period_interval: int) -> list[dict[str, Any]]:
        end_ts = int(time.time())
        start_ts = end_ts - lookback_days * 24 * 60 * 60
        payload = self.market_candlesticks(market_ticker, series_ticker, start_ts, end_ts, period_interval)
        return payload.get("candlesticks") or payload.get("candles") or payload.get("data") or []

    def _score_market(self, market: dict[str, Any]) -> float:
        text = " ".join(str(market.get(key, "")) for key in ("ticker", "event_ticker", "title", "yes_sub_title", "rules_primary")).lower()
        ticker = str(market.get("ticker", "")).upper()
        event_ticker = str(market.get("event_ticker", "")).upper()
        if ticker.startswith("KXMVE") or event_ticker.startswith("KXMVE"):
            return 0.0
        score = 0.0
        if ticker.startswith(("KXBTC", "KXBTCD", "KXETH", "KXCRYPTO")) or event_ticker.startswith(("KXBTC", "KXBTCD", "KXETH", "KXCRYPTO")):
            score += 14.0
        for term in BTC_TERMS:
            if term in text:
                score += 10.0
        if "price" in text or "above" in text or "greater" in text:
            score += 3.0
        if market.get("status") == "open":
            score += 2.0
        score += self._float(market.get("liquidity_dollars")) or 0.0
        return score

    def _matches_filters(self, market: dict[str, Any], ticker_filters: tuple[str, ...]) -> bool:
        text = " ".join(str(market.get(key, "")) for key in ("ticker", "event_ticker", "title", "yes_sub_title", "rules_primary")).upper()
        if text.startswith("KXMVE"):
            return False
        return any(token in text for token in ticker_filters)

    def _score_series_market(self, market: dict[str, Any], series: str) -> float:
        score = 20.0
        now = time.time()
        close_ts = self._parse_ts(market.get("close_time"))
        open_ts = self._parse_ts(market.get("open_time"))
        if open_ts and open_ts <= now:
            score += 8.0
        if close_ts and close_ts >= now:
            score += max(0.0, 7.0 - ((close_ts - now) / 86400.0))
        if self._float(market.get("yes_bid_dollars")) and self._float(market.get("yes_ask_dollars")):
            score += 5.0
        score += min(5.0, self._float(market.get("liquidity_dollars")) or 0.0)
        if series == "KXBTCD":
            score += 2.0
        return score

    def _to_selection(self, market: dict[str, Any], source: str) -> MarketSelection:
        return MarketSelection(
            ticker=str(market.get("ticker", "")),
            event_ticker=str(market.get("event_ticker", "")),
            title=str(market.get("title", "")),
            close_time=str(market.get("close_time", "")),
            yes_bid=self._float(market.get("yes_bid_dollars")),
            yes_ask=self._float(market.get("yes_ask_dollars")),
            last_price=self._float(market.get("last_price_dollars")),
            liquidity=self._float(market.get("liquidity_dollars")),
            source=source,
            series_ticker=str(market.get("series_ticker") or market.get("event_ticker", "").split("-")[0]),
        )

    @staticmethod
    def _float(value: Any) -> float | None:
        try:
            if value in (None, ""):
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _parse_ts(value: Any) -> float | None:
        if not value:
            return None
        try:
            from datetime import datetime

            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            return None
