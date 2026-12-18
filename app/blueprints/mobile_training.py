"""Bearer-authenticated native Training routes."""
from contextlib import contextmanager
from functools import partial

from flask import abort, current_app, g, jsonify, request
from flask_limiter.errors import RateLimitExceeded

from app.blueprints.ai_consent import consent_error_response
from app.blueprints.mobile_api import bp, mobile_error
from app.config import AI_RATELIMIT, BEDROCK_RATELIMIT
from app.extensions import limiter
from app.mobile_auth_middleware import require_mobile_auth
from app.services import mobile_training
from app.services.ai import _heavy_complete as _heavy_chat
from app.services.ai_consent import ConsentDenied
from app.services.ai_gate import BlockingConcurrencyLimit, blocking_concurrency_slot
from app.services.mobile_training_generation import (
    GenerationInProgress,
    InvalidPlanRequest,
    PlanGenerationCommandError,
    TrainingAllowanceRefused,
    generate_and_persist,
    generate_preview,
    parse_idempotency_key,
    parse_native_request,
)
from app.services import training_start
from app.services.training_generation.preference_contract import PreferenceContractError
from app.services.training_plan_origin import (
    InvalidOriginExpansion,
    origin_requested,
)


def _sessions_enabled():
    return bool(current_app.config.get("FITX_WORKOUT_SESSIONS_ENABLED", False))


def _plan_sessions_requested():
    """G4 opt-in for a write command; a malformed opt-in is an invalid request."""
    try:
        return mobile_training.sessions_requested(request.args)
    except mobile_training.InvalidSessionsExpansion:
        raise InvalidPlanRequest("include_sessions must be exactly 1") from None


def training_start_enabled():
    return bool(current_app.config.get("FITX_TRAINING_START_PREVIEW_ENABLED", False))


def _preview_requested():
    """PD2 opt-in ``?preview=1``: stage the AI candidate, never commit it.

    With the rollout flag OFF the opt-in is refused 404 -- it is never
    silently ignored, because ignoring it would COMMIT a plan the client
    asked only to preview.
    """
    values = request.args.getlist("preview")
    if not values:
        return False
    if not training_start_enabled():
        abort(404)
    if values != ["1"]:
        raise InvalidPlanRequest("preview must be exactly 1")
    return True


@contextmanager
def _native_generation_provider_guard():
    with limiter.limit(AI_RATELIMIT, key_func=lambda: str(g.mobile_user.id)):
        with limiter.limit(
                BEDROCK_RATELIMIT, key_func=lambda: str(g.mobile_user.id)):
            with blocking_concurrency_slot():
                yield


def _generation_error(error, *, retry_after=None):
    response = mobile_error(
        error.public_code,
        "The Training plan request could not be completed.",
        error.http_status,
        error.retryable,
        retry_after=retry_after,
    )
    if isinstance(error, TrainingAllowanceRefused) and error.public_code in {
            "AI_ALLOWANCE_EXHAUSTED", "AI_FEATURE_NOT_IN_PLAN"}:
        payload = response.get_json()
        payload["error"]["details"] = error.details
        response.set_data(current_app.json.dumps(payload))
    return response


@bp.post("/training/plans")
@require_mobile_auth
def create_training_plan():
    try:
        key = parse_idempotency_key(request.headers.get("Idempotency-Key"))
        include_sessions = _plan_sessions_requested()
        preview = _preview_requested()
        native_request = parse_native_request(
            request.get_json(silent=True), sessions=include_sessions)
        if preview:
            # Same endpoint, so the same D1 closure / launch admission, AI rate
            # limits and concurrency slot. Stops at the staged candidate.
            staged = generate_preview(
                g.mobile_user,
                native_request,
                key,
                chat_fn=partial(_heavy_chat, feature="training_plan"),
                provider_guard=_native_generation_provider_guard,
                logger=current_app.logger,
            )
            preview_body = training_start.preview_payload(
                g.mobile_user.id,
                method=training_start.METHOD_AI,
                document_json=staged.document_json,
                candidate_fingerprint=staged.candidate_fingerprint,
                expires_at=staged.expires_at,
                include_sessions=include_sessions,
            )
            response = jsonify(preview_body)
            response.status_code = 200
            response.headers["Idempotency-Replayed"] = str(staged.replayed).lower()
            return response
        result = generate_and_persist(
            g.mobile_user,
            native_request,
            key,
            chat_fn=partial(_heavy_chat, feature="training_plan"),
            provider_guard=_native_generation_provider_guard,
            logger=current_app.logger,
        )
        payload = mobile_training.project_current_plan(
            result.plan,
            g.mobile_user.id,
            current_app.config["SECRET_KEY"],
            sessions_enabled=_sessions_enabled(),
            include_sessions=include_sessions,
        )
    except PreferenceContractError as error:
        return mobile_error(
            error.public_code,
            "The Training preferences are not supported.",
            error.http_status,
            error.retryable,
        )
    except PlanGenerationCommandError as error:
        retry_after = 15 if isinstance(error, GenerationInProgress) else None
        if isinstance(error, TrainingAllowanceRefused) and error.retryable:
            retry_after = 30
        return _generation_error(error, retry_after=retry_after)
    except RateLimitExceeded as error:
        retry_after = error.limit.limit.get_expiry()
        return mobile_error(
            "TRAINING_PLAN_RATE_LIMITED",
            "Too many Training plan generation requests.",
            429,
            True,
            retry_after=retry_after,
        )
    except ConsentDenied as error:
        # Metered preflight (BE-03B-A1): D1's own envelope, never "busy".
        return consent_error_response(error)
    except BlockingConcurrencyLimit:
        return mobile_error(
            "TRAINING_PLAN_GENERATION_BUSY",
            "Training plan generation is temporarily busy.",
            503,
            True,
            retry_after=15,
        )
    except (mobile_training.PlanUnprojectable,
            mobile_training.TrainingReadUnavailable):
        return mobile_error(
            "TRAINING_READ_UNAVAILABLE",
            "Training is temporarily unavailable.",
            503,
            True,
        )

    response = jsonify(payload)
    response.status_code = 201
    response.headers["Idempotency-Replayed"] = str(result.replayed).lower()
    return response


@bp.get("/training/preferences")
@require_mobile_auth
def training_preferences():
    from app.services.training_generation.youth_safety import is_minor
    try:
        include_sessions = mobile_training.sessions_requested(request.args)
        # V12-10 per-request opt-in; absent keeps the 101127 contract.
        include_split = mobile_training.split_requested(request.args)
    except (mobile_training.InvalidSessionsExpansion, mobile_training.InvalidSplitExpansion):
        return mobile_error(
            "TRAINING_READ_INVALID_REQUEST",
            "Invalid Training read request.",
            400,
            False,
        )
    return jsonify(mobile_training.preference_contract(
        minor=is_minor(getattr(g.mobile_user, "age", None)),
        sessions=include_sessions, split=include_split))


@bp.get("/training/plans/current")
@require_mobile_auth
def current_training_plan():
    try:
        # LP21 per-request origin opt-in; absent keeps the legacy contract.
        include_origin = origin_requested(request.args)
        # G4 per-request cardio-session opt-in; absent keeps the legacy shape.
        include_sessions = mobile_training.sessions_requested(request.args)
        # V12-10 per-request opt-in to ``plan.split``; absent = legacy shape.
        include_split = mobile_training.split_requested(request.args)
    except (InvalidOriginExpansion, mobile_training.InvalidSessionsExpansion,
            mobile_training.InvalidSplitExpansion):
        return mobile_error(
            "TRAINING_READ_INVALID_REQUEST",
            "Invalid Training read request.",
            400,
            False,
        )
    try:
        payload = mobile_training.build_current_plan(
            g.mobile_user.id,
            current_app.config["SECRET_KEY"],
            sessions_enabled=_sessions_enabled(),
            include_origin=include_origin,
            include_sessions=include_sessions,
            include_split=include_split,
        )
    except mobile_training.PlanUnprojectable:
        return mobile_error(
            "TRAINING_PLAN_UNPROJECTABLE",
            "The current Training plan cannot be displayed safely.",
            409,
            False,
        )
    except mobile_training.TrainingReadUnavailable:
        return mobile_error(
            "TRAINING_READ_UNAVAILABLE",
            "Training is temporarily unavailable.",
            503,
            True,
        )
    return jsonify(payload)


@bp.get("/training/workouts/<workout_reference>")
@require_mobile_auth
def training_workout(workout_reference):
    try:
        payload = mobile_training.build_workout(
            g.mobile_user.id,
            current_app.config["SECRET_KEY"],
            workout_reference,
        )
    except mobile_training.WorkoutNotFound:
        return mobile_error(
            "TRAINING_WORKOUT_NOT_FOUND",
            "The Training workout was not found.",
            404,
            False,
        )
    except mobile_training.WorkoutStale:
        return mobile_error(
            "TRAINING_WORKOUT_STALE",
            "The Training workout reference is stale.",
            409,
            False,
        )
    except mobile_training.PlanUnprojectable:
        return mobile_error(
            "TRAINING_PLAN_UNPROJECTABLE",
            "The current Training plan cannot be displayed safely.",
            409,
            False,
        )
    except mobile_training.TrainingReadUnavailable:
        return mobile_error(
            "TRAINING_READ_UNAVAILABLE",
            "Training is temporarily unavailable.",
            503,
            True,
        )
    return jsonify(payload)


_SESSION_OUTCOME_ERRORS = {
    "not_found": ("TRAINING_SESSION_NOT_FOUND",
                  "The Training session was not found.", 404),
    "stale": ("TRAINING_SESSION_STALE",
              "The Training session reference is stale.", 409),
    "not_today": ("TRAINING_SESSION_NOT_TODAY",
                  "Only today's Training session can be answered.", 409),
    "conflict": ("TRAINING_SESSION_OUTCOME_CONFLICT",
                 "A different outcome is already recorded for this session.", 409),
}


def _answer_cardio_session(session_reference, outcome):
    """G4 / D1-D2: one explicit answer for today's cardio session.

    No body, no timer, no started workout. Never touches the day completion
    claim, XP, streaks or Pump Check (see training_session_outcomes).
    """
    from sqlalchemy.exc import SQLAlchemyError

    from app.extensions import db
    from app.services import training_session_outcomes as outcomes
    if request.get_data(cache=True):
        return mobile_error(
            "TRAINING_SESSION_INVALID_REQUEST",
            "This Training session request takes no body.",
            400,
            False,
        )
    try:
        state, replayed = outcomes.record_cardio_outcome(
            g.mobile_user.id, current_app.config["SECRET_KEY"],
            session_reference, outcome)
    except outcomes.SessionOutcomeRefused as error:
        db.session.rollback()
        code, message, status = _SESSION_OUTCOME_ERRORS[error.reason]
        return mobile_error(code, message, status, False)
    except mobile_training.PlanUnprojectable:
        db.session.rollback()
        return mobile_error(
            "TRAINING_PLAN_UNPROJECTABLE",
            "The current Training plan cannot be displayed safely.",
            409,
            False,
        )
    except SQLAlchemyError:
        db.session.rollback()
        return mobile_error(
            "TRAINING_READ_UNAVAILABLE",
            "Training is temporarily unavailable.",
            503,
            True,
        )
    return jsonify({
        "contract_version": 1,
        "session": mobile_training.SESSION_CARDIO,
        "workout_ref": session_reference,
        "state": state,
        "replayed": replayed,
    })


@bp.post("/training/sessions/<session_reference>/complete")
@require_mobile_auth
def complete_cardio_session(session_reference):
    return _answer_cardio_session(session_reference, mobile_training.STATE_COMPLETED)


@bp.post("/training/sessions/<session_reference>/skip")
@require_mobile_auth
def skip_cardio_session(session_reference):
    return _answer_cardio_session(session_reference, mobile_training.STATE_SKIPPED)


@bp.post("/training/plans/replacement-proposals")
@require_mobile_auth
def create_replacement_proposal():
    from app.extensions import db
    from app.services.training_plan_replacement.generation import generate_proposal
    from sqlalchemy.exc import SQLAlchemyError
    try:
        key = parse_idempotency_key(request.headers.get('Idempotency-Key'))
        command = parse_native_request(request.get_json(silent=True))
        result = generate_proposal(g.mobile_user, command, key,
            chat_fn=partial(_heavy_chat, feature='training_plan'),
            provider_guard=_native_generation_provider_guard)
    except PreferenceContractError as error:
        return mobile_error(error.public_code, 'The Training preferences are not supported.', error.http_status, error.retryable)
    except PlanGenerationCommandError as error:
        return _generation_error(error, retry_after=15 if isinstance(error, GenerationInProgress) else getattr(error, 'retry_after', None))
    except RateLimitExceeded as error:
        return mobile_error('TRAINING_PLAN_RATE_LIMITED', 'Too many Training plan generation requests.', 429, False,
                            retry_after=error.limit.limit.get_expiry())
    except ConsentDenied as error:
        return consent_error_response(error)
    except BlockingConcurrencyLimit:
        return mobile_error('TRAINING_PLAN_GENERATION_BUSY', 'Training plan generation is temporarily busy.', 503, False)
    except (SQLAlchemyError, ValueError, mobile_training.PlanUnprojectable):
        db.session.rollback()
        return mobile_error('TRAINING_PLAN_PERSISTENCE_UNAVAILABLE', 'Training is temporarily unavailable.', 503, True)
    response = jsonify({'contract_version': 1, 'proposal_token': result.proposal_token,
                        'expires_at': mobile_training._utc_iso(result.expires_at), 'candidate': result.review})
    response.status_code = 201
    response.headers['Idempotency-Replayed'] = str(result.replayed).lower()
    return response


@bp.post("/training/plans/replacement/confirm")
@require_mobile_auth
def confirm_replacement_proposal():
    import re
    from app.extensions import db
    from app.services.training_plan_replacement import service as authority
    from app.services.mobile_training_generation.errors import InvalidPlanRequest
    from sqlalchemy.exc import SQLAlchemyError
    try:
        key = parse_idempotency_key(request.headers.get('Idempotency-Key'))
        body = request.get_json(silent=True)
        if (not isinstance(body, dict) or set(body) != {'proposal_token', 'confirmed'}
                or body['confirmed'] is not True or not isinstance(body['proposal_token'], str)
                or re.fullmatch(r'[A-Za-z0-9_-]{43}', body['proposal_token']) is None):
            raise InvalidPlanRequest()
        result = authority.confirm_replacement(g.mobile_user.id, body['proposal_token'], key)
    except ConsentDenied as error:
        # LP21: the proposal's original operation authority is gone.
        return consent_error_response(error)
    except PlanGenerationCommandError as error:
        return _generation_error(error)
    except authority.ConfirmationConflict:
        return mobile_error('TRAINING_PLAN_IDEMPOTENCY_CONFLICT', 'The confirmation key has a different intent.', 409, False)
    except authority.ProposalUnavailable:
        return mobile_error('TRAINING_PLAN_PROPOSAL_UNAVAILABLE', 'The Training proposal is unavailable.', 404, False)
    except authority.ReplacementRefusal as error:
        codes = {'STALE': 'TRAINING_PLAN_STALE_CURRENT_PLAN',
                 'ACTIVE_REFUSED': 'TRAINING_PLAN_ACTIVE_SESSION_REFUSED',
                 'COACH_PENDING_REFUSED': 'TRAINING_PLAN_COACH_PENDING_REFUSED',
                 'EXPIRED': 'TRAINING_PLAN_PROPOSAL_EXPIRED', 'CONSUMED': 'TRAINING_PLAN_PROPOSAL_CONSUMED'}
        response = mobile_error(codes[error.reason], 'The Training replacement could not be applied.', 409, False)
        response.headers['Idempotency-Replayed'] = str(error.result.replayed).lower()
        return response
    except SQLAlchemyError:
        db.session.rollback()
        return mobile_error('TRAINING_PLAN_PERSISTENCE_UNAVAILABLE', 'Training is temporarily unavailable.', 503, True)
    response = jsonify({'contract_version': 1, 'outcome': 'applied', 'reread_required': True})
    response.headers['Idempotency-Replayed'] = str(result.replayed).lower()
    return response
