"""Bounded acquisition for native QR Menu V2. Every candidate has source evidence."""
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

import requests

from app.services import menu_pdf_text
from app.services.menu_analysis import MenuAcquisitionError
from app.services.menu_fetch import _safe_requests_get, _validate_menu_url
from app.services.menu_parse import bounded_json, bounded_soup, bounded_text
from app.services.menu_remote import menu_operation, operation_seconds_remaining

MAX_ITEMS = 160
MAX_HTML = 1_500_000
MAX_DYNAMIC = 600_000
PRICE_NUMBER = r"\d{1,5}(?:[.,]\d{2})?"
CURRENCY = r"US\$|CA\$|A\$|[$£€₺₹]|USD|CAD|EUR|GBP|TRY|TL|AUD|INR"
PRICE = rf"(?:(?:{CURRENCY})\s*{PRICE_NUMBER}|{PRICE_NUMBER}\s*(?:{CURRENCY}))"
PRICE_LINE = re.compile(rf"^(?P<name>.+?)\s+(?P<price>{PRICE})$", re.IGNORECASE)
PRICE_VALUE = re.compile(rf"(?:{PRICE}|{PRICE_NUMBER})", re.IGNORECASE)
MENU_LINK = re.compile(r"menu|menü|speisekarte|menù|carte|carta", re.IGNORECASE)
FOOD_CONTEXT = re.compile(
    r"\b(?:menu|menü|breakfast|brunch|lunch|dinner|appeti[sz]ers?|starters?|mains?|"
    r"desserts?|drinks?|coffees?|pizzas?|salads?|sandwiches|soups?|kahvalt[ıi]|"
    r"tatl[ıi]lar|içecekler|yemekler|carte|speisekarte)\b", re.IGNORECASE)
NON_DISH = re.compile(r"^(?:gift (?:cards?|vouchers?)|opening hours|service charge|reservation deposit|cancellation fee)\b"
                      r"|^(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)$",
                      re.IGNORECASE)
NON_MENU_SECTION = re.compile(r"\b(?:hours|reservations|private events|contact|gift cards)\b",
                              re.IGNORECASE)
IMAGE_PATH = re.compile(r"\.(?:png|jpe?g|webp|gif)$", re.IGNORECASE)
DECIMAL_PRICE = re.compile(r"(?<!\w)\d{1,5}[.,]\d{2}(?!\w)")
DOTTED_PRICE = re.compile(rf"^(?P<name>[^.].*?)\s*\.{2,}\s*(?P<price>{PRICE_NUMBER})$")


def _field(value, limit):
    if not isinstance(value, str):
        return None
    # Never publish invisible controls from external content.
    value = " ".join("".join(
        c for c in value if unicodedata.category(c) not in {"Cf", "Cs"}).split())
    return value[:limit] or None


def _key(name):
    return unicodedata.normalize("NFKC", name).casefold()


def _item(name, category=None, description=None, price=None):
    name = _field(name, 160)
    if not name or NON_DISH.search(name) or not any(c.isalpha() for c in name):
        return None
    price = _field(price, 48)
    if price and not any(character.isdecimal() for character in price):
        price = None
    return {"name": name, "category": _field(category, 80) or "Menu",
            "description": _field(description, 500), "price": price}


def _records(items):
    unique = {}
    count = 0
    for item in items:
        if not item:
            continue
        count += 1
        key = _key(item["name"])
        current = unique.setdefault(key, item)
        # Fill missing facts from compatible duplicate markup. Conflicting
        # prices/descriptions stay with the first listing.
        for field, other in (("price", "description"), ("description", "price")):
            if not current[field] and (not current[other] or not item[other]
                                       or current[other] == item[other]):
                current[field] = item[field]
    return list(unique.values())[:MAX_ITEMS], count


def _structured_tree(document):
    pending = [(document, None)]
    while pending:
        node, category = pending.pop()
        if isinstance(node, list):
            pending.extend((child, category) for child in reversed(node))
            continue
        if not isinstance(node, dict):
            continue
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
                pending.append((node[field], category))


def _json_ld(soup):
    for script in soup.find_all("script", type="application/ld+json", limit=12):
        if script.string:
            try:
                yield from _structured_tree(bounded_json(str(script.string)))
            except ValueError:
                continue


def _html_rows(soup):
    # Prefer menu-specific markup and list rows where the provider keeps a
    # dish, its description and price in separate child tags.
    scope = soup.find("main") or soup.find(attrs={"role": "main"}) or soup
    for tag in scope(["script", "style", "template", "nav", "footer", "header",
                      "noscript", "iframe", "svg", "aside", "form"]):
        tag.decompose()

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
    for tag in scope.find_all((*headings, "li", "tr", "p", "dt", "div")):
        if not tag.parent:
            continue
        lines = list(tag.stripped_strings)
        if not lines or len(lines) > 10:
            continue
        tag_classes = set(tag.get("class", ()))
        if tag.name in headings:
            level = int(tag.name[1])
            heading = " ".join(lines)
            if excluded_heading is not None and level <= excluded_heading:
                excluded_heading = None
            if excluded_heading is None and NON_MENU_SECTION.search(heading):
                excluded_heading = level
            if level == 1:
                menu_heading = bool(FOOD_CONTEXT.search(heading))
            elif level in (2, 3):
                category = heading
            continue
        if excluded_heading is not None:
            continue
        if tag.name in ("li", "div") and tag_classes.intersection(
                {"menu-item", "menuItem", "dish-item", "has-prices"}):
            label = tag.select_one(
                ".menu-item__heading--name, .menu-item__heading, .menu-item-name, "
                ".dish-name, .dish-title, .dish, h3, h4, dt")
            if label:
                desc = tag.select_one(
                    ".menu-item__details--description, .menu-item-description, "
                    ".dish-description")
                price = tag.select_one(
                    ".menu-item__details--price, .menu-item__price, .menu-item-price, "
                    ".dish-price, .prices")
                yield _item(bounded_text(label, 160), category,
                            bounded_text(desc, 500) if desc else None,
                            bounded_text(price, 48).replace("\n", " ") if price else None)
                continue
        if tag.name == "div" and tag.find(("li", "p", "tr", "div", "dt", "h2", "h3", "h4")):
            continue
        if not (menu_heading or FOOD_CONTEXT.search(category or "") or any(
                FOOD_CONTEXT.search(" ".join((parent.get("id", ""), *parent.get("class", ()))))
                for parent in tag.parents if parent is not soup)):
            continue
        if len(lines) >= 3 and re.fullmatch(CURRENCY, lines[-2], re.IGNORECASE):
            joined = f"{lines[-2]}{lines[-1]}"
            if re.fullmatch(PRICE, joined, re.IGNORECASE):
                lines[-2:] = [joined]
        if len(lines) >= 2 and PRICE_VALUE.fullmatch(lines[-1]):
            # An isolated bare number is allowed in a real table/list row.
            if not re.fullmatch(PRICE, lines[-1], re.IGNORECASE) and tag.name not in ("li", "tr"):
                continue
            yield _item(lines[0], category, " ".join(lines[1:-1]), lines[-1])
        elif len(lines) == 1:
            match = PRICE_LINE.fullmatch(lines[0])
            if match:
                yield _item(match["name"], category, price=match["price"])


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


def _links(soup, base):
    pdfs = []
    pages = []
    image_found = False
    for tag in soup.find_all(("a", "img", "embed", "object", "link", "iframe"), limit=400):
        target = tag.get("href") or tag.get("src") or tag.get("data")
        if not target:
            continue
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
        elif (tag.name in ("a", "iframe", "link") and MENU_LINK.search(hint)
              and parsed.netloc == urlsplit(base).netloc
              and (tag.name != "link" or
                   ("alternate" in tag.get("rel", ()) and tag.get("type") == "application/json"))):
            if clean != base:
                pages.append(clean)
    return list(dict.fromkeys(pdfs))[:2], list(dict.fromkeys(pages))[:1], image_found


def _get(url, *, max_bytes=MAX_HTML, pdf=False, seconds=7):
    response = _safe_requests_get(url, timeout=seconds, max_bytes=max_bytes,
                                  max_redirects=3, allow_pdf=pdf, max_seconds=seconds)
    response.raise_for_status()
    return response


def _pdf_text(response):
    if response.headers.get("Content-Type") != "application/pdf":
        return ""
    worker = str(Path(menu_pdf_text.__file__).resolve())
    try:
        result = subprocess.run(
            [sys.executable, worker], input=response.content, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=min(4, operation_seconds_remaining()),
            env={"LANG": "C.UTF-8"}, check=True)
    except (subprocess.SubprocessError, OSError):
        return ""
    return result.stdout[:4 * menu_pdf_text.MAX_TEXT].decode("utf-8", errors="replace")


def _html(response):
    if response.headers.get("Content-Type") not in ("text/html", "application/xhtml+xml",
                                                     "text/plain", "text/csv"):
        return None
    return bounded_soup(response.text)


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


def _structured_and_static(soup):
    # Read scripts first since static extraction removes non-visible markup.
    structured = _records(list(_json_ld(soup)) + list(_microdata(soup)))
    static = _records(_html_rows(soup))
    return static, structured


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


def _prefer_visible(static, structured, url, title):
    # Preserve the richer structured menu when the visible stage only found
    # a partial price list. Never let a smaller JSON-LD sample drop visible rows.
    visible = _scan(static, "static_html", url, title)
    schema = _scan(structured, "structured", url, title)
    if visible and schema:
        visible_quality, schema_quality = visible["quality"], schema["quality"]
        if (schema_quality["item_count"] >= visible_quality["item_count"]
                and schema_quality["score"] > visible_quality["score"]):
            return schema
    return visible or schema


def _wordpress(url, raw_html):
    if not re.search(r"wp-content|wp-json|wordpress", raw_html, re.IGNORECASE):
        return None
    parsed = urlsplit(url)
    slug = parsed.path.rstrip("/").rsplit("/", 1)[-1] or "menu"
    query = urlencode({"slug": slug, "per_page": 1, "_fields": "content"})
    response = _get(f"{parsed.scheme}://{parsed.netloc}/wp-json/wp/v2/pages?{query}",
                    max_bytes=MAX_DYNAMIC, seconds=5)
    if response.headers.get("Content-Type") != "application/json":
        return None
    pages = bounded_json(response.text)
    if isinstance(pages, list) and pages and isinstance(pages[0], dict):
        content = pages[0].get("content")
        if isinstance(content, dict) and isinstance(content.get("rendered"), str):
            return bounded_soup(content["rendered"])
    return None


def _dynamic(url, raw_html, links, title):
    # One public request only. No JS execution, cookies or follow-up discovery.
    try:
        if links:
            response = _get(links[0], max_bytes=MAX_DYNAMIC, seconds=5)
            if response.headers.get("Content-Type") == "application/json":
                records = _records(_structured_tree(bounded_json(response.text)))
                return _scan(records, "dynamic", url, title)
            soup = _html(response)
        else:
            soup = _wordpress(url, raw_html)
        if soup is not None:
            static, structured = _structured_and_static(soup)
            return _scan(static, "dynamic", url, title) or _scan(structured, "dynamic", url, title)
    except (ValueError, requests.RequestException):
        pass
    return None


@menu_operation
def acquire(url):
    parsed, clean, error = _validate_menu_url(url)
    if error or parsed.scheme != "https":
        raise MenuAcquisitionError("URL_INVALID")
    if IMAGE_PATH.search(parsed.path):
        raise MenuAcquisitionError("INSUFFICIENT_DATA", "OCR_SCOPE_UNAVAILABLE")
    try:
        response = _get(clean, max_bytes=menu_pdf_text.MAX_BYTES, pdf=True)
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
    static, structured = _structured_and_static(soup)
    result = _prefer_visible(static, structured, clean, title)
    if result:
        return result
    for pdf in pdfs:
        try:
            resource = _get(pdf, max_bytes=menu_pdf_text.MAX_BYTES, pdf=True, seconds=5)
            result = _scan(_records(_pdf_rows(_pdf_text(resource))), "pdf", clean, title)
        except (ValueError, requests.RequestException):
            continue
        if result:
            return result
    # Public images and scanned PDFs are outside the approved OCR disclosure.
    result = _dynamic(final_url, response.text, pages, title)
    if result:
        return result
    reason = "OCR_SCOPE_UNAVAILABLE" if image_found else "NO_GROUNDED_MENU_ITEMS"
    raise MenuAcquisitionError("INSUFFICIENT_DATA", reason)
