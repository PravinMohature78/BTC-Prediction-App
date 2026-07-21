from __future__ import annotations

import math
import random
import time
from dataclasses import asdict, dataclass
from typing import Any

from .kalshi_client import MarketSelection


@dataclass
class HistoryPoint:
    ts: int
    yes: float
    volume: float


def summarize_markets(markets: list[MarketSelection], histories: dict[str, list[HistoryPoint]], lookback_days: int) -> dict[str, Any]:
    yes_values = [_market_yes(market) for market in markets]
    yes_values = [value for value in yes_values if value is not None]
    avg_yes = _avg(yes_values, 0.5)
    total_volume = sum((market.liquidity or 0.0) for market in markets)
    for points in histories.values():
        total_volume += sum(point.volume for point in points)
    resolved = sum(1 for market in markets if getattr(market, "result", "") not in ("", None))
    vol_values = []
    for points in histories.values():
        points = sorted(points, key=lambda p: p.ts)
        vol_values.extend(abs(points[i].yes - points[i - 1].yes) for i in range(1, len(points)))
    vol_idx = _avg(vol_values, 0.0) * 100
    return {
        "contractsScanned": len(markets),
        "historyContractsScanned": len(histories),
        "avgYes": round(avg_yes * 100, 2),
        "avgNo": round((1.0 - avg_yes) * 100, 2),
        "totalVolume": round(total_volume, 2),
        "avgDailyVolume": round(total_volume / max(1, lookback_days), 2),
        "marketResolutionRate": round((resolved / max(1, len(markets))) * 100, 2),
        "impliedVolatilityIndex": round(vol_idx, 2),
        "thirtyDayYesBias": "bullish" if avg_yes >= 0.54 else "bearish" if avg_yes <= 0.46 else "neutral",
        "markets": [asdict(market) for market in markets[:10]],
    }


def parse_history(raw: list[dict[str, Any]], cutoff_ts: int) -> list[HistoryPoint]:
    points: list[HistoryPoint] = []
    for row in raw:
        ts = _timestamp(row.get("created_time") or row.get("ts") or row.get("time") or row.get("timestamp"))
        if ts is None or ts < cutoff_ts:
            continue
        yes = _price(row.get("yes_price") or row.get("price") or row.get("yes") or row.get("yes_bid") or row.get("yes_ask"))
        if yes is None:
            continue
        volume = _float(row.get("volume") or row.get("volume_fp") or row.get("count")) or 0.0
        points.append(HistoryPoint(ts=ts, yes=yes, volume=volume))
    return sorted(points, key=lambda p: p.ts)


def simulated_summary() -> dict[str, Any]:
    avg_yes = random.uniform(48, 62)
    total_volume = random.uniform(8200, 13200)
    return {
        "contractsScanned": random.randint(23, 35),
        "historyContractsScanned": 0,
        "avgYes": round(avg_yes, 2),
        "avgNo": round(100 - avg_yes, 2),
        "totalVolume": round(total_volume, 2),
        "avgDailyVolume": round(total_volume / 30, 2),
        "marketResolutionRate": round(random.uniform(82, 94), 2),
        "impliedVolatilityIndex": round(random.uniform(2.1, 3.9), 2),
        "thirtyDayYesBias": "bullish" if avg_yes >= 54 else "bearish" if avg_yes <= 46 else "neutral",
        "markets": [],
        "simulated": True,
    }


def _market_yes(market: MarketSelection) -> float | None:
    values = [v for v in (market.yes_bid, market.yes_ask, market.last_price) if v is not None and v > 0]
    if not values:
        return None
    return max(0.0, min(1.0, sum(values) / len(values)))


def _avg(values: list[float], default: float) -> float:
    return sum(values) / len(values) if values else default


def _price(value: Any) -> float | None:
    number = _float(value)
    if number is None:
        return None
    if number > 1:
        number /= 100.0
    return max(0.0, min(1.0, number))


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _timestamp(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        pass
    try:
        from datetime import datetime

        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        return None
