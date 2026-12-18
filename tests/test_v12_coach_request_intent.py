"""PR #603 P2 root cause: Coach saved-plan request intent (founder remediation 04).

Three layers, all on the bilingual corpus in ``tests/coach_request_intent_corpus``:

1. ``request_intent.classify`` (pure): category and capability.
2. The reply guard (``coach_confirmation.ground_provider_reply``) with BOTH
   capabilities offerable and open: a negative keeps the model's reply
   (``REPLY_MODEL``) and records no request / typed effect; a positive gets the
   server offer and the exact typed effect, and grants nothing.
3. The native route ``POST /api/v1/coach/messages`` (synthetic provider, real
   pipeline): the persisted assistant reply and ``plan_effects`` on the wire.
"""
import pytest

from app.services import coach_capabilities as caps
from app.services import coach_confirmation
from app.services.coach_plan_tools import capability_request as request_tool
from app.services.coach_plan_tools import request_intent
from tests import coach_request_intent_corpus as corpus
from tests.test_coach_capability_authority import NUTRITION_PLAN, R2, _record
from tests.test_coach_capability_request import (  # noqa: F401  (fixtures)
    NUTRITION_WIRE, OWNER, TRAINING_WIRE, FakeD1, coach_turn, flag_on, nutrition_cap, training,
)

TRAINING = caps.TRAINING_PLAN_WRITE
NUTRITION = caps.NUTRITION_PLAN_ACCESS
PROSE = "Good question. Keep the effort steady, rest well and check in after your next session."
WIRE = {TRAINING: TRAINING_WIRE, NUTRITION: NUTRITION_WIRE}
POSITIVE = ([(m, TRAINING) for m in corpus.TRAINING_POSITIVE]
            + [(m, NUTRITION) for m in corpus.NUTRITION_POSITIVE])
REVIEW_EXAMPLES = (corpus.REVIEW_1_NEGATIVE + corpus.REVIEW_2_FALSE_OFFERS
                   + corpus.REVIEW_2_CORRECT_NEGATIVES + corpus.REVIEW_2_PAIN_KEPT_NEGATIVE
                   + corpus.REVIEW_3_FALSE_OFFERS + corpus.REVIEW_4_FALSE_OFFERS)


def _language(message):
    return "tr" if any(c in message for c in "çğıöşüÇĞİÖŞÜ") else "en"


# ── 1. classifier ─────────────────────────────────────────────────────────

def test_corpus_size_and_review_coverage():
    assert len(POSITIVE) >= 70 and len(corpus.NEGATIVE) >= 200
    assert set(REVIEW_EXAMPLES) <= set(corpus.NEGATIVE)
    assert set(corpus.REVIEW_2_TRAINING_POSITIVES) <= set(corpus.TRAINING_POSITIVE)
    assert set(corpus.REVIEW_3_POSITIVES) <= set(corpus.TRAINING_POSITIVE)
    assert set(corpus.REVIEW_4_POSITIVES) <= set(corpus.TRAINING_POSITIVE)
    assert set(corpus.REVIEW_2_NUTRITION_POSITIVES) <= set(corpus.NUTRITION_POSITIVE)
    assert not set(m for m, _ in POSITIVE) & set(corpus.NEGATIVE)
    languages = {_language(m) for m, _ in POSITIVE} | {_language(m) for m in corpus.NEGATIVE}
    assert languages == {"en", "tr"}


@pytest.mark.parametrize("message,capability", POSITIVE)
def test_positive_requests_map_to_their_capability(message, capability):
    intent = request_intent.classify(message)
    assert intent.capability == capability
    assert request_tool.explicit_intent_capability(message) == capability


@pytest.mark.parametrize("message", corpus.NEGATIVE)
def test_negative_corpus_carries_no_capability(message):
    assert request_intent.classify(message).capability is None
    assert request_tool.explicit_intent_capability(message) is None


@pytest.mark.parametrize("message,kind", corpus.CATEGORY_EXAMPLES)
def test_each_distinguished_category(message, kind):
    assert kind in request_intent.KINDS
    assert request_intent.classify(message).kind == kind


@pytest.mark.parametrize("message", [
    "I'd like you to add a set to bench press",
    "I’d like you to add a set to bench press",
    "Iʼd like you to update my workout plan",
    "Id like you to update my workout plan please",  # no apostrophe at all: not expanded
])
def test_review_p3_1_contracted_i_would_like_you_to(message):
    expected = None if message.startswith("Id ") else TRAINING
    assert request_intent.classify(message).capability == expected


@pytest.mark.parametrize("value", [None, 3, b"change my plan", ["change my plan"], {}, "", " \n "])
def test_non_text_or_empty_input_is_other(value):
    assert request_intent.classify(value) == request_intent.Intent(request_intent.OTHER)


# ── 2. reply guard: actual reply + typed effect ─────────────────────────────

def _both_open(monkeypatch):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2), "nutrition.plan": _record(NUTRITION_PLAN)})
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)
    return d1


def _ground(coach_turn, message, language):
    with coach_turn(message=message):
        offerable = set(request_tool.offerable(OWNER))
        reply, verdict = coach_confirmation.ground_provider_reply(OWNER, language, PROSE)
        from app.services import coach_plan_tools
        changed = coach_plan_tools.plan_changed_this_turn()
        return (offerable, str(reply), verdict, request_tool.requested_this_turn(OWNER),
                request_tool.turn_effect(OWNER), changed)


@pytest.mark.parametrize("message", corpus.NEGATIVE)
def test_negative_corpus_keeps_the_model_reply_and_no_effect(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, message):
    d1 = _both_open(monkeypatch)
    before = (d1.generation, dict(d1.grants))
    offerable, reply, verdict, requested, effect, changed = _ground(
        coach_turn, message, _language(message))
    if message.strip():
        assert offerable == {TRAINING, NUTRITION}  # the offer WAS possible
    assert (reply, verdict) == (PROSE, coach_confirmation.REPLY_MODEL)
    assert (requested, effect) == (None, None)
    assert (d1.generation, d1.grants, changed) == (*before, False)


@pytest.mark.parametrize("message,capability", POSITIVE)
def test_positive_corpus_gets_the_offer_and_grants_nothing(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, message, capability):
    d1 = _both_open(monkeypatch)
    before = (d1.generation, dict(d1.grants))
    language = _language(message)
    _offerable, reply, verdict, requested, effect, changed = _ground(coach_turn, message, language)
    key = coach_confirmation._REQUEST_COPY[capability][1]
    assert (verdict, requested, effect) == (coach_confirmation.REPLY_SERVER, capability, WIRE[capability])
    assert reply == coach_confirmation.t(key, locale=language)
    assert (d1.generation, d1.grants, changed) == (*before, False)


@pytest.mark.parametrize("message,capability", [
    ("Add Romanian deadlifts to my leg day", TRAINING), ("Show my meal plan", NUTRITION)])
def test_a_granted_capability_is_never_offered_and_the_reply_stands(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, message, capability):
    from tests.test_coach_capability_authority import CAP_VERSION
    from tests.test_coach_capability_request import NCAP_VERSION
    FakeD1(monkeypatch, **{"coach.conversation": _record(R2), "nutrition.plan": _record(NUTRITION_PLAN),
                           "coach.training_plan_edit": _record(CAP_VERSION),
                           "coach.nutrition_plan_access": _record(NCAP_VERSION)})
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)
    _o, reply, verdict, requested, effect, _c = _ground(coach_turn, message, "en")
    assert (requested, effect) == (None, None)
    assert verdict != coach_confirmation.REPLY_SERVER or reply != coach_confirmation.t(
        coach_confirmation._REQUEST_COPY[capability][1], locale="en")


# ── 3. the native route, end to end ──────────────────────────────────────

from tests.coach_lifecycle_support import bedrock, end  # noqa: E402,F401  (fixture)
from tests.test_mobile_coach_api import POST_PATH, alice, bearer, mobile  # noqa: E402,F401

_NO_CHANGE = {"changed": False, "pending_confirmation": False, "proposal_id": None}


def _route(app, mobile, bearer, bedrock, alice, monkeypatch, message):
    """Real native route, pipeline, Bedrock tool loop and reply guard; the
    scripted model answers in prose and calls no tool."""
    from app.services import ai_consent, ai_consent_disclosures
    from app.services.coach_plan_tools import nutrition
    FakeD1(monkeypatch, generation=1, **{"coach.conversation": _record(R2),
                                         "nutrition.plan": _record(NUTRITION_PLAN)})
    # The synthetic layer runs the route's Coach operation at its own version.
    nutrition_version = ai_consent_disclosures.LAUNCH_VERSIONS.get(
        ai_consent.BINDINGS["nutrition_plan"][0])
    monkeypatch.setattr(nutrition, "APPROVED_NUTRITION_READ_DISCLOSURES", frozenset(
        nutrition.APPROVED_NUTRITION_READ_DISCLOSURES | {("synthetic-layer-test", nutrition_version)}))
    calls = bedrock.turn(end(PROSE))
    response = mobile.post(POST_PATH, headers=bearer(alice), json={"message": message})
    assert len(calls()) == 1
    assert response.status_code == 200
    body = response.get_json()
    assistant = [m for m in body["messages"] if m["role"] == "assistant"]
    assert len(assistant) == 1
    return assistant[0]["text"], body["plan_effects"]


@pytest.mark.usefixtures("synthetic_ai_layer")
@pytest.mark.parametrize("message", REVIEW_EXAMPLES)
def test_route_review_examples_keep_the_reply_and_publish_no_request(
        app, mobile, bearer, bedrock, alice, flag_on, monkeypatch, training, nutrition_cap, message):
    text, effects = _route(app, mobile, bearer, bedrock, alice, monkeypatch, message)
    assert text == PROSE
    assert "capability_request" not in effects
    assert effects["training_plan"] == _NO_CHANGE


@pytest.mark.usefixtures("synthetic_ai_layer")
@pytest.mark.parametrize("message,capability", [
    *[(m, TRAINING) for m in corpus.REVIEW_2_TRAINING_POSITIVES + corpus.REVIEW_3_POSITIVES
                          + corpus.REVIEW_4_POSITIVES],
    *[(m, NUTRITION) for m in corpus.REVIEW_2_NUTRITION_POSITIVES],
])
def test_route_genuine_requests_publish_the_exact_offer_and_change_nothing(
        app, mobile, bearer, bedrock, alice, flag_on, monkeypatch, training, nutrition_cap,
        message, capability):
    text, effects = _route(app, mobile, bearer, bedrock, alice, monkeypatch, message)
    assert effects["capability_request"] == WIRE[capability]
    assert effects["training_plan"] == _NO_CHANGE
    # The route answers in the account's language (alice: en), whatever the turn's.
    assert text == coach_confirmation.t(coach_confirmation._REQUEST_COPY[capability][1], locale="en")
