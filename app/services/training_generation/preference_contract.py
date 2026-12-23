"""Canonical training-generation preference contract.

Allow-lists and typed failures live here so HTTP, the generator, and tests
share one vocabulary. Capability (supported vs unsupported vs conflicting)
is evaluated separately in ``capability.py`` after a request has parsed.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from app.services.training_generation.models import TrainingPreferences


CODE_INVALID = "TRAINING_PLAN_INVALID_PREFERENCE"
CODE_UNSUPPORTED = "TRAINING_PLAN_UNSUPPORTED_CONFIGURATION"
CODE_CONFLICTING = "TRAINING_PLAN_CONFLICTING_PREFERENCES"
CODE_GENERATION_UNAVAILABLE = "TRAINING_PLAN_GENERATION_UNAVAILABLE"
CODE_GENERATION_INVALID = "TRAINING_PLAN_GENERATION_INVALID"
CODE_GENERATION_PARSE_FAILED = "TRAINING_PLAN_GENERATION_PARSE_FAILED"
CODE_GENERATION_TRUNCATED = "TRAINING_PLAN_GENERATION_TRUNCATED"
CODE_GENERATION_SCHEMA_INVALID = "TRAINING_PLAN_GENERATION_SCHEMA_INVALID"
CODE_GENERATION_SEMANTICALLY_INVALID = "TRAINING_PLAN_GENERATION_SEMANTICALLY_INVALID"
# Sprint 11 PR4 Task 3: generation-time exercise canonicalization failures.
# Raised only after PR3 shape/semantic validation has already accepted the
# candidate plan; the catalog is the sole exercise-identity authority. These
# are closed, non-repairable categories — never provider-echoing text.
CODE_GENERATION_EXERCISE_UNRESOLVED = "TRAINING_PLAN_GENERATION_EXERCISE_UNRESOLVED"
CODE_GENERATION_EXERCISE_AMBIGUOUS = "TRAINING_PLAN_GENERATION_EXERCISE_AMBIGUOUS"
CODE_GENERATION_EXERCISE_IDENTITY_INVALID = "TRAINING_PLAN_GENERATION_EXERCISE_IDENTITY_INVALID"
CODE_GENERATION_EXERCISE_INCOMPATIBLE = "TRAINING_PLAN_GENERATION_EXERCISE_INCOMPATIBLE"
CODE_SAVE_INVALID = "TRAINING_PLAN_SAVE_INVALID"
# Sprint 11 PR4 Task 4: the two save-time authority failures, kept as
# DISTINCT closed codes. "Your signed equipment context is not usable"
# and "this plan asks for an exercise the catalog will not authorize"
# are different client situations and must not collapse into one. Each
# stays coarse inside itself: a client learning WHICH exercise, or WHY
# a token failed, would be probing the catalog and the signature.
CODE_SAVE_CONTEXT_INVALID = "TRAINING_PLAN_SAVE_CONTEXT_INVALID"
CODE_SAVE_EXERCISE_INVALID = "TRAINING_PLAN_SAVE_EXERCISE_INVALID"
CODE_NO_SESSION = "TRAINING_PLAN_NO_SESSION"

I18N_INVALID = "plan.contract.invalid_preference"
I18N_UNSUPPORTED = "plan.contract.unsupported_configuration"
I18N_CONFLICTING = "plan.contract.conflicting_preferences"
I18N_NO_SESSION = "plan.no_session"
I18N_GENERATION_INVALID = "plan.gen_failed"
I18N_GENERATION_UNAVAILABLE = "route.plan_failed"
I18N_GENERATION_PARSE_FAILED = "plan.gen_parse_failed"
I18N_GENERATION_TRUNCATED = "plan.gen_truncated"
I18N_GENERATION_SCHEMA_INVALID = "plan.gen_schema_invalid"
I18N_GENERATION_SEMANTICALLY_INVALID = "plan.gen_semantic_invalid"
I18N_GENERATION_EXERCISE_UNRESOLVED = "plan.gen_exercise_unresolved"
I18N_GENERATION_EXERCISE_AMBIGUOUS = "plan.gen_exercise_ambiguous"
I18N_GENERATION_EXERCISE_IDENTITY_INVALID = "plan.gen_exercise_identity_invalid"
I18N_GENERATION_EXERCISE_INCOMPATIBLE = "plan.gen_exercise_incompatible"
I18N_SAVE_INVALID = "plan.save_invalid"
I18N_SAVE_CONTEXT_INVALID = "plan.save_context_invalid"
I18N_SAVE_EXERCISE_INVALID = "plan.save_exercise_invalid"

# UI tokens the product actually exposes. Aliases map onto these, never onto
# a silent General fallback.
STYLE_INPUT_ALIASES = {
    "genel": "genel",
    "general": "genel",
    "general_fitness": "genel",
    "fonksiyonel": "fonksiyonel",
    "functional": "fonksiyonel",
    "bodybuilding": "bodybuilding",
    "powerlifting": "powerlifting",
    "crossfit": "crossfit",
    "calisthenics": "calisthenics",
}

STYLE_RULE_KEYS = {
    "genel": "general_fitness",
    "fonksiyonel": "functional",
    "bodybuilding": "bodybuilding",
    "powerlifting": "powerlifting",
    "crossfit": "crossfit",
    "calisthenics": "calisthenics",
}

FOCUS_VALUES = frozenset({
    "genel", "guc", "kondisyon", "kas_kutlesi", "yag_yakimi", "esneklik",
})
EQUIPMENT_VALUES = frozenset({"spor_salonu", "ev", "minimal"})
BODY_FOCUS_VALUES = frozenset({
    "tum_vucut", "ust_vucut", "sirt", "alt_vucut", "core",
})
CARDIO_TYPES = frozenset({
    "yok", "kosu", "bisiklet", "yuzme", "ip_atlama", "yuruyus", "karisik",
})
CARDIO_INTENSITIES = frozenset({"dusuk", "orta", "yuksek", "karisik"})
DAY_COUNTS = frozenset({3, 4, 5, 6})
DURATIONS = frozenset({30, 45, 60, 90})
CARDIO_DAYS = frozenset({0, 1, 2, 3, 4, 5, 6})
CARDIO_DURATIONS = frozenset({15, 20, 30, 45})

_ASSET_ROOT = Path(__file__).resolve().parents[1] / "training_assets"


from app.services.training_generation.split_preference import (  # noqa: E402
    DEFAULT_SPLIT,
    SPLIT_VALUES,
)


class PreferenceContractError(ValueError):
    """Deterministic, non-retryable preference/capability failure."""

    def __init__(
        self,
        *,
        status: str,
        public_code: str,
        reason: str,
        i18n_key: str,
        http_status: int = 422,
    ):
        super().__init__(reason)
        self.status = status
        self.public_code = public_code
        self.reason = reason
        self.i18n_key = i18n_key
        self.http_status = http_status
        self.retryable = False

    @classmethod
    def invalid(cls, reason: str) -> "PreferenceContractError":
        return cls(
            status="invalid",
            public_code=CODE_INVALID,
            reason=reason,
            i18n_key=I18N_INVALID,
        )

    @classmethod
    def unsupported(cls, reason: str) -> "PreferenceContractError":
        return cls(
            status="unsupported",
            public_code=CODE_UNSUPPORTED,
            reason=reason,
            i18n_key=I18N_UNSUPPORTED,
        )

    @classmethod
    def conflicting(cls, reason: str) -> "PreferenceContractError":
        return cls(
            status="conflicting",
            public_code=CODE_CONFLICTING,
            reason=reason,
            i18n_key=I18N_CONFLICTING,
        )

    def to_body(self, translate) -> dict:
        return {
            "error": translate(self.i18n_key),
            "code": self.public_code,
            "retryable": False,
        }


def canonical_style(style: str) -> str:
    """Map a recognized style token to the style-rules key.

    Unknown values raise. They must never become ``general_fitness``.
    """
    key = (style or "").strip().lower()
    ui = STYLE_INPUT_ALIASES.get(key)
    if ui is None:
        raise PreferenceContractError.invalid("UNKNOWN_PROGRAM_STYLE")
    return STYLE_RULE_KEYS[ui]


@lru_cache(maxsize=1)
def _goals() -> dict:
    with (_ASSET_ROOT / "rules" / "goals.json").open(encoding="utf-8") as fh:
        return json.load(fh)


def load_focus_directive(odak_hedef: str) -> str:
    return _goals().get(odak_hedef, "")


def _missing(data: dict, field):
    return field not in data or data.get(field) is None


def _require_token(data: dict, field: str, allowed: dict | frozenset, default: str) -> str:
    if _missing(data, field):
        return default
    raw = data.get(field)
    if isinstance(raw, bool) or not isinstance(raw, str):
        raise PreferenceContractError.invalid(f"INVALID_{field.upper()}")
    token = raw.strip().lower()
    if isinstance(allowed, dict):
        mapped = allowed.get(token)
        if mapped is None:
            raise PreferenceContractError.invalid(f"UNKNOWN_{field.upper()}")
        return mapped
    if token not in allowed:
        raise PreferenceContractError.invalid(f"UNKNOWN_{field.upper()}")
    return token


def _require_int_choice(data: dict, field: str, allowed: frozenset[int], default: int) -> int:
    if _missing(data, field):
        return default
    raw = data.get(field)
    if type(raw) is int:
        if raw not in allowed:
            raise PreferenceContractError.invalid(f"INVALID_{field.upper()}")
        return raw
    if isinstance(raw, str):
        token = raw.strip()
        try:
            value = int(token)
        except ValueError:
            raise PreferenceContractError.invalid(f"INVALID_{field.upper()}") from None
        if str(value) != token:
            raise PreferenceContractError.invalid(f"INVALID_{field.upper()}")
        if value not in allowed:
            raise PreferenceContractError.invalid(f"INVALID_{field.upper()}")
        return value
    raise PreferenceContractError.invalid(f"INVALID_{field.upper()}")


def parse_canonical_preferences(data, stored_injuries: str = "") -> TrainingPreferences:
    """Allow-list parse. Does not evaluate capability."""
    if not isinstance(data, dict):
        raise PreferenceContractError.invalid("INVALID_PAYLOAD")
    payload = data
    return TrainingPreferences(
        gun_sayisi=_require_int_choice(payload, "gun_sayisi", DAY_COUNTS, 3),
        ekipman=_require_token(payload, "ekipman", EQUIPMENT_VALUES, "spor_salonu"),
        odak=_require_token(payload, "odak", BODY_FOCUS_VALUES, "tum_vucut"),
        sure=_require_int_choice(payload, "sure", DURATIONS, 45),
        kardiyo_tipi=_require_token(payload, "kardiyo_tipi", CARDIO_TYPES, "yok"),
        kardiyo_gun=_require_int_choice(payload, "kardiyo_gun", CARDIO_DAYS, 0),
        kardiyo_sure=_require_int_choice(payload, "kardiyo_sure", CARDIO_DURATIONS, 20),
        kardiyo_yogunluk=_require_token(
            payload, "kardiyo_yogunluk", CARDIO_INTENSITIES, "orta"),
        antrenman_tarzi=_require_token(
            payload, "antrenman_tarzi", STYLE_INPUT_ALIASES, "genel"),
        odak_hedef=_require_token(payload, "odak_hedef", FOCUS_VALUES, "genel"),
        injuries=_injuries(payload, stored_injuries),
        bolunme=_require_token(payload, "bolunme", SPLIT_VALUES, DEFAULT_SPLIT),
    )


def _injuries(payload: dict, stored_injuries: str) -> str:
    if "injuries" not in payload or payload.get("injuries") is None:
        return (stored_injuries or "").strip()
    raw = payload.get("injuries")
    if not isinstance(raw, str):
        raise PreferenceContractError.invalid("INVALID_INJURIES")
    return raw.strip() or (stored_injuries or "").strip()
