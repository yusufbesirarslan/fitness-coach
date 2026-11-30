"""Model L owner Settings: durable analytics objection + notice receipt (CLOSED).

Final authority binding S4 (#547 c7271303104 F5). Source only; nothing here
is reachable while Model L is closed:

    GET  /api/v1/settings/product-analytics
         200 {"contract_version": 1, "objected": bool, "revision": int,
              "notice": {"version": str, "displayed": bool}}
    PUT  /api/v1/settings/product-analytics/objection
         {"objected": bool, "expected_revision": int >= 0}
         200 view | 409 ANALYTICS_PREFERENCE_CONFLICT (error.current_revision: int)
    POST /api/v1/settings/product-analytics/notice-displayed
         {"notice_version": str}
         200 view | 422 ANALYTICS_NOTICE_VERSION_UNKNOWN

    400 ANALYTICS_INVALID_REQUEST         wrong shape (body never logged)
    503 ANALYTICS_TEMPORARILY_UNAVAILABLE

Closed (``model_l.MODEL_L_AVAILABLE`` False or no approved
``MODEL_L_NOTICE_VERSION``, both today) -> every route answers 404 BEFORE
authentication, so the one server-authoritative Settings row exists only when
Model L is available. Owner = the verified Bearer principal only. Health
boundary SAFE: an objection can never be blocked by another consent.

Semantics: the objection outranks every grant; the write is compare-and-set on
the owner's revision (two devices cannot silently overwrite each other). The
notice receipt records only that the exact approved notice was displayed; it
never grants, never lifts an objection and is never inferred from a dismissal
or from any other screen. The client never sees a subject, generation or
erasure state. Rights-channel objections use the same store function
(``preference.object_to_analytics``). Model C (``/analytics/consent``) is
unchanged and independent.
"""
from functools import wraps

from flask import abort, current_app, g, jsonify

from app.blueprints.mobile_api import _json_object, bp, mobile_error
from app.extensions import db
from app.mobile_auth_middleware import require_mobile_auth
from app.observability import current_request_id
from app.services.product_analytics import model_l, preference

ENDPOINTS = frozenset({"mobile_api.analytics_preference_read",
                       "mobile_api.analytics_preference_objection",
                       "mobile_api.analytics_preference_notice"})


def settings_open():
    return model_l.MODEL_L_AVAILABLE is True and model_l.MODEL_L_NOTICE_VERSION is not None


def model_l_gated(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not settings_open():
            abort(404)
        return view(*args, **kwargs)
    return wrapper


def _unavailable(event, error):
    try:
        db.session.rollback()
    except Exception:
        pass
    current_app.logger.error(
        "mobile_analytics_preference event=%s error_type=%s request_id=%s",
        event, type(error).__name__, current_request_id())
    return mobile_error("ANALYTICS_TEMPORARILY_UNAVAILABLE",
                        "Analytics settings are temporarily unavailable.", 503, True)


def _invalid():
    return mobile_error("ANALYTICS_INVALID_REQUEST", "Invalid analytics request.", 400, False)


def _view(row):
    body = preference.view(row)
    version = model_l.MODEL_L_NOTICE_VERSION
    body["notice"] = {"version": version,
                      "displayed": row is not None and row.notice_version == version}
    return body


@bp.get("/settings/product-analytics")
@model_l_gated
@require_mobile_auth
def analytics_preference_read():
    try:
        return jsonify(_view(preference.current(g.mobile_user.id)))
    except Exception as error:
        return _unavailable("read_failed", error)


@bp.put("/settings/product-analytics/objection")
@model_l_gated
@require_mobile_auth
def analytics_preference_objection():
    data = _json_object()
    if (data is None or set(data) != {"objected", "expected_revision"}
            or type(data["objected"]) is not bool
            or type(data["expected_revision"]) is not int or data["expected_revision"] < 0):
        return _invalid()
    write = (preference.object_to_analytics if data["objected"]
             else preference.clear_objection)
    try:
        write(g.mobile_user.id, expected_revision=data["expected_revision"])
        return jsonify(_view(preference.current(g.mobile_user.id)))
    except preference.PreferenceConflict as conflict:
        response = jsonify({"error": {
            "code": "ANALYTICS_PREFERENCE_CONFLICT",
            "message": "Analytics settings changed on another device.",
            "retryable": False,
            "request_id": current_request_id(),
            "current_revision": conflict.current_revision,
        }})
        response.status_code = 409
        return response
    except Exception as error:
        return _unavailable("objection_failed", error)


@bp.post("/settings/product-analytics/notice-displayed")
@model_l_gated
@require_mobile_auth
def analytics_preference_notice():
    data = _json_object()
    if data is None or set(data) != {"notice_version"} or type(data["notice_version"]) is not str:
        return _invalid()
    try:
        preference.record_notice(g.mobile_user.id, data["notice_version"])
        return jsonify(_view(preference.current(g.mobile_user.id)))
    except preference.NoticeNotApproved:
        return mobile_error("ANALYTICS_NOTICE_VERSION_UNKNOWN",
                            "This analytics notice is not current.", 422, False)
    except Exception as error:
        return _unavailable("notice_failed", error)
