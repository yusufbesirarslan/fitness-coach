"""PD8 Turkish Food Search localisation: vocabulary, resolver and egress proofs.

Synthetic queries and a fake provider transport only; no real provider call.
"""
import contextlib
import copy
import hashlib
import json
import logging
import random
import uuid
from types import SimpleNamespace

import pytest

from app.services import fatsecret, fatsecret_egress_policy, mobile_auth, mobile_food_discovery
from app.services import food_search_vocabulary as vocab

PREFIX = "/api/v1/nutrition"
ASSET = vocab.ASSET_DIR / vocab.ACTIVE.file


def _doc():
    return json.loads(ASSET.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def vocabulary():
    return vocab.load_pin(vocab.ACTIVE)


# ----------------------------------------------------------------- artifact
def test_active_artifact_matches_its_pin_and_is_canonical():
    data = ASSET.read_bytes()
    assert hashlib.sha256(data).hexdigest() == vocab.ACTIVE.sha256
    assert vocab.canonical_bytes(json.loads(data)) == data
    assert vocab.validate(json.loads(data)) == []


@pytest.mark.parametrize("pin", vocab.RETAINED)
def test_every_retained_version_loads_for_rollback(pin):
    assert vocab.load_pin(pin).version >= 1


def test_artifact_carries_no_provider_identity_or_nutrition():
    text = ASSET.read_text(encoding="utf-8").lower()
    for forbidden in ("food_id", "serving_id", "calories", "carbohydrate", "kcal",
                      "fatsecret.com"):
        assert forbidden not in text

    def numbers(node, key=None):
        if isinstance(node, dict):
            for child_key, child in node.items():
                yield from numbers(child, child_key)
        elif isinstance(node, list):
            for child in node:
                yield from numbers(child, key)
        elif isinstance(node, (int, float)) and not isinstance(node, bool):
            yield key
    # The only numbers are version fields: no nutrition value can hide here.
    assert set(numbers(_doc())) == {"schema_version", "vocabulary_version", "since"}
    for entry in _doc()["entries"]:
        assert set(entry) <= {"id", "kind", "status", "since", "group", "label", "aliases",
                              "search_term", "match", "qualifiers", "refine", "options",
                              "similar"}


def test_every_approved_search_term_is_ascii_and_passes_egress_screening(vocabulary):
    assert len(vocabulary.search_terms) >= 200
    for term in vocabulary.search_terms:
        assert term.isascii() and term == term.lower() == term.strip()
        assert fatsecret_egress_policy.withheld_search_rule(term) is None


def test_launch_seed_size():
    stats_concepts = [e for e in _doc()["entries"] if e["kind"] == "concept"]
    aliases = sum(len(e["aliases"]["tr"]) + len(e["aliases"]["en"]) for e in _doc()["entries"])
    assert len(stats_concepts) >= 200 and aliases >= 600


# ------------------------------------------------------------ normalisation
@pytest.mark.parametrize("text, key", [
    ("Tavuk Göğsü", "tavuk gogsu"),
    ("TAVUK GÖĞSÜ", "tavuk gogsu"),
    ("tavuk gogsu", "tavuk gogsu"),
    ("  tavuk   göğsü  ", "tavuk gogsu"),
    ("tavuk-göğsü", "tavuk gogsu"),
    ("IŞIK", "isik"), ("İzmir", "izmir"), ("ılık", "ilik"),
    ("şeker", "seker"),             # decomposed ş
    ("İrmik", "irmik"),             # decomposed İ
    ("ya​ğ", "yag"),                 # zero-width space removed
    ("fıstık ezmesi", "fistik ezmesi"),
    ("Âlâ", "ala"),
    ("2% milk", "2% milk"),
    ("Peanut Butter", "peanut butter"),
])
def test_normalize(text, key):
    assert vocab.normalize(text) == key


@pytest.mark.parametrize("text", ["", "   ", "--", "tavuk😀", "ｔａｖｕｋ", "фасоль", "a@b",
                                  "x" * 101, None, 42, "tavuk\x00", "naïve"])
def test_unnormalisable_text_never_matches(text):
    assert vocab.normalize(text) is None
    assert vocab.resolve(text).kind == "none"


def test_plural_fold_is_conservative():
    assert vocab.plural_fold("yumurtalar") == "yumurta"
    assert vocab.plural_fold("eggs") == "egg"
    assert vocab.plural_fold("glass") is None
    assert vocab.plural_fold("yag") is None
    # Word order is never folded.
    assert vocab.variant_keys("milk chocolate") == []


# --------------------------------------------------------------- resolution
@pytest.mark.parametrize("query, concept, term", [
    ("tavuk göğsü", "poultry.chicken_breast", "chicken breast"),
    ("yulaf ezmesi", "grain.rolled_oats", "rolled oats"),
    ("fıstık ezmesi", "spread.peanut_butter", "peanut butter"),
    ("tam buğday ekmeği", "bread.whole_wheat", "whole wheat bread"),
    ("haşlanmış yumurta", "egg.boiled", "boiled egg"),
    ("Tavuk Gogsu", "poultry.chicken_breast", "chicken breast"),
    ("yumurtalar", "egg.egg", "egg"),
    ("chicken breast", "poultry.chicken_breast", "chicken breast"),
    ("çiğ tavuk göğsü", "poultry.chicken_breast_raw", "raw chicken breast"),
    ("pişmiş pirinç", "grain.rice_white_cooked", "cooked white rice"),
    ("çiğ pirinç", "grain.rice_white_dry", "white rice uncooked"),
    ("yağsız süt", "dairy.milk_skim", "skim milk"),
])
def test_founder_and_qualifier_examples_resolve(vocabulary, query, concept, term):
    result = vocab.resolve_with(vocabulary, query)
    assert result.kind == "concept" and result.entry["id"] == concept
    assert result.entry["search_term"] == term


@pytest.mark.parametrize("query, entry", [
    ("simit", "regional.simit"), ("Börek", "regional.borek"), ("labne", "regional.labne"),
    ("beyaz peynir", "regional.beyaz_peynir"), ("kaşar", "regional.kasar"),
    ("sucuk", "regional.sucuk"), ("ayran", "regional.ayran"),
])
def test_regional_foods_are_never_an_exact_concept(vocabulary, query, entry):
    result = vocab.resolve_with(vocabulary, query)
    assert result.kind == "regional" and result.entry["id"] == entry
    for ref in result.entry["similar"]:
        assert vocabulary.entries[ref]["kind"] == "concept"


@pytest.mark.parametrize("query, entry", [("yağ", "choice.oil"), ("fasulye", "choice.beans"),
                                          ("biber", "choice.pepper"), ("peynir", "choice.cheese")])
def test_polysemous_words_ask_for_a_choice(vocabulary, query, entry):
    result = vocab.resolve_with(vocabulary, query)
    assert result.kind == "choice" and result.entry["id"] == entry
    assert len(result.entry["options"]) >= 2


def test_brand_queries_never_reach_the_provider_mapping(vocabulary):
    result = vocab.resolve_with(vocabulary, "Banvit tavuk göğsü")
    assert result.kind == "brand" and result.entry is None
    assert result.similar == ["poultry.chicken_breast"]
    assert vocab.resolve_with(vocabulary, "ülker").similar == []


def test_unmatched_query_is_none_with_vocabulary_suggestions(vocabulary):
    result = vocab.resolve_with(vocabulary, "tavuk göğüsü")   # misspelling, not an alias
    assert result.kind == "none"
    assert "poultry.chicken_breast" in result.suggestions


def test_partial_typing_suggests_but_never_resolves(vocabulary):
    assert vocab.resolve_with(vocabulary, "yulaf ez").kind == "none"
    assert vocabulary.suggest("yulaf ez")[0] == "grain.rolled_oats"
    assert vocabulary.suggest("tavuk g")[0] == "poultry.chicken_breast"
    assert vocabulary.suggest("y") == []


# ------------------------------------------------------- validator controls
def _mutated(mutate):
    doc = copy.deepcopy(_doc())
    mutate(doc)
    return vocab.validate(doc)


def _entry(doc, cid):
    return next(e for e in doc["entries"] if e["id"] == cid)


@pytest.mark.parametrize("mutate, fragment", [
    (lambda d: _entry(d, "fruit.apple")["aliases"]["tr"].append("muz"), "collides"),
    (lambda d: _entry(d, "fruit.apple")["aliases"]["tr"].append("muzlar"), "collides"),
    (lambda d: _entry(d, "fruit.apple")["aliases"]["tr"].append("simit"), "protected"),
    (lambda d: _entry(d, "fruit.apple").update(search_term="my insulin"), "egress"),
    (lambda d: _entry(d, "fruit.apple").update(search_term="Apple"), "search_term"),
    (lambda d: _entry(d, "fruit.apple").update(search_term="apple; drop"), "search_term"),
    (lambda d: _entry(d, "fruit.apple").update(refine=["no.such"]), "reference"),
    (lambda d: _entry(d, "choice.oil").update(options=["oil.olive_oil"]), "options"),
    (lambda d: _entry(d, "fruit.apple").update(id="Fruit.Apple"), "id"),
    (lambda d: _entry(d, "fruit.apple").update(match="maybe"), "match"),
    (lambda d: _entry(d, "fruit.apple").update(qualifiers={"state": "fresh"}), "qualifiers"),
    (lambda d: _entry(d, "fruit.apple").update(food_id="1"), "unknown fields"),
    (lambda d: _entry(d, "fruit.apple")["aliases"]["tr"].append("elma😀"), "normalisable"),
    (lambda d: d["brand_tokens"].append("elma"), "brand"),
    (lambda d: d.update(schema_version=2), "schema_version"),
    (lambda d: _entry(d, "fruit.apple").update(since=d["vocabulary_version"] + 1), "since"),
])
def test_validator_refuses(mutate, fragment):
    errors = _mutated(mutate)
    assert errors and any(fragment in message for message in errors), errors


def test_backward_compatibility_rules():
    old = _doc()

    def bumped(mutate):
        doc = copy.deepcopy(old)
        doc["vocabulary_version"] = old["vocabulary_version"] + 1
        mutate(doc)
        return vocab.validate(doc, previous=old)

    assert bumped(lambda d: None) == []
    added = {"id": "fruit.jackfruit", "kind": "concept", "status": "active",
             "since": old["vocabulary_version"] + 1,
             "group": "fruit", "label": {"tr": "Jak meyvesi", "en": "Jackfruit"},
             "search_term": "jackfruit", "match": "exact", "qualifiers": {}, "refine": [],
             "aliases": {"tr": ["jak meyvesi"], "en": ["jackfruit"]}}
    assert bumped(lambda d: d["entries"].append(added)) == []
    assert bumped(lambda d: _entry(d, "fruit.apple").update(status="retired")) == []
    assert any("removed" in e for e in bumped(
        lambda d: d["entries"].remove(_entry(d, "fruit.apple"))))
    assert any("qualifiers changed" in e for e in bumped(
        lambda d: _entry(d, "grain.rice_white_dry").update(qualifiers={"state": "cooked"})))
    assert any("promoted" in e for e in bumped(
        lambda d: _entry(d, "grain.rice_pilaf").update(match="exact")))
    same_version = copy.deepcopy(old)
    assert any("increase" in e for e in vocab.validate(same_version, previous=old))


def test_digest_mismatch_fails_closed(tmp_path):
    (tmp_path / "v.json").write_bytes(ASSET.read_bytes() + b" ")
    with pytest.raises(ValueError):
        vocab.load_pin(vocab.Pin("v.json", vocab.ACTIVE.sha256), asset_dir=tmp_path)


# ------------------------------------------------- route + egress (mocked)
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
            {"food_id": "35755", "food_name": "Chicken Breast", "brand_name": ""}]}})


@pytest.fixture
def transport(monkeypatch, food_search_reopened):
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
    user = make_user("pd8-" + uuid.uuid4().hex[:8])
    monkeypatch.setattr(mobile_auth, "authenticate_access", lambda raw: mobile_auth.MobilePrincipal(
        user, SimpleNamespace(id=1), {"sub": user.cognito_sub}))
    return {"Authorization": "Bearer opaque-test"}


def _search(client, headers, **params):
    # F5: typed text is a POST body; only a concept identifier rides in the URL.
    if set(params) == {"q"}:
        return client.post(PREFIX + "/foods/search", json=params, headers=headers)
    return client.get(PREFIX + "/foods/search", query_string=params, headers=headers)


def _outbound(session):
    return [params["search_expression"] for params in session.gets
            if params.get("method") == "foods.search"]


def test_concept_parameter_sends_only_the_approved_term(raw_client, headers, transport):
    response = _search(raw_client, headers, concept="grain.rice_white_cooked")
    assert response.status_code == 200
    body = response.get_json()
    assert body["foods"][0]["food_id"] == "35755"
    assert body["resolution"]["kind"] == "concept"
    assert body["resolution"]["concept"]["search_term"] == "cooked white rice"
    assert _outbound(transport) == ["cooked white rice"]


@pytest.mark.parametrize("params", [
    {"concept": "no.such_concept"}, {"concept": "regional.simit"}, {"concept": "choice.oil"},
    {"concept": "Poultry.Chicken"}, {"concept": "x" * 65}, {"concept": ""},
    {"concept": "chicken breast"}, {"concept": "poultry.chicken_breast", "q": "tavuk"},
])
def test_invalid_concept_is_refused_before_any_egress(raw_client, headers, transport, params):
    response = _search(raw_client, headers, **params)
    assert response.status_code == 400
    assert response.get_json()["error"]["code"] == "INVALID_FOOD_CONCEPT"
    assert transport.gets == [] and transport.posts == []


@pytest.mark.parametrize("query, kind", [("simit", "regional"), ("yağ", "choice"),
                                         ("pınar süt", "brand"), ("Ülker", "brand")])
def test_local_outcomes_make_no_provider_call(raw_client, headers, transport, query, kind):
    response = _search(raw_client, headers, q=query)
    assert response.status_code == 200
    body = response.get_json()
    assert body["foods"] == [] and body["resolution"]["kind"] == kind
    assert transport.gets == [] and transport.posts == []


def test_wire_shapes(raw_client, headers, transport):
    concept = _search(raw_client, headers, q="tavuk göğsü").get_json()["resolution"]
    assert set(concept) == {"vocabulary_version", "kind", "concept", "refine"}
    assert set(concept["concept"]) == {"id", "kind", "label", "match", "search_term"}
    assert {item["id"] for item in concept["refine"]} >= {"poultry.chicken_breast_raw"}
    choice = _search(raw_client, headers, q="biber").get_json()["resolution"]
    assert set(choice) == {"vocabulary_version", "kind", "entry", "options"}
    regional = _search(raw_client, headers, q="labne").get_json()["resolution"]
    assert set(regional) == {"vocabulary_version", "kind", "entry", "similar"}
    assert regional["similar"][0]["match"] in vocab.MATCHES
    none = _search(raw_client, headers, q="zzzz qqq").get_json()["resolution"]
    assert set(none) == {"vocabulary_version", "kind", "suggestions"}


def test_withheld_query_keeps_the_unchanged_envelope(raw_client, headers, transport):
    response = _search(raw_client, headers, q="benim diyabetim var tavuk göğsü")
    assert response.get_json() == {"foods": []}
    assert transport.gets == []


def _fuzz_queries():
    rng = random.Random(20261204)
    doc = _doc()
    aliases = [a for e in doc["entries"] for lang in ("tr", "en") for a in e["aliases"][lang]]
    letters = "abcçdefgğhıijklmnoöprsştuüvyz "
    queries = []
    for _ in range(150):
        base = rng.choice(aliases)
        mode = rng.randrange(5)
        if mode == 0:
            queries.append(base)
        elif mode == 1:
            queries.append(base + " " + rng.choice(["ahmet", "bugün", "2 adet", "lütfen"]))
        elif mode == 2:
            queries.append(base[: max(2, len(base) - rng.randrange(1, 4))])
        elif mode == 3:
            queries.append("".join(rng.choice(letters) for _ in range(rng.randrange(2, 14))))
        else:
            queries.append(rng.choice(aliases) + " " + rng.choice(aliases))
    return [q.strip() for q in queries if 2 <= len(q.strip()) <= 100]


def test_mapping_never_forwards_user_fragments(raw_client, headers, transport, vocabulary):
    """Property (FD-3 vocabulary-only egress): every provider search expression
    is the approved term of a recognised concept; nothing else ever leaves."""
    for query in _fuzz_queries():
        before = len(transport.gets)
        response = _search(raw_client, headers, q=query)
        assert response.status_code == 200, query
        body = response.get_json()
        sent = _outbound(transport)[before:] if len(transport.gets) > before else []
        kind = body.get("resolution", {}).get("kind")
        if fatsecret_egress_policy.withheld_search_rule(query) is not None:
            assert sent == []
        elif kind == "concept":
            assert sent == [body["resolution"]["concept"]["search_term"]]
            assert sent[0] in vocabulary.search_terms
        else:
            assert sent == [], query


def test_resolver_logs_no_query_text(raw_client, headers, transport, caplog):
    caplog.set_level(logging.DEBUG)
    for query in ("tavuk göğsü", "simit", "yağ", "pınar süt", "zzzz qqq"):
        _search(raw_client, headers, q=query)
    text = caplog.text.lower()
    for fragment in ("tavuk", "simit", "pınar", "zzzz", "poultry.chicken_breast", "regional."):
        assert fragment not in text


def test_unavailable_vocabulary_fails_closed(raw_client, headers, transport, monkeypatch):
    # FD-3: without the pinned vocabulary nothing is searched (no Option A fallback).
    monkeypatch.setattr(vocab, "_loaded", False)
    response = _search(raw_client, headers, q="tavuk göğsü")
    assert response.status_code == 200
    assert response.get_json() == {"foods": [], "resolution": {
        "vocabulary_version": 0, "kind": "none", "suggestions": []}}
    assert _outbound(transport) == [] and transport.posts == []
    refused = _search(raw_client, headers, concept="poultry.chicken_breast")
    assert refused.status_code == 400


def test_closed_release_gate_still_answers_before_resolution(raw_client, headers, monkeypatch):
    session = FakeSession()
    monkeypatch.setattr(fatsecret, "_get_fs_session", lambda: session)
    response = _search(raw_client, headers, concept="poultry.chicken_breast")
    assert response.status_code == 404
    assert response.get_json()["error"]["code"] == "FOOD_SEARCH_UNAVAILABLE"
    assert session.gets == [] and session.posts == []


# ------------------------------------------------------- qualification gate
def _qualification():
    import importlib.util
    path = vocab.ASSET_DIR.parents[2] / "qualification" / "food_search_localization" \
        / "run_qualification.py"
    spec = importlib.util.spec_from_file_location("pd8_qualification", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("corpus", ["corpus_v1", "holdout_v1"])
def test_synthetic_corpus_meets_the_launch_target(vocabulary, corpus):
    qualification = _qualification()
    summary = qualification.summarize(qualification.score(
        vocabulary, qualification.load_corpus(corpus)))
    assert summary["representative_correct_resolution"]["rate"] >= 0.95
    assert summary["unsafe_false_equivalence"] == []
    for category in ("sensitive_malicious", "unmatched"):
        assert summary["by_category"][category]["rate"] == 1.0


def test_generated_typos_never_resolve_to_a_different_food(vocabulary):
    # Fuzzy matching only ever suggests, so a typo auto-resolves elsewhere
    # only when it IS another food's exact name (tuz/muz). Those pairs are
    # listed exhaustively and reviewed; a sampled hit must be one of them.
    qualification = _qualification()
    report = qualification.stress(vocabulary)
    assert report["totals"]["n"] > 1000
    reviewed = qualification.reviewed_neighbours()
    assert [w for w in report["wrong_auto"]
            if tuple(sorted((w["intended"], w["got"]))) not in reviewed] == []


def test_every_one_edit_neighbour_pair_is_reviewed(vocabulary):
    qualification = _qualification()
    found = {tuple(item["pair"]) for item in qualification.one_edit_neighbours(vocabulary)}
    assert found == qualification.reviewed_neighbours()


def test_golden_parity_file_is_current(vocabulary):
    qualification = _qualification()
    path = vocab.ASSET_DIR.parents[2] / "qualification" / "food_search_localization" \
        / "golden_v1.json"
    corpora = [qualification.load_corpus(n) for n in ("corpus_v1", "holdout_v1")]
    expected = qualification.golden(vocabulary, corpora)
    assert json.loads(path.read_text(encoding="utf-8")) == expected


def test_mobile_wire_fixtures_are_current():
    qualification = _qualification()
    path = vocab.ASSET_DIR.parents[2] / "qualification" / "food_search_localization" \
        / "wire_examples_v1.json"
    assert json.loads(path.read_text(encoding="utf-8")) == qualification.wire_examples()


@pytest.mark.parametrize("pin", vocab.RETAINED)
def test_authoring_source_reproduces_the_pinned_artifact(tmp_path, pin):
    import subprocess
    import sys
    root = vocab.ASSET_DIR.parents[2]
    out = tmp_path / pin.file
    source = "author_" + pin.file.replace(".json", ".py")
    subprocess.run([sys.executable, str(root / "scripts" / "food_search_vocabulary_authoring"
                                        / source), str(out), str(root)],
                   check=True, capture_output=True)
    assert out.read_bytes() == (vocab.ASSET_DIR / pin.file).read_bytes()
