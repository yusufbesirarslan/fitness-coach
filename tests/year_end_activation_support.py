"""Year-end full-product activation A: source bindings (Coach capabilities, analytics).

Release A installs ``coach_capability_candidates.activation_bindings()`` in the
live registries (founder FD-1). Most suites were written against the closed
pre-activation baseline and model an opened registry themselves. Like
``_isolate_source_launch_policy`` in conftest, every test runs on that closed
baseline unless it opts in with the ``year_end_coach_capabilities`` fixture;
``tests/test_year_end_activation_source.py`` proves the real source equals the
descriptor and runs the activated behaviour without isolation.
"""
from types import MappingProxyType

from app.services import (
    ai_consent, ai_consent_disclosures, coach_capabilities, coach_capability_candidates as C,
)
from app.services.analytics_bindings import launch as analytics_launch
from app.services.coach_plan_tools import nutrition as coach_nutrition
from app.services.product_analytics import settings as analytics_settings
from app.services.nutrition_plan_mutation import access as nutrition_access

CAPABILITY_VERSIONS = frozenset({C.TRAINING_R3, C.NUTRITION_R2})

# The real source values, captured once at import (before any test patches).
SOURCE = {
    (ai_consent, "POLICIES"): ai_consent.POLICIES,
    (ai_consent_disclosures, "PUBLISHED_TEXTS"): ai_consent_disclosures.PUBLISHED_TEXTS,
    (ai_consent_disclosures, "LAUNCH_VERSIONS"): ai_consent_disclosures.LAUNCH_VERSIONS,
    (coach_capabilities, "APPROVED_VERSIONS"): coach_capabilities.APPROVED_VERSIONS,
    (coach_capabilities, "DIRECT_APPLY_VERSIONS"): coach_capabilities.DIRECT_APPLY_VERSIONS,
    (C, "ACTIVATION_AUTHORIZED"): C.ACTIVATION_AUTHORIZED,
    (nutrition_access, "NUTRITION_EDITS_ENABLED"): nutrition_access.NUTRITION_EDITS_ENABLED,
    (nutrition_access, "APPROVED_COACH_EDIT_DISCLOSURES"):
        nutrition_access.APPROVED_COACH_EDIT_DISCLOSURES,
    (coach_nutrition, "APPROVED_NUTRITION_READ_DISCLOSURES"):
        coach_nutrition.APPROVED_NUTRITION_READ_DISCLOSURES,
    (analytics_launch, "LAUNCH_BINDINGS_ENABLED"): analytics_launch.LAUNCH_BINDINGS_ENABLED,
    (analytics_launch, "CAPTURE_EPOCH"): analytics_launch.CAPTURE_EPOCH,
    (analytics_launch, "LIVE_TARGET_REF"): analytics_launch.LIVE_TARGET_REF,
    (analytics_settings, "BACKUP_EXPIRY"): analytics_settings.BACKUP_EXPIRY,
}

# The pre-activation baseline (286a74dd), derived from the source: identical
# except for exactly the descriptor's entries.
CLOSED = {
    (ai_consent, "POLICIES"): MappingProxyType({
        v: p for v, p in ai_consent.POLICIES.items() if v not in CAPABILITY_VERSIONS}),
    (ai_consent_disclosures, "PUBLISHED_TEXTS"): MappingProxyType({
        k: t for k, t in ai_consent_disclosures.PUBLISHED_TEXTS.items()
        if k[0] not in CAPABILITY_VERSIONS}),
    (ai_consent_disclosures, "LAUNCH_VERSIONS"): MappingProxyType({
        p: v for p, v in ai_consent_disclosures.LAUNCH_VERSIONS.items()
        if v not in CAPABILITY_VERSIONS}),
    (coach_capabilities, "APPROVED_VERSIONS"): MappingProxyType({}),
    (coach_capabilities, "DIRECT_APPLY_VERSIONS"): frozenset(),
    (C, "ACTIVATION_AUTHORIZED"): False,
    (nutrition_access, "NUTRITION_EDITS_ENABLED"): False,
    (nutrition_access, "APPROVED_COACH_EDIT_DISCLOSURES"): frozenset(),
    (coach_nutrition, "APPROVED_NUTRITION_READ_DISCLOSURES"): frozenset(),
    # Analytics launch binding (commit 3): the pre-activation values.
    (analytics_launch, "LAUNCH_BINDINGS_ENABLED"): False,
    (analytics_launch, "CAPTURE_EPOCH"): None,
    (analytics_launch, "LIVE_TARGET_REF"): None,
    (analytics_settings, "BACKUP_EXPIRY"): None,
}


def apply(patcher, values):
    for (module, name), value in values.items():
        patcher.setattr(module, name, value)
