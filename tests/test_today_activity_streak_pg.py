"""#629 activity streak on real PostgreSQL.

The rule reads three tables with string date keys (``BETWEEN`` on VARCHAR,
``DISTINCT``, the ``completed_days`` UNION). SQLite agrees on these by
accident of its loose typing, so the projection is also proved on PostgreSQL,
including a food log committed by a concurrent writer mid-week.
"""
import os
import threading
from datetime import date, timedelta

import pytest
import sqlalchemy as sa


pytestmark = pytest.mark.pg_concurrency

if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip(
        "set FITX_PG_CONCURRENCY_TEST=1 with a disposable PG_TEST_DATABASE_URL",
        allow_module_level=True,
    )

MONDAY = date(2026, 12, 14)


@pytest.fixture
def pg_streak_app():
    url = os.environ.get("PG_TEST_DATABASE_URL", "")
    if not url.startswith(("postgresql://", "postgresql+psycopg2://")):
        pytest.skip("PG_TEST_DATABASE_URL must name a disposable PostgreSQL database")
    probe = sa.create_engine(url)
    try:
        with probe.connect() as connection:
            connection.execute(sa.text("SELECT 1"))
    except Exception:
        pytest.skip("disposable PostgreSQL database is not reachable")
    finally:
        probe.dispose()

    from flask import Flask
    from app.extensions import db
    from app.models import User

    app = Flask("today-activity-streak-pg")
    app.config.update(TESTING=True, SECRET_KEY="disposable-pg-streak-test",
                      SQLALCHEMY_DATABASE_URI=url, SQLALCHEMY_TRACK_MODIFICATIONS=False)
    db.init_app(app)
    with app.app_context():
        db.drop_all()
        db.create_all()
        owners = []
        for name in ("pg-streak", "pg-streak-other"):
            user = User(username=name, email=f"{name}@example.invalid", cognito_sub=f"{name}-sub")
            db.session.add(user)
            owners.append(user)
        db.session.commit()
        ids = [user.id for user in owners]
    try:
        yield app, ids
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()
            db.drop_all()


def _seed(owner, other):
    from app.extensions import db
    from app.models import (
        MealLog, TrainingSessionOutcome, WeeklyCheckIn, WorkoutCompletionDay,
    )
    db.session.add(WorkoutCompletionDay(user_id=owner, date_key=MONDAY.isoformat(), proof="none"))
    db.session.add(TrainingSessionOutcome(
        user_id=owner, date_key=(MONDAY + timedelta(days=1)).isoformat(), session_kind="cardio",
        outcome="completed", plan_lineage_id="pg", mutation_version=0))
    for label in ("Günlük", "Kahvaltı"):  # two rows on one day count it once
        db.session.add(MealLog(user_id=owner, ogun=label, yemekler="x", kalori=1, protein=0,
                               karb=0, yag=0, tarih=(MONDAY + timedelta(days=2)).isoformat(),
                               source="manual"))
    db.session.add(TrainingSessionOutcome(
        user_id=owner, date_key=(MONDAY + timedelta(days=4)).isoformat(), session_kind="cardio",
        outcome="skipped", plan_lineage_id="pg", mutation_version=0))
    db.session.add(WeeklyCheckIn(user_id=owner, weight=80.0, yogunluk=3))
    db.session.add(MealLog(user_id=other, ogun="Günlük", yemekler="x", kalori=1, protein=0,
                           karb=0, yag=0, tarih=(MONDAY + timedelta(days=3)).isoformat(),
                           source="manual"))
    db.session.commit()


def test_activity_projection_on_postgresql(pg_streak_app):
    from app.services import workout_retention
    app, (owner, other) = pg_streak_app
    with app.app_context():
        _seed(owner, other)
        thursday = MONDAY + timedelta(days=3)
        projection = workout_retention.project(owner, thursday, has_plan=False,
                                               activity_streak=True)
        assert projection["counted_days"] == [True, True, True, False, False, False, False]
        assert projection["streak_days"] == 3        # today open, Mon–Wed counted
        assert projection["streak_status"] == "verified"
        saturday = MONDAY + timedelta(days=5)
        # Thursday and Friday ended empty (skipped cardio, check-in never count).
        assert workout_retention.project(owner, saturday, has_plan=False,
                                         activity_streak=True)["streak_days"] == 0


def test_a_concurrently_committed_food_log_counts_on_the_next_read(pg_streak_app):
    """A Today read that started before another request committed a food log
    counts it on the next read (READ COMMITTED, no cache, no stored streak)."""
    from app.extensions import db
    from app.models import MealLog
    from app.services import workout_retention
    app, (owner, _other) = pg_streak_app
    thursday = MONDAY + timedelta(days=3)
    started, committed = threading.Event(), threading.Event()
    outcome = {}

    def writer():
        with app.app_context():
            started.wait(timeout=10)
            db.session.add(MealLog(user_id=owner, ogun="Günlük", yemekler="x", kalori=1,
                                   protein=0, karb=0, yag=0, tarih=thursday.isoformat(),
                                   source="manual"))
            db.session.commit()
            db.session.remove()
            committed.set()

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    with app.app_context():
        outcome["before"] = workout_retention.project(
            owner, thursday, has_plan=False, activity_streak=True)["counted_days"][3]
        db.session.rollback()
        started.set()
        assert committed.wait(timeout=10)
        outcome["after"] = workout_retention.project(
            owner, thursday, has_plan=False, activity_streak=True)
        db.session.remove()
    thread.join(timeout=10)
    assert outcome["before"] is False
    assert outcome["after"]["counted_days"][3] is True
    assert outcome["after"]["streak_days"] == 1
