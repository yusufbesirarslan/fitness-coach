"""Configurable AxisAI-side retention for analytics rows (values pending approval).

* Undispatched outbox rows: deleted once older than the configured age, and
  never kept beyond the 48 h hard ceiling, whether or not dispatch runs.
* Model C pseudonym rotation: a live subject is retired and replaced for the
  same grant. First-party cleanup caps its age at 60 days even if the
  configured limit is removed or increased.
* Erasure receipts: terminal receipts (``verified`` / ``not_required``) are
  purged after the configured receipt retention; without that value nothing is
  purged (the receipt is the only evidence the vendor deletion happened).
  Unfinished jobs are never purged, and neither is a receipt whose subject a
  Model L preference row still holds as its retired subject (the owner's link
  to that erasure stays provable until a new subject replaces it).
* Model L subjects (final authority binding S3) are always rotated at most
  ``preference.L_SUBJECT_MAX_AGE`` (60 days) after issue, whatever the Model C
  rotation setting, and also while Model L is closed again (a rollback must
  not stretch retention of subjects already issued).

* First-party event store (#547 c7284587020 F3): rotation and every other
  retirement delete the retired subject's stored events synchronously
  (``consent._retire_subject``); the event-age backstop then deletes any
  stored row older than its model's longest possible subject life + backdate
  + cleanup margin (``settings.event_age_limits``), in batches of short
  committed transactions, AFTER the main cleanup commit. It always runs,
  whether capture is ON or OFF, and never waits for an accepted budget.

Vendor-side raw event retention (inactive PostHog adapter) is a PostHog project setting (gate G3), not
code; see docs/product-analytics-v2/RETENTION.md. Each statement touches only
analytics tables and locks only the rows it deletes.
"""
from datetime import datetime

from flask import current_app

from app.extensions import db
from app.models import (ProductAnalyticsConsent, ProductAnalyticsErasure,
                        ProductAnalyticsPreference)
from app.services.product_analytics import consent, fence, preference, settings, store
from app.services.product_analytics.settings import OUTBOX_HARD_CEILING

ROTATION_BATCH = 100


def _rotate_and_purge(policy, now, stats):
    store.bound_cleanup_transaction()
    fence.lock_rotations()
    # Model L first: preference row locks precede any consent row lock.
    stats["l_subjects_rotated"] = preference.rotate_due(
        now, max_age=policy.subject_max_age, limit=ROTATION_BATCH)
    rotation = (settings.c_subject_age(policy) if settings.DESTINATION == settings.FIRST_PARTY
                else policy.subject_max_age)
    if rotation is not None:
        if settings.DESTINATION == settings.FIRST_PARTY:
            rotation = settings.subject_cleanup_age(rotation)
        # Same lock as withdrawal/dispatch (consent row); busy rows are
        # skipped and rotate on a later pass.
        due = (ProductAnalyticsConsent.query
               .filter(ProductAnalyticsConsent.status == consent.GRANTED,
                       ProductAnalyticsConsent.subject.isnot(None),
                       ProductAnalyticsConsent.subject_issued_at <= now - rotation)
               .order_by(ProductAnalyticsConsent.subject_issued_at,
                         ProductAnalyticsConsent.user_id).limit(ROTATION_BATCH)
               .populate_existing().with_for_update(skip_locked=True).all())
        for row in due:
            consent.rotate_subject(row, now)
        stats["subjects_rotated"] = len(due)
    if policy.receipt_retention is not None:
        stats["receipts_purged"] = (ProductAnalyticsErasure.query
                                    .filter(ProductAnalyticsErasure.status.in_(
                                        ("verified", "not_required")),
                                        ProductAnalyticsErasure.completed_at.isnot(None),
                                        ProductAnalyticsErasure.completed_at
                                        < now - policy.receipt_retention,
                                        ~ProductAnalyticsErasure.subject.in_(
                                            db.session.query(ProductAnalyticsPreference.subject)
                                            .filter(ProductAnalyticsPreference.subject
                                                    .isnot(None))))
                                    .delete(synchronize_session=False))
    db.session.commit()


def _expire_outbox(now, policy):
    age = min(policy.outbox_max_age, OUTBOX_HARD_CEILING)
    if settings.DESTINATION == settings.FIRST_PARTY:
        age = min(age, settings.OUTBOX_CLEANUP_AGE)
    return store.expire_outbox(now, age)


def cleanup(policy, *, now=None):
    now = now or datetime.utcnow()
    stats = {"outbox_expired": 0, "receipts_purged": 0, "subjects_rotated": 0,
             "l_subjects_rotated": 0, "events_expired": 0}
    audit_age = settings.admin_audit_retention()
    if audit_age is not None:
        audit_age = min(audit_age, settings.ADMIN_AUDIT_CEILING - settings.CLEANUP_MARGIN)
    first_failure = None
    # Independent transactions: a broken journal or busy partition cannot
    # prevent the other deadlines from being serviced in this pass.
    for stage, action in (
        ("rotation", lambda: _rotate_and_purge(policy, now, stats)),
        ("outbox_expired", lambda: _expire_outbox(now, policy)),
        ("events_expired", lambda: store.expire_events(now, settings.event_cleanup_ages(policy))),
        ("access_audit_expired", lambda: store.expire_admin_access(now, audit_age)),
    ):
        try:
            count = action()
            if count is not None:
                stats[stage] = count
        except Exception as error:
            db.session.rollback()
            if first_failure is None:
                first_failure = error
            if stage == "events_expired":
                current_app.logger.error("product_analytics event=backstop_failed error_type=%s",
                                         type(error).__name__)
            else:
                current_app.logger.error("product_analytics event=cleanup_failed stage=%s error_type=%s",
                                         stage, type(error).__name__)
            if isinstance(error, fence.AuthorityUnavailable):
                try:
                    store.bound_cleanup_transaction()
                    fence.close("rotation_journal_unavailable", now=now)
                except Exception as close_error:
                    db.session.rollback()
                    current_app.logger.error("product_analytics event=rotation_fence_close_failed "
                                             "error_type=%s", type(close_error).__name__)
    if first_failure is not None:
        raise first_failure
    return stats


def deadline_backlog(policy, now):
    """Residual rows at the deadlines, with capture OFF or ON. Counts only."""
    try:
        store.bound_cleanup_transaction()
        stats = store.retention_backlog(
            now, settings.event_age_limits(policy), min(policy.outbox_max_age, OUTBOX_HARD_CEILING),
            settings.admin_audit_retention())
        subject_age = settings.c_subject_age(policy)
        l_age = min(policy.subject_max_age or settings.l_subject_ceiling(),
                    settings.l_subject_ceiling())
        stats["subjects_overdue"] = ProductAnalyticsConsent.query.filter(
            ProductAnalyticsConsent.status == consent.GRANTED,
            ProductAnalyticsConsent.subject.isnot(None),
            ProductAnalyticsConsent.subject_issued_at <= now - subject_age).count()
        stats["l_subjects_overdue"] = ProductAnalyticsPreference.query.filter(
            ProductAnalyticsPreference.subject.isnot(None),
            ProductAnalyticsPreference.subject_issued_at <= now - l_age).count()
        return stats
    finally:
        db.session.rollback()
