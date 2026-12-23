"""Final authority binding S7: exact B-1/B-2 candidate content, INERT.

Founder #547 c7271303104 F2 (``EXACT_COACH_CONTENT=APPROVED_DRAFT_ONLY``):
the exact candidate bytes/contracts are prepared and tested with synthetic
authority seams only; production/default grant and version admission, new
saved-plan READ/WRITE authority, mutation flags and Nutrition edit activation
stay closed. These tests pin both halves: the content is exact (hashes and
``ai_consent.contract_digest`` reproduced from the actual package method,
fail closed on mismatch) and nothing effective changed (the five core D1
contracts are byte-identical, every effective registry is empty/False, no
runtime module imports the candidates).
"""
import ast
import json
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType

import pytest

from app.services import ai_consent, ai_consent_disclosures, coach_capabilities as caps
from app.services import coach_capability_candidates as C
from app.services.coach_plan_tools import nutrition as coach_nutrition
from app.services.nutrition_plan_mutation import access as nutrition_access

ROOT = Path(__file__).resolve().parents[1]

#: The five core D1 contracts as accepted (#547 c7255836571): contract digests.
CORE_FIVE = {
    "d1-closure01-training-candidate": "training.plan",
    "d1-closure02-coach-candidate-r2": "coach.conversation",
    "d1-closure02-nutrition-plan-candidate": "nutrition.plan",
    "d1-closure02-pump-check-candidate": "pump_check.analysis",
    "d1-closure02-qr-menu-candidate": "qr_menu.analysis",
}
CORE_TEXT_SHA = {
    ("d1-closure01-training-candidate", "en"): "467fc1fb54fca648cec3e737ad7a78fc969f4f74ae0ef735b223d018ab130054",
    ("d1-closure01-training-candidate", "tr"): "062ae5123955dae849ef48f91aa60387443bb53e14e94b2a1eb53808ecd82b80",
    ("d1-closure02-coach-candidate-r2", "en"): "4666f7fc249f0916ed9f861f7114193407fa2f394cec1556209fdadeb04650e7",
    ("d1-closure02-coach-candidate-r2", "tr"): "1c93b22650a21c80e6b28a87eec41492cef9dfd307c6312bf387f58db85b9b9b",
    ("d1-closure02-nutrition-plan-candidate", "en"): "6b51fe2dd8177ec2369aed2131da057850aad159b1b0e05a06c5bf2794017b75",
    ("d1-closure02-nutrition-plan-candidate", "tr"): "0c1f84a3ecac79382d81dc223327f9fc5e01687585db8a1d1df2e0974b2e6bb8",
    ("d1-closure02-pump-check-candidate", "en"): "816f7a3af11fa48edebcac266278e821963bad59670510f503aebd1e5a4b9089",
    ("d1-closure02-pump-check-candidate", "tr"): "c67fbdfac82ba21fd57cf1b000ff46bac79e0668c6c3119d446cd4cb21bb0637",
    ("d1-closure02-qr-menu-candidate", "en"): "c143131cb0ac8ef8e82d795dff3b50d3260a7c646959f3d0ca57bd818c6d589c",
    ("d1-closure02-qr-menu-candidate", "tr"): "fd2f0d2eb34a3d328aa4a12091b9e7b2f917a9d74657ab3ee28bcf9100e5a74f",
}


# ── exact content (F2 pins, actual package method) ─────────────────────────


@pytest.mark.parametrize("version, en, tr, digest", [
    (C.TRAINING_R3, "f261be13d69e676dee74904f06c2b9edae458613e777bebe7a4cdd7f094c2f06",
     "b3d478a9391d84bda43173bf1ea61e98f4f5b6d7622059b4b71daf5b7d82fe90",
     "9c348a858ddd90b5a90ae8ec52368b330c694979d8f62fb5d09a495c92793f0a"),
    (C.NUTRITION_R2, "87b73a705d367b53bfd41619b95fd49397a1a3fe6bf7824d4c6ced9e0b2cd9a8",
     "cc876cce0a7bc15c610babf2a86fbe30d34b010456263f02462d6b0984caee19",
     "4c156b431077dd006a8c5f04c31d70163476c9123253048f6c18e7cc93941436"),
])
def test_candidate_bytes_and_contract_digest_reproduce_the_founder_pins(version, en, tr, digest):
    assert sha256(C.text_bytes(version, "en")).hexdigest() == en
    assert sha256(C.text_bytes(version, "tr")).hexdigest() == tr
    policy, texts = C.verified(version)
    assert ai_consent.contract_digest(policy) == digest
    # Recompute the digest independently of the module (canonical asdict JSON).
    from dataclasses import asdict
    encoded = json.dumps(asdict(policy), sort_keys=True, separators=(",", ":")).encode()
    assert sha256(encoded).hexdigest() == digest
    assert texts["en"].encode("utf-8") == C.text_bytes(version, "en")    # no normalization
    assert policy.external_scopes == () and policy.nested_features == ()
    assert policy.recipients == ai_consent.POLICIES[C.COACH_CONVERSATION].recipients


def test_candidate_contracts_are_the_separate_capability_purposes():
    training, _ = C.verified(C.TRAINING_R3)
    nutrition, _ = C.verified(C.NUTRITION_R2)
    assert (training.purpose, training.categories) == (
        "coach.training_plan_edit", ("training_plan_content", "tool_results"))
    assert (nutrition.purpose, nutrition.categories) == (
        "coach.nutrition_plan_access", ("nutrition_plan_content", "food_descriptions",
                                        "nutrition_targets", "food_preferences", "tool_results"))
    assert C.PINNED[C.TRAINING_R3]["direct_apply_low_impact"] is False   # confirm-all


def test_r3_training_text_says_every_change_is_confirmed_and_never_direct_apply():
    en = C.text_bytes(C.TRAINING_R3, "en").decode()
    assert "including a change of a single set" in en
    assert "saves it only after you confirm" in en
    assert "immediately" not in en.lower()


def test_a_changed_byte_fails_closed(monkeypatch):
    original = C.text_bytes
    monkeypatch.setattr(C, "text_bytes", lambda v, l: original(v, l) + (b" " if l == "tr" else b""))
    for version in C.PINNED:
        with pytest.raises(C.CandidateMismatch, match=f"{version} tr text hash"):
            C.verified(version)
    with pytest.raises(C.CandidateMismatch):
        C.activation_bindings()


def test_a_changed_contract_field_fails_closed(monkeypatch):
    coach = ai_consent.POLICIES[C.COACH_CONVERSATION]
    narrowed = MappingProxyType({**ai_consent.POLICIES, C.COACH_CONVERSATION: ai_consent.Disclosure(
        **{**coach.__dict__, "recipients": coach.recipients[:1]})})
    monkeypatch.setattr(ai_consent, "POLICIES", narrowed)
    with pytest.raises(C.CandidateMismatch, match="contract digest"):
        C.verified(C.TRAINING_R3)


# ── inert: nothing effective changed ───────────────────────────────────────


def test_activation_is_not_authorized_and_every_effective_registry_is_closed():
    assert C.ACTIVATION_AUTHORIZED is False
    for version in C.PINNED:
        assert version not in ai_consent.POLICIES
        assert all(key[0] != version for key in ai_consent_disclosures.PUBLISHED_TEXTS)
        assert version not in ai_consent_disclosures.LAUNCH_VERSIONS.values()
    assert dict(caps.APPROVED_VERSIONS) == {}
    assert caps.DIRECT_APPLY_VERSIONS == frozenset()
    assert caps.CONFIRM_ALL_PLAN_MUTATIONS is True
    assert coach_nutrition.APPROVED_NUTRITION_READ_DISCLOSURES == frozenset()
    assert nutrition_access.APPROVED_COACH_EDIT_DISCLOSURES == frozenset()
    assert nutrition_access.NUTRITION_EDITS_ENABLED is False
    offered = {d["version"] for d in ai_consent_disclosures.available_disclosures()}
    assert offered.isdisjoint(C.PINNED)
    for capability in caps.SPECS:
        assert not caps.source_open(capability)


# Year-end activation A installs these beside the core five (founder D1/D3).
YEAR_END_ACTIVATED = {
    "d1-pd6-weekly-checkin-review-v1": "coach.weekly_checkin_review",
    # V12-08 FD-1 (staging qualification): comparison launched as its own purpose.
    "v12-pump-check-comparison-v1": "pump_check.comparison",
}
# FD-4/FD-5: registered expanded versions, never in LAUNCH_VERSIONS (43 C-1).
EXPANDED_REGISTERED = {
    "v12-pump-check-analysis-v2": "pump_check.analysis",
    "d1-pd6-weekly-checkin-review-v2": "coach.weekly_checkin_review",
    # V12-08 W8-1: a separate, unlaunched purpose (FD-1 gates it).
    "v12-pump-check-comparison-v1": "pump_check.comparison",
}


def test_the_five_core_d1_contracts_are_byte_identical():
    expected = {**CORE_FIVE, **YEAR_END_ACTIVATED}
    assert dict(ai_consent_disclosures.LAUNCH_VERSIONS) == {
        purpose: version for version, purpose in expected.items()}
    assert set(ai_consent.POLICIES) == set(expected) | set(EXPANDED_REGISTERED)
    for (version, locale), digest in CORE_TEXT_SHA.items():
        text = ai_consent_disclosures.PUBLISHED_TEXTS[(version, locale)]
        assert sha256(text.encode("utf-8")).hexdigest() == digest
        assert dict(ai_consent.POLICIES[version].texts)[locale] == digest
    bound = {purpose for purpose, _ in ai_consent.BINDINGS.values()}
    # No capability purpose is ever bound; PD6 is a dispatch purpose.
    assert bound == set(CORE_FIVE.values()) | {"coach.weekly_checkin_review", "pump_check.comparison"}
    assert not bound & caps.CAPABILITY_PURPOSES


def test_a_candidate_version_cannot_be_granted_or_captured():
    for version in C.PINNED:
        assert ai_consent.POLICIES.get(version) is None
        policy, _ = C.verified(version)
        assert caps.grant_open(policy) is False      # unregistered -> refused
    for capability in caps.SPECS:
        with pytest.raises(ai_consent.ConsentDenied):
            ai_consent.capture_capability(7, capability)


def test_no_runtime_module_imports_the_candidates():
    importers = []
    for path in (ROOT / "app").rglob("*.py"):
        if path.name == "coach_capability_candidates.py" or "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [a.name for a in node.names]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(n.endswith("coach_capability_candidates") for n in names):
                importers.append(path.relative_to(ROOT).as_posix())
    assert importers == []


def test_candidate_module_has_no_env_config_or_request_channel():
    tree = ast.parse((ROOT / "app/services/coach_capability_candidates.py").read_text())
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    attrs = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not names & {"os", "environ", "request", "current_app", "g"}
    assert "environ" not in attrs and "config" not in attrs


# ── synthetic seam: the candidate would open exactly as bound ───────────────


@pytest.fixture
def bound(monkeypatch):
    """Apply ``activation_bindings`` to the registries for THIS TEST ONLY."""
    b = C.activation_bindings()
    monkeypatch.setattr(ai_consent, "POLICIES",
                        MappingProxyType({**ai_consent.POLICIES, **b["POLICIES"]}))
    monkeypatch.setattr(ai_consent_disclosures, "PUBLISHED_TEXTS",
                        MappingProxyType({**ai_consent_disclosures.PUBLISHED_TEXTS,
                                          **b["PUBLISHED_TEXTS"]}))
    monkeypatch.setattr(ai_consent_disclosures, "LAUNCH_VERSIONS",
                        MappingProxyType({**ai_consent_disclosures.LAUNCH_VERSIONS,
                                          **b["LAUNCH_VERSIONS"]}))
    monkeypatch.setattr(caps, "APPROVED_VERSIONS", MappingProxyType(b["APPROVED_VERSIONS"]))
    return b


def test_bound_synthetically_each_candidate_opens_only_its_own_capability(bound):
    training = bound["POLICIES"][C.TRAINING_R3]
    nutrition = bound["POLICIES"][C.NUTRITION_R2]
    assert caps.version_open(caps.TRAINING_PLAN_WRITE, training)
    assert caps.version_open(caps.NUTRITION_PLAN_ACCESS, nutrition)
    assert not caps.version_open(caps.NUTRITION_PLAN_ACCESS, training)
    assert not caps.version_open(caps.TRAINING_PLAN_WRITE, nutrition)
    texts = ai_consent_disclosures.localized_texts(training)
    assert texts["tr"].encode() == C.text_bytes(C.TRAINING_R3, "tr")
    published = {d["version"]: d for d in ai_consent_disclosures.available_disclosures()}
    assert published[C.TRAINING_R3]["contract_digest"] == C.PINNED[C.TRAINING_R3]["contract_digest"]
    assert published[C.NUTRITION_R2]["contract_digest"] == C.PINNED[C.NUTRITION_R2]["contract_digest"]
    # Confirm-all holds even when bound: no direct apply authority can open.
    assert caps.CONFIRM_ALL_PLAN_MUTATIONS is True and bound["DIRECT_APPLY_VERSIONS"] == frozenset()
    assert set(bound["POLICIES"]).isdisjoint(CORE_FIVE)   # the binding never touches core five


def test_binding_describes_the_nutrition_three_grant_rule_and_stays_unapplied(bound):
    assert bound["APPROVED_NUTRITION_READ_DISCLOSURES"] == frozenset(
        {(C.COACH_CONVERSATION, C.NUTRITION_PLAN)})
    assert bound["APPROVED_COACH_EDIT_DISCLOSURES"] == frozenset({C.COACH_CONVERSATION})
    assert caps.SPECS[caps.NUTRITION_PLAN_ACCESS].requires_nutrition_plan_grant is True
    # Even with the D1 registries bound synthetically, the Nutrition edit and
    # saved-plan READ gates stay closed until their own constants change.
    assert nutrition_access.NUTRITION_EDITS_ENABLED is False
    assert coach_nutrition.APPROVED_NUTRITION_READ_DISCLOSURES == frozenset()
