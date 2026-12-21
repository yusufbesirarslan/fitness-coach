"""MF-06 (founder 2026-12-21): goal and target weight agree in direction.

One canonical rule, `account_profile.require_target_direction`, applied by
every goal-setting writer (native `PUT /api/v1/account/profile`, web
`/setup` through `complete_onboarding`, web `/edit-profile`) and ONLY to a
newly configured goal/target pair:

* weight loss: target strictly below the current weight;
* muscle gain: target not below the current weight (equal allowed);
* first onboarding, a goal change, or a changed target is "newly configured";
* an unrelated update that resubmits the same goal and target (or omits the
  target) is never blocked by a legacy record that already disagrees;
* reaching or passing the target through weight tracking (weekly check-in)
  never invalidates the stored profile.

A refusal writes nothing and answers 422 PROFILE_INVALID_VALUE with
`field: target_weight_kg`, `reason: target_direction` (never the value).
"""
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import User, UserSession
from app.services import account_profile, mobile_auth
from app.services.account_profile import (
    GOAL_BUILD_MUSCLE, GOAL_LOSE_WEIGHT, REASON_TARGET_DIRECTION, TARGET_WEIGHT,
    ProfileRejected, require_target_direction, target_configuration_changed,
)

PATH = "/api/v1/account/profile"
BODY = {
    "weight_kg": 80, "height_cm": 180, "age": 30, "gender": "male",
    "goal": "lose_weight", "fitness_level": "beginner",
    "activity_level": "active",
}


@pytest.fixture
def principal(monkeypatch):
    current = {}

    def authenticate(raw):
        user = current["user"]
        return mobile_auth.MobilePrincipal(
            user, SimpleNamespace(id=1), {"sub": user.cognito_sub})

    monkeypatch.setattr(mobile_auth, "authenticate_access", authenticate)

    def as_user(user):
        current["user"] = user
        return {"Authorization": "Bearer opaque-mf06"}
    return as_user


def _fresh(user_id):
    db.session.expire_all()
    return db.session.get(User, user_id)


def _onboarded(raw_client, principal, make_user, name, **body):
    user = make_user(name)
    response = raw_client.put(PATH, json={**BODY, **body}, headers=principal(user))
    assert response.status_code == 200, response.get_json()
    return user


# -- the pure rule ------------------------------------------------------------

@pytest.mark.parametrize(("goal", "weight", "target", "ok"), [
    (GOAL_LOSE_WEIGHT, 80, 75, True),
    (GOAL_LOSE_WEIGHT, 80, 80, False),      # equal is not a loss target
    (GOAL_LOSE_WEIGHT, 80, 85, False),
    (GOAL_BUILD_MUSCLE, 80, 85, True),
    (GOAL_BUILD_MUSCLE, 80, 80, True),      # founder: equal allowed for gain
    (GOAL_BUILD_MUSCLE, 80, 79.99, False),
    (GOAL_LOSE_WEIGHT, 80, None, True),     # no target, nothing to check
    (GOAL_BUILD_MUSCLE, None, 70, True),    # no usable weight, nothing to check
])
def test_the_direction_rule(goal, weight, target, ok):
    if ok:
        require_target_direction(goal, weight, target)
    else:
        with pytest.raises(ProfileRejected) as raised:
            require_target_direction(goal, weight, target)
        assert (raised.value.field, raised.value.reason) == (
            TARGET_WEIGHT, REASON_TARGET_DIRECTION)
        assert str(target) not in str(raised.value)


@pytest.mark.parametrize(("kwargs", "changed"), [
    (dict(was_complete=False, stored_goal="kilo verme", stored_target=70.0,
          goal=GOAL_LOSE_WEIGHT, target_weight=None), True),
    (dict(was_complete=True, stored_goal="kilo verme", stored_target=70.0,
          goal=GOAL_BUILD_MUSCLE, target_weight=None), True),
    (dict(was_complete=True, stored_goal="kilo verme", stored_target=70.0,
          goal=GOAL_LOSE_WEIGHT, target_weight=72.0), True),
    (dict(was_complete=True, stored_goal="kilo verme", stored_target=70.0,
          goal=GOAL_LOSE_WEIGHT, target_weight=70.0), False),
    (dict(was_complete=True, stored_goal="kilo verme", stored_target=70.0,
          goal=GOAL_LOSE_WEIGHT, target_weight=None), False),
])
def test_what_counts_as_newly_configured(kwargs, changed):
    assert target_configuration_changed(**kwargs) is changed


# -- native PUT -----------------------------------------------------------------

@pytest.mark.parametrize(("goal", "target"), [
    ("lose_weight", 85), ("lose_weight", 80), ("build_muscle", 75)])
def test_a_contradictory_new_pair_is_refused_with_a_field_error_and_writes_nothing(
        raw_client, make_user, principal, goal, target):
    user = make_user("mf06-refuse")
    response = raw_client.put(PATH, json={**BODY, "goal": goal, "target_weight_kg": target},
                              headers=principal(user))
    assert response.status_code == 422
    error = response.get_json()["error"]
    assert (error["code"], error["retryable"]) == ("PROFILE_INVALID_VALUE", False)
    assert (error["field"], error["reason"]) == ("target_weight_kg", "target_direction")
    assert all(str(target) not in str(value)
               for key, value in error.items() if key != "request_id")
    fresh = _fresh(user.id)
    assert fresh.profile_complete is not True and fresh.target_weight is None
    assert UserSession.query.filter_by(user_id=user.id).count() == 0


@pytest.mark.parametrize(("goal", "target"), [
    ("lose_weight", 75), ("build_muscle", 85), ("build_muscle", 80)])
def test_a_consistent_pair_saves(raw_client, make_user, principal, goal, target):
    user = _onboarded(raw_client, principal, make_user, "mf06-ok",
                      goal=goal, target_weight_kg=target)
    assert _fresh(user.id).target_weight == target


def test_other_422s_also_name_their_field_and_reason(raw_client, make_user, principal):
    user = make_user("mf06-range")
    response = raw_client.put(PATH, json={**BODY, "weight_kg": 600}, headers=principal(user))
    error = response.get_json()["error"]
    assert response.status_code == 422
    assert (error["field"], error["reason"]) == ("weight_kg", "range")


def test_a_goal_change_checks_the_kept_target(raw_client, make_user, principal):
    user = _onboarded(raw_client, principal, make_user, "mf06-goal",
                      goal="lose_weight", target_weight_kg=70)
    # switching to muscle gain while the kept 70 kg target is below 80 kg
    response = raw_client.put(PATH, json={**BODY, "goal": "build_muscle"},
                              headers=principal(user))
    assert response.status_code == 422
    assert response.get_json()["error"]["reason"] == "target_direction"
    fresh = _fresh(user.id)
    assert (fresh.goal, fresh.target_weight) == ("kilo verme", 70.0)


def test_an_unrelated_update_of_a_legacy_contradictory_record_still_saves(
        raw_client, make_user, principal):
    user = _onboarded(raw_client, principal, make_user, "mf06-legacy",
                      goal="lose_weight", target_weight_kg=70)
    legacy = _fresh(user.id)
    legacy.target_weight = 90.0          # a pre-MF-06 contradictory record
    db.session.commit()
    headers = principal(_fresh(user.id))
    for body in ({**BODY, "fitness_level": "advanced"},                   # target omitted
                 {**BODY, "fitness_level": "advanced", "target_weight_kg": 90.0}):  # resubmitted
        response = raw_client.put(PATH, json=body, headers=headers)
        assert response.status_code == 200, response.get_json()
    fresh = _fresh(user.id)
    assert (fresh.fitness_level, fresh.target_weight) == ("advanced", 90.0)   # never migrated


def test_passing_the_target_by_weight_tracking_never_invalidates_the_profile(
        raw_client, make_user, principal):
    user = _onboarded(raw_client, principal, make_user, "mf06-track",
                      goal="lose_weight", target_weight_kg=75)
    headers = principal(user)
    # the user has now weighed in below the target; resubmitting the profile
    # with that weight and the SAME target is tracking, not reconfiguration
    response = raw_client.put(PATH, json={**BODY, "weight_kg": 73, "target_weight_kg": 75},
                              headers=headers)
    assert response.status_code == 200, response.get_json()
    assert (_fresh(user.id).weight, _fresh(user.id).target_weight) == (73.0, 75.0)
    # the weekly check-in writer never consults the rule
    from app.services.weekly_checkin import service as checkin_service
    import inspect
    assert "require_target_direction" not in inspect.getsource(checkin_service)


# -- legacy web /edit-profile -------------------------------------------------------

def test_web_edit_profile_uses_the_same_rule_before_any_side_effect(client, auth_user):
    auth_user.weight, auth_user.goal, auth_user.goal_type = 80.0, "kilo verme", "loss"
    auth_user.profile_complete = True
    db.session.commit()
    refused = client.post("/edit-profile", json={"full_name": "X", "target_weight": "85"})
    assert refused.status_code == 400
    assert _fresh(auth_user.id).target_weight is None
    assert _fresh(auth_user.id).full_name != "X"
    refused = client.post("/edit-profile", json={"goal": "kas kazanma", "target_weight": "70"})
    assert refused.status_code == 400
    assert _fresh(auth_user.id).goal == "kilo verme"
    ok = client.post("/edit-profile", json={"goal": "kas kazanma", "target_weight": "80"})
    assert ok.status_code == 200
    assert (_fresh(auth_user.id).goal, _fresh(auth_user.id).target_weight) == ("kas kazanma", 80.0)


def test_web_edit_profile_unrelated_edit_of_a_legacy_record_saves(client, auth_user):
    auth_user.weight, auth_user.goal, auth_user.goal_type = 80.0, "kilo verme", "loss"
    auth_user.target_weight, auth_user.profile_complete = 95.0, True
    db.session.commit()
    ok = client.post("/edit-profile", json={"full_name": "Renamed"})
    assert ok.status_code == 200
    assert _fresh(auth_user.id).target_weight == 95.0
    cleared = client.post("/edit-profile", json={"target_weight": ""})
    assert cleared.status_code == 200 and _fresh(auth_user.id).target_weight is None
