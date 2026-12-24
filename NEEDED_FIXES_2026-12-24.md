# FitX / AxisAI — Needed Fixes (Triage Report)

**Date:** 2026-12-24
**Commit reviewed:** `329b36b` (branch `claude/amazing-dijkstra-js9u1x`, == merge of `#654` v12/release/1.2.0-lifecycle)
**Method:** Three parallel read-only deep-dive agents, each over a disjoint surface — (1) HTTP boundary & auth/security, (2) data integrity / concurrency / money state machines, (3) AI/coach pipeline / nutrition / third-party egress / logging & privacy. Every claim was verified against the code at `file:line`, **not** against `CLAUDE.md` (which is ~270 KB and treated as hints only). The two most actionable items were additionally re-verified by hand.

---

## Headline

The codebase remains **mature and defense-in-depth**, consistent with every prior triage (`NEEDED_FIXES.md` 2026-07-21, `TRIAGE_FINDINGS_2026-10-01.md`). All three independent reviewers reported the same signal: an unusually well-hardened application.

- **No Critical and no High-severity issues were found in any of the three areas.**
- Confirmed findings are **Low / defense-in-depth / correctness-nuance**, plus a few informational notes and two UNCONFIRMED items flagged for completeness.
- Much of the money/subscription machinery is additionally **flag-gated OFF/dark** in production, lowering live severity further.

| # | Severity | Area | Type | Confidence |
|---|----------|------|------|------------|
| 1 | Low | Coach food reply shows an absent macro as measured `0 g` (`ai_coach.py`) | Correctness nuance | Confirmed |
| 2 | Low | nginx security headers dropped on the `/fatsecret` 404 location; comment's invariant now false (`nginx.conf`) | Security hardening | Confirmed |
| 3 | Low | Transport headers (`nosniff`, `Referrer-Policy`, HSTS, X-Frame) have no in-app backstop — edge-only | Security hardening | Confirmed |
| 4 | Low | FatSecret-returned `food_name` written to CloudWatch log (vs stated 24h provider-content treatment) | Privacy consistency | Confirmed |
| 5 | Low | `validate_full_name` permits HTML metacharacters in a stored/reflected field | Latent / XSS | UNCONFIRMED |
| 6 | Low | Read-only allowance/entitlement endpoints hold `FOR UPDATE` on the caller's `user` row until teardown | Reliability (self-contention) | Confirmed (flag OFF) |
| 7 | Info | `moderate_reply` is a no-op — free-form Coach advice has no output content filter | Product decision | Confirmed |
| 8 | Info | Vestigial `FRIEND_DATA` fence + prompt line reference a block no longer emitted | Dead code | Confirmed |
| 9 | Info | `record_dispatch_attempt` commits a standalone evidence tx mid-dispatch | (Correct by design) | Confirmed |
| 10 | Low | `verify_purchase` outer handler catches only `SQLAlchemyError` | Robustness | UNCONFIRMED |

---

## Findings

### 1. LOW (confirmed) — Coach food reply publishes an unknown macro as measured `0 g`
**`app/services/ai_coach.py:255-258`** (staging preview, `_tool_fetch_nutrition_and_stage_log`) and **`:378-381`** (commit path).

`round(float(per_100g.get("protein") or 0) * scale, 1)` folds a missing/`None` macro to `0`, so a staged food whose protein/carb/fat the source did not supply is shown to the user as **"0 g"** rather than unknown. The `or 0` is deliberate (the comment at `:252-253` adds it to avoid `float(None)` → `TypeError`), but it collapses "absent" into "measured zero" — the one place in the Coach nutrition path that does **not** honor the "absence is not a number" rule that `nutrition_targets.py` and `coach_nutrition_diary.py` enforce carefully.

- **Blast radius:** small. Calories are protected upstream (`_food_search_fatsecret` drops foods with no calories, ~`:558-560`); most provider/static/LLM rows carry all four macros. Realistic case is a single genuinely-absent macro in a user-confirmed staging preview.
- **Fix:** carry `None` through for an absent macro and represent it as unknown in the preview/log (matching the diary projection), handling `None` at the display/scale layer rather than coercing to `0` at read.

### 2. LOW (confirmed) — nginx drops the four security headers on the `/fatsecret` 404 location; block comment's safety claim is now false
**`nginx.conf:153-158`** (location) vs **`:127-130`** (server-level headers) and **`:124-125`** (comment).

The server block sets HSTS, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy` with `always`. Per nginx's non-inheritance rule, a `location` that declares **any** `add_header` loses **all** parent `add_header`s. The `location = /fatsecret/rest/server.api` block declares `add_header Cache-Control "no-store" always;` (`:156`), so those four security headers are **not** emitted there — directly contradicting the comment at `:124-125` ("mevcut location'lar add_header KULLANMIYOR, dolayısıyla miras geçer").

- **Blast radius:** minimal today — the location only `return 404`. The real risk is the **false invariant**: the next person who copies this pattern into a content-serving location silently regresses the whole header set.
- **Fix:** re-declare the four security headers inside that location (or `include` a common-headers snippet), and correct the comment.

### 3. LOW (confirmed, defense-in-depth) — transport security headers exist only at the nginx edge, no Flask backstop
**`app/hooks.py:22-78`** emits **only** CSP (incl. `frame-ancestors 'none'`, so clickjacking is covered in-app). HSTS / X-Frame / `nosniff` / `Referrer-Policy` are produced solely by the nginx source template (`nginx.conf:127-130`), which per its own comment (`:5-13`) is **not** deploy-managed (certbot owns the live 443 config; deploy only validates). So `nosniff` and `Referrer-Policy` depend entirely on the live edge config and have no in-app fallback (and are further at risk from finding #2).

- **Fix (optional hardening):** also set `X-Content-Type-Options: nosniff` and `Referrer-Policy` in the Flask `after_request`, so they survive edge misconfiguration and any direct-to-gunicorn access.

### 4. LOW (confirmed) — FatSecret-returned food name written to CloudWatch logs
**`app/services/fatsecret.py:602-606`** logs `food_name` (a provider-returned name, e.g. in the low-confidence serving-weight warning). Provider names/serving text are classified as 24h-retention provider content (`provider_retention.py` docstring, `:12-13, 29-30`), but an application log line persists in CloudWatch well beyond 24h.

- **Blast radius:** limited — it is a food name, not user PII. The issue is consistency with the stated 24h treatment of provider names.
- **Fix:** log an ID or a neutral label, not the name.

### 5. LOW / UNCONFIRMED — `validate_full_name` permits HTML metacharacters in a stored, reflected field
**`app/services/validators.py:223-229`.** `validate_full_name` enforces only length ≤150 and rejects Unicode control chars (category `C`); it does **not** reject `<`, `>`, `"`, `'`. `full_name` surfaces as `display_name` in `account_projection` (`app/blueprints/mobile_api.py:217-224`).

- Server-side this is **safe today**: JSON responses are not an HTML sink and the (now-retired) web templates autoescape. The risk is latent — a future consumer (native WebView, a re-opened template using `|safe`, an email, an admin tool) rendering `display_name` as HTML without escaping would make it stored XSS. Note the deliberate contrast with `validate_username` (`:205-220`), which restricts to `[A-Za-z0-9_.-]` precisely to stay HTML/JS/URL-safe.
- **What to check:** how the Flutter client and any email templates render `display_name`/`full_name`.
- **Fix (optional):** reject angle brackets / normalize, or guarantee every consumer escapes.

### 6. LOW (confirmed; flag OFF) — read-only allowance/entitlement endpoints hold `FOR UPDATE` until request teardown
**`app/services/subscriptions.py:27-32`** (`_owner` uses `with_for_update()`), reached by `entitlement()` (`:139-157`, no commit on success) and by **`app/services/ai_allowances/service.py:allowance_view`** (`:955-1014`, calls `_subscription`→`entitlement` at `:964`, no commit on the success path).

Both `GET /api/v1/ai/allowances` and `GET /subscription/entitlement` are pure reads but each takes a write-intent lock on the **caller's own** `user` row and only releases it at Flask-SQLAlchemy teardown rollback.

- **Blast radius:** small — `FOR UPDATE` on user A's row only serializes A's own concurrent requests (does not block other users); both feature flags are OFF; may be an intentional "serializing read" idiom.
- **Fix (if undesired):** give `entitlement()`/`allowance_view()` a non-locking owner read, or `db.session.rollback()` before returning the read view.

### 7. INFORMATIONAL — `moderate_reply` is a no-op; free-form Coach advice has no output content filter
**`app/services/moderation.py:42-46`** returns text unchanged. The main Coach turn has no server-side output moderation of model text; safety rests on the system prompt plus `leaks_internal_coach_term` (internal-vocabulary only, and only when `AI_ADAPTIVE_PLAN_CONTEXT` is on — `ai_pipeline.py:337-341`, `ai_coach.py:1268-1277`). This is an explicit, documented expansion point. Note the asymmetry: the Pump Check vision path has a strict EN/TR medical/body-claim refusal validator, while free-form coach nutrition/training advice (health-adjacent) has none. **Worth a product decision, not necessarily a code fix.**

### 8. INFORMATIONAL — vestigial `FRIEND_DATA` fence + prompt line
`context_builder.neutralize_friend_content` (`:244-251`) and the system-prompt warning about `[ARKADAŞ AKTİVİTELERİ]` (`app/prompts/system.py:66`) remain, but `context_builder.fetch_coach_context` no longer builds any friend-activity block (social context intentionally absent). Not a leak — dead defensive code + a prompt instruction referencing a block that is no longer emitted. Could be removed to reduce confusion.

### 9. INFORMATIONAL — `record_dispatch_attempt` commits a standalone evidence tx mid-dispatch
**`app/services/ai_allowances/service.py:587-612`.** Deliberate and documented (committed-before-SDK attempt evidence, no owner/bucket lock, cannot invert the D1 lock order; single conditional UPDATE that fails closed on `rowcount != 1`). **No action** — noted only because the pattern superficially resembles a smell but is correct here.

### 10. LOW / UNCONFIRMED — `verify_purchase` outer handler catches only `SQLAlchemyError`
**`app/services/subscriptions.py:237-259`.** A non-SQLAlchemy, non-`SubscriptionError` exception from the Apple adapter path (`lookup(...)`) after the pre-I/O `db.session.rollback()` would propagate without an additional rollback. In practice the adapter is expected to raise `SubscriptionError`, `persist_verified` owns its own rollback, and the blueprint teardown rolls back, so no concrete bad-state scenario was constructed. Flagged for completeness; likely benign.

---

## Areas verified SOLID (no finding)

**Auth boundary:** RS256-pinned JWT validation (no alg-confusion/`none`), kid→signature order, `exp` essential, `iss`/`token_use`/`aud`/`client_id` all checked; `jwks_unavailable` correctly transient (503, session preserved) vs definitive reject; forced-refresh single-flight + cooldown (closes the spoofed-kid thread-exhaustion DoS). Request auth requires `access` token on both paths; expiry leeway pinned to 0 with the retired per-client knob rejected at boot. Mobile sessions: opaque creds hashed + `compare_digest`, provider token re-validated every request, reuse-detecting refresh rotation. Account resurrection race is genuinely race-free (write-then-check vs `uq_user_cognito_sub` + tombstone, all four subject-writing call sites guarded).

**IDOR / ownership:** all mobile read/write routes scope to `g.mobile_user.id`; no route reads `user_id`/`owner` from request body/args/path. S3 presign/download/delete enforce owner via key-segment equality + restrictive regex grammar.

**CSRF / SSRF / injection:** two-layer CSRF (Origin/Referer + per-session synchronizer token; mobile correctly exempt). Menu SSRF defense is strong — pinned validated public IP, post-connect peer re-verify, per-hop redirect re-validation, HTTPS→HTTP downgrade block, private/reserved IPv4+IPv6 rejection, isolated credential-free subprocess with byte/time/redirect budgets. No f-string/`%` SQL with user input; `text()` sites interpolate only internal constants with bound params.

**Money ledger / concurrency:** no double-spend (reserve = one conditional UPDATE guarded by `used + reserved < granted`); idempotency replay never authorizes a second dispatch; expired holds settled EXPIRED conservatively; double-settle guarded; billing evidence tri-state (UNKNOWN never downgrades a confirmed fact); campaign precedence Premium→LAUNCH_FREE-window→Starter correct with per-window keys. One documented global lock order (generation-op → `User` `FOR NO KEY UPDATE` → `TrainingPlan` rows); lost-update defended via `populate_existing().with_for_update()`; `complete_workout`↔`start_session` cannot deadlock (partial unique `uq_workout_session_active_owner` + early bail). No network I/O inside an open DB transaction on hot paths.

**Migrations:** single intact head `8cd4850fe042` (82 revisions), no broken chain / multiple heads; `drop_*` only in `downgrade`; the LAUNCH_FREE CHECK widen is verify-or-replace, fail-closed, rewrites no rows, handles the create_all-first path.

**D1 consent fencing:** `fence`/`fence_active` run at the caller's place in the lock order with bounded wait; `_check_operation` rejects on generation mismatch so revoke→regrant can never re-authorize retries/fallback/repair.

**AI pipeline / egress / privacy:** `user_id` always from server context, never model output; tool args parsed with closed allowlists (unknown fields refused, not folded); provider fallback B-rule (`tools_ran == 0`) prevents post-write double-apply, post-write copy is truthful; FatSecret egress is vocabulary-gated (only AxisAI-authored pinned concept terms leave — no user free-text); provider retention read-path fails closed at 22h; last-good AI cache keyed on full personal context (no cross-user collision) and disabled inside any D1 operation; logs use exception type + request_id, emails masked, nginx strips query strings and masks the fatsecret `food_id` path; product analytics INACTIVE (flags OFF, `emit_authoritative` no-ops with no DB access).

---

## Structure & health snapshot

- **Size:** ~90k LOC across 382 service modules, ~13k LOC across ~50 blueprints. Service layer is well-decomposed (pure/`queries`/`service` split is a consistent, enforced pattern with AST architecture guards).
- **Tests:** ~273k LOC / **719 test files**, incl. 123 Postgres-concurrency modules — an exceptional test-to-code ratio, with real-PG race tests in CI (not SQLite stand-ins for concurrency claims).
- **CI/CD:** sharded pytest + schema-drift guard on every PR and `main`; deploy gated on CI green with `/health?deep=1` health gate + auto-rollback; migration expand/contract guard with digest-pinned pre-R6 history.
- **Dependencies:** fully pinned and current (Flask 3.1.3, SQLAlchemy 2.0.51, anthropic 0.120.2, openai 2.50.0, `app-store-server-library` 3.1.2 patched for GHSA-8f6j-263m-g72x, cryptography 50.0.0); Dependabot on untrusted-parser deps.
- **Observations:** a few god-modules persist (`ai_coach.py` 1772 LOC, `coach_confirmation.py` 1483, `ai_consent.py` 1324) — long-standing structural tech debt, not a defect. `CLAUDE.md` at ~270 KB is itself a maintenance risk (hard to keep in sync; already contains stale claims, e.g. the legacy-web-retired surface described as live in places).

---

## Recommended fix order

1. **#2 nginx header invariant** — tiny config fix; re-declare the four headers in the `/fatsecret` location and correct the false comment before it is copied into a content-serving location.
2. **#1 Coach macro unknown→0** — one-function correctness fix with an in-repo correct template (the diary projection); real (if small) user-facing nutrition accuracy.
3. **#4 FatSecret food name in logs** — one-line log change for privacy consistency.
4. **#3 Flask header backstop** — optional defense-in-depth, pairs naturally with #2.
5. **#5 `full_name` metacharacters** — confirm Flutter/email rendering first; harden only if a consumer renders it as HTML.
6. **#6 `FOR UPDATE` on read endpoints** — only if self-contention is observed once the allowance/subscription flags are activated.

Items #7–#10 are informational / product decisions / unconfirmed; no immediate action required.

*(All findings were produced by read-only audits; no source files were modified by this triage.)*
