"""#547 F-CQA-01: a dedicated cardio day completes through the canonical claim.

Founder direction (2026-11-29): a dedicated cardio day is a scheduled workout
day. Its direct finish goes through the SAME ``finish_workout`` →
``start_session`` → ``complete_workout`` authority as a strength day, so the
streak and the weekly count see it. A G4 add-on cardio session keeps its own
outcome command and can never claim the day.
"""
from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models import (
    TrainingPlan, WorkoutCompletionDay, WorkoutScheduleCoverage, WorkoutSession,
)
from app.services import workout_retention
from app.services.mobile_workout_sessions.service import FINISHABLE_KINDS
from app.timeutil import APP_TZ, audit_clock
from tests.test_g4_cardio_sessions import (  # noqa: F401
    CURRENT, MONDAY, SESSIONS, TUESDAY, as_owner, document, get, post, save,
)
from tests.test_mobile_workout_sessions_api import (  # noqa: F401
    SESSIONS_PATH, sessions_enabled,
)

FINISH = f"{SESSIONS_PATH}/finish"
WEDNESDAY_MIDNIGHT = datetime(2026, 11, 25, 0, 0, 1, tzinfo=APP_TZ)


def finish(client, headers, ref, when, day=None):
    day = day or when.date().isoformat()
    return post(client, FINISH, {**headers, "Idempotency-Key": f"cqa01:{day}:{ref}"},
                when=when, json={"workout_ref": ref, "workout_date": day})


def _plan(client, headers, when):
    return get(client, CURRENT, headers, when=when, include_sessions="1").json["plan"]


def _stage_schedule_from_monday(user_id):
    # The plan in these tests is inserted directly, so capture its schedule the
    # way a canonical plan start does. Coverage is prospective: the start day
    # itself is unknown (``schedule`` None, never a fabricated streak) and the
    # schedule applies from the next Istanbul midnight - so start on Sunday.
    with audit_clock(MONDAY - timedelta(days=1)):
        plan = TrainingPlan.query.filter_by(user_id=user_id).one()
        workout_retention.stage_schedule(user_id, plan, starts_plan=True)
        db.session.commit()


def test_finishable_kinds_are_exactly_strength_and_dedicated_cardio():
    assert FINISHABLE_KINDS == frozenset({"training", "cardio"})


def test_dedicated_cardio_day_finishes_once_through_the_canonical_claim(
        raw_client, make_user, as_owner):
    user = make_user("cqa01-cardio")
    user_id = user.id
    save(user_id, document())
    headers = as_owner(user)
    tuesday = _plan(raw_client, headers, TUESDAY)["days"][1]
    assert tuesday["kind"] == "cardio" and tuesday["cardio_session"] is None

    first = finish(raw_client, headers, tuesday["workout_ref"], TUESDAY)
    assert first.status_code == 200, first.json
    assert first.json["outcome"] == "created"
    replay = finish(raw_client, headers, tuesday["workout_ref"], TUESDAY)
    assert replay.status_code == 200
    assert replay.json["outcome"] == "already_completed"

    claims = WorkoutCompletionDay.query.filter_by(user_id=user_id).all()
    assert [(c.date_key, c.proof) for c in claims] == [(TUESDAY.date().isoformat(), "none")]
    assert WorkoutSession.query.filter_by(user_id=user_id).count() == 1
    progress = _plan(raw_client, headers, TUESDAY)["today_progress"]
    assert progress["status"] == "complete"
    assert [s["kind"] for s in progress["sessions"]] == ["cardio"]


def test_other_weekday_rest_day_and_late_date_cannot_claim(
        raw_client, make_user, as_owner):
    user = make_user("cqa01-refusals")
    user_id = user.id
    save(user_id, document())
    headers = as_owner(user)
    days = _plan(raw_client, headers, TUESDAY)["days"]
    # Monday's strength ref on Tuesday, and Wednesday (rest) has no ref at all.
    assert finish(raw_client, headers, days[0]["workout_ref"], TUESDAY).status_code == 409
    assert days[2]["kind"] == "rest" and days[2]["workout_ref"] is None
    # Tuesday's workout after the Istanbul day closed: the date is no longer current.
    late = finish(raw_client, headers, days[1]["workout_ref"], WEDNESDAY_MIDNIGHT,
                  day=TUESDAY.date().isoformat())
    assert late.status_code == 409
    assert WorkoutCompletionDay.query.filter_by(user_id=user_id).count() == 0
    assert WorkoutSession.query.filter_by(user_id=user_id).count() == 0


def test_foreign_owner_cannot_finish_a_cardio_day(raw_client, make_user, as_owner):
    owner, stranger = make_user("cqa01-owner"), make_user("cqa01-stranger")
    owner_id, stranger_id = owner.id, stranger.id
    save(owner_id, document())
    save(stranger_id, document())
    owner_headers, stranger_headers = as_owner(owner), as_owner(stranger)
    ref = _plan(raw_client, owner_headers, TUESDAY)["days"][1]["workout_ref"]
    foreign = finish(raw_client, stranger_headers, ref, TUESDAY)
    assert foreign.status_code in (404, 409)
    assert WorkoutCompletionDay.query.count() == 0


def test_g4_add_on_counts_weekly_but_only_the_canonical_claim_holds_the_streak(
        raw_client, make_user, as_owner):
    user = make_user("cqa01-retention")
    user_id = user.id
    save(user_id, document())
    _stage_schedule_from_monday(user_id)
    headers = as_owner(user)
    monday = _plan(raw_client, headers, MONDAY)["days"][0]
    # Monday: only the G4 add-on is answered; the strength day is not finished.
    answered = post(raw_client, f"{SESSIONS}/{monday['cardio_session']['workout_ref']}/complete",
                    headers, when=MONDAY)
    assert answered.status_code == 200
    tuesday = _plan(raw_client, headers, TUESDAY)["days"][1]
    assert finish(raw_client, headers, tuesday["workout_ref"], TUESDAY).status_code == 200

    db.session.remove()
    with audit_clock(TUESDAY):
        view = workout_retention.project(user_id, TUESDAY.date(), has_plan=True)
    # Weekly: Monday (G4 activity) + Tuesday (canonical) = 2 distinct dates.
    assert view["completed_days"] == 2
    assert view["week_days"][:3] == [True, True, False]
    # Streak: Tuesday's dedicated cardio counts; Monday's unfinished strength
    # day (G4 alone cannot satisfy it) ends the sequence there.
    assert (view["streak_status"], view["streak_days"]) == ("verified", 1)


def test_dedicated_cardio_holds_the_streak_and_rest_stays_neutral(
        raw_client, make_user, as_owner):
    user = make_user("cqa01-streak")
    user_id = user.id
    save(user_id, document())
    _stage_schedule_from_monday(user_id)
    headers = as_owner(user)
    monday = _plan(raw_client, headers, MONDAY)["days"][0]
    assert finish(raw_client, headers, monday["workout_ref"], MONDAY).status_code == 200
    tuesday = _plan(raw_client, headers, TUESDAY)["days"][1]
    assert finish(raw_client, headers, tuesday["workout_ref"], TUESDAY).status_code == 200
    db.session.remove()
    wednesday = TUESDAY + timedelta(days=1)
    with audit_clock(wednesday):
        view = workout_retention.project(user_id, wednesday.date(), has_plan=True)
    # Wednesday is a rest day: neutral, neither counted nor breaking. Monday
    # (strength) + Tuesday (dedicated cardio) both count; Sunday is the plan's
    # unknown start day, so the verified segment ends there.
    assert (view["streak_status"], view["streak_days"]) == ("verified", 2)
    assert view["completed_days"] == 2
    coverage = WorkoutScheduleCoverage.query.filter_by(user_id=user_id).count()
    assert coverage == 2  # prospective capture only; nothing fabricated historically
