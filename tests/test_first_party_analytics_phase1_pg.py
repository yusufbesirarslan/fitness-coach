"""First-party analytics Phase 1 on disposable PostgreSQL (synthetic, capture closed in source).

Real row locks, both orders, for the atomic outbox -> store persistence
against every retirement path: objection, Model C withdrawal, account purge,
Model L rotation, plus the event-age backstop and a concurrent duplicate pass.
Also the migration on PostgreSQL and the restore quarantine. ``pg_app`` opens
Model L and a synthetic backup expiry for the test only.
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
from app.models import (ProductAnalyticsConsent, ProductAnalyticsErasure, ProductAnalyticsEvent,
                        ProductAnalyticsOutbox, ProductAnalyticsPreference, User)
from app.services.product_analytics import (FLAG, consent, dispatch, emit, model_l as L,
                                            preference as P, restore, retention, settings, store)
from app.services.product_analytics.catalog import NOTICE_VERSION



# Phase 2 (#547 c7351386168): this suite qualifies the pre-Phase-2 machinery,
# so the Phase 2 gates are bypassed test-only (tests/conftest.py).
pytestmark = [pytest.mark.pg_concurrency, pytest.mark.usefixtures("analytics_phase1_seams")]
if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("requires explicitly disposable PostgreSQL", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "d879a3276c53_product_analytics_first_party_store.py"
NOTICE = "model-l-synthetic-notice-v1"
EVENT = "axis_v2_training_plan_created"
VARIANT = {"path": "ai_direct"}
L_DAYS = 60 + 1 + 2 + 7
HOLD = 0.6
WAIT = 15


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
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", timedelta(days=7))   # synthetic only
    app = Flask("first-party-analytics-pg")
    app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI=url,
                      SQLALCHEMY_TRACK_MODIFICATIONS=False,
                      SECRET_KEY="synthetic-first-party-analytics-pg-key",
                      SQLALCHEMY_ENGINE_OPTIONS={"pool_size": 10},
                      **{FLAG: True, settings.SUBJECT_MAX_AGE: "60"})
    db.init_app(app)
    with app.app_context():
        db.drop_all()
        db.create_all()
        for index in (1, 2, 3):
            db.session.add(User(id=index, username=f"first-party-{index}",
                                email=f"first-party-{index}@example.invalid"))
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
    assert box["done"].is_set(), "background work did not finish (deadlock?)"
    if box["error"] is not None:
        raise box["error"]
    return box["value"]


class BlockingSink(store.FirstPartySink):
    """Pauses INSIDE transaction B after inserting and staging the outbox
    delete, holding every dispatch lock and the uncommitted event rows."""

    def __init__(self):
        self.delivered, self.release = threading.Event(), threading.Event()

    def deliver(self, rows, now):
        stats = super().deliver(rows, now)
        self.delivered.set()
        assert self.release.wait(WAIT)
        return stats


@pytest.fixture
def paused_erasure(monkeypatch):
    """Pauses the FIRST ``store.erase_subject`` call (inside a retirement,
    holding the owner's row lock) until released."""
    gate = {"entered": threading.Event(), "release": threading.Event(), "used": False}
    original = store.erase_subject

    def erase(subject):
        if not gate["used"]:
            gate["used"] = True
            gate["entered"].set()
            assert gate["release"].wait(WAIT)
        return original(subject)

    monkeypatch.setattr(store, "erase_subject", erase)
    return gate


def _dispatch(sink=None, seconds=1):
    return dispatch.dispatch_once(sink or store.FirstPartySink(),
                                  now=datetime.utcnow() + timedelta(seconds=seconds),
                                  l_raw_retention_days=L_DAYS)


def _events(subject=None):
    db.session.expire_all()
    query = ProductAnalyticsEvent.query
    if subject is not None:
        query = query.filter_by(subject=subject)
    return query.all()


def _l_staged(owner=1, ref="plan:1"):
    P.record_notice(owner, NOTICE)
    emit.emit_authoritative(owner, EVENT, ref, dict(VARIANT))
    return P.current(owner).subject


def _c_staged(owner=2):
    consent.grant(owner, NOTICE_VERSION)
    return consent.current(owner).subject


def _receipt(subject):
    db.session.expire_all()
    return ProductAnalyticsErasure.query.filter_by(subject=subject).one()


# ── Persistence semantics on PostgreSQL ─────────────────────────────────────


def test_atomic_persist_and_on_conflict_semantics(pg_app):
    with pg_app.app_context():
        subject = _l_staged()
        stats = _dispatch()
        assert stats["sent"] == 1 and ProductAnalyticsOutbox.query.count() == 0
        [event] = _events(subject)
        assert (event.model, event.source, event.variant) == ("l", "server", "path=ai_direct")
        pref = P.current(1)
        replay = ProductAnalyticsOutbox(
            user_id=1, generation=pref.generation, subject=subject, event_id=event.event_id,
            name=EVENT, authority="server", occurred_at=datetime.utcnow(),
            received_at=datetime.utcnow(), properties='{"path": "ai_direct"}', attempts=0,
            next_attempt_at=datetime.utcnow())
        db.session.add(replay)
        db.session.commit()
        assert _dispatch(seconds=2)["duplicate"] == 1
        assert [e.id for e in _events(subject)] == [event.id]


def test_a_fault_after_insert_rolls_back_both_tables(pg_app, monkeypatch):
    with pg_app.app_context():
        _l_staged()
        original = store.FirstPartySink.deliver

        def fail(self, rows, now):
            original(self, rows, now)
            db.session.execute(sa.text("SELECT 1/0"))          # a real PG error mid-transaction

        monkeypatch.setattr(store.FirstPartySink, "deliver", fail)
        with pytest.raises(sa.exc.DataError):
            _dispatch()
        assert _events() == [] and ProductAnalyticsOutbox.query.count() == 1


# ── Objection (Model L) ↔ persistence, both orders ──────────────────────────


def test_objection_waits_for_an_in_flight_persist_then_erases_it(pg_app):
    with pg_app.app_context():
        subject = _l_staged()
    sink = BlockingSink()
    sending = background(pg_app, _dispatch, sink)
    assert sink.delivered.wait(WAIT)
    objecting = background(pg_app, P.object_to_analytics, 1)
    time.sleep(HOLD)
    assert not objecting["done"].is_set()                     # waits on the preference lock
    sink.release.set()
    assert join(sending)["sent"] == 1
    join(objecting)
    with pg_app.app_context():
        assert _events(subject) == []
        assert (_receipt(subject).status, _receipt(subject).last_outcome) == (
            "verified", store.LOCAL_DELETED)


def test_a_persist_never_waits_for_and_never_survives_an_in_flight_objection(pg_app,
                                                                            paused_erasure):
    with pg_app.app_context():
        subject = _l_staged()
    objecting = background(pg_app, P.object_to_analytics, 1)
    assert paused_erasure["entered"].wait(WAIT)                # objection holds the lock
    started = time.monotonic()
    with pg_app.app_context():
        stats = _dispatch()
        # The objection holds the preference row AND the owner's outbox rows
        # (it is deleting them): both are skipped, never waited on.
        assert time.monotonic() - started < 2 and stats["sent"] == 0
    paused_erasure["release"].set()
    join(objecting)
    with pg_app.app_context():
        assert _dispatch(seconds=2)["sent"] == 0
        assert _events(subject) == [] and ProductAnalyticsOutbox.query.count() == 0


# ── Model C withdrawal ↔ persistence, both orders ───────────────────────────


def test_withdrawal_waits_for_an_in_flight_persist_then_erases_it(pg_app):
    with pg_app.app_context():
        subject = _c_staged()
    sink = BlockingSink()
    sending = background(pg_app, _dispatch, sink)
    assert sink.delivered.wait(WAIT)
    withdrawing = background(pg_app, consent.withdraw, 2)
    time.sleep(HOLD)
    assert not withdrawing["done"].is_set()
    sink.release.set()
    assert join(sending)["sent"] == 1
    join(withdrawing)
    with pg_app.app_context():
        assert _events(subject) == [] and _receipt(subject).status == "verified"


def test_a_persist_never_survives_an_in_flight_withdrawal(pg_app, paused_erasure):
    with pg_app.app_context():
        subject = _c_staged()
    withdrawing = background(pg_app, consent.withdraw, 2)
    assert paused_erasure["entered"].wait(WAIT)
    with pg_app.app_context():
        stats = _dispatch()
        assert stats["sent"] == 0 and stats["skipped"] >= 1
    paused_erasure["release"].set()
    join(withdrawing)
    with pg_app.app_context():
        _dispatch(seconds=2)
        assert _events(subject) == [] and _receipt(subject).status == "not_required"


# ── Account purge ↔ persistence, both orders ────────────────────────────────


def _purge(owner):
    from app.cli import _purge_user
    _purge_user(db.session.get(User, owner))
    db.session.commit()


def test_account_purge_waits_for_an_in_flight_persist_then_erases_it(pg_app):
    with pg_app.app_context():
        subject = _l_staged()
    sink = BlockingSink()
    sending = background(pg_app, _dispatch, sink)
    assert sink.delivered.wait(WAIT)
    purging = background(pg_app, _purge, 1)
    time.sleep(HOLD)
    assert not purging["done"].is_set()
    sink.release.set()
    assert join(sending)["sent"] == 1
    join(purging)
    with pg_app.app_context():
        assert _events(subject) == [] and _receipt(subject).reason == "account_deleted"
        assert db.session.get(User, 1) is None


def test_a_persist_never_survives_an_in_flight_account_purge(pg_app, paused_erasure):
    with pg_app.app_context():
        subject = _l_staged()
    purging = background(pg_app, _purge, 1)
    assert paused_erasure["entered"].wait(WAIT)
    with pg_app.app_context():
        assert _dispatch()["sent"] == 0
    paused_erasure["release"].set()
    join(purging)
    with pg_app.app_context():
        assert _dispatch(seconds=2)["sent"] == 0
        assert _events(subject) == [] and ProductAnalyticsOutbox.query.count() == 0


# ── Rotation ↔ persistence, both orders ─────────────────────────────────────


def _age_subject(owner=1, days=61):
    row = P.current(owner)
    row.subject_issued_at = datetime.utcnow() - timedelta(days=days)
    db.session.commit()


def _cleanup():
    return retention.cleanup(settings.retention_policy({settings.SUBJECT_MAX_AGE: "60"}))


def test_rotation_skips_an_owner_mid_persist_then_erases_on_the_next_pass(pg_app):
    with pg_app.app_context():
        subject = _l_staged()
        _age_subject()
    sink = BlockingSink()
    sending = background(pg_app, _dispatch, sink)
    assert sink.delivered.wait(WAIT)
    started = time.monotonic()
    with pg_app.app_context():
        assert _cleanup()["l_subjects_rotated"] == 0          # SKIP LOCKED, never waits
        assert time.monotonic() - started < 2
    sink.release.set()
    assert join(sending)["sent"] == 1
    with pg_app.app_context():
        assert _cleanup()["l_subjects_rotated"] == 1
        assert _events(subject) == [] and _receipt(subject).reason == "rotated"


def test_a_persist_never_survives_an_in_flight_rotation(pg_app, paused_erasure):
    with pg_app.app_context():
        subject = _l_staged()
        _age_subject()
    rotating = background(pg_app, _cleanup)
    assert paused_erasure["entered"].wait(WAIT)
    with pg_app.app_context():
        assert _dispatch()["sent"] == 0
    paused_erasure["release"].set()
    assert join(rotating)["l_subjects_rotated"] == 1
    with pg_app.app_context():
        stats = _dispatch(seconds=2)
        assert stats["sent"] == 0 and stats["fenced"] == 0      # rows purged at retirement
        assert _events(subject) == []


# ── Backstop ↔ persistence, both orders; concurrent duplicate pass ──────────


def _old_row(days=100):
    db.session.add(ProductAnalyticsEvent(
        subject="old-subject", event_id="old-event", model="l", generation=0, name=EVENT,
        variant="path=ai_direct", source="server",
        occurred_at=datetime.utcnow() - timedelta(days=days), persisted_at=datetime.utcnow()))
    db.session.commit()


def _expire():
    return store.expire_events(datetime.utcnow(),
                               settings.event_age_limits(settings.retention_policy({})))


def test_the_backstop_and_a_persist_never_block_each_other(pg_app):
    with pg_app.app_context():
        subject = _l_staged()
        _old_row()
    sink = BlockingSink()
    sending = background(pg_app, _dispatch, sink)
    assert sink.delivered.wait(WAIT)
    started = time.monotonic()
    with pg_app.app_context():
        assert _expire() == 1 and time.monotonic() - started < 2
    sink.release.set()
    assert join(sending)["sent"] == 1
    with pg_app.app_context():
        assert {e.subject for e in _events()} == {subject}
        _l_staged(owner=3)
        _old_row()
    engine = sa.create_engine(os.environ["PG_TEST_DATABASE_URL"])
    try:
        with engine.connect() as held:
            transaction = held.begin()
            assert held.execute(sa.text(
                "DELETE FROM product_analytics_event WHERE subject = 'old-subject'")).rowcount == 1
            with pg_app.app_context():
                started = time.monotonic()
                assert _dispatch(seconds=2)["sent"] == 1 and time.monotonic() - started < 2
            transaction.commit()
    finally:
        engine.dispose()
    with pg_app.app_context():
        assert "old-subject" not in {e.subject for e in _events()} and len(_events()) == 2


def test_the_backstop_skips_rows_an_in_flight_retirement_holds(pg_app, paused_erasure):
    """Review P3-2: an in-flight erase holds some expired rows; the backstop
    skips them (never waits), so the two can never deadlock."""
    with pg_app.app_context():
        subject = _c_staged()
        for index in range(3):
            db.session.add(ProductAnalyticsEvent(
                subject=subject, event_id=f"expired-{index}", model="c", generation=1,
                name="axis_v2_analytics_enabled", variant="", source="server",
                occurred_at=datetime.utcnow() - timedelta(days=100),
                persisted_at=datetime.utcnow()))
        _old_row()
    original = paused_erasure
    withdrawing = background(pg_app, consent.withdraw, 2)
    assert original["entered"].wait(WAIT)
    # The pause is BEFORE erase_subject's DELETE: lock the subject's rows the
    # way an in-flight erase does, from a separate connection.
    engine = sa.create_engine(os.environ["PG_TEST_DATABASE_URL"])
    try:
        with engine.connect() as held:
            transaction = held.begin()
            assert held.execute(sa.text(
                "SELECT count(*) FROM (SELECT id FROM product_analytics_event WHERE subject = "
                ":s FOR UPDATE) locked"), {"s": subject}).scalar() == 3
            with pg_app.app_context():
                started = time.monotonic()
                assert _expire() == 1 and time.monotonic() - started < 2   # skipped the 3
            transaction.rollback()
    finally:
        engine.dispose()
    original["release"].set()
    join(withdrawing)
    with pg_app.app_context():
        assert _events(subject) == [] and _receipt(subject).status == "verified"


def test_a_concurrent_duplicate_pass_never_persists_twice(pg_app):
    with pg_app.app_context():
        _l_staged()
    sink = BlockingSink()
    sending = background(pg_app, _dispatch, sink)
    assert sink.delivered.wait(WAIT)
    with pg_app.app_context():
        assert _dispatch()["sent"] == 0                         # rows locked: skipped
    sink.release.set()
    join(sending)
    with pg_app.app_context():
        assert _dispatch(seconds=2)["sent"] == 0 and len(_events()) == 1


def test_repeated_mixed_races_never_deadlock(pg_app):
    for round_ in range(5):
        with pg_app.app_context():
            P.clear_objection(1)
            P.record_notice(1, NOTICE)
            emit.emit_authoritative(1, EVENT, f"plan:r{round_}", dict(VARIANT))
            consent.grant(2, NOTICE_VERSION)
        boxes = [background(pg_app, _dispatch), background(pg_app, P.object_to_analytics, 1),
                 background(pg_app, consent.withdraw, 2), background(pg_app, _cleanup)]
        for box in boxes:
            join(box)
    with pg_app.app_context():
        live = {row.subject for row in ProductAnalyticsPreference.query.all()
                if P.subject_live(row)} | {row.subject for row in ProductAnalyticsConsent.query
                                           .all() if consent.is_valid(row)}
        assert {e.subject for e in _events()} <= live        # no retired subject kept history


# ── Restore quarantine and migration on PostgreSQL ──────────────────────────


def test_restore_quarantine_on_postgresql(pg_app):
    with pg_app.app_context():
        l_subject = _l_staged()
        c_subject = _c_staged()
        _dispatch()
        _dispatch(seconds=2)
        assert len(_events()) == 2
        pg_app.config[FLAG] = False
        stats = restore.quarantine_restored_database(confirm=restore.CONFIRMATION)
        # Each retirement already erased its subject's rows; the final DELETE
        # catches anything left (none here).
        assert stats["c_grants_withdrawn"] == 1 and stats["l_subjects_retired"] == 1
        assert _events() == [] and ProductAnalyticsOutbox.query.count() == 0
        assert _receipt(l_subject).status == _receipt(c_subject).status == "verified"
        pg_app.config[FLAG] = True
        emit.emit_authoritative(1, EVENT, "plan:after-restore", dict(VARIANT))
        assert ProductAnalyticsOutbox.query.count() == 0       # notice cleared: closed


def _migration():
    spec = importlib.util.spec_from_file_location("first_party_store_pg", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(connection, fn):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    with Operations.context(MigrationContext.configure(connection)):
        fn()


def test_migration_on_a_populated_postgresql_database(pg_app):
    migration = _migration()
    with pg_app.app_context():
        _c_staged()
        with db.engine.begin() as conn:
            conn.execute(sa.text("DROP TABLE product_analytics_event"))
            conn.execute(sa.text("DROP TABLE product_analytics_admin_access"))
            before = conn.execute(sa.text("SELECT count(*) FROM product_analytics_outbox")).scalar()
            _run(conn, migration.upgrade)                       # fresh create, no backfill
            _run(conn, migration.upgrade)                       # verify path
            for table in migration._TABLES:
                assert conn.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar() == 0
            assert conn.execute(sa.text(
                "SELECT count(*) FROM product_analytics_outbox")).scalar() == before
            checks = {name for (name,) in conn.execute(sa.text(
                "SELECT conname FROM pg_constraint WHERE conrelid = "
                "'product_analytics_event'::regclass AND contype IN ('c', 'u')"))}
            assert checks == {"uq_product_analytics_event_identity",
                              "ck_product_analytics_event_model",
                              "ck_product_analytics_event_source",
                              "ck_product_analytics_event_l_server",
                              "ck_product_analytics_event_generation"}
            assert conn.execute(sa.text(
                "SELECT data_type FROM information_schema.columns WHERE table_name = "
                "'product_analytics_event' AND column_name = 'id'")).scalar() == "bigint"
            conn.execute(sa.text(
                "INSERT INTO product_analytics_admin_access (at, admin_label, session_ref, action)"
                " VALUES (now(), 'founder', '0123456789abcdef', 'overview')"))
            with pytest.raises(RuntimeError, match="downgrade would lose"):
                _run(conn, migration.downgrade)
            conn.execute(sa.text("DELETE FROM product_analytics_admin_access"))
            _run(conn, migration.downgrade)
            _run(conn, migration.upgrade)                       # round trip
