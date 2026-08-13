from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


_CACHE_TTL_SECONDS = 10.0
_TABLE_COUNT_TTL_SECONDS = 300.0
_VOLATILITY_TTL_SECONDS = 60.0
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {}
_SLOW_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


WINDOWS_SECONDS: tuple[tuple[str, int | None], ...] = (
    ("24h", 24 * 3600),
    ("7d", 7 * 24 * 3600),
    ("30d", 30 * 24 * 3600),
    ("all_time", None),
)

CORE_TABLES = (
    "btc_ticks",
    "historical_btc_candles",
    "prediction_snapshots",
    "forecast_predictions",
    "contract_quotes",
    "paper_trades",
    "resolved_outcomes",
    "historical_kalshi_markets",
    "historical_backfill_features",
    "session_hour_rates",
)

PAPER_LEDGER_SCOPE = (
    "(source = 'primary_model_signal' OR source = 'primary_counterfactual' "
    "OR (source = 'ladder_model_signal' AND decision = 'BET'))"
)


class MetricWriter:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self._headers: set[str] = set()

    def add(
        self,
        name: str,
        value: Any,
        labels: dict[str, Any] | None = None,
        *,
        help_text: str = "",
        metric_type: str = "gauge",
    ) -> None:
        rendered = _render_value(value)
        if rendered is None:
            return
        if name not in self._headers:
            help_body = _escape_help(help_text or name.replace("_", " "))
            self.lines.append(f"# HELP {name} {help_body}")
            self.lines.append(f"# TYPE {name} {metric_type}")
            self._headers.add(name)
        label_text = _render_labels(labels or {})
        self.lines.append(f"{name}{label_text} {rendered}")

    def comment(self, text: str) -> None:
        self.lines.append(f"# {text.replace(chr(10), ' ')}")

    def body(self) -> str:
        return "\n".join(self.lines) + "\n"


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()
        _SLOW_CACHE.clear()


def collect_all(
    db_path: str | os.PathLike[str],
    *,
    cache_dir: str | os.PathLike[str] | None = None,
    event_fee_dollars: float | None = None,
    background: dict[str, Any] | None = None,
) -> str:
    now = time.time()
    fee = _float(event_fee_dollars)
    if fee is None:
        fee = _float(os.getenv("EVENT_FEE_DOLLARS")) or 0.02
    key = (str(db_path), str(cache_dir or ""), round(fee, 4))
    with _CACHE_LOCK:
        cached = _CACHE.get("payload")
        if cached and cached.get("key") == key and now - float(cached.get("ts") or 0) < _CACHE_TTL_SECONDS:
            return str(cached["body"])

    started = time.perf_counter()
    writer = MetricWriter()
    success = 1
    try:
        _collect_database_metrics(writer, Path(db_path), fee, int(now))
        _collect_background_metrics(writer, background or {}, int(now))
        _collect_income_metrics(writer, cache_dir)
    except Exception as exc:  # noqa: BLE001
        success = 0
        writer.comment(f"ERROR collecting metrics: {exc}")

    elapsed = time.perf_counter() - started
    writer.add("btc_app_up", 1, help_text="1 if the prediction app process is serving requests")
    writer.add("btc_metrics_collect_success", success, help_text="1 if the last metrics collection completed without error")
    writer.add("btc_metrics_collect_seconds", round(elapsed, 6), help_text="Seconds spent collecting uncached metrics")
    writer.add("btc_metrics_cache_ttl_seconds", _CACHE_TTL_SECONDS, help_text="Metrics cache TTL in seconds")
    writer.add("btc_metrics_cache_age_seconds", 0, help_text="Age of this metrics payload when it was created")
    writer.add("btc_metrics_collected_timestamp", now, help_text="Unix timestamp when metrics were collected")
    body = writer.body()
    with _CACHE_LOCK:
        _CACHE["payload"] = {"key": key, "ts": now, "body": body}
    return body


def _collect_database_metrics(writer: MetricWriter, db_path: Path, fee: float, now: int) -> None:
    writer.add("btc_db_exists", 1 if db_path.exists() else 0, help_text="1 if the SQLite database file exists")
    if db_path.exists():
        writer.add("btc_db_size_bytes", db_path.stat().st_size, help_text="SQLite database file size in bytes")
    if not db_path.exists():
        return

    conn = sqlite3.connect(str(db_path), timeout=2.0)
    conn.row_factory = sqlite3.Row
    try:
        writer.add("btc_db_open_success", 1, help_text="1 if SQLite opened successfully")
        table_counts = _cached_table_counts(conn, str(db_path))
        for table in CORE_TABLES:
            exists = _table_exists(conn, table)
            writer.add("btc_db_table_exists", 1 if exists else 0, {"table": table}, help_text="1 if the SQLite table exists")
            if exists:
                writer.add("btc_db_table_rows", table_counts.get(table, math.nan), {"table": table}, help_text="Fast SQLite table row count or append estimate for large tables")

        if _table_exists(conn, "btc_ticks"):
            _collect_tick_metrics(writer, conn, now)
        if _table_exists(conn, "prediction_snapshots"):
            _collect_snapshot_metrics(writer, conn, now)
        if _table_exists(conn, "forecast_predictions") and _table_exists(conn, "resolved_outcomes"):
            rows = _prediction_rows(conn)
            _collect_prediction_quality_metrics(writer, rows, now)
            _collect_trade_metrics(writer, rows, fee, now)
            _collect_volatility_metrics(writer, conn, str(db_path))
            _collect_prediction_freshness(writer, conn, now)
            _collect_current_prediction_metrics(writer, conn)
        if _table_exists(conn, "paper_trades"):
            _collect_paper_ledger_metrics(writer, conn, now)
        if _table_exists(conn, "historical_backfill_features"):
            _collect_backfill_metrics(writer, conn, now, table_counts.get("historical_backfill_features"))
    finally:
        conn.close()


def _collect_tick_metrics(writer: MetricWriter, conn: sqlite3.Connection, now: int) -> None:
    latest = conn.execute(
        """
        SELECT ts, usd
        FROM btc_ticks
        WHERE usd IS NOT NULL AND usd > 0
        ORDER BY ts DESC
        LIMIT 1
        """
    ).fetchone()
    if latest:
        ts = _int(latest["ts"])
        usd = _float(latest["usd"])
        if ts:
            writer.add("btc_tick_age_seconds", max(0, now - ts), help_text="Seconds since the latest BTC spot tick")
        if usd is not None:
            writer.add("btc_spot_price_usd", usd, help_text="Latest BTC spot price from stored ticks")
            writer.add("btc_current_spot_usd", usd, help_text="Latest BTC spot price from stored ticks")


def _collect_snapshot_metrics(writer: MetricWriter, conn: sqlite3.Connection, now: int) -> None:
    row = conn.execute("SELECT MAX(generated_at) AS latest FROM prediction_snapshots").fetchone()
    latest = _int(row["latest"] if row else None)
    if latest:
        writer.add("btc_snapshot_age_seconds", max(0, now - latest), help_text="Seconds since the latest prediction snapshot")


def _collect_prediction_freshness(writer: MetricWriter, conn: sqlite3.Connection, now: int) -> None:
    row = conn.execute("SELECT MAX(updated_at) AS latest FROM forecast_predictions").fetchone()
    latest = _int(row["latest"] if row else None)
    if latest:
        writer.add("btc_prediction_age_seconds", max(0, now - latest), help_text="Seconds since the latest stored prediction update")


def _collect_current_prediction_metrics(writer: MetricWriter, conn: sqlite3.Connection) -> None:
    latest = conn.execute(
        """
        SELECT bet_action, bet_side, yes_probability
        FROM forecast_predictions
        ORDER BY updated_at DESC
        LIMIT 1
        """
    ).fetchone()
    if latest:
        writer.add(
            "btc_trade_gate_blocked",
            0 if str(latest["bet_action"] or "").upper() == "BET" else 1,
            help_text="1 if the latest stored prediction is not a BUY signal",
        )
    for horizon in (15, 60):
        row = conn.execute(
            """
            SELECT yes_probability, no_probability, bet_action, bet_side
            FROM forecast_predictions
            WHERE horizon_minutes = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (horizon,),
        ).fetchone()
        if not row:
            continue
        yes = _float(row["yes_probability"])
        no = _float(row["no_probability"])
        if no is None and yes is not None:
            no = 1.0 - yes
        labels = {"horizon": f"{horizon}m"}
        writer.add("btc_current_yes_probability", yes, labels, help_text="Latest stored model YES probability")
        writer.add("btc_current_no_probability", no, labels, help_text="Latest stored model NO probability")
        writer.add(
            "btc_current_buy_signal",
            1 if str(row["bet_action"] or "").upper() == "BET" else 0,
            {**labels, "side": str(row["bet_side"] or "").upper() or "NONE"},
            help_text="1 when latest stored prediction is a BUY signal for this horizon",
        )


def _collect_backfill_metrics(writer: MetricWriter, conn: sqlite3.Connection, now: int, row_count: int | None = None) -> None:
    row = conn.execute(
        """
        SELECT MIN(prediction_ts) AS oldest_prediction_ts,
               MAX(prediction_ts) AS newest_prediction_ts
        FROM historical_backfill_features
        """
    ).fetchone()
    total = _int(row_count) or 0
    newest = _int(row["newest_prediction_ts"] if row else None)
    oldest = _int(row["oldest_prediction_ts"] if row else None)
    writer.add("btc_historical_backfill_features_rows", total, help_text="Stored historical feature backfill rows")
    if newest:
        writer.add("btc_historical_backfill_newest_prediction_ts", newest, help_text="Newest historical feature prediction timestamp")
        writer.add("btc_historical_backfill_age_seconds", max(0, now - newest), help_text="Seconds since newest historical backfill feature row")
    if oldest:
        writer.add("btc_historical_backfill_oldest_prediction_ts", oldest, help_text="Oldest historical feature prediction timestamp")


def _prediction_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            fp.id,
            fp.ticker,
            fp.event_ticker,
            fp.horizon_minutes,
            fp.first_generated_at,
            fp.updated_at,
            fp.yes_probability,
            fp.no_probability,
            fp.predicted_side,
            fp.bet_action,
            fp.bet_side,
            fp.bet_edge,
            fp.bet_ask,
            fp.bet_fair,
            COALESCE(fp.actual, ro.actual) AS actual
        FROM forecast_predictions fp
        LEFT JOIN resolved_outcomes ro ON ro.ticker = fp.ticker
        WHERE fp.yes_probability IS NOT NULL
          AND COALESCE(fp.actual, ro.actual) IN (0, 1)
        """
    ).fetchall()


def _collect_prediction_quality_metrics(writer: MetricWriter, rows: list[sqlite3.Row], now: int) -> None:
    for window, seconds in WINDOWS_SECONDS:
        scoped = _window_rows(rows, now, seconds)
        for horizon in (15, 60):
            stats = _event_stats([row for row in scoped if _int(row["horizon_minutes"]) == horizon])
            labels = {"horizon": f"{horizon}m", "window": window}
            writer.add("btc_model_hit_rate", stats["hit_rate"], labels, help_text="Model first-call event hit rate")
            writer.add("btc_model_brier_score", stats["brier"], labels, help_text="Model Brier score, lower is better")
            writer.add("btc_model_resolved_total", stats["samples"], labels, help_text="Resolved prediction rows used for model metrics")
            writer.add("btc_model_correct_total", stats["correct"], labels, help_text="Correct first-call prediction rows")
            writer.add("btc_model_yes_outcome_rate", stats["yes_rate"], labels, help_text="Actual YES outcome rate")


def _collect_trade_metrics(writer: MetricWriter, rows: list[sqlite3.Row], fee: float, now: int) -> None:
    for window, seconds in WINDOWS_SECONDS:
        scoped = _window_rows(rows, now, seconds)
        trades = [_paper_trade(row, fee) for row in scoped]
        trades = [trade for trade in trades if trade]
        trusted = [trade for trade in trades if trade["decision"] == "BET"]
        positive_edge = [trade for trade in trades if trade["edge"] is not None and trade["edge"] > 0]
        skipped_positive = [trade for trade in positive_edge if trade["decision"] != "BET"]
        groups = {
            "all_priced": trades,
            "trusted_buys": trusted,
            "positive_edge": positive_edge,
            "skipped_positive_edge": skipped_positive,
        }
        for group, bucket_rows in groups.items():
            bucket = _trade_bucket(bucket_rows)
            labels = {"group": group, "window": window}
            writer.add("btc_paper_trade_pnl_dollars", bucket["pnl"], labels, help_text="Paper P&L per one contract after buy fee")
            writer.add("btc_paper_trade_count", bucket["count"], labels, help_text="Paper trade count")
            writer.add("btc_paper_trade_hit_rate", bucket["hit_rate"], labels, help_text="Paper trade hit rate")
            writer.add("btc_paper_trade_roi", bucket["roi"], labels, help_text="Paper trade ROI on contract cost")
        shadow = _trade_bucket(trusted)
        writer.add("btc_shadow_trade_hit_rate", shadow["hit_rate"], {"window": window}, help_text="Trusted BUY shadow hit rate")
        writer.add("btc_shadow_trade_pnl_dollars", shadow["pnl"], {"window": window}, help_text="Trusted BUY shadow P&L per one contract")
        writer.add("btc_shadow_trade_count", shadow["count"], {"window": window}, help_text="Trusted BUY shadow trade count")

        for horizon in (15, 60):
            horizon_trades = [trade for trade in trusted if trade["horizon"] == horizon]
            bucket = _trade_bucket(horizon_trades)
            labels = {"horizon": f"{horizon}m", "window": window}
            writer.add("btc_trade_buy_hit_rate", bucket["hit_rate"], labels, help_text="Actual BUY call hit rate")
            writer.add("btc_trade_buy_resolved_total", bucket["count"], labels, help_text="Resolved BUY call count")
            writer.add("btc_trade_buy_pnl_dollars", bucket["pnl"], labels, help_text="BUY call P&L per one contract after buy fee")

    last_24h = _window_rows(rows, now, 24 * 3600)
    income_bucket = _trade_bucket([trade for trade in (_paper_trade(row, fee) for row in last_24h) if trade and trade["decision"] == "BET"])
    writer.add("btc_income_daily_target_dollars", 50, help_text="Daily income target in dollars")
    writer.add("btc_income_paper_pnl_dollars", income_bucket["pnl"], {"window": "24h"}, help_text="Trusted BUY paper P&L over the last 24 hours")
    writer.add("btc_income_progress_ratio", income_bucket["pnl"] / 50 if 50 else math.nan, {"window": "24h"}, help_text="Progress toward the 50 dollar daily target")
    writer.add("btc_income_contracts_to_target", _contracts_to_target(income_bucket["avg_pnl"], 50), {"window": "24h"}, help_text="Estimated one-contract trades needed to reach the 50 dollar target at current avg P&L")


def _collect_paper_ledger_metrics(writer: MetricWriter, conn: sqlite3.Connection, now: int) -> None:
    groups: tuple[tuple[str, str, tuple[Any, ...]], ...] = (
        ("all", PAPER_LEDGER_SCOPE, ()),
        ("model_buys", "source LIKE ? AND decision = ?", ("%model_signal", "BET")),
        (
            "model_signals",
            "source = ? OR (source = ? AND decision = ?)",
            ("primary_model_signal", "ladder_model_signal", "BET"),
        ),
        ("counterfactual_yes", "source = ? AND side = ?", ("primary_counterfactual", "YES")),
        ("counterfactual_no", "source = ? AND side = ?", ("primary_counterfactual", "NO")),
    )
    horizons: tuple[tuple[str, int | None], ...] = (("all", None), ("15m", 15), ("60m", 60))
    for window, seconds in WINDOWS_SECONDS:
        for horizon_label, horizon in horizons:
            for group, group_clause, group_params in groups:
                clauses: list[str] = []
                params: list[Any] = []
                if seconds is not None:
                    clauses.append("generated_at >= ?")
                    params.append(now - seconds)
                if horizon is not None:
                    clauses.append("horizon_minutes = ?")
                    params.append(horizon)
                if group_clause:
                    clauses.append(group_clause)
                    params.extend(group_params)
                bucket = _paper_ledger_bucket(conn, " AND ".join(clauses), tuple(params))
                labels = {"group": group, "horizon": horizon_label, "window": window}
                writer.add("btc_paper_ledger_count", bucket["total"], labels, help_text="Stored paper ledger rows")
                writer.add("btc_paper_ledger_resolved_total", bucket["resolved"], labels, help_text="Resolved paper ledger rows")
                writer.add("btc_paper_ledger_hit_rate", bucket["hit_rate"], labels, help_text="Resolved paper ledger win rate")
                writer.add("btc_paper_ledger_pnl_dollars", bucket["pnl"], labels, help_text="Paper ledger P&L per one contract after buy fee")
                writer.add("btc_paper_ledger_roi", bucket["roi"], labels, help_text="Paper ledger ROI on contract cost")


def _paper_ledger_bucket(conn: sqlite3.Connection, where: str, params: tuple[Any, ...]) -> dict[str, float | int]:
    clause = f"WHERE {where}" if where else ""
    row = conn.execute(
        f"""
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN actual IN (0, 1) THEN 1 ELSE 0 END) AS resolved,
            SUM(CASE WHEN actual IN (0, 1) AND won = 1 THEN 1 ELSE 0 END) AS wins,
            SUM(CASE WHEN actual IN (0, 1) THEN COALESCE(pnl, 0) ELSE 0 END) AS pnl,
            SUM(CASE WHEN actual IN (0, 1) THEN COALESCE(cost, 0) ELSE 0 END) AS cost
        FROM paper_trades
        {clause}
        """,
        params,
    ).fetchone()
    total = int(row["total"] or 0)
    resolved = int(row["resolved"] or 0)
    wins = int(row["wins"] or 0)
    pnl = float(row["pnl"] or 0.0)
    cost = float(row["cost"] or 0.0)
    return {
        "total": total,
        "resolved": resolved,
        "wins": wins,
        "pnl": round(pnl, 4),
        "hit_rate": (wins / resolved) if resolved else math.nan,
        "roi": (pnl / cost) if cost > 0 else math.nan,
    }


def _collect_volatility_metrics(writer: MetricWriter, conn: sqlite3.Connection, db_key: str) -> None:
    counts = _cached_volatility_counts(conn, db_key)
    total = sum(counts.values())
    unknown = counts.get("unknown", 0)
    writer.add("btc_vol_regime_unknown_rate", (unknown / total) if total else math.nan, help_text="Fraction of recent prediction rows with unknown volatility regime")
    for regime, count in sorted(counts.items()):
        writer.add("btc_vol_regime_rate", count / total if total else math.nan, {"regime": regime}, help_text="Recent prediction volatility regime share")
        writer.add("btc_vol_regime_rows", count, {"regime": regime}, help_text="Recent prediction rows by volatility regime")


def _collect_background_metrics(writer: MetricWriter, background: dict[str, Any], now: int) -> None:
    if not background:
        return
    writer.add("btc_background_collector_enabled", 1 if background.get("enabled") else 0, help_text="1 if background collector is enabled")
    writer.add("btc_background_collector_running", 1 if background.get("running") else 0, help_text="1 if background collector is running")
    writer.add("btc_background_loop_count", _int(background.get("loopCount")) or 0, help_text="Background collector loop count")
    for key, task in (
        ("lastSpotAt", "spot"),
        ("lastPredictionAt", "prediction"),
        ("lastOutcomeSyncAt", "outcome"),
        ("lastHistorySyncAt", "history"),
        ("lastFeatureSyncAt", "feature_backfill"),
    ):
        ts = _int(background.get(key))
        if ts:
            writer.add("btc_background_task_age_seconds", max(0, now - ts), {"task": task}, help_text="Seconds since background task last ran")
    for key, task in (
        ("spotEverySeconds", "spot"),
        ("predictionEverySeconds", "prediction"),
        ("outcomeEverySeconds", "outcome"),
        ("historyEverySeconds", "history"),
    ):
        value = _float(background.get(key))
        if value is not None:
            writer.add("btc_background_interval_seconds", value, {"task": task}, help_text="Configured background task interval")


def _collect_income_metrics(writer: MetricWriter, cache_dir: str | os.PathLike[str] | None) -> None:
    if not cache_dir:
        return
    path = Path(cache_dir) / "income_daily.json"
    if not path.exists():
        writer.add("btc_income_tracker_file_exists", 0, help_text="1 if income_daily.json exists")
        return
    writer.add("btc_income_tracker_file_exists", 1, help_text="1 if income_daily.json exists")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    pnl_cents = _float(payload.get("pnl_cents")) or 0.0
    target = _float(payload.get("target_dollars")) or 50.0
    writer.add("btc_income_daily_pnl_dollars", round(pnl_cents / 100, 2), help_text="Income tracker daily P&L in dollars")
    writer.add("btc_income_daily_target_configured_dollars", target, help_text="Income tracker configured daily target")
    writer.add("btc_income_daily_wins", _int(payload.get("wins")) or 0, help_text="Income tracker daily wins")
    writer.add("btc_income_daily_losses", _int(payload.get("losses")) or 0, help_text="Income tracker daily losses")
    writer.add("btc_income_stopped", 1 if payload.get("stopped") else 0, help_text="1 if daily stop or loss rule is triggered")


def _event_stats(rows: list[sqlite3.Row]) -> dict[str, float | int]:
    samples = len(rows)
    if not samples:
        return {"samples": 0, "correct": 0, "hit_rate": math.nan, "brier": math.nan, "yes_rate": math.nan}
    correct = 0
    brier_sum = 0.0
    yes_count = 0
    for row in rows:
        actual = int(row["actual"])
        yes = _clamp(_float(row["yes_probability"]) or 0.5, 0.01, 0.99)
        if (yes >= 0.5 and actual == 1) or (yes < 0.5 and actual == 0):
            correct += 1
        if actual == 1:
            yes_count += 1
        brier_sum += (yes - actual) ** 2
    return {
        "samples": samples,
        "correct": correct,
        "hit_rate": correct / samples,
        "brier": brier_sum / samples,
        "yes_rate": yes_count / samples,
    }


def _paper_trade(row: sqlite3.Row, fee: float) -> dict[str, Any] | None:
    side = str(row["bet_side"] or "").upper()
    actual = _int(row["actual"])
    ask = _float(row["bet_ask"])
    if side not in {"YES", "NO"} or actual not in (0, 1) or ask is None or ask <= 0 or ask >= 1:
        return None
    won = (side == "YES" and actual == 1) or (side == "NO" and actual == 0)
    cost = ask + fee
    return {
        "horizon": _int(row["horizon_minutes"]) or 0,
        "decision": str(row["bet_action"] or "PASS").upper(),
        "side": side,
        "edge": _float(row["bet_edge"]),
        "won": won,
        "cost": cost,
        "pnl": (1.0 if won else 0.0) - cost,
    }


def _trade_bucket(trades: list[dict[str, Any]]) -> dict[str, float | int]:
    count = len(trades)
    wins = sum(1 for trade in trades if trade["won"])
    pnl = sum(float(trade["pnl"]) for trade in trades)
    cost = sum(float(trade["cost"]) for trade in trades)
    return {
        "count": count,
        "wins": wins,
        "pnl": round(pnl, 4),
        "cost": round(cost, 4),
        "avg_pnl": round(pnl / count, 4) if count else math.nan,
        "hit_rate": (wins / count) if count else math.nan,
        "roi": (pnl / cost) if cost > 0 else math.nan,
    }


def _contracts_to_target(avg_pnl: float | int | None, target: float) -> float:
    value = _float(avg_pnl)
    if value is None or not math.isfinite(value) or value <= 0:
        return math.nan
    return math.ceil(target / value)


def _window_rows(rows: list[sqlite3.Row], now: int, seconds: int | None) -> list[sqlite3.Row]:
    if seconds is None:
        return rows
    cutoff = now - seconds
    return [row for row in rows if (_int(row["first_generated_at"]) or 0) >= cutoff]


def _extract_volatility_regime(raw_payload: Any) -> str:
    payload = _loads(raw_payload)
    if not isinstance(payload, dict):
        return "unknown"
    candidates = [
        payload.get("volatilityRegime"),
        (payload.get("volatilityProfile") or {}).get("regime") if isinstance(payload.get("volatilityProfile"), dict) else None,
        (payload.get("contractPricing") or {}).get("volatilityRegime") if isinstance(payload.get("contractPricing"), dict) else None,
        ((payload.get("eventOutcome") or {}).get("volatilityRegime") if isinstance(payload.get("eventOutcome"), dict) else None),
    ]
    for candidate in candidates:
        value = str(candidate or "").strip().lower()
        if value:
            return value
    return "unknown"


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1", (table,)).fetchone()
    return bool(row)


def _table_count(conn: sqlite3.Connection, table: str) -> int:
    safe_table = "".join(ch for ch in table if ch.isalnum() or ch == "_")
    if safe_table not in {"forecast_predictions", "paper_trades", "session_hour_rates"}:
        row = conn.execute(f"SELECT MAX(rowid) AS count FROM {safe_table}").fetchone()
        return int(row["count"] or 0)
    row = conn.execute(f"SELECT COUNT(*) AS count FROM {safe_table}").fetchone()
    return int(row["count"] or 0)


def _cached_table_counts(conn: sqlite3.Connection, db_key: str) -> dict[str, int]:
    cache_key = (db_key, "table_counts")
    cached = _slow_cache_get(cache_key, _TABLE_COUNT_TTL_SECONDS)
    if cached is not None:
        return dict(cached)
    counts: dict[str, int] = {}
    for table in CORE_TABLES:
        if _table_exists(conn, table):
            counts[table] = _table_count(conn, table)
    _slow_cache_set(cache_key, counts)
    return counts


def _cached_volatility_counts(conn: sqlite3.Connection, db_key: str) -> dict[str, int]:
    cache_key = (db_key, "volatility_counts")
    cached = _slow_cache_get(cache_key, _VOLATILITY_TTL_SECONDS)
    if cached is not None:
        return {str(key): int(value) for key, value in cached.items()}
    recent = conn.execute(
        """
        SELECT payload_json
        FROM forecast_predictions
        WHERE payload_json IS NOT NULL AND payload_json != ''
        ORDER BY first_generated_at DESC
        LIMIT 25
        """
    ).fetchall()
    counts: dict[str, int] = {}
    for row in recent:
        regime = _extract_volatility_regime(row["payload_json"])
        counts[regime] = counts.get(regime, 0) + 1
    _slow_cache_set(cache_key, counts)
    return counts


def _slow_cache_get(cache_key: tuple[str, str], ttl_seconds: float) -> dict[str, Any] | None:
    now = time.time()
    with _CACHE_LOCK:
        cached = _SLOW_CACHE.get(cache_key)
        if cached and now - float(cached.get("ts") or 0) < ttl_seconds:
            return dict(cached.get("value") or {})
    return None


def _slow_cache_set(cache_key: tuple[str, str], value: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        _SLOW_CACHE[cache_key] = {"ts": time.time(), "value": dict(value)}


def _render_labels(labels: dict[str, Any]) -> str:
    if not labels:
        return ""
    parts = [f'{key}="{_escape_label(value)}"' for key, value in labels.items()]
    return "{" + ",".join(parts) + "}"


def _render_value(value: Any) -> str | None:
    numeric = _float(value)
    if numeric is None:
        return None
    if math.isnan(numeric):
        return "NaN"
    if math.isinf(numeric):
        return None
    if numeric.is_integer():
        return str(int(numeric))
    return f"{numeric:.12g}"


def _escape_label(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _escape_help(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", " ")


def _loads(value: Any) -> Any:
    if not value:
        return None
    if isinstance(value, dict):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, json.JSONDecodeError):
        return None


def _float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    try:
        if value is None or value == "":
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
