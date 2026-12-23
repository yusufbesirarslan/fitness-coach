"""D-2 (founder, 12-18): a Pump Check comparison spends the Pump Check allowance.

Real comparison service, ledger and launch quantities; consent, storage and the
model answer are synthetic. The real route and races are proven on PostgreSQL in
tests/test_v12_comparison_consent_pg.py. Nothing here opens comparison.
"""
from dataclasses import replace
from datetime import datetime, time
from types import SimpleNamespace

import pytest

import s3_helper
from app.extensions import db
from app.models import (
    AiAllowanceBucket, AiUsageReservation, AppleSubscription, PumpCheckComparison)
from app.services import ai_consent, ai_consent_disclosures, ai_launch, ai_model_policy
from app.services.ai_allowances import execution as E, physical
from app.services.ai_allowances.launch_policy import LAUNCH_FREE_CAMPAIGN, LAUNCH_V1_POLICY
from app.services.mobile_pump_check_comparisons import service
from app.timeutil import APP_TZ
from tests.test_premium_allowance_execution import ready  # noqa: F401
from tests.test_pump_check_comparison_lifecycle import (
    BASELINE_TOKEN, CURRENT_TOKEN, KEY, OTHER_KEY, _analysis, _command, _make_check)

SCOPES = {"PREMIUM": 16, "LAUNCH_FREE": 20, "STARTER": 1}
IMAGE = {"type": "image", "source": {"type": "base64", "data": "", "media_type": "image/jpeg"}}


def _attempt(owner, feature, images):
    E.before_attempt(owner, feature, provider="bedrock", payload=dict(
        model=ai_model_policy.heavy_model(), max_tokens=1200,
        messages=[{"role": "user", "content": [IMAGE] * images}]))


@pytest.fixture
def world(app, ready, monkeypatch):  # noqa: F811
    today = datetime.combine(datetime.now(APP_TZ).date(), time(0), tzinfo=APP_TZ)
    policy = replace(LAUNCH_V1_POLICY, launch_free=replace(LAUNCH_FREE_CAMPAIGN, starts_at=today))
    app.config["AI_ALLOWANCE_POLICY"] = policy
    world = SimpleNamespace(owner=ready, app=app, policy=policy, error=None, calls=0)
    for token, day in ((BASELINE_TOKEN, 1), (CURRENT_TOKEN, 14)):
        _make_check(SimpleNamespace(id=ready), token, datetime(2026, 8, day, 9))
    monkeypatch.setattr(service.s3_helper, "get_object_bytes", lambda *_, **__: b"synthetic")
    monkeypatch.setattr(service, "prepare_image_for_vision", lambda raw, media: (raw, media))
    monkeypatch.setattr(service.profile_goal, "load", lambda _owner: None)

    def analyze(*_args, **_kwargs):
        E.check_provider(ready, "vision_comparison")
        _attempt(ready, "vision_comparison", 2)
        world.calls += 1
        if world.error is not None:
            raise world.error
        return "comparable", _analysis()

    monkeypatch.setattr(service, "analyze_images", analyze)
    return world


def _scope(world, name):
    if name != "PREMIUM":
        db.session.delete(AppleSubscription.query.filter_by(user_id=world.owner).one())
        db.session.commit()
    if name == "STARTER":
        world.app.config["AI_ALLOWANCE_POLICY"] = replace(world.policy, launch_free=None)


def _compare(world, key=KEY):
    authority = ai_consent.OperationAuthority(world.owner, "vision_comparison", 1, "synthetic")
    with ai_consent.operation_scope(authority):
        return service.create_or_replay(world.owner, key, _command())


def _pump_check(world, key):
    with E.logical_action(world.owner, "pump_check", {"key": key}, key=key) as action:
        _attempt(world.owner, "vision", 1)
        action.success()


def _bucket():
    # Starter opens one bucket per family; only Pump Check may ever move.
    touched = [b for b in AiAllowanceBucket.query.all() if b.used or b.reserved]
    assert {b.feature for b in touched} <= {"pump_check"}
    bucket = AiAllowanceBucket.query.filter_by(feature="pump_check").one()
    return bucket.scope, bucket.feature, bucket.granted, bucket.used, bucket.reserved


@pytest.mark.parametrize("scope,units", SCOPES.items())
def test_comparison_and_pump_check_share_one_balance(world, scope, units):
    _scope(world, scope)
    row, created = _compare(world)
    assert (row.status, created) == ("completed", True)
    assert _bucket() == (scope, "pump_check", units, 1, 0)
    for n in range(1, units):
        _pump_check(world, f"plain-pump-check-{n:04d}")
    assert _bucket() == (scope, "pump_check", units, units, 0)
    with pytest.raises(E.ExecutionRefused) as refused:
        _pump_check(world, "one-too-many")
    assert refused.value.code == "AI_ALLOWANCE_EXHAUSTED"


@pytest.mark.parametrize("scope,units", SCOPES.items())
def test_exhausted_pump_check_balance_refuses_the_comparison(world, scope, units):
    _scope(world, scope)
    for n in range(units):
        _pump_check(world, f"plain-pump-check-{n:04d}")
    with pytest.raises(E.ExecutionRefused) as refused:
        _compare(world)
    assert (refused.value.code, refused.value.status) == ("AI_ALLOWANCE_EXHAUSTED", 429)
    assert (refused.value.details["feature"], refused.value.details["scope"]) == ("pump_check", scope)
    assert world.calls == 0
    assert _bucket() == (scope, "pump_check", units, units, 0)


def test_replay_another_key_and_reading_spend_nothing_more(world):
    row, _ = _compare(world)
    for key in (KEY, OTHER_KEY):
        replayed, created = _compare(world, key)
        assert (replayed.id, created) == (row.id, False)
    assert service.get_owned(world.owner, row.public_id).status == "completed"
    assert world.calls == AiUsageReservation.query.count() == 1
    assert _bucket()[3:] == (1, 0)


@pytest.mark.parametrize("error,kind,caught", [
    (RuntimeError("provider"), "provider", service.ComparisonUnavailable),
    (TimeoutError("timeout"), "provider", service.ComparisonUnavailable),
    (service.InvalidComparisonAnalysis("invalid"), "invalid_output", service.ComparisonUnavailable),
    (s3_helper.S3Error("storage"), "storage", service.ComparisonUnavailable),
    (ai_consent.ConsentDenied(), "authorization", ai_consent.ConsentDenied),
])
def test_a_failed_attempt_is_released_and_the_same_pair_retries_for_one_unit(
        world, error, kind, caught):
    world.error = error
    for _ in range(2):  # repeated failures never block or charge the pair
        with pytest.raises(caught):
            _compare(world)
        assert PumpCheckComparison.query.one().analysis_failure_kind == kind
        assert _bucket()[3:] == (0, 0)
    world.error = None
    assert _compare(world)[0].status == "completed"
    assert _bucket()[3:] == (1, 0)
    assert [(r.feature, r.state, r.physical_attempts) for r in
            AiUsageReservation.query.order_by(AiUsageReservation.id)] == [
        ("pump_check", "RELEASED", 1)] * 2 + [("pump_check", "COMMITTED", 1)]


def test_another_workers_live_lease_is_never_a_second_unit(world):
    _compare(world)
    row = PumpCheckComparison.query.one()
    row.status, row.analysis, row.comparability = "analyzing", db.null(), None
    row.analysis_started_at = datetime.utcnow()
    db.session.commit()
    assert _compare(world, OTHER_KEY)[0].status == "analyzing"
    assert world.calls == AiUsageReservation.query.count() == 1


def test_the_unit_keeps_its_physical_ceiling(world):
    # No new spending limit: one two-photo call fits the existing unit exactly.
    assert physical.LIMITS["pump_check"] == (24000, 2400, 2, 2, 108000000)
    authority = ai_consent.OperationAuthority(world.owner, "vision_comparison", 1, "synthetic")
    with ai_consent.operation_scope(authority):
        for number, images in enumerate((0, 1, 3)):
            with E.logical_action(world.owner, "pump_check", {}, key=f"wrong-images-{number}"):
                with pytest.raises(E.ExecutionRefused):
                    _attempt(world.owner, "vision_comparison", images)
        with E.logical_action(world.owner, "pump_check", {}, key="second-attempt"):
            _attempt(world.owner, "vision_comparison", 2)
            with pytest.raises(E.ExecutionRefused) as refused:
                _attempt(world.owner, "vision_comparison", 2)
            assert refused.value.code == "AI_ACTION_BUDGET_EXHAUSTED"


@pytest.mark.parametrize("feature", ["vision", "vision_goal"])
def test_a_plain_pump_check_still_sends_exactly_one_photo(world, feature):
    authority = ai_consent.OperationAuthority(world.owner, feature, 1, "synthetic")
    with ai_consent.operation_scope(authority):
        with E.logical_action(world.owner, "pump_check", {}, key="two-photo-pump-check"):
            with pytest.raises(E.ExecutionRefused):
                _attempt(world.owner, feature, 2)


def test_plan_quantities_are_unchanged_and_comparison_routes_to_its_own_purpose():
    assert LAUNCH_FREE_CAMPAIGN.allowances.allowances["pump_check"] == 20
    assert LAUNCH_V1_POLICY.premium.allowances["pump_check"] == 16
    assert LAUNCH_V1_POLICY.starter.allowances["pump_check"] == 1
    # V12-08 FD-1 (staging qualification): no new allowance; the comparison
    # spends Pump Check (D-2) and runs under its own launched purpose.
    assert ai_launch.NATIVE_ENDPOINTS["mobile_api.create_pump_check_comparison"] == "vision_comparison"
    assert ai_consent_disclosures.LAUNCH_VERSIONS["pump_check.comparison"] == "v12-pump-check-comparison-v1"
