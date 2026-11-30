"""Model L analytics: INACTIVE, source-only decision scaffolding.

Founder product target (#547 c7255836571 F5, c7258476396 F6):
``MODEL_L_DEFAULT_ON_WITH_SETTINGS_OPT_OUT``. Default ON may apply only after
the D4 lawful-basis, E1/G2 vendor, exact notice/event/enum, G5/G7 and
separate activation gates close. Until then nothing here is bound or reached:

* ``MODEL_L_AVAILABLE`` is ``False`` and ``MODEL_L_EVENTS`` / ``ORDINARY`` /
  ``MODEL_L_NOTICE_VERSION`` are empty code constants (no env, config, request
  or flag channel). Binding them is an approval-bound source change.
* Final authority binding S5 (#547 c7271303104 F5/F6) wires this rule, closed:
  ``emit`` calls ``source_open`` first (no DB read while closed) and
  ``decide`` before staging; ``dispatch`` re-calls ``decide`` before any send.
  The AST gate (``tests/test_final_binding_model_l_wiring.py``) admits only
  those importers plus the store and the owner Settings transport. Capture
  stays OFF (``FITX_PRODUCT_ANALYTICS_ENABLED`` default 0).
* The durable owner objection and the per-owner effective-notice record live
  in ``product_analytics_preference`` (migration ``47742cf2ff11``, founder
  approved in principle), owned by ``preference``, the only importer of this
  module; ``preference.owner_state`` builds ``OwnerState``. Nothing at runtime
  imports ``preference`` either.

``decide`` is the one pure rule a future wiring must call before recording or
enqueuing a Model L event. Its order is the contract:

1. source closed;
2. device-side (client) variants never qualify;
3. only an exact allowlisted server event AND exact property variant
   classified ``ordinary`` qualifies (health-adjacent or unclassified
   variants never do);
4. unknown owner state fails closed;
5. an owner objection refuses, whatever any other grant says (a Model C
   opt-in grant never overrides an L objection);
6. the current notice must be effective for this owner;
7. no event that occurred before the notice took effect (no retroactive use);
8. no capture while an erasure for the owner is pending;
9. no capture unless raw retention, including copies and deletion lag, is
   bounded at or below ``MAX_RAW_RETENTION_DAYS``.

Silence, a Privacy Policy acknowledgement or Terms acceptance is never an
affirmative consent and never a Model C grant; this module never creates one.
"""
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType

from .catalog import SERVER_EVENTS
from .longitudinal import raw_ceiling_days

MODEL_L_AVAILABLE = False
# Exact future allowlist (server events only), approval-bound. EMPTY.
MODEL_L_EVENTS = frozenset()
# event -> frozenset of exact property variants (each a frozenset of
# ``(key, enum value)`` pairs; an event without properties lists
# ``frozenset()``). Only a listed variant of a listed event qualifies (F4: the
# candidate allowlist is per exact enum variant). EMPTY; binding is step S6.
MODEL_L_VARIANTS = MappingProxyType({})
# event -> "ordinary" for every allowlisted event; anything else excluded. EMPTY.
ORDINARY = MappingProxyType({})
# The exact approved bilingual Model L notice version. NONE.
MODEL_L_NOTICE_VERSION = None
# Founder: raw analytics data at most 90 days, including copies and deletion lag.
# EFFECTIVE while no longitudinal budget is accepted (``longitudinal.ACCEPTED``
# is None; #547 c7275400046 superseded the target, not this guard).
MAX_RAW_RETENTION_DAYS = 90

ELIGIBLE = "eligible"
CLOSED = "closed"
DEVICE_VARIANT = "device_variant_excluded"
NOT_ALLOWLISTED = "event_not_allowlisted"
NOT_ORDINARY = "variant_not_ordinary"
STATE_UNKNOWN = "owner_state_unknown"
OBJECTED = "owner_objected"
NOTICE_NOT_EFFECTIVE = "notice_not_effective"
RETROACTIVE = "before_notice"
ERASURE_PENDING = "erasure_pending"
RETENTION_UNBOUNDED = "retention_unbounded"


@dataclass(frozen=True)
class OwnerState:
    """What the durable store (``preference.owner_state``) proves for one owner.

    ``objected`` None means unknown and refuses. ``notice_version`` and
    ``notice_effective_at`` describe the Model L notice this owner was given.
    """
    objected: bool | None
    notice_version: str | None
    notice_effective_at: datetime | None
    erasure_pending: bool


def source_open(event):
    """Pure, DB-free pre-check for emitters: could ``event`` ever qualify?

    False while the source is closed, so a closed emitter reads nothing."""
    return bool(MODEL_L_AVAILABLE and MODEL_L_NOTICE_VERSION is not None
                and event in MODEL_L_EVENTS and event in SERVER_EVENTS)


def _variant(properties):
    if properties is None:
        properties = {}
    if type(properties) is not dict or not all(
            type(key) is str and type(value) is str for key, value in properties.items()):
        return None
    return frozenset(properties.items())


def decide(event, owner, *, occurred_at, source, raw_retention_days, properties=None,
           model_c_granted=False):
    """The reason code for one candidate Model L event; ``ELIGIBLE`` or a refusal.

    ``properties`` is the event's closed enum property set; only an exact
    allowlisted variant qualifies. ``model_c_granted`` is accepted only to make
    precedence explicit: it never changes the answer (an objection still
    refuses; no grant is required).
    """
    del model_c_granted  # deliberately irrelevant to Model L
    if not MODEL_L_AVAILABLE:
        return CLOSED
    if source != "server":
        return DEVICE_VARIANT
    if event not in MODEL_L_EVENTS or event not in SERVER_EVENTS:
        return NOT_ALLOWLISTED
    variant = _variant(properties)
    if variant is None or variant not in MODEL_L_VARIANTS.get(event, frozenset()):
        return NOT_ALLOWLISTED
    if ORDINARY.get(event) != "ordinary":
        return NOT_ORDINARY
    if not isinstance(owner, OwnerState) or type(owner.objected) is not bool:
        return STATE_UNKNOWN
    if owner.objected:
        return OBJECTED
    if (MODEL_L_NOTICE_VERSION is None or owner.notice_version != MODEL_L_NOTICE_VERSION
            or not isinstance(owner.notice_effective_at, datetime)):
        return NOTICE_NOT_EFFECTIVE
    if (not isinstance(occurred_at, datetime)
            or (occurred_at.tzinfo is None) != (owner.notice_effective_at.tzinfo is None)
            or occurred_at < owner.notice_effective_at):
        return RETROACTIVE
    if owner.erasure_pending is not False:
        return ERASURE_PENDING
    if (type(raw_retention_days) is not int or raw_retention_days <= 0
            or raw_retention_days > raw_ceiling_days(MAX_RAW_RETENTION_DAYS)):
        return RETENTION_UNBOUNDED
    return ELIGIBLE
