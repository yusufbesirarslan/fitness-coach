"""Model L persistence (founder-approved migration 47742cf2ff11): INACTIVE.

Durable account-level objection + version-bound notice state, owned by
``product_analytics.preference``. Capture stays OFF and nothing at runtime
reads the store. Real row-lock races, the populated upgrade/downgrade and the
real FK cascade are in ``tests/test_final_delta_model_l_persistence_pg.py``.
"""
import ast
import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from app.extensions import db
from app.models import (ProductAnalyticsConsent, ProductAnalyticsErasure,
                        ProductAnalyticsOutbox, ProductAnalyticsPreference, User)
from app.services.product_analytics import consent, model_l as L, preference as P
from app.services.product_analytics.catalog import NOTICE_VERSION as MODEL_C_NOTICE

# Phase 2 (#547 c7351386168): this suite qualifies the pre-Phase-2 machinery,
# so the Phase 2 gates are bypassed test-only (tests/conftest.py).
pytestmark = pytest.mark.usefixtures("analytics_phase1_seams")



ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "migrations" / "versions" / "47742cf2ff11_product_analytics_preference.py"
TABLE = "product_analytics_preference"
T0 = datetime(2027, 1, 4, 9, 0, 0)
NOTICE = "model-l-synthetic-notice-v1"
EVENT = sorted(L.SERVER_EVENTS)[0]


def _migration():
    spec = importlib.util.spec_from_file_location("model_l_preference_migration", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(connection, operation):
    with Operations.context(MigrationContext.configure(connection)):
        operation()


@pytest.fixture
def owner(make_user):
    return make_user("model-l-owner")


@pytest.fixture
def other(make_user):
    return make_user("model-l-other")


@pytest.fixture
def notice_open(monkeypatch):
    """Synthetic approved notice (the real constant stays None in source)."""
    monkeypatch.setattr(L, "MODEL_L_NOTICE_VERSION", NOTICE)


@pytest.fixture
def model_l_open(monkeypatch, notice_open):
    """Synthetic Model L availability for precedence checks only."""
    monkeypatch.setattr(L, "MODEL_L_AVAILABLE", True)
    monkeypatch.setattr(L, "MODEL_L_EVENTS", frozenset({EVENT}))
    monkeypatch.setattr(L, "ORDINARY", {EVENT: "ordinary"})
    monkeypatch.setattr(L, "MODEL_L_VARIANTS", {EVENT: frozenset({frozenset()})})


def _decide(owner_id, occurred_at, erasure_pending=False):
    state = P.owner_state(owner_id, erasure_pending=erasure_pending)
    return L.decide(EVENT, state, occurred_at=occurred_at, source="server",
                    raw_retention_days=60)


def _fresh_session():
    db.session.remove()  # next read is a new session (another request/device)


# --- migration ----------------------------------------------------------------


def test_revision_identity_and_single_head():
    migration = _migration()
    assert migration.revision == "47742cf2ff11"
    assert migration.down_revision == "f14209ba73c6"
    assert migration.expand_contract == "expand"
    from alembic.script import ScriptDirectory
    # The single head is now the subject lifecycle child (final authority binding S2).
    assert ScriptDirectory(str(ROOT / "migrations")).get_heads() == ["b4e32c7d9a61"]


def test_migration_matches_the_model_and_writes_no_row():
    source = MIGRATION.read_text(encoding="utf-8")
    tree = ast.parse(source)
    calls = {node.func.attr for node in ast.walk(tree)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert not calls & {"bulk_insert", "add_column", "alter_column", "drop_column",
                        "create_check_constraint", "drop_constraint"}
    assert "INSERT" not in source.upper() and "UPDATE " not in source.upper()
    model = {c.name for c in ProductAnalyticsPreference.__table__.columns}
    assert _migration()._COLUMNS | _migration()._LATER == model     # later delta accepted by name
    assert _migration()._COLUMNS.isdisjoint(_migration()._LATER)


def _existing(connection):
    """A populated pre-revision database (f14209ba73c6 shape for these tables)."""
    connection.execute(sa.text("PRAGMA foreign_keys = ON"))
    connection.execute(sa.text("CREATE TABLE user (id INTEGER PRIMARY KEY, username TEXT)"))
    connection.execute(sa.text(
        "CREATE TABLE product_analytics_consent (id INTEGER PRIMARY KEY, user_id INTEGER "
        "NOT NULL REFERENCES user(id) ON DELETE CASCADE, status VARCHAR(16) NOT NULL, "
        "generation INTEGER NOT NULL, notice_version VARCHAR(40), withdrawn_at DATETIME)"))
    connection.execute(sa.text("INSERT INTO user VALUES (1, 'granted'), (2, 'withdrew'), "
                               "(3, 'silent')"))
    connection.execute(sa.text(
        "INSERT INTO product_analytics_consent (id, user_id, status, generation, notice_version)"
        " VALUES (1, 1, 'granted', 1, 'c-v1'), (2, 2, 'withdrawn', 2, NULL)"))


def _snapshot(connection):
    return [tuple(row) for row in connection.execute(sa.text(
        "SELECT u.id, u.username, c.status, c.generation, c.notice_version FROM user u "
        "LEFT JOIN product_analytics_consent c ON c.user_id = u.id ORDER BY u.id"))]


def test_upgrade_on_a_populated_database_preserves_everything_and_backfills_nothing(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'existing.db'}")
    try:
        with engine.begin() as connection:
            _existing(connection)
            before = _snapshot(connection)
            migration = _migration()
            _run(connection, migration.upgrade)
            assert _snapshot(connection) == before           # grants + opt-outs untouched
            assert connection.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar_one() == 0
            inspector = sa.inspect(connection)
            assert {c["name"] for c in inspector.get_columns(TABLE)} == migration._COLUMNS
            assert inspector.get_pk_constraint(TABLE)["constrained_columns"] == ["user_id"]
            insert = sa.text(f"INSERT INTO {TABLE} (user_id, objected_at, notice_version, "
                             "notice_effective_at, revision, updated_at) VALUES "
                             "(:u, :o, :v, :e, :r, '2027-01-04 09:00:00')")
            connection.execute(insert, dict(u=1, o=None, v=None, e=None, r=1))
            for bad in (dict(u=1, o=None, v=None, e=None, r=2),         # one row per owner
                        dict(u=2, o=None, v=None, e=None, r=0),         # revision >= 1
                        dict(u=2, o=None, v="x", e=None, r=1),          # notice needs instant
                        dict(u=2, o=None, v=None, e="2027-01-04", r=1),  # instant needs notice
                        dict(u=99, o=None, v=None, e=None, r=1)):       # owner FK
                with pytest.raises(sa.exc.IntegrityError):
                    with connection.begin_nested():
                        connection.execute(insert, bad)
            _run(connection, migration.upgrade)                         # verify-or-create re-run
            connection.execute(sa.text("DELETE FROM user WHERE id = 1"))
            assert connection.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar_one() == 0
    finally:
        engine.dispose()


def test_upgrade_refuses_a_mismatched_existing_table(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'drift.db'}")
    try:
        with engine.begin() as connection:
            connection.execute(sa.text("CREATE TABLE user (id INTEGER PRIMARY KEY)"))
            connection.execute(sa.text(f"CREATE TABLE {TABLE} (user_id INTEGER PRIMARY KEY, "
                                       "objected_at DATETIME)"))
            with pytest.raises(RuntimeError, match="schema mismatch"):
                _run(connection, _migration().upgrade)
    finally:
        engine.dispose()


def test_downgrade_refuses_to_lose_an_objection_and_drops_an_empty_table(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'down.db'}")
    try:
        with engine.begin() as connection:
            _existing(connection)
            migration = _migration()
            _run(connection, migration.upgrade)
            connection.execute(sa.text(
                f"INSERT INTO {TABLE} (user_id, objected_at, revision, updated_at) VALUES "
                "(3, '2027-01-04 09:00:00', 1, '2027-01-04 09:00:00')"))
            with pytest.raises(RuntimeError, match="would lose analytics objection"):
                _run(connection, migration.downgrade)
            assert connection.execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar_one() == 1
            connection.execute(sa.text(f"DELETE FROM {TABLE}"))
            before = _snapshot(connection)
            _run(connection, migration.downgrade)
            assert not sa.inspect(connection).has_table(TABLE)
            assert _snapshot(connection) == before
            _run(connection, migration.upgrade)                          # upgrade again
            assert sa.inspect(connection).has_table(TABLE)
    finally:
        engine.dispose()


# --- missing state / fail closed -------------------------------------------------


def test_missing_state_is_nothing_recorded_never_authority(app, owner, model_l_open):
    assert P.current(owner.id) is None
    assert P.view(None) == {"contract_version": 1, "objected": False, "revision": 0}
    state = P.owner_state(owner.id, erasure_pending=False)
    assert state == L.OwnerState(False, None, None, False)
    assert _decide(owner.id, T0 + timedelta(days=30)) == L.NOTICE_NOT_EFFECTIVE
    assert ProductAnalyticsPreference.query.count() == 0           # reading creates nothing
    assert ProductAnalyticsConsent.query.count() == 0              # and infers no Model C grant


def test_closed_source_refuses_before_any_owner_state(app, owner, notice_open):
    P.record_notice(owner.id, NOTICE, now=T0)
    assert _decide(owner.id, T0 + timedelta(days=1)) == L.CLOSED   # MODEL_L_AVAILABLE False


def test_unreadable_state_fails_closed(app, owner, monkeypatch, model_l_open):
    def broken(*_a, **_k):
        raise sa.exc.OperationalError("SELECT", {}, Exception("down"))
    monkeypatch.setattr(P, "current", broken)
    assert P.owner_state(owner.id, erasure_pending=False) is None
    assert _decide(owner.id, T0) == L.STATE_UNKNOWN


def test_erasure_pending_is_the_stores_fact_and_a_caller_can_only_add_to_it(app, owner,
                                                                            model_l_open):
    # Final authority binding S3: erasure-pending is derived from the store (a
    # retired subject whose vendor erasure is not terminal); a caller may add a
    # fact of its own but can never clear the store's.
    P.record_notice(owner.id, NOTICE, now=T0)
    assert _decide(owner.id, T0 + timedelta(hours=1), erasure_pending=True) == L.ERASURE_PENDING
    assert _decide(owner.id, T0 + timedelta(hours=1)) == L.ELIGIBLE  # synthetic-open only
    assert P.owner_state(owner.id) == P.owner_state(owner.id, erasure_pending=False)


def test_source_notice_is_unapproved_so_every_notice_write_refuses(app, owner):
    assert L.MODEL_L_NOTICE_VERSION is None
    for version in (None, "", NOTICE, MODEL_C_NOTICE):
        with pytest.raises(P.NoticeNotApproved):
            P.record_notice(owner.id, version, now=T0)
    assert ProductAnalyticsPreference.query.count() == 0


# --- objection ------------------------------------------------------------------


def test_objection_persists_across_sessions_and_devices(app, owner):
    owner_id = owner.id
    assert P.object_to_analytics(owner_id, now=T0) == {
        "contract_version": 1, "objected": True, "revision": 1}
    _fresh_session()
    row = P.current(owner_id)
    assert row.objected_at == T0 and row.revision == 1
    assert set(ProductAnalyticsPreference.__table__.columns.keys()) == {
        "user_id", "objected_at", "objection_cleared_at", "notice_version",
        "notice_effective_at", "revision", "updated_at",
        "subject", "subject_issued_at", "vendor_exposed_at", "generation"}  # account-keyed, no device key


def test_objection_is_idempotent_and_keeps_the_first_instant(app, owner):
    P.object_to_analytics(owner.id, now=T0)
    assert P.object_to_analytics(owner.id, now=T0 + timedelta(days=3))["revision"] == 1
    assert P.current(owner.id).objected_at == T0


def test_objection_outranks_every_grant_including_model_c(app, client, owner, model_l_open):
    P.record_notice(owner.id, NOTICE, now=T0)
    consent.grant(owner.id, MODEL_C_NOTICE, now=T0)
    P.object_to_analytics(owner.id, now=T0 + timedelta(hours=1))
    state = P.owner_state(owner.id, erasure_pending=False)
    assert L.decide(EVENT, state, occurred_at=T0 + timedelta(hours=2), source="server",
                    raw_retention_days=60, model_c_granted=True) == L.OBJECTED
    assert consent.is_valid(consent.current(owner.id))              # Model C row untouched


def test_lifting_an_objection_is_prospective(app, owner, model_l_open):
    P.record_notice(owner.id, NOTICE, now=T0)
    P.object_to_analytics(owner.id, now=T0 + timedelta(days=1))
    assert _decide(owner.id, T0 + timedelta(days=2)) == L.OBJECTED
    lifted = T0 + timedelta(days=5)
    assert P.clear_objection(owner.id, now=lifted)["objected"] is False
    assert _decide(owner.id, T0 + timedelta(days=3)) == L.RETROACTIVE  # during the objection
    assert _decide(owner.id, lifted + timedelta(seconds=1)) == L.ELIGIBLE
    assert P.clear_objection(owner.id, now=lifted + timedelta(days=1))["revision"] == 3


def test_clearing_with_nothing_recorded_creates_no_row(app, owner):
    assert P.clear_objection(owner.id, now=T0) == {"contract_version": 1, "objected": False,
                                                   "revision": 0}
    assert ProductAnalyticsPreference.query.count() == 0


# --- notice version ---------------------------------------------------------------


def test_notice_is_version_bound_and_never_retroactive(app, owner, model_l_open, monkeypatch):
    assert P.record_notice(owner.id, NOTICE, now=T0)["revision"] == 1
    assert P.record_notice(owner.id, NOTICE, now=T0 + timedelta(days=9))["revision"] == 1
    assert P.current(owner.id).notice_effective_at == T0           # same version keeps instant
    assert _decide(owner.id, T0 - timedelta(seconds=1)) == L.RETROACTIVE
    assert _decide(owner.id, T0) == L.ELIGIBLE
    # A new approved version supersedes: the old acknowledgement no longer counts,
    # and the new one is effective only from its own recording instant.
    monkeypatch.setattr(L, "MODEL_L_NOTICE_VERSION", "model-l-synthetic-notice-v2")
    assert _decide(owner.id, T0 + timedelta(days=10)) == L.NOTICE_NOT_EFFECTIVE
    with pytest.raises(P.NoticeNotApproved):
        P.record_notice(owner.id, NOTICE, now=T0 + timedelta(days=10))   # stale version
    v2 = T0 + timedelta(days=11)
    assert P.record_notice(owner.id, "model-l-synthetic-notice-v2", now=v2)["revision"] == 2
    assert _decide(owner.id, v2 - timedelta(seconds=1)) == L.RETROACTIVE
    assert _decide(owner.id, v2) == L.ELIGIBLE


def test_recording_a_notice_never_lifts_an_objection(app, owner, model_l_open):
    P.object_to_analytics(owner.id, now=T0)
    P.record_notice(owner.id, NOTICE, now=T0 + timedelta(days=1))
    assert _decide(owner.id, T0 + timedelta(days=2)) == L.OBJECTED


# --- concurrency (compare-and-set) --------------------------------------------------


def test_compare_and_set_refuses_a_stale_settings_write(app, owner):
    first = P.object_to_analytics(owner.id, expected_revision=0, now=T0)
    with pytest.raises(P.PreferenceConflict) as conflict:
        P.clear_objection(owner.id, expected_revision=0, now=T0 + timedelta(minutes=1))
    assert conflict.value.current_revision == 1
    assert P.current(owner.id).objected_at == T0                   # not overwritten
    assert P.clear_objection(owner.id, expected_revision=first["revision"],
                             now=T0 + timedelta(minutes=2))["revision"] == 2
    with pytest.raises(P.PreferenceConflict):
        P.object_to_analytics(owner.id, expected_revision=1)


def test_a_failed_write_rolls_back(app, owner, monkeypatch):
    owner_id = owner.id
    P.object_to_analytics(owner_id, now=T0)
    with monkeypatch.context() as patch:
        patch.setattr(db.session, "commit", lambda: (_ for _ in ()).throw(RuntimeError("x")))
        with pytest.raises(RuntimeError):
            P.clear_objection(owner_id, now=T0 + timedelta(days=1))
    _fresh_session()
    row = P.current(owner_id)
    assert row.objected_at == T0 and row.revision == 1


# --- isolation, erasure, Model C compatibility ----------------------------------------


def test_owner_isolation(app, owner, other, model_l_open):
    P.object_to_analytics(owner.id, now=T0)
    P.record_notice(other.id, NOTICE, now=T0)
    assert P.current(other.id).objected_at is None
    assert P.current(owner.id).notice_version is None
    assert _decide(other.id, T0 + timedelta(hours=1)) == L.ELIGIBLE
    assert _decide(owner.id, T0 + timedelta(hours=1)) == L.OBJECTED
    with pytest.raises(P.PreferenceConflict):
        P.clear_objection(other.id, expected_revision=0)            # other's revision is 1


def test_account_erasure_deletes_the_owner_state_only(app, owner, other):
    from app.cli import _purge_user
    P.object_to_analytics(owner.id, now=T0)
    P.object_to_analytics(other.id, now=T0)
    counts = _purge_user(db.session.get(User, owner.id))
    db.session.commit()
    assert counts.get(TABLE) == 1
    assert P.current(owner.id) is None and P.current(other.id) is not None


def test_model_c_is_unchanged_by_every_preference_write(app, client, owner):
    consent.grant(owner.id, MODEL_C_NOTICE, now=T0)
    row = consent.current(owner.id)
    before = (row.status, row.generation, row.subject, row.grant_id, row.notice_version,
              row.expires_at, consent.view(row, T0)["status"])
    outbox = ProductAnalyticsOutbox.query.count()
    P.object_to_analytics(owner.id, now=T0 + timedelta(hours=1))
    P.clear_objection(owner.id, now=T0 + timedelta(hours=2))
    row = consent.current(owner.id)
    assert (row.status, row.generation, row.subject, row.grant_id, row.notice_version,
            row.expires_at, consent.view(row, T0)["status"]) == before
    assert ProductAnalyticsOutbox.query.count() == outbox
    assert ProductAnalyticsErasure.query.count() == 0


def test_an_objection_creates_no_model_c_row_for_a_never_opted_in_owner(app, owner):
    P.object_to_analytics(owner.id, now=T0)
    assert consent.current(owner.id) is None
    assert consent.view(None)["status"] == "not_granted"


def test_model_c_withdrawal_and_grant_never_touch_the_preference(app, client, owner):
    P.object_to_analytics(owner.id, now=T0)
    consent.grant(owner.id, MODEL_C_NOTICE, now=T0 + timedelta(hours=1))
    consent.withdraw(owner.id, now=T0 + timedelta(hours=2))
    row = P.current(owner.id)
    assert row.objected_at == T0 and row.revision == 1


# --- activation boundary ------------------------------------------------------------------


def test_runtime_importers_of_the_store_are_exactly_the_closed_wiring():
    # Final authority binding S3-S5: the store is wired, closed. Only these
    # modules may import it (owner purge, emit, dispatch, retention, Settings).
    importers = []
    for path in (ROOT / "app").rglob("*.py"):
        if path.name == "preference.py" or "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [a.name for a in node.names]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(n == "preference" or n.endswith("product_analytics.preference")
                   for n in names):
                importers.append(path.relative_to(ROOT).as_posix())
    assert sorted(set(importers)) == [
        "app/blueprints/mobile_analytics_preference.py", "app/cli.py",
        "app/services/product_analytics/dispatch.py", "app/services/product_analytics/emit.py",
        "app/services/product_analytics/fence.py",      # Phase 2 restriction replay
        "app/services/product_analytics/restore.py", "app/services/product_analytics/retention.py"]


def test_store_has_no_network_flag_or_request_channel():
    tree = ast.parse((ROOT / "app/services/product_analytics/preference.py").read_text())
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imported |= {a.name for node in ast.walk(tree) if isinstance(node, ast.Import)
                 for a in node.names}
    assert imported <= {"datetime", "uuid", "sqlalchemy.exc", "app.extensions", "app.models",
                        "app.services.product_analytics"}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not names & {"request", "current_app", "os", "environ", "g"}


def test_capture_stays_off(app):
    from app.services.product_analytics import FLAG
    assert app.config.get(FLAG) in (False, None, 0, "0")
    assert L.MODEL_L_AVAILABLE is False and L.MODEL_L_EVENTS == frozenset()


# --- review P3 hardening ------------------------------------------------------------


def test_upgrade_refuses_a_table_with_drifted_nullability(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'nullable.db'}")
    try:
        with engine.begin() as connection:
            connection.execute(sa.text("CREATE TABLE user (id INTEGER PRIMARY KEY)"))
            connection.execute(sa.text(
                f"CREATE TABLE {TABLE} (user_id INTEGER NOT NULL PRIMARY KEY REFERENCES user(id) "
                "ON DELETE CASCADE, objected_at DATETIME, objection_cleared_at DATETIME, "
                "notice_version VARCHAR(40), notice_effective_at DATETIME, revision INTEGER, "
                "updated_at DATETIME NOT NULL, "
                "CONSTRAINT ck_product_analytics_preference_revision CHECK (revision >= 1), "
                "CONSTRAINT ck_product_analytics_preference_notice CHECK "
                "((notice_version IS NULL) = (notice_effective_at IS NULL)))"))
            with pytest.raises(RuntimeError, match="schema mismatch"):
                _run(connection, _migration().upgrade)
    finally:
        engine.dispose()


def test_an_aware_event_time_refuses_instead_of_raising(model_l_open):
    from datetime import timezone
    owner = L.OwnerState(False, NOTICE, T0, False)
    aware = (T0 + timedelta(days=1)).replace(tzinfo=timezone.utc)
    assert L.decide(EVENT, owner, occurred_at=aware, source="server",
                    raw_retention_days=60) == L.RETROACTIVE


def test_unreadable_state_rolls_back_the_session(app, owner, monkeypatch):
    rolled = []
    def broken(*_a, **_k):
        raise sa.exc.OperationalError("SELECT", {}, Exception("down"))
    monkeypatch.setattr(P, "current", broken)
    monkeypatch.setattr(db.session, "rollback", lambda: rolled.append(True))
    assert P.owner_state(owner.id, erasure_pending=False) is None and rolled == [True]


def test_a_missing_owner_is_an_integrity_error_not_a_conflict(app):
    with pytest.raises(sa.exc.IntegrityError):
        P.object_to_analytics(987654, now=T0)
