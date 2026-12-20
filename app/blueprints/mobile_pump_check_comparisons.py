"""Owner-only canonical mobile Pump Check comparison HTTP contract."""
from flask import current_app, g, jsonify, request

from app.blueprints.mobile_api import bp, mobile_error
from app.config import BEDROCK_RATELIMIT
from app.extensions import db, limiter
from app.mobile_auth_middleware import require_mobile_auth
from app.observability import current_request_id
from app.services.ai_gate import mobile_ai_concurrency_gate
from app.services import ai_consent, ai_launch, ai_model_policy, health_consent, meal_idempotency
from app.services.mobile_pump_check_comparisons import service
from app.services.mobile_pump_check_comparisons.analysis import FEATURE, PURPOSE
from app.services.mobile_pump_checks.analysis import resolve_content_language


def comparison_registered():
    binding = ai_consent.BINDINGS.get(FEATURE)
    return (ai_launch.NATIVE_ENDPOINTS.get("mobile_api.create_pump_check_comparison") == FEATURE
            and binding is not None and binding[0] == PURPOSE)


def compare_confirmed(owner, key, command, *, language):
    if not comparison_registered():
        raise ai_consent.ConsentDenied("AI_CONSENT_DISCLOSURE_UNAVAILABLE")
    with health_consent.processing(owner):
        ai_launch.admit_endpoint(owner, FEATURE)
        authority = ai_consent.begin_independent_operation(
            owner, FEATURE, "bedrock", ai_model_policy.heavy_model())
        with ai_consent.operation_scope(authority):
            return service.create_or_replay(owner, key, command, language=language)


DIRECTION_OPT_IN = "include_direction"


class _InvalidOptIn(ValueError):
    pass


def _direction_requested():
    """V1.2 opt-in for ``analysis.focus_area_directions``: absent, or one ``1``.

    Build 101127 never sends it and keeps receiving exactly the analysis
    members it parses with exactKeys; a malformed value is refused.
    """
    values = request.args.getlist(DIRECTION_OPT_IN)
    if not values:
        return False
    if values == ["1"]:
        return True
    raise _InvalidOptIn()


def _invalid_opt_in():
    return mobile_error(
        "INVALID_PUMP_CHECK_COMPARISON",
        "Invalid Pump Check comparison input.", 400, False)


def _response(row, status=200, *, include_direction=False):
    response = jsonify({
        "pump_check_comparison": service.serialize_comparison(
            row, include_dates=request.args.get("include_dates") == "1",
            personalized=request.args.get("include_personalized") == "1",
            include_direction=include_direction),
    })
    response.status_code = status
    return response


@bp.post("/pump-check-comparisons")
@require_mobile_auth
@limiter.limit(BEDROCK_RATELIMIT, key_func=lambda: str(g.mobile_user.id))
@mobile_ai_concurrency_gate(
    "PUMP_CHECK_COMPARISON_PROVIDER_BUSY",
    "Pump Check comparison analysis is busy.")
def create_pump_check_comparison():
    try:
        include_direction = _direction_requested()
    except _InvalidOptIn:
        return _invalid_opt_in()
    key = meal_idempotency.read_idempotency_key()
    if key is None:
        return mobile_error(
            "INVALID_IDEMPOTENCY_KEY", "A valid Idempotency-Key is required.",
            400, False)
    try:
        command = service.create_command(request.get_json(silent=True))
        row, created = compare_confirmed(
            g.mobile_user.id, key, command,
            language=resolve_content_language(g.mobile_user.language))
        return _response(row, 201 if created else 200,
                         include_direction=include_direction)
    except service.InvalidCommand:
        return mobile_error(
            "INVALID_PUMP_CHECK_COMPARISON",
            "Invalid Pump Check comparison input.", 400, False)
    except service.PumpCheckNotFound:
        return mobile_error(
            "PUMP_CHECK_NOT_FOUND", "Pump Check was not found.", 404, False)
    except service.ChecksNotComparable:
        # Deterministic incompatibility and permanently unusable canonical
        # media share one non-retryable answer; neither reveals which rule.
        return mobile_error(
            "PUMP_CHECKS_NOT_COMPARABLE",
            "These Pump Checks cannot be compared.", 422, False)
    except service.IdempotencyConflict:
        return mobile_error(
            "IDEMPOTENCY_CONFLICT",
            "The Idempotency-Key belongs to a different command.", 409, False)
    except service.ComparisonUnavailable as error:
        db.session.rollback()
        current_app.logger.error(
            "mobile_pump_check_comparison event=create_failed "
            "error_type=%s request_id=%s",
            type(error).__name__, current_request_id())
        return mobile_error(
            "PUMP_CHECK_COMPARISON_UNAVAILABLE",
            "Pump Check comparison is temporarily unavailable.", 503, True)


@bp.get("/pump-check-comparisons/<comparison_id>")
@require_mobile_auth
def get_pump_check_comparison(comparison_id):
    try:
        include_direction = _direction_requested()
    except _InvalidOptIn:
        return _invalid_opt_in()
    try:
        row = service.get_owned(g.mobile_user.id, comparison_id)
    except service.ComparisonNotFound:
        return mobile_error(
            "PUMP_CHECK_COMPARISON_NOT_FOUND",
            "Pump Check comparison was not found.", 404, False)
    return _response(row, include_direction=include_direction)
