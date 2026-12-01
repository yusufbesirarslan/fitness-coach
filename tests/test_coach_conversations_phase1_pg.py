"""Coach conversations Phase 1 on disposable PostgreSQL (#547 c7303802308).

Real D1 grant/revoke through ``/api/v1/ai-consent`` and the real account lock
for ``ai_consent.conversation_replay_authority`` (the replay epoch and current
capability authority), plus the owner-lock races of the conversation lifecycle
(concurrent New chat / open, delete vs an in-flight turn write).
"""
import os
import threading

import pytest

if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("explicit disposable PostgreSQL required", allow_module_level=True)

from sqlalchemy.exc import IntegrityError  # noqa: E402

from app.extensions import db  # noqa: E402
from app.models import CoachConversation, CoachMessage, User  # noqa: E402
from app.services import (  # noqa: E402
    ai, ai_consent, coach_conversation_context, coach_conversations, memory_manager,
)
from tests.test_d1_four_purpose_registration_pg import _act, _adult  # noqa: E402
from tests.test_f01_training_source_candidate_pg import candidate, call  # noqa: E402, F401

pytestmark = pytest.mark.pg_concurrency


def _owner(app):
    with app.app_context():
        return db.session.query(User).one().id


def _record(app, owner, conversation_id, question, answer):
    with app.test_request_context():
        app.config["AI_COACH_CONVERSATION_CONTEXT"] = True
        authority = ai_consent.begin_operation(owner, "coach", *ai.heavy_primary_route())
        with ai_consent.operation_scope(authority):
            conversation = db.session.get(CoachConversation, conversation_id)
            memory_manager.record_turn(conversation, question, answer,
                                       assistant_memory_eligible=True)
        return authority.generation


def _window(app, owner, conversation_id):
    with app.test_request_context():
        app.config["AI_COACH_CONVERSATION_CONTEXT"] = True
        authority = ai_consent.begin_operation(owner, "coach", *ai.heavy_primary_route())
        with ai_consent.operation_scope(authority):
            conversation = db.session.get(CoachConversation, conversation_id)
            return [m["content"] for m in coach_conversation_context.build_window(conversation)]


def test_replay_epoch_follows_real_consent_events(candidate):  # noqa: F811
    app, client, sdk = candidate
    headers = _adult(client)
    owner = _owner(app)
    _act(client, headers, "coach.conversation", "affirmative_grant", "conv-coach-grant")
    with app.app_context():
        conversation = CoachConversation(user_id=owner)
        db.session.add(conversation)
        db.session.commit()
        conversation_id = conversation.id
    _record(app, owner, conversation_id, "first question", "first answer")
    assert _window(app, owner, conversation_id) == ["first question", "first answer"]

    # Granting another purpose bumps the generation but is not a cutoff.
    _act(client, headers, "nutrition.plan", "affirmative_grant", "conv-nutrition-grant")
    assert _window(app, owner, conversation_id) == ["first question", "first answer"]

    # Any revoke ends the epoch: nothing recorded before it is replayed again.
    _act(client, headers, "nutrition.plan", "revoke", "conv-nutrition-revoke")
    assert _window(app, owner, conversation_id) == []
    _record(app, owner, conversation_id, "after revoke", "new answer")
    assert _window(app, owner, conversation_id) == ["after revoke", "new answer"]

    # Coach withdraw -> regrant: the old epoch never comes back.
    _act(client, headers, "coach.conversation", "revoke", "conv-coach-revoke")
    _act(client, headers, "coach.conversation", "affirmative_grant", "conv-coach-regrant")
    assert _window(app, owner, conversation_id) == []
    assert sdk == []


def test_replay_authority_refuses_outside_a_coach_operation(candidate):  # noqa: F811
    app, client, _sdk = candidate
    _adult(client)
    owner = _owner(app)
    with app.app_context():
        with pytest.raises(ai_consent.ConsentDenied):
            ai_consent.conversation_replay_authority(owner)


def test_concurrent_new_chat_and_open_keep_one_open_conversation(candidate):  # noqa: F811
    app, client, _sdk = candidate
    _adult(client)
    owner = _owner(app)
    with app.app_context():
        rows = [CoachConversation(user_id=owner) for _ in range(3)]
        db.session.add_all(rows)
        db.session.flush()
        for row in rows:
            db.session.add(CoachMessage(conversation_id=row.id, role="user", content="x"))
        db.session.commit()
        tokens = [coach_conversations.conversation_token(app.config["SECRET_KEY"], owner, r.id)
                  for r in rows]
    barrier = threading.Barrier(6)
    errors = []

    def worker(action):
        try:
            with app.app_context():
                barrier.wait(timeout=10)
                action()
                db.session.remove()
        except Exception as error:  # pragma: no cover - reported below
            errors.append(error)

    actions = [lambda t=t: coach_conversations.open_by_token(owner, t) for t in tokens]
    actions += [lambda: coach_conversations.create(owner) for _ in range(3)]
    threads = [threading.Thread(target=worker, args=(a,)) for a in actions]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert errors == []
    with app.app_context():
        assert CoachConversation.query.filter_by(user_id=owner, archived_at=None).count() == 1


def test_turn_write_into_a_deleted_conversation_fails_and_writes_nowhere(candidate):  # noqa: F811
    app, client, _sdk = candidate
    _adult(client)
    owner = _owner(app)
    with app.app_context():
        a, b = CoachConversation(user_id=owner), CoachConversation(user_id=owner)
        db.session.add_all([a, b])
        db.session.commit()
        a_id, b_id = a.id, b.id
        token = coach_conversations.conversation_token(app.config["SECRET_KEY"], owner, a_id)
        stale = db.session.get(CoachConversation, a_id)
        db.session.expunge(stale)
    with app.app_context():
        coach_conversations.delete(owner, token)
    with app.test_request_context():
        with pytest.raises(IntegrityError):
            memory_manager.record_turn(stale, "late question", "late answer")
        db.session.rollback()
        assert CoachMessage.query.filter_by(conversation_id=b_id).count() == 0
        assert CoachMessage.query.filter_by(conversation_id=a_id).count() == 0


def test_delete_after_history_snapshot_refuses_at_the_physical_dispatch_fence(candidate):
    from app.services import coach_conversation_scope as scope

    app, client, calls = candidate
    headers = _adult(client)
    owner = _owner(app)
    _act(client, headers, "coach.conversation", "affirmative_grant", "conv-door-grant")
    with app.app_context():
        conversation = CoachConversation(user_id=owner)
        db.session.add(conversation)
        db.session.commit()
        conversation_id = conversation.id
        token = coach_conversations.conversation_token(app.config["SECRET_KEY"], owner, conversation_id)
    _record(app, owner, conversation_id, "Prior message", "Prior answer")
    with app.test_request_context():
        app.config[scope.FLAG_KEY] = True
        provider, model = ai.heavy_primary_route()
        authority = ai_consent.begin_operation(owner, "coach", provider, model)
        with ai_consent.operation_scope(authority), scope.scope(
                scope.ConversationBinding(owner, conversation_id, authority.generation)):
            conversation = db.session.get(CoachConversation, conversation_id)
            history = coach_conversation_context.build_window(conversation)
            assert [message["content"] for message in history] == ["Prior message", "Prior answer"]
            db.session.rollback()
            payload = {"model": model, "messages": history}
            with ai_consent.dispatch(owner, "coach", provider, payload, authority.generation):
                calls.append("synthetic dispatch before delete")
            coach_conversations.delete(owner, token)
            with pytest.raises(ai_consent.CoachConversationDeleted):
                with ai_consent.dispatch(owner, "coach", provider, payload, authority.generation):
                    calls.append("synthetic dispatch after delete")
    assert calls == ["synthetic dispatch before delete"]
