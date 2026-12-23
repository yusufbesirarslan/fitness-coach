"""Well-formed ``request_coach_capability`` arguments for tests (Tier 1 F1).

The tool requires four closed-enum slots besides ``capability``; a permission
is offered only for ``capability_request.OFFER_SLOTS``.
"""
from app.services.coach_plan_tools import capability_request


def offer_args(capability, **slots):
    """Arguments of an offer call; ``slots`` overrides single slot values."""
    return {"capability": capability, **capability_request.OFFER_SLOTS, **slots}
