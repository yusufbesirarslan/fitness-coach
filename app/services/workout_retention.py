"""Prospective schedule facts and owner-scoped workout progress."""
from datetime import timedelta

from sqlalchemy import distinct, select

from app.extensions import db
from app.models import MealLog, TrainingSessionOutcome, WorkoutScheduleCoverage
from app.services.workout_completion.queries import completed_days
from app.services.workout_state.queries import schedule_tips
from app.timeutil import app_today

LOOKBACK_DAYS = 366
ONE_DAY = timedelta(days=1)
SCHEDULE_TIPS = ("dinlenme", "antrenman", "kardiyo")
# Dated scheduled-day fulfillment (#547 F2). Closed set; a client treats any
# other value as "unknown". Activity (``week_days``) stays a separate fact.
DAY_STATES = ("completed", "rest", "missed", "open", "upcoming", "unknown")


def stage_schedule(owner, plan, *, starts_plan=False):
    """Write tomorrow's expectation in the canonical plan transaction."""
    today = app_today()
    effective = today + ONE_DAY
    dates = (today, effective) if starts_plan else (effective,)
    existing = {row.effective_date: row for row in
                WorkoutScheduleCoverage.query.filter_by(user_id=owner)
                .filter(WorkoutScheduleCoverage.effective_date.in_(dates)).all()}
    if starts_plan and today not in existing:
        db.session.add(WorkoutScheduleCoverage(user_id=owner, effective_date=today))
    row = existing.get(effective)
    if row is None:
        row = WorkoutScheduleCoverage(user_id=owner, effective_date=effective)
        db.session.add(row)
    row.lineage_id = plan.lineage_id if plan is not None else None
    row.schedule = (
        schedule_tips(plan.plan_data) or []
        if plan is not None else None
    )


def _is_first_plan_day(today, coverage):
    """Whether today is provably the day the owner's first plan was stored.

    Only the start row ``stage_schedule(starts_plan=True)`` writes qualifies: it
    is today's, carries neither a schedule nor a lineage, and is the owner's
    whole coverage history up to today. No scheduled day has existed yet, so the
    streak is a known 0. A missing or unreadable row, or any earlier coverage,
    stays ``unavailable``.
    """
    if len(coverage) != 1:
        return False
    row = coverage[0]
    return row.effective_date == today and row.schedule is None and row.lineage_id is None


def _streak(today, first, coverage, canonical, has_plan):
    if not has_plan:
        return "no_plan", None
    index = len(coverage) - 1
    active = coverage[index] if index >= 0 else None
    if active is None:
        return "unavailable", None
    if active.schedule is None:
        return (("verified", 0) if _is_first_plan_day(today, coverage)
                else ("unavailable", None))
    count = 0
    day = today
    while day >= first:
        while index >= 0 and coverage[index].effective_date > day:
            index -= 1
        if index < 0:
            return "bounded", count
        row = coverage[index]
        if row.schedule is None:
            return "verified", count
        tip = (row.schedule[day.weekday()]
               if isinstance(row.schedule, list) and len(row.schedule) == 7 else None)
        if tip not in ("dinlenme", "antrenman", "kardiyo"):
            return ("unavailable", None) if day == today else ("bounded", count)
        if tip != "dinlenme":
            completed = day in canonical
            if completed:
                count += 1
            elif day != today:
                return "verified", count
        day -= ONE_DAY

    return "bounded", count


#: #629 streak rule marker published with the activity projection.
ACTIVITY_STREAK_RULE = "workout_cardio_food"


def _activity_days(owner, first, today):
    """Istanbul days in ``first..today`` the owner counted (#629).

    A day counts when it holds a canonical workout completion claim (which
    covers dedicated cardio days), a completed G4 cardio session, or at least
    one food log (``MealLog`` on that diary day, any source). Weight logs and
    weekly check-ins are never read, so they can never count. Three bounded,
    read-only statements; no plan or schedule is consulted.
    """
    span = [first + timedelta(days=offset) for offset in range((today - first).days + 1)]
    workout = completed_days(owner, span)
    cardio = set(db.session.scalars(select(TrainingSessionOutcome.date_key).filter_by(
        user_id=owner, session_kind="cardio", outcome="completed").where(
        TrainingSessionOutcome.date_key.between(first.isoformat(), today.isoformat()))))
    food = set(db.session.scalars(select(distinct(MealLog.tarih)).where(
        MealLog.user_id == owner,
        MealLog.tarih.between(first.isoformat(), today.isoformat()))))
    return {day for day in span
            if day in workout or day.isoformat() in cardio or day.isoformat() in food}


def _activity_streak(today, first, counted):
    """Consecutive counted days ending today, or yesterday while today is open.

    Today has not ended, so an uncounted today never resets the streak: it
    runs through yesterday until today counts. Any earlier day with none of
    the counted activities ends it. Reaching the lookback start makes the
    count a lower bound (``bounded``).
    """
    day = today if today in counted else today - ONE_DAY
    count = 0
    while day >= first and day in counted:
        count += 1
        day -= ONE_DAY
    return ("bounded" if day < first else "verified"), count


def project(owner, today, *, has_plan, activity_streak=False):
    week = today - timedelta(days=today.weekday())
    first = today - timedelta(days=LOOKBACK_DAYS - 1)
    prior = (select(WorkoutScheduleCoverage.effective_date)
             .filter_by(user_id=owner)
             .where(WorkoutScheduleCoverage.effective_date < first)
             .order_by(WorkoutScheduleCoverage.effective_date.desc()).limit(1)
             .scalar_subquery())
    days = [week + timedelta(days=offset) for offset in range(7)]
    # One read through the end of this Istanbul week: tomorrow's staged row is
    # the only coverage a future day can have. The streak sees today and earlier.
    staged = WorkoutScheduleCoverage.query.filter_by(user_id=owner).filter(
        WorkoutScheduleCoverage.effective_date <= days[-1],
        (WorkoutScheduleCoverage.effective_date >= first)
        | (WorkoutScheduleCoverage.effective_date == prior),
    ).order_by(WorkoutScheduleCoverage.effective_date).all()
    coverage = [row for row in staged if row.effective_date <= today]
    earliest = min(week, max(first, coverage[0].effective_date)) if coverage else week
    canonical = completed_days(owner, (
        earliest + timedelta(days=offset) for offset in range((today - earliest).days + 1)
    ))
    cardio_days = set(db.session.scalars(select(
        TrainingSessionOutcome.date_key,
    ).filter_by(user_id=owner, session_kind="cardio", outcome="completed").where(
        TrainingSessionOutcome.date_key.between(earliest.isoformat(), today.isoformat())
    )))
    indicators = [
        day <= today and (day in canonical or day.isoformat() in cardio_days)
        for day in days
    ]
    payload = {"week_start": week.isoformat(), "completed_days": sum(indicators),
               "week_days": indicators,
               "day_states": _day_states(days, today, staged, canonical, has_plan)}
    if not activity_streak:
        status, streak = _streak(today, first, coverage, canonical, has_plan)
        return {"streak_status": status, "streak_days": streak, **payload}
    # #629 (header value 2): the streak no longer depends on a plan.
    counted = _activity_days(owner, first, today)
    status, streak = _activity_streak(today, first, counted)
    return {"streak_status": status, "streak_days": streak, **payload,
            "streak_rule": ACTIVITY_STREAK_RULE,
            "counted_days": [day <= today and day in counted for day in days]}


def _tip(row, day):
    schedule = None if row is None else row.schedule
    if not isinstance(schedule, list) or len(schedule) != 7:
        return None
    tip = schedule[day.weekday()]
    return tip if tip in SCHEDULE_TIPS else None


def _day_states(days, today, staged, canonical, has_plan):
    """Scheduled-day fulfillment for each date, from the coverage row in force.

    Same authorities as the streak: the effective coverage row for the date
    (prospective, never rewritten), the Istanbul day and the canonical claim.
    A G4 add-on outcome, a rest-day completion or an unknown-schedule
    completion is activity (``week_days``), never fulfillment here.
    """
    states, index = [], -1
    for day in days:
        while index + 1 < len(staged) and staged[index + 1].effective_date <= day:
            index += 1
        tip = _tip(staged[index] if index >= 0 else None, day)
        if tip is None or (day >= today and not has_plan):
            state = "unknown"
        elif tip == "dinlenme":
            state = "rest"
        elif day > today:
            state = "upcoming"
        elif day in canonical:
            state = "completed"
        else:
            state = "open" if day == today else "missed"
        states.append({"date": day.isoformat(), "state": state})
    return states
