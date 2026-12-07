"""In-app Help & feedback: the ONE owner of ``support_message`` (Support MVP).

Founder disposition AXISAI-LAUNCH-SUPPORT-AND-FEEDBACK-IMPLEMENTATION-02:

* FD-S2 - Resend is not established as authorized for arbitrary support
  content (US storage, no KVKK standard contract), so a submission is stored
  first-party in AxisAI's existing PostgreSQL and is never emailed, forwarded
  or sent to any provider. The founder reads it through the private
  ``flask support-inbox`` CLI on the existing host session and answers from the
  support mailbox to the account email.
* FD-S3 - the free text is treated as potentially sensitive: nothing here logs
  the message, the account email, the idempotency key or diagnostic values,
  and nothing links a submission to product analytics.
* Retention (Support founder receipt 10, 4 Dec 2026): a message is erased
  before ``retain_until``, 12 calendar months after receipt or after the last
  substantive communication the founder records (``record_communication``;
  a manually sent reply is anchored by its send time and never copied here).
  Administrative close, holds, their release and automated work never move
  the deadline. ``purge_expired`` runs in the daily maintenance pass, which the
  worker triggers without user traffic, and erases ``DEADLINE_MARGIN`` ahead
  of the deadline so missed or failed runs still finish in time.
* Earlier erasure: on request (``erase``/``erase_owner``) or with the account
  (``_purge_user`` -> ``record_account_erasure``). Each leaves a minimal
  mailbox locator (references + email digest, no content) until the founder
  records the mailbox sweep. The restricted rights register owns replay;
  the worker only logs an aggregate count.
* Legal hold: ``place_hold`` copies only the scoped fields needed for one
  documented matter into ``support_legal_hold`` (legal basis, scope,
  reviewer, release trigger). The copy has no owner FK: it survives account
  erasure and the message's retention without blocking either, and
  ``release_hold`` deletes it.
* FD-S4 - an acceptance means "committed to the support store", which is
  exactly what the 202 says; no reply time is promised.
* FD-4 (AXISAI-YEAR-END-PRIVACY-FOUNDER-DECISIONS-02) - ordinary Support needs
  no consent. An optional, unticked box lets a user who needs to include
  health information give specific explicit consent (KVKK Art. 6(3)(a)),
  limited to answering that request. A ticked box sends ``health_consent`` =
  ``HEALTH_CONSENT_VERSION``; the version is stored with the message and
  shown to the founder, who handles the message by ``HANDLING`` (WS-C 02 §3):
  without consent, answer without the health information and erase the
  message early. The value is never logged.

Idempotency is owner-scoped and lasts as long as the row: a retry with the
same key and the same body returns the original receipt (never a second row),
the same key with a different body is a conflict, and there is no provider
idempotency window that could expire under a blind retry.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import unicodedata
import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (SupportErasureLocator, SupportHealthConsent, SupportLegalHold,
                        SupportMessage)

_log = logging.getLogger(__name__)

FLAG = "FITX_SUPPORT_MESSAGES_ENABLED"
RETENTION_MONTHS = 12
#: Erase this far ahead of the deadline: the daily pass may miss or fail five
#: consecutive days (allowing for the daily lock's drift of up to a day) and
#: every message is still gone before ``retain_until``.
DEADLINE_MARGIN = timedelta(days=7)
MAX_MESSAGE_CHARS = 2000
CATEGORIES = ("suggestion", "issue", "complaint", "help")
LOCALES = ("tr", "en")
STATUSES = ("new", "read", "closed")
#: Fields a hold may copy as evidence; ``reference`` is always kept.
HOLD_FIELDS = ("category", "locale", "created_at", "message", "diagnostics", "account_id",
               "reply_to", "health_consent")
FEATURES = ("coach", "food_search", "plan", "workout", "settings", "account")
#: The only accepted value of the optional ``health_consent`` key (FD-4). A new
#: consent text needs a new version here and in the mobile build.
HEALTH_CONSENT_VERSION = "support-health-consent-v1"
#: The founder's handling rule per consent state (WS-C 02 §3), shown by the CLI.
HANDLING = {
    "v1": ("Health consent v1: use any health information only to answer this request. "
           "Do not quote it back, forward it or copy it into another system, Coach or "
           "analytics."),
    "none": ("No health consent: answer without using any health information in this "
             "message. If it is needed, ask the user to resend with the optional consent "
             "box ticked. If the message contains health information, erase it early "
             "(support-inbox delete with a register entry) once it is answered or resent."),
}

_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{16,64}$")
_REFERENCE_RE = re.compile(r"^S-[0-9A-F]{8}$")
# Exact allowlist of optional, disclosed technical details (FD-S5: OFF by
# default on the client, listed to the user before sending).
_DIAGNOSTICS = {
    "app_version": re.compile(r"^[0-9]{1,3}(\.[0-9]{1,3}){1,3}$"),
    "build": re.compile(r"^[0-9]{1,8}$"),
    "platform": re.compile(r"^(ios|android)$"),
    "feature": re.compile(r"^(" + "|".join(FEATURES) + r")$"),
    "error_code": re.compile(r"^[a-z0-9_]{1,64}$"),
    "request_id": re.compile(r"^[0-9a-f]{16}$"),
}
_REQUEST_KEYS = frozenset({"category", "message", "locale", "diagnostics", "health_consent"})
_REQUIRED_KEYS = frozenset({"category", "message", "locale"})


class InvalidSubmission(ValueError):
    """The body is not an accepted support submission (never echoed)."""


class InvalidCommunication(ValueError):
    """A recorded communication time before the current anchor or in the future."""


class IdempotencyConflict(Exception):
    """The key was already used by this owner for a different submission."""


@dataclass(frozen=True)
class Receipt:
    reference: str
    accepted_at: datetime
    replayed: bool


def valid_key(raw):
    return isinstance(raw, str) and bool(_KEY_RE.fullmatch(raw))


def normalize_message(raw):
    """NFC, LF line ends, C0/C1 controls (except LF and TAB) removed, trimmed.

    Raises InvalidSubmission for a non-string, an empty or symbol-only text
    (no letter or digit in any script) and anything over 2,000 characters."""
    if not isinstance(raw, str):
        raise InvalidSubmission("message")
    text = unicodedata.normalize("NFC", raw.replace("\r\n", "\n").replace("\r", "\n"))
    text = "".join(ch for ch in text
                   if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cs"))
    text = text.strip()
    if not text or len(text) > MAX_MESSAGE_CHARS:
        raise InvalidSubmission("message")
    if not any(ch.isalnum() for ch in text):
        raise InvalidSubmission("message")
    return text


def parse(body):
    """Validate one request body into canonical fields, or raise."""
    if not isinstance(body, dict) or not _REQUIRED_KEYS <= set(body) <= _REQUEST_KEYS:
        raise InvalidSubmission("shape")
    category, locale = body["category"], body["locale"]
    if category not in CATEGORIES or locale not in LOCALES:
        raise InvalidSubmission("enum")
    message = normalize_message(body["message"])
    diagnostics = body.get("diagnostics")
    if diagnostics is not None:
        if (not isinstance(diagnostics, dict) or not diagnostics
                or not set(diagnostics) <= set(_DIAGNOSTICS)
                or any(not isinstance(value, str) or not _DIAGNOSTICS[key].fullmatch(value)
                       for key, value in diagnostics.items())):
            raise InvalidSubmission("diagnostics")
        diagnostics = dict(sorted(diagnostics.items()))
    fields = {"category": category, "locale": locale, "message": message,
              "diagnostics": diagnostics}
    if "health_consent" in body:
        # Exact value only; absent means no consent. The key is added ONLY when
        # present, so an unticked body keeps the pre-FD-4 payload digest and a
        # replay from builds 101125/101126 still matches its original receipt.
        if type(body["health_consent"]) is not str \
                or body["health_consent"] != HEALTH_CONSENT_VERSION:
            raise InvalidSubmission("health_consent")
        fields["health_consent"] = HEALTH_CONSENT_VERSION
    return fields


def _consent_state(row):
    consent = row.health_consent
    return "v1" if consent is not None and consent.version == HEALTH_CONSENT_VERSION else "none"


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _payload_digest(fields):
    return _digest(json.dumps(fields, sort_keys=True, ensure_ascii=False,
                              separators=(",", ":")))


def _new_reference():
    return "S-" + secrets.token_hex(4).upper()


def submit(owner_id, key, fields, now=None):
    """Commit one submission for ``owner_id`` exactly once per key.

    Returns a Receipt. Raises IdempotencyConflict when the key already names a
    different body for this owner. Any database failure propagates after a
    rollback; the caller answers 503 and the client keeps the draft and key."""
    now = now or datetime.utcnow()
    key_digest = _digest(key)
    payload_digest = _payload_digest(fields)
    existing = _find(owner_id, key_digest)
    if existing is not None:
        return _replay(existing, payload_digest)
    for _ in range(3):
        row = SupportMessage(
            user_id=owner_id, reference=_new_reference(), key_digest=key_digest,
            payload_digest=payload_digest, category=fields["category"],
            locale=fields["locale"], message=fields["message"],
            diagnostics=fields["diagnostics"], status="new", created_at=now,
            last_substantive_at=now, retain_until=deadline(now))
        if fields.get("health_consent") is not None:
            # Same transaction as the message: both commit or neither does.
            row.health_consent = SupportHealthConsent(version=fields["health_consent"])
        db.session.add(row)
        try:
            db.session.commit()
            return Receipt(row.reference, row.created_at, False)
        except IntegrityError:
            db.session.rollback()
            existing = _find(owner_id, key_digest)
            if existing is not None:      # a concurrent retry won the key
                return _replay(existing, payload_digest)
            # Otherwise a reference collision (32 random bits): mint again.
    raise RuntimeError("support reference allocation failed")


def known_receipt(owner_id, key, fields):
    """The original receipt when this owner already used ``key`` for this
    body, None for a new key; IdempotencyConflict for a different body.

    The route asks this BEFORE the rate limit, so an honest retry of a
    committed submission always answers its original receipt and never
    consumes, or is refused by, the per-owner limits."""
    existing = _find(owner_id, _digest(key))
    if existing is None:
        return None
    return _replay(existing, _payload_digest(fields))


def _find(owner_id, key_digest):
    return SupportMessage.query.filter_by(user_id=owner_id, key_digest=key_digest).first()


def _replay(row, payload_digest):
    if not secrets.compare_digest(row.payload_digest, payload_digest):
        raise IdempotencyConflict()
    return Receipt(row.reference, row.created_at, True)


def notify_operator(send=None):
    """Optional content-free notice that a message is waiting. Never raises.

    Off unless ``SUPPORT_NOTIFY_EMAIL`` is set. The text is fixed: no category,
    reference, account, address or message, so the provider learns nothing
    about the submission beyond the fact of one."""
    from app import config as app_config
    to = getattr(app_config, "SUPPORT_NOTIFY_EMAIL", "")
    if not to:
        return False
    try:
        if send is None:
            from app.services.email_service import send_text_email as send
        return bool(send(to, "AxisAI: a support message is waiting",
                         "A new in-app support message is waiting.\n"
                         "Read it with the private support inbox command on the host.\n"))
    except Exception as error:
        _log.warning("support_inbox event=notify_failed error_type=%s", type(error).__name__)
        return False


# ── Founder-only access (CLI on the existing host session) ──

def _row(reference):
    if not isinstance(reference, str) or not _REFERENCE_RE.fullmatch(reference):
        return None
    return SupportMessage.query.filter_by(reference=reference).first()


def summaries(status=None, limit=50):
    """Content-free listing: no text, account id or address."""
    query = SupportMessage.query
    if status is not None:
        query = query.filter_by(status=status)
    rows = query.order_by(SupportMessage.created_at.desc()).limit(limit).all()
    return [{"reference": row.reference, "category": row.category, "locale": row.locale,
             "status": row.status, "created_at": row.created_at.isoformat(timespec="seconds"),
             "retain_until": row.retain_until.isoformat(timespec="seconds"),
             "chars": len(row.message), "has_diagnostics": bool(row.diagnostics),
             "health_consent": _consent_state(row)}
            for row in rows]


def open_message(reference):
    """The full message for the founder's terminal; marks a new one read
    (an administrative step: the deadline does not move)."""
    from app.models import User
    row = _row(reference)
    if row is None:
        return None
    if row.status == "new":
        row.status = "read"
        db.session.commit()
    owner = db.session.get(User, row.user_id)
    return {"reference": row.reference, "category": row.category, "locale": row.locale,
            "status": row.status, "created_at": row.created_at.isoformat(timespec="seconds"),
            "last_substantive_at": row.last_substantive_at.isoformat(timespec="seconds"),
            "retain_until": row.retain_until.isoformat(timespec="seconds"),
            "account_id": row.user_id, "reply_to": owner.email if owner else None,
            "diagnostics": row.diagnostics, "health_consent": _consent_state(row),
            "message": row.message}


def deadline(anchor):
    """``RETENTION_MONTHS`` calendar months after ``anchor`` (naive UTC).

    Same day and time of the target month; a day that month does not have
    clamps to its last day (29 Feb 2028 -> 28 Feb 2029, 31 Mar -> 31 Mar)."""
    month0 = anchor.month - 1 + RETENTION_MONTHS
    year, month = anchor.year + month0 // 12, month0 % 12 + 1
    return anchor.replace(year=year, month=month,
                          day=min(anchor.day, calendar.monthrange(year, month)[1]))


def close(reference):
    """Administrative close. The retention deadline does not move."""
    row = _row(reference)
    if row is None:
        return False
    row.status = "closed"
    db.session.commit()
    return True


def record_communication(reference, at=None, now=None):
    """Re-anchor the deadline after a substantive communication about the
    request: a reply the founder sent manually from the support mailbox, or a
    substantive follow-up from the customer. Only the time is recorded (the
    mail's send/receipt time, default now); the reply itself is never copied
    into PostgreSQL. The anchor only moves forward and never into the future.
    Returns the new ``retain_until``, None for an unknown reference."""
    now = now or datetime.utcnow()
    at = at or now
    row = _row(reference)
    if row is None:
        return None
    if at > now or at < row.last_substantive_at:
        raise InvalidCommunication()
    row.last_substantive_at = at
    row.retain_until = deadline(at)
    db.session.commit()
    return row.retain_until


def purge_expired(now=None):
    """Erase every message whose deadline falls within ``DEADLINE_MARGIN``.

    Idempotent and catch-up by construction: one run after any number of
    missed or failed runs removes everything overdue. Holds never stop it
    (the evidence is a separate copy). Returns a count."""
    now = now or datetime.utcnow()
    removed = SupportMessage.query.filter(
        SupportMessage.retain_until <= now + DEADLINE_MARGIN).delete(synchronize_session=False)
    db.session.commit()
    return removed


# ── Earlier erasure (request or account deletion) ──

def email_digest(email):
    """Locator digest of an account or sender address (case-insensitive)."""
    if not isinstance(email, str) or not email.strip():
        return None
    key = current_app.config["SECRET_KEY"]
    if isinstance(key, str):
        key = key.encode("utf-8")
    if not key:
        raise RuntimeError("mailbox matching key unavailable")
    subkey = hmac.digest(key, b"axisai/support/mailbox-locator/v1", "sha256")
    return hmac.new(subkey, email.strip().lower().encode("utf-8"), hashlib.sha256).hexdigest()


def _owner_authority(owner_id):
    from app.services import health_consent
    return health_consent._authority(owner_id, exclusive=True)


def _owner_email(owner_id):
    from app.models import User
    owner = db.session.get(User, owner_id)
    return owner.email if owner is not None else None


def _locator(reason, email, references, now, operation_ref=None):
    locator = SupportErasureLocator(
        operation_ref=operation_ref or secrets.token_hex(16),
        reason=reason, email_digest=email_digest(email),
        reference_list=sorted(references), created_at=now or datetime.utcnow())
    db.session.add(locator)
    return locator


def _held(references):
    if not references:
        return 0
    return SupportLegalHold.query.filter(SupportLegalHold.reference.in_(list(references))).count()


def _queue_erasure_metric(count):
    """Best-effort monitoring. Queue state carries no replay identifiers."""
    try:
        from app.jobs import get_queue
        from app.jobs.tasks import log_support_erasures
        queue = get_queue()
        if queue is None:
            return False
        queue.enqueue_call(log_support_erasures, args=(count,), timeout=60,
                           result_ttl=0, failure_ttl=7 * 86400,
                           description="axisai.support.erasure-metric.v2")
        return True
    except Exception:
        _log.warning("support_inbox event=erasure_metric_enqueue_failed")
        return False


def write_erasure_metric(count):
    if type(count) is not int or count < 0:
        raise ValueError("invalid erasure metric count")
    _log.info("support_inbox event=erasure_completed count=%d", count)


def _erasure_result(references, locator, now, operation_ref=None):
    return {"erased": references, "held_evidence": _held(references),
            "database_state": "completed",
            "completed_at": (now or datetime.utcnow()).isoformat(timespec="microseconds") + "Z",
            "operation_ref": locator.operation_ref if locator else operation_ref,
            "mailbox_digest": locator.email_digest if locator else None,
            "mailbox_state": "pending" if locator else "not_applicable",
            "monitoring_queued": _queue_erasure_metric(len(references))}


def erase(reference, now=None, *, operation_ref=None):
    """Erase one message on request; leaves a mailbox locator. Returns
    ``{"erased": [ref], "held_evidence": n}`` or None for an unknown reference.

    Under the owner's exclusive authority, the same lock ``place_hold`` and
    account deletion take: a hold either copied its evidence first (and keeps
    it) or finds nothing."""
    row = _row(reference)
    if row is None:
        return None
    owner = row.user_id
    db.session.rollback()
    with _owner_authority(owner):
        row = _row(reference)
        if row is None:
            return None
        references = [row.reference]
        db.session.delete(row)
        locator = _locator("request", _owner_email(owner), references, now, operation_ref)
        db.session.flush()
        db.session.commit()
    return _erasure_result(references, locator, now)


def erase_owner(owner_id, now=None, *, operation_ref=None):
    """Erase every message of one account on request (the account stays).
    A locator is left even with no rows: a fallback email may exist without
    one. None for an unknown account."""
    from app.models import User
    db.session.rollback()
    with _owner_authority(owner_id):
        # The owner row lock serializes with a submission's owner FK check,
        # so no message can land between the read and the delete.
        owner = (db.session.query(User).filter(User.id == owner_id)
                 .populate_existing().with_for_update().one_or_none())
        if owner is None:
            return None
        rows = SupportMessage.query.filter_by(user_id=owner_id).all()
        references = sorted(row.reference for row in rows)
        for row in rows:
            db.session.delete(row)
        locator = None
        if references or owner.email:
            locator = _locator("request", owner.email, references, now, operation_ref)
        db.session.flush()
        db.session.commit()
    return _erasure_result(references, locator, now, operation_ref)


def record_account_erasure(user, now=None, *, operation_ref=None):
    """Called by ``_purge_user`` inside its transaction, before the account's
    rows go: the mailbox locator commits with the purge or not at all.
    Re-deletion after a restore is account-level (runbook section 3), so these
    references are not logged for reapplication."""
    references = [ref for (ref,) in db.session.query(SupportMessage.reference)
                  .filter(SupportMessage.user_id == user.id).all()]
    if references or user.email:
        _locator("account", user.email, references, now, operation_ref)
    return len(references)


def queue_mailbox_only_erasure(email, operation_ref):
    """Founder already verified the fallback sender in the rights register."""
    if not email_digest(email):
        raise ValueError("verified sender required")
    locator = _locator("request", email, [], None, operation_ref)
    db.session.flush()
    db.session.commit()
    return {"operation_ref": locator.operation_ref, "mailbox_digest": locator.email_digest,
            "mailbox_state": "pending", "database_state": "not_applicable",
            "registered_at": locator.created_at.isoformat(timespec="microseconds") + "Z"}


def apply_registered_erasures(entries, restore_point):
    """One offline transaction. The caller validated a complete register export."""
    from app.models import User
    from app.services import deletion_audit

    # Sealed full-account audit timestamps retain only whole seconds; prove
    # absence for every listed fingerprint, including the restore boundary.
    full_accounts = [entry.target for entry in entries if entry.kind == "deleted_account"]
    fingerprints = [target for target in full_accounts if isinstance(target, str)]
    legacy_ids = [target for target in full_accounts if isinstance(target, int)]
    if ((fingerprints and deletion_audit.match_subjects(fingerprints))
            or (legacy_ids and User.query.filter(User.id.in_(legacy_ids)).first() is not None)):
        raise ValueError("complete the full account restore procedure first")

    replayed = 0
    operations = {entry.operation_ref: entry for entry in entries}
    current = {row.operation_ref: row for row in SupportErasureLocator.query.all()}
    if current.keys() - operations.keys():
        raise ValueError("rights register omits a restored mailbox operation")
    for entry in entries:
        if entry.completed_at is not None and entry.completed_at >= restore_point:
            if entry.kind == "message":
                replayed += SupportMessage.query.filter_by(
                    reference=entry.target).delete(synchronize_session="fetch")
            elif entry.kind == "support_account":
                replayed += SupportMessage.query.filter_by(
                    user_id=entry.target).delete(synchronize_session="fetch")
        locator = current.get(entry.operation_ref)
        reason = "account" if entry.kind == "deleted_account" else "request"
        if locator is not None and (
            locator.reason != reason or locator.email_digest != entry.mailbox_digest
            or locator.reference_list != list(entry.references)
        ):
            raise ValueError("restored locator does not match the rights register")
        if entry.mailbox_state in ("verified", "not_applicable"):
            if locator is not None:
                db.session.delete(locator)
        elif locator is None:
            db.session.add(SupportErasureLocator(
                operation_ref=entry.operation_ref,
                reason=reason,
                email_digest=entry.mailbox_digest, reference_list=list(entry.references),
                created_at=entry.completed_at or entry.registered_at))
    db.session.commit()
    return replayed


MAILBOX_SWEEP_INTERVAL = timedelta(days=7)


def locators(now=None):
    """Open mailbox erasures: references to search for and their age. No address."""
    now = now or datetime.utcnow()
    return [{"locator_id": row.id, "operation_ref": row.operation_ref,
             "reason": row.reason, "references": row.reference_list,
             "has_email_digest": row.email_digest is not None,
             "created_at": row.created_at.isoformat(timespec="seconds"),
             "age_days": (now - row.created_at).days,
             "overdue": now - row.created_at >= MAILBOX_SWEEP_INTERVAL}
            for row in SupportErasureLocator.query.order_by(SupportErasureLocator.created_at)]


def locate(emails):
    """Which open locators match these mailbox sender/recipient addresses."""
    digests = {email_digest(email) for email in emails} - {None}
    if not digests:
        return []
    rows = SupportErasureLocator.query.filter(
        SupportErasureLocator.email_digest.in_(sorted(digests))).order_by(SupportErasureLocator.id)
    return [{"locator_id": row.id, "reason": row.reason, "references": row.reference_list}
            for row in rows]


def locator_register_evidence(operation_ref):
    """Private transfer into the restricted register, never an operational log."""
    row = SupportErasureLocator.query.filter_by(operation_ref=operation_ref).one_or_none()
    if row is None:
        return None
    return {"operation_ref": row.operation_ref, "mailbox_digest": row.email_digest,
            "references": row.reference_list, "mailbox_state": "pending"}


def complete_locator(locator_id, *, operation_ref, verified_at):
    """The mailbox sweep for this erasure is done (active copies and Trash):
    the locator itself is deleted. False when there is no such locator."""
    row = db.session.get(SupportErasureLocator, locator_id)
    if row is None or row.operation_ref != operation_ref or verified_at < row.created_at:
        return False
    db.session.delete(row)
    db.session.commit()
    return True


# ── Proportionate legal hold (restricted evidence) ──

class InvalidHold(ValueError):
    """Missing matter, basis, reviewer or release trigger, or an unknown scope."""


class DuplicateHold(Exception):
    """This message already has evidence held for this matter."""


_HOLD_TEXT = {"matter": 120, "legal_basis": 200, "reviewer": 120, "release_trigger": 200}


def place_hold(reference, *, matter, legal_basis, reviewer, release_trigger, fields, now=None):
    """Copy ONLY ``fields`` of one message, for one documented matter, into
    restricted storage. Returns the hold id, None for an unknown reference.

    The message itself keeps its status and deadline and is still erased on
    schedule, on request or with the account; the copy survives all three and
    blocks none of them. Placed under the owner's exclusive authority, so a
    concurrent erasure either runs first (the hold finds nothing) or after (the
    copy survives it)."""
    texts = {"matter": matter, "legal_basis": legal_basis, "reviewer": reviewer,
             "release_trigger": release_trigger}
    texts = {key: value.strip() if isinstance(value, str) else "" for key, value in texts.items()}
    if any(not value or len(value) > _HOLD_TEXT[key] for key, value in texts.items()):
        raise InvalidHold()
    scope = sorted(set(fields or ()))
    if not scope or not set(scope) <= set(HOLD_FIELDS):
        raise InvalidHold()
    row = _row(reference)
    if row is None:
        return None
    owner = row.user_id
    db.session.rollback()
    with _owner_authority(owner):
        row = _row(reference)
        if row is None:
            return None
        values = {"category": row.category, "locale": row.locale,
                  "created_at": row.created_at.isoformat(timespec="seconds"),
                  "message": row.message, "diagnostics": row.diagnostics,
                  "account_id": row.user_id, "health_consent": _consent_state(row)}
        if "reply_to" in scope:
            values["reply_to"] = _owner_email(owner)
        evidence = {"reference": row.reference}
        evidence.update({field: values[field] for field in scope})
        hold = SupportLegalHold(
            reference=row.reference, matter_ref=texts["matter"],
            legal_basis=texts["legal_basis"], reviewer=texts["reviewer"],
            release_trigger=texts["release_trigger"], scope=scope, evidence=evidence,
            placed_at=now or datetime.utcnow(), source_retain_until=row.retain_until)
        db.session.add(hold)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            raise DuplicateHold() from None
        return hold.id


def release_hold(hold_id):
    """End a hold: its evidence copy is deleted at once. The message, if it
    still exists, keeps its original deadline. Returns the reference or None."""
    hold = db.session.get(SupportLegalHold, hold_id)
    if hold is None:
        return None
    reference = hold.reference
    db.session.delete(hold)
    db.session.commit()
    return reference


def holds():
    """Content-free listing of held evidence (no matter text, no evidence)."""
    return [{"hold_id": row.id, "reference": row.reference, "scope": row.scope,
             "placed_at": row.placed_at.isoformat(timespec="seconds")}
            for row in SupportLegalHold.query.order_by(SupportLegalHold.id)]


def hold_evidence(hold_id):
    """The full held record for the legal owner's terminal."""
    row = db.session.get(SupportLegalHold, hold_id)
    if row is None:
        return None
    return {"hold_id": row.id, "reference": row.reference, "matter": row.matter_ref,
            "legal_basis": row.legal_basis, "reviewer": row.reviewer,
            "release_trigger": row.release_trigger, "scope": row.scope,
            "placed_at": row.placed_at.isoformat(timespec="seconds"),
            "source_retain_until": row.source_retain_until.isoformat(timespec="seconds"),
            "evidence": row.evidence}


def status(now=None):
    """Content-free health of the retention schedule, for the founder sweep:
    a non-zero ``past_deadline`` means runs were missed beyond the margin."""
    from sqlalchemy import func
    now = now or datetime.utcnow()
    query = SupportMessage.query
    next_deadline = db.session.query(func.min(SupportMessage.retain_until)).scalar()
    oldest = db.session.query(func.min(SupportErasureLocator.created_at)).scalar()
    oldest_hold = db.session.query(func.min(SupportLegalHold.placed_at)).scalar()
    return {"messages": query.count(),
            "past_deadline": query.filter(SupportMessage.retain_until <= now).count(),
            "due_within_margin": query.filter(
                SupportMessage.retain_until <= now + DEADLINE_MARGIN).count(),
            "next_deadline": next_deadline.isoformat(timespec="seconds") if next_deadline else None,
            "open_locators": SupportErasureLocator.query.count(),
            "overdue_locators": SupportErasureLocator.query.filter(
                SupportErasureLocator.created_at <= now - MAILBOX_SWEEP_INTERVAL).count(),
            "oldest_locator_days": (now - oldest).days if oldest else None,
            "held_evidence": SupportLegalHold.query.count(),
            "oldest_hold_days": (now - oldest_hold).days if oldest_hold else None}
