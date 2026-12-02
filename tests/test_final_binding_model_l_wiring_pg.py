"""Final authority binding S2-S5 on disposable PostgreSQL (synthetic, closed source).

Migration ``c4f8a2d61e93`` on a populated database (zero-row baseline, no
backfill, lossy downgrade refused, round trip) and the real lock order
preference -> Model C consent -> outbox: an objection waits for an in-flight
Model L send and then queues a pending erasure; an emission waits for an
objection and then stages nothing; the account purge waits for a held
preference row. Model L stays closed in source; ``l_open`` is test-only.
Run: FITX_PG_CONCURRENCY_TEST=1 PG_TEST_DATABASE_URL=postgresql://... pytest -m pg_concurrency
"""
import importlib.util
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

import pytest
import sqlalchemy as sa
from flask import Flask

from app.extensions import db
from app.models import (ProductAnalyticsErasure, ProductAnalyticsOutbox,
                        ProductAnalyticsPreference, User)
from app.services.product_analytics import FLAG, dispatch, emit, model_l as L, preference as P
from app.services.product_analytics import settings
from app.services.product_analytics.transport import SyntheticTransport



# Phase 2 (#547 c7351386168): this suite qualifies the pre-Phase-2 machinery,
# so the Phase 2 gates are bypassed test-only (tests/conftest.py).
pytestmark = [pytest.mark.pg_concurrency, pytest.mark.usefixtures("analytics_phase1_seams")]
if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("requires explicitly disposable PostgreSQL", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "c4f8a2d61e93_model_l_subject_lifecycle.py"
TABLE = "product_analytics_preference"
NOTICE = "model-l-synthetic-notice-v1"
EVENT = "axis_v2_training_plan_created"
VARIANT = {"path": "ai_direct"}
HOLD = 0.6
WAIT = 15

@pytest.fixture(autouse=True)
def inactive_vendor_adapter(monkeypatch):
    """First-party pivot (#547 c7284587020): the ACTIVE destination is the
    AxisAI-owned store (``tests/test_first_party_analytics_phase1*.py``). This
    suite qualifies the INACTIVE PostHog adapter and its vendor-erasure
    lifecycle, so it selects that adapter explicitly (test-only)."""
    from app.services.product_analytics import settings as _destination
    monkeypatch.setattr(_destination, "DESTINATION", _destination.POSTHOG)


@pytest.fixture
def pg_app(monkeypatch):
    url = os.environ.get("PG_TEST_DATABASE_URL", "")
    if not url.startswith(("postgresql://", "postgresql+psycopg2://")):
        pytest.fail("explicit disposable PostgreSQL required")
    monkeypatch.setattr(L, "MODEL_L_AVAILABLE", True)
    monkeypatch.setattr(L, "MODEL_L_EVENTS", frozenset({EVENT}))
    monkeypatch.setattr(L, "ORDINARY", MappingProxyType({EVENT: "ordinary"}))
    monkeypatch.setattr(L, "MODEL_L_VARIANTS",
                        MappingProxyType({EVENT: frozenset({frozenset(VARIANT.items())})}))
    monkeypatch.setattr(L, "MODEL_L_NOTICE_VERSION", NOTICE)
    app = Flask("model-l-wiring-pg")
    app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI=url,
                      SQLALCHEMY_TRACK_MODIFICATIONS=False,
                      SECRET_KEY="synthetic-model-l-wiring-pg-key",
                      SQLALCHEMY_ENGINE_OPTIONS={"pool_size": 10},
                      **{FLAG: True, settings.SUBJECT_MAX_AGE: "60",
                         settings.ERASURE_OVERDUE: "14"})
    db.init_app(app)
    with app.app_context():
        db.drop_all()
        db.create_all()
        for index in (1, 2):
            db.session.add(User(id=index, username=f"model-l-wiring-{index}",
                                email=f"model-l-wiring-{index}@example.invalid"))
        db.session.commit()
    yield app
    with app.app_context():
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


def background(app, fn, *args, **kwargs):
    box = {"done": threading.Event(), "error": None, "value": None}

    def run():
        try:
            with app.app_context():
                box["value"] = fn(*args, **kwargs)
        except BaseException as error:
            box["error"] = error
        finally:
            with app.app_context():
                db.session.remove()
            box["done"].set()

    box["thread"] = threading.Thread(target=run, daemon=True)
    box["thread"].start()
    return box


def join(box):
    box["thread"].join(WAIT)
    assert box["done"].is_set(), "background work did not finish"
    if box["error"] is not None:
        raise box["error"]
    return box["value"]


def _emitted(owner=1, ref="plan:1"):
    emit.emit_authoritative(owner, EVENT, ref, dict(VARIANT))


def _hold_preference(app, owner, release, entered):
    with app.app_context():
        P.current(owner, lock=True)
        entered.set()
        assert release.wait(WAIT)
        db.session.rollback()


class BlockingTransport(SyntheticTransport):
    def __init__(self):
        super().__init__()
        self.sending, self.release = threading.Event(), threading.Event()

    def send(self, body):
        self.sending.set()
        assert self.release.wait(WAIT)
        return super().send(body)


def test_objection_waits_for_an_in_flight_l_send_then_queues_a_pending_erasure(pg_app):
    with pg_app.app_context():
        P.record_notice(1, NOTICE)
        _emitted()
        subject = P.current(1).subject
    transport = BlockingTransport()
    sender = background(pg_app, dispatch.dispatch_once, transport,
                        now=datetime.utcnow() + timedelta(seconds=1), l_raw_retention_days=82)
    assert transport.sending.wait(WAIT)                  # preference lock held across the send
    objection = background(pg_app, P.object_to_analytics, 1)
    time.sleep(HOLD)
    assert not objection["done"].is_set()                # blocked on the real preference lock
    transport.release.set()
    assert join(sender)["sent"] == 1
    join(objection)
    with pg_app.app_context():
        job = ProductAnalyticsErasure.query.filter_by(subject=subject).one()
        assert (job.reason, job.status) == ("withdrawn", "pending")   # exposure was committed
        assert ProductAnalyticsOutbox.query.count() == 0


def test_emission_waits_for_an_objection_and_then_stages_nothing(pg_app):
    with pg_app.app_context():
        P.record_notice(1, NOTICE)
    release, entered = threading.Event(), threading.Event()
    holder = background(pg_app, _hold_preference, pg_app, 1, release, entered)
    assert entered.wait(WAIT)
    emitter = background(pg_app, _emitted)
    time.sleep(HOLD)
    assert not emitter["done"].is_set()                  # emit takes the preference lock first
    release.set()
    join(holder)
    join(emitter)
    with pg_app.app_context():
        assert ProductAnalyticsOutbox.query.count() == 1
        P.object_to_analytics(1)
        _emitted(ref="plan:2")
        assert ProductAnalyticsOutbox.query.count() == 0


def test_dispatch_skips_an_owner_whose_preference_row_is_busy(pg_app):
    with pg_app.app_context():
        P.record_notice(1, NOTICE)
        _emitted()
        # Expose the subject first, so only the busy-owner rule can stop the send.
        assert dispatch.dispatch_once(SyntheticTransport(), now=datetime.utcnow()
                                      + timedelta(seconds=1), l_raw_retention_days=82)["sent"] == 1
        _emitted(ref="plan:2")
    release, entered = threading.Event(), threading.Event()
    holder = background(pg_app, _hold_preference, pg_app, 1, release, entered)
    assert entered.wait(WAIT)
    with pg_app.app_context():
        transport = SyntheticTransport()
        stats = dispatch.dispatch_once(transport, now=datetime.utcnow() + timedelta(seconds=1),
                                       l_raw_retention_days=82)
        assert stats["skipped"] == 1 and transport.sent == []      # never sent around it
        db.session.remove()
    release.set()
    join(holder)


def test_account_purge_takes_the_preference_lock_first_and_queues_erasure(pg_app):
    from app.cli import _purge_user
    with pg_app.app_context():
        P.record_notice(1, NOTICE)
        _emitted()
        subject = P.current(1).subject
    release, entered = threading.Event(), threading.Event()
    holder = background(pg_app, _hold_preference, pg_app, 1, release, entered)
    assert entered.wait(WAIT)

    def purge():
        _purge_user(db.session.get(User, 1))
        db.session.commit()
    purger = background(pg_app, purge)
    time.sleep(HOLD)
    assert not purger["done"].is_set()
    release.set()
    join(holder)
    join(purger)
    with pg_app.app_context():
        job = ProductAnalyticsErasure.query.filter_by(subject=subject).one()
        assert (job.reason, job.status) == ("account_deleted", "not_required")
        assert ProductAnalyticsPreference.query.count() == 0


def test_emission_and_account_purge_never_deadlock(pg_app):
    """Review P2-1: emit takes the owner user row FOR KEY SHARE before the
    preference row, the same order as the purge (user FOR UPDATE first)."""
    from app.cli import _purge_user

    def deadlocks():
        with db.engine.connect() as conn:
            return conn.execute(sa.text(
                "SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()"
            )).scalar_one()
    with pg_app.app_context():
        P.record_notice(1, NOTICE)
        before = deadlocks()
    release, entered = threading.Event(), threading.Event()

    def purge():
        user = db.session.query(User).filter_by(id=1).with_for_update().one()
        entered.set()
        assert release.wait(WAIT)
        _purge_user(user)
        db.session.commit()
    purger = background(pg_app, purge)
    assert entered.wait(WAIT)
    emitter = background(pg_app, _emitted)
    time.sleep(HOLD)
    assert not emitter["done"].is_set()                 # waits on the user row, holds nothing
    release.set()
    join(purger)                                        # no DeadlockDetected
    join(emitter)
    with pg_app.app_context():
        assert ProductAnalyticsOutbox.query.count() == 0
        assert ProductAnalyticsPreference.query.count() == 0
        time.sleep(2.0)                                 # backend stats flush (>= 1 s idle)
        assert deadlocks() == before                    # neither side was a deadlock victim


def _migration():
    spec = importlib.util.spec_from_file_location("model_l_subject_pg", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(connection, fn):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    with Operations.context(MigrationContext.configure(connection)):
        fn()


def _strip(conn):
    """The 47742cf2ff11 shape: drop the child's columns and index."""
    conn.execute(sa.text("DROP INDEX ix_product_analytics_preference_subject"))
    for column in ("subject", "subject_issued_at", "vendor_exposed_at", "generation"):
        conn.execute(sa.text(f"ALTER TABLE {TABLE} DROP COLUMN {column}"))


def test_migration_on_a_populated_postgresql_database(pg_app):
    migration = _migration()
    with pg_app.app_context():
        P.object_to_analytics(1)
        db.session.remove()
        with db.engine.begin() as conn:
            _run(conn, migration.upgrade)                 # create_all-first: verify only
        with db.engine.begin() as conn:
            _strip(conn)
            before = [tuple(r) for r in conn.execute(sa.text(
                f"SELECT user_id, objected_at, revision FROM {TABLE} ORDER BY user_id"))]
            _run(conn, migration.upgrade)                 # populated upgrade
            _run(conn, migration.upgrade)                 # re-runnable verify
            assert [tuple(r) for r in conn.execute(sa.text(
                f"SELECT user_id, objected_at, revision FROM {TABLE} ORDER BY user_id"))] == before
            assert [tuple(r) for r in conn.execute(sa.text(
                f"SELECT subject, subject_issued_at, vendor_exposed_at, generation FROM {TABLE}"))
            ] == [(None, None, None, 0)]                 # nothing backfilled
            conn.execute(sa.text(                         # serving revision's insert still works
                f"INSERT INTO {TABLE} (user_id, revision, updated_at) VALUES (2, 1, now())"))
        with db.engine.begin() as conn:
            conn.execute(sa.text(f"UPDATE {TABLE} SET subject = 'retired-s' WHERE user_id = 1"))
        with pytest.raises(RuntimeError, match="would lose Model L subject lifecycle"):
            with db.engine.begin() as conn:
                _run(conn, migration.downgrade)
        with db.engine.begin() as conn:
            assert conn.execute(sa.text(
                f"SELECT subject FROM {TABLE} WHERE user_id = 1")).scalar_one() == "retired-s"
            conn.execute(sa.text(f"UPDATE {TABLE} SET subject = NULL"))
            _run(conn, migration.downgrade)              # empty lifecycle state: round trip
            assert "subject" not in {c["name"] for c in sa.inspect(conn).get_columns(TABLE)}
            _run(conn, migration.upgrade)
            assert conn.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar_one() == 2


def test_zero_row_baseline_upgrade(pg_app):
    migration = _migration()
    with pg_app.app_context():
        db.session.remove()
        with db.engine.begin() as conn:
            _strip(conn)
            assert conn.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar_one() == 0
            _run(conn, migration.upgrade)
            assert conn.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar_one() == 0
            columns = {c["name"]: c for c in sa.inspect(conn).get_columns(TABLE)}
            assert columns["generation"]["nullable"] is False
            assert columns["subject"]["nullable"] is True
