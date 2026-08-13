from __future__ import annotations

import json
import sqlite3
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.kalshi_predictor.database import TenDayStore
from backend.kalshi_predictor.metrics_collector import clear_cache, collect_all


class MetricsCollectorTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_cache()

    def tearDown(self) -> None:
        clear_cache()

    def test_collects_model_trade_and_freshness_metrics(self) -> None:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "metrics.sqlite3"
            TenDayStore(db_path, retention_days=30)
            now = int(time.time())
            with sqlite3.connect(db_path) as conn:
                self._insert_forecast(
                    conn,
                    "15:win",
                    "win",
                    15,
                    now - 100,
                    yes_probability=0.70,
                    actual=1,
                    bet_action="BET",
                    bet_side="YES",
                    bet_ask=0.40,
                    bet_edge=0.20,
                    volatility="quiet",
                )
                self._insert_forecast(
                    conn,
                    "60:miss",
                    "miss",
                    60,
                    now - 200,
                    yes_probability=0.80,
                    actual=0,
                    bet_action="BET",
                    bet_side="YES",
                    bet_ask=0.30,
                    bet_edge=0.10,
                    volatility="high",
                )
                self._insert_forecast(
                    conn,
                    "60:correct-skip",
                    "correct-skip",
                    60,
                    now - 300,
                    yes_probability=0.20,
                    actual=0,
                    bet_action="PASS",
                    bet_side="NO",
                    bet_ask=0.25,
                    bet_edge=0.08,
                    volatility="normal",
                )
                conn.execute(
                    """
                    INSERT INTO btc_ticks (ts, source, usd, created_at)
                    VALUES (?, 'test', 65000, ?)
                    """,
                    (now - 3, now - 3),
                )
                conn.execute(
                    """
                    INSERT INTO historical_backfill_features (
                        ticker, event_ticker, series_ticker, horizon_minutes,
                        close_ts, prediction_ts, actual, actual_label, updated_at
                    ) VALUES ('hist-1', 'hist-event', 'KXBTC15M', 15, ?, ?, 1, 'YES', ?)
                    """,
                    (now - 60, now - 120, now - 60),
                )
                conn.execute(
                    """
                    INSERT INTO paper_trades (
                        id, ticker, event_ticker, horizon_minutes, generated_at,
                        updated_at, source, decision, side, ask, fee, cost,
                        actual, won, pnl, resolved_at
                    ) VALUES (
                        'paper-1', 'win', 'event-win', 15, ?, ?, 'primary_model_signal',
                        'BET', 'YES', 0.40, 0.02, 0.42, 1, 1, 0.58, ?
                    )
                    """,
                    (now - 100, now - 90, now - 80),
                )

            body = collect_all(
                str(db_path),
                cache_dir=tmp,
                event_fee_dollars=0.02,
                background={"enabled": True, "running": True, "loopCount": 3, "lastSpotAt": now - 1},
            )

        self.assertIn('btc_model_hit_rate{horizon="15m",window="24h"} 1', body)
        self.assertIn('btc_model_hit_rate{horizon="60m",window="24h"} 0.5', body)
        self.assertIn('btc_trade_buy_hit_rate{horizon="60m",window="24h"} 0', body)
        self.assertIn('btc_shadow_trade_pnl_dollars{window="24h"} 0.26', body)
        self.assertIn('btc_income_paper_pnl_dollars{window="24h"} 0.26', body)
        self.assertIn('btc_paper_ledger_count{group="model_buys",horizon="15m",window="24h"} 1', body)
        self.assertIn('btc_paper_ledger_hit_rate{group="model_buys",horizon="15m",window="24h"} 1', body)
        self.assertIn('btc_paper_ledger_pnl_dollars{group="model_buys",horizon="15m",window="24h"} 0.58', body)
        self.assertIn("btc_tick_age_seconds", body)
        self.assertIn("btc_historical_backfill_features_rows 1", body)
        self.assertIn("btc_background_collector_running 1", body)
        self.assertIn("btc_metrics_collect_success 1", body)

    def _insert_forecast(
        self,
        conn: sqlite3.Connection,
        prediction_id: str,
        ticker: str,
        horizon: int,
        generated_at: int,
        *,
        yes_probability: float,
        actual: int,
        bet_action: str,
        bet_side: str,
        bet_ask: float,
        bet_edge: float,
        volatility: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO forecast_predictions (
                id, ticker, event_ticker, horizon_minutes, first_generated_at,
                updated_at, yes_probability, no_probability, predicted_side,
                bet_action, bet_side, bet_edge, bet_ask, bet_fair, actual,
                actual_label, resolved_at, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                prediction_id,
                ticker,
                f"event-{ticker}",
                horizon,
                generated_at,
                generated_at + 10,
                yes_probability,
                1.0 - yes_probability,
                "YES" if yes_probability >= 0.5 else "NO",
                bet_action,
                bet_side,
                bet_edge,
                bet_ask,
                yes_probability if bet_side == "YES" else 1.0 - yes_probability,
                actual,
                "YES" if actual == 1 else "NO",
                generated_at + 20,
                json.dumps({"volatilityRegime": volatility}),
            ),
        )
        conn.execute(
            """
            INSERT INTO resolved_outcomes (
                ticker, event_ticker, actual, actual_label, resolved_at,
                kalshi_status, kalshi_result, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'finalized', ?, ?)
            """,
            (
                ticker,
                f"event-{ticker}",
                actual,
                "YES" if actual == 1 else "NO",
                generated_at + 20,
                "yes" if actual == 1 else "no",
                generated_at + 20,
            ),
        )


if __name__ == "__main__":
    unittest.main()
