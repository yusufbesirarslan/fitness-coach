"""Display-only locale projection over US FatSecret facts and PD8's vocabulary."""
from functools import wraps

from flask import g, has_request_context, request

from app.services import food_search_vocabulary, provider_retention

HEADER = "X-AxisAI-Food-Locale"


def read_locale(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        values = request.headers.getlist(HEADER)
        if values and values not in (["en"], ["tr"]):
            from app.blueprints.mobile_api import mobile_error
            return mobile_error("INVALID_FOOD_LOCALE", "Invalid food locale.", 400, False)
        g.food_display_locale = values[0] if values else None
        return view(*args, **kwargs)

    return wrapped


def current():
    return getattr(g, "food_display_locale", None) if has_request_context() else None


def _approved_turkish_name(name):
    vocabulary = food_search_vocabulary.current()
    key = food_search_vocabulary.normalize(name)
    if vocabulary is None or not key:
        return None
    entry = vocabulary.concept(vocabulary.primary.get(key))
    if entry is None or entry["match"] != "exact":
        return None
    english = (*entry["aliases"].get("en", ()), entry["label"]["en"],
               entry["search_term"])
    if key not in {food_search_vocabulary.normalize(word) for word in english}:
        return None
    return entry["label"]["tr"]


def name_fields(original, locale):
    if not locale:
        return {}
    name = None
    if original:
        name = original if locale == "en" else _approved_turkish_name(original)
    return {"display_name": name, "display_name_locale": locale if name else None}


def meal_fields(row, shown, locale):
    if not locale:
        return {}
    components = provider_retention._components(row)
    if not components or len(components) != 1 or not provider_retention._is_provider(components[0]):
        if provider_retention.is_legacy_provider(row):
            return dict(name_fields(None, locale), localized_description=None)
        return {}
    component = components[0]
    quantity = component.get("quantity") or "1"
    portion = f"{quantity} g" if component.get("portion") == "gram" else f"{quantity}x"
    name, separator, suffix = shown.yemekler.partition(f" ({portion}")
    # Legacy/expired records may already carry only the neutral label. Use the
    # existing retained projection and never read expired text from the model.
    fields = name_fields(name if separator and name != provider_retention.PLACEHOLDER else None,
                         locale)
    fields["localized_description"] = (
        fields["display_name"] + separator + suffix if fields["display_name"] else None)
    return fields
