"""Execution 04: Turkish labelled prices, page-builder dish lists, tiles, price
fragments, and document links that stay closed without the PDF scope."""
from contextlib import nullcontext
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from app.services import ai_consent, menu_acquisition_v2
from app.services.menu_analysis import MenuAcquisitionError
from menu_wire_support import PUBLIC, routed_wire  # noqa: F401
from test_menu_ocr import _minimal_pdf

ROOT = "https://public.example/menu"
DOC = "https://cdn.example/lunch-menu.pdf"
VIEWER = "https://drive.google.com/viewerng/viewer?url=" + quote(DOC, safe=":")


@pytest.fixture
def wire(routed_wire):  # noqa: F811
    routed_wire.host("public.example", PUBLIC)
    routed_wire.host("cdn.example", PUBLIC)
    routed_wire.host("drive.google.com", PUBLIC)
    return routed_wire


@pytest.fixture
def synthetic_pdf_scope(monkeypatch):
    monkeypatch.setattr(ai_consent, "menu_media_available",
                        lambda scope: scope == ai_consent.MENU_DOCUMENT_SCOPE)
    monkeypatch.setattr(ai_consent, "menu_source_dispatch", lambda **kwargs: nullcontext())


def _scan(wire, html, url=ROOT):
    wire.route(url, html)
    return menu_acquisition_v2.acquire(url)


def _refusal(wire, html, url=ROOT):
    wire.route(url, html)
    with pytest.raises(MenuAcquisitionError) as error:
        menu_acquisition_v2.acquire(url)
    return error.value.reason, error.value.detail


# -- Turkish QR cards: `Fiyat: 70.00 TL` ----------------------------------------
def _fiyat_card(name, price, rating="Puan: 0.0 (0 oy)"):
    return (f'<div class="card"><div class="card-body"><h5 class="card-title">{name}</h5>'
            f'<p class="card-text"><strong>Fiyat:</strong> {price}</p>'
            f'<p class="card-text"><strong>Puan:</strong> {rating[6:]}</p>'
            f'<button type="button">Puanla</button></div></div>')


def test_worded_turkish_price_anchors_a_card_and_a_rating_is_no_description(wire):
    html = ("<html><head><title>QR Menü - Kafe</title></head><body><h3>Sıcak İçecekler</h3>"
            + _fiyat_card("TÜRK KAHVESİ", "60.00 TL") + _fiyat_card("ÇAY", "15.00 TL")
            + _fiyat_card("SAHLEP", "70,00 ₺", "Puan: 4.5 (12 oy)") + "</body></html>")
    scan = _scan(wire, html)
    assert [(i["name"], i["price"], i["description"]) for i in scan["items"]] == [
        ("TÜRK KAHVESİ", "60.00 TL", None), ("ÇAY", "15.00 TL", None),
        ("SAHLEP", "70,00 ₺", None)]
    assert {i["category"] for i in scan["items"]} == {"Sıcak İçecekler"}


@pytest.mark.parametrize("price_text", [
    "<strong>Fiyat:</strong> 70.00",                      # no currency: not stated as a price
    "<strong>Fiyat:</strong><div>70.00</div> TL",          # a block inside is not a label
    "<strong>Fiyat:</strong> 70.00 TL ve 80.00 TL",       # two prices in prose
])
def test_worded_price_needs_currency_and_inline_markup_only(wire, price_text):
    card = ('<div class="card-body"><h5 class="card-title">{}</h5>'
            '<p class="card-text">' + price_text + '</p></div>')
    html = ("<title>QR Menü</title><h3>Kahveler</h3>"
            + "".join(card.format(name) for name in ("Latte", "Mocha", "Filtre")))
    assert _refusal(wire, html) == ("INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")


def test_a_rating_or_nutrition_fact_is_never_a_dish_name():
    from app.services.menu_cards import _is_label
    price = menu_acquisition_v2.CARD_PRICE
    for text in ("Puan: 4.5 (12 oy)", "Kalori: 250", "Rating: 4"):
        assert _is_label(text, price)
    for text in ("Lahmacun: 85", "İçindekiler: 110 g kırmızı et", "Pizza: Margherita", "Tavuk Döner: 85 TL"):
        assert not _is_label(text, price)


# -- Page builders: title widget, then the ingredients in a sibling widget -------
def _widget(name, ingredients):
    return (f'<div class="elementor-element"><div class="sc_title"><h6><span>{name}</span></h6>'
            f'<div class="sc_item_descr"></div></div></div>'
            f'<div class="elementor-element"><div class="elementor-divider"><span></span></div></div>'
            f'<div class="elementor-element"><div class="widget"><p>{ingredients}</p></div></div>')


DISHES = [("MENEMEN", "Domates, biber, yumurta, tereyağı"),
          ("MÜCVER", "Kabak, ceviz, ezine peyniri, yoğurt"),
          ("BURRATA", "Domates, pesto sos, roka, ceviz"),
          ("SEZAR SALATA", "Izgara tavuk, parmesan, marul, kruton"),
          ("FALAFEL KASE", "Falafel, marul, havuç, humus"),
          ("MARGHERITA PİZZA", "Domates sosu, mozzarella, fesleğen"),
          ("PENNE ARRABBIATA", "Acı domates sos, sarımsak, maydanoz")]


def test_page_builder_title_and_sibling_ingredients_make_a_dish(wire):
    html = ("<title>Yemek - Kafe</title><main><h2>Kahvaltı</h2>"
            + "".join(_widget(*dish) for dish in DISHES) + "</main>")
    scan = _scan(wire, html)
    assert [(i["name"], i["description"], i["price"]) for i in scan["items"]] == [
        (name, text, None) for name, text in DISHES]


def test_page_builder_rows_need_a_menu_page_and_ingredient_lists(wire):
    page = "".join(_widget(*dish) for dish in DISHES)
    # Not a menu page: a blog with the same layout gives nothing.
    assert _refusal(wire, "<title>Blog</title><main>" + page + "</main>",
                    "https://public.example/blog/post") == (
        "INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")
    # Prose after each heading is not an ingredient list.
    prose = "".join(_widget(name, "Bu hafta mutfakta yeni bir deneme var.") for name, _ in DISHES)
    assert _refusal(wire, "<title>Menü</title><main>" + prose + "</main>") == (
        "INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")


def test_a_line_repeated_under_every_heading_is_not_an_ingredient_list(wire):
    # Staff, branches or opening areas: one comma line under six names.
    rows = "".join(f'<section><div><h3>{name}</h3></div></section><div><p>Şef, kurucu, ortak</p></div>'
                   for name in ("Ahmet", "Ayşe", "Mehmet", "Zeynep", "Can", "Elif"))
    assert _refusal(wire, "<title>Menu</title><main>" + rows + "</main>") == (
        "INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")


def test_a_number_after_the_dish_name_keeps_the_dish_and_is_no_price(wire):
    rows = "".join(f"<div><h3>{name}: 85</h3><p>{text}</p></div>" for name, text in (
        ("Lahmacun", "Domates, biber, soğan"), ("Tavuk Döner", "Tavuk, marul, lavaş"),
        ("Pide", "Kıyma, biber, hamur"), ("Menemen", "Yumurta, domates, biber"),
        ("Künefe", "Kadayıf, peynir, şerbet"), ("Mantı", "Kıyma, yoğurt, hamur")))
    scan = _scan(wire, "<title>Menü</title><main>" + rows + "</main>")
    assert [(i["name"], i["price"]) for i in scan["items"]] == [
        (name, None) for name in ("Lahmacun", "Tavuk Döner", "Pide", "Menemen", "Künefe", "Mantı")]


def test_page_builder_stops_at_the_next_heading_or_link(wire):
    # The text after a heading belongs to the next heading, never to this one.
    rows = "".join(f'<div class="w"><h6>{name}</h6></div><div class="w"><h6>Not</h6></div>'
                   f'<div class="w"><p>{text}</p></div>' for name, text in DISHES)
    linked = "".join(f'<div class="w"><h6>{name}</h6></div><a href="/x">Sipariş</a>'
                     f'<div class="w"><p>{text}</p></div>' for name, text in DISHES)
    for html in (rows, linked):
        scan = None
        try:
            scan = _scan(wire, "<title>Menü</title><main>" + html + "</main>")
        except MenuAcquisitionError:
            pass
        assert not any(i["description"] for i in scan["items"]) if scan else True


# -- Tiles and price fragments --------------------------------------------------
def test_a_tile_beside_real_dishes_is_dropped_and_a_priced_one_is_kept(wire):
    html = """<main><h2>Lunch</h2><ul>
      <li><strong>Lentil Soup</strong><span>£7.50</span></li>
      <li><strong>Roasted Aubergine</strong><span>£12.25</span></li>
      <li><strong>Fish Pie</strong><span>£16.00</span></li></ul>
      <div class="menu-card"><h3 class="menu-card-title">Desserts</h3></div>
      <ul><li><strong>Hot Drinks</strong><span>£3.00</span></li></ul></main>"""
    names = [i["name"] for i in _scan(wire, html)["items"]]
    assert "Desserts" not in names
    assert names[:3] == ["Lentil Soup", "Roasted Aubergine", "Fish Pie"]


@pytest.mark.parametrize("name", ["TL 45", "₺ / 120,00", "45 - 60 TRY", "(EUR)"])
def test_price_fragments_are_never_names(name):
    assert menu_acquisition_v2._item(name, price="45 TL") is None


def test_a_description_that_repeats_the_name_or_is_a_price_is_dropped():
    assert menu_acquisition_v2._item("Ayran", description="ayran")["description"] is None
    assert menu_acquisition_v2._item("Ayran", description="₺ 45")["description"] is None
    assert menu_acquisition_v2._item("Ayran", description="Ev yapımı")["description"] == "Ev yapımı"


# -- Document links stay closed without the PDF scope ---------------------------
def test_a_hosted_viewer_names_its_document_but_the_viewer_is_never_contacted(wire):
    html = f'<title>Menu</title><main><h1>Menus</h1><iframe src="{VIEWER}"></iframe></main>'
    assert _refusal(wire, html) == ("INSUFFICIENT_DATA", "PDF_SCOPE_UNAVAILABLE")
    assert wire.urls() == [ROOT]


def test_a_viewer_never_admits_a_plain_http_document(wire, synthetic_pdf_scope):
    viewer = "https://drive.google.com/viewerng/viewer?url=" + quote(
        "http://cdn.example/lunch-menu.pdf", safe=":")
    html = f'<title>Menu</title><main><iframe src="{viewer}"></iframe></main>'
    assert menu_acquisition_v2._links(menu_acquisition_v2.menu_html_soup(html), ROOT)[0] == []
    assert _refusal(wire, html) == ("INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")
    assert wire.urls() == [ROOT]


@pytest.mark.parametrize("inner", ["https://10.0.0.8/lunch-menu.pdf",
                                   "https://internal.example/lunch-menu.pdf"])
def test_a_viewer_document_still_meets_the_fetch_guard(wire, synthetic_pdf_scope, inner):
    # A wrapped address is an ordinary link: the guarded fetch refuses a private
    # answer even under the PDF scope, and nothing is sent to it.
    wire.host("internal.example", "10.0.0.9")
    viewer = "https://drive.google.com/viewerng/viewer?url=" + quote(inner, safe=":")
    html = f'<title>Menu</title><main><iframe src="{viewer}"></iframe></main>'
    with pytest.raises(MenuAcquisitionError):
        _scan(wire, html)
    assert wire.urls() == [ROOT]


def test_viewer_document_is_read_only_under_the_pdf_scope(wire, synthetic_pdf_scope):
    wire.route(DOC, _minimal_pdf("Lentil Soup 7.50) Tj 0 -20 Td (Roasted Aubergine 12.25"),
               headers={"Content-Type": "application/pdf"})
    scan = _scan(wire, f'<title>Menu</title><main><iframe src="{VIEWER}"></iframe></main>')
    assert scan["source_kind"] == "pdf"
    assert [i["name"] for i in scan["items"]] == ["Lentil Soup", "Roasted Aubergine"]
    assert wire.urls() == [ROOT, DOC]


LOCATION = "https://public.example/menus/soho"


def _two_levels(wire):
    wire.route(ROOT, f'<title>Menus</title><main><a href="{LOCATION}">Soho menu</a></main>')
    wire.route(LOCATION, f'<title>Soho menu</title><main><a href="{DOC}">Dinner menu</a></main>')
    wire.route(DOC, _minimal_pdf("Lentil Soup 7.50) Tj 0 -20 Td (Roasted Aubergine 12.25"),
               headers={"Content-Type": "application/pdf"})


def test_a_pdf_on_a_linked_page_is_reported_and_never_fetched_without_scope(wire):
    _two_levels(wire)
    with pytest.raises(MenuAcquisitionError) as error:
        menu_acquisition_v2.acquire(ROOT)
    assert (error.value.reason, error.value.detail) == ("INSUFFICIENT_DATA", "PDF_SCOPE_UNAVAILABLE")
    assert wire.urls() == [ROOT, LOCATION]


def test_a_pdf_on_a_linked_page_is_read_under_the_scope(wire, synthetic_pdf_scope):
    _two_levels(wire)
    scan = menu_acquisition_v2.acquire(ROOT)
    assert scan["source_kind"] == "pdf"
    assert [i["name"] for i in scan["items"]] == ["Lentil Soup", "Roasted Aubergine"]
    assert wire.urls() == [ROOT, LOCATION, DOC]


@pytest.mark.parametrize("mode", ["viewer", "linked_page"])
def test_legacy_qr_grant_never_opens_viewer_or_linked_page_documents(wire, monkeypatch, mode):
    authority = SimpleNamespace(feature="menu_extract", owner=1,
                                version="d1-closure02-qr-menu-candidate")
    monkeypatch.setattr(ai_consent, "current_operation", lambda: authority)
    monkeypatch.setattr(ai_consent, "_operation_binding", lambda *args: None)
    monkeypatch.setattr(ai_consent, "_transaction", lambda *args: nullcontext(None))
    monkeypatch.setattr(ai_consent, "_state", lambda *args: None)
    monkeypatch.setattr(ai_consent, "_check_operation", lambda *args: None)
    monkeypatch.setattr(menu_acquisition_v2, "_run_pdf_worker",
                        lambda *args: pytest.fail("legacy grant entered PDF worker"))
    if mode == "viewer":
        wire.route(ROOT, f'<title>Menu</title><iframe src="{VIEWER}"></iframe>')
        paths = [ROOT]
    else:
        _two_levels(wire)
        paths = [ROOT, LOCATION]
    with pytest.raises(MenuAcquisitionError, match="INSUFFICIENT_DATA"):
        menu_acquisition_v2.acquire(ROOT)
    assert wire.urls() == paths


# -- Dish names alone, the last resort on a declared menu page ------------------
NAMES = ["Menemen", "Köy Kaymağı", "Yeşil Zeytin", "Mercimek Çorbası", "Tavuk Döner",
         "Ayran", "Künefe", "Çoban Salata", "Karışık Tabak"]


def _tiles(names, tag="div"):
    return "<main>" + "".join(
        f'<a class="card" href="/u/{index}"><img alt=""><{tag} class="t">{name}</{tag}></a>'
        for index, name in enumerate(names)) + "</main>"


@pytest.mark.parametrize("tag", ["div", "h5", "span"])
def test_a_repeated_list_of_dish_names_is_read_with_nothing_invented(wire, tag):
    scan = _scan(wire, "<title>Menü</title>" + _tiles(NAMES, tag))
    assert [(i["name"], i["price"], i["description"]) for i in scan["items"]] == [
        (name, None, None) for name in NAMES]
    assert scan["quality"]["price_coverage"] == scan["quality"]["description_coverage"] == 0


@pytest.mark.parametrize("title, names", [
    ("Blog", NAMES),                                                        # not a menu page
    ("Menü", NAMES[:7]),                                                    # too few
    ("Menü", ["Ahmet Yılmaz", "Ayşe Kaya", "Mehmet Demir", "Zeynep Şahin",  # staff
              "Can Öztürk", "Elif Arslan", "Murat Doğan", "Derya Aydın"]),
    ("Menü", ["Kadıköy", "Beşiktaş", "Moda", "Bakırköy", "Ataşehir",        # branches
              "Levent", "Üsküdar", "Maltepe"]),
    ("Menü", [f"Kahve Dünyası {d}" for d in ["Kadıköy", "Beşiktaş", "Moda", "Bakırköy",
                                              "Ataşehir", "Levent", "Üsküdar", "Maltepe"]]),
    ("Menü", [f"{d} Simit Sarayı" for d in ["Kadıköy", "Beşiktaş", "Moda", "Bakırköy",
                                             "Ataşehir", "Levent", "Üsküdar", "Maltepe"]]),
    ("Menü", NAMES + ["Tatlılar"]),                                         # category navigation
    ("Menü", [f"{name} 250 gr" for name in NAMES]),                         # retail packs
    ("Menü", NAMES + ["Pide 85 TL"]),                                       # a stated price
])
def test_names_that_do_not_read_as_a_dish_list_are_refused(wire, title, names):
    assert _refusal(wire, f"<title>{title}</title>" + _tiles(names),
                    "https://public.example/" + ("menu" if title != "Blog" else "yazilar")) == (
        "INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")


NEWS = "".join(f"<section><h2>Haber {i}</h2><p>Duyuru metni {i}.</p></section>" for i in range(30))


@pytest.mark.parametrize("place", ["<header><nav>{}</nav></header>", "<footer>{}</footer>",
                                   "<div class='side'>{}</div>"])
def test_names_outside_the_main_landmark_are_never_dishes(wire, place):
    links = "".join(f'<a class="l" href="/u/{i}"><span class="t">{n}</span></a>'
                    for i, n in enumerate(NAMES))
    html = "<title>Menü</title>" + place.format(links) + f"<main>{NEWS}</main>"
    assert _refusal(wire, html, "https://public.example/menu") == (
        "INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")


def test_a_list_under_a_branches_heading_is_never_dishes(wire):
    html = "<title>Menü</title><main><h2>Şubelerimiz</h2>" + _tiles(NAMES)[6:]
    assert _refusal(wire, html, "https://public.example/menu") == (
        "INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")


PRICED = [("Mercimek Çorbası", "90.00 TL"), ("Adana Kebap", "320.00 TL"), ("Lahmacun", "110.00 TL"),
          ("Kaşarlı Pide", "220.00 TL"), ("İskender", "350.00 TL"), ("Mantı", "240.00 TL"),
          ("Künefe", "160.00 TL"), ("Ayran", "40.00 TL"), ("Çay", "25.00 TL")]


@pytest.mark.parametrize("wrap", [
    "<main><h2>Şube Menüsü</h2>{}</main>",
    '<body class="page locations"><main><h2>Menü</h2>{}</main></body>',
    '<main><div id="stores"><h2>Menü</h2>{}</div></main>',
])
def test_branch_words_never_refuse_a_priced_menu(wire, wrap):
    # Branch words refuse unpriced name lists only; a priced row is evidence.
    rows = "".join(_fiyat_card(n, p) for n, p in PRICED)
    items = _scan(wire, "<title>Menü</title>" + wrap.format(rows))["items"]
    assert [(i["name"], i["price"]) for i in items] == PRICED


def test_a_shared_word_counts_once_and_the_varying_part_must_read_as_food(wire):
    upper = ["SICAK ÇİKOLATA", "ÇİĞ KÖFTE", "İSKENDER", "PİDE", "PİLAV", "SİMİT",
             "BİBER DOLMASI", "TİRAMİSU"]  # "İ" must survive the shared-word comparison
    assert [i["name"] for i in _scan(wire, "<title>Menü</title>" + _tiles(upper))["items"]] == upper
    doner = [f"{n} Döner" for n in ("Tavuk", "Et", "Köfte", "Kuzu", "Hindi", "Sucuk",
                                    "Karışık", "Pilav Üstü")]
    assert [i["name"] for i in _scan(wire, "<title>Menü</title>" + _tiles(doner))["items"]] == doner
    # The cost of refusing branch lists: variants named only by flavour are
    # indistinguishable from "<brand> <district>", so they are refused too.
    pizza = [f"Pizza {n}" for n in ("Margarita", "Sucuklu", "Karışık", "Ton Balıklı",
                                    "Mantarlı", "Vejetaryen", "Kavurmalı", "Pastırmalı")]
    assert _refusal(wire, "<title>Menü</title>" + _tiles(pizza),
                    "https://public.example/menu") == ("INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")


def test_dish_names_alone_need_the_food_vocabulary(wire, monkeypatch):
    monkeypatch.setattr(menu_acquisition_v2.food_search_vocabulary, "current", lambda: None)
    assert _refusal(wire, "<title>Menü</title>" + _tiles(NAMES)) == (
        "INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")


def test_a_linked_priced_menu_outranks_names_on_the_index(wire):
    page = ROOT + "/yemekler"
    wire.route(page, "<title>Menü</title><main><h2>Ana Yemekler</h2><ul><li>Köfte 240 TL</li>"
                     "<li>Pide 180 TL</li><li>Ayran 40 TL</li></ul></main>")
    scan = _scan(wire, "<title>Menü</title>" + _tiles(NAMES).replace(
        "</main>", f'<a href="{page}">Yemekler menü</a></main>'))
    assert [(i["name"], i["price"]) for i in scan["items"]] == [
        ("Köfte", "240 TL"), ("Pide", "180 TL"), ("Ayran", "40 TL")]


def test_category_pages_of_names_are_read_from_their_index(wire):
    page = ROOT + "/kahvaltilar"
    wire.route(page, "<title>Kahvaltılar</title>" + _tiles(NAMES))
    scan = _scan(wire, f'<title>Menü</title><main><a href="{page}">Kahvaltılar menü</a></main>')
    assert scan["source_kind"] == "dynamic"
    assert [i["name"] for i in scan["items"]] == NAMES


def test_names_beside_a_linked_document_keep_the_honest_document_reason(wire):
    html = "<title>Menü</title>" + _tiles(NAMES).replace(
        "</main>", f'<a href="{DOC}">Menü</a></main>')
    assert _refusal(wire, html) == ("INSUFFICIENT_DATA", "PDF_SCOPE_UNAVAILABLE")
    assert wire.urls() == [ROOT]


# -- Category tiles whose address says nothing ----------------------------------
def test_a_menu_page_follows_its_food_section_tiles_only(wire):
    page = "https://public.example/pages/sicakkahveler"
    wire.route(page, "<title>Sıcak Kahveler</title><main><h2>Kahveler</h2><ul><li>Latte 120 TL</li>"
                     "<li>Mocha 130 TL</li><li>Cortado 110 TL</li></ul></main>")
    html = (f'<title>Kafe</title><main><a href="{page}"><img alt=""><span>Sıcak Kahveler</span></a>'
            '<a href="/pages/magazalar">Mağazalar</a><a href="/pages/kampanya">Kampanyalar</a>'
            '<a href="https://cdn.example/pages/x">Tatlılar</a></main>')
    scan = _scan(wire, html)
    assert [i["name"] for i in scan["items"]] == ["Latte", "Mocha", "Cortado"]
    assert wire.urls() == [ROOT, page]


def test_a_page_that_is_no_menu_does_not_follow_section_tiles(wire):
    address = "https://public.example/blog"
    assert _refusal(wire, '<title>Blog</title><main><a href="/pages/x">Tatlılar</a></main>',
                    address) == ("INSUFFICIENT_DATA", "NO_GROUNDED_MENU_ITEMS")
    assert wire.urls() == [address]


@pytest.mark.parametrize("name", ["Sepetiniz [ 0 ]", "Toplam", "Ara Toplam", "Sepetim",
                                  "1 kg", "1 kg'ı", "Kargo"])
def test_cart_lines_and_unit_prices_are_never_dishes(name):
    assert menu_acquisition_v2._item(name, price="0,00 ₺") is None


@pytest.mark.parametrize("raw, name", [
    ("01. TACO RICO", "TACO RICO"), ("7 Up", "7 Up"), ("3'lü Orta Pizza", "3'lü Orta Pizza"),
    ("Toplama Salata", "Toplama Salata"), ("Total Yoğurt Kase", "Total Yoğurt Kase"),
    ("Tavuk Sepeti", "Tavuk Sepeti"), ("1 kg Baklava", "1 kg Baklava")])
def test_list_numbers_go_and_real_names_stay(raw, name):
    assert menu_acquisition_v2._item(raw, price="90 TL")["name"] == name


@pytest.mark.parametrize("raw, name", [("Espresso -", "Espresso"), ("Ice Latte –", "Ice Latte"),
                                       ("Coca-Cola", "Coca-Cola"), ("Çay - Demlik", "Çay - Demlik")])
def test_a_blank_price_dash_leaves_the_name(raw, name):
    assert menu_acquisition_v2._item(raw)["name"] == name


def test_a_dash_twin_is_one_dish():
    found, _seen = menu_acquisition_v2._records(
        [menu_acquisition_v2._item(n) for n in ("Latte -", "Latte", "Mocha -", "Mocha")])
    assert [i["name"] for i in found] == ["Latte", "Mocha"]


@pytest.mark.parametrize("name", ["Yoğurtlu Semizotu.jpg", "menu.PDF", "kapak.webp"])
def test_an_image_file_name_is_never_a_dish(name):
    assert menu_acquisition_v2._item(name) is None
