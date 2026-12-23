# 1.2.0 workout lifecycle retirement (C4 Option B)

Founder decision, 2026-12-23. Source only: no migration, no flag, no data change.

## What 1.2.0 records

A workout is recorded in exactly one way: **Complete Workout**,
`POST /api/v1/training/workout-sessions/finish`. Logged sets are optional.
The app also reads:
- `GET /api/v1/training/workout-execution-capabilities`
- `GET /api/v1/training/workout-sessions/<ref>/training-insight`
- the Exercise History routes
- `GET /api/v1/today`

## What is retired

| Route | Endpoint |
|---|---|
| `POST /training/workout-sessions` (start) | `mobile_api.start_workout_session` |
| `GET /training/workout-sessions/current` | `mobile_api.current_workout_session` |
| `GET /training/workout-sessions/<ref>` | `mobile_api.read_workout_session` |
| `POST /training/workout-sessions/<ref>/resume` | `mobile_api.resume_workout_session` |
| `PUT /training/workout-sessions/<ref>/checkpoint` | `mobile_api.checkpoint_workout_session` |
| `POST /training/workout-sessions/<ref>/abandon` | `mobile_api.abandon_workout_session` |
| `POST /training/workout-sessions/<ref>/complete` (incl. photo) | `mobile_api.complete_workout_session` |

`workout_lifecycle_retirement.LIFECYCLE_ROUTES_AVAILABLE` is a code constant
(False). While it is False, each route answers the same 404 as a switched-off
session surface (`TRAINING_SESSION_NOT_FOUND`, `no-store`). That answer comes
before the authentication gate, health consent, eligibility, route throttles,
header or body parsing, and before any product read or write. The app-wide
default limiter may still resolve the Bearer principal for its key, as on
every flag-off route.

## What is unchanged

- The shared `FITX_WORKOUT_SESSIONS_ENABLED` switch.
- `/finish` and its sets, the canonical completion transaction, and Pump Check (`/finish`, then `POST /pump-checks`).
- Training Insight and Exercise History. They read `/finish` sessions and every stored historical session, including v2 execution context recorded earlier.
- Coach, and account deletion (`_purge_user` removes every session).
- Legacy-session reconciliation. A legacy ACTIVE session never blocks Today or Complete Workout. Complete Workout completes it in place, or keeps it as abandoned/`retired_lifecycle` with its sets intact.

## Capabilities

The answer keeps the four keys and `contract_version: 1`. It advertises only
what a live route accepts:

```json
{"contract_version": 1, "checkpoint_versions": [1],
 "execution_context_enabled": false, "insights_enabled": true}
```

- `checkpoint_versions` is `[1]` because `/finish` stores v1 set logs.
- `execution_context_enabled` is `false` because no route records execution context.
- `insights_enabled` is P1 readiness. Server-side it still requires both rollout flags.
- Contract 2 (`AxisAI-Workout-Contract: 2`) is no longer negotiated.

## Coach photo tool (deleted)

The Coach photo tool (`analyze_gym_photo`) took an object key from the model,
read the owner's stored photo, sent it to a vision model under the Coach
permission and recorded today's workout. The 1.2.0 Coach shares no image, and
the Coach permission text does not cover Pump Check photos. Founder decision
2026-12-23: the tool is deleted, not switched off.

- Gone: its definition, executor, privacy projection and system-prompt line.
- `ai_coach.RETIRED_COACH_TOOLS` refuses a stale or forged call before any consent, storage, provider or database work.
- Unchanged: standalone Pump Check analysis and comparison, other Coach tools, and the consent registry. The launched Coach policy still lists `vision` as a nested helper, so re-adding any Coach image tool needs a consent review.
- Tests: `tests/test_coach_photo_tool_retirement.py`.

## Coach rewards

Rewards are retired (`gamification.REWARDS_AVAILABLE = False`). A Coach tool
result therefore names no reward: the meal and workout commit results carry
`xp_awarded` only while rewards exist.

Logging and completion are unchanged.

## Tests

- Shipped default: `tests/test_c4_workout_lifecycle_retirement.py`. It covers:
  - retired routes absent before auth with nothing written;
  - no old-session creation;
  - capabilities;
  - Complete Workout without sets, with sets, with Pump Check, and under retry and failure;
  - legacy reconciliation;
  - `/finish` → Training Insight and Exercise History;
  - account deletion;
  - Coach rewards;
  - an AST guard that no `/api/v1` route calls a mobile lifecycle command outside a retired view (web lifecycle routes are closed by B4).
- Suites that characterize the dormant routes opt in with the test-only `workout_lifecycle_reopened` marker.
