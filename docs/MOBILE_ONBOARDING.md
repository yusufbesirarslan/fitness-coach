# Native onboarding profile (LP-03)

Status: implemented behind the existing `MOBILE_AUTH_ENABLED` gate (default
off). No flag, default, rollout state, model, column or migration changed
(Alembic head unchanged).

Companion documents: [adr/0001-native-mobile-authentication.md](adr/0001-native-mobile-authentication.md)
(envelope, `account/me`), [MOBILE_REGISTRATION.md](MOBILE_REGISTRATION.md)
(LP-01: the account this flow starts from),
[mobile/training-plan-generation-command.md](mobile/training-plan-generation-command.md)
(the first-plan command whose prerequisite this clears).

Executable form: `tests/test_mobile_account_profile_api.py`,
`tests/test_mobile_account_profile_read_api.py`,
`tests/test_account_profile_service.py`,
`tests/test_account_profile_architecture.py`,
`tests/test_mobile_onboarding_first_plan.py`,
`tests/test_web_setup_characterization.py`.

Target flow:

```
verified account → POST /api/v1/auth/login → GET /api/v1/account/me (profile_complete=false)
  → PUT /api/v1/account/profile → profile_complete=true → POST /api/v1/training/plans accepted
```

---

## 1. One authority, two transports

```
Web     POST /setup ─────────────────┐
                                     ├→ app/services/account_profile.py → User + canonical UserSession (one transaction)
Mobile  PUT /api/v1/account/profile ─┘
```

`account_profile` owns the token vocabulary, validation (`OnboardingProfile`
— construction is validation), the BMR/TDEE/target/plan-text calculation
calls, the atomic write and the readiness rule. It imports no Flask, i18n or
logging and returns no HTTP. The adapters parse their own wire format, build
an `OnboardingProfile` and render the typed failures (`ProfileRejected`,
`ProfilePersistenceFailed`). `tests/test_account_profile_architecture.py`
fails if a transport regains domain logic or a second module touches
`profile_complete`.

## 2. The ONE readiness rule

```
onboarding_state(user).complete  ⇔  user.profile_complete  AND  canonical UserSession exists
```

The canonical session is the owner's newest `UserSession` (`created_at` desc,
then `id` desc) — the row every consumer already reads.

Before LP-03 two rules answered one question: `account/me`, the `/` gate and
`GET /setup` read the flag; both first-plan generators (native
`generate_and_persist`, browser `POST /training-plan`) only checked that a
session existed. Each could say yes while the other said no:

| Persisted state | Source | Before | After |
|---|---|---|---|
| flag, no session | old `/setup` failed between its two commits | `me`=complete, first plan refused | incomplete everywhere → `/` sends the user to `/setup` to repair |
| session, no flag | legacy `/chat` form (no UI caller left) | `me`=incomplete, first plan allowed | incomplete everywhere (the `/` gate already sent them to `/setup`) |
| both | normal onboarding | complete | complete |

Consumers, all through `onboarding_state`: `GET /api/v1/account/me` and the
`PUT` response (`account_projection`), `GET /setup` redirect, the `/` gate,
`mobile_training_generation.service._required_session`, and the browser
`POST /training-plan` prerequisite. The service still writes the flag, in the
same transaction as the session, so a code rollback to pre-LP-03 readers sees
consistent data.

## 3. `PUT /api/v1/account/profile`

Bearer-only (`require_mobile_auth`) on the `mobile_api` blueprint: `no-store`,
CSRF-exempt bearer surface, shared 413/429 handlers, approved-route
allow-list. The owner is `g.mobile_user` and nothing else.

Request — a JSON object with exactly these keys:

| Key | Type | Rule |
|---|---|---|
| `weight_kg` | number | finite, 20–500 (canonical body-weight range, shared with the weight log) |
| `height_cm` | number | finite, > 0 |
| `age` | integer | > 0 (JSON integer; `30.0` is refused) |
| `gender` | string | `male` \| `female` |
| `goal` | string | `lose_weight` \| `build_muscle` |
| `fitness_level` | string | `beginner` \| `intermediate` \| `advanced` |
| `activity_level` | string | `sedentary` \| `active` \| `very_active` |
| `target_weight_kg` | number \| null, optional | finite, 20–500; absent or `null` keeps the stored value |

Any other key is refused — including `user_id`, `account_id`, `owner_id`,
`email`, `username`, `profile_complete` — never silently ignored. Booleans are
not numbers. Numeric strings are not numbers.

Success — `200`, the `account/me` projection (byte-for-byte what the next
`GET /api/v1/account/me` returns):

```json
{"user": {"username": "…", "display_name": "…", "profile_complete": true,
          "preferred_language": "tr", "goal": "lose_weight", "goal_type": "loss"}}
```

Errors (ADR 0001 envelope `{code, message, retryable, request_id}`):

| HTTP | Code | Retryable | When |
|---|---|---|---|
| 400 | `PROFILE_INVALID_REQUEST` | false | not a JSON object, missing/unknown/authority key, wrong JSON type, non-finite number |
| 422 | `PROFILE_INVALID_VALUE` | false | well-typed but unsupported token, or outside a canonical rule |
| 503 | `PROFILE_TEMPORARILY_UNAVAILABLE` | true | the transaction did not commit (rolled back; safe to retry) |
| 401 | `AUTH_SESSION_EXPIRED` / … | — | Bearer missing/invalid (middleware) |
| 413 | `REQUEST_TOO_LARGE` | false | body above `MAX_CONTENT_LENGTH` |
| 429 | `AUTH_RATE_LIMITED` | true | default per-user limit |

Messages are static; no error names or echoes a submitted value.

Idempotent: a repeat — same or revised — updates the same canonical session
and returns the same projection; it never creates a second `UserSession`.

Logging: success logs nothing; failure logs one line
`mobile_account_profile event=profile_write_failed error_type=<class> request_id=<id>`
— no profile value, token, username or exception text.

## 3a. `GET /api/v1/account/profile` (LP-12)

The read half of §3: the canonical stored values, so a native client can
prefill the full-replace `PUT` (an edit form after onboarding). Same module,
blueprint, gate, `no-store`, envelope and 429 handler as the `PUT`.

```json
{"profile": {"weight_kg": 80.5, "height_cm": 180.0, "age": 30,
             "gender": "male", "goal": "lose_weight",
             "fitness_level": "beginner", "activity_level": "active",
             "target_weight_kg": 75.0}}
```

- **Keys** — exactly the `PUT` body's wire names, always all eight
  (`READ_FIELDS == ALLOWED_FIELDS`, pinned by the architecture gate). No
  identifier, no `profile_complete` (that is `account/me`'s), nothing derived
  (no BMR/TDEE/calories).
- **Source** — the `User` columns, through
  `account_profile.current_profile(user)`. They are the profile: this
  service, the weight log (`weekly_checkin.apply_body_weight`) and the web
  profile edit (`/edit-profile`: goal, target weight) all write them. The
  canonical `UserSession` holds a derived copy that can lag them and is not
  read.
- **Values** — as stored. A finite number outside the `PUT` ranges (a legacy
  row; the web profile edit does not range-check a target weight) is answered
  truthfully; a client must validate it and have the user correct it before
  writing back. `null` means nothing usable is stored: NULL, a non-finite
  number (NaN/±Inf — never emitted as a non-standard JSON literal), or a token
  outside the vocabulary (§4; the goal is its token, never the stored
  literal). A fresh account answers eight `null`s; that body is not a valid
  `PUT` (seven fields are required).
- **Owner** — the Bearer principal only. A query string (`?user_id=`,
  `?username=`, …) is ignored, as on `account/me`; it can neither select an
  account nor shape the answer.
- **Read-only** — no write, flush, commit or lock.

| HTTP | Code | Retryable | When |
|---|---|---|---|
| 200 | — | — | always for an authenticated owner, complete or not |
| 401 | `AUTH_SESSION_EXPIRED` / … | — | Bearer missing/invalid (middleware) |
| 503 | `PROFILE_TEMPORARILY_UNAVAILABLE` | true | the stored values could not be read — never the blueprint's auth-shaped `AUTH_TEMPORARILY_UNAVAILABLE`, which would make a client discard a good session |
| 429 | `AUTH_RATE_LIMITED` | true | default per-user limit |

Logging: success logs nothing; failure logs one line
`mobile_account_profile event=profile_read_failed error_type=<class> request_id=<id>`.

Writing it back: the `PUT` is unchanged. `target_weight_kg: null` (or absent)
keeps the stored target — a target cannot be cleared through this contract —
so a client leaving the target unchanged omits it.

### 3b. Goal pace (PD1, #547)

`PUT` also accepts an optional, write-only `goal_pace` token. It is not
echoed by the `GET` (shipped clients decode it with an exact key set); the
pace and the resulting daily target are read from
`GET /api/v1/account/calorie-target`, and changed alone with
`PUT /api/v1/account/goal-pace`. Contract:
[docs/mobile/goal-pace-calorie-target.md](mobile/goal-pace-calorie-target.md).

## 4. Vocabulary

Gender, fitness level and activity level already are locale-independent
English tokens in the domain, so the wire token is the stored value. The goal
is not: calculations, plan text and `nutrition_targets` branch on the stored
Turkish literals. LP-03 does not rewrite that domain; the token is mapped at
the boundary, only inside `account_profile`:

| Native token | Stored value (unchanged) | `goal_type` |
|---|---|---|
| `lose_weight` | `kilo verme` | `loss` |
| `build_muscle` | `kas kazanma` | `gain` |

Token names derive from the existing English labels (`setup.goal_loss` =
"Lose Weight", `setup.goal_gain` = "Build Muscle"). No other goal exists in
the domain and none was invented. The stored literals are refused on the
native wire (`PROFILE_INVALID_VALUE`).

**Contract correction:** `GET /api/v1/account/me` `goal` now carries the token
(or `null` for a stored value that is not a canonical goal) instead of the raw
Turkish literal, so a native client is never coupled to it. The key set is
unchanged and the value is still a nullable string: the Flutter client
(`axisai-mobile` `auth_contract_parser.dart`) reads `goal` as a required
nullable string into `AuthAccount.goal` and has no other consumer of it.

## 5. Numeric validation — what is and is not canonical

Searched for existing backend rules before adding any:

- **Body weight** — canonical: `tracking._parse_weight` (the weight log)
  refuses anything outside 20–500 kg. Onboarding weight and target weight now
  use the same constant (`account_profile.BODY_WEIGHT_MIN_KG/MAX_KG`), and the
  weight log imports it — one number, one owner.
- **Height, age** — no backend rule exists. The only bounds in the repository
  are the browser wizard's client-side `min`/`max` hints (height 100–240, age
  13–100), which are presentation, not authority. LP-03 enforces only the
  structural minimum: finite and positive, age a whole number. That is what
  keeps the BMR formula and the stored row meaningful (the old route crashed
  on `inf`/`nan` after marking the profile complete). **Follow-up:** a
  product-owned range policy for height and age.

## 6. Browser `/setup` — kept, and two intentional integrity fixes

The browser keeps its wire format, its messages and its leniencies (numeric
strings; a fractional JSON age is truncated; an unusable optional target
weight is dropped, not fatal). Pinned before extraction by
`tests/test_web_setup_characterization.py`.

Intentional integrity fixes (authorized):

- **A. Atomic.** Profile columns, the canonical session and the completeness
  flag commit in one transaction. The old route committed the flag first; a
  failure before the session commit left an account reported complete that
  could not generate a plan.
- **B. Repeat-safe.** A repeated submission updates the canonical session in
  place (`created_at` and any `coach_reply` kept) instead of appending a new
  `UserSession` every time.

Fail-closed input on the browser route, unreachable from the wizard itself
(which only posts its fixed options and clamps weight 30–300, height 100–240,
age 13–100 client-side): an unknown goal/gender/level/activity is now `400`
instead of being persisted; weight outside 20–500 is `400`
(`route.weight_range`); a non-finite or non-positive number is `400`
(`route.body_numeric`) instead of a crash after a half-commit; a JSON array
body answers the missing-field `400` instead of a `500`; an out-of-range
optional target weight is dropped like an unparseable one.

## MF-06 goal / target-weight direction (V1.2, founder 2026-12-21)

One rule, `account_profile.require_target_direction(goal, weight, target)`, used by every goal-setting writer: native `PUT /api/v1/account/profile` and web `POST /setup` (both through `complete_onboarding`), plus web `POST /edit-profile` (`require_edit_target_direction`).

**The rule:**
- `lose_weight`: the target must be strictly below the current weight.
- `build_muscle`: the target must not be below the current weight. An equal target is allowed.
- With no target, or no usable weight, there is nothing to check.

**When it applies:** only when the goal/target pair is newly configured (`target_configuration_changed`):
- a first onboarding;
- a goal change, which checks the kept target too;
- a submitted target that differs from the stored one.

It does not apply when:
- an unrelated update resubmits the same goal and target, or omits the target. A legacy record whose target already disagrees with its weight saves unchanged;
- the user reaches or passes the target through weight tracking. The weekly check-in never consults the rule, and `goal_pace` already turns a reached loss target into maintenance.

Existing records are never migrated, deleted or reinterpreted.

**Comparison weight:**
- Native and `/setup`: the weight submitted in the same request.
- `/edit-profile`: the stored weight, because that form does not edit weight.
- The stored goal and target are read under the owner row lock (`_lock_owner_goal`).

**Native refusal:**
- 422 `PROFILE_INVALID_VALUE`, with the additive `field: "target_weight_kg"` and `reason: "target_direction"`. Nothing is written.
- Every profile 422 now carries the bounded wire `field` and the closed `reason` (`range|vocabulary|target_direction`), so a client can mark the field in its own language.
- The value is never echoed.
- Build 101127's mapper reads `error.code` only, and the check-in 422 already ships the same extra pair.

**Web refusal:** 400, with `route.target_weight_direction` (TR/EN).

Tests: `tests/test_mf06_goal_target_direction.py`.
