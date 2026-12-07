"""AxisAI-owned first-party analytics event store (#547 c7284587020 F1-F5).

The ONLY module that writes ``product_analytics_event`` and
``product_analytics_admin_access`` (AST gate). INACTIVE: nothing here is
reached for capture while ``FITX_PRODUCT_ANALYTICS_ENABLED`` is OFF, and no
module reads the event table for reporting in Phase 1.

* ``FirstPartySink.deliver`` runs INSIDE ``dispatch.dispatch_once``'s fenced
  transaction B, after the owner's preference/consent/outbox locks are held and
  every fence (generation, subject, current authority, exposure, age) passed.
  It inserts each row idempotently and deletes its outbox row in the SAME
  session, so the caller's single commit persists both or neither. No network
  I/O, no new lock on a parent table (no FK).
* The insert refuses any subject that already has an erasure receipt
  (``NOT EXISTS`` on ``uq_product_analytics_erasure_subject``): a retired
  subject can never regain history, even through an out-of-order replay.
* ``(subject, event_id)`` is the identity: ``ON CONFLICT DO NOTHING`` never
  replaces the stored row. A repeat with the same content is a duplicate; a
  different name/variant/model/source under the same identity is counted and
  logged as a conflict (the first row stays canonical).
* ``erase_subject`` deletes one subject's history (called by
  ``consent._retire_subject`` under the owner's row lock: objection,
  withdrawal, rotation, account deletion, restore quarantine).
* ``expire_events`` is the event-age backstop (batched, own short
  transactions, no parent locks).
"""
import hashlib
import hmac
import json
import re
from datetime import datetime

from flask import current_app
from sqlalchemy import bindparam, select, text

from app.extensions import db
from app.models import (ProductAnalyticsAdminAccess, ProductAnalyticsErasure,
                        ProductAnalyticsEvent, ProductAnalyticsOutbox)
from app.services.product_analytics import allowlist
from app.services.product_analytics.catalog import valid_properties

MODELS = frozenset({"c", "l"})
#: Erasure receipt states that are terminal; anything else is an obligation.
TERMINAL = frozenset({"verified", "not_required"})
#: Erasure receipt outcome codes written by the first-party lifecycle.
LOCAL_DELETED = "local_deleted"
NEVER_EXPOSED = "never_exposed"
EXPIRE_BATCH = 5000
EXPIRE_MAX_BATCHES = 20
MAX_VARIANT = 96

_INSERT = text(
    "INSERT INTO product_analytics_event "
    "(subject, event_id, model, generation, name, variant, source, occurred_at, persisted_at) "
    "SELECT :subject, :event_id, :model, :generation, :name, :variant, :source, "
    ":occurred_at, :persisted_at "
    "WHERE NOT EXISTS (SELECT 1 FROM product_analytics_erasure WHERE subject = :subject) "
    "ON CONFLICT (subject, event_id) DO NOTHING"
).bindparams(bindparam("occurred_at", type_=db.DateTime()),
             bindparam("persisted_at", type_=db.DateTime()))
_EXISTING = text(
    "SELECT model, name, variant, source FROM product_analytics_event "
    "WHERE subject = :subject AND event_id = :event_id")
_ERASE = text("DELETE FROM product_analytics_event WHERE subject = :subject")
_EXPIRE_SQL = (
    "DELETE FROM product_analytics_event WHERE id IN ("
    "SELECT id FROM product_analytics_event WHERE model = :model AND occurred_at <= :cutoff "
    "ORDER BY occurred_at, id LIMIT :batch{lock})")
#: PostgreSQL: the backstop never waits on a row a retirement (or anything
#: else) holds; it skips it (the retirement deletes it anyway), so it can never
#: form a lock cycle with ``erase_subject`` (review P3-2). SQLite has no row locks.
_EXPIRE = {
    "postgresql": text(_EXPIRE_SQL.format(lock=" FOR UPDATE SKIP LOCKED")),
    "default": text(_EXPIRE_SQL.format(lock="")),
}


def variant_of(properties):
    """Canonical ``k=v;k=v`` (sorted by key) of closed enum properties."""
    return ";".join(f"{key}={properties[key]}" for key in sorted(properties))


def _record(row, model):
    """The validated store record for one fenced outbox row, or None.

    Re-validates against the closed catalog (a stored row that drifted is
    refused, never persisted) and the store invariants: Model L is server-only,
    bounded identity and variant lengths."""
    if model not in MODELS or row.authority not in ("server", "client"):
        return None
    if model == "l" and row.authority != "server":
        return None
    try:
        properties = json.loads(row.properties)
    except (TypeError, ValueError):
        return None
    if not valid_properties(row.name, properties, row.authority):
        return None
    if not allowlist.permitted(row.name, properties, row.authority):
        return None      # Phase 2: outside the 7-event / 10-variant ceiling
    variant = variant_of(properties)
    if (len(variant) > MAX_VARIANT or not isinstance(row.subject, str)
            or not 0 < len(row.subject) <= 36 or not isinstance(row.event_id, str)
            or not 0 < len(row.event_id) <= 36 or not isinstance(row.occurred_at, datetime)
            or type(row.generation) is not int or row.generation < 0):
        return None
    return {"subject": row.subject, "event_id": row.event_id, "model": model,
            "generation": row.generation, "name": row.name, "variant": variant,
            "source": row.authority, "occurred_at": row.occurred_at}


class FirstPartySink:
    """The first-party destination for ``dispatch.dispatch_once``."""

    can_capture = True
    can_erase = True
    STATS = ("sent", "duplicate", "conflict", "refused_retired", "rejected")

    def deliver(self, rows, now):
        """Persist ``[(outbox_row, model)]`` and delete each outbox row, in the
        caller's transaction (no commit). Returns counts."""
        stats = dict.fromkeys(self.STATS, 0)
        for row, model in rows:
            record = _record(row, model)
            if record is None:
                stats["rejected"] += 1
            elif db.session.execute(_INSERT, {**record, "persisted_at": now}).rowcount == 1:
                stats["sent"] += 1
            else:
                existing = db.session.execute(
                    _EXISTING, {"subject": record["subject"],
                                "event_id": record["event_id"]}).first()
                if existing is None:
                    stats["refused_retired"] += 1      # subject has an erasure receipt
                elif tuple(existing) == (record["model"], record["name"], record["variant"],
                                         record["source"]):
                    stats["duplicate"] += 1
                else:
                    stats["conflict"] += 1             # stored row stays canonical
            db.session.delete(row)
        if stats["conflict"] or stats["rejected"]:
            current_app.logger.error(
                "product_analytics event=store_refused conflict=%d rejected=%d",
                stats["conflict"], stats["rejected"])
        return stats


def erase_subject(subject):
    """Delete every stored event of ``subject`` (caller's transaction, holds
    the owner's row lock). Returns the number of rows deleted."""
    if not subject:
        return 0
    return db.session.execute(_ERASE, {"subject": subject}).rowcount or 0


def bound_cleanup_transaction():
    """Bound blocked cleanup statements; retry on the next worker pass."""
    if db.session.get_bind().dialect.name == "postgresql":
        db.session.execute(text("SET LOCAL lock_timeout = '1s'"))
        db.session.execute(text("SET LOCAL statement_timeout = '5s'"))


def expire_events(now, limits, *, batch=EXPIRE_BATCH, max_batches=EXPIRE_MAX_BATCHES):
    """Event-age backstop: delete rows older than their model's limit
    (``settings.event_age_limits``), in batches, each its own short committed
    transaction. Returns the number of rows deleted."""
    total = 0
    dialect = db.session.get_bind().dialect.name
    statement = _EXPIRE.get(dialect, _EXPIRE["default"]).bindparams(
        bindparam("cutoff", type_=db.DateTime()))
    for model in sorted(limits):
        cutoff = now - limits[model]
        for _ in range(max_batches):
            try:
                bound_cleanup_transaction()
                deleted = db.session.execute(
                    statement, {"model": model, "cutoff": cutoff, "batch": batch}).rowcount or 0
                db.session.commit()
            except Exception:
                db.session.rollback()
                raise
            total += deleted
            if deleted < batch:
                break
    return total


def retention_backlog(now, limits, outbox_age, audit_age):
    """Rows still present past their deadline AFTER cleanup ran (Phase 2,
    packet FD-5: a missed deletion deadline holds new capture). Counts only."""
    overdue_events = 0
    for model in sorted(limits):
        overdue_events += (db.session.query(db.func.count(ProductAnalyticsEvent.id))
                           .filter(ProductAnalyticsEvent.model == model,
                                   ProductAnalyticsEvent.occurred_at <= now - limits[model])
                           .scalar() or 0)
    overdue_outbox = (db.session.query(db.func.count(ProductAnalyticsOutbox.id))
                      .filter(ProductAnalyticsOutbox.occurred_at <= now - outbox_age)
                      .scalar() or 0)
    stats = {"events_overdue": overdue_events, "outbox_overdue": overdue_outbox}
    if audit_age is not None:
        stats["access_audit_overdue"] = ProductAnalyticsAdminAccess.query.filter(
            ProductAnalyticsAdminAccess.at <= now - audit_age).count()
    return stats


def _expire_by_age(model, timestamp, cutoff):
    total = 0
    postgres = db.session.get_bind().dialect.name == "postgresql"
    due = (select(model.id).where(timestamp <= cutoff)
           .order_by(timestamp, model.id).limit(EXPIRE_BATCH))
    if postgres:
        due = due.with_for_update(skip_locked=True)
    for _ in range(EXPIRE_MAX_BATCHES):
        try:
            bound_cleanup_transaction()
            deleted = (model.query.filter(model.id.in_(due))
                       .delete(synchronize_session=False))
            db.session.commit()
        except Exception:
            db.session.rollback()
            raise
        total += deleted
        if deleted < EXPIRE_BATCH:
            break
    return total


def expire_outbox(now, age):
    return _expire_by_age(ProductAnalyticsOutbox, ProductAnalyticsOutbox.occurred_at, now - age)


def expire_admin_access(now, retention):
    """Purge the oldest eligible audit rows in bounded committed batches."""
    if retention is None:
        return 0
    return _expire_by_age(ProductAnalyticsAdminAccess, ProductAnalyticsAdminAccess.at, now - retention)


def owed_vendor_erasures():
    """Non-terminal erasure receipts: vendor deletions owed from before the
    first-party pivot. The first-party lifecycle never creates one; any that
    exists is preserved (never discarded or settled here) and halts capture
    until a verified disposition."""
    return (ProductAnalyticsErasure.query
            .filter(~ProductAnalyticsErasure.status.in_(tuple(TERMINAL))).count())


# ── Internal access audit (contract only; no reporting surface in Phase 1) ──

ACTIONS = frozenset({"overview", "journeys_list", "journey_view", "funnels", "retention",
                     "adoption", "session_start", "session_end"})
MAX_RANGE_DAYS = 400
_LABEL = re.compile(r"[a-z][a-z0-9_-]{0,39}")
_SESSION_REF = re.compile(r"[0-9a-f]{16}")
_SUBJECT_KEY_LABEL = b"axisai/product-analytics/admin-subject-ref/v1"


class AccessAuditRefused(ValueError):
    """The audit row would not satisfy the contract; the read must not be served."""


def subject_ref(subject):
    """Keyed, truncated reference to an analytics pseudonym for the audit
    (never the pseudonym itself)."""
    secret = current_app.config.get("SECRET_KEY")
    if not secret:
        raise AccessAuditRefused("secret_key")      # never an unkeyed reference (P3-6)
    key = hmac.new(secret.encode("utf-8") if isinstance(secret, str) else secret,
                   _SUBJECT_KEY_LABEL, hashlib.sha256).digest()
    return hmac.new(key, subject.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def record_admin_access(admin_label, session_ref, action, *, subject=None, range_days=None,
                        now=None):
    """Stage ONE audit row (caller's transaction; commit BEFORE serving the read:
    a failed write means the read is refused). No account id, e-mail, IP or
    free text can be recorded."""
    if not isinstance(admin_label, str) or not _LABEL.fullmatch(admin_label):
        raise AccessAuditRefused("admin_label")
    if not isinstance(session_ref, str) or not _SESSION_REF.fullmatch(session_ref):
        raise AccessAuditRefused("session_ref")
    if action not in ACTIONS:
        raise AccessAuditRefused("action")
    if (action == "journey_view") != (subject is not None):
        raise AccessAuditRefused("subject")
    if subject is not None and (not isinstance(subject, str) or not subject):
        raise AccessAuditRefused("subject")
    if range_days is not None and (type(range_days) is not int
                                   or not 1 <= range_days <= MAX_RANGE_DAYS):
        raise AccessAuditRefused("range_days")
    row = ProductAnalyticsAdminAccess(
        at=now or datetime.utcnow(), admin_label=admin_label, session_ref=session_ref,
        action=action, subject_ref=subject_ref(subject) if subject is not None else None,
        range_days=range_days)
    db.session.add(row)
    return row
