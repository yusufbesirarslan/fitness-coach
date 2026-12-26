"""Disposable-PostgreSQL concurrency coverage for mobile refresh rotation.

Two requests may renew the provider token from the same phase-one snapshot, but
only one phase-two transaction may persist its provider material and child.
"""

import calendar
import importlib.util
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from flask import Flask
import sqlalchemy as sa

from app.extensions import db
from app.models import (
    MobileAccessCredential, MobileAuthSession, MobileRefreshCredential, User,
)
from app.services import (
    account_recovery, ai_gate, cognito_jwt, cognito_service, mobile_auth,
    session_store,
)


pytestmark = pytest.mark.pg_concurrency

if os.environ.get("FITX_PG_CONCURRENCY_TEST") != "1":
    pytest.skip(
        "set FITX_PG_CONCURRENCY_TEST=1 with a disposable PG_TEST_DATABASE_URL",
        allow_module_level=True,
    )


NOW = datetime(2026, 7, 29, 10)


@pytest.fixture
def pg_app(monkeypatch):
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

    app = Flask("mobile-auth-pg-race")
    app.config.update(
        TESTING=True,
        SECRET_KEY="disposable-pg-mobile-auth-test",
        SQLALCHEMY_DATABASE_URI=url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MOBILE_AUTH_ACCESS_TTL_SECONDS=900,
        MOBILE_AUTH_REFRESH_ABSOLUTE_DAYS=7,
        MOBILE_AUTH_REFRESH_RETRY_GRACE_SECONDS=10,
        MOBILE_AUTH_COGNITO_EXPIRY_LEEWAY_SECONDS=60,
        MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION="pg-v1",
        MOBILE_AUTH_DERIVATION_KEYRING={"pg-v1": b"p" * 32},
    )
    db.init_app(app)
    monkeypatch.setattr(
        ai_gate, "_ai_slots", threading.BoundedSemaphore(2))

    old_exp = NOW + timedelta(seconds=901)
    new_exp = NOW + timedelta(hours=3)
    counter = {
        "calls": 0,
        "provider_barrier": None,
        "thread_state": threading.local(),
        "winner_at_provider": None,
        "winner_finished": None,
    }
    counter_lock = threading.Lock()

    monkeypatch.setattr(cognito_service, "authenticate", lambda username, password: {
        "tokens": {
            "access_token": "pg-provider-old", "id_token": "pg-provider-id",
            "refresh_token": "pg-provider-refresh", "expires_in": 901,
        },
        "claims": {"sub": "pg-mobile-race-sub"},
    })

    def validate(token, expected_use, leeway_seconds=0):
        if expected_use == "id":
            return {
                "sub": "pg-mobile-race-sub", "email": "pg-race@example.invalid",
                "email_verified": True,
            }
        expiry = (
            new_exp if token.startswith("pg-provider-new-") else old_exp)
        return {
            "sub": "pg-mobile-race-sub",
            "exp": calendar.timegm(expiry.timetuple()),
        }

    def renew(_refresh_token, _username):
        contender = counter["thread_state"].contender
        with counter_lock:
            counter["calls"] += 1
        if contender == "winner":
            counter["winner_at_provider"].set()
        counter["provider_barrier"].wait(timeout=10)
        if contender == "stale":
            assert counter["winner_finished"].wait(timeout=10)
        return {
            "access_token": f"pg-provider-new-{contender}",
            "refresh_token": f"pg-provider-refresh-{contender}",
        }

    monkeypatch.setattr(cognito_jwt, "validate_token", validate)
    monkeypatch.setattr(cognito_service, "refresh_tokens", renew)

    with app.app_context():
        db.drop_all()
        db.create_all()
        db.session.add(User(
            username="pg-mobile-race", email="pg-race@example.invalid",
            cognito_sub="pg-mobile-race-sub"))
        db.session.commit()
    try:
        yield app, counter
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()


def test_same_parent_race_commits_one_child_and_keeps_winner_provider_tokens(
        pg_app):
    app, counter = pg_app
    with app.app_context():
        original = mobile_auth.login("pg-mobile-race", "correct", now=NOW)

    counter["provider_barrier"] = threading.Barrier(2)
    counter["winner_at_provider"] = threading.Event()
    counter["winner_finished"] = threading.Event()
    outcomes = {}

    def rotate(contender):
        with app.app_context():
            counter["thread_state"].contender = contender
            try:
                outcomes[contender] = (
                    "issued",
                    mobile_auth.refresh(
                        original.refresh_credential,
                        now=NOW + timedelta(seconds=850),
                    ),
                )
            except mobile_auth.MobileAuthFailure as exc:
                outcomes[contender] = (
                    "failed", exc.code, exc.reason, exc.retryable)
            except Exception as exc:  # pragma: no cover - surfaced by assertions
                outcomes[contender] = (
                    "unexpected", type(exc).__name__, str(exc))
            finally:
                if contender == "winner":
                    counter["winner_finished"].set()
                db.session.remove()

    threads = {
        contender: threading.Thread(
            target=rotate, args=(contender,), daemon=True)
        for contender in ("winner", "stale")
    }
    threads["winner"].start()
    assert counter["winner_at_provider"].wait(timeout=10), outcomes
    threads["stale"].start()
    for thread in threads.values():
        thread.join(timeout=30)

    assert not any(thread.is_alive() for thread in threads.values()), outcomes
    assert outcomes["winner"][0] == "issued", outcomes
    if outcomes["stale"][0] == "issued":
        assert outcomes["stale"][1] == outcomes["winner"][1]
    else:
        assert outcomes["stale"] == (
            "failed",
            "AUTH_TEMPORARILY_UNAVAILABLE",
            "refresh_conflict",
            True,
        )
    with app.app_context():
        family = MobileAuthSession.query.one()
        assert family.version == 2
        assert family.revoked_at is None
        assert MobileAccessCredential.query.filter_by(generation=1).count() == 1
        assert MobileRefreshCredential.query.filter_by(generation=1).count() == 1
        assert MobileRefreshCredential.query.filter_by(generation=2).count() == 0
        assert session_store.decrypt_token(
            family.cognito_access_token) == "pg-provider-new-winner"
        assert session_store.decrypt_token(
            family.cognito_refresh_token) == "pg-provider-refresh-winner"
    assert counter["calls"] == 2


def test_credential_change_during_provider_renewal_cannot_be_outlived(pg_app):
    """A refresh parked at the provider must not resurrect a revoked family.

    The rotation is deliberately two transactions with a provider round-trip in
    between, so a password reset can land in that gap holding no lock the
    refresh is waiting on. Only real row locks decide this, so it is proved
    here: SQLite neither takes them nor aborts on conflict.
    """
    app, counter = pg_app
    with app.app_context():
        original = mobile_auth.login("pg-mobile-race", "correct", now=NOW)

    counter["provider_barrier"] = threading.Barrier(2)
    counter["winner_at_provider"] = threading.Event()
    counter["winner_finished"] = threading.Event()
    outcomes = {}

    def rotate():
        with app.app_context():
            counter["thread_state"].contender = "winner"
            try:
                outcomes["refresh"] = (
                    "issued",
                    mobile_auth.refresh(
                        original.refresh_credential,
                        now=NOW + timedelta(seconds=850),
                    ),
                )
            except mobile_auth.MobileAuthFailure as exc:
                outcomes["refresh"] = (
                    "failed", exc.code, exc.reason, exc.retryable)
            except Exception as exc:  # pragma: no cover - surfaced by assertions
                outcomes["refresh"] = (
                    "unexpected", type(exc).__name__, str(exc))
            finally:
                counter["winner_finished"].set()
                db.session.remove()

    thread = threading.Thread(target=rotate, daemon=True)
    thread.start()
    # The rotation is now inside the provider call: phase one already rolled
    # back, so no row lock is held and the credential change is free to commit.
    assert counter["winner_at_provider"].wait(timeout=10), outcomes
    with app.app_context():
        revoked = mobile_auth.revoke_all_for_user(
            User.query.one().id, now=NOW + timedelta(seconds=860))
        assert len(revoked) == 1
        db.session.remove()
    counter["provider_barrier"].wait(timeout=10)
    thread.join(timeout=30)

    assert not thread.is_alive(), outcomes
    assert outcomes["refresh"] == (
        "failed", "AUTH_REFRESH_FAILED", "refresh_revoked", False), outcomes
    with app.app_context():
        family = MobileAuthSession.query.one()
        assert family.revoked_at == NOW + timedelta(seconds=860)
        assert family.revoked_reason == "credential_change"
        assert family.cognito_access_token is None
        assert family.cognito_refresh_token is None
        # No child generation was committed, so no usable credential survives.
        assert MobileAccessCredential.query.filter_by(generation=1).count() == 0
        assert MobileRefreshCredential.query.filter_by(generation=1).count() == 0
        assert MobileAccessCredential.query.filter(
            MobileAccessCredential.revoked_at.is_(None)).count() == 0
        assert MobileRefreshCredential.query.filter(
            MobileRefreshCredential.revoked_at.is_(None)).count() == 0
    assert counter["calls"] == 1


def test_global_logout_during_provider_renewal_cannot_be_outlived(pg_app):
    """Same refresh race as credential change, without moving the epoch.

    Web logout reuses the family sweep, not the password-change fence. The
    refresh still must lose: `revoked_at` plus the versioned family UPDATE
    are what stop a child from landing after the boundary.
    """
    app, counter = pg_app
    with app.app_context():
        original = mobile_auth.login("pg-mobile-race", "correct", now=NOW)
        assert db.session.query(User.credential_epoch).scalar() == 0

    counter["provider_barrier"] = threading.Barrier(2)
    counter["winner_at_provider"] = threading.Event()
    counter["winner_finished"] = threading.Event()
    outcomes = {}

    def rotate():
        with app.app_context():
            counter["thread_state"].contender = "winner"
            try:
                outcomes["refresh"] = (
                    "issued",
                    mobile_auth.refresh(
                        original.refresh_credential,
                        now=NOW + timedelta(seconds=850),
                    ),
                )
            except mobile_auth.MobileAuthFailure as exc:
                outcomes["refresh"] = (
                    "failed", exc.code, exc.reason, exc.retryable)
            except Exception as exc:  # pragma: no cover - surfaced by assertions
                outcomes["refresh"] = (
                    "unexpected", type(exc).__name__, str(exc))
            finally:
                counter["winner_finished"].set()
                db.session.remove()

    thread = threading.Thread(target=rotate, daemon=True)
    thread.start()
    assert counter["winner_at_provider"].wait(timeout=10), outcomes
    with app.app_context():
        revoked = mobile_auth.revoke_all_for_global_logout(
            User.query.one().id, now=NOW + timedelta(seconds=860))
        assert len(revoked) == 1
        db.session.remove()
    counter["provider_barrier"].wait(timeout=10)
    thread.join(timeout=30)

    assert not thread.is_alive(), outcomes
    assert outcomes["refresh"] == (
        "failed", "AUTH_REFRESH_FAILED", "refresh_revoked", False), outcomes
    with app.app_context():
        family = MobileAuthSession.query.one()
        assert family.revoked_at == NOW + timedelta(seconds=860)
        assert family.revoked_reason == mobile_auth.GLOBAL_LOGOUT_REASON
        assert family.cognito_access_token is None
        assert family.cognito_refresh_token is None
        assert MobileAccessCredential.query.filter_by(generation=1).count() == 0
        assert MobileRefreshCredential.query.filter_by(generation=1).count() == 0
        assert MobileAccessCredential.query.filter(
            MobileAccessCredential.revoked_at.is_(None)).count() == 0
        assert MobileRefreshCredential.query.filter(
            MobileRefreshCredential.revoked_at.is_(None)).count() == 0
        assert db.session.query(User.credential_epoch).scalar() == 0
    assert counter["calls"] == 1


def _wait_for_a_backend_blocked_on_a_row_lock(timeout=15.0):
    """Block until PostgreSQL itself reports a session waiting on a lock.

    The alternative would be sleeping and hoping, which proves nothing: a fix
    that takes no lock at all would sail past a sleep and the test would still
    be green. Waiting on an observable server state instead means the mutant
    that drops ``with_for_update`` never reaches this state and fails here.
    """
    deadline = time.monotonic() + timeout
    probe = db.engine.connect()
    try:
        while time.monotonic() < deadline:
            waiting = probe.execute(sa.text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' AND state = 'active'")).scalar()
            if waiting:
                return True
            probe.rollback()
            time.sleep(0.05)
        return False
    finally:
        probe.close()


def test_login_authenticated_before_a_credential_change_cannot_land_after_it(
        pg_app, monkeypatch):
    """The in-flight login race, with real connections and real row locks.

    The login is parked inside the provider call - authenticated with the OLD
    password, no local row written yet - while the whole credential change
    commits on another connection. The family it is about to insert would be
    born after the sweep already looked, so nothing but the epoch fence can
    refuse it.
    """
    app, _counter = pg_app
    at_provider = threading.Event()
    release = threading.Event()
    outcome = {}

    def authenticate(username, password):
        at_provider.set()
        assert release.wait(timeout=15)
        return {
            "tokens": {
                "access_token": "pg-provider-old", "id_token": "pg-provider-id",
                "refresh_token": "pg-provider-refresh", "expires_in": 901,
            },
            "claims": {"sub": "pg-mobile-race-sub"},
        }

    monkeypatch.setattr(cognito_service, "authenticate", authenticate)

    def sign_in():
        with app.app_context():
            try:
                outcome["login"] = ("issued", mobile_auth.login(
                    "pg-mobile-race", "old-password", now=NOW))
            except mobile_auth.MobileAuthFailure as exc:
                outcome["login"] = (
                    "failed", exc.code, exc.reason, exc.retryable, exc.status)
            except Exception as exc:  # pragma: no cover - surfaced by assertions
                outcome["login"] = (
                    "unexpected", type(exc).__name__, str(exc))
            finally:
                db.session.remove()

    thread = threading.Thread(target=sign_in, daemon=True)
    thread.start()
    assert at_provider.wait(timeout=15), outcome
    with app.app_context():
        user_id = User.query.one().id
        assert mobile_auth.revoke_all_for_user(
            user_id, now=NOW + timedelta(seconds=10)) == []
        db.session.remove()
    release.set()
    thread.join(timeout=30)

    assert not thread.is_alive(), outcome
    assert outcome["login"] == (
        "failed", "AUTH_INVALID_CREDENTIALS", "credential_changed_during_login",
        False, 401), outcome
    with app.app_context():
        assert MobileAuthSession.query.count() == 0
        assert MobileAccessCredential.query.count() == 0
        assert MobileRefreshCredential.query.count() == 0
        assert db.session.query(User.credential_epoch).scalar() == 1


@pytest.mark.parametrize(("login_as", "reset_as"), [
    ("PG-Mobile-Race", "pg-mobile-race"),
    ("pg-mobile-race", "PG-MOBILE-RACE"),
    ("PG-Race@Example.Invalid", "pg-mobile-race"),
    ("PG-MOBILE-RACE", "pg-race@EXAMPLE.invalid"),
])
def test_a_reset_under_another_casing_fences_the_in_flight_login(
        pg_app, monkeypatch, login_as, reset_as):
    """The same race, driven through the real recovery service on PostgreSQL.

    The provider pool is case-insensitive with an e-mail alias, so the login and
    the reset may spell one account differently. Both resolve it through the
    same `lower()` rule, evaluated here by PostgreSQL itself.
    """
    app, _counter = pg_app
    at_provider = threading.Event()
    release = threading.Event()
    outcome = {}
    confirmed = []

    def authenticate(username, password):
        at_provider.set()
        assert release.wait(timeout=15)
        return {
            "tokens": {
                "access_token": "pg-provider-old", "id_token": "pg-provider-id",
                "refresh_token": "pg-provider-refresh", "expires_in": 901,
            },
            "claims": {"sub": "pg-mobile-race-sub"},
        }

    monkeypatch.setattr(cognito_service, "authenticate", authenticate)
    monkeypatch.setattr(cognito_service, "confirm_forgot_password",
                        lambda *args: confirmed.append(args[0]))

    def sign_in():
        with app.app_context():
            try:
                outcome["login"] = ("issued", mobile_auth.login(
                    login_as, "old-password", now=NOW))
            except mobile_auth.MobileAuthFailure as exc:
                outcome["login"] = ("failed", exc.code, exc.reason)
            except Exception as exc:  # pragma: no cover - surfaced by assertions
                outcome["login"] = (
                    "unexpected", type(exc).__name__, str(exc))
            finally:
                db.session.remove()

    thread = threading.Thread(target=sign_in, daemon=True)
    thread.start()
    assert at_provider.wait(timeout=15), outcome
    with app.app_context():
        account_recovery.reset_password(reset_as, "123456", "Newpass123")
        db.session.remove()
    release.set()
    thread.join(timeout=30)

    assert not thread.is_alive(), outcome
    assert len(confirmed) == 1
    assert outcome["login"] == (
        "failed", "AUTH_INVALID_CREDENTIALS",
        "credential_changed_during_login"), outcome
    with app.app_context():
        assert MobileAuthSession.query.count() == 0
        assert db.session.query(User.credential_epoch).scalar() == 1


def test_a_credential_change_waits_for_a_committing_login_and_then_revokes_it(
        pg_app, monkeypatch):
    """The other interleaving, which only a row lock can decide.

    Here the login already passed the fence and is inside the transaction that
    writes its family. The credential change must not slip past it: without the
    lock its sweep would run while the family is still invisible and leave a
    session alive that was minted with the old password. With it, the change
    blocks - PostgreSQL is asked to confirm that, not a sleep - and the family
    it then finds is revoked like any other.
    """
    app, _counter = pg_app
    at_insert = threading.Event()
    release = threading.Event()
    outcome = {}
    real_encrypt = session_store.encrypt_token
    parked = {"done": False}

    def encrypt_token(value):
        if not parked["done"]:
            parked["done"] = True
            at_insert.set()
            assert release.wait(timeout=15)
        return real_encrypt(value)

    monkeypatch.setattr(session_store, "encrypt_token", encrypt_token)

    def sign_in():
        with app.app_context():
            try:
                outcome["login"] = ("issued", mobile_auth.login(
                    "pg-mobile-race", "old-password", now=NOW))
            except Exception as exc:  # pragma: no cover - surfaced by assertions
                outcome["login"] = ("failed", type(exc).__name__, str(exc))
            finally:
                db.session.remove()

    def change_credential():
        with app.app_context():
            try:
                outcome["revoked"] = mobile_auth.revoke_all_for_user(
                    User.query.one().id, now=NOW + timedelta(seconds=10))
            except Exception as exc:  # pragma: no cover - surfaced by assertions
                outcome["revoked"] = ("failed", type(exc).__name__, str(exc))
            finally:
                db.session.remove()

    login_thread = threading.Thread(target=sign_in, daemon=True)
    login_thread.start()
    assert at_insert.wait(timeout=15), outcome
    change_thread = threading.Thread(target=change_credential, daemon=True)
    change_thread.start()
    with app.app_context():
        assert _wait_for_a_backend_blocked_on_a_row_lock(), outcome
        db.session.remove()
    release.set()
    for thread in (login_thread, change_thread):
        thread.join(timeout=30)

    assert not any(
        thread.is_alive() for thread in (login_thread, change_thread)), outcome
    assert outcome["login"][0] == "issued", outcome
    issued = outcome["login"][1]
    assert len(outcome["revoked"]) == 1, outcome
    with app.app_context():
        family = MobileAuthSession.query.one()
        assert family.revoked_at == NOW + timedelta(seconds=10)
        assert family.revoked_reason == "credential_change"
        assert family.cognito_access_token is None
        assert family.cognito_refresh_token is None
        assert MobileAccessCredential.query.filter(
            MobileAccessCredential.revoked_at.is_(None)).count() == 0
        # The credential it was handed is dead on its very first use.
        with pytest.raises(mobile_auth.MobileAuthFailure) as exc:
            mobile_auth.authenticate_access(
                issued.access_credential, now=NOW + timedelta(seconds=20))
        assert exc.value.code == "AUTH_SESSION_EXPIRED"
        db.session.remove()


REPEAT_KEY = "r" * 42 + "o"


def _in_thread(app, outcomes, name, call):
    def run():
        with app.app_context():
            try:
                outcomes[name] = ("ok", call())
            except mobile_auth.MobileAuthFailure as exc:
                outcomes[name] = ("failed", exc.code, exc.reason)
            except Exception as exc:  # pragma: no cover - surfaced by assertions
                outcomes[name] = ("unexpected", type(exc).__name__, str(exc))
            finally:
                db.session.remove()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def _hold_the_family_lock_in(
        monkeypatch, function, entered, release, call=1):
    """Stop inside the numbered call of a function that runs under the lock."""
    original, calls = getattr(mobile_auth, function), []

    def held(*args, **kwargs):
        calls.append(1)
        if len(calls) != call:
            return original(*args, **kwargs)
        entered.set()
        assert release.wait(timeout=20)
        return original(*args, **kwargs)

    monkeypatch.setattr(mobile_auth, function, held)


@pytest.mark.parametrize("repeat_after, expected", [
    (15, "ok"), (16, "refresh_reuse")])
def test_a_late_repeat_waits_for_a_first_use_being_saved(
        pg_app, monkeypatch, repeat_after, expected):
    """The repeat must see the use another request is committing right now."""
    app, counter = pg_app
    with app.app_context():
        old = mobile_auth.login("pg-mobile-race", "correct", now=NOW)
        new = mobile_auth.refresh(
            old.refresh_credential, REPEAT_KEY, now=NOW)
        db.session.remove()
    entered, release, outcomes = threading.Event(), threading.Event(), {}
    _hold_the_family_lock_in(
        monkeypatch, "_is_first_use", entered, release, call=2)

    use = _in_thread(app, outcomes, "use", lambda: (
        mobile_auth.authenticate_access(
            new.access_credential, now=NOW + timedelta(seconds=5)).user.id))
    assert entered.wait(timeout=10), outcomes
    repeat = _in_thread(app, outcomes, "repeat", lambda: mobile_auth.refresh(
        old.refresh_credential, REPEAT_KEY,
        now=NOW + timedelta(seconds=repeat_after)))
    with app.app_context():
        assert _wait_for_a_backend_blocked_on_a_row_lock()
        db.session.remove()
    release.set()
    use.join(timeout=30), repeat.join(timeout=30)

    assert outcomes["use"][0] == "ok", outcomes
    if expected == "ok":
        assert outcomes["repeat"] == ("ok", new)
    else:
        assert outcomes["repeat"] == ("failed", "AUTH_REFRESH_FAILED", expected)
    with app.app_context():
        family = MobileAuthSession.query.one()
        assert family.used_generation == 1
        assert (family.revoked_at is None) == (expected == "ok")
    assert counter["calls"] == 0


def test_a_first_use_waits_for_a_late_repeat_being_saved(pg_app, monkeypatch):
    """Neither the longer access life nor the first use is lost."""
    app, counter = pg_app
    with app.app_context():
        old = mobile_auth.login("pg-mobile-race", "correct", now=NOW)
        new = mobile_auth.refresh(
            old.refresh_credential, REPEAT_KEY, now=NOW)
        db.session.remove()
    counter["provider_barrier"] = threading.Barrier(1)
    counter["winner_at_provider"] = threading.Event()
    entered, release, outcomes = threading.Event(), threading.Event(), {}
    _hold_the_family_lock_in(
        monkeypatch, "_derive_replacement", entered, release)
    when = NOW + timedelta(minutes=8)

    def repeat_call():
        counter["thread_state"].contender = "winner"
        return mobile_auth.refresh(
            old.refresh_credential, REPEAT_KEY, now=when)

    repeat = _in_thread(app, outcomes, "repeat", repeat_call)
    assert entered.wait(timeout=10), outcomes
    use = _in_thread(app, outcomes, "use", lambda: (
        mobile_auth.authenticate_access(new.access_credential, now=when).user.id))
    with app.app_context():
        assert _wait_for_a_backend_blocked_on_a_row_lock()
        db.session.remove()
    release.set()
    use.join(timeout=30), repeat.join(timeout=30)

    assert outcomes["use"][0] == "ok", outcomes
    assert outcomes["repeat"][0] == "ok", outcomes
    repeated = outcomes["repeat"][1]
    assert (repeated.access_credential, repeated.refresh_credential) == (
        new.access_credential, new.refresh_credential)
    with app.app_context():
        family = MobileAuthSession.query.one()
        assert (family.version, family.used_generation) == (3, 1)
        assert session_store.decrypt_token(
            family.cognito_access_token) == "pg-provider-new-winner"
        assert MobileAccessCredential.query.filter_by(
            generation=1).one().expires_at == when + timedelta(minutes=15)
        assert MobileRefreshCredential.query.count() == 2
    assert counter["calls"] == 1


@pytest.mark.parametrize("leaked", [False, True])
def test_retiring_a_key_waits_for_a_first_use_and_asks_again(
        pg_app, monkeypatch, leaked):
    """The use being saved may free the session from the key: leave it alone.

    A leaked key ends it all the same.
    """
    app, counter = pg_app
    app.config["MOBILE_AUTH_DERIVATION_KEY_RETENTION_BUFFER_SECONDS"] = 300
    with app.app_context():
        old = mobile_auth.login("pg-mobile-race", "correct", now=NOW)
        new = mobile_auth.refresh(old.refresh_credential, REPEAT_KEY, now=NOW)
        db.session.remove()
        app.config["MOBILE_AUTH_DERIVATION_KEYRING"] = {
            "pg-v1": b"p" * 32, "pg-v2": b"q" * 32}
        app.config["MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION"] = "pg-v2"
        used = NOW + timedelta(minutes=2)
        when = NOW + timedelta(minutes=8)
        listed, = mobile_auth.sessions_with_key("pg-v1", leaked, when)
        db.session.remove()
    entered, release, outcomes = threading.Event(), threading.Event(), {}
    _hold_the_family_lock_in(
        monkeypatch, "_is_first_use", entered, release, call=2)

    use = _in_thread(app, outcomes, "use", lambda: (
        mobile_auth.authenticate_access(
            new.access_credential, now=used).user.id))
    assert entered.wait(timeout=10), outcomes
    retire = _in_thread(
        app, outcomes, "retire", lambda: mobile_auth.end_session_with_key(
            listed, "pg-v1", leaked, when))
    with app.app_context():
        assert _wait_for_a_backend_blocked_on_a_row_lock()
        db.session.remove()
    release.set()
    use.join(timeout=30), retire.join(timeout=30)

    assert outcomes["retire"][0] == "ok", outcomes
    ended = outcomes["retire"][1]
    with app.app_context():
        family = MobileAuthSession.query.one()
        assert (ended is not None) == (family.revoked_at is not None) == leaked
        assert family.used_generation == 1
    if not leaked:
        assert outcomes["use"][0] == "ok", outcomes
    assert counter["calls"] == 0


@pytest.mark.parametrize("column, accepted", [
    ("used_at TIMESTAMP", True), ("used_at TIMESTAMPTZ", False),
    ("used_at TIMESTAMP DEFAULT now()", False), ("used_at DATE", False),
    ("used_generation INTEGER", True), ("used_generation BIGINT", False),
    ("used_generation INTEGER DEFAULT 0", False)])
def test_the_migration_accepts_only_its_own_columns(pg_app, column, accepted):
    path = (Path(__file__).resolve().parents[1] / "migrations" / "versions"
            / "d4b7e19c5a26_mobile_auth_repeat_key.py")
    spec = importlib.util.spec_from_file_location("repeat_key_pg", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    app, _ = pg_app
    with app.app_context(), db.engine.connect() as connection:
        connection.execute(sa.text(
            "ALTER TABLE mobile_auth_session DROP COLUMN "
            + column.split()[0]))
        connection.execute(sa.text(
            f"ALTER TABLE mobile_auth_session ADD COLUMN {column}"))
        with Operations.context(MigrationContext.configure(connection)):
            if accepted:
                migration.upgrade()
            else:
                with pytest.raises(RuntimeError, match="schema mismatch"):
                    migration.upgrade()
        connection.rollback()
