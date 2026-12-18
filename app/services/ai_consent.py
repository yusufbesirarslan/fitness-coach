"""Durable consent authority. No runtime/config/client-defined policy registry.

The source candidate registers the existing Training contract and the four
founder-content-approved (2026-11-12) Coach, Nutrition plan, Pump Check and
QR Menu contracts. Adding one requires reviewed source with the exact
disclosure digest, recipient/model set and purpose/category projection. Existing callers without a qualified binding
are unavailable, including synthetic probes (no hidden system bypass).
"""
import contextvars
import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass, asdict
from datetime import datetime
from types import MappingProxyType

from flask import has_app_context
from sqlalchemy import select, insert, update, text
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import db
from app.services.ai_spend_guard import AISpendLimitExceeded, current_subject


class ConsentDenied(AISpendLimitExceeded):
    def __init__(self, code="AI_CONSENT_REQUIRED", status=403):
        super().__init__("consent", "heavy")
        self.code, self.status = code, status


class CoachConversationDeleted(ConsentDenied):
    def __init__(self):
        super().__init__("COACH_CONVERSATION_NOT_FOUND", 404)


@dataclass(frozen=True)
class Disclosure:
    version: str
    purpose: str
    categories: tuple[str, ...]
    recipients: tuple[tuple[str, str], ...]  # exact (service, model/profile)
    texts: tuple[tuple[str, str], ...]  # exact (locale, SHA-256)
    # Non-AI sharing scopes are separately approved in the SAME immutable
    # contract. No external recipient facts are installed by this extension.
    external_scopes: tuple[str, ...] = ()
    # Optional bounded helpers of THIS purpose, included in contract_digest.
    # Never imports a separate purpose's grant or an accounting alias.
    nested_features: tuple[str, ...] = ()


# Source preparation authorized 2026-11-11 (Training) and 2026-11-12 (Coach,
# Nutrition plan, Pump Check, QR Menu; founder content approval, not counsel
# sign-off). Deployment/production activation remain separate.
POLICIES = MappingProxyType({
    "d1-closure01-training-candidate": Disclosure(
        version="d1-closure01-training-candidate",
        purpose="training.plan",
        categories=("fitness_preferences", "body_metrics", "health_constraints"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"),
                    ("bedrock", "eu.anthropic.claude-haiku-5-5")),
        texts=(("en", "467fc1fb54fca648cec3e737ad7a78fc969f4f74ae0ef735b223d018ab130054"),
               ("tr", "062ae5123955dae849ef48f91aa60387443bb53e14e94b2a1eb53808ecd82b80")),
    ),
    "d1-closure02-coach-candidate-r2": Disclosure(
        version="d1-closure02-coach-candidate-r2",
        purpose="coach.conversation",
        categories=("personal_free_text", "fitness_preferences", "training_history",
                    "workout_state", "nutrition_activity", "nutrition_targets",
                    "body_metrics", "recovery_ratings", "health_constraints",
                    "tool_results", "fitness_image"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"),
                    ("bedrock", "eu.anthropic.claude-haiku-5-5")),
        texts=(("en", "4666f7fc249f0916ed9f861f7114193407fa2f394cec1556209fdadeb04650e7"),
               ("tr", "1c93b22650a21c80e6b28a87eec41492cef9dfd307c6312bf387f58db85b9b9b")),
        nested_features=("nutrition", "vision"),
    ),
    "d1-closure02-nutrition-plan-candidate": Disclosure(
        version="d1-closure02-nutrition-plan-candidate",
        purpose="nutrition.plan",
        categories=("nutrition_targets", "food_preferences", "personal_free_text"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"),
                    ("bedrock", "eu.anthropic.claude-haiku-5-5")),
        texts=(("en", "6b51fe2dd8177ec2369aed2131da057850aad159b1b0e05a06c5bf2794017b75"),
               ("tr", "0c1f84a3ecac79382d81dc223327f9fc5e01687585db8a1d1df2e0974b2e6bb8")),
    ),
    "d1-closure02-pump-check-candidate": Disclosure(
        version="d1-closure02-pump-check-candidate",
        purpose="pump_check.analysis",
        categories=("fitness_image", "fitness_context", "personal_free_text"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"),
                    ("bedrock", "eu.anthropic.claude-haiku-5-5")),
        texts=(("en", "816f7a3af11fa48edebcac266278e821963bad59670510f503aebd1e5a4b9089"),
               ("tr", "c67fbdfac82ba21fd57cf1b000ff46bac79e0668c6c3119d446cd4cb21bb0637")),
    ),
    "d1-closure02-qr-menu-candidate": Disclosure(
        version="d1-closure02-qr-menu-candidate",
        purpose="qr_menu.analysis",
        categories=("menu_content", "food_descriptions"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"),
                    ("bedrock", "eu.anthropic.claude-haiku-5-5")),
        texts=(("en", "c143131cb0ac8ef8e82d795dff3b50d3260a7c646959f3d0ca57bd818c6d589c"),
               ("tr", "fd2f0d2eb34a3d328aa4a12091b9e7b2f917a9d74657ab3ee28bcf9100e5a74f")),
        external_scopes=("public_https_menu_source",),
    ),
    # Coach capability purposes (B-1 Training r3 confirm-all, B-2 Nutrition r2),
    # year-end activation A. Never in BINDINGS: a capability opens no dispatch.
    "d1-closure03-coach-training-plan-candidate-r3": Disclosure(
        version="d1-closure03-coach-training-plan-candidate-r3",
        purpose="coach.training_plan_edit",
        categories=("training_plan_content", "tool_results"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"), ("bedrock", "eu.anthropic.claude-haiku-5-5")),
        texts=(("en", "f261be13d69e676dee74904f06c2b9edae458613e777bebe7a4cdd7f094c2f06"),
               ("tr", "b3d478a9391d84bda43173bf1ea61e98f4f5b6d7622059b4b71daf5b7d82fe90")),
    ),
    "d1-closure03-coach-nutrition-plan-candidate-r2": Disclosure(
        version="d1-closure03-coach-nutrition-plan-candidate-r2",
        purpose="coach.nutrition_plan_access",
        categories=("nutrition_plan_content", "food_descriptions", "nutrition_targets", "food_preferences", "tool_results"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"), ("bedrock", "eu.anthropic.claude-haiku-5-5")),
        texts=(("en", "87b73a705d367b53bfd41619b95fd49397a1a3fe6bf7824d4c6ced9e0b2cd9a8"),
               ("tr", "cc876cce0a7bc15c610babf2a86fbe30d34b010456263f02462d6b0984caee19")),
    ),
    # PD6 Weekly AI evaluation, year-end activation A (founder-approved text).
    "d1-pd6-weekly-checkin-review-v1": Disclosure(
        version="d1-pd6-weekly-checkin-review-v1",
        purpose="coach.weekly_checkin_review",
        categories=("body_metrics", "recovery_ratings", "fitness_checkin"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"),),
        texts=(("en", "23cb5e93b083a318d689471a4f5683e8afb2b3c8fa0f6cdf0b17a68dc19220eb"),
               ("tr", "dcf4e26e1adeb02c29e426f0d3f977b1966caf3f3b47445d8d98698b27c4c1de")),
    ),
    # FD-4 / FD-5 (founder-approved; WS-C records 42/43/45). Expanded versions of
    # two launched purposes. Registered only: never in LAUNCH_VERSIONS, offered
    # and admitted solely through EXPANSIONS while EXPANDED_OFFERS opens them.
    "v12-pump-check-analysis-v2": Disclosure(
        version="v12-pump-check-analysis-v2",
        purpose="pump_check.analysis",
        categories=("fitness_image", "fitness_context", "personal_free_text",
                    "fitness_preferences"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"),
                    ("bedrock", "eu.anthropic.claude-haiku-5-5")),
        texts=(("en", "854ab7a6eb543fcd39798bcd6e4e0677ed60e43375914a9e8d2102bc8c1243d1"),
               ("tr", "eca73d99956c02f2c6474ba9282296b0a88fa0913b1346a157727cb3a9a05a2f")),
    ),
    "d1-pd6-weekly-checkin-review-v2": Disclosure(
        version="d1-pd6-weekly-checkin-review-v2",
        purpose="coach.weekly_checkin_review",
        categories=("body_metrics", "recovery_ratings", "fitness_checkin", "training_history"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"),),
        texts=(("en", "ab014d39e0e7487726fc4d3807de74cffd75aeaa940a5c5b42530ad22c0e5e81"),
               ("tr", "1b2894126544a69b8c341c2c2d9ac70b1638b294130cfa2e6f1f76dda4d2893a")),
    ),
    # V12-08 W8-1 (WS-C 41_ as amended by 42_ FD-4, pins 47_): a SEPARATE
    # purpose, so pump_check.analysis is not re-versioned and nobody is
    # re-prompted. Registered only: never in LAUNCH_VERSIONS (so never offered,
    # granted or admitted) and create_pump_check_comparison stays closed until
    # the founder's FD-1 decision.
    "v12-pump-check-comparison-v1": Disclosure(
        version="v12-pump-check-comparison-v1",
        purpose="pump_check.comparison",
        categories=("fitness_image", "fitness_context", "personal_free_text",
                    "fitness_preferences"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"),
                    ("bedrock", "eu.anthropic.claude-haiku-5-5")),
        texts=(("en", "f69c69eb4eba946c10fc330a21579d6933e11a8656787fee113571d3228dd9cc"),
               ("tr", "d51c4771540bf7af79cc9cff22562622bd3d134e9a60bb2796b494aaf887bb7d")),
    ),
})
# Purpose projections only: a binding is not a user grant.
# New category tuples remain inert until exact source disclosures are approved.
# Generic nutrition, memory and streaming stay unbound. Nested helpers require
# explicit qualification in the original purpose's immutable disclosure.
BINDINGS = MappingProxyType({
    "coach": ("coach.conversation", ("personal_free_text", "fitness_preferences",
        "training_history", "workout_state", "nutrition_activity", "nutrition_targets",
        "body_metrics", "recovery_ratings", "health_constraints", "tool_results", "fitness_image")),
    "vision": ("pump_check.analysis", ("fitness_image", "fitness_context", "personal_free_text")),
    "menu_extract": ("qr_menu.analysis", ("menu_content", "food_descriptions")),
    "training_plan": ("training.plan", ("fitness_preferences", "body_metrics", "health_constraints")),
    "nutrition_plan": ("nutrition.plan", ("nutrition_targets", "food_preferences", "personal_free_text")),
    "coach_weekly_review": ("coach.weekly_checkin_review",
                            ("body_metrics", "recovery_ratings", "fitness_checkin")),
    # FD-4 / FD-5 expanded bindings: admitted ONLY for a stored expanded grant
    # while its offer is open (EXPANSIONS). Exact category equality keeps a v1
    # grant off these and a v2 grant off the v1 bindings (42_ V-1).
    "vision_goal": ("pump_check.analysis", ("fitness_image", "fitness_context",
                                            "personal_free_text", "fitness_preferences")),
    "coach_weekly_review_workouts": ("coach.weekly_checkin_review",
                                     ("body_metrics", "recovery_ratings", "fitness_checkin",
                                      "training_history")),
    # V12-08 W8-1/W8-2: comparison dispatch runs ONLY under its own purpose; an
    # analysis grant never opens it. Inert while the purpose is unlaunched.
    "vision_comparison": ("pump_check.comparison", ("fitness_image", "fitness_context",
                                                    "personal_free_text", "fitness_preferences")),
})


@dataclass(frozen=True)
class Expansion:
    """A static S -> L relation (WS-C record 43 §9). Never derived at runtime."""
    legacy: str          # the launched version (L) this expanded version (S) covers
    feature: str         # the binding an S grant is admitted under while open
    legacy_feature: str  # the binding of L


# Expanded version -> its legacy version and features. A relation is honoured
# only if ``covers`` also holds: same purpose, categories a superset, identical
# recipients and external scopes. Nothing here offers, grants or admits alone.
EXPANSIONS = MappingProxyType({
    "v12-pump-check-analysis-v2": Expansion(
        "d1-closure02-pump-check-candidate", "vision_goal", "vision"),
    "d1-pd6-weekly-checkin-review-v2": Expansion(
        "d1-pd6-weekly-checkin-review-v1", "coach_weekly_review_workouts", "coach_weekly_review"),
})


# A physical taxonomy label cannot turn legacy image/tool paths into a new
# purpose. These native families require original logical-operation authority.
NATIVE_OPERATION_FEATURES = frozenset({"coach", "vision", "vision_goal", "menu_extract",
                                       "coach_weekly_review_workouts", "vision_comparison"})


def _expansion(version):
    """``EXPANSIONS[version]`` for a text version, else ``None``.

    #615 review P3-1: a stored grant version is data. A corrupt one (a list,
    a dict, a number) is not an expanded version; it must never reach a
    mapping lookup, where an unhashable value raises instead of failing closed.
    """
    return EXPANSIONS.get(version) if isinstance(version, str) else None


def covers(version):
    """Whether expanded ``version`` validly covers its declared legacy version."""
    expansion = _expansion(version)
    expanded = POLICIES.get(version) if expansion else None
    legacy = POLICIES.get(expansion.legacy) if expansion else None
    return bool(
        expanded is not None and legacy is not None and expanded.version == version
        and expanded.purpose == legacy.purpose
        and set(legacy.categories) < set(expanded.categories)
        and expanded.recipients == legacy.recipients
        and expanded.external_scopes == legacy.external_scopes
        and BINDINGS.get(expansion.feature) == (expanded.purpose, expanded.categories)
        and BINDINGS.get(expansion.legacy_feature) == (legacy.purpose, legacy.categories))


def expansion_open(version):
    """Record 43 C-7: the per-purpose switch for one expanded version.

    Open only while reviewed source lists it in EXPANDED_OFFERS, its legacy
    version is the purpose's launched one, the relation is valid and both
    exact texts are published. No environment or request value opens it.
    """
    from app.services.ai_consent_disclosures import (
        EXPANDED_OFFERS, LAUNCH_VERSIONS, localized_texts)
    expansion = _expansion(version)
    return bool(expansion is not None and version in EXPANDED_OFFERS and covers(version)
                and LAUNCH_VERSIONS.get(POLICIES[version].purpose) == expansion.legacy
                and localized_texts(POLICIES[version]) is not None)


def admitted_version(version):
    """The contract a stored grant of ``version`` is admitted under right now.

    Record 43 C-4 / X-5: an expanded grant is admitted under its own binding
    while its offer is open and under the legacy binding (narrower than what
    was accepted, never wider) while it is closed. Every other version is
    admitted only under itself. ``None`` = no admissible contract.
    """
    if not isinstance(version, str):
        return None
    expansion = _expansion(version)
    if expansion is None:
        return version
    if not covers(version):
        return None
    return version if expansion_open(version) else expansion.legacy


def selected_feature(state, legacy_feature):
    """The one binding the stored record admits for a legacy-named operation.

    Reads the STORED record only (never the client version or the switch
    alone): a valid L grant -> the legacy feature; a valid S grant -> its
    expanded feature while open, else the legacy feature; anything else
    (absent, revoked, invalid, unknown version) is refused.
    """
    if legacy_feature not in BINDINGS:
        raise ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    purpose = BINDINGS[legacy_feature][0]
    grants = state.get("grants") if isinstance(state, dict) else None
    record = grants.get(purpose) if isinstance(grants, dict) else None
    if not _record_valid(purpose, record):
        raise ConsentDenied("AI_CONSENT_REQUIRED")
    admitted = admitted_version(record["version"])
    expansion = _expansion(record["version"])
    if admitted is None:
        raise ConsentDenied("AI_CONSENT_REQUIRED")
    if expansion is not None:
        if expansion.legacy_feature != legacy_feature:
            raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
        return expansion.feature if admitted == record["version"] else legacy_feature
    if BINDINGS[legacy_feature] != (purpose, POLICIES[admitted].categories):
        raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
    return legacy_feature


def contract_digest(policy):
    # Bind historical grants to the entire semantic contract, not just its
    # name. Accidentally editing a version's recipient/category tuple denies
    # existing grants rather than broadening them.
    encoded = json.dumps(asdict(policy), sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _tables():
    from app.models import AIConsentState, AIConsentEvent, User
    return AIConsentState.__table__, AIConsentEvent.__table__, User.__table__


@contextmanager
def _transaction(owner):
    # A separate READ COMMITTED connection prevents a request's identity map /
    # earlier reads from supplying stale consent. Lock even an absent state.
    if type(owner) is not int or owner <= 0:
        raise ConsentDenied()
    if not has_app_context():
        raise ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503)
    principal = current_subject()
    if principal is not None and principal != owner:
        raise ConsentDenied()
    try:
        with db.engine.connect().execution_options(isolation_level="READ COMMITTED") as conn:
            if conn.dialect.name != "postgresql":
                raise ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503)
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '2000ms'"))
                conn.execute(text("SET LOCAL statement_timeout = '5000ms'"))
                _, _, users = _tables()
                if conn.execute(select(users.c.id).where(users.c.id == owner).with_for_update()).scalar_one_or_none() is None:
                    raise ConsentDenied()
                yield conn
    except SQLAlchemyError:
        raise ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503) from None


def _state(conn, owner):
    states, _, _ = _tables()
    row = conn.execute(select(states).where(states.c.owner_id == owner)).mappings().one_or_none()
    return dict(row) if row else {"owner_id": owner, "generation": 0, "grants": {}}


def _legacy_version(purpose, record, valid, listed):
    """Record 43 X-2: the version the legacy ``scopes`` member reports.

    A display alias only, S -> L, for a valid expanded grant whose legacy
    version is the one ``available_disclosures`` lists for the purpose, so
    101127 sees the feature as allowed. Authorization never reads this.
    """
    version = record.get("version") if isinstance(record, dict) else None
    expansion = _expansion(version)
    if (valid and expansion is not None and covers(version)
            and listed.get(purpose) == expansion.legacy):
        return expansion.legacy
    return version


def _public(state):
    grants = state["grants"] if isinstance(state["grants"], dict) else {}
    from app.services.ai_consent_disclosures import (
        available_disclosures, disclosure_groups, upgrade_disclosures)
    disclosures = available_disclosures()
    listed = {entry["purpose"]: entry["version"] for entry in disclosures}
    valid = {purpose: _record_valid(purpose, record) for purpose, record in grants.items()}
    return {"generation": state["generation"], "scopes": {
        purpose: {"state": "granted" if valid[purpose] else "unavailable",
                  "version": _legacy_version(purpose, record, valid[purpose], listed)}
        for purpose, record in grants.items()
    }, "available_disclosures": disclosures,
        # V12-03: additive presentation grouping (older clients ignore it).
        "disclosure_groups": disclosure_groups(disclosures),
        # FD-4/FD-5 (records 43 C-2, X-2): additive, V1.2 only. The expanded
        # offers while their switch is open, and the TRUE version of every
        # valid grant (the legacy ``scopes`` may alias S -> L for 101127).
        "upgrade_disclosures": upgrade_disclosures(),
        "granted_versions": {purpose: record["version"]
                             for purpose, record in grants.items() if valid[purpose]}}



def status(owner):
    with _transaction(owner) as conn:
        return _public(_state(conn, owner))


def _record_valid(purpose, record):
    if not isinstance(record, dict):
        return False
    if (set(record) != {"version", "locale", "text_digest", "contract_digest", "action", "state", "granted_at", "revoked_at"}
            or not all(isinstance(record.get(k), str) for k in
                       ("version", "locale", "text_digest", "contract_digest", "action", "state", "granted_at"))
            or record.get("revoked_at") is not None):
        return False
    try:
        granted = datetime.fromisoformat(record["granted_at"])
        if granted > datetime.utcnow():
            return False
    except (ValueError, TypeError):
        return False
    policy = POLICIES.get(record["version"])
    return bool(policy and policy.version == record["version"] and policy.purpose == purpose
                and record["state"] == "granted"
                and dict(policy.texts).get(record["locale"]) == record["text_digest"]
                and record["contract_digest"] == contract_digest(policy)
                and record["action"] == "affirmative_grant")


def _minor_grant_purposes():
    # The D1 purposes behind the minor AI-service features (Training only).
    from app.services.account_eligibility import TR_MINOR_AI_FEATURES
    return frozenset(BINDINGS[feature][0] for feature in TR_MINOR_AI_FEATURES)


def _require_grant_cohort(conn, owner, purpose):
    """Consent-WRITE cohort gate, inside the owner-locked transaction.

    A NEW affirmative grant needs an affirmative screened cohort from the
    canonical signed record (account_eligibility.d1_grant_cohort), whatever
    ACCOUNT_ELIGIBILITY_ENABLED says: a qualified adult TR account may grant
    any launch purpose, a qualified TR 13-17 account only its cohort's
    purposes (Training), and everything else is refused before any
    state/event write. Any minority signal still restricts on top.
    Independent of provider admission (ai_launch.require_cohort), which still
    decides every request: passing here admits nothing. Revocation, status,
    replay and existing (historical) grants are untouched.
    """
    from datetime import timezone
    from types import SimpleNamespace
    from app.services.account_eligibility import (
        D1_GRANT_ADULT_TR, D1_GRANT_TR_MINOR, d1_grant_cohort, minority_signal)
    _, _, users = _tables()
    row = conn.execute(select(users.c.cognito_sub, users.c.age, users.c.user_metadata)
                       .where(users.c.id == owner)).mappings().one_or_none()
    if row is None:
        raise ConsentDenied()
    account = SimpleNamespace(**row)
    cohort = d1_grant_cohort(account, datetime.now(timezone.utc))
    allowed = ((cohort == D1_GRANT_ADULT_TR and not minority_signal(account))
               or (cohort == D1_GRANT_TR_MINOR and purpose in _minor_grant_purposes()))
    if not allowed:
        raise ConsentDenied("AI_CONSENT_PURPOSE_UNAVAILABLE_FOR_ACCOUNT", 403)


def mutate(owner, data):
    required = {"action", "purpose", "version", "locale", "text_digest", "contract_digest", "expected_generation", "request_id"}
    if (not isinstance(data, dict) or set(data) != required
            or type(data.get("expected_generation")) is not int
            or data["expected_generation"] < 0
            or not all(isinstance(data.get(k), str) for k in required - {"expected_generation"})
            or not 8 <= len(data["request_id"]) <= 80
            or data["action"] not in {"affirmative_grant", "revoke"}):
        raise ConsentDenied("AI_CONSENT_INVALID_REQUEST", 400)
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    states, events, _ = _tables()
    with _transaction(owner) as conn:
        state = _state(conn, owner)
        prior = conn.execute(select(events.c.request_digest).where(
            events.c.owner_id == owner, events.c.request_id == data["request_id"])).scalar_one_or_none()
        if prior:
            if prior != digest:
                raise ConsentDenied("AI_CONSENT_CONFLICT", 409)
            return _public(state)  # replay NEVER resurrects an earlier grant
        if data["expected_generation"] != state["generation"]:
            raise ConsentDenied("AI_CONSENT_CONFLICT", 409)
        grants = dict(state["grants"]) if isinstance(state["grants"], dict) else {}
        if data["action"] == "affirmative_grant":
            from app.services.ai_consent_disclosures import localized_texts
            policy = POLICIES.get(data["version"])
            from app.services.ai_consent_disclosures import LAUNCH_VERSIONS
            if (not policy or localized_texts(policy) is None
                    # Record 43 C-3: an expanded version only while its offer is open.
                    or (_expansion(data["version"]) is not None and not expansion_open(data["version"]))
                    or (LAUNCH_VERSIONS and _expansion(data["version"]) is None
                        and LAUNCH_VERSIONS.get(data["purpose"]) != data["version"])
                    or policy.purpose != data["purpose"]
                    or dict(policy.texts).get(data["locale"]) != data["text_digest"]
                    or data["contract_digest"] != contract_digest(policy)):
                raise ConsentDenied("AI_CONSENT_DISCLOSURE_UNAVAILABLE", 403)
            from app.services import coach_capabilities
            if not coach_capabilities.grant_open(policy):
                # A Coach capability purpose is grantable only when its exact
                # contract is approved in source (default closed).
                raise ConsentDenied("AI_CONSENT_DISCLOSURE_UNAVAILABLE", 403)
            _require_grant_cohort(conn, owner, data["purpose"])
        elif data["purpose"] not in grants:
            raise ConsentDenied("AI_CONSENT_INVALID_REQUEST", 400)
        now = datetime.utcnow()
        record = dict(grants.get(data["purpose"], {}))
        if data["action"] == "affirmative_grant" and _retains_expanded(data, record):
            # Record 43 X-1: a legacy grant over a valid expanded grant that
            # covers it keeps the expanded record. The event below still
            # stores exactly what was sent (the text the user saw).
            pass
        elif data["action"] == "affirmative_grant":
            record = {k: data[k] for k in ("version", "locale", "text_digest", "contract_digest", "action")}
            record.update(state="granted", granted_at=now.isoformat(), revoked_at=None)
        else:
            record.update(state="revoked", revoked_at=now.isoformat())
        grants[data["purpose"]] = record
        generation = state["generation"] + 1
        values = dict(generation=generation, grants=grants, changed_at=now)
        if state["generation"] == 0:
            conn.execute(insert(states).values(owner_id=owner, **values))
        else:
            conn.execute(update(states).where(states.c.owner_id == owner).values(**values))
        # A grant event records the request as sent (identical to the new record
        # for every ordinary grant; the L text under X-1). A revoke event keeps
        # recording the record it revoked.
        audited = data if data["action"] == "affirmative_grant" else record
        conn.execute(insert(events).values(owner_id=owner, request_id=data["request_id"],
            request_digest=digest, generation=generation, purpose=data["purpose"],
            version=audited.get("version", ""), action=data["action"],
            locale=audited.get("locale", ""), text_digest=audited.get("text_digest", ""), contract_digest=audited.get("contract_digest", ""), occurred_at=now))
        return _public(dict(state, **values))


def _retains_expanded(data, record):
    """Record 43 X-1/X-3: an L grant over a valid, unrevoked S grant covering L.

    Never creates or restores S: a revoked or invalid S record does not
    qualify, and the L grant then replaces it like any other grant.
    """
    expansion = _expansion(record.get("version")) if isinstance(record, dict) else None
    return bool(expansion is not None and expansion.legacy == data["version"]
                and covers(record["version"]) and _record_valid(data["purpose"], record))


def generation(owner):
    with _transaction(owner) as conn:
        return _state(conn, owner)["generation"]


def _binding_for(owner, feature, recipient):
    binding = provider_binding(owner, feature)
    if not binding or recipient not in {"bedrock", "openai"}:
        raise ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    authenticated = current_subject()
    if authenticated is not None and authenticated != owner:
        raise ConsentDenied()
    return binding


def provider_binding(owner, feature):
    """Physical composition is explicit; accounting labels confer no consent."""
    operation = current_operation()
    if operation is not None:
        _operation_binding(operation, owner)
        if operation.feature == "menu_extract" and feature == "nutrition":
            return BINDINGS["menu_extract"]
        if operation.feature == "coach" and feature in qualified_coach_helpers(operation):
            return BINDINGS["coach"]
        if operation.feature != feature:
            raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
    return BINDINGS.get(feature)


def qualified_coach_helpers(authority):
    """Source contract capability, not a second consent grant/registry.

    Dispatch still rechecks the original owner, generation, exact published
    text, categories and each helper's actual recipient/model under D1's lock.
    Memory, summaries and nested plan generation cannot be added by a tuple.
    """
    if not isinstance(authority, OperationAuthority) or authority.feature != "coach":
        return ()
    policy = POLICIES.get(authority.version)
    if (policy is None or policy.purpose != BINDINGS["coach"][0]
            or policy.categories != BINDINGS["coach"][1]
            or type(policy.nested_features) is not tuple
            or len(set(policy.nested_features)) != len(policy.nested_features)
            or not set(policy.nested_features) <= {"nutrition", "vision"}):
        return ()
    return policy.nested_features


def _authorize(state, binding, recipient, model):
    purpose, categories = binding
    grants = state["grants"]
    record = grants.get(purpose) if isinstance(grants, dict) else None
    if not _record_valid(purpose, record):
        raise ConsentDenied("AI_CONSENT_REQUIRED")
    policy = POLICIES[record["version"]]
    from app.services.ai_consent_disclosures import localized_texts
    if localized_texts(policy) is None:
        raise ConsentDenied("AI_CONSENT_DISCLOSURE_UNAVAILABLE")
    # Record 43 C-4 / X-5: the binding is checked against the contract the
    # STORED grant is admitted under now (its own, or L for a closed S).
    admitted = POLICIES.get(admitted_version(record["version"]) or "")
    if (admitted is None or admitted.categories != categories
            or (recipient, model) not in policy.recipients
            or (recipient, model) not in admitted.recipients):
        raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")


def preflight(owner, feature, recipient, model):
    """Early refusal before a metered action reserves anything. Authorizes nothing.

    The same purpose/category/recipient/model predicate as ``dispatch``, read
    under the same account lock at the current generation. A pass only means
    the final check could pass now: every physical attempt still goes through
    ``dispatch``, which also fences the generation captured at admission.
    """
    binding = _binding_for(owner, feature, recipient)
    with _transaction(owner) as conn:
        _authorize(_state(conn, owner), binding, recipient, model)


@contextmanager
def dispatch(owner, feature, recipient, payload, expected_generation):
    """Hold cross-process account lock THROUGH the bounded blocking SDK call.

    An acknowledged revoke is ordered after earlier SDK calls and before all
    later calls. Nothing already transmitted can be recalled. Streams are
    deliberately disabled: the SDK lacks a bounded total-duration handoff.
    """
    binding = _binding_for(owner, feature, recipient)
    with _transaction(owner) as conn:
        state = _state(conn, owner)
        operation = current_operation()
        if operation is not None:
            _check_operation(state, operation, conn)
        if state["generation"] != expected_generation:
            raise ConsentDenied("AI_CONSENT_CHANGED")
        _authorize(state, binding, recipient, payload.get("model"))
        from app.services.coach_conversation_scope import require_live_origin
        require_live_origin(conn, owner)
        yield


# ── LP21 operation fencing ─────────────────────────────────────────────────
# An Admission's generation fences ONE physical call. A logical operation
# (first plan, replacement proposal, Nutrition proposal) spans several
# admissions, a durable candidate and a later canonical write. Its authority is
# captured ONCE here and never re-derived: the account generation is
# conservative, so ANY consent mutation after capture (revoke -> regrant is
# g+2) leaves the operation stale for good.

@dataclass(frozen=True)
class OperationAuthority:
    owner: int
    feature: str
    generation: int
    version: str

    def to_context(self):
        return {"owner": self.owner, "feature": self.feature,
                "generation": self.generation, "version": self.version}

    @classmethod
    def from_context(cls, owner, value):
        """The durable form back, for THIS owner only. Missing/corrupt -> stale."""
        if (not isinstance(value, dict)
                or set(value) != {"owner", "feature", "generation", "version"}
                or type(value["owner"]) is not int or value["owner"] != owner
                or value["feature"] not in BINDINGS
                or type(value["generation"]) is not int or value["generation"] <= 0
                or not isinstance(value["version"], str) or not value["version"]):
            raise ConsentDenied("AI_CONSENT_CHANGED")
        return cls(owner, value["feature"], value["generation"], value["version"])


_OPERATION = contextvars.ContextVar("ai_consent_operation", default=None)


def begin_operation(owner, feature, recipient, model):
    """Authorize a NEW logical operation and capture its immutable authority.

    The ``preflight`` predicate, plus the generation and policy version it was
    decided at. Recovery of existing work never calls this: it reuses the
    authority stored with that work.
    """
    original = current_operation()
    if original is not None:
        _operation_binding(original, owner)
        if original.feature != feature:
            raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
    binding = _binding_for(owner, feature, recipient)
    with _transaction(owner) as conn:
        state = _state(conn, owner)
        _authorize(state, binding, recipient, model)
        if original is not None:
            _check_operation(state, original, conn)
            return original
        authority = OperationAuthority(owner, feature, state["generation"],
                                       state["grants"][binding[0]]["version"])
        from app.services import ai_launch
        ai_launch.check_operation_within(conn, state, authority)
        return authority


def begin_independent_operation(owner, feature, recipient, model):
    """``begin_operation`` for a SECOND, separately held purpose authority.

    Adaptive Coach C2: a Coach turn that may touch the saved Nutrition Plan
    needs the owner's own ``nutrition.plan`` grant in addition to the Coach
    one (F-1b). This runs the unmodified ``begin_operation`` predicate with no
    active operation in a copied context, so the active Coach operation is not
    switched, widened or re-authorized, and the new authority confers nothing
    until a caller enters it with ``operation_scope`` or passes it to a fence.
    """
    def capture():
        _OPERATION.set(None)
        return begin_operation(owner, feature, recipient, model)
    return contextvars.copy_context().run(capture)


def begin_selected_operation(owner, legacy_feature, recipient, model):
    """``begin_operation`` for the binding the STORED grant selects (43 C-4).

    Selection (``selected_feature``) and capture happen in ONE account-locked
    transaction, so no grant change can fall between them. The returned
    authority's ``feature`` is the only payload the caller may build: an
    expanded feature (goal / workout data) exactly when the owner holds a
    valid expanded grant AND its switch is open; the legacy feature otherwise.
    Inside an already active operation of the same family, that operation is
    kept (never switched or widened).
    """
    original = current_operation()
    if original is not None:
        family = {legacy_feature} | {e.feature for e in EXPANSIONS.values()
                                     if e.legacy_feature == legacy_feature}
        if original.feature not in family:
            raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
        return begin_operation(owner, original.feature, recipient, model)
    if legacy_feature not in BINDINGS:
        raise ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    with _transaction(owner) as conn:
        state = _state(conn, owner)
        feature = selected_feature(state, legacy_feature)
        binding = _binding_for(owner, feature, recipient)
        _authorize(state, binding, recipient, model)
        authority = OperationAuthority(owner, feature, state["generation"],
                                       state["grants"][binding[0]]["version"])
        from app.services import ai_launch
        ai_launch.check_operation_within(conn, state, authority)
        return authority


@contextmanager
def operation_scope(authority):
    """Every provider admission inside uses ``authority``'s generation."""
    if not isinstance(authority, OperationAuthority):
        raise ConsentDenied("AI_CONSENT_CHANGED")
    token = _OPERATION.set(authority)
    try:
        yield authority
    finally:
        _OPERATION.reset(token)


def current_operation():
    return _OPERATION.get()


def authorize_coach_read(owner, *categories):
    """Use the current Coach disclosure for a bounded owner read."""
    authority = current_operation()
    if authority is None:
        return False
    if type(owner) is not int or owner <= 0:
        raise ConsentDenied()
    _operation_binding(authority, owner)
    if authority.feature != "coach":
        raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
    policy = POLICIES.get(authority.version)
    if (policy is None or policy.purpose != BINDINGS["coach"][0]
            or not set(categories).issubset(policy.categories)):
        return False
    authorize_operation(authority)
    return True


def admission_generation(owner, feature):
    """The generation a new Admission fences on: the operation's, never a newer one."""
    operation = _OPERATION.get()
    if operation is None:
        if feature in NATIVE_OPERATION_FEATURES:
            raise ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
        return generation(owner)
    if operation.owner != owner:
        raise ConsentDenied()
    if operation.feature != feature and not (
            (operation.feature == "menu_extract" and feature == "nutrition")
            or (operation.feature == "coach" and feature in qualified_coach_helpers(operation))):
        raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
    return operation.generation


def _check_operation(state, authority, conn=None):
    if state["generation"] != authority.generation:
        raise ConsentDenied("AI_CONSENT_CHANGED")
    purpose, categories = BINDINGS[authority.feature]
    grants = state["grants"]
    record = grants.get(purpose) if isinstance(grants, dict) else None
    if not _record_valid(purpose, record) or record["version"] != authority.version:
        raise ConsentDenied("AI_CONSENT_REQUIRED")
    admitted = POLICIES.get(admitted_version(record["version"]) or "")
    if admitted is None or admitted.categories != categories:
        # An S operation whose switch closed mid-way stops here (X-5).
        raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
    from app.services.ai_consent_disclosures import localized_texts
    if localized_texts(POLICIES[record["version"]]) is None:
        raise ConsentDenied("AI_CONSENT_DISCLOSURE_UNAVAILABLE")
    if conn is not None:
        from app.services import ai_launch
        ai_launch.check_operation_within(conn, state, authority)


def _operation_binding(authority, owner=None):
    if not isinstance(authority, OperationAuthority):
        # No server-held AI provenance (e.g. a client-authored document).
        raise ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    if authority.feature not in BINDINGS:
        raise ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    if owner is not None and (type(owner) is not int or owner != authority.owner):
        # One account's authority never writes another account's state.
        raise ConsentDenied()
    principal = current_subject()
    if principal is not None and principal != authority.owner:
        raise ConsentDenied()


def authorize_operation(authority):
    """Publication decision with no domain transaction to join (Nutrition review).

    Same account lock as ``mutate``: a revoke acknowledged before this returns
    withholds the result; one acknowledged after it is ordered after a release
    that cannot be recalled. Never call while the request session holds the
    owner row (that is ``fence``'s job).
    """
    _operation_binding(authority)
    with _transaction(authority.owner) as conn:
        _check_operation(_state(conn, authority.owner), authority, conn)


# Bounded wait for the owner row inside a writer's transaction: longer than
# one bounded SDK attempt (30 s) that a same-owner ``dispatch`` may hold, never
# unbounded. Restored afterwards so the caller's own statements are unaffected.
FENCE_LOCK_TIMEOUT = "35000ms"
# Reserved key carrying the proposing operation's authority in a server-written
# Coach pending-confirmation payload (read by keyed access only).
PAYLOAD_AUTHORITY_KEY = "_d1_operation_authority"


def fence(authority, owner, feature=None):
    """Transaction-local fence for ``owner``'s publication/canonical write.

    Runs on the CALLER's ``db.session`` transaction, at the caller's place in
    the repository lock order: it takes the owner row ``FOR NO KEY UPDATE``
    (``plan_owner_lock``'s mode, conflicting with ``mutate``'s ``FOR UPDATE``;
    a no-op re-lock when the caller already holds it), then reads the committed
    consent state in that same READ COMMITTED transaction. The caller must
    perform its write and commit while still holding that lock, so a revoke
    commits either entirely before the decision (the write is refused) or
    entirely after the write. Never opens D1's separate connection, which would
    wait on the caller's own lock. The caller rolls back on denial.
    ``owner`` is the account being written; it must be the authority's.
    ``feature``, when given, is the only purpose whose result this writer
    accepts (a Nutrition authority never writes a Training plan).
    """
    if type(owner) is not int:
        raise ConsentDenied()
    _operation_binding(authority, owner)
    if feature is not None and authority.feature != feature:
        raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
    if not has_app_context():
        raise ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503)
    try:
        conn = db.session.connection()
        if conn.dialect.name != "postgresql":
            raise ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503)
        if conn.execute(text("SELECT current_setting('transaction_isolation')")).scalar_one() != "read committed":
            # A snapshot older than the lock could miss a committed revoke.
            raise ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503)
        _, _, users = _tables()
        previous = conn.execute(text("SELECT current_setting('lock_timeout')")).scalar_one()
        conn.execute(text("SELECT set_config('lock_timeout', :value, true)"),
                     {"value": FENCE_LOCK_TIMEOUT})
        owned = conn.execute(select(users.c.id).where(users.c.id == authority.owner)
                             .with_for_update(key_share=True)).scalar_one_or_none()
        conn.execute(text("SELECT set_config('lock_timeout', :value, true)"),
                     {"value": previous})
        if owned is None:
            raise ConsentDenied()
        state = _state(conn, authority.owner)
    except SQLAlchemyError:
        raise ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503) from None
    _check_operation(state, authority, conn)


def fence_active(owner):
    """``fence`` the ACTIVE operation, if any; outside one, nothing changes.

    For shared writers that also serve first-party/non-AI callers (Coach plan
    tools, pending confirmations, conversation turns): every write made inside
    an ``operation_scope`` is an AI result and is fenced in the caller's
    transaction; a write made outside one is untouched. Call it BEFORE the
    writer's own row locks, where ``lock_plan_owner`` would sit.
    """
    operation = _OPERATION.get()
    if operation is not None:
        fence(operation, owner)
        capabilities = _CAPABILITIES.get()
        if capabilities:
            _fence_capabilities(owner, capabilities)
    return operation


# ── Coach capability authority (#533 / #547 F3) ───────────────────────────
# A capability (Coach Training plan editing, saved Nutrition Plan access) is a
# SEPARATE D1 purpose with its own affirmative grant. It is captured once,
# inside the active Coach operation and at the SAME generation, and never
# re-derived: any consent mutation after capture leaves it stale for good,
# exactly like the operation it belongs to. Registry: ``coach_capabilities``
# (empty -> every capture refuses).

@dataclass(frozen=True)
class CapabilityAuthority:
    owner: int
    capability: str
    purpose: str
    version: str
    generation: int

    def to_context(self):
        return {"owner": self.owner, "capability": self.capability,
                "purpose": self.purpose, "version": self.version,
                "generation": self.generation}

    @classmethod
    def from_context(cls, owner, value, capability):
        """The durable form for THIS owner and capability. Missing/corrupt -> refused."""
        from app.services import coach_capabilities
        spec = coach_capabilities.spec(capability)
        if (spec is None or not isinstance(value, dict)
                or set(value) != {"owner", "capability", "purpose", "version", "generation"}
                or type(value["owner"]) is not int or value["owner"] != owner
                or value["capability"] != capability or value["purpose"] != spec.purpose
                or type(value["generation"]) is not int or value["generation"] <= 0
                or not isinstance(value["version"], str) or not value["version"]):
            raise ConsentDenied("AI_CAPABILITY_CONSENT_REQUIRED")
        return cls(owner, capability, spec.purpose, value["version"], value["generation"])


_CAPABILITIES = contextvars.ContextVar("ai_consent_capabilities", default=())
# Reserved key carrying a proposal's capability authorities (list of contexts).
PAYLOAD_CAPABILITY_KEY = "_d1_capability_authorities"


def _capability_version(state, capability):
    """The owner's current, approved capability grant version, or a refusal."""
    from app.services import coach_capabilities
    spec = coach_capabilities.spec(capability)
    if spec is None:
        raise ConsentDenied("AI_CAPABILITY_UNAVAILABLE")
    grants = state["grants"]
    record = grants.get(spec.purpose) if isinstance(grants, dict) else None
    if not _record_valid(spec.purpose, record):
        raise ConsentDenied("AI_CAPABILITY_CONSENT_REQUIRED")
    if not coach_capabilities.version_open(capability, POLICIES[record["version"]]):
        raise ConsentDenied("AI_CAPABILITY_UNAVAILABLE")
    if spec.requires_nutrition_plan_grant:
        purpose = BINDINGS["nutrition_plan"][0]
        nutrition = grants.get(purpose)
        if not _record_valid(purpose, nutrition):
            raise ConsentDenied("AI_CONSENT_REQUIRED")
    return record["version"]


def _check_capability(state, authority):
    if not isinstance(authority, CapabilityAuthority):
        raise ConsentDenied("AI_CAPABILITY_CONSENT_REQUIRED")
    if state["generation"] != authority.generation:
        raise ConsentDenied("AI_CONSENT_CHANGED")
    if _capability_version(state, authority.capability) != authority.version:
        raise ConsentDenied("AI_CAPABILITY_CONSENT_REQUIRED")


def capture_capability(owner, capability):
    """Capture ``capability`` for the ACTIVE Coach operation, or refuse.

    Never outside a Coach operation, never for another owner, and only at the
    operation's own generation (``_check_operation`` proves it unchanged).
    Account-independent closure is decided before any database access.
    """
    from app.services import coach_capabilities
    if not coach_capabilities.source_open(capability):
        raise ConsentDenied("AI_CAPABILITY_UNAVAILABLE")
    operation = current_operation()
    if operation is None or operation.feature != "coach":
        raise ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    _operation_binding(operation, owner)
    with _transaction(owner) as conn:
        state = _state(conn, owner)
        _check_operation(state, operation, conn)
        version = _capability_version(state, capability)
        authority = CapabilityAuthority(owner, capability, coach_capabilities.SPECS[capability].purpose,
                                        version, state["generation"])
    note_coach_capability_use(capability)
    return authority


_CAPABILITY_USE_ATTR = "_ai_consent_turn_capabilities"


def note_coach_capability_use(capability):
    """Coach conversations Phase 1: which capabilities THIS request's turn
    captured, so its persisted rows carry the domain authority they relied on
    (conversation-context replay requires it to still be granted)."""
    from flask import g, has_request_context
    if has_request_context():
        used = set(getattr(g, _CAPABILITY_USE_ATTR, ()) or ())
        used.add(capability)
        setattr(g, _CAPABILITY_USE_ATTR, frozenset(used))


def turn_capabilities_used():
    from flask import g, has_request_context
    if not has_request_context():
        return frozenset()
    return frozenset(getattr(g, _CAPABILITY_USE_ATTR, ()) or ())


@contextmanager
def capability_scope(*authorities):
    """Canonical writes inside also fence these capabilities (``fence_active``)."""
    operation = current_operation()
    for authority in authorities:
        if (not isinstance(authority, CapabilityAuthority) or operation is None
                or authority.owner != operation.owner
                or authority.generation != operation.generation):
            raise ConsentDenied("AI_CAPABILITY_CONSENT_REQUIRED")
    token = _CAPABILITIES.set(tuple(authorities))
    try:
        yield authorities
    finally:
        _CAPABILITIES.reset(token)


def active_capability(owner, capability):
    """The active scope's authority for ``capability`` and ``owner``, or None."""
    for authority in _CAPABILITIES.get():
        if authority.owner == owner and authority.capability == capability:
            return authority
    return None


def active_capabilities():
    return _CAPABILITIES.get()


def _fence_capabilities(owner, capabilities):
    """In the caller's transaction, AFTER ``fence`` locked the owner row."""
    if not has_app_context():
        raise ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503)
    try:
        conn = db.session.connection()
        if conn.dialect.name != "postgresql":
            raise ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503)
        state = _state(conn, owner)
    except SQLAlchemyError:
        raise ConsentDenied("AI_CONSENT_AUTHORITY_UNAVAILABLE", 503) from None
    for authority in capabilities:
        if authority.owner != owner:
            raise ConsentDenied()
        _check_capability(state, authority)


def fence_capabilities(owner, *authorities):
    """``fence``'s capability half, for writers that call ``fence`` directly.

    Must run in the caller's transaction AFTER ``fence`` took the owner row.
    """
    if not authorities:
        raise ConsentDenied("AI_CAPABILITY_CONSENT_REQUIRED")
    _fence_capabilities(owner, authorities)


def authorize_capabilities(*authorities):
    """Publication-time recheck with no domain transaction to join."""
    operation = current_operation()
    if operation is None:
        raise ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    with _transaction(operation.owner) as conn:
        state = _state(conn, operation.owner)
        _check_operation(state, operation, conn)
        for authority in authorities:
            if authority.owner != operation.owner:
                raise ConsentDenied()
            _check_capability(state, authority)


def _offered_policy(purpose):
    """The launched policy a client is shown for ``purpose``, or None.

    Exactly the ``available_disclosures`` rule (D-2 included): a purpose whose
    launched contract is not published offers nothing to grant.
    """
    from app.services import coach_capabilities
    from app.services.ai_consent_disclosures import LAUNCH_VERSIONS, localized_texts
    policy = POLICIES.get(LAUNCH_VERSIONS.get(purpose))
    if policy is None or policy.purpose != purpose or localized_texts(policy) is None:
        return None
    for capability, capability_spec in coach_capabilities.SPECS.items():
        if capability_spec.purpose == purpose and not coach_capabilities.version_open(
                capability, policy):
            return None
    return policy


def capability_request_open(owner, capability):
    """Whether THIS owner may be offered a review of ``capability`` now (#533 D-1).

    True only when every one of these holds; anything else, including an
    outage, is False (fail closed). It never grants, writes or raises:

    * ``capability`` is a registered spec whose launched contract is open
      (``coach_capabilities.version_open``: approved, launched, published);
    * an ACTIVE Coach operation exists for ``owner`` and is still valid at
      its own generation (``_check_operation``: unchanged generation and the
      same Coach grant), so a consent change mid-turn retires the request;
    * the capability is NOT already in effect: at least one of its own grant
      (at the launched version) or, for Nutrition, the owner's separate
      ``nutrition.plan`` grant is missing. A granted capability is never
      requested again;
    * every missing purpose is itself offered (its launched contract is
      published) and grantable for this account (``_require_grant_cohort``,
      the same gate ``mutate`` applies), so the client's Allow can succeed.
    """
    from app.services import coach_capabilities
    capability_spec = coach_capabilities.spec(capability)
    if capability_spec is None or not coach_capabilities.source_open(capability):
        return False
    launched = _offered_policy(capability_spec.purpose)
    if launched is None:
        return False
    operation = current_operation()
    if (not isinstance(operation, OperationAuthority) or operation.feature != "coach"
            or type(owner) is not int or operation.owner != owner):
        return False
    try:
        _operation_binding(operation, owner)
        with _transaction(owner) as conn:
            state = _state(conn, owner)
            _check_operation(state, operation, conn)
            grants = state["grants"] if isinstance(state["grants"], dict) else {}
            missing = []
            record = grants.get(capability_spec.purpose)
            if not (_record_valid(capability_spec.purpose, record)
                    and record["version"] == launched.version):
                missing.append(capability_spec.purpose)
            if capability_spec.requires_nutrition_plan_grant:
                nutrition = BINDINGS["nutrition_plan"][0]
                if not _record_valid(nutrition, grants.get(nutrition)):
                    if _offered_policy(nutrition) is None:
                        return False
                    missing.append(nutrition)
            if not missing:
                return False
            for purpose in missing:
                _require_grant_cohort(conn, owner, purpose)
            return True
    except ConsentDenied:
        return False


def authorize_active():
    """``authorize_operation`` for the active operation, if any (publication)."""
    operation = _OPERATION.get()
    if operation is not None:
        authorize_operation(operation)
    return operation


MENU_DOCUMENT_SCOPE = "public_https_menu_pdf"
MENU_OCR_SCOPE = "public_https_menu_ocr"


def menu_media_available(scope):
    """Only a QR operation bound to a registered disclosure can offer media."""
    authority = current_operation()
    if authority is None or authority.feature != "menu_extract":
        return False
    policy = POLICIES.get(authority.version)
    return policy is not None and scope in policy.external_scopes


@contextmanager
def menu_source_dispatch(*, media_scope=None):
    """QR-only, public HTTPS/text acquisition under the original generation.

    The credential-free fetch worker retains DNS/peer/redirect/size/deadline
    protections. The contract must explicitly approve contacting public menu
    websites; this scope never authorizes FatSecret/proxies or image/OCR work.
    Legacy first-party acquisition is unchanged and cannot open an AI endpoint.
    """
    authority = current_operation()
    if media_scope is not None and not menu_media_available(media_scope):
        raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
    if authority is None:
        yield
        return
    _operation_binding(authority)
    if authority.feature != "menu_extract":
        raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
    with _transaction(authority.owner) as conn:
        _check_operation(_state(conn, authority.owner), authority, conn)
        if "public_https_menu_source" not in POLICIES[authority.version].external_scopes:
            raise ConsentDenied("AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE")
        yield


# Internal staged AI candidates (first-plan GENERATED row, replacement
# proposal) carry the authority they were produced under, in the SAME text
# column, so recovery and confirmation fence on the original generation
# without a schema change. Never projected to a client.
_CANDIDATE_DOMAIN = "axisai/d1-operation-candidate/v1"


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def bind_candidate(authority, document_text):
    """The staged text: the EXACT document bytes plus their operation authority."""
    if not isinstance(authority, OperationAuthority):
        raise ConsentDenied("AI_CONSENT_CHANGED")
    if not isinstance(document_text, str) or not isinstance(json.loads(document_text), dict):
        raise ValueError("candidate document must be a JSON object")
    return _canonical({"domain": _CANDIDATE_DOMAIN, "authority": authority.to_context(),
                       "document": document_text})


def unbind_candidate(owner, stored):
    """``(authority, document_text)``; legacy/foreign/corrupt material is stale."""
    try:
        envelope = json.loads(stored)
    except (TypeError, ValueError):
        raise ConsentDenied("AI_CONSENT_CHANGED") from None
    if (not isinstance(envelope, dict)
            or set(envelope) != {"domain", "authority", "document"}
            or envelope["domain"] != _CANDIDATE_DOMAIN
            or not isinstance(envelope["document"], str)):
        raise ConsentDenied("AI_CONSENT_CHANGED")
    return OperationAuthority.from_context(owner, envelope["authority"]), envelope["document"]


def memory_available(owner):
    # Summary dispatch is deliberately unqualified in this release. Even a
    # stored or signed PA06 record cannot enable optional personalization.
    if "summary" not in BINDINGS:
        return False
    try:
        with _transaction(owner) as conn:
            state = _state(conn, owner)
            grants = state["grants"]
            return isinstance(grants, dict) and _record_valid("ai.memory", grants.get("ai.memory"))
    except ConsentDenied:
        return False


def stream_dispatch(*args, **kwargs):
    # No bounded total-duration transport handoff has been qualified. This
    # remains closed even if ordinary blocking sharing permission exists.
    raise ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")


# ── Coach conversations Phase 1: conversation-context replay authority ──────
#: Any revoke (of any purpose) or any change of the Coach purpose itself ends
#: the replay epoch: rows recorded at an earlier generation are never sent to
#: a provider again. Granting an additional capability does not.
@dataclass(frozen=True)
class ReplayAuthority:
    cutoff_generation: int
    granted_capabilities: frozenset


def conversation_replay_authority(owner):
    """Current epoch cutoff + currently granted capabilities, for the ACTIVE
    Coach operation of ``owner`` (re-checked under the account lock).

    Refuses (``ConsentDenied``) outside a valid Coach operation; the caller
    then replays nothing. Never grants, writes or widens anything.
    """
    operation = current_operation()
    if (not isinstance(operation, OperationAuthority) or operation.feature != "coach"
            or type(owner) is not int or operation.owner != owner):
        raise ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    _operation_binding(operation, owner)
    from sqlalchemy import func, or_
    from app.services import coach_capabilities
    _, events, _ = _tables()
    with _transaction(owner) as conn:
        state = _state(conn, owner)
        _check_operation(state, operation, conn)
        cutoff = conn.execute(select(func.max(events.c.generation)).where(
            events.c.owner_id == owner,
            or_(events.c.action == "revoke",
                events.c.purpose == BINDINGS["coach"][0]))).scalar_one_or_none()
        granted = set()
        for capability in coach_capabilities.SPECS:
            try:
                _capability_version(state, capability)
                if capability == coach_capabilities.NUTRITION_PLAN_ACCESS:
                    purpose = BINDINGS["nutrition_plan"][0]
                    grant = state["grants"].get(purpose) or {}
                    _check_operation(state, OperationAuthority(
                        owner, "nutrition_plan", state["generation"], grant.get("version")), conn)
            except ConsentDenied:
                continue
            granted.add(capability)
        return ReplayAuthority(int(cutoff or 0), frozenset(granted))
