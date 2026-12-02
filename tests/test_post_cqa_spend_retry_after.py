"""#547 F-CQA-05: an own-window spend refusal tells the client when it reopens.

A refusal after a possible provider attempt stays 503 ``COACH_UNAVAILABLE``.
Only a refusal by one of the ACCOUNT's own fixed windows adds
``Retry-After`` = whole seconds until that bucket rolls over. Global, feature,
backend (Redis down) refusals and plain provider failures send no header.
#547 F-RB-06: the same own-window refusal BEFORE any dispatch is 429
``COACH_RATE_LIMITED`` with that exact ``Retry-After``.
"""
import math
from types import SimpleNamespace

import pytest

from app.services import ai_spend_guard
from app.services.ai_spend_guard import AISpendLimitExceeded
from app.services.response_formatter import COACH_FALLBACKS
from tests.test_mobile_coach_api import (  # noqa: F401
    _error, alice, bearer, provider, send,
)

# 30.25 s into a minute and into an hour (UTC buckets, as the guard keys them).
NOW = 1_800_000_030.25
MINUTE_LEFT, HOUR_LEFT = 30, 3570
DAY_LEFT = math.ceil(86400 - NOW % 86400)


@pytest.fixture(autouse=True)
def _guard(monkeypatch):
    ai_spend_guard._reset_local_for_tests()
    monkeypatch.setattr(ai_spend_guard, "ENABLED", True)
    monkeypatch.setattr(ai_spend_guard, "_get_redis", lambda: None)
    monkeypatch.setattr(ai_spend_guard, "time", SimpleNamespace(
        time=lambda: NOW, monotonic=lambda: 0.0))
    monkeypatch.setattr(ai_spend_guard, "COACH_TURN_RESERVE", 1)
    yield
    ai_spend_guard._reset_local_for_tests()


def _limits(monkeypatch, values=None):
    base = {
        ("user", "heavy", "d"): 100, ("user", "heavy", "h"): 100,
        ("user", "heavy", "m"): 100, ("user", "light", "d"): 100,
        ("global", "heavy", "h"): 1000, ("global", "heavy", "d"): 1000,
        ("global", "light", "d"): 1000,
    }
    base.update(values or {})
    monkeypatch.setattr(ai_spend_guard, "LIMITS", base)


def _refusal(subject=7, *, reserve=False):
    with ai_spend_guard.subject_scope(subject):
        with ai_spend_guard.coach_turn_opener(reserve):
            with pytest.raises(AISpendLimitExceeded) as caught:
                for _ in range(1000):
                    ai_spend_guard.charge("bedrock")
    return caught.value


@pytest.mark.parametrize("window, left", [
    ("m", MINUTE_LEFT), ("h", HOUR_LEFT), ("d", DAY_LEFT)])
def test_own_window_refusal_carries_the_exact_rollover(monkeypatch, window, left):
    _limits(monkeypatch, {("user", "heavy", window): 2})
    error = _refusal()
    assert (error.scope, error.retry_after) == ("user", left)


def test_the_longest_exhausted_own_window_decides(monkeypatch):
    _limits(monkeypatch, {("user", "heavy", "h"): 2, ("user", "heavy", "m"): 2})
    assert _refusal().retry_after == HOUR_LEFT


def test_turn_opener_refusal_reports_its_window(monkeypatch):
    monkeypatch.setattr(ai_spend_guard, "COACH_TURN_RESERVE", 3)
    _limits(monkeypatch, {("user", "heavy", "m"): 5})
    with ai_spend_guard.subject_scope(7):
        for _ in range(3):
            ai_spend_guard.charge("bedrock")
        with ai_spend_guard.coach_turn_opener(True):
            with pytest.raises(AISpendLimitExceeded) as caught:
                ai_spend_guard.charge("bedrock")
    assert (caught.value.scope, caught.value.retry_after) == ("user", MINUTE_LEFT)


def test_global_and_backend_refusals_never_guess(monkeypatch):
    # Global hour 10 -> each account's share is 2 (_MIN_GLOBAL_SHARES = 5):
    # five accounts fill the shared window, a sixth meets the GLOBAL ceiling.
    _limits(monkeypatch, {("global", "heavy", "h"): 10})
    for subject in range(1, 6):
        with ai_spend_guard.subject_scope(subject):
            ai_spend_guard.charge("bedrock")
            ai_spend_guard.charge("bedrock")
    error = _refusal(subject=6)
    assert (error.scope, error.retry_after) == ("global", None)

    class Down:
        def pipeline(self, transaction=True):
            raise ConnectionError("redis down")

    monkeypatch.setattr(ai_spend_guard, "_get_redis", lambda: Down())
    error = _refusal(subject=8)
    assert (error.scope, error.retry_after) == ("backend", None)


def test_request_records_the_largest_own_window_only_inside_its_context(app, monkeypatch):
    _limits(monkeypatch, {("user", "heavy", "m"): 1})
    assert ai_spend_guard.user_retry_after() is None   # no app context: nothing
    _refusal()                                           # outside: not recorded
    with app.test_request_context("/"):
        assert ai_spend_guard.user_retry_after() is None
        _refusal(subject=9)
        assert ai_spend_guard.user_retry_after() == MINUTE_LEFT
        ai_spend_guard._note_user_retry_after(5)
        assert ai_spend_guard.user_retry_after() == MINUTE_LEFT
    with app.app_context():                               # a joined worker's own context
        assert ai_spend_guard.user_retry_after() is None
        _refusal(subject=10)
        assert ai_spend_guard.user_retry_after() is None
    with app.test_request_context("/"):
        assert ai_spend_guard.user_retry_after() is None  # never leaks across requests


# ── transport ────────────────────────────────────────────────────────────────

@pytest.mark.usefixtures("synthetic_ai_layer")
@pytest.mark.parametrize("ending, dispatched, status, code", [
    ("fallback", True, 503, "COACH_UNAVAILABLE"),
    ("exception", True, 503, "COACH_UNAVAILABLE"),
    ("exception", False, 503, "COACH_UNAVAILABLE"),
    # #547 F-RB-06: nothing was dispatched -> the typed rate limit.
    ("fallback", False, 429, "COACH_RATE_LIMITED"),
])
def test_coach_own_window_refusal_carries_the_exact_retry_after(
        app, client, bearer, provider, alice, monkeypatch, ending, dispatched,
        status, code):
    from app.services import ai_provider_call
    app.config["AI_CHAT_QUOTA_ENABLED"] = True
    _limits(monkeypatch, {("user", "heavy", "m"): 1})

    def refused(user_id, question):
        try:
            with ai_spend_guard.subject_scope(user_id):
                ai_spend_guard.charge("bedrock")
                if dispatched:
                    ai_provider_call._before_physical_attempt()   # round 1 sent
                ai_spend_guard.charge("bedrock")
        except AISpendLimitExceeded:
            if ending == "exception":
                raise RuntimeError("turn ended") from None
            return COACH_FALLBACKS["en"]["error"]
        raise AssertionError("the guard must refuse the second attempt")

    provider.side_effect = refused
    response = send(app.test_client(), bearer(alice))
    assert response.status_code == status
    error = _error(response)
    assert (error["code"], error["retryable"]) == (code, True)
    assert response.headers["Retry-After"] == str(MINUTE_LEFT)


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_plain_provider_failure_keeps_the_header_free_503(
        app, bearer, provider, alice):
    provider.replies = [COACH_FALLBACKS["en"]["error"]]
    response = send(app.test_client(), bearer(alice))
    assert response.status_code == 503
    assert _error(response)["code"] == "COACH_UNAVAILABLE"
    assert "Retry-After" not in response.headers


# ── review r1 (P3-1/P3-2): never a header a non-own ceiling could contradict ──

def test_an_exceeded_feature_window_beside_an_own_window_gives_no_header(monkeypatch):
    # User day 3 → the expensive-feature daily key is 1; minute 1. The second
    # training_plan attempt exceeds BOTH the own minute AND the feature day:
    # the feature key reopens at UTC midnight, so "30 s" would be false.
    _limits(monkeypatch, {("user", "heavy", "d"): 3, ("user", "heavy", "m"): 1})
    with ai_spend_guard.subject_scope(11):
        ai_spend_guard.charge("bedrock", feature="training_plan")
        with pytest.raises(AISpendLimitExceeded) as caught:
            ai_spend_guard.charge("bedrock", feature="training_plan")
    assert caught.value.scope == "user"          # reported scope unchanged
    assert caught.value.retry_after is None


def test_a_later_unknowable_refusal_poisons_the_request_header(app, monkeypatch):
    _limits(monkeypatch, {("user", "heavy", "m"): 1})
    with app.test_request_context("/"):
        _refusal(subject=12)
        assert ai_spend_guard.user_retry_after() == MINUTE_LEFT
        ai_spend_guard._note_user_retry_after(None)   # e.g. a global/backend refusal
        assert ai_spend_guard.user_retry_after() is None
        _refusal(subject=13)                          # later own-window refusal
        assert ai_spend_guard.user_retry_after() is None
