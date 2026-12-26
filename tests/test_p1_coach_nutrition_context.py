"""P1 (founder GO 2026-12-23): Coach sees today's qualified logged meals.

Before this fix the founder's exact question never read the diary, and a meal
logged from the owner's AI nutrition plan was withheld. The provenance rule is
positive evidence only: a plan saved from a verified server proposal carries a
signed lineage, and only a meal logged from such a plan is readable, labelled
as an estimate. The ``ai_plan`` source label alone never qualifies.
"""
import json
import re
import unicodedata
from datetime import timedelta

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.models import MealLog, MealLogRetainedTotal, NutritionPlan
from app.services import ai_coach, coach_privacy, context_builder, provider_retention
from app.services.coach_nutrition_diary import nutrition_diary
from app.services.mobile_log_food import log_food, parse_command
from app.services.nutrition_native import tokens
from app.timeutil import app_today

from nutrition_pr7_support import (  # noqa: F401  (pytest fixtures)
    bearer, native, no_provider, quoted, save_plan_row, set_target,
)
from test_adaptive_coach_foundation_b1 import coach_read_scope  # noqa: F401
from test_nutrition_vnext_pr7_native_plan import (  # noqa: F401
    PLAN, _proposals, generator, save,
)

FOUNDER_QUESTION = ("Akşam arkadaşlarımla restorana gideceğim. Bugünkü beslenmeme "
                    "göre nasıl bir öğün tercih etmeliyim?")

# At least one sentence per alternative of the rule.
DIARY_QUESTIONS = (
    FOUNDER_QUESTION,
    "Bugün kaç kalori aldım?", "Kaç kalorim kaldı?", "Kaç gram proteinim kaldı?",
    "Bugün ne yedim?", "Bugün yediklerime göre akşam ne yemeliyim?",
    "Bugün yediğim öğünler yeterli mi?", "Bugünkü öğünlerimi görüyor musun?",
    "Bugünkü kalorime bak", "Kalan makrolarım ne?", "Beslenme günlüğüme bakar mısın?",
    "Yemek günlüğümde ne var?", "Bugün ne kadar protein aldım?", "Bugün kaç gram yağ aldım?",
    "Bugün tükettiklerimi değerlendir", "Bugün çok kalori tükettim", "Aldığım kaloriler fazla mı?",
    "Dünkü öğünlerim nasıldı?", "Beslenmeme göre ne önerirsin?", "Beslenmemi değerlendir",
    "Bugün içtiklerim çok mu kalorili?",
    "BUGÜN NE YEDİM?", "BUGÜN KAÇ KALORİ ALDIM?", "bugun kac kalori aldim", "ogunlerime bak",
    "What have I eaten today?", "What did I eat yesterday?",
    "I ate two eggs, what should I have for dinner?",
    "Based on what I ate today, what should I order?", "I consumed too much today, what now?",
    "I’ve eaten a lot, what now?", "How many calories have I had today?",
    "How much protein have I had today?", "How many calories did I get today?",
    "Based on my nutrition today what should I order?",
    "How many calories do I have left today?", "What are my remaining macros?",
    "What should I have for dinner based on today's nutrition?", "How are my macros?",
    "I logged 3 meals today, how am I doing?", "I logged all my food", "Do I eat enough protein?",
    "How many calories do I eat a day?", "Check my meal log", "Kaç kalori hakkım kaldı?",
    "Bugün kalorimi aştım mı?", "Makrolarım nasıl?", "Bugün nasıl beslendim?",
    "Dün nasıl beslendim?", "Kalorim ne durumda?", "Proteinimi tamamladım mı?",
    unicodedata.normalize("NFD", FOUNDER_QUESTION),
    "Look at the meals I logged", "I logged my lunch, is it enough?", "Check my food diary",
)
GENERAL_QUESTIONS = (
    "Protein nedir?", "Kalorimetre nedir?", "Nasıl beslenmeliyim?", "Nasıl beslenmem gerekiyor?",
    "Nasıl beslenmemi önerirsin?", "Yulaf kaç kalori?", "Günlük kalorim ne olmalı?",
    "Kalorimi nasıl hesaplarım?", "Beslenme planımı göster", "Bugünkü beslenme planım ne?",
    "Bugünkü beslenme programım ne?", "Bugünkü kalori hedefim ne?", "Bu ay 2 kilo aldım",
    "Show my meal plan", "What's my meal plan?", "What are my macro targets?",
    "What's my calories goal?", "Show today's meal plan", "What is protein?",
    "What should my calories be?", "What should my macros be?", "Makrolarım nasıl olmalı?",
    "Makrolarım nasıl hesaplanır?",
    "I logged my workout", "I logged 3 sets", "Bench press setlerim nasıl?", "Merhaba", "", None,
)


@pytest.fixture
def coach_context(coach_read_scope):  # noqa: F811
    def read(user_id, question, handoff=None):
        with coach_read_scope(user_id):
            return context_builder.fetch_coach_context(user_id, question, "tr", handoff)
    return read


def diary_block(context):
    match = re.search(r"\[NUTRITION DIARY\]([^\n]*)\n([^\n]*)", context)
    return (match.group(1), json.loads(match.group(2))) if match else None


@pytest.fixture
def planned(app, native, bearer, make_user, generator, synthetic_ai_layer):  # noqa: F811
    """An owner whose plan was saved through the real signed-proposal route."""
    user = make_user("p1-planned")
    set_target(user.id)
    headers = bearer(user)
    saved = save(native, headers, _proposals(native, headers)[0], if_none_match="*")
    assert saved.status_code == 200, saved.get_data(as_text=True)
    return user.id, headers


def planned_facts(native, headers, index=0):
    """What the saved plan states for one meal: the server made these numbers."""
    facts = native.get(PLAN, headers=headers).get_json()["plan"]["meals"][index]["nutrition"]
    values = tuple(facts[key] for key in (
        "energy_kcal", "protein_g", "carbohydrate_g", "fat_g"))
    assert all(value > 0 for value in values)
    return values


def log_planned(native, headers, index=0, key="p1-planned-key-1"):
    plan = native.get(PLAN, headers=headers).get_json()["plan"]
    response = native.post(
        f"{PLAN}/meals/{plan['meals'][index]['id']}/log",
        headers={**headers, "If-Match": quoted(plan["revision"]), "Idempotency-Key": key})
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()["meal"]


def typed(user_id, key="p1-typed-key-01", kind="manual_entered", name="Typed", kcal=300):
    return log_food(user_id, key, parse_command({
        "kind": kind, "description": name, "nutrition": {
            "energy_kcal": kcal, "protein_g": 20, "carbohydrate_g": 10, "fat_g": 5}}))[0]


# ── intent ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("question", DIARY_QUESTIONS)
def test_a_question_about_the_owners_intake_requests_the_diary(question):
    assert coach_privacy.diary_requested(question)
    assert "nutrition" in coach_privacy.context_operations(question)


@pytest.mark.parametrize("question", GENERAL_QUESTIONS)
def test_a_general_question_does_not_read_the_diary(question):
    assert not coach_privacy.diary_requested(question)


def test_diary_intent_selects_nutrition_even_when_no_topic_word_does(monkeypatch):
    """The rule selects its own topic, so the two can never disagree again."""
    monkeypatch.setitem(coach_privacy._CONTEXT_RULES, "nutrition", r"(?!)")
    for question in DIARY_QUESTIONS:
        assert "nutrition" in coach_privacy.context_operations(question)
    assert "nutrition" not in coach_privacy.context_operations("Protein nedir?")


@pytest.mark.parametrize("question,offsets", [
    (FOUNDER_QUESTION, [0]), ("Dünkü öğünlerim nasıldı?", [1]),
    ("DÜNKÜ ÖĞÜNLERİM NASILDI?", [1]), ("dun ne yedim", [1]),
    ("Dünkü ve bugünkü öğünlerimi karşılaştır", [0, 1]),
    ("Son 7 gün yediklerim", list(range(7))),
])
def test_the_named_day_is_the_day_read(make_user, coach_context, question, offsets):
    user_id = make_user("p1-days").id
    _, days = diary_block(coach_context(user_id, question))
    assert [day["day"] for day in days] == [
        (app_today() - timedelta(days=offset)).isoformat() for offset in offsets]


# ── the founder's scenario, through the real routes ─────────────────────────

def test_founder_question_sees_meals_logged_from_the_ai_plan(native, planned, coach_context):
    user_id, headers = planned
    log_planned(native, headers, 0, "p1-planned-key-1")
    log_planned(native, headers, 1, "p1-planned-key-2")

    header, (day,) = diary_block(coach_context(user_id, FOUNDER_QUESTION))
    assert "AI nutrition plan" in header and "estimates" in header
    assert day["status"] == "available" and day["totals_estimated"] is True
    totals = [sum(pair) for pair in zip(*(planned_facts(native, headers, i) for i in (0, 1)))]
    assert day["logged_totals"] == dict(zip(
        ("calories", "protein_g", "carbs_g", "fat_g"), map(pytest.approx, totals)))
    assert [entry["estimated"] for entry in day["entries"]] == [True, True]


def test_no_food_name_or_provenance_mark_reaches_the_context(native, planned, coach_context):
    user_id, headers = planned
    log_planned(native, headers)
    block = json.dumps(diary_block(coach_context(user_id, FOUNDER_QUESTION)), ensure_ascii=False)
    for private in ("Yumurta", "origin", "ai_plan_estimate", "lineage"):
        assert private not in block


def test_typed_and_planned_meals_combine_and_only_the_estimate_is_labelled(
        native, planned, coach_context):
    user_id, headers = planned
    log_planned(native, headers)
    typed(user_id)
    _, (day,) = diary_block(coach_context(user_id, FOUNDER_QUESTION))
    assert day["status"] == "available" and day["totals_estimated"] is True
    assert day["logged_totals"]["calories"] == planned_facts(native, headers)[0] + 300
    assert sorted("estimated" in entry for entry in day["entries"]) == [False, True]


def test_a_typed_only_day_is_not_called_an_estimate(make_user, coach_context):
    user_id = make_user("p1-typed").id
    typed(user_id)
    assert "estimate" not in diary_block(coach_context(user_id, FOUNDER_QUESTION))[0]
    day = nutrition_diary(user_id, app_today())
    assert day["status"] == "available"
    assert "totals_estimated" not in day and "estimated" not in day["entries"][0]


# ── provenance: positive evidence only ──────────────────────────────────────

def test_a_plan_without_the_signed_lineage_still_logs_but_is_withheld(
        native, bearer, make_user):  # noqa: F811
    user = make_user("p1-legacy")
    user_id, headers = user.id, bearer(user)
    save_plan_row(user_id)  # an ordinary opaque lineage, like every migrated plan
    assert NutritionPlan.query.filter_by(user_id=user_id).one().lineage_id
    log_planned(native, headers)
    assert MealLog.query.filter_by(user_id=user_id).one().provider_items is None
    assert nutrition_diary(user_id, app_today()) == {
        "day": app_today().isoformat(), "status": "unavailable", "entries": []}


def test_another_owners_signed_lineage_proves_nothing(
        app, native, planned, bearer, make_user):  # noqa: F811
    source_id, _ = planned
    copied = NutritionPlan.query.filter_by(user_id=source_id).one().lineage_id
    user = make_user("p1-copied")
    user_id, headers = user.id, bearer(user)
    save_plan_row(user_id).lineage_id = copied
    db.session.commit()
    log_planned(native, headers)
    assert nutrition_diary(user_id, app_today())["status"] == "unavailable"


def test_lineage_proof_is_owner_bound_keyed_and_fits_the_column():
    lineage = tokens.issue_ai_plan_lineage("secret", 7)
    assert len(lineage) <= 64 and lineage != tokens.issue_ai_plan_lineage("secret", 7)
    assert tokens.is_ai_plan_lineage("secret", 7, lineage)
    flipped = ("A" if lineage[0] != "A" else "B") + lineage[1:]
    for secret, owner, value in (
            ("secret", 8, lineage), ("other", 7, lineage), ("secret", 7, flipped),
            ("secret", 7, lineage[:-1]), ("secret", 7, lineage[:22]), ("secret", 7, ""),
            ("secret", 7, None), ("secret", 7, "ş" + lineage[1:]), ("secret", 7, 5)):
        assert not tokens.is_ai_plan_lineage(secret, owner, value)


@pytest.mark.parametrize("source,items", [
    ("ai_plan", None),  # the retired web quick-add, and rows logged before this fix
    ("ai_plan", []), ("ai_plan", [{"origin": "other"}]),
    ("search", MealLog.plan_estimate_items()), ("barcode", MealLog.plan_estimate_items()),
    ("menu_estimated", MealLog.plan_estimate_items()), ("coach", MealLog.plan_estimate_items()),
    ("manual", MealLog.plan_estimate_items()),
    ("search", None), ("barcode", None), ("menu_estimated", None), ("coach", None),
    ("diary", None), ("manual", None),
])
def test_every_other_row_stays_withheld_and_removes_the_day_total(make_user, source, items):
    user_id = make_user("p1-other").id
    db.session.add(MealLog(
        user_id=user_id, ogun="Öğle", yemekler="X", kalori=893, protein=9, karb=9, yag=9,
        tarih=app_today().isoformat(), source=source,
        provider_items=sa.null() if items is None else items))
    db.session.commit()
    typed(user_id)
    day = nutrition_diary(user_id, app_today())
    assert day["status"] == "unavailable" and "logged_totals" not in day
    assert "893" not in json.dumps(day) and len(day["entries"]) == 1


def test_provider_timestamps_disqualify_even_a_marked_row(native, planned):
    user_id, headers = planned
    log_planned(native, headers)
    row = MealLog.query.filter_by(user_id=user_id).one()
    row.provider_acquired_at = provider_retention.utcnow()
    db.session.commit()
    assert nutrition_diary(user_id, app_today())["entries"] == []


def test_retained_provider_totals_still_withhold_the_day(native, planned):
    user_id, headers = planned
    log_planned(native, headers)
    db.session.add(MealLogRetainedTotal(
        user_id=user_id, tarih=app_today().isoformat(), energy_kcal=891, item_count=1))
    db.session.commit()
    day = nutrition_diary(user_id, app_today())
    assert day["status"] == "unavailable" and "logged_totals" not in day


def test_repeating_a_planned_meal_never_becomes_user_entered(native, planned):
    user_id, headers = planned
    meal = log_planned(native, headers)
    facts = meal["nutrition"]
    for key, kind in (("p1-repeat-key-1", "manual"), ("p1-repeat-key-2", "manual_entered")):
        row, _ = log_food(user_id, key, parse_command({
            "kind": kind, "description": meal["description"], "nutrition": facts}))
        assert row.provider_items is None


def test_the_calorie_metric_tool_stays_closed(native, planned):
    user_id, headers = planned
    log_planned(native, headers)
    answer = json.loads(ai_coach._tool_query_fitx_metrics(user_id, "calories", "today"))
    assert answer["status"] == "unsupported" and "value" not in answer


# ── the mark changes nothing else ───────────────────────────────────────────

def test_the_marked_row_reads_deletes_and_replays_as_before(native, planned):
    user_id, headers = planned
    meal = log_planned(native, headers)
    row = MealLog.query.filter_by(user_id=user_id).one()
    assert not provider_retention.is_due(row)
    assert provider_retention.editable_portion(row) is None
    assert provider_retention.display(row)[1] == planned_facts(native, headers)
    diary = native.get("/api/v1/nutrition/diary/today", headers=headers).get_json()
    assert [entry["id"] for entry in diary["meals"]] == [meal["id"]]
    assert "origin" not in json.dumps(diary)
    gone = native.delete(f"/api/v1/nutrition/logs/{meal['id']}",
                         headers={**headers, "If-Match": quoted(meal["revision"])})
    assert gone.status_code in (200, 204)
    assert MealLog.query.filter_by(user_id=user_id).count() == 0


def test_existing_plans_and_meals_are_never_rewritten_or_attested(
        native, bearer, make_user, coach_context):  # noqa: F811
    """Founder 2026-12-23: preserve them; no retroactive proof, no regeneration."""
    user = make_user("p1-existing")
    user_id, headers = user.id, bearer(user)
    save_plan_row(user_id)
    db.session.add(MealLog(
        user_id=user_id, ogun="Öğle", yemekler="Old meal", kalori=500, protein=30, karb=40,
        yag=10, tarih=app_today().isoformat(), source="ai_plan"))
    db.session.commit()

    def stored():
        db.session.expire_all()
        plan = NutritionPlan.query.filter_by(user_id=user_id).one()
        meal = MealLog.query.filter_by(user_id=user_id, yemekler="Old meal").one()
        return [{column.name: getattr(row, column.name) for column in row.__table__.columns}
                for row in (plan, meal)]

    before = stored()
    log_planned(native, headers)
    context = coach_context(user_id, FOUNDER_QUESTION)
    assert stored() == before
    assert diary_block(context)[1][0]["status"] == "unavailable"
    plan = native.get(PLAN, headers=headers).get_json()["plan"]
    assert plan["state"] == "active" and plan["meals"]
    diary = native.get("/api/v1/nutrition/diary/today", headers=headers).get_json()
    assert len(diary["meals"]) == 2
