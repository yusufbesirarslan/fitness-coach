"""The mobile nutrition wire projection.

Pure: stdlib plus `app/timeutil` (the canonical day/zone authority, itself pure).
No ORM, no Flask, no query, no clock of its own — the day and the key arrive as
arguments, which is what lets the whole contract be exercised without a database.

Every ambiguity the legacy web payloads carry is resolved here, once:

  * the day is a full ISO calendar date with the IANA zone that produced it,
    instead of a `DD.MM` label that cannot be placed in a year;
  * timestamps carry an explicit offset instead of being naive UTC read as
    whatever the reader assumes;
  * a NULL macro stays `null` instead of arriving as a measured zero;
  * an unset calorie target is an absent goal instead of `0`;
  * the Turkish meal column becomes a stable slot token, and a label nobody
    recognises becomes `unknown` rather than being forced into a bucket.

Totals keep the server's existing arithmetic on purpose — see `day_totals`.
"""
from app.timeutil import APP_TZ, to_app_tz


SLOT_UNKNOWN = "unknown"
SOURCE_UNKNOWN = "unknown"

# `MealLog.ogun` stores a Turkish DISPLAY label, and only some writers use one of
# these four: the AI coach writes "AI Koç" and a shared meal suggestion writes a
# sentence containing the sender's name. So the mapping must be exact and must
# have a fallback; guessing a slot from free text would be inventing data.
#
# The wire keys are not a new vocabulary invented for mobile — they are the keys
# `POST /api/quick-add-meal` already accepts for the same four slots.
SLOT_BY_MEAL_LABEL = {
    "Kahvaltı": "kahvalti",
    "Öğle": "ogle",
    "Akşam": "aksam",
    "Ara Öğün": "ara_ogun",
}

# Every value application code writes to `MealLog.source`. A row written before
# the column existed carries NULL, and NULL is not evidence of a manual entry —
# it becomes `unknown` rather than being folded into a source it may not have
# had. The web surface reads NULL as "manual"; that is a display default, and
# copying it here would be the same fabrication this contract exists to stop.
KNOWN_SOURCES = frozenset({
    "manual", "diary", "ai_plan", "barcode", "search", "coach",
    # Sprint 13 PR3 (F8): an accepted shared meal suggestion. It was previously
    # written with no `source`, so the column default stamped it "manual" - a
    # KNOWN value, which meant no reader could even see the provenance was lost.
    "suggestion", "menu_estimated",
})


def slot_token(meal_label):
    """Map the stored Turkish meal label onto a stable slot token."""
    if not isinstance(meal_label, str):
        return SLOT_UNKNOWN
    return SLOT_BY_MEAL_LABEL.get(meal_label.strip(), SLOT_UNKNOWN)


def source_token(source):
    """Map the stored source onto the published vocabulary."""
    return source if source in KNOWN_SOURCES else SOURCE_UNKNOWN


def _amount(value):
    """Publish a stored macro as a number, and a missing one as missing."""
    return None if value is None else float(value)


def _logged_at(created_at):
    """Serialise a naive-UTC `created_at` as an offset-aware instant.

    `to_app_tz` is the repository's single rule for this column (it documents
    that the value is naive UTC), so the conversion is the canonical one rather
    than a local reinterpretation. The offset shown is the same zone that
    resolved the diary day, which keeps a response internally coherent: an entry
    dated inside `day` reads as belonging to `day`.
    """
    local = to_app_tz(created_at)
    return local.isoformat() if local is not None else None


def nutrient_facts(energy_kcal, protein_g, carbohydrate_g, fat_g):
    return {
        "energy_kcal": _amount(energy_kcal),
        "protein_g": _amount(protein_g),
        "carbohydrate_g": _amount(carbohydrate_g),
        "fat_g": _amount(fat_g),
    }


def logged_meal(entry, entry_id_for, revision_for):
    payload = {
        "id": entry_id_for(entry.entry_id),
        "revision": revision_for(entry),
        "slot": slot_token(entry.meal_label),
        "description": entry.description,
        "source": source_token(entry.source),
        "logged_at": _logged_at(entry.created_at),
        "nutrition": nutrient_facts(
            entry.energy_kcal, entry.protein_g,
            entry.carbohydrate_g, entry.fat_g),
    }

    portion = getattr(entry, "portion", None)
    if portion is not None:
        payload["portion"] = portion
    return payload


def day_totals(entries, retained=None):
    """Sum the day the way the server already sums it: NULL counts as zero.

    This is the existing behaviour of `/meal-log/today` and it is published
    unchanged and on purpose. The alternative — a null total as soon as one
    entry is incomplete — would erase a day's worth of real measurements
    because one row is missing its fat figure.

    The consequence is stated rather than hidden: a client that re-adds the
    published entry nutrition can legitimately disagree with these totals when
    some entry carries a null, so the contract says the server's totals are
    authoritative and the client does not recompute them
    (docs/MOBILE_NUTRITION.md "Totals").

    A day with no entries totals zero, which is a measurement, not a gap.

    ``retained`` is the day's retained aggregate of expired FatSecret per-item
    values (app/services/provider_retention.py). Those entries now publish
    ``null`` nutrition, and their value is added back here once, so the day
    total is the same before and after expiry.
    """
    extra = retained or {}
    return {
        "energy_kcal": round(sum(e.energy_kcal or 0 for e in entries)
                             + extra.get("energy_kcal", 0), 2),
        "protein_g": round(sum(e.protein_g or 0 for e in entries)
                           + extra.get("protein_g", 0), 2),
        "carbohydrate_g": round(sum(e.carbohydrate_g or 0 for e in entries)
                                + extra.get("carbohydrate_g", 0), 2),
        "fat_g": round(sum(e.fat_g or 0 for e in entries)
                       + extra.get("fat_g", 0), 2),
    }


def nutrition_goal(target_energy_kcal):
    """Publish a configured calorie target, or `null` when none is configured.

    A stored NULL means the user never completed the calculation that sets one.
    A stored non-positive number is not a goal either: zero kilocalories a day
    is not a target anyone configured, so it is normalised here rather than sent
    on for the client to guess about. Zero as "unset" stops at this boundary —
    the persisted column keeps whatever it holds.
    """
    if target_energy_kcal is None:
        return None
    value = float(target_energy_kcal)
    if value <= 0:
        return None
    return {"target_energy_kcal": value}


def diary_day_payload(
        day, entries, target_energy_kcal, entry_id_for, revision_for,
        retained=None):
    """Project one canonical ledger day onto the mobile contract."""
    return {
        "day": {"date": day.isoformat(), "timezone": APP_TZ.key},
        "meals": [
            logged_meal(entry, entry_id_for, revision_for)
            for entry in entries
        ],
        "totals": day_totals(entries, retained),
        "goal": nutrition_goal(target_energy_kcal),
    }


def diary_day_list_payload(
        day, entries, target_energy_kcal, entry_id_for, revision_for,
        retained=None):
    """#628 meal-free diary: the same day as ONE list, newest first.

    Opt-in (``GET /nutrition/diary/today?view=day_list``) so every shipped
    decoder keeps the four-key ``meals`` body byte for byte. Items are exactly
    the ``meals[]`` items, including rows that carry a meal slot; the order is
    the exact reverse of the ledger order (``created_at`` then id). Totals and
    goal are the same values the grouped read publishes.
    """
    return {
        "day": {"date": day.isoformat(), "timezone": APP_TZ.key},
        "view": "day_list",
        "entries": [
            logged_meal(entry, entry_id_for, revision_for)
            for entry in reversed(entries)
        ],
        "totals": day_totals(entries, retained),
        "goal": nutrition_goal(target_energy_kcal),
    }
