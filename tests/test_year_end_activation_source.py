"""Release A source binding equals the pinned Coach capability descriptor.

Runs on the REAL source values (opt-in fixture), never on the closed baseline.
"""
from hashlib import sha256

from app.services import (
    ai_consent, ai_consent_disclosures, coach_capabilities as caps,
    coach_capability_candidates as C,
)
from app.services.coach_plan_tools import nutrition as coach_nutrition
from app.services.nutrition_plan_mutation import access as nutrition_access
from tests import year_end_activation_support as activation


def test_source_registries_equal_the_descriptor(year_end_coach_capabilities):
    b = C.activation_bindings()
    assert C.ACTIVATION_AUTHORIZED is True
    for version, policy in b["POLICIES"].items():
        assert ai_consent.POLICIES[version] == policy
        assert ai_consent.contract_digest(policy) == C.PINNED[version]["contract_digest"]
    for key, text in b["PUBLISHED_TEXTS"].items():
        assert ai_consent_disclosures.PUBLISHED_TEXTS[key] == text
        assert sha256(text.encode("utf-8")).hexdigest() == C.PINNED[key[0]][key[1]]
    for purpose, version in b["LAUNCH_VERSIONS"].items():
        assert ai_consent_disclosures.LAUNCH_VERSIONS[purpose] == version
    # FR-2 containment: the descriptor's capability versions are retired, not approved.
    assert dict(caps.APPROVED_VERSIONS) == {}
    assert caps.RETIRED_VERSIONS == frozenset().union(*b["APPROVED_VERSIONS"].values())
    assert caps.DIRECT_APPLY_VERSIONS == b["DIRECT_APPLY_VERSIONS"] == frozenset()
    assert caps.CONFIRM_ALL_PLAN_MUTATIONS is True
    assert coach_nutrition.APPROVED_NUTRITION_READ_DISCLOSURES == b["APPROVED_NUTRITION_READ_DISCLOSURES"]
    assert nutrition_access.APPROVED_COACH_EDIT_DISCLOSURES == b["APPROVED_COACH_EDIT_DISCLOSURES"]
    assert nutrition_access.NUTRITION_EDITS_ENABLED is b["NUTRITION_EDITS_ENABLED"] is True


def test_capability_purposes_never_open_a_dispatch(year_end_coach_capabilities):
    bound = {purpose for purpose, _ in ai_consent.BINDINGS.values()}
    assert not bound & caps.CAPABILITY_PURPOSES


def test_capabilities_are_neither_published_nor_grantable(year_end_coach_capabilities):
    # FR-2 containment: the six other purposes are unchanged; neither Coach
    # capability is offered or grantable on the real source.
    offered = {d["purpose"]: d["version"] for d in ai_consent_disclosures.available_disclosures()}
    assert not set(offered) & caps.CAPABILITY_PURPOSES
    assert set(offered) == {p for p, v in ai_consent_disclosures.LAUNCH_VERSIONS.items()
                            if p not in caps.CAPABILITY_PURPOSES}
    for version in (C.TRAINING_R3, C.NUTRITION_R2):
        assert caps.grant_open(ai_consent.POLICIES[version]) is False


def test_closed_baseline_differs_only_by_the_descriptor():
    # The isolation every other suite runs on is exactly the 286a74dd baseline.
    for key, closed in activation.CLOSED.items():
        source = activation.SOURCE[key]
        if key[1] in ("POLICIES", "PUBLISHED_TEXTS", "LAUNCH_VERSIONS"):
            extra = set(source) - set(closed)
            assert extra and not set(closed) - set(source)
            assert all((k if key[1] == "POLICIES" else
                        (k[0] if key[1] == "PUBLISHED_TEXTS" else source[k]))
                       in activation.CAPABILITY_VERSIONS for k in extra)
