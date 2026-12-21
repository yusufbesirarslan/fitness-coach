"""V12-05 × S29: the before/after card of a pending multi-change proposal.

A batch proposal (``batch_plan_change``) carries one card change per
operation, in the order Confirm applies them, each diffed against the
document the previous operations produced. Pinned here through the real
native routes (scripted provider only):

1. A V-taper transformation's pending turn carries a card with every change,
   whose ``before`` slots are the stored plan's and whose ``after`` slots are
   exactly what Confirm then writes.
2. The card never outlives its binding (stale plan), never shows an
   operation that changes nothing, and any operation that cannot be stated
   exactly drops the whole card while the proposal stays pending.
3. Single-command cards are unchanged (tests/test_s29_training_proposal_card.py).
"""
import json

import pytest

from app.extensions import db
from app.models import TrainingPlan
from app.services.coach_plan_tools import proposals, schemas

from coach_lifecycle_support import (  # noqa: F401  (fixtures)
    TRAINING_READ, bedrock, end, latest_proposal, lifecycle, new_chat, resolve, send, use,
)
from test_mobile_coach_api import alice, bearer, mobile  # noqa: F401

pytestmark = pytest.mark.usefixtures("synthetic_ai_layer")

BATCH = schemas.BATCH_CHANGES_TOOL
V_TAPER = {
    "replace_exercises": [
        {"day": "Pazartesi", "exercise": "Bench Press", "replacement": "Incline Dumbbell Press"}],
    "update_prescriptions": [
        {"day": "Çarşamba", "exercise": "Lat Pulldown", "sets": 4},
        {"day": "Cuma", "exercise": "Squat", "sets": 3}],
    "add_exercises": [
        {"day": "Pazartesi", "exercise": "Dumbbell Lateral Raise", "sets": 4, "reps": "12-15"},
        {"day": "Çarşamba", "exercise": "Pull-Up", "sets": 3, "reps": "6-10"},
        {"day": "Cuma", "exercise": "Cable Lateral Raise", "sets": 3, "reps": "12-15"}],
    "remove_exercises": [{"day": "Cuma", "exercise": "Leg Press"}],
}
# Confirm's fixed order (BATCH_ORDER): move -> replace -> update -> add -> remove.
EXPECTED = [
    ("replace", "Pazartesi", "Bench Press", "Incline Dumbbell Press"),
    ("update_prescription", "Çarşamba", "Lat Pulldown", "Lat Pulldown"),
    ("update_prescription", "Cuma", "Squat", "Squat"),
    ("add", "Pazartesi", None, "Dumbbell Lateral Raise"),
    ("add", "Çarşamba", None, "Pull-Up"),
    ("add", "Cuma", None, "Cable Lateral Raise"),
    ("remove", "Cuma", "Leg Press", None),
]


def _plan(owner):
    db.session.expire_all()
    return json.loads(TrainingPlan.query.filter_by(user_id=owner).one().plan_data)


def _entries(document, gun):
    return next(d for d in document["program"] if d["gun"] == gun)["egzersizler"]


def _stored(document, gun, name):
    entry = next(e for e in _entries(document, gun) if e["isim"] == name)
    return entry["set"], entry["tekrar"]


def _stage_v_taper(mobile, headers, bedrock, text="Programımı V-taper odaklı yap", args=None):
    chat = new_chat(mobile, headers)
    turn = bedrock.turn(use(TRAINING_READ), use(BATCH, args or V_TAPER, id="t2"))
    body = send(mobile, headers, text, chat)
    turn()
    return chat, body["plan_effects"]["training_plan"]


def test_a_v_taper_proposal_card_states_every_change_and_confirm_writes_exactly_it(
        mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    original = _plan(alice.id)
    chat, effect = _stage_v_taper(mobile, headers, bedrock)

    assert effect["pending_confirmation"] is True
    card = effect["proposal"]
    assert card["proposal_id"] == effect["proposal_id"]
    assert [(c["kind"], c["day"],
             c["before"] and c["before"]["exercise"],
             c["after"] and c["after"]["exercise"]) for c in card["changes"]] == EXPECTED

    # every ``before`` is the stored plan's own slot (sets/reps), never guessed
    for change in card["changes"]:
        if change["before"] is not None:
            assert (change["before"]["sets"], change["before"]["reps"]) == _stored(
                original, change["day"], change["before"]["exercise"])
    lat = card["changes"][1]
    assert lat["after"]["sets"] == 4 and lat["after"]["reps"] == lat["before"]["reps"]
    assert card["changes"][2]["after"]["sets"] == 3

    # Confirm writes exactly the card's ``after`` slots
    answer = resolve(mobile, headers, card["proposal_id"], "confirm", chat)
    assert answer.status_code == 200, answer.get_json()
    after = _plan(alice.id)
    for change in card["changes"]:
        names = [e["isim"] for e in _entries(after, change["day"])]
        if change["after"] is None:
            assert change["before"]["exercise"] not in names
            continue
        slot = change["after"]
        entry = next(e for e in _entries(after, change["day"]) if e["isim"] == slot["exercise"])
        assert (entry["set"], entry["tekrar"]) == (slot["sets"], slot["reps"])
        assert entry.get("exercise_id") == slot["exercise_id"]


def test_the_batch_card_carries_moves_in_confirm_order(mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    args = {"move_days": [{"day": "Pazartesi", "target_day": "Salı"}],
            "update_prescriptions": [{"day": "Salı", "exercise": "Bench Press", "sets": 5}]}
    _chat, effect = _stage_v_taper(mobile, headers, bedrock, "Pazartesiyi salıya al, benchi 5 set yap", args)
    changes = effect["proposal"]["changes"]
    assert [c["kind"] for c in changes] == ["move_day", "update_prescription"]
    assert changes[0] == {"kind": "move_day", "day": "Pazartesi", "target_day": "Salı",
                          "before": None, "after": None}
    # the update names the post-move day and diffs the moved content
    assert changes[1]["day"] == "Salı"
    assert changes[1]["before"]["exercise"] == changes[1]["after"]["exercise"] == "Bench Press"
    assert changes[1]["after"]["sets"] == 5


def test_an_operation_that_changes_nothing_is_not_shown(mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    sets, _reps = _stored(_plan(alice.id), "Çarşamba", "Lat Pulldown")
    args = {"update_prescriptions": [
                {"day": "Çarşamba", "exercise": "Lat Pulldown", "sets": sets},   # already true
                {"day": "Cuma", "exercise": "Squat", "sets": 3}]}
    _chat, effect = _stage_v_taper(mobile, headers, bedrock, "Bunları ayarla", args)
    if effect["pending_confirmation"] is not True:
        pytest.skip("the batch tool refused a partially no-op batch before staging")
    changes = effect["proposal"]["changes"]
    assert [(c["kind"], c["day"]) for c in changes] == [("update_prescription", "Cuma")]


def test_a_stale_batch_has_no_card_but_stays_pending(mobile, bearer, alice, bedrock, lifecycle):
    from app.services.today_facts import get_active_plan
    headers = bearer(alice)
    _chat, effect = _stage_v_taper(mobile, headers, bedrock)
    assert "proposal" in effect
    row = latest_proposal(alice.id)
    assert proposals.proposal_card(row, get_active_plan(alice.id)) == effect["proposal"]
    plan = TrainingPlan.query.filter_by(user_id=alice.id).one()
    plan.mutation_version = (plan.mutation_version or 0) + 1   # binding no longer matches
    db.session.commit()
    row = latest_proposal(alice.id)
    assert row.status == "pending"
    assert proposals.proposal_card(row, get_active_plan(alice.id)) is None


def test_one_unstatable_operation_drops_the_whole_card(
        mobile, bearer, alice, bedrock, lifecycle, monkeypatch):
    headers = bearer(alice)
    real = proposals._one_slot_diff

    def flaky(before, after, kind):
        return (None, None) if kind == "add" else real(before, after, kind)
    monkeypatch.setattr(proposals, "_one_slot_diff", flaky)
    _chat, effect = _stage_v_taper(mobile, headers, bedrock)
    assert effect["pending_confirmation"] is True and effect["proposal_id"]
    assert "proposal" not in effect


def test_the_card_bound_matches_the_batch_limit():
    from app.services.plan_mutation import MAX_BATCH_OPERATIONS
    assert proposals.PROPOSAL_CARD_MAX_CHANGES == MAX_BATCH_OPERATIONS == 12
