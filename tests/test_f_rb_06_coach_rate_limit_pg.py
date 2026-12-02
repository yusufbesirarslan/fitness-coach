"""#547 F-RB-06 / O-RBF-01 on disposable PostgreSQL.

The lifecycle rig (real F01/D1 registration + grants, real allowance ledger
with ledger enforcement, real row locks, native conversations; scripted
Bedrock, no SDK/network) with the SHIPPED spend limits and turn reserve:
three three-attempt turns in one clock minute are admitted, the fourth is a
pre-dispatch 429 ``COACH_RATE_LIMITED`` with the exact rollover, its hold is
RELEASED with zero attempts and its receipt is TERMINAL; the next minute
admits a new explicit key.
"""
import math
import os
from types import SimpleNamespace

import pytest

if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("explicit disposable PostgreSQL required", allow_module_level=True)

from app.models import AiUsageReservation  # noqa: E402
from app.services import ai_spend_guard, coach_plan_tools  # noqa: E402
from tests.coach_lifecycle_support import end, use  # noqa: E402
from tests.test_ai_spend_guard import _source_default_limits  # noqa: E402
from tests.test_coach_lifecycle_context_pg import _chat, _send, rig  # noqa: E402, F401
from tests.test_f01_training_source_candidate_pg import candidate  # noqa: E402, F401

pytestmark = pytest.mark.pg_concurrency

NOW = 1_800_000_017.25
MINUTE_LEFT = math.ceil(60 - NOW % 60)
READ = coach_plan_tools.READ_PLAN_TOOL


@pytest.fixture
def shipped(rig, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ai_spend_guard, "LIMITS", _source_default_limits())
    clock = SimpleNamespace(now=NOW)
    monkeypatch.setattr(ai_spend_guard, "time", SimpleNamespace(
        time=lambda: clock.now, monotonic=lambda: 0.0))
    ai_spend_guard._reset_local_for_tests()
    rig.clock = clock
    return rig


def _three(r, chat):
    return _send(r, chat, "Pazartesi programımda ne var?",
                 use(READ), use(READ), end("Pazartesi: Bench Press 3x8-12."))


def _receipt(r, key):
    response = r.client.get("/api/v1/ai/actions/coach",
                            headers={**r.headers, "Idempotency-Key": key})
    assert response.status_code == 200, response.get_json()
    return response.get_json()["state"]


def test_three_turns_per_minute_then_pre_dispatch_429_on_real_ledger(shipped):
    r = shipped
    assert ai_spend_guard.COACH_TURN_RESERVE == 3
    chat = _chat(r)
    for n in range(1, 4):
        response, calls = _three(r, chat)
        assert response.status_code == 200, response.get_json()
        assert len(calls) == 3
    assert len(r.bedrock.calls) == 9

    response, calls = _three(r, chat)
    assert response.status_code == 429, response.get_json()
    error = response.get_json()["error"]
    assert (error["code"], error["retryable"]) == ("COACH_RATE_LIMITED", True)
    assert response.headers["Retry-After"] == str(MINUTE_LEFT)
    assert calls == [] and len(r.bedrock.calls) == 9
    refused_key = f"lcc-turn-{r.keys:04d}"
    with r.app.app_context():
        holds = AiUsageReservation.query.filter_by(user_id=r.owner, feature="coach").all()
        assert sorted(h.physical_attempts for h in holds) == [0, 3, 3, 3]
        refused = next(h for h in holds if h.physical_attempts == 0)
        assert refused.state == "RELEASED"
    assert _receipt(r, refused_key) == "TERMINAL"

    r.clock.now = NOW + MINUTE_LEFT                    # the next clock minute
    response, calls = _three(r, chat)
    assert response.status_code == 200, response.get_json()
    assert len(r.bedrock.calls) == 12
