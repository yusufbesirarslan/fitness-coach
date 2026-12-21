"""V12-05: several explicit Training Plan changes as ONE Coach proposal.

No new mutation language: the batch is one typed list per existing
single-change tool, and every item is parsed by that tool's own parser
(``parser.build_command``: closed fields, types, no splatting). On top of the
single-change rules, a batch item must be COMPLETE and EXACT, because nothing
in a batch is grounded from conversation state and no clarification is stored:
an explicit canonical weekday, an exact catalog destination (never a
suggestion), and both sets and reps for an addition. Any refusal refuses the
whole batch. The domain then validates the full list against one working copy
and applies it atomically after the user's explicit confirmation.

Application order is fixed (``BATCH_ORDER``), never chosen by the model:
moves first (later items name the post-move days), then replacements,
prescription updates, additions and removals (an addition lands before a
removal, so a day never has to pass through empty).
"""
from dataclasses import replace

from app.services.plan_mutation import (
    MAX_BATCH_OPERATIONS,
    AddExerciseCommand,
    BatchPlanCommand,
    MoveTrainingDayCommand,
    ReplaceExerciseCommand,
)

from .exercise_grounding import KIND_RESOLVED, resolve_destination
from .parser import ToolArgumentError, build_command
from .prescriptions import validate_coach_prescription
from .schemas import (
    ADD_EXERCISE_TOOL,
    MOVE_DAY_TOOL,
    REMOVE_EXERCISE_TOOL,
    REPLACE_EXERCISE_TOOL,
    UPDATE_PRESCRIPTION_TOOL,
)
from .weekdays import canonicalize_weekday

#: ``(batch property, single-change tool)`` in application order.
BATCH_ORDER = (
    ("move_days", MOVE_DAY_TOOL),
    ("replace_exercises", REPLACE_EXERCISE_TOOL),
    ("update_prescriptions", UPDATE_PRESCRIPTION_TOOL),
    ("add_exercises", ADD_EXERCISE_TOOL),
    ("remove_exercises", REMOVE_EXERCISE_TOOL),
)
BATCH_FIELDS = tuple(field for field, _tool in BATCH_ORDER)


def _where(field, index):
    return f"{field}[{index}]: "


def _exact_destination(where, name):
    target = resolve_destination(name)
    if target.kind != KIND_RESOLVED or not target.canonical_name:
        # Never a suggestion or a fuzzy substitution inside a batch: the user
        # confirms exactly what is listed, so every name must be exact.
        raise ToolArgumentError(where + "egzersiz katalogda bulunamadı")
    return target.canonical_name


def _complete(where, command):
    day = canonicalize_weekday(command.day or "")
    if day is None:
        raise ToolArgumentError(where + "'day' geçerli bir gün olmalı")
    command = replace(command, day=day)
    if isinstance(command, MoveTrainingDayCommand):
        target = canonicalize_weekday(command.target_day or "")
        if target is None:
            raise ToolArgumentError(where + "'target_day' geçerli bir gün olmalı")
        return replace(command, target_day=target)
    if isinstance(command, ReplaceExerciseCommand):
        command = replace(command, replacement=_exact_destination(where, command.replacement))
    if isinstance(command, AddExerciseCommand):
        if command.sets is None or command.reps is None:
            raise ToolArgumentError(where + "eklemede set ve tekrar zorunlu")
        command = replace(command, exercise=_exact_destination(where, command.exercise))
    validate_coach_prescription(command)
    return command


def build_batch_command(arguments):
    """Return the typed ``BatchPlanCommand`` for the tool arguments, or raise."""
    if not isinstance(arguments, dict):
        raise ToolArgumentError("araç argümanları bir nesne olmalı")
    unexpected = sorted(set(arguments) - set(BATCH_FIELDS))
    if unexpected:
        raise ToolArgumentError("beklenmeyen alan: " + ", ".join(unexpected))
    operations = []
    for field, tool in BATCH_ORDER:
        items = arguments.get(field)
        if items is None:
            continue
        if not isinstance(items, list):
            raise ToolArgumentError(f"'{field}' bir liste olmalı")
        for index, item in enumerate(items):
            where = _where(field, index)
            try:
                command = build_command(tool, item)
            except ToolArgumentError as error:
                raise ToolArgumentError(where + str(error)) from None
            operations.append(_complete(where, command))
    if not 2 <= len(operations) <= MAX_BATCH_OPERATIONS:
        raise ToolArgumentError(
            f"toplam 2 ile {MAX_BATCH_OPERATIONS} arasında değişiklik gönder; "
            "tek değişiklik için tekil aracı kullan")
    return BatchPlanCommand(operations=tuple(operations))
