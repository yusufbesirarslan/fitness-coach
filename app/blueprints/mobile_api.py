"""Versioned JSON API for opaque mobile authentication."""

import time
from datetime import timezone

from flask import Blueprint, current_app, g, jsonify, request
from flask_limiter.util import get_remote_address

from app.mobile_auth_middleware import (
    _safe_message, parse_bearer_header, require_mobile_auth,
)
from app.observability import current_request_id
from app.extensions import db, limiter, login_throttle_available
from app.services import account_profile, mobile_auth
from app.services.mobile_credentials import (
    InvalidMobileCredential, credential_rate_limit_key,
)


bp = Blueprint("mobile_api", __name__, url_prefix="/api/v1")


@bp.after_request
def prevent_mobile_response_caching(response):
    response.headers["Cache-Control"] = (
        "private, no-store" if getattr(g, "workout_contract", None) == 2 else "no-store")
    return response


def mobile_error(code, message, status, retryable, retry_after=None):
    response = jsonify({"error": {
        "code": code,
        "message": message,
        "retryable": bool(retryable),
        "request_id": current_request_id(),
    }})
    response.status_code = status
    if retry_after is not None:
        response.headers["Retry-After"] = str(retry_after)
    return response


def _iso(value):
    return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def _session_response(issued):
    return jsonify({"session": {
        "type": "opaque",
        "token_type": "Bearer",
        "access_credential": issued.access_credential,
        "refresh_credential": issued.refresh_credential,
        "access_expires_at": _iso(issued.access_expires_at),
        "refresh_expires_at": _iso(issued.refresh_expires_at),
    }})


def _json_object():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else None


# A sign-in name can also be an e-mail address.
MAX_LOGIN_NAME_CHARS = 254


def limit_key_text(submitted):
    """Submitted text as part of a limit key.

    JSON can carry a lone surrogate. Redis can't store it, and the limiter would
    take that error for an outage and continue on empty in-memory counters.
    """
    if not isinstance(submitted, str):
        return ""
    return submitted.strip().lower().encode("utf-8", "replace").decode("utf-8")


def _login_username_key():
    data = _json_object() or {}
    username = limit_key_text(data.get("username"))
    if not username or len(username) > MAX_LOGIN_NAME_CHARS:
        return get_remote_address()
    return f"mobile-login-user:{username}"


def _login_refused_address_key():
    # Own prefix: with equal values the two address limits would share a counter.
    return f"mobile-login-refused:{get_remote_address()}"


def _login_refused(response):
    return response.status_code in (401, 403)


def _refresh_credential_key():
    data = _json_object() or {}
    credential = data.get("refresh_credential")
    if not isinstance(credential, str):
        return get_remote_address()
    try:
        return credential_rate_limit_key(
            credential,
            current_app.config["MOBILE_AUTH_DERIVATION_KEYRING"],
            current_app.config["MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION"],
        )
    except (InvalidMobileCredential, KeyError):
        return get_remote_address()


def _run_issuance(operation, *args, refresh_context=False):
    try:
        return _session_response(operation(*args))
    except mobile_auth.MobileAuthFailure as exc:
        code = exc.code
        if refresh_context and code == "AUTH_INVALID_CREDENTIALS":
            code = "AUTH_REFRESH_FAILED"
        return mobile_error(
            code, _safe_message(code), exc.status, exc.retryable,
            retry_after=exc.retry_after)


# The address budgets are wide because a mobile carrier or a gym puts many people
# behind one address. Password guessing is bounded by the username budget and by
# the address budget for refused sign-ins.
@bp.post("/auth/login")
@limiter.limit(
    lambda: current_app.config["MOBILE_AUTH_LOGIN_IP_RATELIMIT"],
    key_func=get_remote_address)
@limiter.limit(
    lambda: current_app.config["MOBILE_AUTH_LOGIN_IP_FAILURE_RATELIMIT"],
    key_func=_login_refused_address_key, deduct_when=_login_refused)
@limiter.limit(
    "15 per 15 minutes", key_func=_login_username_key,
    deduct_when=_login_refused)
def login():
    data = _json_object()
    submitted_username = data.get("username") if data else None
    submitted_password = data.get("password") if data else None
    if (not isinstance(submitted_username, str)
            or not isinstance(submitted_password, str)):
        return mobile_error(
            "AUTH_INVALID_REQUEST", "Invalid request.", 400, False)
    username = submitted_username.strip()
    password = submitted_password
    if (not username or not password
            or len(username) > MAX_LOGIN_NAME_CHARS):
        return mobile_error(
            "AUTH_INVALID_REQUEST", "Invalid request.", 400, False)
    if (current_app.config.get("LOGIN_FAIL_CLOSED", True)
            and not login_throttle_available()):
        return mobile_error(
            "AUTH_TEMPORARILY_UNAVAILABLE",
            "Authentication is temporarily unavailable.", 503, True)
    return _run_issuance(mobile_auth.login, username, password)


@bp.post("/auth/refresh")
@limiter.limit(
    lambda: current_app.config["MOBILE_AUTH_REFRESH_IP_RATELIMIT"],
    key_func=get_remote_address)
@limiter.limit(
    lambda: current_app.config["MOBILE_AUTH_REFRESH_RATELIMIT"],
    key_func=_refresh_credential_key)
def refresh():
    data = _json_object()
    credential = data.get("refresh_credential") if data else None
    if not isinstance(credential, str) or not credential:
        return mobile_error(
            "AUTH_INVALID_REQUEST", "Invalid request.", 400, False)
    return _run_issuance(
        mobile_auth.refresh, credential, refresh_context=True)


@bp.post("/auth/logout")
@limiter.limit(
    lambda: current_app.config["MOBILE_AUTH_LOGOUT_RATELIMIT"],
    key_func=get_remote_address)
def logout():
    access_credential = None
    try:
        access_credential = parse_bearer_header(
            request.headers.get("Authorization"))
    except ValueError:
        pass
    data = _json_object() or {}
    refresh_credential = data.get("refresh_credential")
    if not isinstance(refresh_credential, str):
        refresh_credential = None
    try:
        result = mobile_auth.prepare_logout(
            access_credential, refresh_credential)
    except mobile_auth.MobileAuthFailure as exc:
        return mobile_error(
            exc.code, _safe_message(exc.code), exc.status, exc.retryable)
    mobile_auth.best_effort_provider_revoke(result)
    return "", 204


def _seconds_until_allowed(error):
    """Time until every full window of this route has room again.

    The limiter stops at the first full window, so an hour that is also used up
    is looked up here. The breached window's full length when that is unknown.
    """
    window = error.limit.limit.get_expiry()
    try:
        breached = limiter.current_limit
        if breached is None or not breached.breached:
            return window
        now = int(time.time())
        waits = [min(window, breached.reset_at - now)]
    except Exception:  # the limit store can fail between the two reads
        return window
    try:
        _, route_limits = limiter.limit_manager.resolve_limits(
            current_app, request.endpoint)
        for route_limit in route_limits:
            stats = limiter.limiter.get_window_stats(
                route_limit.limit, route_limit.key_func(),
                route_limit.scope_for(request.endpoint, request.method))
            if stats.remaining < 1:
                waits.append(min(route_limit.limit.get_expiry(),
                                 int(stats.reset_time) - now))
    except Exception:
        current_app.logger.warning("[RATE-LIMIT] other windows unreadable")
    return max(1, *waits)


@bp.errorhandler(429)
def rate_limited(error):
    retry_after = _seconds_until_allowed(error)
    if request.endpoint and request.endpoint.startswith("mobile_api.subscription_"):
        return mobile_error("SUBSCRIPTION_RATE_LIMITED", "Too many requests.", 429, True,
                            retry_after=retry_after)
    return mobile_error(
        "AUTH_RATE_LIMITED", "Too many requests.", 429, True,
        retry_after=retry_after)


@bp.errorhandler(413)
def payload_too_large(error):
    """MAX_CONTENT_LENGTH aşımı mobil zarfla döner.

    Bu handler OLMASAYDI aşağıdaki genel `Exception` kancası 413'ü
    `AUTH_TEMPORARILY_UNAVAILABLE` + retryable=True'ya çevirirdi — istemci AYNI
    aşırı-büyük gövdeyi sonsuza dek yeniden denerdi. İstek kalıcı olarak
    geçersizdir: retryable=False.
    """
    return mobile_error(
        "REQUEST_TOO_LARGE", "Request body is too large.", 413, False)


@bp.errorhandler(Exception)
def normalize_unhandled_mobile_failure(error):
    try:
        db.session.rollback()
    except Exception:
        pass
    current_app.logger.error(
        "mobile_auth event=unhandled_failure category=storage "
        "error_type=%s request_id=%s",
        type(error).__name__, current_request_id())
    return mobile_error(
        "AUTH_TEMPORARILY_UNAVAILABLE",
        "Authentication is temporarily unavailable.", 503, True)


def account_projection(user):
    """The ONE native projection of the current account.

    Shared by `GET /account/me`, `PUT /account/language` and
    `PUT /account/profile`, so the answer after
    an onboarding write is exactly what the next read returns.
    `profile_complete` is the canonical onboarding rule
    (`account_profile.onboarding_state`) — the same one the first-plan
    prerequisite uses — never the raw column. `goal` is the locale-independent
    token (`lose_weight` / `build_muscle`), or null when the stored value is
    not a canonical goal; the stored Turkish literal never reaches the wire.
    """
    from app.health_boundary import permit_account_projection
    health_visible = permit_account_projection(user.id)
    payload = {"user": {
        "username": user.username,
        "display_name": user.full_name or user.username,
        "profile_complete": health_visible and account_profile.onboarding_state(user).complete,
        "preferred_language": user.language,
        "goal": account_profile.goal_token(user.goal) if health_visible else None,
        "goal_type": user.goal_type if health_visible else None,
    }}
    from app.services import account_eligibility
    if account_eligibility.served_to(user):
        payload["user"]["eligibility"] = account_eligibility.projection(user)
    return payload


@bp.get("/account/me")
@require_mobile_auth
def me():
    return jsonify(account_projection(g.mobile_user))


# Product route modules that extend this same blueprint, imported last so `bp`
# and `mobile_error` already exist. Keeping them on one blueprint keeps one
# `/api/v1` surface, one no-store policy, one throttling handler and one feature
# gate — and keeps every mobile route inside the approved-route allow-list in
# tests/test_mobile_auth_feature_gate.py.
from app.blueprints import mobile_account_deletion  # noqa: E402,F401
from app.blueprints import mobile_account_language  # noqa: E402,F401
from app.blueprints import mobile_account_profile  # noqa: E402,F401
from app.blueprints import mobile_account_goal_pace  # noqa: E402,F401
from app.blueprints import mobile_eligibility  # noqa: E402,F401
from app.blueprints import mobile_coach  # noqa: E402,F401
from app.blueprints import mobile_menu  # noqa: E402,F401
from app.blueprints import mobile_nutrition  # noqa: E402,F401
from app.blueprints import mobile_nutrition_capabilities  # noqa: E402,F401
from app.blueprints import mobile_nutrition_closure  # noqa: E402,F401
from app.blueprints import mobile_password_recovery  # noqa: E402,F401
from app.blueprints import mobile_progress  # noqa: E402,F401
from app.blueprints import mobile_weight_history  # noqa: E402,F401
from app.blueprints import mobile_pump_checks  # noqa: E402,F401
from app.blueprints import mobile_pump_check_comparisons  # noqa: E402,F401
from app.blueprints import mobile_registration  # noqa: E402,F401
from app.blueprints import mobile_today  # noqa: E402,F401
from app.blueprints import mobile_training  # noqa: E402,F401
from app.blueprints import mobile_training_editor  # noqa: E402,F401
from app.blueprints import mobile_private_exercises  # noqa: E402,F401
from app.blueprints import mobile_analytics  # noqa: E402,F401
from app.blueprints import mobile_analytics_preference  # noqa: E402,F401
from app.blueprints import mobile_training_general  # noqa: E402,F401
from app.blueprints import mobile_training_start  # noqa: E402,F401
from app.blueprints import mobile_exercise_notes  # noqa: E402,F401
from app.blueprints import mobile_exercise_history  # noqa: E402,F401
from app.blueprints import mobile_workout_sessions  # noqa: E402,F401
from app.blueprints import mobile_weekly_checkin  # noqa: E402,F401
from app.blueprints import mobile_support  # noqa: E402,F401

# Consent uses the same bearer, no-store and feature-gated API surface.
from app.blueprints.ai_consent import mobile_consent, consent_error_response
from app.services.ai_consent import ConsentDenied
bp.add_url_rule('/ai-consent', view_func=mobile_consent, methods=['GET', 'POST'])
from app.blueprints.health_consent import health_consent
bp.add_url_rule('/health-consent', view_func=health_consent, methods=['GET', 'POST'])
from app.health_boundary import failure as health_consent_failure
from app.services.health_consent import HealthConsentDenied
bp.register_error_handler(HealthConsentDenied, health_consent_failure)
bp.register_error_handler(ConsentDenied, consent_error_response)
from app.blueprints import mobile_subscriptions  # noqa: E402,F401
from app.blueprints import mobile_ai_allowances  # noqa: E402,F401
