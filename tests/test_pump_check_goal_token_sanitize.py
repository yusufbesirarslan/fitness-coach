"""A stored goal token copied into the Pump Check reply is removed, not fatal.

Staging 12-20 (71a84c37): with the expanded goal grant, one `lose_weight` /
`build_muscle` anywhere in the provider reply failed the WHOLE analysis.
Now a list item carrying one is dropped, a one-sentence field gets a neutral
"your goal", every other check still runs, and only fixed rule/field names
are logged.
"""
import json
import logging
from unittest.mock import Mock

import pytest

from app.services import ai, ai_consent
from app.services.mobile_pump_checks import analysis
from tests.test_pump_check_analysis import _image_bytes, _valid
from tests.test_pump_check_profile_goal import expanded  # noqa: F401

CONTEXT = {"goal": "build_muscle", "description": "first session"}
SECRET = "Model sentence that must never be logged"


def _run(monkeypatch, reply, *, language="en", grant=None):
    send = Mock(return_value=json.dumps(reply))
    monkeypatch.setattr(ai, "_bedrock_validate_image", send)
    if grant is None:
        return analysis.analyze_image(_image_bytes(), "image/jpeg", CONTEXT, language=language)
    with ai_consent.operation_scope(grant):
        return analysis.analyze_image(_image_bytes(), "image/jpeg", CONTEXT, language=language)


def _goal_logs(caplog):
    return [r.getMessage() for r in caplog.records if "goal token removed" in r.getMessage()]


def test_coaching_item_with_token_is_dropped_and_the_rest_kept(monkeypatch, expanded, caplog):
    caplog.set_level(logging.WARNING)
    reply = _valid(coaching_feedback=[
        f"{SECRET}: train for build_muscle twice a week.",
        "Keep the same angle for the next photo."])
    result = _run(monkeypatch, reply, grant=expanded)
    assert result["coaching_feedback"] == ["Keep the same angle for the next photo."]
    assert result["summary"] == _valid()["summary"]
    assert result["context_used"] == ["goal"]
    logs = _goal_logs(caplog)
    assert logs == ["[PUMP CHECK] goal token removed rule=stored goal token "
                    "field=coaching_feedback action=item_dropped"]
    assert not any(SECRET in r.getMessage() for r in caplog.records)


def test_coaching_left_empty_is_removed_like_absent_coaching(monkeypatch, expanded):
    reply = _valid(coaching_feedback=["LOSE_WEIGHT plan: add a back photo."])
    result = _run(monkeypatch, reply, grant=expanded)
    assert analysis.COACHING_FIELD not in result
    assert result["observations"] == _valid()["observations"]


@pytest.mark.parametrize("field", ["observations", "strengths", "focus_areas", "limitations"])
def test_list_item_with_token_is_dropped(monkeypatch, expanded, field):
    reply = _valid(**{field: ["Shoulder outline for lose_weight.", "Upper back is visible."]})
    result = _run(monkeypatch, reply, grant=expanded)
    assert result[field] == ["Upper back is visible."]


@pytest.mark.parametrize("language,neutral", [("en", "your goal"), ("tr", "hedefin")])
@pytest.mark.parametrize("field", ["summary", "next_check_guidance"])
def test_sentence_field_token_is_replaced_case_insensitively(
        monkeypatch, expanded, caplog, language, neutral, field):
    caplog.set_level(logging.WARNING)
    reply = _valid(**{field: "Keep this framing for Build_Muscle tracking."})
    result = _run(monkeypatch, reply, language=language, grant=expanded)
    assert result[field] == f"Keep this framing for {neutral} tracking."
    assert _goal_logs(caplog) == [
        f"[PUMP CHECK] goal token removed rule=stored goal token field={field} action=replaced"]


def test_every_other_check_still_runs_after_sanitizing(monkeypatch, expanded):
    reply = _valid(summary="Estimated body fat is 20% for build_muscle.")
    with pytest.raises(analysis.InvalidAnalysis):
        _run(monkeypatch, reply, grant=expanded)


def test_token_outside_text_fields_still_fails_the_contract(monkeypatch, expanded, caplog):
    caplog.set_level(logging.WARNING)
    reply = {**_valid(), "goal": "build_muscle"}
    with pytest.raises(analysis.InvalidAnalysis, match="fields do not match"):
        _run(monkeypatch, reply, grant=expanded)
    assert _goal_logs(caplog)[-1].endswith("field=other action=none")


def test_reply_without_token_is_passed_through_unchanged():
    raw = json.dumps(_valid())
    assert analysis.strip_goal_tokens(raw, ("lose_weight", "build_muscle")) is raw
    for bad in ("not json lose_weight", '["lose_weight"]', None, "x" * 12_001 + "lose_weight"):
        assert analysis.strip_goal_tokens(bad, ("lose_weight",)) is bad


def test_legacy_operation_never_sanitizes(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    reply = _valid(coaching_feedback=["Train for build_muscle twice a week."])
    result = _run(monkeypatch, reply)
    assert result["coaching_feedback"] == ["Train for build_muscle twice a week."]
    assert _goal_logs(caplog) == []
