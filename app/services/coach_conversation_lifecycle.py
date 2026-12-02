"""Authenticated lifecycle outcomes for replayed proposal markers (#547 F-RBR-01).

Coach conversations Phase 1 contract §6 (lifecycle revision). A proposal reply
reaches the provider only as a fixed ``[server]`` marker. Before this module the
marker never said what happened next: a native Confirm writes a standalone,
unsigned, display-only resolution note that the context builder (correctly)
never replays, so a later turn in the same chat believed confirmed changes were
still pending (r5 D1 ``eccb5b3266fc``/``d64806554dcc``).

The outcome is NOT read from that note (best-effort, may be missing), from
assistant prose, from user claims or from the absence of a pending row. It is
re-derived at replay time from the durable records of the ONE proposal the
reply was bound to when it was signed (``coach_memory_provenance`` reference,
``memory_manager._proposal_ref``):

* ownership: the proposal row is looked up by its id AND the owner;
* origin: its conversation stamp names this conversation (or none, for a
  proposal staged while conversations were not enforced) and this owner;
* generation: the proposing D1 generation equals the signed turn's generation;
* disposition:
  - Training: the immutable plan-mutation journal entry for the proposal's
    confirmation key (``executor.committed_training_confirmation``) proves
    APPLIED; a journal ``reverts_mutation_id`` pointing at it proves UNDONE;
  - Nutrition: proposal AND C1 operation ``applied`` (written in the same
    transaction as the plan) plus its journal record prove APPLIED; an undo
    record reverting it proves UNDONE;
  - CANCELLED / RETIRED only from the durable status with no applied evidence;
  - PENDING only for a pending row that is still actionable in this
    conversation (``binding_verdict`` CURRENT) with no applied evidence.

Anything else is UNKNOWN, which says nothing about pending or applied. The
markers carry no plan content, no resolution text and no tool payload: only
the domain, whether it was an undo, and the outcome class. A historical
outcome is labelled as history; the current plan is only what a current read
returns.
"""
from app.extensions import db

APPLIED = "applied"
APPLIED_UNDONE = "applied_undone"
CANCELLED = "cancelled"
RETIRED = "retired"
PENDING = "pending"
UNKNOWN = "unknown"

_DOMAIN_LABEL = {"training_plan": "Training plan", "nutrition_plan": "Nutrition plan"}

PROPOSAL_UNKNOWN = ("[server] The app showed the user a proposed change with Confirm/Cancel "
                    "buttons. Its outcome is not known here: do not say it is pending or "
                    "applied; read the saved plan if it matters.")

_OUTCOME_TEXT = {
    APPLIED: ("Server record: the user confirmed it and it was applied. That is history, "
              "not the current plan; read the saved plan for current details."),
    APPLIED_UNDONE: ("Server record: the user confirmed it and it was applied, and that "
                     "change was later undone. Read the saved plan for current details."),
    CANCELLED: "Server record: the user cancelled it; it was not applied.",
    RETIRED: ("Server record: it expired or was withdrawn without being applied and can "
              "no longer be confirmed."),
    PENDING: "Server record: it is still waiting for the user's Confirm or Cancel.",
}


def marker(owner_id, conversation, item):
    """The replay line for one verified proposal reply (``ContextRow``)."""
    ref = item.ref if isinstance(item.ref, dict) else None
    proposal_id = ref.get("proposal") if ref is not None else None
    if type(proposal_id) is not int:
        return PROPOSAL_UNKNOWN
    try:
        with db.session.begin_nested():  # a fault rolls back only this lookup
            resolved = _resolve(owner_id, conversation, proposal_id, item.generation)
    except Exception as error:
        from flask import current_app
        current_app.logger.warning(
            "coach_context event=lifecycle_outcome_unavailable error_type=%s",
            type(error).__name__)
        resolved = None
    if resolved is None:
        return PROPOSAL_UNKNOWN
    domain, undo, outcome = resolved
    if outcome == UNKNOWN:
        return PROPOSAL_UNKNOWN
    what = (f"a proposed undo of the last {_DOMAIN_LABEL[domain]} change" if undo
            else f"a proposed {_DOMAIN_LABEL[domain]} change")
    return (f"[server] The app showed the user {what} with Confirm/Cancel buttons. "
            f"{_OUTCOME_TEXT[outcome]}")


def _resolve(owner_id, conversation, proposal_id, generation):
    from app.models import TrainingPlanConfirmationProposal
    from app.services import coach_conversation_scope as scope
    from app.services.plan_confirmation.service import (
        NUTRITION_COMMAND, binding_verdict, pending_domain,
    )
    row = (TrainingPlanConfirmationProposal.query
           .filter_by(user_id=owner_id, id=proposal_id).one_or_none())
    if row is None:
        return None
    payload = row.command_payload if isinstance(row.command_payload, dict) else {}
    stamp = payload.get(scope.PAYLOAD_KEY)
    if (not isinstance(stamp, dict) or stamp.get("owner") != owner_id
            or stamp.get("conversation") not in (conversation.id, None)
            or proposing_generation(owner_id, row) != generation):
        return None
    domain = pending_domain(row)
    if row.command_type == NUTRITION_COMMAND:
        outcome = _nutrition_outcome(owner_id, row)
        undo = False
    else:
        from app.services.coach_plan_tools.executor import is_undo_proposal
        outcome = _training_outcome(owner_id, row)
        undo = is_undo_proposal(row)
    if outcome == PENDING:
        # Actionable in THIS conversation now (live D1 generation, origin
        # exists), judged against the replayed conversation, not ambient scope.
        with scope.scope(scope.ConversationBinding(owner_id, conversation.id, None)):
            if binding_verdict(owner_id, row) != scope.CURRENT:
                outcome = UNKNOWN  # not actionable here, not yet durably retired
    return domain, undo, outcome


def bind_ref(conversation, generation, public_id):
    """#547 F-RBR-01: the durable proposal a proposal reply showed, or ``None``.

    ``public_id`` comes from the formatter that rendered the copy from that
    exact proposal (``coach_confirmation.bind_proposal``); nothing else is ever
    bound (a workout-log proposal, or copy without an id, stays unbound and is
    replayed as "outcome unknown"). The row is re-read under the owner lock
    ``record_turn`` already holds and bound only while it is still pending and
    stamped for this owner, THIS conversation (or unbound while conversations
    are not enforced) and this turn's D1 generation. Any fault -> unbound;
    persisting the turn never depends on it.
    """
    if not isinstance(public_id, str) or not public_id:
        return None
    try:
        # Savepoint: a failed statement must not abort record_turn's transaction.
        with db.session.begin_nested():
            return _bind_ref(conversation, generation, public_id)
    except Exception as error:  # never fails the turn's persistence
        from flask import current_app
        current_app.logger.warning(
            "coach_context event=proposal_ref_unavailable error_type=%s", type(error).__name__)
        return None


def _bind_ref(conversation, generation, public_id):
    from app.models import TrainingPlanConfirmationProposal
    from app.services import coach_conversation_scope
    from app.services.plan_confirmation import STATUS_PENDING
    row = (TrainingPlanConfirmationProposal.query
           .filter_by(user_id=conversation.user_id, public_id=public_id).one_or_none())
    if row is None or row.status != STATUS_PENDING:
        return None
    payload = row.command_payload if isinstance(row.command_payload, dict) else {}
    stamp = payload.get(coach_conversation_scope.PAYLOAD_KEY)
    origins = ((conversation.id,) if coach_conversation_scope.enforced()
               else (conversation.id, None))
    if (not isinstance(stamp, dict) or stamp.get("owner") != conversation.user_id
            or stamp.get("conversation") not in origins
            or proposing_generation(
                conversation.user_id, row) != generation):
        return None
    return {"proposal": row.id}


def proposing_generation(owner_id, row):
    """The D1 generation that proposed ``row``, or ``None`` when not provable.

    Training rows store the proposing Coach operation (``stored_generation``).
    A Nutrition quote stores it in its C1 operation's Coach authority; its
    conversation stamp must name the same generation.
    """
    from app.services import coach_conversation_scope as scope
    from app.services.plan_confirmation.service import NUTRITION_COMMAND, stored_generation
    payload = row.command_payload if isinstance(row.command_payload, dict) else {}
    stamp = payload.get(scope.PAYLOAD_KEY)
    stamped = stamp.get("generation") if isinstance(stamp, dict) else None
    if type(stamped) is not int:
        return None
    if row.command_type == NUTRITION_COMMAND:
        from app.services.nutrition_plan_mutation.service import legacy_quote_generation
        proposed = legacy_quote_generation(owner_id, row)
    else:
        proposed = stored_generation(row)
    return stamped if proposed == stamped else None


def _training_outcome(owner_id, row):
    from app.services.coach_plan_tools import executor
    journal = executor.training_confirmation_journal(owner_id, row)
    if journal == executor.JOURNAL_APPLIED:
        return APPLIED
    if journal == executor.JOURNAL_UNDONE:
        return APPLIED_UNDONE
    if journal is not None:
        return UNKNOWN
    return _unapplied(row.status)


def _nutrition_outcome(owner_id, row):
    from app.services.nutrition_plan_mutation.service import quote_disposition
    disposition = quote_disposition(owner_id, row)
    return {"applied": APPLIED, "undone": APPLIED_UNDONE, "cancelled": CANCELLED,
            "stale": RETIRED, "pending": PENDING}.get(disposition, UNKNOWN)


def _unapplied(status):
    from app.services.plan_confirmation.service import (
        STATUS_CANCELLED, STATUS_PENDING, STATUS_STALE, STATUS_SUPERSEDED,
    )
    return {STATUS_CANCELLED: CANCELLED, STATUS_STALE: RETIRED,
            STATUS_SUPERSEDED: RETIRED, STATUS_PENDING: PENDING}.get(status, UNKNOWN)
