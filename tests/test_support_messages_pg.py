"""Support MVP on disposable PostgreSQL: concurrent same-key submissions.

SQLite has no concurrent writers, so the ``IntegrityError`` -> replay branch of
``support_inbox.submit`` is proven here against a real unique constraint:
two connections of the same owner, same Idempotency-Key and same body both
miss the key, both INSERT, PostgreSQL makes the second wait for the first and
then refuses it on ``uq_support_message_owner_key``, and the loser answers the
winner's ORIGINAL receipt. Exactly one durable row exists afterwards. A
different body under the same key is a conflict, never a second row.

    FITX_PG_CONCURRENCY_TEST=1 PG_TEST_DATABASE_URL=postgresql://... \\
        python -m pytest -m pg_concurrency tests/test_support_messages_pg.py

Synthetic owners only; nothing reaches a provider.
"""
import os
import threading
import time

import pytest
import sqlalchemy as sa

pytestmark = pytest.mark.pg_concurrency

if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip(
        "set FITX_PG_CONCURRENCY_TEST=1 with a disposable PG_TEST_DATABASE_URL",
        allow_module_level=True,
    )

BODY = {"category": "issue", "message": "Coach kept failing after I sent a message.",
        "locale": "en"}
KEY = "support:" + "c" * 32


@pytest.fixture
def pg_app():
    url = os.environ.get("PG_TEST_DATABASE_URL", "")
    if not url.startswith(("postgresql://", "postgresql+psycopg2://")):
        pytest.skip("PG_TEST_DATABASE_URL must name a disposable PostgreSQL database")
    probe = sa.create_engine(url)
    try:
        with probe.connect() as connection:
            connection.execute(sa.text("SELECT 1"))
    except Exception:
        pytest.skip("disposable PostgreSQL database is not reachable")
    finally:
        probe.dispose()

    from flask import Flask
    from app.extensions import db

    app = Flask("support-messages-pg-race")
    app.config.update(
        TESTING=True, SECRET_KEY="disposable-pg-support",
        SQLALCHEMY_DATABASE_URI=url, SQLALCHEMY_TRACK_MODIFICATIONS=False)
    db.init_app(app)
    with app.app_context():
        with db.engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE IF EXISTS activity_clap")
        db.drop_all()
        db.create_all()
    try:
        yield app
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()
            db.drop_all()


def _owner(app, name):
    from app.extensions import db
    from app.models import User
    with app.app_context():
        user = User(username=name, email=f"{name}@example.invalid", cognito_sub=f"sub-{name}")
        db.session.add(user)
        db.session.commit()
        return user.id


def _race(app, monkeypatch, submissions):
    """Run ``submissions`` [(owner, key, body)] at once, every one past the
    pre-insert lookup before any of them inserts."""
    from app.extensions import db
    from app.services import support_inbox

    gate = threading.Barrier(len(submissions), timeout=20)
    real_find = support_inbox._find
    first_lookup = threading.local()

    def lookup_then_wait(owner_id, key_digest):
        found = real_find(owner_id, key_digest)
        if not getattr(first_lookup, "done", False):
            first_lookup.done = True
            gate.wait()
        return found
    monkeypatch.setattr(support_inbox, "_find", lookup_then_wait)

    results = [None] * len(submissions)

    def run(index, owner, key, body):
        with app.app_context():
            try:
                results[index] = support_inbox.submit(owner, key, support_inbox.parse(body))
            except Exception as error:      # surfaced to the assertions
                results[index] = error
            finally:
                db.session.remove()

    threads = [threading.Thread(target=run, args=(index, *submission))
               for index, submission in enumerate(submissions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not any(thread.is_alive() for thread in threads)
    return results


def _rows(app, owner):
    from app.models import SupportMessage
    with app.app_context():
        return SupportMessage.query.filter_by(user_id=owner).all()


def test_concurrent_same_key_same_body_commits_one_message_and_replays_it(pg_app, monkeypatch):
    owner = _owner(pg_app, "support_race")
    results = _race(pg_app, monkeypatch, [(owner, KEY, BODY), (owner, KEY, BODY)])

    assert not any(isinstance(result, Exception) for result in results), results
    assert {result.reference for result in results} == {results[0].reference}
    assert {result.accepted_at for result in results} == {results[0].accepted_at}
    # One won the INSERT; the other hit the unique key and replayed it.
    assert sorted(result.replayed for result in results) == [False, True]
    rows = _rows(pg_app, owner)
    assert len(rows) == 1
    assert rows[0].reference == results[0].reference
    assert rows[0].message == BODY["message"]


def test_concurrent_same_key_different_body_is_one_message_and_one_conflict(pg_app,
                                                                            monkeypatch):
    from app.services import support_inbox
    owner = _owner(pg_app, "support_race_conflict")
    other = dict(BODY, message="A different message under the same key.")
    results = _race(pg_app, monkeypatch, [(owner, KEY, BODY), (owner, KEY, other)])

    conflicts = [r for r in results if isinstance(r, support_inbox.IdempotencyConflict)]
    receipts = [r for r in results if isinstance(r, support_inbox.Receipt)]
    assert len(conflicts) == 1 and len(receipts) == 1, results
    assert receipts[0].replayed is False
    rows = _rows(pg_app, owner)
    assert len(rows) == 1 and rows[0].reference == receipts[0].reference


def test_the_same_key_of_two_owners_is_two_messages(pg_app, monkeypatch):
    first = _owner(pg_app, "support_race_a")
    second = _owner(pg_app, "support_race_b")
    results = _race(pg_app, monkeypatch, [(first, KEY, BODY), (second, KEY, BODY)])

    assert [result.replayed for result in results] == [False, False], results
    assert results[0].reference != results[1].reference
    assert len(_rows(pg_app, first)) == 1 and len(_rows(pg_app, second)) == 1


def test_concurrent_hold_and_erasure_never_leave_a_half_hold(pg_app, monkeypatch):
    """Support founder receipt 10: a hold and an earlier erasure of the same
    account race on the owner's real advisory lock. Whatever wins, the message
    is erased, the erasure leaves its locator, and the hold either copied its
    scoped evidence (which survives) or found nothing (and copied nothing)."""
    from app.extensions import db
    from app.models import SupportErasureLocator, SupportLegalHold
    from app.services import support_inbox

    owner = _owner(pg_app, "support_hold_race")
    real_authority = support_inbox._owner_authority
    outcomes = []
    for round_ in range(8):
        with pg_app.app_context():
            receipt = support_inbox.submit(owner, f"support:hold-race-{round_:02d}-key",
                                           support_inbox.parse(BODY))
            db.session.remove()
        gate = threading.Barrier(2, timeout=20)
        # Alternate the winner: the other side reaches the real lock 0.3 s later.
        # Rounds 0-3 erase the account's messages, 4-7 the one message.
        late = "hold" if round_ % 2 else "erase"
        by_reference = round_ >= 4

        def at_the_lock(owner_id):
            gate.wait()
            if threading.current_thread().name == late:
                time.sleep(0.3)
            return real_authority(owner_id)
        monkeypatch.setattr(support_inbox, "_owner_authority", at_the_lock)
        results = {}

        def hold():
            with pg_app.app_context():
                try:
                    results["hold"] = support_inbox.place_hold(
                        receipt.reference, matter=f"M-{round_}", legal_basis="claim",
                        reviewer="legal owner", release_trigger="closed", fields=["message"])
                except Exception as error:
                    results["hold"] = error
                finally:
                    db.session.remove()

        def erase():
            with pg_app.app_context():
                try:
                    results["erase"] = (support_inbox.erase(receipt.reference) if by_reference
                                        else support_inbox.erase_owner(owner))
                except Exception as error:
                    results["erase"] = error
                finally:
                    db.session.remove()

        threads = [threading.Thread(target=hold, name="hold"),
                   threading.Thread(target=erase, name="erase")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert not any(thread.is_alive() for thread in threads)
        assert not isinstance(results["erase"], Exception), results
        assert not isinstance(results["hold"], Exception), results
        assert results["erase"]["erased"] == [receipt.reference]
        with pg_app.app_context():
            held = SupportLegalHold.query.filter_by(reference=receipt.reference).all()
            if results["hold"] is None:
                assert held == []
            else:
                assert [h.id for h in held] == [results["hold"]]
                assert held[0].evidence == {"reference": receipt.reference,
                                            "message": BODY["message"]}
            assert _rows(pg_app, owner) == []
            outcomes.append(results["hold"] is not None)
            db.session.remove()
    # Hold first (evidence survives the erasure) and erasure first (the late
    # hold finds nothing) both happened.
    assert outcomes == [True, False] * 4
    with pg_app.app_context():
        assert SupportErasureLocator.query.count() == 8


@pytest.mark.parametrize("ddl", [
    'ALTER TABLE support_legal_hold ADD CONSTRAINT fk_probe FOREIGN KEY (id) REFERENCES "user"(id)',
    'ALTER TABLE support_erasure_locator ADD CONSTRAINT fk_probe FOREIGN KEY (id) REFERENCES "user"(id)',
    "ALTER TABLE support_erasure_locator DROP CONSTRAINT ck_support_locator_reason",
    "DROP INDEX ix_support_locator_digest",
])
def test_the_migration_refuses_hold_or_locator_tables_that_could_not_outlive_the_account(
        pg_app, ddl):
    """Migration 61e59cfd56b0 ``_verify``: an owner FK would cascade the
    evidence away with the account; the locator CHECK and index are pinned."""
    import importlib.util
    from pathlib import Path
    from app.extensions import db
    path = Path(__file__).resolve().parents[1] / "migrations/versions/61e59cfd56b0_support_message_store.py"
    spec = importlib.util.spec_from_file_location("support_migration_61e59cfd56b0", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    from app.db_init import drop_later_columns
    with pg_app.app_context():
        # The shipped revision pins its own columns: a create_all-first schema
        # gets the fresh-boot replay first (app/db_init.py), as a boot does.
        with db.engine.begin() as connection:
            drop_later_columns(connection, {"support_message"})
        migration._verify(sa.inspect(db.engine))                   # the model schema passes
        with db.engine.begin() as connection:
            connection.exec_driver_sql(ddl)
        with pytest.raises(RuntimeError, match="schema mismatch"):
            migration._verify(sa.inspect(db.engine))


def test_two_concurrent_erasures_of_one_message_erase_it_once(pg_app, monkeypatch):
    """The loser re-reads under the owner lock and finds nothing: one result,
    one None, one locator, never an error from deleting a deleted row."""
    from app.extensions import db
    from app.models import SupportErasureLocator
    from app.services import support_inbox

    owner = _owner(pg_app, "support_erase_race")
    with pg_app.app_context():
        receipt = support_inbox.submit(owner, "support:erase-race-key-0001",
                                       support_inbox.parse(BODY))
        db.session.remove()
    gate = threading.Barrier(2, timeout=20)
    real_authority = support_inbox._owner_authority

    def at_the_lock(owner_id):
        gate.wait()
        if threading.current_thread().name == "second":
            time.sleep(0.3)
        return real_authority(owner_id)
    monkeypatch.setattr(support_inbox, "_owner_authority", at_the_lock)
    results = {}

    def erase(name):
        with pg_app.app_context():
            try:
                results[name] = support_inbox.erase(receipt.reference)
            except Exception as error:
                results[name] = error
            finally:
                db.session.remove()

    threads = [threading.Thread(target=erase, args=(name,), name=name)
               for name in ("first", "second")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not any(thread.is_alive() for thread in threads)
    assert results["first"]["erased"] == [receipt.reference], results
    assert results["second"] is None, results
    with pg_app.app_context():
        assert SupportErasureLocator.query.count() == 1
        assert _rows(pg_app, owner) == []


def test_fd4_expand_preserves_preupgrade_support_receipt(pg_app):
    from importlib import import_module

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from app.extensions import db
    from app.models import SupportMessage
    from app.services import support_inbox

    migration = import_module("migrations.versions.b4e32c7d9a61_support_health_consent")
    owner = _owner(pg_app, "support_fd4_upgrade")
    with pg_app.app_context():
        fields = support_inbox.parse(BODY)
        original = support_inbox.submit(owner, KEY, fields)
        db.session.remove()

        with db.engine.begin() as connection, Operations.context(
            MigrationContext.configure(connection)
        ):
            connection.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
            migration.downgrade()
            assert "health_consent_version" not in {
                column["name"] for column in sa.inspect(connection).get_columns("support_message")
            }
            migration.upgrade()
            migration.upgrade()  # create_all-first path verifies the existing column

        row = SupportMessage.query.one()
        assert row.health_consent_version is None
        replay = support_inbox.submit(owner, KEY, fields)
        assert replay.replayed
        assert (replay.reference, replay.accepted_at) == (original.reference, original.accepted_at)

        consent_fields = support_inbox.parse(
            dict(BODY, health_consent=support_inbox.HEALTH_CONSENT_VERSION)
        )
        with pytest.raises(support_inbox.IdempotencyConflict):
            support_inbox.submit(owner, KEY, consent_fields)
        support_inbox.submit(owner, "support:fd4-new-submission", consent_fields)
        db.session.remove()

        with pytest.raises(RuntimeError, match="would lose recorded health consents"):
            with db.engine.begin() as connection, Operations.context(
                MigrationContext.configure(connection)
            ):
                connection.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
                migration.downgrade()
