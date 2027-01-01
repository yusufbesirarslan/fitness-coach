# Triage Findings — 2027-01-01

Automated daily triage. Three parallel deep-dive reviews ran over the codebase
(~115K LOC, `app/`): **security vulnerabilities**, **correctness & concurrency
bugs**, and **structure / reliability / ops**. Findings below are consolidated
and prioritized. The two concrete correctness issues (C-1, C-2) were
hand-verified against the live code before inclusion.

## TL;DR

- **Security: clean.** No exploitable Critical/High/Medium vulnerability found.
  The app is unusually well-hardened (SSRF fetcher, JWT validation, S3
  owner-scoping, HMAC tokens, CSRF, webhook verification all sound). Only two
  Low defense-in-depth notes.
- **Correctness: 2 confirmed Medium bugs**, both in the **web (browser)
  `/checkin` weight path**, which was deliberately left on legacy SQL while the
  native path was hardened. Both are acknowledged as "recorded debt" in the
  code but are genuine (wrong persisted weight/targets; cross-feature DB-lock
  stalling). No novel data-corruption bug in the documented native hot paths.
- **Structure: healthy, with scale debt.** Single Alembic head, PG-concurrency
  tests all registered in CI, capacity arithmetic boot-enforced, no live
  duplicated domain authority. Main risks are unenforced manual invariants
  (H-1), invisible prod config (H-2), and god-modules (H-3).

Nothing here is an emergency. Recommend scheduling C-1/C-2 and H-1 into the
next maintenance pass.

---

## Priority fixes (actionable)

### C-1 (Medium) — Web `/checkin` holds the owner `User` row `FOR UPDATE` across a Bedrock call

**Where:** `app/blueprints/tracking.py:245-298` (keyed path) +
`app/services/weekly_checkin/queries.py:17-25` (`lock_owner`) +
`app/services/ai_coach.py` (`generate_checkin_feedback` → `_heavy_chat`, Bedrock).

**Confirmed:** In the keyed path (`Idempotency-Key` sent), `claim_submission`
takes `SELECT user.id … FOR UPDATE` and the lock is held for the request's
single transaction. The route then calls `generate_checkin_feedback(...)` (a
multi-second Bedrock round-trip) and only commits afterwards. So the owner's
`User` row stays locked across the provider network call.

**Impact:** Every other writer that takes that user's `User` row —
`ai_allowances._lock_owner`, `plan_owner_lock.lock_plan_owner`
(`FOR NO KEY UPDATE`, which conflicts), onboarding, native weight/check-in —
blocks for the full provider latency and pins a DB connection. On a single
gunicorn worker (8 threads), a few concurrent keyed check-ins can stall
unrelated per-user operations. `blocking_concurrency_slot` limits concurrency
but does **not** release the held DB lock. No deadlock (consistent User-first
order), but a real latency/capacity hazard.

**Fix:** Compute `coach_feedback` **before** `claim_submission` (move the
provider call out of the locked section), or take the idempotency claim/lock
only around the final commit, mirroring the native provider-free composition.

### C-2 (Medium) — Web `/checkin` lost update: owner not re-read under the lock

**Where:** `app/blueprints/tracking.py:254-300`; contrast
`app/services/weekly_checkin/service.py` `reload_locked_owner` (used only by the
native path, `app/services/mobile_weekly_checkin/submission.py`).

**Confirmed:** `current_user` is loaded at request start, **before**
`claim_submission` takes the lock, and the web route never calls
`reload_locked_owner`. `stage_full_checkin` → `apply_body_weight` sets
`owner.weight = weight`.

- **Keyed path:** if another check-in committed a weight change in the window
  between "current_user loaded" and "lock acquired", and this request's new
  weight *equals the stale in-memory value*, SQLAlchemy sees no attribute
  change and emits **no UPDATE** — so `User.weight` and the derived
  BMR/TDEE/`target_calories` keep the other request's value while this request
  writes a `WeeklyCheckIn` row and reports success. The canonical `UserSession`
  target then disagrees with the latest check-in row.
- **Non-keyed path** (common browser case, no `Idempotency-Key`): no owner lock
  at all; two concurrent check-ins both read the stale owner and both commit →
  classic lost update on `User.weight`.

**Impact:** Wrong persisted current weight and wrong derived calorie/macro
targets until the next check-in corrects them. Narrow (same user submitting
near-simultaneously). The native path is correct.

**Fix:** After a FRESH keyed claim, call
`weekly_checkin.reload_locked_owner(current_user._get_current_object())` and
take the owner lock on the non-keyed path; or use `flag_modified(user,
"weight")` as `complete_onboarding` already does for `goal_pace`.

### H-1 (High, structural) — Thread-reserve model has no CI gate

**Where:** `app/services/ai_gate.py`, `docs/CAPACITY.md §3`,
`tests/test_capacity_invariants.py`.

The production topology (1 worker / 8 threads, reserve ≥2 for `/health`)
depends on *every* synchronous blocking network call being wrapped in a
concurrency slot. CI verifies the *arithmetic* but **no test asserts that all
blocking network calls are slotted** — the `CAPACITY.md §3` inventory is
hand-maintained. A future `requests.*`/`urlopen`/SDK call added without a slot
would pass CI while eroding the health reserve; at 8 concurrent such requests
the container restart-loops or a healthy deploy is *false-rolled-back* (load
looks like a code fault). This is the most fragile structural assumption given
how often provider integrations land here.

**Fix:** Add an AST/source test (sibling to the existing architecture gates)
that enumerates network-call sites in `app/` and requires each to be inside a
slot or on an explicit reviewed allowlist — turning `CAPACITY.md §3` from prose
into an enforced contract.

---

## Secondary / lower priority

### C-3 (Low) — `record_legacy_weight_update` can overwrite a full check-in's weight

`app/services/weekly_checkin/service.py` (`record_legacy_weight_update`, web
`POST /update-weight`). `same_app_day_checkin` selects any row from the current
Istanbul day **with no `ORDER BY`**; with several same-day rows the DB picks an
arbitrary one, and if it's a full check-in, its `weight` is overwritten by the
weight-only update. No owner lock, so concurrent `/update-weight` + `/checkin`
race. Explicitly documented as an intentional known defect; low impact (weight
field only). Align with an `ORDER BY created_at DESC, id DESC` + owner lock if
revisited.

### C-4 (Low) — `PendingAction` "latest" selectors miss the `id` tiebreak

`app/services/ai_coach.py:394,551` order by `created_at DESC` without the
canonical `id DESC` tiebreak. **Mitigated today:** the staging path deletes the
prior pending of that `action_type` before inserting, so ≤1 row exists per
`(user, action_type)`. Worth aligning if that single-row invariant ever
changes.

### H-2 (High, ops) — Production-live configuration is invisible from the repo

`app/feature_flags.py` (27 flags, 26 default-False). `git reset --hard
origin/main` doesn't touch host `.env`, so the repo has no answer to "which flag
is on in prod?" — and those flags gate enormous subsystems (native API,
subscriptions, allowances, analytics, coach plan-mutation, workout sessions,
support, food search, eligibility). This is an incident-response/comprehension
risk. `/health?deep=1` exposes name+bool but is pull-based and internal-only.

**Fix:** Snapshot effective flag state into the build/deploy record so prod
config is reconstructable from CI/CD history, not only a live host.

### H-3 (High, maintainability) — God-modules concentrate change risk

`ai_coach.py` (1810), `coach_confirmation.py` (1624), `models.py` (2768 / 89
model classes), `cli.py` (1331), `coach_plan_tools/{executor.py 1344,
grounding.py 1301}`. `ai_coach.py` owns meal/workout staging, memory, metrics,
tool defs, prompt composition, XP, date parsing, plus legacy re-export shims
(hidden coupling via import paths + test monkeypatch surfaces). Highest
blast-radius files; the coach subsystem is where the most behaviorally
sensitive changes land.

**Fix:** Decompose `ai_coach.py` along its evident seams (staging / tools /
prompt-state / metrics); split `models.py` into domain modules re-exported from
a package. No urgency, high long-term leverage.

### M-1 (Medium, ops) — Background-maintenance liveness depends on product traffic

`app/hooks.py` (`request_runs_maintenance`), `support_inbox` retention,
`consent._retire_subject`, analytics expiry. Compliance-relevant purges run via
request-path throttles or the hourly worker tick; the worker is optional and
`/health` deliberately doesn't trigger maintenance. In a low-traffic window with
the worker down, time-bound purges (with compliance deadlines) could lag with no
alarm.

**Fix:** Alarm on maintenance-pass staleness (oldest overdue purge/erasure),
independent of worker-alive.

### M-2 (Medium, cleanup) — Large inert / retired-but-shipping surface

`launch_social.SOCIAL_AVAILABLE=False`, `workout_lifecycle_retirement`,
`legacy_web_retirement`, `ai_coach.RETIRED_COACH_TOOLS`,
`coach_capability_candidates.py` (INERT), `gamification.REWARDS_AVAILABLE=False`,
`launch_food_search`, the multi-phase `product_analytics/` + Model L stack (all
INACTIVE/CLOSED). Deliberate and well-guarded, but a large standing maintenance
and cognitive cost; every reader must separate live from inert.

**Fix:** Adopt a retirement policy — once a kill-switch has shipped `=False` for
N releases with no reactivation plan, delete the guarded code + its tests.

### M-3 (Medium, cleanup) — Dead feature flags still registered

`UIUX_TODAY_V2_ENABLED`, `UIUX_NAV_V2_ENABLED` are retired and select nothing,
yet still emit into the boot `[FLAGS]` line and `/health?deep=1` flags block —
noise on the exact surface H-2 relies on. Remove from `ROLLOUT_FLAGS` (the
`UIUX_PLAN_V2_ENABLED` retirement already set the pattern).

### M-4 (Medium, deploy) — Expand/contract + boot-fatal upgrade + code-only rollback is sharp

`app/db_init.py` (`_handle_upgrade_failure` raises unless
`FITX_DB_UPGRADE_FAIL_OPEN=1`). Model is correct (expand-only, digest-pinned
shipped migrations, verify-or-create, lock_timeout), but a boot-time migration
failure is fatal and rollback reverts *code only* — a contract migration or
model-vs-shipped drift (the Release-A2 incident) can wedge boot with no
automatic DB un-apply.

**Fix:** Keep as-is, but make the expand/contract gate and shipped-digest pins
**required** status checks on every PR, not merely CI-present.

---

## Security — defense-in-depth notes (not exploitable)

- **S-L1** — `app/models.py:298`: avatar presigned URL omits `expected_user_id`
  and uses a 6h expiry vs 1h elsewhere. Not an IDOR (`profile_picture_key` is a
  trusted DB column, avatars are intentionally cross-user), but consider 3600s
  for consistency / smaller leaked-URL window.
- **S-L2** — `app/hooks.py:181-191`: CSRF `Referer`-only fallback when `Origin`
  absent is accepted (logged). Safe in practice because Layer 2 (constant-time
  per-session synchronizer token) always runs; recorded as an acceptable
  tradeoff.
- **Residual:** the retired web **social** blueprint (`app/blueprints/social.py`)
  has cross-user `db.session.get(...)` reads that are unreachable behind
  `SOCIAL_AVAILABLE=False`. If social is ever re-enabled, re-audit
  visibility/`can_view_pump_check` on every like/comment/repost handler before
  shipping.

---

## Confirmed-sound (do not regress)

Security: JWT validation (RS256 pinned, iss/aud/token_use/exp enforced, kid only
selects a key), mobile Bearer auth, two-layer CSRF, the menu SSRF fetcher
(allowlist + DNS-rebinding-safe pinned-IP + redirect re-validation + isolated
subprocess), S3 key building (segment-equality ownership, grammar-constrained
deletes), HMAC/proof tokens (domain-separated, owner-bound via MAC, TTL),
IDOR/owner-scoping on diary/pump-comparisons/supplements, parameterized SQL, no
pickle/eval/shell-on-input, Apple webhook signature verification, coach-output
XSS sanitization + CSP nonce.

Correctness: `plan_owner_lock`, `plan_mutation/service` (idempotency arbiter,
byte-precondition undo), `ai_allowances` (guarded conditional UPDATE + CHECKs),
`workout_completion` + `workout_session` checkpoint CAS, `complete_onboarding`,
`nutrition_targets` null-vs-zero, `progress_weight_history` ISO-week bucketing,
`coach_nutrition_diary` conservative withholding, the recent coach kg/g
`_extract_grams` fix, `ai_pipeline.coach_command` fingerprint, `timeutil`
naive-UTC handling.

Structure: single Alembic head (`8cd4850fe042`, 82 revisions), all `*_pg.py`
concurrency modules registered in CI, evidence-based + boot-enforced capacity
arithmetic, correctly-layered health/deploy gate with a real Bedrock probe,
graceful Redis/worker degradation, no live duplicated domain authority,
PII-disciplined logging, fully `==`-pinned dependencies with Dependabot on the
untrusted-parser set.

---

*Generated by the daily issue-triage scheduled task (3 parallel deep-dive
review agents). Concrete correctness findings C-1/C-2 were verified against live
code; structural/ops items are judgment calls for the owner to prioritize.*
