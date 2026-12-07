"""First-party analytics Phase 2 on disposable PostgreSQL (synthetic; closed in source).

Real row locks for the restore fence: a close/advance waits for an in-flight
fenced dispatch and vice versa, restrictions never wait on the fence, a
journal failure never blocks a withdrawal, reports run read-only with a
statement timeout and see a committed withdrawal at once, and a restored copy
is closed until reconciled. ``pg_app`` binds a temporary external authority, a
synthetic notice digest and a synthetic backup expiry for the test only.
Run: FITX_PG_CONCURRENCY_TEST=1 PG_TEST_DATABASE_URL=postgresql://... pytest -m pg_concurrency
"""
import importlib.util
import os
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from flask import Flask
from sqlalchemy import text

from app.extensions import db
from app.models import (ProductAnalyticsConsent, ProductAnalyticsErasure, ProductAnalyticsEvent,
                        ProductAnalyticsFence, ProductAnalyticsOutbox,
                        ProductAnalyticsPreference, User)
from app.services.product_analytics import (FLAG, consent, dispatch, emit, fence, queries,
                                            preference, reporting, retention, settings, store)
from app.services.product_analytics.catalog import NOTICE_VERSION
from tests.analytics_head_support import bind_synthetic_head

pytestmark = pytest.mark.pg_concurrency
if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("requires explicitly disposable PostgreSQL", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "7c22e53a6fbc_product_analytics_restore_fence.py"
REPLY = "axis_v2_coach_reply_completed"
CONFIG = {settings.SUBJECT_MAX_AGE: "60"}
POLICY = settings.retention_policy(CONFIG)
WAIT = 15
HOLD = 0.6


@pytest.fixture
def pg_app(monkeypatch, tmp_path):
    url = os.environ.get("PG_TEST_DATABASE_URL", "")
    if not url.startswith(("postgresql://", "postgresql+psycopg2://")):
        pytest.fail("explicit disposable PostgreSQL required")
    bind_synthetic_head(monkeypatch, tmp_path / "journal.jsonl",
                        tmp_path / "witness" / "head.json")
    monkeypatch.setattr(fence, "APPROVED_NOTICE", {"version": NOTICE_VERSION, "digest": "a" * 64,
                                                   "evidence_ref": "synthetic-test-only"})
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", timedelta(days=7))
    app = Flask("first-party-analytics-phase2-pg")
    app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI=url,
                      SQLALCHEMY_TRACK_MODIFICATIONS=False,
                      SECRET_KEY="synthetic-first-party-analytics-phase2-pg-key",
                      SQLALCHEMY_ENGINE_OPTIONS={"pool_size": 10},
                      **{FLAG: False, settings.SUBJECT_MAX_AGE: "60"})
    db.init_app(app)
    with app.app_context():
        db.drop_all()
        db.create_all()
        for index in (1, 2, 3):
            db.session.add(User(id=index, username=f"phase2-{index}",
                                email=f"phase2-{index}@example.invalid"))
        db.session.commit()
        fence.reconcile(confirm="restored-database")
        fence.open_target(evidence_ref="synthetic-go", policy=POLICY)
    app.config[FLAG] = True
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
    """Pauses INSIDE dispatch transaction B (fence SHARE lock, consent and
    outbox locks held, event rows inserted but uncommitted)."""

    def __init__(self):
        self.delivered, self.release = threading.Event(), threading.Event()

    def deliver(self, rows, now):
        stats = super().deliver(rows, now)
        self.delivered.set()
        assert self.release.wait(WAIT)
        return stats


def _granted_with_event(user_id):
    consent.grant(user_id, NOTICE_VERSION)
    emit.emit_authoritative(user_id, REPLY, f"turn:{user_id}", {})
    return consent.current(user_id)


def _events():
    db.session.expire_all()
    return ProductAnalyticsEvent.query.all()


def test_migration_on_postgresql_creates_checks_and_refuses_a_lossy_downgrade(pg_app):
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext
    spec = importlib.util.spec_from_file_location("restore_fence_pg", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with pg_app.app_context():
        engine = db.engine
    with engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(text("DROP TABLE product_analytics_fence"))

        def run(operation):
            with Operations.context(MigrationContext.configure(connection)):
                operation()
        run(migration.upgrade)
        run(migration.upgrade)                                   # verify path
        checks = {c["name"] for c in sa.inspect(connection).get_check_constraints(
            "product_analytics_fence")}
        assert migration._EXPECTED_CHECKS <= checks
        connection.execute(text(
            "INSERT INTO product_analytics_fence (id, target_ref, epoch, state, watermark, "
            "reason, updated_at, mac) VALUES (1, 't', 1, 'closed', 0, 'r', now(), 'm')"))
        with pytest.raises(RuntimeError, match="downgrade would lose"):
            run(migration.downgrade)
        transaction.rollback()


def test_close_waits_for_an_in_flight_fenced_dispatch_then_wins(pg_app):
    with pg_app.app_context():
        _granted_with_event(1)
    sink = BlockingSink()
    sending = background(pg_app, dispatch.dispatch_once, sink, now=datetime.utcnow()
                         + timedelta(seconds=1))
    assert sink.delivered.wait(WAIT)
    closing = background(pg_app, fence.close, "before_restore")
    closing["done"].wait(HOLD)
    assert not closing["done"].is_set()                 # blocked on the SHARE lock
    sink.release.set()
    assert join(sending)["sent"] == 1
    join(closing)
    with pg_app.app_context():
        assert fence.status() == "closed"
        assert len(_events()) == 1
        # After the close, nothing more is persisted.
        emit.emit_authoritative(1, REPLY, "turn:after", {})
        assert ProductAnalyticsOutbox.query.count() == 0


def test_a_dispatch_after_close_persists_nothing(pg_app):
    with pg_app.app_context():
        _granted_with_event(1)
        fence.close("before_restore")
        stats = dispatch.dispatch_once(store.FirstPartySink(),
                                       now=datetime.utcnow() + timedelta(seconds=1))
        assert stats["fence"] == "closed" and _events() == []


def test_withdrawal_never_waits_on_a_fence_transition_and_is_journaled(pg_app, monkeypatch):
    with pg_app.app_context():
        _granted_with_event(1)
        consent.withdraw(2)                              # pending: advance will append
    entered, release = threading.Event(), threading.Event()
    original = fence.FileAuthority.append_checkpoint

    def slow_checkpoint(self, **kwargs):
        entered.set()
        assert release.wait(WAIT)
        return original(self, **kwargs)
    monkeypatch.setattr(fence.FileAuthority, "append_checkpoint", slow_checkpoint)
    advancing = background(pg_app, fence.advance)       # holds the fence row FOR UPDATE
    assert entered.wait(WAIT)
    withdrawing = background(pg_app, consent.withdraw, 1)
    assert join(withdrawing)["status"] == "withdrawn"   # completed while advance holds it
    release.set()
    result = join(advancing)
    assert result["advanced"] is True
    with pg_app.app_context():
        assert consent.current(1).status == "withdrawn"
        kinds = [item.kind for item in fence.authority().read().restrictions]
        assert kinds == ["withdrawn", "withdrawn"]
        assert fence.status() == "restrictions_pending"        # user 1's, after the advance
        assert fence.advance()["advanced"] is True and fence.status() == fence.OPEN


def test_a_journal_failure_during_a_transition_never_blocks_the_withdrawal(pg_app,
                                                                         monkeypatch):
    with pg_app.app_context():
        _granted_with_event(1)
        consent.withdraw(2)                              # pending: advance will append
    entered, release = threading.Event(), threading.Event()
    original = fence.FileAuthority.append_checkpoint

    def slow_checkpoint(self, **kwargs):
        entered.set()
        assert release.wait(WAIT)
        return original(self, **kwargs)

    def broken_restriction(self, *args, **kwargs):
        raise fence.AuthorityUnavailable("journal_unwritable")
    monkeypatch.setattr(fence.FileAuthority, "append_checkpoint", slow_checkpoint)
    monkeypatch.setattr(fence.FileAuthority, "append_restriction", broken_restriction)
    advancing = background(pg_app, fence.advance)
    assert entered.wait(WAIT)
    withdrawing = background(pg_app, consent.withdraw, 1)
    assert join(withdrawing)["status"] == "withdrawn"   # NOWAIT local close skipped, no wait
    release.set()
    join(advancing)
    with pg_app.app_context():
        assert consent.current(1).status == "withdrawn" and _events() == []


def test_a_journal_failure_closes_the_target_locally(pg_app, monkeypatch):
    def broken_restriction(self, *args, **kwargs):
        raise fence.AuthorityUnavailable("journal_unwritable")
    monkeypatch.setattr(fence.FileAuthority, "append_restriction", broken_restriction)
    with pg_app.app_context():
        _granted_with_event(1)
        assert consent.withdraw(1)["status"] == "withdrawn"
        db.session.expire_all()
        row = db.session.get(ProductAnalyticsFence, 1)
        assert (row.state, row.reason) == ("closed", "journal_unavailable")
        assert fence.status() == "closed"


def test_a_restored_copy_is_closed_and_reconciles_to_an_empty_history(pg_app):
    with pg_app.app_context():
        _granted_with_event(1)
        _granted_with_event(2)
        dispatch.dispatch_once(store.FirstPartySink(), now=datetime.utcnow() + timedelta(seconds=1))
        snapshot = db.session.execute(text(
            "SELECT target_ref, epoch, state, notice_digest, watermark, reason, updated_at, mac "
            "FROM product_analytics_fence WHERE id = 1")).one()
        consent.withdraw(2)
        assert fence.advance()["advanced"] is True         # live target moves on
        consent.withdraw(1)                                # lost by the restore below
        # "Restore": fence row and grant back to the snapshot.
        db.session.execute(text(
            "UPDATE product_analytics_fence SET target_ref=:t, epoch=:e, state=:s, "
            "notice_digest=:n, watermark=:w, reason=:r, updated_at=:u, mac=:m WHERE id = 1"),
            dict(zip("tesnwrum", snapshot)))
        row = consent.current(1)
        row.status, row.subject, row.grant_id = "granted", str(uuid.uuid4()), str(uuid.uuid4())
        row.notice_version, row.granted_at = NOTICE_VERSION, datetime.utcnow()
        row.expires_at = datetime.utcnow() + timedelta(days=1)
        row.subject_issued_at = datetime.utcnow()
        db.session.commit()
        assert fence.status() == "epoch_mismatch"
        emit.emit_authoritative(1, REPLY, "turn:restored", {})
        assert ProductAnalyticsOutbox.query.count() == 0
    pg_app.config[FLAG] = False
    with pg_app.app_context():
        receipt = fence.reconcile(confirm="restored-database")
        assert receipt["residual"] == {"events": 0, "outbox": 0, "granted": 0}
        assert receipt["restrictions_seen"] == 2
        assert fence.status() == "closed"                  # reconciled, not open


def test_lost_rotation_commit_replays_both_models_without_changing_authority(pg_app, monkeypatch):
    with pg_app.app_context():
        row = _granted_with_event(1)
        now = datetime.utcnow() + timedelta(seconds=1)
        dispatch.dispatch_once(store.FirstPartySink(), now=now)
        subject, grant = row.subject, row.grant_id
        issued = now - timedelta(days=61)
        row.subject_issued_at = issued
        l_subject = str(uuid.uuid4())
        db.session.add(ProductAnalyticsPreference(
            user_id=2, revision=1, updated_at=issued, generation=0,
            subject=l_subject, subject_issued_at=issued))
        db.session.add(ProductAnalyticsEvent(
            subject=l_subject, event_id=str(uuid.uuid4()), model="l", generation=0,
            name="axis_v2_training_plan_created", variant="path=ai_direct", source="server",
            occurred_at=now, persisted_at=now))
        db.session.commit()

        def fail_commit():
            raise RuntimeError("synthetic commit failure")

        with monkeypatch.context() as patch:
            patch.setattr(db.session(), "commit", fail_commit)
            with pytest.raises(RuntimeError, match="synthetic commit failure"):
                retention.cleanup(POLICY, now=now)
        assert fence.status() == "restrictions_pending"
        pending = fence.authority().read().restrictions
        assert [item.kind for item in pending] == ["l_rotated", "rotated"]
        assert {item.subject for item in pending} == {
            fence.retired_subject_ref(subject), fence.retired_subject_ref(l_subject)}
        assert fence.capture_refusal() == "restrictions_pending"

        replay = fence.advance(now=now)
        assert replay["rotations_applied"] == replay["l_rotations_applied"] == 1
        row = consent.current(1)
        assert (row.status, row.grant_id) == ("granted", grant)
        assert row.subject != subject
        pref = preference.current(2, lock=True)
        assert preference.subject_retired(pref) and pref.subject == l_subject
        assert pref.objected_at is None and pref.notice_effective_at is None
        assert preference.mint_subject(pref, now)
        assert pref.subject != l_subject
        db.session.commit()
        fresh = (row.subject, pref.subject)
        assert _events() == []

        authority = fence.authority()
        for item in pending:
            authority.append_restriction(item.kind, item.account, now, subject=item.subject)
        replay = fence.advance(now=now)
        assert replay["rotations_applied"] == replay["l_rotations_applied"] == 0
        assert fresh == (consent.current(1).subject, preference.current(2).subject)
        assert fence.status() == fence.OPEN


def test_same_target_snapshot_before_rotation_requires_replay(pg_app):
    with pg_app.app_context():
        row = _granted_with_event(1)
        now = datetime.utcnow() + timedelta(seconds=1)
        dispatch.dispatch_once(store.FirstPartySink(), now=now)
        row.subject_issued_at = now - timedelta(days=61)
        subject = row.subject
        db.session.commit()
        tables = (ProductAnalyticsConsent.__table__, ProductAnalyticsEvent.__table__)
        snapshot = [dict(db.session.execute(sa.select(table)).mappings().one())
                    for table in tables]

        assert retention.cleanup(POLICY, now=now)["subjects_rotated"] == 1
        assert _events() == []
        # Restore only the synthetic state changed by rotation. The control
        # record, connection identity and external journal stay in place.
        db.session.execute(ProductAnalyticsErasure.__table__.delete())
        for table, values in zip(tables, snapshot):
            db.session.execute(table.delete())
            db.session.execute(table.insert(), values)
        db.session.commit()

        assert fence.status() == "restrictions_pending"
        assert fence.capture_refusal() == "restrictions_pending"
        assert fence.advance(now=now)["rotations_applied"] == 1
        assert consent.current(1).subject != subject
        assert _events() == []


def test_rotation_journal_failure_holds_the_fence_and_rolls_back_retirement(pg_app, monkeypatch):
    def fail_append(self, *args, **kwargs):
        raise fence.AuthorityUnavailable("journal_unwritable")

    with pg_app.app_context():
        row = _granted_with_event(1)
        now = datetime.utcnow() + timedelta(seconds=1)
        dispatch.dispatch_once(store.FirstPartySink(), now=now)
        row.subject_issued_at = now - timedelta(days=61)
        subject = row.subject
        db.session.commit()
        with monkeypatch.context() as patch:
            patch.setattr(fence.FileAuthority, "append_restriction", fail_append)
            patch.setattr(fence.FileAuthority, "append_checkpoint", fail_append)
            with pytest.raises(fence.AuthorityUnavailable, match="journal_unwritable"):
                retention.cleanup(POLICY, now=now)
        assert fence.status() == fence.CLOSED
        assert db.session.get(ProductAnalyticsFence, 1).reason == "closed_locally"
        assert consent.current(1).subject == subject
        assert fence.advance(now=now)["advanced"] is False
        pg_app.config[FLAG] = False
        assert fence.reconcile(confirm="restored-database", now=now)["residual"] == {
            "events": 0, "outbox": 0, "granted": 0}


def test_reports_are_read_only_bounded_by_a_timeout_and_see_withdrawals(pg_app, monkeypatch):
    now = datetime.utcnow()
    plane = reporting.AccessContext("founder", "synthetic-session-token-0001", True,
                                    now - timedelta(minutes=1), now + timedelta(minutes=30))
    monkeypatch.setattr(reporting, "ACCESS_PLANE", lambda: plane)
    monkeypatch.setattr(reporting, "AUTHORIZED_PRINCIPALS", frozenset({"founder"}))
    monkeypatch.setattr(settings, "ADMIN_AUDIT_RETENTION", timedelta(days=30))
    with pg_app.app_context():
        _granted_with_event(1)
        dispatch.dispatch_once(store.FirstPartySink(), now=datetime.utcnow() + timedelta(seconds=1))
        queries._begin_read_only()
        assert db.session.execute(text("SHOW statement_timeout")).scalar() == "10s"
        assert db.session.execute(text("SHOW transaction_read_only")).scalar() == "on"
        with pytest.raises(sa.exc.DBAPIError):
            db.session.execute(text("DELETE FROM product_analytics_event"))
        db.session.rollback()
        assert len(reporting.report("journeys_list", POLICY)["journeys"]) == 1
    withdrawing = background(pg_app, consent.withdraw, 1)
    join(withdrawing)
    with pg_app.app_context():
        with pytest.raises(reporting.ReportingRefused, match="restrictions_pending"):
            reporting.report("journeys_list", POLICY)
        assert fence.advance()["advanced"] is True
        assert reporting.report("journeys_list", POLICY)["journeys"] == []
        actions = [r[0] for r in db.session.execute(text(
            "SELECT action FROM product_analytics_admin_access ORDER BY id")).all()]
        assert actions == ["session_start", "journeys_list", "session_end"] * 2   # refusal: none


def test_concurrent_advances_serialise_without_error(pg_app):
    with pg_app.app_context():
        consent.withdraw(3)
    first = background(pg_app, fence.advance)
    second = background(pg_app, fence.advance)
    results = [join(first), join(second)]
    assert sorted(result["advanced"] for result in results) == [False, True]
    with pg_app.app_context():
        assert fence.status() == fence.OPEN


def test_a_grant_waits_for_a_fence_transition_then_rechecks(pg_app, monkeypatch):
    """Review P3-2: the grant takes the control row FOR SHARE before the
    consent row, so it cannot interleave with close/reconcile/advance."""
    with pg_app.app_context():
        consent.withdraw(3)                                # pending: advance will append
    entered, release = threading.Event(), threading.Event()
    original = fence.FileAuthority.append_checkpoint

    def slow_checkpoint(self, **kwargs):
        entered.set()
        assert release.wait(WAIT)
        return original(self, **kwargs)
    monkeypatch.setattr(fence.FileAuthority, "append_checkpoint", slow_checkpoint)
    advancing = background(pg_app, fence.advance)
    assert entered.wait(WAIT)
    granting = background(pg_app, consent.grant, 1, NOTICE_VERSION)
    granting["done"].wait(HOLD)
    assert not granting["done"].is_set()                   # waits on the fence row lock
    release.set()
    join(advancing)
    assert join(granting)["status"] == "granted"
