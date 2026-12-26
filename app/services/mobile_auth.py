"""Transactional opaque mobile-session lifecycle."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hmac

from flask import current_app

from app.extensions import db
from app.observability import current_request_id
from app.models import (
    MobileAccessCredential, MobileAuthSession, MobileRefreshCredential, User,
)
from app.services import (
    auth_contract, cognito_identity, cognito_jwt, cognito_service,
    deleted_identity, mobile_credentials, session_store,
)
from app.services.ai_gate import (
    BlockingConcurrencyLimit, blocking_concurrency_slot,
)
from app.services.cognito_identity import reconcilable_local_user


@dataclass(frozen=True)
class IssuedSession:
    access_credential: str = field(repr=False)
    refresh_credential: str = field(repr=False)
    access_expires_at: datetime
    refresh_expires_at: datetime


@dataclass(frozen=True)
class MobilePrincipal:
    user: User
    family: MobileAuthSession
    claims: dict


@dataclass(frozen=True)
class LogoutResult:
    family_id: str | None = None
    provider_refresh_token: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _RefreshSnapshot:
    family_db_id: int
    parent_id: int
    public_family_id: str
    family_version: int
    parent_generation: int
    family_revoked_at: datetime | None
    parent_revoked_at: datetime | None
    parent_consumed_at: datetime | None
    parent_grace_expires_at: datetime | None
    provider_access_expires_at: datetime
    family_absolute_expires_at: datetime
    parent_expires_at: datetime
    access_expires_at: datetime
    coverage_deadline: datetime
    coverage_trigger: datetime
    encrypted_provider_refresh_token: str | None = field(repr=False)
    cognito_username: str
    cognito_sub: str
    # True: the parent is already consumed and its unused replacement only
    # needs a longer access lifetime. False: a normal renewal.
    extends_replacement: bool = False
    repeat_key_hash: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _RenewedProviderTokens:
    encrypted_access_token: str = field(repr=False)
    encrypted_refresh_token: str = field(repr=False)
    access_expires_at: datetime


class MobileAuthFailure(Exception):
    def __init__(self, code, status, retryable, reason, retry_after=None):
        super().__init__(reason)
        self.code = code
        self.status = status
        self.retryable = retryable
        self.reason = reason
        self.retry_after = retry_after


class _DefinitiveRefreshFailure(Exception):
    pass


def _failure(code, status, retryable, reason, retry_after=None):
    return MobileAuthFailure(
        code, status, retryable, reason, retry_after=retry_after)


def _security_event(event, family_id="-", category="auth", key_version="-"):
    current_app.logger.warning(
        "mobile_auth event=%s family=%s category=%s key_version=%s request_id=%s",
        event, family_id, category, key_version, current_request_id())


def calculate_access_expiry(now, family_absolute_expires_at):
    configured = now + timedelta(
        seconds=current_app.config["MOBILE_AUTH_ACCESS_TTL_SECONDS"])
    return min(configured, family_absolute_expires_at)


def _coverage(now, absolute_expires_at):
    access_exp = calculate_access_expiry(now, absolute_expires_at)
    # The provider token must stay valid for the whole life of the opaque
    # access credential. That used to be `access_exp + validation clock skew`,
    # because a token accepted N seconds past expiry needed N more seconds of
    # provider coverage. With leeway pinned to zero on both paths
    # (app/services/auth_contract.py) the skew term is structurally zero, so
    # the deadline IS the credential expiry. Behaviour is unchanged for every
    # host that used the default; a host that had set the retired key no longer
    # boots at all rather than silently getting different coverage here.
    deadline = access_exp
    trigger = max(
        now + timedelta(seconds=current_app.config[
            "MOBILE_AUTH_COGNITO_EXPIRY_LEEWAY_SECONDS"]),
        deadline,
    )
    return access_exp, deadline, trigger


def _claim_expiry(claims):
    try:
        return datetime.utcfromtimestamp(int(claims["exp"]))
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "provider_expiry_unavailable") from exc


def _resolve_user(claims):
    """The local row of the VERIFIED ID-token subject; bind or create it once.

    A row created or bound here is keyed by the provider username from the
    verified token, never by the identifier the login was submitted as (an
    e-mail alias or another casing): `User.username` must name the provider
    user, or recovery by that username cannot find the row.

    Binding or creating refuses a subject deleted by account deletion
    (`deleted_identity`): these are the only branches that could otherwise
    hand a deleted identity a local account from a login already in flight.
    """
    sub = (claims.get("sub") or "").strip()
    email = (claims.get("email") or "").strip().lower()
    if not sub:
        return None
    user = User.query.filter_by(cognito_sub=sub).first()
    if user is not None:
        if cognito_identity.diverges_from_provider(user, claims):
            _security_event("identity_divergent", category="identity")
        return user
    verified = claims.get("email_verified")
    if not email or (verified is not True and str(verified).lower() != "true"):
        return None
    username = cognito_identity.provider_username(claims)
    if username is None:
        return None
    user, denial = reconcilable_local_user(username, email, sub)
    if denial is not None:
        return None
    if user is not None:
        user.cognito_sub = sub
    else:
        user = User(
            username=username, email=email, cognito_sub=sub,
            full_name=claims.get("name") or username, language="tr")
        db.session.add(user)
    try:
        # LP-11: a subject `DELETE /api/v1/account` removed never gets a local
        # row back — not even from a login that authenticated before the
        # deletion. `login` rolls this write back on the failure.
        deleted_identity.refuse_if_deleted(sub)
    except deleted_identity.IdentityDeleted:
        _security_event("identity_deleted", category="identity")
        raise _failure(
            "AUTH_INVALID_CREDENTIALS", 401, False, "identity_deleted") from None
    return user


def _validate_provider(token, expected_use):
    try:
        # Expiry leeway comes from the cross-client contract, not from a local
        # config read: the web path reads the same module, so the two cannot
        # drift apart without the drift test noticing.
        return auth_contract.validate_provider_token(
            auth_contract.MOBILE, token, expected_use)
    except cognito_jwt.TokenValidationError as exc:
        if auth_contract.is_transient_validation_reason(exc.reason):
            _security_event("jwks_unavailable", category="provider")
            raise _failure(
                "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
                "jwks_unavailable") from exc
        raise _failure(
            "AUTH_INVALID_CREDENTIALS", 401, False,
            "provider_token_invalid") from exc


def _validate_refreshed_provider(token, expected_sub):
    """Validate renewed access material using refresh failure semantics."""
    try:
        claims = auth_contract.validate_provider_token(
            auth_contract.MOBILE, token, auth_contract.REQUEST_TOKEN_USE)
    except cognito_jwt.TokenValidationError as exc:
        if auth_contract.is_transient_validation_reason(exc.reason):
            _security_event("jwks_unavailable", category="provider")
            raise _failure(
                "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
                "jwks_unavailable") from exc
        raise _DefinitiveRefreshFailure("provider_token_invalid") from exc
    if not claims.get("sub") or claims.get("sub") != expected_sub:
        raise _DefinitiveRefreshFailure("provider_subject_mismatch")
    try:
        provider_exp = _claim_expiry(claims)
    except MobileAuthFailure as exc:
        raise _DefinitiveRefreshFailure(
            "provider_token_invalid") from exc
    return claims, provider_exp


def _credential_fence(username):
    """Read the account's credential epoch BEFORE authenticating at the provider.

    `login` reaches Cognito over the network and only then writes its family
    row, so seconds can pass between "this password is correct" and "this
    session exists". A password reset committed inside that window changed the
    password AFTER this login authenticated, and collected the families to
    revoke BEFORE this one existed — the family would be born already stale,
    with nothing left to revoke it. That is the whole race, and it is not a
    narrow one: it is as wide as one Cognito round-trip.

    The epoch answers it without a clock and without a timeout. It is read here,
    then re-read under a row lock next to the INSERT (see
    `_assert_credential_unchanged`). The rows are found by
    `cognito_identity.local_users_for_identifier`, the SAME rule
    `account_recovery` resolves a reset's account by: the provider accepts
    `Alice`, `alice` and the account's e-mail alias as one user, so a login as
    any of them is fenced against a reset submitted as any other.

    Returns `{user_id: epoch}` for every local row the identifier can name —
    empty for an account with no local row yet. More than one row means local
    data is ambiguous by case; no row is picked here, the provider's verified
    subject picks it after the call and the epoch captured for THAT row is the
    one compared. Leaves no transaction open: the provider call is next and a
    pooled connection must not sit idle inside one for the length of it.
    """
    try:
        rows = cognito_identity.local_users_for_identifier(
            username, User.id, User.credential_epoch)
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc
    db.session.rollback()
    return {user_id: epoch for user_id, epoch in rows}


def _assert_credential_unchanged(user, fence):
    """Refuse a session whose credential changed while we were authenticating.

    Runs inside the transaction that inserts the family and takes a row lock on
    the account, so neither this check nor that INSERT can interleave with the
    bump in `_fence_credential_change`. Only two orderings remain: the bump
    commits first and the epochs differ here, or this family commits first and
    the family sweep — which runs strictly after the bump commits — sees it.
    There is no third one, which is why no timestamp and no timeout appears
    anywhere in the fence.

    A row this login created or reconciled during the provider call has no
    fenced epoch of its own. Requiring 0 from it is not a guess: the only writer
    of the epoch is a reset, which resolves its account with the same
    case-insensitive username/e-mail rule the fence read used, so a row carrying
    a non-zero epoch was reset under an identifier this login's fence would
    have covered.
    """
    expected = fence.get(user.id, 0)
    try:
        current = db.session.query(User.credential_epoch).filter(
            User.id == user.id).with_for_update().scalar()
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc
    if current is None or current != expected:
        _security_event("credential_changed_during_login", category="credential")
        raise _failure(
            "AUTH_INVALID_CREDENTIALS", 401, False,
            "credential_changed_during_login")


def login(username, password, now=None):
    now = now or datetime.utcnow()
    fence = _credential_fence(username)
    try:
        with blocking_concurrency_slot():
            try:
                result = cognito_service.authenticate(username, password)
                tokens = dict(result["tokens"])
            except cognito_service.CognitoServiceError as exc:
                if exc.code == "UserNotConfirmedException":
                    _security_event("unconfirmed_account")
                    raise _failure(
                        "AUTH_INVALID_CREDENTIALS", 401, False,
                        "invalid_credentials") from exc
                if exc.code in {
                        "TooManyRequestsException", "InternalErrorException",
                        "LimitExceededException", "ServiceUnavailableException",
                        "JWKSUnavailable", ""}:
                    raise _failure(
                        "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
                        "provider_unavailable") from exc
                raise _failure(
                    "AUTH_INVALID_CREDENTIALS", 401, False,
                    "invalid_credentials") from exc
            except Exception as exc:
                raise _failure(
                    "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
                    "provider_response_invalid") from exc

            id_claims = _validate_provider(tokens.get("id_token", ""), "id")
            access_claims = _validate_provider(
                tokens.get("access_token", ""), "access")
            if (not id_claims.get("sub")
                    or id_claims.get("sub") != access_claims.get("sub")):
                raise _failure(
                    "AUTH_INVALID_CREDENTIALS", 401, False,
                    "provider_subject_mismatch")
            absolute_exp = now + timedelta(
                days=current_app.config["MOBILE_AUTH_REFRESH_ABSOLUTE_DAYS"])
            access_exp, deadline, trigger = _coverage(now, absolute_exp)
            provider_exp = _claim_expiry(access_claims)
            if provider_exp <= trigger:
                tokens = cognito_service.refresh_tokens(
                    tokens.get("refresh_token", ""), username)
                access_claims = _validate_provider(
                    tokens.get("access_token", ""), "access")
                if access_claims.get("sub") != id_claims.get("sub"):
                    raise _failure(
                        "AUTH_INVALID_CREDENTIALS", 401, False,
                        "provider_subject_mismatch")
                provider_exp = _claim_expiry(access_claims)
            if provider_exp <= deadline:
                _security_event(
                    "provider_coverage_insufficient", category="provider")
                raise _failure(
                    "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
                    "provider_coverage_insufficient")
    except BlockingConcurrencyLimit as exc:
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "blocking_capacity_exhausted", retry_after=15) from exc
    except MobileAuthFailure:
        db.session.rollback()
        raise
    except cognito_service.CognitoServiceError as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "provider_renewal_failed") from exc
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "session_commit_failed") from exc

    try:
        user = _resolve_user(id_claims)
        if user is None:
            raise _failure(
                "AUTH_INVALID_CREDENTIALS", 401, False,
                "local_identity_unavailable")
        _assert_credential_unchanged(user, fence)
        access_raw = mobile_credentials.generate_credential()
        refresh_raw = mobile_credentials.generate_credential()
        family = MobileAuthSession(
            family_id=mobile_credentials.generate_credential(),
            user_id=user.id,
            cognito_username=username,
            cognito_sub=id_claims["sub"],
            cognito_access_token=session_store.encrypt_token(tokens["access_token"]),
            cognito_refresh_token=session_store.encrypt_token(tokens["refresh_token"]),
            cognito_access_expires_at=provider_exp,
            absolute_expires_at=absolute_exp,
            version=1, created_at=now, last_used_at=now, updated_at=now,
        )
        db.session.add(family)
        db.session.flush()
        db.session.add_all([
            MobileAccessCredential(
                session_id=family.id,
                credential_hash=mobile_credentials.hash_credential(access_raw),
                generation=0, issued_at=now, expires_at=access_exp),
            MobileRefreshCredential(
                session_id=family.id,
                credential_hash=mobile_credentials.hash_credential(refresh_raw),
                generation=0, issued_at=now, expires_at=absolute_exp),
        ])
        db.session.commit()
        return IssuedSession(access_raw, refresh_raw, access_exp, absolute_exp)
    except MobileAuthFailure:
        db.session.rollback()
        raise
    except cognito_service.CognitoServiceError as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "provider_renewal_failed") from exc
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "session_commit_failed") from exc


# Revocation reasons recorded on the family rather than spelled by callers.
# MobileAuthSession.revoked_reason is String(40).
CREDENTIAL_CHANGE_REASON = "credential_change"
GLOBAL_LOGOUT_REASON = "global_logout"
KEY_RETIRED_REASON = "derivation_key_retired"


def _revoke_family(family, reason, now):
    family.revoked_at = family.revoked_at or now
    family.revoked_reason = family.revoked_reason or reason
    family.cognito_access_token = None
    family.cognito_refresh_token = None
    MobileAccessCredential.query.filter_by(session_id=family.id).update(
        {MobileAccessCredential.revoked_at: now}, synchronize_session=False)
    MobileRefreshCredential.query.filter_by(session_id=family.id).update(
        {MobileRefreshCredential.revoked_at: now}, synchronize_session=False)


def _revoke_family_and_commit(family, reason, now):
    """Persist irreversible local revocation or raise a normalized retry."""
    try:
        _revoke_family(family, reason, now)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc


def _is_first_use(family, generation):
    """True when `generation` was never used and its first use matters."""
    return (family.used_generation is not None
            and family.used_generation < generation)


def _record_first_use(family_id, access_id, generation, now):
    """Commit that a renewed credential is being used, before anything else.

    From this commit its consumed parent is no longer repeatable, whatever
    becomes of the request. If it cannot be saved the request fails as
    retryable: a used replacement must never look unused.

    Returns the family and access rows read again after the commit released
    the lock, so a session ended at that moment is refused as ended.
    """
    try:
        family = (MobileAuthSession.query.filter_by(id=family_id)
                  .populate_existing().with_for_update().one_or_none())
        live = family is not None and family.revoked_at is None
        if live and _is_first_use(family, generation):
            family.used_generation, family.used_at = generation, now
            db.session.commit()
        else:
            db.session.rollback()
        family = db.session.get(MobileAuthSession, family_id)
        row = db.session.get(MobileAccessCredential, access_id)
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc
    if (family is None or row is None or family.revoked_at is not None
            or row.revoked_at is not None):
        raise _failure("AUTH_SESSION_EXPIRED", 401, False, "access_expired")
    return family, row


def authenticate_access(raw_access, now=None):
    now = now or datetime.utcnow()
    try:
        digest = mobile_credentials.hash_credential(raw_access)
    except mobile_credentials.InvalidMobileCredential as exc:
        raise _failure(
            "AUTH_SESSION_EXPIRED", 401, False, "access_invalid") from exc
    try:
        row = MobileAccessCredential.query.filter_by(credential_hash=digest).first()
        family = (db.session.get(MobileAuthSession, row.session_id)
                  if row is not None else None)
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc
    if row is None or not hmac.compare_digest(row.credential_hash, digest):
        raise _failure("AUTH_SESSION_EXPIRED", 401, False, "access_invalid")
    if (family is None or row.revoked_at is not None
            or family.revoked_at is not None):
        raise _failure("AUTH_SESSION_EXPIRED", 401, False, "access_expired")
    if family.absolute_expires_at <= now:
        _revoke_family_and_commit(family, "absolute_expired", now)
        raise _failure("AUTH_SESSION_EXPIRED", 401, False, "access_expired")
    # Whoever presents it holds it, also when this request is refused below.
    if _is_first_use(family, row.generation):
        family, row = _record_first_use(
            family.id, row.id, row.generation, now)
    if row.expires_at <= now:
        raise _failure("AUTH_SESSION_EXPIRED", 401, False, "access_expired")
    try:
        provider_access = session_store.decrypt_token(family.cognito_access_token)
    except Exception as exc:
        _revoke_family_and_commit(
            family, "provider_ciphertext_invalid", now)
        raise _failure(
            "AUTH_SESSION_EXPIRED", 401, False,
            "provider_ciphertext_invalid") from exc
    try:
        claims = _validate_provider(provider_access, "access")
    except MobileAuthFailure as exc:
        if exc.code == "AUTH_TEMPORARILY_UNAVAILABLE":
            raise
        _revoke_family_and_commit(
            family, "provider_validation_failed", now)
        raise _failure(
            "AUTH_SESSION_EXPIRED", 401, False,
            "provider_validation_failed") from exc
    try:
        user = db.session.get(User, family.user_id)
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc
    sub = claims.get("sub")
    if (user is None or not family.cognito_sub or sub != family.cognito_sub
            or user.cognito_sub != family.cognito_sub):
        _revoke_family_and_commit(family, "ownership_mismatch", now)
        raise _failure(
            "AUTH_SESSION_EXPIRED", 401, False, "ownership_mismatch")
    return MobilePrincipal(user, family, claims)


def _refresh_failed(reason):
    return _failure("AUTH_REFRESH_FAILED", 401, False, reason)


def _repeats_own_renewal(parent, repeat_key_hash):
    """True for the client that consumed `parent`: only it knows the key."""
    return (parent.repeat_key_hash is not None and repeat_key_hash is not None
            and hmac.compare_digest(parent.repeat_key_hash, repeat_key_hash))


def _replacement_unused(family, parent):
    """True while nobody has used anything issued by the consumed `parent`."""
    if family.used_generation != parent.generation:
        return False
    child = db.session.get(
        MobileRefreshCredential, parent.replacement_refresh_id)
    return child is not None and child.consumed_at is None


def _repeat_allowed(family, parent, repeat_key_hash, now):
    """Whether a consumed `parent` may return its one replacement again.

    Everybody has the short grace after the renewal. The client that made the
    renewal may also repeat it while the replacement is unused, and for the
    same short time after the first use, for copies already on their way.
    """
    if not _after_short_grace(parent, now):
        return True
    if not _repeats_own_renewal(parent, repeat_key_hash):
        return False
    if _replacement_unused(family, parent):
        return True
    return (family.used_generation == parent.generation + 1
            and family.used_at is not None
            and now <= family.used_at + timedelta(seconds=current_app.config[
                "MOBILE_AUTH_REFRESH_RETRY_GRACE_SECONDS"]))


def _replacement_needs_extension(family, parent, repeat_key_hash, now):
    """True when an unused replacement has under half an access life left.

    Only for the client that made the renewal; nobody else gets more time.
    """
    if not (_repeats_own_renewal(parent, repeat_key_hash)
            and _replacement_unused(family, parent)):
        return False
    current = parent.replacement_access_expires_at
    half_life = timedelta(
        seconds=current_app.config["MOBILE_AUTH_ACCESS_TTL_SECONDS"]) / 2
    return (current - now < half_life
            and calculate_access_expiry(
                now, family.absolute_expires_at) > current)


def _derive_replacement(parent, family, raw_refresh):
    """Re-derive the one replacement of `parent`; never create another."""
    try:
        pair = mobile_credentials.derive_replacement_pair(
            raw_refresh, family.family_id, parent.generation,
            parent.replacement_generation, parent.replacement_key_version,
            current_app.config["MOBILE_AUTH_DERIVATION_KEYRING"])
        access = db.session.get(
            MobileAccessCredential, parent.replacement_access_id)
        child = db.session.get(
            MobileRefreshCredential, parent.replacement_refresh_id)
        if (access is None or child is None
                or not hmac.compare_digest(
                    access.credential_hash,
                    mobile_credentials.hash_credential(pair.access))
                or not hmac.compare_digest(
                    child.credential_hash,
                    mobile_credentials.hash_credential(pair.refresh))):
            raise ValueError("replacement hash mismatch")
        return pair, access
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "refresh_replay_unavailable") from exc


def _after_short_grace(parent, now):
    return parent.grace_expires_at is None or now > parent.grace_expires_at


def _reissue_replacement(parent, family, raw_refresh, now):
    pair, _ = _derive_replacement(parent, family, raw_refresh)
    issued = IssuedSession(
        pair.access, pair.refresh,
        parent.replacement_access_expires_at,
        parent.replacement_refresh_expires_at)
    if _after_short_grace(parent, now):
        _security_event("refresh_late_repeat", family.family_id, "credential")
    db.session.rollback()
    return issued


def _snapshot_refresh(raw_refresh, digest, repeat_key_hash, now):
    """Lock and validate current state, then return only detached scalars."""
    try:
        located = db.session.query(
            MobileRefreshCredential.id,
            MobileRefreshCredential.session_id,
        ).filter_by(credential_hash=digest).first()
        if located is None:
            raise _refresh_failed("refresh_invalid")
        parent_id, family_id = located
        family = (MobileAuthSession.query.filter_by(id=family_id)
                  .with_for_update().one_or_none())
        parent = (MobileRefreshCredential.query.filter_by(
            id=parent_id, session_id=family_id).with_for_update().one_or_none())
        if family is None or parent is None:
            raise _refresh_failed("refresh_invalid")
        if not hmac.compare_digest(parent.credential_hash, digest):
            raise _refresh_failed("refresh_invalid")
        if family.revoked_at is not None or parent.revoked_at is not None:
            raise _refresh_failed("refresh_revoked")
        if family.absolute_expires_at <= now or parent.expires_at <= now:
            _revoke_family_and_commit(family, "refresh_expired", now)
            raise _refresh_failed("refresh_expired")
        extends_replacement = False
        if parent.consumed_at is not None:
            if not _repeat_allowed(family, parent, repeat_key_hash, now):
                _security_event(
                    "refresh_reuse", family.family_id, "credential")
                _revoke_family_and_commit(family, "refresh_reuse", now)
                raise _refresh_failed("refresh_reuse")
            if not _replacement_needs_extension(
                    family, parent, repeat_key_hash, now):
                return _reissue_replacement(parent, family, raw_refresh, now)
            extends_replacement = True
        provider_exp = family.cognito_access_expires_at
        if not isinstance(provider_exp, datetime):
            raise _failure(
                "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
                "provider_expiry_unavailable")
        access_exp, deadline, trigger = _coverage(
            now, family.absolute_expires_at)
        snapshot = _RefreshSnapshot(
            family_db_id=family.id,
            parent_id=parent.id,
            public_family_id=family.family_id,
            family_version=family.version,
            parent_generation=parent.generation,
            family_revoked_at=family.revoked_at,
            parent_revoked_at=parent.revoked_at,
            parent_consumed_at=parent.consumed_at,
            parent_grace_expires_at=parent.grace_expires_at,
            provider_access_expires_at=provider_exp,
            family_absolute_expires_at=family.absolute_expires_at,
            parent_expires_at=parent.expires_at,
            access_expires_at=access_exp,
            coverage_deadline=deadline,
            coverage_trigger=trigger,
            encrypted_provider_refresh_token=family.cognito_refresh_token,
            cognito_username=family.cognito_username,
            cognito_sub=family.cognito_sub,
            extends_replacement=extends_replacement,
            repeat_key_hash=repeat_key_hash,
        )
        if not extends_replacement and _is_first_use(
                family, parent.generation):
            # Presenting it is a use, also when the renewal fails below.
            family.used_generation, family.used_at = parent.generation, now
            db.session.commit()
        else:
            db.session.rollback()
        return snapshot
    except MobileAuthFailure:
        db.session.rollback()
        raise
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc


def _renew_provider_tokens(snapshot):
    """Prepare provider material while no database transaction or lock is held."""
    if snapshot.provider_access_expires_at > snapshot.coverage_trigger:
        return None
    try:
        with blocking_concurrency_slot():
            provider_refresh = session_store.decrypt_token(
                snapshot.encrypted_provider_refresh_token)
            if db.session().in_transaction():
                raise RuntimeError(
                    "provider renewal attempted during database transaction")
            tokens = cognito_service.refresh_tokens(
                provider_refresh, snapshot.cognito_username)
            _, provider_exp = _validate_refreshed_provider(
                tokens["access_token"], snapshot.cognito_sub)
            if provider_exp <= snapshot.coverage_deadline:
                _security_event(
                    "provider_coverage_insufficient",
                    snapshot.public_family_id,
                    "provider",
                )
                raise _failure(
                    "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
                    "provider_coverage_insufficient")
            return _RenewedProviderTokens(
                encrypted_access_token=session_store.encrypt_token(
                    tokens["access_token"]),
                encrypted_refresh_token=session_store.encrypt_token(
                    tokens["refresh_token"]),
                access_expires_at=provider_exp,
            )
    except BlockingConcurrencyLimit as exc:
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "blocking_capacity_exhausted", retry_after=15) from exc


def _snapshot_matches_current(snapshot, family, parent):
    return (
        family.family_id == snapshot.public_family_id
        and family.version == snapshot.family_version
        and family.revoked_at == snapshot.family_revoked_at
        and family.absolute_expires_at == snapshot.family_absolute_expires_at
        and family.cognito_access_expires_at
        == snapshot.provider_access_expires_at
        and family.cognito_refresh_token
        == snapshot.encrypted_provider_refresh_token
        and family.cognito_username == snapshot.cognito_username
        and family.cognito_sub == snapshot.cognito_sub
        and parent.generation == snapshot.parent_generation
        and parent.revoked_at == snapshot.parent_revoked_at
        and parent.consumed_at == snapshot.parent_consumed_at
        and parent.grace_expires_at == snapshot.parent_grace_expires_at
        and parent.expires_at == snapshot.parent_expires_at
    )


def _lock_and_revalidate_refresh(snapshot, raw_refresh, digest, now):
    """Return locked current rows, or replay a child committed by a winner."""
    try:
        family = db.session.get(
            MobileAuthSession, snapshot.family_db_id, with_for_update=True)
        parent = db.session.get(
            MobileRefreshCredential, snapshot.parent_id, with_for_update=True)
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc
    if (family is None or parent is None
            or parent.session_id != snapshot.family_db_id):
        db.session.rollback()
        raise _refresh_failed("refresh_invalid")
    if not hmac.compare_digest(parent.credential_hash, digest):
        db.session.rollback()
        raise _refresh_failed("refresh_invalid")
    if family.revoked_at is not None or parent.revoked_at is not None:
        db.session.rollback()
        raise _refresh_failed("refresh_revoked")
    if family.absolute_expires_at <= now or parent.expires_at <= now:
        _revoke_family_and_commit(family, "refresh_expired", now)
        raise _refresh_failed("refresh_expired")
    if parent.consumed_at is not None:
        # This request was acceptable when it started and lost a race while no
        # lock was held. That is a conflict to retry, never credential reuse.
        if not _repeat_allowed(family, parent, snapshot.repeat_key_hash, now):
            db.session.rollback()
            raise _failure(
                "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
                "refresh_conflict")
        if not _replacement_needs_extension(
                family, parent, snapshot.repeat_key_hash, now):
            return _reissue_replacement(parent, family, raw_refresh, now)
    if not _snapshot_matches_current(snapshot, family, parent):
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "refresh_conflict")
    return family, parent


def _persist_refresh(snapshot, raw_refresh, digest, renewed_tokens, now):
    """Revalidate under locks and commit exactly one child generation."""
    try:
        current = _lock_and_revalidate_refresh(
            snapshot, raw_refresh, digest, now)
        if isinstance(current, IssuedSession):
            return current
        family, parent = current
        child_generation = snapshot.parent_generation + 1
        key_version = current_app.config[
            "MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION"]
        pair = mobile_credentials.derive_replacement_pair(
            raw_refresh,
            snapshot.public_family_id,
            snapshot.parent_generation,
            child_generation,
            key_version,
            current_app.config["MOBILE_AUTH_DERIVATION_KEYRING"],
        )
        family_updates = {
            MobileAuthSession.version: snapshot.family_version + 1,
            MobileAuthSession.last_used_at: now,
            MobileAuthSession.updated_at: now,
        }
        if snapshot.repeat_key_hash is None:
            # Nothing to repeat later, so nothing is recorded either.
            family_updates.update({
                MobileAuthSession.used_generation: None,
                MobileAuthSession.used_at: None,
            })
        elif family.used_generation != snapshot.parent_generation:
            family_updates.update({
                MobileAuthSession.used_generation: snapshot.parent_generation,
                MobileAuthSession.used_at: now,
            })
        if renewed_tokens is not None:
            family_updates.update({
                MobileAuthSession.cognito_access_token:
                    renewed_tokens.encrypted_access_token,
                MobileAuthSession.cognito_refresh_token:
                    renewed_tokens.encrypted_refresh_token,
                MobileAuthSession.cognito_access_expires_at:
                    renewed_tokens.access_expires_at,
            })
        updated = (MobileAuthSession.query.filter_by(
            id=snapshot.family_db_id,
            version=snapshot.family_version,
            revoked_at=None,
        ).update(family_updates, synchronize_session=False))
        if updated != 1:
            raise _failure(
                "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
                "refresh_conflict")

        access = MobileAccessCredential(
            session_id=snapshot.family_db_id,
            credential_hash=mobile_credentials.hash_credential(pair.access),
            generation=child_generation,
            issued_at=now,
            expires_at=snapshot.access_expires_at,
        )
        child = MobileRefreshCredential(
            session_id=snapshot.family_db_id,
            credential_hash=mobile_credentials.hash_credential(pair.refresh),
            generation=child_generation,
            parent_id=snapshot.parent_id,
            issued_at=now,
            expires_at=snapshot.family_absolute_expires_at,
        )
        db.session.add_all([access, child])
        db.session.flush()
        parent.consumed_at = now
        parent.grace_expires_at = now + timedelta(seconds=current_app.config[
            "MOBILE_AUTH_REFRESH_RETRY_GRACE_SECONDS"])
        parent.repeat_key_hash = snapshot.repeat_key_hash
        parent.replacement_key_version = key_version
        parent.replacement_generation = child_generation
        parent.replacement_access_id = access.id
        parent.replacement_refresh_id = child.id
        parent.replacement_issued_at = now
        parent.replacement_access_expires_at = snapshot.access_expires_at
        parent.replacement_refresh_expires_at = (
            snapshot.family_absolute_expires_at)
        (MobileAccessCredential.query.filter(
            MobileAccessCredential.session_id == snapshot.family_db_id,
            MobileAccessCredential.generation < child_generation,
            MobileAccessCredential.revoked_at.is_(None)).update(
                {MobileAccessCredential.revoked_at: now},
                synchronize_session=False))
        db.session.commit()
        return IssuedSession(
            pair.access,
            pair.refresh,
            snapshot.access_expires_at,
            snapshot.family_absolute_expires_at,
        )
    except MobileAuthFailure:
        db.session.rollback()
        raise
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "refresh_transaction_failed") from exc


def _persist_extension(snapshot, raw_refresh, digest, renewed_tokens, now):
    """Return the same unused replacement with a usable access lifetime.

    No credential is created and no hash changes, so an earlier answer that
    arrives late still holds exactly this pair.
    """
    try:
        current = _lock_and_revalidate_refresh(
            snapshot, raw_refresh, digest, now)
        if isinstance(current, IssuedSession):
            return current
        family, parent = current
        pair, access = _derive_replacement(parent, family, raw_refresh)
        if access.revoked_at is not None:
            raise _failure(
                "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
                "refresh_replay_unavailable")
        access.expires_at = snapshot.access_expires_at
        parent.replacement_access_expires_at = snapshot.access_expires_at
        family.version = snapshot.family_version + 1
        family.last_used_at = now
        family.updated_at = now
        if renewed_tokens is not None:
            family.cognito_access_token = renewed_tokens.encrypted_access_token
            family.cognito_refresh_token = (
                renewed_tokens.encrypted_refresh_token)
            family.cognito_access_expires_at = renewed_tokens.access_expires_at
        issued = IssuedSession(
            pair.access, pair.refresh, snapshot.access_expires_at,
            parent.replacement_refresh_expires_at)
        late = _after_short_grace(parent, now)
        db.session.commit()
    except MobileAuthFailure:
        db.session.rollback()
        raise
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "refresh_transaction_failed") from exc
    if late:
        _security_event(
            "refresh_late_repeat", snapshot.public_family_id, "credential")
    return issued


def _revalidate_and_revoke_provider_failure(
        snapshot, raw_refresh, digest, reason, now):
    """Revoke only if the provider rejection still describes current state."""
    current = _lock_and_revalidate_refresh(
        snapshot, raw_refresh, digest, now)
    if isinstance(current, IssuedSession):
        return current
    family, _ = current
    public_family_id = family.family_id
    _revoke_family_and_commit(family, "provider_refresh_rejected", now)
    _security_event(
        "provider_refresh_rejected", public_family_id, "provider")
    raise _refresh_failed(reason)


def refresh(raw_refresh, repeat_key=None, now=None):
    """Rotate in two short transactions or repeat one committed child.

    `repeat_key` is a random value the client saves before it sends a renewal
    and sends again only to repeat that renewal. With it a lost answer can be
    fetched later, until the replacement is used. Without it, or with another
    one, a consumed credential has the short grace and then counts as reuse.
    """
    fixed_now = now
    phase_one_now = fixed_now or datetime.utcnow()
    try:
        digest = mobile_credentials.hash_credential(raw_refresh)
    except mobile_credentials.InvalidMobileCredential as exc:
        raise _refresh_failed("refresh_invalid") from exc

    snapshot = _snapshot_refresh(
        raw_refresh, digest, mobile_credentials.hash_repeat_key(repeat_key),
        phase_one_now)
    if isinstance(snapshot, IssuedSession):
        return snapshot
    try:
        renewed_tokens = _renew_provider_tokens(snapshot)
    except _DefinitiveRefreshFailure as exc:
        db.session.rollback()
        phase_two_now = fixed_now or datetime.utcnow()
        return _revalidate_and_revoke_provider_failure(
            snapshot, raw_refresh, digest, exc.args[0], phase_two_now)
    except MobileAuthFailure:
        db.session.rollback()
        raise
    except cognito_service.CognitoServiceError as exc:
        db.session.rollback()
        if exc.code in {"NotAuthorizedException", "UserNotFoundException",
                        "RefreshFailed"}:
            phase_two_now = fixed_now or datetime.utcnow()
            return _revalidate_and_revoke_provider_failure(
                snapshot,
                raw_refresh,
                digest,
                "provider_refresh_rejected",
                phase_two_now,
            )
        _security_event("provider_renewal_failed", category="provider")
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "provider_renewal_failed") from exc
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "refresh_transaction_failed") from exc
    phase_two_now = fixed_now or datetime.utcnow()
    persist = (_persist_extension if snapshot.extends_replacement
               else _persist_refresh)
    return persist(
        snapshot, raw_refresh, digest, renewed_tokens, phase_two_now)


def _family_id_for_credential(access_credential=None, refresh_credential=None):
    for raw, model in (
            (access_credential, MobileAccessCredential),
            (refresh_credential, MobileRefreshCredential)):
        if not raw:
            continue
        try:
            digest = mobile_credentials.hash_credential(raw)
        except mobile_credentials.InvalidMobileCredential:
            continue
        row = model.query.filter_by(credential_hash=digest).first()
        if row is not None and hmac.compare_digest(row.credential_hash, digest):
            return row.session_id
    return None


def prepare_logout(access_credential=None, refresh_credential=None, now=None):
    """Commit irreversible local revocation and return provider work in memory."""
    now = now or datetime.utcnow()
    try:
        family_id = _family_id_for_credential(
            access_credential, refresh_credential)
        if family_id is None:
            db.session.rollback()
            return LogoutResult()
        family = (MobileAuthSession.query.filter_by(id=family_id)
                  .with_for_update().one_or_none())
        if family is None or family.revoked_at is not None:
            db.session.rollback()
            return LogoutResult()
        provider_refresh = None
        if family.cognito_refresh_token:
            try:
                provider_refresh = session_store.decrypt_token(
                    family.cognito_refresh_token)
            except Exception:
                provider_refresh = None
        public_family_id = family.family_id
        _revoke_family_and_commit(family, "logout", now)
        return LogoutResult(public_family_id, provider_refresh)
    except MobileAuthFailure:
        raise
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc


def best_effort_provider_revoke(result):
    """Sign out at the provider; False when that was tried and failed."""
    if not result.provider_refresh_token:
        return True
    try:
        cognito_service.revoke_token(result.provider_refresh_token)
        return True
    except Exception:
        _security_event(
            "provider_revoke_failed", result.family_id or "-", "provider")
        return False


def _fence_credential_change(user_id):
    """Publish the credential change to logins still inside the provider call.

    One statement, so the increment happens in the database and no stale
    in-memory value can be written back: the caller already holds a `User`
    instance and a read-modify-write here would race with itself. The UPDATE
    takes the account's row lock, and the commit publishes the new epoch BEFORE
    `revoke_all_for_user` looks for families — which is what makes the two
    orderings in `_assert_credential_unchanged` exhaustive.

    It runs even when the account has no live family at all. That is precisely
    the case the family sweep cannot cover, because the family the racing login
    is about to create does not exist yet.

    Returns the number of rows fenced: 0 means the local account is gone, which
    leaves nothing to revoke and nothing to protect.
    """
    try:
        fenced = db.session.query(User).filter(User.id == user_id).update(
            {User.credential_epoch: User.credential_epoch + 1},
            synchronize_session=False)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc
    return fenced


def _end_live_family(family_id, reason, now, still_due=None):
    """Lock, end and commit one family; None when there is nothing to end.

    `still_due` is asked again under the family lock, for a caller whose list
    may be out of date by now.
    """
    try:
        family = (MobileAuthSession.query.filter_by(id=family_id)
                  .with_for_update().one_or_none())
        due = (family is not None and family.revoked_at is None
               and (still_due is None or still_due()))
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc
    if not due:
        db.session.rollback()
        return None
    provider_refresh = None
    if family.cognito_refresh_token:
        try:
            provider_refresh = session_store.decrypt_token(
                family.cognito_refresh_token)
        except Exception:
            provider_refresh = None
    public_family_id = family.family_id
    _revoke_family_and_commit(family, reason, now)
    _security_event(reason, public_family_id, "credential")
    return LogoutResult(public_family_id, provider_refresh)


def _revoke_live_families_for_user(user_id, reason, now):
    """Lock and revoke every currently live mobile family for one local user.

    Shared by credential-change and global web logout so those paths cannot
    drift on which rows die, how they die, or how a racing writer is handled.
    Does not move `credential_epoch`: that fence is a password-change concern
    and would refuse a later login that still presents a valid password.

    Each family is locked and committed on its own, the same shape as
    `purge_expired`, so a row a racing writer already revoked cannot stall the
    rest. The candidate list is read once. A refresh that snapshotted a family
    before this sweep cannot commit a child after it: `_lock_and_revalidate_refresh`
    refuses a non-null `revoked_at`, and the versioned family UPDATE is
    predicated on `revoked_at IS NULL`.

    Returns one LogoutResult per family revoked here, each carrying the provider
    refresh token decrypted BEFORE `_revoke_family` clears the ciphertext, so
    the caller can follow with a best-effort provider call. Storage failures
    surface as the normalized retryable MobileAuthFailure — a caller must be
    able to tell "nothing is live" from "I could not check".
    """
    try:
        candidate_ids = [row[0] for row in db.session.query(
            MobileAuthSession.id).filter(
                MobileAuthSession.user_id == user_id,
                MobileAuthSession.revoked_at.is_(None)).all()]
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc
    ended = (_end_live_family(family_id, reason, now)
             for family_id in candidate_ids)
    return [result for result in ended if result is not None]


def revoke_all_for_user(user_id, reason=CREDENTIAL_CHANGE_REASON, now=None):
    """Revoke every live mobile family after a credential change.

    The account-recovery counterpart to `prepare_logout`, which can only reach
    the one family holding the presented credential. A credential change has no
    credential to present and must reach all of them.

    Local revocation is the authoritative step, not a convenience: a mobile
    request is authorized by `authenticate_access`, which validates the STORED
    provider access token OFFLINE. Nothing it does consults Cognito, so no
    provider-side change is observable on that path — only `revoked_at` on the
    family (and on its credential rows) ends the session, and it ends it on the
    very next request.

    The candidate list is read once, and on its own it would not be enough: a
    login that authenticated with the OLD password seconds ago may still be
    inside its Cognito round-trip and insert its family after this read.
    `_fence_credential_change` closes that by raising the account's credential
    epoch first, which is why it commits BEFORE the list is read.
    """
    now = now or datetime.utcnow()
    _fence_credential_change(user_id)
    return _revoke_live_families_for_user(user_id, reason, now)


def revoke_all_for_global_logout(user_id, now=None):
    """Revoke every live mobile family for a provider-global web logout.

    Same family sweep as `revoke_all_for_user`, without the credential-epoch
    fence. Web logout already calls Cognito GlobalSignOut (every provider
    refresh token, every device). Local families must not outlive that intent.
    The password itself has not changed, so a genuinely new login after this
    boundary must still be issued: bumping the epoch would refuse it as a
    stale credential.
    """
    now = now or datetime.utcnow()
    return _revoke_live_families_for_user(user_id, GLOBAL_LOGOUT_REASON, now)


def _replayable_parents(columns, cutoff):
    """Consumed parents of live families that may still have to be derived."""
    grace = timedelta(seconds=current_app.config[
        "MOBILE_AUTH_REFRESH_RETRY_GRACE_SECONDS"])
    used = MobileAuthSession.used_generation
    return db.session.query(*columns).select_from(
        MobileRefreshCredential).join(
        MobileAuthSession,
        MobileAuthSession.id == MobileRefreshCredential.session_id,
    ).filter(
        MobileAuthSession.revoked_at.is_(None),
        MobileRefreshCredential.consumed_at.is_not(None),
        MobileRefreshCredential.replacement_key_version.is_not(None),
        db.or_(
            MobileRefreshCredential.grace_expires_at >= cutoff,
            # With a repeat key: until the replacement is used and shortly
            # after, at most until the family's absolute expiry.
            db.and_(
                MobileRefreshCredential.repeat_key_hash.is_not(None),
                MobileAuthSession.absolute_expires_at >= cutoff,
                db.or_(
                    used == MobileRefreshCredential.generation,
                    db.and_(
                        used == MobileRefreshCredential.generation + 1,
                        MobileAuthSession.used_at >= cutoff - grace)))),
    ).distinct()


def _derivation_key_cutoff(now):
    return now - timedelta(seconds=current_app.config[
        "MOBILE_AUTH_DERIVATION_KEY_RETENTION_BUFFER_SECONDS"])


def validate_derivation_key_readiness(now=None):
    """Fail closed while a replayable parent references a removed key version."""
    now = now or datetime.utcnow()
    referenced = {row[0] for row in _replayable_parents(
        [MobileRefreshCredential.replacement_key_version],
        _derivation_key_cutoff(now)).all()}
    missing = referenced.difference(current_app.config[
        "MOBILE_AUTH_DERIVATION_KEYRING"])
    if missing:
        raise mobile_credentials.CredentialConfigurationError(
            "missing retained mobile derivation key version: "
            + ",".join(sorted(missing)))


def _sessions_with_key(key_version, leaked, now):
    """Live sessions that need `key_version`, or with `leaked` ever used it."""
    if leaked:
        rows = db.session.query(MobileAuthSession.id).join(
            MobileRefreshCredential,
            MobileRefreshCredential.session_id == MobileAuthSession.id,
        ).filter(MobileAuthSession.revoked_at.is_(None)).distinct()
    else:
        rows = _replayable_parents(
            [MobileAuthSession.id], _derivation_key_cutoff(now))
    return rows.filter(
        MobileRefreshCredential.replacement_key_version == key_version)


def sessions_with_key(key_version, leaked=False, now=None):
    """Return the ids of the sessions to end before `key_version` goes.

    By default those that still need the key for a repeat. That is not enough
    when the key leaked: together with an old refresh credential and the family
    identifier it gives the credentials derived from it, used or not. `leaked`
    therefore selects every live session that ever got a credential from it.

    The key must no longer be the active one, or new sessions would need it
    again at once.
    """
    if key_version == current_app.config[
            "MOBILE_AUTH_ACTIVE_DERIVATION_KEY_VERSION"]:
        raise mobile_credentials.CredentialConfigurationError(
            "the active derivation key version cannot be retired")
    try:
        return [row[0] for row in _sessions_with_key(
            key_version, leaked, now or datetime.utcnow())]
    except Exception as exc:
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc
    finally:
        db.session.rollback()


def end_session_with_key(family_id, key_version, leaked=False, now=None):
    """End one session of `sessions_with_key`; None when it is no longer one.

    Each session is its own commit, so a run can stop anywhere and be repeated.
    The caller signs out at the provider before it takes the next one.
    """
    now = now or datetime.utcnow()
    return _end_live_family(
        family_id, KEY_RETIRED_REASON, now,
        still_due=lambda: _sessions_with_key(key_version, leaked, now).filter(
            MobileAuthSession.id == family_id).first() is not None)


def close_late_repeats(apply=False):
    """Give every live session the short grace only, until its next renewal.

    An earlier build does not record first uses. After the last process of it
    has stopped, what it served could still look unused. A device that has just
    lost a renewal answer and repeats it after this must sign in again. Returns
    the number of sessions; changes nothing unless `apply` is set.
    """
    open_sessions = MobileAuthSession.query.filter(
        MobileAuthSession.revoked_at.is_(None),
        MobileAuthSession.used_generation.is_not(None))
    try:
        if apply:
            count = open_sessions.update({
                MobileAuthSession.used_generation: None,
                MobileAuthSession.used_at: None}, synchronize_session=False)
            db.session.commit()
        else:
            count = open_sessions.count()
            db.session.rollback()
        return count
    except Exception as exc:
        db.session.rollback()
        raise _failure(
            "AUTH_TEMPORARILY_UNAVAILABLE", 503, True,
            "storage_unavailable") from exc


def purge_expired(now=None):
    """Revoke due families without deleting refresh-hash tombstones."""
    now = now or datetime.utcnow()
    removed = 0
    while True:
        due_ids = [row[0] for row in db.session.query(MobileAuthSession.id).filter(
            MobileAuthSession.absolute_expires_at <= now,
            MobileAuthSession.revoked_at.is_(None)).limit(500).all()]
        if not due_ids:
            break
        for family_id in due_ids:
            family = (MobileAuthSession.query.filter_by(id=family_id)
                      .with_for_update().one_or_none())
            if family is None or family.revoked_at is not None:
                db.session.rollback()
                continue
            _revoke_family_and_commit(family, "absolute_expired", now)
            removed += 1
    return removed
