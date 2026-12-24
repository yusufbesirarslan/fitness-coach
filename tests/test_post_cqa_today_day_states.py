"""#547 F2 (founder c7251901643): dated scheduled-day states in Today retention.

``GET /api/v1/today`` with ``X-AxisAI-Today-Retention: 1`` adds ONE key to the
existing ``today.retention`` object: ``day_states``. It lists the seven dates
of the same Monday-to-Sunday Istanbul week as ``week_days``, in order, as
``{"date", "state"}``, where state is one of ``DAY_STATES``.

States are decided only by the coverage row in force for each date, the
Istanbul day and the canonical completion claim. Nothing is written, no
history is inferred and no new rule is added:

* ``unknown``: no coverage row in force, or an unreadable row, or the
  plan-start day (no schedule yet), or today/future while there is no plan;
* ``rest``: the schedule says ``dinlenme``;
* ``completed``: a scheduled day with the canonical claim;
* ``open``: today's scheduled day without the claim (until Istanbul midnight);
* ``missed``: a past scheduled day without the claim;
* ``upcoming``: a future scheduled day.

``week_days`` (activity, including G4 add-ons), ``completed_days``,
``week_start``, ``streak_status`` and ``streak_days`` are unchanged. The exact
bodies are pinned in ``tests/fixtures/post_cqa_today_retention_day_states.json``,
which is the WS-B fixture.
"""
import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from app.extensions import db
from app.models import (
    TrainingPlan, TrainingSessionOutcome, WorkoutCompletionDay, WorkoutScheduleCoverage,
)
from app.services import workout_retention
from app.timeutil import APP_TZ, audit_clock
from tests.test_mobile_today_api import (  # noqa: F401  (fixtures)
    TODAY_PATH, as_mobile, mobile_user, other_user, save_plan,
)

FIXTURES = Path(__file__).parent / "fixtures" / "post_cqa_today_retention_day_states.json"
MONDAY = date(2026, 11, 23)
WEEK = [MONDAY + timedelta(days=i) for i in range(7)]
LEGACY_KEYS = {"streak_status", "streak_days", "week_start", "completed_days", "week_days"}
STRENGTH_CARDIO = ["antrenman", "dinlenme", "kardiyo", "antrenman", "dinlenme", "antrenman", "dinlenme"]


def _at(text):
    return datetime.fromisoformat(text).replace(tzinfo=APP_TZ)


def _coverage(owner, effective, schedule, lineage="f2-lineage"):
    db.session.add(WorkoutScheduleCoverage(
        user_id=owner, effective_date=effective, lineage_id=lineage, schedule=schedule))


def _claim(owner, day):
    db.session.add(WorkoutCompletionDay(user_id=owner, date_key=day.isoformat(), proof="none"))


def _g4(owner, day):
    db.session.add(TrainingSessionOutcome(
        user_id=owner, date_key=day.isoformat(), session_kind="cardio", outcome="completed",
        plan_lineage_id="f2-lineage", mutation_version=0))


def _read(client, headers, instant):
    with audit_clock(_at(instant)):
        response = client.get(TODAY_PATH, headers={**headers, "X-AxisAI-Today-Retention": "1"})
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.json["today"]["retention"]


def _seed_covered_week(user, other):
    save_plan(user, today=MONDAY)
    _coverage(user.id, MONDAY - timedelta(days=1), STRENGTH_CARDIO)
    _claim(user.id, WEEK[0])          # strength Monday
    _claim(user.id, WEEK[2])          # dedicated cardio Wednesday (canonical)
    _g4(user.id, WEEK[3])             # Thursday: G4 add-on only
    _claim(other.id, WEEK[3])         # another owner's claim never counts


def _seed_plan_start(user, other):
    save_plan(user, today=WEEK[2])
    # Exactly what ``stage_schedule(starts_plan=True)`` writes: a start row with
    # no schedule and no lineage, then the new plan from tomorrow.
    _coverage(user.id, WEEK[2], None, lineage=None)
    _coverage(user.id, WEEK[3], STRENGTH_CARDIO)  # prospective from tomorrow


def _seed_schedule_change(user, other):
    save_plan(user, today=MONDAY)
    _coverage(user.id, MONDAY, ["antrenman"] * 6 + ["dinlenme"])
    _coverage(user.id, WEEK[3], ["dinlenme"] * 7)  # an edit staged on Wednesday
    _claim(user.id, WEEK[0])


def _seed_no_plan_history(user, other):
    _coverage(user.id, MONDAY, ["antrenman"] * 7)
    _claim(user.id, WEEK[0])                      # plan later removed


def _seed_nothing(user, other):
    pass


SCENARIOS = {
    "covered_week_thursday_noon": (_seed_covered_week, "2026-11-26T12:00:00"),
    "covered_week_after_thursday_midnight": (_seed_covered_week, "2026-11-27T00:00:00"),
    "covered_week_sunday_last_second": (_seed_covered_week, "2026-11-29T23:59:59"),
    "covered_week_next_monday": (_seed_covered_week, "2026-11-30T00:00:00"),
    "plan_start_day": (_seed_plan_start, "2026-11-25T12:00:00"),
    "schedule_change_is_prospective": (_seed_schedule_change, "2026-11-25T12:00:00"),
    "no_plan_keeps_history_only": (_seed_no_plan_history, "2026-11-25T12:00:00"),
    "no_plan_no_coverage": (_seed_nothing, "2026-11-25T12:00:00"),
}


def _expected():
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


def test_fixture_file_covers_exactly_the_scenarios():
    assert set(_expected()) == set(SCENARIOS)


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_route_answers_the_exact_fixture(client, mobile_user, other_user, as_mobile, name):
    seed, instant = SCENARIOS[name]
    seed(mobile_user, other_user)
    db.session.commit()
    expected = _expected()[name]
    assert expected["now_istanbul"] == instant
    retention = _read(client, as_mobile(mobile_user), instant)
    assert retention == expected["retention"]
    assert set(retention) == LEGACY_KEYS | {"day_states"}
    assert [d["date"] for d in retention["day_states"]] == [
        (date.fromisoformat(retention["week_start"]) + timedelta(days=i)).isoformat()
        for i in range(7)]
    assert {d["state"] for d in retention["day_states"]} <= set(workout_retention.DAY_STATES)


def test_legacy_fields_are_exactly_what_they_were_without_day_states(
        client, mobile_user, other_user, as_mobile, monkeypatch):
    _seed_covered_week(mobile_user, other_user)
    db.session.commit()
    retention = _read(client, as_mobile(mobile_user), "2026-11-26T12:00:00")
    # Activity is separate from fulfilment: Thursday's G4 add-on is activity.
    assert retention["week_days"][3] is True
    assert retention["day_states"][3]["state"] == "open"
    assert retention["completed_days"] == sum(retention["week_days"]) == 3
    # The streak is the unchanged _streak over coverage up to today only.
    seen = []
    real = workout_retention._streak

    def spy(today, first, coverage, canonical, has_plan):
        seen.append([row.effective_date for row in coverage])
        return real(today, first, coverage, canonical, has_plan)
    monkeypatch.setattr(workout_retention, "_streak", spy)
    with audit_clock(_at("2026-11-26T12:00:00")):
        workout_retention.project(mobile_user.id, WEEK[3], has_plan=True)
    assert seen == [[MONDAY - timedelta(days=1)]]


def test_without_the_header_the_retention_object_is_still_absent(
        client, mobile_user, other_user, as_mobile):
    _seed_covered_week(mobile_user, other_user)
    db.session.commit()
    with audit_clock(_at("2026-11-26T12:00:00")):
        legacy = client.get(TODAY_PATH, headers=as_mobile(mobile_user))
    assert "retention" not in legacy.json["today"]


def test_tomorrow_staged_row_drives_only_future_dates(mobile_user):
    owner = mobile_user.id
    _coverage(owner, MONDAY, ["antrenman"] * 7)
    _coverage(owner, WEEK[3], ["dinlenme"] * 7)  # staged for Thursday
    _claim(owner, WEEK[2])
    db.session.commit()
    with audit_clock(_at("2026-11-25T12:00:00")):
        states = workout_retention.project(owner, WEEK[2], has_plan=True)["day_states"]
    assert [d["state"] for d in states] == [
        "missed", "missed", "completed", "rest", "rest", "rest", "rest"]


def _first_plan(user):
    """A first plan stored on Wednesday through the real writer."""
    plan = save_plan(user, today=WEEK[2])
    with audit_clock(_at("2026-11-25T12:00:00")):
        workout_retention.stage_schedule(user.id, plan, starts_plan=True)
        db.session.commit()
    return plan


def _streak_of(owner, day):
    body = workout_retention.project(owner, day, has_plan=True)
    return body["streak_status"], body["streak_days"]


def test_first_plan_day_is_a_verified_zero_until_midnight(client, mobile_user, as_mobile):
    _first_plan(mobile_user)
    headers = as_mobile(mobile_user)
    for instant in ("2026-11-25T12:00:00", "2026-11-25T23:59:59"):
        retention = _read(client, headers, instant)
        assert (retention["streak_status"], retention["streak_days"]) == ("verified", 0)
        # Still no claim about the start day's schedule.
        assert retention["day_states"][2]["state"] == "unknown"
    # The next day keeps the pre-existing rule, which already answered 0 here.
    after = _read(client, headers, "2026-11-26T00:00:00")
    assert (after["streak_status"], after["streak_days"]) == ("verified", 0)


def test_first_plan_day_streak_does_not_count_the_unscheduled_day(mobile_user):
    """A workout finished on the start day is activity; it neither adds to the
    streak today nor makes it drop tomorrow."""
    _first_plan(mobile_user)
    _claim(mobile_user.id, WEEK[2])
    db.session.commit()
    today = workout_retention.project(mobile_user.id, WEEK[2], has_plan=True)
    assert (today["streak_status"], today["streak_days"]) == ("verified", 0)
    assert (today["week_days"][2], today["completed_days"]) == (True, 1)
    assert _streak_of(mobile_user.id, WEEK[3]) == ("verified", 0)


def test_first_plan_day_survives_an_edit_or_replacement_on_the_same_day(mobile_user):
    plan = _first_plan(mobile_user)
    with audit_clock(_at("2026-11-25T18:00:00")):
        workout_retention.stage_schedule(mobile_user.id, plan)
        db.session.commit()
    assert _streak_of(mobile_user.id, WEEK[2]) == ("verified", 0)


@pytest.mark.parametrize("name, rows", [
    ("no_row_at_all", []),
    ("unreadable_today", [(WEEK[2], 42, None)]),
    ("empty_schedule_today", [(WEEK[2], [], None)]),
    ("row_of_a_plan_without_schedule", [(WEEK[2], None, "f2-lineage")]),
    ("start_row_is_not_today", [(WEEK[1], None, None)]),
    ("schedule_history_before_today", [(MONDAY, ["antrenman"] * 7, "f2-lineage"),
                                       (WEEK[2], None, None)]),
    ("only_tomorrow", [(WEEK[3], ["antrenman"] * 7, "f2-lineage")]),
])
def test_everything_but_a_proven_first_plan_day_stays_unavailable(mobile_user, name, rows):
    for effective, schedule, lineage in rows:
        _coverage(mobile_user.id, effective, schedule, lineage=lineage)
    db.session.commit()
    assert _streak_of(mobile_user.id, WEEK[2]) == ("unavailable", None)


def test_first_plan_day_without_a_plan_is_no_plan(mobile_user):
    _coverage(mobile_user.id, WEEK[2], None, lineage=None)
    db.session.commit()
    body = workout_retention.project(mobile_user.id, WEEK[2], has_plan=False)
    assert (body["streak_status"], body["streak_days"]) == ("no_plan", None)


def test_a_failed_read_on_the_first_plan_day_is_an_error_never_zero(
        client, mobile_user, as_mobile, monkeypatch):
    _first_plan(mobile_user)

    def broken(*_args, **_kwargs):
        raise RuntimeError("read failed")
    monkeypatch.setattr(workout_retention, "completed_days", broken)
    with audit_clock(_at("2026-11-25T12:00:00")):
        response = client.get(
            TODAY_PATH, headers={**as_mobile(mobile_user), "X-AxisAI-Today-Retention": "1"})
    assert response.status_code == 503
    assert "today" not in response.json


@pytest.mark.parametrize("schedule", [42, ["antrenman"] * 6, ["koşu"] * 7, None])
def test_unreadable_or_unknown_schedules_are_unknown_never_guessed(mobile_user, schedule):
    owner = mobile_user.id
    _coverage(owner, MONDAY, schedule)
    _claim(owner, WEEK[0])
    db.session.commit()
    states = workout_retention.project(owner, WEEK[2], has_plan=True)["day_states"]
    assert [d["state"] for d in states] == ["unknown"] * 7


def test_rest_day_completion_is_activity_not_fulfilment(mobile_user):
    owner = mobile_user.id
    _coverage(owner, MONDAY, ["dinlenme"] * 7)
    _claim(owner, WEEK[1])
    db.session.commit()
    projection = workout_retention.project(owner, WEEK[1], has_plan=True)
    assert projection["day_states"][1] == {"date": WEEK[1].isoformat(), "state": "rest"}
    assert projection["week_days"][1] is True


def test_projection_writes_nothing(mobile_user):
    owner = mobile_user.id
    _coverage(owner, MONDAY, STRENGTH_CARDIO)
    db.session.commit()
    before = (WorkoutScheduleCoverage.query.count(), WorkoutCompletionDay.query.count(),
              TrainingPlan.query.count())
    workout_retention.project(owner, WEEK[3], has_plan=True)
    db.session.rollback()
    assert (WorkoutScheduleCoverage.query.count(), WorkoutCompletionDay.query.count(),
            TrainingPlan.query.count()) == before
