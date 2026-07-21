from __future__ import annotations

from datetime import datetime, timezone
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

from backend.kalshi_predictor.learning import OnlineCalibrator


def ts(year: int, month: int, day: int, hour: int, minute: int) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp())


def row(ticker: str, generated_at: int, horizon: int = 15) -> dict[str, object]:
    return {
        "ticker": ticker,
        "eventTicker": ticker,
        "horizonMinutes": horizon,
        "generatedAt": generated_at,
        "yesProbability": 0.7,
        "actual": 1,
        "betAction": "PASS",
        "predictedSide": "YES",
    }


class DashboardTimeFilterTests(unittest.TestCase):
    def calibrator(self) -> OnlineCalibrator:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        return OnlineCalibrator(root / "prediction_log.jsonl", root / "calibration.json")

    def test_date_range_filters_rows_before_pagination(self) -> None:
        cal = self.calibrator()
        rows = [
            row("old", ts(2026, 7, 14, 16, 0)),
            row("inside", ts(2026, 7, 15, 16, 0)),
            row("new", ts(2026, 7, 16, 16, 0)),
        ]
        result = cal.performance(
            rows=rows,
            page=1,
            page_size=10,
            filters={
                "horizon": "15",
                "dateFromTs": str(ts(2026, 7, 15, 0, 0)),
                "dateToTs": str(ts(2026, 7, 15, 23, 59)),
            },
        )

        self.assertEqual(result["filteredSummary"]["total"], 1)
        self.assertEqual([item["ticker"] for item in result["recent"]], ["inside"])

    def test_time_of_day_filter_uses_browser_timezone_offset(self) -> None:
        cal = self.calibrator()
        rows = [
            row("morning", ts(2026, 7, 15, 16, 30)),  # 09:30 with UTC-7 offset.
            row("late", ts(2026, 7, 15, 18, 30)),  # 11:30 with UTC-7 offset.
        ]
        result = cal.performance(
            rows=rows,
            page=1,
            page_size=10,
            filters={
                "horizon": "15",
                "timeFromMinutes": str(9 * 60),
                "timeToMinutes": str(10 * 60),
                "tzOffsetMinutes": "420",
            },
        )

        self.assertEqual(result["filteredSummary"]["total"], 1)
        self.assertEqual([item["ticker"] for item in result["recent"]], ["morning"])

    def test_time_of_day_filter_can_span_midnight(self) -> None:
        cal = self.calibrator()
        rows = [
            row("night", ts(2026, 7, 15, 6, 30)),  # 23:30 previous local day with UTC-7 offset.
            row("middle", ts(2026, 7, 15, 9, 0)),  # 02:00 local.
            row("morning", ts(2026, 7, 15, 16, 0)),  # 09:00 local.
        ]
        result = cal.performance(
            rows=rows,
            page=1,
            page_size=10,
            filters={
                "horizon": "15",
                "timeFromMinutes": str(22 * 60),
                "timeToMinutes": str(2 * 60),
                "tzOffsetMinutes": "420",
            },
        )

        self.assertEqual(result["filteredSummary"]["total"], 2)
        self.assertEqual({item["ticker"] for item in result["recent"]}, {"night", "middle"})


if __name__ == "__main__":
    unittest.main()
