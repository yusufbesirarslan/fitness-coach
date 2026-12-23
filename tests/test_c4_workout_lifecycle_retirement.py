"""C4 Option B (founder 2026-12-23): retired workout lifecycle, shipped default.

Nothing here opens the retired routes. ``workout_lifecycle_reopened`` is
opt-in and this module never opts in, so every test runs exactly the 1.2.0
configuration:

* the seven lifecycle routes are absent (404 before auth, nothing read or
  written), and old-session creation is unavailable;
* the capabilities answer advertises only what a live route accepts;
* Complete Workout works without sets, with sets, with a Pump Check and under
  retry, and reconciles a legacy ACTIVE session without losing its data;
* /finish feeds Training Insight and Exercise History;
* account deletion still removes every session;
* no Coach tool result names a reward that was not granted.
"""
import ast
import json
import re
from datetime import timedelta, timezone
from pathlib import Path

import pytest

from app.extensions import db
from app.models import PumpCheck, WorkoutCompletionDay, WorkoutSession
from app.services import mobile_auth, workout_lifecycle_retirement
from app.services.workout_session import RETIRED_LIFECYCLE_REASON
from app.timeutil import audit_clock
from tests.test_g4_cardio_sessions import get, post
from tests.test_mobile_workout_sessions_api import (  # noqa: F401  (fixtures)
    EXERCISE_A, EXERCISE_B, FIXED_DAY, FIXED_NOW, SESSIONS_PATH, as_mobile, owner,
    plan, seed_legacy_session, sessions_enabled, stranger, workout_ref,
)

FINISH = f"{SESSIONS_PATH}/finish"
CAPABILITIES = "/api/v1/training/workout-execution-capabilities"
LIVE_ENDPOINTS = {
    "mobile_api.finish_workout_without_photo",
    "mobile_api.workout_execution_capabilities",
    "mobile_api.read_training_insight",
}


def _retired_requests(ref):
    """(method, path, kwargs) for each retired route, with valid-looking input."""
    guarded = {"If-Match": "0", "Idempotency-Key": "c4-retired-key-01"}
    return [
        ("post", SESSIONS_PATH, {"json": {"workout_ref": ref}}),
        ("get", f"{SESSIONS_PATH}/current", {}),
        ("get", f"{SESSIONS_PATH}/{ref}", {}),
        ("post", f"{SESSIONS_PATH}/{ref}/resume", {"json": {}}),
        ("put", f"{SESSIONS_PATH}/{ref}/checkpoint",
         {"json": {"checkpoint": {}}, "extra": guarded}),
        ("post", f"{SESSIONS_PATH}/{ref}/abandon", {"json": {}}),
        ("post", f"{SESSIONS_PATH}/{ref}/complete",
         {"data": {"location_type": "gym", "description": "x"}, "extra": guarded}),
    ]


def _send(client, method, path, headers, kwargs):
    kwargs = dict(kwargs)
    headers = {**(headers or {}), **kwargs.pop("extra", {})}
    with audit_clock(FIXED_NOW):
        return getattr(client, method)(path, headers=headers, **kwargs)


def _assert_absent(response):
    assert response.status_code == 404, response.get_json()
    assert response.get_json()["error"]["code"] == "TRAINING_SESSION_NOT_FOUND"
    # The blueprint marks every answer no-store (contract 2 adds "private").
    assert response.headers["Cache-Control"] in {"no-store", "private, no-store"}
    assert "Session-Resolution" not in response.headers


def _finish(client, headers, ref, key=None, **extra):
    return post(client, FINISH, {**headers, "Idempotency-Key": key or f"finish:{FIXED_DAY}:{ref}"},
                when=FIXED_NOW, json={"workout_ref": ref, "workout_date": FIXED_DAY, **extra})


def _sets(exercise=EXERCISE_A, reps=(8, 7)):
    return [{"exercise_id": exercise, "sets": [
        {"index": i, "completed": True, "reps": r, "weight_kg": 60.0}
        for i, r in enumerate(reps)]}]


# ── The switch ───────────────────────────────────────────────────────────────

def test_the_retirement_is_a_closed_code_constant():
    assert workout_lifecycle_retirement.LIFECYCLE_ROUTES_AVAILABLE is False
    assert workout_lifecycle_retirement.available() is False
    tree = ast.parse(Path(workout_lifecycle_retirement.__file__).read_text())
    imported = {alias.name for node in ast.walk(tree)
                if isinstance(node, (ast.Import, ast.ImportFrom))
                for alias in node.names}
    imported |= {node.module for node in ast.walk(tree)
                 if isinstance(node, ast.ImportFrom) and node.module}
    # No environment, config, request or database channel can open it.
    assert imported == set(), imported


def test_exactly_the_seven_lifecycle_endpoints_are_retired(app):
    retired = workout_lifecycle_retirement.RETIRED_ENDPOINTS
    assert len(retired) == 7
    for endpoint in retired:
        assert getattr(app.view_functions[endpoint], "_retired_workout_lifecycle", False), endpoint
    for endpoint in LIVE_ENDPOINTS:
        assert not getattr(app.view_functions[endpoint], "_retired_workout_lifecycle", False)
    rules = {rule.endpoint: rule.rule for rule in app.url_map.iter_rules()
             if rule.endpoint in retired}
    assert sorted(rules.values()) == sorted([
        "/api/v1/training/workout-sessions",
        "/api/v1/training/workout-sessions/current",
        "/api/v1/training/workout-sessions/<session_reference>",
        "/api/v1/training/workout-sessions/<session_reference>/resume",
        "/api/v1/training/workout-sessions/<session_reference>/checkpoint",
        "/api/v1/training/workout-sessions/<session_reference>/abandon",
        "/api/v1/training/workout-sessions/<session_reference>/complete",
    ])


# ── Retired routes are absent ────────────────────────────────────────────────

@pytest.mark.parametrize("authenticated", [False, True])
def test_every_retired_route_is_absent_before_auth_and_writes_nothing(
        app, client, owner, workout_ref, monkeypatch, authenticated):
    app.config.update(FITX_TRAINING_EXECUTION_CONTEXT_ENABLED=True,
                      FITX_TRAINING_INSIGHTS_ENABLED=True)
    calls = []
    monkeypatch.setattr(mobile_auth, "authenticate_access",
                        lambda raw: calls.append(raw) or pytest.fail("auth must not run"))
    # The limiter is off in tests. In production the app-wide default limiter
    # may resolve the Bearer principal for its key before the 404, as for every
    # flag-off route; the route's own gate and every product read/write never run.
    headers = {"Authorization": "Bearer opaque"} if authenticated else None
    for method, path, kwargs in _retired_requests(workout_ref):
        _assert_absent(_send(client, method, path, headers, kwargs))
    assert calls == []
    assert WorkoutSession.query.count() == 0
    assert WorkoutCompletionDay.query.count() == 0
    assert PumpCheck.query.count() == 0


def test_old_session_creation_is_unavailable_and_a_legacy_session_is_untouchable(
        app, client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    start = _send(client, "post", SESSIONS_PATH, headers, {"json": {"workout_ref": workout_ref}})
    _assert_absent(start)
    assert WorkoutSession.query.filter_by(user_id=owner.id).count() == 0

    legacy = seed_legacy_session(app, owner, workout_ref)
    row = WorkoutSession.query.filter_by(public_id=legacy).one()
    before = (row.status, row.checkpoint_revision, row.checkpoint_data, row.last_activity_at)
    db.session.remove()
    for method, path, kwargs in _retired_requests(workout_ref)[1:]:
        _assert_absent(_send(client, method, path.replace(workout_ref, legacy), headers, kwargs))
    row = WorkoutSession.query.filter_by(public_id=legacy).one()
    assert (row.status, row.checkpoint_revision, row.checkpoint_data, row.last_activity_at) == before
    assert WorkoutSession.query.filter_by(user_id=owner.id).count() == 1


# ── Capabilities ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("p0, p1, insights", [
    (True, True, True), (True, False, False), (False, True, False), (False, False, False),
])
def test_capabilities_advertise_only_the_live_surface(
        app, client, owner, as_mobile, p0, p1, insights):
    app.config.update(FITX_TRAINING_EXECUTION_CONTEXT_ENABLED=p0,
                      FITX_TRAINING_INSIGHTS_ENABLED=p1)
    response = client.get(CAPABILITIES, headers=as_mobile(owner))
    assert response.status_code == 200
    # Same four keys and contract_version the 1.2.0 parser requires; no v2
    # checkpoint or execution-context write is advertised, because none exists.
    assert response.get_json() == {
        "contract_version": 1, "checkpoint_versions": [1],
        "execution_context_enabled": False, "insights_enabled": insights}


def test_contract_two_is_no_longer_negotiated_on_the_live_routes(
        app, client, owner, as_mobile, workout_ref):
    app.config.update(FITX_TRAINING_EXECUTION_CONTEXT_ENABLED=True,
                      FITX_TRAINING_INSIGHTS_ENABLED=True)
    v2 = _finish(client, as_mobile(owner, **{"AxisAI-Workout-Contract": "2"}), workout_ref)
    _assert_absent(v2)
    assert WorkoutSession.query.count() == 0
    v1 = _finish(client, as_mobile(owner), workout_ref)
    assert v1.status_code == 200 and v1.get_json()["outcome"] == "created"


# ── Complete Workout matrix ──────────────────────────────────────────────────

def test_complete_workout_without_sets_and_its_retry(client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    first = _finish(client, headers, workout_ref)
    assert first.status_code == 200, first.get_json()
    assert first.get_json() == {"outcome": "created", "workout_ref": workout_ref,
                                "workout_date": FIXED_DAY}
    replay = _finish(client, headers, workout_ref)
    assert replay.get_json()["outcome"] == "already_completed"
    assert replay.headers["Idempotency-Replayed"] == "true"
    other_key = _finish(client, headers, workout_ref, key="finish:another-attempt")
    assert other_key.get_json()["outcome"] == "already_completed"
    assert WorkoutCompletionDay.query.filter_by(user_id=owner.id).count() == 1
    assert WorkoutSession.query.filter_by(user_id=owner.id, status="completed").count() == 1


def test_complete_workout_with_sets_and_its_retry(client, owner, as_mobile, workout_ref):
    headers = as_mobile(owner)
    first = _finish(client, headers, workout_ref, exercises=_sets())
    assert first.status_code == 200, first.get_json()
    body = first.get_json()
    assert body["outcome"] == "created" and body["checkpoint_revision"] == 1
    replay = _finish(client, headers, workout_ref, exercises=_sets())
    assert replay.get_json()["outcome"] == "already_completed"
    assert replay.get_json()["session_ref"] == body["session_ref"]
    session = WorkoutSession.query.filter_by(user_id=owner.id).one()
    assert session.status == "completed" and session.checkpoint_revision == 1
    assert json.loads(session.checkpoint_data)["exercises"][0]["sets"][1]["reps"] == 7
    assert session.execution_context_data is None


def test_a_failed_completion_writes_nothing_and_the_retry_completes(
        client, owner, as_mobile, workout_ref, monkeypatch):
    from app.services import workout_completion
    headers = as_mobile(owner)
    real = workout_completion.complete_workout

    def unavailable(command):
        raise RuntimeError("synthetic persistence failure")

    monkeypatch.setattr(workout_completion, "complete_workout", unavailable)
    failed = _finish(client, headers, workout_ref, exercises=_sets())
    assert failed.status_code == 503 and failed.get_json()["error"]["retryable"] is True
    assert WorkoutSession.query.filter_by(user_id=owner.id).count() == 0
    assert WorkoutCompletionDay.query.filter_by(user_id=owner.id).count() == 0
    monkeypatch.setattr(workout_completion, "complete_workout", real)
    retried = _finish(client, headers, workout_ref, exercises=_sets())
    assert retried.status_code == 200 and retried.get_json()["outcome"] == "created"


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_complete_workout_then_pump_check(client, owner, as_mobile, workout_ref, monkeypatch):
    from app.services.mobile_pump_checks import service
    from tests.test_mobile_pump_check_api import PATH, _analysis, _command

    headers = as_mobile(owner)
    assert _finish(client, headers, workout_ref).get_json()["outcome"] == "created"
    monkeypatch.setattr(service.s3_helper, "is_enabled", lambda: True)
    monkeypatch.setattr(service.s3_helper, "upload_image",
                        lambda *a, **kw: f"pump-checks/{owner.id}/2026/07/private.jpg")
    monkeypatch.setattr(service.s3_helper, "generate_presigned_url",
                        lambda *a, **kw: "https://media.example.test/temporary")
    monkeypatch.setattr(service, "analyze_image", lambda *a, **kw: _analysis())
    pump = client.post(PATH, data=_command(), headers={**headers, "Idempotency-Key": "c4-pump-0001"})
    assert pump.status_code == 201, pump.get_json()
    assert pump.get_json()["pump_check"]["analysis_status"] == "completed"
    # The Pump Check never re-completes or un-completes the day.
    assert _finish(client, headers, workout_ref).get_json()["outcome"] == "already_completed"
    assert WorkoutCompletionDay.query.filter_by(user_id=owner.id).count() == 1
    assert PumpCheck.query.filter_by(user_id=owner.id).count() == 1


# ── Legacy unfinished sessions ───────────────────────────────────────────────

@pytest.mark.parametrize("with_sets", [False, True])
def test_a_legacy_unfinished_session_is_reconciled_by_complete_workout(
        app, client, owner, as_mobile, workout_ref, with_sets):
    headers = as_mobile(owner)
    legacy = seed_legacy_session(app, owner, workout_ref, checkpoint_key="c4-legacy-01")
    kept = WorkoutSession.query.filter_by(public_id=legacy).one().checkpoint_data
    db.session.remove()
    today = get(client, "/api/v1/today", headers, FIXED_NOW).get_json()["today"]
    assert today["state"]["action"] not in {"resume", "blocked"}
    assert today["state"]["session"] is None

    extra = {"exercises": _sets(exercise=EXERCISE_B)} if with_sets else {}
    result = _finish(client, headers, workout_ref, **extra)
    assert result.status_code == 200, result.get_json()
    assert result.get_json()["outcome"] == "created"
    row = WorkoutSession.query.filter_by(public_id=legacy).one()
    assert row.checkpoint_data == kept  # the legacy sets are never lost
    if with_sets:
        assert (row.status, row.terminal_reason) == ("abandoned", RETIRED_LIFECYCLE_REASON)
        fresh = WorkoutSession.query.filter(WorkoutSession.user_id == owner.id,
                                            WorkoutSession.public_id != legacy).one()
        assert fresh.status == "completed"
    else:
        assert row.status == "completed"
    assert WorkoutCompletionDay.query.filter_by(user_id=owner.id).count() == 1


# ── /finish → Training Insight and Exercise History ──────────────────────────

def test_finish_with_sets_feeds_training_insight_and_exercise_history(
        app, client, make_user, as_mobile, monkeypatch):
    from app.services import mobile_training
    from app.services.workout_completion import service as completion_service
    from tests.test_ti03_api import (
        INSIGHT, PLAN_LINEAGE, PLAN_VERSION, SQUAT, THURSDAY_ONE, THURSDAY_TWO,
        _CompletionClock, _plan,
    )

    app.config.update(FITX_TRAINING_EXECUTION_CONTEXT_ENABLED=True,
                      FITX_TRAINING_INSIGHTS_ENABLED=True,
                      FITX_EXERCISE_PERFORMANCE_HISTORY_ENABLED=True)
    monkeypatch.setattr(completion_service, "datetime", _CompletionClock)
    user = make_user("c4-insight-owner")
    _plan(user.id)
    headers = as_mobile(user)
    caps = client.get(CAPABILITIES, headers=headers).get_json()
    assert caps["insights_enabled"] is True and caps["execution_context_enabled"] is False

    refs = []
    for when, reps in ((THURSDAY_ONE, (8, 8, 8)), (THURSDAY_TWO, (9, 9, 8))):
        _CompletionClock.moment = when.astimezone(timezone.utc).replace(tzinfo=None)
        reference = mobile_training.workout_ref(
            app.config["SECRET_KEY"], user.id, PLAN_LINEAGE, PLAN_VERSION, 3)
        day = when.date().isoformat()
        done = post(client, FINISH, {**headers, "Idempotency-Key": f"finish:{day}:{reference}"},
                    when=when, json={"workout_ref": reference, "workout_date": day,
                                     "exercises": _sets(exercise=SQUAT, reps=reps)})
        assert done.status_code == 200, done.get_json()
        assert done.get_json()["outcome"] == "created"
        refs.append(done.get_json()["session_ref"])

    later = THURSDAY_TWO + timedelta(days=3)
    with audit_clock(later):
        insight = client.get(INSIGHT.format(refs[1]), headers=headers)
    assert insight.status_code == 200, insight.get_json()
    body = insight.get_json()["training_insight"]
    assert (body["state"], body["kind"], body["exercise_id"]) == (
        "available", "performance_improved", SQUAT)
    reps = {item["metric"]: item for item in body["evidence"]}["reps"]
    assert (reps["previous"], reps["current"], reps["previous_session_ref"]) == (24, 26, refs[0])

    with audit_clock(later):
        history = client.get(f"/api/v1/training/exercises/{SQUAT}/performance-history",
                             headers=headers)
    assert history.status_code == 200, history.get_json()
    projection = history.get_json()["exercise_performance_history"]
    assert projection["state"] == "available"
    assert len(projection["occurrences"]) == 2


# ── Account deletion ─────────────────────────────────────────────────────────

def test_account_deletion_still_removes_finish_and_legacy_sessions(
        app, client, owner, stranger, as_mobile, workout_ref):
    from app.cli import _purge_user
    from app.models import User
    seed_legacy_session(app, owner, workout_ref, checkpoint_key=None)
    assert _finish(client, as_mobile(owner), workout_ref).status_code == 200
    assert WorkoutSession.query.filter_by(user_id=owner.id).count() >= 1
    _purge_user(db.session.get(User, owner.id))
    db.session.commit()
    assert WorkoutSession.query.filter_by(user_id=owner.id).count() == 0
    assert WorkoutCompletionDay.query.filter_by(user_id=owner.id).count() == 0


# ── Coach: no reward that was not granted ────────────────────────────────────

def test_coach_tool_results_name_no_reward_while_rewards_are_retired(auth_user):
    from app.services import ai_coach, coach_privacy, gamification
    assert gamification.REWARDS_AVAILABLE is False
    json.loads(ai_coach._tool_stage_workout_log(auth_user.id, "Bench", 5, 5, 100))
    ai_coach._begin_coach_turn()
    committed = json.loads(ai_coach._tool_confirm_and_commit_workout_log(auth_user.id))
    assert committed["status"] == "committed"
    assert "xp_awarded" not in committed and "awarded" not in committed
    # Defence in depth: even a legacy-shaped result never carries reward fields
    # to the model.
    legacy = json.dumps({"status": "committed", "is_gym": True, "form_rating": 8,
                         "awarded": True, "xp_awarded": 35})
    projected = json.loads(coach_privacy.tool_result("analyze_gym_photo", legacy))
    assert projected == {"status": "committed", "is_gym": True, "form_rating": 8}
    description = next(tool["description"] for tool in ai_coach._COACH_TOOL_DEFS
                       if tool["name"] == "analyze_gym_photo")
    assert "ödül" not in description.casefold()
    for tool in ai_coach._COACH_TOOL_DEFS:
        assert not re.search(r"xp|ödül|reward|seviye|level", tool["description"].casefold()), tool["name"]


# ── No live route reaches a retired command ──────────────────────────────────

RETIRED_COMMANDS = {"start", "current", "read", "resume", "checkpoint", "abandon",
                    "complete", "prepare_complete"}


def test_only_retired_views_call_the_retired_service_commands():
    """No /api/v1 route calls a mobile lifecycle command outside a retired view.

    Scope: calls through the ``sessions`` alias of
    ``app.services.mobile_workout_sessions``. The browser lifecycle routes in
    ``training.py`` are closed separately by B4 (``LEGACY_WEB_AVAILABLE``).
    """
    blueprints = Path(__file__).resolve().parents[1] / "app" / "blueprints"
    visited = set()
    for path in blueprints.glob("*.py"):
        visited.add(path.name)
        tree = ast.parse(path.read_text())
        for function in [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]:
            decorators = {getattr(d, "id", getattr(d, "attr", "")) for d in function.decorator_list}
            for node in ast.walk(function):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "sessions"
                        and node.func.attr in RETIRED_COMMANDS):
                    assert path.name == "mobile_workout_sessions.py", (path, function.name)
                    assert ("_retired_lifecycle" in decorators
                            or function.name == "_complete_with_photo"), function.name
    assert "mobile_workout_sessions.py" in visited, blueprints
