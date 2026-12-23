"""Strict, transport-independent mobile diary mutation commands."""
from dataclasses import dataclass
from decimal import Decimal

from app.services.mobile_log_food.parsing import parse_portion, parse_provider_quantity

from app.services.mobile_nutrition.serialization import SLOT_BY_MEAL_LABEL


SLOT_LABELS = {
    slot: meal_label for meal_label, slot in SLOT_BY_MEAL_LABEL.items()
}


class InvalidDiaryMutation(ValueError):
    pass


@dataclass(frozen=True)
class SetSlotCommand:
    slot: str


@dataclass(frozen=True)
class SetPortionCommand:
    quantity: Decimal
    portion: str | None


def parse_mutation_command(data):
    if not isinstance(data, dict):
        raise InvalidDiaryMutation
    if data.get("operation") == "set_portion":
        if set(data) - {"operation", "quantity", "portion"}:
            raise InvalidDiaryMutation
        try:
            portion = parse_portion(data["portion"]) if "portion" in data else None
            return SetPortionCommand(parse_provider_quantity(data.get("quantity")), portion)
        except ValueError:
            raise InvalidDiaryMutation from None
    if set(data) != {"operation", "slot"}:
        raise InvalidDiaryMutation
    if data.get("operation") != "set_slot":
        raise InvalidDiaryMutation
    slot = data.get("slot")
    if not isinstance(slot, str) or slot not in SLOT_LABELS:
        raise InvalidDiaryMutation
    return SetSlotCommand(slot=slot)
