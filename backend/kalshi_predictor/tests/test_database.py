from __future__ import annotations

import sqlite3
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.kalshi_predictor.database import TenDayStore


class DatabaseOutcomeBackfillTests(unittest.TestCase):
    def test_historical_feature_prediction_trains_from_backfill_rows(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            store = TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            rows = []
            for index in range(180):
                distance = ((index % 30) - 15) / 40.0
                actual = 1 if distance < -0.02 else 0
                rows.append({
                    "ticker": f"KXBTC15M-TEST-{index}",
                    "eventTicker": f"KXBTC15M-TEST-EVENT-{index // 2}",
                    "seriesTicker": "KXBTC15M",
                    "horizonMinutes": 15,
                    "closeTs": now - (180 - index) * 900,
                    "predictionTs": now - (180 - index) * 900 - 120,
                    "strike": 100.0,
                    "strikeLabel": "$100",
                    "actual": actual,
                    "actualLabel": "YES" if actual else "NO",
                    "btcPrediction": 100.0 - distance,
                    "btcClose": 101.0 if actual else 99.0,
                    "priceDistancePct": distance,
                    "return1m": -distance / 200.0,
                    "return5m": -distance / 120.0,
                    "return15m": -distance / 80.0,
                    "return60m": -distance / 60.0,
                    "realizedVol15m": 0.002,
                    "realizedVol60m": 0.005,
                    "rsi14": 55.0 if actual else 45.0,
                    "macdHist": 20.0 if actual else -20.0,
                    "bollingerB": 0.60 if actual else 0.40,
                    "vwapDeviationPct": -distance / 2.0,
                    "volumeSpikeMultiplier": 1.0,
                    "candleSamples": 120,
                    "source": "unit-test",
                })

            written = store.record_backfill_features(rows)
            yes_prediction = store.historical_feature_prediction(
                15,
                {
                    "predictionTs": now,
                    "priceDistancePct": -0.30,
                    "return1m": 0.0015,
                    "return5m": 0.0025,
                    "return15m": 0.004,
                    "return60m": 0.006,
                    "realizedVol15m": 0.002,
                    "realizedVol60m": 0.005,
                    "rsi14": 56.0,
                    "macdHist": 15.0,
                    "bollingerB": 0.58,
                    "vwapDeviationPct": 0.12,
                    "volumeSpikeMultiplier": 1.0,
                },
            )
            no_prediction = store.historical_feature_prediction(
                15,
                {
                    "predictionTs": now,
                    "priceDistancePct": 0.30,
                    "return1m": -0.0015,
                    "return5m": -0.0025,
                    "return15m": -0.004,
                    "return60m": -0.006,
                    "realizedVol15m": 0.002,
                    "realizedVol60m": 0.005,
                    "rsi14": 44.0,
                    "macdHist": -15.0,
                    "bollingerB": 0.42,
                    "vwapDeviationPct": -0.12,
                    "volumeSpikeMultiplier": 1.0,
                },
            )

        self.assertEqual(written, 180)
        self.assertTrue(yes_prediction["available"])
        self.assertGreaterEqual(yes_prediction["samples"], 180)
        self.assertGreater(yes_prediction["yesProbability"], 0.55)
        self.assertLess(no_prediction["yesProbability"], 0.45)

    def test_resolved_outcomes_are_copied_to_forecast_predictions(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            store = TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO forecast_predictions (
                        id, ticker, event_ticker, horizon_minutes, first_generated_at,
                        updated_at, yes_probability, no_probability, predicted_side
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("15:KXBTC15M-TEST", "KXBTC15M-TEST-TARGET", "KXBTC15M-TEST", 15, now - 900, now - 880, 0.63, 0.37, "YES"),
                )
                conn.execute(
                    """
                    INSERT INTO resolved_outcomes (
                        ticker, event_ticker, actual, actual_label, resolved_at,
                        kalshi_status, kalshi_result, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("KXBTC15M-TEST-TARGET", "KXBTC15M-TEST", 1, "YES", now, "finalized", "yes", now),
                )

            result = store.backfill_forecast_outcomes()
            rows = store.learning_rows(limit=10)
            with sqlite3.connect(db_path) as conn:
                raw = conn.execute(
                    """
                    SELECT actual, actual_label, resolved_at, kalshi_status, kalshi_result
                    FROM forecast_predictions
                    WHERE id = ?
                    """,
                    ("15:KXBTC15M-TEST",),
                ).fetchone()

        self.assertEqual(result["forecastRowsResolved"], 1)
        self.assertEqual(result["remainingResolvableForecastRows"], 0)
        self.assertEqual(raw, (1, "YES", now, "finalized", "yes"))
        self.assertEqual(rows[0]["actual"], 1)
        self.assertEqual(rows[0]["actualLabel"], "YES")

    def test_historical_seed_backfills_forecast_predictions(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            store = TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO forecast_predictions (
                        id, ticker, event_ticker, horizon_minutes, first_generated_at,
                        updated_at, yes_probability, no_probability, predicted_side
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("60:KXBTCD-TEST", "KXBTCD-TEST-TARGET", "KXBTCD-TEST", 60, now - 3600, now - 3500, 0.41, 0.59, "NO"),
                )
                conn.execute(
                    """
                    INSERT INTO historical_kalshi_markets (
                        ticker, event_ticker, series_ticker, title, close_time, strike,
                        strike_label, actual, actual_label, kalshi_status, kalshi_result,
                        payload_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "KXBTCD-TEST-TARGET",
                        "KXBTCD-TEST",
                        "KXBTCD",
                        "Bitcoin test",
                        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                        100.0,
                        "$100",
                        0,
                        "NO",
                        "finalized",
                        "no",
                        "{}",
                        now,
                    ),
                )

            result = store.seed_resolved_from_historical()
            with sqlite3.connect(db_path) as conn:
                raw = conn.execute(
                    "SELECT actual, actual_label, kalshi_result FROM forecast_predictions WHERE id = ?",
                    ("60:KXBTCD-TEST",),
                ).fetchone()

        self.assertEqual(result["forecastRowsResolved"], 1)
        self.assertEqual(raw, (0, "NO", "no"))


if __name__ == "__main__":
    unittest.main()
