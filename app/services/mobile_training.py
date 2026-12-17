"""Canonical read-only projections for the native Training surface."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
from datetime import datetime, timezone

from app.services.exercise_catalog import resolve_exercise
from app.services.private_exercises import owned_catalog, program_exercise_ids
from app.services.plan_mutation import InvalidMutation
from app.services.plan_mutation.fingerprint import snapshot_fingerprint
from app.services.plan_mutation.validation import (
    FIELD_EXERCISE_CONTEXT,
    validate_exercise_context,
)
from app.services.today_facts import get_active_plan
from app.services.training_generation.capability import (
    public_capability_constraints,
)
from app.services.training_generation.preference_contract import (
    BODY_FOCUS_VALUES,
    CARDIO_DAYS,
    CARDIO_DURATIONS,
    CARDIO_INTENSITIES,
    CARDIO_TYPES,
    DAY_COUNTS,
    DURATIONS,
    EQUIPMENT_VALUES,
    FOCUS_VALUES,
    STYLE_RULE_KEYS,
)
from app.services.training_generation.plan_schema import (
    NATIVE_MAX_EXERCISES_PER_DAY as MAX_EXERCISES_PER_DAY,
    SCORE_MAX,
    SCORE_MIN,
    cardio_session_of,
    session_minutes,
)
from app.services.training_generation.response_validator import (
    WEEKDAYS,
    validate_plan_structure,
)
from app.services.training_plan_origin import resolve_plan_origin
from app.services.workout_state import WorkoutStateReadError, resolve_workout_state
from app.services.workout_state.models import SCHEDULE_SCHEDULED
from app.services.workout_state.snapshot import coherent_read_snapshot
from app.timeutil import app_today


CONTRACT_VERSION = 1
_PLAN_DATA_MAX = 256_000
_REST_SECONDS_MAX = 86_400
_REF_BYTES = 18
_REF_INFO = b"axisai/mobile-training/workout-ref/v1"
WORKOUT_REF_RE = re.compile(r"^[A-Za-z0-9_-]{24}$")
_REST_RE = re.compile(r"^(0|[1-9][0-9]*) (sn|dk)$")
_KIND = {"antrenman": "training", "kardiyo": "cardio", "dinlenme": "rest"}

# G4 (#530): per-request opt-in to independent cardio sessions, the same
# strict shape as LP21's ``include_origin``. Absent → the legacy contract,
# byte-identical (a strength day's session is not projected, not generated
# and not addressable); exactly ``1`` → sessions; anything else is refused.
INCLUDE_SESSIONS_PARAM = "include_sessions"
# A session reference is minted over a slot outside the weekday range, so it
# can never equal, or be resolved as, a day's ``workout_ref``.
SESSION_SLOT_OFFSET = 7
SESSION_DAY = "day"
SESSION_CARDIO = "cardio_session"
STATE_COMPLETED = "completed"
STATE_SKIPPED = "skipped"
STATE_INCOMPLETE = "incomplete"


class InvalidSessionsExpansion(ValueError):
    """``include_sessions`` was present but not exactly ``1``."""


# V12-10: per-request opt-in to the workout split (``bolunme``), same strict
# shape. Build 101127 decodes the preferences response and the current plan
# with exact keys and builds its request from exactly the eleven fields, so
# absent → byte-identical legacy contract; exactly ``1`` → the split members.
INCLUDE_SPLIT_PARAM = "include_split"


class InvalidSplitExpansion(ValueError):
    """``include_split`` was present but not exactly ``1``."""


def split_requested(args) -> bool:
    values = args.getlist(INCLUDE_SPLIT_PARAM)
    if not values:
        return False
    if values == ["1"]:
        return True
    raise InvalidSplitExpansion(INCLUDE_SPLIT_PARAM)


def sessions_requested(args) -> bool:
    values = args.getlist(INCLUDE_SESSIONS_PARAM)
    if not values:
        return False
    if values == ["1"]:
        return True
    raise InvalidSessionsExpansion(INCLUDE_SESSIONS_PARAM)


def cardio_session_ref(secret, user_id: int, lineage: str, mutation_version: int, slot: int) -> str:
    """The opaque reference of ``slot``'s cardio session (never a day ref)."""
    return workout_ref(secret, user_id, lineage, mutation_version,
                       int(slot) + SESSION_SLOT_OFFSET)


def day_kind(tip: str) -> str:
    """A canonical plan day ``tip`` in the native vocabulary (``kind``).

    The one mapping the current plan, the workout detail and the opted-in
    Today summary all publish, so the three can never name a day differently.
    """
    return _KIND[tip]


class PlanUnprojectable(ValueError):
    """A persisted current plan exists but cannot satisfy the native contract."""


class TrainingReadUnavailable(RuntimeError):
    """A canonical persistence authority could not be read."""


class WorkoutNotFound(LookupError):
    """A reference is malformed or cannot name a published workout."""


class WorkoutStale(LookupError):
    """A well-formed reference does not match the owner's current revision."""


def preference_contract(minor: bool = False, *, sessions: bool = False,
                        split: bool = False) -> dict:
    """Return deterministic rendering metadata from the canonical vocabularies.

    ``minor`` (profile age < 18) omits the choices the youth boundary refuses,
    so the client never offers them; the generator still refuses them itself.
    """
    from app.services.training_generation import youth_safety
    styles = set(STYLE_RULE_KEYS) - (youth_safety.REFUSED_STYLES if minor else set())
    focus = set(FOCUS_VALUES) - (youth_safety.REFUSED_FOCUS if minor else set())
    contract = {
        "contract_version": CONTRACT_VERSION,
        "fields": {
            "gun_sayisi": _integer_field(3, DAY_COUNTS),
            "ekipman": _token_field("spor_salonu", EQUIPMENT_VALUES),
            "odak": _token_field("tum_vucut", BODY_FOCUS_VALUES),
            "sure": _integer_field(45, DURATIONS),
            "kardiyo_tipi": _token_field("yok", CARDIO_TYPES),
            "kardiyo_gun": _integer_field(0, CARDIO_DAYS),
            "kardiyo_sure": _integer_field(20, CARDIO_DURATIONS),
            "kardiyo_yogunluk": _token_field("orta", CARDIO_INTENSITIES),
            "antrenman_tarzi": _token_field("genel", styles),
            "odak_hedef": _token_field("genel", focus),
            "injuries": {"type": "string", "default": ""},
        },
        "capability_constraints": public_capability_constraints(sessions=sessions),
    }
    if split:
        # V12-10 opt-in only: one more token field (last) and its constraints.
        from app.services.training_generation import split_preference
        from app.services.training_generation.capability import public_split_constraints
        contract["fields"]["bolunme"] = _token_field(
            split_preference.DEFAULT_SPLIT, split_preference.PUBLISHED_SPLITS)
        contract["capability_constraints"] = (
            contract["capability_constraints"] + public_split_constraints())
    return contract


def build_current_plan(
    user_id: int, secret, *, sessions_enabled: bool = False,
    include_origin: bool = False,
    include_editor_revision: bool = False,
    include_sessions: bool = False,
    include_split: bool = False,
) -> dict:
    """Project the authenticated owner's current plan inside one read snapshot."""
    try:
        with coherent_read_snapshot():
            plan = get_active_plan(user_id)
            if plan is None:
                return {"plan": None}
            return project_current_plan(
                plan, user_id, secret, sessions_enabled=sessions_enabled,
                include_origin=include_origin,
                include_editor_revision=include_editor_revision,
                include_sessions=include_sessions, include_split=include_split)
    except PlanUnprojectable:
        raise
    except WorkoutStateReadError as error:
        raise TrainingReadUnavailable("canonical workout state unavailable") from error
    except Exception as error:  # query/snapshot failures are not empty product state
        raise TrainingReadUnavailable("canonical Training read unavailable") from error


def project_current_plan(
    plan, user_id: int, secret, *, sessions_enabled: bool = False,
    include_origin: bool = False,
    include_editor_revision: bool = False,
    include_sessions: bool = False,
    include_split: bool = False,
) -> dict:
    """Project a known canonical row through the same current-plan authority."""
    try:
        day = app_today()
        projected = _project_plan(
            plan, user_id, secret, include_editor_revision=include_editor_revision,
            include_sessions=include_sessions)
        snapshot = resolve_workout_state(
            user_id,
            today=day,
            plan=plan,
            sessions_enabled=sessions_enabled,
            strict_reads=True,
        )
        current_ref = None
        if snapshot.schedule_state == SCHEDULE_SCHEDULED:
            candidate = projected["days"][day.weekday()]
            current_ref = candidate["workout_ref"]
        projected["current_workout_ref"] = current_ref
        if include_sessions:
            # G4 / D1: today's progress over every planned session. Opt-in
            # only; the legacy shape never sees this key or pays this read.
            projected["today_progress"] = _today_progress(
                projected["days"][day.weekday()], user_id, day,
                snapshot.completed_today, projected["plan_lineage"])
        if include_origin:
            # LP21 opt-in only: the legacy shape (and its strict mobile DTOs)
            # never sees this key or pays this read. A failed read raises
            # below; it is never downgraded to an ``unknown`` origin.
            projected["origin"] = resolve_plan_origin(plan, user_id)
        if include_split:
            # V12-10 opt-in only: the split this plan was GENERATED with
            # (provenance; a later edit may depart from it). NULL column =
            # not recorded (otomatik, pre-V1.2 or non-generator plan) → null.
            recorded = getattr(plan, "split_preference", None)
            projected["split"] = None if recorded is None else {"bolunme": recorded}
        return {"plan": projected}
    except PlanUnprojectable:
        raise
    except WorkoutStateReadError as error:
        raise TrainingReadUnavailable("canonical workout state unavailable") from error
    except Exception as error:
        raise TrainingReadUnavailable("canonical Training read unavailable") from error


def build_workout(user_id: int, secret, reference: str) -> dict:
    """Resolve one opaque reference against only the owner's current plan."""
    if not isinstance(reference, str) or not WORKOUT_REF_RE.fullmatch(reference):
        raise WorkoutNotFound("workout reference is not usable")
    try:
        with coherent_read_snapshot():
            plan = get_active_plan(user_id)
            if plan is None:
                raise WorkoutStale("workout reference is no longer current")
            projected = _project_plan(plan, user_id, secret)
            matched = None
            for day in projected["days"]:
                candidate = day["workout_ref"]
                if candidate is not None and hmac.compare_digest(candidate, reference):
                    matched = day
            if matched is None:
                raise WorkoutStale("workout reference is no longer current")
            return {
                "workout": {
                    "plan_lineage": projected["plan_lineage"],
                    "mutation_version": projected["mutation_version"],
                    "workout_ref": matched["workout_ref"],
                    "slot": matched["slot"],
                    "weekday": matched["weekday"],
                    "kind": matched["kind"],
                    "focus": matched["focus"],
                    "duration_minutes": matched["duration_minutes"],
                    "estimated_calories": matched["estimated_calories"],
                    "exercises": matched["exercises"],
                }
            }
    except (WorkoutStale, PlanUnprojectable):
        raise
    except Exception as error:
        raise TrainingReadUnavailable("canonical Training read unavailable") from error


def workout_ref(secret, user_id: int, lineage: str, mutation_version: int, slot: int) -> str:
    """Mint a deterministic opaque reference bound to owner, revision, and slot."""
    key_material = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    subkey = hmac.new(key_material, _REF_INFO, hashlib.sha256).digest()
    message = (
        f"{int(user_id)}\x00{lineage}\x00{int(mutation_version)}\x00{int(slot)}"
    ).encode("utf-8")
    digest = hmac.new(subkey, message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:_REF_BYTES]).decode("ascii")


def _integer_field(default, choices):
    return {"type": "integer", "default": default, "choices": sorted(choices)}


def _token_field(default, choices):
    return {"type": "token", "default": default, "choices": sorted(choices)}


def _validated_document(raw, *, include_editor_revision=False) -> dict:
    """The canonical plan document's validated program (shared by the active
    plan projection and the PD2 pending-draft preview)."""
    if not isinstance(raw, str) or len(raw) > _PLAN_DATA_MAX:
        raise ValueError("invalid plan document")
    document = json.loads(raw)
    if not isinstance(document, dict) or not set(document) <= {
            "program", "haftalik_ozet", "exercise_context"}:
        raise ValueError("invalid plan document keys")
    # ``exercise_context`` is server-created persistence metadata for the
    # native command, not provider plan structure. Keep the canonical plan
    # validator closed by passing only the shape it owns.
    plan_document = {
        key: document[key]
        for key in ("program", "haftalik_ozet")
        if key in document
    }
    if include_editor_revision:
        validate_exercise_context(document.get(FIELD_EXERCISE_CONTEXT))
    # Canonical Add used to persist this exact four-field shape. Supply
    # its missing rest value only in the read projection.
    program = plan_document.get("program")
    if isinstance(program, list):
        for day in program:
            exercises = day.get("egzersizler") if isinstance(day, dict) else None
            if isinstance(exercises, list):
                for exercise in exercises:
                    if (isinstance(exercise, dict)
                            and set(exercise) == {"isim", "set", "tekrar", "exercise_id"}):
                        exercise["dinlenme"] = "0"
    # A stored plan is read whichever client asks: sessions are always
    # admitted here and only the PROJECTION depends on the opt-in.
    validated = validate_plan_structure(
        plan_document, allow_exercise_id=True, allow_sessions=True)
    return validated


def _project_plan(plan, user_id, secret, *, include_editor_revision=False,
                  include_sessions=False) -> dict:
    try:
        lineage = _lineage(plan.lineage_id)
        version = _version(plan.mutation_version)
        created_at = _utc_iso(plan.created_at)
        score = _score(plan.score)
        raw = plan.plan_data
        validated = _validated_document(
            raw, include_editor_revision=include_editor_revision)
        by_weekday = {day["gun"]: day for day in validated["program"]}
        catalog = owned_catalog(user_id, program_exercise_ids(validated["program"]))
        days = [
            _project_day(
                by_weekday[weekday], slot, user_id, secret, lineage, version, catalog,
                include_sessions=include_sessions,
            )
            for slot, weekday in enumerate(WEEKDAYS)
        ]
        projected = {
            "plan_lineage": lineage,
            "mutation_version": version,
            "created_at": created_at,
            "score": score,
            "current_workout_ref": None,
            "days": days,
        }
        if include_editor_revision:
            projected["snapshot"] = snapshot_fingerprint(raw)
        return projected
    except PlanUnprojectable:
        raise
    except (
        ValueError, TypeError, KeyError, AttributeError, OverflowError,
        RecursionError, InvalidMutation,
    ) as error:
        raise PlanUnprojectable("persisted plan is not projectable") from error


def project_preview_document(document_json, user_id: int, *,
                             include_sessions: bool = False) -> dict:
    """PD2: project a NOT-YET-ACTIVE candidate document for review.

    Same validation, day/exercise shape and catalog resolution as the active
    plan read, so what the owner reviews is exactly what Accept activates.
    It carries no ``workout_ref`` / lineage / version: a draft cannot be
    started, logged, edited or rewarded (it is not a plan yet).
    """
    try:
        validated = _validated_document(document_json)
        by_weekday = {day["gun"]: day for day in validated["program"]}
        catalog = owned_catalog(user_id, program_exercise_ids(validated["program"]))
        days = [
            _project_day(by_weekday[weekday], slot, user_id, None, None, None, catalog,
                         include_sessions=include_sessions, with_refs=False)
            for slot, weekday in enumerate(WEEKDAYS)
        ]
        return {"days": days}
    except PlanUnprojectable:
        raise
    except (
        ValueError, TypeError, KeyError, AttributeError, OverflowError,
        RecursionError, InvalidMutation,
    ) as error:
        raise PlanUnprojectable("candidate plan is not projectable") from error


def _project_day(day, slot, user_id, secret, lineage, version, catalog,
                 *, include_sessions=False, with_refs=True):
    if len(day["egzersizler"]) > MAX_EXERCISES_PER_DAY:
        raise PlanUnprojectable("day exceeds the native exercise bound")
    kind = day_kind(day["tip"])
    reference = None
    if kind != "rest" and with_refs:
        reference = workout_ref(secret, user_id, lineage, version, slot)
    projected = {
        "slot": slot,
        "weekday": day["gun"],
        "kind": kind,
        "focus": day["odak"],
        "duration_minutes": day["sure_dk"],
        "estimated_calories": day["tahmini_kalori"],
        "workout_ref": reference,
        "exercises": [_project_exercise(item, catalog=catalog) for item in day["egzersizler"]],
    }
    if include_sessions:
        # G4: the strength day keeps its own list, minutes and focus; its
        # cardio session is a separate block with its own reference. Without
        # the opt-in the day is projected exactly as before (strength only),
        # which is everything a legacy client can show, start and edit.
        session = cardio_session_of(day)
        block = None
        if session is not None:
            exercises = session["egzersizler"]
            if len(exercises) > MAX_EXERCISES_PER_DAY:
                raise PlanUnprojectable("session exceeds the native exercise bound")
            block = {
                "workout_ref": (cardio_session_ref(
                    secret, user_id, lineage, version, slot) if with_refs else None),
                "duration_minutes": session_minutes(exercises),
                "exercises": [_project_exercise(item, catalog=catalog)
                              for item in exercises],
            }
        projected["cardio_session"] = block
    return projected


def _today_progress(today_day, user_id, today, day_completed, plan_lineage):
    """D1: a day with several planned sessions is complete only when every
    one of them reached a terminal state; completion and skipping stay
    distinguishable per session. A single-session day keeps its existing
    meaning exactly (the canonical completion claim)."""
    if today_day["kind"] == "rest":
        return None
    sessions = [{
        "session": SESSION_DAY,
        "kind": today_day["kind"],
        "workout_ref": today_day["workout_ref"],
        "state": STATE_COMPLETED if day_completed else STATE_INCOMPLETE,
    }]
    block = today_day.get("cardio_session")
    if block is not None:
        from app.services.training_session_outcomes import outcomes_for_day
        outcome = outcomes_for_day(user_id, today, plan_lineage).get("cardio")
        sessions.append({
            "session": SESSION_CARDIO,
            "kind": "cardio",
            "workout_ref": block["workout_ref"],
            "state": outcome or STATE_INCOMPLETE,
        })
    states = [item["state"] for item in sessions]
    if all(state == STATE_COMPLETED for state in states):
        status = "complete"
    elif STATE_INCOMPLETE not in states:
        status = "complete_with_skips"
    elif any(state != STATE_INCOMPLETE for state in states):
        status = "partial"
    else:
        status = "not_started"
    return {"date": today.isoformat(), "status": status, "sessions": sessions}


def _project_exercise(item, *, catalog=None):
    exercise_id = item.get("exercise_id")
    if not isinstance(exercise_id, str):
        raise PlanUnprojectable("canonical exercise identity is missing")
    definition = resolve_exercise(exercise_id=exercise_id, catalog=catalog)
    return {
        "exercise_id": definition.exercise_id,
        "display_name": definition.canonical_name,
        "sets": item["set"],
        "reps": item["tekrar"],
        "rest": _rest(item["dinlenme"]),
        "notes": item["not"],
    }


def _rest(display):
    seconds = None
    if display == "0":
        seconds = 0
    else:
        match = _REST_RE.fullmatch(display)
        if match:
            value = int(match.group(1))
            candidate = value if match.group(2) == "sn" else value * 60
            if candidate <= _REST_SECONDS_MAX:
                seconds = candidate
    return {"display_text": display, "seconds": seconds}


def _lineage(value):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 64
        or any(ord(char) < 33 or ord(char) > 126 for char in value)
    ):
        raise PlanUnprojectable("invalid plan lineage")
    return value


def _version(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PlanUnprojectable("invalid mutation version")
    return value


def _score(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PlanUnprojectable("invalid score")
    numeric = float(value)
    if not math.isfinite(numeric) or not SCORE_MIN <= numeric <= SCORE_MAX:
        raise PlanUnprojectable("invalid score")
    return numeric


def _utc_iso(value):
    if not isinstance(value, datetime):
        raise PlanUnprojectable("invalid creation time")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    else:
        value = value.astimezone(timezone.utc)
    return value.isoformat().replace("+00:00", "Z")
