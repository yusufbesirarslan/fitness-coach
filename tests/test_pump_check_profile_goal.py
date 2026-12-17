import json
from unittest.mock import Mock

import pytest

from app.models import User
from app.services import ai, ai_consent, ai_launch, health_consent
from app.services.ai_allowances import execution
from app.services.mobile_pump_checks import analysis, profile_goal
from tests.test_mobile_pump_check_api import dependencies, headers, mobile_user  # noqa: F401
from tests.test_pump_check_analysis import _image_bytes, _valid


@pytest.fixture
def expanded(monkeypatch):
    feature = profile_goal.FEATURE
    monkeypatch.setattr(ai_consent, "BINDINGS", {**ai_consent.BINDINGS, feature: profile_goal.BINDING})
    monkeypatch.setattr(ai_launch, "select_operation_feature", lambda owner, legacy: feature,
                        raising=False)
    monkeypatch.setattr(health_consent, "current_generation", lambda: 1)
    monkeypatch.setattr(ai_consent, "authorize_operation", Mock())
    return ai_consent.OperationAuthority(12, feature, 1, profile_goal.VERSION)


@pytest.mark.parametrize("stored,expected", [("kas kazanma", "build_muscle"), (None, None)])
def test_goal_projection_only_reads_goal_for_owner(monkeypatch, expanded, stored, expected):
    session = Mock()
    session.query.return_value.filter.return_value.scalar.return_value = stored
    monkeypatch.setattr(profile_goal, "db", Mock(session=session))

    assert profile_goal.load(12) is None
    session.query.assert_not_called()
    with ai_consent.operation_scope(expanded):
        assert profile_goal.load(12) == expected
        with pytest.raises(ai_consent.ConsentDenied):
            profile_goal.load(13)
    assert session.query.call_args.args == (User.goal,)
    condition = session.query.return_value.filter.call_args.args[0]
    assert condition.left.name == "id" and condition.right.value == 12


def test_switch_off_and_unknown_version_refuse_before_read(monkeypatch, expanded):
    session = Mock()
    monkeypatch.setattr(profile_goal, "db", Mock(session=session))
    with ai_consent.operation_scope(ai_consent.OperationAuthority(12, expanded.feature, 1, "other")):
        with pytest.raises(ai_consent.ConsentDenied):
            profile_goal.load(12)
    monkeypatch.setattr(ai_launch, "select_operation_feature", lambda owner, legacy: legacy)
    with ai_consent.operation_scope(expanded):
        with pytest.raises(ai_consent.ConsentDenied):
            profile_goal.load(12)
    session.query.assert_not_called()


@pytest.mark.parametrize("language,name", [("en", "English"), ("tr", "Turkish")])
def test_provider_receives_closed_goal_only_under_expanded_grant(monkeypatch, expanded, language, name):
    send = Mock(return_value=json.dumps(_valid()))
    monkeypatch.setattr(ai, "_bedrock_validate_image", send)
    context = {"goal": "build_muscle", "target_weight": 90, "description": "first session"}
    analysis.analyze_image(_image_bytes(), "image/jpeg", context, language=language)
    assert "build_muscle" not in send.call_args.args[2]
    assert "feature" not in send.call_args.kwargs
    with ai_consent.operation_scope(expanded):
        analysis.analyze_image(_image_bytes(), "image/jpeg", context, language=language)
        prompt = send.call_args.args[2]
        assert name in prompt and '"goal": "build_muscle"' in prompt
        assert "target_weight" not in prompt
        assert send.call_args.kwargs["feature"] == expanded.feature
        for forbidden in ("Estimated body fat is 20%.", "Saved goal: build_muscle."):
            send.return_value = json.dumps(_valid(summary=forbidden))
            with pytest.raises(analysis.InvalidAnalysis):
                analysis.analyze_image(_image_bytes(), "image/jpeg", context, language=language)

@pytest.mark.parametrize(("stored", "switch", "last_event", "expected"), [
    ("legacy", True, "legacy", "vision"),
    ("expanded", True, "expanded", "vision_goal"),
    ("expanded", False, "expanded", "vision"),
    ("expanded", True, "legacy", "vision_goal"),
    ("revoked", True, "revoked", None),
    ("unknown", True, "unknown", None),
    (None, True, None, None),
])
def test_stored_selection_drives_pump_payload(
        app, monkeypatch, expanded, stored, switch, last_event, expected):
    legacy_version = "d1-closure02-pump-check-candidate"
    grant = {"stored": {"legacy": legacy_version, "expanded": expanded.version,
                        "unknown": "unknown"}.get(stored), "last_event": last_event}

    def select(owner, feature):
        assert (owner, feature) == (12, "vision")
        if grant["stored"] not in {legacy_version, expanded.version}:
            raise ai_consent.ConsentDenied()
        return expanded.feature if switch and grant["stored"] == expanded.version else feature

    def capture(owner, feature, *_route):
        return ai_consent.OperationAuthority(owner, select(owner, feature), 1, grant["stored"])

    monkeypatch.setattr(ai_launch, "select_operation_feature", select, raising=False)
    monkeypatch.setattr(ai_consent, "begin_selected_operation", capture, raising=False)
    for name in ("require_ready", "_check_owner", "_metric"):
        monkeypatch.setattr(execution, name, Mock())
    monkeypatch.setattr(execution, "enabled", lambda: True)
    monkeypatch.setattr(ai, "heavy_primary_route", lambda: ("bedrock", "fixture"))
    session = Mock()
    session.query.return_value.filter.return_value.scalar.return_value = "kas kazanma"
    monkeypatch.setattr(profile_goal, "db", Mock(session=session))
    send = Mock(return_value=json.dumps(_valid()))
    monkeypatch.setattr(ai, "_bedrock_validate_image", send)

    if expected is None:
        with pytest.raises(ai_consent.ConsentDenied):
            execution.prepare(12, "pump_check", {"command": "fixture"}, key="fixture")
        session.query.assert_not_called()
        send.assert_not_called()
        return

    action = execution.prepare(12, "pump_check", {"command": "fixture"}, key="fixture")
    assert action.authority.feature == expected
    with ai_consent.operation_scope(action.authority):
        goal = profile_goal.load(12)
        analysis.analyze_image(_image_bytes(), "image/jpeg", {"goal": goal}, language="en")
        if expected == expanded.feature:
            assert '"goal": "build_muscle"' in send.call_args.args[2]
            grant["stored"] = None
            send.reset_mock()
            with pytest.raises(ai_consent.ConsentDenied):
                analysis.analyze_image(_image_bytes(), "image/jpeg", {"goal": goal}, language="en")
    if expected == expanded.feature:
        assert goal == "build_muscle"
        session.query.assert_called_once_with(User.goal)
        send.assert_not_called()
    else:
        assert '"goal"' not in send.call_args.args[2]
        session.query.assert_not_called()


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_native_admission_uses_current_selected_feature(client, headers, dependencies, mobile_user,
                                                       monkeypatch):
    from app.blueprints import ai_consent as consent_blueprint
    from tests.test_mobile_pump_check_api import PATH, _command

    monkeypatch.setattr(consent_blueprint, "_CLOSED_ENDPOINTS",
                        {"mobile_api.create_pump_check"})
    selected = Mock(return_value=profile_goal.FEATURE)
    admitted = Mock()
    monkeypatch.setattr(ai_launch, "select_operation_feature", selected, raising=False)
    monkeypatch.setattr(ai_launch, "admit_endpoint", admitted)
    result = client.post(PATH, data=_command(), headers=headers)
    assert result.status_code == 201
    selected.assert_called_once_with(mobile_user.id, "vision")
    admitted.assert_called_once_with(mobile_user.id, profile_goal.FEATURE)
