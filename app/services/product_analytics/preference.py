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
  account, AFTER ``enqueue_account_erasure`` queued the vendor erasure of a
  live Model L subject in the same purge transaction.

Subject lifecycle (founder FD-7(a)/FD-8, #547 c7271303104 F5; migration
``c4f8a2d61e93``). The owner's Model L pseudonym is a random UUID, never
derived from the account. It is minted only by Model L emission
(``mint_subject``) when ``model_l.decide`` already answered eligible, never by
a notice, a lift or a read:

* LIVE: ``subject`` + ``subject_issued_at`` set. ``vendor_exposed_at`` is
  committed by dispatch before any send under it.
* RETIRED: ``subject`` kept, ``subject_issued_at`` NULL. Retirement (objection,
  rotation at most ``L_SUBJECT_MAX_AGE`` after issue, account deletion) purges
  the owner's unsent rows of that subject, bumps ``generation`` (fencing any
  staged or in-flight row) and records the vendor-erasure job through Model C's
  own ``consent._retire_subject`` (``pending`` if exposed, else settled
  ``not_required``). The retired subject stays on the row, so the owner keeps
  its association with that erasure until it is terminal; a new subject is
  minted only after that (``subject_erasure_pending`` False), so at most one owner
  erasure is ever outstanding and every earlier one is terminal.
* Erasure-pending is the STORE's fact (``subject_erasure_pending``): a retired subject
  whose job is not terminal, or whose job cannot be found (uncertain), is
  pending. A read failure is unknown and refuses (``owner_state`` -> None).

Objection erasure uses Model C's closed reason ``withdrawn`` (the erasure
table's CHECK admits ``withdrawn|account_deleted|rotated`` only; a separate
``objected`` label would widen that CHECK, which this revision does not do).

Lock order (emit, dispatch, objection, rotation, purge): [owner ``user``
row, emit FOR KEY SHARE / purge FOR UPDATE] -> preference row -> Model C
consent row -> outbox. Writes here take the preference
row lock first; nothing here takes the consent row lock.
"""
import uuid
from datetime import datetime

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.extensions import db
from app.models import ProductAnalyticsErasure, ProductAnalyticsOutbox, ProductAnalyticsPreference
from app.services.product_analytics import consent, fence, model_l, settings

CONTRACT_VERSION = 1
#: Founder FD-7(a): a live Model L subject is retired at most 60 days after issue
#: (the one constant, shared with ``settings.l_raw_retention_days``). Effective
#: through ``settings.l_subject_ceiling`` while no longitudinal budget is
#: accepted (#547 c7275400046; ``longitudinal.ACCEPTED`` is None).
L_SUBJECT_MAX_AGE = settings.L_SUBJECT_CEILING
#: Erasure receipt states that settle a retired subject.
TERMINAL = frozenset({"verified", "not_required"})
#: Model C's closed erasure reasons, reused (no CHECK widening).
OBJECTION_REASON = "withdrawn"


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
            fresh = ProductAnalyticsPreference(user_id=user_id, revision=1, updated_at=now,
                                               generation=0)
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


def subject_live(row):
    return row is not None and row.subject is not None and row.subject_issued_at is not None


def subject_retired(row):
    return row is not None and row.subject is not None and row.subject_issued_at is None


def retire_subject(row, reason, now):
    """Retire the owner's live Model L subject. Caller holds the preference row
    lock; no commit. Returns True when a live subject was retired.

    Purge unsent L rows of that subject -> erasure job (Model C helper, pending
    if exposed) -> generation bump (fences staged/in-flight rows). The subject
    stays on the row (retired) until a later mint after a terminal erasure."""
    if not subject_live(row):
        return False
    ProductAnalyticsOutbox.query.filter_by(user_id=row.user_id, subject=row.subject).delete(
        synchronize_session=False)
    consent._retire_subject(row, reason, now)
    row.generation = (row.generation or 0) + 1
    row.subject_issued_at = None
    row.vendor_exposed_at = None
    return True


def subject_erasure_pending(row):
    """The store's erasure-pending fact for one owner row (may raise on read).

    Only a retired subject can carry an outstanding owner erasure (a new
    subject is never minted before the previous erasure is terminal). A
    retired subject without a findable job is uncertain and counts as pending.
    """
    if not subject_retired(row):
        return False
    job = ProductAnalyticsErasure.query.filter_by(subject=row.subject).one_or_none()
    return job is None or job.status not in TERMINAL


def mint_subject(row, now):
    """Mint a fresh random live subject. Caller holds the row lock, already
    obtained an ELIGIBLE ``model_l.decide`` and commits. Refuses (returns
    False) while a previous subject is live or its erasure is not terminal."""
    if subject_live(row) or subject_erasure_pending(row):
        return False
    row.subject = str(uuid.uuid4())
    row.subject_issued_at = now
    row.vendor_exposed_at = None
    if row.generation is None:
        row.generation = 0
    return True


def _object(row, now):
    changed = row.objected_at is None
    if changed:
        row.objected_at = now
    # Durable objection precedence: purge unsent L rows and queue erasure of
    # previously sent ones, atomically with the objection itself.
    retired = retire_subject(row, OBJECTION_REASON, now)
    return changed or retired


def _clear(row, now):
    if row.objected_at is None:
        return False
    row.objected_at = None
    row.objection_cleared_at = now
    return True


def object_to_analytics(user_id, *, expected_revision=None, now=None):
    """Record the owner's account-level objection (opt-out). Idempotent.

    Phase 2: the objection is also journaled outside the database (restore
    fence) BEFORE its commit; that never blocks or fails the objection."""
    now = now or _now()

    def change(row, at):
        changed = _object(row, at)
        from app.services.product_analytics import fence
        fence.journal_restriction("objected", user_id, at)
        return changed

    return _write(user_id, change, expected_revision, now)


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


def state_of(row, *, erasure_pending=False):
    """``model_l.OwnerState`` for an already-read (usually locked) row.

    Erasure-pending = the store's fact OR the caller's extra fact. May raise
    on a read failure; ``owner_state`` turns that into None (fail closed)."""
    pending = erasure_pending is not False or subject_erasure_pending(row)
    if row is None:
        return model_l.OwnerState(objected=False, notice_version=None,
                                  notice_effective_at=None, erasure_pending=pending)
    effective = row.notice_effective_at
    if effective is not None and row.objection_cleared_at is not None:
        effective = max(effective, row.objection_cleared_at)
    return model_l.OwnerState(objected=row.objected_at is not None,
                              notice_version=row.notice_version,
                              notice_effective_at=effective,
                              erasure_pending=pending)



def owner_state(user_id, *, erasure_pending=False):
    """The ``model_l.OwnerState`` this store proves, or None when unreadable.

    Erasure-pending is derived from the store (a retired subject whose vendor
    erasure is not terminal); ``erasure_pending`` lets a caller add a fact of
    its own (it can never clear the store's). A missing row proves "not
    objected, no effective notice, nothing pending".
    """
    try:
        return state_of(current(user_id), erasure_pending=erasure_pending)
    except SQLAlchemyError:
        db.session.rollback()  # never leave the caller in an aborted transaction
        return None


def enqueue_account_erasure(user_id, *, now=None):
    """Inside the account purge transaction (no commit), BEFORE the row goes
    with the account: queue vendor erasure of a live Model L subject. A
    retired subject already has its job. Takes the preference row lock first
    (preference -> Model C consent -> outbox, the dispatch order)."""
    row = current(user_id, lock=True)
    if row is not None:
        retire_subject(row, "account_deleted", now or _now())


def rotate_due(now, *, max_age=None, limit=100):
    """Retention bound (caller commits): retire live L subjects issued more
    than ``min(max_age, L_SUBJECT_MAX_AGE)`` ago. Busy rows are skipped
    (``SKIP LOCKED``) and rotate on a later pass. No new subject is minted
    here; the next eligible emission mints one after the erasure settles."""
    ceiling = settings.l_subject_ceiling()   # L_SUBJECT_MAX_AGE until accepted
    age = ceiling if max_age is None else min(max_age, ceiling)
    if settings.DESTINATION == settings.FIRST_PARTY:
        age = settings.subject_cleanup_age(age)
    due = (ProductAnalyticsPreference.query
           .filter(ProductAnalyticsPreference.subject.isnot(None),
                   ProductAnalyticsPreference.subject_issued_at.isnot(None),
                   ProductAnalyticsPreference.subject_issued_at <= now - age)
           .order_by(ProductAnalyticsPreference.subject_issued_at,
                     ProductAnalyticsPreference.user_id).limit(limit)
           .populate_existing().with_for_update(skip_locked=True).all())
    for row in due:
        fence.journal_rotation("l_rotated", row, now)
        retire_subject(row, "rotated", now)
    return len(due)
