# Prioritized ML Improvement Implementation Report

Generated: 2026-08-07, America/Los_Angeles

This report documents the implemented items from the attached prioritized ML plan.

## Implemented Now

### P0: Revert 60m Blend Weights

Changed `PredictorService.get_blend_weights()` so all 60m predictions use the original blend baseline:

| Component | Weight |
| --- | ---: |
| Strike distance | 30% |
| Kalshi mid | 20% |
| Rule baseline | 14% |
| Local price action | 22% |
| History ML | 14% |

Removed the special 60m branches that overweighted Kalshi mid for expensive contracts. This should reduce overreaction to current market pricing in 60m ladder calls.

### P0: Filter 60m Historical Feature Training To Contested Events

Changed historical feature training so 60m rows only train on contested strikes:

```sql
ABS(price_distance_pct) < 0.5
```

This was also applied to the 60m historical backfill-prior lookup so easy far-away ladder contracts do not dominate live priors.

Current local backfill row count:

| Metric | Value |
| --- | ---: |
| All 60m historical feature rows | 204,988 |
| Contested 60m rows | 6,853 |
| Contested share | 3.34% |

This confirms the problem described in the plan: most 60m historical rows were easy outcomes.

### P1: Replace Fixed 58% Trade Threshold With Ask-Adjusted Break-Even

Changed trade gate logic from a fixed `58%` BUY hit-rate requirement to:

```text
required_trade_hit_rate = ask + fee + 8 percentage points
```

Examples:

| Ask | Fee | Break-even | Required with 8pp margin |
| ---: | ---: | ---: | ---: |
| 12c | 2c | 14% | 22% |
| 50c | 2c | 52% | 60% |
| 80c | 2c | 82% | 90% |

Also replaced the old fixed 50% "recent buys losing" rule with true ask-specific break-even math.

## Weekly 60m Brier Diagnosis

Query used actual schema:

```sql
SELECT
  strftime('%Y-W%W', datetime(first_generated_at, 'unixepoch')) AS week,
  COUNT(*) AS resolved,
  ROUND(AVG((yes_probability - actual) * (yes_probability - actual)), 4) AS brier
FROM forecast_predictions
WHERE horizon_minutes = 60
  AND actual IN (0, 1)
  AND yes_probability IS NOT NULL
GROUP BY week
ORDER BY week;
```

All 60m first-call rows:

| Week | Resolved | Brier |
| --- | ---: | ---: |
| 2026-W27 | 87 | 0.1261 |
| 2026-W28 | 161 | 0.1497 |
| 2026-W29 | 157 | 0.2021 |
| 2026-W30 | 162 | 0.2065 |
| 2026-W31 | 113 | 0.2018 |

Contested 60m rows only, using first-call BTC/strike distance:

| Week | Resolved | Brier |
| --- | ---: | ---: |
| 2026-W27 | 48 | 0.1682 |
| 2026-W28 | 124 | 0.1668 |
| 2026-W29 | 148 | 0.2032 |
| 2026-W30 | 141 | 0.2117 |
| 2026-W31 | 104 | 0.2080 |

Interpretation:

- 60m Brier started materially worsening around `2026-W29`.
- Contested-only 60m Brier is higher than all-row Brier in early weeks, proving easy ladder rows were making performance look better than the actual hard-decision set.
- The new contested-only historical feature training should make the 60m model less overconfident.

## Tests Added Or Updated

Added/updated tests for:

- 60m blend weights reverting to strike `30%`, Kalshi mid `20%`, price action `22%`.
- 60m historical feature model using only contested rows.
- Trade gate using ask-adjusted break-even instead of fixed `58%`.

Verification:

```text
47 backend tests passed
Python compile passed
```

## Not Implemented In This Pass

These remain recommended but are larger model work:

- Separate logistic trade-selection model from `paper_trades`.
- Walk-forward temporal validation script for historical feature evaluation.
- Side-specific YES/NO calibration curves.
- Learned ensemble weights from historical component probabilities.
- XGBoost or tree-based trade selection after enough resolved paper trades.
- Per-bucket Kelly sizing.

The next best step is the separate trade-selection model because current event-call accuracy is not converting into positive fee-adjusted P&L.
