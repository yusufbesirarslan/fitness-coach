"""P1 (founder 2026-12-23): editing a verified AI plan never admits provider data.

The real Coach edit, Confirm and Undo run here with only the model's reply
faked, and with every FatSecret, provider-snapshot and food-cache function set
to fail if touched.
"""
import json
import secrets

import pytest
from flask import current_app

from app.extensions import db
from app.models import MealLog, NutritionPlan
from app.models import NutritionPlanMutationRecord as Record
from app.services import ai_nutrition, fatsecret, foodcache, provider_food_snapshot
from app.services.coach_nutrition_diary import nutrition_diary
from app.services.coach_plan_tools import nutrition
from app.services.nutrition_native import plan as native_plan
from app.services.nutrition_native import tokens
from app.services.nutrition_plan_mutation import estimation, service
from app.timeutil import app_today
from tests.test_adaptive_coach_c2_nutrition import (  # noqa: F401  (fixtures)
    DOCUMENT, Turn, _answer, _pre_capability_suite, _stage, alice, bearer, bob, c2,
    mobile, no_real_provider,
)

# Bound at import: the shared ``c2`` rig replaces the estimator with a fake.
_REAL_ESTIMATE = estimation.estimate_meal
_REPLY = {"Chicken - 100 g": {"calories": 165, "protein": 31, "carbs": 0, "fat": 4},
          "Bread - 60 g": {"calories": 160, "protein": 5, "carbs": 30, "fat": 2}}


@pytest.fixture
def provider_tripwire(monkeypatch):
    touched, armed = [], 0
    for module in (fatsecret, foodcache, provider_food_snapshot):
        for name, value in list(vars(module).items()):
            if (not callable(value) or isinstance(value, type)
                    or getattr(value, "__module__", None) != module.__name__):
                continue

            def trap(*_args, _name=f"{module.__name__}.{name}", **_kwargs):
                touched.append(_name)
                raise AssertionError(f"provider or cache touched: {_name}")
            monkeypatch.setattr(module, name, trap)
            if getattr(ai_nutrition, name, None) is value:
                monkeypatch.setattr(ai_nutrition, name, trap)
            armed += 1
    assert armed > 10  # the traps are real, not an empty scan
    return touched


@pytest.fixture
def model(monkeypatch):
    prompts = []

    def reply(messages, system_prompt=None, **_kwargs):
        prompts.append(messages[0]["content"])
        return json.dumps(_REPLY)
    monkeypatch.setattr(ai_nutrition, "_heavy_chat", reply)
    return prompts


def _row(owner):
    db.session.expire_all()
    return NutritionPlan.query.filter_by(user_id=owner).one()


def _verified(owner):
    return tokens.is_ai_plan_lineage(
        current_app.config["SECRET_KEY"], owner, _row(owner).lineage_id)


def _log_breakfast(owner, key):
    secret, row = current_app.config["SECRET_KEY"], _row(owner)
    revision = native_plan.plan_revision(secret, row)
    meal = native_plan.planned_meal_id(secret, owner, row.id, "kahvalti")
    db.session.rollback()
    native_plan.log_planned_meal(owner, secret, revision, meal, key)
    return MealLog.query.filter_by(user_id=owner, idempotency_key=key).one()


@pytest.mark.parametrize("origin", ["verified", "legacy", "no_lineage"])
def test_real_edit_confirm_and_undo_neither_grant_nor_lose_the_proof(
        c2, alice, bearer, mobile, monkeypatch, provider_tripwire, model, origin):  # noqa: F811
    owner = c2["owner"]
    row = _row(owner)
    # A realistic day: the edited total stays above the app's daily minimum.
    before = dict(DOCUMENT, aksam=dict(DOCUMENT["aksam"], kalori=1400), toplam_kalori=1800)
    row.plan_data = json.dumps(before)
    row.lineage_id = {
        "verified": tokens.issue_ai_plan_lineage(current_app.config["SECRET_KEY"], owner),
        "legacy": secrets.token_urlsafe(32), "no_lineage": None}[origin]
    db.session.commit()
    verified = origin == "verified"
    monkeypatch.setattr(service.estimation, "estimate_meal", _REAL_ESTIMATE)

    proposal = _stage(c2)
    assert _answer(mobile, bearer(alice), proposal).status_code == 200
    document = json.loads(_row(owner).plan_data)
    # The whole edited meal is the model's; the other meal is untouched.
    assert document["kahvalti"]["yemekler"] == ["Chicken - 100 g", "Bread - 60 g"]
    assert [document["kahvalti"][key] for key in ("kalori", "protein", "karb", "yag")] == [
        325, 36, 30, 6]
    assert document["aksam"] == before["aksam"]
    record = Record.query.filter_by(user_id=owner).one()
    assert record.nutrient_source == "independent_whole_meal_estimate"
    assert _verified(owner) is verified

    edited = _log_breakfast(owner, "p1-edited-meal-1")
    assert edited.provider_items == (MealLog.plan_estimate_items() if verified else None)
    day = nutrition_diary(owner, app_today())
    if verified:
        assert day["logged_totals"]["calories"] == 325.0 and day["totals_estimated"] is True
    else:
        assert day["status"] == "unavailable" and day["entries"] == []
    db.session.rollback()

    with Turn(c2, "undo my last nutrition change") as turn:
        result, _ = turn.call(nutrition.UNDO_TOOL, {})
    assert result["status"] == "applied"
    assert json.loads(_row(owner).plan_data) == before
    assert _verified(owner) is verified
    assert len(model) == 1 and provider_tripwire == []


@pytest.mark.parametrize("item", [
    "Yogurt 97 kcal - 100 g", "Yogurt 97 - 100 g", "Yogurt - 100 g 97 kcal", "Yogurt"])
def test_numbers_cannot_ride_in_a_new_items_text(item):
    with pytest.raises(estimation.EditError):
        estimation.validate_quantity(item)
