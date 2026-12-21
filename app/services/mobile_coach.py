"""Native wire projection of the canonical Coach conversation (LP-09).

NOT a second Coach authority. The conversation is the persisted
`CoachConversation`/`CoachMessage` memory that web `/ask` already writes through
`ai_pipeline.generate_answer` -> `memory_manager.record_turn`, and the history
window is the one web `GET /coach/history` reads (`memory_manager.recent_messages`,
active conversation, newest `HISTORY_LIMIT` rows by id, returned oldest first).
This module only decides what of that record a native client may see:

  * role, text, created_at and the stream `interrupted` marker - nothing else.
    Never the conversation summary (a model-written note that is fed back to the
    model), token accounting, provider usage, the conversation row or the owner.
  * an OPAQUE message identity instead of `CoachMessage.id`. The derivation is
    the one `mobile_nutrition/identity.py` established for ledger rows - a keyed
    digest over (owner, row) under a domain-separated subkey of `SECRET_KEY` -
    so the id is stable, unguessable, carries no row count and is bound to its
    owner: user A's id for row N is not user B's id for row N.

Pure projection plus one owner-scoped read; no provider call and no write.
"""
import base64
import hashlib
import hmac
from datetime import timezone

from app.services import memory_manager


CONTRACT_VERSION = 1

# The same bounded window web `GET /coach/history` serves. Not a pagination
# framework: the Coach has one active conversation per user and the widget
# hydrates from exactly this window, so native reads the same slice.
HISTORY_LIMIT = 50

# Domain separation from every other use of SECRET_KEY (cookies, CSRF, the
# nutrition/training/pump-check identities); the version suffix lets a future
# format be a new label instead of a silent reinterpretation.
_SUBKEY_INFO = b"axisai/mobile-coach/message-id/v1"

# 144 bits, base64url without padding (same width as the sibling identities).
_TOKEN_BYTES = 18


def _subkey(secret):
    material = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    return hmac.new(material, _SUBKEY_INFO, hashlib.sha256).digest()


def message_id(secret, user_id, row_id):
    """The opaque, owner-bound API identity of one persisted Coach message."""
    message = f"{int(user_id)}\x00{int(row_id)}".encode("ascii")
    digest = hmac.new(_subkey(secret), message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:_TOKEN_BYTES]).decode("ascii")


def _iso(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def project_message(row, user_id, secret):
    return {
        "id": message_id(secret, user_id, row.id),
        "role": row.role,
        "text": row.content,
        "created_at": _iso(row.created_at),
        "interrupted": bool(row.interrupted),
    }


def unsaved_message(role, text):
    """A turn message the server produced but could not persist.

    Only reachable when the Coach memory is switched off (`AI_MEMORY_ENABLED=0`)
    or its write failed - the reply is still real, so it is returned, but with
    no identity: `id: null` is the contract's way of saying "this is not in
    your history and the next turn will not see it".
    """
    return {"id": None, "role": role, "text": text, "created_at": None,
            "interrupted": False}


_ABSENT = object()


def turn_payload(recorded_turn, question, answer, user_id, secret,
                 plan_effects=None, conversation=_ABSENT, pending_elsewhere=_ABSENT):
    """``conversation`` / ``pending_elsewhere`` (Coach conversations Phase 1)
    are added only for a request that named a conversation; a legacy request
    gets exactly the pre-Phase-1 body."""
    if recorded_turn is None:
        messages = [unsaved_message("user", question),
                    unsaved_message("assistant", answer)]
    else:
        messages = [project_message(row, user_id, secret) for row in recorded_turn]
    payload = {"contract_version": CONTRACT_VERSION, "messages": messages}
    if plan_effects is not None:
        payload["plan_effects"] = project_plan_effects(
            plan_effects, pending_elsewhere=pending_elsewhere)
    if conversation is not _ABSENT:
        payload["conversation"] = conversation
    return payload


def project_plan_effects(plan_effects, pending_elsewhere=_ABSENT):
    """The additive native plan fact (Adaptive Coach Foundation V1).

    v1 clients ignore unknown keys. Bounded booleans/null plus, only while a
    change is pending, that proposal's opaque owner-scoped id (B2: the handle
    the Confirm/Cancel button sends back). S29: while pending, also the
    change's exact before/after slots (`proposal`, closed shape, see
    `_training_proposal_card`). Never a whole plan, a lineage or a version.
    See docs/MOBILE_COACH.md §Plan effects.
    """
    pending = plan_effects.get("pending_confirmation")
    pending = None if pending is None else pending is True
    proposal_id = plan_effects.get("proposal_id")
    if not (pending and isinstance(proposal_id, str) and proposal_id):
        proposal_id = None
    projected = {
        "training_plan": {
            "changed": plan_effects.get("changed") is True,
            "pending_confirmation": pending,
            "proposal_id": proposal_id,
        },
    }
    card = _training_proposal_card(plan_effects.get("proposal"), proposal_id)
    if card is not None:
        projected["training_plan"]["proposal"] = card
    nutrition = plan_effects.get("nutrition_plan")
    if isinstance(nutrition, dict):
        # C2: additive and present only while the Nutrition boundary is
        # available. The proposal is the server's persisted quote (owner-scoped
        # id, before/after meal, day totals, estimate provenance and notice).
        n_pending = nutrition.get("pending_confirmation")
        n_pending = None if n_pending is None else n_pending is True
        proposal = nutrition.get("proposal") if n_pending else None
        projected["nutrition_plan"] = {
            "changed": nutrition.get("changed") is True,
            "pending_confirmation": n_pending,
            "proposal_id": (proposal or {}).get("proposal_id") if isinstance(proposal, dict) else None,
            "proposal": proposal if isinstance(proposal, dict) else None,
        }
    capability = _capability_request(plan_effects.get("capability_request"))
    if capability is not None:
        projected["capability_request"] = capability
    if pending_elsewhere is not _ABSENT:
        projected["pending_elsewhere"] = pending_elsewhere
    return projected


_CARD_KINDS = frozenset({"replace", "add", "remove", "update_prescription",
                         "move_day"})
_CARD_SLOT_KEYS = frozenset({"exercise", "exercise_id", "sets", "reps"})


def _training_proposal_card(value, proposal_id):
    """S29: exactly ``{"proposal_id", "changes": [change, ...]}`` or None.

    Only for the actionable pending proposal (same id). Each change is
    ``{"kind", "day", "before", "after"}`` (+ ``target_day`` for ``move_day``);
    a slot is exactly ``{"exercise", "exercise_id", "sets", "reps"}``.
    Anything else drops the whole card (the client keeps its text notice).
    """
    if (proposal_id is None or not isinstance(value, dict)
            or set(value) != {"proposal_id", "changes"}
            or value["proposal_id"] != proposal_id):
        return None
    changes = value["changes"]
    if not isinstance(changes, list) or not 1 <= len(changes) <= 12:
        return None
    projected = []
    for change in changes:
        item = _card_change(change)
        if item is None:
            return None
        projected.append(item)
    return {"proposal_id": proposal_id, "changes": projected}


def _card_change(change):
    if not isinstance(change, dict):
        return None
    kind = change.get("kind")
    keys = {"kind", "day", "before", "after"} | (
        {"target_day"} if kind == "move_day" else set())
    if kind not in _CARD_KINDS or set(change) != keys:
        return None
    days = [change["day"]] + ([change["target_day"]] if kind == "move_day" else [])
    if not all(isinstance(d, str) and 0 < len(d) <= 32 for d in days):
        return None
    before, after = change["before"], change["after"]
    shape = {"replace": (True, True), "update_prescription": (True, True),
             "add": (False, True), "remove": (True, False),
             "move_day": (False, False)}[kind]
    slots = []
    for wanted, slot in zip(shape, (before, after)):
        if not wanted:
            if slot is not None:
                return None
            slots.append(None)
            continue
        slot = _card_slot(slot)
        if slot is None:
            return None
        slots.append(slot)
    item = {"kind": kind, "day": change["day"],
            "before": slots[0], "after": slots[1]}
    if kind == "move_day":
        item["target_day"] = change["target_day"]
    return item


def _card_slot(slot):
    if not isinstance(slot, dict) or set(slot) != _CARD_SLOT_KEYS:
        return None
    name, exercise_id = slot["exercise"], slot["exercise_id"]
    sets, reps = slot["sets"], slot["reps"]
    if not isinstance(name, str) or not 0 < len(name) <= 120:
        return None
    if exercise_id is not None and not (isinstance(exercise_id, str)
                                        and 0 < len(exercise_id) <= 64):
        return None
    if sets is not None and (isinstance(sets, bool) or not isinstance(sets, int)
                             or not 1 <= sets <= 50):
        return None
    if reps is not None and not (isinstance(reps, str) and 0 < len(reps) <= 32):
        return None
    return {"exercise": name, "exercise_id": exercise_id,
            "sets": sets, "reps": reps}


def _capability_request(value):
    """#533 D-1: exactly ``{"capability", "purpose"}`` of one registered spec.

    Additive (v1 clients ignore unknown keys) and present only when the turn
    recorded a request the server re-verified; anything else is omitted.
    """
    from app.services import coach_capabilities
    if not isinstance(value, dict) or set(value) != {"capability", "purpose"}:
        return None
    spec = coach_capabilities.spec(value["capability"])
    if spec is None or value["purpose"] != spec.purpose:
        return None
    return {"capability": spec.name, "purpose": spec.purpose}


def history_payload(user_id, secret):
    """The owner's canonical Coach history window, oldest first.

    Scope is the `user_id` argument, which the route takes from the verified
    Bearer principal and from nowhere else.
    """
    _conversation, rows = memory_manager.recent_messages(
        user_id, limit=HISTORY_LIMIT)
    return {
        "contract_version": CONTRACT_VERSION,
        "messages": [project_message(row, user_id, secret) for row in rows],
    }


# ── B2: the native Confirm/Cancel button ────────────────────────────────────
#: Resolved tool statuses → the client's outcome. "replayed" is a retry of a
#: confirm that already applied; to the user it is the same applied change.
_DIRECT_OUTCOMES = {
    "applied": "applied",
    "replayed": "applied",
    "no_op": "unchanged",
    "cancelled": "cancelled",
}
#: The proposal is gone, superseded or no longer matches the plan: answering
#: again cannot help, so these are 409 and not retryable.
_DIRECT_STALE = frozenset({
    "NO_PENDING_CONFIRMATION", "PENDING_CONFIRMATION_STALE",
    "PLAN_STATE_CONFLICT", "UNDO_CONFLICT", "PLAN_NOT_FOUND",
    "IDEMPOTENCY_CONFLICT",
})



#: The tool statuses that mean THIS request resolved the proposal. A replay
#: (Training ``replayed``, Nutrition ``replayed: True``) already recorded it.
_FIRST_RESOLUTION_STATUSES = frozenset({"applied", "no_op", "cancelled"})


def is_first_resolution(result):
    """True only for the request that actually resolved the proposal."""
    return (isinstance(result, dict)
            and result.get("status") in _FIRST_RESOLUTION_STATUSES
            and result.get("replayed") is not True)


def direct_confirmation_response(result, message, plan_effects):
    """``(body, status)`` for a direct Confirm/Cancel; ``body`` is ``None``
    for a refusal, which the route renders as its typed error envelope."""
    outcome = _DIRECT_OUTCOMES.get(result.get("status"))
    if outcome is not None and isinstance(message, str) and message:
        return {
            "contract_version": CONTRACT_VERSION,
            "outcome": outcome,
            "message": message,
            "plan_effects": project_plan_effects(plan_effects),
        }, 200
    error = result.get("error")
    if error == "CAPABILITY_DISABLED":
        return None, 404
    if error == "INVALID_ARGUMENTS":
        return None, 400
    if error in _DIRECT_STALE:
        return None, 409
    return None, 503
