import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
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
        sixty = service.get_blend_weights("60m", 0.93, -0.1)
        self.assertEqual(sixty["strike_distance"], 0.30)
        self.assertEqual(sixty["kalshi_mid"], 0.20)
        self.assertEqual(sixty["price_action"], 0.22)
        self.assertGreaterEqual(service.get_blend_weights("15m", 0.55, 0.005)["kalshi_mid"], 0.30)

    def test_micro_gap_first_call_guard(self) -> None:
        service = PredictorService.__new__(PredictorService)
        self.assertEqual(
            service.should_lock_first_call("15m", 0.006, "low", 5, 895),
            (False, "micro_gap_skip"),
        )

    def test_15m_guard_stabilizes_instead_of_missing_low_confidence_call(self) -> None:
        service = PredictorService.__new__(PredictorService)
        self.assertEqual(
            service.should_lock_first_call("15m", 0.006, "low", 121, 779),
            (True, "guard_stabilized"),
        )

    def test_15m_first_call_allows_short_pipeline_latency(self) -> None:
        service = PredictorService.__new__(PredictorService)
        self.assertEqual(
            service.should_lock_first_call("15m", 0.20, "high", 162, 738),
            (True, "normal"),
        )
        self.assertEqual(
            service.should_lock_first_call("15m", 0.20, "high", 185, 715),
            (True, "normal"),
        )
        self.assertEqual(
            service.should_lock_first_call("15m", 0.20, "high", 300, 600),
            (False, "missed_first_call_window"),
        )

    def test_late_15m_first_call_window_is_not_force_locked(self) -> None:
        service = PredictorService.__new__(PredictorService)
        self.assertEqual(
            service.should_lock_first_call("15m", 0.20, "high", 780, 120),
            (False, "missed_first_call_window"),
        )
        self.assertEqual(
            service.should_lock_first_call("60m", 0.20, "high", 3000, 600),
            (True, "forced_final_window"),
        )

    def test_first_prediction_plan_keeps_strong_signal_fast(self) -> None:
        service = PredictorService.__new__(PredictorService)
        service.settings = SimpleNamespace(first_prediction_stabilize_seconds=30, first_prediction_max_start_seconds=300)
        service._seconds_since_event_open = lambda forecast: 20
        forecast = {
            "horizonMinutes": 15,
            "yesProbability": 0.74,
            "contractPricing": {"priceDistancePct": 0.18},
            "eventOutcome": {"yesProbability": 0.74, "confidence": "high"},
            "volatilityRegime": "quiet",
        }

        plan = service._first_prediction_stabilization_plan(forecast)

        self.assertEqual(plan["targetSeconds"], 30)
        self.assertIn("strong_margin_and_distance", plan["reasons"])

    def test_first_prediction_plan_waits_for_near_strike_low_confidence(self) -> None:
        service = PredictorService.__new__(PredictorService)
        service.settings = SimpleNamespace(first_prediction_stabilize_seconds=30, first_prediction_max_start_seconds=300)
        service._seconds_since_event_open = lambda forecast: 35
        forecast = {
            "horizonMinutes": 15,
            "yesProbability": 0.52,
            "contractPricing": {"priceDistancePct": 0.006},
            "eventOutcome": {"yesProbability": 0.52, "confidence": "low"},
            "volatilityRegime": "high",
        }

        plan = service._first_prediction_stabilization_plan(forecast)

        self.assertGreaterEqual(plan["targetSeconds"], 240)
        self.assertIn("micro_gap_near_strike", plan["reasons"])
        self.assertIn("low_confidence", plan["reasons"])

    def test_first_prediction_sample_stability_rejects_side_crossing(self) -> None:
        stability = PredictorService._first_prediction_sample_stability([0.57, 0.54, 0.48, 0.55])

        self.assertFalse(stability["stable"])
        self.assertIn("samples_cross_yes_no_boundary", stability["reason"])

    def test_cached_late_15m_lock_is_invalidated(self) -> None:
        service = PredictorService.__new__(PredictorService)
        close_time = datetime.fromtimestamp(1_786_000_900, timezone.utc).isoformat()
        forecast = {
            "horizonMinutes": 15,
            "selectedContract": {"closeTime": close_time},
        }
        late_lock = {
            "lockedAt": 1_786_000_000 + 600,
            "closeTime": close_time,
            "forecast": {"horizonMinutes": 15},
        }
        early_lock = {
            "lockedAt": 1_786_000_000 + 60,
            "closeTime": close_time,
            "forecast": {"horizonMinutes": 15},
        }

        self.assertTrue(service._existing_lock_missed_first_call_window(late_lock, forecast))
        self.assertFalse(service._existing_lock_missed_first_call_window(early_lock, forecast))

    def test_stable_updated_call_requires_repeated_confirmation(self) -> None:
        service = PredictorService.__new__(PredictorService)
        first = self.forecast_for_stability(0.54)
        current = self.forecast_for_stability(0.36)
        existing = {
            "stableLatestForecast": service._forecast_snapshot(first),
            "stableUpdate": {},
        }

        stability = service._stable_prediction_update(existing, first, current, service._forecast_snapshot(current))

        self.assertEqual(stability["status"], "watching")
        self.assertEqual(stability["stableForecast"]["predictedSide"], "YES")
        self.assertEqual(stability["rawForecast"]["predictedSide"], "NO")
        self.assertEqual(stability["candidateCount"], 1)

    def test_stable_updated_call_confirms_after_repeated_refreshes(self) -> None:
        service = PredictorService.__new__(PredictorService)
        first = self.forecast_for_stability(0.54)
        current = self.forecast_for_stability(0.36)
        raw = service._forecast_snapshot(current)
        existing = {
            "stableLatestForecast": service._forecast_snapshot(first),
            "stableUpdate": {
                "candidate": raw,
                "candidateCount": 2,
                "candidateFirstSeenAt": int(time.time()) - 35,
            },
        }

        stability = service._stable_prediction_update(existing, first, current, raw)

        self.assertEqual(stability["status"], "confirmed_change")
        self.assertEqual(stability["stableForecast"]["predictedSide"], "NO")
        self.assertTrue(stability["confirmed"])

    def test_stable_updated_call_ignores_near_strike_noise(self) -> None:
        service = PredictorService.__new__(PredictorService)
        first = self.forecast_for_stability(0.54, price_distance_pct=0.01)
        current = self.forecast_for_stability(0.35, price_distance_pct=0.01)
        existing = {
            "stableLatestForecast": service._forecast_snapshot(first),
            "stableUpdate": {},
        }

        stability = service._stable_prediction_update(existing, first, current, service._forecast_snapshot(current))

        self.assertEqual(stability["status"], "noise_ignored")
        self.assertEqual(stability["stableForecast"]["predictedSide"], "YES")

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

    def test_historical_feature_weight_scales_with_validation_quality(self) -> None:
        service = PredictorService.__new__(PredictorService)
        unavailable = service._historical_feature_weight({}, 15, 0.01)
        weak = service._historical_feature_weight(
            {"available": True, "samples": 140, "validation": {"samples": 30, "hitRate": 0.50, "brierScore": 0.27}},
            15,
            0.01,
        )
        strong = service._historical_feature_weight(
            {"available": True, "samples": 3500, "validation": {"samples": 700, "hitRate": 0.64, "brierScore": 0.18}},
            15,
            0.01,
        )
        self.assertEqual(unavailable, 0.0)
        self.assertLess(weak, strong)
        self.assertGreaterEqual(strong, 0.32)

    def test_trade_ev_gate_blocks_negative_same_price_history(self) -> None:
        service = PredictorService.__new__(PredictorService)
        service._trade_performance_rows = lambda: [
            self.trade_row(i, actual=0, side="YES", ask=0.08, horizon=60, minutes_to_close=12)
            for i in range(20)
        ]
        policy = service._trade_quality_policy(
            self.forecast_for_policy(),
            {"side": "YES", "ask": 0.08, "edge": 0.60, "probability": 0.70},
            "YES",
            0.02,
        )

        self.assertFalse(policy["allowed"])
        self.assertLess(policy["evGate"]["avgPnl"], 0)
        self.assertTrue(any("negative net P&L" in blocker for blocker in policy["blockers"]))

    def test_trade_ev_gate_allows_profitable_same_price_history(self) -> None:
        service = PredictorService.__new__(PredictorService)
        service._trade_performance_rows = lambda: [
            self.trade_row(i, actual=1, side="YES", ask=0.08, horizon=60, minutes_to_close=12)
            for i in range(20)
        ]
        policy = service._trade_quality_policy(
            self.forecast_for_policy(),
            {"side": "YES", "ask": 0.08, "edge": 0.60, "probability": 0.70},
            "YES",
            0.02,
        )

        self.assertTrue(policy["allowed"])
        self.assertGreater(policy["evGate"]["avgPnl"], 0.02)
        self.assertEqual(policy["evGate"]["selectedScope"], "exact_price_time_vol")

    def test_trade_gate_uses_ask_adjusted_break_even_instead_of_fixed_58(self) -> None:
        service = PredictorService.__new__(PredictorService)
        service._trade_performance_rows = lambda: [
            self.trade_row(i, actual=1 if i < 5 else 0, side="YES", ask=0.12, horizon=60, minutes_to_close=12)
            for i in range(20)
        ]
        policy = service._trade_quality_policy(
            self.forecast_for_policy(),
            {"side": "YES", "ask": 0.12, "edge": 0.60, "probability": 0.70},
            "YES",
            0.02,
        )

        self.assertTrue(policy["allowed"])
        self.assertAlmostEqual(policy["breakEvenHitRate"], 0.14)
        self.assertAlmostEqual(policy["requiredTradeHitRate"], 0.22)
        self.assertGreater(policy["tradeHitRate"], policy["requiredTradeHitRate"])

    def test_historical_feature_ev_gate_blocks_bad_fee_adjusted_buy(self) -> None:
        service = PredictorService.__new__(PredictorService)
        service._trade_performance_rows = lambda: [
            self.trade_row(i, actual=1, side="YES", ask=0.60, horizon=15, minutes_to_close=8)
            for i in range(24)
        ]
        policy = service._trade_quality_policy(
            {
                **self.forecast_for_policy(horizon=15),
                "historicalFeatureModel": {
                    "available": True,
                    "yesProbability": 0.55,
                    "samples": 1200,
                    "trainedSamples": 960,
                    "validation": {"samples": 240, "hitRate": 0.59, "brierScore": 0.20},
                },
            },
            {"side": "YES", "ask": 0.60, "edge": 0.45, "probability": 0.72},
            "YES",
            0.02,
        )

        self.assertFalse(policy["allowed"])
        self.assertLess(policy["historicalFeatureEV"]["edge"], 0)
        self.assertTrue(any("historical feature model" in blocker for blocker in policy["blockers"]))

    def test_decision_forecasts_prefers_15_minute_single_target(self) -> None:
        forecasts = [
            {"horizonMinutes": 60, "yesProbability": 0.91},
            {"horizonMinutes": 15, "yesProbability": 0.44},
        ]

        selected = PredictorService._decision_forecasts(forecasts)

        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["horizonMinutes"], 15)

    @staticmethod
    def forecast_for_policy(horizon: int = 60) -> dict[str, object]:
        return {
            "horizonMinutes": horizon,
            "contractPricing": {"minutesToClose": 12, "volatilityRegime": "quiet"},
            "historicalBackfillPrior": {"available": True, "samples": 100},
            "anomalyGuard": {"detected": False},
        }

    @staticmethod
    def forecast_for_stability(yes: float, price_distance_pct: float = 0.20) -> dict[str, object]:
        side = "YES" if yes >= 0.5 else "NO"
        contract = {
            "ticker": "KXBTC15M-TEST-15",
            "eventTicker": "KXBTC15M-TEST",
            "strikeLabel": "Target Price: $100.00",
            "strike": 100.0,
            "seriesTicker": "KXBTC15M",
            "closeTime": datetime.fromtimestamp(int(time.time()) + 600, timezone.utc).isoformat(),
        }
        return {
            "horizonMinutes": 15,
            "eventOutcome": {
                "yesProbability": yes,
                "noProbability": 1.0 - yes,
                "predictedSide": side,
            },
            "yesProbability": yes,
            "noProbability": 1.0 - yes,
            "predictedYes": yes,
            "currentYes": yes,
            "contract": contract,
            "selectedContract": contract,
            "contractPricing": {"priceDistancePct": price_distance_pct},
            "betSignal": {"action": "PASS", "side": side, "decisionLabel": "SKIP TRADE"},
        }

    @staticmethod
    def trade_row(
        index: int,
        *,
        actual: int,
        side: str,
        ask: float,
        horizon: int,
        minutes_to_close: int,
    ) -> dict[str, object]:
        generated_at = 1_785_000_000 + index * 60
        close_time = datetime.fromtimestamp(generated_at + minutes_to_close * 60, timezone.utc).isoformat()
        return {
            "horizonMinutes": horizon,
            "generatedAt": generated_at,
            "closeTime": close_time,
            "yesProbability": 0.72 if side == "YES" else 0.28,
            "actual": actual,
            "betAction": "BET",
            "betSide": side,
            "betAsk": ask,
            "betEdge": 0.20,
            "volatilityRegime": "quiet",
        }


if __name__ == "__main__":
    unittest.main()
