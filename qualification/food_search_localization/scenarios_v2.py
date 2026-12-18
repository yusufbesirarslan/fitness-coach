"""Held-out TR/EN logging scenarios for vocabulary v2 (V12-11).

Written and committed before any v2 entry was authored, then never edited to
raise a score. Each row is what one person would type for the same food in
Turkish and in English. AxisAI-authored: no provider names, IDs or values.
The author is also the vocabulary's author, so this is not independent user data.
"""
SCENARIOS = {
    "turkish_breakfast": [
        ("haşlanmış yumurta", "boiled egg"), ("sahanda yumurta", "fried egg"),
        ("beyaz ekmek", "white bread"), ("çavdar ekmeği", "rye bread"),
        ("domates", "tomato"), ("salatalık", "cucumber"), ("siyah zeytin", "black olives"),
        ("bal", "honey"), ("tereyağı", "butter"), ("çilek reçeli", "strawberry jam"),
        ("vişne reçeli", "sour cherry jam"), ("portakal reçeli", "orange marmalade"),
        ("krem peynir", "cream cheese"), ("krep", "crepe"), ("patates kızartması", "french fries"),
        ("çay", "tea"), ("portakal suyu", "orange juice"), ("biber kızartması", "fried peppers"),
    ],
    "quick_breakfast": [
        ("yulaf lapası", "oatmeal"), ("mısır gevreği", "corn flakes"), ("granola", "granola"),
        ("muzlu süt", "banana milk"), ("çilekli yoğurt", "strawberry yogurt"),
        ("tost ekmeği", "toast bread"), ("fransız tostu", "french toast"),
        ("muffin", "muffin"), ("yaban mersinli muffin", "blueberry muffin"),
        ("kruvasan", "croissant"), ("çikolatalı kruvasan", "chocolate croissant"),
        ("smoothie", "smoothie"), ("chia puding", "chia pudding"),
    ],
    "home_dinner": [
        ("ızgara tavuk göğsü", "grilled chicken breast"), ("tavuk but", "chicken thigh"),
        ("dana kıyma", "ground beef"), ("dana bonfile", "beef tenderloin"),
        ("kuzu pirzola", "lamb chop"), ("fırında somon", "baked salmon"),
        ("ızgara somon", "grilled salmon"), ("ızgara levrek", "grilled sea bass"),
        ("pirinç pilavı", "cooked rice"), ("haşlanmış makarna", "cooked pasta"),
        ("domates soslu makarna", "pasta with tomato sauce"), ("patates püresi", "mashed potatoes"),
        ("fırın patates", "baked potato"), ("haşlanmış brokoli", "boiled broccoli"),
        ("sebze çorbası", "vegetable soup"), ("mantar çorbası", "mushroom soup"),
        ("tavuk suyu", "chicken broth"), ("yeşil salata", "green salad"),
        ("havuç salatası", "carrot salad"), ("pişmiş ıspanak", "cooked spinach"),
        ("bamya", "okra"), ("barbunya", "pinto beans"), ("bezelye", "green peas"),
    ],
    "gym": [
        ("whey protein", "whey protein"), ("protein bar", "protein bar"), ("kreatin", "creatine"),
        ("haşlanmış tavuk göğsü", "boiled chicken breast"), ("yumurta beyazı", "egg white"),
        ("ton balığı", "tuna"), ("esmer pirinç", "brown rice"), ("tatlı patates", "sweet potato"),
        ("yağsız süt", "skim milk"), ("lor", "curd cheese"), ("pirinç patlağı", "rice cake"),
        ("fıstık ezmesi", "peanut butter"), ("hindi göğsü", "turkey breast"),
        ("protein pankek", "protein pancakes"), ("kolajen", "collagen"),
        ("izotonik içecek", "sports drink"),
    ],
    "snacks": [
        ("kuru yemiş", "mixed nuts"), ("kuru incir", "dried figs"), ("kuru erik", "prunes"),
        ("patlamış mısır", "popcorn"), ("cips", "potato chips"), ("mısır cipsi", "tortilla chips"),
        ("kraker", "crackers"), ("bitter çikolata", "dark chocolate"),
        ("beyaz çikolata", "white chocolate"), ("gofret", "wafer"), ("jelibon", "gummy bears"),
        ("sakız", "chewing gum"), ("şeker", "sugar"), ("lolipop", "lollipop"),
        ("meyveli yoğurt", "fruit yogurt"), ("kuru kayısı", "dried apricots"),
        ("ay çekirdeği", "sunflower seeds"), ("pretzel", "pretzel"), ("çikolatalı bar", "chocolate bar"),
    ],
    "cafe": [
        ("latte", "latte"), ("americano", "americano"), ("filtre kahve", "filter coffee"),
        ("buzlu kahve", "iced coffee"), ("mocha", "mocha"), ("sıcak çikolata", "hot chocolate"),
        ("cheesecake", "cheesecake"), ("brownie", "brownie"), ("havuçlu kek", "carrot cake"),
        ("elmalı turta", "apple pie"), ("tiramisu", "tiramisu"), ("donut", "doughnut"),
        ("buzlu çay", "iced tea"), ("matcha latte", "matcha latte"), ("makaron", "macaron"),
        ("çikolatalı kek", "chocolate cake"), ("limonata", "lemonade"),
        ("chai latte", "chai latte"),
    ],
    "eating_out": [
        ("hamburger", "hamburger"), ("çizburger", "cheeseburger"), ("tavuk burger", "chicken burger"),
        ("soğan halkası", "onion rings"), ("sosisli sandviç", "hot dog"),
        ("sezar salata", "caesar salad"), ("ton balıklı sandviç", "tuna sandwich"),
        ("kulüp sandviç", "club sandwich"), ("pepperoni pizza", "pepperoni pizza"),
        ("sebzeli pizza", "vegetable pizza"), ("lazanya", "lasagna"),
        ("spagetti bolonez", "spaghetti bolognese"), ("risotto", "risotto"), ("burrito", "burrito"),
        ("taco", "taco"), ("quesadilla", "quesadilla"), ("nachos", "nachos"), ("sushi", "sushi"),
        ("noodle", "noodles"), ("kızarmış tavuk", "fried chicken"), ("kalamar tava", "fried calamari"),
        ("biftek", "steak"), ("makarna salatası", "pasta salad"), ("çin böreği", "spring rolls"),
        ("köri", "curry"), ("tavuk köri", "chicken curry"), ("patates salatası", "potato salad"),
    ],
    "groceries": [
        ("karnabahar", "cauliflower"), ("pırasa", "leek"), ("kuşkonmaz", "asparagus"),
        ("şalgam", "turnip"), ("zencefil", "ginger"), ("taze soğan", "spring onion"),
        ("roka", "arugula"), ("avokado", "avocado"), ("mango", "mango"), ("liçi", "lychee"),
        ("çarkıfelek meyvesi", "passion fruit"), ("ejder meyvesi", "dragon fruit"),
        ("kavun", "melon"), ("kestane", "chestnuts"), ("bezelye konservesi", "canned peas"),
        ("domates sosu", "tomato sauce"), ("elma sirkesi", "apple cider vinegar"),
        ("balzamik sirke", "balsamic vinegar"), ("acı sos", "hot sauce"), ("barbekü sos", "barbecue sauce"),
        ("ranch sos", "ranch dressing"), ("krema", "cream"), ("badem unu", "almond flour"),
        ("mısır nişastası", "cornstarch"), ("kabartma tozu", "baking powder"), ("irmik", "semolina"),
        ("keçi peyniri", "goat cheese"), ("gravyer", "gruyere cheese"), ("rokfor", "blue cheese"),
        ("hindistan cevizi sütü", "coconut milk"), ("jambon", "ham"), ("domuz pastırması", "bacon"),
        ("ahtapot", "octopus"), ("yengeç", "crab"), ("istakoz", "lobster"), ("tarçın", "cinnamon"),
        ("karabiber", "black pepper"), ("tuz", "salt"), ("kimyon", "cumin"),
    ],
    "drinks": [
        ("maden suyu", "sparkling water"), ("kola", "cola"), ("şekersiz kola", "diet cola"),
        ("elma suyu", "apple juice"), ("vişne suyu", "sour cherry juice"),
        ("domates suyu", "tomato juice"), ("üzüm suyu", "grape juice"), ("nar suyu", "pomegranate juice"),
        ("gazoz", "lemon lime soda"), ("bira", "beer"), ("rakı", "raki"), ("votka", "vodka"),
        ("viski", "whiskey"), ("cin", "gin"), ("kırmızı şarap", "red wine"), ("şampanya", "champagne"),
        ("kombucha", "kombucha"), ("hindistan cevizi suyu", "coconut water"),
        ("ihlamur çayı", "linden tea"), ("papatya çayı", "chamomile tea"),
    ],
}


def score(vocabulary, resolve_with):
    """Counts per scenario. ``parity`` needs both languages on one entry."""
    report = {}
    for name, rows in SCENARIOS.items():
        result = dict(n=len(rows), tr=0, en=0, parity=0, gaps=[])
        for turkish, english in rows:
            found = [resolve_with(vocabulary, text) for text in (turkish, english)]
            hit = [item.kind == "concept" for item in found]
            result["tr"] += hit[0]
            result["en"] += hit[1]
            if all(hit) and found[0].entry["id"] == found[1].entry["id"]:
                result["parity"] += 1
            else:
                result["gaps"].append([turkish, english, found[0].kind, found[1].kind])
        report[name] = result
    total = {key: sum(r[key] for r in report.values()) for key in ("n", "tr", "en", "parity")}
    return {"total": total, "by_scenario": report}
