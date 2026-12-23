"""Narrow native launch admission over existing D1 and allowance authorities.

No environment switch publishes a contract. Absent exact source versions,
texts, finite policy or operational guards, the legacy closure remains closed.
"""
from datetime import datetime, timezone
from types import SimpleNamespace

from flask import current_app, g, has_request_context
from sqlalchemy import select

from app.services import ai_consent as consent, account_eligibility
from app.services.ai_consent_disclosures import localized_texts
from app.services.ai_allowances import execution, launch_policy
from app.services.ai_allowances.policy import PolicyError
from app.services.ai_spend_guard import AISpendLimitExceeded


NATIVE_ENDPOINTS = {
    "mobile_api.send_coach_message": "coach",
    "mobile_api.create_training_plan": "training_plan",
    # D15 (founder 12-12, #547 WS-B 08 §14): replacement runs under the same
    # training_plan purpose; generation keeps its own D1 operation and fences.
    "mobile_api.create_replacement_proposal": "training_plan",
    "mobile_api.nutrition_plan_generate_native": "nutrition_plan",
    "mobile_api.create_pump_check": "vision",
    "mobile_api.nutrition_menu_analyze": "menu_extract",
    # V12-08 FD-1 (founder approval required; Privacy §5 comparison line must be
    # published first): the comparison runs under its own purpose and grant.
    "mobile_api.create_pump_check_comparison": "vision_comparison",
}

# Founder-approved source candidate: existing adult-TR signed self-declaration,
# with no periodic expiry or independent age/capacity verification. This pin
# does not change teen/market restrictions or authorize production activation.
APPROVED_SERVICE_COHORT_VERSION: str | None = "age-screen-v1"


# Ledger allowance family -> native launch feature (the same names D1 binds).
_ALLOWANCE_FEATURES = {"training_generation": "training_plan"}


def require_cohort(user, feature=None):
    # The existing canonical subject-bound signed record is the authority.
    # Editable profile/client claims, a purchase or a D1 grant cannot promote it.
    # AI *service* eligibility, not purchase eligibility: a TR 13-17 record can
    # be admitted for Training only, behind its own source pin. ``feature=None``
    # (a caller that cannot name the operation) stays adult-only.
    if (APPROVED_SERVICE_COHORT_VERSION != account_eligibility.VERSION
            or not account_eligibility.ai_service_eligible(
                user, feature, datetime.now(timezone.utc))):
        raise consent.ConsentDenied("AI_SERVICE_ELIGIBILITY_REQUIRED")


def require_runtime():
    from app.services import ai_spend_guard
    policy = launch_policy.installed_policy()
    if (APPROVED_SERVICE_COHORT_VERSION != account_eligibility.VERSION
            or policy is None or current_app.config.get("AI_ALLOWANCE_POLICY") != policy
            or not execution.enabled() or not ai_spend_guard.ENABLED
            or ai_spend_guard._get_redis() is None):
        raise consent.ConsentDenied("AI_CONSENT_DISCLOSURE_UNAVAILABLE")
    execution.require_ready()


def require_owner_within(conn, owner, feature=None):
    """Fresh canonical evidence in D1's existing account transaction/lock."""
    _, _, users = consent._tables()
    row = conn.execute(select(users.c.cognito_sub, users.c.age, users.c.user_metadata)
                       .where(users.c.id == owner)).mappings().one_or_none()
    if row is None:
        raise consent.ConsentDenied()
    require_cohort(SimpleNamespace(**row), feature)


def _published(feature):
    """The exact launch disclosure a feature opens under, or a refusal.

    An FD-4/FD-5 expanded feature opens under its expanded version, and only
    while that version's switch is open (record 43 C-4/C-7).
    """
    from app.services.ai_consent_disclosures import LAUNCH_VERSIONS
    purpose, categories = consent.BINDINGS[feature]
    version = LAUNCH_VERSIONS.get(purpose)
    expanded = [v for v, e in consent.EXPANSIONS.items() if e.feature == feature]
    if expanded:
        version = expanded[0] if consent.expansion_open(expanded[0]) else None
    policy = consent.POLICIES.get(version)
    if (policy is None or policy.purpose != purpose or policy.categories != categories
            or localized_texts(policy) is None
            or (feature == "menu_extract"
                and policy.external_scopes != ("public_https_menu_source",))
            or (feature != "menu_extract" and policy.external_scopes)):
        raise consent.ConsentDenied("AI_CONSENT_DISCLOSURE_UNAVAILABLE")
    return purpose, version


def require_selected(state, feature):
    purpose, version = _published(feature)
    grants = state.get("grants")
    record = grants.get(purpose) if isinstance(grants, dict) else None
    # The contract the STORED grant is admitted under (records 43 C-4, X-5).
    if (not consent._record_valid(purpose, record)
            or consent.admitted_version(record["version"]) != version):
        raise consent.ConsentDenied()


def select_operation_feature(owner, legacy_feature):
    """WS-E interface (record 43 §10): the feature an operation must run under.

    Reads the owner's STORED record under D1's account lock and returns the
    legacy feature for an L grant, the expanded feature for an S grant while
    its switch is open, and the legacy feature for an S grant while it is
    closed (X-5). Absent, revoked, invalid or unknown -> ConsentDenied. Advisory
    only: ``ai_consent.begin_selected_operation`` selects and captures in one
    transaction, and every dispatch rechecks.
    """
    with consent._transaction(owner) as conn:
        return consent.selected_feature(consent._state(conn, owner), legacy_feature)


def admit_endpoint(owner, feature):
    require_runtime()
    with consent._transaction(owner) as conn:
        require_owner_within(conn, owner, feature)
        require_selected(consent._state(conn, owner), feature)


def premium_ready():
    """Whether a new Premium purchase may be offered: every native benefit it
    promises can open now. Account-independent; consent, cohort and allowance
    still decide each user's request. Any doubt is no (fail closed).

    Each launch disclosure must name the live heavy route, the (recipient,
    model) every native operation is admitted on; otherwise dispatch refuses
    it (AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE) for every user.
    """
    from app.services import ai
    refusal = g.get("allowance_refusal") if has_request_context() else None
    try:
        require_runtime()
        route = ai.heavy_primary_route()
        for feature in NATIVE_ENDPOINTS.values():
            _, version = _published(feature)
            if route not in consent.POLICIES[version].recipients:
                return False
    except (AISpendLimitExceeded, PolicyError):
        return False
    except Exception as error:
        current_app.logger.error(
            "ai_launch event=premium_readiness_failed error_type=%s", type(error).__name__)
        return False
    finally:
        # A readiness probe is not a refused AI request: keep the response as is.
        if has_request_context():
            g.allowance_refusal = refusal
    return True


def check_operation_within(conn, state, authority):
    """Re-check an opened launch operation before dispatch and publication.

    The source policy being absent leaves historical closed integrations and
    isolated layer qualification untouched. Public opening always requires it.
    """
    if launch_policy.installed_policy() is not None:
        require_runtime()
        require_owner_within(conn, authority.owner, authority.feature)
        require_selected(state, authority.feature)


def check_allocation(user, feature=None):
    """Allocation needs the same AI service cohort as dispatch, per feature.

    ``feature`` is the ledger family; unknown or absent families stay adult-only
    (a minor's Starter grant without a named feature is refused, not opened)."""
    if launch_policy.installed_policy() is not None:
        require_cohort(user, _ALLOWANCE_FEATURES.get(feature))
