"""V12-10 generation wiring for a fixed workout split (``bolunme``).

``split_preference`` is the pure contract (roles, allowed/required work,
validation). This module binds it to the generator's real inputs:

* ``split_choices``: the request's closed exercise choice set narrowed to IDs
  some role of THIS split allows (catalog ``primary_region`` + ``movement``),
  so the prompt never offers, and canonicalization never accepts, an exercise
  no day of the split can hold. ``otomatik`` returns the set unchanged.
* ``infeasible_roles``: roles the (narrowed) choice set can never satisfy
  (e.g. a regional arms day with home equipment). The capability check refuses
  those requests before any provider call or allowance hold.
* ``prompt_block``: the deterministic per-day role list plus each choice's
  role tags. Empty for ``otomatik`` (pre-V1.2 prompt byte-identical).
* ``validate_generated_plan_split``: after exercise canonicalization, the
  plan's strength days (``tip == "antrenman"`` in week order; G4 cardio
  sessions and cardio days excluded) must follow the split, else the existing
  ``SemanticInvalidError`` (public code unchanged).

``otomatik`` (the default and every pre-V1.2 request) never reaches any
constraint here.
"""
from __future__ import annotations

import copy

from app.services.exercise_catalog import CARDIO_MOVEMENT, load_exercise_catalog
from app.services.training_generation import split_preference
from app.services.training_generation.exercise_choices import CompatibleExerciseChoices
from app.services.training_generation.output_errors import SemanticInvalidError
from app.services.training_generation.plan_schema import MIN_TRAINING_EXERCISES
from app.services.training_generation.preference_contract import canonical_style

STRENGTH_TIP = "antrenman"


def catalog_identity(exercise_id):
    """``(primary_region, movement)`` of an active catalog ID, else ``None``."""
    definition = load_exercise_catalog().by_id.get(exercise_id)
    if definition is None or not definition.active:
        return None
    return definition.primary_region, definition.movement


def _split(preferences):
    return getattr(preferences, "bolunme", split_preference.DEFAULT_SPLIT)


def roles_for(preferences):
    """Per-strength-day roles for this request, or ``None`` (otomatik)."""
    return split_preference.day_roles(_split(preferences), preferences.gun_sayisi)


def _allowed_by_any(roles, identity):
    if identity is None:
        return False
    region, movement = identity
    return any(split_preference.role_allows(role, region, movement) for role in roles)


def split_choices(exercise_choices: CompatibleExerciseChoices, preferences):
    """The closed choice set narrowed to this split (unchanged for otomatik)."""
    roles = roles_for(preferences)
    if roles is None:
        return exercise_choices
    kept = tuple(choice for choice in exercise_choices.choices
                 if _allowed_by_any(set(roles), catalog_identity(choice.exercise_id)))
    return CompatibleExerciseChoices(
        context=exercise_choices.context,
        catalog_version=exercise_choices.catalog_version,
        choices=kept,
    )


def infeasible_roles(exercise_choices: CompatibleExerciseChoices, preferences):
    """Roles of this split no choice set could ever satisfy (sorted, may be empty)."""
    roles = roles_for(preferences)
    if roles is None:
        return ()
    identities = [identity for identity in (
        catalog_identity(choice.exercise_id) for choice in exercise_choices.choices)
        if identity is not None]
    missing = set()
    for role in set(roles):
        allowed = [(r, m) for r, m in identities if split_preference.role_allows(role, r, m)]
        if not split_preference.role_satisfied(role, allowed):
            missing.add(role)
    return tuple(sorted(missing))


def prompt_block(exercise_choices: CompatibleExerciseChoices, preferences) -> str:
    """The split directive and per-choice role tags ('' for otomatik)."""
    roles = roles_for(preferences)
    if roles is None:
        return ""
    directive = split_preference.prompt_directive(_split(preferences), preferences.gun_sayisi)
    ordered = list(dict.fromkeys(roles))
    tags = []
    for choice in exercise_choices.choices:
        identity = catalog_identity(choice.exercise_id)
        if identity is None:
            continue
        region, movement = identity
        if movement == CARDIO_MOVEMENT:
            # Never "every day": placement refuses cardio in a strength list.
            label = "yalnız kardiyo (antrenman gününün egzersizler listesine yazılmaz)"
        elif region in split_preference.NEUTRAL_REGIONS:
            label = "her gün (yardımcı)"
        else:
            fits = [role for role in ordered
                    if split_preference.role_allows(role, region, movement)]
            label = ", ".join(split_preference.ROLE_LABELS_TR[role] for role in fits)
        tags.append(f"- {choice.exercise_id}: {label}")
    habit = (" Alışkanlık etiketle çelişirse etiket geçerlidir (ör. deadlift ve "
             "Romanian deadlift Bacak gününe, dips ve close-grip bench Göğüs "
             "gününe aittir)." if _split(preferences) == split_preference.REGIONAL else "")
    return (
        "\nBÖLÜNME (bolunme)\n" + directive + "\n"
        "Her günün rolü için en az bir ana hareket şart; core/mobilite tek başına "
        "bir günün rolünü karşılamaz. Bir hareketi yalnız etiketinde o günün rolü "
        "yazan güne koy." + habit + " Hangi exercise_id hangi role uyar:\n"
        + "\n".join(tags) + "\n"
    )


def strength_days(plan):
    """Exercise IDs per strength day, in week order (strength list only)."""
    return [
        [exercise.get("exercise_id") for exercise in day.get("egzersizler", [])]
        for day in plan["program"] if day.get("tip") == STRENGTH_TIP
    ]


def drop_misplaced_exercises(plan, preferences):
    """Remove a few strength exercises that sit on the wrong day of the split.

    Returns ``(plan, dropped)``. The staging Regional misses (12-22) were one
    whole plan refused for a habit placement the tags forbid (e.g. a deadlift
    on back day). A day is corrected only when it stays clearly its role:
    fewer than half of its strength exercises are misplaced, every one is a
    known catalog ID, what is left still satisfies the role and still meets the
    style's minimum exercise count. Nothing is added or moved, so no other
    rule (equipment, youth, injury) can be weakened; any other day is left as
    it is and ``validate_generated_plan_split`` refuses it exactly as before.
    ``otomatik`` and an unsupported day count are returned unchanged.
    """
    split = _split(preferences)
    if split == split_preference.AUTO:
        return plan, 0
    days = [day for day in plan["program"] if day.get("tip") == STRENGTH_TIP]
    roles = split_preference.day_roles(split, len(days))
    if roles is None:
        return plan, 0
    minimum = max(1, MIN_TRAINING_EXERCISES.get(
        canonical_style(preferences.antrenman_tarzi), 1))
    corrections = {}
    for position, (role, day) in enumerate(zip(roles, days)):
        exercises = day.get("egzersizler", [])
        identities = [catalog_identity(e.get("exercise_id")) for e in exercises]
        if not exercises or any(identity is None for identity in identities):
            continue
        keep = [index for index, (region, movement) in enumerate(identities)
                if split_preference.role_allows(role, region, movement)]
        removed = len(exercises) - len(keep)
        if (not removed or removed * 2 >= len(exercises) or len(keep) < minimum
                or not split_preference.role_satisfied(
                    role, [identities[index] for index in keep])):
            continue
        corrections[position] = keep
    if not corrections:
        return plan, 0
    corrected = copy.deepcopy(plan)
    strength = [day for day in corrected["program"] if day.get("tip") == STRENGTH_TIP]
    dropped = 0
    for position, keep in corrections.items():
        exercises = strength[position]["egzersizler"]
        dropped += len(exercises) - len(keep)
        strength[position]["egzersizler"] = [exercises[index] for index in keep]
    return corrected, dropped


def validate_generated_plan_split(plan, preferences) -> None:
    """Raise ``SemanticInvalidError`` unless the canonical plan follows the split.

    The error carries ``split_diagnostics``: closed contract/catalog values
    only (reason, day index, role, offending region/movement), safe to log.
    """
    split = _split(preferences)
    if split == split_preference.AUTO:
        return
    try:
        split_preference.validate_split(strength_days(plan), split, catalog_identity)
    except split_preference.SplitViolation as violation:
        error = SemanticInvalidError(
            f"bölünme uyumsuz: {violation.reason} (gün {violation.day_index})")
        error.split_diagnostics = {
            "reason": violation.reason,
            "day": "-" if violation.day_index is None else violation.day_index,
            "role": violation.role or "-",
            "region": violation.region or "-",
            "movement": violation.movement or "-",
        }
        raise error from None


def persisted_split(preferences):
    """The column value for a plan generated with ``preferences`` (None = otomatik)."""
    split = _split(preferences)
    return None if split == split_preference.AUTO else split
