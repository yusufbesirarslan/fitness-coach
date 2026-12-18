"""GET /api/v1/nutrition/capabilities: truthful, account-independent, additive.

This file passes on any composition of the V1.2 Nutrition branches: what must
be listed is derived from what the real parsers accept, never hard-coded.
"""
import json
from pathlib import Path

import pytest

from app.services import (
    ai_consent_disclosures, fatsecret_boundary, launch_food_search, mobile_menu,
    nutrition_capabilities as capabilities,
)
from app.services.mobile_diary_mutation import parse_mutation_command
from app.services.mobile_log_food.parsing import parse_command
from test_lp15c_native_menu_analysis import alice, bearer, bob, mobile  # noqa: F401

PATH = "/api/v1/nutrition/capabilities"
WIRE = json.loads((Path(__file__).parent / "fixtures/v12/nutrition_capabilities.json").read_text())
PORTIONS = {"food_portion_gram", "food_portion_edit"}
ALL = PORTIONS | {"menu_acquisition_v2"}


@pytest.fixture
def released(app, monkeypatch):
    """The production release path: the host flag, not the test-only override."""
    assert launch_food_search.FOOD_SEARCH_AVAILABLE is False
    monkeypatch.setitem(app.config, launch_food_search.FLAG_KEY, True)


@pytest.fixture
def implemented(monkeypatch):
    def set_names(names):
        monkeypatch.setattr(capabilities, "_implemented", lambda: frozenset(names))
    return set_names


def _read(client, headers, **kwargs):
    response = client.get(PATH, headers=headers, **kwargs)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    return response.get_json()


def test_listed_names_are_exactly_what_the_route_parsers_accept(
        app, mobile, bearer, alice, released):  # noqa: F811
    def accepted(parse, body):
        try:
            parse(body)
            return True
        except ValueError:
            return False

    food = {"kind": "provider_backed", "provider": "fatsecret", "food_id": "33",
            "serving_id": "7", "quantity": 175, "slot": "ogle"}
    assert accepted(parse_command, food)  # the probe shape itself is valid
    expected = {name for name, parse, body in (
        ("food_portion_gram", parse_command, {**food, "portion": "gram"}),
        ("food_portion_edit", parse_mutation_command,
         {"operation": "set_portion", "quantity": 175, "portion": "gram"}),
        ("menu_acquisition_v2", mobile_menu.parse_request,
         {"url": "https://menu.example/a", "acquisition_version": 2}),
    ) if accepted(parse, body)}
    assert _read(mobile, bearer(alice)) == {
        "contract_version": 1, "capabilities": sorted(expected)}


@pytest.mark.parametrize("state,names", [
    ("none_available", set()), ("menu_only", {"menu_acquisition_v2"}),
    ("portions_only", PORTIONS), ("all_available", ALL),
])
def test_published_wire_fixtures(mobile, bearer, alice, released, implemented,  # noqa: F811
                                 state, names):
    implemented(names)
    assert _read(mobile, bearer(alice)) == WIRE[state]["body"]


def test_closed_food_release_hides_only_portions(app, implemented, monkeypatch):
    implemented(ALL)
    with app.app_context():
        monkeypatch.setitem(app.config, launch_food_search.FLAG_KEY, False)
        assert capabilities.available() == ["menu_acquisition_v2"]
        monkeypatch.setitem(app.config, launch_food_search.FLAG_KEY, True)
        assert capabilities.available() == sorted(ALL)
        monkeypatch.setattr(fatsecret_boundary, "PROVIDER_PERSISTENCE_PERMISSION_REF", None)
        assert capabilities.available() == ["menu_acquisition_v2"]


def test_unpublished_menu_disclosure_hides_menu_v2(app, released, implemented, monkeypatch):
    implemented(ALL)
    rows = [row for row in ai_consent_disclosures.available_disclosures()
            if row["purpose"] != "qr_menu.analysis"]
    monkeypatch.setattr(ai_consent_disclosures, "available_disclosures", lambda: rows)
    with app.app_context():
        assert capabilities.available() == sorted(PORTIONS)


def test_account_and_locale_independent_but_authenticated(
        mobile, bearer, alice, bob, released, implemented):  # noqa: F811
    implemented(ALL)
    first = _read(mobile, bearer(alice))
    assert first == _read(mobile, bearer(bob))
    for headers in ({"Accept-Language": "tr"}, {"X-AxisAI-Food-Locale": "tr"}):
        assert first == _read(mobile, {**bearer(alice), **headers})
    refused = mobile.get(PATH)
    assert refused.status_code == 401
    assert refused.get_json()["error"]["code"] == "AUTH_SESSION_EXPIRED"
