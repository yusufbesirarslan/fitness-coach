"""The typed mutation contract (brief §9).

Frozen value objects, one per supported operation. This *is* the contract: the
service accepts nothing else. There is deliberately no generic "patch this
field", no dict-of-changes, and no JSON Patch — an arbitrary mutation surface is
exactly what a future AI consumer must not be handed (brief §8).

Every command names its target explicitly. No command carries a ``user_id``:
ownership comes from the authenticated server context and is never accepted from
a caller or a model (brief §11).
"""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ReplaceExerciseCommand:
    """Replace one named exercise in one named day with one replacement.

    ``sets``/``reps`` are optional overrides. When omitted the replacement
    *inherits the replaced slot's prescription* — including fields this PR does
    not model — because swapping an exercise for an equivalent one should not
    silently reset its programming. The slot's position is preserved.
    """
    day: str
    exercise: str
    replacement: str
    sets: Optional[int] = None
    reps: Optional[str] = None
    position: Optional[int] = None
    # G4: which exercise list of the day. ``None``/"strength" is the day's
    # own list (every pre-G4 caller); "cardio" is the strength day's
    # separate cardio session (native editor, canonical plans only).
    session: Optional[str] = None


@dataclass(frozen=True)
class AddExerciseCommand:
    """Append one exercise to one named day with an explicit prescription.

    ``sets`` and ``reps`` are both required. The canonical defaults that exist in
    the repository (``set``→1, ``tekrar``→"8-12") belong to the *generator*
    filling gaps in LLM output; reusing them here would let a caller add an
    exercise without saying how it should be trained, and the invented numbers
    would be indistinguishable from prescribed ones (brief §9B).
    """
    day: str
    exercise: str
    sets: Optional[int] = None
    reps: Optional[str] = None
    # G4: which exercise list of the day. ``None``/"strength" is the day's
    # own list (every pre-G4 caller); "cardio" is the strength day's
    # separate cardio session (native editor, canonical plans only).
    session: Optional[str] = None


@dataclass(frozen=True)
class RemoveExerciseCommand:
    """Remove exactly one identified exercise from exactly one named day.

    ``match_sets``/``match_reps`` are optional TARGET SELECTORS, not a
    prescription: nothing is ever written from them. They narrow the slots the
    exercise identity already matched to the one whose stored ``set``/``tekrar``
    equal them exactly, which is what makes one of two historical duplicates
    ("Walking Lunge 4x15" next to "Walking Lunge 4x12") addressable at all.
    Without them a name matching twice stays ``AmbiguousExerciseTarget``; with
    them the result must still be exactly one slot. Native requests can instead identify a position
    within an exact, bound revision.
    """
    day: str
    exercise: str
    match_sets: Optional[int] = None
    match_reps: Optional[str] = None
    position: Optional[int] = None
    # G4: which exercise list of the day. ``None``/"strength" is the day's
    # own list (every pre-G4 caller); "cardio" is the strength day's
    # separate cardio session (native editor, canonical plans only).
    session: Optional[str] = None


@dataclass(frozen=True)
class UpdateExercisePrescriptionCommand:
    """Update the safe prescription fields of one exercise in one day.

    Scoped to ``sets`` and ``reps``: those are the only prescription fields with
    canonical persistence *and* canonical validation bounds today. ``dinlenme``
    (rest) and ``not`` are persisted but only length-bounded, and RIR/RPE do not
    exist in the plan shape at all — so neither is in PR1's contract (brief §9D).

    At least one field must be supplied; a command that changes nothing is
    refused rather than treated as a successful no-op, because an empty command
    signals a caller bug, not a satisfied desired state.
    """
    day: str
    exercise: str
    sets: Optional[int] = None
    reps: Optional[str] = None
    position: Optional[int] = None
    # G4: which exercise list of the day. ``None``/"strength" is the day's
    # own list (every pre-G4 caller); "cardio" is the strength day's
    # separate cardio session (native editor, canonical plans only).
    session: Optional[str] = None


@dataclass(frozen=True)
class MoveTrainingDayCommand:
    """Move a planned day's content to another weekday slot.

    Implemented because discovery confirmed both preconditions the brief sets for
    it (§9E): day identity is stable (``gun`` is a canonical Turkish weekday,
    validated unique across exactly seven days), and the plan schedule is fully
    separate from completed history (``WorkoutLog`` snapshots its own columns and
    derives nothing from ``plan_data``).

    The two slots exchange their *content*; each entry keeps its own ``gun``
    label, so the weekday calendar is never renamed or reordered and a completed
    workout's timestamps are untouched.
    """
    day: str
    target_day: str


@dataclass(frozen=True)
class MoveExerciseCommand:
    """Move one exercise occurrence to another position in the same list.

    NATIVE EDITOR ONLY (#627, founder 19 Dec: long-press drag reorder). The
    source is the revision-bound ``position`` plus its expected
    ``exercise``; ``to_position`` is the zero-based index the occurrence
    holds AFTER the move (remove, then insert). The list's membership never
    changes, so no catalog, equipment or placement rule can newly fail: the
    move only permutes the day's own list (or, with ``session="cardio"``,
    the strength day's separate cardio session). Never a Coach tool — it is
    deliberately outside ``PLAN_MUTATION_COMMANDS``, which the Coach parser
    must cover one-to-one.
    """
    day: str
    exercise: str
    position: int
    to_position: int
    session: Optional[str] = None


#: Every command type the boundary accepts. Anything else is an invalid
#: mutation — checked before a single row is read.
#: The single-operation commands a batch may carry (never another batch).
BATCHABLE_COMMANDS = (
    ReplaceExerciseCommand,
    AddExerciseCommand,
    RemoveExerciseCommand,
    UpdateExercisePrescriptionCommand,
    MoveTrainingDayCommand,
)
#: V12-05: the most operations one Coach proposal may carry.
MAX_BATCH_OPERATIONS = 12


@dataclass(frozen=True)
class BatchPlanCommand:
    """V12-05: several typed commands as ONE intent, applied atomically.

    The operations run in order against the progressively changed document;
    the first one that fails validation fails the whole batch, so nothing is
    written (one journal entry, one undo, one confirmation). Not a generic
    patch: every operation is one of the existing typed commands with its own
    validation. Never nested, never single (a single change is its own
    command), never longer than ``MAX_BATCH_OPERATIONS``, never positional
    (positions are bound native-editor reads only).
    """
    operations: tuple

    def __post_init__(self):
        from .errors import InvalidMutation
        operations = self.operations
        if not isinstance(operations, tuple) or not 2 <= len(operations) <= MAX_BATCH_OPERATIONS:
            raise InvalidMutation(
                f"a batch carries 2..{MAX_BATCH_OPERATIONS} operations")
        if not all(isinstance(op, BATCHABLE_COMMANDS) for op in operations):
            raise InvalidMutation("a batch carries only single typed commands")
        if any(getattr(op, "position", None) is not None for op in operations):
            raise InvalidMutation("a batch never addresses exercise positions")


PLAN_MUTATION_COMMANDS = BATCHABLE_COMMANDS + (BatchPlanCommand,)


#: Commands only a bound native editor revision may carry (#627). Kept apart
#: so the Coach's typed-command surface stays exactly what it was.
NATIVE_EDITOR_COMMANDS = (MoveExerciseCommand,)
