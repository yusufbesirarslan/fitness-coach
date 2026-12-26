"""Release A2 on real PostgreSQL: the production upgrade 61e59cfd56b0 -> b4e32c7d9a61
and the fresh-database boot, with the shipped Support store revision unchanged.

* A database built by the real Alembic history at 61e59cfd56b0 (production's
  head while 286a74dd serves), holding a Support message, is brought to the
  FD-4 head by the real ``flask release-prepare``: the row is unchanged, the
  new column is nullable VARCHAR(40) and NULL, and a second run is a no-op.
  The fresh-boot column drop is never reached on that path.
* A fresh empty database booted by the self-migrating app reaches the same
  head and column; a later boot of that database keeps a recorded consent.

Gating: ``pg_concurrency`` marker, ``FITX_PG_CONCURRENCY_TEST=1`` and a
disposable ``PG_TEST_DATABASE_URL``. Never point it at a database you care about.
"""
import os
from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa

pytestmark = pytest.mark.pg_concurrency
if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip("requires disposable PostgreSQL", allow_module_level=True)

from tests.test_r6_dual_revision_pg import (  # noqa: E402,F401 - pg_url is a fixture
    _boot_active, _boot_tool, _dispose, _versions, pg_url,
)

SUPPORT_STORE = "61e59cfd56b0"
FD4 = "b4e32c7d9a61"
HEAD = "d4b7e19c5a26"  # mobile session proven generation follows V12-10
COLUMN = "health_consent_version"
MESSAGE_COLUMNS = ("id", "user_id", "reference", "key_digest", "payload_digest", "category",
                   "locale", "message", "diagnostics", "status", "created_at",
                   "last_substantive_at", "retain_until")


def _engine(url):
    return sa.create_engine(url, poolclass=sa.pool.NullPool)


def _refuse_fresh_drop(monkeypatch):
    from app import db_init

    def refuse(*_args, **_kwargs):
        raise AssertionError("an existing database reached the fresh-boot column drop")

    monkeypatch.setattr(db_init, "drop_later_columns", refuse)


def _release_prepare(monkeypatch):
    tool = _boot_tool(monkeypatch)
    try:
        return tool.test_cli_runner().invoke(args=["release-prepare"])
    finally:
        _dispose(tool)


def _upgrade_to(monkeypatch, revision):
    import flask_migrate
    tool = _boot_tool(monkeypatch)
    try:
        with tool.app_context():
            flask_migrate.upgrade(revision=revision)
    finally:
        _dispose(tool)


def _seed_message(url, *, consent=None, with_column=False):
    now = datetime(2026, 12, 8, 12, 0, 0)
    engine = _engine(url)
    try:
        with engine.begin() as c:
            owner = c.execute(sa.text(
                'INSERT INTO "user" (username, email, cognito_sub, referral_code) '
                "VALUES ('a2_owner', 'a2_owner@example.com', 'sub-a2-owner', 'A2OWNER0001') "
                "RETURNING id")).scalar()
            extra = f", {COLUMN}" if with_column else ""
            value = ", :consent" if with_column else ""
            c.execute(sa.text(
                "INSERT INTO support_message (user_id, reference, key_digest, payload_digest, "
                "category, locale, message, diagnostics, status, created_at, "
                f"last_substantive_at, retain_until{extra}) VALUES (:u, 'A2REF00001', :k, :p, "
                "'help', 'tr', 'synthetic support message', NULL, 'new', :t, :t, :r"
                f"{value})"),
                {"u": owner, "k": "k" * 64, "p": "p" * 64, "t": now,
                 "r": now + timedelta(days=365), "consent": consent})
    finally:
        engine.dispose()


def _rows(url):
    engine = _engine(url)
    try:
        with engine.connect() as c:
            return [tuple(r) for r in c.execute(sa.text(
                "SELECT " + ", ".join(MESSAGE_COLUMNS) + " FROM support_message ORDER BY id"))]
    finally:
        engine.dispose()


def _column(url):
    engine = _engine(url)
    try:
        with engine.connect() as c:
            return c.execute(sa.text(
                "SELECT data_type, character_maximum_length, is_nullable "
                "FROM information_schema.columns WHERE table_name = 'support_message' "
                "AND column_name = :c"), {"c": COLUMN}).one_or_none()
    finally:
        engine.dispose()


def _consents(url):
    engine = _engine(url)
    try:
        with engine.connect() as c:
            return c.execute(sa.text(
                f"SELECT {COLUMN} FROM support_message ORDER BY id")).scalars().all()
    finally:
        engine.dispose()


def test_production_support_store_upgrades_to_fd4_keeping_every_row(pg_url, monkeypatch):
    _upgrade_to(monkeypatch, SUPPORT_STORE)
    assert _versions(pg_url) == [SUPPORT_STORE]
    assert _column(pg_url) is None
    _seed_message(pg_url)
    before = _rows(pg_url)
    assert len(before) == 1

    _refuse_fresh_drop(monkeypatch)
    result = _release_prepare(monkeypatch)
    assert result.exit_code == 0, result.output
    assert _versions(pg_url) == [HEAD]
    assert _column(pg_url) == ("character varying", 40, "YES")
    assert _rows(pg_url) == before
    assert _consents(pg_url) == [None]

    again = _release_prepare(monkeypatch)   # idempotent
    assert again.exit_code == 0, again.output
    assert _versions(pg_url) == [HEAD]
    assert _rows(pg_url) == before


def test_fresh_postgres_boot_reaches_fd4_and_a_later_boot_keeps_consents(pg_url, monkeypatch):
    _dispose(_boot_active(monkeypatch))
    assert _versions(pg_url) == [HEAD]
    assert _column(pg_url) == ("character varying", 40, "YES")

    _seed_message(pg_url, consent="support-health-v1", with_column=True)
    _refuse_fresh_drop(monkeypatch)
    _dispose(_boot_active(monkeypatch))     # existing-database path
    assert _versions(pg_url) == [HEAD]
    assert _consents(pg_url) == ["support-health-v1"]
