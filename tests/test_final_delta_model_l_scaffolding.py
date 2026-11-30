"""Model L inactive scaffolding (#547 c7255836571 F5, c7258476396 F6).

Pure rule. Nothing bound; wired closed by final authority binding S5
(importer set pinned below); capture OFF, no vendor call.
"""
import ast
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

import pytest

from app.services.product_analytics import catalog, model_l as L

ROOT = Path(__file__).resolve().parents[1]
NOTICE = "test-model-l-notice"
T0 = datetime(2027, 1, 1, 12, 0)
EVENT = sorted(catalog.SERVER_EVENTS)[0]


def test_source_is_closed_and_binds_nothing():
    assert L.MODEL_L_AVAILABLE is False
    assert L.MODEL_L_EVENTS == frozenset()
    assert dict(L.ORDINARY) == {}
    assert dict(L.MODEL_L_VARIANTS) == {}
    assert L.MODEL_L_NOTICE_VERSION is None
    assert L.MAX_RAW_RETENTION_DAYS == 90
    owner = L.OwnerState(False, NOTICE, T0, False)
    assert L.decide(EVENT, owner, occurred_at=T0, source="server",
                    raw_retention_days=60) == L.CLOSED


def test_runtime_importers_are_exactly_the_closed_wiring():
    """Superseded by final authority binding S5: the rule is wired, closed.
    The exact importer set lives in tests/test_final_binding_model_l_wiring.py."""
    importers = set()
    for path in (ROOT / "app").rglob("*.py"):
        if path.name == "model_l.py" or "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [a.name for a in node.names]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(n == "model_l" or n.endswith(".model_l") for n in names):
                importers.add(path.relative_to(ROOT).as_posix())
    assert importers == {
        "app/services/product_analytics/preference.py",
        "app/services/product_analytics/emit.py",
        "app/services/product_analytics/dispatch.py",
        "app/blueprints/mobile_analytics_preference.py",
    }


def test_model_l_has_no_runtime_channel():
    tree = ast.parse((ROOT / "app/services/product_analytics/model_l.py").read_text("utf-8"))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    # #547 c7277073946 F4: ``longitudinal`` (pure, inert) is the one added seam.
    assert imported <= {"dataclasses", "datetime", "types", "catalog", "longitudinal"}
    assert not any(isinstance(node, ast.Import) for node in ast.walk(tree))
    seam = ast.parse((ROOT / "app/services/product_analytics/longitudinal.py").read_text("utf-8"))
    assert {node.module for node in ast.walk(seam) if isinstance(node, ast.ImportFrom)} == {
        "dataclasses", "datetime"}
    assert not any(isinstance(node, ast.Import) for node in ast.walk(seam))


def test_capture_stays_off_by_default(app):
    assert not app.config.get("FITX_PRODUCT_ANALYTICS_ENABLED")


@pytest.fixture
def bound(monkeypatch):
    """Synthetic binding only (never a real event/notice approval)."""
    monkeypatch.setattr(L, "MODEL_L_AVAILABLE", True)
    monkeypatch.setattr(L, "MODEL_L_EVENTS", frozenset({EVENT}))
    monkeypatch.setattr(L, "ORDINARY", MappingProxyType({EVENT: "ordinary"}))
    monkeypatch.setattr(L, "MODEL_L_VARIANTS", MappingProxyType({EVENT: frozenset({frozenset()})}))
    monkeypatch.setattr(L, "MODEL_L_NOTICE_VERSION", NOTICE)


def _decide(owner, *, event=EVENT, occurred_at=T0 + timedelta(minutes=1), source="server",
            days=60, model_c_granted=False):
    return L.decide(event, owner, occurred_at=occurred_at, source=source,
                    raw_retention_days=days, model_c_granted=model_c_granted)


OK = L.OwnerState(objected=False, notice_version=NOTICE, notice_effective_at=T0,
                  erasure_pending=False)


@pytest.mark.usefixtures("bound")
def test_the_only_eligible_case():
    assert _decide(OK) == L.ELIGIBLE


@pytest.mark.usefixtures("bound")
@pytest.mark.parametrize("model_c", [False, True])
def test_objection_overrides_every_other_grant(model_c):
    objected = L.OwnerState(True, NOTICE, T0, False)
    assert _decide(objected, model_c_granted=model_c) == L.OBJECTED


@pytest.mark.usefixtures("bound")
@pytest.mark.parametrize("owner, expected", [
    (None, L.STATE_UNKNOWN),
    (L.OwnerState(None, NOTICE, T0, False), L.STATE_UNKNOWN),
    (L.OwnerState(False, None, T0, False), L.NOTICE_NOT_EFFECTIVE),
    (L.OwnerState(False, "older-notice", T0, False), L.NOTICE_NOT_EFFECTIVE),
    (L.OwnerState(False, NOTICE, None, False), L.NOTICE_NOT_EFFECTIVE),
    (L.OwnerState(False, NOTICE, T0, True), L.ERASURE_PENDING),
    (L.OwnerState(False, NOTICE, T0, None), L.ERASURE_PENDING),
])
def test_unknown_unnoticed_or_erasing_owners_refuse(owner, expected):
    assert _decide(owner) == expected


@pytest.mark.usefixtures("bound")
def test_no_retroactive_collection():
    assert _decide(OK, occurred_at=T0 - timedelta(seconds=1)) == L.RETROACTIVE
    assert _decide(OK, occurred_at=None) == L.RETROACTIVE


@pytest.mark.usefixtures("bound")
@pytest.mark.parametrize("source", ["client", "device", None])
def test_device_side_variants_never_qualify(source):
    assert _decide(OK, source=source) == L.DEVICE_VARIANT


@pytest.mark.usefixtures("bound")
def test_only_exact_allowlisted_ordinary_server_events(monkeypatch):
    other = sorted(catalog.SERVER_EVENTS - {EVENT})[0]
    assert _decide(OK, event=other) == L.NOT_ALLOWLISTED
    client = sorted(catalog.CLIENT_EVENTS)[0]
    monkeypatch.setattr(L, "MODEL_L_EVENTS", frozenset({EVENT, client}))
    assert _decide(OK, event=client) == L.NOT_ALLOWLISTED          # not a server event
    monkeypatch.setattr(L, "ORDINARY", MappingProxyType({EVENT: "health_adjacent"}))
    assert _decide(OK) == L.NOT_ORDINARY


@pytest.mark.usefixtures("bound")
def test_only_exact_allowlisted_property_variants(monkeypatch):
    variant = frozenset({("path", "ai_direct")})
    monkeypatch.setattr(L, "MODEL_L_VARIANTS", MappingProxyType({EVENT: frozenset({variant})}))
    assert L.decide(EVENT, OK, occurred_at=T0 + timedelta(minutes=1), source="server",
                    raw_retention_days=60, properties={"path": "ai_direct"}) == L.ELIGIBLE
    for other in ({}, None, {"path": "general"}, {"path": "ai_direct", "x": "y"},
                  {"path": 1}, ["path"], "ai_direct"):
        assert L.decide(EVENT, OK, occurred_at=T0 + timedelta(minutes=1), source="server",
                        raw_retention_days=60, properties=other) == L.NOT_ALLOWLISTED


def test_source_open_is_pure_and_closed(monkeypatch):
    assert L.source_open(EVENT) is False
    monkeypatch.setattr(L, "MODEL_L_AVAILABLE", True)
    monkeypatch.setattr(L, "MODEL_L_EVENTS", frozenset({EVENT}))
    assert L.source_open(EVENT) is False                  # no approved notice -> closed
    monkeypatch.setattr(L, "MODEL_L_NOTICE_VERSION", NOTICE)
    assert L.source_open(EVENT) is True
    assert L.source_open(sorted(catalog.CLIENT_EVENTS)[0]) is False


@pytest.mark.usefixtures("bound")
@pytest.mark.parametrize("days", [0, 91, 365, None, 60.0, True])
def test_raw_retention_must_be_bounded_at_90_days(days):
    assert _decide(OK, days=days) == L.RETENTION_UNBOUNDED
