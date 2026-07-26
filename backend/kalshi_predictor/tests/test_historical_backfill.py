import math
import tempfile
import time
import unittest
from pathlib import Path

from backend.kalshi_predictor.database import TenDayStore
from backend.kalshi_predictor.features import BtcMinuteCandle
from backend.kalshi_predictor.historical_backfill import BackfillMarket, HistoricalBackfillJob


class HistoricalBackfillTests(unittest.TestCase):
    def test_feature_row_uses_only_candles_before_prediction_time(self) -> None:
        close_ts = 10_000
        market = BackfillMarket(
            ticker="KXBTC15M-TEST",
            event_ticker="KXBTC15M-EVENT",
            series_ticker="KXBTC15M",
            horizon_minutes=15,
            close_ts=close_ts,
            close_time="2026-07-01T00:00:00Z",
            strike=100.0,
            strike_label="$100",
            actual=1,
            market={"ticker": "KXBTC15M-TEST"},
        )
        prediction_ts = close_ts - 15 * 60
        candles = [
            BtcMinuteCandle(ts=prediction_ts - (40 - i) * 60, open=90 + i, high=91 + i, low=89 + i, close=90 + i, volume=10)
            for i in range(41)
        ]
        candles.append(BtcMinuteCandle(ts=close_ts, open=500, high=500, low=500, close=500, volume=10))
        row = HistoricalBackfillJob(None, None)._feature_row(market, candles)  # type: ignore[arg-type]
        self.assertIsNotNone(row)
        assert row is not None
        self.assertEqual(row["btcPrediction"], 130)
        self.assertEqual(row["btcClose"], 500)
        self.assertNotEqual(row["btcPrediction"], row["btcClose"])
        self.assertLess(row["priceDistancePct"], 0)

    def test_store_records_backfill_feature_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TenDayStore(Path(tmp) / "test.sqlite3", retention_days=30)
            now = int(time.time())
            written = store.record_backfill_features([{
                "ticker": "TEST-TICKER",
                "eventTicker": "TEST-EVENT",
                "seriesTicker": "KXBTC15M",
                "horizonMinutes": 15,
                "closeTs": now,
                "predictionTs": now - 900,
                "actual": 1,
                "actualLabel": "YES",
                "btcPrediction": 100.0,
                "btcClose": 101.0,
                "return1m": math.log(101 / 100),
                "candleSamples": 30,
            }])
            stats = store.backfill_feature_stats()
        self.assertEqual(written, 1)
        self.assertEqual(stats["rows"], 1)
        self.assertEqual(stats["yesCount"], 1)
        self.assertEqual(stats["bySeries"][0]["seriesTicker"], "KXBTC15M")

    def test_stored_history_builds_backfill_features_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TenDayStore(Path(tmp) / "test.sqlite3", retention_days=30)
            close_ts = int(time.time()) - 600
            start_ts = close_ts - 4 * 3600
            candles = []
            for i in range(245):
                ts = start_ts + i * 60
                price = 100.0 + i * 0.1
                candles.append({
                    "ts": ts,
                    "open": price,
                    "high": price + 0.2,
                    "low": price - 0.2,
                    "close": price,
                    "volume": 10.0,
                    "source": "unit-test",
                })
            store.record_historical_btc_candles(candles)
            store.record_historical_outcomes([{
                "ticker": "KXBTC15M-STORED-TEST",
                "eventTicker": "KXBTC15M-STORED",
                "seriesTicker": "KXBTC15M",
                "title": "Stored test",
                "closeTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(close_ts)),
                "strike": 110.0,
                "strikeLabel": "Target Price: $110.00",
                "actual": 1,
                "actualLabel": "YES",
                "kalshiStatus": "finalized",
                "kalshiResult": "yes",
                "payload": {"ticker": "KXBTC15M-STORED-TEST"},
            }])
            result = HistoricalBackfillJob(None, store).run_from_store(days=2, series=("KXBTC15M",))  # type: ignore[arg-type]
            stats = store.backfill_feature_stats()

        self.assertEqual(result["featureRowsWritten"], 1)
        self.assertEqual(stats["rows"], 1)
        self.assertEqual(stats["bySeries"][0]["seriesTicker"], "KXBTC15M")

    def test_incremental_store_backfill_fetches_missing_candle_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TenDayStore(Path(tmp) / "test.sqlite3", retention_days=30)
            close_ts = int(time.time()) - 600
            store.record_historical_outcomes([{
                "ticker": "KXBTC15M-INCREMENTAL-TEST",
                "eventTicker": "KXBTC15M-INCREMENTAL",
                "seriesTicker": "KXBTC15M",
                "title": "Incremental stored test",
                "closeTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(close_ts)),
                "strike": 110.0,
                "strikeLabel": "Target Price: $110.00",
                "actual": 0,
                "actualLabel": "NO",
                "kalshiStatus": "finalized",
                "kalshiResult": "no",
                "payload": {"ticker": "KXBTC15M-INCREMENTAL-TEST"},
            }])
            start_ts = close_ts - 4 * 3600
            candles = [
                BtcMinuteCandle(
                    ts=start_ts + i * 60,
                    open=100.0 + i * 0.1,
                    high=100.2 + i * 0.1,
                    low=99.8 + i * 0.1,
                    close=100.0 + i * 0.1,
                    volume=10,
                )
                for i in range(245)
            ]
            job = HistoricalBackfillJob(None, store)  # type: ignore[arg-type]
            job._load_btc_candles = lambda _start, _end: (candles, len(candles))  # type: ignore[method-assign]
            result = job.run_incremental_from_store(days=2, series=("KXBTC15M",), max_markets=10)
            stats = store.backfill_feature_stats()

        self.assertEqual(result["featureRowsWritten"], 1)
        self.assertEqual(result["btcCandlesFetched"], len(candles))
        self.assertEqual(stats["rows"], 1)


if __name__ == "__main__":
    unittest.main()
