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


@pytest.fixture
def native_turn(candidate, monkeypatch):
    from types import SimpleNamespace

    from app import consent_publication
    from app.services import ai_coach

    app, client, calls = candidate
    app.config.update(FITX_COACH_CONVERSATIONS_ENABLED=True,
                      AI_COACH_CONVERSATION_CONTEXT=True,
                      AI_CHAT_QUOTA_ENABLED=False, RATELIMIT_ENABLED=False)
    # The transport boundary is exercised by the real Gunicorn tests.
    monkeypatch.setattr(consent_publication, "protect_response", lambda response: response)
    monkeypatch.setattr(ai_coach, "BEDROCK_ENABLED", True)
    headers = _adult(client)
    owner = _owner(app)
    _act(client, headers, "coach.conversation", "affirmative_grant", "native-coach-grant")
    with app.app_context():
        a = CoachConversation(user_id=owner)
        b = CoachConversation(user_id=owner)
        db.session.add_all([a, b])
        db.session.flush()
        ids = (a.id, b.id)
        tokens = [coach_conversations.conversation_token(app.config["SECRET_KEY"], owner, cid)
                  for cid in ids]
        db.session.commit()

    def provider(**kwargs):
        calls.append(kwargs["model"])
        return SimpleNamespace(
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=32, output_tokens=12),
            content=[SimpleNamespace(type="text", text="Synthetic complete Coach reply.")])

    sdk = SimpleNamespace(messages=SimpleNamespace(create=provider))
    monkeypatch.setattr(ai, "bedrock_client", sdk)
    monkeypatch.setattr(ai_coach, "bedrock_client", sdk)
    return app, headers, calls, ids, tokens


@pytest.mark.parametrize(("race", "expected_status", "attempts"), [
    ("before_dispatch", 404, 0),
    ("during_provider", 200, 1),
    ("before_projection", 200, 1),
    ("switch_only", 200, 1),
    ("delete_before_proposal", 200, 1),
    ("delete_after_proposal", 200, 1),
    ("delete_before_continuation", 404, 1),
    ("revoke", 403, 1),
])
def test_native_turn_delete_or_withdrawal_race(
        native_turn, monkeypatch, race, expected_status, attempts):
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    from sqlalchemy import text

    from app.models import AiUsageReservation, TrainingPlan, TrainingPlanConfirmationProposal
    from app.services import ai_coach, ai_provider_call, coach_plan_tools
    from app.services.plan_confirmation import service as confirmations

    app, headers, calls, (origin_id, sibling_id), (origin, sibling) = native_turn
    entered, release_provider, change_done = [threading.Event() for _ in range(3)]
    provider_race = race in ("during_provider", "switch_only", "revoke")
    admission, record, effects = (ai_provider_call.Admission.create,
                                  memory_manager.record_turn,
                                  coach_plan_tools.turn_plan_effects)

    def wait(event):
        assert event.wait(8), "PostgreSQL race did not reach its barrier"

    def before_dispatch(*args, **kwargs):
        entered.set()
        wait(change_done)
        return admission(*args, **kwargs)

    def provider(*args, **kwargs):
        entered.set()
        # The existing D1 fence holds through the SDK call. The competing
        # request reaches the PostgreSQL lock before we release the provider.
        wait(release_provider)
        return sdk(*args, **kwargs)

    def record_after_change(*args, **kwargs):
        wait(change_done)
        return record(*args, **kwargs)

    owner = _owner(app)

    def create_proposal():
        return confirmations.create_or_reuse_pending(
            owner, lineage_id="synthetic-training-lineage", mutation_version=0,
            snapshot_fingerprint="snapshot", command_type="remove_exercise",
            command_payload={}, command_fingerprint="fingerprint",
            reason_codes=[], summary="Synthetic training intent")

    def proposal_after_provider(*args, **kwargs):
        if race == "delete_after_proposal":
            create_proposal()
        entered.set()
        wait(change_done)
        if race == "delete_before_proposal":
            with pytest.raises(confirmations.PendingConfirmationConflict, match="origin"):
                create_proposal()
        return record(*args, **kwargs)

    def proposal_then_continue(*args, **kwargs):
        create_proposal()
        entered.set()
        wait(change_done)
        return "{}"

    def proposal_tool_call(**kwargs):
        from types import SimpleNamespace

        from anthropic.types import ToolUseBlock
        calls.append(kwargs["model"])
        return SimpleNamespace(
            stop_reason="tool_use", usage=SimpleNamespace(input_tokens=32, output_tokens=12),
            content=[ToolUseBlock(type="tool_use", id="toolu_proposal",
                                  name="get_training_plan", input={})])

    def before_projection(*args, **kwargs):
        entered.set()
        wait(change_done)
        return effects(*args, **kwargs)

    if race == "before_dispatch":
        monkeypatch.setattr(ai_provider_call.Admission, "create", before_dispatch)
    elif race == "before_projection":
        monkeypatch.setattr(coach_plan_tools, "turn_plan_effects", before_projection)
    elif race in ("delete_before_proposal", "delete_after_proposal"):
        monkeypatch.setattr(memory_manager, "record_turn", proposal_after_provider)
    elif race == "delete_before_continuation":
        monkeypatch.setattr(ai_coach, "_dispatch_coach_tool", proposal_then_continue)
        monkeypatch.setattr(ai.bedrock_client.messages, "create", proposal_tool_call)
        monkeypatch.setattr(coach_plan_tools, "proposal_created_this_turn", lambda: True)
    else:
        sdk = ai.bedrock_client.messages.create
        monkeypatch.setattr(ai.bedrock_client.messages, "create", provider)
        monkeypatch.setattr(memory_manager, "record_turn", record_after_change)

    body = {"message": "Synthetic late reply question.", "conversation_id": origin}
    send_headers = {**headers, "Idempotency-Key": "late-reply-delete-race"}
    conversations = "/api/v1/coach/conversations"
    def change():
        try:
            with app.test_client() as other:
                if race == "revoke":
                    _act(other, headers, "coach.conversation", "revoke", "late-turn-revoke")
                else:
                    call(other, "post", f"{conversations}/{sibling}/open", headers=headers)
                    if race != "switch_only":
                        call(other, "delete", f"{conversations}/{origin}", 204, headers=headers)
        finally:
            change_done.set()

    def wait_for_database_lock():
        deadline = monotonic() + 1.5  # Below the two-second D1 lock timeout.
        with app.app_context(), db.engine.connect() as conn:
            while monotonic() < deadline:
                blocked = conn.execute(text("""
                    SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                    WHERE datname = current_database() AND wait_event_type = 'Lock')
                """)).scalar_one()
                conn.rollback()  # Refresh pg_stat_activity's transaction snapshot.
                if blocked:
                    return
                sleep(0.005)
        pytest.fail("competing request did not reach a PostgreSQL lock")

    with ThreadPoolExecutor(max_workers=2) as pool:
        send = pool.submit(call, app.test_client(), "post", "/api/v1/coach/messages",
                           expected_status, headers=send_headers, json=body)
        try:
            wait(entered)
            changing = pool.submit(change)
            if provider_race:
                wait_for_database_lock()
            release_provider.set()
            changing.result(timeout=8)
            reply = send.result(timeout=10)
        finally:
            release_provider.set()
            change_done.set()

    if expected_status == 200:
        assert [message["text"] for message in reply["messages"]] == [
            body["message"], "Synthetic complete Coach reply."]
        if race == "switch_only":
            assert reply["conversation"]["id"] == origin
            assert reply["conversation"]["is_open"] is False
            assert all(message["id"] for message in reply["messages"])
        else:
            assert reply["conversation"] is None
            assert all(message["id"] is None for message in reply["messages"])
    else:
        assert reply["error"]["code"] == (
            "AI_CONSENT_CHANGED" if race == "revoke" else "COACH_CONVERSATION_NOT_FOUND")
    deleted = race not in ("switch_only", "revoke")
    if deleted:
        retry = call(app.test_client(), "post", "/api/v1/coach/messages", 404,
                     headers=send_headers, json=body)
        assert retry["error"]["code"] == "COACH_CONVERSATION_NOT_FOUND"
    with app.app_context():
        reservation = AiUsageReservation.query.one()
        assert reservation.physical_attempts == len(calls) == attempts
        assert reservation.canonical_committed is False
        assert reservation.physical_cost_reserved == (
            reservation.physical_input_reserved * 2200
            + reservation.physical_output_reserved * 11000)
        assert (reservation.physical_cost_reserved > 0) == bool(attempts)
        assert (db.session.get(CoachConversation, origin_id) is None) == deleted
        assert CoachMessage.query.filter_by(conversation_id=origin_id).count() == (
            2 if race == "switch_only" else 0)
        assert CoachMessage.query.filter_by(conversation_id=sibling_id).count() == 0
        assert TrainingPlan.query.count() == 0
        if race in ("delete_after_proposal", "delete_before_continuation"):
            assert TrainingPlanConfirmationProposal.query.one().status == "cancelled"
        else:
            assert TrainingPlanConfirmationProposal.query.count() == 0
        if expected_status == 200:
            assert (reservation.state, reservation.outcome, reservation.billing_evidence) == (
                "COMMITTED", "success", "UNKNOWN")
        elif attempts == 0:
            assert (reservation.state, reservation.outcome) == ("RELEASED", "refused_before_provider")
        else:
            assert reservation.outcome != "success"


def test_native_turn_projection_keeps_auth_and_storage_failures_distinct_from_delete(
        native_turn, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from app.services import mobile_coach

    app, headers, calls, (origin_id, _), (origin, _) = native_turn
    client = app.test_client()
    body = {"message": "Synthetic native question.", "conversation_id": origin}
    path = "/api/v1/coach/messages"
    unauthenticated = call(client, "post", path, 401, json=body)
    assert unauthenticated["error"]["code"].startswith("AUTH_")
    assert calls == []

    def message_storage_unavailable(*args):
        raise OperationalError("message projection", {}, RuntimeError("synthetic database failure"))

    monkeypatch.setattr(mobile_coach, "project_message", message_storage_unavailable)
    failure = call(client, "post", path, 503, json=body,
                   headers={**headers, "Idempotency-Key": "projection-storage-test"})
    assert failure["error"]["code"] == "AUTH_TEMPORARILY_UNAVAILABLE"
    assert len(calls) == 1
    with app.app_context():
        assert db.session.get(CoachConversation, origin_id) is not None
        assert CoachMessage.query.filter_by(conversation_id=origin_id).count() == 2


@pytest.mark.parametrize("named", [False, True])
def test_native_turn_preserves_optional_conversation_projection_failure(
        native_turn, monkeypatch, named):
    from sqlalchemy.exc import OperationalError

    app, headers, calls, _, (origin, _) = native_turn
    projections = []

    def summary_unavailable(*args):
        projections.append(args)
        raise OperationalError("summary projection", {}, RuntimeError("synthetic database failure"))

    monkeypatch.setattr(coach_conversations, "project", summary_unavailable)
    body = {"message": "Synthetic native question."}
    if named:
        body["conversation_id"] = origin
    reply = call(app.test_client(), "post", "/api/v1/coach/messages", headers={
        **headers, "Idempotency-Key": "optional-projection-storage-test"}, json=body)
    assert len(calls) == 1
    assert len(projections) == int(named)
    assert all(message["id"] for message in reply["messages"])
    if named:
        assert reply["conversation"] is None
    else:
        assert "conversation" not in reply
        assert "pending_elsewhere" not in reply["plan_effects"]
