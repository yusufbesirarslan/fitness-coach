"""#642 server-owned weight history for the Progress chart ranges.

    GET /api/v1/progress/weight-history?range=1m|3m|6m|1y|all

Real persistence and real routes; only the Bearer principal is stubbed
(`principal`), except the isolation test, which runs the real opaque-credential
pipeline (`real_bearer`). Pinned here:

  * the window is the server's Istanbul day and one of five closed tokens;
  * points are REAL weigh-ins only (full check-ins, latest per day) - nothing is
    interpolated, averaged or carried forward, and a sparse range stays sparse;
  * the response is bounded (thinning keeps real points only, newest per bucket);
  * owner = Bearer principal, `no-store`, typed 400/503, health-consent gated;
  * a health erasure leaves nothing to draw.

    python -m pytest tests/test_progress_weight_history.py -q
"""
import calendar
import logging
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import User, WeeklyCheckIn
from app.services import cognito_jwt, cognito_service, mobile_auth
from app.services import progress_weight_history as history
from app.timeutil import APP_TZ, audit_clock

PATH = "/api/v1/progress/weight-history"
ENVELOPE_KEYS = {"code", "message", "retryable", "request_id"}
# Thursday 15:00 Istanbul, safely inside the day.
FIXED_NOW = datetime(2026, 7, 23, 15, 0, tzinfo=APP_TZ)
TODAY = date(2026, 7, 23)
BODY_KEYS = {"contract_version", "range", "window", "resolution", "points",
             "has_older"}


# -- Principals ----------------------------------------------------------------
@pytest.fixture
def principal(monkeypatch):
    current = {}

    def authenticate(raw):
        user = db.session.get(User, current["user_id"])
        return mobile_auth.MobilePrincipal(
            user, SimpleNamespace(id=1), {"sub": user.cognito_sub})

    monkeypatch.setattr(mobile_auth, "authenticate_access", authenticate)

    def as_user(user):
        current["user_id"] = user.id
        return {"Authorization": "Bearer opaque-weight-history-access"}
    return as_user


@pytest.fixture
def real_bearer(monkeypatch):
    subs = {}

    def authenticate(username, password):
        sub = subs[username]
        return {"tokens": {
            "access_token": f"access|{sub}", "id_token": f"id|{sub}",
            "refresh_token": f"refresh|{sub}", "expires_in": 3600},
            "claims": {"sub": sub}}

    def validate(token, expected_use, leeway_seconds=0):
        sub = token.split("|", 1)[1]
        if expected_use == "id":
            return {"sub": sub, "email": f"{sub}@example.com",
                    "email_verified": True}
        return {"sub": sub, "exp": calendar.timegm(
            (datetime.utcnow() + timedelta(hours=1)).timetuple())}

    monkeypatch.setattr(cognito_service, "authenticate", authenticate)
    monkeypatch.setattr(cognito_jwt, "validate_token", validate)

    def issue(user):
        subs[user.username] = user.cognito_sub
        issued = mobile_auth.login(user.username, "Sifre123")
        return {"Authorization": f"Bearer {issued.access_credential}"}
    return issue


# -- Fixtures (real rows) ------------------------------------------------------
def checkin(user_id, day, weight, hour=9, qualifying=True):
    """A check-in at `hour` UTC on `day` (09 UTC = 12:00 Istanbul)."""
    db.session.add(WeeklyCheckIn(
        user_id=user_id, weight=weight, yogunluk=3 if qualifying else None,
        created_at=datetime(day.year, day.month, day.day, hour)))


def read(client, headers, query="?range=3m", now=FIXED_NOW):
    with audit_clock(now):
        return client.get(PATH + query, headers=headers)


def build(user_id, range_key, now=FIXED_NOW):
    with audit_clock(now):
        return history.build_weight_history(user_id, range_key)


def days(result):
    return [p.day for p in result.points]


def _error(response):
    body = response.get_json()
    assert set(body) == {"error"}
    assert set(body["error"]) == ENVELOPE_KEYS
    return body["error"]


# -- Contract ------------------------------------------------------------------
def test_contract_body_for_a_populated_range(client, make_user, principal):
    user = make_user("wh_contract")
    checkin(user.id, TODAY - timedelta(days=20), 80.5)
    checkin(user.id, TODAY - timedelta(days=6), 79.75)
    checkin(user.id, TODAY, 79.0)
    db.session.commit()

    response = read(client, principal(user), "?range=1m")

    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    assert response.get_json() == {
        "contract_version": 1,
        "range": "1m",
        "window": {"start": "2026-06-24", "end": "2026-07-23",
                   "timezone": "Europe/Istanbul"},
        "resolution": "day",
        "points": [
            {"day": "2026-07-03", "weight_kg": 80.5},
            {"day": "2026-07-17", "weight_kg": 79.75},
            {"day": "2026-07-23", "weight_kg": 79.0},
        ],
        "has_older": False,
    }


def test_empty_account_is_an_empty_series_never_a_fabricated_point(
        client, make_user, principal):
    user = make_user("wh_empty")
    for token in history.RANGES:
        body = read(client, principal(user), f"?range={token}").get_json()
        assert set(body) == BODY_KEYS
        assert body["points"] == [] and body["has_older"] is False
        assert body["resolution"] == "day"
    assert read(client, principal(user), "?range=all").get_json()["window"]["start"] is None


@pytest.mark.parametrize("token,days_back", [
    ("1m", 30), ("3m", 91), ("6m", 182), ("1y", 365)])
def test_window_bounds_are_inclusive_istanbul_days(make_user, token, days_back):
    user = make_user(f"wh_bounds_{token}")
    first = TODAY - timedelta(days=days_back - 1)
    checkin(user.id, first, 81.0)                          # first day: in
    checkin(user.id, first - timedelta(days=1), 82.0)      # day before: out
    checkin(user.id, TODAY, 80.0)                          # today: in
    db.session.commit()

    result = build(user.id, token)

    assert result.start == first and result.end == TODAY
    assert days(result) == [first, TODAY]


def test_istanbul_day_boundary_not_utc(make_user):
    """21:30 UTC on the day before the window = 00:30 Istanbul on its first day."""
    user = make_user("wh_tz")
    first = TODAY - timedelta(days=29)
    checkin(user.id, first - timedelta(days=1), 81.0, hour=21)   # 00:xx IST, first day
    checkin(user.id, first - timedelta(days=1), 82.0, hour=20)   # 23:xx IST, day before
    db.session.commit()

    result = build(user.id, "1m")

    assert [(p.day, p.weight_kg) for p in result.points] == [(first, 81.0)]


def test_all_range_has_no_start_and_reads_every_weigh_in(make_user):
    user = make_user("wh_all")
    old = date(2023, 1, 5)
    checkin(user.id, old, 90.0)
    checkin(user.id, TODAY, 80.0)
    db.session.commit()

    result = build(user.id, "all")

    assert result.start is None
    assert days(result) == [old, TODAY]


# -- Real points only ----------------------------------------------------------
def test_same_day_keeps_only_the_latest_weigh_in(make_user):
    user = make_user("wh_same_day")
    day = TODAY - timedelta(days=3)
    checkin(user.id, day, 79.9, hour=6)
    checkin(user.id, day, 79.1, hour=15)
    db.session.commit()

    assert [(p.day, p.weight_kg) for p in build(user.id, "1m").points] == [(day, 79.1)]


def test_sparse_and_invalid_rows_never_become_points(make_user):
    user = make_user("wh_filters")
    checkin(user.id, TODAY - timedelta(days=2), 99.0, qualifying=False)  # weight-only
    checkin(user.id, TODAY - timedelta(days=3), 0.0)
    checkin(user.id, TODAY - timedelta(days=4), -5.0)
    checkin(user.id, TODAY - timedelta(days=5), 78.0)
    db.session.commit()

    result = build(user.id, "1m")

    assert [(p.day, p.weight_kg) for p in result.points] == [
        (TODAY - timedelta(days=5), 78.0)]


def test_a_gap_stays_a_gap(make_user):
    """Two weigh-ins 60 days apart: two points, nothing between them."""
    user = make_user("wh_gap")
    checkin(user.id, TODAY - timedelta(days=60), 82.0)
    checkin(user.id, TODAY, 80.0)
    db.session.commit()

    assert days(build(user.id, "3m")) == [TODAY - timedelta(days=60), TODAY]


def test_other_owner_rows_are_never_read(make_user):
    alice, bob = make_user("wh_alice"), make_user("wh_bob")
    checkin(alice.id, TODAY, 70.0)
    checkin(bob.id, TODAY, 95.0)
    checkin(bob.id, TODAY - timedelta(days=1), 96.0)
    db.session.commit()

    assert [(p.day, p.weight_kg) for p in build(alice.id, "1y").points] == [(TODAY, 70.0)]


# -- Bounded response ----------------------------------------------------------
def _daily(start, count):
    return [history.WeightPoint(day=start + timedelta(days=i), weight_kg=70.0 + i / 100)
            for i in range(count)]


def test_thin_keeps_a_fitting_series_untouched():
    daily = _daily(date(2026, 1, 1), history.MAX_POINTS)
    assert history.thin(daily) == ("day", daily)


def test_thin_to_weeks_keeps_the_latest_real_point_of_each_week():
    daily = _daily(date(2024, 1, 1), 400)          # 2024-01-01 is a Monday
    resolution, points = history.thin(daily)

    assert resolution == "week"
    assert len(points) <= history.MAX_POINTS
    assert set(points) <= set(daily)               # subset of real points
    assert points[0].day == date(2024, 1, 7)       # Sunday of the first ISO week
    assert points[-1] == daily[-1]                 # newest point always kept
    assert [p.day for p in points] == sorted(p.day for p in points)
    weeks = [p.day.isocalendar()[:2] for p in points]
    assert len(weeks) == len(set(weeks))


def test_thin_to_months_when_weeks_still_do_not_fit():
    daily = _daily(date(2010, 1, 1), 3000)         # ~430 ISO weeks
    resolution, points = history.thin(daily)

    assert resolution == "month"
    assert set(points) <= set(daily)
    assert points[-1] == daily[-1]
    months = [(p.day.year, p.day.month) for p in points]
    assert len(months) == len(set(months))
    assert points[0].day == date(2010, 1, 31)


def test_route_thins_a_dense_year_and_reports_the_resolution(
        client, make_user, principal):
    user = make_user("wh_dense")
    for offset in range(400):
        checkin(user.id, TODAY - timedelta(days=offset), 70.0 + offset / 100)
    db.session.commit()

    year = read(client, principal(user), "?range=1y").get_json()
    everything = read(client, principal(user), "?range=all").get_json()

    assert year["resolution"] == "day" and len(year["points"]) == 365
    assert everything["resolution"] == "week"
    assert len(everything["points"]) <= history.MAX_POINTS
    assert everything["points"][-1] == {"day": "2026-07-23", "weight_kg": 70.0}


def test_has_older_when_the_read_ceiling_is_exceeded(make_user, monkeypatch):
    monkeypatch.setattr(history, "ROW_CEILING", 3)
    user = make_user("wh_ceiling")
    for offset in range(5):
        checkin(user.id, TODAY - timedelta(days=offset), 80.0 - offset)
    db.session.commit()

    result = build(user.id, "all")

    assert result.has_older is True
    assert days(result) == [TODAY - timedelta(days=2), TODAY - timedelta(days=1), TODAY]


def test_one_select_per_request(app, make_user):
    from sqlalchemy import event
    user = make_user("wh_budget")
    checkin(user.id, TODAY, 80.0)
    db.session.commit()
    owner = user.id                                # load before counting
    statements = []

    def capture(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", capture)
    try:
        build(owner, "all")
    finally:
        event.remove(db.engine, "before_cursor_execute", capture)
    assert len(statements) == 1


# -- Request boundary ----------------------------------------------------------
@pytest.mark.parametrize("query", [
    "", "?range=", "?range=2m", "?range=3M", "?range=3m&range=6m",
    "?range=all%20", "?range=30"])
def test_invalid_range_is_a_typed_400(client, make_user, principal, query):
    user = make_user("wh_invalid")
    response = read(client, principal(user), query)

    assert response.status_code == 400
    error = _error(response)
    assert error["code"] == "WEIGHT_HISTORY_INVALID_REQUEST"
    assert error["retryable"] is False


def test_owner_selectors_in_the_query_are_ignored(client, make_user, principal):
    alice, bob = make_user("wh_sel_a"), make_user("wh_sel_b")
    checkin(bob.id, TODAY, 95.0)
    db.session.commit()

    body = read(client, principal(alice), f"?range=1m&user_id={bob.id}").get_json()
    assert body["points"] == []


def test_requires_a_bearer(client):
    with audit_clock(FIXED_NOW):
        response = client.get(PATH + "?range=1m")
    assert response.status_code == 401


def test_two_real_bearers_read_only_their_own_series(client, make_user, real_bearer):
    alice, bob = make_user("wh_real_a"), make_user("wh_real_b")
    checkin(alice.id, TODAY, 70.0)
    checkin(bob.id, TODAY, 95.0)
    db.session.commit()
    a_headers, b_headers = real_bearer(alice), real_bearer(bob)

    for headers, weight in ((a_headers, 70.0), (b_headers, 95.0), (a_headers, 70.0)):
        body = read(client, headers, "?range=1m").get_json()
        assert body["points"] == [{"day": "2026-07-23", "weight_kg": weight}]


def test_failure_is_a_typed_retryable_503_never_an_empty_series(
        client, make_user, principal, monkeypatch, caplog):
    user = make_user("wh_fail")

    def boom(*args, **kwargs):
        raise RuntimeError("storage down 79.4")
    monkeypatch.setattr(history, "_daily_weights", boom)

    with caplog.at_level(logging.INFO):
        response = read(client, principal(user), "?range=6m")

    assert response.status_code == 503
    error = _error(response)
    assert error["code"] == "WEIGHT_HISTORY_UNAVAILABLE"
    assert error["retryable"] is True
    assert "79.4" not in caplog.text


def test_logs_carry_no_weight(client, make_user, principal, caplog):
    user = make_user("wh_log")
    checkin(user.id, TODAY, 83.17)
    db.session.commit()

    with caplog.at_level(logging.INFO):
        read(client, principal(user), "?range=1m")

    lines = [r.getMessage() for r in caplog.records if "WEIGHT_HISTORY" in r.getMessage()]
    assert lines and all("83.17" not in line for line in lines)
    assert "range=1m points=1 resolution=day" in lines[-1]


def test_route_is_behind_the_health_consent_boundary(client, make_user, principal):
    user = make_user("wh_no_consent", health_consent=False)
    checkin(user.id, TODAY, 80.0)
    db.session.commit()

    response = read(client, principal(user), "?range=1m")

    assert response.status_code != 200
    assert "80.0" not in response.get_data(as_text=True)


def test_health_erasure_leaves_nothing_to_draw(client, make_user, principal):
    from app.services import health_consent, health_erasure
    from tests.test_health_consent import command

    user = make_user("wh_erasure")
    for offset in (0, 7, 14):
        checkin(user.id, TODAY - timedelta(days=offset), 80.0 + offset)
    db.session.commit()
    assert len(build(user.id, "1m").points) == 3

    health_consent.mutate(user.id, command(1, "withdraw", "wh-withdraw-0001"))
    health_erasure.run(user.id)

    assert build(user.id, "all").points == ()
