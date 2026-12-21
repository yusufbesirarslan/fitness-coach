"""Deterministic, provider-independent generation capability matrix.

A parsed preference object is:

- supported — the 7-day schema can faithfully represent the request
- unsupported — recognized preferences AxisAI cannot currently combine
- conflicting — internally contradictory (e.g. more allocated days than 7)

Invalid input is rejected by the preference contract before this module runs.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.services.training_generation import split_preference
from app.services.training_generation.models import TrainingPreferences
from app.services.training_generation.preference_contract import (
    CARDIO_DAYS,
    CARDIO_TYPES,
    DAY_COUNTS,
    EQUIPMENT_VALUES,
    PreferenceContractError,
    STYLE_RULE_KEYS,
    canonical_style,
)


STATUS_SUPPORTED = "supported"
STATUS_UNSUPPORTED = "unsupported"
STATUS_CONFLICTING = "conflicting"

# Styles the current 7-day {gun, tip, egzersizler} schema can actually express.
# CrossFit WODs / mixed-modality structure are not first-class fields.
SUPPORTED_EQUIPMENT_BY_STYLE = {
    "general_fitness": frozenset({"spor_salonu", "ev", "minimal"}),
    "bodybuilding": frozenset({"spor_salonu", "ev", "minimal"}),
    "powerlifting": frozenset({"spor_salonu"}),
    "calisthenics": frozenset({"spor_salonu", "ev", "minimal"}),
    "functional": frozenset({"spor_salonu", "ev", "minimal"}),
    "crossfit": frozenset(),
}


def public_capability_constraints(*, sessions: bool = False) -> list[dict]:
    """Return an ordered, field-only projection of the canonical matrix.

    ``sessions`` (G4) is the client's opt-in to cardio sessions on strength
    days. Only then is strength + cardio > 7 representable, so only then is
    the seven-day allocation constraint absent. The legacy projection is
    byte-identical.
    """
    active_cardio = sorted(CARDIO_TYPES - {"yok"})
    weekly_overflow = []
    for training_days in sorted(DAY_COUNTS):
        invalid_cardio_days = sorted(
            days for days in CARDIO_DAYS if training_days + days > 7
        )
        if invalid_cardio_days:
            weekly_overflow.append({
                "gun_sayisi": [training_days],
                "kardiyo_tipi": active_cardio,
                "kardiyo_gun": invalid_cardio_days,
            })
    def styles(rule):
        return sorted(
            token for token, target in STYLE_RULE_KEYS.items() if target == rule
        )
    constraints = [
        {
            "status": STATUS_UNSUPPORTED,
            "reason": "CROSSFIT_SCHEMA_UNSUPPORTED",
            "when_any": [{"antrenman_tarzi": styles("crossfit")}],
        },
        {
            "status": STATUS_UNSUPPORTED,
            "reason": "POWERLIFTING_REQUIRES_GYM_EQUIPMENT",
            "when_any": [{
                "antrenman_tarzi": styles("powerlifting"),
                "ekipman": sorted(
                    EQUIPMENT_VALUES
                    - SUPPORTED_EQUIPMENT_BY_STYLE["powerlifting"]
                ),
            }],
        },
        {
            "status": STATUS_CONFLICTING,
            "reason": "CARDIO_DAYS_WITHOUT_TYPE",
            "when_any": [{
                "kardiyo_tipi": ["yok"],
                "kardiyo_gun": sorted(CARDIO_DAYS - {0}),
            }],
        },
        {
            "status": STATUS_CONFLICTING,
            "reason": "WEEK_ALLOCATION_EXCEEDS_SEVEN_DAYS",
            "when_any": weekly_overflow,
        },
    ]
    if sessions:
        constraints.pop()
    return constraints


@dataclass(frozen=True)
class CapabilityResult:
    status: str
    reason: str

    @property
    def ok(self) -> bool:
        return self.status == STATUS_SUPPORTED


def evaluate_capability(
    preferences: TrainingPreferences, *, sessions: bool = False,
) -> CapabilityResult:
    style = canonical_style(preferences.antrenman_tarzi)
    allowed_equipment = SUPPORTED_EQUIPMENT_BY_STYLE.get(style, frozenset())
    if style == "crossfit" or not allowed_equipment:
        return CapabilityResult(STATUS_UNSUPPORTED, "CROSSFIT_SCHEMA_UNSUPPORTED")
    if preferences.ekipman not in allowed_equipment:
        if style == "powerlifting":
            return CapabilityResult(
                STATUS_UNSUPPORTED, "POWERLIFTING_REQUIRES_GYM_EQUIPMENT")
        return CapabilityResult(
            STATUS_UNSUPPORTED, "STYLE_EQUIPMENT_UNSUPPORTED")

    cardio_days = preferences.kardiyo_gun if preferences.kardiyo_tipi != "yok" else 0
    if preferences.kardiyo_tipi == "yok" and preferences.kardiyo_gun > 0:
        return CapabilityResult(STATUS_CONFLICTING, "CARDIO_DAYS_WITHOUT_TYPE")
    # G4: without the sessions opt-in every cardio session needs its own day.
    # With it, cardio beyond the free days becomes a strength day's separate
    # session (never an item of the strength list), so independent
    # frequencies (strength 3..6, cardio 0..6) are all representable.
    if not sessions and preferences.gun_sayisi + cardio_days > 7:
        return CapabilityResult(
            STATUS_CONFLICTING, "WEEK_ALLOCATION_EXCEEDS_SEVEN_DAYS")
    # V12-10: a fixed split must be expressible with the requested day count.
    if not split_preference.supports(
            getattr(preferences, "bolunme", split_preference.DEFAULT_SPLIT),
            preferences.gun_sayisi):
        return CapabilityResult(STATUS_UNSUPPORTED, "SPLIT_DAY_COUNT_UNSUPPORTED")
    return CapabilityResult(STATUS_SUPPORTED, "SUPPORTED")


def require_supported(
    preferences: TrainingPreferences, *, sessions: bool = False,
) -> TrainingPreferences:
    result = evaluate_capability(preferences, sessions=sessions)
    if result.status == STATUS_UNSUPPORTED:
        raise PreferenceContractError.unsupported(result.reason)
    if result.status == STATUS_CONFLICTING:
        raise PreferenceContractError.conflicting(result.reason)
    return preferences
