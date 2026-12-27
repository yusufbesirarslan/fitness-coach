"""The one server-stated week for a request with cardio sessions (G4).

``strength + cardio`` may exceed seven days, so some cardio becomes a strength
day's own ``kardiyo_seansi``. The provider used to be asked to work that split
out itself and returned the wrong cardio total; the server now states exact
numbers. Same placement rule as the general plan: cardio fills free days
first, one full rest day is always kept, the overflow lands on strength days.

This is prompt guidance only: ``semantic_validator`` still accepts every week
whose totals match the request.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from app.services.exercise_catalog import CARDIO_MOVEMENT, load_exercise_catalog
from app.services.training_generation.plan_schema import CARDIO_SESSION_KEY


@dataclass(frozen=True)
class WeekAllocation:
    strength_days: int
    cardio_days: int
    session_days: tuple[int, ...]  # 1-based strength-day numbers with a session
    rest_days: int


def allocate_week(strength: int, cardio: int) -> WeekAllocation:
    """Exact allocation for strength 3..6 and cardio 0..6 (every combination)."""
    dedicated = min(cardio, 6 - strength)
    overflow = cardio - dedicated
    # Spread evenly over the strength days: 2 of 6 -> days 1 and 4.
    session_days = tuple(1 + i * strength // overflow for i in range(overflow))
    return WeekAllocation(strength, dedicated, session_days, 7 - strength - dedicated)


def allocation_rule(preferences) -> str:
    """The exact week, as prompt text (requests with cardio only)."""
    week = allocate_week(preferences.gun_sayisi, preferences.kardiyo_gun)
    text = (
        f"Haftanın tam 7 takvim günü için TAM OLARAK şu dağılımı kur: "
        f"{week.strength_days} gün tip=\"antrenman\", {week.cardio_days} gün "
        f"tip=\"kardiyo\", {week.rest_days} gün tip=\"dinlenme\". "
        f"\"{CARDIO_SESSION_KEY}\" bloğu sayısı tam {len(week.session_days)}")
    if week.session_days:
        numbers = ", ".join(str(day) for day in week.session_days)
        text += f": haftanın {numbers}. antrenman gününe birer blok ekle"
    return (
        f"{text}. Haftalık kardiyo toplamı (kardiyo günü + {CARDIO_SESSION_KEY}) "
        f"{preferences.kardiyo_gun} olmalı; sunucu bu sayıları denetler ve "
        "tutmayan haftayı reddeder.")


def cardio_example(preferences, exercise_choices) -> str:
    """Real-ID JSON for the shapes this week uses ('' without a cardio choice)."""
    catalog = load_exercise_catalog().by_id
    exercise_id = next((choice.exercise_id for choice in exercise_choices.choices
                        if catalog[choice.exercise_id].movement == CARDIO_MOVEMENT), None)
    if exercise_id is None:
        return ""
    week = allocate_week(preferences.gun_sayisi, preferences.kardiyo_gun)
    exercises = json.dumps([{
        "exercise_id": exercise_id, "set": 1, "tekrar": f"{preferences.kardiyo_sure} dk",
        "dinlenme": "0 sn", "not": ""}], ensure_ascii=False, separators=(",", ":"))
    lines = []
    if week.session_days:
        lines.append("Kardiyo seansı olan antrenman gününe, \"egzersizler\" listesinin "
                     f"yanına eklenen anahtar: \"{CARDIO_SESSION_KEY}\":"
                     f"{{\"egzersizler\":{exercises}}}")
    if week.cardio_days:
        lines.append(f"tip=\"kardiyo\" gününün listesi: \"egzersizler\":{exercises}")
    return "\nCARDIO FORMAT\n" + "\n".join(lines)


def misplaced_cardio(plan) -> int:
    """Cardio exercises written into a strength day's own list."""
    catalog = load_exercise_catalog().by_id
    ids = (exercise["exercise_id"] for day in plan["program"]
           if day["tip"] == "antrenman" for exercise in day["egzersizler"])
    return sum(1 for exercise_id in ids
               if exercise_id in catalog and catalog[exercise_id].movement == CARDIO_MOVEMENT)
