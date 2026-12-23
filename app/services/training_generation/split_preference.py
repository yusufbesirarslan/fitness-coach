"""V12-10 workout split preference: the shared, pure contract.

One preference token (``bolunme``) chooses how strength days are organized.
``otomatik`` (the default, and every pre-V1.2 request) leaves the choice to
generation exactly as before. Every other value fixes a deterministic
per-day ROLE pattern for the requested training-day count, and a generated
plan is valid for that split only when every strength exercise on a day is
allowed by that day's role AND the day positively contains that role's work
(``validate_split``; neutral core/mobility never satisfies a role). Training-day count, cardio,
rest, equipment and injury constraints keep their own authorities; this
module adds a constraint, it never relaxes one.

Pure: no Flask, no DB, no provider. The catalog lookup is passed in.
"""
from __future__ import annotations

from types import MappingProxyType

AUTO = "otomatik"
FULL_BODY = "tum_vucut"
PUSH_PULL = "itis_cekis"
PUSH_PULL_LEGS = "itis_cekis_bacak"
UPPER_LOWER = "ust_alt"
REGIONAL = "bolgesel"

SPLIT_VALUES = frozenset({AUTO, FULL_BODY, PUSH_PULL, PUSH_PULL_LEGS, UPPER_LOWER, REGIONAL})
DEFAULT_SPLIT = AUTO
#: What the opted-in preference contract ADVERTISES: Full Body, Push/Pull,
#: Push/Pull/Legs, Upper/Lower and Regional (V12 founder kickoff + founder
#: decision 2026-12-22 "Upper/Lower must ship in 1.2.0"). ``otomatik`` is
#: listed because it is the default an omitted field already means. Every
#: accepted value is now advertised (SPLIT_VALUES == PUBLISHED_SPLITS).
PUBLISHED_SPLITS = frozenset({AUTO, FULL_BODY, PUSH_PULL, PUSH_PULL_LEGS, UPPER_LOWER, REGIONAL})

#: Training-day counts each split can express faithfully (DAY_COUNTS is 3..6).
#: Anything else is ``SPLIT_DAY_COUNT_UNSUPPORTED``, never a silent rotation.
SPLIT_DAY_COUNTS = MappingProxyType({
    AUTO: frozenset({3, 4, 5, 6}),
    FULL_BODY: frozenset({3, 4, 5}),
    PUSH_PULL: frozenset({4, 6}),
    PUSH_PULL_LEGS: frozenset({3, 6}),
    UPPER_LOWER: frozenset({4, 6}),
    REGIONAL: frozenset({4, 5, 6}),
})

# Day roles. Two-way push/pull days carry the legs too (quads/hips on push,
# hinge on pull), which is what distinguishes them from PPL push/pull.
ROLE_FULL = "full_body"
ROLE_PUSH = "push"
ROLE_PULL = "pull"
ROLE_PUSH_LEGS = "push_with_legs"
ROLE_PULL_LEGS = "pull_with_legs"
ROLE_LEGS = "legs"
ROLE_UPPER = "upper"
ROLE_LOWER = "lower"
ROLE_CHEST = "chest"
ROLE_BACK = "back"
ROLE_SHOULDERS = "shoulders"
ROLE_ARMS = "arms"
ROLE_SHOULDERS_ARMS = "shoulders_arms"

_PATTERNS = {
    FULL_BODY: (ROLE_FULL,),
    PUSH_PULL: (ROLE_PUSH_LEGS, ROLE_PULL_LEGS),
    PUSH_PULL_LEGS: (ROLE_PUSH, ROLE_PULL, ROLE_LEGS),
    UPPER_LOWER: (ROLE_UPPER, ROLE_LOWER),
}
_REGIONAL_PATTERNS = {
    4: (ROLE_CHEST, ROLE_BACK, ROLE_LEGS, ROLE_SHOULDERS_ARMS),
    5: (ROLE_CHEST, ROLE_BACK, ROLE_LEGS, ROLE_SHOULDERS, ROLE_ARMS),
    6: (ROLE_CHEST, ROLE_BACK, ROLE_LEGS, ROLE_SHOULDERS, ROLE_ARMS, ROLE_LEGS),
}

#: Prompt labels (TR, the generation prompt language for labels).
ROLE_LABELS_TR = MappingProxyType({
    ROLE_FULL: "Tüm vücut", ROLE_PUSH: "İtiş (göğüs, omuz, arka kol)",
    ROLE_PULL: "Çekiş (sırt, arka omuz, ön kol)", ROLE_LEGS: "Bacak",
    ROLE_PUSH_LEGS: "İtiş + bacak önü (göğüs, omuz, arka kol, squat/lunge)",
    ROLE_PULL_LEGS: "Çekiş + bacak arkası (sırt, ön kol, hinge)",
    ROLE_UPPER: "Üst vücut", ROLE_LOWER: "Alt vücut", ROLE_CHEST: "Göğüs (+ arka kol)",
    ROLE_BACK: "Sırt (+ ön kol, arka omuz)", ROLE_SHOULDERS: "Omuz",
    ROLE_ARMS: "Kol", ROLE_SHOULDERS_ARMS: "Omuz + kol",
})

_PUSH_MOVES = frozenset({"horizontal_push", "vertical_push", "dip"})
_PULL_MOVES = frozenset({"horizontal_pull", "vertical_pull", "curl"})
_KNEE_MOVES = frozenset({"squat", "lunge", "hip_abduction", "hip_adduction"})
_UPPER = frozenset({"chest", "back", "shoulders", "arms"})
_LOWER = frozenset({"lower_body", "calves"})
#: Allowed on any strength day (accessory work); never decides a split.
NEUTRAL_REGIONS = frozenset({"core", "mobility", "cardio"})


def supports(split: str, day_count: int) -> bool:
    """``otomatik`` adds no constraint at all (pre-V1.2 behaviour, any count)."""
    if split == AUTO:
        return True
    return day_count in SPLIT_DAY_COUNTS.get(split, frozenset())


def day_roles(split: str, day_count: int) -> tuple[str, ...] | None:
    """Ordered role per strength day, or ``None`` for ``otomatik``/unsupported."""
    if split == AUTO or not supports(split, day_count):
        return None
    if split == REGIONAL:
        return _REGIONAL_PATTERNS[day_count]
    pattern = _PATTERNS[split]
    return tuple(pattern[i % len(pattern)] for i in range(day_count))


def role_allows(role: str, region: str, movement: str) -> bool:
    """Whether an exercise of ``region``/``movement`` belongs on a ``role`` day."""
    if region in NEUTRAL_REGIONS:
        return True
    push = movement in _PUSH_MOVES
    pull = movement in _PULL_MOVES
    if role == ROLE_FULL:
        return True
    if region == "full_body":
        return False  # whole-body lifts only on full-body days
    if role == ROLE_UPPER:
        return region in _UPPER
    if role in (ROLE_LOWER, ROLE_LEGS):
        return region in _LOWER
    if role == ROLE_PUSH:
        return region == "chest" or (region in {"shoulders", "arms"} and push)
    if role == ROLE_PULL:
        return region == "back" or (region in {"shoulders", "arms"} and pull)
    if role == ROLE_PUSH_LEGS:
        return (role_allows(ROLE_PUSH, region, movement) or region == "calves"
                or (region == "lower_body" and movement in _KNEE_MOVES))
    if role == ROLE_PULL_LEGS:
        return (role_allows(ROLE_PULL, region, movement) or region == "calves"
                or (region == "lower_body" and movement == "hinge"))
    if role == ROLE_CHEST:
        return region == "chest" or (region == "arms" and push)
    if role == ROLE_BACK:
        return region == "back" or (region in {"arms", "shoulders"} and pull)
    if role == ROLE_SHOULDERS:
        return region == "shoulders"
    if role == ROLE_ARMS:
        return region == "arms"
    if role == ROLE_SHOULDERS_ARMS:
        return region in {"shoulders", "arms"}
    return False


#: Movements that never count as evidence for a role (a lower-body mobility
#: drill is not a leg day), whatever their region.
_NON_EVIDENCE_MOVES = frozenset({"mobility", "cardio"})


def _is_push(region, movement):
    return region == "chest" or (region in {"shoulders", "arms"} and movement in _PUSH_MOVES)


def _is_pull(region, movement):
    return region == "back" or (region in {"shoulders", "arms"} and movement in _PULL_MOVES)


#: PR #603 review P3: what a day must positively CONTAIN for its role. Every
#: requirement needs at least one non-neutral exercise; neutral work (core,
#: mobility, cardio) may accompany a role but never satisfies one. A combined
#: role needs each of its parts. ``ROLE_FULL`` keeps its own rule below.
_ROLE_EVIDENCE = MappingProxyType({
    ROLE_PUSH: (_is_push,),
    ROLE_PULL: (_is_pull,),
    ROLE_PUSH_LEGS: (_is_push, lambda r, m: r == "lower_body" and m in _KNEE_MOVES),
    ROLE_PULL_LEGS: (_is_pull, lambda r, m: r == "lower_body" and m == "hinge"),
    ROLE_LEGS: (lambda r, m: r == "lower_body",),
    ROLE_LOWER: (lambda r, m: r == "lower_body",),
    ROLE_UPPER: (lambda r, m: r in _UPPER,),
    ROLE_CHEST: (lambda r, m: r == "chest",),
    ROLE_BACK: (lambda r, m: r == "back",),
    ROLE_SHOULDERS: (lambda r, m: r == "shoulders",),
    ROLE_ARMS: (lambda r, m: r == "arms",),
    ROLE_SHOULDERS_ARMS: (lambda r, m: r == "shoulders", lambda r, m: r == "arms"),
})


def role_satisfied(role: str, identities) -> bool:
    """Whether ``identities`` (``(region, movement)`` pairs) positively evidence ``role``."""
    evidence = [(r, m) for r, m in identities
                if r not in NEUTRAL_REGIONS and m not in _NON_EVIDENCE_MOVES]
    if role == ROLE_FULL:
        # PR #603 re-review P3-2: calves are lower-body accessory work, not the
        # lower half of a full-body day (chest + calf raise is not full body).
        regions = {r for r, _m in evidence}
        return "full_body" in regions or bool(regions & _UPPER and "lower_body" in regions)
    requirements = _ROLE_EVIDENCE.get(role)
    if not requirements:
        return False
    return all(any(test(r, m) for r, m in evidence) for test in requirements)


class SplitViolation(ValueError):
    """A generated plan does not follow the selected split (closed reasons)."""

    def __init__(self, reason: str, day_index: int | None = None, *,
                 role: str | None = None, region: str | None = None,
                 movement: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.day_index = day_index
        # Closed catalog/contract values only (never plan text): the day's role
        # and, for a mismatch, the offending exercise's region and movement.
        self.role = role
        self.region = region
        self.movement = movement


def validate_split(strength_days, split: str, lookup) -> None:
    """Raise ``SplitViolation`` unless ``strength_days`` follow ``split``.

    ``strength_days``: the plan's strength days in week order, each a list of
    exercise IDs (the strength list only; G4 cardio sessions are separate).
    ``lookup(exercise_id) -> (region, movement) | None``; an unknown ID is a
    violation, never a pass. ``otomatik`` accepts any organization.
    """
    if split == AUTO:
        return
    roles = day_roles(split, len(strength_days))
    if roles is None:
        raise SplitViolation("SPLIT_DAY_COUNT_UNSUPPORTED")
    for index, (role, exercise_ids) in enumerate(zip(roles, strength_days)):
        identities = []
        for exercise_id in exercise_ids:
            identity = lookup(exercise_id)
            if identity is None:
                raise SplitViolation("SPLIT_EXERCISE_UNKNOWN", index, role=role)
            region, movement = identity
            if not role_allows(role, region, movement):
                raise SplitViolation("SPLIT_ROLE_MISMATCH", index, role=role,
                                     region=region, movement=movement)
            identities.append((region, movement))
        if not role_satisfied(role, identities):
            # A day of only neutral work (e.g. core) never stands in for its role.
            raise SplitViolation("SPLIT_FULL_BODY_INCOMPLETE" if role == ROLE_FULL
                                 else "SPLIT_ROLE_UNSATISFIED", index, role=role)


def prompt_directive(split: str, day_count: int) -> str:
    """The generation constraint text for a fixed split ('' for otomatik)."""
    roles = day_roles(split, day_count)
    if roles is None:
        return ""
    lines = [f"{n}. antrenman günü: {ROLE_LABELS_TR[role]}" for n, role in enumerate(roles, 1)]
    return ("Bölünme zorunlu (bolunme=" + split + "). Kuvvet günlerini hafta sırasıyla "
            "aşağıdaki rollere göre kur; her kuvvet hareketi o günün rolüne uymalı "
            "(core ve mobilite her gün eklenebilir):\n" + "\n".join(lines))
