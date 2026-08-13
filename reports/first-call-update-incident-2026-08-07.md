# 15m First-Call Update Incident Report

Date: 2026-08-07  
Scope: Dashboard 15 minute prediction rows, especially `Time`, `Horizon`, `Event / strike`, and `First event call`.

## Executive Summary

The 15m dashboard can still make it look like the same event call is changing during the event. For locked events, SQLite currently preserves the first call and stores live movement separately as `updated*` fields. However, there is still a real data-quality problem: the legacy `prediction_log.jsonl` path can store and sync unlocked warmup predictions into `forecast_predictions`. Those rows can appear in the dashboard and hit-rate stats as if they were official first calls.

This is high risk for real-money use. Do not rely on 15m dashboard calls for live trades until the fixes below are deployed and verified.

## Evidence From Current Data

Live API checked:

- `/api/performance?page=1&pageSize=25&horizon=15`
- `/api/predict?force=0`
- Local SQLite database: `data/cache/kalshi_btc_10d.sqlite3`
- Local lock file: `data/cache/event_predictions.json`

Key findings:

- Active/recent 15m lock mismatches between `event_predictions.json` and SQLite: `0`.
- Latest 25 15m dashboard rows:
  - `4` rows had first-call side different from updated-call side.
  - `8` rows moved by at least 5 percentage points between first and updated probability.
- Last 24h 15m SQLite rows:
  - `62` rows total.
  - `7` rows had `locked_at IS NULL`.
  - `62` were already resolved, so unlocked rows are in scored history.
- Recent 200 15m rows:
  - `3` stored rows had payload history indicating `firstPredictionLock.locked = false`.

Example locked row that is working as designed:

- Event: `KXBTC15M-26AUG071900`
- First call in SQLite: `YES 68.9%`
- Updated call: `NO 43.6%`
- Actual: `YES`
- `locked_at`: `1786143132`

This row did not overwrite the first call. It shows a large live update separately. The dashboard can still be confusing because the row refreshes mid-event and displays both first and updated call.

Example unlocked row that should not have been scored:

- Event: `KXBTC15M-26AUG071615`
- SQLite first call: `NO 49.1%`
- `locked_at`: `NULL`
- Actual: `YES`
- Legacy log change summary: `First official prediction not locked yet: low_confidence_near_strike.`

This row was not an official locked first call but still appears in scored storage/history.

## Root Cause

There are two different write paths for predictions.

1. Primary SQLite write path:
   - `backend/kalshi_predictor/database.py`
   - `record_prediction_payload()` skips pending first calls.
   - `_insert_log_row()` now freezes first-call fields when `locked_at` exists.

2. Legacy JSON learning-log path:
   - `backend/kalshi_predictor/learning.py`
   - `OnlineCalibrator.record_prediction()` updates existing event rows in `prediction_log.jsonl`.
   - It mutates `yesProbability`, `noProbability`, `predictedSide`, `betAction`, `betSide`, strike, and ticker for the same event.

The service currently calls the mutable path first:

- `backend/kalshi_predictor/service.py`
- `predict()` calls:
  - `self.learning.record_prediction(payload)`
  - `self._record_prediction(payload)`
  - `self._sync_database_from_log()`

Then `_sync_database_from_log()` imports `prediction_log.jsonl` back into SQLite. This can reintroduce unlocked or mutable rows after the primary SQLite path tried to skip them.

## Why The Dashboard Looks Like Same Call Changes

The dashboard row renders:

- `First event call` from `row.predictedSide`, `row.yesProbability`, `row.noProbability`.
- `Updated call` from `row.updatedPredictedSide`, `row.updatedYesProbability`, `row.updatedNoProbability`.
- `Changed since first call` from `row.lastPredictionChange`.
- `Time` also shows a small `updated HH:MM:SS` line.

For locked rows, first call can be stable while updated call moves sharply. For unlocked rows, the first-call field itself can be polluted because the legacy log path stored warmup predictions.

## Impact

This can directly affect trading decisions:

- Hit-rate stats can include rows that were never official first calls.
- A user can see an event row refresh mid-event and interpret the updated call as the first call changing.
- Trade review becomes unreliable because some historical rows mix first-call and updated-call behavior.
- Any strategy based on "first call hit rate" is overstated or understated if unlocked rows remain in the sample.

## Recommended Fixes

Priority 0: Stop using 15m calls for real trades until this is fixed and verified.

Priority 1 fixes:

1. Update `OnlineCalibrator.record_prediction()` to skip forecasts where `firstPredictionLock.locked == false`.
2. Update `OnlineCalibrator.record_prediction()` so existing rows never overwrite first-call fields. Only update `updated*`, `lastPredictionChange`, `predictionChanges`, and resolution fields.
3. Update `TenDayStore.sync_prediction_log()` to ignore pending/unlocked log rows.
4. Add `isOfficialFirstCall` or `lockedAt` to dashboard API rows.
5. Exclude `locked_at IS NULL` rows from first-call hit-rate stats by default.
6. Add a dashboard badge:
   - `LOCKED FIRST CALL`
   - `LIVE UPDATED CALL`
   - `NOT SCORED / WARMUP`

Priority 2 cleanup:

1. Backfill/repair old unlocked rows:
   - If matching lock exists, restore first call from `event_predictions.json`.
   - If no lock exists, mark as `not scored` or remove from hit-rate calculations.
2. Add a dashboard filter for official locked rows only.
3. Add Prometheus metrics:
   - `btc_first_call_unlocked_rows_total`
   - `btc_first_call_lock_mismatch_total`
   - `btc_first_call_side_flip_total`

## Acceptance Criteria

The issue should be considered fixed only when all of these are true:

1. No new 15m row appears in `forecast_predictions` with `locked_at IS NULL` unless it is explicitly marked `not scored`.
2. Repeated refreshes of the same locked event never change:
   - `yes_probability`
   - `no_probability`
   - `predicted_side`
   - first `bet_side`
3. Repeated refreshes may only change:
   - `updated_yes_probability`
   - `updated_no_probability`
   - `updated_predicted_side`
   - `lastPredictionChange`
4. Dashboard hit-rate calculations exclude unlocked/warmup rows.
5. Dashboard visually separates first locked call from live updated call.

## Fix Deployed 2026-08-07

Implemented fixes:

1. `OnlineCalibrator.record_prediction()` now skips unofficial 15m warmup rows and preserves first-call fields after a lock exists.
2. `TenDayStore.record_prediction_payload()` now ignores unofficial 15m forecasts before writing scored rows or paper trades.
3. `TenDayStore.sync_prediction_log()` now ignores legacy unlocked 15m rows instead of importing them into SQLite.
4. SQLite upsert logic now freezes first-call ticker, strike, close time, BTC-at-call, probabilities, predicted side, and first bet fields once `locked_at` exists.
5. `learning_rows()` and recent probability helpers exclude `15m locked_at IS NULL` rows from hit-rate/model views.
6. Dashboard rows now expose and display `lockedAt`, `isOfficialFirstCall`, and `firstCallStatus`.

Verification after Docker restart:

- Backend tests: `45` passed.
- Frontend syntax check: passed.
- `/api/health`: healthy.
- `/api/performance?page=1&pageSize=5&horizon=15`: recent 15m rows show `isOfficialFirstCall: true` with `lockedAt` set.
- Current official 15m first-call hit rate from SQLite: `1273 / 1274` resolved/pending rows, `900` correct, `70.7%` event-call hit rate.
- Current 15m trusted buy paper-trade performance is still weak: `10` resolved, `3` correct, `30.0%` hit rate, `-$2.25` total P&L after fees. This model should not be trusted for real-money BUY calls yet.

## Current Status

As of this report:

- Active lock file and SQLite locked rows match for active/recent 15m locks.
- The legacy JSON learning-log bypass has been patched.
- Historical unlocked 15m rows may still exist in raw storage, but they are excluded from model/hit-rate views unless repaired into locked rows.
- The app now separates frozen first calls from updated live calls. Updated calls can still swing during an event; first-call hit rate is calculated from the frozen first call.
