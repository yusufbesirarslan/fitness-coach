"""Canonical MealLog persistence and semantic replay for mobile LogFood."""
from datetime import datetime
from types import SimpleNamespace

from app.extensions import db
from app.models import MealLog
from app.services import meal_idempotency, provider_retention, launch_food_search
from app.services.provider_food_snapshot import (
    ProviderFoodNotFound,
    ProviderPersistenceHeld,
    resolve_provider_food,
)
from app.services.mobile_nutrition.identity import diary_entry_id
from app.services.mobile_nutrition.revision import (
    diary_entry_revision,
    revision_state_from_entry,
)
from app.services.mobile_nutrition.serialization import logged_meal
from app.timeutil import day_key

from .commands import (
    ManualLogFoodCommand,
    MenuConfirmedLogFoodCommand,
    ProviderBackedLogFoodCommand,
)
from .fingerprint import semantic_fingerprint


class IdempotencyConflict(Exception):
    pass


_MEAL_LABELS = {
    "kahvalti": "Kahvaltı",
    "ogle": "Öğle",
    "aksam": "Akşam",
    "ara_ogun": "Ara Öğün",
}

#: #628 meal-free logging: the stored label of an entry logged to the day
#: without a meal. ``MealLog.ogun`` is NOT NULL, so no migration: the label is
#: outside the four canonical ones and every reader already maps it to slot
#: ``unknown`` (the same as Coach-written rows), so older app builds decode it.
DAY_LOG_LABEL = "Günlük"


def _existing_or_conflict(user_id, key, fingerprint):
    existing = meal_idempotency.find_existing(user_id, key)
    if existing is None:
        return None
    if existing.idempotency_fingerprint != fingerprint:
        raise IdempotencyConflict
    return existing


def log_food(user_id, key, command):
    # Reject new imports and command replays before reading historical entries.
    if isinstance(command, ProviderBackedLogFoodCommand) and not (
            launch_food_search.available()
            and launch_food_search.discovery_source_available(
                command.discovery_source)):
        raise ProviderPersistenceHeld
    fingerprint = semantic_fingerprint(command)
    existing = _existing_or_conflict(user_id, key, fingerprint)
    if existing:
        return existing, False

    if isinstance(command, MenuConfirmedLogFoodCommand):
        from app.services.mobile_menu import enforce_item_proof_expiry
        enforce_item_proof_expiry(command.expires_at)

    # The preflight SELECT starts an implicit SQLAlchemy transaction. Close that
    # read transaction before any provider network I/O; persistence below opens
    # the short transaction whose race arbiter is the existing unique key.
    db.session.rollback()

    provenance = None
    amounts_entered = False
    if isinstance(command, ProviderBackedLogFoodCommand):
        snapshot = resolve_provider_food(
            command.provider, command.food_id, command.serving_id,
            command.quantity, **({"portion": command.portion}
                                 if command.portion != "serving" else {}))
        # The 24h deadline runs from the moment the provider answered.
        provenance = ([provider_retention.provider_component(
            command.food_id, command.serving_id, command.quantity,
            portion=command.portion)],
            provider_retention.utcnow())
        description, nutrition = snapshot.description, snapshot.nutrition
        source = command.discovery_source
    elif isinstance(command, MenuConfirmedLogFoodCommand):
        description, nutrition = command.description, command.nutrition
        source = "menu_estimated"
    elif isinstance(command, ManualLogFoodCommand):
        description, nutrition = command.description, command.nutrition
        source = "manual"
        # Repeat of a still-unexpired provider entry copies its provider values;
        # the copy keeps the original deadline instead of escaping it.
        provenance = provider_retention.copied_provenance(
            user_id, description, nutrition)
        if provenance is not None and not launch_food_search.available():
            raise ProviderPersistenceHeld  # no import disguised as a repeat
        amounts_entered = (command.amounts_entered and provenance is None
                           and not provider_retention.matches_unqualified_diary_entry(
                               user_id, description, nutrition))
        db.session.rollback()  # close the read before the write transaction
    else:  # pragma: no cover - typed parser is the only caller
        raise TypeError("unsupported command")

    entry = MealLog(
        user_id=user_id,
        ogun=DAY_LOG_LABEL if command.slot is None else _MEAL_LABELS[command.slot],
        yemekler=description,
        kalori=float(nutrition.energy_kcal),
        protein=float(nutrition.protein_g),
        karb=float(nutrition.carbohydrate_g),
        yag=float(nutrition.fat_g),
        tarih=day_key(),
        source=source,
        idempotency_fingerprint=fingerprint,
        created_at=datetime.utcnow(),
    )
    if provenance is not None:
        provider_retention.stamp(entry, *provenance)
    elif amounts_entered:
        # The explicit entry command is reserved for values the owner typed.
        # The shipped manual/Repeat command never makes that assertion.
        entry.provider_items = []
    winner, created = meal_idempotency.commit_once(entry, key)
    if winner.idempotency_fingerprint != fingerprint:
        raise IdempotencyConflict
    return winner, created


def response_meal(entry, secret, user_id):
    shown = provider_retention.published(entry)
    projected = SimpleNamespace(
        user_id=entry.user_id,
        entry_id=entry.id,
        meal_label=entry.ogun,
        description=shown.yemekler,
        source=entry.source,
        created_at=entry.created_at,
        energy_kcal=shown.kalori,
        protein_g=shown.protein,
        carbohydrate_g=shown.karb,
        fat_g=shown.yag,
        diary_date=entry.tarih,
        idempotency_key=entry.idempotency_key,
        idempotency_fingerprint=entry.idempotency_fingerprint,
        photo_key=entry.photo_key,
        portion=provider_retention.editable_portion(entry),
    )
    payload = logged_meal(
        projected,
        lambda entry_id: diary_entry_id(secret, user_id, entry_id),
        lambda item: diary_entry_revision(
            secret, revision_state_from_entry(item)),
    )
    payload["day"] = entry.tarih
    return payload
