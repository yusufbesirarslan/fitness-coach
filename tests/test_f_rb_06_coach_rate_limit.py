"""#547 F-RB-06 / O-RBF-01 (founder source GO 2026-12-02): Coach rate limit.

The r6 real-Bedrock retest refused normal-paced second turns: the account
minute ceiling (5) with the unchanged 3-attempt turn reserve admitted ONE
three-attempt turn per clock minute, and the refusal reached the iPhone as a
retryable 503 ``COACH_UNAVAILABLE`` whose retained key later read as "the
previous result was recorded".

These tests drive the REAL composition (native route, allowance ledger,
provider door, spend guard and the Coach tool loop) with the SHIPPED limits
(``_source_default_limits``) and the shipped reserve; only the SDK clients
are fakes. Each three-attempt turn is R1 tool_use -> R2 tool_use -> R3 text.
"""
from types import SimpleNamespace

import pytest

from app.models import AiUsageReservation
from app.services import ai_coach, ai_recovery, ai_spend_guard
from tests.test_ai_spend_guard import (  # noqa: F401  (fixture)
    _source_default_limits, _tool_use_response, coach_providers,
)
from tests.test_final_delta_f_tcqa_01_spend_refusal import (  # noqa: F401
    HOUR_LEFT, MINUTE_LEFT, NOW, _error, _flags, _ledger, _no_other_model,
    alice, bearer, premium_row, receipt, turn,
)


@pytest.fixture(autouse=True)
def _shipped_guard(monkeypatch):
    ai_spend_guard._reset_local_for_tests()
    monkeypatch.setattr(ai_spend_guard, "ENABLED", True)
    monkeypatch.setattr(ai_spend_guard, "_get_redis", lambda: None)
    monkeypatch.setattr(ai_spend_guard, "LIMITS", _source_default_limits())
    clock = SimpleNamespace(now=NOW)
    monkeypatch.setattr(ai_spend_guard, "time", SimpleNamespace(
        time=lambda: clock.now, monotonic=lambda: 0.0))
    yield clock
    ai_spend_guard._reset_local_for_tests()


@pytest.fixture
def stack(app, monkeypatch, alice, synthetic_ai_layer, coach_providers):  # noqa: F811
    _flags(app, monkeypatch, coach_units=50)
    premium_row(alice.id, original_id=f"frb06-{alice.id}")
    monkeypatch.setattr(ai_coach, "_dispatch_coach_tool", lambda uid, name, args: "{}")
    failures = []
    monkeypatch.setattr(ai_recovery, "record_ai_failure", failures.append)
    return SimpleNamespace(providers=coach_providers, failures=failures)


def _three_attempt_turn(app, headers, providers, n):
    providers.bedrock._responses = [_tool_use_response(), _tool_use_response()]
    return turn(app, headers, key=f"f-rb-06-turn-{n:018d}")


def test_shipped_policy_minute_10_reserve_3_and_other_limits_unchanged():
    limits = _source_default_limits()
    assert limits[("user", "heavy", "m")] == 10
    assert ai_spend_guard.COACH_TURN_RESERVE == 3
    assert (limits[("user", "heavy", "h")], limits[("user", "heavy", "d")]) == (20, 200)
    assert (limits[("global", "heavy", "h")], limits[("global", "heavy", "d")]) == (300, 1500)


def test_three_three_attempt_turns_in_one_minute_then_a_typed_pre_dispatch_429(
        app, bearer, alice, stack, _shipped_guard):
    headers = bearer(alice)
    for n in range(1, 4):
        ok = _three_attempt_turn(app, headers, stack.providers, n)
        assert ok.status_code == 200, ok.get_data(as_text=True)
        assert stack.providers.bedrock.calls == 3 * n
    # The 4th opener needs 3 more attempts (9 + 3 > 10): refused before dispatch.
    refused = _three_attempt_turn(app, headers, stack.providers, 4)
    assert refused.status_code == 429
    error = _error(refused)
    assert (error["code"], error["retryable"]) == ("COACH_RATE_LIMITED", True)
    assert refused.headers["Retry-After"] == str(MINUTE_LEFT)
    assert "no-store" in refused.headers["Cache-Control"]
    assert stack.providers.bedrock.calls == 9 and stack.providers.openai.calls == 0
    bucket, rows = _ledger(alice.id)
    assert (bucket.used, bucket.reserved) == (3, 0)            # no allowance unit
    held = next(r for r in rows if r.physical_attempts == 0)
    assert held.state == "RELEASED"
    assert receipt(app, headers, "f-rb-06-turn-000000000000000004") == "TERMINAL"
    assert stack.failures == []                                  # never a failure streak


def test_bucket_boundary_is_exact(app, bearer, alice, stack, _shipped_guard):
    headers = bearer(alice)
    for n in range(1, 4):
        assert _three_attempt_turn(app, headers, stack.providers, n).status_code == 200
    _shipped_guard.now = NOW + MINUTE_LEFT - 1                  # last second of the bucket
    last = _three_attempt_turn(app, headers, stack.providers, 4)
    assert (last.status_code, last.headers["Retry-After"]) == (429, "1")
    _shipped_guard.now = NOW + MINUTE_LEFT                      # first instant of the next
    nxt = _three_attempt_turn(app, headers, stack.providers, 5)
    assert nxt.status_code == 200, nxt.get_data(as_text=True)
    assert stack.providers.bedrock.calls == 12


def test_hourly_ceiling_still_binds_and_reports_the_hour(
        app, bearer, alice, stack, _shipped_guard):
    headers = bearer(alice)
    # One three-attempt turn per minute: 6 turns = 18 attempts of the hour's 20.
    for n in range(1, 7):
        _shipped_guard.now = NOW + (n - 1) * 60
        assert _three_attempt_turn(app, headers, stack.providers, n).status_code == 200
    _shipped_guard.now = NOW + 6 * 60
    refused = _three_attempt_turn(app, headers, stack.providers, 7)
    assert (refused.status_code, _error(refused)["code"]) == (429, "COACH_RATE_LIMITED")
    assert refused.headers["Retry-After"] == str(HOUR_LEFT - 6 * 60)
    assert stack.providers.bedrock.calls == 18


def test_a_refusal_after_a_dispatched_round_stays_coach_unavailable(
        app, bearer, alice, stack, _shipped_guard, monkeypatch):
    # Per-attempt admission and a full own minute after round 1: round 2 is
    # refused AFTER a paid attempt, so it is not a pre-dispatch rate limit.
    monkeypatch.setattr(ai_spend_guard, "COACH_TURN_RESERVE", 1)
    limits = {**_source_default_limits(), ("user", "heavy", "m"): 1}
    monkeypatch.setattr(ai_spend_guard, "LIMITS", limits)
    response = _three_attempt_turn(app, bearer(alice), stack.providers, 1)
    assert response.status_code == 503
    assert _error(response)["code"] == "COACH_UNAVAILABLE"
    assert response.headers["Retry-After"] == str(MINUTE_LEFT)
    assert stack.providers.bedrock.calls == 1
    assert len(stack.failures) == 1                              # failure streak unchanged


def test_global_exhaustion_stays_header_free_503(
        app, bearer, alice, stack, _shipped_guard, monkeypatch):
    # Global hour 15 -> each account's share is 3; five OTHER accounts fill
    # the shared window, so this account's opener meets the GLOBAL ceiling.
    limits = {**_source_default_limits(), ("global", "heavy", "h"): 15}
    monkeypatch.setattr(ai_spend_guard, "LIMITS", limits)
    for subject in range(9101, 9106):
        with ai_spend_guard.subject_scope(subject):
            for _ in range(3):
                ai_spend_guard.charge("bedrock")
    response = _three_attempt_turn(app, bearer(alice), stack.providers, 1)
    assert response.status_code == 503
    assert _error(response)["code"] == "COACH_UNAVAILABLE"
    assert "Retry-After" not in response.headers
    assert stack.providers.bedrock.calls == 0


def test_legacy_quota_path_refunds_and_records_nothing(
        app, bearer, alice, synthetic_ai_layer, coach_providers,  # noqa: F811
        _shipped_guard, monkeypatch):
    from tests.test_mobile_coach_api import _chat_used
    app.config.update(AI_ALLOWANCE_LEDGER_ENABLED=False,
                      AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED=False,
                      AI_CHAT_QUOTA_ENABLED=True)
    monkeypatch.setattr(ai_coach, "_dispatch_coach_tool", lambda uid, name, args: "{}")
    headers = bearer(alice)
    for n in range(1, 4):
        assert _three_attempt_turn(app, headers, coach_providers, n).status_code == 200
    used = _chat_used(alice.id)
    refused = _three_attempt_turn(app, headers, coach_providers, 4)
    assert (refused.status_code, _error(refused)["code"]) == (429, "COACH_RATE_LIMITED")
    assert refused.headers["Retry-After"] == str(MINUTE_LEFT)
    assert _chat_used(alice.id) == used                          # refunded
    assert coach_providers.bedrock.calls == 9
    assert AiUsageReservation.query.filter_by(user_id=alice.id).count() == 0
