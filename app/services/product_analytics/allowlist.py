"""The exact analytics capture ceiling (Phase 2 + launch MVP).

Founder F1 (#547 c7351386168): "Preserve exactly seven events/ten variants".
Launch MVP (#547 IMPLEMENTATION-02, FD-2/FD-2b ACCEPT): the seven server
events are preserved unchanged, the canonical server
``axis_v2_workout_completed`` is added (8 server events / 11 variants), and
seven client observation families are admitted ONLY as the exact union of
their catalog ``combinations`` blocks (``CLIENT_CEILING``): a semantic
allowlist, never the permissive cross-product of the property enums. The
derived set is pinned by count and SHA-256 (``CLIENT_VARIANT_DIGEST``), so any
catalog edit that changes admission fails closed until it is reviewed here.
The architecture contract's candidate catalog (L-1..L-6, L-8) is the MAXIMUM
any analytics model may ever record. The closed v2 catalog (``catalog.json``)
describes 20 events, and Model C's transport admits more than that, so this
narrow, server-only projection is applied at every stage:

* admission (``emit`` and the Model C grant): a non-listed event is never staged;
* ingress: no client/device event is listed, so every client event is dropped;
* dispatch: a staged row outside the ceiling is fenced (deleted, never stored);
* storage: ``store`` rejects a row outside the ceiling.

Excluded on purpose: ``analytics_enabled``, ``weekly_checkin_submitted``, ``coach_mutation_applied`` (every domain), every
nutrition variant and every legacy client event (``app_opened``,
``app_resumed``, ``onboarding_started``, ``onboarding_step_completed``,
``training_plan_requested``, ``plan_viewed``, ``progress_viewed``,
``coach_message_sent``). Model L's own allowlist
(``model_l.MODEL_L_VARIANTS``, empty) may only ever be a subset of this one.

A code constant: there is no env, config or request channel. Widening it is a
catalog change that needs a new founder decision.
"""
import hashlib
import itertools
from types import MappingProxyType

from app.services.product_analytics.catalog import (CLIENT_EVENTS, EVENTS, SERVER_EVENTS,
                                                     valid_properties)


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
    "axis_v2_workout_completed": _variants({}),
    "axis_v2_coach_reply_completed": _variants({}),
    "axis_v2_coach_change_proposed": _variants({"domain": "training"}),
    "axis_v2_coach_change_confirmed": _variants({"domain": "training"}),
    "axis_v2_feature_failed": _variants({"feature": "training_plan_generation", "retryable": "yes"},
                                        {"feature": "training_plan_generation", "retryable": "no"}),
})
EVENT_COUNT = 8
VARIANT_COUNT = 11

#: Launch-MVP client observation families (catalog ``authority: client``).
CLIENT_FAMILIES = ("axis_v2_session_started", "axis_v2_session_summary",
                   "axis_v2_screen_viewed", "axis_v2_screen_engagement",
                   "axis_v2_flow_step", "axis_v2_feature_interaction",
                   "axis_v2_app_error")


def _client_ceiling():
    ceiling = {}
    for name in CLIENT_FAMILIES:
        spec = EVENTS[name]
        if name not in CLIENT_EVENTS:
            raise RuntimeError("client family missing from the catalog")
        blocks = spec.get("combinations") or [
            {key: values for key, values in spec["properties"].items()}]
        variants = set()
        for block in blocks:
            if set(block) != set(spec["properties"]) or any(
                    not set(values) <= set(spec["properties"][key])
                    for key, values in block.items()):
                raise RuntimeError("combination outside the property enum")
            keys = sorted(block)
            for values in itertools.product(*(block[key] for key in keys)):
                variants.add(frozenset(zip(keys, values)))
        ceiling[name] = frozenset(variants)
    return MappingProxyType(ceiling)


def _canonical(variant):
    return ";".join(f"{key}={value}" for key, value in sorted(variant))


def _digest(ceiling):
    lines = sorted(f"{name}|{_canonical(variant)}" for name, variants in ceiling.items()
                   for variant in variants)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


CLIENT_CEILING = _client_ceiling()
CLIENT_EVENT_COUNT = 7
CLIENT_VARIANT_COUNT = 1008
#: Review pin of the exact admitted client set. A catalog edit that changes
#: admission must update this pin in the same reviewed change.
CLIENT_VARIANT_DIGEST = "9cfff8a1ce884887a0c48dcd2333f63a0fa881618a9dc2e9ec952f5ce2322ffc"
if (len(CLIENT_CEILING) != CLIENT_EVENT_COUNT
        or sum(len(v) for v in CLIENT_CEILING.values()) != CLIENT_VARIANT_COUNT
        or _digest(CLIENT_CEILING) != CLIENT_VARIANT_DIGEST):
    # Fail closed: an unreviewed catalog drift admits no client event at all.
    CLIENT_CEILING = MappingProxyType({})


def permitted(name, properties, source):
    """True only for an exact listed event + exact listed variant of its source."""
    if source == "client":
        if name not in CLIENT_CEILING or name not in CLIENT_EVENTS:
            return False
        if not valid_properties(name, properties, "client"):
            return False
        return frozenset(properties.items()) in CLIENT_CEILING[name]
    if source != "server" or name not in CEILING or name not in SERVER_EVENTS:
        return False
    if not valid_properties(name, properties, "server"):
        return False
    return frozenset(properties.items()) in CEILING[name]


def permitted_variant(name, variant, source):
    """The same rule for a stored row's canonical ``k=v;k=v`` variant string."""
    if source not in ("server", "client") or not isinstance(variant, str):
        return False
    if name not in (CEILING if source == "server" else CLIENT_CEILING):
        return False
    properties = {}
    if variant:
        for part in variant.split(";"):
            key, sep, value = part.partition("=")
            if not sep or key in properties:
                return False
            properties[key] = value
    return permitted(name, properties, source)
