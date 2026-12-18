"""V1.2 WS-E slices composed on WS-A's stored-grant authority (disposable PG).

Native routes, D1 consent, health permission, cohort gate, allowance ledger and
provider admission are real. Identity, object storage and the provider SDK are
synthetic, so the assertions read the exact request the SDK would have sent. The
Gunicorn-only publication socket is bypassed, as in the Coach PG suites; it is
qualified in ``test_coach_publication_transport_pg``.
This is source composition, not deployed or real-model qualification.
"""
from datetime import timedelta
import json
import os
from types import SimpleNamespace

import pytest

if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("explicit disposable PostgreSQL required", allow_module_level=True)

from app.extensions import db  # noqa: E402
from app.models import PumpCheck, User  # noqa: E402
from app.services import ai, ai_spend_guard  # noqa: E402
from app.services.mobile_pump_checks import service as pump  # noqa: E402
from app.services.weekly_review import operations, provider  # noqa: E402
from app.timeutil import app_today  # noqa: E402
from tests import exercise_history_support as history  # noqa: E402
from tests.test_d1_four_purpose_registration_pg import _adult  # noqa: E402
from tests.test_f01_training_source_candidate_pg import candidate, call  # noqa: E402, F401
from tests.test_mobile_pump_check_api import (  # noqa: E402
    COACHING, LEGACY_PUMP_CHECK_KEYS, _analysis, _assert_legacy_shape, _command)
from tests.test_v12_expanded_consent_pg import (  # noqa: E402
    CASES, _legacy_entry, _owner, _send, _switch, _upgrade_entry)

pytestmark = pytest.mark.pg_concurrency

PUMP = "/api/v1/pump-checks"
CHECK_INS = "/api/v1/progress/check-ins"
# state -> (expanded context sent, refused)
STATES = {
    "legacy": (False, False),
    "expanded": (True, False),
    "expanded_offer_closed": (False, False),
    "expanded_then_legacy_event": (True, False),
    "revoked": (False, True),
}


@pytest.fixture
def sent(candidate, monkeypatch):  # noqa: F811
    """Every request body that reached the synthetic SDK, with its answer."""
    from app import consent_publication

    monkeypatch.setattr(consent_publication, "protect_response", lambda response: response)
    requests, answer = [], {}

    def sdk(**kwargs):
        requests.append(json.dumps(kwargs, ensure_ascii=False, default=str))
        return SimpleNamespace(stop_reason="end_turn", usage=None, content=[
            SimpleNamespace(type="text", text=json.dumps(answer["value"], ensure_ascii=False))])

    monkeypatch.setattr(ai, "bedrock_client", SimpleNamespace(messages=SimpleNamespace(create=sdk)))
    return requests, answer


def _reach(client, headers, monkeypatch, case, state):
    purpose, _, expanded, *_ = case
    _switch(monkeypatch, expanded)
    legacy, upgrade = _legacy_entry(client, headers, purpose), _upgrade_entry(client, headers, purpose)
    _send(client, headers, legacy, "affirmative_grant", f"{state}-l")
    if state != "legacy":
        _send(client, headers, upgrade, "affirmative_grant", f"{state}-s")
    if state == "expanded_then_legacy_event":
        _send(client, headers, legacy, "affirmative_grant", f"{state}-l2")
    if state == "revoked":
        _send(client, headers, legacy, "revoke", f"{state}-r")
    if state == "expanded_offer_closed":
        _switch(monkeypatch)


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("language", ["en", "tr"])
def test_pump_check_sends_and_reports_the_goal_only_under_the_stored_grant(
        candidate, sent, monkeypatch, state, language):  # noqa: F811
    app, client, _ = candidate
    requests, answer = sent
    used, refused = STATES[state]
    headers = _adult(client)
    owner = _owner(app)
    with app.app_context():
        user = db.session.get(User, owner)
        user.goal, user.target_weight, user.language = "kas kazanma", 91.5, language
        db.session.commit()
    monkeypatch.setattr(pump.s3_helper, "is_enabled", lambda: True)
    monkeypatch.setattr(pump.s3_helper, "upload_image",
                        lambda *a, **k: f"pump-checks/{owner}/2026/12/private.jpg")
    monkeypatch.setattr(pump.s3_helper, "generate_presigned_url",
                        lambda *a, **k: "https://media.example.test/temporary")
    _reach(client, headers, monkeypatch, CASES[0], state)
    answer["value"] = {**_analysis(), "coaching_feedback": COACHING}

    def command():                     # V12-06: no capture time is supplied
        return {key: value for key, value in _command().items() if key != "captured_at"}

    keyed = {**headers, "Idempotency-Key": "composed-pump-0001"}
    created = call(client, "post", f"{PUMP}?include_personalized=1", headers=keyed,
                   data=command(), status=403 if refused else 201)
    if refused:
        assert created["error"]["code"] == "AI_CONSENT_REQUIRED"
        assert requests == []
        return
    assert len(requests) == 1
    assert ("build_muscle" in requests[0]) is used
    assert "91.5" not in requests[0] and "target_weight" not in requests[0]
    check = created["pump_check"]
    assert set(check) == LEGACY_PUMP_CHECK_KEYS | {"personalized_analysis"}
    assert check["captured_at"].endswith("Z")
    assert check["personalized_analysis"].get("context_used") == (["goal"] if used else None)
    with app.app_context():
        assert "build_muscle" not in json.dumps(PumpCheck.query.one().analysis)
    # 101127 replays and reads the same stored result without any V1.2 member.
    _assert_legacy_shape(call(client, "post", PUMP, headers=keyed, data=command()))
    _assert_legacy_shape(call(client, "get", f'{PUMP}/{check["id"]}', headers=headers))
    assert len(requests) == 1
    # Withdrawal keeps the statement of the finished operation and stops the next.
    _send(client, headers, _legacy_entry(client, headers, CASES[0][0]), "revoke", f"{state}-end")
    call(client, "post", PUMP, headers={**headers, "Idempotency-Key": "composed-pump-0002"},
         data=command(), status=403)
    assert len(requests) == 1
    stored = call(client, "get", f'{PUMP}/{check["id"]}?include_personalized=1', headers=headers)
    assert stored["pump_check"]["personalized_analysis"] == check["personalized_analysis"]


@pytest.mark.parametrize("language", ["en", "tr"])
@pytest.mark.parametrize("logged", [True, False], ids=["logged", "no_records"])
@pytest.mark.parametrize("state", STATES)
def test_weekly_review_sends_and_reports_workouts_only_under_the_stored_grant(
        candidate, sent, monkeypatch, state, logged, language):  # noqa: F811
    app, client, _ = candidate
    requests, answer = sent
    used, refused = STATES[state]
    app.config[provider.FLAG] = True
    monkeypatch.setattr(ai_spend_guard, "WEEKLY_REVIEW_DAILY_ATTEMPT_LIMIT", 20)
    headers = _adult(client)
    owner = _owner(app)
    with app.app_context():
        db.session.get(User, owner).language = language
        db.session.commit()
        if logged:
            for back, load in ((9, 50.0), (2, 55.0)):
                history.persist(owner, history.candidate(
                    f"composed-{back}", app_today() - timedelta(days=back),
                    [(history.SQUAT, history.straight(load, 8))]))
    _reach(client, headers, monkeypatch, CASES[1], state)
    answer["value"] = {"language": language, "summary": ["training_intensity"], "changes": [],
                       "next_week_actions": ["recovery"]}
    saved = call(client, "post", f"{CHECK_INS}?contract_version=2", status=201,
                 headers={**headers, "Idempotency-Key": "composed-weekly-01"}, json={
                     "weight_kg": 78.0, "training_intensity": 4, "fatigue": 2, "sleep_quality": 5,
                     "nutrition_adherence": "not_applicable", "progressive_overload": "yes"})
    with app.app_context():
        operations.drain()
    path = f'{CHECK_INS}/{saved["check_in_id"]}/evaluation?contract_version=1'
    result = call(client, "get", f"{path}&include_longitudinal=1", headers=headers)
    if refused:
        assert result["status"] == "unavailable" and requests == []
        return
    assert result["status"] == "completed", result
    assert len(requests) == 1
    assert ('\\"workouts\\"' in requests[0].replace("\\\\", "\\")) is used
    assert ("Squat" in requests[0]) is (used and logged)
    for forbidden in ("missed", "scheduled", "completed_count", "intake", "calorie"):
        assert f'{forbidden}\\"' not in requests[0]
    evaluation = result["evaluation"]
    assert "longitudinal" in evaluation
    expected = None if not used else "comparable_sets" if logged else "no_records"
    assert evaluation.get("workout_evidence", {}).get("status") == expected
    if used and logged:
        assert {"en": "more weight", "tr": "daha fazla ağırlık"}[language] in (
            evaluation["workout_evidence"]["summary"])
    legacy = call(client, "get", path, headers=headers)["evaluation"]
    assert legacy["language"] == language
    assert set(legacy) == {"language", "summary", "changes", "next_week_actions"}


def test_comparison_stays_closed_beside_the_expanded_slices(candidate, sent, monkeypatch):  # noqa: F811
    _, client, _ = candidate
    requests, _ = sent
    headers = _adult(client)
    _reach(client, headers, monkeypatch, CASES[0], "expanded")
    refused = call(client, "post", "/api/v1/pump-check-comparisons?include_dates=1", status=403,
                   headers={**headers, "Idempotency-Key": "composed-compare-1"},
                   json={"baseline_pump_check_id": "A" * 24, "current_pump_check_id": "B" * 24})
    assert refused["error"]["code"] == "AI_CONSENT_DISCLOSURE_UNAVAILABLE"
    assert requests == []
