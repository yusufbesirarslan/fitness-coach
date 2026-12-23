"""Release 1.2.0 (B5): no purchase surface while subscriptions are switched off.

1. The three Bearer subscription routes answer 404 before authentication, the
   limiter or any work while ``APPLE_SUBSCRIPTIONS_ENABLED`` is off; the Apple
   notification intake already did (its own flag).
2. No premium-scope allowance refusal or view can reach a client while it is
   off, even for an account holding a stored ACTIVE Apple row or the legacy
   ``is_premium`` column: with no Premium source the tier is decided FREE and
   the scope is Starter (or the LAUNCH_FREE campaign), never PREMIUM.
"""
from types import SimpleNamespace as NS

import pytest

from ai_allowance_support import enable_ledger, enable_subscriptions, fixture_policy, premium_row
from app.extensions import db
from app.models import AppleSubscription, User
from app.services import ai_allowances as A
from app.services import mobile_auth
from app.services import subscriptions as s

PATH = "/api/v1/subscription/"
ROUTES = [("purchase-context", "get"), ("entitlement", "get"), ("verify", "post"),
          ("apple-notifications", "post")]


@pytest.fixture
def bearer(app, make_user, monkeypatch):
    uid = make_user("b5-bearer", is_premium=True).id
    calls = []
    monkeypatch.setattr(mobile_auth, "authenticate_access", lambda token: calls.append(token) or NS(
        user=db.session.get(User, uid), family=None, claims={}))
    return uid, calls


@pytest.mark.parametrize("suffix,method", ROUTES)
def test_every_subscription_route_is_absent_while_off(app, client, bearer, monkeypatch, suffix, method):
    _, auth_calls = bearer

    def forbidden(*_args, **_kwargs):
        raise AssertionError("no subscription work while off")

    monkeypatch.setattr(s, "AppleAdapter", forbidden)
    monkeypatch.setattr(s, "purchase_context", forbidden)
    monkeypatch.setattr(s, "entitlement", forbidden)
    monkeypatch.setattr(s, "verify_purchase", forbidden)
    assert app.config.get("APPLE_SUBSCRIPTIONS_ENABLED") is not True
    for headers in ({}, {"Authorization": "Bearer fixture"}):
        response = getattr(client, method)(PATH + suffix, headers=headers, json={"transaction_id": "1"})
        assert response.status_code == 404, (suffix, response.status_code)
    assert auth_calls == []  # refused before authentication


@pytest.mark.parametrize("stored", ["active_row", "legacy_column"])
def test_no_premium_scope_while_subscriptions_are_off(app, make_user, monkeypatch, stored):
    owner = make_user(f"b5-{stored}", is_premium=True).id
    if stored == "active_row":
        enable_subscriptions(app, monkeypatch)
        premium_row(owner)
        app.config.update(APPLE_SUBSCRIPTIONS_ENABLED=False)
        assert db.session.query(AppleSubscription).filter_by(user_id=owner).count() == 1
    enable_ledger(app, policy=fixture_policy(premium=True))
    view = A.allowance_view(owner)
    assert view["subscription"] == {"state": "DISABLED", "entitlement": None}
    assert view["access"] != "PREMIUM"
    assert all(feature["scope"] != "PREMIUM" for feature in view["features"])
    held = A.reserve(owner, "coach", "b5-coach-1")
    assert held.scope != "PREMIUM"
    # Exhaustion and not-in-plan refusals carry a non-Premium scope too.
    for feature in ("coach", "training_generation", "nutrition_generation", "pump_check", "qr_menu"):
        for attempt in range(12):
            try:
                A.reserve(owner, feature, f"b5-{feature}-{attempt:02d}")
            except A.AllowanceError as error:
                assert error.details.get("scope") != "PREMIUM", (feature, error.code)
                break
