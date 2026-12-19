"""A1-7 beyond search results: a food opened from a brand suggestion keeps
FatSecret's name verbatim on its detail, in the diary, Today and history, and in
the replies to logging and editing it (WS-C 54_ V-7). Every other food is shown
exactly as before. v5 is made current in-process only (ACTIVE stays v4);
synthetic provider responses, no real provider call.
"""
import logging
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.models import MealLog
from app.services import fatsecret, food_display_locale, mobile_auth
from app.services import food_search_vocabulary as vocab
from app.services.mobile_log_food.commands import ProviderBackedLogFoodCommand
from app.services.mobile_log_food.fingerprint import semantic_fingerprint

PREFIX = "/api/v1/nutrition"
FOOD_ID, SERVING_ID = "7001", "8001"
BRAND_TAP = "branded.banvit.poultry_chicken_breast"
PLAIN = "poultry.chicken_breast"
PROVIDER_NAME, LABEL = "Chicken Breast", "Tavuk göğsü"


@pytest.fixture(scope="module")
def v5():
    return vocab.load_pin(vocab.V5)


@pytest.fixture
def journey(app, make_user, monkeypatch, food_search_reopened, v5):
    monkeypatch.setattr(vocab, "_loaded", v5)
    user = make_user("brand-display")
    monkeypatch.setattr(
        mobile_auth, "authenticate_access", lambda _: mobile_auth.MobilePrincipal(
            user, SimpleNamespace(id=1), {"sub": user.cognito_sub}))
    calls = []

    def search(query, *, strict):
        calls.append(("search", query))
        return [{"food_id": FOOD_ID, "food_name": PROVIDER_NAME, "brand_name": "Banvit"}]

    def servings(food_id, *, strict):
        calls.append(("get", food_id))
        return {"food_id": food_id, "food_name": PROVIDER_NAME, "brand_name": "Banvit",
                "servings": {"serving": {
                    "serving_id": SERVING_ID, "serving_description": "100 g",
                    "metric_serving_amount": "100", "metric_serving_unit": "g",
                    "calories": "110", "protein": "23", "carbohydrate": "0", "fat": "1.5"}}}

    monkeypatch.setattr(fatsecret, "_food_search_raw", search)
    monkeypatch.setattr(fatsecret, "_food_get_raw", servings)
    return SimpleNamespace(calls=calls, user=user)


def _headers(locale="tr", **extra):
    return {"Authorization": "Bearer fake-token", food_display_locale.HEADER: locale, **extra}


def _detail(client, concept=None, locale="tr"):
    query = {} if concept is None else {"concept": concept}
    return client.get(f"{PREFIX}/foods/fatsecret/{FOOD_ID}/servings",
                      query_string=query, headers=_headers(locale))


def _log(client, key, concept=None, **extra):
    command = {"kind": "provider_backed", "provider": "fatsecret", "food_id": FOOD_ID,
               "serving_id": SERVING_ID, "quantity": 1, "slot": "ogle", **extra}
    if concept is not None:
        command["concept"] = concept
    return client.post(PREFIX + "/logs", json=command,
                       headers=_headers(**{"Idempotency-Key": key}))


def _today(client, locale="tr"):
    return client.get(PREFIX + "/diary/today", headers=_headers(locale)).json["meals"]


def _history(client, locale="tr"):
    body = client.get(PREFIX + "/history", headers=_headers(locale)).json
    return [m for day in body["days"] for m in day["meals"]]


@pytest.mark.parametrize("locale", ["tr", "en"])
def test_brand_suggestion_food_keeps_the_provider_name_everywhere(raw_client, journey, locale):
    tapped = raw_client.get(PREFIX + "/foods/search", query_string={"concept": BRAND_TAP},
                            headers=_headers(locale)).json["foods"]
    assert tapped[0]["display_name"] == PROVIDER_NAME

    detail = _detail(raw_client, BRAND_TAP, locale)
    assert detail.status_code == 200
    assert (detail.json["food"]["display_name"], detail.json["food"]["display_name_locale"]) == (
        PROVIDER_NAME, "en")

    logged = _log(raw_client, "brand-display-01", BRAND_TAP)
    assert logged.status_code == 201
    meal = logged.json["meal"]
    assert meal["display_name"] == PROVIDER_NAME
    row = MealLog.query.one()
    assert row.provider_items == [{"provider": "fatsecret", "food_id": FOOD_ID,
                                   "serving_id": SERVING_ID, "quantity": "1",
                                   "name_locale": "en", "name_verbatim": True}]

    for read_locale in ("tr", "en"):   # Today and the diary share one endpoint
        shown = _today(raw_client, read_locale)[0]
        assert shown["display_name"] == PROVIDER_NAME
        assert shown["localized_description"].startswith(PROVIDER_NAME + " (")
        assert _history(raw_client, read_locale)[0]["display_name"] == PROVIDER_NAME

    edit = raw_client.patch(
        f"{PREFIX}/logs/{meal['id']}", json={"operation": "set_slot", "slot": "aksam"},
        headers=dict(_headers(), **{"If-Match": f'"{meal["revision"]}"'}))
    assert edit.status_code == 200
    assert edit.json["meal"]["display_name"] == PROVIDER_NAME

    # The shipped Repeat copies the entry as a manual log; the copy keeps the marker.
    repeat = raw_client.post(PREFIX + "/logs", headers=_headers(**{"Idempotency-Key": "brand-rep-01"}),
                             json={"kind": "manual", "description": meal["description"],
                                   "slot": "ogle", "nutrition": {
                                       k: meal["nutrition"][k] for k in
                                       ("energy_kcal", "protein_g", "carbohydrate_g", "fat_g")}})
    assert repeat.status_code == 201
    assert all(m["display_name"] == PROVIDER_NAME for m in _today(raw_client))
    # The provider received the composite term and the food ID only.
    assert journey.calls == [("search", "banvit chicken breast"), ("get", FOOD_ID), ("get", FOOD_ID)]


def test_the_same_food_opened_any_other_way_is_still_relabelled(raw_client, journey):
    for concept in (None, PLAIN):
        assert _detail(raw_client, concept).json["food"]["display_name"] == LABEL
    assert _log(raw_client, "brand-display-02").status_code == 201
    assert _log(raw_client, "brand-display-03", PLAIN, slot="aksam").status_code == 201
    assert [m["display_name"] for m in _today(raw_client)] == [LABEL, LABEL]
    assert [m["display_name"] for m in _history(raw_client)] == [LABEL, LABEL]
    assert all("name_verbatim" not in row.provider_items[0] for row in MealLog.query.all())


@pytest.mark.parametrize("concept", ["", "Branded.X", "branded.banvit.poultry chicken", "x" * 200, 7])
def test_a_malformed_concept_is_refused_before_any_provider_call(raw_client, journey, concept):
    if not isinstance(concept, int):
        refused = _detail(raw_client, concept)
        assert refused.status_code == 400
        assert refused.json["error"]["code"] == "INVALID_FOOD_CONCEPT"
    logged = _log(raw_client, "brand-display-04", concept)
    assert logged.status_code == 400
    assert logged.json["error"]["code"] == "INVALID_LOG_FOOD_COMMAND"
    assert journey.calls == [] and MealLog.query.count() == 0


def test_a_brand_suggestion_is_never_a_barcode_log(raw_client, journey):
    logged = _log(raw_client, "brand-display-05", BRAND_TAP, discovery_source="barcode")
    assert logged.status_code == 400
    assert journey.calls == [] and MealLog.query.count() == 0


def test_without_v5_a_composite_id_changes_nothing(raw_client, journey, monkeypatch):
    monkeypatch.setattr(vocab, "_loaded", None)   # the real loader: ACTIVE v4
    assert vocab.ACTIVE == vocab.V4 and vocab.current().version == 4
    assert vocab.concept(BRAND_TAP) is None
    assert _detail(raw_client, BRAND_TAP).json["food"]["display_name"] == LABEL
    assert _log(raw_client, "brand-display-06", BRAND_TAP).status_code == 201
    assert "name_verbatim" not in MealLog.query.one().provider_items[0]
    assert _today(raw_client)[0]["display_name"] == LABEL


def test_replay_with_or_without_the_concept_is_the_same_command(raw_client, journey):
    first = _log(raw_client, "brand-display-07", BRAND_TAP)
    replay = _log(raw_client, "brand-display-07")
    assert (first.status_code, replay.status_code) == (201, 200)
    assert replay.json["meal"]["id"] == first.json["meal"]["id"]
    base = dict(provider="fatsecret", food_id=FOOD_ID, serving_id=SERVING_ID,
                quantity=Decimal("1"), slot="ogle", discovery_source="search")
    assert semantic_fingerprint(ProviderBackedLogFoodCommand(**base, name_verbatim=True)) == \
        semantic_fingerprint(ProviderBackedLogFoodCommand(**base))


def test_concept_identifiers_are_not_logged(raw_client, journey, caplog):
    caplog.set_level(logging.DEBUG)
    _detail(raw_client, BRAND_TAP)
    _log(raw_client, "brand-display-08", BRAND_TAP)
    _detail(raw_client, "Branded.X")
    for fragment in ("branded.", "banvit", "chicken_breast"):
        assert fragment not in caplog.text.lower()


def test_brand_suggestion_helper(v5, monkeypatch):
    monkeypatch.setattr(vocab, "_loaded", v5)
    assert vocab.brand_suggestion(None) is False
    assert vocab.brand_suggestion(BRAND_TAP) is True
    assert vocab.brand_suggestion(PLAIN) is False
    assert vocab.brand_suggestion("branded.nobrand.nothing") is False
    for bad in ("", "UPPER", 3, ["x"]):
        with pytest.raises(ValueError):
            vocab.brand_suggestion(bad)
