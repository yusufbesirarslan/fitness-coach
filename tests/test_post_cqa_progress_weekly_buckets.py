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
