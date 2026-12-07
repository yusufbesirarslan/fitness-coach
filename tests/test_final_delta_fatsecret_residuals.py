"""The two approved #575 FatSecret residuals (final legal delta, founder c7258476396 F6).

1. Bracket/array aliases of a screened parameter name (``food_id[]``,
   ``search_expression[0]``, ...) are refused by the transport backstop before
   any session use, exactly like the other unscreenable spellings.
2. The closed legacy ``/api/food/servings-by-name`` route no longer writes the
   caller's raw food name or the provider ID into diagnostics: only a closed
   event and the ID's canonical state.

Screening, canonical ID restrictions, wire encoding of valid requests, route
closure, envelopes and attribution are unchanged. No real FatSecret request.
"""
import logging

import pytest

from app.blueprints import food as food_bp
from app.services import fatsecret, foodcache
from tests.test_fatsecret_egress_policy import FakeSession, transport  # noqa: F401


def _no_egress(session):
    assert session.gets == [] and session.posts == []


@pytest.mark.parametrize("name", [
    "food_id[]", "food_id[0]", "food_id[a][]", "food_id []", "FOOD_ID[]",
    "ｆｏｏｄ＿ｉｄ[]", "food_id​[]", "search_expression[]", "search_expression[q]",
    "Search_Expression[][]",
])
@pytest.mark.parametrize("shape", ["mapping", "pairs"])
def test_bracket_aliases_of_screened_names_are_refused(app, transport, name, shape):  # noqa: F811
    params = ({"method": "food.get", name: "35755"} if shape == "mapping"
              else [("method", "food.get"), (name, "35755")])
    with app.app_context():
        with pytest.raises(fatsecret.ProviderRequestWithheld):
            fatsecret._fs_get(fatsecret.FATSECRET_API_URL, params=params)
    _no_egress(transport)


@pytest.mark.parametrize("query", ["food_id%5B%5D=35755", "search_expression%5B0%5D=tavuk",
                                   "food_id[]=1"])
def test_bracket_aliases_in_the_url_query_are_refused(app, transport, query):  # noqa: F811
    with app.app_context():
        with pytest.raises(fatsecret.ProviderRequestWithheld):
            fatsecret._fs_get(fatsecret.FATSECRET_API_URL + "?" + query, params={"method": "food.get"})
    _no_egress(transport)


@pytest.mark.parametrize("params", [
    {"method": "food.get.v4", "food_id": "35755", "format": "json"},
    {"method": "foods.search", "search_expression": "chicken breast", "max_results": 5},
    {"method": "food.find_id_for_barcode", "barcode": "0012345678905"},
    {"method": "foods.search", "search_expression": "egg", "region[]": "TR"},  # unscreened name
])
def test_supported_wire_encoding_is_unchanged(app, transport, params):  # noqa: F811
    with app.app_context():
        fatsecret._fs_get(fatsecret.FATSECRET_API_URL, params=params)
    assert transport.gets == [(fatsecret.FATSECRET_API_URL, dict(params))]


# ── legacy servings-by-name diagnostics ──────────────────────────────────────

RAW_NAME = "annemin mercimek çorbası"
PROVIDER_ID = "48123456"


@pytest.fixture(autouse=True)
def _clean_caches():
    foodcache._macro_cache.clear()
    foodcache._food_id_cache.clear()
    yield
    foodcache._macro_cache.clear()
    foodcache._food_id_cache.clear()


def _logged(caplog):
    return "\n".join(record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("path", ["cache_hit", "relevant_match", "no_servings", "no_match", "failed"])
def test_servings_by_name_logs_neither_the_name_nor_the_provider_id(
        client, auth_user, monkeypatch, caplog, food_search_reopened, path):
    servings = [{"serving_description": "100 g"}]
    if path == "cache_hit":
        foodcache._food_id_cache[foodcache._food_id_key(RAW_NAME)] = PROVIDER_ID
        monkeypatch.setattr(food_bp, "_food_get_servings", lambda fid: servings)
    else:
        monkeypatch.setattr(food_bp, "_get_fatsecret_token", lambda: "tok")
        if path == "failed":
            def boom(*a):
                raise RuntimeError(f"provider said {RAW_NAME} {PROVIDER_ID}")
            monkeypatch.setattr(food_bp, "_fs_relevant_candidates", boom)
        else:
            monkeypatch.setattr(food_bp, "_fs_relevant_candidates", lambda n, e, t: (
                [] if path == "no_match" else [{"food_id": PROVIDER_ID, "food_name": "x"}]))
            monkeypatch.setattr(food_bp, "_food_get_servings",
                                lambda fid: servings if path == "relevant_match" else None)
    with caplog.at_level(logging.INFO):
        response = client.get("/api/food/servings-by-name", query_string={"name": RAW_NAME})
    assert response.status_code == 200
    text = _logged(caplog)
    assert f"servings_by_name event={path}" in text
    assert RAW_NAME not in text and "mercimek" not in text
    assert PROVIDER_ID not in text
    body = response.get_json()
    if path in ("cache_hit", "relevant_match"):
        assert body == {"servings": servings, "food_id": PROVIDER_ID}   # envelope unchanged
    else:
        assert body == {"servings": [], "food_id": ""}


def test_servings_by_name_log_states_are_canonical_only(client, auth_user, monkeypatch, caplog,
                                                        food_search_reopened):
    foodcache._food_id_cache[foodcache._food_id_key(RAW_NAME)] = "not-canonical"
    monkeypatch.setattr(food_bp, "_food_get_servings", lambda fid: [{"serving_description": "1"}])
    with caplog.at_level(logging.INFO):
        client.get("/api/food/servings-by-name", query_string={"name": RAW_NAME})
    assert "id_state=non_canonical" in _logged(caplog)
    assert "not-canonical" not in _logged(caplog)
