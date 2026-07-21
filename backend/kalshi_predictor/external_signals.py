from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request
from typing import Any


USER_AGENT = "kalshi-btc-predictor/1.0"


def fetch_trade_flow_imbalance(symbol: str = "BTCUSDT", lookback_seconds: int = 60, timeout: float = 5.0) -> dict[str, Any]:
    """
    Return recent Binance buy/sell flow imbalance.

    Positive imbalance means more taker buy volume than taker sell volume.
    Every failure returns a neutral fallback so prediction never blocks on this signal.
    """
    fallback = {"imbalance": 0.0, "buy_vol": 0.0, "sell_vol": 0.0, "label": "neutral", "source": "binance-aggtrades"}
    try:
        lookback_seconds = max(5, min(300, int(lookback_seconds or 60)))
        params = urllib.parse.urlencode({"symbol": symbol.upper(), "limit": 500})
        request = urllib.request.Request(
            f"https://api.binance.com/api/v3/aggTrades?{params}",
            headers={"User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - public market data endpoint
            rows = json.loads(response.read().decode("utf-8"))
        cutoff_ms = int((time.time() - lookback_seconds) * 1000)
        buy_vol = 0.0
        sell_vol = 0.0
        for row in rows if isinstance(rows, list) else []:
            trade_ts = _int(row.get("T"))
            if trade_ts is None or trade_ts < cutoff_ms:
                continue
            quantity = _float(row.get("q")) or 0.0
            if quantity <= 0:
                continue
            if bool(row.get("m")):
                sell_vol += quantity
            else:
                buy_vol += quantity
        total = buy_vol + sell_vol
        imbalance = 0.0 if total <= 0 else (buy_vol - sell_vol) / total
        imbalance = _clamp(imbalance, -1.0, 1.0)
        if imbalance > 0.30:
            label = "strong_buy"
        elif imbalance > 0.10:
            label = "buy"
        elif imbalance < -0.30:
            label = "strong_sell"
        elif imbalance < -0.10:
            label = "sell"
        else:
            label = "neutral"
        return {
            "imbalance": round(imbalance, 4),
            "buy_vol": round(buy_vol, 8),
            "sell_vol": round(sell_vol, 8),
            "label": label,
            "source": "binance-aggtrades",
            "lookbackSeconds": lookback_seconds,
        }
    except Exception:  # noqa: BLE001
        return fallback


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


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
