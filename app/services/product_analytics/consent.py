"""The ONE independent, optional product-analytics consent authority.

Never inferred from terms, health, AI or any other consent, and never from a
shared checkbox. The client sees only ``status``, the opaque ``grant_id``
fence token, the notice version and expiry; the analytics pseudonym
(``subject``) never leaves the server except as the vendor ``distinct_id``.

Generation semantics: every grant after a withdrawal mints a NEW random
subject and grant id (old pseudonym unlinkable from the new one on the vendor
side), and every withdrawal bumps ``generation`` so any event staged or
in-flight under the old grant is fenced. A renewal of a live grant (new notice
version or expiry) keeps the subject: it is the same person's same choice.
"""
import uuid
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (ProductAnalyticsConsent, ProductAnalyticsErasure,
                        ProductAnalyticsOutbox)
from app.services.product_analytics import allowlist, fence, settings, store
from app.services.product_analytics.catalog import NOTICE_VERSION

# PROPOSAL pending privacy review: re-ask yearly.
GRANT_TTL = timedelta(days=365)
GRANTED = "granted"
WITHDRAWN = "withdrawn"


class NoticeOutdated(ValueError):
    """The client asked to grant against a notice that is not current."""


class GrantUnavailable(RuntimeError):
    """Phase 2 (#547 c7351386168 F2/F4): a NEW grant cannot be recorded now
    (restore fence not open, no approved notice, or a journaled account
    deletion). Nothing was written. ``str()`` is a fixed code."""


def _now():
    return datetime.utcnow()


def is_valid(row, now=None):
    now = now or _now()
    return (row is not None and row.status == GRANTED and row.subject is not None
            and row.grant_id is not None and row.expires_at is not None
            and row.expires_at > now)


def current(user_id, *, lock=False, read_lock=False):
    query = ProductAnalyticsConsent.query.filter_by(user_id=user_id).populate_existing()
    if lock:
        query = query.with_for_update()
    elif read_lock:
        query = query.with_for_update(read=True)
    return query.one_or_none()


def view(row, now=None):
    now = now or _now()
    if row is None:
        status = "not_granted"
    elif is_valid(row, now):
        status = GRANTED
    elif row.status == GRANTED:
        status = "expired"
    else:
        status = WITHDRAWN
    live = status == GRANTED
    return {
        "contract_version": 1,
        "status": status,
        "grant_id": row.grant_id if live else None,
        "notice_version": NOTICE_VERSION,
        "granted_notice_version": row.notice_version if live else None,
        "expires_at": (row.expires_at.replace(microsecond=0).isoformat() + "Z") if live else None,
    }


def _locked_row(user_id):
    row = current(user_id, lock=True)
    if row is not None:
        return row
    row = ProductAnalyticsConsent(user_id=user_id, status=WITHDRAWN, generation=0,
                                  updated_at=_now())
    try:
        with db.session.begin_nested():
            db.session.add(row)
    except IntegrityError:
        pass  # a concurrent first write won; lock theirs
    return current(user_id, lock=True)


def grant(user_id, notice_version, *, now=None):
    """Grant (or renew) for ``user_id``. Commits. Returns the client view.

    Affirmative only: the ONE caller is the owner's explicit Settings action
    (``PUT /analytics/consent {"decision": "grant"}``); nothing else creates a
    grant and nothing is ever pre-granted or migrated. Phase 2: refused unless
    the restore fence is OPEN under the approved notice and the account has no
    journaled deletion (``fence.grant_refusal``). A grant after a withdrawal
    mints a fresh subject and is prospective only: no event that occurred
    before ``subject_issued_at`` is ever captured (``fence.grant_current``)."""
    if notice_version != NOTICE_VERSION:
        raise NoticeOutdated()
    refusal = fence.grant_refusal(user_id, lock=True)   # fence -> consent lock order
    if refusal is not None:
        db.session.rollback()
        raise GrantUnavailable(refusal)
    now = now or _now()
    try:
        row = _locked_row(user_id)
        fresh_subject = row.status != GRANTED or row.subject is None
        if fresh_subject:
            row.generation += 1
            row.subject = str(uuid.uuid4())
            row.grant_id = str(uuid.uuid4())
            row.vendor_exposed_at = None
            row.subject_issued_at = now
        row.status = GRANTED
        row.notice_version = notice_version
        row.granted_at = now
        row.expires_at = now + GRANT_TTL
        row.withdrawn_at = None
        row.updated_at = now
        if fresh_subject and allowlist.permitted("axis_v2_analytics_enabled", {}, "server"):
            # Server authority for enrollment, atomic with the grant itself.
            # Phase 2: outside the 7/10 ceiling, so never staged in this source.
            from app.services.product_analytics import emit
            emit.stage(row, "axis_v2_analytics_enabled", f"grant:{row.grant_id}", {},
                       occurred_at=now)
        db.session.commit()
        return view(row, now)
    except Exception:
        db.session.rollback()
        raise


def _retire_subject(row, reason, now):
    """Erase the subject being retired and record its durable receipt.

    The caller holds the owner's row lock (consent, or preference for Model L)
    and commits. Shared by Model C withdrawal/rotation/account deletion and
    Model L objection/rotation/account deletion.

    First-party destination (``settings.DESTINATION``, #547 c7284587020 F3):
    the subject's stored events are deleted HERE, synchronously, in the
    caller's transaction, and the receipt is terminal at once: ``verified`` /
    ``local_deleted`` when rows were deleted or exposure was committed, else
    ``not_required`` / ``never_exposed``. Erasure is effective the moment the
    retirement commits. The receipt also fences the store: no row can ever be
    inserted for a subject that has one.

    An EXISTING receipt for the subject is never rewritten: a vendor erasure
    still owed from before the pivot stays exactly as it is (its disposition
    is separate), while any local rows are deleted anyway.

    Inactive vendor destination (unchanged): dispatch commits
    ``vendor_exposed_at`` BEFORE any send, so a never-exposed subject is
    settled ``not_required`` without a vendor call; an exposed one gets a
    ``pending`` vendor job."""
    if not row.subject:
        return
    first_party = settings.DESTINATION == settings.FIRST_PARTY
    deleted = store.erase_subject(row.subject) if first_party else 0
    if ProductAnalyticsErasure.query.filter_by(subject=row.subject).one_or_none() is not None:
        return
    exposed = row.vendor_exposed_at is not None
    if first_party:
        settled = exposed or deleted > 0
        db.session.add(ProductAnalyticsErasure(
            subject=row.subject, reason=reason,
            status="verified" if settled else "not_required", attempts=0,
            requested_at=now, next_attempt_at=now,
            last_outcome=store.LOCAL_DELETED if settled else store.NEVER_EXPOSED,
            completed_at=now))
        return
    db.session.add(ProductAnalyticsErasure(
        subject=row.subject, reason=reason,
        status="pending" if exposed else "not_required", attempts=0,
        requested_at=now, next_attempt_at=now,
        last_outcome=None if exposed else "never_exposed",
        completed_at=None if exposed else now))


def withdraw(user_id, *, now=None):
    """Withdraw. Idempotent. Commits. Purges undispatched events, fences
    in-flight dispatch (generation bump) and queues vendor erasure."""
    now = now or _now()
    try:
        row = _locked_row(user_id)
        withdrawn_grant = row.grant_id if row.status == GRANTED else None
        withdraw_locked(row, now)
        # Phase 2: journaled outside the database BEFORE the commit (a restore
        # can never silently undo it); never blocks the withdrawal.
        fence.journal_restriction("withdrawn", user_id, now, grant_id=withdrawn_grant)
        db.session.commit()
        return view(row, now)
    except Exception:
        db.session.rollback()
        raise


def withdraw_locked(row, now):
    """The withdrawal body for an already LOCKED consent row (no commit):
    retire (erase + receipt) the subject, fence by generation, purge the
    owner's unsent rows and clear the grant. Also used by the restore
    quarantine (``restore``), which must never leave a restored grant live."""
    if row.status == GRANTED or row.subject is not None:
        _retire_subject(row, "withdrawn", now)
        row.generation += 1
    ProductAnalyticsOutbox.query.filter_by(user_id=row.user_id).delete(
        synchronize_session=False)
    row.status = WITHDRAWN
    row.subject = None
    row.grant_id = None
    row.withdrawn_at = now
    row.granted_at = None
    row.expires_at = None
    row.vendor_exposed_at = None
    row.subject_issued_at = None
    row.updated_at = now


def enqueue_account_erasure(user_id, *, now=None):
    """Inside the account purge transaction (no commit): queue vendor erasure
    for the live subject BEFORE the mapping row is deleted with the account.

    Takes the consent row lock first, the same order as withdrawal and
    dispatch (consent, then outbox), so an in-flight send finishes or is fenced
    and the purge never deadlocks against the dispatcher."""
    now = now or _now()
    row = current(user_id, lock=True)
    if row is not None and row.subject:
        _retire_subject(row, "account_deleted", now)
    # Phase 2: a deleted account stays closed even if a restore resurrects it.
    fence.journal_restriction("account_deleted", user_id, now)


def rotate_subject(row, now):
    """Journal a scheduled rotation before applying it to the locked row."""
    fence.journal_rotation("rotated", row, now)
    rotate_locked(row, now)


def rotate_locked(row, now):
    """Retention bound (caller holds the row lock, commits): retire the current
    subject and mint a fresh one for the same grant. Used by scheduled
    rotation and by replay after the restriction has been journaled.

    The client-facing ``grant_id`` is kept (nothing changes for the user). The
    generation bump fences every undispatched row of the old subject, which
    are deleted here; they are never re-bound to the new subject."""
    _retire_subject(row, "rotated", now)
    ProductAnalyticsOutbox.query.filter_by(user_id=row.user_id).delete(synchronize_session=False)
    row.generation += 1
    row.subject = str(uuid.uuid4())
    row.subject_issued_at = now
    row.vendor_exposed_at = None
    row.updated_at = now
