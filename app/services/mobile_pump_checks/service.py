"""Idempotent owner-scoped creation and reading of canonical Pump Checks."""
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from flask import current_app
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError

import s3_helper
from app.extensions import db
from app.services import ai_consent, health_consent
from app.services.ai_allowances import execution as meter
from app.services.mobile_pump_checks import profile_goal
from app.services.ai_spend_guard import AISpendLimitExceeded
from app.i18n import DEFAULT_LOCALE
from app.models import PumpCheck
from app.services.mobile_pump_checks.analysis import (
    ANALYSIS_VERSION,
    COACHING_FIELD,
    CONTEXT_USED_FIELD,
    PERSONALIZED_VERSION,
    InvalidAnalysis,
    analyze_image,
)
from app.services.mobile_pump_checks.identity import (
    is_valid_pump_check_id,
    new_pump_check_id,
)


BODY_REGIONS = frozenset({
    "full_body", "upper_body", "lower_body", "back", "arms", "legs",
})
ENVIRONMENTS = frozenset({"gym", "home", "outdoor", "other"})
FINGERPRINT_DOMAIN = "axisai/mobile-pump-check-create/v1"
ANALYSIS_LEASE_SECONDS = 900


class InvalidCommand(ValueError):
    pass


class IdempotencyConflict(Exception):
    pass


class PumpCheckNotFound(Exception):
    pass


class PumpCheckUnavailable(Exception):
    pass


class StorageUnavailable(PumpCheckUnavailable):
    pass


class ProviderUnavailable(PumpCheckUnavailable):
    pass


class AnalysisInvalid(PumpCheckUnavailable):
    pass


class PumpCheckPersistenceUnavailable(PumpCheckUnavailable):
    pass


class PersistenceFinalizationUncertain(RuntimeError):
    pass


@dataclass(frozen=True)
class CreateCommand:
    image_bytes: bytes
    media_type: str
    body_region: str
    environment: str
    description: str
    captured_at: datetime | None


def parse_captured_at(value, now=None):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise InvalidCommand("captured_at must be UTC")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise InvalidCommand("captured_at is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise InvalidCommand("captured_at must be UTC")
    now = now or datetime.now(timezone.utc)
    if parsed > now + timedelta(minutes=10) or parsed < now - timedelta(days=365):
        raise InvalidCommand("captured_at is outside bounds")
    return parsed.replace(tzinfo=None)


def create_command(image_bytes, media_type, body_region, environment,
                   description, captured_at=None):
    body_region = (body_region or "").strip().lower()
    environment = (environment or "").strip().lower()
    description = (description or "").strip()
    if body_region not in BODY_REGIONS or environment not in ENVIRONMENTS:
        raise InvalidCommand("invalid region or environment")
    if len(description) > 200:
        raise InvalidCommand("description is too long")
    return CreateCommand(
        image_bytes=image_bytes,
        media_type=media_type,
        body_region=body_region,
        environment=environment,
        description=description,
        captured_at=(None if captured_at is None else parse_captured_at(captured_at)),
    )


def fingerprint(command):
    semantic = {
        "domain": FINGERPRINT_DOMAIN,
        "image_sha256": hashlib.sha256(command.image_bytes).hexdigest(),
        "body_region": command.body_region,
        "environment": command.environment,
        "description": command.description,
    }
    if command.captured_at is not None:
        semantic["captured_at"] = command.captured_at.isoformat(timespec="seconds") + "Z"
    encoded = json.dumps(
        semantic, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _existing(user_id, key):
    return PumpCheck.query.filter_by(
        user_id=user_id, idempotency_key=key).first()


def _claim_row(user_id, key, command):
    digest = fingerprint(command)
    existing = _existing(user_id, key)
    if existing is not None:
        if existing.idempotency_fingerprint != digest:
            raise IdempotencyConflict()
        return existing, False
    row = PumpCheck(
        user_id=user_id,
        captured_at=command.captured_at or datetime.now(timezone.utc).replace(tzinfo=None),
        body_region=command.body_region,
        location_type=command.environment,
        description=command.description,
        visibility="private",
        valid=True,
        fallback=False,
        analysis_status="pending",
        idempotency_key=key,
        idempotency_fingerprint=digest,
        public_id=new_pump_check_id(
            current_app.config["SECRET_KEY"], user_id),
        date_key=None,
    )
    db.session.add(row)
    try:
        db.session.commit()
        return row, True
    except IntegrityError:
        db.session.rollback()
        existing = _existing(user_id, key)
        if existing is None:
            raise
        if existing.idempotency_fingerprint != digest:
            raise IdempotencyConflict()
        return existing, False


def create_or_replay(user_id, key, command, *, language=DEFAULT_LOCALE):
    """Return the canonical row and whether THIS call inserted it.

    Concurrent calls race twice — for the row and for the analysis lease — and
    the two winners are independent. Only `_claim_row` decides `created`; losing
    the lease means another caller finishes the analysis, never that this caller
    did not create the row.

    Language controls new provider attempts only, never persisted-result replay
    or the command fingerprint. Callers capture it before transaction resets.
    """
    row, created = _claim_row(user_id, key, command)
    row_id = row.id
    db.session.rollback()
    # Completed analyses are ordinary reads; the existing command fingerprint
    # was checked by _claim_row before returning any prior result.
    if row.analysis_status == "completed" or not meter.enabled():
        return _run_pump_analysis(row_id, user_id, command, created, language)
    try:
        action = meter.prepare(
            user_id, "pump_check", {"command": fingerprint(command)}, key=key)
        with meter.scope(action):
            try:
                return _run_pump_analysis(
                    row_id, user_id, command, created, language)
            finally:
                action.finish()
    except AISpendLimitExceeded:
        # Allowance (402) and consent refusals: when THIS call inserted the row
        # and nothing ever claimed it, the row is not a Pump Check the user has
        # — drop it so history never shows a permanent "pending" (P2-1).
        if created:
            _discard_unclaimed(row_id, user_id)
        raise


def _discard_unclaimed(row_id, user_id):
    """Delete a row no analysis attempt ever claimed; never mask the refusal.

    Every guard is in the DELETE itself: a row another request has claimed,
    uploaded to, analysed or finished is left exactly as it is.
    """
    try:
        PumpCheck.query.filter(
            PumpCheck.id == row_id,
            PumpCheck.user_id == user_id,
            PumpCheck.analysis_status == "pending",
            PumpCheck.analysis_attempt.is_(None),
            PumpCheck.image_key.is_(None),
        ).delete(synchronize_session=False)
        db.session.commit()
    except Exception as error:
        db.session.rollback()
        current_app.logger.warning(
            "mobile_pump_check event=refused_row_discard_failed error_type=%s",
            type(error).__name__)


def _run_pump_analysis(row_id, user_id, command, created, language):
    attempt = _claim_analysis(row_id, user_id)
    if attempt is None:
        row = db.session.get(PumpCheck, row_id)
        if row is None:
            # A same-key request was refused and discarded the unclaimed row
            # after this call read it. Retrying creates the command afresh.
            raise PumpCheckPersistenceUnavailable("pump check row was discarded")
        return row, created
    image_key = db.session.query(PumpCheck.image_key).filter_by(
        id=row_id, user_id=user_id).scalar()
    db.session.rollback()
    try:
        if not image_key:
            if not s3_helper.is_enabled():
                raise StorageUnavailable("private image storage unavailable")
            image_key = s3_helper.upload_image(
                command.image_bytes,
                content_type=command.media_type,
                prefix="pump-checks",
                user_id=user_id,
            )
            PumpCheck.query.filter_by(
                id=row_id, user_id=user_id,
                analysis_status="analyzing",
                analysis_attempt=attempt,
            ).update({PumpCheck.image_key: image_key}, synchronize_session=False)
            db.session.commit()
        if not _owns_attempt(row_id, user_id, attempt):
            return db.session.get(PumpCheck, row_id), created
        context = {
            "body_region": command.body_region,
            "environment": command.environment,
            "description": command.description,
        }
        goal = profile_goal.load(user_id)
        if goal is not None:
            context["goal"] = goal
        analysis = analyze_image(
            command.image_bytes, command.media_type, context, language=language)
        if _finalize_success(row_id, user_id, attempt, analysis):
            meter.canonical_success()
        return db.session.get(PumpCheck, row_id), created
    except (ai_consent.ConsentDenied, health_consent.HealthConsentDenied):
        db.session.rollback()
        _finalize_failure(row_id, user_id, attempt, "authorization")
        raise
    except PersistenceFinalizationUncertain as exc:
        db.session.rollback()
        raise PumpCheckPersistenceUnavailable(
            "pump check finalization unavailable") from exc
    except Exception as exc:
        db.session.rollback()
        kind = _failure_kind(exc)
        if isinstance(exc, InvalidAnalysis):
            # Rule and field names only: never the provider's text or the photo.
            current_app.logger.warning(
                "mobile_pump_check event=analysis_invalid field=%s rule=%s",
                exc.field or "-", exc)
            meter.failure("invalid_output")
        elif isinstance(exc, TimeoutError):
            meter.failure("provider_timeout")
        _finalize_failure(row_id, user_id, attempt, kind)
        # The terminal failed analysis is durable; no late writer owns its
        # lease. Billing may remain UNKNOWN without charging an unusable result.
        meter.failure("invalid_output" if isinstance(exc, InvalidAnalysis) else "provider_error",
                      result_known=True)
        if isinstance(exc, StorageUnavailable):
            raise
        if isinstance(exc, s3_helper.S3Error):
            raise StorageUnavailable("private image storage unavailable") from exc
        if isinstance(exc, InvalidAnalysis):
            raise AnalysisInvalid("provider analysis was invalid") from exc
        raise ProviderUnavailable("pump check provider unavailable") from exc


def _claim_analysis(row_id, user_id, now=None):
    now = now or datetime.utcnow()
    stale_before = now - timedelta(seconds=ANALYSIS_LEASE_SECONDS)
    eligible = or_(
        PumpCheck.analysis_status == "pending",
        (
            (PumpCheck.analysis_status == "failed")
            & (PumpCheck.analysis_failure_kind != "persistence")
        ),
        (
            (PumpCheck.analysis_status == "analyzing")
            & (PumpCheck.analysis_started_at < stale_before)
        ),
    )
    claimed = PumpCheck.query.filter(
        PumpCheck.id == row_id,
        PumpCheck.user_id == user_id,
        eligible,
    ).update({
        PumpCheck.analysis_status: "analyzing",
        PumpCheck.analysis_started_at: now,
        PumpCheck.analysis_attempt: func.coalesce(
            PumpCheck.analysis_attempt, 0) + 1,
        PumpCheck.analysis_failure_kind: None,
    }, synchronize_session=False)
    action = meter.current_action()
    try:
        if claimed and action is not None:
            action.bind_within()
        db.session.commit()
    except BaseException:
        db.session.rollback()
        if action is not None:
            action.reference = None
        raise
    if not claimed:
        return None
    attempt = db.session.query(PumpCheck.analysis_attempt).filter_by(
        id=row_id, user_id=user_id).scalar()
    db.session.rollback()
    return attempt


def _finalize_success(row_id, user_id, attempt, analysis):
    meter.canonical_within(user_id)
    updated = PumpCheck.query.filter_by(
        id=row_id,
        user_id=user_id,
        analysis_status="analyzing",
        analysis_attempt=attempt,
    ).update({
        PumpCheck.analysis: analysis,
        PumpCheck.analysis_version: ANALYSIS_VERSION,
        PumpCheck.analysis_status: "completed",
        PumpCheck.analysis_started_at: None,
        PumpCheck.analysis_failure_kind: None,
    }, synchronize_session=False)
    if not updated and meter.current_action() is not None:
        db.session.rollback()  # no domain write: do not commit a success receipt
        return False
    try:
        db.session.commit()
    except Exception as commit_error:
        db.session.rollback()
        try:
            completed = db.session.query(PumpCheck.analysis_status).filter_by(
                id=row_id, user_id=user_id,
                analysis_attempt=attempt).scalar() == "completed"
        except Exception as reconcile_error:
            db.session.rollback()
            raise PersistenceFinalizationUncertain(
                "cannot reconcile analysis finalization") from reconcile_error
        db.session.rollback()
        if completed:
            return True
        try:
            _finalize_failure(row_id, user_id, attempt, "persistence")
        except Exception as reconcile_error:
            db.session.rollback()
            raise PersistenceFinalizationUncertain(
                "cannot persist terminal analysis failure") from reconcile_error
        raise PersistenceFinalizationUncertain(
            "analysis completion was not persisted") from commit_error
    return bool(updated)


def _finalize_failure(row_id, user_id, attempt, kind):
    PumpCheck.query.filter_by(
        id=row_id,
        user_id=user_id,
        analysis_status="analyzing",
        analysis_attempt=attempt,
    ).update({
        PumpCheck.analysis: None,
        PumpCheck.analysis_version: None,
        PumpCheck.analysis_status: "failed",
        PumpCheck.analysis_started_at: None,
        PumpCheck.analysis_failure_kind: kind,
    }, synchronize_session=False)
    db.session.commit()


def _failure_kind(error):
    if isinstance(error, (StorageUnavailable, s3_helper.S3Error)):
        return "storage"
    if isinstance(error, InvalidAnalysis):
        return "invalid_output"
    return "provider"


def _owns_attempt(row_id, user_id, attempt):
    owner = db.session.query(PumpCheck.id).filter_by(
        id=row_id,
        user_id=user_id,
        analysis_status="analyzing",
        analysis_attempt=attempt,
    ).scalar()
    db.session.rollback()
    return owner is not None


def get_owned(user_id, token, secret):
    if not is_valid_pump_check_id(token):
        raise PumpCheckNotFound()
    row = PumpCheck.query.filter_by(
        public_id=token, user_id=user_id).first()
    if row is None:
        raise PumpCheckNotFound()
    return row


def _iso(value):
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def serialize_pump_check(row, user_id, secret, *, personalized=False):
    """The canonical Pump Check object.

    Without ``personalized`` the members are exactly the ones build 101127
    parses with exactKeys (pump_check and analysis). Stored V1.2 coaching is
    published only to a client that opted in, as a separate versioned member.
    """
    image_url = None
    if row.image_key and s3_helper.is_enabled():
        image_url = s3_helper.generate_presigned_url(
            row.image_key, expires_in=3600, expected_user_id=user_id)
    analysis = row.analysis
    payload = {
        "id": row.public_id,
        "captured_at": _iso(row.captured_at),
        "created_at": _iso(row.created_at),
        "body_region": row.body_region,
        "environment": row.location_type,
        "description": row.description or "",
        "image_url": image_url,
        "analysis_status": row.analysis_status or "unavailable",
        "analysis_version": row.analysis_version,
        "analysis": analysis,
    }
    if isinstance(analysis, dict):
        payload["analysis"] = {
            field: value for field, value in analysis.items()
            if field not in (COACHING_FIELD, CONTEXT_USED_FIELD)
        }
        if personalized and COACHING_FIELD in analysis:
            payload["personalized_analysis"] = {
                "version": PERSONALIZED_VERSION,
                COACHING_FIELD: analysis[COACHING_FIELD],
            }
            if analysis.get(CONTEXT_USED_FIELD):
                payload["personalized_analysis"][CONTEXT_USED_FIELD] = list(
                    analysis[CONTEXT_USED_FIELD])
    return payload
