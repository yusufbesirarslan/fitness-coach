# Fitness Coach (FitX) — Triage & Security Review

**Date:** 2026-11-30
**Branch audited:** `claude/amazing-dijkstra-31iarz` (HEAD `16cb17c`)
**Method:** Three parallel deep-dive agents doing read-only triage over the repo —
(1) security vulnerabilities, (2) correctness / races / transactions, (3) structure /
reliability / operational risk. Each verified findings against source rather than
trusting comments. The highest-impact items were then re-verified manually (listed as
*verified* below).

---

## Executive summary

**The codebase remains in very good shape.** All three reviewers independently reported
the same signal the 2026-10-01 triage did: an unusually well-hardened application with
layered, deliberate defenses and dedicated test suites on every high-risk surface.

- **No critical or high-severity _security_ vulnerabilities were found.** SSRF defenses
  (DNS-rebinding-proof pinned-IP fetch in an isolated subprocess), HMAC owner-binding
  (length-prefixed, `compare_digest`), JWT validation (RS256 pinned, `token_use`
  enforced), S3 key constraining + fail-closed image re-encode, IDOR/ownership scoping,
  and SQL parameterization are all implemented to a high standard.
- **One HIGH operational-reliability issue** was found: a synchronous provider call in
  the auth request path that is neither timeout-bounded nor concurrency-slotted, and can
  starve the single worker's thread pool during a third-party outage.
- Everything else is MEDIUM/LOW: one concurrency-slot omission (mitigated by bounded
  boto3 timeouts) and a handful of selector-tiebreak and defense-in-depth gaps.

**Also noted (not a fix):** commit `05147a0` reverted the C1 nutrition-edit foundation
and the independent strength/cardio scheduling change, but `CLAUDE.md`/`docs/` still
describe C1 nutrition edits as shipped. See "Documentation drift" at the end.

**Recommended order:** #1 (email thread-park) first — it's the only finding with a
production-availability failure mode and a false-rollback risk. Then #2 (S3 slot), then
the LOW selector-tiebreak items (#3/#4), which are one-liners that restore a
repo-documented invariant.

---

## Needed fixes (ranked)

### 1. [HIGH] Un-slotted, un-timed Resend email send parks worker threads in auth request paths
- **Files** *(verified)*:
  - `app/services/email_service.py:137` — `resend_mod.Emails.send(params)`
  - reached synchronously from `app/services/account_registration.py:290` → `:338`
    (`_send_welcome_email`, inside `POST /verify` and native verify)
  - and `app/services/account_recovery.py:306` → `:398`
    (`_send_password_changed_email`, inside `POST /reset-password` and native reset)
- **Problem:** `email_service` only sets `resend.api_key`; the Resend SDK's underlying
  `requests` call therefore has **no timeout**, and the send is **not** wrapped in
  `blocking_concurrency_slot()`. The preceding Cognito call *is* slotted, but that
  `with` block has already exited by the time the email fires (the send is called from
  the top-level flow at `account_registration.py:290`, well after the slot at `:156`).
  The `try/except Exception` around the send catches *errors* but **not a hang** — with
  `timeout=None` the thread parks on the OS socket default (minutes).
- **Failure scenario:** During a Resend outage or slowdown, every verify / password-reset
  completion parks 1 of the 8 gunicorn worker threads indefinitely. A modest burst
  exhausts the pool and starves `/health`, which the deploy gate reads — tripping a
  **false deploy-rollback** of an otherwise healthy release. This violates two CLAUDE.md
  rules at once: mandatory `blocking_concurrency_slot` for blocking provider calls, and
  the house rule that every outbound network call carries a timeout. (The log line also
  says "kuyruklandı"/"queued" though the send is synchronous — misleading during incident
  triage.)
- **Fix:** Route transactional emails through the existing `enqueue_or_run`
  (background queue, degrades to inline when no worker) **or**, at minimum, pass an
  explicit timeout to the Resend call and wrap it in `blocking_concurrency_slot()`.
  Backgrounding is preferred — a welcome / password-changed email need not block the
  HTTP response at all.

### 2. [MEDIUM] `s3_helper.upload_image` not wrapped in a concurrency slot
- **Files:** `s3_helper.py:272` (`client.put_object`), called from
  `app/blueprints/training.py:521` (pump-check photo),
  `app/blueprints/nutrition/meallog.py:146` (meal photo),
  `app/blueprints/mobile_workout_sessions.py:404` (native completion).
- **Problem:** The S3 `put_object` round-trip parks a worker thread outside any
  concurrency gate, so it is invisible to the thread-reserve arithmetic in
  `ai_gate.capacity_snapshot()`. Under photo-heavy concurrent completions several threads
  park on S3 uncounted — a real deviation from CLAUDE.md's "blocking provider call ⇒
  `blocking_concurrency_slot()` ZORUNLU".
- **Mitigation (why MEDIUM not HIGH):** the boto3 client sets bounded timeouts
  (`connect_timeout=5, read_timeout=10, max_attempts=2` → ~30s worst case, not
  unbounded), and on the pump/workout paths the upload follows an already-slotted
  Bedrock vision call.
- **Fix:** Wrap each `s3_helper.upload_image(...)` call in `blocking_concurrency_slot()`,
  releasing before the subsequent DB write (the FatSecret/Cognito pattern).

### 3. [LOW] Coach commit-side "latest pending action" selector drops the `id` tiebreak
- **Files** *(verified)*: `app/services/ai_coach.py:323-325`
  (`_tool_confirm_and_commit_meal_log`) and `app/services/ai_coach.py:472-475`
  (`_tool_confirm_and_commit_workout_log`): both select with
  `.order_by(PendingAction.created_at.desc()).first()` — **no `.id.desc()` tiebreak**.
- **Problem:** The display/validation side the user actually sees and that gates the
  confirm (`coach_confirmation.active_log_pending` / `canonical_pending_prompt`) orders
  `created_at DESC, id DESC`. Triage 2026-10-01 #3/#4 (recorded in CLAUDE.md) mandates
  `created_at DESC, id DESC` for *every* "latest row" selector;
  `test_triage_2026_10_01_fixes.py` enforces it for `UserSession`/`TrainingPlan` but does
  not cover `PendingAction`. On a `created_at` tie the propose/confirm copy and the commit
  can resolve to **different rows** → user confirms meal B, meal A is logged.
- **Reachability:** near-theoretical — `created_at` defaults to Python `utcnow()`
  (microsecond precision) and each stage is a separate Bedrock round-trip, so an actual
  tie is very unlikely. The defect is the display↔commit **divergence** from the repo's
  own invariant, not the microsecond window.
- **Fix:** Add `PendingAction.id.desc()` to both `order_by` clauses; extend the
  `test_triage_2026_10_01_fixes.py` source-scan to cover `PendingAction`.

### 4. [LOW] `get_latest_session_for_day` latest-row selector lacks `id` tiebreak
- **File:** `app/services/workout_session/queries.py:246` — orders
  `WorkoutSession.started_at.desc()` with no id tiebreak (used by the PR1 read-model to
  report today's terminal session). On a `started_at` tie between two same-day sessions it
  is nondeterministic which (completed vs abandoned) is reported.
- **Reachability:** practically unreachable (microsecond `started_at`; the
  `uq_workout_session_active_owner` partial unique index means you can't hold two active
  sessions, so same-day siblings get distinct start times). Still a deviation from the
  documented invariant.
- **Fix:** append `WorkoutSession.id.desc()`.

### 5. [LOW] OAuth state comparison is not constant-time
- **File:** `app/blueprints/wearables.py:101` — `returned != expected`.
- **Problem:** State is a single-use random CSRF value the attacker already supplies;
  timing disclosure is not practically useful. Informational / defense-in-depth only.
- **Fix:** use `secrets.compare_digest(returned, expected)` for uniformity.

### 6. [LOW] A few `generate_presigned_url` call sites omit `expected_user_id`
- **Files:** `app/services/validators.py:201`,
  `app/services/progress_physique/queries.py:192`, `app/models.py:294` (profile picture).
- **Problem:** In each case the S3 key is read from an ORM row already loaded scoped to
  the owner, so there is **no IDOR** — only the defense-in-depth ownership re-check that
  the rest of the codebase applies is absent here.
- **Fix:** pass `expected_user_id=...` on these three presign sites so the intent is
  uniform across the codebase.

---

## Verified NON-issues (ruled out on close reading — no action needed)

- **SSRF (menu/URL fetchers):** `menu_remote.py` / `menu_fetch.py` — scheme allow-list,
  userinfo/control-char rejection, full private/reserved/link-local/loopback range block,
  **pinned-IP connection adapter that re-verifies the connected peer** (defeats DNS
  rebinding), per-hop redirect re-validation, HTTPS→HTTP downgrade refusal, no cookie
  propagation, body/time/request budgets, and the fetch runs in an **isolated subprocess
  with no app/credential/DB context**. IPv6-mapped/6to4/teredo/NAT64 handled.
- **HMAC / opaque tokens:** per-class `SECRET_KEY` subkeys, length-prefixed owner binding
  (no canonicalization ambiguity), `hmac.compare_digest`, TTL + bounded future-skew,
  strict structural re-validation. A token minted for A fails for B like a forgery.
- **JWT:** RS256 pinned (no alg confusion), issuer/`token_use`/audience checks, expiry
  essential, request-path leeway pinned to 0, JWKS forced-refresh single-flight + cooldown.
- **S3 / image upload:** bucket server-chosen (never a parameter), key grammar regex +
  path-segment ownership equality, full fail-closed re-encode (pixel isolation, metadata
  strip, decompression-bomb caps, dimension/pixel limits, multi-frame refusal, output
  re-verification), global `MAX_CONTENT_LENGTH` 12 MiB.
- **SQL injection:** none. The single SQL f-string (`health_consent.py:44`) interpolates
  only a hardcoded advisory-lock function name; namespace/owner are bound parameters.
- **B2 native Coach Confirm/Cancel:** proposal-row `SELECT … FOR UPDATE`, journal-replay
  convergence on double-tap, confirm re-enters the *proposing* D1 authority (never a newer
  grant), missing/revoked grant writes nothing, idempotency keyed on the stable proposal
  `public_id`. No transaction held across a provider call.
- **AI weekly quota reserve/refund, water-quest claim, DOB-eligibility age math,
  diary photo-cleanup lifecycle:** all re-read and confirmed correct (row locks,
  single-transaction claim+award, commit-then-release with same-transaction cleanup
  intent, leap-year age math, client-supplied age rejected).
- **Alembic heads:** exactly **one real head** (`ad17de1e0001`); the apparent 3-head look
  is resolved by merge migration `f8a9b0c1d2e3`. New above-baseline table migration is
  reentrant (`has_table` guard) and declares `expand_contract="expand"`.
- **Dependencies:** `requirements.txt` fully `==`-pinned with rationale;
  `app-store-server-library==3.1.2` carries a documented CVE fix. No floating ranges.
  No raw `.env` committed (only `.env.example` / `.env.staging.example`).
- **Retired flags** (`UIUX_PLAN_V2/TODAY_V2/NAV_V2_ENABLED`,
  `MOBILE_AUTH_VALIDATION_CLOCK_SKEW_SECONDS`) are documented historical registrations /
  boot-rejected stale keys, not live dead code.

---

## Documentation drift (not a code fix, but worth a cleanup pass)

Commit `05147a0` ("revert #534 and #537") **reverted two recent feature merges** from the
live tree: the C1 nutrition-edit foundation (the whole `app/services/nutrition_plan_mutation/`
service + migration `c1a9b7e5d301`) and the independent strength/cardio scheduling change.
`CLAUDE.md` and `docs/` still describe C1 nutrition edits as shipped. Anyone navigating
from the docs to `nutrition_plan_mutation` is chasing reverted code that is not in the tree.
**Recommendation:** reconcile the CLAUDE.md C1 nutrition bullet(s) and the related
`docs/ADAPTIVE_COACH_FOUNDATION_V1.md` sections with the live tree, or re-land the feature.

---

## Suggested follow-up

- A single regression PR can close #1 (background the two transactional emails via
  `enqueue_or_run`) and #2 (slot the three `upload_image` sites) — both are
  CLAUDE.md-mandated patterns with in-repo templates to copy.
- #3/#4 are two-line selector fixes plus a source-scan test extension.
- #5/#6 are optional defense-in-depth uniformity tightenings; no security gate depends on
  them.
