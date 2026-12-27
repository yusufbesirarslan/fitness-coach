"""Semantic validation of a structurally valid generated plan.

Answers: even though this object is a 7-day program, does it satisfy the
accepted PR2 request? Exercise identity and equipment truth are PR4.
"""
from __future__ import annotations

from app.services.training_generation.output_errors import (
    SemanticInvalidError,
    WeekAllocationInvalidError,
)
from app.services.training_generation.plan_schema import (
    CARDIO_SESSION_KEY,
    MIN_TRAINING_EXERCISES,
    session_minutes,
)
from app.services.training_generation.preference_contract import (
    DAY_COUNTS,
    canonical_style,
)


def _cardio_days(preferences) -> int:
    if preferences is None:
        return 0
    if preferences.kardiyo_tipi == "yok":
        return 0
    return int(preferences.kardiyo_gun or 0)


def _style_key(preferences) -> str:
    if preferences is None:
        return "general_fitness"
    return canonical_style(preferences.antrenman_tarzi)


def validate_plan_semantics(plan: dict, preferences=None) -> dict:
    program = plan["program"]
    training = [day for day in program if day["tip"] == "antrenman"]
    cardio = [day for day in program if day["tip"] == "kardiyo"]
    rest = [day for day in program if day["tip"] == "dinlenme"]
    # G4: a strength day's cardio session is one more cardio session, never a
    # day. Structure already admitted it only for an opted-in caller, only on
    # a strength day, and the strength list stays strength-only, so every
    # count below is unchanged for a plan without sessions.
    sessions = [day for day in training if CARDIO_SESSION_KEY in day]

    if preferences is None:
        if len(training) not in DAY_COUNTS:
            raise SemanticInvalidError(
                f"toplam antrenman günü {sorted(DAY_COUNTS)} olmalı")
        if len(training) + len(cardio) > 7:
            raise SemanticInvalidError("haftalık gün tahsisi 7'yi aşamaz")
    else:
        expected_training = preferences.gun_sayisi
        expected_cardio = _cardio_days(preferences)

        def allocation_error(message):
            if not expected_cardio:
                return SemanticInvalidError(message)
            return WeekAllocationInvalidError(message, {
                "strength_days": len(training), "cardio_days": len(cardio),
                "cardio_sessions": len(sessions), "rest_days": len(rest)})

        if len(training) != expected_training:
            raise allocation_error(
                f"toplam antrenman günü {expected_training} olmalı")
        if len(cardio) + len(sessions) != expected_cardio:
            raise allocation_error(
                f"toplam kardiyo günü {expected_cardio} olmalı")
        if len(rest) != 7 - expected_training - len(cardio):
            raise allocation_error("dinlenme günü sayısı kanonik tahsise uymalı")

        requested = preferences.sure
        for day in training:
            if day["sure_dk"] < max(15, requested // 2) or day["sure_dk"] > requested * 2:
                raise SemanticInvalidError("antrenman süresi istenen süreyle uyumsuz")
        if expected_cardio:
            cardio_dur = preferences.kardiyo_sure
            durations = [day["sure_dk"] for day in cardio] + [
                session_minutes(day[CARDIO_SESSION_KEY]["egzersizler"])
                for day in sessions]
            for duration in durations:
                if duration < max(10, cardio_dur // 2) or duration > cardio_dur * 2:
                    raise SemanticInvalidError("kardiyo süresi istenen süreyle uyumsuz")

        # Style session-size only. Exercise names, equipment, and SBD/%1RM
        # identity cannot be proven without PR4 catalog authority.
        style = _style_key(preferences)
        minimum = MIN_TRAINING_EXERCISES.get(style, 1)
        for day in training:
            if len(day["egzersizler"]) < minimum:
                raise SemanticInvalidError(
                    f"{style} antrenman günü en az {minimum} egzersiz içermeli")

    for day in rest:
        if day["sure_dk"] > 45:
            raise SemanticInvalidError("dinlenme günü antrenman süresi taşıyamaz")

    return plan
