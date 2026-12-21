"""S29 (#631): the before/after card of a pending Coach training-plan change.

`plan_effects.training_plan.proposal` is additive and present only while this
conversation's proposal is pending AND its exact before/after can be stated
from the plan the proposal is bound to. Proposals are staged through the real
Coach tools (the B2 harness); assertions are about what the card says versus
the stored plan, and about the closed wire shape.
"""
import json

import pytest

from app.extensions import db
from app.models import TrainingPlan
from app.observability import assign_request_id
from app.services import ai_coach, ai_consent, coach_plan_tools, mobile_coach
from app.services.coach_plan_tools import proposals
from tests.test_adaptive_coach_b2 import (  # noqa: F401 -- shared fixtures
    _pre_capability_suite, _proposal, _seed, authority, fences, tools_on,
)
from tests.test_mobile_coach_api import alice, bob, no_real_provider  # noqa: F401


def _stage(app, user, authority, tool, args):
    with app.test_request_context("/ask", method="POST"):
        assign_request_id()
        ai_coach._begin_coach_turn()
        with ai_consent.operation_scope(authority):
            staged = coach_plan_tools.execute_plan_tool(user.id, tool, args)
    assert staged["status"] == "confirmation_required", staged
    return _proposal(user).public_id


def _effects(app, user):
    with app.test_request_context("/ask"):
        return coach_plan_tools.turn_plan_effects(user.id)


def _wire(effects):
    return mobile_coach.project_plan_effects(effects)["training_plan"]


def _slot(name, sets, reps, exercise_id=None):
    return {"exercise": name, "exercise_id": exercise_id, "sets": sets, "reps": reps}


# -- What the card says, per command kind --------------------------------------
def test_remove_shows_the_removed_slot_and_no_after(app, alice, tools_on, fences, authority):
    _seed(alice)
    pid = _stage(app, alice, authority, "remove_training_plan_exercise",
                 {"day": "Pazartesi", "exercise": "Shoulder Press"})
    effects = _effects(app, alice)
    assert effects["proposal"] == {"proposal_id": pid, "changes": [{
        "kind": "remove", "day": "Pazartesi",
        "before": _slot("Shoulder Press", 4, "10-12"), "after": None}]}
    assert _wire(effects)["proposal"] == effects["proposal"]


def test_update_carries_the_real_current_prescription_as_before(
        app, alice, tools_on, fences, authority):
    _seed(alice)
    pid = _stage(app, alice, authority, "update_training_plan_prescription",
                 {"day": "Cuma", "exercise": "Squat", "sets": 3})
    change = _effects(app, alice)["proposal"]["changes"][0]
    assert change["kind"] == "update_prescription" and change["day"] == "Cuma"
    assert (change["before"]["sets"], change["before"]["reps"]) == (5, "5")
    assert (change["after"]["sets"], change["after"]["reps"]) == (3, "5")
    assert change["before"]["exercise"] == change["after"]["exercise"]
    assert _effects(app, alice)["proposal"]["proposal_id"] == pid


def test_replace_shows_old_and_new_exercise(app, alice, tools_on, fences, authority):
    _seed(alice)
    _stage(app, alice, authority, "replace_training_plan_exercise",
           {"day": "Pazartesi", "exercise": "Bench Press", "replacement": "Push-Up"})
    change = _effects(app, alice)["proposal"]["changes"][0]
    assert change["kind"] == "replace"
    assert change["before"] == _slot("Bench Press", 3, "8-12")
    assert change["after"]["exercise"] != "Bench Press"
    assert "push" in change["after"]["exercise"].lower()


def test_add_has_no_before(app, alice, tools_on, fences, authority):
    _seed(alice)
    _stage(app, alice, authority, "add_training_plan_exercise",
           {"day": "Cuma", "exercise": "Walking Lunges", "sets": 3, "reps": "10"})
    change = _effects(app, alice)["proposal"]["changes"][0]
    assert change["kind"] == "add" and change["before"] is None
    assert (change["after"]["sets"], change["after"]["reps"]) == (3, "10")


def test_move_names_both_days_and_no_slots(app, alice, tools_on, fences, authority):
    _seed(alice)
    _stage(app, alice, authority, "move_training_plan_day",
           {"day": "Cuma", "target_day": "Cumartesi"})
    effects = _effects(app, alice)
    assert effects["proposal"]["changes"] == [{
        "kind": "move_day", "day": "Cuma", "target_day": "Cumartesi",
        "before": None, "after": None}]
    assert _wire(effects)["proposal"]["changes"][0]["target_day"] == "Cumartesi"


# -- No card unless it can be exact ---------------------------------------------
def test_a_plan_changed_after_staging_has_no_card_but_stays_pending(
        app, alice, tools_on, fences, authority):
    _seed(alice)
    pid = _stage(app, alice, authority, "remove_training_plan_exercise",
                 {"day": "Pazartesi", "exercise": "Shoulder Press"})
    plan = TrainingPlan.query.filter_by(user_id=alice.id).one()
    plan.mutation_version = (plan.mutation_version or 0) + 1   # binding no longer matches
    db.session.commit()

    effects = _effects(app, alice)
    assert effects["pending_confirmation"] is True and effects["proposal_id"] == pid
    assert "proposal" not in effects
    assert "proposal" not in _wire(effects)


def test_no_pending_proposal_means_no_card(app, alice, tools_on):
    _seed(alice)
    effects = _effects(app, alice)
    assert effects == {"changed": False, "pending_confirmation": False,
                       "proposal_id": None}
    assert "proposal" not in _wire(effects)


def test_a_card_fault_never_loses_the_pending_fact(
        app, alice, tools_on, fences, authority, monkeypatch):
    _seed(alice)
    pid = _stage(app, alice, authority, "remove_training_plan_exercise",
                 {"day": "Pazartesi", "exercise": "Shoulder Press"})

    def boom(*args, **kwargs):
        raise RuntimeError("plan read failed")
    monkeypatch.setattr("app.services.today_facts.get_active_plan", boom)

    effects = _effects(app, alice)
    assert effects == {"changed": False, "pending_confirmation": True,
                       "proposal_id": pid}


def test_the_card_never_reads_another_owners_plan(app, alice, bob, tools_on, fences, authority):
    _seed(alice)
    _seed(bob)
    _stage(app, alice, authority, "remove_training_plan_exercise",
           {"day": "Pazartesi", "exercise": "Shoulder Press"})
    row = _proposal(alice)
    bob_plan = TrainingPlan.query.filter_by(user_id=bob.id).one()
    assert proposals.proposal_card(row, bob_plan) is None


def test_undo_proposals_have_no_card():
    class Row:
        command_type = "undo_last_change"
    assert proposals.proposal_card(Row(), None) is None


# -- Closed wire projection -----------------------------------------------------
GOOD = {"proposal_id": "p1", "changes": [{
    "kind": "update_prescription", "day": "Cuma",
    "before": _slot("Squat", 5, "5", "ex_squat"),
    "after": _slot("Squat", 3, "5", "ex_squat")}]}


def _project(card, pending=True, proposal_id="p1"):
    effects = {"changed": False, "pending_confirmation": pending,
               "proposal_id": proposal_id, "proposal": card}
    return _wire(effects).get("proposal")


def test_projection_passes_a_well_formed_card():
    assert _project(GOOD) == GOOD


@pytest.mark.parametrize("mutate", [
    lambda c: c.update(proposal_id="other"),
    lambda c: c.update(extra=1),
    lambda c: c.update(changes=[]),
    lambda c: c.update(changes=c["changes"] * 13),
    lambda c: c["changes"][0].update(kind="swap"),
    lambda c: c["changes"][0].update(target_day="Pazar"),
    lambda c: c["changes"][0].update(day=""),
    lambda c: c["changes"][0].update(after=None),
    lambda c: c["changes"][0]["before"].update(sets=0),
    lambda c: c["changes"][0]["before"].update(sets=True),
    lambda c: c["changes"][0]["before"].update(reps=""),
    lambda c: c["changes"][0]["before"].update(exercise="x" * 121),
    lambda c: c["changes"][0]["before"].update(weight=80),
])
def test_projection_drops_any_malformed_card(mutate):
    card = json.loads(json.dumps(GOOD))
    mutate(card)
    assert _project(card) is None


def test_projection_needs_the_actionable_pending_id():
    assert _project(GOOD, pending=False, proposal_id="p1") is None
    assert _project(GOOD, pending=None, proposal_id="p1") is None
    assert _project(GOOD, pending=True, proposal_id=None) is None


def test_move_and_add_remove_shapes_are_enforced():
    move = {"proposal_id": "p1", "changes": [{
        "kind": "move_day", "day": "Cuma", "target_day": "Cumartesi",
        "before": None, "after": None}]}
    assert _project(move) == move
    bad_move = json.loads(json.dumps(move))
    bad_move["changes"][0]["before"] = _slot("Squat", 5, "5")
    assert _project(bad_move) is None
    add = {"proposal_id": "p1", "changes": [{
        "kind": "add", "day": "Cuma", "before": _slot("Squat", 5, "5"),
        "after": _slot("Lunge", 3, "10")}]}
    assert _project(add) is None
