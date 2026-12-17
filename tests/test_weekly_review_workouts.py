from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import ai, ai_consent, ai_launch
from app.services.weekly_review import contract, provider, workouts
from tests.exercise_history_support import ANCHOR, SQUAT, candidate, day, persist, straight, utc_noon


def test_workout_projection_limits_owner_completed_dates_and_performed_sets(make_user):
    owner = make_user("weekly-workouts-owner").id
    stranger = make_user("weekly-workouts-stranger").id
    persist(owner, candidate("too-old", day(-84)))
    persist(owner, candidate("window-edge", day(-83), [(SQUAT, straight(40.0, 8))]))
    persist(owner, candidate("completed", day(-2), [(SQUAT, [(0, True, 8, 45.0), (1, False, 7, 99.0)])]))
    persist(owner, candidate("future", ANCHOR, [(SQUAT, straight(60.0, 8))]))
    persist(owner, candidate("incomplete", day(-1)), status="active")
    persist(stranger, candidate("foreign", day(-3)))
    block = workouts.load(owner, utc_noon(ANCHOR) - timedelta(minutes=1))
    assert [item["day"] for item in block["sessions"]] == [day(-2).isoformat(), day(-83).isoformat()]
    assert block["sessions"][0]["exercises"][0]["sets"] == [{"weight_kg": 45.0, "reps": 8}]
    assert "public_id" not in json.dumps(block)
    assert workouts.compare_recorded_load(block) == "higher"


@pytest.mark.parametrize("language", ["en", "tr"])
def test_expanded_dispatch_and_localized_response(monkeypatch, language):
    monkeypatch.setattr(provider, "_require_policy", lambda: None)
    monkeypatch.setattr(ai_consent, "BINDINGS", {
        **ai_consent.BINDINGS, provider.WORKOUT_FEATURE: provider.WORKOUT_BINDING})
    monkeypatch.setattr(ai, "heavy_primary_route", lambda: provider.WORKOUT_ROUTE)
    monkeypatch.setattr(ai_launch, "select_operation_feature", lambda owner, legacy: provider.WORKOUT_FEATURE,
                        raising=False)
    raw = json.dumps({"language": language, "summary": ["training_intensity"], "changes": [],
                      "next_week_actions": ["compare_recorded_load"]})
    send = Mock(return_value=SimpleNamespace(text=raw, truncated=False, provider="bedrock"))
    monkeypatch.setattr(ai, "_heavy_complete", send)
    snapshot = {"recorded": {"training_intensity": 4}, "changes": {}, "workouts": {"sessions": [
        {"day": date, "exercises": [{"exercise": "Barbell Squat", "sets": [{"reps": 8, "weight_kg": weight}]}]}
        for date, weight in (("2026-12-01", 50.0), ("2026-12-08", 55.0))]}}
    authority = ai_consent.OperationAuthority(1, provider.WORKOUT_FEATURE, 1, provider.WORKOUT_VERSION)
    result = provider.review(1, language, snapshot, authority)
    assert send.call_args.kwargs["feature"] == provider.WORKOUT_FEATURE
    assert json.loads(send.call_args.args[0][0]["content"])["evidence"]["workouts"] == snapshot["workouts"]
    response = result["workout_evidence"]
    assert response["status"] == "comparable_sets" and response["load_direction"] == "higher"
    assert "ağırlık" in response["summary"] if language == "tr" else "more weight" in response["summary"]
    assert "Barbell Squat" not in json.dumps(result)
    assert set(contract.legacy_projection(dict(result, longitudinal={}))) == {
        "language", "summary", "changes", "next_week_actions",
    }
    monkeypatch.setattr(ai_launch, "select_operation_feature", lambda owner, legacy: legacy)
    send.reset_mock()
    with pytest.raises(ai_consent.ConsentDenied):
        provider.review(1, language, snapshot, authority)
    send.assert_not_called()


def test_empty_workout_records_never_create_a_missed_workout_or_training_action():
    raised = contract.suggested_actions({"recorded": {}, "workouts": {"sessions": []}})
    assert "compare_recorded_load" not in raised and "record_working_set" not in raised


@pytest.mark.parametrize(("sessions", "status"), [
    (None, None),
    ([], "no_records"),
    ([{"day": "2026-12-08", "exercises": []}], "limited"),
    ([{"day": "2026-12-08", "exercises": [
        {"exercise": "Barbell Squat", "sets": [{"reps": 8, "weight_kg": 55.0}]}]}], "limited"),
])
def test_workout_evidence_status_states_whether_records_contributed(sessions, status):
    """Clients show a "used your workouts" note from this, never from the grant."""
    snapshot = {"recorded": {"training_intensity": 4}, "changes": {}}
    if sessions is not None:
        snapshot["workouts"] = {"sessions": sessions}
    raw = json.dumps({"language": "en", "summary": ["training_intensity"], "changes": [],
                      "next_week_actions": ["recovery"]})
    result = contract.validate(raw, "en", snapshot)
    assert result.get("workout_evidence", {}).get("status") == status


@pytest.mark.parametrize(("stored", "switch", "last_event", "expected"), [
    ("legacy", True, "legacy", provider.FEATURE),
    ("expanded", True, "expanded", provider.WORKOUT_FEATURE),
    ("expanded", False, "expanded", provider.FEATURE),
    ("expanded", True, "legacy", provider.WORKOUT_FEATURE),
    ("revoked", True, "revoked", None),
    ("unknown", True, "unknown", None),
    (None, True, None, None),
])
def test_stored_selection_drives_weekly_payload(app, monkeypatch, stored, switch, last_event, expected):
    legacy_version = "d1-pd6-weekly-checkin-review-v1"
    grant = {"stored": {"legacy": legacy_version, "expanded": provider.WORKOUT_VERSION,
                        "unknown": "unknown"}.get(stored), "last_event": last_event}

    def select(owner, feature):
        assert (owner, feature) == (1, provider.FEATURE)
        if grant["stored"] not in {legacy_version, provider.WORKOUT_VERSION}:
            raise ai_consent.ConsentDenied()
        if switch and grant["stored"] == provider.WORKOUT_VERSION:
            return provider.WORKOUT_FEATURE
        return feature

    def capture(owner, feature, *_route):
        return ai_consent.OperationAuthority(owner, select(owner, feature), 1, grant["stored"])

    monkeypatch.setitem(app.config, provider.FLAG, True)
    monkeypatch.setattr(provider, "_require_policy", lambda: None)
    monkeypatch.setattr(ai_launch, "select_operation_feature", select, raising=False)
    monkeypatch.setattr(ai_launch, "admit_endpoint", Mock())
    monkeypatch.setattr(ai_consent, "authorize_operation", Mock())
    monkeypatch.setattr(ai_consent, "begin_selected_operation", capture, raising=False)
    monkeypatch.setattr(ai_consent, "BINDINGS", {
        **ai_consent.BINDINGS, provider.WORKOUT_FEATURE: provider.WORKOUT_BINDING})
    monkeypatch.setattr(ai, "heavy_primary_route", lambda: provider.WORKOUT_ROUTE)
    raw = json.dumps({"language": "en", "summary": ["training_intensity"], "changes": [],
                      "next_week_actions": ["recovery"]})
    send = Mock(return_value=SimpleNamespace(text=raw, truncated=False, provider="bedrock"))
    monkeypatch.setattr(ai, "_heavy_complete", send)

    intent = provider.capture_intent(1)
    if expected is None:
        with pytest.raises(ai_consent.ConsentDenied):
            provider.authorize(1, intent)
        send.assert_not_called()
        return

    authority = provider.authorize(1, intent)
    assert authority.feature == expected
    snapshot = {"recorded": {"training_intensity": 4}, "changes": {}}
    if provider.expanded(authority):
        snapshot["workouts"] = {"sessions": []}
    provider.review(1, "en", snapshot, authority)
    evidence = json.loads(send.call_args.args[0][0]["content"])["evidence"]
    assert ("workouts" in evidence) == (expected == provider.WORKOUT_FEATURE)

    grant["stored"] = None
    send.reset_mock()
    with pytest.raises(ai_consent.ConsentDenied):
        provider.authorize(1, intent)
    with pytest.raises(ai_consent.ConsentDenied):
        provider.review(1, "en", snapshot, authority)
    send.assert_not_called()
