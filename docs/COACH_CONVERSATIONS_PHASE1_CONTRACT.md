# Coach conversations Phase 1: shared contract (FROZEN)

Authority: #547 c7303802308 (FD-1..FD-11, Option C staged). Base: backend #581
`c0afb136`, mobile #240 `c417d305`, Alembic `d879a3276c53` (unchanged: **no
migration**). Owner: WS-A (backend core + single integration owner).
Fixture (mobile and backend tests both read it):
`tests/fixtures/coach_conversations_phase1_contract.json`.

Changes to this file after freeze are additive only. Anything else needs a new
version of the file, a new SHA and a note on #547.

## 1. Flags (both default OFF, registry `app/feature_flags.py`)

| Flag | OFF (default) | ON |
|---|---|---|
| `FITX_COACH_CONVERSATIONS_ENABLED` | Every new route answers **404 `COACH_CONVERSATIONS_UNAVAILABLE`** (JSON envelope, before auth, same for everyone). On existing routes, the new parameters return the same 404, except `conversation_id` in a send body returns the legacy 400 `COACH_INVALID_REQUEST`. Existing #240/web wire byte-identical when those parameters are absent. | Routes below. Conversation-bound pending enforcement (§7). |
| `AI_COACH_CONVERSATION_CONTEXT` | No conversation history reaches the provider (today's behaviour). | Bounded window of the turn's conversation is replayed to the model (§6). Source/QA only; effective activation needs counsel + founder. |

`AI_MEMORY_ENABLED` stays 0, summary dispatch stays unbound, prompt cache OFF.
Neither flag grants AI authority: every turn still needs the current D1 Coach
operation (`begin_operation`) and every tool its current capability.

Mobile signal: `GET /api/v1/coach/conversations` → 404 with
`error.code == "COACH_CONVERSATIONS_UNAVAILABLE"` ⇒ hide New chat / History and
use the legacy (#240) flow. Any other error is a transient failure, not
"unavailable".

## 2. Identity

* `conversation.id`: opaque string, 24 chars base64url (no padding),
  `HMAC-SHA256(subkey(SECRET_KEY, "axisai/mobile-coach/conversation-id/v1"),
  "<owner_id>\0<row_id>")[:18]`. Owner-bound (A's id never resolves for B),
  stable for the conversation's life, reveals no row id or count. Resolution =
  owner-scoped lookup; unknown, foreign, malformed or deleted ⇒ **404
  `COACH_CONVERSATION_NOT_FOUND`** (indistinguishable).
* `message.id`: unchanged (`axisai/mobile-coach/message-id/v1`).
* Clients treat both as opaque strings: no parsing, no length assumptions
  beyond `1..64`.

## 3. Conversation DTO

```json
{"id": "<24 chars>", "title": "Bugün göğüs antrenmanı…" | null,
 "title_source": "derived" | null, "last_activity_at": "2026-12-01T09:14:03Z",
 "is_open": true, "message_count": 6}
```

* `title`: deterministic, no LLM. First user message of the conversation, first
  non-empty line, whitespace collapsed, ≤48 code points, `…` appended when cut.
  `null` when the conversation has no user message yet (client shows its
  localized "New chat"). `title_source` = `"derived"` when `title` is set, else
  `null`. Phase 2 adds `"user"` (rename); clients must render any non-null
  `title` and ignore unknown `title_source` values.
* `last_activity_at`: newest message `created_at`, else the conversation start.
  UTC ISO-8601 `Z`.
* `is_open`: the server-side selected ("open") conversation. At most one is
  open per account.
* `message_count`: persisted rows (display history), integer ≥ 0.
* Unknown keys may be added later (additive). Clients must ignore unknown keys
  in all NEW payloads (§4). Legacy payloads never gain keys unless the request
  opted in (§5).

## 4. New routes (all Bearer, owner = verified principal only, `no-store`,
zero model calls, no allowance, no D1 operation, health-boundary safe)

### `GET /api/v1/coach/conversations?cursor=<opaque>`
200 `{"contract_version": 1, "conversations": [Conversation…], "next_cursor": "<opaque>" | null}`
* Order: `last_activity_at` DESC, then conversation DESC (stable). The open
  conversation is listed even when empty; archived conversations with zero
  messages are never listed.
* Page size 20 (server constant). `cursor` = the `next_cursor` of the previous
  page, opaque, ≤64 chars. Invalid/foreign/expired-by-deletion cursor ⇒ 400
  `COACH_INVALID_CURSOR` (client restarts from the first page).
* Any other query key ⇒ 400 `COACH_INVALID_REQUEST`.

### `POST /api/v1/coach/conversations` (body `{}` or empty)
201 `{"contract_version": 1, "conversation": Conversation, "messages": [], "next_cursor": null}`
* "New chat": under the owner lock, archives the open conversation (if it has
  messages) and creates a new open one. Idempotent without a key: if the open
  conversation already has zero messages it is returned as is (200, same
  shape). Double-tap safe.
* Pending changes in the previous conversation stay bound to it (§7).

### `POST /api/v1/coach/conversations/<id>/open` (body `{}` or empty)
200 `{"contract_version": 1, "conversation": Conversation, "messages": [Message…], "next_cursor": "<opaque>" | null}`
* Makes `<id>` the open conversation (the previous open one is archived; this
  one is un-archived) under the owner lock. Idempotent. This is the **only**
  read that changes selection; it is what makes relaunch land in the chosen
  conversation without sending a message.
* `messages`: newest 50 of that conversation, oldest first (same projection as
  history). `next_cursor` pages older messages via history `before`.

### `DELETE /api/v1/coach/conversations/<id>`
204, no body.
* Owner-scoped HARD delete: conversation + its messages (CASCADE) in one
  transaction that also cancels every durable pending change bound to it
  (Training/Nutrition proposal, Nutrition edit operation, staged log). The
  Redis clarification bound to it is dropped after commit (best effort; a
  leftover is never actionable, §7).
* Deleting the open conversation leaves no open conversation; the next legacy
  send/history creates/returns a fresh one.
* Repeat delete ⇒ 404 `COACH_CONVERSATION_NOT_FOUND` (client treats as done).

## 5. Existing routes (additive; legacy requests unchanged)

### `GET /api/v1/coach/history`
* No query ⇒ exactly today's response (open conversation, newest 50).
* `?conversation_id=<id>[&before=<cursor>]` ⇒ that conversation's page (does
  NOT change selection): `{"contract_version", "messages", "conversation", "next_cursor"}`.
  `before` = a previous `next_cursor` (opaque).
* `?include_conversation=1` (no id) ⇒ open conversation page with
  `conversation` (null when none exists yet) and `next_cursor` added. Mobile
  uses this at launch.
* Flag OFF + any of the three keys above ⇒ 404 `COACH_CONVERSATIONS_UNAVAILABLE`.
  Invalid combinations/values of those keys (e.g. `before` without
  `conversation_id`, `include_conversation` ≠ `1`, a repeated key) ⇒ 400
  `COACH_INVALID_REQUEST`. Any OTHER query key is ignored, as today (legacy
  clients unaffected).

### `POST /api/v1/coach/messages`
Body keys: `message` (required), `handoff` (optional, unchanged),
**`conversation_id` (optional, new)**.
* Absent ⇒ legacy: the open conversation (created if none). Response unchanged.
* Present ⇒ the turn is written to that conversation, which becomes the open
  one (owner lock, before the turn). Response adds
  `"conversation": Conversation` (state after the turn; `null` only if the
  conversation was deleted while the turn was in flight). Unknown/foreign/deleted
  ⇒ 404 `COACH_CONVERSATION_NOT_FOUND` before any allowance, D1 operation or
  model call.
* The reply always belongs to the conversation the request named (or the one
  that was open when it started). A switch or a new chat during flight never
  redirects it. A delete that wins before a physical dispatch refuses that
  attempt. If a reply is already complete, deletion leaves it unsaved with
  `id: null` messages and it is never written elsewhere.
* Error codes unchanged otherwise (`COACH_RATE_LIMITED`, `COACH_COOLING_DOWN`,
  `COACH_QUOTA_EXCEEDED`, `COACH_UNAVAILABLE`, `COACH_REPLY_INCOMPLETE`,
  `COACH_BUSY`, D1 consent envelopes…).

### `POST /api/v1/coach/plan-confirmation`
Body `{proposal_id, decision}` plus **optional `conversation_id`**.
* Present and the proposal is bound to another conversation ⇒ 409
  `COACH_PLAN_CONFIRMATION_OTHER_CONVERSATION` (not retryable; nothing
  applied).
* Proposal bound to a deleted conversation (any request) ⇒ 409
  `COACH_PLAN_CONFIRMATION_STALE`.
* Absent ⇒ legacy handling for unbound proposals while management is OFF.
  A bound proposal requires its explicit origin. Without it, return 409
  `COACH_PLAN_CONFIRMATION_OTHER_CONVERSATION`; never adopt the proposal by id.
  The original Coach and domain authority still apply.
* 200 body unchanged.

### `plan_effects` (send and confirmation responses)
Additive key, only when the request carried `conversation_id`:
`plan_effects.pending_elsewhere: {"conversation_id": "<id>", "domain": "training_plan" | "nutrition_plan" | "log"} | null`.
Set when a pending change exists in ANOTHER conversation of this account
(the reason a new change could not be proposed here). Client shows "A change
is waiting in another chat" with an Open action (`POST …/<id>/open`).
`training_plan.pending_confirmation` / `proposal_id` describe only pending
state bound to THIS conversation.

## 6. Conversation context (AI_COACH_CONVERSATION_CONTEXT)

Server only; no wire change. Window = the turn's conversation only:
* rows signed by the server at write time (conversation-context provenance,
  separate index key from PA06 v2) with the owner, conversation, row, role,
  kind, D1 generation and the capabilities used by that turn;
* excluded: unsigned/evicted rows (display only), rows written before the
  account's latest relevant withdrawal (any revoke, or any Coach-purpose
  change), rows whose turn used a capability (saved Training plan /
  Nutrition plan access) that is not currently granted;
* display-only server copy (proposal/clarification/applied/confirm text) is
  replaced by a fixed marker line `[server] …` with no domain text; a live
  Training clarification adds a structured marker (domain, operation, missing
  field names only);
* budget 2000 estimated tokens (len/4), ≤8 messages, ≤1500 chars per assistant
  row, whole user+assistant exchanges newest first, never split; the provider
  input reducer still drops history first;
* no summary, no other conversation, no client transcript, no extra LLM call.

A signed Nutrition needs-input turn carries only its operation and a bounded
missing-field name (meal, item or quantity). Replay requires both the current
Coach Nutrition capability and the separate Nutrition Plan grant.

### 6.1 Lifecycle revision (#547 F-RBR-01 P1 / F-RBR-02 P2; server only)

Still no wire change: no DTO, route, error code, fixture key or limit moves.
The same budget, message count, assistant-row cap and whole-exchange rule apply,
and each marker counts against them. Anything that does not fit drops with its
exchange.

* **Proposal outcome.** A proposal reply's signature may bind ONE durable
  proposal: the exact proposal the copy was formatted from.
  * Training: the pending row created this turn.
  * Nutrition: the quote prepared this turn.
  * Workout-log staging, or copy without an id, is never bound and replays as
    unknown.
  * The bound row is re-read under the owner lock while the turn is recorded.
    It must still be pending and stamped for this owner, this conversation
    and this turn's D1 generation. An unmanaged stamp is accepted only while
    `FITX_COACH_CONVERSATIONS_ENABLED` is off.
  * Any fault leaves the reply unbound; it never fails the turn.
* **How the marker is rendered.** At replay the marker is
  `[server] The app showed the user a proposed <Training|Nutrition> plan change`
  (or `a proposed undo of the last Training plan change`)
  ` with Confirm/Cancel buttons. Server record: <outcome>`.
* **Re-derivation.** The outcome is re-derived from durable records, checking
  owner, origin and proposing generation first:
  * **applied:** Training uses the plan-mutation journal entry for the
    confirmation key. Nutrition requires proposal, C1 operation and journal
    record all applied.
  * **applied, later undone:** a journal record reverts it.
  * **cancelled**, and **expired or withdrawn without being applied**
    (stale/superseded): taken from the status, only with no applied evidence.
  * **still waiting for Confirm or Cancel:** a pending row, actionable in this
    conversation now, with no applied evidence.
* **Unknown.** Everything else, including legacy unbound entries, renders as
  `… Its outcome is not known here: do not say it is pending or applied; read
  the saved plan if it matters.` The marker never uses the resolution note,
  assistant prose, user claims or the absence of a pending row.
* **Historical label.** Applied outcomes are labelled as history; the current
  plan is only what a current read returns.
* **Read provenance.** A replayed eligible reply whose turn returned
  `status: ok` from `get_current_training_plan` or `get_current_nutrition_plan`
  carries one signed line: `[server] Before this reply the server read the
  user's saved <Training|Nutrition> plan. That read is history; read the plan
  again for current details.` It carries the domain only, never the tool
  payload or result. Its text is capped so the row stays within 1500 characters.
* **No new channels.** No migration and no new column. The bounded reference
  lives in the existing signed context-index entry: a fifth element under the
  separate label `axisai/coach-conversation-context/v1/ref`. Four-element v1
  entries keep their exact signature.
* **Unchanged:**
  * consent epoch, current capability, hard delete, eviction and
    tamper rules;
  * no extra LLM, allowance, analytics or memory call;
  * the native confirm path, which still makes no provider call. Its 200
    stands even if the best-effort resolution note fails.
  * the grounding guards, which do not change.
* **Known limitation (pre-existing, fails closed).** `/ask/stream` records its
  turns without a display kind or proposal id, so a proposal exchange from that
  path is never signed and drops from the window. It is never replayed as
  pending or applied.

## 7. Pending binding (server; interface for WS-B)

Module `app/services/coach_conversation_scope.py` (WS-A owns; WS-B imports,
never edits):

```python
PAYLOAD_KEY = "_coach_conversation"          # stored in command_payload / payload / record
CURRENT, OTHER, STALE = "current", "other", "stale"

@dataclass(frozen=True)
class ConversationBinding:
    owner: int
    conversation_id: int                      # row id, server-side only
    generation: int | None                    # D1 operation generation of the turn

def current() -> ConversationBinding | None   # the request's selected conversation
def scope(binding) -> ContextManager           # set by WS-A (route / pipeline)
def stamp() -> dict | None                     # {"owner","conversation","generation"} for storage
def verdict(owner: int, stored: dict | None, *, stored_generation: int | None = None) -> str
def enforced() -> bool                         # FITX_COACH_CONVERSATIONS_ENABLED
def elsewhere(owner: int, stored: dict | None, domain: str) -> None   # records plan_effects.pending_elsewhere
```

`verdict` rules (including an owner-scoped existence read for a bound origin):
1. Generation fence (always, N-FTPC-02): if an operation is active for `owner`
   and the stored generation (`stored["generation"]`, else `stored_generation`,
   e.g. `_d1_operation_authority.generation`) is missing or ≠ the operation's
   ⇒ `STALE`.
2. A malformed stamp or a stamp for another owner ⇒ `STALE`.
3. Unbound state ⇒ `CURRENT` when management is OFF, `STALE` when ON.
4. Bound state when management is OFF ⇒ `OTHER`. The origin is preserved
   through rollback and the state is unavailable in legacy transports.
5. Bound state when management is ON: a deleted origin ⇒ `STALE`; the
   explicitly scoped origin ⇒ `CURRENT`; a different or absent scope ⇒ `OTHER`.

Pinned with WS-B (additive clarification, no rule change):
* `stamp()` returns `{"owner","conversation","generation"}` whenever a D1
  operation is active OR `current()` is set, regardless of the flag;
  `conversation` is `null` without `current()`, `generation` is `null` without
  an operation; neither ⇒ `None`. Rule 3 treats `conversation: null` as a
  missing stamp (only while `enforced()`).
* Nutrition quotes: the stamp read by `coach_confirmation` is the one on the
  `TrainingPlanConfirmationProposal` row (`command_type` = Nutrition). The
  `NutritionPlanEditOperation` stamp also fences estimation publication and
  replay. C1 retires stale proposal/operation pairs together.

Caller duties: `STALE` ⇒ never execute/publish/prompt; invalidate
(`plan_confirmation.mark_stale` with C1 pair retirement, PendingAction delete,
clarification drop) and
continue as if nothing were pending. `OTHER` ⇒ never execute, never prompt in
this conversation, keep the row, call `elsewhere(...)`, and refuse a new
proposal with the existing conflict copy plus the "other chat" hint.

Writers that stamp (`PAYLOAD_KEY: stamp()`): `plan_confirmation.create_or_reuse_pending`
(WS-A), Nutrition `prepare_edit`/`_publish` (WS-A), clarification `remember`
(WS-A), PendingAction staging in `ai_coach` (WS-B, `payload[PAYLOAD_KEY]`;
readers must ignore that key). Readers that apply `verdict`: `coach_confirmation`
pending reads + guard (WS-B), `turn_effects` (WS-A), clarification `load`/`consume`
(WS-A), direct confirmation route (WS-A).

## 8. Idempotency

`ai_pipeline.coach_command(question, history, language, handoff, conversation=None)`
adds `"conversation": <row id>` **only** when the request named a
conversation; legacy commands stay byte-identical. Same `Idempotency-Key` with
another conversation ⇒ the existing 409 `IDEMPOTENCY_CONFLICT`, never a replay.
Pre-reservation receipts use the same command.

## 9. Error codes (all `{"error": {"code","message","retryable","request_id"}}`)

| HTTP | code | retryable | when |
|---|---|---|---|
| 404 | `COACH_CONVERSATIONS_UNAVAILABLE` | false | flag OFF |
| 404 | `COACH_CONVERSATION_NOT_FOUND` | false | unknown/foreign/deleted id |
| 400 | `COACH_INVALID_REQUEST` | false | bad body/query |
| 400 | `COACH_INVALID_CURSOR` | false | bad/foreign/stale cursor |
| 409 | `COACH_PLAN_CONFIRMATION_OTHER_CONVERSATION` | false | confirm in the wrong chat |
| 409 | `COACH_PLAN_CONFIRMATION_STALE` | false | unchanged + deleted origin |
| 429 | `COACH_RATE_LIMITED` | true | management routes: 60/min per owner (Retry-After) |
| 503 | `COACH_CONVERSATIONS_TEMPORARILY_UNAVAILABLE` | true | storage fault |

## 10. File ownership (no concurrent same-file edits)

* **WS-A** (this branch, integrates everything): `app/blueprints/mobile_coach.py`,
  `app/services/mobile_coach.py`, `app/services/memory_manager.py`,
  `app/services/ai_pipeline.py`, `app/services/coach_memory_provenance.py`,
  `app/services/ai_consent.py`, new `app/services/coach_conversations.py`,
  new `app/services/coach_conversation_scope.py`, new
  `app/services/coach_conversation_context.py`,
  `app/services/plan_confirmation/service.py`,
  `app/services/coach_plan_tools/{clarifications,turn_effects,nutrition,executor}.py`,
  `app/services/nutrition_plan_mutation/service.py`, `app/feature_flags.py`,
  `app/config.py`, `app/blueprints/coach.py`, `app/health_boundary.py`,
  route inventories (`tests/test_mobile_auth_feature_gate.py`, Sprint 12/13
  inventories), `docs/MOBILE_COACH.md`, this contract + fixture, `CLAUDE.md`,
  new `tests/test_coach_conversations_*.py`.
* **WS-B** (delta handed to WS-A): `app/services/ai_input_budget.py`,
  `app/services/ai_coach.py`, `app/services/ai_stream.py`,
  `app/services/context_builder.py`, `app/services/coach_confirmation.py`
  (guard + binding filter via §7), `app/services/nutrition_plan_mutation/estimation.py`,
  `app/services/ai_allowances/physical.py`, `app/prompts/*`,
  `locales/{en,tr}.json`, `docs/RATE_LIMITING.md`, new
  `tests/test_coach_phase1_ws_b_*.py`. Existing tests WS-B's changes break are
  WS-B's to update; list them in the delta.
* **Mobile**: its own successor of #240; reads this file + fixture only.
* Shared test helpers (`tests/conftest.py`, `tests/*_support.py`): WS-A only;
  WS-B asks.
