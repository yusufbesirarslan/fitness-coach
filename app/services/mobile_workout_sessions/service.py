"""Native workout-session read and write contracts.

This module is an ADAPTER, not an authority. Session identity, the
one-active-session invariant, lifecycle classification and terminal transitions
belong to ``app.services.workout_session``; confirmed completion and all of its
side effects belong to ``app.services.workout_completion``. Everything here does
exactly three things:

1. resolve the caller's opaque references against canonical read authorities;
2. enforce the native request contract (bounds, membership, revision, replay);
3. translate canonical outcomes into the typed native error vocabulary.

It creates no completion artifact, no PumpCheck, no WorkoutLog and no XP of its
own, and it never invokes a Training provider.

Sprint 14 PR2 narrowed it further. Ownership resolution, terminal refusal, the
optional revision guard and the whole checkpoint orchestration now live in
``workout_session.execution``, shared with the browser transport. What is left
here is genuinely native: resolving an opaque HMAC ``workout_ref`` to a
canonical workout, and shaping the ``/api/v1`` envelope.
"""
from __future__ import annotations

from typing import Optional

from app.models import WORKOUT_SESSION_ABANDONED, WORKOUT_SESSION_COMPLETED
from app.services import mobile_training
from app.services.workout_completion import CompletionResult
from app.services.workout_session import (
    ActiveSessionExists,
    InvalidSessionRequest,
    NativeWorkoutIdentity,
    RevisionConflict,
    SessionNotFound,
    SessionOutcome,
    SessionPersistenceUnavailable,
    SessionStale,
    SessionTerminal,
    WorkoutNotStartable,
    abandon_session,
    build_session_view,
    complete_session,
    completed_session_ref_for_day,
    get_current_session,
    owned_session,
    parse_logged_sets,
    planned_exercise_identities,
    prepare_completion,
    reconcile_retired_session,
    record_checkpoint,
    reject_terminal,
    require_revision,
    resume_session,
    start_session,
)
from app.timeutil import app_today

from .projection import project_completion, project_session

_TERMINAL_OUTCOMES = frozenset({
    SessionOutcome.ALREADY_COMPLETED, SessionOutcome.ALREADY_ABANDONED,
})


class SessionCommandResult:
    """One command's public result: the projection plus its HTTP disposition."""

    __slots__ = ("payload", "status", "replayed")

    def __init__(self, payload: dict, status: int, replayed: bool = False):
        self.payload = payload
        self.status = status
        self.replayed = replayed


# -- Resolution helpers -------------------------------------------------------

# Ownership resolution, terminal refusal and the optional revision guard are the
# canonical domain's, not this adapter's: an owned session, a terminal session
# and a stale revision mean exactly the same thing on both transports, and a
# second definition here is precisely how the two surfaces drifted apart before
# Sprint 14 PR2. These aliases keep the native call sites reading naturally.
_owned_session = owned_session
_reject_terminal = reject_terminal
_require_revision = require_revision


def _project(row, today=None) -> dict:
    day = today or app_today()
    return project_session(row, build_session_view(row, day))


def resolve_startable_workout(user_id: int, secret, workout_ref: object, today) -> dict:
    """Resolve an opaque native workout reference to TODAY's startable workout.

    Fails closed on every dimension the reference could be wrong about: shape,
    owner, current plan lineage/mutation version (all three are bound into the
    reference by the read contract's HMAC), and the schedule slot. A reference
    that is well-formed but names another day is NOT startable now -- returning
    the same error for a rest slot and a different weekday keeps the client from
    probing the schedule through this endpoint.
    """
    try:
        workout = mobile_training.build_workout(user_id, secret, workout_ref)["workout"]
    except mobile_training.WorkoutNotFound as error:
        raise SessionNotFound("workout reference is not usable") from error
    except (mobile_training.WorkoutStale,
            mobile_training.PlanUnprojectable) as error:
        raise WorkoutNotStartable("workout reference is not current") from error
    except mobile_training.TrainingReadUnavailable as error:
        raise SessionPersistenceUnavailable("Training read unavailable") from error
    if workout["slot"] != today.weekday() or workout["kind"] == "rest":
        raise WorkoutNotStartable("that workout cannot be started now")
    return workout


def _session_workout(user_id: int, secret, row) -> dict:
    """The canonical workout the SESSION was started for, re-resolved now.

    Re-resolution through the same reference is what makes plan drift visible:
    the reference is bound to the plan lineage and mutation version, so a
    regenerated or mutated plan can no longer produce it and the session is
    reported stale instead of being silently rebound to a newer definition.
    """
    if not row.workout_ref:
        raise SessionStale("this session has no native workout identity")
    try:
        workout = mobile_training.build_workout(
            user_id, secret, row.workout_ref)["workout"]
    except (mobile_training.WorkoutNotFound, mobile_training.WorkoutStale,
            mobile_training.PlanUnprojectable) as error:
        raise SessionStale("the workout is no longer current") from error
    except mobile_training.TrainingReadUnavailable as error:
        raise SessionPersistenceUnavailable("Training read unavailable") from error
    if (workout["plan_lineage"] != row.plan_lineage_id
            or workout["mutation_version"] != row.plan_mutation_version):
        raise SessionStale("the workout is no longer current")
    return workout


def allowed_exercise_ids(workout: dict) -> tuple:
    """The ordered canonical exercise identities a checkpoint may name."""
    return tuple(item["exercise_id"] for item in workout["exercises"])


def _session_exercise_ids(user_id: int, secret, row) -> tuple:
    """Resolve exercise membership from the strongest server-owned identity.

    Native-started rows retain their opaque HMAC-bound re-resolution path.
    Browser-started scheduled rows have no ``workout_ref`` by design, so they
    reuse the canonical plan-fingerprint/weekday-slot authority captured by the
    session itself.  That fallback fails closed on plan drift and remains
    unavailable to unscheduled sessions.
    """
    if row.workout_ref:
        return allowed_exercise_ids(_session_workout(user_id, secret, row))
    return planned_exercise_identities(row)


# -- Commands -----------------------------------------------------------------

def start(user_id: int, secret, workout_ref: object) -> SessionCommandResult:
    """Start, or replay, the one canonical active session for this workout.

    Idempotency is INTRINSIC rather than key-based: the partial unique index
    ``uq_workout_session_active_owner`` is the atomic claim, so a duplicate tap,
    a network retry, a token refresh or a lost response all converge on the same
    session. A retry that reaches a committed session gets ``200`` with the same
    projection; only the call that actually created it gets ``201``. A DIFFERENT
    workout while one is active is a conflict, never a silent second session.
    """
    today = app_today()
    workout = resolve_startable_workout(user_id, secret, workout_ref, today)
    identity = NativeWorkoutIdentity(
        workout_ref=workout["workout_ref"],
        plan_lineage_id=workout["plan_lineage"],
        plan_mutation_version=workout["mutation_version"],
    )
    result = start_session(user_id, today=today, native=identity)
    if result.outcome is SessionOutcome.INVALID_TRANSITION:
        # Today is already completed: the workout is no longer startable today.
        raise WorkoutNotStartable("today's workout is already completed")
    if result.outcome is SessionOutcome.CONFLICT:
        if result.session is None:
            raise SessionPersistenceUnavailable("session state is unavailable")
        raise ActiveSessionExists("a different workout session is already active")
    if result.session is None:
        raise SessionPersistenceUnavailable("session state is unavailable")
    row = _owned_session(user_id, result.session.public_id)
    created = result.outcome is SessionOutcome.CREATED
    return SessionCommandResult(
        {"session": _project(row, today)}, 201 if created else 200,
        replayed=not created)


#: Scheduled day kinds a direct finish may complete (#547 F-CQA-01: a
#: dedicated cardio day is a scheduled workout day). Only DAY references reach
#: here: a G4 add-on cardio session is minted over slot + 7 and never resolves
#: through ``build_workout``, so it keeps its own outcome command.
FINISHABLE_KINDS = frozenset({"training", "cardio"})


#: Sentinel: the request carried no ``exercises`` key (today's contract).
NO_LOGGED_SETS = object()


def finish_workout(user_id, secret, workout_ref, workout_date, *,
                   exercises=NO_LOGGED_SETS, idempotency_key=None, **completion_kwargs):
    """Finish the selected day's scheduled workout without a prior start.

    Strength and dedicated cardio days complete through the one canonical
    authority (``start_session`` → ``complete_workout``): one day claim, replay
    as ``already_completed``. Rest days and other weekdays stay refused.

    Founder 12-22 lean workout logging: an optional ``exercises`` list carries
    the sets the user logged on Workout Detail; they are stored on the session
    this finish creates, in the same transaction. A replay returns the first
    result and never applies new sets. Only a request that carries the key
    gets ``session_ref`` back (older clients parse exact response keys).
    """
    today = app_today()
    if not isinstance(workout_date, str):
        raise InvalidSessionRequest("workout date is required")
    if workout_date != today.isoformat():
        raise WorkoutNotStartable("the workout date is no longer current")
    workout = resolve_startable_workout(user_id, secret, workout_ref, today)
    if workout["kind"] not in FINISHABLE_KINDS:
        raise WorkoutNotStartable("that workout cannot be finished with this command")
    opted_in = exercises is not NO_LOGGED_SETS
    logged = (parse_logged_sets(exercises, allowed_exercise_ids(workout))
              if opted_in else None)
    native = NativeWorkoutIdentity(
        workout_ref=workout["workout_ref"],
        plan_lineage_id=workout["plan_lineage"],
        plan_mutation_version=workout["mutation_version"],
    )

    def _direct():
        return start_session(user_id, today=today, native=native,
                             finish_without_photo=completion_kwargs,
                             logged_sets=logged, logged_key=idempotency_key)

    result = _direct()
    if result.outcome is SessionOutcome.CONFLICT and result.session is not None:
        reconciled = reconcile_retired_session(
            user_id, result.session.public_id, today=today,
            workout_ref=workout["workout_ref"], prefer_fresh=logged is not None,
            **completion_kwargs)
        result = reconciled if reconciled is not None else _direct()
    if result.outcome is SessionOutcome.CONFLICT:
        raise ActiveSessionExists("the active session must be resolved")
    if result.outcome not in {SessionOutcome.COMPLETED, SessionOutcome.ALREADY_COMPLETED}:
        raise SessionTerminal("the workout session is no longer completable")
    replayed = result.outcome is SessionOutcome.ALREADY_COMPLETED
    body = {
        "outcome": "already_completed" if replayed else "created",
        "workout_ref": workout["workout_ref"],
        "workout_date": workout_date,
    }
    if opted_in:
        if result.session is not None:
            ref, revision = result.session.public_id, result.session.checkpoint_revision
        else:
            ref, revision = completed_session_ref_for_day(user_id, today)
        body["session_ref"], body["checkpoint_revision"] = ref, revision
    return SessionCommandResult(body, 200, replayed=replayed)


def current(user_id: int) -> SessionCommandResult:
    """The owner's current ACTIVE session, or a deliberate no-session state.

    This is the app-restart recovery contract: the returned projection carries
    the durable checkpoint AND its revision, so nothing a client needs to reopen
    a workout lives only in client memory. A terminal session is never reported
    here as current -- it has vacated the active slot by definition.
    """
    today = app_today()
    result = get_current_session(user_id, today=today)
    if result.outcome is SessionOutcome.NOT_FOUND or result.session is None:
        return SessionCommandResult({"session": None}, 200)
    row = _owned_session(user_id, result.session.public_id)
    return SessionCommandResult({"session": _project(row, today)}, 200)


def read(user_id: int, session_ref: object) -> SessionCommandResult:
    """Read one owned session by public reference, including terminal states.

    This does not change /current's active-only recovery meaning. The shared
    owner-scoped lookup and canonical view provide the same projection as the
    command responses, without touching the session or its completion effects.
    """
    row = _owned_session(user_id, session_ref)
    return SessionCommandResult({"session": _project(row)}, 200)


def resume(
    user_id: int, session_ref: object, expected_revision: Optional[int] = None
) -> SessionCommandResult:
    """Re-attach to an owned, eligible ACTIVE session.

    Never creates a session and never duplicates a workout: it resolves an
    existing owned row and, at most, bumps its activity timestamp. Durable
    progress is untouched, so the revision cannot move and a retry is free.
    """
    today = app_today()
    row = _owned_session(user_id, session_ref)
    _reject_terminal(row)
    _require_revision(row, expected_revision)
    result = resume_session(user_id, row.public_id, today=today)
    if result.outcome is SessionOutcome.NOT_FOUND:
        raise SessionNotFound("session was not found")
    if result.outcome in _TERMINAL_OUTCOMES:
        raise SessionTerminal("the workout session is already terminal")
    if result.outcome is SessionOutcome.STALE_SESSION_REQUIRES_RESOLUTION:
        raise SessionStale("the workout session needs resolution")
    return SessionCommandResult(
        {"session": _project(_owned_session(user_id, row.public_id), today)}, 200)


def checkpoint(
    user_id: int,
    secret,
    session_ref: object,
    key: str,
    base_revision: int,
    parse_payload,
) -> SessionCommandResult:
    """Durably record one bounded full progress snapshot.

    The ordering that makes this safe -- terminal refusal, membership validation
    against the session's own canonical workout, replay decided before any
    mutation, then one conditional UPDATE keyed on the declared base revision --
    is :func:`workout_session.execution.record_checkpoint`, shared verbatim with
    the browser transport since Sprint 14 PR2.

    What stays native is the one genuinely native step: naming the session's
    canonical workout by re-resolving the opaque ``workout_ref`` it stored at
    start. Re-resolution through the same reference is what makes plan drift
    visible -- the reference is bound to the plan lineage and mutation version,
    so a regenerated or mutated plan can no longer produce it and the session is
    reported stale instead of being silently rebound to a newer definition.

    ``parse_payload`` is a callable taking the allowed exercise identities, so
    the caller never has to know the workout before it is resolved.
    """
    result = record_checkpoint(
        user_id, session_ref, key, base_revision,
        lambda row: _session_exercise_ids(user_id, secret, row),
        parse_payload,
        today=app_today(),
    )
    return SessionCommandResult(
        {"session": project_session(result.row, result.view)}, 200,
        replayed=result.replayed)


def abandon(
    user_id: int,
    session_ref: object,
    expected_revision: Optional[int] = None,
    reason: Optional[str] = None,
) -> SessionCommandResult:
    """Terminalize an owned ACTIVE session without any completion side effect.

    Retry-safe by construction: the transition is a conditional UPDATE on
    ``status='active'``, so exactly one caller wins and every later or losing
    caller observes the same terminal state instead of an error. The persisted
    row and its checkpoint history are preserved, never deleted.
    """
    today = app_today()
    row = _owned_session(user_id, session_ref)
    if row.status == WORKOUT_SESSION_ABANDONED:
        return SessionCommandResult({"session": _project(row, today)}, 200, True)
    if row.status == WORKOUT_SESSION_COMPLETED:
        raise SessionTerminal("the workout session is already completed")
    _require_revision(row, expected_revision)
    result = abandon_session(user_id, row.public_id, reason=reason)
    if result.outcome is SessionOutcome.ALREADY_COMPLETED:
        raise SessionTerminal("the workout session is already completed")
    if result.outcome is SessionOutcome.NOT_FOUND:
        raise SessionNotFound("session was not found")
    row = _owned_session(user_id, row.public_id)
    return SessionCommandResult(
        {"session": _project(row, today)}, 200,
        replayed=result.outcome is SessionOutcome.ALREADY_ABANDONED)


# The completion preflight is the canonical domain's too: ownership, an
# abandoned session and a stale declared revision are refusable identically on
# either transport, and both must reach the same in-transaction guard afterwards.
prepare_complete = prepare_completion


def complete(
    user_id: int,
    session_ref: object,
    expected_revision: int,
    **completion_kwargs,
) -> SessionCommandResult:
    """Complete THROUGH the canonical completion authority.

    This function writes nothing itself. It resolves ownership, then hands a
    session-scoped command to ``workout_session.complete_session``, which
    delegates to ``workout_completion.complete_workout`` -- the same single
    transaction the browser route and the AI-coach tool use. Exact-once is that
    transaction's ``uq_pump_check_day`` claim, so a lost response replayed here
    returns the completed outcome and produces no second PumpCheck, WorkoutLog,
    XP grant, quest claim or activity row.

    ``expected_revision`` is carried into the transaction and verified under the
    session row lock, so completion cannot silently discard progress that landed
    after the client last read the session.
    """
    today = app_today()
    row = _owned_session(user_id, session_ref)
    if row.status == WORKOUT_SESSION_ABANDONED:
        raise SessionTerminal("the workout session was abandoned")
    result = complete_session(
        user_id, row.public_id, today=today,
        expected_checkpoint_revision=expected_revision,
        **completion_kwargs,
    )
    if result.outcome is SessionOutcome.NOT_FOUND:
        raise SessionNotFound("session was not found")
    if result.outcome is SessionOutcome.ALREADY_ABANDONED:
        raise SessionTerminal("the workout session was abandoned")
    if result.outcome is SessionOutcome.STALE_SESSION_REQUIRES_RESOLUTION:
        raise SessionStale("the workout session needs resolution")
    if result.outcome is SessionOutcome.CONFLICT:
        if result.conflict_reason == "revision":
            raise RevisionConflict("the declared revision is not current")
        raise SessionTerminal("the workout session was abandoned")
    row = _owned_session(user_id, row.public_id)
    completion: Optional[CompletionResult] = result.completion
    payload = {"session": _project(row, today)}
    payload["completion"] = project_completion(completion)
    return SessionCommandResult(
        payload, 200,
        replayed=result.outcome is SessionOutcome.ALREADY_COMPLETED)
