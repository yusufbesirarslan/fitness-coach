"""Coach conversation lifecycle: identity, list, new, open, history, delete.

Coach conversations Phase 1 (#547 c7303802308; contract
docs/COACH_CONVERSATIONS_PHASE1_CONTRACT.md). Reuses ``CoachConversation`` /
``CoachMessage`` with no migration:

* at most one OPEN (``archived_at IS NULL``) conversation per owner, kept under
  the owner-row lock exactly like ``memory_manager.get_or_create_active_conversation``;
  "New chat" archives the open one, "open" swaps which one is open;
* the API identity is an owner-bound keyed digest of the row id (no row id,
  count or owner disclosed; resolution is an owner-scoped lookup);
* title and recent activity are derived at read time from existing rows
  (no LLM call, no stored metadata — Phase 2 adds rename + an index);
* delete is an owner-scoped HARD delete that also cancels every durable
  pending change bound to the conversation in the same transaction.

No model, allowance, D1 operation or provider is involved anywhere here.
"""
import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone

from app.extensions import db
from app.models import CoachConversation, CoachMessage, User

LIST_PAGE_SIZE = 20
HISTORY_PAGE_SIZE = 50
TITLE_MAX_CODE_POINTS = 48
MAX_TOKEN_LENGTH = 64

_SUBKEY_INFO = b"axisai/mobile-coach/conversation-id/v1"
_TOKEN_BYTES = 18
_TOKEN_RE = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_WHITESPACE = re.compile(r"\s+")


class ConversationNotFound(Exception):
    """Unknown, foreign, malformed or deleted conversation (one answer)."""


class InvalidCursor(Exception):
    """A list/history cursor that no longer resolves for this owner."""


def _subkey(secret, info):
    material = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    return hmac.new(material, info, hashlib.sha256).digest()


def conversation_token(secret, owner_id, row_id):
    message = f"{int(owner_id)}\x00{int(row_id)}".encode("ascii")
    digest = hmac.new(_subkey(secret, _SUBKEY_INFO), message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:_TOKEN_BYTES]).decode("ascii")


def _secret():
    from flask import current_app
    return current_app.config["SECRET_KEY"]


def _well_formed(token):
    return isinstance(token, str) and bool(_TOKEN_RE.match(token))


def _owned_ids(owner_id):
    return [row_id for (row_id,) in db.session.query(CoachConversation.id)
            .filter(CoachConversation.user_id == owner_id)
            .order_by(CoachConversation.id.asc()).all()]


def resolve_id(owner_id, token):
    """The owner's conversation row id for ``token``; ``ConversationNotFound``."""
    if not _well_formed(token):
        raise ConversationNotFound
    secret = _secret()
    for row_id in _owned_ids(owner_id):
        if hmac.compare_digest(conversation_token(secret, owner_id, row_id), token):
            return row_id
    raise ConversationNotFound


def resolve(owner_id, token):
    row_id = resolve_id(owner_id, token)
    conversation = db.session.get(CoachConversation, row_id)
    if conversation is None or conversation.user_id != owner_id:
        raise ConversationNotFound
    return conversation


# ── Read projection ─────────────────────────────────────────────────────────

def derive_title(text):
    """First non-empty line, whitespace collapsed, ≤48 code points (+ "…")."""
    if not isinstance(text, str):
        return None
    for line in text.splitlines():
        line = _WHITESPACE.sub(" ", line).strip()
        if line:
            if len(line) > TITLE_MAX_CODE_POINTS:
                return line[:TITLE_MAX_CODE_POINTS].rstrip() + "…"
            return line
    return None


def _iso(value):
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.replace(microsecond=0).isoformat() + "Z"


@dataclass(frozen=True)
class _Summary:
    row_id: int
    started_at: datetime
    is_open: bool
    message_count: int
    last_message_at: object

    @property
    def last_activity(self):
        return self.last_message_at or self.started_at

    @property
    def sort_key(self):
        return (self.last_activity, self.row_id)


def _summaries(owner_id, row_ids=None):
    """Per-conversation facts for the owner, in one grouped query."""
    from sqlalchemy import func
    stats = (db.session.query(CoachMessage.conversation_id,
                              func.count(CoachMessage.id),
                              func.max(CoachMessage.created_at))
             .join(CoachConversation, CoachConversation.id == CoachMessage.conversation_id)
             .filter(CoachConversation.user_id == owner_id))
    if row_ids is not None:
        stats = stats.filter(CoachConversation.id.in_(list(row_ids)))
    counts = {cid: (n, last) for cid, n, last in stats.group_by(CoachMessage.conversation_id)}
    query = (db.session.query(CoachConversation.id, CoachConversation.started_at,
                              CoachConversation.archived_at)
             .filter(CoachConversation.user_id == owner_id))
    if row_ids is not None:
        query = query.filter(CoachConversation.id.in_(list(row_ids)))
    result = []
    for row_id, started_at, archived_at in query.all():
        n, last = counts.get(row_id, (0, None))
        result.append(_Summary(row_id, started_at, archived_at is None, int(n or 0), last))
    return result


def _titles(row_ids):
    from sqlalchemy import func
    if not row_ids:
        return {}
    firsts = (db.session.query(func.min(CoachMessage.id))
              .filter(CoachMessage.conversation_id.in_(list(row_ids)),
                      CoachMessage.role == "user")
              .group_by(CoachMessage.conversation_id).all())
    ids = [first for (first,) in firsts if first is not None]
    if not ids:
        return {}
    return {cid: derive_title(content) for cid, content in
            db.session.query(CoachMessage.conversation_id, CoachMessage.content)
            .filter(CoachMessage.id.in_(ids)).all()}


def _project(owner_id, summary, title, secret):
    return {
        "id": conversation_token(secret, owner_id, summary.row_id),
        "title": title,
        "title_source": "derived" if title is not None else None,
        "last_activity_at": _iso(summary.last_activity),
        "is_open": summary.is_open,
        "message_count": summary.message_count,
    }


def project(owner_id, conversation_id):
    """One conversation's DTO (``None`` if it no longer exists)."""
    found = _summaries(owner_id, [conversation_id])
    if not found:
        return None
    return _project(owner_id, found[0], _titles([conversation_id]).get(conversation_id),
                    _secret())


def list_page(owner_id, cursor=None):
    """``(conversations, next_cursor)``: newest activity first, 20 per page.

    The open conversation is listed even when empty; an archived conversation
    with no message is never listed. ``cursor`` is the previous page's last
    conversation id (owner-bound); one that no longer resolves is refused.
    """
    secret = _secret()
    summaries = [s for s in _summaries(owner_id) if s.is_open or s.message_count]
    summaries.sort(key=lambda s: s.sort_key, reverse=True)
    start = 0
    if cursor is not None:
        if not _well_formed(cursor):
            raise InvalidCursor
        positions = {conversation_token(secret, owner_id, s.row_id): i
                     for i, s in enumerate(summaries)}
        if cursor not in positions:
            raise InvalidCursor
        start = positions[cursor] + 1
    page = summaries[start:start + LIST_PAGE_SIZE]
    titles = _titles([s.row_id for s in page])
    items = [_project(owner_id, s, titles.get(s.row_id), secret) for s in page]
    more = start + LIST_PAGE_SIZE < len(summaries)
    return items, (items[-1]["id"] if more and items else None)


def messages_page(owner_id, conversation_id, before=None, limit=HISTORY_PAGE_SIZE):
    """``(rows oldest-first, next_cursor)`` for one owned conversation."""
    from app.services.mobile_coach import message_id
    secret = _secret()
    query = (CoachMessage.query.join(CoachConversation)
             .filter(CoachConversation.user_id == owner_id,
                     CoachMessage.conversation_id == conversation_id))
    if before is not None:
        if not _well_formed(before):
            raise InvalidCursor
        anchor = None
        for (row_id,) in query.with_entities(CoachMessage.id).all():
            if hmac.compare_digest(message_id(secret, owner_id, row_id), before):
                anchor = row_id
                break
        if anchor is None:
            raise InvalidCursor
        query = query.filter(CoachMessage.id < anchor)
    rows = query.order_by(CoachMessage.id.desc()).limit(limit + 1).all()
    more = len(rows) > limit
    rows = list(reversed(rows[:limit]))
    next_cursor = message_id(secret, owner_id, rows[0].id) if (more and rows) else None
    return rows, next_cursor


def open_conversation_id(owner_id):
    row = (db.session.query(CoachConversation.id)
           .filter_by(user_id=owner_id, archived_at=None)
           .order_by(CoachConversation.id.asc()).first())
    return row[0] if row else None


# ── Writes (owner-row lock, the memory_manager idiom) ───────────────────────

def _lock_owner(owner_id):
    db.session.query(User.id).filter_by(id=owner_id).with_for_update().first()


def _set_open(owner_id, conversation_id):
    """Under the owner lock: ``conversation_id`` open, every other archived."""
    now = datetime.utcnow()
    (CoachConversation.query
     .filter(CoachConversation.user_id == owner_id,
             CoachConversation.archived_at.is_(None),
             CoachConversation.id != conversation_id)
     .update({"archived_at": now}, synchronize_session=False))
    (CoachConversation.query
     .filter(CoachConversation.user_id == owner_id,
             CoachConversation.id == conversation_id)
     .update({"archived_at": None}, synchronize_session=False))


def new_conversation(owner_id):
    """Allocate distinct local SQLite identities without altering its schema."""
    row = CoachConversation(user_id=owner_id)
    if db.session.get_bind().dialect.name == "sqlite":
        # SQLite's implicit ROWID can resurrect the last deleted id. Keep
        # local ids in the positive range that clients can represent exactly.
        # PostgreSQL continues to use its existing non-reusing sequence.
        row.id = (1 << 51) | secrets.randbits(51)
    db.session.add(row)
    return row


def create(owner_id):
    """New chat. ``(conversation_row_id, created)``; reuses an empty open one."""
    try:
        _lock_owner(owner_id)
        current = open_conversation_id(owner_id)
        if current is not None and not db.session.query(CoachMessage.id).filter_by(
                conversation_id=current).first():
            db.session.commit()
            return current, False
        conversation = new_conversation(owner_id)
        db.session.flush()
        _set_open(owner_id, conversation.id)
        row_id = conversation.id
        db.session.commit()
        return row_id, True
    except Exception:
        db.session.rollback()
        raise


def open_by_token(owner_id, token):
    """Make the named conversation the open one (idempotent). Returns row id."""
    try:
        _lock_owner(owner_id)
        row_id = resolve_id(owner_id, token)
        _set_open(owner_id, row_id)
        db.session.commit()
        return row_id
    except Exception:
        db.session.rollback()
        raise


def select_for_turn(owner_id, token):
    """A send that names a conversation: open it before the turn starts."""
    return open_by_token(owner_id, token)


def open_or_create(owner_id):
    """The open conversation's row id, creating one (legacy send semantics)."""
    try:
        _lock_owner(owner_id)
        current = open_conversation_id(owner_id)
        if current is None:
            conversation = new_conversation(owner_id)
            db.session.flush()
            current = conversation.id
        db.session.commit()
        return current
    except Exception:
        db.session.rollback()
        raise


def _bound_to(owner_id, value, conversation_id):
    from app.services import coach_conversation_scope as scope
    stamped = scope.parse(value.get(scope.PAYLOAD_KEY) if isinstance(value, dict) else None)
    return (stamped is not None and stamped["owner"] == owner_id
            and stamped["conversation"] == conversation_id)


def _cancel_bound_pending(owner_id, conversation_id, now):
    """Inside the delete transaction (owner row already locked)."""
    from app.models import (NutritionPlanEditOperation, PendingAction,
                            TrainingPlanConfirmationProposal)
    from app.services.plan_confirmation import service as confirmations
    from app.services.coach_plan_tools.executor import committed_training_confirmation

    reconciled = []
    for row in (TrainingPlanConfirmationProposal.query
                .filter_by(user_id=owner_id, status="pending")
                .populate_existing().with_for_update().all()):
        if _bound_to(owner_id, row.command_payload, conversation_id):
            # The canonical journal commits before proposal bookkeeping.
            # A delete in that gap must retain the already-applied outcome.
            if (row.command_type != confirmations.NUTRITION_COMMAND
                    and committed_training_confirmation(owner_id, row)):
                row.status = confirmations.STATUS_APPLIED
                reconciled.append(row)
            else:
                row.status = confirmations.STATUS_CANCELLED
            row.resolved_at = now
    for row in (NutritionPlanEditOperation.query
                .filter(NutritionPlanEditOperation.user_id == owner_id,
                        NutritionPlanEditOperation.status.in_(("estimating", "prepared")))
                .populate_existing().with_for_update().all()):
        if _bound_to(owner_id, row.command_payload, conversation_id):
            row.status = "cancelled"
    for row in PendingAction.query.filter_by(user_id=owner_id).all():
        if _bound_to(owner_id, row.payload, conversation_id):
            db.session.delete(row)
    return reconciled


def delete(owner_id, token):
    """Owner-scoped hard delete. Cancels bound durable pending state in the
    same transaction; the Redis clarification is dropped after commit (best
    effort — a leftover is STALE on every later read because its conversation
    no longer exists)."""
    from app.services.coach_memory_provenance import forget_rows
    try:
        _lock_owner(owner_id)
        row_id = resolve_id(owner_id, token)
        message_ids = [mid for (mid,) in db.session.query(CoachMessage.id)
                       .filter_by(conversation_id=row_id).all()]
        reconciled = _cancel_bound_pending(owner_id, row_id, datetime.utcnow())
        forget_rows(owner_id, message_ids)
        CoachMessage.query.filter_by(conversation_id=row_id).delete(synchronize_session=False)
        CoachConversation.query.filter_by(id=row_id, user_id=owner_id).delete(
            synchronize_session=False)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    from app.services.plan_confirmation import service as confirmations
    for row in reconciled:
        confirmations.emit_training_confirmation(owner_id, row)
    try:
        from app.services.coach_plan_tools import clarifications
        clarifications.drop_if_bound(owner_id, row_id)
    except Exception:
        from flask import current_app
        current_app.logger.warning(
            "coach_conversations event=clarification_cleanup_failed")
    return row_id
