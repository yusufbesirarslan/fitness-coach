# Progress weight history ranges (#642)

`GET /api/v1/progress/weight-history?range=1m|3m|6m|1y|all`

This is the server-owned series for the Progress weight chart's range picker. It is read-only, makes one SELECT, and calls no provider. It adds no migration, flag or new data.

## Owner and boundary

- `app/services/progress_weight_history.py` decides the window, the per-day deduplication and the thinning.
- `app/blueprints/mobile_weight_history.py` is transport only. It sits on `mobile_api`, so it gets the same `/api/v1` gate, `no-store`, error envelope and approved-route inventories.
- The owner is the Bearer principal and nothing else. Query keys other than `range` are ignored.
- Weight is health data. The route is not in `SAFE_ENDPOINTS`, so it sits behind the health-consent boundary. After a withdrawal and its erasure there is nothing left to draw.
- The module is not named `mobile_progress_*`. The LP-04 gate keeps that name for the summary transport (the same reason LP16-B's check-in module is `mobile_weekly_checkin`).

## Ranges

The caller picks a token, never a date. This is the "caller must not re-window history" rule in docs/PROGRESS_HISTORY.md.

| token | window (Istanbul days, inclusive, ending today) |
|---|---|
| `1m` | 30 |
| `3m` | 91 |
| `6m` | 182 |
| `1y` | 365 |
| `all` | no start |

Two cases get a 400 `WEIGHT_HISTORY_INVALID_REQUEST` (not retryable):

- `range` is missing or empty;
- `range` is repeated, unknown, or not the exact lowercase token.

## Points: real weigh-ins only

The rule is the Progress summary's `body.weight_series` rule (`progress_summary.queries._canonical_daily_weights`):

- full weekly check-ins only (`yogunluk IS NOT NULL`);
- positive, finite weight;
- the latest row per Istanbul day, ranked by `_analysis_day_expression()` (the same SQL day expression, PG and SQLite).

Nothing is interpolated, averaged or carried forward. A range with two weigh-ins has two points; the client draws the gaps. An empty range returns `points: []`, never a zero.

## Bounded response

- At most `MAX_POINTS` (366) points. A year of daily weigh-ins fits at `resolution: "day"`.
- Above that, the series is thinned to the newest real weigh-in of each ISO week (`"week"`). If it is still too long, the newest real weigh-in of each calendar month (`"month"`) is used.
- A thinned series is a subset of real points, oldest first, and the newest point is always kept.
- The read is capped at `ROW_CEILING` (3660) newest weigh-in days. `has_older: true` says older weigh-ins exist past that cap.

## Body

```json
{
  "contract_version": 1,
  "range": "3m",
  "window": {"start": "2026-04-24", "end": "2026-07-23", "timezone": "Europe/Istanbul"},
  "resolution": "day",
  "points": [{"day": "2026-07-17", "weight_kg": 79.75}],
  "has_older": false
}
```

`window.start` is `null` for `all`.

## Failure

Any read fault gives 503 `WEIGHT_HISTORY_UNAVAILABLE` (retryable). It is never an empty series and never auth-shaped.

## Logs

Logs carry the range, point count and resolution only: `[PROGRESS][WEIGHT_HISTORY] request_id=… range=… points=… resolution=…`. A weight is never logged.

## Tests

`tests/test_progress_weight_history.py` covers:

- the contract;
- inclusive window bounds per token and the Istanbul (not UTC) day bound;
- same-day dedup and filters;
- gaps;
- thinning to week and month;
- the read ceiling and the one-SELECT budget;
- invalid ranges;
- owner isolation with real Bearers;
- the typed 503 and weight-free logs;
- the health-consent gate and erasure.

The route is admitted by exact path in `tests/test_mobile_auth_feature_gate.py`, `tests/test_sprint12_daily_coach_discovery.py` and `tests/test_mobile_progress_summary_architecture.py`.

The PG day expression is the one the summary's PG suite already covers. This change adds no PG module.
