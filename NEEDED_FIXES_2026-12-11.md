# FitX — Needed Fixes (Triage Report)

**Date:** 2026-12-11
**Commit reviewed:** `13e45d1` on `claude/amazing-dijkstra-bi4xpb` (post year-end "Release A" / A2 shipped-migration integrity; `#592`/`#593` merged).
**Scope:** 3 parallel read-only deep-dive audits — (1) Security & auth/authz boundaries, (2) Concurrency / transactions / data integrity / migrations, (3) AI pipeline / rate-limit & spend / API contracts / business logic.
**Method:** Adversarial trace of each attack surface and high-risk flow. Every reported item was verified against actual source (cited `file:line`), not against CLAUDE.md/docstrings. The three highest-value items were additionally re-verified by hand before writing this report.
**Baseline:** `NEEDED_FIXES.md` (2026-07-21), `NEEDED_FIXES_2026-08-02.md`, `NEEDED_FIXES_2026-08-14.md`, `TRIAGE_FINDINGS_2026-10-01.md` (resolved by PR #374), plus the `SEC00x` remediation records. This report lists what the three audits surfaced at the current HEAD; prior carried-over items that were **not** re-verified in this run are listed separately and explicitly marked as such.

---

## Headline

The codebase remains **mature and defense-in-depth**, and this conclusion is now consistent across five successive independent triages. **No Critical or High-severity issue was found.** All three auditors independently reported that the classic attack and failure classes — IDOR/ownership scoping, JWT confusion, CSRF, SSRF, prompt injection, upload abuse, token signing, the workout/completion race surface, the AI spend/rate-limit accounting, and the restore-fence/journal machinery — already have explicit, correct mitigations in place.

This run surfaced **1 Medium** (a "never raises" guarantee that can be broken, but only once an INACTIVE, default-OFF feature is activated) and **6 Low / Informational** items (defense-in-depth consistency gaps, one latent lock-order risk, and a few dark-path/robustness asymmetries). Nothing requires urgent action. The single most valuable change is **Finding 1** — it should be fixed *before* first-party analytics is ever turned on, because it is inert today and would become a live post-commit crash the day the flag flips.

| # | Severity | Area | Type | Status |
|---|----------|------|------|--------|
| 1 | **Medium** | `product_analytics.emit_authoritative` can raise into a just-committed canonical writer (breaks its own "never raises" contract) | Reliability / correctness | **New** — inert today (flag default OFF); latent on activation |
| 2 | Low | `emit_authoritative` → analytics Medium above shares root with: challenge-row ↔ `User`-row AB-BA lock interaction, currently deadlock-free only by an emergent disjoint-metric invariant | Concurrency (latent) | **New** |
| 3 | Low | `replace_nutrition_plan` has no commit-failure rollback (its Training sibling `replace_training_plan` does) | Reliability / robustness asymmetry | **New** |
| 4 | Low | Auxiliary Coach routes (`resolve_plan_confirmation`, `_conversation_route_limit`) send `Retry-After` = full window length, not remaining time | API contract consistency | **New** |
| 5 | Low | `nutrition_goal` / `_amount` serialize `NaN`/`Infinity` instead of treating a corrupt stored value as unknown (day-view guards it; this surface doesn't) | Correctness / contract divergence | **New** |
| 6 | Low | Wearable OAuth `state` compared with `!=` instead of `secrets.compare_digest` (every other secret compare is constant-time) | Security hardening / consistency | **New** |
| 7 | Low | Streaming AI-allowance charge bills error-fallback deltas, defeating the `done`-branch "don't bill failures" guard | Billing correctness (dark path) | **New** — only when `AI_ALLOWANCE_LEDGER_ENABLED` is ON |
| — | Info | `s3_helper` default `expected_user_id=None`; `complete_workout` session-less already-terminal preflight leaves an autobegun read tx open; `executor._settle_transaction` deliberately leaves an uncommitted tx across a provider call | Hardening / documented tradeoffs | **New notes** |

---

## Findings (most severe first)

### 1. `emit_authoritative` can raise into a just-committed canonical writer — Medium (latent; default-OFF today)

- **File:** `app/services/product_analytics/emit.py:78-97`
- **Defect:** The function's docstring promises *"Post-commit, best-effort, never raises."* After the `product_analytics.enabled()` early return, three calls run **outside any try/except**: `allowlist.permitted(...)` (`:87`), `fence.capture_refusal()` (`:89`), and `_emit_model_c(...)` (`:94`) / `model_l.source_open(name)` (`:95`). `fence.capture_refusal()` performs a DB + external-journal read via `status()` (`fence.py:682-687`) and can raise (DB/session fault, `AuthorityUnavailable`). Only the `_emit_model_c` / `_emit_model_l` inner bodies wrap themselves; the dispatcher does not. *(Verified by hand against source at HEAD.)*
- **Why it is inert today:** `FITX_PRODUCT_ANALYTICS_ENABLED` defaults OFF, so `enabled()` returns at the first line and no DB work runs. This is harmless in production right now.
- **Failure scenario (once the flag is ON):** canonical writers call `emit_authoritative` *after their own commit* — e.g. `plan_mutation/service.py:386-388`, `memory_manager.py:170-171`, `plan_confirmation/service.py:231-232`, `nutrition_plan_mutation/service.py:350-351`, `mobile_weekly_checkin/submission.py:145-146`. A transient DB fault inside `capture_refusal()`/`status()` then propagates out of an **already-committed** writer, turning a successful plan mutation / check-in into a 5xx and triggering a confusing post-commit rollback attempt in the caller. The one thing the "never raises" contract exists to prevent.
- **Suggested fix:** wrap the entire body after the `enabled()` guard in `try/except Exception:` that logs and returns, matching the docstring. One-line-structural change; keep the existing inner guards.
- **Priority:** fix this *before* first-party analytics is activated, independent of the rest.

### 2. Challenge-progress ↔ `User` row AB-BA lock interaction — Low (latent, currently safe)

- **Files:** `app/services/gamification.py` (`award_xp` L202-203 locks `User` FOR UPDATE then `record_event("xp_earned")` L221; `_claim_quest` L370-394 calls `record_event(qtype)` *before* `award_xp`), `app/services/challenges.py` (`record_event` L111-133, `_try_complete` L152-159), `app/hooks.py` L344-369 (streak: `User` lock then `record_event("active_day")`), `app/services/workout_completion/service.py` L218/236/239.
- **Defect:** Row locks taken inside `begin_nested()` savepoints in `record_event` are held until the **outer** transaction commits (releasing a SAVEPOINT does not drop PG row locks). So a `User` row and `UserChallengeProgress` rows are held together for the rest of a request, and in **two different orders** depending on the path:
  - `challenge-row → User` (every `_claim_quest` / `complete_quest_for_user`, and `complete_workout`'s pump-check-created record): `record_event(metric)` locks the `weekly_*` row first, then `award_xp` locks `User`.
  - `User → challenge-row` (`award_xp`'s own `record_event("xp_earned")` → `weekly_xp`; streak hook `User` → `weekly_active`).
  This is a classic AB-BA shape, and the documented repository lock order (op → user → plan) says nothing about challenge rows.
- **Why it is safe today:** deadlock-free *only* because the metric sets are disjoint between the two orders — the "before-User" metrics (`workout_logged`/`meal_logged`/`water_logged`/`pump_check_created`) are never emitted while `User` is already held, and the "after-User" metrics (`xp_earned`, `active_day`) are never emitted before it.
- **Scenario that would break it:** any future code path that emits a "before-User" metric (e.g. `record_event("meal_logged")`) from a spot that already holds the `User` row (inside an `award_xp` caller, or a new milestone handler). Two concurrent same-user requests then deadlock on (`User`, `weekly_meals`); PostgreSQL kills one → 500.
- **Suggested fix:** document challenge-progress rows explicitly in the repository lock order (they belong *after* `User`, matching the `award_xp → xp_earned` convention), and make `_claim_quest` take the `User` lock (via `award_xp`/`lock`) **before** its first `record_event`. Add a source/test drift guard like the existing lock-order guards.

### 3. `replace_nutrition_plan` does not roll back on commit failure — Low

- **File:** `app/services/nutrition_plan_store.py:95-104` *(verified by hand)*
- **Defect:** The flow is `lock_plan_owner` → `ai_consent.fence` (wrapped in try/except: rollback) → `check(current)` (wrapped) → `NutritionPlan.query.filter_by(user_id=user_id).delete()` → `add` → `db.session.commit()`. The delete+add+commit tail is **not** wrapped, unlike the fence and check steps above it and unlike the directly analogous `plan_replacement.replace_training_plan` (L190-198), which *does* wrap its commit. If the commit raises (serialization/integrity failure — reachable under the very concurrency this module exists to serialize), the session is left in a failed state and the exception propagates uncaught; the NUTR-PR7 native callers that catch `SQLAlchemyError` then hit a poisoned session (`PendingRollbackError`) on the next statement.
- **Impact:** no data corruption (owner-scoped blanket delete + owner lock keep the replacement atomic and other owners untouched) — this is a robustness asymmetry, not a correctness break.
- **Suggested fix:** wrap the delete/add/commit in `try/except: db.session.rollback(); raise`, mirroring `plan_replacement.replace_training_plan`.

### 4. Auxiliary Coach routes send `Retry-After` = window length, not remaining time — Low

- **File:** `app/blueprints/mobile_coach.py:636` (`resolve_plan_confirmation`) and `:852` (`_conversation_route_limit`).
- **Defect:** both use `retry_after=error.limit.limit.get_expiry()`, which returns the limit's **window size** (e.g. 60 for `"20 per minute"`), not seconds until the current window rolls over. The main send route (`/coach/messages`) deliberately computes remaining time via `_seconds_left`/`_breached_wait` (L86-159) precisely to honor the F-CQA-05 / O-FSRQ-02 "never the window length" rule; these two routes don't. A client double-tapping Confirm and getting 429 is told to wait up to a full minute instead of the real ~1-2 s.
- **Impact:** over-waits (safe), but inconsistent with the rule applied everywhere else.
- **Suggested fix:** reuse `_seconds_left(limiter.limiter, [error.limit.limit], error.limit.request_args)` (as `_breached_wait` already does) for these two routes.

### 5. `nutrition_goal` / `_amount` serialize `NaN`/`Infinity` as a value instead of "unknown" — Low

- **File:** `app/services/mobile_nutrition/serialization.py:66-68` (`_amount`) and `:141-155` (`nutrition_goal`).
- **Defect:** `nutrition_goal` does `value = float(target_energy_kcal); if value <= 0: return None`. For a stored `NaN`, `NaN <= 0` is False → it returns `{"target_energy_kcal": NaN}`; same for `+Inf`. `_amount` passes `NaN`/`Inf` straight through. Flask then emits non-finite JSON tokens (invalid JSON for strict clients). The newer canonical `nutrition_day_view._read_target` (`nutrition_day_view.py:198-207`) correctly guards with `math.isfinite` and returns `INVALID`, so the two surfaces disagree on the same corrupt column.
- **Impact:** requires an already-corrupt stored value (normal writes are validated), so low likelihood — but it violates the "unknown is null, never a fabricated value" contract and can emit non-standard JSON.
- **Suggested fix:** in `nutrition_goal`/`_amount`, treat non-finite as absent (`None`), matching the day-view rule.

### 6. Wearable OAuth `state` compared with `!=` instead of constant-time — Low (hardening)

- **File:** `app/blueprints/wearables.py:101` — `if not expected or returned != expected:` *(verified by hand)*
- **Defect:** the wearable OAuth callback compares the returned `state` against the session-stored value with a plain non-constant-time `!=`. Everywhere else in the repo uses `hmac.compare_digest` / `secrets.compare_digest` for secret comparisons (CSRF token, mobile credential hashes, HMAC token verifiers).
- **Why it is not practically exploitable:** `state` is a fresh 256-bit `secrets.token_urlsafe(32)`, stored server-side in the authenticated user's session and single-use per flow. A remote timing side-channel against a high-entropy, single-use, session-bound value is not practical.
- **Suggested fix (consistency/defense-in-depth):** `secrets.compare_digest(returned, expected)`.

### 7. Streaming AI-allowance charge bills error-fallback deltas — Low (dark path only)

- **Files:** `app/services/ai_pipeline.py:376-383` (meter wrapper) with `app/services/ai_stream.py:436-444` (`_emit_text`).
- **Defect:** the meter calls `action.success()` on **any** delta carrying text ("partial delivery consumes"), but the terminal `done` frame only consumes `if not is_error_fallback` — a clear intent *not* to bill error fallbacks. However most streaming fallbacks (`_coach_tool_fallback`, budget-exhausted, etc.) are delivered through `_emit_text`, which yields `delta` chunks first, so in non-hold mode those deltas trigger `action.success()` and the allowance **is** consumed for a failed turn, defeating the `done`-branch guard. Web `/ask` refunds quota on an error fallback, so under the ledger the streaming path would bill a failure the legacy quota path refunds; and the two failure deliveries (via `_emit_text` deltas vs. a plain `done`) bill differently.
- **Why it is inert today:** active only when `AI_ALLOWANCE_LEDGER_ENABLED` is ON (dark).
- **Suggested fix:** suppress the delta `action.success()` when the streamed content is an error fallback, or defer the consume decision to the terminal `done`/`error` frame.

---

## Informational notes (accepted / documented tradeoffs — no action required)

- **`s3_helper.generate_presigned_url` / `get_object_bytes` default `expected_user_id=None`** (`s3_helper.py:286,308`): no ownership check when the arg is omitted. Every current caller was traced and passes an owner-scoped key read from the current user's own DB row (or passes `expected_user_id` explicitly), so no attacker-controlled key reaches these functions today. Hardening suggestion: make the owner-scoped argument mandatory for any future LLM/client-supplied-key path.
- **`complete_workout` preflight leaves an autobegun read tx open** (`workout_completion/service.py:145-160`): in the session-less legacy-photo already-completed path, the function returns `ALREADY_COMPLETED` with neither commit nor rollback; the SELECT's autobegun tx stays open until Flask-SQLAlchemy teardown. Commented as intentionally byte-identical legacy behavior (no write). Accepted residual; holds a connection marginally longer on that path only.
- **`coach_plan_tools.executor._settle_transaction`** (`executor.py:404-431`): deliberately rolls back only a *provably read-only* residual; if the session has pending writes it leaves the tx open and returns into a blocking provider call, on the stated principle that silently discarding another layer's pending write is worse. Correct by design under the invariant that `PlanMutationService` / nutrition mutation always commit before returning. Noted as the one place the "no DB lock across provider I/O" rule is relaxed by construction — any future writer that returns to the tool loop with uncommitted writes would hold a connection across the provider turn.

---

## Carried-over items from prior reports (NOT re-verified in this run)

These were open in earlier triages and were **not** specifically re-checked at this HEAD. They are listed for continuity; confirm against source before acting, as some may have been addressed by intervening work.

- **`ai_gate` thread-reserve breachable by ungated `_model_slots` callers** — Medium reliability, open across 2026-07-21 / 08-02 / 08-14. (Hardening PR4 added capacity invariants and wearable-call gating; verify whether this specific gap is now closed.)
- **`mobile_auth.refresh()` holds a `FOR UPDATE` row lock across a synchronous Cognito call** — Medium reliability (08-02 / 08-14). *Note:* the security audit this run read `mobile_auth.py` and reported provider I/O does not hold a DB lock/transaction — this may already be resolved; re-confirm.
- **`ProxyFix` trusts client `X-Forwarded-Host` / `-Port` that nginx never sets** — Low security (all three prior reports).
- **OpenAI non-stream coach loop has no per-turn wall-clock budget** — Low reliability (all three prior reports).
- **`weekly_water` challenge completable in a single day by toggling water count** — Low–Medium gaming/integrity. *Note:* the concurrency audit this run confirmed `hydration.claim_water_funnel_for_today` uses a durable `UPDATE … WHERE quest_fired = false` 0→positive claim immune to user-resettable counters — this appears addressed for the water funnel; re-confirm the specific challenge-metric path.
- **God-modules** (`social.py` ~1228 lines, `training.py` ~1012, `mobile_coach.py` ~944, `tracking.py` ~836) — Low structural tech debt, long-standing. `social.py` and `training.py` remain the largest multi-domain modules.

---

## Codebase structure & posture (overview)

- **Shape:** Flask application-factory (`app/__init__.py`), ~108K LOC Python. 47 blueprints (web + a native mobile API under `/api/v1` on the `mobile_api` blueprint), ~140 service modules under `app/services/`. Clear and consistently applied layering in the newer subsystems: `queries.py` (impure DB reads) → `analysis.py` / pure logic (no Flask/ORM imports, fully unit-testable) → `service.py` (the single transaction owner) → thin blueprint transports.
- **Single-writer / canonical-authority discipline:** most domains have exactly one module that owns writes (e.g. `plan_mutation/service.py`, `workout_completion/service.py`, `nutrition_plan_store.py`, `support_inbox.py`, `deletion_audit.py`), enforced by AST "architecture gate" tests that fail the build if a second writer or an illegal import appears. This is the backbone of the app's safety and is well maintained.
- **Concurrency model:** single gunicorn worker + 8 threads; PostgreSQL in prod (SQLite locally). A documented lock order (generation-op → user → plan rows; session → day → artifacts → user for completion) is implemented uniformly. Idempotency is arbitrated by DB unique constraints, not process/Redis state. Blocking provider calls (Bedrock/OpenAI/FatSecret/Cognito/S3/wearables) are wrapped in `blocking_concurrency_slot()` and kept out of DB transactions — one of the strongest invariants in the codebase.
- **Auth:** web uses Cognito JWT (RS256-pinned, `exp`/issuer/audience/`token_use` enforced, leeway 0) + session cookies + two-layer CSRF; native uses opaque Bearer sessions with reuse-detection rotation and a credential-change fence. Provider tokens are Fernet-encrypted at rest with a dedicated key.
- **Migrations:** expand/contract discipline with CI drift gates; table-creating migrations after the fresh-boot stamp are reentrant (`has_table` guards) because `prepare_release` runs `create_all()` first. Boot auto-applies pending migrations and fails closed on error; a shipped-migration integrity gate (R6) refuses byte-modified shipped migrations.
- **Feature flags:** a large amount of recently landed code ("Release A": first-party analytics phases 1/2, product-analytics v2, AWS analytics bindings, Apple dual-environment/reconciliation, AI model routing 5.5, AI allowance ledger, LAUNCH_FREE) is **source-only / INACTIVE behind default-OFF flags**. This is why Findings 1 and 7 are inert today — they live on activation paths. Treat flag-activation as the trigger for a focused re-review of exactly those paths.

### Dependencies

All dependencies are pinned to exact versions in `requirements.txt` (deliberate, documented reproducible-build policy) with Dependabot configured (`.github/dependabot.yml`) for upgrade PRs on the untrusted-input parsers (`pdfplumber`, `Pillow`). Base image is a digest-pinned `python:3.11-slim`. No manual CVE audit was performed in this run; the standing Dependabot flow plus `pip-audit`/`safety` in CI (if not already present, worth adding) is the right mechanism. `app-store-server-library` is already pinned to `3.1.2` specifically to pick up `GHSA-8f6j-263m-g72x`, which is a good signal that security advisories are being tracked.

---

## Areas independently verified solid this run (no action)

Reassurance that these were checked, not skipped:

- **Cognito JWT** (`cognito_jwt.py`): `algorithms=["RS256"]` pinned (no `alg=none`/HS confusion), `exp` essential, issuer/audience/`token_use` enforced, JWKS forced-refresh single-flight + cooldown, unverified `kid` used only for key selection.
- **Mobile session lifecycle** (`mobile_auth.py`): credential hashes compared with `hmac.compare_digest`; refresh rotation with reuse-detection + grace replay + version-predicated UPDATEs; provider I/O never holds a DB lock; ownership rechecked on every access; credential-change fence closes the login/reset race.
- **CSRF/CSP** (`hooks.py`): two-layer CSRF with constant-time token compare; `mobile_api` correctly exempt (Bearer, no cookies); nonce-based CSP, `script-src-attr 'none'`, `object-src`/`frame-ancestors`/`base-uri`/`form-action` locked, SRI-pinned external scripts, `|tojson` escaping for embedded catalogs.
- **SSRF** (`menu_remote.py`): best-in-repo — scheme/userinfo/control-char validation, DNS-resolve-then-check-**all**-IPs against a thorough `public_ip()` (private/reserved/loopback/link-local/CGNAT/6to4/teredo/NAT64/metadata), connection pinned to the resolved literal with post-connect `getpeername()` re-verification (defeats DNS rebinding), redirect re-validation + HTTPS→HTTP downgrade block, isolated subprocess with `trust_env=False`.
- **HMAC tokens** (`nutrition_native/tokens.py`, `mobile_nutrition/identity.py`, `mobile_menu.py`, `deleted_identity.py`): per-class domain separation via `SECRET_KEY` subkeys, fixed-width owner binding, length-prefixed field encoding (no length-extension/canonicalization issues), `hmac.compare_digest` throughout, expiry + future-skew checks on signed proofs.
- **S3 key handling** (`s3_helper.py`): server-selected bucket, strict key-grammar regex + segment-equality owner check on delete primitives (fail-closed), server-side `uuid4` keys, SSE-AES256.
- **IDOR / ownership scoping**: diary item endpoints authorize through the owner-scoped parent under row locks; social endpoints go through visibility/`can_view_pump_check` and receiver/owner scoping; mobile `<token>` routes re-derive owner-bound HMAC tokens over the authed user's rows.
- **Injection**: no `eval`/`exec`/`pickle`/`yaml.load`/`os.system`; `subprocess` only in `menu_remote` with fixed argv and no shell; raw SQL in `db_init.py` uses only module-constant table names; `redis.eval` calls are Lua CAS scripts.
- **Transaction/concurrency cores**: `plan_owner_lock` (`FOR NO KEY UPDATE`, column-query to avoid identity-map staleness), `plan_mutation`/`plan_replacement`/`workout_completion`/`workout_session` lock ordering and single-atomic-UPDATE claims, `challenges.record_event` nested-savepoint isolation + exactly-once guarded completion, `ai_allowances` reserve/finalize/expire math and lock discipline, the restore `fence`/`completion_fence` write-external-first + HMAC-chain + epoch/watermark/deny-wins semantics, and `mobile_diary_mutation`'s delete-row-then-release-S3 ordering — all confirmed correct.
- **AI pipeline**: the B-rule (no provider fallback after a committed plan tool/proposal) holds on blocking, streaming, and exception paths; F-RB-06 429-vs-503 classification correct; coach-turn-reserve arithmetic and own-window `Retry-After` correct on the main send route; quota reserve/refund ordering cannot double-refund; `derive_daily_macro_targets` never fabricates a 2000-kcal target; `nutrition_day_view` reads the ledger only (no diary double-count); provider exception text never reaches clients.

---

*Report produced by three parallel read-only deep-dive audits; nothing in the repository was modified. Findings 1, 3, and 6 were additionally re-verified by hand against source at `13e45d1`.*
