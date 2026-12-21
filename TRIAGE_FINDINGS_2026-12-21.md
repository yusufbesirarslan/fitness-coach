# FitX — Daily Triage Findings (2026-12-21)

Automated triage run. Three deep-dive passes over the codebase (~109k LOC Python,
174 service modules, 703 test modules): **security**, **correctness/logic**, and
**structure/config/operational health**. Each finding below was traced through the
real code path; the two code-level correctness items were independently re-verified
before writing this file.

## TL;DR

- **No CRITICAL/HIGH exploitable security vulnerability found.** The security posture
  is strong and layered (SSRF subprocess pinning, JWT/token_use discipline, consistent
  owner-scoping, two-layer CSRF, HMAC token design, image sanitization). Only one LOW
  log-hygiene item and one informational hardening suggestion.
- **Two real correctness bugs**, both the same class: a "latest row" selector missing
  the canonical `id` tiebreak that the rest of the codebase (and CLAUDE.md) mandates.
  One is MEDIUM (can commit the wrong staged meal/workout), one is LOW (display-only).
- **Main debt is governance/structure**, not defects: feature-flag `review_by` dates
  are broadly overdue, "TEMPORARY, remove at D1 launch" code is still resident, and a
  couple of god files buck the otherwise-clean package structure.

Nothing here is a production emergency. Recommended order: fix #1 (data integrity),
then #2, then schedule the governance sweep (#5, #6) and log-hygiene (#3).

---

## Priority 1 — Correctness bugs (fix these)

### 1. [MEDIUM] Coach confirm-commit picks "latest" PendingAction without the `id` tiebreak

**Files:** `app/services/ai_coach.py:354-357` (`_tool_confirm_and_commit_meal_log`),
`app/services/ai_coach.py:510-514` (`_tool_confirm_and_commit_workout_log`)

Both commit tools select the pending action with:

```python
.order_by(PendingAction.created_at.desc()).first()
```

with **no `id` tiebreak** — whereas the sibling cancel tool
(`ai_coach.py:575-577`) and `coach_confirmation.py` both use the documented canonical
selector `order_by(created_at.desc(), id.desc())`. CLAUDE.md pins this invariant
explicitly ("every 'latest row' selector … orders `created_at DESC, id DESC`";
guarded by `tests/test_triage_2026_10_01_fixes.py`), and every other latest-row
selector in the app (`UserSession`, `TrainingPlan`, `NutritionPlan`, `WeeklyCheckIn`)
obeys it. **Verified 2026-12-21:** confirm tools lack the tiebreak; cancel tool has it.

**Scenario:** a user has two staged `log_meal` PendingActions sharing `created_at`
(two staged across turns, restored/legacy rows, clock adjustment, or any future switch
to a SQL transaction-time default like PG `now()` where same-transaction inserts tie
routinely). On "evet", `.first()` resolves the tie nondeterministically and can commit
an **older/wrong meal's calories and macros** into the canonical `MealLog` ledger. The
asymmetry is the sharper problem: cancel targets the true latest (`id DESC`), confirm
may target a different row — so confirm and cancel can disagree about which staged
entry is "the one."

**Fix:** add `, PendingAction.id.desc()` to both `order_by` clauses, matching the
cancel tool and `coach_confirmation`. Extend the source-scan guard in
`tests/test_triage_2026_10_01_fixes.py` to cover these two selectors.

### 2. [LOW] Weight "previous entry" delta selected without an `id` tiebreak

**File:** `app/blueprints/tracking.py:161-163`

```python
previous = WeeklyLog.query.filter_by(user_id=current_user.id)\
    .order_by(WeeklyLog.created_at.desc())\
    .offset(1).first()
```

Same missing tiebreak. When two `WeeklyLog` rows tie on `created_at`, `offset(1)` can
pick the wrong "previous" row, producing a wrong gained/lost delta in the response
message. **Display-only — nothing is persisted.**

**Fix:** add `, WeeklyLog.id.desc()`.

---

## Priority 2 — Security (low, defense-in-depth)

### 3. [LOW] Full `Referer` URL logged on the CSRF Referer-only fallback

**File:** `app/hooks.py:189-191`

When `Origin` is absent, the CSRF check falls back to `Referer` and logs the full raw
value. A Referer can carry a full same-origin URL including query string.

Only LOW because: it's the weaker fallback path only (the unconditional Layer-2
synchronizer token still runs right after), and the app's own state-changing URLs
carry secrets in POST bodies, not query strings (the one query-carrying handoff,
`/coach?review=…`, uses allowlisted constants).

**Fix:** log `loggable_url(referer)` (redaction helper already exists in
`app/services/menu_fetch.py`) instead of the raw Referer, consistent with the
triage-2026-09-30 #7 "never log query/credential in URLs" rule applied elsewhere.

### 4. [INFO] Mobile API authorization is per-view, not a blanket deny-by-default

**File:** `app/mobile_auth_middleware.py` (`require_mobile_auth`), all `mobile_*.py`
blueprints.

Every `mobile_api` route relies on carrying `@require_mobile_auth`; there is no
catch-all "deny unless explicitly public." **No current gap** — every undecorated
route was enumerated and each is a legitimate pre-auth endpoint (login, refresh,
logout, register, verify, verify/resend, password forgot/reset, eligibility — all in
`_MOBILE_PREAUTH_ENDPOINTS` — plus `subscription/apple-notifications`, authenticated by
Apple JWS). But a future route added without the decorator would silently be
unauthenticated.

**Fix (hardening):** add a structural guard test asserting every `mobile_api` endpoint
is either decorated or in an explicit public allowlist (mirrors the existing AST/registry
guard style used elsewhere in this repo).

> Follow-up worth considering: the Apple-notification JWS chain validation
> (`apple_reconciliation` → `verify_and_decode_notification`) is the one
> unauthenticated-by-Bearer write path and was taken as designed, not deep-dived.

---

## Priority 3 — Structure / config / operational governance

### 5. [MEDIUM] Feature-flag `review_by` review discipline has broadly lapsed

**Files:** `app/feature_flags.py` (ROLLOUT_FLAGS), `tests/test_feature_flag_registry.py`

The registry defines a `review_by` date per flag, but the only test checks the date
**format**, never that it is in the future. As of 2026-12-21, ~20 of 28 flags are
**past** their review date with nothing surfacing it — e.g. `MOBILE_AUTH_ENABLED`
(2026-10-01), all Apple flags (2026-11-13…11-27), the AI-allowance/training-enforcement
pair, `FITX_WORKOUT_SESSIONS_ENABLED` / `AI_ADAPTIVE_PLAN_CONTEXT` /
`AI_COACH_PLAN_MUTATION_TOOLS_ENABLED` (2026-11-01), `WEEKLY_PROGRAM_UI_ENABLED`
(2026-09-01, ~3.5 months overdue). The lifecycle metadata loses meaning, and genuinely
stale flags hide among recently-landed ones.

**Fix:** add a CI/periodic check that *warns* (not fails) on overdue `review_by`, or a
scheduled job that opens a review issue; sweep the backlog and either extend
deliberately (with reason) or retire.

### 6. [MEDIUM] "TEMPORARY, remove at D1 launch" RC2 code still resident and overdue

**Files:** `app/config.py:331-357,412-426`,
`app/services/{account_eligibility,apple_subscriptions,subscriptions}.py`,
`app/feature_flags.py:237-257`

Two RC2 mechanisms CLAUDE.md marks "TEMPORARY, remove in the D1 launch commit" are
still present: `APPLE_PRERELEASE_401_FALLBACK_ENABLED` (decision=`REMOVE`,
review_by 2026-11-27, overdue) and the `APPLE_PURCHASE_QUALIFICATION_SUBJECTS` /
`APPLE_QUALIFICATION_CONTROL_SUBJECTS` named-cohort logic.

Both are default-OFF and well-guarded (deadline ≤30d, exact UUID validation, cohort ≤3,
boot-evaluated expiry), so **live risk today is low** — but they are App-Review-visible
payment-path special cases meant to be gone before launch, and leaving `REMOVE`-decision
code past its date is exactly the drift the registry exists to prevent.

**Fix:** schedule their removal now (self-contained and gated), or explicitly re-date
with a reason if launch slipped.

### 7. [MEDIUM] God files buck the otherwise-clean package structure

**Files:** `app/models.py` (2744 lines, ~30+ tables), `app/services/ai_coach.py` (1901)

A single models module is a circular-import magnet (every service imports it), a
merge-conflict hotspot, and makes the cascade-delete / `_user_child_models` invariant
easy to break silently. The rest of the architecture is cleanly decomposed into
`app/services/<domain>/` packages; `models.py` is the one place that doesn't.

**Fix (lower urgency):** split models into per-domain modules re-exported from a thin
`models/__init__.py` (keeps import paths stable; aligns with the existing AST gates).
Other large modules to watch: `coach_confirmation.py` (1405), `cli.py` (1331),
`coach_plan_tools/{executor.py (1308),grounding.py (1301)}`.

### 8. [LOW] No boot alarm when the process is accidentally in dev mode on a prod host

**File:** `app/config.py:370-372,534,551-554`

`_is_dev` silently disables `SESSION_COOKIE_SECURE`/`REMEMBER_COOKIE_SECURE` and permits
an ephemeral SECRET_KEY + SQLite fallback. There are prod-only alarms for several knobs,
but **none** fires when `_is_dev` is unexpectedly True on a host that otherwise looks
like production (a stray `FLASK_ENV=development` in a prod `.env` would quietly turn off
Secure cookies). Blast radius limited by nginx HSTS → LOW.

**Fix:** log an `error`-level line (and surface in `/health?deep=1`) when `_is_dev` is
True while production markers are present (RDS `DATABASE_URL`, or an explicit
`FITX_ENV=production`).

### 9. [LOW] nginx body limit (25m) looser than app limit (12 MiB)

**Files:** `nginx.conf:142` (`client_max_body_size 25m`) vs `app/config.py:383`
(`MAX_CONTENT_LENGTH` default 12 MiB)

nginx accepts/buffers up to 25 MB before Flask rejects anything over 12 MiB with 413.
Canonical gate (Flask) is intact; the edge just does ~2× the work the app will accept.

**Fix:** lower `client_max_body_size` to ~13–15m so the cheaper edge gate rejects first.

### 10. [LOW/INFO] Add a dependency advisory cross-check to CI

**Files:** `requirements.txt`, `.github/workflows/ci.yml`, `.github/dependabot.yml`

Supply-chain discipline is strong (fully `==`-pinned, sha256-pinned base image,
version+digest-pinned Redis, weekly Dependabot, at least one pin carries an explicit CVE
note). But `ci.yml` has **no `pip-audit`/safety step**, and pinned versions could not be
cross-checked against a live advisory DB from the triage environment. No unpinned
dependency was found; no CVE is asserted here.

**Fix:** add a `pip-audit` (or `safety`) CI step so advisories surface at PR time rather
than only via Dependabot alerts.

### 11. [INFO] Single gunicorn worker is a documented availability SPOF

**Files:** `gunicorn.conf.py` (`workers=1`, `threads=8`, `timeout=300`),
`docker-compose.yml`

One worker × 8 threads serves all traffic; heavy Coach/menu/plan calls are synchronous
and blocking. Thoroughly mitigated (ai_gate caps + boot invariant,
`blocking_concurrency_slot`, thread-reserve accounting, DB pool sized to thread count)
and explicitly documented, but it remains a hard ceiling with no horizontal redundancy
on a single EC2.

**Note — accepted risk, no code change implied.** Before raising `workers`, the
in-memory limiter/cache fallback assumptions must be removed first (the code comments
already warn). Longer term, consider moving heavy AI to the existing RQ worker/queue.

---

## Verified healthy (not re-flagged)

So coverage is legible, these were specifically traced and found sound:

- **SSRF (menu fetch):** `menu_remote.py` — strict `validate_url`, all-results-public
  `getaddrinfo`, IP-pinned adapter (no DNS-rebinding TOCTOU), per-hop redirect
  re-validation, HTTPS→HTTP downgrade block, metadata/private/reserved/NAT64/Teredo/6to4
  blocking, isolated credential-free subprocess with byte/request/redirect/time bounds,
  decompression-bomb guard.
- **JWT/auth:** RS256-only (no alg confusion), signature-before-claims, exp/iss/aud/
  token_use all checked, `REQUEST_TOKEN_USE="access"` (ID tokens rejected), leeway
  hard-pinned to 0, transient vs definitive failure distinction, Bearer as opaque hashed
  app credential with triple `sub` ownership check, single-flight JWKS refresh.
- **IDOR/ownership:** mobile services take owner from `g.mobile_user.id` only; web from
  `current_user.id`; compared pump-check sources both owner-scoped; diary items validated
  against owner-scoped parent; opaque IDs are owner-bound HMACs.
- **HMAC/crypto:** domain-separated subkeys, owner bound via MAC (never in payload),
  `compare_digest`, verify-before-parse, length-prefixed fields; Fernet S3 session tokens.
- **SQL injection:** all user-facing queries ORM/parameterized; f-string SQL only on
  constants or int-validated values.
- **Mass assignment:** profile PUT rejects any key outside `ALLOWED_FIELDS`; web profile
  refuses `username` change.
- **Concurrency/transactions:** water-funnel `quest_fired` 0→positive re-arm race closed;
  `workout_completion` lock order + locked re-check + no network in tx; `record_event`
  savepoint isolation; `complete_quest_for_user` commits even on `None` claim;
  allowance ledger NOWAIT + lock_timeout + uq arbitration; diary-delete commit-then-release
  with durable `MealPhotoCleanup` intent.
- **Nutrition/math:** `with_server_facts` NULL-vs-0 / Decimal totals per F-N2-05;
  unified macro splits + `None` (not 2000) for unconfigured target; `goal_pace` half-up;
  `_display_kcal` JS `Math.round` reproduction; idempotency keys hash canonicalized
  semantic payloads, never raw model JSON.
- **Migrations:** exactly one head (`b4e32c7d9a61`); zero destructive ops in any
  `upgrade()`; post-R6 migrations declare `expand_contract`.
- **Container/secrets/cookies/health:** non-root `appuser`, loopback-bound ports, mem
  limits, log rotation; `.env` gitignored, no hardcoded secrets, emails masked, exception
  types only at provider sites; HttpOnly+SameSite=Lax+Secure cookies, two-layer CSRF, CSP
  nonce; `/health?deep=1` loopback/CIDR-restricted and reads `status` (green-but-broken
  caught). All 89 `pg_concurrency`-marked test modules present in the explicit CI list.

---

*Generated by an automated daily triage run (3 deep-dive agents + verification).
Findings are advisory; no code was changed.*
