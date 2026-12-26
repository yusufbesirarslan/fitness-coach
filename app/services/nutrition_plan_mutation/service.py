"""C1 unit-of-work owner: durable preparation, confirmation, replay and undo.

No route/tool registration here; the C2 Coach bridge
(``coach_plan_tools.nutrition``) is the only caller. No public nutrient or arbitrary plan input. Callers
derive owner and both authorities server-side. One estimate per operation key;
ambiguous/crashed dispatch is never automatically retried. Cancel preparation
explicitly to release an interrupted claim. Failed estimation never writes a
plan, proposal or mutation journal (only bounded operation failure bookkeeping).

Lock order: owner -> proposal -> operation -> canonical plan.
All full Nutrition replacements already share this owner lock. Prepared and
training confirmations share the EXISTING one-pending-per-owner table/index.
"""
from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
import re
import secrets

from sqlalchemy import select

from app.extensions import db
from app.models import User, NutritionPlanEditOperation as Operation, NutritionPlanMutationRecord as Record, TrainingPlanConfirmationProposal as Proposal
from app.services import ai_consent, coach_conversation_scope as conversation_scope, nutrition_plan_store as store
from app.services.goal_pace import calorie_minimum
from app.services.nutrition_plan_schema import validate_nutrition_plan_for_save, with_server_facts
from app.services.plan_owner_lock import lock_plan_owner
from app.services.plan_mutation.context import validate_context
from app.services.plan_confirmation import has_pending, lock_proposal, pending_public_id
from . import access, estimation
from .access import Authorities
from .document import Edit, EditError, finish_edit, parse_snapshot, target_edit

COMMAND = "nutrition_plan_edit"
BELOW_MINIMUM = "below_minimum"
SOURCE = "independent_whole_meal_estimate"
ESTIMATE_NOTICE = ("Recalculated nutrients are estimates. Estimates for unchanged foods "
                   "in the affected meal may also change.")


@dataclass(frozen=True)
class Result:
    status: str
    operation_id: str | None = None
    proposal_id: str | None = None
    mutation_id: str | None = None
    plan_data: str | None = None
    plan_version: int | None = None
    replayed: bool = False
    is_current: bool = False
    estimated: bool = False
    estimate_notice: str | None = None
    requires_confirmation: bool = False


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def _entry(owner):
    access.gate()
    if type(owner) is not int or owner <= 0:
        raise EditError("invalid_owner")
    if db.session.new or db.session.dirty or db.session.deleted:
        raise EditError("transaction_busy")


def _plan(owner):
    row = store.newest_plan_query(owner).populate_existing().with_for_update().first()
    if row is None:
        raise EditError("plan_not_found")
    if ((row.lineage_id is not None and (not isinstance(row.lineage_id, str) or not row.lineage_id))
            or type(row.mutation_version) is not int or row.mutation_version < 0):
        raise EditError("plan_history_unavailable")
    return row


def _bound(plan, op):
    # New claims bind the canonical row as well as its exact state. A row
    # inserted by old code may lack lineage: allocate only in the claim and
    # adopt it atomically at confirmation, never during a failed estimate.
    payload = op.command_payload
    if "plan_id" in payload or "base_lineage_id" in payload:
        identity = (type(payload.get("plan_id")) is int
                    and "base_lineage_id" in payload
                    and (payload["base_lineage_id"] is None
                         or isinstance(payload["base_lineage_id"], str))
                    and plan.id == payload["plan_id"]
                    and plan.lineage_id == payload["base_lineage_id"])
    else:
        identity = plan.lineage_id == op.plan_lineage_id
    return (identity
            and plan.mutation_version == op.base_version and plan.plan_data == op.before_snapshot)


def _authorities(owner, op):
    return Authorities.from_context(owner, op.command_payload.get("authorities"))


def _fence(owner, op):
    authorities = _authorities(owner, op)
    access.fence(owner, authorities)
    return authorities


def _operation(owner, **filters):
    return Operation.query.filter_by(user_id=owner, **filters).populate_existing().first()


def _record(owner, key):
    return Record.query.filter_by(user_id=owner, idempotency_key=key).first()


def _result(op, replayed=False):
    return Result(op.status, operation_id=op.public_id, proposal_id=op.proposal_public_id,
                  plan_data=op.after_snapshot, plan_version=op.base_version,
                  replayed=replayed, estimated=op.status == "prepared",
                  estimate_notice=ESTIMATE_NOTICE if op.status == "prepared" else None,
                  requires_confirmation=op.status == "prepared")


def _record_result(record, plan, replayed, operation_id=None, proposal_id=None):
    current = (plan.lineage_id == record.plan_lineage_id
               and plan.mutation_version == record.after_version
               and plan.plan_data == record.after_snapshot)
    estimated = record.nutrient_source == SOURCE
    return Result("applied", operation_id, proposal_id, record.public_id,
                  record.after_snapshot, record.after_version, replayed, current,
                  estimated, ESTIMATE_NOTICE if estimated else None)


def _replay(owner, op):
    _fence(owner, op)
    if op.status == "failed":
        raise EditError(op.failure_code or "estimate_unavailable")
    if op.status == "applied":
        record = _record(owner, op.idempotency_key)
        if record is None:
            raise EditError("history_unavailable")
        return _record_result(record, _plan(owner), True, op.public_id, op.proposal_public_id)
    return _result(op, True)


def _stamp_conversation(payload):
    """Coach conversations Phase 1: record the conversation (and D1
    generation) of the Coach turn that staged this quote (contract §7).
    Readers use the proposal row's stamp; the operation's lets a
    conversation delete cancel an in-flight estimate."""
    binding = conversation_scope.stamp()
    if binding is not None:
        payload[conversation_scope.PAYLOAD_KEY] = binding
    return payload


def _quote_binding(owner, payload):
    stamped = payload.get(conversation_scope.PAYLOAD_KEY)
    if stamped is None and not conversation_scope.enforced():
        # Pre-Phase-1 C1 quotes store their original authority on the operation.
        return conversation_scope.CURRENT
    return conversation_scope.verdict(owner, stamped)


def legacy_quote_generation(owner, proposal):
    op = _operation(owner, proposal_public_id=proposal.public_id)
    if op is None or proposal.command_payload.get("operation_id") != op.public_id:
        return None
    context = op.command_payload.get("authorities") or {}
    coach = context.get("coach") if isinstance(context, dict) else None
    return coach.get("generation") if isinstance(coach, dict) else None


def quote_disposition(owner, proposal):
    """Read-only durable disposition of one Coach quote (#547 F-RBR-01).

    ``applied`` / ``undone`` only when the proposal, its C1 operation and the
    journal record all say applied (an undo record reverting it -> ``undone``);
    ``cancelled`` / ``stale`` / ``pending`` only when proposal and operation
    agree and nothing was applied; else ``None`` (unknown). Never writes,
    never locks; ``populate_existing`` is not used (no caller lock to honour).
    """
    payload = proposal.command_payload if isinstance(proposal.command_payload, dict) else {}
    op = Operation.query.filter_by(user_id=owner, public_id=payload.get("operation_id")).first()
    if op is None or op.proposal_public_id != proposal.public_id:
        return None
    if proposal.status == "applied" or op.status == "applied":
        record = _record(owner, op.idempotency_key)
        if (proposal.status != "applied" or op.status != "applied" or record is None
                or record.operation_kind != "mutation"):
            return None
        reverted = db.session.query(Record.id).filter_by(
            user_id=owner, reverts_mutation_id=record.id).first()
        return "undone" if reverted is not None else "applied"
    agree = {"pending": ("prepared",), "cancelled": ("cancelled",),
             "stale": ("stale", "prepared", "cancelled", "failed")}
    if op.status in agree.get(proposal.status, ()):
        return proposal.status
    return None


def retire_locked_quote(owner, proposal):
    """Retire both records while the caller holds the owner and proposal locks."""
    op = _operation(owner, proposal_public_id=proposal.public_id)
    if op is not None and op.status == "prepared":
        op.status = "stale"
    proposal.status, proposal.resolved_at = "stale", datetime.utcnow()


def _retire_unusable_quote(owner, public_id):
    proposal = lock_proposal(owner, public_id)
    if proposal is None or proposal.status != "pending":
        return
    verdict = _quote_binding(owner, proposal.command_payload)
    if verdict == conversation_scope.OTHER:
        return
    if verdict == conversation_scope.CURRENT:
        op = _operation(owner, proposal_public_id=proposal.public_id)
        if op is not None and op.status == "prepared":
            try:
                _fence(owner, op)
                return
            except ai_consent.ConsentDenied as denied:
                if denied.status >= 500:
                    raise
    retire_locked_quote(owner, proposal)
    db.session.flush()


def plan_minimum(owner):
    """The lowest daily energy the app plans for this account."""
    return int(calorie_minimum(db.session.execute(
        select(User.gender).where(User.id == owner)).scalar_one_or_none()))


def _day_energy(snapshot):
    """The day total every view shows for this snapshot; ``None`` when unknown."""
    return with_server_facts(validate_nutrition_plan_for_save(
        json.loads(snapshot.raw))).get("toplam_kalori")


def _require_minimum(owner, prepared):
    """An edit may not take the day below the minimum, or further below it.

    A plan that is already below it can still be raised. An unknown day total
    proves nothing and refuses nothing. Undo restores a plan the owner already
    had and is not checked here.
    """
    after = _day_energy(prepared.after)
    if after is None or after >= plan_minimum(owner):
        return
    before = _day_energy(prepared.before)
    if before is None or after < before:
        raise EditError(BELOW_MINIMUM)


def prepare_edit(owner, edit, context, *, authorities):
    """Read canonical state, claim key, estimate outside tx, persist one quote.

    The typed edit contains no plan/owner IDs and no nutrients. No-op and bad
    references avoid a provider call. Retries reuse the exact durable result.
    """
    _entry(owner)
    context = validate_context(context)
    if not isinstance(edit, Edit):
        raise EditError("invalid_edit")
    fingerprint = _digest({"edit": asdict(edit), "actor": context.actor, "reason": context.reason})
    try:
        lock_plan_owner(owner)
        op = _operation(owner, idempotency_key=context.idempotency_key)
        if op is not None:
            if (_quote_binding(owner, op.command_payload) != conversation_scope.CURRENT
                    or op.command_fingerprint != fingerprint):
                raise EditError("idempotency_conflict")
            result = _replay(owner, op)
            db.session.rollback()
            return result
        access.fence(owner, authorities)
        binding = conversation_scope.current()
        if binding is not None:
            if not conversation_scope.conversation_exists(owner, binding.conversation_id):
                raise EditError("proposal_unavailable")
        if _record(owner, context.idempotency_key) is not None:
            raise EditError("idempotency_conflict")
        pending_quote = pending_public_id(owner, COMMAND)
        if pending_quote is not None:
            _retire_unusable_quote(owner, pending_quote)
        # Recover rows left by earlier proposal-only retirement, under the
        # same owner lock as normal pair transitions.
        stranded = _operation(owner, status="prepared")
        if stranded is not None:
            paired = lock_proposal(owner, stranded.proposal_public_id)
            if paired is None or paired.status != "pending":
                stranded.status = "stale"
                db.session.flush()
        if has_pending(owner) or Operation.query.filter(
                Operation.user_id == owner, Operation.status.in_(("estimating", "prepared"))).first():
            raise EditError("pending_change_exists")
        plan = _plan(owner)
        target = target_edit(parse_snapshot(plan.plan_data), edit)
        op = Operation(user_id=owner, idempotency_key=context.idempotency_key,
            command_fingerprint=fingerprint,
            command_payload=_stamp_conversation({"edit": asdict(edit), "authorities": authorities.to_context(),
                                    "actor": context.actor, "reason": context.reason,
                                    "plan_id": plan.id, "base_lineage_id": plan.lineage_id}),
            plan_lineage_id=plan.lineage_id or secrets.token_urlsafe(32), base_version=plan.mutation_version,
            before_snapshot=plan.plan_data, after_snapshot=plan.plan_data if not target.changed else None,
            status="estimating" if target.changed else "no_op")
        db.session.add(op)
        db.session.flush()
        public_id = op.public_id
        result = _result(op)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    if not target.changed:
        return result
    try:
        # Every physical call still uses the existing D1/provider/allowance/
        # spend/concurrency guards. No open SQL transaction across provider I/O.
        if db.session().in_transaction():
            raise EditError("transaction_busy")
        with ai_consent.operation_scope(authorities.nutrition):
            nutrients = estimation.estimate_meal(target.items, target.edited)
        prepared = finish_edit(target, nutrients)
        return _publish(owner, public_id, prepared)
    except Exception as error:
        db.session.rollback()
        _fail(owner, public_id, BELOW_MINIMUM if str(error) == BELOW_MINIMUM
              and isinstance(error, EditError) else "estimate_unavailable")
        raise


def _fail(owner, public_id, code):
    # Failure bookkeeping cannot publish content or revive a cancelled claim.
    try:
        lock_plan_owner(owner)
        op = _operation(owner, public_id=public_id)
        if op is not None and op.status == "estimating":
            op.status, op.failure_code = "failed", code
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise EditError("operation_unavailable") from None


def _publish(owner, public_id, prepared):
    try:
        lock_plan_owner(owner)
        op = _operation(owner, public_id=public_id)
        if op is None or op.status != "estimating":
            raise EditError("proposal_unavailable")
        if _quote_binding(owner, op.command_payload) != conversation_scope.CURRENT:
            raise EditError("proposal_unavailable")
        _fence(owner, op)
        plan = _plan(owner)
        if not _bound(plan, op) or prepared.before.raw != op.before_snapshot:
            raise EditError("plan_stale")
        _require_minimum(owner, prepared)
        if has_pending(owner):
            raise EditError("pending_change_exists")
        proposal = Proposal(user_id=owner, plan_lineage_id=op.plan_lineage_id,
            base_mutation_version=op.base_version,
            base_snapshot_fingerprint=prepared.before.digest, command_type=COMMAND,
            command_payload=_stamp_conversation({"operation_id": op.public_id}),
            command_fingerprint=op.command_fingerprint,
            reason_codes=["whole_meal_reestimated", "unchanged_food_estimates_may_change"],
            summary=ESTIMATE_NOTICE, status="pending")
        db.session.add(proposal)
        db.session.flush()
        op.after_snapshot, op.status, op.proposal_public_id = prepared.after.raw, "prepared", proposal.public_id
        result = _result(op)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    _analytics(owner, "axis_v2_coach_change_proposed", f"plan_confirmation:{result.proposal_id}")
    return result


def _analytics(owner, name, canonical_ref):
    """Product analytics v2 (DELTA-1): post-commit; never raises into the edit."""
    from app.services.product_analytics.emit import emit_authoritative
    emit_authoritative(owner, name, canonical_ref, {"domain": "nutrition"})


def cancel_preparation(owner, operation_id):
    """Release an interrupted estimator claim without ever retrying its AI call."""
    _entry(owner)
    try:
        lock_plan_owner(owner)
        op = _operation(owner, public_id=operation_id)
        if op is None:
            raise EditError("proposal_unavailable")
        # Cancellation discards private work; withdrawn AI authority must not
        # prevent the authenticated owner from releasing an interrupted claim.
        if op.status not in ("estimating", "cancelled") or op.proposal_public_id is not None:
            raise EditError("proposal_unavailable")
        op.status = "cancelled"
        result = _result(op)
        db.session.commit()
        return result
    except Exception:
        db.session.rollback()
        raise


@dataclass(frozen=True)
class Quote:
    """Detached read of one owner-scoped quote (C2 display/dispatch only)."""
    proposal_id: str
    status: str
    edit: dict
    before: str
    after: str


def find_quote(owner, proposal_id=None):
    """The owner's PENDING quote, or the named quote in any state; else None.

    Read-only; the caller settles its read transaction. Owner-scoped by query
    and the proposal/operation pair must agree exactly, so a foreign, Training
    or tampered id is simply absent.
    """
    if type(owner) is not int or owner <= 0:
        return None
    filters = {"user_id": owner, "command_type": COMMAND}
    if proposal_id is None:
        filters["status"] = "pending"
    elif isinstance(proposal_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{20,64}", proposal_id):
        filters["public_id"] = proposal_id
    else:
        return None
    proposal = Proposal.query.filter_by(**filters).first()
    if proposal is None or not isinstance(proposal.command_payload, dict):
        return None
    op = _operation(owner, proposal_public_id=proposal.public_id)
    if (op is None or op.after_snapshot is None
            or proposal.command_payload.get("operation_id") != op.public_id
            or not isinstance(op.command_payload.get("edit"), dict)
            or (proposal_id is None and op.status != "prepared")):
        return None
    return Quote(proposal.public_id, proposal.status, dict(op.command_payload["edit"]),
                 op.before_snapshot, op.after_snapshot)


def check_pending_quote(owner, proposal_id=None):
    """Return (available quote, denied) using the quote's original grants.

    A definitive denial retires the exact pair using the resolution lock
    order. A temporary failure withholds it and leaves it recoverable.
    """
    _entry(owner)
    if proposal_id is None:
        proposal_id = (Proposal.query.filter_by(user_id=owner, command_type=COMMAND, status="pending")
                       .with_entities(Proposal.public_id).scalar())
        if proposal_id is None:
            return None, False
    operation_id = None
    try:
        lock_plan_owner(owner)
        proposal = lock_proposal(owner, proposal_id)
        if (proposal is None or proposal.command_type != COMMAND
                or proposal.status != "pending"):
            # A concurrent resolver consumed the observed quote. A bare
            # decision still must not fall through to another pending action.
            return None, True
        op = _operation(owner, proposal_public_id=proposal.public_id)
        if (op is None or op.status != "prepared"
                or proposal.command_payload.get("operation_id") != op.public_id):
            return None, True
        operation_id = op.public_id
        verdict = _quote_binding(owner, proposal.command_payload)
        if verdict == conversation_scope.OTHER:
            return None, True
        if verdict == conversation_scope.STALE:
            if proposal.status == "pending":
                retire_locked_quote(owner, proposal)
                db.session.commit()
            return None, True
        _fence(owner, op)
        quote = find_quote(owner, proposal_id)
        return quote, quote is None
    except ai_consent.ConsentDenied as denied:
        db.session.rollback()
        if denied.status >= 500:
            raise
        if operation_id is not None:
            _retire_denied(owner, operation_id, proposal_id)
        return None, True
    finally:
        db.session.rollback()


def release_unavailable(owner, proposal_id):
    """Owner-only cancel of a quote stranded while the boundary is CLOSED.

    Rollback hazard: closing the source gate would otherwise leave a pending
    quote holding the shared one-pending slot (blocking Training proposals)
    with no way to answer it. Like ``cancel_preparation``, releasing private
    unapplied work needs no AI authority; this never writes a plan or journal
    and refuses while the boundary is open (``resolve_edit`` owns that case).
    """
    if type(owner) is not int or owner <= 0:
        raise EditError("invalid_owner")
    if access.NUTRITION_EDITS_ENABLED and access.APPROVED_COACH_EDIT_DISCLOSURES:
        raise EditError("proposal_unavailable")
    if db.session.new or db.session.dirty or db.session.deleted:
        raise EditError("transaction_busy")
    try:
        lock_plan_owner(owner)
        proposal = lock_proposal(owner, proposal_id)
        if proposal is None or proposal.command_type != COMMAND:
            raise EditError("proposal_unavailable")
        verdict = _quote_binding(owner, proposal.command_payload)
        if verdict == conversation_scope.OTHER:
            raise EditError("proposal_unavailable")
        if verdict == conversation_scope.STALE:
            if proposal.status == "pending":
                retire_locked_quote(owner, proposal)
                db.session.commit()
            raise EditError("plan_stale")
        op = _operation(owner, public_id=proposal.command_payload.get("operation_id"))
        if op is None or op.proposal_public_id != proposal.public_id:
            raise EditError("proposal_unavailable")
        if op.status == "cancelled" and proposal.status == "cancelled":
            result = _result(op, True)
            db.session.rollback()
            return result
        if op.status != "prepared" or proposal.status != "pending":
            raise EditError("proposal_unavailable")
        op.status, proposal.status, proposal.resolved_at = "cancelled", "cancelled", datetime.utcnow()
        result = _result(op)
        db.session.commit()
        return result
    except Exception:
        db.session.rollback()
        raise


def interrupted_preparations(owner, started_before):
    """Public ids of this owner's estimator claims started before a bound.

    Estimation runs inside one bounded request; a claim older than that bound
    is an interrupted request, released only via ``cancel_preparation``.
    """
    if type(owner) is not int or owner <= 0:
        return []
    return [op.public_id for op in Operation.query.filter(
        Operation.user_id == owner, Operation.status == "estimating",
        Operation.created_at < started_before)]


def resolve_edit(owner, proposal_id, decision):
    """Named Confirm/Cancel, no model/Coach turn/allowance operation here."""
    _entry(owner)
    if decision not in ("confirm", "cancel") or not isinstance(proposal_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", proposal_id):
        raise EditError("invalid_decision")
    operation_id = None
    try:
        lock_plan_owner(owner)
        proposal = lock_proposal(owner, proposal_id)
        if proposal is None or proposal.command_type != COMMAND:
            raise EditError("proposal_unavailable")
        op = _operation(owner, public_id=proposal.command_payload.get("operation_id"))
        if op is None or op.proposal_public_id != proposal.public_id:
            raise EditError("proposal_unavailable")
        operation_id = op.public_id
        verdict = _quote_binding(owner, proposal.command_payload)
        if verdict == conversation_scope.OTHER:
            raise EditError("proposal_unavailable")
        if verdict == conversation_scope.STALE:
            if proposal.status == "pending":
                retire_locked_quote(owner, proposal)
                db.session.commit()
            raise EditError("plan_stale")
        _fence(owner, op)
        if op.status == "applied":
            result = _record_result(_record(owner, op.idempotency_key), _plan(owner), True, op.public_id, proposal.public_id)
            if not result.is_current:
                raise EditError("plan_stale")
            db.session.rollback()
            return result
        if decision == "cancel" and op.status == "cancelled":
            result = _result(op, True)
            db.session.rollback()
            return result
        if op.status == "stale" or proposal.status == "stale":
            raise EditError("plan_stale")
        if op.status != "prepared" or proposal.status != "pending":
            raise EditError("proposal_unavailable")
        if decision == "cancel":
            op.status, proposal.status, proposal.resolved_at = "cancelled", "cancelled", datetime.utcnow()
            result = _result(op)
            db.session.commit()
            return result
        plan = _plan(owner)
        if not _bound(plan, op):
            op.status, proposal.status, proposal.resolved_at = "stale", "stale", datetime.utcnow()
            db.session.commit()
            raise EditError("plan_stale")
        # Reconstruct from immutable typed intent + stored complete quote;
        # no client/model totals or recomputation provider call at confirmation.
        record = Record(user_id=owner, plan_lineage_id=op.plan_lineage_id,
            idempotency_key=op.idempotency_key, command_fingerprint=op.command_fingerprint,
            operation_kind="mutation", before_version=op.base_version,
            after_version=op.base_version + 1, before_snapshot=op.before_snapshot,
            after_snapshot=op.after_snapshot, nutrient_source=SOURCE)
        db.session.add(record)
        store.write_targeted_locked(plan, lineage_id=op.plan_lineage_id,
            version=op.base_version, before=op.before_snapshot, after=op.after_snapshot,
            before_lineage_id=op.command_payload.get("base_lineage_id", op.plan_lineage_id))
        op.status, proposal.status, proposal.resolved_at = "applied", "applied", datetime.utcnow()
        db.session.flush()
        result = _record_result(record, plan, False, op.public_id, proposal.public_id)
        db.session.commit()
        _analytics(owner, "axis_v2_coach_mutation_applied", f"nutrition_plan_edit:{operation_id}")
        return result
    except ai_consent.ConsentDenied as denied:
        db.session.rollback()
        if denied.status < 500 and operation_id is not None:
            _retire_denied(owner, operation_id, proposal_id)
        raise
    except Exception:
        db.session.rollback()
        raise


def _retire_denied(owner, operation_id, proposal_id):
    """Retire unusable original authority; never publish or mutate plan data."""
    if ai_consent.current_subject() not in (None, owner):
        return
    try:
        lock_plan_owner(owner)
        proposal = lock_proposal(owner, proposal_id)
        if (proposal is not None and proposal.command_type == COMMAND
                and proposal.status == "pending"
                and proposal.command_payload.get("operation_id") == operation_id):
            retire_locked_quote(owner, proposal)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def undo_last_change(owner, context, *, authorities):
    """Append a forward version restoring exact bytes; never call an estimator."""
    _entry(owner)
    context = validate_context(context)
    fingerprint = _digest({"command": "undo_nutrition_plan_change"})
    try:
        lock_plan_owner(owner)
        access.fence(owner, authorities)
        conversation_scope.require_live_origin(db.session.connection(), owner)
        prior = _record(owner, context.idempotency_key)
        plan = _plan(owner)
        if prior is not None:
            if prior.command_fingerprint != fingerprint:
                raise EditError("idempotency_conflict")
            result = _record_result(prior, plan, True)
            db.session.rollback()
            return result
        if _operation(owner, idempotency_key=context.idempotency_key) is not None:
            raise EditError("idempotency_conflict")
        reverted = db.session.query(Record.reverts_mutation_id).filter(
            Record.user_id == owner, Record.reverts_mutation_id.isnot(None))
        target = Record.query.filter(Record.user_id == owner,
            Record.plan_lineage_id == plan.lineage_id, Record.operation_kind == "mutation",
            Record.id.notin_(reverted)).order_by(Record.id.desc()).first()
        if target is None:
            raise EditError("undo_unavailable")
        if plan.plan_data != target.after_snapshot or plan.mutation_version < target.after_version:
            raise EditError("plan_stale")
        before, version = plan.plan_data, plan.mutation_version
        record = Record(user_id=owner, plan_lineage_id=plan.lineage_id,
            idempotency_key=context.idempotency_key, command_fingerprint=fingerprint,
            operation_kind="undo", before_version=version, after_version=version + 1,
            before_snapshot=before, after_snapshot=target.before_snapshot,
            reverts_mutation_id=target.id)
        db.session.add(record)
        store.write_targeted_locked(plan, lineage_id=plan.lineage_id,
            version=version, before=before, after=target.before_snapshot)
        db.session.flush()
        result = _record_result(record, plan, False)
        db.session.commit()
        return result
    except Exception:
        db.session.rollback()
        raise
