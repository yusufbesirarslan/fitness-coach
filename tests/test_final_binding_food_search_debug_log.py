"""Final authority binding S1: approved narrow legacy ``food_search`` DEBUG cleanup.

Founder c7267123752 F3 / c7271303104 F6: the legacy ``/api/food/search``
cache-hit DEBUG log carried the raw query and the cached provider food ID.
It now carries only a closed event and the ID's canonical state, at every
level. Response envelope unchanged. No other log site is in scope. No real
FatSecret request.
"""
import logging

import pytest

from app.blueprints import food as food_bp

RAW_QUERY = "annemin mercimek çorbası"
PROVIDER_ID = "48123456"
MACROS = {"kcal": 120, "protein": 7, "carb": 18, "fat": 2}


@pytest.mark.parametrize("cached_fid,state", [(PROVIDER_ID, "canonical"),
                                              ("not-canonical", "non_canonical"),
                                              (None, "none")])
def test_cache_hit_debug_log_carries_neither_query_nor_provider_id(
        app, client, auth_user, monkeypatch, caplog, food_search_reopened, cached_fid, state):
    previous = app.logger.level
    app.logger.setLevel(logging.DEBUG)
    monkeypatch.setattr(app.logger, "disabled", False)
    monkeypatch.setattr(food_bp, "_get_cached_macros", lambda qs, basis: ({qs[0]: MACROS}, []))
    monkeypatch.setattr(food_bp, "_get_cached_food_id", lambda q: cached_fid)
    try:
        with caplog.at_level(logging.DEBUG, logger=app.logger.name):
            response = client.get("/api/food/search", query_string={"q": RAW_QUERY})
    finally:
        app.logger.setLevel(previous)
    assert response.status_code == 200
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert f"food_search event=cache_hit id_state={state}" in text
    assert RAW_QUERY not in text and "mercimek" not in text
    if cached_fid:
        assert cached_fid not in text
    body = response.get_json()
    assert body["results"][0]["name"] == RAW_QUERY            # envelope unchanged
    assert body["results"][0]["food_id"] == cached_fid
    assert body["results"][0]["macros"] == MACROS


def test_no_log_call_in_food_search_formats_caller_text_or_a_raw_id():
    import ast
    import inspect
    import textwrap
    tree = ast.parse(textwrap.dedent(inspect.getsource(food_bp.food_search)))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"debug", "info", "warning", "error", "exception"}):
            for arg in node.args[1:]:
                wrapped = {id(n) for call in ast.walk(arg) if isinstance(call, ast.Call)
                           and getattr(call.func, "id", None) == "_id_state"
                           for n in ast.walk(call)}
                # A presence test (``x if cached_fid else "none"``) never formats the value.
                wrapped |= {id(n) for cond in ast.walk(arg) if isinstance(cond, ast.IfExp)
                            for n in ast.walk(cond.test)}
                raw = {n.id for n in ast.walk(arg) if isinstance(n, ast.Name) and id(n) not in wrapped}
                assert not raw & {"q", "query", "cached_fid", "fid", "food_id"}, raw
