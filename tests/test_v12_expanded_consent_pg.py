"""FD-4 / FD-5 expanded consent on disposable PG (WS-C record 43 T-1..T-9, C-3..C-7).

Real HTTP consent route, real registry, real cohort gate and real D1 admission;
identity and SDK synthetic, no provider call. 101127 is modelled by the client
that only reads ``available_disclosures`` and ``scopes``; V1.2 by the client
that reads ``upgrade_disclosures`` and ``granted_versions``.
"""
import os

import pytest

if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("explicit disposable PostgreSQL required", allow_module_level=True)

from sqlalchemy import select  # noqa: E402

from app.extensions import db  # noqa: E402
from app.models import AIConsentEvent, User  # noqa: E402
from app.services import ai_consent, ai_consent_disclosures, ai_launch  # noqa: E402
from tests.test_f01_training_source_candidate_pg import candidate, call  # noqa: E402, F401
from tests.test_d1_four_purpose_registration_pg import _adult, _admits  # noqa: E402

pytestmark = pytest.mark.pg_concurrency

ROUTE = ("bedrock", "eu.anthropic.claude-sonnet-5-5")
CASES = [  # purpose, L, S, legacy feature, expanded feature
    ("pump_check.analysis", "d1-closure02-pump-check-candidate", "v12-pump-check-analysis-v2",
     "vision", "vision_goal"),
    ("coach.weekly_checkin_review", "d1-pd6-weekly-checkin-review-v1",
     "d1-pd6-weekly-checkin-review-v2", "coach_weekly_review", "coach_weekly_review_workouts"),
]
LEGACY_MEMBERS = ("generation", "scopes", "available_disclosures", "disclosure_groups")


@pytest.fixture(params=CASES, ids=["pump_check", "weekly_review"])
def case(request):
    return request.param


def _status(client, headers):
    return call(client, "get", "/api/v1/ai-consent", headers=headers)


def _send(client, headers, entry, action, request_id, locale="en", status=200,
          version=None):
    current = _status(client, headers)
    return call(client, "post", "/api/v1/ai-consent", headers=headers, status=status, json=dict(
        action=action, purpose=entry["purpose"], version=version or entry["version"],
        locale=locale, text_digest=entry["texts"][locale],
        contract_digest=entry["contract_digest"],
        expected_generation=current["generation"], request_id="fd45-req-" + request_id))


def _legacy_entry(client, headers, purpose):      # what 101127 shows and sends
    return next(d for d in _status(client, headers)["available_disclosures"]
                if d["purpose"] == purpose)


def _upgrade_entry(client, headers, purpose):     # what a V1.2 client shows and sends
    return next(d for d in _status(client, headers)["upgrade_disclosures"]
                if d["purpose"] == purpose)


def _owner(app):
    with app.app_context():
        return db.session.query(User).one().id


def _events(app, owner, purpose):
    with app.app_context():
        rows = db.session.execute(select(AIConsentEvent.generation, AIConsentEvent.version,
                                         AIConsentEvent.action)
                                  .where(AIConsentEvent.owner_id == owner,
                                         AIConsentEvent.purpose == purpose)
                                  .order_by(AIConsentEvent.generation)).all()
        return [tuple(row) for row in rows]


def _preflight(app, owner, feature):
    with app.app_context():
        try:
            ai_consent.preflight(owner, feature, *ROUTE)
            return True
        except ai_consent.ConsentDenied as error:
            return error.code


def _switch(monkeypatch, *versions):
    monkeypatch.setattr(ai_consent_disclosures, "EXPANDED_OFFERS", frozenset(versions))


def _legacy_view(body):
    return {k: body[k] for k in LEGACY_MEMBERS}


# ── C-1 / C-2 / T-9 ──────────────────────────────────────────────────────────

def test_legacy_response_is_identical_without_an_expanded_grant(candidate, monkeypatch):  # noqa: F811
    app, client, sdk = candidate
    headers = _adult(client)
    _switch(monkeypatch)  # FD-1 opened the release source; start explicitly closed
    closed = _status(client, headers)
    assert closed["upgrade_disclosures"] == [] and closed["granted_versions"] == {}
    _switch(monkeypatch, *ai_consent.EXPANSIONS)
    opened = _status(client, headers)
    assert _legacy_view(opened) == _legacy_view(closed)
    assert {d["version"] for d in opened["upgrade_disclosures"]} == set(ai_consent.EXPANSIONS)
    # Same for a legacy (L) holder of both purposes.
    for purpose, *_ in CASES:
        _send(client, headers, _legacy_entry(client, headers, purpose), "affirmative_grant",
              f"t9-l-{purpose}")
    on = _status(client, headers)
    _switch(monkeypatch)
    off = _status(client, headers)
    assert _legacy_view(on) == _legacy_view(off)
    assert sdk == []


# ── C-3 / C-5 / C-6 ──────────────────────────────────────────────────────────

def test_expanded_grant_only_while_its_offer_is_open(candidate, monkeypatch, case):  # noqa: F811
    app, client, sdk = candidate
    purpose, legacy, expanded, legacy_feature, _ = case
    headers = _adult(client)
    _switch(monkeypatch, expanded)
    offer = _upgrade_entry(client, headers, purpose)
    _switch(monkeypatch)
    refused = _send(client, headers, offer, "affirmative_grant", "c3-closed", status=403)
    assert refused["error"]["code"] == "AI_CONSENT_DISCLOSURE_UNAVAILABLE"
    assert _status(client, headers)["generation"] == 0             # C-5/C-6: nothing written
    _switch(monkeypatch, expanded)
    # A legacy grant is still accepted while the switch is open (101127, C-8).
    _send(client, headers, _legacy_entry(client, headers, purpose), "affirmative_grant", "c3-l")
    status = _status(client, headers)
    assert status["granted_versions"] == {purpose: legacy}         # never upgraded silently
    assert _preflight(app, _owner(app), legacy_feature) is True
    assert sdk == []


# ── T-1 / T-2 / T-7 (X-1, X-2) ───────────────────────────────────────────────

def test_legacy_grant_over_expanded_keeps_the_expanded_record(candidate, monkeypatch, case):  # noqa: F811
    app, client, sdk = candidate
    purpose, legacy, expanded, legacy_feature, feature = case
    headers = _adult(client)
    owner = _owner(app)
    _switch(monkeypatch, expanded)
    _send(client, headers, _upgrade_entry(client, headers, purpose), "affirmative_grant",
          "t1-s", locale="tr")
    before = _status(client, headers)
    # T-1: 101127 sends its legacy grant over the expanded one.
    entry = _legacy_entry(client, headers, purpose)
    first = _send(client, headers, entry, "affirmative_grant", "t1-l")
    status = _status(client, headers)
    assert status["generation"] == before["generation"] + 1
    assert status["granted_versions"] == {purpose: expanded}        # record still S
    assert _events(app, owner, purpose)[-2:] == [
        (before["generation"], expanded, "affirmative_grant"),
        (status["generation"], legacy, "affirmative_grant")]        # audit = what was sent
    assert _preflight(app, owner, feature) is True                  # S binding
    assert _preflight(app, owner, legacy_feature) == "AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE"
    # T-2: 101127 decodes the feature as allowed at its own version.
    assert status["scopes"][purpose] == {"state": "granted", "version": legacy}
    assert _legacy_view(status)["available_disclosures"] == before["available_disclosures"]
    # T-7: replaying the same request id answers identically, no new event.
    events = _events(app, owner, purpose)
    replay = call(client, "post", "/api/v1/ai-consent", headers=headers, json=dict(
        action="affirmative_grant", purpose=purpose, version=legacy, locale="en",
        text_digest=entry["texts"]["en"], contract_digest=entry["contract_digest"],
        expected_generation=before["generation"], request_id="fd45-req-t1-l"))
    assert replay == first and _events(app, owner, purpose) == events
    assert sdk == []


# ── T-3 / T-5 (X-3, X-4) ─────────────────────────────────────────────────────

def test_revoke_from_any_client_then_legacy_grant_is_plain_legacy(candidate, monkeypatch, case):  # noqa: F811
    app, client, sdk = candidate
    purpose, legacy, expanded, legacy_feature, feature = case
    headers = _adult(client)
    owner = _owner(app)
    _switch(monkeypatch, expanded)
    _send(client, headers, _upgrade_entry(client, headers, purpose), "affirmative_grant", "t3-s")
    # T-5: 101127 revokes, sending its own (legacy) version.
    entry = _legacy_entry(client, headers, purpose)
    _send(client, headers, entry, "revoke", "t5-revoke")
    status = _status(client, headers)
    assert status["scopes"][purpose]["state"] == "unavailable"
    assert status["granted_versions"] == {}
    for f in (feature, legacy_feature):
        assert _preflight(app, owner, f) == "AI_CONSENT_REQUIRED"
    # T-3: a later legacy grant creates a plain L record; S is never restored.
    _send(client, headers, entry, "affirmative_grant", "t3-l")
    status = _status(client, headers)
    assert status["granted_versions"] == {purpose: legacy}
    assert status["scopes"][purpose] == {"state": "granted", "version": legacy}
    assert _preflight(app, owner, legacy_feature) is True
    assert _preflight(app, owner, feature) == "AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE"
    assert sdk == []


# ── T-4 ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("opened", [False, True])
def test_legacy_only_holder_never_reaches_the_expanded_binding(candidate, monkeypatch, case,  # noqa: F811
                                                               opened):
    app, client, sdk = candidate
    purpose, legacy, expanded, legacy_feature, feature = case
    headers = _adult(client)
    owner = _owner(app)
    _switch(monkeypatch, *([expanded] if opened else []))
    _send(client, headers, _legacy_entry(client, headers, purpose), "affirmative_grant", "t4-l")
    status = _status(client, headers)
    assert status["scopes"][purpose] == {"state": "granted", "version": legacy}
    assert status["granted_versions"] == {purpose: legacy}
    assert _preflight(app, owner, legacy_feature) is True
    assert _preflight(app, owner, feature) == "AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE"
    assert _admits(app, owner, legacy_feature) is True
    assert _admits(app, owner, feature) != True  # noqa: E712
    with app.app_context():
        assert ai_launch.select_operation_feature(owner, legacy_feature) == legacy_feature
    assert sdk == []


# ── T-6 ──────────────────────────────────────────────────────────────────────

def test_without_a_declared_relation_a_legacy_grant_replaces_normally(candidate, monkeypatch,  # noqa: F811
                                                                     case):
    app, client, sdk = candidate
    purpose, legacy, expanded, *_ = case
    headers = _adult(client)
    _switch(monkeypatch, expanded)
    _send(client, headers, _upgrade_entry(client, headers, purpose), "affirmative_grant", "t6-s")
    from types import MappingProxyType
    monkeypatch.setattr(ai_consent, "EXPANSIONS", MappingProxyType(
        {v: e for v, e in ai_consent.EXPANSIONS.items() if v != expanded}))
    _send(client, headers, _legacy_entry(client, headers, purpose), "affirmative_grant", "t6-l")
    assert _status(client, headers)["granted_versions"] == {purpose: legacy}
    assert sdk == []


# ── T-8 / C-7 / X-5: rollback with an expanded record planted ────────────────

def test_closed_switch_admits_an_expanded_record_only_under_legacy(candidate, monkeypatch, case):  # noqa: F811
    app, client, sdk = candidate
    purpose, legacy, expanded, legacy_feature, feature = case
    headers = _adult(client)
    owner = _owner(app)
    _switch(monkeypatch, expanded)
    _send(client, headers, _upgrade_entry(client, headers, purpose), "affirmative_grant", "t8-s")
    with app.app_context():
        opened = ai_consent.begin_selected_operation(owner, legacy_feature, *ROUTE)
    assert (opened.feature, opened.version) == (feature, expanded)
    _switch(monkeypatch)                                            # rollback
    assert _preflight(app, owner, feature) == "AI_CONSENT_RECIPIENT_OR_SCOPE_UNAVAILABLE"
    assert _admits(app, owner, feature) == "AI_CONSENT_DISCLOSURE_UNAVAILABLE"
    assert _preflight(app, owner, legacy_feature) is True           # narrower, never wider
    assert _admits(app, owner, legacy_feature) is True
    with app.app_context():
        # An expanded operation opened before the rollback cannot continue.
        with pytest.raises(ai_consent.ConsentDenied):
            ai_consent.authorize_operation(opened)
        selected = ai_consent.begin_selected_operation(owner, legacy_feature, *ROUTE)
        assert (selected.feature, selected.version) == (legacy_feature, expanded)
        assert ai_launch.select_operation_feature(owner, legacy_feature) == legacy_feature
        with pytest.raises(ai_consent.ConsentDenied):
            ai_consent.begin_operation(owner, feature, *ROUTE)
    status = _status(client, headers)
    assert status["upgrade_disclosures"] == []
    assert status["scopes"][purpose] == {"state": "granted", "version": legacy}
    assert sdk == []


def test_selection_refuses_without_a_valid_grant(candidate, case):  # noqa: F811
    app, client, sdk = candidate
    _adult(client)
    owner = _owner(app)
    with app.app_context():
        for select_ in (lambda: ai_launch.select_operation_feature(owner, case[3]),
                        lambda: ai_consent.begin_selected_operation(owner, case[3], *ROUTE)):
            with pytest.raises(ai_consent.ConsentDenied) as refused:
                select_()
            assert refused.value.code == "AI_CONSENT_REQUIRED"
    assert sdk == []


# ── #615 review P3-1: a corrupt stored version, end to end ──────────────────

def _corrupt(app, owner, purpose, record):
    from sqlalchemy import text
    import json
    with app.app_context():
        db.session.execute(text("UPDATE ai_consent_state SET grants = CAST(:g AS JSON) "
                                "WHERE owner_id = :o"),
                           {"g": json.dumps({purpose: record}), "o": owner})
        db.session.commit()


@pytest.mark.parametrize("switch_open", [False, True], ids=["closed", "open"])
@pytest.mark.parametrize("version", [[], {"v": 1}, 7], ids=["list", "dict", "int"])
def test_corrupt_stored_version_fails_closed_and_the_owner_can_regrant(  # noqa: F811
        candidate, monkeypatch, case, switch_open, version):
    app, client, sdk = candidate
    purpose, legacy, expanded, legacy_feature, _feature = case
    headers = _adult(client)
    _switch(monkeypatch, *((expanded,) if switch_open else ()))
    _send(client, headers, _legacy_entry(client, headers, purpose), "affirmative_grant", "p31-l")
    owner = _owner(app)
    _corrupt(app, owner, purpose, {"version": version})
    status = _status(client, headers)                               # was 503 at 081de271
    assert status["scopes"][purpose] == {"state": "unavailable", "version": version}
    assert purpose not in status["granted_versions"]
    assert _preflight(app, owner, legacy_feature) == "AI_CONSENT_REQUIRED"
    # The owner's own repair path: an explicit affirmative grant restores it.
    _send(client, headers, _legacy_entry(client, headers, purpose), "affirmative_grant", "p31-re")
    status = _status(client, headers)
    assert status["scopes"][purpose]["state"] == "granted"
    assert status["granted_versions"] == {purpose: legacy}
    assert _preflight(app, owner, legacy_feature) is True
    assert sdk == []
