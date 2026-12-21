"""V12-05 × Task 05 P3-1: a granted Training capability really carries a
complete, confirmable multi-day goal transformation ("make my plan V-taper
focused").

Real native routes (``POST /api/v1/coach/messages``,
``POST /api/v1/coach/plan-confirmation``), real Coach pipeline, Bedrock tool
loop, plan read, batch tool, proposal store, confirmation executor and undo;
only the provider is scripted (tests/coach_lifecycle_support.py). Pinned:

1. With the capability granted the model sees the batch tool and the policy
   that routes a goal transformation to it.
2. One turn stages ONE pending proposal carrying every change across three
   training days; the saved plan is unchanged until the user confirms.
3. Confirm applies all of them as one version and one journal row; one undo
   restores the original plan exactly.
4. Unsupported shapes stay refused without a proposal (foundation rebuilds go
   to plan generation; more than 12 changes is refused whole).
"""
import json

import pytest

from app.extensions import db
from app.models import PlanMutationRecord, TrainingPlan
from app.prompts import system
from app.services import coach_plan_tools
from app.services.coach_plan_tools import schemas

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
CHANGES = sum(len(v) for v in V_TAPER.values())


def _plan(owner):
    db.session.expire_all()
    return json.loads(TrainingPlan.query.filter_by(user_id=owner).one().plan_data)


def _day(document, gun):
    return [(e["isim"], e["set"], e["tekrar"])
            for e in next(d for d in document["program"] if d["gun"] == gun)["egzersizler"]]


def _capture(monkeypatch, bedrock):
    seen = []
    create = bedrock.messages.create

    def capture(**kwargs):
        seen.append(({t["name"] for t in kwargs.get("tools") or ()}, str(kwargs.get("system"))))
        return create(**kwargs)
    monkeypatch.setattr(bedrock.messages, "create", capture)
    return seen


def _journal(owner):
    db.session.expire_all()
    return PlanMutationRecord.query.filter_by(user_id=owner).order_by(PlanMutationRecord.id).all()


def test_a_granted_capability_stages_a_complete_v_taper_transformation_and_confirms_it(
        mobile, bearer, alice, bedrock, lifecycle, monkeypatch):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    original = _plan(alice.id)
    seen = _capture(monkeypatch, bedrock)

    turn = bedrock.turn(use(TRAINING_READ), use(BATCH, V_TAPER, id="t2"))
    body = send(mobile, headers, "Programımı V-taper odaklı yap", chat)
    assert len(turn()) == 2

    # 1. the model was offered the batch tool and the transformation policy
    tools, prompt = seen[0]
    assert BATCH in tools and BATCH in coach_plan_tools.PLAN_WRITE_TOOL_NAMES
    assert "V-taper" in prompt and BATCH in prompt

    # 2. one pending proposal with every change; nothing written yet
    effect = body["plan_effects"]["training_plan"]
    assert effect["changed"] is False and effect["pending_confirmation"] is True
    row = latest_proposal(alice.id)
    assert row.status == "pending" and row.command_type == "batch_plan_change"
    assert effect["proposal_id"] == row.public_id
    reply = body["messages"][-1]["text"]
    assert len([line for line in reply.split("\n") if line.startswith("• ")]) == CHANGES
    assert _plan(alice.id) == original and _journal(alice.id) == []

    # 3. confirm: all seven across Mon/Wed/Fri, one version, one journal row
    answer = resolve(mobile, headers, row.public_id, "confirm", chat)
    assert answer.status_code == 200, answer.get_json()
    after = _plan(alice.id)
    assert _day(after, "Pazartesi") == [("Incline Dumbbell Press", 3, "8-12"),
                                        ("Shoulder Press", 4, "10-12"),
                                        ("Dumbbell Lateral Raise", 4, "12-15")]
    assert _day(after, "Çarşamba") == [("Barbell Row", 4, "6-10"), ("Lat Pulldown", 4, "10-12"),
                                       ("Pull-Up", 3, "6-10")]
    assert _day(after, "Cuma") == [("Squat", 3, "5"), ("Cable Lateral Raise", 3, "12-15")]
    assert [r.command_type for r in _journal(alice.id)] == ["batch_plan_change"]

    # one undo restores the original plan exactly
    turn = bedrock.turn(use(schemas.UNDO_TOOL, id="t3"))
    send(mobile, headers, "Son değişikliği geri al", chat)
    turn()
    undo = latest_proposal(alice.id)
    assert undo.command_type == "undo_last_change" and undo.status == "pending"
    assert resolve(mobile, headers, undo.public_id, "confirm", chat).status_code == 200
    assert _plan(alice.id) == original


def test_cancelling_the_transformation_changes_nothing(
        mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    original = _plan(alice.id)
    turn = bedrock.turn(use(BATCH, V_TAPER))
    send(mobile, headers, "Make my plan V-taper focused", chat)
    turn()
    row = latest_proposal(alice.id)
    assert resolve(mobile, headers, row.public_id, "cancel", chat).status_code == 200
    assert _plan(alice.id) == original and _journal(alice.id) == []


def test_more_than_twelve_changes_is_refused_whole_without_a_proposal(
        mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    original = _plan(alice.id)
    too_many = {"update_prescriptions": [
        {"day": "Cuma", "exercise": "Squat", "sets": 3 + i % 2} for i in range(13)]}
    turn = bedrock.turn(use(BATCH, too_many), end("I could not prepare that as one change."))
    body = send(mobile, headers, "Make my plan V-taper focused", chat)
    turn()
    assert body["plan_effects"]["training_plan"]["pending_confirmation"] is False
    assert latest_proposal(alice.id) is None
    assert _plan(alice.id) == original


def test_the_policy_and_schemas_state_the_supported_transformation_and_its_limits():
    policy = system.PLAN_MUTATION_POLICY
    assert "V-taper" in policy and BATCH in policy
    assert "plan üretme akışına" in policy  # foundation rebuilds → plan generation
    batch = next(t for t in schemas.PLAN_MUTATION_TOOL_DEFS if t["name"] == BATCH)
    assert "dönüştürmek" in batch["description"]
    single = [t for t in schemas.PLAN_MUTATION_TOOL_DEFS
              if t["name"] in coach_plan_tools.PLAN_WRITE_TOOL_NAMES and t["name"] != BATCH
              and t["name"] != schemas.UNDO_TOOL]
    assert single and all(BATCH in t["description"] for t in single)
    entry = system.CAPABILITY_REQUEST_ENTRIES[system.CAPABILITY_REQUEST_TRAINING]
    assert "V-taper" in entry
