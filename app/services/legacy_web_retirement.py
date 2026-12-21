"""Release 1.2.0 (B4): the legacy browser web app is retired on the API host.

AxisAI ships as the iOS app. The app talks only to the native API under
``/api/v1`` (the ``mobile_api`` blueprint). The legal pages live on the
marketing site ``www.axisaiapp.com``. The older server-rendered web app (login,
registration, Coach, Training, Nutrition, Progress, social, leaderboards,
challenges, wearables, ``/premium``, …) is no longer a product surface, so
every route outside the kept set answers 404 for every request, signed in or
not.

``LEGACY_WEB_AVAILABLE`` is a code constant on purpose: there is no
environment, config, query, cookie or header channel to reopen it. Reopening
is a reviewed code release. Nothing is deleted. Stored rows, templates and
views stay in the source, unreachable while the constant is False. That
includes the web routes' D1/health/eligibility hooks, which still run for
``/api/v1``.

Kept:
- the ``mobile_api`` blueprint (``/api/v1/*``), which carries native
  authentication, registration, recovery, account deletion
  (``DELETE /api/v1/account``), consent and every app feature;
- ``/health`` (deploy probes and the load balancer);
- ``/static/*`` (inert assets; no behaviour).

``GET /`` and ``HEAD /`` redirect to the marketing site (302), so the bare API
host shows the public site, not an error. Everything else, including unknown
paths outside ``/api/v1``, answers 404 with a minimal body. HTML paths get
plain text and ``/api/*`` paths get JSON, both ``no-store`` and ``noindex``.
The refusal is installed right after request id/CSP nonce and the R6 runtime
admission, before the social boundary, CSRF, the Bearer binder, eligibility,
limits and every view.
It reads nothing from the database.
"""
from flask import jsonify, make_response, redirect, request

LEGACY_WEB_AVAILABLE = False

KEPT_BLUEPRINTS = frozenset({"mobile_api"})
KEPT_ENDPOINTS = frozenset({"health", "static"})
NATIVE_PREFIX = "/api/v1/"
MARKETING_SITE = "https://www.axisaiapp.com/"
ERROR_CODE = "NOT_FOUND"

_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}


def available():
    return LEGACY_WEB_AVAILABLE is True


def retired(endpoint, blueprint, path):
    """True when this request targets the retired web app (pure; no I/O)."""
    if available():
        return False
    if blueprint in KEPT_BLUEPRINTS or endpoint in KEPT_ENDPOINTS:
        return False
    if endpoint is None:
        # Unknown path: the native API keeps its own 404 handling.
        return not (path == NATIVE_PREFIX.rstrip("/") or path.startswith(NATIVE_PREFIX))
    return True


def _refusal():
    if request.path == "/" and request.method in ("GET", "HEAD"):
        response = redirect(MARKETING_SITE, code=302)
    elif request.path.startswith("/api/"):
        response = jsonify(error={"code": ERROR_CODE})
        response.status_code = 404
    else:
        response = make_response("Not Found\n", 404)
        response.mimetype = "text/plain"
    response.headers.update(_HEADERS)
    return response


def install(app):
    """Refuse retired web requests before CSRF, auth, limits and views."""
    @app.before_request
    def release_120_legacy_web_retirement():
        if retired(request.endpoint, request.blueprint, request.path):
            return _refusal()
        return None
