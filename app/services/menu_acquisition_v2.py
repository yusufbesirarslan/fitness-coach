"""Bounded acquisition for native QR Menu V2. Every candidate has source evidence."""
import json
import re
import subprocess
import sys
import time
import unicodedata
from html import unescape
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import requests

from app.services import ai_consent, food_search_vocabulary, menu_pdf_text
from app.services.menu_analysis import MenuAcquisitionError
from app.services.menu_cards import (
    MIN_REPEATED, find_cards, named_dishes, not_a_dish, without_diet_marks)
from app.services.menu_fetch import _safe_requests_get, _validate_menu_url
from app.services.menu_parse import MAX_DEPTH, MAX_NODES, bounded_json, bounded_text, menu_html_soup
from app.services.menu_remote import SCRIPT_MEDIA, menu_operation, operation_seconds_remaining

MAX_ITEMS = 160
MAX_HTML = 1_500_000
MAX_DYNAMIC = 600_000
# An index page that only lists its menu pages may open this many of them.
MAX_MENU_PAGES = 4
MENU_PAGES_SECONDS = 12
LINKED_PAGE_SECONDS = 5
LINKED_PAGE_MIN_SECONDS = 0.5
PRICE_NUMBER = r"(?:\d{1,5}|\d{1,3}(?:[., ]\d{3}){1,2})(?:[.,]\d{1,2})?"
CURRENCY = r"US\$|CA\$|A\$|[$£€₺₹]|USD|CAD|EUR|GBP|TRY|TL|AUD|INR"
PRICE = rf"(?:(?:{CURRENCY})\s*{PRICE_NUMBER}|{PRICE_NUMBER}\s*(?:{CURRENCY}))"
PRICE_LINE = re.compile(rf"^(?P<name>.+?)\s+(?P<price>{PRICE})$", re.IGNORECASE)
PRICE_VALUE = re.compile(rf"(?:{PRICE}|{PRICE_NUMBER})", re.IGNORECASE)
PRICE_PART = rf"(?:{PRICE}|{PRICE_NUMBER})"
PRICE_LABEL = re.compile(
    rf"(?:\+?\s*{PRICE_PART}(?:\s*/\s*{PRICE_PART}){{0,3}}"
    r"|market price|m\.?p\.?|güncel fiyat)", re.IGNORECASE)
# Inside an element the page itself labels as a price.
CARD_PRICE = re.compile(
    rf"(?:(?:from|fiyat|price)\s*:?\s*)?{PRICE_PART}(?:\s*[/|-]\s*{PRICE_PART}){{0,3}}", re.IGNORECASE)
FRAMED_PRICE = re.compile(r"[-–—]{1,3}\s*(\d{1,5}[.,]\d{1,2})\s*[-–—]{1,3}")
URL_HINT = re.compile(r"(?:^|[./_-])(?:qr|menu|menü|carte|speisekarte)|(?:menu|menü|qr)(?:$|[./_-])",
                      re.IGNORECASE)
MENU_LINK = re.compile(r"menu|menü|speisekarte|menù|carte|carta", re.IGNORECASE)
FOOD_CONTEXT = re.compile(
    r"\b(?:menus?|menü(?:ler|müz)?|breakfast|brunch|lunch|dinner|appeti[sz]ers?|starters?|mains?|"
    r"desserts?|drinks?|coffees?|teas?|pizzas?|pastas?|burgers?|salads?|sides?|sandwiches|soups?|"
    r"kahvalt[ıi](?:lar)?|tatl[ıi]lar|içecekler|yemekler|kahveler|çaylar|çorbalar|başlangıçlar|"
    r"mezeler|salatalar|[ıi]zgaralar|makarnalar|burgerler|pizzalar|tostlar|sandviçler|kebaplar|aperatifler|ara s[ıi]caklar|"
    r"dönerler|pideler|dürümler|tavuklar|köfteler|bal[ıi]klar|meşrubatlar|carte|speisekarte)\b", re.IGNORECASE)
SECTION_WORD = re.compile(
    r"menus?|menü(?:ler|müz)?|breakfast|brunch|lunch|dinner|supper|appeti[sz]ers|starters|mains|"
    r"desserts|drinks|beverages|cocktails|wines?|beers|coffees|teas|pizzas|pastas|burgers|salads|"
    r"sides|sandwiches|soups|snacks|specials|christmas|festive|kids|group|dining|all|day|evening|"
    r"and|the|our|set|food|fast|hot|cold|soft|"
    r"kahvaltı|omlet|ana|ara|sıcak|soğuk|taze|ve|özel|[^\W\d_]{3,}(?:lar|ler)", re.IGNORECASE)
NON_DISH = re.compile(r"^(?:gift (?:cards?|vouchers?)|opening hours|service charge|reservation deposit|cancellation fee)\b"
                      r"|^(?:fiyat|price|save|title goes here|menü|menu|monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
                      r"pazartesi|salı|çarşamba|perşembe|cuma|cumartesi|pazar)$"
                      r"|^(?:sepet(?:im|iniz)?|ara toplam|genel toplam|toplam|subtotal|total|kargo|basket|your (?:cart|basket))\b(?:\s*[\[(:].*)?$"
                      r"|^\d+\s*(?:kg|g|gr|lt|l|ml)(?:['’]?[ıi])?$"
                      r"|^(?:kuver|servis ücreti|kargo ücreti|hediye kartı|rezervasyon)\b",
                      re.IGNORECASE)
NON_MENU_SECTION = re.compile(r"\b(?:hours|reservations|private events|contact|gift cards|book a table|rezervasyon|"
                              r"iletişim|çalışma saatleri|hediye kartları)\b",
                              re.IGNORECASE)
# Only for unpriced name lists: a priced menu may sit under "Şube Menüsü" or in
# a page or block named after locations, and must still be read.
BRANCH_SECTION = re.compile(r"\b(?:şube(?:ler)?(?:imiz)?|mağazalar(?:ımız)?|branches|locations|stores)\b",
                            re.IGNORECASE)
IMAGE_PATH = re.compile(r"\.(?:png|jpe?g|webp|gif)$", re.IGNORECASE)
DECIMAL_PRICE = re.compile(r"(?<!\w)\d{1,5}[.,]\d{2}(?!\w)")
PRICE_SENTENCE = re.compile(r"\b(?:for|from|için)$", re.IGNORECASE)
FOOD_PAGE = re.compile(
    r"/(?:food|yiyecek(?:ler)?|yemek(?:ler)?|kategori|category|categories|breakfast|brunch|lunch|"
    r"dinner|a-la-carte|kahvalti|icecek(?:ler)?)(?:[/?-]|$)", re.IGNORECASE)
DRINK_PAGE = re.compile(r"wine|cocktail|drinks?\b|beer|spirits|şarap|sarap|kokteyl|içecek|icecek",
                        re.IGNORECASE)
KIDS_PAGE = re.compile(r"kids|children|çocuk|cocuk", re.IGNORECASE)
DOCUMENT_VIEWERS = {"drive.google.com": ("/viewerng/viewer",),
                    "docs.google.com": ("/viewer", "/gview", "/viewerng/viewer")}
OCCASION_PAGE = re.compile(r"christmas|festive|new.?year|valentine|easter|party|event|catering|"
                           r"group|set.menu|yılbaşı|yilbasi|davet|organizasyon", re.IGNORECASE)
DOTTED_PRICE = re.compile(rf"^(?P<name>[^.].*?)\s*(?:\.{2,}|\s[|·]\s)\s*(?P<price>{PRICE_NUMBER})$")
# `TL 45`, `₺ / 120,00`: price text split away from its dish is never a name.
# `01. TACO RICO`: the list's own numbering. `7 Up` and `3'lü Pizza` keep theirs.
LIST_NUMBER = re.compile(r"^0\d[.)]\s+(?=[^\W\d_])")
EMPTY_PRICE_SLOT = re.compile(r"\s+[-–—]+$")  # "Espresso -" where the price is left blank
FILE_NAME = re.compile(r"\.(?:jpe?g|png|webp|gif|svg|avif|pdf)$", re.IGNORECASE)
PRICE_FRAGMENT = re.compile(rf"(?:{CURRENCY}|[\d.,/+\-–—:()\s])+", re.IGNORECASE)


def _field(value, limit):
    if not isinstance(value, str):
        return None
    # Never publish invisible controls from external content.
    value = " ".join("".join(
        c for c in value if unicodedata.category(c) not in {"Cf", "Cs"}).split())
    return value[:limit] or None


def _key(name):
    text = unicodedata.normalize("NFKC", name).casefold().replace("i\u0307", "i")
    text = re.sub(r"\s*\(\s*\d[\d.,]*\s*(?:k?cal|kkal|kalori)\s*\)", "", text)  # a fact, not the name
    return re.sub(r"\s*[–—]\s*", " - ", text).strip()


def _item(name, category=None, description=None, price=None):
    name = _field(name, 160)
    if name:
        name = EMPTY_PRICE_SLOT.sub("", LIST_NUMBER.sub("", name))
    if name and price and name.endswith(":"):
        name = name[:-1].rstrip()  # "Tavuk Döner: 85 TL"
    if (not name or name.startswith("+") or NON_DISH.search(name) or not_a_dish(name, price)
            or not any(c.isalpha() for c in name) or PRICE_FRAGMENT.fullmatch(name)
            or FILE_NAME.search(name)):
        return None
    description = _field(description, 500)
    if description and (PRICE_FRAGMENT.fullmatch(description) or _key(description) == _key(name)):
        description = None
    price = _field(price, 48)
    if price:
        price = without_diet_marks(
            re.sub(r"^(?:fiyat|price)\s*:\s*", "", price, flags=re.IGNORECASE))
        if not PRICE_LABEL.fullmatch(price):
            price = None
    return {"name": name, "category": _field(category, 80) or "Menu",
            "description": description, "price": price}


def _records(items):
    unique = {}
    count = 0
    for item in items:
        if not item:
            continue
        count += 1
        key = _key(item["name"])
        current = unique.setdefault(key, item)
        if current["category"] == "Menu" and item["category"] != "Menu":
            current["category"] = item["category"]
        # Fill missing facts from compatible duplicate markup. Conflicting
        # prices/descriptions stay with the first listing.
        for field, other in (("price", "description"), ("description", "price")):
            if not current[field] and (not current[other] or not item[other]
                                       or current[other] == item[other]):
                current[field] = item[field]
    found = list(unique.values())
    if _is_index(found):
        return [], count
    # A page with real dishes can still carry a few tiles; a tile is never a dish.
    return [item for item in found if item["price"] or item["description"]
            or not _is_tile(item["name"])][:MAX_ITEMS], count


def _is_tile(name):
    return all(SECTION_WORD.fullmatch(word) for word in re.findall(r"[^\W_]+", name))


def _names_food(name):
    """Whether a word or phrase of the name is in the pinned food vocabulary.

    Whole-phrase lookups only: no typo tolerance, no suggestion, no rewrite.
    """
    vocabulary = food_search_vocabulary.current()
    if vocabulary is None:
        return False
    words = [key for word in re.findall(r"[^\W\d_]+", name)[:10]
             if (key := food_search_vocabulary.normalize(word))]
    return any(vocabulary.lookup_key(" ".join(words[start:start + size]))
               for size in (1, 2, 3) for start in range(len(words) - size + 1))


def _is_index(items):
    """Tiles such as "Breakfast", "Desserts", "Drinks" link to menus. They are not dishes."""
    if not items or any(item["price"] for item in items):
        return False
    return 2 * sum(_is_tile(item["name"]) for item in items) >= len(items)


def _structured_tree(document):
    # Index only explicit JSON-LD graph identities. A reference never fetches
    # a URL and the active path set prevents recursive graph links.
    graphs = document if isinstance(document, list) else [document]
    nodes = {}
    for graph in graphs:
        if isinstance(graph, dict) and isinstance(graph.get("@graph"), list):
            for entry in graph["@graph"]:
                if isinstance(entry, dict) and isinstance(entry.get("@id"), str) and len(entry) > 1:
                    nodes.setdefault(entry["@id"], entry)
    pending = [(document, None, frozenset())]
    entered = 0
    while pending:
        node, category, path = pending.pop()
        entered += 1
        if entered > MAX_NODES:
            return
        if isinstance(node, list):
            pending.extend((child, category, path) for child in reversed(node))
            continue
        if not isinstance(node, dict):
            continue
        ref = node.get("@id")
        if isinstance(ref, str):
            if ref in path:
                continue
            path = path | {ref}
            if len(path) > MAX_DEPTH:
                continue
            if len(node) == 1:
                node = nodes.get(ref, node)
        types = node.get("@type")
        types = types if isinstance(types, list) else [types]
        types = {t.rsplit("/", 1)[-1] for t in types if isinstance(t, str)}
        if "MenuSection" in types:
            category = node.get("name") or category
        if "MenuItem" in types:
            offers = node.get("offers")
            if isinstance(offers, list):
                offers = offers[0] if len(offers) == 1 else None
            price = None
            if isinstance(offers, dict):
                amount, currency = offers.get("price"), offers.get("priceCurrency")
                if type(amount) in (str, int, float) and re.fullmatch(PRICE_NUMBER, str(amount)):
                    price = str(amount)
                    if isinstance(currency, str) and re.fullmatch("[A-Z]{3}", currency):
                        price = f"{price} {currency}"
            yield _item(node.get("name"), category, node.get("description"), price)
        for field in ("@graph", "mainEntity", "hasMenu", "menu", "hasMenuSection", "hasMenuItem"):
            if field in node:
                pending.append((node[field], category, path))


def _json_ld(soup):
    for script in soup.find_all("script", type="application/ld+json", limit=12):
        if script.string:
            try:
                yield from _structured_tree(bounded_json(str(script.string)))
            except ValueError:
                continue


def _is_explicit_card(tag):
    return (tag.has_attr("data-urun-adi") and tag.has_attr("data-urun-fiyati")
            or "product-open-modal" in tag.get("class", ())
            or tag.name == "a" and tag.get("href", "").startswith("/detay/"))


def _explicit_card(tag, category):
    classes = tag.get("class", ())
    if tag.has_attr("data-urun-adi") and tag.has_attr("data-urun-fiyati"):
        return _item(tag["data-urun-adi"], category, tag.get("data-urun-aciklamasi"),
                     tag["data-urun-fiyati"])
    if "product-open-modal" in classes:
        name = tag.select_one(".product-title")
        price = tag.select_one(".fiyat")
        description = tag.select_one(".slider-icerik")
        if name and price:
            return _item(bounded_text(name, 160), category,
                         bounded_text(description, 500) if description else None,
                         bounded_text(price, 48))
    if tag.name == "a" and tag.get("href", "").startswith("/detay/"):
        row = tag.select_one(":scope > .content > .text")
        if row:
            name = row.find(("h3", "h4", "h5", "h6"), recursive=False)
            price = row.find("p", class_="price", recursive=False)
            if name and price and re.fullmatch(PRICE, bounded_text(price, 48), re.IGNORECASE):
                return _item(bounded_text(name, 160), category, price=bounded_text(price, 48))
    return None


def _menu_title(soup):
    return bool(soup.title and MENU_LINK.search(bounded_text(soup.title, 256)))


def _menu_address(url):
    parsed = urlsplit(url)
    return bool(URL_HINT.search(f"{parsed.netloc}{parsed.path}"))


def _has_menu_sections(scope):
    sections = {text for tag in scope.find_all(("h1", "h2", "h3", "h4"), limit=200)
                if (text := bounded_text(tag, 80).casefold()) and FOOD_CONTEXT.search(text)}
    return len(sections) >= 2


def _html_rows(soup, url=""):
    # Prefer menu-specific markup and list rows where the provider keeps a
    # dish, its description and price in separate child tags.
    scope = soup.find("main") or soup.find(attrs={"role": "main"}) or soup
    if scope is not soup and 3 * len(scope.find_all(True)) < len(soup.find_all(True)):
        scope = soup  # a nearly empty landmark: the menu sits outside it
    for tag in scope(["script", "style", "template", "nav", "footer", "header",
                      "noscript", "iframe", "svg", "aside", "form"]):
        tag.decompose()

    menu_title = _menu_title(soup)
    menu_address = _menu_address(url)
    category = None
    menu_heading = False
    excluded_heading = None
    # Explicitly labelled menu cards in collapsed tabs are still menu data.
    # Keep them apart from the generic visible-text heuristic below.
    for tag in scope.select(".menu_item"):
        label = tag.select_one(".menu_item_title")
        if label:
            desc = tag.select_one(".menu_item_ingredients")
            price = tag.select_one(".menu_item_price")
            direct_name = " ".join(str(value).strip() for value in label.find_all(string=True, recursive=False))
            yield _item(direct_name, description=bounded_text(desc, 500) if desc else None,
                        price=bounded_text(price, 48) if price else None)
    for tag in scope.find_all("dt"):
        details = tag.find_next_sibling()
        if details and details.name == "dd" and "has-prices" in details.get("class", ()):
            price = details.select_one(".prices")
            description = details.find("p")
            if price:
                yield _item(bounded_text(tag, 160),
                            description=bounded_text(description, 500) if description else None,
                            price=bounded_text(price, 48))

    for tag in scope.select("[hidden], [aria-hidden='true'], .menu_item"):
        if tag.parent:
            tag.decompose()

    headings = ("h1", "h2", "h3", "h4", "h5", "h6")
    rows = (*headings, "li", "tr", "p", "dt", "div", "a")
    cards = find_cards(scope, CARD_PRICE, menu_page=menu_title or menu_address)
    # An address alone is weak evidence, so it needs a repeated pattern too.
    page_is_menu = (menu_title or _has_menu_sections(scope) or menu_address
                    and len({_key(card.name) for card in cards.values()}) >= MIN_REPEATED)
    for tag in scope.find_all(True):
        card = cards.get(id(tag))
        if not tag.parent or (card is None and tag.name not in rows):
            continue
        if tag.name in headings:
            level = int(tag.name[1])
            heading = _field(bounded_text(tag, 160), 160) or ""
            if excluded_heading is not None and (
                    level <= excluded_heading or FOOD_CONTEXT.search(heading)):
                excluded_heading = None
            if excluded_heading is None and NON_MENU_SECTION.search(heading):
                excluded_heading = level
            if level == 1:
                menu_heading = bool(FOOD_CONTEXT.search(heading))
            elif level in (2, 3):
                category = heading
            continue
        explicit_card = card is not None or (
            tag.name in ("div", "li", "a") and _is_explicit_card(tag))
        if excluded_heading is not None:
            if explicit_card:
                tag.decompose()
            continue
        ancestors = [
            " ".join((parent.get("id", ""), *parent.get("class", ())))
            for parent in tag.parents if parent is not soup
        ]
        menu_context = (menu_heading or FOOD_CONTEXT.search(category or "")
                        or any(FOOD_CONTEXT.search(hint) for hint in ancestors))
        if explicit_card:
            if (page_is_menu or menu_context) and not any(NON_MENU_SECTION.search(
                    hint.replace("-", " ").replace("_", " ")) for hint in ancestors):
                yield (_item(card.name, category if card.sectioned else None,
                             card.description, card.price) if card
                       else _explicit_card(tag, category))
            tag.decompose()
            continue
        if tag.name == "a":
            continue
        lines = list(tag.stripped_strings)
        if not lines or len(lines) > 10:
            continue
        tag_classes = set(tag.get("class", ()))
        if tag.name in ("li", "div") and tag_classes.intersection(
                {"menu-item", "menuItem", "dish-item", "has-prices", "menu-card"}):
            label = tag.select_one(
                ".menu-item__heading--name, .menu-item__heading, .menu-item-name, "
                ".dish-name, .dish-title, .dish, h3, h4, h5, dt")
            if label:
                desc = tag.select_one(
                    ".menu-item__details--description, .menu-item-description, "
                    ".dish-description, .menu-info > p")
                price = tag.select_one(
                    ".menu-item__details--price, .menu-item__price, .menu-item-price, "
                    ".dish-price, .prices, .price")
                yield _item(bounded_text(label, 160), category,
                            bounded_text(desc, 500) if desc else None,
                            bounded_text(price, 48).replace("\n", " ") if price else None)
                continue
        if tag.name == "div" and tag.find(("li", "p", "tr", "div", "dt", "h2", "h3", "h4")):
            continue
        if not menu_context:
            continue
        if len(lines) >= 3 and re.fullmatch(CURRENCY, lines[-2], re.IGNORECASE):
            joined = f"{lines[-2]}{lines[-1]}"
            if re.fullmatch(PRICE, joined, re.IGNORECASE):
                lines[-2:] = [joined]
        framed = FRAMED_PRICE.fullmatch(lines[-1]) if len(lines) >= 2 else None
        if framed and tag.name in ("p", "li", "tr"):
            yield _item(lines[0], category, " ".join(lines[1:-1]), framed[1])
        elif len(lines) >= 2 and PRICE_VALUE.fullmatch(lines[-1]):
            # An isolated bare number is allowed in a real table/list row.
            if not re.fullmatch(PRICE, lines[-1], re.IGNORECASE) and tag.name not in ("li", "tr"):
                continue
            yield _item(lines[0], category, " ".join(lines[1:-1]), lines[-1])
        elif len(lines) == 1:
            match = PRICE_LINE.fullmatch(lines[0])
            if match and not PRICE_SENTENCE.search(match["name"].rstrip()):
                yield _item(match["name"], category, price=match["price"])


def _name_rows(soup, url):
    """Dish names alone on a declared menu page whose other rules found nothing.

    Read within the same landmark as ``_html_rows`` and never in navigation,
    a header, a footer, an aside or a form anywhere on the page.
    """
    if not (_menu_title(soup) or _menu_address(url)):
        return
    for tag in soup(["nav", "footer", "header", "aside", "form"]):
        tag.decompose()
    scope = soup.find("main") or soup.find(attrs={"role": "main"}) or soup
    if scope is not soup and 3 * len(scope.find_all(True)) < len(soup.find_all(True)):
        scope = soup
    for tag, name in named_dishes(scope, CARD_PRICE, _names_food, _is_tile):
        heading = tag.find_previous(("h1", "h2", "h3"))
        heading = _field(bounded_text(heading, 160), 160) if heading and heading is not tag else None
        if heading and (NON_MENU_SECTION.search(heading) or BRANCH_SECTION.search(heading)):
            continue
        yield _item(name, heading if heading and FOOD_CONTEXT.search(heading) else None)


def _pdf_rows(text):
    for raw in text.splitlines():
        line = _field(raw, 640)
        if not line:
            continue
        match = PRICE_LINE.fullmatch(line) or DOTTED_PRICE.fullmatch(line)
        # Most printed menus omit the currency on each row. Require a decimal
        # price or an explicit separator to avoid treating weights as prices.
        if not match:
            match = re.fullmatch(r"(?P<name>.+?)\s+(?P<price>\d{1,4}[.,]\d{2})", line)
        if not match or len(DECIMAL_PRICE.findall(line)) > 1:
            # A merged PDF row or multiple price variants has no safe single
            # name/price assignment. Leave it out rather than join two dishes.
            continue
        name = re.sub(r"(?:[.·]\s*){2,}$", "", match["name"]).rstrip()
        if name and (name[0].islower() or name.startswith((".", "·"))):
            continue
        yield _item(name, price=match["price"])


def _menu_page_rank(clean, hint, base):
    """Order same-origin menu pages: food before drinks, this menu before others."""
    path = urlsplit(clean).path.rstrip("/")
    here = urlsplit(base).path.rstrip("/")
    return (bool(DRINK_PAGE.search(hint)), bool(OCCASION_PAGE.search(hint)),
            not (here and path.startswith(here + "/")))


def _is_food_section(tag):
    """`<a href="/pages/sogukkahveler">Soğuk Kahveler</a>`: the tile names a food section."""
    text = bounded_text(tag, 48).replace("\n", " ")
    return bool(text and _is_tile(text) and FOOD_CONTEXT.search(text))


def _links(soup, base):
    pdfs = []
    pages = []
    scripts = []
    image_found = False
    declared_menu = _menu_title(soup) or _menu_address(base)
    for tag in soup.find_all(("a", "img", "embed", "object", "link", "iframe", "script"), limit=400):
        target = tag.get("href") or tag.get("src") or tag.get("data")
        if not target:
            continue
        target = _viewed_document(target)
        try:
            url = urljoin(base, target)
            parsed, clean, error = _validate_menu_url(url)
        except ValueError:
            continue
        if error or parsed.scheme != "https":
            continue
        hint = " ".join((parsed.path, tag.get("alt", ""), tag.get("title", ""),
                         tag.get_text(" ", strip=True)))
        if parsed.path.lower().endswith(".pdf") or tag.get("type") == "application/pdf":
            if (re.search(r"menu|menü|speisekarte|menù|carte|carta|dinner|lunch|breakfast|brunch",
                          hint, re.IGNORECASE)
                    and not re.search(r"allergen|privacy|accessib|gift.card", hint, re.IGNORECASE)):
                pdfs.append(clean)
        elif IMAGE_PATH.search(parsed.path) and MENU_LINK.search(hint):
            image_found = True
        elif (tag.name in ("a", "iframe", "link")
              and (MENU_LINK.search(hint) or FOOD_PAGE.search(hint)
                   or tag.name == "a" and declared_menu and _is_food_section(tag))
              and parsed.netloc == urlsplit(base).netloc
              and (tag.name != "link" or
                   ("alternate" in tag.get("rel", ()) and tag.get("type") == "application/json"))):
            if clean != base:
                priority = ((False,) if tag.name in ("iframe", "link")
                            else (True, *_menu_page_rank(clean, hint, base)))
                if not NON_MENU_SECTION.search(hint) and not re.search(
                        r"privacy|allergen|gift.card|#|wp-admin", target, re.IGNORECASE):
                    pages.append((priority, clean, False))
        elif (tag.name == "script" and parsed.netloc == urlsplit(base).netloc
              and re.search(r"(?:^|/)menu[-_]data\.js$", parsed.path, re.IGNORECASE)):
            scripts.append(((False,), clean, True))
    ordered = {}
    for _, clean, script in sorted(scripts + pages, key=lambda row: row[0]):
        # A fragment or a language switch is the same page again.
        ordered.setdefault(clean.split("#", 1)[0], script)
    # Food menus before drinks, kids and occasion menus; otherwise page order.
    pdfs = sorted(dict.fromkeys(pdfs), key=lambda clean: (
        bool(DRINK_PAGE.search(clean)), bool(KIDS_PAGE.search(clean) or OCCASION_PAGE.search(clean))))
    return pdfs[:2], list(ordered.items())[:MAX_MENU_PAGES], image_found


def _viewed_document(target):
    """A hosted viewer wrapping a public document links to that document.

    Only the wrapped address is returned; it is validated like any other link
    and the viewer itself is never contacted.
    """
    parsed = urlsplit(target)
    if (parsed.scheme == "https" and parsed.netloc.lower() in DOCUMENT_VIEWERS
            and parsed.path in DOCUMENT_VIEWERS[parsed.netloc.lower()]):
        inner = parse_qs(parsed.query).get("url", [])
        if len(inner) == 1 and inner[0].startswith("https://"):
            return inner[0]
    return target


def _get(url, *, max_bytes=MAX_HTML, pdf=False, seconds=7, dynamic=False, script=False):
    response = _safe_requests_get(url, timeout=seconds, max_bytes=max_bytes,
                                  max_redirects=3, allow_pdf=pdf, max_seconds=seconds,
                                  same_origin_text=dynamic, allow_menu_script=script)
    response.raise_for_status()
    return response


def _pdf_text(response):
    if response.headers.get("Content-Type") != "application/pdf":
        return ""
    with ai_consent.menu_source_dispatch(media_scope=ai_consent.MENU_DOCUMENT_SCOPE):
        return _run_pdf_worker(response.content)


def _ocr_rows(image_bytes, content_type):
    """Dormant OCR adapter. The currently published QR grant has no OCR scope."""
    from app.services import menu_ocr

    with ai_consent.menu_source_dispatch(media_scope=ai_consent.MENU_OCR_SCOPE):
        text = menu_ocr._extract_text_from_image(image_bytes, content_type)
    return list(_pdf_rows(text))


def _run_pdf_worker(content):
    worker = str(Path(menu_pdf_text.__file__).resolve())
    try:
        result = subprocess.run(
            [sys.executable, worker], input=content, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=min(4, operation_seconds_remaining()),
            env={"LANG": "C.UTF-8"}, check=True)
    except (subprocess.SubprocessError, OSError):
        return ""
    return result.stdout[:4 * menu_pdf_text.MAX_TEXT].decode("utf-8", errors="replace")


def _html(response):
    if response.headers.get("Content-Type") not in ("text/html", "application/xhtml+xml",
                                                     "text/plain", "text/csv"):
        return None
    return menu_html_soup(response.text)


def _microdata(soup):
    def value(node, name):
        field = node.find(attrs={"itemprop": name})
        return (field.get("content") or bounded_text(field, 500)) if field else None

    for node in soup.find_all(attrs={"itemscope": True, "itemtype": True}, limit=MAX_ITEMS):
        if node["itemtype"].rsplit("/", 1)[-1] != "MenuItem":
            continue
        amount = value(node, "price")
        currency = value(node, "priceCurrency")
        if amount and not PRICE_VALUE.fullmatch(amount):
            amount = None
        if amount and currency and re.fullmatch("[A-Z]{3}", currency):
            amount = f"{amount} {currency}"
        yield _item(value(node, "name"), description=value(node, "description"), price=amount)


def _structured_and_static(soup, url=""):
    # Read scripts first since static extraction removes non-visible markup.
    structured = _records(list(_json_ld(soup)) + list(_microdata(soup)))
    static = _records(_html_rows(soup, url))
    return static, structured


# -- Page state published as data (Next.js and similar) ---------------------------
_STATE_NAMES = ("name", "title", "productName", "itemName", "adi", "urunAdi", "baslik")
_STATE_DESCRIPTIONS = ("description", "shortDescription", "desc", "aciklama", "ingredients", "icerik")
_STATE_PRICES = ("price", "fiyat", "basePrice", "unitPrice", "displayPrice")
# A name alone is navigation, and a name with a price is also a gift wreath or a
# T-shirt. Only a food fact makes a record a dish.
_STATE_EVIDENCE = re.compile(
    r"k?cal(?:orie)?s?|nutrition\w*|nutritionals|allergens?|"
    r"ingredients|icerik|suitablefor\w+", re.IGNORECASE)
_STATE_FOREIGN = re.compile(r"address|latitude|phone|email|author|published|postcode|openinghours",
                            re.IGNORECASE)
_TEXT_ROW = re.compile(rb"\n?[0-9a-f]{1,6}:T([0-9a-f]{1,6}),")
MAX_STATE_NODES = 200_000
MIN_STATE_ITEMS = 4


def _state_documents(html):
    """JSON the page ships for its own hydration. Parsed as data, never executed."""
    start = html.find('id="__NEXT_DATA__"')
    if start >= 0:
        begin = html.find(">", start) + 1
        end = html.find("</script>", begin)
        if begin and end > begin:
            yield html[begin:end]
    marker, offset, chunks = "self.__next_f.push([1,", 0, []
    while (begin := html.find(marker, offset)) >= 0:
        begin += len(marker)
        end = html.find("])</script>", begin)
        if end < 0:
            break
        offset = end
        literal = html[begin:end].strip()
        if not literal.startswith('"'):
            continue    # only a string row is state text; never decode a structure here
        try:
            chunk = json.loads(literal)
        except (ValueError, RecursionError):
            continue
        if isinstance(chunk, str):
            chunks.append(chunk)
    # Rows are `id:value\n`, or `id:T<hex byte length>,text` with no newline.
    stream, position = "".join(chunks).encode("utf-8", "replace"), 0
    while position < len(stream):
        if text := _TEXT_ROW.match(stream, position):
            position = text.end() + int(text[1], 16)
            continue
        end = stream.find(b"\n", position)
        end = len(stream) if end < 0 else end
        key, _, value = stream[position:end].partition(b":")
        if len(key) <= 8 and value[:1] in (b"[", b"{") and len(value) > 200:
            yield value.decode("utf-8", "replace")
        position = end + 1


def _state_price(value):
    # A bare integer may be minor units (375 for $3.75), so it states no price.
    if isinstance(value, str):
        return value if PRICE_VALUE.fullmatch(value.strip()) and not value.strip().isdigit() else None
    return f"{value:.2f}" if isinstance(value, float) and value > 0 else None


def _state_item(node):
    keys = {key for key, value in node.items() if value not in (None, "", [], {})}
    if (not any(_STATE_EVIDENCE.fullmatch(key) for key in keys)
            or any(_STATE_FOREIGN.search(key) for key in keys)):
        return None
    text = [next((node[key] for key in choices if isinstance(node.get(key), str)
                  and node[key].strip() and not node[key].startswith("$")), None)
            for choices in (_STATE_NAMES, _STATE_DESCRIPTIONS)]
    if text[0] is None or len(text[0]) > 120:
        return None
    plain = [re.sub(r"<[^<>]{0,200}>", "", value) if value else None for value in text]
    price = next((found for key in _STATE_PRICES if (found := _state_price(node.get(key)))), None)
    return _item(unescape(plain[0]), None, unescape(plain[1]) if plain[1] else None, price)


def _state_records(html):
    """Dish records from published page state: sibling lists of evidenced dishes."""
    found = []
    budget = MAX_STATE_NODES
    for text in _state_documents(html):
        try:
            pending = [bounded_json(text, max_nodes=budget)]
        except (ValueError, RecursionError):
            continue
        while pending and budget > 0:
            node = pending.pop()
            budget -= 1
            if isinstance(node, dict):
                pending.extend(reversed([v for v in node.values() if isinstance(v, (dict, list))]))
            else:
                rows = [row for row in node if isinstance(row, dict)]
                items = [item for row in rows if (item := _state_item(row))]
                if items and (len(items) >= MIN_STATE_ITEMS or 2 * len(items) >= len(rows)):
                    found.extend(items)
                else:
                    pending.extend(reversed([v for v in node if isinstance(v, (dict, list))]))
    return found if len({_key(item["name"]) for item in found}) >= MIN_STATE_ITEMS else []


def _scan(records, kind, url, title):
    items, seen = records
    if len(items) < 2:
        return None
    prices = sum(bool(i["price"]) for i in items)
    descriptions = sum(bool(i["description"]) for i in items)
    duplicates = max(0, seen - len(items)) if len(items) < MAX_ITEMS else 0
    duplicate_ratio = duplicates / seen
    price_coverage = prices / len(items)
    description_coverage = descriptions / len(items)
    score = ((0.5 * min(1, len(items) / 8) + 0.25 * price_coverage
              + 0.25 * description_coverage) * (1 - 0.2 * duplicate_ratio))
    return {"title": title, "source_url": url, "menu_source": "web_scraper",
            "source_kind": kind, "items": items,
            "body_text": "\n".join(item["name"] for item in items),
            "quality": {"status": "usable", "score": round(score, 3),
                        "item_count": len(items),
                        "price_coverage": round(price_coverage, 3),
                        "name_coverage": 1.0,
                        "description_coverage": round(description_coverage, 3),
                        "duplicate_ratio": round(duplicate_ratio, 3)}}


def _with_state(static, structured, soup, html, url):
    """Published page state, only for a menu page with no readable menu of its own."""
    if static[0] or structured[0] or not (_menu_title(soup) or _menu_address(url)):
        return structured
    return _records(_state_records(html))


def _prefer_visible(static, structured, url, title):
    # Explicit MenuItem entries can be more complete than visible rows on
    # tabbed menus. Conversely, keep visible rows over a smaller schema sample.
    visible = _scan(static, "static_html", url, title)
    schema = _scan(structured, "structured", url, title)
    if visible and schema:
        visible_quality, schema_quality = visible["quality"], schema["quality"]
        if (schema_quality["item_count"] > visible_quality["item_count"]
                or (schema_quality["item_count"] == visible_quality["item_count"]
                    and schema_quality["score"] >= visible_quality["score"])):
            return schema
    return visible or schema


def _wordpress(url, raw_html):
    if not re.search(r"wp-content|wp-json|wordpress", raw_html, re.IGNORECASE):
        return None
    parsed = urlsplit(url)
    slug = parsed.path.rstrip("/").rsplit("/", 1)[-1] or "menu"
    query = urlencode({"slug": slug, "per_page": 1, "_fields": "content"})
    response = _get(f"{parsed.scheme}://{parsed.netloc}/wp-json/wp/v2/pages?{query}",
                    max_bytes=MAX_DYNAMIC, seconds=5, dynamic=True)
    if response.headers.get("Content-Type") != "application/json":
        return None
    pages = bounded_json(response.text)
    if isinstance(pages, list) and pages and isinstance(pages[0], dict):
        content = pages[0].get("content")
        if isinstance(content, dict) and isinstance(content.get("rendered"), str):
            return menu_html_soup(content["rendered"])
    return None


_SCRIPT_ASSIGNMENT = re.compile(r"(?:const|let|var)\s+MENU_DATA\s*=\s*")
_SCRIPT_TOKEN = re.compile(
    r'(?P<string>"(?:[^"\\]|\\.)*")|(?P<identifier>[A-Za-z_$][\w$]*)'
    r'|(?P<literal>-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|[][{}:,])|(?P<space>\s+)')
_SCRIPT_KEY_END = re.compile(r'\s*:')


def _data_literal(text):
    """Project a fixed initializer to JSON, scanning each token once."""
    parts = []
    offset = 0
    while offset < len(text):
        if text.startswith("//", offset):
            end = text.find("\n", offset + 2)
            offset = len(text) if end < 0 else end + 1
            parts.append(" ")
            continue
        if text.startswith("/*", offset):
            end = text.find("*/", offset + 2)
            if end < 0:
                raise ValueError("MENU_SCRIPT_INVALID")
            offset = end + 2
            parts.append(" ")
            continue
        token = _SCRIPT_TOKEN.match(text, offset)
        if token is None:
            raise ValueError("MENU_SCRIPT_INVALID")
        value = token[0]
        offset = token.end()
        if token["identifier"]:
            if _SCRIPT_KEY_END.match(text, offset):
                value = json.dumps(value)
            elif value not in {"true", "false", "null"}:
                raise ValueError("MENU_SCRIPT_INVALID")
        parts.append(value)
        if len(parts) > MAX_NODES * 4:
            raise ValueError("MENU_PARSE_LIMIT")
    return "".join(parts)


def _script_records(text):
    """Read one static data initializer. No evaluation, imports or script execution."""
    text = text.lstrip()
    if text.startswith("/*"):
        end = text.find("*/", 2)
        if end < 0:
            return
        text = text[end + 2:].lstrip()
    match = _SCRIPT_ASSIGNMENT.match(text)
    if not match:
        return
    literal = text[match.end():].rstrip().removesuffix(";").rstrip()
    if not literal.startswith("{") or not literal.endswith("}"):
        return
    document = bounded_json(_data_literal(literal))
    if not isinstance(document, dict) or not isinstance(document.get("categories"), list):
        return
    categories = {row["id"]: row.get("name") for row in document["categories"]
                  if isinstance(row, dict) and isinstance(row.get("id"), str)}
    items = document.get("items")
    if not isinstance(items, list):
        return
    for row in items:
        if not isinstance(row, dict) or not isinstance(row.get("categoryId"), str):
            continue
        category = categories.get(row["categoryId"])
        price = row.get("price")
        if category and type(price) in (str, int, float):
            yield _item(row.get("title"), category, row.get("description"), str(price))


def _linked_records(target, script, seconds=LINKED_PAGE_SECONDS, documents=None, names=None):
    """Items of one same-origin linked source. No JS execution and no cookies.

    ``documents`` collects the menu PDFs this page links to. Nothing here
    opens them: the caller decides under the document scope. ``names``
    collects name-only dishes, which count only when nothing better exists.
    """
    response = _get(target, max_bytes=MAX_DYNAMIC if script else MAX_HTML, seconds=seconds,
                    dynamic=True, script=script)
    media = response.headers.get("Content-Type")
    if script:
        return list(_script_records(response.text)) if media in SCRIPT_MEDIA else []
    if media == "application/json":
        return list(_structured_tree(bounded_json(response.text)))
    soup = _html(response)
    if soup is None:
        return []
    address = response.url or target
    if documents is not None:
        documents.extend(_links(soup, address)[0])  # reads only; the soup is unchanged
    static, structured = _structured_and_static(soup, address)
    structured = _with_state(static, structured, soup, response.text, address)
    if names is not None and not static[0] and not structured[0]:
        names.extend(_name_rows(soup, address))
    return static[0] if len(static[0]) >= len(structured[0]) else structured[0]


def _dynamic(url, raw_html, links, title, documents=None, names=None):
    """Read the sources the page itself links to. One level, no further discovery.

    Menu PDFs found on those pages go to ``documents``; they are not opened here.
    Name-only dishes go to ``names``.
    """
    if not links:
        try:
            soup = _wordpress(url, raw_html)
        except (ValueError, requests.RequestException):
            return None
        if soup is None:
            return None
        static, structured = _structured_and_static(soup, url)
        return _scan(static, "dynamic", url, title) or _scan(structured, "dynamic", url, title)
    found = []
    deadline = time.monotonic() + MENU_PAGES_SECONDS
    for target, script in links:
        # Every request also draws on the shared operation budget. A page gets
        # what is left of the phase, never more, so the phase ends on time.
        left = min(LINKED_PAGE_SECONDS, deadline - time.monotonic())
        if left < LINKED_PAGE_MIN_SECONDS or len(found) >= MAX_ITEMS:
            break
        try:
            found.extend(_linked_records(
                target, script, left, documents=documents, names=names))
        except (ValueError, requests.RequestException):
            continue
    return _scan(_records(found), "dynamic", url, title)


@menu_operation
def acquire(url):
    parsed, clean, error = _validate_menu_url(url)
    if error or parsed.scheme != "https":
        raise MenuAcquisitionError("URL_INVALID")
    pdf_allowed = ai_consent.menu_media_available(ai_consent.MENU_DOCUMENT_SCOPE)
    if parsed.path.lower().endswith(".pdf") and not pdf_allowed:
        raise MenuAcquisitionError("INSUFFICIENT_DATA", "PDF_SCOPE_UNAVAILABLE")
    if IMAGE_PATH.search(parsed.path):
        raise MenuAcquisitionError("INSUFFICIENT_DATA", "OCR_SCOPE_UNAVAILABLE")
    try:
        response = _get(clean, max_bytes=menu_pdf_text.MAX_BYTES, pdf=pdf_allowed)
        if response.headers.get("Content-Type") == "application/pdf":
            result = _scan(_records(_pdf_rows(_pdf_text(response))), "pdf", clean, None)
            if result:
                return result
            raise MenuAcquisitionError("INSUFFICIENT_DATA", "PDF_TEXT_UNREADABLE")
        soup = _html(response)
    except ValueError as exc:
        raise MenuAcquisitionError("FETCH_REJECTED", str(exc)) from None
    except requests.Timeout:
        raise MenuAcquisitionError("TIMEOUT") from None
    except requests.RequestException as exc:
        status = getattr(exc.response, "status_code", None)
        raise MenuAcquisitionError("CONNECTION", upstream_status=status) from None
    if soup is None:
        raise MenuAcquisitionError("UNSUPPORTED_TYPE")
    final_url = response.url or clean
    title = _field(bounded_text(soup.title, 256), 256) if soup.title else None
    pdfs, pages, image_found = _links(soup, final_url)
    static, structured = _structured_and_static(soup, final_url)
    structured = _with_state(static, structured, soup, response.text, final_url)
    result = _prefer_visible(static, structured, clean, title)
    if result:
        return result
    for pdf in pdfs if pdf_allowed else ():
        try:
            resource = _get(pdf, max_bytes=menu_pdf_text.MAX_BYTES, pdf=True, seconds=5)
            result = _scan(_records(_pdf_rows(_pdf_text(resource))), "pdf", clean, title)
        except (ValueError, requests.RequestException):
            continue
        if result:
            return result
    # Public images and scanned PDFs are outside the approved OCR disclosure.
    linked_pdfs, linked_names = [], []
    result = _dynamic(final_url, response.text, pages, title, linked_pdfs, linked_names)
    if result:
        return result
    linked_pdfs = [pdf for pdf in dict.fromkeys(linked_pdfs) if pdf not in pdfs][:2]
    for pdf in linked_pdfs if pdf_allowed else ():
        if operation_seconds_remaining() < LINKED_PAGE_MIN_SECONDS:
            break
        try:
            resource = _get(pdf, max_bytes=menu_pdf_text.MAX_BYTES, pdf=True,
                            seconds=min(5, operation_seconds_remaining()))
            result = _scan(_records(_pdf_rows(_pdf_text(resource))), "pdf", clean, title)
        except (ValueError, requests.RequestException):
            continue
        if result:
            return result
    pdfs = pdfs or linked_pdfs
    if not pdfs:  # a linked document is the real menu; names beside it are a teaser
        names = list(_name_rows(soup, final_url)) + linked_names
        result = _scan(_records(names), "dynamic" if linked_names else "static_html", clean, title)
        if result:
            return result
    if pdfs and not pdf_allowed:
        reason = "PDF_SCOPE_UNAVAILABLE"
    elif image_found:
        reason = "OCR_SCOPE_UNAVAILABLE"
    else:
        reason = "NO_GROUNDED_MENU_ITEMS"
    raise MenuAcquisitionError("INSUFFICIENT_DATA", reason)
