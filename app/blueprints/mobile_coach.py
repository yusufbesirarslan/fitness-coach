"""Bearer-authenticated native Coach contract (LP-09).

    POST /api/v1/coach/messages
    GET  /api/v1/coach/history

Attached to the existing `mobile_api` blueprint, so the `/api/v1` surface, the
`Cache-Control: no-store` policy, the 413/429 handlers, the error envelope and
the approved-route gate in tests/test_mobile_auth_feature_gate.py all stay
single-sourced.

A transport over the web Coach's own authority, never a second Coach. The turn
runs through `ai_pipeline.generate_answer` - the same memory window, grounding
(`context_builder`), provider loop, plan tools, moderation and persistence web
`/ask` uses - and is admitted by the same gates in the same order: failure
cooldown, then the premium-aware weekly quota in the SHARED "chat" bucket, then
the provider. What this module adds is only what a Bearer client needs:

  * the owner is `g.mobile_user`; the body is the closed key set {"message"}
    plus (NUTR-PR7) an optional allowlisted `handoff` marker
    (`"nutrition-day"`), so no client-supplied owner, conversation, transcript
    or nutrition fact is ever read;
  * the server owns the history - `client_history` is always `[]`, so the
    pipeline uses the persisted window and never the browser cookie session;
  * a provider failure is a typed 503, never the fallback sentence dressed up
    as a Coach reply; and
  * typed mobile codes for 402/429/503 instead of the web's translated strings.

See docs/MOBILE_COACH.md.
"""
from functools import wraps

from flask import after_this_request, current_app, g, jsonify, request, session
from flask_limiter.errors import RateLimitExceeded

from app.blueprints.mobile_api import bp, mobile_error
from app.blueprints.ai_consent import consent_error_response
from app.coach_handoff import REVIEW_NUTRITION_DAY, handoff_marker
from app.config import AI_BURST_RATELIMIT, AI_RATELIMIT
from app.extensions import db, limiter
from app.mobile_auth_middleware import require_mobile_auth
from app.observability import current_request_id
from app.services import (
    ai, ai_consent, ai_provider_call, ai_recovery, coach_confirmation,
    coach_plan_tools, mobile_coach,
)
from app.services.ai_gate import mobile_ai_concurrency_gate
from app.services.ai_pipeline import generate_answer
from app.services.moderation import validate_question
from app.services.premium import (
    FREE_WEEKLY_AI_CHATS, refund_ai_quota, reserve_ai_quota,
)


_REQUEST_KEYS = frozenset({"message"})
# NUTR-PR7: the ONE optional addition — an allowlisted handoff MARKER, never a
# fact. Only the Nutrition review is published natively; the server re-derives
# the PR6 day view for the Bearer owner at send time (app/coach_handoff.py).
# Coach conversations Phase 1: an opaque owner-bound ``conversation_id``
# (only while FITX_COACH_CONVERSATIONS_ENABLED; contract §5).
_OPTIONAL_KEYS = frozenset({"handoff", "conversation_id"})
CONVERSATIONS_RATELIMIT = "60 per minute"
NATIVE_HANDOFF_KINDS = frozenset({REVIEW_NUTRITION_DAY})


def _owner_key():
    return str(g.mobile_user.id)


def _check_rate_limits():
    """The web `/ask` ceilings (hourly + burst), keyed on the Bearer owner.

    Checked in the view rather than as decorators so a rejection is a typed
    Coach 429 and not the blueprint's auth-flavoured `AUTH_RATE_LIMITED`.
    This is the ONE counting path: each window is hit atomically, so the
    admitted caps and their concurrency guarantee are unchanged.
    """
    with limiter.limit(AI_RATELIMIT, key_func=_owner_key):
        with limiter.limit(AI_BURST_RATELIMIT, key_func=_owner_key):
            return


#: ``_peek_route_limits`` found room (or could not look): count as before.
_ROOM = object()


def _seconds_left(strategy, items, args):
    """Exact seconds until the LATEST of ``items``' windows rolls over, or None.

    Read from the limiter's own window state (the reset instant it will
    actually apply). Unknowable -> None: no fabricated countdown.
    """
    import math
    import time
    try:
        now = time.time()
        reset = max(float(strategy.get_window_stats(item, *args)[0]) for item in items)
    except Exception:
        return None
    if not math.isfinite(reset):
        return None
    return max(1, math.ceil(reset - now))


def _limit_args():
    # Exactly the identifiers Flask-Limiter builds for the `with` limits
    # above (`__evaluate_limits`): [key_prefix?] + owner key + endpoint scope.
    prefix = getattr(limiter, "_key_prefix", "") or ""
    return [*([prefix] if prefix else []), _owner_key(), limiter.identify_request()]


def _peek_route_limits():
    """Read-only check of both route windows BEFORE counting (#547 O-FSRQ-02).

    A request either window would refuse is refused WITHOUT a hit, so a
    refused retry never consumes the hourly admission budget (the burst
    window used to burn it) and the wait is the real remaining time. The
    counting path still decides every admission atomically; this check is
    advisory only: when it cannot run it returns ``_ROOM`` and the request
    goes through ``_check_rate_limits`` exactly as before.
    """
    if not (limiter.enabled and limiter.initialized):
        return _ROOM
    from limits import parse
    try:
        strategy, args = limiter.limiter, _limit_args()
        if not all(args):
            return _ROOM
        blocked = [item for item in (parse(AI_RATELIMIT), parse(AI_BURST_RATELIMIT))
                   if not strategy.test(item, *args)]
    except Exception:
        return _ROOM
    if not blocked:
        return _ROOM
    return _seconds_left(strategy, blocked, args)


def _breached_wait():
    """Remaining time of the window the counting path just breached, or None."""
    try:
        breached = limiter.current_limit
        if breached is None or not breached.breached:
            return None
        return _seconds_left(limiter.limiter, [breached.limit], breached.request_args)
    except Exception:
        return None


def _route_limit_refusal():
    """None = admitted (and counted); else the 429's Retry-After (int or None)."""
    wait = _peek_route_limits()
    if wait is not _ROOM:
        return ("refused", wait)
    try:
        _check_rate_limits()
    except RateLimitExceeded:
        # A concurrent request took the last unit between the check and the
        # hit; the atomic hit refused this one.
        return ("refused", _breached_wait())
    return None


def _conversations_enabled():
    return bool(current_app.config.get("FITX_COACH_CONVERSATIONS_ENABLED", False))


def _conversations_gated(view):
    """404 ``COACH_CONVERSATIONS_UNAVAILABLE`` while the flag is OFF, BEFORE
    authentication. ``wraps`` copies the inner ``_require_mobile_auth`` marker
    so the auth coverage audit still sees the registered view."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not _conversations_enabled():
            return _conversations_unavailable()
        return view(*args, **kwargs)
    return wrapper


def _conversations_unavailable():
    return mobile_error(
        "COACH_CONVERSATIONS_UNAVAILABLE",
        "Coach conversations are not available.", 404, False)


def _conversation_not_found():
    return mobile_error(
        "COACH_CONVERSATION_NOT_FOUND", "Conversation not found.", 404, False)


def _conversations_failed(event, error):
    try:
        db.session.rollback()
    except Exception:
        pass
    current_app.logger.error(
        "mobile_coach event=%s error_type=%s request_id=%s",
        event, type(error).__name__, current_request_id())
    return mobile_error(
        "COACH_CONVERSATIONS_TEMPORARILY_UNAVAILABLE",
        "Coach conversations are temporarily unavailable.", 503, True)


def _parse_turn(data):
    """The validated ``(question, handoff, conversation_token)`` of a send
    body, or a 400/404 response."""
    if (not isinstance(data, dict) or not _REQUEST_KEYS <= set(data)
            or set(data) - _REQUEST_KEYS - _OPTIONAL_KEYS
            or not isinstance(data["message"], str)):
        return None, mobile_error(
            "COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    conversation = None
    if "conversation_id" in data:
        if not _conversations_enabled():
            # Flag OFF: the legacy closed key set, byte-identical (400).
            return None, mobile_error(
                "COACH_INVALID_REQUEST", "Invalid request.", 400, False)
        conversation = data["conversation_id"]
        if not isinstance(conversation, str) or not conversation:
            return None, mobile_error(
                "COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    handoff = None
    if "handoff" in data:
        # Refused, not ignored: an unknown/forged marker never reaches the model.
        handoff = handoff_marker(data["handoff"])
        if handoff not in NATIVE_HANDOFF_KINDS:
            return None, mobile_error(
                "COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    # Same normalisation and the same gate (moderation.validate_question) as
    # web `/ask`, so both surfaces accept exactly the same messages.
    question = data["message"].strip()
    err_key = validate_question(question)
    if err_key == "coach.ask_something":
        return None, mobile_error(
            "COACH_MESSAGE_EMPTY", "Message is empty.", 400, False)
    if err_key is not None:
        return None, mobile_error(
            "COACH_MESSAGE_TOO_LONG", "Message is too long.", 400, False)
    return (question, handoff, conversation), None


def _conversation_ref(user_id, token):
    """Row id of a named conversation (read-only), ``None`` when unresolvable."""
    if token is None:
        return None
    from app.services import coach_conversations
    try:
        return coach_conversations.resolve_id(user_id, token)
    except coach_conversations.ConversationNotFound:
        return None


def _record_pre_reservation_refusal(user, turn):
    """Durable TERMINAL receipt for THIS definitely refused send (#547 F-FSRQ-01).

    Only for a refusal answered before ``_send_authorized_turn`` (route
    limiter, failure cooldown): no D1 operation, quota, reservation, provider
    attempt, tool, proposal or plan write has run for this request. Records
    nothing for an invalid body/key or an owner who already has a row for the
    key; never changes the answer. A client then sees TERMINAL for that key
    and may release it; a replay of the key is refused, never dispatched.
    """
    if turn is None:
        return
    from app.services.ai_allowances import execution as allowance_execution
    from app.services.ai_pipeline import coach_command
    question, handoff, token = turn
    conversation = None
    if token is not None:
        conversation = _conversation_ref(user.id, token)
        if conversation is None:
            return  # a 404-bound request leaves no receipt
    allowance_execution.record_refused_before_reservation(
        user.id, "coach", coach_command(question, [], user.language, handoff,
                                        conversation))


def _discard_cookie_session_writes(response):
    """A Bearer response never carries a browser session cookie.

    The shared Coach domain mirrors some turn state into the Flask cookie
    session for the web widget (a bounded plan-clarification diagnostic, see
    `coach_plan_tools.clarifications`). The authoritative copy lives in
    Redis/process memory, so dropping the mirror costs nothing - but letting it
    through would put a signed cookie holding Coach state on a native response.
    Runs before Flask saves the session; an empty, unmodified session is never
    written.
    """
    session.clear()
    session.modified = False
    return response


def _refund_quota(user):
    try:
        refund_ai_quota(user, "chat")
    except Exception:
        db.session.rollback()
        current_app.logger.error(
            "mobile_coach event=quota_refund_failed request_id=%s",
            current_request_id())


def _with_deferred_summary(response, result):
    deferred = result.get("deferred_summarize") if result else None
    if deferred is not None:
        # Same as web `/ask`: worker-less summarisation runs after the answer.
        response.call_on_close(deferred)
    return response


@bp.post("/coach/messages")
@require_mobile_auth
@mobile_ai_concurrency_gate(
    "COACH_BUSY", "The Coach is busy. Try again shortly.")
def send_coach_message():
    after_this_request(_discard_cookie_session_writes)
    user = g.mobile_user
    user_id = user.id

    limited = _route_limit_refusal()
    if limited is not None:
        # Still answered before the body is validated (unchanged order); a
        # valid body also gets its terminal receipt.
        _record_pre_reservation_refusal(
            user, _parse_turn(request.get_json(silent=True))[0])
        return mobile_error(
            "COACH_RATE_LIMITED", "Too many Coach messages.", 429, True,
            retry_after=limited[1])

    turn, invalid = _parse_turn(request.get_json(silent=True))
    if invalid is not None:
        return invalid
    question, handoff, token = turn

    # Cooldown BEFORE the quota, as on web: a cooling user spends nothing.
    remaining = ai_recovery.ai_cooldown_remaining(user_id)
    if remaining:
        _record_pre_reservation_refusal(user, turn)
        return mobile_error(
            "COACH_COOLING_DOWN",
            "The Coach is recovering from repeated failures.", 429, True,
            retry_after=remaining)

    # Coach conversations Phase 1: select the conversation BEFORE any D1
    # operation, allowance or model call. A named one becomes the open one
    # (owner lock); while enforced, a legacy request is bound to the open one.
    conversation = None
    if token is not None or _conversations_enabled():
        from app.services import coach_conversations
        try:
            conversation = (coach_conversations.select_for_turn(user_id, token)
                            if token is not None
                            else coach_conversations.open_or_create(user_id))
        except coach_conversations.ConversationNotFound:
            return _conversation_not_found()
        except Exception as error:
            return _conversations_failed("conversation_select_failed", error)

    # Capture the existing D1 authority ONCE, before allowance or protected
    # context. All subsequent admissions/writers inherit this generation.
    # The early endpoint closure stays in place until the remaining authority
    # and publication seams are qualified; this does not open Coach.
    try:
        authority = ai_consent.begin_operation(
            user_id, "coach", *ai.heavy_primary_route())
        with ai_consent.operation_scope(authority), _conversation_binding(
                user_id, conversation, authority):
            return _send_authorized_turn(
                user, question, handoff,
                conversation=conversation if token is not None else None)
    except ai_consent.CoachConversationDeleted:
        db.session.rollback()
        return _conversation_not_found()
    except ai_consent.ConsentDenied as error:
        db.session.rollback()
        return consent_error_response(error)


def _conversation_binding(user_id, conversation, authority):
    from contextlib import nullcontext
    from app.services import coach_conversation_scope as scope
    if conversation is None:
        return nullcontext()
    return scope.scope(scope.ConversationBinding(
        user_id, conversation, authority.generation))


def _coach_unavailable():
    """503 ``COACH_UNAVAILABLE``, unchanged code/status/body (#547 F-CQA-05).

    ``Retry-After`` is added only when THIS request was refused by one of the
    account's own spend windows: the seconds until that window rolls over,
    computed by the spend guard from its fixed bucket. A provider failure, a
    global/backend refusal or anything unknown sends no header (never a guess).
    """
    from app.services.ai_spend_guard import user_retry_after
    from app.services.ai_allowances import execution as allowance_execution
    response = mobile_error(
        "COACH_UNAVAILABLE", "The Coach is temporarily unavailable.",
        503, True, retry_after=user_retry_after())
    if (coach_plan_tools.plan_changed_this_turn()
            or coach_plan_tools.proposal_created_this_turn()):
        # Unmarked after a committed plan tool or staged proposal: the
        # allowance layer's typed refusal replaces this answer exactly as on
        # the #577 base (F-TCQA-01 does not change that path).
        return response
    # With ledger + premium enforcement ON this keeps the same answer when the
    # turn's only refusal was a spend-guard window (#547 F-TCQA-01).
    return allowance_execution.answer_spend_refusal(response)


def _pre_dispatch_rate_limit(attempt_possible):
    """Retry-After of a pre-dispatch own-window refusal, else ``None`` (#547 F-RB-06).

    Eligible only when no physical provider attempt was possible in this turn
    (the provider door's observer never fired), no plan tool committed or
    staged a proposal, and EVERY spend refusal in this request was one of the
    account's own fixed windows (``user_retry_after``: global, feature,
    backend and unknown-timing refusals poison it to ``None``). Anything else
    keeps its existing answer (503 ``COACH_UNAVAILABLE`` / ``COACH_REPLY_INCOMPLETE``).
    """
    if (attempt_possible or coach_plan_tools.plan_changed_this_turn()
            or coach_plan_tools.proposal_created_this_turn()):
        return None
    from app.services.ai_spend_guard import user_retry_after
    return user_retry_after()


def _coach_rate_limited(retry_after):
    """429 ``COACH_RATE_LIMITED``: the account's own spend window refused the
    turn before any provider dispatch (#547 F-RB-06 / O-RBF-01).

    The existing route-limiter envelope (code, message, ``retryable: true``)
    plus the guard's exact rollover seconds. Nothing ran: no provider call,
    no allowance unit, no turn recorded; an explicit retry after
    ``Retry-After`` is a new turn. Marked for ``typed_refusal`` exactly like
    the 503 it replaces (kept only for a pure own-window refusal).
    """
    from app.services.ai_allowances import execution as allowance_execution
    response = mobile_error(
        "COACH_RATE_LIMITED", "Too many Coach messages.", 429, True,
        retry_after=retry_after)
    return allowance_execution.answer_spend_refusal(response)


def _send_authorized_turn(user, question, handoff, conversation=None):
    user_id = user.id
    quota_enabled = current_app.config.get("AI_CHAT_QUOTA_ENABLED", True)
    if quota_enabled and not reserve_ai_quota(
            user, "chat", FREE_WEEKLY_AI_CHATS):
        return mobile_error(
            "COACH_QUOTA_EXCEEDED",
            "The weekly Coach allowance is used up.", 402, False)

    result = None
    attempt_possible = False

    def before_attempt():
        # Existing provider-door observer, after D1 and before the physical
        # SDK call. Conservative billing evidence only, never an authority.
        nonlocal attempt_possible
        attempt_possible = True

    try:
        handoff_kw = {"handoff": handoff} if handoff else {}
        if conversation is not None:
            # Fingerprint input only when the request named a conversation.
            handoff_kw["conversation"] = conversation
        with ai_provider_call.attempt_observer(before_attempt):
            result = generate_answer(
                user_id, question, [], language=user.language, **handoff_kw)
    except ai_consent.ConsentDenied:
        db.session.rollback()
        if quota_enabled and not attempt_possible:
            _refund_quota(user)
        # Terminal D1 refusal is not a provider failure, cooldown or a retry.
        # An attempt possibly sent can be billable, even without a reply.
        raise
    except Exception as error:
        db.session.rollback()
        # A type name and a request id only - never the message, the prompt,
        # the provider body or the exception text.
        current_app.logger.error(
            "mobile_coach event=reply_failed error_type=%s request_id=%s",
            type(error).__name__, current_request_id())
        ai_recovery.record_ai_failure(user_id)
        if quota_enabled and not attempt_possible:
            _refund_quota(user)
        return _coach_unavailable()

    if result["is_error_fallback"]:
        # Web `/ask` answers 200 with the friendly fallback sentence and
        # `is_error_fallback: true`. Native gets no fake reply: the same
        # failure streak and no persisted turn, then a typed error. Only a
        # proven zero-attempt failure returns the allowance.
        rate_limited = _pre_dispatch_rate_limit(attempt_possible)
        if rate_limited is None:
            # A pre-dispatch own-window refusal is not a provider failure: it
            # never advances the failure streak (no COACH_COOLING_DOWN from it).
            ai_recovery.record_ai_failure(user_id)
        if quota_enabled and not attempt_possible:
            db.session.rollback()
            _refund_quota(user)
        current_app.logger.warning(
            "mobile_coach event=reply_fallback request_id=%s",
            current_request_id())
        if (coach_plan_tools.plan_changed_this_turn()
                or coach_plan_tools.proposal_created_this_turn()):
            # A plan tool already committed (or staged a proposal) before the
            # reply failed. Retrying would be a new turn with a new operation
            # identity and could apply the edit twice - the exact reason the
            # web fallback says "no need to ask again". Not retryable.
            response = mobile_error(
                "COACH_REPLY_INCOMPLETE",
                "Your plan was updated or a change is awaiting confirmation, "
                "but the Coach reply could not be completed.", 503, False)
        elif rate_limited is not None:
            response = _coach_rate_limited(rate_limited)
        else:
            response = _coach_unavailable()
        from app.consent_publication import protect_response
        return protect_response(_with_deferred_summary(response, result))

    ai_recovery.clear_ai_failures(user_id)
    effects = coach_plan_tools.turn_plan_effects(user_id, user.language)
    from app.consent_publication import protect_coach_reply, protect_response
    from app.services import coach_conversation_scope

    def payload(recorded_turn, effects, extra):
        return mobile_coach.turn_payload(
            recorded_turn, question, result["answer"], user_id,
            current_app.config["SECRET_KEY"], plan_effects=effects, **extra)

    binding = coach_conversation_scope.current()
    if binding is None:
        response = jsonify(payload(result.get("recorded_turn"), effects, {}))
        return protect_response(_with_deferred_summary(response, result))

    # Settlement expires the recorded ORM rows. Read them only while deletion
    # is excluded, and pass plain response bytes to the socket boundary.
    from app.services.plan_owner_lock import lock_plan_owner
    try:
        lock_plan_owner(user_id)
        origin = binding.conversation_id
        extra = ({"conversation": None, "pending_elsewhere": _pending_elsewhere(user_id)}
                 if conversation is not None else {})
        unsaved = jsonify(payload(None, _without_pending_proposals(effects), extra))
        if not coach_conversation_scope.conversation_exists(user_id, origin):
            return protect_response(unsaved)
        saved = payload(result.get("recorded_turn"), effects, extra)
        if conversation is not None:
            # Optional metadata can roll the session back on a read failure.
            # At this point all message fields are already plain values.
            saved["conversation"] = _project_conversation(user_id, origin)
        response = jsonify(saved)
    finally:
        db.session.rollback()
    return protect_coach_reply(
        _with_deferred_summary(response, result), origin, unsaved)


def _without_pending_proposals(effects):
    """Retain durable plan changes even when the origin's proposals are gone."""
    without_pending = dict(effects, pending_confirmation=False, proposal_id=None)
    nutrition = effects.get("nutrition_plan")
    if nutrition is not None:
        without_pending["nutrition_plan"] = dict(
            nutrition, pending_confirmation=False, proposal=None)
    return without_pending


def _pending_elsewhere(user_id):
    from app.services import coach_conversation_scope, coach_conversations
    secret = current_app.config["SECRET_KEY"]
    elsewhere = coach_conversation_scope.pending_elsewhere(user_id)
    pending_elsewhere = None
    if elsewhere is not None:
        pending_elsewhere = {
            "conversation_id": coach_conversations.conversation_token(
                secret, user_id, elsewhere[0]),
            "domain": elsewhere[1]}
    return pending_elsewhere


def _project_conversation(user_id, conversation):
    from app.services import coach_conversations
    try:
        return coach_conversations.project(user_id, conversation)
    except Exception:
        db.session.rollback()
        return None


def _conversation_extras(user_id, conversation):
    """Additive response facts for a request that named a conversation."""
    pending_elsewhere = _pending_elsewhere(user_id)
    return {"conversation": _project_conversation(user_id, conversation),
            "pending_elsewhere": pending_elsewhere}


_CONFIRMATION_KEYS = frozenset({"proposal_id", "decision"})
_CONFIRMATION_OPTIONAL_KEYS = frozenset({"conversation_id"})
#: Deterministic and provider-free, so not the AI ceilings: generous enough
#: for a double-tap and a retry, small enough to make id-guessing pointless.
PLAN_CONFIRMATION_RATELIMIT = "20 per minute"
_CONFIRMATION_ERRORS = {
    400: ("COACH_INVALID_REQUEST", "Invalid request.", False),
    404: ("COACH_PLAN_CONFIRMATION_UNAVAILABLE",
          "Plan changes are not available.", False),
    409: ("COACH_PLAN_CONFIRMATION_STALE",
          "This change is no longer waiting for confirmation.", False),
    503: ("COACH_PLAN_CONFIRMATION_FAILED",
          "The change could not be completed. Try again.", True),
}


@bp.post("/coach/plan-confirmation")
@require_mobile_auth
def resolve_plan_confirmation():
    """The native Confirm/Cancel button for ONE pending training-plan change.

    Adaptive Coach Foundation B2. No model, no Coach turn, no chat allowance,
    no cooldown: the user's answer is structural, and the server already owns
    what it applies. The write runs under the D1 authority that PROPOSED the
    change (``coach_plan_tools.execute_direct_confirmation``), so a revoked or
    changed Coach permission refuses it exactly as a typed "yes" would.
    """
    after_this_request(_discard_cookie_session_writes)
    user = g.mobile_user
    try:
        with limiter.limit(PLAN_CONFIRMATION_RATELIMIT, key_func=_owner_key,
                           scope="coach_plan_confirmation"):
            pass
    except RateLimitExceeded as error:
        return mobile_error(
            "COACH_RATE_LIMITED", "Too many requests.", 429, True,
            retry_after=error.limit.limit.get_expiry())
    data = request.get_json(silent=True)
    if (not isinstance(data, dict) or not _CONFIRMATION_KEYS <= set(data)
            or set(data) - _CONFIRMATION_KEYS - _CONFIRMATION_OPTIONAL_KEYS
            or not isinstance(data["proposal_id"], str)
            or not isinstance(data["decision"], str)):
        return mobile_error(
            "COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    token = data.get("conversation_id")
    if "conversation_id" in data:
        if not _conversations_enabled():
            return _conversations_unavailable()
        if not isinstance(token, str) or not token:
            return mobile_error(
                "COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    try:
        origin, refusal = _confirmation_origin(user.id, data["proposal_id"], token)
    except Exception as error:
        return _conversations_failed("confirmation_origin_failed", error)
    if refusal is not None:
        return refusal
    binding = _origin_binding(user.id, origin)
    try:
        with binding:
            result = coach_plan_tools.execute_direct_confirmation(
                user.id, data["proposal_id"], data["decision"])
    except ai_consent.ConsentDenied as error:
        db.session.rollback()
        return consent_error_response(error)
    message = coach_confirmation.direct_resolution_reply(result, user.language)
    with _origin_binding(user.id, origin):
        effects = coach_plan_tools.turn_plan_effects(user.id, user.language)
    body, status = mobile_coach.direct_confirmation_response(result, message, effects)
    if body is not None and token is not None:
        body["plan_effects"]["pending_elsewhere"] = _conversation_extras(
            user.id, origin)["pending_elsewhere"] if origin is not None else None
    if body is not None:
        if mobile_coach.is_first_resolution(result):
            _record_resolution_note(user.id, message, origin)
        return jsonify(body)
    code, text, retryable = _CONFIRMATION_ERRORS[status]
    return mobile_error(code, text, status, retryable)


def _confirmation_origin(user_id, proposal_id, token):
    """Check the explicitly named conversation before resolving or replaying."""
    from app.models import TrainingPlanConfirmationProposal
    from app.services import coach_conversation_scope as scope, coach_conversations
    from app.services.plan_confirmation import STATUS_PENDING, binding_verdict, mark_stale
    named = None
    if token is not None:
        try:
            named = coach_conversations.resolve_id(user_id, token)
        except coach_conversations.ConversationNotFound:
            return None, _conversation_not_found()
    row = (TrainingPlanConfirmationProposal.query
           .filter_by(user_id=user_id, public_id=proposal_id).one_or_none())
    if row is None:
        db.session.rollback()
        return named, None  # preserve the existing unavailable-proposal response
    pending = row.status == STATUS_PENDING
    with _origin_binding(user_id, named):
        verdict = binding_verdict(user_id, row)
    db.session.rollback()
    if verdict == scope.STALE:
        if pending:
            mark_stale(user_id, proposal_id)
        code, text, retryable = _CONFIRMATION_ERRORS[409]
        return None, mobile_error(code, text, 409, retryable)
    if verdict == scope.OTHER:
        return None, mobile_error(
            "COACH_PLAN_CONFIRMATION_OTHER_CONVERSATION",
            "This change belongs to another conversation.", 409, False)
    return named, None


def _origin_binding(user_id, origin):
    from contextlib import nullcontext
    from app.services import coach_conversation_scope as scope
    if origin is None:
        return nullcontext()
    return scope.scope(scope.ConversationBinding(user_id, origin, None))



def _record_resolution_note(user_id, message, conversation_id=None):
    """Best-effort terminal history row (#547 F-FQA-10).

    The resolution itself is already committed and its 200 answer stands: a
    failed write here is logged (type + request id only) and never turns a
    completed change into an error or a retry. Coach conversations Phase 1:
    written to the conversation the proposal was made in, when known.
    """
    from app.services import memory_manager
    try:
        if conversation_id is not None:
            memory_manager.record_resolution_note(user_id, message, conversation_id)
        else:
            memory_manager.record_resolution_note(user_id, message)
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.warning(
            "mobile_coach event=resolution_note_failed error_type=%s request_id=%s",
            type(error).__name__, current_request_id())


_HISTORY_QUERY_KEYS = frozenset({"conversation_id", "before", "include_conversation"})


@bp.get("/coach/history")
@require_mobile_auth
def coach_history():
    """The Bearer owner's canonical Coach history window, oldest first.

    Without the Phase 1 query keys nothing beyond the auth boundary is read
    (legacy contract, byte-identical). ``conversation_id`` / ``before`` /
    ``include_conversation`` (contract §5) page one owned conversation and
    never change the selection.
    """
    if _HISTORY_QUERY_KEYS & set(request.args):
        if not _conversations_enabled():
            return _conversations_unavailable()
        return _conversation_history(g.mobile_user.id)
    try:
        payload = mobile_coach.history_payload(
            g.mobile_user.id, current_app.config["SECRET_KEY"])
    except Exception as error:
        # Coach-shaped and retryable; falling through to the blueprint handler
        # would answer AUTH_TEMPORARILY_UNAVAILABLE and make a client drop a
        # good session over a storage blip.
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.error(
            "mobile_coach event=history_read_failed error_type=%s "
            "request_id=%s", type(error).__name__, current_request_id())
        return mobile_error(
            "COACH_HISTORY_UNAVAILABLE",
            "Coach history is temporarily unavailable.", 503, True)
    return jsonify(payload)



# ── Coach conversations Phase 1 (contract docs/COACH_CONVERSATIONS_PHASE1_CONTRACT.md)
# Zero model calls, no allowance, no D1 operation. Every route answers 404
# COACH_CONVERSATIONS_UNAVAILABLE before auth while the flag is OFF.

def _single(name):
    values = request.args.getlist(name)
    if len(values) > 1:
        raise ValueError(name)
    return values[0] if values else None


def _conversation_history(user_id):
    from app.services import coach_conversations
    try:
        token = _single("conversation_id")
        before = _single("before")
        include = _single("include_conversation")
    except ValueError:
        return mobile_error("COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    if (include not in (None, "1") or (token is not None and not token)
            or (before is not None and token is None)
            or (token is None and include is None)):
        return mobile_error("COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    try:
        if token is not None:
            row_id = coach_conversations.resolve_id(user_id, token)
        else:
            row_id = coach_conversations.open_conversation_id(user_id)
        if row_id is None:
            body = {"contract_version": mobile_coach.CONTRACT_VERSION, "messages": [],
                    "conversation": None, "next_cursor": None}
        else:
            body = _conversation_page(user_id, row_id, before)
    except coach_conversations.ConversationNotFound:
        return _conversation_not_found()
    except coach_conversations.InvalidCursor:
        return mobile_error("COACH_INVALID_CURSOR", "Invalid cursor.", 400, False)
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.error(
            "mobile_coach event=history_read_failed error_type=%s "
            "request_id=%s", type(error).__name__, current_request_id())
        return mobile_error(
            "COACH_HISTORY_UNAVAILABLE",
            "Coach history is temporarily unavailable.", 503, True)
    return jsonify(body)


def _conversation_page(user_id, row_id, before=None):
    from app.services import coach_conversations
    secret = current_app.config["SECRET_KEY"]
    rows, next_cursor = coach_conversations.messages_page(user_id, row_id, before)
    return {"contract_version": mobile_coach.CONTRACT_VERSION,
            "messages": [mobile_coach.project_message(row, user_id, secret) for row in rows],
            "conversation": coach_conversations.project(user_id, row_id),
            "next_cursor": next_cursor}


def _conversation_route_limit():
    try:
        with limiter.limit(CONVERSATIONS_RATELIMIT, key_func=_owner_key,
                           scope="coach_conversations"):
            return None
    except RateLimitExceeded as error:
        return mobile_error(
            "COACH_RATE_LIMITED", "Too many requests.", 429, True,
            retry_after=error.limit.limit.get_expiry())


def _empty_body():
    if not request.get_data(cache=True):
        return True
    data = request.get_json(silent=True)
    return isinstance(data, dict) and not data


@bp.get("/coach/conversations")
@_conversations_gated
@require_mobile_auth
def list_coach_conversations():
    from app.services import coach_conversations
    limited = _conversation_route_limit()
    if limited is not None:
        return limited
    if set(request.args) - {"cursor"}:
        return mobile_error("COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    try:
        cursor = _single("cursor")
    except ValueError:
        return mobile_error("COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    try:
        items, next_cursor = coach_conversations.list_page(g.mobile_user.id, cursor)
    except coach_conversations.InvalidCursor:
        return mobile_error("COACH_INVALID_CURSOR", "Invalid cursor.", 400, False)
    except Exception as error:
        return _conversations_failed("conversations_list_failed", error)
    return jsonify({"contract_version": mobile_coach.CONTRACT_VERSION,
                    "conversations": items, "next_cursor": next_cursor})


@bp.post("/coach/conversations")
@_conversations_gated
@require_mobile_auth
def create_coach_conversation():
    from app.services import coach_conversations
    limited = _conversation_route_limit()
    if limited is not None:
        return limited
    if request.args or not _empty_body():
        return mobile_error("COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    user_id = g.mobile_user.id
    try:
        row_id, created = coach_conversations.create(user_id)
        body = _conversation_page(user_id, row_id)
    except Exception as error:
        return _conversations_failed("conversation_create_failed", error)
    response = jsonify(body)
    response.status_code = 201 if created else 200
    return response


@bp.post("/coach/conversations/<conversation_id>/open")
@_conversations_gated
@require_mobile_auth
def open_coach_conversation(conversation_id):
    from app.services import coach_conversations
    limited = _conversation_route_limit()
    if limited is not None:
        return limited
    if request.args or not _empty_body():
        return mobile_error("COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    user_id = g.mobile_user.id
    try:
        row_id = coach_conversations.open_by_token(user_id, conversation_id)
        body = _conversation_page(user_id, row_id)
    except coach_conversations.ConversationNotFound:
        return _conversation_not_found()
    except Exception as error:
        return _conversations_failed("conversation_open_failed", error)
    return jsonify(body)


@bp.delete("/coach/conversations/<conversation_id>")
@_conversations_gated
@require_mobile_auth
def delete_coach_conversation(conversation_id):
    from app.services import coach_conversations
    limited = _conversation_route_limit()
    if limited is not None:
        return limited
    if request.args or not _empty_body():
        return mobile_error("COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    try:
        coach_conversations.delete(g.mobile_user.id, conversation_id)
    except coach_conversations.ConversationNotFound:
        return _conversation_not_found()
    except Exception as error:
        return _conversations_failed("conversation_delete_failed", error)
    return "", 204
