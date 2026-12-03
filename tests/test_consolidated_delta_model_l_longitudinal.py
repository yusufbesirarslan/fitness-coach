"""#547 c7275400046 / c7277073946 F4: Model L longitudinal retention alignment.

INACTIVE preparation. ``longitudinal.ACCEPTED`` is None in source, so every
effective control is the frozen one (60-day Model L subject ceiling, 90-day
raw ceiling, Model C's own ``retention_bounded``). The open behaviour below
uses a SYNTHETIC accepted budget (test-only numbers, never a proposal or an
approval): it shows that an accepted budget lengthens ONE subject's life
without removing the guard, joining a retired generation or resurrecting
deleted rows, and never touches Model C.
"""
import ast
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.extensions import db
from app.models import ProductAnalyticsOutbox
from app.services.product_analytics import (
    longitudinal, model_l as L, preference as P, retention, settings,
)
from tests.test_final_binding_model_l_wiring import (  # noqa: F401  (fixtures)
    NOTICE, _emit, _job, _pref, l_open,
)
from tests.test_product_analytics_v2 import owner, principal  # noqa: F401

# Phase 2 (#547 c7351386168): this suite qualifies the pre-Phase-2 machinery,
# so the Phase 2 gates are bypassed test-only (tests/conftest.py).
pytestmark = pytest.mark.usefixtures("analytics_phase1_seams")



ROOT = Path(__file__).resolve().parents[1]
SEAM = ROOT / "app/services/product_analytics/longitudinal.py"
# SYNTHETIC: chosen only to be clearly longer than 60 days; not a proposal.
SYNTHETIC = longitudinal.LongitudinalRetention(
    subject_max_age=timedelta(days=200), raw_retention_budget=timedelta(days=250),
    evidence_ref="synthetic-test-only")

@pytest.fixture(autouse=True)
def inactive_vendor_adapter(monkeypatch):
    """First-party pivot (#547 c7284587020): the ACTIVE destination is the
    AxisAI-owned store (``tests/test_first_party_analytics_phase1*.py``). This
    suite qualifies the INACTIVE PostHog adapter and its vendor-erasure
    lifecycle, so it selects that adapter explicitly (test-only)."""
    from app.services.product_analytics import settings as _destination
    monkeypatch.setattr(_destination, "DESTINATION", _destination.POSTHOG)


@pytest.fixture
def accepted(monkeypatch):
    monkeypatch.setattr(longitudinal, "ACCEPTED", SYNTHETIC)
    return SYNTHETIC


def _policy(overdue="14", rotation=None):
    config = {settings.ERASURE_OVERDUE: overdue}
    if rotation is not None:
        config[settings.SUBJECT_MAX_AGE] = rotation
    return settings.retention_policy(config)


# ── Closed in source: nothing effective changes ──────────────────────────────

def test_no_budget_is_accepted_in_source_and_there_is_no_runtime_channel():
    tree = ast.parse(SEAM.read_text("utf-8"))
    assigned = [node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "ACCEPTED" for t in node.targets)]
    assert len(assigned) == 1 and isinstance(assigned[0].value, ast.Constant)
    assert assigned[0].value.value is None
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not ({"os", "environ", "getenv", "config", "current_app", "request"} & (names | attrs))
    # No invented numerical maximum: no timedelta is constructed from a literal
    # except the zero used to refuse non-positive values.
    for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and getattr(n.func, "id", None) == "timedelta"):
        literals = [a.value for a in call.args if isinstance(a, ast.Constant)]
        literals += [k.value.value for k in call.keywords if isinstance(k.value, ast.Constant)]
        assert literals in ([0], [1]), literals      # 0 = refusal floor, days=1 = unit
    assert longitudinal.ACCEPTED is None


def test_effective_controls_are_the_frozen_ones_while_nothing_is_accepted():
    assert settings.l_subject_ceiling() == settings.L_SUBJECT_CEILING == timedelta(days=60)
    assert P.L_SUBJECT_MAX_AGE == timedelta(days=60)
    assert settings.l_raw_retention_days(_policy()) == 60 + 1 + 14 + 7
    assert longitudinal.raw_ceiling_days(L.MAX_RAW_RETENTION_DAYS) == 90
    assert settings.RAW_RETENTION_CEILING == timedelta(days=90)


def test_rotation_still_retires_at_sixty_one_days_without_acceptance(l_open, owner):
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    pref = _pref(owner.id)
    pref.subject_issued_at = datetime.utcnow() - timedelta(days=61)
    db.session.commit()
    assert retention.cleanup(_policy(rotation="400"))["l_subjects_rotated"] == 1


# ── The candidate shape refuses incoherent budgets ───────────────────────────

@pytest.mark.parametrize("kwargs", [
    {"subject_max_age": 200, "raw_retention_budget": timedelta(days=250), "evidence_ref": "x"},
    {"subject_max_age": timedelta(0), "raw_retention_budget": timedelta(days=1), "evidence_ref": "x"},
    {"subject_max_age": timedelta(days=-1), "raw_retention_budget": timedelta(days=1),
     "evidence_ref": "x"},
    {"subject_max_age": timedelta(days=250), "raw_retention_budget": timedelta(days=250),
     "evidence_ref": "x"},
    {"subject_max_age": timedelta(days=1), "raw_retention_budget": timedelta(days=2),
     "evidence_ref": " "},
    {"subject_max_age": timedelta(days=1), "raw_retention_budget": timedelta(days=2),
     "evidence_ref": None},
])
def test_candidate_budget_validation(kwargs):
    with pytest.raises(ValueError):
        longitudinal.LongitudinalRetention(**kwargs)


def test_raw_days_round_up():
    budget = longitudinal.LongitudinalRetention(
        timedelta(days=1), timedelta(days=2, seconds=1), "synthetic-test-only")
    assert budget.raw_retention_days == 3


# ── With a SYNTHETIC accepted budget: longer subject, guard kept ─────────────

def test_accepted_budget_keeps_one_subject_through_its_window(l_open, owner, accepted):
    l_open.config[settings.SUBJECT_MAX_AGE] = "400"
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    pref = _pref(owner.id)
    subject = pref.subject
    pref.subject_issued_at = datetime.utcnow() - timedelta(days=61)
    db.session.commit()
    assert retention.cleanup(_policy(rotation="400"))["l_subjects_rotated"] == 0
    _emit(owner.id, ref="plan:2")
    assert _pref(owner.id).subject == subject                     # one longitudinal subject
    pref = _pref(owner.id)
    pref.subject_issued_at = datetime.utcnow() - timedelta(days=201)
    db.session.commit()
    assert retention.cleanup(_policy(rotation="400"))["l_subjects_rotated"] == 1
    assert (_job(subject).reason, P.subject_retired(_pref(owner.id))) == ("rotated", True)
    assert ProductAnalyticsOutbox.query.count() == 0              # unsent rows purged


def test_accepted_budget_never_lengthens_past_the_configured_rotation(accepted):
    assert settings.l_raw_retention_days(_policy(rotation="90")) == 90 + 1 + 14 + 7
    assert settings.l_raw_retention_days(_policy()) == 200 + 1 + 14 + 7


def test_accepted_budget_keeps_the_raw_guard(accepted):
    assert settings.l_raw_retention_days(_policy()) == 222 <= SYNTHETIC.raw_retention_days
    # Overdue alarm too long for the budget: the composed age exceeds it -> refused.
    too_long = settings.l_raw_retention_days(_policy(overdue="60"))
    assert too_long > SYNTHETIC.raw_retention_days
    assert longitudinal.raw_ceiling_days(L.MAX_RAW_RETENTION_DAYS) == 250


def test_decide_refuses_above_the_accepted_raw_budget(l_open, owner, accepted):
    P.record_notice(owner.id, NOTICE)
    state = P.owner_state(owner.id)
    event = "axis_v2_training_plan_created"
    kwargs = dict(occurred_at=datetime.utcnow(), source="server",
                  properties={"path": "ai_direct"})
    assert L.decide(event, state, raw_retention_days=250, **kwargs) == L.ELIGIBLE
    assert L.decide(event, state, raw_retention_days=251, **kwargs) == L.RETENTION_UNBOUNDED
    assert L.decide(event, state, raw_retention_days=None, **kwargs) == L.RETENTION_UNBOUNDED


def test_objection_still_retires_a_long_lived_subject_and_lift_is_forward_only(
        l_open, owner, accepted):
    l_open.config[settings.SUBJECT_MAX_AGE] = "400"
    P.record_notice(owner.id, NOTICE)
    _emit(owner.id)
    first = _pref(owner.id).subject
    P.object_to_analytics(owner.id, expected_revision=_pref(owner.id).revision)
    pref = _pref(owner.id)
    assert (pref.subject, pref.subject_issued_at, pref.generation) == (first, None, 1)
    assert _job(first).reason == "withdrawn"
    P.clear_objection(owner.id, expected_revision=_pref(owner.id).revision)
    _emit(owner.id, ref="plan:2")
    assert _pref(owner.id).subject not in (None, first)          # fresh, never re-joined


def test_model_c_is_never_read_or_changed_by_an_accepted_budget(accepted):
    policy = _policy(rotation="80")
    assert settings.retention_bounded(policy) is (
        policy.subject_max_age + settings.CLIENT_BACKDATE + policy.erasure_overdue
        + settings.ESCALATION_MARGIN <= timedelta(days=90))
    assert settings.RAW_RETENTION_CEILING == timedelta(days=90)
    assert settings.retention_bounded(_policy(rotation="200")) is False
