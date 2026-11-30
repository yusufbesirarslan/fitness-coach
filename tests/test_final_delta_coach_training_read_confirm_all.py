"""Final legal delta (#547 c7255836571 F2, c7258476396 F6): inactive preparation.

* The saved Training Plan READ (B1 ``get_current_training_plan``) is fenced
  under the SEPARATE combined Coach Training READ/WRITE capability
  (``coach.training_plan_edit``) before anything is loaded, forwarded or
  published. An r2 Coach grant alone never opens it. Closed in this source.
* Confirm-all: no Coach saved-plan mutation is applied directly, including the
  reversible one-exercise ±1 set rule, whatever the registry holds.
* Ordinary r2 tools, the current-workout context and history are unchanged.

SQLite layer; the real capability fence is qualified on PostgreSQL by
``tests/test_coach_capability_authority_pg.py``.
"""
from types import MappingProxyType

import pytest

from app.services import ai_coach, ai_consent, coach_capabilities as caps, coach_plan_tools
from app.services.coach_plan_policy import (
    REQUIRE_CONFIRMATION, ImpactFacts, decide_plan_mutation_impact,
)
from app.services.coach_plan_policy.decisions import UNDO_LAST_CHANGE
from app.services.coach_plan_tools import executor, plan_read
from app.services.plan_mutation import (
    AddExerciseCommand, MoveTrainingDayCommand, RemoveExerciseCommand,
    ReplaceExerciseCommand, UpdateExercisePrescriptionCommand,
)

R2 = "d1-closure02-coach-candidate-r2"
READ = plan_read.READ_PLAN_TOOL
OWNER = 7


@pytest.fixture
def r2_turn(app, monkeypatch):
    """An authorized r2 Coach operation: the r2 read categories ALLOW."""
    monkeypatch.setattr(ai_consent, "authorize_operation", lambda _: None)

    def scope():
        return ai_consent.operation_scope(ai_consent.OperationAuthority(OWNER, "coach", 5, R2))
    with app.test_request_context():
        yield scope


@pytest.fixture
def read_spy(monkeypatch):
    calls = []
    monkeypatch.setattr(plan_read, "read_current_training_plan",
                        lambda uid: calls.append(uid) or {"status": "ok", "days": []})
    monkeypatch.setattr(executor, "read_current_training_plan",
                        plan_read.read_current_training_plan, raising=False)
    return calls


def _names(defs):
    return [d["name"] for d in defs]


def test_source_is_closed_and_r2_alone_never_opens_the_saved_plan_read(r2_turn, read_spy):
    assert caps.APPROVED_VERSIONS == {}
    with r2_turn():
        assert ai_consent.authorize_coach_read(
            OWNER, "training_history", "fitness_preferences", "tool_results")
        assert executor.training_plan_read_authorized(OWNER) is False
        assert READ not in _names(ai_coach._coach_tool_defs_for_call(OWNER))
        payload = coach_plan_tools.execute_plan_read(OWNER)
    assert payload["error"] == "CAPABILITY_DISABLED"
    assert read_spy == []                    # nothing loaded, nothing forwarded


def test_outside_an_ai_operation_the_read_stays_closed(app, read_spy):
    with app.test_request_context():
        assert executor.training_plan_read_authorized(OWNER) is False
        assert READ not in _names(ai_coach._coach_tool_defs_for_call(OWNER))


def test_with_the_capability_the_read_opens_and_is_rechecked_before_publication(
        r2_turn, read_spy, synthetic_capability_authority, monkeypatch):
    rechecked = []
    monkeypatch.setattr(ai_consent, "authorize_capabilities",
                        lambda *a: rechecked.append(a))
    with r2_turn():
        assert executor.training_plan_read_authorized(OWNER) is True
        assert _names(ai_coach._coach_tool_defs_for_call(OWNER)).count(READ) == 1
        payload = coach_plan_tools.execute_plan_read(OWNER)
    assert payload["status"] == "ok"
    assert read_spy == [OWNER]
    assert len(rechecked) == 1
    (authority,), = rechecked
    assert (authority.owner, authority.capability) == (OWNER, caps.TRAINING_PLAN_WRITE)


def test_a_withdrawal_at_publication_ends_the_turn_and_publishes_nothing(
        r2_turn, read_spy, synthetic_capability_authority, monkeypatch):
    def withdrawn(*authorities):
        raise ai_consent.ConsentDenied("AI_CONSENT_CHANGED")
    monkeypatch.setattr(ai_consent, "authorize_capabilities", withdrawn)
    with r2_turn():
        with pytest.raises(ai_consent.ConsentDenied):
            ai_coach._dispatch_coach_tool(OWNER, READ, "{}")


def test_another_owners_capability_never_opens_the_read(
        r2_turn, read_spy, synthetic_capability_authority):
    with r2_turn():
        with pytest.raises(ai_consent.ConsentDenied):
            executor.training_plan_read_authorized(OWNER + 1)
    assert read_spy == []


def test_ordinary_r2_tools_are_unchanged_by_the_read_fence(
        r2_turn, synthetic_capability_authority, monkeypatch):
    with r2_turn():
        opened = _names(ai_coach._coach_tool_defs_for_call(OWNER))
    monkeypatch.setattr(ai_consent, "capture_capability",
                        lambda *a: (_ for _ in ()).throw(ai_consent.ConsentDenied()))
    from flask import g
    g.pop(executor._CAPABILITY_ATTR, None)
    with r2_turn():
        closed = _names(ai_coach._coach_tool_defs_for_call(OWNER))
    assert [n for n in opened if n != READ] == closed


# ── confirm-all ──────────────────────────────────────────────────────────────

def _fully_registered(monkeypatch):
    version = "test-capability-training-edit-direct"
    monkeypatch.setattr(caps, "APPROVED_VERSIONS",
                        MappingProxyType({caps.TRAINING_PLAN_WRITE: frozenset({version})}))
    monkeypatch.setattr(caps, "DIRECT_APPLY_VERSIONS", frozenset({version}))
    return ai_consent.CapabilityAuthority(OWNER, caps.TRAINING_PLAN_WRITE,
                                          "coach.training_plan_edit", version, 5)


def test_confirm_all_closes_direct_apply_even_if_a_version_were_registered(monkeypatch):
    authority = _fully_registered(monkeypatch)
    assert caps.CONFIRM_ALL_PLAN_MUTATIONS is True
    assert caps.direct_apply_allowed(authority) is False


def test_the_plus_minus_one_set_edit_stages_a_proposal_not_a_write(app, monkeypatch):
    authority = _fully_registered(monkeypatch)
    monkeypatch.setattr(ai_consent, "active_capability", lambda *a: authority)
    command = UpdateExercisePrescriptionCommand(day="Pazartesi", exercise="Squat", sets=4)
    plan = object()
    monkeypatch.setattr("app.services.coach_plan_tools.proposals.changed_document_leaves",
                        lambda p, c: [(("program", 0, "egzersizler", 0, "set"), 3, 4)])
    with app.test_request_context():
        assert executor._direct_apply_low_impact(
            OWNER, plan, command, ImpactFacts(touches_active_session=False)) is False


@pytest.mark.parametrize("command", [
    UpdateExercisePrescriptionCommand(day="Pazartesi", exercise="Squat", sets=4),
    AddExerciseCommand(day="Pazartesi", exercise="Squat", sets=3, reps="8"),
    RemoveExerciseCommand(day="Pazartesi", exercise="Squat"),
    ReplaceExerciseCommand(day="Pazartesi", exercise="Squat", replacement="Leg Press"),
    MoveTrainingDayCommand(day="Pazartesi", target_day="Salı"),
    UNDO_LAST_CHANGE,
])
def test_every_known_mutation_requires_explicit_confirmation(command):
    decision = decide_plan_mutation_impact(command, ImpactFacts(touches_active_session=False))
    assert decision.verdict == REQUIRE_CONFIRMATION


def test_confirm_all_has_no_runtime_channel():
    import ast
    import inspect
    source = inspect.getsource(caps)
    tree = ast.parse(source)
    assigned = [node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "CONFIRM_ALL_PLAN_MUTATIONS" for t in node.targets)]
    assert len(assigned) == 1 and isinstance(assigned[0].value, ast.Constant)
    assert assigned[0].value.value is True
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    attrs = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not ({"os", "current_app", "request", "environ"} & names)
    assert not ({"environ", "getenv", "config"} & attrs)
