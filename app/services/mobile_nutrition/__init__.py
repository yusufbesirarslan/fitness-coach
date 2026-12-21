"""Mobile-facing projection of the canonical nutrition ledger.

This package is an ADAPTER over the existing nutrition authority, not a second
one. The backend already has three related surfaces — the `MealLog` ledger, the
`CustomMeal`/`CustomMealItem` diary builder, and progress aggregation — and both
route docstrings state that the ledger totals and the builder totals must never
be added together, because committing a builder meal writes it into the ledger
as well. So the mobile contract reads exactly one of them: the ledger, which the
repository already calls the single canonical record of what was eaten
(CLAUDE.md, "Veritabanı"). Nothing here sums two collections, and nothing here
decides what "today" or "the target" means — `app/timeutil` and the newest
`UserSession` row keep those jobs.

Layering follows the read-model convention used by `app/services/workout_state`:

    queries.py        touches the database and returns frozen value objects
    serialization.py  pure projection — no ORM, no Flask, no clock
    identity.py       pure opaque-identity codec — no ORM, no Flask
    __init__.py       the orchestrator, and the only part that needs an app

Contract, null semantics and source-of-truth matrix: docs/MOBILE_NUTRITION.md
"""
from app.timeutil import app_today

from .identity import diary_entry_id, matches_diary_entry_id
from .queries import fetch_published_ledger, fetch_target_energy_kcal
from .revision import (
    DiaryEntryRevisionState,
    diary_entry_revision,
    matches_diary_entry_revision,
    revision_state_from_entry,
)
from .serialization import diary_day_list_payload, diary_day_payload


__all__ = [
    "build_diary_day",
    "diary_entry_id",
    "diary_entry_revision",
    "DiaryEntryRevisionState",
    "matches_diary_entry_id",
    "matches_diary_entry_revision",
]


def build_diary_day(user_id, secret, day=None, *, day_list=False):
    """Build the canonical mobile diary day for one authenticated user.

    `day` exists for tests that need a fixed date; production passes nothing and
    gets the server's Istanbul day, because the day boundary is the server's to
    own and no client input reaches it. ``day_list`` selects the #628
    meal-free projection (one list, newest first) over the same reads.
    """
    resolved_day = day or app_today()
    entries, withheld = fetch_published_ledger(user_id, resolved_day.isoformat())
    target = fetch_target_energy_kcal(user_id)
    from app.services import provider_retention
    retained = provider_retention.add_totals(
        withheld, provider_retention.retained_for_day(
            user_id, resolved_day.isoformat()))
    project = diary_day_list_payload if day_list else diary_day_payload
    return project(
        resolved_day, entries, target,
        lambda entry_id: diary_entry_id(secret, user_id, entry_id),
        lambda entry: diary_entry_revision(
            secret, revision_state_from_entry(entry)),
        retained,
    )
