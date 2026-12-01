"""Owner-scoped persistence for one pending plan confirmation per user.

Every query includes ``user_id``. There is no code path that can load, confirm,
cancel or even detect another user's proposal by id — the model never supplies
one, and the store never accepts one.
"""
from datetime import datetime

from flask import current_app
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    PLAN_CONFIRMATION_APPLIED,
    PLAN_CONFIRMATION_CANCELLED,
    PLAN_CONFIRMATION_PENDING,
    PLAN_CONFIRMATION_STALE,
    PLAN_CONFIRMATION_SUPERSEDED,
    TrainingPlanConfirmationProposal,
)


STATUS_PENDING = PLAN_CONFIRMATION_PENDING
STATUS_APPLIED = PLAN_CONFIRMATION_APPLIED
STATUS_CANCELLED = PLAN_CONFIRMATION_CANCELLED
STATUS_STALE = PLAN_CONFIRMATION_STALE
STATUS_SUPERSEDED = PLAN_CONFIRMATION_SUPERSEDED

_SUMMARY_MAX = 240


class PendingConfirmationConflict(Exception):
    """A different pending proposal already exists for this user."""


def get_pending(user_id):
    """The authenticated user's one PENDING proposal, or ``None``.

    Structural scoping: the query is owner-filtered. A missing user or a
    different user's pending row is indistinguishable — both are ``None``.
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        return None
    return (
        TrainingPlanConfirmationProposal.query
        .filter_by(user_id=user_id, status=STATUS_PENDING)
        .one_or_none()
    )


def has_pending(user_id):
    """Owner-scoped admission fact; exposes no proposal identity or content.

    Other plan domains need only block a second pending change, not read or
    publish a Training proposal. Keep that narrower contract separate.
    """
    if type(user_id) is not int or user_id <= 0:
        return False
    return db.session.query(TrainingPlanConfirmationProposal.id).filter_by(
        user_id=user_id, status=STATUS_PENDING).first() is not None


def pending_public_id(user_id, command_type):
    """The public id of the owner's PENDING proposal of ``command_type``, else
    ``None``. Narrow like ``has_pending``: a plan domain may find ITS OWN
    pending quote to retire it, never read another domain's proposal."""
    if type(user_id) is not int or user_id <= 0 or not isinstance(command_type, str):
        return None
    row = db.session.query(TrainingPlanConfirmationProposal.public_id).filter_by(
        user_id=user_id, status=STATUS_PENDING, command_type=command_type).first()
    return None if row is None else row[0]


def lock_proposal(user_id, public_id):
    """Owner-scoped ``SELECT … FOR UPDATE`` of one proposal by public id.

    Confirm and cancel both serialize here so a successful cancellation of a
    still-pending row cannot be followed by a new plan mutation of that same
    proposal. ``populate_existing`` re-reads columns under the lock — the
    identity-map footgun documented on ``PlanMutationService._locked_active_plan``.

    Lock order when a confirmed write also needs the plan row: proposal, then
    plan. Nothing in this package locks a plan row.
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        return None
    if not isinstance(public_id, str) or not public_id:
        return None
    return (
        TrainingPlanConfirmationProposal.query
        .filter_by(user_id=user_id, public_id=public_id)
        .populate_existing()
        .with_for_update()
        .one_or_none()
    )


def lock_latest_proposal(user_id):
    """Lock the owner's latest proposal, including a resolved one.

    Cancel has no model/user-supplied proposal identity. Selecting the latest
    durable owner-scoped row lets a cancel that starts after confirm completed
    observe APPLIED and replay that exact proposal instead of claiming the plan
    stayed unchanged.
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        return None
    return (
        TrainingPlanConfirmationProposal.query
        .filter_by(user_id=user_id)
        .order_by(TrainingPlanConfirmationProposal.id.desc())
        .populate_existing()
        .with_for_update()
        .first()
    )


def create_or_reuse_pending(
        user_id, *, lineage_id, mutation_version, snapshot_fingerprint,
        command_type, command_payload, command_fingerprint, reason_codes,
        summary):
    """Insert a pending proposal, or reuse the identical still-valid one.

    A *different* pending proposal is a conflict, not a silent stack and not
    an automatic supersede — the user must cancel first. Same fingerprint
    bound to the same plan state is the same request and is reused.
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("user_id is required")

    # D1 (LP21): staging an AI-requested proposal inside an operation is a
    # publication of its result; fenced under the owner lock, then the insert.
    from app.services import ai_consent
    try:
        operation = ai_consent.fence_active(user_id)
    except ai_consent.ConsentDenied:
        db.session.rollback()
        raise
    command_payload = dict(command_payload)
    if operation is not None:
        # The proposal remembers the operation that PROPOSED it: confirmation
        # in a later turn applies it under that authority, never a newer one.
        command_payload[ai_consent.PAYLOAD_AUTHORITY_KEY] = operation.to_context()
        capabilities = ai_consent.active_capabilities()
        if capabilities:
            # ... and the capability authorities it was proposed under (#533).
            command_payload[ai_consent.PAYLOAD_CAPABILITY_KEY] = [
                authority.to_context() for authority in capabilities]
    from app.services import coach_conversation_scope
    from app.services.plan_owner_lock import lock_plan_owner
    lock_plan_owner(user_id)
    binding = coach_conversation_scope.stamp()
    if binding is not None:
        if binding["conversation"] is not None:
            if not coach_conversation_scope.conversation_exists(user_id, binding["conversation"]):
                db.session.rollback()
                raise PendingConfirmationConflict("the origin conversation was deleted")
        # Coach conversations Phase 1: the conversation that proposed it.
        command_payload[coach_conversation_scope.PAYLOAD_KEY] = binding

    reconciled = None
    existing = get_pending(user_id)
    if existing is not None:
        verdict = binding_verdict(user_id, existing)
        if verdict == coach_conversation_scope.STALE:
            # Never actionable (deleted origin, older D1 generation, unbound
            # while enforced): retired in this transaction, then replaced.
            existing = lock_proposal(user_id, existing.public_id)
            if existing is not None and existing.status == STATUS_PENDING:
                if _retire_locked(user_id, existing):
                    reconciled = existing
                db.session.flush()
            existing = None
        elif verdict == coach_conversation_scope.OTHER:
            coach_conversation_scope.elsewhere(
                user_id, (existing.command_payload or {}).get(
                    coach_conversation_scope.PAYLOAD_KEY), pending_domain(existing))
            db.session.rollback()
            raise PendingConfirmationConflict("a pending plan confirmation exists")
    if existing is not None:
        if _same_intent(existing, lineage_id, mutation_version,
                        snapshot_fingerprint, command_fingerprint):
            db.session.rollback()  # release the fence's owner lock
            return existing, True
        db.session.rollback()
        raise PendingConfirmationConflict("a pending plan confirmation exists")

    row = TrainingPlanConfirmationProposal(
        user_id=user_id,
        plan_lineage_id=lineage_id,
        base_mutation_version=mutation_version,
        base_snapshot_fingerprint=snapshot_fingerprint,
        command_type=command_type,
        command_payload=dict(command_payload),
        command_fingerprint=command_fingerprint,
        reason_codes=list(reason_codes),
        summary=_clip_summary(summary),
        status=STATUS_PENDING,
    )
    db.session.add(row)
    try:
        db.session.commit()
        _settle()
    except IntegrityError:
        db.session.rollback()
        raced = get_pending(user_id)
        if (raced is not None and binding_verdict(user_id, raced) == coach_conversation_scope.CURRENT
                and _same_intent(
                raced, lineage_id, mutation_version, snapshot_fingerprint,
                command_fingerprint)):
            return raced, True
        if raced is not None:
            raise PendingConfirmationConflict(
                "a pending plan confirmation exists") from None
        raise
    if reconciled is not None:
        emit_training_confirmation(user_id, reconciled)
    _analytics_training_proposal(user_id, "axis_v2_coach_change_proposed", row)
    return row, False


def _analytics_training_proposal(user_id, name, row):
    """Product analytics v2 (DELTA-1): post-commit, non-undo training proposals only.

    OFF is inert: no attribute of the (expired) row is read, so no SQL runs."""
    from app.services import product_analytics
    if not product_analytics.enabled():
        return
    if row is None or row.command_type == "undo_last_change":
        return
    from app.services.product_analytics.emit import emit_authoritative
    emit_authoritative(user_id, name, f"plan_confirmation:{row.public_id}", {"domain": "training"})


def stored_generation(row):
    """The proposing operation's D1 generation (``None`` when absent)."""
    from app.services import ai_consent
    payload = row.command_payload if isinstance(row.command_payload, dict) else {}
    authority = payload.get(ai_consent.PAYLOAD_AUTHORITY_KEY)
    generation = authority.get("generation") if isinstance(authority, dict) else None
    return generation if type(generation) is int else None


def binding_verdict(user_id, row):
    """Coach conversations Phase 1 verdict (current/other/stale) for ``row``."""
    from app.services import coach_conversation_scope
    payload = row.command_payload if isinstance(row.command_payload, dict) else {}
    stamp = payload.get(coach_conversation_scope.PAYLOAD_KEY)
    generation = stored_generation(row)
    if (stamp is None and row.command_type == NUTRITION_COMMAND
            and not coach_conversation_scope.enforced()):
        from app.services.nutrition_plan_mutation import service
        generation = service.legacy_quote_generation(user_id, row)
    return coach_conversation_scope.verdict(user_id, stamp, stored_generation=generation)


def pending_binding(user_id, command_type):
    """``(verdict, stored stamp)`` of the owner's PENDING proposal of
    ``command_type``, else ``None``. A binding fact only: never the row or its
    content (the proposal stays readable only inside the Coach turn)."""
    if type(user_id) is not int or user_id <= 0 or not isinstance(command_type, str):
        return None
    from app.services import coach_conversation_scope
    row = TrainingPlanConfirmationProposal.query.filter_by(
        user_id=user_id, status=STATUS_PENDING, command_type=command_type).first()
    if row is None:
        return None
    payload = row.command_payload if isinstance(row.command_payload, dict) else {}
    return binding_verdict(user_id, row), payload.get(coach_conversation_scope.PAYLOAD_KEY)


#: ``nutrition_plan_mutation.service.COMMAND`` (kept literal: this package
#: never imports a plan domain; pinned by the conversation tests).
NUTRITION_COMMAND = "nutrition_plan_edit"


def pending_domain(row):
    return "nutrition_plan" if row.command_type == NUTRITION_COMMAND else "training_plan"


def cancel_pending(user_id):
    """Cancel the user's pending proposal. Idempotent. Never mutates the plan.

    Takes the proposal row lock before the status transition so a confirmer
    that already observed the same pending row cannot apply after this
    cancellation commits.
    """
    pending = get_pending(user_id)
    if pending is None:
        return None
    row = lock_proposal(user_id, pending.public_id)
    if row is None or row.status != STATUS_PENDING:
        if row is not None:
            db.session.rollback()
        return None
    row.status = STATUS_CANCELLED
    row.resolved_at = datetime.utcnow()
    db.session.commit()
    _settle()
    return row


def mark_applied(user_id, public_id):
    """Bookkeeping after PlanMutationService has already committed.

    Conditional on PENDING so a concurrent confirmer that lost the mutation
    race (and replayed) converges without rewriting an already-applied row.
    Returns the row when this caller performed the transition, else ``None``.
    """
    if not public_id:
        return None
    updated = (
        TrainingPlanConfirmationProposal.query
        .filter_by(user_id=user_id, public_id=public_id, status=STATUS_PENDING)
        .update(
            {"status": STATUS_APPLIED, "resolved_at": datetime.utcnow()},
            synchronize_session=False,
        )
    )
    db.session.commit()
    _settle()
    if not updated:
        return (
            TrainingPlanConfirmationProposal.query
            .filter_by(user_id=user_id, public_id=public_id)
            .one_or_none()
        )
    row = (
        TrainingPlanConfirmationProposal.query
        .filter_by(user_id=user_id, public_id=public_id)
        .one_or_none()
    )
    emit_training_confirmation(user_id, row)
    return row


def emit_training_confirmation(user_id, row):
    _analytics_training_proposal(user_id, "axis_v2_coach_change_confirmed", row)


def _retire_locked(user_id, row):
    if row.command_type == NUTRITION_COMMAND:
        from app.services.nutrition_plan_mutation import service
        service.retire_locked_quote(user_id, row)
        return False
    from app.services.coach_plan_tools.executor import committed_training_confirmation
    committed = committed_training_confirmation(user_id, row)
    row.status = STATUS_APPLIED if committed else STATUS_STALE
    row.resolved_at = datetime.utcnow()
    return committed


def mark_stale(user_id, public_id):
    """Retire the exact pending proposal and any paired Nutrition operation."""
    from app.services.plan_owner_lock import lock_plan_owner
    lock_plan_owner(user_id)
    pending = lock_proposal(user_id, public_id)
    if pending is None or pending.status != STATUS_PENDING:
        db.session.rollback()
        return None
    reconciled = _retire_locked(user_id, pending)
    db.session.commit()
    _settle()
    if reconciled:
        emit_training_confirmation(user_id, pending)
    return pending


def _same_intent(row, lineage_id, mutation_version, snapshot_fingerprint,
                 command_fingerprint):
    return (
        row.plan_lineage_id == lineage_id
        and row.base_mutation_version == mutation_version
        and row.base_snapshot_fingerprint == snapshot_fingerprint
        and row.command_fingerprint == command_fingerprint
    )


def _settle():
    """Leave no leftover read transaction after a committed proposal write."""
    try:
        session = db.session()
        if not session.in_transaction():
            return
        if session.new or session.dirty or session.deleted:
            return
        session.rollback()
    except Exception:
        current_app.logger.debug(
            "Plan confirmation transaction cleanup failed", exc_info=True)


def _clip_summary(summary):
    text = (summary or "").strip()
    return text[:_SUMMARY_MAX]
