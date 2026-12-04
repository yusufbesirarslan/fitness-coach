"""Authoring source for AxisAI Food Search vocabulary v1 (TR/EN).

Independently authored by AxisAI from general Turkish and English food
language. It contains no FatSecret records, identifiers, names copied from
provider results, or nutrition values. ``search_term`` is an AxisAI-chosen
plain English food phrase used as a provider search expression.

This file is the human-edited source; the JSON it emits is generated,
canonical and SHA-256 pinned. It must reproduce the pinned bytes exactly.

    python scripts/food_search_vocabulary_authoring/author_vocabulary_v1.py OUT.json .

A new version: copy this file to ``author_vocabulary_v<N>.py``, bump
``vocabulary_version``, give new entries ``since: N``, never remove or
re-kind an ID, then follow docs/FOOD_SEARCH_LOCALIZATION.md §8.
"""
import json
import sys

ENTRIES = []
BRAND_TOKENS = []


def concept(cid, tr, en, term, tra=(), ena=(), *, match="exact", q=None,
            refine=()):
    ENTRIES.append({
        "id": cid, "kind": "concept", "status": "active", "since": 1,
        "group": cid.split(".", 1)[0],
        "label": {"tr": tr, "en": en},
        "search_term": term,
        "match": match,
        "qualifiers": dict(q or {}),
        "refine": list(refine),
        "aliases": {"tr": list(tra), "en": list(ena)},
    })


def choice(cid, tr, en, options, tra=(), ena=()):
    ENTRIES.append({
        "id": cid, "kind": "choice", "status": "active", "since": 1,
        "group": "choice",
        "label": {"tr": tr, "en": en},
        "options": list(options),
        "aliases": {"tr": list(tra), "en": list(ena)},
    })


def regional(cid, tr, en, similar=(), tra=(), ena=()):
    ENTRIES.append({
        "id": cid, "kind": "regional", "status": "active", "since": 1,
        "group": "regional",
        "label": {"tr": tr, "en": en},
        "similar": list(similar),
        "aliases": {"tr": list(tra), "en": list(ena)},
    })


RAW = {"state": "raw"}
COOKED = {"state": "cooked"}
DRY = {"state": "dry"}

# ---------------------------------------------------------------- poultry
concept("poultry.chicken", "Tavuk", "Chicken", "chicken",
        ["tavuk", "piliç", "tavuk eti", "piliç eti"], ["chicken", "chicken meat"],
        refine=["poultry.chicken_breast", "poultry.chicken_leg",
                "poultry.chicken_wing", "poultry.chicken_whole_roasted"])
concept("poultry.chicken_breast", "Tavuk göğsü", "Chicken breast", "chicken breast",
        ["tavuk göğsü", "tavuk göğüs", "tavuk göğüs eti", "göğüs eti",
         "piliç göğsü", "piliç göğüs", "tavuk göksü", "tavuk gösü", "tauk göğsü",
         "tavuk göğsü eti"],
        ["chicken breast", "chicken breast meat"],
        q={"state": "unspecified"},
        refine=["poultry.chicken_breast_raw", "poultry.chicken_breast_grilled",
                "poultry.chicken_breast_boiled", "poultry.chicken_breast_skin_on"])
concept("poultry.chicken_breast_raw", "Tavuk göğsü (çiğ)", "Chicken breast (raw)",
        "raw chicken breast",
        ["çiğ tavuk göğsü", "çiğ tavuk göğüs", "çiğ piliç göğsü"],
        ["raw chicken breast", "uncooked chicken breast"], q={**RAW, "skin": "skinless"})
concept("poultry.chicken_breast_grilled", "Izgara tavuk göğsü",
        "Grilled chicken breast", "grilled chicken breast",
        ["ızgara tavuk göğsü", "ızgara tavuk göğüs", "ızgara piliç göğsü"],
        ["grilled chicken breast"], q={"state": "grilled"})
concept("poultry.chicken_grilled", "Izgara tavuk", "Grilled chicken", "grilled chicken",
        ["ızgara tavuk", "tavuk ızgara", "ızgara piliç", "piliç ızgara"],
        ["grilled chicken"], q={"state": "grilled"})
concept("poultry.chicken_breast_boiled", "Haşlanmış tavuk göğsü",
        "Boiled chicken breast", "boiled chicken breast",
        ["haşlanmış tavuk göğsü", "haşlama tavuk göğsü", "haşlanmış tavuk göğüs"],
        ["boiled chicken breast", "poached chicken breast"],
        q={"state": "boiled"})
concept("poultry.chicken_breast_cooked", "Pişmiş tavuk göğsü",
        "Cooked chicken breast", "cooked chicken breast",
        ["pişmiş tavuk göğsü", "pişmiş tavuk göğüs", "fırında tavuk göğsü",
         "fırın tavuk göğsü"],
        ["cooked chicken breast", "roasted chicken breast", "baked chicken breast"],
        q=COOKED)
concept("poultry.chicken_breast_skin_on", "Derili tavuk göğsü",
        "Chicken breast with skin", "chicken breast with skin",
        ["derili tavuk göğsü", "derili tavuk göğüs"],
        ["chicken breast with skin", "skin on chicken breast"], q={"skin": "skin_on"})
concept("poultry.chicken_leg", "Tavuk but", "Chicken leg", "chicken leg",
        ["tavuk but", "piliç but", "tavuk budu"], ["chicken leg"],
        refine=["poultry.chicken_drumstick", "poultry.chicken_thigh_boneless"])
concept("poultry.chicken_drumstick", "Tavuk baget", "Chicken drumstick",
        "chicken drumstick", ["tavuk baget", "baget tavuk", "piliç baget"],
        ["chicken drumstick", "drumstick"])
concept("poultry.chicken_thigh_boneless", "Kemiksiz tavuk but (pirzola)",
        "Boneless chicken thigh", "boneless skinless chicken thigh",
        ["tavuk pirzola", "kemiksiz tavuk but", "kemiksiz but", "piliç pirzola"],
        ["boneless chicken thigh", "chicken thigh", "skinless chicken thigh"],
        q={"skin": "skinless"})
concept("poultry.chicken_wing", "Tavuk kanat", "Chicken wing", "chicken wing",
        ["tavuk kanat", "kanat", "piliç kanat", "tavuk kanadı"], ["chicken wing"])
concept("poultry.chicken_whole_roasted", "Fırında tavuk",
        "Roasted chicken", "roasted chicken",
        ["bütün tavuk", "fırında tavuk", "fırın tavuk", "çevirme tavuk"],
        ["roast chicken", "roasted chicken", "rotisserie chicken"], q=COOKED)
concept("poultry.chicken_liver", "Tavuk ciğeri", "Chicken liver", "chicken liver",
        ["tavuk ciğeri", "tavuk ciğer", "piliç ciğeri"], ["chicken liver"])
concept("poultry.chicken_gizzard", "Tavuk taşlığı", "Chicken gizzard",
        "chicken gizzard", ["tavuk taşlık", "taşlık", "tavuk taşlığı"],
        ["chicken gizzard"])
concept("poultry.ground_chicken", "Tavuk kıyma", "Ground chicken", "ground chicken",
        ["tavuk kıyma", "tavuk kıyması", "piliç kıyma"], ["ground chicken", "minced chicken"])
concept("poultry.chicken_nuggets", "Tavuk nugget", "Chicken nuggets",
        "chicken nuggets", ["tavuk nugget", "nugget", "naget"], ["chicken nuggets"])
concept("poultry.chicken_schnitzel", "Tavuk şinitzel", "Chicken schnitzel",
        "chicken schnitzel", ["tavuk şinitzel", "tavuk şnitzel", "piliç şinitzel"],
        ["chicken schnitzel", "breaded chicken breast"], q={"preparation": "breaded"})
concept("poultry.turkey", "Hindi eti", "Turkey", "turkey meat",
        ["hindi", "hindi eti"], ["turkey meat"], refine=["poultry.turkey_breast"])
concept("poultry.turkey_breast", "Hindi göğsü", "Turkey breast", "turkey breast",
        ["hindi göğsü", "hindi göğüs"], ["turkey breast"])
concept("poultry.turkey_smoked_slices", "Hindi füme (dilim)",
        "Smoked turkey breast slices", "smoked turkey breast",
        ["hindi füme", "füme hindi", "hindi jambon"],
        ["smoked turkey", "deli turkey", "sliced turkey breast"], match="similar")
concept("poultry.ground_turkey", "Hindi kıyma", "Ground turkey", "ground turkey",
        ["hindi kıyma", "hindi kıyması"], ["ground turkey"])
concept("poultry.duck", "Ördek eti", "Duck", "duck meat", ["ördek", "ördek eti"],
        ["duck", "duck meat"])

# ------------------------------------------------------------------- meat
concept("meat.beef", "Dana / sığır eti", "Beef", "beef",
        ["dana eti", "sığır eti", "dana", "sığır"], ["beef"],
        refine=["meat.ground_beef_lean", "meat.beef_steak", "meat.beef_tenderloin",
                "meat.beef_stew_cubes"])
concept("meat.ground_beef", "Kıyma", "Ground beef", "ground beef",
        ["kıyma", "dana kıyma", "sığır kıyma", "dana kıyması", "kiyma"],
        ["ground beef", "minced beef", "beef mince"], q={"fat": "unspecified"},
        refine=["meat.ground_beef_lean", "meat.ground_beef_regular"])
concept("meat.ground_beef_lean", "Yağsız kıyma", "Lean ground beef",
        "lean ground beef",
        ["yağsız kıyma", "az yağlı kıyma", "yağsız dana kıyma", "light kıyma"],
        ["lean ground beef", "extra lean ground beef"], q={"fat": "lean"})
concept("meat.ground_beef_regular", "Yağlı kıyma", "Regular ground beef",
        "ground beef 80% lean",
        ["yağlı kıyma", "orta yağlı kıyma", "normal kıyma"],
        ["regular ground beef", "80 20 ground beef"], q={"fat": "regular"})
concept("meat.beef_steak", "Biftek", "Beef steak", "beef steak",
        ["biftek", "dana biftek", "steak", "stek"], ["beef steak", "steak"])
concept("meat.beef_tenderloin", "Dana bonfile", "Beef tenderloin", "beef tenderloin",
        ["bonfile", "dana bonfile", "sığır bonfile"], ["beef tenderloin", "filet mignon"])
concept("meat.ribeye", "Antrikot", "Ribeye steak", "ribeye steak",
        ["antrikot", "dana antrikot"], ["ribeye", "ribeye steak", "rib eye steak"])
concept("meat.beef_stew_cubes", "Kuşbaşı dana eti", "Beef stew meat (cubes)",
        "beef stew meat", ["kuşbaşı", "kuşbaşı et", "dana kuşbaşı", "kuşbaşı dana"],
        ["beef stew meat", "beef cubes"], match="similar")
concept("meat.beef_liver", "Dana ciğeri", "Beef liver", "beef liver",
        ["dana ciğer", "dana ciğeri", "sığır ciğeri"], ["beef liver"])
concept("meat.lamb", "Kuzu eti", "Lamb", "lamb", ["kuzu eti", "kuzu"], ["lamb", "lamb meat"],
        refine=["meat.lamb_chop", "meat.ground_lamb"])
concept("meat.lamb_chop", "Kuzu pirzola", "Lamb chop", "lamb chop",
        ["kuzu pirzola", "pirzola", "kuzu kotlet"], ["lamb chop", "lamb chops"])
concept("meat.ground_lamb", "Kuzu kıyma", "Ground lamb", "ground lamb",
        ["kuzu kıyma", "kuzu kıyması"], ["ground lamb"])
concept("meat.lamb_liver", "Kuzu ciğeri", "Lamb liver", "lamb liver",
        ["kuzu ciğer", "kuzu ciğeri", "arnavut ciğeri"], ["lamb liver"])
concept("meat.mutton", "Koyun eti", "Mutton", "mutton", ["koyun eti", "koyun"], ["mutton"])
concept("meat.veal", "Dana (buzağı) eti", "Veal", "veal",
        ["buzağı eti", "süt dana eti"], ["veal"])
concept("meat.frankfurter", "Sosis", "Frankfurter (hot dog)", "frankfurter",
        ["sosis", "sosisler", "dana sosis", "hot dog sosisi"],
        ["frankfurter", "hot dog sausage", "wiener"])
concept("meat.beef_sausage", "Sığır sosisi", "Beef sausage",
        "beef sausage", ["sığır sosisi"], ["beef sausage"],
        match="similar")
concept("meat.salami", "Salam", "Salami", "salami", ["salam", "dana salam"], ["salami"])
concept("meat.pastrami", "Pastırma benzeri (pastrami)", "Pastrami", "beef pastrami",
        ["pastrami"], ["pastrami", "beef pastrami"], match="similar")
concept("meat.roast_beef", "Rosto dana (dilim)", "Roast beef", "roast beef",
        ["rozbif", "dana rosto"], ["roast beef"])
concept("meat.beef_jerky", "Kurutulmuş et (jerky)", "Beef jerky", "beef jerky",
        ["kurutulmuş et", "kuru et", "jerky"], ["beef jerky"], q={"state": "dried"})
concept("meat.gyro_meat", "Gyro eti (döner benzeri)", "Gyro meat", "gyro meat",
        ["gyro"], ["gyro meat", "gyros"], match="similar")
concept("meat.meatballs", "Köfte benzeri (meatball)", "Beef meatballs",
        "beef meatballs", [], ["meatballs", "beef meatballs"],
        match="similar")
concept("meat.beef_burger_patty", "Hamburger köftesi", "Beef burger patty",
        "beef patty", ["hamburger köftesi", "burger köftesi", "burger eti"],
        ["beef patty", "burger patty", "hamburger patty"])
concept("meat.shish_kebab", "Şiş kebap benzeri", "Shish kebab", "shish kebab",
        ["şiş kebap", "et şiş", "kuzu şiş"], ["shish kebab", "lamb kebab"],
        match="similar")
concept("meat.chicken_kebab", "Tavuk şiş benzeri", "Chicken kebab", "chicken kebab",
        ["tavuk şiş", "piliç şiş"], ["chicken kebab", "chicken skewer"], match="similar")

# ------------------------------------------------------------------- fish
concept("fish.salmon", "Somon", "Salmon", "salmon", ["somon", "somon balığı", "somon fileto"],
        ["salmon", "salmon fillet"], refine=["fish.salmon_smoked", "fish.salmon_raw"])
concept("fish.salmon_raw", "Somon (çiğ)", "Salmon (raw)", "raw salmon",
        ["çiğ somon"], ["raw salmon"], q=RAW)
concept("fish.salmon_smoked", "Füme somon", "Smoked salmon", "smoked salmon",
        ["füme somon", "somon füme", "tütsülenmiş somon"], ["smoked salmon", "lox"],
        q={"state": "smoked"})
concept("fish.tuna", "Ton balığı", "Tuna", "tuna", ["ton balığı", "ton", "orkinos"],
        ["tuna"], refine=["fish.tuna_canned", "fish.tuna_canned_water", "fish.tuna_canned_oil"])
concept("fish.tuna_canned", "Konserve ton balığı", "Canned tuna", "canned tuna",
        ["konserve ton balığı", "ton balığı konserve", "ton balığı konservesi",
         "konserve ton"],
        ["canned tuna", "tinned tuna"], q={"state": "canned", "fat": "unspecified"},
        refine=["fish.tuna_canned_water", "fish.tuna_canned_oil"])
concept("fish.tuna_canned_water", "Ton balığı (suda konserve)", "Tuna canned in water",
        "tuna canned in water",
        ["suda ton balığı", "ton balığı suda", "suda konserve ton balığı"],
        ["tuna in water", "canned tuna in water"], q={"state": "canned", "fat": "in_water"})
concept("fish.tuna_canned_oil", "Ton balığı (yağlı konserve)", "Tuna canned in oil",
        "tuna canned in oil",
        ["yağlı ton balığı", "zeytinyağlı ton balığı", "ayçiçek yağlı ton balığı"],
        ["tuna in oil", "canned tuna in oil"],
        q={"state": "canned", "fat": "in_oil"})
concept("fish.sea_bass", "Levrek", "Sea bass", "sea bass", ["levrek", "levrek balığı"],
        ["sea bass", "european sea bass"])
concept("fish.sea_bream", "Çipura", "Sea bream", "sea bream", ["çipura", "çipura balığı"],
        ["sea bream", "gilthead bream"])
concept("fish.anchovy", "Hamsi", "Anchovy", "anchovy", ["hamsi", "hamsi balığı"],
        ["anchovy", "fresh anchovy"])
concept("fish.mackerel", "Uskumru", "Mackerel", "mackerel",
        ["uskumru", "kolyoz", "uskumru balığı"], ["mackerel", "atlantic mackerel"])
concept("fish.bluefish", "Lüfer", "Bluefish", "bluefish", ["lüfer", "çinekop"], ["bluefish"])
concept("fish.sardine", "Sardalya", "Sardines", "sardines", ["sardalya", "sardalye"],
        ["sardine", "sardines"])
concept("fish.trout", "Alabalık", "Trout", "trout", ["alabalık", "alabalik balığı"],
        ["trout", "rainbow trout"])
concept("fish.cod", "Morina", "Cod", "cod", ["morina", "morina balığı"], ["cod", "cod fillet"])
concept("fish.whiting", "Mezgit", "Whiting", "whiting", ["mezgit"], ["whiting"])
concept("fish.turbot", "Kalkan", "Turbot", "turbot", ["kalkan balığı", "kalkan"], ["turbot"])
concept("fish.tilapia", "Tilapya", "Tilapia", "tilapia", ["tilapya", "tilapia"], ["tilapia"])
concept("fish.shrimp", "Karides", "Shrimp", "shrimp", ["karides", "jumbo karides"],
        ["shrimp", "prawns", "prawn"])
concept("fish.squid", "Kalamar", "Squid", "squid", ["kalamar", "mürekkep balığı"],
        ["squid", "calamari"])
concept("fish.octopus", "Ahtapot", "Octopus", "octopus", ["ahtapot"], ["octopus"])
concept("fish.mussels", "Midye", "Mussels", "mussels", ["midye", "haşlanmış midye"],
        ["mussels", "mussel"])
concept("fish.fish_sticks", "Balık kroket / pane balık", "Fish sticks",
        "fish sticks", ["balık kroket", "pane balık", "balık parmak"],
        ["fish sticks", "fish fingers"], q={"preparation": "breaded"})

# ------------------------------------------------------------------- eggs
concept("egg.egg", "Yumurta", "Egg", "egg", ["yumurta", "tavuk yumurtası", "yumurtalar", "yumruta", "yumurata"],
        ["egg", "whole egg", "large egg"],
        refine=["egg.boiled", "egg.fried", "egg.scrambled", "egg.omelette", "egg.white"])
concept("egg.boiled", "Haşlanmış yumurta", "Boiled egg", "boiled egg",
        ["haşlanmış yumurta", "haşlama yumurta", "kaynamış yumurta", "haşlanmış yumurtalar"],
        ["boiled egg", "boiled eggs"], q={"state": "boiled"},
        refine=["egg.hard_boiled", "egg.soft_boiled"])
concept("egg.hard_boiled", "Katı yumurta", "Hard-boiled egg", "hard boiled egg",
        ["katı yumurta", "katı haşlanmış yumurta", "tam pişmiş yumurta"],
        ["hard boiled egg", "hard-boiled egg"], q={"state": "boiled"})
concept("egg.soft_boiled", "Rafadan yumurta", "Soft-boiled egg", "soft boiled egg",
        ["rafadan yumurta", "rafadan", "kayısı kıvamında yumurta"],
        ["soft boiled egg", "soft-boiled egg"], q={"state": "boiled"})
concept("egg.fried", "Sahanda yumurta", "Fried egg", "fried egg",
        ["sahanda yumurta", "yağda yumurta", "kızarmış yumurta", "tavada yumurta"],
        ["fried egg", "sunny side up egg"], q={"state": "fried"})
concept("egg.scrambled", "Çırpılmış yumurta", "Scrambled eggs", "scrambled eggs",
        ["çırpılmış yumurta", "karıştırılmış yumurta", "scrambled yumurta"],
        ["scrambled eggs", "scrambled egg"], q=COOKED)
concept("egg.omelette", "Omlet", "Omelette", "omelet", ["omlet", "sade omlet"],
        ["omelette", "omelet", "plain omelet"], q=COOKED)
concept("egg.white", "Yumurta akı", "Egg white", "egg white",
        ["yumurta akı", "yumurta beyazı", "yumurtanın akı"], ["egg white", "egg whites"])
concept("egg.yolk", "Yumurta sarısı", "Egg yolk", "egg yolk",
        ["yumurta sarısı", "yumurtanın sarısı"], ["egg yolk", "egg yolks"])
concept("egg.raw", "Çiğ yumurta", "Raw egg", "raw egg", ["çiğ yumurta"], ["raw egg"], q=RAW)
concept("egg.quail", "Bıldırcın yumurtası", "Quail egg", "quail egg",
        ["bıldırcın yumurtası", "bıldırcın yumurta"], ["quail egg", "quail eggs"])

# ------------------------------------------------------------------ dairy
concept("dairy.milk", "Süt", "Milk", "milk", ["süt", "inek sütü"], ["milk", "cow milk"],
        q={"fat": "unspecified"},
        refine=["dairy.milk_whole", "dairy.milk_reduced_fat", "dairy.milk_skim",
                "dairy.milk_lactose_free"])
concept("dairy.milk_whole", "Tam yağlı süt", "Whole milk", "whole milk",
        ["tam yağlı süt", "tam yağlı inek sütü", "yağlı süt"], ["whole milk", "full fat milk"],
        q={"fat": "whole"})
concept("dairy.milk_reduced_fat", "Yarım yağlı süt", "Reduced-fat milk",
        "reduced fat milk", ["yarım yağlı süt", "az yağlı süt"],
        ["reduced fat milk", "2% milk", "semi skimmed milk"],
        match="similar", q={"fat": "reduced"})
concept("dairy.milk_skim", "Yağsız süt", "Skim milk", "skim milk",
        ["yağsız süt", "yağı alınmış süt", "sıfır yağlı süt"], ["skim milk", "skimmed milk",
                                                          "fat free milk", "nonfat milk"],
        q={"fat": "nonfat"})
concept("dairy.milk_lactose_free", "Laktozsuz süt", "Lactose-free milk",
        "lactose free milk", ["laktozsuz süt", "laktoz içermeyen süt"],
        ["lactose free milk", "lactose-free milk"])
concept("dairy.chocolate_milk", "Kakaolu süt", "Chocolate milk", "chocolate milk",
        ["kakaolu süt", "çikolatalı süt"], ["chocolate milk"], q={"sugar": "sweetened"})
concept("dairy.goat_milk", "Keçi sütü", "Goat milk", "goat milk", ["keçi sütü"],
        ["goat milk", "goats milk"])
concept("dairy.milk_powder", "Süt tozu", "Milk powder", "dry milk powder",
        ["süt tozu", "toz süt"], ["milk powder", "powdered milk", "dry milk"])
concept("dairy.yogurt", "Yoğurt", "Plain yogurt", "plain yogurt",
        ["yoğurt", "sade yoğurt", "yoğurt sade", "ev yoğurdu", "yogurt", "yourt", "yogurtt"],
        ["plain yogurt", "yogurt", "yoghurt", "natural yogurt"],
        q={"fat": "unspecified", "sugar": "unsweetened"},
        refine=["dairy.yogurt_whole", "dairy.yogurt_low_fat", "dairy.yogurt_nonfat",
                "dairy.strained_yogurt"])
concept("dairy.yogurt_whole", "Tam yağlı yoğurt", "Whole-milk plain yogurt",
        "whole milk plain yogurt", ["tam yağlı yoğurt", "yağlı yoğurt"],
        ["whole milk yogurt", "full fat yogurt"], q={"fat": "whole", "sugar": "unsweetened"})
concept("dairy.yogurt_low_fat", "Az yağlı yoğurt", "Low-fat plain yogurt",
        "low fat plain yogurt", ["az yağlı yoğurt", "yarım yağlı yoğurt", "light yoğurt"],
        ["low fat yogurt", "low-fat yogurt"], q={"fat": "low", "sugar": "unsweetened"})
concept("dairy.yogurt_nonfat", "Yağsız yoğurt", "Nonfat plain yogurt",
        "nonfat plain yogurt", ["yağsız yoğurt", "yağı alınmış yoğurt"],
        ["nonfat yogurt", "fat free yogurt", "non-fat yogurt"],
        q={"fat": "nonfat", "sugar": "unsweetened"})
concept("dairy.strained_yogurt", "Süzme yoğurt", "Strained (Greek-style) yogurt",
        "plain greek yogurt",
        ["süzme yoğurt", "süzme", "yunan yoğurdu", "kaymaksız süzme yoğurt"],
        ["greek yogurt", "strained yogurt", "plain greek yogurt"],
        q={"fat": "unspecified", "sugar": "unsweetened"})
concept("dairy.fruit_yogurt", "Meyveli yoğurt", "Fruit yogurt", "fruit yogurt",
        ["meyveli yoğurt", "çilekli yoğurt"], ["fruit yogurt", "strawberry yogurt"],
        q={"sugar": "sweetened"})
concept("dairy.kefir", "Kefir", "Kefir", "kefir", ["kefir", "sade kefir"], ["kefir", "plain kefir"])
concept("dairy.yogurt_drink", "İçilebilir yoğurt (tatlandırılmış)",
        "Drinkable yogurt (sweetened)", "drinkable yogurt",
        ["içilebilir yoğurt", "içme yoğurdu"], ["drinkable yogurt", "yogurt drink"],
        match="similar", q={"sugar": "sweetened"})
concept("dairy.cheddar", "Çedar peyniri", "Cheddar cheese", "cheddar cheese",
        ["çedar", "çedar peyniri", "cheddar peyniri"], ["cheddar", "cheddar cheese"])
concept("dairy.mozzarella", "Mozzarella", "Mozzarella cheese", "mozzarella cheese",
        ["mozzarella", "mozarella", "mozzarella peyniri", "mozarella peyniri"],
        ["mozzarella", "mozzarella cheese"])
concept("dairy.parmesan", "Parmesan", "Parmesan cheese", "parmesan cheese",
        ["parmesan", "parmesan peyniri", "parmezan"], ["parmesan", "parmesan cheese"])
concept("dairy.feta", "Feta peyniri", "Feta cheese", "feta cheese",
        ["feta", "feta peyniri"], ["feta", "feta cheese"])
concept("dairy.halloumi", "Hellim", "Halloumi", "halloumi cheese",
        ["hellim", "hellim peyniri"], ["halloumi", "halloumi cheese"])
concept("dairy.cottage_cheese", "Cottage peyniri", "Cottage cheese", "cottage cheese",
        ["cottage peyniri", "cottage", "kotaj peyniri"], ["cottage cheese"])
concept("dairy.ricotta", "Ricotta", "Ricotta cheese", "ricotta cheese",
        ["ricotta", "rikota", "ricotta peyniri"], ["ricotta", "ricotta cheese"])
concept("dairy.cream_cheese", "Krem peynir", "Cream cheese", "cream cheese",
        ["krem peynir", "krem peyniri", "sürülebilir peynir"], ["cream cheese"])
concept("dairy.string_cheese", "Tel peynir (string)", "String cheese", "string cheese",
        ["tel peynir"], ["string cheese"], match="similar")
concept("dairy.light_cheese", "Light peynir", "Light cheese (reduced fat)",
        "reduced fat cheese", ["light peynir", "az yağlı peynir"],
        ["reduced fat cheese", "light cheese", "low fat cheese"], match="similar",
        q={"fat": "reduced"})
concept("dairy.butter", "Tereyağı", "Butter", "butter",
        ["tereyağı", "tereyağ", "tuzlu tereyağı", "tuzsuz tereyağı"], ["butter", "salted butter"])
concept("dairy.ghee", "Sade yağ (ghee)", "Ghee (clarified butter)", "ghee",
        ["sade yağ", "sadeyağ", "ghee"], ["ghee", "clarified butter"], match="similar")
concept("dairy.cream", "Krema", "Cream", "cream", ["krema", "sıvı krema", "pişirme kreması"],
        ["cream", "heavy cream", "cooking cream"])
concept("dairy.sour_cream", "Ekşi krema", "Sour cream", "sour cream", ["ekşi krema"],
        ["sour cream"])
concept("dairy.clotted_cream", "Kaymak benzeri (clotted cream)", "Clotted cream",
        "clotted cream", [], ["clotted cream"], match="similar")
concept("dairy.ice_cream", "Dondurma", "Ice cream", "ice cream",
        ["dondurma", "vanilyalı dondurma"], ["ice cream", "vanilla ice cream"],
        q={"sugar": "sweetened"})
concept("dairy.rice_pudding", "Sütlaç benzeri (rice pudding)", "Rice pudding",
        "rice pudding", ["sütlaç", "fırın sütlaç"], ["rice pudding"], match="similar",
        q={"sugar": "sweetened"})
concept("dairy.milk_pudding", "Muhallebi benzeri (milk pudding)", "Milk pudding",
        "vanilla pudding", ["muhallebi", "puding", "vanilyalı puding"], ["vanilla pudding",
                                                                    "milk pudding", "pudding"],
        match="similar", q={"sugar": "sweetened"})

# ---------------------------------------------------- grains and starches
concept("grain.rice", "Pirinç", "Rice", "rice", ["pirinç", "pirinc"], ["rice"],
        q={"state": "unspecified"},
        refine=["grain.rice_white_dry", "grain.rice_white_cooked", "grain.rice_brown_dry",
                "grain.rice_brown_cooked"])
concept("grain.rice_white_dry", "Beyaz pirinç (çiğ)", "White rice (uncooked)",
        "white rice uncooked",
        ["çiğ pirinç", "çiğ beyaz pirinç", "pişmemiş pirinç", "kuru pirinç"],
        ["uncooked white rice", "raw white rice", "dry white rice"], q=DRY)
concept("grain.rice_white", "Beyaz pirinç", "White rice", "white rice",
        ["beyaz pirinç", "baldo pirinç", "osmancık pirinç", "baldo", "osmancık"],
        ["white rice", "long grain rice"], q={"state": "unspecified"},
        refine=["grain.rice_white_dry", "grain.rice_white_cooked"])
concept("grain.rice_white_cooked", "Beyaz pirinç (pişmiş)", "White rice (cooked)",
        "cooked white rice",
        ["pişmiş pirinç", "haşlanmış pirinç", "pişmiş beyaz pirinç", "haşlama pirinç",
         "sade pirinç haşlama"],
        ["cooked white rice", "boiled rice", "steamed rice", "cooked rice"], q=COOKED)
concept("grain.rice_brown_dry", "Esmer pirinç (çiğ)", "Brown rice (uncooked)",
        "brown rice uncooked", ["çiğ esmer pirinç", "kuru esmer pirinç"],
        ["uncooked brown rice", "raw brown rice"], q=DRY)
concept("grain.rice_brown", "Esmer pirinç", "Brown rice", "brown rice",
        ["esmer pirinç", "kahverengi pirinç"], ["brown rice"],
        q={"state": "unspecified"},
        refine=["grain.rice_brown_dry", "grain.rice_brown_cooked"])
concept("grain.rice_brown_cooked", "Esmer pirinç (pişmiş)", "Brown rice (cooked)",
        "cooked brown rice", ["pişmiş esmer pirinç", "haşlanmış esmer pirinç"],
        ["cooked brown rice"], q=COOKED)
concept("grain.rice_pilaf", "Pirinç pilavı", "Rice pilaf", "rice pilaf",
        ["pilav", "pirinç pilavı", "tereyağlı pilav", "sade pilav"], ["rice pilaf", "pilaf"],
        match="similar", q=COOKED)
concept("grain.basmati_cooked", "Basmati pirinç (pişmiş)", "Basmati rice (cooked)",
        "cooked basmati rice", ["basmati pirinç pişmiş", "pişmiş basmati"],
        ["cooked basmati rice"], q=COOKED)
concept("grain.basmati_dry", "Basmati pirinç (çiğ)", "Basmati rice (uncooked)",
        "basmati rice uncooked", ["çiğ basmati", "çiğ basmati pirinç"],
        ["uncooked basmati rice"], q=DRY)
concept("grain.basmati", "Basmati pirinç", "Basmati rice", "basmati rice",
        ["basmati pirinç", "basmati", "basmati pirinci"], ["basmati rice"],
        q={"state": "unspecified"}, refine=["grain.basmati_dry", "grain.basmati_cooked"])
concept("grain.bulgur", "Bulgur", "Bulgur", "bulgur", ["bulgur", "pilavlık bulgur",
                                                       "köftelik bulgur"],
        ["bulgur", "bulgur wheat"], q={"state": "unspecified"},
        refine=["grain.bulgur_dry", "grain.bulgur_cooked"])
concept("grain.bulgur_dry", "Bulgur (çiğ)", "Bulgur (dry)", "bulgur dry",
        ["çiğ bulgur", "kuru bulgur"], ["dry bulgur", "uncooked bulgur"], q=DRY)
concept("grain.bulgur_cooked", "Bulgur (pişmiş)", "Bulgur (cooked)", "cooked bulgur",
        ["pişmiş bulgur", "haşlanmış bulgur"], ["cooked bulgur"], q=COOKED)
concept("grain.bulgur_pilaf", "Bulgur pilavı", "Bulgur pilaf", "bulgur pilaf",
        ["bulgur pilavı", "domatesli bulgur pilavı"], ["bulgur pilaf"], match="similar",
        q=COOKED)
concept("grain.oats", "Yulaf", "Oats", "oats", ["yulaf", "yulaflar"], ["oats", "oat"],
        refine=["grain.rolled_oats", "grain.oatmeal_cooked", "grain.oat_bran"])
concept("grain.rolled_oats", "Yulaf ezmesi", "Rolled oats", "rolled oats",
        ["yulaf ezmesi", "yulaf ezme", "yulaf ezmeleri", "yulaf ezmasi", "yulaf ezmsi",
         "çiğ yulaf ezmesi", "iri yulaf ezmesi"],
        ["rolled oats", "old fashioned oats", "oat flakes"], q=DRY)
concept("grain.instant_oats", "Hazır yulaf", "Instant oats", "instant oatmeal",
        ["hazır yulaf", "hazır yulaf ezmesi", "ince yulaf ezmesi"],
        ["instant oats", "instant oatmeal", "quick oats"], q=DRY)
concept("grain.oatmeal_cooked", "Yulaf lapası", "Oatmeal (cooked)", "cooked oatmeal",
        ["yulaf lapası", "pişmiş yulaf", "sütlü yulaf", "porridge"],
        ["cooked oatmeal", "porridge", "oatmeal"], q=COOKED)
concept("grain.oat_bran", "Yulaf kepeği", "Oat bran", "oat bran",
        ["yulaf kepeği", "yulaf kepek"], ["oat bran"])
concept("grain.pasta", "Makarna", "Pasta", "pasta", ["makarna", "spagetti", "penne"],
        ["pasta", "spaghetti", "penne"], q={"state": "unspecified"},
        refine=["grain.pasta_dry", "grain.pasta_cooked", "grain.pasta_whole_wheat_dry"])
concept("grain.pasta_dry", "Makarna (çiğ)", "Pasta (dry)", "dry pasta",
        ["çiğ makarna", "kuru makarna", "pişmemiş makarna"], ["dry pasta", "uncooked pasta"],
        q=DRY)
concept("grain.pasta_cooked", "Makarna (pişmiş)", "Pasta (cooked)", "cooked pasta",
        ["pişmiş makarna", "haşlanmış makarna", "haşlama makarna", "sade makarna"],
        ["cooked pasta", "boiled pasta", "cooked spaghetti"], q=COOKED)
concept("grain.pasta_whole_wheat_dry", "Tam buğday makarna (çiğ)",
        "Whole wheat pasta (dry)", "whole wheat pasta dry",
        ["tam buğday makarna", "tam buğday makarnası", "kepekli makarna",
         "tam buğdaylı makarna"],
        ["whole wheat pasta", "wholemeal pasta"], q=DRY)
concept("grain.pasta_whole_wheat_cooked", "Tam buğday makarna (pişmiş)",
        "Whole wheat pasta (cooked)", "cooked whole wheat pasta",
        ["pişmiş tam buğday makarna", "haşlanmış tam buğday makarna"],
        ["cooked whole wheat pasta"], q=COOKED)
concept("grain.vermicelli", "Şehriye", "Vermicelli", "vermicelli",
        ["şehriye", "tel şehriye", "arpa şehriye"], ["vermicelli", "orzo"], match="similar")
concept("grain.egg_noodles", "Yumurtalı erişte benzeri (egg noodles)", "Egg noodles",
        "egg noodles", ["noodle", "yumurtalı noodle"], ["egg noodles", "noodles"], match="similar")
concept("grain.couscous", "Kuskus", "Couscous", "couscous", ["kuskus"], ["couscous"],
        q={"state": "unspecified"}, refine=["grain.couscous_dry", "grain.couscous_cooked"])
concept("grain.couscous_dry", "Kuskus (çiğ)", "Couscous (dry)", "couscous dry",
        ["çiğ kuskus", "kuru kuskus"], ["dry couscous", "uncooked couscous"], q=DRY)
concept("grain.couscous_cooked", "Kuskus (pişmiş)", "Couscous (cooked)",
        "cooked couscous", ["pişmiş kuskus", "haşlanmış kuskus"], ["cooked couscous"],
        q=COOKED)
concept("grain.quinoa", "Kinoa", "Quinoa", "quinoa", ["kinoa", "kinova"], ["quinoa"],
        q={"state": "unspecified"}, refine=["grain.quinoa_dry", "grain.quinoa_cooked"])
concept("grain.quinoa_dry", "Kinoa (çiğ)", "Quinoa (uncooked)", "quinoa uncooked",
        ["çiğ kinoa", "kuru kinoa"], ["uncooked quinoa", "dry quinoa"], q=DRY)
concept("grain.quinoa_cooked", "Kinoa (pişmiş)", "Quinoa (cooked)", "cooked quinoa",
        ["pişmiş kinoa", "haşlanmış kinoa"], ["cooked quinoa"], q=COOKED)
concept("grain.buckwheat", "Karabuğday", "Buckwheat", "buckwheat",
        ["karabuğday", "kara buğday", "greçka"], ["buckwheat", "buckwheat groats"])
concept("grain.barley", "Arpa", "Barley", "pearl barley", ["arpa", "arpa tanesi"],
        ["barley", "pearl barley"])
concept("grain.wheat_flour", "Buğday unu", "Wheat flour", "all purpose flour",
        ["un", "buğday unu", "beyaz un"], ["flour", "wheat flour", "all purpose flour"])
concept("grain.whole_wheat_flour", "Tam buğday unu", "Whole wheat flour",
        "whole wheat flour", ["tam buğday unu", "kepekli un"], ["whole wheat flour",
                                                               "wholemeal flour"])
concept("grain.cornmeal", "Mısır unu", "Cornmeal", "cornmeal", ["mısır unu"],
        ["cornmeal", "corn flour"])
concept("grain.oat_flour", "Yulaf unu", "Oat flour", "oat flour", ["yulaf unu"], ["oat flour"])
concept("grain.semolina", "İrmik", "Semolina", "semolina", ["irmik"], ["semolina"])
concept("grain.wheat_berries", "Buğday (aşurelik)", "Wheat berries", "wheat berries",
        ["aşurelik buğday", "dövme buğday", "buğday tanesi"], ["wheat berries"])

# ------------------------------------------------------------------ bread
concept("bread.white", "Beyaz ekmek", "White bread", "white bread",
        ["ekmek", "beyaz ekmek", "somun ekmek", "francala", "normal ekmek", "fırın ekmeği"],
        ["white bread", "bread"],
        refine=["bread.whole_wheat", "bread.rye", "bread.multigrain", "bread.sourdough"])
concept("bread.whole_wheat", "Tam buğday ekmeği", "Whole wheat bread",
        "whole wheat bread",
        ["tam buğday ekmeği", "tam buğday ekmek", "tam buğdaylı ekmek", "tambuğday ekmeği",
         "tam buğday ekmeyi", "tam buğday ekemği"],
        ["whole wheat bread", "wholemeal bread"])
concept("bread.bran", "Kepekli ekmek", "Bran bread", "wheat bran bread",
        ["kepekli ekmek", "kepek ekmeği"], ["bran bread"], match="similar")
concept("bread.rye", "Çavdar ekmeği", "Rye bread", "rye bread",
        ["çavdar ekmeği", "çavdar ekmek", "çavdarlı ekmek"], ["rye bread"])
concept("bread.multigrain", "Tahıllı ekmek", "Multigrain bread", "multigrain bread",
        ["tahıllı ekmek", "çok tahıllı ekmek", "karışık tahıllı ekmek"],
        ["multigrain bread", "seeded bread"])
concept("bread.sourdough", "Ekşi mayalı ekmek", "Sourdough bread", "sourdough bread",
        ["ekşi mayalı ekmek", "ekşi maya ekmek", "ekşi maya ekmeği"], ["sourdough",
                                                                      "sourdough bread"])
concept("bread.sandwich", "Tost ekmeği", "Sandwich bread (sliced)", "sandwich bread",
        ["tost ekmeği", "dilimli ekmek", "tost ekmek"], ["sandwich bread", "sliced bread",
                                                       "toast bread"])
concept("bread.pita", "Pita ekmeği", "Pita bread", "pita bread",
        ["pita", "pita ekmeği"], ["pita", "pita bread"])
concept("bread.lavash", "Lavaş", "Lavash", "lavash bread", ["lavaş", "lavas ekmeği",
                                                             "dürüm lavaşı"],
        ["lavash", "lavash bread"])
concept("bread.tortilla", "Tortilla", "Flour tortilla", "flour tortilla",
        ["tortilla", "tortilla ekmeği", "wrap ekmeği"], ["tortilla", "flour tortilla", "wrap"])
concept("bread.tortilla_whole_wheat", "Tam buğday tortilla", "Whole wheat tortilla",
        "whole wheat tortilla", ["tam buğday tortilla", "tam buğday lavaş"],
        ["whole wheat tortilla", "whole wheat wrap"])
concept("bread.bagel", "Bagel", "Bagel", "bagel", ["bagel", "sade bagel"], ["bagel", "plain bagel"])
concept("bread.sesame_bagel", "Susamlı bagel", "Sesame bagel", "sesame bagel",
        ["susamlı bagel"], ["sesame bagel"])
concept("bread.baguette", "Baget ekmek", "Baguette", "baguette",
        ["baget ekmek", "fransız ekmeği"], ["baguette", "french bread"])
concept("bread.rusk", "Galeta", "Rusk", "rusk", ["galeta", "peksimet"], ["rusk", "rusks"],
        match="similar")
concept("bread.breadcrumbs", "Galeta unu", "Breadcrumbs", "breadcrumbs",
        ["galeta unu", "ekmek kırıntısı"], ["breadcrumbs", "bread crumbs"])
concept("bread.rice_cake", "Pirinç patlağı", "Rice cake", "rice cakes",
        ["pirinç patlağı", "pirinç patlakları", "pirinç keki"], ["rice cake", "rice cakes",
                                                           "puffed rice cake"])
concept("bread.corn_cake", "Mısır patlağı", "Corn cake", "corn cakes",
        ["mısır patlağı"], ["corn cake", "corn cakes"])
concept("bread.crackers", "Kraker", "Crackers", "crackers", ["kraker", "tuzlu kraker"],
        ["cracker", "crackers"])
concept("bread.croissant", "Kruvasan", "Croissant", "croissant",
        ["kruvasan", "kruasan", "croissant"], ["croissant"])
concept("bread.hamburger_bun", "Hamburger ekmeği", "Hamburger bun", "hamburger bun",
        ["hamburger ekmeği", "burger ekmeği"], ["hamburger bun", "burger bun"])

# ---------------------------------------------------------------- cereals
concept("cereal.corn_flakes", "Mısır gevreği", "Corn flakes", "corn flakes",
        ["mısır gevreği", "mısır gevregi", "korn fleks"], ["corn flakes", "cornflakes"])
concept("cereal.granola", "Granola", "Granola", "granola", ["granola", "granola gevreği"],
        ["granola"])
concept("cereal.muesli", "Müsli", "Muesli", "muesli", ["müsli", "musli"], ["muesli"])
concept("cereal.bran_flakes", "Kepek gevreği", "Bran flakes", "bran flakes",
        ["kepek gevreği", "kepekli gevrek"], ["bran flakes"])
concept("cereal.puffed_rice", "Pirinç gevreği", "Puffed rice cereal", "puffed rice cereal",
        ["pirinç gevreği"], ["puffed rice", "rice krispies cereal", "puffed rice cereal"])

# ---------------------------------------------------------------- legumes
concept("legume.lentils", "Mercimek", "Lentils", "lentils",
        ["mercimek", "mercimekler"], ["lentils", "lentil"], q={"state": "unspecified"},
        refine=["legume.lentils_red", "legume.lentils_green", "legume.lentils_dry",
                "legume.lentils_cooked"])
concept("legume.lentils_red", "Kırmızı mercimek", "Red lentils", "red lentils",
        ["kırmızı mercimek", "kırmızı mercimekler"], ["red lentils"],
        q={"state": "unspecified"},
        refine=["legume.lentils_dry", "legume.lentils_cooked"])
concept("legume.lentils_green", "Yeşil mercimek", "Green lentils", "green lentils",
        ["yeşil mercimek", "iri mercimek"], ["green lentils", "brown lentils"],
        q={"state": "unspecified"})
concept("legume.lentils_dry", "Mercimek (kuru, çiğ)", "Lentils (dry)", "lentils raw",
        ["çiğ mercimek", "kuru mercimek"], ["dry lentils", "raw lentils"], q=DRY)
concept("legume.lentils_cooked", "Mercimek (haşlanmış)", "Lentils (cooked)",
        "cooked lentils", ["haşlanmış mercimek", "pişmiş mercimek"],
        ["cooked lentils", "boiled lentils"], q=COOKED)
concept("legume.chickpeas", "Nohut", "Chickpeas", "chickpeas", ["nohut", "nohutlar"],
        ["chickpeas", "chickpea", "garbanzo beans"], q={"state": "unspecified"},
        refine=["legume.chickpeas_dry", "legume.chickpeas_cooked",
                "legume.chickpeas_canned"])
concept("legume.chickpeas_dry", "Nohut (kuru, çiğ)", "Chickpeas (dry)", "dry chickpeas",
        ["kuru nohut", "çiğ nohut"], ["dry chickpeas", "raw chickpeas"], q=DRY)
concept("legume.chickpeas_cooked", "Nohut (haşlanmış)", "Chickpeas (cooked)",
        "cooked chickpeas", ["haşlanmış nohut", "pişmiş nohut", "haşlama nohut"],
        ["cooked chickpeas", "boiled chickpeas"], q=COOKED)
concept("legume.chickpeas_canned", "Nohut (konserve)", "Chickpeas (canned)",
        "canned chickpeas", ["konserve nohut"], ["canned chickpeas"], q={"state": "canned"})
concept("legume.roasted_chickpeas", "Kavrulmuş nohut", "Roasted chickpeas",
        "roasted chickpeas", ["kavrulmuş nohut", "fırınlanmış nohut"],
        ["roasted chickpeas"], q={"state": "roasted"})
concept("legume.white_beans_dry", "Kuru fasulye (çiğ tane)", "White beans (dry)",
        "white beans raw", ["çiğ kuru fasulye", "kuru fasulye tanesi", "çiğ beyaz fasulye"],
        ["dry white beans", "raw white beans"], q=DRY)
concept("legume.white_beans", "Beyaz fasulye", "White beans", "white beans",
        ["beyaz fasulye", "beyaz fasulye tanesi"], ["white beans", "navy beans",
                                                    "cannellini beans"],
        q={"state": "unspecified"},
        refine=["legume.white_beans_dry", "legume.white_beans_cooked"])
concept("legume.white_beans_cooked", "Kuru fasulye (haşlanmış tane)",
        "White beans (cooked)", "cooked white beans",
        ["haşlanmış kuru fasulye", "haşlanmış beyaz fasulye"],
        ["cooked white beans", "cooked navy beans"], q=COOKED)
concept("legume.kidney_beans", "Kırmızı barbunya / kidney fasulye", "Kidney beans",
        "kidney beans", ["kidney fasulye", "kırmızı fasulye"], ["kidney beans",
                                                              "red kidney beans"])
concept("legume.cranberry_beans", "Barbunya", "Cranberry (borlotti) beans",
        "cranberry beans", ["barbunya", "barbunya fasulye"], ["cranberry beans",
                                                             "borlotti beans"])
concept("legume.black_beans", "Siyah fasulye", "Black beans", "black beans",
        ["siyah fasulye", "kara fasulye"], ["black beans"])
concept("legume.green_peas", "Bezelye", "Green peas", "green peas",
        ["bezelye", "taze bezelye", "dondurulmuş bezelye"], ["peas", "green peas"])
concept("legume.fava_beans", "Bakla", "Fava beans", "fava beans",
        ["bakla", "kuru bakla", "taze bakla"], ["fava beans", "broad beans"])
concept("legume.black_eyed_peas", "Börülce", "Black-eyed peas", "black eyed peas",
        ["börülce", "kuru börülce"], ["black eyed peas", "black-eyed peas"])
concept("legume.soybeans", "Soya fasulyesi", "Soybeans", "soybeans",
        ["soya fasulyesi", "soya taneleri"], ["soybeans", "soybean", "edamame"])
concept("legume.tofu", "Tofu", "Tofu", "tofu", ["tofu", "soya peyniri"], ["tofu", "firm tofu"])
concept("legume.hummus", "Humus", "Hummus", "hummus", ["humus"], ["hummus", "houmous"])
concept("legume.falafel", "Falafel", "Falafel", "falafel", ["falafel", "felafel"], ["falafel"])
concept("legume.peanuts", "Yer fıstığı", "Peanuts", "peanuts",
        ["yer fıstığı", "yerfıstığı", "yer fıstıkları", "kavrulmuş yer fıstığı"],
        ["peanuts", "peanut", "roasted peanuts"])

# ----------------------------------------------------------------- fruits
for cid, tr, en, term, tra, ena in [
    ("fruit.apple", "Elma", "Apple", "apple", ["elma", "yeşil elma", "kırmızı elma", "elmalar"],
     ["apple", "green apple", "red apple"]),
    ("fruit.pear", "Armut", "Pear", "pear", ["armut"], ["pear"]),
    ("fruit.banana", "Muz", "Banana", "banana", ["muz", "muzlar"], ["banana"]),
    ("fruit.orange", "Portakal", "Orange", "orange", ["portakal"], ["orange"]),
    ("fruit.mandarin", "Mandalina", "Mandarin orange", "mandarin orange",
     ["mandalina", "mandalin"], ["mandarin", "tangerine", "clementine"]),
    ("fruit.grapefruit", "Greyfurt", "Grapefruit", "grapefruit", ["greyfurt", "altıntop"],
     ["grapefruit"]),
    ("fruit.lemon", "Limon", "Lemon", "lemon", ["limon"], ["lemon"]),
    ("fruit.grapes", "Üzüm", "Grapes", "grapes", ["üzüm", "yeşil üzüm", "siyah üzüm"],
     ["grapes", "grape"]),
    ("fruit.strawberries", "Çilek", "Strawberries", "strawberries", ["çilek", "çilekler"],
     ["strawberry", "strawberries"]),
    ("fruit.sweet_cherries", "Kiraz", "Sweet cherries", "sweet cherries", ["kiraz"],
     ["cherries", "sweet cherries", "cherry"]),
    ("fruit.sour_cherries", "Vişne", "Sour cherries", "sour cherries", ["vişne"],
     ["sour cherries", "tart cherries"]),
    ("fruit.watermelon", "Karpuz", "Watermelon", "watermelon", ["karpuz"], ["watermelon"]),
    ("fruit.peach", "Şeftali", "Peach", "peach", ["şeftali"], ["peach"]),
    ("fruit.nectarine", "Nektarin", "Nectarine", "nectarine", ["nektarin"], ["nectarine"]),
    ("fruit.apricot", "Kayısı", "Apricot", "apricot", ["kayısı", "taze kayısı"], ["apricot"]),
    ("fruit.plum", "Erik", "Plum", "plum", ["erik", "can erik", "mürdüm eriği"], ["plum"]),
    ("fruit.fig", "İncir", "Fig", "fig", ["incir", "taze incir"], ["fig", "fresh fig"]),
    ("fruit.pomegranate", "Nar", "Pomegranate", "pomegranate", ["nar", "nar taneleri"],
     ["pomegranate", "pomegranate seeds"]),
    ("fruit.pineapple", "Ananas", "Pineapple", "pineapple", ["ananas"], ["pineapple"]),
    ("fruit.kiwi", "Kivi", "Kiwi", "kiwi", ["kivi"], ["kiwi", "kiwifruit"]),
    ("fruit.avocado", "Avokado", "Avocado", "avocado", ["avokado", "avakado"], ["avocado"]),
    ("fruit.mango", "Mango", "Mango", "mango", ["mango"], ["mango"]),
    ("fruit.blueberries", "Yaban mersini", "Blueberries", "blueberries",
     ["yaban mersini", "yabanmersini", "blueberry"], ["blueberries", "blueberry"]),
    ("fruit.raspberries", "Ahududu", "Raspberries", "raspberries",
     ["ahududu", "frambuaz"], ["raspberries", "raspberry"]),
    ("fruit.blackberries", "Böğürtlen", "Blackberries", "blackberries", ["böğürtlen"],
     ["blackberries", "blackberry"]),
    ("fruit.mulberries", "Dut", "Mulberries", "mulberries", ["dut", "taze dut"],
     ["mulberries", "mulberry"]),
    ("fruit.quince", "Ayva", "Quince", "quince", ["ayva"], ["quince"]),
    ("fruit.persimmon", "Trabzon hurması", "Persimmon", "persimmon",
     ["trabzon hurması", "cennet hurması"], ["persimmon"]),
    ("fruit.cantaloupe", "Kavun", "Melon", "cantaloupe", ["kavun"], ["melon", "cantaloupe"]),
    ("fruit.coconut", "Hindistan cevizi", "Coconut", "coconut meat",
     ["hindistan cevizi", "hindistancevizi"], ["coconut", "coconut meat"]),
    ("fruit.papaya", "Papaya", "Papaya", "papaya", ["papaya"], ["papaya"]),
    ("fruit.cranberries_dried", "Kuru kızılcık", "Dried cranberries", "dried cranberries",
     ["kuru kızılcık", "kızılcık kurusu"], ["dried cranberries", "craisins"]),
]:
    concept(cid, tr, en, term, tra, ena, match="similar" if cid == "fruit.cantaloupe" else "exact")
concept("fruit.dates", "Hurma", "Dates", "dates", ["hurma", "medjool hurma", "hurmalar"],
        ["dates", "medjool dates", "date fruit"], q={"state": "dried"})
concept("fruit.dried_apricots", "Kuru kayısı", "Dried apricots", "dried apricots",
        ["kuru kayısı", "kayısı kurusu", "gün kurusu"], ["dried apricots"], q={"state": "dried"})
concept("fruit.raisins", "Kuru üzüm", "Raisins", "raisins",
        ["kuru üzüm", "üzüm kurusu", "siyah kuru üzüm"], ["raisins", "sultanas"],
        q={"state": "dried"})
concept("fruit.dried_figs", "Kuru incir", "Dried figs", "dried figs",
        ["kuru incir", "incir kurusu"], ["dried figs", "dried fig"], q={"state": "dried"})
concept("fruit.prunes", "Kuru erik", "Prunes", "prunes", ["kuru erik", "erik kurusu"],
        ["prunes", "dried plums"], q={"state": "dried"})
concept("fruit.orange_juice", "Portakal suyu", "Orange juice", "orange juice",
        ["portakal suyu", "taze portakal suyu", "sıkma portakal suyu"], ["orange juice"])
concept("fruit.apple_juice", "Elma suyu", "Apple juice", "apple juice", ["elma suyu"],
        ["apple juice"])

# ------------------------------------------------------------- vegetables
for cid, tr, en, term, tra, ena in [
    ("veg.tomato", "Domates", "Tomato", "tomato", ["domates", "domatesler", "çeri domates"],
     ["tomato", "tomatoes", "cherry tomatoes"]),
    ("veg.cucumber", "Salatalık", "Cucumber", "cucumber", ["salatalık", "hıyar", "salatalik"],
     ["cucumber"]),
    ("veg.carrot", "Havuç", "Carrot", "carrot", ["havuç", "havuçlar"], ["carrot", "carrots"]),
    ("veg.onion", "Soğan", "Onion", "onion", ["soğan", "kuru soğan", "kırmızı soğan"],
     ["onion", "red onion"]),
    ("veg.spring_onion", "Taze soğan", "Spring onion", "green onions",
     ["taze soğan", "yeşil soğan"], ["spring onion", "green onion", "scallion"]),
    ("veg.garlic", "Sarımsak", "Garlic", "garlic", ["sarımsak", "sarmısak"], ["garlic"]),
    ("veg.spinach", "Ispanak", "Spinach", "spinach", ["ıspanak", "taze ıspanak"], ["spinach"]),
    ("veg.lettuce", "Marul", "Lettuce", "lettuce", ["marul", "kıvırcık", "göbek marul"],
     ["lettuce", "romaine", "iceberg lettuce"]),
    ("veg.arugula", "Roka", "Arugula", "arugula", ["roka"], ["arugula", "rocket"]),
    ("veg.parsley", "Maydanoz", "Parsley", "parsley", ["maydanoz"], ["parsley"]),
    ("veg.dill", "Dereotu", "Dill", "dill", ["dereotu", "dere otu"], ["dill"]),
    ("veg.mint", "Nane", "Mint", "mint", ["nane", "taze nane"], ["mint", "fresh mint"]),
    ("veg.broccoli", "Brokoli", "Broccoli", "broccoli", ["brokoli"], ["broccoli"]),
    ("veg.cauliflower", "Karnabahar", "Cauliflower", "cauliflower", ["karnabahar"],
     ["cauliflower"]),
    ("veg.cabbage", "Lahana", "Cabbage", "cabbage", ["lahana", "beyaz lahana"], ["cabbage"]),
    ("veg.red_cabbage", "Kırmızı lahana", "Red cabbage", "red cabbage",
     ["kırmızı lahana", "mor lahana"], ["red cabbage", "purple cabbage"]),
    ("veg.brussels_sprouts", "Brüksel lahanası", "Brussels sprouts", "brussels sprouts",
     ["brüksel lahanası", "brüksel lahana"], ["brussels sprouts"]),
    ("veg.eggplant", "Patlıcan", "Eggplant", "eggplant", ["patlıcan", "patlican"],
     ["eggplant", "aubergine"]),
    ("veg.zucchini", "Kabak (sakız kabağı)", "Zucchini", "zucchini",
     ["sakız kabağı", "yeşil kabak", "taze kabak"], ["zucchini", "courgette"]),
    ("veg.pumpkin", "Bal kabağı", "Pumpkin", "pumpkin", ["bal kabağı", "balkabağı"],
     ["pumpkin", "butternut squash"]),
    ("veg.green_bell_pepper", "Dolmalık biber", "Green bell pepper", "green bell pepper",
     ["dolmalık biber", "yeşil dolmalık biber"], ["green bell pepper", "bell pepper"]),
    ("veg.red_bell_pepper", "Kırmızı biber (tatlı)", "Red bell pepper", "red bell pepper",
     ["kırmızı dolmalık biber", "kırmızı tatlı biber"], ["red bell pepper"]),
    ("veg.mushrooms", "Mantar", "Mushrooms", "mushrooms",
     ["mantar", "kültür mantarı", "mantarlar"], ["mushroom", "mushrooms", "white mushrooms"]),
    ("veg.sweet_corn", "Mısır", "Sweet corn", "sweet corn",
     ["mısır", "haşlanmış mısır", "konserve mısır", "tatlı mısır", "koçan mısır"],
     ["corn", "sweet corn", "corn on the cob"]),
    ("veg.artichoke", "Enginar", "Artichoke", "artichoke", ["enginar"], ["artichoke"]),
    ("veg.celeriac", "Kereviz (kök)", "Celeriac", "celeriac", ["kereviz", "kök kereviz"],
     ["celeriac", "celery root"]),
    ("veg.celery", "Sap kereviz", "Celery", "celery", ["sap kereviz", "kereviz sapı"],
     ["celery", "celery stalk"]),
    ("veg.leek", "Pırasa", "Leek", "leeks", ["pırasa"], ["leek", "leeks"]),
    ("veg.radish", "Turp", "Radish", "radish", ["turp", "kırmızı turp"], ["radish", "radishes"]),
    ("veg.beet", "Pancar", "Beet", "beets", ["pancar", "kırmızı pancar"],
     ["beet", "beetroot", "beets"]),
    ("veg.okra", "Bamya", "Okra", "okra", ["bamya"], ["okra"]),
    ("veg.purslane", "Semizotu", "Purslane", "purslane", ["semizotu", "semiz otu"],
     ["purslane"]),
    ("veg.green_beans", "Taze fasulye", "Green beans", "green beans",
     ["taze fasulye", "yeşil fasulye", "çalı fasulye"], ["green beans", "string beans"]),
    ("veg.asparagus", "Kuşkonmaz", "Asparagus", "asparagus", ["kuşkonmaz"], ["asparagus"]),
    ("veg.kale", "Kara lahana", "Kale", "kale", ["kara lahana", "karalahana"], ["kale"]),
    ("veg.black_olives", "Siyah zeytin", "Black olives", "black olives",
     ["siyah zeytin", "kara zeytin"], ["black olives", "black olive"]),
    ("veg.green_olives", "Yeşil zeytin", "Green olives", "green olives",
     ["yeşil zeytin"], ["green olives", "green olive"]),
    ("veg.mixed_vegetables", "Karışık sebze", "Mixed vegetables", "mixed vegetables",
     ["karışık sebze", "dondurulmuş karışık sebze", "garnitür"], ["mixed vegetables"]),
    ("veg.tomato_paste", "Domates salçası", "Tomato paste", "tomato paste",
     ["domates salçası", "ev yapımı domates salçası"], ["tomato paste"]),
    ("veg.pickles", "Salatalık turşusu", "Pickles (cucumber)", "pickles",
     ["salatalık turşusu", "kornişon turşusu"], ["pickles", "dill pickles", "gherkins"]),
    ("veg.grape_leaves", "Asma yaprağı", "Grape leaves", "grape leaves",
     ["asma yaprağı", "salamura yaprak"], ["grape leaves", "vine leaves"]),
    ("veg.chili_pepper", "Acı biber", "Chili pepper", "chili pepper",
     ["acı biber", "acı sivri biber", "jalapeno"], ["chili pepper", "hot pepper",
                                                    "jalapeno pepper"]),
]:
    concept(cid, tr, en, term, tra, ena)
concept("veg.green_pepper", "Sivri / çarliston biber", "Green pepper (mild, long)",
        "green pepper", ["sivri biber", "çarliston biber", "yeşil biber", "köy biberi"],
        ["green pepper", "long green pepper"], match="similar")
concept("veg.potato", "Patates", "Potato", "potato", ["patates", "patatesler"],
        ["potato", "potatoes", "white potato"], q={"state": "unspecified"},
        refine=["veg.potato_boiled", "veg.potato_baked", "veg.french_fries",
                "veg.mashed_potatoes"])
concept("veg.potato_boiled", "Haşlanmış patates", "Boiled potato", "boiled potato",
        ["haşlanmış patates", "haşlama patates"], ["boiled potato", "boiled potatoes"],
        q={"state": "boiled"})
concept("veg.potato_baked", "Fırında patates", "Baked potato", "baked potato",
        ["fırında patates", "fırın patates", "közde patates"], ["baked potato",
                                                               "roasted potatoes"],
        q={"state": "baked"})
concept("veg.french_fries", "Patates kızartması", "French fries", "french fries",
        ["patates kızartması", "kızarmış patates", "parmak patates", "patates kızartma"],
        ["french fries", "fries"], q={"state": "fried"})
concept("veg.mashed_potatoes", "Patates püresi", "Mashed potatoes", "mashed potatoes",
        ["patates püresi", "patates püre"], ["mashed potatoes", "mashed potato"], q=COOKED)
concept("veg.sweet_potato", "Tatlı patates", "Sweet potato", "sweet potato",
        ["tatlı patates", "batat"], ["sweet potato", "sweet potatoes", "yam"])

# ------------------------------------------------------- nuts and seeds
for cid, tr, en, term, tra, ena in [
    ("nut.almonds", "Badem", "Almonds", "almonds", ["badem", "çiğ badem", "bademler"],
     ["almonds", "almond", "raw almonds"]),
    ("nut.walnuts", "Ceviz", "Walnuts", "walnuts", ["ceviz", "ceviz içi"], ["walnuts", "walnut"]),
    ("nut.hazelnuts", "Fındık", "Hazelnuts", "hazelnuts", ["fındık", "fındık içi",
                                                         "kavrulmuş fındık"],
     ["hazelnuts", "hazelnut", "filberts"]),
    ("nut.cashews", "Kaju", "Cashews", "cashews", ["kaju", "kaju fıstığı"], ["cashews", "cashew"]),
    ("nut.pistachios", "Antep fıstığı", "Pistachios", "pistachios",
     ["antep fıstığı", "antepfıstığı", "şam fıstığı"], ["pistachios", "pistachio"]),
    ("nut.pine_nuts", "Çam fıstığı", "Pine nuts", "pine nuts", ["çam fıstığı", "dolmalık fıstık"],
     ["pine nuts", "pine nut"]),
    ("nut.pumpkin_seeds", "Kabak çekirdeği", "Pumpkin seeds", "pumpkin seeds",
     ["kabak çekirdeği", "kabak çekirdek içi"], ["pumpkin seeds", "pepitas"]),
    ("nut.sunflower_seeds", "Ay çekirdeği", "Sunflower seeds", "sunflower seeds",
     ["ay çekirdeği", "ayçekirdeği", "ay çekirdek içi"], ["sunflower seeds"]),
    ("nut.chia_seeds", "Chia tohumu", "Chia seeds", "chia seeds",
     ["chia tohumu", "chia", "çia tohumu"], ["chia seeds", "chia seed"]),
    ("nut.flaxseed", "Keten tohumu", "Flaxseed", "flaxseed", ["keten tohumu", "keten tohum"],
     ["flaxseed", "flax seeds", "linseed"]),
    ("nut.sesame_seeds", "Susam", "Sesame seeds", "sesame seeds", ["susam", "susam tohumu"],
     ["sesame seeds", "sesame"]),
    ("nut.mixed_nuts", "Karışık kuruyemiş", "Mixed nuts", "mixed nuts",
     ["karışık kuruyemiş", "kuruyemiş", "karışık çerez"], ["mixed nuts", "trail mix nuts"]),
    ("nut.brazil_nuts", "Brezilya cevizi", "Brazil nuts", "brazil nuts",
     ["brezilya cevizi"], ["brazil nuts"]),
    ("nut.macadamia", "Makadamya", "Macadamia nuts", "macadamia nuts",
     ["makadamya", "makademya fındığı"], ["macadamia", "macadamia nuts"]),
    ("nut.pecans", "Pekan cevizi", "Pecans", "pecans", ["pekan cevizi", "pikan cevizi"],
     ["pecans", "pecan"]),
]:
    concept(cid, tr, en, term, tra, ena)

# -------------------------------------------- oils, spreads, sweeteners
for cid, tr, en, term, tra, ena in [
    ("oil.olive_oil", "Zeytinyağı", "Olive oil", "olive oil",
     ["zeytinyağı", "zeytin yağı", "sızma zeytinyağı", "naturel sızma zeytinyağı"],
     ["olive oil", "extra virgin olive oil"]),
    ("oil.sunflower_oil", "Ayçiçek yağı", "Sunflower oil", "sunflower oil",
     ["ayçiçek yağı", "ayçiçeği yağı", "ay çiçek yağı", "sıvı yağ"],
     ["sunflower oil", "vegetable oil"]),
    ("oil.corn_oil", "Mısırözü yağı", "Corn oil", "corn oil",
     ["mısırözü yağı", "mısır özü yağı", "mısır yağı"], ["corn oil"]),
    ("oil.canola_oil", "Kanola yağı", "Canola oil", "canola oil", ["kanola yağı"],
     ["canola oil", "rapeseed oil"]),
    ("oil.coconut_oil", "Hindistan cevizi yağı", "Coconut oil", "coconut oil",
     ["hindistan cevizi yağı", "hindistancevizi yağı"], ["coconut oil"]),
    ("oil.margarine", "Margarin", "Margarine", "margarine", ["margarin", "kalıp margarin"],
     ["margarine"]),
    ("spread.peanut_butter", "Fıstık ezmesi", "Peanut butter", "peanut butter",
     ["fıstık ezmesi", "yer fıstığı ezmesi", "fistik ezmesi", "fıstık ezme",
      "şekersiz fıstık ezmesi", "fıstık ezmeleri"],
     ["peanut butter", "natural peanut butter"]),
    ("spread.almond_butter", "Badem ezmesi", "Almond butter", "almond butter",
     ["badem ezmesi", "badem ezme"], ["almond butter"]),
    ("spread.hazelnut_butter", "Fındık ezmesi (sade)", "Hazelnut butter", "hazelnut butter",
     ["fındık ezmesi", "sade fındık ezmesi", "fındık ezme"], ["hazelnut butter"]),
    ("spread.chocolate_hazelnut", "Kakaolu fındık kreması", "Chocolate hazelnut spread",
     "chocolate hazelnut spread", ["kakaolu fındık kreması", "çikolatalı fındık kreması",
                                    "kakaolu krema"],
     ["chocolate hazelnut spread", "hazelnut spread"]),
    ("spread.tahini", "Tahin", "Tahini", "tahini", ["tahin", "susam ezmesi"],
     ["tahini", "sesame paste"]),
    ("spread.honey", "Bal", "Honey", "honey", ["bal", "süzme bal", "çiçek balı", "petek bal"],
     ["honey"]),
    ("spread.jam", "Reçel", "Jam", "jam", ["reçel", "çilek reçeli", "kayısı reçeli", "marmelat"],
     ["jam", "jelly", "fruit preserves", "marmalade"]),
    ("spread.halva", "Tahin helvası", "Halva", "halvah",
     ["tahin helvası", "tahinli helva", "sade helva"], ["halva", "halvah"]),
    ("spread.molasses", "Pekmez benzeri (molasses)", "Molasses", "molasses",
     ["şeker pancarı pekmezi"], ["molasses", "grape molasses"]),
    ("condiment.mayonnaise", "Mayonez", "Mayonnaise", "mayonnaise", ["mayonez", "mayonnaise"],
     ["mayonnaise", "mayo"]),
    ("condiment.ketchup", "Ketçap", "Ketchup", "ketchup", ["ketçap", "keçap"], ["ketchup",
                                                                             "catsup"]),
    ("condiment.mustard", "Hardal", "Mustard", "mustard", ["hardal"], ["mustard"]),
    ("condiment.soy_sauce", "Soya sosu", "Soy sauce", "soy sauce", ["soya sosu", "soy sos"],
     ["soy sauce"]),
    ("condiment.pesto", "Pesto sos", "Pesto", "pesto", ["pesto", "pesto sos"], ["pesto"]),
    ("sweet.sugar", "Toz şeker", "Sugar", "white sugar", ["şeker", "toz şeker", "beyaz şeker",
                                                         "küp şeker"],
     ["sugar", "white sugar", "granulated sugar"]),
    ("sweet.brown_sugar", "Esmer şeker", "Brown sugar", "brown sugar", ["esmer şeker"],
     ["brown sugar"]),
    ("sweet.maple_syrup", "Akçaağaç şurubu", "Maple syrup", "maple syrup",
     ["akçaağaç şurubu", "akçaağaç pekmezi"], ["maple syrup"]),
    ("sweet.dark_chocolate", "Bitter çikolata", "Dark chocolate", "dark chocolate",
     ["bitter çikolata", "bitter", "kakao oranı yüksek çikolata", "siyah çikolata"],
     ["dark chocolate"]),
    ("sweet.milk_chocolate", "Sütlü çikolata", "Milk chocolate", "milk chocolate",
     ["sütlü çikolata"], ["milk chocolate"]),
    ("sweet.cocoa_powder", "Kakao", "Cocoa powder", "unsweetened cocoa powder",
     ["kakao", "kakao tozu", "şekersiz kakao"], ["cocoa", "cocoa powder"]),
    ("sweet.baklava", "Baklava", "Baklava", "baklava", ["baklava", "fıstıklı baklava",
                                                      "cevizli baklava"], ["baklava"]),
    ("sweet.turkish_delight", "Lokum", "Turkish delight", "turkish delight",
     ["lokum", "sade lokum", "güllü lokum"], ["turkish delight"]),
    ("sweet.cookies", "Kurabiye", "Cookies", "cookies", ["kurabiye", "kurabiyeler"],
     ["cookie", "cookies"]),
    ("sweet.cake", "Kek", "Cake (plain)", "pound cake", ["kek", "sade kek", "pound kek"],
     ["pound cake", "plain cake"]),
    ("sweet.pancakes", "Pankek", "Pancakes", "pancakes", ["pankek", "pancake", "pankekler"],
     ["pancake", "pancakes"]),
    ("sweet.waffle", "Waffle", "Waffle", "waffle", ["waffle", "vafıl"], ["waffle", "waffles"]),
    ("sweet.popcorn", "Patlamış mısır", "Popcorn", "popcorn",
     ["patlamış mısır", "patlamis misir"], ["popcorn"]),
    ("sweet.potato_chips", "Cips", "Potato chips", "potato chips",
     ["cips", "patates cipsi"], ["potato chips", "crisps"]),
]:
    concept(cid, tr, en, term, tra, ena,
            match="similar" if cid in ("spread.molasses", "sweet.cake",
                                       "spread.halva") else "exact",
            q={"sugar": "sweetened"} if cid in ("spread.jam", "spread.chocolate_hazelnut",
                                                 "sweet.milk_chocolate") else None)

# ------------------------------------------------------- sports nutrition
for cid, tr, en, term, tra, ena in [
    ("sports.whey_protein", "Whey protein tozu", "Whey protein powder",
     "whey protein powder", ["whey protein", "whey", "protein tozu", "protein tozu whey",
                             "vey protein", "way protein"],
     ["whey protein", "whey protein powder", "protein powder"]),
    ("sports.casein_protein", "Kazein protein tozu", "Casein protein powder",
     "casein protein powder", ["kazein", "kazein protein", "casein"],
     ["casein", "casein protein"]),
    ("sports.plant_protein", "Bitkisel protein tozu", "Plant protein powder",
     "plant protein powder", ["bitkisel protein", "vegan protein", "bezelye proteini"],
     ["plant protein", "vegan protein powder", "pea protein"]),
    ("sports.protein_bar", "Protein bar", "Protein bar", "protein bar",
     ["protein bar", "protein barı", "proteinli bar"], ["protein bar", "protein bars"]),
    ("sports.protein_shake", "Hazır protein içeceği", "Protein shake (ready to drink)",
     "protein shake", ["protein içeceği", "protein shake", "hazır protein shake",
                       "protein içecek"],
     ["protein shake", "protein drink"]),
    ("sports.mass_gainer", "Gainer", "Mass gainer", "mass gainer",
     ["gainer", "mass gainer", "kilo aldırıcı toz"], ["mass gainer", "weight gainer"]),
    ("sports.creatine", "Kreatin", "Creatine", "creatine monohydrate",
     ["kreatin", "creatine", "kreatin monohidrat"], ["creatine", "creatine monohydrate"]),
    ("sports.bcaa", "BCAA", "BCAA", "bcaa powder", ["bcaa", "amino asit tozu"],
     ["bcaa", "branched chain amino acids"]),
    ("sports.energy_drink", "Enerji içeceği", "Energy drink", "energy drink",
     ["enerji içeceği", "enerji içecegi"], ["energy drink"]),
    ("sports.sports_drink", "Sporcu içeceği", "Sports drink", "sports drink",
     ["sporcu içeceği", "izotonik içecek", "izotonik"], ["sports drink",
                                                       "electrolyte drink"]),
    ("sports.energy_gel", "Enerji jeli", "Energy gel", "energy gel",
     ["enerji jeli", "karbonhidrat jeli"], ["energy gel"]),
    ("sports.granola_bar", "Granola bar", "Granola bar", "granola bar",
     ["granola bar", "yulaf bar", "yulaflı bar", "tahıl bar"], ["granola bar", "oat bar",
                                                               "cereal bar"]),
    ("sports.protein_pudding", "Protein puding", "Protein pudding", "protein pudding",
     ["protein puding", "proteinli puding"], ["protein pudding"]),
]:
    concept(cid, tr, en, term, tra, ena)

# -------------------------------------------------------------- beverages
for cid, tr, en, term, tra, ena in [
    ("drink.water", "Su", "Water", "water", ["su", "içme suyu"], ["water"]),
    ("drink.sparkling_water", "Maden suyu / soda", "Sparkling mineral water",
     "sparkling mineral water", ["maden suyu", "sade soda", "sade maden suyu"],
     ["sparkling water", "mineral water", "club soda"]),
    ("drink.black_tea", "Çay", "Black tea (brewed)", "brewed black tea",
     ["çay", "siyah çay", "demli çay", "şekersiz çay"], ["tea", "black tea"]),
    ("drink.green_tea", "Yeşil çay", "Green tea", "green tea", ["yeşil çay"], ["green tea"]),
    ("drink.herbal_tea", "Bitki çayı", "Herbal tea", "herbal tea",
     ["bitki çayı", "ıhlamur", "adaçayı"], ["herbal tea"]),
    ("drink.coffee", "Filtre kahve", "Brewed coffee", "brewed coffee",
     ["kahve", "filtre kahve", "sade kahve", "americano"], ["coffee", "black coffee",
                                                           "americano"]),
    ("drink.espresso", "Espresso", "Espresso", "espresso", ["espresso", "ekspresso"],
     ["espresso"]),
    ("drink.latte", "Latte", "Caffe latte", "latte", ["latte", "sütlü kahve"],
     ["latte", "caffe latte"]),
    ("drink.cappuccino", "Kapuçino", "Cappuccino", "cappuccino", ["kapuçino", "cappuccino"],
     ["cappuccino"]),
    ("drink.cola", "Kola", "Cola", "cola", ["kola", "kola içecek"], ["cola", "soda pop"]),
    ("drink.diet_cola", "Şekersiz kola", "Diet cola", "diet cola",
     ["diyet kola", "şekersiz kola", "zero kola", "light kola"], ["diet cola", "zero cola"]),
    ("drink.lemonade", "Limonata", "Lemonade", "lemonade", ["limonata"], ["lemonade"]),
    ("drink.beer", "Bira", "Beer", "beer", ["bira"], ["beer"]),
    ("drink.red_wine", "Kırmızı şarap", "Red wine", "red wine", ["kırmızı şarap"],
     ["red wine"]),
    ("drink.white_wine", "Beyaz şarap", "White wine", "white wine", ["beyaz şarap"],
     ["white wine"]),
    ("drink.almond_milk", "Badem sütü", "Almond milk", "almond milk",
     ["badem sütü", "şekersiz badem sütü"], ["almond milk"]),
    ("drink.oat_milk", "Yulaf sütü", "Oat milk", "oat milk", ["yulaf sütü"], ["oat milk"]),
    ("drink.soy_milk", "Soya sütü", "Soy milk", "soy milk", ["soya sütü"], ["soy milk",
                                                                       "soya milk"]),
]:
    concept(cid, tr, en, term, tra, ena)

# ------------------------------------------------- common prepared foods
for cid, tr, en, term, tra, ena, match in [
    ("prepared.pizza", "Pizza", "Pizza", "pizza", ["pizza", "karışık pizza"], ["pizza"], "exact"),
    ("prepared.margherita_pizza", "Margarita pizza", "Margherita pizza",
     "margherita pizza", ["margarita pizza", "margherita"], ["margherita pizza",
                                                             "cheese pizza"], "exact"),
    ("prepared.hamburger", "Hamburger", "Hamburger", "hamburger",
     ["hamburger", "burger"], ["hamburger", "burger"], "exact"),
    ("prepared.cheeseburger", "Cheeseburger", "Cheeseburger", "cheeseburger",
     ["cheeseburger", "peynirli burger"], ["cheeseburger"], "exact"),
    ("prepared.lentil_soup", "Mercimek çorbası benzeri (lentil soup)", "Lentil soup",
     "lentil soup", ["mercimek çorbası", "kırmızı mercimek çorbası"], ["lentil soup"],
     "similar"),
    ("prepared.tomato_soup", "Domates çorbası", "Tomato soup", "tomato soup",
     ["domates çorbası"], ["tomato soup"], "similar"),
    ("prepared.chicken_soup", "Tavuk çorbası", "Chicken soup", "chicken noodle soup",
     ["tavuk çorbası", "şehriyeli tavuk çorbası", "tavuk suyu çorba"],
     ["chicken soup", "chicken noodle soup"], "similar"),
    ("prepared.tzatziki", "Tzatziki (cacık benzeri)", "Tzatziki", "tzatziki",
     ["tzatziki"], ["tzatziki"], "similar"),
    ("prepared.stuffed_grape_leaves", "Zeytinyağlı yaprak sarma benzeri",
     "Stuffed grape leaves", "stuffed grape leaves",
     ["zeytinyağlı sarma", "yaprak sarma"], ["stuffed grape leaves", "dolmades"], "similar"),
    ("prepared.grilled_cheese", "Peynirli tost benzeri (grilled cheese)",
     "Grilled cheese sandwich", "grilled cheese sandwich",
     ["kaşarlı tost", "peynirli tost"], ["grilled cheese", "grilled cheese sandwich",
                                         "cheese toastie"], "similar"),
    ("prepared.green_salad", "Yeşil salata", "Green salad", "green salad",
     ["yeşil salata", "mevsim salata", "çoban salata"], ["green salad", "garden salad"],
     "similar"),
    ("prepared.tuna_salad", "Ton balıklı salata", "Tuna salad", "tuna salad",
     ["ton balıklı salata", "ton salata"], ["tuna salad"], "similar"),
    ("prepared.chicken_wrap", "Tavuk dürüm benzeri (chicken wrap)", "Chicken wrap",
     "chicken wrap", ["tavuk wrap", "tavuklu wrap"], ["chicken wrap"], "similar"),
    ("prepared.sushi", "Suşi", "Sushi", "sushi", ["suşi", "sushi"], ["sushi"], "exact"),
]:
    concept(cid, tr, en, term, tra, ena, match=match)

# ---------------------------------------------------- polysemous choices
choice("choice.oil", "Yağ", "Oil / fat",
       ["oil.olive_oil", "oil.sunflower_oil", "dairy.butter", "oil.margarine"],
       ["yağ", "yemeklik yağ", "yağlar"])
choice("choice.beans", "Fasulye", "Beans",
       ["veg.green_beans", "legume.white_beans_dry", "legume.white_beans_cooked",
        "legume.kidney_beans", "legume.cranberry_beans"],
       ["fasulye", "fasülye"])
choice("choice.pepper", "Biber", "Pepper",
       ["veg.green_bell_pepper", "veg.red_bell_pepper", "veg.green_pepper",
        "veg.chili_pepper"],
       ["biber", "biberler"])
choice("choice.squash", "Kabak", "Squash",
       ["veg.zucchini", "veg.pumpkin"], ["kabak", "kabaklar"])
choice("choice.pistachio_peanut", "Fıstık", "Peanuts or pistachios",
       ["legume.peanuts", "nut.pistachios", "nut.pine_nuts"], ["fıstık", "fıstıklar"])
choice("choice.liver", "Ciğer", "Liver",
       ["meat.beef_liver", "meat.lamb_liver", "poultry.chicken_liver"], ["ciğer", "ciğerler"])
choice("choice.olives", "Zeytin", "Olives",
       ["veg.black_olives", "veg.green_olives"], ["zeytin", "zeytinler"])
choice("choice.seeds", "Çekirdek", "Seeds",
       ["nut.sunflower_seeds", "nut.pumpkin_seeds"], ["çekirdek", "çerezlik çekirdek"])
choice("choice.chocolate", "Çikolata", "Chocolate",
       ["sweet.dark_chocolate", "sweet.milk_chocolate"], ["çikolata", "çikolatalar"])
choice("choice.fish", "Balık", "Fish",
       ["fish.salmon", "fish.sea_bass", "fish.sea_bream", "fish.anchovy", "fish.mackerel",
        "fish.tuna"],
       ["balık", "balık eti", "balık fileto"])
choice("choice.cheese", "Peynir", "Cheese",
       ["dairy.feta", "dairy.cheddar", "dairy.mozzarella", "dairy.cottage_cheese",
        "dairy.cream_cheese", "dairy.light_cheese"],
       ["peynir", "peynirler"])
choice("choice.juice", "Meyve suyu", "Fruit juice",
       ["fruit.orange_juice", "fruit.apple_juice"], ["meyve suyu", "taze sıkma meyve suyu"])
choice("choice.soup", "Çorba", "Soup",
       ["prepared.lentil_soup", "prepared.tomato_soup", "prepared.chicken_soup"],
       ["çorba", "çorbalar"])
choice("choice.meat", "Et", "Meat",
       ["meat.beef", "meat.lamb", "meat.ground_beef", "poultry.chicken"],
       ["et", "kırmızı et", "etler"])
choice("choice.dried_fruit", "Kuru meyve", "Dried fruit",
       ["fruit.dried_apricots", "fruit.raisins", "fruit.dried_figs", "fruit.prunes",
        "fruit.dates"],
       ["kuru meyve", "kurutulmuş meyve", "meyve kurusu"])

# --------------------------- regional foods: no exact US equivalent claimed
for cid, tr, en, similar, tra in [
    ("regional.simit", "Simit", "Simit (Turkish sesame bread ring)",
     ["bread.sesame_bagel"], ["simit", "susamlı simit", "gevrek"]),
    ("regional.borek", "Börek", "Börek (Turkish filled pastry)", [],
     ["börek", "su böreği", "peynirli börek", "kıymalı börek", "ıspanaklı börek",
      "sigara böreği", "kol böreği", "çiğ börek"]),
    ("regional.pogaca", "Poğaça", "Poğaça (Turkish savoury bun)", [],
     ["poğaça", "peynirli poğaça", "açma", "zeytinli poğaça"]),
    ("regional.labne", "Labne", "Labneh-style cream cheese", ["dairy.cream_cheese"],
     ["labne", "labne peyniri", "light labne"]),
    ("regional.beyaz_peynir", "Beyaz peynir", "Turkish white cheese", ["dairy.feta"],
     ["beyaz peynir", "tam yağlı beyaz peynir", "inek peyniri", "ezine peyniri",
      "tuzsuz beyaz peynir", "yarım yağlı beyaz peynir"]),
    ("regional.kasar", "Kaşar peyniri", "Kaşar cheese",
     ["dairy.mozzarella", "dairy.cheddar"],
     ["kaşar", "kaşar peyniri", "taze kaşar", "eski kaşar", "dilim kaşar",
      "rendelenmiş kaşar"]),
    ("regional.lor", "Lor peyniri", "Lor (Turkish whey cheese)",
     ["dairy.cottage_cheese", "dairy.ricotta"], ["lor", "lor peyniri"]),
    ("regional.tulum", "Tulum peyniri", "Tulum cheese", ["dairy.feta"],
     ["tulum peyniri", "tulum", "erzincan tulum"]),
    ("regional.cecil", "Çeçil / dil peyniri", "Çeçil / dil cheese",
     ["dairy.string_cheese", "dairy.mozzarella"], ["çeçil peyniri", "dil peyniri", "çeçil"]),
    ("regional.kaymak", "Kaymak", "Kaymak (Turkish clotted cream)", ["dairy.clotted_cream"],
     ["kaymak", "manda kaymağı"]),
    ("regional.ayran", "Ayran", "Ayran (salted yogurt drink)", ["dairy.yogurt"],
     ["ayran", "açık ayran"]),
    ("regional.sucuk", "Sucuk", "Sucuk (Turkish spiced sausage)", ["meat.beef_sausage"],
     ["sucuk", "kangal sucuk", "dana sucuk", "fermente sucuk"]),
    ("regional.pastirma", "Pastırma", "Pastırma (Turkish cured beef)", ["meat.pastrami"],
     ["pastırma", "kayseri pastırması"]),
    ("regional.doner", "Döner", "Döner kebab", ["meat.gyro_meat"],
     ["döner", "et döner", "tavuk döner", "döner kebap", "dürüm döner", "iskender"]),
    ("regional.kofte", "Köfte", "Köfte (Turkish meatballs)",
     ["meat.meatballs", "meat.beef_burger_patty"],
     ["köfte", "ızgara köfte", "kasap köfte", "inegöl köfte", "akçaabat köfte",
      "sulu köfte", "köfteler"]),
    ("regional.kebap", "Kebap", "Kebap (Turkish kebab dishes)",
     ["meat.shish_kebab", "meat.chicken_kebab"],
     ["kebap", "adana kebap", "urfa kebap", "beyti", "adana", "urfa"]),
    ("regional.lahmacun", "Lahmacun", "Lahmacun", [], ["lahmacun"]),
    ("regional.pide", "Pide", "Pide (Turkish flatbread or filled pide)", ["bread.pita"],
     ["pide", "ramazan pidesi", "kıymalı pide", "kaşarlı pide", "karadeniz pidesi"]),
    ("regional.bazlama", "Bazlama", "Bazlama (Turkish flatbread)", ["bread.pita"],
     ["bazlama", "köy bazlaması"]),
    ("regional.gozleme", "Gözleme", "Gözleme", [], ["gözleme", "peynirli gözleme",
                                                  "patatesli gözleme"]),
    ("regional.manti", "Mantı", "Mantı (Turkish dumplings)", [], ["mantı", "kayseri mantısı"]),
    ("regional.menemen", "Menemen", "Menemen (Turkish eggs with tomato)", ["egg.scrambled"],
     ["menemen", "soğanlı menemen", "peynirli menemen"]),
    ("regional.cacik", "Cacık", "Cacık (yogurt-cucumber dish)", ["prepared.tzatziki"],
     ["cacık"]),
    ("regional.dolma", "Dolma", "Dolma (stuffed vegetables)", ["prepared.stuffed_grape_leaves"],
     ["dolma", "biber dolması", "etli dolma", "kabak dolması", "etli yaprak sarma", "sarma"]),
    ("regional.kuru_fasulye_dish", "Kuru fasulye yemeği", "Kuru fasulye (bean stew)",
     ["legume.white_beans_cooked"], ["kuru fasulye", "etli kuru fasulye",
                                     "kuru fasulye yemeği"]),
    ("regional.ezogelin", "Ezogelin çorbası", "Ezogelin soup", ["prepared.lentil_soup"],
     ["ezogelin", "ezogelin çorbası"]),
    ("regional.tarhana", "Tarhana", "Tarhana", [], ["tarhana", "tarhana çorbası"]),
    ("regional.pekmez", "Pekmez", "Pekmez (fruit molasses)", ["spread.molasses"],
     ["pekmez", "üzüm pekmezi", "dut pekmezi", "keçiboynuzu pekmezi", "harnup pekmezi"]),
    ("regional.biber_salcasi", "Biber salçası", "Turkish pepper paste", ["veg.tomato_paste"],
     ["biber salçası", "acı biber salçası", "tatlı biber salçası"]),
    ("regional.tursu", "Turşu", "Turşu (Turkish mixed pickles)", ["veg.pickles"],
     ["turşu", "karışık turşu", "lahana turşusu"]),
    ("regional.leblebi", "Leblebi", "Leblebi (roasted chickpeas)", ["legume.roasted_chickpeas"],
     ["leblebi", "sarı leblebi", "beyaz leblebi"]),
    ("regional.tahin_pekmez", "Tahin-pekmez", "Tahini with molasses",
     ["spread.tahini", "spread.molasses"], ["tahin pekmez", "tahinli pekmez"]),
    ("regional.kumpir", "Kumpir", "Kumpir (loaded baked potato)", ["veg.potato_baked"],
     ["kumpir"]),
    ("regional.kokorec", "Kokoreç", "Kokoreç", [], ["kokoreç"]),
    ("regional.salep", "Salep", "Salep (hot milk drink)", [], ["salep"]),
    ("regional.boza", "Boza", "Boza (fermented grain drink)", [], ["boza"]),
    ("regional.salgam", "Şalgam suyu", "Şalgam (fermented carrot drink)", [],
     ["şalgam", "şalgam suyu"]),
    ("regional.turkish_coffee", "Türk kahvesi", "Turkish coffee", ["drink.espresso"],
     ["türk kahvesi", "sade türk kahvesi", "şekerli türk kahvesi", "orta şekerli kahve"]),
    ("regional.eriste", "Erişte", "Erişte (Turkish homemade noodles)",
     ["grain.egg_noodles"], ["erişte", "ev eriştesi"]),
    ("regional.biskuvi", "Bisküvi", "Turkish-style biscuits (bisküvi)",
     ["sweet.cookies", "bread.crackers"], ["bisküvi", "kakaolu bisküvi", "petibör",
                                            "çay bisküvisi", "yulaflı bisküvi"]),
    ("regional.kunefe", "Künefe", "Künefe", [], ["künefe", "kadayıf", "tel kadayıf"]),
    ("regional.asure", "Aşure", "Aşure", [], ["aşure"]),
    ("regional.katmer", "Katmer", "Katmer", [], ["katmer"]),
    ("regional.yufka", "Yufka", "Yufka (thin Turkish flatbread)", ["bread.tortilla"],
     ["yufka", "börek yufkası", "dürüm yufkası"]),
    ("regional.cig_kofte", "Çiğ köfte", "Çiğ köfte (bulgur patties)", [],
     ["çiğ köfte", "çiğköfte", "çiğ köfte dürüm"]),
    ("regional.icli_kofte", "İçli köfte", "İçli köfte (stuffed bulgur shells)", [],
     ["içli köfte"]),
    ("regional.helva", "Helva", "Helva (Turkish halva varieties)", ["spread.halva"],
     ["helva", "irmik helvası", "un helvası"]),
    ("regional.midye_dolma", "Midye dolma", "Midye dolma (stuffed mussels)", ["fish.mussels"],
     ["midye dolma", "midye dolması"]),
    ("regional.hamsi_dish", "Hamsi tava", "Hamsi tava (fried anchovies)", ["fish.anchovy"],
     ["hamsi tava", "hamsi kızartması"]),
    ("regional.zeytinyagli", "Zeytinyağlı sebze yemeği", "Turkish olive-oil vegetable dish",
     [], ["zeytinyağlı", "zeytinyağlı fasulye", "zeytinyağlı enginar", "imam bayıldı",
          "taze fasulye yemeği"]),
    ("regional.karniyarik", "Karnıyarık", "Karnıyarık", ["veg.eggplant"],
     ["karnıyarık", "musakka"]),
]:
    regional(cid, tr, en, similar, tra)

# Turkish brand or chain names. A query containing one of these whole
# tokens, unmatched as a whole, gets the honest brand state with no provider
# call. Only unambiguous tokens are listed (e.g. "eti" is excluded: it is the
# Turkish word for "meat" in "dana eti").
BRAND_TOKENS[:] = sorted({
    "ulker", "pinar", "sutas", "icim", "torku", "dimes", "tukas", "banvit",
    "solen", "tamek", "keskinoglu", "muratbey", "biskrem", "tadelle",
    "superfresh", "dardanel", "yorsan", "teksut", "ozkaramanlar", "koska",
    "taris", "komili", "orkide", "aytac", "namet", "polonez", "erpilic",
    "beypilic",
})


def build(normalize):
    # Drop aliases whose normalised key repeats an earlier alias of the same
    # entry (ASCII spellings fold to the same key and add no coverage).
    for entry in ENTRIES:
        seen = set()
        for lang in ("tr", "en"):
            kept = []
            for alias in entry["aliases"][lang]:
                key = normalize(alias)
                if key not in seen:
                    seen.add(key)
                    kept.append(alias)
            entry["aliases"][lang] = kept
    return {
        "schema": "axisai.food_search_vocabulary",
        "schema_version": 1,
        "vocabulary_version": 1,
        "normalization": "axisai-fold-1",
        "provenance": (
            "Independently authored by AxisAI from general Turkish and English "
            "food language. Contains no FatSecret records, identifiers, "
            "provider-result names or nutrition values. search_term values are "
            "AxisAI-chosen plain English phrases used only as provider search "
            "expressions."),
        "entries": ENTRIES,
        "brand_tokens": BRAND_TOKENS,
    }


if __name__ == "__main__":
    # argv: OUT.json BACKEND_ROOT (uses the backend's normaliser + canonical form)
    out, backend = sys.argv[1], sys.argv[2]
    sys.path.insert(0, backend)
    from app.services import food_search_vocabulary as vocab
    with open(out, "wb") as handle:
        handle.write(vocab.canonical_bytes(build(vocab.normalize)))
