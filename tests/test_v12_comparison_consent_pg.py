"""V12-08 comparison authority and saved goal on the real route (W8-2, G-1..G-5).

Disposable PostgreSQL, real F01/D1/launch admission, real provider door; only
identity, storage and the SDK are synthetic. Nothing here launches comparison:
the endpoint mapping and launch version exist inside each test only. Where the
reviewed disclosure is not in the tree yet, a synthetic text stands in for it
under the same version, purpose and categories.
"""
import hashlib
import json
import logging
import os
from contextlib import nullcontext
from datetime import datetime
from types import MappingProxyType, SimpleNamespace
from unittest.mock import Mock

import anthropic
import httpx
import pytest

if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("explicit disposable PostgreSQL required", allow_module_level=True)

import s3_helper  # noqa: E402
from app import consent_publication  # noqa: E402
from app.blueprints import mobile_pump_check_comparisons as route  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import (  # noqa: E402
    AiAllowanceBucket, AiUsageReservation, PumpCheck, PumpCheckComparison, User)
from app.services import ai, ai_consent, ai_launch, health_consent  # noqa: E402
from app.services import ai_consent_disclosures as disclosures  # noqa: E402
from app.services.ai_allowances import execution  # noqa: E402
from app.services.mobile_pump_check_comparisons import analysis, profile_goal, service  # noqa: E402
from app.services.mobile_pump_checks.analysis import ANALYSIS_VERSION as SOURCE_VERSION  # noqa: E402
from tests.test_ai_allowances_pg import race  # noqa: E402
from tests.test_d1_four_purpose_registration_pg import _act, _adult  # noqa: E402
from tests.test_f01_training_source_candidate_pg import call, candidate  # noqa: E402, F401
from tests.test_pump_check_analysis import _image_bytes  # noqa: E402
from tests.test_pump_check_comparison_analysis import _valid  # noqa: E402

pytestmark = pytest.mark.pg_concurrency
ENDPOINT = "mobile_api.create_pump_check_comparison"
PATH = "/api/v1/pump-check-comparisons"
BASELINE, CURRENT = "A" * 24, "B" * 24


def _with(mapping, **extra):
    return MappingProxyType({**mapping, **extra})


def _register(monkeypatch):
    """The comparison contract: the reviewed one if present, else a stand-in."""
    version = analysis.DISCLOSURE_VERSION
    if version not in ai_consent.POLICIES:
        bodies = {locale: f"Synthetic comparison disclosure ({locale})." for locale in ("en", "tr")}
        purpose, categories = profile_goal.BINDING
        policy = ai_consent.Disclosure(
            version=version, purpose=purpose, categories=categories,
            recipients=ai_consent.POLICIES["d1-closure02-pump-check-candidate"].recipients,
            texts=tuple((locale, hashlib.sha256(body.encode()).hexdigest())
                        for locale, body in sorted(bodies.items())))
        monkeypatch.setattr(ai_consent, "POLICIES", _with(ai_consent.POLICIES, **{version: policy}))
        monkeypatch.setattr(ai_consent, "BINDINGS", _with(
            ai_consent.BINDINGS, **{analysis.FEATURE: profile_goal.BINDING}))
        monkeypatch.setattr(ai_consent, "NATIVE_OPERATION_FEATURES",
                            ai_consent.NATIVE_OPERATION_FEATURES | {analysis.FEATURE})
        monkeypatch.setattr(disclosures, "PUBLISHED_TEXTS", MappingProxyType({
            **disclosures.PUBLISHED_TEXTS,
            **{(version, locale): body for locale, body in bodies.items()}}))
    # The contract under test is the exact FD-4 scope, whoever registered it.
    assert ai_consent.BINDINGS[analysis.FEATURE] == profile_goal.BINDING
    assert ai_consent.POLICIES[version].categories == profile_goal.BINDING[1]


def _close(monkeypatch):
    """The pre-FD-1 source: comparison neither launched nor routed.

    Founder FD-1 GO 12-22 opened both in the release source; the W8-2
    invariant (an analysis grant never opens comparison) is still checked
    against every intermediate state, starting from this closed one.
    """
    monkeypatch.setattr(disclosures, "LAUNCH_VERSIONS", MappingProxyType({
        k: v for k, v in disclosures.LAUNCH_VERSIONS.items() if k != analysis.PURPOSE}))
    monkeypatch.delitem(ai_launch.NATIVE_ENDPOINTS, ENDPOINT, raising=False)


def _map_endpoint(monkeypatch):
    monkeypatch.setitem(ai_launch.NATIVE_ENDPOINTS, ENDPOINT, analysis.FEATURE)


def _launch(monkeypatch):
    _register(monkeypatch)
    _map_endpoint(monkeypatch)
    monkeypatch.setattr(disclosures, "LAUNCH_VERSIONS", _with(
        disclosures.LAUNCH_VERSIONS, **{analysis.PURPOSE: analysis.DISCLOSURE_VERSION}))


def _post(client, headers, key, query=""):
    """(status, body); closing the response releases its real health scope."""
    response = client.post(
        PATH + query, headers=dict(headers, **{"Idempotency-Key": key}),
        json={"baseline_pump_check_id": BASELINE, "current_pump_check_id": CURRENT})
    try:
        return response.status_code, response.get_json()
    finally:
        response.close()


def _refused(result):
    status, body = result
    return status, body["error"]["code"]


# ── W8-2: an analysis grant never opens comparison ─────────────────────────

@pytest.mark.parametrize("state,expected", [
    ("closed", "AI_CONSENT_DISCLOSURE_UNAVAILABLE"),
    ("registered", "AI_CONSENT_DISCLOSURE_UNAVAILABLE"),
    ("endpoint_mapped", "AI_CONSENT_DISCLOSURE_UNAVAILABLE"),
    ("fully_launched", "AI_CONSENT_REQUIRED"),
])
def test_analysis_grant_never_reaches_comparison_service_or_provider(
        candidate, monkeypatch, state, expected):  # noqa: F811
    app, client, sdk = candidate
    _close(monkeypatch)
    if state == "registered":
        _register(monkeypatch)
    elif state == "endpoint_mapped":
        _register(monkeypatch)
        _map_endpoint(monkeypatch)
    elif state == "fully_launched":
        _launch(monkeypatch)
    headers = _adult(client)
    _act(client, headers, "pump_check.analysis", "affirmative_grant", "w82-analysis")
    status = call(client, "get", "/api/v1/ai-consent", headers=headers)
    assert status["scopes"]["pump_check.analysis"]["state"] == "granted"
    assert analysis.PURPOSE not in status["scopes"]
    offered = {d["purpose"] for d in status["available_disclosures"]}
    assert (analysis.PURPOSE in offered) is (state == "fully_launched")
    assert route.comparison_registered() is (state in {"endpoint_mapped", "fully_launched"})

    create = Mock(side_effect=AssertionError("comparison service reached"))
    compare = Mock(side_effect=AssertionError("comparison provider reached"))
    monkeypatch.setattr(service, "create_or_replay", create)
    monkeypatch.setattr(ai, "_bedrock_compare_images", compare)
    assert _refused(_post(client, headers, "w82-op-0001")) == (403, expected)
    create.assert_not_called()
    compare.assert_not_called()
    assert sdk == []

    if state != "fully_launched":
        return
    # Non-vacuity: the same request with the comparison grant reaches the
    # service, and withdrawing only that grant closes it again.
    create.side_effect = service.PumpCheckNotFound()
    _act(client, headers, analysis.PURPOSE, "affirmative_grant", "w82-comparison")
    assert _refused(_post(client, headers, "w82-op-0002")) == (404, "PUMP_CHECK_NOT_FOUND")
    create.assert_called_once()
    _act(client, headers, analysis.PURPOSE, "revoke", "w82-comparison-off")
    assert _refused(_post(client, headers, "w82-op-0003")) == (403, "AI_CONSENT_REQUIRED")
    create.assert_called_once()
    compare.assert_not_called()


def test_neither_grant_stands_in_for_the_other_below_the_route(candidate, monkeypatch):  # noqa: F811
    app, client, sdk = candidate
    _launch(monkeypatch)
    headers = _adult(client)
    _act(client, headers, "pump_check.analysis", "affirmative_grant", "w82-below-analysis")
    compare = Mock(side_effect=AssertionError("comparison provider reached"))
    monkeypatch.setattr(ai, "_bedrock_compare_images", compare)
    with app.app_context():
        owner = db.session.query(User).one().id
        route_for = ("bedrock", "eu.anthropic.claude-sonnet-5-5")
        with pytest.raises(ai_consent.ConsentDenied) as refused:
            ai_consent.begin_independent_operation(owner, analysis.FEATURE, *route_for)
        assert refused.value.code == "AI_CONSENT_REQUIRED"
        # An analysis authority carried to the comparison call is refused there.
        held = ai_consent.begin_operation(owner, "vision", *route_for)
        image = (b"synthetic", "image/jpeg")
        with health_consent.processing(owner), ai_consent.operation_scope(held):
            with pytest.raises(ai_consent.ConsentDenied):
                analysis.analyze_images(image, image, {"body_region": "upper_body"}, "comparable")
            with pytest.raises(ai_consent.ConsentDenied):
                profile_goal.load(owner)
    _act(client, headers, analysis.PURPOSE, "affirmative_grant", "w82-below-comparison")
    _act(client, headers, "pump_check.analysis", "revoke", "w82-below-analysis-off")
    with app.app_context():
        with pytest.raises(ai_consent.ConsentDenied) as refused:
            ai_consent.begin_independent_operation(owner, "vision", *route_for)
        assert refused.value.code == "AI_CONSENT_REQUIRED"
    compare.assert_not_called()
    assert sdk == []


# ── Saved goal under the comparison grant ──────────────────────────────────

PRIVATE_PROFILE = dict(weight=91.3, height=183.7, target_weight=77.7, age=37,
                       goal_type="zz-type", goal_pace="zz-pace", fitness_level="zz-level",
                       current_activity="zz-act", gender="zz-sex")


def _unmetered(check):
    """The real allowance check for every physical feature except comparison."""
    def run(owner, feature, *args, **kwargs):
        if feature != analysis.FEATURE:
            return check(owner, feature, *args, **kwargs)
    return run


@pytest.fixture
def metered(candidate, monkeypatch):  # noqa: F811
    """An adult with only the comparison grant, two photos and a fake SDK.

    Launch Free, the real ledger and the real provider door (D-2). A metered
    success is published only on Gunicorn's socket, which is bypassed here as in
    the other PG suites; ``test_coach_publication_transport_pg`` qualifies it."""
    app, client, _ = candidate
    monkeypatch.setattr(consent_publication, "protect_response", lambda response: response)
    _launch(monkeypatch)
    headers = _adult(client)
    _act(client, headers, analysis.PURPOSE, "affirmative_grant", "goal-comparison")
    payloads = []

    def create(**kwargs):
        payloads.append(kwargs)
        if world.error is not None:
            raise world.error
        return SimpleNamespace(stop_reason="end_turn", usage=None, content=[
            SimpleNamespace(type="text", text=json.dumps(world.document))])

    world = SimpleNamespace(app=app, client=client, headers=headers, payloads=payloads,
                            document=_valid(), error=None)
    monkeypatch.setattr(ai, "bedrock_client", SimpleNamespace(
        messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(s3_helper, "get_object_bytes",
                        lambda key, expected_user_id=None: _image_bytes())
    with app.app_context():
        user = db.session.query(User).one()
        world.owner = user.id
        for field, value in PRIVATE_PROFILE.items():
            setattr(user, field, value)
        for token, day in ((BASELINE, 1), (CURRENT, 14)):
            db.session.add(PumpCheck(
                user_id=user.id, public_id=token, captured_at=datetime(2026, 8, day, 9),
                body_region="upper_body", location_type="gym", visibility="private", valid=True,
                description=f"note {day}", analysis_status="completed", analysis={
                    "summary": "Definition can be assessed.", "observations": [], "strengths": [],
                    "focus_areas": [], "limitations": [], "quality": "sufficient",
                    "next_check_guidance": "Repeat this framing."},
                analysis_version=SOURCE_VERSION,
                image_key=f"pump-checks/{user.id}/2026/08/{token[:8]}.jpg"))
        db.session.commit()
    return world


@pytest.fixture
def compared(metered, monkeypatch):
    """``metered`` without the ledger: consent, not the allowance, is under test."""
    monkeypatch.setattr(service, "meter", SimpleNamespace(
        enabled=lambda: False, current_action=lambda: None, failure=lambda *_, **__: None,
        canonical_success=lambda: None, canonical_within=lambda *_: None,
        scope=nullcontext))
    for check in ("check_provider", "before_attempt"):
        monkeypatch.setattr(execution, check, _unmetered(getattr(execution, check)))
    return metered


def _save_goal(world, stored):
    with world.app.app_context():
        db.session.get(User, world.owner).goal = stored
        db.session.commit()


def _sent_context(payload):
    content = payload["messages"][0]["content"]
    assert [part["type"] for part in content] == ["text", "text", "image", "text", "image"]
    block = content[0]["text"].split("<untrusted_context_json>\n")[1]
    return content[0]["text"], json.loads(block.split("\n</untrusted_context_json>")[0])


@pytest.mark.parametrize("stored,token", [
    ("kilo verme", "lose_weight"), ("kas kazanma", "build_muscle"),
    (None, None), ("unrecognised-goal", None)])
def test_goal_is_the_only_profile_value_sent_and_is_never_stored(compared, caplog, stored, token):
    _save_goal(compared, stored)
    with caplog.at_level(logging.DEBUG):
        status, created = _post(compared.client, compared.headers, "goal-op-0001")
    assert status == 201, created
    [payload] = compared.payloads
    prompt, context = _sent_context(payload)
    assert set(context) == {"body_region", "baseline", "current"} | ({"goal"} if token else set())
    assert context.get("goal") == token
    for photo in ("baseline", "current"):
        # V1.2.0: plus the stored single-photo rating, a closed server value.
        assert set(context[photo]) == {"setting", "description", "capture_date", "quality"}
        assert context[photo]["quality"] in {"sufficient", "limited"}
    sent = json.dumps(payload, default=str)
    for field, value in PRIVATE_PROFILE.items():
        assert f'"{field}"' not in prompt
        assert str(value) not in prompt  # the age too: the prompt has no "37" of its own
        if not isinstance(value, int):
            assert str(value) not in sent
    if stored:
        assert stored not in prompt

    # G-5: the row, the response and the logs carry no goal value.
    with compared.app.app_context():
        row = PumpCheckComparison.query.one()
        saved = json.dumps({c.name: getattr(row, c.name) for c in row.__table__.columns}, default=str)
        assert row.analysis.get("context_used") == (["goal"] if token else None)
    plain = created["pump_check_comparison"]
    assert "context_used" not in json.dumps(plain)
    _, opted = _post(compared.client, compared.headers, "goal-op-0001", "?include_personalized=1")
    opted = opted["pump_check_comparison"]
    assert opted == (dict(plain, context_used=["goal"]) if token else plain)
    fetched = call(compared.client, "get", f"{PATH}/{plain['id']}?include_personalized=1",
                   headers=compared.headers)
    assert fetched["pump_check_comparison"] == opted
    for text in (saved, json.dumps(opted), caplog.text):
        for value in ("lose_weight", "build_muscle", "kilo verme", "kas kazanma",
                      "unrecognised-goal"):
            assert value not in text
    assert len(compared.payloads) == 1  # a replay never sends the goal again


def test_goal_is_read_at_dispatch_and_only_while_the_grant_lives(compared, monkeypatch):
    _save_goal(compared, "kilo verme")
    real = service._finalize_success

    def revoke_then_finalize(*args):
        # Withdrawn after the provider answered, before anything is published.
        _act(compared.client, compared.headers, analysis.PURPOSE, "revoke", "goal-late-revoke")
        return real(*args)

    monkeypatch.setattr(service, "_finalize_success", revoke_then_finalize)
    status, _ = _post(compared.client, compared.headers, "goal-op-0001")
    assert status == 403
    monkeypatch.setattr(service, "_finalize_success", real)
    with compared.app.app_context():
        row = PumpCheckComparison.query.one()
        assert (row.status, row.analysis_failure_kind, row.analysis) == ("failed", "authorization", None)
    assert len(compared.payloads) == 1

    loads = Mock(side_effect=AssertionError("goal read without a grant"))
    with monkeypatch.context() as closed:
        closed.setattr(service.profile_goal, "load", loads)
        assert _post(compared.client, compared.headers, "goal-op-0002")[0] == 403
    loads.assert_not_called()
    assert len(compared.payloads) == 1

    # A fresh grant runs the same pair again and reads the goal saved NOW.
    _save_goal(compared, "kas kazanma")
    _act(compared.client, compared.headers, analysis.PURPOSE, "affirmative_grant", "goal-regrant")
    _, retried = _post(compared.client, compared.headers, "goal-op-0003")
    assert retried["pump_check_comparison"]["status"] == "completed"
    assert _sent_context(compared.payloads[-1])[1]["goal"] == "build_muscle"


def test_goal_never_turns_into_a_body_or_progress_claim(compared):
    _save_goal(compared, "kilo verme")
    claims = ("You look leaner in Image B.", "You have lost fat since Image A.",
              "You are closer to your goal in Image B.", "Saved goal: lose_weight.",
              "Kilo vermişsin gibi duruyor.", "Hedefine yaklaşmışsın.")
    for number, claim in enumerate(claims):
        compared.document = _valid(summary=claim)
        status, _ = _post(compared.client, compared.headers, f"goal-claim-{number:04d}")
        assert status == 503, claim
        with compared.app.app_context():
            row = PumpCheckComparison.query.one()
            assert (row.status, row.analysis_failure_kind, row.analysis) == (
                "failed", "invalid_output", None), claim
    assert len(compared.payloads) == len(claims)
    compared.document = _valid()
    assert _post(compared.client, compared.headers, "goal-claim-last")[0] == 200


# ── D-2: one shared Pump Check allowance on the real route and ledger ──────

def _ledger(world):
    """((used, reserved) of the one shared bucket, settled states in order)."""
    with world.app.app_context():
        buckets = AiAllowanceBucket.query.all()
        assert {(b.scope, b.feature, b.granted) for b in buckets} <= {("LAUNCH_FREE", "pump_check", 20)}
        rows = AiUsageReservation.query.order_by(AiUsageReservation.id).all()
        return ([(b.used, b.reserved) for b in buckets],
                [(r.feature, r.state, r.physical_attempts) for r in rows])


def _leave_units(world, units):
    with world.app.app_context():
        bucket = AiAllowanceBucket.query.one()
        bucket.used = bucket.granted - units
        db.session.commit()


def test_comparison_spends_one_shared_unit_and_replay_and_reads_spend_none(metered):
    status, body = _post(metered.client, metered.headers, "d2-create-0001")
    assert status == 201, body
    spent = ([(1, 0)], [("pump_check", "COMMITTED", 1)])
    assert _ledger(metered) == spent
    token = body["pump_check_comparison"]["id"]
    for key in ("d2-create-0001", "d2-create-0002"):  # same key, then a new key
        assert _post(metered.client, metered.headers, key)[0] == 200
    call(metered.client, "get", f"{PATH}/{token}", headers=metered.headers)
    assert _ledger(metered) == spent
    assert len(metered.payloads) == 1


def test_failed_comparison_releases_its_unit_and_the_pair_can_be_retried(metered):
    metered.error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://x.invalid"))
    status, code = _refused(_post(metered.client, metered.headers, "d2-failed-0001"))
    assert (status, code) == (503, "PUMP_CHECK_COMPARISON_UNAVAILABLE")
    # One physical attempt: both photos already use the unit's image ceiling.
    assert len(metered.payloads) == 1
    assert _ledger(metered) == ([(0, 0)], [("pump_check", "RELEASED", 1)])
    metered.error, metered.document = None, _valid(summary="You look leaner in Image B.")
    assert _post(metered.client, metered.headers, "d2-failed-0001")[0] == 503
    assert _ledger(metered)[0] == [(0, 0)]
    metered.document = _valid()
    assert _post(metered.client, metered.headers, "d2-failed-0001")[0] == 200
    assert _ledger(metered) == ([(1, 0)], [
        ("pump_check", "RELEASED", 1), ("pump_check", "RELEASED", 1), ("pump_check", "COMMITTED", 1)])


def test_unauthorized_comparison_spends_nothing(metered, monkeypatch):
    real = service._finalize_success

    def revoke_then_finalize(*args):
        _act(metered.client, metered.headers, analysis.PURPOSE, "revoke", "d2-late-revoke")
        return real(*args)

    monkeypatch.setattr(service, "_finalize_success", revoke_then_finalize)
    assert _post(metered.client, metered.headers, "d2-revoked-0001")[0] == 403
    assert _ledger(metered) == ([(0, 0)], [("pump_check", "RELEASED", 1)])
    # Without a grant nothing is reserved at all.
    assert _refused(_post(metered.client, metered.headers, "d2-revoked-0002")) == (
        403, "AI_CONSENT_REQUIRED")
    assert len(_ledger(metered)[1]) == 1


def test_exhausted_pump_check_allowance_refuses_a_comparison_before_the_provider(metered):
    with metered.app.app_context():
        execution.ledger.reserve(metered.owner, "pump_check", "d2-plain-pump-check")
    _leave_units(metered, 1)  # 19 used + the plain Pump Check hold = 20
    status, body = _post(metered.client, metered.headers, "d2-exhausted-0001")
    # Free-limit refusals are HTTP 429 (founder 12-22 cleanup); the code is unchanged.
    assert (status, body["error"]["code"]) == (429, "AI_ALLOWANCE_EXHAUSTED")
    assert body["error"]["details"]["feature"] == "pump_check"
    assert metered.payloads == []
    assert _ledger(metered) == ([(19, 1)], [("pump_check", "RESERVED", None)])


def test_concurrent_requests_for_one_pair_spend_one_unit(metered):
    def compare(key):
        return _post(metered.app.test_client(), metered.headers, key)[0]
    results = race(metered.app, compare, [(f"d2-pair-race-{n}",) for n in range(4)])
    assert set(results) <= {200, 201, 409, 429, 503} and {200, 201} & set(results), results
    assert len(metered.payloads) == 1
    assert _ledger(metered) == ([(1, 0)], [("pump_check", "COMMITTED", 1)])


def test_comparison_and_pump_check_never_overspend_the_last_unit(metered):
    with metered.app.app_context():  # open the bucket, then leave one unit
        held = execution.ledger.reserve(metered.owner, "pump_check", "d2-open-bucket")
        execution.ledger.finalize(metered.owner, held.reference, "refused_before_provider")
    _leave_units(metered, 1)

    def contender(kind):
        if kind == "comparison":
            return _post(metered.app.test_client(), metered.headers, "d2-last-unit-1")[0]
        execution.ledger.reserve(metered.owner, "pump_check", "d2-last-unit-2")
        return "held"
    results = race(metered.app, contender, [("comparison",), ("pump_check",)])
    assert results.count("held") + results.count(201) == 1, results
    assert {429, "AI_ALLOWANCE_EXHAUSTED"} & set(results), results
    [(used, reserved)] = _ledger(metered)[0]
    assert used + reserved == 20
