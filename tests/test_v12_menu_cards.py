"""Generic dish cards: what counts as evidence, and what must never be a dish."""
import json
import time

import pytest

from app.services import menu_acquisition_v2, menu_remote
from app.services.menu_analysis import MenuAcquisitionError
from app.services.menu_cards import MAX_CARD_NODES, find_cards
from app.services.menu_parse import MAX_NODES, bounded_soup
from menu_wire_support import PUBLIC, routed_wire  # noqa: F401

ROOT = "https://public.example/menu"


@pytest.fixture
def wire(routed_wire):  # noqa: F811
    routed_wire.host("public.example", PUBLIC)
    routed_wire.host("cdn.example", PUBLIC)
    return routed_wire


def _items(wire, html, url=ROOT):
    wire.route(url, html)
    return [(i["name"], i["price"]) for i in menu_acquisition_v2.acquire(url)["items"]]


def _refused(wire, html, url=ROOT):
    wire.route(url, html)
    with pytest.raises(MenuAcquisitionError, match="INSUFFICIENT_DATA"):
        menu_acquisition_v2.acquire(url)


def test_labelled_price_list_keeps_variants_and_drops_dietary_marks(wire):
    def row(name, price, description=""):
        return (f'<li class="price-list-item"><div class="price-list-header">'
                f'<span class="price-list-title">{name}</span>'
                f'<span class="price-list-price">{price}</span></div>'
                f'<p class="price-list-description">{description}</p></li>')
    assert _items(wire, "<main><h3>Breakfast</h3><ul>"
                  + row("Fruit Salad", "8.95", "berries, yoghurt") + row("Porridge", "9.50 ve")
                  + row("Full English", "12.95 / 18.50") + row("Omelette (v)", "7.95 (gf)")
                  + "</ul></main>") == [
        ("Fruit Salad", "8.95"), ("Porridge", "9.50"),
        ("Full English", "12.95 / 18.50"), ("Omelette (v)", "7.95")]


def test_turkish_cards_with_size_labels_are_one_dish(wire):
    assert _items(wire, """<main><h2>Kahveler</h2>
      <article class="urun-kart"><h4 class="urun-adi">Latte</h4>
        <div><span>Küçük</span><b class="fiyat">120 ₺</b></div>
        <div><span>Büyük</span><b class="fiyat">140 ₺</b></div></article>
      <article class="urun-kart"><h4 class="urun-adi">Türk Kahvesi</h4>
        <b class="fiyat">90 ₺</b></article></main>""") == [
        ("Latte", "120 ₺ / 140 ₺"), ("Türk Kahvesi", "90 ₺")]


def test_section_heading_is_not_the_name_of_its_unlabelled_rows(wire):
    assert _items(wire, """<main><div><h3>Soups</h3>
      <div class="row"><span>Lentil</span><span class="price">£5</span></div>
      <div class="row"><span>Tomato</span><span class="price">£6</span></div></div></main>""") == [
        ("Lentil", "£5"), ("Tomato", "£6")]


@pytest.mark.parametrize("fragment", [
    "with onion rings and Bordelaise sauce", "Extra toppings:", "Add bacon", "ile servis edilir",
])
def test_continuation_lines_are_not_dishes(wire, fragment):
    html = "<main><h1>Dinner Menu</h1>" + "".join(
        f'<div><span>{name}</span><span class="price">£{n}</span></div>'
        for n, name in enumerate(("Extra Cheese Burger", fragment, "Roast Cod"), 10)) + "</main>"
    assert [name for name, _ in _items(wire, html)] == ["Extra Cheese Burger", "Roast Cod"]


def test_ambiguous_names_produce_nothing(wire):
    _refused(wire, """<main><h1>Menu</h1><div class="card"><h4>Pizza</h4><h4>Pasta</h4>
        <span class="price">£9</span></div><div class="card"><h4>Cola</h4><h4>Water</h4>
        <span class="price">£2</span></div></main>""")


def test_priceless_menu_items_need_repetition_and_a_food_word(wire):
    def cards(kind, count):
        return "".join(f'<div class="{kind}"><h4 class="item-title">Dish {chr(65 + n)}</h4>'
                       f'<p class="item-description">tomato, basil</p></div>' for n in range(count))
    assert len(_items(wire, f"<main>{cards('menu-item-content', 4)}</main>")) == 4
    _refused(wire, f"<main>{cards('menu-item-content', 3)}</main>")
    # Supplier, news and team cards use the same generic words.
    _refused(wire, f"<main><h1>Our Menu</h1>{cards('item-text-content', 8)}</main>".replace(
        "tomato, basil", "Family mill since 1924"))


def test_navigation_menu_items_are_not_dishes(wire):
    _refused(wire, "<main><ul>" + "".join(
        f'<li class="menu-item menu-item-type-page"><a href="/{n}">Page {n}</a></li>'
        for n in range(9)) + "</ul></main>")


def test_heading_and_ingredient_blocks_on_a_declared_menu_page(wire):
    dishes = ["Granola", "Menemen", "Çoban Salata", "Köfte", "Pide", "Islak Kek"]
    html = "<title>{}</title><main>" + "".join(
        f"<div><div><h4>{name}</h4></div><div><h6>domates, biber, peynir</h6></div></div>"
        for name in dishes) + "</main>"
    assert [n for n, _ in _items(wire, html.format("Yiyecekler Menü"))] == dishes
    _refused(wire, html.format("Haberler"), "https://public.example/blog")
    # Branch addresses are comma lists too, but carry numbers.
    _refused(wire, html.format("Menü").replace("domates, biber", "Moda Cad. No 12, Kadıköy"))


def test_food_heading_ends_an_unclosed_booking_section(wire):
    assert _items(wire, """<main><h2>Reservations</h2><p>Table hold $25</p>
      <h3>Starters</h3><ul><li>Soup $7</li><li>Olives $4</li></ul></main>""") == [
        ("Soup", "$7"), ("Olives", "$4")]


def test_a_menu_address_alone_needs_a_repeated_pattern(wire):
    shop = "".join(f'<div><h4>{name}</h4><span class="price">£9</span></div>'
                   for name in ("Tote bag", "Mug", "Poster"))
    _refused(wire, f"<main>{shop}</main>")


def test_index_page_follows_a_bounded_set_of_same_origin_menu_pages(wire):
    def page(*names):
        return "<main><h2>Menü</h2>" + "".join(
            f'<div><h4>{n}</h4><span class="price">90 ₺</span></div>' for n in names) + "</main>"
    wire.route(ROOT, """<main><a href="/menu/icecekler">İçecekler menü</a>
      <a href="/menu/yiyecekler">Yiyecekler</a><a href="/menu/yiyecekler#tatli">Tatlı menü</a>
      <a href="/menu/rezervasyon">Rezervasyon</a><a href="https://cdn.example/menu">Menu</a>
      <a href="/menu/1">Menu</a><a href="/menu/2">Menu</a><a href="/menu/3">Menu</a></main>""")
    wire.route(ROOT + "/yiyecekler", page("Köfte", "Pide"))
    wire.route(ROOT + "/icecekler", page("Ayran", "Çay"))
    wire.route(ROOT + "/1", "<main>" + '<a href="/menu/deeper">Menu</a>' + "</main>")
    scan = menu_acquisition_v2.acquire(ROOT)
    assert scan["source_kind"] == "dynamic"
    assert [i["name"] for i in scan["items"]][:2] == ["Köfte", "Pide"]
    assert wire.urls() == [ROOT, ROOT + "/yiyecekler", ROOT + "/1", ROOT + "/2", ROOT + "/3"]


def test_index_follow_up_refuses_documents_and_other_origins(wire):
    wire.route(ROOT, '<main><a href="/menu/a">Menu</a><a href="/menu/b">Menu</a></main>')
    wire.redirect(ROOT + "/a", "https://cdn.example/menu")
    wire.route(ROOT + "/b", b"%PDF-1.4 Soup 7.50")
    _refused(wire, '<main><a href="/menu/a">Menu</a><a href="/menu/b">Menu</a></main>')
    assert wire.urls() == [ROOT, ROOT + "/a", ROOT + "/b"]


def test_hostile_markup_stays_within_the_card_budget():
    body = '<div class="menu-item price">' * 30 + '<b class="price">9</b><i class="name">x y</i>' * 1300
    soup = bounded_soup(body)
    assert sum(1 for _ in soup.descendants) <= MAX_NODES
    started = time.process_time()
    find_cards(soup, menu_acquisition_v2.CARD_PRICE, menu_page=True)
    assert time.process_time() - started < 3
    assert MAX_CARD_NODES <= 100
    assert menu_remote.OPERATION_SECONDS == 30


def test_dish_heading_outranks_the_stat_labels_beside_it(wire):
    html = "<main><h1>Bowls</h1>" + "".join(
        f'<li class="menu-item"><article class="menu-item__container">'
        f'<div class="menu-item__image"></div><h2 class="menu-item__title">{name}</h2>'
        f'<div class="menu-item__description">rice, kale</div><ul>'
        f'<li class="menu-item__stat-item"><b>610</b><span class="menu-item__stat-title">Calories</span></li>'
        f'<li class="menu-item__stat-item"><b>30g</b><span class="menu-item__stat-title">Protein</span></li>'
        f"</ul></article></li>" for name in ("Harvest", "Shroomami", "Miso", "Pesto")) + "</main>"
    assert [n for n, _ in _items(wire, html)] == ["Harvest", "Shroomami", "Miso", "Pesto"]


def test_bare_currency_element_is_a_price_but_a_bare_number_is_not(wire):
    def card(price):
        return (f'<div class="row"><h3>oatmeal cookie</h3><p class="h4">{price}</p></div>'
                f'<div class="row"><h3>croissant</h3><p class="h4">{price}</p></div>')
    assert _items(wire, f"<main><h1>Desserts</h1>{card('$3.75')}</main>") == [
        ("oatmeal cookie", "$3.75"), ("croissant", "$3.75")]
    _refused(wire, f"<main><h1>Desserts</h1>{card('375')}</main>")


def test_name_with_a_trailing_colon_before_its_price(wire):
    assert _items(wire, "<main><h2>Menüler</h2><ul><li>Tavuk Döner Dürüm: 85 TL</li>"
                        "<li>Et Döner: 140 TL</li></ul></main>") == [
        ("Tavuk Döner Dürüm", "85 TL"), ("Et Döner", "140 TL")]


def test_nearly_empty_landmark_does_not_hide_the_menu(wire):
    html = '<div role="main"><p>Welcome</p></div><section><h2>Breakfast</h2>' + "".join(
        f'<div class="item"><h4 class="item-title">{n}</h4><span class="price">$4</span></div>'
        for n in ("Egg Sandwich", "Bagel")) + "</section>"
    assert _items(wire, html) == [("Egg Sandwich", "$4"), ("Bagel", "$4")]


# -- Published page state ----------------------------------------------------------
DISHES = ["Falafel Kutusu", "Izgara Tavuk", "Mercimek Çorbası", "Better Brownie"]


def _dish(name, **extra):
    return {"name": name, "description": "nohut, tahin", "allergens": [{"title": "Sesame"}],
            "nutritionInfo": {"kcal": 480}, **extra}


def _next_data(payload):
    return ('<title>Menü</title><main><div>Yükleniyor</div></main><script id="__NEXT_DATA__" '
            f'type="application/json">{json.dumps({"props": payload})}</script>')


def _flight(*rows):
    text = "".join(rows)
    middle = len(text) // 2
    return "<title>Menu</title><main><div>Loading</div></main>" + "".join(
        f"<script>self.__next_f.push([1,{json.dumps(part)}])</script>"
        for part in (text[:middle], text[middle:]))


def test_published_state_supplies_a_script_rendered_menu(wire):
    html = _next_data({"items": [_dish(n) for n in DISHES]})
    assert [n for n, _ in _items(wire, html)] == DISHES


def test_streamed_state_rows_are_framed_by_byte_length(wire):
    note = "SÜT, ŞEKER\n9:[not json"
    rows = json.dumps([{"title": "News", "tags": []}] * 6 + [
        _dish(n, ingredients="$14", description="$15") for n in DISHES])
    html = _flight(f"14:T{len(note.encode()):x},{note}", f"2:{rows}\n")
    assert [n for n, _ in _items(wire, html)] == DISHES


def test_a_streamed_push_that_is_not_a_string_row_is_never_decoded(wire, monkeypatch):
    rows = json.dumps([_dish(n) for n in DISHES])
    decoded = []

    class Spy:
        JSONDecodeError = json.JSONDecodeError

        @staticmethod
        def loads(text, *args, **kwargs):
            decoded.append(text[:1])
            return json.loads(text, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(json, name)

    monkeypatch.setattr(menu_acquisition_v2, "json", Spy())
    hostile = "<script>self.__next_f.push([1,[" + "[" * 50 + "]" * 50 + "]])</script>"
    html = _flight(f"2:{rows}\n").replace("</main>", "</main>" + hostile)
    assert [n for n, _ in _items(wire, html)] == DISHES
    assert set(decoded) <= {'"'}


@pytest.mark.parametrize("record", [
    {"name": "Cinnamon Wreath", "price": 3500, "description": "fresh cut"},
    {"name": "Logo tee", "price": "$25.00"},
    {"name": "About us", "url": "/about"},
    {"name": "Soho", "allergens": ["x"], "address": "1 High St"},
])
def test_state_without_a_food_fact_is_not_a_menu(wire, record):
    _refused(wire, _next_data({"items": [{**record, "name": f"{record['name']} {c}"}
                                         for c in "ABCDEF"]}))


def test_state_never_replaces_a_visible_menu_and_minor_units_state_no_price(wire):
    hidden = _next_data({"items": [_dish(n, price=375) for n in DISHES]})
    visible = hidden.replace("<div>Yükleniyor</div>", "<h2>Tatlılar</h2><ul><li>Sütlaç 90 TL</li><li>Künefe 150 TL</li></ul>")
    assert _items(wire, visible) == [("Sütlaç", "90 TL"), ("Künefe", "150 TL")]
    assert {price for _, price in _items(wire, hidden, ROOT + "/2")} == {None}


def test_state_is_ignored_off_a_menu_page_and_when_malformed_or_oversized(wire):
    html = _next_data({"items": [_dish(n) for n in DISHES]}).replace("Menü", "Blog")
    _refused(wire, html, "https://public.example/blog")
    for body in ('{"props": [', "[" * 5000, "[" + "1," * 300_000 + "1]"):
        _refused(wire, '<title>Menu</title><main><p>x</p></main>'
                       f'<script id="__NEXT_DATA__">{body}</script>')


def test_slogans_sizes_and_prices_are_not_names(wire):
    cards = "".join(f'<div class="menu-item"><h4 class="title">{n}</h4><p>tomato, basil</p></div>'
                    for n in ("Only overdress on Sundays.", "Large", "Jumbo $ 139.95", "Margherita",
                              "Marinara", "Tiramisu", "Dr. Pepper"))
    assert [n for n, _ in _items(wire, f"<main><h1>Menu</h1>{cards}</main>")] == [
        "Margherita", "Marinara", "Tiramisu", "Dr. Pepper"]


def test_category_tiles_are_an_index_and_their_pages_supply_the_dishes(wire):
    tiles = "".join(
        f'<div class="menu-item"><h3><a href="/menu/{n}">{name}</a></h3><p>Until 11am, daily</p></div>'
        for n, name in enumerate(("Kahvaltı & Omlet", "Ana Yemekler", "Tatlılar/Dondurmalar",
                                  "Sıcak İçecekler", "Frozen")))
    wire.route(ROOT + "/1", "<main><h2>Ana Yemekler</h2><ul><li>Köfte 320 TL</li>"
                            "<li>Tavuk Şiş 280 TL</li></ul></main>")
    assert _items(wire, f"<main><h1>Menü</h1>{tiles}</main>") == [
        ("Köfte", "320 TL"), ("Tavuk Şiş", "280 TL")]


def test_calories_in_one_copy_of_a_name_do_not_make_a_second_dish(wire):
    assert [n for n, _ in _items(wire, "<main><h1>Menu</h1><ul><li>Latte (64 kcal) £3.50</li>"
                                       "<li>Latte £3.50</li><li>Mocha £4</li></ul></main>")] == [
        "Latte (64 kcal)", "Mocha"]


def test_linked_pages_get_only_what_is_left_of_the_phase(monkeypatch):
    # Each page is slow: it uses its whole allowance. The phase must still end
    # at MENU_PAGES_SECONDS, so the last page gets the remainder, not 5 s.
    now = [1000.0]
    given = []

    def slow_page(target, script, seconds=menu_acquisition_v2.LINKED_PAGE_SECONDS, documents=None, names=None):
        given.append(seconds)
        now[0] += seconds
        raise menu_remote.requests.Timeout()

    monkeypatch.setattr(menu_acquisition_v2.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(menu_acquisition_v2, "_linked_records", slow_page)
    links = [(f"https://menu.example/p{i}", False) for i in range(4)]
    menu_acquisition_v2._dynamic("https://menu.example/", "", links, None)
    assert given == [5, 5, 2]
    assert now[0] - 1000.0 == menu_acquisition_v2.MENU_PAGES_SECONDS
