"""Server-owned weight history for the Progress weight chart ranges (#642).

    build_weight_history(user_id, range_key) -> WeightHistory

The chart's 1M / 3M / 6M / 1Y / All ranges. Read-only, one SELECT, no provider.

Points are REAL weigh-ins only, with the same rule as the Progress summary's
``body.weight_series`` (``progress_summary.queries._canonical_daily_weights``):
full weekly check-ins (``yogunluk IS NOT NULL``), positive finite weight, the
latest row per Istanbul day. Nothing is interpolated, averaged or carried
forward: a sparse history stays sparse and the client draws the gaps.

The window is server-owned. The caller picks one of five fixed range tokens,
never a date (the "caller must not re-window history" rule of
docs/PROGRESS_HISTORY.md). ``end`` is today's Istanbul day; ``start`` is
``end - (days - 1)`` for a bounded range and ``None`` for ``all``.

Bounded response. At most ``MAX_POINTS`` points leave the server. When a window
holds more weigh-in days than that, the series is thinned to the LATEST real
weigh-in of each ISO week, then (still too many) of each calendar month, and
``resolution`` says which. The thinned series is still a subset of real
weigh-ins. The read itself is capped at ``ROW_CEILING`` newest days;
``has_older`` is True when older weigh-ins exist past that cap.
"""
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func

from app.extensions import db
from app.models import WeeklyCheckIn
from app.timeutil import app_date_of, app_today, utc_day_bounds

from app.services.progress_summary.queries import _analysis_day_expression

#: Range token -> number of Istanbul days ending today (inclusive), None = all.
RANGE_DAYS = {"1m": 30, "3m": 91, "6m": 182, "1y": 365, "all": None}
RANGES = tuple(RANGE_DAYS)

#: Most points one response carries (a year of daily weigh-ins fits).
MAX_POINTS = 366
#: Most weigh-in days read for one request (about ten years of daily rows).
ROW_CEILING = 3660

RESOLUTION_DAY = "day"
RESOLUTION_WEEK = "week"
RESOLUTION_MONTH = "month"

CONTRACT_VERSION = 1
TIMEZONE = "Europe/Istanbul"


class InvalidRange(ValueError):
    """The range token is not one of ``RANGES``."""


@dataclass(frozen=True)
class WeightPoint:
    day: date
    weight_kg: float


@dataclass(frozen=True)
class WeightHistory:
    range_key: str
    start: date | None
    end: date
    resolution: str
    points: tuple
    has_older: bool


def parse_range(values):
    """Exactly one known range token, else ``InvalidRange``."""
    if len(values) != 1 or values[0] not in RANGE_DAYS:
        raise InvalidRange("range")
    return values[0]


def build_weight_history(user_id, range_key):
    if range_key not in RANGE_DAYS:
        raise InvalidRange("range")
    end = app_today()
    days = RANGE_DAYS[range_key]
    start = None if days is None else end - timedelta(days=days - 1)
    with db.session.no_autoflush:
        rows = _daily_weights(user_id, start)
    has_older = len(rows) > ROW_CEILING
    daily = []
    for created_at, weight in rows[:ROW_CEILING]:
        day = app_date_of(created_at)
        if start is not None and day < start:
            continue  # same instant, other side of a DST/day bound: never shown
        daily.append(WeightPoint(day=day, weight_kg=float(weight)))
    daily.reverse()  # newest-first read -> oldest-first series
    resolution, points = thin(daily)
    return WeightHistory(range_key=range_key, start=start, end=end,
                         resolution=resolution, points=tuple(points),
                         has_older=has_older)


def _daily_weights(user_id, start):
    """``(created_at, weight)`` of the latest valid full check-in per Istanbul
    day, newest day first, at most ``ROW_CEILING + 1`` rows. One statement."""
    filters = [WeeklyCheckIn.user_id == user_id,
               WeeklyCheckIn.yogunluk.isnot(None),
               WeeklyCheckIn.created_at.isnot(None),
               WeeklyCheckIn.weight > 0,
               WeeklyCheckIn.weight < 1e308]
    if start is not None:
        filters.append(WeeklyCheckIn.created_at >= utc_day_bounds(start)[0])
    ranked = (
        db.session.query(
            WeeklyCheckIn.created_at.label("created_at"),
            WeeklyCheckIn.weight.label("weight"),
            WeeklyCheckIn.id.label("checkin_id"),
            func.row_number().over(
                partition_by=_analysis_day_expression(),
                order_by=(WeeklyCheckIn.created_at.desc(), WeeklyCheckIn.id.desc()),
            ).label("day_rank"),
        )
        .filter(*filters)
        .subquery()
    )
    return (
        db.session.query(ranked.c.created_at, ranked.c.weight)
        .filter(ranked.c.day_rank == 1)
        .order_by(ranked.c.created_at.desc(), ranked.c.checkin_id.desc())
        .limit(ROW_CEILING + 1)
        .all()
    )


def thin(daily):
    """``(resolution, points)``: ``daily`` itself when it fits ``MAX_POINTS``,
    else the latest real point of each ISO week, else of each month.

    ``daily`` is oldest-first with one point per day; the result keeps that
    order and only ever drops points.
    """
    if len(daily) <= MAX_POINTS:
        return RESOLUTION_DAY, list(daily)
    for resolution, bucket in ((RESOLUTION_WEEK, lambda d: d.isocalendar()[:2]),
                               (RESOLUTION_MONTH, lambda d: (d.year, d.month))):
        latest = {}
        for point in daily:
            latest[bucket(point.day)] = point  # oldest-first: last one wins
        points = sorted(latest.values(), key=lambda p: p.day)
        if len(points) <= MAX_POINTS or resolution == RESOLUTION_MONTH:
            return resolution, points[-MAX_POINTS:]
    raise AssertionError("unreachable")


def weight_history_payload(history):
    return {
        "contract_version": CONTRACT_VERSION,
        "range": history.range_key,
        "window": {
            "start": history.start.isoformat() if history.start else None,
            "end": history.end.isoformat(),
            "timezone": TIMEZONE,
        },
        "resolution": history.resolution,
        "points": [{"day": p.day.isoformat(), "weight_kg": p.weight_kg}
                   for p in history.points],
        "has_older": history.has_older,
    }
