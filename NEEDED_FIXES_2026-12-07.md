# FitX — Needed Fixes (Triage Report)

**Date:** 2026-12-07
**Scope:** 3 parallel read-only deep-dive audits — (1) Security vulnerabilities, (2) Correctness / data integrity, (3) Architecture / structure / reliability.
**Method:** Adversarial trace of attack surfaces and high-risk flows. Every reported finding was re-verified against the actual source (cited `file:line`), not against CLAUDE.md. The two highest-value items were manually re-confirmed by the coordinator.
**Commit reviewed:** `16cb17c` on `claude/amazing-dijkstra-by1u4p` (even with `origin/main`, 0 commits ahead — this is a full-codebase review, not a branch delta).
**Baseline:** Prior triages (`NEEDED_FIXES.md`, `NEEDED_FIXES_2026-08-02.md`, `NEEDED_FIXES_2026-08-14.md`, `TRIAGE_FINDINGS_2026-10-01.md`). All carried-forward Medium reliability items from those reports were re-verified as **genuinely fixed** at HEAD (see appendix). This report lists only **new / still-open** findings.

---

## Headline

The codebase remains **mature and defense-in-depth**. **No Critical or High-severity issues were found** by any of the three audits — consistent with every prior triage. All of the longest-standing Medium reliability items (ai_gate thread-reserve, mobile refresh lock-across-Cognito, weekly-water single-day gaming) are now confirmed resolved.

The audits surfaced **1 Medium** correctness bug (advisory-only, no data corruption), **2 Low** issues, and a durable **structural concern** (god-module growth outpacing the otherwise-healthy extraction pattern).

| # | Severity | Area | Type | Confidence |
|---|----------|------|------|------------|
| 1 | **Medium** | `ai_coach.py` coach food-fit score ignores already-logged intake | Correctness (advisory) | **Confirmed** |
| 2 | Low | `coach_context_queries.py` quest cutoff mixes UTC date with Istanbul day keys | Correctness (day-boundary) | **Confirmed** |
| 3 | Low | No structural guard forcing new `mobile_api` routes to handle their own storage faults | Reliability (defense-in-depth) | Confirmed |
| 4 | Low | God-module growth: `ai_coach.py` +39%, `social.py` +19%, `tracking.py` grew | Structure / tech-debt | Confirmed |
| 5 | Low | Repo-root clutter: stray `axisai-*/`, `qualification/`, `release/` working artifacts | Housekeeping | Confirmed |

> Security audit: **no exploitable Critical/High/Medium vulnerabilities.** Auth, ownership scoping, SSRF defense (menu fetch is textbook-strong), token HMAC signing, CSRF/CSP, S3 access control, and PII-in-logs are all implemented to a high standard with fail-closed defaults. No security fixes are recommended from this pass. The only residuals are previously-documented accepted tradeoffs (`style-src-attr 'unsafe-inline'` for dynamic width styles; `img-src data:`; JWKS forced-refresh cooldown).

---

## Finding 1 — [Medium, Confirmed] Coach food-fit score evaluates against the *whole day's* budget, ignoring logged intake

**File:** `app/services/ai_coach.py:151-172` (`_remaining_macros_for_user`), consumed at `:264-278`.

**The bug.** The function's docstring says it reads "bugünün kanonik MealLog toplamlarını" (today's canonical MealLog totals) and an `intake_unproven` fence (`:168`) returns `None` when intake can't be proven — both signalling that intake is supposed to matter. But the actual call hard-codes consumed to zero:

```python
remaining = remaining_macro_budget(
    targets, {"calories": 0, "protein": 0, "carbs": 0, "fat": 0})   # ai_coach.py:170-171
```

So `remaining` always equals the **full daily target**, regardless of what the user has already eaten today. The sibling helper `_today_nutrition_totals(user_id)` (`ai_coach.py:123-148`) already computes the real consumed totals (including the FatSecret retained-aggregate) but is **not passed here**.

**Impact.** `remaining` feeds `nutrition_pipeline.build_evaluation(..., remaining=remaining)` (`ai_coach.py:264-278`), which produces the `compatibility_score` (0–100) the coach shows when a user asks whether a food fits. Because consumed is always zero, the coach evaluates every food against the untouched daily budget: by evening, a food that would blow past the day's remaining macros still scores as "fits your remaining macros." The advice is systematically wrong the more the user has logged.

**Why Medium, not High.** This is advisory/scoring output only — no wrong value is persisted. The macros actually staged/logged into `MealLog` are correct; only the coach's fit *recommendation* is skewed. Root cause looks like the Sprint-13-PR2 refactor that extracted target-derivation into `nutrition_targets` dropped the consumed-subtraction step.

**Fix direction.** Pass the real consumed totals:

```python
remaining = remaining_macro_budget(targets, _today_nutrition_totals(user_id))
```

**Caveat for the fix.** `_today_nutrition_totals` keys on `day_key()` and its comment (`:125`) still references the legacy `utcnow %d.%m` date semantics ("Faz C tarih semantiğini tüm okuyucularda birlikte ISO/Istanbul'a taşıyacak"). Before wiring it in, confirm its day key aligns with `MealLog.tarih` (ISO `YYYY-MM-DD`, Istanbul) so the subtraction reads the same day it should. Add/extend a test asserting that a non-zero logged intake reduces the coach's reported `remaining` and lowers the compatibility score for an over-budget food.

---

## Finding 2 — [Low, Confirmed] Coach workout-history cutoff compares a UTC date against Istanbul day keys

**File:** `app/services/coach_context_queries.py:140` and `:163`.

```python
cutoff = datetime.utcnow() - timedelta(days=days)          # :140  (UTC-anchored)
...
"AND uqp.date_key >= %s ... ORDER BY uqp.date_key DESC",
(user_id, cutoff.date().isoformat()),                      # :163
```

`user_quest_progress.date_key` is an **Istanbul**-day string (from `app/timeutil`), but `cutoff.date()` is taken in **UTC**. Istanbul is UTC+3, so for roughly a 3-hour window the UTC calendar date lags the Istanbul date and the lookback's lower-bound day string can be off by one day.

**Impact.** A coach request near the lookback edge can include or drop one boundary day of `workout_logged` quest rows, so `total_workouts_completed` in the advisory AI context payload is off by the workouts on that single edge day. This is the exact CLAUDE.md hazard class ("don't derive day keys from `utcnow`"). The sibling training-plan query (`:151`) compares timestamp-to-timestamp (`created_at >= cutoff`) and is **unaffected** — only this one date-string-vs-day-key comparison is skewed.

**Fix direction.** Anchor the cutoff day in the Istanbul source, e.g. `app_date_of(cutoff)` or `app_today() - timedelta(days=days)`, so the `date_key` comparison uses an Istanbul-anchored string. Low priority (fuzzy lookback threshold feeding advisory LLM context, not a write).

---

## Finding 3 — [Low, Confirmed] No structural guard forces new `mobile_api` routes to handle their own storage faults

**File:** `app/blueprints/mobile_api.py:188-201` (`@bp.errorhandler(Exception)`).

The blueprint catch-all converts any unhandled failure on the whole `mobile_api` surface into `AUTH_TEMPORARILY_UNAVAILABLE` 503 retryable — the documented anti-pattern that makes a mobile client drop a good session on what is actually a storage/compute fault. This is the accepted architecture, and every heavily-used read route (progress, today, pump-check, profile) **does** catch its own storage fault and return a typed, non-auth-shaped 503 (verified). The 413 handler (`:175`) correctly intercepts before the catch-all.

**Residual risk is purely for the future:** nothing structurally prevents a newly-added `mobile_api` route from forgetting its own `try/except` and silently inheriting the auth-shaped 503.

**Fix direction.** Add a lightweight registration/AST test that fails if a `mobile_api` route lacks domain-fault handling (same spirit as the existing architecture gates). Not worse than documented; this is hardening, not an active bug.

---

## Finding 4 — [Low, Confirmed] God-module growth is outpacing the extraction pattern

The service-layer "canonical authority + AST-gated boundary" pattern is genuinely working (e.g. the `nutrition_targets` consolidation held — `ai_coach.py:56-58,164-170` now consumes the single authority; `plan_mutation/`, `workout_session/`, `training_*/` are cleanly factored). But the pattern extracts *new* work into clean packages while the legacy god-modules keep accreting:

| File | Lines now | Prior | Domains mixed |
|---|---|---|---|
| `app/services/ai_coach.py` | **1667** | ~1199 | **+39%** — food search, nutrition/workout totals, meal+workout staging/commit, memory, metrics, ~245-line gym-photo tool, tool dispatch, provider loops |
| `app/blueprints/social.py` | **1228** | 1033 | **+19%** — friends/chat, Feed V2, suggest (entire blueprint is 404'd in prod by the launch-social boundary → 1228 lines of fully-gated-off maintenance surface) |
| `app/blueprints/training.py` | 1012 | — | plan render, workout state, water funnel, weekly program |
| `app/services/mobile_auth.py` | 1096 | — | single domain, but very large |
| `app/blueprints/tracking.py` | 836 | 728 | grew |

`fatsecret.py` (894), `nutrition_pipeline.py` (862), `ai_nutrition.py` (801) also exceed the 800-line threshold.

**Fix direction.** No urgency, but `ai_coach.py` is the one to watch — Finding 1 (a stale value from a prior refactor hiding in a 1667-line file) is exactly the failure mode large mixed-domain modules produce. Candidate extractions: the gym-photo tool, the food-search/nutrition-totals helpers, and the staging/commit path into their own modules (following the existing `coach_plan_tools/` precedent). `social.py` being entirely gated-off makes it a low-risk extraction candidate to stop the accretion.

---

## Finding 5 — [Low, Confirmed] Repo-root clutter / stray working artifacts

Tracked at the repository root but belonging under `docs/` or gitignored: the four `axisai-*/` directories (single `.md` integration/remediation notes each), plus `qualification/` (committed `*.xml`/`*.py` test-run artifacts) and `release/`. Not dead code and not harmful — per-feature scratch artifacts polluting the top level. Pure housekeeping.

**Fix direction.** Relocate the `axisai-*` notes under `docs/` and gitignore or archive the `qualification/` run artifacts.

---

## Appendix A — Prior findings re-verified as RESOLVED at HEAD

These were open Medium/Low items in earlier triages; all confirmed genuinely fixed on this branch (not merely documented):

- **ai_gate thread-reserve breach** (longest-standing Medium) — `app/services/ai_gate.py:285-328`: `blocking_thread_ceiling` now accounts for the model-slot overage (`max(0, AI_MODEL_MAX − AI_MAX)`) and `enforce_gate_invariants` also checks the DB pool (`DB_POOL_SIZE + overflow >= WEB_THREADS`), enforced **fatally at boot**; `ThreadReserve` gauge is emitted from the flush thread. **Resolved** (Hardening PR4).
- **mobile_auth refresh holds `FOR UPDATE` across the Cognito call** (Medium) — `mobile_auth.py:546-640`: locks are taken, validated into a detached snapshot, then `db.session.rollback()` runs **before** the Cognito call, which itself runs in `blocking_concurrency_slot()` with an explicit in-transaction guard. Lock provably released before network I/O. **Resolved.**
- **weekly_water single-day gaming** (re-confirmed twice in prior triages, "never fixed") — `training.py:998`: now gates on a durable per-day claim (`WaterLog.quest_fired` conditional UPDATE), not a resettable 0→positive transition. **Resolved.**
- **OpenAI coach loop had no per-turn wall-clock budget** (Low) — `ai_coach.py:1145-1149`: `_coach_turn_deadline` / `_remaining_coach_turn_seconds` now exist. **Addressed.**

## Appendix B — Areas traced and verified clean

- **Security:** RS256 pinning + `token_use`/audience binding (`cognito_jwt.py:137-166`); mobile Bearer lifecycle with credential-epoch fence, refresh-token reuse detection, anti-resurrection tombstone (`mobile_auth.py`, `deleted_identity.py`); exact pre-auth allowlist; account-enumeration collapse; D1 consent / eligibility / Apple subscription gates all fail-closed and flag-independent for the deny decision (`account_eligibility.py`, `subscriptions.py`); no SQL injection (only constant `text()`); textbook SSRF defense in `menu_remote.py` (all-IP public check, DNS-rebind pinning, redirect re-validation, isolated subprocess); owner-bound HMAC tokens (`nutrition_native/tokens.py`); S3 key-grammar + owner scoping (`s3_helper.py`); two-layer CSRF + nonce CSP (`hooks.py`); PII masked in logs. Full IDOR sweep of `app/blueprints` — all model-by-id loads ownership-scoped.
- **Concurrency/transactions:** documented lock order (operation → user → plan rows) holds with no cycle; `plan_owner_lock`, `plan_replacement`, `workout_session` completion (session row locked before day/artifacts), checkpoint single-conditional-UPDATE replay, two-concurrent-confirm interleaving (loser replays via committed idempotency key, no double-apply); `workout_completion` single-commit atomicity; `account_deletion` one-transaction purge with no ORM tx across Cognito.
- **Idempotency/money:** AI allowance ledger reserve/finalize/expiry tri-state billing; training-allowance dispatch binding + zero-attempt settlement; meal idempotency; diary-delete commit-then-release with durable `MealPhotoCleanup`; FatSecret `provider_retention` fold is idempotent and conserves day totals exactly once.
- **Day/timezone:** no stray `date.today()` / `utcnow().strftime` / `created_at.date()` in request paths except Finding 2 and benign display uses.
- **"Latest row" selectors:** `UserSession` / `TrainingPlan` / `NutritionPlan` / `WeeklyCheckIn` consistently order `created_at DESC, id DESC` (ORM and raw SQL).
- **Migrations:** single Alembic head `ad17de1e0001` (66 revisions, one merge); table-creating migrations are reentrant (`has_table` guards); no destructive upgrade-path ALTER/DROP; expand/contract CI gate + digest pin enforced.
- **Provider/network gating:** every request-path provider call (Bedrock, OpenAI, Cognito, Apple, wearables, JWKS) is bounded by an explicit timeout and wrapped in `blocking_concurrency_slot()`; no unbounded retries on the request path. The one ungated `requests.get` (`jobs/tasks.py:97`) is a background timer-thread probe, not request-path.
- **PG concurrency test coverage:** all `tests/*_pg.py` modules appear in the `ci.yml` explicit module lists (no silent gap).

---

## Recommended order of fixes

1. **Finding 1** (coach food-fit ignores logged intake) — the only functional bug with user-facing impact; one-line call-site fix plus the date-key verification. Do this first.
2. **Finding 2** (quest cutoff day skew) — small, isolated, same hazard class the project already polices.
3. **Finding 3** (mobile_api fault-handling guard) — cheap hardening test to prevent future regressions.
4. **Findings 4 & 5** (god-module extraction, repo-root cleanup) — opportunistic tech-debt; no urgency.
