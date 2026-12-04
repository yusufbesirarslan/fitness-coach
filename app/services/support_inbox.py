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
  and nothing links a submission to product analytics. Ordinary retention is
  ``RETENTION_DAYS`` after the last activity (daily maintenance purge), earlier
  on account deletion (``_purge_user``, owner FK CASCADE as the backstop) or on
  request. A message under a documented legal hold is skipped by the purge,
  refused by ``close``/``delete`` and refuses whole-account deletion through
  the canonical ``health_erasure.active_hold`` check until released.
* FD-S4 - an acceptance means "committed to the support store", which is
  exactly what the 202 says; no reply time is promised.

Idempotency is owner-scoped and lasts as long as the row: a retry with the
same key and the same body returns the original receipt (never a second row),
the same key with a different body is a conflict, and there is no provider
idempotency window that could expire under a blind retry.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import SupportMessage

_log = logging.getLogger(__name__)

FLAG = "FITX_SUPPORT_MESSAGES_ENABLED"
RETENTION_DAYS = 365
MAX_MESSAGE_CHARS = 2000
CATEGORIES = ("suggestion", "issue", "complaint", "help")
LOCALES = ("tr", "en")
STATUSES = ("new", "read", "closed", "held")
FEATURES = ("coach", "food_search", "plan", "workout", "settings", "account")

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
_REQUEST_KEYS = frozenset({"category", "message", "locale", "diagnostics"})
_REQUIRED_KEYS = frozenset({"category", "message", "locale"})


class InvalidSubmission(ValueError):
    """The body is not an accepted support submission (never echoed)."""


class MessageHeld(Exception):
    """The message is under a legal hold: it is neither closed nor deleted."""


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
    return {"category": category, "locale": locale, "message": message,
            "diagnostics": diagnostics}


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
            last_activity_at=now)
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


def active_hold(owner_id):
    """True while any support message of ``owner_id`` is under a legal hold."""
    return db.session.query(SupportMessage.id).filter(
        SupportMessage.user_id == owner_id, SupportMessage.status == "held").first() is not None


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
             "chars": len(row.message), "has_diagnostics": bool(row.diagnostics)}
            for row in rows]


def open_message(reference, now=None):
    """The full message for the founder's terminal; marks a new one read."""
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
            "account_id": row.user_id, "reply_to": owner.email if owner else None,
            "diagnostics": row.diagnostics, "message": row.message}


def close(reference, now=None):
    """Record the final interaction; retention counts from now."""
    row = _row(reference)
    if row is None:
        return False
    if row.status == "held":
        raise MessageHeld()
    row.status = "closed"
    row.last_activity_at = now or datetime.utcnow()
    db.session.commit()
    return True


def delete(reference):
    """Earlier deletion (a request or a mistaken submission). Refused while
    the message is under a legal hold."""
    row = _row(reference)
    if row is None:
        return False
    if row.status == "held":
        raise MessageHeld()
    db.session.delete(row)
    db.session.commit()
    return True


def hold(reference):
    """Place a documented, justified legal hold (the justification itself is
    recorded by the legal owner, never here): the retention pass, ``close``
    and ``delete`` all skip or refuse the message, and account deletion is
    refused, until ``release``.

    Placed under the owner's exclusive health authority, the same lock
    ``health-legal-hold-add`` and account deletion take, so a hold can never
    land between account deletion's hold check and its purge."""
    from app.services import health_consent
    row = _row(reference)
    if row is None:
        return False
    owner = row.user_id
    db.session.rollback()
    with health_consent._authority(owner, exclusive=True):
        row = _row(reference)
        if row is None:
            return False
        row.status = "held"
        db.session.commit()
    return True


def release(reference, now=None):
    """End a legal hold; the message is closed and retention counts from now."""
    row = _row(reference)
    if row is None or row.status != "held":
        return False
    row.status = "closed"
    row.last_activity_at = now or datetime.utcnow()
    db.session.commit()
    return True


def purge_expired(now=None, keep=()):
    """Delete rows whose last activity is older than RETENTION_DAYS.

    Never a held message. ``keep`` additionally spares named references for a
    one-off manual pass. Returns a count."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(days=RETENTION_DAYS)
    query = SupportMessage.query.filter(SupportMessage.last_activity_at < cutoff,
                                        SupportMessage.status != "held")
    if keep:
        query = query.filter(SupportMessage.reference.notin_(list(keep)))
    removed = query.delete(synchronize_session=False)
    db.session.commit()
    return removed
