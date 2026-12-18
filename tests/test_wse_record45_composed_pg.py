import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.extensions import db
from app.models import User
from app.services import ai, ai_consent, health_consent
from app.services.ai_allowances import execution
from app.services.mobile_pump_checks import analysis, profile_goal
from app.services.weekly_review import provider
from tests.test_pump_check_analysis import _image_bytes, _valid
from tests.test_v12_expanded_consent_pg import (
    _legacy_entry, _owner, _send, _switch, _upgrade_entry, candidate, case,
)
from tests.test_d1_four_purpose_registration_pg import _adult


def test_record45_real_authority_payload(candidate, case, monkeypatch):
    app, client, _ = candidate
    purpose, legacy, expanded, legacy_feature, expanded_feature = case
    headers = _adult(client)
    owner = _owner(app)
    app.config[provider.FLAG] = True
    with app.app_context():
        db.session.get(User, owner).goal = "kas kazanma"
        db.session.commit()
    image_send = Mock(return_value=json.dumps(_valid()))
    weekly_send = Mock(return_value=SimpleNamespace(provider="bedrock", truncated=False,
        text=json.dumps({"language": "en", "summary": ["training_intensity"], "changes": [],
                         "next_week_actions": ["recovery"]})))
    monkeypatch.setattr(ai, "_bedrock_validate_image", image_send)
    monkeypatch.setattr(ai, "_heavy_complete", weekly_send)

    def call(expected):
        with app.app_context(), health_consent.processing(owner):
            if legacy_feature == "vision":
                action = execution.prepare(owner, "pump_check", {"command": "fixture"}, key="fixture")
                assert action.authority.feature == expected
                with execution.scope(action):
                    goal = profile_goal.load(owner)
                    analysis.analyze_image(_image_bytes(), "image/jpeg", {"goal": goal}, language="en")
                assert ('"goal": "build_muscle"' in image_send.call_args.args[2]) == (expected == expanded_feature)
            else:
                authority = provider.authorize(owner, provider.capture_intent(owner))
                assert authority.feature == expected
                evidence = {"recorded": {"training_intensity": 4}, "changes": {}}
                if provider.expanded(authority):
                    evidence["workouts"] = {"sessions": []}
                provider.review(owner, "en", evidence, authority)
                wire = json.loads(weekly_send.call_args.args[0][0]["content"])["evidence"]
                assert ("workouts" in wire) == (expected == expanded_feature)

    _switch(monkeypatch, expanded)
    entry_legacy = _legacy_entry(client, headers, purpose)
    entry_expanded = _upgrade_entry(client, headers, purpose)
    _send(client, headers, entry_legacy, "affirmative_grant", "ws-e-first-l")
    call(legacy_feature)
    _send(client, headers, entry_expanded, "affirmative_grant", "ws-e-s")
    call(expanded_feature)
    _send(client, headers, entry_legacy, "affirmative_grant", "ws-e-second-l")
    call(expanded_feature)
    _switch(monkeypatch)
    call(legacy_feature)
    _send(client, headers, entry_legacy, "revoke", "ws-e-r")
    image_send.reset_mock()
    weekly_send.reset_mock()
    with pytest.raises(ai_consent.ConsentDenied):
        call(None)
    image_send.assert_not_called()
    weekly_send.assert_not_called()
