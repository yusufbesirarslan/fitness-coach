"""Authoring source for AxisAI Food Search vocabulary v4 (TR/EN).

v4 = the pinned, independently approved v3 artifact (90db2f67…) + the
vocabulary findings of the focused PD8 re-review of v3 (2026-12-18):

* F-01 (separate handling): English plurals whose singular is stored only as
  a Turkish loanword alias and is not the entry's own English name
  (burgers, nuggets, steaks, tortillas, gainers) are added as explicit English
  aliases. v1 and v2 resolved all five to the same foods; v3 refused them.
* F-02: the BLT label names pork bacon explicitly, like ``meat.bacon``.
* F-03: ``fıstıklı baklava`` and ``cevizli baklava`` no longer resolve to plain
  baklava; each is its own concept, and plain baklava offers both as refinements.
* F-05: commonly typed v2 aliases the v2 review removed because they pointed
  at a NARROWER food get a concept of their own meaning (the generic food the
  user typed), using the alternative wording the v2 review itself named
  ("search generic tomato sauce pasta", "use generic sauce term",
  "do not narrow generic to chocolate", "distinguish whole fish"). Where the
  word names several real foods it becomes a choice. The narrower concepts the
  v2 review corrected keep their reviewed wording unchanged.

Not changed: ``ouzo`` (no faithful concept without creating a one-edit pair
with orzo; residual P3) and ``smoothie`` (removed on purpose by the v2 review).

Compatibility rules of ``validate(v4, previous=v3)`` hold: no identifier is
removed, no kind or qualifier changes, nothing ``similar`` becomes ``exact``.
Same authoring rules as v1–v3: AxisAI first-party language only. No FatSecret
records, identifiers, provider-result names or nutrition values, no machine
translation of provider content.

    python scripts/food_search_vocabulary_authoring/author_vocabulary_v4.py OUT.json .
"""
import copy
import json
import sys
from pathlib import Path

VERSION = 4
PREVIOUS = "vocabulary_v3.json"

PROVENANCE = (
    "Independently authored by AxisAI from general Turkish and English food "
    "language. Contains no FatSecret records, identifiers, provider-result names "
    "or nutrition values. search_term values are AxisAI-chosen plain English "
    "phrases used only as provider search expressions. v3 applies the "
    "independent PD8 bilingual review of v2 (106 entry and 15 typo-collision "
    "corrections); v4 applies the vocabulary findings F-01 to F-05 of the "
    "focused re-review of v3.")


def concept(cid, group, tr, en, term, atr, aen, refine=()):
    return {"id": cid, "kind": "concept", "status": "active", "since": VERSION,
            "group": group, "label": {"tr": tr, "en": en}, "search_term": term,
            "match": "exact", "qualifiers": {}, "refine": list(refine),
            "aliases": {"tr": list(atr), "en": list(aen)}}


# Patches of existing entries: alias lists given here REPLACE that language's list.
PATCHES = {
    # F-01 separate handling: explicit English plurals (the singular stays a
    # Turkish loanword alias, so Turkish "-lar/-ler" plurals keep working).
    "prepared.hamburger": {"en": ["burgers"]},
    "poultry.chicken_nuggets": {"en": ["chicken nuggets", "nuggets"]},
    "meat.beef_steak": {"en": ["beef steak", "steaks"]},
    "bread.tortilla": {"en": ["flour tortilla", "wrap", "tortillas"]},
    "sports.mass_gainer": {"en": ["weight gainer", "gainers"]},
    # F-02: say pork bacon, as meat.bacon does.
    "prepared.blt": {"label_tr": "BLT sandviç (domuz pastırması, marul, domates)"},
    # F-03: plain baklava keeps only the plain word and offers both fillings.
    "sweet.baklava": {"tr": ["baklava"],
                      "refine": ["sweet.baklava_pistachio", "sweet.baklava_walnut"]},
    # F-05: "tavuk dürüm" is the wording of this concept's own (similar) label.
    "prepared.chicken_wrap": {"tr": ["tavuk wrap", "tavuklu wrap", "tavuk dürüm",
                                     "tavuk dürümü"]},
}

NEW = [
    # F-03
    concept("sweet.baklava_pistachio", "sweet", "Fıstıklı baklava", "Pistachio baklava",
            "pistachio baklava", ["Fıstıklı baklava", "antep fıstıklı baklava"],
            ["Pistachio baklava"]),
    concept("sweet.baklava_walnut", "sweet", "Cevizli baklava", "Walnut baklava",
            "walnut baklava", ["Cevizli baklava"], ["Walnut baklava"]),
    # F-05: the generic food the user typed (the v2 review's own alternative).
    concept("prepared.pasta_tomato_sauce_generic", "prepared", "Domates soslu makarna",
            "Pasta with tomato sauce", "pasta with tomato sauce",
            ["Domates soslu makarna"], ["Pasta with tomato sauce"]),
    concept("sweet.chocolate_sauce_generic", "sweet", "Çikolata sosu", "Chocolate sauce",
            "chocolate sauce", ["Çikolata sosu"], ["Chocolate sauce"]),
    concept("sweet.chocolate_wafer", "sweet", "Çikolatalı gofret", "Chocolate wafer",
            "chocolate wafer", ["Çikolatalı gofret"], ["Chocolate wafer"]),
    concept("fruit.peach_juice_generic", "fruit", "Şeftali suyu", "Peach juice",
            "peach juice", ["Şeftali suyu"], ["Peach juice"]),
    concept("fish.fried_fish", "fish", "Balık kızartması", "Fried fish", "fried fish",
            ["Balık kızartması", "kızarmış balık"], ["Fried fish"]),
    concept("veg.roasted_peppers_generic", "veg", "Közlenmiş biber", "Roasted peppers",
            "roasted peppers", ["Közlenmiş biber", "köz biber"], ["Roasted peppers"]),
    concept("condiment.thyme", "condiment", "Kekik (thyme)", "Thyme", "thyme",
            ["dağ kekiği"], ["Thyme", "dried thyme"]),
    # F-05: words that name several real foods become choices.
    {"id": "choice.cold_coffee", "kind": "choice", "status": "active", "since": VERSION,
     "group": "choice", "label": {"tr": "Soğuk kahve", "en": "Cold coffee"},
     "options": ["drink.iced_coffee", "drink.cold_brew", "drink.iced_latte"],
     "aliases": {"tr": ["Soğuk kahve"], "en": ["Cold coffee"]}},
    {"id": "choice.kekik", "kind": "choice", "status": "active", "since": VERSION,
     "group": "choice", "label": {"tr": "Kekik", "en": "Kekik (thyme or oregano)"},
     "options": ["condiment.thyme", "condiment.oregano"],
     "aliases": {"tr": ["Kekik", "kuru kekik"], "en": []}},
]


def _apply(entry, patch):
    if "label_tr" in patch:
        entry["label"]["tr"] = patch["label_tr"]
    if "refine" in patch:
        entry["refine"] = list(patch["refine"])
    for lang in ("tr", "en"):
        if lang in patch:
            entry["aliases"][lang] = list(patch[lang])


def build(previous_doc):
    doc = copy.deepcopy(previous_doc)
    doc["entries"].extend(copy.deepcopy(NEW))
    by_id = {entry["id"]: entry for entry in doc["entries"]}
    for cid, patch in PATCHES.items():
        _apply(by_id[cid], patch)
    doc["vocabulary_version"] = VERSION
    doc["provenance"] = PROVENANCE
    return doc


if __name__ == "__main__":
    out, backend = sys.argv[1], sys.argv[2]
    sys.path.insert(0, backend)
    from app.services import food_search_vocabulary as vocab
    previous = json.loads((vocab.ASSET_DIR / PREVIOUS).read_bytes())
    document = build(previous)
    errors = vocab.validate(document, previous)
    if errors:
        sys.exit("\n".join(errors))
    Path(out).write_bytes(vocab.canonical_bytes(document))
