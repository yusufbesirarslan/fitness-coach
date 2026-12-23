"""#547 P1-WSB-1201 (WS-A record 63): the Coach prompt matches THIS owner's tools.

Device QA on b8a4a584 / iOS 101127: an adult TR account without the separate
Coach plan editing grant asked for an explicit plan change and got "I cannot
access or modify your plan" — no ``capability_request`` card, 5 of 5 — while
the same account, after granting in Settings, produced a proposal. The prompt
was composed from the feature flag alone: PLAN_MUTATION_POLICY told the model
it had plan tools and must call ``get_current_training_plan`` (neither was
published) and nothing pointed at ``request_coach_capability`` (which was).

These tests pin the composition to the same predicates that publish the
tools, for Training and Nutrition independently, for Bedrock, the stream and
OpenAI. They are composition evidence only: mocked providers never stand in
for the real-provider acceptance of the model actually selecting the tool.
SQLite layer with the faked D1 state of tests/test_coach_capability_request.py.
"""
import json
import re
from types import SimpleNamespace

import pytest
from tests.capability_request_support import offer_args

from app.prompts import system
from app.services import ai_coach, ai_consent, coach_capabilities as caps
from app.services import coach_confirmation, coach_plan_tools
from app.services.coach_plan_tools import capability_request as request_tool
from app.services.coach_plan_tools import nutrition
from tests.test_coach_capability_authority import (
    CAP_VERSION, NCAP_VERSION, NUTRITION_PLAN, R2, _record,
)
from tests.test_coach_capability_request import (  # noqa: F401  (fixtures)
    OWNER, TRAINING_WIRE, FakeD1, coach_turn, flag_on, nutrition_cap, training,
)

TOOL = request_tool.REQUEST_CAPABILITY_TOOL
TRAINING = caps.TRAINING_PLAN_WRITE
NUTRITION = caps.NUTRITION_PLAN_ACCESS
CHANGE_TR = "Bir sonraki antrenmanımdaki ilk egzersize bir set ekle."
CHANGE_EN = "Add one set to the first exercise of my next workout"
PLAN_FAMILY = (frozenset({coach_plan_tools.READ_PLAN_TOOL, TOOL})
               | coach_plan_tools.PLAN_WRITE_TOOL_NAMES | nutrition.TOOL_NAMES)


def _flag_composition(language, adaptive, tools):
    """The b8a4a584 composition (flag-keyed), rebuilt from its parts."""
    prompt = system.ADAPTIVE_COACH_SYSTEM_PROMPT if adaptive else system.COACH_SYSTEM_PROMPT
    if adaptive:
        prompt += "\n\n" + system.COACH_PUBLIC_RESPONSE_POLICY
    if tools:
        prompt += "\n\n" + system.PLAN_MUTATION_POLICY
        if adaptive:
            prompt += "\n\n" + system.ADAPTIVE_EDIT_PRECEDENCE
    return prompt + "\n\n" + system.COACH_LANG_DIRECTIVE[system.coach_lang(language)]


def _names(defs):
    return {d["name"] for d in defs}


def _mentioned_plan_tools(prompt):
    return {name for name in re.findall(r"`([a-z_]+)`", prompt) if name in PLAN_FAMILY}


@pytest.fixture
def adaptive(app):
    previous = app.config.get("AI_ADAPTIVE_PLAN_CONTEXT", False)
    app.config["AI_ADAPTIVE_PLAN_CONTEXT"] = True
    yield
    app.config["AI_ADAPTIVE_PLAN_CONTEXT"] = previous


@pytest.fixture
def open_reads(monkeypatch):
    monkeypatch.setattr(ai_consent, "authorize_operation", lambda _a: None)


def _turn_state(coach_turn, message=CHANGE_TR, generation=5, language="tr"):
    """Prompt state, the static system prompt and the published tool names."""
    with coach_turn(message=message, generation=generation):
        state = ai_coach._coach_prompt_tool_state(OWNER)
        prompt = system.build_coach_system(
            language, adaptive_plan_context=ai_coach._adaptive_plan_context_enabled(),
            plan_mutation_tools=state[0], capability_requests=state[1])
        bedrock = ai_coach._build_bedrock_system("", language, user_id=OWNER)
        names = _names(ai_coach._coach_tool_defs_for_call(OWNER))
    return state, prompt, bedrock, names


# ── Pure composition ─────────────────────────────────────────────────────

def test_constants_are_the_registry_capabilities():
    assert system.CAPABILITY_REQUEST_ORDER == request_tool.CAPABILITIES == (TRAINING, NUTRITION)


def test_without_requests_every_composition_is_byte_identical():
    for language in ("tr", "en", "de"):
        for adaptive in (False, True):
            for tools in (False, True):
                assert system.build_coach_system(
                    language, adaptive_plan_context=adaptive, plan_mutation_tools=tools,
                    capability_requests=(),
                ) == _flag_composition(language, adaptive, tools)


@pytest.mark.parametrize("requested", [(TRAINING,), (NUTRITION,), (TRAINING, NUTRITION),
                                       (NUTRITION, TRAINING)])
def test_the_block_lists_exactly_the_published_enum(requested):
    for adaptive in (False, True):
        prompt = system.build_coach_system(
            "tr", adaptive_plan_context=adaptive, capability_requests=requested)
        block = system.capability_request_policy(requested, adaptive_plan_context=adaptive)
        assert prompt == (_flag_composition("tr", adaptive, False)
                          .replace("\n\n" + system.COACH_LANG_DIRECTIVE["tr"], "")
                          + "\n\n" + block + "\n\n" + system.COACH_LANG_DIRECTIVE["tr"])
        assert prompt.count(system.CAPABILITY_REQUEST_HEADER) == 1
        for capability in system.CAPABILITY_REQUEST_ORDER:
            entry = system.CAPABILITY_REQUEST_ENTRIES[capability]
            assert (entry in prompt) is (capability in requested)
        assert (system.CAPABILITY_REQUEST_ADAPTIVE in prompt) is adaptive
        assert system.PLAN_MUTATION_POLICY not in prompt
        assert system.ADAPTIVE_EDIT_PRECEDENCE not in prompt
        assert _mentioned_plan_tools(prompt) == {TOOL}
    training_at = block.find(system.CAPABILITY_REQUEST_ENTRIES[TRAINING])
    nutrition_at = block.find(system.CAPABILITY_REQUEST_ENTRIES[NUTRITION])
    if training_at >= 0 and nutrition_at >= 0:
        assert training_at < nutrition_at  # registry order, never the caller's


def test_unknown_or_empty_requests_add_nothing():
    for requested in ((), None, ("coach.training_plan_edit",), ("anything",)):
        assert system.capability_request_policy(requested) == ""
        assert system.build_coach_system("en", capability_requests=requested or ()) == \
            _flag_composition("en", False, False)


def test_the_entries_carry_the_exact_tool_argument_and_scope():
    training_entry = system.CAPABILITY_REQUEST_ENTRIES[TRAINING]
    nutrition_entry = system.CAPABILITY_REQUEST_ENTRIES[NUTRITION]
    assert 'capability: "training_plan_write"' in training_entry
    assert 'capability: "nutrition_plan_access"' in nutrition_entry
    # Tier 1 F1: the entries name the required slots; the rules say which offer.
    for entry in (training_entry, nutrition_entry):
        assert "(whose_plan, target, when, request)" in entry
    assert "own + saved_plan + now + explicit_request" in system.CAPABILITY_REQUEST_RULES
    assert "`not_requested`" in system.CAPABILITY_REQUEST_RULES
    assert "nutrition_plan_access" not in training_entry
    assert "training_plan_write" not in nutrition_entry
    # Explicit requests only; advice and ambiguity never call the tool.
    assert "AÇIKÇA" in training_entry
    assert "Tavsiye" in system.CAPABILITY_REQUEST_RULES
    assert "belirsizse aracı çağırma" in system.CAPABILITY_REQUEST_RULES
    assert "en fazla BİR kez" in system.CAPABILITY_REQUEST_RULES


# ── Account-specific consistency (one owner, every permission state) ────

@pytest.mark.parametrize("language", ["tr", "en"])
def test_fresh_adult_without_grant_is_routed_to_the_request_tool(
        app, flag_on, adaptive, coach_turn, monkeypatch, training, open_reads, language):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    state, prompt, bedrock, names = _turn_state(
        coach_turn, CHANGE_TR if language == "tr" else CHANGE_EN, language=language)
    assert state == (False, (TRAINING,))
    assert TOOL in names
    assert not names & (coach_plan_tools.PLAN_WRITE_TOOL_NAMES | {coach_plan_tools.READ_PLAN_TOOL})
    assert system.PLAN_MUTATION_POLICY not in prompt
    assert system.ADAPTIVE_EDIT_PRECEDENCE not in prompt
    assert system.CAPABILITY_REQUEST_ENTRIES[TRAINING] in prompt
    assert system.CAPABILITY_REQUEST_ADAPTIVE in prompt
    assert _mentioned_plan_tools(prompt) <= names
    assert bedrock.startswith(prompt + "\n\n")


def test_granted_owner_keeps_the_shipped_prompt_and_gets_no_request(
        app, flag_on, adaptive, coach_turn, monkeypatch, training, open_reads):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)
    state, prompt, _bedrock, names = _turn_state(coach_turn, generation=d1.generation)
    assert state == (True, ())
    assert prompt == _flag_composition("tr", True, True)  # byte-identical
    assert TOOL not in names
    assert coach_plan_tools.READ_PLAN_TOOL in names
    assert coach_plan_tools.PLAN_MUTATION_TOOL_NAMES <= names
    assert _mentioned_plan_tools(prompt) <= names | coach_plan_tools.PLAN_WRITE_TOOL_NAMES


def test_withdrawal_brings_the_request_back_and_removes_the_policy(
        app, flag_on, adaptive, coach_turn, monkeypatch, training, open_reads):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)
    d1.revoke("coach.training_plan_edit")
    state, prompt, _bedrock, names = _turn_state(coach_turn, generation=d1.generation)
    assert state == (False, (TRAINING,))
    assert system.PLAN_MUTATION_POLICY not in prompt
    assert system.CAPABILITY_REQUEST_ENTRIES[TRAINING] in prompt
    assert TOOL in names and coach_plan_tools.READ_PLAN_TOOL not in names


def test_training_granted_nutrition_missing_composes_each_independently(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, open_reads):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)
    state, prompt, _bedrock, _names_ = _turn_state(coach_turn, generation=d1.generation)
    assert state == (True, (NUTRITION,))
    assert system.PLAN_MUTATION_POLICY in prompt
    assert system.CAPABILITY_REQUEST_ENTRIES[NUTRITION] in prompt
    assert system.CAPABILITY_REQUEST_ENTRIES[TRAINING] not in prompt


def test_nutrition_granted_never_implies_training(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, open_reads):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("nutrition.plan", NUTRITION_PLAN)
    d1.grant("coach.nutrition_plan_access", NCAP_VERSION)
    state, prompt, _bedrock, names = _turn_state(coach_turn, generation=d1.generation)
    assert state == (False, (TRAINING,))
    assert system.PLAN_MUTATION_POLICY not in prompt
    assert system.CAPABILITY_REQUEST_ENTRIES[TRAINING] in prompt
    assert system.CAPABILITY_REQUEST_ENTRIES[NUTRITION] not in prompt
    assert not names & coach_plan_tools.PLAN_WRITE_TOOL_NAMES


def test_both_missing_lists_both_in_registry_order(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, open_reads):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    state, prompt, _bedrock, names = _turn_state(coach_turn)
    assert state == (False, (TRAINING, NUTRITION))
    assert prompt.index(system.CAPABILITY_REQUEST_ENTRIES[TRAINING]) < \
        prompt.index(system.CAPABILITY_REQUEST_ENTRIES[NUTRITION])
    assert TOOL in names


def test_both_granted_has_no_request_block(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, open_reads):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)
    d1.grant("nutrition.plan", NUTRITION_PLAN)
    d1.grant("coach.nutrition_plan_access", NCAP_VERSION)
    state, prompt, _bedrock, _names_ = _turn_state(coach_turn, generation=d1.generation)
    assert state == (True, ())
    assert system.CAPABILITY_REQUEST_HEADER not in prompt


def test_ineligible_account_gets_neither_policy_nor_request(
        app, flag_on, adaptive, coach_turn, monkeypatch, training, open_reads):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.ineligible.add("coach.training_plan_edit")
    state, prompt, _bedrock, names = _turn_state(coach_turn)
    assert state == (False, ())
    assert prompt == _flag_composition("tr", True, False)
    assert not names & PLAN_FAMILY


@pytest.mark.parametrize("message", ["evet", "yes", "hayır", "   "])
def test_confirm_cancel_or_empty_turn_never_composes_the_request(
        app, flag_on, coach_turn, monkeypatch, training, open_reads, message):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    state, prompt, _bedrock, names = _turn_state(coach_turn, message=message)
    assert state == (False, ())
    assert system.CAPABILITY_REQUEST_HEADER not in prompt and TOOL not in names


@pytest.mark.parametrize("message", ["evet", "yes", "hayır", "no"])
def test_granted_owner_confirm_cancel_turn_composes_no_edit_policy(
        app, flag_on, adaptive, coach_turn, monkeypatch, training, open_reads, message):
    """IR_PATH_A_01 P2-1: nothing pending, no command tools, so no policy for them."""
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)
    state, prompt, _bedrock, names = _turn_state(coach_turn, message=message, generation=d1.generation)
    assert state == (False, ())
    assert prompt == _flag_composition("tr", True, False)  # the flag-off bytes
    assert not names & coach_plan_tools.PLAN_WRITE_TOOL_NAMES
    assert _mentioned_plan_tools(prompt) <= names


def test_flag_off_is_the_flag_off_prompt_whatever_the_grants(
        app, coach_turn, monkeypatch, training, open_reads):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    app.config[coach_plan_tools.FLAG_KEY] = False
    state, prompt, _bedrock, _names_ = _turn_state(coach_turn)
    assert state == (False, ())
    assert prompt == _flag_composition("tr", False, False)


def test_outside_an_operation_the_flag_composition_is_unchanged(app, flag_on):
    """Non-operation callers (first-party, legacy tests): tools publish as before."""
    with app.test_request_context("/ask", method="POST"):
        assert ai_coach._coach_prompt_tool_state(OWNER) == (True, ())
        assert ai_coach._coach_prompt_tool_state(None) == (True, ())


def test_no_owner_inside_an_operation_composes_nothing(app, flag_on, coach_turn, monkeypatch):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    with coach_turn():
        assert ai_coach._coach_prompt_tool_state(None) == (False, ())


def test_composing_the_prompt_grants_reads_or_writes_nothing(
        app, flag_on, coach_turn, monkeypatch, training, open_reads):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    before = json.dumps(d1.grants, sort_keys=True), d1.generation
    with coach_turn():
        ai_coach._coach_prompt_tool_state(OWNER)
        ai_coach._build_bedrock_system("", "tr", user_id=OWNER)
        assert request_tool.turn_effect(OWNER) is None  # no request without the tool call
        assert coach_plan_tools.turn_plan_effects(OWNER).get("capability_request") is None
    assert (json.dumps(d1.grants, sort_keys=True), d1.generation) == before


# ── Provider parity: the system text each real loop actually sends ───────

class _OpenAIClient:
    def __init__(self):
        self.calls = []
        outer = self

        class _Completions:
            def create(self, **kwargs):
                outer.calls.append(kwargs)
                return SimpleNamespace(choices=[SimpleNamespace(
                    message=SimpleNamespace(content="ok", tool_calls=None))])

        self.chat = SimpleNamespace(completions=_Completions())


class _BedrockClient:
    def __init__(self):
        self.calls = []
        outer = self

        class _Messages:
            def create(self, **kwargs):
                outer.calls.append(kwargs)
                return SimpleNamespace(stop_reason="end_turn", usage=None, content=[
                    SimpleNamespace(type="text", text="ok")])

        self.messages = _Messages()


def _sent_systems(app, coach_turn, monkeypatch, generation, language="tr"):
    openai, bedrock = _OpenAIClient(), _BedrockClient()
    monkeypatch.setattr(ai_coach, "openai_client", openai)
    monkeypatch.setattr(ai_coach, "bedrock_client", bedrock)
    monkeypatch.setattr(ai_coach, "BEDROCK_PROMPT_CACHE", False)
    with coach_turn(message=CHANGE_TR, generation=generation):
        ai_coach._run_coach_conversation_openai(OWNER, CHANGE_TR, "", [], language)
        ai_coach._run_coach_conversation_bedrock(OWNER, CHANGE_TR, "", [], language)
    sent_openai = openai.calls[0]
    sent_bedrock = bedrock.calls[0]
    openai_system = (sent_openai["messages"][0]["content"] + "\n\n"
                     + sent_openai["messages"][1]["content"])
    openai_tools = {t["function"]["name"] for t in sent_openai["tools"]}
    bedrock_tools = {t["name"] for t in sent_bedrock["tools"]}
    return (sent_openai["messages"][0]["content"], openai_system, openai_tools,
            sent_bedrock["system"], bedrock_tools)


@pytest.mark.usefixtures("synthetic_ai_layer")
@pytest.mark.parametrize("granted", [False, True])
def test_bedrock_and_openai_send_the_same_account_specific_prompt(
        app, flag_on, adaptive, coach_turn, monkeypatch, training, open_reads, granted):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    if granted:
        d1.grant("coach.training_plan_edit", CAP_VERSION)
    static, openai_system, openai_tools, bedrock_system, bedrock_tools = _sent_systems(
        app, coach_turn, monkeypatch, d1.generation)
    assert openai_system == bedrock_system
    assert openai_tools == bedrock_tools
    assert (system.PLAN_MUTATION_POLICY in static) is granted
    assert (system.CAPABILITY_REQUEST_HEADER in static) is (not granted)
    assert (TOOL in bedrock_tools) is (not granted)
    assert _mentioned_plan_tools(static) <= bedrock_tools | coach_plan_tools.PLAN_WRITE_TOOL_NAMES


def test_the_stream_builds_its_system_for_the_turn_owner(monkeypatch):
    """ai_stream passes the owner, so the web stream cannot fall back to the flag."""
    import inspect
    from app.services import ai_stream
    source = inspect.getsource(ai_stream._stream_bedrock)
    assert "_build_bedrock_system(context, language, user_id=user_id)" in source


# ── The instructed reply survives the reply guard unchanged ──────────────

@pytest.mark.parametrize("language, text", [
    ("tr", "Hiçbir değişiklik yapılmadı. Antrenman planında değişiklik için ayrı bir izin "
           "gerekiyor; bu izni uygulamada inceleyip izin verebilir ya da reddedebilirsin. "
           "İzin verirsen isteğini yeniden göndermen yeterli."),
    ("en", "No change was made. Changing your training plan needs a separate permission; "
           "you can review it in the app and allow or decline it. If you allow it, just "
           "send your request again."),
    ("en", "I've sent the permission request, and no change has been made to your plan. "
           "You can review the permission in the app."),
])
def test_the_instructed_reply_is_kept_by_the_guard(app, coach_turn, language, text):
    with coach_turn(message=CHANGE_TR):
        reply, verdict = coach_confirmation.ground_provider_reply(OWNER, language, text)
    assert verdict == coach_confirmation.REPLY_MODEL
    assert reply == text


def test_a_claimed_confirmation_is_still_replaced(app, coach_turn, monkeypatch):
    """Why the block forbids "onay": nothing is pending after a request."""
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)
    with coach_turn(message=CHANGE_TR):
        _reply, verdict = coach_confirmation.ground_provider_reply(
            OWNER, "tr", "Antrenman planı değişikliği onayını bekliyor.")
    assert verdict == coach_confirmation.REPLY_REJECTED


# ── After a request the guard keeps or restates the permission reply ────
# Review of 97026c72, P2-1: partial-ADD recovery asked for sets next to the
# card, and a negated EN passive was rejected into "tell me the sets" copy.

PARTIAL_ADD_EN = "Add Walking Lunges for 15 reps to my leg workout."
INSTRUCTED_EN = ("No change was made. Changing your training plan needs a separate permission; "
                 "you can review it in the app and allow or decline it. If you allow it, just "
                 "send your request again.")


def _partial_add_turn(app, make_user, monkeypatch, *, request, capability=TRAINING, register=True):
    from app.observability import assign_request_id
    from app.services.coach_plan_tools import clarifications as clar_mod
    from tests.test_coach_capability_authority import _register
    from tests.test_coach_plan_mutation_grounding import _split_program
    from tests.test_coach_plan_tools import seed_plan

    user = make_user("capreq-partial-add")
    seed_plan(user.id, _split_program())
    if register:
        _register(monkeypatch, TRAINING, CAP_VERSION)
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    monkeypatch.setattr(ai_consent, "authorize_operation", lambda _a: None)
    with app.test_request_context("/api/v1/coach/messages", method="POST"):
        assign_request_id()
        ai_coach._begin_coach_turn(PARTIAL_ADD_EN, history=[], user_id=user.id)
        with ai_consent.operation_scope(ai_consent.OperationAuthority(user.id, "coach", 5, R2)):
            if request:
                assert request_tool.execute(user.id, offer_args(capability))["outcome"] == "review_offered"
            reply, verdict = coach_confirmation.ground_provider_reply(user.id, "en", INSTRUCTED_EN)
            return reply, verdict, clar_mod.load(user.id)


def test_a_training_request_turn_skips_partial_add_recovery(app, make_user, flag_on, monkeypatch):
    monkeypatch.setattr(request_tool, "CAPABILITY_OFFERS_OPEN", True)  # qualifies the offer path
    reply, verdict, clarification = _partial_add_turn(app, make_user, monkeypatch, request=True)
    assert (reply, verdict) == (INSTRUCTED_EN, coach_confirmation.REPLY_MODEL)
    assert clarification is None  # a later "4" has nothing to complete


def test_a_nutrition_request_turn_also_skips_partial_add_recovery(
        app, make_user, flag_on, nutrition_cap, monkeypatch):
    """IR_PATH_A_01 P2-2: the model may pick the Nutrition enum for this text."""
    reply, verdict, clarification = _partial_add_turn(
        app, make_user, monkeypatch, request=True, capability=NUTRITION)
    assert (reply, verdict) == (INSTRUCTED_EN, coach_confirmation.REPLY_MODEL)
    assert clarification is None


def test_without_a_request_partial_add_recovery_is_unchanged(app, make_user, flag_on, monkeypatch):
    """Nothing offerable (capability closed): the pre-V12 recovery still runs."""
    _reply, verdict, clarification = _partial_add_turn(
        app, make_user, monkeypatch, request=False, register=False)
    assert verdict == coach_confirmation.REPLY_SERVER
    assert clarification is not None


def test_task05_unrouted_explicit_add_keeps_the_model_reply_and_no_recovery(
        app, make_user, flag_on, monkeypatch):
    """PR #603 Task 05: the model did not call the request tool. No offer is
    manufactured from the user's text and the model's reply stands; while the
    Training write capability is still missing (offerable) no clarification is
    stored for an edit that cannot follow."""
    reply, verdict, clarification = _partial_add_turn(app, make_user, monkeypatch, request=False)
    assert (reply, verdict) == (INSTRUCTED_EN, coach_confirmation.REPLY_MODEL)
    assert clarification is None
    assert request_tool.requested_this_turn(OWNER) is None


def _requested_turn(coach_turn, monkeypatch, capability, language, text, message=None):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)
    if message is None:
        message = CHANGE_TR if capability != NUTRITION else "Beslenme planımı göster"
    with coach_turn(message=message):
        if capability is not None:
            assert request_tool.execute(OWNER, offer_args(capability))["outcome"] == "review_offered"
        return coach_confirmation.ground_provider_reply(OWNER, language, text)


@pytest.mark.parametrize("language, text", [
    ("en", "Nothing was changed in your training plan. You can review the permission in the app."),
    ("tr", "Antrenman planı değişikliği onayını bekliyor."),
    ("en", "Your training plan change is waiting for you to confirm."),
])
def test_a_rejected_training_claim_after_a_request_gets_permission_copy(
        app, flag_on, coach_turn, monkeypatch, training, language, text):
    reply, verdict = _requested_turn(coach_turn, monkeypatch, TRAINING, language, text)
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t(
        "coach.capability_request.training_no_change", locale=language)


@pytest.mark.parametrize("text", [
    "Nothing was changed in your training plan. You can review the permission in the app.",
    "Your training plan change is waiting for you to confirm.",
])
def test_without_a_request_rejections_keep_their_copy(app, flag_on, coach_turn, monkeypatch, training, text):
    """No request tool call: the rejection copy is the ordinary one."""
    reply, verdict = _requested_turn(coach_turn, monkeypatch, None, "en", text,
                                     message="Should I add a set to my bench press?")
    assert request_tool.requested_this_turn(OWNER) is None
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert "capability_request" not in str(reply)
    # Tier 1 (12-20): Training write is not authorized here, so the copy must
    # not ask for edit details the owner cannot apply.
    assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale="en")


@pytest.mark.parametrize("text, verdict", [
    ("Nothing was changed in your training plan. You can review the permission in the app.",
     coach_confirmation.REPLY_REJECTED),
    ("I can't change your plan, but here is how to add a set yourself.", coach_confirmation.REPLY_MODEL),
    ("Your training plan change is waiting for you to confirm.", coach_confirmation.REPLY_REJECTED),
])
def test_task05_unrouted_explicit_request_offers_nothing_and_is_grounded_normally(
        app, flag_on, coach_turn, monkeypatch, training, text, verdict):
    """PR #603 Task 05: an explicit request (CHANGE_TR) the model answered in
    prose gets no server-made offer and no typed effect. The reply goes through
    the ordinary guard: kept, or (a false pending claim) the generic copy."""
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)
    with coach_turn(message=CHANGE_TR):
        assert TRAINING in request_tool.offerable(OWNER)  # an offer WAS possible
        reply, got = coach_confirmation.ground_provider_reply(OWNER, "en", text)
        assert request_tool.requested_this_turn(OWNER) is None
        assert request_tool.turn_effect(OWNER) is None
    assert got == verdict
    if verdict == coach_confirmation.REPLY_MODEL:
        assert str(reply) == text
    else:  # the neutral guard copy (no edit possible), never the request copy
        assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale="en")


def test_a_nutrition_request_restates_only_nutrition_claims(
        app, flag_on, coach_turn, monkeypatch, nutrition_cap):
    reply, verdict = _requested_turn(
        coach_turn, monkeypatch, NUTRITION, "en", "Your nutrition plan was changed.")
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t("coach.capability_request.nutrition_no_change", locale="en")
    reply, verdict = _requested_turn(
        coach_turn, monkeypatch, NUTRITION, "en", "Your training plan was changed.")
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale="en")


def test_the_request_copy_exists_in_every_shipped_locale():
    for language in ("tr", "en"):
        for capability in (TRAINING, NUTRITION):
            key = f"coach.capability_request.{capability.split('_')[0]}_no_change"
            assert coach_confirmation.t(key, locale=language) != key
