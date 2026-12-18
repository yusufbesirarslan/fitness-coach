"""Authoring source for AxisAI Food Search vocabulary v3 (TR/EN).

v3 = the pinned v2 artifact (0061d661…) + the corrections of the independent
PD8 bilingual review of v2 (CORRECTIONS_REQUIRED, 2026-12-18: 106 entry
findings, 15 typo-collision findings). v2 stays pinned and retained, so
rollback is the one-line ACTIVE change the vocabulary module documents.

Compatibility rules of ``validate(v3, previous=v2)`` hold: no identifier is
removed, no kind or qualifier changes, nothing ``similar`` becomes ``exact``.
An entry whose route had to change kind is retired and replaced by a new
identifier (``since: 3``); it is never repurposed.

Same authoring rules as v1/v2: AxisAI first-party language only. No FatSecret
records, identifiers, provider-result names or nutrition values, no machine
translation of provider content. Every label below is the reviewer's wording
or a narrower qualification of it.

    python scripts/food_search_vocabulary_authoring/author_vocabulary_v3.py OUT.json .
"""
import copy
import json
import sys
from pathlib import Path

VERSION = 3
PREVIOUS = "vocabulary_v2.json"

PROVENANCE = (
    "Independently authored by AxisAI from general Turkish and English food "
    "language. Contains no FatSecret records, identifiers, provider-result names "
    "or nutrition values. search_term values are AxisAI-chosen plain English "
    "phrases used only as provider search expressions. v3 applies the "
    "independent PD8 bilingual review of v2 (106 entry and 15 typo-collision "
    "corrections).")


def P(tr=None, en=None, term=None, atr=None, aen=None):
    """A patch. ``atr``/``aen`` replace the whole alias list of that language."""
    patch = {}
    if tr is not None or en is not None:
        patch["label"] = (tr, en)
    if term is not None:
        patch["search_term"] = term
    if atr is not None:
        patch["tr"] = list(atr)
    if aen is not None:
        patch["en"] = list(aen)
    return patch


# --------------------------------------------- entry findings (106 rows)
# Keyed by entry id; the comment is the reviewer's correction, shortened.
PATCHES = {
    # ---- similar concepts
    "condiment.gravy": P("Et suyu sosu", None, None, ["Et suyu sosu"], ["Gravy"]),
    "fruit.dried_cranberries_alias": P(
        "Şekerli kuru turna yemişi", None, None,
        ["Şekerli kuru turna yemişi"], ["Sweetened dried cranberries"]),
    "fruit.jam_sour_cherry": P(None, None, "sour cherry jam", ["Vişne reçeli"],
                               ["Sour cherry jam"]),
    "grain.rice_with_vegetables": P("Sebzeli pilav", None, None,
                                    ["Sebzeli pilav", "sebzeli pirinç"],
                                    ["Rice with vegetables", "vegetable rice"]),
    "meat.meat_saute": P("Dana et sote", None, None, ["Dana et sote", "dana sote"],
                         ["Beef stir fry", "beef saute"]),
    "prepared.broccoli_soup": P("Kremalı brokoli çorbası", None, None,
                                ["Kremalı brokoli çorbası"], ["Cream of broccoli soup"]),
    "prepared.chicken_noodles": P(aen=["Chicken noodles"]),
    "prepared.chicken_salad": P("Izgara tavuklu salata", "Grilled chicken salad", None,
                                ["Izgara tavuklu salata"], ["Grilled chicken salad"]),
    "prepared.chicken_sandwich": P("Izgara tavuklu sandviç", "Grilled chicken sandwich",
                                   None, ["Izgara tavuklu sandviç"],
                                   ["Grilled chicken sandwich"]),
    "prepared.curry": P("Sebzeli köri", "Vegetable curry", None, ["Sebzeli köri"],
                        ["Vegetable curry"]),
    "prepared.dumplings": P("Dumpling (dolgulu hamur parçaları)", None, None,
                            ["Dumpling"], ["Dumplings"]),
    "prepared.fajita": P("Tavuklu fajita", "Chicken fajita", None,
                         ["Tavuklu fajita", "tavuk fajita"], ["Chicken fajita"]),
    "prepared.french_onion_soup": P("Fransız usulü soğan çorbası", None, None,
                                    ["Fransız usulü soğan çorbası",
                                     "Fransız soğan çorbası"], ["French onion soup"]),
    "prepared.nuggets_fries": P(term="chicken nuggets with fries"),
    "prepared.poke_bowl": P(atr=["Poke bowl"]),
    "prepared.sashimi": P("Somon sashimi", "Salmon sashimi", None,
                          ["Somon sashimi", "somon saşimi"], ["Salmon sashimi"]),
    "prepared.scrambled_eggs_toast": P("Kızarmış ekmek üzerinde yumurta", None, None,
                                       ["Kızarmış ekmek üzerinde yumurta"],
                                       ["Eggs on toast"]),
    "prepared.stir_fry_veg": P(atr=["Wok sebze", "sebzeli wok"]),
    "prepared.stuffed_peppers": P("Etli biber dolması", "Stuffed peppers with meat",
                                  "stuffed peppers with meat",
                                  ["Etli biber dolması"], ["Stuffed peppers with meat"]),
    "prepared.sushi_roll": P("California roll (suşi)", "California roll", None,
                             ["Kaliforniya rulo"], ["California roll"]),
    "prepared.yogurt_parfait": P(atr=["Yoğurtlu parfe"], aen=["Yogurt parfait"]),
    "sweet.digestive": P("Digestive bisküvi", None, None, ["Digestive bisküvi"],
                         ["Digestive biscuit", "digestive"]),
    "sweet.nachos": P("Peynirli nachos", None, None, ["Peynirli nachos"],
                      ["Nachos with cheese"]),
    "veg.grilled_vegetables": P(atr=["Izgara sebze", "ızgara sebzeler"],
                                aen=["Grilled vegetables"]),
    "veg.mushroom_soup": P("Kremalı mantar çorbası", None, None,
                           ["Kremalı mantar çorbası"], ["Cream of mushroom soup"]),
    # ---- exact concepts
    "bread.breadsticks": P("Galeta çubuğu", None, None, ["Galeta çubuğu"],
                           ["Breadsticks"]),
    "bread.english_muffin": P("English muffin (mayalı yuvarlak ekmek)", None, None,
                              ["İngiliz muffin ekmeği"], ["English muffin"]),
    "cereal.chia_pudding": P("Chia tohumlu puding", None, None,
                             ["Chia tohumlu puding", "Chia puding"],
                             ["Chia pudding", "chia seed pudding"]),
    "cereal.chocolate_cereal": P("Çikolatalı kahvaltılık gevrek", None, None,
                                 ["Çikolatalı kahvaltılık gevrek", "kakaolu gevrek",
                                  "çikolatalı gevrek"],
                                 ["Chocolate cereal", "cocoa cereal"]),
    "cereal.overnight_oats": P("Geceden bekletilmiş yulaf (overnight oats)", None, None,
                               ["Geceden bekletilmiş yulaf", "Gece yulafı"],
                               ["Overnight oats"]),
    "condiment.beef_broth": P("Dana et suyu", None, None, ["Dana et suyu"],
                              ["Beef broth", "beef stock"]),
    "condiment.oregano": P("Oregano (kekik türü)", None, None, [],
                           ["Oregano", "dried oregano"]),
    "condiment.paprika": P("Tatlı toz kırmızı biber (paprika)", None, None,
                           ["Tatlı toz kırmızı biber", "tatlı toz biber", "paprika"], []),
    "condiment.vanilla": P("Vanilya özü", None, None, ["Vanilya özü"],
                           ["Vanilla extract"]),
    "condiment.vinegar": P(atr=["Sirke"], aen=["Vinegar"]),
    "dairy.blue_cheese": P("Küflü mavi peynir", None, None,
                           ["Küflü mavi peynir", "mavi peynir"], ["Blue cheese"]),
    "dairy.buttermilk": P("Yayık altı sütü (buttermilk)", None, None,
                          ["Yayık altı sütü", "yayık altı"], ["Buttermilk"]),
    "dairy.processed_cheese_slice": P("Amerikan tipi eritme peynir dilimi",
                                      "American cheese", None,
                                      ["Amerikan tipi eritme peynir dilimi"],
                                      ["American cheese", "american cheese slice"]),
    "dairy.swiss_cheese": P(atr=["İsviçre peyniri"]),
    "dairy.whipped_cream": P("Çırpılmış krema", None, None, ["Çırpılmış krema"],
                             ["Whipped cream"]),
    "drink.cider": P("Alkollü elma şarabı (hard cider)", None, None,
                     ["Alkollü elma şarabı", "elma şarabı", "sider"], ["Hard cider"]),
    "drink.coconut_milk": P("İçecek hindistan cevizi sütü", "Coconut milk beverage",
                            "coconut milk beverage", ["İçecek hindistan cevizi sütü"],
                            ["Coconut milk beverage"]),
    "drink.frappuccino": P("Kahveli frappe", "Coffee frappé", "coffee frappe",
                           ["Kahveli frappe", "frappe kahve"], ["Coffee frappe"]),
    "drink.iced_coffee": P(atr=["Buzlu kahve"]),
    "drink.kombucha": P("Kombucha (fermente çay)", None, None, ["Kombuça"],
                        ["Kombucha"]),
    "drink.lemon_lime_soda": P("Limon-lime aromalı gazoz", None, None,
                               ["Limon-lime aromalı gazoz"], ["Lemon-lime soda"]),
    "drink.light_beer": P("Light bira (düşük kalorili)", None, None, ["Light bira"],
                          ["Light beer"]),
    "drink.mint_tea": P("Nane çayı (peppermint)", None, None, ["Nane çayı"],
                        ["Peppermint tea"]),
    "drink.rosehip_tea": P(atr=["Kuşburnu çayı"]),
    "egg.poached": P(atr=["Poşe yumurta", "poşe yumurtalar"]),
    "fish.clams": P("Kum midyesi (clam türleri)", None, None, ["Kum midyesi"],
                    ["Clams", "clam"]),
    "fish.fish_fillet_fried": P(term="fried fish fillet", atr=["Kızarmış balık fileto"],
                                aen=["Fried fish fillet"]),
    "fish.halibut": P("Halibut balığı", None, None, ["Halibut balığı"], ["Halibut"]),
    "fish.surimi": P("Surimi (yengeç aromalı ürün)", None, None,
                     ["Surimi", "yengeç çubuğu"], ["Imitation crab", "crab sticks"]),
    "fruit.apricot_juice": P("Kayısı nektarı", None, None, ["Kayısı nektarı"],
                             ["Apricot nectar"]),
    "fruit.marmalade": P(atr=["Portakal marmelatı"]),
    "fruit.peach_juice": P("Şeftali nektarı", "Peach nectar", None, ["Şeftali nektarı"],
                           ["Peach nectar"]),
    "fruit.smoothie": P(atr=["Meyveli smoothie", "meyve smoothie"]),
    "fruit.sour_cherry_juice": P(atr=["Vişne suyu"]),
    "grain.fried_rice": P(aen=["Fried rice"]),
    "grain.gnocchi": P("Gnocchi (İtalyan patates hamuru)", None, None,
                       ["Gnocchi", "nyoki"], []),
    "grain.ramen": P("Ramen eriştesi", None, None, ["Ramen eriştesi"],
                     ["Ramen noodles"]),
    "grain.rice_noodles": P(aen=["Rice noodles"]),
    "grain.spelt": P("Spelt buğdayı", None, None, ["Spelt buğdayı"], ["Spelt"]),
    "meat.beef_ribs": P(aen=["Beef ribs"]),
    "meat.brisket": P("Dana döş eti", None, None, ["Dana döş eti", "dana döş"],
                      ["Beef brisket", "brisket"]),
    "meat.ham": P("Domuz jambonu", None, None, ["Domuz jambonu"], ["Ham", "sliced ham"]),
    "nut.chestnuts": P("Kavrulmuş kestane", "Roasted chestnuts", None,
                       ["Kavrulmuş kestane"], ["Roasted chestnuts"]),
    "poultry.chicken_tenders": P("Pane tavuk şeritleri", "Breaded chicken tenders",
                                 "breaded chicken tenders",
                                 ["Pane tavuk şeritleri", "pane tavuk fileto"],
                                 ["Breaded chicken tenders"]),
    "prepared.acai_bowl": P("Açaí kasesi", None, None, ["Açai kasesi", "açai bowl"], []),
    "prepared.avocado_toast": P("Avokadolu kızarmış ekmek", None, None,
                                ["Avokadolu kızarmış ekmek"], ["Avocado toast"]),
    "prepared.blt": P("BLT sandviç (bacon, marul, domates)", None, None, ["BLT sandviç"],
                      ["BLT sandwich", "blt"]),
    "prepared.carbonara": P("Karbonara soslu spagetti", None, None,
                            ["Karbonara soslu spagetti", "karbonara", "carbonara"],
                            ["Spaghetti carbonara"]),
    "prepared.chicken_curry": P("Körili tavuk", None, None, ["Körili tavuk", "tavuk köri"],
                                ["Chicken curry"]),
    "prepared.egg_sandwich": P(aen=["Egg sandwich"]),
    "prepared.ham_cheese_sandwich": P("Domuz jambonlu ve peynirli sandviç", None, None,
                                      ["Domuz jambonlu ve peynirli sandviç"],
                                      ["Ham and cheese sandwich"]),
    "prepared.mac_and_cheese": P("Peynir soslu makarna (mac and cheese)", None, None,
                                 ["Peynir soslu makarna", "mac and cheese"],
                                 ["Macaroni and cheese", "mac n cheese"]),
    "prepared.pasta_alfredo": P("Alfredo soslu fettucine", None, None,
                                ["Alfredo soslu fettucine", "alfredo soslu fettuccine"],
                                ["Fettuccine Alfredo"]),
    "prepared.pasta_tomato_sauce": P("Marinara soslu makarna", "Pasta with marinara sauce",
                                     None, ["Marinara soslu makarna"],
                                     ["Pasta with marinara sauce", "pasta marinara"]),
    "prepared.shepherds_pie": P("Kuzu kıymalı patatesli fırın yemeği (shepherd's pie)",
                                None, None, ["Çoban pastası"],
                                ["Shepherd's pie", "shepherds pie"]),
    "prepared.spring_rolls": P(aen=["Spring rolls"]),
    "sports.collagen": P("Kolajen peptitleri", "Collagen peptides", None,
                         ["Kolajen peptitleri", "kolajen peptit"], ["Collagen peptides"]),
    "sweet.chocolate_bar": P(aen=["Chocolate bar"]),
    "sweet.chocolate_croissant": P(aen=["Chocolate croissant"]),
    "sweet.chocolate_sauce": P("Çikolata şurubu", None, None, ["Çikolata şurubu"],
                               ["Chocolate syrup"]),
    "sweet.creme_caramel": P(atr=["Krem karamel"], aen=["Creme caramel"]),
    "sweet.donut": P(atr=["Donut", "donat"]),
    "sweet.gummy": P("Yumuşak jel şeker", None, "gummy candy",
                     ["Yumuşak jel şeker", "jel şeker"], ["Gummy candy"]),
    "sweet.hard_candy": P("Sert şeker", None, None, ["Sert şeker"], ["Hard candy"]),
    "sweet.jelly": P("Jelatinli tatlı (jöle)", None, None,
                     ["Jelatinli tatlı", "Jöle", "meyveli jöle"], ["Gelatin dessert"]),
    "sweet.marshmallow": P("Marshmallow (yumuşak köpük şeker)", None, None,
                           ["Marshmallow"], ["marshmallows"]),
    "sweet.sorbet": P("Sorbe (sütsüz meyveli buzlu tatlı)", None, None, ["Sorbe"],
                      ["Sorbet"]),
    "sweet.wafer": P(term="wafers", atr=["Gofret"], aen=["Wafer", "wafers"]),
    "veg.bean_sprouts": P(atr=["Fasulye filizi"]),
    "veg.bok_choy": P("Pak choi (Çin lahanasının bir türü)", None, None, ["Pak choi"],
                      ["Bok choy"]),
    "veg.broccoli_boiled": P(aen=["Boiled broccoli"]),
    "veg.carrot_boiled": P(aen=["Boiled carrots"]),
    "veg.hash_browns": P("Hash browns (rendelenmiş kızarmış patates)", None, None,
                         ["Rendelenmiş kızarmış patates"], ["Hash browns", "hash brown"]),
    "veg.roasted_peppers": P("Közlenmiş kırmızı biber", "Roasted red peppers", None,
                             ["Közlenmiş kırmızı biber", "köz kırmızı biber"],
                             ["Roasted red peppers"]),
    "veg.watercress": P("Su teresi", None, None, ["Su teresi"], ["Watercress"]),
    # ---- regional entries
    "regional.tavuk_doner_durum": P("Tavuk döner dürüm", "Chicken döner wrap (Turkish)",
                                    None, ["Tavuk döner dürüm", "tavuk döner dürümü"], []),
    "regional.tavuk_gogsu_tatlisi": P("Tavukgöğsü tatlısı", None, None,
                                      ["Tavukgöğsü tatlısı", "tavuk göğsü tatlısı"], []),
}

# Entry findings whose route changes kind or must not keep an automatic
# provider expression: retired, and (where a route remains) replaced by a new id.
RETIRE = {
    "drink.raki": "ouzo and anise liqueur are other spirits; faithful raki concept",
    "prepared.kids_meal": "no fixed composition: no automatic provider expression",
    "drink.aperol_spritz": "branded cocktail: the full name is a brand query",
}

# veg.turnip ("Keep Şalgam (sebze); add qualified alias şalgam kökü, avoid
# bare şalgam beverage collision"): an exact concept may not carry the
# protected regional token "şalgam" (v1 invariant), so the qualified alias is
# not added. The bare "şalgam" collision is removed instead: it moves from the
# beverage entry to an ambiguity route that names both and searches nothing.
NO_CHANGE_FINDINGS = {"veg.turnip"}

# --------------------------------------- typo-collision findings (15 rows)
COLLISION_PATCHES = {
    # ketchup | kebap (kecap/kebap): drop the nonstandard spelling.
    "condiment.ketchup": P(atr=["ketçap"]),
    # craisins | raisins: Craisins is a brand.
    "fruit.cranberries_dried": P(aen=["dried cranberries"]),
    # ham | sweet_potato (yam/ham) and jam | sweet_potato (yam/jam).
    "veg.sweet_potato": P(aen=["sweet potato", "sweet potatoes"]),
    # jam | jelly (jelly/jello): "jelly" is polysemous, becomes a choice.
    "spread.jam": P(aen=["jam", "fruit preserves", "marmalade"]),
    # halva | helva: tahini halva needs the qualifier; bare forms show helva.
    "spread.halva": P(None, "Tahini halva", "tahini halva",
                      ["tahin helvası", "tahinli helva"], ["tahini halva", "tahini halvah"]),
    "regional.helva": P(atr=["helva", "irmik helvası", "un helvası"], aen=["halva", "halvah"]),
    # şalgam: see NO_CHANGE_FINDINGS.
    "regional.salgam": P(atr=["şalgam suyu"]),
}
# Generated plural collisions (bries, sütlar, cins, ginler, hams, adanas,
# susis) are handled by the v3 lookup rule in food_search_vocabulary
# (a generated plural never resolves next to another food's spelling), not
# by manufacturing aliases. whipped_cream (şanti) and raki (ouzo) are fixed by
# their entry findings above.

NEW = [
    {"id": "drink.raki_spirit", "kind": "concept", "status": "active", "since": VERSION,
     "group": "drink", "label": {"tr": "Rakı", "en": "Raki"}, "search_term": "raki",
     "match": "exact", "qualifiers": {}, "refine": [],
     "aliases": {"tr": ["Rakı"], "en": []}},
    {"id": "regional.cocuk_menusu", "kind": "regional", "status": "active",
     "since": VERSION, "group": "regional",
     "label": {"tr": "Çocuk menüsü", "en": "Kids meal (no fixed composition)"},
     "similar": [], "aliases": {"tr": ["Çocuk menüsü"], "en": ["Kids meal"]}},
    {"id": "regional.salgam_ambiguous", "kind": "regional", "status": "active",
     "since": VERSION, "group": "regional",
     "label": {"tr": "Şalgam (sebze ya da şalgam suyu)",
               "en": "Şalgam (turnip or fermented şalgam drink)"},
     "similar": ["veg.turnip"], "aliases": {"tr": ["şalgam"], "en": []}},
    {"id": "drink.coconut_milk_canned", "kind": "concept", "status": "active",
     "since": VERSION, "group": "drink",
     "label": {"tr": "Konserve hindistan cevizi sütü", "en": "Canned coconut milk"},
     "search_term": "canned coconut milk", "match": "exact", "qualifiers": {"state": "canned"},
     "refine": [], "aliases": {"tr": ["Konserve hindistan cevizi sütü"],
                               "en": ["Canned coconut milk"]}},
    {"id": "choice.coconut_milk", "kind": "choice", "status": "active", "since": VERSION,
     "group": "choice", "label": {"tr": "Hindistan cevizi sütü", "en": "Coconut milk"},
     "options": ["drink.coconut_milk", "drink.coconut_milk_canned"],
     "aliases": {"tr": ["Hindistan cevizi sütü"], "en": ["Coconut milk"]}},
    {"id": "choice.jelly", "kind": "choice", "status": "active", "since": VERSION,
     "group": "choice", "label": {"tr": "Jöle ya da reçel (jelly)", "en": "Jelly"},
     "options": ["spread.jam", "sweet.jelly"], "aliases": {"tr": [], "en": ["jelly"]}},
]

# Brand tokens: a query containing one is answered as a brand query (never
# rewritten into a generic concept). "jell" covers "Jell-O" (folded "jell o").
BRANDS = ["aperol", "craisins", "frappuccino", "jelibon", "jell", "jello"]


def _apply(entry, patch):
    if "label" in patch:
        tr, en = patch["label"]
        entry["label"] = {"tr": tr or entry["label"]["tr"], "en": en or entry["label"]["en"]}
    if "search_term" in patch:
        entry["search_term"] = patch["search_term"]
    for lang in ("tr", "en"):
        if lang in patch:
            entry["aliases"][lang] = list(patch[lang])


def build(previous_doc):
    doc = copy.deepcopy(previous_doc)
    by_id = {entry["id"]: entry for entry in doc["entries"]}
    for patches in (PATCHES, COLLISION_PATCHES):
        for cid, patch in patches.items():
            _apply(by_id[cid], patch)
    for cid in RETIRE:
        by_id[cid]["status"] = "retired"
    doc["entries"].extend(copy.deepcopy(NEW))
    doc["brand_tokens"] = sorted(set(doc["brand_tokens"]) | set(BRANDS))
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
