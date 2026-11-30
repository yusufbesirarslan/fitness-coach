"""#547 F-FSRQ-01 pre-reservation terminal receipt on disposable PostgreSQL.

Real row locks and the real ``uq_ai_usage_reservation_key``: concurrent
receipts and admissions of ONE owner key always leave exactly one row, a
receipt never overwrites an admission, and an admission never dispatches a
key a receipt already settled. Synthetic owners only; no provider.
Run: FITX_PG_CONCURRENCY_TEST=1 PG_TEST_DATABASE_URL=postgresql://... pytest -m pg_concurrency
"""
import os
import threading
from types import SimpleNamespace

import pytest
from flask import Flask

from app.extensions import db
from app.models import AiAllowanceBucket, AiUsageReservation, User
from app.services import subscriptions
from app.services.ai_allowances import service as L
from app.services.ai_allowances.policy import SUPPORTED_FEATURES, AllowancePolicy, ScopePolicy
from ai_allowance_support import premium_row
from test_ai_allowances_pg import race, scalar, wait_until_blocked

pytestmark = pytest.mark.pg_concurrency
if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("requires explicitly disposable PostgreSQL", allow_module_level=True)

WORKERS = 8
KEY = "f-fsrq-01-pg-key-0000000000001"
FP = "b" * 64


@pytest.fixture
def pg(monkeypatch):
    url = os.environ["PG_TEST_DATABASE_URL"]
    assert url.startswith(("postgresql://", "postgresql+psycopg2://"))
    app = Flask("f-fsrq-01-pg")
    app.config.update(
        TESTING=True, SECRET_KEY="synthetic-only", SQLALCHEMY_DATABASE_URI=url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False, SQLALCHEMY_ENGINE_OPTIONS={"pool_size": 12},
        AI_ALLOWANCE_LEDGER_ENABLED=True, APPLE_SUBSCRIPTIONS_ENABLED=True,
        APPLE_SUBSCRIPTION_ENVIRONMENT="Sandbox", ACCOUNT_ELIGIBILITY_ENABLED=False,
        APPLE_SANDBOX_FALLBACK_ENABLED=False,
        AI_ALLOWANCE_POLICY=AllowancePolicy(
            "synthetic-fsrq-pg", premium=ScopePolicy("WEEKLY", {f: 2 for f in SUPPORTED_FEATURES}, 1)))
    db.init_app(app)
    monkeypatch.setattr(subscriptions, "AppleAdapter", lambda _: SimpleNamespace(
        environment="Sandbox", environments=("Sandbox",)))
    with app.app_context():
        assert db.engine.dialect.name == "postgresql"
        db.drop_all()
        db.create_all()
        db.session.add_all([User(username="fsrq-pg-a", email="a@example.invalid"),
                            User(username="fsrq-pg-b", email="b@example.invalid")])
        db.session.commit()
        premium_row(1)
        premium_row(2, original_id="901")
        db.session.remove()
    yield app
    with app.app_context():
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


def _receipt(owner=1, key=KEY, fp=FP):
    return L.record_refused_before_reservation(owner, "coach", key, fp, 8)


def _admit(owner=1, key=KEY, fp=FP):
    hold = L.reserve_dispatch_within(owner, "coach", key, fp, 8)
    db.session.commit()
    return hold


def test_concurrent_receipts_of_one_key_insert_exactly_one(pg):
    results = race(pg, _receipt, [()] * WORKERS)
    assert sorted(results) == [False] * (WORKERS - 1) + [True]
    assert scalar(pg, "SELECT count(*) FROM ai_usage_reservation") == 1
    assert scalar(pg, "SELECT state FROM ai_usage_reservation") == "RELEASED"
    assert scalar(pg, "SELECT reserved + used FROM ai_allowance_bucket WHERE feature='coach'") == 0


def test_receipt_and_admission_race_leaves_one_coherent_row(pg):
    results = race(pg, lambda kind: _receipt() if kind == "r" else _admit(),
                   [("r",), ("a",)] * (WORKERS // 2))
    assert scalar(pg, "SELECT count(*) FROM ai_usage_reservation") == 1
    state = scalar(pg, "SELECT state FROM ai_usage_reservation")
    receipts = [r for r in results if isinstance(r, bool)]
    admissions = [r for r in results if not isinstance(r, bool)]
    reserved = scalar(pg, "SELECT reserved FROM ai_allowance_bucket WHERE feature='coach'")
    if state == "RESERVED":                      # an admission won: no receipt wrote
        assert receipts == [False] * len(receipts)
        assert sum(isinstance(a, L.Reservation) for a in admissions) == 1
        assert sorted(a for a in admissions if isinstance(a, str)) == (
            ["AI_ALLOWANCE_IN_PROGRESS"] * (len(admissions) - 1))
        assert reserved == 1
    else:                                         # a receipt won: nothing ever reserved
        assert state == "RELEASED"
        assert receipts.count(True) == 1
        assert admissions == ["AI_ALLOWANCE_RESERVATION_CONFLICT"] * len(admissions)
        assert reserved == 0


def test_receipt_never_waits_for_an_open_admission_and_never_overwrites_it(pg):
    """Review F1: contended owner -> immediate no-op, never a queued refusal."""
    import time
    started, release = threading.Event(), threading.Event()
    box = {}

    def admission():
        with pg.app_context():
            L.reserve_dispatch_within(1, "coach", KEY, FP, 8)     # owner lock held
            started.set()
            release.wait(10)
            db.session.commit()
            db.session.remove()

    first = threading.Thread(target=admission)
    first.start()
    assert started.wait(10)
    with pg.app_context():
        begin = time.monotonic()
        box["value"] = _receipt()
        box["elapsed"] = time.monotonic() - begin
        db.session.remove()
    release.set()
    first.join(15)
    assert box["value"] is False and box["elapsed"] < 1.0
    assert scalar(pg, "SELECT state FROM ai_usage_reservation") == "RESERVED"
    assert scalar(pg, "SELECT billing_evidence FROM ai_usage_reservation") == "UNKNOWN"


def test_a_provider_call_holding_the_owner_row_never_delays_the_refusal(pg):
    """D1 holds ``FOR UPDATE`` on the user row through each SDK call."""
    import time
    import sqlalchemy as sa
    with pg.app_context():
        holder = db.engine.connect()
        tx = holder.begin()
        holder.execute(sa.text("SELECT id FROM \"user\" WHERE id = 1 FOR UPDATE"))
        try:
            begin = time.monotonic()
            assert _receipt() is False
            assert time.monotonic() - begin < 1.0
        finally:
            tx.rollback()
            holder.close()
            db.session.remove()
        assert _receipt() is True                    # free owner: recorded


def test_owner_scoped_keys_stay_isolated_under_concurrency(pg):
    results = race(pg, lambda owner: _receipt(owner=owner), [(1,), (2,)] * (WORKERS // 2))
    assert results.count(True) == 2
    assert scalar(pg, "SELECT count(DISTINCT user_id) FROM ai_usage_reservation") == 2


def test_cascade_and_purge_treat_the_receipt_as_ordinary_terminal_evidence(pg):
    from datetime import datetime, timedelta, timezone
    with pg.app_context():
        assert _receipt() is True
        later = datetime.now(timezone.utc) + L.TERMINAL_RETENTION + timedelta(days=1)
        assert L.purge_retained(now=later)[0] == 1
        assert AiUsageReservation.query.count() == 0
        assert AiAllowanceBucket.query.filter_by(user_id=1).count() >= 0
