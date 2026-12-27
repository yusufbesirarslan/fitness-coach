# Needed Fixes — Triage 2026-12-27

Automated daily triage. Three independent deep-dive passes were run over the
backend (`/home/user/fitness-coach`, ~115k LOC Python, 179 service modules,
50 blueprints, HEAD `0f84938` on `claude/amazing-dijkstra-kubmcx`):

1. **Security** — auth/JWT, IDOR/access control, SSRF, injection, secrets,
   CSRF, HMAC tokens, rate-limit/mass-assignment.
2. **Correctness & concurrency** — transactions, races, lock ordering,
   day-keying, rounding, quota/refund, idempotency.
3. **Structure & recent-code** — the last ~15 commits, architecture
   boundaries, error-handling consistency, flag/migration hygiene.

Every finding below was re-verified against the actual source before being
written here. Findings the agents raised but that turned out to be already
documented/accepted tradeoffs, or dead code behind the legacy-web retirement,
are listed in the appendix rather than as action items.

---

## Executive summary

**Security posture is strong.** The dedicated security pass found **no
confirmed exploitable vulnerability** (Critical/High/Medium). IDOR scoping,
JWT validation, refresh-token rotation/reuse handling, SSRF defenses on menu
fetch, S3 key construction, HMAC token binding, CSRF, and Apple-receipt
verification were all traced and hold up. Only low/informational notes remain
(appendix).

The actionable items are correctness / release-safety issues, not breaches:

| # | Severity | Area | One-line |
|---|----------|------|----------|
| 1 | **High*** | Nutrition wire contract | `macro_targets` added as an unconditional day-view key with no `contract_version` bump — may break `exactKeys` clients |
| 2 | **Medium** | Mobile auth | Token-decrypt failure is rendered as "session expired" and revokes the refresh family — key rotation / config fault signs everyone out |
| 3 | **Medium** | Coach nutrition | Coach-confirmed meal is dated at confirm time → cross-midnight mis-attribution |
| 4 | **Medium** | Workout lifecycle | `finish_workout` reconciliation silently gated on an unstated `start_session` invariant |
| 5 | **Low** | Coach nutrition | Latest-pending selector missing the `id` tiebreak used everywhere else |
| 6 | **Low** | Coach nutrition | Staging helper commits mid-turn while its docstring says it persists nothing |
| 7 | **Low** | Architecture | `app/models.py` is a 2,768-line god-module |
| 8 | **Low** | Docs/flags | `CLAUDE.md` + `feature_flags.py` drift (stale import invariant, "eight flags", retired no-op flags) |

\* **#1 is High _if_ the released Flutter day-view model decodes with
`exactKeys`; Medium otherwise.** The mobile repo is not attached to this
session, so this must be confirmed before release — see the finding.

---

## 1. `macro_targets` added as an unconditional day-view key with no contract bump — **High (conditional)**

**Where:** `app/services/nutrition_day_view.py:342` (key added), `:65`
(`CONTRACT_VERSION = 1`, unchanged). Introduced by commit `64dd170`
(nutrition progress rings).

**What's wrong:** the `/meal-log/today` day-view payload now always carries a
new top-level member `macro_targets`, with **no opt-in query param** and **no
`contract_version` change**. This is the exact hazard the sibling LP21 slice
treated as client-breaking: per `CLAUDE.md`, shipped mobile DTOs "use
`exactKeys` and reject unknown keys," which is why LP21 made `origin` a
per-request opt-in (`?include_origin=1`) instead of adding it unconditionally.
Two other shipped mobile DTOs are documented as decoding with `exactKeys`
(pump-check `analysis`; the TD01 capability decoder). The policy is **not
uniform** (Coach-conversations clients are told to ignore unknown keys), so
this specific DTO's stance decides whether this is a High or a non-issue.

**Impact:** if the released nutrition day-view client decodes with
`exactKeys`, every released app rejects the whole payload the instant this
ships — a broad nutrition-screen outage, not a graceful degrade. The change
is labelled "additive" but neither bumps the version nor uses the opt-in
discipline its own neighbors adopted for the same risk.

**Fix:** before releasing, confirm whether the Flutter `/meal-log/today`
model uses `exactKeys`. If it does (or if unknown), either (a) gate
`macro_targets` behind an opt-in query param like `?include_macro_targets=1`,
or (b) bump `CONTRACT_VERSION` and coordinate the client. The same question
applies to the native day-view surface, which shares the builder.

---

## 2. Token-decrypt failure masked as "session expired" + revokes the refresh family — **Medium**

**Where:** `app/services/mobile_auth.py:473-480` (`authenticate_access`).

```python
try:
    provider_access = session_store.decrypt_token(family.cognito_access_token)
except Exception as exc:
    _revoke_family_and_commit(family, "provider_ciphertext_invalid", now)
    raise _failure("AUTH_SESSION_EXPIRED", 401, False,
                   "provider_ciphertext_invalid") from exc
```

**What's wrong:** a bare `except Exception` catches **any** failure from
`decrypt_token`, then permanently revokes the refresh family and returns a
**non-retryable** `401 AUTH_SESSION_EXPIRED`, forcing re-login. The branch
immediately below it (`:481-490`, provider validation) deliberately does the
opposite: it re-raises a **retryable** `503 AUTH_TEMPORARILY_UNAVAILABLE`
rather than revoking. The decrypt branch has no such discrimination.
`decrypt_token` → `session_store._get_fernet()` raises `RuntimeError` on a
missing `COGNITO_TOKEN_ENC_KEY`, and Fernet fails identically on genuinely
corrupt ciphertext and on ciphertext that is valid under a **rotated/previous
key**.

**Impact:** an encryption-key rotation, or a transient key-source/config
fault, revokes refresh families fleet-wide and signs everyone out — surfaced
to clients as "session expired." This is the "real failure rendered as an
auth error, making clients drop good sessions" bug class the repo's own
triage history repeatedly calls out. Pre-existing (merge `#489`), not from the
recent commits, but destructive.

**Fix:** distinguish a *configuration/transient* decrypt failure (missing key,
key-source unavailable) from *corrupt ciphertext*. Map the former to retryable
`503 AUTH_TEMPORARILY_UNAVAILABLE` **without** revoking the family; keep the
revoke-and-expire path only for genuinely unrecoverable ciphertext. If key
rotation is ever planned, support a previous-key fallback in `_get_fernet`.

---

## 3. Coach-confirmed meal dated at confirm time → cross-midnight mis-attribution — **Medium**

**Where:** `app/services/ai_coach.py:446` (`_tool_confirm_and_commit_meal_log`
writes `tarih=day_key()`); staging in `_tool_fetch_nutrition_and_stage_log`
(`:265-333`) stores no day-key.

**What's wrong:** the diary row's day is taken from `day_key()` evaluated at
**confirmation** time. A meal staged just before Istanbul midnight and
confirmed ("evet") a few minutes later lands in the **next** Istanbul day.
Staging records no eaten-day intent, so it is lost. This uses the canonical
`day_key()` (so it is *not* a UTC/timezone bug), but it is a real cross-date
mis-attribution.

**Impact:** user logs dinner at 23:58, confirms at 00:01 → calories counted
against tomorrow; today's totals and remaining-macro math understate, and
tomorrow's overstate.

**Fix:** stamp the Istanbul day-key into the staged `PendingAction.payload` at
stage time and use it at commit, falling back to `day_key()` only when absent.

---

## 4. `finish_workout` reconciliation silently gated on an unstated `start_session` invariant — **Medium**

**Where:** `app/services/mobile_workout_sessions/service.py:220-227` (commit
`744ecc5`, v12 retired-lifecycle reconciliation).

```python
result = start_session(user_id, today=today, native=native, finish_without_photo=completion_kwargs)
if result.outcome is SessionOutcome.CONFLICT and result.session is not None:
    reconciled = reconcile_retired_session(user_id, result.session.public_id, ...)
    result = reconciled if reconciled is not None else start_session(...)
if result.outcome is SessionOutcome.CONFLICT:
    raise ActiveSessionExists("the active session must be resolved")
```

**What's wrong:** the entire retired-lifecycle reconciliation is gated on
`result.session is not None`. If `start_session` ever reports `CONFLICT`
**without** attaching the conflicting session (e.g. a conflict detected via
`IntegrityError` on the partial unique index rather than by loading the row),
reconciliation is skipped and the call raises `ActiveSessionExists`.
Separately, a revision `CONFLICT` returned by `complete_session` inside
`reconcile_retired_session` propagates straight to the final raise.

**Impact:** because the workout lifecycle routes are retired (no Start/Resume
flow in the product), a stuck legacy ACTIVE row would permanently block
Complete-Workout for that owner with no client-side remedy.

**Fix:** either guarantee and document that `start_session` always populates
`result.session` on every `CONFLICT` return (and add a test pinning it), or
handle the `CONFLICT`-without-session case here explicitly (load the active
row and reconcile it). Happy paths are well-tested
(`tests/test_v12_retired_lifecycle_reconciliation.py`); the precondition is
the gap.

---

## 5. Latest-pending `log_meal` selector missing the `id` tiebreak — **Low**

**Where:** `app/services/ai_coach.py:392-395`.

The selector orders by `PendingAction.created_at.desc()` with **no**
`PendingAction.id.desc()` tiebreak. ~40 other "latest row" selectors in the
codebase (nutrition plan store, weekly-checkin queries, progress, and
`coach_confirmation` itself) all carry the explicit `id` tiebreak — this is a
documented repo invariant (see `TRIAGE_FINDINGS_2026-10-01.md` #3/#4).
Normally staging deletes prior rows and same-user turns are serialized by the
idempotency ledger, so exactly one row exists; but a stage/stage race can
produce two rows with equal `created_at` (SQLite second resolution; PG
same-microsecond), and confirm could then commit the stale one.

**Fix:** add `.order_by(PendingAction.created_at.desc(), PendingAction.id.desc())`.

---

## 6. Staging helper commits mid-turn while its docstring says it persists nothing — **Low**

**Where:** `app/services/ai_coach.py:265-333` (`_tool_fetch_nutrition_and_stage_log`).

The docstring says "KALICI KAYIT YAPMAZ" (makes no permanent record) but the
function calls `db.session.commit()` at line 333, mid-turn, after a FatSecret
provider call. Committing the staged `PendingAction` is intended; the concern
is that the commit also flushes whatever else is pending in the session at
that point in the turn. If a later step in the same turn fails and settles as
a failure, that earlier state is already durable.

**Fix:** confirm the session holds no unrelated uncommitted writes at this
point (turn/memory records appear to be written only at end-of-turn, which
would make it safe). At minimum, correct the contradictory docstring to state
that it commits the staged action.

---

## 7. `app/models.py` is a 2,768-line god-module — **Low (architecture)**

Every SQLAlchemy model across ~50 feature slices lives in one file (next
largest: `ai_coach.py` 1,810, `coach_confirmation.py` 1,624,
`coach_plan_tools/executor.py` 1,344). In a codebase with documented
per-table "ONE owner" service modules and AST import gates, concentrating all
schema in one module works against those boundaries and makes it the repo's
highest-contention review/merge file. No direct production risk; raises
change-risk on the most safety-critical file. Consider splitting models by
domain over time.

---

## 8. Documentation / feature-flag drift — **Low**

- `CLAUDE.md` says `mobile_coach.py` is an allowed `ai_allowances` importer
  "for `answer_spend_refusal` ONLY", but the code (and the real gate test)
  legitimately allow a second symbol, `record_refused_before_reservation`
  (`mobile_coach.py:263,396,438`). Code and gate agree; only the doc is stale
  and would mislead a reviewer. Update the `CLAUDE.md` line.
- `app/feature_flags.py:129` still calls the registry "the eight backend
  rollout flags" (and "the other seven" at `:849`) while `ROLLOUT_FLAGS` now
  holds ~24 entries. Three flags are inert historical no-ops still read at
  boot — `UIUX_TODAY_V2_ENABLED` (`:465`), `UIUX_NAV_V2_ENABLED` (`:552`),
  `UIUX_COACH_PAGE_V2_ENABLED`. Low runtime risk (parser is strict, flags
  OFF), but an operator flipping a dead `UIUX_*` flag expecting a behaviour
  change is a foot-gun. Refresh the counts and retire the dead flags.

---

## Appendix A — verified OK (do not re-audit)

- **IDOR scoping** is real, not assumed: opaque HMAC tokens are verified by
  iterating the authenticated owner's own rows with `hmac.compare_digest`
  (pump checks, supplements, coach, diary); `db.session.get(...)` calls are
  owner-checked or visibility-gated. The pump-check comparison path resolves
  **both** tokens owner-scoped.
- **JWT**: RS256 pinned, kid from cached JWKS, `iss`/`token_use=access`/`aud`
  enforced; unknown-kid refresh is single-flight + cooldown; leeway pinned 0;
  retired skew knob rejected at boot.
- **Refresh rotation**: 256-bit creds, SHA-256 stored, HKDF replacement
  pairs, consumed-parent replay ⇒ family revoke, constant-time compares,
  tombstone resurrection guard race-sound.
- **SSRF** (`menu_remote.retrieve`): userinfo/`%`/non-80-443 rejected, all
  resolved IPs checked public, socket pinned to resolved IP with
  `getpeername` re-verify (DNS-rebinding safe), every redirect re-validated,
  https→http downgrade blocked, isolated credential-free subprocess.
- **Injection**: only a literal `text("SELECT 1")`; no f-string SQL, `eval`,
  `exec`, SSTI, `pickle`, `yaml.load`, or `verify=False`.
- **S3**: server-chosen bucket, server-built keys
  `<prefix>/<user_id>/<Y>/<M>/<uuid>.<ext>`, strict delete-grammar regex,
  presign/download owner-gated.
- **Apple receipts**: full JWS verification with Apple roots,
  `appAccountToken` bound to the per-user token, cross-account
  `original_transaction_id` claim rejected.
- **CSRF**: two-layer (Origin/Referer + session token), mobile bearer surface
  exempted correctly, the one historical state-changing GET already moved to
  a CSRF-protected POST.

### Low/informational security notes (not exploitable)
- `validators.py:201` `_meal_photo_url` passes the key's own owner as
  `expected_user_id`, so that check is tautological (the real control is the
  upstream owner-scoped fetch). Pass the *viewer* id if defense-in-depth is
  intended.
- CSP `style-src 'unsafe-inline'` / `style-src-attr 'unsafe-inline'` and the
  `*.googletagmanager.com` script-src wildcard are documented accepted
  tradeoffs (`hooks.py:54,65-67`).

## Appendix B — documented/accepted defects confirmed still accepted

- **Weekly check-in lost update** on web `/checkin` (`reload_locked_owner`
  exists for the native path; web path is recorded debt) — and the web route
  is **retired (404)**, so not production-reachable.
- **`record_legacy_weight_update`** overwrites the day's weight row with no
  owner lock — legacy web `/update-weight`, **retired (404)**.
- **D1 holds the owner/health-consent row across the provider SDK call**
  (`ai_provider_call.py:351-356`) — by design, mitigated (separate
  connection, NOWAIT + `lock_timeout='200ms'` for refusal recording). Noted
  only for the single-worker / 8-thread / small-pool capacity picture.
- **`calculate_tdee`** fails silently to sedentary (1.2) on unknown activity
  — lives on retired web profile paths; native uses the goal-pace path.
- Gamification is fully retired (`REWARDS_AVAILABLE=False`), so the
  quest/challenge/streak dedup paths record nothing in production.

## Appendix C — recently-changed code reviewed clean
- Coach meal weight-units fix (`f6ab9f9`) and streak-zero fix (`52ebead`):
  correct, comprehensively parametrized, no regressions spotted.
- Crossfit / unsupported-style removal (`1e8ad21`): complete, zero remaining
  references under `app/`. (Latent note: `evaluate_capability` dropped its
  `or not allowed_equipment` guard; harmless today because `canonical_style()`
  rejects unknown styles first.)
- Alembic chain: single clean head `8cd4850fe042`, 82 revisions, one base.
  `61e59cfd56b0` was amended in place but `CLAUDE.md` states it was never
  executed — worth a one-line confirmation it was never applied anywhere
  before the amendments.

---

## Recommended order of work
1. **#1** before any release that ships the nutrition rings — it is the only
   item that can cause a fleet-wide client outage, and it is a quick
   verify-then-gate.
2. **#2** — correctness/availability of auth under key rotation; cheap to fix,
   high blast radius if a rotation ever happens.
3. **#3**, **#4** — data-integrity / stuck-state fixes.
4. **#5**, **#6**, **#8** — cheap consistency/doc fixes.
5. **#7** — opportunistic refactor, no urgency.
