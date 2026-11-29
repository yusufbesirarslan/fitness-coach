"""#547 F-FQA-10: a resolved Coach change is the conversation's terminal answer.

Before: the native Confirm/Cancel button resolved the proposal (200, server
``message``) but wrote nothing to history, so the conversation still ended on
the proposal's question, also after a reload. Now the FIRST resolution
persists that same deterministic server copy as one assistant row: no model,
no user row, no analytics event, never twice (replays write nothing), never
for a refusal, never into another owner's conversation, never a new one.
"""
import pytest

from app.extensions import db
from app.models import CoachConversation, CoachMessage
from app.services import memory_manager
from app.services.nutrition_plan_mutation import access as nutrition_access
from app.services.product_analytics import emit as analytics_emit
from tests.test_adaptive_coach_c2_nutrition import (  # noqa: F401 -- C2 fixtures
    _answer as c2_answer, _stage as c2_stage, c2,
)
from tests.test_adaptive_coach_b2 import (  # noqa: F401 -- shared B2 fixtures
    _answer, _journal, _monday, _pre_capability_suite, _seed, _stage, authority,
    fences, tools_on,
)
from tests.test_mobile_coach_api import (  # noqa: F401 -- shared native fixtures
    _chat_used, alice, bearer, bob, mobile, no_real_provider,
)

HISTORY = "/api/v1/coach/history"
QUESTION = "Shoulder Press'i Pazartesi'den çıkarayım mı? Onaylıyor musun?"


def _converse(user):
    """An earlier recorded turn that ended on the proposal's question."""
    conversation = memory_manager.get_or_create_active_conversation(user.id)
    memory_manager.record_turn(conversation, "Remove shoulder press", QUESTION)


def _texts(client, headers):
    return [(m["role"], m["text"]) for m in
            client.get(HISTORY, headers=headers).get_json()["messages"]]


@pytest.fixture
def reply_events(monkeypatch):
    seen = []
    real = analytics_emit.emit_authoritative

    def spy(owner, name, *args, **kwargs):
        seen.append(name)
        return real(owner, name, *args, **kwargs)

    monkeypatch.setattr(analytics_emit, "emit_authoritative", spy)
    return seen


@pytest.mark.parametrize("decision, outcome", [
    ("confirm", "applied"), ("cancel", "cancelled")])
def test_first_resolution_ends_the_conversation_once(
        app, mobile, alice, bearer, tools_on, fences, authority, reply_events,
        decision, outcome):
    _seed(alice)
    _converse(alice)
    proposal_id = _stage(app, alice, authority)
    headers = bearer(alice)
    assert _texts(mobile, headers)[-1] == ("assistant", QUESTION)
    reply_events.clear()  # the setup turn's own (legitimate) reply event

    first = _answer(mobile, headers, proposal_id, decision)
    assert first.status_code == 200
    body = first.get_json()
    assert body["outcome"] == outcome
    after = _texts(mobile, headers)
    assert after[-1] == ("assistant", body["message"])   # the server's own copy
    assert after[-2] == ("assistant", QUESTION)          # no fabricated user row

    # Lost response / double tap: the same truthful answer, no second row.
    again = _answer(mobile, headers, proposal_id, decision)
    assert again.status_code == 200 and again.get_json()["outcome"] == outcome
    assert _texts(mobile, headers) == after
    assert _journal(alice) == (1 if decision == "confirm" else 0)
    assert "axis_v2_coach_reply_completed" not in reply_events
    assert _chat_used(alice.id) == 0                     # no model, no allowance

    row = CoachMessage.query.order_by(CoachMessage.id.desc()).first()
    assert (row.prompt_tokens, row.completion_tokens, row.interrupted) == (None, None, False)


def test_cancel_after_apply_reports_applied_and_writes_nothing_more(
        app, mobile, alice, bearer, tools_on, fences, authority):
    _seed(alice)
    _converse(alice)
    proposal_id = _stage(app, alice, authority)
    headers = bearer(alice)
    applied = _answer(mobile, headers, proposal_id, "confirm").get_json()["message"]
    snapshot = _texts(mobile, headers)
    late = _answer(mobile, headers, proposal_id, "cancel")
    assert late.status_code == 200 and late.get_json()["outcome"] == "applied"
    assert _texts(mobile, headers) == snapshot
    assert snapshot[-1] == ("assistant", applied)


def test_a_refusal_or_foreign_owner_writes_no_terminal_row(
        app, mobile, alice, bob, bearer, tools_on, fences, authority):
    _seed(alice)
    _converse(alice)
    _converse(bob)
    proposal_id = _stage(app, alice, authority)
    alice_headers, bob_headers = bearer(alice), bearer(bob)
    before_bob = _texts(mobile, bob_headers)
    foreign = _answer(mobile, bob_headers, proposal_id, "confirm")
    assert foreign.status_code == 409
    assert _texts(mobile, bob_headers) == before_bob
    assert _texts(mobile, alice_headers)[-1] == ("assistant", QUESTION)
    assert _journal(alice) == 0


def test_no_active_conversation_is_never_created_for_the_note(
        app, mobile, alice, bearer, tools_on, fences, authority):
    _seed(alice)
    proposal_id = _stage(app, alice, authority)
    response = _answer(mobile, bearer(alice), proposal_id, "confirm")
    assert response.status_code == 200
    assert CoachConversation.query.filter_by(user_id=alice.id).count() == 0


def test_a_failed_note_never_turns_a_committed_change_into_an_error(
        app, mobile, alice, bearer, tools_on, fences, authority, monkeypatch):
    _seed(alice)
    _converse(alice)
    proposal_id = _stage(app, alice, authority)
    before = _monday(alice)

    def broken(user_id, text):
        raise RuntimeError("storage blip")

    monkeypatch.setattr(memory_manager, "record_resolution_note", broken)
    response = _answer(mobile, bearer(alice), proposal_id, "confirm")
    assert response.status_code == 200
    assert response.get_json()["outcome"] == "applied"
    assert _monday(alice) == [n for n in before if n != "Shoulder Press"]
    assert _journal(alice) == 1


def test_the_note_writer_refuses_empty_text_and_missing_conversations(app, alice):
    assert memory_manager.record_resolution_note(alice.id, "") is None
    assert memory_manager.record_resolution_note(alice.id, "Done.") is None
    assert CoachMessage.query.count() == 0
    db.session.rollback()


# ── Nutrition (C2) resolutions, incl. the closed-gate stranded release ────────

@pytest.fixture
def nutrition_case(c2, alice):
    proposal_id = c2_stage(c2)
    _converse(alice)
    return proposal_id


def _assistant_rows():
    return CoachMessage.query.filter_by(role="assistant").count()


@pytest.mark.parametrize("decision", ["confirm", "cancel"])
def test_nutrition_resolution_writes_one_note_and_its_replay_none(
        nutrition_case, mobile, bearer, alice, decision):
    headers = bearer(alice)
    before = _assistant_rows()
    first = c2_answer(mobile, headers, nutrition_case, decision)
    assert first.status_code == 200, first.get_json()
    assert _assistant_rows() == before + 1
    assert _texts(mobile, headers)[-1] == ("assistant", first.get_json()["message"])
    again = c2_answer(mobile, headers, nutrition_case, decision)
    assert again.status_code == 200
    assert _assistant_rows() == before + 1


def test_stranded_nutrition_cancel_replay_writes_no_second_note(
        nutrition_case, mobile, bearer, alice, monkeypatch):
    monkeypatch.setattr(nutrition_access, "NUTRITION_EDITS_ENABLED", False)
    headers = bearer(alice)
    before = _assistant_rows()
    first = c2_answer(mobile, headers, nutrition_case, "cancel")
    assert first.status_code == 200 and first.get_json()["outcome"] == "cancelled"
    assert _assistant_rows() == before + 1
    again = c2_answer(mobile, headers, nutrition_case, "cancel")
    assert again.status_code == 200 and again.get_json()["outcome"] == "cancelled"
    assert _assistant_rows() == before + 1
