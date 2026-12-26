"""Server arithmetic for generated Nutrition Plans (pure; no I/O, no provider).

The model proposes foods and grams. Everything a user reads as a fact is made
here: portions inside realistic limits per food, the energy and macros of every
meal, the food lines and the plan name. A day that cannot reach the allowed
range with realistic portions is rejected, never shown.

``FACTS`` describes the rows of ``nutrition_plan_generation.FOOD_DATABASE``:
the state its values per 100 g are for (they match the USDA reference entry of
that state) and the portion limits, in grams of that same state. Limits are
product values, not medical advice.
"""
import math
from dataclasses import dataclass

from app.i18n import t
from app.services.goal_pace import calorie_minimum
from app.services.nutrition_plan_schema import (
    ITEM_MAX, MEAL_KEYS, NutritionPlanInvalid, validate_nutrition_plan_for_save,
    with_server_facts,
)

RAW, DRY, COOKED, READY = "raw", "dry", "cooked", "ready"
STATES = (RAW, DRY, COOKED, READY)

MAX_DISTANCE_FRACTION = 0.10
MAX_DISTANCE_KCAL = 200.0

MAX_OPTIONS = 3
OPTION_LETTERS = "ABC"
MAX_GRAMS_PROPOSED = 2000

# A typed-in food has no table row: the model states its values per 100 g and
# they must be possible and agree with each other.
CUSTOM_MAX_KCAL = 900.0
CUSTOM_MAX_MACRO_G = 105.0
CUSTOM_ENERGY_TOLERANCE = 0.15
CUSTOM_ENERGY_SLACK_KCAL = 10.0


@dataclass(frozen=True)
class Facts:
    state: str
    meal_min: int
    meal_max: int
    day_max: int
    step: int = 5
    piece: int = 0  # grams of one piece; the line then shows whole pieces


FACTS = {
    "Tavuk Göğsü": Facts(COOKED, 75, 300, 600),
    "Yumurta": Facts(COOKED, 50, 200, 400, step=50, piece=50),
    "Ton Balığı": Facts(COOKED, 50, 200, 300),
    "Kırmızı Et": Facts(COOKED, 75, 250, 400),
    "Yoğurt": Facts(READY, 100, 400, 1000),
    "Somon": Facts(RAW, 100, 250, 400),
    "Mercimek": Facts(COOKED, 75, 400, 900),
    "Nohut": Facts(COOKED, 50, 350, 800),
    "Tofu": Facts(RAW, 75, 300, 600),
    "Kinoa": Facts(COOKED, 75, 400, 1000),
    "Edamame": Facts(COOKED, 50, 250, 400),
    "Yulaf Ezmesi": Facts(DRY, 30, 150, 300),
    "Pirinç": Facts(COOKED, 75, 450, 1400),
    "Bulgur": Facts(COOKED, 75, 450, 1400),
    "Tatlı Patates": Facts(RAW, 100, 450, 1200),
    "Tam Buğday Ekmeği": Facts(READY, 25, 200, 500),
    "Muz": Facts(RAW, 60, 250, 500),
    "Elma": Facts(RAW, 100, 250, 500),
    "Zeytinyağı": Facts(READY, 5, 30, 80),
    "Avokado": Facts(RAW, 40, 200, 300),
    "Badem": Facts(RAW, 10, 50, 120),
    "Ceviz": Facts(RAW, 10, 50, 100),
    "Fındık": Facts(RAW, 10, 50, 100),
}
CUSTOM_LIMITS = (10, 300, 600)


class OptionRejected(ValueError):
    """One proposed option is not shown. ``reason`` is a closed log token."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class DayRange:
    """``planned`` is the number the plan is made for and is named after."""

    planned: int
    low: float
    high: float
    aim: float


@dataclass(frozen=True)
class Food:
    label: str
    kcal: float
    protein: float
    carbs: float
    fat: float
    facts: Facts


def day_range(target, gender):
    """The allowed day energy: at most 10 % and 200 kcal away, never below the minimum."""
    minimum = calorie_minimum(gender)
    planned = max(float(target), minimum)
    distance = min(planned * MAX_DISTANCE_FRACTION, MAX_DISTANCE_KCAL)
    low, high = max(minimum, planned - distance), planned + distance
    # Next to the minimum the range is cut off below: aim at its middle, so an
    # ordinary rounding cannot fall under the minimum.
    aim = planned if planned - distance >= minimum else (low + high) / 2
    return DayRange(math.floor(planned + 0.5), low, high, aim)


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def table_food(row, label):
    return Food(label, row["kalori"], row["protein"], row["karb"], row["yag"],
                FACTS[row["isim"]])


def custom_food(name, raw, language):
    """A typed-in food with the model's values per 100 g, or ``OptionRejected``."""
    if not isinstance(raw, dict) or raw.get("state") not in STATES:
        raise OptionRejected("custom_food")
    values = [raw.get(key) for key in ("kcal", "protein", "carbs", "fat")]
    if any(not _finite(value) or value < 0 for value in values):
        raise OptionRejected("custom_food")
    kcal, protein, carbs, fat = values
    energy = 4 * protein + 4 * carbs + 9 * fat
    if (not 0 < kcal <= CUSTOM_MAX_KCAL or protein + carbs + fat > CUSTOM_MAX_MACRO_G
            or abs(kcal - energy) > max(CUSTOM_ENERGY_TOLERANCE * energy,
                                        CUSTOM_ENERGY_SLACK_KCAL)):
        raise OptionRejected("custom_food")
    label = "%s (%s)" % (name, t("nutrition.food_state." + raw["state"], locale=language))
    return Food(label, kcal, protein, carbs, fat, Facts(raw["state"], *CUSTOM_LIMITS))


def most_energy(food):
    """The energy of the largest realistic amount of one food in a day."""
    return min(food.facts.day_max, len(MEAL_KEYS) * food.facts.meal_max) * food.kcal / 100


def reachable(foods, limits):
    """Whether realistic portions of these foods can reach the allowed range at all."""
    return limits.low <= sum(most_energy(food) for food in foods)


def _portions(option, foods):
    """``{(meal, food id): grams}`` exactly as proposed; every meal needs a food."""
    if not isinstance(option, dict) or set(option) != set(MEAL_KEYS):
        raise OptionRejected("shape")
    portions = {}
    for meal in MEAL_KEYS:
        if not isinstance(option[meal], dict) or not option[meal]:
            raise OptionRejected("empty_meal")
        for food_id, grams in option[meal].items():
            if food_id not in foods:
                raise OptionRejected("unknown_food")
            if not _finite(grams) or not 0 < grams <= MAX_GRAMS_PROPOSED:
                raise OptionRejected("amount")
            portions[meal, food_id] = float(grams)
    return portions


def _fit(portions, foods, limits):
    """Move all portions together towards the aim, each inside its own limits."""
    day = {}
    for (_meal, food_id), grams in portions.items():
        day[food_id] = day.get(food_id, 0.0) + grams
    bounds = {}
    for key, grams in portions.items():
        facts = foods[key[1]].facts
        share = facts.day_max * grams / day[key[1]]
        high = min(facts.meal_max, max(facts.meal_min, share))
        bounds[key] = facts.meal_min, int(high // facts.step) * facts.step, facts.step

    def scaled(factor):
        return {key: min(max(grams * factor, bounds[key][0]), bounds[key][1])
                for key, grams in portions.items()}

    def energy(amounts):
        return sum(grams * foods[key[1]].kcal / 100 for key, grams in amounts.items())

    low, high = -12.0, 12.0  # powers of two; energy never falls as the factor rises
    for _ in range(60):
        middle = (low + high) / 2
        if energy(scaled(2.0 ** middle)) < limits.aim:
            low = middle
        else:
            high = middle
    amounts = {key: min(max(int(grams / bounds[key][2] + 0.5) * bounds[key][2],
                            bounds[key][0]), bounds[key][1])
               for key, grams in scaled(2.0 ** high).items()}
    # Rounding (whole eggs) can leave a narrow range: correct one step at a time.
    for _ in range(100):
        distance = abs(energy(amounts) - limits.aim)
        if limits.low <= energy(amounts) <= limits.high:
            break
        steps = [{**amounts, key: grams + sign * bounds[key][2]}
                 for key, grams in amounts.items() for sign in (-1, 1)
                 if bounds[key][0] <= grams + sign * bounds[key][2] <= bounds[key][1]]
        best = min(steps, key=lambda item: abs(energy(item) - limits.aim), default=None)
        if best is None or abs(energy(best) - limits.aim) >= distance:
            break
        amounts = best
    if not limits.low <= energy(amounts) <= limits.high:
        raise OptionRejected("range")
    for food_id in day:
        if sum(g for key, g in amounts.items() if key[1] == food_id) > foods[food_id].facts.day_max:
            raise OptionRejected("day_limit")
    return amounts


def _line(food, grams, language):
    if food.facts.piece:
        count = grams // food.facts.piece
        amount = t("nutrition.plan.piece" if count == 1 else "nutrition.plan.pieces",
                   locale=language, count=count)
    else:
        amount = "%d g" % grams
    text = "%s - %s" % (food.label, amount)
    if len(text) > ITEM_MAX:
        raise OptionRejected("shape")
    return text


def build_option(option, foods, limits, language):
    """One proposed option → the document to show and save, or ``OptionRejected``."""
    amounts = _fit(_portions(option, foods), foods, limits)
    document = {}
    for meal in MEAL_KEYS:
        chosen = [(foods[key[1]], grams) for key, grams in amounts.items() if key[0] == meal]
        document[meal] = {
            "yemekler": [_line(food, grams, language) for food, grams in chosen],
            **{key: int(sum(getattr(food, field) * grams / 100 for food, grams in chosen) + 0.5)
               for key, field in (("kalori", "kcal"), ("protein", "protein"),
                                  ("karb", "carbs"), ("yag", "fat"))}}
    try:
        document = with_server_facts(validate_nutrition_plan_for_save(document))
    except NutritionPlanInvalid:
        raise OptionRejected("shape") from None
    # The rounded total is what the user reads, so it must hold too.
    if not limits.low <= document.get("toplam_kalori", -1) <= limits.high:
        raise OptionRejected("range")
    return document


def same_plan(one, other):
    """The same foods and amounts in every meal, whatever the order of the lines."""
    return all(sorted(one[meal]["yemekler"]) == sorted(other[meal]["yemekler"])
               for meal in MEAL_KEYS)


def name_option(document, index, limits, language):
    """The plan says which daily number it was made for."""
    name = t("nutrition.plan.made_for", locale=language,
             name="Plan " + OPTION_LETTERS[index], kcal=limits.planned)
    return {"isim": name, **document}
