"""Bounded conversation context for one Coach turn (AI_COACH_CONVERSATION_CONTEXT).

Coach conversations Phase 1 (#547 c7303802308 FD-2/FD-3; contract §6).
Separate from optional AI Memory: no summary, no ``ai.memory`` grant, no
``AI_MEMORY_ENABLED``. Deterministic, no model call. What may reach the
provider is the turn's OWN conversation only, and within it only exchanges

* whose both rows carry a valid conversation-context signature
  (``coach_memory_provenance.context_rows``: owner, conversation, row, role,
  kind, generation and capabilities bound to the exact text);
* recorded at or after the account's replay epoch (no revoke of any purpose
  and no change of the Coach purpose since, ``ai_consent.conversation_replay_authority``,
  read under the account lock and re-checked against the active operation);
* whose turn used no capability that is not granted NOW (saved Training plan /
  Nutrition plan access).

Display-only server copy (proposal / clarification / applied text) is never
replayed: a fixed marker line stands in for it. A live Training
clarification bound to this conversation adds only its domain, operation and
missing field names. Anything that cannot be established is excluded; the
turn then simply runs with less (or no) history.

Budget: 2000 estimated tokens (len // 4), ≤ 8 messages, whole user+assistant
exchanges newest first, never split; the newest exchange always fits because
each row is capped (user 2000 chars, assistant 1500 chars). The provider input
reducer (``ai_input_budget.history_reducer``) still drops whole pairs first.
"""
from flask import current_app

from app.services.coach_memory_provenance import NUTRITION_CLARIFICATION_KINDS

FLAG_KEY = "AI_COACH_CONVERSATION_CONTEXT"
CONTEXT_HISTORY_ESTIMATED_TOKENS = 2000
MAX_HISTORY_MESSAGES = 8
ASSISTANT_CHAR_LIMIT = 1500
USER_CHAR_LIMIT = 2000
FETCH_LIMIT = 40

MARKERS = {
    "proposal": ("[server] The app showed the user a proposed change with Confirm/Cancel "
                 "buttons. Nothing is applied unless the user confirms it."),
    "applied": "[server] A change the user confirmed was applied.",
    "clarification": "[server] Asked the user for missing details of a plan change.",
    "other": "[server] A server message was shown to the user.",
}


def enabled():
    return bool(current_app.config.get(FLAG_KEY, False))


def _estimate(text):
    from app.services.memory_manager import estimate_tokens
    return estimate_tokens(text)


def _cap(text, limit):
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "…"


def _allowed(item, authority):
    return (item.generation >= authority.cutoff_generation
            and set(item.capabilities) <= set(authority.granted_capabilities))


def _render(item):
    if item.row.role == "user" and item.kind == "user":
        return {"role": "user", "content": _cap(item.row.content, USER_CHAR_LIMIT)}
    if item.row.role == "assistant" and item.kind == "reply":
        return {"role": "assistant", "content": _cap(item.row.content, ASSISTANT_CHAR_LIMIT)}
    if item.row.role == "assistant" and item.kind in NUTRITION_CLARIFICATION_KINDS:
        from app.services.coach_capabilities import NUTRITION_PLAN_ACCESS
        if NUTRITION_PLAN_ACCESS not in item.capabilities:
            return None
        operation, field = NUTRITION_CLARIFICATION_KINDS[item.kind]
        return {"role": "assistant", "content": (
            f"[server] Asked for missing details (domain=nutrition_plan; "
            f"operation={operation}; missing={field}).")}
    if item.row.role == "assistant" and item.kind in MARKERS:
        return {"role": "assistant", "content": MARKERS[item.kind]}
    return None


def _clarification_detail(owner_id):
    """Domain/operation/missing fields of the LIVE clarification bound here."""
    try:
        from app.services.coach_plan_tools import clarifications
        return clarifications.structured_marker(owner_id)
    except Exception:
        return None


def build_window(conversation):
    """OpenAI-format history (oldest first) for ``conversation``, or ``[]``."""
    if conversation is None or not enabled():
        return []
    from app.models import CoachMessage
    from app.services import ai_consent
    from app.services.coach_capabilities import TRAINING_PLAN_WRITE
    from app.services.coach_memory_provenance import context_rows
    owner_id = conversation.user_id
    try:
        authority = ai_consent.conversation_replay_authority(owner_id)
    except ai_consent.ConsentDenied:
        return []
    rows = (CoachMessage.query
            .filter(CoachMessage.conversation_id == conversation.id)
            .order_by(CoachMessage.id.desc())
            .limit(FETCH_LIMIT).all())
    rows.reverse()  # oldest first
    verified = {item.row.id: item for item in context_rows(conversation, rows)}
    exchanges = []
    for index in range(len(rows) - 1):
        user_row, reply_row = rows[index], rows[index + 1]
        if user_row.role != "user" or reply_row.role != "assistant":
            continue
        user_item, reply_item = verified.get(user_row.id), verified.get(reply_row.id)
        if user_item is None or reply_item is None:
            continue
        if not (_allowed(user_item, authority) and _allowed(reply_item, authority)):
            continue
        if user_item.generation != reply_item.generation:
            continue
        rendered = (_render(user_item), _render(reply_item))
        if None in rendered:
            continue
        dependencies = set(user_item.capabilities) | set(reply_item.capabilities)
        exchanges.append((reply_item.kind, list(rendered), dependencies))
    if not exchanges:
        return []
    kind, newest, dependencies = exchanges[-1]
    if kind == "clarification" and TRAINING_PLAN_WRITE in authority.granted_capabilities:
        detail = _clarification_detail(owner_id)
        if detail:
            newest[1] = dict(newest[1], content=f"{newest[1]['content']} {detail}")
            dependencies.add(TRAINING_PLAN_WRITE)
    selected, used = [], 0
    for _kind, pair, dependencies in reversed(exchanges):
        cost = sum(_estimate(message["content"]) for message in pair)
        if selected and (used + cost > CONTEXT_HISTORY_ESTIMATED_TOKENS
                         or 2 * (len(selected) + 1) > MAX_HISTORY_MESSAGES):
            break
        if not selected and cost > CONTEXT_HISTORY_ESTIMATED_TOKENS:
            break  # unreachable with the per-row caps; fail closed regardless
        selected.append(pair)
        used += cost
        # A subsequent model reply can reflect private facts from the
        # replayed messages even when it makes no new domain tool calls.
        for capability in dependencies:
            ai_consent.note_coach_capability_use(capability)
    return [message for pair in reversed(selected) for message in pair]
