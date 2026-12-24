# Today retention: dated scheduled-day states (#547 F2)

Founder disposition #547 c7251901643 F2. Source only: no migration, no flag, no second writer, no new rule.

## Wire

`GET /api/v1/today` with `X-AxisAI-Today-Retention: 1` returns the existing `today.retention` object. It gains ONE additive key:

```json
"day_states": [{"date": "2026-11-23", "state": "completed"}, ...]
```

- There are always exactly 7 items: the Monday-to-Sunday Istanbul week starting at `week_start`, in order.
- `state` is one of `completed | rest | missed | open | upcoming | unknown`.
- `streak_status`, `streak_days`, `week_start`, `completed_days` and `week_days` are byte-for-byte unchanged, and so is the streak calculation (one later exception: "First plan day" below).
- Without the header, `retention` is still absent.

## Derivation

`workout_retention.project` makes one coverage read through the end of the week. The streak still sees only rows effective on or before today. Each date takes the coverage row in force: the latest row with `effective_date <= date`. For a future date that is at most the row staged for tomorrow; without one, today's or an earlier row stays in force.

| State | Rule |
|---|---|
| `unknown` | No row in force; an unreadable row; the plan-start day (`schedule` null); a weekday token outside `dinlenme/antrenman/kardiyo`; or today/future while there is no plan |
| `rest` | `dinlenme` |
| `completed` | `antrenman`/`kardiyo` with the canonical claim (`completed_days`: `WorkoutCompletionDay` ∪ historical Pump Check) |
| `open` | Today's scheduled day without the claim, until the next Istanbul midnight |
| `missed` | A past scheduled day without the claim |
| `upcoming` | A future scheduled day |

**Activity is not fulfilment.** A G4 add-on outcome, a completion on a rest day or a completion on an unknown day shows only in `week_days`. Schedule edits are prospective because coverage rows are never rewritten. Nothing is fabricated for dates before the first coverage row.

## First plan day

On the Istanbul day an owner's first plan is stored, the only coverage row up to today is the start row (no schedule, no lineage). No scheduled day has existed yet, so with header `1` the streak is `verified` with `streak_days: 0`, not `unavailable`. The day's own state stays `unknown`, because its schedule was never recorded. A workout finished that day shows in `week_days` and does not count towards the streak, today or later.

`unavailable` still means the streak cannot be known: no coverage row, an unreadable row, or a start row with earlier coverage. A failed read is a 503, never a zero.

## Mobile fallback

- `day_states` absent (older backend): render activity markers from `week_days` only. Never infer a schedule, rest, missed or open state on the client.
- An unknown `state` value: render it as `unknown`.
- `day_states` malformed (not 7 items, or dates that are not `week_start + i`): ignore `day_states` only and keep the legacy fields.
- Never combine `week_days` and `day_states` into one "done" marker.

Fixtures: `tests/fixtures/post_cqa_today_retention_day_states.json` (8 scenarios, exact bodies). Tests: `tests/test_post_cqa_today_day_states.py`.

## V1.2 activity streak (#629, founder decision 19 Dec)

Send `X-AxisAI-Today-Retention: 2` instead of `1`. The same `today.retention`
object comes back. `week_start`, `completed_days`, `week_days` and `day_states`
are the same values as with `1`. Three things change:

- `streak_status` / `streak_days` use the **activity rule**. A day counts if the
  user did at least one of these on that Istanbul day:
  - logged a workout (the canonical completion claim: `WorkoutCompletionDay`
    or a historical Pump Check, which also covers dedicated cardio days);
  - completed a cardio session (`TrainingSessionOutcome` `completed`; a skipped
    session does not count);
  - logged food (any `MealLog` row dated that day, with or without a meal slot,
    any source).

  Weight logs and weekly check-ins never count, and no plan or schedule is
  read: a rest day with a food log counts, and an account without a plan has a
  streak too. A past day with none of these ends the streak.
  **Today does not reset it while today is still open**: an uncounted today
  shows the streak through yesterday, and the count goes to 0 only once a day
  has ended empty. Example: Mon–Wed counted, Thursday noon nothing yet →
  `streak_days: 3`; Friday 00:00 → `0`.
- `streak_status` is `verified` (it ended on an empty day, or 0), or `bounded`
  (it reached the 366-day lookback, so it is a lower bound). `no_plan` and
  `unavailable` are never returned with `2`.
- Two keys are added: `streak_rule: "workout_cardio_food"`, and
  `counted_days`, 7 booleans for the `week_start` week (Monday to Sunday,
  same dates as `day_states`). Each one is true when that day counted under
  the rule above; today and future days are false until they count. Use it for
  the flame per day on the Today header. Do not derive it from `week_days`:
  that one is workout activity only and ignores food.

```http
GET /api/v1/today
Authorization: Bearer <access token>
X-AxisAI-Today-Retention: 2
```

```json
"retention": {
  "streak_status": "verified", "streak_days": 4,
  "week_start": "2026-12-14", "completed_days": 2,
  "week_days": [true, true, false, false, false, false, false],
  "day_states": [{"date": "2026-12-14", "state": "completed"}, "..."],
  "streak_rule": "workout_cardio_food",
  "counted_days": [true, true, true, true, false, false, false]
}
```

The streak is computed on every read; nothing is stored, so a food log
committed by another request counts on the next read. `1` (shipped builds) is
unchanged byte for byte and does not read meal logs. Any value other than
nothing, `1` or `2` is still `400 TODAY_INVALID_REQUEST`. A client must check
`streak_rule` before showing flames; if it is absent (older backend), it falls
back to the `1` behaviour.

Tests: `tests/test_today_activity_streak.py`, `tests/test_today_activity_streak_pg.py` (both CI PG lists).
