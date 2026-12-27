"""Typed training-generation output failures.

Preference-contract errors (PR2) are not generation-output errors: they happen
before any provider call. These types are raised only after a supported request
has been sent to a provider, or when a client tries to persist a plan.
"""
from __future__ import annotations

from app.services.training_generation.preference_contract import (
    CODE_GENERATION_EXERCISE_AMBIGUOUS,
    CODE_GENERATION_EXERCISE_IDENTITY_INVALID,
    CODE_GENERATION_EXERCISE_INCOMPATIBLE,
    CODE_GENERATION_EXERCISE_UNRESOLVED,
    CODE_GENERATION_PARSE_FAILED,
    CODE_GENERATION_SCHEMA_INVALID,
    CODE_GENERATION_SEMANTICALLY_INVALID,
    CODE_GENERATION_TRUNCATED,
    CODE_GENERATION_UNAVAILABLE,
    CODE_SAVE_CONTEXT_INVALID,
    CODE_SAVE_EXERCISE_INVALID,
    CODE_SAVE_INVALID,
    I18N_GENERATION_EXERCISE_AMBIGUOUS,
    I18N_GENERATION_EXERCISE_IDENTITY_INVALID,
    I18N_GENERATION_EXERCISE_INCOMPATIBLE,
    I18N_GENERATION_EXERCISE_UNRESOLVED,
    I18N_GENERATION_PARSE_FAILED,
    I18N_GENERATION_SCHEMA_INVALID,
    I18N_GENERATION_SEMANTICALLY_INVALID,
    I18N_GENERATION_TRUNCATED,
    I18N_GENERATION_UNAVAILABLE,
    I18N_SAVE_CONTEXT_INVALID,
    I18N_SAVE_EXERCISE_INVALID,
    I18N_SAVE_INVALID,
)


class GenerationOutputError(ValueError):
    """Untrusted provider/client plan data that AxisAI will not accept."""

    public_code = CODE_GENERATION_UNAVAILABLE
    i18n_key = I18N_GENERATION_UNAVAILABLE
    http_status = 500
    retryable = True
    repairable = False

    def to_body(self, translate) -> dict:
        return {
            "error": translate(self.i18n_key),
            "code": self.public_code,
            "retryable": self.retryable,
        }


class ParseFailedError(GenerationOutputError):
    public_code = CODE_GENERATION_PARSE_FAILED
    i18n_key = I18N_GENERATION_PARSE_FAILED
    repairable = True


class TruncatedError(GenerationOutputError):
    public_code = CODE_GENERATION_TRUNCATED
    i18n_key = I18N_GENERATION_TRUNCATED
    repairable = True


class PlanValidationError(GenerationOutputError):
    """Validated JSON that is not an acceptable plan. Not parse-repairable."""

    public_code = CODE_GENERATION_SCHEMA_INVALID
    i18n_key = I18N_GENERATION_SCHEMA_INVALID
    repairable = False


class SchemaInvalidError(PlanValidationError):
    """Structurally invalid JSON object. Not eligible for parse repair."""


class SemanticInvalidError(PlanValidationError):
    """Structurally valid object that violates the accepted generation command."""

    public_code = CODE_GENERATION_SEMANTICALLY_INVALID
    i18n_key = I18N_GENERATION_SEMANTICALLY_INVALID


class WeekAllocationInvalidError(SemanticInvalidError):
    """A week with requested cardio whose day/session counts miss the command.

    Same public code as its parent. The only semantic miss that earns the one
    bounded repair turn: the accepted counts are exact, server-stated numbers,
    so the correction is as closed as a formatting fix. ``counts`` holds
    server-counted integers only, safe to log.
    """

    def __init__(self, message, counts):
        super().__init__(message)
        self.counts = counts


class GenerationExerciseUnresolvedError(GenerationOutputError):
    """A generated exercise reference does not match any active catalog entry.

    Sprint 11 PR4 Task 3: raised by exercise_resolution.canonicalize_plan_exercises
    after PR3 has already accepted the plan's shape. Not parse-repairable —
    the provider produced a well-formed plan outside the constrained catalog
    vocabulary, which is a closed authority failure, not a malformed response.
    """

    public_code = CODE_GENERATION_EXERCISE_UNRESOLVED
    i18n_key = I18N_GENERATION_EXERCISE_UNRESOLVED
    repairable = False
    # ``inactive_id`` is the only one generation can still reach (PR B): a
    # provider that copies a real but retired catalog ID. The name categories
    # remain for the save boundary, which still accepts legacy name-only plans.
    _RESOLUTION_CATEGORIES = frozenset({
        "unresolved_name", "inactive_match", "inactive_id", "resolution_error",
    })

    def __init__(self, message, *, resolution_category="unresolved_name"):
        super().__init__(message)
        # Internal, fixed vocabulary for diagnostics; never the provider name.
        if resolution_category not in self._RESOLUTION_CATEGORIES:
            raise ValueError("invalid resolution category")
        self.resolution_category = resolution_category


class GenerationExerciseAmbiguousError(GenerationOutputError):
    """A generated exercise name matches more than one catalog entry.

    Unreachable against the real catalog (which rejects normalized-name
    collisions at load time) but kept as its own closed category for any
    catalog asset and for direct unit coverage of the mapping.
    """

    public_code = CODE_GENERATION_EXERCISE_AMBIGUOUS
    i18n_key = I18N_GENERATION_EXERCISE_AMBIGUOUS
    repairable = False


class GenerationExerciseIdentityInvalidError(GenerationOutputError):
    """A generated exercise reference is not usable as catalog identity.

    PR B: the provider chooses an ``exercise_id`` from the request's closed
    compatible-choice set. An ID that is not ID-shaped (``malformed_id``) or
    names no catalog entry (``unknown_id``) is refused here — never resolved
    by name, never substituted. ``identity_invalid`` is the save boundary's
    and the legacy name path's undifferentiated case.
    """

    public_code = CODE_GENERATION_EXERCISE_IDENTITY_INVALID
    i18n_key = I18N_GENERATION_EXERCISE_IDENTITY_INVALID
    repairable = False
    _RESOLUTION_CATEGORIES = frozenset({
        "identity_invalid", "malformed_id", "unknown_id",
    })

    def __init__(self, message, *, resolution_category="identity_invalid"):
        super().__init__(message)
        # Fixed vocabulary only; never the provider-supplied ID itself.
        if resolution_category not in self._RESOLUTION_CATEGORIES:
            raise ValueError("invalid resolution category")
        self.resolution_category = resolution_category


class GenerationExerciseIncompatibleError(GenerationOutputError):
    """A generated exercise resolves, but not to a place the context allows.

    Three ways to earn this: a generated ID outside the request's closed
    compatible-choice set (``outside_choice_set``), an entry whose equipment
    is outside the accepted equipment context (``equipment``), or a cardio
    movement placed on a day whose ``tip`` is not ``kardiyo``
    (``cardio_placement``, see ``exercise_resolution.check_placement``). All
    are the same answer to the caller on purpose; the category is internal.
    """

    public_code = CODE_GENERATION_EXERCISE_INCOMPATIBLE
    i18n_key = I18N_GENERATION_EXERCISE_INCOMPATIBLE
    repairable = False
    _RESOLUTION_CATEGORIES = frozenset({
        "outside_choice_set", "equipment", "cardio_placement",
    })

    def __init__(self, message, *, resolution_category="equipment"):
        super().__init__(message)
        if resolution_category not in self._RESOLUTION_CATEGORIES:
            raise ValueError("invalid resolution category")
        self.resolution_category = resolution_category


class GenerationUnavailableError(GenerationOutputError):
    public_code = CODE_GENERATION_UNAVAILABLE
    i18n_key = I18N_GENERATION_UNAVAILABLE
    repairable = False


class SaveInvalidError(GenerationOutputError):
    """Client persistence payload failed canonical validation."""

    public_code = CODE_SAVE_INVALID
    i18n_key = I18N_SAVE_INVALID
    http_status = 422
    retryable = False
    repairable = False


class SaveContextInvalidError(GenerationOutputError):
    """The signed exercise context a save relies on could not be trusted.

    Sprint 11 PR4 Task 4. The equipment context is server-owned truth carried
    from generation in a signed token; if it cannot be verified for THIS user,
    there is no context to validate the plan against and the save is refused
    before anything is read from the plan. Distinct from SaveExerciseInvalid:
    the honest recovery is "generate the plan again", not "edit the plan".
    Never retryable: replaying the same unverifiable token cannot succeed.
    """

    public_code = CODE_SAVE_CONTEXT_INVALID
    i18n_key = I18N_SAVE_CONTEXT_INVALID
    http_status = 422
    retryable = False
    repairable = False


class SaveExerciseInvalidError(GenerationOutputError):
    """A plan being saved names an exercise the catalog will not authorize.

    Deliberately ONE code for unknown, ambiguous, inactive, fake-ID and
    equipment-incompatible alike: telling a client which of those it hit
    turns the save endpoint into a catalog oracle it was never given.
    """

    public_code = CODE_SAVE_EXERCISE_INVALID
    i18n_key = I18N_SAVE_EXERCISE_INVALID
    http_status = 422
    retryable = False
    repairable = False
