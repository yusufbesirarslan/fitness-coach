"""Release policy: Coach does not offer a permission in chat (founder 2026-12-21).

``capability_request.CAPABILITY_OFFERS_OPEN`` is False. With the rollout flag
on and a capability missing and grantable, the request tool is not published,
a call records nothing and no ``capability_request`` effect is sent. An owner
who granted Coach plan editing (in Settings) still gets the plan tools, and an
explicit change still stages a pending proposal. The reply guard's partial-ADD
recovery is decided by ``missing``, so it is skipped for a missing capability
exactly as before, whether or not offers are open.

The suites that qualify the offer itself reopen it in their ``training`` /
``nutrition_cap`` fixtures (tests/test_coach_capability_request.py).
"""
import pytest

from app.observability import assign_request_id
from app.services import ai_coach, ai_consent, coach_confirmation, coach_plan_tools
from app.services.coach_plan_tools import capability_request as request_tool
from tests.test_adaptive_coach_b2 import _proposal, _seed, authority, fences, tools_on  # noqa: F401
from tests.test_coach_capability_authority import CAP_VERSION, R2, _record, _register
from tests.test_coach_capability_request import (  # noqa: F401  (fixtures)
    OWNER, TOOL, TRAINING, FakeD1, _names, coach_turn, flag_on,
)
from tests.test_mobile_coach_api import alice  # noqa: F401

#: A well-formed offer call on this source (Tier 1 slots when the source has them).
OFFER_CALL = {"capability": TRAINING, **getattr(request_tool, "OFFER_SLOTS", {})}
TRAINING_GRANT = "coach.training_plan_edit"


def _missing_training(monkeypatch):
    _register(monkeypatch, TRAINING, CAP_VERSION)
    return FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})


def _granted_training(monkeypatch):
    _register(monkeypatch, TRAINING, CAP_VERSION)
    return FakeD1(monkeypatch, **{"coach.conversation": _record(R2),
                                  TRAINING_GRANT: _record(CAP_VERSION)})


def test_offers_are_closed_in_this_release():
    assert request_tool.CAPABILITY_OFFERS_OPEN is False


def test_a_missing_grantable_capability_is_not_offered(app, flag_on, coach_turn, monkeypatch):
    _missing_training(monkeypatch)
    with coach_turn():
        assert request_tool.missing(OWNER) == (TRAINING,)
        assert request_tool.offerable(OWNER) == ()
        assert request_tool.published_tool_defs(OWNER) == ()
        assert TOOL not in _names(ai_coach._coach_tool_defs_for_call(OWNER))
        assert ai_coach._coach_prompt_tool_state(OWNER) == (False, ())


def test_a_call_records_nothing_and_sends_no_effect(app, flag_on, coach_turn, monkeypatch):
    _missing_training(monkeypatch)
    with coach_turn():
        assert request_tool.execute(OWNER, OFFER_CALL) == {
            "status": "unsupported", "outcome": request_tool.OUTCOME_UNAVAILABLE}
        assert request_tool.requested_this_turn(OWNER) is None
        assert request_tool.turn_effect(OWNER) is None
        assert "capability_request" not in coach_plan_tools.turn_plan_effects(OWNER)


def test_reopening_is_the_only_difference(app, flag_on, coach_turn, monkeypatch):
    """Control: the same state offers once the source constant is True."""
    _missing_training(monkeypatch)
    monkeypatch.setattr(request_tool, "CAPABILITY_OFFERS_OPEN", True)
    with coach_turn():
        assert request_tool.offerable(OWNER) == (TRAINING,)
        assert TOOL in _names(ai_coach._coach_tool_defs_for_call(OWNER))


def test_a_request_recorded_while_open_is_not_sent_once_closed(
        app, flag_on, coach_turn, monkeypatch):
    _missing_training(monkeypatch)
    monkeypatch.setattr(request_tool, "CAPABILITY_OFFERS_OPEN", True)
    with coach_turn():
        assert request_tool.execute(OWNER, OFFER_CALL)["outcome"] == request_tool.OUTCOME_OFFERED
        monkeypatch.setattr(request_tool, "CAPABILITY_OFFERS_OPEN", False)
        assert request_tool.turn_effect(OWNER) is None


def test_a_granted_owner_keeps_the_plan_tools_without_the_request_tool(
        app, flag_on, coach_turn, monkeypatch):
    _granted_training(monkeypatch)
    with coach_turn():
        names = set(_names(ai_coach._coach_tool_defs_for_call(OWNER)))
        assert coach_plan_tools.PLAN_MUTATION_TOOL_NAMES <= names and TOOL not in names
        assert request_tool.missing(OWNER) == ()
        assert ai_coach._coach_prompt_tool_state(OWNER) == (True, ())


# -- Partial-ADD recovery: decided by ``missing``, offers open or not ---------

def _recovery_calls(monkeypatch):
    calls = []

    def recover(user_id):
        calls.append(user_id)
        return None

    monkeypatch.setattr(coach_confirmation, "recover_no_tool_partial_add", recover)
    return calls


@pytest.mark.parametrize("offers_open", [False, True])
def test_recovery_stays_skipped_while_training_write_is_missing(
        app, flag_on, coach_turn, monkeypatch, offers_open):
    _missing_training(monkeypatch)
    monkeypatch.setattr(request_tool, "CAPABILITY_OFFERS_OPEN", offers_open)
    calls = _recovery_calls(monkeypatch)
    with coach_turn("add squats to my leg day"):
        coach_confirmation.ground_provider_reply(OWNER, "en", "Which day should I use?")
    assert calls == []


def test_recovery_runs_for_an_owner_with_the_grant(app, flag_on, coach_turn, monkeypatch):
    _granted_training(monkeypatch)
    calls = _recovery_calls(monkeypatch)
    with coach_turn("add squats to my leg day"):
        coach_confirmation.ground_provider_reply(OWNER, "en", "Which day should I use?")
    assert calls == [OWNER]


# -- An explicit change still stages a pending proposal -----------------------

def test_an_explicit_set_rep_change_stages_a_pending_proposal(
        app, alice, tools_on, fences, authority, synthetic_capability_authority):
    _seed(alice)
    with app.test_request_context("/ask", method="POST"):
        assign_request_id()
        ai_coach._begin_coach_turn()
        coach_plan_tools.begin_turn("change squat to 4x6")
        with ai_consent.operation_scope(authority):
            names = set(_names(ai_coach._coach_tool_defs_for_call(alice.id)))
            staged = coach_plan_tools.execute_plan_tool(
                alice.id, "update_training_plan_prescription",
                {"day": "Cuma", "exercise": "Squat", "sets": 4, "reps": "6"})
    assert TOOL not in names and "update_training_plan_prescription" in names
    assert staged["status"] == "confirmation_required", staged
    assert _proposal(alice) is not None


# -- S29 (#645): the pending proposal carries its before/after card -----------

def test_the_explicit_change_shows_the_s29_card_and_no_offer(
        app, alice, tools_on, fences, authority, synthetic_capability_authority):
    from app.services import mobile_coach

    _seed(alice)
    with app.test_request_context("/ask", method="POST"):
        assign_request_id()
        ai_coach._begin_coach_turn()
        coach_plan_tools.begin_turn("change squat to 4x6")
        with ai_consent.operation_scope(authority):
            staged = coach_plan_tools.execute_plan_tool(
                alice.id, "update_training_plan_prescription",
                {"day": "Cuma", "exercise": "Squat", "sets": 4, "reps": "6"})
    assert staged["status"] == "confirmation_required", staged
    with app.test_request_context("/ask"):
        effects = coach_plan_tools.turn_plan_effects(alice.id)
    assert "capability_request" not in effects
    card = effects["proposal"]
    assert card["proposal_id"] == _proposal(alice).public_id
    (change,) = card["changes"]
    assert (change["kind"], change["day"]) == ("update_prescription", "Cuma")
    assert (change["before"]["sets"], change["before"]["reps"]) == (5, "5")
    assert (change["after"]["sets"], change["after"]["reps"]) == (4, "6")
    assert mobile_coach.project_plan_effects(effects)["training_plan"]["proposal"] == card
