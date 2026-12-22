"""V12-08 Pump Check comparison consent foundation (WS-A W8-1, W8-2 registry
side, W8-9), per WS-C 41_ as amended by 42_ (FD-4) with the 47_ pins.

The purpose is registered, never launched: nothing is offered, grantable or
admitted until the founder's FD-1 decision adds it to ``LAUNCH_VERSIONS`` and
opens the native mapping. The route gate and dispatch are WS-E #609.
"""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from app.blueprints import ai_consent as routes
from app.services import ai_consent as consent, ai_consent_disclosures as copy, ai_launch

VERSION, PURPOSE, FEATURE = "v12-pump-check-comparison-v1", "pump_check.comparison", "vision_comparison"
ANALYSIS = "d1-closure02-pump-check-candidate"
# 47_ "W8-1 pins": the 42_texts files (41_ draft amended under FD-4).
PINS = {"en": "f69c69eb4eba946c10fc330a21579d6933e11a8656787fee113571d3228dd9cc",
        "tr": "d51c4771540bf7af79cc9cff22562622bd3d134e9a60bb2796b494aaf887bb7d"}
CATEGORIES = ("fitness_image", "fitness_context", "personal_free_text", "fitness_preferences")
ROUTE = ("bedrock", "eu.anthropic.claude-sonnet-5-5")
RECORD_TEXTS = Path.home() / "outputs/axisai-wsc-fd6-pass2-final-clearance-20261210/42_texts"


def _record(version):
    policy = consent.POLICIES[version]
    return {"version": version, "locale": "en", "text_digest": dict(policy.texts)["en"],
            "contract_digest": consent.contract_digest(policy), "action": "affirmative_grant",
            "state": "granted", "granted_at": (datetime.utcnow() - timedelta(minutes=5)).isoformat(),
            "revoked_at": None}


def _authorizes(record, feature):
    state = {"generation": 1, "grants": {consent.POLICIES[record["version"]].purpose: record}}
    try:
        consent._authorize(state, consent.BINDINGS[feature], *ROUTE)
        return True
    except consent.ConsentDenied as error:
        return error.code


# ── W8-1 registration ───────────────────────────────────────────────────────

def test_the_disclosure_is_the_pinned_text_and_contract():
    policy = consent.POLICIES[VERSION]
    assert (policy.version, policy.purpose, policy.categories) == (VERSION, PURPOSE, CATEGORIES)
    assert dict(policy.texts) == PINS
    for locale, digest in PINS.items():
        body = copy.PUBLISHED_TEXTS[(VERSION, locale)]
        assert sha256(body.encode("utf-8")).hexdigest() == digest
    assert copy.localized_texts(policy) is not None
    # Same recipients as Pump Check analysis; no external scope, no nested helper.
    assert policy.recipients == consent.POLICIES[ANALYSIS].recipients
    assert policy.external_scopes == () and policy.nested_features == ()


@pytest.mark.skipif(not RECORD_TEXTS.is_dir(), reason="WS-C record files are local evidence")
def test_the_published_bytes_equal_the_ws_c_record_files():
    for locale in PINS:
        raw = (RECORD_TEXTS / f"{VERSION}.{locale}.txt").read_bytes()
        assert raw.decode("utf-8") == copy.PUBLISHED_TEXTS[(VERSION, locale)]


def test_the_binding_is_its_own_purpose_and_a_native_operation():
    assert consent.BINDINGS[FEATURE] == (PURPOSE, CATEGORIES)
    assert FEATURE in consent.NATIVE_OPERATION_FEATURES
    assert VERSION not in consent.EXPANSIONS           # a separate purpose, not an expansion
    assert consent.admitted_version(VERSION) == VERSION


def test_it_is_launched_offered_and_routed_only_through_its_own_purpose():
    # V12-08 FD-1 (staging qualification): launched as a separate purpose.
    assert copy.LAUNCH_VERSIONS[PURPOSE] == VERSION
    assert PURPOSE in {d["purpose"] for d in copy.available_disclosures()}
    assert consent._offered_policy(PURPOSE) is not None
    # The route stays behind the D1 gate and admits only the comparison feature.
    assert "mobile_api.create_pump_check_comparison" in routes._CLOSED_ENDPOINTS
    assert ai_launch.NATIVE_ENDPOINTS["mobile_api.create_pump_check_comparison"] == FEATURE


def test_the_analysis_disclosure_is_not_re_versioned():
    assert copy.LAUNCH_VERSIONS["pump_check.analysis"] == ANALYSIS
    assert consent.BINDINGS["vision"][0] == "pump_check.analysis"


# ── W8-2 (registry side): each grant opens only its own binding ─────────────

def test_an_analysis_grant_alone_never_authorizes_a_comparison():
    assert _authorizes(_record(ANALYSIS), FEATURE) == "AI_CONSENT_REQUIRED"


def test_a_comparison_grant_never_authorizes_analysis():
    assert _authorizes(_record(VERSION), "vision") == "AI_CONSENT_REQUIRED"
    assert _authorizes(_record(VERSION), "vision_goal") == "AI_CONSENT_REQUIRED"


def test_a_comparison_grant_matches_exactly_its_binding():
    """Only once FD-1 launches the purpose can such a grant exist; the binding
    already matches its contract so activation needs no registry change."""
    assert _authorizes(_record(VERSION), FEATURE) is True


# ── W8-9 grouping and 101127 ────────────────────────────────────────────────

def test_grouped_after_analysis_in_visual_progress():
    groups = dict(copy.DISCLOSURE_GROUPS)
    assert groups["visual_progress"] == ("pump_check.analysis", PURPOSE)


def test_the_group_projection_shows_it_once_offered():
    offered = copy.available_disclosures()
    visual = [g for g in copy.disclosure_groups(offered) if g["id"] == "visual_progress"]
    assert visual and visual[0]["purposes"][-1] == PURPOSE
    assert all(g["id"] != "other" for g in copy.disclosure_groups(offered))
    without = [d for d in offered if d["purpose"] != PURPOSE]
    assert PURPOSE not in {p for g in copy.disclosure_groups(without) for p in g["purposes"]}
