"""Transaction-owning orchestration for the persisted workout-session lifecycle
(Sprint 7 PR3).

Every transition authenticates through the caller (``user_id`` is always the
trusted current user), verifies ownership, loads the current persisted state,
validates the transition, enforces concurrency safety at the DB level and commits
or rolls back at one clear boundary — never returning success before commit.

Design invariants (see docs/WORKOUT_STATE.md "Sprint 7 PR3"):
  * The active-session partial unique index is the single concurrency-safe claim.
  * Reads NEVER mutate (get_current / resume-of-a-stale-session do not write).
  * The heartbeat is a lock-free, replay-idempotent conditional update.
  * Completion delegates to the PR2 canonical mutation; this module never creates
    a PumpCheck / marker itself.
  * "Stale" is derived from concrete lifecycle/relationship evidence — never from
    elapsed inactivity.
"""
from datetime import date, datetime, timedelta
from typing import Optional, Tuple

from flask import current_app
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    WORKOUT_SESSION_ABANDONED,
    WORKOUT_SESSION_ACTIVE,
    WORKOUT_SESSION_COMPLETED,
)
from app.observability import current_request_id
from app.timeutil import app_today
from app.services.plan_session_transition import lock_plan_session_transition

from .checkpoint import load_snapshot
from .metrics import record_lifecycle_event
from .models import (
    HEARTBEAT_COALESCE_SECONDS,
    STALE_NONE,
    RelationshipInputs,
    SessionOutcome,
    SessionResult,
    SessionView,
    _iso,
    classify,
    classify_relationship,
    fingerprints_match,
)
from .queries import (
    NativeWorkoutIdentity,
    PlanSnapshot,
    compute_plan_snapshot,
    completed_today,
    current_plan_facts,
    get_active_session,
    get_latest_session_for_day,
    get_owned_session,
    heartbeat,
    insert_active_session,
    is_active_session_owner_violation,
    lock_completion_day,
    planned_workout_for_slot,
    terminalize_abandon,
    touch_active,
)

__all__ = [
    "start_session",
    "get_current_session",
    "resume_session",
    "checkpoint_session",
    "abandon_session",
    "complete_session",
    "reconcile_retired_session",
    "RETIRED_LIFECYCLE_REASON",
    "completed_session_ref_for_day",
    "resolve_for_completion",
    "build_session_view",
    "read_session_for_state",
]


def _build_view(session, today: date) -> SessionView:
    """Read-only projection + derived classification. Performs NO writes."""
    facts = current_plan_facts(session.user_id, session.weekday_slot)
    if session.status == WORKOUT_SESSION_ACTIVE:
        cls = classify(RelationshipInputs(
            status=session.status,
            workout_date=session.workout_date,
            source=session.source,
            stored_fingerprint=session.plan_fingerprint,
            today=today,
            completed_today=completed_today(session.user_id, today),
            has_current_plan=facts.has_current_plan,
            current_weekday_is_workout=facts.current_weekday_is_workout,
            current_fingerprint=facts.current_fingerprint,
        ))
        relationship, stale_reason, resumable = (
            cls.relationship, cls.stale_reason, cls.resumable)
    else:
        relationship = classify_relationship(
            source=session.source,
            has_current_plan=facts.has_current_plan,
            current_weekday_is_workout=facts.current_weekday_is_workout,
            stored_fingerprint=session.plan_fingerprint,
            current_fingerprint=facts.current_fingerprint,
        )
        stale_reason, resumable = STALE_NONE, False
    planned = planned_workout_for_slot(session.user_id, session.weekday_slot)
    checkpoint_exercise_ids = (
        planned.exercise_ids
        if fingerprints_match(session.plan_fingerprint, planned.fingerprint) is True
        else ()
    )
    return SessionView(
        public_id=session.public_id,
        status=session.status,
        workout_date=session.workout_date,
        weekday_slot=session.weekday_slot,
        source=session.source,
        started_at=_iso(session.started_at),
        last_activity_at=_iso(session.last_activity_at),
        completed_at=_iso(session.completed_at),
        abandoned_at=_iso(session.abandoned_at),
        terminal_reason=session.terminal_reason,
        relationship=relationship,
        stale_reason=stale_reason,
        resumable=resumable,
        # Sprint 14 PR2: the durable execution progress #276 persists, published
        # HERE so both server transports read it from one projection. The stored
        # document is re-parsed rather than trusted as text, so a row that cannot
        # be decoded projects as "no checkpoint" instead of making an owned
        # session unreadable.
        checkpoint_revision=int(session.checkpoint_revision or 0),
        checkpoint=load_snapshot(session.checkpoint_data),
        checkpoint_exercise_ids=checkpoint_exercise_ids,
    )


# Public alias (the resolver / route read the view without importing a private name).
def build_session_view(session, today: date) -> SessionView:
    return _build_view(session, today)


def _same_intended_workout(
    existing, today: date, snapshot: PlanSnapshot,
    native: Optional[NativeWorkoutIdentity] = None,
) -> bool:
    """A genuine idempotent-start replay targets the same day + slot + source.

    When BOTH the retry and the existing session name a native workout
    reference, the references must also match: two different native workouts are
    two different intentions, never a replay of one another. A reference on only
    one side is not evidence of a different workout (a browser-started session
    has none), so day + slot + source still decide.
    """
    if not (
        existing.workout_date == today.isoformat()
        and existing.weekday_slot == snapshot.weekday_slot
        and existing.source == snapshot.source
    ):
        return False
    if native is None or not existing.workout_ref:
        return True
    return existing.workout_ref == native.workout_ref


def _existing_or_conflict(
    existing, today: date, snapshot: PlanSnapshot,
    native: Optional[NativeWorkoutIdentity] = None,
) -> SessionResult:
    view = _build_view(existing, today)
    if _same_intended_workout(existing, today, snapshot, native):
        return SessionResult(SessionOutcome.EXISTING_ACTIVE, session=view)
    return SessionResult(SessionOutcome.CONFLICT, session=view)


def start_session(
    user_id: int, *, today: Optional[date] = None,
    native: Optional[NativeWorkoutIdentity] = None,
    finish_without_photo: Optional[dict] = None,
    logged_sets=None, logged_key: Optional[str] = None,
) -> SessionResult:
    """Start (or idempotently replay) the user's current workout session.

    Server-derives the user-local date + plan snapshot/fingerprint; never trusts
    client-supplied ownership or plan content. The insert is the atomic claim: a
    partial-index conflict means an active session already exists — the same
    intended workout replays as EXISTING_ACTIVE, a different one is a CONFLICT.

    The per-owner transition authority is acquired before the refreshed plan
    snapshot and held until commit/rollback. Native identity is server-resolved
    earlier but rechecked here after any replacement wait. Start never takes an
    owner UPDATE lock: completion takes day -> User for XP.

    A day that already holds the canonical completion claim cannot start a new
    session: with no ACTIVE session to replay, the start is refused as
    INVALID_TRANSITION and nothing is written. The check runs AFTER the active
    lookup so replay / conflict semantics are unchanged, and BEFORE the insert.
    A session-linked completion terminalizes its session in the same commit as
    the PumpCheck, so a racing start either still sees that session ACTIVE
    (replay) or already sees the claim (refused) — never neither. An abandoned
    session is not completion evidence, so abandon → restart stays valid.

    A SESSION-LESS completion (browser legacy path, AI-coach tool) has no row
    to terminalize, so the argument above does not cover it. The insert is
    therefore guarded by the (owner, day) lock the completion takes before it
    writes the claim: the claim is re-checked UNDER that lock, on a fresh READ
    COMMITTED snapshot, and the insert commits before the lock is released. A
    completion that committed first is seen and refused; one that arrives
    later waits for this commit. The unlocked first check stays as the cheap
    common-case refusal and is not trusted on its own.
    """
    # A direct finish uses the same session identity and transition locks.
    # A new session is flushed only to link history and is committed by the
    # completion authority together with its terminal state and rewards.
    day = today or app_today()
    now = datetime.utcnow()
    try:
        lock_plan_session_transition(user_id)
        snapshot = compute_plan_snapshot(user_id, day)
        if native is not None:
            from app.services.today_facts import get_active_plan
            from .errors import WorkoutNotStartable
            plan = get_active_plan(user_id)
            if (plan is None or plan.lineage_id != native.plan_lineage_id
                    or plan.mutation_version != native.plan_mutation_version):
                db.session.rollback()
                raise WorkoutNotStartable("workout reference is not current")

        existing = get_active_session(user_id)
        if existing is not None:
            result = _existing_or_conflict(existing, day, snapshot, native)
            # A direct finish does not own an existing device checkpoint
            # queue. The session-specific completion requires its revision.
            if finish_without_photo is not None:
                result = SessionResult(SessionOutcome.CONFLICT, session=result.session)
            db.session.rollback()
            return result

        completed_outcome = (SessionOutcome.ALREADY_COMPLETED
                             if finish_without_photo is not None
                             else SessionOutcome.INVALID_TRANSITION)
        if completed_today(user_id, day):
            db.session.rollback()
            _log("start_refused_completed_today")
            return SessionResult(completed_outcome)

        # LP-13: serialize with the completion claim write, then decide again.
        lock_completion_day(user_id, day)
        if completed_today(user_id, day):
            db.session.rollback()  # end the transaction: releases the day lock
            _log("start_refused_completed_today")
            return SessionResult(completed_outcome)

        session = insert_active_session(user_id, day, snapshot, now, native)
        if finish_without_photo is not None:
            revision = 0
            if logged_sets is not None:
                # Lean workout logging: the user's sets land on THIS session in
                # the completion's own transaction (one revision, no commit).
                from .execution import record_finish_sets
                if not record_finish_sets(user_id, session.public_id, logged_sets,
                                          logged_key, now):
                    raise RuntimeError("logged sets were not stored")
                db.session.expire(session)
                revision = 1
            return complete_session(
                user_id, session.public_id, today=day,
                expected_checkpoint_revision=revision, **finish_without_photo,
            )
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        if is_active_session_owner_violation(exc):
            existing = get_active_session(user_id)
            if existing is not None:
                return _existing_or_conflict(existing, day, snapshot, native)
            # Violation but no active row visible now — treat conservatively.
            _log("start_conflict")
            return SessionResult(SessionOutcome.CONFLICT)
        _log("start_integrity_error")
        raise
    except Exception:
        db.session.rollback()
        raise
    _log("started")
    record_lifecycle_event("started")
    return SessionResult(SessionOutcome.CREATED, session=_build_view(session, day))


def get_current_session(user_id: int, *, today: Optional[date] = None) -> SessionResult:
    """Read-only: the user's current ACTIVE session + derived classification.

    Never mutates; a stale/blocked session is reported (via the view) but not
    auto-abandoned or terminalized.
    """
    day = today or app_today()
    session = get_active_session(user_id)
    if session is None:
        return SessionResult(SessionOutcome.NOT_FOUND)
    return SessionResult(SessionOutcome.EXISTING_ACTIVE, session=_build_view(session, day))


def read_session_for_state(
    user_id: int, *, today: Optional[date] = None
) -> Optional[SessionView]:
    """Read-only projection of the session most relevant to today's workout state,
    for the PR1 resolver's flag-ON enrichment: the current ACTIVE session if one
    exists (regardless of its start date — a previous-day active session is still
    the relevant one), else the latest session that STARTED today (terminal), else
    ``None``. Never mutates."""
    day = today or app_today()
    active = get_active_session(user_id)
    if active is not None:
        return _build_view(active, day)
    latest = get_latest_session_for_day(user_id, day.isoformat())
    return _build_view(latest, day) if latest is not None else None


def resume_session(user_id: int, public_id: str, *, today: Optional[date] = None) -> SessionResult:
    """Resume an owned ACTIVE session iff it is eligible (same-day + relationship
    matches / unscheduled). A terminal or stale session yields a deterministic
    outcome and is PRESERVED — never silently re-attached or auto-resolved."""
    day = today or app_today()
    session = get_owned_session(user_id, public_id)
    if session is None:
        return SessionResult(SessionOutcome.NOT_FOUND)
    if session.status == WORKOUT_SESSION_COMPLETED:
        return SessionResult(SessionOutcome.ALREADY_COMPLETED, session=_build_view(session, day))
    if session.status == WORKOUT_SESSION_ABANDONED:
        return SessionResult(SessionOutcome.ALREADY_ABANDONED, session=_build_view(session, day))

    view = _build_view(session, day)
    if not view.resumable:
        _log("resume_stale")
        return SessionResult(SessionOutcome.STALE_SESSION_REQUIRES_RESOLUTION, session=view)

    # Eligible: an explicit resume may bump last_activity_at (conditional on ACTIVE
    # so it can never resurrect a just-terminalized session).
    touched = touch_active(user_id, public_id, datetime.utcnow())
    session = get_owned_session(user_id, public_id)
    if touched == 0:
        if session is None:
            return SessionResult(SessionOutcome.NOT_FOUND)
        if session.status == WORKOUT_SESSION_COMPLETED:
            return SessionResult(
                SessionOutcome.ALREADY_COMPLETED,
                session=_build_view(session, day),
            )
        if session.status == WORKOUT_SESSION_ABANDONED:
            return SessionResult(
                SessionOutcome.ALREADY_ABANDONED,
                session=_build_view(session, day),
            )
    _log("resumed")
    record_lifecycle_event("resumed")
    return SessionResult(SessionOutcome.RESUMED, session=_build_view(session, day))


def checkpoint_session(user_id: int, public_id: str) -> SessionResult:
    """Replay-idempotent LIVENESS heartbeat. Touches ONLY ``last_activity_at``;
    a retry inside the coalesce window is a success no-op, never a false
    conflict.

    NOT the durable progress authority, and since Sprint 14 PR2 no transport
    treats it as one. Durable execution progress is
    :func:`app.services.workout_session.execution.record_checkpoint`, which
    carries a bounded full snapshot and a declared base revision and bumps
    ``last_activity_at`` itself as part of its single conditional UPDATE. This
    function records that the owner is still present; it records nothing about
    what they did.
    """
    now = datetime.utcnow()
    cutoff = now - timedelta(seconds=HEARTBEAT_COALESCE_SECONDS)
    if heartbeat(user_id, public_id, now, cutoff) > 0:
        return SessionResult(SessionOutcome.CHECKPOINTED)
    # rowcount 0 → either coalesced (recent heartbeat) or not-active/not-found.
    session = get_owned_session(user_id, public_id)
    if session is None:
        return SessionResult(SessionOutcome.NOT_FOUND)
    if session.status == WORKOUT_SESSION_COMPLETED:
        return SessionResult(SessionOutcome.ALREADY_COMPLETED)
    if session.status == WORKOUT_SESSION_ABANDONED:
        return SessionResult(SessionOutcome.ALREADY_ABANDONED)
    # Active but coalesced — idempotent success (no write amplification).
    return SessionResult(SessionOutcome.CHECKPOINTED)


def abandon_session(
    user_id: int, public_id: str, *, reason: Optional[str] = None
) -> SessionResult:
    """Explicitly abandon an owned ACTIVE session. Idempotent; preserves the row
    and all WorkoutLog/PumpCheck evidence (never physically deletes)."""
    day = app_today()
    session = get_owned_session(user_id, public_id)
    if session is None:
        return SessionResult(SessionOutcome.NOT_FOUND)
    if session.status == WORKOUT_SESSION_ABANDONED:
        return SessionResult(SessionOutcome.ALREADY_ABANDONED, session=_build_view(session, day))
    if session.status == WORKOUT_SESSION_COMPLETED:
        return SessionResult(SessionOutcome.ALREADY_COMPLETED, session=_build_view(session, day))

    if terminalize_abandon(user_id, public_id, reason, datetime.utcnow()) == 0:
        # Lost the race to a concurrent terminal transition — report the winner.
        session = get_owned_session(user_id, public_id)
        if session is not None and session.status == WORKOUT_SESSION_COMPLETED:
            return SessionResult(SessionOutcome.ALREADY_COMPLETED, session=_build_view(session, day))
        view = _build_view(session, day) if session is not None else None
        return SessionResult(SessionOutcome.ALREADY_ABANDONED, session=view)

    session = get_owned_session(user_id, public_id)
    _log("abandoned")
    record_lifecycle_event("abandoned")
    return SessionResult(SessionOutcome.ABANDONED, session=_build_view(session, day))


def resolve_for_completion(
    user_id: int, public_id: str, today: date
) -> Tuple[Optional[int], Optional[SessionResult]]:
    """Ownership-checked resolution of a public id to an internal session id for
    the completion route. Returns ``(session_id, None)`` to proceed, or
    ``(None, error_result)`` for a stale/terminal/not-found session. ``today`` is
    the completion caller's authoritative day; this resolver never recalculates
    it independently."""
    session = get_owned_session(user_id, public_id)
    if session is None:
        return None, SessionResult(SessionOutcome.NOT_FOUND)
    if session.workout_date != today.isoformat():
        return None, SessionResult(
            SessionOutcome.STALE_SESSION_REQUIRES_RESOLUTION,
            session=_build_view(session, today),
        )
    if session.status == WORKOUT_SESSION_ABANDONED:
        return None, SessionResult(
            SessionOutcome.ALREADY_ABANDONED, session=_build_view(session, today))
    # ACTIVE or already COMPLETED → proceed; complete_workout is idempotent and
    # reconciles a duplicate into ALREADY_COMPLETED without duplicate side effects.
    return session.id, None


def complete_session(
    user_id: int, public_id: str, *, today: Optional[date] = None, **completion_kwargs
) -> SessionResult:
    """Complete a session THROUGH the PR2 canonical completion authority.

    Never creates a PumpCheck/marker itself: it builds a session-scoped
    :class:`CompleteWorkoutCommand` and delegates to ``complete_workout``, which
    terminalizes the session atomically with the completion artifacts.
    """
    from app.services.workout_completion import (
        CompleteWorkoutCommand,
        CompletionFenceRefused,
        SessionCompletionConflict,
        complete_workout,
    )

    from .errors import CompletionActivationPending, CompletionWriterIncompatible

    day = today or app_today()
    session_id, error = resolve_for_completion(user_id, public_id, day)
    if error is not None:
        return error

    completion_kwargs.setdefault("entry_path", "session_service")
    command = CompleteWorkoutCommand(
        user_id=user_id, today=day, session_id=session_id, **completion_kwargs
    )
    try:
        completion = complete_workout(command)
    except SessionCompletionConflict as conflict:
        session = get_owned_session(user_id, public_id)
        view = _build_view(session, day) if session is not None else None
        _log("complete_conflict")
        return SessionResult(
            SessionOutcome.CONFLICT, session=view,
            conflict_reason=getattr(conflict, "reason", "abandoned"))
    except CompletionFenceRefused as refusal:
        _log("complete_fence_refused")
        raise (CompletionActivationPending if refusal.retryable
               else CompletionWriterIncompatible)(refusal.reason) from refusal

    session = get_owned_session(user_id, public_id)
    view = _build_view(session, day) if session is not None else None
    outcome = (
        SessionOutcome.COMPLETED if completion.created
        else SessionOutcome.ALREADY_COMPLETED
    )
    _log("completed" if completion.created else "already_completed")
    return SessionResult(outcome, session=view, completion=completion)


#: Founder 12-22 (workout lifecycle correction): the product has no Start,
#: Active or Resume Workout flow. A session an older client or the retired web
#: left ACTIVE is closed with this reason; its row and checkpoint data are kept.
RETIRED_LIFECYCLE_REASON = "retired_lifecycle"


def reconcile_retired_session(
    user_id: int, public_id: str, *, today: date, workout_ref: Optional[str],
    prefer_fresh: bool = False, **completion_kwargs,
) -> Optional[SessionResult]:
    """Resolve a legacy ACTIVE session so it never blocks Complete Workout.

    * Same day, same native workout: complete THAT session through the
      canonical authority at its last synced checkpoint revision, so the sets it
      already holds become this workout's history (nothing is re-sent).
    * Anything else (an earlier day, another workout, or a browser session with
      no native reference): abandon it as ``retired_lifecycle``. Abandonment
      preserves the row, its checkpoint data and every WorkoutLog/PumpCheck;
      nothing is deleted. The caller then finishes today's workout once.

    ``prefer_fresh`` (the request carries newly logged sets): the legacy
    session is preserved by abandonment even on the same day, because what the
    user just entered is the newest truth; the two are never merged.

    Returns the completion result, or ``None`` when the caller should retry
    its direct finish.
    """
    session = get_owned_session(user_id, public_id)
    if session is None or session.status != WORKOUT_SESSION_ACTIVE:
        return None
    if (not prefer_fresh and session.workout_date == today.isoformat()
            and session.workout_ref == workout_ref):
        return complete_session(
            user_id, session.public_id, today=today,
            expected_checkpoint_revision=session.checkpoint_revision,
            **completion_kwargs,
        )
    abandon_session(user_id, session.public_id, reason=RETIRED_LIFECYCLE_REASON)
    return None


def completed_session_ref_for_day(user_id: int, today: date) -> Tuple[Optional[str], Optional[int]]:
    """``(public_id, checkpoint_revision)`` of today's COMPLETED session.

    A day completed by a session-less path (legacy browser or AI tool) has
    none; the caller then reports ``(None, None)``.
    """
    latest = get_latest_session_for_day(user_id, today.isoformat())
    if latest is None or latest.status != WORKOUT_SESSION_COMPLETED:
        return None, None
    return latest.public_id, latest.checkpoint_revision


def _log(event: str) -> None:
    """Safe, bounded operational log — no identity, no workout content.
    Best-effort. ``rid`` is the only correlation; ``event`` is a fixed literal."""
    try:
        current_app.logger.info(
            "[WORKOUT_SESSION] rid=%s event=%s", current_request_id(), event,
        )
    except Exception:  # noqa: BLE001 — logging must never break a transition
        pass
