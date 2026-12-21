"""#628 meal-free food logging: optional slot, one-list diary day, compatibility."""
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import MealLog
from app.services.mobile_log_food.commands import (
    ManualLogFoodCommand, ManualNutritionSnapshot, ProviderBackedLogFoodCommand,
)
from app.services.mobile_log_food.fingerprint import semantic_fingerprint
from app.services.mobile_log_food.service import DAY_LOG_LABEL
from app.timeutil import app_today
from tests.test_lp15d_menu_confirmation import body as menu_body, proof as menu_proof
from tests.test_mobile_log_food_api import (  # noqa: F401
    LOG_PATH, as_mobile, manual_command, mobile_user, post, provider, provider_command,
)


pytestmark = pytest.mark.usefixtures("provider_persistence_permitted")

DIARY = "/api/v1/nutrition/diary/today"
MENU_LOG = "/api/v1/nutrition/menu/log"


def without_slot(payload):
    payload = dict(payload)
    payload.pop("slot")
    return payload


def menu_command(app, user, **changes):
    return menu_body(menu_proof(app, user), **changes)


PATHS = {
    "search": lambda app, user: provider_command(),
    "barcode": lambda app, user: provider_command(discovery_source="barcode"),
    "manual": lambda app, user: manual_command(),
    "manual_entered": lambda app, user: manual_command(kind="manual_entered"),
    "menu": menu_command,
}


def send(client, headers, path_name, payload):
    path = MENU_LOG if path_name == "menu" else LOG_PATH
    return client.post(path, headers=headers, json=payload)


@pytest.mark.parametrize("path_name", sorted(PATHS))
def test_every_logging_path_accepts_an_omitted_slot(
        app, raw_client, as_mobile, mobile_user, provider, path_name):
    payload = without_slot(PATHS[path_name](app, mobile_user))
    headers = as_mobile(mobile_user, key=f"meal-free-{path_name}-01")
    response = send(raw_client, headers, path_name, payload)
    assert response.status_code == 201, response.json
    row = MealLog.query.one()
    assert row.ogun == DAY_LOG_LABEL
    assert row.tarih == app_today().isoformat()
    # The response shape is unchanged; a day entry reads as the existing
    # ``unknown`` slot token every shipped decoder already accepts.
    assert response.json["meal"]["slot"] == "unknown"
    replay = send(raw_client, headers, path_name, payload)
    assert replay.status_code == 200
    assert replay.json == response.json
    assert MealLog.query.count() == 1


@pytest.mark.parametrize("path_name", sorted(PATHS))
def test_older_builds_that_send_a_slot_are_unchanged(
        app, raw_client, as_mobile, mobile_user, provider, path_name):
    payload = PATHS[path_name](app, mobile_user)
    response = send(raw_client, as_mobile(mobile_user, key=f"slotted-{path_name}-01"),
                    path_name, payload)
    assert response.status_code == 201, response.json
    assert response.json["meal"]["slot"] == payload["slot"]
    assert MealLog.query.one().ogun in {"Kahvaltı", "Öğle"}


@pytest.mark.parametrize("path_name", sorted(PATHS))
@pytest.mark.parametrize("slot", [None, "", "snack", "Kahvaltı", 1, True, []])
def test_a_present_slot_must_still_be_canonical(
        app, raw_client, as_mobile, mobile_user, provider, path_name, slot):
    payload = PATHS[path_name](app, mobile_user)
    payload["slot"] = slot
    response = send(raw_client, as_mobile(mobile_user, key="bad-slot-0001"), path_name, payload)
    assert response.status_code == 400, response.json
    assert MealLog.query.count() == 0


def test_slot_fingerprints_keep_pre_628_digests_and_split_from_day_entries():
    """A retried pre-#628 key must still replay, so slot-carrying digests are
    pinned to the values the base source computed (v12/integration e934e1c9)."""
    nutrition = ManualNutritionSnapshot(Decimal(420), Decimal(25), Decimal(40), Decimal(14))
    provider_cmd = ProviderBackedLogFoodCommand(
        "fatsecret", "food-1", "serving-1", Decimal("1"), "kahvalti", "search")
    manual_cmd = ManualLogFoodCommand("Ev yapımı yemek", "ogle", nutrition)
    assert semantic_fingerprint(provider_cmd) == (
        "2d68fac6a65a25777d4b0f6da9cb6d3641be868068c8ac7a1107a4e954a91296")
    assert semantic_fingerprint(manual_cmd) == (
        "4eb5b676f28ebb15adf27a5458477b800d6fb14e10071fe9f0a7ffb186a842d7")
    day_provider = ProviderBackedLogFoodCommand(
        "fatsecret", "food-1", "serving-1", Decimal("1"), None, "search")
    day_manual = ManualLogFoodCommand("Ev yapımı yemek", None, nutrition)
    assert semantic_fingerprint(day_provider) != semantic_fingerprint(provider_cmd)
    assert semantic_fingerprint(day_manual) != semantic_fingerprint(manual_cmd)


def test_same_key_with_and_without_slot_is_a_conflict(raw_client, as_mobile, mobile_user, provider):
    headers = as_mobile(mobile_user, key="slot-intent-0001")
    assert post(raw_client, headers, manual_command()).status_code == 201
    conflict = post(raw_client, headers, without_slot(manual_command()))
    assert conflict.status_code == 409
    assert conflict.json["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert MealLog.query.count() == 1


def _row(user_id, label, description, kcal, minute):
    from datetime import datetime
    row = MealLog(user_id=user_id, ogun=label, yemekler=description, kalori=kcal,
                  protein=1, karb=2, yag=3, tarih=app_today().isoformat(), source="manual",
                  created_at=datetime(2026, 1, 1, 6, minute))
    db.session.add(row)
    return row


def test_day_list_is_one_newest_first_list_with_the_same_totals(
        raw_client, as_mobile, mobile_user):
    owner = mobile_user.id
    _row(owner, "Kahvaltı", "breakfast row", 300, 1)
    _row(owner, DAY_LOG_LABEL, "day row", 200, 3)
    _row(owner, "AI Koç", "coach row", 100, 2)
    _row(owner, "Akşam", "same-minute later id", 50, 3)
    db.session.commit()
    headers = as_mobile(mobile_user)

    grouped = raw_client.get(DIARY, headers=headers)
    assert grouped.status_code == 200
    assert set(grouped.json) == {"day", "meals", "totals", "goal"}
    assert [m["description"] for m in grouped.json["meals"]] == [
        "breakfast row", "coach row", "day row", "same-minute later id"]

    listed = raw_client.get(DIARY, headers=headers, query_string={"view": "day_list"})
    assert listed.status_code == 200, listed.json
    assert set(listed.json) == {"day", "view", "entries", "totals", "goal"}
    assert listed.json["view"] == "day_list"
    assert [m["description"] for m in listed.json["entries"]] == [
        "same-minute later id", "day row", "coach row", "breakfast row"]
    # Rows logged with a meal still appear, with their unchanged item shape.
    assert listed.json["entries"] == list(reversed(grouped.json["meals"]))
    assert listed.json["totals"] == grouped.json["totals"]
    assert listed.json["totals"]["energy_kcal"] == 650.0
    assert listed.json["day"] == grouped.json["day"]
    assert listed.json["goal"] == grouped.json["goal"]


@pytest.mark.parametrize("query", ["view=grouped", "view=", "view=day_list&view=day_list",
                                   "view=DAY_LIST"])
def test_unknown_diary_view_is_refused(raw_client, as_mobile, mobile_user, query):
    response = raw_client.get(f"{DIARY}?{query}", headers=as_mobile(mobile_user))
    assert response.status_code == 400
    assert response.json["error"]["code"] == "INVALID_DIARY_VIEW"


def test_other_query_parameters_stay_ignored(raw_client, as_mobile, mobile_user):
    headers = as_mobile(mobile_user)
    plain = raw_client.get(DIARY, headers=headers).json
    assert raw_client.get(f"{DIARY}?day=2020-01-01&timezone=UTC", headers=headers).json == plain


def test_retired_set_slot_still_answers_older_builds(raw_client, as_mobile, mobile_user, provider):
    headers = as_mobile(mobile_user, key="retired-move-0001")
    meal = post(raw_client, headers, without_slot(manual_command())).json["meal"]
    moved = raw_client.patch(f"{LOG_PATH}/{meal['id']}", json={"operation": "set_slot", "slot": "aksam"},
                             headers={**headers, "If-Match": f'"{meal["revision"]}"'})
    assert moved.status_code == 200, moved.json
    assert moved.json["meal"]["slot"] == "aksam"
    assert MealLog.query.one().ogun == "Akşam"
