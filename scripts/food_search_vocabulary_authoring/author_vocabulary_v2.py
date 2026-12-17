"""Authoring source for AxisAI Food Search vocabulary v2 (TR/EN).

v2 = v1 unchanged + entries with ``since: 2``. Same rules as v1: written by
AxisAI from general Turkish and English food language, authored by food
group. No FatSecret records, identifiers, provider-result names or nutrition
values, and no machine translation of provider content. ``search_term`` is a
plain English phrase chosen by AxisAI.

Every row needs bilingual review before release (PD8 owner). ``similar`` marks
a nutritionally comparable stand-in, never an equivalence.

    python scripts/food_search_vocabulary_authoring/author_vocabulary_v2.py OUT.json .
"""
import importlib.util
import sys
from pathlib import Path

VERSION = 2


def _v1():
    path = Path(__file__).with_name("author_vocabulary_v1.py")
    spec = importlib.util.spec_from_file_location("author_vocabulary_v1", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V1 = _v1()

# Phrases the v1 corpus and holdout pin as UNMATCHED (honest free-text
# fallback, e.g. "kısır", "tavuk sote", "sebzeli omlet", "fish and chips",
# "pad thai", "caesar salad")
# are deliberately not authored here: those categories must stay at 1.0.
NEW = []


def c(cid, tr, en, term, tra=(), ena=(), *, q=None, match="exact", refine=()):
    """A v2 concept. Both labels are also aliases."""
    NEW.append({
        "id": cid, "kind": "concept", "status": "active", "since": VERSION,
        "group": cid.split(".", 1)[0],
        "label": {"tr": tr, "en": en},
        "search_term": term,
        "match": match,
        "qualifiers": dict(q or {}),
        "refine": list(refine),
        "aliases": {"tr": [tr, *tra], "en": [en, *ena]},
    })


def s(*args, **kwargs):
    c(*args, match="similar", **kwargs)


def r(cid, tr, en, similar=(), tra=(), ena=()):
    """A v2 regional entry: never searched, never an exact equivalent."""
    NEW.append({
        "id": cid, "kind": "regional", "status": "active", "since": VERSION,
        "group": "regional",
        "label": {"tr": tr, "en": en},
        "similar": list(similar),
        "aliases": {"tr": [tr, *tra], "en": list(ena)},
    })


RAW, COOKED, BOILED, GRILLED = {"state": "raw"}, {"state": "cooked"}, {"state": "boiled"}, {"state": "grilled"}
FRIED, BAKED, ROASTED, CANNED = {"state": "fried"}, {"state": "baked"}, {"state": "roasted"}, {"state": "canned"}
DRIED = {"state": "dried"}

# ------------------------------------------------------------------ poultry
c("poultry.chicken_thigh", "Tavuk but", "Chicken thigh", "chicken thigh",
  ["tavuk butu", "piliç but", "but eti", "kemikli tavuk but"], ["chicken thighs"])
c("poultry.chicken_thigh_grilled", "Izgara tavuk but", "Grilled chicken thigh",
  "grilled chicken thigh", ["ızgara tavuk butu", "tavuk but ızgara"], [], q=GRILLED)
c("poultry.chicken_breast_baked", "Fırında tavuk göğsü", "Baked chicken breast",
  "baked chicken breast", ["fırın tavuk göğsü", "tavuk göğsü fırında"], ["roasted chicken breast"], q=BAKED)
c("poultry.chicken_breast_fried", "Kızarmış tavuk göğsü", "Fried chicken breast",
  "fried chicken breast", ["tavada tavuk göğsü"], ["pan fried chicken breast"], q=FRIED)
c("poultry.fried_chicken", "Kızarmış tavuk", "Fried chicken", "fried chicken",
  ["çıtır tavuk", "tavuk kızartması"], ["crispy fried chicken"], q=FRIED)
c("poultry.chicken_tenders", "Tavuk fileto (pane)", "Chicken tenders", "chicken tenders",
  ["pane tavuk fileto", "çıtır tavuk fileto"], ["chicken strips", "chicken fingers"],
  q={"preparation": "breaded"})
c("poultry.chicken_wing_fried", "Kızarmış tavuk kanat", "Fried chicken wings",
  "fried chicken wings", ["çıtır kanat", "kızarmış kanat"], ["buffalo wings"], q=FRIED)
c("poultry.rotisserie_chicken", "Çevirme tavuk", "Rotisserie chicken", "rotisserie chicken",
  ["piliç çevirme", "tavuk çevirme"], [], q=ROASTED)
c("poultry.chicken_heart", "Tavuk yüreği", "Chicken hearts", "chicken hearts",
  ["tavuk kalbi", "tavuk yürek"], ["chicken heart"])
c("poultry.turkey_breast_roasted", "Fırında hindi göğsü", "Roasted turkey breast",
  "roasted turkey breast", ["fırın hindi göğsü"], ["baked turkey breast"], q=ROASTED)
c("poultry.turkey_ham", "Hindi jambon", "Turkey ham", "turkey ham", ["hindi jambonu"], [])
c("poultry.chicken_sausage", "Tavuk sosis", "Chicken sausage", "chicken sausage",
  ["tavuk sosisi", "piliç sosis"], ["chicken sausages"])
c("poultry.goose", "Kaz eti", "Goose", "goose", ["kaz"], ["goose meat"])

# --------------------------------------------------------------------- meat
c("meat.beef_steak_grilled", "Izgara biftek", "Grilled steak", "grilled steak",
  ["biftek ızgara", "ızgara dana biftek"], ["grilled beef steak"], q=GRILLED)
c("meat.sirloin", "Kontrfile", "Sirloin steak", "sirloin steak", ["dana kontrfile"], ["sirloin"])
c("meat.tbone", "T-bone", "T-bone steak", "t-bone steak", ["tbone biftek"], ["tbone steak"])
c("meat.brisket", "Döş eti", "Beef brisket", "beef brisket", ["dana döş"], ["brisket"])
c("meat.beef_ribs", "Dana kaburga", "Beef ribs", "beef ribs", [], ["short ribs"])
c("meat.lamb_leg", "Kuzu but", "Leg of lamb", "leg of lamb", ["kuzu butu"], ["lamb leg"])
c("meat.lamb_shoulder", "Kuzu kol", "Lamb shoulder", "lamb shoulder", ["kuzu kol eti"], [])
c("meat.lamb_ribs", "Kuzu kaburga", "Lamb ribs", "lamb ribs", ["kuzu kaburgası"], [])
c("meat.ground_veal", "Dana kıyma (yağsız)", "Lean ground veal", "ground veal",
  [], ["ground veal"], q={"fat": "lean"})
c("meat.beef_tongue", "Dana dil", "Beef tongue", "beef tongue", [], ["ox tongue"])
c("meat.ham", "Jambon", "Ham", "ham", ["dilim jambon"], ["sliced ham"])
c("meat.bacon", "Domuz pastırması", "Bacon", "bacon", ["bacon"], ["bacon strips"])
c("meat.pork_chop", "Domuz pirzola", "Pork chop", "pork chop", [], ["pork chops"])
c("meat.pork", "Domuz eti", "Pork", "pork", [], ["pork meat"])
c("meat.ground_pork", "Domuz kıyması", "Ground pork", "ground pork", [], [])
c("meat.pepperoni", "Pepperoni", "Pepperoni", "pepperoni", [], [])
c("meat.sausage", "Sosis", "Sausage", "sausage", ["sosisler", "dana sosis"], ["sausages"])
c("meat.hot_dog", "Sosisli sandviç", "Hot dog", "hot dog", ["sosisli", "sosisli ekmek"],
  ["hotdog", "hot dogs"])
s("meat.meat_saute", "Et sote", "Beef stir fry", "beef stir fry", ["et kavurma", "dana sote"],
  ["beef saute"])
s("meat.chicken_skewer", "Tavuk şiş (ızgara)", "Grilled chicken skewers", "chicken skewers",
  ["ızgara tavuk şiş"], ["chicken skewer"])

# --------------------------------------------------------------------- fish
c("fish.salmon_grilled", "Izgara somon", "Grilled salmon", "grilled salmon",
  ["somon ızgara"], ["grilled salmon fillet"], q=GRILLED)
c("fish.salmon_baked", "Fırında somon", "Baked salmon", "baked salmon",
  ["fırın somon"], ["oven baked salmon"], q=BAKED)
c("fish.sea_bass_grilled", "Izgara levrek", "Grilled sea bass", "grilled sea bass",
  ["levrek ızgara"], [], q=GRILLED)
c("fish.sea_bream_grilled", "Izgara çipura", "Grilled sea bream", "grilled sea bream",
  ["çipura ızgara"], [], q=GRILLED)
c("fish.anchovy_fried", "Tava hamsi", "Fried anchovies", "fried anchovies",
  ["hamsi kızartması", "kızarmış hamsi"], [], q=FRIED)
c("fish.calamari_fried", "Kalamar tava", "Fried calamari", "fried calamari",
  ["kalamar kızartması", "kızarmış kalamar"], ["fried squid", "calamari"], q=FRIED)
c("fish.shrimp_cooked", "Pişmiş karides", "Cooked shrimp", "cooked shrimp",
  ["haşlanmış karides"], ["boiled shrimp", "cooked prawns"], q=COOKED)
c("fish.crab", "Yengeç", "Crab", "crab", ["yengeç eti"], ["crab meat"])
c("fish.lobster", "Istakoz", "Lobster", "lobster", ["ıstakoz eti"], [])
c("fish.clams", "Midye (deniz tarağı)", "Clams", "clams", ["deniz tarağı"], [])
c("fish.surimi", "Yengeç çubuğu", "Imitation crab", "imitation crab",
  ["surimi", "kalamar çubuğu"], ["crab sticks", "surimi"])
c("fish.hake", "Berlam", "Hake", "hake", ["berlam balığı"], [])
c("fish.red_mullet", "Barbunya balığı", "Red mullet", "red mullet", ["barbun"], [])
c("fish.halibut", "Pisi balığı", "Halibut", "halibut", ["kalkan pisi"], [])
c("fish.fish_fillet_fried", "Kızarmış balık fileto", "Fried fish fillet", "fried fish",
  ["balık kızartması"], ["fried fish"], q=FRIED)
c("fish.smoked_mackerel", "Füme uskumru", "Smoked mackerel", "smoked mackerel",
  ["tütsülenmiş uskumru"], [], q={"state": "smoked"})
c("fish.caviar", "Havyar", "Caviar", "caviar", [], [])

# ---------------------------------------------------------------------- egg
c("egg.poached", "Poşe yumurta", "Poached egg", "poached egg",
  ["poşe yumurtalar", "suda yumurta"], ["poached eggs"])
c("egg.sunny_side_up", "Sahanda yumurta", "Fried egg (sunny side up)", "sunny side up egg",
  ["sahanda yumurtalar", "göz yumurta"], ["sunny side up egg", "sunny side up"], q=FRIED)
c("egg.deviled", "Dolgulu yumurta", "Deviled eggs", "deviled eggs", [], ["deviled egg"])
c("egg.omelette_cheese", "Peynirli omlet", "Cheese omelette", "cheese omelette",
  ["peynirli omlet"], ["cheese omelet"])
c("egg.egg_white_omelette", "Yumurta beyazı omleti", "Egg white omelette",
  "egg white omelette", ["beyaz omlet"], ["egg white omelet"])

# -------------------------------------------------------------------- dairy
c("dairy.cream_cooking", "Krema", "Cooking cream", "cooking cream",
  ["sıvı krema", "yemeklik krema"], ["light cream"])
c("dairy.whipped_cream", "Krem şanti", "Whipped cream", "whipped cream",
  ["çırpılmış krema", "şanti"], [])
c("dairy.goat_cheese", "Keçi peyniri", "Goat cheese", "goat cheese", [], ["chevre"])
c("dairy.gruyere", "Gravyer peyniri", "Gruyère cheese", "gruyere cheese",
  ["gravyer"], ["gruyere"])
c("dairy.blue_cheese", "Rokfor peyniri", "Blue cheese", "blue cheese",
  ["rokfor", "küflü peynir"], ["roquefort"])
c("dairy.brie", "Brie peyniri", "Brie", "brie cheese", ["brie"], ["brie cheese"])
c("dairy.gouda", "Gouda peyniri", "Gouda", "gouda cheese", ["gouda"], ["gouda cheese"])
c("dairy.swiss_cheese", "İsviçre peyniri", "Swiss cheese", "swiss cheese", ["emmental"], ["emmental"])
c("dairy.mascarpone", "Mascarpone", "Mascarpone", "mascarpone", ["maskarpone"], [])
c("dairy.processed_cheese_slice", "Dilim peynir (eritme)", "Processed cheese slice",
  "american cheese", ["toast peyniri", "tost peyniri dilim"], ["american cheese", "cheese slice"])
c("dairy.cream_cheese_light", "Light krem peynir", "Light cream cheese", "light cream cheese",
  ["az yağlı krem peynir"], ["reduced fat cream cheese"], q={"fat": "reduced"})
c("dairy.greek_yogurt", "Yunan yoğurdu", "Greek yogurt", "greek yogurt",
  ["grek yoğurt", "yunan yoğurt"], ["greek yoghurt"])
c("dairy.greek_yogurt_nonfat", "Yağsız Yunan yoğurdu", "Nonfat Greek yogurt",
  "nonfat greek yogurt", ["yağsız grek yoğurt"], ["fat free greek yogurt", "0% greek yogurt"],
  q={"fat": "nonfat"})
c("dairy.strawberry_yogurt", "Çilekli yoğurt", "Strawberry yogurt", "strawberry yogurt",
  ["çilekli yoğurt"], ["strawberry yoghurt"])
c("dairy.vanilla_yogurt", "Vanilyalı yoğurt", "Vanilla yogurt", "vanilla yogurt", [], [])
c("dairy.banana_milk", "Muzlu süt", "Banana milk", "banana milk", ["muzlu sütler"], [])
c("dairy.strawberry_milk", "Çilekli süt", "Strawberry milk", "strawberry milk", [], [])
c("dairy.milkshake", "Milkshake", "Milkshake", "milkshake", ["sütlü shake"], ["milk shake"])
c("dairy.frozen_yogurt", "Dondurulmuş yoğurt", "Frozen yogurt", "frozen yogurt",
  ["frozen yoğurt"], ["froyo"])
c("dairy.condensed_milk", "Şekerli yoğunlaştırılmış süt", "Sweetened condensed milk",
  "sweetened condensed milk", ["kondanse süt"], ["condensed milk"], q={"sugar": "sweetened"})
c("dairy.evaporated_milk", "Yoğunlaştırılmış süt", "Evaporated milk", "evaporated milk", [], [])
c("dairy.buttermilk", "Yayık altı", "Buttermilk", "buttermilk", ["yayık ayranı"], [])
c("dairy.vanilla_ice_cream", "Vanilyalı dondurma", "Vanilla ice cream", "vanilla ice cream",
  ["sade dondurma"], [])
c("dairy.chocolate_ice_cream", "Çikolatalı dondurma", "Chocolate ice cream",
  "chocolate ice cream", [], [])

# -------------------------------------------------------------------- grain
c("grain.rice_noodles", "Pirinç eriştesi", "Rice noodles", "rice noodles",
  ["pirinç noodle"], ["rice vermicelli"])
c("grain.noodles", "Noodle", "Noodles", "noodles", ["noodle makarna"], ["noodle"])
c("grain.ramen", "Ramen", "Ramen noodles", "ramen noodles", ["hazır noodle"],
  ["ramen", "instant noodles"])
c("grain.spaghetti_cooked", "Haşlanmış spagetti", "Cooked spaghetti", "cooked spaghetti",
  ["spagetti"], ["spaghetti"], q=COOKED)
c("grain.penne_cooked", "Haşlanmış penne", "Cooked penne", "cooked penne", ["penne"], ["penne"], q=COOKED)
c("grain.gnocchi", "Gnocchi", "Gnocchi", "gnocchi", ["patates mantısı", "nyoki"], [])
c("grain.wild_rice", "Yabani pirinç", "Wild rice", "wild rice", [], [])
c("grain.jasmine_rice", "Yasemin pirinci", "Jasmine rice", "jasmine rice", ["jasmine pirinç"], [])
c("grain.fried_rice", "Kızarmış pilav", "Fried rice", "fried rice", ["çin pilavı"], ["egg fried rice"])
c("grain.rice_with_vegetables", "Sebzeli pirinç", "Rice with vegetables", "rice with vegetables",
  ["sebzeli pilav"], ["vegetable rice"], match="similar")
c("grain.millet", "Darı", "Millet", "millet", [], [])
c("grain.amaranth", "Amarant", "Amaranth", "amaranth", [], [])
c("grain.spelt", "Kavılca", "Spelt", "spelt", ["kızılca buğday"], [])
c("grain.corn_starch", "Mısır nişastası", "Cornstarch", "cornstarch", ["nişasta"], ["corn starch"])
c("grain.almond_flour", "Badem unu", "Almond flour", "almond flour", [], ["ground almonds"])
c("grain.coconut_flour", "Hindistan cevizi unu", "Coconut flour", "coconut flour", [], [])
c("grain.rice_flour", "Pirinç unu", "Rice flour", "rice flour", [], [])
c("grain.chickpea_flour", "Nohut unu", "Chickpea flour", "chickpea flour", [], ["gram flour"])
c("grain.baking_powder", "Kabartma tozu", "Baking powder", "baking powder", [], [])

# -------------------------------------------------------------------- bread
c("bread.toast_bread", "Tost ekmeği", "Sandwich bread", "white sandwich bread",
  ["dilim ekmek", "tost ekmekleri"], ["toast bread", "sliced bread"])
c("bread.toast", "Kızarmış ekmek", "Toast", "toast", ["kızarmış ekmek dilimi"], ["toasted bread"])
c("bread.french_toast", "Yumurtalı ekmek", "French toast", "french toast",
  ["fransız tostu", "yumurtaya bulanmış ekmek"], [])
c("bread.english_muffin", "İngiliz muffin ekmeği", "English muffin", "english muffin", [], [])
c("bread.brioche", "Brioche", "Brioche", "brioche", ["briyoş"], ["brioche bun"])
c("bread.ciabatta", "Ciabatta", "Ciabatta", "ciabatta", ["çiyabata"], [])
c("bread.focaccia", "Focaccia", "Focaccia", "focaccia", ["fokaçya"], [])
c("bread.naan", "Naan ekmeği", "Naan", "naan bread", ["naan"], ["naan bread"])
c("bread.corn_bread", "Mısır ekmeği", "Cornbread", "cornbread", [], ["corn bread"])
c("bread.hot_dog_bun", "Sosisli ekmeği", "Hot dog bun", "hot dog bun", [], [])
c("bread.pretzel", "Pretzel", "Pretzel", "pretzel", ["bretzel"], ["pretzels"])
c("bread.breadsticks", "Grissini", "Breadsticks", "breadsticks", ["galeta çubuğu"], ["grissini"])
c("bread.crepe", "Krep", "Crepe", "crepe", ["krepler"], ["crepes", "crêpe"])

# ------------------------------------------------------------------ cereal
c("cereal.chocolate_cereal", "Çikolatalı mısır gevreği", "Chocolate cereal",
  "chocolate cereal", ["kakaolu gevrek", "çikolatalı gevrek"], ["cocoa cereal"])
c("cereal.overnight_oats", "Gece yulafı", "Overnight oats", "overnight oats",
  ["overnight oats"], [])
c("cereal.chia_pudding", "Chia puding", "Chia pudding", "chia pudding",
  ["chia tohumlu puding"], ["chia seed pudding"])

# ------------------------------------------------------------------ legume
c("legume.pinto_beans", "Barbunya", "Pinto beans", "pinto beans",
  ["barbunya fasulyesi", "kuru barbunya"], [])
c("legume.mung_beans", "Maş fasulyesi", "Mung beans", "mung beans", ["maş"], [])
c("legume.edamame", "Edamame", "Edamame", "edamame", ["soya fasulyesi (taze)"], [])
c("legume.tempeh", "Tempeh", "Tempeh", "tempeh", [], [])
c("legume.green_peas_canned", "Bezelye konservesi", "Canned peas", "canned peas",
  ["konserve bezelye"], [], q=CANNED)
c("legume.baked_beans", "Fasulye (domates soslu, konserve)", "Baked beans", "baked beans",
  ["domates soslu fasulye konservesi"], [], q=CANNED)
c("legume.lentil_soup_red", "Kırmızı mercimek çorbası", "Red lentil soup", "red lentil soup",
  [], [], match="similar")
c("legume.chickpea_salad", "Nohut salatası", "Chickpea salad", "chickpea salad", [], [],
  match="similar")

# ------------------------------------------------------------------- fruit
c("fruit.melon", "Kavun", "Melon", "honeydew melon", ["kavunlar"], ["honeydew"])
c("fruit.lychee", "Liçi", "Lychee", "lychee", [], ["lychees", "litchi"])
c("fruit.passion_fruit", "Çarkıfelek meyvesi", "Passion fruit", "passion fruit",
  ["passion fruit", "pasiflora"], [])
c("fruit.dragon_fruit", "Ejder meyvesi", "Dragon fruit", "dragon fruit", ["pitaya"], ["pitaya"])
c("fruit.guava", "Guava", "Guava", "guava", [], [])
c("fruit.lime", "Misket limonu", "Lime", "lime", ["lime"], ["limes"])
c("fruit.clementine", "Klementin", "Clementine", "clementine", [], [])
c("fruit.blood_orange", "Kan portakalı", "Blood orange", "blood orange", [], [])
c("fruit.gooseberries", "Bektaşi üzümü", "Gooseberries", "gooseberries", [], ["gooseberry"])
c("fruit.cranberries", "Turna yemişi", "Cranberries", "cranberries",
  ["kızılcık (taze)"], ["fresh cranberries"])
c("fruit.dried_cranberries_alias", "Kuru turna yemişi", "Sweetened dried cranberries",
  "sweetened dried cranberries", [], ["craisins"], q={"sugar": "sweetened"}, match="similar")
c("fruit.dried_mulberries", "Kuru dut", "Dried mulberries", "dried mulberries", [], [], q=DRIED)
c("fruit.dried_dates_medjool", "Medjool hurma", "Medjool dates", "medjool dates",
  ["medcul hurma"], [])
c("fruit.dried_mango", "Kuru mango", "Dried mango", "dried mango", [], [], q=DRIED)
c("fruit.banana_chips", "Muz cipsi", "Banana chips", "banana chips", [], [])
c("fruit.apple_sauce", "Elma püresi", "Applesauce", "applesauce", [], ["apple sauce"])
c("fruit.fruit_salad", "Meyve salatası", "Fruit salad", "fruit salad", [], [])
c("fruit.green_apple", "Yeşil elma", "Green apple", "green apple", [], ["granny smith apple"])
c("fruit.red_grapes", "Siyah üzüm", "Red grapes", "red grapes", ["kırmızı üzüm"], [])
c("fruit.coconut_water", "Hindistan cevizi suyu", "Coconut water", "coconut water", [], [])
c("fruit.grape_juice", "Üzüm suyu", "Grape juice", "grape juice", [], [])
c("fruit.pomegranate_juice", "Nar suyu", "Pomegranate juice", "pomegranate juice", [], [])
c("fruit.sour_cherry_juice", "Vişne suyu", "Tart cherry juice", "tart cherry juice",
  ["vişne nektarı"], ["sour cherry juice"])
c("fruit.peach_juice", "Şeftali suyu", "Peach juice", "peach nectar", ["şeftali nektarı"], ["peach nectar"])
c("fruit.apricot_juice", "Kayısı suyu", "Apricot nectar", "apricot nectar", ["kayısı nektarı"], [])
c("fruit.grapefruit_juice", "Greyfurt suyu", "Grapefruit juice", "grapefruit juice", [], [])
c("fruit.tomato_juice", "Domates suyu", "Tomato juice", "tomato juice", [], [])
c("fruit.cranberry_juice", "Turna yemişi suyu", "Cranberry juice", "cranberry juice", [], [])
c("fruit.smoothie", "Meyveli smoothie", "Fruit smoothie", "fruit smoothie",
  ["smoothie", "meyve smoothie"], ["smoothie"])
c("fruit.jam_strawberry", "Çilek reçeli", "Strawberry jam", "strawberry jam", [], [])
c("fruit.jam_apricot", "Kayısı reçeli", "Apricot jam", "apricot jam", [], [])
c("fruit.jam_sour_cherry", "Vişne reçeli", "Sour cherry jam", "cherry jam", [], ["cherry jam"],
  match="similar")
c("fruit.marmalade", "Portakal marmelatı", "Orange marmalade", "orange marmalade",
  ["portakal reçeli"], ["marmalade"])

# --------------------------------------------------------------------- veg
c("veg.broccoli_boiled", "Haşlanmış brokoli", "Boiled broccoli", "boiled broccoli",
  ["brokoli haşlama"], ["steamed broccoli"], q=BOILED)
c("veg.spinach_cooked", "Pişmiş ıspanak", "Cooked spinach", "cooked spinach",
  ["haşlanmış ıspanak"], ["boiled spinach"], q=COOKED)
c("veg.carrot_boiled", "Haşlanmış havuç", "Boiled carrots", "boiled carrots", [], ["cooked carrots"], q=BOILED)
c("veg.green_beans_cooked", "Pişmiş taze fasulye", "Cooked green beans", "cooked green beans",
  ["haşlanmış taze fasulye"], ["boiled green beans"], q=COOKED)
c("veg.grilled_vegetables", "Izgara sebze", "Grilled vegetables", "grilled vegetables",
  ["ızgara sebzeler", "közlenmiş sebze"], ["roasted vegetables"], q=GRILLED, match="similar")
c("veg.roasted_peppers", "Közlenmiş biber", "Roasted peppers", "roasted red peppers",
  ["köz biber"], ["roasted red peppers"], q=ROASTED)
c("veg.fried_peppers", "Biber kızartması", "Fried peppers", "fried peppers",
  ["kızarmış biber"], [], q=FRIED)
c("veg.fried_eggplant", "Patlıcan kızartması", "Fried eggplant", "fried eggplant",
  ["kızarmış patlıcan"], ["fried aubergine"], q=FRIED)
c("veg.cherry_tomatoes", "Çeri domates", "Cherry tomatoes", "cherry tomatoes", ["kiraz domates"], [])
c("veg.sun_dried_tomatoes", "Kurutulmuş domates", "Sun-dried tomatoes", "sun dried tomatoes",
  ["güneşte kurutulmuş domates", "kuru domates"], ["sundried tomatoes"], q=DRIED)
c("veg.canned_tomatoes", "Konserve domates", "Canned tomatoes", "canned tomatoes",
  ["domates konservesi"], ["diced tomatoes"], q=CANNED)
c("veg.tomato_sauce", "Domates sosu", "Tomato sauce", "tomato sauce", [], ["marinara sauce"])
c("veg.turnip", "Şalgam (sebze)", "Turnip", "turnip", ["şalgam turpu"], ["turnips"])
c("veg.ginger", "Zencefil", "Ginger", "ginger root", ["taze zencefil"], ["ginger root"])
c("veg.watercress", "Tere", "Watercress", "watercress", [], [])
c("veg.iceberg", "Göbek marul", "Iceberg lettuce", "iceberg lettuce", ["aysberg"], [])
c("veg.romaine", "Kıvırcık marul", "Romaine lettuce", "romaine lettuce", ["kıvırcık"], ["romaine"])
c("veg.coleslaw", "Lahana salatası", "Coleslaw", "coleslaw", [], ["cole slaw"])
c("veg.carrot_salad", "Havuç salatası", "Carrot salad", "carrot salad", [], [], match="similar")
c("veg.corn_on_cob", "Haşlanmış mısır", "Corn on the cob", "corn on the cob",
  ["koçan mısır", "mısır koçanı"], [], q=BOILED)
c("veg.baby_corn", "Bebek mısır", "Baby corn", "baby corn", [], [])
c("veg.bean_sprouts", "Fasulye filizi", "Bean sprouts", "bean sprouts", ["soya filizi"], [])
c("veg.bok_choy", "Çin lahanası", "Bok choy", "bok choy", [], ["pak choi"])
c("veg.fennel", "Rezene", "Fennel", "fennel", [], [])
c("veg.jerusalem_artichoke", "Yer elması", "Jerusalem artichoke", "jerusalem artichoke", [], [])
c("veg.chard", "Pazı", "Swiss chard", "swiss chard", [], ["chard"])
c("veg.potato_wedges", "Elma dilim patates", "Potato wedges", "potato wedges",
  ["patates dilim"], [], q=BAKED)
c("veg.hash_browns", "Patates rösti", "Hash browns", "hash browns", ["rösti"], ["hash brown"])
c("veg.onion_rings", "Soğan halkası", "Onion rings", "onion rings", ["soğan halkaları"], [])
c("veg.sweet_potato_fries", "Tatlı patates kızartması", "Sweet potato fries",
  "sweet potato fries", [], [], q=FRIED)
c("veg.vegetable_soup", "Sebze çorbası", "Vegetable soup", "vegetable soup", [], [], match="similar")
c("veg.mushroom_soup", "Mantar çorbası", "Cream of mushroom soup", "cream of mushroom soup",
  ["kremalı mantar çorbası"], ["mushroom soup"], match="similar")
c("veg.cabbage_cooked", "Pişmiş lahana", "Cooked cabbage", "cooked cabbage", [], [], q=COOKED)
c("veg.pickled_cucumber", "Salatalık turşusu (kornişon)", "Gherkins", "gherkins",
  ["kornişon"], ["cornichons"], match="similar")

# --------------------------------------------------------------------- nut
c("nut.chestnuts", "Kestane", "Chestnuts", "roasted chestnuts", ["kestaneler"], ["chestnut"], q=ROASTED)
c("nut.coconut_flakes", "Hindistan cevizi rendesi", "Shredded coconut", "shredded coconut",
  ["kuru hindistan cevizi"], ["desiccated coconut"])
c("nut.hemp_seeds", "Kenevir tohumu", "Hemp seeds", "hemp seeds", [], [])
c("nut.trail_mix", "Karışık çerez (kuru meyveli)", "Trail mix", "trail mix", [], [])
c("nut.roasted_almonds", "Kavrulmuş badem", "Roasted almonds", "roasted almonds", [], [], q=ROASTED)
c("nut.roasted_hazelnuts", "Kavrulmuş fındık", "Roasted hazelnuts", "roasted hazelnuts",
  ["kavrulmuş fındıklar"], [], q=ROASTED)

# ----------------------------------------------------------------- oil etc.
c("oil.sesame_oil", "Susam yağı", "Sesame oil", "sesame oil", [], [])
c("oil.avocado_oil", "Avokado yağı", "Avocado oil", "avocado oil", [], [])
c("oil.hazelnut_oil", "Fındık yağı", "Hazelnut oil", "hazelnut oil", [], [])
c("oil.cooking_spray", "Pişirme spreyi", "Cooking spray", "cooking spray", ["yağ spreyi"], [])

# ----------------------------------------------------------------- condiment
c("condiment.hot_sauce", "Acı sos", "Hot sauce", "hot sauce", ["acı biber sosu"], ["chili sauce"])
c("condiment.bbq_sauce", "Barbekü sos", "Barbecue sauce", "barbecue sauce",
  ["barbekü sosu", "barbeku sos"], ["bbq sauce"])
c("condiment.ranch", "Ranch sos", "Ranch dressing", "ranch dressing", ["ranch"], ["ranch sauce"])
c("condiment.caesar_dressing", "Sezar sos", "Caesar dressing", "caesar dressing", [], [])
c("condiment.vinaigrette", "Salata sosu (sirkeli)", "Vinaigrette", "vinaigrette",
  ["vinegret"], [])
c("condiment.balsamic", "Balzamik sirke", "Balsamic vinegar", "balsamic vinegar",
  ["balzamik"], ["balsamic"])
c("condiment.apple_cider_vinegar", "Elma sirkesi", "Apple cider vinegar",
  "apple cider vinegar", [], ["cider vinegar"])
c("condiment.vinegar", "Sirke", "Vinegar", "vinegar", ["üzüm sirkesi"], ["white vinegar"])
c("condiment.salsa", "Salsa sos", "Salsa", "salsa", ["salsa"], ["salsa sauce"])
c("condiment.guacamole", "Guakamole", "Guacamole", "guacamole", ["guacamole"], [])
c("condiment.teriyaki", "Teriyaki sos", "Teriyaki sauce", "teriyaki sauce", [], [])
c("condiment.sriracha", "Sriracha", "Sriracha", "sriracha", ["sriraça"], [])
c("condiment.tartar", "Tartar sos", "Tartar sauce", "tartar sauce", [], [])
c("condiment.honey_mustard", "Ballı hardal", "Honey mustard", "honey mustard", [], [])
c("condiment.garlic_sauce", "Sarımsaklı sos", "Garlic sauce", "garlic sauce", ["sarımsak sosu"], [],
  match="similar")
c("condiment.soy_sauce_low", "Az tuzlu soya sosu", "Low sodium soy sauce",
  "low sodium soy sauce", [], ["reduced sodium soy sauce"])
c("condiment.salt", "Tuz", "Salt", "salt", ["sofra tuzu"], ["table salt"])
c("condiment.black_pepper", "Karabiber", "Black pepper", "black pepper", ["kara biber"], [])
c("condiment.cinnamon", "Tarçın", "Cinnamon", "cinnamon", ["toz tarçın"], ["ground cinnamon"])
c("condiment.cumin", "Kimyon", "Cumin", "cumin", ["toz kimyon"], ["ground cumin"])
c("condiment.paprika", "Toz kırmızı biber", "Paprika", "paprika", ["paprika", "tatlı toz biber"], [])
c("condiment.oregano", "Kekik", "Oregano", "oregano", ["kuru kekik"], ["dried oregano"])
c("condiment.turmeric", "Zerdeçal", "Turmeric", "turmeric", ["toz zerdeçal"], [])
c("condiment.vanilla", "Vanilya", "Vanilla extract", "vanilla extract", ["vanilya özü"], [])
c("condiment.gravy", "Et suyu sos", "Gravy", "gravy", [], ["brown gravy"], match="similar")
c("condiment.chicken_broth", "Tavuk suyu", "Chicken broth", "chicken broth",
  ["tavuk suyu çorbası"], ["chicken stock"])
c("condiment.beef_broth", "Et suyu", "Beef broth", "beef broth", ["dana et suyu", "kemik suyu"],
  ["beef stock", "bone broth"])

# ------------------------------------------------------------------- sweet
c("sweet.white_chocolate", "Beyaz çikolata", "White chocolate", "white chocolate", [], [])
c("sweet.chocolate_bar", "Çikolata bar", "Chocolate bar", "chocolate bar",
  ["çikolatalı bar", "çikolata barı"], ["candy bar"])
c("sweet.wafer", "Gofret", "Wafer", "chocolate wafer", ["çikolatalı gofret"], ["wafers", "chocolate wafer"])
c("sweet.gummy", "Jelibon", "Gummy candy", "gummy bears", ["jelly", "yumuşak şeker"],
  ["gummy bears"])
c("sweet.lollipop", "Lolipop", "Lollipop", "lollipop", ["lolipop şeker"], [])
c("sweet.hard_candy", "Akide şekeri", "Hard candy", "hard candy", ["bonbon"], [])
c("sweet.chewing_gum", "Sakız", "Chewing gum", "chewing gum", [], ["gum"])
c("sweet.marshmallow", "Marshmallow", "Marshmallow", "marshmallows", ["lokum şeker (marshmallow)"],
  ["marshmallows"])
c("sweet.cheesecake", "Cheesecake", "Cheesecake", "cheesecake", ["çizkek", "cheesecake dilimi"], [])
c("sweet.brownie", "Browni", "Brownie", "brownie", ["brownie"], ["brownies"])
c("sweet.carrot_cake", "Havuçlu kek", "Carrot cake", "carrot cake", ["havuçlu pasta"], [])
c("sweet.chocolate_cake", "Çikolatalı pasta", "Chocolate cake", "chocolate cake",
  ["çikolatalı kek"], [])
c("sweet.sponge_cake", "Sade kek", "Sponge cake", "sponge cake", ["pandispanya", "kek"], ["pound cake"])
c("sweet.muffin", "Muffin", "Muffin", "muffin", ["mafin"], ["muffins"])
c("sweet.blueberry_muffin", "Yaban mersinli muffin", "Blueberry muffin", "blueberry muffin", [], [])
c("sweet.chocolate_muffin", "Çikolatalı muffin", "Chocolate muffin", "chocolate muffin", [], [])
c("sweet.cupcake", "Cupcake", "Cupcake", "cupcake", ["kapkek"], ["cupcakes"])
c("sweet.donut", "Donut", "Doughnut", "doughnut", ["donat", "halka tatlı"], ["donut", "donuts"])
c("sweet.apple_pie", "Elmalı turta", "Apple pie", "apple pie", ["elmalı tart"], [])
c("sweet.tiramisu", "Tiramisu", "Tiramisu", "tiramisu", [], [])
c("sweet.macaron", "Makaron", "Macaron", "macarons", ["makaronlar"], ["macarons"])
c("sweet.chocolate_croissant", "Çikolatalı kruvasan", "Chocolate croissant",
  "chocolate croissant", [], ["pain au chocolat"])
c("sweet.cinnamon_roll", "Tarçınlı çörek", "Cinnamon roll", "cinnamon roll",
  ["tarçınlı rulo"], ["cinnamon bun"])
c("sweet.danish", "Danish pastry", "Danish pastry", "danish pastry", ["danimarka çöreği"], ["danish"])
c("sweet.eclair", "Ekler", "Éclair", "eclair", ["ekler pasta"], ["eclair"])
c("sweet.profiterole", "Profiterol", "Profiteroles", "profiteroles", [], ["profiterole"])
c("sweet.creme_caramel", "Krem karamel", "Crème caramel", "creme caramel", [], ["flan"])
c("sweet.chocolate_pudding", "Çikolatalı puding", "Chocolate pudding", "chocolate pudding",
  ["kakaolu puding"], [])
c("sweet.panna_cotta", "Panna cotta", "Panna cotta", "panna cotta", [], [])
c("sweet.biscotti", "Biscotti", "Biscotti", "biscotti", [], [])
c("sweet.oatmeal_cookie", "Yulaflı kurabiye", "Oatmeal cookie", "oatmeal cookie", [], ["oatmeal cookies"])
c("sweet.chocolate_chip_cookie", "Damla çikolatalı kurabiye", "Chocolate chip cookie",
  "chocolate chip cookie", ["çikolata parçacıklı kurabiye"], ["chocolate chip cookies"])
c("sweet.digestive", "Kepekli bisküvi (digestive)", "Digestive biscuit", "digestive biscuit",
  [], ["digestive"], match="similar")
c("sweet.pancakes_protein", "Protein pankek", "Protein pancakes", "protein pancakes",
  ["proteinli pankek"], [])
c("sweet.syrup", "Pankek şurubu", "Pancake syrup", "pancake syrup", [], [], match="similar")
c("sweet.caramel_sauce", "Karamel sos", "Caramel sauce", "caramel sauce", [], [])
c("sweet.chocolate_sauce", "Çikolata sosu", "Chocolate syrup", "chocolate syrup", [], ["chocolate sauce"])
c("sweet.tortilla_chips", "Mısır cipsi", "Tortilla chips", "tortilla chips", ["nachos cipsi"], [])
c("sweet.nachos", "Nachos", "Nachos with cheese", "nachos with cheese", ["peynirli nachos"],
  ["nachos"], match="similar")
c("sweet.rice_crackers", "Pirinç krakeri", "Rice crackers", "rice crackers", [], [])
c("sweet.granola_bar_choc", "Çikolatalı granola bar", "Chocolate granola bar",
  "chocolate granola bar", [], [])
c("sweet.jelly", "Jöle", "Gelatin dessert", "gelatin dessert", ["meyveli jöle"], ["jello", "jelly"])
c("sweet.sorbet", "Sorbe", "Sorbet", "sorbet", ["şerbetli dondurma"], [])
c("sweet.gelato", "Gelato", "Gelato", "gelato", ["italyan dondurması"], [])

# ------------------------------------------------------------------ sports
c("sports.collagen", "Kolajen", "Collagen powder", "collagen peptides",
  ["kolajen tozu", "kollajen"], ["collagen", "collagen peptides"])
c("sports.electrolyte", "Elektrolit içeceği", "Electrolyte drink", "electrolyte drink",
  ["elektrolit tozu"], ["electrolytes"])
c("sports.pre_workout", "Pre-workout", "Pre-workout", "pre workout", ["antrenman öncesi tozu"],
  ["preworkout"])
c("sports.isolate", "Whey izolat", "Whey protein isolate", "whey protein isolate",
  ["izolat protein"], ["whey isolate"])
c("sports.vegan_protein_bar", "Vegan protein bar", "Vegan protein bar", "vegan protein bar", [], [])
c("sports.protein_cookie", "Protein kurabiye", "Protein cookie", "protein cookie", [], [])
c("sports.protein_yogurt", "Proteinli yoğurt", "High protein yogurt", "high protein yogurt",
  ["protein yoğurt"], ["protein yogurt"])
c("sports.protein_milk", "Proteinli süt", "High protein milk", "high protein milk", [], ["protein milk"])
c("sports.rice_cake_choc", "Çikolatalı pirinç patlağı", "Chocolate rice cake",
  "chocolate rice cake", [], [])

# ------------------------------------------------------------------- drink
c("drink.filter_coffee", "Filtre kahve", "Brewed coffee", "brewed coffee",
  ["filtre kahveler"], ["filter coffee", "drip coffee"])
c("drink.americano", "Americano", "Americano", "americano", ["amerikano"], [])
c("drink.iced_coffee", "Buzlu kahve", "Iced coffee", "iced coffee", ["soğuk kahve"], [])
c("drink.iced_latte", "Buzlu latte", "Iced latte", "iced latte", ["ice latte"], [])
c("drink.cold_brew", "Soğuk demleme kahve", "Cold brew coffee", "cold brew coffee",
  ["cold brew"], ["cold brew"])
c("drink.mocha", "Mocha", "Mocha", "mocha", ["moka"], ["caffe mocha"])
c("drink.flat_white", "Flat white", "Flat white", "flat white", [], [])
c("drink.macchiato", "Macchiato", "Macchiato", "macchiato", ["makyato"], [])
c("drink.frappuccino", "Frappe", "Frappé", "frappe", ["frapuçino"], ["frappuccino"])
c("drink.instant_coffee", "Hazır kahve", "Instant coffee", "instant coffee", ["granül kahve"], [])
c("drink.coffee_with_milk", "Sütlü kahve", "Coffee with milk", "coffee with milk", [], [])
c("drink.hot_chocolate", "Sıcak çikolata", "Hot chocolate", "hot chocolate", [], ["hot cocoa"])
c("drink.chai_latte", "Chai latte", "Chai latte", "chai latte", ["çay latte"], [])
c("drink.matcha_latte", "Matcha latte", "Matcha latte", "matcha latte", [], [])
c("drink.iced_tea", "Buzlu çay", "Iced tea", "iced tea", ["soğuk çay", "ice tea"], [])
c("drink.chamomile_tea", "Papatya çayı", "Chamomile tea", "chamomile tea", [], [])
c("drink.mint_tea", "Nane çayı", "Peppermint tea", "peppermint tea", [], ["mint tea"])
c("drink.linden_tea", "Ihlamur", "Linden tea", "linden tea", ["ıhlamur çayı"], [])
c("drink.sage_tea", "Adaçayı", "Sage tea", "sage tea", ["ada çayı"], [])
c("drink.rosehip_tea", "Kuşburnu çayı", "Rosehip tea", "rosehip tea", ["kuşburnu"], [])
c("drink.kombucha", "Kombu çayı", "Kombucha", "kombucha", ["kombucha"], [])
c("drink.lemon_lime_soda", "Gazoz", "Lemon-lime soda", "lemon lime soda", ["sade gazoz"], ["lemon lime soda"])
c("drink.orange_soda", "Portakallı gazoz", "Orange soda", "orange soda", [], [])
c("drink.ginger_ale", "Zencefilli gazoz", "Ginger ale", "ginger ale", [], [])
c("drink.tonic", "Tonik", "Tonic water", "tonic water", ["tonik su"], [])
c("drink.zero_cola", "Şekersiz kola", "Zero sugar cola", "zero sugar cola",
  ["sıfır şeker kola", "kola zero"], ["cola zero"])
c("drink.flavored_water", "Aromalı su", "Flavored water", "flavored water", [], ["flavoured water"])
c("drink.vodka", "Votka", "Vodka", "vodka", [], [])
c("drink.whiskey", "Viski", "Whiskey", "whiskey", [], ["whisky"])
c("drink.gin", "Cin", "Gin", "gin", [], [])
c("drink.rum", "Rom", "Rum", "rum", [], [])
c("drink.tequila", "Tekila", "Tequila", "tequila", [], [])
s("drink.raki", "Rakı", "Anise liqueur", "anise liqueur", [], ["raki", "ouzo"])
c("drink.champagne", "Şampanya", "Champagne", "champagne", [], ["sparkling wine"])
c("drink.rose_wine", "Roze şarap", "Rosé wine", "rose wine", ["pembe şarap"], ["rose wine"])
c("drink.light_beer", "Light bira", "Light beer", "light beer", ["hafif bira"], [])
c("drink.alcohol_free_beer", "Alkolsüz bira", "Non-alcoholic beer", "non alcoholic beer", [],
  ["alcohol free beer"])
c("drink.cider", "Elma şarabı", "Hard cider", "hard cider", ["sider"], [])
c("drink.cocktail_mojito", "Mojito", "Mojito", "mojito", [], [])
c("drink.cocktail_margarita", "Margarita (kokteyl)", "Margarita", "margarita cocktail", [], ["margarita"])
c("drink.aperol_spritz", "Aperol spritz", "Aperol spritz", "aperol spritz", [], ["spritz"])
c("drink.coconut_milk", "Hindistan cevizi sütü", "Coconut milk", "coconut milk", [], [])
c("drink.rice_milk", "Pirinç sütü", "Rice milk", "rice milk", [], [])
c("drink.protein_coffee", "Proteinli kahve", "Protein coffee", "protein coffee", [], [], match="similar")

# ---------------------------------------------------------------- prepared
c("prepared.chicken_burger", "Tavuk burger", "Chicken burger", "chicken burger",
  ["tavuk burgeri"], ["chicken sandwich"])
c("prepared.veggie_burger", "Sebze burger", "Veggie burger", "veggie burger",
  ["vejetaryen burger"], ["vegetarian burger"])
c("prepared.double_cheeseburger", "Duble çizburger", "Double cheeseburger",
  "double cheeseburger", [], [])
c("prepared.pepperoni_pizza", "Pepperoni pizza", "Pepperoni pizza", "pepperoni pizza", [], [])
c("prepared.vegetable_pizza", "Sebzeli pizza", "Vegetable pizza", "vegetable pizza",
  ["vejetaryen pizza"], ["veggie pizza"])
c("prepared.cheese_pizza", "Peynirli pizza", "Cheese pizza", "cheese pizza", ["dört peynirli pizza"], [])
c("prepared.chicken_pizza", "Tavuklu pizza", "Chicken pizza", "chicken pizza", [], [], match="similar")
c("prepared.lasagna", "Lazanya", "Lasagna", "lasagna", [], ["lasagne"])
c("prepared.spaghetti_bolognese", "Spagetti bolonez", "Spaghetti bolognese",
  "spaghetti bolognese", ["bolonez soslu spagetti", "bolonez makarna"], ["spaghetti with meat sauce"])
c("prepared.pasta_tomato_sauce", "Domates soslu makarna", "Pasta with tomato sauce",
  "pasta with marinara sauce", ["napoliten makarna"], ["pasta marinara", "pasta with marinara sauce"])
c("prepared.pasta_alfredo", "Kremalı makarna (Alfredo)", "Fettuccine Alfredo", "fettuccine alfredo",
  ["alfredo makarna"], ["pasta alfredo"])
c("prepared.carbonara", "Karbonara", "Spaghetti carbonara", "spaghetti carbonara",
  ["carbonara", "karbonara makarna"], ["carbonara"])
c("prepared.pesto_pasta", "Pesto soslu makarna", "Pesto pasta", "pesto pasta", [], [])
c("prepared.mac_and_cheese", "Peynirli makarna", "Macaroni and cheese", "macaroni and cheese",
  [], ["mac and cheese", "mac n cheese"])
c("prepared.pasta_salad", "Makarna salatası", "Pasta salad", "pasta salad", [], [], match="similar")
c("prepared.risotto", "Risotto", "Risotto", "risotto", ["rizotto"], [])
c("prepared.mushroom_risotto", "Mantarlı risotto", "Mushroom risotto", "mushroom risotto", [], [])
c("prepared.burrito", "Burrito", "Burrito", "burrito", [], [])
c("prepared.chicken_burrito", "Tavuklu burrito", "Chicken burrito", "chicken burrito", [], [])
c("prepared.taco", "Taco", "Taco", "taco", ["tako"], ["tacos"])
c("prepared.quesadilla", "Quesadilla", "Quesadilla", "quesadilla", ["kesadilya"], [])
c("prepared.fajita", "Fajita", "Fajita", "chicken fajita", ["tavuk fajita"], ["chicken fajita"],
  match="similar")
c("prepared.chicken_caesar", "Tavuklu sezar salata", "Chicken Caesar salad",
  "chicken caesar salad", [], [])
c("prepared.greek_salad", "Yunan salatası", "Greek salad", "greek salad", [], [])
c("prepared.caprese", "Caprese salata", "Caprese salad", "caprese salad", [], [])
c("prepared.cobb_salad", "Cobb salata", "Cobb salad", "cobb salad", [], [])
c("prepared.club_sandwich", "Kulüp sandviç", "Club sandwich", "club sandwich", ["club sandviç"], [])
c("prepared.tuna_sandwich", "Ton balıklı sandviç", "Tuna sandwich", "tuna sandwich", [], [])
c("prepared.chicken_sandwich", "Tavuklu sandviç", "Chicken sandwich", "grilled chicken sandwich",
  [], ["grilled chicken sandwich"], match="similar")
c("prepared.blt", "BLT sandviç", "BLT sandwich", "blt sandwich", [], ["blt"])
c("prepared.ham_cheese_sandwich", "Jambon peynirli sandviç", "Ham and cheese sandwich",
  "ham and cheese sandwich", [], [])
c("prepared.egg_sandwich", "Yumurtalı sandviç", "Egg sandwich", "egg sandwich", [], ["egg salad sandwich"])
c("prepared.bagel_cream_cheese", "Krem peynirli bagel", "Bagel with cream cheese",
  "bagel with cream cheese", [], [])
c("prepared.avocado_toast", "Avokadolu tost", "Avocado toast", "avocado toast", ["avokado tost"], [])
c("prepared.panini", "Panini", "Panini", "panini", [], [])
c("prepared.wrap_veg", "Sebzeli wrap", "Veggie wrap", "veggie wrap", ["sebze dürümü (wrap)"],
  ["vegetable wrap"], match="similar")
c("prepared.sushi_roll", "Suşi rulo", "Sushi roll", "california roll", ["sushi rulo", "kaliforniya rulo"],
  ["california roll"], match="similar")
c("prepared.sashimi", "Sashimi", "Sashimi", "salmon sashimi", ["saşimi"], [], match="similar")
c("prepared.spring_rolls", "Çin böreği (spring roll)", "Spring rolls", "spring rolls",
  ["spring roll", "çin rulosu"], ["spring roll", "egg roll"])
c("prepared.dumplings", "Dumpling", "Dumplings", "dumplings", ["buharda hamur (dumpling)"],
  ["gyoza", "dim sum"], match="similar")
c("prepared.chicken_curry", "Tavuk köri", "Chicken curry", "chicken curry", ["körili tavuk"], [])
c("prepared.curry", "Köri (yemek)", "Curry", "vegetable curry", ["sebzeli köri"],
  ["vegetable curry", "curry"], match="similar")
c("prepared.butter_chicken", "Tereyağlı tavuk (butter chicken)", "Butter chicken",
  "butter chicken", [], [], match="similar")
c("prepared.stir_fry_veg", "Wok sebze", "Vegetable stir fry", "vegetable stir fry",
  ["sebzeli wok", "wok"], ["stir fried vegetables"], match="similar")
c("prepared.chicken_noodles", "Tavuklu noodle", "Chicken noodles", "chicken noodles",
  ["tavuklu erişte (noodle)"], ["chicken lo mein"], match="similar")
c("prepared.poke_bowl", "Poke bowl", "Poke bowl", "poke bowl", ["poke"], ["poke"], match="similar")
c("prepared.chili", "Chili con carne", "Chili con carne", "chili con carne", ["etli chili"],
  ["beef chili"])
c("prepared.shepherds_pie", "Çoban pastası (patatesli kıymalı)", "Shepherd's pie",
  "shepherds pie", [], ["shepherds pie", "cottage pie"])
c("prepared.quiche", "Kiş", "Quiche", "quiche", ["kiş tart"], [])
c("prepared.meatloaf", "Rulo köfte (fırında)", "Meatloaf", "meatloaf", [], [], match="similar")
c("prepared.stuffed_peppers", "Biber dolması (etli)", "Stuffed peppers", "stuffed peppers",
  [], [], match="similar")
c("prepared.minestrone", "Minestrone", "Minestrone soup", "minestrone soup", ["minestrone çorbası"],
  ["minestrone"])
c("prepared.french_onion_soup", "Soğan çorbası", "French onion soup", "french onion soup", [], [],
  match="similar")
c("prepared.broccoli_soup", "Brokoli çorbası", "Cream of broccoli soup", "cream of broccoli soup",
  ["kremalı brokoli çorbası"], ["broccoli soup"], match="similar")
c("prepared.pumpkin_soup", "Balkabağı çorbası", "Pumpkin soup", "pumpkin soup", [], [],
  match="similar")
c("prepared.chicken_noodle_soup", "Şehriyeli tavuk çorbası", "Chicken noodle soup",
  "chicken noodle soup", [], [], match="similar")
c("prepared.fried_calamari_salad", "Ton balıklı salata", "Tuna salad (green)", "tuna salad with greens",
  [], [], match="similar")
c("prepared.chicken_salad", "Tavuklu salata", "Chicken salad", "grilled chicken salad",
  [], ["grilled chicken salad"], match="similar")
c("prepared.mixed_salad", "Karışık salata", "Mixed salad", "mixed salad",
  [], ["side salad", "garden salad"], match="similar")
c("prepared.baked_potato_filled", "Dolgulu fırın patates", "Loaded baked potato",
  "loaded baked potato", [], [], match="similar")
c("prepared.nuggets_fries", "Nugget ve patates", "Chicken nuggets with fries", "chicken nuggets",
  [], [], match="similar")
c("prepared.kids_meal", "Çocuk menüsü", "Kids meal", "kids meal", [], [], match="similar")
c("prepared.scrambled_eggs_toast", "Yumurta ve kızarmış ekmek", "Eggs on toast", "eggs on toast",
  [], [], match="similar")
c("prepared.full_breakfast", "İngiliz kahvaltısı", "Full English breakfast",
  "full english breakfast", [], ["english breakfast", "fry up"], match="similar")
c("prepared.eggs_benedict", "Benedict yumurta", "Eggs Benedict", "eggs benedict",
  ["yumurta benedict"], [])
c("prepared.waffle_toppings", "Meyveli waffle", "Waffle with fruit", "waffle with fruit",
  [], [], match="similar")
c("prepared.acai_bowl", "Açai bowl", "Açaí bowl", "acai bowl", ["acai bowl"], ["acai bowl"])
c("prepared.yogurt_parfait", "Yoğurtlu parfe", "Yogurt parfait", "yogurt parfait",
  ["granolalı yoğurt"], ["yogurt with granola"], match="similar")

# ------------------------------------------------------- regional (no search)
r("regional.imam_bayildi", "İmam bayıldı", "Stuffed eggplant in olive oil (Turkish)", ["veg.eggplant"], [])
r("regional.turlu", "Türlü", "Mixed vegetable stew (Turkish)", ["veg.mixed_vegetables"], [])
r("regional.tas_kebabi", "Tas kebabı", "Beef stew (Turkish)", ["meat.beef_stew_cubes"], [])
r("regional.su_boregi", "Su böreği", "Layered cheese pastry (Turkish)", [], [])
r("regional.kumru", "Kumru", "Kumru sandwich (Turkish)", [], [])
r("regional.islak_hamburger", "Islak hamburger", "Wet burger (Turkish)", ["prepared.hamburger"], [])
r("regional.tavuk_doner_durum", "Tavuk dürüm", "Chicken wrap (Turkish)", ["prepared.chicken_wrap"],
  ["tavuk dürümü"])
r("regional.sutlac", "Sütlaç", "Turkish rice pudding", ["dairy.rice_pudding"], ["fırın sütlaç"])
r("regional.lokma", "Lokma", "Fried dough in syrup (Turkish)", ["sweet.donut"], [])
r("regional.tavuk_gogsu_tatlisi", "Tavuk göğsü tatlısı", "Chicken pudding dessert (Turkish)", [], [])
r("regional.kazandibi", "Kazandibi", "Caramelized milk pudding (Turkish)", ["dairy.milk_pudding"], [])
r("regional.muhallebi", "Muhallebi", "Milk pudding (Turkish)", ["dairy.milk_pudding"], [])
r("regional.cig_borek", "Çiğ börek", "Fried meat pastry (Turkish)", [], [])
r("regional.haydari", "Haydari", "Yogurt dip (Turkish)", ["dairy.strained_yogurt"], [])
r("regional.ali_nazik", "Ali nazik", "Ali nazik (Turkish)", [], [])


def build(normalize, vocab=None, report=None):
    """v1 document + the v2 entries, made collision-free.

    An alias whose key (or plural variant key) an earlier entry already owns
    is dropped: that phrase keeps resolving exactly as in v1. A new entry
    whose English or Turkish label is already owned elsewhere duplicates an
    existing concept and is left out entirely. An exact concept never keeps a
    protected regional alias. Every drop is reported, never silent.
    """
    document = V1.build(normalize)
    owned = {}
    for entry in document["entries"]:
        if entry.get("status") != "active":
            continue
        for lang in ("tr", "en"):
            for alias in entry["aliases"][lang]:
                key = normalize(alias)
                owned[key] = entry["id"]
                for claim in (vocab.variant_keys(key) if vocab else ()):
                    owned.setdefault(claim, entry["id"])
    report = report if report is not None else []
    kept_entries = []
    ids = {entry["id"] for entry in document["entries"]}
    for entry in NEW:
        assert entry["id"] not in ids, entry["id"]
        exact = entry["kind"] == "concept" and entry.get("match") == "exact"

        def claims(key):
            return {key, *(vocab.variant_keys(key) if vocab else ())}

        label_keys = [normalize(entry["label"][lang]) for lang in ("tr", "en")]
        clash = [k for k in label_keys if k and any(c in owned for c in claims(k))]
        if clash:
            report.append(("entry", entry["id"], "label already owned", clash))
            continue
        aliases = {}
        local = set()
        for lang in ("tr", "en"):
            kept = []
            for alias in entry["aliases"][lang]:
                key = normalize(alias)
                if key is None:
                    report.append(("alias", entry["id"], "not normalisable", alias))
                    continue
                if key in local:
                    continue
                if any(c in owned for c in claims(key)):
                    report.append(("alias", entry["id"], "owned", alias))
                    continue
                if exact and vocab and vocab._contains_protected(key):
                    report.append(("alias", entry["id"], "protected regional", alias))
                    continue
                local.add(key)
                kept.append(alias)
            aliases[lang] = kept
        if not aliases["tr"] and not aliases["en"]:
            report.append(("entry", entry["id"], "no alias left", None))
            continue
        entry["aliases"] = aliases
        for key in local:
            for c in claims(key):
                owned.setdefault(c, entry["id"])
        ids.add(entry["id"])
        kept_entries.append(entry)
    known = {e["id"] for e in document["entries"]} | {e["id"] for e in kept_entries}
    for entry in kept_entries:
        field = "refine" if entry["kind"] == "concept" else "similar"
        entry[field] = [ref for ref in entry.get(field, []) if ref in known]
    document["vocabulary_version"] = VERSION
    document["entries"] = document["entries"] + kept_entries
    return document


if __name__ == "__main__":
    out, backend = sys.argv[1], sys.argv[2]
    sys.path.insert(0, backend)
    from app.services import food_search_vocabulary as vocab
    with open(out, "wb") as handle:
        dropped = []
        handle.write(vocab.canonical_bytes(build(vocab.normalize, vocab, dropped)))
    for row in dropped:
        print("dropped", *row, file=sys.stderr)
