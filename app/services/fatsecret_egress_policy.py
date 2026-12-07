"""Deterministic FatSecret egress policy (founder disposition #547 c7240107959).

Two pure, I/O-free checks run before any FatSecret credential, token, request,
retry, method fallback or concurrency slot:

* ``canonical_food_id`` — the provider documents ``food_id`` as a Long. Only a
  positive signed-64-bit ASCII decimal (``[1-9][0-9]{0,18}``, at most
  ``2**63 - 1``) may leave AxisAI. Anything else is a miss, never a request.
* ``withheld_search_rule`` — block-only rules R0–R7 for ``search_expression``.
  A hit means the query is not sent at all; the caller answers with its
  existing empty result. The query is NEVER rewritten: normalisation below is
  for detection only, and an allowed query leaves byte-for-byte as given.

``withheld_search_rule`` first bounds its own work: a query longer than
``MAX_QUERY_CHARS`` (the native search contract, 2–100 characters) is
withheld as ``length`` before any normalisation or regex runs. It is never
truncated.

Diagnostics may carry the returned rule label only. Never log the query, its
normalised form or the matched substring.

This reduces accidental disclosure in a free-text food search. It is not
anonymisation and does not guarantee that personal or health data never
leaves. Founder decision FD-3 (AXISAI-YEAR-END-PRIVACY-FOUNDER-DECISIONS-02)
closed two gaps: R7 withholds a health-lexicon term on its own, and R2 also
withholds a dotted or underscored handle typed before any ``@``. What still
passes: names, spelled-out numbers, health words outside the closed lexicon
(drug names such as metformin), and the few product-label qualifiers in
``_FOOD_LABEL`` (``diyabetik`` chocolate, ``diyabete uygun`` bread).
"""
import re
import unicodedata

LONG_MAX = 2 ** 63 - 1
_FOOD_ID = re.compile(r"[1-9][0-9]{0,18}")

# The native route validates the stripped query's length (2–100), then
# screens the submitted text. The same bound limits work for every caller.
MAX_QUERY_CHARS = 100

# Rule labels (the only diagnostic vocabulary).
LENGTH = "length"                            # bound, before R0
CONTROL = "control"                          # R0
NO_LETTER = "no_letter"                      # R1
EMAIL_OR_HANDLE = "email_or_handle"          # R2
URL = "url"                                  # R3
LONG_NUMBER = "long_number"                  # R4
CONTACT_KEYWORD = "contact_keyword"          # R5
FIRST_PERSON_HEALTH = "first_person_health"  # R6
HEALTH_TERM = "health_term"                  # R7 (FD-3)
RULES = (LENGTH, CONTROL, NO_LETTER, EMAIL_OR_HANDLE, URL, LONG_NUMBER,
         CONTACT_KEYWORD, FIRST_PERSON_HEALTH, HEALTH_TERM)
LONG_NUMBER_DIGITS = 7

_URL = re.compile(
    r"(?:\b[a-z][a-z0-9+.-]*://|\bwww\.|"
    r"\b[a-z0-9-]+\.(?:com|net|org|info|io|app|ai|me|ly|co|tr|edu|gov)(?:\.tr)?(?:/|\b))")
# R2 (FD-3): a handle or the local part of an e-mail typed before the ``@``
# appears (``ahmet.yilmaz``, ``ayse_fit``): three letters, ``.`` or ``_``, a
# letter, with no space. Abbreviations keep searching (``Dr.Oetker``,
# ``Dr. Pepper``, ``A.Ş.``), and so do numbers (``2.5``).
_HANDLE = re.compile(r"[^\W\d_]{3}[._][^\W\d_]")
_DIGIT_SPAN = re.compile(r"\+?\d(?:[\d\s().\-/]*\d)?")
_CONTACT = re.compile(
    r"\b(?:e-?mail|e-?posta|mail adresi|tel|telefon|phone|gsm|cep (?:tel\w*|no|numara\w*)|"
    r"whatsapp|instagram|gmail|hotmail|outlook|yandex|icloud|yahoo|iban|tckn|tc kimlik|kimlik no|passport|pasaport|"
    r"adres\w*|address)\b")
_FIRST_PERSON = re.compile(
    r"\b(?:i|i'm|im|i've|ive|my|me|myself|ben|benim|bana|beni|bende|bence|annem|babam|esim|oglum|kizim)\b")
_HEALTH = re.compile(
    r"\b(?:diabet\w*|diyabet\w*|doctor|doktor\w*|diagnos\w*|teshis\w*|tani(?:[slmny]\w*)?|disease|hastalig\w*|hasta\w*|"
    r"medication\w*|medicine|ilac\w*|pills?|insulin|insulin\w*|blood sugar|kan sekeri\w*|"
    r"pregnan\w*|hamile\w*|allerg\w*|alerji\w*|surgery|ameliyat\w*|treatment|tedavi\w*|"
    r"prescri\w*|recete\w*|mg/dl|mmol|chemo\w*|kemoterapi\w*|hiv|cancer|kanser\w*|"
    r"depress\w*|depresyon\w*)\b")
# R7 (FD-3) exception: product-label qualifiers that describe a food, never a
# person. They are removed for the R7 check only; R6 still sees the full text,
# and any other health term in the query still withholds it.
_FOOD_LABEL = re.compile(
    r"\b(?:diyabetik|diabetic|diyabete uygun|diyabet dostu|diyabet tatlis\w*|"
    r"diabetes friendly|allergy friendly|allergen free|alerji dostu)\b")
_TR_ASCII = str.maketrans({"ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c"})


def canonical_food_id(value):
    """The canonical provider food ID as a plain ``str``, or ``None``.

    Accepts a non-bool ``int`` in range, or a ``str`` that is exactly
    ``[1-9][0-9]{0,18}`` (ASCII digits, no sign, whitespace, leading zero or
    trailing newline) with a value of at most ``2**63 - 1``.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = int(value)
        # Range first: str() of a huge int raises (int max str digits).
        return str(number) if 0 < number <= LONG_MAX else None
    if not isinstance(value, str) or not _FOOD_ID.fullmatch(value):
        return None
    return str(value) if int(value) <= LONG_MAX else None


def _fold(text):
    """Detection-only normalisation: NFKC, Cf removed, Turkish-aware casefold."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    text = text.replace("İ", "i").replace("I", "ı").casefold()
    return text.replace("ı", "i").replace("̇", "")


def withheld_search_rule(query):
    """The rule label when ``query`` must not leave AxisAI, else ``None``.

    A non-``str`` query is withheld (``control``): only text can be screened.
    A query longer than ``MAX_QUERY_CHARS`` is withheld (``length``) before
    any normalisation or regex, so the work per call is bounded.
    """
    if not isinstance(query, str):
        return CONTROL
    if len(query) > MAX_QUERY_CHARS:
        return LENGTH
    if any(unicodedata.category(ch) == "Cc" for ch in query):
        return CONTROL
    folded = _fold(query)
    if not any(unicodedata.category(ch).startswith("L") for ch in folded):
        return NO_LETTER
    if "@" in folded:
        return EMAIL_OR_HANDLE
    # ASCII fold of the Turkish letters for the keyword rules only.
    folded_ascii = folded.translate(_TR_ASCII)
    if _URL.search(folded_ascii):
        return URL
    # After R3 so a domain keeps its ``url`` label.
    if _HANDLE.search(folded):
        return EMAIL_OR_HANDLE
    for span in _DIGIT_SPAN.findall(folded):
        if sum(ch.isdigit() for ch in span) >= LONG_NUMBER_DIGITS:
            return LONG_NUMBER
    if _CONTACT.search(folded_ascii):
        return CONTACT_KEYWORD
    if _FIRST_PERSON.search(folded_ascii) and _HEALTH.search(folded_ascii):
        return FIRST_PERSON_HEALTH
    if _HEALTH.search(_FOOD_LABEL.sub(" ", folded_ascii)):
        return HEALTH_TERM
    return None
