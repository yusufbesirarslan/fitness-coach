# Today retention: dated scheduled-day states (#547 F2)

Founder disposition #547 c7251901643 F2. Source only: no migration, no flag, no second writer, no new rule.

## Wire

`GET /api/v1/today` with `X-AxisAI-Today-Retention: 1` returns the existing `today.retention` object. It gains ONE additive key:

```json
"day_states": [{"date": "2026-11-23", "state": "completed"}, ...]
```

- There are always exactly 7 items: the Monday-to-Sunday Istanbul week starting at `week_start`, in order.
- `state` is one of `completed | rest | missed | open | upcoming | unknown`.
- `streak_status`, `streak_days`, `week_start`, `completed_days` and `week_days` are byte-for-byte unchanged, and so is the streak calculation.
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

## Mobile fallback

- `day_states` absent (older backend): render activity markers from `week_days` only. Never infer a schedule, rest, missed or open state on the client.
- An unknown `state` value: render it as `unknown`.
- `day_states` malformed (not 7 items, or dates that are not `week_start + i`): ignore `day_states` only and keep the legacy fields.
- Never combine `week_days` and `day_states` into one "done" marker.

Fixtures: `tests/fixtures/post_cqa_today_retention_day_states.json` (8 scenarios, exact bodies). Tests: `tests/test_post_cqa_today_day_states.py`.
