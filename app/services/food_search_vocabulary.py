"""Deterministic TR/EN Food Search vocabulary (PD8, #547).

AxisAI-authored linguistic data that maps a *whole* food query to an AxisAI
food concept. It never translates free text and never builds a provider
request from user fragments:

* ``resolve(query)`` normalises the whole query (``axisai-fold-1``) and looks
  it up exactly (plus two collision-validated variant keys: a final plural
  fold and a token-order key). A hit is an AxisAI concept, choice or regional
  entry. A miss is ``none`` with local "did you mean" suggestions; under
  FD-3 vocabulary-only egress nothing is sent to the provider for it.
* Only a ``concept`` hit carries a provider search expression, and that
  expression is the concept's AxisAI-authored ``search_term``. The set of such
  expressions is finite, fixed by the pinned artifact and screened at build
  time (``validate``) with the same egress policy as every query.
* ``suggest(text)`` ranks entries for local autocomplete or an honest
  "did you mean" hint. Suggestions are never searched without a user tap.
* From v5 (``COMPOSITES_SINCE``) a ``concept`` may be a brand composite
  (``brand`` + ``base``): its search term is exactly the brand token, a space
  and the base concept's term, fixed and screened at build time (FD-3
  Addendum A1 draft). A composite has no aliases: typed text never resolves
  to it. A query containing a brand token answers locally with the brand's
  composites paired with the food it names (``options``); only a tap
  (``?concept=<id>``) searches a composite's pinned term. Composites never
  label a provider result (``display_labels`` excludes them).

The artifact contains no provider records, identifiers or nutrition values.
It is loaded once, checked against ``ACTIVE.sha256`` and ``validate``; any
failure disables the resolver (``available()`` is False): every query is
``none`` and nothing reaches the provider (fail closed). Rollback is a one-line change
of ``ACTIVE`` to an entry of ``RETAINED`` (every retained version is
validated in CI).

Diagnostics carry the outcome kind only; never the query, its normalised
form or a concept identifier derived from it.
"""
import hashlib
import json
import logging
import re
import threading
from collections import namedtuple
from pathlib import Path

from app.services import fatsecret_egress_policy

log = logging.getLogger(__name__)

SCHEMA = "axisai.food_search_vocabulary"
SUPPORTED_SCHEMA_VERSIONS = frozenset({1})
NORMALIZATION = "axisai-fold-1"
ASSET_DIR = Path(__file__).with_name("food_search_assets")

Pin = namedtuple("Pin", "file sha256")
V1 = Pin("vocabulary_v1.json",
         "4046da210b045ad5e41341f13eaebdfc2686ebf82d183487ae6d5e0ec5b14dd3")
V2 = Pin("vocabulary_v2.json",
         "0061d661ef94cf2900a316bc7d86fa0045b40c8cb35dd7b58c6cbc3d5bb08d13")
V3 = Pin("vocabulary_v3.json",
         "90db2f67e535dbb4f5f9b5853860bc7a9367bc1af262eae5107e8ecc2a3b54f2")
V4 = Pin("vocabulary_v4.json",
         "ad7df271f215ffdb35976949919ccac452dbf029a0f1ce1edf56de5a943da128")
V5 = Pin("vocabulary_v5.json",
         "81dda54721c70dd10ae3184cbfdd1be179b7b05ed0d021990813ccf61001eccc")
ACTIVE = V4
# Valid versions kept in the image for a one-line rollback of ACTIVE. The
# newest first; tests validate every retained file and its pin.
RETAINED = (V4, V3, V2, V1)
# Pinned and validated in CI, NOT loaded: v5 brand composites wait for the
# signed FD-3 Addendum A1 and the activation requirements. Activation is a
# reviewed one-line change of ACTIVE to V5.
PENDING = (V5,)

# From this vocabulary version on, brand composites exist and a brand query
# answers with composite options (see the module docstring).
COMPOSITES_SINCE = 5
COMPOSITE_GROUP = "branded"
MAX_BRAND_OPTIONS = 8
# A1-6: a composite term naming a free-from, diet, infant, clinical,
# meal-replacement or weight-loss line is a build error.
COMPOSITE_DENIED_WORDS = frozenset({
    "free", "diet", "diabetic", "lactose", "gluten", "infant", "baby", "formula",
    "replacement", "slim", "weight", "light", "lite", "low", "zero", "keto",
    "sugarless", "clinical", "medical", "toddler", "kids",
})
# Words that change which food is meant (v5+ ``contained`` suggestions): the
# A1-6 words, their Turkish counterparts and health-claim words. "glutensiz
# ekmek" must not suggest plain bread. A closed list, used only to withhold a
# suggestion; it never adds one and never reaches a provider request.
SUGGESTION_QUALIFIERS = COMPOSITE_DENIED_WORDS | frozenset({
    "glutensiz", "laktozsuz", "sekersiz", "yagsiz", "sutsuz", "kafeinsiz",
    "alkolsuz", "diyet", "diyabetik", "bebek", "vegan", "decaf",
    "kolesterol", "cholesterol", "tansiyon", "hastasi",
})

# From this vocabulary version on, a GENERATED plural (``plural_fold``) must
# be a plural of the alias's own language: "-s" only on an English alias,
# "-lar"/"-ler" only on a Turkish alias and only with the vowel harmony of its
# unfolded spelling (süt → sütler, never "sütlar"). Mixed forms such as "cins"
# (cin + s), "adanas", "susis" (Turkish aliases) or "ginler" (English "gin") no
# longer resolve silently next to another food; they get suggestions and a
# user tap. Earlier versions keep their recorded LOOKUP behaviour, so a
# rollback of ACTIVE replays their resolutions exactly. Typo suggestions are
# not version-gated: the F-04 first-letter rule (``suggest``) applies to every
# version, so a rolled-back version's "did you mean" list can differ from the
# one it recorded.
#
# One exception (PD8 v3 review F-01): an entry's OWN English name, its English
# label or its search term, also takes the English "-s" when the same spelling
# is stored only in the Turkish list ("pizza" → "pizzas", "latte" → "lattes",
# "bagel" → "bagels"), unless that plural is one edit from an alias of another
# entry ("bries" next to "fries" stays a suggestion).
GUARDED_VARIANTS_SINCE = 3
_BACK_VOWELS = frozenset("aıouâû")
_FRONT_VOWELS = frozenset("eiöüî")

ID_RE = re.compile(r"[a-z]+(?:\.[a-z0-9_]+){1,3}")
MAX_ID_CHARS = 64
SEARCH_TERM_RE = re.compile(r"[a-z0-9][a-z0-9 %'-]{1,58}[a-z0-9]")
KINDS = ("concept", "choice", "regional")
STATUSES = ("active", "retired")
MATCHES = ("exact", "similar")
QUALIFIERS = {
    "state": {"unspecified", "raw", "dry", "cooked", "boiled", "grilled", "fried",
              "baked", "roasted", "smoked", "dried", "canned"},
    "skin": {"skinless", "skin_on"},
    "fat": {"unspecified", "whole", "reduced", "low", "nonfat", "lean", "regular",
            "in_water", "in_oil"},
    "sugar": {"sweetened", "unsweetened"},
    "preparation": {"breaded"},
}
MAX_LABEL_CHARS = 80
MAX_QUERY_CHARS = fatsecret_egress_policy.MAX_QUERY_CHARS

# Regional Turkish foods that must never be an alias of an "exact" concept
# (whole-token or whole-phrase match on normalised alias keys).
PROTECTED_REGIONAL = frozenset({
    "simit", "borek", "pogaca", "acma", "labne", "kasar", "lor", "tulum", "cecil",
    "kaymak", "ayran", "sucuk", "pastirma", "doner", "iskender", "kofte", "kebap",
    "lahmacun", "pide", "bazlama", "gozleme", "manti", "menemen", "cacik", "dolma",
    "sarma", "ezogelin", "tarhana", "pekmez", "tursu", "leblebi", "kumpir",
    "kokorec", "salep", "boza", "salgam", "eriste", "biskuvi", "petibor",
    "kunefe", "kadayif", "asure", "katmer", "yufka", "helva", "karniyarik",
    "musakka", "beyti", "beyaz peynir", "ezine peyniri", "turk kahvesi",
})

# ----------------------------------------------------------- normalisation
_FOLD = {
    "İ": "i", "I": "i", "ı": "i", "Ç": "c", "ç": "c", "Ğ": "g", "ğ": "g",
    "Ö": "o", "ö": "o", "Ş": "s", "ş": "s", "Ü": "u", "ü": "u",
    "Â": "a", "â": "a", "Î": "i", "î": "i", "Û": "u", "û": "u",
}
_SEPARATORS = frozenset(" \t -_.,/()&+;:'’‘`\"!?")
_DROPPED = frozenset("­​‌‍‎‏⁠﻿")


def normalize(text):
    """The ``axisai-fold-1`` key of ``text``, or ``None``.

    Deterministic and dependency-free so the Dart mirror is exact:
    Turkish-aware fold of the listed letters, ASCII lower-case, combining
    marks (U+0300–U+036F) and invisible format characters removed, the listed
    separators collapsed to one space. Any other character makes the text
    unnormalisable (``None``): it can never match an entry.
    """
    if not isinstance(text, str) or len(text) > MAX_QUERY_CHARS:
        return None
    out = []
    for ch in text:
        if ch in _FOLD:
            out.append(_FOLD[ch])
        elif "a" <= ch <= "z" or "0" <= ch <= "9" or ch == "%":
            out.append(ch)
        elif "A" <= ch <= "Z":
            out.append(chr(ord(ch) + 32))
        elif ch in _SEPARATORS:
            out.append(" ")
        elif "̀" <= ch <= "ͯ" or ch in _DROPPED:
            continue
        else:
            return None
    key = " ".join("".join(out).split())
    return key or None


def plural_fold(key):
    """Variant key with one final plural suffix removed, or ``None``."""
    tokens = key.split(" ")
    last = tokens[-1]
    if len(last) > 5 and last.endswith(("lar", "ler")):
        last = last[:-3]
    elif len(last) > 3 and last.endswith("s") and not last.endswith("ss"):
        last = last[:-1]
    else:
        return None
    return " ".join(tokens[:-1] + [last])


def variant_keys(key):
    """Derived lookup keys of ``key``: only the final-plural fold.

    Word order is never folded: "milk chocolate" and "chocolate milk" are
    different foods. Authors list word-order aliases explicitly.
    """
    folded = plural_fold(key)
    return [folded] if folded and folded != key else []


def _reverses_qualifier(key, alias_key):
    """Whether a word of one key is the "without" form of the other's "with".

    Turkish "-li/-lu" and "-siz/-suz" are two edits apart, so the typo
    fallback would offer the opposite food ("şekerli kola" → diet cola,
    "derisiz tavuk göğsü" → skin-on chicken breast).
    """
    left, right = key.split(" "), alias_key.split(" ")
    if len(left) != len(right):
        return False
    for one, other in zip(left, right):
        for with_, without in ((one, other), (other, one)):
            if with_.endswith(("li", "lu")) and without.endswith(("siz", "suz")) \
                    and with_[:-2] == without[:-3]:
                return True
    return False


def osa_distance(left, right, cap):
    """Optimal-string-alignment distance, or ``cap + 1`` once it exceeds cap."""
    if abs(len(left) - len(right)) > cap:
        return cap + 1
    previous2 = None
    previous = list(range(len(right) + 1))
    for i in range(1, len(left) + 1):
        current = [i] + [0] * len(right)
        for j in range(1, len(right) + 1):
            cost = 0 if left[i - 1] == right[j - 1] else 1
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
            if (previous2 is not None and i > 1 and j > 1 and left[i - 1] == right[j - 2]
                    and left[i - 2] == right[j - 1]):
                current[j] = min(current[j], previous2[j - 2] + 1)
        if min(current) > cap:
            return cap + 1
        previous2, previous = previous, current
    return previous[-1] if previous[-1] <= cap else cap + 1


# -------------------------------------------------------------- validation
def _aliases(entry):
    aliases = entry.get("aliases")
    if not isinstance(aliases, dict) or set(aliases) != {"tr", "en"}:
        return None
    if not all(isinstance(aliases[lang], list) for lang in ("tr", "en")):
        return None
    return [(lang, alias) for lang in ("tr", "en") for alias in aliases[lang]]


def _label_ok(label):
    return (isinstance(label, dict) and set(label) == {"tr", "en"} and all(
        isinstance(label[lang], str) and label[lang].strip() == label[lang]
        and 0 < len(label[lang]) <= MAX_LABEL_CHARS for lang in ("tr", "en")))


def _contains_protected(key):
    tokens = key.split(" ")
    padded = " " + key + " "
    return any((" " + phrase + " ") in padded if " " in phrase else phrase in tokens
               for phrase in PROTECTED_REGIONAL)


def validate(doc, previous=None):
    """Every integrity error of ``doc`` (empty list when valid).

    ``previous`` (an earlier valid document) adds the backward-compatibility
    rules: no identifier removed, kind and qualifiers immutable, version
    strictly increasing, ``exact`` may only become ``similar``.
    """
    errors = []

    def err(message):
        errors.append(message)

    if not isinstance(doc, dict):
        return ["document is not an object"]
    if doc.get("schema") != SCHEMA:
        err("schema")
    if doc.get("schema_version") not in SUPPORTED_SCHEMA_VERSIONS:
        err("schema_version unsupported")
    version = doc.get("vocabulary_version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        err("vocabulary_version")
        version = 0
    if doc.get("normalization") != NORMALIZATION:
        err("normalization")
    if not isinstance(doc.get("provenance"), str) or not doc["provenance"]:
        err("provenance")
    entries = doc.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["entries"]
    expected_keys = {"schema", "schema_version", "vocabulary_version", "normalization",
                     "provenance", "entries", "brand_tokens"}
    if set(doc) != expected_keys:
        err("top-level keys")

    by_id = {}
    for index, entry in enumerate(entries):
        where = f"entries[{index}]"
        if not isinstance(entry, dict):
            err(f"{where} not an object")
            continue
        cid = entry.get("id")
        if not isinstance(cid, str) or len(cid) > MAX_ID_CHARS or not ID_RE.fullmatch(cid):
            err(f"{where} id")
            continue
        if cid in by_id:
            err(f"{cid} duplicate id")
        by_id[cid] = entry
        if entry.get("kind") not in KINDS:
            err(f"{cid} kind")
        if entry.get("status") not in STATUSES:
            err(f"{cid} status")
        since = entry.get("since")
        if isinstance(since, bool) or not isinstance(since, int) or not 1 <= since <= version:
            err(f"{cid} since")
        if not _label_ok(entry.get("label")):
            err(f"{cid} label")
        if not isinstance(entry.get("group"), str) or not entry["group"]:
            err(f"{cid} group")
        aliases = _aliases(entry)
        if aliases is None:
            err(f"{cid} aliases")
            entry_aliases = []
        else:
            entry_aliases = aliases
        if entry.get("status") == "active" and not entry_aliases \
                and not _is_composite(entry):
            err(f"{cid} has no alias")
        allowed = {"id", "kind", "status", "since", "group", "label", "aliases"}
        kind = entry.get("kind")
        if kind == "concept":
            allowed |= {"search_term", "match", "qualifiers", "refine"}
            if version >= COMPOSITES_SINCE:
                allowed |= {"brand", "base"}
            term = entry.get("search_term")
            if not isinstance(term, str) or not SEARCH_TERM_RE.fullmatch(term) \
                    or "  " in term:
                err(f"{cid} search_term syntax")
            elif fatsecret_egress_policy.withheld_search_rule(term) is not None:
                err(f"{cid} search_term withheld by egress policy")
            if entry.get("match") not in MATCHES:
                err(f"{cid} match")
            qualifiers = entry.get("qualifiers")
            if not isinstance(qualifiers, dict) or any(
                    key not in QUALIFIERS or value not in QUALIFIERS[key]
                    for key, value in qualifiers.items()):
                err(f"{cid} qualifiers")
            if not isinstance(entry.get("refine"), list):
                err(f"{cid} refine")
        elif kind == "choice":
            allowed |= {"options"}
            if not isinstance(entry.get("options"), list) or len(entry["options"]) < 2:
                err(f"{cid} options")
        elif kind == "regional":
            allowed |= {"similar"}
            if not isinstance(entry.get("similar"), list):
                err(f"{cid} similar")
        if set(entry) - allowed:
            err(f"{cid} unknown fields")

    def active_concept(ref):
        target = by_id.get(ref)
        return (isinstance(target, dict) and target.get("kind") == "concept"
                and target.get("status") == "active")

    primary = {}
    for cid, entry in by_id.items():
        refs = []
        if entry.get("kind") == "concept":
            refs = entry.get("refine") or []
        elif entry.get("kind") == "choice":
            refs = entry.get("options") or []
        elif entry.get("kind") == "regional":
            refs = entry.get("similar") or []
        if not isinstance(refs, list):
            refs = []
        if len(set(map(str, refs))) != len(refs):
            err(f"{cid} repeated reference")
        for ref in refs:
            if ref == cid or not active_concept(ref):
                err(f"{cid} reference {ref!r} is not another active concept")
        if entry.get("status") != "active":
            continue
        for lang, alias in _aliases(entry) or []:
            key = normalize(alias) if isinstance(alias, str) else None
            if key is None or not isinstance(alias, str) or alias != alias.strip():
                err(f"{cid} alias not normalisable ({lang})")
                continue
            owner = primary.get(key)
            if owner is not None:
                err(f"{cid} alias collides with {owner}" if owner != cid
                    else f"{cid} duplicate alias key")
                continue
            primary[key] = cid
            if (entry.get("kind") == "concept" and entry.get("match") == "exact"
                    and _contains_protected(key)):
                err(f"{cid} exact concept carries a protected regional alias")
    derived = dict(primary)
    for key, cid in primary.items():
        for claim in variant_keys(key):
            owner = derived.setdefault(claim, cid)
            if owner != cid:
                err(f"variant key collision between {owner} and {cid}")

    alias_tokens = {token for key in primary for token in key.split(" ")}
    brands = doc.get("brand_tokens")
    if not isinstance(brands, list) or brands != sorted(set(brands)):
        err("brand_tokens must be a sorted unique list")
        brands = []
    else:
        for token in brands:
            if not isinstance(token, str) or normalize(token) != token or " " in token:
                err("brand token not a normalised single token")
            elif token in primary:
                err("brand token collides with an alias")
            elif version >= COMPOSITES_SINCE and token in alias_tokens:
                # "eti" in "tavuk eti": a token inside an alias would turn
                # an ordinary food query into a brand query.
                err("brand token is a token of an alias")
    _validate_composites(by_id, brands, err)

    if previous is not None:
        old_version = previous.get("vocabulary_version")
        if isinstance(old_version, int) and version <= old_version:
            err("vocabulary_version must increase")
        for old in previous.get("entries", []):
            new = by_id.get(old.get("id"))
            if new is None:
                err(f"{old.get('id')} removed (retire instead)")
                continue
            if new.get("kind") != old.get("kind"):
                err(f"{old['id']} kind changed")
            if old.get("kind") == "concept":
                if new.get("qualifiers") != old.get("qualifiers"):
                    err(f"{old['id']} qualifiers changed")
                if old.get("match") == "similar" and new.get("match") == "exact":
                    err(f"{old['id']} similar concept promoted to exact")
            if new.get("since") != old.get("since"):
                err(f"{old['id']} since changed")
    return errors


def _is_composite(entry):
    return isinstance(entry, dict) and ("brand" in entry or "base" in entry)


def _validate_composites(by_id, brands, err):
    """A1-1/A1-2/A1-5/A1-6/A1-7 build rules of brand composites."""
    brand_set = {token for token in brands if isinstance(token, str)}
    pairs = set()
    for cid, entry in by_id.items():
        if entry.get("kind") != "concept":
            continue
        term = entry.get("search_term")
        if isinstance(term, str) and term in brand_set:
            err(f"{cid} search_term is a brand token alone")      # A1-5
        if not _is_composite(entry):
            if entry.get("group") == COMPOSITE_GROUP:
                err(f"{cid} branded group without brand and base")
            continue
        brand, base_id = entry.get("brand"), entry.get("base")
        base = by_id.get(base_id) if isinstance(base_id, str) else None
        if brand not in brand_set:
            err(f"{cid} brand is not a brand token")
            continue
        if not (isinstance(base, dict) and base.get("kind") == "concept"
                and base.get("status") == "active" and not _is_composite(base)):
            err(f"{cid} base is not an active plain concept")
            continue
        if cid != f"{COMPOSITE_GROUP}.{brand}.{base_id.replace('.', '_')}":
            err(f"{cid} composite id")
        if entry.get("group") != COMPOSITE_GROUP:
            err(f"{cid} composite group")
        if (brand, base_id) in pairs:
            err(f"{cid} repeated brand and base pair")
        pairs.add((brand, base_id))
        if term != f"{brand} {base.get('search_term')}":
            err(f"{cid} search_term is not brand + base search_term")    # A1-1
        elif set(term.replace("-", " ").split(" ")) & COMPOSITE_DENIED_WORDS:
            err(f"{cid} search_term names an excluded product line")    # A1-6
        if entry.get("match") != base.get("match") \
                or entry.get("qualifiers") != base.get("qualifiers"):
            err(f"{cid} match or qualifiers differ from the base")
        if entry.get("refine") != []:
            err(f"{cid} composite refines")
        if entry.get("aliases") != {"tr": [], "en": []}:
            err(f"{cid} composite has aliases")                         # A1-4
        label, base_label = entry.get("label"), base.get("label")
        if isinstance(label, dict) and isinstance(base_label, dict) and not all(
                isinstance(label.get(lang), str) and isinstance(base_label.get(lang), str)
                and label[lang].endswith(" " + base_label[lang])
                and len(label[lang]) > len(base_label[lang]) + 1
                for lang in ("tr", "en")):
            err(f"{cid} label is not the brand name + the base label")


def canonical_bytes(doc):
    """The one serialisation the pinned digest is computed over."""
    return (json.dumps(doc, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


# ------------------------------------------------------------------- index
class Vocabulary:
    """Immutable lookup structure over one validated document."""

    def __init__(self, doc):
        self.version = doc["vocabulary_version"]
        self.entries = {entry["id"]: entry for entry in doc["entries"]}
        self.order = {entry["id"]: index for index, entry in enumerate(doc["entries"])}
        self.primary = {}
        label_owners = {}
        for entry in doc["entries"]:
            if entry["status"] != "active" or _is_composite(entry):
                continue
            for lang in ("tr", "en"):
                for alias in entry["aliases"][lang]:
                    self.primary[normalize(alias)] = entry["id"]
                label_owners.setdefault(normalize(entry["label"][lang]), set()).add(entry["id"])
        # Display labels are independent of search resolution. A label shared
        # by several concepts or claimed as another entry's alias stays ambiguous.
        self.display_labels = {}
        for key, owners in label_owners.items():
            if key and len(owners) == 1:
                cid = next(iter(owners))
                if self.primary.get(key, cid) == cid:
                    self.display_labels[key] = cid
        # Exact aliases first; validate() refuses any variant that would
        # claim a key owned by a different entry, so order cannot matter.
        self.derived = dict(self.primary)
        for key, cid in self.primary.items():
            for claim in variant_keys(key):
                self.derived.setdefault(claim, cid)
        self.primary_items = sorted(self.primary.items())
        # Multi-word names by their words in any order. Only ``contained``
        # reads this, to withhold suggestions; it never resolves a query.
        self.names_by_words = {}
        for key, cid in self.primary_items:
            if " " in key:
                self.names_by_words.setdefault(tuple(sorted(key.split(" "))), []).append(cid)
        self.plural_suffixes = {}
        for entry in doc["entries"]:
            if entry["status"] != "active":
                continue
            for lang in ("tr", "en"):
                for alias in entry["aliases"][lang]:
                    allowed = self.plural_suffixes.setdefault(normalize(alias), set())
                    if lang == "en":
                        allowed.add("s")
                    else:
                        vowels = [ch for ch in alias.lower() if ch in _BACK_VOWELS
                                  or ch in _FRONT_VOWELS]
                        if vowels:
                            allowed.add("lar" if vowels[-1] in _BACK_VOWELS else "ler")
        for entry in doc["entries"]:
            if entry["status"] != "active":
                continue
            for source in (entry["label"]["en"], entry.get("search_term") or ""):
                key = normalize(source)
                if not key or self.primary.get(key) != entry["id"] \
                        or "s" in self.plural_suffixes[key] \
                        or plural_fold(key + "s") != key:
                    continue
                if not self._near_another_entry(key + "s", entry["id"]):
                    self.plural_suffixes[key].add("s")
        self.brand_tokens = frozenset(doc["brand_tokens"])
        self.search_terms = frozenset(
            entry["search_term"] for entry in doc["entries"]
            if entry["kind"] == "concept" and entry["status"] == "active")
        self.composites_by_brand = {}
        for entry in doc["entries"]:
            if entry["status"] == "active" and _is_composite(entry):
                self.composites_by_brand.setdefault(entry["brand"], []).append(entry["id"])

    def _near_another_entry(self, key, cid):
        """Whether ``key`` is within one edit of an alias of another entry."""
        return any(owner != cid and osa_distance(key, alias_key, 1) <= 1
                   for alias_key, owner in self.primary_items)

    def lookup_key(self, key):
        if not key:
            return None
        cid = self.primary.get(key)
        if cid is None:
            for claim in variant_keys(key):
                cid = self.derived.get(claim)
                if cid is not None:
                    if self.version >= GUARDED_VARIANTS_SINCE \
                            and not self._plural_allowed(key, claim):
                        cid = None
                    break
        return self.entries.get(cid) if cid else None

    def _plural_allowed(self, key, claim):
        """Whether ``key`` → ``claim`` is a plural of the alias's language.

        ``claim`` is either an alias (the query is its plural) or the singular
        of an authored plural alias (the query is that singular; authored
        aliases are natural by review, so that direction is always allowed).
        """
        if claim not in self.primary:
            return True
        suffix = key[len(claim):]
        return suffix in self.plural_suffixes.get(claim, ())

    def concept(self, cid):
        entry = self.entries.get(cid) if isinstance(cid, str) else None
        if entry and entry["kind"] == "concept" and entry["status"] == "active":
            return entry
        return None

    def suggest(self, text, limit=5):
        return [cid for cid, kept in self.ranked(text, limit) if kept]

    def ranked(self, text, limit):
        """The best ``limit`` entries for ``text`` as ``(cid, kept)`` pairs.

        ``kept`` is False for a v5+ typo match that is only the opposite
        qualifier. It still takes its place, so no other entry replaces it.
        """
        key = normalize(text)
        if not key or len(key) < 2:
            return []
        scored, opposite = [], set()
        for alias_key, cid in self.primary_items:
            if alias_key == key:
                rank = 0
            elif alias_key.startswith(key):
                rank = 1
            elif (" " + key) in (" " + alias_key):
                rank = 2
            else:
                continue
            scored.append((rank, len(alias_key), self.order[cid], alias_key, cid))
        if not scored and len(key) >= 4:
            cap = 1 if len(key) < 8 else 2
            # A typo suggestion keeps the first letter (PD8 v3 review F-04):
            # "şanti" no longer suggests Mantı, nor "toast cheese" goat cheese.
            # Every misspelling in the qualification corpora keeps it.
            for alias_key, cid in self.primary_items:
                if alias_key[0] != key[0]:
                    continue
                distance = osa_distance(key, alias_key, cap)
                if distance <= cap:
                    if self.version >= COMPOSITES_SINCE \
                            and _reverses_qualifier(key, alias_key):
                        opposite.add(alias_key)
                    scored.append((3 + distance, len(alias_key), self.order[cid],
                                   alias_key, cid))
        kept = {cid for *_, alias_key, cid in scored if alias_key not in opposite}
        result = []
        for *_, cid in sorted(scored):
            if cid not in result:
                result.append(cid)
            if len(result) == limit:
                break
        return [(cid, cid in kept) for cid in result]

    def contained(self, key, limit, exclude=()):
        """Entries whose alias is a contiguous run of whole tokens of ``key``.

        Longer aliases first. Suggestions only: never searched without a tap.
        ``exclude`` (entries already listed) and the limit apply first, so a
        withheld match is never replaced by another one. Two guards withhold
        a match that is not the food the user named:

        * a qualifier the match leaves out ("gluten free bread" → bread), see
          ``_drops_qualifier``;
        * a word of a longer food name, in any word order, when it names a
          food of another group: "pizza margarita" is the words of "margarita
          pizza", so it does not suggest the Margarita cocktail.
        """
        tokens = key.split(" ")
        matches, names = [], []
        for size in range(len(tokens), 0, -1):
            for start in range(len(tokens) - size + 1):
                span = tokens[start:start + size]
                if size > 1:
                    names.extend((start, start + size, self.entries[cid]["group"])
                                 for cid in self.names_by_words.get(tuple(sorted(span)), ()))
                cid = self.primary.get(" ".join(span))
                if cid is not None and size < len(tokens) and len(" ".join(span)) >= 3:
                    matches.append((start, start + size, cid))
        first = [cid for cid in dict.fromkeys(cid for *_, cid in matches)
                 if cid not in exclude][:limit]
        found = []
        for start, end, cid in matches:
            if cid not in first:
                continue
            group = self.entries[cid]["group"]
            covering = {name_group for name_start, name_end, name_group in names
                        if name_start <= start and end <= name_end
                        and name_end - name_start > end - start}
            if cid in found or (covering and group not in covering) \
                    or self._drops_qualifier(tokens, start, end, group, matches):
                continue
            found.append(cid)
        return found

    @staticmethod
    def _drops_qualifier(tokens, start, end, group, matches):
        """Whether the match ``tokens[start:end]`` leaves out a qualifier.

        A qualifier inside another, separate match belongs to that food:
        "laktozsuz süt ve muz" still suggests the banana.
        """
        for index, token in enumerate(tokens):
            if token not in SUGGESTION_QUALIFIERS or start <= index < end:
                continue
            following = tokens[index + 1] if index + 1 < len(tokens) else None
            if token == "free" and following == "range":
                continue        # free-range egg: how it was raised
            if token in ("baby", "bebek") and group == "veg" and start == index + 1:
                continue        # baby spinach: the size of the vegetable
            if not any(low <= index < high and (high <= start or end <= low)
                       for low, high, _ in matches):
                return True
        return False

    def brand_options(self, tokens, found, rest):
        """Composite ids for the brand tokens in ``tokens`` and the entry found.

        The brand alone (``rest`` empty): every composite of the brand(s), at
        most ``MAX_BRAND_OPTIONS``. An unrecognised word beside the brand: no
        option, because the brand's range would offer foods the user did not
        name ("sütaş ayranı" never lists yogurt). A found
        concept or choice: only composites whose base is that concept, one of
        its refinements or one of the choice's options. A regional entry
        offers none: its ``similar`` concepts are other foods ("ayran" is not
        plain yogurt), and a brand option must name the food the user typed.
        """
        pool = []
        for token in tokens:
            for brand in (token, token + "s"):
                if token in self.brand_tokens:
                    for cid in self.composites_by_brand.get(brand, ()):
                        if cid not in pool:
                            pool.append(cid)
        if not rest:
            return pool[:MAX_BRAND_OPTIONS]
        if found is None:
            return []
        if found["kind"] == "regional":
            return []
        bases = {found["id"]}
        bases.update(found.get("refine") or found.get("options") or ())
        return [cid for cid in pool if self.entries[cid]["base"] in bases][
            :MAX_BRAND_OPTIONS]


Resolution = namedtuple("Resolution", "kind entry suggestions similar")


def resolve_with(vocabulary, query):
    """Whole-query resolution of ``query`` against ``vocabulary``.

    For the ``brand`` kind, ``suggestions`` carries the composite options
    (v5+) and ``similar`` the generic concept named beside the brand.
    """
    key = normalize(query)
    entry = vocabulary.lookup_key(key)
    if entry is not None:
        return Resolution(entry["kind"], entry, [], [])
    tokens = key.split(" ") if key else []
    if any(token in vocabulary.brand_tokens for token in tokens):
        rest_tokens = []
        for index, token in enumerate(tokens):
            if token in vocabulary.brand_tokens:
                continue
            # "McDonald's" folds to "mcdonald s": the lone "s" is possessive.
            if (vocabulary.version >= COMPOSITES_SINCE and token == "s" and index
                    and tokens[index - 1] in vocabulary.brand_tokens):
                continue
            rest_tokens.append(token)
        rest = " ".join(rest_tokens)
        found = vocabulary.lookup_key(rest)
        similar = [found["id"]] if found and found["kind"] == "concept" else []
        options = []
        if vocabulary.version >= COMPOSITES_SINCE:
            options = vocabulary.brand_options(tokens, found, rest)
        return Resolution("brand", None, options, similar)
    ranked = vocabulary.ranked(query, 3)
    suggestions = [cid for cid, kept in ranked if kept]
    if vocabulary.version >= COMPOSITES_SINCE and key and len(ranked) < 3:
        suggestions += vocabulary.contained(key, 3 - len(ranked),
                                            exclude=[cid for cid, _ in ranked])
    return Resolution("none", None, suggestions, [])


# ------------------------------------------------------------------ loading
_lock = threading.Lock()
_loaded = None   # Vocabulary, or False when unavailable


def load_pin(pin, asset_dir=ASSET_DIR):
    """Load, digest-check and validate one pinned file; raise on any fault."""
    data = (asset_dir / pin.file).read_bytes()
    if hashlib.sha256(data).hexdigest() != pin.sha256:
        raise ValueError("digest")
    doc = json.loads(data.decode("utf-8"))
    if canonical_bytes(doc) != data:
        raise ValueError("canonical form")
    if validate(doc):
        raise ValueError("validation")
    return Vocabulary(doc)


def current():
    """The active Vocabulary, or ``None`` when it failed to load."""
    global _loaded
    if _loaded is None:
        with _lock:
            if _loaded is None:
                try:
                    _loaded = load_pin(ACTIVE)
                except Exception as error:   # fail closed to Option A
                    log.error("food_search_vocabulary event=unavailable error_type=%s",
                              type(error).__name__)
                    _loaded = False
    return _loaded or None


def available():
    return current() is not None


def resolve(query):
    vocabulary = current()
    if vocabulary is None:
        return Resolution("none", None, [], [])
    return resolve_with(vocabulary, query)


def approved_search_term(value):
    """Whether ``value`` is exactly the search term of an active concept of the
    loaded, digest-checked vocabulary. False when the vocabulary is unavailable."""
    vocabulary = current()
    return (vocabulary is not None and type(value) is str
            and value in vocabulary.search_terms)


def concept(cid):
    vocabulary = current()
    return vocabulary.concept(cid) if vocabulary is not None else None


def is_composite(entry):
    """Whether ``entry`` is a brand composite (v5+)."""
    return _is_composite(entry)


def valid_concept_id(value):
    return (isinstance(value, str) and len(value) <= MAX_ID_CHARS
            and ID_RE.fullmatch(value) is not None)


def brand_suggestion(value):
    """Whether ``value`` names an active brand composite (FD-3 A1-7).

    The client sends the concept identifier it tapped when it opens or logs a
    food from a brand suggestion; that food then keeps FatSecret's name
    verbatim wherever it is shown. ``None`` (no identifier) and an identifier
    that is not an active composite of the loaded vocabulary are ``False``.
    A malformed identifier raises ``ValueError``. Only this AxisAI identifier
    is read: it is never sent to the provider and never logged.
    """
    if value is None:
        return False
    if not valid_concept_id(value):
        raise ValueError("invalid concept identifier")
    return _is_composite(concept(value))


# ------------------------------------------------------------- wire shape
def _summary(entry):
    item = {"id": entry["id"], "kind": entry["kind"], "label": dict(entry["label"])}
    if entry["kind"] == "concept":
        item["match"] = entry["match"]
    return item


def wire(resolution):
    """The additive ``resolution`` member of the search response."""
    vocabulary = current()
    payload = {"vocabulary_version": vocabulary.version if vocabulary else 0,
               "kind": resolution.kind}
    entries = vocabulary.entries if vocabulary else {}
    entry = resolution.entry
    if resolution.kind == "concept":
        payload["concept"] = dict(_summary(entry), search_term=entry["search_term"])
        payload["refine"] = [_summary(entries[ref]) for ref in entry["refine"]]
    elif resolution.kind == "choice":
        payload["entry"] = _summary(entry)
        payload["options"] = [_summary(entries[ref]) for ref in entry["options"]]
    elif resolution.kind == "regional":
        payload["entry"] = _summary(entry)
        payload["similar"] = [_summary(entries[ref]) for ref in entry["similar"]]
    elif resolution.kind == "brand":
        payload["similar"] = [_summary(entries[ref]) for ref in resolution.similar]
        if vocabulary is not None and vocabulary.version >= COMPOSITES_SINCE:
            payload["options"] = [_summary(entries[ref]) for ref in resolution.suggestions]
    else:
        payload["suggestions"] = [_summary(entries[ref]) for ref in resolution.suggestions]
    return payload
