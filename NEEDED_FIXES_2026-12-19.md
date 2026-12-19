# FitX — Needed Fixes (Daily Triage Report)

**Date:** 2026-12-19
**Scope:** 3 parallel, read-only deep-dive audits — (1) Security (authN/authZ, injection, SSRF, secrets, CSRF, crypto, DoS), (2) Correctness / data-integrity / concurrency (service layer), (3) API layer & overall structure (blueprints, contracts, error handling).
**Method:** Adversarial trace of the highest-value boundaries and flows. Every finding below was verified against the source (cited `file:line`), not against CLAUDE.md. Many features sit behind default-OFF flags; that is noted where it lowers severity.
**Commit reviewed:** `b713eee` on `claude/amazing-dijkstra-kl45pu` (HEAD, 2026-12-16).
**Baseline:** Prior triage docs (`NEEDED_FIXES.md`, `NEEDED_FIXES_2026-08-02.md`, `NEEDED_FIXES_2026-08-14.md`, `TRIAGE_FINDINGS_2026-10-01.md`) and the `SEC00x` remediations were cross-checked; this report lists only **new / still-open** findings. No files were edited — this is a triage deliverable only.

## Headline

The codebase remains **mature and defense-in-depth**. **No Critical or High-severity issues were found** in any of the three audits. All three reviewers independently reported the same signal: authentication, ownership scoping, SQL parameterization, SSRF defenses, token/HMAC crypto, S3 key handling, CSRF/CSP, and the transaction/concurrency surfaces are implemented to a high standard. The findings are **2 Medium** (both reliability/cost, not confidentiality) and **4 Low** (one correctness, three hardening/consistency), plus 1 Low security item that is **not exploitable today**.

| # | Severity | Area | Type | Confidence |
|---|----------|------|------|------------|
| M1 | Medium | `/chat` & `/meal-log` free-text prompt fields have no per-field length cap | Reliability / LLM cost amplification | Confirmed |
| M2 | Medium | Mobile catch-all reports non-auth faults as `AUTH_TEMPORARILY_UNAVAILABLE` for a few unwrapped reads | Reliability / client session loss | Confirmed |
| L1 | Low | `ai_coach` confirm-and-commit tools select "latest" `PendingAction` without the `id` tiebreak | Correctness / data integrity | Confirmed |
| L2 | Low | `/api/v1` 405/400 routing errors return Werkzeug HTML, not the ADR JSON envelope | Contract consistency | Confirmed (empirically) |
| L3 | Low | `mobile_exercise_notes._ready` runs per-request schema introspection + inconsistent gate ordering | Reliability / drift | Confirmed (dark flag, no prod impact yet) |
| L4 | Low | Legacy web nutrition generate: unvalidated list shape → opaque 500 | Input validation | Confirmed |
| S1 | Low (not exploitable) | Avatar presigned URL omits `expected_user_id` | Security hardening | Confirmed |

---

## Medium

### M1 — Free-text fields reach the LLM prompt with no per-field length cap (the documented `/chat` mitigation is only half-applied)

**Where:**
- `app/blueprints/coach.py:79-83` — `/chat` validates `goal`, `gender`, `fitness_level`, `current_activity` only for *presence* (`if not data.get(field)`), then passes them into `generate_coach_reply(...)` where they are interpolated into the Sonnet prompt. Only `message` is length-gated via `MAX_QUESTION_CHARS` (`coach.py:98-102`). `weight`/`height`/`age` are coerced to `float`/`int` (safe); the four string fields are not bounded.
- `app/blueprints/nutrition/meallog.py:85` — `/meal-log` reads free-text `yemekler` and builds the LLM prompt from it (`build_meal_totals_prompt(...)`) with no length cap.

**Failure scenario:** an authenticated client sends a multi-hundred-KB `goal` (or `yemekler`) string — well under the global 12 MiB `MAX_CONTENT_LENGTH_BYTES` — which is interpolated verbatim into a Bedrock/OpenAI prompt, amplifying per-request token cost (and latency on the single-worker/8-thread web container). Rate limits bound request *count*, not per-request token *cost*.

**Why it's a real bug:** this is exactly the concern CLAUDE.md's `MAX_CONTENT_LENGTH` note and triage 2026-08-14 #2 raised — but that fix capped `/chat`'s `message` only and left the sibling free-text fields and `/meal-log` uncapped. The mitigation exists one line away; it was simply not applied to every field that reaches a prompt.

**Fix:** apply the same `MAX_QUESTION_CHARS`-style cap to every free-text field that reaches a prompt (`goal`/`gender`/`fitness_level`/`current_activity` on `/chat`; `yemekler` on `/meal-log`), rejecting over-length with 400 **before** any provider call.

### M2 — Blueprint catch-all reports unhandled faults as `AUTH_TEMPORARILY_UNAVAILABLE` for routes that don't wrap their own errors

**Where:** `app/blueprints/mobile_api.py:188-200` — `@bp.errorhandler(Exception)` rolls back and returns `AUTH_TEMPORARILY_UNAVAILABLE` / 503 / `retryable:true` for ANY uncaught exception in a `/api/v1` view.

Most routes correctly pre-empt this with capability-shaped typed 503s (nutrition closure, pump-checks, weekly check-in, today, today-guidance, profile, goal-pace, analytics — all verified). A few still fall through:
- `me()` — `mobile_api.py:231-234` (no try; `account_projection` does DB reads for onboarding state + eligibility).
- `subscription_purchase_context` / `subscription_entitlement` — `mobile_subscriptions.py:33-37,61-65`; the `_ready` wrapper (`mobile_subscriptions.py:21-30`) catches only `SubscriptionError`, so a storage/logic fault becomes auth-flavored.

**Failure scenario:** a transient or deterministic storage fault in one of these reads is reported to the client as a *retryable authentication* problem — the exact "client drops a good session / retries forever" hazard CLAUDE.md repeatedly calls out. The catch-all is an intended safety net; the gap is that per-route typed-503 coverage is excellent but not quite total.

**Fix:** give these remaining reads the same capability-shaped typed-503 wrapper the sibling routes use (e.g. `ACCOUNT_TEMPORARILY_UNAVAILABLE`, `SUBSCRIPTION_TEMPORARILY_UNAVAILABLE`), so a non-auth fault is never spoken in the auth vocabulary.

---

## Low

### L1 — `ai_coach` confirm-and-commit tools select "latest" `PendingAction` without the `id` tiebreak

**Where:** `app/services/ai_coach.py:354-357` (`_tool_confirm_and_commit_meal_log`) and `app/services/ai_coach.py:511-514` (`_tool_confirm_and_commit_workout_log`) both order by `PendingAction.created_at.desc()` only. The sibling cancel tool `_tool_cancel_pending_log` at `ai_coach.py:574-577` deliberately uses `order_by(created_at.desc(), PendingAction.id.desc())`.

**Failure scenario:** a user stages two meals (or two workouts) of the same `action_type` before confirming; if the two `PendingAction` rows share an identical `created_at`, `.first()` returns a nondeterministic row, so an "evet" confirm can commit the *older* staged item to the permanent `MealLog`/`WorkoutLog`.

**Why it's a real bug:** this is precisely the "latest-row selector missing the `id` tiebreak" defect class the project already treats as a bug — see `TRIAGE_FINDINGS_2026-10-01` #3/#4 ("every 'latest row' selector … orders `created_at DESC, id DESC`") and the fact that the adjacent cancel tool already carries the tiebreak. These two confirm paths were missed. Probability is low (microsecond-resolution `created_at` collisions are rare), but the outcome is a wrong-row commit to the permanent ledger.

**Fix:** add `, PendingAction.id.desc()` to both `order_by` clauses, matching `ai_coach.py:576`.

### L2 — `/api/v1` 405/400 routing errors return Werkzeug HTML, not the ADR JSON envelope

**Where:** verified empirically on the pinned Flask 3.1.3 — a wrong-method request to a mobile route returns the default Werkzeug `405 Method Not Allowed` HTML page, not the `{"error":{code,message,retryable,request_id}}` envelope. Routing exceptions carry no `request.blueprint`, so they bypass the blueprint handlers; app-level JSON handlers exist only for 404/413/429/500.

**Impact:** a mobile client that assumes JSON on `/api/v1` gets HTML on method misuse. Low (client-misuse path; the status code is still correct). **Fix if desired:** add a `mobile_api` `errorhandler(405)` (and `errorhandler(400)` for `BadRequest`) returning the envelope.

### L3 — `mobile_exercise_notes._ready` runs per-request schema introspection + inconsistent gate ordering

**Where:** `app/blueprints/mobile_exercise_notes.py:14-41` — when the feature flags are ON, every request runs `sa.inspect(db.engine)` + `get_columns`/`get_unique_constraints`/`get_foreign_keys`/`get_check_constraints` on `exercise_note` (multiple DB metadata round-trips per request). This is a boot-time invariant masquerading as a request-time check; costly on the single-worker/8-thread container. Flags are default-OFF (dark), so no production impact today.

Also: `@require_mobile_auth` is the *outer* decorator here (auth before gate), inconsistent with the "404-before-auth" ordering every other request-time-gated module uses (`mobile_today_guidance.py:48-50`, `mobile_analytics.py:72-74`, `mobile_analytics_preference.py:86-88`, `mobile_exercise_history.py:50-52`). Not a security bug (the gate still 404s a disabled feature), but a drift worth aligning before this flag ships.

**Fix:** move the schema-shape assertion to boot (as other modules do) and align the gate/auth decorator ordering with the 404-before-auth convention.

### L4 — Legacy web nutrition generate: unvalidated list shape → opaque 500

**Where:** `app/blueprints/nutrition/plan.py:121-133` — `proteins`/`carbs`/`fats` are read as `data.get(..., [])` with no shape check; a string value passes the `not selected_*` truthiness guard, then `selected_proteins + selected_carbs + ...` / `food_rating(...)` can `TypeError`, caught by the broad `except Exception` → generic 500 (`plan.py:154-156`). Not a crash/leak — just an opaque 500 for a malformed client.

**Fix:** validate each is a list before use → 400 `TRAINING_READ_INVALID_REQUEST`-style typed error.

---

## Security — Low, not exploitable today

### S1 — Avatar presigned URL omits `expected_user_id`

**Where:** `app/models.py:298` — `s3_helper.generate_presigned_url(self.profile_picture_key, expires_in=21600)` is the only presign call site that does NOT pass `expected_user_id`. Every other caller (`pump_checks.py:62`, `validators.py:201`, `mobile_pump_checks/service.py:438`, `progress_physique/queries.py:192`, `training.py:598`, `ai_coach.py:802`) passes it.

**Why it's not exploitable:** `profile_picture_key` is only ever written by `app/services/avatars.py:51-52` via `upload_image(prefix="avatars", user_id=user.id)`, which embeds the owner's id as path segment 1. The key on a given `User` row therefore always belongs to that row's user; there is no request-controlled path to inject an arbitrary key, so the skipped ownership check has nothing to bypass.

**Why note it:** it is a defense-in-depth inconsistency that would become a real IDOR if a future change ever let that column hold a foreign key.

**Fix:** pass `expected_user_id=self.id` for consistency with every other presign site.

---

## Verified-clean areas (evidence summary)

The following high-value surfaces were examined and found robust — no action needed:

- **SSRF** (`menu_remote.py`, `menu_fetch.py`): `validate_url` rejects non-http(s)/userinfo/non-80-443 ports/control chars; `public_ip()` excludes all private/reserved/mapped ranges; DNS-rebinding closed by `pinned_adapter` (connects to the literal resolved IP, re-checks, asserts peer == pinned); every redirect hop re-validates and blocks HTTPS→HTTP downgrade; fetch runs in a credential-free killable subprocess with byte/time budgets.
- **HMAC / signed tokens** (`nutrition_native/tokens.py`, pump-check comparisons): `hmac.compare_digest`, per-class domain separation, owner bound through the MAC (owner never in payload), length/type-checked, expiry enforced.
- **S3 keys** (`s3_helper.py`): server-selected bucket, exact path-segment ownership equality, regex-constrained deletion grammars, fail-closed `UnsafeObjectKey`.
- **Cognito JWT** (`cognito_jwt.py`): `algorithms=["RS256"]` pinned (no alg confusion), `exp`/issuer/`token_use`/audience checked, `kid` untrusted, forced JWKS refresh single-flight + cooldown.
- **Mobile auth** (`mobile_auth_middleware.py`): Bearer-only, no cookie/`current_user` fallback, request-validation `token_use=access`.
- **CSRF/CSP** (`hooks.py`): Origin/Referer + per-session synchronizer token (`secrets.compare_digest`); `mobile_api` CSRF exemption safe because it is Bearer-only; per-request CSP nonce.
- **SQL injection:** ORM throughout; `text()`/`execute()` parameterized; the only f-string-in-SQL (`db_init.py:64,81`) interpolates internal table-name constants at boot, not user input.
- **Concurrency/transactions:** `workout_completion`/`workout_session`/`ai_spend_guard`/`ai_allowances`/`meal_idempotency`/`nutrition_plan_store`/`plan_mutation` all verified — documented lock orders respected, DB-level unique-constraint / conditional-UPDATE (CAS) arbitration, idempotency durable, settlement idempotent, zero-attempt billing correct, no network inside transactions.
- **Time/timezone:** day keys from `app/timeutil` (Istanbul); `utcnow()` used only for raw timestamps, not day classification.
- **NULL-vs-0:** `nutrition_day_view` and the mobile projections consistently render unknown as `unavailable`/`null`, never `0`; retention aggregates conserved (added once).
- **No double-counting** (diary builder never summed with the MealLog ledger), **no orphaned-row writers**, **no read-failure-masked-as-empty** paths found.

## Overall structure assessment

The layering is coherent and, for a codebase this size (459 Python files, 174 services, ~50 blueprints), unusually disciplined. The `/api/v1` surface is single-sourced through one `mobile_api` blueprint (one `no-store` policy, one 413/429 handler, one error envelope, one feature-gate allow-list), and route modules are consistently *thin transports* that delegate business logic, validation, and token/HMAC identity to canonical `app/services/*` authorities enforced by AST/architecture tests. No duplicated write authority, missing-auth routes, or bug-inducing circular imports were found; all 20+ unauthenticated routes are intentionally public.

The dominant structural risk is concentration in three god-modules — `social.py` (~1228 LOC), `training.py` (~1012), `mobile_coach.py` (~944) — carried over as known tech-debt; and the systemic reliance on the auth-flavored catch-all (M2), where the per-route typed-503 discipline is excellent but not quite total. Neither blocks correctness; both are worth scheduling.

## Suggested fix order

1. **M1** — one `MAX_QUESTION_CHARS`-style cap per free-text field; small, self-contained, has an in-repo template to copy, real authenticated-user cost impact.
2. **M2** — wrap the three remaining unwrapped mobile reads (`me`, `subscription_*`) in capability-shaped typed 503s.
3. **L1** — add the `id` tiebreak to the two `ai_coach` confirm tools (one-line, matches the sibling cancel tool).
4. **L2 / L4 / S1** — contract/validation/hardening tidy-ups.
5. **L3** — move schema introspection to boot and align gate ordering before the `exercise_notes` flag ships.
