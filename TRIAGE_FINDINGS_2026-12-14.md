# Triage Findings — 2026-12-14

Automated daily triage. Three parallel deep-dive agents reviewed the backend
(`/home/user/fitness-coach`) read-only across three axes: **security vulnerabilities**,
**correctness / concurrency / data-integrity bugs**, and **architecture / structure /
maintainability**.

## Bottom line

**No critical, high, or medium severity defects were found in security or correctness.**
The codebase is unusually well-hardened and heavily self-reviewed; nearly every risky
pattern probed turned out to be a documented, correctly-implemented deliberate decision
that matches what CLAUDE.md claims is enforced.

The actionable items below are **2 LOW-severity bugs** (both with concrete one-line fixes)
and a set of **LOW/MEDIUM maintainability** items. Nothing here is an incident; nothing
blocks a deploy.

| Area | Result |
|---|---|
| Security | ✅ Clean — no exploitable critical/high/medium issues |
| Correctness / concurrency | ✅ Clean — 2 LOW items (display-only impact) |
| Architecture / structure | ✅ Healthy — LOW/MEDIUM maintainability items |

---

## Actionable bugs (LOW)

### BUG-1 (LOW) — `WeeklyLog` "previous entry" selector omits canonical `id` tie-break
- **File:** `app/blueprints/tracking.py:161-163`
- **Problem:** The previous-weight selector orders by `created_at DESC` + `.offset(1)`
  only. CLAUDE.md (triage 2026-10-01 #3/#4) makes `created_at DESC, id DESC` the canonical
  "latest row" order; this one diverges.
- **Scenario:** A user logs two weights in the same second (double-submit / fast retry).
  The `.offset(1)` "previous" row becomes nondeterministic, so the weight-diff message
  ("lost/gained X kg") can compare against the wrong prior row.
- **Impact:** Display-only message; **no persisted corruption**. Not caught by the existing
  source scan (`test_triage_2026_10_01_fixes.py` only covers `UserSession`/`TrainingPlan`).
- **Fix:** Add `, WeeklyLog.id.desc()` to the `order_by` (matches every other latest-row
  selector in the repo). Optionally extend the triage source-scan test to cover `WeeklyLog`.

### BUG-2 (LOW, transient/self-correcting) — weekly rollover can briefly publish reward-inflated weekly XP to the Redis board
- **File:** `app/services/gamification.py:308-357` (`run_weekly_rollover`)
- **Problem:** For each top-3 winner, `award_xp(...)` stashes `lb_dirty` with `weekly_xp`
  *including* the just-added reward. The subsequent bulk `User.weekly_xp = 0` resets the
  column but not the stashed payload, so `after_commit._flush_lb_dirty` publishes the
  inflated weekly score. `lb_rebuild()` runs right after and overwrites it from DB (=0).
- **Scenario:** Rollover commits, Redis blips during `lb_rebuild` (error swallowed); winners
  show reward-inflated weekly XP on the weekly board until the next boot/rollover rebuild.
- **Impact:** Weekly board only; **all-time XP and the DB are correct** (DB authoritative).
  Only observable if the immediate rebuild is skipped/fails.
- **Fix (optional):** Drop winners from `lb_dirty` after the bulk reset, or don't mark dirty
  for rollover awards and rely solely on `lb_rebuild`.

---

## Maintainability / structure (LOW–MEDIUM)

These are "watch and tidy" items, not defects. The architecture discipline ("one canonical
owner per concern", AST-enforced gates, single Alembic head, full CI PG coverage) is intact
and genuinely holding.

### STRUCT-1 (MEDIUM) — Service-layer fragmentation / cognitive load
`app/services/` has 133 top-level modules + 41 sub-packages. Nutrition-plan logic alone is
spread across ~9 modules. Cohesion is high and boundaries are enforced, but "where does X
live?" is expensive.
- **Remediation:** Adopt a package-grouping convention (e.g. `services/nutrition/…`,
  `services/analytics/…`) so related owners cluster without collapsing their boundaries.

### STRUCT-2 (MEDIUM) — Giant modules
Outliers: `app/models.py` (2744 lines — all models in one file), `ai_coach.py` (1901),
`coach_confirmation.py` (1405), `app/cli.py` (1331), `coach_plan_tools/executor.py` (1308),
`coach_plan_tools/grounding.py` (1301), `app/blueprints/social.py` (1228),
`feature_flags.py` (1094).
- `models.py` is the worst for merge conflicts/navigation, and every new user-child model
  must also be hand-registered in `cli.py::_user_child_models` (cross-file invariant,
  already test-guarded by `test_cascade_delete.py`).
- **Remediation:** Split `models.py` by domain package (low-risk — cascade registration is
  test-guarded); peel cohesive helpers out of `ai_coach.py`/`executor.py`.

### STRUCT-3 (LOW–MEDIUM) — Committed work-artifacts cluttering repo root
Completed-ticket handoff/remediation artifacts live at the repo root:
`axisai-d1-migration-reconcile-01/`, `axisai-d1-r2-test-seam/`,
`axisai-mon02-be03b-r2-integration/`, `axisai-priv-app-d1-be-01/`, plus `NEEDED_FIXES.md`,
`NEEDED_FIXES_2026-08-02.md`, `NEEDED_FIXES_2026-08-14.md`, `SEC001_*.md`, `SEC005_*.md`,
`TRIAGE_FINDINGS_2026-10-01.md` (and now this file).
- **Remediation:** Move to `docs/handoff/` (or delete); keep only README/CLAUDE.md/SECURITY.md
  at root. *(Note: this very file follows the existing root convention — consider relocating
  the whole set together.)*

### STRUCT-4 (LOW) — Stale HEAD-revision claims in CLAUDE.md
Four historical bullets each name a now-superseded Alembic head (`d879a3276c53`,
`7c22e53a6fbc`, `c4f8a2d61e93`, `47742cf2ff11`). The true head is **`b4e32c7d9a61`**
(81 revisions). Each claim was correct when written, but a reader grepping for "the head"
gets five answers.
- **Remediation:** Keep per-feature migration IDs; drop the absolute "HEAD / N revisions"
  phrasing from superseded bullets, or add a single authoritative "current head" line.

### STRUCT-5 (LOW) — Feature-flag inventory accretion
`feature_flags.py` retains flags that no longer select anything (`UIUX_TODAY_V2_ENABLED`,
`UIUX_NAV_V2_ENABLED`; `UIUX_PLAN_V2_ENABLED` retired to a comment). Intentional per
CLAUDE.md, but dead registrations keep accumulating.
- **Remediation:** Define a sunset policy — remove a flag's registration in the same release
  that deletes its legacy branch, rather than leaving a historical no-op.

### STRUCT-6 (LOW) — Documentation sprawl / sync burden
`docs/` holds 311 markdown files + 9 root `.md` + a 248 KB CLAUDE.md. STRUCT-4 drift is a
symptom. No short-term action; prefer consolidating per-feature docs over adding new
top-level files.

---

## Security — minor/informational notes (not findings)

The full security surface (SSRF menu-fetch, JWT/Cognito, IDOR scoping, injection, S3 path
handling, HMAC/Fernet crypto, CSRF/CSP, image-bomb/DoS, OAuth state) was verified against
real code paths and is robustly implemented. Non-actionable notes only:

- `style-src-attr 'unsafe-inline'` (`app/hooks.py:67`) — documented accepted tradeoff for
  dynamic `style="width:…"`; narrow vector.
- Wearables OAuth `state` compared with `!=` (`app/blueprints/wearables.py:101`) rather than
  `hmac.compare_digest` — state is a server-stored CSRF random, not a secret auth token;
  timing attack not practically exploitable. Could switch for consistency.
- PII-in-logs: checked thoroughly — email/token logging consistently uses `mask_email` and
  `type(exc).__name__`; no raw secrets/PII found in logs.

---

## Validated as correct (no action)

High-risk paths traced and confirmed sound:
- **Allowance ledger** (`ai_allowances/service.py`): reserve/finalize/expire boundaries,
  EXHAUSTED commit-then-outer-rollback, tri-state billing, lock order, zero-attempt sealing.
- **`workout_completion/service.py`**: atomic claim+marker+XP+quest+session terminalization,
  `uq_workout_completion_day` arbiter, IntegrityError classification, no network in tx.
- **`challenges.record_event`**: per-challenge `begin_nested` isolation, guarded once-only
  completion UPDATE, atomic reward side-effects.
- **`gamification.award_xp`**: column-level `FOR UPDATE`, after-commit Redis publication.
- **`provider_retention.expire_due`**, **`mobile_diary_mutation.delete_entry`** (commit-then-
  release + durable cleanup intent), **`weekly_checkin/service.py`** (`reload_locked_owner`),
  **hydration**, **supplement_cabinet** (first-supplement bonus under owner lock).
- **Timezone/tie-break**: no stray `date.today()`/`utcnow().strftime`; `created_at DESC,
  id DESC` consistently applied to all genuine latest-row selectors (BUG-1 is the lone
  divergence).
- **Migration integrity**: single linear head `b4e32c7d9a61`, all 89 `*_pg.py` modules
  CI-registered, `db_init.py` symbols all present, architecture gates hold.

### Scope note
~130 service modules were not exhaustively read. `product_analytics` fence/epoch, Apple
reconciliation, `ai_stream`/`ai_recovery`, and `coach_*` lifecycle were only spot-checked.
Given the uniform care in everything read, the same quality is expected there, but those
paths were not fully traced.

---

## Suggested next step

Only BUG-1 and BUG-2 are code changes, both LOW and both with one-line fixes. BUG-1 is the
cleaner quick win (one `order_by` addition + optional test-scan extension). Everything else
is discretionary tidy-up.
