"""Vendor and retention configuration, validated strictly and fail-closed.

Nothing here has a production default. Missing or malformed vendor values
mean "no vendor transport" (dispatch and vendor erasure do not run; rows stay
in AxisAI's database under the hard outbox ceiling). Missing retention values
mean the corresponding optional purge does not run. Retention values are
APPROVAL-PENDING proposals (docs/product-analytics-v2/RETENTION.md); this
module only enforces their technical bounds.

Destinations are code constants. The active one is ``DESTINATION`` =
``first_party`` (AxisAI's own store, #547 c7284587020); the inactive PostHog
adapter's configuration only selects the region, and ``eu`` is the only
accepted value.
"""
import re
from dataclasses import dataclass
from datetime import timedelta

from app.services.product_analytics import longitudinal

REGION = "PRODUCT_ANALYTICS_POSTHOG_REGION"
PROJECT_TOKEN = "PRODUCT_ANALYTICS_POSTHOG_PROJECT_TOKEN"
PROJECT_ID = "PRODUCT_ANALYTICS_POSTHOG_PROJECT_ID"
PERSONAL_API_KEY = "PRODUCT_ANALYTICS_POSTHOG_PERSONAL_API_KEY"
CONNECT_TIMEOUT = "PRODUCT_ANALYTICS_HTTP_CONNECT_TIMEOUT_SECONDS"
READ_TIMEOUT = "PRODUCT_ANALYTICS_HTTP_READ_TIMEOUT_SECONDS"
OUTBOX_MAX_AGE = "PRODUCT_ANALYTICS_OUTBOX_MAX_AGE_HOURS"
RECEIPT_RETENTION = "PRODUCT_ANALYTICS_ERASURE_RECEIPT_RETENTION_DAYS"
ERASURE_OVERDUE = "PRODUCT_ANALYTICS_ERASURE_OVERDUE_DAYS"
SUBJECT_MAX_AGE = "PRODUCT_ANALYTICS_SUBJECT_MAX_AGE_DAYS"

#: Absolute ceiling for an undispatched outbox row, independent of config.
OUTBOX_HARD_CEILING = timedelta(hours=48)
OUTBOX_CLEANUP_AGE = timedelta(hours=47)
CLEANUP_MARGIN = timedelta(days=1)
#: Founder decision (2026-11-28): raw events at the vendor live at most 90
#: days INCLUDING deletion lag. Capture is refused unless the configured
#: rotation and overdue alarm fit inside it (``retention_bounded``).
RAW_RETENTION_CEILING = timedelta(days=90)
#: Client events may be backdated by up to one day (catalog envelope), so an
#: event can be this much older than the subject it was sent under.
CLIENT_BACKDATE = timedelta(days=1)
#: Time reserved after the overdue alarm for a human to escalate a stuck
#: vendor deletion before the ceiling is reached.
ESCALATION_MARGIN = timedelta(days=7)
DEFAULT_CONNECT_TIMEOUT = 3.0
DEFAULT_READ_TIMEOUT = 10.0
_TOKEN = re.compile(r"phc_[A-Za-z0-9]{20,80}")
_PERSONAL = re.compile(r"phx_[A-Za-z0-9]{20,100}")
_PROJECT = re.compile(r"[1-9][0-9]{0,11}")


@dataclass(frozen=True)
class VendorSettings:
    project_token: str
    project_id: str | None
    personal_api_key: str | None
    connect_timeout: float
    read_timeout: float

    @property
    def can_erase(self):
        return self.project_id is not None and self.personal_api_key is not None

    def __repr__(self):  # never render secrets
        return (f"VendorSettings(region=eu, erasure={'yes' if self.can_erase else 'no'}, "
                f"timeouts=({self.connect_timeout},{self.read_timeout}))")


@dataclass(frozen=True)
class RetentionPolicy:
    outbox_max_age: timedelta
    receipt_retention: timedelta | None
    erasure_overdue: timedelta | None
    subject_max_age: timedelta | None = None


def _text(config, key):
    value = config.get(key)
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _bounded(config, key, low, high, default=None, cast=float):
    raw = config.get(key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    try:
        value = cast(raw)
    except (TypeError, ValueError):
        return None
    if isinstance(value, bool) or not (low <= value <= high):
        return None
    return value


def vendor_settings(config):
    """Complete, valid capture AND erasure settings, or None (fail closed)."""
    if _text(config, REGION) != "eu":
        return None
    token = _text(config, PROJECT_TOKEN)
    if token is None or not _TOKEN.fullmatch(token):
        return None
    connect = _bounded(config, CONNECT_TIMEOUT, 0.5, 5.0, DEFAULT_CONNECT_TIMEOUT)
    read = _bounded(config, READ_TIMEOUT, 1.0, 15.0, DEFAULT_READ_TIMEOUT)
    if connect is None or read is None:
        return None
    project = _text(config, PROJECT_ID)
    personal = _text(config, PERSONAL_API_KEY)
    if not (project and _PROJECT.fullmatch(project) and personal and _PERSONAL.fullmatch(personal)):
        # Review B-1: never capture what could not be erased. Incomplete
        # erasure credentials mean no transport at all (fail closed).
        return None
    return VendorSettings(token, project, personal, connect, read)


def retention_policy(config):
    hours = _bounded(config, OUTBOX_MAX_AGE, 1, 48, cast=int)
    receipt = _bounded(config, RECEIPT_RETENTION, 1, 400, cast=int)
    overdue = _bounded(config, ERASURE_OVERDUE, 1, 90, cast=int)
    rotation = _bounded(config, SUBJECT_MAX_AGE, 7, 400, cast=int)
    return RetentionPolicy(
        outbox_max_age=timedelta(hours=hours) if hours else OUTBOX_HARD_CEILING,
        receipt_retention=timedelta(days=receipt) if receipt else None,
        erasure_overdue=timedelta(days=overdue) if overdue else None,
        subject_max_age=timedelta(days=rotation) if rotation else None)


def retention_bounded(policy):
    """True only if rotation and the overdue alarm are configured and

    rotation + client backdate + overdue alarm + escalation margin <= ceiling.

    This bounds what AxisAI controls; whether the vendor really deletes within
    the overdue window is unverified until G5 (RETENTION.md)."""
    if policy.subject_max_age is None or policy.erasure_overdue is None:
        return False
    return (policy.subject_max_age + CLIENT_BACKDATE + policy.erasure_overdue
            + ESCALATION_MARGIN) <= RAW_RETENTION_CEILING


#: Founder FD-7(a): Model L subjects rotate at most this long after issue,
#: whatever the (Model C) rotation configuration says. EFFECTIVE until an
#: accepted longitudinal budget exists (``longitudinal.ACCEPTED``, None).
L_SUBJECT_CEILING = timedelta(days=60)


def l_subject_ceiling():
    """The effective Model L subject ceiling (``L_SUBJECT_CEILING`` while no
    longitudinal budget is accepted; #547 c7275400046)."""
    return longitudinal.subject_ceiling(L_SUBJECT_CEILING)


def l_raw_retention_days(policy):
    """Whole days of raw vendor retention AxisAI bounds for Model L, or None.

    Same composition as ``retention_bounded`` with the L rotation ceiling:
    rotation + backdate + overdue alarm + escalation margin. None (unbounded,
    ``model_l.decide`` refuses) without an overdue alarm."""
    if policy.erasure_overdue is None:
        return None
    ceiling = l_subject_ceiling()
    rotation = (ceiling if policy.subject_max_age is None
                else min(policy.subject_max_age, ceiling))
    total = rotation + CLIENT_BACKDATE + policy.erasure_overdue + ESCALATION_MARGIN
    return -(-total // timedelta(days=1))   # ceiling in whole days


# ── First-party destination (#547 c7284587020 F1/F3) ─────────────────────────

#: The ONE analytics destination. A code constant: no env, config or request
#: channel. ``first_party`` = AxisAI's own PostgreSQL store
#: (``product_analytics.store``); the PostHog transport, wire and vendor
#: erasure steps are kept in source but are never built or called while this
#: is ``first_party`` (gate tests).
FIRST_PARTY = "first_party"
#: The INACTIVE vendor adapter's name. Only tests that qualify that adapter
#: select it (by monkeypatching ``DESTINATION``); no runtime channel can.
POSTHOG = "posthog"
DESTINATION = FIRST_PARTY

#: Verified maximum time a DELETED analytics row can survive in any AxisAI
#: backup copy (RDS automated backups/PITR, manual RDS/EBS snapshots, any
#: replica), or ``None`` while that is unverified. NONE today: manual snapshots
#: have no automatic expiry (docs/BACKUP_RESTORE_REDELETION_RUNBOOK.md) and the
#: automated-backup window has not been read back. ``None`` means unbounded, so
#: every first-party capture refuses (``first_party_bounded`` False, Model L
#: ``decide`` sees no raw budget). Binding it is a reviewed source change that
#: carries the read-back evidence reference; it is never guessed.
#: Year-end activation A: fresh C5 at e3d6b93f, qualification epoch
#: 2026-12-08T13:08:36Z (evidence SHA256SUMS 348dc3e9, c5.json 8ff42c76,
#: #547 c7519823814); publish path per the 12-05 C6 (receipt 922369385b).
BACKUP_EXPIRY = timedelta(days=14)
#: Live-copy slack after the subject's own age: the event-age backstop runs at
#: most once per pass, so a row can outlive its cutoff by this margin.
LOCAL_CLEANUP_MARGIN = timedelta(days=2)


def _backup_expiry():
    value = BACKUP_EXPIRY
    if type(value) is not timedelta or value < timedelta(0):
        return None
    return value


#: Phase 2 (#547 c7351386168; Privacy §8A "no later than 60 days"): the
#: longest Model C subject rotation capture accepts. A configured rotation
#: above it (or none) halts capture, so the 63-day live window holds whatever
#: the environment says (review P3-1). Code constant.
C_SUBJECT_CEILING = timedelta(days=60)


def c_subject_age(policy):
    """First-party deletion bound even when the collection policy is invalid."""
    return min(policy.subject_max_age or C_SUBJECT_CEILING, C_SUBJECT_CEILING)


def subject_cleanup_age(hard_age):
    return min(hard_age, C_SUBJECT_CEILING - CLEANUP_MARGIN)


def event_cleanup_ages(policy):
    return {model: age - CLEANUP_MARGIN for model, age in event_age_limits(policy).items()}


def first_party_bounded(policy):
    """True only if Model C raw retention in the first-party store, INCLUDING
    backup copies, provably fits the 90-day ceiling:

    rotation (<= 60 d) + client backdate + cleanup margin + verified backup
    expiry <= ceiling.

    No vendor overdue/escalation term: erasure is synchronous and local. False
    (capture halted) without a rotation, with a rotation above 60 days or
    without a verified backup expiry."""
    backup = _backup_expiry()
    if (policy.subject_max_age is None or backup is None
            or policy.subject_max_age > C_SUBJECT_CEILING):
        return False
    return (policy.subject_max_age + CLIENT_BACKDATE + LOCAL_CLEANUP_MARGIN + backup
            <= RAW_RETENTION_CEILING)


def l_raw_retention_days_first_party(policy):
    """Whole days of raw Model L retention in the first-party store, INCLUDING
    backup copies, or None (unbounded: ``model_l.decide`` refuses).

    Effective Model L rotation (``l_subject_ceiling``, capped by the configured
    rotation) + client backdate + cleanup margin + verified backup expiry."""
    backup = _backup_expiry()
    if backup is None:
        return None
    ceiling = l_subject_ceiling()
    rotation = (ceiling if policy.subject_max_age is None
                else min(policy.subject_max_age, ceiling))
    total = rotation + CLIENT_BACKDATE + LOCAL_CLEANUP_MARGIN + backup
    return -(-total // timedelta(days=1))


def l_capture_retention_days(policy):
    """The Model L raw-retention days for the ACTIVE destination (emit and
    dispatch both decide with this one value)."""
    if DESTINATION == FIRST_PARTY:
        return l_raw_retention_days_first_party(policy)
    return l_raw_retention_days(policy)


def event_age_limits(policy):
    """Event-age backstop per model for the first-party store: no stored row
    may be older than its model's longest possible subject life + backdate +
    cleanup margin, whatever capture or rotation did. Always defined (deletion
    never waits for an accepted budget):

    * Model L: the EFFECTIVE Model L subject ceiling (60 d frozen, or an
      accepted longitudinal subject age) + 1 d + 2 d.
    * Model C: capped first-party rotation + 1 d + 2 d (at most 63 days).
    """
    l_age = l_subject_ceiling() + CLIENT_BACKDATE + LOCAL_CLEANUP_MARGIN
    c_age = c_subject_age(policy) + CLIENT_BACKDATE + LOCAL_CLEANUP_MARGIN
    return {"l": l_age, "c": c_age}


# ── Phase 2 reporting retention (#547 c7351386168 F3/P2-5) ───────────────────

#: Live retention of the internal access audit rows (written by ``store``),
#: or ``None`` while the all-copy audit bound is unverified. NONE: the audit
#: is never purged AND reporting is refused (``reporting``), because an access
#: audit without an accepted finite bound is not an approved audit. Binding it
#: (at most 90 days all copies, minus the verified copy duration) is part of
#: the activation delta; it is never guessed.
#: FD-7 (founder, 12-03): 59 days, under the 60-day live ceiling. Bound by the
#: operational binding overlay (FD-12 packet a0e4c24c §5). Reporting still
#: refuses until the fence opens and the access plane is bound.
ADMIN_AUDIT_RETENTION = timedelta(days=59)
ADMIN_AUDIT_CEILING = timedelta(days=60)
#: Hard cap on any report window, independent of configuration.
REPORT_MAX_DAYS = 90


def admin_audit_retention():
    value = ADMIN_AUDIT_RETENTION
    if (type(value) is not timedelta or value <= timedelta(0)
            or value > ADMIN_AUDIT_CEILING):
        return None
    return value


def report_window_days(policy):
    """Largest report window: the live Model C event window (rotation + backdate
    + cleanup margin, at most 63 days), in whole days."""
    limit = event_age_limits(policy)["c"]
    return min(REPORT_MAX_DAYS, -(-limit // timedelta(days=1)))
