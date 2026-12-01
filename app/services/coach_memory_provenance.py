"""PA06 provenance for reuse of new Coach turns, without a schema migration.

Existing unmarked prose is quarantined in place. HMACs bind an exact message to
its database owner, conversation, id and role. The private bounded index lives
in the existing metadata column; lost/concurrent metadata updates fail closed.
Summary envelopes are signed independently and never rendered as client history.
"""
import hashlib
import hmac
import json
from dataclasses import dataclass
from functools import wraps
from flask import current_app
from app.extensions import db
from app.models import User

# v2: old ownership signatures do not attest independent nutrition inputs.
# Leave the old index/messages/summaries intact, but never reuse them for AI.
INDEX_KEY = '_pa06_coach_turns_v2'
INDEX_LIMIT = 200


class DisplayOnlyReply(str):
    """Truthful UI copy containing domain text without a provider projection.

    Persistence and server authorship do not classify this text as AI memory.
    Keep this marker until the pipeline captures eligibility, before formatting.
    """


def display_only_reply(formatter):
    """Classify raw confirmation copy at its source, including tool followups."""
    kind = _DISPLAY_KINDS.get(formatter.__name__, "other")

    @wraps(formatter)
    def wrapped(*args, **kwargs):
        value = formatter(*args, **kwargs)
        if isinstance(value, DisplayOnlyReply):
            return value
        value = DisplayOnlyReply(value)
        value.display_kind = kind  # conversation-context marker kind only
        return value
    return wrapped


def _signature(kind, conversation, row_id, role, text):
    secret = current_app.config['SECRET_KEY']
    if not secret:
        raise RuntimeError('Coach provenance requires application signing key')
    if isinstance(secret, str):
        secret = secret.encode()
    data = json.dumps(['axisai/pa06/coach-memory/v2', kind, conversation.user_id, conversation.id, row_id, role, text],
                      ensure_ascii=False, separators=(',', ':')).encode()
    return hmac.new(secret, data, hashlib.sha256).hexdigest()


def _index(conversation):
    user = db.session.get(User, conversation.user_id)
    meta = user.user_metadata if user and isinstance(user.user_metadata, dict) else {}
    index = meta.get(INDEX_KEY)
    return dict(index) if isinstance(index, dict) else {}


def mark_turn(conversation, rows):
    """Called only by record_turn after IDs are allocated, in its transaction."""
    user = db.session.execute(db.select(User).where(User.id == conversation.user_id)
        .with_for_update().execution_options(populate_existing=True)).scalar_one()
    index = _index(conversation)
    for row in rows:
        index[str(row.id)] = _signature('turn', conversation, row.id, row.role, row.content)
    index = {key: index[key] for key in sorted(
        (key for key in index if isinstance(key, str) and key.isascii() and key.isdigit() and len(key) <= 20),
        key=int)[-INDEX_LIMIT:]}
    meta = dict(user.user_metadata or {})
    meta[INDEX_KEY] = index
    user.user_metadata = meta


def candidate_ids(conversation):
    return [int(key) for key in _index(conversation)
            if isinstance(key, str) and key.isascii() and key.isdigit() and len(key) <= 20]


def trusted_rows(conversation, rows):
    index = _index(conversation)
    return [row for row in rows if isinstance(index.get(str(row.id)), str) and index[str(row.id)].isascii()
            and hmac.compare_digest(index[str(row.id)], _signature(
                'turn', conversation, row.id, row.role, row.content))]


def summary_text(conversation):
    try:
        envelope = json.loads(conversation.summary or '')
        text, signature = envelope['text'], envelope['signature']
        if (envelope['version'] == 2 and isinstance(text, str) and isinstance(signature, str)
                and hmac.compare_digest(signature, _signature(
                    'summary', conversation, conversation.summarized_upto_id, 'summary', text))):
            return text
    except (ValueError, TypeError, KeyError):
        pass
    return ''


def _legacy_summary(previous):
    """Pre-v2 summary content, preserved verbatim and never read for AI."""
    if not previous:
        return None
    try:
        envelope = json.loads(previous)
    except (ValueError, TypeError):
        return previous
    if isinstance(envelope, dict) and envelope.get('version') == 2:
        return envelope.get('legacy')
    return previous


def signed_summary(conversation, text, upto_id):
    envelope = {'version': 2, 'text': text, 'signature': _signature(
        'summary', conversation, upto_id, 'summary', text)}
    # No purge: a quarantined v1 summary is carried forward, not overwritten.
    legacy = _legacy_summary(conversation.summary)
    if legacy is not None:
        envelope['legacy'] = legacy
    return json.dumps(envelope, ensure_ascii=False)


# ── Coach conversations Phase 1: conversation-context provenance ────────────
# A SEPARATE index from PA06 v2 (left byte-identical for optional memory).
# Written only while AI_COACH_CONVERSATION_CONTEXT is ON and only for a turn
# recorded inside a D1 Coach operation. Each entry binds the exact text to its
# owner, conversation, row, role, kind (user / eligible assistant reply /
# display-only marker kind), the operation generation and the capabilities the
# turn used, so replay can enforce the consent epoch and current domain
# authority. Same bounded size as PA06; an evicted row stays displayable but is
# never replayed (fails closed).
CONTEXT_INDEX_KEY = '_coach_conversation_context_v1'
CONTEXT_INDEX_LIMIT = 200
_CONTEXT_LABEL = 'axisai/coach-conversation-context/v1'

#: Display-only formatter -> marker kind. Unknown display-only copy is "other".
_DISPLAY_KINDS = {
    "_format_plan_proposal": "proposal",
    "_format_workout_proposal": "proposal",
    "_format_nutrition_proposal": "proposal",
    "_format_plan_applied": "applied",
    "_format_nutrition_applied": "applied",
    "_confirm_log": "applied",
    "_format_plan_clarification": "clarification",
}
NUTRITION_CLARIFICATION_FIELDS = {
    "MEAL_NOT_FOUND": "meal",
    "ITEM_NOT_FOUND": "item",
    "AMBIGUOUS_ITEM": "item",
    "QUANTITY_REQUIRED": "quantity",
}
NUTRITION_CLARIFICATION_KINDS = {
    f"nutrition_{operation}_{field}": (operation, field)
    for operation in ("add", "remove", "replace")
    for field in set(NUTRITION_CLARIFICATION_FIELDS.values())
}
MARKER_KINDS = frozenset({"proposal", "applied", "clarification", "other",
                          *NUTRITION_CLARIFICATION_KINDS})


def display_kind(value):
    """The marker kind of display-only copy, or ``None`` for ordinary text."""
    if not isinstance(value, DisplayOnlyReply):
        return None
    kind = getattr(value, "display_kind", None)
    return kind if kind in MARKER_KINDS else "other"


def _context_signature(conversation, row_id, role, kind, generation, capabilities, text):
    secret = current_app.config['SECRET_KEY']
    if not secret:
        raise RuntimeError('Coach provenance requires application signing key')
    if isinstance(secret, str):
        secret = secret.encode()
    data = json.dumps([_CONTEXT_LABEL, conversation.user_id, conversation.id, row_id, role,
                       kind, generation, list(capabilities), text],
                      ensure_ascii=False, separators=(',', ':')).encode()
    return hmac.new(secret, data, hashlib.sha256).hexdigest()


def _context_index(owner_id):
    user = db.session.get(User, owner_id)
    meta = user.user_metadata if user and isinstance(user.user_metadata, dict) else {}
    index = meta.get(CONTEXT_INDEX_KEY)
    return dict(index) if isinstance(index, dict) else {}


def _bounded(index, limit):
    return {key: index[key] for key in sorted(
        (key for key in index if isinstance(key, str) and key.isascii() and key.isdigit() and len(key) <= 20),
        key=int)[-limit:]}


def mark_context(conversation, entries, generation, capabilities):
    """``entries``: ``[(row, kind)]`` with kind ``user|reply|<marker kind>``.

    Called by ``record_turn`` in its transaction after ids are allocated.
    """
    if type(generation) is not int or generation <= 0:
        return
    capabilities = sorted({c for c in capabilities if isinstance(c, str) and c})
    user = db.session.execute(db.select(User).where(User.id == conversation.user_id)
        .with_for_update().execution_options(populate_existing=True)).scalar_one()
    index = _context_index(conversation.user_id)
    for row, kind in entries:
        index[str(row.id)] = json.dumps([generation, capabilities, kind, _context_signature(
            conversation, row.id, row.role, kind, generation, capabilities, row.content)],
            ensure_ascii=True, separators=(',', ':'))
    meta = dict(user.user_metadata or {})
    meta[CONTEXT_INDEX_KEY] = _bounded(index, CONTEXT_INDEX_LIMIT)
    user.user_metadata = meta


@dataclass(frozen=True)
class ContextRow:
    row: object
    kind: str
    generation: int
    capabilities: tuple


def context_rows(conversation, rows):
    """Rows of ``conversation`` with a valid context signature (others dropped)."""
    index = _context_index(conversation.user_id)
    verified = []
    for row in rows:
        raw = index.get(str(row.id))
        try:
            generation, capabilities, kind, signature = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if (type(generation) is not int or not isinstance(capabilities, list)
                or not all(isinstance(c, str) for c in capabilities)
                or not isinstance(kind, str) or not isinstance(signature, str)
                or not signature.isascii()
                or row.conversation_id != conversation.id):
            continue
        if not hmac.compare_digest(signature, _context_signature(
                conversation, row.id, row.role, kind, generation, capabilities, row.content)):
            continue
        verified.append(ContextRow(row, kind, generation, tuple(capabilities)))
    return verified


def forget_rows(owner_id, row_ids):
    """Drop both provenance entries of deleted rows (caller holds the owner lock)."""
    keys = {str(int(row_id)) for row_id in row_ids}
    if not keys:
        return
    user = db.session.execute(db.select(User).where(User.id == owner_id)
        .with_for_update().execution_options(populate_existing=True)).scalar_one_or_none()
    if user is None or not isinstance(user.user_metadata, dict):
        return
    meta = dict(user.user_metadata)
    changed = False
    for key in (INDEX_KEY, CONTEXT_INDEX_KEY):
        index = meta.get(key)
        if isinstance(index, dict) and keys & set(index):
            meta[key] = {k: v for k, v in index.items() if k not in keys}
            changed = True
    if changed:
        user.user_metadata = meta
