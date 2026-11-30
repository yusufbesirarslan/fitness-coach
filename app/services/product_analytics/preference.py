"""Durable Model L owner state: account-level objection + version-bound notice.

INACTIVE persistence (founder Model L persistence direction, #547). This is
the store behind ``model_l.OwnerState``; it lives in the one analytics
authority package beside Model C ``consent`` and is NOT a second consent
system: it never grants anything, never creates, renews or withdraws a Model C
grant, and never touches a subject, generation, outbox or erasure row.

Nothing at runtime imports this module (AST gate in
``tests/test_final_delta_model_l_persistence.py``): no route, emitter,
ingress, dispatch or pipeline reads it, so capture is unchanged and OFF.

Semantics:

* One row per owner (``product_analytics_preference``), created only by an
  explicit owner write or a recorded notice. A missing row means "nothing
  recorded": not objected, but also no effective notice, so ``model_l.decide``
  refuses (``notice_not_effective``). Missing state never yields authority.
* An objection is account-level (server-side, keyed by owner only, so it holds
  across sessions and devices) and outranks every grant. Repeating it keeps
  the original instant. Lifting it is prospective: events that occurred before
  the lift stay refused (``owner_state`` reports the later instant).
* A notice is recorded only for the exact approved ``MODEL_L_NOTICE_VERSION``
  (None today, so every notice write refuses). A new version takes effect
  from its own recording instant (never retroactive); the same version again is
  idempotent and keeps the first instant.
* Every effective write bumps ``revision`` under the owner's row lock;
  ``expected_revision`` turns a write into compare-and-set so two devices
  changing the Settings control concurrently cannot silently overwrite each
  other (a missing row is revision 0).
* Erasure: owner FK CASCADE and ``_purge_user`` delete the row with the
  account. Erasure-pending is NOT this store's fact: ``owner_state`` requires
  the caller to state it.

Lock order for future wiring: preference row (read lock) BEFORE the Model C
consent row, then outbox. Writes here take only the preference row lock.
"""
from datetime import datetime

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.extensions import db
from app.models import ProductAnalyticsPreference
from app.services.product_analytics import model_l

CONTRACT_VERSION = 1


class PreferenceConflict(Exception):
    """``expected_revision`` no longer matches the stored revision."""

    def __init__(self, current_revision):
        super().__init__("analytics preference changed")
        self.current_revision = current_revision


class NoticeNotApproved(ValueError):
    """The notice version is not the exact approved Model L notice."""


def _now():
    return datetime.utcnow()


def current(user_id, *, lock=False, read_lock=False):
    query = ProductAnalyticsPreference.query.filter_by(user_id=user_id).populate_existing()
    if lock:
        query = query.with_for_update()
    elif read_lock:
        query = query.with_for_update(read=True)
    return query.one_or_none()


def view(row):
    return {
        "contract_version": CONTRACT_VERSION,
        "objected": row is not None and row.objected_at is not None,
        "revision": 0 if row is None else row.revision,
    }


def _write(user_id, change, expected_revision, now):
    """Apply ``change(row, now) -> bool`` under the owner's row lock. Commits."""
    try:
        for _attempt in range(2):
            row = current(user_id, lock=True)
            revision = 0 if row is None else row.revision
            if expected_revision is not None and expected_revision != revision:
                raise PreferenceConflict(revision)
            if row is not None:
                if change(row, now):
                    row.revision += 1
                    row.updated_at = now
                db.session.commit()
                return view(row)
            fresh = ProductAnalyticsPreference(user_id=user_id, revision=1, updated_at=now)
            if not change(fresh, now):
                db.session.commit()
                return view(None)  # nothing to record: no row is created
            try:
                with db.session.begin_nested():
                    db.session.add(fresh)
                db.session.commit()
                return view(fresh)
            except IntegrityError:
                if _attempt:
                    raise  # still no row after a retry: not a race (e.g. no such owner)
                continue  # a concurrent first write won; lock theirs and re-decide
        raise PreferenceConflict(None)
    except Exception:
        db.session.rollback()
        raise


def _object(row, now):
    if row.objected_at is not None:
        return False
    row.objected_at = now
    return True


def _clear(row, now):
    if row.objected_at is None:
        return False
    row.objected_at = None
    row.objection_cleared_at = now
    return True


def object_to_analytics(user_id, *, expected_revision=None, now=None):
    """Record the owner's account-level objection (opt-out). Idempotent."""
    return _write(user_id, _object, expected_revision, now or _now())


def clear_objection(user_id, *, expected_revision=None, now=None):
    """Lift the owner's objection, prospectively. Idempotent."""
    return _write(user_id, _clear, expected_revision, now or _now())


def record_notice(user_id, notice_version, *, now=None):
    """Record that the exact approved Model L notice took effect for the owner."""
    if model_l.MODEL_L_NOTICE_VERSION is None or notice_version != model_l.MODEL_L_NOTICE_VERSION:
        raise NoticeNotApproved()

    def change(row, at):
        if row.notice_version == notice_version:
            return False
        row.notice_version = notice_version
        row.notice_effective_at = at
        return True

    return _write(user_id, change, None, now or _now())


def owner_state(user_id, *, erasure_pending):
    """The ``model_l.OwnerState`` this store proves, or None when unreadable.

    ``erasure_pending`` is the caller's fact (it is not stored here) and must
    be a bool. A missing row proves "not objected, no effective notice".
    """
    try:
        row = current(user_id)
    except SQLAlchemyError:
        db.session.rollback()  # never leave the caller in an aborted transaction
        return None
    if row is None:
        return model_l.OwnerState(objected=False, notice_version=None,
                                  notice_effective_at=None, erasure_pending=erasure_pending)
    effective = row.notice_effective_at
    if effective is not None and row.objection_cleared_at is not None:
        effective = max(effective, row.objection_cleared_at)
    return model_l.OwnerState(objected=row.objected_at is not None,
                              notice_version=row.notice_version,
                              notice_effective_at=effective,
                              erasure_pending=erasure_pending)
