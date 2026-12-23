"""Daily macro targets in the nutrition day view (founder Option A, 2026-12-23).

The app's protein, carbohydrate and fat rings read ``macro_targets``. These
tests pin that it is the canonical split, that every ring state is expressible,
and that nothing else in the contract moved.
"""
import json

import pytest

from app.extensions import db
from app.models import MealLog, UserSession
from app.services import context_builder, nutrition_day_view as dv
from app.services.nutrition_targets import derive_daily_macro_targets
from app.timeutil import app_today

from nutrition_pr7_support import (  # noqa: F401  (pytest fixtures)
    StatementCounter, bearer, native, no_provider, quoted, set_target,
)
from test_adaptive_coach_foundation_b1 import coach_read_scope  # noqa: F401

DAY_VIEW = "/api/v1/nutrition/day-view"
MACROS = ("protein", "carbs", "fat")


@pytest.fixture
def owner(make_user, bearer):  # noqa: F811
    user = make_user("macro-rings")
    set_target(user.id, 2100)
    return user.id, bearer(user)


def read(native, headers):  # noqa: F811
    response = native.get(DAY_VIEW, headers=headers)
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def eat(user_id, protein, carbs, fat, kcal=500):
    db.session.add(MealLog(
        user_id=user_id, ogun="Öğle", yemekler="Meal", kalori=kcal, protein=protein,
        karb=carbs, yag=fat, tarih=app_today().isoformat()))
    db.session.commit()


@pytest.mark.parametrize("kcal,goal", [
    (2100, "kas kazanma"), (1800, "kilo verme"), (1999.5, None), (1, "kas kazanma")])
def test_targets_are_the_canonical_split_unrounded(native, make_user, bearer, kcal, goal):  # noqa: F811
    user = make_user("macro-canonical")
    set_target(user.id, kcal, goal=goal)
    body = read(native, bearer(user))
    canonical = derive_daily_macro_targets(kcal, goal)
    assert body["macro_targets"] == {
        "protein": canonical.protein, "carbs": canonical.carbs, "fat": canonical.fat, "unit": "g"}
    assert body["target"] == {"state": "available", "value": float(kcal), "unit": "kcal"}
    assert all(body["macro_targets"][key] > 0 for key in MACROS)


@pytest.mark.parametrize("share", [0, 0.5, 1, 1.5], ids=["zero", "partial", "full", "exceeded"])
def test_every_progress_state_is_expressible_and_never_clamped(native, owner, share):  # noqa: F811
    user_id, headers = owner
    targets = read(native, headers)["macro_targets"]
    if share:
        eat(user_id, *(targets[key] * share for key in MACROS))
    body = read(native, headers)
    assert body["macro_targets"] == targets  # eating never moves a target
    assert body["intake"]["state"] == ("available" if share else "empty")
    for key in MACROS:
        assert body["intake"]["totals"][key] / targets[key] == pytest.approx(share)


@pytest.mark.parametrize("stored,state", [
    (None, "empty"), (0, "empty"), (-5, "empty")])
def test_without_a_configured_target_there_is_no_macro_target(
        native, make_user, bearer, stored, state):  # noqa: F811
    user = make_user("macro-missing")
    db.session.add(UserSession(user_id=user.id, target_calories=stored))
    db.session.commit()
    eat(user.id, 30, 40, 10)
    body = read(native, bearer(user))
    assert body["target"] == {"state": state, "value": None, "unit": "kcal"}
    assert "macro_targets" in body and body["macro_targets"] is None
    assert body["intake"]["totals"]["protein"] == 30.0  # the meal still shows


@pytest.mark.parametrize("fault,state", [
    (lambda *_a: (_ for _ in ()).throw(RuntimeError("read failed")), "unavailable"),
    (lambda *_a: dv.TargetSection(dv.INVALID), "invalid")])
def test_a_failed_or_unusable_target_read_is_unknown_not_zero(
        native, owner, monkeypatch, fault, state):  # noqa: F811
    _, headers = owner
    monkeypatch.setattr(dv, "_read_target", fault)
    body = read(native, headers)
    assert body["target"]["state"] == state and body["macro_targets"] is None


def test_an_unknown_intake_keeps_the_targets(native, owner, monkeypatch):  # noqa: F811
    _, headers = owner
    monkeypatch.setattr(dv, "_read_intake", lambda *_a: dv.IntakeSection(dv.UNAVAILABLE))
    body = read(native, headers)
    assert body["intake"] == {"state": "unavailable", "totals": None, "meal_count": None}
    assert body["macro_targets"]["protein"] > 0


def test_logging_through_the_app_route_refreshes_progress(native, owner):  # noqa: F811
    _, headers = owner
    before = read(native, headers)
    for number, kind in enumerate(("manual", "manual_entered"), start=1):
        logged = native.post(
            "/api/v1/nutrition/logs",
            headers={**headers, "Idempotency-Key": f"macro-ring-key-{number}"},
            json={"kind": kind, "description": f"Meal {number}", "slot": "ogle", "nutrition": {
                "energy_kcal": 400, "protein_g": 30, "carbohydrate_g": 40, "fat_g": 12}})
        assert logged.status_code == 201, logged.get_data(as_text=True)
        body = read(native, headers)
        assert body["intake"]["totals"] == {
            "calories": 400.0 * number, "protein": 30.0 * number, "carbs": 40.0 * number,
            "fat": 12.0 * number}
        assert body["macro_targets"] == before["macro_targets"]
    meal = logged.get_json()["meal"]
    gone = native.delete(f"/api/v1/nutrition/logs/{meal['id']}",
                         headers={**headers, "If-Match": quoted(meal["revision"])})
    assert gone.status_code in (200, 204)
    assert read(native, headers)["intake"]["totals"]["protein"] == 30.0


def test_a_changed_calorie_target_moves_the_macros_with_it(native, owner):  # noqa: F811
    user_id, headers = owner
    first = read(native, headers)["macro_targets"]
    set_target(user_id, 4200)
    second = read(native, headers)["macro_targets"]
    assert all(second[key] == pytest.approx(first[key] * 2) for key in MACROS)


def test_the_rest_of_the_contract_is_unchanged(app, owner):
    """An older app reads its named members; removing the new one is the old body."""
    user_id, _ = owner
    eat(user_id, 30, 40, 10)
    with StatementCounter() as counter:
        view = dv.build_nutrition_day_view(user_id)
    assert sum(s.lstrip().upper().startswith("SELECT") for s in counter.statements) == 4
    body = dv.nutrition_day_view_payload(view)
    body.pop("macro_targets")
    assert set(body) == {"contract_version", "day", "target", "intake", "hydration", "plan",
                         "next_action"}
    assert body["contract_version"] == 1
    assert body["target"] == {"state": "available", "value": 2100.0, "unit": "kcal"}


def test_coach_context_does_not_gain_macro_targets(owner, coach_read_scope):  # noqa: F811
    user_id, _ = owner
    with coach_read_scope(user_id):
        context = context_builder.fetch_coach_context(user_id, "Bugün ne yedim?", "tr")
    line = context.split("[TODAY'S NUTRITION TARGET AND HYDRATION]\n")[1].splitlines()[0]
    assert set(json.loads(line)["target"]) == {"status", "calories"}
