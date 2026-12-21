"""Bearer-authenticated weight history for the Progress chart ranges (#642).

    GET /api/v1/progress/weight-history?range=1m|3m|6m|1y|all

Attached to the existing `mobile_api` blueprint (same `/api/v1` surface,
`no-store`, error envelope and approved-route gate). A sibling of
`mobile_progress`, which is pinned to be the Progress summary transport only.

Transport only: the owner is `g.mobile_user` and nothing else (no `user_id`);
the one input is the closed `range` token; window, dedup and thinning are
decided by `app/services/progress_weight_history`. Weight is health data, so
the route stays behind the health-consent boundary (not in SAFE_ENDPOINTS).
Logs carry the range, the point count and the resolution only - never a weight.
See docs/PROGRESS_WEIGHT_HISTORY.md (module not named mobile_progress_*: the LP-04 gate reserves that name).
"""
from flask import current_app, g, jsonify, request

from app.blueprints.mobile_api import bp, mobile_error
from app.extensions import db
from app.mobile_auth_middleware import require_mobile_auth
from app.observability import current_request_id
from app.services import progress_weight_history as history_service


@bp.get("/progress/weight-history")
@require_mobile_auth
def progress_weight_history():
    try:
        range_key = history_service.parse_range(request.args.getlist("range"))
    except history_service.InvalidRange:
        return mobile_error("WEIGHT_HISTORY_INVALID_REQUEST",
                            "Invalid weight history request.", 400, False)
    try:
        history = history_service.build_weight_history(g.mobile_user.id, range_key)
    except Exception as error:
        try:
            db.session.rollback()
        except Exception:
            pass
        current_app.logger.warning(
            "[PROGRESS][WEIGHT_HISTORY] request_id=%s state=error error_type=%s",
            current_request_id(), type(error).__name__)
        return mobile_error("WEIGHT_HISTORY_UNAVAILABLE",
                            "Weight history is temporarily unavailable.", 503, True)
    current_app.logger.info(
        "[PROGRESS][WEIGHT_HISTORY] request_id=%s range=%s points=%s resolution=%s",
        current_request_id(), range_key, len(history.points), history.resolution)
    return jsonify(history_service.weight_history_payload(history))
