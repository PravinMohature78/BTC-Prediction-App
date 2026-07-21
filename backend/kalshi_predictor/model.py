from __future__ import annotations

import math
import random
from dataclasses import dataclass


@dataclass
class Metrics:
    samples: int
    hit_rate: float
    mae: float
    rmse: float


@dataclass
class Forecast:
    horizon_minutes: int
    current_yes: float
    predicted_yes: float
    yes_probability: float
    no_probability: float
    direction: str
    expected_move: float
    metrics: Metrics


def train_and_predict(xs: list[list[float]], ys: list[float], current_x: list[float], current_yes: float, horizon_minutes: int) -> Forecast:
    if len(xs) < 80:
        raise ValueError("not enough candlestick samples to train model")
    split = max(50, int(len(xs) * 0.8))
    train_x, train_y = xs[:split], ys[:split]
    test_x, test_y = xs[split:], ys[split:]
    weights = ridge_regression(train_x, train_y, ridge=0.05)
    test_pred = [dot(weights, row) for row in test_x]
    metrics = score(test_pred, test_y)
    raw_move = dot(weights, current_x)
    shrink = confidence_shrink(metrics)
    expected_move = raw_move * shrink
    predicted_yes = clamp(current_yes + expected_move, 0.0, 1.0)
    yes_probability = probability_up(expected_move, test_y, metrics)
    return Forecast(
        horizon_minutes=horizon_minutes,
        current_yes=current_yes,
        predicted_yes=predicted_yes,
        yes_probability=yes_probability,
        no_probability=1.0 - yes_probability,
        direction="up" if expected_move >= 0 else "down",
        expected_move=expected_move,
        metrics=metrics,
    )


def ridge_regression(xs: list[list[float]], ys: list[float], ridge: float) -> list[float]:
    n = len(xs[0])
    xtx = [[0.0 for _ in range(n)] for _ in range(n)]
    xty = [0.0 for _ in range(n)]
    for row, y in zip(xs, ys):
        for i in range(n):
            xty[i] += row[i] * y
            for j in range(n):
                xtx[i][j] += row[i] * row[j]
    for i in range(1, n):
        xtx[i][i] += ridge * len(xs)
    return solve(xtx, xty)


def solve(matrix: list[list[float]], vector: list[float]) -> list[float]:
    n = len(vector)
    a = [row[:] + [vector[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda row: abs(a[row][col]))
        if abs(a[pivot][col]) < 1e-12:
            continue
        a[col], a[pivot] = a[pivot], a[col]
        divisor = a[col][col]
        for j in range(col, n + 1):
            a[col][j] /= divisor
        for row in range(n):
            if row == col:
                continue
            factor = a[row][col]
            for j in range(col, n + 1):
                a[row][j] -= factor * a[col][j]
    return [row[n] if math.isfinite(row[n]) else 0.0 for row in a]


def score(pred: list[float], actual: list[float]) -> Metrics:
    if not pred:
        return Metrics(samples=0, hit_rate=0.5, mae=0.0, rmse=0.0)
    errors = [p - a for p, a in zip(pred, actual)]
    mae = sum(abs(e) for e in errors) / len(errors)
    rmse = math.sqrt(sum(e * e for e in errors) / len(errors))
    hits = sum(1 for p, a in zip(pred, actual) if (p >= 0) == (a >= 0))
    return Metrics(samples=len(pred), hit_rate=hits / len(pred), mae=mae, rmse=rmse)


def confidence_shrink(metrics: Metrics) -> float:
    edge = max(0.0, metrics.hit_rate - 0.5)
    sample_weight = clamp(metrics.samples / 500.0, 0.25, 1.0)
    return clamp((0.35 + edge * 3.0) * sample_weight, 0.08, 0.85)


def probability_up(expected_move: float, validation_moves: list[float], metrics: Metrics) -> float:
    if not validation_moves:
        return 0.5
    scale = math.sqrt(sum(v * v for v in validation_moves) / len(validation_moves)) or 0.03
    raw = 1.0 / (1.0 + math.exp(-expected_move / max(scale, 0.01)))
    calibration = clamp((metrics.hit_rate - 0.5) * 2.5, 0.08, 0.75)
    return clamp(0.5 + (raw - 0.5) * calibration, 0.03, 0.97)


def bootstrap_confidence_interval(
    recent_predictions: list[float],
    n_bootstrap: int = 500,
    ci_low: float = 0.10,
    ci_high: float = 0.90,
) -> dict[str, float | bool | None]:
    clean = []
    for value in recent_predictions:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            clean.append(clamp(number, 0.0, 1.0))
    if len(clean) < 5:
        return {"low": None, "mid": None, "high": None, "width": None, "widthPct": None, "reliable": False, "highUncertainty": False}
    n_bootstrap = max(50, min(2000, int(n_bootstrap or 500)))
    samples = []
    for _ in range(n_bootstrap):
        draw = random.choices(clean, k=len(clean))
        samples.append(sum(draw) / len(draw))
    samples.sort()
    low = samples[int(clamp(ci_low, 0.0, 0.49) * (n_bootstrap - 1))]
    high = samples[int(clamp(ci_high, 0.51, 1.0) * (n_bootstrap - 1))]
    mid = samples[n_bootstrap // 2]
    width = high - low
    width_pct = width * 100.0
    return {
        "low": low,
        "mid": mid,
        "high": high,
        "width": width,
        "widthPct": width_pct,
        "reliable": True,
        "highUncertainty": width_pct > 20.0,
    }


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
