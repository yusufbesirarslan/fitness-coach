"""First-party analytics Phase 1 (#547 c7284587020 F1-F7): INACTIVE durable core.

AxisAI-owned event store, atomic outbox -> store persistence inside the fenced
dispatch transaction, synchronous local erasure, event-age backstop, restore
quarantine, access-audit contract and destination isolation. Everything that
"opens" capture here is SYNTHETIC and test-only (``bounded`` sets a fake
backup expiry; ``l_open`` a fake Model L binding). Real row-lock races are in
``tests/test_first_party_analytics_phase1_pg.py``.
"""
import ast
import importlib.util
import json
import logging
import socket
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy.exc import IntegrityError, OperationalError

from app.extensions import db
from app.models import (ProductAnalyticsAdminAccess, ProductAnalyticsConsent,
                        ProductAnalyticsErasure, ProductAnalyticsEvent, ProductAnalyticsOutbox,
                        ProductAnalyticsPreference, User)
from app.services.product_analytics import (FLAG, consent, dispatch, emit, longitudinal,
                                            model_l as L, pipeline, posthog_transport,
                                            preference as P, restore, retention, settings,
                                            store)
from app.services.product_analytics.catalog import NOTICE_VERSION

# Phase 2 (#547 c7351386168): this suite qualifies the pre-Phase-2 machinery,
# so the Phase 2 gates are bypassed test-only (tests/conftest.py).
pytestmark = pytest.mark.usefixtures("analytics_phase1_seams")



ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "d879a3276c53_product_analytics_first_party_store.py"
L_NOTICE = "model-l-synthetic-notice-v1"          # test-only; never a real approval
L_EVENT = "axis_v2_training_plan_created"
L_VARIANT = {"path": "ai_direct"}
C_EVENT = "axis_v2_analytics_enabled"               # staged by every fresh Model C grant
#: Synthetic, test-only backup expiry that lets ``first_party_bounded`` hold
#: (60 + 1 + 2 + 7 = 70 <= 90). The real value is None (unverified).
SYNTHETIC_BACKUP = timedelta(days=7)
CONFIG = {settings.SUBJECT_MAX_AGE: "60"}
VENDOR = {settings.REGION: "eu", settings.PROJECT_TOKEN: "phc_" + "A" * 40,
          settings.PROJECT_ID: "4242", settings.PERSONAL_API_KEY: "phx_" + "B" * 40}


@pytest.fixture
def on(app):
    app.config[FLAG] = True
    yield app
    app.config[FLAG] = False


@pytest.fixture
def bounded(monkeypatch):
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", SYNTHETIC_BACKUP)


@pytest.fixture
def l_open(app, monkeypatch, bounded):
    monkeypatch.setattr(L, "MODEL_L_AVAILABLE", True)
    monkeypatch.setattr(L, "MODEL_L_EVENTS", frozenset({L_EVENT}))
    monkeypatch.setattr(L, "ORDINARY", MappingProxyType({L_EVENT: "ordinary"}))
    monkeypatch.setattr(L, "MODEL_L_VARIANTS",
                        MappingProxyType({L_EVENT: frozenset({frozenset(L_VARIANT.items())})}))
    monkeypatch.setattr(L, "MODEL_L_NOTICE_VERSION", L_NOTICE)
    app.config[FLAG] = True
    app.config[settings.SUBJECT_MAX_AGE] = "60"
    yield app
    app.config[FLAG] = False
    app.config.pop(settings.SUBJECT_MAX_AGE, None)


def _events(subject=None):
    db.session.expire_all()
    query = ProductAnalyticsEvent.query
    if subject is not None:
        query = query.filter_by(subject=subject)
    return query.order_by(ProductAnalyticsEvent.id).all()


def _outbox(user_id=None):
    db.session.expire_all()
    query = ProductAnalyticsOutbox.query
    if user_id is not None:
        query = query.filter_by(user_id=user_id)
    return query.all()


def _receipt(subject):
    db.session.expire_all()
    return ProductAnalyticsErasure.query.filter_by(subject=subject).one_or_none()


def _pass(now=None, config=CONFIG):
    return pipeline.run_pass(config=dict(config), now=now)


def _granted(user_id, *, exposed=False):
    consent.grant(user_id, NOTICE_VERSION)
    if exposed:
        consent.current(user_id).vendor_exposed_at = datetime.utcnow()
        db.session.commit()
    return consent.current(user_id)


def _persisted_c(user):
    """A Model C owner whose grant event is persisted in the store."""
    row = _granted(user.id)
    stats = _pass(now=datetime.utcnow() + timedelta(seconds=1))
    assert stats["capture"] == "running" and stats["sent"] == 1, stats
    return consent.current(user.id)


def _stage(row, name, properties, *, authority="server", occurred_at=None, event_id=None,
           generation=None):
    """Insert one outbox row directly (bypasses ``emit`` validation on purpose)."""
    item = ProductAnalyticsOutbox(
        user_id=row.user_id, generation=row.generation if generation is None else generation,
        subject=row.subject, event_id=event_id or str(uuid.uuid4()), name=name,
        authority=authority, occurred_at=occurred_at or datetime.utcnow(),
        received_at=datetime.utcnow(), properties=json.dumps(properties),
        attempts=0, next_attempt_at=datetime.utcnow())
    db.session.add(item)
    db.session.commit()
    return item


def _l_emit(owner_id, ref="plan:1"):
    emit.emit_authoritative(owner_id, L_EVENT, ref, dict(L_VARIANT))


def _pref(owner_id):
    db.session.expire_all()
    return db.session.get(ProductAnalyticsPreference, owner_id)


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ast(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


# ── Migration ────────────────────────────────────────────────────────────────


def test_one_expand_only_child_of_c4f8a2d61e93_is_the_single_head():
    from alembic.script import ScriptDirectory
    from scripts import migration_expand_contract as gate
    migration = _load(MIGRATION, "first_party_store")
    assert (migration.revision, migration.down_revision) == ("d879a3276c53", "c4f8a2d61e93")
    assert migration.expand_contract == "expand"
    # Phase 2 (#547 c7351386168) adds exactly one expand-only child.
    assert ScriptDirectory(str(ROOT / "migrations")).get_heads() == ["7c22e53a6fbc"]
    source = MIGRATION.read_text(encoding="utf-8")
    assert gate.check_source(source) == ("d879a3276c53", "expand", [])
    upgrade = source[source.index("def upgrade"):source.index("def downgrade")]
    assert "INSERT" not in upgrade.upper() and "UPDATE " not in upgrade.upper()
    assert "alter_column" not in source and "add_column" not in source   # no existing table touched
    # Migration and models agree exactly; no direct account identifier anywhere.
    for table, model in ((migration.EVENT, ProductAnalyticsEvent),
                         (migration.ACCESS, ProductAnalyticsAdminAccess)):
        columns = {column.name for column in model.__table__.columns}
        assert columns == migration._EXPECTED_COLUMNS[table]
        assert not columns & {"user_id", "owner_id", "email", "username", "cognito_sub", "ip",
                              "device", "locale", "timezone", "properties"}
        assert not model.__table__.foreign_keys


def _run(connection, operation):
    with Operations.context(MigrationContext.configure(connection)):
        operation()


def test_migration_creates_empty_tables_reruns_and_refuses_a_lossy_downgrade():
    migration = _load(MIGRATION, "first_party_store_sqlite")
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        _run(connection, migration.upgrade)
        _run(connection, migration.upgrade)                       # verify path, no replay
        inspector = sa.inspect(connection)
        assert {migration.EVENT, migration.ACCESS} <= set(inspector.get_table_names())
        for table in (migration.EVENT, migration.ACCESS):
            assert connection.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar() == 0
        connection.execute(sa.text(
            "INSERT INTO product_analytics_event (subject, event_id, model, generation, name, "
            "variant, source, occurred_at, persisted_at) VALUES "
            "('s', 'e', 'c', 1, 'n', '', 'server', '2027-01-01', '2027-01-01')"))
        with pytest.raises(RuntimeError, match="downgrade would lose"):
            _run(connection, migration.downgrade)
        connection.execute(sa.text("DELETE FROM product_analytics_event"))
        _run(connection, migration.downgrade)
        assert migration.EVENT not in sa.inspect(connection).get_table_names()


def test_schema_checks_enforce_identity_model_and_l_server_only(app):
    def insert(**overrides):
        values = dict(subject="s-1", event_id="e-1", model="c", generation=1, name="n",
                      variant="", source="server", occurred_at=datetime.utcnow(),
                      persisted_at=datetime.utcnow())
        values.update(overrides)
        db.session.add(ProductAnalyticsEvent(**values))
        db.session.commit()

    insert()
    for overrides in ({}, {"event_id": "e-2", "model": "x"}, {"event_id": "e-3", "source": "web"},
                      {"event_id": "e-4", "model": "l", "source": "client"},
                      {"event_id": "e-5", "generation": -1}):
        with pytest.raises(IntegrityError):
            insert(**overrides)
        db.session.rollback()
    assert len(_events()) == 1


# ── Persistence: atomic, idempotent, never replaced ─────────────────────────


def test_capture_persists_atomically_and_removes_the_outbox_row(on, bounded, make_user):
    user = make_user("fp-atomic")
    row = _persisted_c(user)
    [event] = _events()
    assert (event.subject, event.model, event.name, event.variant, event.source,
            event.generation) == (row.subject, "c", C_EVENT, "", "server", row.generation)
    assert _outbox() == []
    assert row.vendor_exposed_at is not None            # exposure committed before persist
    assert not hasattr(event, "user_id")


def test_variant_is_the_canonical_sorted_enum_projection():
    assert store.variant_of({}) == ""
    assert store.variant_of({"retryable": "yes", "feature": "training_plan_generation"}) == \
        "feature=training_plan_generation;retryable=yes"


def test_a_failure_between_insert_and_outbox_delete_leaves_both_unchanged(on, bounded, make_user,
                                                                         monkeypatch):
    user = make_user("fp-fault")
    _granted(user.id)
    original = store.FirstPartySink.deliver

    def deliver_then_fail(self, rows, now):
        original(self, rows, now)                       # inserted + outbox delete staged
        raise OperationalError("COMMIT", {}, Exception("synthetic"))

    monkeypatch.setattr(store.FirstPartySink, "deliver", deliver_then_fail)
    now = datetime.utcnow() + timedelta(seconds=1)
    stats = _pass(now=now)
    # Nothing left the database: a clean rollback, NOT a counted attempt
    # (review P3-1), so a transient fault never burns MAX_ATTEMPTS.
    assert stats["aborted_before_send"] == 1 and "aborted_after_send" not in stats
    assert _events() == []                                   # nothing partially persisted
    [kept] = _outbox()
    assert kept.attempts == 0                                # outbox row kept unchanged
    for _ in range(dispatch.MAX_ATTEMPTS + 1):
        _pass(now=now)
    assert len(_outbox()) == 1 and _events() == []           # never dropped by transient faults
    monkeypatch.setattr(store.FirstPartySink, "deliver", original)
    stats = _pass(now=now)
    assert stats["sent"] == 1 and len(_events()) == 1 and _outbox() == []   # recovered once


def test_a_non_database_fault_propagates_and_keeps_the_outbox_row(on, bounded, make_user,
                                                                 monkeypatch):
    user = make_user("fp-fault-2")
    _granted(user.id)

    def boom(self, rows, now):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(store.FirstPartySink, "deliver", boom)
    with pytest.raises(RuntimeError):
        _pass(now=datetime.utcnow() + timedelta(seconds=1))
    assert _events() == [] and len(_outbox()) == 1


def test_duplicate_delivery_never_duplicates_history(on, bounded, make_user):
    user = make_user("fp-dup")
    row = _persisted_c(user)
    [event] = _events()
    # The same canonical transition replayed after its outbox row was persisted.
    _stage(row, C_EVENT, {}, event_id=event.event_id)
    stats = _pass(now=datetime.utcnow() + timedelta(seconds=1))
    assert stats["duplicate"] == 1 and stats["sent"] == 0
    assert [e.id for e in _events()] == [event.id] and _outbox() == []
    # emit re-staging the same canonical transition (its outbox row is gone)
    # derives the same id; the store keeps the first row only.
    assert emit.stage(row, C_EVENT, f"grant:{row.grant_id}", {}) is True
    db.session.commit()
    assert _outbox()[0].event_id == event.event_id
    assert _pass(now=datetime.utcnow() + timedelta(seconds=2))["duplicate"] == 1
    assert [e.id for e in _events()] == [event.id] and _outbox() == []


def test_a_conflicting_identity_never_replaces_the_stored_event(on, bounded, make_user, caplog):
    user = make_user("fp-conflict")
    row = _persisted_c(user)
    [event] = _events()
    _stage(row, "axis_v2_onboarding_completed", {}, event_id=event.event_id)
    with caplog.at_level(logging.ERROR):
        stats = _pass(now=datetime.utcnow() + timedelta(seconds=1))
    assert stats["conflict"] == 1 and stats["sent"] == 0
    [kept] = _events()
    assert (kept.id, kept.name, kept.occurred_at) == (event.id, C_EVENT, event.occurred_at)
    assert "event=store_refused conflict=1 rejected=0" in caplog.text
    assert _outbox() == []


@pytest.mark.parametrize("name, properties, authority", [
    ("axis_v2_training_plan_created", {"path": "not_in_catalog"}, "server"),   # enum drift
    ("axis_v2_training_plan_created", {}, "server"),                           # key drift
    ("axis_v2_not_an_event", {}, "server"),                                    # unknown event
    (C_EVENT, {}, "client"),                                                   # wrong authority
])
def test_invalid_events_and_properties_are_rejected_never_persisted(on, bounded, make_user,
                                                                   name, properties, authority):
    user = make_user(f"fp-invalid-{len(name)}-{authority}-{len(properties)}")
    row = _granted(user.id)
    ProductAnalyticsOutbox.query.delete()
    db.session.commit()
    _stage(row, name, properties, authority=authority)
    stats = _pass(now=datetime.utcnow() + timedelta(seconds=1))
    # Phase 2: the dispatch-time ceiling now fences such a row before the store
    # sees it; the store's own refusal is pinned by the sink test below.
    assert stats["fenced"] + stats["rejected"] == 1 and stats["sent"] == 0
    assert _events() == [] and _outbox() == []


def test_the_sink_refuses_malformed_or_l_client_rows_itself(app, make_user):
    user = make_user("fp-sink")
    base = dict(user_id=user.id, generation=1, subject=str(uuid.uuid4()),
                event_id=str(uuid.uuid4()), name=L_EVENT, authority="client",
                occurred_at=datetime.utcnow(), received_at=datetime.utcnow(),
                properties=json.dumps(L_VARIANT), attempts=0, next_attempt_at=datetime.utcnow())
    rows = [ProductAnalyticsOutbox(**base),
            ProductAnalyticsOutbox(**{**base, "event_id": str(uuid.uuid4()),
                                      "authority": "server", "properties": "{not json"}),
            ProductAnalyticsOutbox(**{**base, "event_id": str(uuid.uuid4()),
                                      "authority": "server", "generation": -1})]
    for row in rows:
        db.session.add(row)
    db.session.flush()
    stats = store.FirstPartySink().deliver([(rows[0], "l"), (rows[1], "l"), (rows[2], "l")],
                                           datetime.utcnow())
    db.session.commit()
    assert stats["rejected"] == 3 and _events() == []


def test_a_valid_client_event_is_never_stored_as_model_l(app, make_user):
    """Device-side events never qualify for Model L: the sink refuses a
    catalog-valid client event tagged ``l`` itself (before the DB CHECK)."""
    user = make_user("fp-l-client")
    row = ProductAnalyticsOutbox(
        user_id=user.id, generation=1, subject=str(uuid.uuid4()), event_id=str(uuid.uuid4()),
        name="axis_v2_app_opened", authority="client", occurred_at=datetime.utcnow(),
        received_at=datetime.utcnow(), properties="{}", attempts=0,
        next_attempt_at=datetime.utcnow())
    db.session.add(row)
    db.session.flush()
    stats = store.FirstPartySink().deliver([(row, "l")], datetime.utcnow())
    db.session.commit()
    assert stats["rejected"] == 1 and _events() == []


# ── Capture closed / fail closed ─────────────────────────────────────────────


def test_capture_off_is_inert(app, make_user, bounded):
    user = make_user("fp-off")
    emit.emit_authoritative(user.id, "axis_v2_onboarding_completed", "onboarding:1")
    assert _outbox() == []                                # emit no-op while OFF
    stats = _pass()
    assert "capture" not in stats and "sent" not in stats
    assert stats["destination"] == "first_party" and _events() == []


def test_unverified_backup_expiry_halts_capture(on, make_user, caplog):
    assert settings.BACKUP_EXPIRY is None
    user = make_user("fp-unbounded")
    _granted(user.id)
    with caplog.at_level(logging.ERROR):
        stats = _pass(now=datetime.utcnow() + timedelta(seconds=1))
    assert stats["capture"] == "halted_retention_unbounded" and "sent" not in stats
    assert _events() == [] and len(_outbox()) == 1
    assert "event=capture_halted reason=retention_unbounded" in caplog.text


def test_missing_or_malformed_budget_fails_closed(monkeypatch):
    policy = settings.retention_policy(CONFIG)
    assert settings.first_party_bounded(policy) is False
    assert settings.l_raw_retention_days_first_party(policy) is None
    assert settings.l_capture_retention_days(policy) is None
    for bad in (7, -timedelta(days=1), "7 days", None):
        monkeypatch.setattr(settings, "BACKUP_EXPIRY", bad)
        assert settings.first_party_bounded(policy) is False
        assert settings.l_raw_retention_days_first_party(policy) is None
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", SYNTHETIC_BACKUP)
    assert settings.first_party_bounded(settings.retention_policy({})) is False   # no rotation
    assert settings.first_party_bounded(policy) is True                           # 70 d <= 90
    assert settings.first_party_bounded(settings.retention_policy(
        {settings.SUBJECT_MAX_AGE: "81"})) is False                              # 91 d
    assert settings.l_raw_retention_days_first_party(policy) == 60 + 1 + 2 + 7
    # Effective Model L guards unchanged: subject 60 d, decide ceiling 90 d.
    assert settings.l_subject_ceiling() == timedelta(days=60)
    assert longitudinal.raw_ceiling_days(L.MAX_RAW_RETENTION_DAYS) == 90


def test_an_owed_pre_pivot_vendor_erasure_is_preserved_and_halts_capture(on, bounded, make_user,
                                                                         caplog):
    db.session.add(ProductAnalyticsErasure(
        subject="pre-pivot-subject", reason="withdrawn", status="requested", attempts=3,
        requested_at=datetime.utcnow(), next_attempt_at=datetime.utcnow(),
        vendor_person_ref="person-1", last_outcome="deletion_queued"))
    db.session.commit()
    user = make_user("fp-owed")
    _granted(user.id)
    with caplog.at_level(logging.ERROR):
        stats = _pass(now=datetime.utcnow() + timedelta(seconds=1))
    assert stats["capture"] == "halted_vendor_erasure_owed" and stats["vendor_erasure_owed"] == 1
    job = _receipt("pre-pivot-subject")
    assert (job.status, job.attempts, job.vendor_person_ref) == ("requested", 3, "person-1")
    assert "event=vendor_erasure_owed count=1" in caplog.text
    assert _events() == []


def test_retiring_a_subject_never_rewrites_an_existing_vendor_obligation(on, bounded, make_user):
    user = make_user("fp-existing-job")
    subject = _granted(user.id).subject
    db.session.add(ProductAnalyticsErasure(
        subject=subject, reason="withdrawn", status="pending", attempts=0,
        requested_at=datetime.utcnow(), next_attempt_at=datetime.utcnow()))
    db.session.commit()
    consent.withdraw(user.id)
    assert _receipt(subject).status == "pending"       # preserved, not settled locally


# ── Privacy lifecycle: synchronous local erasure ────────────────────────────


def test_withdrawal_erases_history_synchronously_and_fences_replay(on, bounded, make_user):
    user = make_user("fp-withdraw")
    row = _persisted_c(user)
    subject, generation = row.subject, row.generation
    assert len(_events(subject)) == 1
    consent.withdraw(user.id)
    assert _events(subject) == []                           # same transaction as withdrawal
    job = _receipt(subject)
    assert (job.reason, job.status, job.last_outcome) == ("withdrawn", "verified",
                                                           store.LOCAL_DELETED)
    assert job.completed_at is not None
    current = consent.current(user.id)
    assert current.generation == generation + 1 and current.subject is None
    # A late or replayed row of the retired subject can never restore history.
    stale = ProductAnalyticsOutbox(
        user_id=user.id, generation=generation, subject=subject, event_id=str(uuid.uuid4()),
        name=C_EVENT, authority="server", occurred_at=datetime.utcnow(),
        received_at=datetime.utcnow(), properties="{}", attempts=0,
        next_attempt_at=datetime.utcnow())
    db.session.add(stale)
    db.session.flush()
    assert store.FirstPartySink().deliver([(stale, "c")], datetime.utcnow())["refused_retired"] == 1
    db.session.commit()
    assert _events(subject) == []
    # Re-grant is forward-only under a fresh subject.
    fresh = _granted(user.id)
    assert fresh.subject != subject and fresh.generation == generation + 2


def test_a_never_exposed_subject_settles_not_required(on, bounded, make_user):
    user = make_user("fp-never")
    subject = _granted(user.id).subject
    consent.withdraw(user.id)
    job = _receipt(subject)
    assert (job.status, job.last_outcome) == ("not_required", store.NEVER_EXPOSED)


def test_account_deletion_erases_history_inside_the_purge(on, bounded, make_user):
    from app.cli import _purge_user
    user = make_user("fp-purge")
    row = _persisted_c(user)
    subject = row.subject
    _purge_user(db.session.get(User, user.id))
    db.session.commit()
    assert _events(subject) == []
    assert (_receipt(subject).reason, _receipt(subject).status) == ("account_deleted", "verified")


def test_model_c_rotation_erases_the_retired_subjects_history(on, bounded, make_user):
    user = make_user("fp-c-rotate")
    row = _persisted_c(user)
    subject = row.subject
    row.subject_issued_at = datetime.utcnow() - timedelta(days=61)
    db.session.commit()
    stats = _pass()
    assert stats["subjects_rotated"] == 1 and _events(subject) == []
    assert (_receipt(subject).reason, _receipt(subject).status) == ("rotated", "verified")
    assert consent.current(user.id).subject != subject     # same grant, fresh subject


def _l_persisted(owner_id):
    P.record_notice(owner_id, L_NOTICE)
    _l_emit(owner_id)
    pref = _pref(owner_id)
    assert P.subject_live(pref)
    stats = _pass(now=datetime.utcnow() + timedelta(seconds=1))   # A: exposure
    if stats.get("skipped"):
        stats = _pass(now=datetime.utcnow() + timedelta(seconds=2))
    [event] = _events(pref.subject)
    assert (event.model, event.source, event.variant) == ("l", "server", "path=ai_direct")
    return _pref(owner_id)


def test_model_l_objection_erases_history_and_reenable_is_forward_only(l_open, make_user):
    user = make_user("fp-l-object")
    pref = _l_persisted(user.id)
    subject, generation = pref.subject, pref.generation
    before_lift = datetime.utcnow()
    P.object_to_analytics(user.id)
    assert _events(subject) == []
    job = _receipt(subject)
    assert (job.reason, job.status, job.last_outcome) == ("withdrawn", "verified",
                                                           store.LOCAL_DELETED)
    pref = _pref(user.id)
    assert pref.generation == generation + 1 and not P.subject_live(pref)
    _l_emit(user.id, ref="plan:2")                          # objected: nothing staged
    assert _outbox(user.id) == []
    P.clear_objection(user.id)
    # No retroactive capture: an event that occurred before the lift is refused.
    state = P.state_of(_pref(user.id))
    assert L.decide(L_EVENT, state, occurred_at=before_lift, source="server",
                    raw_retention_days=70, properties=L_VARIANT) == L.RETROACTIVE
    _l_emit(user.id, ref="plan:3")
    fresh = _pref(user.id)
    assert P.subject_live(fresh) and fresh.subject != subject    # fresh subject, never reused
    assert _events(subject) == []


def test_model_l_rotation_and_account_deletion_erase_history(l_open, make_user):
    from app.cli import _purge_user
    user = make_user("fp-l-rotate")
    pref = _l_persisted(user.id)
    subject = pref.subject
    pref.subject_issued_at = datetime.utcnow() - timedelta(days=61)
    db.session.commit()
    assert _pass()["l_subjects_rotated"] == 1
    assert _events(subject) == [] and _receipt(subject).reason == "rotated"
    other = make_user("fp-l-purge")
    subject = _l_persisted(other.id).subject
    _purge_user(db.session.get(User, other.id))
    db.session.commit()
    assert _events(subject) == [] and _receipt(subject).reason == "account_deleted"


def test_c_l_exclusivity_holds_in_the_store(l_open, make_user):
    user = make_user("fp-cl")
    P.record_notice(user.id, L_NOTICE)
    _granted(user.id)                                          # valid Model C grant
    _l_emit(user.id)
    assert _pref(user.id).subject is None                    # L stages nothing, mints nothing
    _pass(now=datetime.utcnow() + timedelta(seconds=1))
    assert {e.model for e in _events()} == {"c"}
    # An L row staged before a C grant became valid is fenced at dispatch.
    other = make_user("fp-cl-2")
    P.record_notice(other.id, L_NOTICE)
    _l_emit(other.id)
    l_subject = _pref(other.id).subject
    _granted(other.id)
    _pass(now=datetime.utcnow() + timedelta(seconds=1))
    _pass(now=datetime.utcnow() + timedelta(seconds=2))
    assert _events(l_subject) == []


def test_unknown_missing_or_unbounded_authority_never_captures(l_open, make_user, monkeypatch):
    user = make_user("fp-unknown")
    _l_emit(user.id)                                            # no row: notice not effective
    assert _pref(user.id) is None and _outbox(user.id) == []
    assert L.decide(L_EVENT, None, occurred_at=datetime.utcnow(), source="server",
                    raw_retention_days=70, properties=L_VARIANT) == L.STATE_UNKNOWN
    P.record_notice(user.id, L_NOTICE)
    monkeypatch.setattr(settings, "BACKUP_EXPIRY", None)       # budget unverified
    _l_emit(user.id)
    assert _outbox(user.id) == [] and _pref(user.id).subject is None


def test_dispatch_refuses_an_l_row_that_predates_the_notice(l_open, make_user):
    user = make_user("fp-retro")
    P.record_notice(user.id, L_NOTICE)
    _l_emit(user.id)
    pref = _pref(user.id)
    [row] = _outbox(user.id)
    row.occurred_at = pref.notice_effective_at - timedelta(seconds=5)
    db.session.commit()
    _pass(now=datetime.utcnow() + timedelta(seconds=1))
    _pass(now=datetime.utcnow() + timedelta(seconds=2))
    assert _events() == [] and _outbox(user.id) == []


# ── Retention backstop ──────────────────────────────────────────────────────


def _stored(subject, model, age, now):
    db.session.add(ProductAnalyticsEvent(
        subject=subject, event_id=str(uuid.uuid4()), model=model, generation=1, name=L_EVENT,
        variant="path=ai_direct", source="server", occurred_at=now - age, persisted_at=now))


def test_event_age_backstop_deletes_only_rows_past_their_model_limit(app):
    now = datetime.utcnow()
    for age in (62, 64):
        _stored(f"l-{age}", "l", timedelta(days=age), now)
    for age in (62, 64):
        _stored(f"c-{age}", "c", timedelta(days=age), now)
    db.session.commit()
    limits = settings.event_age_limits(settings.retention_policy({}))
    assert limits == {"l": timedelta(days=63), "c": timedelta(days=63)}
    assert store.expire_events(now, limits, batch=1) == 2       # multi-batch loop
    assert {e.subject for e in _events()} == {"l-62", "c-62"}
    assert settings.event_age_limits(CONFIG and settings.retention_policy(CONFIG))["c"] == \
        timedelta(days=63)


def test_the_backstop_still_runs_when_another_cleanup_step_fails(app, monkeypatch):
    now = datetime.utcnow()
    _stored("old", "l", timedelta(days=100), now)
    db.session.commit()

    def broken(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("synthetic"))

    monkeypatch.setattr(P, "rotate_due", broken)
    with pytest.raises(OperationalError):
        retention.cleanup(settings.retention_policy({}), now=now)
    assert _events() == []                                    # review P3-5


def test_a_backstop_failure_never_replaces_the_original_cleanup_fault(app, monkeypatch,
                                                                     caplog):
    def broken(*args, **kwargs):
        raise LookupError("rotation fault")

    def backstop(*args, **kwargs):
        raise OperationalError("DELETE", {}, Exception("synthetic"))

    monkeypatch.setattr(P, "rotate_due", broken)
    monkeypatch.setattr(store, "expire_events", backstop)
    with caplog.at_level(logging.ERROR), pytest.raises(LookupError):
        retention.cleanup(settings.retention_policy({}))
    assert "event=backstop_failed error_type=OperationalError" in caplog.text
    assert "synthetic" not in caplog.text


def test_the_backstop_runs_while_capture_is_off(app):
    now = datetime.utcnow()
    _stored("old", "l", timedelta(days=100), now)
    db.session.commit()
    stats = _pass(now=now)
    assert "capture" not in stats and stats["events_expired"] == 1 and _events() == []


def test_the_worker_always_enqueues_the_pass():
    import worker
    assert worker._product_analytics_wanted({}) is True
    assert worker._product_analytics_wanted({"FITX_PRODUCT_ANALYTICS_ENABLED": "0"}) is True


# ── Restore quarantine (disposable synthetic "restored" database) ───────────


def _restored_state(make_user):
    """A database as a restore would bring it back: live C grant + L subject
    with stored history, pending outbox rows, recorded notices."""
    c_user, l_user = make_user("fp-restore-c"), make_user("fp-restore-l")
    c_row = _persisted_c(c_user)
    _stage(c_row, "axis_v2_onboarding_completed", {})            # unsent restored outbox row
    l_pref = _l_persisted(l_user.id)
    _l_emit(l_user.id, ref="plan:9")                                # unsent restored L row
    stale = {row.id: (row.subject, row.generation, row.event_id, row.name, row.user_id)
             for row in _outbox()}
    return c_user, l_user, c_row.subject, l_pref.subject, stale


def test_restore_quarantine_is_refused_while_capture_is_on_or_unconfirmed(l_open, make_user):
    _restored_state(make_user)
    before = (len(_events()), len(_outbox()))
    with pytest.raises(restore.RestoreQuarantineRefused, match="capture_enabled"):
        restore.quarantine_restored_database(confirm=restore.CONFIRMATION)
    l_open.config[FLAG] = False
    with pytest.raises(restore.RestoreQuarantineRefused, match="confirmation_missing"):
        restore.quarantine_restored_database(confirm="yes")
    assert (len(_events()), len(_outbox())) == before            # nothing changed


def test_restore_quarantine_removes_history_retires_identities_and_stays_closed(l_open,
                                                                                 make_user):
    c_user, l_user, c_subject, l_subject, stale = _restored_state(make_user)
    l_generation = _pref(l_user.id).generation
    db.session.add(ProductAnalyticsErasure(
        subject="owed-vendor", reason="withdrawn", status="pending", attempts=0,
        requested_at=datetime.utcnow(), next_attempt_at=datetime.utcnow()))
    db.session.commit()
    l_open.config[FLAG] = False
    stats = restore.quarantine_restored_database(confirm=restore.CONFIRMATION)
    assert stats["events_deleted"] >= 0 and stats["c_grants_withdrawn"] == 1
    assert stats["l_subjects_retired"] == 1 and stats["l_notices_cleared"] == 1
    assert _events() == [] and _outbox() == []
    assert _receipt(c_subject).status == "verified" and _receipt(l_subject).status == "verified"
    assert _receipt("owed-vendor").status == "pending"            # obligation preserved
    db.session.delete(_receipt("owed-vendor"))                      # synthetic verified disposition
    db.session.commit()
    pref = _pref(l_user.id)
    assert pref.notice_version is None and pref.generation == l_generation + 1
    assert consent.current(c_user.id).status == consent.WITHDRAWN
    # Reopen synthetic capture: restored authority never becomes permission.
    l_open.config[FLAG] = True
    _l_emit(l_user.id, ref="plan:10")                               # notice cleared -> refused
    emit.emit_authoritative(c_user.id, "axis_v2_onboarding_completed", "onboarding:9")
    assert _outbox() == []
    # Replaying the restored outbox rows cannot resurrect history.
    for subject, generation, event_id, name, user_id in stale.values():
        db.session.add(ProductAnalyticsOutbox(
            user_id=user_id, generation=generation, subject=subject, event_id=event_id,
            name=name, authority="server", occurred_at=datetime.utcnow(),
            received_at=datetime.utcnow(),
            properties=json.dumps(L_VARIANT if name == L_EVENT else {}),
            attempts=0, next_attempt_at=datetime.utcnow()))
    db.session.commit()
    _pass(now=datetime.utcnow() + timedelta(seconds=1))
    assert _events() == [] and _outbox() == []
    # Only a NEW notice record (after the restore) reopens L, on a fresh subject.
    P.record_notice(l_user.id, L_NOTICE)
    _l_emit(l_user.id, ref="plan:11")
    assert _pref(l_user.id).subject not in (None, l_subject)


def test_restore_quarantine_cli_refuses_without_the_confirmation(app):
    result = app.test_cli_runner().invoke(args=["product-analytics-restore-quarantine",
                                                "--confirm", "nope"])
    assert result.exit_code == 2 and '"refused": "confirmation_missing"' in result.output


# ── Destination isolation ───────────────────────────────────────────────────


def test_the_first_party_pass_never_builds_a_vendor_or_opens_a_socket(on, bounded, make_user,
                                                                      monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("vendor or network reached")

    monkeypatch.setattr(posthog_transport, "build", forbidden)
    monkeypatch.setattr(pipeline, "configured_transport", forbidden)
    monkeypatch.setattr(dispatch, "process_erasures_once", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    user = make_user("fp-no-egress")
    _granted(user.id)
    stats = _pass(now=datetime.utcnow() + timedelta(seconds=1),
                  config={**CONFIG, **VENDOR})              # vendor config present: ignored
    assert stats["capture"] == "running" and stats["sent"] == 1
    assert "vendor" not in stats and not any(key.startswith("erasure_") for key in stats)
    consent.withdraw(user.id)                                 # erasure is local, no vendor
    assert _events() == []


def test_first_party_capture_needs_no_vendor_credentials(on, bounded, make_user):
    user = make_user("fp-no-creds")
    _granted(user.id)
    assert settings.vendor_settings(CONFIG) is None
    assert _pass(now=datetime.utcnow() + timedelta(seconds=1))["sent"] == 1


def test_runtime_entry_points_never_inject_a_vendor_transport():
    for path in ("app/jobs/tasks.py", "app/cli.py"):
        for node in ast.walk(_ast(path)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "run_pass"):
                assert node.args == [] and node.keywords == []
    worker_tree = _ast("worker.py")
    assert "run_pass" not in ast.dump(worker_tree)              # enqueues the task only


def test_the_first_party_pass_references_no_vendor_code():
    tree = _ast("app/services/product_analytics/pipeline.py")
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
              and n.name == "_first_party_pass")
    names = {n.attr if isinstance(n, ast.Attribute) else getattr(n, "id", None)
             for n in ast.walk(fn)}
    assert not names & {"posthog_transport", "configured_transport", "process_erasures_once",
                        "vendor_settings", "retention_bounded", "l_raw_retention_days"}


def test_only_the_store_writes_and_nothing_reads_the_event_and_audit_tables():
    # Phase 2 (#547 c7351386168): ``queries`` is the ONE reader (reporting),
    # ``fence`` only counts rows to prove an empty reconciled history.
    allowed = {"app/models.py", "app/services/product_analytics/store.py",
               "app/services/product_analytics/restore.py",
               "app/services/product_analytics/queries.py",
               "app/services/product_analytics/fence.py"}
    seen = set()
    for path in (ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if any(token in text for token in ("ProductAnalyticsEvent", "product_analytics_event",
                                           "ProductAnalyticsAdminAccess",
                                           "product_analytics_admin_access")):
            seen.add(path.relative_to(ROOT).as_posix())
    assert seen == allowed
    restore_src = (ROOT / "app/services/product_analytics/restore.py").read_text()
    assert "SELECT" not in restore_src.upper().replace("SELECTS", "")   # delete only, no read
    callers = []
    for path in (ROOT / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            func = getattr(node, "func", None) if isinstance(node, ast.Call) else None
            if getattr(func, "attr", getattr(func, "id", None)) in ("record_admin_access",
                                                                     "subject_ref"):
                callers.append(path.relative_to(ROOT).as_posix())
    # Phase 2: the audited reporting path is the one runtime caller of the
    # writer; ``queries`` derives journey handles with ``subject_ref``.
    assert sorted(set(callers)) == ["app/services/product_analytics/queries.py",
                                    "app/services/product_analytics/reporting.py",
                                    "app/services/product_analytics/store.py"]


def test_store_has_no_network_import():
    tree = _ast("app/services/product_analytics/store.py")
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imported |= {a.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                 for a in node.names}
    assert imported <= {"hashlib", "hmac", "json", "re", "datetime", "flask", "sqlalchemy",
                        "app.extensions", "app.models", "app.services.product_analytics",
                        "app.services.product_analytics.catalog"}


def test_no_effective_authority_is_activated(app):
    assert settings.DESTINATION == settings.FIRST_PARTY
    assert settings.BACKUP_EXPIRY is None and longitudinal.ACCEPTED is None
    assert L.MODEL_L_AVAILABLE is False and L.MODEL_L_NOTICE_VERSION is None
    assert L.MODEL_L_EVENTS == frozenset() and dict(L.MODEL_L_VARIANTS) == {}
    assert app.config.get(FLAG) is not True
    from app.feature_flags import ROLLOUT_FLAGS
    assert next(f for f in ROLLOUT_FLAGS if f.key == FLAG).default is False


# ── Internal access audit contract (inert in Phase 1) ───────────────────────


def test_access_audit_records_only_the_closed_contract(app):
    subject = str(uuid.uuid4())
    row = store.record_admin_access("founder", "0123456789abcdef", "journey_view",
                                    subject=subject, range_days=30)
    store.record_admin_access("founder", "0123456789abcdef", "overview", range_days=400)
    db.session.commit()
    assert row.subject_ref != subject and len(row.subject_ref) == 16
    assert row.subject_ref == store.subject_ref(subject)
    for args, kwargs in (
            (("founder@example.com", "0123456789abcdef", "overview"), {}),
            (("founder", "not-a-hash", "overview"), {}),
            (("founder", "0123456789abcdef", "export"), {}),
            (("founder", "0123456789abcdef", "journey_view"), {}),
            (("founder", "0123456789abcdef", "overview"), {"subject": subject}),
            (("founder", "0123456789abcdef", "funnels"), {"range_days": 401}),
            (("founder", "0123456789abcdef", "funnels"), {"range_days": True})):
        with pytest.raises(store.AccessAuditRefused):
            store.record_admin_access(*args, **kwargs)
    assert ProductAnalyticsAdminAccess.query.count() == 2


def test_access_audit_refuses_an_unkeyed_subject_reference(app, monkeypatch):
    monkeypatch.setitem(app.config, "SECRET_KEY", "")
    with pytest.raises(store.AccessAuditRefused, match="secret_key"):
        store.record_admin_access("founder", "0" * 16, "journey_view", subject="s")


def test_access_audit_checks_hold_in_the_database(app):
    for values in ({"action": "export"}, {"action": "journey_view"},
                   {"action": "overview", "subject_ref": "abc"}, {"range_days": 0}):
        row = dict(at=datetime.utcnow(), admin_label="founder", session_ref="0" * 16,
                   action="overview")
        row.update(values)
        db.session.add(ProductAnalyticsAdminAccess(**row))
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()
