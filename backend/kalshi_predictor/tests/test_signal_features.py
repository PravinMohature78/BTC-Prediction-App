import unittest
from unittest.mock import patch

from backend.kalshi_predictor.external_signals import fetch_trade_flow_imbalance
from backend.kalshi_predictor.features import (
    compute_bollinger_b,
    detect_anomaly,
    get_vol_regime,
    normalize_binance_candles,
    normalize_coinbase_candles,
)
from backend.kalshi_predictor.model import bootstrap_confidence_interval
from backend.kalshi_predictor.service import PredictorService


class SignalFeatureTests(unittest.TestCase):
    def test_detect_anomaly_empty_prices_is_false(self) -> None:
        self.assertFalse(detect_anomaly([]))

    def test_bollinger_returns_none_until_warm(self) -> None:
        self.assertIsNone(compute_bollinger_b([1.0, 2.0, 3.0], period=20))

    def test_bootstrap_confidence_interval_empty_is_unreliable(self) -> None:
        interval = bootstrap_confidence_interval([])
        self.assertFalse(interval["reliable"])
        self.assertIsNone(interval["width"])

    def test_trade_flow_fallback_on_http_error(self) -> None:
        with patch("urllib.request.urlopen", side_effect=OSError("offline")):
            flow = fetch_trade_flow_imbalance()
        self.assertEqual(flow["label"], "neutral")
        self.assertEqual(flow["imbalance"], 0.0)

    def test_coinbase_candles_normalize_to_standard_shape(self) -> None:
        raw = [[1000, 98.0, 105.0, 100.0, 104.0, 12.0]]
        candles = normalize_coinbase_candles(raw)
        self.assertEqual(candles[0]["open"], 100.0)
        self.assertEqual(candles[0]["high"], 105.0)
        self.assertEqual(candles[0]["low"], 98.0)
        self.assertEqual(candles[0]["close"], 104.0)
        self.assertEqual(candles[0]["close_time"], 1_000_000)

    def test_binance_candles_normalize_to_standard_shape(self) -> None:
        raw = [[1_000_000, "100", "105", "98", "104", "12", 1_060_000]]
        candles = normalize_binance_candles(raw)
        self.assertEqual(candles[0]["open"], 100.0)
        self.assertEqual(candles[0]["close_time"], 1_060_000)

    def test_vol_regime_never_unknown_for_coinbase_candles(self) -> None:
        raw = [[1000 + i * 60, 100 + i, 101 + i, 100 + i, 100.5 + i, 10] for i in range(40)]
        self.assertIn(get_vol_regime(normalize_coinbase_candles(raw)), {"Quiet", "Normal", "High"})

    def test_trade_entry_probability_uses_calibrated_and_market_extremes(self) -> None:
        service = PredictorService.__new__(PredictorService)
        p = service.compute_trade_entry_probability(0.693, 0.538, 0.93, 0.905)
        self.assertLessEqual(p, 0.80)
        self.assertAlmostEqual(p, 0.77655, places=4)

    def test_adaptive_blend_weights(self) -> None:
        service = PredictorService.__new__(PredictorService)
        self.assertGreaterEqual(service.get_blend_weights("60m", 0.93, -0.1)["kalshi_mid"], 0.45)
        self.assertGreaterEqual(service.get_blend_weights("15m", 0.55, 0.005)["kalshi_mid"], 0.30)

    def test_micro_gap_first_call_guard(self) -> None:
        service = PredictorService.__new__(PredictorService)
        self.assertEqual(
            service.should_lock_first_call("15m", 0.006, "low", 120, 780),
            (False, "micro_gap_skip"),
        )

    def test_signal_agreement_blocks_split_and_allows_consensus(self) -> None:
        service = PredictorService.__new__(PredictorService)
        split = service.check_signal_agreement(69, 54, 48, 51, 47)
        self.assertFalse(split["pass_watch"])
        self.assertEqual(split["direction"], "SPLIT")
        yes = service.check_signal_agreement(69, 62, 66, 58, 61, 64)
        self.assertTrue(yes["pass_watch"])
        self.assertEqual(yes["direction"], "YES")
        self.assertEqual(yes["total"], 6)
        self.assertIn("historical_backfill", yes["signals"])

    def test_historical_backfill_weight_scales_with_samples(self) -> None:
        service = PredictorService.__new__(PredictorService)
        missing = service._historical_backfill_weight({}, 15, 0.01)
        weak = service._historical_backfill_weight({"available": True, "samples": 12}, 15, 0.01)
        strong = service._historical_backfill_weight({"available": True, "samples": 550}, 15, 0.01)
        self.assertEqual(missing, 0.0)
        self.assertLess(weak, strong)
        self.assertGreaterEqual(strong, 0.25)


if __name__ == "__main__":
    unittest.main()
