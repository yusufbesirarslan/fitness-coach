"""FR-2 Coach plan-capability containment on disposable PostgreSQL (WS-B 17_/01 Q1-Q8).

A user grants the Coach plan capabilities through the REAL ``/api/v1/ai-consent``
endpoint while the source is in its 13e45d18 state (r3/r2 approved, nothing
retired): exactly how a production record made after 2026-12-10T14:24:08Z came
to exist. The candidate then:

* projects none of those records, in any state, through status, mutate or
  replay (Q2-Q5, Q7), while every other purpose projects as before (W4);
* refuses a new capability grant (Q1) and every capture/saved-plan read (Q2);
* never changes a stored consent row or event (Q8), and still accepts the
  owner's own D1 ``revoke`` of a stored capability record (withdrawal right).
"""
import os
from types import MappingProxyType

import pytest

if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("explicit disposable PostgreSQL required", allow_module_level=True)

from sqlalchemy import text  # noqa: E402

from app.extensions import db  # noqa: E402
from app.models import User  # noqa: E402
from app.services import (  # noqa: E402
    ai_consent, coach_capabilities as caps, coach_capability_candidates as C,
)
from app.services.coach_plan_tools import executor  # noqa: E402
from tests.test_d1_four_purpose_registration_pg import _act, _adult  # noqa: E402
from tests.test_f01_training_source_candidate_pg import candidate, call  # noqa: E402, F401

pytestmark = [pytest.mark.pg_concurrency, pytest.mark.usefixtures("capability_source")]


@pytest.fixture
def capability_source(monkeypatch):
    """The REAL source capability registries only (not the full year-end set).

    ``year_end_coach_capabilities`` also opens the analytics launch bindings;
    ``create_app`` then runs ``analytics_bindings.launch.apply`` which assigns
    module globals (``fence.EXTERNAL_AUTHORITY_PATH``) that no monkeypatch
    restores, breaking every later analytics PG module in the same process.
    Analytics stays on the closed baseline here, and the guard below proves
    this module leaves the fence binding exactly as it found it.
    """
    from app.services.analytics_bindings import launch as analytics_launch
    from app.services.product_analytics import fence
    from app.services.product_analytics import settings as analytics_settings
    from tests import year_end_activation_support as activation
    activation.apply(monkeypatch, {key: value for key, value in activation.SOURCE.items()
                                   if key[0] not in (analytics_launch, analytics_settings)})
    names = ("EXTERNAL_AUTHORITY_PATH", "HEAD_STORE", "CUSTODY_CONTROLLER")
    before = {name: getattr(fence, name) for name in names}
    yield
    after = {name: getattr(fence, name) for name in names}
    for name, value in before.items():      # never leave a bound fence to later modules
        setattr(fence, name, value)
    assert after == before, "this module must not bind the analytics fence"

TRAINING = "coach.training_plan_edit"
NUTRITION = "coach.nutrition_plan_access"
OTHERS = ("coach.conversation", "nutrition.plan")


def _serving(patcher):
    patcher.setattr(caps, "APPROVED_VERSIONS",
                    MappingProxyType(C.activation_bindings()["APPROVED_VERSIONS"]))
    patcher.setattr(caps, "RETIRED_VERSIONS", frozenset())


def _rows(app):
    """Every stored consent row and event, canonical (Q8 comparison)."""
    with app.app_context():
        states = db.session.execute(text(
            "SELECT owner_id, generation, grants::text FROM ai_consent_state ORDER BY owner_id")).all()
        events = db.session.execute(text(
            "SELECT owner_id, generation, purpose, version, action, request_id, request_digest "
            "FROM ai_consent_event ORDER BY owner_id, generation")).all()
        db.session.rollback()
    return [tuple(r) for r in states], [tuple(r) for r in events]


def _capability_records(app):
    import json
    with app.app_context():
        grants = db.session.execute(text("SELECT grants FROM ai_consent_state")).scalars().all()
        db.session.rollback()
    return [{p: json.dumps(g[p], sort_keys=True) for p in (TRAINING, NUTRITION) if p in g}
            for g in grants]


def _holder(candidate, monkeypatch, *, revoke=False):  # noqa: F811
    """An adult who granted Coach, nutrition.plan and both capabilities on 13e45d18."""
    app, client, sdk = candidate
    headers = _adult(client)
    with monkeypatch.context() as serving:
        _serving(serving)
        for i, purpose in enumerate((*OTHERS, TRAINING, NUTRITION)):
            _act(client, headers, purpose, "affirmative_grant", f"fr2-grant-{i}")
        if revoke:
            for i, purpose in enumerate((TRAINING, NUTRITION)):
                _act(client, headers, purpose, "revoke", f"fr2-revoke-{i}")
        before = call(client, "get", "/api/v1/ai-consent", headers=headers)
    assert {TRAINING, NUTRITION} <= set(before["scopes"])   # 13e45d18 listed them
    with app.app_context():
        owner = db.session.query(User).one().id
    return app, client, headers, owner, before


@pytest.mark.parametrize("revoke", [False, True], ids=["granted", "revoked"])
def test_q2_q4_q7_q8_records_kept_but_never_projected(candidate, monkeypatch, revoke):  # noqa: F811
    app, client, headers, owner, before = _holder(candidate, monkeypatch, revoke=revoke)
    rows = _rows(app)

    status = call(client, "get", "/api/v1/ai-consent", headers=headers)
    assert set(status["scopes"]) == set(OTHERS)                       # Q2 / Q4
    assert {p: before["scopes"][p] for p in OTHERS} == status["scopes"]   # W4: byte-equal
    assert status["generation"] == before["generation"]
    assert not {d["purpose"] for d in status["available_disclosures"]} & caps.CAPABILITY_PURPOSES
    assert _rows(app) == rows                                         # Q8: a read writes nothing

    # Q7: a mutate on another purpose answers with the same omission, and
    # leaves the stored capability records byte-identical.
    records = _capability_records(app)
    response = client.post("/api/v1/ai-consent", headers=headers, json=dict(
        action="revoke", purpose="nutrition.plan", version="", locale="en", text_digest="",
        contract_digest="", expected_generation=status["generation"], request_id="fr2-other"))
    assert response.status_code == 200
    body = response.get_json()
    assert set(body["scopes"]) == set(OTHERS) and body["scopes"]["nutrition.plan"]["state"] == "unavailable"
    assert _capability_records(app) == records
    replay = client.post("/api/v1/ai-consent", headers=headers, json=dict(
        action="revoke", purpose="nutrition.plan", version="", locale="en", text_digest="",
        contract_digest="", expected_generation=status["generation"], request_id="fr2-other"))
    assert set(replay.get_json()["scopes"]) == set(OTHERS)            # replay: same omission

    # W4: an unrelated purpose stays grantable and withdrawable (grant ->
    # revoke -> re-grant round trip), and the capability records never move.
    for step, action in enumerate(("affirmative_grant", "revoke", "affirmative_grant")):
        _act(client, headers, "qr_menu.analysis", action, f"fr2-qr-{step}")
        scopes = call(client, "get", "/api/v1/ai-consent", headers=headers)["scopes"]
        assert scopes["qr_menu.analysis"]["state"] == (
            "granted" if action == "affirmative_grant" else "unavailable")
        assert not set(scopes) & caps.CAPABILITY_PURPOSES
    assert _capability_records(app) == records


def test_q1_q2_no_new_grant_no_capture_no_saved_plan_read(candidate, monkeypatch):  # noqa: F811
    app, client, headers, owner, _before = _holder(candidate, monkeypatch)
    status = call(client, "get", "/api/v1/ai-consent", headers=headers)
    for version in (C.TRAINING_R3, C.NUTRITION_R2):
        policy = ai_consent.POLICIES[version]
        response = client.post("/api/v1/ai-consent", headers=headers, json=dict(
            action="affirmative_grant", purpose=policy.purpose, version=version, locale="en",
            text_digest=dict(policy.texts)["en"], contract_digest=ai_consent.contract_digest(policy),
            expected_generation=status["generation"], request_id=f"fr2-regrant-{version[-2:]}"))
        assert response.status_code == 403
        assert response.get_json()["error"]["code"] == "AI_CONSENT_DISCLOSURE_UNAVAILABLE"
    generation = call(client, "get", "/api/v1/ai-consent", headers=headers)["generation"]
    authority = ai_consent.OperationAuthority(owner, "coach", generation,
                                              "d1-closure02-coach-candidate-r2")
    with app.test_request_context():
        with ai_consent.operation_scope(authority):
            for capability in caps.SPECS:
                with pytest.raises(ai_consent.ConsentDenied) as error:
                    ai_consent.capture_capability(owner, capability)
                assert error.value.code == "AI_CAPABILITY_UNAVAILABLE"
            assert executor.training_plan_read_authorized(owner) is False


def test_withdrawal_of_a_stored_capability_record_is_still_accepted(candidate, monkeypatch):  # noqa: F811
    """The owner's own D1 revoke never depended on publication: a stored
    capability record can still be withdrawn (records an event), it stays
    unprojected, and nothing re-grants it."""
    app, client, headers, owner, _before = _holder(candidate, monkeypatch)
    _states, events = _rows(app)
    status = call(client, "get", "/api/v1/ai-consent", headers=headers)
    response = client.post("/api/v1/ai-consent", headers=headers, json=dict(
        action="revoke", purpose=TRAINING, version=C.TRAINING_R3, locale="en", text_digest="",
        contract_digest="", expected_generation=status["generation"], request_id="fr2-cap-revoke"))
    assert response.status_code == 200
    assert TRAINING not in response.get_json()["scopes"]
    _states, after = _rows(app)
    assert after[:len(events)] == events                              # history kept, append-only
    assert [(e[2], e[4]) for e in after[len(events):]] == [(TRAINING, "revoke")]
