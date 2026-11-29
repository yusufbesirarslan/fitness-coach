"""#547 F1 (founder c7251901643): legacy stranded Nutrition action keys.

Clients from 101119 onward persist ONE ``{key, fingerprint}`` per account and
endpoint before dispatch. A refusal that their release list does not name (for
example a pre-reservation 403 ``AI_CONSENT_REQUIRED``) leaves that record
behind. Any later, different input then answers "in progress" on the device
forever. The receipt cannot clear it: ``UNKNOWN`` also means absent, purged
or not-yet-bound history, so it is never proof that the old key was not
admitted.

The existing authority that settles it is the ledger's owner-scoped key
uniqueness (``uq_ai_usage_reservation_key``, checked under the owner lock in
``reserve_dispatch_within``). One key admits AT MOST ONE dispatch, ever. A
receipt-UNKNOWN legacy key is therefore never released and never replaced by a
new key. The next EXPLICIT attempt reuses the SAME key, rebound to the new
input:

* if nothing was bound to it, exactly one dispatch and one unit;
* if the old request was bound in the meantime (in flight, pending, settled),
  409 before any provider work and no unit, and the receipt then decides;
* if the old row was purged, it was terminal for at least 90 days and its
  proposal tokens expired, so the single new admission is the one action.

No backend change. These tests pin the server half of that client rule.
"""
from datetime import datetime, timedelta, timezone

import pytest
from flask import g

from ai_allowance_support import enable_subscriptions, premium_row
from consent_projection_support import allow_synthetic_authority
from app.extensions import db
from app.models import AiAllowanceBucket, AiUsageReservation, NutritionPlan
from app.services import ai, ai_consent
from app.services.ai_allowances import execution as E
from app.services.ai_allowances import service as L
from app.services.ai_allowances.policy import (
    SUPPORTED_FEATURES, AllowancePolicy, ScopePolicy,
)
from app.services.nutrition_native import plan as native_plan
from nutrition_pr7_support import (  # noqa: F401  (pytest fixtures)
    bearer, native, no_provider, save_plan_row, set_target,
)
from tests.test_nutrition_vnext_pr7_native_plan import CHOICE, Generator

GENERATE = "/api/v1/nutrition/plan/generate"
RECEIPT = "/api/v1/ai/actions/nutrition_generation"
FEATURE = "nutrition_generation"
LEGACY_KEY = "0123456789abcdef0123456789abcdef"  # 101119 shape: 32 hex
OLD_INPUT = CHOICE
NEW_INPUT = {"proteins": ["Yumurta"], "carbs": ["Pirinç"], "fats": ["Zeytinyağı"]}


@pytest.fixture
def ledger(app, make_user, monkeypatch, no_provider):
    app.config.update(
        AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED=True, AI_ALLOWANCE_LEDGER_ENABLED=True,
        AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED=True,
        AI_ALLOWANCE_POLICY=AllowancePolicy(
            "test-f1",
            starter=ScopePolicy("NEVER", {f: 5 for f in SUPPORTED_FEATURES}, 1),
            starter_eligible_from=datetime(2026, 1, 1, tzinfo=timezone.utc),
            premium=ScopePolicy("WEEKLY", {f: 5 for f in SUPPORTED_FEATURES}, 1)))
    enable_subscriptions(app, monkeypatch)
    # Provider-layer isolation only; the operation capture and publication
    # decisions below are the switch this module exercises.
    allow_synthetic_authority(monkeypatch, app)
    consent = {"granted": set(), "withdraw_during_generation": False}

    def begin(owner, feature, *route):
        if owner not in consent["granted"]:
            raise ai_consent.ConsentDenied()  # pre-reservation 403, as D1 answers
        return ai_consent.OperationAuthority(owner, feature, 1, "synthetic-f1")

    def authorize(authority):
        if authority is not None and authority.owner not in consent["granted"]:
            raise ai_consent.ConsentDenied("AI_CONSENT_CHANGED")
        return authority

    monkeypatch.setattr(ai_consent, "begin_operation", begin)
    monkeypatch.setattr(ai_consent, "authorize_operation", authorize)
    monkeypatch.setattr(ai_consent, "fence", lambda *a, **k: None)
    generator = Generator()

    def chat(*args, **kwargs):
        result = generator(*args, **kwargs)
        if consent["withdraw_during_generation"]:
            consent["granted"].clear()  # acknowledged withdrawal mid-flight
        return result

    monkeypatch.setattr(ai, "_heavy_chat", chat)

    def account(name):
        user = make_user(name)
        premium_row(user.id, original_id=f"f1-{user.id}")
        set_target(user.id)
        return user
    return {"consent": consent, "generator": generator, "account": account}


def _fresh_request_globals():
    # The ``app`` fixture's application context is reused by every test-client
    # request, so ``g`` would carry one request's allowance actions into the
    # next one's after_request. Production pushes a new context per request.
    for name in ("allowance_refusal", "allowance_actions"):
        g.pop(name, None)


def generate(native, headers, key, body):
    _fresh_request_globals()
    return native.post(GENERATE, headers={**headers, "Idempotency-Key": key}, json=body)


def receipt(native, headers, key):
    _fresh_request_globals()
    response = native.get(RECEIPT, headers={**headers, "Idempotency-Key": key})
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()["state"]


def code(response):
    return response.get_json()["error"]["code"]


def rows(owner):
    return AiUsageReservation.query.filter_by(user_id=owner).all()


def used(owner):
    bucket = AiAllowanceBucket.query.filter_by(user_id=owner, feature=FEATURE).one_or_none()
    return (0, 0) if bucket is None else (bucket.used, bucket.reserved)


def old_admission(owner, body=OLD_INPUT, key=LEGACY_KEY):
    """The legacy request as the server bound it (RESERVED, nothing settled)."""
    command = native_plan.parse_generation_request(body)
    action = E.prepare(owner, FEATURE, command, key=key)
    action.start()
    return action


def test_consent_stranded_legacy_key_rebinds_once_and_never_twice(native, bearer, ledger):
    user = ledger["account"]("f1-stranded")
    owner, headers = user.id, bearer(user)
    refused = generate(native, headers, LEGACY_KEY, OLD_INPUT)
    # D1 renders the closed-registry test environment as DISCLOSURE_UNAVAILABLE;
    # with a registered disclosure it is AI_CONSENT_REQUIRED. Both precede the hold.
    assert refused.status_code == 403 and code(refused).startswith("AI_CONSENT_")
    assert rows(owner) == [] and receipt(native, headers, LEGACY_KEY) == "UNKNOWN"

    ledger["consent"]["granted"].add(owner)
    # The device still holds the legacy record; the explicit tap reuses its key.
    first = generate(native, headers, LEGACY_KEY, NEW_INPUT)
    assert first.status_code == 200, first.get_data(as_text=True)
    assert len(first.get_json()["proposals"]) == 2
    assert len(ledger["generator"].calls) == 1 and used(owner) == (1, 0)
    assert receipt(native, headers, LEGACY_KEY) == "TERMINAL"

    for body, refusal in ((NEW_INPUT, "AI_ALLOWANCE_RESERVATION_CONFLICT"),
                          (OLD_INPUT, "AI_ALLOWANCE_IDEMPOTENCY_CONFLICT")):
        again = generate(native, headers, LEGACY_KEY, body)
        assert (again.status_code, code(again)) == (409, refusal)
    assert len(ledger["generator"].calls) == 1 and used(owner) == (1, 0)
    assert len(rows(owner)) == 1
    assert NutritionPlan.query.filter_by(user_id=owner).count() == 0  # proposals only


def test_old_request_bound_first_refuses_the_rebound_input_before_the_provider(
        native, bearer, ledger):
    user = ledger["account"]("f1-inflight-old-first")
    owner, headers = user.id, bearer(user)
    ledger["consent"]["granted"].add(owner)
    action = old_admission(owner)  # the killed process's request won the lock
    assert receipt(native, headers, LEGACY_KEY) == "PENDING"

    rebound = generate(native, headers, LEGACY_KEY, NEW_INPUT)
    assert (rebound.status_code, code(rebound)) == (409, "AI_ALLOWANCE_IDEMPOTENCY_CONFLICT")
    assert ledger["generator"].calls == [] and used(owner) == (0, 1)
    assert receipt(native, headers, LEGACY_KEY) == "PENDING"  # key retained

    # Only durable settlement (never time alone) turns the key terminal.
    row = rows(owner)[0]
    L.expire_abandoned(now=row.expires_at.replace(tzinfo=timezone.utc) + timedelta(minutes=1))
    assert receipt(native, headers, LEGACY_KEY) == "TERMINAL"
    assert action.reference == row.public_id and len(rows(owner)) == 1
    late = generate(native, headers, LEGACY_KEY, OLD_INPUT)
    assert (late.status_code, code(late)) == (409, "AI_ALLOWANCE_RESERVATION_CONFLICT")
    assert ledger["generator"].calls == []


def test_rebound_input_bound_first_fences_the_late_old_request(native, bearer, ledger):
    user = ledger["account"]("f1-inflight-new-first")
    owner, headers = user.id, bearer(user)
    ledger["consent"]["granted"].add(owner)
    assert generate(native, headers, LEGACY_KEY, NEW_INPUT).status_code == 200
    with pytest.raises(E.ExecutionRefused) as late:
        old_admission(owner)  # the delayed legacy request reaches reserve last
    assert late.value.code == "AI_ALLOWANCE_IDEMPOTENCY_CONFLICT"
    assert len(ledger["generator"].calls) == 1 and used(owner) == (1, 0)
    assert len(rows(owner)) == 1


def test_purged_terminal_history_admits_the_one_new_action(native, bearer, ledger):
    user = ledger["account"]("f1-purged")
    owner, headers = user.id, bearer(user)
    ledger["consent"]["granted"].add(owner)
    assert generate(native, headers, LEGACY_KEY, OLD_INPUT).status_code == 200
    row = rows(owner)[0]
    assert row.state != L.RESERVED
    later = row.finalized_at.replace(tzinfo=timezone.utc) + L.TERMINAL_RETENTION + timedelta(days=1)
    L.purge_retained(now=later)
    assert rows(owner) == [] and receipt(native, headers, LEGACY_KEY) == "UNKNOWN"

    again = generate(native, headers, LEGACY_KEY, NEW_INPUT)
    assert again.status_code == 200
    assert len(ledger["generator"].calls) == 2 and len(rows(owner)) == 1


def test_terminal_success_reconciles_to_the_durable_plan_without_regenerating(
        native, bearer, ledger):
    user = ledger["account"]("f1-terminal-success")
    owner, headers = user.id, bearer(user)
    ledger["consent"]["granted"].add(owner)
    assert generate(native, headers, LEGACY_KEY, OLD_INPUT).status_code == 200
    save_plan_row(owner)  # the user saved a proposal before the app was killed
    assert receipt(native, headers, LEGACY_KEY) == "TERMINAL"
    durable = native.get("/api/v1/nutrition/plan", headers=headers).get_json()["plan"]
    assert durable["state"] == "active"  # recovered from canonical storage
    for body in (OLD_INPUT, NEW_INPUT):
        assert generate(native, headers, LEGACY_KEY, body).status_code == 409
    assert len(ledger["generator"].calls) == 1 and used(owner) == (1, 0)
    assert NutritionPlan.query.filter_by(user_id=owner).count() == 1


def test_withdrawal_during_generation_withholds_and_terminally_settles_the_key(
        native, bearer, ledger):
    user = ledger["account"]("f1-withdrawn")
    owner, headers = user.id, bearer(user)
    ledger["consent"]["granted"].add(owner)
    ledger["consent"]["withdraw_during_generation"] = True
    withheld = generate(native, headers, LEGACY_KEY, NEW_INPUT)
    assert withheld.status_code == 403
    assert "proposals" not in withheld.get_data(as_text=True)
    assert receipt(native, headers, LEGACY_KEY) == "TERMINAL"
    ledger["consent"].update(granted={owner}, withdraw_during_generation=False)
    replay = generate(native, headers, LEGACY_KEY, NEW_INPUT)
    assert replay.status_code == 409 and len(ledger["generator"].calls) == 1


def test_receipts_and_admissions_are_owner_bound(native, bearer, ledger):
    a, b = ledger["account"]("f1-owner-a"), ledger["account"]("f1-owner-b")
    ha, hb = bearer(a), bearer(b)
    ledger["consent"]["granted"].update({a.id, b.id})
    old_admission(a.id)
    assert receipt(native, ha, LEGACY_KEY) == "PENDING"
    # B's view of A's key is UNKNOWN and proves nothing about A.
    assert receipt(native, hb, LEGACY_KEY) == "UNKNOWN"
    assert generate(native, hb, LEGACY_KEY, NEW_INPUT).status_code == 200
    assert receipt(native, hb, LEGACY_KEY) == "TERMINAL"
    assert receipt(native, ha, LEGACY_KEY) == "PENDING"  # A untouched
    assert used(a.id) == (0, 1) and used(b.id) == (1, 0)
    assert generate(native, ha, LEGACY_KEY, NEW_INPUT).status_code == 409


def test_ledger_off_has_no_receipt_and_no_key_authority(app, native, bearer, ledger):
    user = ledger["account"]("f1-ledger-off")
    app.config.update(AI_ALLOWANCE_LEDGER_ENABLED=False,
                      AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED=False)
    headers = {**bearer(user), "Idempotency-Key": LEGACY_KEY}
    _fresh_request_globals()
    assert native.get(RECEIPT, headers=headers).status_code == 404
    ledger["consent"]["granted"].add(user.id)
    assert generate(native, bearer(user), LEGACY_KEY, NEW_INPUT).status_code == 200
    assert rows(user.id) == []  # no ledger row: the key carries no server meaning
    db.session.rollback()


def test_another_features_row_refuses_every_attempt_and_reads_unknown(native, bearer, ledger):
    user = ledger["account"]("f1-other-feature")
    owner, headers = user.id, bearer(user)
    ledger["consent"]["granted"].add(owner)
    E.prepare(owner, "coach", {"message": "hi"}, key=LEGACY_KEY).start()
    for body in (OLD_INPUT, NEW_INPUT):
        refused = generate(native, headers, LEGACY_KEY, body)
        assert (refused.status_code, code(refused)) == (409, "AI_ALLOWANCE_IDEMPOTENCY_CONFLICT")
    # 409 + UNKNOWN: no Nutrition dispatch can exist under this key, so the
    # client releases it and the next explicit attempt mints a new key.
    assert receipt(native, headers, LEGACY_KEY) == "UNKNOWN"
    assert ledger["generator"].calls == [] and used(owner) == (0, 0)
    assert generate(native, headers, "fedcba9876543210fedcba9876543210", NEW_INPUT).status_code == 200
    assert len(ledger["generator"].calls) == 1 and used(owner) == (1, 0)


def test_enforcement_off_with_ledger_on_binds_no_row_for_any_key(app, native, bearer, ledger):
    user = ledger["account"]("f1-enforcement-off")
    owner, headers = user.id, bearer(user)
    app.config["AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED"] = False
    ledger["consent"]["granted"].add(owner)
    for _ in range(2):
        assert generate(native, headers, LEGACY_KEY, NEW_INPUT).status_code == 200
        assert receipt(native, headers, LEGACY_KEY) == "UNKNOWN"
    # Pre-existing posture: nothing is metered or deduplicated for any key.
    assert rows(owner) == [] and len(ledger["generator"].calls) == 2


def test_a_pre_reservation_409_with_unknown_is_not_a_release_signal(native, bearer, ledger):
    from app.models import UserSession
    user = ledger["account"]("f1-target-409")
    owner, headers = user.id, bearer(user)
    ledger["consent"]["granted"].add(owner)
    UserSession.query.filter_by(user_id=owner).delete()
    db.session.commit()
    refused = generate(native, headers, LEGACY_KEY, NEW_INPUT)
    assert (refused.status_code, code(refused)) == (409, "NUTRITION_TARGET_REQUIRED")
    # Answered before reservation: the key is still not-yet-bound, so UNKNOWN
    # here is NOT the IDEMPOTENCY_CONFLICT release case; the client keeps it.
    assert receipt(native, headers, LEGACY_KEY) == "UNKNOWN" and rows(owner) == []
    set_target(owner)
    assert generate(native, headers, LEGACY_KEY, NEW_INPUT).status_code == 200
    assert len(ledger["generator"].calls) == 1 and len(rows(owner)) == 1
