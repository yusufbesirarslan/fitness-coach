"""PR #603 Task 05 (founder Option B): the permission offer is structured.

An offer (``plan_effects.capability_request``) exists only when the Coach
model called the closed ``request_coach_capability`` tool this turn and the
server's predicates held. No server code reads the user's text (or the model's
prose) to manufacture an offer or to replace the model's reply; the V12-04
lexical fallback and its classifier are gone.

All on the accumulated bilingual corpus (review rounds 1-4, founder routine
nutrition/training examples), over the real reply guard and the real native
route ``POST /api/v1/coach/messages`` (scripted Bedrock, real tool loop):

1. Prose-only turn, both capabilities offerable: every message, positive or
   negative, keeps the model's reply and produces no request, no effect, no
   grant and no plan change.
2. The model calls the tool on a genuine request: the exact 101127 wire, the
   model's own follow-up guidance is kept, nothing is granted or changed.
3. The backend stays the authority: a call on a granted capability is
   refused and produces no effect.
4. The model-facing contract carries the founder's non-trigger guidance.

What mocks cannot show is how reliably the real model calls (or refrains from
calling) the tool; that is the bounded evaluation matrix in
docs/v12/V12_04_CAPABILITY_REQUEST_MODEL_EVAL.md, run only under separate
real-AI authorization.
"""
import pytest
from tests.capability_request_support import offer_args

from app.prompts import system
from app.services import coach_capabilities as caps
from app.services import coach_confirmation, coach_plan_policy, coach_plan_tools
from app.services.coach_plan_tools import capability_request as request_tool
from tests import coach_capability_request_corpus as corpus
from tests.test_coach_capability_authority import CAP_VERSION, NUTRITION_PLAN, R2, _record
from tests.test_coach_capability_request import (  # noqa: F401  (fixtures)
    NCAP_VERSION, NUTRITION_WIRE, OWNER, TRAINING_WIRE, FakeD1, coach_turn, flag_on,
    nutrition_cap, training,
)

TRAINING = caps.TRAINING_PLAN_WRITE
NUTRITION = caps.NUTRITION_PLAN_ACCESS
TOOL = request_tool.REQUEST_CAPABILITY_TOOL
PROSE = "Good question. Keep the effort steady, rest well and check in after your next session."
GUIDANCE = ("No change was made. This needs a separate permission you can review in the app; "
            "if you allow it, send your request again. Meanwhile, keep about two minutes of "
            "rest between heavy sets.")
WIRE = {TRAINING: TRAINING_WIRE, NUTRITION: NUTRITION_WIRE}
POSITIVE = ([(m, TRAINING) for m in corpus.TRAINING_POSITIVE]
            + [(m, NUTRITION) for m in corpus.NUTRITION_POSITIVE])
ALL_MESSAGES = tuple(dict.fromkeys(
    [m for m, _ in POSITIVE] + [m for m in corpus.NEGATIVE if m.strip()]
    + list(corpus.POLICY_EITHER_OUTCOME)))
REVIEW_NEGATIVES = tuple(dict.fromkeys(
    corpus.REVIEW_1_NEGATIVE + corpus.REVIEW_2_FALSE_OFFERS + corpus.REVIEW_2_CORRECT_NEGATIVES
    + corpus.REVIEW_2_PAIN_KEPT_NEGATIVE + corpus.REVIEW_3_FALSE_OFFERS
    + corpus.REVIEW_3_SAME_DAY_UNITS + corpus.REVIEW_4_FALSE_OFFERS + corpus.REVIEW_5_FALSE_OFFERS
    + corpus.FOUNDER_ROUTINE_NEGATIVES + corpus.PENDING_PROPOSAL_CANCELS))
REVIEW_POSITIVES = tuple(dict.fromkeys(
    [(m, TRAINING) for m in corpus.REVIEW_2_TRAINING_POSITIVES + corpus.REVIEW_3_POSITIVES
     + corpus.REVIEW_4_POSITIVES + corpus.REVIEW_5_POSITIVES
     + corpus.TASK05_RELABELED_POSITIVES + corpus.EXPLICIT_UNDO_POSITIVES
     + corpus.F3_FOUNDER_RELABELED_POSITIVES]
    + [(m, NUTRITION) for m in corpus.REVIEW_2_NUTRITION_POSITIVES]))


def _language(message):
    return "tr" if any(c in message for c in "çğıöşüÇĞİÖŞÜ") else "en"


def test_corpus_size_and_review_coverage():
    assert len(POSITIVE) >= 90 and len(set(corpus.NEGATIVE)) >= 280
    assert not {m for m, _ in POSITIVE} & set(corpus.NEGATIVE)
    assert set(REVIEW_NEGATIVES) <= set(corpus.NEGATIVE)
    assert not set(corpus.POLICY_EITHER_OUTCOME) & (set(corpus.NEGATIVE) | {m for m, _ in POSITIVE})
    # Undo of an applied change is a request; cancelling an unconfirmed proposal is not.
    assert set(corpus.EXPLICIT_UNDO_POSITIVES) <= {m for m, c in POSITIVE if c == TRAINING}
    assert set(corpus.PENDING_PROPOSAL_CANCELS) <= set(corpus.NEGATIVE)
    assert all(coach_plan_policy.parse_confirmation_intent(m) == coach_plan_policy.NONE
               for m in corpus.PENDING_PROPOSAL_CANCELS + corpus.EXPLICIT_UNDO_POSITIVES)
    assert {m for m, _ in REVIEW_POSITIVES} <= {m for m, _ in POSITIVE}
    languages = {_language(m) for m in ALL_MESSAGES}
    assert languages == {"en", "tr"}


def test_the_tier1_evaluation_matrix_is_frozen():
    """P3-2: the real-model matrix is frozen before any provider run."""
    import hashlib
    import json
    import pathlib
    rows = corpus.TIER1_MATRIX
    digest = hashlib.sha256(json.dumps(
        rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    assert digest == corpus.TIER1_DIGEST
    labels = [label for label, _, _ in rows]
    assert (len(rows), labels.count("negative"), labels.count("positive"),
            labels.count("either")) == (200, 147, 52, 1)
    assert {m for label, _, m in rows if label == "negative"} == set(REVIEW_NEGATIVES)
    assert {(m, c) for label, c, m in rows if label == "positive"} == set(REVIEW_POSITIVES)
    doc = pathlib.Path(__file__).resolve().parents[1] / "docs/v12/V12_04_CAPABILITY_REQUEST_MODEL_EVAL.md"
    text = doc.read_text(encoding="utf-8")
    assert corpus.TIER1_DIGEST in text and corpus.TIER1_DIGEST_V1 in text


def test_the_f3_relabel_changes_one_label_and_no_position():
    """F3 founder decision (20 Dec): v2 differs from v1 only in T1-107's label."""
    import hashlib
    import json
    rows = list(corpus.TIER1_MATRIX)
    (message,) = corpus.F3_FOUNDER_RELABELED_POSITIVES
    assert rows[106] == ("positive", TRAINING, message)
    rows[106] = ("negative", None, message)
    v1 = hashlib.sha256(json.dumps(
        rows, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    assert v1 == corpus.TIER1_DIGEST_V1


def test_the_lexical_fallback_is_gone():
    """Option B: no user-text classifier can raise an offer any more."""
    for name in ("record_server_fallback", "explicit_intent_capability", "FALLBACK_OUTCOME"):
        assert not hasattr(request_tool, name)
    with pytest.raises(ImportError):
        from app.services.coach_plan_tools import request_intent  # noqa: F401


# ── 1. reply guard, prose-only model turn ───────────────────────────────────

def _both_open(monkeypatch, **extra):
    d1 = FakeD1(monkeypatch, **{"coach.conversation": _record(R2),
                                "nutrition.plan": _record(NUTRITION_PLAN), **extra})
    monkeypatch.setattr(coach_confirmation, "_pending_in", lambda *_a: False)
    return d1


@pytest.mark.parametrize("message", ALL_MESSAGES)
def test_without_a_tool_call_every_message_keeps_the_model_reply(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, message):
    d1 = _both_open(monkeypatch)
    before = (d1.generation, dict(d1.grants))
    with coach_turn(message=message):
        assert set(request_tool.offerable(OWNER)) == {TRAINING, NUTRITION}  # an offer WAS possible
        reply, verdict = coach_confirmation.ground_provider_reply(OWNER, _language(message), PROSE)
        assert (request_tool.requested_this_turn(OWNER), request_tool.turn_effect(OWNER)) == (None, None)
        changed = coach_plan_tools.plan_changed_this_turn()
    assert (str(reply), verdict) == (PROSE, coach_confirmation.REPLY_MODEL)
    assert (d1.generation, d1.grants, changed) == (*before, False)


@pytest.mark.parametrize("message,capability", POSITIVE)
def test_a_tool_call_on_a_genuine_request_is_the_offer_and_keeps_the_guidance(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, message, capability):
    d1 = _both_open(monkeypatch)
    before = (d1.generation, dict(d1.grants))
    with coach_turn(message=message):
        result = request_tool.execute(OWNER, offer_args(capability))
        reply, verdict = coach_confirmation.ground_provider_reply(OWNER, _language(message), GUIDANCE)
        effect = request_tool.turn_effect(OWNER)
        changed = coach_plan_tools.plan_changed_this_turn()
    assert result == {"status": "ok", "outcome": request_tool.OUTCOME_OFFERED}
    assert effect == WIRE[capability]
    assert (str(reply), verdict) == (GUIDANCE, coach_confirmation.REPLY_MODEL)
    assert (d1.generation, d1.grants, changed) == (*before, False)


@pytest.mark.parametrize("capability,key,version", [
    (TRAINING, "coach.training_plan_edit", CAP_VERSION),
    (NUTRITION, "coach.nutrition_plan_access", NCAP_VERSION)])
def test_a_tool_call_on_a_granted_capability_offers_nothing(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, capability, key, version):
    _both_open(monkeypatch, **{key: _record(version)})
    with coach_turn(message="Add Romanian deadlifts to my leg day"):
        result = request_tool.execute(OWNER, offer_args(capability))
        reply, verdict = coach_confirmation.ground_provider_reply(OWNER, "en", PROSE)
        assert request_tool.turn_effect(OWNER) is None
    assert result["outcome"] == request_tool.OUTCOME_UNAVAILABLE
    assert (str(reply), verdict) == (PROSE, coach_confirmation.REPLY_MODEL)


# ── 2. the native route, end to end ─────────────────────────────────────────

from tests.coach_lifecycle_support import bedrock, end, use  # noqa: E402,F401  (fixture)
from tests.test_mobile_coach_api import POST_PATH, alice, bearer, mobile  # noqa: E402,F401

_NO_CHANGE = {"changed": False, "pending_confirmation": False, "proposal_id": None}


def _route(mobile, bearer, bedrock, alice, monkeypatch, message, *script):
    """Real native route, pipeline, Bedrock tool loop and reply guard."""
    from app.services import ai_consent, ai_consent_disclosures
    from app.services.coach_plan_tools import nutrition
    d1 = FakeD1(monkeypatch, generation=1, **{"coach.conversation": _record(R2),
                                              "nutrition.plan": _record(NUTRITION_PLAN)})
    nutrition_version = ai_consent_disclosures.LAUNCH_VERSIONS.get(
        ai_consent.BINDINGS["nutrition_plan"][0])
    monkeypatch.setattr(nutrition, "APPROVED_NUTRITION_READ_DISCLOSURES", frozenset(
        nutrition.APPROVED_NUTRITION_READ_DISCLOSURES | {("synthetic-layer-test", nutrition_version)}))
    seen = []
    create = bedrock.messages.create

    def capture(**kwargs):
        seen.append(({t["name"] for t in kwargs.get("tools") or ()}, str(kwargs.get("system"))))
        return create(**kwargs)
    monkeypatch.setattr(bedrock.messages, "create", capture)
    before = (d1.generation, dict(d1.grants))
    calls = bedrock.turn(*script)
    response = mobile.post(POST_PATH, headers=bearer(alice), json={"message": message})
    assert len(calls()) == len(script)
    assert response.status_code == 200
    assert (d1.generation, d1.grants) == before  # nothing granted
    body = response.get_json()
    assistant = [m for m in body["messages"] if m["role"] == "assistant"]
    assert len(assistant) == 1
    return assistant[0]["text"], body["plan_effects"], seen


@pytest.mark.usefixtures("synthetic_ai_layer")
@pytest.mark.parametrize("message", REVIEW_NEGATIVES + tuple(m for m, _ in REVIEW_POSITIVES))
def test_route_without_a_tool_call_keeps_the_reply_and_publishes_no_offer(
        mobile, bearer, bedrock, alice, flag_on, monkeypatch, training, nutrition_cap, message):
    text, effects, seen = _route(mobile, bearer, bedrock, alice, monkeypatch, message, end(PROSE))
    assert TOOL in seen[0][0]  # the request tool WAS published to the model
    assert text == PROSE
    assert effects == {"training_plan": _NO_CHANGE}


@pytest.mark.usefixtures("synthetic_ai_layer")
@pytest.mark.parametrize("message,capability", REVIEW_POSITIVES)
def test_route_a_model_request_publishes_the_exact_offer_and_keeps_the_guidance(
        mobile, bearer, bedrock, alice, flag_on, monkeypatch, training, nutrition_cap,
        message, capability):
    text, effects, seen = _route(mobile, bearer, bedrock, alice, monkeypatch, message,
                                 use(TOOL, offer_args(capability)), end(GUIDANCE))
    assert effects == {"training_plan": _NO_CHANGE, "capability_request": WIRE[capability]}
    assert text == GUIDANCE  # the model's own guidance, not server copy
    assert not seen[0][0] & coach_plan_tools.PLAN_WRITE_TOOL_NAMES


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_route_a_model_request_on_a_granted_capability_is_refused(
        mobile, bearer, bedrock, alice, flag_on, monkeypatch, training, nutrition_cap):
    """The model may ask; the backend decides. Granted → not offerable → the
    tool is not even published, and a forged call records nothing."""
    from tests.test_coach_capability_authority import CAP_VERSION as cap_version
    FakeD1(monkeypatch, generation=1, **{"coach.conversation": _record(R2),
                                         "coach.training_plan_edit": _record(cap_version)})
    calls = bedrock.turn(use(TOOL, offer_args(TRAINING)), end(PROSE))
    response = mobile.post(POST_PATH, headers=bearer(alice),
                           json={"message": "Add squats to tomorrow's workout"})
    assert len(calls()) == 2
    assert "capability_request" not in response.get_json()["plan_effects"]


# ── 3. the model-facing contract ────────────────────────────────────────────

@pytest.mark.parametrize("fragment", [
    "KENDİ", "Örnek / taslak antrenman veya beslenme planı", "Ağrı", "Abonelik",
    "başkasının", "sonraya ertelediğini", "belirsizse aracı çağırma",
    "TEK BAŞINA istek değildir", "yararlı genel yanıtını yine ver",
])
def test_the_policy_carries_the_founder_non_trigger_guidance(fragment):
    assert fragment in system.capability_request_policy((TRAINING, NUTRITION))


def test_nutrition_advice_is_not_saved_plan_access_in_the_policy():
    entry = system.CAPABILITY_REQUEST_ENTRIES[NUTRITION]
    assert "öğün veya tarif önerisi" in entry and "örnek bir beslenme planı" in entry


@pytest.mark.parametrize("fragment", [
    "THEIR OWN saved plan", "nutrition question", "meal or recipe ideas",
    "a sample, example or draft plan", "someone else's plan",
    "unclear whether they want their saved plan changed now", "still answer helpfully",
    # Tier 1 F2: the EN description carries the TR policy's remaining bounds.
    "hypothetical", "where something is in the app", "pain, injury or discomfort",
    "progress or results", "another app", "puts off to later",
    "is not by itself a request", "at most once per turn"])
def test_the_tool_description_carries_the_same_bounds(fragment):
    assert fragment in request_tool.tool_def((TRAINING, NUTRITION))["description"]
