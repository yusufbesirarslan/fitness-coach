# FitX — Needed Fixes (Daily Triage Report)

**Date:** 2026-12-15
**Commit reviewed:** `7658e72` (branch `claude/amazing-dijkstra-iyv864`; `main` HEAD through F-N2-05 nutrition server-facts `#599`, FatSecret base-URL fix `#598`, Coach capability-request prompt `#597`, D15 training plan replacement).
**Scope:** 3 parallel read-only deep-dive audits — (1) Security vulnerabilities, (2) Backend correctness / data integrity / races, (3) Structure / reliability / operational.
**Method:** Adversarial trace of attack surfaces and high-risk flows. Every claim verified against source (cited `file:line`), not against CLAUDE.md.

---

## Executive summary

**No Critical or High severity issues were found in any of the three audits.** The codebase is unusually well-hardened: owner-scoped queries throughout, domain-separated HMAC opaque IDs with constant-time compares, a reference-quality SSRF-safe URL fetcher, a strict and boot-enforced lock order, single Alembic head with passing expand/contract gate, and boot-enforced capacity invariants.

Findings are limited to **4 Low** items (one worth tightening, three housekeeping) and **2 informational** notes. None requires urgent action. The one item worth scheduling is the nutrition `finish_edit` day-total inconsistency (currently masked, latent).

| # | Severity | Area | Item |
|---|----------|------|------|
| 1 | Low | Nutrition (correctness) | `finish_edit` derives day totals from RAW stored meal values, not facts-applied values (latent / currently masked) |
| 2 | Low | Capacity (reliability) | S3 delete/upload network I/O is not wrapped in `blocking_concurrency_slot` (app-wide, most visible in account deletion) |
| 3 | Low | Repo hygiene | Four `axisai-*` working-scratch directories committed at repo root |
| 4 | Low | Security (CSRF) | Referer-only fallback when `Origin` header absent (informational; layer-2 token still gates) |
| 5 | Info | Deploy | In-repo `nginx.conf` listens only on `:80`; TLS/redirect block owned by certbot in the live file |
| 6 | Info | API contract | Mobile `exactKeys` additive-only evolution unverifiable server-side (Flutter client not in this repo) |

---

## Findings

### 1. [Low] `finish_edit` day totals summed from raw stored meal values, not facts-applied values

**File:** `app/services/nutrition_plan_mutation/document.py:201-209` (Option B day-total loop).

**Description.** The Coach edit `finish_edit` (Option B) recomputes a day's `toplam_*` totals by summing `updated[slot].get(macro)` over the stored meals **without first applying `with_server_facts`**. If an *unedited* meal in the stored plan is one of the exact N2 device-QA shapes — a "0 kcal with foods" meal, or an "energy > 0 with all-three-macros-zero" meal — its fabricated zeros are summed into the persisted `toplam_*`, producing a stored day total that `with_server_facts` would classify as unknown.

**Failure scenario.** Stored plan `aksam = {foods:[...], kalori:0, protein:0, karb:0, yag:0}`; Coach edits `kahvalti`. `finish_edit` writes `toplam_protein = 30 + 0 = 30` into the quote's `after`; after Confirm, that value is persisted in the plan row — diverging from what every view shows.

**Why only Low (currently masked).** Every display surface re-applies `with_server_facts` and overrides the stored total with `null`: native read (`nutrition_native.plan._parsed_document`), all Coach views (`coach_plan_tools.nutrition._facts` → quote/applied/native_proposal), and the confirmation copy (`coach_confirmation._format_nutrition_*` reads the facts-applied `day_totals`). The planned-meal ledger reads per-meal values, not `toplam_*`. A grep of every `toplam_*` / `.plan_data` consumer found **no reader of the stored total that bypasses `with_server_facts`** — so there is no user-facing wrong number today. It is a stored-vs-shown divergence that would surface the fabricated total the day a future reader forgets the facts rule.

**Suggested fix.** Derive the Option B totals from a `with_server_facts(validate(...))`-normalised meal set (or apply the same per-meal unknown rule inline before summing) so the persisted total matches every view. Cheap; removes the latent inconsistency and keeps the "stored document is authoritative, facts applied at read" contract self-consistent at write time too.

---

### 2. [Low] S3 network I/O not wrapped in `blocking_concurrency_slot`

**Files:** `app/services/account_deletion.py` `_release()` loop (~L358); `s3_helper.delete_meal_photo` / `delete_managed_object` / `upload_image` (and pump-check/avatar writes).

**Description.** S3 is the one blocking-provider class that is **not** gated by `blocking_concurrency_slot` anywhere in the app, unlike Bedrock, Cognito, FatSecret, wearables, and Apple calls. In the account-deletion release loop a user with many stored objects runs N sequential un-slotted S3 round-trips on a single request thread; concurrent deletions/uploads are not counted against the thread reserve the capacity invariants protect.

**Impact.** In-region S3 latency is low, so this is acceptable in practice — but it is an undocumented gap in the otherwise-enforced "every blocking provider call takes a slot" rule, so it could silently erode the `/health` thread reserve under a burst of image-heavy requests (the exact failure the slotting rule exists to prevent).

**Suggested fix.** Either wrap S3 I/O in `blocking_concurrency_slot`, or add an explicit, documented S3 exemption to the slotting rule in CLAUDE.md / docs/CAPACITY.md so the inconsistency is intentional of record rather than an oversight.

---

### 3. [Low] Working-scratch directories committed to version control

**Paths:** `axisai-d1-migration-reconcile-01/`, `axisai-d1-r2-test-seam/`, `axisai-mon02-be03b-r2-integration/`, `axisai-priv-app-d1-be-01/` (repo root).

**Description.** Four feature-handoff note directories live at the repo root. They contain only `.md` files (excluded from the image by `.dockerignore`'s `*.md`) and are imported nowhere, so they are harmless at runtime — but `COPY . .` produces empty dirs in the image and they clutter the tree.

**Suggested fix.** Move the notes under `docs/` or delete them.

---

### 4. [Low / informational] CSRF Referer-only fallback when `Origin` is absent

**File:** `app/hooks.py:184-191`.

**Description.** When the `Origin` header is absent, CSRF layer 1 falls back to `Referer`, which is weaker (more environments strip/spoof Referer). This is logged, and **layer 2 — the per-session synchronizer token compared with `secrets.compare_digest` — runs independently on the same request and is the hard gate.** Not independently exploitable.

**Suggested fix.** None strictly required (both layers already run). Optional belt-and-braces: keep layer 2 as the sole authority and treat the Referer path as advisory only.

---

### 5. [Info] In-repo `nginx.conf` listens only on `:80`

The 443/TLS and 80→443-redirect blocks are owned by certbot in the live `sites-available` file (documented in the repo file's header comment). The in-repo `nginx.conf` therefore does not represent the full serving config; TLS/header reasoning from the repo alone is incomplete, and deploy verification relies on the live file. Not a bug — worth knowing.

---

### 6. [Info] Mobile API contract (exactKeys) additive-only evolution not server-verifiable

Mobile DTOs use `exactKeys` (reject unknown keys), so response evolution must be additive. From the server side, `contract_version` usage is consistent and opt-in query params (`?include_origin=1`, `?include_sessions=1`, etc.) are additive — no violation surfaced. Definitive confirmation requires the Flutter client, which is not in this repo.

---

## Verified sound (notable, given recent work)

**Security**
- **Authorization / IDOR — clean.** Mobile services scope to `g.mobile_user.id`, web to `current_user.id`. Pump-check comparison `_owned_source` scopes both sources by `user_id` (no cross-user comparison IDOR); diary `CustomMealItem` loads are validated against a `user_id`-scoped parent; social like/comment/repost/delete go through visibility/ownership checks and are also flag-gated OFF (`launch_social.SOCIAL_AVAILABLE=False`); gallery delete is owner-scoped.
- **Auth/session — strong.** `cognito_jwt` pins RS256 (no alg-confusion/`none`), enforces `exp`/issuer/`token_use`/audience; forced JWKS refresh is single-flight + cooldown-gated. `mobile_auth.authenticate_access` is Bearer-only, `hmac.compare_digest` credential check, revocation + expiry, ownership binding, refresh-reuse family revocation. Request-time leeway pinned to 0.
- **CSRF — solid.** Origin/Referer tuple + per-session token on all write methods; `mobile_api` correctly exempt (Bearer, no ambient cookies); cookies `HttpOnly`/`SameSite=Lax`/`Secure` in prod; no state-changing GET routes.
- **SSRF — reference-quality (`app/services/menu_remote.py`).** Scheme allowlist, rejects userinfo/non-standard ports, requires all resolved IPs public (blocks RFC1918/loopback/link-local 169.254/reserved/6to4/teredo/NAT64), **pins the connection to the resolved IP and re-verifies `getpeername()` after connect** (defeats DNS rebinding), validates every redirect hop, blocks HTTPS→HTTP downgrade, caps bytes/redirects/time, strips cookies/auth per hop, runs in an isolated credential-free subprocess.
- **Secrets / logging — clean.** No hardcoded secrets/AWS keys; logs use `error_type=`/`event=`/request_id only.
- **Injection — clean.** All raw SQL uses bound placeholders; the only f-string SQL is a validated-int `SET LOCAL` timeout and hardcoded-constant table names in `db_init.py`.
- **S3 — sound.** Server-selected bucket, `<prefix>/<user_id>/YYYY/MM/<uuid>.<ext>` keys, deletes gated by strict regex + owner-segment match (fail-closed), presigned URLs support `expected_user_id`, uploads sanitize images + SSE-AES256.

**Correctness**
- `with_server_facts` robust on its contract (booleans rejected upstream, no KeyError on the all-zero branch, input copies prevent mutation, out-of-bounds sums fall to unknown).
- Loggability consistent: facts-applied meals are correctly non-loggable; `log_planned_meal` re-parses through facts under the owner lock before writing `MealLog`; replay keyed on `(owner, Idempotency-Key)` + semantic fingerprint with a single conditional commit (no read-modify-write).
- Canonical latest-row selectors (`nutrition_plan_store.newest_plan_query`, `account_profile.canonical_session`) carry the `created_at DESC, id DESC` tiebreak; the un-tiebroken `order_by` sites are cosmetic list orderings, not single-row authorities.
- No `date.today()` / `utcnow().strftime` / `.now().date()` anti-patterns in services or blueprints.
- F-RB-06 `_keeps_spend_answer` correctly gates a kept 429 on all-user-scope refusals.

**Structure / reliability**
- Single Alembic head `b4e32c7d9a61` (81 revisions, no missing down_revisions; one documented no-op merge converges); `migration_expand_contract` gate PASSES; head + amended `61e59cfd56b0` idempotent; `SHIPPED_LATER_COLUMNS` fresh-boot drop/re-add path sound; inspect failure fails closed; upgrade failure FATAL.
- `ai_gate` thread-reserve + DB-pool invariants enforced at boot; all checked blocking provider calls (wearables, Apple verify/notify/reconcile, Cognito delete) correctly slotted; SSE holds slot to response close.
- Zero flags read from request/cookie/header; single derived registry; escape hatches fail closed.
- gunicorn single worker + 8 threads matches `FITX_WEB_THREADS`; shallow `/health` liveness vs `?deep=1` deploy gate correctly separated; compose has log rotation, mem limits, loopback-only ports, Redis password off argv, dedicated worker healthcheck.

---

## Not exhaustively audited (flagged honestly)

- **`ai_allowances/service.py` reserve/finalize/rollback matrix (~L360-900)** and the large new Coach modules (`coach_confirmation.py`, `coach_conversation_lifecycle.py`, savepoint/owner-lock proposal binding) were spot-checked, not line-by-line. No bug found in what was read; a deeper lock-ordering/refund pass on the allowance ledger is the highest-value next step if more time is warranted — it is the densest commit/rollback surface and sits directly on the documented lock order.
- Wearables provider callbacks and Apple subscription/reconciliation paths were only lightly reviewed (outside the security audit's stated focus).
- ~40 blueprints were pattern-scanned for unscoped id/token loads with deep reads of every suspicious hit (all resolved safe), not traced line-by-line.
