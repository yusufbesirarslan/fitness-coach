# Product analytics v2 — first-public, privacy-first (SOURCE ONLY, default OFF)

Product authority: #547 (F5: privacy-first opt-in analytics is a mandatory
launch gate). Supersedes, for first public, the v1 drafts in
`docs/product-analytics-v1/` (#541, kept unmerged) and mobile
`docs/posthog-eu-v1/` (#211, merged hard-disabled).

**State:** `SOURCE_READY` candidate only. Not merged, not deployed, not
activated. No vendor project, token or key exists. The PostHog EU HTTPS
transport is in source but default-unreachable: it is built only from complete
configuration, and none exists. Flag
`FITX_PRODUCT_ANALYTICS_ENABLED` (backend) and define
`AXISAI_PRODUCT_ANALYTICS_V2_ENABLED` (mobile) are OFF by default; OFF is
byte-for-byte inert (routes 404 before auth, emitters return without a DB
read, mobile composes nothing).

## 1. Reconciliation decision (gateway vs. PostHog EU Flutter SDK)

| | Founder selection kept | Changed |
|---|---|---|
| Vendor / region | **PostHog EU Cloud** (`eu.i.posthog.com`) remains the only analytics destination; dashboards are built in PostHog. | — |
| Dispatch path | — | **Server-mediated.** The app never initializes the PostHog SDK. Client observations go to the AxisAI backend; the backend alone sends to PostHog EU, with an exact allowlist. |
| Success authority | — | Success events are **emitted by the backend's canonical writers after commit**. The app cannot send them. |

Why: the synthetic capture (`SDK_SYNTHETIC_CAPTURE.md`) measured that the
native SDK adds 27 device/app/locale/network properties after Dart's
`beforeSend` (S1), calls `/flags` and remote config although disabled and
while opted out (S2), delivers queued events after `optOut()+reset()` (S3),
keeps a stable `$device_id` across withdrawal/regrant (S4), and revives and
duplicates its disk queue on relaunch (S5). Each violates an explicit
requirement. The server path removes all five by construction and also keeps
the user's IP address away from the vendor (the vendor sees AxisAI's egress).

The `posthog_flutter` package stays in the mobile source, hard-disabled
(`posthogPrivacyClearanceApproved = false`, `DeniedAnalyticsConsent`) and is
never composed by v2. **Recommended founder decision D-2:** remove it from the
first-public binary (its privacy manifest declares "not linked" data and three
required-reason APIs that the first-public app would not use).

> **First-party pivot (#547 c7284587020, Phase 1, INACTIVE).**
> - PostHog is superseded as the intended personal-data destination. The active destination is AxisAI's own PostgreSQL store (`settings.DESTINATION = "first_party"`, `store.py`, migration `d879a3276c53`).
> - Erasure is synchronous and local, with terminal receipts. The event-age backstop always runs and the worker always enqueues the pass. Capture refuses until a verified `BACKUP_EXPIRY` exists.
> - The vendor modules below (`wire`, `posthog_transport`, the vendor erasure steps) are kept but unreachable at runtime.
> - See [FIRST_PARTY_STORE.md](FIRST_PARTY_STORE.md). The vendor rows in this section describe the inactive adapter.

## 2. Components

Backend (`app/services/product_analytics/`, `app/blueprints/mobile_analytics.py`):

| Module | Role |
|---|---|
| `consent.py` | The ONE independent optional analytics authority. Grant needs the exact current notice version; random per-generation `subject` (pseudonym) + opaque `grant_id`; renewal keeps the subject, a grant after withdrawal mints a new one; 365-day expiry (proposal). Withdrawal: generation+1, outbox rows deleted, durable vendor-erasure job, subject cleared. Account purge enqueues erasure before the mapping is deleted (`app/cli.py::_purge_user`). |
| `emit.py` | `emit_authoritative(user, name, canonical_ref, props)` called right after a canonical writer's commit. `event_id` = HMAC(server key; subject, name, canonical ref) shaped as UUID v8 → replays/retries of one committed transition collapse on `(subject, event_id)`; the domain reference never leaves the server. Never raises into the writer. |
| `ingress.py` | Strict client batch validation (exact keys, closed names with `authority: client`, enum properties, UUIDv4 ids, `[received−24h, received+5min]`, ≤20 events, ≤16 KiB). Account fence: owner = Bearer principal and `consent_grant` must equal that owner's current valid grant (else 409, nothing stored). |
| `wire.py` | Exact PostHog `/batch` body: `{api_key, batch:[{event, distinct_id=subject, uuid=event_id, timestamp, properties}]}`, properties = catalog values + `$process_person_profile:false`, `$geoip_disable:true`. Nothing else can be added. |
| `dispatch.py` | Worker-only. It commits the exposure marker before any send, then locks consent → outbox `FOR UPDATE SKIP LOCKED` across one bounded send. Generation AND subject must match (fixes #541 A6). Bounded retries (5, exponential); outbox age ≤ 48 h. Erasure receipt lifecycle: pending → materialized → requested → verified, or not_required. See [TRANSPORT_AND_ERASURE.md](TRANSPORT_AND_ERASURE.md). |
| `posthog_transport.py` | The ONLY network module (AST test). Exact EU allowlist, bounded timeouts, no redirects or proxies, fixed outcome codes. |
| `transport.py` | Contract + `SyntheticTransport` (in-memory vendor used by every test). |
| `settings.py` / `retention.py` / `pipeline.py` | Fail-closed configuration; outbox expiry, optional pseudonym rotation, receipt purge (no production default, [RETENTION.md](RETENTION.md)); one worker pass (cleanup → dispatch → erasure). |
| Scheduling | `worker.py` tick → unique RQ job `axisai-product-analytics-pass-v2`, only when the flag is ON or erasure credentials exist; `flask product-analytics-run`. |
| Migration `6e25ecb68c09` | Three empty tables (consent incl. `vendor_exposed_at`/`subject_issued_at`; outbox; erasure receipt with no user FK). Expand-only, re-runnable, downgrade refuses rows. Extended in place on 2026-11-28 (same id, same parent, never applied anywhere). Cut from `e6a4b91d702c` (#568); the integration owner re-points `down_revision` once. |

Mobile (`lib/core/analytics/first_party_analytics.dart`,
`lib/features/analytics_consent/analytics_consent.dart`,
`lib/features/analytics_consent/analytics_consent_panel.dart`): Settings → Privacy & data →
"Product analytics" (only when the define is `true`); switch off by default;
withdrawal denies locally and synchronously, then persists an origin-bound,
account-keyed marker (no payload) before the request. The marker survives
restarts until the server confirms and is retried first. A re-grant completes
it first. Decisions are serialized. Queue in memory only (≤100, batches of 20,
30 s / background flush, 3 attempts, stable ids), fenced by grant id + session
epoch + generation. Server-owned success events are not mappable. No vendor
SDK; the device never stores an event.

## 3. Exact event inventory (catalog `catalog.json`, `review_status: PRODUCT_SCOPE_APPROVED_LEGAL_BASIS_PENDING`)

No event has a free-text, numeric, health, content or identifier property.
Every property value is a closed string enum.

| Event | Authority | Properties | Exact trigger (canonical writer) |
|---|---|---|---|
| `axis_v2_analytics_enabled` | server | — | `consent.grant` minted a new grant generation (atomic with the grant) |
| `axis_v2_onboarding_completed` | server | — | `account_profile.complete_onboarding` committed `profile_complete` false→true |
| `axis_v2_training_plan_proposed` | server | — | `mobile_training_generation.store.stage_candidate` committed a PD2 preview candidate |
| `axis_v2_training_plan_created` | server | `path` ∈ `ai_preview_accepted`, `ai_direct`, `general` | `store.commit_plan` (AI) / `store.commit_general_plan` (general) committed the plan row |
| `axis_v2_workout_completed` | server | — | `workout_completion.complete_workout` CREATED (one canonical completion-day claim) |
| `axis_v2_coach_reply_completed` | server | — | `memory_manager.record_turn` committed a non-interrupted assistant reply |
| `axis_v2_coach_mutation_applied` | server | `domain` ∈ `training`, `nutrition` (DELTA-1) | training: `plan_mutation.apply_plan_mutation` committed `applied` with actor `ai_coach`; nutrition: `nutrition_plan_mutation.resolve_edit` committed a confirmed edit (no_op/replay/refusal/cancel/stale/undo excluded) |
| `axis_v2_coach_change_proposed` (DELTA-1) | server | `domain` ∈ `training`, `nutrition` | a NEW pending Coach change proposal committed (`plan_confirmation.create_or_reuse_pending`, non-undo, not reused; nutrition `_publish`) |
| `axis_v2_coach_change_confirmed` (DELTA-1) | server | `domain` ∈ `training` | `plan_confirmation.mark_applied` performed pending→applied for a non-undo training proposal |
| `axis_v2_weekly_checkin_submitted` | server | — | `mobile_weekly_checkin.submission.submit` committed a NEW check-in |
| `axis_v2_feature_failed` | server | `feature` ∈ `training_plan_generation`; `retryable` ∈ `yes`,`no` | `store.record_failure` committed a terminal generation failure (consent refusals excluded) |
| `axis_v2_app_opened` | client | — | first authenticated foreground of a process under a valid grant (once per grant per process) |
| `axis_v2_app_resumed` | client | — | foreground after ≥30 s background |
| `axis_v2_screen_viewed` | client | `screen` ∈ `today, plan, plan_create, coach, progress, onboarding, workout, nutrition, nutrition_plan, settings` | coarse top-level screen change, duplicates suppressed |
| `axis_v2_onboarding_started` | client | — | onboarding screen first shown under a valid grant |
| `axis_v2_onboarding_step_completed` | client | `milestone` ∈ `step1..step4` | accepted onboarding advance |
| `axis_v2_training_plan_requested` | client | — | explicit plan-generation request (never success) |
| `axis_v2_plan_viewed` | client | — | existing plan shown |
| `axis_v2_progress_viewed` | client | — | Progress summary shown |
| `axis_v2_coach_message_sent` | client | — | explicit Coach send (no content/length) |

Explicitly excluded: signup started/completed (no pre-auth collection is
approved — **signup funnel N/A**); every v1 `*_observed` client success event;
food log / Nutrition contents; Coach Nutrition WRITE (enum value added only
when that writer exists and is reviewed); person properties, `identify`,
`alias`, groups; any device/app/OS/locale/timezone/network/screen metadata.

DELTA-1 (2026-11-28) adds Coach Nutrition success and the canonical proposal
denominator. **Founder approved it as product scope on 2026-11-28**
(`catalog.product_scope_approval`; the catalog is frozen at 20 events). Product
approval is **not** a lawful basis: `catalog.legal_basis_status` stays
pending per event (COUNSEL_DECISION_PACKET.md). Chat messages are never attempts.
Refusal reasons, proposal contents and plan or nutrition contents are never
emitted.

Known instrumentation limits (documented, not hidden):

* Web (browser) plan creation via `plan_replacement` is not instrumented
  (first public = mobile).
* **Proposal acceptance** is measurable: training confirmed/proposed and
  nutrition applied/proposed.
* A **direct-apply** training change (no confirmation) has no committed attempt
  record, so its success *rate* is N/A (counts only).
* Cancelled and stale proposals are not distinguished.
* A crash between a writer's commit and the analytics insert loses that one
  event (undercount).
* The erasure marker `$set` event is the only person-profile write. It is sent
  only for retired pseudonyms (catalog `erasure_profile_event`).

## 4. Dashboard specifications (PostHog EU; none created)

Exact numerator, denominator, cohort, maturity and limitations per panel, with
importable HogQL insight bodies: [DASHBOARDS.md](DASHBOARDS.md) /
[dashboards.json](dashboards.json). The summary below is kept for reference.

Common rules: occurrence time UTC, calendar days Europe/Istanbul; unit =
`distinct_id` (per-grant pseudonym, personless); every panel shows x/n and the
observable cohort ("subjects consented at the time"); 24 h ingestion
watermark; windows reported only when mature; withdrawal deletes history, so
all panels are **survivor-biased** toward people who kept consent (stated on
each panel). Consent itself happens in Settings, so for most users the
pre-consent journey (onboarding, first plan) is unobservable unless decision
D-4 adds an onboarding-time prompt.

| # | Panel | Definition |
|---|---|---|
| P1 | Onboarding completion | Funnel `onboarding_started` → `onboarding_step_completed` (step1..4) → `onboarding_completed`, 24 h window, subjects whose `analytics_enabled` precedes `onboarding_started`. |
| P2 | Time to first value | Per subject: min(ts of `training_plan_created`, `workout_completed`, `coach_reply_completed`) − ts(`onboarding_completed`); median, P75, and % within 24 h / 7 d. Existing users anchor on `analytics_enabled` (separate series). |
| P3 | First plan creation & acceptance | % of P1 completers with `training_plan_created` within 7 d, split by `path`; acceptance rate = count(`training_plan_created` path=`ai_preview_accepted`) / count(`training_plan_proposed`) per week. |
| P4 | Workout completion | Weekly: subjects with ≥1 `workout_completed` / subjects with any activity; median completions per active subject per ISO week. |
| P5 | Coach adoption & authorized mutation success | % of subjects with ≥1 `coach_reply_completed` within 7 d of anchor; weekly Coach-active subjects; `coach_mutation_applied` count and per Coach-active subject (success rate N/A, see §3). |
| P6 | Weekly check-in adoption | Per ISO week: subjects with ≥1 `weekly_checkin_submitted` / subjects active ≥7 d. |
| P7 | D1/D7/D30 retention | Cohort = Istanbul date of first `analytics_enabled`. Exact-day: returned on day N iff ≥1 meaningful event (`training_plan_created`, `workout_completed`, `coach_reply_completed`, `weekly_checkin_submitted`) on cohort day + N; second series uses `app_opened`/`app_resumed`. Mature cohorts only. |
| P8 | Feature reliability | AI plan generation success = created(`ai_*`) / (created(`ai_*`) + `feature_failed`{feature=training_plan_generation}), weekly, plus retryable split. |
| P9 | Weekly founder review | P1–P8 snapshot with x/n, cohort sizes, consent caveat. Opt-in rate is NOT computable from vendor data (refusers emit nothing); if wanted, an aggregate first-party count from the consent table is a separate counsel item. |

## 5. Tests (synthetic)

2026-11-28 additions:

* `test_product_analytics_v2_transport.py` (55): settings fail-closed, exact
  URLs, timeouts, redirects/HTTP refused, response caps, private-API key use,
  loopback timeout, pipeline flag/erasure independence, no secrets in logs,
  retention, rotation, erasure lifecycle, budget, worker tick, the 90-day
  retention ceiling gate (8 configs), the overdue-erasure capture halt, and
  the fixed-code dispatch abort before and after a send (attempt still
  counted), and the error log for unbounded retention.
* `test_product_analytics_v2_pg.py` (20, real PostgreSQL): the B-3 lock-hold
  cap releasing a withdrawal behind a hung send, and a cut-off send not being
  re-sent every pass (both mutation-checked), withdrawal vs
  in-flight send, withdrawal before admission, duplicate wakeups and ordering,
  generation/subject fence, withdraw+regrant in flight, account deletion race,
  atomic durable erasure job, lost-ack replay, expiry cleanup, erasure retry
  and settlement with concurrent passes, dispatch OFF with erasure, missing
  config, cross-account isolation, canonical writes not delayed, rotation skip,
  migration create/verify/refuse.
* `test_product_analytics_v2_coach_delta.py` (8): DELTA-1.
* `test_product_analytics_v2_dashboards.py` (2).

Backend `tests/test_product_analytics_v2.py` (41 cases, incl. the frozen
20-event catalog with product approval and legal basis pending): OFF inertness (404 before
auth, zero SQL), consent independence/notice/idempotence/regrant rotation,
withdrawal purge + erasure job, ingress strictness (12 out-of-catalog cases),
envelope bounds, account fence (other account, stale grant, regrant), expiry,
canonical identity dedup, real writer (`commit_general_plan`), exact emitter
inventory (AST), no network imports, exact wire allowlist without account
identity, withdrawal-before-dispatch, #541 A6 regression, bounded retries,
erasure on withdrawal and account purge. Mutation-checked: dispatch fence,
account fence, flag gate. Mobile `test/core/analytics/first_party_analytics_test.dart` (30,
incl. durable withdrawal and stop counters), mutation-checked in-flight fence.

## 6. Remaining activation gates

See `PRIVACY_REVIEW_PACKET.md` §8, the exact G2/G3/G5 checklist in
`ACTIVATION_HANDOFF.md` and the counsel sheet in
`COUNSEL_DECISION_PACKET.md`. Nothing in this source authorizes
collection, vendor provisioning, migration, merge, deploy, ASC or TestFlight.
