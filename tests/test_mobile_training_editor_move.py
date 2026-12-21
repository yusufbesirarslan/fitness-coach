"""#627 native editor ``move``: reorder one occurrence within its own list."""

import json
from datetime import datetime

import pytest

from app.extensions import db
from app.models import PlanMutationRecord, TrainingPlan, WorkoutLog, WorkoutSession
from app.services.plan_mutation import (
    ACTOR_AI_COACH, ACTOR_USER, InvalidMutation, MoveExerciseCommand, MutationContext,
    PLAN_MUTATION_COMMANDS, apply_plan_mutation,
)
from app.services.plan_mutation.fingerprint import COMMAND_TYPES, semantic_fingerprint
from app.services.plan_mutation.service import PlanEditRevision
from app.services.training_generation.plan_schema import WEEKDAYS
from tests.test_mobile_training_editor import (  # noqa: F401
    CURRENT, EDITOR, FACE_PULL, PLANK, RUN, SQUAT, as_owner, exercise, mutate, program,
    revision, save_plan,
)


def ordered_program():
    """Monday holds three distinct rows; Wednesday is a second training day."""
    document = program()
    document["program"][0]["egzersizler"] = [exercise(SQUAT), exercise(PLANK), exercise(FACE_PULL)]
    document["program"][0]["egzersizler"][1].update(
        {"set": 4, "tekrar": "30 sn", "dinlenme": "45 sn", "not": "kept"})
    document["program"][2].update(tip="antrenman", sure_dk=30)
    document["program"][2]["egzersizler"] = [exercise(PLANK), exercise(SQUAT)]
    return document


def day_ids(client, headers, slot=0):
    days = client.get(CURRENT, headers=headers).json["plan"]["days"]
    return [item["exercise_id"] for item in days[slot]["exercises"]]


def stored_program(plan_id):
    db.session.expire_all()
    return json.loads(db.session.get(TrainingPlan, plan_id).plan_data)["program"]


def test_move_reorders_one_occurrence_and_keeps_its_bytes(raw_client, make_user, as_owner):
    owner = make_user("editor-move")
    document = ordered_program()
    plan_id = save_plan(owner.id, document)
    headers = as_owner(owner)

    moved = mutate(raw_client, headers, "move", revision(raw_client, headers), "editor-move-1",
                   position=1, exercise_id=PLANK, to_position=0)
    assert moved.status_code == 200, moved.json
    assert set(moved.json) == {"contract_version", "outcome", "mutation_id",
                               "mutation_version", "reread_required"}
    assert moved.json["outcome"] == "applied"
    assert moved.json["mutation_version"] == 1
    assert moved.headers["Idempotency-Replayed"] == "false"
    assert day_ids(raw_client, headers) == [PLANK, SQUAT, FACE_PULL]

    after = stored_program(plan_id)
    # The moved entry is the same object, byte for byte (rest and notes kept).
    assert after[0]["egzersizler"][0] == document["program"][0]["egzersizler"][1]
    # Nothing else in the week moved.
    assert after[1:] == document["program"][1:]
    record = PlanMutationRecord.query.one()
    assert (record.command_type, record.actor, record.outcome) == ("move_exercise", "user", "applied")

    # Downward move to the end of the list.
    down = mutate(raw_client, headers, "move", revision(raw_client, headers), "editor-move-2",
                  position=0, exercise_id=PLANK, to_position=2)
    assert down.status_code == 200, down.json
    assert day_ids(raw_client, headers) == [SQUAT, FACE_PULL, PLANK]


def test_move_works_on_any_training_day_slot(raw_client, make_user, as_owner):
    owner = make_user("editor-move-any-day")
    plan_id = save_plan(owner.id, ordered_program())
    headers = as_owner(owner)
    moved = mutate(raw_client, headers, "move", revision(raw_client, headers), "editor-move-wed",
                   day_slot=2, position=1, exercise_id=SQUAT, to_position=0)
    assert moved.status_code == 200, moved.json
    assert day_ids(raw_client, headers, 2) == [SQUAT, PLANK]
    assert day_ids(raw_client, headers, 0) == [SQUAT, PLANK, FACE_PULL]
    # A rest day has no rows to move.
    rest = mutate(raw_client, headers, "move", revision(raw_client, headers), "editor-move-rest",
                  day_slot=4, position=0, exercise_id=SQUAT, to_position=0)
    assert rest.status_code == 404
    assert rest.json["error"]["code"] == "TRAINING_EDITOR_TARGET_NOT_FOUND"
    assert stored_program(plan_id)[4]["egzersizler"] == []


def test_same_slot_and_identical_rows_are_a_durable_no_op(raw_client, make_user, as_owner):
    owner = make_user("editor-move-noop")
    plan_id = save_plan(owner.id, program())  # Monday holds two identical squats
    headers = as_owner(owner)
    before = db.session.get(TrainingPlan, plan_id).plan_data
    binding = revision(raw_client, headers)
    for key, fields in (("same", {"position": 1, "to_position": 1}),
                        ("identical", {"position": 0, "to_position": 1})):
        response = mutate(raw_client, headers, "move", binding, f"editor-move-noop-{key}",
                          exercise_id=SQUAT, **fields)
        assert response.status_code == 200, response.json
        assert response.json["outcome"] == "no_op"
        assert response.json["mutation_version"] == 0
    db.session.expire_all()
    plan = db.session.get(TrainingPlan, plan_id)
    assert (plan.plan_data, plan.mutation_version) == (before, 0)
    assert [row.outcome for row in PlanMutationRecord.query.all()] == ["no_op", "no_op"]


def test_move_replays_conflicts_and_refuses_stale_or_invalid_requests(
    app, raw_client, make_user, as_owner,
):
    owner = make_user("editor-move-rules")
    plan_id = save_plan(owner.id, ordered_program())
    headers = as_owner(owner)
    base = revision(raw_client, headers)
    target = {"position": 2, "exercise_id": FACE_PULL}

    for invalid in ({"to_position": -1}, {"to_position": True}, {"to_position": "0"},
                    {"to_position": None}, {"to_position": 32}, {"to_position": 3},
                    {"replacement_id": SQUAT, "to_position": 0}, {"sets": 3, "to_position": 0},
                    {"session": "yoga", "to_position": 0}):
        response = mutate(raw_client, headers, "move", base, "editor-move-invalid",
                          **{**target, **invalid})
        assert response.status_code == 400, (invalid, response.json)
        assert response.json["error"]["code"] == "TRAINING_EDITOR_INVALID_REQUEST"
    missing = mutate(raw_client, headers, "move", base, "editor-move-invalid", **target)
    assert missing.status_code == 400
    wrong = mutate(raw_client, headers, "move", base, "editor-move-wrong",
                   position=2, exercise_id=PLANK, to_position=0)
    assert wrong.json["error"]["code"] == "TRAINING_EDITOR_TARGET_NOT_FOUND"
    assert PlanMutationRecord.query.count() == 0

    first = mutate(raw_client, headers, "move", base, "editor-move-key", to_position=0, **target)
    assert first.status_code == 200, first.json
    replay = mutate(app.test_client(), headers, "move", base, "editor-move-key",
                    to_position=0, **target)
    assert replay.json == first.json
    assert replay.headers["Idempotency-Replayed"] == "true"
    conflict = mutate(raw_client, headers, "move", base, "editor-move-key", to_position=1, **target)
    assert conflict.status_code == 409
    assert conflict.json["error"]["code"] == "TRAINING_EDITOR_IDEMPOTENCY_CONFLICT"
    # A new key from the old revision is stale: the positions it names expired.
    stale = mutate(raw_client, headers, "move", base, "editor-move-stale", to_position=1, **target)
    assert stale.status_code == 409
    assert stale.json["error"]["code"] == "TRAINING_EDITOR_STALE_PLAN"
    assert day_ids(raw_client, headers) == [FACE_PULL, SQUAT, PLANK]
    assert db.session.get(TrainingPlan, plan_id).mutation_version == 1
    assert PlanMutationRecord.query.count() == 1


def test_undo_restores_the_exact_bytes_before_a_move(raw_client, make_user, as_owner):
    owner = make_user("editor-move-undo")
    plan_id = save_plan(owner.id, ordered_program())
    headers = as_owner(owner)
    original = db.session.get(TrainingPlan, plan_id).plan_data
    moved = mutate(raw_client, headers, "move", revision(raw_client, headers), "editor-move-u",
                   position=0, exercise_id=SQUAT, to_position=2)
    assert moved.status_code == 200, moved.json
    body = {**revision(raw_client, headers), "mutation_id": moved.json["mutation_id"]}
    undone = raw_client.post(f"{EDITOR}/undo", json=body,
                             headers={**headers, "Idempotency-Key": "editor-move-undo"})
    assert undone.status_code == 200, undone.json
    assert undone.json["mutation_version"] == 2
    db.session.expire_all()
    assert db.session.get(TrainingPlan, plan_id).plan_data == original


def test_move_is_locked_while_a_workout_is_active(raw_client, make_user, as_owner):
    owner = make_user("editor-move-active")
    owner_id = owner.id
    plan_id = save_plan(owner_id, ordered_program())
    headers = as_owner(owner)
    binding = revision(raw_client, headers)
    before = db.session.get(TrainingPlan, plan_id).plan_data
    db.session.add(WorkoutSession(user_id=owner_id, workout_date="2026-11-21"))
    db.session.commit()
    response = mutate(raw_client, headers, "move", binding, "editor-move-active",
                      position=0, exercise_id=SQUAT, to_position=1)
    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_EDITOR_ACTIVE_WORKOUT"
    db.session.expire_all()
    assert db.session.get(TrainingPlan, plan_id).plan_data == before
    assert PlanMutationRecord.query.count() == 0


def test_move_never_rewrites_completed_workout_records(raw_client, make_user, as_owner):
    owner = make_user("editor-move-history")
    owner_id = owner.id
    headers = as_owner(owner)
    plan_id = save_plan(owner_id, ordered_program())
    session = WorkoutSession(
        user_id=owner_id, status="completed", workout_date="2026-10-01",
        completed_at=datetime(2026, 10, 1), planned_training_plan_id=plan_id,
        prescription_data='{"recorded":"prescription"}', checkpoint_data='{"recorded":"checkpoint"}',
    )
    log = WorkoutLog(user_id=owner_id, exercise_name="Original log", sets=3, reps=8)
    db.session.add_all([session, log])
    db.session.commit()
    session_id, log_id = session.id, log.id

    moved = mutate(raw_client, headers, "move", revision(raw_client, headers), "editor-move-h",
                   position=2, exercise_id=FACE_PULL, to_position=0)
    assert moved.status_code == 200, moved.json
    db.session.expire_all()
    completed = db.session.get(WorkoutSession, session_id)
    assert (completed.status, completed.prescription_data, completed.checkpoint_data) == (
        "completed", '{"recorded":"prescription"}', '{"recorded":"checkpoint"}')
    assert WorkoutSession.query.count() == 1
    assert WorkoutLog.query.count() == 1
    assert db.session.get(WorkoutLog, log_id).exercise_name == "Original log"


def test_legacy_mixed_day_stays_reorderable(raw_client, make_user, as_owner):
    """G4 ruling: a pre-P3A strength day holding misplaced cardio is not locked;
    a reorder neither adds nor drops it."""
    owner = make_user("editor-move-mixed")
    plan_id = save_plan(owner.id, program(equipment="ev", mixed=True))  # [SQUAT, RUN]
    headers = as_owner(owner)
    moved = mutate(raw_client, headers, "move", revision(raw_client, headers), "editor-move-mix",
                   position=1, exercise_id=RUN, to_position=0)
    assert moved.status_code == 200, moved.json
    assert [row["exercise_id"] for row in stored_program(plan_id)[0]["egzersizler"]] == [RUN, SQUAT]


def test_move_inside_a_cardio_session(raw_client, make_user, as_owner):
    from tests.test_g4_cardio_sessions import WALK, _binding, _edit, document, save

    owner = make_user("editor-move-session")
    doc = document(cardio_type="karisik")
    plan_id = save(owner.id, doc)
    headers = as_owner(owner)
    binding, _ = _binding(raw_client, headers)
    added = _edit(raw_client, headers, "add", binding, "move-session-add",
                  session="cardio", exercise_id=WALK, sets=1, reps="10 dk")
    assert added.status_code == 200, added.json
    binding, plan = _binding(raw_client, headers)
    strength = [e["exercise_id"] for e in plan["days"][0]["exercises"]]
    moved = _edit(raw_client, headers, "move", binding, "move-session-move",
                  session="cardio", position=1, exercise_id=WALK, to_position=0)
    assert moved.status_code == 200, moved.json
    _binding_after, plan = _binding(raw_client, headers)
    assert [e["exercise_id"] for e in plan["days"][0]["cardio_session"]["exercises"]] == [WALK, RUN]
    assert [e["exercise_id"] for e in plan["days"][0]["exercises"]] == strength
    # A cardio session move is a different intent from a strength move.
    strength_move = _edit(raw_client, headers, "move", _binding_after, "move-session-strength",
                          position=0, exercise_id=WALK, to_position=1)
    assert strength_move.status_code == 404
    assert stored_program(plan_id)[0]["kardiyo_seansi"]["egzersizler"][0]["exercise_id"] == WALK


def test_move_is_native_editor_only(make_user):
    owner = make_user("editor-move-service")
    save_plan(owner.id, ordered_program())
    command = MoveExerciseCommand(day=WEEKDAYS[0], exercise=SQUAT, position=0, to_position=1)
    for actor in (ACTOR_USER, ACTOR_AI_COACH):
        with pytest.raises(InvalidMutation):
            apply_plan_mutation(owner.id, command, MutationContext(f"move-{actor}", actor=actor))
    assert PlanMutationRecord.query.count() == 0
    # Never part of the Coach's one-tool-per-command surface or proposal kinds.
    assert MoveExerciseCommand not in PLAN_MUTATION_COMMANDS
    assert "move_exercise" not in COMMAND_TYPES.values()


def test_move_fingerprint_binds_source_destination_session_and_revision():
    binding = PlanEditRevision("lineage", 3, "a" * 64)
    base = MoveExerciseCommand(day=WEEKDAYS[0], exercise=SQUAT, position=0, to_position=2)
    digest = semantic_fingerprint(base, editor_revision=binding)
    assert digest == semantic_fingerprint(
        MoveExerciseCommand(day=WEEKDAYS[0], exercise=SQUAT, position=0, to_position=2),
        editor_revision=binding)
    variants = (
        MoveExerciseCommand(day=WEEKDAYS[0], exercise=SQUAT, position=1, to_position=2),
        MoveExerciseCommand(day=WEEKDAYS[0], exercise=SQUAT, position=0, to_position=1),
        MoveExerciseCommand(day=WEEKDAYS[1], exercise=SQUAT, position=0, to_position=2),
        MoveExerciseCommand(day=WEEKDAYS[0], exercise=PLANK, position=0, to_position=2),
        MoveExerciseCommand(day=WEEKDAYS[0], exercise=SQUAT, position=0, to_position=2,
                            session="cardio"),
    )
    digests = {semantic_fingerprint(v, editor_revision=binding) for v in variants}
    assert len(digests) == len(variants) and digest not in digests
    assert digest != semantic_fingerprint(base, editor_revision=PlanEditRevision("lineage", 4, "a" * 64))
