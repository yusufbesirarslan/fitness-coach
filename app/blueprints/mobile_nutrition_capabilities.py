"""``GET /api/v1/nutrition/capabilities``: optional Nutrition contracts.

Account-independent and read-only, behind the ordinary mobile bearer gate. An
older backend has no such route (404), which a client reads as "none".
"""
from flask import jsonify

from app.blueprints.mobile_api import bp
from app.mobile_auth_middleware import require_mobile_auth
from app.services import nutrition_capabilities


@bp.get("/nutrition/capabilities")
@require_mobile_auth
def nutrition_capabilities_read():
    return jsonify({"contract_version": nutrition_capabilities.CONTRACT_VERSION,
                    "capabilities": nutrition_capabilities.available()})
