"""#547 F-FQA-08: the Progress ``weekly[]`` contract the client filters on.

No backend change. The founder wants at most four displayed weeks, each one
holding real qualifying workout logs, with real chronological labels and no
fabricated empty history. ``GET /progress/summary`` already provides that:
exactly ``SUMMARY_WEEKS`` (4) trailing 7-day Istanbul windows, oldest first,
each with its ``start`` day and an ``active`` flag that is true only when the
window holds a logged training day. These tests pin it so the client-side
filter (``active == true``, label ``start``..``start + 6``) stays truthful.
"""
from datetime import date, timedelta

import pytest

from app.extensions import db
from app.models import WorkoutLog
from app.services.progress_summary import build_progress_summary
from app.services.progress_summary.payload import progress_summary_payload
from tests.test_g4_cardio_sessions import as_owner  # noqa: F401  (fixture)
from tests.test_mobile_progress_summary_api import _workout

END = date(2026, 11, 29)          # a Sunday; windows end ON this day
STARTS = [END - timedelta(days=27 - 7 * i) for i in range(4)]  # oldest first


def _weekly(user_id):
    return progress_summary_payload(build_progress_summary(user_id, end_day=END))["weekly"]


@pytest.mark.parametrize("logged_weeks", [
    (), (3,), (0, 3), (0, 1, 3), (0, 1, 2, 3), (1,), (0, 2)])
def test_only_logged_windows_are_active_and_labels_are_real_days(
        app, make_user, logged_weeks):
    user = make_user(f"fqa08-{'-'.join(map(str, logged_weeks)) or 'none'}")
    for index in logged_weeks:
        _workout(user.id, STARTS[index] + timedelta(days=2))
    db.session.commit()
    weekly = _weekly(user.id)
    assert [w["start"] for w in weekly] == [d.isoformat() for d in STARTS]
    assert [w["active"] for w in weekly] == [i in logged_weeks for i in range(4)]
    for index, week in enumerate(weekly):
        assert (week["sessions"] > 0) is week["active"]
        if not week["active"]:
            assert (week["sessions"], week["volume_kg"]) == (0, 0.0)
    # What the client shows: active windows only, chronological, at most four.
    shown = [w["start"] for w in weekly if w["active"]]
    assert shown == [STARTS[i].isoformat() for i in sorted(logged_weeks)]


def test_windows_are_trailing_istanbul_weeks_ending_today_not_calendar_weeks(app, make_user):
    user = make_user("fqa08-edges")
    _workout(user.id, END)                         # today: newest window
    _workout(user.id, STARTS[3] - timedelta(days=1))  # day before: previous window
    _workout(user.id, STARTS[0] - timedelta(days=1))  # outside the 4-week horizon
    db.session.commit()
    weekly = _weekly(user.id)
    assert [w["active"] for w in weekly] == [False, False, True, True]
    assert sum(w["sessions"] for w in weekly) == 2  # the 29th day back is never searched


def test_several_sessions_on_one_day_count_once_and_deletion_empties_the_window(
        app, make_user):
    user = make_user("fqa08-dedupe")
    day = STARTS[2] + timedelta(days=1)
    for _ in range(3):
        _workout(user.id, day)
    db.session.commit()
    assert _weekly(user.id)[2]["sessions"] == 1
    WorkoutLog.query.filter_by(user_id=user.id).delete()
    db.session.commit()
    assert [w["active"] for w in _weekly(user.id)] == [False] * 4


# ── #547 F3 (founder c7251901643): marker-only weeks ──────────────────────
# A genuine canonical workout/cardio completion without exercise entries is a
# logged week. The canonical completion writes one WORKOUT_COMPLETION_MARKER row
# and nothing else; ``session_count`` counts its day, while volume and sets
# skip markers, so nothing is fabricated.


@pytest.mark.parametrize("marker_weeks", [(3,), (0, 2), (1,), (0, 1, 2, 3)])
def test_marker_only_windows_are_active_with_no_fabricated_volume(
        app, make_user, marker_weeks):
    user = make_user(f"f3-marker-{'-'.join(map(str, marker_weeks))}")
    for index in marker_weeks:
        _workout(user.id, STARTS[index] + timedelta(days=3), marker=True)
    db.session.commit()
    weekly = _weekly(user.id)
    assert [w["start"] for w in weekly] == [d.isoformat() for d in STARTS]
    assert [w["active"] for w in weekly] == [i in marker_weeks for i in range(4)]
    assert all((w["sessions"], w["volume_kg"]) == ((1, 0.0) if w["active"] else (0, 0.0))
               for w in weekly)
    shown = [w["start"] for w in weekly if w["active"]]
    assert shown == [STARTS[i].isoformat() for i in sorted(marker_weeks)]


def test_marker_and_entries_on_one_day_count_once_and_volume_is_entries_only(
        app, make_user):
    user = make_user("f3-marker-mixed")
    day = STARTS[1] + timedelta(days=2)
    _workout(user.id, day, marker=True)
    _workout(user.id, day, volume=750.0)
    _workout(user.id, STARTS[2], marker=True)  # a separate marker-only week
    db.session.commit()
    weekly = _weekly(user.id)
    assert [(w["active"], w["sessions"], w["volume_kg"]) for w in weekly] == [
        (False, 0, 0.0), (True, 1, 750.0), (True, 1, 0.0), (False, 0, 0.0)]


def test_plan_only_and_g4_outcome_only_never_make_a_week_active(app, make_user):
    from app.models import TrainingSessionOutcome
    from tests.test_g4_cardio_sessions import document, save
    user = make_user("f3-plan-only")
    save(user.id, document())
    db.session.add(TrainingSessionOutcome(
        user_id=user.id, date_key=(END - timedelta(days=1)).isoformat(),
        session_kind="cardio", outcome="completed",
        plan_lineage_id="f3-lineage", mutation_version=0))
    db.session.commit()
    assert [w["active"] for w in _weekly(user.id)] == [False] * 4
    assert WorkoutLog.query.filter_by(user_id=user.id).count() == 0


def test_genuine_canonical_cardio_finish_without_entries_is_an_active_week(
        app, raw_client, make_user, as_owner):
    from app.models import WORKOUT_COMPLETION_MARKER
    from app.services.training_history import fetch_workout_entries
    from app.services.training_history.analysis import total_sets, total_volume
    from app.timeutil import app_date_of
    from tests.test_post_cqa_cardio_day_completion import TUESDAY, _plan, finish
    from tests.test_g4_cardio_sessions import document, save
    app.config["FITX_WORKOUT_SESSIONS_ENABLED"] = True  # the PD3 finish route
    user = make_user("f3-canonical-cardio")
    user_id = user.id
    save(user_id, document())
    headers = as_owner(user)
    tuesday = _plan(raw_client, headers, TUESDAY)["days"][1]
    assert tuesday["kind"] == "cardio"
    assert finish(raw_client, headers, tuesday["workout_ref"], TUESDAY).status_code == 200
    rows = WorkoutLog.query.filter_by(user_id=user_id).all()
    assert [r.exercise_name for r in rows] == [WORKOUT_COMPLETION_MARKER]
    # The marker is stamped by the real clock (see the TI-03 TEST HAZARD), so
    # read Progress on the marker's own Istanbul day.
    end = app_date_of(rows[0].created_at)
    entries = fetch_workout_entries(user_id, end, end, include_markers=True)
    assert [e.is_marker for e in entries] == [True]
    assert (total_sets(entries), total_volume(entries)) == (0, 0.0)  # nothing fabricated
    weekly = progress_summary_payload(build_progress_summary(user_id, end_day=end))["weekly"]
    assert [(w["active"], w["sessions"], w["volume_kg"]) for w in weekly][-1] == (True, 1, 0.0)
    assert [w["active"] for w in weekly][:3] == [False] * 3
