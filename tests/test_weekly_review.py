"""Evidence semantics and strict provider output qualification."""
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from app.services.weekly_review import contract, evidence


def _row(weight=80, at=datetime(2026, 11, 24, 21), rating=None, answer=None, fatigue=3):
    return SimpleNamespace(weight=weight, created_at=at, yogunluk=4, fatigue=fatigue,
                           uyku_kalitesi=2, progressive_overload="kismen",
                           beslenme_uyumu=rating, nutrition_adherence_v2=answer)


@pytest.mark.parametrize(("prior", "latest", "expected"), [
    (_row(rating=2), _row(rating=4), {"scale": "numeric_1_5", "before": 2, "after": 4}),
    (_row(answer="partly"), _row(answer="yes"), {"scale": "ternary_v2", "before": "partly", "after": "yes"}),
    (_row(rating=3), _row(answer="yes"), None),
    (_row(answer="no"), _row(answer="not_applicable"), None),
    (_row(answer="not_applicable"), _row(answer="no"), None),
    (_row(rating=9), _row(rating=2), None),
])
def test_nutrition_comparison_does_not_coerce_scales(monkeypatch, prior, latest, expected):
    monkeypatch.setattr(evidence.queries, "recent_full_checkins", lambda *_: [prior])
    snapshot = evidence.load(1, 10, latest)
    assert snapshot["changes"].get("nutrition_adherence") == expected
    assert snapshot["recorded"]["progressive_overload"] == "partial"
    assert "weight_kg" not in snapshot["changes"]
    assert snapshot["analysis_day"] == "2026-11-25"


def test_non_weight_changes_use_same_day_but_weight_uses_earlier_istanbul_day(monkeypatch):
    current = _row(weight=80)
    previous = _row(weight=82, at=current.created_at - timedelta(seconds=0), fatigue=2)
    earlier = _row(weight=81.1, at=current.created_at - timedelta(seconds=1))
    monkeypatch.setattr(evidence.queries, "recent_full_checkins", lambda *_: [previous, earlier])
    snapshot = evidence.load(1, 10, current)
    assert snapshot["changes"] == {"weight_kg": {"delta": -1.1},
                                   "fatigue": {"before": 2, "after": 3}}


_EVIDENCE = {
    "recorded": {"fatigue": 4, "sleep_quality": 2,
                 "nutrition_adherence": {"scale": "ternary_v2", "value": "not_applicable"}},
    "changes": {"fatigue": {"before": 2, "after": 4}},
}
_SELECTION = {"language": "en", "summary": ["sleep_quality"], "changes": ["fatigue"],
              "next_week_actions": ["bedtime", "recovery"]}


def test_valid_selection_renders_only_recorded_facts_and_safe_actions():
    result = contract.validate(json.dumps(_SELECTION), "en", _EVIDENCE)
    assert result["summary"] == "Sleep quality: 2/5."
    assert result["changes"] == ["Fatigue: 2/5 → 4/5"]
    assert len(result["next_week_actions"]) == 2
    in_turkish = contract.validate(json.dumps(dict(_SELECTION, language="tr")), "tr", _EVIDENCE)
    assert in_turkish["summary"] == "Uyku kalitesi: 2/5."
    assert in_turkish["changes"] == ["Yorgunluk: 2/5 → 4/5"]


@pytest.mark.parametrize("override", [
    {"changes": ["weight_kg"]},
    {"changes": ["fatigue", "fatigue"]},
    {"changes": [{"metric": "fatigue", "observation": "Fabricated comparison"}]},
    {"summary": "Sleep improved because you restricted food."},
    {"summary": ["progressive_overload"]},
    {"next_week_actions": ["nutrition_routine"]},
    {"next_week_actions": []},
    {"next_week_actions": ["Prescribe an unsafe restriction"]},
    {"extra": True},
    {"language": "tr"},
])
def test_out_of_contract_content_cannot_become_a_completed_review(override):
    with pytest.raises(contract.InvalidReview):
        contract.validate(json.dumps(dict(_SELECTION, **override)), "en", _EVIDENCE)


def test_first_checkin_cannot_render_a_change():
    first = dict(_EVIDENCE, changes={})
    assert not contract.validate(json.dumps(dict(_SELECTION, changes=[])), "en", first)["changes"]
    with pytest.raises(contract.InvalidReview):
        contract.validate(json.dumps(_SELECTION), "en", first)


def test_longitudinal_trends_keep_all_six_metrics_and_separate_nutrition_scales():
    current = _row(answer="yes", weight=80, fatigue=2)
    prior = _row(rating=3, weight=81, fatigue=None,
                 at=current.created_at - timedelta(days=7))
    older = _row(rating=2, weight=82, fatigue=4,
                 at=current.created_at - timedelta(days=14))
    result = evidence.trends.build(current, [prior, older], evidence._METRICS)
    trends = result["trends"]
    assert set(trends) == {
        "training_intensity", "fatigue", "sleep_quality", "progressive_overload",
        "weight_kg", "nutrition_adherence",
    }
    assert trends["weight_kg"][0]["direction"] == "decreasing"
    assert [point["value"] for point in trends["fatigue"][0]["points"]] == [4, 2]
    assert [series["direction"] for series in trends["nutrition_adherence"]] == [
        "increasing", "insufficient",
    ]
    assert result["previous_check_in_day"] == "2026-11-18"


@pytest.mark.parametrize("language", ["en", "tr"])
def test_longitudinal_recommendation_is_keyed_to_recorded_evidence(language):
    current = _row(answer="no")
    snapshot = {
        "recorded": {"nutrition_adherence": {"scale": "ternary_v2", "value": "no"}},
        "changes": {},
        "longitudinal": evidence.trends.build(current, [], evidence._METRICS),
    }
    selection = json.dumps({"language": language, "summary": ["nutrition_adherence"],
                            "changes": [], "next_week_actions": ["plan_backup_meal"]})
    result = contract.validate(selection, language, snapshot)
    recommendation, = result["longitudinal"]["recommendations"]
    assert recommendation["metrics"] == ["nutrition_adherence"]
    assert recommendation["text"] == result["next_week_actions"][0]
    assert result["longitudinal"]["previous_check_in_day"] is None


def test_longitudinal_query_is_owner_scoped_and_excludes_old_sparse_and_future_rows(app, make_user):
    from app.extensions import db
    from app.models import WeeklyCheckIn

    owner = make_user("trend-owner")
    other = make_user("trend-other")
    anchor = datetime(2026, 11, 24, 21)

    def row(owner_id, at, intensity=3):
        check_in = WeeklyCheckIn(user_id=owner_id, weight=80, created_at=at, yogunluk=intensity)
        db.session.add(check_in)
        db.session.flush()
        return check_in

    oldest = row(owner.id, anchor - timedelta(weeks=12))
    row(owner.id, anchor - timedelta(weeks=12, seconds=1))
    row(other.id, anchor - timedelta(days=1))
    row(owner.id, anchor - timedelta(days=1), intensity=None)
    tied_before = row(owner.id, anchor)
    current = row(owner.id, anchor)
    row(owner.id, anchor)
    row(owner.id, anchor + timedelta(seconds=1))
    since = current.created_at - timedelta(weeks=evidence.queries.WINDOW_WEEKS)
    assert evidence.queries.recent_full_checkins(
        owner.id, current.id, current, since) == [tied_before, oldest]


# --- 101127 compatibility (WS-A) -------------------------------------------
# Build 101127 (frozen 57df5628) lib/features/weekly_check_in/data/
# weekly_check_in_evaluation_wire.dart: _hasKeys checks LENGTH and membership,
# so the evaluation must be exactly these four members, and next_week_actions
# items at most 180 characters.
LEGACY_EVALUATION_KEYS = {"language", "summary", "changes", "next_week_actions"}


def _stored(longitudinal=True):
    value = {"language": "en", "summary": "Sleep quality was recorded as 2 of 5.",
             "changes": [], "next_week_actions": ["Keep a consistent bedtime this week."]}
    if longitudinal:
        value["longitudinal"] = {"version": 1, "window_weeks": 12,
                                 "previous_check_in_day": "2026-11-17",
                                 "trends": {}, "recommendations": []}
    return SimpleNamespace(review_status="completed", review_updated_at=datetime(2026, 11, 25),
                           review_failure=None,
                           review_result={"version": contract.VERSION, "value": value})


@pytest.fixture
def stored_review(monkeypatch):
    from app.services.weekly_review import allowance, operations, provider

    row = _stored()
    monkeypatch.setattr(operations.queries, "full_checkin_by_id", lambda owner, check_in_id: row)
    monkeypatch.setattr(provider, "enabled", lambda: False)
    monkeypatch.setattr(allowance, "admission_for", lambda row: None)
    return operations


@pytest.mark.parametrize("version", [1, 2])
def test_101127_evaluation_keeps_exactly_the_legacy_members(stored_review, version):
    """Regression: V12-09 published longitudinal inside every evaluation."""
    body = stored_review.read(7, 11, version)
    assert set(body["evaluation"]) == LEGACY_EVALUATION_KEYS
    assert set(body) == {"contract_version", "check_in_id", "status", "evaluation"} | (
        {"allowance"} if version == 2 else set())


@pytest.mark.parametrize("version", [1, 2])
def test_v12_longitudinal_is_published_only_on_opt_in(stored_review, version):
    body = stored_review.read(7, 11, version, longitudinal=True)
    assert set(body["evaluation"]) == LEGACY_EVALUATION_KEYS | {"longitudinal"}
    assert body["evaluation"]["longitudinal"]["version"] == 1
    # The stored review is never rewritten by a projection.
    assert "longitudinal" in _stored().review_result["value"]


def test_every_action_text_fits_the_101127_item_bound():
    for english, turkish in contract._ACTIONS.values():
        assert 0 < len(english) <= 180 and 0 < len(turkish) <= 180


def _history(count):
    current = _row(answer="yes", weight=80, rating=None)
    prior = [_row(rating=None, answer=("no", "partly", "yes")[index % 3],
                  weight=80 + index * 0.4, fatigue=1 + index % 5,
                  at=current.created_at - timedelta(days=7 * (index + 1)))
             for index in range(count)]
    return current, prior


def test_full_window_provider_request_stays_inside_the_input_budget():
    """Regression: the provider got every trajectory point, so about four
    earlier check-ins pushed the weekly review past its input budget and the
    review was refused before dispatch (restored, no evaluation)."""
    from app.services import ai_input_budget
    from app.services.weekly_review import provider

    current, prior = _history(11)
    snapshot = {
        "analysis_day": "2026-11-24",
        "recorded": {"training_intensity": 4, "fatigue": 3, "sleep_quality": 2,
                     "progressive_overload": "partial", "weight_kg": 80.0,
                     "nutrition_adherence": {"scale": "ternary_v2", "value": "yes"}},
        "changes": {"weight_kg": {"before": 80.4, "after": 80.0, "delta": -0.4}},
        "longitudinal": evidence.trends.build(current, prior, evidence._METRICS),
    }
    payload = {
        "model": "bound-probe", "max_tokens": contract.MAX_OUTPUT_TOKENS,
        "system": contract.INSTRUCTIONS, "temperature": 0.0,
        "messages": [{"role": "user", "content": provider.request_message("tr", snapshot)}],
    }
    bound, images = ai_input_budget.input_upper_bound(payload)
    assert images == 0
    assert bound <= ai_input_budget.INPUT_BUDGETS["coach_weekly_review"] - 256
    sent = json.loads(payload["messages"][0]["content"])["evidence"]["longitudinal"]
    assert all("points" not in series
               for metric in sent["trends"].values() for series in metric)
    assert sent["trends"]["fatigue"][0]["count"] == 12
    # The stored/opted-in output is still rendered from the full evidence.
    selection = json.dumps({"language": "tr", "summary": ["sleep_quality"], "changes": [],
                            "next_week_actions": ["sleep_wind_down"]})
    result = contract.validate(selection, "tr", snapshot)
    assert len(result["longitudinal"]["trends"]["fatigue"][0]["points"]) == 12
