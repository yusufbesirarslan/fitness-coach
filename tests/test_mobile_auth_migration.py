import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from app.extensions import db
from app.models import (
    MobileAccessCredential,
    MobileAuthSession,
    MobileRefreshCredential,
)


MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / 'migrations'
    / 'versions'
    / 'c7d8e9f0a1b2_add_mobile_auth_sessions.py'
)
TABLES = {
    'mobile_auth_session',
    'mobile_access_credential',
    'mobile_refresh_credential',
}


def _load_migration():
    spec = importlib.util.spec_from_file_location('mobile_auth_migration', MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, operation):
    with engine.begin() as connection:
        connection.execute(sa.text(
            'CREATE TABLE IF NOT EXISTS user (id INTEGER PRIMARY KEY)'))
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            operation()


def _model_columns(model):
    return {column.name for column in model.__table__.columns}


def test_migration_creates_model_equivalent_tables_on_fresh_database(tmp_path):
    migration = _load_migration()
    database_path = tmp_path / 'mobile-fresh.db'
    engine = sa.create_engine(f'sqlite:///{database_path}')

    _run(engine, migration.upgrade)

    inspector = sa.inspect(engine)
    assert TABLES <= set(inspector.get_table_names())
    assert {column['name'] for column in inspector.get_columns(
        'mobile_auth_session')} == _model_columns(MobileAuthSession) - {
            'used_generation', 'used_at'}  # added by d4b7e19c5a26
    assert {column['name'] for column in inspector.get_columns(
        'mobile_access_credential')} == _model_columns(MobileAccessCredential)
    assert {column['name'] for column in inspector.get_columns(
        'mobile_refresh_credential')} == _model_columns(MobileRefreshCredential) - {
            'repeat_key_hash'}
    engine.dispose()


def test_migration_is_idempotent_over_create_all_schema(app):
    migration = _load_migration()

    _run(db.engine, migration.upgrade)
    _run(db.engine, migration.upgrade)

    assert TABLES <= set(sa.inspect(db.engine).get_table_names())


def test_migration_fails_closed_on_incompatible_existing_table(tmp_path):
    migration = _load_migration()
    database_path = tmp_path / 'mobile-bad.db'
    engine = sa.create_engine(f'sqlite:///{database_path}')
    with engine.begin() as connection:
        connection.execute(sa.text(
            'CREATE TABLE mobile_auth_session (id INTEGER PRIMARY KEY)'))

    with pytest.raises(RuntimeError, match='incompatible'):
        _run(engine, migration.upgrade)
    engine.dispose()


def test_migration_fails_closed_on_wrong_named_index_shape(tmp_path):
    migration = _load_migration()
    database_path = tmp_path / 'mobile-wrong-index.db'
    engine = sa.create_engine(f'sqlite:///{database_path}')
    _run(engine, migration.upgrade)
    with engine.begin() as connection:
        connection.execute(sa.text(
            'DROP INDEX uq_mobile_access_credential_hash'))
        connection.execute(sa.text(
            'CREATE INDEX uq_mobile_access_credential_hash '
            'ON mobile_access_credential (generation)'))

    with pytest.raises(RuntimeError, match='wrong columns or uniqueness'):
        _run(engine, migration.upgrade)
    engine.dispose()


def test_migration_downgrade_removes_only_additive_mobile_tables(tmp_path):
    migration = _load_migration()
    database_path = tmp_path / 'mobile-down.db'
    engine = sa.create_engine(f'sqlite:///{database_path}')
    _run(engine, migration.upgrade)

    _run(engine, migration.downgrade)

    inspector = sa.inspect(engine)
    assert not (TABLES & set(inspector.get_table_names()))
    assert inspector.has_table('user')
    engine.dispose()


def _load_repeat_key():
    path = MIGRATION_PATH.with_name('d4b7e19c5a26_mobile_auth_repeat_key.py')
    spec = importlib.util.spec_from_file_location('repeat_key_migration', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _column_names(engine, table):
    return {column['name'] for column in sa.inspect(engine).get_columns(table)}


def test_repeat_key_columns_are_nullable_reentrant_and_reversible(tmp_path):
    base, migration = _load_migration(), _load_repeat_key()
    assert (migration.revision, migration.down_revision) == (
        'd4b7e19c5a26', '8cd4850fe042')
    assert migration.expand_contract == 'expand'
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'repeat.db'}")
    _run(engine, base.upgrade)
    before = {table: _column_names(engine, table) for table in TABLES}
    with engine.begin() as connection:
        connection.execute(sa.text('INSERT INTO user (id) VALUES (1)'))
        connection.execute(sa.text(
            "INSERT INTO mobile_auth_session (id, family_id, user_id, "
            "cognito_username, cognito_sub, absolute_expires_at, version, "
            "created_at, last_used_at, updated_at) VALUES (1, 'f', 1, 'u', 's', "
            "'2026-01-08', 3, '2026-01-01', '2026-01-01', '2026-01-01')"))
        connection.execute(sa.text(
            "INSERT INTO mobile_refresh_credential (id, session_id, "
            "credential_hash, generation, issued_at, expires_at) VALUES "
            "(1, 1, 'h', 0, '2026-01-01', '2026-01-08')"))

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)

    assert _column_names(engine, 'mobile_auth_session') == _model_columns(
        MobileAuthSession)
    assert _column_names(engine, 'mobile_refresh_credential') == _model_columns(
        MobileRefreshCredential)
    with engine.connect() as connection:
        assert connection.execute(sa.text(
            'SELECT version, used_generation, used_at FROM mobile_auth_session'
        )).one() == (3, None, None)
        assert connection.execute(sa.text(
            'SELECT credential_hash, repeat_key_hash FROM mobile_refresh_credential'
        )).one() == ('h', None)
    _run(engine, migration.downgrade)
    assert {table: _column_names(engine, table) for table in TABLES} == before
    engine.dispose()


@pytest.mark.parametrize('column', [
    'repeat_key_hash INTEGER', 'repeat_key_hash VARCHAR(32)',
    "repeat_key_hash VARCHAR(64) NOT NULL DEFAULT ''",
    "repeat_key_hash VARCHAR(64) DEFAULT 'x'", 'repeat_key_hash CHAR(64)',
    'repeat_key_hash TEXT'])
def test_repeat_key_refuses_a_mismatched_column(tmp_path, column):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'repeat-bad.db'}")
    with engine.begin() as connection:
        connection.execute(sa.text(
            'CREATE TABLE mobile_auth_session (id INTEGER PRIMARY KEY)'))
        connection.execute(sa.text(
            'CREATE TABLE mobile_refresh_credential '
            f'(id INTEGER PRIMARY KEY, {column})'))
    with pytest.raises(RuntimeError, match='schema mismatch'):
        _run(engine, _load_repeat_key().upgrade)
    engine.dispose()
