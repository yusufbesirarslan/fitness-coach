"""The one canonical confirmed-workout-completion mutation (Sprint 7 PR2).

Every production path that means "the user completed today's workout" — the
``POST /workout/complete`` route and the AI-coach gym-photo tool — funnels
through :func:`complete_workout`. This module owns the single atomic transaction
and the deterministic replay/conflict semantics; entry paths keep only transport,
validation, provider I/O and response shaping.

Guarantees:

* **Atomic** — the day claim (``WorkoutCompletionDay``), the PumpCheck of a
  photo completion, the completion marker, quest progress, XP and the activity
  row commit together or not at all. A failure in any *required* write rolls
  the whole thing back (no half-completed day).
* **Idempotent / replay-safe** — a read-only preflight short-circuits obvious
  replays; a re-check under the (owner, day) lock and the
  ``uq_workout_completion_day`` / historical ``uq_pump_check_day`` unique
  constraints are the durable, concurrency-safe claim. The race-loser and the
  sequential replay both return ``ALREADY_COMPLETED`` (a normal outcome, never
  an HTTP 500).
* **Photo is optional evidence (PRIV-K6-B1)** — a ``PROOF_NONE`` command claims
  the day with no PumpCheck, no image, no photo bonus, no Pump Check challenge
  event and no friend share. It is the same completion, not a failed Pump Check.
* **No network in the transaction** — remote work happens in the entry path
  before the command is built.

Side-effect classification (see docs/WORKOUT_STATE.md):
  - required & atomic: day claim, PumpCheck (photo only), marker WorkoutLog,
    quest, XP, activity, friend share-messages (photo only);
  - best-effort in-tx (savepoint-isolated, swallowed on failure): challenge
    progress + challenge-completion badge/notification/feed via ``record_event``;
  - response enrichment (not a DB mutation): presigned image URL, Redis
    leaderboard after_commit — owned by the entry path / existing helpers.
"""
import json
from datetime import datetime

from flask import current_app
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    Message,
    WORKOUT_COMPLETION_MARKER,
    WORKOUT_SESSION_ABANDONED,
    PumpCheck,
    WorkoutCompletionDay,
    WorkoutLog,
)
from app.observability import current_request_id
from app.services.gamification import (
    _claim_quest,
    award_xp,
    get_level,
    level_title,
    log_activity,
)

from app.services.completion_fence import refusal_of as fence_refusal_of

from .models import (
    PROOF_PHOTO,
    CompleteWorkoutCommand,
    CompletionFenceRefused,
    CompletionOutcome,
    CompletionResult,
    SessionCompletionConflict,
)
from .queries import (
    already_completed_today,
    is_completion_day_violation,
    lock_completion_day,
    lock_session_for_completion,
    mark_session_completed,
)

WORKOUT_LOGGED_QUEST = "workout_logged"


def complete_workout(command: CompleteWorkoutCommand) -> CompletionResult:
    """Perform the one canonical confirmed completion for ``command``.

    Returns a :class:`CompletionResult`; raises only on a genuine, unexpected
    persistence failure (rolled back) or a :class:`SessionCompletionConflict`
    (a session-scoped completion of an already-abandoned session, rolled back
    with no artifacts) — never for the expected duplicate/replay case. Callers
    map the result to their own response and translate a raised exception through
    the app's internal-error contract.

    Session linkage (Sprint 7 PR3, ``command.session_id``): the linked session is
    locked FIRST (fixed lock order), then — atomically in the same transaction as
    the day claim/marker/XP — terminalized ACTIVE→COMPLETED. Every path that ends
    with the day completed also terminalizes the owned matching ACTIVE session
    (fresh create, preflight replay, locked re-check, and the unique-claim
    race-loser), so a matching session is never left permanently ACTIVE and
    COMPLETED is never written without a completion claim. ``session_id is
    None`` is the unchanged legacy path (photo completions only — a
    ``PROOF_NONE`` command cannot be built without a session).
    """
    is_photo = command.proof == PROOF_PHOTO
    now = datetime.utcnow()

    # FIXED lock order: lock the session row BEFORE any completion artifact, on
    # every path, so create and reconciliation can never deadlock. An explicitly
    # ABANDONED session cannot be completed — fail closed with no artifacts.
    session = None
    if command.session_id is not None:
        session = lock_session_for_completion(command.user_id, command.session_id)
        if session is not None and session.status == WORKOUT_SESSION_ABANDONED:
            db.session.rollback()
            _log(command.entry_path, "session_abandoned_conflict")
            raise SessionCompletionConflict(
                "cannot complete an abandoned workout session", reason="abandoned"
            )
        # A photo-free completion IS the completion of an owned, persisted
        # session; without a lockable owned row there is nothing to complete.
        if session is None and not is_photo:
            db.session.rollback()
            _log(command.entry_path, "session_abandoned_conflict")
            raise SessionCompletionConflict(
                "a photo-free completion needs its owned workout session",
                reason="abandoned",
            )
        # PR5 optimistic precondition, evaluated while the row is locked so a
        # checkpoint cannot slip in between the check and the completion. It
        # closes the gap where a client completes against a revision it no
        # longer holds and silently loses the progress written since. FAIL
        # CLOSED: a declared precondition that cannot be evaluated (no lockable
        # session row) is refused, never waved through.
        if command.expected_checkpoint_revision is not None and (
            session is None
            or (session.checkpoint_revision or 0)
            != command.expected_checkpoint_revision
        ):
            db.session.rollback()
            _log(command.entry_path, "session_revision_conflict")
            from app.services.workout_session.metrics import record_lifecycle_event
            record_lifecycle_event("revision_conflict")
            raise SessionCompletionConflict(
                "workout session progress moved on", reason="revision"
            )

    # Preflight (optimization only): skip the whole mutation for an obvious
    # replay. The DB unique constraint below is what actually makes it safe.
    if already_completed_today(command.user_id, command.today):
        # Reconciliation: the day is already completed, but a matching ACTIVE
        # session must still be terminalized (never left ACTIVE) — with NO
        # duplicate PumpCheck/marker/XP/quest/activity. The session is already
        # locked in this transaction; terminalize + commit.
        if mark_session_completed(session, now):
            db.session.commit()
            _log(command.entry_path, "already_completed_preflight_session_reconciled")
        else:
            # No session terminalization needed. Release the FOR UPDATE lock if we
            # took one (session already terminal); the pure legacy path (no
            # session) is left byte-identical — no write, no rollback.
            if session is not None:
                db.session.rollback()
            _log(command.entry_path, "already_completed_preflight")
        return CompletionResult(outcome=CompletionOutcome.ALREADY_COMPLETED)

    claim = WorkoutCompletionDay(
        user_id=command.user_id,
        date_key=command.today.isoformat(),
        proof=command.proof,
    )
    # Photo evidence only when a photo was actually submitted and validated by
    # the entry path. A photo-free completion writes NO PumpCheck: no gallery
    # item, no feed object, no image key, no fabricated analysis.
    pump_check = PumpCheck(
        user_id=command.user_id,
        image_key=command.image_key,
        location_type=command.location_type,
        description=command.description,
        workout_score=command.workout_score,
        valid=command.valid,
        fallback=command.fallback,
        date_key=command.today.isoformat(),
        visibility=command.visibility,
        shared_friend_ids=list(command.shared_friend_ids),
    ) if is_photo else None
    try:
        # LP-13: the claim is written ONLY under the (owner, day) boundary that
        # start_session also takes before it re-checks the claim and inserts, so
        # a start can never slip a new ACTIVE session in between its guard and
        # this commit — the gap a session-less completion (no session row to
        # lock or terminalize) used to leave open. Taken after the session row
        # (fixed order: session row -> day lock -> artifacts) and after every
        # replay short-circuit, so replays stay lock-free; the lock is held only
        # for this local transaction, never across provider I/O.
        lock_completion_day(command.user_id, command.today)
        # PRIV-K6-B1 locked re-check. The preflight above is an optimization; the
        # day may have been claimed by a writer that committed while we waited
        # for the lock (or by a historical PumpCheck the claim table cannot
        # see). Under PostgreSQL READ COMMITTED this statement runs on a fresh
        # snapshot taken after the lock was granted, so every completion writer
        # that holds the same lock is already visible here.
        if already_completed_today(command.user_id, command.today):
            if mark_session_completed(session, now):
                db.session.commit()
            else:
                db.session.rollback()
            _log(command.entry_path, "already_completed_locked")
            return CompletionResult(outcome=CompletionOutcome.ALREADY_COMPLETED)
        db.session.add(claim)
        if pump_check is not None:
            db.session.add(pump_check)
        # Flush now so a concurrent uq_workout_completion_day / uq_pump_check_day
        # conflict surfaces here (and is handled identically to a commit-time
        # conflict), and so pump_check.id / created_at are available for the
        # friend-message payload.
        db.session.flush()

        if pump_check is not None:
            # Best-effort challenge funnel — savepoint-isolated + self-swallowing,
            # so a challenge failure can never block the completion (existing
            # contract). Pump Check challenges count real Pump Checks only.
            _record_pump_check_created(command.user_id)
            _fan_out_friend_messages(command, pump_check)

        # Completion marker: paired with the day claim in the same transaction so
        # a marker without a completion claim can never be produced by this writer.
        db.session.add(
            WorkoutLog(
                user_id=command.user_id,
                exercise_name=WORKOUT_COMPLETION_MARKER,
                sets=1,
                reps=1,
                weight_kg=0,
                volume=0,
            )
        )

        # Quest + XP + activity — all commit-free helpers (verified); this service
        # owns the single commit so every side effect is atomic with completion.
        quest_result = _claim_quest(command.user_id, WORKOUT_LOGGED_QUEST)
        # The photo bonus rewards an attached, validated photo — never a
        # photo-free completion (also refused when building the command).
        from app.services.gamification import REWARDS_AVAILABLE
        total_grant = (command.base_xp + (command.photo_bonus if is_photo else 0)
                       if REWARDS_AVAILABLE else 0)  # founder 12-22: no hidden XP
        new_total = award_xp(command.user_id, total_grant)
        log_activity(
            command.user_id, "workout_completed", command.resolved_activity_text)

        # Terminalize the linked session ACTIVE→COMPLETED in the SAME transaction,
        # before the single commit — one atomic unit with all completion artifacts.
        session_completed = mark_session_completed(session, now)

        # Keep the existing session -> day -> User lock order (award_xp locks
        # User only while rewards are available). The admitted Coach tool's original success
        # receipt commits atomically with completion/XP, including lost acks.
        # A late D1 refusal rolls back the whole still-uncommitted transaction.
        from app.services.ai_allowances import execution as meter
        action = meter.current_action()
        if action is not None and action.feature == "coach":
            meter.canonical_within(command.user_id)

        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        # Only a verified daily-completion unique violation is a replay; any other
        # integrity failure is a real error and must not masquerade as "done".
        if is_completion_day_violation(exc):
            # Race-loser reconciliation: the winner wrote the day's claim, so
            # the rollback also undid our session terminalization. Re-lock and
            # terminalize the owned matching ACTIVE session in a fresh transaction
            # (no duplicate artifacts) — it must never be left permanently ACTIVE.
            _reconcile_session_after_race(command, now)
            _log(command.entry_path, "already_completed_race")
            return CompletionResult(outcome=CompletionOutcome.ALREADY_COMPLETED)
        _log(command.entry_path, "integrity_error")
        raise
    except Exception as exc:
        db.session.rollback()
        # PRIV-K6 rollback gate: the database fence refuses at COMMIT (custom
        # SQLSTATE class AX). Typed, never "already completed" and never a
        # generic integrity error, so entry paths can say whether a retry helps.
        refusal = fence_refusal_of(exc)
        if refusal is not None:
            _log(command.entry_path, "fence_refused")
            raise CompletionFenceRefused(
                refusal.reason, retryable=refusal.retryable) from exc
        _log(command.entry_path, "rollback")
        raise

    level = get_level(new_total)
    if is_photo:
        _log(command.entry_path, "created")
    else:
        _log(command.entry_path, "created_no_photo")
    if session_completed:
        from app.services.workout_session.metrics import record_lifecycle_event
        record_lifecycle_event("completed")
    # Product analytics v2: one server event per committed completion-day
    # claim (replays/ALREADY_COMPLETED never reach here). No-op unless ON.
    from app.services.product_analytics.emit import emit_authoritative
    emit_authoritative(command.user_id, "axis_v2_workout_completed",
                       f"workout_completion_day:{command.user_id}:{command.today}")
    return CompletionResult(
        outcome=CompletionOutcome.CREATED,
        proof=command.proof,
        pump_check_id=pump_check.id if pump_check is not None else None,
        new_total=new_total,
        level=level,
        title=level_title(level),
        quest_result=quest_result,
        xp_awarded=total_grant + (quest_result["xp"] if quest_result else 0),
    )


def _reconcile_session_after_race(command: CompleteWorkoutCommand, now: datetime) -> None:
    """After a daily-claim race loss (transaction rolled back), the day
    is completed by the winner but our linked session is still ACTIVE. Re-lock it
    (fixed lock order preserved: session row first) and terminalize ACTIVE→
    COMPLETED, committing a fresh, artifact-free transaction. A session that a
    concurrent request already made terminal (abandoned/completed) is left as-is —
    ``mark_session_completed`` is conditional on ACTIVE, so no state is clobbered
    and no duplicate work is done."""
    if command.session_id is None:
        return
    session = lock_session_for_completion(command.user_id, command.session_id)
    if mark_session_completed(session, now):
        db.session.commit()
    elif session is not None:
        db.session.rollback()


def _record_pump_check_created(user_id: int) -> None:
    """Feed the ``pump_check_created`` challenge metric (best-effort, in-tx).

    ``record_event`` is savepoint-isolated and swallows its own failures, so this
    never breaks the completion. Imported lazily to avoid an import cycle.
    """
    from app.services.challenges import record_event

    record_event(user_id, "pump_check_created")


def _fan_out_friend_messages(command: CompleteWorkoutCommand, pump_check: PumpCheck) -> None:
    """Share the Pump Check with explicitly selected friends (``visibility=friends``).

    Part of the atomic completion unit — identical to the pre-PR2 route behavior.
    """
    if command.visibility != "friends" or not command.shared_friend_ids:
        return
    # Launch V1: no user-to-user share is written, whatever the caller sent.
    from app.services import launch_social
    if not launch_social.available():
        return
    payload = json.dumps(
        {
            "pump_check_id": pump_check.id,
            "image_key": command.image_key,
            "environment": command.location_type,
            "description": command.description,
            "created_at": pump_check.created_at.isoformat() if pump_check.created_at else None,
        },
        ensure_ascii=False,
    )
    for friend_id in command.shared_friend_ids:
        db.session.add(
            Message(
                sender_id=command.user_id,
                receiver_id=friend_id,
                body=payload,
                message_type="pump_check",
            )
        )


def _log(entry_path: str, outcome: str) -> None:
    """Safe, bounded operational log — no identity, no workout content.
    Best-effort. Takes only the two bounded labels it emits (never the command,
    which carries the owner), so identity is unreachable from here."""
    try:
        current_app.logger.info(
            "[WORKOUT_COMPLETION] rid=%s op=complete_workout entry=%s outcome=%s",
            current_request_id(),
            entry_path,
            outcome,
        )
    except Exception:  # noqa: BLE001 — logging must never break the mutation
        pass
