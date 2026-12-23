# Native Coach contract (LP-09)

    POST /api/v1/coach/messages
    GET  /api/v1/coach/history

Routes: `app/blueprints/mobile_coach.py` (on the existing `mobile_api` blueprint,
`MOBILE_AUTH_ENABLED`-gated, no new flag). Projection: `app/services/mobile_coach.py`.
Tests: `tests/test_mobile_coach_api.py`.

## 1. Not a second Coach

The native routes are a transport over the web Coach's own authority:

| Concern | Authority (shared with web `/ask`) |
|---|---|
| Generation, grounding, plan tools, moderation | `ai_pipeline.generate_answer` → `context_builder` → `ai_coach._run_coach_conversation` |
| Conversation memory + persistence | `memory_manager` (`CoachConversation` / `CoachMessage`, `record_turn`) |
| History window | `memory_manager.recent_messages(user_id, limit=50)` — the same call web `GET /coach/history` makes |
| Input limits | `moderation.validate_question` (`MAX_QUESTION_CHARS` = 4000, after trimming) |
| Weekly allowance | `premium.reserve_ai_quota` / `refund_ai_quota`, bucket `"chat"` — the SAME counter `/ask`, `/ask/stream` and `/chat` spend |
| Failure cooldown | `ai_recovery.ai_cooldown_remaining` / `record_ai_failure` / `clear_ai_failures` |
| Rate limits | `AI_RATELIMIT` + `AI_BURST_RATELIMIT` (the `/ask` pair), keyed on the Bearer owner |
| Concurrency | `mobile_ai_concurrency_gate` (the same `_ai_slots` semaphore as `/ask`) |
| Provider selection / spend guard | unchanged — inside the pipeline |

The only shared-domain change is additive: `memory_manager.record_turn` returns the
two rows it wrote and `generate_answer` returns them as `recorded_turn`, so the
native response is built from THIS request's rows rather than a "last two
messages" re-read that a concurrent turn could win. Web `/ask` ignores the key.

`/ask`'s orchestration was deliberately NOT extracted into a shared service: the
web tests patch `app.blueprints.coach.*` directly, and the repository already
composes these same gates per route (`/ask`, `/ask/stream`, `/chat`). The native
route composes them in the same order.

## 2. Request

```json
{"message": "How much protein should I eat?"}
```

* JSON object with EXACTLY the key `message` (a closed key set). `user_id`,
  `conversation_id`, `history`, `handoff` or any other key → 400
  `COACH_INVALID_REQUEST`. The server owns identity and the transcript; there is
  nothing for a client to submit.
* `message` must be a string; it is trimmed, then must be non-empty and at most
  4000 characters.
* Non-JSON bodies (form, `text/plain`, malformed JSON) → 400 `COACH_INVALID_REQUEST`.
* Non-streaming. No `handoff` (the web Progress → Coach draft is a web entry point).

## 3. Responses

### POST 200

```json
{
  "contract_version": 1,
  "messages": [
    {"id": "…24 chars…", "role": "user",      "text": "How much protein should I eat?",
     "created_at": "2026-09-30T10:00:00.123456Z", "interrupted": false},
    {"id": "…24 chars…", "role": "assistant", "text": "…",
     "created_at": "2026-09-30T10:00:00.123456Z", "interrupted": false}
  ]
}
```

Exactly the turn this request created, in the same item shape as history, so a
client can append it and later reconcile against `GET /history` by `id`.

`id: null` (with `created_at: null`) means the reply is real but was NOT saved —
only when Coach memory is switched off (`AI_MEMORY_ENABLED=0`) or its write failed
(the same degradation web tolerates). Such a turn will not appear in history and
the next turn will not see it.

### GET 200

```json
{"contract_version": 1, "messages": [ /* ≤ 50 items, oldest first */ ]}
```

* The owner's ACTIVE conversation only (an archived conversation — web
  `POST /coach/conversation/reset` — is not history).
* Bounded window: the newest 50 messages, returned oldest-first, ordered by the
  persisted row id (deterministic even when timestamps tie). This is the window
  web `GET /coach/history` serves; no pagination framework was added. A client
  cannot tell whether older messages exist — accepted for v1.
* No query parameter, body or header is read. `?user_id=`, `?conversation_id=`,
  `?limit=` are ignored.

### Message item

| Field | Meaning |
|---|---|
| `id` | Opaque, owner-bound identity (below); `null` only for an unsaved POST turn |
| `role` | `user` \| `assistant` |
| `text` | The persisted text. Assistant text is the final, moderated reply |
| `created_at` | UTC ISO 8601 with `Z` |
| `interrupted` | `true` when a WEB streamed reply was stopped mid-way and saved partially (`/ask/stream`); native POST turns are always `false` |

Never exposed: `CoachMessage.id`, `conversation_id`, owner id, Cognito sub, the
conversation `summary` (a model-written note fed back to the model), token
accounting, provider usage, system prompts, context blocks, tool calls.

### Identity

`id = base64url(HMAC-SHA256(HMAC(SECRET_KEY, "axisai/mobile-coach/message-id/v1"),
"<user_id>\0<message_row_id>")[:18])` — the construction
`mobile_nutrition/identity.py` established for ledger rows, with its own domain
label. Derived, not stored (no migration); stable while `SECRET_KEY` is; A's id for
row N is not B's id for row N. No route accepts a message id in v1.

## 4. Errors

All errors are the ADR 0001 envelope `{"error": {code, message, retryable,
request_id}}` with `Cache-Control: no-store`. Auth failures come unchanged from
`require_mobile_auth`.

| HTTP | Code | Retryable | When | Provider called? |
|---|---|---|---|---|
| 400 | `COACH_INVALID_REQUEST` | no | Not a JSON object, extra/missing keys, non-string `message` | no |
| 400 | `COACH_MESSAGE_EMPTY` | no | Blank after trimming | no |
| 400 | `COACH_MESSAGE_TOO_LONG` | no | > 4000 chars after trimming | no |
| 401 | `AUTH_SESSION_EXPIRED` (middleware) | no | Missing/malformed/unknown/expired/revoked Bearer | no |
| 402 | `COACH_QUOTA_EXCEEDED` | no | Non-premium owner has used `FREE_WEEKLY_AI_CHATS` (default 200) in the current Istanbul ISO week, shared with web; only when `AI_CHAT_QUOTA_ENABLED` (default on). Premium is never limited. Resets at the week boundary; no `Retry-After` (the existing product gives none) | no |
| 413 | `REQUEST_TOO_LARGE` (blueprint) | no | Body over `MAX_CONTENT_LENGTH` | no |
| 429 | `COACH_RATE_LIMITED` | yes, `Retry-After` from the limiter | `AI_RATELIMIT` (30/h) or `AI_BURST_RATELIMIT` (5/min) per owner | no |
| 429 | `COACH_RATE_LIMITED` | yes, exact `Retry-After` (own-window rollover) | #547 F-RB-06: the account's OWN spend-guard window(s) refused the turn BEFORE any provider dispatch (typically the turn opener: minute 10 with the 3-attempt reserve, hour 20, day 200). No plan tool ran; quota refunded / D1 hold RELEASED with 0 attempts (receipt TERMINAL); failure streak NOT advanced; turn not recorded. Same envelope as the route limiter | no |
| 429 | `COACH_COOLING_DOWN` | yes, `Retry-After` = remaining cooldown | Owner hit `AI_FAILURE_THRESHOLD` consecutive provider failures (needs Redis; otherwise never) — checked BEFORE the quota, so nothing is spent | no |
| 503 | `COACH_BUSY` | yes, `Retry-After: 15` | AI concurrency gate full | no |
| 503 | `COACH_UNAVAILABLE` | yes | Provider failure (the pipeline's error fallback) or any unexpected failure; also a spend-guard refusal that is global/feature/backend/unknown-timing (no header) or comes AFTER a possible provider attempt (own window → exact `Retry-After`) | yes |
| 503 | `COACH_REPLY_INCOMPLETE` | **no** | Provider failed AFTER a plan tool committed a change or staged a confirmation-required proposal in this turn. Retrying is a new turn with a new operation identity and could apply the edit twice — the reason the web fallback says "no need to ask again". The client should refresh the plan and history | yes |
| 503 | `COACH_HISTORY_UNAVAILABLE` | yes | History read failed (GET only) | — |

Provider failure is never a Coach reply: web `/ask` answers 200 with the friendly
fallback sentence and `is_error_fallback: true`; native gets a typed 503 instead.
The bookkeeping is identical to `/ask`: failure streak advanced, reserved
allowance refunded, turn NOT persisted (B16).

Order of checks (POST): auth → concurrency gate → rate limits → body validation →
cooldown → quota reservation → provider. Every rejection before "provider" is
proven by tests to make no provider call and spend no allowance.

## 5. Privacy

* `Cache-Control: no-store` on every response (blueprint-wide).
* No `Set-Cookie` on native responses. The shared plan-clarification code mirrors
  a bounded diagnostic record into the Flask cookie session for the web widget;
  the POST route discards any cookie-session writes before Flask saves the
  session (the authoritative copy lives in Redis/process memory). `client_history`
  is always `[]`, so the legacy cookie-history fallback in
  `ai_coach._run_coach_conversation` is never taken.
* Logs: event name, exception TYPE and request id only — never message text,
  history, prompts, provider bodies or exception text. No new success logging.

## 6. Concurrency and duplication

* Each turn is persisted once (`record_turn`: one user row + one assistant row, one
  commit) and only for a real reply.
* The POST response is built from the rows the request itself wrote, so a
  concurrent turn committing mid-generation cannot be returned (tested).
* There is NO idempotency key and NO per-user single-flight for Coach turns — the
  web Coach has none either. Two simultaneous POSTs from the same owner both run,
  both spend an allowance, and both see the history as it was when they started;
  their rows are ordered by id. The burst limit (5/min) and the concurrency gate
  bound this. A client should not send a second message before the first answers.
  Adding idempotency would change Coach product semantics and is out of LP-09.

## 7. Not in LP-09

Streaming, conversation reset, pagination beyond the window, message addressing
by id, `handoff`, native Flutter UI (LP-10).

## NUTR-PR7: Nutrition review handoff (additive)

The request body may carry ONE optional key besides `message`: `"handoff":
"nutrition-day"`. It is a marker, never data. Any other key or marker value is a
400 `COACH_INVALID_REQUEST` that spends nothing. At send time the server
re-derives the PR6 NutritionDayView for the Bearer owner and adds it as model
context (not user speech); an unreadable intake adds no context. Gates, quota,
persistence and failure semantics are unchanged. See `docs/NUTRITION_VNEXT_PR7.md` §18.

## Plan effects (Adaptive Coach Foundation V1, additive)

`POST /api/v1/coach/messages` 200 bodies carry
`plan_effects: {"training_plan": {"changed": bool, "pending_confirmation": bool|null, "proposal_id": str|null}}`.
`changed` = this request applied/replayed a plan tool; `pending_confirmation`
= a fresh owner-scoped read of the one PENDING proposal (`null` = could not
be read, never "nothing pending"; always `false` with
`AI_COACH_PLAN_MUTATION_TOOLS_ENABLED` OFF). `proposal_id` (B2) is the
pending proposal's opaque owner-scoped public id, present only while
`pending_confirmation` is `true`. Never a whole plan, lineage or version: the
only plan content is the S29 change card below. `contract_version` stays 1;
v1 clients ignore the key. History is unchanged.

### Training change card (S29, #631; additive)

While a proposal is pending, `training_plan` may also carry `proposal`:

```json
{"proposal_id": "<same as training_plan.proposal_id>",
 "changes": [{"kind": "update_prescription", "day": "Cuma",
              "before": {"exercise": "Squat", "exercise_id": "ex_squat", "sets": 5, "reps": "5"},
              "after":  {"exercise": "Squat", "exercise_id": "ex_squat", "sets": 3, "reps": "5"}}]}
```

- **`kind`** is one of `replace`, `add`, `remove`, `update_prescription`, `move_day`. It is mapped from the stored command type.
- **`day`** is the canonical `gun` token. `target_day` is present only for `move_day`.
- **Slot.** `exercise` is the catalog canonical name when `exercise_id` resolves, which is the name `GET /training/plans/current` shows. Otherwise it is the stored name. `exercise_id` is a string or `null`, `sets` is an int 1..50 or `null`, and `reps` is a string 1..32 or `null`.
- **Before and after.** Both come from the plan the proposal is BOUND to (`binding_matches`): its stored bytes, and the document the domain's own `apply_command(coach=True)` makes from them, which is the call Confirm runs. Nothing is stored for the card and nothing is guessed:
  - replace and update carry both;
  - `add` has `before: null`;
  - `remove` has `after: null`;
  - `move_day` has neither.
- **When the key is ABSENT.** There is no card when:
  - nothing is pending;
  - the proposal is an undo;
  - the plan no longer matches the binding (stale);
  - the change is a no-op;
  - the target day's slots do not differ by exactly one slot;
  - any evaluation fault happens.

  The pending fact and `proposal_id` are never lost to a card fault. A client without a card keeps its text notice and Confirm/Cancel.
- **Wire projection.** `mobile_coach._training_proposal_card` passes only the exact closed shape for the actionable id: 1..12 changes, exact keys and the per-kind null rules. Anything else drops the whole card.
- **Size.** A single-command proposal has one item.
- **V12-05 multi-change (`batch_plan_change`).** One item per operation, in the order Confirm applies them (`BATCH_ORDER`: move → replace → update → add → remove), so 1..12 items. Each item is diffed against the document the previous operations produced, which is the state Confirm validates that operation against: an item after a `move_day` names the post-move day and shows the moved content. An operation that changes nothing on its own is not shown. The progressive result must equal what Confirm writes (`apply_command` of the whole batch), and if ANY operation cannot be stated exactly the WHOLE card is absent (never a partial before/after of an atomic proposal). Same wire shape; no new key.
- **Effect.** The card never changes what Confirm sends (`proposal_id` only).
- **Cost.** One `get_active_plan` read per turn, only while pending.
- **Live clients.** Build 101127's parser reads only `changed`, `pending_confirmation` and `proposal_id`, and ignores other keys.

### Capability request (#533 companion D-1, additive)

`plan_effects.capability_request = {"capability": "training_plan_write", "purpose": "coach.training_plan_edit"}`
or `{"capability": "nutrition_plan_access", "purpose": "coach.nutrition_plan_access"}`:
exactly these two keys, one per turn, on `POST /api/v1/coach/messages` only
(never on history or the B2 confirmation response). Present only when this
turn called the closed `request_coach_capability` tool for a capability that
the server re-verified at response time, inside the same Coach operation, as
open (approved + launched + published contract), not in effect for this owner
(its own grant, plus `nutrition.plan` for Nutrition), grantable for the account
(same screened-cohort gate as the grant) and applicable (the plan-tool flag;
for Nutrition an approved saved-plan READ pair or the open C1 edit boundary).
It offers a permission review and nothing else: no grant, proposal, write,
replay handle or allowance change. Absent with the flag OFF and in this source
(no capability is approved), so today's wire is byte-identical. Mobile #235
`CoachApiDto.capabilityRequest` accepts only these exact pairs. See
docs/COACH_CAPABILITY_AUTHORITY.md §Capability request.

### Direct Confirm/Cancel (B2)

`POST /api/v1/coach/plan-confirmation`, body exactly
`{"proposal_id": str, "decision": "confirm"|"cancel"}`. No model, no Coach
turn, no chat allowance, no cooldown; `20 per minute` per owner. It runs the
same `coach_plan_tools` confirm/cancel code a typed "evet" runs (proposal row
lock, journal replay, stale binding) for the NAMED proposal only, and a
confirm applies under the D1 authority stored when the change was proposed:
no stored authority, or a revoked/changed grant → the D1 refusal envelope
(403/409/503) and nothing is written. 200 `{contract_version, outcome:
applied|unchanged|cancelled, message, plan_effects}`; a repeated confirm
replays (`applied`), never applies twice. 409
`COACH_PLAN_CONFIRMATION_STALE` (gone/superseded/foreign id), 404
`COACH_PLAN_CONFIRMATION_UNAVAILABLE` (flag OFF), 400
`COACH_INVALID_REQUEST`, 503 `COACH_PLAN_CONFIRMATION_FAILED` (retryable).
Typed answers in chat keep working unchanged. See
docs/ADAPTIVE_COACH_FOUNDATION_V1.md.

**Terminal history row (#547 F-FQA-10).** The request that actually resolves
the proposal (tool status `applied`/`no_op`/`cancelled`, not a replay) also
persists that same server `message` as ONE assistant row in the owner's
existing active conversation (`memory_manager.record_resolution_note`), so
`GET /coach/history` (and every reload/session restore) ends on the terminal
answer instead of the proposal's question. Deterministic server copy only: no
model call, no user row, no provenance (not memory-eligible), no analytics
event, no conversation is ever created for it. A replayed confirm (`replayed`)
or a replayed named cancel (`replayed: True`, including the closed-gate stranded Nutrition release) writes nothing; refusals
(404/409/400/503 and D1 envelopes) write nothing. The write is best-effort
after the committed resolution: a failure is logged
(`event=resolution_note_failed`) and the 200 answer stands. Response body is
unchanged; a client renders `message` as the terminal bubble and treats
history as authoritative on reload.

### Nutrition plan effects and Confirm/Cancel (Adaptive Coach C2, additive)

Present ONLY while the C2 Nutrition boundary is available (C1 source gate +
approved Coach editing disclosure + flag; closed in this source, so today's
wire is byte-identical): `plan_effects.nutrition_plan = {changed: bool,
pending_confirmation: bool|null, proposal_id: str|null, proposal: object|null}`.
`proposal` is the persisted C1 quote, never model text: `{proposal_id,
change: {kind: replace|add|remove, meal: kahvalti|ogle|aksam|ara_ogun, item,
replacement|null}, before, after` (each the native meal shape `{slot, items,
nutrition: {energy_kcal, protein_g, carbohydrate_g, fat_g}, estimated}`, unknown
= null, never 0), `totals: {before, after}` (native totals shape), `estimate:
{source: "independent_whole_meal_estimate", whole_meal_reestimated: true,
unchanged_foods_may_change: true, notice}}` (`notice` in the account
language). `training_plan.changed` never reports a Nutrition change.

The same `POST /api/v1/coach/plan-confirmation` body resolves a Nutrition
`proposal_id`: dispatched by an owner-scoped lookup to C1 `resolve_edit`
(both stored original authorities re-fenced, exact lineage/version/bytes,
proposal-row lock). Same outcomes and errors as B2: a repeated confirm replays
`applied`; Cancel after an applied change is 409 (never "cancelled"); a stale,
foreign or tampered id is 409; a withdrawn permission is the D1 envelope and
retires the quote (a regrant never revives it). No model, turn or allowance.
See docs/ADAPTIVE_COACH_NUTRITION_C2.md.


## Spend refusal under ledger + premium enforcement (#547 F-TCQA-01)

With `AI_ALLOWANCE_LEDGER_ENABLED` and `AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED` both ON, a spend-guard refusal of a Coach turn is still answered with the F-CQA-05 contract: 503 `COACH_UNAVAILABLE`, `retryable: true`, and `Retry-After` only for the account's own windows (exact seconds to the bucket rollover). Global, feature, backend and unknown-timing refusals send no header.

- `ai_provider_call.admit` still hands the swallowed refusal to `execution.provider_refused`, which records `AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE` on the logical action with `spend_scope` set (only for the exact `AISpendLimitExceeded` from `charge()`).
- `_coach_unavailable` marks its answer with `execution.answer_spend_refusal`, unless a plan tool committed or staged a proposal this turn.
- `typed_refusal` keeps a marked, non-streamed 503 only when every refusal in the request is a spend-window refusal, no allowance refusal exists, and no action succeeded or marked a canonical write. Everything else (allowance exhaustion 402, consent, physical/input budget, model policy, a committed plan tool) is replaced exactly as before.
- The refusal is never cleared. The reservation is released with zero attempts, the key's receipt is `TERMINAL`, a same-key replay is a 409 with no dispatch, and a new explicit key is one new unit.

Tests: `tests/test_final_delta_f_tcqa_01_spend_refusal.py`.

### Pre-dispatch own-window refusal → 429 (#547 F-RB-06 / O-RBF-01)

Founder source GO 2026-12-02. `mobile_coach._pre_dispatch_rate_limit` answers 429 `COACH_RATE_LIMITED` (body = the route limiter's envelope, `Retry-After` = `ai_spend_guard.user_retry_after()`) instead of 503 `COACH_UNAVAILABLE` ONLY when the turn ended in the error fallback AND the provider door's attempt observer never fired (no physical attempt possible) AND no plan tool committed or staged a proposal AND every spend refusal in the request was one of the account's own windows. Such a refusal does not advance the failure streak (`record_ai_failure` is skipped), so it can never lead to `COACH_COOLING_DOWN`. `typed_refusal` keeps a marked 429 only when every refusal is `spend_scope == "user"` (a 503 keeps any spend window, as before). Settlement, receipt and replay are unchanged: hold RELEASED with 0 attempts, receipt TERMINAL, same-key replay 409, a new explicit key is one new unit — so a client that releases a fresh key on 429 + TERMINAL (#547 F-FSRQ-01) sends the explicit retry as a new turn. Legacy clients already map 429 `COACH_RATE_LIMITED` + `Retry-After`. The exception path and every post-dispatch refusal stay 503. Tests: `tests/test_f_rb_06_coach_rate_limit.py`.

## Pre-reservation terminal receipt (#547 F-FSRQ-01, founder Option B)

**Problem.** A send refused by the route limiter (429 `COACH_RATE_LIMITED`) or the failure cooldown (429 `COACH_COOLING_DOWN`) is refused before its logical action, so no allowance row existed for its `Idempotency-Key`. `GET /api/v1/ai/actions/coach` answered UNKNOWN forever, and the client kept the key, which locked the composer to that exact text, also across relaunch.

**The receipt.** With ledger + premium enforcement ON and ready, the route records a server-authoritative TERMINAL receipt for THAT request (`_record_pre_reservation_refusal` → `execution.record_refused_before_reservation` → `service.record_refused_before_reservation`). It is written only when all of these hold:
- the body is valid and canonical: the same `ai_pipeline.coach_command` the admission fingerprints;
- the key is well formed;
- the authenticated owner has **no** row for that key.

The write runs under the same owner lock (taken `NOWAIT`, plus a 200 ms `lock_timeout` on PostgreSQL) and per-owner key uniqueness as admission. The row is `RELEASED` / `refused_before_provider` / `CONFIRMED_NOT_BILLED`, with zero attempts, no physical budget and no bucket movement (nothing held, used or released). It can never fund a provider entry.

**When nothing is recorded:**
- The owner row is busy. D1 holds it through each provider call, so a refusal never waits behind work.
- The owner already has `service.PRE_RESERVATION_RECEIPTS_PER_HOUR` (120) receipts in the last hour. This is an abuse bound, since each row is kept 90 days.
- `_authorize` refuses: cohort, not in plan, or verification pending.

In all of these the client keeps its key, as before. Like an admission at that instant, `_authorize` may lazily create the current period bucket or the once-per-account Starter grant. No unit is held, used or released.

**What it never does:**
- Rewrite an existing PENDING, SUCCEEDED or TERMINAL row, the same or another feature or fingerprint, or a lost race. The existing receipt answers instead.
- Change the answer. The code, status and body are unchanged, no refusal is put on `g`, and a failure, a missing or invalid key, or enforcement OFF simply records nothing.
- Infer safety from HTTP 429 or an absent receipt. The route itself refused this request before `_send_authorized_turn`, so no D1 operation, quota, reservation, provider attempt, tool, proposal or plan write ran.

**Consequences:**
- A replay of the key is refused like any retained terminal key: same text → 409 `AI_ALLOWANCE_RESERVATION_CONFLICT`, other text → 409 `AI_ALLOWANCE_IDEMPOTENCY_CONFLICT`. It is never dispatched.
- An admission of the same key that is still racing towards its reservation is fenced the same way.
- The client releases the key on this TERMINAL evidence only for a key it minted fresh for this exact send (mobile `AiActionIdentity.refused`). Only then is TERMINAL necessarily this request's own receipt. A reused or restored key is reconciled by the next `prepare()` as before (`AiActionRecorded`), so an earlier admitted attempt is never presented as a refusal. The user then edits and explicitly sends a new request; nothing is resent automatically.

**Residuals:**
- **Legacy keys:** a key locked by an older server stays UNKNOWN until its text is resent once. That resend gets either a new 429, which records the receipt, or an admission.
- **`COACH_BUSY`:** 503 `COACH_BUSY` from the concurrency gate is answered before the view and records nothing. Its key stays retained, as before.

## Route limiter wait and refused retries (#547 O-FSRQ-02)

**Counting.** `_route_limit_refusal` first reads both route windows (`AI_RATELIMIT`, `AI_BURST_RATELIMIT`) without counting. A request either window would refuse is answered 429 with **no hit**, so a burst-refused retry no longer consumes the hourly admission budget. Otherwise the unchanged `_check_rate_limits` hits both windows atomically and decides, so the admitted caps, abuse protection and the concurrency guarantee are unchanged.

**`Retry-After`.** It is the limiter's own remaining time for the latest exceeded window (`get_window_stats`). If that cannot be read, no header is sent, never the window length.

**Fallback and limits of the change.** The read-only check is advisory: if it cannot run (storage error, limiter disabled), the old counting path answers exactly as before. Under a race, the atomic hit can still refuse after the check passed, and such an attempt is counted. No limit value, key, scope or the global limiter policy changed.

## Coach conversations Phase 1 (#547 c7303802308)

Authoritative contract: [COACH_CONVERSATIONS_PHASE1_CONTRACT.md](COACH_CONVERSATIONS_PHASE1_CONTRACT.md)
(fixture `tests/fixtures/coach_conversations_phase1_contract.json`). No
migration: `CoachConversation`/`CoachMessage` reused, one open conversation per
owner under the owner-row lock.

* **Routes** (`FITX_COACH_CONVERSATIONS_ENABLED`, default OFF → 404
  `COACH_CONVERSATIONS_UNAVAILABLE` before auth): list / new / open / delete
  (`app/services/coach_conversations.py`), plus optional `conversation_id` on
  send, history and plan-confirmation. OFF keeps every legacy answer
  byte-identical.
* **Identity**: `conversation_token` = owner-bound keyed digest of the row id
  (`axisai/mobile-coach/conversation-id/v1`), resolved by owner-scoped lookup;
  unknown/foreign/deleted = one 404.
* **Selection**: a named send, and `POST …/<id>/open`, make that conversation
  the open one before any D1 operation, allowance or model call. The turn's
  conversation is held in `coach_conversation_scope` for every writer; the
  reply is written only there (a delete in flight leaves it unsaved, `id: null`).
* **Pending binding**: proposals (Training + Nutrition), the Nutrition edit
  operation, `PendingAction` and the clarification record store
  `_coach_conversation` (`stamp()`); readers apply `verdict()` (generation
  fence always = N-FTPC-02; conversation check while enforced; legacy unbound
  → stale). Delete cancels bound durable pending in the same transaction.
* **Context** (`AI_COACH_CONVERSATION_CONTEXT`, default OFF,
  `app/services/coach_conversation_context.py`): signed (separate provenance
  index `_coach_conversation_context_v1`), epoch-checked
  (`ai_consent.conversation_replay_authority`), capability-checked window of
  the turn's own conversation; display-only copy replaced by markers.
* **Fingerprint**: `coach_command(..., conversation)` adds the key only when
  the request named a conversation.
