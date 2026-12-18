"""Find dish cards in remote menu HTML from generic markup evidence.

No site adapters. A card is anchored on something only a dish carries (a
labelled price or a stated calorie value) or on menu-item markup that repeats
down the page. The name must be unambiguous: an anchor with two possible names
produces nothing. Pure: no network, no Flask, no model. The caller still owns
menu context, excluded sections and the item cap.
"""
import re
from dataclasses import dataclass
from itertools import islice

from bs4 import Tag

from app.services.menu_parse import bounded_text

PRICE_TOKENS = frozenset({"price", "prices", "pricing", "fiyat", "fiyati", "fiyatı",
                          "fiyatlar", "preis", "prix", "prezzo", "precio"})
NAME_TOKENS = frozenset({"name", "title", "heading", "adi", "adı", "isim", "ismi",
                         "baslik", "başlık", "baslık"})
DESCRIPTION_TOKENS = frozenset({"description", "desc", "descr", "aciklama", "açıklama",
                                "aciklamasi", "icerik", "içerik", "ingredients", "details"})
# "item" alone is not here: suppliers and news use `item-content` cards too.
_FOOD_TOKENS = frozenset({"menu", "dish", "food", "product", "meal", "drink", "urun",
                          "ürün", "yemek"})
_CARD_TOKENS = frozenset({"item", "card", "kart", "tile", "box", "block", "content", "dish"})
_HEADINGS = frozenset({"h2", "h3", "h4", "h5", "h6", "dt"})
_KCAL = re.compile(r"\(?\s*\d[\d.,]{0,6}\s*(?:k?cals?|kkal|kalori)\b\.?\s*\)?", re.IGNORECASE)
_CURRENCY = re.compile(r"[$£€₺₹]|\b(?:USD|CAD|EUR|GBP|TRY|TL|AUD|INR)\b", re.IGNORECASE)
_LABELLED_PRICE = re.compile(r"[$£€₺₹]\s*\d")
_LOOSE_PRICE = re.compile(r"[$£€₺₹]\s*\d|\d[.,]\d{1,2}(?!\w)")
# `<p><strong>Fiyat:</strong> 70.00 TL</p>`: the page labels the price in words.
_PRICE_WORD = re.compile(r"(?:fiyat[ıi]?|price)\s*:\s*", re.IGNORECASE)
_INLINE = frozenset({"strong", "b", "span", "em", "i", "small"})
# `Puan: 4.5 (12 oy)`, `Kalori: 250`: a rating or nutrition fact is never a name.
_FACT = re.compile(
    r"(?:puan|oy|yorum|de[ğg]erlendirme|rating|score|reviews?|votes?|kalori|calories|enerji|energy|"
    r"gramaj|gram|a[ğg][ıi]rl[ıi]k|weight|porsiyon|servings?|protein|karbonhidrat|carbs?|ya[ğg]|fat|"
    r"stok|stock|kod|code|s[üu]re)\s*:\s*[\d.,]+(?:\s*\([^()]{0,24}\))?", re.IGNORECASE)
# `Lahmacun: 85`: the dish is named; a number without a currency is not read as its price.
_NAME_NUMBER = re.compile(r"(?P<name>.*[^\W\d_][^:]*?)\s*:\s*\d[\d.,]{0,8}")
# A line that continues the dish above it is not a name of its own.
CONTINUATION = re.compile(r"(?:with|and|or|add|extra toppings?|ekstra malzeme|served (?:with|on|in)|includes?|ile|ve|veya|yanında)\b|.*:$", re.IGNORECASE)
# "Only overdress on Sundays." is a section slogan; "Dr. Pepper" is not.
_SENTENCE = re.compile(r"(?:\S+\s+){2,}\S*[^\W\d_]{3}[.!]$")
# Portion labels that sit beside a price and never name a dish.
_SIZE = re.compile(
    r"(?:x?[sml]|xl|small|medium|regular|large|single|double|half|full|glass|bottle|cup|"
    r"k[üu]ç[üu]k|orta|b[üu]y[üu]k|tek|duble|yar[ıi]m|tam|porsiyon|bardak|şişe|kadeh|"
    r"\d+(?:[.,]\d+)?\s*(?:ml|cl|l|g|gr|kg|oz|cm|\"|″|adet|pcs?|ki[şs]ilik))\.?:?", re.IGNORECASE)
_DIET = re.compile(r"(?:\s*[,/|·]?\s*[(\[]?(?:veo|vgo|gfo|vg|ve|gf|df|nf|v|n)[)\]]?){1,4}$",
                   re.IGNORECASE)
MAX_CLIMB = 6
MAX_CARD_NODES = 80
MAX_VARIANTS = 4
MIN_REPEATED = 4
MIN_LISTED = 6
MIN_NAMED = 8
MAX_NAMED = 400


def not_a_dish(name, price):
    """Text that only looks like a name: a size, a continuation, a slogan, a price."""
    return bool(CONTINUATION.match(name) or _SIZE.fullmatch(name)
                or not price and (_SENTENCE.match(name) or _LABELLED_PRICE.search(name)))


def _worded_price(tag, price_pattern):
    """`Fiyat: 70.00 TL` with only inline markup inside: a labelled price."""
    if tag.name not in ("p", "div", "span", "li") or any(
            child.name not in _INLINE or child.find(True) for child in tag.find_all(True, recursive=False)):
        return None
    text = _flat(tag, 64)
    label = _PRICE_WORD.match(text)
    if not label:
        return None
    price = without_diet_marks(text[label.end():])
    return price if _CURRENCY.search(price) and price_pattern.fullmatch(price) else None


@dataclass
class Card:
    root: Tag  # also keeps the identity used as the result key alive
    name: str
    description: "str | None" = None
    price: "str | None" = None
    sectioned: bool = True  # False: headings on this page are dishes, not sections


def tokens(tag):
    result = set()
    for value in tag.get("class", ()):
        for part in re.split(r"[-_]+|(?<=[a-z])(?=[A-Z])", value[:80]):
            if part:
                result.add(part.lower())
    return result


def without_diet_marks(text):
    """`10.95 ve` and `12 (gf)` are a price with a dietary mark."""
    stripped = _DIET.sub("", text).strip()
    return stripped if any(c.isdigit() for c in stripped) else text


def _flat(tag, limit):
    return " ".join(bounded_text(tag, limit).split())


def _inside(node, marked, stop=None):
    """Whether a marked tag encloses ``node`` (below ``stop``). Identity only."""
    for parent in node.parents:
        if parent is stop:
            return False
        if id(parent) in marked:
            return True
    return False


def _members(root):
    """Descendants of a card-sized root, or None when it is too big to be one."""
    found = list(islice(root.descendants, MAX_CARD_NODES + 1))
    return found if len(found) <= MAX_CARD_NODES else None


def _letters(text):
    return sum(c.isalpha() for c in text)


def _is_label(text, price_pattern):
    return (not text or _letters(text) < 2 or _SIZE.fullmatch(text) or CONTINUATION.match(text)
            or _KCAL.fullmatch(text) or price_pattern.fullmatch(text) or _FACT.fullmatch(text))


def _ingredient_list(text):
    # "cheese, olives, tomato" describes a dish. An address, a phone number or
    # an event teaser carries digits or no list.
    return "," in text and not any(c.isdigit() for c in text)


def _following_text(heading, block, taken):
    """The first text after ``block`` in reading order, unless a heading or a card comes first."""
    tail = block
    for tail in block.descendants:  # the caller bounds the block to MAX_CARD_NODES
        pass
    for node in islice(tail.next_elements, MAX_CARD_NODES):
        if isinstance(node, Tag):
            if node.name in _HEADINGS or node.name in ("h1", "a", "button") or id(node) in taken:
                return None
            continue
        text = " ".join(node.split())
        if text:
            parent = node.parent
            if parent.name not in ("p", "div", "span") or _inside(node, taken):
                return None
            return _flat(parent, 500)
    return None


def _listed_dishes(scope, taken, price_pattern):
    """Unlabelled `heading + ingredient list` blocks that repeat down a menu page."""
    groups = {}
    for heading in scope.find_all(sorted(_HEADINGS)):
        name = _flat(heading, 200)
        numbered = None if _is_label(name, price_pattern) else _NAME_NUMBER.fullmatch(name)
        if numbered:
            name = numbered.group("name")
        if (_is_label(name, price_pattern) or len(name) > 80 or "," in name
                or id(heading) in taken or _inside(heading, taken)):
            continue
        alone = None  # the largest block that holds this heading and no other text
        for depth, root in enumerate(heading.parents):
            if root is scope or depth >= MAX_CLIMB or root.name in ("body", "html", "main"):
                break
            nodes = _members(root)
            if nodes is None:
                break
            rest = " ".join(
                " ".join(node.split()) for node in nodes
                if not isinstance(node, Tag) and node.strip()
                and not any(parent is heading for parent in node.parents))
            if rest:
                others = sum(isinstance(node, Tag) and node.name in _HEADINGS
                             and node is not heading and len(_flat(node, 80)) < 60
                             and "," not in _flat(node, 80) for node in nodes)
                if not others and not any(id(node) in taken for node in nodes):
                    groups.setdefault((heading.name, depth, root.name), []).append(
                        Card(root, name, rest[:500], sectioned=False))
                    alone = None
                break
            alone = root
        if alone is not None and (text := _following_text(heading, alone, taken)):
            # Page builders put the dish title and its ingredients in sibling widgets.
            groups.setdefault((heading.name, "next", alone.name), []).append(
                Card(alone, name, text, sectioned=False))
    return [row for key, rows in groups.items()
            if len({row.name.casefold() for row in rows}) >= MIN_LISTED
            # Text outside the block is weaker evidence: dishes differ in their
            # ingredients, while a role or an area line repeats.
            and (key[1] != "next"
                 or 5 * len({row.description.casefold() for row in rows}) >= 4 * len(rows))
            and 2 * sum(_ingredient_list(row.description) for row in rows) >= len(rows)
            for row in rows if _ingredient_list(row.description)]


def named_dishes(scope, price_pattern, is_food, is_section):
    """``[(tag, name)]``: dish names alone, repeated in one markup pattern.

    The last resort for a menu page with no price, description or calories.
    Navigation, branches and staff repeat in the same way, so the names must
    read as food. One section tile makes the list navigation, a stated price
    belongs to the other rules, and numbers in most names are retail packs.
    """
    groups = {}
    for tag in scope.find_all(True):
        if tag.find(True) or tag.name in ("option", "button", "label", "time", "address"):
            continue
        text = _flat(tag, 81)
        if _letters(text) < 2:
            continue
        key = tuple((node.name, tuple(node.get("class", ()))) for node in (tag, tag.parent))
        rows = groups.setdefault(key, [])
        if len(rows) < MAX_NAMED:
            rows.append((tag, text))
    found = []
    for rows in groups.values():
        names = [(tag, text) for tag, text in rows
                 if len(text) <= 60 and "," not in text and not _is_label(text, price_pattern)]
        distinct = {text.casefold(): text for _, text in names}.values()
        if (len(distinct) >= MIN_NAMED and 5 * len(names) >= 4 * len(rows)
                and not any(is_section(text) or _LOOSE_PRICE.search(text) or _CURRENCY.search(text)
                            for text in distinct)
                and 3 * sum(any(c.isdigit() for c in text) for text in distinct) <= len(distinct)
                and 5 * sum(is_food(text) for text in _varying(distinct)) >= 2 * len(distinct)):
            found.extend(names)
    return found


def _varying(names):
    """Each name without the words every name in the list shares at its start or end.

    "Kahve Dünyası Kadıköy", "Kahve Dünyası Moda" are branches of one brand:
    the food word is in the shared part, and what varies is a district.
    """
    words = [text.split() for text in names]  # compared case-blind, returned as written
    lead = 0
    while (all(len(w) > lead for w in words)
           and len({w[lead].casefold() for w in words}) == 1):
        lead += 1
    tail = 0
    while (all(len(w) > lead + tail for w in words)
           and len({w[-1 - tail].casefold() for w in words}) == 1):
        tail += 1
    return [" ".join(w[lead:len(w) - tail]) for w in words]


def find_cards(scope, price_pattern, *, menu_page=False):
    """Return ``{id(root tag): Card}``; ``price_pattern`` is the caller's price policy.

    ``menu_page`` (the page's own title or address says it is a menu) also
    admits unlabelled heading-and-ingredients blocks.
    """
    names, descriptions, anchors, containers = {}, {}, {}, []
    for tag in scope.find_all(True):
        kinds = tokens(tag)
        if kinds & PRICE_TOKENS and not _inside(tag, anchors):
            text = without_diet_marks(_flat(tag, 64))
            if price_pattern.fullmatch(text):
                anchors[id(tag)] = (tag, text)
                continue
        if not _inside(tag, anchors):
            if not tag.find(True):
                text = _flat(tag, 40)
                if _CURRENCY.search(text) and price_pattern.fullmatch(without_diet_marks(text)):
                    # A whole element that is only `$3.75` needs no class name.
                    anchors[id(tag)] = (tag, without_diet_marks(text))
                    continue
                if _KCAL.fullmatch(text):
                    anchors[id(tag)] = (tag, None)
                    continue
            text = _worded_price(tag, price_pattern)
            if text:
                anchors[id(tag)] = (tag, text)
                continue
            if tag.name in _HEADINGS or kinds & NAME_TOKENS:
                names[id(tag)] = tag
            if kinds & DESCRIPTION_TOKENS:
                descriptions[id(tag)] = tag
        # Two different words: `menu-item`, `product-card`. Not `item-title`.
        subject = kinds & (_FOOD_TOKENS | PRICE_TOKENS)
        if (subject and kinds & _CARD_TOKENS and len(subject | (kinds & _CARD_TOKENS)) > 1
                and not kinds & (NAME_TOKENS | DESCRIPTION_TOKENS)):
            containers.append(tag)

    def label(tag):
        # Own text only: a price or calorie node nested in the title is a fact
        # about the dish, not part of its name.
        text = " ".join(
            part for value in islice(tag.strings, 40) if (part := " ".join(value.split()))
            and not _inside(value, anchors, tag.parent)
            and not _inside(value, descriptions, tag))[:200]
        return None if _is_label(text, price_pattern) else text

    def names_in(nodes, root):
        # A wrapper such as `item-heading` gives way to the name inside it.
        tags = [(node, text) for node in nodes if id(node) in names
                and not _inside(node, descriptions, root) and (text := label(node))]
        wrappers = {id(parent) for node, _ in tags for parent in node.parents}
        return list({text.casefold(): text for node, text in tags
                     if id(node) not in wrappers}.values())

    def anchors_in(nodes):
        return [anchors[id(node)] for node in nodes if id(node) in anchors]

    def describe(nodes, root, name):
        for wanted in (lambda node: id(node) in descriptions,
                       lambda node: node.name in ("p", "small") and id(node) not in names
                       and id(node) not in anchors
                       and not _inside(node, names, root)
                       and not _inside(node, anchors, root)):
            for node in nodes:
                if isinstance(node, Tag) and wanted(node):
                    text = _flat(node, 500)
                    if (_letters(text) > 2 and text.casefold() != name.casefold()
                            and not _is_label(text, price_pattern)):
                        return text
        return None

    cards = {}

    def add(root, nodes, name):
        # Every price of one card belongs to that card; more than a few means
        # the root is a list, not a dish.
        prices = list(dict.fromkeys(price for _, price in anchors_in(nodes) if price))
        if len(prices) <= MAX_VARIANTS:
            cards.setdefault(id(root), Card(
                root, name, describe(nodes, root, name), " / ".join(prices) or None))

    for anchor, price in anchors.values():
        fallback = None
        for depth, root in enumerate(anchor.parents):
            if root is scope or depth >= MAX_CLIMB or root.name in ("body", "html", "main"):
                break
            nodes = _members(root)
            if nodes is None:
                break
            found = names_in(nodes, root)
            if found and price is None and any(
                    _LOOSE_PRICE.search(value) for value in root.strings):
                break  # calories beside an unlabelled price: the row rules own it
            if found:
                # A heading above several unlabelled rows names the section.
                if len(found) == 1 and (fallback is None or len(
                        anchors_in(nodes)) == len(anchors_in(fallback[1]))):
                    add(root, nodes, found[0])
                    fallback = None
                break
            if fallback is None and price:
                for value in root.strings:
                    text = " ".join(value.split())
                    if text and not _inside(value, anchors) and not _is_label(text, price_pattern):
                        # An unlabelled name beside its price. Prose is not one.
                        plain = (value.parent.name != "p" and len(text) <= 90
                                 and not _inside(value, descriptions, root.parent))
                        fallback = (root, nodes, text if plain else None)
                        break
        if fallback and fallback[2]:
            add(*fallback)

    # Menu-item markup without a price: only as a repeated pattern, and only
    # the innermost container that holds exactly one name.
    # A part such as `menu-item__image` has the words of a card but no name.
    named = {}
    for tag in containers:
        nodes = _members(tag)
        if nodes is None:
            continue
        # The dish heading outranks labels such as `stat-title` beside it.
        headings = [text for node in nodes if isinstance(node, Tag) and node.name in _HEADINGS
                    and id(node) in names and (text := label(node))]
        if found := headings if len(headings) == 1 else names_in(nodes, tag):
            named[id(tag)] = (tag, nodes, found, len(headings) == 1)
    groups = {}
    for tag, nodes, found, headed in named.values():
        if (any(id(node) in named and (named[id(node)][3] or not headed) for node in nodes)
                or any(id(parent) in named and named[id(parent)][3] for parent in tag.parents
                       if not headed)
                or id(tag) in cards or _inside(tag, cards) or anchors_in(nodes)):
            continue
        if len(found) == 1:
            groups.setdefault((tag.name, tuple(tag.get("class", ()))), []).append(
                Card(tag, found[0], describe(nodes, tag, found[0])))
    for rows in groups.values():
        if (len({row.name.casefold() for row in rows}) >= MIN_REPEATED
                and 4 * sum(bool(row.description) for row in rows) >= len(rows)):
            for row in rows:
                cards.setdefault(id(row.root), row)
    if menu_page:
        for row in _listed_dishes(scope, cards, price_pattern):
            cards.setdefault(id(row.root), row)
    return cards
