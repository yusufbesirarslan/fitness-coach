"""A12 (12-22): when the AI allowance ledger meters usage
(AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED, ON in production), the legacy
weekly counters are never touched. Nutrition and Coach call
``reserve_ai_quota`` and ``refund_ai_quota`` with ``AI_PLAN_QUOTA_ENABLED``
and ``AI_CHAT_QUOTA_ENABLED`` at their default ON, and both return without a
counter read or write, so the published per-window amounts are the only
limit. Unmetered, the legacy counter still applies (pinned in
test_ai_allowances)."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import premium
from app.services.ai_allowances import execution


@pytest.mark.parametrize("counter", ["nutrition", "chat", "training"])
def test_metered_reserve_and_refund_never_touch_the_legacy_weekly_counter(app, monkeypatch,
                                                                          counter):
    monkeypatch.setattr(execution, "enabled", lambda: True)
    monkeypatch.setattr(execution, "require_ready", lambda: None)
    for name in ("reserve_ai_quota_in_transaction", "refund_ai_quota_in_transaction"):
        monkeypatch.setattr(premium, name, Mock(side_effect=AssertionError(name)))
    user = SimpleNamespace(id=7)
    with app.test_request_context():
        for _ in range(premium.FREE_WEEKLY_AI_PLANS + 3):
            assert premium.reserve_ai_quota(user, counter, premium.FREE_WEEKLY_AI_PLANS) is True
        assert premium.refund_ai_quota(user, counter) is None


def test_metered_nutrition_generation_reaches_the_quota_call_that_now_passes(app, monkeypatch):
    """The native Nutrition path keeps calling the legacy helper when its flag
    is ON; the helper itself is what yields to the ledger."""
    from app.services.nutrition_native import plan as nutrition
    import inspect
    source = inspect.getsource(nutrition._generate_authorized_proposals)
    assert 'reserve_ai_quota(user, "nutrition", FREE_WEEKLY_AI_PLANS)' in source
    assert "execution.enabled()" in inspect.getsource(premium.reserve_ai_quota)
    assert "execution.enabled()" in inspect.getsource(premium.refund_ai_quota)
