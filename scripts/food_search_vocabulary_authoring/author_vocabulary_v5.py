"""Authoring source for AxisAI Food Search vocabulary v5 (TR/EN).

v5 = v4 (ad7df271…) + the founder's coverage decision of 2026-12-18
(AXISAI-V12-FOOD-SEARCH-COVERAGE-DECISION, option B: predefined, reviewed
brand-plus-food search terms), built to the draft FD-3 Addendum A1
(WS-C record 48_) rules A1-1..A1-10:

* A bounded ingredient tier (one batch): common cooking and baking
  ingredients Turkish and English users log, each an ordinary concept with an
  AxisAI-chosen plain English search term, plus ``choice.kisnis``.
* More brand tokens: single distinctive ASCII tokens, never an alias token,
  never a common word, no alcohol, diet, infant, medical or supplement brand.
* Brand composites (A1-1): each is a ``concept`` with ``brand`` and ``base``
  whose search term is EXACTLY ``brand + " " + base.search_term``, fixed here
  at build time; nothing concatenates a brand and a term at runtime. A
  composite has NO aliases, so typed text never resolves to it and never
  reaches the provider with it: a typed query that contains a brand token is
  answered locally with the paired composites as options (A1-4), and only a
  tap (``GET ?concept=<id>``) searches the composite's pinned term.
* Labels use each brand's native spelling (Pınar, Sütaş, Ülker, Aytaç, …);
  the ASCII token is a search key only and is never displayed (A1-7). A
  composite label never names a provider result: the app shows FatSecret's
  ``brand_name``/``food_name`` verbatim.
* A1-6: no free-from, "diabetic", infant, medical/clinical, meal-replacement or
  weight-loss line; ``validate`` refuses a composite term with such a word.

Not a catalogue: the composites are a reviewed list of common pairs. Turkish
brands search the US dataset, so their real yield is unknown until measured
under a separate founder authorization (A1-10).

Same authoring rules as v1–v4: AxisAI first-party language only. No FatSecret
records, identifiers, provider-result names or nutrition values, no machine
translation of provider content.

    python scripts/food_search_vocabulary_authoring/author_vocabulary_v5.py OUT.json .
"""
import copy
import json
import sys
from pathlib import Path

VERSION = 5
PREVIOUS = "vocabulary_v4.json"

PROVENANCE = (
    "Independently authored by AxisAI from general Turkish and English food "
    "language. Contains no FatSecret records, identifiers, provider-result names "
    "or nutrition values. search_term values are AxisAI-chosen plain English "
    "phrases used only as provider search expressions. v3 applies the "
    "independent PD8 bilingual review of v2 (106 entry and 15 typo-collision "
    "corrections); v4 applies the vocabulary findings F-01 to F-05 of the "
    "focused re-review of v3; v5 adds a bounded ingredient tier and reviewed "
    "brand-plus-food search terms (founder coverage decision, option B), each "
    "a fixed brand token followed by an existing concept's search term.")


def concept(cid, group, tr, en, term, atr, aen, match="exact"):
    return {"id": cid, "kind": "concept", "status": "active", "since": VERSION,
            "group": group, "label": {"tr": tr, "en": en}, "search_term": term,
            "match": match, "qualifiers": {}, "refine": [],
            "aliases": {"tr": list(atr), "en": list(aen)}}


# ------------------------------------------------------------ ingredient tier
INGREDIENTS = [
    # Leavening, sugars, syrups
    concept("baking.yeast", "baking", "Maya", "Yeast", "active dry yeast",
            ["Maya", "kuru maya", "instant maya", "yaş maya"], ["Yeast", "dry yeast"]),
    concept("baking.baking_soda", "baking", "Karbonat", "Baking soda", "baking soda",
            ["Karbonat", "yemek sodası"], ["Baking soda", "bicarbonate of soda"]),
    concept("baking.powdered_sugar", "baking", "Pudra şekeri", "Powdered sugar",
            "powdered sugar", ["Pudra şekeri"], ["Powdered sugar", "icing sugar"]),
    concept("sweet.corn_syrup", "sweet", "Mısır şurubu", "Corn syrup", "corn syrup",
            ["Mısır şurubu", "glikoz şurubu"], ["Corn syrup", "glucose syrup"]),
    concept("sweet.agave_syrup", "sweet", "Agave şurubu", "Agave syrup", "agave syrup",
            ["Agave şurubu"], ["Agave syrup", "agave nectar"]),
    concept("baking.chocolate_chips", "baking", "Damla çikolata", "Chocolate chips",
            "chocolate chips", ["Damla çikolata"], ["Chocolate chips"]),
    concept("baking.gelatin", "baking", "Jelatin (toz)", "Unflavored gelatin",
            "unflavored gelatin", ["Jelatin", "toz jelatin"], ["Unflavored gelatin"]),
    concept("baking.potato_starch", "baking", "Patates nişastası", "Potato starch",
            "potato starch", ["Patates nişastası"], ["Potato starch"]),
    concept("sweet.date_syrup", "sweet", "Hurma pekmezi", "Date syrup", "date syrup",
            ["Hurma pekmezi", "hurma şurubu"], ["Date syrup"], match="similar"),
    # Spices and herbs
    concept("condiment.red_pepper_flakes", "condiment", "Pul biber", "Red pepper flakes",
            "crushed red pepper flakes", ["Pul biber"], ["Red pepper flakes",
                                                          "chili flakes"]),
    concept("condiment.sumac", "condiment", "Sumak", "Sumac", "sumac",
            ["Sumak"], ["Sumac"]),
    concept("condiment.nigella_seeds", "condiment", "Çörek otu", "Nigella seeds",
            "nigella seeds", ["Çörek otu"], ["Nigella seeds", "black seed"]),
    concept("condiment.allspice", "condiment", "Yenibahar", "Allspice", "allspice",
            ["Yenibahar"], ["Allspice"]),
    concept("condiment.cloves", "condiment", "Karanfil (baharat)", "Cloves",
            "ground cloves", ["Karanfil"], ["Cloves", "ground cloves"]),
    concept("condiment.nutmeg", "condiment", "Muskat", "Nutmeg", "nutmeg",
            ["Muskat", "küçük hindistan cevizi"], ["Nutmeg"]),
    concept("condiment.cardamom", "condiment", "Kakule", "Cardamom", "cardamom",
            ["Kakule"], ["Cardamom"]),
    concept("condiment.bay_leaf", "condiment", "Defne yaprağı", "Bay leaf", "bay leaf",
            ["Defne yaprağı", "defne"], ["Bay leaf", "bay leaves"]),
    concept("condiment.rosemary", "condiment", "Biberiye", "Rosemary", "rosemary",
            ["Biberiye"], ["Rosemary"]),
    concept("condiment.basil", "condiment", "Fesleğen", "Basil", "basil",
            ["Fesleğen", "reyhan"], ["Basil"]),
    concept("condiment.cilantro", "condiment", "Kişniş yaprağı", "Cilantro",
            "cilantro", ["Kişniş yaprağı", "taze kişniş"], ["Cilantro",
                                                            "fresh coriander"]),
    concept("condiment.coriander_seed", "condiment", "Kişniş tohumu", "Coriander seed",
            "coriander seed", ["Kişniş tohumu", "toz kişniş"], ["Coriander seed",
                                                                "ground coriander"]),
    concept("condiment.garlic_powder", "condiment", "Sarımsak tozu", "Garlic powder",
            "garlic powder", ["Sarımsak tozu"], ["Garlic powder"]),
    concept("condiment.onion_powder", "condiment", "Soğan tozu", "Onion powder",
            "onion powder", ["Soğan tozu"], ["Onion powder"]),
    concept("condiment.curry_powder", "condiment", "Köri", "Curry powder",
            "curry powder", ["Köri", "köri tozu"], ["Curry powder"]),
    concept("condiment.ground_ginger", "condiment", "Toz zencefil", "Ground ginger",
            "ground ginger", ["Toz zencefil"], ["Ground ginger"]),
    concept("condiment.dried_mint", "condiment", "Kuru nane", "Dried mint",
            "dried mint", ["Kuru nane"], ["Dried mint"]),
    # Sauces and condiments
    concept("condiment.pomegranate_molasses", "condiment", "Nar ekşisi",
            "Pomegranate molasses", "pomegranate molasses", ["Nar ekşisi"],
            ["Pomegranate molasses"]),
    concept("condiment.lemon_juice", "condiment", "Limon suyu", "Lemon juice",
            "lemon juice", ["Limon suyu"], ["Lemon juice"]),
    concept("condiment.worcestershire", "condiment", "Worcestershire sos",
            "Worcestershire sauce", "worcestershire sauce", ["Worcestershire sos"],
            ["Worcestershire sauce", "worcestershire"]),
    concept("condiment.fish_sauce", "condiment", "Balık sosu", "Fish sauce",
            "fish sauce", ["Balık sosu"], ["Fish sauce"]),
    concept("condiment.oyster_sauce", "condiment", "İstiridye sosu", "Oyster sauce",
            "oyster sauce", ["İstiridye sosu"], ["Oyster sauce"]),
    concept("condiment.sweet_chili_sauce", "condiment", "Tatlı acı sos",
            "Sweet chili sauce", "sweet chili sauce", ["Tatlı acı sos",
                                                       "sweet chili sos"],
            ["Sweet chili sauce"]),
    concept("condiment.capers", "condiment", "Kapari", "Capers", "capers",
            ["Kapari"], ["Capers"]),
    concept("condiment.citric_acid", "condiment", "Limon tuzu", "Citric acid",
            "citric acid", ["Limon tuzu"], ["Citric acid"]),
    # Doughs and grains
    concept("baking.phyllo_dough", "baking", "Baklavalık yufka", "Phyllo dough",
            "phyllo dough", ["Baklavalık yufka"], ["Phyllo dough", "filo pastry"],
            match="similar"),
    concept("baking.puff_pastry", "baking", "Milföy hamuru", "Puff pastry",
            "puff pastry", ["Milföy", "milföy hamuru"], ["Puff pastry"]),
    concept("baking.pizza_dough", "baking", "Pizza hamuru", "Pizza dough",
            "pizza dough", ["Pizza hamuru"], ["Pizza dough"]),
    concept("grain.freekeh", "grain", "Firik", "Freekeh", "freekeh",
            ["Firik", "firik bulguru"], ["Freekeh"]),
    # Fats and seeds
    concept("oil.lard", "oil", "Domuz yağı", "Lard", "lard",
            ["Domuz yağı"], ["Lard"]),
    concept("oil.beef_tallow", "oil", "İç yağı", "Beef tallow", "beef tallow",
            ["İç yağı", "sığır iç yağı"], ["Beef tallow", "tallow"]),
    concept("nut.poppy_seeds", "nut", "Haşhaş tohumu", "Poppy seeds", "poppy seeds",
            ["Haşhaş tohumu", "haşhaş"], ["Poppy seeds"]),
]

CHOICES = [
    {"id": "choice.kisnis", "kind": "choice", "status": "active", "since": VERSION,
     "group": "choice", "label": {"tr": "Kişniş", "en": "Kişniş (cilantro or coriander seed)"},
     "options": ["condiment.cilantro", "condiment.coriander_seed"],
     "aliases": {"tr": ["Kişniş"], "en": ["Coriander"]}},
]

# ---------------------------------------------------------------- brands
# token → native display spelling (labels only; the token is never shown).
BRANDS = {
    # v1–v4 tokens that get composites
    "aytac": "Aytaç", "banvit": "Banvit", "beypilic": "Beypiliç",
    "dardanel": "Dardanel", "dimes": "Dimes", "erpilic": "Erpiliç", "icim": "İçim",
    "keskinoglu": "Keskinoğlu", "komili": "Komili", "koska": "Koska",
    "namet": "Namet", "orkide": "Orkide", "pinar": "Pınar", "polonez": "Polonez",
    "solen": "Şölen", "superfresh": "SuperFresh", "sutas": "Sütaş", "tamek": "Tamek",
    "taris": "Tariş", "teksut": "Teksüt", "torku": "Torku", "tukas": "Tukaş",
    "ulker": "Ülker", "yorsan": "Yörsan",
    # v5 tokens
    "alpro": "Alpro", "barilla": "Barilla", "cappy": "Cappy", "chobani": "Chobani",
    "clif": "Clif", "danone": "Danone", "doritos": "Doritos", "fage": "Fage",
    "gatorade": "Gatorade", "haribo": "Haribo", "heinz": "Heinz",
    "hellmanns": "Hellmann's", "jif": "Jif", "kelloggs": "Kellogg's", "kfc": "KFC",
    "kinder": "Kinder", "kitkat": "KitKat", "knorr": "Knorr", "kraft": "Kraft",
    "lays": "Lay's", "lipton": "Lipton", "mcdonalds": "McDonald's", "milka": "Milka",
    "nescafe": "Nescafé", "nutella": "Nutella", "oatly": "Oatly", "oreo": "Oreo",
    "pastavilla": "Pastavilla", "peyman": "Peyman", "philadelphia": "Philadelphia",
    "popeyes": "Popeyes", "powerade": "Powerade", "pringles": "Pringles",
    "quaker": "Quaker", "redbull": "Red Bull", "snickers": "Snickers",
    "starbucks": "Starbucks", "tadim": "Tadım", "mado": "Mado",
    "tikvesli": "Tikveşli", "twix": "Twix", "yoplait": "Yoplait",
}
# Extra search keys a user types for a possessive brand ("McDonald's" folds to
# "mcdonald s"): the bare stem is a brand token too and pairs with the same
# composites (resolver: a token t also matches brand t + "s").
POSSESSIVE_STEMS = ["hellmann", "kellogg", "mcdonald"]

# brand token → reviewed base concept ids (each composite term is exactly
# "<token> <base search_term>", produced by build(); nothing here is a term).
# A pair names a real product line of that brand; a pair that would misstate
# the brand (e.g. a pork base for a halal brand) or that cannot be confirmed
# as a product line is left out (WS-C F-1 review, 2026-12-18).
PAIRS = {
    # Turkish brands (English terms; US-dataset yield unknown, A1-10)
    "pinar": ["dairy.milk", "dairy.milk_whole", "dairy.yogurt", "dairy.kefir",
              "dairy.butter", "dairy.cream_cheese", "dairy.chocolate_milk",
              "meat.salami", "meat.frankfurter"],
    "sutas": ["dairy.milk", "dairy.yogurt", "dairy.strained_yogurt", "dairy.butter",
              "dairy.kefir"],
    "icim": ["dairy.milk", "dairy.chocolate_milk", "dairy.yogurt", "dairy.kefir"],
    "teksut": ["dairy.yogurt", "dairy.milk", "dairy.butter"],
    "tikvesli": ["dairy.milk", "dairy.yogurt", "dairy.strained_yogurt"],
    "torku": ["dairy.milk", "dairy.chocolate_milk", "sweet.chocolate_wafer",
              "spread.chocolate_hazelnut"],
    "ulker": ["sweet.milk_chocolate", "sweet.dark_chocolate", "sweet.chocolate_wafer",
              "sweet.cookies", "bread.crackers", "sweet.chocolate_bar"],
    "solen": ["sweet.milk_chocolate", "sweet.chocolate_bar"],
    "tamek": ["veg.tomato_paste", "fruit.orange_juice", "spread.jam", "veg.pickles",
              "condiment.ketchup"],
    "tukas": ["veg.tomato_paste", "veg.pickles", "condiment.ketchup",
              "condiment.mayonnaise"],
    "dimes": ["fruit.orange_juice", "fruit.apple_juice"],
    "cappy": ["fruit.orange_juice", "fruit.apple_juice"],
    "dardanel": ["fish.tuna_canned"],
    "superfresh": ["veg.french_fries"],
    "banvit": ["poultry.chicken_breast", "poultry.chicken_nuggets",
               "poultry.chicken_sausage", "poultry.turkey_breast"],
    "beypilic": ["poultry.chicken_breast", "poultry.chicken_nuggets"],
    "erpilic": ["poultry.chicken_breast"],
    "keskinoglu": ["egg.egg", "poultry.chicken_breast"],
    # No pork base for a halal brand: meat.ham is pork ham ("Domuz jambonu").
    "namet": ["meat.salami", "meat.frankfurter", "poultry.turkey_smoked_slices"],
    "polonez": ["meat.salami", "meat.frankfurter", "meat.ham"],
    "komili": ["oil.olive_oil", "oil.sunflower_oil"],
    "orkide": ["oil.sunflower_oil", "oil.olive_oil"],
    "taris": ["oil.olive_oil"],
    "yorsan": ["dairy.feta", "dairy.butter", "dairy.yogurt"],
    "koska": ["spread.halva", "spread.tahini", "spread.jam"],
    "aytac": ["meat.frankfurter", "meat.salami"],
    "pastavilla": ["grain.pasta"],
    "peyman": ["legume.peanuts", "nut.mixed_nuts", "nut.almonds", "nut.hazelnuts"],
    "tadim": ["legume.peanuts", "nut.mixed_nuts", "nut.almonds", "nut.hazelnuts"],
    "mado": ["dairy.ice_cream"],
    # International brands
    "starbucks": ["drink.latte", "drink.cappuccino", "drink.mocha", "drink.flat_white",
                  "drink.macchiato", "drink.iced_coffee", "drink.cold_brew",
                  "drink.chai_latte", "drink.matcha_latte", "drink.hot_chocolate",
                  "drink.frappuccino", "drink.iced_latte"],
    "mcdonalds": ["prepared.hamburger", "prepared.cheeseburger",
                  "prepared.double_cheeseburger", "poultry.chicken_nuggets",
                  "veg.french_fries", "dairy.milkshake", "veg.hash_browns",
                  "sweet.apple_pie"],
    "kfc": ["poultry.fried_chicken", "poultry.chicken_wing_fried",
            "poultry.chicken_tenders", "veg.coleslaw", "veg.mashed_potatoes",
            "veg.french_fries"],
    "popeyes": ["poultry.fried_chicken", "poultry.chicken_tenders"],
    "chobani": ["dairy.strained_yogurt", "dairy.greek_yogurt_nonfat",
                "dairy.vanilla_yogurt", "dairy.fruit_yogurt"],
    "fage": ["dairy.strained_yogurt", "dairy.greek_yogurt_nonfat"],
    "yoplait": ["dairy.fruit_yogurt", "dairy.vanilla_yogurt"],
    "danone": ["dairy.yogurt", "dairy.fruit_yogurt"],
    "alpro": ["drink.soy_milk", "drink.almond_milk", "drink.oat_milk"],
    "oatly": ["drink.oat_milk"],
    "quaker": ["grain.rolled_oats", "grain.instant_oats", "bread.rice_cake",
               "cereal.granola"],
    "kelloggs": ["cereal.corn_flakes", "cereal.bran_flakes", "cereal.granola",
                 "cereal.chocolate_cereal"],
    "heinz": ["condiment.ketchup", "legume.baked_beans", "condiment.mayonnaise",
              "condiment.mustard"],
    "hellmanns": ["condiment.mayonnaise"],
    "philadelphia": ["dairy.cream_cheese"],
    "kraft": ["dairy.cheddar", "dairy.string_cheese"],
    "barilla": ["grain.pasta"],
    "lipton": ["drink.iced_tea", "drink.black_tea", "drink.green_tea"],
    "nescafe": ["drink.instant_coffee"],
    "oreo": ["sweet.cookies"],
    "pringles": ["sweet.potato_chips"],
    "lays": ["sweet.potato_chips"],
    "doritos": ["sweet.tortilla_chips"],
    "haribo": ["sweet.gummy"],
    "milka": ["sweet.milk_chocolate", "sweet.chocolate_bar"],
    "kinder": ["sweet.milk_chocolate", "sweet.chocolate_bar"],
    "nutella": ["spread.chocolate_hazelnut"],
    "snickers": ["sweet.chocolate_bar"],
    "twix": ["sweet.chocolate_bar"],
    "kitkat": ["sweet.chocolate_wafer"],
    "clif": ["sports.protein_bar"],
    "gatorade": ["sports.sports_drink"],
    "powerade": ["sports.sports_drink"],
    "redbull": ["sports.energy_drink"],
    "jif": ["spread.peanut_butter"],
    "knorr": ["prepared.tomato_soup", "prepared.chicken_soup", "prepared.lentil_soup"],
}
NEW_BRAND_TOKENS = sorted(set(BRANDS) | set(POSSESSIVE_STEMS))


def composite(token, base):
    """One composite: the brand's token + the base concept's search term."""
    display = BRANDS[token]
    return {"id": f"branded.{token}.{base['id'].replace('.', '_')}",
            "kind": "concept", "status": "active", "since": VERSION, "group": "branded",
            "label": {lang: f"{display} {base['label'][lang]}" for lang in ("tr", "en")},
            "search_term": f"{token} {base['search_term']}",
            "match": base["match"], "qualifiers": dict(base["qualifiers"]),
            "refine": [], "brand": token, "base": base["id"],
            "aliases": {"tr": [], "en": []}}


def build(previous_doc):
    doc = copy.deepcopy(previous_doc)
    doc["entries"].extend(copy.deepcopy(INGREDIENTS))
    doc["entries"].extend(copy.deepcopy(CHOICES))
    by_id = {entry["id"]: entry for entry in doc["entries"]}
    for token, bases in PAIRS.items():
        for base_id in bases:
            doc["entries"].append(composite(token, by_id[base_id]))
    doc["brand_tokens"] = sorted(set(doc["brand_tokens"]) | set(NEW_BRAND_TOKENS))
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
