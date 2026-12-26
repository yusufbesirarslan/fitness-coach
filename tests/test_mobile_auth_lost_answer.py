"""A renewal whose answer never arrived can be repeated by whoever made it.

The client sends a random repeat key with each renewal. With the same key the
consumed credential returns its ONE replacement as long as nobody has used it;
the first use leaves the short grace. Without the key, or with another one, a
repeat has the short grace after the renewal and then ends the session.
"""

import calendar
import inspect
import logging
from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.models import (
    MobileAccessCredential, MobileAuthSession, MobileRefreshCredential, User,
)
from app.services import (
    cognito_jwt, cognito_service, mobile_auth, mobile_credentials,
)


NOW = datetime(2026, 7, 29, 10, 0, 0)
RENEWED = NOW + timedelta(minutes=14)
TTL = timedelta(minutes=15)


def at(**kwargs):
    return RENEWED + timedelta(**kwargs)


@pytest.fixture
def provider(app, make_user, monkeypatch):
    """Provider tokens live one hour from the moment `clock` they are made."""
    make_user("lost-answer", cognito_sub="sub-lost")
    state = {"clock": NOW, "calls": 0, "hook": None, "keys_down": False}

    def token():
        expiry = calendar.timegm((state["clock"] + timedelta(hours=1)).timetuple())
        return f"provider-access-{expiry}"

    def validate(value, expected_use, leeway_seconds=0):
        if state["keys_down"]:
            raise cognito_jwt.TokenValidationError("jwks_unavailable")
        if expected_use == "id":
            return {"sub": "sub-lost", "email": "lost@example.com",
                    "email_verified": True}
        return {"sub": "sub-lost", "exp": int(value.rsplit("-", 1)[-1])}

    def renew(refresh_token, _username):
        state["calls"] += 1
        if state["hook"] is not None:
            state["hook"]()
        return {"access_token": token(), "refresh_token": refresh_token}

    monkeypatch.setattr(cognito_service, "authenticate", lambda *_: {
        "tokens": {"access_token": token(), "id_token": "provider-id",
                   "refresh_token": "provider-refresh"},
        "claims": {"sub": "sub-lost"}})
    monkeypatch.setattr(cognito_jwt, "validate_token", validate)
    monkeypatch.setattr(cognito_service, "refresh_tokens", renew)
    return state


OWN = object()


@pytest.fixture
def renew(provider):
    """Renews like the app: one repeat key per refresh credential.

    ``key=None`` is a client that sends none; any other value is sent as is.
    """
    keys = {}

    def call(issued, when, key=OWN):
        provider["clock"] = when
        if key is OWN:
            key = keys.setdefault(issued.refresh_credential,
                                  mobile_credentials.generate_credential())
        return mobile_auth.refresh(
            issued.refresh_credential, repeat_key=key, now=when)
    call.keys = keys
    return call


def another_key():
    return mobile_credentials.generate_credential()


@pytest.fixture
def lost(provider, renew):
    """(old sign-in, new sign-in whose answer the device never received)."""
    old = mobile_auth.login("lost-answer", "correct", now=NOW)
    return old, renew(old, RENEWED)


def use(issued, when):
    return mobile_auth.authenticate_access(issued.access_credential, now=when)


def refused(call, reason, code="AUTH_REFRESH_FAILED", retryable=False):
    with pytest.raises(mobile_auth.MobileAuthFailure) as exc:
        call()
    assert (exc.value.code, exc.value.reason, exc.value.retryable) == (
        code, reason, retryable)


def credentials(issued):
    return issued.access_credential, issued.refresh_credential


def family():
    return MobileAuthSession.query.one()


# ── The lost answer ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("later", [
    timedelta(seconds=11), timedelta(minutes=20), timedelta(hours=1),
    timedelta(days=1), timedelta(days=6, hours=23, minutes=40)])
def test_a_late_repeat_returns_the_same_usable_pair(lost, renew, later):
    old, new = lost
    when = RENEWED + later
    repeated = renew(old, when)
    assert credentials(repeated) == credentials(new)
    assert repeated.access_expires_at > when
    assert repeated.refresh_expires_at == new.refresh_expires_at
    assert MobileAccessCredential.query.count() == 2
    assert MobileRefreshCredential.query.count() == 2
    assert family().cognito_access_expires_at > repeated.access_expires_at
    assert use(repeated, when).user.username == "lost-answer"
    assert family().revoked_at is None


def test_a_repeat_with_enough_time_left_writes_nothing(lost, renew, provider):
    old, new = lost
    version = family().version
    assert renew(old, at(minutes=5)) == new
    assert family().version == version
    assert provider["calls"] == 0


def test_a_repeat_with_little_time_left_gets_a_full_access_life(lost, renew):
    old, new = lost
    when = at(minutes=8)
    repeated = renew(old, when)
    assert repeated.access_expires_at == when + TTL
    row = MobileAccessCredential.query.filter_by(generation=1).one()
    assert row.expires_at == when + TTL
    assert row.credential_hash == mobile_credentials.hash_credential(
        new.access_credential)
    # A slow first answer that arrives now still holds a working sign-in.
    assert use(new, at(minutes=20)).family.revoked_at is None


def test_the_extension_never_passes_the_seven_day_limit(lost, renew):
    old, new = lost
    limit = family().absolute_expires_at
    assert renew(old, limit - timedelta(minutes=2)).access_expires_at == limit
    refused(lambda: renew(old, limit), "refresh_expired")
    assert family().revoked_at is not None


def test_three_lost_answers_in_a_row_then_success(lost, renew):
    old, new = lost
    for later in (timedelta(seconds=30), timedelta(hours=2), timedelta(hours=9)):
        assert credentials(renew(old, RENEWED + later)) == credentials(new)
    use(new, at(hours=9, seconds=1))
    newest = renew(new, at(hours=9, minutes=14))
    assert use(newest, at(hours=9, minutes=15)).family.revoked_at is None
    assert [row.generation for row in MobileRefreshCredential.query.order_by(
        MobileRefreshCredential.generation)] == [0, 1, 2]


def test_every_later_renewal_is_protected_as_well(lost, renew):
    _, new = lost
    use(new, at(seconds=1))
    second = renew(new, at(minutes=14))
    assert credentials(renew(new, at(hours=5))) == credentials(second)


# ── The first use closes it ─────────────────────────────────────────────────

def test_a_request_with_the_new_sign_in_starts_the_short_grace(lost, renew):
    old, new = lost
    used = at(minutes=3)
    use(new, used)
    assert family().used_generation == 1
    assert credentials(
        renew(old, used + timedelta(seconds=10))) == credentials(new)
    assert family().revoked_at is None
    refused(lambda: renew(old, used + timedelta(seconds=11)), "refresh_reuse")
    assert family().revoked_reason == "refresh_reuse"
    refused(lambda: use(new, used + timedelta(seconds=12)), "access_expired",
            code="AUTH_SESSION_EXPIRED")


def test_a_renewal_with_the_new_sign_in_starts_the_short_grace(lost, renew):
    old, new = lost
    used = at(minutes=20)
    renew(new, used)
    assert credentials(
        renew(old, used + timedelta(seconds=10))) == credentials(new)
    refused(lambda: renew(old, used + timedelta(seconds=11)), "refresh_reuse")
    assert family().revoked_reason == "refresh_reuse"


def test_the_next_renewal_does_not_restart_the_short_grace(lost, renew):
    """The time of the first use stays, however late the next renewal is."""
    old, new = lost
    use(new, at(minutes=3))
    renew(new, at(minutes=14))
    assert family().used_at == at(minutes=3)
    refused(lambda: renew(old, at(minutes=14, seconds=5)), "refresh_reuse")
    assert family().revoked_reason == "refresh_reuse"


def test_a_first_use_through_a_renewal_without_a_key_leaves_no_grace(
        lost, renew):
    old, new = lost
    renew(new, at(minutes=3), key=None)
    refused(lambda: renew(old, at(minutes=3, seconds=1)), "refresh_reuse")


def test_only_the_first_use_writes(lost):
    _, new = lost
    use(new, at(seconds=1))
    use(new, at(seconds=9))
    assert family().used_at == at(seconds=1)
    assert MobileRefreshCredential.query.filter_by(
        generation=0).one().grace_expires_at == at(seconds=10)


def _expired(provider, renew, new, when):
    refused(lambda: use(new, when), "access_expired",
            code="AUTH_SESSION_EXPIRED")


def _provider_keys_unreachable(provider, renew, new, when):
    provider["keys_down"] = True
    refused(lambda: use(new, when), "jwks_unavailable",
            code="AUTH_TEMPORARILY_UNAVAILABLE", retryable=True)
    provider["keys_down"] = False


def _renewal_fails_at_the_provider(provider, renew, new, when):
    def down():
        raise cognito_service.CognitoServiceError("down", "InternalErrorException")

    provider["hook"] = down
    refused(lambda: renew(new, when), "provider_renewal_failed",
            code="AUTH_TEMPORARILY_UNAVAILABLE", retryable=True)
    provider["hook"] = None


@pytest.mark.parametrize("presented, when", [
    (_expired, at(minutes=16)),
    (_provider_keys_unreachable, at(minutes=5)),
    (_renewal_fails_at_the_provider, at(hours=2))])
def test_presenting_the_new_sign_in_is_a_use_even_when_it_is_refused(
        lost, renew, provider, presented, when):
    old, new = lost
    presented(provider, renew, new, when)
    assert (family().used_generation, family().used_at) == (1, when)
    assert credentials(renew(old, when + timedelta(seconds=10))) == credentials(new)
    refused(lambda: renew(old, when + timedelta(seconds=11)), "refresh_reuse")


def test_a_failed_renewal_can_be_tried_again(lost, renew, provider):
    _, new = lost
    _renewal_fails_at_the_provider(provider, renew, new, at(hours=2))
    newest = renew(new, at(hours=3))
    assert use(newest, at(hours=3)).family.revoked_at is None
    assert credentials(renew(new, at(hours=3, seconds=5))) == credentials(newest)


def test_a_first_use_that_cannot_be_saved_fails_closed(
        lost, renew, monkeypatch):
    old, new = lost
    commit = db.session.commit
    monkeypatch.setattr(db.session, "commit", lambda: (_ for _ in ()).throw(
        RuntimeError("storage")))
    refused(lambda: use(new, at(seconds=5)), "storage_unavailable",
            code="AUTH_TEMPORARILY_UNAVAILABLE", retryable=True)
    monkeypatch.setattr(db.session, "commit", commit)
    assert family().used_generation == 0
    assert credentials(renew(old, at(seconds=20))) == credentials(new)
    use(new, at(seconds=21))
    assert family().used_generation == 1


# ── Stolen sign-ins ─────────────────────────────────────────────────────────

THIEF_KEYS = pytest.mark.parametrize("thief_key", [
    None, "not-a-key", another_key()], ids=["none", "malformed", "own"])


@THIEF_KEYS
@pytest.mark.parametrize("thief_uses_it", [False, True])
def test_thief_renews_first_then_the_app_late(lost, renew, thief_key, thief_uses_it):
    """The thief holds the CURRENT sign-in. Waiting quietly must not help."""
    _, current = lost
    use(current, at(seconds=1))
    stolen = renew(current, at(hours=1), key=thief_key)
    if thief_uses_it:
        use(stolen, at(hours=1, seconds=1))
    refused(lambda: renew(current, at(hours=1, seconds=11)), "refresh_reuse")
    assert family().revoked_reason == "refresh_reuse"
    refused(lambda: use(stolen, at(hours=1, seconds=12)), "access_expired",
            code="AUTH_SESSION_EXPIRED")
    refused(lambda: renew(stolen, at(hours=1, seconds=12), key=thief_key),
            "refresh_revoked")


@THIEF_KEYS
@pytest.mark.parametrize("app_uses_it", [False, True])
def test_app_renews_first_then_the_thief_late(lost, renew, thief_key, app_uses_it):
    _, current = lost
    use(current, at(seconds=1))
    real = renew(current, at(hours=1))
    if app_uses_it:
        use(real, at(hours=1, seconds=1))
    refused(lambda: renew(current, at(hours=1, seconds=11), key=thief_key),
            "refresh_reuse")
    assert family().revoked_reason == "refresh_reuse"
    refused(lambda: use(real, at(hours=1, seconds=12)), "access_expired",
            code="AUTH_SESSION_EXPIRED")


@THIEF_KEYS
def test_a_stolen_old_sign_in_gets_nothing_after_a_lost_answer(
        lost, renew, thief_key):
    old, new = lost
    refused(lambda: renew(old, at(seconds=11), key=thief_key), "refresh_reuse")
    refused(lambda: use(new, at(seconds=12)), "access_expired",
            code="AUTH_SESSION_EXPIRED")


def test_a_thief_never_extends_the_access_life(lost, renew):
    """Inside the short grace everybody gets the pair, but as it is."""
    old, new = lost
    parent = MobileRefreshCredential.query.filter_by(generation=0).one()
    parent.replacement_access_expires_at = at(seconds=30)
    db.session.commit()
    version = family().version
    assert renew(old, at(seconds=9), key=None).access_expires_at == at(seconds=30)
    assert family().version == version
    assert renew(old, at(seconds=9)).access_expires_at == at(seconds=9) + TTL


def test_two_holders_of_the_same_new_sign_in_end_at_the_next_renewal(
        lost, renew):
    old, _ = lost
    real, thief = renew(old, at(seconds=5)), renew(old, at(seconds=6), key=None)
    assert real == thief
    use(real, at(seconds=7))
    use(thief, at(seconds=8))
    renew(real, at(minutes=14))
    refused(lambda: renew(thief, at(minutes=15), key=None), "refresh_reuse")
    assert family().revoked_reason == "refresh_reuse"


def test_an_older_sign_in_is_reuse_even_while_the_newest_is_unused(lost, renew):
    old, new = lost
    use(new, at(seconds=1))
    renew(new, at(minutes=14))
    refused(lambda: renew(old, at(minutes=15)), "refresh_reuse")
    assert family().revoked_reason == "refresh_reuse"


def test_an_old_sign_in_reaches_no_further_than_ten_seconds_after_the_next(
        lost, renew):
    """The app renewed the pair it never used; a slow copy arrives after it."""
    old, new = lost
    newest = renew(new, at(hours=1))
    assert credentials(renew(old, at(hours=1, seconds=10))) == credentials(new)
    refused(lambda: use(new, at(hours=1, seconds=10)), "access_expired",
            code="AUTH_SESSION_EXPIRED")
    assert use(newest, at(hours=1, seconds=10)).family.revoked_at is None
    refused(lambda: renew(old, at(hours=1, seconds=11)), "refresh_reuse")


@THIEF_KEYS
@pytest.mark.parametrize("later", [timedelta(seconds=11), timedelta(hours=4)])
def test_the_key_of_one_sign_in_does_not_open_the_next(
        lost, renew, thief_key, later):
    """An old sign-in with its own key gives a pair, but not the pair after."""
    old, new = lost
    renewed = at(hours=1)
    renew(new, renewed)
    reached = renew(old, renewed + timedelta(seconds=4))
    assert credentials(reached) == credentials(new)
    refused(lambda: renew(reached, renewed + later, key=thief_key),
            "refresh_reuse")
    assert family().revoked_reason == "refresh_reuse"


# ── Clients that send no repeat key ─────────────────────────────────────────

@pytest.mark.parametrize("key", [
    None, "", "short", 7, True, [], {}, "A" * 44, "\ud800" * 43, "é" * 43,
    "_" * 43])
def test_without_a_valid_key_the_short_grace_is_the_whole_rule(
        lost, renew, key):
    _, current = lost
    use(current, at(seconds=1))
    pair = renew(current, at(minutes=14), key=key)
    assert MobileRefreshCredential.query.filter_by(
        generation=1).one().repeat_key_hash is None
    assert renew(current, at(minutes=14, seconds=10), key=key) == pair
    refused(lambda: renew(current, at(minutes=14, seconds=11), key=key),
            "refresh_reuse")


def test_without_a_key_nothing_is_recorded_and_requests_write_nothing(
        provider, renew, monkeypatch):
    old = mobile_auth.login("lost-answer", "correct", now=NOW)
    new = renew(old, RENEWED, key=None)
    assert (family().used_generation, family().used_at) == (None, None)
    monkeypatch.setattr(db.session, "commit", lambda: pytest.fail("write"))
    assert use(new, at(seconds=1)).user.username == "lost-answer"
    refused(lambda: use(new, at(minutes=15)), "access_expired",
            code="AUTH_SESSION_EXPIRED")


def test_a_key_sent_only_with_the_repeat_changes_nothing(provider, renew):
    old = mobile_auth.login("lost-answer", "correct", now=NOW)
    renew(old, RENEWED, key=None)
    refused(lambda: renew(old, at(seconds=11)), "refresh_reuse")


def test_a_renewal_without_a_key_ends_the_recording(lost, renew):
    old, new = lost
    renew(new, at(minutes=14), key=None)
    assert (family().used_generation, family().used_at) == (None, None)
    refused(lambda: renew(new, at(minutes=15), key=None), "refresh_reuse")


# ── The key itself ──────────────────────────────────────────────────────────

def test_only_a_hash_of_the_key_is_stored(lost, renew):
    old, _ = lost
    key = renew.keys[old.refresh_credential]
    stored = MobileRefreshCredential.query.filter_by(
        generation=0).one().repeat_key_hash
    assert stored == mobile_credentials.hash_repeat_key(key)
    assert len(stored) == 64 and key not in stored
    for model in (MobileAuthSession, MobileAccessCredential,
                  MobileRefreshCredential):
        for row in model.query.all():
            for column in model.__table__.columns:
                assert key not in str(getattr(row, column.name))
    # Never the plain hash that finds a credential.
    assert stored != mobile_credentials.hash_credential(key)


def test_the_key_never_reaches_a_log_or_an_error(lost, renew, provider, caplog):
    old, new = lost
    key = renew.keys[old.refresh_credential]
    caplog.set_level(logging.DEBUG)
    renew(old, at(minutes=5)), renew(old, at(minutes=20))
    _renewal_fails_at_the_provider(provider, renew, new, at(hours=2))
    with pytest.raises(mobile_auth.MobileAuthFailure) as exc:
        renew(old, at(hours=3))
    with pytest.raises(mobile_auth.MobileAuthFailure):
        renew(old, at(hours=4), key=another_key())
    secrets = {*renew.keys.values()}
    secrets |= {mobile_credentials.hash_repeat_key(item) for item in secrets}
    assert key in secrets
    text = caplog.text + repr(exc.value) + "".join(
        str(record.__dict__) for record in caplog.records)
    assert "refresh_reuse" in text and not any(item in text for item in secrets)


def test_a_prepared_renewal_does_not_print_the_key(lost, renew):
    old, _ = lost
    hashed = mobile_credentials.hash_repeat_key(renew.keys[old.refresh_credential])
    fields = mobile_auth._RefreshSnapshot.__dataclass_fields__
    assert fields["repeat_key_hash"].repr is False
    assert "repeat_key" in inspect.signature(mobile_auth.refresh).parameters
    assert hashed != renew.keys[old.refresh_credential]


# ── Late repeats leave a trace ──────────────────────────────────────────────

@pytest.mark.parametrize("later, used_before, lines", [
    (timedelta(seconds=10), False, 0),
    (timedelta(seconds=11), False, 1),   # answered as it is
    (timedelta(minutes=5), False, 1),
    (timedelta(minutes=30), False, 1),   # longer access life
    (timedelta(minutes=5), True, 1),     # shortly after the first use
])
def test_every_repeat_after_the_short_grace_is_logged_once(
        lost, renew, caplog, later, used_before, lines):
    old, new = lost
    if used_before:
        use(new, RENEWED + later - timedelta(seconds=3))
    renew(old, RENEWED + later)
    assert sum("event=refresh_late_repeat" in record.getMessage()
               for record in caplog.records) == lines


# ── Sign-out, password change and deletion while it is open ─────────────────

def _sign_out(old):
    mobile_auth.prepare_logout(
        refresh_credential=old.refresh_credential, now=at(minutes=30))


def _password_change(_old):
    mobile_auth.revoke_all_for_user(User.query.one().id, now=at(minutes=30))


def _global_sign_out(_old):
    mobile_auth.revoke_all_for_global_logout(
        User.query.one().id, now=at(minutes=30))


@pytest.mark.parametrize(
    "ends", [_sign_out, _password_change, _global_sign_out])
def test_a_deliberate_end_closes_it_at_once(lost, renew, ends):
    old, new = lost
    ends(old)
    refused(lambda: renew(old, at(minutes=31)), "refresh_revoked")
    refused(lambda: use(new, at(minutes=5)), "access_expired",
            code="AUTH_SESSION_EXPIRED")


@pytest.mark.parametrize(
    "ends", [_sign_out, _password_change, _global_sign_out])
def test_a_deliberate_end_during_the_provider_call_wins(
        lost, renew, provider, ends):
    old, _ = lost
    provider["hook"] = lambda: ends(old)
    refused(lambda: renew(old, at(hours=2)), "refresh_revoked")
    assert family().cognito_access_token is None
    assert family().cognito_refresh_token is None


def test_a_sign_out_during_the_first_use_refuses_that_request(
        lost, monkeypatch):
    old, new = lost
    record = mobile_auth._record_first_use

    def sign_out_meanwhile(*args):
        _sign_out(old)
        return record(*args)

    monkeypatch.setattr(mobile_auth, "_record_first_use", sign_out_meanwhile)
    refused(lambda: use(new, at(seconds=5)), "access_expired",
            code="AUTH_SESSION_EXPIRED")
    assert family().used_generation == 0


def _behind_the_session(*statements):
    """Another process commits; objects already loaded here do not notice."""
    with db.engine.begin() as connection:
        for statement in statements:
            connection.execute(sa.text(statement))


def test_a_first_use_saved_by_another_process_is_not_moved(lost, monkeypatch):
    _, new = lost
    record = mobile_auth._record_first_use
    first = at(minutes=5)

    def used_meanwhile(*args):
        with db.engine.begin() as connection:
            connection.execute(sa.update(MobileAuthSession).values(
                used_generation=1, used_at=first))
        return record(*args)

    monkeypatch.setattr(mobile_auth, "_record_first_use", used_meanwhile)
    assert use(new, at(minutes=5, seconds=4)).family.revoked_at is None
    assert (family().used_generation, family().used_at) == (1, first)


@pytest.mark.parametrize("ends", [
    ("UPDATE mobile_auth_session SET revoked_at = '2026-07-29 10:14:05', "
     "revoked_reason = 'logout', cognito_access_token = NULL, "
     "cognito_refresh_token = NULL",),
    ("UPDATE mobile_access_credential SET revoked_at = '2026-07-29 10:14:05'",),
    ("DELETE FROM mobile_refresh_credential",
     "DELETE FROM mobile_access_credential", "DELETE FROM mobile_auth_session"),
], ids=["signed_out", "renewed", "account_deleted"])
def test_a_session_ended_right_after_the_first_use_was_saved_is_refused(
        lost, monkeypatch, ends):
    """The lock is gone after that commit; what happened since must count."""
    _, new = lost
    commit = db.session.commit

    def end_after_commit():
        commit()
        monkeypatch.setattr(db.session, "commit", commit)
        _behind_the_session(*ends)

    monkeypatch.setattr(db.session, "commit", end_after_commit)
    refused(lambda: use(new, at(seconds=5)), "access_expired",
            code="AUTH_SESSION_EXPIRED")
    assert MobileAuthSession.query.filter(
        MobileAuthSession.revoked_reason == "provider_ciphertext_invalid"
    ).count() == 0


@pytest.mark.parametrize("during_provider_call", [False, True])
def test_a_deleted_account_cannot_be_reached(
        lost, renew, provider, during_provider_call):
    old, _ = lost

    def delete():
        MobileRefreshCredential.query.delete()
        MobileAccessCredential.query.delete()
        MobileAuthSession.query.delete()
        User.query.delete()
        db.session.commit()

    if during_provider_call:
        provider["hook"] = delete
    else:
        delete()
    refused(lambda: renew(old, at(hours=2)), "refresh_invalid")
    assert MobileAuthSession.query.count() == 0


# ── Provider and races ──────────────────────────────────────────────────────

def test_a_provider_outage_keeps_the_session_for_the_next_try(
        lost, renew, provider):
    old, new = lost

    def down():
        raise cognito_service.CognitoServiceError("down", "InternalErrorException")

    provider["hook"] = down
    refused(lambda: renew(old, at(hours=2)), "provider_renewal_failed",
            code="AUTH_TEMPORARILY_UNAVAILABLE", retryable=True)
    assert family().revoked_at is None
    provider["hook"] = None
    assert credentials(renew(old, at(hours=2, seconds=5))) == credentials(new)


def test_a_provider_refusal_ends_the_session(lost, renew, provider):
    old, _ = lost

    def refuse():
        raise cognito_service.CognitoServiceError("no", "NotAuthorizedException")

    provider["hook"] = refuse
    refused(lambda: renew(old, at(hours=2)), "provider_refresh_rejected")
    assert family().revoked_reason == "provider_refresh_rejected"


@pytest.mark.parametrize("provider_refuses", [False, True])
def test_a_slow_repeat_overtaken_by_the_first_use_is_not_reuse(
        lost, renew, provider, provider_refuses):
    old, new = lost
    slow = at(hours=2)

    def another_repeat_is_answered_and_used():
        provider["hook"] = None
        renew(old, slow - timedelta(seconds=25))
        use(new, slow - timedelta(seconds=20))
        if provider_refuses:
            raise cognito_service.CognitoServiceError(
                "no", "NotAuthorizedException")

    provider["hook"] = another_repeat_is_answered_and_used
    refused(lambda: renew(old, slow), "refresh_conflict",
            code="AUTH_TEMPORARILY_UNAVAILABLE", retryable=True)
    assert family().revoked_at is None
    assert use(new, slow).family.revoked_at is None


def test_two_slow_repeats_return_the_same_pair(lost, renew, provider):
    old, new = lost
    when, seen = at(hours=2), []

    def another_repeat():
        provider["hook"] = None
        seen.append(renew(old, when))

    provider["hook"] = another_repeat
    assert renew(old, when) == seen[0]
    assert credentials(seen[0]) == credentials(new)


# ── An earlier build next to this one ───────────────────────────────────────

def _renewed_by_an_earlier_build(renew, issued, when):
    """It neither reads nor writes the new columns."""
    before = family().used_generation, family().used_at
    renewed = renew(issued, when, key=None)
    row = family()
    row.used_generation, row.used_at = before
    db.session.commit()
    return renewed


@pytest.mark.parametrize("key", [None, "short", OWN], ids=["none", "malformed", "own"])
@pytest.mark.parametrize("used_here_before", [False, True])
def test_a_renewal_by_an_earlier_build_keeps_the_short_grace(
        lost, renew, used_here_before, key):
    _, new = lost
    if used_here_before:
        use(new, at(seconds=1))
    newest = _renewed_by_an_earlier_build(renew, new, at(minutes=14))
    assert family().used_generation == (1 if used_here_before else 0)
    assert credentials(renew(new, at(minutes=14, seconds=10), key=key)) == credentials(newest)
    refused(lambda: renew(new, at(minutes=15), key=key), "refresh_reuse")


def test_a_replacement_renewed_by_an_earlier_build_counts_as_used(lost, renew):
    old, new = lost
    _renewed_by_an_earlier_build(renew, new, at(minutes=14))
    refused(lambda: renew(old, at(minutes=15)), "refresh_reuse")


def test_the_next_renewal_here_protects_the_session_again(lost, renew):
    _, new = lost
    newest = _renewed_by_an_earlier_build(renew, new, at(minutes=14))
    use(newest, at(minutes=15))
    third = renew(newest, at(minutes=28))
    assert credentials(renew(newest, at(hours=3))) == credentials(third)


def test_closing_late_repeats_returns_live_sessions_to_the_short_grace(
        lost, renew):
    old, new = lost
    assert mobile_auth.close_late_repeats() == 1
    assert family().used_generation == 0
    assert mobile_auth.close_late_repeats(apply=True) == 1
    assert (family().used_generation, family().used_at) == (None, None)
    assert mobile_auth.close_late_repeats(apply=True) == 0
    # The sign-in itself goes on, and its next renewal is protected again.
    use(new, at(minutes=1))
    newest = renew(new, at(minutes=14))
    assert credentials(renew(new, at(hours=3))) == credentials(newest)
    assert mobile_auth.close_late_repeats(apply=True) == 1
    refused(lambda: renew(new, at(hours=4)), "refresh_reuse")


# ── Derivation keys ─────────────────────────────────────────────────────────

def _switch_key(app):
    """Make another key active and keep the old one; returns the old version."""
    version = app.config["MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION"]
    app.config["MOBILE_AUTH_DERIVATION_KEYRING"] = {
        **app.config["MOBILE_AUTH_DERIVATION_KEYRING"], "next-v1": b"n" * 32}
    app.config["MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION"] = "next-v1"
    return version


def _retire(version, when, leaked=False):
    ended = [mobile_auth.end_session_with_key(row, version, leaked, when)
             for row in mobile_auth.sessions_with_key(version, leaked, when)]
    return [result for result in ended if result is not None]


def test_a_key_can_be_retired_by_ending_the_sessions_that_need_it(
        app, lost, renew, provider):
    old, _ = lost
    when = provider["clock"] = at(hours=1)
    untouched = mobile_auth.login("lost-answer", "correct", now=when)
    for leaked in (False, True):
        with pytest.raises(mobile_credentials.CredentialConfigurationError):
            mobile_auth.sessions_with_key(
                app.config["MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION"], leaked)
    version = _switch_key(app)
    assert len(mobile_auth.sessions_with_key(version, now=when)) == 1
    assert MobileAuthSession.query.filter_by(revoked_at=None).count() == 2
    newer = renew(untouched, when)   # needs the new key, not the old one
    ended, = _retire(version, when)
    assert ended.provider_refresh_token == "provider-refresh"
    assert MobileAuthSession.query.filter(
        MobileAuthSession.revoked_at.is_not(None)).one(
        ).revoked_reason == "derivation_key_retired"
    refused(lambda: renew(old, when), "refresh_revoked")
    _remove_key(app)
    mobile_auth.validate_derivation_key_readiness(now=when)
    assert use(newer, when).family.revoked_at is None


def test_a_session_that_stops_needing_the_key_meanwhile_is_left_alone(
        app, lost, renew):
    """The list may be old by the time a session's turn comes."""
    _, new = lost
    when = at(hours=1)
    listed = family().id
    renew(mobile_auth.login("lost-answer", "correct", now=RENEWED), RENEWED)
    version = _switch_key(app)
    # The other one goes on needing the key; that must not decide for this one.
    assert len(mobile_auth.sessions_with_key(version, now=when)) == 2
    newest = renew(new, when)   # used, and renewed with the new key
    later = when + timedelta(minutes=6)
    assert mobile_auth.end_session_with_key(listed, version, now=later) is None
    assert use(newest, later).family.revoked_at is None
    other, = mobile_auth.sessions_with_key(version, now=later)
    assert other != listed


def test_a_session_ended_meanwhile_is_not_ended_twice(lost):
    old, _ = lost
    row = family().id
    _sign_out(old)
    assert mobile_auth._end_live_family(row, "credential_change", at()) is None
    assert family().revoked_reason == "logout"


def test_a_leaked_key_ends_every_session_that_ever_used_it(
        app, lost, renew, provider):
    """The key gives the current pair too, so a used pair is no protection."""
    _, new = lost
    use(new, at(seconds=1))
    when = provider["clock"] = at(minutes=10)
    never_renewed = mobile_auth.login("lost-answer", "correct", now=when)
    renewed_since = renew(mobile_auth.login(
        "lost-answer", "correct", now=when), when)
    version = _switch_key(app)
    renewed_since = renew(renewed_since, at(minutes=20))
    only_new_key = renew(mobile_auth.login(
        "lost-answer", "correct", now=at(minutes=20)), at(minutes=20))
    when = at(minutes=26)
    assert _retire(version, when) == []
    assert len(mobile_auth.sessions_with_key(version, True, when)) == 2
    assert len(_retire(version, when, leaked=True)) == 2
    for ended in (new, renewed_since):
        refused(lambda: use(ended, when), "access_expired",
                code="AUTH_SESSION_EXPIRED")
    provider["clock"] = when
    for alive in (renew(never_renewed, when), only_new_key):
        assert use(alive, when).family.revoked_at is None
    assert mobile_auth.sessions_with_key(version, True, when) == []


@pytest.fixture
def many(app, renew, provider, monkeypatch):
    """Sessions with their own provider sign-in, and what was revoked there."""
    authenticate, state = cognito_service.authenticate, {"names": [], "gone": []}

    def named(*args):
        result = authenticate(*args)
        result["tokens"]["refresh_token"] = state["names"][-1]
        return result

    def sign_in(name, renewed=True):
        state["names"].append(name)
        now = provider["clock"] = datetime.utcnow() - timedelta(minutes=20)
        issued = mobile_auth.login("lost-answer", "correct", now=now)
        if not renewed:
            return issued
        return renew(issued, now + timedelta(minutes=1))

    monkeypatch.setattr(cognito_service, "authenticate", named)
    monkeypatch.setattr(
        cognito_service, "revoke_token", state["gone"].append)
    state["sign_in"] = sign_in
    return state


def _alive():
    db.session.expire_all()
    return MobileAuthSession.query.filter_by(revoked_at=None).count()


@pytest.mark.parametrize("option", [[], ["--leaked"]], ids=["needed", "leaked"])
@pytest.mark.parametrize("stop", ["storage", "killed"])
def test_retiring_a_key_can_stop_halfway_and_be_run_again(
        app, many, provider, monkeypatch, option, stop):
    for name in ("one", "two", "three", "four"):
        issued = many["sign_in"](name)
        if option:   # already in use: only --leaked finds it
            use(issued, provider["clock"] + timedelta(minutes=1))
    others = [many["sign_in"]("never-renewed", renewed=False)]
    version = _switch_key(app)
    others.append(many["sign_in"]("new-key"))
    command = ["mobile-auth-retire-key", version, *option]
    runner = app.test_cli_runner()
    assert "sessions found: 4, ended: 0" in runner.invoke(args=command).output
    assert (_alive(), many["gone"]) == (6, [])

    end, turns = mobile_auth._revoke_family_and_commit, []

    def third_fails(*args):
        turns.append(1)
        if len(turns) == 3:
            db.session.rollback()
            if stop == "killed":
                raise KeyboardInterrupt
            raise mobile_auth._failure(
                "AUTH_TEMPORARILY_UNAVAILABLE", 503, True, "storage_unavailable")
        return end(*args)

    monkeypatch.setattr(mobile_auth, "_revoke_family_and_commit", third_fails)
    result = runner.invoke(args=[*command, "--apply"])
    assert result.exit_code == 1
    if stop == "storage":
        assert ("stopped: storage_unavailable. sessions found: 4, ended: 2. "
                "Run the same command again.") in result.output
        assert isinstance(result.exception, SystemExit)   # no raw error
    # Whoever was ended is signed out at the provider as well, nobody else.
    assert _alive() == 4 and len(many["gone"]) == 2

    result = runner.invoke(args=[*command, "--apply"])
    assert (result.exit_code, result.output.strip()) == (
        0, "sessions found: 2, ended: 2")
    assert sorted(many["gone"]) == ["four", "one", "three", "two"]
    result = runner.invoke(args=[*command, "--apply"])
    assert "sessions found: 0, ended: 0" in result.output
    assert len(many["gone"]) == 4 and _alive() == 2
    for issued in others:
        renewed = mobile_auth.refresh(issued.refresh_credential)
        assert mobile_auth.authenticate_access(
            renewed.access_credential).family.revoked_at is None


def test_a_failed_provider_sign_out_does_not_stop_the_others(
        app, many, monkeypatch):
    for name in ("one", "two", "three"):
        many["sign_in"](name)
    version = _switch_key(app)

    def revoke(token):
        many["gone"].append(token)
        if token == "one":
            raise cognito_service.CognitoServiceError("down", "InternalErrorException")

    monkeypatch.setattr(cognito_service, "revoke_token", revoke)
    result = app.test_cli_runner().invoke(
        args=["mobile-auth-retire-key", version, "--apply"])
    assert (result.exit_code, result.output.strip()) == (
        0, "sessions found: 3, ended: 3, provider sign-out failed: 1")
    assert sorted(many["gone"]) == ["one", "three", "two"] and _alive() == 0


def test_closing_repeats_reports_a_storage_failure(app, lost, monkeypatch):
    def fails():
        raise RuntimeError("storage")

    with monkeypatch.context() as broken:
        broken.setattr(db.session, "commit", fails)
        result = app.test_cli_runner().invoke(
            args=["mobile-auth-close-repeats", "--apply"])
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit)
    assert ("stopped: storage_unavailable. Run the same command again."
            in result.output)
    assert family().used_generation == 0


def test_a_key_is_needed_shortly_after_the_first_use(app, lost):
    """The buffer counts from the last moment the pair can be derived."""
    _, new = lost
    use(new, at(minutes=10))
    _remove_key(app)
    buffer = app.config["MOBILE_AUTH_DERIVATION_KEY_RETENTION_BUFFER_SECONDS"]
    last = at(minutes=10, seconds=10 + buffer)
    with pytest.raises(mobile_credentials.CredentialConfigurationError):
        mobile_auth.validate_derivation_key_readiness(now=last)
    mobile_auth.validate_derivation_key_readiness(
        now=last + timedelta(seconds=1))


def test_without_a_repeat_key_a_key_is_needed_as_long_as_before(
        app, provider, renew):
    renew(mobile_auth.login("lost-answer", "correct", now=NOW), RENEWED, key=None)
    _remove_key(app)
    with pytest.raises(mobile_credentials.CredentialConfigurationError):
        mobile_auth.validate_derivation_key_readiness(now=at(minutes=5))
    mobile_auth.validate_derivation_key_readiness(now=at(minutes=6))


def test_a_renewal_by_an_earlier_build_needs_its_key_no_longer_than_before(
        app, lost, renew):
    _, new = lost
    use(new, at(seconds=1))
    _renewed_by_an_earlier_build(renew, new, at(minutes=14))
    _remove_key(app)
    mobile_auth.validate_derivation_key_readiness(now=at(hours=1))


def test_the_operator_commands_count_first_and_print_no_session(app, lost):
    runner = app.test_cli_runner()
    public_id = family().family_id
    active = app.config["MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION"]
    for command, code, text in (
            (["mobile-auth-close-repeats"], 0, "sessions found: 1"),
            (["mobile-auth-retire-key", active], 1, "active"),
            (["mobile-auth-retire-key", "unknown"], 1, "unknown key version"),
            (["mobile-auth-close-repeats", "--apply"], 0, "sessions changed: 1")):
        result = runner.invoke(args=command)
        assert result.exit_code == code and text in result.output, result.output
        assert public_id not in result.output
    assert MobileAuthSession.query.filter_by(revoked_at=None).count() == 1


def _remove_key(app):
    app.config["MOBILE_AUTH_DERIVATION_KEYRING"] = {"next-v1": b"n" * 32}
    app.config["MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION"] = "next-v1"


def test_a_key_is_needed_while_a_replacement_is_unused(app, lost):
    _remove_key(app)
    for when in (at(hours=1), at(days=6)):
        with pytest.raises(mobile_credentials.CredentialConfigurationError):
            mobile_auth.validate_derivation_key_readiness(now=when)
    mobile_auth.validate_derivation_key_readiness(now=at(days=7))


def test_a_key_is_released_after_the_first_use(app, lost):
    _, new = lost
    use(new, at(hours=0, minutes=1))
    _remove_key(app)
    with pytest.raises(mobile_credentials.CredentialConfigurationError):
        mobile_auth.validate_derivation_key_readiness(now=at(minutes=5))
    mobile_auth.validate_derivation_key_readiness(now=at(minutes=7))


def test_a_revoked_access_part_is_never_made_valid_again(lost, renew):
    old, _ = lost
    MobileAccessCredential.query.filter_by(generation=1).one().revoked_at = at(hours=1)
    db.session.commit()
    refused(lambda: renew(old, at(hours=2)), "refresh_replay_unavailable",
            code="AUTH_TEMPORARILY_UNAVAILABLE", retryable=True)
    row = MobileAccessCredential.query.filter_by(generation=1).one()
    assert row.revoked_at == at(hours=1) and row.expires_at == RENEWED + TTL


def test_a_repeat_without_its_key_is_retryable_and_changes_nothing(
        app, lost, renew):
    old, _ = lost
    _remove_key(app)
    before = family().version
    refused(lambda: renew(old, at(minutes=10)), "refresh_replay_unavailable",
            code="AUTH_TEMPORARILY_UNAVAILABLE", retryable=True)
    assert family().version == before and family().revoked_at is None
