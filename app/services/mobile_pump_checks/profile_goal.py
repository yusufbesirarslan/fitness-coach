"""Projection of the one profile value permitted by Pump Check v2."""

from app.extensions import db
from app.models import User
from app.services import account_profile, ai_consent, ai_launch, health_consent

FEATURE = "vision_goal"
VERSION = "v12-pump-check-analysis-v2"
BINDING = ("pump_check.analysis",
           ("fitness_image", "fitness_context", "personal_free_text", "fitness_preferences"))



def has_scope(authority):
    return (authority is not None and authority.feature == FEATURE
            and authority.version == VERSION and ai_consent.BINDINGS.get(FEATURE) == BINDING)


def require_scope(authority, owner):
    select = getattr(ai_launch, "select_operation_feature", None)
    if (not has_scope(authority) or authority.owner != owner or select is None
            or select(owner, "vision") != FEATURE):
        raise ai_consent.ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    if health_consent.current_generation() is None:
        raise health_consent.HealthConsentDenied()
    ai_consent.authorize_operation(authority)


def load(owner):
    authority = ai_consent.current_operation()
    if authority is None:
        return None
    if authority.feature == "vision":
        select = getattr(ai_launch, "select_operation_feature", None)
        if select is not None and (authority.owner != owner or select(owner, "vision") != "vision"):
            raise ai_consent.ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
        return None
    require_scope(authority, owner)
    try:
        stored = db.session.query(User.goal).filter(User.id == owner).scalar()
        return account_profile.goal_token(stored)
    finally:
        db.session.rollback()
