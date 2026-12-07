"""Deterministic FatSecret egress policy (founder disposition #547 c7240107959).

Two pure, I/O-free checks run before any FatSecret credential, token, request,
retry, method fallback or concurrency slot:

* ``canonical_food_id`` — the provider documents ``food_id`` as a Long. Only a
  positive signed-64-bit ASCII decimal (``[1-9][0-9]{0,18}``, at most
  ``2**63 - 1``) may leave AxisAI. Anything else is a miss, never a request.
* ``withheld_search_rule`` — block-only rules R0–R6 for ``search_expression``.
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
leaves (names, third-person narratives without a listed health term,
spelled-out numbers and identifying context outside the closed rules still
pass).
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
HEALTH_TERM = "health_term"                  # R5b (WS-C FD-3): health term alone
FIRST_PERSON_HEALTH = "first_person_health"  # R6
RULES = (LENGTH, CONTROL, NO_LETTER, EMAIL_OR_HANDLE, URL, LONG_NUMBER,
         CONTACT_KEYWORD, HEALTH_TERM, FIRST_PERSON_HEALTH)
LONG_NUMBER_DIGITS = 7

_URL = re.compile(
    r"(?:\b[a-z][a-z0-9+.-]*://|\bwww\.|"
    r"\b[a-z0-9-]+\.(?:com|net|org|info|io|app|ai|me|ly|co|tr|edu|gov)(?:\.tr)?(?:/|\b))")
_DIGIT_SPAN = re.compile(r"\+?\d(?:[\d\s().\-/]*\d)?")
_CONTACT = re.compile(
    r"\b(?:e-?mail|e-?posta|mail adresi|tel|telefon|phone|gsm|cep (?:tel\w*|no|numara\w*)|"
    r"whatsapp|instagram|gmail|hotmail|outlook|yandex|icloud|yahoo|iban|tckn|tc kimlik|kimlik no|passport|pasaport|"
    r"adres\w*|address)\b")
_FIRST_PERSON = re.compile(
    r"\b(?:i|i'm|im|i've|ive|my|me|myself|ben|benim|bana|beni|bende|bence|annem|babam|esim|oglum|kizim)\b")
_HEALTH = re.compile(
    r"\b(?:diabet\w*|diyabet\w*|doctor|doktor\w*|diagnos\w*|teshis\w*|tani\w*|disease|hastalig\w*|hasta\w*|"
    r"medication\w*|medicine|ilac\w*|pill\w*|insulin|insulin\w*|blood sugar|kan sekeri\w*|"
    r"pregnan\w*|hamile\w*|allerg\w*|alerji\w*|surgery|ameliyat\w*|treatment|tedavi\w*|"
    r"prescri\w*|recete\w*|mg/dl|mmol|chemo\w*|kemoterapi\w*|hiv|cancer|kanser\w*|"
    r"depress\w*|depresyon\w*)\b")
# A letter, a dot and a letter with no space: the start of an e-mail address
# or a handle typed before any "@" (WS-C FD-3), e.g. "ahmet.yilmaz".
# Digits are not letters, so "2.5 yagli sut" passes.
_DOTTED_HANDLE = re.compile(r"[^\W\d_]\.[^\W\d_]")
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
    if _DOTTED_HANDLE.search(folded):
        return EMAIL_OR_HANDLE
    for span in _DIGIT_SPAN.findall(folded):
        if sum(ch.isdigit() for ch in span) >= LONG_NUMBER_DIGITS:
            return LONG_NUMBER
    if _CONTACT.search(folded_ascii):
        return CONTACT_KEYWORD
    if _HEALTH.search(folded_ascii):
        # WS-C FD-3: a health term alone withholds. The first-person label is
        # kept for the combination so existing diagnostics stay comparable.
        if _FIRST_PERSON.search(folded_ascii):
            return FIRST_PERSON_HEALTH
        return HEALTH_TERM
    return None
