import json
from unittest.mock import Mock

import pytest

from app.models import User
from app.services import ai, ai_consent, ai_launch, health_consent
from app.services.mobile_pump_checks import analysis, profile_goal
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
