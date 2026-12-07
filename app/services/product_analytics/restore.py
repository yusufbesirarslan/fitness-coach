"""Fail-closed analytics quarantine for a RESTORED database (#547 c7284587020 F4).

Run once on a database restored from a backup/snapshot/PITR point, BEFORE
analytics is ever reopened there (``flask product-analytics-restore-quarantine``;
docs/BACKUP_RESTORE_REDELETION_RUNBOOK.md §First-party analytics). A restored
database can hold analytics history, unsent outbox rows, live pseudonyms and
grants that a later objection, withdrawal or account deletion had already
removed. Their loss can never be inferred from the restored rows, so nothing
restored is trusted:

1. Refused while ``FITX_PRODUCT_ANALYTICS_ENABLED`` is ON in this process:
   capture (and any later reporting) stays closed during and after the run.
2. ONE transaction, the analytics lock order (preference -> consent ->
   outbox -> event):
   * every LIVE Model L subject is retired (``preference.retire_subject``,
     reason ``rotated``): its stored events and unsent rows deleted, terminal
     receipt, generation bump; and EVERY restored Model L notice record is
     cleared, so ``model_l.decide`` refuses (``notice_not_effective``) until a
     notice is recorded again AFTER the restore. A lost post-snapshot
     objection therefore never becomes permission by itself;
   * every restored Model C grant is withdrawn (``consent.withdraw_locked``):
     subject erased with a terminal receipt, generation bump, no automatic
     re-grant (the owner must grant again);
   * every outbox row and every stored event row is deleted (no restored row
     can be replayed or reported).
3. Existing receipts, including any vendor erasure still owed from before the
   pivot, are preserved untouched.

This does NOT delete any backup copy and cannot restore a lost objection or
withdrawal: reopening needs the separately approved reconciliation and GO
(the residual is documented in the runbook). It never touches an AWS backup.
"""
from datetime import datetime

from sqlalchemy import text

from app.extensions import db
from app.models import ProductAnalyticsConsent, ProductAnalyticsPreference
from app.services import product_analytics
from app.services.product_analytics import consent, preference

CONFIRMATION = "restored-database"
RESTORE_REASON = "rotated"


class RestoreQuarantineRefused(RuntimeError):
    """The quarantine did not run (nothing changed)."""


def quarantine_restored_database(*, confirm, now=None):
    if confirm != CONFIRMATION:
        raise RestoreQuarantineRefused("confirmation_missing")
    if product_analytics.enabled():
        raise RestoreQuarantineRefused("capture_enabled")
    now = now or datetime.utcnow()
    stats = {"l_subjects_retired": 0, "l_notices_cleared": 0, "c_grants_withdrawn": 0,
             "outbox_deleted": 0, "events_deleted": 0}
    try:
        for row in (ProductAnalyticsPreference.query
                    .order_by(ProductAnalyticsPreference.user_id)
                    .populate_existing().with_for_update().all()):
            changed = preference.retire_subject(row, RESTORE_REASON, now)
            stats["l_subjects_retired"] += int(changed)
            if row.notice_version is not None or row.notice_effective_at is not None:
                row.notice_version = None
                row.notice_effective_at = None
                stats["l_notices_cleared"] += 1
                changed = True
            if changed:
                row.revision += 1
                row.updated_at = now
        for row in (ProductAnalyticsConsent.query
                    .order_by(ProductAnalyticsConsent.user_id)
                    .populate_existing().with_for_update().all()):
            if row.status == consent.GRANTED or row.subject is not None:
                consent.withdraw_locked(row, now)
                stats["c_grants_withdrawn"] += 1
        stats["outbox_deleted"] = db.session.execute(
            text("DELETE FROM product_analytics_outbox")).rowcount or 0
        stats["events_deleted"] = db.session.execute(
            text("DELETE FROM product_analytics_event")).rowcount or 0
        db.session.commit()
        return stats
    except Exception:
        db.session.rollback()
        raise
