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
from app.models import (ProductAnalyticsConsent, ProductAnalyticsErasure, ProductAnalyticsOutbox,
                        ProductAnalyticsPreference)
from app.services.product_analytics import consent, fence, preference, settings, store
from app.services.product_analytics.settings import OUTBOX_HARD_CEILING

ROTATION_BATCH = 100


def cleanup(policy, *, now=None):
    now = now or datetime.utcnow()
    stats = {"outbox_expired": 0, "receipts_purged": 0, "subjects_rotated": 0,
             "l_subjects_rotated": 0, "events_expired": 0}
    try:
        fence.lock_rotations()
        # Model L first: preference row locks precede any consent row lock.
        stats["l_subjects_rotated"] = preference.rotate_due(
            now, max_age=policy.subject_max_age, limit=ROTATION_BATCH)
        rotation = (settings.c_subject_age(policy) if settings.DESTINATION == settings.FIRST_PARTY
                    else policy.subject_max_age)
        if rotation is not None:
            # Same lock as withdrawal/dispatch (consent row); busy rows are
            # skipped and rotate on a later pass.
            due = (ProductAnalyticsConsent.query
                   .filter(ProductAnalyticsConsent.status == consent.GRANTED,
                           ProductAnalyticsConsent.subject.isnot(None),
                           ProductAnalyticsConsent.subject_issued_at < now - rotation)
                   .order_by(ProductAnalyticsConsent.user_id).limit(ROTATION_BATCH)
                   .populate_existing().with_for_update(skip_locked=True).all())
            for row in due:
                consent.rotate_subject(row, now)
            stats["subjects_rotated"] = len(due)
        age = min(policy.outbox_max_age, OUTBOX_HARD_CEILING)
        stats["outbox_expired"] = (ProductAnalyticsOutbox.query
                                   .filter(ProductAnalyticsOutbox.occurred_at < now - age)
                                   .delete(synchronize_session=False))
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
    except Exception as error:
        db.session.rollback()
        if isinstance(error, fence.AuthorityUnavailable):
            # The rotation did not commit. Hold capture and reporting while
            # the authority is repaired, even if its journal can still be read.
            try:
                fence.close("rotation_journal_unavailable", now=now)
            except Exception as close_error:
                db.session.rollback()
                current_app.logger.error("product_analytics event=rotation_fence_close_failed "
                                         "error_type=%s", type(close_error).__name__)
        # The event-age backstop never depends on the steps above (review
        # P3-5): it still runs, then the ORIGINAL fault propagates (a backstop
        # failure here is logged by type only and never replaces it; P3-N1).
        try:
            store.expire_events(now, settings.event_age_limits(policy))
        except Exception as backstop_error:
            db.session.rollback()
            current_app.logger.error("product_analytics event=backstop_failed error_type=%s",
                                     type(backstop_error).__name__)
        raise
    stats["events_expired"] = store.expire_events(now, settings.event_age_limits(policy))
    # Phase 2: the access audit is purged only under an accepted bound (None).
    stats["access_audit_expired"] = store.expire_admin_access(
        now, settings.admin_audit_retention())
    return stats
