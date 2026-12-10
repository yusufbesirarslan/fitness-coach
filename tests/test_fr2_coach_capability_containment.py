"""FR-2 Coach plan-capability containment (WS-B 17_/01 PATH_A, Q1-Q7; 2026-12-10).

Production serves with Coach plan changes OFF (R6, ``AI_COACH_PLAN_MUTATION_
TOOLS_ENABLED=0``). Both Coach plan capabilities promise "read and propose
changes", so the candidate retires their disclosure versions:

* A-1 ``APPROVED_VERSIONS`` is empty: nothing is offered or grantable.
* A-2 ``ai_consent._public`` omits every stored record of a closed capability
  purpose (granted, revoked, malformed, old version) from ``scopes``.
* A-5 ``RETIRED_VERSIONS`` (r3/r2): never open again, even if re-approved.
* Records are never changed; D1 ``revoke`` of a stored capability record is
  still accepted (``tests/test_fr2_coach_capability_containment_pg.py``).

Runs on the REAL source registries (``year_end_coach_capabilities``). The
``serving`` mode reproduces 13e45d18 exactly in the two changed constants
(r3/r2 approved, nothing retired) and is the differential for every claim.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import MappingProxyType

import pytest

from app.services import (
    ai_coach, ai_consent, coach_capabilities as caps, coach_capability_candidates as C,
    coach_plan_tools,
)
from app.services.coach_plan_tools import capability_request, executor, nutrition, plan_read

OWNER = 7
R2 = "d1-closure02-coach-candidate-r2"
NUTRITION_PLAN = "d1-closure02-nutrition-plan-candidate"
TRAINING_PURPOSE = "coach.training_plan_edit"
NUTRITION_PURPOSE = "coach.nutrition_plan_access"
OTHER_PURPOSES = ("coach.conversation", "training.plan", "nutrition.plan",
                  "pump_check.analysis", "qr_menu.analysis", "coach.weekly_checkin_review")


def _record(version, *, state="granted", locale="en", minutes=1):
    policy = ai_consent.POLICIES[version]
    return {"version": version, "locale": locale,
            "text_digest": dict(policy.texts)[locale],
            "contract_digest": ai_consent.contract_digest(policy),
            "action": "affirmative_grant", "state": state,
            "granted_at": (datetime.utcnow() - timedelta(minutes=minutes)).isoformat(),
            "revoked_at": None if state == "granted" else "2026-12-10T15:00:00"}


def _malformed(version):
    record = _record(version)
    record["unexpected"] = "x"          # _record_valid refuses an extra key
    return record


def _serving(monkeypatch):
    """13e45d18 in the two changed constants: r3/r2 approved, nothing retired."""
    monkeypatch.setattr(caps, "APPROVED_VERSIONS",
                        MappingProxyType(C.activation_bindings()["APPROVED_VERSIONS"]))
    monkeypatch.setattr(caps, "RETIRED_VERSIONS", frozenset())


@pytest.fixture(params=["candidate", "serving"])
def mode(request, monkeypatch, year_end_coach_capabilities):
    if request.param == "serving":
        _serving(monkeypatch)
    return request.param


class FakeD1:
    """The owner's committed consent state, as ``_state`` reads it (no DB)."""

    def __init__(self, monkeypatch, generation=5, **grants):
        self.generation, self.grants, self.reads = generation, dict(grants), 0

        @contextmanager
        def transaction(owner):
            self.reads += 1
            yield _Conn()

        def check_operation(state, authority, conn=None):
            if state["generation"] != authority.generation:
                raise ai_consent.ConsentDenied("AI_CONSENT_CHANGED")

        monkeypatch.setattr(ai_consent, "_transaction", transaction)
        monkeypatch.setattr(ai_consent, "_state", lambda conn, owner: self.state())
        monkeypatch.setattr(ai_consent, "_check_operation", check_operation)

    def state(self):
        return {"owner_id": OWNER, "generation": self.generation, "grants": dict(self.grants)}


class _Conn:
    """Answers the replay-cutoff query (no revoke/Coach event recorded)."""

    def execute(self, *_args, **_kwargs):
        return type("Result", (), {"scalar_one_or_none": staticmethod(lambda: None)})()


def _operation(generation=5):
    return ai_consent.operation_scope(ai_consent.OperationAuthority(OWNER, "coach", generation, R2))


def _every_state():
    return {
        "coach.conversation": _record(R2),
        "nutrition.plan": _record(NUTRITION_PLAN),
        TRAINING_PURPOSE: _record(C.TRAINING_R3),
        NUTRITION_PURPOSE: _record(C.NUTRITION_R2),
    }


# ── A-1 / Q1: nothing offered or grantable ───────────────────────────────

def test_q1_neither_capability_is_published_or_grantable(year_end_coach_capabilities):
    published = {d["purpose"]: d for d in ai_consent._public(
        {"generation": 0, "grants": {}})["available_disclosures"]}
    assert not set(published) & caps.CAPABILITY_PURPOSES
    assert set(published) == set(OTHER_PURPOSES)
    for capability in caps.SPECS:
        assert caps.source_open(capability) is False
    for version in caps.RETIRED_VERSIONS:
        assert caps.grant_open(ai_consent.POLICIES[version]) is False


def test_differential_serving_source_published_both(monkeypatch, year_end_coach_capabilities):
    _serving(monkeypatch)
    published = {d["purpose"] for d in ai_consent._public(
        {"generation": 0, "grants": {}})["available_disclosures"]}
    assert caps.CAPABILITY_PURPOSES <= published


# ── A-2 / Q2-Q5: no stored capability record is projected ──────────────

STATES = {
    "granted": lambda v: _record(v),
    "revoked": lambda v: _record(v, state="revoked"),
    "malformed": _malformed,
    "unknown_version": lambda v: dict(_record(v), version="d1-capability-version-never-registered"),
    "not_a_dict": lambda v: "corrupt",
}


@pytest.mark.parametrize("state", sorted(STATES))
def test_q2_to_q5_every_capability_record_state_is_omitted(state, mode):
    grants = {"coach.conversation": _record(R2), "nutrition.plan": _record(NUTRITION_PLAN),
              TRAINING_PURPOSE: STATES[state](C.TRAINING_R3),
              NUTRITION_PURPOSE: STATES[state](C.NUTRITION_R2)}
    scopes = ai_consent._public({"generation": 9, "grants": grants})["scopes"]
    if mode == "candidate":
        assert set(scopes) == {"coach.conversation", "nutrition.plan"}
    else:  # 13e45d18 projected every stored record (WS-B 17_/01 §1)
        assert {TRAINING_PURPOSE, NUTRITION_PURPOSE} <= set(scopes)


def test_q6_other_purposes_project_byte_identically(year_end_coach_capabilities, monkeypatch):
    grants = {p: _record(v) for p, v in (
        ("coach.conversation", R2), ("nutrition.plan", NUTRITION_PLAN))}
    grants["training.plan"] = _record(_launch("training.plan"), state="revoked")
    grants[TRAINING_PURPOSE] = _record(C.TRAINING_R3)
    candidate = ai_consent._public({"generation": 4, "grants": grants})
    _serving(monkeypatch)
    serving = ai_consent._public({"generation": 4, "grants": grants})
    for purpose in ("coach.conversation", "nutrition.plan", "training.plan"):
        assert candidate["scopes"][purpose] == serving["scopes"][purpose]
    assert candidate["generation"] == serving["generation"] == 4
    others = [d for d in serving["available_disclosures"] if d["purpose"] not in caps.CAPABILITY_PURPOSES]
    assert candidate["available_disclosures"] == others


def _launch(purpose):
    from app.services.ai_consent_disclosures import LAUNCH_VERSIONS
    return LAUNCH_VERSIONS[purpose]


# ── Q2: a valid Training grant opens no saved-plan read and no tool ─────

@pytest.fixture
def coach_turn(app, monkeypatch):
    monkeypatch.setattr(ai_consent, "authorize_operation", lambda _: None)
    monkeypatch.setattr(ai_consent, "authorize_coach_read", lambda *a, **k: True)

    @contextmanager
    def turn(message="what is my next workout?"):
        from app.observability import assign_request_id
        with app.test_request_context("/api/v1/coach/messages", method="POST"):
            assign_request_id()
            coach_plan_tools.begin_turn(message)
            with _operation():
                yield
    return turn


def test_q2_valid_training_grant_opens_no_saved_plan_read(mode, coach_turn, monkeypatch):
    d1 = FakeD1(monkeypatch, **_every_state())
    reads = []
    monkeypatch.setattr(plan_read, "read_current_training_plan",
                        lambda uid: reads.append(uid) or {"status": "ok", "days": []})
    with coach_turn():
        authorized = executor.training_plan_read_authorized(OWNER)
        names = {d["name"] for d in ai_coach._coach_tool_defs_for_call(OWNER)}
        payload = executor.execute_plan_read(OWNER) if not authorized else None
    if mode == "candidate":
        assert authorized is False
        assert plan_read.READ_PLAN_TOOL not in names
        assert payload == executor.results.error_result(executor.results.ERROR_CAPABILITY_DISABLED)
        assert reads == []
    else:
        # Record 62R/62S: on 13e45d18 a valid r3 grant DOES open the saved-plan
        # read (the read tool is not gated by the plan-mutation flag).
        assert authorized is True and plan_read.READ_PLAN_TOOL in names
    # Flag off in both: no write tool and no capability-request tool.
    assert not names & set(coach_plan_tools.PLAN_MUTATION_TOOL_NAMES)
    assert capability_request.REQUEST_CAPABILITY_TOOL not in names
    assert d1.reads >= 1      # the r2 conversation grant was read as before


def test_q2_capture_is_refused_before_any_d1_read(year_end_coach_capabilities, monkeypatch):
    d1 = FakeD1(monkeypatch, **_every_state())
    with _operation():
        for capability in caps.SPECS:
            with pytest.raises(ai_consent.ConsentDenied) as error:
                ai_consent.capture_capability(OWNER, capability)
            assert error.value.code == "AI_CAPABILITY_UNAVAILABLE"
    assert d1.reads == 0


# ── Q3: a valid Nutrition grant + nutrition.plan opens no nutrition tool ─

def test_q3_valid_nutrition_grant_opens_no_nutrition_tool(mode, coach_turn, monkeypatch):
    FakeD1(monkeypatch, **_every_state())
    monkeypatch.setattr(ai_consent, "begin_independent_operation",
                        lambda owner, feature, *route: ai_consent.OperationAuthority(
                            owner, feature, 5, NUTRITION_PLAN))
    with coach_turn():
        read_defs = nutrition.published_read_tool_defs(OWNER)
        edit_defs = nutrition.published_tool_defs(OWNER)
    assert list(edit_defs) == []      # flag off in both modes
    if mode == "candidate":
        assert tuple(read_defs) == ()
    else:
        assert tuple(read_defs) == (nutrition.READ_TOOL_DEF,)


def test_q3_replay_authority_holds_no_capability(mode, monkeypatch):
    FakeD1(monkeypatch, **_every_state())
    monkeypatch.setattr(ai_consent, "_operation_binding", lambda operation, owner: None)
    with _operation():
        authority = ai_consent.conversation_replay_authority(OWNER)
    if mode == "candidate":
        assert authority.granted_capabilities == frozenset()
    else:
        assert caps.TRAINING_PLAN_WRITE in authority.granted_capabilities


# ── A-5: retired versions never regain authority ─────────────────────────

def test_a5_retired_versions_stay_closed_even_if_re_approved(year_end_coach_capabilities, monkeypatch):
    monkeypatch.setattr(caps, "APPROVED_VERSIONS",
                        MappingProxyType(C.activation_bindings()["APPROVED_VERSIONS"]))
    assert caps.RETIRED_VERSIONS == {C.TRAINING_R3, C.NUTRITION_R2}
    for capability, version in ((caps.TRAINING_PLAN_WRITE, C.TRAINING_R3),
                                (caps.NUTRITION_PLAN_ACCESS, C.NUTRITION_R2)):
        policy = ai_consent.POLICIES[version]
        assert caps.source_open(capability) is False
        assert caps.version_open(capability, policy) is False
        assert caps.grant_open(policy) is False
        assert caps.projected(policy.purpose) is False
    state = {"owner_id": OWNER, "generation": 5, "grants": _every_state()}
    for capability in caps.SPECS:
        with pytest.raises(ai_consent.ConsentDenied):
            ai_consent._capability_version(state, capability)


def test_a5_source_constants(year_end_coach_capabilities):
    assert caps.APPROVED_VERSIONS == {}
    assert caps.DIRECT_APPLY_VERSIONS == frozenset()
    assert caps.CONFIRM_ALL_PLAN_MUTATIONS is True


# ── W2 (WS-C): no revival, even with every other gate forced open ────────

def test_w2_retired_versions_authorize_no_read_edit_or_undo_even_with_flag_on(
        year_end_coach_capabilities, coach_turn, monkeypatch):
    """Flag ON, nutrition source gate open, r3/r2 re-listed as approved: the
    retired grants still open no saved-plan read, no edit and no undo, and a
    capability authority captured under r3/r2 (e.g. a pre-deploy proposal)
    is refused at its recheck."""
    from app.services.nutrition_plan_mutation import access as nutrition_access
    monkeypatch.setattr(caps, "APPROVED_VERSIONS",
                        MappingProxyType(C.activation_bindings()["APPROVED_VERSIONS"]))
    monkeypatch.setattr(executor, "plan_mutation_tools_enabled", lambda: True)
    monkeypatch.setattr(nutrition_access, "NUTRITION_EDITS_ENABLED", True)
    FakeD1(monkeypatch, **_every_state())
    monkeypatch.setattr(ai_consent, "begin_independent_operation",
                        lambda owner, feature, *route: ai_consent.OperationAuthority(
                            owner, feature, 5, NUTRITION_PLAN))
    with coach_turn("add one set to my bench press"):
        assert executor.training_write_authority(OWNER) is None
        assert executor.training_write_authorized(OWNER) is False
        assert executor.training_plan_read_authorized(OWNER) is False
        assert tuple(executor.published_plan_tool_defs(OWNER)) == ()      # edits + undo
        assert nutrition.turn_authorities(OWNER) is None
        assert tuple(nutrition.published_tool_defs(OWNER)) == ()          # edits + undo
        assert tuple(nutrition.published_read_tool_defs(OWNER)) == ()
        names = {d["name"] for d in ai_coach._coach_tool_defs_for_call(OWNER)}
        assert plan_read.READ_PLAN_TOOL not in names
        assert not names & set(coach_plan_tools.PLAN_MUTATION_TOOL_NAMES)
        for capability in caps.SPECS:
            with pytest.raises(ai_consent.ConsentDenied):
                ai_consent.capture_capability(OWNER, capability)
    for capability, version in ((caps.TRAINING_PLAN_WRITE, C.TRAINING_R3),
                                (caps.NUTRITION_PLAN_ACCESS, C.NUTRITION_R2)):
        stored = ai_consent.CapabilityAuthority(
            OWNER, capability, caps.SPECS[capability].purpose, version, 5)
        with _operation():
            with pytest.raises(ai_consent.ConsentDenied):
                ai_consent.authorize_capabilities(stored)


def test_w2_source_never_lists_a_retired_version_as_approved():
    approved = set().union(*caps.APPROVED_VERSIONS.values()) if caps.APPROVED_VERSIONS else set()
    assert not approved & caps.RETIRED_VERSIONS
    assert caps.RETIRED_VERSIONS == {"d1-closure03-coach-training-plan-candidate-r3",
                                     "d1-closure03-coach-nutrition-plan-candidate-r2"}


# ── W4 (WS-C): only the two capability rows disappear ────────────────────

def test_w4_every_other_purpose_stays_listed_and_withdrawable(year_end_coach_capabilities):
    grants = {p: _record(_launch(p)) for p in OTHER_PURPOSES}
    grants.update({TRAINING_PURPOSE: _record(C.TRAINING_R3),
                   NUTRITION_PURPOSE: _record(C.NUTRITION_R2)})
    public = ai_consent._public({"generation": 12, "grants": grants})
    assert set(public["scopes"]) == set(OTHER_PURPOSES)
    assert all(scope == {"state": "granted", "version": _launch(p)}
               for p, scope in public["scopes"].items())
    published = {d["purpose"] for d in public["available_disclosures"]}
    assert published == set(OTHER_PURPOSES)
