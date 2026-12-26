"""What a refused food choice answers: which groups need more foods.

    python -m pytest tests/test_nutrition_food_choice_hint.py -q

No provider. Shipped builds read ``code`` and ``retryable`` only, so the rest
of the answer has to stay what it was before the two fields existed.
"""
import json
from dataclasses import replace
from itertools import combinations

import pytest

from app.extensions import db
from app.models import AiAllowanceBucket, AiUsageReservation, User
from app.services import ai
from app.services import nutrition_plan_calculation as calculation
from app.services import nutrition_plan_generation as generation
from app.services.ai_allowances import launch_policy
from app.services.nutrition_native import plan

from nutrition_plan_support import model_answer
from nutrition_pr7_support import (  # noqa: F401  (pytest fixtures)
    bearer, native, no_provider, set_target,
)
from test_premium_allowance_execution import ready  # noqa: F401
from test_d1_launch_integration import contracts  # noqa: F401

GENERATE = "/api/v1/nutrition/plan/generate"
GROUPS = plan._catalogue_groups()
FOODS = {name: calculation.table_food(row, name)
         for name, row in generation.catalogue_rows().items()}


def choice(proteins, carbs, fats=("Zeytinyağı",)):
    return {"proteins": list(proteins), "carbs": list(carbs), "fats": list(fats)}


ONE_PROTEIN = choice(["Tavuk Göğsü"], ["Muz", "Elma"], ["Avokado"])
ONE_CARB = choice(["Tavuk Göğsü", "Ton Balığı"], ["Elma"], ["Avokado"])
TWO_CARBS = choice(["Yumurta"], ["Muz"], ["Avokado"])
THREE = choice(["Yumurta"], ["Tatlı Patates"], ["Avokado"])
BOTH = choice(["Yoğurt"], ["Elma"], ["Badem"])
ALL_CARBS = choice(["Yoğurt"], GROUPS["carbs"], ["Avokado"])
ENOUGH = choice(["Tavuk Göğsü", "Yumurta"], ["Pirinç", "Yulaf Ezmesi"])

# What every build up to now receives when no plan can be made.
KNOWN = {"code": "NUTRITION_PLAN_GENERATION_FAILED",
         "message": "Plan generation is temporarily unavailable.",
         "retryable": True}


def names(request):
    return [*request["proteins"], *request["carbs"], *request["fats"]]


def missing(request, target, gender="male"):
    """What the foods lack for this target; ``None`` when they are enough."""
    limits = calculation.day_range(target, gender)
    foods = [FOODS[name] for name in names(request)]
    if calculation.reachable(foods, limits):
        return None
    return limits.low - sum(map(calculation.most_energy, foods))


def always_enough(request, extra, target):
    """Whether every way to add ``extra`` makes the range reachable."""
    limits = calculation.day_range(target, "male")
    chosen = [FOODS[name] for name in names(request)]
    left = {group: [FOODS[name] for name in GROUPS[group] if name not in request[group]]
            for group in ("proteins", "carbs")}
    return all(calculation.reachable([*chosen, *proteins, *carbs], limits)
               for proteins in combinations(left["proteins"], extra.get("proteins", 0))
               for carbs in combinations(left["carbs"], extra.get("carbs", 0)))


@pytest.fixture
def ask(app, native, bearer, make_user, synthetic_ai_layer, monkeypatch, no_provider):  # noqa: F811
    """One user; returns ``(response, prompts sent to the model)`` per request."""
    prompts = []

    def model(messages, **_kwargs):
        prompts.append(messages[0]["content"])
        return model_answer(prompts[-1])

    monkeypatch.setattr(ai, "_heavy_chat", model)
    user = make_user("hint")
    headers = bearer(user)

    def send(body, target):
        set_target(user.id, target)
        prompts.clear()
        return native.post(GENERATE, headers=headers, json=body), list(prompts)
    return send


# ── what the answer names ─────────────────────────────────────────────────


@pytest.mark.parametrize("body, target, add_foods", [
    pytest.param(ONE_PROTEIN, 2480, {"proteins": 1}, id="proteins"),
    pytest.param(ONE_CARB, 2480, {"carbs": 1}, id="carbs"),
    pytest.param(TWO_CARBS, 2480, {"carbs": 2}, id="two-of-one-group"),
    pytest.param(BOTH, 2480, {"proteins": 1, "carbs": 1}, id="both"),
    pytest.param(THREE, 3200, {"proteins": 1, "carbs": 2}, id="both-uneven"),
    pytest.param(BOTH, 4500, None, id="more-than-three-foods"),
])
def test_a_refused_choice_names_each_group_that_needs_more(ask, body, target, add_foods):
    response, prompts = ask(body, target)
    error = response.get_json()["error"]
    assert error["reason"] == "food_choice_too_small"
    assert error.get("add_foods") == add_foods and ("add_foods" in error) == bool(add_foods)
    assert prompts == []


def test_adding_what_was_named_makes_plans_possible(ask):
    response, _ = ask(BOTH, 2480)
    assert response.get_json()["error"]["add_foods"] == {"proteins": 1, "carbs": 1}
    # The weakest protein and carb that are left; any other pick brings more.
    more = choice(["Yoğurt", "Ton Balığı"], ["Elma", "Muz"], ["Badem"])
    response, prompts = ask(more, 2480)
    assert response.status_code == 200 and len(prompts) == 1


def test_a_complete_choice_has_plans_and_no_error(ask):
    response, prompts = ask(ENOUGH, 2480)
    body = response.get_json()
    assert response.status_code == 200 and len(prompts) == 1
    assert set(body) == {"contract_version", "target", "food_rating", "proposals"}


def test_a_typed_in_food_is_never_refused_for_its_size(ask):
    response, prompts = ask({**BOTH, "custom_foods": ["Ev yapımı börek"]}, 4500)
    assert prompts and "reason" not in response.get_json().get("error", {})


# ── the rule ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("shape", [(1, 1, 1), (2, 1, 1), (1, 2, 1), (1, 1, 2)])
def test_the_named_foods_are_enough_whichever_are_picked(shape):
    """Every refused choice of the shape; the smallest sums decide."""
    weakest = {group: sorted(GROUPS[group],
                             key=lambda name: calculation.most_energy(FOODS[name]))
               for group in ("proteins", "carbs")}
    refused = 0
    for target in (2000, 2480, 3200, 3800):
        limits = calculation.day_range(target, "male")
        for proteins in combinations(GROUPS["proteins"], shape[0]):
            for carbs in combinations(GROUPS["carbs"], shape[1]):
                for fats in combinations(GROUPS["fats"], shape[2]):
                    request = choice(proteins, carbs, fats)
                    gap = missing(request, target)
                    if gap is None:
                        continue
                    refused += 1
                    extra = plan.foods_to_add(request, gap)
                    assert extra and set(extra) <= {"proteins", "carbs"}
                    assert all(type(n) is int and n >= 1 for n in extra.values())
                    assert sum(extra.values()) <= 3
                    picked = [name for group, n in extra.items() for name in
                              [w for w in weakest[group] if w not in request[group]][:n]]
                    assert calculation.reachable(
                        [FOODS[name] for name in names(request) + picked], limits)
    assert refused > 100


@pytest.mark.parametrize("body, target", [
    (ONE_PROTEIN, 2480), (ONE_CARB, 2480), (TWO_CARBS, 2480), (BOTH, 2480),
    (THREE, 3200)])
def test_no_smaller_addition_would_always_be_enough(body, target):
    extra = plan.foods_to_add(body, missing(body, target))
    assert always_enough(body, extra, target)
    fewer = sum(extra.values()) - 1
    for proteins in range(fewer + 1):
        assert not always_enough(
            body, {"proteins": proteins, "carbs": fewer - proteins}, target)


def test_a_tie_goes_to_carbs():
    assert plan.foods_to_add(choice(["Yoğurt"], ["Elma"]), 1.0) == {"carbs": 1}


def test_never_more_than_the_picker_still_allows():
    full = choice(GROUPS["proteins"][:10], ["Elma"])
    assert plan.foods_to_add(full, 1.0) == {"carbs": 1}
    assert plan.foods_to_add(choice(GROUPS["proteins"][:10], GROUPS["carbs"]), 1.0) is None
    assert plan.foods_to_add(ALL_CARBS, 1.0) == {"proteins": 1}


# ── shipped builds ────────────────────────────────────────────────────────


@pytest.mark.parametrize("body, target", [
    (ONE_PROTEIN, 2480), (ONE_CARB, 2480), (BOTH, 2480), (BOTH, 4500)])
def test_without_the_two_fields_the_answer_is_the_known_failure(
        ask, monkeypatch, body, target):
    refused, _ = ask(body, target)
    calls = []
    monkeypatch.setattr(ai, "_heavy_chat", lambda **_kwargs: calls.append(1) or "no plan")
    ordinary, _ = ask(ENOUGH, 2480)
    assert len(calls) == 2
    answers = []
    for response in (refused, ordinary):
        error = dict(response.get_json()["error"])
        assert error.pop("request_id")
        answers.append(error)
    refusal, failure = answers
    assert refusal.pop("reason") and (refusal.pop("add_foods", None) or target == 4500)
    # No other failure carries a new field.
    assert refusal == failure == KNOWN
    assert refused.status_code == ordinary.status_code == 503
    assert set(refused.get_json()) == set(ordinary.get_json()) == {"error"}
    assert refused.mimetype == ordinary.mimetype == "application/json"
    assert set(refused.headers.keys()) == set(ordinary.headers.keys())
    assert "Retry-After" not in refused.headers
    assert int(refused.headers["Content-Length"]) == len(refused.get_data())


@pytest.mark.parametrize("group", ["proteins", "carbs", "fats"])
def test_an_empty_group_stays_an_invalid_request(ask, group):
    response, prompts = ask({**ENOUGH, group: []}, 2480)
    error = response.get_json()["error"]
    assert (response.status_code, error["code"], error["retryable"]) == (
        400, "INVALID_PLAN_GENERATION_REQUEST", False)
    assert set(error) == {"code", "message", "retryable", "request_id"} and prompts == []


def test_the_allowance_record_is_handled_as_before(
        app, native, bearer, synthetic_ai_layer, ready, monkeypatch):  # noqa: F811
    app.config["AI_ALLOWANCE_POLICY"] = replace(
        launch_policy.LAUNCH_V1_POLICY, version="synthetic-native-hint")
    user = db.session.get(User, ready)
    set_target(ready, 2480)
    monkeypatch.setattr(ai, "_heavy_chat", lambda **_kwargs: pytest.fail("provider"))
    headers = bearer(user, **{"Idempotency-Key": "native-nutrition-hint-key"})
    first = native.post(GENERATE, json=BOTH, headers=headers)
    assert first.get_json()["error"]["add_foods"] == {"proteins": 1, "carbs": 1}
    row = AiUsageReservation.query.one()
    assert (row.state, row.physical_attempts) == ("RELEASED", 0)
    bucket = AiAllowanceBucket.query.one()
    assert (bucket.used, bucket.reserved) == (0, 0)
    # The same request number stays closed, with these foods and with others.
    for body, code in ((BOTH, "AI_ALLOWANCE_RESERVATION_CONFLICT"),
                       (ENOUGH, "AI_ALLOWANCE_IDEMPOTENCY_CONFLICT")):
        again = native.post(GENERATE, json=body, headers=headers)
        error = again.get_json()["error"]
        assert (again.status_code, error["code"]) == (409, code) and "reason" not in error
    assert AiUsageReservation.query.count() == 1


def test_the_new_fields_hold_no_food_and_no_number_of_the_user(ask):
    error = json.loads(ask(BOTH, 2480)[0].get_data())["error"]
    assert set(error) == {*KNOWN, "request_id", "reason", "add_foods"}
    text = json.dumps([error["reason"], error["add_foods"]], ensure_ascii=False)
    assert "2480" not in text and not any(name in text for name in FOODS)
