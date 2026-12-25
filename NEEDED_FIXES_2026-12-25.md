# FitX / AxisAI — Needed Fixes (Triage Report)

**Date:** 2026-12-25
**Commit reviewed:** `329b36b` on `claude/amazing-dijkstra-bx3fxh` (merge of `v12/release/1.2.0-lifecycle`, through the 1.2.0 release work: Coach nutrition context, workout-lifecycle retirement, legacy-web retirement, Coach photo-tool deletion, nutrition macro targets).
**Scope:** 3 parallel read-only deep-dive audits — (1) Security vulnerabilities, (2) Concurrency / transactions / data integrity, (3) AI-Coach / D1 consent / privacy boundary + structure.
**Method:** Adversarial trace of each attack surface and high-risk flow. Every claim was verified against actual source (cited `file:line`), not against CLAUDE.md. The two highest-value items were additionally hand-verified by the consolidating reviewer.
**Baseline:** `NEEDED_FIXES.md` (2026-07-21), `NEEDED_FIXES_2026-08-02.md`, `NEEDED_FIXES_2026-08-14.md`, `TRIAGE_FINDINGS_2026-10-01.md`.

---

## Headline

The codebase remains **mature and defense-in-depth**. **No Critical or High-severity issues were found.** All three auditors independently reached the same conclusion: the classic attack/bug classes (IDOR, JWT confusion, CSRF, SSRF, prompt injection, upload abuse, race conditions in the workout/completion and ledger layers, consent-fence bypass) have explicit, correct mitigations, and the code genuinely matches the fail-closed/egress claims in CLAUDE.md.

This run surfaced **1 Medium** (consent-shaped error envelope on infra outages), a cluster of **Low** correctness / defense-in-depth / latent-maintenance items, and informational hardening notes. Two long-standing carried-forward items are now **resolved**.

| # | Severity | Area | Finding | Confidence |
|---|----------|------|---------|------------|
| 1 | **Medium** | Consent API | Infra 503s surface to clients as `AI_CONSENT_*`-coded, "review sharing permissions" errors | Confirmed (hand-verified) |
| 2 | Low–Medium | Data integrity | Legacy `/update-weight` unlocked check-then-insert → duplicate same-day rows + lost update on `owner.weight` | Confirmed (accepted debt) |
| 3 | Low | Data integrity | Web `/checkin` does not reload owner under the lock → lost-update window on equal-to-stale weight | Confirmed (documented debt) |
| 4 | Low | Correctness / UX | Coach nutrition diary reports `unavailable` for days with >12 logged entries (fails *closed*) | Confirmed (hand-verified) |
| 5 | Low | Defense-in-depth | `replace_nutrition_plan` uses a blanket `DELETE WHERE user_id` where the Training twin deliberately deletes only locked ids | Suspected (structural) |
| 6 | Low | Latent / maintenance | Retired web `/chat` still wired + compiled, with a pace-ignorant target formula; live only if `LEGACY_WEB_AVAILABLE` is flipped | Suspected |
| 7 | Low | Correctness | `set_portion` re-locks the diary row after provider I/O without `populate_existing` (house-rule deviation) | Suspected (low conf) |
| 8 | Info | Hardening | CSP `*.googletagmanager.com` script wildcard; `style-src-attr 'unsafe-inline'`; dead `menu_fetch` `timeout`/`headers` params; `cognito_jwt` no `nbf`/`iat` | Confirmed non-exploitable |
| 9 | Low | Structure | God-modules: `ai_coach.py`, `social.py`, `tracking.py`, `coach_confirmation.py` (~61 KB) | Carried / open |

**Resolved since prior reports:** `ProxyFix` no longer trusts `X-Forwarded-Host`/`-Port` (`x_host=0, x_port=0`, `app/config.py:364`); the `weekly_water` challenge is no longer single-day gameable (durable per-day `WaterLog.quest_fired` claim via `_claim_water_funnel_for_today`, `app/blueprints/training.py:998`).

---

## 1. [Medium] Infrastructure outages surface as consent-shaped errors

**Files:** `app/blueprints/ai_consent.py:12-23` (`consent_error_response`), raisers at `app/services/ai_consent.py` (`_transaction`/`fence`/`dispatch` raise `ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503)` on `SQLAlchemyError` / non-Postgres dialect / missing app context), propagated through the Coach turn to `app/blueprints/mobile_coach.py:373-375`.

`consent_error_response` hardcodes the body for **every** `ConsentDenied`:

```python
message='AI processing is unavailable. Review sharing permissions before continuing.'
code=error.code            # AI_CONSENT_* even for a 503 infra failure
retryable=(error.status == 503)
```

A DB blip / connection reset therefore returns an `AI_CONSENT_*`-coded envelope telling the user to review their sharing permissions. This is exactly the anti-pattern this codebase fixes elsewhere (e.g. `PROGRESS_UNAVAILABLE`, `NUTRITION_TEMPORARILY_UNAVAILABLE`, `TODAY_TEMPORARILY_UNAVAILABLE` — a transient failure must not wear an auth/consent code, so a client does not drop good session/consent state). `retryable=true` is correct, so a disciplined client retries; but any client that treats `AI_CONSENT_*` as "grant is gone / re-prompt for consent / reset consent UI" will mislead the user on a transient outage.

**Fix:** Branch in `consent_error_response` on `status == 503` to emit a neutral code (e.g. `AI_TEMPORARILY_UNAVAILABLE`) and a "temporarily unavailable, try again" message, so only true 403 consent refusals carry consent wording. Keep the legacy envelope shape; change only the code + message for the infra class.

## 2. [Low–Medium] Legacy `/update-weight` can create duplicate same-day rows

**Files:** `app/services/weekly_checkin/service.py:201-222` (`record_legacy_weight_update`), route `app/blueprints/tracking.py:357`; model `app/models.py:582` (`uq_weekly_checkin_user_key` on `(user_id, idempotency_key)` only).

The path takes **no owner lock**, reads the "same app-day" check-in, then updates it or `db.session.add(WeeklyCheckIn(..., idempotency_key=NULL))`. There is **no `(user_id, day)` uniqueness**, and NULL idempotency keys are distinct in Postgres. Two concurrent `/update-weight` (or `/update-weight` + a native check-in) for the same user+day both observe "no today row" → both INSERT → two same-day rows, plus a lost update on `owner.weight`. The module docstring flags this as deliberate, carried debt — but it is a real integrity gap, not a safe design.

**Fix:** Route legacy writes through the locked `claim_submission` / `reload_locked_owner` / `commit_full_checkin` path, or add a partial unique index on `(user_id, app_day)` for weight-only rows. (Expand-only; see the migration rules in CLAUDE.md.)

## 3. [Low] Web `/checkin` lost-update window on weight

**File:** `app/services/weekly_checkin/service.py:97-109` (`reload_locked_owner`, with the documented note that the browser `/checkin` path does **not** call it to keep its SQL byte-identical).

When the submitted weight equals a stale cached value, the ORM emits no `UPDATE`, so an earlier-serialized check-in's weight silently stays current. Native/provider-free callers already `reload_locked_owner`; the web path does not. Bounded and documented, but real.

**Fix:** Call `reload_locked_owner(owner)` after `claim_submission` on the web path too (the trace is already pinned, so re-pin in the same change).

## 4. [Low] Coach nutrition diary reports "unavailable" for heavy loggers

**File:** `app/services/coach_nutrition_diary.py:31-62`. The query is capped at `_MAX_DIARY_ENTRIES + 1` rows and the availability gate requires `len(rows) == len(entries) <= _MAX_DIARY_ENTRIES`. A day with more than `_MAX_DIARY_ENTRIES` (12) meal rows can never satisfy this, so Coach is told the day is `unavailable` / totals unknown even when the user logged a complete, fully-qualified day.

This **fails closed** (privacy-correct), so it is not a security issue — but the most engaged users get the least useful Coach nutrition answers, with no signal distinguishing "withheld for privacy" from "too many entries." This is freshly shipped 1.2.0 P1 code.

**Fix:** When the row count exceeds the cap but all qualified rows are complete, aggregate `logged_totals` server-side (the completeness proof does not require per-entry emission), or raise the cap. Preserve the existing withhold-on-unqualified behavior.

## 5. [Low] `replace_nutrition_plan` blanket delete vs. the Training twin

**File:** `app/services/nutrition_plan_store.py:100`. The Training replacement (`app/services/plan_replacement.py:248-268`) deletes **only the rows observed under the lock** (`doomed = tuple(locked_ids)`) and refuses an unexpected appeared row, with an explicit comment warning against a blanket `WHERE user_id = :me` that would also delete a row committed by a non-participating writer. The nutrition path uses exactly that blanket delete.

Currently safe — the only `NutritionPlan(...)` insert site is this function and every writer takes `lock_plan_owner` first — but safety rests on an **un-enforced invariant** (every future `NutritionPlan` writer must take the owner lock). The Training side is structurally safe against a new writer; the nutrition side is not.

**Fix:** Mirror the Training pattern (delete only locked ids, refuse an unexpected appeared row) so the invariant is enforced by construction rather than by convention.

## 6. [Low] Retired web `/chat` is still wired, with a divergent target formula

**Files:** `app/blueprints/coach.py:146,148,165` (`/chat`, still decorated as a live route) computes `calculate_target(tdee, goal)` + `generate_nutrition_plan(...)` from **client-supplied** profile fields and writes a new `UserSession` — ignoring `goal_pace` / `require_target_direction`. `nutrition_day_view._read_target` reads the latest `UserSession.target_calories` as the one canonical daily target, and `account_profile.derive_targets` is documented as the single place that math should live.

Unreachable in production: `legacy_web_retirement.install` (`app/__init__.py:313-314`, `LEGACY_WEB_AVAILABLE=False`) 404s every non-`mobile_api` route. But the retirement is a runtime guard, not a blueprint unregister, so the divergent code stays compiled and would go live silently if the flag is ever flipped.

**Fix:** Delete or quarantine the dead `/chat` handler (and confirm `calculate_target` is only intended as the canonical no-pace fallback inside `derive_targets`, which is fine).

## 7. [Low] `set_portion` re-locks without `populate_existing`

**File:** `app/services/mobile_diary_mutation/service.py:172-231`. The row is locked, released via `db.session.rollback()` for provider I/O, then re-locked with `MealLog.query.filter_by(...).with_for_update()` **without** `populate_existing`. The rollback expires instances so the re-lock should refresh, which is why this is low confidence — but every other locked read that feeds a decision in the repo uses `populate_existing` as a deliberate house rule (`plan_mutation/service.py:157`, `premium.py:106`, `ai_allowances/service.py:153`).

**Fix:** Add `.populate_existing()` to match the house rule and remove the reliance on the subtler rollback-expired-then-reloaded behavior; confirm with a concurrency test.

## 8. [Info] Hardening notes (confirmed non-exploitable)

- **CSP `script-src` allows `https://*.googletagmanager.com`** (`app/hooks.py:54`). Documented accepted tradeoff; effectively delegates script-execution trust to whoever edits the GTM container. Pin to specific hosts or move GA server-side if feasible.
- **`style-src-attr 'unsafe-inline'`** (`app/hooks.py:67`) keeps a narrow CSS-attribute-injection vector open; required for dynamic `style="width:…"` bars. Acceptable.
- **Dead `timeout`/`headers` params in `menu_fetch._safe_requests_get`** (`app/services/menu_fetch.py:16-27`) are silently discarded (real bounds come from the subprocess budget — safe, but misleading). Remove or wire through.
- **`cognito_jwt` does not assert `nbf`/`iat`** (`app/services/cognito_jwt.py:136-141`). With `exp`/`iss`/`token_use`/`aud` enforced, RS256 pinned, and leeway 0, no practical impact.

## 9. [Low] Structure / tech debt (carried, open)

God-modules remain: `ai_coach.py`, `social.py`, `tracking.py`, and `coach_confirmation.py` (~61 KB). No new regressions; splitting them would reduce review surface and merge-conflict risk. Carried from prior reports.

---

## Verified solid (explicitly attacked, could not break)

- **Auth / session:** `cognito_jwt.validate_token` RS256-pinned, verifies signature + `exp` + `iss` + `token_use` + audience, all failure paths fail closed (only `jwks_unavailable` transient); forced JWKS refresh is single-flight + cooldown-gated. `auth_contract` one canonical validator, leeway pinned 0, retired skew setting rejected at boot. Web and mobile middleware fail closed on token rejection, fail open (503 + session preserved) only on transient outages. `session_store` Fernet-encrypted provider tokens; `mobile_auth` opaque family model with refresh-reuse detection + credential-epoch fencing.
- **Authorization / IDOR:** every mobile blueprint scopes through `g.mobile_user.id`; opaque row tokens are HMAC-bound to the owner **and** looked up with a `user_id` filter (ownership never depends on token secrecy). S3 presign/download/delete enforce segment-equality owner checks + a tight deletable-key grammar (no traversal). AI-Coach / MCP `user_id` is server-injected from the authenticated principal, never from the model; MCP queries fully parameterized.
- **SSRF:** `menu_remote.public_ip()` blocks private/reserved/loopback/link-local (incl. `169.254.169.254`)/multicast + IPv4-mapped/6to4/Teredo/NAT64; connection pinned to the validated literal IP with post-connect peer re-verification (defeats DNS rebinding), per-hop redirect re-validation, HTTPS-downgrade block, byte/time/redirect budgets, isolated killable subprocess with no app/credentials/DB.
- **Crypto / egress / uploads:** HKDF-derived keyring, `secrets.token_bytes`, `hmac.compare_digest` throughout; `fatsecret_egress_policy` block-only rules log the rule label only (never PII/query); `image_sanitization` does pre-decode caps + decompression-bomb handling + full re-encode (strips EXIF/ICC) + output re-verification.
- **Concurrency primitives:** owner locks are column queries under `FOR [NO KEY] UPDATE` with `populate_existing` where an entity is needed; plan replacement/mutation use the two-part freshness precondition + delete-only-locked-ids + monotonic version + byte-exact undo; `uq_workout_session_active_owner` / `uq_workout_completion_day` back the at-most-once claims; AI allowance ledger locks owner→reservation, bucket math is single conditional UPDATEs under CHECKs, replay never authorizes execution, provider I/O kept out of open transactions. Migrations are a single linear head (`8cd4850fe042`, 82 revisions), idempotent/re-runnable, expand-only with data-loss-refusing downgrades.
- **AI-Coach / consent boundary:** the model cannot reach an arbitrary mutation (keyword-only constructors, closed field table, no `**args` splat, unknown fields refused not dropped, `bool` rejected before `int`, `0`/`False` not collapsed); revoke→regrant cannot re-authorize retries (generation-stamped operation/capability scope, +1 per mutation); capabilities re-checked at execution not only publish; `CONFIRM_ALL_PLAN_MUTATIONS=True` + empty `APPROVED_VERSIONS` keep closed capabilities both unpublished and unexecutable; capability-request forgery closed (`CAPABILITY_OFFERS_OPEN=False` ⇒ no offer path, slots read as closed enums only); nutrition-diary marks are server-written only and the withholding is complete; architecture import-gate intact; degraded-turn double-apply guarded by `COACH_REPLY_INCOMPLETE` (non-retryable) + idempotent re-charge.
- **Prompt injection:** user text reaches the model only as JSON-encoded, bounded, control-char-stripped tool-result *values* labelled "data, never instructions"; diary context blocks carry tokenized slots + finite numbers only; server decisions are regex over the caller's own same-session message — no path lets user text forge a canonical server header.

---

## Recommended fix order

1. **#1** (consent-shaped infra errors) — highest user impact, small localized change with in-repo templates (`PROGRESS_UNAVAILABLE` et al.) to copy.
2. **#4** (diary heavy-logger "unavailable") — freshly shipped, degrades the best users' Coach experience; server-side aggregation is a contained fix.
3. **#2 / #3** (weekly check-in weight races) — add the partial unique index and/or route through the locked path; both have pinned traces.
4. **#5 / #6 / #7** (structural/defense-in-depth/latent) — fold into the next touch of each module.

## Suggested next-pass coverage (not deeply audited this run)

`mobile_auth.py` refresh-token family rotation (several `with_for_update` reads — worth a dedicated token-replay/rotation-race pass); the nutrition generation/preview commit path (`mobile_training_generation/store.py` — richest lock choreography); OpenAI/Bedrock streaming reply assembly (`ai_stream`, `ai_provider_call` internals beyond the admit boundary); the product-analytics subsystem (Phase 1/2, bindings).

---

*Generated by three parallel read-only deep-dive agents (security; concurrency/data-integrity; AI-consent/structure), cross-checked and with the top findings hand-verified against source. No code was modified; no app or test was run.*
