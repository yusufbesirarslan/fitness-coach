# Triage & Needed Fixes — 2026-12-28

**Branch:** `claude/amazing-dijkstra-yg5gof`
**Scope:** Three parallel deep-dives — (1) security vulnerabilities, (2) correctness & concurrency bugs, (3) overall structure / reliability / code quality.
**Method:** Each area was audited by reading source directly (not grep hits alone); only defects confirmed in source are listed. CLAUDE.md invariants were used to separate *documented-intentional* decisions from *actual* defects.

---

## Headline

**No Critical or High severity defects were found in any of the three areas.** This is an unusually mature, well-defended ~115k-LOC codebase: DB-level concurrency arbiters (unique constraints, conditional UPDATEs, row locks), exemplary SSRF defense, correct JWT/CSRF/owner-scoping, 0 bare `except:`, every dependency pinned, a single Alembic head, and ~21 AST architecture gates + 93 Postgres-concurrency CI modules.

The actionable work below is therefore **defense-in-depth hardening and complexity/carrying-cost reduction**, not bug-fixing. Items are ranked by value, not severity (since nothing is presently exploitable or data-corrupting on the live surface).

Severity tallies: Security — 0 Crit / 0 High / 0 Med / 1 Low / 3 Info. Correctness — 0 Crit / 0 High / 0 Med / ~2 Low (all documented-intentional). Structure — 0 High-bug; 2 Medium-maintainability, 4 Low.

---

## Recommended fixes (actionable, ranked)

### 1. Make S3 owner-check non-optional — **defense-in-depth (Low)**
- **Where:** `s3_helper.py:286` (`get_object_bytes`), `s3_helper.py:308` (`generate_presigned_url`); the one caller that omits it is `app/models.py:298` (`User.avatar_src`).
- **Problem:** `expected_user_id` defaults to `None` → the owner check is *opt-in*. Every current caller passes it **except** the avatar presign, which is safe only because it uses the record's own `profile_picture_key` (not an IDOR). But a future caller that passes a user-influenced key and forgets the parameter would silently introduce an IDOR.
- **Fix:** Pass `expected_user_id=self.id` in `User.avatar_src` for consistency; then consider making `expected_user_id` a required parameter, or add an AST/lint gate (the repo already uses these) asserting every call site supplies it. This closes the latent footgun permanently.

### 2. Reduce dark-code carrying cost — **maintainability (Medium)**
- **Where:** whole repo; `CLAUDE.md`, `feature_flags.py`, `*_retirement.py`, `app/services/product_analytics/`, `ai_consent*`, `coach_capabilities`.
- **Problem:** A large fraction of merged code is **not live** — legacy web (`LEGACY_WEB_AVAILABLE=False`), social (`SOCIAL_AVAILABLE=False`), workout lifecycle (`LIFECYCLE_ROUTES_AVAILABLE=False`), product-analytics v2 + Phase 1 + Phase 2 (INACTIVE/CLOSED), Model L (closed), expanded consent (CLOSED), coach-capability authority (default-closed), 20+ `shipped_dark` flags. Which path actually serves a request is knowable only from the ~40-paragraph CLAUDE.md. This is real bus-factor / onboarding / mutation risk: a change can look correct against the live path yet break a dark invariant (or vice-versa), and dark branches can rot (tests pass, but the branch would fail if reopened).
- **Fix:** (a) Add a machine-checked **"live surface" manifest** — one source of truth for which blueprints/routes/subsystems are actually served — because the flag registry does **not** cover the code-constant retirements. (b) Schedule outright **deletion** (not just retirement) of subsystems with no activation date. (c) Split CLAUDE.md into a short "what is live" head + archived invariant notes.

### 3. Keep the single-worker capacity ceiling under review — **reliability/scaling (Medium)**
- **Where:** `docker-compose.yml`, `app/services/ai_gate.py`; 44 `blocking_concurrency_slot` sites (Coach/menu/plan/Cognito/FatSecret/Apple).
- **Problem:** One gunicorn worker + 8 threads serving **synchronous** blocking provider round-trips. 8 slow turns fill the app, and `/health` shares the process — a single slow/stalled upstream (Bedrock/OpenAI/FatSecret/Cognito) can starve the pool. Mitigated today by concurrency gates, the boot capacity invariant (`capacity_invariants`), a thread reserve, and DB-pool sizing — but it is a hard ceiling with no horizontal headroom.
- **Fix:** Long-term, move AI turns to a worker/queue or a dedicated async tier (already the documented direction). Short-term, **verify every provider client sets an explicit socket/read timeout** so a hung upstream cannot park a thread indefinitely, and keep the capacity invariant current.

### 4. Bound (or delete) unbounded `.all()` in retired web blueprints — **latent (Low→Medium)**
- **Where:** `app/blueprints/social.py:109,820` (full per-user `Message` history, no limit), `tracking.py:184,322,607`, `profile.py:139,290`, `nutrition/meallog.py:359,524` (~116 `.all()` without `limit` repo-wide).
- **Problem:** Dead in prod today (web surface 404'd), but reachable via the opt-in `legacy_web_reopened` / `social_reopened` fixtures. If any web surface is ever reopened (a documented rollback/escape path), a chatty user would load thousands of rows into memory — an O(rows) memory/latency hazard.
- **Fix:** Add `.limit()` / keyset pagination to the per-user history reads **before** any web reopening, or delete the retired web blueprints outright (folds into fix #2).

### 5. Make the DB fail-open escape hatch loud — **auditability (Low)**
- **Where:** `app/db_init.py:87` (`FITX_DB_UPGRADE_FAIL_OPEN`).
- **Problem:** Default is correctly fail-closed. When set, it boots past a bad migration and serves traffic against a schema behind the code — exactly the failure the fail-fast prevents. It lives in host `.env` (not git), so "is it set in prod?" is not auditable from the repo.
- **Fix:** Confirm it appears in the `/health?deep=1` flags block (it is categorized `CATEGORY_ESCAPE_HATCH`), and add an explicit **boot WARN line** whenever it is active, so an accidentally-left-set hatch is loud.

### 6. Pin retirement-boundary ordering with a test — **defense-in-depth (Low)**
- **Where:** `legacy_web_retirement` / `launch_social` / `workout_lifecycle_retirement` (`*_AVAILABLE = False` code constants), request pipeline in `app/__init__.py:307-360`.
- **Problem:** The retirement design is robust (no env/request channel; reopen-fixtures are opt-in). Residual risk: a new route added **outside** `mobile_api`, or an accidental flip of a constant, re-exposes a retired surface. Correctness depends on the `before_request` boundary running *before* auth/views — currently guaranteed only by source order in `__init__.py`.
- **Fix:** Add a test asserting each retirement `before_request` is registered before auth/views, and keep the "no `/api/v1` route calls a retired command" AST gate current as routes are added.

### 7. Unify "what is live" observability — **operability (Low)**
- **Where:** `/health?deep=1`, `feature_flags.py`.
- **Problem:** The flag registry covers rollout flags but **not** the code-constant retirements (#6) or the closed/INACTIVE subsystem states — those live only in prose. No single endpoint/manifest answers "what is live right now."
- **Fix:** Extend `/health?deep=1` (or a `flask surface-inventory` CLI) to report the code-constant boundary states alongside flags. Complements #2's manifest.

---

## Accepted / not-exploitable (no change required)

- **CSRF Referer-only fallback** (`app/hooks.py:181-191`) when `Origin` is absent is weaker, but the unconditional synchronizer-token layer still blocks forgeries — accepted two-layer design.
- **CSRF expected-origin from Host header** (`app/hooks.py:170`) — not exploitable: a genuine cross-site CSRF mismatches Host vs Origin, and `ProxyFix(x_host=0)` refuses `X-Forwarded-Host`.
- **`ai_coach._extract_grams`** parses "yarım gram" as 0.5 g — harmless NL-parser edge, not a data path.

## Documented-intentional known gaps (confirmed correctly classified, not new bugs)

- `weekly_checkin/service.py:201 record_legacy_weight_update` — legacy web `/update-weight`: no owner lock + same-Istanbul-day overwrite of any row; preserved on purpose (LP16-A/B); native path uses `reload_locked_owner`.
- Web `/checkin` lost update — skips `reload_locked_owner`; equal-to-stale weight emits no UPDATE. Recorded debt, pinned to 088d04d.
- `plan_mutation` stales a linked ACTIVE workout session — deliberate (refreshing the fingerprint would make it a second session-state writer).
- Native Coach concurrent same-user turns — no idempotency/single-flight (web has none either); documented.
- Second-tab whole-plan save-vs-save race — `plan_replacement` claims no save-vs-save precondition beyond lineage/version; documented as not-claimed.
- `product_analytics/fence.py` (1047 lines, HMAC-chained journal fence) — INACTIVE/CLOSED (flag off, `BACKUP_EXPIRY=None`, `LAUNCH_BINDINGS_ENABLED=False`); cannot run in prod → not a live risk, not reviewed line-by-line.

---

## Verified secure / sound (highlights — the audit's main result)

**Security:** SSRF defense in `menu_remote.py` is exemplary — DNS-pinned literal-IP connect with post-connect `getpeername()` re-verification (no rebinding TOCTOU), public-IP checks covering IPv4-mapped / 6to4 / Teredo / NAT64 / cloud-metadata (`169.254.169.254`), per-hop redirect + HTTPS-downgrade validation, isolated credential-less subprocess. JWT (`cognito_jwt.py`) RS256-pinned with iss/aud/token_use/exp enforced. Owner-scoping confirmed across diary, pump-checks, comparisons, gallery, exercise notes/private exercises (several re-checked under `FOR UPDATE`). CSRF two-layer with Bearer blueprint correctly exempt. No user-input raw SQL; no eval/pickle/yaml/shell. Domain-separated owner-bound HMACs, constant-time compares, TTL + skew bounds. Correct cookie flags + nonce CSP. `ProxyFix(x_for=1)` makes XFF unspoofable for rate-limit keys. Wearable OAuth state session-bound.

**Concurrency/correctness:** Repo-wide lock order `generation_operation → user → training_plan` holds in all three create writers with no cycle (`FOR NO KEY UPDATE` is FK-KEY-SHARE compatible); `plan_owner_lock.py` uses a column query to dodge the stale-identity-map footgun. Idempotency is DB-constraint-arbitrated everywhere (`uq_weekly_checkin_user_key`, `uq_workout_completion_day`), never Redis/memory. `account_deletion` holds no transaction/lock across Cognito/S3 network calls; tombstone + audit + purge commit atomically. Null-vs-zero correctly separated in `nutrition_targets` (None, never 2000 kcal) and `nutrition_day_view` (EMPTY vs INVALID vs measured 0). No live `date.today()` / `created_at.date()`-as-day / `utcnow().strftime` hazards. Latest-row selectors carry an `id.desc()` tiebreak.

**Structure:** Fail-closed boot/schema/migration paths; single Alembic head (`8cd4850fe042`) with a `migration-drift` CI job and expand/contract gate; feature flags from one derived registry with a strict `0`/`1` parser read only from `current_app.config`; 0 bare `except:`, only 2 TODO/FIXME in 115k LOC; all 41 requirements `==`-pinned; all 93 PG-concurrency modules present in the CI list; no unbounded queries on the live `mobile_api` surface; no residual duplicate calorie/macro calculators.

---

*Full per-area findings (exact call sites + verified-invariant catalogs) were produced during triage; this file is the consolidated, deduplicated action list.*
