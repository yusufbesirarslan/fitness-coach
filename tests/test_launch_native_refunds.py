"""Actual native Training terminal receipts, using synthetic SDK results."""
from dataclasses import replace
import json

import pytest

from app.services.ai_allowances import launch_policy
from app.extensions import db
from app.models import AiAllowanceBucket, AiUsageReservation, User
from app.services import ai
from app.services.ai_allowances import execution as meter
from physical_budget_support import before_attempt
from nutrition_plan_support import model_answer
from nutrition_pr7_support import native, bearer, set_target
from test_premium_allowance_execution import ready
from test_d1_launch_integration import contracts
from tests.test_mobile_training_allowance import (
    CANONICAL, POST_PATH, as_mobile, mobile_user, metered, provider, _ledger,
)


@pytest.mark.usefixtures("synthetic_ai_layer")
@pytest.mark.parametrize("mode", ["unavailable", "invalid"])
def test_native_training_terminal_failure_refunds_and_replays_without_provider(
        app, client, mobile_user, as_mobile, metered, provider, mode):
    app.config["AI_ALLOWANCE_POLICY"] = replace(launch_policy.LAUNCH_V1_POLICY,
        version="synthetic-native-refund")
    provider.mode = mode
    headers = as_mobile(mobile_user, "launch-native-failed-key")
    first = client.post(POST_PATH, json=CANONICAL, headers=headers)
    assert first.status_code in (422, 503)
    assert provider.calls == 1
    state = _ledger(mobile_user.id)
    assert state.bucket[1:3] == (0, 0)
    assert state.holds[0][0] == "RELEASED"
    assert state.holds[0][2:] == ("UNKNOWN", None)
    again = client.post(POST_PATH, json=CANONICAL, headers=headers)
    assert again.status_code == first.status_code
    assert provider.calls == 1
    assert _ledger(mobile_user.id).bucket[1:3] == (0, 0)


@pytest.mark.parametrize("options", [[], {"wrong": "shape"}, [{"invalid": True}]])
def test_native_nutrition_rejects_unusable_options_and_refunds(
        app, native, bearer, synthetic_ai_layer, ready, monkeypatch, options):
    app.config["AI_ALLOWANCE_POLICY"] = replace(launch_policy.LAUNCH_V1_POLICY,
        version="synthetic-native-refund")
    user = db.session.get(User, ready)
    set_target(ready)
    calls = []

    def generate(**kwargs):
        before_attempt(ready, "nutrition_plan")
        calls.append(True)
        return json.dumps({"plans": options})

    monkeypatch.setattr(ai, "_heavy_chat", generate)
    headers = bearer(user, **{"Idempotency-Key": "native-nutrition-unusable-key"})
    command = {"proteins": ["Tavuk Göğsü"], "carbs": ["Pirinç"], "fats": ["Zeytinyağı"]}
    response = native.post("/api/v1/nutrition/plan/generate", json=command, headers=headers)
    assert response.status_code == 503
    row = AiUsageReservation.query.one()
    assert (row.state, row.physical_attempts, row.billing_evidence) == ("RELEASED", 2, "UNKNOWN")
    assert (AiAllowanceBucket.query.one().used, AiAllowanceBucket.query.one().reserved) == (0, 0)
    assert native.post("/api/v1/nutrition/plan/generate", json=command, headers=headers).status_code == 409
    assert len(calls) == 2  # one answer and one bounded second try, then never again


def test_native_nutrition_foods_that_cannot_reach_the_target_use_nothing(
        app, native, bearer, synthetic_ai_layer, ready, monkeypatch):
    app.config["AI_ALLOWANCE_POLICY"] = replace(launch_policy.LAUNCH_V1_POLICY,
        version="synthetic-native-unreachable")
    user = db.session.get(User, ready)
    set_target(ready, 3200)
    calls = []
    monkeypatch.setattr(ai, "_heavy_chat", lambda *args, **kwargs: calls.append(True))
    few = {"proteins": ["Yoğurt"], "carbs": ["Elma"], "fats": ["Badem"]}
    for key in ("native-nutrition-few-foods-1", "native-nutrition-few-foods-2",
                "native-nutrition-few-foods-3"):
        response = native.post("/api/v1/nutrition/plan/generate", json=few,
                               headers=bearer(user, **{"Idempotency-Key": key}))
        assert response.status_code == 503
        assert response.get_json()["error"]["code"] == "NUTRITION_PLAN_GENERATION_FAILED"
    assert calls == []
    rows = AiUsageReservation.query.all()
    assert [(row.state, row.physical_attempts) for row in rows] == [("RELEASED", 0)] * 3
    bucket = AiAllowanceBucket.query.one()
    assert (bucket.used, bucket.reserved) == (0, 0)


@pytest.mark.parametrize("answers, attempts", [(["good"], 1), (["bad", "good"], 2)])
def test_native_nutrition_success_uses_the_allowance_exactly_once(
        app, native, bearer, synthetic_ai_layer, ready, monkeypatch, answers, attempts):
    app.config["AI_ALLOWANCE_POLICY"] = replace(launch_policy.LAUNCH_V1_POLICY,
        version="synthetic-native-success")
    user = db.session.get(User, ready)
    set_target(ready)
    turn = iter(answers)

    def generate(messages, **kwargs):
        before_attempt(ready, "nutrition_plan")
        return model_answer(messages[0]["content"]) if next(turn) == "good" else "no plan"

    monkeypatch.setattr(ai, "_heavy_chat", generate)
    headers = bearer(user, **{"Idempotency-Key": "native-nutrition-success-key"})
    command = {"proteins": ["Tavuk Göğsü"], "carbs": ["Pirinç"], "fats": ["Zeytinyağı"]}
    response = native.post("/api/v1/nutrition/plan/generate", json=command, headers=headers)
    assert response.status_code == 200, response.get_data(as_text=True)
    row = AiUsageReservation.query.one()
    assert (row.state, row.physical_attempts) == ("COMMITTED", attempts)
    assert (AiAllowanceBucket.query.one().used, AiAllowanceBucket.query.one().reserved) == (1, 0)
