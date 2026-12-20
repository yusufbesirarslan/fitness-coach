"""#630: one visible direction per comparison focus area, published on opt-in.

The comparison screen (spec #631 S31, layout A + E card) draws an arrow per
focus area: improved, declined or neutral. Build 101127 parses the analysis
with exactKeys, so the member only appears with ``?include_direction=1``.
All provider replies here are synthetic.
"""
import json
import logging

import pytest

from app.services.mobile_pump_check_comparisons import analysis, service
from app.services.mobile_pump_check_comparisons.analysis import (
    DIRECTION_FIELD,
    InvalidComparisonAnalysis,
    parse_analysis,
)

from tests.test_mobile_pump_check_comparison_api import (  # noqa: F401  (fixtures)
    PATH, _analysis, _command, auth_headers, dependencies, mobile_user, pair,
    synthetic_comparison_layer)

MODEL_TEXT = "SECRET-MODEL-TEXT"
CORE_KEYS = {
    "summary", "observed_changes", "stable_areas", "focus_areas",
    "limitations", "comparability_reasons", "next_check_guidance",
}


def _reply(comparability="comparable", **changes):
    value = {
        **_analysis(),
        "focus_areas": ["Shoulder outline.", "Upper back."],
        "comparability": comparability,
        DIRECTION_FIELD: ["improved", "neutral"],
    }
    value.update(changes)
    return json.dumps(value)


def test_directions_are_kept_in_focus_area_order():
    comparability, result = parse_analysis(_reply(), "sufficient")

    assert comparability == "comparable"
    assert result["focus_areas"] == ["Shoulder outline.", "Upper back."]
    assert result[DIRECTION_FIELD] == ["improved", "neutral"]


def test_a_reply_without_directions_keeps_the_v1_contract():
    raw = json.loads(_reply())
    del raw[DIRECTION_FIELD]

    _, result = parse_analysis(json.dumps(raw), "sufficient")

    assert set(result) == CORE_KEYS


def test_unknown_members_are_still_refused():
    with pytest.raises(InvalidComparisonAnalysis):
        parse_analysis(_reply(extra="x"), "sufficient")


def test_a_not_comparable_pair_shows_no_direction():
    _, result = parse_analysis(
        _reply("not_comparable", observed_changes=[], stable_areas=[],
               **{DIRECTION_FIELD: ["improved", "declined"]}),
        "sufficient")

    assert result[DIRECTION_FIELD] == ["neutral", "neutral"]


def test_limited_pairs_keep_the_model_directions():
    _, result = parse_analysis(
        _reply("limited", **{DIRECTION_FIELD: ["declined", "improved"]}),
        "limited")

    assert result[DIRECTION_FIELD] == ["declined", "improved"]


def test_empty_focus_areas_take_an_empty_direction_list():
    _, result = parse_analysis(
        _reply(focus_areas=[], **{DIRECTION_FIELD: []}), "sufficient")

    assert result["focus_areas"] == [] and result[DIRECTION_FIELD] == []


@pytest.mark.parametrize("directions, rule", [
    (["improved"], "directions do not match focus areas"),
    (["improved", "neutral", "declined"], "directions do not match focus areas"),
    (["improved", MODEL_TEXT], "direction is invalid"),
    (["improved", "Improved"], "direction is invalid"),
    (["improved", None], "direction is invalid"),
    ("improved", "directions are not a list"),
    ({"a": "improved"}, "directions are not a list"),
    (None, "directions are not a list"),
])
def test_unusable_directions_are_dropped_and_the_core_is_kept(
        directions, rule, caplog):
    with caplog.at_level(logging.WARNING, logger=analysis.__name__):
        comparability, result = parse_analysis(
            _reply(**{DIRECTION_FIELD: directions}), "sufficient")

    assert comparability == "comparable"
    assert set(result) == CORE_KEYS
    assert f"directions dropped rule={rule}" in caplog.text
    assert MODEL_TEXT not in caplog.text


def test_core_violation_still_fails_with_valid_directions():
    with pytest.raises(InvalidComparisonAnalysis):
        parse_analysis(_reply(summary="Your progress score is 8/10."), "sufficient")


def test_prompt_asks_for_one_direction_per_focus_area():
    prompt = analysis.build_prompt({"body_region": "upper_body"})

    assert "focus_area_directions" in prompt
    assert "exactly one value per focus_areas item, in the same order" in prompt
    for token in ("improved", "declined", "neutral"):
        assert token in prompt


# ── Wire: opt-in only ──────────────────────────────────────────────────────

@pytest.fixture
def directed(monkeypatch, dependencies):
    def analyze(*args, **kwargs):
        dependencies["bedrock"] += 1
        return "comparable", {
            **_analysis(),
            "focus_areas": ["Shoulder outline."],
            DIRECTION_FIELD: ["improved"],
        }

    monkeypatch.setattr(service, "analyze_images", analyze)
    return dependencies


@pytest.mark.usefixtures("synthetic_comparison_layer")
def test_default_responses_keep_the_101127_analysis_keys(
        client, auth_headers, pair, directed):
    created = client.post(PATH, json=_command(), headers=auth_headers)
    comparison = created.get_json()["pump_check_comparison"]
    fetched = client.get(f"{PATH}/{comparison['id']}", headers=auth_headers)

    assert created.status_code == 201
    assert set(comparison["analysis"]) == CORE_KEYS
    assert fetched.get_json()["pump_check_comparison"] == comparison


@pytest.mark.usefixtures("synthetic_comparison_layer")
def test_opt_in_publishes_directions_on_create_and_get(
        client, auth_headers, pair, directed):
    created = client.post(
        f"{PATH}?include_direction=1", json=_command(), headers=auth_headers)
    comparison = created.get_json()["pump_check_comparison"]
    fetched = client.get(
        f"{PATH}/{comparison['id']}?include_direction=1", headers=auth_headers)

    assert created.status_code == 201
    assert comparison["analysis"][DIRECTION_FIELD] == ["improved"]
    assert set(comparison["analysis"]) == CORE_KEYS | {DIRECTION_FIELD}
    assert fetched.get_json()["pump_check_comparison"] == comparison
    assert directed["bedrock"] == 1


@pytest.mark.usefixtures("synthetic_comparison_layer")
def test_opt_in_on_a_comparison_without_directions_is_null(
        client, auth_headers, pair, dependencies):
    created = client.post(PATH, json=_command(), headers=auth_headers)
    comparison_id = created.get_json()["pump_check_comparison"]["id"]

    fetched = client.get(
        f"{PATH}/{comparison_id}?include_direction=1", headers=auth_headers)

    assert fetched.status_code == 200
    assert fetched.get_json()["pump_check_comparison"]["analysis"][
        DIRECTION_FIELD] is None


@pytest.mark.usefixtures("synthetic_comparison_layer")
def test_opt_in_replay_does_not_run_a_second_analysis(
        client, auth_headers, pair, directed):
    first = client.post(PATH, json=_command(), headers=auth_headers)
    second = client.post(
        f"{PATH}?include_direction=1", json=_command(), headers=auth_headers)

    assert (first.status_code, second.status_code) == (201, 200)
    assert second.get_json()["pump_check_comparison"]["analysis"][
        DIRECTION_FIELD] == ["improved"]
    assert directed["bedrock"] == 1


@pytest.mark.parametrize("query", [
    "include_direction=0", "include_direction=true", "include_direction=",
    "include_direction=1&include_direction=1",
])
@pytest.mark.usefixtures("synthetic_comparison_layer")
def test_a_malformed_opt_in_is_refused_before_any_work(
        client, auth_headers, pair, directed, query):
    created = client.post(f"{PATH}?{query}", json=_command(), headers=auth_headers)

    assert created.status_code == 400
    assert created.get_json()["error"]["code"] == "INVALID_PUMP_CHECK_COMPARISON"
    assert directed == {"s3": 0, "bedrock": 0}

    made = client.post(PATH, json=_command(), headers=auth_headers)
    comparison_id = made.get_json()["pump_check_comparison"]["id"]
    fetched = client.get(f"{PATH}/{comparison_id}?{query}", headers=auth_headers)
    assert fetched.status_code == 400


def test_a_pending_or_failed_comparison_has_no_analysis_to_extend():
    from types import SimpleNamespace
    check = SimpleNamespace(public_id="pc", captured_at=None)
    row = SimpleNamespace(
        public_id="c", baseline_pump_check=check, current_pump_check=check,
        status="failed", comparability=None, analysis=None,
        analysis_version=None, created_at=None)
    assert service.serialize_comparison(row, include_direction=True)["analysis"] is None
