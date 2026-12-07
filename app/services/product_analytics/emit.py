"""Server-authoritative success events.

``emit_authoritative`` is called by a canonical writer IMMEDIATELY AFTER its
own successful commit, so an event exists only for a committed transition and
a client projection can never become "success". It runs in its own short
transaction on the (then clean) request session and never raises into the
writer: a failure loses one analytics event, never a product write.

Canonical action identity: ``event_id`` is a keyed hash of
``(subject, event name, canonical action reference)``. A replay, retry or
duplicate call for the same committed transition maps to the SAME id and the
``(subject, event_id)`` unique key drops it; the reference itself (internal
ids) never leaves the server and cannot be recovered from the id. The id is
UUID-shaped with version nibble 8 (custom), distinguishing server-derived ids
from client random v4 ids.

Known, documented bound: a crash between the writer's commit and this insert
loses that one event (undercount, never overcount).
"""
import hashlib
import hmac
import json
import os
import uuid
from collections import ChainMap
from datetime import datetime

from flask import current_app
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import ProductAnalyticsOutbox, User
from app.services import product_analytics
from app.services.product_analytics import allowlist, consent, fence, model_l, preference, settings
from app.services.product_analytics.catalog import valid_properties

_KEY_LABEL = b"axisai/product-analytics/event-id/v1"


def _key():
    secret = current_app.config.get("SECRET_KEY") or ""
    return hmac.new(secret.encode("utf-8") if isinstance(secret, str) else secret,
                    _KEY_LABEL, hashlib.sha256).digest()


def derived_event_id(subject, name, canonical_ref):
    digest = bytearray(hmac.new(_key(), "\0".join((subject, name, canonical_ref)).encode(),
                                hashlib.sha256).digest()[:16])
    digest[6] = (digest[6] & 0x0F) | 0x80   # version 8 (custom)
    digest[8] = (digest[8] & 0x3F) | 0x80   # RFC 4122 variant
    return str(uuid.UUID(bytes=bytes(digest)))


def _exists(subject, event_id):
    return db.session.query(ProductAnalyticsOutbox.id).filter_by(
        subject=subject, event_id=event_id).first() is not None


def stage(row, name, canonical_ref, properties, *, occurred_at=None, authority="server",
          event_id=None):
    """Add one validated outbox row for the locked/valid consent ``row``.

    No commit. Returns True when a new row was staged."""
    if not valid_properties(name, properties, authority):
        raise ValueError("event outside the closed catalog")
    event_id = event_id or derived_event_id(row.subject, name, canonical_ref)
    if _exists(row.subject, event_id):
        return False
    now = datetime.utcnow()
    db.session.add(ProductAnalyticsOutbox(
        user_id=row.user_id, generation=row.generation, subject=row.subject,
        event_id=event_id, name=name, authority=authority,
        occurred_at=occurred_at or now, received_at=now,
        properties=json.dumps(properties, sort_keys=True), attempts=0, next_attempt_at=now))
    return True


def emit_authoritative(user_id, name, canonical_ref, properties=None):
    """Post-commit, best-effort, never raises. No-op (no DB access) when OFF.

    Model C (opt-in grant) first, unchanged; then Model L, which reads nothing
    while its source is closed (``model_l.source_open``)."""
    if not product_analytics.enabled():
        return
    # Phase 2: only the exact 7-event / 10-variant ceiling is ever admitted
    # (pure check, no DB read), and only while the restore fence is OPEN.
    if not allowlist.permitted(name, properties or {}, "server"):
        return
    if fence.capture_refusal() is not None:
        try:
            db.session.rollback()
        except Exception:
            pass
        return
    _emit_model_c(user_id, name, canonical_ref, properties)
    if model_l.source_open(name):
        _emit_model_l(user_id, name, canonical_ref, properties)


def _emit_model_l(user_id, name, canonical_ref, properties):
    """Stage one Model L server event only when ``model_l.decide`` is ELIGIBLE.

    Lock order: the owner's ``user`` row FOR KEY SHARE (the outbox insert's
    FK check takes it anyway; taking it FIRST matches the account purge, which
    holds ``user`` FOR UPDATE before the preference row, so the two can never
    deadlock), then the preference row (FOR UPDATE: a subject may be minted),
    then the Model C consent row (read), then the outbox. The rule is decided
    under those locks, so an objection, notice change or retirement either
    commits first (refused) or waits for this short transaction.

    While the owner holds a valid Model C opt-in grant, Model L stages
    nothing: the event is already captured under the C pseudonym, and one
    canonical action under two pseudonyms would link them at the vendor."""
    try:
        now = datetime.utcnow()
        owner = (db.session.query(User.id).filter(User.id == user_id)
                 .with_for_update(key_share=True).one_or_none())
        if owner is None:
            db.session.rollback()
            return
        row = preference.current(user_id, lock=True)
        if row is not None and consent.is_valid(consent.current(user_id, read_lock=True), now):
            db.session.rollback()
            return
        state = preference.state_of(row)
        days = settings.l_capture_retention_days(
            settings.retention_policy(ChainMap(current_app.config, os.environ)))
        if (model_l.decide(name, state, occurred_at=now, source="server",
                           raw_retention_days=days, properties=properties or {})
                != model_l.ELIGIBLE
                or not (preference.subject_live(row) or preference.mint_subject(row, now))):
            db.session.rollback()
            return
        stage(row, name, canonical_ref, properties or {}, occurred_at=now)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.warning(
            "product_analytics event=emit_l_failed name=%s error_type=%s",
            name, type(error).__name__)


def _emit_model_c(user_id, name, canonical_ref, properties):
    try:
        row = consent.current(user_id)
        now = datetime.utcnow()
        if not consent.is_valid(row, now) or not fence.grant_current(row, now):
            db.session.rollback()
            return
        stage(row, name, canonical_ref, properties or {}, occurred_at=now)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()   # concurrent duplicate of the same transition
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.warning(
            "product_analytics event=emit_failed name=%s error_type=%s",
            name, type(error).__name__)
