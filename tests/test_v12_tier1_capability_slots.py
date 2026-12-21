"""Tier 1 (founder 12-20) F1 + reply-guard fallback for ``request_coach_capability``.

F1: the tool takes four REQUIRED closed-enum slots about the user's message.
The server reads only those enum values (never the user's text or the model's
prose) and offers ONLY for own + saved_plan + now + explicit_request; any other
well-formed combination is ``not_requested`` and records nothing.

Fallback: when the reply guard replaces a reply while the domain's edit tools
are NOT open for the owner (capability missing, gate closed), the copy is the
neutral "nothing changed" line, never one that asks for edit details.
"""
import logging

import pytest
from tests.capability_request_support import offer_args

from app.services import coach_confirmation
from app.services.coach_plan_tools import capability_request as request_tool
from tests.test_coach_capability_request import (  # noqa: F401  (fixtures)
    CAP_VERSION, NUTRITION, OWNER, R2, TRAINING, TRAINING_WIRE, FakeD1, _record,
    coach_turn, flag_on, nutrition_cap, training,
)

MESSAGE = "change my bench press to 4 sets"

NON_OFFER = [(name, value) for name, values in request_tool.SLOTS.items()
             for value in values if value != request_tool.OFFER_SLOTS[name]]


def test_the_offer_combination_is_exactly_one_value_per_slot():
    assert request_tool.OFFER_SLOTS == {
        "whose_plan": "own", "target": "saved_plan", "when": "now",
        "request": "explicit_request"}
    assert all(request_tool.OFFER_SLOTS[name] in values
               for name, values in request_tool.SLOTS.items())
    assert len(NON_OFFER) == 12


def test_the_offer_combination_offers(app, flag_on, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    with coach_turn(message=MESSAGE):
        result = request_tool.execute(OWNER, offer_args(TRAINING))
        assert result == {"status": "ok", "outcome": "review_offered"}
        assert request_tool.requested_this_turn(OWNER) == TRAINING
        assert request_tool.turn_effect(OWNER) == TRAINING_WIRE


@pytest.mark.parametrize("slot, value", NON_OFFER)
def test_any_other_slot_value_is_not_requested_and_records_nothing(
        app, flag_on, coach_turn, monkeypatch, training, caplog, slot, value):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    caplog.set_level(logging.INFO)
    with coach_turn(message=MESSAGE):
        assert TRAINING in request_tool.offerable(OWNER)  # an offer WAS possible
        result = request_tool.execute(OWNER, offer_args(TRAINING, **{slot: value}))
        assert result == {"status": "unsupported", "outcome": "not_requested"}
        assert request_tool.requested_this_turn(OWNER) is None
        assert request_tool.turn_effect(OWNER) is None
    lines = [r.getMessage() for r in caplog.records
             if "tool=request_coach_capability" in r.getMessage()]
    assert len(lines) == 1
    assert lines[0].endswith(f" tool=request_coach_capability outcome=not_requested slots={slot}")
    assert MESSAGE not in lines[0] and f"={value}" not in lines[0].split("slots=")[1]


def test_the_log_names_every_slot_that_ruled_the_offer_out(
        app, flag_on, coach_turn, monkeypatch, training, caplog):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    caplog.set_level(logging.INFO)
    with coach_turn(message=MESSAGE):
        request_tool.execute(OWNER, offer_args(
            TRAINING, when="later_or_conditional", whose_plan="someone_else"))
    assert any(r.getMessage().endswith("outcome=not_requested slots=whose_plan,when")
               for r in caplog.records)


def test_a_not_requested_call_does_not_use_up_the_turns_request(
        app, flag_on, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    with coach_turn(message=MESSAGE):
        assert request_tool.execute(
            OWNER, offer_args(TRAINING, request="question_or_advice"))["outcome"] == "not_requested"
        assert request_tool.execute(OWNER, offer_args(TRAINING))["outcome"] == "review_offered"
        assert request_tool.turn_effect(OWNER) == TRAINING_WIRE


@pytest.mark.parametrize("arguments", [
    {"capability": TRAINING},                                      # pre-F1 shape
    {k: v for k, v in offer_args(TRAINING).items() if k != "when"},  # a slot missing
    dict(offer_args(TRAINING), extra="x"),                         # an extra key
    offer_args(TRAINING, when="today"),                            # outside the enum
    offer_args(TRAINING, request=None),
    offer_args(TRAINING, target=1),
    offer_args(TRAINING, whose_plan="OWN"),
    offer_args("coach.training_plan_edit"),                        # not a capability
    offer_args("coach.training_plan_edit", when="later_or_conditional"),
    None, [], "training_plan_write",
])
def test_a_malformed_call_is_unavailable(app, flag_on, coach_turn, monkeypatch, training, arguments):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    with coach_turn(message=MESSAGE):
        result = request_tool.execute(OWNER, arguments)
        assert result == {"status": "unsupported", "outcome": "unavailable"}
        assert request_tool.turn_effect(OWNER) is None


def test_a_slot_value_subclass_is_refused(app, flag_on, coach_turn, monkeypatch, training):
    class Sneaky(str):
        pass
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    with coach_turn(message=MESSAGE):
        result = request_tool.execute(OWNER, offer_args(TRAINING, when=Sneaky("now")))
        assert result["outcome"] == "unavailable"


# ── Reply-guard fallback ────────────────────────────────────────────────────

COMPLETION = "Your training plan was changed."
PENDING = "Your training plan change is waiting for you to confirm."
OFFER_ONLY = "Would you like me to add squats to your plan?"
INVITING = ("coach.confirm.no_plan_change", "coach.confirm.no_plan_proposal")


def _ground(coach_turn, monkeypatch, d1, language, text, generation=5):
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)
    with coach_turn(message="Delete my workout history", generation=generation):
        return coach_confirmation.ground_provider_reply(OWNER, language, text)


@pytest.mark.parametrize("language", ["en", "tr"])
@pytest.mark.parametrize("text", [COMPLETION, PENDING, OFFER_ONLY])
def test_without_training_write_the_fallback_does_not_invite_an_edit(
        app, flag_on, coach_turn, monkeypatch, training, language, text):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    reply, verdict = _ground(coach_turn, monkeypatch, d1, language, text)
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale=language)
    assert str(reply) not in {coach_confirmation.t(k, locale=language) for k in INVITING}


@pytest.mark.parametrize("text, key", [
    (COMPLETION, "coach.confirm.no_plan_change"), (PENDING, "coach.confirm.no_plan_proposal")])
def test_with_training_write_authorized_the_edit_copy_is_kept(
        app, flag_on, coach_turn, monkeypatch, training, text, key):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)
    reply, verdict = _ground(coach_turn, monkeypatch, d1, "en", text, generation=d1.generation)
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t(key, locale="en")


def test_with_the_plan_tool_flag_off_the_fallback_is_neutral(app, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)
    with coach_turn(message="Delete my workout history"):
        reply, verdict = coach_confirmation.ground_provider_reply(OWNER, "en", COMPLETION)
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale="en")


def test_an_authority_fault_falls_back_to_the_neutral_copy(
        app, flag_on, coach_turn, monkeypatch, training):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)

    def boom(_user_id):
        raise RuntimeError("authority read failed")
    monkeypatch.setattr(coach_confirmation.coach_plan_tools.executor,
                        "training_write_authorized", boom)
    reply, _ = _ground(coach_turn, monkeypatch, d1, "en", COMPLETION, generation=d1.generation)
    assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale="en")


@pytest.mark.parametrize("language", ["en", "tr"])
def test_a_nutrition_claim_without_nutrition_edits_is_neutral(
        app, flag_on, coach_turn, monkeypatch, nutrition_cap, language):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    reply, verdict = _ground(coach_turn, monkeypatch, d1, language,
                             "Your nutrition plan was changed.")
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t("coach.nutrition.nothing_changed", locale=language)


def test_the_neutral_copy_exists_in_every_shipped_locale_and_invites_nothing():
    for language in ("en", "tr"):
        for key in ("coach.confirm.nothing_changed", "coach.nutrition.nothing_changed"):
            text = coach_confirmation.t(key, locale=language)
            assert text != key
            # never asks for edit details and never claims a pending proposal
            assert not coach_confirmation._claims_pending_proposal(text)
            assert "?" not in text and "tell me" not in text.lower() and "yaz" not in text


def test_both_texts_name_the_same_slot_boundaries():
    """F2: the EN tool text and the TR policy draw the same lines for the slots."""
    from app.prompts import system
    description = request_tool.tool_def((TRAINING, NUTRITION))["description"]
    request_text = request_tool.tool_def((TRAINING,))["parameters"]["properties"]["request"]["description"]
    when_text = request_tool.tool_def((TRAINING,))["parameters"]["properties"]["when"]["description"]
    assert "own + saved_plan + now + explicit_request" in description
    assert "own + saved_plan + now + explicit_request" in system.CAPABILITY_REQUEST_RULES
    # a polite "can you…?" is a request; "how/should" is a question — both texts
    assert "polite request" in request_text and "Kibar bir istek" in system.CAPABILITY_REQUEST_RULES
    # an upcoming day changed now is `now`; a deferred change is not — both texts
    assert "move tomorrow's workout to Friday" in when_text
    assert "yarınki antrenmanı Cuma'ya taşı" in system.CAPABILITY_REQUEST_RULES
    assert "after my exam" in when_text and "sınavımdan sonra" in system.CAPABILITY_REQUEST_RULES


def test_a_granted_capability_with_the_plan_tool_flag_off_is_still_neutral(
        app, coach_turn, monkeypatch, training):
    """No edit tool is published while the flag is off, granted or not."""
    from app.services import coach_plan_tools
    app.config[coach_plan_tools.FLAG_KEY] = False
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)
    reply, verdict = _ground(coach_turn, monkeypatch, d1, "en", COMPLETION, generation=d1.generation)
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale="en")
