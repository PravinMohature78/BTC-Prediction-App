from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROMPT_VERSION = "professional-v1"


@dataclass
class TtlCache:
    ttl_seconds: int
    value: Any = None
    updated_at: float = 0.0

    def get(self) -> Any | None:
        if self.value is None or time.time() - self.updated_at > self.ttl_seconds:
            return None
        return self.value

    def set(self, value: Any) -> Any:
        self.value = value
        self.updated_at = time.time()
        return value


def build_professional_prediction(
    *,
    forecast: dict[str, Any],
    contract: dict[str, Any],
    btc_price: dict[str, Any],
    price_action: dict[str, Any],
    btc_indicators: dict[str, Any],
    volatility: dict[str, Any],
    current_yes: float,
    model_yes: float,
    market_yes: float | None,
    strike_yes: float | None,
    action_yes: float | None,
    historical_yes: float | None,
    performance_rows: list[dict[str, Any]],
    event_fee: float,
    generated_at: int | None = None,
    microstructure: dict[str, Any] | None = None,
    session_hour_rate: dict[str, Any] | None = None,
    anomaly_guard: dict[str, Any] | None = None,
    rule_yes: float | None = None,
    confidence_interval: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create calibrated, explainable professional prediction metadata."""
    start = time.time()
    generated_at = int(generated_at or time.time())
    horizon = int(forecast.get("horizonMinutes") or 0)
    features = engineered_features(
        forecast=forecast,
        contract=contract,
        btc_price=btc_price,
        price_action=price_action,
        btc_indicators=btc_indicators,
        volatility=volatility,
        generated_at=generated_at,
        microstructure=microstructure,
        session_hour_rate=session_hour_rate,
        anomaly_guard=anomaly_guard,
        confidence_interval=confidence_interval,
    )
    metrics = historical_metrics(performance_rows, horizon=horizon)
    calibration = self_calibration(model_yes, metrics)
    calibrated_prior = calibration.get("calibratedProbability", model_yes)
    bucket_yes = historical_bucket_probability(model_yes, metrics)
    models = model_votes(
        current_yes=current_yes,
        model_yes=model_yes,
        calibrated_yes=calibrated_prior,
        market_yes=market_yes,
        strike_yes=strike_yes,
        action_yes=action_yes,
        historical_yes=historical_yes,
        bucket_yes=bucket_yes,
        rule_yes=rule_yes,
        features=features,
    )
    ensemble = ensemble_probability(models, metrics)
    posterior = bayesian_posterior(
        prior=ensemble["probability"],
        market=market_yes,
        historical=bucket_yes or historical_yes,
        time_remaining=features["time"]["minutesUntilExpiry"],
        spread=features["market"].get("bidAskSpread"),
        metrics=metrics,
    )
    confidence = confidence_engine(
        models=models,
        metrics=metrics,
        features=features,
        posterior=posterior["probability"],
    )
    explain = explainability(features, models, posterior, confidence)
    suggested = suggested_action(
        posterior["probability"],
        yes_ask=_as_probability(contract.get("yesAsk")),
        no_ask=_as_probability(contract.get("noAsk")),
        event_fee=event_fee,
        confidence_score=confidence["score"],
    )
    return {
        "version": PROMPT_VERSION,
        "features": features,
        "historicalMetrics": metrics,
        "calibration": calibration,
        "models": models,
        "ensemble": ensemble,
        "bayesianPosterior": posterior,
        "confidence": confidence,
        "explainability": explain,
        "suggestedAction": suggested,
        "currentPrediction": current_yes,
        "ruleBasedProbability": rule_yes,
        "confidenceInterval": confidence_interval or _empty_confidence_interval(),
        "calibratedPrediction": calibration.get("calibratedProbability"),
        "posteriorProbability": posterior["probability"],
        "expectedValue": suggested.get("expectedValue"),
        "latencyMs": round((time.time() - start) * 1000.0, 2),
        "generatedAt": generated_at,
    }


def engineered_features(
    *,
    forecast: dict[str, Any],
    contract: dict[str, Any],
    btc_price: dict[str, Any],
    price_action: dict[str, Any],
    btc_indicators: dict[str, Any],
    volatility: dict[str, Any],
    generated_at: int,
    microstructure: dict[str, Any] | None = None,
    session_hour_rate: dict[str, Any] | None = None,
    anomaly_guard: dict[str, Any] | None = None,
    confidence_interval: dict[str, Any] | None = None,
) -> dict[str, Any]:
    current = _float(btc_price.get("usd")) or _float(forecast.get("currentPrice")) or 0.0
    target = _float(contract.get("strike")) or _float(forecast.get("targetPrice")) or current
    close_ts = _parse_ts(contract.get("closeTime"))
    seconds = max(0, int((close_ts or generated_at) - generated_at))
    returns = price_action.get("returns") or {}
    hourly_vol = _float(volatility.get("hourlyVolatility")) or 0.0
    distance_dollars = target - current
    distance_pct = 0.0 if current <= 0 else distance_dollars / current * 100.0
    high_low_position = _intraday_position(current, price_action)
    quote = market_probability_features(contract)
    time_features = time_context(generated_at, seconds)
    momentum_5m = _float(returns.get("5m")) or _float(btc_indicators.get("return5m")) or 0.0
    momentum_15m = _float(returns.get("15m")) or 0.0
    momentum_1h = _float(returns.get("60m")) or 0.0
    acceleration = momentum_5m - (momentum_15m / 3.0 if momentum_15m else 0.0)
    mean_reversion = (0.5 - high_low_position) * min(1.0, abs(momentum_1h) / 0.01) if high_low_position is not None else 0.0
    micro = microstructure_features(quote, contract, price_action, btc_indicators, hourly_vol)
    micro.update(_compact_microstructure(microstructure or {}))
    return {
        "price": {
            "spot": current,
            "target": target,
            "distanceDollars": distance_dollars,
            "distancePct": distance_pct,
            "momentum5m": momentum_5m,
            "momentum15m": momentum_15m,
            "momentum1h": momentum_1h,
            "rollingVolatility": hourly_vol,
            "moveSinceMarketOpenPct": _float(forecast.get("expectedMove")) or (distance_pct / 100.0),
            "intradayHighLowPosition": high_low_position,
            "priceAcceleration": acceleration,
            "meanReversionScore": mean_reversion,
        },
        "time": time_features,
        "market": quote,
        "microstructure": micro,
        "sessionHour": session_hour_rate or {"yesRate": 0.5, "nSamples": 0, "reliable": False},
        "anomalyGuard": anomaly_guard or {"detected": False, "confidenceMultiplier": 1.0},
        "confidenceInterval": confidence_interval or _empty_confidence_interval(),
        "liquidity": {
            "session": time_features["tradingSession"],
            "classification": time_features["liquidityClass"],
            "samples": price_action.get("samples", 0),
        },
    }


def market_probability_features(contract: dict[str, Any]) -> dict[str, Any]:
    yes_bid = _as_probability(contract.get("yesBid"))
    yes_ask = _as_probability(contract.get("yesAsk"))
    no_bid = _as_probability(contract.get("noBid"))
    no_ask = _as_probability(contract.get("noAsk"))
    last = _as_probability(contract.get("lastPrice"))
    mid = None
    if yes_bid is not None and yes_ask is not None and yes_bid > 0 and yes_ask > 0:
        mid = (yes_bid + yes_ask) / 2.0
    elif last is not None and last > 0:
        mid = last
    spread = None if yes_bid is None or yes_ask is None else max(0.0, yes_ask - yes_bid)
    yes_support = [v for v in (yes_bid, None if no_ask is None else 1.0 - no_ask) if v is not None and 0 < v < 1]
    no_support = [v for v in (no_bid, None if yes_ask is None else 1.0 - yes_ask) if v is not None and 0 < v < 1]
    imbalance = 0.0
    if yes_support and no_support:
        yes_pressure = sum(yes_support) / len(yes_support)
        no_pressure = sum(no_support) / len(no_support)
        imbalance = _clamp((yes_pressure - no_pressure) / max(0.01, yes_pressure + no_pressure), -1.0, 1.0)
    return {
        "yesImpliedProbability": mid,
        "noImpliedProbability": None if mid is None else 1.0 - mid,
        "yesBid": yes_bid,
        "yesAsk": yes_ask,
        "noBid": no_bid,
        "noAsk": no_ask,
        "bidAskSpread": spread,
        "midPrice": mid,
        "orderImbalance": imbalance,
        "premiumOverFairValue": None,
        "probabilityMomentum": 0.0,
    }


def time_context(generated_at: int, seconds_until_expiry: int) -> dict[str, Any]:
    dt = datetime.fromtimestamp(generated_at, timezone.utc)
    hour = dt.hour
    weekday = dt.weekday()
    if 0 <= hour < 7:
        session = "Asia"
        liquidity = "Asia"
    elif 7 <= hour < 12:
        session = "Europe"
        liquidity = "Europe"
    elif 12 <= hour < 14:
        session = "Europe-US overlap"
        liquidity = "Overlap"
    elif 14 <= hour < 21:
        session = "US"
        liquidity = "US"
    else:
        session = "Low liquidity"
        liquidity = "Low liquidity"
    return {
        "secondsUntilExpiry": seconds_until_expiry,
        "minutesUntilExpiry": seconds_until_expiry / 60.0,
        "hourUtc": hour,
        "weekday": weekday,
        "isWeekend": weekday >= 5,
        "tradingSession": session,
        "liquidityClass": liquidity,
    }


def microstructure_features(
    quote: dict[str, Any],
    contract: dict[str, Any],
    price_action: dict[str, Any],
    btc_indicators: dict[str, Any],
    hourly_vol: float,
) -> dict[str, Any]:
    spread = _float(quote.get("bidAskSpread")) or 0.0
    imbalance = _float(quote.get("orderImbalance")) or 0.0
    return_1m = _float(btc_indicators.get("return1m")) or 0.0
    volume_samples = int(price_action.get("samples") or 0)
    spread_state = "tightening" if 0 < spread <= 0.04 else "widening" if spread >= 0.12 else "normal"
    quote_change = abs(return_1m) > max(0.0015, hourly_vol * 0.4)
    buy_pressure = max(0.0, imbalance)
    sell_pressure = max(0.0, -imbalance)
    volatility_spike = abs(return_1m) > max(0.002, hourly_vol * 0.65)
    return {
        "spreadWidening": spread_state == "widening",
        "spreadTightening": spread_state == "tightening",
        "rapidQuoteChanges": quote_change,
        "marketPressure": imbalance,
        "buyPressure": buy_pressure,
        "sellPressure": sell_pressure,
        "volatilitySpikes": volatility_spike,
        "liquidityChanges": "thin" if volume_samples < 120 else "stable",
        "status": contract.get("status", ""),
    }


def historical_metrics(rows: list[dict[str, Any]], horizon: int | None = None, now_ts: int | None = None) -> dict[str, Any]:
    now_ts = int(now_ts or time.time())
    filtered = [row for row in rows if not horizon or int(row.get("horizonMinutes") or 0) == horizon]
    resolved = [row for row in filtered if row.get("actual") in (0, 1)]
    return {
        "sampleSize": len(resolved),
        "rolling7dAccuracy": _window_accuracy(resolved, now_ts, 7),
        "rolling30dAccuracy": _window_accuracy(resolved, now_ts, 30),
        "rolling90dAccuracy": _window_accuracy(resolved, now_ts, 90),
        "brierScore": _brier(resolved),
        "calibrationError": _calibration_error(resolved),
        "expectedCalibrationError": _calibration_error(resolved),
        "bucketAccuracy": _bucket_accuracy(resolved),
        "falsePositiveRate": _false_positive_rate(resolved),
        "falseNegativeRate": _false_negative_rate(resolved),
        "winRate": _win_rate(resolved),
        "lossRate": _loss_rate(resolved),
        "roi": _roi(resolved),
        "averageConfidence": _average_confidence(resolved),
        "mostProfitableBucket": _best_bucket(resolved, reverse=True),
        "worstProbabilityBucket": _best_bucket(resolved, reverse=False),
    }


def self_calibration(probability: float, metrics: dict[str, Any]) -> dict[str, Any]:
    samples = int(metrics.get("sampleSize") or 0)
    accuracy = _float(metrics.get("rolling30dAccuracy"))
    bias = 0.0 if accuracy is None else accuracy - 0.5
    coefficient = 1.0 if samples >= 30 else 0.65
    intercept = -bias * 0.35 if samples >= 30 else 0.0
    stderr = 0.5 / math.sqrt(max(1, samples))
    calibrated = _sigmoid(intercept + coefficient * _logit(_clamp(probability, 0.01, 0.99)))
    if samples < 12:
        calibrated = 0.75 * probability + 0.25 * 0.5
    return {
        "applied": samples >= 12,
        "intercept": intercept,
        "coefficient": coefficient,
        "confidenceInterval": [_clamp(calibrated - 1.96 * stderr, 0.01, 0.99), _clamp(calibrated + 1.96 * stderr, 0.01, 0.99)],
        "bias": bias,
        "sampleSize": samples,
        "lastUpdate": int(time.time()),
        "calibratedProbability": _clamp(calibrated, 0.01, 0.99),
    }


def historical_bucket_probability(probability: float, metrics: dict[str, Any]) -> float | None:
    buckets = metrics.get("bucketAccuracy") or {}
    key = bucket_key(probability)
    row = buckets.get(key)
    if not row or int(row.get("samples") or 0) < 5:
        return None
    return _float(row.get("actualYesRate"))


def model_votes(
    *,
    current_yes: float,
    model_yes: float,
    calibrated_yes: float,
    market_yes: float | None,
    strike_yes: float | None,
    action_yes: float | None,
    historical_yes: float | None,
    bucket_yes: float | None,
    rule_yes: float | None,
    features: dict[str, Any],
) -> list[dict[str, Any]]:
    price = features["price"]
    session = features.get("sessionHour") or {}
    session_yes = _float(session.get("yesRate")) if session.get("reliable") else None
    moving_average = _clamp(0.5 + ((_float(price.get("momentum5m")) or 0.0) * 25.0) + ((_float(price.get("meanReversionScore")) or 0.0) * 0.1), 0.01, 0.99)
    logistic = _sigmoid(_logit(_clamp(calibrated_yes, 0.01, 0.99)) - ((_float(price.get("distancePct")) or 0.0) / 0.55))
    return [
        {"name": "ridge", "probability": _clamp(model_yes, 0.01, 0.99), "family": "ml"},
        {"name": "logistic", "probability": logistic, "family": "ml"},
        {"name": "rule_based", "probability": rule_yes, "family": "rules"},
        {"name": "moving_average", "probability": moving_average, "family": "technical"},
        {"name": "historical_bucket", "probability": bucket_yes if bucket_yes is not None else historical_yes, "family": "history"},
        {"name": "session_hour", "probability": session_yes, "family": "history"},
        {"name": "market_implied", "probability": market_yes, "family": "market"},
        {"name": "bayesian_prior", "probability": strike_yes if strike_yes is not None else current_yes, "family": "bayesian"},
        {"name": "price_action", "probability": action_yes, "family": "technical"},
    ]


def ensemble_probability(models: list[dict[str, Any]], metrics: dict[str, Any]) -> dict[str, Any]:
    accuracy = _float(metrics.get("rolling30dAccuracy"))
    sample_size = int(metrics.get("sampleSize") or 0)
    history_weight = 1.35 if accuracy is not None and accuracy >= 0.55 else 1.00
    if sample_size >= 500:
        history_weight += 0.15
    base_weights = {
        "ridge": 1.20,
        "logistic": 1.05,
        "rule_based": 1.10,
        "moving_average": 0.65,
        "historical_bucket": history_weight,
        "session_hour": 0.70,
        "market_implied": 0.85,
        "bayesian_prior": 1.05,
        "price_action": 0.80,
    }
    valid = [
        (model["name"], base_weights.get(model["name"], 0.5), _float(model.get("probability")))
        for model in models
        if _float(model.get("probability")) is not None
    ]
    total = sum(weight for _, weight, _ in valid)
    if total <= 0:
        return {"probability": 0.5, "weights": {}, "agreement": 0.0}
    probability = sum((weight / total) * prob for _, weight, prob in valid if prob is not None)
    agreement = model_agreement([prob for _, _, prob in valid if prob is not None])
    return {
        "probability": _clamp(probability, 0.01, 0.99),
        "weights": {name: round(weight / total, 3) for name, weight, _ in valid},
        "agreement": agreement,
    }


def bayesian_posterior(
    *,
    prior: float,
    market: float | None,
    historical: float | None,
    time_remaining: float | None,
    spread: float | None,
    metrics: dict[str, Any],
) -> dict[str, Any]:
    probability = _clamp(prior, 0.01, 0.99)
    adjustments = [{"source": "prior", "probability": probability, "weight": 1.0}]
    market_weight = 0.25 if market is not None else 0.0
    if spread is not None and spread > 0.12:
        market_weight *= 0.4
    history_weight = 0.30 if historical is not None and int(metrics.get("sampleSize") or 0) >= 20 else 0.0
    if int(metrics.get("sampleSize") or 0) >= 500:
        history_weight = 0.34
    time_weight = 0.15 if time_remaining is not None and time_remaining <= 5 else 0.05
    components = [(probability, 1.0)]
    if market is not None:
        components.append((_clamp(market, 0.01, 0.99), market_weight))
        adjustments.append({"source": "market", "probability": market, "weight": market_weight})
    if historical is not None:
        components.append((_clamp(historical, 0.01, 0.99), history_weight))
        adjustments.append({"source": "historical", "probability": historical, "weight": history_weight})
    if time_remaining is not None and time_remaining <= 2:
        anchor = 0.5 + (probability - 0.5) * 0.45
        components.append((anchor, time_weight))
        adjustments.append({"source": "time_uncertainty", "probability": anchor, "weight": time_weight})
    total = sum(weight for _, weight in components)
    posterior = sum(prob * (weight / total) for prob, weight in components)
    return {
        "probability": _clamp(posterior, 0.01, 0.99),
        "adjustments": adjustments,
        "summary": posterior_summary(probability, market, historical, _clamp(posterior, 0.01, 0.99)),
    }


def confidence_engine(
    *,
    models: list[dict[str, Any]],
    metrics: dict[str, Any],
    features: dict[str, Any],
    posterior: float,
) -> dict[str, Any]:
    probabilities = [_float(model.get("probability")) for model in models if _float(model.get("probability")) is not None]
    agreement = model_agreement([p for p in probabilities if p is not None])
    accuracy = _float(metrics.get("rolling30dAccuracy")) or 0.5
    spread = _float(features["market"].get("bidAskSpread")) or 0.12
    volatility = _float(features["price"].get("rollingVolatility")) or 0.006
    distance = abs(_float(features["price"].get("distancePct")) or 0.0)
    minutes = _float(features["time"].get("minutesUntilExpiry")) or 15.0
    calibration_error = _float(metrics.get("expectedCalibrationError")) or 0.18
    score = 100.0
    score *= 0.35 + 0.65 * agreement
    score *= 0.65 + 0.70 * max(0.0, accuracy - 0.45)
    score *= 1.0 - min(0.35, spread)
    score *= 1.0 - min(0.30, volatility * 20.0)
    score *= 1.0 - min(0.18, calibration_error)
    if distance < 0.05:
        score *= 0.72
    if minutes < 2:
        score *= 0.76
    if abs(posterior - 0.5) < 0.05:
        score *= 0.70
    anomaly = features.get("anomalyGuard") or {}
    if anomaly.get("detected"):
        score *= 0.45
    interval = features.get("confidenceInterval") or {}
    if interval.get("highUncertainty"):
        score *= 0.70
    score = _clamp(score, 0.0, 100.0)
    label = "High" if score >= 72 else "Medium" if score >= 48 else "Low"
    if anomaly.get("detected"):
        label = "Low"
    return {"label": label, "score": round(score, 1), "modelAgreement": agreement, "calibrationQuality": 1.0 - min(1.0, calibration_error)}


def explainability(
    features: dict[str, Any],
    models: list[dict[str, Any]],
    posterior: dict[str, Any],
    confidence: dict[str, Any],
) -> dict[str, Any]:
    bullish: list[str] = []
    bearish: list[str] = []
    price = features["price"]
    market = features["market"]
    micro = features.get("microstructure") or {}
    anomaly = features.get("anomalyGuard") or {}
    if (_float(price.get("distancePct")) or 0.0) <= -0.05:
        bullish.append("BTC is already above target.")
    if (_float(price.get("distancePct")) or 0.0) >= 0.05:
        bearish.append("BTC is below target and must rise.")
    if (_float(price.get("momentum5m")) or 0.0) > 0:
        bullish.append("5m BTC momentum is positive.")
    elif (_float(price.get("momentum5m")) or 0.0) < 0:
        bearish.append("5m BTC momentum is negative.")
    if (_float(market.get("orderImbalance")) or 0.0) > 0.15:
        bullish.append("Top-of-book pressure favors YES.")
    elif (_float(market.get("orderImbalance")) or 0.0) < -0.15:
        bearish.append("Top-of-book pressure favors NO.")
    trade_flow = _float(micro.get("tradeFlowImbalance")) or 0.0
    if trade_flow > 0.10:
        bullish.append("Recent BTC trade flow is buy-heavy.")
    elif trade_flow < -0.10:
        bearish.append("Recent BTC trade flow is sell-heavy.")
    if micro.get("volumeSpikeLabel") == "spike":
        uncertainty = "BTC volume is spiking; reduce confidence until direction confirms."
    else:
        uncertainty = "Model agreement is weak." if confidence.get("modelAgreement", 0.0) < 0.55 else "Market spread and time remaining drive uncertainty."
    if anomaly.get("detected"):
        uncertainty = "BTC moved too fast in the last tick window; confidence is suppressed."
    ranked = sorted(
        ((model["name"], abs((_float(model.get("probability")) or 0.5) - 0.5)) for model in models),
        key=lambda item: item[1],
        reverse=True,
    )
    return {
        "topBullishSignals": bullish[:4],
        "topBearishSignals": bearish[:4],
        "largestUncertainty": uncertainty,
        "mostInfluentialFeatures": [name for name, _ in ranked[:4]],
        "probabilityAdjustmentSummary": posterior.get("summary", ""),
    }


def suggested_action(
    posterior: float,
    *,
    yes_ask: float | None,
    no_ask: float | None,
    event_fee: float,
    confidence_score: float,
) -> dict[str, Any]:
    no_prob = 1.0 - posterior
    yes_ev = None if yes_ask is None else posterior - yes_ask - event_fee
    no_ev = None if no_ask is None else no_prob - no_ask - event_fee
    options = [
        ("BUY YES", yes_ev, posterior, yes_ask),
        ("BUY NO", no_ev, no_prob, no_ask),
    ]
    tradable = [item for item in options if item[1] is not None]
    if not tradable:
        return {"action": "HOLD", "expectedValue": None, "reason": "Executable ask prices are unavailable."}
    action, ev, probability, ask = max(tradable, key=lambda item: float(item[1] or -9.0))
    min_edge = 0.06 if confidence_score < 70 else 0.04
    if ev is not None and ev >= min_edge and confidence_score >= 48:
        return {
            "action": action,
            "expectedValue": ev,
            "probability": probability,
            "ask": ask,
            "reason": f"{action} has fee-adjusted edge {ev * 100:+.1f}%.",
        }
    return {
        "action": "AVOID",
        "expectedValue": ev,
        "probability": probability,
        "ask": ask,
        "reason": "No side clears confidence and fee-adjusted edge rules.",
    }


def validate_prediction_payload(payload: dict[str, Any], target_price: float | None = None) -> dict[str, Any]:
    """Validate and repair Claude-like prediction JSON."""
    cleaned: dict[str, Any] = {}
    for key in ("short_term", "long_term"):
        item = payload.get(key) if isinstance(payload.get(key), dict) else {}
        yes = _clamp(round(_float(item.get("yes_pct")) or 50), 1, 99)
        cleaned[key] = {
            "yes_pct": int(yes),
            "no_pct": int(100 - yes),
            "target_price": int(round(_float(item.get("target_price")) or target_price or 0)),
            "reasoning": str(item.get("reasoning") or "Insufficient evidence; probability kept conservative.")[:120],
        }
    confidence = str(payload.get("confidence") or "low").lower()
    cleaned["confidence"] = confidence if confidence in {"high", "med", "low"} else "low"
    return cleaned


def append_prediction_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")


def professional_history_record(payload: dict[str, Any], forecast: dict[str, Any]) -> dict[str, Any]:
    contract = forecast.get("selectedContract") or forecast.get("contract") or {}
    professional = forecast.get("professionalPrediction") or {}
    outcome = forecast.get("eventOutcome") or {}
    bet = forecast.get("betSignal") or {}
    return {
        "timestamp": int(payload.get("generatedAt") or time.time()),
        "ticker": contract.get("ticker"),
        "spotPrice": (payload.get("btcPrice") or {}).get("usd"),
        "target": contract.get("strike") or forecast.get("targetPrice"),
        "ridgePrediction": (forecast.get("contractPricing") or {}).get("modelProbabilityBeforeStrikePricing"),
        "ensemblePrediction": (professional.get("ensemble") or {}).get("probability"),
        "claudePrediction": forecast.get("rawYesProbability"),
        "calibratedPrediction": professional.get("calibratedPrediction"),
        "posteriorProbability": professional.get("posteriorProbability"),
        "confidence": (professional.get("confidence") or {}).get("label") or outcome.get("confidence"),
        "confidenceScore": (professional.get("confidence") or {}).get("score"),
        "reasoning": forecast.get("reasoning") or (professional.get("suggestedAction") or {}).get("reason"),
        "actualOutcome": None,
        "profitLoss": None,
        "action": (professional.get("suggestedAction") or {}).get("action") or bet.get("decisionLabel"),
        "promptVersion": PROMPT_VERSION,
    }


def prompt_feature_block(features: dict[str, Any], metrics: dict[str, Any], calibration: dict[str, Any]) -> str:
    return json.dumps({
        "promptVersion": PROMPT_VERSION,
        "engineeredFeatures": features,
        "historicalStatistics": metrics,
        "calibrationStatus": calibration,
    }, separators=(",", ":"), ensure_ascii=False)[:4000]


def bucket_key(probability: float) -> str:
    low = int(_clamp(probability, 0.0, 0.999) * 10) * 10
    return f"{low}-{low + 10}"


def _empty_confidence_interval() -> dict[str, Any]:
    return {"low": None, "mid": None, "high": None, "width": None, "widthPct": None, "reliable": False, "highUncertainty": False}


def _compact_microstructure(payload: dict[str, Any]) -> dict[str, Any]:
    trade_flow = payload.get("tradeFlow") if isinstance(payload.get("tradeFlow"), dict) else {}
    volume_spike = payload.get("volumeSpike") if isinstance(payload.get("volumeSpike"), dict) else {}
    return {
        "tradeFlowImbalance": _float(trade_flow.get("imbalance")) or 0.0,
        "tradeFlowLabel": trade_flow.get("label") or "neutral",
        "bollingerB": _float(payload.get("bollingerB")),
        "vwapDeviationPct": _float(payload.get("vwapDeviationPct")),
        "volumeSpikeMultiplier": _float(volume_spike.get("multiplier")) or 1.0,
        "volumeSpikeLabel": volume_spike.get("label") or "normal",
    }


def model_agreement(probabilities: list[float]) -> float:
    if len(probabilities) < 2:
        return 0.5
    mean = sum(probabilities) / len(probabilities)
    variance = sum((value - mean) ** 2 for value in probabilities) / len(probabilities)
    return _clamp(1.0 - math.sqrt(variance) / 0.30, 0.0, 1.0)


def posterior_summary(prior: float, market: float | None, historical: float | None, posterior: float) -> str:
    parts = [f"Prior {prior * 100:.1f}%", f"posterior {posterior * 100:.1f}%"]
    if market is not None:
        parts.insert(1, f"market {market * 100:.1f}%")
    if historical is not None:
        parts.insert(-1, f"historical {historical * 100:.1f}%")
    return "; ".join(parts) + "."


def _window_accuracy(rows: list[dict[str, Any]], now_ts: int, days: int) -> float | None:
    cutoff = now_ts - days * 86400
    items = [row for row in rows if int(row.get("resolvedAt") or row.get("lastUpdatedAt") or row.get("generatedAt") or 0) >= cutoff]
    if not items:
        return None
    return sum(1 for row in items if row.get("correct") is True) / len(items)


def _brier(rows: list[dict[str, Any]]) -> float | None:
    if not rows:
        return None
    errors = []
    for row in rows:
        actual = float(row.get("actual"))
        yes = _float(row.get("yesProbability")) or 0.5
        errors.append((yes - actual) ** 2)
    return sum(errors) / len(errors)


def _calibration_error(rows: list[dict[str, Any]]) -> float | None:
    buckets = _bucket_accuracy(rows)
    if not buckets:
        return None
    total = sum(int(row["samples"]) for row in buckets.values())
    return sum(abs(float(row["avgProbability"]) - float(row["actualYesRate"])) * int(row["samples"]) / total for row in buckets.values())


def _bucket_accuracy(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        key = bucket_key(_float(row.get("yesProbability")) or 0.5)
        buckets.setdefault(key, []).append(row)
    output: dict[str, dict[str, Any]] = {}
    for key, items in buckets.items():
        avg_probability = sum((_float(row.get("yesProbability")) or 0.5) for row in items) / len(items)
        actual_yes = sum(float(row.get("actual")) for row in items) / len(items)
        correct = sum(1 for row in items if row.get("correct") is True)
        output[key] = {
            "samples": len(items),
            "avgProbability": avg_probability,
            "actualYesRate": actual_yes,
            "accuracy": correct / len(items),
        }
    return output


def _false_positive_rate(rows: list[dict[str, Any]]) -> float | None:
    negatives = [row for row in rows if row.get("actual") == 0]
    if not negatives:
        return None
    return sum(1 for row in negatives if (_float(row.get("yesProbability")) or 0.5) >= 0.5) / len(negatives)


def _false_negative_rate(rows: list[dict[str, Any]]) -> float | None:
    positives = [row for row in rows if row.get("actual") == 1]
    if not positives:
        return None
    return sum(1 for row in positives if (_float(row.get("yesProbability")) or 0.5) < 0.5) / len(positives)


def _win_rate(rows: list[dict[str, Any]]) -> float | None:
    bets = [row for row in rows if row.get("betAction") == "BET"]
    if not bets:
        return None
    return sum(1 for row in bets if row.get("betCorrect") is True) / len(bets)


def _loss_rate(rows: list[dict[str, Any]]) -> float | None:
    win = _win_rate(rows)
    return None if win is None else 1.0 - win


def _roi(rows: list[dict[str, Any]]) -> float | None:
    bets = [row for row in rows if row.get("betAction") == "BET"]
    if not bets:
        return None
    profit = sum(0.98 if row.get("betCorrect") is True else -1.0 for row in bets)
    return profit / len(bets)


def _average_confidence(rows: list[dict[str, Any]]) -> float | None:
    values = [abs((_float(row.get("yesProbability")) or 0.5) - 0.5) * 2.0 for row in rows]
    if not values:
        return None
    return sum(values) / len(values)


def _best_bucket(rows: list[dict[str, Any]], reverse: bool) -> str | None:
    buckets = _bucket_accuracy(rows)
    if not buckets:
        return None
    eligible = [(key, row) for key, row in buckets.items() if int(row.get("samples") or 0) >= 3]
    if not eligible:
        return None
    return sorted(eligible, key=lambda item: float(item[1]["accuracy"]), reverse=reverse)[0][0]


def _intraday_position(current: float, price_action: dict[str, Any]) -> float | None:
    latest = _float(price_action.get("latestPrice")) or current
    if current <= 0 or latest <= 0:
        return None
    returns = price_action.get("returns") or {}
    rough_low = current * (1.0 + min(0.0, _float(returns.get("60m")) or 0.0))
    rough_high = current * (1.0 + max(0.0, _float(returns.get("60m")) or 0.0))
    spread = max(1.0, rough_high - rough_low)
    return _clamp((current - rough_low) / spread, 0.0, 1.0)


def _parse_ts(value: Any) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _as_probability(value: Any) -> float | None:
    number = _float(value)
    if number is None:
        return None
    if number > 1.0:
        number /= 100.0
    return _clamp(number, 0.0, 1.0)


def _float(value: Any) -> float | None:
    try:
        if value in (None, ""):
            return None
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _logit(value: float) -> float:
    value = _clamp(value, 0.001, 0.999)
    return math.log(value / (1.0 - value))


def _sigmoid(value: float) -> float:
    if value >= 0:
        z = math.exp(-value)
        return 1.0 / (1.0 + z)
    z = math.exp(value)
    return z / (1.0 + z)
