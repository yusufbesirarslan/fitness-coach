"""Route tests for the nutrition blueprint (app/blueprints/nutrition/).

Beslenme günlüğü (porsiyon/gram matematiği, upsert, loglama), plan kaydetme,
plandan hızlı ekleme, AI'lı öğün loglama (fitness sözlüğü normalizasyonu ve
override yolu dahil) ve plan üretimi — LLM mock'lu.

Not: blueprint artık paket; AI yardımcıları alt-modüllerde yaşar
(_openai_chat → meallog, _heavy_chat → plan), monkeypatch'ler oraya hedeflenir.

    python -m pytest tests/test_nutrition_routes.py -v
"""
import json

import pytest

from nutrition_plan_support import model_answer

from app.blueprints import nutrition as nutrition_bp
from app.blueprints.nutrition.diary import _claim_diary_meal
from app.blueprints.nutrition import meallog as nutrition_meallog
from app.blueprints.nutrition import plan as nutrition_plan
from app.extensions import db
from app.timeutil import day_key
from app.models import CustomMeal, CustomMealItem, MealLog, NutritionPlan, UserSession
from app.services import mobile_food_discovery


# D-B2: these tests qualify provider-backed persistence MECHANICS for the day a
# written FatSecret retention permission exists; the launch hold is tested in
# tests/test_fatsecret_provider_persistence_hold.py.
pytestmark = pytest.mark.usefixtures("provider_persistence_permitted")


@pytest.fixture
def diary_provider(monkeypatch):
    servings = {
        "s1": ("1 adet", 60, 90, 7, 0.6, 6.3),
        "s9": ("1 tabak", 150, 195, 4, 42, 0.5),
    }

    def resolve(food_id):
        resolve.calls.append(food_id)
        return {
            "provider": "fatsecret", "food_id": food_id,
            "name": "Provider food", "brand": "",
            "servings": [{
                "serving_id": sid, "description": values[0],
                "metric_mass": {"amount": values[1], "unit": "g"},
                "nutrition": dict(zip(
                    ("energy_kcal", "protein_g", "carbohydrate_g", "fat_g"),
                    values[2:])),
                "nutrition_per_100g": dict(zip(
                    ("energy_kcal", "protein_g", "carbohydrate_g", "fat_g"),
                    (value * 100 / values[1] for value in values[2:]))),
            } for sid, values in servings.items()],
        }

    resolve.calls = []
    monkeypatch.setattr(mobile_food_discovery, "servings", resolve)
    return resolve


# ---------------------------------------------------------------------------
# Plan kaydet / aktif plan / hızlı ekleme
# ---------------------------------------------------------------------------

def _seed_legacy_plan(user_id, document):
    """Persist a plan document WITHOUT going through the save route.

    F2 gave /nutrition-plan/save a closed schema, so a malformed document can
    no longer be written over HTTP. Rows written before that boundary existed
    are still in the database, so the read paths must stay exactly as tolerant
    as they were — which is what these tests cover. Seeding directly is the
    only honest way to keep covering it; routing through the save route would
    leave the test passing because nothing was stored at all.
    """
    db.session.add(NutritionPlan(
        user_id=user_id, plan_data=json.dumps(document), score=8.0))
    db.session.commit()

@pytest.mark.usefixtures("legacy_browser_plan_saves")
def test_save_plan_replaces_previous(client, auth_user):
    first = {"ogle": {"yemekler": ["Tavuk - 150g"], "kalori": 380}}
    second = {"ogle": {"yemekler": ["Somon - 150g"], "kalori": 420}}
    assert client.post("/nutrition-plan/save", json={}).status_code == 400
    # F2: an unrecognised document is refused rather than stored.
    assert client.post("/nutrition-plan/save",
                       json={"plan": {"v": 1}, "score": 6.0}).status_code == 400
    client.post("/nutrition-plan/save", json={"plan": first, "score": 6.0})
    client.post("/nutrition-plan/save", json={"plan": second, "score": 7.0})
    plans = NutritionPlan.query.filter_by(user_id=auth_user.id).all()
    assert len(plans) == 1
    assert json.loads(plans[0].plan_data) == second


@pytest.mark.usefixtures("legacy_browser_plan_saves")
def test_active_plan_roundtrip(client, auth_user):
    plan = {"isim": "Plan A", "ogle": {"yemekler": ["Tavuk - 150g"], "kalori": 380}}
    assert client.get("/nutrition-plan/active").get_json() == {"exists": False}
    client.post("/nutrition-plan/save", json={"plan": plan, "score": 8.0})
    body = client.get("/nutrition-plan/active").get_json()
    assert body["exists"] is True and body["plan"] == plan


@pytest.mark.usefixtures("legacy_browser_plan_saves")
def test_quick_add_meal(client, auth_user):
    assert client.post("/api/quick-add-meal",
                       json={"meal_key": "brunch"}).status_code == 400   # geçersiz anahtar
    assert client.post("/api/quick-add-meal",
                       json={"meal_key": "ogle"}).status_code == 404     # plan yok

    plan = {"ogle": {"yemekler": ["Tavuk - 150g", "Pirinç - 100g"],
                     "kalori": 380, "protein": 48, "karb": 28, "yag": 5}}
    client.post("/nutrition-plan/save", json={"plan": plan, "score": 8.0})

    assert client.post("/api/quick-add-meal",
                       json={"meal_key": "aksam"}).status_code == 404    # planda tanımsız

    body = client.post("/api/quick-add-meal", json={"meal_key": "ogle"}).get_json()
    assert body["nutrients"]["kalori"] == 380.0
    entry = MealLog.query.filter_by(user_id=auth_user.id).one()
    assert entry.source == "ai_plan"
    assert entry.ogun == "Öğle"


@pytest.mark.usefixtures("legacy_browser_plan_saves")
def test_quick_add_meal_handles_malformed_plan(client, auth_user):
    # A4: LLM planı sayısal-olmayan makro / liste-olmayan yemekler içerebilir →
    # 500 yerine güvenli değerlerle eklenmeli. F2'den beri bu belge save
    # rotasından GEÇEMEZ; premise legacy satırdır, o yüzden doğrudan yazılır.
    plan = {"ogle": {"yemekler": "Tek string yemek", "kalori": "400 kcal",
                     "protein": None, "karb": 30, "yag": 5}}
    assert client.post("/nutrition-plan/save",
                       json={"plan": plan, "score": 8.0}).status_code == 400
    _seed_legacy_plan(auth_user.id, plan)
    resp = client.post("/api/quick-add-meal", json={"meal_key": "ogle"})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["nutrients"]["kalori"] == 0      # "400 kcal" → güvenli 0
    assert body["nutrients"]["karb"] == 30.0
    entry = MealLog.query.filter_by(user_id=auth_user.id).one()
    assert entry.yemekler == "Tek string yemek"  # str → tek elemanlı listeye indirildi


@pytest.mark.usefixtures("legacy_browser_plan_saves")
def test_quick_add_meal_empty_meal_dict_rejected(client, auth_user):
    # A4: boş öğün ({}) 0-makro satır yazmamalı — eski `if not meal` davranışı korunur.
    # Legacy satır olarak yazılır: aksi halde plan HİÇ kaydedilmediği için 404
    # "plan yok"tan gelir ve test boş öğün kuralını sınamamış olur.
    assert client.post("/nutrition-plan/save",
                       json={"plan": {"ogle": {}}, "score": 8.0}).status_code == 400
    _seed_legacy_plan(auth_user.id, {"ogle": {}})
    assert client.post("/api/quick-add-meal", json={"meal_key": "ogle"}).status_code == 404
    assert MealLog.query.filter_by(user_id=auth_user.id).count() == 0


@pytest.mark.usefixtures("legacy_browser_plan_saves")
def test_quick_add_meal_floors_negative_macros(client, auth_user):
    plan = {"ogle": {"yemekler": ["Hatalı plan"], "kalori": -50,
                     "protein": -5, "karb": -2, "yag": -1}}
    # F2 negatif makroyu artık save'de reddeder; taban alma kuralı legacy
    # satırlar için hâlâ geçerli olmalı.
    assert client.post("/nutrition-plan/save",
                       json={"plan": plan, "score": 8.0}).status_code == 400
    _seed_legacy_plan(auth_user.id, plan)
    response = client.post("/api/quick-add-meal", json={"meal_key": "ogle"})
    assert response.status_code == 200
    assert response.get_json()["nutrients"] == {
        "kalori": 0, "protein": 0, "karb": 0, "yag": 0,
    }


# ---------------------------------------------------------------------------
# Günlük (diary) — öğün oluşturma + besin matematiği
# ---------------------------------------------------------------------------

def test_diary_create_meal_upserts(client, auth_user):
    assert client.post("/api/diary/meal",
                       json={"meal_name": "Brunch"}).status_code == 400
    first = client.post("/api/diary/meal", json={"meal_name": "Kahvaltı"}).get_json()
    assert first["exists"] is False
    again = client.post("/api/diary/meal", json={"meal_name": "Kahvaltı"}).get_json()
    assert again == {"meal_id": first["meal_id"], "exists": True}


def test_diary_create_meal_ignores_client_date(client, auth_user):
    body = client.post("/api/diary/meal", json={
        "meal_name": "Kahvalt\u0131",
        "date_key": "2099-01-01",
    }).get_json()

    meal = db.session.get(CustomMeal, body["meal_id"])
    assert meal.date_key == day_key()


def test_diary_create_meal_race_returns_existing(client, auth_user, monkeypatch):
    """İki eşzamanlı POST aynı (user, meal_name, date_key) için existence-check'i
    aşıp ikisi de INSERT denerse, ikincisi uq_custom_meal_day'i ihlal eder. Bu
    IntegrityError 500 yerine yakalanmalı: rollback + re-query → mevcut satır."""
    from app.blueprints.nutrition import diary as diary_mod

    first = client.post("/api/diary/meal", json={"meal_name": "Akşam"}).get_json()
    assert first["exists"] is False

    # Yarışı simüle et: bir sonraki istekte ilk existence-check None görsün (sanki
    # eşzamanlı istek henüz commit etmedi); INSERT ise uq ihlaliyle patlasın.
    real_query = diary_mod.CustomMeal.query
    state = {"first_check": True}

    class _RaceQuery:
        def filter_by(self, **kw):
            real = real_query.filter_by(**kw)
            if state["first_check"]:
                state["first_check"] = False
                class _Miss:
                    def first(self_inner):
                        return None
                return _Miss()
            return real

    monkeypatch.setattr(diary_mod.CustomMeal, "query", _RaceQuery())

    resp = client.post("/api/diary/meal", json={"meal_name": "Akşam"})
    assert resp.status_code == 200
    assert resp.get_json() == {"meal_id": first["meal_id"], "exists": True}


@pytest.fixture
def meal_id(client, auth_user):
    return client.post("/api/diary/meal", json={"meal_name": "Öğle"}).get_json()["meal_id"]


def test_claim_diary_meal_only_succeeds_once(auth_user, meal_id):
    assert _claim_diary_meal(meal_id, auth_user.id) == 1
    assert _claim_diary_meal(meal_id, auth_user.id) == 0


def test_diary_add_item_requires_name(client, meal_id):
    response = client.post(f"/api/diary/meal/{meal_id}/item", json={})
    assert response.status_code == 400


@pytest.mark.parametrize("identity", [
    {"fatsecret_food_id": "f1"},
    {"serving_id": "s1"},
])
def test_diary_add_item_partial_provider_identity_fails_closed(
        client, meal_id, identity):
    # PR3B: provider-backed commands require the complete food + serving pair;
    # neither incomplete half may fall back to caller-owned manual nutrition.
    response = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "Hile", **identity, "serving_quantity": 1,
        "serving_calories": 100, "serving_protein": 5,
        "metric_serving_amount": -50,
        "per_100g": {"calories": 100, "protein": 5}})
    assert response.status_code == 400
    assert CustomMealItem.query.filter_by(custom_meal_id=meal_id).count() == 0


def test_diary_add_item_ignores_negative_caller_serving_macros(
        client, meal_id, diary_provider):
    # B6: negatif per-serving makrolar (serving_calories/protein/...) eskiden
    # kırpılmadan CustomMealItem'a ve oradan MealLog'a sızıp günlük toplamları
    # aşağı çekiyordu. Artık tüm makrolar ≥0'a taban yapılır.
    body = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "Hile", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": 2,
        "metric_serving_amount": 100,
        "serving_calories": -500, "serving_protein": -30,
        "serving_carbs": -20, "serving_fat": -10,
    }).get_json()
    assert body["calories"] == 180
    assert body["protein"] == 14
    item = db.session.get(CustomMealItem, body["item_id"])
    assert item.calories >= 0 and item.grams >= 0


def test_diary_add_item_negative_grams_branch_floored(client, meal_id):
    # B6: gram bazlı dalda negatif grams / negatif per_100g de MealLog'u
    # bozabiliyordu. Makrolar ≥0'a kısılmalı.
    body = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "Hile2", "grams": -200,
        "per_100g": {"calories": 130, "protein": 2.7, "carbs": 28, "fat": 0.3},
    }).get_json()
    assert body["calories"] >= 0
    assert body["protein"] >= 0
    item = db.session.get(CustomMealItem, body["item_id"])
    assert item.grams >= 0


def test_diary_add_item_ignores_absurd_caller_macros(
        client, meal_id, diary_provider):
    # H1: diary hattı eskiden YALNIZCA negatifleri 0'a çekiyordu; üst fiziksel-
    # tavan yoktu, istemci serving_calories: 90000 değerini doğrudan CustomMealItem'a
    # ve oradan kanonik MealLog'a sızdırabiliyordu. Artık clamp_serving_macros ile
    # diğer tüm ingest hatlarıyla aynı fiziksel sınırlara kısılır. Makrolar sıfır
    # olduğundan Atwater düzeltmesi desteklenmeyen kaloriyi de sıfıra indirir.
    body = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "Hile", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": 1,
        "metric_serving_amount": 100,
        "serving_calories": 90000, "serving_protein": 0,
        "serving_carbs": 0, "serving_fat": 0,
    }).get_json()
    assert body["calories"] == 90
    item = db.session.get(CustomMealItem, body["item_id"])
    assert item.calories == 90


def test_diary_update_manual_item_cannot_become_partial_provider(client, meal_id):
    # H1: güncelleme yolu da kısar — makul bir öğeyi sonradan 90000 kcal'lik bir
    # serving'e PATCH etmek tavanı aşamaz.
    item_id = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "yumurta", "grams": 100,
        "per_100g": {"calories": 150, "protein": 12, "carbs": 1, "fat": 10},
    }).get_json()["item_id"]
    body = client.patch(f"/api/diary/item/{item_id}", json={
        "serving_id": "s9", "serving_quantity": 1, "metric_serving_amount": 100,
        "serving_calories": 90000, "serving_protein": 0,
        "serving_carbs": 0, "serving_fat": 0,
    }).get_json()
    assert body["error"] == "invalid_serving"


# ---------------------------------------------------------------------------
# PR3B remediation - the single fail-closed diary transport boundary (N2)
#
# The diary POST/PATCH transport must apply the SAME typed policy the canonical
# LogFood parser applies, and must apply it BEFORE it chooses the manual or
# provider branch and BEFORE any provider network I/O. Three ways it did not:
#
#   P1-01  PATCH derived provider identity only from the stored row, so a
#          request claiming `fatsecret_food_id` on a manual item silently fell
#          through to a caller-authoritative manual update and returned 200.
#   P1-02  `data.get("serving_quantity")` made an omitted field and a present
#          JSON `null` indistinguishable, so a malformed command became a
#          plausible one-serving default and produced durable provider staging.
#   P2-01  Provider identities were unbounded in transport, so an oversized id
#          reached the provider and could only fail at the String(50) INSERT.
# ---------------------------------------------------------------------------

_ITEM_COLUMNS = (
    "food_name", "grams", "calories", "protein", "carbs", "fat",
    "fatsecret_food_id", "serving_id", "serving_description",
    "serving_quantity", "per_100g_calories", "per_100g_protein",
    "per_100g_carbs", "per_100g_fat",
)


def _item_row(item_id):
    """Every persisted field of one staging item, for no-durable-effect asserts."""
    db.session.expire_all()
    item = db.session.get(CustomMealItem, item_id)
    return tuple(getattr(item, name) for name in _ITEM_COLUMNS)


def _manual_item(client, meal_id):
    return client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "yumurta", "grams": 100,
        "per_100g": {"calories": 150, "protein": 12, "carbs": 1, "fat": 10},
    }).get_json()["item_id"]


def _provider_item(client, meal_id):
    return client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "caller", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": 1,
    }).get_json()["item_id"]


def test_diary_update_manual_item_rejects_request_provider_food_id(
        client, meal_id, diary_provider):
    """P1-01: a request-claimed food id is never answered as a manual update.

    The stored row is manual, so the old branch selection ignored the request's
    `fatsecret_food_id` entirely and performed a caller-authoritative manual
    write underneath an explicit provider claim - the ambiguous 200 the
    documented fail-closed boundary forbids.
    """
    item_id = _manual_item(client, meal_id)
    before = _item_row(item_id)

    response = client.patch(f"/api/diary/item/{item_id}", json={
        "fatsecret_food_id": "f1", "grams": 250,
        "per_100g": {"calories": 900, "protein": 90, "carbs": 5, "fat": 5},
    })

    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_serving"
    assert _item_row(item_id) == before
    assert diary_provider.calls == []


def test_diary_update_provider_item_rejects_request_food_identity(
        client, meal_id, diary_provider):
    """P1-01: identity conversion is not a PATCH concern on a provider item.

    Serving and quantity are the only selections this transport owns; the food
    identity is server-stored. A request-supplied id - matching or not - is an
    attempted identity conversion, so it fails closed instead of being ignored.
    """
    item_id = _provider_item(client, meal_id)
    diary_provider.calls.clear()
    before = _item_row(item_id)

    for claimed in ("f1", "f2"):
        response = client.patch(f"/api/diary/item/{item_id}", json={
            "fatsecret_food_id": claimed, "serving_quantity": 2})
        assert response.status_code == 400, claimed
        assert response.get_json()["error"] == "invalid_serving"

    assert _item_row(item_id) == before
    assert diary_provider.calls == []


def test_diary_update_provider_item_still_accepts_serving_and_quantity(
        client, meal_id, diary_provider):
    """P1-01 guard: rejecting request identity must not break real PATCHes."""
    item_id = _provider_item(client, meal_id)
    body = client.patch(f"/api/diary/item/{item_id}", json={
        "serving_id": "s9", "serving_quantity": 2}).get_json()
    assert body["calories"] == 390.0
    item = db.session.get(CustomMealItem, item_id)
    assert item.serving_id == "s9"
    assert item.serving_quantity == 2


@pytest.mark.parametrize(
    "quantity", [None, True, "", [], {}, "abc", "NaN", "Infinity", 0, -1, 1001])
def test_diary_add_item_rejects_malformed_serving_quantity(
        client, meal_id, diary_provider, quantity):
    """P1-02: a malformed quantity is never rehabilitated into a default.

    `None` is the finding's exact shape: `data.get("serving_quantity")` could
    not tell an omitted field from a present JSON `null`, so a malformed
    command produced durable one-serving provider staging.
    """
    response = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "Hile", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": quantity})

    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_serving"
    assert CustomMealItem.query.filter_by(custom_meal_id=meal_id).count() == 0
    assert diary_provider.calls == []


def test_diary_add_item_omitted_serving_quantity_still_defaults_to_one(
        client, meal_id, diary_provider):
    """P1-02 guard: an ABSENT field keeps its documented default. Only a
    present-but-malformed value fails closed - that is the whole distinction."""
    body = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "caller", "fatsecret_food_id": "f1",
        "serving_id": "s1"}).get_json()
    assert body["calories"] == 90.0
    assert db.session.get(CustomMealItem, body["item_id"]).serving_quantity == 1


@pytest.mark.parametrize("quantity", [None, True, "abc", 0, -1, 1001])
def test_diary_update_item_rejects_malformed_serving_quantity(
        client, meal_id, diary_provider, quantity):
    """P1-02: the PATCH quantity carries exactly the same typed policy as POST."""
    item_id = _provider_item(client, meal_id)
    diary_provider.calls.clear()
    before = _item_row(item_id)

    response = client.patch(f"/api/diary/item/{item_id}",
                            json={"serving_quantity": quantity})

    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_serving"
    assert _item_row(item_id) == before
    assert diary_provider.calls == []


def test_diary_update_item_omitted_serving_quantity_keeps_stored_quantity(
        client, meal_id, diary_provider):
    """P1-02 guard: omitting the quantity re-resolves at the STORED quantity."""
    item_id = _provider_item(client, meal_id)
    client.patch(f"/api/diary/item/{item_id}", json={"serving_quantity": 3})
    body = client.patch(f"/api/diary/item/{item_id}",
                        json={"serving_id": "s1"}).get_json()
    assert body["calories"] == 270.0
    assert db.session.get(CustomMealItem, item_id).serving_quantity == 3


@pytest.mark.parametrize("identity", [
    {"fatsecret_food_id": "f" * 129, "serving_id": "s1"},
    {"fatsecret_food_id": "f1", "serving_id": "s" * 129},
    {"fatsecret_food_id": 12345, "serving_id": "s1"},
    {"fatsecret_food_id": "f1", "serving_id": True},
])
def test_diary_add_item_rejects_unbounded_provider_identity(
        client, meal_id, diary_provider, identity):
    """P2-01: identities are typed and bounded BEFORE the provider call.

    An unbounded identity previously reached FatSecret and, had it resolved,
    could only have failed at the String(50) INSERT.
    """
    response = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "Hile", **identity, "serving_quantity": 1})

    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_serving"
    assert CustomMealItem.query.filter_by(custom_meal_id=meal_id).count() == 0
    assert diary_provider.calls == []


def test_diary_provider_identity_is_bounded_by_its_storage_column(
        client, meal_id, diary_provider):
    """P2-01: the canonical 128-char bound is not sufficient on its own here.

    The diary PERSISTS the identity it validates and its columns are narrower
    than the canonical transport bound, so the effective bound is the column's.
    Deriving it from the model is what keeps the two from drifting apart.
    """
    column_limit = CustomMealItem.__table__.c.fatsecret_food_id.type.length
    assert column_limit < 128

    response = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "Hile", "fatsecret_food_id": "f" * (column_limit + 1),
        "serving_id": "s1", "serving_quantity": 1})

    assert response.status_code == 400
    assert diary_provider.calls == []


def test_diary_update_serving_id_is_bounded_before_provider_io(
        client, meal_id, diary_provider):
    """P2-01: the PATCH serving selection is bounded on the same authority."""
    item_id = _provider_item(client, meal_id)
    diary_provider.calls.clear()

    response = client.patch(f"/api/diary/item/{item_id}",
                            json={"serving_id": "s" * 129})

    assert response.status_code == 400
    assert diary_provider.calls == []


def test_diary_add_item_grams_based_scaling(client, meal_id):
    body = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "pirinç", "grams": 200,
        "per_100g": {"calories": 130, "protein": 2.7, "carbs": 28, "fat": 0.3},
    }).get_json()
    assert body["calories"] == 260.0
    assert body["carbs"] == 56.0


def test_diary_add_item_serving_based_math(client, meal_id, diary_provider):
    body = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "yumurta", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": 3,
        "serving_description": "1 adet", "metric_serving_amount": 60,
        "serving_calories": 90, "serving_protein": 7,
        "serving_carbs": 0.6, "serving_fat": 6.3,
    }).get_json()
    assert body["calories"] == 270.0       # 90 * 3
    item = db.session.get(CustomMealItem, body["item_id"])
    assert item.grams == 180.0             # 60g * 3
    assert item.per_100g_calories == 150.0  # 90/60*100


def test_diary_provider_update_re_resolves_quantity_and_serving(
        client, meal_id, diary_provider):
    item_id = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "caller", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": 1,
    }).get_json()["item_id"]
    assert diary_provider.calls == ["f1"]

    quantity = client.patch(f"/api/diary/item/{item_id}", json={
        "serving_quantity": 2, "serving_calories": 999,
    })
    assert quantity.status_code == 200
    assert quantity.get_json()["calories"] == 180
    assert diary_provider.calls == ["f1", "f1"]

    serving = client.patch(f"/api/diary/item/{item_id}", json={
        "serving_id": "s9", "serving_quantity": 1,
        "serving_calories": 999,
    })
    assert serving.status_code == 200
    assert serving.get_json()["calories"] == 195
    assert diary_provider.calls == ["f1", "f1", "f1"]


def test_diary_provider_add_failure_preserves_retryable_meal(
        client, meal_id, monkeypatch):
    def unavailable(_food_id):
        raise RuntimeError("provider down")
    monkeypatch.setattr(mobile_food_discovery, "servings", unavailable)

    response = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "caller", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": 1,
    })

    assert response.status_code == 503
    assert response.get_json()["retryable"] is True
    assert CustomMealItem.query.count() == 0
    assert db.session.get(CustomMeal, meal_id).is_logged is False


def test_diary_commit_re_resolves_legacy_provider_staging(
        client, auth_user, meal_id, diary_provider):
    item = CustomMealItem(
        custom_meal_id=meal_id, food_name="tampered", grams=1,
        calories=999, protein=99, carbs=88, fat=77,
        fatsecret_food_id="f1", serving_id="s1",
        serving_description="tampered", serving_quantity=2,
    )
    db.session.add(item)
    db.session.commit()

    response = client.post(f"/api/diary/meal/{meal_id}/log")

    assert response.status_code == 200
    entry = MealLog.query.filter_by(user_id=auth_user.id, source="diary").one()
    assert (entry.kalori, entry.protein, entry.karb, entry.yag) == (
        180.0, 14.0, 1.2, 12.6)


def test_diary_mixed_manual_provider_commit_uses_each_authority(
        client, auth_user, meal_id, diary_provider):
    client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "manual", "grams": 100,
        "per_100g": {"calories": 50, "protein": 2, "carbs": 3, "fat": 1},
    })
    client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "caller", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": 1,
    })

    assert client.post(f"/api/diary/meal/{meal_id}/log").status_code == 200
    entry = MealLog.query.filter_by(user_id=auth_user.id, source="diary").one()
    assert (entry.kalori, entry.protein, entry.karb, entry.yag) == (
        140.0, 9.0, 3.6, 7.3)


def test_diary_commit_provider_failure_keeps_staging_retryable(
        client, meal_id, diary_provider, monkeypatch):
    client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "caller", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": 1,
    })
    monkeypatch.setattr(
        mobile_food_discovery, "servings",
        lambda _food_id: (_ for _ in ()).throw(RuntimeError("provider down")))

    response = client.post(f"/api/diary/meal/{meal_id}/log")

    assert response.status_code == 503
    assert MealLog.query.count() == 0
    assert db.session.get(CustomMeal, meal_id).is_logged is False
    assert CustomMealItem.query.count() == 1


def test_diary_commit_detects_staging_drift_before_claim(
        client, meal_id, diary_provider, monkeypatch):
    item_id = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "caller", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": 1,
    }).get_json()["item_id"]
    calls = 0

    def resolve_with_race(food_id):
        nonlocal calls
        calls += 1
        if calls == 1:
            row = db.session.get(CustomMealItem, item_id)
            row.serving_quantity = 2
            db.session.commit()
        return diary_provider(food_id)

    monkeypatch.setattr(mobile_food_discovery, "servings", resolve_with_race)

    response = client.post(f"/api/diary/meal/{meal_id}/log")

    assert response.status_code == 409
    assert MealLog.query.count() == 0
    assert db.session.get(CustomMeal, meal_id).is_logged is False


def test_diary_add_item_garbage_per100g_defaults_zero(client, meal_id):
    body = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "bilinmez", "grams": 100, "per_100g": "bozuk"}).get_json()
    assert body["calories"] == 0.0


def test_diary_update_item_manual_branch_rejects_provider_mix(client, meal_id):
    item_id = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "pirinç", "grams": 100,
        "per_100g": {"calories": 130, "protein": 2.7, "carbs": 28, "fat": 0.3},
    }).get_json()["item_id"]

    # 1) gram bazlı güncelleme → per-100g'den yeniden ölçekle
    body = client.patch(f"/api/diary/item/{item_id}", json={"grams": 50}).get_json()
    assert body["calories"] == 65.0

    # 2) porsiyona geçiş (serving_id)
    body = client.patch(f"/api/diary/item/{item_id}", json={
        "serving_id": "s9", "serving_quantity": 2, "metric_serving_amount": 150,
        "serving_calories": 195, "serving_protein": 4, "serving_carbs": 42,
        "serving_fat": 0.5, "serving_description": "1 tabak"}).get_json()
    assert body["error"] == "invalid_serving"


def test_diary_delete_item(client, meal_id):
    item_id = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "x", "grams": 100,
        "per_100g": {"calories": 100}}).get_json()["item_id"]
    assert client.delete(f"/api/diary/item/{item_id}").get_json() == {"deleted": True}
    assert db.session.get(CustomMealItem, item_id) is None


def test_legacy_diary_item_mutations_keep_response_and_logged_lock_contract(
        client, meal_id):
    item_id = client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "pirinÃ§", "grams": 100,
        "per_100g": {
            "calories": 130, "protein": 2.7, "carbs": 28, "fat": 0.3,
        },
    }).get_json()["item_id"]

    updated = client.patch(
        f"/api/diary/item/{item_id}", json={"grams": 50})
    assert updated.status_code == 200
    assert set(updated.get_json()) == {
        "item_id", "grams", "calories", "protein", "carbs", "fat",
    }

    assert client.post(f"/api/diary/meal/{meal_id}/log").status_code == 200
    update_after_log = client.patch(
        f"/api/diary/item/{item_id}", json={"grams": 25})
    delete_after_log = client.delete(f"/api/diary/item/{item_id}")

    assert update_after_log.status_code == 400
    assert delete_after_log.status_code == 400
    assert db.session.get(CustomMealItem, item_id) is not None


def test_diary_log_meal_totals_labels_and_lock(
        client, auth_user, meal_id, diary_provider):
    assert client.post(f"/api/diary/meal/{meal_id}/log").status_code == 400  # boş öğün

    client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "pirinç", "grams": 200,
        "per_100g": {"calories": 130, "protein": 2.7, "carbs": 28, "fat": 0.3}})
    client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "yumurta", "fatsecret_food_id": "f1",
        "serving_id": "s1", "serving_quantity": 2,
        "serving_description": "1 adet", "metric_serving_amount": 60,
        "serving_calories": 90, "serving_protein": 7, "serving_carbs": 0.6,
        "serving_fat": 6.3})

    body = client.post(f"/api/diary/meal/{meal_id}/log").get_json()
    assert body["nutrients"]["kalori"] == 260.0 + 180.0

    entry = MealLog.query.filter_by(user_id=auth_user.id, source="diary").one()
    assert "pirinç (200g)" in entry.yemekler
    assert "Provider food (2x 1 adet)" in entry.yemekler

    # Kilitlendi: tekrar log/ekleme/düzenleme reddedilir.
    assert client.post(f"/api/diary/meal/{meal_id}/log").status_code == 400
    assert MealLog.query.filter_by(user_id=auth_user.id, source="diary").count() == 1
    assert client.post(f"/api/diary/meal/{meal_id}/item",
                       json={"food_name": "y"}).status_code == 400


def test_diary_today_aggregates(client, auth_user, meal_id):
    client.post(f"/api/diary/meal/{meal_id}/item", json={
        "food_name": "pirinç", "grams": 100,
        "per_100g": {"calories": 130, "protein": 2.5, "carbs": 28, "fat": 0.6}})
    body = client.get("/api/diary/today").get_json()
    assert len(body["meals"]) == 1
    assert body["meals"][0]["totals"]["calories"] == 130.0
    assert body["totals"]["calories"] == 130.0


# ---------------------------------------------------------------------------
# /meal-log — AI'lı serbest metin loglama
# ---------------------------------------------------------------------------

def test_meal_log_requires_fields(client, auth_user):
    assert client.post("/meal-log", json={"ogun": "Kahvaltı"}).status_code == 400


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_meal_log_rejects_bad_photo(client, auth_user):
    response = client.post("/meal-log", json={
        "ogun": "Kahvaltı", "yemekler": "muz", "image": "https://evil.example/a.jpg"})
    assert response.status_code == 400


def test_meal_log_override_macros_skips_ai(client, auth_user, monkeypatch):
    def boom(**kwargs):
        raise AssertionError("override varken AI çağrılmamalı")
    monkeypatch.setattr(nutrition_meallog, "_openai_chat", boom)

    body = client.post("/meal-log", json={
        "ogun": "Akşam", "yemekler": "tavuk",
        "override_macros": {"kalori": "495", "protein": 62, "karb": 0, "yag": 10.5},
    }).get_json()
    assert body["nutrients"] == {"kalori": 495.0, "protein": 62.0, "karb": 0.0, "yag": 10.5}


def test_today_meal_includes_created_at(client, auth_user):
    # Phase 4: öğün kartı "saat" alanı için /meal-log/today her öğüne created_at
    # (ISO) döndürmeli. Additive alan — mevcut anahtarlar korunur.
    client.post("/meal-log", json={
        "ogun": "Kahvaltı", "yemekler": "yumurta",
        "override_macros": {"kalori": 180, "protein": 14, "karb": 1, "yag": 12},
    })
    data = client.get("/meal-log/today").get_json()
    assert data["meals"], "en az bir öğün olmalı"
    first = data["meals"][0]
    assert "created_at" in first
    assert first["created_at"]  # None/boş değil
    # Mevcut anahtarlar hâlâ mevcut (regresyon değil)
    for k in ("ogun", "yemekler", "kalori", "protein", "karb", "yag", "photo_url"):
        assert k in first


def test_meal_log_override_macros_clamped_to_physical_bounds(client, auth_user, monkeypatch):
    # C1: request-kontrollü override değerleri kanonik MealLog'a YAZILMADAN ÖNCE
    # fiziksel-sağlık kapısından (clamp_serving_macros) geçmeli — DB CHECK yalnızca
    # >100000 kcal kaba taşmayı yakalar, "99999 kcal" çöpünü değil.
    monkeypatch.setattr(nutrition_meallog, "_openai_chat",
                        lambda **kw: (_ for _ in ()).throw(AssertionError("AI çağrılmamalı")))
    body = client.post("/meal-log", json={
        "ogun": "Akşam", "yemekler": "tavuk",
        "override_macros": {"kalori": 99999, "protein": 9999, "karb": 9999, "yag": 9999},
    }).get_json()
    n = body["nutrients"]
    assert n["kalori"] <= 3000 and n["protein"] <= 300 and n["karb"] <= 300 and n["yag"] <= 150
    # Kalıcı satır da kısılmış olmalı (defter bozulmadı).
    entry = MealLog.query.filter_by(user_id=auth_user.id).one()
    assert entry.kalori <= 3000 and entry.yag <= 150


def test_meal_log_override_rejects_negative_macros(client, auth_user):
    # Sprint 13 PR3 / F5: bu test eskiden negatif makroların 200 + sıfır olarak
    # kaydedilmesini bekliyordu (test_meal_log_override_floors_negative_macros).
    # O davranış PR3 öncesi kusurdu: geçersiz manuel besin değeri sessizce sıfıra
    # çevrilip deftere yazılıyor, kullanıcı hatalı girdiğini asla öğrenemiyordu.
    # PR3 manuel yolu ManualNutritionSnapshot sınırlarına bağlar: geçersiz girdi
    # reddedilir, satır yazılmaz.
    response = client.post("/meal-log", json={
        "ogun": "Akşam", "yemekler": "hatalı giriş",
        "override_macros": {"kalori": -10, "protein": -2, "karb": -3, "yag": -4},
    })
    assert response.status_code == 400
    assert "error" in response.get_json()
    assert MealLog.query.count() == 0


def test_meal_log_override_macros_awards_meal_logged_quest(client, auth_user, monkeypatch):
    # C5: override yolu AI-hesaplı yolla AYNI 'meal_logged' görevini vermeli —
    # elle makro giren kullanıcı günlük görev/XP'yi sessizce kaçırıyordu.
    from app.models import DailyQuest, UserQuestProgress
    db.session.add(DailyQuest(title="Öğün Kaydet", description="Bugün bir öğün kaydet",
                              points_reward=20, quest_type="meal_logged"))
    db.session.commit()
    monkeypatch.setattr(nutrition_meallog, "_openai_chat",
                        lambda **kw: (_ for _ in ()).throw(AssertionError("AI çağrılmamalı")))

    body = client.post("/meal-log", json={
        "ogun": "Akşam", "yemekler": "tavuk",
        "override_macros": {"kalori": 495, "protein": 62, "karb": 0, "yag": 10.5},
    }).get_json()

    assert body["quest_awarded"]["xp"] == 20
    assert UserQuestProgress.query.filter_by(user_id=auth_user.id).count() == 1
    db.session.expire_all()
    assert db.session.get(type(auth_user), auth_user.id).rank_points == 20


def test_meal_log_counts_every_meal_toward_weekly_meals_challenge(
        client, auth_user, monkeypatch):
    # triage 2026-09-30 #1: only meal #1 claims the daily quest; meals #2..N used
    # to lose their weekly_meals +1 because nothing committed the staged progress.
    from app.models import Challenge, DailyQuest, UserChallengeProgress
    db.session.add(DailyQuest(title="Öğün Kaydet", description="Bugün bir öğün kaydet",
                              points_reward=20, quest_type="meal_logged"))
    ch = Challenge(code="weekly_meals", title="Beslenme Takibi",
                   description="Bu hafta 10 öğün kaydet", category="nutrition",
                   metric="meal_logged", target_value=10, xp_reward=100,
                   badge_code=None, challenge_type="global", period_type="weekly",
                   is_active=True)
    db.session.add(ch)
    db.session.commit()
    monkeypatch.setattr(nutrition_meallog, "_openai_chat",
                        lambda **kw: (_ for _ in ()).throw(AssertionError("AI çağrılmamalı")))

    awarded = []
    for n in range(4):
        body = client.post("/meal-log", json={
            "ogun": "Akşam", "yemekler": "tavuk %d" % n,
            "override_macros": {"kalori": 300, "protein": 30, "karb": 0, "yag": 5},
        }).get_json()
        awarded.append("quest_awarded" in body)

    assert awarded == [True, False, False, False]     # daily quest: once per day
    db.session.expire_all()
    row = UserChallengeProgress.query.filter_by(
        user_id=auth_user.id, challenge_id=ch.id).one()
    assert row.progress == 4                          # ...challenge: every meal


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_meal_log_ai_path_with_fitness_normalization(client, auth_user, monkeypatch):
    captured = {}

    def fake_chat(**kwargs):
        captured["prompt"] = kwargs["messages"][0]["content"]
        return '```json\n{"kalori": 240, "protein": 48, "karb": 6, "yag": 3}\n```'
    monkeypatch.setattr(nutrition_meallog, "_openai_chat", fake_chat)

    body = client.post("/meal-log", json={
        "ogun": "Ara Öğün", "yemekler": "2 ölçek whey ve muz"}).get_json()
    assert body["nutrients"]["kalori"] == 240.0
    # Fitness sözlüğü: '2 ölçek whey' prompt'a gramajıyla normalize edilir (2*30g).
    assert "2 ölçek whey protein tozu (60g)" in captured["prompt"]

    entry = MealLog.query.filter_by(user_id=auth_user.id).one()
    assert entry.yemekler == "2 ölçek whey ve muz"  # DB'ye orijinal metin yazılır


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_meal_log_ai_unparseable_returns_error_no_save(client, auth_user, monkeypatch):
    # AI yanıtı parse edilemezse kanonik MealLog defterine sıfır-makro satırı
    # YAZILMAMALI (TRIAGE_FIXES #1) — hata döner, kayıt eklenmez.
    monkeypatch.setattr(nutrition_meallog, "_openai_chat", lambda **kw: "hesaplayamadım")
    resp = client.post("/meal-log", json={"ogun": "Öğle", "yemekler": "şey"})
    assert resp.status_code == 502
    assert "error" in resp.get_json()
    assert MealLog.query.count() == 0  # bozuk satır defter'e yazılmaz


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_meal_log_non_numeric_ai_values_zeroed(client, auth_user, monkeypatch):
    monkeypatch.setattr(nutrition_meallog, "_openai_chat",
                        lambda **kw: '{"kalori": "çok", "protein": 30, "karb": 1, "yag": 2}')
    body = client.post("/meal-log", json={"ogun": "Öğle", "yemekler": "tavuk"}).get_json()
    assert body["nutrients"]["kalori"] == 0
    assert body["nutrients"]["protein"] == 30.0

@pytest.mark.usefixtures("synthetic_ai_layer")
def test_ai_meal_total_sanitized_before_persistence(client, auth_user, monkeypatch):
    monkeypatch.setattr(
        nutrition_meallog,
        "_openai_chat",
        lambda **kw: '{"kalori": 20000, "protein": -2, "karb": 2000, "yag": 500}',
    )

    response = client.post(
        "/meal-log", json={"ogun": "Öğle", "yemekler": "tavuk"})

    assert response.status_code == 200
    expected = {
        "kalori": 10000.0,
        "protein": 0,
        "karb": 1000.0,
        "yag": 250.0,
    }
    assert response.get_json()["nutrients"] == expected
    entry = MealLog.query.filter_by(user_id=auth_user.id).one()
    assert {
        "kalori": entry.kalori,
        "protein": entry.protein,
        "karb": entry.karb,
        "yag": entry.yag,
    } == expected


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_ai_meal_total_oversized_numeric_zeroed_before_persistence(
        client, auth_user, monkeypatch):
    monkeypatch.setattr(
        nutrition_meallog,
        "_openai_chat",
        lambda **kw: json.dumps({
            "kalori": 10 ** 400,
            "protein": 30,
            "karb": 10,
            "yag": 5,
        }),
    )

    response = client.post(
        "/meal-log", json={"ogun": "Öğle", "yemekler": "tavuk"})

    assert response.status_code == 200
    expected = {"kalori": 0, "protein": 30.0, "karb": 10.0, "yag": 5.0}
    assert response.get_json()["nutrients"] == expected
    entry = MealLog.query.filter_by(user_id=auth_user.id).one()
    assert {
        "kalori": entry.kalori,
        "protein": entry.protein,
        "karb": entry.karb,
        "yag": entry.yag,
    } == expected


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_ai_meal_total_normalization_logging_omits_meal_content(
        client, auth_user, monkeypatch, caplog):
    captured = {}

    def fake_chat(**kwargs):
        captured["prompt"] = kwargs["messages"][0]["content"]
        return '{"kalori": 240, "protein": 48, "karb": 6, "yag": 3}'

    monkeypatch.setattr(nutrition_meallog, "_openai_chat", fake_chat)
    sensitive_meal = "2 scoop whey private-diet-token-7f1a"
    normalized_fragment = "2 \u00f6l\u00e7ek whey protein tozu (60g)"
    caplog.clear()

    with caplog.at_level("INFO"):
        response = client.post(
            "/meal-log",
            json={"ogun": "Ara Öğün", "yemekler": sensitive_meal},
        )

    assert response.status_code == 200
    assert normalized_fragment in captured["prompt"]
    messages = "\n".join(record.getMessage() for record in caplog.records)
    assert "[MEAL] Fitness shorthand normalized" in messages
    assert sensitive_meal not in messages
    assert normalized_fragment not in messages
    assert "private-diet-token-7f1a" not in messages

# ---------------------------------------------------------------------------
# Bugün / geçmiş / değerlendirme
# ---------------------------------------------------------------------------

def _log_meal(client, ogun, kalori):
    client.post("/meal-log", json={"ogun": ogun, "yemekler": "x",
                                   "override_macros": {"kalori": kalori, "protein": 0,
                                                       "karb": kalori / 4, "yag": 0}})


def test_meal_log_today_totals(client, auth_user):
    _log_meal(client, "Kahvaltı", 400)
    _log_meal(client, "Öğle", 600)
    body = client.get("/meal-log/today").get_json()
    assert body["totals"]["kalori"] == 1000.0
    assert [m["ogun"] for m in body["meals"]] == ["Kahvaltı", "Öğle"]


def test_meal_history_groups_by_day(client, auth_user):
    _log_meal(client, "Kahvaltı", 400)
    _log_meal(client, "Öğle", 500)
    days = client.get("/meal-log/history").get_json()
    assert len(days) == 1
    assert days[0]["totals"]["kalori"] == 900.0
    assert len(days[0]["meals"]) == 2


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_review_requires_meals(client, auth_user):
    assert client.post("/meal-log/review", json={}).status_code == 400


def _attested_intake(monkeypatch):
    """The model path sits behind the #497 advice boundary (founder D3); model
    the future attested-intake state so the prompt path stays qualified. The
    boundary itself: tests/test_fatsecret_retention_phase1.py."""
    from app.services import fatsecret_boundary
    monkeypatch.setattr(fatsecret_boundary, "intake_unproven", lambda user_id: False)


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_review_returns_ai_text_and_totals(client, auth_user, monkeypatch):
    _log_meal(client, "Kahvaltı", 800)
    db.session.add(UserSession(user_id=auth_user.id, target_calories=2000,
                               goal="kilo verme"))
    db.session.commit()
    monkeypatch.setattr(nutrition_meallog, "_openai_chat", lambda **kw: "Gayet dengeli.")
    _attested_intake(monkeypatch)
    body = client.post("/meal-log/review", json={}).get_json()
    assert body == {"review": "Gayet dengeli.", "total_calories": 800, "target": 2000}


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_review_ai_failure_falls_back(client, auth_user, monkeypatch):
    _log_meal(client, "Kahvaltı", 800)

    def boom(**kwargs):
        raise RuntimeError("openai down")
    monkeypatch.setattr(nutrition_meallog, "_openai_chat", boom)
    _attested_intake(monkeypatch)
    body = client.post("/meal-log/review", json={}).get_json()
    assert "tekrar dene" in body["review"]


# ---------------------------------------------------------------------------
# /nutrition-plan (AI üretimi)
# ---------------------------------------------------------------------------

PLAN_REQUEST = {"proteins": ["Tavuk Göğsü"], "carbs": ["Pirinç"], "fats": ["Zeytinyağı"]}


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_nutrition_plan_requires_session_and_selection(client, auth_user):
    assert client.post("/nutrition-plan", json=PLAN_REQUEST).status_code == 400  # oturum yok

    db.session.add(UserSession(user_id=auth_user.id, target_calories=2300,
                               goal="kas kazanma"))
    db.session.commit()
    response = client.post("/nutrition-plan", json={"proteins": [], "carbs": [], "fats": []})
    assert response.status_code == 400                                            # seçim yok


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_nutrition_plan_rejects_session_without_target_calories(client, auth_user, monkeypatch):
    db.session.add(UserSession(user_id=auth_user.id, target_calories=None,
                               goal="kas kazanma"))
    db.session.commit()
    monkeypatch.setattr(nutrition_plan, "_heavy_chat",
                        lambda **kw: (_ for _ in ()).throw(AssertionError("AI çağrılmamalı")))

    response = client.post("/nutrition-plan", json=PLAN_REQUEST)

    assert response.status_code == 400
    assert response.get_json()["error"]


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_nutrition_plan_scores_selection_and_returns_plans(client, auth_user, monkeypatch):
    db.session.add(UserSession(user_id=auth_user.id, target_calories=2300,
                               goal="kas kazanma"))
    db.session.commit()
    monkeypatch.setattr(nutrition_plan, "_heavy_chat",
                        lambda messages, **kw: model_answer(messages[0]["content"]))

    body = client.post("/nutrition-plan",
                       json={**PLAN_REQUEST, "custom_foods": ["kefir"]}).get_json()
    assert [plan["isim"] for plan in body["planlar"]] == [
        "Plan A, 2300 kcal için hazırlandı", "Plan B, 2300 kcal için hazırlandı"]
    assert all(2100 <= plan["toplam_kalori"] <= 2500 for plan in body["planlar"])
    assert body["target_calories"] == 2300
    # Tavuk(8,9,10) + Pirinç(6,8,10) + Zeytinyağı(9,9,10) → 8.8 → "İyi"
    assert body["overall_score"] == 8.8
    assert body["score_label"] == "İyi"


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_nutrition_plan_bad_llm_json_returns_500(client, auth_user, monkeypatch):
    db.session.add(UserSession(user_id=auth_user.id, target_calories=2000, goal="x"))
    db.session.commit()
    monkeypatch.setattr(nutrition_plan, "_heavy_chat", lambda **kw: "plan yapamadım")
    assert client.post("/nutrition-plan", json=PLAN_REQUEST).status_code == 500


# ---------------------------------------------------------------------------
# Meal-write idempotency
# ---------------------------------------------------------------------------

_IDEMPOTENCY_HEADERS = {
    "Idempotency-Key": "018f47d2-a2c7-7f52-a5b0-123456789abc",
}


@pytest.mark.usefixtures("synthetic_ai_layer")
def test_meal_log_idempotency_replays_before_second_ai_call(client, auth_user, monkeypatch):
    calls = {"count": 0}

    def fake_chat(**kwargs):
        calls["count"] += 1
        return '{"kalori": 240, "protein": 48, "karb": 6, "yag": 3}'

    monkeypatch.setattr(nutrition_meallog, "_openai_chat", fake_chat)
    payload = {"ogun": "Öğle", "yemekler": "tavuk"}

    first = client.post("/meal-log", json=payload, headers=_IDEMPOTENCY_HEADERS)
    second = client.post("/meal-log", json=payload, headers=_IDEMPOTENCY_HEADERS)

    assert first.status_code == second.status_code == 200
    assert second.get_json()["nutrients"] == first.get_json()["nutrients"]
    assert MealLog.query.filter_by(user_id=auth_user.id).count() == 1
    assert calls["count"] == 1


@pytest.mark.usefixtures("legacy_browser_plan_saves")
def test_quick_add_meal_idempotency_writes_one_row(client, auth_user):
    plan = {"ogle": {"yemekler": ["Tavuk"], "kalori": 380,
                     "protein": 48, "karb": 28, "yag": 5}}
    client.post("/nutrition-plan/save", json={"plan": plan, "score": 8.0})

    first = client.post("/api/quick-add-meal", json={"meal_key": "ogle"},
                        headers=_IDEMPOTENCY_HEADERS)
    second = client.post("/api/quick-add-meal", json={"meal_key": "ogle"},
                         headers=_IDEMPOTENCY_HEADERS)

    assert first.status_code == second.status_code == 200
    assert second.get_json()["nutrients"] == first.get_json()["nutrients"]
    assert MealLog.query.filter_by(user_id=auth_user.id, source="ai_plan").count() == 1


def test_meal_log_idempotency_is_scoped_to_authenticated_user(
        client, auth_user, make_user, login):
    payload = {
        "ogun": "Akşam", "yemekler": "tavuk",
        "override_macros": {"kalori": 495, "protein": 62, "karb": 0, "yag": 10.5},
    }
    assert client.post("/meal-log", json=payload,
                       headers=_IDEMPOTENCY_HEADERS).status_code == 200

    other = make_user("second-user")
    assert login("second-user").status_code == 200
    assert client.post("/meal-log", json=payload,
                       headers=_IDEMPOTENCY_HEADERS).status_code == 200

    assert MealLog.query.filter_by(user_id=auth_user.id).count() == 1
    assert MealLog.query.filter_by(user_id=other.id).count() == 1

def test_nutrition_page_renders(client, auth_user):
    assert client.get("/nutrition").status_code == 200


def test_meal_idempotency_integrity_race_returns_existing_winner(
        app, auth_user, monkeypatch):
    from sqlalchemy.exc import IntegrityError
    from app.services import meal_idempotency

    key = "018f47d2-a2c7-7f52-a5b0-123456789abc"
    winner = MealLog(
        user_id=auth_user.id, ogun="Ogle", yemekler="winner",
        kalori=1, protein=1, karb=1, yag=1, tarih="2026-07-17",
        idempotency_key=key,
    )
    db.session.add(winner)
    db.session.commit()

    candidate = MealLog(
        user_id=auth_user.id, ogun="Ogle", yemekler="candidate",
        kalori=2, protein=2, karb=2, yag=2, tarih="2026-07-17",
    )

    def lose_race():
        raise IntegrityError("insert", {}, Exception("unique"))

    monkeypatch.setattr(db.session, "commit", lose_race)
    returned, created = meal_idempotency.commit_once(candidate, key)

    assert returned.id == winner.id
    assert created is False
