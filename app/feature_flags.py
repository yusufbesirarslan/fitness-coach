"""Single lifecycle inventory for product rollout flags.

This module owns the *records*; ``app/config.py`` owns the *reading*. PR1 added a
central inventory (``FEATURE_FLAG_KEYS`` / ``feature_flag_state``) so an operator
could ask "which flags are on right now?" without SSH-ing to the host. PR2 grows
that same inventory into a lifecycle record — it deliberately does NOT introduce a
second registry: ``app.config.FEATURE_FLAG_KEYS`` is now *derived* from
``ROLLOUT_FLAGS`` below, so the health endpoint, the boot log and this file can
never disagree.

Three kinds of boolean setting exist in this codebase and they are NOT the same
thing:

* **Rollout flag** (this registry) — gates a capability that is already merged but
  not yet activated in production. Default OFF, carries a review date, and is
  expected to end its life either enabled-and-removed or removed-unshipped.
* **Operational configuration** — a permanent runtime setting (provider choice,
  cache, metrics). No expiry, no rollout plan; changing it is a tuning decision.
* **Emergency kill switch** — permanent, default ON, exists so a subsystem can be
  turned off fast during an incident. Must never be "cleaned up".

Only the first kind belongs here. ``OPERATIONAL_BOOLEAN_KEYS`` records the other
two so that a drift test can tell a newly added rollout flag (which must be
registered) from a newly added operational setting (which must not be).

This module is intentionally dependency-free (stdlib only): ``app/config.py`` and
``app/services/mobile_credentials.py`` both import it, so it must not import them.

No flag is activated by this module. Every ``default`` below is the value that was
already in production before PR2.
"""
from __future__ import annotations

from dataclasses import dataclass

# ── Value parsing ──────────────────────────────────────────────────────────
ACCEPTED_VALUES = ("0", "1")


class FeatureFlagConfigurationError(RuntimeError):
    """An explicitly set flag carries a value we refuse to guess the meaning of."""


def parse_bool_flag(key, raw, *, default, allow_empty=True):
    """Parse one flag value strictly.

    ``None`` (unset) and — when ``allow_empty`` — an empty/whitespace-only value
    fall back to ``default``. ``"0"`` and ``"1"`` parse. Anything else raises.

    The strictness matters in one specific direction: the historical idiom
    ``os.getenv(KEY, "0") == "1"`` reads ``true``, ``TRUE``, ``yes`` and ``"1 "``
    (trailing space) as **OFF**, so an operator who believed they enabled a
    feature got a silently disabled one with no error anywhere. We do not
    strip-then-accept either: ``"1 "`` would then *activate* a capability on a
    host where it is currently off, which is exactly the surprise this parser
    exists to prevent. Refusing to guess is the only reading that neither
    silently activates nor silently ignores.

    Unset and empty stay permissive on purpose — ``KEY=`` is a normal way to
    write "not set" in a ``.env`` file, it means OFF today, and it keeps this
    change backward-compatible for every value that is currently accepted.
    """
    if raw is None:
        return default
    if allow_empty and raw.strip() == "":
        return default
    if raw in ACCEPTED_VALUES:
        return raw == "1"
    raise FeatureFlagConfigurationError(
        f"invalid {key} (expected exactly '0' or '1')")


# ── Lifecycle vocabulary ───────────────────────────────────────────────────
# Where a flag is in its life. Not a synonym for its current value.
LIFECYCLE_SHIPPED_DARK = "shipped_dark"      # merged, never enabled in production
LIFECYCLE_STAGING_ONLY = "staging_only"      # may be exercised in staging only
LIFECYCLE_BLOCKED = "blocked"                # a named prerequisite must land first
LIFECYCLE_ROLLING_OUT = "rolling_out"        # activation in progress
LIFECYCLE_STATES = (
    LIFECYCLE_SHIPPED_DARK, LIFECYCLE_STAGING_ONLY,
    LIFECYCLE_BLOCKED, LIFECYCLE_ROLLING_OUT,
)

# How the flag's life is expected to end.
DECISION_ENABLE = "enable"                       # enable, then retire the flag
DECISION_RETAIN_EXPERIMENTAL = "retain_experimental"
DECISION_REMOVE = "remove"                       # delete the flag and one branch
DECISIONS = (DECISION_ENABLE, DECISION_RETAIN_EXPERIMENTAL, DECISION_REMOVE)

# Who reads the env var. Rollout flags are resolved here unless another module
# already owns a stricter validation path (MOBILE_AUTH_ENABLED does).
PARSED_BY_REGISTRY = "app.feature_flags.resolve_rollout_flags"
PARSED_BY_MOBILE_CREDENTIALS = (
    "app.services.mobile_credentials.validate_mobile_auth_config")

# Single maintainer repository: one owner for every flag today. The field exists
# so a second owner has somewhere to be recorded instead of being folklore.
_OWNER = "@yusufbesirarslan"


@dataclass(frozen=True)
class FeatureFlag:
    """One rollout flag's complete lifecycle record."""

    key: str
    capability: str            # what turning it ON actually changes
    owner: str
    default: bool              # the production default; PR2 changes none of these
    depends_on: tuple          # other flags/config this one interacts with
    observability: str         # what an operator can actually see during rollout
    prerequisites: tuple       # what must be true BEFORE enabling
    success_signals: tuple     # evidence the rollout is working
    abort_signals: tuple       # evidence to roll back immediately
    rollback: str              # the exact rollback action
    lifecycle: str
    review_by: str             # ISO date; decide by then or extend deliberately
    decision: str
    parsed_by: str = PARSED_BY_REGISTRY


_ENV_ROLLBACK = ("set {key}=0 in the host .env and `docker compose up -d`; "
                 "no merge, no redeploy")


def _rollback(key):
    return _ENV_ROLLBACK.format(key=key)


# ── The eight backend rollout flags ────────────────────────────────────────
# Order is the recommended staged activation order (see docs/ROLLOUT.md); it is
# documentation, not an enforcement mechanism.
# WEB-UX3-PR6B retired UIUX_PLAN_V2_ENABLED from this inventory. Do not re-add
# it as a historical no-op, operational boolean, kill switch, or alias.
# UIUX_TODAY_V2_ENABLED and UIUX_NAV_V2_ENABLED remain registered historical
# no-ops; retiring them is separate cleanup debt, not this PR.
ROLLOUT_FLAGS = (
    FeatureFlag(
        key="FITX_WEEKLY_CHECKIN_AI_REVIEW_ENABLED",
        capability="Automatically schedule a private Coach review for a new native v2 weekly check-in.",
        owner=_OWNER, default=False,
        depends_on=("MOBILE_AUTH_ENABLED",),
        observability="Owner-scoped evaluation status and sanitized worker failure classes.",
        prerequisites=("Counsel-approved automatic weekly review disclosure and D1 binding",
                       "Founder-approved logical allowance and physical accounting",
                       "Compatible mobile result flow and separate activation approval"),
        success_signals=("Canonical check-in stays saved", "One persisted review per check-in"),
        abort_signals=("Provider processing without exact purpose authority or accounting",),
        rollback=_rollback("FITX_WEEKLY_CHECKIN_AI_REVIEW_ENABLED"),
        lifecycle=LIFECYCLE_BLOCKED, review_by="2026-12-31", decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED",
        capability="Atomic five-family logical allowance enforcement and provider-door backstop; no unlimited Premium path.",
        owner=_OWNER, default=False,
        depends_on=("AI_ALLOWANCE_LEDGER_ENABLED", "AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED", "APPLE_SUBSCRIPTIONS_ENABLED"),
        observability="Closed allowance event, feature and error codes; existing sanitized physical usage telemetry.",
        prerequisites=("Founder-approved complete policy and Starter eligibility",
                       "All-feature client and consent qualification; independent review and exact-head CI",
                       "Separate staging/deployment/payment/activation approvals"),
        success_signals=("No provider attempt without a bound logical action", "Finite Premium and owner-scoped replay"),
        abort_signals=("Unattributed physical attempts", "Double charge or cross-account execution"),
        rollback="Close paid AI admission before disabling enforcement. Keep ledger ON to settle existing holds. Never fall back to unlimited Premium during a paid launch.",
        lifecycle=LIFECYCLE_BLOCKED, review_by="2026-11-01", decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="ACCOUNT_ELIGIBILITY_ENABLED",
        capability="PRIV-LAUNCH age/country declaration before registration and backend teen feature restrictions; not health or AI consent.",
        owner=_OWNER, default=False, depends_on=(),
        observability="Closed eligibility response codes only; never tickets, age or country payloads.",
        prerequisites=("Paired mobile eligibility client and existing-account review UX",
                       "Five-market legal/age-assurance and teen health authorisation qualification",
                       "Neutral teen onboarding and existing D1/StoreKit composition"),
        success_signals=("No contact/provider work before a valid declaration ticket",
                         "No teen/unknown body analysis or automatic weight target",),
        abort_signals=("Any minority self-promotion", "Any sensitive payload logged"),
        rollback="Stop release qualification if disabled; OFF restores legacy registration and must not be used to claim a qualified 13+ release.",
        lifecycle=LIFECYCLE_BLOCKED, review_by="2026-10-29", decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="APPLE_SUBSCRIPTIONS_ENABLED",
        capability="MON-02-BE-01 authenticated Apple subscription verification and entitlement, isolated from quota enforcement.",
        owner=_OWNER,
        default=False,
        depends_on=("MOBILE_AUTH_ENABLED",),
        observability="Existing HTTP SLIs and closed subscription error codes; no signed payload logging.",
        prerequisites=("Independent backend/security review", "MON-03 Apple sandbox qualification",
                       "Separate human deployment, migration and payment activation approval"),
        success_signals=("Verified single-owner subscriptions", "Legacy Free quotas unchanged"),
        abort_signals=("Cross-account access", "Environment mismatch", "Invalid verification accepted"),
        rollback="Set APPLE_SUBSCRIPTIONS_ENABLED=0; APIs report SUBSCRIPTIONS_DISABLED and make no Apple requests. Legacy Premium remains unchanged.",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-11-13",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="APPLE_NOTIFICATIONS_ENABLED",
        capability="MON-02-BE-02 internet-facing POST /api/v1/subscription/apple-notifications: App Store Server Notifications V2 are verified, deduplicated and queued for a fresh authoritative Apple status lookup. A notification never grants or removes access by itself. This independent intake gate also authorizes authoritative financial reconciliation; purchase APIs and effective Premium require APPLE_SUBSCRIPTIONS_ENABLED.",
        owner=_OWNER,
        default=False,
        depends_on=("MOBILE_AUTH_ENABLED",),
        observability="apple_reconciliation event=notification|reconcile outcome=<closed code> log lines; apple_notification_receipt and apple_subscription_reconciliation rows. No payload, token or transaction identifier is logged.",
        prerequisites=("BE-02 independent backend/security review and human merge",
                       "BE-02 migration applied after separate human migration/deploy approval",
                       "release-owned revision-bound Apple reconciliation timer qualified and installed under separate approval",
                       "App Store Connect notification URL configured per environment by a human",
                       "MON-03 Apple sandbox qualification of notifications, status lookup freshness and recovery"),
        success_signals=("every accepted notification has exactly one receipt",
                         "reconcile outcomes are APPLIED/SUPERSEDED, not repeated RETRY_EXHAUSTED"),
        abort_signals=("access granted without a fresh status lookup", "cross-account or cross-environment state change",
                       "sustained SUBSCRIPTION_INVALID_EVIDENCE on Apple-originated deliveries"),
        rollback="Set APPLE_NOTIFICATIONS_ENABLED=0; the route answers 404 before any work and Apple retries later. Receipts and pending requests are retained; entitlement is unchanged.",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-11-21",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="APPLE_SANDBOX_FALLBACK_ENABLED",
        capability="MON-BE-APPLE-DUAL-ENV-REVIEW-01: a Production subscription deployment also verifies genuine Apple Sandbox (App Review, TestFlight) purchases. Get Transaction Info runs in Production first and moves to Sandbox only on Apple's TransactionIdNotFoundError (4040010); Sandbox records are verified by a Sandbox-qualified verifier and client, stored under their own environment and count toward entitlement only while ON. Any other configured environment refuses with SUBSCRIPTION_NOT_CONFIGURED.",
        owner=_OWNER,
        default=False,
        depends_on=("APPLE_SUBSCRIPTIONS_ENABLED",),
        observability="`apple_subscription event=sandbox_fallback kind=verify|notification` log line per Sandbox lookup, closed subscription error codes, apple_reconciliation outcome lines and apple_subscription.environment. No transaction, token or payload is logged.",
        prerequisites=("Independent backend/security review and human merge",
                       "APPLE_SUBSCRIPTION_ENVIRONMENT=Production with complete Apple configuration",
                       "Founder acceptance that TestFlight testers obtain Premium from free Sandbox purchases while ON",
                       "Separate human production deployment and payment activation approval"),
        success_signals=("App Review/TestFlight purchase verifies as a Sandbox row",
                         "Production purchases verify without any Sandbox lookup"),
        abort_signals=("sandbox_fallback lines while Production lookups fail (401/429/5xx in error codes)",
                       "A Production apple_subscription row updated with no Production lookup or notification",
                       "Sustained sandbox_fallback kind=notification volume from non-Apple sources"),
        rollback="Set APPLE_SANDBOX_FALLBACK_ENABLED=0; Sandbox rows stop counting toward entitlement immediately, Sandbox transactions verify as not found and Sandbox notifications are rejected. Rows are retained; Production is unchanged.",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-11-27",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="APPLE_PRERELEASE_401_FALLBACK_ENABLED",
        capability="RC2 only, removed with the D1 launch commit. Before an app's first production release Apple refuses Production App Store Server API access. While ON, with a non-empty control list and before APPLE_PRERELEASE_401_FALLBACK_EXPIRES_AT (at most 30 days out at boot), a client verify by a named RC2 purchase subject moves from an exact Production HTTP 401 to the Sandbox lookup. Control accounts, every other account, reconciliation and notifications never use it. Sandbox 401 stays final, and a Sandbox 404 after Production 401 answers temporarily unavailable, not invalid evidence.",
        owner=_OWNER,
        default=False,
        depends_on=("APPLE_SANDBOX_FALLBACK_ENABLED", "APPLE_SUBSCRIPTIONS_ENABLED"),
        observability="Boot line `apple_subscription event=prerelease_401_fallback deadline=0|1`; per lookup moved by a Production 401 `apple_subscription event=sandbox_fallback kind=verify trigger=prerelease_401`, and `event=prerelease_401 outcome=sandbox_auth_rejected|sandbox_not_found|sandbox_error` when Sandbox doesn't answer. The trigger line alone doesn't mean success: read the response status or the row. No subject, transaction or token is logged.",
        prerequisites=("Independent security review of the exact head and human merge",
                       "Named purchase and control lists on a Production deployment with the Sandbox fallback ON",
                       "Founder-set APPLE_PRERELEASE_401_FALLBACK_EXPIRES_AT covering only the approved qualification window",
                       "ASC 1.0 never released: OFF before any App Store submission or release"),
        success_signals=("A named purchase subject's TestFlight purchase verifies as a Sandbox row with trigger=prerelease_401",
                         "Production rows stay 0"),
        abort_signals=("Any trigger=prerelease_401 line after a release or past the deadline",
                       "Any Production row written during the window",
                       "outcome=sandbox_auth_rejected"),
        rollback="Set APPLE_PRERELEASE_401_FALLBACK_ENABLED=0 and redeploy the same SHA, or let the deadline pass; Production 401 is final again. Rows are retained.",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-11-27",
        decision=DECISION_REMOVE,
    ),
    FeatureFlag(
        key="AI_ALLOWANCE_LEDGER_ENABLED",
        capability="MON-02-BE-03A dark AI allowance ledger (Starter grant, reservations) and Bearer GET /api/v1/ai/allowances; no existing route or legacy weekly quota consults it.",
        owner=_OWNER,
        default=False,
        depends_on=("MOBILE_AUTH_ENABLED", "APPLE_SUBSCRIPTIONS_ENABLED"),
        observability="Closed AI_ALLOWANCE_* error codes and the mobile_api HTTP SLIs; allowance_read_failed log line carries an error type and request id only.",
        prerequisites=("PR #436 merged and migration c2b9d0e1f2a3 applied",
                       "BE-03A migration applied after separate human migration/deploy approval",
                       "independent backend/concurrency review",
                       "owner-approved Starter/Premium quantities installed as reviewed configuration (none exist in code)",
                       "BE-03B enforcement wiring reviewed before any user-facing activation"),
        success_signals=("at most one Starter grant per account", "no negative or over-granted bucket",
                         "legacy weekly quotas unchanged"),
        abort_signals=("cross-account balance or reservation", "double consumption for one idempotency key",
                       "allowance reported as unlimited or as zero while unconfigured"),
        rollback="Set AI_ALLOWANCE_LEDGER_ENABLED=0; GET answers 404 before auth and every ledger entry point refuses. Ledger rows are retained; legacy quotas are unaffected.",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-11-13",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED",
        capability="MON-02-BE-03B-01B: native initial Training generation (POST /api/v1/training/plans) is authorized and metered by the AI allowance ledger instead of the legacy weekly quota. The hold is created in the same commit as the operation's dispatch marker and settled once after the terminal commit.",
        owner=_OWNER,
        default=False,
        depends_on=("AI_ALLOWANCE_LEDGER_ENABLED", "APPLE_SUBSCRIPTIONS_ENABLED", "MOBILE_AUTH_ENABLED"),
        observability="Closed AI_ALLOWANCE_* codes on the native training envelope; training_allowance event=settlement_deferred (error code only) and event=expiry_compensation (closed result code only) log lines; ledger rows and training_plan_generation_allowance bindings are the authoritative record.",
        prerequisites=("BE-03B-01B independent review and human merge",
                       "migrations b1e4f5a6c7d8 and e7a1c3d5f9b2 applied after separate human migration/deploy approval",
                       "BE-03B-A1 zero-attempt settlement independent review",
                       "BE-03B-A2-A1 independent review; f8b2d4e6a0c3 migration and compatible retention workers before separate activation approval",
                       "AI_ALLOWANCE_LEDGER_ENABLED ON with an owner-approved AllowancePolicy (none exists in code)",
                       "founder approval of the settlement table (abandoned work consumes except proven zero-attempt expiry correction; UNKNOWN failures use the billed-release cap)",
                       "founder approval of retiring the legacy weekly training quota for metered claims",
                       "mobile handling of AI_ALLOWANCE_* refusals on Training generation"),
        success_signals=("exactly one ledger hold per dispatched metered operation",
                         "no hold without a dispatch marker and no metered dispatch without a hold",
                         "one unit consumed per persisted plan; replays consume nothing"),
        abort_signals=("a second hold or second consumption for one operation",
                       "provider dispatch observed with the ledger refusing",
                       "settlement_deferred volume that does not drain"),
        rollback="Set AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED=0: new claims are unmetered under the legacy quota; claimed-but-undispatched metered operations are refused once and retried unmetered. Existing holds keep settling while the ledger is ON, otherwise they expire as consumed. Bindings are retained.",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-11-17",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="FITX_EXERCISE_PERFORMANCE_HISTORY_ENABLED",
        capability="TD-01 PR2 owner-scoped read-only exercise history and independent v1 capability GETs.",
        owner=_OWNER,
        default=False,
        depends_on=("FITX_WORKOUT_SESSIONS_ENABLED", "MOBILE_AUTH_ENABLED"),
        observability="ExercisePerformanceHistory counter with closed Event vocabulary; bounded failure/source-defect logs and request ID only; existing HTTP SLIs.",
        prerequisites=("TD-01 PR2 exact-head CI, PostgreSQL and G9 qualified",
                       "independent review and human merge approval",
                       "separate G7 staging authorization and qualification",
                       "reviewed selected-exercise consumer and U1/session-linked coverage evidence",
                       "separate environment enablement and telemetry abort-policy approval"),
        success_signals=("canonical recorded sets only", "four coverage states preserved", "owner isolation"),
        abort_signals=("cross-account facts", "no_history with gaps", "legacy history SQL",
                       "invariant_failed", "catalog_unavailable", "unexpected read_failed rate"),
        rollback="Set FITX_EXERCISE_PERFORMANCE_HISTORY_ENABLED=0 and reload host configuration; both GETs return 404 before view auth. No data, schema or cache cleanup.",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-11-01",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="FITX_TRAINING_EXECUTION_CONTEXT_ENABLED",
        capability="Negotiated native checkpoint V2 and private catalog notes; V1 preservation always runs.",
        owner=_OWNER,
        default=False,
        depends_on=("FITX_WORKOUT_SESSIONS_ENABLED",),
        observability="Fixed WorkoutSessionLifecycle context_accepted event on new V2 CAS commits only; no note content telemetry.",
        prerequisites=("migration e1f2a3b4c5d6 applied", "workout sessions readiness green",
                       "TI-01A cross-transport and PostgreSQL qualification green",
                       "TI-01B migration e2f3a4b5c6d7 applied",
                       "TI-01B ownership, deletion and PostgreSQL qualification green"),
        success_signals=("V1 contract unchanged", "one combined checkpoint revision",
                         "one owner/exercise note row", "notes leave checkpoint and plan unchanged"),
        abort_signals=("V1 regression", "context binding or CAS mismatch", "note ownership leak or CAS mismatch"),
        rollback="Set FITX_TRAINING_EXECUTION_CONTEXT_ENABLED=0; retain schema, canonical context and note data. V1 preservation stays active.",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-11-01",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="FITX_TRAINING_INSIGHTS_ENABLED",
        capability="TI-03 read-only deterministic Training Insight route and P1 capability; never writes.",
        owner=_OWNER,
        default=False,
        depends_on=("FITX_TRAINING_EXECUTION_CONTEXT_ENABLED", "FITX_WORKOUT_SESSIONS_ENABLED"),
        observability="Fixed TrainingInsight Event counter (generated/insufficient/not_comparable/unavailable/history_row_excluded).",
        prerequisites=("FITX_TRAINING_EXECUTION_CONTEXT_ENABLED=1 (P1 without P0 is absent)",
                       "ruleset ti_rules_v1 qualified", "TI-03 PostgreSQL and projection qualification green"),
        success_signals=("deterministic insight for fixed completed snapshot", "insufficient_data is common, never fabricated"),
        abort_signals=("unexpected TrainingInsight unavailable rate", "any non-contract token or causal claim"),
        rollback="Set FITX_TRAINING_INSIGHTS_ENABLED=0; no data to clean up. P0 context and V1/V2 storage are unaffected.",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-11-01",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="FITX_MOBILE_TODAY_GUIDANCE_ENABLED",
        capability="LP17-B1 read-only Bearer GET /api/v1/today/guidance over the LP17 Today Guidance read model; OFF answers GET 404 before auth without running the read model (route stays registered).",
        owner=_OWNER,
        default=False,
        depends_on=("MOBILE_AUTH_ENABLED",),
        observability="mobile_today_guidance event=guidance_read_failed error_type=... request_id=... (PII-free) plus mobile_api HttpRequests/HttpLatency SLIs.",
        prerequisites=("MOBILE_AUTH_ENABLED=1 (without it the /api/v1 blueprint is not registered)",
                       "LP17-B1 HTTP, auth and query-budget qualification green",
                       "a reviewed native client that consumes contract_version 1"),
        success_signals=("/api/v1/today unchanged", "no rise in TODAY_GUIDANCE_TEMPORARILY_UNAVAILABLE",
                         "unavailable sources never rendered as zero, empty or rest"),
        abort_signals=("any cross-account fact", "guidance_read_failed outside day rollover",
                       "mobile_api p95 latency regression"),
        rollback="Set FITX_MOBILE_TODAY_GUIDANCE_ENABLED=0; GET answers 404 before auth without running the read model. No schema or data to clean up.",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-11-10",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="FITX_PRODUCT_ANALYTICS_ENABLED",
        capability="First-public privacy-first product analytics v2: GET/PUT /api/v1/analytics/consent (independent optional grant/withdraw), POST /api/v1/analytics/events (strict client observations under the current grant), and post-commit server-authoritative success events into a consent-fenced outbox. First-party pivot (#547 c7284587020): the worker pass persists fenced rows into AxisAI's own first-party event store (atomic with the outbox delete; no vendor, no network) only while ON AND a verified backup expiry bounds retention (`settings.BACKUP_EXPIRY`, None today = capture refused); the PostHog adapter is inactive and unreachable. OFF: routes 404 before auth and every emitter returns without a DB read; retention cleanup, synchronous erasure and the event-age backstop still run every pass.",
        owner=_OWNER,
        default=False,
        depends_on=("MOBILE_AUTH_ENABLED",),
        observability="Fixed product_analytics/mobile_analytics log lines (event + error type only); outbox/erasure row counts; never payloads, subjects or account ids.",
        prerequisites=("Counsel-approved analytics notice, lawful basis, sensitive-inference and transfer assessment",
                       "Executed PostHog EU DPA/SCCs and approved subprocessor list, retention and erasure configuration",
                       "Authorized synthetic PostHog project E2E of the reviewed transport + erasure lifecycle (personless deletion proven)",
                       "Migration 6e25ecb68c09 applied after separate migration/deploy approval",
                       "Reviewed mobile consent UI built with AXISAI_PRODUCT_ANALYTICS_ENABLED=true",
                       "Updated App Store privacy answers and separate activation approval"),
        success_signals=("zero events without a valid current grant",
                         "zero vendor keys outside the catalog allowlist",
                         "withdrawal leaves zero undispatched rows, zero stored events and one terminal erasure receipt"),
        abort_signals=("any event for a withdrawn or expired grant", "any non-allowlisted property on the wire",
                       "any account identifier, content or health value in an event"),
        rollback="Set FITX_PRODUCT_ANALYTICS_ENABLED=0; routes 404, emitters stop. Outbox rows are not dispatched while OFF; consent, erasure and stored event rows are retained and retention/erasure keep running (expand-only).",
        lifecycle=LIFECYCLE_BLOCKED, review_by="2026-12-31", decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="FITX_SUPPORT_MESSAGES_ENABLED",
        capability="Support MVP in-app Help & feedback: POST /api/v1/support/messages stores one owner-scoped, idempotent submission (category, 1..2000-char message, locale, optional allowlisted diagnostics) in AxisAI's own support_message table; the founder reads it with the private `flask support-inbox` CLI. Nothing is emailed or sent to a provider (optional content-free SUPPORT_NOTIFY_EMAIL notice only). OFF: the route answers 404 before auth and the app offers its email fallback.",
        owner=_OWNER,
        default=False,
        depends_on=("MOBILE_AUTH_ENABLED",),
        observability="Fixed mobile_support log lines (event accepted|replayed|conflict|rejected|rate_limited|failed + reference + category + error type + request id); never the message, email, key or diagnostic values.",
        prerequisites=("Migration 61e59cfd56b0 applied after separate migration/deploy approval",
                       "Migration b4e32c7d9a61 (FD-4 optional health consent) applied before any build that sends health_consent",
                       "Founder-verified support@ / privacy@ reception and operator access",
                       "Approved EN/TR Privacy Notice support amendment and retention",
                       "Reviewed mobile build with the Help & feedback sheet composed",
                       "One authorized release-window qualification of real submission and founder read-back",
                       "Separate activation approval"),
        success_signals=("one row per accepted submission; same-key retries create none",
                         "zero message text, email or diagnostics in logs",
                         "rows older than 365 days after last activity are purged daily"),
        abort_signals=("any message text or account email in a log line or provider request",
                       "two rows for one owner and key", "a 202 without a committed row"),
        rollback="Set FITX_SUPPORT_MESSAGES_ENABLED=0; the route 404s and the app falls back to email. Stored rows are kept under their retention and the daily purge keeps running (expand-only).",
        lifecycle=LIFECYCLE_BLOCKED, review_by="2026-12-31", decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="FITX_TRAINING_START_PREVIEW_ENABLED",
        capability="PD2 onboarding training start: GET/PUT /api/v1/training/start (skip decision + canonical calorie read), POST /api/v1/training/plans/general/preview (pure, no write, no AI), POST /api/v1/training/plans?preview=1 (AI candidate staged as the pending GENERATED draft, never committed), POST /api/v1/training/plans/preview/{accept,discard}. OFF: every new route answers 404 before auth and ?preview=1 is refused 404; legacy POST /training/plans and /training/plans/general (without If-Match) are byte-identical.",
        owner=_OWNER,
        default=False,
        depends_on=("MOBILE_AUTH_ENABLED",),
        observability="Existing training_allowance settlement log lines and the generation ledger (TRAINING_PLAN_CANDIDATE_DISCARDED rows), mobile_api HttpRequests/HttpLatency SLIs; no new telemetry.",
        prerequisites=("PD2 exact-head CI and independent review green",
                       "migration for training_start_decision applied after separate human migration/deploy approval",
                       "PD1 canonical pace/calorie target written behind nutrition_day_view.read_daily_calorie_target",
                       "a reviewed mobile client built with AXISAI_TRAINING_START_V2_ENABLED=true",
                       "separate environment enablement approval"),
        success_signals=("one plan per Accept; replays create no plan and no charge",
                         "no training_plan row before Accept",
                         "General/Manual/Skip make zero provider calls"),
        abort_signals=("two plans for one owner", "a plan whose text differs from its accepted preview",
                       "any provider call from General/Manual/Skip"),
        rollback="Set FITX_TRAINING_START_PREVIEW_ENABLED=0; new routes 404, legacy creation paths unchanged. Pending GENERATED previews expire through the existing ledger; the training_start_decision table is retained (expand-only).",
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-12-31",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="WEEKLY_PROGRAM_UI_ENABLED",
        capability=(
            "Renders the read-only weekly-program card on the canonical Plan "
            "page at /training (mount shell + static/weekly_program.js + one "
            "GET /api/training/weekly-program). Presentation only — the "
            "endpoint stays @require_auth in every flag state, and OFF emits "
            "no markup, script, request or whitespace."),
        owner=_OWNER,
        default=False,
        depends_on=(),
        observability=(
            "[TRAINING][WEEKLY_PROGRAM] request_id=... state={neutral|"
            "missing_baseline|populated|error} (2 sites, PII-free) plus the PR1 "
            "HttpRequests/HttpLatency SLIs for the training blueprint."),
        prerequisites=(
            "at least one user with enough WorkoutLog history to produce a "
            "non-neutral recommendation, otherwise the card only ever renders "
            "its insufficient_data state",
            "RUNTIME_METRICS_ENABLED=1 so the training blueprint has a latency "
            "and error baseline to compare against",
        ),
        success_signals=(
            "training blueprint 5xx rate unchanged versus the pre-activation "
            "baseline",
            "/api/training/weekly-program p95 latency within the training "
            "blueprint's existing envelope",
            "state=error absent from the [TRAINING][WEEKLY_PROGRAM] log line",
        ),
        abort_signals=(
            "any state=error occurrence attributable to the card",
            "training blueprint 5xx rate above its pre-activation baseline",
            "/training p95 latency regression",
        ),
        rollback=_rollback("WEEKLY_PROGRAM_UI_ENABLED"),
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-09-01",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="UIUX_TODAY_V2_ENABLED",
        capability=(
            "Historical presentation flag that chose between the PR2 Today "
            "hierarchy (templates/today.html) and the legacy dashboard "
            "(templates/index.html). UX-2 PR4 converged Home on the Today "
            "hierarchy and DELETED the legacy dashboard, so this key remains "
            "in the registry but no longer selects a user-reachable branch: "
            "`/` renders Today at either value. Presentation only; the route "
            "keeps its own @require_auth."),
        owner=_OWNER,
        default=False,
        depends_on=(),
        observability=(
            "PARTIAL — no feature-specific log line or metric exists. Visible "
            "only through the PR1 tracking-blueprint HttpRequests/HttpLatency/"
            "HttpClientErrors SLIs, which cannot separate a Home regression "
            "from any other change on the same blueprint. The env value is not "
            "a Home selector after UX-2 PR4."),
        prerequisites=(
            "none for Home selection — UX-2 PR4 made the Today hierarchy the "
            "production Home without this flag",
            "keep the key registered so /health and the [FLAGS] boot line do "
            "not drift; do not treat a 0/1 flip as a Home change",
        ),
        success_signals=(
            "`/` renders the Today hierarchy regardless of this flag's 0/1 "
            "value",
            "the capabilities the legacy dashboard hosted stay reachable at "
            "their canonical destinations (weight/check-in on Progress, meal "
            "and menu logging on Nutrition, level/XP/quests on Account)",
        ),
        abort_signals=(
            "the legacy dashboard (weight form, BMR/TDEE grid, quick-action "
            "launcher, tip carousel) reappears in production",
            "5xx on the Today route",
        ),
        rollback=(
            "git revert of the UX-2 PR4 Home convergence "
            "(feat(ux): converge Today around daily guidance) and redeploy; "
            "setting UIUX_TODAY_V2_ENABLED=0 does not restore the legacy "
            "dashboard — templates/index.html no longer exists"
        ),
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-10-01",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="UIUX_COACH_PAGE_V2_ENABLED",
        capability=(
            "Renders the hardened Coach destination (templates/coach_v2.html), "
            "which reuses the existing floating widget and guarantees exactly "
            "one interactive Coach instance, instead of the legacy thin /coach "
            "host. Changes no AI prompt, model, streaming protocol, "
            "persistence, rate limit or moderation policy."),
        owner=_OWNER,
        default=False,
        depends_on=(),
        observability=(
            "PARTIAL — no feature-specific log line or metric. Covered "
            "indirectly by the PR1 coach-blueprint HTTP SLIs and the existing "
            "FitX/AI turn metrics, neither of which can attribute a change to "
            "this flag."),
        prerequisites=(
            "RUNTIME_METRICS_ENABLED=1 with a coach-blueprint baseline",
            "a manual check that only one Coach instance mounts on /coach — "
            "double-mount is the specific failure this flag guards against",
            "re-check this flag's signals AFTER UIUX_NAV_V2_ENABLED activates: "
            "the legacy shell has no /coach entry point at all (not a tab, not "
            "a drawer link), so until the new shell promotes Coach to the "
            "primary tier this route is reached only by direct URL and a clean "
            "window here proves less than it appears",
        ),
        success_signals=(
            "coach blueprint 5xx rate and p95 unchanged",
            "no increase in /coach/history request volume per session, which "
            "would indicate a duplicated widget",
        ),
        abort_signals=(
            "duplicated /coach/history fetches",
            "coach blueprint 5xx or p95 regression",
        ),
        rollback=_rollback("UIUX_COACH_PAGE_V2_ENABLED"),
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-10-01",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="UIUX_NAV_V2_ENABLED",
        capability=(
            "Historical presentation flag for the four-destination information "
            "architecture (Today/Plan/Coach/Progress). UX-1 PR2 made that shell "
            "the production chrome; this key remains in the registry but no "
            "longer selects a user-reachable legacy five-tab branch. "
            "Presentation only; every route keeps its own @require_auth."),
        owner=_OWNER,
        default=False,
        depends_on=(),
        observability=(
            "PARTIAL — no feature-specific log line or metric exists. Visible "
            "only through the PR1 per-blueprint HttpRequests/HttpLatency/"
            "HttpClientErrors SLIs, which cannot separate a navigation "
            "regression from any other change on the same blueprint. The env "
            "value is not a chrome selector after UX-1 PR2."),
        prerequisites=(
            "none for chrome selection — UX-1 PR2 made Today/Plan/Coach/"
            "Progress production chrome without this flag",
            "keep the key registered so /health and the [FLAGS] boot line do "
            "not drift; do not treat a 0/1 flip as a shell change",
        ),
        success_signals=(
            "production chrome remains Today · Plan · Coach · Progress "
            "regardless of this flag's 0/1 value",
            "Nutrition and Community routes remain reachable by their locked "
            "URLs (they are not a fifth primary tab)",
        ),
        abort_signals=(
            "legacy five-tab chrome (Home/Nutrition/Training/Progress/Profile) "
            "or a hamburger/drawer reappears in production",
            "Coach missing from primary navigation",
        ),
        rollback=(
            "git revert of the UX-1 PR2 chrome change "
            "(feat(ux): converge global navigation to Product IA) and redeploy; "
            "setting UIUX_NAV_V2_ENABLED=0 does not restore the legacy "
            "five-tab shell"
        ),
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2026-10-01",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="FITX_WORKOUT_SESSIONS_ENABLED",
        capability=(
            "Enables the persisted workout-session lifecycle on BOTH surfaces: "
            "the browser /workout/session/* write routes and the native "
            "/api/v1/training/workout-sessions{,/current,/<ref>/resume,"
            "/<ref>/checkpoint,/<ref>/abandon,/<ref>/complete} write contracts "
            "stop returning 404, and the state resolver emits the additive "
            "contract_version=2 vocabulary (resume/in_progress from a persisted "
            "ACTIVE session). One switch, because 'are workout sessions on?' "
            "must not be two different questions. OFF preserves the "
            "contract_version=1 contract exactly and makes the native surface "
            "absent."),
        owner=_OWNER,
        default=False,
        depends_on=(),
        observability=(
            "[WORKOUT_STATE] anomaly and [WORKOUT_SESSION] log lines (PII-free) "
            "plus the PR1 training-blueprint HTTP SLIs and the "
            "WorkoutSessionLifecycle metric. Its only dimension is Event, from "
            "the fixed started/resumed/checkpointed/abandoned/completed/"
            "revision_conflict vocabulary; it contains no user or session "
            "identity. Requires RUNTIME_METRICS_ENABLED=1."),
        prerequisites=(
            "migration a994f9bed783 applied — the partial unique index "
            "uq_workout_session_active_owner is the at-most-one-ACTIVE-session "
            "invariant, so enabling without it is unsafe",
            "migration f5a6b7c8d9e0 applied — the native execution columns "
            "(checkpoint_revision/checkpoint_data/workout_ref); without them a "
            "native checkpoint cannot be persisted at all",
            "RUNTIME_METRICS_ENABLED=1 with a training-blueprint baseline",
            "staging exercise of the full lifecycle including the "
            "abandoned/stale paths",
        ),
        success_signals=(
            "no is_active_session_owner_violation IntegrityError in logs",
            "no [WORKOUT_STATE] completion_marker_mismatch anomalies",
            "WorkoutSessionLifecycle transition counts remain coherent and "
            "revision_conflict does not spike",
            "clients continue to accept contract_version=2 (additive)",
        ),
        abort_signals=(
            "any unexpected IntegrityError on WorkoutSession",
            "sessions stuck ACTIVE after a completion",
            "contract_version=2 rejected by a released client",
        ),
        rollback=(
            "set FITX_WORKOUT_SESSIONS_ENABLED=0 in the host .env and "
            "`docker compose up -d`. Safe with sessions already persisted: the "
            "read contract ignores those rows, it never deletes them. The "
            "migration is NOT rolled back (expand-only, by design)."),
        lifecycle=LIFECYCLE_STAGING_ONLY,
        review_by="2026-11-01",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="AI_ADAPTIVE_PLAN_CONTEXT",
        capability=(
            "Adds the versioned read-only AdaptivePlan block to the coach "
            "context AND switches the coach system prompt to "
            "ADAPTIVE_COACH_SYSTEM_PROMPT, which removes the older ad-hoc "
            "planning authority and makes AdaptivePlan the single planning "
            "source. Broadest behavioural change of the eight: it alters what "
            "the AI says, on every coach turn, for every user."),
        owner=_OWNER,
        default=False,
        depends_on=(),
        observability=(
            "[COACH][ADAPTIVE_PLAN] log lines (5 sites, PII-free) plus the PR1 "
            "AiProviderCalls/AiProviderLatency/AiRetries SLIs and the existing "
            "FitX/AI turn + token metrics. Output QUALITY is not observable by "
            "any metric — only human review of coach answers can judge it."),
        prerequisites=(
            "staging evaluation of coach answers under both prompts on the "
            "same inputs — no metric can detect a worse answer",
            "RUNTIME_METRICS_ENABLED=1 with an AI provider baseline",
            "AI token-cost baseline recorded, since the block enlarges every "
            "prompt",
        ),
        success_signals=(
            "AI error/retry rate unchanged",
            "prompt token growth within the recorded budget",
            "coach answers judged no worse in the staging evaluation",
        ),
        abort_signals=(
            "AI error or retry rate increase",
            "coach answers contradicting the deterministic plan",
            "prompt token growth beyond budget",
        ),
        rollback=_rollback("AI_ADAPTIVE_PLAN_CONTEXT"),
        lifecycle=LIFECYCLE_STAGING_ONLY,
        review_by="2026-11-01",
        decision=DECISION_RETAIN_EXPERIMENTAL,
    ),
    FeatureFlag(
        key="AI_COACH_PLAN_MUTATION_TOOLS_ENABLED",
        capability=(
            "Publishes six narrow plan-editing tools (replace/add/remove an "
            "exercise, update a prescription, move a day, undo the last change) "
            "to BOTH coach providers and lets the Coach execute them through "
            "app/services/coach_plan_tools, with PR4's server-owned impact "
            "policy and structural confirmation gate. Destructive/schedule/"
            "session-impact writes require confirmation. OFF removes the "
            "command tools, confirmation tools AND refuses execution and "
            "proposal writes."),
        owner=_OWNER,
        default=False,
        # B2: independent. build_coach_system appends PLAN_MUTATION_POLICY to
        # whichever base prompt is active, and nothing in the tool, read or
        # confirmation path reads AI_ADAPTIVE_PLAN_CONTEXT
        # (tests/test_adaptive_coach_b2.py pins the OFF/ON composition).
        depends_on=(),
        observability=(
            "[COACH][PLAN_TOOL] request_id=... tool=... outcome={applied|no_op|"
            "replayed|<bounded error code>} — one PII-free line per tool call "
            "(no arguments, plan, snapshot, reason or operation key). The "
            "durable PlanMutationRecord journal is the authoritative record of "
            "what actually changed, queryable by user and lineage. Existing "
            "FitX/AI turn + token metrics cover the provider side."),
        prerequisites=(
            "migration b3c4d5e6f7a8 applied — the journal, mutation_version and "
            "lineage_id are what make replay, undo and the audit trail work; "
            "enabling without them is unsafe",
            "staging exercise of the full matrix on a real provider: explicit "
            "request, advice-only ('should I swap X?'), ambiguous target, "
            "repeat delivery in one turn, undo, and a provider fallback after "
            "a tool has run",
            "RUNTIME_METRICS_ENABLED=1 with an AI provider baseline",
            "do not activate it in the same window as AI_ADAPTIVE_PLAN_CONTEXT: "
            "the plan-mutation policy is appended to whichever base prompt is "
            "active, so flipping both at once makes a bad answer impossible to "
            "attribute (either order is valid; neither requires the other)",
        ),
        success_signals=(
            "no MUTATION_BUDGET_EXHAUSTED or IDEMPOTENCY_CONFLICT outcomes — "
            "either means the model is calling the tools more than once per "
            "intent",
            "PLAN_STATE_CONFLICT and UNDO_CONFLICT at zero",
            "journal rows with actor='ai_coach' each traceable to a user "
            "message that explicitly asked for that change",
            "AI error/retry rate and coach latency unchanged",
        ),
        abort_signals=(
            "ANY plan change with actor='ai_coach' the user did not explicitly "
            "ask for — proactive edits, advice acted on as instruction, or a "
            "single request applied as several mutations",
            "a mutation applied while the Coach's answer claims none was",
            "undo reversing something other than the newest change",
            "AMBIGUOUS_TARGET followed by a mutation in the same turn (the "
            "model guessed instead of asking)",
        ),
        rollback=(
            "protected R6 actors (production) load this from their revision's "
            "Compose literal, bound to scripts/r6_coach_attestation.py "
            "PLAN_TOOLS_ACTIVE; there it is changed only by a reviewed source "
            "release (a flag-only change refuses boot). Elsewhere: "
            "set AI_COACH_PLAN_MUTATION_TOOLS_ENABLED=0 in the host .env and "
            "`docker compose up -d`; the tools vanish from both provider "
            "schemas and execution is refused. Already-applied mutations are "
            "NOT reverted — they are ordinary versioned plan history and the "
            "user can undo them from the plan surface. Rolling back stops new "
            "AI writes; it does not rewrite past ones."),
        lifecycle=LIFECYCLE_STAGING_ONLY,
        review_by="2026-11-01",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="FITX_COACH_CONVERSATIONS_ENABLED",
        capability=(
            "Coach conversations Phase 1 (#547 c7303802308): native "
            "list/new/open/delete of the owner's Coach conversations "
            "(GET/POST /api/v1/coach/conversations, POST .../<id>/open, "
            "DELETE .../<id>), optional conversation_id on send/history/"
            "plan-confirmation, and conversation-bound pending changes "
            "(a change proposed in one chat never executes or prompts in "
            "another; unbound legacy pending is retired). Zero model calls. "
            "OFF: management routes answer 404 COACH_CONVERSATIONS_UNAVAILABLE. "
            "A send with conversation_id returns legacy 400 COACH_INVALID_REQUEST. "
            "Grants no AI authority."),
        owner=_OWNER,
        default=False,
        depends_on=("MOBILE_AUTH_ENABLED",),
        observability=(
            "mobile_coach event=conversations_* error_type=... request_id=... "
            "(PII-free; never titles, text or ids) plus mobile_api SLIs."),
        prerequisites=(
            "MOBILE_AUTH_ENABLED=1",
            "a reviewed native client of contract "
            "docs/COACH_CONVERSATIONS_PHASE1_CONTRACT.md",
            "synthetic qualification of isolation, delete and pending binding",
        ),
        success_signals=(
            "no cross-account or cross-conversation pending execution",
            "COACH_CONVERSATION_NOT_FOUND only for deleted/foreign ids",
        ),
        abort_signals=(
            "a pending change executed or prompted in another conversation",
            "any cross-account conversation fact",
        ),
        rollback=(
            "Set FITX_COACH_CONVERSATIONS_ENABLED=0: routes answer 404, the "
            "open conversation keeps working for every client. No schema or "
            "data change; conversations stay stored."),
        lifecycle=LIFECYCLE_SHIPPED_DARK,
        review_by="2027-01-15",
        decision=DECISION_ENABLE,
    ),
    FeatureFlag(
        key="AI_COACH_CONVERSATION_CONTEXT",
        capability=(
            "Coach conversations Phase 1 (#547 FD-2/FD-3): replays a bounded "
            "window (2000 estimated tokens, <=8 messages, whole exchanges) of "
            "the turn's OWN conversation to the provider, only rows signed "
            "for conversation context, recorded since the account's last "
            "revoke/Coach-purpose change and whose capabilities are still "
            "granted; display-only server copy becomes fixed markers. "
            "Independent of AI_MEMORY_ENABLED (no summary, no ai.memory). "
            "INACTIVE SOURCE ONLY: effective activation needs counsel "
            "confirmation of the existing recent-conversation disclosure."),
        owner=_OWNER,
        default=False,
        depends_on=(),
        observability=(
            "Existing [AI-USAGE] prompt token telemetry; the window adds no "
            "log line with content."),
        prerequisites=(
            "counsel confirmation of the Coach r2 'recent conversation' "
            "disclosure scope and D1/C8/D2 (founder FD-2)",
            "real-provider retest (FD-10)",
        ),
        success_signals=(
            "clarification follow-ups answered in the same conversation",
            "prompt token growth within the 2000-token history budget",
        ),
        abort_signals=(
            "any replay across conversations or accounts",
            "replay of content recorded before a revoke",
        ),
        rollback=(
            "Set AI_COACH_CONVERSATION_CONTEXT=0: turns run with no history "
            "(the pre-Phase-1 behaviour). Signed context index entries stay "
            "inert in user metadata."),
        lifecycle=LIFECYCLE_BLOCKED,
        review_by="2027-01-15",
        decision=DECISION_RETAIN_EXPERIMENTAL,
    ),
    FeatureFlag(
        key="MOBILE_AUTH_ENABLED",
        capability=(
            "Registers the /api/v1 mobile blueprint and the opaque "
            "server-issued credential flow. Unlike the other seven this is an "
            "ATTACK-SURFACE change, not a presentation change: it exposes "
            "pre-auth endpoints to the internet."),
        owner=_OWNER,
        default=False,
        depends_on=(
            "MOBILE_AUTH_DERIVATION_KEYRING",
            "MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION",
        ),
        observability=(
            "structured _security_event records (10 sites) plus the PR1 "
            "mobile-vs-web client-class split on every HTTP SLI, so mobile "
            "traffic is separable from web traffic in CloudWatch."),
        prerequisites=(
            "PR4 (capacity hardening) merged — NEEDED_FIXES_2026-08-02.md "
            "finding 2: /api/v1/auth/login and /refresh make blocking Cognito "
            "calls (~20s each, ~40s chained) with no concurrency gate and no "
            "thread-reserve accounting, and are reachable pre-auth. Enabling "
            "before that fix hands an unauthenticated caller a way to exhaust "
            "all 8 web threads",
            "derivation keyring provisioned and the active key version present",
            "RUNTIME_METRICS_ENABLED=1 with a capacity baseline",
        ),
        success_signals=(
            "ThreadReserve gauge stays above its floor under mobile load",
            "no rise in HttpOverload (503) on web routes",
            "refresh-family reuse detections at zero",
        ),
        abort_signals=(
            "thread reserve exhausted or HttpOverload on web routes",
            "any refresh-token reuse detection",
            "Cognito call latency saturating the mobile auth path",
        ),
        rollback=(
            "set MOBILE_AUTH_ENABLED=0 in the host .env and "
            "`docker compose up -d`; the /api/v1 blueprint is not registered. "
            "Issued mobile credentials stop being accepted — clients must "
            "re-authenticate when it is turned back on."),
        lifecycle=LIFECYCLE_BLOCKED,
        review_by="2026-10-01",
        decision=DECISION_ENABLE,
        # Keeps its own stricter validator: it also validates credential
        # lifetimes and the derivation keyring, and it must run before the
        # blueprint registration decision. Registering a second parse path here
        # would be exactly the duplicate registry this PR avoids.
        parsed_by=PARSED_BY_MOBILE_CREDENTIALS,
    ),
    FeatureFlag(
        key="FITX_FOOD_SEARCH_ENABLED",
        capability=(
            "Reopens ONLY the native FatSecret text-search journey: "
            "/api/v1/nutrition/foods/search, /foods/fatsecret/<id>/servings and "
            "provider-backed POST /api/v1/nutrition/logs (incl. replay and the "
            "provider-copy repeat). Scoped by request endpoint in "
            "app/services/launch_food_search.py, so barcode lookup, the browser "
            "food blueprint/diary builder, Coach, QR Menu, social suggestions "
            "and workers keep refusing FatSecret exactly as with the flag OFF. "
            "Also lets the worker/deep-health proxy probe run. The submitted "
            "mobile build compiled without AXISAI_FOOD_SEARCH_ENABLED never "
            "calls these routes."),
        owner=_OWNER,
        default=False,
        depends_on=("MOBILE_AUTH_ENABLED",),
        observability=(
            "mobile_nutrition event=food_discovery_failed / log_food_failed "
            "lines (error type + request id only, never the query, food or "
            "macros); /health?deep=1 fatsecret_proxy ok|error|unconfigured "
            "instead of disabled."),
        prerequisites=(
            "FATSECRET_CLIENT_ID/FATSECRET_CLIENT_SECRET present on the host "
            "for the Premier Free key (scope=basic, US dataset)",
            "FATSECRET_BASE_URL set to an https endpoint that reaches "
            "platform.fatsecret.com from an allowlisted egress IP; the public "
            "/fatsecret/rest/server.api nginx location stays closed (R6 #522)",
            "staging E2E: real search → servings → log → diary/day totals, "
            "replay idempotency, provider-down fallback to manual",
            "mobile release built with --dart-define="
            "AXISAI_FOOD_SEARCH_ENABLED=true",
        ),
        success_signals=(
            "FOOD_PROVIDER_UNAVAILABLE 503 rate stays low on search/servings",
            "provider_retention expire_due keeps folding provider rows at 22h",
        ),
        abort_signals=(
            "sustained FOOD_PROVIDER_UNAVAILABLE (key/allowlist/quota)",
            "any FatSecret call observed from Coach, QR Menu or barcode paths",
        ),
        rollback=(
            "set FITX_FOOD_SEARCH_ENABLED=0 in the host .env and "
            "`docker compose up -d`; routes return 404 FOOD_SEARCH_UNAVAILABLE "
            "and clients fall back to manual logging. Already logged entries "
            "stay, and the 24h retention worker keeps expiring them."),
        lifecycle=LIFECYCLE_STAGING_ONLY,
        review_by="2026-12-18",
        decision=DECISION_ENABLE,
    ),
)

# PR1's inventory, now DERIVED rather than hand-maintained. Import site
# (app/config.py) re-exports it, so /health?deep=1 and the [FLAGS] boot log keep
# working unchanged while there is only one list in the codebase.
FEATURE_FLAG_KEYS = tuple(flag.key for flag in ROLLOUT_FLAGS)

FLAGS_BY_KEY = {flag.key: flag for flag in ROLLOUT_FLAGS}


# ── Not rollout flags ──────────────────────────────────────────────────────
# Permanent settings. They are listed here ONLY so the drift test can tell an
# undocumented new rollout flag from a deliberate non-rollout switch. They are
# never reported by feature_flag_state() and have no review date: an emergency
# kill switch that gets "cleaned up" is an incident waiting to happen.
#
# Four categories, because they are not interchangeable and an operator needs to
# know which one they are touching:
CATEGORY_OPERATIONAL = "operational"    # production tuning knob; safe to change
CATEGORY_KILL_SWITCH = "kill_switch"    # default ON; exists to stop an incident
CATEGORY_ENVIRONMENT = "environment"    # environment identity / boot mode
CATEGORY_ESCAPE_HATCH = "escape_hatch"  # weakens a safety property; incident-only
NON_ROLLOUT_CATEGORIES = (
    CATEGORY_OPERATIONAL, CATEGORY_KILL_SWITCH,
    CATEGORY_ENVIRONMENT, CATEGORY_ESCAPE_HATCH,
)

# Name kept for continuity: this is every boolean env key in the application
# package that is deliberately NOT a rollout flag.
OPERATIONAL_BOOLEAN_KEYS = {
    "AI_PLAN_QUOTA_ENABLED": CATEGORY_OPERATIONAL,
    "AI_CHAT_QUOTA_ENABLED": CATEGORY_OPERATIONAL,
    "BEDROCK_ENABLED": CATEGORY_OPERATIONAL,
    "BEDROCK_PROMPT_CACHE": CATEGORY_OPERATIONAL,
    "AI_METRICS_ENABLED": CATEGORY_OPERATIONAL,
    "RUNTIME_METRICS_ENABLED": CATEGORY_OPERATIONAL,
    "LOGIN_FAIL_CLOSED": CATEGORY_KILL_SWITCH,
    "AI_MEMORY_ENABLED": CATEGORY_KILL_SWITCH,
    "AI_CACHE_ENABLED": CATEGORY_KILL_SWITCH,
    "AI_RECOVERY_ENABLED": CATEGORY_KILL_SWITCH,
    "AI_SPEND_GUARD_ENABLED": CATEGORY_KILL_SWITCH,
    # Environment identity and boot mode. Not tuning knobs and not rollout
    # candidates: they answer "which environment is this?", not "is this feature
    # on?". Flipping one in production changes the security posture of the whole
    # process, not the behaviour of one capability.
    "FLASK_DEBUG": CATEGORY_ENVIRONMENT,
    "FLASK_ENV": CATEGORY_ENVIRONMENT,
    "FITX_SKIP_DB_INIT": CATEGORY_ENVIRONMENT,
    # Protected controller-owned boot/admission modes, not rollout switches.
    "R6_REGISTRATION_ADMISSION": CATEGORY_ENVIRONMENT,
    "R6_RUNTIME_ADMISSION": CATEGORY_ENVIRONMENT,
    # Escape hatches: each one deliberately disables a safety property, and each
    # exists for a documented incident procedure. They must never be staged,
    # rolled out, or "enabled to see what happens".
    "FATSECRET_ALLOW_INSECURE": CATEGORY_ESCAPE_HATCH,   # allows non-https base URL
    "FITX_DB_AUTO_UPGRADE": CATEGORY_ESCAPE_HATCH,       # disables boot migrations
    "FITX_DB_UPGRADE_FAIL_OPEN": CATEGORY_ESCAPE_HATCH,  # boots past a failed migration
}


# ── Cross-repository lifecycle entries ─────────────────────────────────────
@dataclass(frozen=True)
class CrossRepositoryFlag:
    """A flag this backend can neither read nor change.

    Recorded so it has an owner, a review date and a decision — NOT so the
    backend can pretend to control it.
    """

    key: str
    repository: str
    declared_in: str
    mechanism: str
    capability: str
    owner: str
    depends_on: tuple
    rollback: str
    lifecycle: str
    review_by: str
    decision: str


CROSS_REPOSITORY_FLAGS = (
    CrossRepositoryFlag(
        key="AXISAI_NATIVE_AUTH_ENABLED",
        repository="axisai-mobile (Flutter)",
        declared_in="lib/core/config/native_auth_rollout.dart",
        mechanism=(
            "Dart bool.fromEnvironment compile-time constant, baked in at "
            "`flutter build --dart-define`. The backend cannot read it, flip it "
            "or roll it back, and a released binary keeps whatever value it was "
            "compiled with. NO backend runtime-control mechanism exists for it "
            "and none will be built: that would be a promise this process "
            "cannot honour."),
        capability="Selects the native-auth path in the Flutter client.",
        owner=_OWNER,
        depends_on=("MOBILE_AUTH_ENABLED",),
        rollback=(
            "ship a new build compiled with the flag off and wait for client "
            "adoption — there is no server-side switch. Plan rollback in "
            "release-cycle time, not in seconds."),
        lifecycle=LIFECYCLE_BLOCKED,
        review_by="2026-10-01",
        decision=DECISION_ENABLE,
    ),
)


# ── Resolution ─────────────────────────────────────────────────────────────
def resolve_rollout_flags(environ):
    """Resolve every registry-parsed rollout flag from ``environ``.

    Returns a ``{key: bool}`` mapping ready for ``app.config.update``. Flags
    owned by another validator (``parsed_by`` != registry) are skipped — they
    write their own key.

    Every malformed key is collected before raising, so an operator with two bad
    values fixes both in one pass instead of discovering the second on the next
    failed deploy.
    """
    resolved = {}
    invalid = []
    for flag in ROLLOUT_FLAGS:
        if flag.parsed_by != PARSED_BY_REGISTRY:
            continue
        try:
            resolved[flag.key] = parse_bool_flag(
                flag.key, environ.get(flag.key), default=flag.default)
        except FeatureFlagConfigurationError:
            invalid.append(flag.key)
    if invalid:
        raise FeatureFlagConfigurationError(
            "invalid feature flag values: " + ", ".join(sorted(invalid))
            + " (each must be set to exactly '0' or '1', or left unset)")
    return resolved
