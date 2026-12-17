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
    assert evidence.queries.recent_full_checkins(owner.id, current.id, current) == [tied_before, oldest]
