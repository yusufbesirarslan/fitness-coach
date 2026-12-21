"""The one profile value a Pump Check comparison may send (WS-C 42, G-1..G-5)."""

from app.extensions import db
from app.models import User
from app.services import account_profile, ai_consent, health_consent
from app.services.mobile_pump_check_comparisons.analysis import (
    DISCLOSURE_VERSION,
    FEATURE,
    PURPOSE,
)

BINDING = (PURPOSE, ("fitness_image", "fitness_context", "personal_free_text",
                     "fitness_preferences"))


def has_scope(authority):
    """Whether this exact operation's disclosure covers the saved goal."""
    return (isinstance(authority, ai_consent.OperationAuthority)
            and authority.feature == FEATURE
            and authority.version == DISCLOSURE_VERSION
            and ai_consent.BINDINGS.get(FEATURE) == BINDING)


def load(owner):
    """The closed goal token, read at dispatch, or None when it may not be sent.

    A comparison works without it: no saved or recognised goal, or a disclosure
    without ``fitness_preferences``, sends the same comparison with no goal.
    """
    authority = ai_consent.current_operation()
    if authority is None:
        return None
    if authority.owner != owner or authority.feature != FEATURE:
        raise ai_consent.ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    if not has_scope(authority):
        return None
    if health_consent.current_generation() is None:
        raise health_consent.HealthConsentDenied()
    ai_consent.authorize_operation(authority)
    try:
        stored = db.session.query(User.goal).filter(User.id == owner).scalar()
        return account_profile.goal_token(stored)
    finally:
        db.session.rollback()
