"""PR #603 Task 05 closure: the structured capability request on the STREAMING path.

The independent Task 05 review exercised the reply guard and the native
non-streaming route only. This module characterizes the streaming Bedrock tool
loop (``ai_stream.stream_coach_answer``, the engine behind web ``/ask/stream``)
over the same corpus, with the real tool dispatcher, request tool and reply
grounding; only the provider stream is scripted.

Pinned:

1. A prose-only streamed turn keeps the model's reply exactly (deltas and the
   done frame), records no request, no effect, no grant and no plan change,
   although the request tool WAS published to the model.
2. A streamed ``request_coach_capability`` call yields the exact
   ``{capability, purpose}`` turn effect the native route publishes, keeps the
   model's own follow-up guidance and publishes no plan-write tool.
3. The backend stays the authority: on a granted capability the tool is not
   published and a forged streamed call records nothing.
4. Streaming and non-streaming agree: for the same message and the same model
   script, the native route body and the streamed turn carry the same reply
   text and the same capability effect.
5. Transport boundary (characterization, unchanged by Task 05): the stream
   pipeline's frames are meta/delta/done/error only; no frame carries a
   ``capability_request`` (the card is a native ``plan_effects`` member).
"""
import pytest
from tests.capability_request_support import offer_args

from app.observability import assign_request_id
from app.services import ai_coach, ai_pipeline, ai_stream, coach_plan_tools
from app.services.coach_plan_tools import capability_request as request_tool
from tests import coach_capability_request_corpus as corpus
from tests.test_ai_stream import _FakeBedrock, _FakeStream, _final, _text_block, _tool_use_block
from tests.test_coach_capability_authority import CAP_VERSION, R2, _record
from tests.test_coach_capability_request import (  # noqa: F401  (fixtures)
    NCAP_VERSION, OWNER, FakeD1, _operation, coach_turn, flag_on, nutrition_cap, training,
)
from tests.test_v12_coach_structured_capability_request import (
    GUIDANCE, NUTRITION, PROSE, REVIEW_NEGATIVES, REVIEW_POSITIVES, TOOL, TRAINING, WIRE,
    _both_open, _language,
)

pytestmark = pytest.mark.usefixtures("synthetic_ai_layer")


@pytest.fixture
def stream_provider(monkeypatch):
    def forbidden(*_a, **_k):
        raise AssertionError("no fallback provider may run")
    monkeypatch.setattr(ai_coach, "BEDROCK_ENABLED", True)
    monkeypatch.setattr(ai_coach, "_anthropic", ai_coach._anthropic or object())
    monkeypatch.setattr(ai_coach, "_run_coach_conversation_openai", forbidden)

    def install(*turns):
        fake = _FakeBedrock(turns)
        monkeypatch.setattr(ai_coach, "bedrock_client", fake)
        return fake
    return install


def _prose_turn(text=PROSE):
    return _FakeStream([text], _final("end_turn", [_text_block(text)]))


def _request_turn(capability, preamble=None):
    content = ([_text_block(preamble)] if preamble else []) + [
        _tool_use_block(TOOL, "t1", offer_args(capability))]
    return _FakeStream([preamble] if preamble else [], _final("tool_use", content))


def _streamed(coach_turn, message):
    """One streamed Coach turn inside a real Coach operation."""
    with coach_turn(message=message):
        assign_request_id()
        events = list(ai_stream.stream_coach_answer(
            OWNER, message, "", [], language=_language(message)))
        effect = request_tool.turn_effect(OWNER)
        requested = request_tool.requested_this_turn(OWNER)
        changed = coach_plan_tools.plan_changed_this_turn()
    deltas = "".join(e.get("text") or "" for e in events if e["type"] == "delta")
    done = [e for e in events if e["type"] == "done"]
    assert [e["type"] for e in events if e["type"] not in ("delta",)] == ["done"]
    return deltas, str(done[0]["text"]), effect, requested, changed


def _published(fake, index=0):
    return {t["name"] for t in fake.calls[index].get("tools") or ()}


# ── 1. prose only ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("message", REVIEW_NEGATIVES + tuple(m for m, _ in REVIEW_POSITIVES)
                         + corpus.POLICY_EITHER_OUTCOME)
def test_stream_without_a_tool_call_keeps_the_reply_and_offers_nothing(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, stream_provider,
        message):
    d1 = _both_open(monkeypatch)
    before = (d1.generation, dict(d1.grants))
    fake = stream_provider(_prose_turn())
    deltas, done, effect, requested, changed = _streamed(coach_turn, message)
    assert TOOL in _published(fake)  # an offer WAS possible
    assert (deltas, done) == (PROSE, PROSE)
    assert (effect, requested, changed) == (None, None, False)
    assert (d1.generation, d1.grants) == before


# ── 2. the model's call ─────────────────────────────────────────────────────

@pytest.mark.parametrize("message,capability", REVIEW_POSITIVES)
def test_stream_model_request_is_the_exact_offer_and_keeps_the_guidance(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, stream_provider,
        message, capability):
    d1 = _both_open(monkeypatch)
    before = (d1.generation, dict(d1.grants))
    fake = stream_provider(_request_turn(capability), _prose_turn(GUIDANCE))
    deltas, done, effect, requested, changed = _streamed(coach_turn, message)
    assert len(fake.calls) == 2
    assert not _published(fake) & coach_plan_tools.PLAN_WRITE_TOOL_NAMES
    assert effect == WIRE[capability]
    assert requested == capability
    assert (deltas, done) == (GUIDANCE, GUIDANCE)  # the model's own guidance
    assert (d1.generation, d1.grants, changed) == (*before, False)


@pytest.mark.parametrize("capability", [TRAINING, NUTRITION])
def test_stream_prose_before_the_request_call_is_kept_with_the_guidance(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, stream_provider,
        capability):
    """The request tool writes nothing, so its preamble is not held (unlike plan
    writes): what the user saw is exactly what the turn answers."""
    _both_open(monkeypatch)
    preamble = "Sure. "
    stream_provider(_request_turn(capability, preamble), _prose_turn(GUIDANCE))
    deltas, done, effect, _, _ = _streamed(coach_turn, "Add Romanian deadlifts to my leg day")
    assert (deltas, done) == (preamble + GUIDANCE, preamble + GUIDANCE)
    assert effect == WIRE[capability]


# ── 3. the backend decides ──────────────────────────────────────────────────

@pytest.mark.parametrize("capability,key,version", [
    (TRAINING, "coach.training_plan_edit", CAP_VERSION),
    (NUTRITION, "coach.nutrition_plan_access", NCAP_VERSION)])
def test_stream_forged_call_on_a_granted_capability_records_nothing(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, stream_provider,
        capability, key, version):
    _both_open(monkeypatch, **{key: _record(version)})
    stream_provider(_request_turn(capability), _prose_turn())
    deltas, done, effect, requested, _ = _streamed(coach_turn, "Add Romanian deadlifts to my leg day")
    assert (effect, requested) == (None, None)
    assert (deltas, done) == (PROSE, PROSE)


def test_stream_publishes_no_request_tool_when_everything_is_granted(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, stream_provider):
    _both_open(monkeypatch, **{"coach.training_plan_edit": _record(CAP_VERSION),
                               "coach.nutrition_plan_access": _record(NCAP_VERSION)})
    fake = stream_provider(_prose_turn())
    _streamed(coach_turn, "Add Romanian deadlifts to my leg day")
    assert TOOL not in _published(fake)


# ── 4. streaming == non-streaming ───────────────────────────────────────────

from tests.coach_lifecycle_support import bedrock, end, use  # noqa: E402,F401  (fixture)
from tests.test_mobile_coach_api import alice, bearer, mobile  # noqa: E402,F401
from tests.test_v12_coach_structured_capability_request import _route  # noqa: E402

_PARITY = (list(REVIEW_POSITIVES[:3]) + [(m, None) for m in REVIEW_NEGATIVES[:3]]
           + [(corpus.TASK05_RELABELED_POSITIVES[0], TRAINING)])


@pytest.mark.parametrize("message,capability", _PARITY)
def test_streaming_and_native_routes_agree(
        app, mobile, bearer, bedrock, alice, flag_on, coach_turn, monkeypatch, training,
        nutrition_cap, stream_provider, message, capability):
    script = ((use(TOOL, offer_args(capability)), end(GUIDANCE)) if capability
              else (end(PROSE),))
    native_text, effects, _ = _route(mobile, bearer, bedrock, alice, monkeypatch, message, *script)

    from flask import g
    g.pop("mobile_user", None)  # the native request's principal lives on the shared app g
    _both_open(monkeypatch)
    turns = ((_request_turn(capability), _prose_turn(GUIDANCE)) if capability
             else (_prose_turn(),))
    stream_provider(*turns)
    deltas, done, effect, _, _ = _streamed(coach_turn, message)

    assert deltas == done == native_text
    assert effect == effects.get("capability_request")


# ── 5. the stream transport carries text frames only ───────────────────────

def test_stream_pipeline_frames_never_carry_a_capability_request(
        app, flag_on, coach_turn, monkeypatch, training, nutrition_cap, stream_provider):
    _both_open(monkeypatch)
    stream_provider(_request_turn(TRAINING), _prose_turn(GUIDANCE))
    message = "Add Romanian deadlifts to my leg day"
    with coach_turn(message=message):
        events = list(ai_pipeline._stream_answer(OWNER, message, None, language="en"))
        assert request_tool.turn_effect(OWNER) == WIRE[TRAINING]
    assert {e["type"] for e in events} <= {"meta", "delta", "done"}
    assert all("capability_request" not in e and "plan_effects" not in e for e in events)
    assert events[-1]["text"] == GUIDANCE
