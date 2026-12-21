"""Release 1.2.0 (B4): the legacy browser web app is retired on the API host.

These tests run with the SHIPPED default (marker ``legacy_web_retired``): every
web route answers 404 (``/`` redirects to the marketing site), while the
native API under ``/api/v1``, ``/health`` and ``/static`` are unchanged.
"""
import pytest
from flask.testing import FlaskClient

from app.services import legacy_web_retirement as retirement

pytestmark = pytest.mark.legacy_web_retired

# Every web route family the API host served before B4 (one representative
# each), including the auth, legal-adjacent, premium and account surfaces.
RETIRED = [
    ("get", "/login"), ("post", "/login"), ("get", "/register"), ("post", "/register"),
    ("get", "/verify"), ("post", "/verify/resend"), ("get", "/forgot-password"),
    ("post", "/reset-password"), ("get", "/logout"), ("get", "/login/cognito"),
    ("get", "/auth/cognito/callback"), ("post", "/set-language"),
    ("get", "/welcome"), ("get", "/premium"), ("get", "/referral"), ("get", "/davet/ABC"),
    ("get", "/setup"), ("get", "/edit-profile"), ("get", "/pump-check-gallery"),
    ("get", "/coach"), ("post", "/ask"), ("post", "/ask/stream"), ("post", "/chat"),
    ("get", "/training"), ("post", "/training-plan"), ("post", "/workout/session/start"),
    ("get", "/nutrition"), ("post", "/meal-log"), ("get", "/water"),
    ("get", "/progress-page"), ("post", "/checkin"), ("get", "/history"),
    ("get", "/supplements"), ("post", "/supplement/add"),
    ("get", "/leaderboard"), ("get", "/quests"), ("get", "/challenges"),
    ("get", "/notifications"), ("get", "/friends"), ("get", "/feed"),
    ("get", "/api/food/search?q=elma"), ("get", "/api/diary/today"), ("post", "/api/menu/analyze"),
    ("get", "/api/ai-consent"), ("get", "/api/health-consent"), ("get", "/account/eligibility"),
    ("post", "/eligibility"), ("get", "/api/wearables/status"), ("get", "/api/auth/wearable/whoop"),
    ("get", "/api/progress/summary"), ("get", "/api/activity/today"),
    ("get", "/no-such-page"), ("get", "/api/no-such-endpoint"),
]


@pytest.mark.parametrize("method,path", RETIRED)
def test_every_web_route_is_absent(app, method, path):
    # A plain browser-like client: the suite's AutoOriginClient seeds a CSRF
    # token into the session itself, which would put its own cookie on the
    # response. The retirement answer must set none.
    browser = FlaskClient(app, use_cookies=False)
    response = getattr(browser, method)(path, headers={"Origin": "https://api.axisaiapp.com"})
    assert response.status_code == 404, (path, response.status_code)
    # A retired blueprint's own after_request may harden it to "private, no-store".
    assert "no-store" in response.headers["Cache-Control"]
    assert "noindex" in response.headers["X-Robots-Tag"]
    assert "set-cookie" not in {k.lower() for k in response.headers.keys()}
    if path.startswith("/api/"):
        assert response.get_json() == {"error": {"code": "NOT_FOUND"}}
    else:
        assert response.mimetype == "text/plain"
        assert response.get_data(as_text=True) == "Not Found\n"


def test_a_signed_in_browser_session_changes_nothing(app, client, make_user):
    user = make_user("b4-web-session", profile_complete=True)
    with client.session_transaction() as session:
        session["_user_id"] = str(user.id)
        session["_fresh"] = True
    for path in ("/", "/coach", "/training", "/premium", "/edit-profile"):
        response = client.get(path)
        assert response.status_code in (302, 404), path
        if response.status_code == 302:
            assert path == "/"


def test_root_redirects_to_the_marketing_site(client):
    for method in ("get", "head"):
        response = getattr(client, method)("/")
        assert response.status_code == 302
        assert response.headers["Location"] == "https://www.axisaiapp.com/"
    assert client.post("/").status_code == 404


def test_health_and_static_are_kept(client):
    assert client.get("/health").status_code in (200, 503)
    assert client.get("/static/no-such-asset.js").status_code == 404  # served by static, not B4
    static = client.get("/static/no-such-asset.js")
    assert "X-Robots-Tag" not in static.headers


@pytest.mark.parametrize("method,path,expected", [
    ("get", "/api/v1/account/me", 401),
    ("post", "/api/v1/auth/login", 400),
    ("post", "/api/v1/auth/register", 400),
    ("post", "/api/v1/auth/password/forgot", 400),
    ("delete", "/api/v1/account", 401),
    ("get", "/api/v1/coach/history", 401),
])
def test_the_native_api_is_unchanged(client, method, path, expected):
    response = getattr(client, method)(path)
    assert response.status_code != 404 or expected == 404, (path, response.status_code)
    assert "X-Robots-Tag" not in response.headers


def test_unknown_native_paths_keep_their_own_handling(client):
    response = client.get("/api/v1/no-such-endpoint")
    assert response.status_code == 404
    assert "X-Robots-Tag" not in response.headers


def test_the_rule_is_pure_and_reopens_only_in_code(monkeypatch):
    assert retirement.LEGACY_WEB_AVAILABLE is False
    assert retirement.retired("coach.coach_page", "coach", "/coach")
    assert not retirement.retired("mobile_api.coach_history", "mobile_api", "/api/v1/coach/history")
    assert not retirement.retired("health", None, "/health")
    assert not retirement.retired(None, None, "/api/v1/unknown")
    assert retirement.retired(None, None, "/unknown")
    monkeypatch.setattr(retirement, "LEGACY_WEB_AVAILABLE", True)
    assert not retirement.retired("coach.coach_page", "coach", "/coach")


def test_every_registered_web_endpoint_is_covered(app):
    """Any route added later outside the kept set is retired by construction."""
    for rule in app.url_map.iter_rules():
        blueprint = rule.endpoint.rpartition(".")[0] or None
        kept = blueprint in retirement.KEPT_BLUEPRINTS or rule.endpoint in retirement.KEPT_ENDPOINTS
        assert retirement.retired(rule.endpoint, blueprint, rule.rule) is (not kept), rule.rule
        if kept and blueprint == "mobile_api":
            assert rule.rule.startswith("/api/v1/"), rule.rule
