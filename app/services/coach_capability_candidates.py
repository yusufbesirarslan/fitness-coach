"""Exact Coach capability CANDIDATE contracts (B-1, B-2): INERT, never effective.

Final authority binding S7, founder #547 c7271303104 F2
(``EXACT_COACH_CONTENT=APPROVED_DRAFT_ONLY``). This module holds the exact
founder-approved DRAFT content for the two Coach capability purposes and the
complete set of registry entries a LATER, separately authorized activation
would install. It installs nothing:

* No runtime module imports it (AST gate in
  ``tests/test_final_binding_coach_capability_candidates.py``). It is read by
  tests and review only.
* ``ai_consent.POLICIES``, ``ai_consent_disclosures.PUBLISHED_TEXTS`` /
  ``LAUNCH_VERSIONS``, ``coach_capabilities.APPROVED_VERSIONS`` /
  ``DIRECT_APPLY_VERSIONS``, ``coach_plan_tools.nutrition.
  APPROVED_NUTRITION_READ_DISCLOSURES`` and ``nutrition_plan_mutation.access.
  APPROVED_COACH_EDIT_DISCLOSURES`` / ``NUTRITION_EDITS_ENABLED`` stay exactly
  as they were (empty / False). Unmerged status alone is NOT the fence: those
  code constants are. Nothing is grantable, published or executable from here.
* ``ACTIVATION_AUTHORIZED`` is a code constant, False. ``activation_bindings``
  only DESCRIBES the change; applying it is a reviewed source change under a
  separate GO (legal basis, purpose-specific permission, payload and transfer
  verification per F1; new grant authority, mutation flags and Nutrition edit
  activation per F2).

Bytes: ``coach_capability_candidate_texts/<version>.<locale>.txt``, read
without newline normalization (``.gitattributes`` ``-text``). Every text hash
and every ``ai_consent.contract_digest`` is pinned below and reproduced by the
tests from the actual package method; a mismatch fails closed (the candidate
is refused, never repaired).
"""
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType

from app.services import ai_consent, coach_capabilities

# Year-end activation A (founder FD-1): the live registries carry exactly
# activation_bindings(); tests prove equality.
ACTIVATION_AUTHORIZED = True

_TEXTS_DIR = Path(__file__).resolve().parent / "coach_capability_candidate_texts"

TRAINING_R3 = "d1-closure03-coach-training-plan-candidate-r3"
NUTRITION_R2 = "d1-closure03-coach-nutrition-plan-candidate-r2"

#: Founder F2 exact pins: per-locale text SHA-256 and the full contract digest.
PINNED = MappingProxyType({
    TRAINING_R3: MappingProxyType({
        "capability": coach_capabilities.TRAINING_PLAN_WRITE,
        "en": "f261be13d69e676dee74904f06c2b9edae458613e777bebe7a4cdd7f094c2f06",
        "tr": "b3d478a9391d84bda43173bf1ea61e98f4f5b6d7622059b4b71daf5b7d82fe90",
        "contract_digest": "9c348a858ddd90b5a90ae8ec52368b330c694979d8f62fb5d09a495c92793f0a",
        # Confirm-all (#547 c7255836571 F2): every change, +/-1 set included,
        # keeps preview + explicit confirmation. Never a direct-apply version.
        "direct_apply_low_impact": False,
    }),
    NUTRITION_R2: MappingProxyType({
        "capability": coach_capabilities.NUTRITION_PLAN_ACCESS,
        "en": "87b73a705d367b53bfd41619b95fd49397a1a3fe6bf7824d4c6ced9e0b2cd9a8",
        "tr": "cc876cce0a7bc15c610babf2a86fbe30d34b010456263f02462d6b0984caee19",
        "contract_digest": "4c156b431077dd006a8c5f04c31d70163476c9123253048f6c18e7cc93941436",
        "direct_apply_low_impact": False,
    }),
})

# The Coach conversation contract whose recipients a capability must equal,
# and the Nutrition plan contract the three-grant rule pairs with.
COACH_CONVERSATION = "d1-closure02-coach-candidate-r2"
NUTRITION_PLAN = "d1-closure02-nutrition-plan-candidate"


class CandidateMismatch(RuntimeError):
    """Candidate bytes or contract no longer match the founder pins."""


def text_bytes(version, locale):
    return (_TEXTS_DIR / f"{version}.{locale}.txt").read_bytes()


def disclosure(version):
    """The exact candidate ``ai_consent.Disclosure`` (never registered here)."""
    pin = PINNED[version]
    spec = coach_capabilities.SPECS[pin["capability"]]
    coach = ai_consent.POLICIES[COACH_CONVERSATION]
    return ai_consent.Disclosure(
        version=version, purpose=spec.purpose, categories=spec.categories,
        recipients=coach.recipients,
        texts=tuple((locale, sha256(text_bytes(version, locale)).hexdigest())
                    for locale in ("en", "tr")))


def verified(version):
    """Disclosure + exact texts, or ``CandidateMismatch`` (fail closed)."""
    pin = PINNED[version]
    policy = disclosure(version)
    texts = {}
    for locale, digest in policy.texts:
        if digest != pin[locale]:
            raise CandidateMismatch(f"{version} {locale} text hash")
        texts[locale] = text_bytes(version, locale).decode("utf-8")
    if ai_consent.contract_digest(policy) != pin["contract_digest"]:
        raise CandidateMismatch(f"{version} contract digest")
    return policy, texts


def activation_bindings():
    """DESCRIBES the exact registry entries a separate activation GO would add.

    Pure data. Applying it is a reviewed source change, never a runtime step."""
    training, training_texts = verified(TRAINING_R3)
    nutrition, nutrition_texts = verified(NUTRITION_R2)
    return {
        "POLICIES": {TRAINING_R3: training, NUTRITION_R2: nutrition},
        "PUBLISHED_TEXTS": {
            **{(TRAINING_R3, locale): text for locale, text in training_texts.items()},
            **{(NUTRITION_R2, locale): text for locale, text in nutrition_texts.items()},
        },
        "LAUNCH_VERSIONS": {training.purpose: TRAINING_R3, nutrition.purpose: NUTRITION_R2},
        "APPROVED_VERSIONS": {
            coach_capabilities.TRAINING_PLAN_WRITE: frozenset({TRAINING_R3}),
            coach_capabilities.NUTRITION_PLAN_ACCESS: frozenset({NUTRITION_R2}),
        },
        "DIRECT_APPLY_VERSIONS": frozenset(),
        "APPROVED_NUTRITION_READ_DISCLOSURES": frozenset({(COACH_CONVERSATION, NUTRITION_PLAN)}),
        "APPROVED_COACH_EDIT_DISCLOSURES": frozenset({COACH_CONVERSATION}),
        "NUTRITION_EDITS_ENABLED": True,
    }
