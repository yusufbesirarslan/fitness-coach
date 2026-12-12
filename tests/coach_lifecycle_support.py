"""Composed native harness for Coach lifecycle-context tests (#547 F-RBR-01/02).

The real native routes (``/api/v1/coach/messages``, ``/coach/plan-confirmation``),
the real Coach pipeline, the real Bedrock tool loop, the real plan tools,
proposal store, confirmation executor, context builder and reply guard run.
Only these are synthetic:

* the provider: ``ai_coach.bedrock_client`` is a scripted client that records
  every ``messages.create`` request exactly as the server built it
  (deterministic provider-input capture; no network, no SDK);
* D1 operation fences and Coach capability capture (``synthetic_ai_layer`` /
  ``allow_capability_authority``) -- real grant, revoke and lock semantics
  are qualified by the PostgreSQL module;
* the replay authority (cutoff generation + currently granted capabilities),
  set explicitly per test;
* the Nutrition estimator (fixed macro estimate, never a provider).
"""
import json
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import (
    CoachMessage, NutritionPlan, TrainingPlan, TrainingPlanConfirmationProposal,
)
from app.services import ai, ai_coach, ai_consent, coach_conversations, coach_plan_tools
from app.services.coach_capabilities import NUTRITION_PLAN_ACCESS, TRAINING_PLAN_WRITE

POST = "/api/v1/coach/messages"
LIST = "/api/v1/coach/conversations"
CONFIRM = "/api/v1/coach/plan-confirmation"
TRAINING_READ = coach_plan_tools.READ_PLAN_TOOL
NUTRITION_READ = coach_plan_tools.nutrition.READ_TOOL
REMOVE = "remove_training_plan_exercise"

TRAINING_PROGRAM = {
    "program": [
        {"gun": "Pazartesi", "tip": "antrenman", "odak": "Itis",
         "egzersizler": [
             {"isim": "Bench Press", "set": 3, "tekrar": "8-12"},
             {"isim": "Shoulder Press", "set": 4, "tekrar": "10-12"}]},
        {"gun": "Salı", "tip": "dinlenme", "egzersizler": []},
        {"gun": "Çarşamba", "tip": "antrenman", "egzersizler": [
            {"isim": "Barbell Row", "set": 4, "tekrar": "6-10"},
            {"isim": "Lat Pulldown", "set": 3, "tekrar": "10-12"}]},
        {"gun": "Perşembe", "tip": "dinlenme", "egzersizler": []},
        {"gun": "Cuma", "tip": "antrenman", "egzersizler": [
            {"isim": "Squat", "set": 5, "tekrar": "5"},
            {"isim": "Leg Press", "set": 3, "tekrar": "10-12"}]},
        {"gun": "Cumartesi", "tip": "dinlenme", "egzersizler": []},
        {"gun": "Pazar", "tip": "dinlenme", "egzersizler": []},
    ],
    "haftalik_ozet": {"toplam_antrenman_gun": 3},
}
NUTRITION_DOCUMENT = {
    "isim": "Synthetic",
    "kahvalti": {"yemekler": ["Eggs - 2 adet", "Bread - 60 g"],
                 "kalori": 400, "protein": 20, "karb": 35, "yag": 15},
    "ogle": {"yemekler": ["Bulgur - 150 g"], "kalori": 300,
             "protein": 8, "karb": 60, "yag": 2},
    "aksam": {"yemekler": ["Rice - 100 g"], "kalori": 200,
              "protein": 5, "karb": 40, "yag": 2},
    "toplam_kalori": 900, "toplam_protein": 33, "toplam_karb": 135, "toplam_yag": 19,
}
ESTIMATE = {"kalori": 450, "protein": 32, "karb": 38, "yag": 19}


def text(value):
    return SimpleNamespace(type="text", text=value)


def tool(name, input=None, id="t1"):
    return SimpleNamespace(type="tool_use", name=name, input=input or {}, id=id)


def end(value):
    return SimpleNamespace(stop_reason="end_turn", content=[text(value)],
                           usage=SimpleNamespace(input_tokens=1, output_tokens=1))


def use(name, input=None, id="t1"):
    return SimpleNamespace(stop_reason="tool_use", content=[tool(name, input, id)],
                           usage=SimpleNamespace(input_tokens=1, output_tokens=1))


class ScriptedBedrock:
    """Deterministic provider: pops one scripted response per create()."""

    def __init__(self):
        self.calls = []
        self.script = []
        outer = self

        class _Messages:
            def create(self, **kwargs):
                outer.calls.append(json.loads(json.dumps(
                    {"messages": kwargs["messages"], "max_tokens": kwargs.get("max_tokens")},
                    default=_plain)))
                if not outer.script:
                    raise AssertionError("unscripted provider call")
                return outer.script.pop(0)

        self.messages = _Messages()

    def turn(self, *responses):
        self.script.extend(responses)
        start = len(self.calls)
        return lambda: self.calls[start:]


def _plain(value):
    if isinstance(value, SimpleNamespace):
        return {k: v for k, v in vars(value).items() if k != "usage"}
    raise TypeError(type(value).__name__)


@pytest.fixture
def bedrock(app, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("a real model provider was called")
    for name in ("_openai_chat", "_claude_chat", "_heavy_complete", "_heavy_chat"):
        monkeypatch.setattr(ai, name, forbidden)
    monkeypatch.setattr(ai_coach, "_run_coach_conversation_openai", forbidden)
    fake = ScriptedBedrock()
    monkeypatch.setattr(ai_coach, "BEDROCK_ENABLED", True)
    monkeypatch.setattr(ai_coach, "_anthropic", ai_coach._anthropic or object())
    monkeypatch.setattr(ai_coach, "bedrock_client", fake)
    return fake


@pytest.fixture
def lifecycle(app, monkeypatch, alice):
    """Flags ON, both capabilities available and noted when captured."""
    from consent_projection_support import allow_capability_authority
    from app.services.coach_plan_tools import nutrition
    from app.services.nutrition_plan_mutation import access, service
    allow_capability_authority(monkeypatch)
    synthetic_capture = ai_consent.capture_capability

    def capture(owner, capability):
        authority = synthetic_capture(owner, capability)
        ai_consent.note_coach_capability_use(capability)
        return authority
    monkeypatch.setattr(ai_consent, "capture_capability", capture)
    monkeypatch.setitem(app.config, "FITX_COACH_CONVERSATIONS_ENABLED", True)
    monkeypatch.setitem(app.config, "AI_COACH_CONVERSATION_CONTEXT", True)
    monkeypatch.setitem(app.config, coach_plan_tools.FLAG_KEY, True)
    monkeypatch.setattr(access, "NUTRITION_EDITS_ENABLED", True)
    monkeypatch.setattr(access, "APPROVED_COACH_EDIT_DISCLOSURES",
                        frozenset({"synthetic-layer-test"}))
    monkeypatch.setattr(nutrition, "APPROVED_NUTRITION_READ_DISCLOSURES",
                        frozenset({("synthetic-layer-test", "synthetic-nutrition")}))
    monkeypatch.setattr(ai_consent, "begin_independent_operation",
                        lambda owner, feature, *a, **kw: ai_consent.OperationAuthority(
                            owner, feature, 1, "synthetic-nutrition"))
    estimates = []

    def estimate(items, edited=None):
        estimates.append(tuple(items))
        return dict(ESTIMATE)
    monkeypatch.setattr(service.estimation, "estimate_meal", estimate)
    # Many turns per test: lift only the per-user heavy minute/hour windows
    # (F-RB-06 stays deferred; the spend guard itself remains real).
    from app.services import ai_spend_guard
    monkeypatch.setitem(ai_spend_guard.LIMITS, ("user", "heavy", "m"), 1000)
    monkeypatch.setitem(ai_spend_guard.LIMITS, ("user", "heavy", "h"), 1000)
    state = {"cutoff": 0, "granted": frozenset({TRAINING_PLAN_WRITE, NUTRITION_PLAN_ACCESS}),
             "estimates": estimates}

    def authority(owner):
        operation = ai_consent.current_operation()
        if operation is None or operation.owner != owner or operation.feature != "coach":
            raise ai_consent.ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
        return ai_consent.ReplayAuthority(state["cutoff"], state["granted"])
    monkeypatch.setattr(ai_consent, "conversation_replay_authority", authority)
    db.session.add(TrainingPlan(user_id=alice.id, score=8,
                                plan_data=json.dumps(TRAINING_PROGRAM, ensure_ascii=False)))
    db.session.add(NutritionPlan(user_id=alice.id,
                                 plan_data=json.dumps(NUTRITION_DOCUMENT, indent=2)))
    db.session.commit()
    return state


def new_chat(client, headers):
    return client.post(LIST, headers=headers).get_json()["conversation"]["id"]


def send(client, headers, message, conversation):
    response = client.post(POST, headers=headers,
                           json={"message": message, "conversation_id": conversation})
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def resolve(client, headers, proposal_id, decision, conversation):
    return client.post(CONFIRM, headers=headers, json={
        "proposal_id": proposal_id, "decision": decision, "conversation_id": conversation})


def latest_proposal(owner):
    db.session.expire_all()
    return (TrainingPlanConfirmationProposal.query.filter_by(user_id=owner)
            .order_by(TrainingPlanConfirmationProposal.id.desc()).first())


def history_of(call):
    """The replayed history part of one provider request (before the question)."""
    messages = call["messages"]
    return [m for m in messages[:-1]]


def contents(call):
    out = []
    for message in history_of(call):
        content = message["content"]
        if isinstance(content, str):
            out.append(content)
        else:
            out.append(" ".join(block.get("text", "") for block in content
                                if isinstance(block, dict)))
    return out


def rows(owner, token):
    row = coach_conversations.resolve_id(owner, token)
    return CoachMessage.query.filter_by(conversation_id=row).order_by(CoachMessage.id).all()
