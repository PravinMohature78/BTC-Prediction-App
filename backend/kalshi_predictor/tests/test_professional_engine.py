import time
import unittest

from backend.kalshi_predictor.professional_engine import (
    TtlCache,
    bayesian_posterior,
    historical_metrics,
    self_calibration,
    validate_prediction_payload,
)


class ProfessionalEngineTests(unittest.TestCase):
    def test_prediction_validation_repairs_probability_sum(self) -> None:
        payload = {
            "short_term": {"yes_pct": 140, "no_pct": -40, "target_price": 61000, "reasoning": "x" * 200},
            "long_term": {"yes_pct": "bad", "target_price": 62000},
            "confidence": "wild",
        }
        cleaned = validate_prediction_payload(payload, target_price=60000)
        self.assertEqual(cleaned["short_term"]["yes_pct"], 99)
        self.assertEqual(cleaned["short_term"]["no_pct"], 1)
        self.assertEqual(cleaned["long_term"]["yes_pct"], 50)
        self.assertEqual(cleaned["long_term"]["no_pct"], 50)
        self.assertEqual(cleaned["confidence"], "low")
        self.assertLessEqual(len(cleaned["short_term"]["reasoning"]), 120)

    def test_historical_metrics_handle_missing_history(self) -> None:
        metrics = historical_metrics([], horizon=15, now_ts=1000)
        self.assertEqual(metrics["sampleSize"], 0)
        self.assertIsNone(metrics["brierScore"])
        self.assertEqual(metrics["bucketAccuracy"], {})

    def test_self_calibration_falls_back_with_low_sample_count(self) -> None:
        metrics = {"sampleSize": 2, "rolling30dAccuracy": None}
        calibration = self_calibration(0.8, metrics)
        self.assertFalse(calibration["applied"])
        self.assertGreater(calibration["calibratedProbability"], 0.5)
        self.assertLess(calibration["calibratedProbability"], 0.8)

    def test_bayesian_posterior_blends_market_and_history(self) -> None:
        posterior = bayesian_posterior(
            prior=0.63,
            market=0.58,
            historical=0.61,
            time_remaining=12,
            spread=0.04,
            metrics={"sampleSize": 100},
        )
        self.assertGreater(posterior["probability"], 0.58)
        self.assertLess(posterior["probability"], 0.63)
        self.assertIn("posterior", posterior["summary"])

    def test_ttl_cache_expires(self) -> None:
        cache = TtlCache(ttl_seconds=1)
        cache.set({"ok": True})
        self.assertEqual(cache.get(), {"ok": True})
        cache.updated_at = time.time() - 2
        self.assertIsNone(cache.get())


if __name__ == "__main__":
    unittest.main()
