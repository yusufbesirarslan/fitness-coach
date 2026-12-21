"""V1.2 coaching_feedback must never fail the core Pump Check analysis.

Staging 2026-12-19 (#623): every Pump Check returned 503
PUMP_CHECK_ANALYSIS_INVALID although the provider answered in full, and the
log named no rule. coaching_feedback is requested on every analysis but only
published on opt-in, so an empty or policy-blocked coaching list must be
dropped, not turn the whole result into a failure. All replies are synthetic.
"""
import json
import logging

import pytest

from app.services.mobile_pump_checks import analysis, service
from app.services.mobile_pump_checks.analysis import InvalidAnalysis, parse_analysis

from tests.test_mobile_pump_check_api import (  # noqa: F401  (fixtures)
    PATH, _command, dependencies, headers, mobile_user)

MODEL_TEXT = "SECRET-MODEL-TEXT"


def _core(**changes):
    value = {
        "summary": "There is no person in this photo, only a stone statue.",
        "observations": [], "strengths": [], "focus_areas": [], "limitations": [],
        "next_check_guidance": "Take a photo of your own upper body in good light.",
        "quality": "insufficient",
    }
    value.update(changes)
    return value


@pytest.mark.parametrize("coaching", [
    [],
    ["Eat enough protein after training to support muscle growth."],
    ["Pair your gym sessions with a modest calorie deficit."],
    ["One.", "Two.", "Three."],
    {"tip": "Stand closer to the camera."},
    42,
    None,
])
def test_unusable_coaching_is_dropped_and_core_is_kept(coaching, caplog):
    with caplog.at_level(logging.WARNING, logger=analysis.__name__):
        result = parse_analysis(json.dumps({**_core(), "coaching_feedback": coaching}),
                                allow_coaching=True)
    assert result == _core()
    # An empty list is a legal "no coaching"; anything else unusable is logged.
    assert ("coaching dropped rule=" in caplog.text) == (coaching != [])
    assert "protein" not in caplog.text and "deficit" not in caplog.text


@pytest.mark.parametrize("coaching, rule", [
    ({"tip": "Stand closer."}, "coaching feedback is not a list"),
    (None, "coaching feedback is not a list"),
    (["One.", "Two.", "Three."], "coaching feedback has too many items"),
])
def test_drop_log_names_the_shape_rule_that_failed(coaching, rule, caplog):
    # Staging 2026-12-20 logged one message for both shape rules; the log must
    # now say which one fired, still without any model text.
    with caplog.at_level(logging.WARNING, logger=analysis.__name__):
        parse_analysis(json.dumps({**_core(), "coaching_feedback": coaching}),
                       allow_coaching=True)
    assert f"coaching dropped rule={rule}" in caplog.text
    assert "Stand closer" not in caplog.text


def test_single_string_coaching_is_kept_as_one_item(caplog):
    tip = "Stand two steps from the camera with your upper body centred."
    with caplog.at_level(logging.WARNING, logger=analysis.__name__):
        result = parse_analysis(json.dumps({**_core(), "coaching_feedback": tip}),
                                allow_coaching=True)
    assert result["coaching_feedback"] == [tip]
    assert "coaching dropped" not in caplog.text


@pytest.mark.parametrize("coaching", ["", "   "])
def test_blank_string_coaching_means_no_coaching(coaching, caplog):
    with caplog.at_level(logging.WARNING, logger=analysis.__name__):
        result = parse_analysis(json.dumps({**_core(), "coaching_feedback": coaching}),
                                allow_coaching=True)
    assert result == _core()
    assert "coaching dropped" not in caplog.text


@pytest.mark.parametrize("coaching", [
    "Eat enough protein after training to support muscle growth.",
    "x" * 241,
])
def test_single_string_coaching_gets_the_item_checks(coaching, caplog):
    with caplog.at_level(logging.WARNING, logger=analysis.__name__):
        result = parse_analysis(json.dumps({**_core(), "coaching_feedback": coaching}),
                                allow_coaching=True)
    assert result == _core()
    assert "coaching dropped rule=" in caplog.text


def test_prompt_asks_for_coaching_as_a_list():
    prompt = analysis.build_prompt({"body_region": "upper_body"})
    assert "coaching_feedback: a JSON list of one or two strings" in prompt
    assert "never a single string" in prompt


def test_usable_coaching_is_kept():
    tip = ["Stand two steps from the camera with your upper body centred."]
    result = parse_analysis(json.dumps({**_core(), "coaching_feedback": tip}),
                            allow_coaching=True)
    assert result["coaching_feedback"] == tip


def test_core_violation_still_fails_and_names_only_field_and_rule():
    raw = json.dumps(_core(summary=f"This looks like a statue {MODEL_TEXT}."))
    with pytest.raises(InvalidAnalysis) as caught:
        parse_analysis(raw, allow_coaching=True)
    assert caught.value.field == "summary"
    assert str(caught.value) == "analysis text violates safety policy"


def test_coaching_is_still_refused_without_allow_coaching():
    with pytest.raises(InvalidAnalysis):
        parse_analysis(json.dumps({**_core(), "coaching_feedback": []}))


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_empty_coaching_from_the_provider_creates_the_pump_check(
        client, headers, dependencies, monkeypatch):
    real = analysis.analyze_image

    def provider(*args, **kwargs):
        return json.dumps({**_core(), "coaching_feedback": []})

    monkeypatch.setattr(service, "analyze_image",
                        lambda *a, **k: real(*a, provider=provider, **k))
    response = client.post(PATH, data=_command(), headers=headers)
    assert response.status_code == 201
    check = response.get_json()["pump_check"]
    assert check["analysis"]["quality"] == "insufficient"
    assert "personalized_analysis" not in check


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_invalid_core_logs_field_and_rule_without_model_text(
        client, headers, dependencies, monkeypatch, caplog):
    real = analysis.analyze_image

    def provider(*args, **kwargs):
        return json.dumps(_core(summary=f"It shows a statue {MODEL_TEXT}."))

    monkeypatch.setattr(service, "analyze_image",
                        lambda *a, **k: real(*a, provider=provider, **k))
    with caplog.at_level(logging.WARNING):
        response = client.post(PATH, data=_command(), headers=headers)
    assert response.status_code == 503
    assert response.get_json()["error"]["code"] == "PUMP_CHECK_ANALYSIS_INVALID"
    assert ("event=analysis_invalid field=summary "
            "rule=analysis text violates safety policy") in caplog.text
    assert MODEL_TEXT not in caplog.text
