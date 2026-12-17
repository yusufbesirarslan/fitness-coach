"""Generic dish cards: what counts as evidence, and what must never be a dish."""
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
