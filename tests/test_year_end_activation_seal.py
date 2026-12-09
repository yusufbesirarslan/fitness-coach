"""Seal gate for release A: no head is final while a placeholder is unbound.

FAILS BY DESIGN until WS-A binds LIVE_TARGET_REF (founder H1 host read after
watch2) and BACKUP_EXPIRY (fresh C5/C6 receipt at A). Never bind a guessed value.
"""
from datetime import datetime, timedelta

from app.services.analytics_bindings import launch
from app.services.product_analytics import settings
from tests import year_end_activation_support as activation


def test_analytics_launch_binding_is_complete_in_source():
    source = activation.SOURCE
    assert source[(launch, "LAUNCH_BINDINGS_ENABLED")] is True
    assert source[(launch, "CAPTURE_EPOCH")] == datetime(2026, 12, 9, 18, 0, 0)
    ref = source[(launch, "LIVE_TARGET_REF")]
    assert isinstance(ref, str) and len(ref) == 64 and int(ref, 16) >= 0, \
        "SEAL: bind LIVE_TARGET_REF from the founder H1 read"
    assert source[(settings, "BACKUP_EXPIRY")] == timedelta(days=14), \
        "SEAL: bind BACKUP_EXPIRY after the fresh C5/C6 receipt"
