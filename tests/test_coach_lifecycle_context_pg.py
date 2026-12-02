"""Coach lifecycle-context closure on disposable PostgreSQL (#547 F-RBR-01/02).

Real F01/D1/cohort registration and grants through ``/api/v1/ai-consent``,
the real account-lock replay authority (consent epoch + CURRENT capability
grants), real row locks of the native Confirm path, and a SYNTHETIC, test-only
Training capability contract registered by monkeypatch and granted through the
real route (nothing is approved or published in source; same pattern as
tests/test_coach_capability_authority_pg.py). Provider = scripted Bedrock client
capturing every request (no SDK call, no network).
"""
import json
import os
from types import SimpleNamespace

import pytest

if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("explicit disposable PostgreSQL required", allow_module_level=True)

from app.extensions import db  # noqa: E402
from app.models import (  # noqa: E402
    CoachConversation, TrainingPlan, TrainingPlanConfirmationProposal, User,
)
from app.services import (  # noqa: E402
    ai, ai_coach, ai_consent, ai_spend_guard, coach_conversation_context,
    coach_conversation_lifecycle, coach_conversations, coach_plan_tools,
)
from tests.coach_lifecycle_support import TRAINING_PROGRAM, ScriptedBedrock, contents, end, use  # noqa: E402
from tests.test_coach_capability_authority_pg import PURPOSE, _register  # noqa: E402
from tests.test_d1_four_purpose_registration_pg import _act, _adult  # noqa: E402
from tests.test_f01_training_source_candidate_pg import candidate, call  # noqa: E402, F401

pytestmark = pytest.mark.pg_concurrency

REMOVE = "remove_training_plan_exercise"
READ = coach_plan_tools.READ_PLAN_TOOL
APPLIED = ("[server] The app showed the user a proposed Training plan change with Confirm/Cancel "
           "buttons. Server record: the user confirmed it and it was applied. That is history, "
           "not the current plan; read the saved plan for current details.")


@pytest.fixture
def rig(candidate, monkeypatch):  # noqa: F811
    from app import consent_publication
    app, client, _sdk = candidate
    app.config.update(FITX_COACH_CONVERSATIONS_ENABLED=True, AI_COACH_CONVERSATION_CONTEXT=True,
                      AI_CHAT_QUOTA_ENABLED=False, RATELIMIT_ENABLED=False)
    app.config[coach_plan_tools.FLAG_KEY] = True
    monkeypatch.setattr(consent_publication, "protect_response", lambda response: response)
    monkeypatch.setitem(ai_spend_guard.LIMITS, ("user", "heavy", "m"), 1000)
    monkeypatch.setitem(ai_spend_guard.LIMITS, ("user", "heavy", "h"), 1000)
    _register(monkeypatch, approve=True)
    headers = _adult(client)
    _act(client, headers, "coach.conversation", "affirmative_grant", "lcc-coach-grant")
    _act(client, headers, PURPOSE, "affirmative_grant", "lcc-capability-grant")
    with app.app_context():
        owner = db.session.query(User).one().id
        db.session.add(TrainingPlan(user_id=owner, score=8,
                                    plan_data=json.dumps(TRAINING_PROGRAM, ensure_ascii=False)))
        db.session.commit()
    fake = ScriptedBedrock()
    monkeypatch.setattr(ai_coach, "BEDROCK_ENABLED", True)
    monkeypatch.setattr(ai_coach, "bedrock_client", fake)
    monkeypatch.setattr(ai, "bedrock_client", fake)
    return SimpleNamespace(app=app, client=client, headers=headers, owner=owner, bedrock=fake,
                           keys=0)


def _chat(r):
    return call(r.client, "post", "/api/v1/coach/conversations", headers=r.headers,
                status=201)["conversation"]["id"]


def _send(r, chat, message, *responses):
    turn = r.bedrock.turn(*responses)
    r.keys += 1  # the native client sends one fresh allowance key per turn
    response = r.client.post("/api/v1/coach/messages",
                             headers={**r.headers, "Idempotency-Key": f"lcc-turn-{r.keys:04d}"},
                             json={"message": message, "conversation_id": chat})
    return response, turn()


def _proposal(r):
    with r.app.app_context():
        row = (TrainingPlanConfirmationProposal.query.filter_by(user_id=r.owner)
               .order_by(TrainingPlanConfirmationProposal.id.desc()).first())
        return row.id, row.public_id, row.status


def _window(r, chat):
    with r.app.test_request_context():
        authority = ai_consent.begin_operation(r.owner, "coach", *ai.heavy_primary_route())
        with ai_consent.operation_scope(authority):
            conversation = db.session.get(
                CoachConversation, coach_conversations.resolve_id(r.owner, chat))
            return [m["content"] for m in coach_conversation_context.build_window(conversation)]


def test_native_confirm_outcome_and_read_provenance_under_real_authority(rig):
    r = rig
    chat = _chat(r)
    response, calls = _send(r, chat, "Pazartesi Shoulder Press'i çıkar",
                            use(REMOVE, {"day": "Pazartesi", "exercise": "Shoulder Press"}))
    assert response.status_code == 200, response.get_json()
    assert len(calls) == 1
    _row_id, public_id, status = _proposal(r)
    assert status == "pending"

    before = len(r.bedrock.calls)
    confirm = r.client.post("/api/v1/coach/plan-confirmation", headers=r.headers, json={
        "proposal_id": public_id, "decision": "confirm", "conversation_id": chat})
    assert confirm.status_code == 200, confirm.get_json()
    assert len(r.bedrock.calls) == before  # 0 provider calls for a native confirm
    assert _proposal(r)[2] == "applied"
    with r.app.app_context():
        plan = json.loads(TrainingPlan.query.filter_by(user_id=r.owner).one().plan_data)
    assert [e["isim"] for e in plan["program"][0]["egzersizler"]] == ["Bench Press"]

    response, calls = _send(r, chat, "Pazartesi programımda ne var?",
                            use(READ), end("Pazartesi: Bench Press 3x8-12."))
    assert response.status_code == 200, response.get_json()
    assert contents(calls[0])[1] == APPLIED
    assert response.get_json()["messages"][-1]["text"] == "Pazartesi: Bench Press 3x8-12."

    response, calls = _send(r, chat, "Okudun mu?", end("Evet."))
    history = contents(calls[0])
    assert history[1] == APPLIED
    assert history[3].endswith("[server] Before this reply the server read the user's saved "
                               "Training plan. That read is history; read the plan again for "
                               "current details.")
    raw = json.dumps(calls[0]["messages"][:-1], ensure_ascii=False)
    assert "tool_result" not in raw and "Bench Press 3x8-12" not in raw.replace(
        "Pazartesi: Bench Press 3x8-12.", "")


def test_real_capability_revoke_and_coach_regrant_never_replay_outcomes(rig):
    r = rig
    chat = _chat(r)
    _send(r, chat, "Pazartesi Shoulder Press'i çıkar",
          use(REMOVE, {"day": "Pazartesi", "exercise": "Shoulder Press"}))
    _id, public_id, _status = _proposal(r)
    assert r.client.post("/api/v1/coach/plan-confirmation", headers=r.headers, json={
        "proposal_id": public_id, "decision": "confirm",
        "conversation_id": chat}).status_code == 200
    assert _window(r, chat)[1] == APPLIED

    _act(r.client, r.headers, PURPOSE, "revoke", "lcc-capability-revoke")
    assert _window(r, chat) == []  # any revoke ends the replay epoch
    _act(r.client, r.headers, PURPOSE, "affirmative_grant", "lcc-capability-regrant")
    assert _window(r, chat) == []  # the old epoch never comes back
    _act(r.client, r.headers, "coach.conversation", "revoke", "lcc-coach-revoke")
    _act(r.client, r.headers, "coach.conversation", "affirmative_grant", "lcc-coach-regrant")
    assert _window(r, chat) == []
    with r.app.app_context():
        assert TrainingPlanConfirmationProposal.query.filter_by(
            user_id=r.owner).one().status == "applied"  # committed outcome unchanged


def test_resolver_fault_fails_closed_without_poisoning_the_turn_transaction(rig, monkeypatch):
    """PostgreSQL aborts a transaction on a failed statement (SQLite does not):
    a failing outcome lookup must degrade to "outcome unknown" and leave the
    turn's session usable."""
    r = rig
    chat = _chat(r)
    _send(r, chat, "Pazartesi Shoulder Press'i çıkar",
          use(REMOVE, {"day": "Pazartesi", "exercise": "Shoulder Press"}))
    _id, public_id, _status = _proposal(r)
    r.client.post("/api/v1/coach/plan-confirmation", headers=r.headers, json={
        "proposal_id": public_id, "decision": "confirm", "conversation_id": chat})

    def broken(owner_id, row):
        db.session.execute(db.text("SELECT * FROM no_such_lifecycle_table"))
    monkeypatch.setattr(coach_conversation_lifecycle, "_training_outcome", broken)
    response, calls = _send(r, chat, "Pazartesi?", end("Pazartesi: Bench Press."))
    assert response.status_code == 200, response.get_json()
    assert contents(calls[0])[1] == coach_conversation_lifecycle.PROPOSAL_UNKNOWN
    assert response.get_json()["messages"][-1]["text"] == "Pazartesi: Bench Press."


# ── Nutrition on the C2 real-grant rig (real coach + nutrition.plan D1 grants,
#    real C1 operation/proposal row locks; synthetic capability + estimator). ──
from tests.test_adaptive_coach_c2_nutrition_pg import (  # noqa: E402
    REPLACE, coach_authority, resolve, rig as c2_rig,  # noqa: F401
)
from tests.test_mobile_training_generation_pg import pg_generation_app  # noqa: E402, F401


def _nutrition_proposal_turn(r, conversation_id):
    from app.observability import assign_request_id
    from app.services import coach_conversation_scope as scope, memory_manager
    from app.services.ai_spend_guard import subject_scope
    from app.services.coach_memory_provenance import DisplayOnlyReply
    from app.services.coach_plan_tools import nutrition
    with r.app.test_request_context("/ask", method="POST"), subject_scope(r.owner):
        assign_request_id()
        nutrition.reset_turn()
        authority = coach_authority(r)
        with ai_consent.operation_scope(authority), scope.scope(
                scope.ConversationBinding(r.owner, conversation_id, authority.generation)):
            try:
                result = nutrition.execute(r.owner, nutrition.REPLACE_TOOL, REPLACE)
                assert result["status"] == "confirmation_required", result
                from app.services.coach_confirmation import bind_proposal
                reply = DisplayOnlyReply("synthetic proposal copy")
                reply.display_kind = "proposal"
                # Same binding the real formatter applies (quote prepared this turn).
                reply = bind_proposal(reply, nutrition.quote_public_id_this_turn())
                assert reply.proposal_public_id
                conversation = db.session.get(CoachConversation, conversation_id)
                memory_manager.record_turn(conversation, "replace eggs", reply,
                                           display_kind="proposal",
                                           proposal_public_id=reply.proposal_public_id)
            finally:
                db.session.remove()


def _nutrition_window(r, conversation_id):
    from app.services import coach_conversation_scope as scope
    with r.app.test_request_context():
        authority = coach_authority(r)
        with ai_consent.operation_scope(authority), scope.scope(
                scope.ConversationBinding(r.owner, conversation_id, authority.generation)):
            try:
                conversation = db.session.get(CoachConversation, conversation_id)
                return [m["content"] for m in coach_conversation_context.build_window(conversation)]
            finally:
                db.session.remove()


def test_nutrition_confirm_outcome_under_real_grants_and_row_locks(c2_rig):
    r = c2_rig
    r.app.config.update(FITX_COACH_CONVERSATIONS_ENABLED=True, AI_COACH_CONVERSATION_CONTEXT=True)
    with r.app.app_context():
        conversation = CoachConversation(user_id=r.owner)
        db.session.add(conversation)
        db.session.commit()
        conversation_id = conversation.id
    _nutrition_proposal_turn(r, conversation_id)
    with r.app.app_context():
        proposal = TrainingPlanConfirmationProposal.query.filter_by(user_id=r.owner).one()
        public_id = proposal.public_id
    pending = _nutrition_window(r, conversation_id)
    assert pending[1].endswith("Server record: it is still waiting for the user's Confirm or Cancel.")
    from app.services import coach_conversation_scope as scope
    with scope.scope(scope.ConversationBinding(r.owner, conversation_id, None)):
        # The native endpoint resolves inside the proposal's origin binding.
        assert resolve(r, "confirm", public_id)["status"] == "applied"
    with r.app.app_context():
        assert TrainingPlanConfirmationProposal.query.filter_by(
            user_id=r.owner).one().status == "applied"
    window = _nutrition_window(r, conversation_id)
    assert window[1] == (
        "[server] The app showed the user a proposed Nutrition plan change with Confirm/Cancel "
        "buttons. Server record: the user confirmed it and it was applied. That is history, not "
        "the current plan; read the saved plan for current details.")
    assert len(r.calls) == 1  # one estimate at quote time; none at confirmation


def test_binding_fault_on_postgres_keeps_the_turn_persisted(rig, monkeypatch):
    """A failed statement inside record_turn's transaction would abort it on
    PostgreSQL; the binding lookup runs in its own savepoint."""
    r = rig

    def broken(conversation, generation, public_id):
        db.session.execute(db.text("SELECT * FROM no_such_binding_table"))
    real = coach_conversation_lifecycle._bind_ref
    monkeypatch.setattr(coach_conversation_lifecycle, "_bind_ref", broken)
    chat = _chat(r)
    response, _calls = _send(r, chat, "Pazartesi Shoulder Press'i çıkar",
                             use(REMOVE, {"day": "Pazartesi", "exercise": "Shoulder Press"}))
    assert response.status_code == 200, response.get_json()
    assert len(response.get_json()["messages"]) == 2  # both rows persisted
    monkeypatch.setattr(coach_conversation_lifecycle, "_bind_ref", real)
    assert _window(r, chat)[1] == coach_conversation_lifecycle.PROPOSAL_UNKNOWN
