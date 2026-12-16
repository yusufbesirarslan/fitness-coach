"""V12-04: an explicit request the model did not route still gets the offer.

Reuses the #533 D-1 harness (SQLite; D1 state faked below ``_transaction``).
The fallback records exactly what ``request_coach_capability`` would, under
the same predicates, and never grants, reads or writes.
"""
import pytest
from flask import g

from app.services import coach_capabilities as caps
from app.services import coach_confirmation
from app.services.coach_plan_tools import capability_request as request_tool
from app.services.coach_plan_tools import executor
from tests.test_coach_capability_authority import NUTRITION_PLAN, R2, _record
from tests.test_coach_capability_request import (  # noqa: F401  (fixtures)
    NUTRITION_WIRE, OWNER, TRAINING_WIRE, FakeD1, coach_turn, flag_on, nutrition_cap, training,
)

TRAINING = caps.TRAINING_PLAN_WRITE
NUTRITION = caps.NUTRITION_PLAN_ACCESS
PROSE = "I can't edit your plan directly, but here is some advice."


@pytest.mark.parametrize("message", [
    "Add Romanian deadlifts to my leg day",
    "Replace bench press with dumbbell press",
    "change my bench press to 4 sets",
    "Can you remove squats from Monday?",
    "Please move my push workout to Friday",
    "Bir sonraki antrenmanımdaki ilk egzersize bir set ekle.",
    "Pazartesi gününden squat'ı çıkar",
    "Programımı güncelle, bench press yerine dumbbell press koy",
    "Planıma bir set ekler misin?",
])
def test_explicit_training_requests(message):
    assert request_tool.explicit_intent_capability(message) == TRAINING


@pytest.mark.parametrize("message", [
    "Change my nutrition plan, swap the oats for eggs",
    "Show my meal plan",
    "Beslenme planımı göster",
    "Diyet planımdaki kahvaltıyı değiştir",
])
def test_explicit_nutrition_plan_requests(message):
    assert request_tool.explicit_intent_capability(message) == NUTRITION


@pytest.mark.parametrize("message", [
    "",
    "   ",
    "How do I do a Romanian deadlift?",
    "Should I add a set to my bench press?",
    "Is it better to replace squats with leg press?",
    "Squat eklemeli miyim?",
    "Sence programımı değiştirmeli miyim?",
    "Don't change my plan, just explain the workout",
    "Planımı değiştirme, sadece açıkla",
    "Log my lunch: chicken and rice",
    "Bugünkü öğünü günlüğe kaydet",
    "What should I eat after training?",
    "I feel tired today",
])
def test_not_explicit_requests(message):
    assert request_tool.explicit_intent_capability(message) is None


def _ground(coach_turn, message, language="en", text=PROSE, before=None):
    with coach_turn(message=message):
        if before is not None:
            before()
        reply, verdict = coach_confirmation.ground_provider_reply(OWNER, language, text)
        return reply, verdict, request_tool.requested_this_turn(OWNER), request_tool.turn_effect(OWNER)


def _quiet(monkeypatch):
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)


def test_unrouted_training_request_records_the_offer(app, flag_on, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    _quiet(monkeypatch)
    reply, verdict, requested, effect = _ground(coach_turn, "Add Romanian deadlifts to my leg day")
    assert (verdict, requested, effect) == (coach_confirmation.REPLY_SERVER, TRAINING, TRAINING_WIRE)
    assert str(reply) == coach_confirmation.t("coach.capability_request.training_no_change", locale="en")


def test_turkish_reply_copy(app, flag_on, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    _quiet(monkeypatch)
    reply, *_ = _ground(coach_turn, "Pazartesi gününden squat'ı çıkar", language="tr")
    assert str(reply) == coach_confirmation.t("coach.capability_request.training_no_change", locale="tr")


def test_unrouted_nutrition_request_records_the_offer(
        app, flag_on, coach_turn, monkeypatch, nutrition_cap):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2), "nutrition.plan": _record(NUTRITION_PLAN)})
    _quiet(monkeypatch)
    reply, verdict, requested, effect = _ground(coach_turn, "Show my meal plan")
    assert (verdict, requested, effect) == (coach_confirmation.REPLY_SERVER, NUTRITION, NUTRITION_WIRE)


def test_granted_capability_is_never_offered(app, flag_on, coach_turn, monkeypatch, training):
    from tests.test_coach_capability_authority import CAP_VERSION
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2),
                           "coach.training_plan_edit": _record(CAP_VERSION)})
    _quiet(monkeypatch)
    _reply, verdict, requested, effect = _ground(coach_turn, "Add Romanian deadlifts to my leg day")
    assert (requested, effect) == (None, None)


def test_closed_source_offers_nothing(app, flag_on, coach_turn, monkeypatch):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    _quiet(monkeypatch)
    reply, verdict, requested, effect = _ground(coach_turn, "Add Romanian deadlifts to my leg day")
    assert (requested, effect) == (None, None)
    assert (reply, verdict) == (PROSE, coach_confirmation.REPLY_MODEL)


def test_flag_off_offers_nothing(app, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    _quiet(monkeypatch)
    *_, requested, effect = _ground(coach_turn, "Add Romanian deadlifts to my leg day")
    assert (requested, effect) == (None, None)


def test_confirm_cancel_answer_offers_nothing(app, flag_on, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    _quiet(monkeypatch)
    *_, requested, effect = _ground(coach_turn, "evet")
    assert (requested, effect) == (None, None)


def test_attempted_plan_tool_suppresses_the_fallback(app, flag_on, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    _quiet(monkeypatch)

    def attempted():
        setattr(g, executor._PLAN_TOOL_ATTEMPTED_ATTR, True)

    *_, requested, effect = _ground(coach_turn, "Add Romanian deadlifts to my leg day", before=attempted)
    assert (requested, effect) == (None, None)


def test_model_request_wins_and_is_not_duplicated(app, flag_on, coach_turn, monkeypatch, nutrition_cap):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2), "nutrition.plan": _record(NUTRITION_PLAN)})
    _quiet(monkeypatch)

    def model_requested():
        assert request_tool.execute(OWNER, {"capability": NUTRITION})["outcome"] == "review_offered"

    # The text reads as a Training edit; the model's own Nutrition request stands.
    *_, requested, effect = _ground(coach_turn, "Add Romanian deadlifts to my leg day",
                                    before=model_requested)
    assert (requested, effect) == (NUTRITION, NUTRITION_WIRE)


def test_consent_change_mid_turn_retires_the_fallback_offer(app, flag_on, coach_turn, monkeypatch, training):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    _quiet(monkeypatch)
    with coach_turn(message="Add Romanian deadlifts to my leg day"):
        coach_confirmation.ground_provider_reply(OWNER, "en", PROSE)
        assert request_tool.requested_this_turn(OWNER) == TRAINING
        d1.generation += 1
        assert request_tool.turn_effect(OWNER) is None


def test_fallback_never_grants_or_writes(app, flag_on, coach_turn, monkeypatch, training):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    _quiet(monkeypatch)
    before = (d1.generation, dict(d1.grants))
    _ground(coach_turn, "Add Romanian deadlifts to my leg day")
    assert (d1.generation, d1.grants) == before
