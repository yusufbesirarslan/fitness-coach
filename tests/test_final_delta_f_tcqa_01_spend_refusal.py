"""#547 F-TCQA-01 (founder c7258476396 F1): Coach spend refusal under both flags.

Targeted physical QA found that with ``AI_ALLOWANCE_LEDGER_ENABLED`` AND
``AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED`` effective ON (the F3 release
precondition), a Coach spend-guard refusal never reached the client as the
F-CQA-05 contract (503 ``COACH_UNAVAILABLE`` + exact own-window
``Retry-After``). ``ai_provider_call.admit`` hands the swallowed refusal to
``execution.provider_refused``, which records ``AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE``
on the logical action, and ``install.typed_refusal`` then REPLACED the Coach's
own answer with that code + a constant ``Retry-After: 30``.

These tests drive the REAL composition: the native ``POST /api/v1/coach/messages``
route, the real allowance ledger (policy, reservation, settlement, receipt),
the real provider door (``ai_provider_call.admit`` → model policy → input
budget → spend guard) and the real Coach tool loop. Only the SDK clients are
fakes (``coach_providers``) and D1 uses the named ``synthetic_ai_layer`` seam.
Nothing here changes a ceiling, a quota or the allowance accounting.

#547 F-RB-06 (founder source GO 2026-12-02): an own-window refusal BEFORE any
provider dispatch is now 429 ``COACH_RATE_LIMITED`` (same exact
``Retry-After``, same zero-dispatch/zero-charge settlement and TERMINAL
receipt). Global, feature, backend and unknown-timing refusals stay
header-free 503 ``COACH_UNAVAILABLE``.
"""
import math
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from flask import g

from ai_allowance_support import enable_subscriptions, premium_row
from app.extensions import db
from app.models import AiAllowanceBucket, AiUsageReservation
from app.services import ai, ai_coach, ai_spend_guard, coach_plan_tools
from app.services.ai_allowances import execution as E
from app.services.ai_allowances.policy import (
    SUPPORTED_FEATURES, AllowancePolicy, ScopePolicy,
)
from app.services.ai_spend_guard import AISpendLimitExceeded
from tests.test_ai_spend_guard import coach_providers  # noqa: F401  (fixture)
from tests.test_mobile_coach_api import (  # noqa: F401  (fixtures)
    _error, alice, bearer, send,
)

RECEIPT = "/api/v1/ai/actions/coach"
# 17.25 s into a minute (UTC buckets, as the guard keys them). Deliberately
# NOT 30 s left, so the old constant ``Retry-After: 30`` can never pass.
NOW = 1_800_000_017.25
MINUTE_LEFT = math.ceil(60 - NOW % 60)
HOUR_LEFT = math.ceil(3600 - NOW % 3600)
DAY_LEFT = math.ceil(86400 - NOW % 86400)
assert 30 not in (MINUTE_LEFT, HOUR_LEFT, DAY_LEFT)
OWN = {"m": MINUTE_LEFT, "h": HOUR_LEFT, "d": DAY_LEFT}


class _Down:
    def pipeline(self, transaction=True):
        raise ConnectionError("redis down")


@pytest.fixture(autouse=True)
def _no_other_model(monkeypatch):
    """Only the fake SDK clients may answer; every other model door fails."""
    def forbidden(*args, **kwargs):
        raise AssertionError("an unexpected model entry point was called")

    for name in ("_openai_chat", "_claude_chat", "_heavy_complete", "_heavy_chat"):
        monkeypatch.setattr(ai, name, forbidden)


@pytest.fixture(autouse=True)
def _guard(monkeypatch):
    ai_spend_guard._reset_local_for_tests()
    monkeypatch.setattr(ai_spend_guard, "ENABLED", True)
    monkeypatch.setattr(ai_spend_guard, "_get_redis", lambda: None)
    monkeypatch.setattr(ai_spend_guard, "COACH_TURN_RESERVE", 1)
    monkeypatch.setattr(ai_spend_guard, "time", SimpleNamespace(
        time=lambda: NOW, monotonic=lambda: 0.0))
    _limits(monkeypatch)
    yield
    ai_spend_guard._reset_local_for_tests()


def _limits(monkeypatch, values=None):
    base = {
        ("user", "heavy", "d"): 100, ("user", "heavy", "h"): 100,
        ("user", "heavy", "m"): 100, ("user", "light", "d"): 100,
        ("global", "heavy", "h"): 10000, ("global", "heavy", "d"): 10000,
        ("global", "light", "d"): 10000,
    }
    base.update(values or {})
    monkeypatch.setattr(ai_spend_guard, "LIMITS", base)


def _flags(app, monkeypatch, *, ledger=True, enforcement=True, coach_units=5):
    app.config.update(
        AI_ALLOWANCE_LEDGER_ENABLED=ledger,
        AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED=enforcement,
        AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED=True,
        AI_CHAT_QUOTA_ENABLED=False,
        AI_ALLOWANCE_POLICY=AllowancePolicy(
            "test-f-tcqa-01",
            starter=ScopePolicy("NEVER", {f: 5 for f in SUPPORTED_FEATURES}, 1),
            starter_eligible_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
            premium=ScopePolicy("WEEKLY", {
                f: (coach_units if f == "coach" else 5) for f in SUPPORTED_FEATURES}, 1)))
    enable_subscriptions(app, monkeypatch)


@pytest.fixture
def both_on(app, monkeypatch, alice, synthetic_ai_layer, coach_providers):  # noqa: F811
    _flags(app, monkeypatch)
    premium_row(alice.id, original_id=f"tcqa-{alice.id}")
    return coach_providers


def _fresh_request_globals():
    # The ``app`` fixture's context is shared by test-client requests, so g
    # would carry one request's allowance actions into the next after_request.
    for name in ("allowance_refusal", "allowance_actions", "allowance_spend_answer"):
        g.pop(name, None)


def turn(app, headers, key="f-tcqa-01-key-0000000000000001", message="How much protein?"):
    _fresh_request_globals()
    return send(app.test_client(), {**headers, "Idempotency-Key": key}, message)


def receipt(app, headers, key):
    _fresh_request_globals()
    response = app.test_client().get(RECEIPT, headers={**headers, "Idempotency-Key": key})
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()["state"]


def _fill_own(owner, n):
    with ai_spend_guard.subject_scope(owner):
        for _ in range(n):
            ai_spend_guard.charge("bedrock")


def _ledger(owner):
    bucket = AiAllowanceBucket.query.filter_by(user_id=owner, feature="coach").one_or_none()
    rows = AiUsageReservation.query.filter_by(user_id=owner, feature="coach").all()
    return bucket, rows


def _assert_zero_dispatch_zero_charge(providers, owner):
    assert providers.bedrock.calls == 0 and providers.openai.calls == 0
    bucket, rows = _ledger(owner)
    assert bucket is not None and (bucket.used, bucket.reserved) == (0, 0)
    assert len(rows) == 1
    row = rows[0]
    assert row.state == "RELEASED"
    assert row.physical_attempts == 0
    assert row.canonical_committed is not True


# ── 1–3: own windows reach the Coach contract with the EXACT rollover ────────

@pytest.mark.parametrize("window", ["m", "h", "d"])
def test_own_window_refusal_is_coach_rate_limited_with_exact_retry_after(
        app, bearer, alice, both_on, monkeypatch, window):
    _limits(monkeypatch, {("user", "heavy", window): 2})
    _fill_own(alice.id, 2)
    response = turn(app, bearer(alice))
    assert response.status_code == 429
    error = _error(response)
    assert (error["code"], error["retryable"]) == ("COACH_RATE_LIMITED", True)
    assert response.headers["Retry-After"] == str(OWN[window])
    assert response.headers["Retry-After"] != "30"
    assert "no-store" in response.headers["Cache-Control"]
    _assert_zero_dispatch_zero_charge(both_on, alice.id)


def test_longest_exceeded_own_window_decides(app, bearer, alice, both_on, monkeypatch):
    _limits(monkeypatch, {("user", "heavy", "m"): 2, ("user", "heavy", "h"): 2})
    _fill_own(alice.id, 2)
    response = turn(app, bearer(alice))
    assert _error(response)["code"] == "COACH_RATE_LIMITED"
    assert response.headers["Retry-After"] == str(HOUR_LEFT)


def test_turn_opener_reserve_refusal_reports_its_window(app, bearer, alice, both_on, monkeypatch):
    monkeypatch.setattr(ai_spend_guard, "COACH_TURN_RESERVE", 3)
    _limits(monkeypatch, {("user", "heavy", "m"): 5})
    _fill_own(alice.id, 3)          # 2 free < 3 needed for the whole turn
    response = turn(app, bearer(alice))
    assert (response.status_code, _error(response)["code"]) == (429, "COACH_RATE_LIMITED")
    assert response.headers["Retry-After"] == str(MINUTE_LEFT)
    _assert_zero_dispatch_zero_charge(both_on, alice.id)


# ── 4–7: never an invented account wait ──────────────────────────────────────

def test_global_refusal_is_header_free_coach_unavailable(
        app, bearer, alice, make_user, both_on, monkeypatch):
    _limits(monkeypatch, {("global", "heavy", "h"): 10})
    for subject in range(9001, 9006):   # five other accounts fill the shared hour
        _fill_own(subject, 2)
    response = turn(app, bearer(alice))
    assert response.status_code == 503
    assert _error(response)["code"] == "COACH_UNAVAILABLE"
    assert "Retry-After" not in response.headers
    _assert_zero_dispatch_zero_charge(both_on, alice.id)


def test_backend_refusal_is_header_free_coach_unavailable(app, bearer, alice, both_on, monkeypatch):
    monkeypatch.setattr(ai_spend_guard, "_get_redis", lambda: _Down())
    response = turn(app, bearer(alice))
    assert _error(response)["code"] == "COACH_UNAVAILABLE"
    assert "Retry-After" not in response.headers
    _assert_zero_dispatch_zero_charge(both_on, alice.id)


@pytest.mark.parametrize("scope", ["feature", "user-unknown"])
def test_feature_scope_and_unknown_timing_send_no_header(
        app, bearer, alice, both_on, monkeypatch, scope):
    real_charge = ai_spend_guard.charge

    def refuse(provider, feature=None):
        real_charge(provider, feature)                       # counted as the guard does
        # The guard's own unknowable answers: a feature window, or an own
        # window beside a non-own one (retry_after None, request poisoned).
        ai_spend_guard._note_user_retry_after(None)
        raise AISpendLimitExceeded("feature" if scope == "feature" else "user", "heavy")

    monkeypatch.setattr(ai_spend_guard, "charge", refuse)
    response = turn(app, bearer(alice))
    assert _error(response)["code"] == "COACH_UNAVAILABLE"
    assert "Retry-After" not in response.headers
    assert both_on.bedrock.calls == 0


# ── 8: monthly/period allowance exhaustion stays its own contract ────────────

def test_allowance_exhaustion_is_distinct_from_rate_limiting(
        app, bearer, alice, synthetic_ai_layer, coach_providers, monkeypatch):  # noqa: F811
    _flags(app, monkeypatch, coach_units=1)
    premium_row(alice.id, original_id=f"tcqa-x-{alice.id}")
    headers = bearer(alice)
    assert turn(app, headers, key="f-tcqa-01-exhaust-00000000000001").status_code == 200
    assert coach_providers.bedrock.calls == 1
    response = turn(app, headers, key="f-tcqa-01-exhaust-00000000000002")
    assert response.status_code == 402
    error = response.get_json()["error"]          # existing envelope + reset details
    assert (error["code"], error["retryable"]) == ("AI_ALLOWANCE_EXHAUSTED", False)
    assert set(error["details"]) <= {"feature", "scope", "reset", "resets_at"}
    assert "Retry-After" not in response.headers
    assert coach_providers.bedrock.calls == 1            # no second dispatch


# ── 9–11: receipt, explicit retry, duplicates ────────────────────────────────

def test_refused_key_is_terminal_never_redispatched_and_a_new_explicit_key_succeeds(
        app, bearer, alice, both_on, monkeypatch):
    _limits(monkeypatch, {("user", "heavy", "m"): 2})
    _fill_own(alice.id, 2)
    headers = bearer(alice)
    key = "f-tcqa-01-retry-000000000000001"
    assert _error(turn(app, headers, key=key))["code"] == "COACH_RATE_LIMITED"
    assert receipt(app, headers, key) == "TERMINAL"
    replay = turn(app, headers, key=key)                 # same key: never a second dispatch
    assert replay.status_code == 409
    assert _error(replay)["code"].startswith("AI_ALLOWANCE_")
    assert both_on.bedrock.calls == 0
    # The window reopens (next bucket): one new EXPLICIT attempt, one dispatch, one unit.
    monkeypatch.setattr(ai_spend_guard, "time", SimpleNamespace(
        time=lambda: NOW + MINUTE_LEFT, monotonic=lambda: 0.0))
    ok = turn(app, headers, key="f-tcqa-01-retry-000000000000002")
    assert ok.status_code == 200, ok.get_data(as_text=True)
    assert both_on.bedrock.calls == 1
    bucket, rows = _ledger(alice.id)
    assert (bucket.used, bucket.reserved) == (1, 0)
    assert sorted(r.state for r in rows) == ["COMMITTED", "RELEASED"]
    assert receipt(app, headers, "f-tcqa-01-retry-000000000000002") == "TERMINAL"


def test_receipt_of_an_unseen_key_stays_unknown(app, bearer, alice, both_on):
    assert receipt(app, bearer(alice), "f-tcqa-01-never-sent-0000000001") == "UNKNOWN"


def test_owner_isolation_other_account_window_never_refuses(
        app, bearer, alice, make_user, both_on, monkeypatch):
    _limits(monkeypatch, {("user", "heavy", "m"): 2})
    other = make_user("tcqa-other")
    _fill_own(other.id, 2)                               # someone else's window is full
    response = turn(app, bearer(alice))
    assert response.status_code == 200
    assert "Retry-After" not in response.headers


# ── a committed plan tool never becomes a retryable answer ───────────────────

def test_after_a_plan_change_the_typed_refusal_is_kept(app, bearer, alice, both_on, monkeypatch):
    _limits(monkeypatch, {("user", "heavy", "m"): 2})
    _fill_own(alice.id, 2)
    monkeypatch.setattr(coach_plan_tools, "plan_changed_this_turn", lambda: True)
    response = turn(app, bearer(alice))
    error = _error(response)
    assert error["code"] == "AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE"   # unchanged behaviour
    assert error["code"] != "COACH_UNAVAILABLE"


# ── 14: flag matrix ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("ledger, enforcement", [(True, False), (False, False)])
def test_without_enforcement_the_existing_contract_is_unchanged(
        app, bearer, alice, synthetic_ai_layer, coach_providers, monkeypatch,  # noqa: F811
        ledger, enforcement):
    _flags(app, monkeypatch, ledger=ledger, enforcement=enforcement)
    _limits(monkeypatch, {("user", "heavy", "m"): 2})
    _fill_own(alice.id, 2)
    response = turn(app, bearer(alice))
    assert (response.status_code, _error(response)["code"]) == (429, "COACH_RATE_LIMITED")
    assert response.headers["Retry-After"] == str(MINUTE_LEFT)
    assert AiUsageReservation.query.filter_by(user_id=alice.id).count() == 0


def test_enforcement_without_ledger_still_refuses_before_any_provider(
        app, bearer, alice, synthetic_ai_layer, coach_providers, monkeypatch):  # noqa: F811
    _flags(app, monkeypatch, ledger=False, enforcement=True)
    response = turn(app, bearer(alice))
    error = _error(response)
    assert (response.status_code, error["code"]) == (503, "AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE")
    assert coach_providers.bedrock.calls == 0


# ── 15: the gate is narrow (no broad typed-refusal bypass) ───────────────────

def _synthetic_route(app, name, body, *, mark, refusal):
    @app.post(f"/synthetic/f-tcqa-01/{name}")
    def view():
        owner = g.synthetic_owner
        g.mobile_user = SimpleNamespace(id=owner)
        action = E.prepare(owner, "coach", {"c": name}, key=f"f-tcqa-01-gate-{name}-000000")
        action.start()
        try:
            with E.scope(action):
                E.provider_refused(refusal)
        finally:
            action.finish()
        from app.blueprints.mobile_api import mobile_error
        response = mobile_error(*body)
        return E.answer_spend_refusal(response) if mark else response
    return f"/synthetic/f-tcqa-01/{name}"


@pytest.mark.parametrize("name, body, mark, refusal, kept", [
    ("marked-user", ("COACH_UNAVAILABLE", "x", 503, True), True,
     AISpendLimitExceeded("user", "heavy", retry_after=12), True),
    ("marked-global", ("COACH_UNAVAILABLE", "x", 503, True), True,
     AISpendLimitExceeded("global", "heavy"), True),
    ("unmarked", ("NUTRITION_PLAN_UNAVAILABLE", "x", 503, True), False,
     AISpendLimitExceeded("user", "heavy", retry_after=12), False),
    ("marked-200", None, True, AISpendLimitExceeded("user", "heavy", retry_after=12), False),
    ("marked-input-budget", ("COACH_UNAVAILABLE", "x", 503, True), True,
     "input_budget", False),
    # #547 F-RB-06: a marked 429 is kept only for the account's OWN windows.
    ("marked-429-user", ("COACH_RATE_LIMITED", "x", 429, True), True,
     AISpendLimitExceeded("user", "heavy", retry_after=12), True),
    ("marked-429-global", ("COACH_RATE_LIMITED", "x", 429, True), True,
     AISpendLimitExceeded("global", "heavy"), False),
    ("marked-429-feature", ("COACH_RATE_LIMITED", "x", 429, True), True,
     AISpendLimitExceeded("feature", "heavy"), False),
    ("unmarked-429", ("COACH_RATE_LIMITED", "x", 429, True), False,
     AISpendLimitExceeded("user", "heavy", retry_after=12), False),
    ("marked-400", ("COACH_INVALID_REQUEST", "x", 400, False), True,
     AISpendLimitExceeded("user", "heavy", retry_after=12), False),
])
def test_only_a_marked_503_or_own_window_429_spend_refusal_is_kept(
        app, make_user, monkeypatch, name, body, mark, refusal, kept):
    from app.services import ai_consent
    from app.services.ai_provider_call import AIInputBudgetExceeded
    _flags(app, monkeypatch)
    user = make_user(f"gate-{name}")
    premium_row(user.id, original_id=f"gate-{name}")
    monkeypatch.setattr(ai_consent, "begin_operation", lambda uid, f, *route:
                        ai_consent.OperationAuthority(uid, f, 1, "synthetic"))
    monkeypatch.setattr(ai_consent, "authorize_operation", lambda authority: authority)
    if refusal == "input_budget":
        refusal = AIInputBudgetExceeded.__new__(AIInputBudgetExceeded)
        AISpendLimitExceeded.__init__(refusal, "user", "heavy")
    if body is None:
        @app.post(f"/synthetic/f-tcqa-01/{name}")
        def view200():
            g.mobile_user = SimpleNamespace(id=user.id)
            action = E.prepare(user.id, "coach", {"c": name}, key=f"f-tcqa-01-gate-{name}-000000")
            action.start()
            try:
                with E.scope(action):
                    E.provider_refused(refusal)
            finally:
                action.finish()
            from flask import jsonify
            return E.answer_spend_refusal(jsonify({"reply": "partial"}))
        path = f"/synthetic/f-tcqa-01/{name}"
    else:
        path = _synthetic_route(app, name, body, mark=mark, refusal=refusal)
    _fresh_request_globals()
    g.synthetic_owner = user.id
    response = app.test_client().post(path)
    code = response.get_json()["error"]["code"]
    if kept:
        assert (response.status_code, code) == (body[2], body[0])
        assert response.headers.get("Retry-After") != "30"
    else:
        assert code == "AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE"
        assert response.headers["Retry-After"] == "30"
    hold = AiUsageReservation.query.filter_by(user_id=user.id).one()
    assert hold.state == "RELEASED"                      # settlement unchanged


def test_spend_scope_is_recorded_only_for_the_guard_window_refusal(app):
    from app.services import ai_consent
    for error, scope in [
            (AISpendLimitExceeded("user", "heavy", retry_after=3), "user"),
            (AISpendLimitExceeded("global", "heavy"), "global"),
            (E.ExecutionRefused("AI_ACTION_BUDGET_EXHAUSTED"), None)]:
        action = E.Action(1, "coach", "k", "d")
        token = E._ACTIVE.set(action)
        try:
            E.provider_refused(error)
        finally:
            E._ACTIVE.reset(token)
        assert isinstance(action.refusal, E.ExecutionRefused)
        assert action.refusal.code == "AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE"
        assert action.refusal.spend_scope == scope
    action = E.Action(1, "coach", "k", "d")
    token = E._ACTIVE.set(action)
    try:
        denied = ai_consent.ConsentDenied()
        E.provider_refused(denied)
    finally:
        E._ACTIVE.reset(token)
    assert action.refusal is denied


# ── wire evidence (also run against the frozen base to reproduce T4) ─────────

def _wire(response):
    body = response.get_json()["error"]
    return {"status": response.status_code, "code": body["code"],
            "retryable": body["retryable"], "message": body["message"],
            "retry_after": response.headers.get("Retry-After")}


@pytest.mark.parametrize("case", ["own_minute", "global"])
def test_wire_example(app, bearer, alice, both_on, monkeypatch, case, request):
    if case == "own_minute":
        _limits(monkeypatch, {("user", "heavy", "m"): 2})
        _fill_own(alice.id, 2)
    else:
        _limits(monkeypatch, {("global", "heavy", "h"): 10})
        for subject in range(9001, 9006):
            _fill_own(subject, 2)
    wire = _wire(turn(app, bearer(alice)))
    import json, os
    out = os.environ.get("F_TCQA_01_WIRE_OUT")
    if out:
        with open(out, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"case": case, "minute_left": MINUTE_LEFT, **wire}) + "\n")
    expected_after = (
        {"status": 429, "code": "COACH_RATE_LIMITED", "retryable": True,
         "message": "Too many Coach messages.", "retry_after": str(MINUTE_LEFT)}
        if case == "own_minute" else
        {"status": 503, "code": "COACH_UNAVAILABLE", "retryable": True,
         "message": "The Coach is temporarily unavailable.", "retry_after": None})
    assert wire == expected_after
