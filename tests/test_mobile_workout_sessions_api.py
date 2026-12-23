"""Native workout-session contracts.

These tests exercise the real HTTP surface against real persistence. They
assert literal contracts (status codes, payload keys, header values, canonical
side-effect rows) rather than mirroring the implementation, so a refactor that
changes behaviour fails here instead of silently shipping.
"""
import json
import logging
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.models import (
    WORKOUT_COMPLETION_MARKER,
    Activity,
    PumpCheck,
    TrainingPlan,
    User,
    WorkoutLog,
    WorkoutSession,
)
from app.services import mobile_auth, mobile_training
from app.timeutil import APP_TZ, app_today, audit_clock
from rewards_release import reward  # noqa: E402  (founder 12-22: release config)

# The lifecycle routes characterized here are retired in 1.2.0 (C4 Option B);
# this suite keeps qualifying their dormant code with the test-only reopen.
pytestmark = pytest.mark.workout_lifecycle_reopened


SESSIONS_PATH = "/api/v1/training/workout-sessions"
CURRENT_PATH = SESSIONS_PATH + "/current"
# A Thursday: the plan fixture below puts the trainable day on that slot, so a
# fixed clock keeps "today's workout" deterministic across the whole file.
FIXED_NOW = datetime(2026, 7, 23, 15, 0, tzinfo=APP_TZ)
FIXED_DAY = "2026-07-23"
WEEKDAYS = [
    "Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar",
]
LINEAGE = "session-lineage-a"
VERSION = 4
EXERCISE_A = "ex_barbell_back_squat"
EXERCISE_B = "ex_barbell_deadlift"


# -- fixtures -----------------------------------------------------------------

@pytest.fixture(autouse=True)
def sessions_enabled(app):
    app.config["FITX_WORKOUT_SESSIONS_ENABLED"] = True
    return app


# The fixtures hand back a bare identity, not a live ORM instance: a request
# tears down the scoped session, so a User captured before one would be detached
# (and its expired columns unreadable) by the time a later step touches it.
@pytest.fixture
def owner(make_user):
    return SimpleNamespace(id=make_user("session-owner").id)


@pytest.fixture
def stranger(make_user):
    return SimpleNamespace(id=make_user("session-stranger").id)


@pytest.fixture
def as_mobile(monkeypatch):
    def _headers(user, **extra):
        # Reload by id inside the stub: a request tears down its own session, so
        # an object captured here would be detached by the NEXT request.
        owner_id = user.id

        def _authenticate(raw):
            row = db.session.get(User, owner_id)
            return mobile_auth.MobilePrincipal(
                row, SimpleNamespace(id=1), {"sub": row.cognito_sub})

        monkeypatch.setattr(mobile_auth, "authenticate_access", _authenticate)
        headers = {"Authorization": "Bearer opaque-access-credential"}
        headers.update(extra)
        return headers

    return _headers


def _exercise(exercise_id, name):
    return {
        "exercise_id": exercise_id,
        "isim": name,
        "set": 3,
        "tekrar": "8-10",
        "dinlenme": "90 sn",
        "not": "Controlled tempo",
    }


def _day(weekday, kind="dinlenme"):
    if kind == "dinlenme":
        return {
            "gun": weekday, "tip": kind, "odak": "Recovery",
            "sure_dk": 0, "tahmini_kalori": 0, "egzersizler": [],
        }
    return {
        "gun": weekday, "tip": kind, "odak": "Full body",
        "sure_dk": 45, "tahmini_kalori": 320,
        "egzersizler": [
            _exercise(EXERCISE_A, "Squat"),
            _exercise(EXERCISE_B, "Deadlift"),
        ],
    }


def _plan_document():
    days = [_day(name) for name in WEEKDAYS]
    days[3] = _day("Perşembe", "antrenman")
    return {"program": days}


@pytest.fixture
def plan(owner):
    row = TrainingPlan(
        user_id=owner.id,
        plan_data=json.dumps(_plan_document(), ensure_ascii=False),
        score=8.5,
        created_at=datetime(2026, 7, 1, 8, 30),
        lineage_id=LINEAGE,
        mutation_version=VERSION,
    )
    db.session.add(row)
    db.session.commit()
    return row


@pytest.fixture
def workout_ref(app, plan):
    """Thursday's canonical workout reference for the owner."""
    return mobile_training.workout_ref(
        app.config["SECRET_KEY"], plan.user_id, LINEAGE, VERSION, 3)


def _post(client, headers, path=SESSIONS_PATH, **kwargs):
    with audit_clock(FIXED_NOW):
        return client.post(path, headers=headers, **kwargs)


def _start(client, headers, reference):
    return _post(client, headers, json={"workout_ref": reference})


def _snapshot(*, index=0, elapsed=60, reps=8, completed=True, exercise=EXERCISE_A):
    return {
        "current_exercise_index": index,
        "elapsed_seconds": elapsed,
        "exercises": [{
            "exercise_id": exercise,
            "sets": [{
                "index": 0, "completed": completed,
                "reps": reps, "weight_kg": 60.0,
            }],
        }],
    }


_DEFAULT = object()


def _checkpoint(client, headers, ref, revision, key, snapshot=_DEFAULT):
    with audit_clock(FIXED_NOW):
        return client.put(
            f"{SESSIONS_PATH}/{ref}/checkpoint",
            headers={**headers, "If-Match": str(revision), "Idempotency-Key": key},
            json={"checkpoint": _snapshot() if snapshot is _DEFAULT else snapshot},
        )


def _abandon(client, headers, ref, **body):
    return _post(client, headers, f"{SESSIONS_PATH}/{ref}/abandon", json=body)


def _complete(client, headers, ref, revision, key="complete-key-0001", **stub):
    with audit_clock(FIXED_NOW):
        return client.post(
            f"{SESSIONS_PATH}/{ref}/complete",
            headers={**headers, "If-Match": str(revision), "Idempotency-Key": key},
            data={"location_type": "gym", "description": "leg day"},
        )


def seed_legacy_session(app, owner, reference, *, checkpoint_key="legacy-checkpoint",
                        snapshot=_DEFAULT):
    """Leave an ACTIVE session exactly as a pre-1.2.0 client did: start + one v1
    checkpoint, through the same service commands the retired routes called.

    C4 Option B retires the routes (``workout_lifecycle_retirement``), so suites
    that need LEGACY state seed it here and then exercise the live surface
    (``/finish``, Today, Training Insight, history) under the shipped default.
    Returns the session reference.
    """
    from app.services import mobile_workout_sessions as sessions

    secret = app.config["SECRET_KEY"]
    payload = _snapshot() if snapshot is _DEFAULT else snapshot
    with audit_clock(FIXED_NOW):
        ref = sessions.start(owner.id, secret, reference).payload["session"]["session_ref"]
        if checkpoint_key:
            sessions.checkpoint(
                owner.id, secret, ref, checkpoint_key, 0,
                lambda allowed: sessions.parse_checkpoint(payload, allowed))
    db.session.remove()
    return ref


@pytest.fixture
def completion_proof(monkeypatch):
    """Stub the completion gate's remote work (vision + object store).

    The route is the ONLY layer that performs network I/O for a completion, so
    stubbing exactly these two boundaries proves the rest of the path — the
    canonical transaction and all of its side effects — is exercised for real.
    """
    from app.blueprints import mobile_workout_sessions as routes

    calls = {"validate": 0, "upload": 0}

    def _validate_image(upload):
        return b"\x89PNG-bytes", "image/png", None

    def _validate_pump(image_bytes, location_type, description):
        calls["validate"] += 1
        return {"valid": True, "fallback": False}

    monkeypatch.setattr(
        routes, "validate_uploaded_pump_check_image", _validate_image)
    monkeypatch.setattr(routes, "validate_pump_check", _validate_pump)
    monkeypatch.setattr(routes.s3_helper, "is_enabled", lambda: False)
    return calls


def _session_row(user):
    return WorkoutSession.query.filter_by(user_id=user.id).one()


@pytest.fixture
def lifecycle_events(monkeypatch):
    """Capture the transport-neutral lifecycle counter without a flush thread."""
    from app.services import runtime_metrics

    calls = []
    monkeypatch.setattr(
        runtime_metrics,
        "increment",
        lambda name, dimensions=None, value=1: calls.append(
            (name, dimensions, value)
        ),
    )
    return calls


@pytest.fixture
def browser_completion_proof(monkeypatch):
    from app.blueprints import training as routes

    calls = {"validate": 0}
    monkeypatch.setattr(
        routes, "validate_pump_check_image",
        lambda *args, **kwargs: (b"jpeg", "image/jpeg", None),
    )

    def validate(*args, **kwargs):
        calls["validate"] += 1
        return {"valid": True, "fallback": False}

    monkeypatch.setattr(routes, "validate_pump_check", validate)
    return calls


# -- 57. start ----------------------------------------------------------------

def test_start_publishes_the_exact_native_session_contract(
    client, owner, as_mobile, workout_ref
):
    response = _start(client, as_mobile(owner), workout_ref)

    assert response.status_code == 201, response.json
    assert response.headers["Idempotency-Replayed"] == "false"
    assert response.headers["Cache-Control"] == "no-store"
    session = response.json["session"]
    assert set(response.json) == {"session"}
    assert set(session) == {
        "session_ref", "workout_ref", "plan_lineage", "mutation_version",
        "status", "workout_date", "source", "relationship", "stale_reason",
        "resumable", "revision", "started_at", "last_activity_at",
        "checkpoint_at", "completed_at", "abandoned_at", "terminal_reason",
        "checkpoint",
    }
    assert session["workout_ref"] == workout_ref
    assert session["plan_lineage"] == LINEAGE
    assert session["mutation_version"] == VERSION
    assert session["status"] == "active"
    assert session["revision"] == 0
    assert session["checkpoint"] is None
    assert session["checkpoint_at"] is None
    assert session["completed_at"] is None
    assert session["abandoned_at"] is None
    assert session["resumable"] is True
    assert session["started_at"].endswith("Z")


def test_start_never_exposes_a_raw_database_identifier(
    client, owner, as_mobile, workout_ref
):
    response = _start(client, as_mobile(owner), workout_ref)

    row = _session_row(owner)
    body = response.get_data(as_text=True)
    assert response.json["session"]["session_ref"] == row.public_id
    assert f'"{row.id}"' not in body
    assert '"id"' not in body
    assert str(row.id) not in {
        str(value) for value in response.json["session"].values()
    }


def test_start_requires_bearer_and_rejects_browser_cookies(
    raw_client, client, owner, workout_ref
):
    anonymous = raw_client.post(
        SESSIONS_PATH, json={"workout_ref": workout_ref},
        headers={"Origin": "http://localhost"})
    assert anonymous.status_code == 401
    assert anonymous.json["error"]["code"] == "AUTH_SESSION_EXPIRED"
    assert "Location" not in anonymous.headers

    with client.session_transaction() as session:
        session["_user_id"] = str(owner.id)
        session["_fresh"] = True
    cookie_authorized = client.post(SESSIONS_PATH, json={"workout_ref": workout_ref})
    assert cookie_authorized.status_code == 401
    assert WorkoutSession.query.count() == 0


def test_start_is_absent_while_the_rollout_flag_is_off(
    app, client, owner, as_mobile, workout_ref
):
    app.config["FITX_WORKOUT_SESSIONS_ENABLED"] = False

    response = _start(client, as_mobile(owner), workout_ref)

    assert response.status_code == 404
    assert response.json["error"]["code"] == "TRAINING_SESSION_NOT_FOUND"
    assert WorkoutSession.query.count() == 0


@pytest.mark.parametrize("reference", [
    None, "", 123, "short", "!" * 24, "A" * 25, {"workout_ref": "x"},
])
def test_start_rejects_a_malformed_workout_reference(
    client, owner, as_mobile, plan, reference
):
    response = _start(client, as_mobile(owner), reference)

    assert response.status_code in (400, 404)
    assert WorkoutSession.query.count() == 0


def test_start_rejects_a_reference_minted_for_a_superseded_plan_version(
    app, client, owner, as_mobile, plan
):
    stale = mobile_training.workout_ref(
        app.config["SECRET_KEY"], owner.id, LINEAGE, VERSION - 1, 3)

    response = _start(client, as_mobile(owner), stale)

    # Well-formed but no longer mintable from the current plan: a conflict the
    # client resolves by re-reading, NOT a malformed request.
    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_WORKOUT_NOT_STARTABLE"
    assert WorkoutSession.query.count() == 0


def test_start_refuses_a_rest_day_workout(app, client, owner, as_mobile, plan):
    rest_reference = mobile_training.workout_ref(
        app.config["SECRET_KEY"], owner.id, LINEAGE, VERSION, 0)

    response = _start(client, as_mobile(owner), rest_reference)

    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_WORKOUT_NOT_STARTABLE"
    assert response.headers["Session-Resolution"] == "reread"
    assert WorkoutSession.query.count() == 0


def test_a_reference_owned_by_somebody_else_cannot_start_a_session(
    client, stranger, as_mobile, workout_ref
):
    response = _start(client, as_mobile(stranger), workout_ref)

    # The reference is bound to its owner by HMAC, so it simply does not name a
    # workout of THIS caller's plan - and says nothing about the other owner.
    assert response.status_code in (404, 409)
    assert WorkoutSession.query.count() == 0


def test_duplicate_start_replays_the_same_session_instead_of_creating_a_second(
    client, owner, as_mobile, workout_ref
):
    first = _start(client, as_mobile(owner), workout_ref)
    second = _start(client, as_mobile(owner), workout_ref)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.headers["Idempotency-Replayed"] == "true"
    assert (second.json["session"]["session_ref"]
            == first.json["session"]["session_ref"])
    assert WorkoutSession.query.count() == 1


def test_starting_a_different_workout_while_one_is_active_is_a_conflict(
    app, client, owner, as_mobile, plan, workout_ref
):
    _start(client, as_mobile(owner), workout_ref)
    # A different slot's reference, resolved on a day it IS startable.
    friday = mobile_training.workout_ref(
        app.config["SECRET_KEY"], owner.id, LINEAGE, VERSION, 3)
    row = _session_row(owner)
    row.workout_ref = "other-workout-reference"
    db.session.commit()

    response = _start(client, as_mobile(owner), friday)

    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_SESSION_ALREADY_ACTIVE"
    assert WorkoutSession.query.count() == 1


def test_a_browser_started_scheduled_session_can_be_checkpointed_natively(
    client, owner, as_mobile, workout_ref, login
):
    """P2-2: server-owned plan identity bridges a browser-started row.

    Restoring the old unconditional ``workout_ref`` requirement must make this
    fail with ``TRAINING_SESSION_STALE``.  No reference is fabricated or
    backfilled: both transports continue on the one browser-created row.
    """
    from app.services.workout_session import start_session

    headers = as_mobile(owner)
    with audit_clock(FIXED_NOW):
        start_session(owner.id)
    assert _session_row(owner).workout_ref is None

    current = client.get(CURRENT_PATH, headers=headers)
    assert current.status_code == 200
    assert current.json["session"]["session_ref"] == _session_row(owner).public_id
    assert current.json["session"]["revision"] == 0

    adopted = _start(client, headers, workout_ref)
    assert adopted.status_code == 200
    assert adopted.headers["Idempotency-Replayed"] == "true"
    assert adopted.json["session"]["workout_ref"] is None
    reference = adopted.json["session"]["session_ref"]
    assert WorkoutSession.query.count() == 1

    saved = _checkpoint(client, headers, reference, 0, "adopt-key-000001")
    assert saved.status_code == 200
    assert saved.json["session"]["session_ref"] == reference
    assert saved.json["session"]["revision"] == 1
    assert saved.json["session"]["checkpoint"] == _snapshot()

    assert login("session-owner").status_code == 200
    browser = client.get("/workout/session/current").get_json()["session"]
    assert browser["public_id"] == reference
    assert browser["checkpoint_revision"] == 1
    assert browser["checkpoint"] == _snapshot()

    row = _session_row(owner)
    assert WorkoutSession.query.count() == 1
    assert row.public_id == reference
    assert row.workout_ref is None
    assert row.checkpoint_revision == 1
    assert json.loads(row.checkpoint_data) == _snapshot()


def test_browser_started_session_native_checkpoint_fails_closed_on_plan_drift(
    client, owner, as_mobile, plan, workout_ref
):
    """The browser bridge is valid only while its scheduled slot is canonical."""
    from app.services.workout_session import start_session

    headers = as_mobile(owner)
    with audit_clock(FIXED_NOW):
        started = start_session(owner.id)
    reference = started.session.public_id
    assert _session_row(owner).workout_ref is None

    changed = _plan_document()
    changed["program"][3]["egzersizler"] = [
        _exercise(EXERCISE_B, "Deadlift"),
    ]
    plan.plan_data = json.dumps(changed, ensure_ascii=False)
    db.session.commit()

    response = _checkpoint(client, headers, reference, 0, "drift-key-000001")

    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_SESSION_STALE"
    row = _session_row(owner)
    assert row.checkpoint_revision == 0
    assert row.checkpoint_data is None


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_native_started_session_can_be_checkpointed_and_completed_by_web(
    client, owner, as_mobile, workout_ref, browser_completion_proof, login
):
    headers = as_mobile(owner)
    started = _start(client, headers, workout_ref)
    reference = started.json["session"]["session_ref"]
    assert _session_row(owner).workout_ref == workout_ref

    assert login("session-owner").status_code == 200
    saved = client.post(
        f"/workout/session/{reference}/checkpoint",
        headers={"If-Match": "0", "Idempotency-Key": "web-key-0000001"},
        json={"checkpoint": _snapshot(reps=11)},
    )
    assert saved.status_code == 200

    native = client.get(CURRENT_PATH, headers=headers).json["session"]
    assert native["session_ref"] == reference
    assert native["revision"] == 1
    assert native["checkpoint"] == _snapshot(reps=11)

    with audit_clock(FIXED_NOW):
        completed = client.post("/workout/complete", json={
            "image": "x",
            "location_type": "salon",
            "session_id": reference,
            "expected_checkpoint_revision": 1,
        })
    assert completed.status_code == 200
    row = _session_row(owner)
    assert row.public_id == reference
    assert row.status == "completed"
    assert WorkoutSession.query.count() == 1
    assert PumpCheck.query.count() == 1
    assert WorkoutLog.query.filter_by(
        user_id=owner.id, exercise_name=WORKOUT_COMPLETION_MARKER
    ).count() == 1


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_browser_started_session_can_be_completed_natively(
    client, owner, as_mobile, plan, completion_proof
):
    from app.services.workout_session import start_session

    with audit_clock(FIXED_NOW):
        started = start_session(owner.id)
    reference = started.session.public_id
    assert _session_row(owner).workout_ref is None

    response = _complete(client, as_mobile(owner), reference, 0)

    assert response.status_code == 200
    row = _session_row(owner)
    assert row.public_id == reference
    assert row.workout_ref is None
    assert row.status == "completed"
    assert WorkoutSession.query.count() == 1
    assert PumpCheck.query.count() == 1
    assert WorkoutLog.query.filter_by(
        user_id=owner.id, exercise_name=WORKOUT_COMPLETION_MARKER
    ).count() == 1


def test_cross_transport_stale_completions_preserve_progress_and_make_no_artifacts(
    client, owner, as_mobile, workout_ref, login
):
    """S14-4: either transport's checkpoint invalidates the other's old proof."""
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    assert login("session-owner").status_code == 200

    web_checkpoint = client.post(
        f"/workout/session/{reference}/checkpoint",
        headers={"If-Match": "0", "Idempotency-Key": "web-stale-key-01"},
        json={"checkpoint": _snapshot(elapsed=61)},
    )
    assert web_checkpoint.status_code == 200

    stale_native = _complete(client, headers, reference, 0)
    assert stale_native.status_code == 409
    assert stale_native.json["error"]["code"] == "TRAINING_SESSION_REVISION_CONFLICT"
    assert PumpCheck.query.count() == 0
    assert WorkoutLog.query.filter_by(
        user_id=owner.id, exercise_name=WORKOUT_COMPLETION_MARKER
    ).count() == 0

    native_checkpoint = _checkpoint(
        client, headers, reference, 1, "native-stale-key", _snapshot(elapsed=62)
    )
    assert native_checkpoint.status_code == 200

    with audit_clock(FIXED_NOW):
        stale_web = client.post("/workout/complete", json={
            "image": "x",
            "location_type": "salon",
            "session_id": reference,
            "expected_checkpoint_revision": 1,
        })
    assert stale_web.status_code == 409
    assert stale_web.get_json()["error"] == "revision_conflict"
    row = _session_row(owner)
    assert row.public_id == reference
    assert row.status == "active"
    assert row.checkpoint_revision == 2
    assert json.loads(row.checkpoint_data)["elapsed_seconds"] == 62
    assert PumpCheck.query.count() == 0
    assert WorkoutLog.query.filter_by(
        user_id=owner.id, exercise_name=WORKOUT_COMPLETION_MARKER
    ).count() == 0


def test_lifecycle_metric_counts_transitions_and_excludes_replays(
    client, owner, as_mobile, workout_ref, lifecycle_events
):
    headers = as_mobile(owner)
    first = _start(client, headers, workout_ref)
    reference = first.json["session"]["session_ref"]
    assert _start(client, headers, workout_ref).status_code == 200

    resumed = _post(
        client, headers, f"{SESSIONS_PATH}/{reference}/resume", json={}
    )
    assert resumed.status_code == 200

    saved = _checkpoint(client, headers, reference, 0, "metric-key-00001")
    assert saved.status_code == 200
    replay = _checkpoint(client, headers, reference, 0, "metric-key-00001")
    assert replay.status_code == 200
    stale = _checkpoint(client, headers, reference, 0, "metric-key-00002")
    assert stale.status_code == 409

    abandoned = _abandon(client, headers, reference, expected_revision=1)
    assert abandoned.status_code == 200
    replayed_abandon = _abandon(client, headers, reference, expected_revision=1)
    assert replayed_abandon.status_code == 200

    assert lifecycle_events == [
        ("WorkoutSessionLifecycle", {"Event": "started"}, 1),
        ("WorkoutSessionLifecycle", {"Event": "resumed"}, 1),
        ("WorkoutSessionLifecycle", {"Event": "checkpointed"}, 1),
        ("WorkoutSessionLifecycle", {"Event": "revision_conflict"}, 1),
        ("WorkoutSessionLifecycle", {"Event": "abandoned"}, 1),
    ]


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_completion_metric_counts_first_transition_not_replay(
    client, owner, as_mobile, workout_ref, completion_proof, lifecycle_events
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    assert _complete(client, headers, reference, 0).status_code == 200
    assert _complete(client, headers, reference, 0).status_code == 200

    assert lifecycle_events == [
        ("WorkoutSessionLifecycle", {"Event": "started"}, 1),
        ("WorkoutSessionLifecycle", {"Event": "completed"}, 1),
    ]


def test_stale_completion_counts_exactly_one_revision_conflict(
    client, owner, as_mobile, workout_ref, lifecycle_events
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    assert _checkpoint(
        client, headers, reference, 0, "metric-stale-key"
    ).status_code == 200

    refused = _complete(client, headers, reference, 0)

    assert refused.status_code == 409
    assert lifecycle_events == [
        ("WorkoutSessionLifecycle", {"Event": "started"}, 1),
        ("WorkoutSessionLifecycle", {"Event": "checkpointed"}, 1),
        ("WorkoutSessionLifecycle", {"Event": "revision_conflict"}, 1),
    ]


def test_lifecycle_metric_buffer_has_only_the_bounded_event_dimension(
    client, owner, as_mobile, workout_ref, monkeypatch
):
    from app.services import runtime_metrics

    runtime_metrics.reset_for_test()
    monkeypatch.setattr(runtime_metrics, "RUNTIME_METRICS_ENABLED", True)
    monkeypatch.setattr(runtime_metrics, "_BOTO3_AVAILABLE", True)
    monkeypatch.setattr(runtime_metrics, "_ensure_flusher", lambda: None)

    assert _start(client, as_mobile(owner), workout_ref).status_code == 201
    counters, timings, gauges = runtime_metrics._drain()
    data = runtime_metrics.build_metric_data(counters, timings, gauges)
    lifecycle = [
        datum for datum in data
        if datum["MetricName"] == "WorkoutSessionLifecycle"
    ]

    assert lifecycle == [{
        "MetricName": "WorkoutSessionLifecycle",
        "Dimensions": [{"Name": "Event", "Value": "started"}],
        "Value": 1.0,
        "Unit": "Count",
    }]


def test_metric_failure_never_changes_lifecycle_command_results(
    client, owner, as_mobile, workout_ref, monkeypatch
):
    from app.services import runtime_metrics

    def explode(*args, **kwargs):
        raise RuntimeError("metrics unavailable")

    monkeypatch.setattr(runtime_metrics, "increment", explode)
    headers = as_mobile(owner)
    started = _start(client, headers, workout_ref)
    reference = started.json["session"]["session_ref"]
    resumed = _post(client, headers, f"{SESSIONS_PATH}/{reference}/resume", json={})
    saved = _checkpoint(client, headers, reference, 0, "failure-key-0001")
    abandoned = _abandon(client, headers, reference, expected_revision=1)

    assert [started.status_code, resumed.status_code, saved.status_code,
            abandoned.status_code] == [201, 200, 200, 200]


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_metric_failure_never_changes_completion_result(
    client, owner, as_mobile, workout_ref, completion_proof, monkeypatch
):
    from app.services import runtime_metrics

    monkeypatch.setattr(
        runtime_metrics, "increment",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("metrics unavailable")
        ),
    )
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    completed = _complete(client, headers, reference, 0)

    assert completed.status_code == 200
    assert completed.json["session"]["status"] == "completed"


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_runtime_metrics_disabled_keeps_every_execution_outcome_functional(
    client, owner, as_mobile, workout_ref, completion_proof, monkeypatch
):
    from app.services import runtime_metrics

    monkeypatch.setattr(runtime_metrics, "RUNTIME_METRICS_ENABLED", False)
    monkeypatch.setattr(
        runtime_metrics, "_ensure_flusher",
        lambda: (_ for _ in ()).throw(AssertionError("disabled metrics started I/O")),
    )
    headers = as_mobile(owner)
    first = _start(client, headers, workout_ref)
    first_ref = first.json["session"]["session_ref"]
    resumed = _post(client, headers, f"{SESSIONS_PATH}/{first_ref}/resume", json={})
    saved = _checkpoint(client, headers, first_ref, 0, "disabled-key-001")
    conflict = _checkpoint(client, headers, first_ref, 0, "disabled-key-002")
    abandoned = _abandon(client, headers, first_ref, expected_revision=1)

    second = _start(client, headers, workout_ref)
    second_ref = second.json["session"]["session_ref"]
    completed = _complete(client, headers, second_ref, 0)

    assert [
        first.status_code, resumed.status_code, saved.status_code,
        conflict.status_code, abandoned.status_code, second.status_code,
        completed.status_code,
    ] == [201, 200, 200, 409, 200, 201, 200]


# -- 58. current / resume -----------------------------------------------------

def test_current_reports_a_deliberate_no_session_state(client, owner, as_mobile):
    with audit_clock(FIXED_NOW):
        response = client.get(CURRENT_PATH, headers=as_mobile(owner))

    assert response.status_code == 200
    assert response.json == {"session": None}


def test_current_recovers_the_durable_checkpoint_after_an_app_restart(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "restart-key-0001")

    with audit_clock(FIXED_NOW):
        response = client.get(CURRENT_PATH, headers=headers)

    session = response.json["session"]
    assert session["session_ref"] == reference
    assert session["revision"] == 1
    assert session["checkpoint"] == _snapshot()
    assert session["checkpoint_at"].endswith("Z")


def test_current_never_reports_a_terminal_session_as_current(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _abandon(client, headers, reference)

    with audit_clock(FIXED_NOW):
        response = client.get(CURRENT_PATH, headers=headers)

    assert response.json == {"session": None}


def test_current_is_scoped_to_its_owner(
    client, owner, stranger, as_mobile, workout_ref
):
    _start(client, as_mobile(owner), workout_ref)

    with audit_clock(FIXED_NOW):
        response = client.get(CURRENT_PATH, headers=as_mobile(stranger))

    assert response.json == {"session": None}


# A terminal response may be lost after the transaction commits. The client
# needs the referenced row, since /current deliberately returns only ACTIVE.
def test_referenced_read_returns_the_same_active_projection_without_mutation(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    saved = _checkpoint(client, headers, reference, 0, "reread-key-000001")
    row = _session_row(owner)
    before = (row.version, row.updated_at, row.last_activity_at,
              row.checkpoint_revision)

    with audit_clock(FIXED_NOW):
        reread = client.get(f"{SESSIONS_PATH}/{reference}", headers=headers)

    assert reread.status_code == 200
    assert reread.json == {"session": saved.json["session"]}
    row = _session_row(owner)
    assert (row.version, row.updated_at, row.last_activity_at,
            row.checkpoint_revision) == before


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_lost_completion_response_is_resolved_by_referenced_terminal_read(
    client, owner, as_mobile, workout_ref, completion_proof
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    saved = _checkpoint(client, headers, reference, 0, "reread-key-000002")
    completed = _complete(client, headers, reference, saved.json["session"]["revision"])
    assert completed.status_code == 200, completed.json
    assert completed.json["session"]["status"] == "completed"
    row = _session_row(owner)
    before = (row.version, row.updated_at, row.last_activity_at,
              row.checkpoint_revision, row.completed_at)
    side_effects_before = (PumpCheck.query.count(), WorkoutLog.query.count())

    with audit_clock(FIXED_NOW):
        current = client.get(CURRENT_PATH, headers=headers)
        reread = client.get(f"{SESSIONS_PATH}/{reference}", headers=headers)

    assert current.json == {"session": None}
    assert reread.status_code == 200
    assert reread.json == {"session": completed.json["session"]}
    assert reread.json["session"]["session_ref"] == reference
    assert reread.json["session"]["completed_at"] is not None
    assert reread.json["session"]["abandoned_at"] is None
    assert "completion" not in reread.json
    assert (PumpCheck.query.count(), WorkoutLog.query.count()) == side_effects_before
    row = _session_row(owner)
    assert (row.version, row.updated_at, row.last_activity_at,
            row.checkpoint_revision, row.completed_at) == before
    assert not {"id", "session_id", "user_id", "plan_id", "pump_check_id",
                "checkpoint_fingerprint", "checkpoint_idempotency_key"} & set(reread.json["session"])


def test_referenced_read_never_fabricates_completion_and_distinguishes_abandon(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    with audit_clock(FIXED_NOW):
        active = client.get(f"{SESSIONS_PATH}/{reference}", headers=headers)
    assert active.json["session"]["status"] == "active"
    assert active.json["session"]["completed_at"] is None

    abandoned = _abandon(client, headers, reference)
    with audit_clock(FIXED_NOW):
        reread = client.get(f"{SESSIONS_PATH}/{reference}", headers=headers)
    assert reread.status_code == 200
    assert reread.json == {"session": abandoned.json["session"]}
    assert reread.json["session"]["status"] == "abandoned"
    assert reread.json["session"]["completed_at"] is None
    assert reread.json["session"]["abandoned_at"] is not None


def test_referenced_read_hides_foreign_and_unknown_sessions(
    client, owner, stranger, as_mobile, workout_ref
):
    reference = _start(client, as_mobile(owner), workout_ref).json["session"]["session_ref"]
    foreign_headers = as_mobile(stranger)
    foreign = client.get(f"{SESSIONS_PATH}/{reference}", headers=foreign_headers)
    unknown = client.get(f"{SESSIONS_PATH}/not-a-real-reference", headers=foreign_headers)
    malformed = client.get(f"{SESSIONS_PATH}/{'x' * 65}", headers=foreign_headers)

    for response in (foreign, unknown, malformed):
        assert response.status_code == 404
        assert response.json["error"]["code"] == "TRAINING_SESSION_NOT_FOUND"
        assert response.headers["Session-Resolution"] == "terminal"
    public_errors = [
        {key: value for key, value in response.json["error"].items()
         if key != "request_id"}
        for response in (foreign, unknown, malformed)
    ]
    assert public_errors[0] == public_errors[1] == public_errors[2]


def test_referenced_read_requires_bearer_and_respects_session_flag(
    app, client, raw_client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    anonymous = raw_client.get(f"{SESSIONS_PATH}/{reference}")
    assert anonymous.status_code == 401
    app.config["FITX_WORKOUT_SESSIONS_ENABLED"] = False
    disabled = client.get(f"{SESSIONS_PATH}/{reference}", headers=headers)
    assert disabled.status_code == 404
    assert disabled.json["error"]["code"] == "TRAINING_SESSION_NOT_FOUND"


def test_resume_reattaches_to_the_same_session_without_creating_another(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "resume-key-0001")

    response = _post(client, headers, f"{SESSIONS_PATH}/{reference}/resume")

    assert response.status_code == 200
    assert response.json["session"]["session_ref"] == reference
    assert response.json["session"]["revision"] == 1
    assert response.json["session"]["checkpoint"] == _snapshot()
    assert WorkoutSession.query.count() == 1


def test_resume_honours_an_optional_if_match_guard(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    response = _post(
        client, {**headers, "If-Match": "7"}, f"{SESSIONS_PATH}/{reference}/resume")

    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_SESSION_REVISION_CONFLICT"


def test_another_owners_session_reference_resolves_as_not_found(
    client, owner, stranger, as_mobile, workout_ref
):
    reference = _start(
        client, as_mobile(owner), workout_ref).json["session"]["session_ref"]

    response = _post(
        client, as_mobile(stranger), f"{SESSIONS_PATH}/{reference}/resume")

    assert response.status_code == 404
    assert response.json["error"]["code"] == "TRAINING_SESSION_NOT_FOUND"


# -- 59. checkpoint -----------------------------------------------------------

def test_the_first_checkpoint_durably_advances_the_revision(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    response = _checkpoint(client, headers, reference, 0, "first-key-000001")

    assert response.status_code == 200
    assert response.headers["Idempotency-Replayed"] == "false"
    assert response.json["session"]["revision"] == 1
    row = _session_row(owner)
    assert json.loads(row.checkpoint_data) == _snapshot()
    assert row.checkpoint_revision == 1


def test_a_subsequent_checkpoint_advances_from_the_declared_revision(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "step-key-00000001")

    second = _checkpoint(
        client, headers, reference, 1, "step-key-00000002",
        _snapshot(index=1, elapsed=180, reps=10, exercise=EXERCISE_B))

    assert second.status_code == 200
    assert second.json["session"]["revision"] == 2
    assert second.json["session"]["checkpoint"]["elapsed_seconds"] == 180


def test_checkpoint_requires_a_usable_if_match_revision(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    with audit_clock(FIXED_NOW):
        response = client.put(
            f"{SESSIONS_PATH}/{reference}/checkpoint",
            headers={**headers, "Idempotency-Key": "no-revision-0001"},
            json={"checkpoint": _snapshot()})

    assert response.status_code == 428
    assert response.json["error"]["code"] == "TRAINING_SESSION_INVALID_REVISION"
    assert response.headers["Session-Resolution"] == "reread"
    assert _session_row(owner).checkpoint_revision == 0


def test_checkpoint_requires_an_idempotency_key(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    with audit_clock(FIXED_NOW):
        response = client.put(
            f"{SESSIONS_PATH}/{reference}/checkpoint",
            headers={**headers, "If-Match": "0"},
            json={"checkpoint": _snapshot()})

    assert response.status_code == 400
    assert (response.json["error"]["code"]
            == "TRAINING_SESSION_INVALID_IDEMPOTENCY_KEY")
    assert _session_row(owner).checkpoint_revision == 0


def test_a_stale_revision_cannot_overwrite_newer_progress(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "stale-key-000001")

    response = _checkpoint(
        client, headers, reference, 0, "stale-key-000002", _snapshot(elapsed=999))

    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_SESSION_REVISION_CONFLICT"
    row = _session_row(owner)
    assert row.checkpoint_revision == 1
    assert json.loads(row.checkpoint_data)["elapsed_seconds"] == 60


def test_the_same_key_and_snapshot_replays_without_advancing_the_revision(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    first = _checkpoint(client, headers, reference, 0, "replay-key-00001")

    replay = _checkpoint(client, headers, reference, 0, "replay-key-00001")

    assert first.json["session"]["revision"] == 1
    assert replay.status_code == 200
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json["session"]["revision"] == 1
    assert _session_row(owner).checkpoint_revision == 1


def test_a_reordered_but_equivalent_snapshot_replays_rather_than_conflicting(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    both = {
        "current_exercise_index": 0,
        "elapsed_seconds": 60,
        "exercises": [
            {"exercise_id": EXERCISE_A, "sets": [
                {"index": 0, "completed": True, "reps": 8, "weight_kg": 60.0},
                {"index": 1, "completed": False, "reps": None, "weight_kg": None},
            ]},
            {"exercise_id": EXERCISE_B, "sets": []},
        ],
    }
    reordered = {
        "current_exercise_index": 0,
        "elapsed_seconds": 60,
        "exercises": [
            {"exercise_id": EXERCISE_B, "sets": []},
            {"exercise_id": EXERCISE_A, "sets": [
                {"index": 1, "completed": False, "reps": None, "weight_kg": None},
                {"index": 0, "completed": True, "reps": 8, "weight_kg": 60.0},
            ]},
        ],
    }
    _checkpoint(client, headers, reference, 0, "order-key-000001", both)

    replay = _checkpoint(client, headers, reference, 0, "order-key-000001", reordered)

    assert replay.status_code == 200
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert _session_row(owner).checkpoint_revision == 1


def test_the_same_key_with_a_different_snapshot_is_an_idempotency_conflict(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "conflict-key-0001")

    response = _checkpoint(
        client, headers, reference, 0, "conflict-key-0001", _snapshot(elapsed=61))

    assert response.status_code == 409
    assert (response.json["error"]["code"]
            == "TRAINING_SESSION_IDEMPOTENCY_CONFLICT")
    assert _session_row(owner).checkpoint_revision == 1


@pytest.mark.parametrize("snapshot", [
    None,
    "not-an-object",
    {},
    {"current_exercise_index": 0, "elapsed_seconds": 0},
    {"current_exercise_index": 0, "elapsed_seconds": 0, "exercises": [], "x": 1},
    {"current_exercise_index": -1, "elapsed_seconds": 0, "exercises": []},
    {"current_exercise_index": 9, "elapsed_seconds": 0, "exercises": []},
    {"current_exercise_index": 0, "elapsed_seconds": -1, "exercises": []},
    {"current_exercise_index": 0, "elapsed_seconds": 86_401, "exercises": []},
    {"current_exercise_index": 0, "elapsed_seconds": True, "exercises": []},
    {"current_exercise_index": 0, "elapsed_seconds": 0, "exercises": {}},
])
def test_checkpoint_rejects_a_snapshot_that_breaks_the_contract(
    client, owner, as_mobile, workout_ref, snapshot
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    response = _checkpoint(client, headers, reference, 0, "bounds-key-00001", snapshot)

    assert response.status_code == 400
    assert response.json["error"]["code"] == "TRAINING_SESSION_INVALID_REQUEST"
    assert _session_row(owner).checkpoint_revision == 0


def test_checkpoint_rejects_an_exercise_outside_the_canonical_workout(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    response = _checkpoint(
        client, headers, reference, 0, "member-key-000001",
        _snapshot(exercise="ex_not_in_this_workout"))

    assert response.status_code == 400
    assert _session_row(owner).checkpoint_revision == 0


def test_checkpoint_rejects_a_duplicated_exercise_or_set_identity(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    duplicate_exercise = {
        "current_exercise_index": 0, "elapsed_seconds": 10,
        "exercises": [
            {"exercise_id": EXERCISE_A, "sets": []},
            {"exercise_id": EXERCISE_A, "sets": []},
        ],
    }
    duplicate_set = {
        "current_exercise_index": 0, "elapsed_seconds": 10,
        "exercises": [{"exercise_id": EXERCISE_A, "sets": [
            {"index": 0, "completed": True, "reps": 8, "weight_kg": 60.0},
            {"index": 0, "completed": False, "reps": None, "weight_kg": None},
        ]}],
    }

    for snapshot in (duplicate_exercise, duplicate_set):
        response = _checkpoint(
            client, headers, reference, 0, "dupe-key-00000001", snapshot)
        assert response.status_code == 400
    assert _session_row(owner).checkpoint_revision == 0


def test_checkpoint_enforces_its_per_dimension_bounds(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    too_many_sets = {
        "current_exercise_index": 0, "elapsed_seconds": 10,
        "exercises": [{"exercise_id": EXERCISE_A, "sets": [
            {"index": i, "completed": False, "reps": None, "weight_kg": None}
            for i in range(21)
        ]}],
    }
    over_weight = _snapshot()
    over_weight["exercises"][0]["sets"][0]["weight_kg"] = 1000.1
    over_reps = _snapshot(reps=1001)

    for snapshot in (too_many_sets, over_weight, over_reps):
        response = _checkpoint(
            client, headers, reference, 0, "bound-key-00000001", snapshot)
        assert response.status_code == 400
    assert _session_row(owner).checkpoint_revision == 0


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_a_terminal_session_accepts_no_further_checkpoint(
    client, owner, as_mobile, workout_ref, completion_proof
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _abandon(client, headers, reference)

    abandoned = _checkpoint(client, headers, reference, 0, "terminal-key-001")
    assert abandoned.status_code == 409
    assert abandoned.json["error"]["code"] == "TRAINING_SESSION_TERMINAL"

    second = _start(client, headers, workout_ref)
    second_ref = second.json["session"]["session_ref"]
    _complete(client, headers, second_ref, 0)

    completed = _checkpoint(client, headers, second_ref, 0, "terminal-key-002")
    assert completed.status_code == 409
    assert completed.json["error"]["code"] == "TRAINING_SESSION_TERMINAL"


def test_every_non_completion_command_works_with_providers_detonated(
    client, owner, as_mobile, workout_ref, monkeypatch
):
    """Running a workout is a deterministic database operation.

    Start, current, resume, checkpoint and abandon must never reach a Training
    or vision provider. Replacing both clients with objects that explode on ANY
    attribute access proves it against the real request path, not against an
    import list.
    """
    from app import extensions

    class _Detonator:
        def __getattr__(self, name):
            raise AssertionError(f"a session write reached provider method {name}")

    monkeypatch.setattr(extensions, "openai_client", _Detonator())
    monkeypatch.setattr(extensions, "bedrock_client", _Detonator())
    headers = as_mobile(owner)

    started = _start(client, headers, workout_ref)
    reference = started.json["session"]["session_ref"]
    with audit_clock(FIXED_NOW):
        current = client.get(CURRENT_PATH, headers=headers)
    resumed = _post(client, headers, f"{SESSIONS_PATH}/{reference}/resume")
    saved = _checkpoint(client, headers, reference, 0, "detonate-key-0001")
    ended = _abandon(client, headers, reference, reason="user_cancelled")

    assert started.status_code == 201
    assert current.status_code == 200
    assert resumed.status_code == 200
    assert saved.status_code == 200
    assert ended.status_code == 200


# -- 60. abandon --------------------------------------------------------------

def test_abandon_terminalizes_without_any_completion_side_effect(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "abandon-key-0001")
    before_xp = db.session.get(User, owner.id).rank_points or 0

    response = _abandon(client, headers, reference, reason="user_cancelled")

    assert response.status_code == 200
    session = response.json["session"]
    assert session["status"] == "abandoned"
    assert session["abandoned_at"].endswith("Z")
    assert session["completed_at"] is None
    # Progress is preserved, not deleted: the row stays as evidence.
    assert session["checkpoint"] == _snapshot()
    assert PumpCheck.query.count() == 0
    assert WorkoutLog.query.count() == 0
    assert (db.session.get(User, owner.id).rank_points or 0) == before_xp


def test_abandon_retry_replays_the_same_terminal_state(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    first = _abandon(client, headers, reference)

    replay = _abandon(client, headers, reference)

    assert first.headers["Idempotency-Replayed"] == "false"
    assert replay.status_code == 200
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json["session"]["abandoned_at"] == first.json["session"]["abandoned_at"]


def test_abandon_rejects_a_bounded_reason_that_is_not_a_reason_code(
    client, owner, as_mobile, workout_ref
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    response = _abandon(client, headers, reference, reason="I hurt my LEFT knee!")

    assert response.status_code == 400
    assert _session_row(owner).status == "active"


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_a_completed_session_cannot_be_abandoned_afterwards(
    client, owner, as_mobile, workout_ref, completion_proof
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _complete(client, headers, reference, 0)

    response = _abandon(client, headers, reference)

    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_SESSION_TERMINAL"
    assert _session_row(owner).status == "completed"
    assert PumpCheck.query.count() == 1


# -- 61. complete -------------------------------------------------------------

@pytest.mark.usefixtures("synthetic_ai_layer")
def test_complete_produces_exactly_one_set_of_canonical_side_effects(
    client, owner, as_mobile, workout_ref, completion_proof
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "complete-key-0001")

    response = _complete(client, headers, reference, 1)

    assert response.status_code == 200
    session = response.json["session"]
    assert session["status"] == "completed"
    assert session["completed_at"].endswith("Z")
    assert session["abandoned_at"] is None
    assert session["revision"] == 1
    completion = response.json["completion"]
    assert completion["outcome"] == "created"
    assert (completion["xp_awarded"] > 0) is bool(reward(1))
    # Canonical evidence, owned by workout_completion — exactly once.
    assert PumpCheck.query.filter_by(user_id=owner.id).count() == 1
    assert PumpCheck.query.one().date_key == FIXED_DAY
    markers = WorkoutLog.query.filter_by(
        user_id=owner.id, exercise_name=WORKOUT_COMPLETION_MARKER).all()
    assert len(markers) == 1
    assert completion_proof["validate"] == 1


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_complete_never_creates_a_pump_check_from_the_mobile_route_itself(
    client, owner, as_mobile, workout_ref, completion_proof
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    _complete(client, headers, reference, 0)

    check = PumpCheck.query.one()
    # The canonical service stamps the day key; a route-authored row would not.
    assert check.date_key == FIXED_DAY
    assert check.user_id == owner.id


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_a_lost_completion_response_replays_with_no_duplicate_side_effects(
    client, owner, as_mobile, workout_ref, completion_proof
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    first = _complete(client, headers, reference, 0)
    xp_after_first = db.session.get(User, owner.id).rank_points or 0

    replay = _complete(client, headers, reference, 0)

    assert first.json["completion"]["outcome"] == "created"
    assert replay.status_code == 200
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json["completion"]["outcome"] == "already_completed"
    assert replay.json["completion"]["xp_awarded"] == 0
    assert PumpCheck.query.count() == 1
    assert WorkoutLog.query.filter_by(
        exercise_name=WORKOUT_COMPLETION_MARKER).count() == 1
    assert (db.session.get(User, owner.id).rank_points or 0) == xp_after_first
    # The replay skips the expensive proof entirely.
    assert completion_proof["validate"] == 1


def test_complete_refuses_a_revision_that_no_longer_holds(
    client, owner, as_mobile, workout_ref, completion_proof
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "revconf-key-00001")

    response = _complete(client, headers, reference, 0)

    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_SESSION_REVISION_CONFLICT"
    assert response.headers["Session-Resolution"] == "reread"
    assert PumpCheck.query.count() == 0
    assert WorkoutLog.query.count() == 0
    assert _session_row(owner).status == "active"
    assert completion_proof["validate"] == 0


def test_complete_requires_an_if_match_revision(
    client, owner, as_mobile, workout_ref, completion_proof
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    with audit_clock(FIXED_NOW):
        response = client.post(
            f"{SESSIONS_PATH}/{reference}/complete",
            headers={**headers, "Idempotency-Key": "no-if-match-0001"},
            data={"location_type": "gym"})

    assert response.status_code == 428
    assert PumpCheck.query.count() == 0


def test_an_abandoned_session_can_never_be_completed(
    client, owner, as_mobile, workout_ref, completion_proof
):
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _abandon(client, headers, reference)

    response = _complete(client, headers, reference, 0)

    assert response.status_code == 409
    assert response.json["error"]["code"] == "TRAINING_SESSION_TERMINAL"
    assert PumpCheck.query.count() == 0
    assert WorkoutLog.query.count() == 0
    assert completion_proof["validate"] == 0


_MODEL_REASON = "MODEL-REASON-SENTINEL not a gym"


@pytest.fixture
def rejected_proof(monkeypatch, completion_proof):
    """The vision gate refuses the proof while the object store is ARMED and
    counted, so an upload that ran despite the refusal would be visible.
    ``verdict`` is mutable so a test can submit a later, accepted proof."""
    from app.blueprints import mobile_workout_sessions as routes

    verdict = {"valid": False, "fallback": False, "reason": _MODEL_REASON}

    def _validate_pump(image_bytes, location_type, description):
        completion_proof["validate"] += 1
        return dict(verdict)

    def _upload(*args, **kwargs):
        completion_proof["upload"] += 1
        return "pump-checks/upload-sentinel"

    monkeypatch.setattr(routes, "validate_pump_check", _validate_pump)
    monkeypatch.setattr(routes.s3_helper, "is_enabled", lambda: True)
    monkeypatch.setattr(routes.s3_helper, "upload_image", _upload)
    return SimpleNamespace(calls=completion_proof, verdict=verdict)


def _session_columns(user):
    db.session.expire_all()
    row = _session_row(user)
    return {c.name: getattr(row, c.name) for c in WorkoutSession.__table__.columns}


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_a_rejected_completion_proof_writes_nothing(
    client, owner, as_mobile, workout_ref, rejected_proof, monkeypatch
):
    """LP-13 PR3: the 422 refuses the submitted PROOF, not the session.

    Pins the whole contract a client builds its state machine on: the exact
    status/code/resolution, an unchanged envelope, a refusal decided BEFORE the
    completion transaction, an ACTIVE session whose every persisted column
    (checkpoint payload and revision included) is untouched, and no completion
    or history artefact of any kind.
    """
    from app.services import mobile_workout_sessions as service
    from app.services.workout_completion import already_completed_today

    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "rejected-key-00001")
    with audit_clock(FIXED_NOW):
        before_read = client.get(CURRENT_PATH, headers=headers).json
    before_columns = _session_columns(owner)
    before_xp = db.session.get(User, owner.id).rank_points or 0
    before_activity = Activity.query.filter_by(user_id=owner.id).count()
    entered_transaction = []
    real_complete = service.complete

    def _spy_complete(*args, **kwargs):
        entered_transaction.append(True)
        return real_complete(*args, **kwargs)

    monkeypatch.setattr(service, "complete", _spy_complete)

    response = _complete(client, headers, reference, 1)

    # Response: exact code + resolution, envelope unchanged (no new fields).
    assert response.status_code == 422
    assert set(response.json) == {"error"}
    error = response.json["error"]
    assert set(error) == {"code", "message", "retryable", "request_id"}
    assert error["code"] == "TRAINING_SESSION_COMPLETION_REJECTED"
    assert error["retryable"] is False
    assert response.headers["Session-Resolution"] == "terminal"
    assert "Retry-After" not in response.headers
    # Decided before the completion transaction: the gate ran, nothing after it.
    assert rejected_proof.calls["validate"] == 1
    assert entered_transaction == []
    assert rejected_proof.calls["upload"] == 0
    # Lifecycle + checkpoint: the session is ACTIVE and byte-identical.
    assert before_columns["status"] == "active"
    assert before_columns["checkpoint_revision"] == 1
    assert _session_columns(owner) == before_columns
    with audit_clock(FIXED_NOW):
        after_read = client.get(CURRENT_PATH, headers=headers).json
    assert after_read == before_read
    assert after_read["session"]["status"] == "active"
    assert after_read["session"]["revision"] == 1
    assert after_read["session"]["checkpoint"] == _snapshot()
    assert after_read["session"]["completed_at"] is None
    # No completion / history artefact.
    assert PumpCheck.query.count() == 0
    assert WorkoutLog.query.count() == 0
    assert Activity.query.filter_by(user_id=owner.id).count() == before_activity
    assert (db.session.get(User, owner.id).rank_points or 0) == before_xp
    assert already_completed_today(owner.id, date.fromisoformat(FIXED_DAY)) is False


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_a_rejected_proof_leaves_the_session_completable_by_a_later_proof(
    client, owner, as_mobile, workout_ref, rejected_proof
):
    """``Session-Resolution: terminal`` is terminal for the submitted proof only:
    the same ACTIVE session, at the same revision, completes with a later one."""
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "later-proof-key-01")

    rejected = _complete(client, headers, reference, 1, key="later-proof-key-02")
    rejected_proof.verdict["valid"] = True
    accepted = _complete(client, headers, reference, 1, key="later-proof-key-03")

    assert rejected.status_code == 422
    assert rejected.headers["Session-Resolution"] == "terminal"
    assert accepted.status_code == 200
    assert accepted.json["completion"]["outcome"] == "created"
    assert accepted.json["session"]["status"] == "completed"
    assert accepted.json["session"]["revision"] == 1
    assert accepted.json["session"]["checkpoint"] == _snapshot()
    assert PumpCheck.query.count() == 1
    assert WorkoutLog.query.filter_by(
        exercise_name=WORKOUT_COMPLETION_MARKER).count() == 1
    # Only the accepted proof reached the object store.
    assert rejected_proof.calls["validate"] == 2
    assert rejected_proof.calls["upload"] == 1


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_a_rejected_completion_proof_emits_one_bounded_diagnostic_line(
    client, owner, as_mobile, workout_ref, rejected_proof, caplog
):
    """The refusal is diagnosable by request id and a fixed category, and the
    line carries nothing the mobile boundary keeps out of its logs."""
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    with caplog.at_level(logging.INFO):
        response = _complete(client, headers, reference, 0)

    assert response.status_code == 422
    lines = [r.getMessage() for r in caplog.records
             if "event=completion_rejected" in r.getMessage()]
    assert len(lines) == 1, lines
    fields = dict(part.split("=", 1) for part in lines[0].split()[1:])
    assert lines[0].split()[0] == "mobile_workout_session"
    assert fields == {
        "event": "completion_rejected",
        "category": "completion_proof_rejected",
        "request_id": response.json["error"]["request_id"],
    }
    logged = "\n".join(r.getMessage() for r in caplog.records)
    for leak in ("MODEL-REASON-SENTINEL", "leg day", reference,
                 "upload-sentinel", "opaque-access-credential"):
        assert leak not in logged


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_an_unusable_completion_image_writes_nothing(
    client, owner, as_mobile, workout_ref, completion_proof, monkeypatch
):
    from app.blueprints import mobile_workout_sessions as routes

    monkeypatch.setattr(
        routes, "validate_uploaded_pump_check_image",
        lambda upload: (None, None, "invalid_image"))
    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    response = _complete(client, headers, reference, 0)

    assert response.status_code == 400
    assert PumpCheck.query.count() == 0
    assert _session_row(owner).status == "active"


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_completion_never_leaks_an_internal_failure_to_the_client(
    client, owner, as_mobile, workout_ref, completion_proof, monkeypatch
):
    from app.services import mobile_workout_sessions as service

    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    def _explode(*args, **kwargs):
        raise RuntimeError("psycopg2.OperationalError: secret connection string")

    monkeypatch.setattr(service, "complete", _explode)
    response = _complete(client, headers, reference, 0)

    assert response.status_code == 503
    assert response.json["error"]["code"] == "TRAINING_SESSION_UNAVAILABLE"
    assert response.json["error"]["retryable"] is True
    assert response.headers["Retry-After"] == "15"
    assert "psycopg2" not in response.get_data(as_text=True)


def test_the_in_transaction_revision_precondition_refuses_on_its_own(
    client, owner, as_mobile, workout_ref, completion_proof
):
    """The route's cheap preflight is NOT the guard that matters.

    ``prepare_complete`` rejects a stale revision before the expensive proof
    work, which is a latency/cost win but is inherently racy: a checkpoint can
    land between that check and the transaction. The guard that actually holds is
    inside ``complete_workout``, evaluated while the session row is locked. This
    test bypasses the route entirely so ONLY that guard can produce the refusal.
    """
    from app.services.workout_completion import (
        CompleteWorkoutCommand,
        SessionCompletionConflict,
        complete_workout,
    )

    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _checkpoint(client, headers, reference, 0, "intx-key-0000001")
    row = _session_row(owner)
    assert row.checkpoint_revision == 1

    with audit_clock(FIXED_NOW):
        with pytest.raises(SessionCompletionConflict) as raised:
            complete_workout(CompleteWorkoutCommand(
                user_id=owner.id,
                today=date.fromisoformat(FIXED_DAY),
                session_id=row.id,
                expected_checkpoint_revision=0,
                valid=True,
                entry_path="test",
            ))

    assert raised.value.reason == "revision"
    assert PumpCheck.query.count() == 0
    assert WorkoutLog.query.count() == 0
    assert _session_row(owner).status == "active"


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_a_completion_replay_does_not_even_attempt_a_second_insert(
    client, owner, as_mobile, workout_ref, completion_proof
):
    """Exact-once must not be bought with a failed INSERT round-trip.

    ``uq_pump_check_day`` is the authority and would classify a duplicate even
    without the read-only preflight, so a replay that "works" is not enough
    evidence: it must also be CHEAP. A replay that reaches the INSERT and relies
    on catching the IntegrityError burns a write and a rollback on every retry.
    """
    from sqlalchemy import event

    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]
    _complete(client, headers, reference, 0)
    # Fixture repair, not production behaviour: the canonical preflight windows on
    # ``created_at``, and this file freezes the CANONICAL day without freezing the
    # database default, so the row lands months outside its own Istanbul day. In
    # production those always agree; align them so the test measures the replay
    # path rather than the frozen clock.
    proof = PumpCheck.query.one()
    proof.created_at = FIXED_NOW.astimezone(timezone.utc).replace(tzinfo=None)
    db.session.commit()

    statements = []
    engine = db.engine

    def _record(conn, cursor, statement, params, context, many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    try:
        replay = _complete(client, headers, reference, 0)
    finally:
        event.remove(engine, "before_cursor_execute", _record)

    assert replay.status_code == 200
    assert replay.json["completion"]["outcome"] == "already_completed"
    inserts = [s for s in statements if s.lstrip().upper().startswith("INSERT")]
    assert inserts == [], inserts


# -- Today convergence (section 51) -------------------------------------------

@pytest.fixture
def live_workout_ref(app, owner):
    """A plan whose training day is the REAL current weekday, on a live clock.

    The rest of this file freezes the canonical day, which is fine for the write
    contracts but makes a Today proof dishonest: the completion authority windows
    on ``PumpCheck.created_at``, so a frozen canonical day and a live column
    default land in different Istanbul days and the completion would look
    unregistered for a reason that cannot happen in production.
    """
    slot = app_today().weekday()
    document = _plan_document()
    document["program"] = [_day(name) for name in WEEKDAYS]
    document["program"][slot] = _day(WEEKDAYS[slot], "antrenman")
    db.session.add(TrainingPlan(
        user_id=owner.id,
        plan_data=json.dumps(document, ensure_ascii=False),
        score=8.5, created_at=datetime(2026, 7, 1, 8, 30),
        lineage_id="live-session-lineage", mutation_version=2))
    db.session.commit()
    return mobile_training.workout_ref(
        app.config["SECRET_KEY"], owner.id, "live-session-lineage", 2, slot)


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_today_observes_the_session_lifecycle_through_the_canonical_authority(
    client, owner, as_mobile, live_workout_ref, completion_proof
):
    """The write surface must never need a second reader to be believed.

    /api/v1/today is a PROJECTION over the canonical workout-state resolver, and
    PR5 touches neither. Driving the lifecycle through the native writes and
    reading Today back is what proves the effects land in canonical state rather
    than in a private native store.
    """
    headers = as_mobile(owner)
    workout_ref = live_workout_ref

    def _today():
        response = client.get("/api/v1/today", headers=headers)
        assert response.status_code == 200
        return response.json["today"]

    before = _today()
    assert before["status"] == "scheduled_not_started"
    assert before["state"]["completed_today"] is False
    assert before["state"]["session"] is None
    assert before["workout"]["completed"] is False

    reference = client.post(
        SESSIONS_PATH, headers=headers,
        json={"workout_ref": workout_ref}).json["session"]["session_ref"]
    started = _today()
    # Founder 12-22: no Resume flow. A legacy ACTIVE session never overrides
    # Today's base action/state and is not reported to the client.
    assert started["status"] == before["status"]
    assert started["state"]["session"] is None
    assert started["state"]["session_state"] == "none"
    assert started["state"]["action"] == before["state"]["action"]

    client.put(
        f"{SESSIONS_PATH}/{reference}/checkpoint",
        headers={**headers, "If-Match": "0", "Idempotency-Key": "today-key-01"},
        json={"checkpoint": _snapshot()})
    saved = _today()
    # Durable progress is session state, not completion: Today must NOT move.
    assert saved["status"] == started["status"]
    assert saved["state"]["completed_today"] is False
    assert saved["state"]["session"] is None

    client.post(
        f"{SESSIONS_PATH}/{reference}/complete",
        headers={**headers, "If-Match": "1", "Idempotency-Key": "today-key-02"},
        data={"location_type": "gym"})
    done = _today()
    assert done["status"] == "completed"
    assert done["state"]["completed_today"] is True
    assert done["state"]["execution_state"] == "completed"
    assert done["workout"]["completed"] is True


def test_today_reports_an_abandoned_session_as_not_completed(
    client, owner, as_mobile, live_workout_ref
):
    headers = as_mobile(owner)
    reference = client.post(
        SESSIONS_PATH, headers=headers,
        json={"workout_ref": live_workout_ref}).json["session"]["session_ref"]
    client.put(
        f"{SESSIONS_PATH}/{reference}/checkpoint",
        headers={**headers, "If-Match": "0", "Idempotency-Key": "today-key-03"},
        json={"checkpoint": _snapshot()})

    client.post(f"{SESSIONS_PATH}/{reference}/abandon", headers=headers,
                json={"reason": "user_cancelled"})

    today = client.get("/api/v1/today", headers=headers).json["today"]
    # No completion was earned, and the terminal session is reported honestly:
    # visible, but never resumable and never a completion.
    assert today["state"]["completed_today"] is False
    assert today["state"]["session_state"] == "abandoned"
    assert today["state"]["session"]["status"] == "abandoned"
    assert today["state"]["session"]["resumable"] is False
    assert today["state"]["action"] == "start"
    assert today["workout"]["completed"] is False


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_the_native_completion_never_fans_a_pump_check_out_to_friends(
    client, owner, as_mobile, workout_ref, completion_proof
):
    from app.models import Message

    headers = as_mobile(owner)
    reference = _start(client, headers, workout_ref).json["session"]["session_ref"]

    _complete(client, headers, reference, 0)

    assert PumpCheck.query.one().visibility == "private"
    assert Message.query.count() == 0
