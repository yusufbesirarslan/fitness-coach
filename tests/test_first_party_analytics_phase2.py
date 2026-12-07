"""First-party analytics Phase 2 (#547 c7351386168 F1-F4): INACTIVE source.

Exact 7-event / 10-variant ceiling, durable fail-closed restore fence,
affirmative Model C opt-in with prospective regrant, restriction journaling and
replay, retention gates, and founder-only audited reporting. Everything that
"opens" anything here is SYNTHETIC and test-only (``opened`` binds a temporary
external authority, a fake approved notice digest and a fake backup expiry).
Real row-lock races are in ``tests/test_first_party_analytics_phase2_pg.py``.
"""
import ast
import importlib.util
import json
import re
import socket
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (ProductAnalyticsAdminAccess, ProductAnalyticsConsent,
                        ProductAnalyticsErasure, ProductAnalyticsEvent, ProductAnalyticsFence,
                        ProductAnalyticsOutbox, ProductAnalyticsPreference, User)
from app.services.product_analytics import (FLAG, allowlist, catalog, consent, dispatch, emit,
                                            fence, ingress, longitudinal, model_l as L,
                                            pipeline, preference as P, queries, reporting,
                                            retention, settings, store)
from app.services.product_analytics.catalog import NOTICE_VERSION
from tests.analytics_head_support import bind_synthetic_head

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "7c22e53a6fbc_product_analytics_restore_fence.py"
SYNTHETIC_NOTICE = {"version": NOTICE_VERSION, "digest": "a" * 64,
                    "evidence_ref": "synthetic-test-only"}
SYNTHETIC_BACKUP = timedelta(days=7)
CONFIG = {settings.SUBJECT_MAX_AGE: "60"}
POLICY = settings.retention_policy(CONFIG)
REPLY = "axis_v2_coach_reply_completed"
FOUNDER = "founder"


# ── fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture
def journal(tmp_path, monkeypatch):
    path = str(tmp_path / "authority" / "journal.jsonl")
    (tmp_path / "authority").mkdir()
    bind_synthetic_head(monkeypatch, path, tmp_path / "witness" / "head.json")
    return path


@pytest.fixture
def approved(monkeypatch):
    monkeypatch.setattr(fence, "APPROVED_NOTICE", dict(SYNTHETIC_NOTICE))
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", SYNTHETIC_BACKUP)


@pytest.fixture
def opened(app, journal, approved):
    """Reconciled + opened target, flag ON (all synthetic)."""
    app.config[FLAG] = False
    fence.reconcile(confirm="restored-database")
    fence.open_target(evidence_ref="synthetic-go", policy=POLICY)
    app.config[FLAG] = True
    app.config[settings.SUBJECT_MAX_AGE] = "60"
    yield app
    app.config[FLAG] = False
    app.config.pop(settings.SUBJECT_MAX_AGE, None)


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("analytics must never open a socket")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def _pass(now=None):
    return pipeline.run_pass(config=dict(CONFIG), now=now)


def _events(subject=None):
    db.session.expire_all()
    query = ProductAnalyticsEvent.query
    if subject is not None:
        query = query.filter_by(subject=subject)
    return query.order_by(ProductAnalyticsEvent.id).all()


def _outbox():
    db.session.expire_all()
    return ProductAnalyticsOutbox.query.all()


def _consent(user_id):
    db.session.expire_all()
    return ProductAnalyticsConsent.query.filter_by(user_id=user_id).one_or_none()


def _journal_lines(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle]


def _later(seconds=1):
    return datetime.utcnow() + timedelta(seconds=seconds)


# ── 1. the exact 7 / 10 ceiling ─────────────────────────────────────────────


def test_the_server_ceiling_is_exactly_eight_events_and_eleven_variants():
    """Launch MVP FD-2b: the seven Phase 2 server events are preserved and the
    canonical ``workout_completed`` is added."""
    assert len(allowlist.CEILING) == allowlist.EVENT_COUNT == 8
    assert sum(len(v) for v in allowlist.CEILING.values()) == allowlist.VARIANT_COUNT == 11
    assert set(allowlist.CEILING) == {
        "axis_v2_onboarding_completed", "axis_v2_training_plan_proposed",
        "axis_v2_workout_completed",
        "axis_v2_training_plan_created", "axis_v2_coach_reply_completed",
        "axis_v2_coach_change_proposed", "axis_v2_coach_change_confirmed",
        "axis_v2_feature_failed"}
    for name, variants in allowlist.CEILING.items():
        assert name in catalog.SERVER_EVENTS
        for variant in variants:
            assert catalog.valid_properties(name, dict(variant), "server")
    assert dict(L.MODEL_L_VARIANTS) == {}                    # L allowlist: empty subset


@pytest.mark.parametrize("name, properties, source", [
    ("axis_v2_analytics_enabled", {}, "server"),
    ("axis_v2_workout_completed", {}, "client"),
    ("axis_v2_weekly_checkin_submitted", {}, "server"),
    ("axis_v2_coach_mutation_applied", {"domain": "training"}, "server"),
    ("axis_v2_coach_change_proposed", {"domain": "nutrition"}, "server"),
    ("axis_v2_coach_reply_completed", {}, "client"),
    ("axis_v2_screen_viewed", {"screen": "today"}, "server"),
    ("axis_v2_app_error", {"screen": "today", "feature": "coach_message",
                           "category": "offline", "app_version": "1.0.0"}, "client"),
    ("axis_v2_app_opened", {}, "client"),
    ("axis_v2_training_plan_created", {"path": "ai_direct", "extra": "x"}, "server"),
    ("axis_v2_feature_failed", {"feature": "training_plan_generation"}, "server"),
])
def test_everything_outside_the_ceiling_is_refused(name, properties, source):
    assert allowlist.permitted(name, properties, source) is False


def test_every_listed_variant_is_permitted_and_round_trips_through_storage_form():
    for name, variants in allowlist.CEILING.items():
        for variant in variants:
            properties = dict(variant)
            assert allowlist.permitted(name, properties, "server")
            assert allowlist.permitted_variant(name, store.variant_of(properties), "server")
    for bad in ("path=ai_direct;path=general", "path", "path=x", "=x"):
        assert not allowlist.permitted_variant("axis_v2_training_plan_created", bad, "server")


def test_the_candidate_notice_version_fits_every_column_that_stores_it():
    assert NOTICE_VERSION == "analytics-first-party-optin-v2"
    for column in (ProductAnalyticsConsent.__table__.c.notice_version,
                   ProductAnalyticsPreference.__table__.c.notice_version):
        assert len(NOTICE_VERSION) <= column.type.length     # PG enforces VARCHAR(40)


# ── 2. closed by default ────────────────────────────────────────────────────


def test_every_effective_constant_is_unbound_in_this_source(app):
    """Only the two approved policy values are bound (operational binding
    overlay, FD-12 packet a0e4c24c §5); every effective binding stays unset, so
    the fence is closed everywhere."""
    assert fence.EXTERNAL_AUTHORITY_PATH is None
    assert fence.APPROVED_NOTICE == {
        "version": "analytics-first-party-optin-v2",
        "digest": "612d54136f4744f642fc1da45b5b60ed2115ca30c1e332bb57a7225c9e449d14",
        "evidence_ref": "#547 c7404592187"}
    assert fence.notice_digest() == fence.APPROVED_NOTICE["digest"]
    assert reporting.ACCESS_PLANE is None and reporting.AUTHORIZED_PRINCIPALS == frozenset()
    assert queries.REPORT_DATABASE_ROLE is None
    assert settings.ADMIN_AUDIT_RETENTION == timedelta(days=59)
    assert settings.admin_audit_retention() == timedelta(days=59)
    assert settings.BACKUP_EXPIRY is None
    assert settings.DESTINATION == settings.FIRST_PARTY and longitudinal.ACCEPTED is None
    assert L.MODEL_L_AVAILABLE is False and app.config.get(FLAG) is not True
    assert fence.status() == "authority_unbound" and fence.authority() is None


def test_with_the_flag_on_and_nothing_bound_no_grant_event_or_report_can_happen(
        app, make_user, client, monkeypatch, no_network):
    from app.services import mobile_auth
    from types import SimpleNamespace
    user = make_user("p2-closed")
    app.config[FLAG] = True
    try:
        with pytest.raises(consent.GrantUnavailable, match="authority_unbound"):
            consent.grant(user.id, NOTICE_VERSION)
        assert _consent(user.id) is None

        def authenticate(raw):
            owner = db.session.get(User, user.id)
            return mobile_auth.MobilePrincipal(owner, SimpleNamespace(id=1),
                                               {"sub": owner.cognito_sub})
        monkeypatch.setattr(mobile_auth, "authenticate_access", authenticate)
        response = client.put("/api/v1/analytics/consent",
                              headers={"Authorization": "Bearer x"},
                              json={"decision": "grant", "notice_version": NOTICE_VERSION})
        assert response.status_code == 503
        assert response.get_json()["error"]["code"] == "ANALYTICS_TEMPORARILY_UNAVAILABLE"
        assert _consent(user.id) is None
        # Even a pre-existing (e.g. restored) grant captures nothing.
        db.session.add(ProductAnalyticsConsent(
            user_id=user.id, status="granted", generation=1, subject=str(uuid.uuid4()),
            grant_id=str(uuid.uuid4()), notice_version=NOTICE_VERSION,
            granted_at=datetime.utcnow(), expires_at=_later(3600),
            subject_issued_at=datetime.utcnow(), updated_at=datetime.utcnow()))
        db.session.commit()
        emit.emit_authoritative(user.id, REPLY, "turn:1", {})
        assert _outbox() == []
        stats = _pass(now=_later())
        assert stats["capture"] in ("halted_retention_unbounded", "halted_restore_fence")
        with pytest.raises(reporting.ReportingRefused, match="access_plane_unbound"):
            reporting.report("overview", POLICY)
    finally:
        app.config[FLAG] = False


def test_ingress_drops_legacy_client_events_and_admits_the_allowlist(
        app, make_user, journal, approved, opened):
    user = make_user("p2-ingress")
    consent.grant(user.id, NOTICE_VERSION)
    row = _consent(user.id)
    now = datetime.utcnow()
    body = {"schema_version": 2, "consent_grant": row.grant_id, "events": [
        {"event_id": str(uuid.uuid4()), "name": name, "occurred_at": now.isoformat() + "Z",
         "properties": props}
        for name, props in (("axis_v2_app_opened", {}), ("axis_v2_screen_viewed",
                                                         {"screen": "today"}))]}
    assert ingress.accept(user.id, json.dumps(body).encode(), now=now) == (1, 1)
    assert [(row.name, row.authority) for row in _outbox()] == [
        ("axis_v2_screen_viewed", "client")]


def test_the_cli_refuses_reports_and_reopening_with_nothing_bound(app):
    runner = app.test_cli_runner()
    result = runner.invoke(args=["analytics-report", "overview"])
    assert result.exit_code == 2 and json.loads(result.output) == {
        "refused": "access_plane_unbound"}
    result = runner.invoke(args=["product-analytics-fence", "open", "--evidence-ref", "x"])
    assert result.exit_code == 2 and json.loads(result.output) == {"refused": "retention_unbounded"}
    result = runner.invoke(args=["product-analytics-fence", "status"])
    assert result.exit_code == 0
    assert json.loads(result.output)["status"] == "authority_unbound"
    result = runner.invoke(args=["product-analytics-restore-quarantine",
                                 "--confirm", "restored-database"])
    assert result.exit_code == 0 and json.loads(result.output)["fence"] == "authority_unbound"


# ── 3. migration ─────────────────────────────────────────────────────────────


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_one_expand_only_child_of_d879a3276c53_is_the_single_head():
    from alembic.script import ScriptDirectory
    from scripts import migration_expand_contract as gate
    migration = _load(MIGRATION, "restore_fence")
    assert (migration.revision, migration.down_revision) == ("7c22e53a6fbc", "d879a3276c53")
    assert ScriptDirectory(str(ROOT / "migrations")).get_heads() == ["b4e32c7d9a61"]
    source = MIGRATION.read_text(encoding="utf-8")
    assert gate.check_source(source) == ("7c22e53a6fbc", "expand", [])
    upgrade = source[source.index("def upgrade"):source.index("def downgrade")]
    assert "INSERT" not in upgrade.upper() and "UPDATE " not in upgrade.upper()
    assert "alter_column" not in source and "add_column" not in source
    columns = {column.name for column in ProductAnalyticsFence.__table__.columns}
    assert columns == migration._EXPECTED_COLUMNS
    assert not columns & {"user_id", "subject", "email", "account", "principal"}
    assert not ProductAnalyticsFence.__table__.foreign_keys


def test_migration_creates_an_empty_table_reruns_and_refuses_a_lossy_downgrade():
    migration = _load(MIGRATION, "restore_fence_sqlite")
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        def run(operation):
            with Operations.context(MigrationContext.configure(connection)):
                operation()
        run(migration.upgrade)
        run(migration.upgrade)
        assert connection.execute(sa.text("SELECT count(*) FROM product_analytics_fence")).scalar() == 0
        connection.execute(sa.text(
            "INSERT INTO product_analytics_fence (id, target_ref, epoch, state, watermark, reason, "
            "updated_at, mac) VALUES (1, 't', 1, 'closed', 0, 'r', '2027-01-01', 'm')"))
        with pytest.raises(RuntimeError, match="downgrade would lose"):
            run(migration.downgrade)
        connection.execute(sa.text("DELETE FROM product_analytics_fence"))
        run(migration.downgrade)
        assert "product_analytics_fence" not in sa.inspect(connection).get_table_names()


def test_fence_checks_hold_in_the_database(app):
    base = dict(id=1, target_ref="t", epoch=1, state="closed", watermark=0, reason="r",
                updated_at=datetime.utcnow(), mac="m")
    for values in ({"id": 2}, {"state": "bogus"}, {"epoch": -1}, {"state": "open"}):
        db.session.add(ProductAnalyticsFence(**{**base, **values}))
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


# ── 4. the fence: open only on the reconciled live target ──────────────────


def test_reconcile_then_open_is_the_only_way_to_open(app, journal, approved):
    assert fence.status() == "no_external_checkpoint"
    with pytest.raises(fence.FenceRefused, match="not_reconciled"):
        fence.open_target(evidence_ref="go", policy=POLICY)
    app.config[FLAG] = True
    with pytest.raises(fence.FenceRefused, match="capture_enabled"):
        fence.reconcile(confirm="restored-database")
    app.config[FLAG] = False
    with pytest.raises(fence.FenceRefused, match="confirmation_missing"):
        fence.reconcile(confirm="yes")
    receipt = fence.reconcile(confirm="restored-database")
    assert receipt["state"] == "reconciled" and receipt["residual"] == {
        "events": 0, "outbox": 0, "granted": 0}
    assert fence.status() == "closed"
    with pytest.raises(fence.FenceRefused, match="evidence_missing"):
        fence.open_target(evidence_ref=" ", policy=POLICY)
    with pytest.raises(fence.FenceRefused, match="retention_unbounded"):
        fence.open_target(evidence_ref="go", policy=settings.retention_policy({}))
    fence.open_target(evidence_ref="go", policy=POLICY)
    assert fence.status() == fence.OPEN
    kinds = [(line["kind"], line.get("state")) for line in _journal_lines(journal)]
    assert kinds == [("checkpoint", "closed"), ("checkpoint", "reconciled"),
                     ("checkpoint", "open")]


def test_open_needs_both_records_reconciled(app, journal, approved):
    fence.reconcile(confirm="restored-database")
    fence._close_locally("journal_unavailable", datetime.utcnow())   # DB closed, journal not
    db.session.commit()
    assert fence._control().state == "closed"
    assert fence.authority().read().checkpoint.state == "reconciled"
    with pytest.raises(fence.FenceRefused, match="not_reconciled"):
        fence.open_target(evidence_ref="go", policy=POLICY)


def test_reconcile_refuses_when_history_is_not_empty(app, journal, make_user, monkeypatch):
    user = make_user("p2-residual")
    db.session.add(ProductAnalyticsEvent(
        subject=str(uuid.uuid4()), event_id=str(uuid.uuid4()), model="c", generation=1,
        name=REPLY, variant="", source="server", occurred_at=datetime.utcnow(),
        persisted_at=datetime.utcnow()))
    db.session.commit()
    from app.services.product_analytics import restore
    monkeypatch.setattr(restore, "quarantine_restored_database", lambda **_: {})
    with pytest.raises(fence.FenceRefused, match="history_not_empty"):
        fence.reconcile(confirm="restored-database")
    assert fence._control().state == "closed"                 # never reconciled
    assert user.id


def test_open_is_refused_without_an_approved_notice(app, journal, monkeypatch):
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", SYNTHETIC_BACKUP)
    monkeypatch.setattr(fence, "APPROVED_NOTICE", None)
    fence.reconcile(confirm="restored-database")
    with pytest.raises(fence.FenceRefused, match="notice_unapproved"):
        fence.open_target(evidence_ref="go", policy=POLICY)
    for bad in ({"version": "other", "digest": "a" * 64, "evidence_ref": "x"},
                {"version": NOTICE_VERSION, "digest": "A" * 64, "evidence_ref": "x"},
                {"version": NOTICE_VERSION, "digest": "a" * 63, "evidence_ref": "x"},
                {"version": NOTICE_VERSION, "digest": "a" * 64, "evidence_ref": ""},
                {"version": NOTICE_VERSION, "digest": "a" * 64}):
        monkeypatch.setattr(fence, "APPROVED_NOTICE", bad)
        assert fence.notice_digest() is None


def test_a_restored_copy_with_an_older_epoch_stays_closed(opened, make_user):
    snapshot = {c.name: getattr(fence._control(), c.name)
                for c in ProductAnalyticsFence.__table__.columns}
    consent.withdraw(make_user("p2-epoch").id)                   # a journaled restriction
    assert fence.status() == "restrictions_pending"
    assert _pass(now=_later())["fence_epoch_advanced"] is True   # replayed: live target moves on
    assert fence.status() == fence.OPEN
    row = fence._control()
    for key, value in snapshot.items():                           # "restore" the old row
        setattr(row, key, value)
    db.session.commit()
    assert fence.status() == "epoch_mismatch"
    assert fence.capture_refusal() == "epoch_mismatch"
    stats = _pass(now=_later(2))
    assert stats["capture"] == "halted_restore_fence" and stats["fence"] == "epoch_mismatch"
    assert fence.advance()["advanced"] is False                  # never auto-healed
    assert fence.status() == "epoch_mismatch"


def test_another_target_a_tampered_row_or_a_broken_journal_is_closed(opened, journal,
                                                                     monkeypatch):
    real = fence.target_ref()
    monkeypatch.setattr(fence, "target_ref", lambda: "0" * 64)
    assert fence.status() == "target_mismatch"
    monkeypatch.setattr(fence, "target_ref", lambda: real)
    assert fence.status() == fence.OPEN
    row = fence._control()
    row.epoch += 1                                                # hand edit, MAC not updated
    db.session.commit()
    assert fence.status() == "control_record_invalid"
    row.epoch -= 1
    db.session.commit()
    assert fence.status() == fence.OPEN
    lines = open(journal, encoding="utf-8").read().splitlines()
    tampered = json.loads(lines[-1])
    tampered["epoch"] += 1
    with open(journal, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines[:-1] + [json.dumps(tampered, sort_keys=True,
                                                         separators=(",", ":"))]) + "\n")
    assert fence.status() == "authority_unavailable"
    with open(journal, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines[:-2]) + "\n")                # truncated tail: older epoch
    assert fence.status() == "authority_unavailable"
    Path(journal).write_text("\n".join(lines) + "\n")  # isolate the missing DB record
    db.session.delete(fence._control())
    db.session.commit()
    assert fence.status() == "no_control_record"


def test_a_crash_between_the_external_append_and_the_db_write_fails_closed(opened, make_user,
                                                                          monkeypatch):
    consent.withdraw(make_user("p2-crash").id)                   # something to replay

    def boom(*_a, **_k):
        raise RuntimeError("crash after external append")
    monkeypatch.setattr(fence, "_write_control", boom)
    with pytest.raises(RuntimeError):
        fence.advance()
    assert fence.status() == "epoch_mismatch"


def test_close_closes_every_process_at_once_and_reopening_needs_a_fresh_reconcile(opened):
    fence.close("before_restore")
    assert fence.status() == "closed"
    with pytest.raises(fence.FenceRefused, match="not_reconciled"):
        fence.open_target(evidence_ref="go", policy=POLICY)


def test_changing_the_approved_notice_closes_the_fence(opened, monkeypatch):
    monkeypatch.setattr(fence, "APPROVED_NOTICE", {**SYNTHETIC_NOTICE, "digest": "b" * 64})
    assert fence.status() == "notice_mismatch"
    monkeypatch.setattr(fence, "APPROVED_NOTICE", None)
    assert fence.status() == "notice_unapproved"


# ── 5. opt-in, capture, withdrawal, regrant, replay ─────────────────────────


def test_affirmative_grant_captures_only_ceiling_events_into_the_store(opened, make_user,
                                                                      no_network):
    user = make_user("p2-capture")
    view = consent.grant(user.id, NOTICE_VERSION)
    assert view["status"] == "granted"
    assert _outbox() == []                         # analytics_enabled is outside the ceiling
    emit.emit_authoritative(user.id, REPLY, "turn:1", {})
    emit.emit_authoritative(user.id, "axis_v2_workout_completed", "workout:1", {})
    emit.emit_authoritative(user.id, "axis_v2_coach_change_proposed", "p:1",
                            {"domain": "nutrition"})
    emit.emit_authoritative(user.id, "axis_v2_training_plan_created", "plan:1",
                            {"path": "general"})
    assert {row.name for row in _outbox()} == {REPLY, "axis_v2_workout_completed",
                                               "axis_v2_training_plan_created"}
    stats = _pass(now=_later())
    assert stats["capture"] == "running" and stats["sent"] == 3
    stored = _events()
    assert {(e.name, e.variant, e.model, e.source) for e in stored} == {
        (REPLY, "", "c", "server"), ("axis_v2_workout_completed", "", "c", "server"),
        ("axis_v2_training_plan_created", "path=general", "c", "server")}


def test_dispatch_and_store_refuse_rows_outside_the_ceiling(opened, make_user):
    user = make_user("p2-fence-rows")
    consent.grant(user.id, NOTICE_VERSION)
    row = _consent(user.id)
    for name, props, authority in (("axis_v2_analytics_enabled", {}, "server"),
                                   ("axis_v2_app_opened", {}, "client")):
        db.session.add(ProductAnalyticsOutbox(
            user_id=user.id, generation=row.generation, subject=row.subject,
            event_id=str(uuid.uuid4()), name=name, authority=authority,
            occurred_at=datetime.utcnow(), received_at=datetime.utcnow(),
            properties=json.dumps(props), attempts=0, next_attempt_at=datetime.utcnow()))
    db.session.commit()
    stats = _pass(now=_later())
    assert stats["fenced"] == 2 and stats["sent"] == 0
    assert _events() == [] and _outbox() == []
    # The store refuses on its own too (defence in depth).
    item = ProductAnalyticsOutbox(user_id=user.id, generation=row.generation,
                                  subject=row.subject, event_id=str(uuid.uuid4()),
                                  name="axis_v2_analytics_enabled", authority="server",
                                  occurred_at=datetime.utcnow(), received_at=datetime.utcnow(),
                                  properties="{}", attempts=0, next_attempt_at=datetime.utcnow())
    assert store._record(item, "c") is None


def test_no_retroactive_capture_before_the_subject_was_issued(opened, make_user):
    user = make_user("p2-retro")
    consent.grant(user.id, NOTICE_VERSION)
    row = _consent(user.id)
    db.session.add(ProductAnalyticsOutbox(
        user_id=user.id, generation=row.generation, subject=row.subject,
        event_id=str(uuid.uuid4()), name=REPLY, authority="server",
        occurred_at=row.subject_issued_at - timedelta(minutes=5), received_at=datetime.utcnow(),
        properties="{}", attempts=0, next_attempt_at=datetime.utcnow()))
    db.session.commit()
    stats = _pass(now=_later())
    assert stats["fenced"] == 1 and _events() == []


def test_withdrawal_erases_journals_and_regrant_is_prospective_with_a_fresh_subject(
        opened, make_user, journal):
    user = make_user("p2-regrant")
    consent.grant(user.id, NOTICE_VERSION)
    first = _consent(user.id).subject
    emit.emit_authoritative(user.id, REPLY, "turn:1", {})
    _pass(now=_later())
    [event] = _events(first)
    old_event_id = event.event_id
    grant_id = _consent(user.id).grant_id
    consent.withdraw(user.id)
    assert _events(first) == []
    assert ProductAnalyticsErasure.query.filter_by(subject=first).one().status == "verified"
    restrictions = [line for line in _journal_lines(journal) if line["kind"] == "restriction"]
    assert [(r["type"], r["account"], r["grant"]) for r in restrictions] == [
        ("withdrawn", fence.account_ref(user.id), fence.grant_ref(grant_id))]
    assert set(restrictions[0]) == {"seq", "kind", "type", "account", "grant", "at", "prev",
                                    "mac"}
    assert len(restrictions[0]["account"]) == 64 and grant_id not in json.dumps(restrictions)
    # Until replayed, the restriction closes everything (review P1-1).
    assert fence.status() == "restrictions_pending"
    with pytest.raises(consent.GrantUnavailable, match="restrictions_pending"):
        consent.grant(user.id, NOTICE_VERSION)
    # Replay of the old subject's event never resurrects history.
    db.session.add(ProductAnalyticsOutbox(
        user_id=user.id, generation=1, subject=first, event_id=old_event_id, name=REPLY,
        authority="server", occurred_at=datetime.utcnow(), received_at=datetime.utcnow(),
        properties="{}", attempts=0, next_attempt_at=datetime.utcnow()))
    db.session.commit()
    _pass(now=_later(2))
    assert _events(first) == [] and _outbox() == []
    # Regrant: fresh subject, only future events.
    consent.grant(user.id, NOTICE_VERSION)
    second = _consent(user.id)
    assert second.subject != first and second.generation > 1
    emit.emit_authoritative(user.id, REPLY, "turn:1", {})          # same canonical ref
    _pass(now=_later(3))
    assert [e.subject for e in _events()] == [second.subject]
    assert _events()[0].event_id != old_event_id                  # unlinkable identity


def test_restrictions_still_work_while_closed_and_when_the_journal_fails(
        opened, make_user, journal, monkeypatch):
    user = make_user("p2-journal-fail")
    consent.grant(user.id, NOTICE_VERSION)
    subject = _consent(user.id).subject
    emit.emit_authoritative(user.id, REPLY, "turn:1", {})
    _pass(now=_later())

    def broken(*_a, **_k):
        raise fence.AuthorityUnavailable("journal_unwritable")
    monkeypatch.setattr(fence.FileAuthority, "append_restriction", broken)
    view = consent.withdraw(user.id)                     # never blocked
    assert view["status"] == "withdrawn" and _events(subject) == []
    assert fence._control().state == "closed" and fence._control().reason == "journal_unavailable"
    assert fence.status() == "closed"                    # cannot reopen without reconcile
    # A closed fence never blocks a restriction either.
    other = make_user("p2-closed-withdraw")
    assert consent.withdraw(other.id)["status"] == "withdrawn"


def test_account_deletion_is_journaled_and_a_resurrected_account_cannot_regrant(
        opened, make_user, journal):
    user = make_user("p2-deleted")
    consent.grant(user.id, NOTICE_VERSION)
    consent.enqueue_account_erasure(user.id)
    db.session.commit()
    assert any(line.get("type") == "account_deleted" for line in _journal_lines(journal))
    _pass(now=_later())                                           # replayed (deny-wins)
    assert fence.status() == fence.OPEN
    # The purge was rolled back / the account was restored: it stays closed.
    with pytest.raises(consent.GrantUnavailable, match="account_denied"):
        consent.grant(user.id, NOTICE_VERSION)


def test_the_cli_journals_account_deletion_through_the_real_purge(opened, make_user, journal):
    from app.cli import _purge_user
    user = make_user("p2-purge")
    consent.grant(user.id, NOTICE_VERSION)
    _purge_user(user)
    db.session.commit()
    assert [line["type"] for line in _journal_lines(journal)
            if line["kind"] == "restriction"] == ["account_deleted"]


# ── 6. restore scenario: snapshot -> later restrictions -> restore ──────────


def _snapshot(models):
    return {model: [{c.name: getattr(row, c.name) for c in model.__table__.columns}
                    for row in model.query.all()] for model in models}


def _restore(snapshot):
    for model in (ProductAnalyticsEvent, ProductAnalyticsOutbox, ProductAnalyticsErasure,
                  ProductAnalyticsConsent, ProductAnalyticsPreference, ProductAnalyticsFence):
        model.query.delete()
    db.session.commit()
    for model, rows in snapshot.items():
        for values in rows:
            db.session.add(model(**values))
    db.session.commit()


def test_restored_database_is_closed_reconciled_with_lost_restrictions_and_reopened_empty(
        opened, make_user, journal):
    tables = (ProductAnalyticsEvent, ProductAnalyticsOutbox, ProductAnalyticsErasure,
              ProductAnalyticsConsent, ProductAnalyticsPreference, ProductAnalyticsFence)
    a, b, c = make_user("p2-r-a"), make_user("p2-r-b"), make_user("p2-r-c")
    for user in (a, b, c):
        consent.grant(user.id, NOTICE_VERSION)
        emit.emit_authoritative(user.id, REPLY, "turn:1", {})
    _pass(now=_later())
    assert len(_events()) == 3
    snapshot = _snapshot(tables)                       # the backup
    old_a = _consent(a.id).subject
    consent.withdraw(a.id)                             # after the snapshot
    consent.enqueue_account_erasure(b.id)              # after the snapshot (b "deleted")
    db.session.commit()
    P.object_to_analytics(c.id)                        # Model L objection after the snapshot
    _pass(now=_later(2))                               # live target replays: epoch moves on
    _restore(snapshot)                                 # restore: a, b granted again, history back
    assert len(_events()) == 3
    # 1. closed everywhere, before any operator action
    assert fence.status() == "epoch_mismatch"
    opened.config[FLAG] = True
    emit.emit_authoritative(c.id, REPLY, "turn:2", {})
    assert _outbox() == []
    assert _pass(now=_later(3))["capture"] == "halted_restore_fence"
    with pytest.raises(consent.GrantUnavailable):
        consent.grant(c.id, NOTICE_VERSION)
    # 2. reconcile (flag OFF): empty history, every lost restriction replayed
    opened.config[FLAG] = False
    receipt = fence.reconcile(confirm="restored-database")
    assert receipt["residual"] == {"events": 0, "outbox": 0, "granted": 0}
    # Each withdrawn grant erases its subject's history synchronously first.
    assert receipt["c_grants_withdrawn"] == 3 and _events() == []
    assert receipt["deleted_accounts_objected"] == 1 and receipt["objections_applied"] == 1
    db.session.expire_all()
    assert db.session.get(ProductAnalyticsPreference, b.id).objected_at is not None
    assert db.session.get(ProductAnalyticsPreference, c.id).objected_at is not None
    assert ProductAnalyticsErasure.query.filter_by(subject=old_a).one().status in store.TERMINAL
    # 3. reopen (separate GO): empty history; only fresh grants capture
    fence.open_target(evidence_ref="synthetic-go", policy=POLICY)
    opened.config[FLAG] = True
    assert _events() == []
    with pytest.raises(consent.GrantUnavailable, match="account_denied"):
        consent.grant(b.id, NOTICE_VERSION)
    emit.emit_authoritative(a.id, REPLY, "turn:3", {})            # no grant: nothing
    assert _outbox() == []
    consent.grant(a.id, NOTICE_VERSION)
    assert _consent(a.id).subject != old_a
    emit.emit_authoritative(a.id, REPLY, "turn:3", {})
    _pass(now=_later(4))
    assert [e.subject for e in _events()] == [_consent(a.id).subject]


def test_advance_replays_a_restriction_whose_db_commit_was_lost(opened, make_user, journal):
    user = make_user("p2-lost-commit")
    consent.grant(user.id, NOTICE_VERSION)
    emit.emit_authoritative(user.id, REPLY, "turn:1", {})
    _pass(now=_later())
    # Journaled, then the withdrawal transaction never committed.
    fence.authority().append_restriction("withdrawn", fence.account_ref(user.id),
                                         datetime.utcnow() + timedelta(seconds=5))
    assert _consent(user.id).status == "granted"
    stats = _pass(now=_later(10))
    assert stats["fence_epoch_advanced"] is True
    assert _consent(user.id).status == "withdrawn" and _events() == []


def test_review_p1_an_in_place_restore_before_any_replay_is_never_open(opened, make_user):
    """Review P1-1 repro: snapshot -> withdrawal (journaled, erased) -> restore
    under the same target BEFORE any pass. The copy is closed
    (restrictions_pending); the pass replays the lost withdrawal into it."""
    tables = (ProductAnalyticsEvent, ProductAnalyticsOutbox, ProductAnalyticsErasure,
              ProductAnalyticsConsent, ProductAnalyticsPreference, ProductAnalyticsFence)
    user = make_user("p2-p1")
    consent.grant(user.id, NOTICE_VERSION)
    emit.emit_authoritative(user.id, REPLY, "turn:1", {})
    _pass(now=_later())
    snapshot = _snapshot(tables)
    consent.withdraw(user.id)
    _restore(snapshot)                                  # same target, same epoch
    assert _consent(user.id).status == "granted" and len(_events()) == 1
    assert fence.status() == "restrictions_pending"
    emit.emit_authoritative(user.id, REPLY, "turn:2", {})
    assert _outbox() == []                              # no capture for the withdrawn user
    with pytest.raises(consent.GrantUnavailable, match="restrictions_pending"):
        consent.grant(make_user("p2-p1-other").id, NOTICE_VERSION)
    stats = _pass(now=_later(2))                        # replay into the restored copy
    assert stats["fence_epoch_advanced"] is True
    assert _consent(user.id).status == "withdrawn" and _events() == []
    assert fence.status() == fence.OPEN


def test_review_p2_1_same_second_grant_and_rotation_never_hide_a_lost_withdrawal(
        opened, make_user):
    """Lost withdrawals (journaled, DB commit lost) are replayed even when:
    (a) the grant was given earlier in the SAME second (microseconds kept),
    (b) rotation moved subject_issued_at past the withdrawal, and
    (c) the same grant was renewed afterwards (keyed grant reference)."""
    early, rotated, renewed = (make_user("p2-same-second"), make_user("p2-rotated"),
                               make_user("p2-renewed"))
    now = datetime.utcnow().replace(microsecond=900_000)
    for user in (early, rotated, renewed):
        consent.grant(user.id, NOTICE_VERSION, now=now)
    at = now + timedelta(microseconds=50_000)              # same second as the grant
    journal_ = fence.authority()
    journal_.append_restriction("withdrawn", fence.account_ref(early.id), at)   # no grant ref
    journal_.append_restriction("withdrawn", fence.account_ref(rotated.id), at)
    journal_.append_restriction("withdrawn", fence.account_ref(renewed.id), at,
                                fence.grant_ref(_consent(renewed.id).grant_id))
    row = _consent(rotated.id)
    row.subject_issued_at = now + timedelta(days=1)       # rotation before the replay
    row = _consent(renewed.id)
    row.granted_at = now + timedelta(hours=1)             # renewal: same grant id, later time
    db.session.commit()
    stats = _pass(now=_later(5))
    assert stats["fence_epoch_advanced"] is True
    for user in (early, rotated, renewed):
        assert _consent(user.id).status == "withdrawn", user.username
    # A fresh grant AFTER the withdrawal is never touched by a later replay.
    consent.grant(early.id, NOTICE_VERSION)
    fence.authority().append_restriction("objected", fence.account_ref(rotated.id),
                                         datetime.utcnow())
    _pass(now=_later(10))
    assert _consent(early.id).status == "granted"


def test_rotation_requires_replay_after_restoring_the_pre_retirement_state(reporter, make_user):
    user_id = make_user("rotation-restore").id
    issued = datetime.utcnow() - timedelta(days=61)
    consent.grant(user_id, NOTICE_VERSION, now=issued)
    emit.emit_authoritative(user_id, REPLY, "turn:retiring", {})
    now = _later()
    dispatch.dispatch_once(store.FirstPartySink(), now=now)
    assert len(_events()) == 1
    original = _consent(user_id)
    subject, grant = original.subject, original.grant_id
    tables = (ProductAnalyticsEvent, ProductAnalyticsOutbox, ProductAnalyticsErasure,
              ProductAnalyticsConsent, ProductAnalyticsPreference, ProductAnalyticsFence)
    snapshot = _snapshot(tables)

    assert retention.cleanup(POLICY, now=now)["subjects_rotated"] == 1
    assert _events() == []
    _restore(snapshot)
    assert fence.status() == "restrictions_pending"
    with pytest.raises(reporting.ReportingRefused, match="fence_restrictions_pending"):
        reporting.report("journeys_list", POLICY)
    emit.emit_authoritative(user_id, REPLY, "turn:blocked", {})
    assert _outbox() == []

    assert fence.advance(now=now)["rotations_applied"] == 1
    current = _consent(user_id)
    assert (current.status, current.grant_id) == ("granted", grant)
    assert current.subject != subject and current.subject_issued_at == now
    assert _events() == []
    assert ProductAnalyticsErasure.query.filter_by(subject=subject, reason="rotated").count() == 1
    assert fence.advance(now=now)["advanced"] is False
    assert fence.status() == fence.OPEN

    _restore(snapshot)
    assert fence.status() == "epoch_mismatch"
    assert fence.advance(now=now)["advanced"] is False
    with pytest.raises(reporting.ReportingRefused, match="fence_epoch_mismatch"):
        reporting.report("journeys_list", POLICY)
    reporter.config[FLAG] = False
    receipt = fence.reconcile(confirm="restored-database", now=now)
    assert receipt["residual"] == {"events": 0, "outbox": 0, "granted": 0}
    assert fence.status() == fence.CLOSED


def test_review_p2_2_the_journal_grows_with_decisions_not_time(opened, journal):
    before = len(_journal_lines(journal))
    for index in range(5):
        assert _pass(now=_later(index + 1))["fence_epoch_advanced"] is False
    assert len(_journal_lines(journal)) == before           # no checkpoint per pass


def test_review_p2_2_the_verified_chain_is_cached_but_tampering_is_caught(opened, journal):
    authority = fence.authority()
    first = authority.read()
    cached = fence._VERIFIED[journal]
    assert cached[1].max_seq == first.max_seq
    assert authority.read() is first
    authority.append_restriction("objected", "0" * 64, datetime.utcnow())
    assert authority.read().max_seq == first.max_seq + 1
    lines = open(journal, encoding="utf-8").read().splitlines()
    edited = json.loads(lines[0])
    edited["epoch"] = 999
    lines[0] = json.dumps(edited, sort_keys=True, separators=(",", ":"))
    with open(journal, "w", encoding="utf-8") as handle:     # rewrite: new inode or size
        handle.write("\n".join(lines) + "\n")
    fence._VERIFIED.clear()                                   # a new process / full verify
    with pytest.raises(fence.AuthorityUnavailable):
        authority.read()
    with open(journal, "a", encoding="utf-8") as handle:
        handle.write('{"torn": ')
    assert fence.status() == "authority_unavailable"


def test_the_warm_journal_is_reverified_on_same_length_edit(opened, journal):
    authority = fence.authority()
    authority.read()
    path = Path(journal)
    data = path.read_bytes()
    edited = data.replace(b'"epoch":1,', b'"epoch":9,', 1)
    assert edited != data and len(edited) == len(data)
    path.write_bytes(edited)
    with pytest.raises(fence.AuthorityUnavailable, match="journal_chain_broken"):
        authority.read()


def test_review_p2_3_close_with_an_unwritable_journal_still_closes_here(opened, monkeypatch):
    def unwritable(self, **_k):
        raise fence.AuthorityUnavailable("journal_unwritable")
    monkeypatch.setattr(fence.FileAuthority, "append_checkpoint", unwritable)
    with pytest.raises(fence.FenceRefused, match="closed_locally"):
        fence.close("before_restore")
    assert fence._control().state == "closed" and fence.status() == "closed"
    result = opened.test_cli_runner().invoke(args=["product-analytics-fence", "close"])
    assert result.exit_code == 2 and "closed_locally" in result.output


def test_a_truncated_journal_below_the_watermark_is_closed(opened, journal, make_user):
    consent.withdraw(make_user("p2-trunc").id)
    _pass(now=_later())
    lines = open(journal, encoding="utf-8").read().splitlines()
    with open(journal, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines[:-1]) + "\n")
    fence._VERIFIED.clear()
    assert fence.status() == "authority_unavailable"


def test_review_p3_1_a_rotation_above_60_days_halts_capture(monkeypatch):
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", timedelta(days=7))
    assert settings.C_SUBJECT_CEILING == timedelta(days=60)
    assert settings.first_party_bounded(settings.retention_policy(
        {settings.SUBJECT_MAX_AGE: "60"})) is True
    assert settings.first_party_bounded(settings.retention_policy(
        {settings.SUBJECT_MAX_AGE: "80"})) is False            # 80 + 3 + 7 <= 90, but > 60


@pytest.mark.parametrize("config", [{}, {settings.SUBJECT_MAX_AGE: "80"}])
def test_invalid_collection_policy_does_not_extend_live_retention(opened, make_user, config):
    policy = settings.retention_policy(config)
    now = datetime.utcnow()
    user = make_user("rotation-cap")
    consent.grant(user.id, NOTICE_VERSION, now=now - timedelta(days=61))
    subject = _consent(user.id).subject
    assert not settings.first_party_bounded(policy)
    assert settings.event_age_limits(policy)["c"] == timedelta(days=63)
    assert retention.cleanup(policy, now=now)["subjects_rotated"] == 1
    assert _consent(user.id).subject != subject


# ── 7. retention gates ───────────────────────────────────────────────────────


def test_retention_boundaries_are_60_63_90_with_backup_expiry_unbound_in_source(monkeypatch):
    """Doc 08 C3/C4 (Privacy §8A/§10): 60-day subject rotation, 63-day live
    window, 90-day all-copy ceiling; a 27-day verified backup expiry fits,
    28 days does not, an unbound one never does. Source keeps None."""
    assert settings.BACKUP_EXPIRY is None                        # never bound here
    assert settings.RAW_RETENTION_CEILING == timedelta(days=90)
    assert consent.GRANT_TTL == timedelta(days=365)              # "12 months" (C5)
    policy = settings.retention_policy({settings.SUBJECT_MAX_AGE: "60"})
    assert policy.subject_max_age == timedelta(days=60)
    assert settings.event_age_limits(policy)["c"] == timedelta(days=63)
    assert settings.report_window_days(policy) == 63
    assert settings.first_party_bounded(policy) is False         # unbound in source
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", timedelta(days=27))
    assert settings.first_party_bounded(policy) is True          # 60 + 1 + 2 + 27 = 90
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", timedelta(days=28))
    assert settings.first_party_bounded(policy) is False         # 91 > 90
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", None)
    assert settings.first_party_bounded(policy) is False
    # A longer rotation never fits with the 27-day expiry; no rotation never fits.
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", timedelta(days=27))
    assert settings.first_party_bounded(
        settings.retention_policy({settings.SUBJECT_MAX_AGE: "61"})) is False
    assert settings.first_party_bounded(settings.retention_policy({})) is False


def test_open_is_refused_at_28_days_and_allowed_at_27(app, journal, monkeypatch):
    monkeypatch.setattr(fence, "APPROVED_NOTICE", dict(SYNTHETIC_NOTICE))
    policy = settings.retention_policy({settings.SUBJECT_MAX_AGE: "60"})
    fence.reconcile(confirm="restored-database")
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", timedelta(days=28))
    with pytest.raises(fence.FenceRefused, match="retention_unbounded"):
        fence.open_target(evidence_ref="synthetic-go", policy=policy)
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", timedelta(days=27))
    assert fence.open_target(evidence_ref="synthetic-go", policy=policy)["state"] == "open"



def test_a_retention_backlog_holds_new_capture(opened, make_user, monkeypatch):
    user = make_user("p2-backlog")
    consent.grant(user.id, NOTICE_VERSION)
    emit.emit_authoritative(user.id, REPLY, "turn:1", {})
    monkeypatch.setattr(store, "expire_events", lambda *a, **k: 0)   # deletion stalled
    db.session.add(ProductAnalyticsEvent(
        subject=str(uuid.uuid4()), event_id=str(uuid.uuid4()), model="c", generation=1,
        name=REPLY, variant="", source="server",
        occurred_at=datetime.utcnow() - timedelta(days=80), persisted_at=datetime.utcnow()))
    db.session.commit()
    stats = _pass(now=_later())
    assert stats["capture"] == "halted_retention_backlog" and stats["events_overdue"] == 1
    assert len(_outbox()) == 1                           # nothing new persisted


def test_the_access_audit_is_purged_only_under_a_bound_retention(app, monkeypatch):
    old = datetime.utcnow() - timedelta(days=40)
    store.record_admin_access(FOUNDER, "0" * 16, "overview", range_days=7, now=old)
    store.record_admin_access(FOUNDER, "0" * 16, "overview", range_days=7)
    db.session.commit()
    assert retention.cleanup(POLICY)["access_audit_expired"] == 0
    monkeypatch.setattr(settings, "ADMIN_AUDIT_RETENTION", timedelta(days=30))
    assert retention.cleanup(POLICY)["access_audit_expired"] == 1
    assert ProductAnalyticsAdminAccess.query.count() == 1
    for bad in (timedelta(0), timedelta(days=91), 30):
        monkeypatch.setattr(settings, "ADMIN_AUDIT_RETENTION", bad)
        assert settings.admin_audit_retention() is None


# ── 8. reporting: founder-only, audited before output, fail closed ─────────


class Plane:
    def __init__(self, principal=FOUNDER, mfa=True, minutes=30, issued_delta=-1):
        now = datetime.utcnow()
        self.context = reporting.AccessContext(
            principal=principal, session_token="synthetic-session-token-" + principal,
            mfa=mfa, issued_at=now + timedelta(minutes=issued_delta),
            expires_at=now + timedelta(minutes=issued_delta + minutes))

    def __call__(self):
        return self.context


@pytest.fixture
def reporter(opened, monkeypatch):
    monkeypatch.setattr(reporting, "ACCESS_PLANE", Plane())
    monkeypatch.setattr(reporting, "AUTHORIZED_PRINCIPALS", frozenset({FOUNDER}))
    monkeypatch.setattr(settings, "ADMIN_AUDIT_RETENTION", timedelta(days=30))
    return opened


def _populate(make_user, count=2):
    subjects = []
    for index in range(count):
        user = make_user(f"p2-report-{index}")
        consent.grant(user.id, NOTICE_VERSION)
        for ref, name, props in (("o", "axis_v2_onboarding_completed", {}),
                                 ("p", "axis_v2_training_plan_created", {"path": "general"}),
                                 ("r", REPLY, {})):
            emit.emit_authoritative(user.id, name, f"{ref}:{index}", props)
        subjects.append(_consent(user.id).subject)
    _pass(now=_later())
    return subjects


def _audit():
    db.session.expire_all()
    return [(row.admin_label, row.action, row.subject_ref is not None)
            for row in ProductAnalyticsAdminAccess.query.order_by(ProductAnalyticsAdminAccess.id)]


def test_a_founder_report_is_audited_before_output_and_minimised(reporter, make_user, caplog):
    caplog.set_level("INFO")
    subjects = _populate(make_user)
    result = reporting.report("overview", POLICY)
    assert sum(item["count"] for item in result["events"]) == 6
    assert _audit() == [(FOUNDER, "session_start", False), (FOUNDER, "overview", False),
                        (FOUNDER, "session_end", False)]
    listing = reporting.report("journeys_list", POLICY)
    handles = [item["handle"] for item in listing["journeys"]]
    assert sorted(handles) == sorted(store.subject_ref(s) for s in subjects)
    journey = reporting.report("journey_view", POLICY, handle=handles[0])
    assert [item["event"] for item in journey["events"]] == [
        "axis_v2_onboarding_completed", "axis_v2_training_plan_created", REPLY]
    assert _audit()[-2] == (FOUNDER, "journey_view", True)
    blob = json.dumps([result, listing, journey]) + caplog.text
    for subject in subjects:
        assert subject not in blob
    assert "user_id" not in blob and "@" not in blob
    for view in ("funnels", "adoption", "retention"):
        reporting.report(view, POLICY)                  # all fixed views run
    report_logs = [r.getMessage() for r in caplog.records if "event=report" in r.getMessage()]
    assert report_logs and all(handle not in line for line in report_logs for handle in handles)
    assert all(line.endswith("outcome=served reason=ok") for line in report_logs)


@pytest.mark.parametrize("change, code", [
    ({"ACCESS_PLANE": None}, "access_plane_unbound"),
    ({"ACCESS_PLANE": Plane(principal="intruder")}, "principal_not_authorized"),
    ({"ACCESS_PLANE": Plane(mfa=False)}, "mfa_missing"),
    ({"ACCESS_PLANE": Plane(minutes=61)}, "session_not_live"),
    ({"ACCESS_PLANE": Plane(issued_delta=-40, minutes=30)}, "session_not_live"),
    ({"AUTHORIZED_PRINCIPALS": frozenset()}, "principal_not_authorized"),
])
def test_report_access_fails_closed(reporter, make_user, monkeypatch, change, code):
    _populate(make_user, 1)
    for key, value in change.items():
        monkeypatch.setattr(reporting, key, value)
    with pytest.raises(reporting.ReportingRefused, match=code):
        reporting.report("overview", POLICY)
    assert _audit() == []


def test_a_raising_access_plane_is_refused(reporter, monkeypatch):
    def broken():
        raise RuntimeError("plane down")
    monkeypatch.setattr(reporting, "ACCESS_PLANE", broken)
    with pytest.raises(reporting.ReportingRefused, match="access_context_unavailable"):
        reporting.report("overview", POLICY)


def test_reports_need_an_open_fence_and_a_bound_audit_retention(reporter, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_AUDIT_RETENTION", None)
    with pytest.raises(reporting.ReportingRefused, match="audit_retention_unbound"):
        reporting.report("overview", POLICY)
    monkeypatch.setattr(settings, "ADMIN_AUDIT_RETENTION", timedelta(days=30))
    fence.close("before_restore")
    with pytest.raises(reporting.ReportingRefused, match="fence_closed"):
        reporting.report("overview", POLICY)
    assert _audit() == []


def test_an_audit_failure_refuses_without_output(reporter, make_user, monkeypatch):
    _populate(make_user, 1)

    def broken(*_a, **_k):
        raise store.AccessAuditRefused("db")
    monkeypatch.setattr(store, "record_admin_access", broken)
    ran = []
    monkeypatch.setattr(queries, "run", lambda *a, **k: ran.append(1))
    with pytest.raises(reporting.ReportingRefused, match="audit_unavailable"):
        reporting.report("overview", POLICY)
    assert ran == []                                      # nothing was read


def test_a_fence_closing_between_read_and_output_discards_the_result(reporter, make_user,
                                                                     monkeypatch):
    _populate(make_user, 1)
    real = queries.run

    def run_then_close(*args, **kwargs):
        result = real(*args, **kwargs)
        fence.close("raced")
        return result
    monkeypatch.setattr(queries, "run", run_then_close)
    with pytest.raises(reporting.ReportingRefused, match="fence_closed_before_output"):
        reporting.report("overview", POLICY)
    assert [action for _l, action, _s in _audit()] == ["session_start", "overview"]


def test_a_report_cannot_cross_a_completed_rotation_epoch(reporter, make_user, monkeypatch):
    _populate(make_user, 1)
    row = ProductAnalyticsConsent.query.one()
    row.subject_issued_at = datetime.utcnow() - timedelta(days=61)
    db.session.commit()
    run = queries.run

    def run_then_rotate(*args, **kwargs):
        result = run(*args, **kwargs)
        assert retention.cleanup(POLICY)["subjects_rotated"] == 1
        assert fence.advance()["advanced"] is True
        assert fence.status() == fence.OPEN
        return result

    monkeypatch.setattr(queries, "run", run_then_rotate)
    with pytest.raises(reporting.ReportingRefused, match="fence_closed_before_output"):
        reporting.report("journeys_list", POLICY)


def test_a_session_expiring_before_output_discards_the_result(reporter, make_user):
    _populate(make_user, 1)
    plane = reporting.ACCESS_PLANE
    times = iter([datetime.utcnow(), plane.context.expires_at + timedelta(seconds=1)])
    with pytest.raises(reporting.ReportingRefused, match="session_expired_before_output"):
        reporting.report("overview", POLICY, clock=lambda: next(times))


def test_report_inputs_are_closed(reporter, make_user):
    _populate(make_user, 1)
    today = queries.istanbul_day(datetime.utcnow())
    for kwargs, code in (
            ({"view": "export"}, "view_unknown"),
            ({"view": "journey_view"}, "handle_invalid"),
            ({"view": "overview", "handle": "0" * 16}, "handle_invalid"),
            ({"view": "journey_view", "handle": "zz"}, "handle_invalid"),
            ({"view": "journey_view", "handle": "0" * 16}, "handle_not_found"),
            ({"view": "journeys_list", "after": "not-hex"}, "cursor_invalid"),
            ({"view": "overview", "after": "0" * 16}, "cursor_invalid"),
            ({"view": "overview", "first_day": today - timedelta(days=200)},
             "range_outside_retention"),
            ({"view": "overview", "first_day": today, "last_day": today - timedelta(days=1)},
             "range_invalid"),
            ({"view": "overview", "last_day": today + timedelta(days=1)}, "range_invalid")):
        view = kwargs.pop("view")
        with pytest.raises(reporting.ReportingRefused, match=code):
            reporting.report(view, POLICY, **kwargs)


def test_reports_never_return_rows_past_the_live_window(reporter, make_user):
    _populate(make_user, 1)
    db.session.add(ProductAnalyticsEvent(
        subject=str(uuid.uuid4()), event_id=str(uuid.uuid4()), model="c", generation=1,
        name=REPLY, variant="", source="server",
        occurred_at=datetime.utcnow() - timedelta(days=70), persisted_at=datetime.utcnow()))
    db.session.commit()
    window = settings.report_window_days(POLICY)
    today = queries.istanbul_day(datetime.utcnow())
    result = reporting.report("overview", POLICY,
                              first_day=today - timedelta(days=window - 2))
    assert sum(item["count"] for item in result["events"]) == 3


def test_the_read_boundary_applies_the_age_floor_itself(app):
    old = datetime.utcnow() - timedelta(days=70)
    db.session.add(ProductAnalyticsEvent(
        subject=str(uuid.uuid4()), event_id=str(uuid.uuid4()), model="c", generation=1,
        name=REPLY, variant="", source="server", occurred_at=old,
        persisted_at=datetime.utcnow()))
    db.session.commit()
    floor = datetime.utcnow() - timedelta(days=63)
    assert queries._rows(old - timedelta(days=1), datetime.utcnow(), floor) == []


def test_a_withdrawal_is_visible_to_the_very_next_report(reporter, make_user):
    user = make_user("p2-report-withdraw")
    consent.grant(user.id, NOTICE_VERSION)
    emit.emit_authoritative(user.id, REPLY, "r:1", {})
    _pass(now=_later())
    assert len(reporting.report("journeys_list", POLICY)["journeys"]) == 1
    consent.withdraw(user.id)
    with pytest.raises(reporting.ReportingRefused, match="restrictions_pending"):
        reporting.report("journeys_list", POLICY)                 # closed until replayed
    _pass(now=_later(2))
    assert reporting.report("journeys_list", POLICY)["journeys"] == []


def test_journeys_page_by_keyset_and_journeys_are_bounded(reporter, make_user, monkeypatch):
    monkeypatch.setattr(queries, "PAGE_SIZE", 2)
    monkeypatch.setattr(queries, "JOURNEY_MAX_EVENTS", 2)
    _populate(make_user, 3)
    first = reporting.report("journeys_list", POLICY)
    assert len(first["journeys"]) == 2 and first["next_after"] is not None
    second = reporting.report("journeys_list", POLICY, after=first["next_after"])
    assert len(second["journeys"]) == 1 and second["next_after"] is None
    handle = first["journeys"][0]["handle"]
    journey = reporting.report("journey_view", POLICY, handle=handle)
    assert len(journey["events"]) == 2 and journey["truncated"] is True


def test_immature_cohorts_are_blank_and_ratios_carry_both_terms(reporter, make_user):
    _populate(make_user, 2)
    funnels = reporting.report("funnels", POLICY)
    assert all(value is None for value in funnels["onboarding_to_plan_7d"].values())
    adoption = reporting.report("adoption", POLICY)["coach_adoption_7d"]
    assert all(value is None for value in adoption.values())
    retention_view = reporting.report("retention", POLICY)["retention"]
    assert all(cell is None for day in retention_view.values() for cell in day.values())


def test_mature_cohort_ratios(reporter, make_user):
    user = make_user("p2-mature")
    consent.grant(user.id, NOTICE_VERSION)
    row = _consent(user.id)
    base = datetime.utcnow() - timedelta(days=20)
    row.subject_issued_at = base - timedelta(days=1)
    db.session.commit()
    for offset, name, variant in ((0, "axis_v2_onboarding_completed", ""),
                                  (1, "axis_v2_training_plan_created", "path=general"),
                                  (1, REPLY, ""), (7, REPLY, "")):
        db.session.add(ProductAnalyticsEvent(
            subject=row.subject, event_id=str(uuid.uuid4()), model="c", generation=1,
            name=name, variant=variant, source="server",
            occurred_at=base + timedelta(days=offset), persisted_at=datetime.utcnow()))
    db.session.commit()
    funnels = reporting.report("funnels", POLICY)["onboarding_to_plan_7d"]
    [cohort] = funnels.values()
    assert cohort["any"] == {"numerator": 1, "denominator": 1}
    assert cohort["path=general"] == {"numerator": 1, "denominator": 1}
    [adoption] = reporting.report("adoption", POLICY)["coach_adoption_7d"].values()
    assert adoption == {"numerator": 1, "denominator": 1}
    [cells] = reporting.report("retention", POLICY)["retention"].values()
    assert cells["d1"] == {"numerator": 1, "denominator": 1}
    assert cells["d7"] == {"numerator": 1, "denominator": 1}
    assert cells["d30"] is None                                    # immature


# ── 9. isolation gates ──────────────────────────────────────────────────────


def _ast(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


def _imports(path):
    tree = _ast(path)
    names = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    names |= {a.name for node in ast.walk(tree) if isinstance(node, ast.Import)
              for a in node.names}
    return names


def test_phase2_modules_have_no_network_vendor_or_request_channel():
    banned = {"requests", "urllib", "urllib3", "http", "httpx", "socket", "boto3", "botocore",
              "posthog", "app.services.product_analytics.posthog_transport", "os.environ"}
    for path in ("allowlist", "fence", "queries", "reporting"):
        imported = _imports(f"app/services/product_analytics/{path}.py")
        assert not {name for name in imported if name and name.split(".")[0] in
                    {b.split(".")[0] for b in banned if "." not in b}}
        assert "app.services.product_analytics.posthog_transport" not in imported
        source = (ROOT / f"app/services/product_analytics/{path}.py").read_text()
        assert "request." not in source and "os.environ" not in source
        assert "posthog_transport" not in source


def test_only_reporting_reads_the_store_and_no_route_reaches_it():
    for path in (ROOT / "app").rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        imported = _imports(rel)
        text = path.read_text(encoding="utf-8")
        if rel not in ("app/services/product_analytics/reporting.py",):
            assert "product_analytics.queries" not in imported and \
                "from app.services.product_analytics import queries" not in text or \
                rel == "app/services/product_analytics/reporting.py"
        if rel.startswith("app/blueprints/"):
            assert "reporting" not in imported and "product_analytics import reporting" not in text
            assert "product_analytics import fence" not in text


def test_the_fence_is_written_only_by_its_module():
    writers = set()
    for path in (ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "ProductAnalyticsFence" in text or re.search(r"product_analytics_fence\b", text):
            writers.add(path.relative_to(ROOT).as_posix())
    assert writers == {"app/models.py", "app/services/product_analytics/fence.py"}
