"""Model L persistence on disposable PostgreSQL: real row locks, races, FK, DDL.

INACTIVE store (``product_analytics.preference``, migration 47742cf2ff11).
Synthetic owners only; no vendor, no capture.
Run: FITX_PG_CONCURRENCY_TEST=1 PG_TEST_DATABASE_URL=postgresql://... pytest -m pg_concurrency
"""
import importlib.util
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from flask import Flask

from app.extensions import db
from app.models import ProductAnalyticsConsent, ProductAnalyticsPreference, User
from app.services.product_analytics import consent, preference as P
from app.services.product_analytics.catalog import NOTICE_VERSION as MODEL_C_NOTICE



# Phase 2 (#547 c7351386168): this suite qualifies the pre-Phase-2 machinery,
# so the Phase 2 gates are bypassed test-only (tests/conftest.py).
pytestmark = [pytest.mark.pg_concurrency, pytest.mark.usefixtures("analytics_phase1_seams")]
if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("requires explicitly disposable PostgreSQL", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "47742cf2ff11_product_analytics_preference.py"
TABLE = "product_analytics_preference"
T0 = datetime(2027, 1, 4, 9, 0, 0)
HOLD = 0.6
WAIT = 15


@pytest.fixture
def pg_app():
    url = os.environ.get("PG_TEST_DATABASE_URL", "")
    if not url.startswith(("postgresql://", "postgresql+psycopg2://")):
        pytest.fail("explicit disposable PostgreSQL required")
    app = Flask("model-l-preference-pg")
    app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI=url,
                      SQLALCHEMY_TRACK_MODIFICATIONS=False,
                      SECRET_KEY="synthetic-model-l-pg-key",
                      SQLALCHEMY_ENGINE_OPTIONS={"pool_size": 10})
    db.init_app(app)
    with app.app_context():
        db.drop_all()
        db.create_all()
        for index in (1, 2):
            db.session.add(User(id=index, username=f"model-l-pg-{index}",
                                email=f"model-l-pg-{index}@example.invalid"))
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
        except BaseException as error:          # surfaced by join()
            box["error"] = error
        finally:
            with app.app_context():
                db.session.remove()
            box["done"].set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    box["thread"] = thread
    return box


def join(box):
    box["thread"].join(WAIT)
    assert box["done"].is_set(), "background work did not finish"
    if box["error"] is not None:
        raise box["error"]
    return box["value"]


def _hold_row_lock(app, owner, release, entered):
    with app.app_context():
        P.current(owner, lock=True)
        entered.set()
        assert release.wait(WAIT)
        db.session.rollback()


def test_a_write_waits_for_the_owner_row_lock_then_applies(pg_app):
    with pg_app.app_context():
        P.object_to_analytics(1, now=T0)
    release, entered = threading.Event(), threading.Event()
    holder = background(pg_app, _hold_row_lock, pg_app, 1, release, entered)
    assert entered.wait(WAIT)
    writer = background(pg_app, P.clear_objection, 1, now=T0 + timedelta(hours=1))
    time.sleep(HOLD)
    assert not writer["done"].is_set()                  # blocked on the real row lock
    release.set()
    join(holder)
    assert join(writer) == {"contract_version": 1, "objected": False, "revision": 2}


def test_concurrent_compare_and_set_admits_exactly_one_writer(pg_app):
    with pg_app.app_context():
        P.object_to_analytics(1, now=T0)
    release, entered = threading.Event(), threading.Event()
    holder = background(pg_app, _hold_row_lock, pg_app, 1, release, entered)
    assert entered.wait(WAIT)
    first = background(pg_app, P.clear_objection, 1, expected_revision=1,
                       now=T0 + timedelta(hours=1))
    second = background(pg_app, P.clear_objection, 1, expected_revision=1,
                        now=T0 + timedelta(hours=2))
    time.sleep(HOLD)
    release.set()
    join(holder)
    outcomes = []
    for box in (first, second):
        try:
            outcomes.append(join(box)["revision"])
        except P.PreferenceConflict as conflict:
            outcomes.append(("conflict", conflict.current_revision))
    assert sorted(outcomes, key=str) == sorted([2, ("conflict", 2)], key=str)
    with pg_app.app_context():
        assert P.current(1).revision == 2


def test_racing_first_writes_create_one_row_and_lose_nothing(pg_app):
    barrier = threading.Barrier(2)

    def first_write(action):
        barrier.wait(WAIT)
        return action(1, now=T0)

    a = background(pg_app, first_write, P.object_to_analytics)
    b = background(pg_app, first_write, P.object_to_analytics)
    results = sorted([join(a)["revision"], join(b)["revision"]])
    assert results == [1, 1]                             # second is the idempotent repeat
    with pg_app.app_context():
        assert ProductAnalyticsPreference.query.count() == 1
        assert P.current(1).objected_at == T0


def test_account_isolation_under_a_held_owner_lock(pg_app):
    release, entered = threading.Event(), threading.Event()
    with pg_app.app_context():
        P.object_to_analytics(1, now=T0)
    holder = background(pg_app, _hold_row_lock, pg_app, 1, release, entered)
    assert entered.wait(WAIT)
    other = background(pg_app, P.object_to_analytics, 2, now=T0)
    assert join(other)["revision"] == 1                  # owner 2 never waits on owner 1
    release.set()
    join(holder)
    with pg_app.app_context():
        assert P.current(1).objected_at == T0 and P.current(2).objected_at == T0


def test_real_fk_cascade_and_account_purge_erase_the_state(pg_app):
    from app.cli import _purge_user
    with pg_app.app_context():
        P.object_to_analytics(1, now=T0)
        P.object_to_analytics(2, now=T0)
        with db.engine.begin() as conn:
            conn.execute(sa.text('DELETE FROM "user" WHERE id = 2'))   # FK ON DELETE CASCADE
        db.session.remove()
        assert P.current(2) is None
        counts = _purge_user(db.session.get(User, 1))
        db.session.commit()
        assert counts.get(TABLE) == 1 and ProductAnalyticsPreference.query.count() == 0


def test_model_c_grant_and_withdrawal_are_unaffected_on_postgresql(pg_app):
    with pg_app.app_context():
        consent.grant(1, MODEL_C_NOTICE, now=T0)
        P.object_to_analytics(1, now=T0 + timedelta(minutes=1))
        assert consent.is_valid(consent.current(1), T0 + timedelta(minutes=2))
        consent.withdraw(1, now=T0 + timedelta(minutes=3))
        assert P.current(1).objected_at == T0 + timedelta(minutes=1)
        assert P.current(1).revision == 1
        assert ProductAnalyticsConsent.query.count() == 1


def _migration():
    spec = importlib.util.spec_from_file_location("model_l_preference_migration_pg", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _child():
    path = ROOT / "migrations" / "versions" / "c4f8a2d61e93_model_l_subject_lifecycle.py"
    spec = importlib.util.spec_from_file_location("model_l_subject_migration_pg", path)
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
        consent.grant(1, MODEL_C_NOTICE, now=T0)          # existing explicit grant
        consent.withdraw(2, now=T0)                       # existing explicit opt-out
        before = sorted((r.user_id, r.status, r.generation, r.subject, r.notice_version)
                        for r in ProductAnalyticsConsent.query.all())
        db.session.remove()
        with db.engine.begin() as conn:
            _run(conn, migration.upgrade)                 # create_all-first: verify only
            conn.execute(sa.text(f"DROP TABLE {TABLE}"))
            _run(conn, migration.upgrade)                 # fresh create on populated tables
            _run(conn, migration.upgrade)                 # re-runnable
            _run(conn, _child().upgrade)                  # final binding S2 child (current model)
            assert conn.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar_one() == 0
            fks = sa.inspect(conn).get_foreign_keys(TABLE)
            assert [(f["referred_table"], f["options"].get("ondelete")) for f in fks] == [
                ("user", "CASCADE")]
        after = sorted((r.user_id, r.status, r.generation, r.subject, r.notice_version)
                       for r in ProductAnalyticsConsent.query.all())
        assert after == before                            # no grant/opt-out rewritten
        with pytest.raises(sa.exc.IntegrityError):
            with db.engine.begin() as conn:
                conn.execute(sa.text(
                    f"INSERT INTO {TABLE} (user_id, notice_version, revision, updated_at) "
                    "VALUES (1, 'x', 1, now())"))         # notice without its instant
        P.object_to_analytics(2, now=T0)
        db.session.remove()
        with pytest.raises(RuntimeError, match="would lose analytics objection"):
            with db.engine.begin() as conn:
                _run(conn, migration.downgrade)
        assert P.current(2).objected_at == T0
        db.session.remove()
        with db.engine.begin() as conn:
            conn.execute(sa.text(f"DELETE FROM {TABLE}"))
            _run(conn, migration.downgrade)
            assert not sa.inspect(conn).has_table(TABLE)
            _run(conn, migration.upgrade)
        assert sorted((r.user_id, r.status, r.generation, r.subject, r.notice_version)
                      for r in ProductAnalyticsConsent.query.all()) == before
