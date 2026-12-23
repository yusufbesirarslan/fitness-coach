"""Founder 12-22 workout lifecycle correction: Complete Workout only.

A session an older client or the retired web left ACTIVE must never block
Complete Workout, and resolving it must never delete or rewrite user data.
"""
from app.extensions import db
from app.models import WorkoutCompletionDay, WorkoutSession
from app.services.workout_session import RETIRED_LIFECYCLE_REASON
from tests.test_g4_cardio_sessions import post
from tests.test_mobile_workout_sessions_api import (  # noqa: F401  (fixtures)
    FIXED_DAY, FIXED_NOW, SESSIONS_PATH, as_mobile,
    owner, plan, seed_legacy_session, sessions_enabled, stranger, workout_ref,
)

FINISH = f"{SESSIONS_PATH}/finish"


def _finish(client, headers, ref):
    return post(client, FINISH, {**headers, "Idempotency-Key": f"finish:{FIXED_DAY}:{ref}"},
                when=FIXED_NOW, json={"workout_ref": ref, "workout_date": FIXED_DAY})


def _legacy(client, headers, ref, owner, **changes):
    # C4 Option B: no route can start a session any more, so legacy state is
    # seeded through the same service commands an older client reached.
    session_ref = seed_legacy_session(client.application, owner, ref)
    row = WorkoutSession.query.filter_by(user_id=owner.id, public_id=session_ref).one()
    for name, value in changes.items():
        setattr(row, name, value)
    db.session.commit()
    kept = (row.public_id, row.checkpoint_revision, row.checkpoint_data, row.started_at)
    db.session.remove()
    return kept


def _assert_preserved_and_today_completed(owner, kept):
    legacy = WorkoutSession.query.filter_by(user_id=owner.id, public_id=kept[0]).one()
    assert legacy.status == "abandoned"
    assert legacy.terminal_reason == RETIRED_LIFECYCLE_REASON
    assert (legacy.public_id, legacy.checkpoint_revision, legacy.checkpoint_data,
            legacy.started_at) == kept
    today = WorkoutSession.query.filter(
        WorkoutSession.user_id == owner.id, WorkoutSession.public_id != kept[0]).one()
    assert (today.status, today.workout_date) == ("completed", FIXED_DAY)
    assert WorkoutCompletionDay.query.filter_by(user_id=owner.id).count() == 1


def test_an_earlier_day_legacy_session_is_preserved_and_today_completes(
        client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    kept = _legacy(client, headers, workout_ref, owner, workout_date="2000-01-01")
    result = _finish(client, headers, workout_ref)
    assert result.status_code == 200, result.json
    assert result.json["outcome"] == "created"
    _assert_preserved_and_today_completed(owner, kept)


def test_a_different_workout_legacy_session_is_preserved_and_today_completes(
        client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    kept = _legacy(client, headers, workout_ref, owner, workout_ref="legacy-other")
    result = _finish(client, headers, workout_ref)
    assert result.status_code == 200, result.json
    _assert_preserved_and_today_completed(owner, kept)


def test_reconciliation_replays_and_never_touches_another_owner(
        client, owner, stranger, as_mobile, workout_ref):
    headers = as_mobile(owner)
    kept = _legacy(client, headers, workout_ref, owner, workout_date="2000-01-01")
    assert _finish(client, headers, workout_ref).status_code == 200
    replay = _finish(client, headers, workout_ref)
    assert replay.status_code == 200 and replay.json["outcome"] == "already_completed"
    _assert_preserved_and_today_completed(owner, kept)
    assert WorkoutSession.query.filter_by(user_id=stranger.id).count() == 0


def test_today_never_offers_resume_or_blocks_on_a_legacy_session(
        client, owner, as_mobile, workout_ref):
    # 1.2.0 has no Resume UI and maps unknown actions to nothing, so a legacy
    # ACTIVE session must leave Today's base action (Complete) untouched.
    from tests.test_g4_cardio_sessions import get
    headers = as_mobile(owner)
    before = get(client, "/api/v1/today", headers, FIXED_NOW).json["today"]
    for changes in ({}, {"workout_date": "2000-01-01"}):
        WorkoutSession.query.filter_by(user_id=owner.id).delete()
        db.session.commit()
        _legacy(client, headers, workout_ref, owner, **changes)
        today = get(client, "/api/v1/today", headers, FIXED_NOW).json["today"]
        assert today["status"] == before["status"] != "in_progress"
        assert today["state"]["action"] == before["state"]["action"]
        assert today["state"]["action"] not in {"resume", "blocked"}
        assert today["state"]["session"] is None
        assert today["state"]["session_state"] == "none"
