from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

from .http import HttpError


class OnlineCalibrator:
    DEFAULT_FEE = 0.02

    def __init__(self, log_file: Path, model_file: Path):
        self.log_file = log_file
        self.model_file = model_file

    def apply(self, forecast: dict[str, Any], market: dict[str, Any]) -> dict[str, Any]:
        raw_yes = self._clamp(float(forecast.get("yesProbability") or 0.5), 0.01, 0.99)
        model = self._load_model()
        if model.get("trainedSamples", 0) >= 6:
            x = self._features(raw_yes, int(forecast.get("horizonMinutes") or 0), market)
            calibrated = self._sigmoid(sum(w * v for w, v in zip(model["weights"], x)))
            yes = self._clamp((0.72 * calibrated) + (0.28 * raw_yes), 0.01, 0.99)
            learning_mode = "ml-calibrated"
        else:
            yes = raw_yes
            learning_mode = "collecting-outcomes"
        next_forecast = dict(forecast)
        next_forecast.update({
            "rawYesProbability": raw_yes,
            "rawNoProbability": 1.0 - raw_yes,
            "yesProbability": yes,
            "noProbability": 1.0 - yes,
            "predictedYes": yes,
            "currentYes": yes,
            "direction": "up" if yes >= 0.56 else "down" if yes <= 0.44 else "flat",
            "eventOutcome": self._event_outcome(yes, learning_mode, model),
        })
        return next_forecast

    def refresh(self, client: Any, max_checks: int = 24) -> dict[str, Any]:
        rows = self._read_rows()
        changed = False
        checks = 0
        due_rows = [
            row for row in rows
            if row.get("actual") not in (0, 1) and row.get("ticker") and self._is_due_for_result(row)
        ]
        due_rows.sort(key=lambda row: self._sort_ts(row))
        for row in due_rows[:max_checks]:
            ticker = row.get("ticker")
            try:
                payload = client.get_market(str(ticker))
                market = payload.get("market", payload)
            except (HttpError, RuntimeError):
                continue
            actual = self._actual_from_market(market)
            checks += 1
            if actual is None:
                continue
            row["actual"] = actual
            row["actualLabel"] = "YES" if actual == 1 else "NO"
            row["resolvedAt"] = int(time.time())
            row["kalshiStatus"] = market.get("status", "")
            row["kalshiResult"] = market.get("result", "")
            changed = True
        if changed:
            self._write_rows(rows)
        model = self._train(rows)
        self._write_model(model)
        return self.status(model, rows)

    def record_prediction(self, payload: dict[str, Any]) -> None:
        market = payload.get("market") or {}
        market_ticker = market.get("ticker")
        if not market_ticker or market_ticker == "SIMULATED-BTC":
            return
        rows = self._read_rows()
        now = int(time.time())
        existing_by_key = {self._row_key(row): row for row in rows}
        new_rows = []
        for forecast in payload.get("forecasts", []):
            horizon = int(forecast.get("horizonMinutes") or 0)
            locked_at = self._locked_at(forecast)
            if self._is_unofficial_first_call(forecast, horizon, locked_at):
                continue
            contract = forecast.get("selectedContract") or forecast.get("contract") or {}
            bet_signal = forecast.get("betSignal") if isinstance(forecast.get("betSignal"), dict) else {}
            first_bet_signal = forecast.get("firstBetSignal") if isinstance(forecast.get("firstBetSignal"), dict) else bet_signal
            ticker = contract.get("ticker") or market_ticker
            event_ticker = contract.get("eventTicker") or market.get("event_ticker", "")
            if not ticker:
                continue
            key = (event_ticker or ticker, horizon)
            raw_yes = float(forecast.get("rawYesProbability", forecast.get("yesProbability", 0.5)) or 0.5)
            outcome = forecast.get("eventOutcome") if isinstance(forecast.get("eventOutcome"), dict) else {}
            yes = self._safe_float(outcome.get("yesProbability"), None)
            if yes is None:
                yes = self._safe_float(forecast.get("yesProbability"), raw_yes) or raw_yes
            predicted_side = outcome.get("predictedSide") or ("YES" if yes >= 0.5 else "NO")
            change = forecast.get("predictionChange") or {}
            latest_forecast = (
                forecast.get("stableLatestForecast")
                if isinstance(forecast.get("stableLatestForecast"), dict)
                else forecast.get("latestForecast")
                if isinstance(forecast.get("latestForecast"), dict)
                else {}
            )
            latest_outcome = latest_forecast.get("eventOutcome") if isinstance(latest_forecast.get("eventOutcome"), dict) else {}
            updated_yes = self._safe_float(latest_outcome.get("yesProbability"), None)
            if updated_yes is None:
                updated_yes = self._safe_float(latest_forecast.get("yesProbability"), None)
            if updated_yes is None:
                updated_yes = self._safe_float(change.get("currentYesProbability"), yes)
            updated_no = self._safe_float(latest_outcome.get("noProbability"), None)
            if updated_no is None:
                updated_no = self._safe_float(latest_forecast.get("noProbability"), None)
            if updated_no is None and updated_yes is not None:
                updated_no = 1.0 - updated_yes
            updated_side = (
                latest_outcome.get("predictedSide")
                or latest_forecast.get("predictedSide")
                or change.get("currentSide")
                or ("YES" if (updated_yes if updated_yes is not None else yes) >= 0.5 else "NO")
            )
            comparison_yes = updated_yes if updated_yes is not None else yes
            comparison_side = updated_side or predicted_side
            market_yes = self._forecast_market_yes(forecast, market)
            current_strike = contract.get("strike")
            current_strike_label = contract.get("strikeLabel", "")
            if key in existing_by_key:
                row = existing_by_key[key]
                if row.get("actual") in (0, 1):
                    continue
                has_existing_lock = bool(row.get("lockedAt"))
                previous_yes = float(row.get("yesProbability") or 0.5)
                previous_side = row.get("predictedSide") or ("YES" if previous_yes >= 0.5 else "NO")
                previous_bet = f"{row.get('betAction') or ''} {row.get('betSide') or ''}".strip()
                current_bet = f"{bet_signal.get('action') or ''} {bet_signal.get('side') or ''}".strip()
                previous_strike_label = row.get("strikeLabel") or ""
                previous_ticker = row.get("ticker") or ""
                strike_changed = bool(current_strike_label and previous_strike_label and current_strike_label != previous_strike_label)
                ticker_changed = bool(ticker and previous_ticker and ticker != previous_ticker)
                changed = (
                    bool(change.get("changed"))
                    or abs(comparison_yes - previous_yes) >= 0.015
                    or previous_side != comparison_side
                    or previous_bet != current_bet
                    or strike_changed
                    or ticker_changed
                )
                if changed:
                    history = row.get("predictionChanges")
                    if not isinstance(history, list):
                        history = []
                    summary = change.get("summary") or f"Updated YES moved {(comparison_yes - previous_yes) * 100:+.1f}%."
                    if strike_changed:
                        summary += f" Selected strike changed from {previous_strike_label} to {current_strike_label}."
                    next_change = {
                        "at": now,
                        "previousYesProbability": previous_yes,
                        "currentYesProbability": change.get("currentYesProbability", comparison_yes),
                        "previousSide": previous_side,
                        "currentSide": change.get("currentSide", comparison_side),
                        "previousTradeDecision": previous_bet,
                        "currentTradeDecision": change.get("currentTradeDecision", current_bet),
                        "previousStrikeLabel": previous_strike_label,
                        "currentStrikeLabel": change.get("currentStrikeLabel", current_strike_label),
                        "previousTicker": previous_ticker,
                        "currentTicker": ticker,
                        "summary": summary,
                    }
                    if not history or not self._same_change(history[-1], next_change):
                        history.append(next_change)
                    row["predictionChanges"] = history[-12:]
                    row["lastPredictionChange"] = row["predictionChanges"][-1]
                row.update({
                    "lastUpdatedAt": now,
                    "modelMode": payload.get("mode", ""),
                    "btcPrice": (payload.get("btcPrice") or {}).get("usd"),
                    "marketYes": market_yes,
                    "updatedYesProbability": updated_yes,
                    "updatedNoProbability": updated_no,
                    "updatedPredictedSide": updated_side,
                    "projectedClosePrice": forecast.get("projectedClosePrice"),
                    "projectedCloseLow": forecast.get("projectedCloseLow"),
                    "projectedCloseHigh": forecast.get("projectedCloseHigh"),
                })
                if not has_existing_lock and locked_at:
                    row.update({
                        "ticker": ticker,
                        "eventTicker": event_ticker,
                        "title": contract.get("title") or row.get("title", "") or market.get("title", ""),
                        "closeTime": contract.get("closeTime") or row.get("closeTime", "") or market.get("close_time", ""),
                        "generatedAt": locked_at,
                        "generatedBucket": locked_at // 300,
                        "strike": current_strike,
                        "strikeLabel": current_strike_label,
                        "rawYesProbability": raw_yes,
                        "yesProbability": yes,
                        "noProbability": 1.0 - yes,
                        "predictedSide": predicted_side,
                        "betAction": first_bet_signal.get("action", ""),
                        "betSide": first_bet_signal.get("side", ""),
                        "betDecisionLabel": first_bet_signal.get("decisionLabel", ""),
                        "betEdge": first_bet_signal.get("edge"),
                        "betAsk": first_bet_signal.get("ask"),
                        "betFair": first_bet_signal.get("fairPrice"),
                        "lockedAt": locked_at,
                    })
                elif locked_at and not row.get("lockedAt"):
                    row["lockedAt"] = locked_at
                continue
            new_rows.append({
                "ticker": ticker,
                "eventTicker": event_ticker,
                "title": contract.get("title") or market.get("title", ""),
                "closeTime": contract.get("closeTime") or market.get("close_time", ""),
                "horizonMinutes": horizon,
                "generatedAt": locked_at or now,
                "generatedBucket": (locked_at or now) // 300,
                "modelMode": payload.get("mode", ""),
                "btcPrice": (payload.get("btcPrice") or {}).get("usd"),
                "strike": current_strike,
                "strikeLabel": current_strike_label,
                "marketYes": market_yes,
                "rawYesProbability": raw_yes,
                "yesProbability": yes,
                "noProbability": 1.0 - yes,
                "predictedSide": predicted_side,
                "updatedYesProbability": updated_yes,
                "updatedNoProbability": updated_no,
                "updatedPredictedSide": updated_side,
                "betAction": first_bet_signal.get("action", ""),
                "betSide": first_bet_signal.get("side", ""),
                "betDecisionLabel": first_bet_signal.get("decisionLabel", ""),
                "betEdge": first_bet_signal.get("edge"),
                "betAsk": first_bet_signal.get("ask"),
                "betFair": first_bet_signal.get("fairPrice"),
                "lockedAt": locked_at,
                "projectedClosePrice": forecast.get("projectedClosePrice"),
                "projectedCloseLow": forecast.get("projectedCloseLow"),
                "projectedCloseHigh": forecast.get("projectedCloseHigh"),
                "lastUpdatedAt": now,
                "predictionChanges": [],
                "lastPredictionChange": change if change.get("changed") else None,
                "actual": None,
            })
        if not new_rows:
            self._write_rows(rows[-2500:])
            return
        rows.extend(new_rows)
        self._write_rows(rows[-2500:])

    def status(self, model: dict[str, Any] | None = None, rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        rows = self._read_rows() if rows is None else rows
        model = self._load_model() if model is None else model
        resolved = [row for row in rows if row.get("actual") in (0, 1)]
        pending = [row for row in rows if row.get("actual") not in (0, 1)]
        trained_samples = max(len(resolved), int(model.get("trainedSamples", 0) or 0))
        return {
            "mode": "online-logistic-calibration",
            "trainedSamples": trained_samples,
            "pendingSamples": len(pending),
            "brierScore": model.get("brierScore"),
            "lastUpdatedAt": model.get("updatedAt"),
            "status": "learning from resolved Kalshi outcomes" if trained_samples else "collecting predictions until Kalshi resolves events",
        }

    def retrain(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        collapsed = self._collapse_rows(rows)
        model = self._train(collapsed)
        self._write_model(model)
        return self.status(model, collapsed)

    def performance(
        self,
        client: Any | None = None,
        max_checks: int = 80,
        rows: list[dict[str, Any]] | None = None,
        page: int = 1,
        page_size: int = 300,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if client is not None:
            self.refresh(client, max_checks=max_checks)
        source_rows = rows if rows is not None else self._read_rows()
        rows = self._collapse_rows(source_rows)
        model = self._load_model()
        resolved = [row for row in rows if row.get("actual") in (0, 1)]
        pending = [row for row in rows if row.get("actual") not in (0, 1)]
        active_filters = filters or {}
        filtered = self._filter_rows(rows, active_filters)
        filtered_resolved = [row for row in filtered if row.get("actual") in (0, 1)]
        filtered_pending = [row for row in filtered if row.get("actual") not in (0, 1)]
        filtered.sort(key=lambda item: int(item.get("generatedAt") or 0), reverse=True)
        page_size = max(1, min(500, int(page_size or 300)))
        total_filtered = len(filtered)
        total_pages = max(1, math.ceil(total_filtered / page_size))
        page = max(1, min(int(page or 1), total_pages))
        start = (page - 1) * page_size
        end = start + page_size
        return {
            "summary": self._performance_summary(rows, resolved, pending, model),
            "byHorizon": [
                self._performance_group(resolved, 15),
                self._performance_group(resolved, 60),
            ],
            "filteredSummary": self._performance_summary(filtered, filtered_resolved, filtered_pending, model),
            "filteredByHorizon": [
                self._performance_group(filtered_resolved, 15),
                self._performance_group(filtered_resolved, 60),
            ],
            "byVolatility": self._performance_by_volatility(resolved),
            "filteredByVolatility": self._performance_by_volatility(filtered_resolved),
            "paperTrading": self._paper_trade_summary(resolved),
            "filteredPaperTrading": self._paper_trade_summary(filtered_resolved),
            "paperTradingByHorizon": [
                {"horizonMinutes": 15, **self._paper_trade_summary([row for row in resolved if int(row.get("horizonMinutes") or 0) == 15])},
                {"horizonMinutes": 60, **self._paper_trade_summary([row for row in resolved if int(row.get("horizonMinutes") or 0) == 60])},
            ],
            "activeFilters": active_filters,
            "recent": [self._display_row(row) for row in filtered[start:end]],
            "pagination": {
                "page": page,
                "pageSize": page_size,
                "totalRows": total_filtered,
                "totalPages": total_pages,
                "start": start + 1 if total_filtered else 0,
                "end": min(end, total_filtered),
                "sourceRows": len(rows),
            },
            "updatedAt": int(time.time()),
        }

    def _filter_rows(self, rows: list[dict[str, Any]], filters: dict[str, Any]) -> list[dict[str, Any]]:
        horizon = str(filters.get("horizon") or "all")
        volatility = str(filters.get("volatility") or "all").lower()
        status = str(filters.get("status") or "all")
        call = str(filters.get("call") or "all")
        search = str(filters.get("search") or "").strip().lower()
        date_from_ts = self._safe_int(filters.get("dateFromTs"))
        date_to_ts = self._safe_int(filters.get("dateToTs"))
        time_from_minutes = self._safe_int(filters.get("timeFromMinutes"))
        time_to_minutes = self._safe_int(filters.get("timeToMinutes"))
        tz_offset_minutes = self._safe_int(filters.get("tzOffsetMinutes"), 0) or 0
        filtered = []
        for row in rows:
            row_ts = self._row_generated_ts(row)
            if date_from_ts is not None and row_ts < date_from_ts:
                continue
            if date_to_ts is not None and row_ts > date_to_ts:
                continue
            if not self._matches_time_of_day(row_ts, time_from_minutes, time_to_minutes, tz_offset_minutes):
                continue
            if horizon != "all" and str(row.get("horizonMinutes") or "") != horizon:
                continue
            if volatility != "all" and self._volatility_regime(row) != volatility:
                continue
            correct = self._is_correct(row) if row.get("actual") in (0, 1) else None
            if status == "resolved" and correct is None:
                continue
            if status == "pending" and correct is not None:
                continue
            if status == "correct" and correct is not True:
                continue
            if status == "miss" and correct is not False:
                continue
            if call == "BET" and row.get("betAction") != "BET":
                continue
            if call == "PASS" and row.get("betAction") != "PASS":
                continue
            if call == "VALUE" and row.get("betAction") != "VALUE":
                continue
            if call == "YES" and row.get("betSide") != "YES" and row.get("predictedSide") != "YES" and row.get("updatedPredictedSide") != "YES":
                continue
            if call == "NO" and row.get("betSide") != "NO" and row.get("predictedSide") != "NO" and row.get("updatedPredictedSide") != "NO":
                continue
            if search:
                haystack = " ".join(str(row.get(key) or "") for key in (
                    "ticker", "eventTicker", "title", "strikeLabel", "modelMode",
                    "kalshiStatus", "kalshiResult", "updatedPredictedSide", "volatilityRegime",
                )).lower()
                if search not in haystack:
                    continue
            filtered.append(row)
        return filtered

    @staticmethod
    def _safe_int(value: Any, default: int | None = None) -> int | None:
        try:
            if value in (None, ""):
                return default
            return int(float(value))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _row_generated_ts(row: dict[str, Any]) -> int:
        try:
            return int(row.get("generatedAt") or row.get("lastUpdatedAt") or 0)
        except (TypeError, ValueError):
            return 0

    @classmethod
    def _matches_time_of_day(
        cls,
        timestamp: int,
        start_minutes: int | None,
        end_minutes: int | None,
        tz_offset_minutes: int,
    ) -> bool:
        if start_minutes is None and end_minutes is None:
            return True
        local_minutes = ((int(timestamp) - int(tz_offset_minutes) * 60) % 86400) // 60
        start = cls._clamp_day_minutes(start_minutes if start_minutes is not None else 0)
        end = cls._clamp_day_minutes(end_minutes if end_minutes is not None else 1439)
        if start <= end:
            return start <= local_minutes <= end
        return local_minutes >= start or local_minutes <= end

    @staticmethod
    def _clamp_day_minutes(value: int) -> int:
        return max(0, min(1439, int(value)))

    def _collapse_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        latest: dict[tuple[Any, int], dict[str, Any]] = {}
        for row in rows:
            key = self._row_key(row)
            current = latest.get(key)
            row_ts = int(row.get("lastUpdatedAt") or row.get("generatedAt") or 0)
            current_ts = int((current or {}).get("lastUpdatedAt") or (current or {}).get("generatedAt") or 0)
            if current is None or row_ts >= current_ts:
                latest[key] = row
        return list(latest.values())

    def _performance_summary(
        self,
        rows: list[dict[str, Any]],
        resolved: list[dict[str, Any]],
        pending: list[dict[str, Any]],
        model: dict[str, Any],
    ) -> dict[str, Any]:
        correct = sum(1 for row in resolved if self._is_correct(row))
        brier = self._brier(resolved)
        bet_rows = [row for row in resolved if row.get("betAction") == "BET"]
        bet_correct = sum(1 for row in bet_rows if self._bet_correct(row))
        return {
            "total": len(rows),
            "resolved": len(resolved),
            "pending": len(pending),
            "correct": correct,
            "hitRate": (correct / len(resolved)) if resolved else None,
            "brierScore": brier if brier is not None else model.get("brierScore"),
            "betResolved": len(bet_rows),
            "betCorrect": bet_correct,
            "betHitRate": (bet_correct / len(bet_rows)) if bet_rows else None,
            "trainedSamples": model.get("trainedSamples", 0),
            "modelUpdatedAt": model.get("updatedAt"),
        }

    def _performance_group(self, resolved: list[dict[str, Any]], horizon: int) -> dict[str, Any]:
        rows = [row for row in resolved if int(row.get("horizonMinutes") or 0) == horizon]
        correct = sum(1 for row in rows if self._is_correct(row))
        return {
            "horizonMinutes": horizon,
            "resolved": len(rows),
            "correct": correct,
            "hitRate": (correct / len(rows)) if rows else None,
            "brierScore": self._brier(rows),
        }

    def _performance_by_volatility(self, resolved: list[dict[str, Any]]) -> list[dict[str, Any]]:
        groups = []
        for regime in ("quiet", "normal", "high", "unknown"):
            rows = [row for row in resolved if self._volatility_regime(row) == regime]
            correct = sum(1 for row in rows if self._is_correct(row))
            groups.append({
                "regime": regime,
                "resolved": len(rows),
                "correct": correct,
                "hitRate": (correct / len(rows)) if rows else None,
                "brierScore": self._brier(rows),
            })
        return groups

    def _display_row(self, row: dict[str, Any]) -> dict[str, Any]:
        actual = row.get("actual")
        changes = [
            change for change in (row.get("predictionChanges") or [])
            if isinstance(change, dict) and change.get("previousSide") is not None
        ]
        last_change = row.get("lastPredictionChange")
        if not isinstance(last_change, dict) or last_change.get("previousSide") is None:
            last_change = changes[-1] if changes else None
        first_yes = self._safe_float(row.get("yesProbability"), 0.5)
        updated_yes = self._safe_float(row.get("updatedYesProbability"), None)
        updated_side = row.get("updatedPredictedSide")
        if updated_yes is None and isinstance(last_change, dict):
            change_yes = self._safe_float(last_change.get("currentYesProbability"), None)
            updated_yes = change_yes if change_yes is not None else updated_yes
        if updated_yes is None:
            updated_yes = first_yes
        if not updated_side and isinstance(last_change, dict):
            updated_side = last_change.get("currentSide")
        if not updated_side:
            updated_side = row.get("predictedSide") or ("YES" if (first_yes or 0.5) >= 0.5 else "NO")
        updated_no = self._safe_float(row.get("updatedNoProbability"), None)
        if updated_no is None and updated_yes is not None:
            updated_no = 1.0 - updated_yes
        paper_trade = self._paper_trade_for_row(row)
        locked_at = self._safe_int(row.get("lockedAt"))
        horizon = int(row.get("horizonMinutes") or 0)
        official_first_call = horizon > 15 or locked_at is not None
        return {
            "ticker": row.get("ticker", ""),
            "eventTicker": row.get("eventTicker", ""),
            "title": row.get("title", ""),
            "horizonMinutes": horizon or row.get("horizonMinutes"),
            "generatedAt": row.get("generatedAt"),
            "lastUpdatedAt": row.get("lastUpdatedAt"),
            "lockedAt": locked_at,
            "isOfficialFirstCall": official_first_call,
            "firstCallStatus": "locked" if official_first_call else "warmup-unscored",
            "closeTime": row.get("closeTime"),
            "strikeLabel": row.get("strikeLabel", ""),
            "strike": row.get("strike"),
            "btcPrice": row.get("btcPrice"),
            "modelMode": row.get("modelMode", ""),
            "rawYesProbability": row.get("rawYesProbability"),
            "yesProbability": row.get("yesProbability"),
            "noProbability": row.get("noProbability"),
            "predictedSide": row.get("predictedSide") or ("YES" if (first_yes or 0.5) >= 0.5 else "NO"),
            "updatedYesProbability": updated_yes,
            "updatedNoProbability": updated_no,
            "updatedPredictedSide": updated_side,
            "betAction": row.get("betAction", ""),
            "betSide": row.get("betSide", ""),
            "betDecisionLabel": row.get("betDecisionLabel", ""),
            "betEdge": row.get("betEdge"),
            "betAsk": row.get("betAsk"),
            "betFair": row.get("betFair"),
            "tradePolicy": row.get("tradePolicy") if isinstance(row.get("tradePolicy"), dict) else {},
            "volatilityRegime": self._volatility_regime(row),
            "volatilityScore": row.get("volatilityScore"),
            "volatilityReason": row.get("volatilityReason", ""),
            "projectedClosePrice": row.get("projectedClosePrice"),
            "projectedCloseLow": row.get("projectedCloseLow"),
            "projectedCloseHigh": row.get("projectedCloseHigh"),
            "lastPredictionChange": last_change,
            "predictionChangeCount": len(changes),
            "actual": actual,
            "actualLabel": row.get("actualLabel") or ("YES" if actual == 1 else "NO" if actual == 0 else "Pending"),
            "correct": self._is_correct(row) if actual in (0, 1) else None,
            "betCorrect": self._bet_correct(row) if actual in (0, 1) and row.get("betAction") == "BET" else None,
            "paperTrade": paper_trade,
            "paperPnl": paper_trade.get("pnl") if paper_trade else None,
            "paperResultLabel": self._paper_result_label(row, paper_trade),
            "eventResultLabel": self._event_result_label(row),
            "tradeResultLabel": self._trade_result_label(row),
            "resolvedAt": row.get("resolvedAt"),
            "kalshiStatus": row.get("kalshiStatus", ""),
            "kalshiResult": row.get("kalshiResult", ""),
        }

    def _is_correct(self, row: dict[str, Any]) -> bool:
        actual = row.get("actual")
        if actual not in (0, 1):
            return False
        yes = float(row.get("yesProbability") or 0.5)
        return (yes >= 0.5 and actual == 1) or (yes < 0.5 and actual == 0)

    def _paper_trade_summary(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        trades = [self._paper_trade_for_row(row) for row in rows if row.get("actual") in (0, 1)]
        trades = [trade for trade in trades if trade]
        trusted = [trade for trade in trades if trade.get("decision") == "BET"]
        positive_edge = [trade for trade in trades if (trade.get("edge") is not None and float(trade.get("edge") or 0.0) > 0)]
        skipped_positive = [trade for trade in positive_edge if trade.get("decision") != "BET"]
        negative_or_flat = [trade for trade in trades if not (trade.get("edge") is not None and float(trade.get("edge") or 0.0) > 0)]
        return {
            "fee": self.DEFAULT_FEE,
            "allPricedCandidates": self._paper_trade_bucket(trades),
            "trustedBuys": self._paper_trade_bucket(trusted),
            "positiveEdgeCandidates": self._paper_trade_bucket(positive_edge),
            "skippedPositiveEdge": self._paper_trade_bucket(skipped_positive),
            "negativeOrFlatCandidates": self._paper_trade_bucket(negative_or_flat),
        }

    def _paper_trade_bucket(self, trades: list[dict[str, Any]]) -> dict[str, Any]:
        count = len(trades)
        wins = sum(1 for trade in trades if trade.get("won") is True)
        total_pnl = sum(float(trade.get("pnl") or 0.0) for trade in trades)
        total_cost = sum(float(trade.get("cost") or 0.0) for trade in trades)
        return {
            "count": count,
            "wins": wins,
            "losses": count - wins,
            "hitRate": (wins / count) if count else None,
            "totalPnl": round(total_pnl, 4),
            "avgPnl": round(total_pnl / count, 4) if count else None,
            "totalCost": round(total_cost, 4),
            "roiOnCost": round(total_pnl / total_cost, 4) if total_cost > 0 else None,
        }

    def _paper_trade_for_row(self, row: dict[str, Any]) -> dict[str, Any] | None:
        side = str(row.get("betSide") or "").upper()
        actual = row.get("actual")
        ask = self._safe_float(row.get("betAsk"), None)
        if side not in {"YES", "NO"} or actual not in (0, 1) or ask is None or ask <= 0 or ask >= 1:
            return None
        fee = self.DEFAULT_FEE
        won = (side == "YES" and actual == 1) or (side == "NO" and actual == 0)
        cost = ask + fee
        payout = 1.0 if won else 0.0
        pnl = payout - cost
        return {
            "decision": row.get("betAction") or "PASS",
            "side": side,
            "ask": ask,
            "fee": fee,
            "cost": round(cost, 4),
            "edge": self._safe_float(row.get("betEdge"), None),
            "fair": self._safe_float(row.get("betFair"), None),
            "won": won,
            "payout": payout,
            "pnl": round(pnl, 4),
            "roiOnCost": round(pnl / cost, 4) if cost > 0 else None,
        }

    def _paper_result_label(self, row: dict[str, Any], paper_trade: dict[str, Any] | None) -> str:
        if not paper_trade:
            return ""
        prefix = "Actual BUY" if row.get("betAction") == "BET" else "Paper if bought"
        result = "won" if paper_trade.get("won") else "lost"
        pnl = float(paper_trade.get("pnl") or 0.0)
        return f"{prefix} {paper_trade.get('side')} {result}; P&L {pnl:+.2f} per contract after fee"

    def _bet_correct(self, row: dict[str, Any]) -> bool:
        actual = row.get("actual")
        side = row.get("betSide")
        if actual not in (0, 1) or side not in {"YES", "NO"}:
            return False
        return (side == "YES" and actual == 1) or (side == "NO" and actual == 0)

    def _event_result_label(self, row: dict[str, Any]) -> str:
        actual = row.get("actual")
        predicted = row.get("predictedSide") or ("YES" if float(row.get("yesProbability") or 0.5) >= 0.5 else "NO")
        if actual not in (0, 1):
            return f"Pending; model event call is {predicted}"
        actual_label = row.get("actualLabel") or ("YES" if actual == 1 else "NO")
        return f"Event ended {actual_label}; model call {predicted} was {'right' if self._is_correct(row) else 'wrong'}"

    def _trade_result_label(self, row: dict[str, Any]) -> str:
        action = row.get("betAction")
        side = row.get("betSide")
        actual = row.get("actual")
        if action != "BET":
            return "Skipped; model said skip trade"
        if actual not in (0, 1):
            return f"Pending; BUY {side or '--'} was logged"
        return f"BUY {side or '--'} {'won' if self._bet_correct(row) else 'lost'}"

    def _brier(self, rows: list[dict[str, Any]]) -> float | None:
        examples = [row for row in rows if row.get("actual") in (0, 1)]
        if not examples:
            return None
        errors = [(float(row.get("yesProbability") or 0.5) - float(row["actual"])) ** 2 for row in examples]
        return round(sum(errors) / len(errors), 4)

    def _train(self, rows: list[dict[str, Any]]) -> dict[str, Any]:
        examples = [row for row in rows if row.get("actual") in (0, 1)]
        weights = [0.0, 1.0, 0.0, 0.0]
        if len(examples) >= 6:
            weights = [0.0, 0.0, 0.0, 0.0]
            lr = 0.04
            for _ in range(350):
                for row in examples:
                    x = self._features(self._source_yes(row), int(row.get("horizonMinutes") or 0), row)
                    pred = self._sigmoid(sum(w * v for w, v in zip(weights, x)))
                    error = pred - float(row["actual"])
                    for i, value in enumerate(x):
                        weights[i] -= lr * error * value
        brier = None
        if examples:
            errors = []
            for row in examples:
                x = self._features(self._source_yes(row), int(row.get("horizonMinutes") or 0), row)
                pred = self._sigmoid(sum(w * v for w, v in zip(weights, x)))
                errors.append((pred - float(row["actual"])) ** 2)
            brier = round(sum(errors) / len(errors), 4)
        return {
            "weights": weights,
            "trainedSamples": len(examples),
            "brierScore": brier,
            "updatedAt": int(time.time()),
        }

    def _features(self, yes: float, horizon: int, row: dict[str, Any]) -> list[float]:
        market_yes = self._market_yes(row)
        market_yes = yes if market_yes is None else market_yes
        return [
            1.0,
            self._logit(yes),
            (horizon or 15) / 60.0,
            self._logit(self._clamp(market_yes, 0.01, 0.99)),
        ]

    def _event_outcome(self, yes: float, learning_mode: str, model: dict[str, Any]) -> dict[str, Any]:
        side = "YES" if yes >= 0.5 else "NO"
        edge = abs(yes - 0.5)
        confidence = "high" if edge >= 0.18 else "medium" if edge >= 0.08 else "low"
        return {
            "yesProbability": yes,
            "noProbability": 1.0 - yes,
            "predictedSide": side,
            "confidence": confidence,
            "learningMode": learning_mode,
            "trainedSamples": model.get("trainedSamples", 0),
        }

    def _is_unofficial_first_call(self, forecast: dict[str, Any], horizon: int, locked_at: int | None) -> bool:
        if self._is_pending_first_call(forecast):
            return True
        return int(horizon or 0) <= 15 and locked_at is None

    def _locked_at(self, forecast: dict[str, Any]) -> int | None:
        lock = forecast.get("predictionLock") if isinstance(forecast.get("predictionLock"), dict) else {}
        return self._safe_int(lock.get("lockedAt"))

    @staticmethod
    def _is_pending_first_call(forecast: dict[str, Any]) -> bool:
        lock = forecast.get("predictionLock") if isinstance(forecast.get("predictionLock"), dict) else {}
        pending = forecast.get("firstPredictionLock") if isinstance(forecast.get("firstPredictionLock"), dict) else {}
        return bool(pending) and pending.get("locked") is False and not lock.get("lockedAt")

    @staticmethod
    def _safe_float(value: Any, default: float | None = None) -> float | None:
        try:
            if value in (None, ""):
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _safe_int(value: Any, default: int | None = None) -> int | None:
        try:
            if value in (None, ""):
                return default
            return int(float(value))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _row_key(row: dict[str, Any]) -> tuple[Any, int]:
        return (row.get("eventTicker") or row.get("ticker"), int(row.get("horizonMinutes") or 0))

    @staticmethod
    def _volatility_regime(row: dict[str, Any]) -> str:
        regime = str(row.get("volatilityRegime") or "").strip().lower()
        return regime if regime in {"quiet", "normal", "high", "unknown"} else "unknown"

    @staticmethod
    def _source_yes(row: dict[str, Any]) -> float:
        try:
            return float(row.get("rawYesProbability", row.get("yesProbability", 0.5)) or 0.5)
        except (TypeError, ValueError):
            return 0.5

    def _forecast_market_yes(self, forecast: dict[str, Any], market: dict[str, Any]) -> float | None:
        pricing = forecast.get("contractPricing") or {}
        if pricing.get("marketMidProbability") is not None:
            try:
                return float(pricing["marketMidProbability"])
            except (TypeError, ValueError):
                pass
        contract = forecast.get("selectedContract") or forecast.get("contract") or {}
        values = []
        for key in ("yesBid", "yesAsk", "lastPrice"):
            try:
                value = contract.get(key)
                if value not in (None, ""):
                    values.append(float(value))
            except (TypeError, ValueError):
                pass
        if values:
            return sum(values) / len(values)
        return self._market_yes(market)

    def _is_due_for_result(self, row: dict[str, Any]) -> bool:
        now = time.time()
        close_ts = self._parse_ts(row.get("closeTime"))
        if close_ts:
            return close_ts <= now - 20
        try:
            return int(row.get("generatedAt") or 0) <= now - 20 * 60
        except (TypeError, ValueError):
            return False

    def _sort_ts(self, row: dict[str, Any]) -> int:
        close_ts = self._parse_ts(row.get("closeTime"))
        if close_ts:
            return int(close_ts)
        try:
            return int(row.get("generatedAt") or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _same_change(previous: dict[str, Any], current: dict[str, Any]) -> bool:
        try:
            previous_yes = float(previous.get("currentYesProbability") or 0.5)
            current_yes = float(current.get("currentYesProbability") or 0.5)
        except (TypeError, ValueError):
            previous_yes = current_yes = 0.5
        return (
            abs(previous_yes - current_yes) < 0.003
            and previous.get("currentSide") == current.get("currentSide")
            and previous.get("currentTradeDecision") == current.get("currentTradeDecision")
            and previous.get("currentStrikeLabel") == current.get("currentStrikeLabel")
        )

    def _read_rows(self) -> list[dict[str, Any]]:
        if not self.log_file.exists():
            return []
        rows = []
        try:
            for line in self.log_file.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        except (OSError, json.JSONDecodeError):
            return []
        return rows

    def _write_rows(self, rows: list[dict[str, Any]]) -> None:
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        self.log_file.write_text("\n".join(json.dumps(row, separators=(",", ":")) for row in rows) + ("\n" if rows else ""), encoding="utf-8")

    def _load_model(self) -> dict[str, Any]:
        try:
            if self.model_file.exists():
                model = json.loads(self.model_file.read_text(encoding="utf-8"))
                if "weights" in model:
                    return model
        except (OSError, json.JSONDecodeError):
            pass
        return {"weights": [0.0, 1.0, 0.0, 0.0], "trainedSamples": 0, "brierScore": None, "updatedAt": None}

    def _write_model(self, model: dict[str, Any]) -> None:
        self.model_file.parent.mkdir(parents=True, exist_ok=True)
        self.model_file.write_text(json.dumps(model, separators=(",", ":")), encoding="utf-8")

    @staticmethod
    def _actual_from_market(market: dict[str, Any]) -> int | None:
        result = str(market.get("result") or "").lower()
        if result == "yes":
            return 1
        if result == "no":
            return 0
        settlement = market.get("settlement_value_dollars")
        try:
            if settlement not in (None, ""):
                return 1 if float(settlement) >= 0.5 else 0
        except (TypeError, ValueError):
            return None
        return None

    @staticmethod
    def _market_yes(row: dict[str, Any]) -> float | None:
        if row.get("marketYes") is not None:
            try:
                return float(row["marketYes"])
            except (TypeError, ValueError):
                return None
        values = []
        for key in ("yes_bid", "yes_ask", "last_price"):
            try:
                value = row.get(key)
                if value not in (None, ""):
                    values.append(float(value))
            except (TypeError, ValueError):
                pass
        return sum(values) / len(values) if values else None

    @staticmethod
    def _parse_ts(value: Any) -> float | None:
        if not value:
            return None
        try:
            from datetime import datetime

            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _sigmoid(value: float) -> float:
        return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, value))))

    @staticmethod
    def _logit(value: float) -> float:
        value = max(0.01, min(0.99, value))
        return math.log(value / (1.0 - value))

    @staticmethod
    def _clamp(value: float, low: float, high: float) -> float:
        return max(low, min(high, value))
