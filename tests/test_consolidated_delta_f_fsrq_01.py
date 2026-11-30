"""#547 F-FSRQ-01 (founder c7277073946 F2, Option B) + O-FSRQ-02 (F3).

F-FSRQ-01: a native Coach send refused by the route limiter (429
``COACH_RATE_LIMITED``) or the failure cooldown (429 ``COACH_COOLING_DOWN``)
is refused BEFORE its logical action, so no allowance row existed for its
``Idempotency-Key`` and the receipt stayed UNKNOWN forever; the client kept
the key and locked the composer to that exact text (also across relaunch).
Option B: the route records a server-authoritative TERMINAL receipt for THAT
request, under the existing owner lock and per-owner key uniqueness, only
when the owner has no row for the key, never touching an existing PENDING,
SUCCEEDED or TERMINAL row, with zero attempts and nothing reserved/charged.

O-FSRQ-02: the route limiter no longer counts a request either window would
refuse (no hit), and its ``Retry-After`` is the limiter's own remaining time
for the latest exceeded window, or absent when that cannot be read.

Real composition: route, ledger, receipt route, provider door and Coach loop;
only SDK clients are fakes and D1 uses the named ``synthetic_ai_layer`` seam.
"""
from datetime import datetime, timezone

import pytest
from limits import parse

from app.blueprints import mobile_coach as route
from app.extensions import db, limiter
from app.models import AiUsageReservation, CoachConversation, CoachMessage
from app.services import ai_recovery
from app.services.ai_allowances import execution as E
from app.services.ai_allowances import service as ledger
from app.services.ai_allowances.errors import AllowanceError
from app.services.ai_pipeline import coach_command
from tests.test_final_delta_f_tcqa_01_spend_refusal import (  # noqa: F401  (fixtures)
    _flags, _guard, _ledger, _no_other_model, both_on, receipt, turn,
)
from tests.test_mobile_coach_api import (  # noqa: F401  (fixtures)
    _error, alice, bearer, send,
)
from tests.test_ai_spend_guard import coach_providers  # noqa: F401  (fixture)

KEY = "f-fsrq-01-key-00000000000000001"
TEXT = "How much protein?"


def _coach_rows(owner):
    return (CoachMessage.query.join(CoachConversation)
            .filter(CoachConversation.user_id == owner).count())


@pytest.fixture
def limited(monkeypatch):
    """The route limiter refuses this request (wait 7 s) before any work."""
    monkeypatch.setattr(route, "_route_limit_refusal", lambda: ("refused", 7))


def _assert_terminal_refusal_row(owner, providers):
    bucket, rows = _ledger(owner)
    assert len(rows) == 1
    row = rows[0]
    assert (row.state, row.outcome, row.billing_evidence) == (
        "RELEASED", "refused_before_provider", "CONFIRMED_NOT_BILLED")
    assert row.provider_billed is False
    assert row.physical_attempts == 0 and row.canonical_committed is False
    assert row.physical_budget is None             # never a physical authority
    assert (bucket.used, bucket.reserved) == (0, 0)  # nothing held or charged
    assert providers.bedrock.calls == 0 and providers.openai.calls == 0
    assert _coach_rows(owner) == 0
    return row


# ── The reproduced lock, now terminal ─────────────────────────────────────────

def test_route_429_records_a_terminal_receipt_and_answers_unchanged(
        app, bearer, alice, both_on, limited):
    headers = bearer(alice)
    response = turn(app, headers, key=KEY, message=TEXT)
    assert response.status_code == 429
    error = _error(response)
    assert (error["code"], error["retryable"]) == ("COACH_RATE_LIMITED", True)
    assert response.headers["Retry-After"] == "7"
    assert receipt(app, headers, KEY) == "TERMINAL"
    _assert_terminal_refusal_row(alice.id, both_on)


def test_terminal_receipt_is_durable_across_a_fresh_client(
        app, bearer, alice, both_on, limited):
    """Relaunch: a new client/session reads the same server-owned receipt."""
    first, second = bearer(alice), bearer(alice)      # two independent sessions
    turn(app, first, key=KEY)
    db.session.expunge_all()                          # nothing cached in-process
    assert receipt(app, second, KEY) == "TERMINAL"


def test_cooldown_429_records_a_terminal_receipt(
        app, bearer, alice, both_on, monkeypatch):
    monkeypatch.setattr(ai_recovery, "ai_cooldown_remaining", lambda user_id: 42)
    headers = bearer(alice)
    response = turn(app, headers, key=KEY)
    assert (response.status_code, _error(response)["code"]) == (429, "COACH_COOLING_DOWN")
    assert response.headers["Retry-After"] == "42"
    assert receipt(app, headers, KEY) == "TERMINAL"
    _assert_terminal_refusal_row(alice.id, both_on)


def test_different_text_with_a_new_explicit_key_succeeds_after_the_refusal(
        app, bearer, alice, both_on, monkeypatch):
    headers = bearer(alice)
    monkeypatch.setattr(route, "_route_limit_refusal", lambda: ("refused", 7))
    turn(app, headers, key=KEY, message=TEXT)
    monkeypatch.setattr(route, "_route_limit_refusal", lambda: None)
    ok = turn(app, headers, key="f-fsrq-01-key-00000000000000002", message="Edited text")
    assert ok.status_code == 200, ok.get_data(as_text=True)
    assert both_on.bedrock.calls == 1
    bucket, rows = _ledger(alice.id)
    assert (bucket.used, bucket.reserved) == (1, 0)
    assert sorted(r.state for r in rows) == ["COMMITTED", "RELEASED"]


def test_same_key_replay_is_refused_never_dispatched_and_fingerprints_match(
        app, bearer, alice, both_on, monkeypatch):
    """Same key + same text = the receipt's own fingerprint (retained terminal
    replay); same key + other text = an idempotency conflict. Neither runs."""
    headers = bearer(alice)
    monkeypatch.setattr(route, "_route_limit_refusal", lambda: ("refused", 7))
    turn(app, headers, key=KEY, message=TEXT)
    monkeypatch.setattr(route, "_route_limit_refusal", lambda: None)
    same = turn(app, headers, key=KEY, message=TEXT)
    other = turn(app, headers, key=KEY, message="Edited text")
    assert (same.status_code, _error(same)["code"]) == (409, "AI_ALLOWANCE_RESERVATION_CONFLICT")
    assert (other.status_code, _error(other)["code"]) == (409, "AI_ALLOWANCE_IDEMPOTENCY_CONFLICT")
    assert both_on.bedrock.calls == 0
    _assert_terminal_refusal_row(alice.id, both_on)


# ── Never overwrite, never certify what was not this request ─────────────────

def _fingerprint(owner, text=TEXT, language="en"):
    return E.fingerprint(owner, "coach", coach_command(text, [], language, None))


def test_previously_pending_key_is_never_rewritten(app, bearer, alice, both_on, limited):
    hold = ledger.reserve_dispatch_within(alice.id, "coach", KEY, _fingerprint(alice.id), 8)
    db.session.commit()
    headers = bearer(alice)
    assert turn(app, headers, key=KEY).status_code == 429
    assert receipt(app, headers, KEY) == "PENDING"
    row = AiUsageReservation.query.filter_by(public_id=hold.reference).one()
    assert (row.state, row.outcome, row.billing_evidence) == ("RESERVED", None, "UNKNOWN")


def test_previously_successful_key_is_never_rewritten(
        app, bearer, alice, both_on, monkeypatch):
    headers = bearer(alice)
    monkeypatch.setattr(route, "_route_limit_refusal", lambda: None)
    assert turn(app, headers, key=KEY).status_code == 200
    monkeypatch.setattr(route, "_route_limit_refusal", lambda: ("refused", 7))
    assert turn(app, headers, key=KEY).status_code == 429
    (row,) = _ledger(alice.id)[1]
    assert (row.state, row.outcome) == ("COMMITTED", "success")
    assert receipt(app, headers, KEY) == "TERMINAL"


def test_ambiguous_dispatched_key_is_never_certified_as_not_billed(
        app, bearer, alice, both_on, limited):
    """A reserved key with a recorded attempt stays UNKNOWN billing/PENDING."""
    hold = ledger.reserve_dispatch_within(alice.id, "coach", KEY, _fingerprint(alice.id), 8)
    db.session.commit()
    AiUsageReservation.query.filter_by(public_id=hold.reference).update(
        {"physical_attempts": 1})
    db.session.commit()
    turn(app, bearer(alice), key=KEY)
    row = AiUsageReservation.query.filter_by(public_id=hold.reference).one()
    assert (row.state, row.physical_attempts, row.billing_evidence) == ("RESERVED", 1, "UNKNOWN")


def test_fingerprint_mismatch_row_is_never_rewritten(app, bearer, alice, both_on, limited):
    ledger.reserve_dispatch_within(alice.id, "coach", KEY, _fingerprint(alice.id, "other"), 8)
    db.session.commit()
    turn(app, bearer(alice), key=KEY, message=TEXT)
    (row,) = _ledger(alice.id)[1]
    assert row.state == "RESERVED" and row.request_fingerprint == _fingerprint(alice.id, "other")


def test_owner_isolation_and_owner_switch(app, bearer, alice, make_user, both_on, limited):
    from ai_allowance_support import premium_row
    other = make_user("fsrq-other", language="en")
    premium_row(other.id, original_id=f"fsrq-{other.id}")
    turn(app, bearer(other), key=KEY)
    assert receipt(app, bearer(other), KEY) == "TERMINAL"
    # Alice's key namespace is untouched by Bob's receipt.
    assert receipt(app, bearer(alice), KEY) == "UNKNOWN"
    assert _ledger(alice.id)[1] == []


@pytest.mark.parametrize("headers_extra", [{}, {"Idempotency-Key": "short"}])
def test_missing_or_invalid_key_records_nothing(
        app, bearer, alice, both_on, limited, headers_extra):
    from tests.test_final_delta_f_tcqa_01_spend_refusal import _fresh_request_globals
    _fresh_request_globals()
    response = send(app.test_client(), {**bearer(alice), **headers_extra})
    assert response.status_code == 429
    assert _ledger(alice.id)[1] == []


def test_invalid_body_still_gets_the_429_first_and_records_nothing(
        app, bearer, alice, both_on, limited):
    from tests.test_final_delta_f_tcqa_01_spend_refusal import _fresh_request_globals
    _fresh_request_globals()
    response = send(app.test_client(), {**bearer(alice), "Idempotency-Key": KEY},
                    json={"message": "x", "user_id": 1})
    assert (response.status_code, _error(response)["code"]) == (429, "COACH_RATE_LIMITED")
    assert _ledger(alice.id)[1] == []


def test_without_enforcement_nothing_is_recorded_and_the_answer_is_unchanged(
        app, bearer, alice, synthetic_ai_layer, coach_providers, monkeypatch, limited):
    _flags(app, monkeypatch, ledger=True, enforcement=False)
    response = turn(app, bearer(alice), key=KEY)
    assert (response.status_code, _error(response)["code"]) == (429, "COACH_RATE_LIMITED")
    assert AiUsageReservation.query.count() == 0


def test_a_terminal_refusal_row_can_never_fund_a_physical_attempt(
        app, bearer, alice, both_on, limited):
    turn(app, bearer(alice), key=KEY)
    (row,) = _ledger(alice.id)[1]
    with pytest.raises(AllowanceError):
        ledger.record_dispatch_attempt(alice.id, row.public_id)
    assert AiUsageReservation.query.one().physical_attempts == 0


def test_exhausted_allowance_still_records_without_touching_the_bucket(
        app, bearer, alice, both_on, limited):
    from app.models import AiAllowanceBucket
    turn(app, bearer(alice), key="f-fsrq-01-seed-000000000000001")
    bucket = AiAllowanceBucket.query.filter_by(user_id=alice.id, feature="coach").one()
    bucket.used = bucket.granted
    db.session.commit()
    turn(app, bearer(alice), key=KEY)
    assert receipt(app, bearer(alice), KEY) == "TERMINAL"
    bucket = AiAllowanceBucket.query.filter_by(user_id=alice.id, feature="coach").one()
    assert (bucket.used, bucket.reserved) == (bucket.granted, 0)


def test_receipts_per_owner_are_capped_per_hour(app, alice, both_on, monkeypatch):
    """Review F4: a client minting endless keys cannot grow the ledger unbounded."""
    monkeypatch.setattr(ledger, "PRE_RESERVATION_RECEIPTS_PER_HOUR", 2)
    keys = [f"f-fsrq-01-cap-{i:018d}" for i in range(3)]
    assert [ledger.record_refused_before_reservation(
        alice.id, "coach", key, _fingerprint(alice.id), 8) for key in keys] == [True, True, False]
    assert AiUsageReservation.query.count() == 2
    # Ordinary zero-attempt settlements are not counted as receipts.
    ledger.reserve_dispatch_within(alice.id, "coach", "f-fsrq-01-admit-000000000001",
                                   _fingerprint(alice.id), 8)
    db.session.commit()
    assert ledger._recent_pre_reservation_receipts(
        alice.id, datetime.now(timezone.utc)) == 2


# ── Ledger seam: atomic admission ordering, both directions ───────────────────

def test_receipt_first_fences_a_racing_admission_of_the_same_key(app, alice, both_on):
    assert ledger.record_refused_before_reservation(
        alice.id, "coach", KEY, _fingerprint(alice.id), 8) is True
    with pytest.raises(AllowanceError) as caught:
        ledger.reserve_dispatch_within(alice.id, "coach", KEY, _fingerprint(alice.id), 8)
    assert caught.value.code == "AI_ALLOWANCE_RESERVATION_CONFLICT"
    db.session.rollback()


def test_admission_first_makes_the_receipt_a_no_op(app, alice, both_on):
    ledger.reserve_dispatch_within(alice.id, "coach", KEY, _fingerprint(alice.id), 8)
    db.session.commit()
    assert ledger.record_refused_before_reservation(
        alice.id, "coach", KEY, _fingerprint(alice.id), 8) is False
    assert ledger.record_refused_before_reservation(
        alice.id, "coach", KEY, _fingerprint(alice.id), 8) is False
    assert AiUsageReservation.query.one().state == "RESERVED"


@pytest.mark.parametrize("bad", [
    {"fingerprint": "x" * 64}, {"fingerprint": None}, {"attempt_limit": 0},
    {"attempt_limit": True}, {"key": "short"}, {"feature": "nope"},
])
def test_ledger_seam_validates_every_input(app, alice, both_on, bad):
    args = {"feature": "coach", "key": KEY, "fingerprint": _fingerprint(alice.id),
            "attempt_limit": 8, **bad}
    with pytest.raises(AllowanceError):
        ledger.record_refused_before_reservation(
            alice.id, args["feature"], args["key"], args["fingerprint"], args["attempt_limit"])
    assert AiUsageReservation.query.count() == 0


def test_execution_seam_refuses_another_feature_or_a_foreign_owner(
        app, alice, make_user, both_on):
    other = make_user("fsrq-foreign")
    with app.test_request_context(headers={"Idempotency-Key": KEY}):
        from flask import g
        g.mobile_user = alice
        command = coach_command(TEXT, [], "en", None)
        assert E.record_refused_before_reservation(alice.id, "qr_menu", command) is False
        assert E.record_refused_before_reservation(other.id, "coach", command) is False
        assert not g.get("allowance_refusal") and not g.get("allowance_actions")
    assert AiUsageReservation.query.count() == 0


def test_readiness_refactor_keeps_both_refusal_codes(app, monkeypatch):
    app.config.update(AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED=True,
                      AI_ALLOWANCE_LEDGER_ENABLED=False)
    with app.test_request_context():
        with pytest.raises(E.ExecutionRefused) as caught:
            E.require_ready()
        assert caught.value.code == "AI_ALLOWANCE_TEMPORARILY_UNAVAILABLE"
    app.config.update(AI_ALLOWANCE_LEDGER_ENABLED=True,
                      AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED=True, AI_ALLOWANCE_POLICY=None)
    with app.test_request_context():
        with pytest.raises(E.ExecutionRefused) as caught:
            E.require_ready()
        assert caught.value.code == "AI_ALLOWANCE_POLICY_UNCONFIGURED"


# ── O-FSRQ-02: no refused-retry inflation, real remaining time ────────────────

@pytest.fixture
def real_limiter():
    limiter.reset()
    limiter.enabled = True
    try:
        yield
    finally:
        limiter.enabled = False
        limiter.reset()


def _window(owner, rule):
    stats = limiter.limiter.get_window_stats(
        parse(rule), str(owner), "mobile_api.send_coach_message")
    return stats


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_burst_refused_retries_no_longer_consume_the_hourly_budget(
        app, bearer, alice, coach_providers, real_limiter, monkeypatch):
    monkeypatch.setattr(route, "AI_BURST_RATELIMIT", "2 per minute")
    headers = bearer(alice)
    codes = [send(app.test_client(), headers).status_code for _ in range(6)]
    assert codes == [200, 200, 429, 429, 429, 429]
    assert _window(alice.id, route.AI_RATELIMIT).remaining == 30 - 2
    assert _window(alice.id, "2 per minute").remaining == 0


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_retry_after_is_the_remaining_time_of_the_latest_exceeded_window(
        app, bearer, alice, coach_providers, real_limiter, monkeypatch):
    monkeypatch.setattr(route, "AI_RATELIMIT", "1 per hour")
    monkeypatch.setattr(route, "AI_BURST_RATELIMIT", "1 per minute")
    headers = bearer(alice)
    assert send(app.test_client(), headers).status_code == 200
    storage = limiter.limiter.storage
    hour_key = parse("1 per hour").key_for(str(alice.id), "mobile_api.send_coach_message")
    import time
    storage.expirations[hour_key] = time.time() + 1234.2
    response = send(app.test_client(), headers)
    assert (response.status_code, _error(response)["code"]) == (429, "COACH_RATE_LIMITED")
    assert response.headers["Retry-After"] == "1235"       # not 3600, not 60


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_unknowable_remaining_time_sends_no_header(
        app, bearer, alice, coach_providers, real_limiter, monkeypatch):
    monkeypatch.setattr(route, "AI_BURST_RATELIMIT", "1 per minute")
    headers = bearer(alice)
    assert send(app.test_client(), headers).status_code == 200
    strategy = limiter.limiter
    monkeypatch.setattr(type(strategy), "get_window_stats",
                        lambda self, *a: (_ for _ in ()).throw(ConnectionError("down")))
    response = send(app.test_client(), headers)
    assert response.status_code == 429
    assert "Retry-After" not in response.headers


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_a_failing_read_only_check_falls_back_to_the_unchanged_counting_path(
        app, bearer, alice, coach_providers, real_limiter, monkeypatch):
    monkeypatch.setattr(route, "AI_BURST_RATELIMIT", "1 per minute")
    strategy = limiter.limiter
    monkeypatch.setattr(type(strategy), "test",
                        lambda self, *a, **k: (_ for _ in ()).throw(ConnectionError("down")))
    headers = bearer(alice)
    assert send(app.test_client(), headers).status_code == 200
    response = send(app.test_client(), headers)       # the atomic hit refuses
    assert response.status_code == 429
    assert 1 <= int(response.headers["Retry-After"]) <= 60
    assert coach_providers.bedrock.calls == 1


def test_disabled_limiter_admits_without_reading_windows(app, monkeypatch):
    calls = []
    monkeypatch.setattr(limiter, "enabled", False)
    with app.test_request_context():
        monkeypatch.setattr(route, "_check_rate_limits", lambda: calls.append(1))
        assert route._route_limit_refusal() is None
    assert calls == [1]
