"""V12-11: vocabulary v4 applies the vocabulary findings of the focused PD8
re-review of v3 (F-01 separate handling, F-02, F-03, F-05).

The approved v3 artifact (90db2f67…) is unchanged and stays retained; v4 is a
compatible successor. Only the entries listed in the authoring source change.
"""
import json

import pytest

from app.services import food_search_vocabulary as vocab


def _doc(pin):
    return json.loads((vocab.ASSET_DIR / pin.file).read_text(encoding="utf-8"))


V3 = {e["id"]: e for e in _doc(vocab.V3)["entries"]}
V4 = {e["id"]: e for e in _doc(vocab.V4)["entries"]}
CHANGED = {"prepared.hamburger", "poultry.chicken_nuggets", "meat.beef_steak",
           "bread.tortilla", "sports.mass_gainer", "prepared.blt", "sweet.baklava",
           "prepared.chicken_wrap"}


@pytest.fixture(scope="module")
def v3():
    return vocab.load_pin(vocab.V3)


@pytest.fixture(scope="module")
def v4():
    return vocab.load_pin(vocab.V4)


def _resolved(vocabulary, text):
    found = vocab.resolve_with(vocabulary, text)
    return found.entry["id"] if found.entry is not None else found.kind


def test_v4_is_active_and_a_compatible_successor_of_the_approved_v3():
    assert vocab.ACTIVE == vocab.V4
    assert vocab.RETAINED == (vocab.V4, vocab.V3, vocab.V2, vocab.V1)
    assert vocab.V3.sha256 == "90db2f67e535dbb4f5f9b5853860bc7a9367bc1af262eae5107e8ecc2a3b54f2"
    assert vocab.validate(_doc(vocab.V4), previous=_doc(vocab.V3)) == []
    assert _doc(vocab.V4)["brand_tokens"] == _doc(vocab.V3)["brand_tokens"]


def test_only_the_reviewed_entries_change():
    changed = {cid for cid in V3 if V3[cid] != V4[cid]}
    assert changed == CHANGED
    assert {cid for cid in V4 if cid not in V3} == {
        "sweet.baklava_pistachio", "sweet.baklava_walnut",
        "prepared.pasta_tomato_sauce_generic", "sweet.chocolate_sauce_generic",
        "sweet.chocolate_wafer", "fruit.peach_juice_generic", "fish.fried_fish",
        "veg.roasted_peppers_generic", "condiment.thyme", "choice.cold_coffee",
        "choice.kekik"}
    assert all(V4[cid]["since"] == 4 for cid in V4 if cid not in V3)


@pytest.mark.parametrize("text, expected", [
    # F-01 separate handling: v1 and v2 resolved these; v3 refused them.
    ("burgers", "prepared.hamburger"), ("nuggets", "poultry.chicken_nuggets"),
    ("steaks", "meat.beef_steak"), ("tortillas", "bread.tortilla"),
    ("gainers", "sports.mass_gainer"),
    ("burgerler", "prepared.hamburger"),   # the Turkish plural still works
])
def test_loanword_plurals_resolve(v4, text, expected):
    assert _resolved(v4, text) == expected


def test_blt_label_names_pork_bacon():
    assert V4["prepared.blt"]["label"]["tr"] == "BLT sandviç (domuz pastırması, marul, domates)"
    assert "domuz" in V4["meat.bacon"]["label"]["tr"].lower()


@pytest.mark.parametrize("text, v3_id, v4_id", [
    ("fıstıklı baklava", "sweet.baklava", "sweet.baklava_pistachio"),
    ("cevizli baklava", "sweet.baklava", "sweet.baklava_walnut"),
    ("baklava", "sweet.baklava", "sweet.baklava"),
])
def test_flavoured_baklava_keeps_its_filling(v3, v4, text, v3_id, v4_id):
    assert _resolved(v3, text) == v3_id
    assert _resolved(v4, text) == v4_id


def test_plain_baklava_offers_both_fillings():
    assert V4["sweet.baklava"]["refine"] == ["sweet.baklava_pistachio",
                                              "sweet.baklava_walnut"]


@pytest.mark.parametrize("text, expected", [
    ("domates soslu makarna", "prepared.pasta_tomato_sauce_generic"),
    ("çikolata sosu", "sweet.chocolate_sauce_generic"),
    ("çikolatalı gofret", "sweet.chocolate_wafer"),
    ("şeftali suyu", "fruit.peach_juice_generic"),
    ("balık kızartması", "fish.fried_fish"),
    ("közlenmiş biber", "veg.roasted_peppers_generic"),
    ("tavuk dürüm", "prepared.chicken_wrap"),
    ("soğuk kahve", "choice.cold_coffee"),
    ("kekik", "choice.kekik"),
])
def test_removed_aliases_reach_a_concept_of_their_own_meaning(v4, text, expected):
    assert _resolved(v4, text) == expected


@pytest.mark.parametrize("text, expected", [
    # The narrower concepts the v2 review corrected keep their reviewed wording.
    ("marinara soslu makarna", "prepared.pasta_tomato_sauce"),
    ("çikolata şurubu", "sweet.chocolate_sauce"),
    ("gofret", "sweet.wafer"),
    ("şeftali nektarı", "fruit.peach_juice"),
    ("kızarmış balık fileto", "fish.fish_fillet_fried"),
    ("közlenmiş kırmızı biber", "veg.roasted_peppers"),
    ("tavuk döner dürüm", "regional.tavuk_doner_durum"),
    ("buzlu kahve", "drink.iced_coffee"),
    ("oregano", "condiment.oregano"),
    ("smoothie", "none"),      # removed on purpose by the v2 review
])
def test_reviewed_narrow_concepts_are_unchanged(v4, text, expected):
    assert _resolved(v4, text) == expected


def test_choices_name_only_real_alternatives():
    assert V4["choice.cold_coffee"]["options"] == [
        "drink.iced_coffee", "drink.cold_brew", "drink.iced_latte"]
    assert V4["choice.kekik"]["options"] == ["condiment.thyme", "condiment.oregano"]
