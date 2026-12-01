"""The request's selected Coach conversation and the binding of pending state.

Coach conversations Phase 1 (#547 c7303802308, contract §7). One frozen
interface shared by the conversation core (WS-A) and the confirmation layer
(WS-B). It never grants anything: a binding only NARROWS where existing
pending state may be shown or executed.

* ``scope(binding)`` is entered by the native route / pipeline for one turn
  (or one direct confirmation), so every writer staging pending state can
  ``stamp()`` it and every reader can ask ``verdict``.
* ``stamp()`` is the durable form stored under ``PAYLOAD_KEY`` in a proposal
  ``command_payload``, a ``PendingAction.payload`` or a clarification record.
* ``verdict`` decides CURRENT / OTHER / STALE. The generation fence (N-FTPC-02)
  always applies. Bound state is quarantined on flag rollback. While
  enabled, unbound state is stale and cannot inherit the selected chat.
"""
import contextvars
from contextlib import contextmanager
from dataclasses import dataclass

from flask import current_app, g, has_app_context, has_request_context

PAYLOAD_KEY = "_coach_conversation"
CURRENT, OTHER, STALE = "current", "other", "stale"
DOMAINS = frozenset({"training_plan", "nutrition_plan", "log"})

FLAG_KEY = "FITX_COACH_CONVERSATIONS_ENABLED"

_STAMP_KEYS = frozenset({"owner", "conversation", "generation"})
_ELSEWHERE = "_coach_conversation_pending_elsewhere"


@dataclass(frozen=True)
class ConversationBinding:
    owner: int
    conversation_id: int
    generation: object = None  # int | None: the turn's D1 operation generation
    managed: bool = True


_CURRENT = contextvars.ContextVar("coach_conversation_binding", default=None)


def enforced():
    if not has_app_context():
        return False
    return bool(current_app.config.get(FLAG_KEY, False))


def current():
    return _CURRENT.get()


@contextmanager
def scope(binding):
    if not isinstance(binding, ConversationBinding):
        raise TypeError("ConversationBinding required")
    token = _CURRENT.set(binding)
    try:
        yield binding
    finally:
        _CURRENT.reset(token)


def _operation_generation(owner=None):
    from app.services import ai_consent
    operation = ai_consent.current_operation()
    if operation is None:
        return None
    if owner is not None and operation.owner != owner:
        return None
    return operation.generation


def stamp():
    """Durable binding of state staged NOW, or ``None`` outside a turn."""
    binding = current()
    from app.services import ai_consent
    operation = ai_consent.current_operation()
    if binding is None and operation is None:
        return None
    owner = binding.owner if binding is not None else operation.owner
    generation = None
    if operation is not None and operation.owner == owner:
        generation = operation.generation
    return {"owner": owner,
            "conversation": binding.conversation_id if binding is not None and binding.managed else None,
            "generation": generation}


def _valid_int(value):
    return type(value) is int and value > 0


def parse(stored):
    """The stored stamp, or ``None`` when absent/malformed."""
    if not isinstance(stored, dict) or set(stored) != _STAMP_KEYS:
        return None
    if not _valid_int(stored["owner"]):
        return None
    if stored["conversation"] is not None and not _valid_int(stored["conversation"]):
        return None
    if stored["generation"] is not None and (
            type(stored["generation"]) is not int or stored["generation"] < 0):
        return None
    return stored


def bound_conversation(stored):
    """The origin conversation row id of a well-formed stamp, else ``None``."""
    parsed = parse(stored)
    return None if parsed is None else parsed["conversation"]


def require_live_origin(conn, owner):
    """Check the active turn under an owner lock already held on this connection."""
    binding = current()
    if binding is None:
        return
    from sqlalchemy import select
    from app.models import CoachConversation
    from app.services.ai_consent import CoachConversationDeleted
    row = conn.execute(select(CoachConversation.id).where(
        CoachConversation.user_id == owner,
        CoachConversation.id == binding.conversation_id)).scalar_one_or_none()
    if binding.owner != owner or row is None:
        raise CoachConversationDeleted()


def conversation_exists(owner, conversation_id):
    """Owner-scoped existence. Archived conversations still exist."""
    if not (_valid_int(owner) and _valid_int(conversation_id)):
        return False
    from app.extensions import db
    from app.models import CoachConversation
    return db.session.query(CoachConversation.id).filter_by(
        id=conversation_id, user_id=owner).first() is not None


def verdict(owner, stored, *, stored_generation=None):
    """Fence origin and generation without granting authority to act."""
    stamped = parse(stored)
    if stored is not None and (stamped is None or stamped["owner"] != owner):
        return STALE
    live = _operation_generation(owner)
    if live is not None:
        held = stamped["generation"] if (
            stamped is not None and stamped["generation"] is not None) else stored_generation
        if type(held) is not int or held != live:
            return STALE
    origin = stamped["conversation"] if stamped is not None else None
    if origin is None:
        return STALE if enforced() else CURRENT
    if not enforced():
        return OTHER
    if not conversation_exists(owner, origin):
        return STALE
    binding = current()
    if binding is not None and binding.owner == owner and binding.conversation_id == origin:
        return CURRENT
    return OTHER


def elsewhere(owner, stored, domain):
    """Record that a pending change of ``domain`` waits in another conversation.

    Read by the native transport as ``plan_effects.pending_elsewhere``. Only
    a well-formed stamp of an existing conversation of ``owner`` is kept.
    """
    if not enforced() or domain not in DOMAINS or not has_request_context():
        return
    stamped = parse(stored)
    if (stamped is None or stamped["owner"] != owner or stamped["conversation"] is None
            or not conversation_exists(owner, stamped["conversation"])):
        return
    setattr(g, _ELSEWHERE, (owner, stamped["conversation"], domain))


def pending_elsewhere(owner):
    """``(conversation_row_id, domain)`` recorded by ``elsewhere``, or ``None``."""
    if not has_request_context():
        return None
    value = getattr(g, _ELSEWHERE, None)
    binding = current()
    if (not value or value[0] != owner
            or (binding is not None and binding.owner == owner
                and binding.conversation_id == value[1])):
        return None
    return value[1], value[2]
