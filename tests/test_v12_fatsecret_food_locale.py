"""Locale opt-in uses the same approved US search and the same diary entries."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app.models import MealLog, User
from app.services import fatsecret, mobile_auth, provider_retention

PREFIX = "/api/v1/nutrition"
HEADER = "X-AxisAI-Food-Locale"
FOOD_ID, SERVING_ID = "123", "456"


@pytest.fixture
def journey(app, make_user, monkeypatch, food_search_reopened):
    user = make_user("food-display-locale")
    monkeypatch.setattr(
        mobile_auth, "authenticate_access", lambda _: mobile_auth.MobilePrincipal(
            user, SimpleNamespace(id=1), {"sub": user.cognito_sub}))
    calls = []

    def search(query, *, strict):
        assert strict
        calls.append(("search", query))
        return [{"food_id": FOOD_ID, "food_name": "Chicken"},
                {"food_id": "789", "food_name": "Chipotle Glazed Chicken Bites"}]

    def servings(food_id, *, strict):
        assert strict and food_id == FOOD_ID
        calls.append(("get", food_id))
        return {"food_id": food_id, "food_name": "Chicken", "servings": {"serving": {
            "serving_id": SERVING_ID, "serving_description": "1 portion",
            "metric_serving_amount": "75.5", "metric_serving_unit": "g",
            "calories": "111.6", "protein": "18.3", "carbohydrate": "0.4", "fat": "4.3",
        }}}

    monkeypatch.setattr(fatsecret, "_food_search_raw", search)
    monkeypatch.setattr(fatsecret, "_food_get_raw", servings)
    return calls


def _headers(locale=None, **extra):
    headers = {"Authorization": "Bearer fake-token", **extra}
    if locale is not None:
        headers[HEADER] = locale
    return headers


@pytest.mark.parametrize(("locale", "query", "name"), [("tr", "tavuk", "Tavuk"),
                                                       ("en", "chicken", "Chicken")])
def test_same_id_and_facts_through_today_diary_and_edit(raw_client, journey, locale, query, name):
    headers = _headers(locale, **{"Idempotency-Key": "locale-journey-01"})
    found = raw_client.post(PREFIX + "/foods/search", json={"q": query}, headers=headers)
    assert found.status_code == 200
    food = found.json["foods"][0]
    assert (food["food_id"], food["display_name"], food["display_name_locale"]) == (FOOD_ID, name, locale)
    assert journey == [("search", "chicken")]

    detail = raw_client.get(f"{PREFIX}/foods/fatsecret/{food['food_id']}/servings", headers=headers)
    projected = detail.json["food"]
    assert projected["display_name"] == name
    selected = projected["servings"][0]
    assert selected["serving_id"] == SERVING_ID
    assert selected["metric_mass"] == {"amount": 75.5, "unit": "g"}
    command = {"kind": "provider_backed", "provider": "fatsecret", "food_id": FOOD_ID,
               "serving_id": SERVING_ID, "quantity": 1, "slot": "ogle"}
    response = raw_client.post(PREFIX + "/logs", json=command, headers=headers)
    assert response.status_code == 201
    meal = response.json["meal"]
    assert meal["display_name"] == name
    assert meal["nutrition"] == selected["nutrition"]

    # Today Nutrition and the diary use the same mobile repository endpoint.
    for locale_on_read, expected in [(locale, name), ("tr", "Tavuk"), ("en", "Chicken")]:
        read = raw_client.get(PREFIX + "/diary/today", headers=_headers(locale_on_read))
        shown = read.json["meals"][0]
        assert shown["localized_description"] == f"{expected} (1x 1 portion)"
        assert shown["revision"] == meal["revision"]
        assert shown["nutrition"] == meal["nutrition"]

    edit = raw_client.patch(
        f"{PREFIX}/logs/{meal['id']}", json={"operation": "set_slot", "slot": "aksam"},
        headers=dict(headers, **{"If-Match": f'"{meal["revision"]}"'}))
    assert edit.status_code == 200
    assert edit.json["meal"]["display_name"] == name

    replay = raw_client.post(PREFIX + "/logs", json=command,
                             headers=dict(headers, **{HEADER: "en"}))
    assert replay.status_code == 200
    assert replay.json["meal"]["display_name"] == "Chicken"
    assert replay.json["meal"]["id"] == meal["id"]
    assert journey == [("search", "chicken"), ("get", FOOD_ID), ("get", FOOD_ID)]


def test_concurrent_locales_and_missing_translation(app, journey):
    def search(locale):
        with app.test_client() as client:
            response = client.post(PREFIX + "/foods/search", json={"q": "tavuk"},
                                   headers=_headers(locale))
            assert response.status_code == 200
            return response.json["foods"]

    with ThreadPoolExecutor(max_workers=2) as workers:
        tr, en = workers.map(search, ("tr", "en"))
    assert [row["food_id"] for row in tr] == [row["food_id"] for row in en]
    # P-5: no exact label → the original name, in its own language, no gap.
    assert [row["display_name"] for row in tr] == ["Tavuk", "Chipotle Glazed Chicken Bites"]
    assert tr[1]["name"] == en[1]["display_name"] == "Chipotle Glazed Chicken Bites"
    assert [row["display_name_locale"] for row in tr] == ["tr", "en"]
    assert journey == [("search", "chicken"), ("search", "chicken")]


def test_101127_omission_invalid_header_and_retained_history(raw_client, journey, app):
    old = raw_client.post(PREFIX + "/foods/search", json={"q": "tavuk"}, headers=_headers())
    assert "display_name" not in old.json["foods"][0]
    refused = raw_client.post(PREFIX + "/foods/search", json={"q": "tavuk"},
                             headers=_headers("tr, en"))
    assert refused.status_code == 400
    assert refused.json["error"]["code"] == "INVALID_FOOD_LOCALE"
    assert journey == [("search", "chicken")]

    command = {"kind": "provider_backed", "provider": "fatsecret", "food_id": FOOD_ID,
               "serving_id": SERVING_ID, "quantity": 1, "slot": "ogle"}
    created = raw_client.post(PREFIX + "/logs", json=command,
                              headers=_headers(**{"Idempotency-Key": "locale-legacy-01"}))
    assert created.status_code == 201
    assert "display_name" not in created.json["meal"]
    legacy = raw_client.get(PREFIX + "/diary/today", headers=_headers("tr"))
    assert legacy.json["meals"][0]["display_name"] == "Tavuk"

    with app.app_context():
        from app.extensions import db
        row = MealLog.query.one()
        row.provider_acquired_at -= provider_retention.EXPIRE_AFTER
        db.session.commit()
    history = raw_client.get(PREFIX + "/diary/today", headers=_headers("tr"))
    meal = history.json["meals"][0]
    assert meal["display_name"] is None
    assert meal["localized_description"] is None
    assert meal["nutrition"]["energy_kcal"] is None
    assert journey == [("search", "chicken"), ("get", FOOD_ID)]


def test_historical_turkish_and_unknown_names_cannot_be_labeled_english(raw_client, journey, app):
    from app.extensions import db
    from app.timeutil import day_key

    with app.app_context():
        user_id = User.query.one().id
        for name in ("Tavuk", "Özel baharatlı tavuk tabağı"):
            row = MealLog(user_id=user_id, source="search", tarih=day_key(), ogun="Öğle",
                          yemekler=f"{name} (1x serving)", kalori=120,
                          protein=20, karb=1, yag=4,
                          provider_acquired_at=provider_retention.utcnow(),
                          provider_items=[provider_retention.provider_component(FOOD_ID, SERVING_ID, 1)])
            db.session.add(row)
        db.session.commit()

    turkish = raw_client.get(PREFIX + "/diary/today", headers=_headers("tr")).json["meals"]
    english = raw_client.get(PREFIX + "/diary/today", headers=_headers("en")).json["meals"]
    # P-5: the retained name is shown as is. Its language is the one whose
    # PD8 spelling it matches; an unknown name is never labelled English.
    assert [(m["display_name"], m["display_name_locale"]) for m in turkish] == [
        ("Tavuk", "tr"), ("Özel baharatlı tavuk tabağı", None),
    ]
    assert [(m["display_name"], m["display_name_locale"]) for m in english] == [
        ("Tavuk", "tr"), ("Özel baharatlı tavuk tabağı", None),
    ]
    assert all(m["localized_description"].startswith(m["display_name"]) for m in english)
    assert [m["revision"] for m in english] == [m["revision"] for m in turkish]
    assert journey == []


@pytest.mark.parametrize(("name", "localized"), [
    ("Chicken breast (raw)", "Tavuk göğsü (çiğ)"),
    ("Tuna canned in water", "Ton balığı (suda konserve)"),
    ("Chicken breast (skin not eaten)", None),
    ("Chipotle Glazed Chicken Bites", None),
])
def test_display_only_exact_pd8_labels_keep_unknown_variants_visible(name, localized):
    from app.services import food_display_locale, food_search_vocabulary

    vocabulary = food_search_vocabulary.current()
    key = food_search_vocabulary.normalize(name)
    assert key not in vocabulary.primary
    assert food_display_locale.name_fields(name, "tr") == {
        "display_name": localized or name, "display_name_locale": "tr" if localized else "en"}
    assert food_display_locale.name_fields(name, "en")["display_name"] == name
