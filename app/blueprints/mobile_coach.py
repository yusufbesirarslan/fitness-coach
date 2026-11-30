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
_OPTIONAL_KEYS = frozenset({"handoff"})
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


def _parse_turn(data):
    """The validated ``(question, handoff)`` of a send body, or a 400 response."""
    if (not isinstance(data, dict) or not _REQUEST_KEYS <= set(data)
            or set(data) - _REQUEST_KEYS - _OPTIONAL_KEYS
            or not isinstance(data["message"], str)):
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
    return (question, handoff), None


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
    question, handoff = turn
    allowance_execution.record_refused_before_reservation(
        user.id, "coach", coach_command(question, [], user.language, handoff))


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
    question, handoff = turn

    # Cooldown BEFORE the quota, as on web: a cooling user spends nothing.
    remaining = ai_recovery.ai_cooldown_remaining(user_id)
    if remaining:
        _record_pre_reservation_refusal(user, turn)
        return mobile_error(
            "COACH_COOLING_DOWN",
            "The Coach is recovering from repeated failures.", 429, True,
            retry_after=remaining)

    # Capture the existing D1 authority ONCE, before allowance or protected
    # context. All subsequent admissions/writers inherit this generation.
    # The early endpoint closure stays in place until the remaining authority
    # and publication seams are qualified; this does not open Coach.
    try:
        authority = ai_consent.begin_operation(
            user_id, "coach", *ai.heavy_primary_route())
        with ai_consent.operation_scope(authority):
            return _send_authorized_turn(user, question, handoff)
    except ai_consent.ConsentDenied as error:
        db.session.rollback()
        return consent_error_response(error)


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


def _send_authorized_turn(user, question, handoff):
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
        else:
            response = _coach_unavailable()
        from app.consent_publication import protect_response
        return protect_response(_with_deferred_summary(response, result))

    ai_recovery.clear_ai_failures(user_id)
    payload = mobile_coach.turn_payload(
        result.get("recorded_turn"), question, result["answer"], user_id,
        current_app.config["SECRET_KEY"],
        plan_effects=coach_plan_tools.turn_plan_effects(user_id, user.language))
    from app.consent_publication import protect_response
    return protect_response(_with_deferred_summary(jsonify(payload), result))


_CONFIRMATION_KEYS = frozenset({"proposal_id", "decision"})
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
    if (not isinstance(data, dict) or set(data) != _CONFIRMATION_KEYS
            or not isinstance(data["proposal_id"], str)
            or not isinstance(data["decision"], str)):
        return mobile_error(
            "COACH_INVALID_REQUEST", "Invalid request.", 400, False)
    try:
        result = coach_plan_tools.execute_direct_confirmation(
            user.id, data["proposal_id"], data["decision"])
    except ai_consent.ConsentDenied as error:
        db.session.rollback()
        return consent_error_response(error)
    message = coach_confirmation.direct_resolution_reply(result, user.language)
    body, status = mobile_coach.direct_confirmation_response(
        result, message, coach_plan_tools.turn_plan_effects(user.id, user.language))
    if body is not None:
        if mobile_coach.is_first_resolution(result):
            _record_resolution_note(user.id, message)
        return jsonify(body)
    code, text, retryable = _CONFIRMATION_ERRORS[status]
    return mobile_error(code, text, status, retryable)



def _record_resolution_note(user_id, message):
    """Best-effort terminal history row (#547 F-FQA-10).

    The resolution itself is already committed and its 200 answer stands: a
    failed write here is logged (type + request id only) and never turns a
    completed change into an error or a retry.
    """
    from app.services import memory_manager
    try:
        memory_manager.record_resolution_note(user_id, message)
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.warning(
            "mobile_coach event=resolution_note_failed error_type=%s request_id=%s",
            type(error).__name__, current_request_id())


@bp.get("/coach/history")
@require_mobile_auth
def coach_history():
    """The Bearer owner's canonical Coach history window, oldest first.

    No query parameter, body or header beyond the auth boundary is read, so
    there is no owner, conversation or window size to tamper with.
    """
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
