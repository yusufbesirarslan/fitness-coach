"""V12 food search coverage, option B: reviewed brand-plus-food search terms.

Vocabulary v5 (PENDING, not ACTIVE) against the draft FD-3 Addendum A1
(WS-C record 48_) verification list V-1..V-7. Synthetic queries and a fake
provider transport only; no real provider call.
"""
import ast
import contextlib
import copy
import json
import random
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import (fatsecret, fatsecret_egress_policy, food_display_locale,
                          mobile_auth, mobile_food_discovery)
from app.services import food_search_vocabulary as vocab

PREFIX = "/api/v1/nutrition"
ROOT = vocab.ASSET_DIR.parents[2]


def _doc(pin):
    return json.loads((vocab.ASSET_DIR / pin.file).read_text(encoding="utf-8"))


V5_DOC = _doc(vocab.V5)
COMPOSITES = [e for e in V5_DOC["entries"] if "brand" in e]
BY_ID = {e["id"]: e for e in V5_DOC["entries"]}


@pytest.fixture(scope="module")
def v5():
    return vocab.load_pin(vocab.V5)


@pytest.fixture
def active_v5(monkeypatch, v5):
    monkeypatch.setattr(vocab, "_loaded", v5)
    return v5


# ------------------------------------------------------------ V-1 pinning
def test_v5_is_pinned_pending_and_not_active():
    assert vocab.ACTIVE == vocab.V4
    assert vocab.PENDING == (vocab.V5,)
    assert vocab.V5 not in vocab.RETAINED
    assert V5_DOC["vocabulary_version"] == 5
    assert vocab.validate(V5_DOC, previous=_doc(vocab.V4)) == []


def test_v5_reproduces_from_its_authoring_source(tmp_path):
    import subprocess
    import sys
    out = tmp_path / "v5.json"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "food_search_vocabulary_authoring"
                                        / "author_vocabulary_v5.py"), str(out), str(ROOT)],
                   check=True, capture_output=True)
    assert out.read_bytes() == (vocab.ASSET_DIR / vocab.V5.file).read_bytes()


def test_v4_entries_are_unchanged_in_v5():
    v4 = {e["id"]: e for e in _doc(vocab.V4)["entries"]}
    assert all(BY_ID[cid] == entry for cid, entry in v4.items())
    assert set(_doc(vocab.V4)["brand_tokens"]) < set(V5_DOC["brand_tokens"])


# ------------------------------------------------- V-2/V-3 build-time rules
def test_every_composite_is_brand_plus_its_base_term():
    assert len(COMPOSITES) == 173
    for entry in COMPOSITES:
        base = BY_ID[entry["base"]]
        assert entry["search_term"] == entry["brand"] + " " + base["search_term"]
        assert entry["aliases"] == {"tr": [], "en": []}
        assert entry["brand"] in V5_DOC["brand_tokens"]
        assert "brand" not in base
        for lang in ("tr", "en"):
            assert entry["label"][lang].endswith(" " + base["label"][lang])


def test_every_term_in_the_permitted_set_passes_the_egress_screen(v5):
    assert len(v5.search_terms) == sum(
        e["kind"] == "concept" and e["status"] == "active" for e in V5_DOC["entries"])
    for term in v5.search_terms:
        assert fatsecret_egress_policy.withheld_search_rule(term) is None, term
        assert vocab.SEARCH_TERM_RE.fullmatch(term), term


def test_labels_use_native_brand_spelling_never_the_ascii_token():
    labels = {e["brand"]: e["label"]["tr"] for e in COMPOSITES}
    assert labels["pinar"].startswith("Pınar ")
    assert labels["ulker"].startswith("Ülker ")
    assert labels["sutas"].startswith("Sütaş ")
    assert labels["aytac"].startswith("Aytaç ")
    assert labels["mcdonalds"].startswith("McDonald's ")


def test_no_brand_token_is_an_alias_token_or_a_term_alone():
    tokens = {t for e in V5_DOC["entries"] if e["status"] == "active" for lang in ("tr", "en")
              for alias in e["aliases"][lang] for t in vocab.normalize(alias).split(" ")}
    assert not tokens & set(V5_DOC["brand_tokens"])
    terms = {e["search_term"] for e in V5_DOC["entries"] if e["kind"] == "concept"}
    assert not terms & set(V5_DOC["brand_tokens"])


def _first_composite(doc):
    return next(e for e in doc["entries"] if "brand" in e)


def _mutated(mutate):
    doc = copy.deepcopy(V5_DOC)
    mutate(doc)
    return vocab.validate(doc)


@pytest.mark.parametrize("mutate, fragment", [
    (lambda d: _first_composite(d).update(search_term="pinar whole milk"),
     "not brand + base search_term"),
    (lambda d: _first_composite(d).update(brand="nosuchbrand"), "not a brand token"),
    (lambda d: _first_composite(d).update(base="regional.simit"), "not an active plain"),
    (lambda d: _first_composite(d).update(aliases={"tr": ["pınar süt"], "en": []}),
     "composite has aliases"),
    (lambda d: _first_composite(d).update(refine=["dairy.milk_whole"]), "composite refines"),
    (lambda d: _first_composite(d).update(match="similar"), "match or qualifiers"),
    (lambda d: _first_composite(d)["label"].update(tr="Süt"), "label is not the brand"),
    (lambda d: _first_composite(d).update(id="branded.pinar.other"), "composite id"),
    (lambda d: d["entries"].append(copy.deepcopy(_first_composite(d))), "duplicate id"),
    (lambda d: d["brand_tokens"].__setitem__(slice(None), sorted(d["brand_tokens"] + ["gogsu"])),
     "token of an alias"),
    (lambda d: BY_ID_IN(d, "dairy.milk").update(search_term="pinar"), "brand token alone"),
])
def test_validator_refuses_composite_faults(mutate, fragment):
    assert any(fragment in error for error in _mutated(mutate)), fragment


def BY_ID_IN(doc, cid):
    return next(e for e in doc["entries"] if e["id"] == cid)


@pytest.mark.parametrize("word", sorted(vocab.COMPOSITE_DENIED_WORDS))
def test_excluded_product_lines_are_a_build_error(word):
    def mutate(doc):
        base = BY_ID_IN(doc, "dairy.milk")
        base["search_term"] = f"{word} milk"
        for entry in doc["entries"]:
            if entry.get("base") == "dairy.milk":
                entry["search_term"] = f"{entry['brand']} {word} milk"
    assert any("excluded product line" in error for error in _mutated(mutate))


def test_composites_need_version_five():
    doc = copy.deepcopy(V5_DOC)
    doc["vocabulary_version"] = 4
    assert any("unknown fields" in error for error in vocab.validate(doc))


# ------------------------------------------- V-4 approved_search_term
@pytest.mark.parametrize("value", [
    "pinar milk ", " pinar milk", "Pinar milk", "PINAR MILK", "pınar milk", "pinar  milk",
    "pinar", "starbucks", "pinar latte", "starbucks milk", "pinar milks", "pinarmilk",
    "pinar milk.", "milk pinar", b"pinar milk", None, 1, "",
])
def test_approved_search_term_refuses_near_misses(active_v5, value):
    assert vocab.approved_search_term(value) is False


def test_approved_search_term_accepts_exactly_the_pinned_set(active_v5):
    for entry in COMPOSITES:
        assert vocab.approved_search_term(entry["search_term"]) is True
    assert vocab.approved_search_term("milk") is True


def test_approved_search_term_fails_closed_without_a_vocabulary(monkeypatch):
    monkeypatch.setattr(vocab, "_loaded", False)
    assert vocab.approved_search_term("pinar milk") is False
    assert vocab.approved_search_term("milk") is False


def test_active_v4_does_not_approve_composite_terms():
    v4 = vocab.load_pin(vocab.V4)
    assert not {e["search_term"] for e in COMPOSITES} & v4.search_terms


def test_empty_vocabulary_is_refused():
    doc = copy.deepcopy(V5_DOC)
    doc["entries"] = []
    assert vocab.validate(doc) != []


# ------------------------------------------------------ resolver behaviour
def _options(v5, text):
    found = vocab.resolve_with(v5, text)
    assert found.kind == "brand", (text, found)
    return found.suggestions


@pytest.mark.parametrize("text, expected", [
    ("pınar süt", ["branded.pinar.dairy_milk", "branded.pinar.dairy_milk_whole"]),
    ("Pinar milk", ["branded.pinar.dairy_milk", "branded.pinar.dairy_milk_whole"]),
    ("McDonald's cheeseburger", ["branded.mcdonalds.prepared_cheeseburger"]),
    ("mcdonalds cheeseburger", ["branded.mcdonalds.prepared_cheeseburger"]),
    ("starbucks latte", ["branded.starbucks.drink_latte"]),
    ("ülker çikolata", ["branded.ulker.sweet_milk_chocolate",
                        "branded.ulker.sweet_dark_chocolate"]),
    ("heinz ketchup", ["branded.heinz.condiment_ketchup"]),
    # a brand beside a food it is not paired with: no option, never another food
    ("pınar latte", []), ("starbucks süt", []), ("kfc tavuk", []),
    # a regional food: its "similar" concepts are other foods
    # Regional identity: never yogurt for ayran nor a generic cheese for kaşar
    ("sütaş ayran", []), ("aytaç sucuk", []), ("pınar kaşar", []),
    ("pınar beyaz peynir", []), ("sütaş ayranı", []), ("yörsan kaşar peyniri", []),
])
def test_brand_query_offers_only_composites_of_the_typed_food(v5, text, expected):
    assert _options(v5, text) == expected


def test_brand_alone_offers_its_composites_bounded(v5):
    options = _options(v5, "Starbucks")
    assert len(options) == vocab.MAX_BRAND_OPTIONS
    assert all(BY_ID[cid]["brand"] == "starbucks" for cid in options)


def test_composites_are_never_resolved_or_suggested_from_typed_text(v5):
    for entry in COMPOSITES:
        for text in (entry["search_term"], entry["label"]["tr"], entry["label"]["en"]):
            found = vocab.resolve_with(v5, text)
            assert found.entry is None or "brand" not in found.entry, text
            if found.kind != "brand":
                assert not any("brand" in BY_ID[cid] for cid in found.suggestions), text
    assert not any("brand" in BY_ID[cid] for cid in v5.primary.values())
    assert not any("brand" in BY_ID[cid] for cid in v5.display_labels.values())


def test_v4_brand_behaviour_is_unchanged():
    v4 = vocab.load_pin(vocab.V4)
    assert vocab.resolve_with(v4, "pınar süt") == vocab.Resolution(
        "brand", None, [], ["dairy.milk"])


def test_ingredient_tier_resolves(v5):
    for text, cid in [("pul biber", "condiment.red_pepper_flakes"), ("maya", "baking.yeast"),
                      ("nar ekşisi", "condiment.pomegranate_molasses"),
                      ("baking soda", "baking.baking_soda"), ("kişniş", "choice.kisnis")]:
        assert vocab.resolve_with(v5, text).entry["id"] == cid


def test_contained_food_suggestions_need_a_tap(v5):
    found = vocab.resolve_with(v5, "tavuk göğsü ve pilav")
    assert found.kind == "none" and found.entry is None
    assert "poultry.chicken_breast" in found.suggestions


# --------------------------- suggestions keep the food the user named (F-C)
@pytest.mark.parametrize("text", [
    "glutensiz ekmek", "gluten free bread", "glutensiz makarna", "şekersiz çikolata",
    "sugar free gum", "diyabetik bisküvi", "kolesterol düşürücü yağ",
    "tansiyon için çay", "coca cola zero", "light süt", "vegan peynir",
])
def test_a_suggestion_never_drops_a_qualifier(v5, text):
    assert vocab.resolve_with(v5, text) == vocab.Resolution("none", None, [], [])


@pytest.mark.parametrize("text, expected", [
    # the qualifier belongs to a food the vocabulary knows
    ("laktozsuz süt ve muz", ["dairy.milk_lactose_free", "fruit.banana"]),
    # neither word changes the food here
    ("baby spinach", ["veg.spinach"]), ("bebek ıspanak", ["veg.spinach"]),
    ("bebek havuç", ["veg.carrot"]), ("free range egg", ["egg.egg"]),
    # a typo in the qualifier still finds the qualified food first
    ("laktosuz süt", ["dairy.milk_lactose_free", "dairy.milk"]),
])
def test_qualifier_guard_keeps_matching_suggestions(v5, text, expected):
    assert vocab.resolve_with(v5, text).suggestions == expected


@pytest.mark.parametrize("text, expected", [
    ("pizza margarita", ["prepared.pizza"]),
    ("büyük boy pizza margarita", ["prepared.pizza"]),
    ("margarita pizza büyük", ["prepared.margherita_pizza", "prepared.pizza"]),
])
def test_words_of_a_longer_name_do_not_suggest_another_food(v5, text, expected):
    found = vocab.resolve_with(v5, text)
    assert (found.kind, found.suggestions) == ("none", expected)
    assert vocab.resolve_with(v5, "margarita").entry["id"] == "drink.cocktail_margarita"


@pytest.mark.parametrize("text, expected", [
    # "pirzola" alone is lamb chop; the query names pork chop
    ("yaprak sarma domuz pirzola", ["prepared.stuffed_grape_leaves", "meat.pork_chop"]),
    # chicken is withheld beside the typo match; sorbet does not take its place
    ("tavuk suyu sorbe", ["prepared.chicken_soup", "condiment.chicken_broth"]),
])
def test_a_withheld_suggestion_is_not_replaced_by_another_food(v5, text, expected):
    assert vocab.resolve_with(v5, text).suggestions == expected


@pytest.mark.parametrize("text, opposite, expected", [
    ("şekerli kola", "drink.diet_cola", ["drink.cola"]),
    ("derisiz tavuk göğsü", "poultry.chicken_breast_skin_on",
     ["poultry.chicken_breast", "poultry.chicken"]),
])
def test_typo_fallback_never_offers_the_opposite_qualifier(v5, text, opposite, expected):
    assert vocab.resolve_with(v5, text).suggestions == expected
    # v5 behaviour only: the active version's typo suggestions do not change
    v4 = vocab.load_pin(vocab.V4)
    assert opposite in v4.suggest(text, 3)


def test_maya_and_mayo_stay_separate_foods(v5):
    for text, cid in [("maya", "baking.yeast"), ("mayo", "condiment.mayonnaise")]:
        assert vocab.resolve_with(v5, text) == vocab.Resolution(
            "concept", v5.entries[cid], [], [])
    for text, expected in [("mayaa", ["baking.yeast"]), ("mayoo", ["condiment.mayonnaise"])]:
        assert vocab.resolve_with(v5, text).suggestions == expected
    # one edit from both: both are shown, nothing is chosen for the user
    for text in ("mayi", "maye", "mayy"):
        found = vocab.resolve_with(v5, text)
        assert found.kind == "none" and found.entry is None
        assert set(found.suggestions) == {"baking.yeast", "condiment.mayonnaise"}


# ------------------------------------------------- V-5/V-6/V-7 the route
class _Response:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class FakeSession:
    def __init__(self):
        self.gets, self.posts = [], []

    def post(self, url, **kwargs):
        self.posts.append(url)
        return _Response({"access_token": "synthetic-token", "expires_in": 86400})

    def get(self, url, **kwargs):
        self.gets.append(dict(kwargs.get("params") or {}))
        return _Response({"foods": {"food": [
            {"food_id": "35755", "food_name": "Milk", "brand_name": "Pınar"},
            {"food_id": "35756", "food_name": "Whole Milk", "brand_name": ""}]}})


@pytest.fixture
def transport(monkeypatch, food_search_reopened, active_v5):
    session = FakeSession()
    monkeypatch.setattr(fatsecret, "_get_fs_session", lambda: session)
    monkeypatch.setitem(fatsecret._fs_token_cache, "token", None)
    monkeypatch.setitem(fatsecret._fs_token_cache, "expires_at", 0)
    monkeypatch.setenv("FATSECRET_CLIENT_ID", "synthetic-client")
    monkeypatch.setenv("FATSECRET_CLIENT_SECRET", "synthetic-secret")

    @contextlib.contextmanager
    def slot():
        yield
    monkeypatch.setattr(mobile_food_discovery, "blocking_concurrency_slot", slot)
    return session


@pytest.fixture
def headers(make_user, monkeypatch):
    user = make_user("brand-" + uuid.uuid4().hex[:8])
    monkeypatch.setattr(mobile_auth, "authenticate_access", lambda raw: mobile_auth.MobilePrincipal(
        user, SimpleNamespace(id=1), {"sub": user.cognito_sub}))
    return {"Authorization": "Bearer opaque-test", food_display_locale.HEADER: "tr"}


def _typed(client, headers, text):
    return client.post(PREFIX + "/foods/search", json={"q": text}, headers=headers)


def _tap(client, headers, cid):
    return client.get(PREFIX + "/foods/search", query_string={"concept": cid}, headers=headers)


def _outbound(session):
    return [params["search_expression"] for params in session.gets
            if params.get("method") == "foods.search"]


@pytest.mark.parametrize("text", ["pınar süt", "Pinar milk", "pinar milk", "Starbucks",
                                  "McDonald's cheeseburger", "starbucks latte", "sütaş ayran"])
def test_typed_brand_query_makes_no_provider_call(raw_client, headers, transport, text):
    response = _typed(raw_client, headers, text)
    assert response.status_code == 200
    body = response.get_json()
    assert body["foods"] == [] and body["resolution"]["kind"] == "brand"
    assert set(body["resolution"]) == {"vocabulary_version", "kind", "similar", "options"}
    assert transport.gets == [] and transport.posts == []


def test_tap_sends_exactly_the_pinned_composite_term(raw_client, headers, transport):
    options = _typed(raw_client, headers, "pınar süt").get_json()["resolution"]["options"]
    assert [o["id"] for o in options] == ["branded.pinar.dairy_milk",
                                          "branded.pinar.dairy_milk_whole"]
    assert options[0]["label"] == {"tr": "Pınar Süt", "en": "Pınar Milk"}
    assert set(options[0]) == {"id", "kind", "label", "match"}
    response = _tap(raw_client, headers, options[0]["id"])
    assert response.status_code == 200
    assert _outbound(transport) == ["pinar milk"]


def test_composite_results_show_provider_names_verbatim(raw_client, headers, transport):
    foods = _tap(raw_client, headers, "branded.pinar.dairy_milk").get_json()["foods"]
    assert [(f["name"], f["display_name"]) for f in foods] == [
        ("Milk", "Milk"), ("Whole Milk", "Whole Milk")]
    assert foods[0]["brand"] == "Pınar"
    # The same provider names from a plain concept still get the PD8 label.
    plain = _tap(raw_client, headers, "dairy.milk").get_json()["foods"]
    assert plain[0]["display_name"] == "Süt"


def test_name_fields_relabel_off_is_verbatim():
    assert food_display_locale.name_fields("Milk", "tr", relabel=False) == {
        "display_name": "Milk", "display_name_locale": "en"}


def _fuzz_queries():
    rng = random.Random(20261218)
    brands = V5_DOC["brand_tokens"] + ["Pınar", "Ülker", "Sütaş", "McDonald's", "Lay's"]
    aliases = [a for e in V5_DOC["entries"] for lang in ("tr", "en") for a in e["aliases"][lang]]
    labels = [e["label"][lang] for e in COMPOSITES for lang in ("tr", "en")]
    queries = []
    for _ in range(250):
        mode = rng.randrange(6)
        if mode == 0:
            queries.append(rng.choice(brands) + " " + rng.choice(aliases))
        elif mode == 1:
            queries.append(rng.choice(aliases) + " " + rng.choice(brands))
        elif mode == 2:
            queries.append(rng.choice(labels))
        elif mode == 3:
            queries.append(rng.choice(COMPOSITES)["search_term"] + rng.choice(["", "s", " x"]))
        elif mode == 4:
            queries.append(rng.choice(brands) + " " + rng.choice(["ahmet", "2 adet", "lütfen"]))
        else:
            queries.append(rng.choice(brands))
    return [q.strip() for q in queries if 2 <= len(q.strip()) <= 100]


def test_typed_strings_outside_the_permitted_set_never_reach_the_transport(
        raw_client, headers, transport, v5):
    """Property: a typed query sends nothing, or exactly the pinned term of
    the plain concept it resolved to. No composite term ever leaves without a
    tap, and nothing outside the permitted set S ever leaves."""
    composite_terms = {e["search_term"] for e in COMPOSITES}
    for query in _fuzz_queries():
        before = len(transport.gets)
        body = _typed(raw_client, headers, query).get_json()
        sent = _outbound(transport)[before:]
        assert all(term in v5.search_terms for term in sent), query
        assert not set(sent) & composite_terms, query
        if body.get("resolution", {}).get("kind") != "concept":
            assert sent == [], query


def test_envelope_unchanged_for_other_kinds(raw_client, headers, transport):
    concept = _typed(raw_client, headers, "tavuk göğsü").get_json()["resolution"]
    assert set(concept) == {"vocabulary_version", "kind", "concept", "refine"}
    none = _typed(raw_client, headers, "zzzz qqq").get_json()["resolution"]
    assert set(none) == {"vocabulary_version", "kind", "suggestions"}
    before = len(transport.gets)
    withheld = _typed(raw_client, headers, "benim diyabetim var pınar süt").get_json()
    assert withheld == {"foods": []}
    assert len(transport.gets) == before


def test_barcode_route_stays_disabled_when_food_search_is_released(
        app, raw_client, headers, monkeypatch, active_v5):
    from app.services import launch_food_search
    session = FakeSession()
    monkeypatch.setattr(fatsecret, "_get_fs_session", lambda: session)
    monkeypatch.setitem(app.config, launch_food_search.FLAG_KEY, True)
    response = raw_client.get(PREFIX + "/foods/barcode?code=5000159407236", headers=headers)
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == launch_food_search.ERROR_CODE
    assert session.gets == [] and session.posts == []


def test_logs_carry_no_composite_id_or_brand(raw_client, headers, transport, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    _typed(raw_client, headers, "pınar süt")
    _tap(raw_client, headers, "branded.pinar.dairy_milk")
    text = caplog.text.lower()
    for fragment in ("pinar", "pınar", "branded.", "dairy_milk"):
        assert fragment not in text


# ------------------------------------------- no runtime concatenation (V-5)
def test_no_runtime_brand_and_term_concatenation():
    """The only expression joining a brand and a search term in app/ is the
    build-time comparison inside ``_validate_composites``."""
    offenders = []
    for path in (ROOT / "app").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if not isinstance(node, (ast.JoinedStr, ast.BinOp)):
                continue
            source = ast.unparse(node)
            if "brand" not in source or "search_term" not in source:
                continue
            owner = node
            while owner in parents and not isinstance(owner, ast.FunctionDef):
                owner = parents[owner]
            name = getattr(owner, "name", "")
            if not (path.name == "food_search_vocabulary.py" and name == "_validate_composites"):
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert offenders == []


# -------------------- v5 terms cannot leave while the boundary is closed
COMPOSITE_TERMS = sorted({e["search_term"] for e in COMPOSITES})


@pytest.fixture
def inactive_v5(monkeypatch):
    """The real loader: ACTIVE (v4) is loaded, v5 is not."""
    monkeypatch.setattr(vocab, "_loaded", None)
    yield
    monkeypatch.setattr(vocab, "_loaded", None)


def test_v5_terms_are_not_approved_while_v5_is_inactive(app, inactive_v5):
    with app.app_context():
        assert vocab.current().version == vocab.ACTIVE == vocab.V4 or \
            vocab.current().version == 4
        assert not any(vocab.approved_search_term(term) for term in COMPOSITE_TERMS)
        assert vocab.concept("branded.pinar.dairy_milk") is None


def test_transport_backstop_refuses_v5_terms_while_v5_is_inactive(
        app, food_search_reopened, inactive_v5, monkeypatch):
    session = FakeSession()
    monkeypatch.setattr(fatsecret, "_get_fs_session", lambda: session)
    with app.test_request_context():
        assert fatsecret._food_search_raw("pinar milk") is None
        for term in COMPOSITE_TERMS:
            with pytest.raises(fatsecret.ProviderRequestWithheld):
                fatsecret._fs_get("https://platform.fatsecret.com/rest/server.api",
                                  params={"method": "foods.search",
                                          "search_expression": term})
    assert session.gets == [] and session.posts == []


def test_composite_tap_is_refused_while_v5_is_inactive(
        raw_client, headers, food_search_reopened, inactive_v5, monkeypatch):
    session = FakeSession()
    monkeypatch.setattr(fatsecret, "_get_fs_session", lambda: session)
    response = _tap(raw_client, headers, "branded.pinar.dairy_milk")
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "INVALID_FOOD_CONCEPT"
    assert session.gets == [] and session.posts == []


def test_closed_food_search_gate_refuses_composites_even_with_v5_loaded(
        raw_client, headers, active_v5, monkeypatch):
    from app.services import launch_food_search
    session = FakeSession()
    monkeypatch.setattr(fatsecret, "_get_fs_session", lambda: session)
    tapped = _tap(raw_client, headers, "branded.pinar.dairy_milk")
    typed = _typed(raw_client, headers, "pınar süt")
    for response in (tapped, typed):
        assert response.status_code == 404
        assert response.get_json()["error"]["code"] == launch_food_search.ERROR_CODE
    assert session.gets == [] and session.posts == []
