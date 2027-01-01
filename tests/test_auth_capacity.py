"""Own places for identity-provider calls (ai_gate.identity_concurrency_slot)."""
import ast
import threading
from pathlib import Path

import pytest

from app.services import ai_gate


def _full():
    semaphore = threading.BoundedSemaphore(1)
    semaphore.acquire()
    return semaphore


@pytest.fixture
def own_places(monkeypatch):
    monkeypatch.setattr(ai_gate, "AUTH_MAX_CONCURRENCY", 2)
    monkeypatch.setattr(ai_gate, "_auth_slots", threading.BoundedSemaphore(2))


def test_by_default_sign_in_keeps_sharing_the_ai_places(monkeypatch):
    assert ai_gate.AUTH_MAX_CONCURRENCY == 0
    monkeypatch.setattr(ai_gate, "_ai_slots", _full())
    with pytest.raises(ai_gate.BlockingConcurrencyLimit):
        with ai_gate.identity_concurrency_slot(0):
            pytest.fail("must not enter")


def test_waiting_ai_requests_no_longer_refuse_a_sign_in(monkeypatch, own_places):
    monkeypatch.setattr(ai_gate, "_ai_slots", _full())
    with ai_gate.identity_concurrency_slot(0):
        assert ai_gate.capacity_snapshot()["auth_active"] == 1
    assert ai_gate.capacity_snapshot()["auth_active"] == 0


def test_a_wave_of_sign_ins_is_bounded_and_leaves_the_ai_places_alone(monkeypatch, own_places):
    seen = []
    monkeypatch.setattr(ai_gate, "_record_gate_rejection", seen.append)
    with ai_gate.identity_concurrency_slot(0), ai_gate.identity_concurrency_slot(0):
        with pytest.raises(ai_gate.BlockingConcurrencyLimit):
            with ai_gate.identity_concurrency_slot(0):
                pytest.fail("must not enter")
        with ai_gate.blocking_concurrency_slot(0):
            pass
    assert seen == ["AUTH-GATE"]


def test_a_failing_call_gives_its_place_back(own_places):
    for _ in range(3):
        with pytest.raises(RuntimeError):
            with ai_gate.identity_concurrency_slot(0):
                raise RuntimeError("provider down")
    assert ai_gate.capacity_snapshot()["auth_active"] == 0


def test_the_own_places_count_in_the_thread_reserve(app, monkeypatch, own_places):
    monkeypatch.setitem(app.config, "FITX_IS_DEV", False)
    monkeypatch.setitem(app.config, "DB_POOL_SIZE", None)
    monkeypatch.setattr(ai_gate, "WEB_THREADS", 9)      # 4 AI + 2 menu + 2 sign-in + 2 reserve = 10
    with pytest.raises(RuntimeError, match=r"auth\(2\)"):
        ai_gate.enforce_gate_invariants(app)
    monkeypatch.setattr(ai_gate, "WEB_THREADS", 10)
    ai_gate.enforce_gate_invariants(app)


def test_only_identity_modules_use_the_own_places():
    """An AI or food call here would bring the shared refusals back."""
    users = set()
    for path in Path("app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "identity_concurrency_slot":
                users.add(path.stem)
    assert users == {"account_registration", "account_recovery", "account_deletion", "mobile_auth"}
