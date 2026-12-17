"""The canonical WeeklyCheckIn reads the persistence authority needs (LP16-A).

Moved verbatim out of ``app/blueprints/tracking.py``; no read contract is
published from here. Every query is owner-scoped by an explicit ``user_id``.
"""
from __future__ import annotations

from app.extensions import db
from app.models import User, WeeklyCheckIn

# A full check-in is a row with ``yogunluk`` set. Weight-only rows written by
# ``/update-weight`` leave every metric NULL (BUG-5) and are never "full".
FULL_CHECKIN = WeeklyCheckIn.yogunluk.isnot(None)


def lock_owner(user_id):
    """``SELECT user.id … FOR UPDATE``: serialize this owner's keyed submissions.

    Repository lock order position 2 (the ``user`` row). A column query, so the
    identity-mapped user is not reloaded. The unique constraint
    ``uq_weekly_checkin_user_key`` stays the durable backstop.
    """
    db.session.query(User.id).filter_by(id=user_id).with_for_update().one()


def find_by_idempotency_key(user_id, idempotency_key):
    return WeeklyCheckIn.query.filter_by(
        user_id=user_id, idempotency_key=idempotency_key).first()


def latest_full_checkin(user_id):
    """Newest full check-in: ``created_at DESC, id DESC`` (canonical tiebreak)."""
    return (WeeklyCheckIn.query.filter_by(user_id=user_id)
            .filter(FULL_CHECKIN)
            .order_by(WeeklyCheckIn.created_at.desc(), WeeklyCheckIn.id.desc())
            .first())


def full_checkin_by_id(user_id, checkin_id):
    """Owner-scoped full check-in, including records from before native v2."""
    return (WeeklyCheckIn.query.filter_by(user_id=user_id, id=checkin_id)
            .filter(FULL_CHECKIN).one_or_none())


def previous_full_checkin(user_id, checkin_id):
    """The preceding full check-in in canonical order, including same-day rows."""
    current = full_checkin_by_id(user_id, checkin_id)
    if current is None or current.created_at is None:
        return None
    earlier_time = WeeklyCheckIn.created_at < current.created_at
    earlier_id_at_same_time = (
        (WeeklyCheckIn.created_at == current.created_at)
        & (WeeklyCheckIn.id < current.id)
    )
    return (WeeklyCheckIn.query.filter_by(user_id=user_id)
            .filter(FULL_CHECKIN, earlier_time | earlier_id_at_same_time)
            .order_by(WeeklyCheckIn.created_at.desc(), WeeklyCheckIn.id.desc())
            .first())


WINDOW_WEEKS = 12


def recent_full_checkins(user_id, check_in_id, current, since):
    """Read at most 11 earlier full check-ins created at or after ``since``.

    The caller owns the clock arithmetic (``WINDOW_WEEKS`` before the current
    check-in); this package stays free of date math (LP16-A import gate)."""
    timestamp = current.created_at
    earlier = (WeeklyCheckIn.created_at < timestamp) | (
        (WeeklyCheckIn.created_at == timestamp) & (WeeklyCheckIn.id < check_in_id)
    )
    return (WeeklyCheckIn.query.filter_by(user_id=user_id)
            .filter(FULL_CHECKIN, earlier,
                    WeeklyCheckIn.created_at >= since)
            .order_by(WeeklyCheckIn.created_at.desc(), WeeklyCheckIn.id.desc())
            .limit(11).all())


def same_app_day_checkin(user_id, day_start_utc, day_end_utc):
    """Any row (full OR weight-only) created inside one Istanbul day.

    Legacy ``/update-weight`` selector, preserved as is: it has NO ORDER BY, so
    with several rows that day the database picks one. Not a canonical
    "today's check-in" read and not for new callers.
    """
    return WeeklyCheckIn.query.filter(
        WeeklyCheckIn.user_id == user_id,
        WeeklyCheckIn.created_at >= day_start_utc,
        WeeklyCheckIn.created_at < day_end_utc,
    ).first()
