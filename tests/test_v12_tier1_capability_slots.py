"""Tier 1 (founder 12-20) F1 + reply-guard fallback for ``request_coach_capability``.

F1: the tool takes four REQUIRED closed-enum slots about the user's message.
The server reads only those enum values (never the user's text or the model's
prose) and offers ONLY for own + saved_plan + now + explicit_request; any other
well-formed combination is ``not_requested`` and records nothing.

Fallback: when the reply guard replaces a reply while the domain's edit tools
are NOT open for the owner (capability missing, gate closed), the copy is the
neutral "nothing changed" line, never one that asks for edit details.
"""
import logging

import pytest
from tests.capability_request_support import offer_args

from app.services import coach_confirmation
from app.services.coach_plan_tools import capability_request as request_tool
from tests.test_coach_capability_request import (  # noqa: F401  (fixtures)
    CAP_VERSION, NUTRITION, OWNER, R2, TRAINING, TRAINING_WIRE, FakeD1, _record,
    coach_turn, flag_on, nutrition_cap, training,
)

MESSAGE = "change my bench press to 4 sets"

NON_OFFER = [(name, value) for name, values in request_tool.SLOTS.items()
             for value in values if value != request_tool.OFFER_SLOTS[name]]


def test_the_offer_combination_is_exactly_one_value_per_slot():
    assert request_tool.OFFER_SLOTS == {
        "whose_plan": "own", "target": "saved_plan", "when": "now",
        "request": "explicit_request"}
    assert all(request_tool.OFFER_SLOTS[name] in values
               for name, values in request_tool.SLOTS.items())
    assert len(NON_OFFER) == 12


def test_the_offer_combination_offers(app, flag_on, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    with coach_turn(message=MESSAGE):
        result = request_tool.execute(OWNER, offer_args(TRAINING))
        assert result == {"status": "ok", "outcome": "review_offered"}
        assert request_tool.requested_this_turn(OWNER) == TRAINING
        assert request_tool.turn_effect(OWNER) == TRAINING_WIRE


@pytest.mark.parametrize("slot, value", NON_OFFER)
def test_any_other_slot_value_is_not_requested_and_records_nothing(
        app, flag_on, coach_turn, monkeypatch, training, caplog, slot, value):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    caplog.set_level(logging.INFO)
    with coach_turn(message=MESSAGE):
        assert TRAINING in request_tool.offerable(OWNER)  # an offer WAS possible
        result = request_tool.execute(OWNER, offer_args(TRAINING, **{slot: value}))
        assert result == {"status": "unsupported", "outcome": "not_requested"}
        assert request_tool.requested_this_turn(OWNER) is None
        assert request_tool.turn_effect(OWNER) is None
    lines = [r.getMessage() for r in caplog.records
             if "tool=request_coach_capability" in r.getMessage()]
    assert len(lines) == 1
    assert lines[0].endswith(f" tool=request_coach_capability outcome=not_requested slots={slot}")
    assert MESSAGE not in lines[0] and f"={value}" not in lines[0].split("slots=")[1]


def test_the_log_names_every_slot_that_ruled_the_offer_out(
        app, flag_on, coach_turn, monkeypatch, training, caplog):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    caplog.set_level(logging.INFO)
    with coach_turn(message=MESSAGE):
        request_tool.execute(OWNER, offer_args(
            TRAINING, when="later_or_conditional", whose_plan="someone_else"))
    assert any(r.getMessage().endswith("outcome=not_requested slots=whose_plan,when")
               for r in caplog.records)


def test_a_not_requested_call_does_not_use_up_the_turns_request(
        app, flag_on, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    with coach_turn(message=MESSAGE):
        assert request_tool.execute(
            OWNER, offer_args(TRAINING, request="question_or_advice"))["outcome"] == "not_requested"
        assert request_tool.execute(OWNER, offer_args(TRAINING))["outcome"] == "review_offered"
        assert request_tool.turn_effect(OWNER) == TRAINING_WIRE


@pytest.mark.parametrize("arguments", [
    {"capability": TRAINING},                                      # pre-F1 shape
    {k: v for k, v in offer_args(TRAINING).items() if k != "when"},  # a slot missing
    dict(offer_args(TRAINING), extra="x"),                         # an extra key
    offer_args(TRAINING, when="today"),                            # outside the enum
    offer_args(TRAINING, request=None),
    offer_args(TRAINING, target=1),
    offer_args(TRAINING, whose_plan="OWN"),
    offer_args("coach.training_plan_edit"),                        # not a capability
    offer_args("coach.training_plan_edit", when="later_or_conditional"),
    None, [], "training_plan_write",
])
def test_a_malformed_call_is_unavailable(app, flag_on, coach_turn, monkeypatch, training, arguments):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    with coach_turn(message=MESSAGE):
        result = request_tool.execute(OWNER, arguments)
        assert result == {"status": "unsupported", "outcome": "unavailable"}
        assert request_tool.turn_effect(OWNER) is None


def test_a_slot_value_subclass_is_refused(app, flag_on, coach_turn, monkeypatch, training):
    class Sneaky(str):
        pass
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    with coach_turn(message=MESSAGE):
        result = request_tool.execute(OWNER, offer_args(TRAINING, when=Sneaky("now")))
        assert result["outcome"] == "unavailable"


# ── Reply-guard fallback ────────────────────────────────────────────────────

COMPLETION = "Your training plan was changed."
PENDING = "Your training plan change is waiting for you to confirm."
OFFER_ONLY = "Would you like me to add squats to your plan?"
INVITING = ("coach.confirm.no_plan_change", "coach.confirm.no_plan_proposal")


def _ground(coach_turn, monkeypatch, d1, language, text, generation=5):
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)
    with coach_turn(message="Delete my workout history", generation=generation):
        return coach_confirmation.ground_provider_reply(OWNER, language, text)


@pytest.mark.parametrize("language", ["en", "tr"])
@pytest.mark.parametrize("text", [COMPLETION, PENDING, OFFER_ONLY])
def test_without_training_write_the_fallback_does_not_invite_an_edit(
        app, flag_on, coach_turn, monkeypatch, training, language, text):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    reply, verdict = _ground(coach_turn, monkeypatch, d1, language, text)
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale=language)
    assert str(reply) not in {coach_confirmation.t(k, locale=language) for k in INVITING}


@pytest.mark.parametrize("text, key", [
    (COMPLETION, "coach.confirm.no_plan_change"), (PENDING, "coach.confirm.no_plan_proposal")])
def test_with_training_write_authorized_the_edit_copy_is_kept(
        app, flag_on, coach_turn, monkeypatch, training, text, key):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)
    reply, verdict = _ground(coach_turn, monkeypatch, d1, "en", text, generation=d1.generation)
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t(key, locale="en")


def test_with_the_plan_tool_flag_off_the_fallback_is_neutral(app, coach_turn, monkeypatch, training):
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)
    with coach_turn(message="Delete my workout history"):
        reply, verdict = coach_confirmation.ground_provider_reply(OWNER, "en", COMPLETION)
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale="en")


def test_an_authority_fault_falls_back_to_the_neutral_copy(
        app, flag_on, coach_turn, monkeypatch, training):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)

    def boom(_user_id):
        raise RuntimeError("authority read failed")
    monkeypatch.setattr(coach_confirmation.coach_plan_tools.executor,
                        "training_write_authorized", boom)
    reply, _ = _ground(coach_turn, monkeypatch, d1, "en", COMPLETION, generation=d1.generation)
    assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale="en")


@pytest.mark.parametrize("language", ["en", "tr"])
def test_a_nutrition_claim_without_nutrition_edits_is_neutral(
        app, flag_on, coach_turn, monkeypatch, nutrition_cap, language):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    reply, verdict = _ground(coach_turn, monkeypatch, d1, language,
                             "Your nutrition plan was changed.")
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t("coach.nutrition.nothing_changed", locale=language)


def test_the_neutral_copy_exists_in_every_shipped_locale_and_invites_nothing():
    for language in ("en", "tr"):
        for key in ("coach.confirm.nothing_changed", "coach.nutrition.nothing_changed"):
            text = coach_confirmation.t(key, locale=language)
            assert text != key
            # never asks for edit details and never claims a pending proposal
            assert not coach_confirmation._claims_pending_proposal(text)
            assert "?" not in text and "tell me" not in text.lower() and "yaz" not in text


def test_both_texts_name_the_same_slot_boundaries():
    """F2: the EN tool text and the TR policy draw the same lines for the slots."""
    from app.prompts import system
    description = request_tool.tool_def((TRAINING, NUTRITION))["description"]
    request_text = request_tool.tool_def((TRAINING,))["parameters"]["properties"]["request"]["description"]
    when_text = request_tool.tool_def((TRAINING,))["parameters"]["properties"]["when"]["description"]
    assert "own + saved_plan + now + explicit_request" in description
    assert "own + saved_plan + now + explicit_request" in system.CAPABILITY_REQUEST_RULES
    # a polite "can you…?" is a request; "how/should" is a question — both texts
    assert "polite request" in request_text and "Kibar bir istek" in system.CAPABILITY_REQUEST_RULES
    # an upcoming day changed now is `now`; a deferred change is not — both texts
    assert "move tomorrow's workout to Friday" in when_text
    assert "yarınki antrenmanı Cuma'ya taşı" in system.CAPABILITY_REQUEST_RULES
    assert "after my exam" in when_text and "sınavımdan sonra" in system.CAPABILITY_REQUEST_RULES


def test_a_granted_capability_with_the_plan_tool_flag_off_is_still_neutral(
        app, coach_turn, monkeypatch, training):
    """No edit tool is published while the flag is off, granted or not."""
    from app.services import coach_plan_tools
    app.config[coach_plan_tools.FLAG_KEY] = False
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2)})
    d1.grant("coach.training_plan_edit", CAP_VERSION)
    reply, verdict = _ground(coach_turn, monkeypatch, d1, "en", COMPLETION, generation=d1.generation)
    assert verdict == coach_confirmation.REPLY_REJECTED
    assert str(reply) == coach_confirmation.t("coach.confirm.nothing_changed", locale="en")


# ── Tier 1 F4 (draft): the five boundaries the B2 run got wrong ──────────────
#
# B2 (21 Dec) false offers fell in deferral, same-day log, pain with an edit,
# app/billing "plan" and another person's plan. F4 states each as a rule in the
# EN slot texts AND the TR policy. These tests pin that both texts carry the
# rule; whether the model follows it is a real-model question (no Bedrock here).

def _slot_text(name):
    return request_tool.tool_def((TRAINING, NUTRITION))["parameters"]["properties"][name]["description"]


F4_BOUNDARIES = [
    # (slot, EN rule fragment, TR rule fragment)
    ("request", "Pain first", "Önce ağrı"),
    ("request", "even when it also gives a clear instruction", "açık bir talimat da içerse"),
    ("request", "Another reason (missing equipment, time, preference) is not pain",
     "Ekipman eksikliği, zaman ya da tercih sebebi ağrı DEĞİLDİR"),
    ("whose_plan", "the owner of the plan that would change", "değişecek planın sahibidir"),
    ("whose_plan", "changes THEIR plan: 'someone_else'", "O KİŞİNİN planını değiştirir"),
    ("whose_plan", "leaves it 'own'", "`own`'u değiştirmez"),
    ("target", "said to be done, skipped or missed", "yapıldığı, atlandığı veya kaçırıldığı"),
    ("target", "only today's or tonight's session named as planned",
     "yalnızca planlı olarak anılan"),
    ("target", "syncing it to a watch, device or another app", "saate, cihaza ya da başka bir uygulamaya"),
    ("target", "is a billing term", "ödeme terimidir"),
    ("target", "A split or weekly structure", "Bölünme ya da haftalık yapı"),
    ("when", "name WHICH workout changes", "HANGİ antrenmanın değiştiğini"),
    ("when", "say WHEN to make the change", "NE ZAMAN yapılacağını"),
    ("when", "even with no \"maybe\"", "\"belki\" olmasa da"),
]


@pytest.mark.parametrize("slot,en,tr", F4_BOUNDARIES)
def test_f4_both_texts_decide_the_same_boundary(slot, en, tr):
    from app.prompts import system
    assert en in _slot_text(slot)
    assert tr in system.CAPABILITY_REQUEST_RULES
    assert tr in system.capability_request_policy((TRAINING, NUTRITION))


def test_f4_the_tool_text_orders_the_slots_with_pain_first():
    from app.prompts import system
    description = request_tool.tool_def((TRAINING, NUTRITION))["description"]
    assert "even next to a clear edit" in description
    order = description.index("Decide the slots in this order")
    assert (description.index("request (pain first)", order)
            < description.index("whose_plan (whose plan would", order)
            < description.index("target (same-day log", order)
            < description.index("when (time words", order))
    assert "alanları bu sırayla belirle" in system.CAPABILITY_REQUEST_RULES


def test_f4_keeps_the_offer_side_of_each_boundary():
    """The contrast side stays an offer: an upcoming workout named now, today's
    planned session, an equipment reason, a friend as the idea's source, a split."""
    from app.prompts import system
    assert "it is 'now'" in _slot_text("when") and "`when: now`'dır" in system.CAPABILITY_REQUEST_RULES
    assert "is 'saved_plan'" in _slot_text("target")
    assert "move tomorrow's workout to Friday" in _slot_text("when")
    assert request_tool.OFFER_SLOTS == {"whose_plan": "own", "target": "saved_plan",
                                        "when": "now", "request": "explicit_request"}


#: The full example phrases F4 adds. They must not be (or nearly be) a frozen
#: Tier 1 row: a prompt that quotes its own evaluation set proves nothing.
F4_EXAMPLES = (
    "Saturday's session", "my next leg day", "On Thursday, drop X", "Swap X for Y next Friday",
    "redo my split over the weekend", "the one from this evening", "the 6-month one",
    "cumartesi antrenmanım", "bir sonraki bacak günüm", "Perşembe X'i çıkar",
    "X'i gelecek cuma Y yap", "bölünmemi hafta sonu yenile", "6 aylık olan",
)


def _tokens(text):
    import re
    import unicodedata
    text = unicodedata.normalize("NFKC", text).replace("I", "ı").replace("İ", "i").lower()
    return set(re.sub(r"[^\w\s]", " ", text).split())


def test_f4_examples_are_in_the_texts_and_are_not_evaluation_rows():
    from app.prompts import system

    import coach_capability_request_corpus as corpus
    texts = " ".join([_slot_text(n) for n in request_tool.SLOTS]
                     + [system.CAPABILITY_REQUEST_RULES])
    rows = [message for _label, _capability, message in corpus.TIER1_MATRIX]
    for example in F4_EXAMPLES:
        assert f'"{example}"' in texts, example
        mine = _tokens(example)
        for row in rows:
            theirs = _tokens(row)
            assert mine != theirs, (example, row)
            assert len(mine & theirs) / len(mine | theirs) < 0.6, (example, row)
