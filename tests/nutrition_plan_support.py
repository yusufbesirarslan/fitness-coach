"""A stand-in for the model in Nutrition Plan generation tests.

The real answer carries food ids and grams only, so the stand-in reads the ids
from the prompt it is given. Portions, energy, food lines and names in the
result are therefore always the server's own.
"""
import json
import re

from app.services.nutrition_plan_schema import MEAL_KEYS

_ROW = re.compile(r"^(F\d+) \| ", re.MULTILINE)


def offered_ids(prompt):
    return _ROW.findall(prompt)


def model_answer(prompt, *, grams=150, options=2, custom=None):
    """Every offered food in every meal; a later plan leaves one food out of one
    meal, because the server shows no plan twice."""
    foods = dict.fromkeys([*offered_ids(prompt), *(custom or ())], grams)
    plans = [{meal: dict(foods) for meal in MEAL_KEYS} for _ in range(options)]
    for index in range(1, options):
        if len(foods) > 1:
            plans[index][MEAL_KEYS[index % len(MEAL_KEYS)]].popitem()
    return json.dumps({"custom": custom or {}, "plans": plans})
