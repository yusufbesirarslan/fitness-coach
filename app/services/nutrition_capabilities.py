"""Which optional Nutrition request contracts this server accepts right now.

A capability is listed only when both hold:

* the request parser that serves the route accepts the new member. The parser
  itself is asked, so the list cannot advertise a contract this build does not
  implement, whatever order the V1.2 pull requests merge in;
* the server-side release gate of that route is open.

It is a server fact, not an account fact: it reads no account state and grants
nothing. Consent, eligibility, quota and provider checks still run on every
feature request.
"""
from functools import lru_cache

from app.services import (
    ai_consent_disclosures, fatsecret_boundary, launch_food_search, mobile_menu,
)
from app.services.mobile_diary_mutation import parse_mutation_command
from app.services.mobile_log_food.parsing import parse_command

CONTRACT_VERSION = 1

FOOD_PORTION_GRAM = "food_portion_gram"
FOOD_PORTION_EDIT = "food_portion_edit"
MENU_ACQUISITION_V2 = "menu_acquisition_v2"


def _accepts(parse, body):
    try:
        parse(body)
    except ValueError:
        return False
    return True


@lru_cache(maxsize=1)
def _implemented():
    """Pure parser probes on fixed bodies; constant for the process."""
    probes = {
        FOOD_PORTION_GRAM: (parse_command, {
            "kind": "provider_backed", "provider": "fatsecret", "food_id": "1",
            "serving_id": "1", "quantity": "1", "slot": "kahvalti",
            "portion": "gram"}),
        FOOD_PORTION_EDIT: (parse_mutation_command, {
            "operation": "set_portion", "quantity": "1", "portion": "gram"}),
        MENU_ACQUISITION_V2: (mobile_menu.parse_request, {
            "url": "https://example.com/menu", "acquisition_version": 2}),
    }
    return frozenset(name for name, (parse, body) in probes.items()
                     if _accepts(parse, body))


def _provider_logging_released():
    # Not `provider_persistence_allowed()`: that one also asks whether the
    # CURRENT endpoint may persist provider data, and this one never may.
    ref = fatsecret_boundary.PROVIDER_PERSISTENCE_PERMISSION_REF
    return (launch_food_search.released()
            and isinstance(ref, str) and bool(ref.strip()))


def _menu_analysis_offered():
    return any(row["purpose"] == "qr_menu.analysis"
               for row in ai_consent_disclosures.available_disclosures())


def available():
    """Sorted capability names. Unknown names must be ignored by clients."""
    names = set(_implemented())
    if not _provider_logging_released():
        names -= {FOOD_PORTION_GRAM, FOOD_PORTION_EDIT}
    if not _menu_analysis_offered():
        names.discard(MENU_ACQUISITION_V2)
    return sorted(names)
