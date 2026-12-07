# Production rollout runbook — feature flag activation

MON-BE-PREMIUM-ALLOWANCE-ENFORCEMENT-01 adds default-OFF
`AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED` and additive migration
`b5e7a9c1d3f0` (four nullable dispatch-evidence columns on the existing reservation,
59 revisions, no backfill or new ledger). No policy is installed. This flag has
atomic five-family dependencies; do not enable a subset or fall back to legacy
unlimited Premium during a paid launch. Existing D1 closure and publication rules
remain in force. **No deployment, migration execution, staging, production or
payment activation is authorized by source qualification.** Follow the task's
[release checklist](mon-be-premium-allowance-enforcement-01/RELEASE_CHECKLIST.md),
including closing paid AI admission before rollback and keeping the ledger ON
until outstanding reservations settle. The migration downgrade preserves evidence.

PRIV-LAUNCH `ACCOUNT_ELIGIBILITY_ENABLED` stays strict default OFF (only `1`
enables). **OFF is not a qualified launch workaround**: it preserves legacy
registration behaviour, while the paired mobile client refuses registration
without an available eligibility preview. Do not activate merely because the
source PRs or CI pass. Before a separately authorised activation, qualify the
paired registration/review flows, neutral teen onboarding, age assurance and
required guardian/health authority; preserve TR13–17, CA13 and AU13–14 holds.
Complete the existing D1/Coach operation-fencing and StoreKit lanes with their
owners and qualify key-loss/review recovery. No migration, deployment or flag
activation is part of this source change. Reverting to OFF requires restricting
the affected signup/product surface; it is not a privacy-safe launch rollback.
See [eligibility contract and remaining prerequisites](PRIV_LAUNCH_ELIGIBILITY.md).

MON-02-BE-03B-A2-A1 adds expand-only `f8b2d4e6a0c3` after A1 (55 revisions).
It records original-period zero-attempt expiry corrections without enabling either
allowance flag. Source review, migration/worker compatibility and runtime activation
remain separate gates; no recurring scheduler is added. See AI_ALLOWANCE_LEDGER.md.

MON-02-BE-03B-A1 adds additive migration `e7a1c3d5f9b2` (one nullable Boolean
`training_plan_generation_operation.provider_attempt_possible`, no backfill),
which startup may apply while every flag stays OFF; it is part of the same human
migration/deploy gate. Nothing writes it unless Training allowance enforcement is
ON. Its downgrade refuses once any operation recorded evidence.

MON-02-BE-03B-01B `AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED` remains OFF. Startup
may apply additive migration `b1e4f5a6c7d8` (one new empty table, two nullable
columns, `ai_usage_reservation.provider_billed` relaxed to NULL; no backfill) even
while the flag is OFF, so deployment and migration need their own human gate.
Activation needs the founder settlement decisions, an installed policy, the
ledger flag and iOS handling of `AI_ALLOWANCE_*` on Training generation.

MON-02-BE-03A `AI_ALLOWANCE_LEDGER_ENABLED` remains OFF. It stacks on #436 and
must not merge before it. Startup may apply additive migration `a9c1d2e3f4b5`
(three empty tables, no backfill) even while the flag is OFF, so deployment and
migration need their own human gate. Activation additionally needs owner-approved
allowance quantities (none exist), BE-03B enforcement review and MON-03.

MON-02-BE-02 `APPLE_NOTIFICATIONS_ENABLED` remains OFF (404 before any work). It
needs `APPLE_SUBSCRIPTIONS_ENABLED`. Startup may apply expand-only `a4d6f8b0c2e1`
(two empty tables, 58 revisions) while every flag is OFF; it shares the human
migration/deploy gate. `flask apple-subscription-reconcile` is not scheduled
anywhere; a schedule, the App Store Connect notification URL and MON-03 sandbox
qualification are separate approvals. Rollback: set 0; receipts are retained.

RC2 `APPLE_PRERELEASE_401_FALLBACK_ENABLED` remains OFF. Enabling it needs its own
founder approval and an `APPLE_PRERELEASE_401_FALLBACK_EXPIRES_AT` deadline, and it must
be OFF before any App Store submission or release. It doesn't cover App Review:
before a first production release, the Sandbox fallback alone doesn't make review
purchases verify, and a review-safe purchase path is required before submission.

MON-BE-APPLE-DUAL-ENV-REVIEW-01 `APPLE_SANDBOX_FALLBACK_ENABLED` remains OFF. It
applies only to a Production subscription deployment and is the App Review /
TestFlight enabler: ON before submitting a build for review, and kept ON while
reviews or TestFlight purchases must work (every update review uses Sandbox).
While ON, TestFlight testers obtain Premium from free Sandbox purchases (founder
acceptance required). Staging (Sandbox) keeps it OFF. No migration. Rollback: set
0; Sandbox rows stop counting immediately. Production rollout plan:
[APPLE_SUBSCRIPTIONS.md](APPLE_SUBSCRIPTIONS.md#dual-environment-verification).

MON-02-BE-01 `APPLE_SUBSCRIPTIONS_ENABLED` remains OFF. No payment activation
is authorized. Independent review, MON-03 Apple sandbox qualification, lifecycle
reconciliation and feature enforcement precede separate human activation approval.
Merge can create a production deployment candidate; startup may apply additive
migration `c2b9d0e1f2a3` even while the flag is OFF. Deployment and migration need
their own human gate. Do not treat a dark flag as approval to deploy.

**This is operator-run work.** Every command below is executed by a human on the
EC2 host or in the GitHub UI. Nothing in this repository activates a flag, and no
automation in this repository is permitted to.

Flag inventory and rationale: [FEATURE_FLAGS.md](FEATURE_FLAGS.md).
Metrics and SLIs: [OBSERVABILITY.md](OBSERVABILITY.md).

---

## 0. Where flags live

Rollout flags live in the **host `.env`**, which the deploy pipeline never
touches (`git reset --hard origin/main` does not modify it). Consequences:

- Flipping a flag needs **no merge and no deploy** — edit `.env`, restart.
- Rollback is seconds, not a release cycle.
- The repository cannot tell you what is currently on. Ask the running process:
  the `[FLAGS] enabled=…` boot line, or `/health?deep=1`.

```bash
# On the host, as the deploy user:
cd <app-dir>
grep -E '^(WEEKLY_PROGRAM_UI_ENABLED|UIUX_TODAY_V2_ENABLED|UIUX_COACH_PAGE_V2_ENABLED|UIUX_NAV_V2_ENABLED|FITX_WORKOUT_SESSIONS_ENABLED|AI_ADAPTIVE_PLAN_CONTEXT|AI_COACH_PLAN_MUTATION_TOOLS_ENABLED|MOBILE_AUTH_ENABLED)=' .env
```

---

## 1. One-time pre-deployment check — **do this before deploying PR2**

PR2 makes malformed flag values fail at boot instead of reading them as a silent
OFF. A host carrying `KEY=true` boots today and will **not** boot afterwards.
The deploy health gate would catch it and roll back automatically, but finding it
first is cheaper than a rolled-back deploy.

```bash
# On the host. Prints a line for every rollout flag whose value is not exactly
# 0, 1, or empty. Expected output: nothing.
for k in WEEKLY_PROGRAM_UI_ENABLED UIUX_TODAY_V2_ENABLED \
         UIUX_COACH_PAGE_V2_ENABLED UIUX_NAV_V2_ENABLED \
         FITX_WORKOUT_SESSIONS_ENABLED AI_ADAPTIVE_PLAN_CONTEXT \
         AI_COACH_PLAN_MUTATION_TOOLS_ENABLED MOBILE_AUTH_ENABLED; do
  v=$(grep -E "^${k}=" .env | tail -1 | cut -d= -f2-)
  case "$v" in
    ""|0|1) ;;
    *) echo "MALFORMED: ${k}=[${v}]" ;;
  esac
done
```

Any line printed must be corrected to `0` or `1`, or the whole line removed,
**before** merging PR2 to `main`. Note `MOBILE_AUTH_ENABLED=` (empty) is also
rejected — that one has always been strict.

### Retired setting — `MOBILE_AUTH_VALIDATION_CLOCK_SKEW_SECONDS`

PR3 pins request-authentication expiry leeway to `0` on both clients and
**retires** this setting. It is rejected at boot rather than ignored: a host
still carrying a non-zero value believes mobile tolerates expired tokens, and
silently dropping it would leave the running system and the documentation
disagreeing with nobody the wiser.

```bash
# On the host. Expected output: nothing.
grep -n '^MOBILE_AUTH_VALIDATION_CLOCK_SKEW_SECONDS=' .env
```

If the line exists, **remove it** before deploying PR3. `=0` boots fine and
`=120` does not; removing the line is correct in both cases. The check runs
regardless of `MOBILE_AUTH_ENABLED`, because a stale value on a flag-off host
is exactly the value that would take effect the day mobile auth is switched on.

Missing this is not an outage — the deploy health gate fails and rolls back
automatically — but a rolled-back deploy costs more than one `grep`. Rationale
and the full value table: [AUTH_CONTRACT.md](AUTH_CONTRACT.md) §3.

---

## 2. Prerequisites for any activation

1. **Metrics on.** `RUNTIME_METRICS_ENABLED=1` on the host, restarted, and
   `FitX/Runtime` collecting. Without a baseline there is nothing to compare a
   rollout against and no defensible abort decision.
2. **A representative baseline.** At least one full weekly traffic cycle
   (weekday and weekend, peak and trough). Every SLO in `OBSERVABILITY.md` is
   marked **provisional** until this exists; alarms built on provisional numbers
   mis-fire.
3. **A quiet window.** No other deploy, migration or flag change in flight. Two
   simultaneous changes make an incident unattributable.
4. **The flag's own prerequisites** from its record in `app/feature_flags.py`.

---

## 3. Recommended staged order

One flag per window. The order is driven by **observability**, not by how ready
the feature feels — a flag you cannot observe is a flag you cannot safely
activate first.

| Order | Flag | Why here |
|---|---|---|
| 1 | `WEEKLY_PROGRAM_UI_ENABLED` | Only presentation flag with a real feature-specific signal (`[TRAINING][WEEKLY_PROGRAM]` state line). Additive, read-only, one GET. |
| 2 | `UIUX_TODAY_V2_ENABLED` | Historical after UX-2 PR4: `/` already renders the Today hierarchy and `templates/index.html` is deleted. Flipping this env var does **not** restore the legacy dashboard. |
| 3 | `UIUX_COACH_PAGE_V2_ENABLED` | Independent, but sits on the AI path. Re-check after #4 — see the note below. |
| 4 | `UIUX_NAV_V2_ENABLED` | Historical after UX-1 PR2: production chrome is already Today/Plan/Coach/Progress. Flipping this env var does **not** restore the five-tab shell. |
| 5 | `FITX_WORKOUT_SESSIONS_ENABLED` | Mutating and schema-backed, and since Mobile Training PR5 it opens TWO transports at once: the browser `/workout/session/*` routes and the native `/api/v1/training/workout-sessions*` write contracts. Since Sprint 14 PR2 those two share one execution authority (one revision, one durable snapshot, one completion precondition), so activating them together no longer ships two different contracts on one table, and PR3 converged the browser client onto that contract. Activation readiness is owned by **[WORKOUT_SESSION_ACTIVATION.md](WORKOUT_SESSION_ACTIVATION.md)**, whose verdict at 2026-09-09 is **GO** for technical staging-readiness (live exercise recorded; independent PR5 review still required): an isolated non-production environment exists ([STAGING.md](STAGING.md), #290) and the lifecycle exercise this flag's own prerequisites demand has been run in it. This is not production activation. Staging first; needs migrations `a994f9bed783` **and** `f5a6b7c8d9e0` (the native execution columns — without them a native checkpoint cannot be persisted at all). The native half also requires `MOBILE_AUTH_ENABLED=1`, so on a host where that is OFF this flag still only opens the browser half. |
| 6 | `AI_ADAPTIVE_PLAN_CONTEXT` | Year-end Release A requires `AI_ADAPTIVE_PLAN_CONTEXT=1`. Verify the effective value and review Coach answers with plan-change tools enabled. Explicit user edits still follow server eligibility, consent and confirmation. Use `0` for rollback. |
| 7 | `AI_COACH_PLAN_MUTATION_TOOLS_ENABLED` | **The only flag that lets the AI write user data.** After #6, which owns the system prompt it extends. Staging + journal review; needs migration `b3c4d5e6f7a8`. |
| 8 | `MOBILE_AUTH_ENABLED` | Hardening PR4 is merged (`34f8dc79`). Treat the `blocked` lifecycle label as stale. **Runtime (2026-08-26):** already `1` on production SHA `a6d6b2e` — do **not** enable it again. Native-auth mobile remains OFF until [docs/superpowers/specs/2026-08-26-sprint12-mobile-auth-today-production-rollout-readiness.md](../superpowers/specs/2026-08-26-sprint12-mobile-auth-today-production-rollout-readiness.md) conditions close. |

**Today v2 after UX-2 PR4.** `/` is the Today hierarchy for every user, and the
legacy dashboard template no longer exists in the repository.
`UIUX_TODAY_V2_ENABLED` remains registered for compatibility/history but selects
nothing. Rolling the Home convergence back is a `git revert` of
`feat(ux): converge Today around daily guidance` plus a redeploy — not a flag
flip. The capabilities the legacy dashboard hosted were not removed: weight entry
and check-in live on Progress, meal and menu logging on Nutrition, and level/XP/
quests on Account.

**Plan after WEB-UX3-PR6B.** `/training` always renders Plan for every user,
and the legacy `training.html` / `training.css` / `training.js` renderer no
longer exists in the repository. `UIUX_PLAN_V2_ENABLED` is retired from the
rollout registry: it is not in `ROLLOUT_FLAGS`, `FEATURE_FLAG_KEYS`,
`/health?deep=1`, or the `[FLAGS]` boot line. There is no Plan rollout
selector. Rolling the Plan convergence back is a `git revert` of WEB-UX3-PR6B
plus a redeploy — not a flag flip. Production hosts may leave
`UIUX_PLAN_V2_ENABLED=1` in `.env` during the rollback observation window; the
process ignores that unknown key and still boots. `WEEKLY_PROGRAM_UI_ENABLED`
still gates the weekly-program card on that page.

**Nav v2 after UX-1 PR2.** Production chrome is already Today · Plan · Coach ·
Progress. `UIUX_NAV_V2_ENABLED` remains registered for compatibility/history but
flipping it does **not** restore the five-tab shell or hamburger. Coach is a
primary destination. Rollback is a git revert of the UX-1 PR2 chrome change,
not `UIUX_NAV_V2_ENABLED=0`.

**One caveat on #3.** Coach is a production primary tab after UX-1 PR2, so
`UIUX_COACH_PAGE_V2_ENABLED` is now reachable from chrome as well as by direct
URL. The floating widget remains until UX-1 PR3. Abort signal is still
duplicated `/coach/history` fetches.

**#7 is observed differently from the other seven.** Its abort signals are not
rates, they are individual events: one plan change the user did not ask for is a
rollback, even if every metric is flat. The instrument is the durable mutation
journal, not an alarm:

```sql
-- Every AI-actor plan change, newest first. Each row must correspond to a user
-- message in that turn that explicitly asked for that change.
SELECT created_at, user_id, operation_kind, command_type, outcome,
       before_version, after_version, reverts_mutation_id
FROM plan_mutation_record
WHERE actor = 'ai_coach'
ORDER BY created_at DESC
LIMIT 50;
```

Pair each row with the `[COACH][PLAN_TOOL] request_id=… tool=… outcome=…` line
and the stored coach turn for that `request_id`. Two outcomes deserve immediate
attention even though neither is an error: `MUTATION_BUDGET_EXHAUSTED` and
`IDEMPOTENCY_CONFLICT` both mean the model called the tools more than once for
one intent. During the first window, review **every** row rather than sampling.

### First activation candidate: `WEEKLY_PROGRAM_UI_ENABLED`

Recommended on this evidence:

- **Additive and read-only.** OFF emits no markup, script, request or
  whitespace; ON adds a mount shell plus one `GET /api/training/weekly-program`.
  No write path, no schema, no migration.
- **Best-instrumented of the presentation flags.** It is the only one with a
  feature-specific, PII-free state log
  (`[TRAINING][WEEKLY_PROGRAM] request_id=… state=…`), so a failure is
  attributable to this flag rather than to "something on the training blueprint".
- **Not an authorization boundary.** The endpoint is `@require_auth` in every
  flag state, so activation cannot widen access.
- **Already exercised.** The weekly-program × coach-flag matrix is covered by
  the existing suite. Plan is unconditional at `/training`.
- **Instant rollback.** One `.env` edit and a restart; no merge, no deploy, no
  data to unwind.

The honest caveat: on a host with little `WorkoutLog` history the card may only
ever render `insufficient_data`, so a successful activation may prove less than
it appears. Check that at least one account can produce a `populated` state
before concluding the rollout succeeded.

---

## 4. Activation procedure

```bash
# 1. Record the pre-activation state (you will compare against this).
grep '^KEY=' .env            # note the current value
docker compose logs --no-color --tail 40 web | grep '\[FLAGS\]'

# 2. Edit .env — exactly `0` or `1`, no quotes, no trailing space.
#    A trailing space is now a boot failure, not a silent OFF.

# 3. Apply.
docker compose up -d

# 4. Confirm the process agrees with you.
docker compose logs --no-color --tail 40 web | grep '\[FLAGS\]'
curl -s "http://127.0.0.1:5000/health?deep=1" | python -m json.tool
```

`/health?deep=1` is the operational visibility surface: its `flags` block lists
names and booleans only, and it is restricted to internal networks. There is
deliberately **no public flag endpoint**.

### Smoke test

- `/health` returns 200 (liveness).
- `/health?deep=1` returns 200 (dependencies + flags + capacity).
- The affected page renders logged-in, in both TR and EN.
- The flag's own success signals from `app/feature_flags.py`.

### Observation window

Watch for **at least 24 hours**, covering one peak. Per-flag success and abort
signals are in the registry; the always-applicable ones:

| Signal | Source | Abort if |
|---|---|---|
| `HttpServerErrors` (5xx) by blueprint | `FitX/Runtime` | above the pre-activation baseline |
| `HttpLatency` p95 by blueprint | `FitX/Runtime` | regression versus baseline |
| `HttpOverload` (503) | `FitX/Runtime` | any sustained rise — thread starvation |
| `ThreadReserve` | `FitX/Runtime` | approaching its floor (`< 2` for 2 consecutive periods) |
| Feature-specific log state | container logs | any `state=error` |

`HttpOverload` (503, deliberate shedding) and `HttpServerErrors` (5xx, defect)
are separate counters on purpose — merging them makes healthy load-shedding
look like an outage.

`ThreadReserve` is emitted as a real gauge from the runtime-metrics flush thread
as of Hardening PR4 — before that it was named here and in the
`MOBILE_AUTH_ENABLED` lifecycle record as an abort trigger while nothing ever
published it. It measures `FITX_WEB_THREADS − active AI permits − active scrape
permits`; the floor is `2`. Its prerequisite is `RUNTIME_METRICS_ENABLED=1`.
Capacity formula, per-path overload behavior and known limits: `docs/CAPACITY.md`.

---

## 5. Rollback

```bash
# Set the flag back to 0 in .env, then:
docker compose up -d
docker compose logs --no-color --tail 40 web | grep '\[FLAGS\]'
```

Seconds, no merge, no deploy, no data migration. Two flags need a footnote:

- **`FITX_WORKOUT_SESSIONS_ENABLED`** — safe with sessions already persisted;
  the read contract ignores those rows rather than deleting them. Migration
  `a994f9bed783` is **not** rolled back (expand-only, deliberately).
- **`MOBILE_AUTH_ENABLED`** — the `/api/v1` blueprint stops being registered and
  issued mobile credentials stop being accepted. Clients must re-authenticate
  when it is turned back on. Not a silent rollback.

### If a rollout is aborted

Set the flag to `0`, confirm recovery, then **write down what happened** — the
signal that triggered the abort, the evidence, and what would have to change
before trying again. Update the flag's record in `app/feature_flags.py`
(lifecycle, review date, and the decision if it changed). An aborted rollout with
no record becomes an unexplained OFF flag that nobody dares touch.

---

## 6. Post-rollout

1. Compare the observation window against the baseline; record both.
2. Update the flag's `lifecycle` and `review_by` in `app/feature_flags.py`.
3. When a flag has been ON in production through a full review period with no
   abort signal, **retire it**: delete the flag, delete the OFF branch, delete
   the `.env` line, delete the `.env.example` line, and remove the record. A
   permanently-ON rollout flag is dead configuration that still costs a branch
   in every test matrix.
4. If the decision was `remove` instead, delete the flag **and the feature
   branch it gated** — leaving unreachable code behind is the worse outcome.
# TI-01A P0 rollout addition

`FITX_TRAINING_EXECUTION_CONTEXT_ENABLED=0` is the default. Before activation,
apply Alembic head `e1f2a3b4c5d6`, qualify V1 regressions and real PostgreSQL
V1/V2 races, and verify workout-session readiness. Enable only after the frozen
cross-repository release gates. TI-01A does not authorize activation.
Rollback: set P0 OFF, retain additive columns and stored context. V1 writes keep
preserving unchanged-set context and invalidating edited sets while dark.

## TI-01B persistent exercise notes

Keep `FITX_TRAINING_EXECUTION_CONTEXT_ENABLED=0` until migration
`e2f3a4b5c6d7`, workout-session readiness and TI-01B ownership/CAS/deletion/race
qualification are green. No activation is performed by this PR. Notes require
both P0 and workout-session flags plus the applied note schema; dark returns 404.
Rollback disables P0 while retaining data. A downgrade deliberately erases notes.
Migration e2f3a4b5c6d7 follows merged TI-01A e1f2a3b4c5d6; the shared P0
lifecycle record lists both foundations’ prerequisites.

## TD-01 PR2 dark history transport

`FITX_EXERCISE_PERFORMANCE_HISTORY_ENABLED=0` is the default; shipped_dark.
Both history GETs require this flag AND sessions, with mobile-auth startup gating.
Independent review, exact-head CI and human squash merge required. G9 local
qualification is recorded in [PR2](TD01_PR2_EXERCISE_HISTORY_HTTP.md); G7 and
environment enablement need separate authorization, approved consumer and coverage
evidence. No staging/production configuration is changed by PR2. Rollback: set
history flag 0 and reload configuration; no data/schema/cache cleanup.

## TI-03 P1 rollout addition

`FITX_TRAINING_INSIGHTS_ENABLED=0` is the default. Valid states are OFF/OFF,
P0 ON/P1 OFF and ON/ON; P1 ON with P0 OFF keeps the insight route absent. Enable
P1 only after P0 is qualified and the TI-03 ruleset `ti_rules_v1` passes its
PostgreSQL and projection qualification. Rollback: set P1 OFF. TI-03 has no
schema, no stored diagnostics and no write path, so rollback deletes nothing and
P0 context and V1/V2 checkpoint storage are unaffected. TI-03 does not authorize
activation.

## LP17-B1 native Today Guidance

`FITX_MOBILE_TODAY_GUIDANCE_ENABLED=0` is the default. It requires
`MOBILE_AUTH_ENABLED=1`; ON without mobile auth has no effect because the
`/api/v1` blueprint is not registered. Enable only after a reviewed native client consumes
contract version 1 and the LP17-B1 HTTP, auth and query-budget qualification
is green. Abort on any cross-account fact, unexpected
`event=guidance_read_failed` lines outside the Istanbul day rollover, or a
`mobile_api` latency regression. Rollback: set the flag to 0 — GET answers
404 before authentication and never executes the read model. The route stays
registered, so the shared before-request Bearer processing, rate limiting
(429), OPTIONS and 405 for other methods still apply. There is no schema or
data to clean up. LP17-B1 does not authorize activation in any environment.

`FITX_FOOD_SEARCH_ENABLED=0` is the default. It requires `MOBILE_AUTH_ENABLED=1`.
Enable on staging first with the staging FatSecret key and allowlisted egress;
production enablement must be paired with a mobile release compiled with
`AXISAI_FOOD_SEARCH_ENABLED=true` (a build without that define never calls the
routes, so the server flag alone changes nothing for it). Abort on sustained
`FOOD_PROVIDER_UNAVAILABLE`, or on any FatSecret request from Coach, QR Menu or
barcode paths. Rollback: set the flag to 0 — the three routes answer 404
`FOOD_SEARCH_UNAVAILABLE` and the app falls back to manual logging; logged rows
stay and the 24h provider-retention worker keeps expiring them.

`FITX_SUPPORT_MESSAGES_ENABLED=0` is the default. It requires
`MOBILE_AUTH_ENABLED=1` and migration `61e59cfd56b0` (expand-only), the
founder's verified support/privacy mailboxes, the approved Privacy Notice
amendment and a separate activation approval. Abort on any message text or
account email in a log or provider request, or two rows for one owner and
key. Rollback: set the flag to 0 — the route 404s, the app falls back to
email, stored rows stay under their 365-day retention.

`FITX_TRAINING_START_PREVIEW_ENABLED=0` is the default. It requires
`MOBILE_AUTH_ENABLED=1` and migration `b7d2e9f4a1c3` (expand-only). Enable on
staging first; production enablement must be paired with a mobile release
compiled with `AXISAI_TRAINING_START_V2_ENABLED=true` and
`AXISAI_GENERAL_TRAINING_PLAN_ENABLED=true`, and never before PD1's calorie
target is written behind `nutrition_day_view.read_daily_calorie_target`. Abort
on two plans for one owner, a plan differing from its accepted preview, or any
provider call from General/Manual/Skip. Rollback: set the flag to 0 — the new
routes 404, pending AI previews expire through the existing ledger, the
`training_start_decision` table is retained.

PD6 `FITX_WEEKLY_CHECKIN_AI_REVIEW_ENABLED` defaults OFF on web and worker.
See [PD6 API, rollout and rollback](PD6_WEEKLY_CHECKIN_EVALUATION.md).

`FITX_PRODUCT_ANALYTICS_ENABLED` defaults OFF and is BLOCKED: activation needs the gates in
[the privacy review packet](product-analytics-v2/PRIVACY_REVIEW_PACKET.md) §8 (counsel, DPA,
vendor project, network transport, qualification, App Store answers, founder GO).
Rollback: set it to 0; routes 404 and emitters stop; tables are retained (expand-only).

### Coach conversations Phase 1

`FITX_COACH_CONVERSATIONS_ENABLED=0` and `AI_COACH_CONVERSATION_CONTEXT=0` are
the defaults. Source-only and synthetic-qualified (#547 c7303802308); no
production activation is authorized. Rollback = set back to 0 (no schema,
conversations stay stored). See docs/COACH_CONVERSATIONS_PHASE1_CONTRACT.md.
