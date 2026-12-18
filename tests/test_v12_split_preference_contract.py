"""V12-10 workout split preference: shared contract (pure + native request)."""
import json
from pathlib import Path

import pytest

from app.services.mobile_training_generation.contract import parse_native_request
from app.services.mobile_training_generation.errors import InvalidPlanRequest
from app.services.training_generation import capability, split_preference as split
from app.services.training_generation.preference_contract import (
    DAY_COUNTS,
    PreferenceContractError,
    parse_canonical_preferences,
)

BODY = {"gun_sayisi": 4, "ekipman": "spor_salonu", "odak": "tum_vucut", "sure": 45,
        "kardiyo_tipi": "yok", "kardiyo_gun": 0, "kardiyo_sure": 20,
        "kardiyo_yogunluk": "orta", "antrenman_tarzi": "genel", "odak_hedef": "genel",
        "injuries": ""}
#: Computed on main b713eee1 (pre-V1.2) for BODY: legacy identity must not move.
LEGACY_FINGERPRINT = "64364463d35d48a0029cb3f6285fe3a405098356774b0dc19b491823b54bf3dc"
LEGACY_SESSIONS_FINGERPRINT = "2f01567385e3b87d610979e7eba5b6af16eccb4fd46340fdad0eb3d695429723"

_CATALOG = {
    entry["exercise_id"]: (entry["primary_region"], entry["movement"])
    for entry in json.loads(Path(
        "app/services/training_assets/exercises.json").read_text())["exercises"]
}


def lookup(exercise_id):
    return _CATALOG.get(exercise_id)


def _ids(region, movement=None, n=1):
    found = [i for i, (r, m) in sorted(_CATALOG.items())
             if r == region and (movement is None or m == movement)]
    assert len(found) >= n, (region, movement)
    return found[:n]


# ── Native request identity (101127 compatibility) ───────────────────────

def test_legacy_body_keeps_its_exact_fingerprint_and_normalized_keys():
    request = parse_native_request(dict(BODY))
    assert request.fingerprint == LEGACY_FINGERPRINT
    assert "bolunme" not in request.normalized
    assert request.preferences.bolunme == "otomatik"
    assert parse_native_request(dict(BODY), sessions=True).fingerprint == LEGACY_SESSIONS_FINGERPRINT


def test_explicit_default_is_the_same_request():
    assert parse_native_request(dict(BODY, bolunme="otomatik")).fingerprint == LEGACY_FINGERPRINT


@pytest.mark.parametrize("value", sorted(split.SPLIT_VALUES - {"otomatik"}))
def test_a_fixed_split_is_a_different_request(value):
    body = dict(BODY, gun_sayisi=6 if value != split.FULL_BODY else 4, bolunme=value)
    request = parse_native_request(body)
    assert request.preferences.bolunme == value
    assert request.normalized["bolunme"] == value
    assert request.fingerprint != parse_native_request(
        dict(body, bolunme="otomatik")).fingerprint


@pytest.mark.parametrize("value", ["", "ppl", "push_pull", 3, None, True])
def test_unknown_split_token_is_refused(value):
    with pytest.raises(InvalidPlanRequest):
        parse_native_request(dict(BODY, bolunme=value))


def test_unknown_member_is_still_refused():
    with pytest.raises(InvalidPlanRequest):
        parse_native_request(dict(BODY, bolunme="otomatik", split="otomatik"))


def test_missing_required_member_is_still_refused():
    body = dict(BODY, bolunme="ust_alt")
    del body["sure"]
    with pytest.raises(InvalidPlanRequest):
        parse_native_request(body)


@pytest.mark.parametrize("value,days", [("itis_cekis_bacak", 4), ("itis_cekis", 3),
                                        ("ust_alt", 5), ("tum_vucut", 6), ("bolgesel", 3)])
def test_unexpressible_split_day_count_is_unsupported(value, days):
    with pytest.raises(PreferenceContractError) as error:
        parse_native_request(dict(BODY, gun_sayisi=days, bolunme=value))
    assert error.value.status == "unsupported"
    assert error.value.reason == "SPLIT_DAY_COUNT_UNSUPPORTED"


def test_web_parser_defaults_and_accepts_the_same_tokens():
    assert parse_canonical_preferences({}).bolunme == "otomatik"
    assert parse_canonical_preferences({"bolunme": " UST_ALT "}).bolunme == "ust_alt"
    with pytest.raises(PreferenceContractError):
        parse_canonical_preferences({"bolunme": "bro"})


def test_public_capability_projection_is_unchanged():
    """GET /training/preferences constraints stay byte-identical for 101127."""
    reasons = [c["reason"] for c in capability.public_capability_constraints()]
    assert "SPLIT_DAY_COUNT_UNSUPPORTED" not in reasons


# ── Day roles ─────────────────────────────────────────────────────────────

def test_every_split_day_count_has_a_complete_role_pattern():
    for value, counts in split.SPLIT_DAY_COUNTS.items():
        assert counts <= DAY_COUNTS
        for days in DAY_COUNTS:
            roles = split.day_roles(value, days)
            if value == split.AUTO or days not in counts:
                assert roles is None
            else:
                assert len(roles) == days and all(r in split.ROLE_LABELS_TR for r in roles)


def test_auto_never_constrains_any_day_count():
    """Callers outside DAY_COUNTS (legacy/internal paths) keep working."""
    for days in range(0, 8):
        assert split.supports("otomatik", days)


def test_patterns():
    assert split.day_roles("itis_cekis_bacak", 6) == ("push", "pull", "legs") * 2
    assert split.day_roles("ust_alt", 4) == ("upper", "lower") * 2
    assert split.day_roles("itis_cekis", 4) == ("push_with_legs", "pull_with_legs") * 2
    assert split.day_roles("bolgesel", 5) == ("chest", "back", "legs", "shoulders", "arms")


def test_prompt_directive_names_each_day_and_is_empty_for_auto():
    assert split.prompt_directive("otomatik", 4) == ""
    text = split.prompt_directive("itis_cekis_bacak", 3)
    assert "bolunme=itis_cekis_bacak" in text and "3. antrenman günü: Bacak" in text


# ── Plan validation against the real catalog ─────────────────────────────

def _ppl_week():
    push = _ids("chest", n=2) + _ids("shoulders", "vertical_push") + _ids("core")
    pull = _ids("back", n=2) + _ids("arms", "curl")
    legs = _ids("lower_body", "squat") + _ids("lower_body", "hinge") + _ids("calves")
    return [push, pull, legs]


def test_valid_ppl_week_passes():
    split.validate_split(_ppl_week(), "itis_cekis_bacak", lookup)


def test_auto_accepts_anything():
    split.validate_split([_ids("lower_body", "squat")] * 3, "otomatik", lookup)


def test_leg_exercise_on_push_day_is_a_role_mismatch():
    week = _ppl_week()
    week[0] = week[0] + _ids("lower_body", "squat")
    with pytest.raises(split.SplitViolation) as error:
        split.validate_split(week, "itis_cekis_bacak", lookup)
    assert (error.value.reason, error.value.day_index) == ("SPLIT_ROLE_MISMATCH", 0)


def test_curl_belongs_to_pull_not_push():
    week = _ppl_week()
    week[0] = week[0] + _ids("arms", "curl")
    with pytest.raises(split.SplitViolation):
        split.validate_split(week, "itis_cekis_bacak", lookup)


def test_two_way_push_pull_carries_the_legs():
    push = _ids("chest") + _ids("lower_body", "squat")
    pull = _ids("back") + _ids("lower_body", "hinge")
    split.validate_split([push, pull, push, pull], "itis_cekis", lookup)
    with pytest.raises(split.SplitViolation):
        split.validate_split([pull, push, push, pull], "itis_cekis", lookup)


def test_upper_lower():
    upper = _ids("chest") + _ids("back") + _ids("arms", "curl")
    lower = _ids("lower_body", "lunge") + _ids("calves")
    split.validate_split([upper, lower, upper, lower], "ust_alt", lookup)
    with pytest.raises(split.SplitViolation):
        split.validate_split([upper, upper, lower, lower], "ust_alt", lookup)


def test_full_body_day_needs_upper_and_lower():
    full = _ids("chest") + _ids("lower_body", "squat")
    split.validate_split([full] * 3, "tum_vucut", lookup)
    with pytest.raises(split.SplitViolation) as error:
        split.validate_split([full, _ids("chest") + _ids("back"), full], "tum_vucut", lookup)
    assert error.value.reason == "SPLIT_FULL_BODY_INCOMPLETE"


def test_regional_five_day():
    week = [_ids("chest", n=2), _ids("back", n=2), _ids("lower_body", "hinge", n=2),
            _ids("shoulders", "vertical_push", n=2), _ids("arms", n=2)]
    split.validate_split(week, "bolgesel", lookup)
    week[3] = week[3] + _ids("chest")
    with pytest.raises(split.SplitViolation):
        split.validate_split(week, "bolgesel", lookup)


def test_unknown_exercise_and_wrong_day_count_never_pass():
    with pytest.raises(split.SplitViolation) as error:
        split.validate_split([["ex_not_real"], [], []], "itis_cekis_bacak", lookup)
    assert error.value.reason == "SPLIT_EXERCISE_UNKNOWN"
    with pytest.raises(split.SplitViolation) as error:
        split.validate_split(_ppl_week() + [[]], "itis_cekis_bacak", lookup)
    assert error.value.reason == "SPLIT_DAY_COUNT_UNSUPPORTED"


def test_core_and_mobility_are_allowed_on_every_role_day():
    for role in split.ROLE_LABELS_TR:
        for region, movement in (("core", "core_dynamic"), ("mobility", "mobility")):
            assert split.role_allows(role, region, movement)


# ── PR #603 review P3: positive role evidence ────────────────────────────

def test_review_p3_three_core_only_days_never_pass_as_push_pull_legs():
    core_day = _ids("core", n=2)
    with pytest.raises(split.SplitViolation) as error:
        split.validate_split([core_day] * 3, "itis_cekis_bacak", lookup)
    assert (error.value.reason, error.value.day_index) == ("SPLIT_ROLE_UNSATISFIED", 0)


@pytest.mark.parametrize("value", ["itis_cekis_bacak", "itis_cekis", "ust_alt", "bolgesel", "tum_vucut"])
def test_neutral_only_or_empty_days_never_satisfy_any_fixed_role(value):
    days = sorted(split.SPLIT_DAY_COUNTS[value])[0]
    for filler in ([], _ids("core"), _ids("mobility", "mobility") + _ids("core")):
        with pytest.raises(split.SplitViolation) as error:
            split.validate_split([filler] * days, value, lookup)
        assert error.value.reason in {"SPLIT_ROLE_UNSATISFIED", "SPLIT_FULL_BODY_INCOMPLETE"}


def test_each_ppl_day_needs_its_own_role_work():
    push, pull, legs = _ppl_week()
    for index, day in enumerate((push, pull, legs)):
        week = [push, pull, legs]
        week[index] = [e for e in day if lookup(e)[0] == "core"] or _ids("core")
        with pytest.raises(split.SplitViolation) as error:
            split.validate_split(week, "itis_cekis_bacak", lookup)
        assert (error.value.reason, error.value.day_index) == ("SPLIT_ROLE_UNSATISFIED", index)


def test_core_may_accompany_a_satisfied_role():
    push, pull, legs = _ppl_week()
    split.validate_split([push + _ids("core"), pull + _ids("core"), legs + _ids("core")],
                         "itis_cekis_bacak", lookup)


def test_calves_or_lower_body_mobility_alone_are_not_a_leg_day():
    push, pull, _legs = _ppl_week()
    for legs in (_ids("calves"), _ids("lower_body", "mobility")):
        with pytest.raises(split.SplitViolation) as error:
            split.validate_split([push, pull, legs], "itis_cekis_bacak", lookup)
        assert (error.value.reason, error.value.day_index) == ("SPLIT_ROLE_UNSATISFIED", 2)


def test_two_way_push_pull_days_need_both_parts():
    push = _ids("chest") + _ids("lower_body", "squat")
    pull = _ids("back") + _ids("lower_body", "hinge")
    for bad_push in (_ids("chest"), _ids("lower_body", "squat")):
        with pytest.raises(split.SplitViolation) as error:
            split.validate_split([bad_push, pull, push, pull], "itis_cekis", lookup)
        assert (error.value.reason, error.value.day_index) == ("SPLIT_ROLE_UNSATISFIED", 0)
    for bad_pull in (_ids("back"), _ids("lower_body", "hinge")):
        with pytest.raises(split.SplitViolation) as error:
            split.validate_split([push, bad_pull, push, pull], "itis_cekis", lookup)
        assert (error.value.reason, error.value.day_index) == ("SPLIT_ROLE_UNSATISFIED", 1)


def test_regional_shoulders_arms_day_needs_both():
    week = [_ids("chest"), _ids("back"), _ids("lower_body", "squat"),
            _ids("shoulders", "vertical_push") + _ids("arms", "curl")]
    split.validate_split(week, "bolgesel", lookup)
    for partial in (_ids("shoulders", "vertical_push"), _ids("arms", "curl")):
        week[3] = partial
        with pytest.raises(split.SplitViolation) as error:
            split.validate_split(week, "bolgesel", lookup)
        assert (error.value.reason, error.value.day_index) == ("SPLIT_ROLE_UNSATISFIED", 3)


def test_auto_is_still_unconstrained_by_role_evidence():
    split.validate_split([_ids("core")] * 3, "otomatik", lookup)
    split.validate_split([[]] * 7, "otomatik", lookup)


# ── PR #603 re-review P3-2: calves are not the lower half of a full-body day ──

@pytest.mark.parametrize("upper", ["chest", "back", "shoulders", "arms"])
def test_review_p3_2_upper_plus_calves_is_not_a_full_body_day(upper):
    assert not split.role_satisfied(split.ROLE_FULL, [(upper, "horizontal_push"), ("calves", "calf_raise")])
    bad = _ids(upper) + _ids("calves")
    full = _ids("chest") + _ids("lower_body", "squat")
    with pytest.raises(split.SplitViolation) as error:
        split.validate_split([full, bad, full], "tum_vucut", lookup)
    assert (error.value.reason, error.value.day_index) == ("SPLIT_FULL_BODY_INCOMPLETE", 1)


@pytest.mark.parametrize("day", [
    [("chest", "horizontal_push"), ("calves", "calf_raise"), ("lower_body", "squat")],
    [("back", "horizontal_pull"), ("lower_body", "hinge")],
    [("full_body", "carry")],
    [("full_body", "carry"), ("calves", "calf_raise")],
])
def test_review_p3_2_real_full_body_days_still_pass(day):
    assert split.role_satisfied(split.ROLE_FULL, day)


def test_review_p3_2_calves_stay_allowed_on_full_body_and_leg_days():
    """Only the EVIDENCE rule moved: calves remain permitted accessory work."""
    for role in (split.ROLE_FULL, split.ROLE_LEGS, split.ROLE_LOWER,
                 split.ROLE_PUSH_LEGS, split.ROLE_PULL_LEGS):
        assert split.role_allows(role, "calves", "calf_raise")
    full = _ids("chest") + _ids("lower_body", "squat") + _ids("calves")
    split.validate_split([full] * 3, "tum_vucut", lookup)
    assert split.SPLIT_DAY_COUNTS["tum_vucut"] == frozenset({3, 4, 5})  # matrix unchanged
