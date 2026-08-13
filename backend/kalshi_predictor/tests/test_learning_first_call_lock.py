from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.kalshi_predictor.learning import OnlineCalibrator


class OnlineCalibratorFirstCallLockTests(unittest.TestCase):
    def calibrator(self, root: Path) -> OnlineCalibrator:
        return OnlineCalibrator(root / "prediction_log.jsonl", root / "calibration.json")

    def read_rows(self, root: Path) -> list[dict]:
        log_file = root / "prediction_log.jsonl"
        if not log_file.exists():
            return []
        return [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]

    def payload(
        self,
        *,
        generated_at: int,
        event_ticker: str,
        ticker: str,
        yes: float,
        side: str,
        locked_at: int | None = None,
        pending: bool = False,
        latest_yes: float | None = None,
    ) -> dict:
        latest_side = "YES" if (latest_yes if latest_yes is not None else yes) >= 0.5 else "NO"
        forecast = {
            "horizonMinutes": 15,
            "rawYesProbability": yes,
            "yesProbability": yes,
            "noProbability": 1.0 - yes,
            "eventOutcome": {
                "yesProbability": yes,
                "noProbability": 1.0 - yes,
                "predictedSide": side,
            },
            "contract": {
                "ticker": ticker,
                "eventTicker": event_ticker,
                "seriesTicker": "KXBTC15M",
                "strike": 100.0,
                "strikeLabel": "$100",
                "closeTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(generated_at + 900)),
                "yesBid": 0.42,
                "yesAsk": 0.44,
                "noBid": 0.54,
                "noAsk": 0.56,
            },
            "betSignal": {
                "action": "BET",
                "side": side,
                "ask": 0.44 if side == "YES" else 0.56,
                "fairPrice": yes if side == "YES" else 1.0 - yes,
                "edge": 0.08,
            },
        }
        if locked_at is not None:
            forecast["predictionLock"] = {"lockedAt": locked_at, "status": "locked"}
        if pending:
            forecast["firstPredictionLock"] = {"locked": False, "reason": "low_confidence_near_strike"}
        if latest_yes is not None:
            forecast["latestForecast"] = {
                "yesProbability": latest_yes,
                "noProbability": 1.0 - latest_yes,
                "predictedSide": latest_side,
                "eventOutcome": {
                    "yesProbability": latest_yes,
                    "noProbability": 1.0 - latest_yes,
                    "predictedSide": latest_side,
                },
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

    def test_pending_15m_first_call_is_not_written_to_legacy_log(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cal = self.calibrator(root)
            cal.record_prediction(self.payload(
                generated_at=1_786_100_000,
                event_ticker="KXBTC15M-PENDING",
                ticker="KXBTC15M-PENDING-T100",
                yes=0.52,
                side="YES",
                pending=True,
            ))

            self.assertEqual(self.read_rows(root), [])

    def test_locked_first_call_is_preserved_when_latest_call_changes(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cal = self.calibrator(root)
            event_ticker = "KXBTC15M-FROZEN"
            ticker = "KXBTC15M-FROZEN-T100"
            cal.record_prediction(self.payload(
                generated_at=1_786_100_000,
                event_ticker=event_ticker,
                ticker=ticker,
                yes=0.62,
                side="YES",
                locked_at=1_786_100_000,
            ))
            cal.record_prediction(self.payload(
                generated_at=1_786_100_030,
                event_ticker=event_ticker,
                ticker=ticker,
                yes=0.34,
                side="NO",
                locked_at=1_786_100_000,
                latest_yes=0.34,
            ))

            rows = self.read_rows(root)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["lockedAt"], 1_786_100_000)
        self.assertEqual(rows[0]["yesProbability"], 0.62)
        self.assertEqual(rows[0]["predictedSide"], "YES")
        self.assertEqual(rows[0]["betSide"], "YES")
        self.assertEqual(rows[0]["updatedYesProbability"], 0.34)
        self.assertEqual(rows[0]["updatedPredictedSide"], "NO")
        self.assertEqual(rows[0]["lastPredictionChange"]["currentSide"], "NO")

    def test_legacy_unlocked_row_is_promoted_when_lock_arrives(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = {
                "ticker": "KXBTC15M-LEGACY-T100",
                "eventTicker": "KXBTC15M-LEGACY",
                "horizonMinutes": 15,
                "generatedAt": 1_786_100_000,
                "yesProbability": 0.45,
                "noProbability": 0.55,
                "predictedSide": "NO",
                "betAction": "PASS",
                "betSide": "NO",
                "actual": None,
            }
            (root / "prediction_log.jsonl").write_text(json.dumps(legacy) + "\n", encoding="utf-8")
            cal = self.calibrator(root)
            cal.record_prediction(self.payload(
                generated_at=1_786_100_060,
                event_ticker="KXBTC15M-LEGACY",
                ticker="KXBTC15M-LEGACY-T100",
                yes=0.67,
                side="YES",
                locked_at=1_786_100_060,
            ))

            rows = self.read_rows(root)

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["lockedAt"], 1_786_100_060)
        self.assertEqual(rows[0]["generatedAt"], 1_786_100_060)
        self.assertEqual(rows[0]["yesProbability"], 0.67)
        self.assertEqual(rows[0]["predictedSide"], "YES")


if __name__ == "__main__":
    unittest.main()
