# FitX — Needed Fixes (Triage Report)

**Date:** 2026-12-04
**Scope:** 3 parallel read-only deep-dive audits — (1) Security, (2) Correctness / concurrency, (3) Reliability / architecture + frontend.
**Method:** Adversarial trace of attack surfaces and high-risk flows. Every finding below was re-verified by the lead against the actual code (cited `file:line`), not against CLAUDE.md.
**Commit reviewed:** `16cb17c` on branch `claude/amazing-dijkstra-5r7kis`.
**Codebase scale:** ~85.6k LOC of Python, 42 blueprints, 115 service modules. Runtime: single gunicorn worker + 8 threads, synchronous blocking AI/network calls.

---

## Headline

The codebase is **mature and defense-in-depth**. **No Critical or High-severity issues were found** in any of the three audits. Security posture in particular is exceptionally strong (fail-closed consent gate, best-in-class SSRF defense, constant-time owner-bound tokens, AST drift gates). The findings are **2 Medium reliability gaps**, a handful of **Low / latent** items, and some **structural tech-debt**.

| # | Severity | Area | Type | Status |
|---|----------|------|------|--------|
| M1 | **Medium** | Resend email send is not slot-gated and sets no timeout | Reliability | Confirmed |
| M2 | **Medium** | Mobile catch-all turns every bug into an auth-shaped retryable 503 | Reliability / structure | Confirmed |
| L1 | Low–Med | Latent ABBA deadlock in the gamification `{User, UserChallengeProgress}` lock graph | Correctness / concurrency | Confirmed (latent) |
| L2 | Low | `nutrition_targets` accepts non-finite (NaN/Inf) calorie targets | Correctness | Confirmed |
| L3 | Low | `challenges.record_event` drops a durable progress increment on a transient reward fault | Correctness | Confirmed |
| L4 | Low | Web login/logout Cognito calls not behind the shared concurrency slot | Reliability | Confirmed (tradeoff) |
| L5 | Low | Dev/test Fernet key derived from `SECRET_KEY` (prod-gated fallback) | Security | Confirmed (prod-gated) |
| L6 | Low | Coach `PendingAction` "latest staged" selectors lack the `id` tiebreak | Correctness | Suspected |
| S1 | Low | `style-src-attr 'unsafe-inline'` retained in CSP | Security | Confirmed (documented tradeoff) |
| S2 | Info | Web menu scan permits `http://` targets (SSRF still fully blocked) | Security | Informational |
| T1 | Low–Med | God-modules (`models.py` 2179 LOC, `ai_coach.py` 1667, …) | Structure / maintainability | Confirmed |

---

## Medium findings

### M1 — Resend email send is not slot-gated and sets no explicit timeout
**Severity:** Medium · **Confidence:** Confirmed

- **Where:** `app/services/email_service.py:135-137` — `_deliver()` calls `resend_mod.Emails.send(params)` with no timeout argument and no `blocking_concurrency_slot()`. Call sites: `app/services/account_registration.py:338` (`_send_welcome_email`, in the `/verify` success path) and `app/services/account_recovery.py:398` (`_send_password_changed_email`, in the password-reset success path).
- **Why it matters:** The send runs synchronously on the gunicorn request thread with no deadline. If Resend's endpoint accepts the connection but hangs (a provider incident), the thread parks until the OS TCP timeout (minutes). A handful of these erode the 8-thread pool → `/health` queues → the deploy health-gate can false-rollback. The surrounding `try/except` (`:138`) catches *exceptions*, not *slowness*, so it does not mitigate this. This is exactly the blocking-provider-call class the rest of the app guards against, and CLAUDE.md's own capacity rule lists "resend email" as a call that must be gated.
- **Root cause:** The email path predates / bypasses the capacity discipline applied everywhere else.
- **Suggested fix (in order of preference):**
  1. Best: enqueue the send via the existing RQ job path (`app/jobs/`) so auth responses never wait on email at all (sends are already best-effort).
  2. Otherwise: wrap the send in `blocking_concurrency_slot()` (safe to swallow `BlockingConcurrencyLimit` here since best-effort, like the Apple-revoke path) **and** set an explicit short timeout on the Resend SDK / underlying HTTP client.

### M2 — Mobile catch-all converts every unhandled exception into an auth-shaped retryable 503
**Severity:** Medium · **Confidence:** Confirmed

- **Where:** `app/blueprints/mobile_api.py:188-200` — `normalize_unhandled_mobile_failure` is a blueprint-wide `@bp.errorhandler(Exception)` that returns `AUTH_TEMPORARILY_UNAVAILABLE`, HTTP 503, `retryable=True`, and logs `category=storage` unconditionally.
- **Why it matters:** Any uncaught exception on *any* `/api/v1` route — a genuine bug in nutrition/today/progress, a new route that forgot to pre-catch its domain errors — surfaces to the client as "authentication temporarily unavailable, retry." A well-behaved client may **drop or refresh a perfectly good session** and then **retry forever** against a non-transient bug. It also mislabels every failure as `storage` in the logs, poisoning triage. The pattern is already a known pain point: CLAUDE.md records the team repeatedly patching individual routes (progress, pump-check, today) specifically to return a typed 503 *before* this handler can fire — evidence the default shape is wrong.
- **Root cause:** A single auth-flavored default error handler; correctness depends on every route's discipline to pre-catch.
- **Suggested fix:** Make the unhandled default a neutral, non-auth `INTERNAL_ERROR` (with `retryable=False`, or a clearly bounded retry), and reserve `AUTH_*` codes for the auth paths. Derive the log `category` from the exception type rather than hardcoding `storage`.

---

## Low / latent findings

### L1 — Latent same-user ABBA deadlock in the gamification lock graph
**Severity:** Low–Medium (latent; currently deadlock-free by an *undocumented, untested* invariant) · **Confidence:** Confirmed

- **Where:** `app/services/gamification.py:202-203` (`award_xp` locks `User` `FOR UPDATE`) then `:219-222` (calls `record_event(user_id, "xp_earned", …)`); `app/services/challenges.py:123-128` (UPDATE `UserChallengeProgress`, then `_try_complete` → `award_xp` → locks `User`).
- **Mechanism:** There are two lock orders over the pair `{User(u), UserChallengeProgress(u, *)}`:
  - Direct `award_xp` (e.g. from workout completion): **User → UCP(weekly_xp)**.
  - Challenge completion via `record_event` (workout_logged / pump_check_created / meal_logged / water_logged / active_day): **UCP(that_challenge) → User**.
- **Why it's currently safe:** The *only* metric emitted from inside `award_xp` is `xp_earned`, and `weekly_xp` is the only challenge on that metric. So `UCP(weekly_xp)` is always locked *after* `User`, and every other UCP row is always locked *before* `User` → globally consistent order → no cycle.
- **The hazard:** This invariant is implicit and untested. It breaks the day someone (a) adds a `record_event(...)` for a new metric *inside* `award_xp`, or (b) adds a Challenge whose metric is emitted both inside `award_xp` and by a direct caller. Then two concurrent same-user requests (realistic on 8 threads — e.g. a meal-log and a workout-complete) can deadlock on PostgreSQL.
- **Suggested fix:** Make the order explicit by construction — always lock `User` before touching any `UserChallengeProgress` in the completion/award paths (or vice-versa, consistently) — and add a source/test guard that no metric is emitted both inside and outside `award_xp`.

### L2 — `nutrition_targets` accepts non-finite calorie targets (NaN / Infinity)
**Severity:** Low · **Confidence:** Confirmed

- **Where:** `app/services/nutrition_targets.py:118-131` (`derive_daily_macro_targets`) and `:154-158` (`_to_number`).
- **Mechanism:** `calories = float(target_calories)` then `if calories <= 0: return None`. But `float('inf') <= 0` is `False` and `float('nan') <= 0` is `False`, so an infinite or NaN input passes the guard and yields `inf`/`NaN` macro grams published to clients. `remaining_macro_budget`'s `max(target - nan, 0.0)` also returns `NaN`. No `math.isfinite` check anywhere.
- **Reachability:** Only if `UserSession.target_calories` (or a consumed-macro aggregate) is non-finite — a DB numeric column normally won't store that, so this is defensive hardening, not a live bug.
- **Suggested fix:** `if not math.isfinite(calories) or calories <= 0: return None`, and treat non-finite `consumed` values as `0.0` in `_to_number`.

### L3 — `challenges.record_event` drops a durable progress increment on a transient reward fault
**Severity:** Low (degradation, not corruption) · **Confidence:** Confirmed

- **Where:** `app/services/challenges.py:113-128`. One `with db.session.begin_nested()` savepoint wraps **both** the `progress += amount` UPDATE (`:123-125`) **and** `_try_complete(...)` (`:128`), and `_try_complete` propagates its exception on any reward-step failure.
- **Mechanism:** If `_try_complete` raises (e.g. a deadlock / lock-timeout in the reward's `award_xp`/badge/notify under contention — realistic on 8 threads), the savepoint rolls back the whole block, so **this event's `+1` increment is also lost**, not just the completion. A user at `target − 1` who triggers the final event during a transient fault then needs an *extra* event to complete. The docstring says "skipped, retried next event," but the event's own contribution is discarded, not retried.
- **Suggested fix:** Split the (idempotent, cheap) increment from the completion-reward side effects into distinct savepoints, so a reward fault cannot roll back durable progress.

### L4 — Web login/logout Cognito calls are not behind the shared concurrency slot
**Severity:** Low (likely a deliberate tradeoff) · **Confidence:** Confirmed

- **Where:** `app/blueprints/auth.py:432` (`cognito_service.authenticate`), `:459` (`cognito_jwt.validate_token` → JWKS fetch), `:635` (`cognito_service.global_sign_out`) run ungated on the request thread. Mobile auth, recovery, and registration *are* gated; web login/logout are not.
- **Mitigation already present:** The Cognito boto client is bounded (connect 5s / read 10s / 2 retries ≈ 30s worst — `cognito_service.py:76-78`), JWKS fetch has `timeout=5` (`cognito_jwt.py:65`), plus per-IP (10/min) and per-username (15/15min) rate limits. Gating login on `_ai_slots` (4 permits shared with AI) would also let 4 concurrent coach streams starve logins, so the asymmetry is probably intentional.
- **Net:** Acceptable, but login-thread protection rests entirely on timeout + ratelimit rather than the reserve. Worth a conscious decision + code comment rather than silent asymmetry.

### L5 — Dev/test Fernet key derived from `SECRET_KEY`
**Severity:** Low (prod-gated) · **Confidence:** Confirmed

- **Where:** `app/services/session_store.py:67-86`. When `COGNITO_TOKEN_ENC_KEY` is unset, the Fernet key for the encrypted Cognito token store is derived as `b64(sha256(SECRET_KEY))`, collapsing two trust domains (cookie/CSRF signing key = DB-token-at-rest key).
- **Mitigation:** Guarded to dev/test only — a boot gate (`config._enforce_cognito_token_key`) plus this runtime second gate raises in non-debug/non-test. Exploitable only if a production deploy somehow runs with `debug`/`TESTING`/`FLASK_ENV=development` set — a misconfiguration.
- **Suggested fix:** Consider removing the fallback entirely and failing closed in all environments.

### L6 — Coach `PendingAction` "latest staged" selectors lack the `(created_at DESC, id DESC)` tiebreak
**Severity:** Low · **Confidence:** Suspected

- **Where:** `app/services/ai_coach.py:323-326` and `:473-476` — `PendingAction.query.filter_by(...).order_by(PendingAction.created_at.desc()).first()`.
- **Mechanism:** CLAUDE.md's Triage 2026-10-01 #3/#4 mandates the `id` tiebreak for canonical "latest row" selectors (UserSession/TrainingPlan); these coach staging selectors omit it. If two staged `PendingAction`s share a `created_at` microsecond, which one `_tool_confirm_and_commit_*` resolves is nondeterministic. In practice staging is sequential so timestamps differ → unlikely to bite.
- **Suggested fix:** Add `.order_by(PendingAction.created_at.desc(), PendingAction.id.desc())` for consistency with the canonical convention.

---

## Security tradeoffs & informational

### S1 — `style-src-attr 'unsafe-inline'` retained in CSP
`app/hooks.py:67`. Inline `style="..."` attributes are allowed (needed for dynamic progress-bar widths). The rest of CSP is tight (nonce-based script/style-elem, `script-src-attr 'none'`, `object-src 'none'`, `frame-ancestors 'none'`, pinned SRI CDN files). Leaves a narrow CSS-attribute-injection / UI-redress vector **only if** an HTML-injection foothold already exists. Already acknowledged in-code as an accepted tradeoff.

### S2 — Web menu scan permits `http://` targets (SSRF still fully blocked)
`app/services/menu_fetch.py:242-249`. HTTPS is enforced only inside a D1 consent operation; the browser `/api/proxy/scan-menu` path allows `http://`. **Not a vuln in practice** — SSRF is fully blocked regardless (public-IP-only, DNS-rebinding-safe fetcher in `menu_remote.py`), and the content is user-requested. The only consequence is that an on-path attacker could MITM attacker-chosen *public* content the user asked the server to scan. The native `/api/v1/nutrition/menu/analyze` path enforces HTTPS itself.

---

## Structural tech-debt

### T1 — God-modules
**Severity:** Low–Medium (maintainability; no functional bug)

| File | LOC | Note |
|------|-----|------|
| `app/models.py` | 2179 | All ORM models in one file — a single-file chokepoint for every schema touch |
| `app/services/ai_coach.py` | 1667 | Long-standing (carried over from prior triage #6) |
| `app/services/coach_plan_tools/grounding.py` | 1299 | |
| `app/blueprints/social.py` | 1228 | (social is launch-disabled, but the module remains) |
| `app/services/mobile_auth.py` | 1096 | |
| `app/blueprints/training.py` | 1012 | |

These concentrate change-risk and review burden. Plan an incremental split, starting with `models.py` (split by domain into a package).

---

## Verified clean (checked, not skipped — no action needed)

These high-value areas were adversarially traced and found sound:

- **AuthN/AuthZ:** `cognito_jwt.validate_token` pins `RS256` against an RSA JWKS key (no `alg=none`/HS256 confusion), checks iss/aud/token_use/exp; request auth pinned to `token_use="access"` + leeway 0 on both web and mobile via `auth_contract.py` (the old skew knob is retired *and rejected at boot*). Mobile refresh-token rotation + reuse detection + credential-epoch fencing verified. JWKS forced-refresh is single-flight + cooldown.
- **IDOR / access control:** Every record load inspected is owner-scoped. Opaque mobile tokens are owner-bound through the HMAC (owner never in the payload), domain-separated per class, `hmac.compare_digest`'d, and resolved only against the authenticated owner's own rows. Social IDOR surface is 404'd pre-auth (`SOCIAL_AVAILABLE=False`).
- **Injection:** No SQL injection (the one raw f-string in `db_init.py:50` interpolates controlled table names). **SSRF defense is best-in-class** (`menu_remote.py`: per-hop public-IP-only DNS re-resolution, pinned-IP adapter with `getpeername()` verification closing the rebinding TOCTOU, HTTPS-downgrade refusal, byte/time/hop budgets, isolated killable subprocess). S3 path-traversal blocked by strict key grammar + owner segment-equality.
- **CSRF:** Two layers (Origin/Referer + per-session synchronizer token, constant-time) on all write methods; `mobile_api` correctly exempt (Bearer). No state-mutating GET routes. Wearable OAuth callback validates `state`.
- **Consent gate (D1):** `ai_provider_call` wraps *every* physical SDK attempt in `ai_consent.dispatch`, which is fail-closed (requires PostgreSQL, owner row `FOR UPDATE`, subject match, valid non-revoked grant matching a registered immutable contract + exact recipient/model, generation fencing against revoke-during-operation).
- **DoS / input:** Global body cap 12 MiB; AI question cap 4000 chars; moderation regex is a flat alternation (no ReDoS); image sanitization enforces pixel/dimension caps *before* `load()`, refuses animation, bounded output buffer, decompression-bomb handling.
- **Money path:** `subscriptions` entitlement cannot be granted to two owners (UNIQUE + ownership check + token double-check); revocation is terminal except controlled repurchase with monotonic signed-timestamp guards; no Apple/network I/O inside a DB transaction; reconciliation lease/attempt accounting committed before I/O and generation-fenced.
- **Plan mutation / replacement / owner lock:** Consistent lock-order prefix (operation → User NO KEY UPDATE → plan rows); `populate_existing()` defeats identity-map staleness under lock; `uq_plan_mutation_user_key` is the race arbiter; no transaction held across the later provider call.
- **Workout completion / session lifecycle:** Fixed lock order; `expected_checkpoint_revision` checked under the session row lock before preflight; locked re-check on a fresh snapshot; race-loser reconciled without duplicate artifacts; heartbeat/checkpoint are single conditional CAS UPDATEs; no network in the transaction.
- **Account deletion + audit:** Tombstone + audit record + purge commit as one transaction; no lock/tx across Cognito/S3; 29-Feb edge handled.
- **AI ledger / allowances:** Idempotency-key digest with UNIQUE arbitration; replay is a no-op; expired holds consumed; caller-owned transaction for reservations.
- **AI B-rule:** Provider switch to OpenAI/light only when `tools_ran == 0`; `stop_reason=="refusal"` terminal; spend-ceiling never falls back; `record_turn` returns the rows it just created (no racy re-read); fallback turns not persisted.
- **Timezone:** `app/timeutil` is the single Istanbul day source; no `date.today()`/`created_at.date()` bypasses found in `app/` services.
- **Outbound HTTP:** All `requests`/boto3 calls carry timeouts and bounded retries (with the sole exception of the Resend path — M1).
- **Frontend:** SRI on all CDN scripts, DOMPurify on all markdown, consistent `esc()`/`escapeHTML()`, no XHR/sendBeacon CSRF bypass, no secret logging, per-request CSP nonce.
- **Logging hygiene:** Emails masked (`mask_email`), URLs query-stripped (`loggable_url`), raw exception text reduced to type-name; no raw secrets/tokens/PII.

---

## Suggested priority order

1. **M1** — Enqueue (preferred) or gate+timeout the Resend email sends. *Highest practical value: directly protects the 8-thread pool and the deploy health-gate.*
2. **M2** — Reshape the mobile catch-all so non-auth bugs don't masquerade as retryable auth outages (and fix the hardcoded log category).
3. **L1** — Make the gamification `{User, UserChallengeProgress}` lock order explicit + add a guard test (cheap insurance against a future deadlock).
4. **L3** — Separate the challenge progress increment from reward side-effects (distinct savepoints).
5. **L2** — Add `math.isfinite` guards to `nutrition_targets`.
6. **L4 / L5 / L6 / S1 / S2** — Decide/document the deliberate tradeoffs; apply the small consistency fixes (L6 tiebreak, L2 guard) opportunistically.
7. **T1** — Plan an incremental split of `models.py`.

---

*Audit performed by three independent read-only deep-dive passes; all findings re-verified against code at `file:line` by the lead before inclusion. No files were modified during this triage.*
