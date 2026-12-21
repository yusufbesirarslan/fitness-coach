"""#629 streak rule: a day counts on a workout, a cardio session or a food log.

``GET /api/v1/today`` with ``X-AxisAI-Today-Retention: 2`` returns the same
``today.retention`` object as ``1`` plus two keys (``streak_rule``,
``counted_days``) and computes ``streak_status``/``streak_days`` with the
activity rule. Header ``1`` (shipped builds) is unchanged byte for byte.
"""
from datetime import date, datetime, timedelta

import pytest

from app.extensions import db
from app.models import (
    MealLog, TrainingSessionOutcome, WeeklyCheckIn, WorkoutCompletionDay, WorkoutScheduleCoverage,
)
from app.services import workout_retention
from app.timeutil import APP_TZ, audit_clock
from tests.test_mobile_today_api import (  # noqa: F401  (fixtures)
    TODAY_PATH, as_mobile, mobile_user, other_user, save_plan,
)

MONDAY = date(2026, 12, 14)
WEEK = [MONDAY + timedelta(days=i) for i in range(7)]
THURSDAY_NOON = "2026-12-17T12:00:00"
LEGACY_KEYS = {"streak_status", "streak_days", "week_start", "completed_days",
               "week_days", "day_states"}


def _at(text):
    return datetime.fromisoformat(text).replace(tzinfo=APP_TZ)


def _workout(owner, day):
    db.session.add(WorkoutCompletionDay(user_id=owner, date_key=day.isoformat(), proof="none"))


def _cardio(owner, day, outcome="completed"):
    db.session.add(TrainingSessionOutcome(
        user_id=owner, date_key=day.isoformat(), session_kind="cardio", outcome=outcome,
        plan_lineage_id="s629-lineage", mutation_version=0))


def _food(owner, day, label="Günlük"):
    db.session.add(MealLog(user_id=owner, ogun=label, yemekler="yoğurt", kalori=120,
                           protein=8, karb=10, yag=4, tarih=day.isoformat(), source="manual"))


def _weight_checkin(owner, day):
    db.session.add(WeeklyCheckIn(user_id=owner, weight=80.0, yogunluk=3,
                                 created_at=datetime(day.year, day.month, day.day, 9, 0)))


def _read(client, headers, instant=THURSDAY_NOON, value="2"):
    with audit_clock(_at(instant)):
        response = client.get(TODAY_PATH, headers={**headers, "X-AxisAI-Today-Retention": value})
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.json["today"]["retention"]


def test_workout_cardio_and_food_each_count_a_day(client, mobile_user, other_user, as_mobile):
    owner = mobile_user.id
    _workout(owner, WEEK[0])            # Monday: strength workout
    _cardio(owner, WEEK[1])             # Tuesday: completed cardio session
    _food(owner, WEEK[2])               # Wednesday: rest day with a food log
    _food(owner, WEEK[3], "Kahvaltı")   # Thursday: food logged with a legacy slot
    _workout(other_user.id, WEEK[0] - timedelta(days=1))  # another owner never counts
    db.session.commit()
    retention = _read(client, as_mobile(mobile_user))
    assert set(retention) == LEGACY_KEYS | {"streak_rule", "counted_days"}
    assert retention["streak_rule"] == "workout_cardio_food"
    assert retention["counted_days"] == [True, True, True, True, False, False, False]
    assert retention["streak_days"] == 4
    assert retention["streak_status"] == "verified"


@pytest.mark.parametrize("activity", [_workout, _cardio, _food])
def test_another_users_activity_never_counts(
        client, mobile_user, other_user, as_mobile, activity):
    _food(mobile_user.id, WEEK[3])
    activity(other_user.id, WEEK[2])    # would extend the streak and light Wednesday
    db.session.commit()
    retention = _read(client, as_mobile(mobile_user))
    assert retention["counted_days"] == [False, False, False, True, False, False, False]
    assert retention["streak_days"] == 1


def test_an_empty_day_resets_the_streak(client, mobile_user, as_mobile):
    owner = mobile_user.id
    for day in (WEEK[0] - timedelta(days=3), WEEK[0] - timedelta(days=2), WEEK[0]):
        _food(owner, day)
    # Sunday before (WEEK[0]-1) is empty, Tuesday is empty.
    _workout(owner, WEEK[2])
    _food(owner, WEEK[3])
    db.session.commit()
    retention = _read(client, as_mobile(mobile_user))
    assert retention["counted_days"][:4] == [True, False, True, True]
    assert retention["streak_days"] == 2


def test_today_open_keeps_yesterdays_streak_until_midnight(client, mobile_user, as_mobile):
    owner = mobile_user.id
    _food(owner, WEEK[1])
    _workout(owner, WEEK[2])
    db.session.commit()
    headers = as_mobile(mobile_user)
    retention = _read(client, headers)
    assert retention["counted_days"][3] is False       # Thursday not counted yet
    assert retention["streak_days"] == 2              # ...but not reset either
    # Friday morning: Thursday ended empty, so the streak is 0.
    assert _read(client, headers, "2026-12-18T00:00:00")["streak_days"] == 0


@pytest.mark.parametrize("seed", ["weight_checkin", "skipped_cardio"])
def test_weight_checkins_and_unfinished_cardio_never_count(client, mobile_user, as_mobile, seed):
    owner = mobile_user.id
    if seed == "weight_checkin":
        _weight_checkin(owner, WEEK[3])
        mobile_user.weight = 81.0
    else:
        _cardio(owner, WEEK[3], outcome="skipped")
    db.session.commit()
    retention = _read(client, as_mobile(mobile_user))
    assert retention["counted_days"] == [False] * 7
    assert retention["streak_days"] == 0


def test_no_plan_still_has_an_activity_streak(client, mobile_user, as_mobile):
    owner = mobile_user.id
    _food(owner, WEEK[2])
    _food(owner, WEEK[3])
    db.session.commit()
    retention = _read(client, as_mobile(mobile_user))
    assert retention["streak_status"] == "verified"
    assert retention["streak_days"] == 2


def test_future_days_are_never_counted(client, mobile_user, as_mobile):
    owner = mobile_user.id
    _food(owner, WEEK[5])   # a row dated Saturday (clock skew / import) is not counted on Thursday
    db.session.commit()
    assert _read(client, as_mobile(mobile_user))["counted_days"][5] is False


def test_streak_reaching_the_lookback_is_a_lower_bound(mobile_user):
    owner = mobile_user.id
    today = WEEK[3]
    for offset in range(workout_retention.LOOKBACK_DAYS):
        _food(owner, today - timedelta(days=offset))
    db.session.commit()
    with audit_clock(_at(THURSDAY_NOON)):
        projection = workout_retention.project(owner, today, has_plan=False, activity_streak=True)
    assert projection["streak_status"] == "bounded"
    assert projection["streak_days"] == workout_retention.LOOKBACK_DAYS


def test_header_one_is_the_shipped_schedule_streak_byte_for_byte(
        client, mobile_user, as_mobile, monkeypatch):
    owner = mobile_user.id
    save_plan(mobile_user, today=MONDAY)
    db.session.add(WorkoutScheduleCoverage(
        user_id=owner, effective_date=MONDAY - timedelta(days=1), lineage_id="s629",
        schedule=["antrenman", "dinlenme", "antrenman", "antrenman", "dinlenme",
                  "antrenman", "dinlenme"]))
    _workout(owner, WEEK[0])
    _food(owner, WEEK[1])
    _food(owner, WEEK[2])
    db.session.commit()
    headers = as_mobile(mobile_user)
    shipped = _read(client, headers, value="1")
    assert set(shipped) == LEGACY_KEYS
    # Schedule rule: Wednesday's training day has no workout claim → reset;
    # food never counts there.
    assert shipped["streak_days"] == 0
    activity = _read(client, headers, value="2")
    assert {k: activity[k] for k in ("week_start", "completed_days", "week_days", "day_states")} == {
        k: shipped[k] for k in ("week_start", "completed_days", "week_days", "day_states")}
    assert activity["streak_days"] == 3

    called = []
    monkeypatch.setattr(workout_retention, "_activity_days",
                        lambda *a: called.append(a) or set())
    _read(client, headers, value="1")
    assert called == []   # header 1 issues no activity read at all


@pytest.mark.parametrize("value", ["3", "0", "true", "2 ", "1,2"])
def test_other_header_values_are_refused(client, mobile_user, as_mobile, value):
    with audit_clock(_at(THURSDAY_NOON)):
        response = client.get(TODAY_PATH, headers={**as_mobile(mobile_user),
                                                   "X-AxisAI-Today-Retention": value})
    assert response.status_code == 400
    assert response.json["error"]["code"] == "TODAY_INVALID_REQUEST"


def test_activity_read_is_three_bounded_statements(mobile_user):
    from sqlalchemy import event
    statements = []

    def capture(conn, cursor, statement, *args):
        statements.append(statement)
    engine = db.engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        workout_retention._activity_days(mobile_user.id, WEEK[0], WEEK[3])
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(statements) == 3
    assert not any("weekly_check_in" in s for s in statements)
