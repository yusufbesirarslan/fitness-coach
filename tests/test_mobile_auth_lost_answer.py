"""A renewal whose answer never arrived stays repeatable until it is used.

The consumed credential returns its ONE replacement as long as nothing from
that replacement was used. The first use, by a request or by a renewal, closes
this; repeats then have the short grace and afterwards end the session.
"""

import calendar
from datetime import datetime, timedelta

import pytest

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
    state = {"clock": NOW, "calls": 0, "hook": None}

    def token():
        expiry = calendar.timegm((state["clock"] + timedelta(hours=1)).timetuple())
        return f"provider-access-{expiry}"

    def validate(value, expected_use, leeway_seconds=0):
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


@pytest.fixture
def renew(provider):
    def call(issued, when):
        provider["clock"] = when
        return mobile_auth.refresh(issued.refresh_credential, now=when)
    return call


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
    assert family().proven_generation == 1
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


def test_only_the_first_use_writes(lost):
    _, new = lost
    use(new, at(seconds=1))
    grace = MobileRefreshCredential.query.filter_by(
        generation=0).one().grace_expires_at
    use(new, at(seconds=9))
    assert MobileRefreshCredential.query.filter_by(
        generation=0).one().grace_expires_at == grace


def test_a_refused_request_is_not_a_use(lost, renew):
    old, new = lost
    refused(lambda: use(new, at(minutes=16)), "access_expired",
            code="AUTH_SESSION_EXPIRED")
    assert family().proven_generation == 0
    assert credentials(renew(old, at(minutes=17))) == credentials(new)


def test_a_first_use_that_cannot_be_saved_fails_closed(
        lost, renew, monkeypatch):
    old, new = lost
    commit = db.session.commit
    monkeypatch.setattr(db.session, "commit", lambda: (_ for _ in ()).throw(
        RuntimeError("storage")))
    refused(lambda: use(new, at(seconds=5)), "storage_unavailable",
            code="AUTH_TEMPORARILY_UNAVAILABLE", retryable=True)
    monkeypatch.setattr(db.session, "commit", commit)
    assert family().proven_generation == 0
    assert credentials(renew(old, at(seconds=20))) == credentials(new)
    use(new, at(seconds=21))
    assert family().proven_generation == 1


# ── Stolen sign-ins ─────────────────────────────────────────────────────────

def test_thief_repeats_first_then_the_real_app(lost, renew):
    old, _ = lost
    stolen = renew(old, at(hours=1))
    use(stolen, at(hours=1, seconds=1))
    refused(lambda: renew(old, at(hours=2)), "refresh_reuse")
    refused(lambda: use(stolen, at(hours=2)), "access_expired",
            code="AUTH_SESSION_EXPIRED")
    refused(lambda: renew(stolen, at(hours=2)), "refresh_revoked")


def test_real_app_repeats_first_then_the_thief(lost, renew):
    old, _ = lost
    real = renew(old, at(hours=1))
    use(real, at(hours=1, seconds=1))
    refused(lambda: renew(old, at(hours=2)), "refresh_reuse")
    refused(lambda: renew(real, at(hours=2)), "refresh_revoked")


def test_two_holders_of_the_same_new_sign_in_end_at_the_next_renewal(
        lost, renew):
    old, _ = lost
    real, thief = renew(old, at(hours=1)), renew(old, at(hours=1))
    assert real == thief
    use(real, at(hours=1, seconds=1))
    use(thief, at(hours=1, seconds=2))
    use(renew(real, at(hours=1, minutes=14)), at(hours=1, minutes=14, seconds=1))
    refused(lambda: renew(thief, at(hours=1, minutes=15)), "refresh_reuse")
    assert family().revoked_reason == "refresh_reuse"


def test_an_older_sign_in_is_reuse_even_while_the_newest_is_unused(lost, renew):
    old, new = lost
    use(new, at(seconds=1))
    renew(new, at(minutes=14))
    refused(lambda: renew(old, at(minutes=15)), "refresh_reuse")
    assert family().revoked_reason == "refresh_reuse"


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
    validate = mobile_auth._validate_provider

    def sign_out_meanwhile(*args):
        claims = validate(*args)
        _sign_out(old)
        return claims

    monkeypatch.setattr(mobile_auth, "_validate_provider", sign_out_meanwhile)
    refused(lambda: use(new, at(seconds=5)), "access_expired",
            code="AUTH_SESSION_EXPIRED")
    assert family().proven_generation == 0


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


# ── Sessions and builds without the new column ──────────────────────────────

def test_a_session_with_unknown_state_keeps_the_short_grace(lost, renew):
    old, new = lost
    family().proven_generation = None
    db.session.commit()
    use(new, at(seconds=1))
    assert family().proven_generation is None
    assert credentials(renew(old, at(seconds=10))) == credentials(new)
    refused(lambda: renew(old, at(seconds=11)), "refresh_reuse")


def test_the_next_renewal_protects_a_session_with_unknown_state(lost, renew):
    _, new = lost
    family().proven_generation = None
    db.session.commit()
    second = renew(new, at(minutes=14))
    assert credentials(renew(new, at(hours=3))) == credentials(second)


def test_a_renewal_by_an_earlier_build_keeps_the_short_grace(lost, renew):
    """An earlier build renews without moving `proven_generation`."""
    _, new = lost
    use(new, at(seconds=1))
    renew(new, at(minutes=14))
    family().proven_generation = 0
    db.session.commit()
    refused(lambda: renew(new, at(minutes=15)), "refresh_reuse")


def test_a_replacement_renewed_by_an_earlier_build_counts_as_used(lost, renew):
    old, new = lost
    renew(new, at(minutes=14))
    family().proven_generation = 0
    db.session.commit()
    refused(lambda: renew(old, at(minutes=15)), "refresh_reuse")


# ── Derivation keys ─────────────────────────────────────────────────────────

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


def test_a_repeat_without_its_key_is_retryable_and_changes_nothing(
        app, lost, renew):
    old, _ = lost
    _remove_key(app)
    before = family().version
    refused(lambda: renew(old, at(minutes=10)), "refresh_replay_unavailable",
            code="AUTH_TEMPORARILY_UNAVAILABLE", retryable=True)
    assert family().version == before and family().revoked_at is None
