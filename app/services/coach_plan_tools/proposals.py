"""Encode a typed command for durable proposal storage, and reconstruct it.

The stored payload is the bounded field set of the typed command — never a
raw prompt, never a provider body. Reconstruction names every constructor
keyword; it does not splat model JSON into a command.
"""
from dataclasses import dataclass

from app.services.coach_plan_policy import UNDO_LAST_CHANGE
from app.services.plan_mutation import (
    AddExerciseCommand,
    BatchPlanCommand,
    MoveTrainingDayCommand,
    RemoveExerciseCommand,
    ReplaceExerciseCommand,
    UpdateExercisePrescriptionCommand,
)
from app.services.plan_mutation.document import (
    FIELD_KIND,
    REST_TIP,
    _find_day,
    apply_command,
    parse_plan_document,
    remove_target_slots,
    serialize_plan_document,
)
from app.services.plan_mutation.fingerprint import (
    BATCH_COMMAND_TYPE,
    COMMAND_TYPES,
    UNDO_COMMAND_TYPE,
    command_type,
    semantic_fingerprint,
    snapshot_fingerprint,
    undo_fingerprint,
)
from app.services.today_facts import get_active_plan
from app.services.training_generation.plan_schema import CARDIO_SESSION_KEY


POLICY_KEY = "policy_version"
PREVIEW_KEY = "preview"


def encode_command(command):
    """Return ``(command_type, payload, fingerprint)`` for durable storage."""
    if command is UNDO_LAST_CHANGE:
        return UNDO_COMMAND_TYPE, {}, undo_fingerprint()
    kind = command_type(command)
    if isinstance(command, ReplaceExerciseCommand):
        payload = {
            "day": command.day,
            "exercise": command.exercise,
            "replacement": command.replacement,
        }
        if command.sets is not None:
            payload["sets"] = command.sets
        if command.reps is not None:
            payload["reps"] = command.reps
        return kind, payload, semantic_fingerprint(command)
    if isinstance(command, AddExerciseCommand):
        return kind, {
            "day": command.day,
            "exercise": command.exercise,
            "sets": command.sets,
            "reps": command.reps,
        }, semantic_fingerprint(command)
    if isinstance(command, RemoveExerciseCommand):
        # Selectors only when present, so a selector-less remove stores the
        # exact payload it always did.
        payload = {"day": command.day, "exercise": command.exercise}
        if command.match_sets is not None:
            payload["match_sets"] = command.match_sets
        if command.match_reps is not None:
            payload["match_reps"] = command.match_reps
        return kind, payload, semantic_fingerprint(command)
    if isinstance(command, UpdateExercisePrescriptionCommand):
        payload = {"day": command.day, "exercise": command.exercise}
        if command.sets is not None:
            payload["sets"] = command.sets
        if command.reps is not None:
            payload["reps"] = command.reps
        return kind, payload, semantic_fingerprint(command)
    if isinstance(command, MoveTrainingDayCommand):
        return kind, {
            "day": command.day, "target_day": command.target_day,
        }, semantic_fingerprint(command)
    if isinstance(command, BatchPlanCommand):
        # V12-05: the ordered single-command payloads, each in its own stored
        # shape; the batch fingerprint binds their order.
        operations = []
        for operation in command.operations:
            op_kind, op_payload, _ = encode_command(operation)
            operations.append({"type": op_kind, "payload": op_payload})
        return kind, {"operations": operations}, semantic_fingerprint(command)
    raise TypeError("unsupported mutation command")


def decode_command(command_type_name, payload):
    """Rebuild the typed command from a server-stored payload."""
    payload = payload or {}
    if command_type_name == UNDO_COMMAND_TYPE:
        return UNDO_LAST_CHANGE
    if command_type_name == "replace_exercise":
        return ReplaceExerciseCommand(
            day=payload["day"],
            exercise=payload["exercise"],
            replacement=payload["replacement"],
            sets=payload.get("sets"),
            reps=payload.get("reps"),
        )
    if command_type_name == "add_exercise":
        return AddExerciseCommand(
            day=payload["day"],
            exercise=payload["exercise"],
            sets=payload["sets"],
            reps=payload["reps"],
        )
    if command_type_name == "remove_exercise":
        return RemoveExerciseCommand(
            day=payload["day"],
            exercise=payload["exercise"],
            match_sets=payload.get("match_sets"),
            match_reps=payload.get("match_reps"),
        )
    if command_type_name == "update_exercise_prescription":
        return UpdateExercisePrescriptionCommand(
            day=payload["day"],
            exercise=payload["exercise"],
            sets=payload.get("sets"),
            reps=payload.get("reps"),
        )
    if command_type_name == "move_training_day":
        return MoveTrainingDayCommand(
            day=payload["day"], target_day=payload["target_day"])
    if command_type_name == BATCH_COMMAND_TYPE:
        operations = payload["operations"]
        if not isinstance(operations, list) or any(
                not isinstance(op, dict) or op.get("type") in (BATCH_COMMAND_TYPE, UNDO_COMMAND_TYPE)
                for op in operations):
            raise TypeError("unsupported stored batch")
        return BatchPlanCommand(operations=tuple(
            decode_command(op["type"], op["payload"]) for op in operations))
    raise TypeError("unsupported stored command type")


def preview_command(user_id, command):
    """Validate ``command`` against the current plan without persisting.

    Returns the plan row, bounded schedule preview metadata, and change status.
    """
    plan = get_active_plan(user_id)
    if plan is None:
        from app.services.plan_mutation.errors import PlanNotFound
        raise PlanNotFound("no active training plan")
    if not plan.lineage_id:
        from app.services.plan_mutation.errors import PlanStateConflict
        raise PlanStateConflict("this plan has no history identity")
    document, _program = parse_plan_document(plan.plan_data)
    _, changed = apply_command(document, command, coach=True)
    if changed and isinstance(command, MoveTrainingDayCommand):
        source = _find_day(_program, command.day)
        target = _find_day(_program, command.target_day)
        preview = {
            "source_rest": source.get(FIELD_KIND) == REST_TIP,
            "target_rest": target.get(FIELD_KIND) == REST_TIP,
            "source_cardio": CARDIO_SESSION_KEY in source,
            "target_cardio": CARDIO_SESSION_KEY in target,
        }
    else:
        preview = {}
    return plan, preview, changed


def changed_document_leaves(plan, command):
    """Every canonical-document leaf ``command`` would change on ``plan``.

    ``[(path, before, after), ...]`` from the authoritative stored bytes and
    the domain's own ``apply_command``; structural changes (a key or list
    entry appearing or disappearing) are reported as one leaf whose last path
    element is the container, so they can never look like a single ``set``
    edit. Read-only. ``None`` when the document cannot be evaluated.
    """
    try:
        document, _program = parse_plan_document(plan.plan_data)
        after, _changed = apply_command(document, command, coach=True)
    except Exception:
        return None
    leaves = []

    def walk(path, left, right):
        if isinstance(left, dict) and isinstance(right, dict):
            if set(left) != set(right):
                leaves.append((path + ("<keys>",), sorted(left), sorted(right)))
                return
            for key in sorted(left):
                walk(path + (key,), left[key], right[key])
        elif isinstance(left, list) and isinstance(right, list):
            if len(left) != len(right):
                leaves.append((path + ("<items>",), len(left), len(right)))
                return
            for index, (a, b) in enumerate(zip(left, right)):
                walk(path + (index,), a, b)
        elif type(left) is not type(right) or left != right:
            leaves.append((path, left, right))

    walk((), document, after)
    return leaves


def remove_candidates(user_id, command):
    """``(sets, reps)`` of every slot ``command``'s remove target matches.

    Read-only, answered by the domain's own identity rule on the active plan,
    so the candidates a clarification offers are exactly the slots the
    mutation would consider. ``None`` when there is no plan or the domain
    refuses the target outright (unknown day, unusable document) — the caller
    then lets the ordinary domain call produce its ordinary error.
    """
    from app.services.plan_mutation import PlanMutationError

    plan = get_active_plan(user_id)
    if plan is None:
        return None
    try:
        document, _program = parse_plan_document(plan.plan_data)
        return remove_target_slots(document, command.day, command.exercise)
    except PlanMutationError:
        return None


@dataclass(frozen=True)
class PlanBinding:
    lineage_id: str
    mutation_version: int
    snapshot_fingerprint: str


def plan_binding(plan):
    return PlanBinding(
        lineage_id=plan.lineage_id,
        mutation_version=plan.mutation_version,
        snapshot_fingerprint=snapshot_fingerprint(plan.plan_data),
    )


def binding_matches(proposal, plan):
    return (
        plan is not None
        and plan.lineage_id == proposal.plan_lineage_id
        and plan.mutation_version == proposal.base_mutation_version
        and snapshot_fingerprint(plan.plan_data)
        == proposal.base_snapshot_fingerprint
    )


def _program_of(document):
    if isinstance(document, list):
        return document
    if isinstance(document, dict):
        return document.get("program")
    return None


def session_impact_facts(user_id, command):
    """Whether applying ``command`` would change an ACTIVE session's fingerprint.

    Reads canonical session + fingerprint authorities. Never writes session
    state. An evaluation failure is ``impact_undeterminable``, never a guess.
    """
    from app.services.coach_plan_policy import ImpactFacts, UNDO_LAST_CHANGE
    from app.services.workout_session.queries import (
        fingerprint_for_program,
        get_active_session,
    )

    try:
        session = get_active_session(user_id)
        if session is None:
            return ImpactFacts(touches_active_session=False)
        slot = session.weekday_slot
        plan = get_active_plan(user_id)
        if plan is None:
            return ImpactFacts(touches_active_session=False)
        document, program = parse_plan_document(plan.plan_data)
        before = fingerprint_for_program(program, slot)
        if command is UNDO_LAST_CHANGE:
            from app.services.plan_mutation.journal import latest_reversible
            record = latest_reversible(user_id, plan.lineage_id)
            if record is None:
                return ImpactFacts(touches_active_session=False)
            _before_doc, before_program = parse_plan_document(
                record.before_snapshot)
            after = fingerprint_for_program(before_program, slot)
        else:
            new_document, _changed = apply_command(document, command)
            after = fingerprint_for_program(_program_of(new_document), slot)
        return ImpactFacts(touches_active_session=before != after)
    except Exception:
        return ImpactFacts(
            touches_active_session=False, impact_undeterminable=True)


def is_training_proposal(row):
    """Keep shared proposal storage separate from Training transport/actions."""
    return row is not None and row.command_type in (*COMMAND_TYPES.values(), UNDO_COMMAND_TYPE)


# S29 (#631): what the pending change does, as the plan it is BOUND to shows it.
#: Stored command type -> card kind (an undo proposal has no card).
PROPOSAL_CARD_KINDS = {
    "replace_exercise": "replace",
    "add_exercise": "add",
    "remove_exercise": "remove",
    "update_exercise_prescription": "update_prescription",
    "move_training_day": "move_day",
}
#: The wire card carries 1..12 changes (``mobile_coach._training_proposal_card``),
#: which is also ``MAX_BATCH_OPERATIONS``.
PROPOSAL_CARD_MAX_CHANGES = 12
_SLOT_NAME_MAX = 120
_SLOT_SETS_MAX = 50
_SLOT_REPS_MAX = 32


def proposal_card(row, plan):
    """``{"proposal_id", "changes": [...]}`` or ``None`` (no card).

    Read-only. ``before``/``after`` are the target day's slots in the bound
    plan's stored bytes and in the document the domain's own ``apply_command``
    (the call Confirm makes) produces from them, so nothing is guessed: replace
    and update carry both, add has ``before: None``, remove ``after: None``, a
    day move neither. ``None`` whenever that cannot be stated exactly: an undo,
    a plan that no longer matches the proposal's binding (stale), a no-op, a
    diff that is not exactly one slot, or any evaluation fault.

    V12-05 batch: one change per operation, in the order Confirm applies them,
    each diffed against the document the previous operations produced (the
    state that operation is validated against). An operation that changes
    nothing on its own is not shown; the progressive result must equal what
    Confirm writes, and any operation that cannot be stated exactly drops the
    WHOLE card (never a partial before/after of an atomic proposal).
    """
    command_type_name = getattr(row, "command_type", None)
    batch = command_type_name == BATCH_COMMAND_TYPE
    if (not batch and PROPOSAL_CARD_KINDS.get(command_type_name) is None) \
            or not binding_matches(row, plan):
        return None
    try:
        command = decode_command(command_type_name, row.command_payload)
        document, _program = parse_plan_document(plan.plan_data)
        operations = command.operations if batch else (command,)
        working, changes = document, []
        for operation in operations:
            kind = PROPOSAL_CARD_KINDS[COMMAND_TYPES[type(operation)]]
            after_document, changed = apply_command(working, operation, coach=True)
            if changed:
                changes.append(_card_change(
                    kind, operation, _program_of(working), _program_of(after_document)))
            working = after_document
        if not changes or len(changes) > PROPOSAL_CARD_MAX_CHANGES:
            return None
        if batch:
            confirmed, changed = apply_command(document, command, coach=True)
            if not changed or (serialize_plan_document(confirmed)
                               != serialize_plan_document(working)):
                return None
    except Exception:
        return None
    if any(change is None for change in changes):
        return None
    return {"proposal_id": row.public_id, "changes": changes}


def _card_change(kind, command, program_before, program_after):
    """One exact change, or ``None`` when it cannot be stated exactly."""
    if kind == "move_day":
        change = {"kind": kind, "day": command.day,
                  "target_day": command.target_day,
                  "before": None, "after": None}
    else:
        before, after = _one_slot_diff(
            _day_slots(program_before, command.day),
            _day_slots(program_after, command.day), kind)
        change = {"kind": kind, "day": command.day,
                  "before": before, "after": after}
    if not _day_token(change["day"]) or (
            kind == "move_day" and not _day_token(change["target_day"])):
        return None
    if kind != "move_day" and change["before"] is None and change["after"] is None:
        return None
    return change


def _day_token(value):
    return isinstance(value, str) and 0 < len(value) <= 32


def _day_slots(program, day_name):
    from app.services.plan_mutation.document import FIELD_DAY, FIELD_EXERCISES
    matches = [day for day in program if isinstance(day, dict)
               and day.get(FIELD_DAY) == day_name]
    if len(matches) != 1:
        raise ValueError("day")
    slots = matches[0].get(FIELD_EXERCISES) or []
    if not isinstance(slots, list):
        raise ValueError("slots")
    return slots


def _one_slot_diff(before, after, kind):
    """``(before_slot, after_slot)`` projected, or ``(None, None)`` when the
    two lists do not differ by exactly the one slot ``kind`` implies."""
    if kind in ("replace", "update_prescription"):
        if len(before) != len(after):
            return None, None
        changed = [i for i, (a, b) in enumerate(zip(before, after)) if a != b]
        if len(changed) != 1:
            return None, None
        i = changed[0]
        return _slot(before[i]), _slot(after[i])
    longer, shorter = (before, after) if kind == "remove" else (after, before)
    if len(longer) != len(shorter) + 1:
        return None, None
    i = next((i for i, (a, b) in enumerate(zip(longer, shorter)) if a != b),
             len(shorter))
    if longer[:i] + longer[i + 1:] != shorter:
        return None, None
    slot = _slot(longer[i])
    return (slot, None) if kind == "remove" else (None, slot)


def _slot(entry):
    """``{"exercise", "exercise_id", "sets", "reps"}``; the catalog's
    canonical name when the stored ID resolves (the name the native plan read
    shows), else the stored name. Unusable name -> ``ValueError``."""
    from app.services.exercise_catalog import resolve_exercise
    from app.services.plan_mutation.document import (
        FIELD_EXERCISE_ID, FIELD_NAME, FIELD_REPS, FIELD_SETS)
    if not isinstance(entry, dict):
        raise ValueError("slot")
    exercise_id = entry.get(FIELD_EXERCISE_ID)
    exercise_id = exercise_id if isinstance(exercise_id, str) and exercise_id else None
    name = entry.get(FIELD_NAME)
    if exercise_id is not None:
        try:
            name = resolve_exercise(exercise_id=exercise_id).canonical_name
        except Exception:
            pass
    if not isinstance(name, str) or not name.strip() or len(name) > _SLOT_NAME_MAX:
        raise ValueError("slot name")
    sets = entry.get(FIELD_SETS)
    if isinstance(sets, bool) or not isinstance(sets, int) or not 1 <= sets <= _SLOT_SETS_MAX:
        sets = None
    reps = entry.get(FIELD_REPS)
    if not isinstance(reps, str) or not reps.strip() or len(reps) > _SLOT_REPS_MAX:
        reps = None
    return {"exercise": name.strip(), "exercise_id": exercise_id,
            "sets": sets, "reps": reps}
