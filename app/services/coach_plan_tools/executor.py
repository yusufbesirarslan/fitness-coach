"""The trusted execution context around one AI-requested plan change.

Everything the model is not allowed to decide is decided here, in this order,
and every step can only refuse — none of them can widen what the call does:

1. **capability** — the rollout flag, fail-closed;
2. **turn identity** — the server's ``request_id``, fail-closed;
3. **arguments → typed command** — the parser, which cannot produce a command
   type it does not name;
4. **operation identity** — server-minted from the turn and the command's own
   semantic fingerprint;
5. **budget** — a per-turn ceiling on how many *distinct* plan operations one
   Coach turn may attempt;
6. **actor / reason** — ``ai_coach`` and no reason, both server-set;
7. **the domain call** — PR1/PR2's boundary, which owns the transaction;
8. **result** — translated into the bounded vocabulary;
9. **settle** — no transaction is left open for the provider call that follows.

``user_id`` arrives as an argument from the Coach dispatcher, which reads it
from the authenticated session. It is never a tool property, never parsed, and
never defaulted (brief §12).

This module is the ONLY thing in the Coach that may call the mutation domain.
``tests/test_plan_mutation_architecture.py`` enforces that structurally: if
``ai_coach`` or ``ai_stream`` ever imports ``plan_mutation`` directly, the
architecture test fails rather than a reviewer having to notice.
"""
from flask import current_app, g

from app.extensions import db
from app.observability import current_request_id
from app.services import ai_consent, coach_conversation_scope, coach_privacy
from app.services.coach_plan_policy import (
    APPLY_NOW,
    CANCEL,
    CONFIRM,
    NONE,
    REFUSE_UNSUPPORTED,
    REQUIRE_CONFIRMATION,
    UNDO_LAST_CHANGE,
    decide_plan_mutation_impact,
    parse_confirmation_intent,
)
from app.services.plan_confirmation import (
    STATUS_APPLIED,
    STATUS_CANCELLED,
    STATUS_PENDING,
    STATUS_STALE,
    PendingConfirmationConflict,
    binding_verdict,
    cancel_pending,
    create_or_reuse_pending,
    get_pending,
    lock_proposal,
    lock_latest_proposal,
    mark_applied,
    mark_stale,
)
from app.services.plan_mutation import (
    ACTOR_AI_COACH,
    MutationContext,
    PlanMutationResult,
    PlanMutationError,
    PlanNotFound,
    PlanStateConflict,
    apply_plan_mutation,
    undo_last_change,
)
from app.services.plan_mutation.fingerprint import UNDO_COMMAND_TYPE
from app.services.plan_mutation.journal import (
    KIND_MUTATION,
    KIND_UNDO,
    OUTCOME_APPLIED,
    find_by_key,
    is_reverted,
)
from app.services.plan_owner_lock import lock_plan_owner
from app.services.plan_session_transition import lock_plan_session_transition
from app.services.today_facts import get_active_plan

from . import results
from .identity import (
    TurnIdentityUnavailable,
    confirmation_operation_key,
    current_turn_id,
    mutation_operation_key,
    undo_operation_key,
)
from .parser import ToolArgumentError, build_command
from .prescriptions import POLICY_VERSION, validate_coach_prescription
from .proposals import (
    POLICY_KEY,
    PREVIEW_KEY,
    binding_matches,
    is_training_proposal,
    decode_command,
    encode_command,
    plan_binding,
    preview_command,
    session_impact_facts,
)
from .schemas import (
    BATCH_CHANGES_TOOL,
    CANCEL_PENDING_TOOL,
    CONFIRM_TOOL,
    CONFIRMATION_TOOL_DEFS,
    CONFIRMATION_TOOL_NAMES,
    PLAN_MUTATION_TOOL_DEFS,
    PLAN_MUTATION_TOOL_NAMES,
    PLAN_WRITE_TOOL_NAMES,
    UNDO_TOOL,
)


#: How many DISTINCT plan operations one Coach turn may attempt.
#:
#: Deliberately far below the tool-loop cap (brief §34). The loop cap bounds how
#: many times the model may call *any* tool before the turn is cut off; it was
#: never sized as a limit on durable writes, and a model that misreads one
#: request as five edits would spend it happily. Two is what an honest single
#: message asks for — "swap X for Y and drop Z" — and a request genuinely
#: needing more is a plan redesign, which brief §24 says must not be decomposed
#: into a swarm of mutations.
#:
#: A test pins that this stays strictly below ``ai_coach._COACH_TOOL_LOOP_CAP``.
#: The assertion lives in the test rather than here because importing the Coach
#: from inside its own tool package would invert the dependency this package
#: exists to keep one-directional.
MAX_PLAN_OPERATIONS_PER_TURN = 2

#: Request-scoped attribute holding the operation keys already attempted this
#: turn. On ``g``, so it dies with the request and can never leak between users.
_BUDGET_ATTR = "_coach_plan_operation_keys"

#: Request-scoped flag: did this turn move persisted plan state?
#:
#: Read by the Coach when a turn degrades to its soft error text. That text
#: ("I couldn't complete that, could you try again?") is a lie once a mutation
#: has committed, and acting on it — asking again in a NEW request, with a new
#: turn identity — applies the same edit a second time. Same placement and
#: lifetime as the budget: on ``g``, so it dies with the request.
_CHANGED_ATTR = "_coach_plan_change_applied"
#: C2: ``_CHANGED_ATTR`` now means "any plan domain moved" (degraded-reply copy,
#: COACH_REPLY_INCOMPLETE). The Training transport fact needs its own marker so
#: a Nutrition change is never reported as ``training_plan.changed``.
_TRAINING_CHANGED_ATTR = "_coach_training_plan_change_applied"
_PROPOSAL_ATTR = "_coach_plan_proposal_created"
_NEW_PROPOSAL_ATTR = "_coach_plan_new_proposal_created"
_INTENT_ATTR = "_coach_plan_confirmation_intent"
_PLAN_TOOL_ATTEMPTED_ATTR = "_coach_plan_tool_attempted"
#: B2: the exact proposal a native Confirm/Cancel button names. Set only by
#: ``execute_direct_confirmation``; its presence also means "no Coach turn, no
#: active operation — re-enter the proposing authority before any write".
_DIRECT_PROPOSAL_ATTR = "_coach_plan_direct_proposal"
_TYPED_PROPOSAL_ATTR = "_coach_plan_typed_proposal"


_USER_MSG_ATTR = "_coach_plan_user_message"
_HISTORY_ATTR = "_coach_plan_history"
_USER_ID_ATTR = "_coach_plan_user_id"
#: The turn's captured Training WRITE capability authority (#533 / #547 F3).
_CAPABILITY_ATTR = "_coach_plan_training_write_capability"
_CAPABILITY_UNSET = object()
#: Outside any AI operation (first-party/non-AI callers): no capability applies.
NOT_IN_AI_OPERATION = object()


def begin_turn(user_message="", history=None, user_id=None):
    """Reset the per-turn mutation budget, markers and confirmation intent.

    Called from the Coach's own turn setup, so blocking and streaming share one
    definition of "a turn" instead of each inventing one. Outside a request
    context there is no turn and nothing to reset — plan tools cannot run there
    either (``current_turn_id`` refuses), so this is a no-op rather than an
    error.

    ``user_message`` is the raw current user turn. Confirmation authority and
    prescription/workout grounding are derived from it here, not from the
    model. A leftover clarification is discarded when this turn names a new
    exercise; ``yes`` keeps the server-owned record so it can be accepted.
    """
    try:
        setattr(g, _BUDGET_ATTR, [])
        setattr(g, _CHANGED_ATTR, False)
        setattr(g, _PROPOSAL_ATTR, False)
        setattr(g, _NEW_PROPOSAL_ATTR, False)
        setattr(g, _INTENT_ATTR, parse_confirmation_intent(user_message))
        setattr(g, _TYPED_PROPOSAL_ATTR, None)
        setattr(g, _PLAN_TOOL_ATTEMPTED_ATTR, False)
        setattr(g, _USER_MSG_ATTR, user_message or "")
        setattr(g, _HISTORY_ATTR, list(history or ()))
        setattr(g, _USER_ID_ATTR, user_id)
        setattr(g, _TRAINING_CHANGED_ATTR, False)
        setattr(g, _CAPABILITY_ATTR, _CAPABILITY_UNSET)
        from .nutrition import reset_turn
        reset_turn()
        from .capability_request import reset_turn as reset_capability_request
        reset_capability_request()
        from .grounding import refresh_clarification_for_turn
        refresh_clarification_for_turn(user_message, user_id=user_id)
    except RuntimeError:
        pass


def set_turn_history(history):
    """Attach conversation history after the Coach has resolved it."""
    try:
        setattr(g, _HISTORY_ATTR, list(history or ()))
    except RuntimeError:
        pass


def current_confirmation_intent():
    """CONFIRM / CANCEL / NONE for this turn. Fail-safe NONE."""
    try:
        return getattr(g, _INTENT_ATTR, None) or NONE
    except RuntimeError:
        return NONE


def proposal_created_this_turn():
    """Whether this turn persisted a confirmation-required proposal."""
    try:
        return bool(getattr(g, _PROPOSAL_ATTR, False))
    except RuntimeError:
        return False


def new_proposal_created_this_turn():
    """Whether this turn inserted a NEW pending proposal (not a reuse).

    A confirm-form user message is not license to stage a confirmation-required
    mutation and then apply it in the same turn: the user has not yet seen the
    durable proposal on a later request.
    """
    try:
        return bool(getattr(g, _NEW_PROPOSAL_ATTR, False))
    except RuntimeError:
        return False


def published_plan_tool_defs(user_id=None):
    """The plan-write tools published to the provider for this turn.

    Fail-closed around a pending proposal: CONFIRM exposes only confirm,
    CANCEL only cancel, NONE none of the plan-write family. No pending
    restores the original six command tools, except a bare confirm/cancel
    turn with nothing pending publishes none of them — a later "yes"
    must not start a new mutation. Confirmation tools are never
    published when there is nothing to confirm.
    """
    if not plan_mutation_tools_enabled():
        return ()
    if user_id is None and ai_consent.current_operation() is not None:
        return ()  # no owner to capture a capability for: nothing published
    if user_id is not None and not training_write_authorized(user_id):
        # No separately granted Coach plan-editing capability: the whole
        # plan-write family stays absent; ordinary chat and the read tool
        # are unaffected (#533). A pending proposal can still be cancelled
        # through the native endpoint.
        return ()
    try:
        pending = get_pending(user_id) if user_id else None
    except Exception:
        return ()
    if pending is None:
        intent = current_confirmation_intent()
        if intent in (CONFIRM, CANCEL):
            return ()
        return PLAN_MUTATION_TOOL_DEFS
    if not is_training_proposal(pending):
        return ()
    if new_proposal_created_this_turn():
        # Staged this turn: the user has not seen it yet. Confirm/cancel
        # belong to a later authenticated turn.
        return ()
    intent = current_confirmation_intent()
    if intent == CONFIRM:
        return (CONFIRMATION_TOOL_DEFS[0],)
    if intent == CANCEL:
        return (CONFIRMATION_TOOL_DEFS[1],)
    return ()


def plan_changed_this_turn():
    """Whether a plan tool moved persisted state during this turn.

    ``replayed`` counts: it means this turn's own key already applied the
    change, so the plan on disk differs from the one the turn started with.
    ``no_op`` does not — nothing moved — and neither does any error.

    Fail-safe FALSE. A wrong ``True`` would tell a user their plan changed when
    it did not, which is the worse of the two mistakes; the caller only ever
    uses this to choose between two honest sentences.
    """
    try:
        return bool(getattr(g, _CHANGED_ATTR, False))
    except RuntimeError:
        return False


def training_plan_changed_this_turn():
    """Like ``plan_changed_this_turn`` but Training only (transport fact)."""
    try:
        return bool(getattr(g, _TRAINING_CHANGED_ATTR, False))
    except RuntimeError:
        return False


def _mark_shared_change():
    """C2: another plan domain durably changed in this turn."""
    try:
        setattr(g, _CHANGED_ATTR, True)
    except RuntimeError:
        pass


def _mark_shared_proposal():
    """C2: another plan domain staged a proposal awaiting confirmation."""
    try:
        setattr(g, _PROPOSAL_ATTR, True)
        setattr(g, _NEW_PROPOSAL_ATTR, True)
    except RuntimeError:
        pass


def _mark_plan_tool_attempted_any():
    try:
        setattr(g, _PLAN_TOOL_ATTEMPTED_ATTR, True)
    except RuntimeError:
        pass


def plan_tool_attempted_this_turn():
    """Whether any plan-write tool reached the executor in this request."""
    try:
        return bool(getattr(g, _PLAN_TOOL_ATTEMPTED_ATTR, False))
    except RuntimeError:
        return False


def _mark_plan_tool_attempted(name):
    if name not in PLAN_WRITE_TOOL_NAMES:
        return
    try:
        setattr(g, _PLAN_TOOL_ATTEMPTED_ATTR, True)
    except RuntimeError:
        pass


def _attempted_keys():
    try:
        keys = getattr(g, _BUDGET_ATTR, None)
    except RuntimeError:
        # No request context. The identity check below refuses anyway; return a
        # throwaway list so this function never becomes the thing that raises.
        return []
    if keys is None:
        # A turn that never called begin_turn() still gets a budget: defaulting
        # to "unbounded" would make a missed wiring silently remove the ceiling.
        keys = []
        setattr(g, _BUDGET_ATTR, keys)
    return keys


def _charge_budget(operation_key):
    """Claim budget for ``operation_key``. Returns False when exhausted.

    Re-presenting a key already attempted this turn costs nothing. That is not
    an optimisation — it is the property that makes duplicate delivery safe: if
    a repeat consumed budget, the second delivery of ONE mutation could be
    refused as "too many changes" instead of replaying the first (brief §35),
    and the model would then tell the user their edit was rejected when it had
    in fact been applied.
    """
    keys = _attempted_keys()
    if operation_key in keys:
        return True
    if len(keys) >= MAX_PLAN_OPERATIONS_PER_TURN:
        return False
    keys.append(operation_key)
    return True


#: The rollout flag key. Registered in ``app/feature_flags.py::ROLLOUT_FLAGS``
#: (default OFF) — the canonical registry, not a private ``os.getenv``.
FLAG_KEY = "AI_COACH_PLAN_MUTATION_TOOLS_ENABLED"


def plan_mutation_tools_enabled():
    """Whether the plan-mutation tool surface is active for this request.

    Reads the canonical rollout flag through ``current_app.config``, the same
    path used by the rollout registry. Protected R6 web and worker apps open
    it only while the value latched at load (reviewed source profile AND
    loaded flag) is True AND the loaded flag is still the literal True: a
    later config change can close the guard, never open it.
    """
    try:
        if current_app.extensions.get("r6_coach_containment"):
            return (current_app.extensions.get("r6_coach_plan_tools") is True
                    and current_app.config.get(FLAG_KEY) is True)
        return bool(current_app.config.get(FLAG_KEY, False))
    except Exception:
        return False


def _settle_transaction():
    """Leave no transaction open for the provider call that follows.

    The mutation service already commits or rolls back its own work, so in the
    normal case there is nothing here to do. What this catches is a *read* that
    autobegan afterwards — SQLAlchemy opens a transaction on the next statement,
    and a Coach tool returns straight into a blocking provider call that can run
    for the rest of the turn deadline. Holding a database connection across that
    is what the repository's provider discipline forbids (brief §43).

    It rolls back ONLY a provably read-only residual. If anything is pending,
    this walks away and leaves it to the owner of that work: a blanket rollback
    here would be a second, uninvited transaction authority, and the failure it
    would cause — silently discarding another layer's pending write — is far
    worse than the one it would prevent.
    """
    try:
        session = db.session()
        if not session.in_transaction():
            return
        if session.new or session.dirty or session.deleted:
            return
        session.rollback()
    except Exception:
        # Settling is hygiene, not correctness. The mutation has already been
        # decided; failing the tool result over a cleanup problem would report
        # a successful change as an error.
        pass


def _log(name, outcome):
    """One bounded, PII-free line per plan-tool call.

    ``name`` and ``outcome`` both come from closed server-owned vocabularies.
    Nothing else is logged — not the arguments, the plan, the summary, the
    operation key or the user's message (brief §60).
    """
    try:
        current_app.logger.info(
            "[COACH][PLAN_TOOL] request_id=%s tool=%s outcome=%s",
            current_request_id(), name, outcome)
    except Exception:
        pass


def _outcome_of(payload):
    if payload.get("status") == results.STATUS_ERROR:
        return payload.get("error", results.ERROR_INTERNAL)
    return payload.get("status", results.STATUS_ERROR)


def invalid_arguments_result(detail):
    """A bounded refusal for a call that never reached this package.

    The dispatcher owns JSON decoding, so "the provider sent arguments that are
    not JSON" is decided one layer up. It still has to answer in this package's
    vocabulary rather than inventing a shape, and it must NOT fall back to an
    empty object: ``undo`` takes no arguments, so decoding failure collapsed to
    ``{}`` would execute a change nobody asked for (brief §38).
    """
    return results.error_result(results.ERROR_INVALID_ARGUMENTS, detail)


def training_write_authority(user_id):
    """This turn's Coach Training WRITE capability authority.

    Outside an AI operation the capability does not apply (first-party and
    non-AI callers are unchanged): ``NOT_IN_AI_OPERATION``. Inside a Coach
    operation the owner's own separately granted, source-approved
    ``coach.training_plan_edit`` capability is captured ONCE per turn at the
    operation's generation (``ai_consent.capture_capability``); refused or
    unavailable -> ``None`` (fail closed). An r2 Coach grant never implies it.
    """
    operation = ai_consent.current_operation()
    if operation is None:
        return NOT_IN_AI_OPERATION
    try:
        cached = getattr(g, _CAPABILITY_ATTR, _CAPABILITY_UNSET)
    except RuntimeError:
        return None
    if cached is not _CAPABILITY_UNSET:
        if cached is None:
            return None
        if (cached.owner == user_id and cached.generation == operation.generation):
            return cached
    from app.services.coach_capabilities import TRAINING_PLAN_WRITE
    authority = None
    try:
        authority = ai_consent.capture_capability(user_id, TRAINING_PLAN_WRITE)
    except ai_consent.ConsentDenied:
        # D1 reads on its own connection; the request session is untouched,
        # so nothing is rolled back here (no second transaction authority).
        authority = None
    try:
        setattr(g, _CAPABILITY_ATTR, authority)
    except RuntimeError:
        pass
    return authority


def training_write_authorized(user_id):
    return training_write_authority(user_id) is not None


def _capability_scope(authority):
    from contextlib import nullcontext
    if isinstance(authority, ai_consent.CapabilityAuthority):
        return ai_consent.capability_scope(authority)
    return nullcontext()


def stored_training_capability(user_id, pending):
    """The Training WRITE capability a proposal was staged under, or a refusal."""
    from app.services.coach_capabilities import TRAINING_PLAN_WRITE
    stored = (pending.command_payload or {}).get(ai_consent.PAYLOAD_CAPABILITY_KEY)
    matches = [entry for entry in stored if isinstance(entry, dict)
               and entry.get("capability") == TRAINING_PLAN_WRITE] if isinstance(stored, list) else []
    if len(matches) != 1:
        raise ai_consent.ConsentDenied("AI_CAPABILITY_CONSENT_REQUIRED")
    return ai_consent.CapabilityAuthority.from_context(user_id, matches[0], TRAINING_PLAN_WRITE)


def training_plan_read_authorized(user_id):
    """Whether the saved Training Plan READ (B1) is open for this turn.

    Final legal delta (#547 c7255836571 F2): the saved plan is read only under
    the SEPARATE combined Coach Training READ/WRITE capability
    (``coach.training_plan_edit``), captured for this Coach operation at its
    generation, in addition to the r2 Coach read categories. The r2 grant
    alone never opens it. Closed in this source (no approved capability
    version), so the tool is neither published nor executed. Ordinary r2
    chat, the current-workout context and permitted history are unaffected.
    """
    coach_privacy.assert_principal(user_id)
    if not ai_consent.authorize_coach_read(
            user_id, "training_history", "fitness_preferences", "tool_results"):
        return False
    return _training_read_capability(user_id) is not None


def _training_read_capability(user_id):
    capability = training_write_authority(user_id)
    return capability if isinstance(capability, ai_consent.CapabilityAuthority) else None


def execute_plan_read(user_id):
    """Read the plan under current D1 authority and settle the read transaction.

    Saved-plan content is published to the model only after a publication-time
    recheck of the turn's Training capability (``authorize_capabilities``): a
    withdrawal acknowledged during the read raises ``ConsentDenied`` (the
    turn ends) and never forwards plan content.
    """
    from .plan_read import ERROR_PLAN_UNREADABLE, READ_PLAN_TOOL, read_current_training_plan

    if not training_plan_read_authorized(user_id):
        payload = results.error_result(results.ERROR_CAPABILITY_DISABLED)
    else:
        try:
            payload = read_current_training_plan(user_id)
        except Exception:
            try:
                db.session.rollback()
            except Exception:
                pass
            payload = {"status": results.STATUS_ERROR,
                       "error": ERROR_PLAN_UNREADABLE}
        finally:
            _settle_transaction()
        # Same rule as the saved Nutrition Plan READ: a refused recheck ends
        # the turn (ConsentDenied propagates); content is never published.
        capability = _training_read_capability(user_id)
        if capability is None:
            raise ai_consent.ConsentDenied("AI_CAPABILITY_CONSENT_REQUIRED")
        ai_consent.authorize_capabilities(capability)
    _log(READ_PLAN_TOOL, _outcome_of(payload))
    return payload


def execute_plan_tool(user_id, name, arguments):
    """Run one plan-mutation tool call and return its bounded result.

    Never raises: a Coach tool result is a message to the model, and an
    exception escaping here would abort a turn in which a mutation may already
    have been committed. Every failure becomes a code from the bounded
    vocabulary instead. The one exception is a D1 ``ConsentDenied`` from an
    operation fence (LP21): the operation is withdrawn, so the turn ends.
    """
    _mark_plan_tool_attempted(name)
    try:
        payload = _execute(user_id, name, arguments)
    finally:
        _settle_transaction()
    _mark_plan_changed(payload)
    _mark_proposal_created(payload)
    _log(name, _outcome_of(payload))
    return payload


#: The two answers a native client may send. Anything else is refused before
#: any read.
DIRECT_CONFIRM = "confirm"
DIRECT_CANCEL = "cancel"
_DIRECT_INTENTS = {DIRECT_CONFIRM: CONFIRM, DIRECT_CANCEL: CANCEL}
_PROPOSAL_ID_MAX = 64  # TrainingPlanConfirmationProposal.public_id column


def execute_direct_confirmation(user_id, proposal_id, decision):
    """Confirm or cancel ONE named pending proposal without a Coach turn.

    Adaptive Coach Foundation B2. The app's Confirm/Cancel button is the
    user's structural answer, so it needs no model to interpret it and spends
    no chat allowance. It runs the same confirm/cancel code as a typed "evet"
    — proposal-row lock, journal replay, stale binding, undo — with two
    differences: the decision comes from the request, not parsed prose, and
    the proposal is the one the client names. A retry after success replays
    the journal row; a superseded or foreign id is never resolved.
    """
    intent = _DIRECT_INTENTS.get(decision) if isinstance(decision, str) else None
    if (intent is None or not isinstance(proposal_id, str) or not proposal_id
            or len(proposal_id) > _PROPOSAL_ID_MAX):
        return results.error_result(
            results.ERROR_INVALID_ARGUMENTS, "geçersiz onay isteği")
    _begin_direct_turn(user_id, intent, proposal_id)
    from . import nutrition
    if (plan_mutation_tools_enabled() and nutrition.tools_enabled()
            and nutrition.owns_proposal(user_id, proposal_id)):
        # C2: a named Nutrition quote resolves through C1 only, under its
        # stored original authorities. Training ids never reach this branch.
        return nutrition.execute_resolution(user_id, proposal_id, decision)
    name = CONFIRM_TOOL if intent == CONFIRM else CANCEL_PENDING_TOOL
    result = execute_plan_tool(user_id, name, {})
    if (intent == CANCEL and plan_mutation_tools_enabled()
            and result.get("error") == results.ERROR_NO_PENDING_CONFIRMATION):
        released = nutrition.release_stranded(user_id, proposal_id)
        if released:
            # Closed boundary: an owned Nutrition quote can still be cancelled,
            # never applied (only after the Training path found nothing, so a
            # Training cancel pays no extra read). A repeated tap is marked so
            # the transport never records a second terminal answer.
            if released == nutrition.STRANDED_REPLAYED:
                return dict(nutrition.cancelled_result(), replayed=True)
            return nutrition.cancelled_result()
    return result


def _begin_direct_turn(user_id, intent, proposal_id):
    """``begin_turn`` minus prose grounding: there is no user message."""
    setattr(g, _BUDGET_ATTR, [])
    setattr(g, _CHANGED_ATTR, False)
    setattr(g, _PROPOSAL_ATTR, False)
    setattr(g, _NEW_PROPOSAL_ATTR, False)
    setattr(g, _INTENT_ATTR, intent)
    setattr(g, _PLAN_TOOL_ATTEMPTED_ATTR, False)
    setattr(g, _USER_ID_ATTR, user_id)
    setattr(g, _DIRECT_PROPOSAL_ATTR, proposal_id)
    setattr(g, _TRAINING_CHANGED_ATTR, False)
    setattr(g, _CAPABILITY_ATTR, _CAPABILITY_UNSET)
    from .nutrition import reset_turn
    reset_turn()
    from .capability_request import reset_turn as reset_capability_request
    reset_capability_request()


def bind_typed_confirmation(proposal_id):
    """Bind a chat decision to the proposal the interceptor observed.

    A chat decision with no observed proposal must never pick up a new one
    from a later provider round. The native endpoint uses its own named ID.
    """
    setattr(g, _TYPED_PROPOSAL_ATTR, proposal_id or False)


def _confirmation_target():
    direct = _direct_proposal_id()
    return direct if direct is not None else getattr(g, _TYPED_PROPOSAL_ATTR, None)


def _direct_proposal_id():
    try:
        return getattr(g, _DIRECT_PROPOSAL_ATTR, None)
    except RuntimeError:
        return None


def _mark_plan_changed(payload):
    """Record that persisted plan state moved, for the degraded-turn wording.

    Derived from the bounded result rather than from "the domain call did not
    raise": ``no_op`` also returns without raising and must NOT count.
    """
    if payload.get("status") not in (results.STATUS_APPLIED,
                                     results.STATUS_REPLAYED):
        return
    try:
        setattr(g, _CHANGED_ATTR, True)
        setattr(g, _TRAINING_CHANGED_ATTR, True)
        from .clarifications import clear
        clear(reason="mutation_applied")
    except RuntimeError:
        pass


def _mark_proposal_created(payload):
    if payload.get("status") != results.STATUS_CONFIRMATION_REQUIRED:
        return
    try:
        setattr(g, _PROPOSAL_ATTR, True)
        from .clarifications import clear
        clear(reason="proposal_created")
    except RuntimeError:
        pass


def _execute(user_id, name, arguments):
    if not plan_mutation_tools_enabled():
        # Defence in depth. When the flag is OFF these tools are absent from
        # both provider schemas, so a call can only arrive from a model
        # inventing a name it saw in an earlier turn — or from a future caller
        # that forgot the gate. Either way: refuse, do not mutate.
        return results.error_result(results.ERROR_CAPABILITY_DISABLED)

    if name not in PLAN_WRITE_TOOL_NAMES:
        return results.error_result(
            results.ERROR_INVALID_ARGUMENTS, "bilinmeyen plan aracı")

    try:
        if getattr(g, _USER_ID_ATTR, None) is None:
            setattr(g, _USER_ID_ATTR, user_id)
    except RuntimeError:
        pass

    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        # The dispatcher passes the authenticated user. A missing or malformed
        # one is a server defect, and guessing an owner is the one mistake this
        # whole boundary exists to make impossible. ``bool`` is excluded first
        # for the same reason the parser excludes it from ``sets``: it is an
        # ``int`` subclass, so ``True`` would pass this guard and then mutate
        # user 1's plan.
        return results.error_result(results.ERROR_INTERNAL)

    capability = training_write_authority(user_id)
    if capability is None and name != CANCEL_PENDING_TOOL:
        # Inside a Coach operation without the separately granted editing
        # capability: refuse before any read or write (cancel stays open,
        # it withdraws a proposal and never changes the plan).
        return results.error_result(results.ERROR_CAPABILITY_DISABLED)
    with _capability_scope(capability):
        return _execute_authorized(user_id, name, arguments)


def _execute_authorized(user_id, name, arguments):
    try:
        if name in CONFIRMATION_TOOL_NAMES:
            return _execute_confirmation_tool(user_id, name, arguments)
        # BEFORE the parser: a new mutation request must invalidate an
        # incompatible pending clarification even when the new request is about
        # to be refused for a missing field. Otherwise the failure of one
        # request leaves the previous one armed for the next "Monday"/"yes".
        from .grounding import supersede_stale_clarification
        supersede_stale_clarification(user_id, name, arguments)
        if name == UNDO_TOOL:
            lock_plan_session_transition(user_id)
        pending = get_pending(user_id)
        if pending is not None:
            return _reuse_or_block_pending(pending, name, arguments)
        if name == UNDO_TOOL:
            return _execute_undo(user_id, arguments)
        if name == BATCH_CHANGES_TOOL:
            return _execute_batch(user_id, arguments)
        return _execute_mutation(user_id, name, arguments)
    except TurnIdentityUnavailable:
        return results.error_result(results.ERROR_TURN_IDENTITY_UNAVAILABLE)
    except ToolArgumentError as e:
        # The parser's message is server-authored and describes the argument
        # shape only; it never carries domain state.
        return results.error_result(results.ERROR_INVALID_ARGUMENTS, str(e))
    except PlanMutationError as e:
        # Mapped by exception CLASS, never by message: no domain wording, no
        # SQL and no snapshot reaches the model (brief §27).
        return results.error_result(results.error_code_for(e))
    except ai_consent.ConsentDenied:
        # D1 (LP21): a fence refusal ends the turn; it is never a tool result
        # the model could talk around.
        raise
    except Exception as exc:
        # The exception CLASS, not the exception. A traceback is not deliberately
        # audit material, but it carries the exception's own message, and an
        # unexpected failure here is most likely a SQLAlchemy StatementError —
        # whose message embeds the statement and its bound parameters, i.e. the
        # whole plan document. "No plan text in logs" has to be structural
        # (§60); the class name is fixed-cardinality and enough to route a
        # diagnosis alongside the request id.
        failure = type(exc).__name__
        current_app.logger.warning(
            "[COACH][PLAN_TOOL] beklenmeyen hata tool=%s failure=%s",
            name, failure)
        return results.error_result(results.ERROR_INTERNAL)


def _context(operation_key):
    """The audit envelope for one AI-requested change.

    ``actor`` is server-set and is audit metadata, not authorization — nothing
    downstream grants the AI Coach a permission the user does not have; the
    mutation is scoped to the caller's own plan either way (brief §13).

    ``reason`` is deliberately ``None``. The candidates were all worse: the raw
    user message is untrusted input and would put user text in a durable audit
    field, model-authored text is unverified narration of what the model
    *believes* it did, and a fixed string like "AI Coach" says nothing the
    ``actor`` column does not already say (brief §14).
    """
    return MutationContext(
        idempotency_key=operation_key, actor=ACTOR_AI_COACH, reason=None)


def _execute_batch(user_id, arguments):
    """V12-05: stage several explicit changes as ONE confirmed proposal.

    Same authority, pending-proposal and session-transition rules as a single
    change; never a direct apply (the impact decision always requires
    confirmation), never a stored clarification.
    """
    from .batch import build_batch_command
    command = build_batch_command(arguments)
    original_plan = get_active_plan(user_id)
    if original_plan is None:
        raise PlanNotFound("no active training plan")
    binding = plan_binding(original_plan)
    lock_plan_session_transition(user_id)
    pending = get_pending(user_id)
    if pending is not None:
        return _reuse_or_block_pending(pending, BATCH_CHANGES_TOOL, arguments)
    db.session.expire(original_plan)
    plan, _preview, changed = preview_command(user_id, command)
    if binding != plan_binding(plan):
        raise PlanStateConflict("the plan changed while the changes were prepared")
    if not changed:
        return _apply_typed(user_id, command, binding)
    facts = session_impact_facts(user_id, command)
    decision = decide_plan_mutation_impact(command, facts)
    if decision.verdict != REQUIRE_CONFIRMATION:
        return results.error_result(results.ERROR_UNSUPPORTED_IMPACT)
    return _stage_proposal(user_id, binding, command, decision)


def _execute_mutation(user_id, name, arguments):
    command = build_command(name, arguments)
    original_plan = get_active_plan(user_id)
    binding = plan_binding(original_plan) if original_plan is not None else None
    from .grounding import ground_command
    grounded = ground_command(user_id, command)
    if not grounded.ready:
        return grounded.result
    command = grounded.command
    validate_coach_prescription(command)
    # Keep a session start or native edit from invalidating the impact decision.
    lock_plan_session_transition(user_id)
    pending = get_pending(user_id)
    if pending is not None:
        return _reuse_or_block_pending(pending, name, arguments)
    if original_plan is not None:
        db.session.expire(original_plan)
    plan, preview, changed = preview_command(user_id, command)
    # A newer snapshot can change what a grounded workout target means.
    if binding is None or binding != plan_binding(plan):
        raise PlanStateConflict("the plan changed during Coach grounding")
    if not changed:
        return _apply_typed(user_id, command, binding)
    facts = session_impact_facts(user_id, command)
    decision = decide_plan_mutation_impact(command, facts)
    if decision.verdict == REFUSE_UNSUPPORTED:
        return results.error_result(results.ERROR_UNSUPPORTED_IMPACT)
    if decision.verdict == REQUIRE_CONFIRMATION:
        if _direct_apply_low_impact(user_id, plan, command, facts):
            # #547 F3: an explicit low-impact reversible edit under an
            # approved capability disclosure that permits it (none in this
            # source). Same canonical writer, binding, journal and Undo.
            return _apply_typed(user_id, command, binding)
        return _stage_proposal(user_id, binding, command, decision, preview=preview)
    if decision.verdict != APPLY_NOW:
        return results.error_result(results.ERROR_UNSUPPORTED_IMPACT)
    return _apply_typed(user_id, command, binding)


def _direct_apply_low_impact(user_id, plan, command, facts):
    from app.services import coach_capabilities
    from app.services.coach_plan_policy import is_direct_apply_eligible
    from .proposals import changed_document_leaves
    if not coach_capabilities.direct_apply_allowed(
            ai_consent.active_capability(user_id, coach_capabilities.TRAINING_PLAN_WRITE)):
        return False
    # "Explicit": the set count must be the USER's own typed value for this
    # turn (or the server-owned clarification it completes), never a value
    # the model chose; a user-typed rep target always confirms.
    from .grounding import user_owned_intent
    try:
        intent = user_owned_intent(user_id=user_id)
    except Exception:
        return False
    stated = intent.get("prescription") if intent.get("has_user_text") else None
    return is_direct_apply_eligible(
        command, facts, changed_document_leaves(plan, command),
        stated_sets=getattr(stated, "sets", None),
        stated_reps=getattr(stated, "reps", None))


def _execute_undo(user_id, arguments):
    # Undo takes no arguments; anything sent is still refused rather than
    # ignored, because a model that thinks it can pass "which change" needs to
    # learn it cannot (brief §31).
    build_undo_arguments(arguments)
    plan = get_active_plan(user_id)
    if plan is None:
        raise PlanNotFound("no active training plan")
    binding = plan_binding(plan)
    facts = session_impact_facts(user_id, UNDO_LAST_CHANGE)
    decision = decide_plan_mutation_impact(UNDO_LAST_CHANGE, facts)
    if decision.verdict == REFUSE_UNSUPPORTED:
        return results.error_result(results.ERROR_UNSUPPORTED_IMPACT)
    if decision.verdict == REQUIRE_CONFIRMATION:
        from app.services.plan_mutation.journal import latest_reversible
        db.session.expire(plan)
        current = get_active_plan(user_id)
        if current is None or plan_binding(current) != binding:
            raise PlanStateConflict("the plan changed during Coach Undo preview")
        if latest_reversible(user_id, plan.lineage_id) is None:
            return _apply_undo(user_id, binding)
        return _stage_proposal(user_id, binding, UNDO_LAST_CHANGE, decision)
    return _apply_undo(user_id, binding)


def _apply_typed(user_id, command, binding):
    operation_key = mutation_operation_key(command)
    if not _charge_budget(operation_key):
        return results.error_result(results.ERROR_MUTATION_BUDGET_EXHAUSTED)
    result = apply_plan_mutation(
        user_id, command, _context(operation_key), expected_binding=binding)
    return results.mutation_result(command, result)


def _apply_undo(user_id, binding):
    operation_key = undo_operation_key()
    if not _charge_budget(operation_key):
        return results.error_result(results.ERROR_MUTATION_BUDGET_EXHAUSTED)
    result = undo_last_change(
        user_id, _context(operation_key), expected_binding=binding)
    return results.undo_result(result)


def _reuse_or_block_pending(pending, name, arguments):
    """Same still-valid command reuses the proposal; anything else is blocked."""
    if binding_verdict(pending.user_id, pending) != coach_conversation_scope.CURRENT:
        return results.error_result(results.ERROR_PENDING_CONFIRMATION_EXISTS)
    if name == UNDO_TOOL:
        build_undo_arguments(arguments)
        command = UNDO_LAST_CHANGE
    elif name == BATCH_CHANGES_TOOL:
        from .batch import build_batch_command
        command = build_batch_command(arguments)
    else:
        command = build_command(name, arguments)
    _kind, _payload, fingerprint = encode_command(command)
    if pending.command_fingerprint == fingerprint:
        return results.confirmation_required_result(
            command, tuple(pending.reason_codes or ()))
    return results.error_result(results.ERROR_PENDING_CONFIRMATION_EXISTS)


def _stage_proposal(user_id, binding, command, decision, *, preview=None):
    current_turn_id()
    kind, payload, fingerprint = encode_command(command)
    if kind not in (UNDO_COMMAND_TYPE, "remove_exercise"):
        payload[POLICY_KEY] = POLICY_VERSION
    if preview:
        payload[PREVIEW_KEY] = preview
    try:
        _row, reused = create_or_reuse_pending(
            user_id,
            lineage_id=binding.lineage_id,
            mutation_version=binding.mutation_version,
            snapshot_fingerprint=binding.snapshot_fingerprint,
            command_type=kind,
            command_payload=payload,
            command_fingerprint=fingerprint,
            reason_codes=decision.reason_codes,
            summary=results.confirmation_required_result(
                command, decision.reason_codes)["summary"],
        )
    except PendingConfirmationConflict:
        return results.error_result(results.ERROR_PENDING_CONFIRMATION_EXISTS)
    if not reused:
        try:
            setattr(g, _NEW_PROPOSAL_ATTR, True)
        except RuntimeError:
            pass
    return results.confirmation_required_result(command, decision.reason_codes)


def _execute_confirmation_tool(user_id, name, arguments):
    build_undo_arguments(arguments)
    if name == CONFIRM_TOOL:
        return _confirm_pending(user_id)
    if name == CANCEL_PENDING_TOOL:
        return _cancel_pending(user_id)
    return results.error_result(
        results.ERROR_INVALID_ARGUMENTS, "bilinmeyen plan aracı")


def _confirm_pending(user_id):
    """Apply a pending proposal, serialized on the proposal row.

    Lock order: the proposal row, then PlanMutationService's plan row.
    The proposal lock is released when PlanMutationService commits — that
    commit also inserts the journal row, so a waiter re-checks the journal
    under its own proposal lock and cannot claim a still-pending cancel.
    """
    if current_confirmation_intent() != CONFIRM:
        return results.error_result(results.ERROR_CONFIRMATION_NOT_AUTHORIZED)
    if new_proposal_created_this_turn():
        return results.error_result(results.ERROR_CONFIRMATION_NOT_AUTHORIZED)
    public_id = _confirmation_target()
    if public_id is False:
        return results.error_result(results.ERROR_NO_PENDING_CONFIRMATION)
    if public_id is None:
        pending = get_pending(user_id)
        if pending is None:
            return results.error_result(results.ERROR_NO_PENDING_CONFIRMATION)
        public_id = pending.public_id
    lock_plan_owner(user_id)
    row = lock_proposal(user_id, public_id)
    if not is_training_proposal(row):
        db.session.rollback()
        return results.error_result(results.ERROR_NO_PENDING_CONFIRMATION)
    refusal = _check_resolution_origin(user_id, row)
    if refusal is not None:
        return refusal
    key = confirmation_operation_key(row.public_id)
    already = find_by_key(user_id, key)
    if row.status != STATUS_PENDING:
        if (row.status == STATUS_APPLIED
                and already is not None
                and _record_matches_proposal(row, already)
                and _record_matches_current_plan(user_id, already)):
            return _resolved_replay_result(row, already)
        db.session.rollback()
        if row.status == STATUS_STALE:
            return results.error_result(results.ERROR_PENDING_CONFIRMATION_STALE)
        return results.error_result(results.ERROR_NO_PENDING_CONFIRMATION)
    plan = get_active_plan(user_id)
    payload = row.command_payload or {}
    preview = payload.get(PREVIEW_KEY) or {}
    if already is None and (
            plan is None
            or plan.lineage_id != row.plan_lineage_id
            or not binding_matches(row, plan)
            or (row.command_type not in (UNDO_COMMAND_TYPE, "remove_exercise")
                and payload.get(POLICY_KEY) != POLICY_VERSION)
            or (row.command_type == "move_training_day"
                and (type(preview.get("source_cardio")) is not bool
                     or type(preview.get("target_cardio")) is not bool))):
        mark_stale(user_id, row.public_id)
        return results.error_result(results.ERROR_PENDING_CONFIRMATION_STALE)
    if not _charge_budget(key):
        db.session.rollback()
        return results.error_result(results.ERROR_MUTATION_BUDGET_EXHAUSTED)
    return _apply_confirmed(user_id, row)


def _record_matches_current_plan(user_id, record):
    """Whether replay still describes the owner's canonical plan exactly."""
    plan = get_active_plan(user_id)
    if plan is None:
        return False
    binding = plan_binding(plan)
    return (
        binding.lineage_id == record.plan_lineage_id
        and binding.mutation_version == record.after_version
        and binding.snapshot_fingerprint == record.after_fingerprint
    )


def _record_matches_proposal(proposal, record):
    """Whether the journal row is exact durable evidence for this proposal."""
    expected_kind = (
        KIND_UNDO
        if proposal.command_type == UNDO_COMMAND_TYPE
        else KIND_MUTATION
    )
    return (
        record.operation_kind == expected_kind
        and record.command_type == proposal.command_type
        and record.command_fingerprint == proposal.command_fingerprint
        and record.outcome == OUTCOME_APPLIED
        and record.plan_lineage_id == proposal.plan_lineage_id
        and record.before_version == proposal.base_mutation_version
        and record.after_version == proposal.base_mutation_version + 1
        and record.before_fingerprint == proposal.base_snapshot_fingerprint
    )


def committed_training_confirmation(user_id, proposal):
    """Check the immutable canonical journal even if the active plan moved."""
    record = find_by_key(user_id, confirmation_operation_key(proposal.public_id))
    return record is not None and _record_matches_proposal(proposal, record)


JOURNAL_APPLIED = "applied"
JOURNAL_UNDONE = "undone"
JOURNAL_MISMATCH = "mismatch"


def training_confirmation_journal(user_id, proposal):
    """Read-only durable disposition of one Training proposal (#547 F-RBR-01).

    ``applied`` / ``undone`` (a later journal record reverts it) when the
    immutable journal holds the exact record for the proposal's confirmation
    key; ``mismatch`` when a record exists but is not exact evidence; ``None``
    when nothing was journaled. Never writes, never locks.
    """
    record = find_by_key(user_id, confirmation_operation_key(proposal.public_id))
    if record is None:
        return None
    if not _record_matches_proposal(proposal, record):
        return JOURNAL_MISMATCH
    return JOURNAL_UNDONE if is_reverted(user_id, record.id) else JOURNAL_APPLIED


def is_undo_proposal(proposal):
    return proposal.command_type == UNDO_COMMAND_TYPE


def _resolved_replay_result(proposal, record):
    """Build a replay response from journal evidence without mutation calls."""
    command = decode_command(proposal.command_type, proposal.command_payload)
    replayed = PlanMutationResult(
        outcome=record.outcome,
        plan=None,
        plan_version=record.after_version,
        mutation_id=record.public_id,
        replayed=True,
    )
    db.session.rollback()
    if command is UNDO_LAST_CHANGE:
        return results.undo_result(replayed)
    return results.mutation_result(command, replayed)


def _cancel_pending(user_id):
    """Cancel a pending proposal, or converge if its mutation already committed.

    Same proposal-row lock as confirm. Linearization is the status transition
    (PENDING → CANCELLED) or the journal insert from PlanMutationService,
    whichever commits first. A cancel that observes an already-applied
    mutation must not claim the plan was unchanged.
    """
    if current_confirmation_intent() != CANCEL:
        return results.error_result(results.ERROR_CONFIRMATION_NOT_AUTHORIZED)
    named = _confirmation_target()
    lock_plan_owner(user_id)
    row = (lock_latest_proposal(user_id) if named is None
           else lock_proposal(user_id, named))
    if row is None:
        if named is not None:
            return results.error_result(results.ERROR_NO_PENDING_CONFIRMATION)
        return results.cancelled_pending_result()
    if not is_training_proposal(row):
        db.session.rollback()
        return results.error_result(results.ERROR_NO_PENDING_CONFIRMATION)
    refusal = _check_resolution_origin(user_id, row)
    if refusal is not None:
        return refusal
    key = confirmation_operation_key(row.public_id)
    already = find_by_key(user_id, key)
    if already is not None:
        if (_record_matches_proposal(row, already)
                and _record_matches_current_plan(user_id, already)):
            if row.status == STATUS_PENDING:
                # Crash window: reconcile and finish proposal bookkeeping.
                return _apply_confirmed(user_id, row)
            if row.status == STATUS_APPLIED:
                # Historical reconciliation is evidence-only. A resolved
                # proposal is never executable, even through idempotent PMS.
                return _resolved_replay_result(row, already)
            db.session.rollback()
            return _resolved_cancel_result(row, named)
        if row.status == STATUS_PENDING:
            mark_applied(user_id, row.public_id)
            if named is not None:
                # Its change already committed: "cancelled" would be false.
                return results.error_result(results.ERROR_NO_PENDING_CONFIRMATION)
        else:
            db.session.rollback()
            return _resolved_cancel_result(row, named)
        return results.cancelled_pending_result()
    if row.status != STATUS_PENDING:
        db.session.rollback()
        return _resolved_cancel_result(row, named)
    cancel_pending(user_id)
    return results.cancelled_pending_result()


def _check_resolution_origin(user_id, row):
    """The locked resolution may act only on its original, authorized chat."""
    payload = row.command_payload or {}
    origin = coach_conversation_scope.bound_conversation(
        payload.get(coach_conversation_scope.PAYLOAD_KEY))
    verdict = binding_verdict(user_id, row)
    if verdict == coach_conversation_scope.OTHER:
        db.session.rollback()
        return results.error_result(results.ERROR_NO_PENDING_CONFIRMATION)
    if verdict == coach_conversation_scope.STALE:
        if row.status == STATUS_PENDING:
            mark_stale(user_id, row.public_id)
        else:
            db.session.rollback()
        return results.error_result(results.ERROR_PENDING_CONFIRMATION_STALE)
    if origin is not None:
        try:
            authority = ai_consent.OperationAuthority.from_context(
                user_id, payload.get(ai_consent.PAYLOAD_AUTHORITY_KEY))
            with ai_consent.operation_scope(authority):
                ai_consent.fence(authority, user_id, "coach")
                ai_consent.fence_capabilities(user_id, stored_training_capability(user_id, row))
        except ai_consent.ConsentDenied as denied:
            public_id = row.public_id
            db.session.rollback()
            if denied.status < 500:
                mark_stale(user_id, public_id)
            raise
    return None


def _resolved_cancel_result(row, named):
    """A cancel that found the proposal already resolved.

    The typed path keeps its "nothing pending to cancel" answer. A button that
    named THIS proposal is told "cancelled" only if it really was cancelled
    (a replayed tap); applied, stale or superseded is a 409, never a claim
    that the plan was left unchanged.
    """
    if named is None:
        return results.cancelled_pending_result()
    if row.status == STATUS_CANCELLED:
        # #547 F-FQA-10: the named tap is a REPLAY of an earlier cancel; the
        # marker keeps the transport from recording a second terminal row.
        return dict(results.cancelled_pending_result(), replayed=True)
    return results.error_result(results.ERROR_NO_PENDING_CONFIRMATION)


def _apply_confirmed(user_id, pending):
    """Apply or replay the stored command, then mark the proposal APPLIED.

    Inside an AI operation the command is applied under the authority that
    PROPOSED it (D1 LP21): revoke -> regrant between proposal and "yes" never
    revives it, and a proposal without that authority is stale. The native
    button (B2) has no operation of its own, so it ALWAYS takes this path:
    no stored authority, no write.
    """
    if ai_consent.current_operation() is None and _direct_proposal_id() is None:
        return _apply_confirmed_now(user_id, pending)
    if find_by_key(user_id, confirmation_operation_key(pending.public_id)) is not None:
        # Already committed (crash before mark_applied): reconcile through the
        # journal replay, which writes no plan and needs no new authority.
        return _apply_confirmed_now(user_id, pending)
    public_id = pending.public_id
    try:
        authority = ai_consent.OperationAuthority.from_context(
            user_id, (pending.command_payload or {}).get(ai_consent.PAYLOAD_AUTHORITY_KEY))
        if not isinstance((pending.command_payload or {}).get(
                ai_consent.PAYLOAD_CAPABILITY_KEY), list):
            # Proposed by an AI operation before the Coach capability
            # authority existed (#533): it can never apply. Reported as
            # stale, not as a consent problem the user might answer by
            # re-granting something they already hold.
            db.session.rollback()
            try:
                mark_stale(user_id, public_id)
            except Exception:
                db.session.rollback()
            return results.error_result(results.ERROR_PENDING_CONFIRMATION_STALE)
        with ai_consent.operation_scope(authority):
            # The ORIGINAL capability it was proposed under (#533): a proposal
            # staged under a missing, revoked or replaced one never applies.
            capability = stored_training_capability(user_id, pending)
            with ai_consent.capability_scope(capability):
                return _apply_confirmed_now(user_id, pending)
    except ai_consent.ConsentDenied as denied:
        db.session.rollback()
        if denied.status < 500:
            # Definitive: this proposal can never be applied; do not leave it
            # blocking every new proposal as PENDING. Best effort: the typed
            # refusal is what the turn reports either way.
            try:
                mark_stale(user_id, public_id)
            except Exception:
                db.session.rollback()
        raise


def _apply_confirmed_now(user_id, pending):
    key = confirmation_operation_key(pending.public_id)
    command = decode_command(pending.command_type, pending.command_payload)
    if command is UNDO_LAST_CHANGE:
        result = undo_last_change(
            user_id, _context(key), expected_binding=_confirmation_binding(pending))
        payload = results.undo_result(result)
    else:
        if find_by_key(user_id, key) is None:
            validate_coach_prescription(command)
        result = apply_plan_mutation(
            user_id, command, _context(key),
            expected_binding=_confirmation_binding(pending))
        payload = results.mutation_result(command, result)
    mark_applied(user_id, pending.public_id)
    return payload


def build_undo_arguments(arguments):
    """Validate that an undo call carries no arguments."""
    if arguments is None:
        return {}
    if not isinstance(arguments, dict):
        raise ToolArgumentError("araç argümanları bir nesne olmalı")
    if arguments:
        raise ToolArgumentError(
            "beklenmeyen alan: " + ", ".join(sorted(arguments)))
    return {}


def _confirmation_binding(pending):
    from types import SimpleNamespace
    return SimpleNamespace(
        lineage_id=pending.plan_lineage_id,
        mutation_version=pending.base_mutation_version,
        snapshot_fingerprint=pending.base_snapshot_fingerprint)
