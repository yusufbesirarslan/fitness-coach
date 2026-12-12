"""F-N2-05 — generated Nutrition Plan facts and day totals are the server's.

    python -m pytest tests/test_f_n2_05_nutrition_plan_server_facts.py -q

N2 device QA (12-12) showed generated plans at "0 kcal · P 0 g · K 0 g · Y 0 g"
and a saved plan with filled meals under "Günlük toplam: 0 kcal": the provider's
literal zeros were accepted and its day totals trusted. Now a meal with foods at
0 kcal is unknown, the day totals are derived from the meals (unknown when any
meal lacks the value), legitimate zero macros stay, nothing is invented, and the
proposal → save round-trip of the native contract is unchanged.
"""
import json
from decimal import Decimal

import pytest

from app.models import MealLog, NutritionPlan
from app.services import ai
from app.services.nutrition_plan_schema import (
    validate_nutrition_plan_for_save, with_server_facts,
)

from nutrition_pr7_support import (  # noqa: F401  (pytest fixtures)
    bearer, native, no_provider, quoted, save_plan_row, set_target,
)

PLAN = "/api/v1/nutrition/plan"
GENERATE = "/api/v1/nutrition/plan/generate"
CHOICE = {"proteins": ["Tavuk Göğsü", "Yumurta"], "carbs": ["Pirinç"],
          "fats": ["Zeytinyağı"]}
UNKNOWN = {"energy_kcal": None, "protein_g": None, "carbohydrate_g": None, "fat_g": None}


def meal(items, kalori, protein, karb, yag):
    return {"yemekler": items, "kalori": kalori, "protein": protein,
            "karb": karb, "yag": yag}


# The N2 Plan A shape: two filled meals, a snack with foods at 0 kcal, totals 0.
PLAN_A = {"isim": "Plan A",
          "kahvalti": meal(["Yulaf ezmesi - 80g", "Süt - 200ml"], 835, 40, 95, 30),
          "ogle": meal(["Tavuk göğsü - 200g", "Pirinç - 150g"], 850, 70, 80, 20),
          "ara_ogun": meal(["Badem - 30g"], 0, 0, 0, 0),
          "toplam_kalori": 0, "toplam_protein": 0, "toplam_karb": 0, "toplam_yag": 0}
# The N2 Plan B/C shape: every meal with foods at zero.
PLAN_B = {"isim": "Plan B",
          "kahvalti": meal(["Yumurta - 3 adet"], 0, 0, 0, 0),
          "ogle": meal(["Ton balığı - 150g"], 0, 0, 0, 0),
          "toplam_kalori": 0, "toplam_protein": 0, "toplam_karb": 0, "toplam_yag": 0}
# Consistent meals, a wrong provider total and a legitimate zero carbohydrate.
PLAN_C = {"isim": "Plan C",
          "kahvalti": meal(["Yumurta - 3 adet"], 420, 28, 0, 18),
          "aksam": meal(["Somon - 150g", "Kinoa - 100g"], 450.5, 38, 21, 20),
          "toplam_kalori": 1, "toplam_protein": 2, "toplam_karb": 3, "toplam_yag": 4}


class Generator:
    def __init__(self, options):
        self.options = options

    def __call__(self, messages, system_prompt=None, **kwargs):
        return json.dumps({"planlar": self.options}, ensure_ascii=False)


@pytest.fixture
def proposals(app, native, bearer, make_user, monkeypatch, no_provider):
    def run(options, name):
        monkeypatch.setattr(ai, "_heavy_chat", Generator(options))
        user = make_user(name)
        set_target(user.id, 2000)
        headers = bearer(user)
        response = native.post(GENERATE, headers=headers, json=CHOICE)
        assert response.status_code == 200, response.get_data(as_text=True)
        return user, headers, response.get_json()["proposals"]
    return run


def by_slot(plan):
    return {m["slot"]: m["nutrition"] for m in plan["meals"]}


# ── pure rule ──────────────────────────────────────────────────────────────


def test_totals_are_the_sum_of_the_meals_never_the_providers():
    out = with_server_facts(validate_nutrition_plan_for_save(PLAN_C))
    assert (out["toplam_kalori"], out["toplam_protein"], out["toplam_karb"],
            out["toplam_yag"]) == (870.5, 66, 21, 38)
    assert out["kahvalti"]["karb"] == 0          # legitimate zero kept
    assert type(out["toplam_protein"]) is int     # 66, not 66.0


def test_zero_kcal_meal_with_foods_is_unknown_and_its_totals_are_not_shown():
    out = with_server_facts(validate_nutrition_plan_for_save(PLAN_A))
    assert out["ara_ogun"] == {"yemekler": ["Badem - 30g"]}
    assert out["kahvalti"] == PLAN_A["kahvalti"] and out["ogle"] == PLAN_A["ogle"]
    assert not any(key.startswith("toplam_") for key in out)


def test_a_missing_value_leaves_only_that_total_unknown():
    plan = {"kahvalti": {"yemekler": ["Yumurta"], "kalori": 300, "karb": 2, "yag": 20},
            "ogle": meal(["Pirinç"], 400, 8, 80, 2), "toplam_protein": 999}
    out = with_server_facts(validate_nutrition_plan_for_save(plan))
    assert "toplam_protein" not in out
    assert (out["toplam_kalori"], out["toplam_karb"], out["toplam_yag"]) == (700, 82, 22)


def test_zero_kcal_without_foods_is_not_reinterpreted():
    plan = {"ara_ogun": {"kalori": 0, "protein": 0, "karb": 0, "yag": 0},
            "ogle": meal(["Pirinç"], 400, 8, 80, 2)}
    out = with_server_facts(validate_nutrition_plan_for_save(plan))
    assert out["ara_ogun"] == plan["ara_ogun"]
    assert out["toplam_kalori"] == 400


def test_decimal_sum_and_idempotence():
    plan = {"kahvalti": meal(["a"], 0.1, 0.1, 0.1, 0.1), "ogle": meal(["b"], 0.2, 0.2, 0.2, 0.2)}
    out = with_server_facts(validate_nutrition_plan_for_save(plan))
    assert out["toplam_kalori"] == float(Decimal("0.3"))
    assert with_server_facts(out) == out
    assert validate_nutrition_plan_for_save(out) == out


def test_an_out_of_range_derived_total_is_unknown_not_clipped():
    plan = {slot: meal(["x"], 60_000, 1, 1, 1) for slot in ("kahvalti", "ogle")}
    out = with_server_facts(validate_nutrition_plan_for_save(plan))
    assert "toplam_kalori" not in out and out["toplam_protein"] == 2


def test_a_plan_saved_before_the_fix_is_read_with_server_facts(
        app, native, bearer, make_user, no_provider):
    user = make_user("fn205-legacy")
    row = save_plan_row(user.id, document=PLAN_A)
    before = row.plan_data
    plan = native.get(PLAN, headers=bearer(user)).get_json()["plan"]
    assert plan["state"] == "active"
    assert by_slot(plan)["ara_ogun"] == UNKNOWN and plan["totals"] == UNKNOWN
    assert {m["slot"]: m["loggable"] for m in plan["meals"]} == {
        "kahvalti": True, "ogle": True, "ara_ogun": False}
    snack = next(m for m in plan["meals"] if m["slot"] == "ara_ogun")
    logged = native.post(PLAN + "/meals/%s/log" % snack["id"], headers=dict(
        bearer(user), **{"If-Match": quoted(plan["revision"]), "Idempotency-Key": "k-fn205-1"}))
    assert logged.status_code == 422                 # never logged as zeros
    assert logged.get_json()["error"]["code"] == "PLANNED_MEAL_NOT_LOGGABLE"
    assert MealLog.query.filter_by(user_id=user.id).count() == 0
    assert NutritionPlan.query.filter_by(user_id=user.id).one().plan_data == before


# ── native contract (proposal → save → read) ───────────────────────────────


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_generated_proposals_carry_server_facts(proposals):
    _, _, offered = proposals([PLAN_A, PLAN_B, PLAN_C], "fn205-gen")
    a, b, c = (p["plan"] for p in offered)
    assert by_slot(a)["ara_ogun"] == UNKNOWN
    assert by_slot(a)["kahvalti"] == {"energy_kcal": 835, "protein_g": 40,
                                      "carbohydrate_g": 95, "fat_g": 30}
    assert a["totals"] == UNKNOWN                 # incomplete, never "0 kcal"
    assert all(n == UNKNOWN for n in by_slot(b).values()) and b["totals"] == UNKNOWN
    assert c["totals"] == {"energy_kcal": 870.5, "protein_g": 66,
                           "carbohydrate_g": 21, "fat_g": 38}
    assert by_slot(c)["kahvalti"]["carbohydrate_g"] == 0


@pytest.mark.usefixtures("synthetic_ai_layer")
@pytest.mark.parametrize("index, name", [(0, "Plan A"), (2, "Plan C")])
def test_saving_a_corrected_proposal_round_trips(native, proposals, index, name):
    user, headers, offered = proposals([PLAN_A, PLAN_B, PLAN_C], "fn205-save-%d" % index)
    response = native.put(PLAN, headers=dict(headers, **{"If-None-Match": "*"}), json={
        "plan": offered[index]["plan"], "proposal_token": offered[index]["proposal_token"]})
    assert response.status_code == 200, response.get_data(as_text=True)
    saved = response.get_json()["plan"]
    assert saved["name"] == name and saved["totals"] == offered[index]["plan"]["totals"]
    assert by_slot(saved) == by_slot(offered[index]["plan"])
    stored = json.loads(NutritionPlan.query.filter_by(user_id=user.id).one().plan_data)
    if index == 0:
        assert stored["ara_ogun"] == {"yemekler": ["Badem - 30g"]}
        assert not any(key.startswith("toplam_") for key in stored)
        assert {m["slot"]: m["loggable"] for m in saved["meals"]}["ara_ogun"] is False
    else:
        assert stored["toplam_kalori"] == 870.5


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_a_provider_total_cannot_be_reintroduced_at_save(native, proposals):
    _, headers, offered = proposals([PLAN_C], "fn205-tamper")
    plan = json.loads(json.dumps(offered[0]["plan"]))
    plan["totals"]["energy_kcal"] = 1
    response = native.put(PLAN, headers=dict(headers, **{"If-None-Match": "*"}), json={
        "plan": plan, "proposal_token": offered[0]["proposal_token"]})
    assert response.status_code != 200


# ── all-zero macro tuple beside energy (founder rule, 12-12) ───────────────

ENERGY_ONLY = {"isim": "Plan D",
               "kahvalti": meal(["Yulaf ezmesi - 80g"], 300, 0, 0, 0),
               "ogle": meal(["Tavuk göğsü - 150g"], 250, 46, 0, 5),
               "toplam_kalori": 0, "toplam_protein": 0, "toplam_karb": 0, "toplam_yag": 0}


def test_energy_with_all_zero_macros_keeps_energy_and_drops_the_tuple():
    out = with_server_facts(validate_nutrition_plan_for_save(ENERGY_ONLY))
    assert out["kahvalti"] == {"yemekler": ["Yulaf ezmesi - 80g"], "kalori": 300}
    assert out["ogle"] == ENERGY_ONLY["ogle"]            # individual zero karb kept
    assert out["toplam_kalori"] == 550                   # energy still complete
    assert not any(k in out for k in ("toplam_protein", "toplam_karb", "toplam_yag"))


@pytest.mark.parametrize("macros, kept", [
    ((0, 0, 0.5), True), ((0, 3, 0), True), ((7, 0, 0), True), ((0, 0, 0), False)])
def test_only_the_complete_all_zero_tuple_is_unsupported(macros, kept):
    plan = {"ara_ogun": meal(["Elma - 1 adet"], 52, *macros)}
    out = with_server_facts(validate_nutrition_plan_for_save(plan))
    assert ("protein" in out["ara_ogun"]) is kept and out["ara_ogun"]["kalori"] == 52


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_energy_only_meal_through_generation_save_read_and_logging(native, proposals):
    user, headers, offered = proposals([ENERGY_ONLY], "fn205-energy")
    plan = offered[0]["plan"]
    assert by_slot(plan)["kahvalti"] == {"energy_kcal": 300, "protein_g": None,
                                         "carbohydrate_g": None, "fat_g": None}
    assert plan["totals"] == {"energy_kcal": 550, "protein_g": None,
                              "carbohydrate_g": None, "fat_g": None}
    saved = native.put(PLAN, headers=dict(headers, **{"If-None-Match": "*"}), json={
        "plan": plan, "proposal_token": offered[0]["proposal_token"]})
    assert saved.status_code == 200, saved.get_data(as_text=True)
    read = native.get(PLAN, headers=headers).get_json()["plan"]
    assert read["totals"] == plan["totals"] and by_slot(read) == by_slot(plan)
    breakfast = next(m for m in read["meals"] if m["slot"] == "kahvalti")
    assert breakfast["loggable"] is False
    logged = native.post(PLAN + "/meals/%s/log" % breakfast["id"], headers=dict(
        headers, **{"If-Match": quoted(read["revision"]), "Idempotency-Key": "k-fn205-2"}))
    assert logged.status_code == 422
    assert logged.get_json()["error"]["code"] == "PLANNED_MEAL_NOT_LOGGABLE"
    assert MealLog.query.filter_by(user_id=user.id).count() == 0


def test_ir_p2_saved_energy_only_meal_is_never_logged_with_zero_macros(
        app, native, bearer, make_user, no_provider):
    """IR_PATH_A_01 P2 on 9ae6b5e2: a saved meal at 300 kcal with P/K/Y all 0
    was loggable, writing fabricated zero macros into the ledger."""
    user = make_user("fn205-ir-p2")
    row = save_plan_row(user.id, document={
        "kahvalti": meal(["Yulaf ezmesi - 80g"], 300, 0, 0, 0),
        "ogle": meal(["Tavuk göğsü - 150g"], 250, 46, 0, 5)})
    before = row.plan_data
    headers = bearer(user)
    plan = native.get(PLAN, headers=headers).get_json()["plan"]
    meals = {m["slot"]: m for m in plan["meals"]}
    assert meals["kahvalti"]["nutrition"]["energy_kcal"] == 300
    assert meals["kahvalti"]["loggable"] is False
    assert meals["ogle"]["loggable"] is True and meals["ogle"]["nutrition"]["carbohydrate_g"] == 0
    response = native.post(PLAN + "/meals/%s/log" % meals["kahvalti"]["id"], headers=dict(
        headers, **{"If-Match": quoted(plan["revision"]), "Idempotency-Key": "k-fn205-ir-p2"}))
    assert response.status_code == 422
    assert response.get_json()["error"]["code"] == "PLANNED_MEAL_NOT_LOGGABLE"
    assert MealLog.query.filter_by(user_id=user.id).count() == 0
    assert NutritionPlan.query.filter_by(user_id=user.id).one().plan_data == before
