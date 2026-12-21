"""Owner-only canonical mobile Pump Check HTTP contract."""
from flask import current_app, g, jsonify, request

from app.blueprints.mobile_api import bp, mobile_error
from app.config import BEDROCK_RATELIMIT
from app.extensions import db, limiter
from app.mobile_auth_middleware import require_mobile_auth
from app.observability import current_request_id
from app.services.ai_gate import mobile_ai_concurrency_gate
from app.services import meal_idempotency
from app.services.mobile_pump_checks import history, service
from app.services.mobile_pump_checks.analysis import resolve_content_language
from app.services.validators import validate_uploaded_pump_check_image


PERSONALIZED_OPT_IN = "include_personalized"


class _InvalidOptIn(ValueError):
    pass


def _personalized_requested():
    """V1.2 opt-in for ``personalized_analysis``: absent, or exactly one ``1``.

    Build 101127 never sends it and must keep receiving exactly the members it
    parses with exactKeys; a malformed value is refused rather than guessed.
    """
    values = request.args.getlist(PERSONALIZED_OPT_IN)
    if not values:
        return False
    if values == ["1"]:
        return True
    raise _InvalidOptIn()


def _invalid_request():
    return mobile_error(
        "INVALID_PUMP_CHECK_REQUEST", "Invalid Pump Check request.", 400, False)


def _response(row, status=200, *, personalized=False, comparison=None):
    payload = service.serialize_pump_check(
        row, g.mobile_user.id, current_app.config["SECRET_KEY"],
        personalized=personalized)
    document = {"pump_check": payload}
    if comparison is not None:
        document["comparison"] = comparison
    response = jsonify(document)
    response.status_code = status
    return response


def _read_unavailable(error, event):
    """A Pump Check-shaped, retryable 503 for an unexpected READ failure.

    The blueprint-wide handler answers any uncaught exception with
    `AUTH_TEMPORARILY_UNAVAILABLE`; a client that reads that code discards a
    perfectly good session and forces a re-login over a transient storage blip.
    A history/detail read never decides authentication, so its fault must not
    be spoken in the auth vocabulary (the sibling Progress/Today/Nutrition/
    Training reads wrap the same way). A type name and a request id only.
    """
    try:
        db.session.rollback()
    except Exception:
        pass
    current_app.logger.error(
        "mobile_pump_check event=%s error_type=%s request_id=%s",
        event, type(error).__name__, current_request_id())
    return mobile_error(
        "PUMP_CHECK_TEMPORARILY_UNAVAILABLE",
        "Pump Check is temporarily unavailable.", 503, True)


@bp.post("/pump-checks")
@require_mobile_auth
@limiter.limit(BEDROCK_RATELIMIT, key_func=lambda: str(g.mobile_user.id))
@mobile_ai_concurrency_gate(
    "PUMP_CHECK_PROVIDER_BUSY", "Pump Check analysis is busy.")
def create_pump_check():
    try:
        personalized = _personalized_requested()
    except _InvalidOptIn:
        return _invalid_request()
    key = meal_idempotency.read_idempotency_key()
    if key is None:
        return mobile_error(
            "INVALID_IDEMPOTENCY_KEY", "A valid Idempotency-Key is required.",
            400, False)
    image_bytes, media_type, image_error = validate_uploaded_pump_check_image(
        request.files.get("image"))
    if image_error:
        return mobile_error(
            "INVALID_PUMP_CHECK_IMAGE", "Invalid Pump Check image.", 400, False)
    try:
        command = service.create_command(
            image_bytes,
            media_type,
            request.form.get("body_region"),
            request.form.get("environment"),
            request.form.get("description"),
            request.form.get("captured_at"),
        )
        baseline = request.form.get("compare_with") or None
        owner = g.mobile_user.id
        language = resolve_content_language(g.mobile_user.language)
        row, created = service.create_or_replay(
            owner, key, command, language=language)
        comparison = None if baseline is None else _comparison_selection(row.public_id, baseline)
        return _response(row, 201 if created else 200,
                         personalized=personalized, comparison=comparison)
    except service.InvalidCommand:
        return mobile_error(
            "INVALID_PUMP_CHECK", "Invalid Pump Check input.", 400, False)
    except service.IdempotencyConflict:
        return mobile_error(
            "IDEMPOTENCY_CONFLICT",
            "The Idempotency-Key belongs to a different command.", 409, False)
    except (
            service.StorageUnavailable,
            service.ProviderUnavailable,
            service.AnalysisInvalid,
            service.PumpCheckPersistenceUnavailable,
    ) as error:
        db.session.rollback()
        current_app.logger.error(
            "mobile_pump_check event=create_failed error_type=%s request_id=%s",
            type(error).__name__, current_request_id())
        if isinstance(error, service.PumpCheckPersistenceUnavailable):
            code = "PUMP_CHECK_PERSISTENCE_UNAVAILABLE"
        elif isinstance(error, service.StorageUnavailable):
            code = "PUMP_CHECK_STORAGE_UNAVAILABLE"
        elif isinstance(error, service.AnalysisInvalid):
            code = "PUMP_CHECK_ANALYSIS_INVALID"
        else:
            code = "PUMP_CHECK_PROVIDER_UNAVAILABLE"
        return mobile_error(
            code, "Pump Check is temporarily unavailable.", 503, True)



def _comparison_selection(current_token, baseline):
    from app.blueprints.mobile_pump_check_comparisons import comparison_registered

    if not comparison_registered():
        return {"status": "unavailable", "code": "AI_CONSENT_DISCLOSURE_UNAVAILABLE"}
    if not service.is_valid_pump_check_id(baseline) or baseline == current_token:
        return {"status": "unavailable", "code": "INVALID_PUMP_CHECK_COMPARISON"}
    # This echoes a syntactically usable pair. Source ownership and availability
    # are checked only by the separately authorized comparison operation.
    # The single-photo response remains fenced by its original authority.
    return {
        "status": "selection_received",
        "baseline_pump_check_id": baseline,
        "current_pump_check_id": current_token,
    }


@bp.get("/pump-checks")
@require_mobile_auth
def list_pump_checks():
    """Owner-private paginated Pump Check history.

    Scope comes from the authenticated principal only. Neither the query string
    nor the cursor can name an owner.
    """
    try:
        limit = history.parse_page_size(request.args.get("limit"))
    except history.InvalidPageSize:
        return mobile_error(
            "INVALID_PAGE_SIZE",
            f"limit must be an integer between 1 and {history.MAX_PAGE_SIZE}.",
            400, False)
    try:
        page = history.list_history(
            g.mobile_user.id,
            current_app.config["SECRET_KEY"],
            limit=limit,
            cursor=request.args.get("cursor"),
        )
    except history.InvalidCursor:
        return mobile_error(
            "INVALID_PAGE_CURSOR", "The page cursor is not usable.", 400, False)
    except Exception as error:
        return _read_unavailable(error, "list_failed")
    return jsonify(page)


@bp.get("/pump-checks/<pump_check_token>")
@require_mobile_auth
def get_pump_check(pump_check_token):
    try:
        personalized = _personalized_requested()
    except _InvalidOptIn:
        return _invalid_request()
    try:
        row = service.get_owned(
            g.mobile_user.id,
            pump_check_token,
            current_app.config["SECRET_KEY"],
        )
        return _response(row, personalized=personalized)
    except service.PumpCheckNotFound:
        return mobile_error(
            "PUMP_CHECK_NOT_FOUND", "Pump Check was not found.", 404, False)
    except Exception as error:
        return _read_unavailable(error, "get_failed")
