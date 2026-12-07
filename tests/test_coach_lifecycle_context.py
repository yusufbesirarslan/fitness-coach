"""Coach lifecycle-context closure (#547 F-RBR-01 P1 / F-RBR-02 P2), SQLite.

Contract §6 lifecycle revision (docs/COACH_CONVERSATIONS_PHASE1_CONTRACT.md):
a replayed proposal marker carries its authenticated, durable outcome, and a
replayed reply carries the signed fact that its turn READ a saved plan. Real
native routes, pipeline, Bedrock tool loop, plan tools, proposal store,
confirmation executor, context builder and reply guard; scripted provider
(exact request capture). See tests/coach_lifecycle_support.py for the synthetic
layers. Real D1 grants/revoke and row locks: test_coach_lifecycle_context_pg.py.
"""
import json

import pytest

from app.extensions import db
from app.i18n import t
from app.models import (
    CoachConversation, NutritionPlan, TrainingPlan, TrainingPlanConfirmationProposal, User,
)
from app.services import (
    coach_conversation_context, coach_conversation_lifecycle as lifecycle_mod,
    coach_conversations, coach_memory_provenance as prov, memory_manager,
)
from app.services.coach_capabilities import NUTRITION_PLAN_ACCESS, TRAINING_PLAN_WRITE
from app.services.coach_plan_tools import nutrition as coach_nutrition
from app.services.coach_plan_tools.schemas import UNDO_TOOL as TRAINING_UNDO

from coach_lifecycle_support import (  # noqa: F401  (fixtures)
    NUTRITION_READ, REMOVE, TRAINING_READ, bedrock, contents, end, latest_proposal,
    lifecycle, new_chat, resolve, rows, send, use,
)
from test_mobile_coach_api import _chat_used, alice, bearer, bob, mobile  # noqa: F401

pytestmark = pytest.mark.usefixtures("synthetic_ai_layer")

APPLIED = "Server record: the user confirmed it and it was applied."
UNDONE = "Server record: the user confirmed it and it was applied, and that change was later undone."
CANCELLED = "Server record: the user cancelled it; it was not applied."
RETIRED = "Server record: it expired or was withdrawn without being applied"
PENDING = "Server record: it is still waiting for the user's Confirm or Cancel."
UNKNOWN = lifecycle_mod.PROPOSAL_UNKNOWN
LABEL = {"training": "Training plan", "nutrition": "Nutrition plan"}
DOMAINS = ("training", "nutrition")

#: Two distinct, independent proposals per domain.
PROPOSALS = {
    "training": [(REMOVE, {"day": "Pazartesi", "exercise": "Shoulder Press"}),
                 (REMOVE, {"day": "Çarşamba", "exercise": "Barbell Row"}),
                 (REMOVE, {"day": "Cuma", "exercise": "Squat"})],
    "nutrition": [(coach_nutrition.ADD_TOOL, {"meal": "kahvalti", "item": "Ekmek - 2 dilim"}),
                  (coach_nutrition.REPLACE_TOOL, {"meal": "ogle", "item": "Bulgur - 150 g",
                                                  "replacement": "Kinoa - 300 g"}),
                  (coach_nutrition.REMOVE_TOOL, {"meal": "aksam", "item": "Rice - 100 g"})],
}
READ = {"training": TRAINING_READ, "nutrition": NUTRITION_READ}


def propose(client, headers, bedrock, chat, domain, index=0):
    name, args = PROPOSALS[domain][index]
    turn = bedrock.turn(use(name, args))
    body = send(client, headers, f"{domain} change {index}", chat)
    assert len(turn()) == 1, body
    row = latest_proposal(body_owner(client))
    assert row.status == "pending", body
    return row


def body_owner(_client):
    return User.query.filter_by(username="alice").one().id


def read_turn(client, headers, bedrock, chat, domain, answer="Grounded answer from the saved plan."):
    turn = bedrock.turn(use(READ[domain]), end(answer))
    body = send(client, headers, f"what is in my {domain} plan?", chat)
    calls = turn()
    assert len(calls) == 2
    return contents(calls[0]), body["messages"][-1]["text"]


def plan_state(owner, domain):
    db.session.expire_all()
    if domain == "training":
        return TrainingPlan.query.filter_by(user_id=owner).one().plan_data
    return NutritionPlan.query.filter_by(user_id=owner).order_by(NutritionPlan.id.desc()).first().plan_data


def marker(domain, outcome):
    return f"proposed {LABEL[domain]} change with Confirm/Cancel buttons. {outcome}"


def confirm(client, headers, bedrock, row, chat, decision="confirm"):
    before = len(bedrock.calls)
    answer = resolve(client, headers, row.public_id, decision, chat)
    assert answer.status_code == 200, answer.get_json()
    assert len(bedrock.calls) == before  # 14: native resolution, 0 provider calls
    return answer.get_json()


# 1 ── proposal -> confirm -> contextual READ ────────────────────────────────
@pytest.mark.parametrize("domain", DOMAINS)
def test_01_confirm_then_same_chat_read_carries_the_applied_outcome(
        mobile, bearer, alice, bedrock, lifecycle, domain):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    before_plan = plan_state(alice.id, domain)
    row = propose(mobile, headers, bedrock, chat, domain)
    assert plan_state(alice.id, domain) == before_plan  # nothing applied yet
    quota = _chat_used(alice.id)
    confirm(mobile, headers, bedrock, row, chat)
    assert _chat_used(alice.id) == quota  # no allowance for a native resolution
    assert latest_proposal(alice.id).status == "applied"
    assert plan_state(alice.id, domain) != before_plan
    history, shown = read_turn(mobile, headers, bedrock, chat, domain)
    assert history[1] == ("[server] The app showed the user a " + marker(domain, APPLIED)
                          + " That is history, not the current plan; read the saved plan "
                            "for current details.")
    assert "Confirm/Cancel" in history[1] and "waiting" not in history[1]
    assert shown == "Grounded answer from the saved plan."
    # Fresh-chat control: no lifecycle marker leaks across conversations.
    other = new_chat(mobile, headers)
    history, _ = read_turn(mobile, headers, bedrock, other, domain)
    assert history == []


# 2 ── proposal -> confirm -> another WRITE ───────────────────────────────────
@pytest.mark.parametrize("domain", DOMAINS)
def test_02_confirm_then_another_write_then_read(mobile, bearer, alice, bedrock, lifecycle, domain):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    first = propose(mobile, headers, bedrock, chat, domain, 0)
    confirm(mobile, headers, bedrock, first, chat)
    name, args = PROPOSALS[domain][1]
    turn = bedrock.turn(use(name, args))
    send(mobile, headers, "second change", chat)
    calls = turn()
    assert marker(domain, APPLIED) in contents(calls[0])[1]
    second = latest_proposal(alice.id)
    assert second.id != first.id and second.status == "pending"
    # While a proposal is pending here, an ordinary message gets the server's
    # confirm/cancel prompt without a model call; the window itself says so.
    window = _window(mobile.application, alice.id, chat)
    assert marker(domain, APPLIED) in window[1] and marker(domain, PENDING) in window[3]
    confirm(mobile, headers, bedrock, second, chat)
    history, _ = read_turn(mobile, headers, bedrock, chat, domain)
    joined = " | ".join(history)
    assert joined.count(marker(domain, APPLIED)) == 2 and PENDING not in joined


# 3 ── proposal -> cancel -> follow-up ────────────────────────────────────────
@pytest.mark.parametrize("domain", DOMAINS)
def test_03_cancel_then_follow_up(mobile, bearer, alice, bedrock, lifecycle, domain):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    before_plan = plan_state(alice.id, domain)
    row = propose(mobile, headers, bedrock, chat, domain)
    confirm(mobile, headers, bedrock, row, chat, "cancel")
    assert latest_proposal(alice.id).status == "cancelled"
    assert plan_state(alice.id, domain) == before_plan
    history, _ = read_turn(mobile, headers, bedrock, chat, domain)
    assert marker(domain, CANCELLED) in history[1]
    assert APPLIED not in " ".join(history) and "waiting" not in " ".join(history)


# 4 ── confirm -> undo -> follow-up ───────────────────────────────────────────
def test_04_training_confirm_then_undo_then_follow_up(mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    original = plan_state(alice.id, "training")
    row = propose(mobile, headers, bedrock, chat, "training")
    confirm(mobile, headers, bedrock, row, chat)
    turn = bedrock.turn(use(TRAINING_UNDO))
    send(mobile, headers, "undo that", chat)
    turn()
    undo = latest_proposal(alice.id)
    assert undo.command_type == "undo_last_change" and undo.status == "pending"
    confirm(mobile, headers, bedrock, undo, chat)
    assert json.loads(plan_state(alice.id, "training")) == json.loads(original)
    history, _ = read_turn(mobile, headers, bedrock, chat, "training")
    assert marker("training", UNDONE) in history[1]
    assert ("proposed undo of the last Training plan change with Confirm/Cancel buttons. "
            + APPLIED) in history[3]


def test_04_nutrition_confirm_then_undo_then_follow_up(mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    original = plan_state(alice.id, "nutrition")
    row = propose(mobile, headers, bedrock, chat, "nutrition")
    confirm(mobile, headers, bedrock, row, chat)
    turn = bedrock.turn(use(coach_nutrition.UNDO_TOOL))
    send(mobile, headers, "undo that", chat)  # explicit Undo, no second confirmation
    turn()
    assert json.loads(plan_state(alice.id, "nutrition")) == json.loads(original)
    history, _ = read_turn(mobile, headers, bedrock, chat, "nutrition")
    assert marker("nutrition", UNDONE) in history[1]


# 5 ── expired / retired proposal -> follow-up ───────────────────────────────
@pytest.mark.parametrize("domain", DOMAINS)
def test_05_retired_proposal_is_reported_retired_never_pending(
        app, mobile, bearer, alice, bedrock, lifecycle, domain):
    from app.services.plan_confirmation import mark_stale
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    before_plan = plan_state(alice.id, domain)
    row = propose(mobile, headers, bedrock, chat, domain)
    with app.test_request_context():
        assert mark_stale(alice.id, row.public_id) is not None  # server retirement
    assert latest_proposal(alice.id).status == "stale"
    history, _ = read_turn(mobile, headers, bedrock, chat, domain)
    assert marker(domain, RETIRED) in history[1]
    assert plan_state(alice.id, domain) == before_plan
    # The retired proposal can no longer be confirmed.
    assert resolve(mobile, headers, row.public_id, "confirm", chat).status_code == 409


# 6 ── multiple proposals with mixed outcomes, both domains ──────────────────
def test_06_multiple_proposals_mixed_outcomes_in_order(mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    a = propose(mobile, headers, bedrock, chat, "training", 0)
    confirm(mobile, headers, bedrock, a, chat)
    b = propose(mobile, headers, bedrock, chat, "nutrition", 0)
    confirm(mobile, headers, bedrock, b, chat, "cancel")
    propose(mobile, headers, bedrock, chat, "nutrition", 1)
    history = _window(mobile.application, alice.id, chat)
    assert [h for h in history if h.startswith("[server]")] == [
        "[server] The app showed the user a " + marker("training", APPLIED)
        + " That is history, not the current plan; read the saved plan for current details.",
        "[server] The app showed the user a " + marker("nutrition", CANCELLED),
        "[server] The app showed the user a " + marker("nutrition", PENDING),
    ]


# 7 ── wrong-chat confirm and pending isolation ───────────────────────────────
@pytest.mark.parametrize("domain", DOMAINS)
def test_07_wrong_chat_confirm_and_pending_isolation(mobile, bearer, alice, bedrock, lifecycle, domain):
    headers = bearer(alice)
    a = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, a, domain)
    b = new_chat(mobile, headers)
    wrong = resolve(mobile, headers, row.public_id, "confirm", b)
    assert wrong.status_code == 409
    assert wrong.get_json()["error"]["code"] == "COACH_PLAN_CONFIRMATION_OTHER_CONVERSATION"
    assert latest_proposal(alice.id).status == "pending"
    history, _ = read_turn(mobile, headers, bedrock, b, domain)
    assert history == []  # chat B never sees chat A's proposal or its state
    assert marker(domain, PENDING) in _window(mobile.application, alice.id, a)[1]
    confirm(mobile, headers, bedrock, row, a)
    history, _ = read_turn(mobile, headers, bedrock, a, domain)
    assert marker(domain, APPLIED) in history[1]


# 8 ── delete during an active turn ──────────────────────────────────────────
@pytest.mark.parametrize("domain", DOMAINS)
def test_08_delete_mid_turn_publishes_nothing_and_leaves_no_marker(
        mobile, bearer, alice, bedrock, lifecycle, domain, monkeypatch):
    from app.models import CoachMessage
    from app.services import ai_coach
    headers = bearer(alice)
    a = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, a, domain)
    confirm(mobile, headers, bedrock, row, a)
    doomed = {m.id for m in rows(alice.id, a)}
    real = ai_coach._dispatch_coach_tool

    def delete_mid_turn(*args, **kwargs):
        out = real(*args, **kwargs)
        assert mobile.delete(f"/api/v1/coach/conversations/{a}", headers=headers).status_code == 204
        return out
    monkeypatch.setattr(ai_coach, "_dispatch_coach_tool", delete_mid_turn)
    turn = bedrock.turn(use(READ[domain]), end("late"))
    late = mobile.post("/api/v1/coach/messages", headers=headers,
                       json={"message": "late question", "conversation_id": a})
    turn()
    monkeypatch.setattr(ai_coach, "_dispatch_coach_tool", real)
    assert late.status_code in (200, 404)
    db.session.expire_all()
    assert CoachMessage.query.filter(CoachMessage.id.in_(doomed)).count() == 0
    meta = db.session.get(User, alice.id).user_metadata or {}
    index = {int(k) for k in meta.get(prov.CONTEXT_INDEX_KEY, {})}
    assert not index & doomed  # hard delete removed every provenance entry
    b = new_chat(mobile, headers)
    history, _ = read_turn(mobile, headers, bedrock, b, domain)
    assert history == []
    assert latest_proposal(alice.id).status == "applied"  # committed outcome stands


# 9 ── withdraw and regrant / current capability loss ────────────────────────
@pytest.mark.parametrize("domain", DOMAINS)
def test_09_withdraw_regrant_and_capability_loss_never_replay_outcomes(
        app, mobile, bearer, alice, bedrock, lifecycle, domain):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, chat, domain)
    confirm(mobile, headers, bedrock, row, chat)
    assert marker(domain, APPLIED) in _window(app, alice.id, chat)[1]
    lifecycle["cutoff"] = 2  # a revoke after the recorded generation (1)
    assert _window(app, alice.id, chat) == []
    history, _ = read_turn(mobile, headers, bedrock, chat, domain)
    assert history == []
    lifecycle["cutoff"] = 0
    capability = TRAINING_PLAN_WRITE if domain == "training" else NUTRITION_PLAN_ACCESS
    lifecycle["granted"] = lifecycle["granted"] - {capability}
    assert not any("Confirm/Cancel" in m for m in _window(app, alice.id, chat))


# 10 ── unsigned, tampered, forged and foreign references ─────────────────────
def _resign(app, owner, chat_token, row, kind, ref):
    from app.services import ai_consent
    conv = db.session.get(CoachConversation, coach_conversations.resolve_id(owner, chat_token))
    with app.test_request_context(), ai_consent.operation_scope(
            ai_consent.OperationAuthority(owner, "coach", 1, "synthetic-layer-test")):
        prov.mark_context(conv, [(row, kind, ref)], 1, [TRAINING_PLAN_WRITE, NUTRITION_PLAN_ACCESS])
    db.session.commit()


def _window(app, owner, chat_token):
    from app.services import ai_consent
    conv = db.session.get(CoachConversation, coach_conversations.resolve_id(owner, chat_token))
    with app.test_request_context(), ai_consent.operation_scope(
            ai_consent.OperationAuthority(owner, "coach", 1, "synthetic-layer-test")):
        return [m["content"] for m in coach_conversation_context.build_window(conv)]


@pytest.mark.parametrize("domain", DOMAINS)
def test_10_unsigned_tampered_and_forged_references_fail_closed(
        app, mobile, bearer, alice, bob, bedrock, lifecycle, domain):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, chat, domain)
    confirm(mobile, headers, bedrock, row, chat)
    reply_row = rows(alice.id, chat)[1]
    assert marker(domain, APPLIED) in _window(app, alice.id, chat)[1]

    # Legacy (pre-revision) unsigned reference: outcome unknown, never pending.
    _resign(app, alice.id, chat, reply_row, "proposal", None)
    assert _window(app, alice.id, chat)[1] == UNKNOWN

    # Tampered reference (edited index entry): signature fails, exchange dropped.
    _resign(app, alice.id, chat, reply_row, "proposal", {"proposal": row.id})
    meta = dict(db.session.get(User, alice.id).user_metadata)
    index = dict(meta[prov.CONTEXT_INDEX_KEY])
    value = json.loads(index[str(reply_row.id)])
    value[4] = {"proposal": row.id + 1}
    index[str(reply_row.id)] = json.dumps(value)
    meta[prov.CONTEXT_INDEX_KEY] = index
    db.session.get(User, alice.id).user_metadata = meta
    db.session.commit()
    assert _window(app, alice.id, chat) == []

    # Malformed references are rejected, never signed.
    for bad in ({"proposal": "1"}, {"proposal": -1}, {"reads": ["x"]}, {"a": 1, "b": 2}):
        assert prov._canonical_ref(bad) is None

    # A correctly signed reference to ANOTHER owner's proposal: unknown.
    foreign = TrainingPlanConfirmationProposal(
        user_id=bob.id, plan_lineage_id="L", base_mutation_version=0,
        base_snapshot_fingerprint="f", command_type="add_exercise", command_payload={},
        command_fingerprint="c", reason_codes=[], summary="s", status="applied")
    db.session.add(foreign)
    db.session.commit()
    _resign(app, alice.id, chat, reply_row, "proposal", {"proposal": foreign.id})
    assert _window(app, alice.id, chat)[1] == UNKNOWN

    # Tampered proposal origin (stamped for another conversation): unknown.
    _resign(app, alice.id, chat, reply_row, "proposal", {"proposal": row.id})
    stored = db.session.get(TrainingPlanConfirmationProposal, row.id)
    payload = dict(stored.command_payload)
    payload["_coach_conversation"] = dict(payload["_coach_conversation"], conversation=1)
    stored.command_payload = payload
    db.session.commit()
    assert _window(app, alice.id, chat)[1] == UNKNOWN


def test_10_durable_truth_wins_over_status_and_absence(app, mobile, bearer, alice, bedrock, lifecycle):
    """Training: the journal proves APPLIED even if the bookkeeping status lags;
    an ``applied`` status without journal evidence is never reported applied."""
    from app.models import PlanMutationRecord
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, chat, "training")
    confirm(mobile, headers, bedrock, row, chat)
    stored = db.session.get(TrainingPlanConfirmationProposal, row.id)
    stored.status = "pending"  # crash between journal commit and mark_applied
    db.session.commit()
    assert marker("training", APPLIED) in _window(app, alice.id, chat)[1]
    stored.status = "applied"
    PlanMutationRecord.query.filter_by(user_id=alice.id).delete()
    db.session.commit()
    assert _window(app, alice.id, chat)[1] == UNKNOWN


# 11 ── prior grounded read -> follow-up about that read ──────────────────────
@pytest.mark.parametrize("domain", DOMAINS)
def test_11_prior_read_carries_truthful_domain_provenance_only(
        mobile, bearer, alice, bedrock, lifecycle, domain):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    read_turn(mobile, headers, bedrock, chat, domain, "Answer one.")
    turn = bedrock.turn(end("Answer two."))
    send(mobile, headers, "did you read my plan?", chat)
    history = contents(turn()[0])
    label = "Training" if domain == "training" else "Nutrition"
    assert history[1] == (f"Answer one.\n[server] Before this reply the server read the user's "
                          f"saved {label} plan. That read is history; read the plan again for "
                          f"current details.")
    raw = json.dumps(bedrock.calls[-1]["messages"][:-1], ensure_ascii=False)
    assert "tool_result" not in raw and "tool_use" not in raw  # no payload replay
    for food in ("Bench Press", "Shoulder Press", "Rice - 100 g", "kalori"):
        assert food not in raw


@pytest.mark.parametrize("domain", DOMAINS)
def test_11_failed_or_absent_read_records_no_provenance(
        mobile, bearer, alice, bedrock, lifecycle, domain, monkeypatch):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    if domain == "training":
        monkeypatch.setattr("app.services.coach_plan_tools.plan_read.read_current_training_plan",
                            lambda user_id: {"status": "error", "error": "PLAN_UNREADABLE"})
    else:
        NutritionPlan.query.filter_by(user_id=alice.id).delete()
        db.session.commit()
    read_turn(mobile, headers, bedrock, chat, domain, "No plan content.")
    turn = bedrock.turn(end("ok"))
    send(mobile, headers, "next", chat)
    assert contents(turn()[0])[1] == "No plan content."


# 12 ── canonical plan changes after a historical read ────────────────────────
def test_12_canonical_change_after_read_is_read_fresh_never_replayed(
        mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    read_turn(mobile, headers, bedrock, chat, "training", "Monday: Bench Press, Shoulder Press.")
    plan = TrainingPlan.query.filter_by(user_id=alice.id).one()
    program = json.loads(plan.plan_data)
    program["program"][0]["egzersizler"] = [{"isim": "Squat", "set": 2, "tekrar": "5"}]
    plan.plan_data = json.dumps(program, ensure_ascii=False)
    db.session.commit()
    turn = bedrock.turn(use(TRAINING_READ), end("Monday: Squat."))
    send(mobile, headers, "what is on Monday now?", chat)
    calls = turn()
    history = contents(calls[0])
    assert "That read is history; read the plan again for current details." in history[1]
    fresh = json.dumps(calls[1]["messages"][-1], ensure_ascii=False)
    assert "Squat" in fresh and "Shoulder Press" not in fresh  # the current read


# 13 ── truncation and eviction never leave a misleading marker ──────────────
@pytest.mark.parametrize("domain", DOMAINS)
def test_13_eviction_and_budget_never_orphan_or_mislabel_a_proposal(
        app, mobile, bearer, alice, bedrock, lifecycle, domain):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, chat, domain)
    confirm(mobile, headers, bedrock, row, chat)
    for i in range(5):
        turn = bedrock.turn(end("x" * 3000))
        send(mobile, headers, f"filler {i} " + "w" * 1500, chat)
        turn()
    turn = bedrock.turn(end("ok"))
    send(mobile, headers, "after fillers", chat)
    history = contents(turn()[0])
    assert len(history) % 2 == 0 and len(history) <= 8
    assert sum(len(m) // 4 for m in history) <= 2000
    assert all(len(m) <= 2000 for m in history[0::2]) and all(len(m) <= 1500 for m in history[1::2])
    assert not any("Confirm/Cancel" in m for m in history)  # evicted whole, never split

    # Provenance-index eviction: the proposal's entry is gone -> exchange dropped.
    reply_row = rows(alice.id, chat)[1]
    meta = dict(db.session.get(User, alice.id).user_metadata)
    index = dict(meta[prov.CONTEXT_INDEX_KEY])
    index.pop(str(reply_row.id))
    meta[prov.CONTEXT_INDEX_KEY] = index
    db.session.get(User, alice.id).user_metadata = meta
    db.session.commit()
    assert not any("Confirm/Cancel" in m for m in _window(app, alice.id, chat))


def test_13_read_marker_keeps_the_assistant_row_limit(app, mobile, bearer, alice, bedrock, lifecycle):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    read_turn(mobile, headers, bedrock, chat, "training", "y" * 4000)
    window = _window(app, alice.id, chat)
    assert len(window[1]) <= coach_conversation_context.ASSISTANT_CHAR_LIMIT
    assert window[1].endswith("read the plan again for current details.")


# 14 ── native confirm: 0 provider calls, failed note, same-key replay ────────
@pytest.mark.parametrize("domain", DOMAINS)
def test_14_failed_note_and_replay_keep_the_committed_outcome(
        mobile, bearer, alice, bedrock, lifecycle, domain, monkeypatch):
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, chat, domain)

    def broken(*_args, **_kwargs):
        raise RuntimeError("note storage down")
    monkeypatch.setattr(memory_manager, "record_resolution_note", broken)
    body = confirm(mobile, headers, bedrock, row, chat)  # 200 stands
    assert latest_proposal(alice.id).status == "applied"
    assert len(rows(alice.id, chat)) == 2  # no note row was written
    replay = confirm(mobile, headers, bedrock, row, chat)  # same proposal again
    assert replay is not None
    history, _ = read_turn(mobile, headers, bedrock, chat, domain)
    assert marker(domain, APPLIED) in history[1]
    assert len([m for m in history if m.startswith("[server]")]) == 1  # no fabricated turn
    assert body is not None


def test_flag_off_writes_no_provenance_and_replays_nothing(app, mobile, bearer, alice, bedrock, lifecycle):
    app.config["AI_COACH_CONVERSATION_CONTEXT"] = False
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, chat, "training")
    confirm(mobile, headers, bedrock, row, chat)
    history, _ = read_turn(mobile, headers, bedrock, chat, "training")
    assert history == []
    assert prov.CONTEXT_INDEX_KEY not in (db.session.get(User, alice.id).user_metadata or {})


def test_guard_still_replaces_a_false_pending_claim(mobile, bearer, alice, bedrock, lifecycle):
    """The outcome fix does not loosen the F-RB-02 guard."""
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, chat, "nutrition")
    confirm(mobile, headers, bedrock, row, chat)
    _history, shown = read_turn(mobile, headers, bedrock, chat, "nutrition",
                                "Akşam: Rice. Kahvaltı değişikliği hâlâ onayını bekliyor.")
    assert shown == t("coach.nutrition.no_proposal", locale=alice.language)


# ── Review P2-1: a reply binds only the exact proposal its copy was formatted from ──
def _record_proposal_reply(app, owner, chat_token, question, reply):
    from app.services import ai_consent, coach_conversation_scope as scope
    row_id = coach_conversations.resolve_id(owner, chat_token)
    with app.test_request_context(), ai_consent.operation_scope(
            ai_consent.OperationAuthority(owner, "coach", 1, "synthetic-layer-test")), \
            scope.scope(scope.ConversationBinding(owner, row_id, 1)):
        conversation = db.session.get(CoachConversation, row_id)
        memory_manager.record_turn(conversation, question, reply, display_kind="proposal",
                                   **({"proposal_public_id": reply.proposal_public_id}
                                      if getattr(reply, "proposal_public_id", None) else {}))


def _workout_copy():
    from app.services.coach_confirmation import _format_workout_proposal
    return _format_workout_proposal({"exercise_name": "Bench Press", "sets": 3, "reps": 8}, "en")


@pytest.mark.parametrize("domain", DOMAINS)
def test_review_unbound_proposal_copy_never_borrows_the_pending_row(
        app, mobile, bearer, alice, bedrock, lifecycle, domain):
    """Scenario (a)/(b): a workout-log "proposal" (or any copy without an id)
    recorded while a stamped proposal is pending in the same chat."""
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    propose(mobile, headers, bedrock, chat, domain)
    reply = _workout_copy()
    assert getattr(reply, "proposal_public_id", None) is None
    _record_proposal_reply(app, alice.id, chat, "log my bench", reply)
    window = _window(app, alice.id, chat)
    assert marker(domain, PENDING) in window[1]  # the real proposal exchange
    assert window[3] == UNKNOWN  # the workout exchange borrows nothing


@pytest.mark.parametrize("domain", DOMAINS)
def test_review_bound_id_no_longer_pending_at_record_time_stays_unbound(
        app, mobile, bearer, alice, bedrock, lifecycle, domain):
    from app.services.coach_confirmation import bind_proposal
    from app.services.coach_memory_provenance import DisplayOnlyReply
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, chat, domain)
    confirm(mobile, headers, bedrock, row, chat)  # resolved before the late record
    late = DisplayOnlyReply("late proposal copy")
    late.display_kind = "proposal"
    late = bind_proposal(late, row.public_id)
    _record_proposal_reply(app, alice.id, chat, "late", late)
    assert _window(app, alice.id, chat)[3] == UNKNOWN


def test_review_formatters_bind_exactly_and_workout_copy_never_does(
        mobile, bearer, alice, bedrock, lifecycle):
    from app.services.coach_memory_provenance import bound_proposal
    assert bound_proposal(_workout_copy()) is None
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, chat, "training")
    meta = db.session.get(User, alice.id).user_metadata
    entry = json.loads(meta[prov.CONTEXT_INDEX_KEY][str(rows(alice.id, chat)[1].id)])
    assert entry[4] == {"proposal": row.id}


def test_review_v1_entries_keep_their_exact_signature_and_value(app, alice, monkeypatch):
    """Frozen vector: a ref-less (4-element) entry is byte-identical to 291febf1.

    SIG was computed by executing 291febf1's own ``_context_signature``
    (``git show 291febf1:app/services/coach_memory_provenance.py``) for this
    exact input; it is pinned literally so any change to the v1 label, field
    order, encoding or key ordering fails here.
    """
    from types import SimpleNamespace
    sig = "885aaf63eaf36c9149a207c18450e12efc7513ad169c1cbaca7fea44550c2ed0"
    monkeypatch.setitem(app.config, "SECRET_KEY", "frozen-vector-key")
    with app.app_context():
        assert prov._context_signature(
            SimpleNamespace(user_id=7, id=11), 13, "assistant", "reply", 2,
            ["nutrition_plan_access"], "Merhaba — ok") == sig
        # The stored index value from the real write path: exact 291febf1 bytes
        # (4 elements, ASCII-escaped, compact separators, no reference slot).
        conv = SimpleNamespace(user_id=alice.id, id=11)
        row = SimpleNamespace(id=13, role="assistant", content="Merhaba — ok",
                              conversation_id=11)
        prov.mark_context(conv, [(row, "reply"), (row, "reply", None)], 2,
                          ["nutrition_plan_access"])
        stored = prov._context_index(alice.id)["13"]
        expected = prov._context_signature(conv, 13, "assistant", "reply", 2,
                                           ["nutrition_plan_access"], "Merhaba — ok")
        assert stored == '[2,["nutrition_plan_access"],"reply","%s"]' % expected
        verified = prov.context_rows(conv, [row])
        assert [(r.kind, r.ref) for r in verified] == [("reply", None)]
        db.session.rollback()


def test_review_binding_fault_never_fails_the_turn(mobile, bearer, alice, bedrock, lifecycle, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("binding store down")
    real = lifecycle_mod._bind_ref
    monkeypatch.setattr(lifecycle_mod, "_bind_ref", broken)
    headers = bearer(alice)
    chat = new_chat(mobile, headers)
    row = propose(mobile, headers, bedrock, chat, "training")  # 200, rows stored
    assert len(rows(alice.id, chat)) == 2
    monkeypatch.setattr(lifecycle_mod, "_bind_ref", real)
    assert _window(mobile.application, alice.id, chat)[1] == UNKNOWN
    assert row.status == "pending"
