from __future__ import annotations

import json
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

    def test_60m_historical_feature_prediction_uses_contested_rows_only(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            store = TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            rows = []
            for index in range(240):
                distance = ((index % 60) - 30) / 100.0
                actual = 1 if distance < 0 else 0
                rows.append({
                    "ticker": f"KXBTCD-CONTESTED-{index}",
                    "eventTicker": f"KXBTCD-CONTESTED-EVENT-{index // 8}",
                    "seriesTicker": "KXBTCD",
                    "horizonMinutes": 60,
                    "closeTs": now - (480 - index) * 3600,
                    "predictionTs": now - (480 - index) * 3600 - 3600,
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
            for index in range(240):
                rows.append({
                    "ticker": f"KXBTCD-EASY-{index}",
                    "eventTicker": f"KXBTCD-EASY-EVENT-{index // 8}",
                    "seriesTicker": "KXBTCD",
                    "horizonMinutes": 60,
                    "closeTs": now - (240 - index) * 3600,
                    "predictionTs": now - (240 - index) * 3600 - 3600,
                    "strike": 100.0,
                    "strikeLabel": "$100",
                    "actual": 0,
                    "actualLabel": "NO",
                    "btcPrediction": 98.0,
                    "btcClose": 98.0,
                    "priceDistancePct": 1.25,
                    "return1m": -0.001,
                    "return5m": -0.002,
                    "return15m": -0.003,
                    "return60m": -0.004,
                    "realizedVol15m": 0.002,
                    "realizedVol60m": 0.005,
                    "rsi14": 42.0,
                    "macdHist": -20.0,
                    "bollingerB": 0.35,
                    "vwapDeviationPct": -0.2,
                    "volumeSpikeMultiplier": 1.0,
                    "candleSamples": 120,
                    "source": "unit-test",
                })

            written = store.record_backfill_features(rows)
            prediction = store.historical_feature_prediction(
                60,
                {
                    "predictionTs": now,
                    "priceDistancePct": -0.20,
                    "return1m": 0.001,
                    "return5m": 0.002,
                    "return15m": 0.003,
                    "return60m": 0.004,
                    "realizedVol15m": 0.002,
                    "realizedVol60m": 0.005,
                    "rsi14": 56.0,
                    "macdHist": 20.0,
                    "bollingerB": 0.60,
                    "vwapDeviationPct": 0.10,
                    "volumeSpikeMultiplier": 1.0,
                },
            )

        self.assertEqual(written, 480)
        self.assertTrue(prediction["available"])
        self.assertEqual(prediction["samples"], 240)
        self.assertGreater(prediction["yesProbability"], 0.55)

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
                        updated_at, yes_probability, no_probability, predicted_side, locked_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "15:KXBTC15M-TEST",
                        "KXBTC15M-TEST-TARGET",
                        "KXBTC15M-TEST",
                        15,
                        now - 900,
                        now - 880,
                        0.63,
                        0.37,
                        "YES",
                        now - 900,
                    ),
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

    def test_learning_rows_exclude_unlocked_15m_predictions(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            store = TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            with sqlite3.connect(db_path) as conn:
                conn.executemany(
                    """
                    INSERT INTO forecast_predictions (
                        id, ticker, event_ticker, horizon_minutes, first_generated_at,
                        updated_at, yes_probability, no_probability, predicted_side,
                        locked_at, actual
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        ("15:UNLOCKED", "UNLOCKED-TARGET", "UNLOCKED", 15, now - 900, now - 880, 0.51, 0.49, "YES", None, 1),
                        ("15:LOCKED", "LOCKED-TARGET", "LOCKED", 15, now - 800, now - 780, 0.62, 0.38, "YES", now - 800, 1),
                        ("60:UNLOCKED", "KXBTCD-TARGET", "KXBTCD", 60, now - 700, now - 680, 0.43, 0.57, "NO", None, 0),
                    ],
                )

            rows = store.learning_rows(limit=10)

        self.assertEqual({row["id"] for row in rows}, {"15:LOCKED", "60:UNLOCKED"})
        self.assertTrue(next(row for row in rows if row["id"] == "15:LOCKED")["isOfficialFirstCall"])

    def test_sync_prediction_log_skips_unlocked_15m_rows(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            log_path = Path(tmp) / "prediction_log.jsonl"
            store = TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            rows = [
                {
                    "ticker": "KXBTC15M-UNLOCKED-TARGET",
                    "eventTicker": "KXBTC15M-UNLOCKED",
                    "horizonMinutes": 15,
                    "generatedAt": now - 120,
                    "yesProbability": 0.49,
                    "noProbability": 0.51,
                    "predictedSide": "NO",
                },
                {
                    "ticker": "KXBTC15M-LOCKED-TARGET",
                    "eventTicker": "KXBTC15M-LOCKED",
                    "horizonMinutes": 15,
                    "generatedAt": now - 60,
                    "lockedAt": now - 60,
                    "yesProbability": 0.66,
                    "noProbability": 0.34,
                    "predictedSide": "YES",
                },
            ]
            log_path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

            store.sync_prediction_log(log_path)
            with sqlite3.connect(db_path) as conn:
                stored = conn.execute(
                    "SELECT id, locked_at FROM forecast_predictions ORDER BY id"
                ).fetchall()

        self.assertEqual(stored, [("15:KXBTC15M-LOCKED", now - 60)])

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

    def test_record_prediction_payload_creates_and_resolves_paper_trades(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            store = TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            close_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 900))
            ticker = "KXBTC15M-TEST-TARGET"
            event_ticker = "KXBTC15M-TEST"

            store.record_prediction_payload({
                "generatedAt": now,
                "mode": "unit-test",
                "market": {"ticker": ticker, "event_ticker": event_ticker},
                "btcPrice": {"usd": 100.0, "source": "unit-test"},
                "forecasts": [
                    {
                        "horizonMinutes": 15,
                        "yesProbability": 0.41,
                        "noProbability": 0.59,
                        "eventOutcome": {
                            "yesProbability": 0.41,
                            "noProbability": 0.59,
                            "predictedSide": "NO",
                        },
                        "predictionLock": {"lockedAt": now, "mode": "first-call-frozen"},
                        "contractPricing": {
                            "minutesToClose": 14.5,
                            "priceDistancePct": 0.12,
                            "volatilityRegime": "normal",
                        },
                        "contract": {
                            "ticker": ticker,
                            "eventTicker": event_ticker,
                            "seriesTicker": "KXBTC15M",
                            "strike": 101.0,
                            "strikeLabel": "$101",
                            "closeTime": close_time,
                            "yesBid": 0.39,
                            "yesAsk": 0.40,
                            "noBid": 0.59,
                            "noAsk": 0.60,
                            "lastPrice": 0.41,
                        },
                        "betSignal": {
                            "action": "BET",
                            "side": "NO",
                            "ask": 0.60,
                            "fairPrice": 0.72,
                            "edge": 0.10,
                            "fee": 0.02,
                            "tradeYesProbability": 0.28,
                            "yesEdge": -0.14,
                            "noEdge": 0.10,
                            "tradePolicy": {
                                "historicalFeatureEV": {"side": "NO", "edge": 0.10},
                            },
                            "signalAgreement": {"agreement_score": 0.8},
                        },
                        "strikeLadder": [
                            {
                                "ticker": "KXBTC15M-TEST-LADDER-PASS",
                                "strike": 102.0,
                                "strikeLabel": "$102",
                                "yesProbability": 0.35,
                                "noProbability": 0.65,
                                "yesAsk": 0.34,
                                "noAsk": 0.66,
                                "action": "PASS",
                                "side": "NO",
                                "ask": 0.66,
                                "fairPrice": 0.68,
                                "edge": 0.0,
                            }
                        ],
                    }
                ],
            })

            with sqlite3.connect(db_path) as conn:
                before = conn.execute(
                    """
                    SELECT source, decision, side, actual, won, pnl
                    FROM paper_trades
                    ORDER BY source, side
                    """
                ).fetchall()

            store.record_historical_outcomes([
                {
                    "ticker": ticker,
                    "eventTicker": event_ticker,
                    "seriesTicker": "KXBTC15M",
                    "title": "Bitcoin 15m test",
                    "closeTime": close_time,
                    "strike": 101.0,
                    "strikeLabel": "$101",
                    "actual": 0,
                    "actualLabel": "NO",
                    "kalshiStatus": "finalized",
                    "kalshiResult": "no",
                }
            ])

            with sqlite3.connect(db_path) as conn:
                after = conn.execute(
                    """
                    SELECT source, decision, side, actual, won, ROUND(pnl, 2)
                    FROM paper_trades
                    ORDER BY source, side
                    """
                ).fetchall()
            summary = store.paper_trade_ledger_summary()

        self.assertEqual(len(before), 3)
        self.assertTrue(all(row[3] is None for row in before))
        self.assertEqual(len(after), 3)
        self.assertIn(("primary_model_signal", "BET", "NO", 0, 1, 0.38), after)
        self.assertIn(("primary_counterfactual", "PAPER", "YES", 0, 0, -0.42), after)
        self.assertIn(("primary_counterfactual", "PAPER", "NO", 0, 1, 0.38), after)
        self.assertEqual(summary["modelBuys"]["total"], 1)
        self.assertEqual(summary["modelBuys"]["resolved"], 1)
        self.assertEqual(summary["modelBuys"]["wins"], 1)
        self.assertEqual(summary["modelBuys"]["totalPnl"], 0.38)

    def test_pending_first_call_is_not_stored_as_scored_prediction(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            store = TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            store.record_prediction_payload({
                "generatedAt": now,
                "mode": "unit-test",
                "market": {"ticker": "KXBTC15M-PENDING-TARGET", "event_ticker": "KXBTC15M-PENDING"},
                "btcPrice": {"usd": 100.0, "source": "unit-test"},
                "forecasts": [
                    {
                        "horizonMinutes": 15,
                        "yesProbability": 0.52,
                        "noProbability": 0.48,
                        "eventOutcome": {"yesProbability": 0.52, "noProbability": 0.48, "predictedSide": "YES"},
                        "firstPredictionLock": {"locked": False, "reason": "micro_gap_skip"},
                        "contract": {
                            "ticker": "KXBTC15M-PENDING-TARGET",
                            "eventTicker": "KXBTC15M-PENDING",
                            "seriesTicker": "KXBTC15M",
                            "strike": 100.0,
                            "strikeLabel": "$100",
                            "closeTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 900)),
                            "yesAsk": 0.52,
                            "noAsk": 0.50,
                        },
                        "betSignal": {"action": "PASS", "side": "YES", "ask": 0.52, "fairPrice": 0.52},
                    }
                ],
            })

            with sqlite3.connect(db_path) as conn:
                forecast_rows = conn.execute("SELECT COUNT(*) FROM forecast_predictions").fetchone()[0]
                paper_rows = conn.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0]

        self.assertEqual(forecast_rows, 0)
        self.assertEqual(paper_rows, 0)

    def test_locked_first_call_is_not_overwritten_by_later_update(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            store = TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            close_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 900))
            ticker = "KXBTC15M-FROZEN-TARGET"
            event_ticker = "KXBTC15M-FROZEN"

            def payload(generated_at: int, yes: float, side: str, latest_yes: float | None = None) -> dict:
                latest_side = "YES" if (latest_yes if latest_yes is not None else yes) >= 0.5 else "NO"
                forecast = {
                    "horizonMinutes": 15,
                    "yesProbability": yes,
                    "noProbability": 1.0 - yes,
                    "eventOutcome": {"yesProbability": yes, "noProbability": 1.0 - yes, "predictedSide": side},
                    "predictionLock": {"lockedAt": now, "mode": "first-call-frozen"},
                    "contract": {
                        "ticker": ticker,
                        "eventTicker": event_ticker,
                        "seriesTicker": "KXBTC15M",
                        "strike": 100.0,
                        "strikeLabel": "$100",
                        "closeTime": close_time,
                        "yesAsk": 0.44,
                        "noAsk": 0.58,
                    },
                    "betSignal": {"action": "BET", "side": side, "ask": 0.44 if side == "YES" else 0.58, "fairPrice": yes},
                }
                if latest_yes is not None:
                    forecast["latestForecast"] = {
                        "eventOutcome": {
                            "yesProbability": latest_yes,
                            "noProbability": 1.0 - latest_yes,
                            "predictedSide": latest_side,
                        },
                        "predictedSide": latest_side,
                    }
                    forecast["predictionChange"] = {
                        "changed": True,
                        "currentSide": latest_side,
                        "currentYesProbability": latest_yes,
                    }
                return {
                    "generatedAt": generated_at,
                    "mode": "unit-test",
                    "market": {"ticker": ticker, "event_ticker": event_ticker},
                    "btcPrice": {"usd": 100.0, "source": "unit-test"},
                    "forecasts": [forecast],
                }

            store.record_prediction_payload(payload(now, 0.62, "YES"))
            store.record_prediction_payload(payload(now + 30, 0.34, "NO", latest_yes=0.34))

            with sqlite3.connect(db_path) as conn:
                raw = conn.execute(
                    """
                    SELECT first_generated_at, yes_probability, no_probability,
                           predicted_side, bet_side, locked_at
                    FROM forecast_predictions
                    WHERE id = ?
                    """,
                    (f"15:{event_ticker}",),
                ).fetchone()
            row = store.learning_rows(limit=1)[0]

        self.assertEqual(raw, (now, 0.62, 0.38, "YES", "YES", now))
        self.assertEqual(row["yesProbability"], 0.62)
        self.assertEqual(row["predictedSide"], "YES")
        self.assertEqual(row["updatedYesProbability"], 0.34)
        self.assertEqual(row["updatedPredictedSide"], "NO")

    def test_repair_first_calls_from_locks_restores_overwritten_row(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.sqlite3"
            store = TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            close_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 900))
            ticker = "KXBTC15M-REPAIR-TARGET"
            event_ticker = "KXBTC15M-REPAIR"
            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO forecast_predictions (
                        id, ticker, event_ticker, horizon_minutes, first_generated_at,
                        updated_at, close_time, strike, strike_label, yes_probability,
                        no_probability, predicted_side, bet_action, bet_side, locked_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"15:{event_ticker}",
                        ticker,
                        event_ticker,
                        15,
                        now + 30,
                        now + 30,
                        close_time,
                        100.0,
                        "$100",
                        0.34,
                        0.66,
                        "NO",
                        "PASS",
                        "NO",
                        now,
                    ),
                )

            result = store.repair_first_calls_from_locks({
                "lock": {
                    "lockedAt": now - 15,
                    "forecast": {
                        "horizonMinutes": 15,
                        "rawYesProbability": 0.61,
                        "yesProbability": 0.62,
                        "noProbability": 0.38,
                        "eventOutcome": {"yesProbability": 0.62, "noProbability": 0.38, "predictedSide": "YES"},
                        "contract": {
                            "ticker": ticker,
                            "eventTicker": event_ticker,
                            "seriesTicker": "KXBTC15M",
                            "strike": 100.0,
                            "strikeLabel": "$100",
                            "closeTime": close_time,
                        },
                        "betSignal": {"action": "BET", "side": "YES", "ask": 0.44, "fairPrice": 0.62, "edge": 0.16},
                    },
                }
            })

            with sqlite3.connect(db_path) as conn:
                raw = conn.execute(
                    """
                    SELECT first_generated_at, yes_probability, no_probability,
                           predicted_side, bet_action, bet_side, bet_ask, locked_at
                    FROM forecast_predictions
                    WHERE id = ?
                    """,
                    (f"15:{event_ticker}",),
                ).fetchone()

        self.assertEqual(result["locksChecked"], 1)
        self.assertEqual(result["rowsRepaired"], 1)
        self.assertEqual(raw, (now - 15, 0.62, 0.38, "YES", "BET", "YES", 0.44, now - 15))


if __name__ == "__main__":
    unittest.main()
