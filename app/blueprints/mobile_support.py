"""Native in-app Help & feedback submission (Support MVP, INACTIVE).

    POST /api/v1/support/messages
        Idempotency-Key: <16-64 chars [A-Za-z0-9._:-], REQUIRED>
        {"category": "suggestion"|"issue"|"complaint"|"help",
         "message": "<1..2000 chars, at least one letter or digit>",
         "locale": "tr"|"en",
         "diagnostics": {optional, exact allowlist, see support_inbox},
         "health_consent": "support-health-consent-v1"   (optional, FD-4 tick only)}
    202 {"support_message": {"reference": "S-XXXXXXXX", "accepted_at": "<UTC ISO>"}}
        (a same-key, same-body retry answers the ORIGINAL receipt)

    400 SUPPORT_INVALID_REQUEST           wrong shape/key (body never echoed or logged)
    409 SUPPORT_IDEMPOTENCY_CONFLICT      same key, different body (not retryable)
    429 SUPPORT_RATE_LIMITED              + Retry-After (3 per 10 minutes, 10 per day per owner)
    503 SUPPORT_TEMPORARILY_UNAVAILABLE   nothing committed; retry with the SAME key

Flag ``FITX_SUPPORT_MESSAGES_ENABLED`` OFF (default) -> 404 before
authentication; the client then offers its email fallback. Owner = the
verified Bearer principal only. Health-boundary SAFE and independent of
product analytics: support must work whatever either consent says. A 202
means committed to AxisAI's own support store - never "delivered to a
mailbox" and never a reply-time promise (FD-S4).
"""
from functools import wraps

from flask import abort, current_app, g, jsonify, request
from flask_limiter.errors import RateLimitExceeded

from app.blueprints.mobile_api import _json_object, bp, mobile_error
from app.extensions import db, limiter
from app.mobile_auth_middleware import require_mobile_auth
from app.observability import current_request_id
from app.services import support_inbox

RATE_LIMITS = ("3 per 10 minutes", "10 per day")


def _enabled():
    return bool(current_app.config.get(support_inbox.FLAG, False))


def rollout_gated(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not _enabled():
            abort(404)
        return view(*args, **kwargs)
    return wrapper


def _log(event, reference="-", category="-", error_type="-"):
    current_app.logger.info(
        "mobile_support event=%s reference=%s category=%s error_type=%s request_id=%s",
        event, reference, category, error_type, current_request_id())


def _invalid():
    _log("rejected")
    return mobile_error("SUPPORT_INVALID_REQUEST", "Invalid support request.", 400, False)


def _rate_limited():
    owner = g.mobile_user.id
    for limit in RATE_LIMITS:
        try:
            with limiter.limit(limit, key_func=lambda: f"support:{owner}"):
                pass
        except RateLimitExceeded as error:
            return mobile_error("SUPPORT_RATE_LIMITED", "Too many support messages.", 429, True,
                                retry_after=error.limit.limit.get_expiry())
    return None


@bp.post("/support/messages")
@rollout_gated
@require_mobile_auth
def support_message_create():
    key = request.headers.get("Idempotency-Key", "")
    if not support_inbox.valid_key(key):
        return _invalid()
    try:
        fields = support_inbox.parse(_json_object())
    except support_inbox.InvalidSubmission:
        return _invalid()
    try:
        # An honest retry of a committed submission answers its original
        # receipt first: it neither consumes nor is refused by the limits.
        receipt = support_inbox.known_receipt(g.mobile_user.id, key, fields)
        if receipt is None:
            refused = _rate_limited()
            if refused is not None:
                _log("rate_limited", category=fields["category"])
                return refused
            receipt = support_inbox.submit(g.mobile_user.id, key, fields)
    except support_inbox.IdempotencyConflict:
        _log("conflict", category=fields["category"])
        return mobile_error("SUPPORT_IDEMPOTENCY_CONFLICT",
                            "This request conflicts with an earlier one.", 409, False)
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        _log("failed", category=fields["category"], error_type=type(error).__name__)
        return mobile_error("SUPPORT_TEMPORARILY_UNAVAILABLE",
                            "Support is temporarily unavailable.", 503, True)
    _log("replayed" if receipt.replayed else "accepted", receipt.reference, fields["category"])
    if not receipt.replayed:
        support_inbox.notify_operator()
    response = jsonify({"support_message": {
        "reference": receipt.reference,
        "accepted_at": receipt.accepted_at.replace(microsecond=0).isoformat() + "Z"}})
    response.status_code = 202
    return response
