"""Cardio totals of an AI training plan (production refusals, 2026-12-27).

Three of four first plans with 6 strength days + 2 cardio were refused with
"toplam kardiyo günü 2 olmalı": the provider had to work out itself how 8
sessions fit 7 days, the split tags called cardio an every-day exercise, and
the miss earned no repair turn. Synthetic providers only.
"""
import json
from itertools import product
from types import SimpleNamespace

import pytest

from app.services.exercise_catalog import ExerciseContext
from app.services.training_generation import split_generation, split_preference, week_allocation
from app.services.training_generation.exercise_choices import compatible_exercise_choices
from app.services.training_generation.output_errors import (
    GenerationExerciseIncompatibleError, SchemaInvalidError, SemanticInvalidError,
    WeekAllocationInvalidError,
)
from app.services.training_generation.plan_schema import (
    CARDIO_SESSION_KEY, MAX_PROVIDER_COMPLETIONS, WEEKDAYS,
)
from app.services.training_generation.service import generate_training_plan_candidate
from tests.test_mobile_training_generation_candidate import _preferences, _session

BIKE = "ex_stationary_cycling"
STRENGTH = {
    "chest": ["ex_barbell_bench_press", "ex_push_up"],
    "back": ["ex_barbell_row", "ex_lat_pulldown"],
    "legs": ["ex_goblet_squat", "ex_barbell_back_squat"],
    "shoulders": ["ex_dumbbell_shoulder_press", "ex_lateral_raise"],
    "arms": ["ex_barbell_biceps_curl", "ex_hammer_curl"],
}
COMBINATIONS = list(product(range(3, 7), range(0, 7)))


def _exercise(exercise_id, sets=3, reps="8-12", rest="90 sn"):
    return {"exercise_id": exercise_id, "set": sets, "tekrar": reps,
            "dinlenme": rest, "not": ""}


def _bike(rest="0 sn"):
    return _exercise(BIKE, 1, "20 dk", rest)


def _week(strength, cardio_days, session_days, *, in_list=(), rest="0 sn", split=None):
    """A provider answer: strength days first, then cardio days, then rest."""
    roles = split_preference.day_roles(split, strength) if split else ["legs"] * strength
    program = []
    for index, weekday in enumerate(WEEKDAYS):
        day = {"gun": weekday, "tip": "dinlenme", "odak": "Gün", "sure_dk": 0,
               "tahmini_kalori": 0, "egzersizler": []}
        if index < strength:
            day.update(tip="antrenman", sure_dk=45, tahmini_kalori=300,
                       egzersizler=[_exercise(e) for e in STRENGTH[roles[index]]])
            if index + 1 in in_list:
                day["egzersizler"].append(_bike(rest))
            if index + 1 in session_days:
                day[CARDIO_SESSION_KEY] = {"egzersizler": [_bike(rest)]}
        elif index < strength + cardio_days:
            day.update(tip="kardiyo", sure_dk=20, tahmini_kalori=150,
                       egzersizler=[_bike(rest)])
        program.append(day)
    return json.dumps({"program": program, "haftalik_ozet": {
        "yogunluk_skoru": 7, "denge_skoru": 8, "uygunluk_skoru": 8}}, ensure_ascii=False)


class _Provider:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def __call__(self, **kwargs):
        self.prompts.append(kwargs["messages"][0]["content"])
        return self.answers[min(len(self.prompts), len(self.answers)) - 1]


def _cardio_preferences(strength=6, cardio=2, **overrides):
    return _preferences(**{
        "gun_sayisi": strength, "kardiyo_tipi": "bisiklet" if cardio else "yok",
        "kardiyo_gun": cardio, "kardiyo_sure": 20, "sure": 45,
        "ekipman": "spor_salonu", "antrenman_tarzi": "genel", **overrides})


@pytest.fixture
def generate(make_user):
    user = make_user("cardio-allocation")
    session = _session(user)

    def run(provider, preferences, sessions=True):
        lines = []
        logger = SimpleNamespace(info=lambda text, *args: lines.append(text % args))
        try:
            candidate = generate_training_plan_candidate(
                user, session, preferences, chat_fn=provider, logger=logger,
                sessions=sessions)
        finally:
            run.lines = lines
        return candidate.document["program"]
    return run


def _cardio_total(program):
    return sum(d["tip"] == "kardiyo" for d in program) + sum(
        CARDIO_SESSION_KEY in d for d in program)


# ── The stated week ──────────────────────────────────────────────────────

@pytest.mark.parametrize("strength,cardio", COMBINATIONS)
def test_every_combination_has_one_exact_week_the_validator_accepts(
        generate, strength, cardio):
    week = week_allocation.allocate_week(strength, cardio)
    assert week.strength_days + week.cardio_days + week.rest_days == 7
    assert week.rest_days >= 1
    assert week.cardio_days + len(week.session_days) == cardio
    assert len(set(week.session_days)) == len(week.session_days)
    assert all(1 <= day <= strength for day in week.session_days)
    provider = _Provider(_week(strength, week.cardio_days, week.session_days))
    assert _cardio_total(generate(provider, _cardio_preferences(strength, cardio))) == cardio
    assert len(provider.prompts) == 1


def test_six_plus_two_prompt_states_the_numbers_and_shows_the_block(generate):
    provider = _Provider(_week(6, 0, (1, 4), split="bolgesel"))
    generate(provider, _cardio_preferences(bolunme="bolgesel"))
    prompt = provider.prompts[0]
    assert '6 gün tip="antrenman", 0 gün tip="kardiyo", 1 gün tip="dinlenme"' in prompt
    assert '"kardiyo_seansi" bloğu sayısı tam 2: haftanın 1, 4. antrenman gününe' in prompt
    assert f'"kardiyo_seansi":{{"egzersizler":[{{"exercise_id":"{BIKE}","set":1' in prompt
    assert "2 gün kardiyo" not in prompt and "bisiklet, 2 gün" not in prompt
    assert "mümkünse en az bir tam dinlenme" not in prompt


@pytest.mark.parametrize("cardio_type", [
    "bisiklet", "ip_atlama", "karisik", "kosu", "yuruyus", "yuzme"])
def test_split_tags_never_call_cardio_an_every_day_exercise(cardio_type):
    preferences = _cardio_preferences(kardiyo_tipi=cardio_type, bolunme="bolgesel")
    choices = split_generation.split_choices(compatible_exercise_choices(ExerciseContext(
        equipment_context="spor_salonu", cardio_type=cardio_type, style="genel")), preferences)
    tags = [line for line in split_generation.prompt_block(choices, preferences).splitlines()
            if line.startswith("- ex_")]
    cardio = [line for line in tags if "yalnız kardiyo" in line]
    assert cardio and all("her gün" not in line for line in cardio)
    assert "- ex_plank: her gün (yardımcı)" in tags
    assert week_allocation.cardio_example(preferences, choices)


# ── The one repair turn ──────────────────────────────────────────────────

WRONG_TOTALS = {
    "one cardio day only": _week(6, 1, (), split="bolgesel"),
    "cardio in the strength lists": _week(6, 0, (), in_list=(1, 4), split="bolgesel"),
    "one too many": _week(6, 1, (1, 4), split="bolgesel"),
    "right total plus one in a list": _week(6, 0, (1, 4), in_list=(3,), split="bolgesel"),
}


@pytest.mark.parametrize("answer", WRONG_TOTALS.values(), ids=WRONG_TOTALS)
def test_wrong_cardio_earns_one_repair_and_the_corrected_week_is_accepted(generate, answer):
    provider = _Provider(answer, _week(6, 0, (1, 4), split="bolgesel"))
    program = generate(provider, _cardio_preferences(bolunme="bolgesel"))
    assert _cardio_total(program) == 2
    assert len(provider.prompts) == 2
    assert provider.prompts[1].startswith(provider.prompts[0])
    assert "wrong weekly allocation" in provider.prompts[1]
    assert any("allocation_invalid repair_eligible=1" in line for line in generate.lines)


@pytest.mark.parametrize("answer", WRONG_TOTALS.values(), ids=WRONG_TOTALS)
def test_a_second_wrong_answer_is_refused_and_never_asked_again(generate, answer):
    provider = _Provider(answer)
    with pytest.raises((SemanticInvalidError, GenerationExerciseIncompatibleError)):
        generate(provider, _cardio_preferences(bolunme="bolgesel"))
    assert len(provider.prompts) == MAX_PROVIDER_COMPLETIONS == 2


def test_the_counts_are_logged_and_the_public_code_is_unchanged(generate):
    with pytest.raises(WeekAllocationInvalidError) as error:
        generate(_Provider(_week(6, 1, ())), _cardio_preferences())
    assert error.value.public_code == SemanticInvalidError.public_code
    counts = "strength_days=6 cardio_days=1 cardio_sessions=0 rest_days=0"
    assert any("allocation_invalid" in line and counts in line for line in generate.lines)
    assert any("repair_failed" in line and counts in line for line in generate.lines)


def test_schema_repair_keeps_the_session_block(generate):
    provider = _Provider(_week(6, 0, (1, 4), rest=""), _week(6, 0, (1, 4)))
    assert _cardio_total(generate(provider, _cardio_preferences())) == 2
    assert '"kardiyo_seansi" block is part of the canonical shape' in provider.prompts[1]


def test_a_replacement_without_sessions_also_gets_the_repair(generate):
    provider = _Provider(_week(4, 1, ()), _week(4, 2, ()))
    program = generate(provider, _cardio_preferences(4, 2), sessions=False)
    assert _cardio_total(program) == 2 and len(provider.prompts) == 2


def test_a_week_without_cardio_still_gets_no_semantic_repair(generate):
    provider = _Provider(_week(5, 0, ()))
    with pytest.raises(SemanticInvalidError):
        generate(provider, _cardio_preferences(6, 0))
    assert len(provider.prompts) == 1


def test_a_split_miss_still_gets_no_repair(generate):
    provider = _Provider(_week(6, 0, (1, 4)))  # legs every day
    with pytest.raises(SemanticInvalidError):
        generate(provider, _cardio_preferences(bolunme="bolgesel"))
    assert len(provider.prompts) == 1


def test_repair_shape_errors_still_surface_as_schema_invalid(generate):
    with pytest.raises(SchemaInvalidError):
        generate(_Provider(_week(6, 0, (1, 4), rest="")), _cardio_preferences())
