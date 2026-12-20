"""Coach Phase 1 WS-B functional corrections (#547 c7303802308 FD-4/5/7).

Synthetic providers only; no real Bedrock, no network. Scenario ids refer to
the real-Bedrock handoff c7303356829 (A1, A3, B1, B3, D1, E3, F2).

    python -m pytest tests/test_coach_phase1_ws_b_corrections.py -q
"""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.extensions import db
from app.i18n import t
from app.models import PendingAction
from app.services import (
    ai_coach, ai_input_budget, ai_stream, coach_confirmation,
    coach_conversation_scope, coach_plan_tools, plan_confirmation,
)
from app.services.coach_memory_provenance import DisplayOnlyReply
from app.services.coach_plan_policy import CANCEL, CONFIRM, NONE
from app.timeutil import audit_clock

NUTRITION_READ = "get_current_nutrition_plan"
TRAINING_READ = coach_plan_tools.READ_PLAN_TOOL
LONG_ANSWER = (
    "Your Monday session has four movements. Bench Press is 4 sets of 8 reps. "
    "Incline Dumbbell Press is 3 sets of 10 reps. Cable Fly is 3 sets of 12 "
    "reps. Triceps Pushdown is 3 sets of 12 reps, and the session ends with a "
    "short core finisher of two rounds that you can do at the end if time al")


@pytest.fixture
def coach_turn(app):
    from app.observability import assign_request_id

    def _open(message=""):
        ctx = app.test_request_context("/ask", method="POST")
        ctx.push()
        assign_request_id()
        ai_coach._begin_coach_turn(message)
        return ctx

    contexts = []

    def _turn(message=""):
        contexts.append(_open(message))

    yield _turn
    for ctx in reversed(contexts):
        ctx.pop()


@pytest.fixture
def user(make_user):
    return make_user("wsbuser")


def _text(text):
    return SimpleNamespace(type="text", text=text)


def _tool(name, input=None, id="t1"):
    return SimpleNamespace(type="tool_use", name=name, input=input or {}, id=id)


class _ScriptedBedrock:
    def __init__(self, responses):
        self.calls = []
        outer = self

        class _Messages:
            def create(self, **kwargs):
                outer.calls.append(kwargs)
                return responses[len(outer.calls) - 1]

        self.messages = _Messages()


def _bedrock(monkeypatch, responses):
    fake = _ScriptedBedrock(responses)
    monkeypatch.setattr(ai_coach, "bedrock_client", fake)
    return fake


# ── F-RB-01: the 2048 ceiling reaches every Coach tool loop ──────────────────

def test_coach_output_ceiling_is_2048_and_other_budgets_are_unchanged():
    assert ai_input_budget.OUTPUT_BUDGETS["coach"] == 2048
    assert {k: v for k, v in ai_input_budget._OUTPUT_DEFAULTS.items()
            if k != "coach"} == {
        "coach_weekly_review": 520, "coach_weekly_review_workouts": 520, "training_plan": 7000,
        "nutrition_plan": 2000, "nutrition": 4000, "menu_extract": 5000,
        "menu_ocr": 4000, "vision": 1200, "vision_goal": 600, "vision_comparison": 1200,
        "summary": 500, "health_probe": 1,
        "other": 2000}


def test_no_700_limiter_is_left_in_the_coach_tool_loops():
    import inspect
    for func in (ai_coach._run_coach_conversation_bedrock,
                 ai_coach._run_coach_conversation_openai,
                 ai_stream._stream_bedrock):
        source = inspect.getsource(func)
        assert "700" not in source, func.__name__
        assert "coach_output_tokens" in source, func.__name__
    assert not hasattr(ai_stream, "_COACH_MAX_TOKENS")


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_b3_two_round_read_answer_requests_2048_and_publishes(
        user, coach_turn, monkeypatch):
    """B3 shape: plan-read tool round, then a grounded explanation."""
    coach_turn("Pazartesi antrenmanımı açıklar mısın?")
    fake = _bedrock(monkeypatch, [
        SimpleNamespace(stop_reason="tool_use", content=[_tool(TRAINING_READ)]),
        SimpleNamespace(stop_reason="end_turn", content=[_text(LONG_ANSWER + "lows.")]),
    ])
    monkeypatch.setattr(ai_coach, "_dispatch_coach_tool_unrecorded",
                        lambda *a: json.dumps({"status": "ok", "plan": {"days": []}}))
    answer = ai_coach._run_coach_conversation_bedrock(
        user.id, "Pazartesi antrenmanımı açıklar mısın?", "", [], language="en")
    assert answer == LONG_ANSWER + "lows."
    assert [c["max_tokens"] for c in fake.calls] == [2048, 2048]


def test_an_env_lowered_budget_lowers_the_request_instead_of_refusing(monkeypatch):
    monkeypatch.setitem(ai_input_budget.OUTPUT_BUDGETS, "coach", 700)
    assert ai_coach.coach_output_tokens() == 700
    assert ai_coach.coach_output_tokens(8000) == 700
    assert ai_coach.coach_output_tokens(500) == 500


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_openai_loop_requests_the_coach_budget(user, coach_turn, monkeypatch):
    coach_turn("hi")
    calls = []

    class _Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(choices=[SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content="Merhaba!", tool_calls=None))])

    monkeypatch.setattr(ai_coach, "openai_client",
                        SimpleNamespace(chat=SimpleNamespace(completions=_Completions())))
    assert ai_coach._run_coach_conversation_openai(user.id, "hi", "", []) == "Merhaba!"
    assert calls[0]["max_tokens"] == 2048
    assert calls[0]["messages"][1]["role"] == "system"
    assert "[GÜNCEL UYGULAMA TARİHİ — SUNUCU]" in calls[0]["messages"][1]["content"]


# ── F-RB-01: truthful max_tokens handling ────────────────────────────────────

@pytest.mark.usefixtures("synthetic_ai_layer")
def test_a3_b3_cut_answer_is_shortened_with_marker_and_no_continuation(
        user, coach_turn, monkeypatch):
    coach_turn("Explain my Monday")
    fake = _bedrock(monkeypatch, [
        SimpleNamespace(stop_reason="tool_use", content=[_tool(TRAINING_READ)]),
        SimpleNamespace(stop_reason="max_tokens", content=[_text(LONG_ANSWER)]),
    ])
    monkeypatch.setattr(ai_coach, "_dispatch_coach_tool_unrecorded",
                        lambda *a: json.dumps({"status": "ok", "plan": {"days": []}}))
    answer = ai_coach._run_coach_conversation_bedrock(
        user.id, "Explain my Monday", "", [], language="en")
    marker = t("coach.reply_shortened", locale="en")
    assert answer.endswith(marker)
    assert answer.startswith("Your Monday session has four movements.")
    assert "Cable Fly is 3 sets of 12 reps." in answer
    assert "Triceps Pushdown" not in answer          # the whole cut sentence is gone
    assert len(fake.calls) == 2                     # no continuation, no retry
    from app.services.response_formatter import is_coach_error_fallback
    assert not is_coach_error_fallback(answer)      # → allowance COMMITTED


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_cut_tool_call_is_never_dispatched_or_published(
        user, coach_turn, monkeypatch):
    coach_turn("Swap bench for push-ups")
    fake = _bedrock(monkeypatch, [SimpleNamespace(
        stop_reason="max_tokens",
        content=[_text("Let me update your plan. " * 4),
                 _tool("replace_training_plan_exercise", {"day": "Paz"})])])
    dispatched = []
    monkeypatch.setattr(ai_coach, "_dispatch_coach_tool_unrecorded",
                        lambda *a: dispatched.append(a) or "{}")
    answer = ai_coach._run_coach_conversation_bedrock(
        user.id, "Swap bench for push-ups", "", [], language="en")
    assert dispatched == []
    assert answer == ai_coach._COACH_FALLBACKS["en"]["tool"]
    assert len(fake.calls) == 1


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_max_tokens_with_no_text_never_falls_back_to_another_model(
        user, coach_turn, monkeypatch):
    """Thinking-only exhaustion: billed, so no light-model second attempt."""
    coach_turn("hi")
    fake = _bedrock(monkeypatch, [SimpleNamespace(stop_reason="max_tokens", content=[
        SimpleNamespace(type="thinking", thinking="...")])])
    answer = ai_coach._run_coach_conversation_bedrock(user.id, "hi", "", [], language="tr")
    assert answer == ai_coach._COACH_FALLBACKS["tr"]["tool"]
    assert len(fake.calls) == 1


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_incomplete_after_a_committed_change_keeps_the_saved_truth(
        user, coach_turn, monkeypatch):
    coach_turn("x")
    monkeypatch.setattr(coach_plan_tools, "plan_changed_this_turn", lambda: True)
    _bedrock(monkeypatch, [SimpleNamespace(stop_reason="max_tokens",
                                           content=[_text("Tamam, şu an")])])
    answer = ai_coach._run_coach_conversation_bedrock(user.id, "x", "", [], language="tr")
    assert answer == ai_coach._COACH_FALLBACKS["tr"]["tool_plan_saved"]


@pytest.mark.parametrize("text, expected", [
    ("Hello there. This is cut mid", "Hello there."),
    ("Line one\n- bullet two\n- bullet thr", "Line one\n- bullet two"),
    ("Here is your plan:\n", ""),
    ("Weight 3.5 kg is", ""),
    ("```python\nx = 1", ""),
    ("Intro.\n## Day 2\n", "Intro."),
    ("Done!", "Done!"),
])
def test_a1_complete_prefix_rules(text, expected):
    assert ai_coach.complete_prefix(text) == expected


def test_a1_too_little_left_is_incomplete_not_a_silent_trim(app, user, coach_turn):
    coach_turn("x")
    text = "Short. " + "word " * 200
    assert ai_coach.bounded_coach_reply(user.id, "en", text) is None


def test_cut_text_with_a_false_completion_is_incomplete(app, user, coach_turn):
    coach_turn("x")
    text = ("I have added Push-Up to your Monday workout plan as requested today. "
            "It fits well after bench press and keeps your weekly volume st")
    reply = ai_coach.bounded_coach_reply(user.id, "en", text)
    assert reply is None


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_stream_cut_answer_is_shortened_and_incomplete_is_an_error_frame(
        user, coach_turn, monkeypatch):
    coach_turn("x")

    def _run(final):
        class _Stream:
            text_stream = ()

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def get_final_message(self):
                return final

        requested = []

        class _Messages:
            def stream(self, **kwargs):
                requested.append(kwargs)
                return _Stream()

        monkeypatch.setattr(ai_coach, "BEDROCK_ENABLED", True)
        monkeypatch.setattr(ai_coach, "_anthropic", object())
        monkeypatch.setattr(ai_coach, "bedrock_client", SimpleNamespace(messages=_Messages()))

        def _turn_stream(*_a, **_kw):
            for chunk in [b.text for b in final.content if b.type == "text"]:
                yield {"kind": "delta", "text": chunk}
            yield {"kind": "final", "message": final}

        monkeypatch.setattr(ai_stream, "_stream_bedrock_turn",
                            lambda client, kwargs, **kw: (requested.append(kwargs),
                                                          _turn_stream())[1])
        events = list(ai_stream._stream_bedrock(user.id, "x", "", [], "en"))
        return events, requested

    events, requested = _run(SimpleNamespace(
        stop_reason="max_tokens", usage=None, content=[_text(LONG_ANSWER)]))
    assert requested[0]["max_tokens"] == 2048
    done = events[-1]
    assert done["type"] == "done"
    assert done["text"].endswith(t("coach.reply_shortened", locale="en"))

    events, _ = _run(SimpleNamespace(stop_reason="max_tokens", usage=None,
                                     content=[_text("Let me "), _tool(TRAINING_READ)]))
    assert events[-1]["type"] == "error"
    assert events[-1]["key"] == "coach.reply_failed"


# ── F-RB-02: guard scope by domain and structured evidence ───────────────────

D1_READ = ("Your Nutrition Plan breakfast is 80 g oats and 2 eggs (about 420 kcal). "
           "Lunch is grilled chicken with rice. "
           "Would you like me to change anything in your plan?")


def test_d1_nutrition_read_answer_survives_its_offer_is_removed(app, user, coach_turn):
    coach_turn("What is in my nutrition plan?")
    coach_confirmation.note_tool_outcome(
        NUTRITION_READ, {"domain": "nutrition_plan", "status": "ok"})
    reply = coach_confirmation.grounded_provider_reply(user.id, "en", D1_READ)
    assert reply.startswith("Your Nutrition Plan breakfast is 80 g oats")
    assert "Lunch is grilled chicken with rice." in reply
    assert "Would you like me" not in reply
    assert reply != t("coach.confirm.no_plan_proposal", locale="en")


def test_nutrition_offer_only_gets_nutrition_copy_never_training(app, user, coach_turn):
    coach_turn("x")
    coach_confirmation.note_tool_outcome(
        NUTRITION_READ, {"domain": "nutrition_plan", "status": "ok"})
    reply = coach_confirmation.grounded_provider_reply(
        user.id, "tr", "Planındaki kahvaltıyı değiştirmemi ister misin?")
    assert reply == t("coach.nutrition.nothing_changed", locale="tr")


def test_turkish_suffixed_plan_offer_is_checked_and_read_kept(app, user, coach_turn):
    coach_turn("x")
    coach_confirmation.note_tool_outcome(
        NUTRITION_READ, {"domain": "nutrition_plan", "status": "ok"})
    text = ("Kahvaltında 80 g yulaf ve 2 yumurta var, yaklaşık 420 kcal. "
            "Planındaki kahvaltıyı değiştirmemi ister misin?")
    assert coach_confirmation.grounded_provider_reply(user.id, "tr", text) == (
        "Kahvaltında 80 g yulaf ve 2 yumurta var, yaklaşık 420 kcal.")


def test_nutrition_pending_claim_without_a_quote_is_replaced(app, user, coach_turn):
    coach_turn("x")
    coach_confirmation.note_tool_outcome(
        NUTRITION_READ, {"domain": "nutrition_plan", "status": "ok"})
    reply = coach_confirmation.grounded_provider_reply(
        user.id, "en", "Your breakfast is oats. I prepared the plan change; please confirm.")
    assert reply == t("coach.nutrition.nothing_changed", locale="en")


@pytest.mark.parametrize("text", [
    "Shall I add Dumbbell Curl to Monday?",
    "Would you like me to remove Bench Press from your plan?",
    "Bunu programa eklememi ister misin?",
])
def test_training_offer_without_evidence_keeps_the_training_copy(app, user, coach_turn, text):
    coach_turn("x")
    # Tier 1 (12-20): no edit tool is open here (flag off), so the copy is neutral.
    assert coach_confirmation.grounded_provider_reply(user.id, "en", text) == t(
        "coach.confirm.nothing_changed", locale="en")


def test_training_read_answer_keeps_its_content_too(app, user, coach_turn):
    coach_turn("x")
    coach_confirmation.note_tool_outcome(TRAINING_READ, {"status": "ok"})
    text = ("Monday is Bench Press 4x8 and Cable Fly 3x12. "
            "Do you want me to add another exercise to that workout?")
    reply = coach_confirmation.grounded_provider_reply(user.id, "en", text)
    assert reply == "Monday is Bench Press 4x8 and Cable Fly 3x12."


def test_genuine_clarification_question_is_untouched(app, user, coach_turn):
    coach_turn("x")
    coach_confirmation.note_tool_outcome(
        NUTRITION_READ, {"domain": "nutrition_plan", "status": "ok"})
    text = "Which meal would you like me to change in your plan?"
    assert coach_confirmation.grounded_provider_reply(user.id, "en", text) == text


def test_a_training_pending_row_does_not_license_a_nutrition_offer(
        app, user, coach_turn, monkeypatch):
    coach_turn("x")
    coach_confirmation.note_tool_outcome(
        NUTRITION_READ, {"domain": "nutrition_plan", "status": "ok"})
    monkeypatch.setattr(coach_confirmation, "_plan_pending", lambda _u: object())
    reply = coach_confirmation.grounded_provider_reply(user.id, "en", D1_READ)
    assert "Would you like me" not in reply


def test_a_matching_pending_training_row_keeps_the_offer(app, user, coach_turn, monkeypatch):
    coach_turn("x")
    monkeypatch.setattr(coach_confirmation, "_plan_pending", lambda _u: object())
    text = "Shall I add Dumbbell Curl to Monday?"
    assert coach_confirmation.grounded_provider_reply(user.id, "en", text) == text


@pytest.mark.parametrize("evidence, claim, key", [
    (None, "Done — Dumbbell Curl has been added to your Monday workout.",
     "coach.confirm.nothing_changed"),
    ("nutrition", "I've updated your meal plan: oats were replaced with eggs.",
     "coach.nutrition.nothing_changed"),
    ("training", "Your workout plan is now updated.", "coach.confirm.nothing_changed"),
])
def test_completion_claims_need_same_domain_evidence(
        app, user, coach_turn, monkeypatch, evidence, claim, key):
    coach_turn("x")
    if evidence == "nutrition":
        coach_confirmation.note_tool_outcome(
            NUTRITION_READ, {"domain": "nutrition_plan", "status": "ok"})
        # A Training change this turn is not evidence for a Nutrition claim.
        monkeypatch.setattr(coach_plan_tools, "training_plan_changed_this_turn", lambda: True)
    if evidence == "training":
        coach_confirmation.note_tool_outcome(TRAINING_READ, {"status": "ok"})
        monkeypatch.setattr(coach_plan_tools.nutrition, "changed_this_turn", lambda: True)
    assert coach_confirmation.grounded_provider_reply(user.id, "en", claim) == t(key, locale="en")


def test_evidenced_completion_claims_pass_in_both_domains(app, user, coach_turn, monkeypatch):
    coach_turn("x")
    coach_confirmation.note_tool_outcome(
        "undo_last_nutrition_plan_change", {"domain": "nutrition_plan", "status": "applied"})
    monkeypatch.setattr(coach_plan_tools.nutrition, "changed_this_turn", lambda: True)
    claim = "I've updated your meal plan back to the previous version."
    assert coach_confirmation.grounded_provider_reply(user.id, "en", claim) == claim


@pytest.mark.parametrize("trained,nourished", [(True, False), (False, True), (True, True)])
@pytest.mark.parametrize("claim", [
    "I updated your workout plan. I updated your meal plan.",
    "I updated your workout and meal plans.",
])
def test_every_completion_claim_requires_its_own_domain(
        user, coach_turn, monkeypatch, trained, nourished, claim):
    coach_turn("x")
    coach_confirmation.note_tool_outcome(TRAINING_READ, {"status": "ok"})
    coach_confirmation.note_tool_outcome(NUTRITION_READ, {"status": "ok"})
    monkeypatch.setattr(coach_plan_tools, "training_plan_changed_this_turn", lambda: trained)
    monkeypatch.setattr(coach_plan_tools.nutrition, "changed_this_turn", lambda: nourished)
    reply = coach_confirmation.grounded_provider_reply(user.id, "en", claim)
    if trained and nourished:
        assert reply == claim
        assert not isinstance(reply, DisplayOnlyReply)
    else:
        # Tier 1 (12-20): no edit tool is open here, so the copy is neutral.
        key = "coach.nutrition.nothing_changed" if trained else "coach.confirm.nothing_changed"
        assert reply == t(key, locale="en")
        assert isinstance(reply, DisplayOnlyReply)


@pytest.mark.parametrize("tool,marker,claim", [
    (TRAINING_READ, "training_plan_changed_this_turn", "I updated your meal plan."),
    (NUTRITION_READ, "changed_this_turn", "I updated your workout plan."),
])
def test_tool_evidence_cannot_override_an_explicit_claim_domain(
        user, coach_turn, monkeypatch, tool, marker, claim):
    coach_turn("x")
    coach_confirmation.note_tool_outcome(tool, {"status": "ok"})
    module = coach_plan_tools if tool == TRAINING_READ else coach_plan_tools.nutrition
    monkeypatch.setattr(module, marker, lambda: True)
    assert isinstance(coach_confirmation.grounded_provider_reply(user.id, "en", claim),
                      DisplayOnlyReply)


def test_structured_domain_disambiguates_a_matching_generic_completion(
        user, coach_turn, monkeypatch):
    coach_turn("x")
    claim = "I updated your plan."
    monkeypatch.setattr(coach_plan_tools, "training_plan_changed_this_turn", lambda: True)
    assert isinstance(coach_confirmation.grounded_provider_reply(user.id, "en", claim),
                      DisplayOnlyReply)
    coach_confirmation.note_tool_outcome(TRAINING_READ, {"status": "ok"})
    assert coach_confirmation.grounded_provider_reply(user.id, "en", claim) == claim


@pytest.mark.parametrize("claim", [
    "Please confirm the plan change.",
    "Your nutrition plan proposal is ready.",
    "Please confirm the workout and nutrition plan changes.",
    "Which day works? Please confirm the nutrition plan change.",
])
def test_ambiguous_or_mixed_pending_claim_cannot_borrow_a_training_proposal(
        user, coach_turn, monkeypatch, claim):
    coach_turn("x")
    coach_confirmation.note_tool_outcome(TRAINING_READ, {"status": "ok"})
    monkeypatch.setattr(coach_confirmation, "_plan_pending", lambda _u: object())
    reply = coach_confirmation.grounded_provider_reply(user.id, "en", claim)
    assert reply != claim
    assert isinstance(reply, DisplayOnlyReply)
    events = list(ai_stream._emit_text(reply, provider="server"))
    assert all(event["assistant_memory_eligible"] is False for event in events)


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_the_real_dispatcher_records_domain_evidence(user, coach_turn):
    coach_turn("x")
    ai_coach._dispatch_coach_tool(user.id, NUTRITION_READ, "{}")
    assert coach_confirmation.turn_evidence_domains() == {"nutrition_plan"}
    ai_coach._begin_coach_turn("next")
    assert coach_confirmation.turn_evidence_domains() == frozenset()


# ── F-RB-04: authoritative app day ───────────────────────────────────────────

def _clock(iso):
    return audit_clock(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc))


def test_b1_clock_uses_the_istanbul_app_day_not_utc():
    from app.services.context_builder import app_clock_context
    # 21:30Z on Tue 1 Dec is 00:30 Wed 2 Dec in Istanbul.
    with _clock("2026-12-01T21:30:00"):
        block = app_clock_context("tr")
    facts = json.loads(block.split("\n")[-1])
    assert facts["today"] == {"date": "2026-12-02", "weekday": "Çarşamba",
                              "plan_day": "Çarşamba"}
    assert facts["yesterday"] == {"date": "2026-12-01", "weekday": "Salı",
                                  "plan_day": "Salı"}
    assert facts["timezone"] == "Europe/Istanbul"
    assert facts["local_time"] == "00:30"


def test_b1_english_weekday_keeps_the_plan_key():
    from app.services.context_builder import app_clock_context
    with _clock("2026-12-01T09:00:00"):
        facts = json.loads(app_clock_context("en").split("\n")[-1])
    assert facts["today"] == {"date": "2026-12-01", "weekday": "Tuesday", "plan_day": "Salı"}
    assert facts["tomorrow"]["plan_day"] == "Çarşamba"


def test_b1_server_section_sits_before_user_data_in_both_system_shapes(app, monkeypatch):
    with app.app_context(), _clock("2026-12-01T09:00:00"):
        system = ai_coach._build_bedrock_system("USER-CONTEXT", "tr")
        assert system.index("[GÜNCEL UYGULAMA TARİHİ — SUNUCU]") < system.index(
            "[KULLANICI VERİSİ]")
        assert "YANIT UZUNLUĞU" in system
        assert '"date": "2026-12-01"' in system
        monkeypatch.setattr(ai_coach, "BEDROCK_PROMPT_CACHE", True)
        blocks = ai_coach._build_bedrock_system("USER-CONTEXT", "tr")
    assert "cache_control" in blocks[0]
    assert blocks[1]["text"].startswith("═══ YANIT UZUNLUĞU")
    assert "cache_control" not in blocks[1]
    assert blocks[2]["text"].startswith("[KULLANICI VERİSİ]")


def test_b1_turkish_yesterday_follow_up_gets_the_dated_yesterday(app):
    with app.app_context(), _clock("2026-12-01T06:00:00"):
        system = ai_coach._build_bedrock_system("", "tr")
    assert '"yesterday": {"date": "2026-11-30", "weekday": "Pazartesi"' in system


# ── N-FTPC-02 / FD-5: generation + conversation fence on pending reads ───────

def _row(command_type="add_exercise", generation=1, stamp=None, public_id="p1"):
    payload = {"day": "Pazartesi", "exercise": "Push-Up",
               "_d1_operation_authority": {"owner": 1, "feature": "coach",
                                           "generation": generation, "version": "v"}}
    if stamp is not None:
        payload[coach_conversation_scope.PAYLOAD_KEY] = stamp
    return SimpleNamespace(command_type=command_type, command_payload=payload,
                           public_id=public_id)


@pytest.fixture
def pending_world(monkeypatch, user):
    state = {"row": None, "retired": [], "operation": None}
    monkeypatch.setattr(plan_confirmation, "get_pending", lambda _u: state["row"])
    monkeypatch.setattr(plan_confirmation, "mark_stale",
                        lambda u, pid: state["retired"].append(pid))
    from app.services import ai_consent
    monkeypatch.setattr(ai_consent, "current_operation", lambda: state["operation"])
    monkeypatch.setattr(coach_plan_tools, "current_confirmation_intent", lambda: NONE)
    return state


def test_f2_regranted_authority_never_republishes_the_old_proposal(
        app, user, coach_turn, pending_world):
    coach_turn("Salı 3 seti 4 yap")
    pending_world["row"] = _row(generation=1)
    pending_world["operation"] = SimpleNamespace(owner=user.id, generation=3)
    reply = coach_confirmation.resolve_pending_turn(user.id, "tr")
    assert reply is None                         # no stale prompt, fresh turn proceeds
    assert pending_world["retired"] == ["p1"]    # invalidated, not resurrected
    assert coach_confirmation.canonical_pending_prompt(user.id, "tr") is None


def test_f2_same_generation_still_prompts_as_before(app, user, coach_turn, pending_world):
    coach_turn("hmm")
    pending_world["row"] = _row(generation=3)
    pending_world["operation"] = SimpleNamespace(owner=user.id, generation=3)
    assert coach_confirmation.resolve_pending_turn(user.id, "tr") == t(
        "coach.confirm.clarify", locale="tr")
    assert pending_world["retired"] == []


def test_other_conversation_is_never_prompted_or_confirmed_here(
        app, user, coach_turn, pending_world, monkeypatch):
    coach_turn("evet")
    app.config["FITX_COACH_CONVERSATIONS_ENABLED"] = True
    monkeypatch.setattr(coach_conversation_scope, "verdict",
                        lambda *a, **kw: coach_conversation_scope.OTHER)
    monkeypatch.setattr(coach_plan_tools, "current_confirmation_intent", lambda: CONFIRM)
    executed = []
    monkeypatch.setattr(coach_plan_tools, "execute_plan_tool",
                        lambda *a, **kw: executed.append(a))
    pending_world["row"] = _row(stamp={"owner": user.id, "conversation": 99, "generation": 3})
    try:
        reply = coach_confirmation.resolve_pending_turn(user.id, "tr")
    finally:
        app.config["FITX_COACH_CONVERSATIONS_ENABLED"] = False
    assert reply == t("coach.confirm.pending_other_conversation", locale="tr")
    assert executed == [] and pending_world["retired"] == []
    assert coach_confirmation.should_block_plan_mutation(user.id) is True
    assert coach_confirmation.should_refuse_new_staging(user.id) is True


def test_unknown_verdict_is_not_actionable_and_retires_nothing(
        app, user, coach_turn, pending_world, monkeypatch):
    coach_turn("hmm")

    def _broken(*_a, **_kw):
        raise RuntimeError("storage")

    monkeypatch.setattr(coach_conversation_scope, "verdict", _broken)
    pending_world["row"] = _row(generation=3)
    assert coach_confirmation.resolve_pending_turn(user.id, "tr") is None
    assert pending_world["retired"] == []


def test_stamped_stale_nutrition_quote_is_never_prompted_and_requests_retirement(
        app, user, coach_turn, pending_world, monkeypatch):
    coach_turn("evet")
    pending_world["row"] = _row(command_type=coach_plan_tools.nutrition.COMMAND,
                                stamp={"owner": user.id, "conversation": None,
                                       "generation": 1})
    pending_world["operation"] = SimpleNamespace(owner=user.id, generation=3)
    monkeypatch.setattr(coach_plan_tools.nutrition, "tools_enabled", lambda: True)
    monkeypatch.setattr(coach_plan_tools, "current_confirmation_intent", lambda: CONFIRM)
    asked, resolved = [], []
    monkeypatch.setattr(coach_plan_tools.nutrition, "pending_quote_state",
                        lambda *a: asked.append(a) or (None, False))
    monkeypatch.setattr(coach_plan_tools.nutrition, "execute_resolution",
                        lambda *a: resolved.append(a))
    coach_confirmation.resolve_pending_turn(user.id, "tr")
    assert asked == [] and resolved == []            # never prompted or executed
    assert pending_world["retired"] == ["p1"]  # shared API delegates to C1


def test_unstamped_nutrition_quote_defers_its_generation_fence_to_c1(
        app, user, coach_turn, pending_world, monkeypatch):
    """Pre-binding C2 quotes carry their generation in C1's operation
    authorities; C1 re-fences them on every read (definitive denial retires)."""
    coach_turn("hmm")
    pending_world["row"] = _row(command_type=coach_plan_tools.nutrition.COMMAND)
    pending_world["operation"] = SimpleNamespace(owner=user.id, generation=3)
    monkeypatch.setattr(coach_plan_tools.nutrition, "tools_enabled", lambda: True)
    asked = []
    monkeypatch.setattr(coach_plan_tools.nutrition, "pending_quote_state",
                        lambda *a: asked.append(a) or (None, True))
    assert coach_confirmation.resolve_pending_turn(user.id, "tr") is None
    assert asked == [(user.id, "p1")]
    app.config["FITX_COACH_CONVERSATIONS_ENABLED"] = True
    try:
        assert coach_confirmation._bound_row(user.id, pending_world["row"]) is None
    finally:
        app.config["FITX_COACH_CONVERSATIONS_ENABLED"] = False


def test_stale_staged_log_is_deleted_and_current_one_kept(app, user, coach_turn, monkeypatch):
    coach_turn("hmm")
    from app.services import ai_consent
    monkeypatch.setattr(ai_consent, "current_operation",
                        lambda: SimpleNamespace(owner=user.id, generation=5))
    stale = PendingAction(user_id=user.id, action_type="log_workout", payload={
        "exercise_name": "Squat", "sets": 3, "reps": 5,
        "_d1_operation_authority": {"generation": 4}})
    db.session.add(stale)
    db.session.commit()
    assert coach_confirmation.active_log_pending(user.id) is None
    assert PendingAction.query.filter_by(user_id=user.id).count() == 0
    fresh = PendingAction(user_id=user.id, action_type="log_workout", payload={
        "exercise_name": "Squat", "sets": 3, "reps": 5,
        "_d1_operation_authority": {"generation": 5}})
    db.session.add(fresh)
    db.session.commit()
    assert coach_confirmation.active_log_pending(user.id).id == fresh.id


@pytest.mark.parametrize("domain", ["training", "nutrition", "log"])
@pytest.mark.parametrize("intent", [CONFIRM, CANCEL])
def test_flag_rollback_never_executes_bound_pending_state(
        app, user, coach_turn, pending_world, monkeypatch, domain, intent):
    coach_turn("x")
    monkeypatch.setitem(app.config, coach_conversation_scope.FLAG_KEY, False)
    monkeypatch.setattr(coach_plan_tools, "current_confirmation_intent", lambda: intent)
    monkeypatch.setattr(coach_plan_tools.nutrition, "tools_enabled", lambda: True)
    stamp = {"owner": user.id, "conversation": 99, "generation": 3}
    pending_world["operation"] = SimpleNamespace(owner=user.id, generation=3)
    calls = []
    for module, name in [(coach_plan_tools, "execute_plan_tool"),
                         (coach_plan_tools.nutrition, "execute_resolution")]:
        monkeypatch.setattr(module, name, lambda *args: calls.append(args))
    monkeypatch.setattr(coach_plan_tools.nutrition, "pending_quote_state",
                        lambda *args: (calls.append(args) or (None, False))
                        if domain != "log" else (None, False))
    if domain == "log":
        db.session.add(PendingAction(user_id=user.id, action_type="log_workout",
                                     payload={coach_conversation_scope.PAYLOAD_KEY: stamp}))
        db.session.commit()
    else:
        command = coach_plan_tools.nutrition.COMMAND if domain == "nutrition" else "add_exercise"
        pending_world["row"] = _row(command_type=command, stamp=stamp, generation=3)
    assert coach_confirmation.resolve_pending_turn(user.id, "en") == t(
        "coach.confirm.pending_other_conversation", locale="en")
    assert calls == []
    assert pending_world["retired"] == []
    if domain == "log":
        assert json.loads(ai_coach._tool_cancel_pending_log(user.id))["removed"] == 0
        confirm = json.loads(ai_coach._tool_confirm_and_commit_workout_log(user.id))
        assert confirm["status"] == "no_pending"
        assert PendingAction.query.filter_by(user_id=user.id).count() == 1


def test_rollback_staging_preserves_another_conversations_log(
        app, user, coach_turn, monkeypatch):
    coach_turn("stage a workout")
    monkeypatch.setitem(app.config, coach_conversation_scope.FLAG_KEY, False)
    stamp = {"owner": user.id, "conversation": 99, "generation": None}
    pending = PendingAction(user_id=user.id, action_type="log_workout",
                            payload={coach_conversation_scope.PAYLOAD_KEY: stamp})
    db.session.add(pending)
    db.session.commit()
    pending_id = pending.id
    assert json.loads(ai_coach._tool_stage_workout_log(user.id, "Squat", 3, 5, 20))["status"] == "error"
    assert PendingAction.query.filter_by(user_id=user.id).one().id == pending_id


def test_staged_log_is_stamped_and_readers_drop_the_stamp(app, user, coach_turn, monkeypatch):
    coach_turn("x")
    stamp = {"owner": user.id, "conversation": 7, "generation": 2}
    monkeypatch.setattr(coach_conversation_scope, "stamp", lambda: stamp)
    stored = {"exercise_name": "Squat"}
    ai_coach._stamp_conversation(stored)
    assert stored[coach_conversation_scope.PAYLOAD_KEY] == stamp
    assert coach_conversation_scope.PAYLOAD_KEY not in ai_coach._fence_pending_log(
        user.id, stored)


# ── FD-4: physical vector alignment (dollar vector unchanged) ────────────────

def test_physical_coach_output_vector_covers_every_attempt_at_2048():
    from app.services.ai_allowances import physical
    inp, out, attempts, images, cost = physical.LIMITS["coach"]
    assert (inp, attempts, images, cost) == (256000, 8, 2, 873000000)
    assert out == attempts * ai_input_budget.OUTPUT_BUDGETS["coach"] == 16384


@pytest.mark.parametrize("model", [
    "eu.anthropic.claude-sonnet-5-5", "global.anthropic.claude-sonnet-5-5",
    "eu.anthropic.claude-haiku-5-5", "global.anthropic.claude-haiku-5-5"])
def test_dollar_vector_never_binds_before_tokens_under_claude55(model):
    """Worst legitimate claude55 turn: every token vector exhausted together."""
    from app.services.ai_allowances import physical
    inp, out, _attempts, _images, cost = physical.LIMITS["coach"]
    rate_in, rate_out = physical.PRICES["bedrock", model]
    assert inp * rate_in + out * rate_out <= cost


def test_legacy_sonnet45_dollar_bound_is_stated_not_silent():
    """Under legacy routing the unchanged dollar vector binds first only past
    ~209K input-bound tokens over 8 full-ceiling attempts (handoff bound)."""
    from app.services.ai_allowances import physical
    _inp, out, _attempts, _images, cost = physical.LIMITS["coach"]
    rate_in, rate_out = physical.PRICES[
        "bedrock", "global.anthropic.claude-sonnet-4-5-20250929-v1:0"]
    threshold = (cost - out * rate_out) // rate_in
    assert threshold == 209080
    # A real five-round turn (≈34K bound per round, B3 evidence) stays far below.
    assert 5 * 34000 < threshold


# ── F-RB-05: dilim/slice ─────────────────────────────────────────────────────

@pytest.mark.parametrize("item", ["Ekmek - 2 dilim", "Bread - 2 slices",
                                  "Bread - 1 slice", "Ekmek - 2 DİLİM".replace("İ", "I")])
def test_e3_slices_are_their_own_count_unit_and_never_grams(item):
    from app.services.nutrition_plan_mutation.estimation import validate_quantity
    assert validate_quantity(item) is None


def test_e3_slice_count_has_the_count_ceiling():
    from app.services.nutrition_plan_mutation.document import EditError
    from app.services.nutrition_plan_mutation.estimation import validate_quantity
    with pytest.raises(EditError):
        validate_quantity("Ekmek - 31 dilim")
    assert validate_quantity("Yulaf - 80 g") == 80.0
    assert validate_quantity("Yumurta - 2 adet") is None


# ── Locales ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key", [
    "coach.nutrition.no_proposal", "coach.nutrition.no_plan_change",
    "coach.confirm.pending_other_conversation", "coach.reply_shortened"])
def test_new_copy_exists_in_both_locales(key):
    for lang in ("en", "tr"):
        with open(f"locales/{lang}.json", encoding="utf-8") as handle:
            assert json.load(handle)[key].strip()


@pytest.mark.parametrize(("language", "claim"), [
    ("en", "I updated your breakfast."),
    ("tr", "Kahvaltını güncelledim."),
    ("en", "Your dinner is ready; confirm."),
    ("tr", "Akşam yemeğini hazırladım, onayla."),
])
def test_nutrition_claim_requires_evidence_without_the_word_plan(user, coach_turn, language, claim):
    coach_turn("How is the meal?")
    answer, decision = coach_confirmation.ground_provider_reply(user.id, language, claim)
    assert decision == coach_confirmation.REPLY_REJECTED
    assert answer != claim
