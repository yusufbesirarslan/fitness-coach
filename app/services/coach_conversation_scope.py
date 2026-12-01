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
  always applies; the conversation check only while
  ``FITX_COACH_CONVERSATIONS_ENABLED`` is ON (legacy account-wide semantics
  otherwise). A legacy unbound row never inherits whichever conversation is
  open now: while enforced it is STALE, and the caller invalidates it.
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
_EXISTS_CACHE = "_coach_conversation_exists_cache"
_ELSEWHERE = "_coach_conversation_pending_elsewhere"


@dataclass(frozen=True)
class ConversationBinding:
    owner: int
    conversation_id: int
    generation: object = None  # int | None: the turn's D1 operation generation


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
            "conversation": binding.conversation_id if binding is not None else None,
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


def conversation_exists(owner, conversation_id):
    """Owner-scoped existence (archived counts as existing). Request-cached."""
    if not (_valid_int(owner) and _valid_int(conversation_id)):
        return False
    cache = None
    if has_request_context():
        cache = getattr(g, _EXISTS_CACHE, None)
        if cache is None:
            cache = {}
            setattr(g, _EXISTS_CACHE, cache)
        if (owner, conversation_id) in cache:
            return cache[(owner, conversation_id)]
    from app.extensions import db
    from app.models import CoachConversation
    found = db.session.query(CoachConversation.id).filter_by(
        id=conversation_id, user_id=owner).first() is not None
    if cache is not None:
        cache[(owner, conversation_id)] = found
    return found


def forget_conversation(owner, conversation_id):
    """Drop a cached existence fact (after a delete in this request)."""
    if has_request_context():
        cache = getattr(g, _EXISTS_CACHE, None)
        if cache is not None:
            cache.pop((owner, conversation_id), None)


def verdict(owner, stored, *, stored_generation=None):
    """CURRENT / OTHER / STALE for pending state stored with ``stored``.

    1. Generation fence (always): inside an operation for ``owner``, a stored
       generation (the stamp's, else ``stored_generation``) that is missing or
       differs from the operation's is STALE (N-FTPC-02).
    2. Not enforced: CURRENT (legacy account-wide pending).
    3. Missing/malformed stamp, another owner, no conversation, or a
       conversation that no longer exists: STALE.
    4. Same conversation as ``current()``: CURRENT, else OTHER.
    5. No ``current()``: CURRENT (the stamped conversation exists).
    """
    stamped = parse(stored)
    live = _operation_generation(owner)
    if live is not None:
        held = stamped["generation"] if (
            stamped is not None and stamped["generation"] is not None) else stored_generation
        if type(held) is not int or held != live:
            return STALE
    if not enforced():
        return CURRENT
    if (stamped is None or stamped["owner"] != owner
            or stamped["conversation"] is None
            or not conversation_exists(owner, stamped["conversation"])):
        return STALE
    binding = current()
    if binding is None or binding.owner != owner:
        return CURRENT
    return CURRENT if stamped["conversation"] == binding.conversation_id else OTHER


def elsewhere(owner, stored, domain):
    """Record that a pending change of ``domain`` waits in another conversation.

    Read by the native transport as ``plan_effects.pending_elsewhere``. Only
    a well-formed stamp of an existing conversation of ``owner`` is kept.
    """
    if domain not in DOMAINS or not has_request_context():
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
    if not value or value[0] != owner:
        return None
    return value[1], value[2]
