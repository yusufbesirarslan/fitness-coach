"""The exact analytics capture ceiling: 7 server events / 10 variants (Phase 2).

Founder F1 (#547 c7351386168): "Preserve exactly seven events/ten variants".
The architecture contract's candidate catalog (L-1..L-6, L-8) is the MAXIMUM
any analytics model may ever record. The closed v2 catalog (``catalog.json``)
describes 20 events, and Model C's transport admits more than that, so this
narrow, server-only projection is applied at every stage:

* admission (``emit`` and the Model C grant): a non-listed event is never staged;
* ingress: no client/device event is listed, so every client event is dropped;
* dispatch: a staged row outside the ceiling is fenced (deleted, never stored);
* storage: ``store`` rejects a row outside the ceiling.

Excluded on purpose: ``analytics_enabled``, ``workout_completed``,
``weekly_checkin_submitted``, ``coach_mutation_applied`` (every domain), every
nutrition variant and every client event. Model L's own allowlist
(``model_l.MODEL_L_VARIANTS``, empty) may only ever be a subset of this one.

A code constant: there is no env, config or request channel. Widening it is a
catalog change that needs a new founder decision.
"""
from types import MappingProxyType

from app.services.product_analytics.catalog import SERVER_EVENTS, valid_properties


def _variants(*items):
    return frozenset(frozenset(item.items()) for item in items)


#: event -> exact permitted property variants (a variant is a frozenset of
#: ``(key, value)`` pairs; an event without properties lists ``frozenset()``).
CEILING = MappingProxyType({
    "axis_v2_onboarding_completed": _variants({}),
    "axis_v2_training_plan_proposed": _variants({}),
    "axis_v2_training_plan_created": _variants({"path": "ai_preview_accepted"},
                                               {"path": "ai_direct"},
                                               {"path": "general"}),
    "axis_v2_coach_reply_completed": _variants({}),
    "axis_v2_coach_change_proposed": _variants({"domain": "training"}),
    "axis_v2_coach_change_confirmed": _variants({"domain": "training"}),
    "axis_v2_feature_failed": _variants({"feature": "training_plan_generation", "retryable": "yes"},
                                        {"feature": "training_plan_generation", "retryable": "no"}),
})
EVENT_COUNT = 7
VARIANT_COUNT = 10


def permitted(name, properties, source):
    """True only for an exact listed server event + exact listed variant."""
    if source != "server" or name not in CEILING or name not in SERVER_EVENTS:
        return False
    if not valid_properties(name, properties, "server"):
        return False
    return frozenset(properties.items()) in CEILING[name]


def permitted_variant(name, variant, source):
    """The same rule for a stored row's canonical ``k=v;k=v`` variant string."""
    if source != "server" or name not in CEILING or not isinstance(variant, str):
        return False
    properties = {}
    if variant:
        for part in variant.split(";"):
            key, sep, value = part.partition("=")
            if not sep or key in properties:
                return False
            properties[key] = value
    return permitted(name, properties, source)
