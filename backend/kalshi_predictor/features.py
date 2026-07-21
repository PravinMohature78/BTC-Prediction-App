from __future__ import annotations

import json
import math
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any


@dataclass
class Candle:
    ts: int
    yes_open: float
    yes_high: float
    yes_low: float
    yes_close: float
    volume: float
    price_distance_pct: float | None = None
    order_book_imbalance: float | None = None
    btc_return_1m: float | None = None
    btc_return_5m: float | None = None
    btc_rsi_14: float | None = None
    btc_macd_hist: float | None = None


@dataclass
class BtcMinuteCandle:
    ts: int
    close: float
    open: float | None = None
    high: float | None = None
    low: float | None = None
    volume: float = 0.0


def normalize_coinbase_candles(raw: list[Any]) -> list[dict[str, Any]]:
    """
    Normalize Coinbase candle rows to the app's standard BTC candle shape.

    Coinbase exchange rows are:
        [timestamp_seconds, low, high, open, close, volume]
    Coinbase brokerage rows are dicts with:
        {"start": seconds, "low", "high", "open", "close", "volume"}

    Returns oldest-first rows with millisecond close_time. Never raises.
    """
    result: list[dict[str, Any]] = []
    try:
        for row in raw if isinstance(raw, list) else []:
            if isinstance(row, dict):
                ts = _int(_pick(row, "start", "timestamp", "time", "ts"))
                low = _float(row.get("low"))
                high = _float(row.get("high"))
                opened = _float(row.get("open"))
                close = _float(row.get("close"))
                volume = _float(row.get("volume")) or 0.0
            elif isinstance(row, (list, tuple)) and len(row) >= 6:
                ts = _int(row[0])
                low = _float(row[1])
                high = _float(row[2])
                opened = _float(row[3])
                close = _float(row[4])
                volume = _float(row[5]) or 0.0
            else:
                continue
            if ts is None or close is None or close <= 0:
                continue
            ts_ms = ts if ts > 10_000_000_000 else ts * 1000
            result.append({
                "open": opened if opened is not None else close,
                "high": high if high is not None else close,
                "low": low if low is not None else close,
                "close": close,
                "volume": volume,
                "close_time": ts_ms,
                "ts": ts_ms // 1000,
                "source": "coinbase-btc-usd-1m",
            })
        result.sort(key=lambda item: int(item.get("close_time") or 0))
        return result
    except Exception:  # noqa: BLE001
        return []


def normalize_binance_candles(raw: list[Any]) -> list[dict[str, Any]]:
    """
    Normalize Binance kline rows to the app's standard BTC candle shape.

    Binance rows are:
        [open_time_ms, open, high, low, close, volume, close_time_ms, ...]

    Returns oldest-first rows. Never raises.
    """
    result: list[dict[str, Any]] = []
    try:
        for row in raw if isinstance(raw, list) else []:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            opened = _float(row[1])
            high = _float(row[2])
            low = _float(row[3])
            close = _float(row[4])
            volume = _float(row[5]) or 0.0
            close_time = _int(row[6]) if len(row) > 6 else None
            open_time = _int(row[0])
            if close is None or close <= 0:
                continue
            ts_ms = close_time or ((open_time or 0) + 60_000)
            if ts_ms <= 0:
                continue
            result.append({
                "open": opened if opened is not None else close,
                "high": high if high is not None else close,
                "low": low if low is not None else close,
                "close": close,
                "volume": volume,
                "close_time": ts_ms,
                "ts": ts_ms // 1000,
                "source": "binance-btcusdt-1m",
            })
        result.sort(key=lambda item: int(item.get("close_time") or 0))
        return result
    except Exception:  # noqa: BLE001
        return []


def normalize_candles(raw: list[dict[str, Any]]) -> list[Candle]:
    candles: list[Candle] = []
    for row in raw:
        price = _pick(row, "yes_close", "close", "price", "last_price", "yes_bid_close", "yes_ask_close")
        opened = _pick(row, "yes_open", "open")
        high_value = _pick(row, "yes_high", "high")
        low_value = _pick(row, "yes_low", "low")
        if isinstance(row.get("yes"), dict):
            price = price if price is not None else _pick(row["yes"], "close", "price", "close_dollars")
            opened = opened if opened is not None else _pick(row["yes"], "open", "open_dollars")
            high_value = high_value if high_value is not None else _pick(row["yes"], "high", "high_dollars")
            low_value = low_value if low_value is not None else _pick(row["yes"], "low", "low_dollars")
        bid = row.get("yes_bid") if isinstance(row.get("yes_bid"), dict) else {}
        ask = row.get("yes_ask") if isinstance(row.get("yes_ask"), dict) else {}
        if price is None:
            price = _mid(_pick(bid, "close", "close_dollars"), _pick(ask, "close", "close_dollars"))
        if opened is None:
            opened = _mid(_pick(bid, "open", "open_dollars"), _pick(ask, "open", "open_dollars"))
        if high_value is None:
            high_value = _mid(_pick(bid, "high", "high_dollars"), _pick(ask, "high", "high_dollars"))
        if low_value is None:
            low_value = _mid(_pick(bid, "low", "low_dollars"), _pick(ask, "low", "low_dollars"))
        close = _as_probability(price)
        if close is None:
            continue
        opened = _as_probability(opened) or close
        high = _as_probability(high_value) or max(opened, close)
        low = _as_probability(low_value) or min(opened, close)
        ts = _int(_pick(row, "ts", "time", "timestamp", "start_ts", "end_ts", "end_period_ts", "start_period_ts"))
        if ts is None:
            continue
        volume = _float(_pick(row, "volume", "volume_fp", "yes_volume")) or 0.0
        candles.append(Candle(
            ts=ts,
            yes_open=opened,
            yes_high=high,
            yes_low=low,
            yes_close=close,
            volume=volume,
            price_distance_pct=_float(row.get("price_distance_pct")),
            order_book_imbalance=_float(row.get("order_book_imbalance")),
            btc_return_1m=_float(row.get("btc_return_1m")),
            btc_return_5m=_float(row.get("btc_return_5m")),
            btc_rsi_14=_float(row.get("btc_rsi_14")),
            btc_macd_hist=_float(row.get("btc_macd_hist")),
        ))
    by_ts = {c.ts: c for c in candles}
    return [by_ts[ts] for ts in sorted(by_ts)]


def build_rows(candles: list[Candle], horizon_steps: int) -> tuple[list[list[float]], list[float]]:
    xs: list[list[float]] = []
    ys: list[float] = []
    warmup = 48
    for i in range(warmup, len(candles) - horizon_steps):
        xs.append(feature_vector(candles, i))
        ys.append(candles[i + horizon_steps].yes_close - candles[i].yes_close)
    return xs, ys


def feature_vector(
    candles: list[Candle],
    i: int,
    *,
    price_distance_pct: float | None = None,
    order_book_imbalance: float | None = None,
    btc_indicators: dict[str, Any] | None = None,
) -> list[float]:
    c = candles[i]
    indicators = btc_indicators or {}
    def close(back: int) -> float:
        return candles[max(0, i - back)].yes_close
    def diff(back: int) -> float:
        return c.yes_close - close(back)
    def vol(window: int) -> float:
        values = [candles[j].yes_close - candles[j - 1].yes_close for j in range(max(1, i - window + 1), i + 1)]
        return math.sqrt(sum(v * v for v in values) / max(1, len(values)))
    volume_now = math.log1p(max(c.volume, 0.0))
    recent_volume = [math.log1p(max(candles[j].volume, 0.0)) for j in range(max(0, i - 24), i)]
    volume_shift = volume_now - (sum(recent_volume) / len(recent_volume) if recent_volume else volume_now)
    spread = c.yes_high - c.yes_low
    distance = _coalesce(price_distance_pct, c.price_distance_pct, 0.0)
    imbalance = _coalesce(order_book_imbalance, c.order_book_imbalance, 0.0)
    btc_return_1m = _coalesce(_pick(indicators, "return1m", "return_1m"), c.btc_return_1m, 0.0)
    btc_return_5m = _coalesce(_pick(indicators, "return5m", "return_5m"), c.btc_return_5m, 0.0)
    btc_rsi = _coalesce(_pick(indicators, "rsi14", "rsi_14"), c.btc_rsi_14, 50.0)
    btc_macd_hist = _coalesce(_pick(indicators, "macdHist", "macd_hist"), c.btc_macd_hist, 0.0)
    volume_spike = _pick(indicators, "volumeSpike")
    volume_multiplier = _float(volume_spike.get("multiplier")) if isinstance(volume_spike, dict) else None
    bollinger_b = _coalesce(_pick(indicators, "bollingerB", "bollinger_b"), 0.5)
    vwap_deviation_pct = _coalesce(_pick(indicators, "vwapDeviationPct", "vwap_deviation_pct"), 0.0)
    return [
        1.0,
        _norm(c.yes_close - 0.5, 0.25),
        _norm(diff(1), 0.04),
        _norm(diff(3), 0.06),
        _norm(diff(12), 0.12),
        _norm(diff(48), 0.2),
        _norm(vol(12), 0.06),
        _norm(vol(48), 0.1),
        _norm(spread, 0.08),
        _norm(volume_shift, 3.0),
        _norm(distance, 0.5),
        _norm(imbalance, 1.0),
        _norm(btc_return_1m, 0.002),
        _norm(btc_return_5m, 0.006),
        _norm(btc_rsi - 50.0, 25.0),
        _norm(btc_macd_hist, 120.0),
        _norm(bollinger_b - 0.5, 0.5),
        _norm(vwap_deviation_pct, 0.25),
        _norm((volume_multiplier or 1.0) - 1.0, 1.5),
    ]


def fetch_binance_indicator_snapshot(symbol: str = "BTCUSDT", limit: int = 120, timeout: float = 5.0) -> dict[str, Any]:
    candles = load_binance_1m_candles(symbol=symbol, limit=limit, timeout=timeout)
    return btc_indicator_snapshot(candles, source=f"binance-{symbol.lower()}-1m")


def fetch_coinbase_indicator_snapshot(product_id: str = "BTC-USD", limit: int = 120, timeout: float = 5.0) -> dict[str, Any]:
    candles = load_coinbase_1m_candles(product_id=product_id, limit=limit, timeout=timeout)
    return btc_indicator_snapshot(candles, source=f"coinbase-{product_id.lower()}-1m")


def load_binance_1m_candles(symbol: str = "BTCUSDT", limit: int = 120, timeout: float = 5.0) -> list[BtcMinuteCandle]:
    params = urllib.parse.urlencode({
        "symbol": symbol.upper(),
        "interval": "1m",
        "limit": max(30, min(1000, int(limit or 120))),
    })
    request = urllib.request.Request(
        f"https://api.binance.com/api/v3/klines?{params}",
        headers={"User-Agent": "kalshi-btc-predictor/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - public market data endpoint
        rows = json.loads(response.read().decode("utf-8"))
    return _btc_minute_candles_from_normalized(normalize_binance_candles(rows))


def load_coinbase_1m_candles(product_id: str = "BTC-USD", limit: int = 120, timeout: float = 5.0) -> list[BtcMinuteCandle]:
    end = datetime.now(timezone.utc)
    start = end - timedelta(minutes=max(35, min(300, int(limit or 120) + 10)))
    params = urllib.parse.urlencode({
        "granularity": 60,
        "start": start.isoformat(),
        "end": end.isoformat(),
    })
    request = urllib.request.Request(
        f"https://api.exchange.coinbase.com/products/{product_id}/candles?{params}",
        headers={"User-Agent": "kalshi-btc-predictor/1.0"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - public market data endpoint
        rows = json.loads(response.read().decode("utf-8"))
    candles = _btc_minute_candles_from_normalized(normalize_coinbase_candles(rows))
    candles.sort(key=lambda item: item.ts)
    return candles[-max(30, min(1000, int(limit or 120))):]


def _btc_minute_candles_from_normalized(rows: list[dict[str, Any]]) -> list[BtcMinuteCandle]:
    candles: list[BtcMinuteCandle] = []
    for row in rows:
        close = _float(row.get("close"))
        ts = _int(row.get("ts"))
        if ts is None:
            close_time = _int(row.get("close_time"))
            ts = None if close_time is None else close_time // 1000
        if ts is None or close is None or close <= 0:
            continue
        candles.append(BtcMinuteCandle(
            ts=ts,
            close=close,
            open=_float(row.get("open")),
            high=_float(row.get("high")),
            low=_float(row.get("low")),
            volume=_float(row.get("volume")) or 0.0,
        ))
    candles.sort(key=lambda item: item.ts)
    return candles


def get_vol_regime(candles: list[Any]) -> str:
    """
    Classify recent BTC candle volatility. Never returns Unknown.
    """
    try:
        closes = [_candle_number(candle, "close") for candle in candles]
        clean = [value for value in closes if value is not None and value > 0]
        if len(clean) < 6:
            return "Normal"
        returns = [
            abs(math.log(clean[i] / clean[i - 1]))
            for i in range(1, len(clean))
            if clean[i - 1] > 0 and clean[i] > 0
        ]
        if not returns:
            return "Normal"
        recent = returns[-30:]
        realized = math.sqrt(sum(value * value for value in recent) / len(recent))
        if realized >= 0.0018:
            return "High"
        if realized >= 0.0008:
            return "Normal"
        return "Quiet"
    except Exception:  # noqa: BLE001
        return "Normal"


def btc_indicator_snapshot(candles: list[BtcMinuteCandle], source: str = "binance-btcusdt-1m") -> dict[str, Any]:
    closes = [c.close for c in candles if c.close > 0]
    if len(closes) < 30:
        return {
            "available": False,
            "source": source,
            "samples": len(closes),
            "reason": "Not enough 1-minute BTC candles for RSI/MACD.",
        }
    macd, signal, hist = _macd(closes)
    bollinger_b = compute_bollinger_b(closes)
    vwap_deviation_pct = compute_vwap_deviation(candles)
    volume_spike = compute_volume_spike(candles)
    return {
        "available": True,
        "source": source,
        "samples": len(closes),
        "latestTs": candles[-1].ts if candles else None,
        "latestClose": closes[-1],
        "return1m": _log_return(closes, 1),
        "return5m": _log_return(closes, 5),
        "rsi14": _rsi(closes, 14),
        "macd": macd,
        "macdSignal": signal,
        "macdHist": hist,
        "bollingerB": bollinger_b,
        "vwapDeviationPct": vwap_deviation_pct,
        "volumeSpike": volume_spike,
    }


def compute_bollinger_b(closes: list[float], period: int = 20, std_multiplier: float = 2.0) -> float | None:
    values = [_float(value) for value in closes]
    clean = [value for value in values if value is not None and value > 0]
    period = max(2, int(period or 20))
    if len(clean) < period:
        return None
    window = clean[-period:]
    mean = sum(window) / len(window)
    variance = sum((value - mean) ** 2 for value in window) / len(window)
    std = math.sqrt(max(0.0, variance))
    upper = mean + std_multiplier * std
    lower = mean - std_multiplier * std
    if upper == lower:
        return 0.5
    return max(-0.5, min(1.5, (window[-1] - lower) / (upper - lower)))


def compute_vwap_deviation(candles: list[Any]) -> float | None:
    total_volume = 0.0
    total_value = 0.0
    for candle in candles:
        close = _candle_number(candle, "close")
        if close is None or close <= 0:
            continue
        high = _candle_number(candle, "high") or close
        low = _candle_number(candle, "low") or close
        volume = _candle_number(candle, "volume") or 0.0
        if volume <= 0:
            continue
        typical = (high + low + close) / 3.0
        total_value += typical * volume
        total_volume += volume
    latest = _candle_number(candles[-1], "close") if candles else None
    if total_volume <= 0 or latest is None or latest <= 0:
        return None
    vwap = total_value / total_volume
    if vwap <= 0:
        return None
    return (latest - vwap) / vwap * 100.0


def compute_volume_spike(candles: list[Any], window: int = 20) -> dict[str, Any]:
    fallback = {"multiplier": 1.0, "is_spike": False, "label": "normal"}
    try:
        volumes = [_candle_number(candle, "volume") or 0.0 for candle in candles]
        volumes = [max(0.0, value) for value in volumes]
        window = max(3, int(window or 20))
        if len(volumes) < 2:
            return fallback
        current = volumes[-1]
        prior = volumes[-window - 1:-1] if len(volumes) > window else volumes[:-1]
        baseline = sum(prior) / len(prior) if prior else current
        multiplier = current / baseline if baseline > 0 else 1.0
        if multiplier > 2.0:
            label = "spike"
        elif multiplier > 1.4:
            label = "elevated"
        elif multiplier < 0.6:
            label = "low"
        else:
            label = "normal"
        return {
            "multiplier": round(max(0.0, multiplier), 3),
            "is_spike": multiplier > 2.0,
            "label": label,
        }
    except Exception:  # noqa: BLE001
        return fallback


def detect_anomaly(recent_prices: list[float], threshold_pct: float = 0.004, window_size: int = 30) -> bool:
    values = [_float(value) for value in recent_prices]
    clean = [value for value in values if value is not None and value > 0]
    if len(clean) < 2:
        return False
    window_size = max(2, int(window_size or 30))
    window = clean[-window_size:]
    if len(window) < 2 or window[0] <= 0:
        return False
    move_pct = abs(window[-1] - window[0]) / window[0]
    return move_pct > max(0.0, float(threshold_pct or 0.004))


def _pick(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] not in (None, "", {}, []):
            return row[key]
    return None


def _candle_number(candle: Any, key: str) -> float | None:
    if isinstance(candle, dict):
        return _float(candle.get(key))
    return _float(getattr(candle, key, None))


def _coalesce(*values: Any) -> float:
    for value in values:
        number = _float(value)
        if number is not None:
            return number
    return 0.0


def _log_return(values: list[float], back: int) -> float:
    if len(values) <= back or values[-back - 1] <= 0:
        return 0.0
    return math.log(values[-1] / values[-back - 1])


def _rsi(values: list[float], period: int) -> float:
    if len(values) <= period:
        return 50.0
    gains: list[float] = []
    losses: list[float] = []
    for i in range(len(values) - period, len(values)):
        change = values[i] - values[i - 1]
        if change >= 0:
            gains.append(change)
            losses.append(0.0)
        else:
            gains.append(0.0)
            losses.append(abs(change))
    avg_gain = sum(gains) / max(1, period)
    avg_loss = sum(losses) / max(1, period)
    if avg_loss <= 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _macd(values: list[float]) -> tuple[float, float, float]:
    if len(values) < 30:
        return 0.0, 0.0, 0.0
    ema12 = _ema_series(values, 12)
    ema26 = _ema_series(values, 26)
    macd_values = [fast - slow for fast, slow in zip(ema12[-len(ema26):], ema26)]
    signal_values = _ema_series(macd_values, 9)
    macd = macd_values[-1]
    signal = signal_values[-1]
    return macd, signal, macd - signal


def _ema_series(values: list[float], span: int) -> list[float]:
    alpha = 2.0 / (span + 1.0)
    ema = values[0]
    output = [ema]
    for value in values[1:]:
        ema = alpha * value + (1.0 - alpha) * ema
        output.append(ema)
    return output


def _as_probability(value: Any) -> float | None:
    number = _float(value)
    if number is None:
        return None
    if number > 1.0:
        number = number / 100.0
    return max(0.0, min(1.0, number))


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _mid(left: Any, right: Any) -> float | None:
    values = [v for v in (_float(left), _float(right)) if v is not None]
    if not values:
        return None
    return sum(values) / len(values)


def _norm(value: float, scale: float) -> float:
    return max(-5.0, min(5.0, value / scale))
