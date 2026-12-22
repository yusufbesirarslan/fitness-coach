"""Founder 12-22 lean workout logging: optional sets on Complete Workout.

The sets a user logs on Workout Detail arrive once, in the /finish body, and
land on the session that finish creates. No session lifecycle is exposed, no
performance is inferred, and older clients see today's exact response keys.
"""
import json

from app.extensions import db
from app.models import WorkoutCompletionDay, WorkoutSession
from app.services.workout_session import RETIRED_LIFECYCLE_REASON
from tests.test_g4_cardio_sessions import post
from tests.test_mobile_workout_sessions_api import (  # noqa: F401  (fixtures)
    EXERCISE_A, EXERCISE_B, FIXED_DAY, FIXED_NOW, SESSIONS_PATH, _checkpoint,
    _start, as_mobile, live_workout_ref, owner, plan, sessions_enabled, stranger,
    workout_ref,
)

FINISH = f"{SESSIONS_PATH}/finish"
LEGACY_KEYS = {"outcome", "workout_ref", "workout_date"}
OPT_IN_KEYS = LEGACY_KEYS | {"session_ref", "checkpoint_revision"}


def _sets(reps=8, weight=60.0, exercise=EXERCISE_A):
    return [{"exercise_id": exercise,
             "sets": [{"index": 0, "completed": True, "reps": reps, "weight_kg": weight},
                      {"index": 1, "completed": True, "reps": reps - 1, "weight_kg": weight}]}]


def _finish(client, headers, ref, **extra):
    return post(client, FINISH, {**headers, "Idempotency-Key": f"finish:{FIXED_DAY}:{ref}"},
                when=FIXED_NOW,
                json={"workout_ref": ref, "workout_date": FIXED_DAY, **extra})


def _completed(owner):
    rows = WorkoutSession.query.filter_by(user_id=owner.id, status="completed").all()
    assert len(rows) == 1
    return rows[0]


def test_logged_sets_are_stored_on_the_completed_session(client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    result = _finish(client, headers, workout_ref, exercises=_sets())
    assert result.status_code == 200, result.json
    assert set(result.json) == OPT_IN_KEYS
    assert result.json["outcome"] == "created"
    row = _completed(owner)
    assert result.json["session_ref"] == row.public_id
    assert result.json["checkpoint_revision"] == row.checkpoint_revision == 1
    stored = json.loads(row.checkpoint_data)
    assert stored["current_exercise_index"] == 0 and stored["elapsed_seconds"] == 0
    assert stored["exercises"] == [{"exercise_id": EXERCISE_A, "sets": [
        {"index": 0, "completed": True, "reps": 8, "weight_kg": 60.0},
        {"index": 1, "completed": True, "reps": 7, "weight_kg": 60.0}]}]
    assert WorkoutCompletionDay.query.filter_by(user_id=owner.id).count() == 1


def test_logged_sets_appear_in_exercise_history(client, owner, as_mobile, live_workout_ref):
    # Live clock (see live_workout_ref): completion timestamps are column
    # defaults, so a frozen canonical day would look cross-date.
    from app.services.exercise_performance_history import build_exercise_history
    from app.timeutil import app_today
    headers = as_mobile(owner)
    today = app_today().isoformat()
    result = client.post(FINISH, headers={**headers, "Idempotency-Key": f"finish:{today}:live"},
                         json={"workout_ref": live_workout_ref, "workout_date": today,
                               "exercises": _sets()})
    assert result.status_code == 200, result.json
    history = build_exercise_history(owner.id, EXERCISE_A)
    assert len(history.occurrences) == 1


def test_absent_exercises_keeps_the_exact_legacy_contract(client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    result = _finish(client, headers, workout_ref)
    assert result.status_code == 200
    assert set(result.json) == LEGACY_KEYS
    row = _completed(owner)
    assert row.checkpoint_revision == 0 and row.checkpoint_data is None


def test_empty_exercises_stores_nothing_but_returns_the_session(client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    result = _finish(client, headers, workout_ref, exercises=[])
    assert result.status_code == 200
    assert set(result.json) == OPT_IN_KEYS
    row = _completed(owner)
    assert result.json["session_ref"] == row.public_id
    assert result.json["checkpoint_revision"] == 0
    assert row.checkpoint_data is None


def test_replay_returns_the_first_result_and_never_applies_new_sets(
        client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    first = _finish(client, headers, workout_ref, exercises=_sets(reps=8))
    replay = _finish(client, headers, workout_ref, exercises=_sets(reps=12))
    assert replay.status_code == 200
    assert replay.json["outcome"] == "already_completed"
    assert set(replay.json) == OPT_IN_KEYS
    assert (replay.json["session_ref"], replay.json["checkpoint_revision"]) == (
        first.json["session_ref"], first.json["checkpoint_revision"])
    assert json.loads(_completed(owner).checkpoint_data)["exercises"][0]["sets"][0]["reps"] == 8
    legacy_replay = _finish(client, headers, workout_ref)
    assert set(legacy_replay.json) == LEGACY_KEYS


def test_invalid_sets_are_refused_and_nothing_is_written(client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    bad = [
        [{"exercise_id": "ex_not_in_this_workout", "sets": []}],
        [{"exercise_id": EXERCISE_A, "sets": [{"index": 0, "reps": 8, "weight_kg": 60.0}]}],
        [{"exercise_id": EXERCISE_A, "sets": [
            {"index": 0, "completed": True, "reps": 5000, "weight_kg": 60.0}]}],
        _sets() + _sets(),
        {"exercise_id": EXERCISE_A},
    ]
    for exercises in bad:
        result = _finish(client, headers, workout_ref, exercises=exercises)
        assert result.status_code == 400, (exercises, result.json)
    extra = _finish(client, headers, workout_ref, exercises=[], current_exercise_index=0)
    assert extra.status_code == 400
    assert WorkoutSession.query.filter_by(user_id=owner.id).count() == 0
    assert WorkoutCompletionDay.query.filter_by(user_id=owner.id).count() == 0


def test_same_day_legacy_session_plus_new_sets_keeps_both(client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    legacy_ref = _start(client, headers, workout_ref).json["session"]["session_ref"]
    assert _checkpoint(client, headers, legacy_ref, 0, "legacy-checkpoint").status_code == 200
    legacy_before = WorkoutSession.query.filter_by(public_id=legacy_ref).one().checkpoint_data
    db.session.remove()
    result = _finish(client, headers, workout_ref, exercises=_sets(exercise=EXERCISE_B))
    assert result.status_code == 200, result.json
    legacy = WorkoutSession.query.filter_by(public_id=legacy_ref).one()
    assert legacy.status == "abandoned"
    assert legacy.terminal_reason == RETIRED_LIFECYCLE_REASON
    assert legacy.checkpoint_data == legacy_before
    fresh = _completed(owner)
    assert fresh.public_id == result.json["session_ref"] != legacy_ref
    assert json.loads(fresh.checkpoint_data)["exercises"][0]["exercise_id"] == EXERCISE_B


def test_same_day_legacy_session_without_new_sets_completes_it(client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    legacy_ref = _start(client, headers, workout_ref).json["session"]["session_ref"]
    assert _checkpoint(client, headers, legacy_ref, 0, "legacy-checkpoint").status_code == 200
    db.session.remove()
    result = _finish(client, headers, workout_ref, exercises=[])
    assert result.status_code == 200, result.json
    assert result.json["session_ref"] == legacy_ref
    assert result.json["checkpoint_revision"] == 1
    assert _completed(owner).public_id == legacy_ref


def test_another_owner_is_never_touched(client, owner, stranger, as_mobile, workout_ref):
    headers = as_mobile(owner)
    assert _finish(client, headers, workout_ref, exercises=_sets()).status_code == 200
    assert WorkoutSession.query.filter_by(user_id=stranger.id).count() == 0
